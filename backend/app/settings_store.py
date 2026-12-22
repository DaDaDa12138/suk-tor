from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
import time
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from . import config, db

# 设置读得非常频繁：health.snapshot() 一次要读 16 次，auth 每个请求还要读 1–2 次。
# 全表 SELECT + 逐行 json.loads 约 0.5ms，放大后能占满一次健康检查的 80%。
# 缓存由 set_many() 主动失效；直接改库（迁移/测试）请调用 invalidate()。
_cache_lock = threading.Lock()
_cache: dict[str, Any] | None = None
_fernet_lock = threading.Lock()
_fernet_cached: tuple[tuple[int, int], Fernet] | None = None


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
    path = config.SECRET_PATH
    with _fernet_lock:
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(Fernet.generate_key())
            os.chmod(path, 0o600)
        stat = path.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
        if _fernet_cached is not None and _fernet_cached[0] == stamp:
            return _fernet_cached[1]
        key = Fernet(path.read_bytes().strip())
        _fernet_cached = (stamp, key)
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
    # 只读取、不在快照里创建 secret.key：创建文件会改变 auth._sign_key()
    # 的缓存指纹，可能让同一请求内刚签发的 scope token 验签失败。
    try:
        raw = config.SECRET_PATH.read_bytes().strip()
    except FileNotFoundError:
        raw = b"suk"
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
