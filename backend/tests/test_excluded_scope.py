"""v2026-12-23w: ``preferred=excluded`` is the work-group complement of
``preferred=preferred``.

The old correlated NOT EXISTS re-scanned every torrent for each outer row
(EXPLAIN: SCAN t2 inside CORRELATED SCALAR SUBQUERY) and timed out on the
global scope. The implementation now precomputes the preferred group keys once
and tests membership with NOT IN. These tests pin the semantics that must not
change: complement is decided per group (a preferred sibling keeps the whole
group out of excluded), hash-only groups use the h:<hash> fallback key,
duplicate source relations do not duplicate cards, NULL sizes never count as
preferred, the source view uses the source's own evidence, and count / rows /
cursor / all_versions all agree.
"""
from __future__ import annotations

import time

import pytest

from app import db, repo, repo_list

GIB = 1024 ** 3
NOW = int(time.time())


def _item(h: str, code: str, size: int | None, seeders: int = 3, **kw) -> dict:
    d = {
        "infohash": h,
        "title": f"{code or 'no code'} 1080p",
        "view_url": f"https://example.org/view/{h}",
        "magnet": f"magnet:?xt=urn:btih:{h}",
        "category_id": "2_2",
        "category_name": "Real Life - Videos",
        "size_bytes": size,
        "seeders": seeders,
        "published_at": NOW - 60,
        "time_kind": "trusted",
        "trusted": True,
        "code": code,
        "code_key": code.replace("-", ""),
        "tags": "1080p",
        "version_tags": "1080p",
    }
    d.update(kw)
    return d


@pytest.fixture(autouse=True)
def _cleanup():
    db.init_db()
    with db.session() as conn:
        for table in ("source_items", "torrents", "sources", "downloaded_codes", "download_log"):
            conn.execute(f"DELETE FROM {table}")
    yield
    with db.session() as conn:
        for table in ("source_items", "torrents", "sources", "downloaded_codes", "download_log"):
            conn.execute(f"DELETE FROM {table}")


def _source(name: str = "jd", enabled: int = 1) -> int:
    with db.session() as conn:
        return int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
            (name, f"https://example.test/{name}", enabled, "javdb", "{}", NOW),
        ).lastrowid)


def _hashes(rows) -> set[str]:
    return {r["infohash"] for r in rows}


def _seed() -> dict[str, str]:
    """One group with a preferred version plus a non-preferred sibling, one
    group with only a non-preferred version, one hash-only group, one NULL-size
    row, and one disabled-source row."""
    sid = _source("jd")
    off = _source("off", enabled=0)
    h = {
        "pref": "1a" * 20,       # AAA-001 preferred (5 GiB)
        "sib": "1b" * 20,        # AAA-001 sibling, 20 GiB → group already preferred
        "only": "2a" * 20,       # BBB-002 20 GiB → excluded
        "hashonly": "3a" * 20,   # no code → h:<hash> group → excluded
        "nullsize": "4a" * 20,   # CCC-004 NULL size → excluded
        "off": "5a" * 20,        # DDD-005 only on a disabled source → excluded
    }
    repo.upsert_items([
        _item(h["pref"], "AAA-001", 5 * GIB),
        _item(h["sib"], "AAA-001", 20 * GIB, title="AAA-001 2160p", version_tags="2160p"),
        _item(h["only"], "BBB-002", 20 * GIB),
        {**_item(h["hashonly"], "", 5 * GIB), "title": "No code 1080p", "code": "", "code_key": ""},
        _item(h["nullsize"], "CCC-004", 5 * GIB),
    ], source_id=sid)
    repo.upsert_items([_item(h["off"], "DDD-005", 5 * GIB)], source_id=off)
    with db.session() as conn:
        conn.execute("UPDATE torrents SET size_bytes=NULL WHERE infohash=?", (h["nullsize"],))
    return h


