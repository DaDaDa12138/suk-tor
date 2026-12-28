"""JavDB legacy backfill / detail metadata three-state write semantics (synthetic)."""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Iterator

import httpx
import pytest

from app import config, db, repo, settings_store, sites, sites_javdb
from app.api import categories as categories_api
from app.main import app

GIB = 1024 ** 3
CODE = "SSIS-858"
HASH = "6c94bd28d2ad120c0634889463283552dd88afe3"
DETAIL_ID = "AAA111"
DETAIL_URL = f"https://javdb.com/v/{DETAIL_ID}"


def _call(method: str, path: str, **kwargs: Any) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            return await client.request(method, path, **kwargs)
    return asyncio.run(run())


def _source(kind: str, name: str) -> int:
    with db.session() as conn:
        cur = conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
            (name, f"https://synthetic.invalid/{kind}/{time.time_ns()}", 1, kind,
             json.dumps({"scope": "censored"} if kind == "javdb" else {}), int(time.time())),
        )
        return int(cur.lastrowid)


def _item(h: str, code: str, title: str, *, tags: list[str], maker: str,
          view_url: str, category_id: str = "censored",
          category_name: str = "有碼") -> dict[str, Any]:
    return {
        "infohash": h,
        "title": title,
        "code": code,
        "code_key": code.replace("-", ""),
        "view_url": view_url,
        "magnet": f"magnet:?xt=urn:btih:{h}",
        "category_id": category_id,
        "category_name": category_name,
        "tags": tags,
        "version_tags": [],
        "maker": maker,
        "size_bytes": 4 * GIB,
        "seeders": 5,
        "leechers": 1,
        "completed": 2,
        "published_at": int(time.time()) - 60,
        "torrent_posted_at": int(time.time()) - 60,
        "source_published_at": int(time.time()) - 60,
        "time_kind": "source_published",
        "time_precision": "second",
        "time_source": "synthetic",
        "trusted": True,
    }


def _detail_html(
    code: str = CODE, *, tags_mode: str = "present", maker_mode: str = "present",
    tags: tuple[str, ...] = ("NewTag",), maker: str = "NewMaker",
    version_tags: tuple[str, ...] = (),
) -> str:
    parts = [
        "<html><body>",
        f"<h2 class='title'>{code} synthetic title</h2>",
        f"<div class='panel-block'><strong>番號:</strong><span class='value'>{code}</span></div>",
        "<div class='magnet-name'><div class='item' data-size='4951' data-date='20261103'>",
        f"<a href='magnet:?xt=urn:btih:{HASH}'><span class='name'>x</span>",
    ]
    if version_tags:
        parts.append("<div class='tags'>")
        parts.extend(f"<span class='tag'>{t}</span>" for t in version_tags)
        parts.append("</div>")
    parts.append("</a></div></div>")
    if tags_mode == "present":
        links = ", ".join(f"<a href='/tags?c4={i+1}'>{t}</a>" for i, t in enumerate(tags))
        parts.append(
            "<div class='panel-block'><strong>類別:</strong>"
            f"<span class='value'>{links}</span></div>"
        )
    elif tags_mode == "empty":
        parts.append(
            "<div class='panel-block'><strong>類別:</strong>"
            "<span class='value'></span></div>"
        )
    if maker_mode == "present":
        maker_link = f"<a href='/makers/1'>{maker}</a>" if maker else ""
        parts.append(
            "<div class='panel-block'><strong>片商:</strong>"
            f"<span class='value'>{maker_link}</span></div>"
        )
    elif maker_mode == "empty":
        parts.append(
            "<div class='panel-block'><strong>片商:</strong>"
            "<span class='value'></span></div>"
        )
    parts.append("</body></html>")
    return "".join(parts)


