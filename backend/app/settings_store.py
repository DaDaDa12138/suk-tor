from __future__ import annotations

import binascii
import errno
import hashlib
import hmac
import json
import logging
import os
import sqlite3
import stat
import tempfile
import threading
import time
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from . import config, db

logger = logging.getLogger(__name__)

# 设置读得非常频繁：health.snapshot() 一次要读 16 次，auth 每个请求还要读 1–2 次。
# 全表 SELECT + 逐行 json.loads 约 0.5ms，放大后能占满一次健康检查的 80%。
# 缓存由 set_many() 主动失效；直接改库（迁移/测试）请调用 invalidate()。
_cache_lock = threading.Lock()
_cache: dict[str, Any] | None = None
_fernet_lock = threading.Lock()
_fernet_cached: tuple[bytes, Fernet] | None = None
_secret_key_lock = threading.Lock()
_secret_key_marker_done: set[str] = set()
_SECRET_KEY_MARKER = "security.secret_key_initialized"
_SECRET_KEY_MAX_BYTES = 4096

# These are the only settings the application stores as Fernet tokens.  Other
# ``*_enc``-looking keys are not managed by settings_store.encrypt()/decrypt()
# and must not be treated as ciphertext during startup validation.
FERNET_SETTING_KEYS = (
    "qbit.password_enc",
    "qbit.api_key_enc",
    "javdb.password_enc",
    "javdb.cookie_enc",
    "external_api.token_enc",
)
_LEGACY_CREDENTIAL_MARKERS = (
    "qbit.password_set",
    "qbit.api_key_set",
    "javdb.password_set",
    "javdb.cookie_set",
)


class SecretKeyError(RuntimeError):
    """The service signing/encryption key is unavailable or unsafe to use.

    Messages deliberately contain no key material or filesystem paths.
    """


def _validate_secret_key(raw: bytes) -> bytes:
    if not raw or len(raw) > _SECRET_KEY_MAX_BYTES:
        raise SecretKeyError("服务密钥格式无效")
    try:
        Fernet(raw.strip())
    except (ValueError, TypeError, binascii.Error):
        raise SecretKeyError("服务密钥格式无效") from None
    return raw


def _read_existing_secret_key(*, allow_missing: bool = False) -> bytes | None:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(config.SECRET_PATH, flags)
    except FileNotFoundError:
        if allow_missing:
            return None
        raise SecretKeyError("服务密钥缺失") from None
    except OSError:
        raise SecretKeyError("服务密钥不可读取") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise SecretKeyError("服务密钥不是普通文件")
        if stat.S_IMODE(st.st_mode) & 0o077:
            raise SecretKeyError("服务密钥权限过宽")
        if st.st_size <= 0 or st.st_size > _SECRET_KEY_MAX_BYTES:
            raise SecretKeyError("服务密钥格式无效")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, 4096)
            if not chunk:
                break
            total += len(chunk)
            if total > _SECRET_KEY_MAX_BYTES:
                raise SecretKeyError("服务密钥格式无效")
            chunks.append(chunk)
    except SecretKeyError:
        raise
    except OSError:
        raise SecretKeyError("服务密钥不可读取") from None
    finally:
        os.close(fd)
    return _validate_secret_key(b"".join(chunks))


def _setting_value(row: Any) -> Any:
    try:
        return json.loads(row["value"])
    except (TypeError, ValueError, json.JSONDecodeError):
        return row["value"]


def _read_existing_settings_readonly() -> dict[str, Any] | None:
    """Read the existing settings table in a short, independent read-only txn.

    This runs before db.init_db()/migrations, so it must never use db.connect()
    (which sets WAL pragmas and can create a database) and must never write.
    Returns None only when the database file does not exist yet.
    """
    path = config.DB_PATH
    if not path.exists():
        return None
    if not path.is_file():
        raise SecretKeyError("无法确认密钥状态")
    uri = path.resolve().as_uri() + "?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    except sqlite3.Error:
        raise SecretKeyError("无法确认密钥状态") from None
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        has_settings = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='settings' LIMIT 1"
        ).fetchone()
        if not has_settings:
            conn.rollback()
            return {}
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
        conn.rollback()
    except sqlite3.Error:
        raise SecretKeyError("无法确认密钥状态") from None
    finally:
        conn.close()
    out: dict[str, Any] = {}
    for row in rows:
        out[str(row["key"] or "")] = _setting_value(row)
    return out


