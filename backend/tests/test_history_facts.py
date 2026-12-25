"""v2026-12-23t: one history fact, shared by list/count SQL, selector, DTO and API.

Every consumer (feed rows, history filter SQL, selector.scope_versions, the
history endpoint) must agree on the same verified alias group and on the same
"current hash vs other version vs ledger-only" split.  No boolean is allowed to
carry two meanings, and no SQL may fall back to raw ``t.code_key`` after alias
verification.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx
import pytest

from app import db, repo
from app.main import app

NOW = int(time.time())
PREFIX = "hst-"
GIB = 1024**3


def _hash(n: int) -> str:
    return (f"{n:02x}" * 20)[:40]


def _item(infohash: str, title: str, code: str, code_key: str, *, size: int = 2 * GIB) -> dict[str, Any]:
    return {
        "infohash": infohash,
        "title": title,
        "code": code,
        "code_key": code_key,
        "view_url": f"https://suk.test/view/{infohash}",
        "torrent_url": None,
        "magnet": f"magnet:?xt=urn:btih:{infohash}",
        "category_id": "2_2",
        "category_name": "Real Life - Videos",
        "size_bytes": size,
        "seeders": 10,
        "leechers": 0,
        "completed": 1,
        "published_at": NOW,
        "trusted": True,
    }


def call(method: str, path: str, **kwargs: Any) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            return await client.request(method, path, **kwargs)

    return asyncio.run(run())


@pytest.fixture(autouse=True)
def _clean() -> Any:
    keys = [f"{PREFIX}101", f"{PREFIX}201", f"{PREFIX}301", f"{PREFIX}401", f"{PREFIX}501"]
    hashes = [_hash(i) for i in range(1, 12)]
    with db.session() as conn:
        marks = ",".join("?" for _ in hashes)
        for k in keys:
            conn.execute("DELETE FROM downloaded_codes WHERE code_key LIKE ?", (k.upper() + "%",))
            conn.execute("DELETE FROM downloaded_codes WHERE code_key LIKE ?", (k + "%",))
        conn.execute(f"DELETE FROM download_log WHERE infohash IN ({marks})", hashes)
        conn.execute(f"DELETE FROM torrents WHERE infohash IN ({marks})", hashes)
    yield
    with db.session() as conn:
        marks = ",".join("?" for _ in hashes)
        for k in keys:
            conn.execute("DELETE FROM downloaded_codes WHERE code_key LIKE ?", (k.upper() + "%",))
            conn.execute("DELETE FROM downloaded_codes WHERE code_key LIKE ?", (k + "%",))
        conn.execute(f"DELETE FROM download_log WHERE infohash IN ({marks})", hashes)
        conn.execute(f"DELETE FROM torrents WHERE infohash IN ({marks})", hashes)


def _log(infohash: str, status: str) -> None:
    repo.log_download(infohash, qbit_hash=None, savepath="/downloads", category="x", status=status)


def _feed(q: str, **params: Any) -> dict[str, Any]:
    query = {"q": q, "include_downloaded": "true", "all_versions": "true", "limit": "50"}
    query.update({k: str(v) for k, v in params.items()})
    resp = call("GET", "/api/feed?" + "&".join(f"{k}={v}" for k, v in query.items()))
    assert resp.status_code == 200, resp.text
    return resp.json()


def _hashes(body: dict[str, Any]) -> set[str]:
    return {str(i["infohash"]) for i in body["items"]}


def _by_hash(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(i["infohash"]): i for i in body["items"]}


def test_verified_alias_group_shares_one_history_fact() -> None:
    h_raw, h_norm = _hash(1), _hash(2)
    raw, norm = "HST-101", "HST101"
    repo.upsert_items([
        _item(h_raw, "HST-101 first", raw, raw),
        _item(h_norm, "HST101 second", raw, norm),
    ])
    _log(h_norm, "completed")

    rows = _by_hash(_feed("HST-101"))
    cur, other = rows[h_norm], rows[h_raw]
    # Current hash: completed + confirmed.
    assert cur["current_hash_seen"] is True
    assert cur["current_hash_confirmed"] is True
    assert cur["current_hash_completed"] is True
    assert cur["current_hash_state"] == "completed"
    assert cur["known_other_hash_count"] == 0
    assert cur["work_history_exists"] is True
    # Alias sibling: history exists for the work, but not for this hash.
    assert other["current_hash_seen"] is False
    assert other["current_hash_confirmed"] is False
    assert other["current_hash_completed"] is False
    assert other["current_hash_state"] == "never"
    assert other["known_other_hash_count"] == 1
    assert other["work_history_exists"] is True
    assert other["same_code_history"]["exists"] is True
    assert other["same_code_history"]["count"] == 1
    assert other["same_code_history"]["current_hash_in_history"] is False
    assert other["exact_downloaded"] is False

    # SQL filters use the same verified group, not the raw code_key.
    assert _hashes(_feed("HST-101", history="other")) == {h_raw}
    assert _hashes(_feed("HST-101", history="current")) == {h_norm}
    assert _hashes(_feed("HST-101", history="no_history")) == set()
    assert _hashes(_feed("HST-101", history="unknown")) == set()
    assert _hashes(_feed("HST-101", hide_exact_downloaded="1")) == {h_raw}
    assert _hashes(_feed("HST-101", hide_code_history="1")) == set()


def test_ledger_only_empty_hash_is_not_current_history() -> None:
    h = _hash(3)
    key = "HST-201"
    repo.upsert_items([_item(h, "HST-201 only ledger", key, key)])
    # Ledger row without an infohash: the code was sent once, but no version hash is confirmed.
    repo.record_code(key, key, infohash=None, status="completed")

    row = _by_hash(_feed(key))[h]
    assert row["work_history_exists"] is True
    assert row["ledger_only"] is True
    assert row["unknown_hash_history"] is True
    assert row["current_hash_seen"] is False
    assert row["current_hash_confirmed"] is False
    assert row["current_hash_completed"] is False
    assert row["known_other_hash_count"] == 0
    assert row["download_state"] == "never"
    assert row["exact_downloaded"] is False

    # Unknown history is visible as such; it is neither "no history" nor "sent this hash".
    assert _hashes(_feed(key, history="unknown")) == {h}
    assert _hashes(_feed(key, history="no_history")) == set()
    assert _hashes(_feed(key, history="current")) == set()
    assert _hashes(_feed(key, hide_exact_downloaded="1")) == {h}
    assert _hashes(_feed(key, hide_code_history="1")) == set()


def test_ambiguous_identity_is_flagged_and_filterable_as_unknown() -> None:
    h1, h2 = _hash(4), _hash(5)
    repo.upsert_items([
        _item(h1, "ambiguous title one", "HST-301", "HST-301"),
        _item(h2, "ambiguous title two", "HST301", "HST301"),
    ])
    # Both rows share the normalized code but titles don't carry it -> ambiguous.
    rows = _by_hash(_feed("ambiguous"))
    assert {h1, h2} <= set(rows)
    for h in (h1, h2):
        row = rows[h]
        assert row["ambiguous"] is True
        assert row["identity"]["status"] == "ambiguous"
        assert row["current_hash_seen"] is False
        assert row["work_history_exists"] is False
    assert {h1, h2} <= _hashes(_feed("ambiguous", history="unknown"))
    assert _hashes(_feed("ambiguous", history="current")) == set()


def test_history_endpoint_groups_current_other_and_ledger(monkeypatch) -> None:
    from app.api import downloads

    def boom(*a: Any, **k: Any) -> Any:  # pragma: no cover - never touched when read-only
        raise AssertionError("qB must not be touched by history")

    monkeypatch.setattr(downloads, "shared_client", boom)

    h_cur, h_other = _hash(6), _hash(7)
    raw, norm = "HST-401", "HST401"
    repo.upsert_items([
        _item(h_cur, "HST-401 current", raw, raw),
        _item(h_other, "HST401 other", raw, norm),
    ])
    _log(h_cur, "completed")
    _log(h_other, "removed")
    # Ledger-only row under the alias key with no usable hash.
    repo.record_code(norm, raw, infohash=None, status="added")

    resp = call("GET", f"/api/downloads/history?code_key={raw}&infohash={h_cur}&limit=50")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["readonly"] is True
    assert body["identity"]["status"] == "verified"
    groups = {str(i["infohash"]): i["group"] for i in body["items"]}
    assert groups[h_cur] == "current"
    assert groups[h_other] == "other"
    assert groups[""] == "ledger"
    assert body["groups"]["current"] >= 1
    assert body["groups"]["other"] >= 1
    assert body["groups"]["ledger"] >= 1


def test_scope_and_coverage_accept_unified_history_values() -> None:
    """The scope fingerprint and the coverage funnel must keep the unified
    history values; dropping them would make the one-click target window and
    the coverage counts disagree with the list the user is looking at."""
    import uuid

    from app import smart, sources as sources_mod

    for value in ("no_history", "same_code_new", "in_qb", "current", "other", "unknown", "not_current"):
        assert smart.normalize_scope({"history": value})["history"] == value
    assert smart.normalize_scope({"history": "bogus"})["history"] == ""

    suffix = uuid.uuid4().hex[:8]
    src = sources_mod.save_source({
        "name": f"History coverage {suffix}",
        "kind": "nyaa",
        "url": f"https://example.invalid/{suffix}/rss",
    })
    sid = int(src["id"])
    code_a, code_b = f"HC{suffix}-001", f"HC{suffix}-002"
    h_a1, h_a2, h_b = uuid.uuid4().hex, uuid.uuid4().hex, uuid.uuid4().hex
    repo.upsert_items([
        _item(h_a1, f"{code_a} first", code_a, code_a),
        _item(h_a2, f"{code_a} second", code_a, code_a),
        _item(h_b, f"{code_b} only", code_b, code_b),
    ], source_id=sid)
    _log(h_a1, "completed")

    def cov(**params: Any) -> dict[str, Any]:
        qs = "&".join(f"{k}={v}" for k, v in {"include_downloaded": "true", "all_versions": "true", **params}.items())
        resp = call("GET", f"/api/sources/{sid}/coverage?{qs}")
        assert resp.status_code == 200, resp.text
        return resp.json()

    assert cov(history="other")["filters"]["history"] == "other"
    assert cov(history="other")["views"]["total"] == 1
    assert cov(history="current")["filters"]["history"] == "current"
    assert cov(history="current")["views"]["total"] == 1
    assert cov(history="no_history")["views"]["total"] == 1
    assert cov(history="unknown")["views"]["total"] == 0
    assert cov(history="not_current")["views"]["total"] == 2