LIST_HTML = f"""
<html><body><div class="movie-list">
  <a href="/v/{DETAIL_ID}" class="box" title="first">
    <div class="cover"><img src="https://c0.jdbstatic.com/covers/aa/{DETAIL_ID}.jpg"></div>
    <div class="video-title"><strong>{CODE}</strong> synthetic title</div>
    <div class="meta">2026-10-06</div>
    <div class="tags has-addons"><span class="tag is-success">含磁鏈</span></div>
  </a>
</div></body></html>
"""


@pytest.fixture
def fresh_db(tmp_path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "meta.db")
    db.init_db()
    settings_store.set_many({"auth.enabled": False})
    categories_api._facet_cache.clear()
    sites_javdb._DETAIL_CACHE.clear()
    sites_javdb._DETAIL_LOCKS.clear()
    yield
    categories_api._facet_cache.clear()
    sites_javdb._DETAIL_CACHE.clear()


def _seed_legacy_relations() -> tuple[int, int, str]:
    jd = _source("javdb", "JavDB Meta")
    suk = _source("nyaa", "SUK Meta")
    h = HASH
    repo.upsert_items([
        _item(h, CODE, f"{CODE} old JavDB title", tags=["OldTag"], maker="OldMaker",
              view_url=DETAIL_URL),
    ], source_id=jd)
    repo.upsert_items([
        _item(h, "SUK-123", "SUK-123 old SUK title", tags=["SukTag"], maker="SukMaker",
              view_url=f"https://example.invalid/view/{h}", category_id="2_2",
              category_name="Real Life - Videos"),
    ], source_id=suk)
    with db.session() as conn:
        conn.execute(
            "UPDATE source_items SET tags_state=NULL, maker_state=NULL, meta_at=NULL "
            "WHERE source_id=? AND infohash=?", (jd, h),
        )
    return jd, suk, h


def _source_item(jd: int, h: str) -> dict[str, Any]:
    with db.session() as conn:
        return dict(conn.execute(
            "SELECT tags, tags_state, maker, maker_state, meta_at FROM source_items "
            "WHERE source_id=? AND infohash=?", (jd, h)
        ).fetchone())


def _facets(source_id: int) -> dict[str, Any]:
    return _call("GET", "/api/javdb/facets", params={"source_id": source_id}).json()


def _tag_names(facets: dict[str, Any]) -> set[str]:
    return {str(r["tag"]) for r in facets.get("tags") or []}


def _maker_names(facets: dict[str, Any]) -> set[str]:
    return {str(r["maker"]) for r in facets.get("makers") or []}


def _run_backfill(monkeypatch: pytest.MonkeyPatch, html: str,
                  calls: list[str], stats: dict[str, Any] | None = None) -> int:
    async def fake_get(url: str, *args: Any, **kwargs: Any) -> tuple[bytes, str, str]:
        calls.append(str(url))
        return html.encode("utf-8"), "text/html", str(url)

    monkeypatch.setattr(sites_javdb.net, "get", fake_get)
    return asyncio.run(sites_javdb.backfill_meta(limit=10, stats_out=stats))


