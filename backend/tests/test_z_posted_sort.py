"""默认排序必须按源站上架时间，而不是番号发售日。

JavDB 列表里的日期是番号发售日：老片被补种后也会顶到「最新」。
如果拿 published_at 当默认排序，整页会按年份排，用户看到的是
「2026 的片、2018 的片、2026 的片」而不是站点更新顺序。
"""

from __future__ import annotations

import time

from app import db, repo

JD_ID = 9001
NYAA_ID = 9002


def _item(infohash: str, title: str, published: int) -> dict:
    return {
        "infohash": infohash,
        "title": title,
        "view_url": f"https://example.test/view/{infohash}",
        "magnet": f"magnet:?xt=urn:btih:{infohash}",
        "size_bytes": 1024**3,
        "seeders": 1,
        "leechers": 0,
        "completed": 0,
        "published_at": published,
    }


def test_default_sort_uses_source_posted_time_not_release_date() -> None:
    db.init_db()
    now = int(time.time())
    with db.session() as conn:
        conn.execute("DELETE FROM torrents WHERE infohash IN (?, ?)", ("9" * 40, "8" * 40))
        conn.execute("DELETE FROM source_items WHERE source_id IN (?, ?)", (JD_ID, NYAA_ID))
        conn.execute("DELETE FROM sources WHERE id IN (?, ?)", (JD_ID, NYAA_ID))
        conn.execute(
            "INSERT INTO sources(id, name, url, kind) VALUES (?,?,?,?)",
            (JD_ID, "test-javdb", "javdb://default", "javdb"),
        )
        conn.execute(
            "INSERT INTO sources(id, name, url, kind) VALUES (?,?,?,?)",
            (NYAA_ID, "test-nyaa", "https://example.test/rss", "nyaa"),
        )

    # JavDB：发售日是十年前，但今天才被站点顶上来（首次看到 = 现在）
    repo.upsert_items([_item("9" * 40, "OLD-001 十年前的片子", now - 10 * 365 * 86400)], source_id=JD_ID)
    # nyaa：真实发布时间是 100 秒前
    repo.upsert_items([_item("8" * 40, "[FHD] NEW-002 新种", now - 100)], source_id=NYAA_ID)

    rows, total = repo.list_torrents(limit=10, sort="date")
    assert total == 2
    assert [r["infohash"] for r in rows] == ["9" * 40, "8" * 40]
    assert rows[0]["source_posted_at"] >= now - 5

    # 站点视图同样按本源上架时间：JavDB 的 site_posted_at 来自 source_items
    site_rows, _ = repo.list_torrents(limit=10, sort="date", code_source_id=JD_ID)
    assert site_rows[0]["site_posted_at"] >= now - 5

    with db.session() as conn:
        conn.execute("DELETE FROM torrents WHERE infohash IN (?, ?)", ("9" * 40, "8" * 40))
        conn.execute("DELETE FROM source_items WHERE source_id IN (?, ?)", (JD_ID, NYAA_ID))
        conn.execute("DELETE FROM sources WHERE id IN (?, ?)", (JD_ID, NYAA_ID))
