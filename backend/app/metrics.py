"""Prometheus 文本格式指标。

不做完整埋点（这个项目就一台机器、一个用户），只把"排查问题时真的会看"的
数字导出来：种子总数、封面进度、轮询成功/失败次数、下载次数、队列长度、
各图片站熔断状态。Grafana 里画个曲线就够了。
"""

from __future__ import annotations

import time

from . import (config, covers, db, feed, mem, notify, observability, repo, sources, translate_worker,
               translator, videofilter)

START = time.time()


def _esc(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def render() -> str:
    stats = repo.stats()
    feed_state = feed.status()
    # 抓取状态存在 feed_state 表里（每个源一行），这里取第一个启用源
    sources_list = sources.list_sources(only_enabled=True)
    source_url = sources_list[0]["url"] if sources_list else config.DEFAULT_RSS
    last_state = repo.feed_state(source_url) or {}
    cover_state = covers.status()
    lines: list[str] = []

    def metric(name: str, kind: str, help_text: str) -> None:
        lines.append(f"# HELP {name} {help_text}")
        lines.append(f"# TYPE {name} {kind}")

    def value(name: str, val: float, labels: str = "") -> None:
        suffix = f"{{{labels}}}" if labels else ""
        lines.append(f"{name}{suffix} {val}")

    metric("suk_up", "gauge", "进程存活（恒为 1）")
    value("suk_up", 1)

    metric("suk_uptime_seconds", "counter", "进程运行时长")
    value("suk_uptime_seconds", round(time.time() - START, 1))

    process = mem.snapshot()
    metric("suk_process_rss_bytes", "gauge", "Python 进程当前 RSS")
    value("suk_process_rss_bytes", int(process["rss_mb"] * 1024 * 1024))
    metric("suk_process_hwm_bytes", "gauge", "Python 进程历史峰值 RSS")
    value("suk_process_hwm_bytes", int(process["hwm_mb"] * 1024 * 1024))

    metric("suk_torrents", "gauge", "库里的种子数")
    value("suk_torrents", stats.get("total", 0), 'state="all"')
    value("suk_torrents", stats.get("with_cover", 0), 'state="with_cover"')
    value("suk_torrents", stats.get("pending_cover", 0), 'state="pending_cover"')

    metric("suk_feed_runs_total", "counter", "RSS 轮询成功次数")
    value("suk_feed_runs_total", feed_state.get("runs", 0))
    metric("suk_feed_failures_total", "counter", "RSS 轮询失败次数")
    value("suk_feed_failures_total", feed_state.get("fails", 0))
    metric("suk_feed_items", "gauge", "最近一次抓到的条目数")
    value("suk_feed_items", last_state.get("item_count") or 0)
    metric("suk_feed_age_seconds", "gauge", "距上次成功同步的秒数")
    last_ok = last_state.get("last_ok")
    value("suk_feed_age_seconds", int(time.time() - last_ok) if last_ok else -1)
    metric("suk_feed_next_delay_seconds", "gauge", "下一次轮询间隔（含失败退避）")
    value("suk_feed_next_delay_seconds", feed.next_delay())

    metric("suk_cover_queue", "gauge", "封面队列长度")
    value("suk_cover_queue", cover_state.get("queued", 0))
    metric("suk_covers_done_total", "counter", "封面成功次数")
    value("suk_covers_done_total", cover_state.get("done", 0))
    metric("suk_covers_failed_total", "counter", "封面失败次数")
    value("suk_covers_failed_total", cover_state.get("failed", 0))

    hosts = cover_state.get("hosts") or {}
    if hosts:
        metric("suk_cover_host_fails", "gauge", "各图片站连续失败次数（熔断计数）")
        for host, info in hosts.items():
            value("suk_cover_host_fails", info.get("fails", 0), f'host="{_esc(host)}"')
        metric("suk_cover_host_blocked_seconds", "gauge", "熔断剩余冷却秒数")
        for host, info in hosts.items():
            value(
                "suk_cover_host_blocked_seconds",
                info.get("blocked_for", 0),
                f'host="{_esc(host)}"',
            )

    with db.session() as conn:
        downloads = conn.execute("SELECT COUNT(*) AS c FROM download_log").fetchone()["c"]
        completed = conn.execute(
            "SELECT COUNT(*) AS c FROM download_log WHERE status='completed'"
        ).fetchone()["c"]
        hits = conn.execute("SELECT COUNT(*) AS c FROM rule_hits").fetchone()["c"]
    metric("suk_downloads_total", "counter", "累计加种次数")
    value("suk_downloads_total", downloads)
    metric("suk_downloads_completed", "gauge", "已完成下载数")
    value("suk_downloads_completed", completed)
    metric("suk_rule_hits_total", "counter", "规则命中记录数")
    value("suk_rule_hits_total", hits)

    filter_state = videofilter.status()
    metric("suk_videofilter_runs_total", "counter", "只下视频过滤执行次数")
    value("suk_videofilter_runs_total", filter_state.get("runs", 0))
    metric("suk_ad_video_max_bytes", "gauge", "广告小视频过滤阈值（0 = 关闭）")
    value("suk_ad_video_max_bytes", filter_state.get("ad_max_bytes", 0))
    notify_state = notify.status()
    metric("suk_notify_completed_total", "counter", "完成通知条数")
    value("suk_notify_completed_total", notify_state.get("completed", 0))

    tr_state = translator.status()
    tr_worker = translate_worker.status()
    metric("suk_translations_total", "gauge", "标题翻译按状态计数")
    for key in ("done", "pending", "skip", "failed", "giveup"):
        value("suk_translations_total", tr_state.get(key, 0), f'state="{key}"')
    metric("suk_translate_queued", "gauge", "翻译队列里等待的条数")
    value("suk_translate_queued", tr_worker.get("queued", 0))
    metric("suk_translate_batches_total", "counter", "翻译批次数")
    value("suk_translate_batches_total", tr_worker.get("runs", 0))
    metric("suk_translate_errors_total", "counter", "翻译失败条数")
    value("suk_translate_errors_total", tr_worker.get("failed", 0))

    http = observability.summary()
    metric("suk_http_requests_total", "counter", "按状态码分类的请求数")
    for bucket in ("2xx", "3xx", "4xx", "5xx"):
        value("suk_http_requests_total", http["requests"].get(bucket, 0), f'status="{bucket}"')
    metric("suk_http_route_requests_total", "counter", "按路由模板统计的请求数")
    for label, stat in http.get("routes", {}).items():
        method, _, route = label.partition(" ")
        value("suk_http_route_requests_total", stat["count"],
              f'method="{_esc(method)}",route="{_esc(route)}"')
    metric("suk_http_route_seconds_sum", "counter", "按路由模板统计的耗时之和（秒）")
    for label, stat in http.get("routes", {}).items():
        method, _, route = label.partition(" ")
        value("suk_http_route_seconds_sum", stat["seconds"],
              f'method="{_esc(method)}",route="{_esc(route)}"')
    metric("suk_http_slow_requests_total", "counter", "耗时超过 1 秒的请求数")
    value("suk_http_slow_requests_total", http["slow"])
    metric("suk_http_request_seconds_sum", "counter", "所有请求耗时之和（秒）")
    value("suk_http_request_seconds_sum", http["seconds"])
    metric("suk_http_request_seconds_max", "gauge", "最慢一次请求耗时（秒）")
    value("suk_http_request_seconds_max", http["max_seconds"])
    metric("suk_db_slow_queries_total", "counter", "耗时超过 100ms 的列表查询数")
    value("suk_db_slow_queries_total", repo.SLOW_QUERIES)

    metric("suk_db_bytes", "gauge", "SQLite 文件大小")
    from pathlib import Path

    db_path = Path(config.DB_PATH)
    value("suk_db_bytes", db_path.stat().st_size if db_path.exists() else 0)

    return "\n".join(lines) + "\n"
