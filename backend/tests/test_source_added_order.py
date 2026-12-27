"""单源「最近收录」(sort=added) 回归：排序键必须是本源 first_at。

复现来源：种子库收录顺序被全局 sort_added / 其他来源收录时间污染。
- JavBus / Sukebei 单源视图按 sort=added 时应读取该源 source_items.first_at；
- 同一 infohash 跨来源 first_at 不同时，各源视图互不串味；
- 重复采集不应把旧条目重新顶到前面；
- 相同 first_at 的条目游标分页稳定、不漏不重。

仅使用合成数据与临时测试库；不访问网络。
"""

from __future__ import annotations

import time
from typing import Any, Iterator

import pytest

from app import db, repo

GIB = 1024**3


def _item(infohash: str, code: str, **extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "infohash": infohash,
        "title": f"{code} synthetic",
        "view_url": f"https://example.invalid/view/{infohash}",
        "magnet": f"magnet:?xt=urn:btih:{infohash}",
        "size_bytes": 5 * GIB,
        "seeders": 1,
        "leechers": 0,
        "completed": 0,
        "code": code,
        "code_key": code.replace("-", ""),
        "tags": "",
        "version_tags": "",
        "published_at": 1_700_000_000,
    }
    base.update(extra)
    return base


class _Env:
    def __init__(self) -> None:
        self.source_ids: list[int] = []
        self.hashes: list[str] = []

    def source(self, kind: str, label: str) -> int:
        with db.session() as conn:
            sid = int(conn.execute(
                "INSERT INTO sources(name,url,enabled,kind,params,created_at)"
                " VALUES(?,?,?,?,?,?)",
                (f"{kind}-{label}-{time.time_ns()}", f"https://example.invalid/{kind}/{label}",
                 1, kind, "{}", int(time.time())),
            ).lastrowid)
        self.source_ids.append(sid)
        return sid

    def upsert(self, items: list[dict[str, Any]], source_id: int) -> list[str]:
        self.hashes.extend(str(it["infohash"]) for it in items)
        return repo.upsert_items(items, source_id=source_id)


@pytest.fixture
def env() -> Iterator[_Env]:
    db.init_db()
    e = _Env()
    yield e
    with db.session() as conn:
        for sid in e.source_ids:
            conn.execute("DELETE FROM source_items WHERE source_id=?", (sid,))
            conn.execute("DELETE FROM site_codes WHERE source_id=?", (sid,))
        for infohash in dict.fromkeys(e.hashes):
            conn.execute("DELETE FROM torrents WHERE infohash=?", (infohash,))
        for sid in e.source_ids:
            conn.execute("DELETE FROM sources WHERE id=?", (sid,))


def _order(rows: list[dict[str, Any]]) -> list[str]:
    return [r["infohash"] for r in rows]


KINDS = ["javbus", "nyaa"]
KIND_IDS = ["javbus", "sukebei"]


@pytest.mark.parametrize("kind", KINDS, ids=KIND_IDS)
def test_source_added_uses_this_source_first_at_across_sources(env: _Env, kind: str) -> None:
    now = int(time.time())
    sid = env.source(kind, "primary")
    other = env.source("nyaa" if kind != "nyaa" else "javbus", "other")
    h_shared = "a1" * 20
    h_newer = "a2" * 20
    shared = _item(h_shared, "ORDT-001")
    newer = _item(h_newer, "ORDT-002")

    # 同一条目先在主源收录，后来又被另一来源重复收录；另一来源的收录时间更新。
    env.upsert([shared, newer], sid)
    env.upsert([shared], other)

    with db.session() as conn:
        conn.execute("UPDATE source_items SET first_at=? WHERE source_id=? AND infohash=?",
                     (now - 7200, sid, h_shared))
        conn.execute("UPDATE source_items SET first_at=? WHERE source_id=? AND infohash=?",
                     (now - 300, sid, h_newer))
        conn.execute("UPDATE source_items SET first_at=? WHERE source_id=? AND infohash=?",
                     (now - 60, other, h_shared))
        # 全局派生列被其他来源/重复采集推到最新，不得污染本源视图。
        conn.execute("UPDATE torrents SET sort_added=? WHERE infohash=?", (now, h_shared))
        conn.execute("UPDATE torrents SET sort_added=? WHERE infohash=?", (now - 7200, h_newer))

    rows, total = repo.list_torrents(limit=10, source_id=sid, sort="added", all_versions=True)
    assert total == 2
    assert _order(rows) == [h_newer, h_shared]
    by_hash = {r["infohash"]: r for r in rows}
    assert by_hash[h_shared]["site_first_at"] == now - 7200
    assert by_hash[h_newer]["site_first_at"] == now - 300


@pytest.mark.parametrize("kind", KINDS, ids=KIND_IDS)
def test_source_added_rescan_does_not_reorder(env: _Env, kind: str) -> None:
    now = int(time.time())
    sid = env.source(kind, "rescan")
    h_old = "b1" * 20
    h_new = "b2" * 20
    old = _item(h_old, "ORDR-001")
    new = _item(h_new, "ORDR-002")

    env.upsert([old, new], sid)
    with db.session() as conn:
        conn.execute("UPDATE source_items SET first_at=? WHERE source_id=? AND infohash=?",
                     (now - 7200, sid, h_old))
        conn.execute("UPDATE source_items SET first_at=? WHERE source_id=? AND infohash=?",
                     (now - 300, sid, h_new))
        conn.execute("UPDATE torrents SET sort_added=? WHERE infohash=?", (now - 7200, h_old))
        conn.execute("UPDATE torrents SET sort_added=? WHERE infohash=?", (now - 300, h_new))

    before, _ = repo.list_torrents(limit=10, source_id=sid, sort="added", all_versions=True)
    assert _order(before) == [h_new, h_old]

    # 重复采集旧条目：不得刷新它的收录顺序，也不得改动 source_items.first_at。
    env.upsert([old], sid)
    after, _ = repo.list_torrents(limit=10, source_id=sid, sort="added", all_versions=True)
    assert _order(after) == [h_new, h_old]
    by_hash = {r["infohash"]: r for r in after}
    assert by_hash[h_old]["site_first_at"] == now - 7200
    assert by_hash[h_new]["site_first_at"] == now - 300


