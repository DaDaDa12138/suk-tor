"""Source-attributed gallery generation and detail read regressions (synthetic)."""
from __future__ import annotations

import asyncio
import io
import json
import time
from typing import Any, Iterator

import httpx
import pytest
from PIL import Image

from app import config, db, gallery, repo, settings_store
from app.main import app

GIB = 1024 ** 3
HASH = "22" * 20
NOW = 1_790_000_000


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (40, 60), (200, 30, 90)).save(buf, "PNG")
    return buf.getvalue()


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
            (name, f"https://synthetic.invalid/{kind}/{time.time_ns()}", 1, kind, "{}",
             int(time.time())),
        )
        return int(cur.lastrowid)


def _item(h: str, code: str, title: str, *, samples: list[str], desc_text: str,
          view_url: str, category_id: str = "2_2",
          category_name: str = "Real Life - Videos") -> dict[str, Any]:
    return {
        "infohash": h,
        "title": title,
        "code": code,
        "code_key": code.replace("-", ""),
        "view_url": view_url,
        "magnet": f"magnet:?xt=urn:btih:{h}",
        "category_id": category_id,
        "category_name": category_name,
        "tags": ["Tag"],
        "version_tags": [],
        "maker": "Maker",
        "size_bytes": 4 * GIB,
        "seeders": 5,
        "leechers": 1,
        "completed": 2,
        "published_at": NOW - 60,
        "torrent_posted_at": NOW - 60,
        "source_published_at": NOW - 60,
        "time_kind": "source_published",
        "time_precision": "second",
        "time_source": "synthetic",
        "trusted": True,
        "samples": samples,
        "desc_text": desc_text,
    }


@pytest.fixture
def env(tmp_path, monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "gallery.db")
    monkeypatch.setattr(config, "GALLERY_DIR", tmp_path / "gallery")
    config.ensure_dirs()
    db.init_db()
    settings_store.set_many({"auth.enabled": False, "gallery.enabled": True})
    gallery._queued.clear()
    while not gallery.queue.empty():
        gallery.queue.get_nowait()
    calls: list[str] = []

    async def fake_get(url: str, *args: Any, **kwargs: Any) -> tuple[bytes, str, str]:
        calls.append(str(url))
        return _png(), "image/png", str(url)

    monkeypatch.setattr(gallery.net, "get", fake_get)
    yield calls
    gallery.clear_files(HASH)


def _seed_sources(order: str = "ab") -> tuple[int, int, list[str], list[str]]:
    a = _source("nyaa", "Source A")
    b = _source("javdb", "Source B")
    samples_a = ["https://a.invalid/sample-1.jpg", "https://a.invalid/sample-2.jpg"]
    samples_b = ["https://b.invalid/sample-1.jpg", "https://b.invalid/sample-2.jpg"]
    items = {
        "a": _item(HASH, "AAA-111", "AAA-111 Source A", samples=samples_a,
                   desc_text="A desc https://a.invalid/desc.jpg",
                   view_url="https://a.invalid/view"),
        "b": _item(HASH, "BBB-222", "BBB-222 Source B", samples=samples_b,
                   desc_text="B desc https://b.invalid/desc.jpg",
                   view_url="https://b.invalid/view", category_id="censored",
                   category_name="有碼"),
    }
    for key in order:
        sid = a if key == "a" else b
        repo.upsert_items([items[key]], source_id=sid)
    with db.session() as conn:
        conn.execute(
            "UPDATE torrents SET detail_at=?, files_json='[]' WHERE infohash=?",
            (NOW, HASH),
        )
    return a, b, samples_a, samples_b


def _detail(h: str, source_id: int | None = None) -> dict[str, Any]:
    params = {"source_id": source_id} if source_id else {}
    res = _call("GET", f"/api/torrents/{h}", params=params)
    assert res.status_code == 200, res.text
    return res.json()


def _paths(images: list[dict[str, Any]]) -> list[str]:
    return [str(x.get("path") or "") for x in images]


