"""v2026-12-23t: two-step folded page (group keys first, then the page's rows).

The folded list (one card per code, ordered by the group's max time) used to
run one window query over every filtered row. The two-step path must keep the
same cards, order, total and cursor behaviour; these tests pin that down plus
the unfiltered case, where the group filter has to open its own WHERE clause.
"""
from __future__ import annotations

import time

import pytest

from app import db, repo, repo_list

GIB = 1024 ** 3
NOW = int(time.time())


def _item(h: str, title: str, size: int = 4 * GIB, seeders: int = 3, **kw) -> dict:
    d = {
        "infohash": h,
        "title": title,
        "view_url": f"https://example.org/view/{h}",
        "magnet": f"magnet:?xt=urn:btih:{h}",
        "category_id": "2_2",
        "category_name": "Real Life - Videos",
        "size_bytes": size,
        "seeders": seeders,
        "published_at": NOW - 60,
        "time_kind": "trusted",
        "trusted": True,
    }
    d.update(kw)
    return d


@pytest.fixture(autouse=True)
def _cleanup():
    """Leave no rows behind: other test files reuse these infohashes."""
    yield
    with db.session() as conn:
        for table in ("source_items", "torrents", "sources", "downloaded_codes", "download_log"):
            conn.execute(f"DELETE FROM {table}")


def _reset() -> None:
    db.init_db()
    with db.session() as conn:
        for table in ("source_items", "torrents", "sources", "downloaded_codes", "download_log"):
            conn.execute(f"DELETE FROM {table}")
        conn.execute(
            "INSERT OR REPLACE INTO sources(id,name,url,enabled,kind,params) VALUES(1,'s1','https://example.org/rss',1,'rss','{}')"
        )


def _set_time(h: str, ts: int) -> None:
    with db.session() as conn:
        conn.execute(
            "UPDATE torrents SET published_at=?, torrent_posted_at=?, first_seen=?, sort_added=? WHERE infohash=?",
            (ts, ts, ts, ts, h),
        )
        conn.execute("UPDATE source_items SET first_at=? WHERE infohash=?", (ts, h))


def _seed_three() -> dict[str, str]:
    # AAA-001 has two versions: the newer one has fewer seeders, so the
    # representative (seeders DESC) differs from the newest row.
    a1, a2 = "a1" * 20, "a2" * 20
    b1 = "b1" * 20
    c1 = "c1" * 20
    repo.upsert_items(
        [
            _item(a1, "AAA-001 old", seeders=50),
            _item(a2, "AAA-001 new", seeders=5),
            _item(b1, "BBB-002 only", seeders=10),
            _item(c1, "CCC-003 only", seeders=1),
        ],
        source_id=1,
    )
    _set_time(a1, NOW - 3000)
    _set_time(a2, NOW - 100)
    _set_time(b1, NOW - 500)
    _set_time(c1, NOW - 4000)
    return {"a1": a1, "a2": a2, "b1": b1, "c1": c1}


def test_grouped_page_keeps_group_order_total_and_representative() -> None:
    _reset()
    h = _seed_three()
    rows, total = repo_list.list_torrents(limit=50, sort="date")
    assert total == 3
    assert [r["code_key"] for r in rows] == ["AAA001", "BBB002", "CCC003"]
    # Group time = max time of the group; representative = most seeders.
    assert rows[0]["infohash"] == h["a1"]
    assert rows[1]["infohash"] == h["b1"]
    assert int(rows[0]["_k1"]) == NOW - 100


def test_grouped_page_cursor_walks_groups_without_duplicates() -> None:
    _reset()
    _seed_three()
    seen: list[str] = []
    cursor = ""
    for _ in range(10):
        rows, total = repo_list.list_torrents(limit=1, sort="date", cursor=cursor)
        assert total == 3
        if not rows:
            break
        seen.extend(r["code_key"] for r in rows)
        cursor = rows[-1]["_cursor"]
    assert seen == ["AAA001", "BBB002", "CCC003"]


def test_grouped_page_unfiltered_returns_only_the_page() -> None:
    """No WHERE at all: the group filter must not be swallowed by a JOIN's ON."""
    _reset()
    _seed_three()
    rows, total = repo_list.list_torrents(limit=1, sort="date", preferred="")
    assert total == 3
    assert len(rows) == 1
    assert rows[0]["code_key"] == "AAA001"


def test_grouped_page_filters_before_folding() -> None:
    _reset()
    h = _seed_three()
    # min_seeders drops the newer AAA-001 version and BBB-002 (10 seeders);
    # the group still exists and the older row (50 seeders) is the representative.
    rows, total = repo_list.list_torrents(limit=50, sort="date", min_seeders=20)
    assert total == 1
    assert [r["code_key"] for r in rows] == ["AAA001"]
    assert rows[0]["infohash"] == h["a1"]


def test_grouped_page_days_window_uses_anchor() -> None:
    _reset()
    h = _seed_three()
    # Push CCC-003 outside the 1-day window; the other two groups stay.
    _set_time(h["c1"], NOW - 3 * 86400)
    anchor = NOW
    rows, total = repo_list.list_torrents(
        limit=50, sort="date", days=1, window_anchor=anchor
    )
    assert total == 2
    assert [r["code_key"] for r in rows] == ["AAA001", "BBB002"]


def test_grouped_page_matches_all_versions_grouping() -> None:
    _reset()
    _seed_three()
    for kwargs in (
        {},
        {"min_seeders": 20},
        {"preferred": "preferred"},
        {"sort": "published"},
    ):
        grouped_rows, grouped_total = repo_list.list_torrents(limit=50, **kwargs)
        flat_rows, _ = repo_list.list_torrents(limit=500, all_versions=True, **kwargs)
        # Fold the flat rows in Python the same way the SQL window does.
        best: dict[str, dict] = {}
        for r in flat_rows:
            key = r["code_key"] or f"h:{r['infohash']}"
            cur = best.get(key)
            if cur is None or (
                int(r["seeders"] or 0), int(r["size_bytes"] or 0), r["infohash"]
            ) > (int(cur["seeders"] or 0), int(cur["size_bytes"] or 0), cur["infohash"]):
                best[key] = r
        assert grouped_total == len(best)
        assert {r["infohash"] for r in grouped_rows} == {r["infohash"] for r in best.values()}