@pytest.mark.parametrize("kind", KINDS, ids=KIND_IDS)
def test_source_added_same_first_at_pagination_stable_no_gaps_or_dups(env: _Env, kind: str) -> None:
    now = int(time.time())
    sid = env.source(kind, "paging")
    shared_at = now - 600
    items = [
        _item(f"{i:02x}" + "c0" * 19, f"ORDP-{i + 1:03d}")
        for i in range(7)
    ]
    env.upsert(items, sid)
    with db.session() as conn:
        conn.execute("UPDATE source_items SET first_at=? WHERE source_id=?", (shared_at, sid))
        conn.execute("UPDATE torrents SET sort_added=?", (shared_at,))

    full, total = repo.list_torrents(limit=50, source_id=sid, sort="added", all_versions=True)
    assert total == 7
    expected = _order(full)

    seen: list[str] = []
    pages: list[list[str]] = []
    cursor = ""
    for _ in range(10):
        rows, page_total = repo.list_torrents(
            limit=2, source_id=sid, sort="added", all_versions=True, cursor=cursor
        )
        assert page_total == 7
        if not rows:
            break
        page_hashes = _order(rows)
        pages.append(page_hashes)
        seen.extend(page_hashes)
        if len(rows) < 2:
            break
        next_cursor = rows[-1].get("_cursor") or ""
        assert next_cursor and next_cursor != cursor
        cursor = next_cursor

    assert seen == expected
    assert len(seen) == 7 and len(set(seen)) == 7
    assert len(pages) == 4 and max(len(p) for p in pages) == 2

    # 同一游标/第一页重复读取保持同一顺序。
    first_again, _ = repo.list_torrents(limit=2, source_id=sid, sort="added", all_versions=True)
    assert _order(first_again) == pages[0]

def test_mixed_view_old_record_rescan_does_not_reorder(env: _Env) -> None:
    """Global/mixed sort=added uses verified first_seen and is not refreshed by rescans."""
    now = int(time.time())
    jb = env.source("javbus", "mixed-jb")
    ny = env.source("nyaa", "mixed-ny")
    h_old = "d1" * 20
    h_new = "d2" * 20
    old = _item(h_old, "ORDM-001")
    new = _item(h_new, "ORDM-001")

    env.upsert([old], jb)
    env.upsert([new], ny)
    with db.session() as conn:
        conn.execute("UPDATE torrents SET first_seen=? WHERE infohash=?", (now - 7200, h_old))
        conn.execute("UPDATE torrents SET first_seen=? WHERE infohash=?", (now - 300, h_new))

    before, total = repo.list_torrents(
        limit=10, code="ORDM001", sort="added", all_versions=True
    )
    assert total == 2 and _order(before) == [h_new, h_old]

    # Re-collecting the old record must keep its verified first_seen order.
    env.upsert([old], jb)
    after, total = repo.list_torrents(
        limit=10, code="ORDM001", sort="added", all_versions=True
    )
    assert total == 2 and _order(after) == [h_new, h_old]
    with db.session() as conn:
        row = conn.execute(
            "SELECT first_seen FROM torrents WHERE infohash=?", (h_old,)
        ).fetchone()
    assert int(row["first_seen"]) == now - 7200

def test_mixed_added_ignores_rank_from_normal_upsert_and_days_use_first_seen(env: _Env) -> None:
    now = int(time.time())
    sid = env.source("javdb", "ranked-upsert")
    h_old = "e1" * 20
    h_new = "e2" * 20
    # Normal upsert carrying real site-rank fields: newer rank_at/rank 0 on h_old.
    env.upsert([
        _item(h_old, "ORDU-001", site_rank=0, site_rank_at=now),
        _item(h_new, "ORDU-001", site_rank=5, site_rank_at=now - 1000),
    ], sid)
    with db.session() as conn:
        conn.execute("UPDATE torrents SET first_seen=? WHERE infohash=?", (now - 2 * 86400, h_old))
        conn.execute("UPDATE torrents SET first_seen=? WHERE infohash=?", (now - 60, h_new))

    rows, total = repo.list_torrents(
        limit=10, code="ORDU001", sort="added", all_versions=True
    )
    assert total == 2 and _order(rows) == [h_new, h_old]

    # added + days follows first-seen, never rank_at/sample time.
    rows, total = repo.list_torrents(
        limit=10, code="ORDU001", sort="added", all_versions=True, days=1
    )
    assert total == 1 and _order(rows) == [h_new]


def test_mixed_added_same_first_seen_uses_stable_infohash_tiebreaker(env: _Env) -> None:
    now = int(time.time()) - 100
    sid = env.source("nyaa", "tie")
    h_small = "0a" * 20
    h_large = "f1" * 20
    env.upsert([
        _item(h_large, "ORDTIE-001"),
        _item(h_small, "ORDTIE-001"),
    ], sid)
    with db.session() as conn:
        conn.execute(
            "UPDATE torrents SET first_seen=? WHERE infohash IN (?,?)",
            (now, h_small, h_large),
        )
    rows, total = repo.list_torrents(
        limit=10, code="ORDTIE001", sort="added", all_versions=True
    )
    assert total == 2 and _order(rows) == [h_small, h_large]

