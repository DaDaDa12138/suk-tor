"""Download state semantics: exact hash vs same-code history (v2026-12-23r).

One boolean used to carry two meanings ("this hash was sent" and "some version
of this code was sent"). These tests pin the split: download_state /
exact_downloaded describe the current infohash, same_code_history describes
other hashes and never turns into a completion badge for this card.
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
PREFIX = "dsr-"


def _item(infohash: str, title: str, code: str, code_key: str, *, size: int = 2 * 1024**3,
          seeders: int = 10, age: int = 0) -> dict[str, Any]:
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
        "seeders": seeders,
        "leechers": 0,
        "completed": 1,
        "published_at": NOW - age,
        "trusted": True,
    }


def _hash(n: int) -> str:
    return (f"{n:02x}" * 20)[:40]


def call(method: str, path: str, **kwargs: Any) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            return await client.request(method, path, **kwargs)

    return asyncio.run(run())


@pytest.fixture(autouse=True)
def _clean() -> Any:
    hashes = [_hash(i) for i in range(1, 40)]
    with db.session() as conn:
        marks = ",".join("?" for _ in hashes)
        conn.execute(f"DELETE FROM download_log WHERE infohash IN ({marks})", hashes)
        conn.execute(f"DELETE FROM torrents WHERE infohash IN ({marks})", hashes)
        conn.execute(f"DELETE FROM downloaded_codes WHERE code_key LIKE '{PREFIX}%'")
    yield
    with db.session() as conn:
        marks = ",".join("?" for _ in hashes)
        conn.execute(f"DELETE FROM download_log WHERE infohash IN ({marks})", hashes)
        conn.execute(f"DELETE FROM torrents WHERE infohash IN ({marks})", hashes)
        conn.execute(f"DELETE FROM downloaded_codes WHERE code_key LIKE '{PREFIX}%'")


def _log(infohash: str, status: str) -> None:
    repo.log_download(infohash, qbit_hash=None, savepath="/downloads", category="x", status=status)


def _feed(q: str, **params: Any) -> dict[str, Any]:
    query = {"q": q, "include_downloaded": "true", "all_versions": "true", "limit": "50"}
    query.update({k: str(v) for k, v in params.items()})
    resp = call("GET", "/api/feed?" + "&".join(f"{k}={v}" for k, v in query.items()))
    assert resp.status_code == 200, resp.text
    return resp.json()


def _by_hash(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(i["infohash"]): i for i in body["items"]}


def test_exact_completed_hash_reports_completed_state_and_no_other_history() -> None:
    a = _hash(1)
    repo.upsert_items([_item(a, "DSR-001 first", "DSR-001", f"{PREFIX}001")])
    _log(a, "completed")
    item = _by_hash(_feed("DSR-001"))[a]
    assert item["download_state"] == "completed"
    assert item["exact_downloaded"] is True
    assert item["downloaded"] is True  # compat field stays
    hist = item["same_code_history"]
    assert hist["exists"] is True
    assert hist["count"] == 0
    assert hist["current_hash_in_history"] is True
    assert hist["ambiguous"] is False


def test_same_code_other_hash_history_never_marks_this_hash_completed() -> None:
    a, b = _hash(2), _hash(3)
    repo.upsert_items([
        _item(a, "DSR-002 first", "DSR-002", f"{PREFIX}002", size=3 * 1024**3),
        _item(b, "DSR-002 second", "DSR-002", f"{PREFIX}002", size=2 * 1024**3),
    ])
    _log(a, "completed")
    rows = _by_hash(_feed("DSR-002"))
    assert rows[b]["download_state"] == "never"
    assert rows[b]["exact_downloaded"] is False
    assert rows[b]["downloaded"] is False
    hist = rows[b]["same_code_history"]
    assert hist["exists"] is True
    assert hist["count"] == 1
    assert hist["current_hash_in_history"] is False
    # The completed hash still reports its own exact state.
    assert rows[a]["download_state"] == "completed"


def test_removed_current_hash_is_distinct_from_other_hash_history() -> None:
    a, b = _hash(4), _hash(5)
    repo.upsert_items([
        _item(a, "DSR-003 first", "DSR-003", f"{PREFIX}003"),
        _item(b, "DSR-003 second", "DSR-003", f"{PREFIX}003"),
    ])
    _log(a, "removed")
    rows = _by_hash(_feed("DSR-003"))
    assert rows[a]["download_state"] == "removed"
    assert rows[a]["exact_downloaded"] is True
    assert rows[b]["download_state"] == "never"
    assert rows[b]["same_code_history"]["count"] == 1
    assert rows[b]["same_code_history"]["current_hash_in_history"] is False


def test_ledger_only_history_marks_same_code_history_not_current_hash() -> None:
    a, b = _hash(6), _hash(7)
    repo.upsert_items([
        _item(a, "DSR-004 first", "DSR-004", f"{PREFIX}004"),
        _item(b, "DSR-004 second", "DSR-004", f"{PREFIX}004"),
    ])
    # qB task cleaned up: only the code ledger survives, no download_log rows.
    repo.record_code(f"{PREFIX}004", "DSR-004", infohash=a, title="DSR-004 first", status="completed")
    rows = _by_hash(_feed("DSR-004"))
    assert rows[b]["download_state"] == "never"
    assert rows[b]["downloaded"] is False
    hist = rows[b]["same_code_history"]
    assert hist["exists"] is True
    assert hist["count"] == 1
    assert hist["current_hash_in_history"] is False
    # The hash recorded in the ledger is the one named by current_hash_in_history.
    assert rows[a]["same_code_history"]["current_hash_in_history"] is True


def test_ambiguous_identity_does_not_merge_same_code_history() -> None:
    a, b = _hash(8), _hash(9)
    # "DSR-005" and "DSR005" normalize to the same code, but the second title
    # lacks the display code, so identity evidence is ambiguous.
    repo.upsert_items([
        _item(a, "DSR-005 alpha", "DSR-005", "DSR-005"),
        _item(b, "no display code here", "DSR005", "DSR005"),
    ])
    _log(a, "completed")
    # Query by the second key: ambiguous identity must not pull in the alias.
    rows = _by_hash(_feed("DSR005"))
    item = rows[b]
    hist = item["same_code_history"]
    assert hist["ambiguous"] is True
    # Ambiguous keys are never merged: only b's own (empty) history is counted.
    assert hist["count"] == 0
    assert hist["current_hash_in_history"] is False
    assert item["identity"]["status"] == "ambiguous"


def test_hide_exact_downloaded_only_hides_the_sent_hash() -> None:
    a, b = _hash(10), _hash(11)
    repo.upsert_items([
        _item(a, "DSR-006 first", "DSR-006", f"{PREFIX}006"),
        _item(b, "DSR-006 second", "DSR-006", f"{PREFIX}006"),
    ])
    _log(a, "completed")
    rows = _by_hash(_feed("DSR-006", hide_exact_downloaded="true"))
    assert a not in rows
    assert b in rows
    assert rows[b]["same_code_history"]["count"] == 1


def test_hide_code_history_hides_every_version_of_the_code() -> None:
    a, b = _hash(12), _hash(13)
    repo.upsert_items([
        _item(a, "DSR-007 first", "DSR-007", f"{PREFIX}007"),
        _item(b, "DSR-007 second", "DSR-007", f"{PREFIX}007"),
    ])
    _log(a, "removed")
    body = _feed("DSR-007", hide_code_history="true")
    assert body["total"] == 0
    assert body["items"] == []


def test_source_view_does_not_borrow_size_from_another_source() -> None:
    a = _hash(14)
    with db.session() as conn:
        for sid, name in ((901, "DSR source A"), (902, "DSR source B")):
            conn.execute(
                "INSERT INTO sources(id, name, url, kind, enabled, params) VALUES(?,?,?,?,?,?)",
                (sid, name, f"https://suk.test/source/{sid}", "javbus_api", 1, "{}"),
            )
    try:
        repo.upsert_items([_item(a, "DSR-008 first", "DSR-008", f"{PREFIX}008", size=2 * 1024**3)],
                          source_id=901)
        repo.upsert_items([_item(a, "DSR-008 first", "DSR-008", f"{PREFIX}008", size=9 * 1024**3)],
                          source_id=902)
        _log(a, "completed")
        one = _by_hash(_feed("DSR-008", source_id=901))[a]
        two = _by_hash(_feed("DSR-008", source_id=902))[a]
        assert one["size_bytes"] == 2 * 1024**3
        assert two["size_bytes"] == 9 * 1024**3
        # Download state is hash-level (same infohash) and does not depend on source.
        assert one["download_state"] == two["download_state"] == "completed"
        assert one["same_code_history"]["count"] == two["same_code_history"]["count"] == 0
    finally:
        with db.session() as conn:
            conn.execute("DELETE FROM source_items WHERE source_id IN (901, 902)")
            conn.execute("DELETE FROM sources WHERE id IN (901, 902)")


def test_download_history_is_readonly_and_lists_log_and_ledger_rows(monkeypatch) -> None:
    """The history detail behind the soft warning reads the local ledger only."""
    a, b = _hash(15), _hash(16)
    repo.upsert_items([
        _item(a, "DSR-010 first", "DSR-010", f"{PREFIX}010"),
        _item(b, "DSR-010 second", "DSR-010", f"{PREFIX}010"),
    ])
    _log(a, "completed")
    repo.record_code(f"{PREFIX}010", "DSR-010", infohash=a, title="DSR-010 first", status="completed")

    def _boom() -> Any:
        raise AssertionError("history must not talk to qBittorrent")

    from app.api import downloads as downloads_api
    monkeypatch.setattr(downloads_api, "shared_client", _boom)
    resp = call("GET", "/api/downloads/history?code_key=DSR010")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True and body["readonly"] is True
    assert body["requested"]["code_key"] == "DSR010"
    assert body["ambiguous"] is False
    assert body["count"] == len(body["items"]) == 1
    item = body["items"][0]
    assert item["infohash"] == a
    assert item["status"] == "completed"
    assert item["code"] == "DSR-010"
    assert item["added_at"] > 0
    # Second call asks about the sibling hash: the row exists but is not "current".
    body2 = call("GET", f"/api/downloads/history?infohash={b}").json()
    assert body2["items"] and body2["items"][0]["current"] is False
    # Ledger-only entry is shown when the per-hash log row is gone.
    with db.session() as conn:
        conn.execute("DELETE FROM download_log WHERE infohash=?", (a,))
    body3 = call("GET", f"/api/downloads/history?code_key=DSR010&infohash={a}").json()
    assert body3["items"] and body3["items"][0]["ledger_only"] is True
    assert body3["items"][0]["current"] is True


def test_feed_rows_carry_bounded_source_relations() -> None:
    a = "9f" * 20  # unique: _hash(17) collides with the shared "1"*40 fixture
    with db.session() as conn:
        for sid, name, kind, enabled in (
            (911, "DSR rel A", "javbus_api", 1),
            (912, "DSR rel B", "javbus_api", 1),
            (913, "DSR rel off", "javbus_api", 0),
        ):
            conn.execute(
                "INSERT INTO sources(id, name, url, kind, enabled, params) VALUES(?,?,?,?,?,?)",
                (sid, name, f"https://suk.test/source/{sid}", kind, enabled, "{}"),
            )
    try:
        repo.upsert_items([_item(a, "DSR-011 first", "DSR-011", f"{PREFIX}011", size=2 * 1024**3)],
                          source_id=911)
        repo.upsert_items([_item(a, "DSR-011 first", "DSR-011", f"{PREFIX}011", size=5 * 1024**3)],
                          source_id=912)
        repo.upsert_items([_item(a, "DSR-011 first", "DSR-011", f"{PREFIX}011", size=3 * 1024**3)],
                          source_id=913)
        item = _by_hash(_feed("DSR-011"))[a]
        rels = item["source_relations"]
        assert len(rels) == 3
        by_sid = {r["source_id"]: r for r in rels}
        assert by_sid[911]["selected"] is True
        assert by_sid[911]["via"] == "owner"
        assert by_sid[912]["via"] == "relation"
        assert by_sid[912]["can_send"] is True
        assert by_sid[912]["evidence_status"] == "verified"
        assert by_sid[912]["size_bytes"] == 5 * 1024**3
        assert by_sid[913]["enabled"] is False
        assert by_sid[913]["can_send"] is False
        assert by_sid[913]["reason"] == "来源已停用"
        assert by_sid[913]["evidence_status"] == "unavailable"
        # Source view marks its own relation as the selected one.
        one = _by_hash(_feed("DSR-011", source_id=912))[a]
        assert {r["source_id"]: r["selected"] for r in one["source_relations"]}[912] is True
    finally:
        with db.session() as conn:
            conn.execute("DELETE FROM torrents WHERE infohash=?", (a,))
            conn.execute("DELETE FROM source_items WHERE source_id IN (911,912,913)")
            conn.execute("DELETE FROM sources WHERE id IN (911,912,913)")
