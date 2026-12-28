"""v2026-12-23r: JavBus on-demand fallback for an EXPLICIT send only.

The adapter is asked once, only when the user's selected source has no eligible
candidate, persists under that source only, and hands the rows back to the same
selector / >10 GiB confirmation / qB final gate.
"""

from __future__ import annotations

import asyncio
import json
import time
import urllib.parse
from typing import Any

import httpx
import pytest

from app import db, fallback, repo, selector, sites_javbus, smart
from app.api import downloads
from app.main import app

HASH = "e" * 40
HASH2 = "f" * 40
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
              "source_items", "torrents", "sources", "source_rounds",
              "source_work_versions", "source_works")
    with db.session() as conn:
        for t in tables:
            conn.execute(f"DELETE FROM {t}")
    yield
    with db.session() as conn:
        for t in tables:
            conn.execute(f"DELETE FROM {t}")
    smart.reset_probe_cache()


def _call(method: str, path: str, **kwargs: Any) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            return await client.request(method, path, **kwargs)

    return asyncio.run(run())


def _mint(mode: str, code_key: str, **params: Any) -> str:
    q = {"mode": mode, "code_key": code_key, **{k: v for k, v in params.items() if v is not None}}
    r = _call("GET", "/api/feed/scope?" + urllib.parse.urlencode(q))
    assert r.status_code == 200, r.text
    return r.json()["scope_token"]


def _live(mapping: dict[str, int]):
    async def fn(rows):
        return {h: {"seeders": s, "leechers": 0, "completed": 0} for h, s in mapping.items()}

    return fn


def _jb_source(name: str = "JavBus fallback", *, verified: bool = True) -> int:
    with db.session() as conn:
        return int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at,external_api,"
            "external_origin,external_auth_status) VALUES(?,?,?,?,?,?,?,?,?)",
            (name, "https://api.example.test", 1, "javbus",
             json.dumps({"origin": "https://api.example.test"}), int(time.time()), 1,
             "https://api.example.test", "verified" if verified else "unknown"),
        ).lastrowid)


def _other_source(name: str = "other") -> int:
    with db.session() as conn:
        return int(conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
            (name, f"https://example.test/{name}", 1, "nyaa", "{}", int(time.time())),
        ).lastrowid)


def _fake_api(monkeypatch, *, work_id: str = "FBL-001", magnets: list[dict[str, Any]] | None = None,
              detail_id: str | None = None) -> list[str]:
    """Fake the already-authorized JavBus JSON paths used by fetch_work."""
    seen: list[str] = []
    if magnets is None:
        magnets = [{"id": "m1", "link": "magnet:?xt=urn:btih:" + HASH, "size": "5GiB",
                    "numberSize": 5 * GIB, "shareDate": "2026-12-20 10:00:00",
                    "title": "5G", "isHD": True, "hasSubtitle": False}]
    did = detail_id or work_id

    async def fake_delete_me(*a, **k):  # pragma: no cover - not used
        raise AssertionError("no")

    async def fake_fetch(url: str, **kwargs: Any):
        seen.append(url)
        assert kwargs["allow_redirects"] is False
        if "/api/movies/search" in url:
            body = {"movies": [{"date": "2026-12-20", "id": work_id, "title": "fallback title",
                                "tags": ["高清"], "img": "https://img.example.test/c.jpg"}],
                    "pagination": {"currentPage": 1, "hasNextPage": False, "nextPage": 0, "pages": [1]}}
            return json.dumps(body).encode(), "application/json", url
        if f"/api/movies/{work_id}" in url:
            body = {"id": did, "title": "fallback title", "date": "2026-12-20", "videoLength": 120,
                    "gid": "g1", "uc": "u1", "genres": [{"id": "g", "name": "剧情"}],
                    "director": {"id": "d", "name": "导演"}, "stars": [{"id": "s", "name": "演员"}],
                    "imageSize": {"width": 800, "height": 500}}
            return json.dumps(body).encode(), "application/json", url
        if f"/api/magnets/{work_id}" in url:
            return json.dumps(magnets).encode(), "application/json", url
        raise AssertionError(url)

    monkeypatch.setattr(sites_javbus.external_api, "_token", lambda: "test-token")
    monkeypatch.setattr(sites_javbus.safefetch, "fetch", fake_fetch)
    return seen