@pytest.mark.parametrize("tags_mode,maker_mode,expected_tags,expected_tag_state,expected_maker,expected_maker_state", [
    ("present", "missing", "|NewTag|", 1, "OldMaker", None),
    ("missing", "present", "|OldTag|", None, "NewMaker", 1),
    ("empty", "missing", None, 0, "OldMaker", None),
    ("missing", "empty", "|OldTag|", None, None, 0),
    ("present", "present", "|NewTag|", 1, "NewMaker", 1),
    ("empty", "empty", None, 0, None, 0),
])
def test_backfill_three_states_independent_and_source_separated(
    fresh_db, monkeypatch: pytest.MonkeyPatch,
    tags_mode: str, maker_mode: str,
    expected_tags: str | None, expected_tag_state: int | None,
    expected_maker: str | None, expected_maker_state: int | None,
) -> None:
    jd, suk, h = _seed_legacy_relations()
    # Warm the source-scoped facets cache with the legacy source values.
    before_facets = _facets(jd)
    assert _tag_names(before_facets) == {"OldTag"}
    assert _maker_names(before_facets) == {"OldMaker"}
    calls: list[str] = []
    html = _detail_html(tags_mode=tags_mode, maker_mode=maker_mode)
    got = _run_backfill(monkeypatch, html, calls)
    assert got == 1
    assert 1 <= len(calls) <= 2
    si = _source_item(jd, h)
    assert si["tags"] == expected_tags
    assert si["tags_state"] == expected_tag_state
    assert si["maker"] == expected_maker
    assert si["maker_state"] == expected_maker_state
    assert si["meta_at"]
    # Other source relation is never touched.
    with db.session() as conn:
        suk_si = dict(conn.execute(
            "SELECT tags, maker FROM source_items WHERE source_id=? AND infohash=?",
            (suk, h),
        ).fetchone())
    assert suk_si == {"tags": "|SukTag|", "maker": "SukMaker"}
    # Facets cache is invalidated by the metadata write and reads source values.
    after_facets = _facets(jd)
    expected_tag_names = set() if expected_tags is None else {"NewTag" if tags_mode == "present" else "OldTag"}
    expected_maker_names = set() if expected_maker is None else {expected_maker}
    assert _tag_names(after_facets) == expected_tag_names
    assert _maker_names(after_facets) == expected_maker_names
    assert _tag_names(_facets(suk)) == {"SukTag"}
    assert _maker_names(_facets(suk)) == {"SukMaker"}
    # Repeated backfill is a no-op: meta_at marker excludes the row.
    calls2: list[str] = []
    assert _run_backfill(monkeypatch, html, calls2) == 0
    assert calls2 == []
    assert _source_item(jd, h) == si


def test_backfill_missing_both_marks_scanned_preserves_old_and_retries_only_on_failure(
    fresh_db, monkeypatch: pytest.MonkeyPatch,
) -> None:
    jd, suk, h = _seed_legacy_relations()
    calls: list[str] = []
    html = _detail_html(tags_mode="missing", maker_mode="missing")
    got = _run_backfill(monkeypatch, html, calls)
    assert got == 0
    assert len(calls) == 2  # existing header retry budget is unchanged
    si = _source_item(jd, h)
    assert si["tags"] == "|OldTag|" and si["tags_state"] is None
    assert si["maker"] == "OldMaker" and si["maker_state"] is None
    assert si["meta_at"]
    calls2: list[str] = []
    assert _run_backfill(monkeypatch, html, calls2) == 0
    assert calls2 == []


def test_backfill_parse_failure_preserves_old_and_remains_retryable(
    fresh_db, monkeypatch: pytest.MonkeyPatch,
) -> None:
    jd, suk, h = _seed_legacy_relations()
    calls: list[str] = []
    bad = _detail_html(code="OTHER-999", tags_mode="present", maker_mode="present")
    assert _run_backfill(monkeypatch, bad, calls) == 0
    si = _source_item(jd, h)
    assert si["tags"] == "|OldTag|" and si["tags_state"] is None
    assert si["maker"] == "OldMaker" and si["maker_state"] is None
    assert not si["meta_at"]
    # Still eligible for the next backfill pass.
    assert h in {r["infohash"] for r in repo.rows_missing_meta("javdb", 50)}
    calls_retry: list[str] = []
    good = _detail_html(tags_mode="present", maker_mode="present")
    assert _run_backfill(monkeypatch, good, calls_retry) == 1
    assert len(calls_retry) >= 1
    si2 = _source_item(jd, h)
    assert si2["tags"] == "|NewTag|" and si2["tags_state"] == 1
    assert si2["maker"] == "NewMaker" and si2["maker_state"] == 1
    assert si2["meta_at"]


