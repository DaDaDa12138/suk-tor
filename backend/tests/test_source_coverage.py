"""Source coverage: units stay separate and the preferred/all/excluded views
are real server-side filters on the same snapshot."""
from __future__ import annotations

import asyncio
import uuid

import httpx

from app import repo, repo_list, sources
from app.main import app

GIB = 1024 ** 3


def _source() -> int:
    suffix = uuid.uuid4().hex
    src = sources.save_source({
        "name": f"Coverage fixture {suffix}",
        "kind": "nyaa",
        "url": f"https://example.invalid/{suffix}/rss",
    })
    return int(src["id"])


def _hash() -> str:
    return uuid.uuid4().hex + "00000000"


def _item(infohash: str, code: str, size: int, *, seeders: int = 0, known: bool = True,
          conflict: int = 0) -> dict:
    return {
        "infohash": infohash,
        "title": f"{code} Synthetic",
        "code": code,
        "code_key": code,
        "size_bytes": size,
        "seeders": seeders,
        "leechers": 0,
        "completed": 0,
        "seeders_known": known,
        "size_conflict": conflict,
        "magnet": f"magnet:?xt=urn:btih:{infohash}",
        "view_url": f"https://example.invalid/view/{infohash}",
    }


def test_source_coverage_units_and_preferred_views() -> None:
    sid = _source()
    h1, h2, h3, h4 = _hash(), _hash(), _hash(), _hash()
    tag = uuid.uuid4().hex[:6]
    repo.upsert_items([
        _item(h1, f"AB{tag}-001", 8 * GIB, known=False),
        _item(h2, f"AB{tag}-001", 12 * GIB, seeders=3),
        _item(h3, f"CD{tag}-002", 4 * GIB, seeders=1, conflict=1),
        _item(h4, f"EF{tag}-003", 2 * GIB, seeders=5),
    ], source_id=sid)

    cov = repo_list.source_coverage(sid)
    assert cov["relations"] == 4
    assert cov["distinct_hashes"] == 4
    assert cov["groups"] == 3
    assert cov["size"] == {"conflict": 1, "unknown": 0, "out_of_range": 1, "in_range": 2}
    assert cov["availability"] == {"unknown": 1, "known": 3}
    # Views count work groups (folded cards), not source relations.
    assert cov["views"]["default"] == 3
    assert cov["views"]["total"] == 3
    assert cov["views"]["preferred"] == 2
    assert cov["views"]["excluded"] == 2

    cov_all = repo_list.source_coverage(sid, preferred="all")
    assert cov_all["views"]["total"] == 3
    cov_pref = repo_list.source_coverage(sid, preferred="preferred")
    assert cov_pref["views"]["preferred"] == 2
    cov_excl = repo_list.source_coverage(sid, preferred="excluded")
    assert cov_excl["views"]["excluded"] == 2


def test_coverage_api_selects_requested_view() -> None:
    sid = _source()
    h1, h2 = _hash(), _hash()
    code = f"GH{uuid.uuid4().hex[:6]}-001"
    repo.upsert_items([
        _item(h1, code, 8 * GIB, known=False),
        _item(h2, code, 12 * GIB, seeders=3),
    ], source_id=sid)

    async def get(path: str) -> dict:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://suk.test") as client:
            r = await client.get(path)
            assert r.status_code == 200, r.text
            return r.json()

    data = asyncio.run(get(f"/api/sources/{sid}/coverage?preferred=preferred"))
    assert data["relations"] == 2
    assert data["groups"] == 1
    assert data["views"]["selected"] == data["views"]["preferred"] == 1
    assert data["filters"]["preferred"] == "preferred"

    data = asyncio.run(get(f"/api/sources/{sid}/coverage?preferred=excluded"))
    assert data["views"]["selected"] == data["views"]["excluded"] == 1
    assert data["filters"]["preferred"] == "excluded"

    data = asyncio.run(get(f"/api/sources/{sid}/coverage?preferred=all"))
    assert data["views"]["selected"] == data["views"]["total"] == 1


def test_code_versions_accept_hyphenated_code_key() -> None:
    """The versions modal sends the stored code_key (e.g. ABF-409) verbatim."""
    sid = _source()
    infohash = _hash()
    repo.upsert_items([_item(infohash, "ABF-409", 6 * GIB, seeders=3)], source_id=sid)

    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            return await client.get("/api/codes/ABF-409")

    resp = asyncio.run(run())
    assert resp.status_code == 200
    assert resp.json()["code"] == "ABF-409"
    assert [row["infohash"] for row in resp.json()["items"]] == [infohash]