def test_fetch_work_checks_identity_and_magnet_evidence(monkeypatch) -> None:
    src = {"url": "https://api.example.test", "kind": "javbus",
           "params": {"origin": "https://api.example.test"}, "external_api": 1,
           "external_auth_status": "verified"}
    _fake_api(monkeypatch)
    res = asyncio.run(sites_javbus.fetch_work(src, "FBL001"))
    assert res["ok"] is True and res["reason"] == ""
    assert [i["infohash"] for i in res["items"]] == [HASH]
    assert res["items"][0]["magnet_id"] == "m1"
    assert res["items"][0]["is_hd"] == 1 and res["items"][0]["has_subtitle"] == 0
    assert res["work"]["work_id"] == "FBL-001"

    # Detail id must match the searched work id.
    _fake_api(monkeypatch, detail_id="OTHER-999")
    bad = asyncio.run(sites_javbus.fetch_work(src, "FBL001"))
    assert bad["ok"] is False and bad["reason"] == "identity_mismatch"

    # No magnets -> no_magnet, work still returned for the metadata trail.
    _fake_api(monkeypatch, magnets=[])
    none = asyncio.run(sites_javbus.fetch_work(src, "FBL001"))
    assert none["ok"] is False and none["reason"] == "no_magnet"

    # Revoked authorization never touches the network.
    revoked = dict(src, external_auth_status="revoked")
    r = asyncio.run(sites_javbus.fetch_work(revoked, "FBL001"))
    assert r["ok"] is False and r["reason"] == "authorization_revoked"


def test_fallback_persists_under_the_selected_source_only(monkeypatch) -> None:
    jb = _jb_source()
    other = _other_source()
    repo.upsert_items([{
        "infohash": HASH2, "title": "other source row", "view_url": "https://example.test/v/x",
        "magnet": "magnet:?xt=urn:btih:" + HASH2, "size_bytes": 5 * GIB, "seeders": 9,
        "leechers": 0, "completed": 0, "code": "FBL-001", "code_key": "FBL001",
        "tags": "", "version_tags": "",
    }], source_id=other)
    before = repo.get(HASH2)
    assert before and before.get("size_bytes") == 5 * GIB

    _fake_api(monkeypatch)
    out = asyncio.run(fallback.javbus_fallback(jb, "FBL001"))
    assert out["fallback_attempted"] is True
    assert out["fallback_result"] == "ok" and out["fallback_count"] == 1
    assert out["fallback_latency_ms"] >= 0
    assert out["hashes"] == [HASH]

    rows = repo.source_items_for(jb, "FBL001") if hasattr(repo, "source_items_for") else None
    with db.session() as conn:
        item = conn.execute(
            "SELECT source_code_key, magnet_id, is_hd, has_subtitle FROM source_items "
            "WHERE source_id=? AND infohash=?", (jb, HASH)).fetchone()
        assert item and item["magnet_id"] == "m1" and item["is_hd"] == 1 and item["has_subtitle"] == 0
        linked = conn.execute(
            "SELECT COUNT(*) c FROM source_work_versions WHERE source_id=? AND infohash=?",
            (jb, HASH)).fetchone()["c"]
        assert linked == 1
        other_items = conn.execute(
            "SELECT COUNT(*) c FROM source_items WHERE source_id=? AND infohash=?",
            (other, HASH)).fetchone()["c"]
        assert other_items == 0  # never copied into another source
    after = repo.get(HASH2)
    assert after and after.get("size_bytes") == 5 * GIB  # other source untouched
    assert rows is None or rows == []

    # A non-JavBus source never triggers the adapter.
    off = asyncio.run(fallback.javbus_fallback(other, "FBL001"))
    assert off["fallback_attempted"] is False and off["fallback_result"] == "not_attempted"