def _has_ciphertext(value: Any) -> bool:
    if isinstance(value, str):
        return bool(value.strip())
    return value not in (None, "", False, 0, "0")


def _classify_existing_state(settings: dict[str, Any]) -> tuple[bool, bool, list[tuple[str, Any]]]:
    """Return (initialized_marker, has_existing_state, Fernet ciphertexts).

    Only the explicit Fernet-managed keys are considered ciphertext.  The
    remaining checks identify existing credential/initialization state for the
    missing-key fail-closed path without trying to decrypt unrelated markers.
    """
    marker = False
    existing = False
    ciphertexts: list[tuple[str, Any]] = []
    for key, value in settings.items():
        if key == _SECRET_KEY_MARKER:
            marker = marker or bool(value)
        elif key in FERNET_SETTING_KEYS:
            if _has_ciphertext(value):
                existing = True
                ciphertexts.append((key, value))
        elif key in ("auth.password_hash", "auth.token"):
            existing = existing or bool(str(value or "").strip())
        elif key == "auth.session_epoch":
            try:
                existing = existing or int(value or 0) != 0
            except (TypeError, ValueError):
                existing = True
        elif key == "auth.username":
            existing = existing or str(value or "").strip() not in ("", "admin")
        elif key in _LEGACY_CREDENTIAL_MARKERS:
            existing = existing or value not in (None, "", False, 0, "0")
    return marker, existing, ciphertexts


def _validate_existing_ciphertexts(raw: bytes, settings: dict[str, Any]) -> None:
    """Verify every non-empty Fernet-managed setting decrypts with ``raw``."""
    _, _, ciphertexts = _classify_existing_state(settings)
    if not ciphertexts:
        return
    try:
        fernet = Fernet(raw.strip())
    except (ValueError, TypeError, binascii.Error):
        raise SecretKeyError("服务密钥格式无效") from None
    for _key, value in ciphertexts:
        if not isinstance(value, str):
            raise SecretKeyError("既有密文格式无效")
        try:
            plain = fernet.decrypt(value.strip().encode("ascii"))
            plain.decode("utf-8")
        except (InvalidToken, ValueError, TypeError, UnicodeError, binascii.Error):
            raise SecretKeyError("服务密钥与既有密文不匹配") from None


def _existing_secret_state() -> tuple[bool, bool]:
    """Return (initialized_marker, has_existing_credentials_or_ciphertext).

    Called only while the key file is absent. If the database cannot be read
    we fail closed instead of guessing that this is a fresh installation.
    """
    settings = _read_existing_settings_readonly()
    if settings is None:
        raise SecretKeyError("无法确认密钥状态")
    marker, existing, _ciphertexts = _classify_existing_state(settings)
    return marker, existing


def secret_key_available() -> bool:
    """Cheap readiness check: key file exists, is private and has valid format.

    Does not decrypt settings or probe external services.  Startup preflight
    performs the one-time ciphertext/credential verification.
    """
    try:
        _read_existing_secret_key(allow_missing=False)
        return True
    except SecretKeyError:
        return False


def preflight_startup() -> bytes:
    """Validate/initialize the service key before any SQLite migration/write.

    Existing keys are checked for permissions/format and, when known Fernet
    ciphertext exists, verified against that ciphertext in a read-only
    transaction.  A missing key is created only when no existing credential,
    marker or ciphertext state is present.  The marker write is deferred until
    after db.init_db() so a failing startup leaves the database untouched.
    """
    with _secret_key_lock:
        raw = _read_existing_secret_key(allow_missing=True)
        settings = _read_existing_settings_readonly()
        if raw is None:
            # Another process may have published the key between the two reads;
            # re-check before treating credential/marker state as an orphan.
            raw = _read_existing_secret_key(allow_missing=True)
        if raw is not None:
            if settings is not None:
                _validate_existing_ciphertexts(raw, settings)
            return raw
        if settings is not None:
            marker, existing, _ciphertexts = _classify_existing_state(settings)
            if marker or existing:
                raise SecretKeyError("检测到已有加密或凭据状态，但服务密钥缺失")
        return _create_secret_key_atomic()