def test_backfill_parse_exception_preserves_old_and_retryable(
    fresh_db, monkeypatch: pytest.MonkeyPatch,
) -> None:
    jd, suk, h = _seed_legacy_relations()
    calls: list[str] = []
    real_parse = sites_javdb._parse_meta
    state = {"fail": True}

    def parse_wrapper(detail: Any, **kwargs: Any) -> dict[str, Any]:
        if state["fail"]:
            raise RuntimeError("synthetic metadata parse failure")
        return real_parse(detail, **kwargs)

    monkeypatch.setattr(sites_javdb, "_parse_meta", parse_wrapper)
    html = _detail_html(tags_mode="present", maker_mode="present")
    assert _run_backfill(monkeypatch, html, calls) == 0
    si = _source_item(jd, h)
    assert si["tags"] == "|OldTag|" and si["maker"] == "OldMaker"
    assert not si["meta_at"]
    assert h in {r["infohash"] for r in repo.rows_missing_meta("javdb", 50)}
    state["fail"] = False
    calls_retry: list[str] = []
    assert _run_backfill(monkeypatch, html, calls_retry) == 1
    si2 = _source_item(jd, h)
    assert si2["tags"] == "|NewTag|" and si2["maker"] == "NewMaker"


def _run_detail_fetch(monkeypatch: pytest.MonkeyPatch, source: dict[str, Any],
                      detail_html: str, calls: list[str],
                      stats: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    async def fake_get(url: str, *args: Any, **kwargs: Any) -> tuple[bytes, str, str]:
        calls.append(str(url))
        if "/v/" in str(url):
            return detail_html.encode("utf-8"), "text/html", str(url)
        return LIST_HTML.encode("utf-8"), "text/html", str(url)

    monkeypatch.setattr(sites_javdb.net, "get", fake_get)
    st = stats if stats is not None else {}
    return asyncio.run(sites_javdb._fetch_javdb(source, 10, stats_out=st))


def _detail_source(sid: int) -> dict[str, Any]:
    return {
        "id": sid,
        "kind": "javdb",
        "name": "JavDB Meta",
        "url": "javdb://default",
        "params": {"scope": "censored", "pages": 1, "max_details": 1},
    }


@pytest.mark.parametrize("tags_mode,maker_mode,item_tags,item_maker,expected_tags,expected_tag_state,expected_maker,expected_maker_state", [
    ("present", "missing", ["NewTag"], None, "|NewTag|", 1, "OldMaker", 1),
    ("missing", "present", None, "NewMaker", "|OldTag|", 1, "NewMaker", 1),
    ("empty", "missing", [], None, None, 0, "OldMaker", 1),
    ("missing", "empty", None, "", "|OldTag|", 1, None, 0),
    ("present", "present", ["NewTag"], "NewMaker", "|NewTag|", 1, "NewMaker", 1),
    ("empty", "empty", [], "", None, 0, None, 0),
])
def test_detail_collection_three_states_independent_and_source_separated(
    fresh_db, monkeypatch: pytest.MonkeyPatch,
    tags_mode: str, maker_mode: str,
    item_tags: list[str] | None, item_maker: str | None,
    expected_tags: str | None, expected_tag_state: int | None,
    expected_maker: str | None, expected_maker_state: int | None,
) -> None:
    jd, suk, h = _seed_legacy_relations()
    # Give the existing JavDB relation observed states before the new detail fetch.
    with db.session() as conn:
        conn.execute(
            "UPDATE source_items SET tags_state=1, maker_state=1, meta_at=1 "
            "WHERE source_id=? AND infohash=?", (jd, h),
        )
    before_facets = _facets(jd)
    assert _tag_names(before_facets) == {"OldTag"}
    assert _maker_names(before_facets) == {"OldMaker"}
    calls: list[str] = []
    html = _detail_html(tags_mode=tags_mode, maker_mode=maker_mode)
    items = _run_detail_fetch(monkeypatch, _detail_source(0), html, calls)
    assert len(items) == 1
    assert items[0]["infohash"] == h
    assert items[0]["tags"] == item_tags
    assert items[0]["maker"] == item_maker
    repo.upsert_items(items, source_id=jd)
    si = _source_item(jd, h)
    assert si["tags"] == expected_tags
    assert si["tags_state"] == expected_tag_state
    assert si["maker"] == expected_maker
    assert si["maker_state"] == expected_maker_state
    with db.session() as conn:
        suk_si = dict(conn.execute(
            "SELECT tags, maker FROM source_items WHERE source_id=? AND infohash=?",
            (suk, h),
        ).fetchone())
    assert suk_si == {"tags": "|SukTag|", "maker": "SukMaker"}
    after_facets = _facets(jd)
    expected_tag_names = set() if expected_tags is None else {"NewTag" if tags_mode == "present" else "OldTag"}
    expected_maker_names = set() if expected_maker is None else {expected_maker}
    assert _tag_names(after_facets) == expected_tag_names
    assert _maker_names(after_facets) == expected_maker_names
    assert _tag_names(_facets(suk)) == {"SukTag"}
    assert _maker_names(_facets(suk)) == {"SukMaker"}
    # Re-run with the detail cache (if hit) and re-persist: idempotent.
    calls2: list[str] = []
    items2 = _run_detail_fetch(monkeypatch, _detail_source(0), html, calls2)
    assert len(items2) == 1
    repo.upsert_items(items2, source_id=jd)
    assert _source_item(jd, h) == si
    assert len(calls2) <= 1  # detail result is cached; no extra budget blow-up


def test_detail_parse_failure_preserves_old_and_keeps_detail_retry_state(
    fresh_db, monkeypatch: pytest.MonkeyPatch,
) -> None:
    jd, suk, h = _seed_legacy_relations()
    with db.session() as conn:
        conn.execute(
            "UPDATE source_items SET tags_state=1, maker_state=1, meta_at=1 "
            "WHERE source_id=? AND infohash=?", (jd, h),
        )
    calls: list[str] = []
    stats: dict[str, Any] = {}
    bad = _detail_html(code="OTHER-999", tags_mode="present", maker_mode="present")
    items = _run_detail_fetch(monkeypatch, _detail_source(jd), bad, calls, stats)
    assert items == []
    assert int(stats.get("details_failed") or 0) >= 1
    si = _source_item(jd, h)
    assert si["tags"] == "|OldTag|" and si["tags_state"] == 1
    assert si["maker"] == "OldMaker" and si["maker_state"] == 1
    with db.session() as conn:
        state = dict(conn.execute(
            "SELECT last_result, fail_count, next_recheck_at, cooldown_until "
            "FROM detail_state WHERE source_id=? LIMIT 1", (jd,)
        ).fetchone())
    assert state["last_result"] in sites_javdb.DETAIL_FAILURE_RESULTS
    assert int(state["fail_count"] or 0) >= 1
    assert int(state["next_recheck_at"] or 0) > 0
    # Retry window is persisted: second pass in cooldown does not refetch the detail.
    calls2: list[str] = []
    stats2: dict[str, Any] = {}
    items2 = _run_detail_fetch(monkeypatch, _detail_source(jd), bad, calls2, stats2)
    assert items2 == []
    assert not any("/v/" in u for u in calls2)
    assert _source_item(jd, h) == si


def test_detail_parse_exception_preserves_old_and_keeps_retry_state(
    fresh_db, monkeypatch: pytest.MonkeyPatch,
) -> None:
    jd, suk, h = _seed_legacy_relations()
    with db.session() as conn:
        conn.execute(
            "UPDATE source_items SET tags_state=1, maker_state=1, meta_at=1 "
            "WHERE source_id=? AND infohash=?", (jd, h),
        )

    def boom(detail: Any) -> dict[str, Any]:
        raise RuntimeError("synthetic detail metadata parse failure")

    monkeypatch.setattr(sites_javdb, "_parse_meta_fields", boom)
    calls: list[str] = []
    stats: dict[str, Any] = {}
    html = _detail_html(tags_mode="present", maker_mode="present")
    items = _run_detail_fetch(monkeypatch, _detail_source(jd), html, calls, stats)
    assert items == []
    assert int(stats.get("details_failed") or 0) >= 1
    si = _source_item(jd, h)
    assert si["tags"] == "|OldTag|" and si["tags_state"] == 1
    assert si["maker"] == "OldMaker" and si["maker_state"] == 1
    with db.session() as conn:
        state = dict(conn.execute(
            "SELECT last_result, fail_count, next_recheck_at, cooldown_until "
            "FROM detail_state WHERE source_id=? LIMIT 1", (jd,)
        ).fetchone())
    assert state["last_result"] == "parse_error"
    assert int(state["fail_count"] or 0) >= 1
    assert int(state["next_recheck_at"] or 0) > 0
    assert int(state["cooldown_until"] or 0) > 0


def test_feed_refresh_detail_write_chain_missing_fields_preserves_old(
    fresh_db, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app import feed

    jd, suk, h = _seed_legacy_relations()
    with db.session() as conn:
        conn.execute(
            "UPDATE source_items SET tags_state=1, maker_state=1, meta_at=1 "
            "WHERE source_id=? AND infohash=?", (jd, h),
        )
    before_facets = _facets(jd)
    assert _tag_names(before_facets) == {"OldTag"}
    calls: list[str] = []
    html = _detail_html(tags_mode="missing", maker_mode="missing")

    async def fake_get(url: str, *args: Any, **kwargs: Any) -> tuple[bytes, str, str]:
        calls.append(str(url))
        if "/v/" in str(url):
            return html.encode("utf-8"), "text/html", str(url)
        return LIST_HTML.encode("utf-8"), "text/html", str(url)

    monkeypatch.setattr(sites_javdb.net, "get", fake_get)
    source = {
        "id": jd, "kind": "javdb", "name": "JavDB Meta",
        "url": "javdb://default",
        "params": {"scope": "censored", "pages": 1, "max_details": 1},
        "enabled": 1,
    }
    out = asyncio.run(feed.refresh_source(source))
    assert out["ok"] is True, out
    si = _source_item(jd, h)
    assert si["tags"] == "|OldTag|" and si["tags_state"] == 1
    assert si["maker"] == "OldMaker" and si["maker_state"] == 1
    assert _tag_names(_facets(jd)) == {"OldTag"}
    assert _maker_names(_facets(jd)) == {"OldMaker"}
    assert any("/v/" in u for u in calls)


def test_backfill_missing_fields_never_copies_global_or_other_source_values(
    fresh_db, monkeypatch: pytest.MonkeyPatch,
) -> None:
    jd = _source("javdb", "JavDB Unknown")
    suk = _source("nyaa", "SUK Owner")
    h = HASH
    repo.upsert_items([
        _item(h, "SUK-123", "SUK-123 SUK title", tags=["SukTag"], maker="SukMaker",
              view_url=f"https://example.invalid/view/{h}", category_id="2_2",
              category_name="Real Life - Videos"),
    ], source_id=suk)
    with db.session() as conn:
        conn.execute(
            """INSERT INTO source_items(source_id, infohash, source_code_key, first_at,
                   posted_at, title, url, size_bytes, magnet, version_title_raw,
                   time_kind, time_precision, time_source)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (jd, h, CODE, 1000, 1000, f"{CODE} unknown legacy title", DETAIL_URL,
             4 * GIB, f"magnet:?xt=urn:btih:{h}", f"{CODE} unknown legacy title",
             "source_published", "second", "synthetic"),
        )
    assert _tag_names(_facets(jd)) == set()
    assert _maker_names(_facets(jd)) == set()
    calls: list[str] = []
    html = _detail_html(tags_mode="missing", maker_mode="missing")
    assert _run_backfill(monkeypatch, html, calls) == 0
    si = _source_item(jd, h)
    assert si["tags"] is None and si["tags_state"] is None
    assert si["maker"] is None and si["maker_state"] is None
    assert si["meta_at"]
    assert _tag_names(_facets(jd)) == set()
    assert _maker_names(_facets(jd)) == set()
    assert _tag_names(_facets(suk)) == {"SukTag"}
    assert _maker_names(_facets(suk)) == {"SukMaker"}
