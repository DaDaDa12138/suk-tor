from __future__ import annotations

import math
from typing import Any

from fastapi import APIRouter, HTTPException

from .. import deferred, feed, net, qbit, security, settings_store, translate_worker, translator
from . import downloads as downloads_api

router = APIRouter()

# Keys the UI is allowed to write, with their expected python type.
EDITABLE: dict[str, type] = {
    "qbit.url": str,
    "qbit.username": str,
    "qbit.category": str,
    "qbit.savepath": str,
    "qbit.trackers": str,
    "gallery.enabled": bool,
    "gallery.max_images": int,
    "qbit.deferred_enabled": bool,
    "qbit.deferred_min_seeders": int,
    "qbit.deferred_interval": int,
    "qbit.deferred_days": int,
    "db.retain_days": int,
    "db.backup_keep": int,
    "db.backup_hours": int,
    "db.backup_media": int,
    "db.backup_max_mb": int,
    "net.proxy_enabled": bool,
    "net.sub_url": str,
    "net.sub_hours": int,
    "net.node_filter": str,
    "net.slots": int,
    "net.proxy_hosts": str,
    "net.proxy_parallel": int,
    "net.proxy_cooldown_sec": int,
    "net.rotate_on_block": bool,
    "net.rotate_per_min": int,
    "net.extra_proxies": str,
    "net.slot_port_base": int,
    "net.core_port": int,
    "net.max_delay_ms": int,
    "net.sweep_limit": int,
    "net.sweep_parallel": int,
    "net.sweep_hours": int,
    "net.sweep_auto": bool,
    "net.sweep_url": str,
    "net.block_after_fails": int,
    "net.unblock_hours": int,
    "net.prune_hours": int,
    "rating.enabled": bool,
    "rating.interval_sec": int,
    "rating.batch": int,
    "rating.delay_ms": int,
    "rating.daily_budget": int,
    "rating.ttl_days": int,
    "rating.error_ttl_days": int,
    "auth.token": str,
    "auth.enabled": bool,
    "feed.interval_sec": int,
    "feed.max_items": int,
    "feed.skip_downloaded": bool,
    "feed.skip_log_days": int,
    "feed.javdb_min_year": int,
    "feed.javdb_interval_sec": int,
    "feed.javbus_interval_sec": int,
    "feed.nyaa_pages": int,
    "translate.enabled": bool,
    "translate.provider": str,
    "translate.endpoint": str,
    "translate.target": str,
    "translate.batch": int,
    "translate.delay_sec": float,
    "translate.fallback": str,
    "feed.url": str,
    "cover.delay_sec": float,
    "cover.workers": int,
    "ui.blur": bool,
    "ui.page_size": int,
    "notify.enabled": bool,
    "notify.on_new": bool,
    "notify.on_done": bool,
    "notify.webhook": str,
    "notify.telegram": str,
    "notify.bark": str,
}


def _coerce(key: str, value: Any) -> Any:
    want = EDITABLE[key]
    if want is bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.lower() in ("1", "true", "yes", "on")
        return bool(value)
    if want is int:
        if isinstance(value, bool):
            raise HTTPException(status_code=400, detail=f"设置项 {key} 必须是整数")
        try:
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError("non-finite")
            return int(value)
        except (TypeError, ValueError, OverflowError):
            raise HTTPException(status_code=400, detail=f"设置项 {key} 必须是整数") from None
    if want is float:
        if isinstance(value, bool):
            raise HTTPException(status_code=400, detail=f"设置项 {key} 必须是数字")
        try:
            parsed = float(value)
        except (TypeError, ValueError, OverflowError):
            raise HTTPException(status_code=400, detail=f"设置项 {key} 必须是数字") from None
        if not math.isfinite(parsed):
            raise HTTPException(status_code=400, detail=f"设置项 {key} 必须是有限数字")
        return parsed
    return str(value)


