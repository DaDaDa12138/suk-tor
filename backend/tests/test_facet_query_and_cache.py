"""Source-scoped JavDB facet correctness, query-plan and cache tests (synthetic)."""
from __future__ import annotations

import threading
import time
from typing import Any, Iterator

import pytest

from app import config, db, repo
from app.api import categories as categories_api

GIB = 1024 ** 3
NOW = 1_796_000_000


def _hx(ch: str) -> str:
    return (ch * 40)[:40]


@pytest.fixture
def facet_db(tmp_path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "facet.db")
    db.init_db()
    categories_api._facet_cache.clear()
    categories_api._facet_inflight.clear()
    yield
    categories_api._facet_cache.clear()
    categories_api._facet_inflight.clear()


def _source(conn: Any, sid: int, kind: str = "javdb") -> None:
    conn.execute(
        "INSERT INTO sources(id,name,url,enabled,kind,params) VALUES(?,?,?,?,?,?)",
        (sid, f"facet-{kind}-{sid}", f"https://example.invalid/{sid}", 1, kind, "{}"),
    )


def _torrent(conn: Any, h: str, title: str, code: str | None, seeders: int,
             size: int, source_id: int, category_id: str | None = "censored",
             category_name: str | None = "有碼") -> None:
    conn.execute(
        """INSERT INTO torrents(infohash,title,view_url,code,code_key,seeders,size_bytes,
               published_at,first_seen,last_seen,source_id,category_id,category_name,
               source_scope,is_primary,primary_key,sort_added)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?)""",
        (h, title, f"https://example.invalid/v/{h}", code,
         code.replace("-", "") if code else None, seeders, size, NOW, NOW, NOW,
         source_id, category_id, category_name, category_id,
         code.replace("-", "") if code else f"h:{h}", NOW),
    )


