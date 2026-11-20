from __future__ import annotations

import io

import pytest
from PIL import Image

from app import config, db, gallery, repo


def _png(size: tuple[int, int] = (40, 60)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (200, 30, 90)).save(buf, "PNG")
    return buf.getvalue()


def _seed(infohash: str, desc: str) -> None:
    repo.upsert_items(
        [
            {
                "infohash": infohash,
                "title": "+++ TEST-001 sample",
                "view_url": f"https://sukebei.nyaa.si/view/{infohash}",
                "torrent_url": "",
                "size_bytes": 1024,
                "seeders": 1,
                "leechers": 0,
                "completed": 0,
                "published_at": 1_700_000_000,
                "category_id": "2_2",
                "category_name": "Real Life - Videos",
                "trusted": 1,
                "remake": 0,
                "desc_text": desc,
            }
        ]
    )
    # desc_text 只在详情抓取时写入，这里直接补上
    with db.session() as conn:
        conn.execute(
            "UPDATE torrents SET desc_text=? WHERE infohash=?", (desc, infohash)
        )


def test_image_urls_orders_and_keeps_thumbnails():
    desc = (
        "intro https://a.example/u/1.jpg\n"
        "https://a.example/u/1_1_s.jpg\n"
        "https://a.example/u/1_2_s.jpg\n"
        "https://a.example/logo.png\n"
        "https://sukebei.nyaa.si/view/1\n"
        "https://a.example/u/1.jpg\n"  # 重复
    )
    urls = gallery.image_urls(desc, 10)
    assert urls == [
        "https://a.example/u/1.jpg",
        "https://a.example/u/1_1_s.jpg",
        "https://a.example/u/1_2_s.jpg",
    ]


def test_image_urls_respects_limit():
    desc = " ".join(f"https://a.example/{i}.jpg" for i in range(20))
    assert len(gallery.image_urls(desc, 3)) == 3


@pytest.fixture()
def clean_gallery():
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM torrents")
        conn.execute("DELETE FROM settings WHERE key LIKE 'gallery.%'")
    db.init_db()  # 重新灌回 DEFAULTS，否则删掉的键读出来是 None
    yield
    for name in ("ab" * 20, "cd" * 20, "ef" * 20, "12" * 20):
        gallery.clear_files(name)
    with db.session() as conn:
        conn.execute("DELETE FROM settings WHERE key LIKE 'gallery.%'")
    db.init_db()
    config.ensure_dirs()


def test_process_follows_viewer_page(monkeypatch, clean_gallery):
    """描述里的链接是看图页 HTML，真图在 og:image —— 和封面同一套两跳。"""
    infohash = "ab" * 20
    _seed(infohash, "https://img.example/1.jpg https://img.example/2.jpg")
    png = _png()

    calls: list[str] = []

    async def fake_get(url, *, delay=0.0, max_bytes=None):
        calls.append(url)
        if url.endswith(".jpg") and "/viewer/" not in url:
            html = (
                '<html><head><meta property="og:image" content="https://img.example/viewer/'
                + url.rsplit("/", 1)[-1]
                + '.jpg"></head></html>'
            )
            return html.encode(), "text/html; charset=utf-8", url
        return png, "image/jpeg", url

    monkeypatch.setattr(gallery.net, "get", fake_get)

    import asyncio

    assert asyncio.run(gallery.process(infohash, force=True)) == "ok"
    row = repo.get(infohash)
    assert row["gallery_status"] == "ok"
    images = __import__("json").loads(row["gallery_json"])
    assert len(images) == 2
    assert images[0]["path"] == f"gallery/{infohash}/0.webp"
    assert (config.GALLERY_DIR / infohash / "0.webp").exists()
    # 每张图两跳：先看图页，再 og:image
    assert len(calls) == 4


def test_process_skips_broken_images(monkeypatch, clean_gallery):
    infohash = "cd" * 20
    _seed(infohash, "https://img.example/ok.jpg https://img.example/bad.jpg")

    async def fake_get(url, *, delay=0.0, max_bytes=None):
        if "bad" in url:
            raise RuntimeError("boom")
        return _png(), "image/png", url

    monkeypatch.setattr(gallery.net, "get", fake_get)

    import asyncio

    assert asyncio.run(gallery.process(infohash, force=True)) == "ok"
    images = __import__("json").loads(repo.get(infohash)["gallery_json"])
    assert len(images) == 1


def test_no_images_marks_empty(monkeypatch, clean_gallery):
    infohash = "ef" * 20
    _seed(infohash, "just text, no pictures here")
    import asyncio

    assert asyncio.run(gallery.process(infohash, force=True)) == "empty"
    assert repo.get(infohash)["gallery_status"] == "empty"


def test_disabled_skips_work(monkeypatch, clean_gallery):
    from app import settings_store

    infohash = "12" * 20
    _seed(infohash, "https://img.example/1.jpg")
    settings_store.set_many({"gallery.enabled": False})
    import asyncio

    assert asyncio.run(gallery.process(infohash, force=True)) == "disabled"


def test_process_prefers_javdb_samples_over_description(monkeypatch, clean_gallery):
    """JavDB 详情页自带剧照（jdbstatic 原图直链）：即使没有描述也要能抓。"""
    import asyncio
    import json

    infohash = "ef" * 20
    _seed(infohash, "")
    with db.session() as conn:
        conn.execute(
            "UPDATE torrents SET samples=? WHERE infohash=?",
            (json.dumps(["https://c0.jdbstatic.com/samples/aa/AAA_l_0.jpg"]), infohash),
        )

    calls: list[str] = []

    async def fake_get(url, *, delay=0.0, max_bytes=None):
        calls.append(url)
        return _png(), "image/jpeg", url

    monkeypatch.setattr(gallery.net, "get", fake_get)

    assert asyncio.run(gallery.process(infohash, force=True)) == "ok"
    assert calls and "c0.jdbstatic.com" in calls[0]
    images = json.loads(repo.get(infohash)["gallery_json"])
    assert len(images) == 1