def _validate_trackers(value: Any) -> str:
    lines = [line.strip() for line in str(value or "").splitlines() if line.strip()]
    if len(lines) > 40:
        raise ValueError("最多 40 个 tracker")
    for line in lines:
        if not (line.startswith("udp://") or line.startswith("http://") or line.startswith("https://")):
            raise ValueError(f"tracker 地址要以 udp:// 或 http(s):// 开头：{line}")
    return "\n".join(lines)


def _validate(key: str, value: Any) -> Any:
    if key == "qbit.url":
        try:
            return security.normalize_base_url(str(value))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"qBittorrent 地址无效: {exc}") from exc
    if key == "feed.url":
        url = str(value).strip()
        if not url.startswith(("http://", "https://")):
            raise HTTPException(status_code=400, detail="RSS 地址必须以 http:// 或 https:// 开头")
        return url
    if key == "feed.interval_sec":
        return max(60, min(86400, int(value)))
    if key == "feed.javdb_interval_sec":
        return max(1800, min(86400, int(value)))
    if key == "feed.javbus_interval_sec":
        return max(1800, min(86400, int(value)))
    if key == "feed.nyaa_pages":
        # sukebei RSS 一页 75 条；页数越多抓取越全，但也越慢
        return max(1, min(3, int(value)))
    if key == "feed.max_items":
        # 0 = 只抓 RSS；正数 = 用列表页往回补到这个条数
        return max(0, min(5000, int(value)))
    if key == "feed.skip_log_days":
        # 跳过记录只用于解释「为什么没出现」，过期就清掉
        return max(0, min(3650, int(value)))
    if key == "feed.javdb_min_year":
        # 0 = 不过滤；否则只看这年（含）以后发售的片
        return max(0, min(2100, int(value)))
    if key == "cover.workers":
        return max(1, min(6, int(value)))
    if key == "cover.delay_sec":
        return max(0.5, min(30.0, float(value)))
    if key == "ui.page_size":
        return max(12, min(200, int(value)))
    if key == "qbit.savepath":
        return str(value).strip()
    if key == "qbit.trackers":
        try:
            return _validate_trackers(value)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    if key in ("notify.webhook", "notify.bark"):
        url = str(value).strip()
        if url and not url.startswith(("http://", "https://")):
            raise HTTPException(status_code=400, detail="通知地址必须以 http:// 或 https:// 开头")
        return url.rstrip("/")
    if key == "auth.token":
        value = (value or "").strip()
        if value and len(value) < 6:
            raise HTTPException(status_code=400, detail="访问口令至少 6 位（留空 = 关闭）")
        return value
    if key == "db.retain_days":
        value = int(value or 0)
        if value < 0 or value > 3650:
            raise HTTPException(status_code=400, detail="保留天数应在 0..3650（0 = 永久保留）")
        return value
    if key == "db.backup_keep":
        value = int(value or 0)
        if value < 0 or value > 60:
            raise HTTPException(status_code=400, detail="备份保留份数应在 0..60（0 = 关闭自动备份）")
        return value
    if key == "db.backup_hours":
        value = int(value or 0)
        if value < 0 or value > 720:
            raise HTTPException(status_code=400, detail="备份间隔应在 0..720 小时（0 = 关闭自动备份）")
        return value
    if key == "db.backup_media":
        value = int(value or 0)
        if value not in (0, 1):
            raise HTTPException(status_code=400, detail="「备份含封面」只能是 0 或 1")
        return value
    if key == "db.backup_max_mb":
        value = int(value or 0)
        if value < 0 or value > 200000:
            raise HTTPException(status_code=400, detail="备份总量上限应在 0..200000 MB（0 = 不限）")
        return value
    if key == "net.sub_url":
        url = str(value or "").strip()
        if url and not url.startswith(("http://", "https://")):
            raise HTTPException(status_code=400, detail="订阅链接要以 http:// 或 https:// 开头")
        return url
    if key == "net.extra_proxies":
        lines = [item.strip() for item in str(value or "").replace(",", "\n").splitlines() if item.strip()]
        if len(lines) > 20:
            raise HTTPException(status_code=400, detail="外部代理最多 20 条")
        for item in lines:
            if "://" in item and not item.startswith(("http://", "https://", "socks5://")):
                raise HTTPException(status_code=400, detail=f"只支持 http:// 或 socks5:// 代理：{item}")
        return "\n".join(lines)
    if key == "net.sub_hours":
        value = int(value or 6)
        if value < 1 or value > 168:
            raise HTTPException(status_code=400, detail="订阅刷新间隔应在 1..168 小时")
        return value
    if key == "net.slots":
        value = int(value or 8)
        if value < 1 or value > 8:
            raise HTTPException(status_code=400, detail="槽位数量应在 1..8")
        return value
    if key == "net.proxy_parallel":
        value = int(value or 4)
        if value < 1 or value > 8:
            raise HTTPException(status_code=400, detail="并发抓取数应在 1..8")
        return value
    if key == "net.proxy_cooldown_sec":
        value = int(value or 1800)
        if value < 60 or value > 86400:
            raise HTTPException(status_code=400, detail="冷却时间应在 60..86400 秒")
        return value
    if key == "net.rotate_per_min":
        value = int(value or 20)
        if value < 1 or value > 120:
            raise HTTPException(status_code=400, detail="每分钟换节点次数应在 1..120")
        return value
    if key == "net.slot_port_base":
        value = int(value or 17901)
        if value < 1024 or value > 60000:
            raise HTTPException(status_code=400, detail="槽位起始端口应在 1024..60000")
        return value
    if key == "net.core_port":
        value = int(value or 19090)
        if value < 1024 or value > 65000:
            raise HTTPException(status_code=400, detail="控制面端口应在 1024..65000")
        return value
    if key == "net.max_delay_ms":
        value = int(value or 3000)
        if value < 200 or value > 60000:
            raise HTTPException(status_code=400, detail="「太慢」的界线应在 200..60000 毫秒")
        return value
    if key == "net.sweep_limit":
        value = int(value or 150)
        if value < 1 or value > 2000:
            raise HTTPException(status_code=400, detail="每轮测活节点数应在 1..2000")
        return value
    if key == "net.sweep_parallel":
        value = int(value or 16)
        if value < 1 or value > 64:
            raise HTTPException(status_code=400, detail="测活并发应在 1..64")
        return value
    if key == "net.sweep_hours":
        value = int(value or 2)
        if value < 1 or value > 168:
            raise HTTPException(status_code=400, detail="自动测活间隔应在 1..168 小时")
        return value
    if key == "net.block_after_fails":
        value = int(value or 1)
        if value < 1 or value > 10:
            raise HTTPException(status_code=400, detail="连续失败几次才拉黑应在 1..10")
        return value
    if key == "net.unblock_hours":
        value = int(value or 12)
        if value < 1 or value > 720:
            raise HTTPException(status_code=400, detail="拉黑多久后复检应在 1..720 小时")
        return value
    if key == "net.prune_hours":
        value = int(value or 24)
        if value < 0 or value > 720:
            raise HTTPException(status_code=400, detail="清理失效节点的间隔应在 0..720 小时（0 = 不清理）")
        return value
    if key == "net.sweep_url":
        url = str(value or "").strip()
        if url and not url.startswith(("http://", "https://")):
            raise HTTPException(status_code=400, detail="测活目标要以 http:// 或 https:// 开头")
        return url
    if key == "rating.interval_sec":
        value = int(value or 600)
        if value < 60 or value > 86400:
            raise HTTPException(status_code=400, detail="评分补抓间隔应在 60..86400 秒")
        return value
    if key == "rating.batch":
        value = int(value or 15)
        if value < 1 or value > 200:
            raise HTTPException(status_code=400, detail="每轮补抓数量应在 1..200")
        return value
    if key == "rating.delay_ms":
        value = int(value or 4000)
        if value < 1000 or value > 60000:
            raise HTTPException(status_code=400, detail="评分请求间隔应在 1000..60000 毫秒")
        return value
    if key == "rating.daily_budget":
        value = int(value or 0)
        if value < 0 or value > 5000:
            raise HTTPException(status_code=400, detail="每日请求预算应在 0..5000（0 = 不补抓）")
        return value
    if key == "rating.error_ttl_days":
        value = int(value or 0)
        if value < 0 or value > 3650:
            raise HTTPException(400, "失败番号的重试间隔应在 0..3650 天（0 = 永不重试）")
        return value
    if key == "rating.ttl_days":
        value = int(value or 30)
        if value < 1 or value > 3650:
            raise HTTPException(status_code=400, detail="评分有效期应在 1..3650 天")
        return value
    if key == "gallery.max_images":
        value = int(value or 10)
        if value < 1 or value > 30:
            raise HTTPException(status_code=400, detail="图集张数应在 1..30")
        return value
    if key == "qbit.deferred_min_seeders":
        value = int(value or 0)
        if value < 1 or value > 20:
            raise HTTPException(status_code=400, detail="候补做种阈值应在 1..20")
        return value
    if key == "qbit.deferred_interval":
        value = int(value or 0)
        if value < 1 or value > 1440:
            raise HTTPException(status_code=400, detail="候补复检间隔应在 1..1440 分钟")
        return value
    if key == "qbit.deferred_days":
        value = int(value or 0)
        if value < 1 or value > 30:
            raise HTTPException(status_code=400, detail="候补保留天数应在 1..30")
        return value
    if key == "notify.telegram":
        raw = str(value).strip()
        if raw and "|" not in raw:
            raise HTTPException(status_code=400, detail="Telegram 填 bot_token|chat_id")
        return raw
    if key == "translate.provider":
        provider = str(value or "").strip().lower()
        if provider not in translator.PROVIDERS:
            raise HTTPException(status_code=400, detail=f"翻译通道只能是 {'/'.join(translator.PROVIDERS)}")
        return provider
    if key == "translate.target":
        target = str(value or "").strip()
        if target not in translator.TARGETS:
            raise HTTPException(status_code=400, detail="目标语言只能是 zh-Hans 或 zh-Hant")
        return target
    if key == "translate.endpoint":
        url = str(value or "").strip()
        if not url.startswith(("http://", "https://")):
            raise HTTPException(status_code=400, detail="翻译端点必须以 http:// 或 https:// 开头")
        return url
    if key == "translate.batch":
        return max(1, min(50, int(value or 20)))
    if key == "translate.delay_sec":
        return max(0.2, min(10.0, float(value or 1.0)))
    if key == "translate.fallback":
        names = [x.strip().lower() for x in str(value or "").split(",") if x.strip()]
        bad = [x for x in names if x not in translator.FALLBACKS]
        if bad:
            raise HTTPException(
                status_code=400,
                detail=f"备用通道只能填 {'/'.join(translator.FALLBACKS)}（逗号分隔，留空 = 关闭）",
            )
        return ",".join(dict.fromkeys(names))
    return value


