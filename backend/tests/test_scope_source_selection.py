"""Selected-source scope eligibility must match the actual smart send path.

The scope token is the confirmation credential for a one-click send: it may only
be minted when the selected source has an enabled source relation for the exact
hash and a trustworthy source-local code identity.  Missing relations and
unverified legacy keys must fail closed before any token is issued.
"""
from __future__ import annotations

import asyncio
import time
import urllib.parse
from typing import Any

import httpx
import pytest

from app import db, repo, selector, smart
from app.api import downloads
from app.main import app

GIB = 1024**3


class FakeQbit:
    def __init__(self) -> None:
        self.added: list[str] = []
        self.add_calls = 0
        self.info_calls = 0
        self.tasks: list[dict[str, Any]] = []

    async def info(self) -> list[dict[str, Any]]:
        self.info_calls += 1
        return list(self.tasks)

    async def add(self, magnet: str, **kwargs: Any) -> bool:
        self.add_calls += 1
        self.added.append(magnet)
        return True

    async def ensure_category_exists(self, name: str) -> None:
        return None


@pytest.fixture(autouse=True)
def _clean():
    db.init_db()
    smart.reset_probe_cache()
    tables = ("smart_operations", "deferred_downloads", "download_log",
              "downloaded_codes", "source_items", "torrents", "sources")
    with db.session() as conn:
        for table in tables:
            conn.execute(f"DELETE FROM {table}")
    yield
    with db.session() as conn:
        for table in tables:
            conn.execute(f"DELETE FROM {table}")
    smart.reset_probe_cache()


def _call(method: str, path: str, **kwargs: Any) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            return await client.request(method, path, **kwargs)

    return asyncio.run(run())


def _source(name: str = "src", *, kind: str = "javdb", enabled: int = 1) -> int:
    with db.session() as conn:
        return int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
            (name, f"https://example.invalid/{name}", enabled, kind, "{}", int(time.time())),
        ).lastrowid)


def _item(h: str, code: str, size: int, title: str) -> dict[str, Any]:
    key = code.replace("-", "")
    return {
        "infohash": h, "title": title, "view_url": f"https://example.invalid/v/{h}",
        "magnet": "magnet:?xt=urn:btih:" + h, "size_bytes": size,
        "seeders": 1, "leechers": 0, "completed": 0,
        "code": code, "code_key": key, "tags": "1080p", "version_tags": "",
    }


def _scope(params: dict[str, Any]) -> httpx.Response:
    return _call("GET", "/api/feed/scope?" + urllib.parse.urlencode(params))


def _live(mapping: dict[str, int]):
    async def fn(rows):
        return {h: {"seeders": s, "leechers": 0, "completed": 0} for h, s in mapping.items()}

    return fn


def _insert_source_item(
    sid: int, h: str, *, key: str, state: str | None = None,
    title: str | None = None, version_title_raw: str | None = None,
    size: int = 6 * GIB,
) -> None:
    now = int(time.time())
    with db.session() as conn:
        conn.execute(
            """INSERT INTO source_items(
                   source_id, infohash, first_at, posted_at, title, url,
                   time_kind, time_precision, time_source, size_bytes, magnet,
                   version_title_raw, source_code_key, source_code_state)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (sid, h, now - 60, now - 60, title, f"https://example.invalid/view/{h}",
             "source_published", "second", "synthetic", size,
             f"magnet:?xt=urn:btih:{h}", version_title_raw, key, state),
        )


def _assert_source_mismatch(r: httpx.Response, *, contains: str = "") -> dict[str, Any]:
    assert r.status_code == 409, r.text
    body = r.json()
    assert body.get("ok") is False and body.get("code") == "source_mismatch"
    assert body.get("error") and body.get("detail")
    if contains:
        assert contains in (body.get("error") or body.get("detail") or "")
    assert "scope_token" not in body and "confirmation_token" not in body
    return body


def test_exact_scope_rejects_missing_source_relation() -> None:
    main = _source("main")
    other = _source("other", kind="nyaa")
    h = "1" * 40
    repo.upsert_items([_item(h, "SRC-001", 6 * GIB, "SRC-001 1080p main")], source_id=main)

    # The selected source has no relation for this exact hash: never fall back
    # to the global torrent row / another source's code.
    r = _scope({"mode": "exact", "infohash": h, "code_key": "SRC001", "source_id": other})
    _assert_source_mismatch(r, contains="没有这条种子的证据")

    # Unknown source id is also not a valid selected source.
    r = _scope({"mode": "exact", "infohash": h, "code_key": "SRC001", "source_id": 99999999})
    _assert_source_mismatch(r)

    # Work mode with an explicit hash also must not mint from a missing relation.
    r = _scope({"mode": "work", "infohash": h, "code_key": "SRC001", "source_id": other})
    _assert_source_mismatch(r)


def test_exact_scope_rejects_owner_only_legacy_without_relation() -> None:
    other = _source("other", kind="nyaa")
    h_owner = "2" * 40
    now = int(time.time())
    with db.session() as conn:
        conn.execute(
            """INSERT INTO torrents(infohash,title,code,code_key,size_bytes,seeders,
                   source_id,magnet,view_url,published_at,first_seen,last_seen)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (h_owner, "LEG-003 owner only", "LEG-003", "LEG003", 6 * GIB, 1,
             other, f"magnet:?xt=urn:btih:{h_owner}",
             f"https://example.invalid/view/{h_owner}", now, now, now),
        )
    r = _scope({"mode": "exact", "infohash": h_owner, "code_key": "LEG003", "source_id": other})
    _assert_source_mismatch(r)


