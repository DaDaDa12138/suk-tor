"""Detail source attribution regressions (synthetic, no network)."""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Iterator

import httpx
import pytest

from app import config, db, net, repo, settings_store
from app.main import app

GIB = 1024 ** 3
NOW = 1_790_000_000
_UNSET = object()


def _call(method: str, path: str, **kwargs: Any) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            return await client.request(method, path, **kwargs)
    return asyncio.run(run())


def _source(kind: str, name: str) -> int:
    suffix = f"{time.time_ns()}"
    url = "javdb://synthetic" if kind == "javdb" else f"https://synthetic.invalid/{kind}/{suffix}/rss"
    with db.session() as conn:
        cur = conn.execute(
            "INSERT INTO sources(name,url,enabled,kind,params,created_at) VALUES(?,?,?,?,?,?)",
            (name, url, 1, kind, json.dumps({}), int(time.time())),
        )
        return int(cur.lastrowid)


def _item(
    h: str, code: str, title: str, *, size: int = 4 * GIB, view_url: str,
    samples: Any = _UNSET, desc_text: Any = _UNSET, torrent_url: Any = _UNSET,
) -> dict[str, Any]:
    item: dict[str, Any] = {
        "infohash": h,
        "title": title,
        "code": code,
        "code_key": code.replace("-", ""),
        "view_url": view_url,
        "magnet": f"magnet:?xt=urn:btih:{h}",
        "category_id": "2_2",
        "category_name": "Real Life - Videos",
        "tags": ["SyntheticTag"],
        "version_tags": ["SyntheticTag"],
        "maker": "SyntheticMaker",
        "size_bytes": size,
        "seeders": 5,
        "leechers": 1,
        "completed": 1,
        "seeders_known": 1,
        "published_at": NOW - 60,
        "torrent_posted_at": NOW - 60,
        "source_published_at": NOW - 60,
        "time_kind": "source_published",
        "time_precision": "second",
        "time_source": "synthetic",
        "trusted": True,
    }
    if samples is not _UNSET:
        item["samples"] = samples
    if desc_text is not _UNSET:
        item["desc_text"] = desc_text
    if torrent_url is not _UNSET:
        item["torrent_url"] = torrent_url
    return item


def _snapshot(h: str) -> dict[str, Any]:
    with db.session() as conn:
        torrent = dict(conn.execute(
            """SELECT source_id, view_url, desc_text, submitter, torrent_url, files_json,
                      gallery_json, samples, gallery_status, gallery_at, detail_at
                 FROM torrents WHERE infohash=?""", (h,)
        ).fetchone())
        items = [dict(r) for r in conn.execute(
            """SELECT source_id, infohash, url FROM source_items
                WHERE infohash=? ORDER BY source_id""", (h,)
        ).fetchall()]
        fields = [dict(r) for r in conn.execute(
            """SELECT source_id, infohash, field, value FROM source_detail_fields
                WHERE infohash=? ORDER BY source_id, field""", (h,)
        ).fetchall()]
    return {"torrent": torrent, "source_items": items, "source_detail_fields": fields}


@pytest.fixture
def fresh_db(tmp_path, monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "detail.db")
    db.init_db()
    settings_store.set_many({"auth.enabled": False})
    calls: list[str] = []

    async def guard(url: str, *args: Any, **kwargs: Any) -> Any:
        calls.append(str(url))
        raise AssertionError(f"unexpected network call: {url}")

    monkeypatch.setattr(net, "get", guard)
    yield calls


def test_invalid_unknown_and_unrelated_source_rejected_before_refresh_side_effects(fresh_db) -> None:
    calls = fresh_db
    owner = _source("nyaa", "Owner")
    nonowner = _source("javdb", "Nonowner")
    unrelated = _source("nyaa", "Unrelated")
    h = "aa" * 20
    owner_url = f"https://owner.invalid/view/{h}"
    nonowner_url = f"https://nonowner.invalid/view/{h}"
    repo.upsert_items([
        _item(h, "OWN-901", "OWN-901 Owner title", view_url=owner_url),
    ], source_id=owner)
    repo.upsert_items([
        _item(h, "JAV-901", "JAV-901 Nonowner title", view_url=nonowner_url),
    ], source_id=nonowner)
    with db.session() as conn:
        conn.execute(
            "UPDATE torrents SET detail_at=?, desc_text='', files_json='[]' WHERE infohash=?",
            (NOW, h),
        )
    before = _snapshot(h)
    for sid in (999999, unrelated):
        for refresh in ("true", ""):
            suffix = "refresh=true&" if refresh else ""
            r = _call("GET", f"/api/torrents/{h}?{suffix}source_id={sid}")
            assert r.status_code == 404, r.text
    assert calls == []
    assert _snapshot(h) == before
    # A valid source still works after the rejected requests.
    ok = _call("GET", f"/api/torrents/{h}?source_id={nonowner}")
    assert ok.status_code == 200 and ok.json()["source_id"] == nonowner
    assert calls == []