@pytest.mark.parametrize("order", ["ab", "ba"])
def test_source_gallery_generation_is_isolated_both_write_orders(
    env, order: str,
) -> None:
    calls = env
    a, b, samples_a, samples_b = _seed_sources(order)
    # Before source gallery generation no source falls back to global/other images.
    assert _detail(HASH, a)["images"] == []
    assert _detail(HASH, b)["images"] == []

    assert asyncio.run(gallery.process(HASH, force=True, source_id=a)) == "ok"
    assert calls == samples_a
    da = _detail(HASH, a)
    db_ = _detail(HASH, b)
    assert da["samples"] == samples_a
    assert _paths(da["images"]) == [f"gallery/{HASH}/source-{a}/0.webp",
                                    f"gallery/{HASH}/source-{a}/1.webp"]
    assert da["gallery_status"] == "ok"
    assert db_["samples"] == samples_b
    assert db_["images"] == [] and db_["gallery_status"] != "ok"
    # Global gallery was not produced and source generation did not touch it.
    g = _detail(HASH)
    assert g["images"] == [] and g["gallery_status"] != "ok"

    calls.clear()
    assert asyncio.run(gallery.process(HASH, force=True, source_id=b)) == "ok"
    assert calls == samples_b
    da2 = _detail(HASH, a)
    db2 = _detail(HASH, b)
    assert _paths(da2["images"]) == [f"gallery/{HASH}/source-{a}/0.webp",
                                     f"gallery/{HASH}/source-{a}/1.webp"]
    assert _paths(db2["images"]) == [f"gallery/{HASH}/source-{b}/0.webp",
                                     f"gallery/{HASH}/source-{b}/1.webp"]
    assert db2["gallery_status"] == "ok"
    assert (config.GALLERY_DIR / HASH / f"source-{a}" / "0.webp").exists()
    assert (config.GALLERY_DIR / HASH / f"source-{b}" / "0.webp").exists()

    # Existing global gallery generation remains functional at the legacy path.
    calls.clear()
    assert asyncio.run(gallery.process(HASH, force=True)) == "ok"
    # Global row samples belong to the latest global writer for this order.
    assert calls == (samples_b if order == "ab" else samples_a)
    g2 = _detail(HASH)
    assert _paths(g2["images"]) == [f"gallery/{HASH}/0.webp", f"gallery/{HASH}/1.webp"]
    assert g2["gallery_status"] == "ok"
    assert (config.GALLERY_DIR / HASH / "0.webp").exists()
    # Source views remain their own galleries, not the global one.
    assert _paths(_detail(HASH, a)["images"]) == [f"gallery/{HASH}/source-{a}/0.webp",
                                                   f"gallery/{HASH}/source-{a}/1.webp"]
    assert _paths(_detail(HASH, b)["images"]) == [f"gallery/{HASH}/source-{b}/0.webp",
                                                   f"gallery/{HASH}/source-{b}/1.webp"]


def test_source_gallery_input_change_invalidates_and_rebuilds_without_crossing_sources(
    env,
) -> None:
    calls = env
    a, b, samples_a, _samples_b = _seed_sources("ab")
    assert asyncio.run(gallery.process(HASH, force=True, source_id=a)) == "ok"
    assert asyncio.run(gallery.process(HASH, force=True, source_id=b)) == "ok"
    assert _paths(_detail(HASH, a)["images"]) == [
        f"gallery/{HASH}/source-{a}/0.webp", f"gallery/{HASH}/source-{a}/1.webp",
    ]
    b_before = _detail(HASH, b)
    assert b_before["gallery_status"] == "ok"

    # Change source A's samples via the real write path; old A gallery value stays
    # stored, but the source view must not present it as current derived output.
    new_samples = ["https://a.invalid/new-1.jpg"]
    repo.upsert_items([
        _item(HASH, "AAA-111", "AAA-111 Source A", samples=new_samples,
              desc_text="A new desc https://a.invalid/new-desc.jpg",
              view_url="https://a.invalid/view"),
    ], source_id=a)
    with db.session() as conn:
        local_a = dict(conn.execute(
            """SELECT field, value FROM source_detail_fields
                WHERE source_id=? AND infohash=? AND field IN
                  ('gallery_json','gallery_status','gallery_input')""", (a, HASH)
        ).fetchall())
    assert local_a["gallery_status"] == "ok"
    assert local_a["gallery_json"]
    stale = _detail(HASH, a)
    assert stale["samples"] == new_samples
    assert stale["images"] == []
    assert stale["gallery_status"] != "ok"
    # B and global gallery are unchanged by A's input change.
    assert _detail(HASH, b)["images"] == b_before["images"]
    assert _detail(HASH, b)["gallery_status"] == "ok"
    assert _detail(HASH)["images"] == []

    # Re-running A (even without force) rebuilds only A from new source inputs.
    calls.clear()
    assert asyncio.run(gallery.process(HASH, source_id=a)) == "ok"
    assert calls == new_samples
    rebuilt = _detail(HASH, a)
    assert rebuilt["gallery_status"] == "ok"
    assert len(rebuilt["images"]) == 1
    assert rebuilt["images"][0]["path"] == f"gallery/{HASH}/source-{a}/0.webp"
    assert _detail(HASH, b)["images"] == b_before["images"]