def test_exact_scope_rejects_untrusted_source_identity() -> None:
    main = _source("main")
    other = _source("other", kind="nyaa")
    h_legacy = "3" * 40
    repo.upsert_items([_item(h_legacy, "SRC-002", 6 * GIB, "SRC-002 main owner")], source_id=main)
    _insert_source_item(other, h_legacy, key="SRC-002", state=None)
    r = _scope({"mode": "exact", "infohash": h_legacy, "source_id": other})
    _assert_source_mismatch(r, contains="没有可验证")

    # Supplying the copied global code must not turn the unverified key into
    # a selected-source identity either.
    r = _scope({"mode": "exact", "infohash": h_legacy, "code_key": "SRC002", "source_id": other})
    _assert_source_mismatch(r, contains="没有可验证")


def test_exact_scope_rejects_disabled_source() -> None:
    disabled = _source("disabled", enabled=0)
    h_off = "4" * 40
    repo.upsert_items([_item(h_off, "OFF-001", 6 * GIB, "OFF-001 disabled source")], source_id=disabled)
    r = _scope({"mode": "exact", "infohash": h_off, "code_key": "OFF001", "source_id": disabled})
    _assert_source_mismatch(r)


def test_exact_scope_accepts_dual_sources_trusted_identities_and_global_legacy() -> None:
    jd = _source("JavDB", kind="javdb")
    suk = _source("SUK", kind="nyaa")
    h = "5" * 40
    repo.upsert_items([_item(h, "JAV-333", 5 * GIB, "JAV-333 JavDB title")], source_id=jd)
    repo.upsert_items([_item(h, "SUK-333", 4 * GIB, "SUK-333 SUK title")], source_id=suk)

    # Same hash, two legitimate selected sources: each mints for its own code.
    r_jd = _scope({"mode": "exact", "infohash": h, "code_key": "JAV333", "source_id": jd})
    assert r_jd.status_code == 200, r_jd.text
    body_jd = r_jd.json()
    assert body_jd["ok"] is True and body_jd["target"] == h and body_jd["scope_token"]
    payload_jd = smart.verify_scope_token(body_jd["scope_token"], "anonymous")
    assert payload_jd and payload_jd["scope"]["source_id"] == jd

    r_suk = _scope({"mode": "exact", "infohash": h, "code_key": "SUK333", "source_id": suk})
    assert r_suk.status_code == 200, r_suk.text
    payload_suk = smart.verify_scope_token(r_suk.json()["scope_token"], "anonymous")
    assert payload_suk and payload_suk["scope"]["source_id"] == suk

    # Existing code mismatch contract remains 400 for a valid selected source.
    r_bad = _scope({"mode": "exact", "infohash": h, "code_key": "JAV333", "source_id": suk})
    assert r_bad.status_code == 400, r_bad.text

    # No source_id keeps the legacy global path available.
    r_global = _scope({"mode": "exact", "infohash": h, "code_key": "SUK333"})
    assert r_global.status_code == 200, r_global.text
    assert r_global.json()["scope_token"]

    # A collector-marked source_code_state='source' identity without an own
    # title is still a valid selected-source identity path.
    jb = _source("JavBus", kind="javbus")
    h_trust = "6" * 40
    repo.upsert_items([_item(h_trust, "OWN-001", 5 * GIB, "OWN-001 owner title")], source_id=suk)
    _insert_source_item(jb, h_trust, key="TRUST-101", state="source", size=5 * GIB)
    r_trust = _scope({"mode": "exact", "infohash": h_trust, "code_key": "TRUST101", "source_id": jb})
    assert r_trust.status_code == 200, r_trust.text
    assert r_trust.json()["target"] == h_trust
    assert r_trust.json()["scope_token"]


