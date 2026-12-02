"""封面：图床页面取图、无图种子标记、失败重排。"""

from __future__ import annotations

import asyncio

from app import covers, db, repo

IMAGETWIST = """
<html><body>
<img src="https://i.t.net.ar/images/cerrar.png" width="16" height="16">
<img src="/imgs/colored_logo.svg">
<img src="https://s10b.imagetwist.com/i/80168/gwrjynonhyr9.jpg/240107020601c9b95.jpg" width="1200" height="1600">
<img src="https://s10b.imagetwist.com/th/80168/gwrjynonhyr9.jpg" width="250" height="250">
</body></html>
"""

WITH_OG = """
<html><head><meta property="og:image" content="/img/cover.jpg"></head><body></body></html>
"""


def _seed(
    infohash: str,
    desc: str | None,
    status: str = "pending",
    attempts: int = 0,
    code: str | None = None,
) -> None:
    repo.upsert_items([{
        "infohash": infohash, "title": "t", "view_url": "", "size_bytes": 1,
        "seeders": 0, "leechers": 0, "completed": 0, "published_at": 1,
        "category_id": "2_2", "category_name": "Real Life - Videos",
        "trusted": True, "remake": False,
    }])
    with db.session() as conn:
        conn.execute(
            "UPDATE torrents SET desc_text=?, cover_status=?, cover_attempts=?, code=? WHERE infohash=?",
            (desc, status, attempts, code, infohash),
        )


def test_page_image_skips_decorations():
    url = covers._og_image(IMAGETWIST, "https://imagetwist.com/gwrjynonhyr9/x.jpg")
    assert url == "https://s10b.imagetwist.com/i/80168/gwrjynonhyr9.jpg/240107020601c9b95.jpg"


def test_page_image_prefers_og_and_resolves_relative():
    assert covers._og_image(WITH_OG, "https://imagetwist.com/a/x.jpg") == "https://imagetwist.com/img/cover.jpg"


def test_process_marks_no_image_as_none():
    db.init_db()
    _seed("f" * 40, "#### No description.")
    assert asyncio.run(covers.process("f" * 40)) == "none"
    assert repo.get("f" * 40)["cover_status"] == "none"


def test_requeue_failed_puts_them_back(monkeypatch):
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM torrents")
    _seed("1" * 40, "x", status="missing", attempts=2)
    _seed("2" * 40, "x", status="none", attempts=0)
    _seed("3" * 40, "x", status="ok", attempts=0)
    queued: list[str] = []
    monkeypatch.setattr(covers, "enqueue_many", lambda hashes: queued.extend(hashes))
    count = covers.requeue_failed()
    assert count == 2
    assert sorted(queued) == ["1" * 40, "2" * 40]
    assert repo.get("1" * 40)["cover_status"] == "pending"
    assert repo.get("3" * 40)["cover_status"] == "ok"


def test_enqueue_prioritises_newer_items(monkeypatch):
    """冷启动时队列必须让最新种子先出图，否则首页全是占位。"""
    from app import covers

    covers._queued.clear()
    while not covers.queue.empty():
        covers.queue.get_nowait()

    monkeypatch.setattr(
        covers.repo, "published_map", lambda hs: {h: (1000 if h == "old" else 2000) for h in hs}
    )
    covers.enqueue_many(["old", "new"])

    assert covers.queue.get_nowait()[2] == "new"
    assert covers.queue.get_nowait()[2] == "old"


def _img(size: tuple[int, int], color=(200, 30, 90)) -> bytes:
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def test_process_picks_largest_of_several_images(monkeypatch):
    """描述里第一张是横幅、第二张才是正片时，必须选大的那张。"""
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM torrents")
    desc = "![a](https://img.example/banner.png) ![b](https://img.example/cover.jpg)"
    _seed("4" * 40, desc)

    small = _img((160, 90))
    big = _img((800, 1200))

    async def fake(url: str):
        return (small, url) if "banner" in url else (big, url)

    monkeypatch.setattr(covers, "_fetch_candidate", fake)
    assert asyncio.run(covers.process("4" * 40)) == "ok"
    row = repo.get("4" * 40)
    assert row["cover_url"].endswith("cover.jpg")
    assert (covers.config.COVER_DIR / row["cover_path"]).exists()