@router.get("/api/settings")
async def get_settings() -> dict[str, Any]:
    return {"settings": settings_store.public_settings(), "editable": sorted(EDITABLE)}


@router.put("/api/settings")
async def put_settings(body: dict[str, Any]) -> dict[str, Any]:
    updates: dict[str, Any] = {}
    for key, value in body.items():
        if key in ("qbit.password", "qbit.api_key"):
            continue
        if key in settings_store.OBSOLETE_QBIT_KEYS:
            # 旧客户端可能仍带这些字段：不再管理远端 qB 配置，静默忽略。
            continue
        if key not in EDITABLE:
            raise HTTPException(status_code=400, detail=f"未知设置项: {key}")
        updates[key] = _validate(key, _coerce(key, value))

    if "qbit.password" in body:
        password = body.get("qbit.password")
        if not isinstance(password, str):
            raise HTTPException(status_code=400, detail="设置项 qbit.password 必须是字符串")
        if password.strip():
            updates["qbit.password_enc"] = settings_store.encrypt(password.strip())
            updates["qbit.password_set"] = "1"

    if "qbit.api_key" in body:
        api_key = body.get("qbit.api_key")
        if not isinstance(api_key, str):
            raise HTTPException(status_code=400, detail="设置项 qbit.api_key 必须是字符串")
        # 空字符串 = 清掉密钥，回到用户名密码模式；未提交该键 = 保持原值。
        updates["qbit.api_key_enc"] = settings_store.encrypt(api_key.strip()) if api_key.strip() else ""

    if updates:
        # Serialize config writes with the smart-submit critical section: a
        # send that already passed its last gate must not add a torrent with
        # a destination/credential snapshot that changed in between.
        async with deferred.mutation_lock():
            settings_store.set_many(updates)
            downloads_api.reset_shared()
        if "feed.url" in updates or "feed.interval_sec" in updates:
            feed.wake()
        if any(key.startswith("translate.") for key in updates):
            translate_worker.reset_pause()
            if settings_store.get("translate.enabled") and translator.settings()["provider"] != "off":
                translate_worker.enqueue_sources(5000)
    return {"ok": True, "settings": settings_store.public_settings(), "limits": None}