def test_excluded_is_group_complement_global() -> None:
    h = _seed()
    pref, pref_total = repo_list.list_torrents(limit=50, preferred="preferred", all_versions=True)
    assert pref_total == 1 and _hashes(pref) == {h["pref"]}

    excl, excl_total = repo_list.list_torrents(limit=50, preferred="excluded", all_versions=True)
    # The preferred group's sibling (1b) is NOT in excluded: complement is per group.
    assert _hashes(excl) == {h["only"], h["hashonly"], h["nullsize"], h["off"]}
    assert excl_total == 4
    assert h["sib"] not in _hashes(excl)

    allrows, all_total = repo_list.list_torrents(limit=50, all_versions=True)
    assert all_total == 6 and len(allrows) == 6
    # Row counts do not add up (the preferred group has two rows); the *group*
    # views are the complement.
    _, pref_folded = repo_list.list_torrents(limit=50, preferred="preferred")
    _, excl_folded = repo_list.list_torrents(limit=50, preferred="excluded")
    _, all_folded = repo_list.list_torrents(limit=50)
    assert pref_folded + excl_folded == all_folded


def test_excluded_folded_and_count_only_agree() -> None:
    _seed()
    folded, folded_total = repo_list.list_torrents(limit=50, preferred="excluded")
    assert folded_total == 4
    # Folded view has one card per group (AAA-001 is in preferred, not here).
    assert {r["code_key"] for r in folded} == {"BBB002", "CCC004", "DDD005", None}

    counted_rows, counted_total = repo_list.list_torrents(
        limit=50, preferred="excluded", count_only=True
    )
    assert counted_rows == [] and counted_total == folded_total


def test_excluded_source_view_uses_source_evidence() -> None:
    h = _seed()
    sid = _source("own")
    # Same hash: 5 GiB in "own" (preferred) but 20 GiB in the disabled source.
    repo.upsert_items([_item(h["sib"], "AAA-001", 5 * GIB)], source_id=sid)
    rows, total = repo_list.list_torrents(
        limit=50, source_id=sid, preferred="excluded", all_versions=True
    )
    assert total == 0 and rows == []
    rows, total = repo_list.list_torrents(
        limit=50, source_id=sid, preferred="preferred", all_versions=True
    )
    assert total == 1 and _hashes(rows) == {h["sib"]}


def test_excluded_duplicate_relations_do_not_duplicate_rows() -> None:
    h = _seed()
    sid = _source("dup")
    # Re-observing the same hash in a second enabled source adds a relation row.
    repo.upsert_items([_item(h["only"], "BBB-002", 20 * GIB)], source_id=sid)
    rows, total = repo_list.list_torrents(limit=50, preferred="excluded", all_versions=True)
    assert total == 4
    assert len([r for r in rows if r["infohash"] == h["only"]]) == 1


def test_excluded_cursor_walk_reuses_total_and_matches_first_page() -> None:
    h = _seed()
    seen: list[str] = []
    cursor = ""
    total_first = None
    for _ in range(10):
        rows, total = repo_list.list_torrents(limit=1, preferred="excluded", cursor=cursor)
        if total_first is None:
            total_first = total
        assert total == total_first == 4
        if not rows:
            break
        seen.extend(r["infohash"] for r in rows)
        cursor = rows[-1]["_cursor"]
    assert set(seen) == {h["only"], h["hashonly"], h["nullsize"], h["off"]}
    assert len(seen) == len(set(seen)) == 4


def test_excluded_tail_page_still_reports_total() -> None:
    h = _seed()
    rows, total = repo_list.list_torrents(limit=1, preferred="excluded")
    assert total == 4 and len(rows) == 1
    cursor = rows[-1]["_cursor"]
    # Walk past the end: an empty page must still carry the true total.
    for _ in range(5):
        rows, total = repo_list.list_torrents(limit=1, preferred="excluded", cursor=cursor)
        assert total == 4
        if not rows:
            break
        cursor = rows[-1]["_cursor"]


def test_excluded_with_history_filter_stays_consistent() -> None:
    h = _seed()
    repo.log_download(h["only"], qbit_hash=None, savepath="/downloads", category="x", status="completed")
    rows, total = repo_list.list_torrents(
        limit=50, preferred="excluded", all_versions=True, history="no_history"
    )
    assert total == 3
    assert h["only"] not in _hashes(rows)
    assert _hashes(rows) == {h["hashonly"], h["nullsize"], h["off"]}