def _relation(conn: Any, source_id: int, h: str, title: str, code: str | None, *,
              tags: str | None = None, maker: str | None = None,
              category_id: str | None = "censored", category_name: str | None = "有碼",
              source_scope: str | None = "censored",
              source_code_key: str | None = None,
              source_code_state: str | None = "own") -> None:
    conn.execute(
        """INSERT INTO source_items(source_id,infohash,source_code_key,first_at,posted_at,
               title,url,size_bytes,magnet,version_title_raw,time_kind,time_precision,
               time_source,category_id,category_name,source_scope,category_evidence,
               source_code_state,tags,maker)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (source_id, h, source_code_key if source_code_key is not None else code,
         NOW, NOW, title, f"https://example.invalid/{source_id}/v/{h}", 4 * GIB,
         f"magnet:?xt=urn:btih:{h}", title, "source_published", "second",
         "synthetic", category_id, category_name, source_scope, "source",
         source_code_state, tags, maker),
    )


def _seed_facet_edges(conn: Any) -> None:
    _source(conn, 1, "javdb")
    _source(conn, 2, "nyaa")
    _source(conn, 3, "javdb")

    # Duplicate versions with an exact seeders/size tie: infohash ASC picks a... .
    _torrent(conn, _hx("a"), "ABC-001 rep", "ABC-001", 10, 5 * GIB, 1)
    _torrent(conn, _hx("b"), "ABC-001 sibling", "ABC-001", 10, 5 * GIB, 1)
    _relation(conn, 1, _hx("a"), "ABC-001 rep", "ABC-001", tags="|TieRep|", maker="TieMaker")
    _relation(conn, 1, _hx("b"), "ABC-001 sibling", "ABC-001",
              tags="|TieSibling|", maker="SiblingMaker")

    # Same code on another source: each source only sees its own relation values.
    _torrent(conn, _hx("c"), "XYZ-002 jd1", "XYZ-002", 20, 4 * GIB, 1, "uncensored", "無碼")
    _relation(conn, 1, _hx("c"), "XYZ-002 jd1", "XYZ-002", tags="|Src1Tag|",
              maker="Src1Maker", category_id="uncensored", category_name="無碼",
              source_scope="uncensored")
    _torrent(conn, _hx("d"), "XYZ-002 suk", "XYZ-002", 99, 6 * GIB, 2, "2_2", "Real Life")
    _relation(conn, 2, _hx("d"), "XYZ-002 suk", "XYZ-002", tags="|Src2Tag|",
              maker="Src2Maker", category_id="2_2", category_name="Real Life",
              source_scope=None)
    _torrent(conn, _hx("e"), "XYZ-002 jd3", "XYZ-002", 50, 3 * GIB, 3)
    _relation(conn, 3, _hx("e"), "XYZ-002 jd3", "XYZ-002", tags="|Src3Tag|",
              maker="Src3Maker")

    # Codeless / unproven legacy identity: each h:<hash> row is counted separately.
    _torrent(conn, _hx("f"), "Synthetic codeless f", None, 7, 2 * GIB, 1)
    _relation(conn, 1, _hx("f"), "Synthetic codeless f", None, tags="|NoCodeF|",
              maker="NoCodeMakerF", source_code_key=None, source_code_state=None)
    _torrent(conn, _hx("1"), "plain title no code", None, 6, 2 * GIB, 1)
    _relation(conn, 1, _hx("1"), "plain title no code", None, tags="|LegacyTag|",
              maker="LegacyMaker", source_code_key="LEGACY-1", source_code_state=None)

    # Blocked representative hides the whole group; blocked=0 stays visible.
    _torrent(conn, _hx("3"), "BLK-003 rep", "BLK-003", 30, 5 * GIB, 1)
    _torrent(conn, _hx("4"), "BLK-003 sibling", "BLK-003", 1, 5 * GIB, 1)
    _relation(conn, 1, _hx("3"), "BLK-003 rep", "BLK-003",
              tags="|BlockedTag|", maker="BlockedMaker")
    _relation(conn, 1, _hx("4"), "BLK-003 sibling", "BLK-003",
              tags="|BlockedSibling|", maker="BlockedSiblingMaker")
    _torrent(conn, _hx("5"), "UNBLK-004", "UNBLK-004", 12, 5 * GIB, 1)
    _relation(conn, 1, _hx("5"), "UNBLK-004", "UNBLK-004",
              tags="|UnblockedTag|", maker="UnblockedMaker")
    conn.execute(
        "INSERT INTO downloaded_codes(code_key,code,infohash,title,status,blocked,times,first_at,last_at) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        ("BLK003", "BLK-003", _hx("3"), "BLK-003 rep", "added", 1, 1, NOW, NOW),
    )
    conn.execute(
        "INSERT INTO downloaded_codes(code_key,code,infohash,title,status,blocked,times,first_at,last_at) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        ("UNBLK004", "UNBLK-004", _hx("5"), "UNBLK-004", "added", 0, 1, NOW, NOW),
    )

    # Representative category NULL: categories excludes it, tags/makers include it.
    _torrent(conn, _hx("6"), "NUL-005 rep", "NUL-005", 25, 5 * GIB, 1, None, None)
    _relation(conn, 1, _hx("6"), "NUL-005 rep", "NUL-005",
              tags="|NullCatTag|", maker="NullCatMaker",
              category_id=None, category_name=None, source_scope=None)

    # Representative tags NULL / maker empty: categories includes it, tags/makers exclude.
    _torrent(conn, _hx("7"), "TAGNUL-006 rep", "TAGNUL-006", 22, 5 * GIB, 1)
    _relation(conn, 1, _hx("7"), "TAGNUL-006 rep", "TAGNUL-006", tags=None, maker="")

    # More seeders wins; equal seeders with larger size wins.
    _torrent(conn, _hx("8"), "SEED-007 hi", "SEED-007", 40, 1 * GIB, 1)
    _torrent(conn, _hx("9"), "SEED-007 lo", "SEED-007", 2, 9 * GIB, 1)
    _relation(conn, 1, _hx("8"), "SEED-007 hi", "SEED-007", tags="|SeedHi|", maker="SeedHiMaker")
    _relation(conn, 1, _hx("9"), "SEED-007 lo", "SEED-007", tags="|SeedLo|", maker="SeedLoMaker")
    _torrent(conn, _hx("g"), "SIZE-008 big", "SIZE-008", 9, 8 * GIB, 1)
    _torrent(conn, _hx("h"), "SIZE-008 small", "SIZE-008", 9, 2 * GIB, 1)
    _relation(conn, 1, _hx("g"), "SIZE-008 big", "SIZE-008", tags="|SizeBig|", maker="SizeBigMaker")
    _relation(conn, 1, _hx("h"), "SIZE-008 small", "SIZE-008", tags="|SizeSmall|", maker="SizeSmallMaker")

    # Current site_rank row supplies the category over a historical spelling.
    _torrent(conn, _hx("i"), "RANK-009", "RANK-009", 15, 4 * GIB, 1, "historical", "old")
    _relation(conn, 1, _hx("i"), "RANK-009", "RANK-009", tags="|RankTag|", maker="RankMaker",
              category_id="historical", category_name="old", source_scope="censored")
    conn.execute(
        "INSERT INTO site_codes(code_key,source_id,site_rank,site_rank_at,site_rank_current,category_id,category_name,release_at) "
        "VALUES(?,?,?,?,?,?,?,?)", ("RANK-009", 1, 9, NOW - 100, 0, "historical", "old", NOW),
    )
    conn.execute(
        "INSERT INTO site_codes(code_key,source_id,site_rank,site_rank_at,site_rank_current,category_id,category_name,release_at) "
        "VALUES(?,?,?,?,?,?,?,?)", ("RANK009", 1, 1, NOW, 1, "censored", "有碼", NOW),
    )

    # Source 2 (nyaa-kind) has its own facet values.
    _torrent(conn, _hx("j"), "SUK-010", "SUK-010", 3, 2 * GIB, 2, "2_2", "Real Life")
    _relation(conn, 2, _hx("j"), "SUK-010", "SUK-010", tags="|SukTag|", maker="SukMaker",
              category_id="2_2", category_name="Real Life", source_scope=None)


def _seed_edges() -> None:
    with db.session() as conn:
        _seed_facet_edges(conn)


def test_source_facet_semantics_preserved(facet_db: None) -> None:
    _seed_edges()
    jd = repo.facet_counts("javdb", 1)
    assert jd["categories"] == [
        {"key": "censored", "label": "有碼", "count": 8},
        {"key": "uncensored", "label": "無碼", "count": 1},
    ]
    assert {row["tag"]: row["count"] for row in jd["tags"]} == {
        "TieRep": 1, "Src1Tag": 1, "NoCodeF": 1, "LegacyTag": 1,
        "UnblockedTag": 1, "NullCatTag": 1, "SeedHi": 1, "SizeBig": 1, "RankTag": 1,
    }
    assert {row["maker"]: row["count"] for row in jd["makers"]} == {
        "TieMaker": 1, "Src1Maker": 1, "NoCodeMakerF": 1, "LegacyMaker": 1,
        "UnblockedMaker": 1, "NullCatMaker": 1, "SeedHiMaker": 1, "SizeBigMaker": 1,
        "RankMaker": 1,
    }
    # Representative tags=NULL/maker='' still contributes its category.
    assert "BlockedTag" not in {r["tag"] for r in jd["tags"]}
    assert "BlockedMaker" not in {r["maker"] for r in jd["makers"]}
    assert "TieSibling" not in {r["tag"] for r in jd["tags"]}
    assert "SeedLo" not in {r["tag"] for r in jd["tags"]}
    assert "SizeSmall" not in {r["tag"] for r in jd["tags"]}

    suk = repo.facet_counts("javdb", 2)
    assert {row["tag"] for row in suk["tags"]} == {"Src2Tag", "SukTag"}
    assert {row["maker"] for row in suk["makers"]} == {"Src2Maker", "SukMaker"}
    assert suk["categories"] == [{"key": "2_2", "label": "Real Life", "count": 2}]
    jd3 = repo.facet_counts("javdb", 3)
    assert {row["tag"] for row in jd3["tags"]} == {"Src3Tag"}
    assert {row["maker"] for row in jd3["makers"]} == {"Src3Maker"}


def test_source_facet_query_plan_avoids_correlated_source_scan(facet_db: None) -> None:
    _seed_edges()
    captured: list[str] = []
    orig_connect = db.connect

    def traced_connect():
        conn = orig_connect()
        conn.set_trace_callback(lambda sql: captured.append(sql))
        return conn

    db.connect = traced_connect  # type: ignore[assignment]
    try:
        repo.facet_counts("javdb", 1)
    finally:
        db.connect = orig_connect  # type: ignore[assignment]
    select_sqls = [s for s in captured if s.lstrip().upper().startswith(("SELECT", "WITH"))]
    assert len(select_sqls) == 4  # kind lookup + categories/tags/makers
    conn = orig_connect()
    try:
        for sql in select_sqls:
            plan = conn.execute("EXPLAIN QUERY PLAN " + sql).fetchall()
            by_id = {int(r[0]): (int(r[1]), str(r[3])) for r in plan}
            def subtree_details(root: int) -> list[str]:
                out = []
                stack = [root]
                while stack:
                    cur = stack.pop()
                    out.append(by_id[cur][1])
                    stack.extend(pid for pid, (parent, _d) in by_id.items() if parent == cur)
                return out
            for row_id, (_parent, detail) in by_id.items():
                if "CORRELATED SCALAR SUBQUERY" in detail:
                    details = subtree_details(row_id)
                    assert not any("SEARCH si2" in d for d in details), details
    finally:
        conn.close()


def test_facet_cache_singleflight_same_key_computes_once(facet_db: None, monkeypatch: pytest.MonkeyPatch) -> None:
    started = threading.Event()
    release = threading.Event()
    calls: list[tuple[str, int]] = []

    def fake_facet(kind: str, source_id: int) -> dict[str, Any]:
        calls.append((kind, source_id))
        started.set()
        assert release.wait(5)
        return {"categories": [{"key": "censored", "label": "有碼", "count": 1}],
                "tags": [{"tag": "T", "count": 1}], "makers": []}

    monkeypatch.setattr(repo, "facet_counts", fake_facet)
    results: list[dict[str, Any]] = []
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            results.append(categories_api.javdb_facets(1))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    leader = threading.Thread(target=worker)
    leader.start()
    assert started.wait(5)
    waiters = [threading.Thread(target=worker) for _ in range(4)]
    for t in waiters:
        t.start()
    time.sleep(0.1)
    assert len(categories_api._facet_inflight) == 1
    release.set()
    leader.join(5)
    for t in waiters:
        t.join(5)
    assert not errors
    assert len(calls) == 1
    assert len(results) == 5
    assert all(r == results[0] for r in results)
    assert categories_api._facet_inflight == {}
    assert len(categories_api._facet_cache) == 1
    # Cache hit returns the same cached payload without another computation.
    before = len(calls)
    assert categories_api.javdb_facets(1) == results[0]
    assert len(calls) == before


def test_facet_cache_invalidation_semantics(facet_db: None, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    def fake_facet(kind: str, source_id: int) -> dict[str, Any]:
        calls.append(source_id)
        return {"categories": [{"key": str(source_id), "label": "L", "count": len(calls)}],
                "tags": [], "makers": []}

    monkeypatch.setattr(repo, "facet_counts", fake_facet)
    clock = [100.0]

    class _FakeTime:
        @staticmethod
        def monotonic() -> float:
            return clock[0]

    monkeypatch.setattr(categories_api, "time", _FakeTime())

    first = categories_api.javdb_facets(1)
    assert calls == [1]
    assert categories_api.javdb_facets(1) == first
    assert calls == [1]

    # Ledger stamp changes when downloaded_codes changes.
    with db.session() as conn:
        conn.execute(
            "INSERT INTO downloaded_codes(code_key,code,infohash,title,status,blocked,times,first_at,last_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            ("STAMP1", "STAMP-1", _hx("z"), "stamp", "added", 0, 1, NOW, NOW),
        )
    second = categories_api.javdb_facets(1)
    assert calls == [1, 1]
    assert second != first

    # Metadata generation changes invalidate too.
    repo._bump_metadata_generation()
    categories_api.javdb_facets(1)
    assert calls == [1, 1, 1]

    # TTL expiry: 29 s still cached, 31 s recomputes.
    before = len(calls)
    clock[0] += 29.0
    categories_api.javdb_facets(1)
    assert len(calls) == before
    clock[0] += 2.0
    categories_api.javdb_facets(1)
    assert len(calls) == before + 1

    # Switching source uses a distinct key and never returns another source's payload.
    other = categories_api.javdb_facets(2)
    assert calls[-1] == 2
    assert other["categories"][0]["key"] == "2"
    assert categories_api.javdb_facets(1)["categories"][0]["key"] == "1"
    assert calls[-1] == 1


def test_facet_cache_failure_is_not_cached_and_retries(facet_db: None, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"n": 0}

    def fake_facet(kind: str, source_id: int) -> dict[str, Any]:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("synthetic facet failure")
        return {"categories": [{"key": "ok", "label": "OK", "count": 1}], "tags": [], "makers": []}

    monkeypatch.setattr(repo, "facet_counts", fake_facet)
    with pytest.raises(RuntimeError, match="synthetic facet failure"):
        categories_api.javdb_facets(1)
    assert categories_api._facet_inflight == {}
    assert categories_api._facet_cache == {}
    assert categories_api.javdb_facets(1)["categories"][0]["key"] == "ok"
    assert calls["n"] == 2
    # Success is cached; failure was not.
    categories_api.javdb_facets(1)
    assert calls["n"] == 2


def test_facet_cache_concurrent_failure_wakes_and_retries(facet_db: None, monkeypatch: pytest.MonkeyPatch) -> None:
    started = threading.Event()
    release = threading.Event()
    lock = threading.Lock()
    calls = {"n": 0}

    def fake_facet(kind: str, source_id: int) -> dict[str, Any]:
        with lock:
            calls["n"] += 1
            call_no = calls["n"]
        if call_no == 1:
            started.set()
            assert release.wait(5)
            raise RuntimeError("first compute failed")
        return {"categories": [{"key": "retry-ok", "label": "OK", "count": 1}], "tags": [], "makers": []}

    monkeypatch.setattr(repo, "facet_counts", fake_facet)
    results: list[dict[str, Any]] = []
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            results.append(categories_api.javdb_facets(1))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    leader = threading.Thread(target=worker)
    leader.start()
    assert started.wait(5)
    waiter = threading.Thread(target=worker)
    waiter.start()
    time.sleep(0.1)
    release.set()
    leader.join(5)
    waiter.join(5)
    assert len(errors) == 1 and isinstance(errors[0], RuntimeError)
    assert len(results) == 1 and results[0]["categories"][0]["key"] == "retry-ok"
    assert calls["n"] == 2
    assert categories_api._facet_inflight == {}
    assert len(categories_api._facet_cache) == 1
    # Subsequent request hits the successful retry cache.
    assert categories_api.javdb_facets(1)["categories"][0]["key"] == "retry-ok"
    assert calls["n"] == 2