def test_smart_exact_never_issues_confirmation_token_for_unselected_invalid_source(monkeypatch) -> None:
    main = _source("main")
    other = _source("other", kind="nyaa")
    h = "9" * 40
    repo.upsert_items([_item(h, "BIG-009", 12 * GIB, "BIG-009 12G main")], source_id=main)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({h: 20}))

    # Even a manually minted scope token bound to a source with no relation for
    # this hash must not lead to a >10 GiB confirmation token.
    scope = smart.normalize_scope({"source_id": other})
    token, _exp = smart.mint_scope_token("anonymous", "exact", h, scope)
    r = _call("POST", "/api/downloads/smart", json={
        "request_id": "req-scope-big-invalid-1", "mode": "exact", "code_key": "BIG009",
        "infohash": h, "source_id": other, "scope_token": token,
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body.get("status") != "confirmation_required", body
    assert "confirmation_token" not in body
    assert fake.add_calls == 0

    # Same for a relation whose legacy key has no trustworthy source identity.
    h2 = "a" * 40
    repo.upsert_items([_item(h2, "BIG-010", 12 * GIB, "BIG-010 12G main")], source_id=main)
    _insert_source_item(other, h2, key="BIG010", state=None, size=12 * GIB)
    scope2 = smart.normalize_scope({"source_id": other})
    token2, _exp2 = smart.mint_scope_token("anonymous", "exact", h2, scope2)
    r2 = _call("POST", "/api/downloads/smart", json={
        "request_id": "req-scope-big-invalid-2", "mode": "exact", "code_key": "BIG010",
        "infohash": h2, "source_id": other, "scope_token": token2,
    })
    assert r2.status_code == 200, r2.text
    body2 = r2.json()
    assert body2.get("status") != "confirmation_required", body2
    assert "confirmation_token" not in body2
    assert fake.add_calls == 0


def test_exact_scope_selected_source_normal_smart_send_still_works(monkeypatch) -> None:
    sid = _source("normal")
    h = "7" * 40
    repo.upsert_items([_item(h, "NORM-001", 6 * GIB, "NORM-001 1080p")], source_id=sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({h: 20}))

    r = _scope({"mode": "exact", "infohash": h, "code_key": "NORM001", "source_id": sid})
    assert r.status_code == 200, r.text
    token = r.json()["scope_token"]

    sent = _call("POST", "/api/downloads/smart", json={
        "request_id": "req-scope-normal-1", "mode": "exact", "code_key": "NORM001",
        "infohash": h, "source_id": sid, "scope_token": token,
    })
    assert sent.status_code == 200, sent.text
    body = sent.json()
    assert body["status"] == "sent", body
    assert body["selected"]["infohash"] == h and body["selected"]["source_id"] == sid
    assert fake.add_calls == 1


def test_exact_scope_selected_source_oversize_confirmation_retry_still_works(monkeypatch) -> None:
    sid = _source("oversize")
    h = "8" * 40
    repo.upsert_items([_item(h, "BIG-001", 12 * GIB, "BIG-001 12G")], source_id=sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({h: 20}))

    r = _scope({"mode": "exact", "infohash": h, "code_key": "BIG001", "source_id": sid})
    assert r.status_code == 200, r.text
    token = r.json()["scope_token"]

    first = _call("POST", "/api/downloads/smart", json={
        "request_id": "req-scope-big-1", "mode": "exact", "code_key": "BIG001",
        "infohash": h, "source_id": sid, "scope_token": token,
    })
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["status"] == "confirmation_required" and body["reason"] == "oversize"
    assert body["selected"]["source_id"] == sid and body["confirmation_token"]
    assert fake.add_calls == 0

    retry = _call("POST", "/api/downloads/smart", json={
        "request_id": "req-scope-big-2", "mode": "exact", "code_key": "BIG001",
        "infohash": h, "source_id": sid, "scope_token": token,
        "confirmation_token": body["confirmation_token"],
    })
    assert retry.status_code == 200, retry.text
    assert retry.json()["status"] == "sent", retry.text
    assert fake.add_calls == 1


@pytest.fixture
def work_versions(monkeypatch):
    sid = _source("versions", kind="nyaa")
    first, best = "b" * 40, "c" * 40
    repo.upsert_items([
        _item(first, "SRC-001", 4 * GIB, "SRC-001 first"),
        _item(best, "SRC-001", 6 * GIB, "SRC-001 best"),
    ], source_id=sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({first: 20, best: 20}))
    return sid, first, best, fake


def _preflight_request(**params: Any) -> dict[str, Any]:
    r = _scope(params)
    assert r.status_code == 200, r.text
    return {**params, "scope_token": r.json()["scope_token"], "request_id": "req-version-001"}


def _remove_relation(sid: int, h: str) -> None:
    with db.session() as conn:
        conn.execute("DELETE FROM source_items WHERE source_id=? AND infohash=?", (sid, h))


def _assert_refresh(payload: dict[str, Any], fake: FakeQbit) -> None:
    r = _call("POST", "/api/downloads/smart", json=payload)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["request_id"] == payload["request_id"]
    assert body["status"] == "scope_changed", body
    assert body["submit_disposition"] == "not_attempted"
    assert "刷新" in body["error"]
    assert "confirmation_token" not in body
    assert fake.add_calls == 0


@pytest.mark.parametrize("mode", ["work", "exact"])
@pytest.mark.parametrize("change", ["removed", "disabled", "untrusted"])
def test_selected_item_updated_after_preflight(work_versions, mode, change) -> None:
    sid, first, _, fake = work_versions
    params = dict(mode=mode, source_id=sid, infohash=first, code_key="SRC001")
    payload = _preflight_request(**params)
    if change == "removed":
        _remove_relation(sid, first)
    elif change == "disabled":
        with db.session() as conn:
            conn.execute("UPDATE sources SET enabled=0 WHERE id=?", (sid,))
    else:
        with db.session() as conn:
            conn.execute("""UPDATE source_items SET title=NULL, version_title_raw=NULL,
                            source_code_state=NULL WHERE source_id=? AND infohash=?""", (sid, first))
    _assert_source_mismatch(_scope(params))
    _assert_refresh(payload, fake)
    assert fake.info_calls == 0


def test_work_original_relation_removed_during_probe(work_versions, monkeypatch) -> None:
    sid, first, best, fake = work_versions
    payload = _preflight_request(mode="work", source_id=sid, infohash=first, code_key="SRC001")

    async def live(rows):
        _remove_relation(sid, first)
        return await _live({first: 20, best: 20})(rows)

    monkeypatch.setattr(selector, "live_stats", live)
    _assert_refresh(payload, fake)


@pytest.mark.parametrize("with_item", [True, False])
def test_selected_work_can_rank_versions_and_replay(work_versions, with_item) -> None:
    sid, first, best, fake = work_versions
    params = {"infohash": first} if with_item else {"code_key": "SRC001"}
    payload = _preflight_request(mode="work", source_id=sid, **params)
    sent = _call("POST", "/api/downloads/smart", json=payload).json()
    assert sent["status"] == "sent", sent
    assert sent["selected"]["infohash"] == best and sent["selected"]["source_id"] == sid
    _remove_relation(sid, first)
    replay = _call("POST", "/api/downloads/smart", json=payload).json()
    assert replay["replayed"] is True and replay["status"] == "sent"
    assert replay["selected"] == sent["selected"]
    assert fake.add_calls == 1
