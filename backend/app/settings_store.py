from __future__ import annotations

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
