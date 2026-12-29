"""Refresh responses and stored outcomes for the same synthetic JavDB round."""
import asyncio
import json
from urllib.parse import urlsplit

import httpx
import pytest

from app import collect_reasons, config, covers, db, feed, javdb_auth, rules, settings_store, sites, sites_javdb, sources, translate_worker
from app.main import app


DETAIL_IDS = ("test-first", "test-second")
CODES = ("ABC-123", "ABC-124")
HASH = "ab" * 20
LIST = '<div class="movie-list">' + "".join(
    f'<a class="box" href="/v/{key}"><div class="video-title"><strong>{code}</strong></div></a>'
    for key, code in zip(DETAIL_IDS, CODES)
) + "</div>"
UNKNOWN = '<div id="magnets-content"></div>'
EMPTY = '<div class="magnet-empty">NO MAGNETS</div>'
VERSION = (f'<div class="item" data-size="6000"><div class="magnet-name">'
           f'<a href="magnet:?xt=urn:btih:{HASH}">1080p</a></div></div>')


@pytest.fixture
def fixture_source(tmp_path, monkeypatch):
    async def no_background_action(*args, **kwargs):
        return None

    with monkeypatch.context() as m:
        m.setattr(config, "DB_PATH", tmp_path / "feed-outcome.sqlite")
        settings_store.invalidate()
        db.init_db()
        settings_store.set_many({"auth.enabled": False, "feed.interval_sec": 600})
        with db.session() as conn:
            conn.execute("DELETE FROM sources")
        source = sources.save_source({"kind": "javdb", "name": "Synthetic",
                                      "params": {"pages": 1, "max_details": 2}})
        m.setattr(javdb_auth, "stored_cookie", lambda: "")
        m.setattr(sites_javdb, "_pick", lambda url: (None, None))
        m.setattr(sites_javdb, "_DETAIL_CACHE", {})
        m.setattr(sites_javdb, "_DETAIL_LOCKS", {})
        m.setattr(sites, "backfill_meta", no_background_action)
        m.setattr(covers, "enqueue_many", lambda *args: None)
        m.setattr(translate_worker, "enqueue_source_hashes", lambda *args: None)
        m.setattr(rules, "apply_new", no_background_action)
        try:
            yield source
        finally:
            settings_store.invalidate()


@pytest.mark.parametrize("entry", ["source", "all", "api"])
@pytest.mark.parametrize("expected, bodies, failed, confirmed, items", [
    ("partial", (UNKNOWN, VERSION), 1, 1, 1),
    ("ok_new", (EMPTY, VERSION), 0, 2, 1),
    ("failed", (UNKNOWN, UNKNOWN), 2, 0, 0),
], ids=["partial", "success", "failed"])
def test_refresh_outcome_matches_stored_round(
    monkeypatch, fixture_source, entry, expected, bodies, failed, confirmed, items,
):
    source = fixture_source
    detail_html = {
        f"/v/{key}": f'<h2 class="title">{code} Synthetic</h2>{body}'
        for key, code, body in zip(DETAIL_IDS, CODES, bodies)
    }
    requests = []

    async def fake_get(url, **kwargs):
        path = urlsplit(url).path
        requests.append(path)
        if path in detail_html:
            page = detail_html[path]
        else:
            assert urlsplit(url).query == "page=1" and not path.startswith("/v/")
            page = LIST
        return page.encode(), "text/html", url

    async def refresh():
        if entry == "source":
            return await feed.refresh_source(source)
        if entry == "all":
            return await feed.refresh_all()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://example.invalid") as client:
            response = await client.post("/api/refresh")
        assert response.status_code == 200
        return response.json()

    monkeypatch.setattr(sites.net, "get", fake_get)
    result = asyncio.run(refresh())
    ok = expected == "ok_new"
    if entry == "source":
        row = result
    else:
        assert result["ok"] is ok and result["new"] == items
        [row] = result["results"]
        for key, value in {"FAILS": 0, "RUNS": 0, "LAST_RUN": 0, "LOOP_ERROR": None, "BACKOFF_UNTIL": 0}.items():
            monkeypatch.setattr(feed, key, value)
        feed._apply_result(result)
        assert feed.FAILS == int(not ok)
        assert feed.next_delay() == (600 if ok else 1200)

    assert row["ok"] is ok
    assert row["items"] == row["new"] == items
    assert row["hashes"] == ([HASH] if items else [])
    assert len(requests) == 3 and requests[1:] == [f"/v/{key}" for key in DETAIL_IDS]
    assert collect_reasons.get_gate("javdb") is None

    with db.session() as conn:
        [stored] = conn.execute("SELECT ok, stats FROM source_rounds WHERE source_id=?", (source["id"],)).fetchall()
        [state_first, state_second] = conn.execute(
            "SELECT last_result, fail_count, last_attempt_at, cooldown_until FROM detail_state "
            "WHERE source_id=? ORDER BY detail_key", (source["id"],),
        ).fetchall()
        count = conn.execute("SELECT COUNT(*) FROM source_items WHERE source_id=?", (source["id"],)).fetchone()[0]
        pending = conn.execute("SELECT COUNT(*) FROM detail_pending WHERE source_id=?", (source["id"],)).fetchone()[0]

    counted = {"http_requests": 3, "detail_requests": 2, "details_attempted": 2, "details_failed": failed,
               "details_success": items, "details_empty": confirmed - items}
    stats = json.loads(stored["stats"])
    for key, value in counted.items():
        assert row["stats"][key] == stats[key] == value
    assert count == items and pending == failed and stored["ok"] == int(ok)
    assert stats.get("details_committed", 0) == confirmed
    assert stats.get("reasons", {}) == ({"detail_structure_unknown": failed} if failed else {})
    for state, body in zip((state_first, state_second), bodies):
        assert state["last_result"] == {UNKNOWN: "detail_structure_unknown", EMPTY: "no_magnet", VERSION: "stored"}[body]
        assert state["fail_count"] == int(body == UNKNOWN)
        assert state["cooldown_until"] == (state["last_attempt_at"] + 300 if body == UNKNOWN else 0)
    assert stats["outcome"] == expected
    assert row.get("outcome") == stats["outcome"]
