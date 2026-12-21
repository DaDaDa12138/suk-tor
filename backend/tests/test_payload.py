"""「同一份文件」的去重：体积桶、payload_key、跨行复用封面/译文。

背景：一个番号经常有 4K / 1080p / 中字几个**真不同**的版本，但也常有两个站
把**同一个文件**各发一遍（体积差不到 1%）。前者该各占一行，后者应该被认成
一份——否则封面要抓两遍、版本弹窗里列出一堆看起来不同的选择。
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest

from app import config, covers, db, repo, translate_worker
from app.numbering import payload_bucket, payload_key

NOW = int(time.time())
GB = 1024**3


def _item(infohash: str, title: str, *, size: int, seeders: int = 10) -> dict[str, Any]:
    return {
        "infohash": infohash,
        "title": title,
        "view_url": f"https://sukebei.nyaa.si/view/{infohash}",
        "torrent_url": None,
        "magnet": f"magnet:?xt=urn:btih:{infohash}",
        "category_id": "2_2",
        "category_name": "Real Life - Videos",
        "size_bytes": size,
        "seeders": seeders,
        "leechers": 0,
        "completed": 0,
        "published_at": NOW,
        "trusted": False,
    }


@pytest.fixture()
def clean() -> None:
    """本模块的种子带番号（SSIS-858），留着会被别的用例当成「库里已有」而跳过抓详情。"""

    def wipe() -> None:
        with db.session() as conn:
            conn.execute("DELETE FROM torrents")
            conn.execute("DELETE FROM source_items")

    db.init_db()
    wipe()
    yield
    wipe()


def test_payload_bucket_groups_close_sizes() -> None:
    # 同一部 5GB 片，两个站打包差 40MB（0.8%）——同一个桶
    assert payload_bucket(5 * GB) == payload_bucket(5 * GB + 40 * 1024**2)
    # 4K(12GB) 和 1080p(5GB) 不能混
    assert payload_bucket(5 * GB) != payload_bucket(12 * GB)
    # 小体积按 64MB 下限分桶：700MB 与 760MB 相差 8%，必须分开
    assert payload_bucket(700 * 1024**2) != payload_bucket(760 * 1024**2)


def test_payload_key_falls_back_to_infohash() -> None:
    assert payload_key("SSIS858", "a" * 40, 5 * GB).startswith("SSIS858:")
    # 没有番号（欧美片）时只能用 infohash——同 hash 必然同一份
    assert payload_key(None, "b" * 40, 5 * GB) == f"h:{'b' * 40}:{payload_bucket(5 * GB)}"


def test_upsert_writes_payload_key(clean) -> None:
    repo.upsert_items([_item("1" * 40, "SSIS-858 4K", size=5 * GB)])
    row = repo.get("1" * 40)
    assert row is not None
    assert row["payload_key"] == payload_key(row["code_key"], "1" * 40, 5 * GB)


def test_versions_reports_same_payload_siblings(clean) -> None:
    # 番号相同、体积差 0.5% → 同一份文件；再来一条 12GB 才是真 4K 版本
    repo.upsert_items([
        _item("2" * 40, "SSIS-858 [HD] 1080p", size=5 * GB, seeders=30),
        _item("3" * 40, "SSIS-858 [FHD] 1080p", size=5 * GB + 25 * 1024**2, seeders=8),
        _item("4" * 40, "SSIS-858 4K 2160p", size=12 * GB, seeders=2),
    ])
    rows = {row["infohash"]: row for row in repo.versions("SSIS858")}
    assert rows["2" * 40]["payload_count"] == 2
    assert rows["3" * 40]["sibling_infohashes"] == ["2" * 40]
    # 4K 那条自成一份
    assert rows["4" * 40]["payload_count"] == 1
    assert rows["4" * 40]["sibling_infohashes"] == []


def test_cover_copies_from_sibling(clean, monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(config, "COVER_DIR", tmp_path)
    repo.upsert_items([
        _item("5" * 40, "SSIS-858 [HD] 1080p", size=5 * GB, seeders=30),
        _item("6" * 40, "SSIS-858 [FHD] 1080p", size=5 * GB, seeders=8),
    ])
    # 兄弟行已经有封面（直接写文件 + 状态，模拟之前抓过）
    (tmp_path / ("5" * 40 + ".webp")).write_bytes(b"RIFFxxxxWEBP")
    repo.set_cover("5" * 40, url="https://example.test/a.jpg", path="5" * 40 + ".webp",
                   status="ok", width=800, height=1200)

    async def boom(*_args, **_kwargs):
        raise AssertionError("同一份文件不该再发请求抓图")

    monkeypatch.setattr(covers, "_best_image", boom)
    monkeypatch.setattr(covers.detail, "fetch_detail", boom)

    assert asyncio.run(covers.process("6" * 40)) == "ok"
    row = repo.get("6" * 40)
    assert row["cover_status"] == "ok"
    assert (tmp_path / ("6" * 40 + ".webp")).read_bytes() == b"RIFFxxxxWEBP"


def test_translation_never_reused_across_sources(clean) -> None:
    from app import db
    with db.session() as conn:
        conn.execute("INSERT OR IGNORE INTO sources(id, name, url, kind, enabled) VALUES (101,'A','https://a.test/rss','rss',1)")
        conn.execute("INSERT OR IGNORE INTO sources(id, name, url, kind, enabled) VALUES (102,'B','https://b.test/rss','rss',1)")
        conn.execute("INSERT INTO source_items(source_id, infohash, first_at, title, url, size_bytes) VALUES (101, ?, 1, 'SSIS-858 原文', 'https://a.test/1', ?)", ("7" * 40, 5 * GB))
        conn.execute("INSERT INTO source_items(source_id, infohash, first_at, title, url, size_bytes) VALUES (102, ?, 1, 'SSIS-858 原文', 'https://b.test/1', ?)", ("7" * 40, 5 * GB))
    repo.set_source_translation(101, "7" * 40, "SSIS-858 译文", status="ok",
                                src_hash=repo._source_title_hash("SSIS-858 原文"), expected_src_hash=repo._source_title_hash("SSIS-858 原文"))
    rows = [{"infohash": "7" * 40, "source_id": 101, "title": "SSIS-858 原文", "title_zh": None, "title_zh_status": "pending"},
            {"infohash": "7" * 40, "source_id": 102, "title": "SSIS-858 原文", "title_zh": None, "title_zh_status": "pending"}]
    repo.apply_effective_titles(rows)
    assert rows[0]["title_zh"] == "SSIS-858 译文"
    assert rows[1]["title_zh"] is None and rows[1]["title_zh_status"] == "pending"


def test_translation_failure_keeps_original_and_is_not_global(clean, monkeypatch) -> None:
    from app import db
    with db.session() as conn:
        conn.execute("INSERT OR IGNORE INTO sources(id, name, url, kind, enabled) VALUES (103,'C','https://c.test/rss','rss',1)")
        conn.execute("INSERT INTO source_items(source_id, infohash, first_at, title, url, size_bytes) VALUES (103, ?, 1, 'SSIS-858 [4K] 2160p', 'https://c.test/1', ?)", ("a" * 40, 5 * GB))
    async def fake(titles):
        raise translate_worker.translator.TranslateError("boom")
    monkeypatch.setattr(translate_worker.translator, "translate_batch", fake)
    out = asyncio.run(translate_worker.translate_one("a" * 40, source_id=103))
    assert out["failed_count"] == 1
    row = repo.get("a" * 40)
    assert row is None or row.get("title_zh") is None
    with db.session() as conn:
        tr = dict(conn.execute("SELECT * FROM source_translations WHERE source_id=103 AND infohash=?", ("a" * 40,)).fetchone())
    assert tr["status"] == "failed" and tr["attempts"] == 1


def test_duplicate_summary_counts_same_file_rows(clean) -> None:
    repo.upsert_items([
        _item("b" * 40, "SSIS-858 [HD] 1080p", size=5 * GB, seeders=30),
        _item("c" * 40, "SSIS-858 [FHD] 1080p", size=5 * GB + 25 * 1024**2, seeders=8),
        _item("d" * 40, "SSIS-858 4K 2160p", size=12 * GB, seeders=2),
        # 另一个番号只有一个版本，不该进统计
        _item("e" * 40, "ABW-249 単体", size=3 * GB, seeders=1),
    ])
    summary = repo.duplicate_summary()
    assert summary == {"codes": 1, "rows": 3, "payloads": 2, "same_file_rows": 1}
    rows = repo.duplicate_codes(limit=5)
    assert [row["code_key"] for row in rows] == ["SSIS858"]
    assert rows[0]["rows"] == 3 and rows[0]["payloads"] == 2


def test_duplicates_endpoint(clean) -> None:
    import httpx

    from app.main import app

    repo.upsert_items([
        _item("f" * 40, "SSIS-858 [HD] 1080p", size=5 * GB),
        _item("1" * 40, "SSIS-858 [FHD] 1080p", size=5 * GB + 10 * 1024**2),
    ])

    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            return await client.get("/api/duplicates/codes?limit=10")

    resp = asyncio.run(run())
    assert resp.status_code == 200
    body = resp.json()
    assert body["summary"]["codes"] == 1
    assert body["items"][0]["payloads"] == 1


def test_upsert_keeps_translation_when_title_unchanged(clean) -> None:
    title = "SSIS-858 隔壁的漂亮女孩 1080p"
    item = _item("2" * 40, title, size=5 * GB, seeders=10)
    repo.upsert_items([item])
    repo.set_translation(item["infohash"], "SSIS-858 隔壁的漂亮女孩", status="ok",
                         src_hash=repo.title_hash(title))

    # 抓取每轮都会改 seeders；标题没变时不能把译文和 FTS 索引重写一遍
    repo.upsert_items([{**item, "seeders": 20}])
    row = repo.get(item["infohash"])
    assert row["seeders"] == 20
    assert row["title_zh"] == "SSIS-858 隔壁的漂亮女孩"
    assert row["title_zh_status"] == "ok"

    # 标题真的变了才重置翻译，等下一轮重新翻
    repo.upsert_items([{**item, "title": title + " 修复版", "seeders": 21}])
    row = repo.get(item["infohash"])
    assert row["title_zh"] is None
    assert row["title_zh_status"] == "pending"