def test_smart_send_uses_fallback_then_returns_to_the_final_gate(monkeypatch) -> None:
    jb = _jb_source()
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({HASH: 20}))
    _fake_api(monkeypatch)
    token = _mint("work", "FBL001", source_id=jb, preferred="all")
    r = _call("POST", "/api/downloads/smart", json={
        "request_id": "req-fb-1", "mode": "work", "code_key": "FBL001", "scope_token": token,
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["fallback_attempted"] is True
    assert body["fallback_result"] == "ok" and body["fallback_count"] == 1
    assert body["fallback_latency_ms"] >= 0
    assert fake.add_calls == 1 and HASH in fake.added[0]
    with db.session() as conn:
        row = conn.execute("SELECT source_id FROM source_items WHERE infohash=?", (HASH,)).fetchone()
        assert row["source_id"] == jb


def test_smart_send_without_javbus_source_does_not_fall_back(monkeypatch) -> None:
    other = _other_source()
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({HASH: 20}))
    token = _mint("work", "FBL001", source_id=other, preferred="all")
    r = _call("POST", "/api/downloads/smart", json={
        "request_id": "req-fb-2", "mode": "work", "code_key": "FBL001", "scope_token": token,
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "scope_changed"
    assert body["fallback_attempted"] is False
    assert fake.add_calls == 0


def test_smart_send_reports_fallback_failure_text(monkeypatch) -> None:
    jb = _jb_source()
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({}))
    _fake_api(monkeypatch, magnets=[])
    token = _mint("work", "FBL001", source_id=jb, preferred="all")
    r = _call("POST", "/api/downloads/smart", json={
        "request_id": "req-fb-3", "mode": "work", "code_key": "FBL001", "scope_token": token,
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["fallback_attempted"] is True
    assert body["fallback_result"] == "no_magnet"
    assert "没有可核验的磁链" in body["error"]
    assert fake.add_calls == 0


def test_fallback_persists_items_and_work_in_one_transaction(monkeypatch) -> None:
    """Both writes share one transaction: a work-metadata failure rolls items back."""
    jb = _jb_source()
    _fake_api(monkeypatch)

    def boom(*a: Any, **k: Any) -> Any:
        raise RuntimeError("work upsert failed")

    monkeypatch.setattr(repo, "upsert_javbus_works", boom)
    out = asyncio.run(fallback.javbus_fallback(jb, "FBL001"))
    assert out["fallback_result"] == "unavailable"
    assert out["fallback_reason"] == "persist_failed"
    assert "hashes" not in out
    with db.session() as conn:
        assert conn.execute(
            "SELECT COUNT(*) c FROM source_items WHERE source_id=? AND infohash=?", (jb, HASH)
        ).fetchone()["c"] == 0
        assert conn.execute(
            "SELECT COUNT(*) c FROM torrents WHERE infohash=?", (HASH,)
        ).fetchone()["c"] == 0


def test_fallback_rechecks_authorization_after_fetch(monkeypatch) -> None:
    """A source disabled while the HTTP fetch is in flight must not be written to."""
    jb = _jb_source()
    _fake_api(monkeypatch)
    real_fetch = sites_javbus.fetch_work

    async def revoke_after(src: dict[str, Any], code: str) -> dict[str, Any]:
        out = await real_fetch(src, code)
        with db.session() as conn:
            conn.execute("UPDATE sources SET enabled=0 WHERE id=?", (jb,))
        return out

    monkeypatch.setattr(sites_javbus, "fetch_work", revoke_after)
    out = asyncio.run(fallback.javbus_fallback(jb, "FBL001"))
    assert out["fallback_attempted"] is True
    assert out["fallback_result"] == "authorization_revoked"
    assert "hashes" not in out
    with db.session() as conn:
        assert conn.execute(
            "SELECT COUNT(*) c FROM source_items WHERE source_id=? AND infohash=?", (jb, HASH)
        ).fetchone()["c"] == 0


def test_on_demand_magnet_rate_limit_is_not_reported_as_no_magnet(monkeypatch) -> None:
    """Magnet-stage 429 must keep the true reason and still retain work metadata."""
    jb = _jb_source()
    fake = FakeQbit()
    monkeypatch.setattr(downloads, "shared_client", lambda: fake)
    monkeypatch.setattr(selector, "live_stats", _live({}))
    code_arg, work_id = "RATE901", "RATE-901"
    seen: list[str] = []

    async def fake_fetch(url: str, **kwargs: Any):
        seen.append(url)
        assert kwargs["allow_redirects"] is False
        if "/api/movies/search" in url:
            body = {"movies": [{"date": "2026-12-20", "id": work_id,
                                "title": "rate limited title", "tags": []}],
                    "pagination": {"currentPage": 1, "hasNextPage": False,
                                   "nextPage": 0, "pages": [1]}}
            return json.dumps(body).encode(), "application/json", url
        if f"/api/movies/{work_id}" in url:
            body = {"id": work_id, "title": "rate limited title", "date": "2026-12-20",
                    "videoLength": 120, "gid": "g1", "uc": "u1", "genres": []}
            return json.dumps(body).encode(), "application/json", url
        if f"/api/magnets/{work_id}" in url:
            from app import safefetch
            raise safefetch.SafeFetchError("rate_limited", "synthetic 429",
                                          status=429, retry_after=60)
        raise AssertionError(url)

    monkeypatch.setattr(sites_javbus.external_api, "_token", lambda: "test-token")
    monkeypatch.setattr(sites_javbus.safefetch, "fetch", fake_fetch)
    token = _mint("work", code_arg, source_id=jb, preferred="all")
    r = _call("POST", "/api/downloads/smart", json={
        "request_id": "req-fb-rate-1", "mode": "work", "code_key": code_arg,
        "scope_token": token,
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "no_eligible"
    assert body["fallback_attempted"] is True
    assert body["fallback_result"] == "rate_limited"
    assert body["fallback_reason"] == "rate_limited"
    assert body["fallback_metadata_only"] == 1
    assert "没有可核验的磁链" not in body["error"]
    assert "兜底暂时不可用" in body["error"]
    assert fake.add_calls == 0
    # Search -> detail -> magnets only; no retries or extra requests.
    assert len(seen) == 3
    assert "/api/movies/search" in seen[0]
    assert f"/api/movies/{work_id}" in seen[1]
    assert f"/api/magnets/{work_id}" in seen[2]
    with db.session() as conn:
        work = conn.execute(
            "SELECT work_id, metadata_status FROM source_works"
            " WHERE source_id=? AND work_id=?",
            (jb, work_id),
        ).fetchone()
        assert work is not None and work["work_id"] == work_id
        assert conn.execute(
            "SELECT COUNT(*) FROM source_items WHERE source_id=?", (jb,)
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM source_work_versions WHERE source_id=?", (jb,)
        ).fetchone()[0] == 0


def test_on_demand_magnet_stage_keeps_no_magnet_success_and_early_rate_limit(monkeypatch) -> None:
    """Cover true empty magnets, normal success and early-stage rate-limit priority."""
    jb = _jb_source()
    cases = {
        "NONE901": "NONE-901",
        "GOOD901": "GOOD-901",
        "EARLY901": "EARLY-901",
    }
    good_hash = "9" * 40
    seen: dict[str, list[str]] = {arg: [] for arg in cases}

    def arg_for(url: str) -> str:
        for arg, work_id in cases.items():
            if arg in url or work_id in url:
                return arg
        raise AssertionError(url)

    async def fake_fetch(url: str, **kwargs: Any):
        arg = arg_for(url)
        work_id = cases[arg]
        seen[arg].append(url)
        if "/api/movies/search" in url:
            if arg == "EARLY901":
                from app import safefetch
                raise safefetch.SafeFetchError("rate_limited", "synthetic 429",
                                              status=429, retry_after=60)
            body = {"movies": [{"date": "2026-12-20", "id": work_id,
                                "title": f"{work_id} title", "tags": []}],
                    "pagination": {"currentPage": 1, "hasNextPage": False,
                                   "nextPage": 0, "pages": [1]}}
            return json.dumps(body).encode(), "application/json", url
        if f"/api/movies/{work_id}" in url:
            body = {"id": work_id, "title": f"{work_id} title", "date": "2026-12-20",
                    "videoLength": 120, "gid": "g1", "uc": "u1", "genres": []}
            return json.dumps(body).encode(), "application/json", url
        if f"/api/magnets/{work_id}" in url:
            if arg == "NONE901":
                return b"[]", "application/json", url
            magnets = [{"id": "m1", "link": "magnet:?xt=urn:btih:" + good_hash,
                        "size": "5GiB", "numberSize": 5 * GIB,
                        "shareDate": "2026-12-20 10:00:00", "title": "5G"}]
            return json.dumps(magnets).encode(), "application/json", url
        raise AssertionError(url)

    monkeypatch.setattr(sites_javbus.external_api, "_token", lambda: "test-token")
    monkeypatch.setattr(sites_javbus.safefetch, "fetch", fake_fetch)

    none_out = asyncio.run(fallback.javbus_fallback(jb, "NONE901"))
    assert none_out["fallback_result"] == "no_magnet"
    assert none_out["fallback_metadata_only"] == 1
    with db.session() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM source_works WHERE source_id=? AND work_id=?",
            (jb, "NONE-901"),
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM source_items WHERE source_id=?", (jb,)
        ).fetchone()[0] == 0

    good_out = asyncio.run(fallback.javbus_fallback(jb, "GOOD901"))
    assert good_out["fallback_result"] == "ok"
    assert good_out["fallback_count"] == 1
    assert good_out["hashes"] == [good_hash]
    assert not good_out.get("fallback_metadata_only")
    with db.session() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM source_works WHERE source_id=? AND work_id=?",
            (jb, "GOOD-901"),
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM source_items WHERE source_id=? AND infohash=?",
            (jb, good_hash),
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM source_work_versions WHERE source_id=? AND infohash=?",
            (jb, good_hash),
        ).fetchone()[0] == 1

    early_out = asyncio.run(fallback.javbus_fallback(jb, "EARLY901"))
    assert early_out["fallback_result"] == "unavailable"
    assert early_out["fallback_reason"] == "rate_limited"
    assert not early_out.get("fallback_metadata_only")
    with db.session() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM source_works WHERE source_id=? AND work_id=?",
            (jb, "EARLY-901"),
        ).fetchone()[0] == 0

    # No case retries or widens the fixed search -> detail -> magnets path.
    assert len(seen["NONE901"]) == 3 and len(seen["GOOD901"]) == 3
    assert len(seen["EARLY901"]) == 1
    for arg in ("NONE901", "GOOD901"):
        assert "/api/movies/search" in seen[arg][0]
        assert f"/api/movies/{cases[arg]}" in seen[arg][1]
        assert f"/api/magnets/{cases[arg]}" in seen[arg][2]
