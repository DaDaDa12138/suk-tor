"""v2026-12-23r: >10 GiB sends need a token-bound second confirmation.

The default 1-10 GiB window stays the auto-pick policy; an oversized version
the user explicitly picked is neither silently rejected nor silently sent.
"""

from __future__ import annotations

import asyncio
import time
import urllib.parse
from typing import Any

import httpx
import pytest

from app import db, repo, selector, settings_store, smart
from app.api import downloads
from app.main import app

GIB = 1024**3


class FakeQbit:
    def __init__(self) -> None:
        self.added: list[str] = []
        self.add_calls = 0
        self.tasks: list[dict[str, Any]] = []
        self.base_url = "http://127.0.0.1:8080"
        self.username = ""
        self.password = ""
        self.api_key = ""

    async def info(self) -> list[dict[str, Any]]:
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
    tables = ("smart_operations", "deferred_downloads", "download_log", "downloaded_codes",
              "source_items", "torrents", "sources", "source_rounds")
    with db.session() as conn:
        for t in tables:
            conn.execute(f"DELETE FROM {t}")
    old_save = settings_store.get("qbit.savepath")
    old_cat = settings_store.get("qbit.category")
    yield
    with db.session() as conn:
        for t in tables:
            conn.execute(f"DELETE FROM {t}")
    settings_store.set_many({"qbit.savepath": old_save or "", "qbit.category": old_cat or ""})
    smart.reset_probe_cache()


def _call(method: str, path: str, **kwargs: Any) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            return await client.request(method, path, **kwargs)

    return asyncio.run(run())


def _mint(mode: str, code_key: str = "", infohash: str = "", **params: Any) -> str:
    q = {"mode": mode, **{k: v for k, v in params.items() if v is not None}}
    if code_key:
        q["code_key"] = code_key
    if infohash:
        q["infohash"] = infohash
    r = _call("GET", "/api/feed/scope?" + urllib.parse.urlencode(q))
    assert r.status_code == 200, r.text
    return r.json()["scope_token"]


def _live(mapping: dict[str, int]):
    async def fn(rows):
        return {h: {"seeders": s, "leechers": 0, "completed": 0} for h, s in mapping.items()}

    return fn


def _source(name: str = "os") -> int:
    with db.session() as conn:
        return int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
            (name, f"https://example.test/{name}", 1, "javdb", "{}", int(time.time())),
        ).lastrowid)


def _item(h: str, code: str, size: int, title: str) -> dict[str, Any]:
    return {
        "infohash": h, "title": title, "view_url": f"https://example.test/v/{h}",
        "magnet": "magnet:?xt=urn:btih:" + h, "size_bytes": size, "seeders": 1,
        "leechers": 0, "completed": 0, "code": code, "code_key": code.replace("-", ""),
        "tags": "", "version_tags": "",
    }


BIG = "c" * 40
SMALL = "d" * 40


def _seed(sid: int, *, only_big: bool = False) -> None:
    items = [_item(BIG, "BIG-001", 12 * GIB, "BIG-001 12G")]
    if not only_big:
        items.append(_item(SMALL, "BIG-001", 6 * GIB, "BIG-001 6G"))
    repo.upsert_items(items, source_id=sid)


def test_downloads_oversize_returns_confirmation_without_submitting(monkeypatch) -> None:
    sid = _source()
    _seed(sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({BIG: 20}))
    r = _call("POST", "/api/downloads", json={"infohash": BIG, "source_id": sid})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "confirmation_required" and body["reason"] == "oversize"
    assert body["ok"] is True and body["confirmation_token"] and body["expires_at"] > time.time()
    sel = body["selected"]
    assert sel["infohash"] == BIG and sel["source_id"] == sid
    assert sel["size_bytes"] == 12 * GIB
    assert sel["source_name"] == "os"
    assert sel["evidence_rev"]
    assert fake.add_calls == 0  # token only: nothing reached qB


def test_downloads_confirmation_token_redeems_once_to_send(monkeypatch) -> None:
    sid = _source()
    _seed(sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({BIG: 20}))
    first = _call("POST", "/api/downloads", json={"infohash": BIG, "source_id": sid}).json()
    confirm = _call("POST", "/api/downloads", json={
        "infohash": BIG, "source_id": sid, "confirmation_token": first["confirmation_token"],
    })
    assert confirm.status_code == 200, confirm.text
    assert confirm.json()["ok"] is True and fake.add_calls == 1
    assert fake.added and BIG in fake.added[0]


def test_downloads_rejects_expired_or_foreign_tokens(monkeypatch) -> None:
    sid = _source()
    _seed(sid)
    big2 = "9" * 40
    repo.upsert_items([_item(big2, "BIG-009", 13 * GIB, "BIG-009 13G")], source_id=sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({BIG: 20, SMALL: 20}))
    first = _call("POST", "/api/downloads", json={"infohash": BIG, "source_id": sid}).json()
    token = first["confirmation_token"]

    # Expired.
    expired, _exp = smart.mint_confirmation_token(
        user="anonymous", infohash=BIG, source_id=sid, size_bytes=12 * GIB,
        evidence_rev=first["selected"]["evidence_rev"], scope_token="", target_fp="",
        now=int(time.time()) - smart.CONFIRM_TTL - 10,
    )
    r = _call("POST", "/api/downloads", json={"infohash": BIG, "source_id": sid, "confirmation_token": expired})
    assert r.status_code == 409 and r.json()["code"] == "confirmation_invalid", r.text

    # Token bound to a different hash cannot be replayed on this one.
    r = _call("POST", "/api/downloads", json={"infohash": big2, "source_id": sid, "confirmation_token": token})
    assert r.status_code == 409 and r.json()["code"] == "confirmation_invalid", r.text
    assert fake.add_calls == 0

    # A plain "allow" flag in the body is not part of the contract.
    r = _call("POST", "/api/downloads", json={"infohash": BIG, "source_id": sid, "allow_oversize": True})
    assert r.status_code == 422, r.text
    assert fake.add_calls == 0