def test_source_refresh_uses_confirmed_own_url_preserves_global_and_repeats_read(fresh_db, monkeypatch) -> None:
    calls = fresh_db
    owner = _source("nyaa", "Owner")
    nonowner = _source("javdb", "Nonowner")
    h = "bb" * 20
    owner_url = f"https://owner.invalid/view/{h}"
    nonowner_url = f"https://nonowner.invalid/view/{h}"
    repo.upsert_items([
        _item(h, "OWN-902", "OWN-902 Owner title", view_url=owner_url,
              desc_text="owner global desc",
              samples=["https://owner.invalid/sample.jpg"],
              torrent_url="https://owner.invalid/torrent"),
    ], source_id=owner)
    repo.upsert_items([
        _item(h, "JAV-902", "JAV-902 Nonowner title", view_url=nonowner_url),
    ], source_id=nonowner)
    with db.session() as conn:
        conn.execute(
            "UPDATE torrents SET detail_at=?, files_json='[]' WHERE infohash=?",
            (NOW, h),
        )
    global_before = _snapshot(h)["torrent"]

    page = (
        "<html><body>"
        "<div id='torrent-description'>nonowner fetched desc</div>"
        "<a href='/user/nonowner_user'>nonowner_user</a>"
        f"<a href='magnet:?xt=urn:btih:{h}'>m</a>"
        "<ul class='torrent-file-list'><li><span class='file-size'>(1 GiB)</span> n.bin</li></ul>"
        "</body></html>"
    )

    async def fake_get(url: str, *args: Any, **kwargs: Any) -> tuple[bytes, str, str]:
        calls.append(str(url))
        return page.encode("utf-8"), "text/html", str(url)

    monkeypatch.setattr(net, "get", fake_get)

    r = _call("GET", f"/api/torrents/{h}?refresh=true&source_id={nonowner}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert calls == [nonowner_url]
    assert body["source_id"] == nonowner
    assert body["title"] == "JAV-902 Nonowner title"
    assert body["desc_text"] == "nonowner fetched desc"
    assert body["submitter"] == "nonowner_user"
    assert body["files"] == [{"name": "n.bin", "size": "1 GiB"}]
    assert body["samples"] == []
    # Non-owner refresh must not overwrite the shared global row.
    assert _snapshot(h)["torrent"] == global_before
    # Global detail keeps its normal global read.
    global_body = _call("GET", f"/api/torrents/{h}").json()
    assert global_body["source_id"] == owner
    assert global_body["desc_text"] == "owner global desc"
    assert global_body["samples"] == ["https://owner.invalid/sample.jpg"]
    assert global_body["files"] == []
    # Owner view keeps owner's own evidence, not non-owner fetched fields.
    owner_body = _call("GET", f"/api/torrents/{h}?source_id={owner}").json()
    assert owner_body["desc_text"] == "owner global desc"
    assert owner_body["samples"] == ["https://owner.invalid/sample.jpg"]
    assert owner_body["files"] == []
    # Re-read the non-owner source view: persisted source-local fields, no new net.
    calls.clear()
    again = _call("GET", f"/api/torrents/{h}?source_id={nonowner}")
    assert again.status_code == 200
    again_body = again.json()
    assert again_body["desc_text"] == "nonowner fetched desc"
    assert again_body["submitter"] == "nonowner_user"
    assert calls == []
    with db.session() as conn:
        fields = {
            (r["source_id"], r["field"]): r["value"]
            for r in conn.execute(
                "SELECT source_id, field, value FROM source_detail_fields WHERE infohash=?",
                (h,),
            ).fetchall()
        }
    assert fields[(nonowner, "desc_text")] == "nonowner fetched desc"
    assert fields[(owner, "desc_text")] == "owner global desc"
    assert (nonowner, "detail_at") in fields


def test_missing_source_url_never_falls_back_to_owner_or_global_url(fresh_db) -> None:
    calls = fresh_db
    owner = _source("nyaa", "Owner")
    nonowner = _source("javdb", "Nonowner")
    h = "cc" * 20
    owner_url = f"https://owner.invalid/view/{h}"
    repo.upsert_items([
        _item(h, "OWN-903", "OWN-903 Owner title", view_url=owner_url),
    ], source_id=owner)
    repo.upsert_items([
        _item(h, "JAV-903", "JAV-903 Nonowner title", view_url=""),
    ], source_id=nonowner)
    with db.session() as conn:
        conn.execute(
            "UPDATE source_items SET url='' WHERE source_id=? AND infohash=?",
            (nonowner, h),
        )
        conn.execute(
            "UPDATE torrents SET detail_at=?, desc_text='', files_json='[]' WHERE infohash=?",
            (NOW, h),
        )
    before = _snapshot(h)
    r = _call("GET", f"/api/torrents/{h}?refresh=true&source_id={nonowner}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["source_id"] == nonowner
    assert body["title"] == "JAV-903 Nonowner title"
    assert calls == []
    assert _snapshot(h) == before


def test_samples_and_detail_fields_use_source_local_write_evidence_both_orders(fresh_db) -> None:
    calls = fresh_db
    owner = _source("nyaa", "Owner")
    nonowner = _source("javdb", "Nonowner")
    h_a = "dd" * 20
    h_b = "ee" * 20
    for h, code, title in (
        (h_a, "OWN-904", "OWN-904 Owner title A"),
        (h_b, "OWN-905", "OWN-905 Owner title B"),
    ):
        repo.upsert_items([
            _item(h, code, title, view_url=f"https://owner.invalid/view/{h}"),
        ], source_id=owner)

    # Order A: owner writes fields first, non-owner later.
    repo.upsert_items([
        _item(h_a, "OWN-904", "OWN-904 Owner title A",
              view_url=f"https://owner.invalid/view/{h_a}",
              samples=["https://owner.invalid/sample-a.jpg"],
              desc_text="owner A desc",
              torrent_url="https://owner.invalid/torrent/a"),
    ], source_id=owner)
    repo.upsert_items([
        _item(h_a, "JAV-904", "JAV-904 Nonowner title A",
              view_url=f"https://nonowner.invalid/view/{h_a}",
              samples=["https://nonowner.invalid/sample-a.jpg"],
              desc_text="nonowner A desc",
              torrent_url="https://nonowner.invalid/torrent/a"),
    ], source_id=nonowner)

    # Order B: non-owner writes fields first, owner later.
    repo.upsert_items([
        _item(h_b, "JAV-905", "JAV-905 Nonowner title B",
              view_url=f"https://nonowner.invalid/view/{h_b}",
              samples=["https://nonowner.invalid/sample-b.jpg"],
              desc_text="nonowner B desc",
              torrent_url="https://nonowner.invalid/torrent/b"),
    ], source_id=nonowner)
    repo.upsert_items([
        _item(h_b, "OWN-905", "OWN-905 Owner title B",
              view_url=f"https://owner.invalid/view/{h_b}",
              samples=["https://owner.invalid/sample-b.jpg"],
              desc_text="owner B desc",
              torrent_url="https://owner.invalid/torrent/b"),
    ], source_id=owner)

    with db.session() as conn:
        conn.execute(
            "UPDATE torrents SET detail_at=?, files_json='[]' WHERE infohash IN (?,?)",
            (NOW, h_a, h_b),
        )
    # Global rows are not cleared by either order; global read still works.
    for h in (h_a, h_b):
        with db.session() as conn:
            global_before = _snapshot(h)["torrent"]
        global_body = _call("GET", f"/api/torrents/{h}").json()
        assert global_body["samples"], global_body
        assert _snapshot(h)["torrent"] == global_before

    a_owner = _call("GET", f"/api/torrents/{h_a}?source_id={owner}").json()
    a_non = _call("GET", f"/api/torrents/{h_a}?source_id={nonowner}").json()
    assert a_owner["samples"] == ["https://owner.invalid/sample-a.jpg"]
    assert a_owner["desc_text"] == "owner A desc"
    assert a_owner["torrent_url"] == "https://owner.invalid/torrent/a"
    assert a_non["samples"] == ["https://nonowner.invalid/sample-a.jpg"]
    assert a_non["desc_text"] == "nonowner A desc"
    assert a_non["torrent_url"] == "https://nonowner.invalid/torrent/a"

    b_owner = _call("GET", f"/api/torrents/{h_b}?source_id={owner}").json()
    b_non = _call("GET", f"/api/torrents/{h_b}?source_id={nonowner}").json()
    assert b_owner["samples"] == ["https://owner.invalid/sample-b.jpg"]
    assert b_owner["desc_text"] == "owner B desc"
    assert b_owner["torrent_url"] == "https://owner.invalid/torrent/b"
    assert b_non["samples"] == ["https://nonowner.invalid/sample-b.jpg"]
    assert b_non["desc_text"] == "nonowner B desc"
    assert b_non["torrent_url"] == "https://nonowner.invalid/torrent/b"

    # Global read is the legacy merged row, not one source's view.
    g_a = _call("GET", f"/api/torrents/{h_a}").json()
    g_b = _call("GET", f"/api/torrents/{h_b}").json()
    assert g_a["samples"] == ["https://nonowner.invalid/sample-a.jpg"]
    assert g_b["samples"] == ["https://owner.invalid/sample-b.jpg"]
    assert calls == []


def test_legacy_global_fields_fallback_and_hash_shared_fields_preserved(fresh_db) -> None:
    calls = fresh_db
    owner = _source("nyaa", "Owner")
    nonowner = _source("javdb", "Nonowner")
    h = "ff" * 20
    repo.upsert_items([
        _item(h, "OWN-906", "OWN-906 Owner title",
              view_url=f"https://owner.invalid/view/{h}"),
    ], source_id=owner)
    repo.upsert_items([
        _item(h, "JAV-906", "JAV-906 Nonowner title",
              view_url=f"https://nonowner.invalid/view/{h}"),
    ], source_id=nonowner)
    # Legacy/manual global fields with no source_detail_fields provenance.
    with db.session() as conn:
        conn.execute(
            """UPDATE torrents SET desc_text=?, submitter=?, torrent_url=?, files_json=?,
                      gallery_json=?, samples=?, gallery_status='ok', gallery_at=?,
                      cover_status='ok', cover_hash='abcd1234', cover_w=640, cover_h=480,
                      detail_at=?
                WHERE infohash=?""",
            ("legacy desc", "legacy_user", "https://legacy.invalid/torrent",
             json.dumps([{"name": "legacy.bin", "size": "1 GiB"}]),
             json.dumps([{"url": "https://legacy.invalid/img"}]),
             json.dumps(["https://legacy.invalid/sample.jpg"]), 123, NOW, h),
        )
    owner_body = _call("GET", f"/api/torrents/{h}?source_id={owner}").json()
    assert owner_body["desc_text"] == "legacy desc"
    assert owner_body["submitter"] == "legacy_user"
    assert owner_body["torrent_url"] == "https://legacy.invalid/torrent"
    assert owner_body["samples"] == ["https://legacy.invalid/sample.jpg"]
    # Derived gallery images/status require recorded source generation evidence;
    # an unattributed historical global gallery is not shown in source view.
    assert owner_body["images"] == []
    assert owner_body["gallery_status"] != "ok"
    assert owner_body["files"] == [{"name": "legacy.bin", "size": "1 GiB"}]
    assert owner_body["cover_status"] == "ok" and owner_body["cover_w"] == 640

    non_body = _call("GET", f"/api/torrents/{h}?source_id={nonowner}").json()
    assert non_body["desc_text"] == ""
    assert non_body["submitter"] is None
    assert non_body["torrent_url"] is None
    assert non_body["samples"] == []
    assert non_body["images"] == []
    assert non_body["gallery_status"] != "ok"
    # Explicit hash-shared fields still pass through.
    assert non_body["files"] == [{"name": "legacy.bin", "size": "1 GiB"}]
    assert non_body["cover_status"] == "ok" and non_body["cover_w"] == 640

    global_body = _call("GET", f"/api/torrents/{h}").json()
    assert global_body["desc_text"] == "legacy desc"
    assert global_body["submitter"] == "legacy_user"
    assert global_body["samples"] == ["https://legacy.invalid/sample.jpg"]
    assert calls == []