@router.post("/api/settings/test-qbit")
async def test_qbit(body: dict[str, Any] | None = None) -> dict[str, Any]:
    body = body or {}
    url = body.get("url") or None
    username = body.get("username") or None
    password = body.get("password")
    api_key = body.get("api_key")
    if url:
        try:
            url = security.normalize_base_url(str(url))
        except ValueError as exc:
            return {"ok": False, "error": f"地址无效: {exc}"}
    settings = settings_store.get_all()
    stored_username = str(settings.get("qbit.username") or "")
    stored_password = settings_store.decrypt(str(settings.get("qbit.password_enc") or ""))
    stored_api_key = settings_store.qbit_api_key()
    requested_password = password.strip() if isinstance(password, str) else ""
    requested_api_key = api_key.strip() if isinstance(api_key, str) else ""
    # 与设置表单一致：本次填写的非空值优先，留空/未提供则沿用已存值。
    effective_password = requested_password or stored_password
    effective_api_key = requested_api_key or stored_api_key
    effective_username = username or stored_username
    result = await qbit.probe(
        url=url,
        username=username,
        password=effective_password,
        api_key=effective_api_key,
    )
    if result.get("ok"):
        client = qbit.QbitClient(
            result["url"],
            effective_username,
            effective_password,
            effective_api_key,
        )
        try:
            cats = await client.categories()
            result["categories"] = sorted(cats.keys())
            result["save_path"] = (cats.get(str(settings.get("qbit.category") or "")) or {}).get("savePath")
        except qbit.QbitError as exc:
            result["categories_error"] = redact.sanitize_error(str(exc))
        finally:
            await client.close()
    return result


@router.post("/api/settings/test-notify")
async def test_notify() -> dict[str, Any]:
    """给已配置的通道发一条测试消息。"""
    from .. import notify

    result = await notify.send(
        "test", "Suk 测试通知", "如果你看到这条，说明通知通道已经通了。", ref=""
    )
    return result


@router.post("/api/settings/test-feed")
async def test_feed(body: dict[str, Any] | None = None) -> dict[str, Any]:
    body = body or {}
    url = str(body.get("url") or settings_store.get("feed.url") or "")
    if not url.startswith(("http://", "https://")):
        return {"ok": False, "error": "RSS 地址必须以 http:// 或 https:// 开头"}
    try:
        body_bytes, _, _ = await net.get(url, delay=0.0, max_bytes=4 * 1024 * 1024)
        items = feed.parse_rss(body_bytes.decode("utf-8", "replace"))
        return {
            "ok": True,
            "count": len(items),
            "sample": [i["title"] for i in items[:3]],
        }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}