def test_downloads_confirmation_fails_when_qb_target_changes(monkeypatch) -> None:
    sid = _source()
    _seed(sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({BIG: 20}))
    first = _call("POST", "/api/downloads", json={"infohash": BIG, "source_id": sid}).json()
    settings_store.set_many({"qbit.savepath": "/different-target"})
    r = _call("POST", "/api/downloads", json={
        "infohash": BIG, "source_id": sid, "confirmation_token": first["confirmation_token"],
    })
    assert r.status_code == 409 and r.json()["code"] == "target_changed", r.text
    assert fake.add_calls == 0


def test_downloads_confirmation_fails_when_evidence_rev_changes(monkeypatch) -> None:
    sid = _source()
    _seed(sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({BIG: 20}))
    first = _call("POST", "/api/downloads", json={"infohash": BIG, "source_id": sid}).json()
    # A token minted against stale evidence is rejected even though the current
    # row is still a clean oversize candidate with the same size.
    _t, _cfp, tfp, _af = smart._target_identity(fake)
    stale, _exp = smart.mint_confirmation_token(
        user="anonymous", infohash=BIG, source_id=sid, size_bytes=12 * GIB,
        evidence_rev="stale-evidence-rev", scope_token="", target_fp=tfp,
    )
    r = _call("POST", "/api/downloads", json={
        "infohash": BIG, "source_id": sid, "confirmation_token": stale,
    })
    assert r.status_code == 409 and r.json()["code"] == "evidence_changed", r.text
    assert fake.add_calls == 0
    # A changed size that now conflicts is a hard fail, not a confirmation prompt.
    repo.upsert_items([_item(BIG, "BIG-001", 15 * GIB, "BIG-001 15G")], source_id=sid)
    r2 = _call("POST", "/api/downloads", json={
        "infohash": BIG, "source_id": sid, "confirmation_token": first["confirmation_token"],
    })
    assert r2.status_code in (400, 409), r2.text
    assert fake.add_calls == 0


def test_work_smart_with_only_oversize_returns_oversize_available(monkeypatch) -> None:
    sid = _source()
    _seed(sid, only_big=True)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({BIG: 20}))
    token = _mint("work", "BIG001", preferred="all")
    r = _call("POST", "/api/downloads/smart", json={
        "request_id": "req-os-work-1", "mode": "work", "code_key": "BIG001", "scope_token": token,
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "oversize_available" and body["reason"] == "oversize"
    assert [c["infohash"] for c in body["candidates"]] == [BIG]
    assert body["submit_disposition"] == "not_attempted"
    assert fake.add_calls == 0


def test_exact_smart_needs_confirmation_token_then_sends_once(monkeypatch) -> None:
    sid = _source()
    _seed(sid)
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({BIG: 20, SMALL: 20}))
    token = _mint("exact", "BIG001", infohash=BIG, preferred="all")
    r = _call("POST", "/api/downloads/smart", json={
        "request_id": "req-os-exact-1", "mode": "exact", "code_key": "BIG001",
        "infohash": BIG, "scope_token": token,
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "confirmation_required" and body["reason"] == "oversize"
    assert body["selected"]["infohash"] == BIG and body["selected"]["size_bytes"] == 12 * GIB
    assert body["confirmation_token"] and body["submit_disposition"] == "not_attempted"
    assert fake.add_calls == 0

    # Wrong hash: the token is bound to BIG, so replaying it for SMALL fails.
    r_bad = _call("POST", "/api/downloads/smart", json={
        "request_id": "req-os-exact-bad", "mode": "exact", "code_key": "BIG001",
        "infohash": SMALL, "scope_token": token, "confirmation_token": body["confirmation_token"],
    })
    assert r_bad.status_code == 200, r_bad.text
    assert r_bad.json()["status"] != "sent"
    assert fake.add_calls == 0

    r_ok = _call("POST", "/api/downloads/smart", json={
        "request_id": "req-os-exact-2", "mode": "exact", "code_key": "BIG001",
        "infohash": BIG, "scope_token": token, "confirmation_token": body["confirmation_token"],
    })
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["status"] == "sent", r_ok.text
    assert fake.add_calls == 1


def test_under_one_gib_and_unknown_size_stay_fail_closed() -> None:
    sid = _source()
    tiny, unknown = "e" * 40, "f" * 40
    repo.upsert_items([
        _item(tiny, "BIG-002", GIB // 2, "BIG-002 tiny"),
        _item(unknown, "BIG-003", 0, "BIG-003 unknown"),
    ], source_id=sid)
    for h, code in ((tiny, "BIG002"), (unknown, "BIG003")):
        r = _call("POST", "/api/downloads", json={"infohash": h, "source_id": sid})
        assert r.status_code in (400, 409), r.text
        assert r.json().get("status") != "confirmation_required"