def _mark_secret_key_initialized(*, force: bool = False) -> None:
    marker_key = str(config.DB_PATH)
    if not force and marker_key in _secret_key_marker_done:
        return
    try:
        with db.session() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO settings(key, value, updated_at) VALUES(?,?,?)",
                (_SECRET_KEY_MARKER, json.dumps(1), int(time.time())),
            )
    except Exception as exc:  # noqa: BLE001 - valid key remains usable; credentials still guard loss
        logger.warning("secret key initialization marker could not be persisted: %s", type(exc).__name__)
        return
    _secret_key_marker_done.add(marker_key)


def _create_secret_key_atomic() -> bytes:
    """Publish a fresh key atomically without ever replacing an existing file."""
    key = Fernet.generate_key()
    parent = config.SECRET_PATH.parent
    parent.mkdir(parents=True, exist_ok=True)
    tmp_fd = -1
    tmp_name = ""
    try:
        tmp_fd, tmp_name = tempfile.mkstemp(prefix=".secret.key.", suffix=".tmp", dir=str(parent))
        os.fchmod(tmp_fd, 0o600)
        view = memoryview(key)
        while view:
            written = os.write(tmp_fd, view)
            if written <= 0:
                raise OSError("short write")
            view = view[written:]
        os.fsync(tmp_fd)
        os.close(tmp_fd)
        tmp_fd = -1
        try:
            os.link(tmp_name, config.SECRET_PATH)
        except FileExistsError:
            # A concurrent initializer won the race. Read and validate its key.
            existing = _read_existing_secret_key()
            if existing is None:
                raise SecretKeyError("服务密钥缺失")
            return existing
        except OSError as exc:
            if exc.errno not in (errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EXDEV):
                raise SecretKeyError("无法创建服务密钥") from None
            raise SecretKeyError("无法原子创建服务密钥") from None
        try:
            dir_fd = os.open(str(parent), os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
        return key
    except SecretKeyError:
        raise
    except OSError:
        raise SecretKeyError("无法创建服务密钥") from None
    finally:
        if tmp_fd >= 0:
            try:
                os.close(tmp_fd)
            except OSError:
                pass
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except FileNotFoundError:
                pass
            except OSError:
                pass


def ensure_secret_key() -> bytes:
    """Return the validated service key, initializing it only for a fresh install.

    Existing valid keys are never rewritten. A missing key is only created when
    there is no marker, credential or encrypted setting that could be orphaned;
    otherwise this raises SecretKeyError and callers fail closed.
    """
    with _secret_key_lock:
        raw = _read_existing_secret_key(allow_missing=True)
        if raw is not None:
            _mark_secret_key_initialized()
            return raw
        marker, existing = _existing_secret_state()
        if marker or existing:
            raw = _read_existing_secret_key(allow_missing=True)
            if raw is not None:
                _mark_secret_key_initialized()
                return raw
            raise SecretKeyError("检测到已有加密或凭据状态，但服务密钥缺失")
        raw = _create_secret_key_atomic()
        _mark_secret_key_initialized(force=True)
        return raw


def signing_key() -> bytes:
    """Raw key bytes for HMAC callers; never falls back to a fixed value."""
    return ensure_secret_key()


def _load_all() -> dict[str, Any]:
    with db.session() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    out: dict[str, Any] = {}
    for row in rows:
        try:
            out[row["key"]] = json.loads(row["value"])
        except json.JSONDecodeError:
            out[row["key"]] = row["value"]
    return out


def invalidate() -> None:
    """丢掉设置快照；下一次 get_all() 重新加载。"""
    global _cache
    with _cache_lock:
        _cache = None


def _fernet() -> Fernet:
    global _fernet_cached
    raw = ensure_secret_key()
    with _fernet_lock:
        if _fernet_cached is not None and _fernet_cached[0] == raw:
            return _fernet_cached[1]
        try:
            key = Fernet(raw.strip())
        except (ValueError, TypeError, binascii.Error):
            raise SecretKeyError("服务密钥格式无效") from None
        _fernet_cached = (raw, key)
        return key


def encrypt(plain: str) -> str:
    if not plain:
        return ""
    return _fernet().encrypt(plain.encode("utf-8")).decode("ascii")


def decrypt(token: str) -> str:
    if not token:
        return ""
    try:
        return _fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        return ""


def get_all() -> dict[str, Any]:
    global _cache
    snapshot = _cache
    if snapshot is None:
        with _cache_lock:
            if _cache is None:
                _cache = _load_all()
            snapshot = _cache
    # 浅拷贝：public_settings() 会 pop 敏感键，不能污染缓存
    return dict(snapshot)


def get(key: str, default: Any = None) -> Any:
    return get_all().get(key, default)


def int_setting(key: str, default: int, lo: int, hi: int) -> int:
    """取一个整型设置并钳到 ``[lo, hi]``。

    注意 ``or default`` 的语义：**存进去的 0 会落回 ``default``**。这是历史行为
    （早期所有开关都用 0/1，0 等同于「没配」），所以需要「0 有独立含义」的地方
    别用这个函数，自己写 ``int(get(key, default) or 0)``——例如
    ``proxy_pool._prune_hours()``（0 = 不清理）。

    ``proxy_pool`` 与 ``proxycore`` 曾经各有一份一模一样的实现。
    """
    try:
        value = int(get(key, default) or default)
    except (TypeError, ValueError):
        value = default
    return max(lo, min(hi, value))


def set_many(values: dict[str, Any]) -> None:
    now = int(time.time())
    with db.session() as conn:
        for key, value in values.items():
            conn.execute(
                "INSERT INTO settings(key, value, updated_at) VALUES(?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (key, json.dumps(value, ensure_ascii=False), now),
            )
    invalidate()


OBSOLETE_QBIT_KEYS = (
    "qbit.tags", "qbit.start_paused", "qbit.only_video", "qbit.drop_small_videos",
    "qbit.small_video_mb", "qbit.max_active", "qbit.global_dl_limit",
    "qbit.applied_max_active", "qbit.applied_global_limit", "qbit.orig_max_active",
    "qbit.orig_global_limit",
)


def public_settings() -> dict[str, Any]:
    """Settings safe to hand to the browser (never a password / hash / key)."""
    data = get_all()
    password_enc = data.pop("qbit.password_enc", None)
    api_key_enc = data.pop("qbit.api_key_enc", None)
    password_hash = data.pop("auth.password_hash", None)
    javdb_password = data.pop("javdb.password_enc", None)
    javdb_cookie = data.pop("javdb.cookie_enc", None)
    token = str(data.pop("auth.token", "") or "")
    for key in OBSOLETE_QBIT_KEYS:
        data.pop(key, None)
    data["qbit.legacy_ignored"] = True
    data["qbit.password_set"] = bool(password_enc)
    data["qbit.api_key_set"] = bool(api_key_enc)
    # 访问口令本身不回给浏览器，只回「有没有设」
    data["auth.token_set"] = bool(token)
    # 登录密码只回「有没有设过」
    data["auth.password_set"] = bool(password_hash)
    data["auth.username"] = str(data.get("auth.username") or "admin")
    # JavDB：密码与 Cookie 都不回显，只回状态
    data["javdb.password_set"] = bool(javdb_password)
    data["javdb.cookie_set"] = bool(javdb_cookie)
    data["javdb.cookie_at"] = int(data.get("javdb.cookie_at") or 0)
    # 代理内核的控制面密钥只在后端用，浏览器只需要知道「有没有生成」
    core_secret = data.pop("net.core_secret", "")
    data["net.core_secret_set"] = bool(core_secret)
    # 外部 API 候选连接：元数据走独立接口，令牌只回「有没有设置」
    data.pop("external_api.candidate", None)
    ext_token = str(data.pop("external_api.token_enc", "") or "")
    data["external_api.token_set"] = bool(ext_token)
    data.pop(_SECRET_KEY_MARKER, None)
    return data


def qbit_api_key() -> str:
    """qBittorrent API key（>=5.2 在 WebUI 里生成，形如 qbt_xxx）。"""
    data = get_all()
    return decrypt(str(data.get("qbit.api_key_enc") or ""))


def qbit_credentials() -> tuple[str, str, str]:
    data = get_all()
    return (
        str(data.get("qbit.url") or "http://127.0.0.1:8080"),
        str(data.get("qbit.username") or "admin"),
        decrypt(str(data.get("qbit.password_enc") or "")),
    )


# ---------------------------------------------------------------------------
# qBittorrent 目标配置快照 / 配置版本（v2026-12-17m）
#
# 发送链路不能在开始时用调用方自报的 client 属性算指纹，再用同一份自报数据
# 做「没变」检查——那样设置页改了目标也拦不住。这里从持久化设置生成一份权威
# 快照，并用 secret.key 做 HMAC，得到不可逆、不含明文的 target_fp / auth_fp /
# config_fp，供发送临界区在开始、最后 await、提交许可和 add 边界反复比对。
# ---------------------------------------------------------------------------

def normalize_qbit_url(url: str) -> str:
    from .security import normalize_base_url
    raw = str(url or "").strip()
    if not raw:
        raw = "http://127.0.0.1:8080"
    try:
        return normalize_base_url(raw)
    except ValueError:
        return raw.rstrip("/")


def _config_hmac_key() -> bytes:
    # 与认证/加密共用同一个经过校验的服务密钥；缺失或损坏时 fail closed，
    # 绝不回退到固定常量。启动阶段已经完成初始化，正常请求不会创建新文件。
    raw = ensure_secret_key().strip()
    return hashlib.sha256(raw + b"suk.qbit.config.v1").digest()


def _config_digest(kind: str, payload: str) -> str:
    msg = ("suk-qbit-config-v1:" + kind + ":" + payload).encode("utf-8")
    return hmac.new(_config_hmac_key(), msg, hashlib.sha256).hexdigest()[:32]


def qbit_config_snapshot() -> dict[str, Any]:
    """Authoritative qBittorrent destination + credential revision.

    返回值含明文口令，只允许后端内部使用；对外只暴露 *_fp 摘要。
    """
    data = get_all()
    raw_url = str(data.get("qbit.url") or "http://127.0.0.1:8080")
    url = normalize_qbit_url(raw_url)
    username = str(data.get("qbit.username") or "admin")
    password = decrypt(str(data.get("qbit.password_enc") or ""))
    api_key = decrypt(str(data.get("qbit.api_key_enc") or ""))
    auth_mode = "api_key" if api_key else "password"
    savepath = str(data.get("qbit.savepath") or "")
    category = str(data.get("qbit.category") or "")
    target_payload = json.dumps(
        {"v": 1, "url": url, "savepath": savepath, "category": category},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )
    auth_payload = json.dumps(
        {"v": 1, "username": username, "password": password,
         "api_key": api_key, "auth_mode": auth_mode},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )
    target_fp = _config_digest("target", target_payload)
    auth_fp = _config_digest("auth", auth_payload)
    config_fp = _config_digest("config", target_fp + "." + auth_fp)
    return {
        "url": url,
        "raw_url": raw_url,
        "username": username,
        "password": password,
        "api_key": api_key,
        "auth_mode": auth_mode,
        "savepath": savepath,
        "category": category,
        "target": {"qbit_url": url, "savepath": savepath, "category": category},
        "target_fp": target_fp,
        "auth_fp": auth_fp,
        "config_fp": config_fp,
    }


def qbit_client_matches(client: Any, snapshot: dict[str, Any] | None = None) -> bool:
    """True when the client about to be used still matches current settings.

    只比较归一化后的 URL、生效认证方式与对应凭据；测试替身没有完整属性时
    放行，由快照指纹门（每次重新取设置）负责兜底。
    """
    snap = snapshot or qbit_config_snapshot()
    attrs = ("base_url", "password", "api_key")
    if not any(hasattr(client, attr) for attr in attrs):
        return True
    try:
        client_url = normalize_qbit_url(str(getattr(client, "base_url", "") or ""))
    except Exception:  # noqa: BLE001
        return False
    if client_url != snap["url"]:
        return False
    username = str(getattr(client, "username", "") or "")
    if username and username != snap["username"]:
        return False
    api_key = str(getattr(client, "api_key", "") or "")
    password = str(getattr(client, "password", "") or "")
    mode = "api_key" if api_key else "password"
    if mode != snap["auth_mode"]:
        return False
    if api_key != snap["api_key"]:
        return False
    if mode == "password" and password != snap["password"]:
        return False
    return True