def test_process_rejects_icon_sized_images(monkeypatch):
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM torrents")
    # attempts=1：这是第二次失败，应该直接落到 missing
    _seed("5" * 40, "![a](https://img.example/tiny.png)", attempts=1)

    async def fake(url: str):
        return (_img((64, 64)), url)

    monkeypatch.setattr(covers, "_fetch_candidate", fake)
    assert asyncio.run(covers.process("5" * 40)) == "missing"
    assert repo.get("5" * 40)["cover_status"] == "missing"


def test_dmm_urls_follow_code_shape():
    assert covers.dmm_urls("SSIS-858") == [
        "https://pics.dmm.co.jp/digital/video/ssis00858/ssis00858pl.jpg"
    ]
    assert covers.dmm_urls("DVDMS-837")[0].endswith("/dvdms00837/dvdms00837pl.jpg")
    # FC2 / 日期式番号 DMM 没有对应目录，别去猜
    assert covers.dmm_urls("FC2-PPV-5004007") == []
    assert covers.dmm_urls("110726-001") == []
    assert covers.dmm_urls(None) == []


def test_cover_hint_knows_dmm_and_description():
    assert covers.has_cover_hint("SSIS-858", None) is True
    assert covers.has_cover_hint(None, "纯文字描述，没有图片") is False
    assert covers.has_cover_hint(None, "![x](https://img.example/a.jpg)") is True


def test_process_skips_dmm_placeholder_and_falls_back(monkeypatch):
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM torrents")
    _seed("6" * 40, "![x](https://img.example/real.jpg)", code="SSIS-858")

    calls: list[str] = []

    async def fake(url: str):
        calls.append(url)
        if "dmm.co.jp" in url:
            return (_img((640, 900))[:19_000], url)  # 截断成 ~19KB，模拟 DMM 占位图
        return (_img((800, 1200)), url)

    monkeypatch.setattr(covers, "_fetch_candidate", fake)
    assert asyncio.run(covers.process("6" * 40)) == "ok"
    assert calls[0].startswith("https://pics.dmm.co.jp/")
    assert repo.get("6" * 40)["cover_url"].endswith("real.jpg")


def test_rescan_requeues_stranded_pending_items():
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM torrents")
    _seed("7" * 40, None)
    covers._queued.clear()
    added = asyncio.run(covers.rescan_once())
    assert added >= 1
    assert "7" * 40 in covers._queued
    # 第二次扫描不应该重复入队
    assert asyncio.run(covers.rescan_once()) == 0


def test_host_of_decodes_percent_encoded_host():
    """图床地址有时是百分号编码的，熔断器要按真实域名记账，否则日志里认不出是谁。"""
    assert covers._host_of("https://s315.gifyu.com/x.jpg") == "s315.gifyu.com"
    assert covers._host_of("https://%73%33%31%35.gifyu.com/x.jpg") == "s315.gifyu.com"
    assert covers._host_of("") == ""


def test_score_prefers_portrait_over_larger_landscape():
    # 600×404 的 DVD 包装图面积 242k，300×400 正封只有 120k；旧逻辑选前者
    assert covers._score(300, 400) > covers._score(600, 404)
    assert covers._score(600, 900) > covers._score(600, 600)
    assert covers._score(160, 90)[0] < 0  # 横幅广告
    assert covers._score(120, 400)[0] < 0  # 窄条


def test_process_skips_banner_image_shared_by_many_codes(monkeypatch):
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM torrents")
    _seed("7" * 40, "![a](https://img.example/ad.png) ![b](https://img.example/real.jpg)")

    # 广告图更大、也是竖版，按面积会先被选中；只有 banner_hash 能拦下来
    ad, real = _img((500, 800)), _img((400, 600))
    ad_digest = covers._normalize(ad)[3]

    async def fake(url: str):
        return (ad, url) if "ad" in url else (real, url)

    monkeypatch.setattr(covers, "_fetch_candidate", fake)
    monkeypatch.setattr(covers.repo, "banner_hash", lambda digest, **kw: digest == ad_digest)
    assert asyncio.run(covers.process("7" * 40)) == "ok"
    assert repo.get("7" * 40)["cover_url"].endswith("real.jpg")


def test_accept_image_reports_banner_only(monkeypatch):
    """候选全是广告图时要能区分于「网络失败」，好让调用方标 none。"""
    import asyncio
    ad = _img((500, 800))
    ranked = [(3, 400000, ad, "https://x/ad.jpg")]
    monkeypatch.setattr(covers.repo, "banner_hash", lambda digest, **kw: True)
    best, banner_only = asyncio.run(covers._accept_image(ranked, "8" * 40))
    assert best is None and banner_only is True
