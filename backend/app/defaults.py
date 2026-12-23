"""设置的默认值表。

集中在一处，`settings_store` 据此判断「这个键存在但用户没改过」。
"""

from __future__ import annotations

from typing import Any

from . import config

DEFAULTS: dict[str, Any] = {
    "qbit.url": "http://127.0.0.1:8080",
    "qbit.username": "admin",
    "qbit.password_enc": "",
    "qbit.api_key_enc": "",
    "qbit.category": "suk",
    "qbit.savepath": str(config.DOWNLOAD_DIR),
    "qbit.trackers": "",
    "gallery.enabled": True,
    "gallery.max_images": 10,
    "qbit.deferred_enabled": True,
    "qbit.deferred_min_seeders": 2,
    "qbit.deferred_interval": 10,
    "qbit.deferred_days": 7,
    # v2026-12-21c：需确认候补超过这个天数自动软归档（可恢复，不删除数据）。
    "qbit.review_archive_days": 30,
    "db.retain_days": 0,
    # 每天自动打包一份数据库+封面+图集，保留最近 N 份（0 = 关掉自动备份）
    "db.backup_keep": 7,
    "db.backup_hours": 24,
    # 封面/画廊默认不进备份（占九成体积、可重抓）；backup_max_mb=0 表示只按份数保留
    "db.backup_media": 0,
    "db.backup_max_mb": 2000,
    "db.last_backup": 0,
    # JavDB 观众评分：抓取节奏压得很慢（搜索端点实测连打几次就 403）。
    # daily_budget 是「每天最多发几个请求」，0 = 只靠抓详情页时顺带存，不主动补。
    "rating.enabled": True,
    "rating.interval_sec": 600,
    "rating.batch": 15,
    "rating.delay_ms": 4000,
    "rating.daily_budget": 600,
    # 评分会随人数增加而变：ok 的记录超过这么多天就重新排队（0 = 永不刷新）
    "rating.ttl_days": 30,
    # 失败的番号不是终点：attempts 用完后再等这么多天才重试一次（0 = 永不重试）。
    # 数据源的标题会写错（STD-02EXSP 的页面是 STD-026），笔误不该让一条记录永久死亡。
    "rating.error_ttl_days": 30,
    "rating.backoff_until": 0,
    "rating.backoff_hits": 0,
    "rating.used_day": 0,
    "rating.used_today": 0,
    # 自带代理池：设置页贴一条 Clash 订阅，项目自己拉起 mihomo 内核，
    # 展开成 N 个本地 HTTP 槽位（127.0.0.1:17901..），按域名白名单分流抓取。
    "net.proxy_enabled": False,
    "net.sub_url": "",
    "net.sub_hours": 6,
    "net.node_filter": "",
    "net.slots": 8,
    "net.proxy_hosts": "javdb.com,jdbstatic.com",
    "net.proxy_parallel": 4,
    "net.proxy_cooldown_sec": 1800,
    "net.rotate_on_block": True,
    "net.rotate_per_min": 20,
    "net.extra_proxies": "",
    "net.core_secret": "",
    "net.core_port": 19090,
    "net.slot_port_base": 17901,
    # 节点测活：定时用 mihomo 的 delay 接口给每个节点打分，死掉或太慢的直接拉黑，
    # 选路时跳过。max_delay_ms 是「响应慢」的界线，sweep_limit 是每轮测多少个
    # （2864 个节点全测要十几分钟，所以一轮只测最久没测的那批）。
    "net.max_delay_ms": 3000,
    "net.sweep_limit": 150,
    "net.sweep_parallel": 16,
    "net.sweep_hours": 2,
    "net.sweep_auto": True,
    "net.sweep_url": "https://javdb.com/robots.txt",
    "net.block_after_fails": 1,
    "net.last_sweep": 0,
    "net.unblock_hours": 12,
    "net.prune_hours": 24,
    "net.last_prune": 0,
    "feed.url": config.DEFAULT_RSS,
    "feed.interval_sec": 600,
    "feed.max_items": 300,
    "feed.javdb_interval_sec": 3600,
    "feed.javbus_interval_sec": 21600,
    "feed.nyaa_pages": 2,
    "feed.skip_downloaded": True,
    "feed.skip_log_days": 30,
    # JavDB 列表里老片会被「补种 / 中字 / 无码破解」重新顶到第一页：设了年份就只收这年之后的
    "feed.javdb_min_year": 0,
    "translate.enabled": True,
    "translate.provider": "oneshot",
    "translate.endpoint": "https://oneshot-free.www.deepl.com/v1/translate",
    "translate.target": "zh-Hans",
    "translate.batch": 10,
    "translate.delay_sec": 2.0,
    "translate.fallback": "mymemory,google",
    # v2026-12-21c：全局中文优先；单个来源可显式保留原文。
    "translate.title_policy": "zh",
    "translate.policy_version": 1,
    "translate.not_needed_marker": "not_needed",
    # Rust tracker scrape 影子对照（只比较，不参与排序/写库），默认关闭。
    "rust.scrape_shadow": False,
    "rust.scrape_bin": "",
    "cover.enabled": True,
    "cover.delay_sec": 2.0,
    "cover.workers": 3,
    "cover.strict_ssrf": False,
    "ui.blur": False,
    "ui.page_size": 48,
    "notify.enabled": False,
    "notify.on_new": True,
    "notify.on_done": True,
    "notify.webhook": "",
    "notify.telegram": "",
    "notify.bark": "",
    "auth.enabled": True,
    "auth.username": "admin",
    "auth.password_hash": "",
    "auth.session_epoch": 0,
    "auth.token": "",
    # auto：按请求协议决定；always/never 供反代或纯 HTTP 内网强制
    "auth.cookie_secure": "auto",
    # auto：只有来自 loopback/私网的对端才信任 X-Forwarded-For / -Proto
    "auth.trust_proxy": "auto",
    "javdb.username": "",
    "javdb.password_enc": "",
    "javdb.cookie_enc": "",
    "javdb.cookie_at": "0",
    "javdb.banned_at": "0",

    # ---- 运行时状态键（不是用户配置，但列在这里，`settings_store.get_all()`
    #      才有完整的键集合；否则运维查库时会以为这些值来路不明）
    "db.last_maintenance": 0,
    "qbit.applied_max_active": "",
    "qbit.applied_global_limit": "",
    "qbit.orig_max_active": "",
    "qbit.orig_global_limit": "",
}
