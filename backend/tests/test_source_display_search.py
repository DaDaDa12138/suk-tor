"""Exact compact search over the source's own display code."""
from __future__ import annotations

import pytest

from app import config, db, identity, repo, repo_list, sources

GIB = 1024**3
RAW = "EX877885-123"
COMPACT = "EX877885123"


@pytest.fixture(params=[True, False], ids=["fts", "like"])
def source(request, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "display-search.db")
    db.init_db()
    if request.param:
        assert db.FTS_ENABLED
    else:
        monkeypatch.setattr(db, "FTS_ENABLED", False)
    return _source("first")


def _source(name: str) -> int:
    return int(sources.save_source({
        "name": name, "kind": "nyaa", "url": f"https://example.invalid/{name}/rss",
    })["id"])


def _item(n: int, code: str, size: int = 4) -> dict:
    return {
        "infohash": f"{n:040x}", "title": f"{code} Synthetic", "code": code,
        "code_key": code, "size_bytes": size * GIB, "seeders": n,
        "magnet": f"magnet:?xt=urn:btih:{n:040x}", "view_url": f"https://example.invalid/{n}",
    }


def _matches(sid: int, query: str, *expected: int, **filters) -> None:
    args = dict(source_id=sid, query=query, **filters)
    rows, total = repo_list.list_torrents(**args)
    assert total == len(expected), query
    assert {row["infohash"] for row in rows} == {f"{n:040x}" for n in expected}
    assert repo_list.list_torrents(**args, count_only=True) == ([], total)


def test_exact_display_only_and_normal_codes(source):
    codes = [RAW, "ZZ877885-123", "EX87a885-123", "START-679", "110726-001-CARIB"]
    repo.upsert_items([_item(i, code) for i, code in enumerate(codes, 1)], source_id=source)
    assert identity.resolve_alias(COMPACT)["status"] == "unresolved"
    for i, code in enumerate(codes, 1):
        _matches(source, code, i)
        _matches(source, code.replace("-", "").lower(), i)
    _matches(source, "EX87788512")  # no prefix match on the compacted display
    _matches(source, "877885123")


def test_same_hash_different_source_and_global_projection(source):
    other = _source("other")
    repo.upsert_items([_item(1, RAW)], source_id=source)
    repo.upsert_items([_item(1, "ZZ877885-123")], source_id=other)
    _matches(0, COMPACT)
    _matches(0, "ZZ877885123", 1)
    _matches(other, COMPACT)
    _matches(source, "ZZ877885123")
    _matches(source, COMPACT, 1)
    _matches(other, "ZZ877885123", 1)


def test_source_supplied_key_without_title_and_unproven_copies(source):
    repo.upsert_items([{**_item(1, RAW), "title": "Synthetic"}], source_id=source)
    for state in ("legacy_global", "unverified", None, "source"):
        with db.session() as conn:
            conn.execute("UPDATE source_items SET source_code_state=? WHERE source_id=?", (state, source))
        _matches(source, "123")
        _matches(source, "877885123")
        if state == "source":
            _matches(source, COMPACT, 1)
        else:
            _matches(source, COMPACT)


def test_ambiguous_group_does_not_expand_display(source):
    repo.upsert_items([_item(1, RAW), {**_item(2, "OTHER-456"), "code_key": COMPACT}],
                      source_id=source)
    assert identity.resolve_alias(COMPACT)["status"] == "ambiguous"
    _matches(source, RAW, 1)
    _matches(source, COMPACT)


def test_unverified_key_cannot_borrow_matching_date_suffix(source):
    # The title parser sees the same numeric suffix for EX and ZZ. A legacy
    # copy must not supply the missing prefix, even with that partial evidence.
    repo.upsert_items([_item(1, "ZZ877885-123")], source_id=source)
    with db.session() as conn:
        conn.execute("UPDATE source_items SET source_code_key=?, source_code_state='unverified' "
                     "WHERE source_id=?", (RAW, source))
    _matches(source, COMPACT)


def test_filters_folded_counts_and_pagination(source):
    repo.upsert_items([_item(1, RAW, 2), _item(2, RAW, 4), _item(3, RAW, 6),
                       _item(4, "ZZ877885-123", 8)], source_id=source)
    _matches(source, COMPACT, 3)
    _matches(source, COMPACT, 2, 3, min_size=3 * GIB, all_versions=True)
    args = dict(source_id=source, query=COMPACT, min_size=3 * GIB, all_versions=True,
                limit=1, sort="size")
    first, total = repo_list.list_torrents(**args)
    assert total == 2 and [r["infohash"] for r in first] == [f"{3:040x}"]
    for paging in ({"page": 2}, {"cursor": first[0]["_cursor"]}):
        second, total = repo_list.list_torrents(**args, **paging)
        assert total == 2 and [r["infohash"] for r in second] == [f"{2:040x}"]