def test_legacy_unattributed_global_gallery_never_leaks_to_source_views(env) -> None:
    a, b, samples_a, samples_b = _seed_sources("ab")
    # Simulate a historical global gallery with no source attribution records.
    legacy_images = [{"path": f"gallery/{HASH}/0.webp", "w": 40, "h": 60}]
    with db.session() as conn:
        conn.execute(
            """UPDATE torrents SET gallery_json=?, gallery_status='ok', gallery_at=?
                WHERE infohash=?""",
            (json.dumps(legacy_images), NOW, HASH),
        )
    da = _detail(HASH, a)
    db_ = _detail(HASH, b)
    assert da["samples"] == samples_a
    assert da["images"] == [] and da["gallery_status"] != "ok"
    assert db_["samples"] == samples_b
    assert db_["images"] == [] and db_["gallery_status"] != "ok"
    # Global read still exposes the preserved historical gallery.
    g = _detail(HASH)
    assert _paths(g["images"]) == [f"gallery/{HASH}/0.webp"]
    assert g["gallery_status"] == "ok"


def test_gallery_api_source_param_marks_only_source_pending(env, monkeypatch) -> None:
    a, b, samples_a, _samples_b = _seed_sources("ab")
    queued: list[tuple[str, int | None]] = []
    monkeypatch.setattr(gallery, "enqueue", lambda h, source_id=None: queued.append((h, source_id)) or True)
    res = _call("POST", f"/api/torrents/{HASH}/gallery", params={
        "source_id": a, "refresh": "true",
    })
    assert res.status_code == 200, res.text
    assert res.json()["ok"] is True
    assert queued == [(HASH, a)]
    da = _detail(HASH, a)
    db_ = _detail(HASH, b)
    assert da["gallery_status"] == "pending"
    assert db_["gallery_status"] != "pending"
    assert _detail(HASH)["gallery_status"] != "pending"
    # Unknown/unrelated source is rejected before any status/enqueue side effect.
    queued.clear()
    bad = _call("POST", f"/api/torrents/{HASH}/gallery", params={"source_id": 999999})
    assert bad.status_code == 404
    assert queued == []
    assert _detail(HASH, a)["gallery_status"] == "pending"


def test_parallel_source_gallery_generation_keeps_separate_status_and_files(env) -> None:
    a, b, samples_a, samples_b = _seed_sources("ab")

    async def run_both() -> list[str]:
        return list(await asyncio.gather(
            gallery.process(HASH, force=True, source_id=a),
            gallery.process(HASH, force=True, source_id=b),
        ))

    assert asyncio.run(run_both()) == ["ok", "ok"]
    da = _detail(HASH, a)
    db_ = _detail(HASH, b)
    assert da["samples"] == samples_a and db_["samples"] == samples_b
    assert _paths(da["images"]) == [f"gallery/{HASH}/source-{a}/0.webp",
                                    f"gallery/{HASH}/source-{a}/1.webp"]
    assert _paths(db_["images"]) == [f"gallery/{HASH}/source-{b}/0.webp",
                                     f"gallery/{HASH}/source-{b}/1.webp"]
    assert da["gallery_status"] == db_["gallery_status"] == "ok"
    assert _detail(HASH)["images"] == []


def test_source_gallery_queue_keys_are_independent_and_global_compatible(env) -> None:
    a, b, _samples_a, _samples_b = _seed_sources("ab")
    assert gallery.enqueue(HASH) is True
    assert gallery.enqueue(HASH, source_id=a) is True
    assert gallery.enqueue(HASH, source_id=b) is True
    assert gallery.enqueue(HASH) is False
    assert gallery.enqueue(HASH, source_id=a) is False
    items: list[Any] = []
    while not gallery.queue.empty():
        items.append(gallery.queue.get_nowait())
    assert items == [HASH, (HASH, a), (HASH, b)]
    gallery._queued.clear()
