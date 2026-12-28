"""路由层测试：直接打 ASGI app，不启真实端口、不碰网络。

覆盖分页/排序/筛选、番号搜索与版本聚合、404 语义、设置白名单与越界钳制。
数据目录由 conftest.py 指到临时目录，真实库不受影响。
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


def _item(
    infohash: str,
    title: str,
    *,
    size: int,
    seeders: int,
    leechers: int = 0,
    age: int = 0,
) -> dict[str, Any]:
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
        "leechers": leechers,
        "completed": 3,
        "published_at": NOW - age,
        "trusted": True,
    }


SEED = [
    _item("a" * 40, "+++ FC2-PPV-5004007 地方出身 4K", size=12 * 1024**3, seeders=41),
    _item("b" * 40, "+++ FC2-PPV-5004007 轻量 720p", size=900 * 1024**2, seeders=88, age=600),
    _item("c" * 40, "[FHD] SIRO-5715 大学生", size=3 * 1024**3, seeders=5, age=1200),
    _item("d" * 40, "+++ 110726-001-CARIB カリビアンコム", size=2 * 1024**3, seeders=0, age=1800),
    _item("e" * 40, "+++ 110726_001-1PON 一本道", size=1 * 1024**3, seeders=12, age=2400),
]


@pytest.fixture(scope="module", autouse=True)
def seeded() -> None:
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM torrents")
    repo.upsert_items(SEED)


def call(method: str, path: str, **kwargs: Any) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as client:
            return await client.request(method, path, **kwargs)

    return asyncio.run(run())


def test_feed_lists_and_sorts_by_date() -> None:
    body = call("GET", "/api/feed?all_versions=1").json()
    assert body["total"] == len(SEED)
    assert [i["infohash"] for i in body["items"]][0] == "a" * 40
    assert body["items"][0]["code"] == "FC2-PPV-5004007"
    assert body["items"][0]["variants"] == 2


def test_feed_collapses_same_code_by_default() -> None:
    """同一个番号默认只占一张卡（做种最多的那条），否则翻页时同一部片会反复出现。"""
    body = call("GET", "/api/feed?limit=50").json()
    hashes = {i["infohash"] for i in body["items"]}
    assert "a" * 40 not in hashes and "b" * 40 in hashes
    assert body["total"] == len(SEED) - 1
    assert next(i for i in body["items"] if i["infohash"] == "b" * 40)["variants"] == 2

    # 折叠在过滤之后做：只看 ≥5GB 时留下 12GB 的那条，而不是整部片被筛掉
    big = call("GET", "/api/feed?min_size=%d&limit=50" % (5 * 1024**3)).json()
    assert [i["infohash"] for i in big["items"]] == ["a" * 40]

    # 勾「所有版本」就逐条显示
    every = call("GET", "/api/feed?all_versions=1&limit=50").json()
    assert "a" * 40 in {i["infohash"] for i in every["items"]}
    assert every["total"] == len(SEED)


def test_feed_pagination() -> None:
    first = call("GET", "/api/feed?all_versions=1&limit=2&page=1").json()
    second = call("GET", "/api/feed?all_versions=1&limit=2&page=2").json()
    assert len(first["items"]) == 2 and len(second["items"]) == 2
    assert first["pages"] == 3
    assert {i["infohash"] for i in first["items"]}.isdisjoint(
        {i["infohash"] for i in second["items"]}
    )


def test_feed_sort_by_size() -> None:
    items = call("GET", "/api/feed?sort=size&limit=10").json()["items"]
    sizes = [i["size_bytes"] for i in items]
    assert sizes == sorted(sizes, reverse=True)


def test_feed_min_size_and_min_seeders() -> None:
    big = call("GET", "/api/feed?min_size=%d" % (5 * 1024**3)).json()
    assert [i["infohash"] for i in big["items"]] == ["a" * 40]

    seeded = call("GET", "/api/feed?min_seeders=50").json()
    assert [i["infohash"] for i in seeded["items"]] == ["b" * 40]


def test_feed_search_by_title_and_by_code() -> None:
    by_title = call("GET", "/api/feed?q=SIRO").json()
    assert by_title["total"] == 1

    # 不带短横线的番号也要能命中（normalize_query → code_key）
    by_code = call("GET", "/api/feed?q=siro5715").json()
    assert [i["infohash"] for i in by_code["items"]] == ["c" * 40]

    # 只有标点/普通单词时不能把整表搜空或全命中
    plain = call("GET", "/api/feed?q=%21%21%21").json()
    assert plain["total"] <= len(SEED)


def test_feed_search_does_not_match_other_codes() -> None:
    body = call("GET", "/api/feed?q=110726").json()
    hashes = {i["infohash"] for i in body["items"]}
    assert hashes == {"d" * 40, "e" * 40}


def test_torrent_detail_404() -> None:
    assert call("GET", "/api/torrents/%s" % ("f" * 40)).status_code == 404


def test_codes_endpoint_groups_versions_by_size() -> None:
    body = call("GET", "/api/codes/FC25004007").json()
    assert body["code"] == "FC2-PPV-5004007"
    assert [i["size_bytes"] for i in body["items"]] == [12 * 1024**3, 900 * 1024**2]


def test_codes_endpoint_404() -> None:
    assert call("GET", "/api/codes/NOPE123").status_code == 404


def test_settings_hides_password_and_rejects_unknown_key() -> None:
    body = call("GET", "/api/settings").json()
    assert "qbit.password_enc" not in body["settings"]
    assert "qbit.password_set" in body["settings"]

    bad = call("PUT", "/api/settings", json={"qbit.password_enc": "x"})
    assert bad.status_code == 400


def test_settings_clamps_out_of_range_values() -> None:
    body = call(
        "PUT",
        "/api/settings",
        json={"feed.interval_sec": 5, "cover.delay_sec": 999, "ui.page_size": 1},
    ).json()
    settings = body["settings"]
    assert settings["feed.interval_sec"] == 60
    assert settings["cover.delay_sec"] == 30
    assert settings["ui.page_size"] == 12


def test_settings_validates_qbit_url() -> None:
    from app import settings_store

    old_url = settings_store.get("qbit.url")
    try:
        bad = call("PUT", "/api/settings", json={"qbit.url": "not-a-url"})
        assert bad.status_code == 400
        good = call("PUT", "/api/settings", json={"qbit.url": "https://qb.example.com/sub/"}).json()
        assert good["settings"]["qbit.url"] == "https://qb.example.com/sub"
    finally:
        settings_store.set_many({"qbit.url": old_url or ""})


def test_download_unknown_hash_is_404() -> None:
    response = call("POST", "/api/downloads", json={"infohash": "f" * 40})
    assert response.status_code == 404


def test_health_reports_workers_and_timezone() -> None:
    body = call("GET", "/api/health").json()
    assert body["timezone"] == "Asia/Shanghai"
    assert body["workers"] is True
    assert body["server_time_local"].endswith("+08:00")
    assert set(body["worker"]) == {"feed", "covers", "interval_sec"}
    assert body["db"]["total"] >= len(SEED)


def test_search_uses_fts_and_still_matches_codes() -> None:
    from app import db

    assert db.FTS_ENABLED is True  # SQLite 3.46 自带 FTS5 trigram
    body = call("GET", "/api/feed?q=siro5715").json()
    assert body["total"] == 1
    assert body["items"][0]["code"] == "SIRO-5715"

    # 2 个字符走不了 trigram，必须自动退回 LIKE
    short = call("GET", "/api/feed?q=si").json()
    assert short["total"] == 1

    # 番号前缀（不带分隔符）也要命中
    assert call("GET", "/api/feed?all_versions=1&q=FC2-PPV").json()["total"] == 2


def test_feed_filter_switches_trusted_and_remake() -> None:
    """/api/feed?filter=2 只看可信；filter=1 排除重制；0/空 不过滤。"""
    with db.session() as conn:
        conn.execute("UPDATE torrents SET trusted=0, remake=0")
        conn.execute("UPDATE torrents SET trusted=1 WHERE infohash=?", ("a" * 40,))
        conn.execute("UPDATE torrents SET remake=1 WHERE infohash=?", ("b" * 40,))
    try:
        trusted = call("GET", "/api/feed?all_versions=1&filter=2&limit=50").json()
        assert trusted["total"] == 1
        assert trusted["items"][0]["infohash"] == "a" * 40
        assert trusted["items"][0]["trusted"] is True

        no_remake = call("GET", "/api/feed?all_versions=1&filter=1&limit=50").json()
        assert no_remake["total"] == len(SEED) - 1
        assert all(not item["remake"] for item in no_remake["items"])

        everything = call("GET", "/api/feed?all_versions=1&filter=0&limit=50").json()
        assert everything["total"] == len(SEED)
    finally:
        with db.session() as conn:
            conn.execute("UPDATE torrents SET trusted=1, remake=0")


def test_downloaded_badge_survives_completion_and_removal() -> None:
    """下完、乃至从 qBittorrent 里删掉之后，卡片都要继续显示「已下载」。"""
    infohash = "c" * 40
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM download_log WHERE infohash=?", (infohash,))

    repo.log_download(
        infohash,
        qbit_hash=infohash,
        savepath="/downloads",
        category="suk",
        status="added",
    )
    repo.record_code_for(infohash, status="added")
    item = next(i for i in call("GET", "/api/feed?include_downloaded=1&limit=50").json()["items"] if i["infohash"] == infohash)
    assert item["downloaded"] is True
    assert item["download_status"] == "added"

    # 下载完成
    with db.session() as conn:
        conn.execute(
            "UPDATE download_log SET status='completed', finished_at=? WHERE infohash=?",
            (int(time.time()), infohash),
        )
    item = next(i for i in call("GET", "/api/feed?include_downloaded=1&limit=50").json()["items"] if i["infohash"] == infohash)
    assert item["downloaded"] is True
    assert item["download_status"] == "completed"
    assert item["download_finished_at"]

    # 用户把任务从 qBittorrent 删掉（本地记录标成 removed）
    repo.mark_removed(infohash)
    item = next(i for i in call("GET", "/api/feed?include_downloaded=1&limit=50").json()["items"] if i["infohash"] == infohash)
    assert item["downloaded"] is True, "removed 之后不能掉「已添加」标识"
    assert item["download_status"] == "removed"
    assert item["download_finished_at"], "完成时间要保留，前端才能显示「已下载过」"

    # 详情接口同理
    detail = call("GET", f"/api/torrents/{infohash}").json()
    assert detail["downloaded"] is True
    assert detail["download_status"] == "removed"

    with db.session() as conn:
        conn.execute("DELETE FROM download_log WHERE infohash=?", (infohash,))
        conn.execute("DELETE FROM downloaded_codes")


def test_sibling_version_marks_code_downloaded() -> None:
    """同一番号下过 4K，720p 那个版本也要能看出「这个番号下过」。"""
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM download_log")
    repo.log_download(
        "a" * 40, qbit_hash="a" * 40, savepath="/downloads", category="suk", status="added"
    )
    repo.record_code_for("a" * 40, status="added")
    items = {
        i["infohash"]: i
        for i in call("GET", "/api/feed?include_downloaded=1&all_versions=1&limit=50").json()["items"]
    }
    assert items["a" * 40]["downloaded"] is True
    assert items["a" * 40]["code_downloaded"] is True
    # 同番号的轻量版：自己没下过，但番号下过
    assert items["b" * 40]["downloaded"] is False
    assert items["b" * 40]["code_downloaded"] is True
    # 别的番号不受影响
    assert items["c" * 40]["code_downloaded"] is False
    with db.session() as conn:
        conn.execute("DELETE FROM download_log")
        conn.execute("DELETE FROM downloaded_codes")


def test_days_filter_keeps_only_recent_items():
    now = int(time.time())
    with db.session() as conn:
        # 最近 N 天按当前选择的时间维度算；这里显式按 first_seen 验证。
        conn.execute(
            "UPDATE torrents SET first_seen=?, published_at=? WHERE infohash=?",
            (now - 3600, now - 3600, "a" * 40),
        )
        conn.execute(
            "UPDATE torrents SET first_seen=?, published_at=? WHERE infohash=?",
            (now - 40 * 86400, now - 40 * 86400, "b" * 40),
        )
    try:
        fresh = call("GET", "/api/feed?days=1&sort=first_seen")
        hashes = {item["infohash"] for item in fresh.json()["items"]}
        assert "a" * 40 in hashes
        assert "b" * 40 not in hashes
        week = call("GET", "/api/feed?days=7&sort=first_seen")
        week_hashes = {item["infohash"] for item in week.json()["items"]}
        assert "a" * 40 in week_hashes and "b" * 40 not in week_hashes
        bad = call("GET", "/api/feed?days=999")
        assert bad.status_code == 422
    finally:
        with db.session() as conn:
            conn.execute("UPDATE torrents SET published_at=1790000000")


def test_tag_filter_and_javdb_facets():
    from app import db, repo

    with db.session() as conn:
        conn.execute("UPDATE torrents SET tags = ?, maker = ? WHERE infohash = ?", ("|高清|巨乳|", "DAHLIA", "a" * 40))
        conn.execute("UPDATE torrents SET tags = ?, maker = ? WHERE infohash = ?", ("|字幕|", "MOODYZ", "b" * 40))
        conn.execute(
            "INSERT OR REPLACE INTO sources (id, name, url, enabled, kind, params) VALUES (?, ?, ?, 1, 'javdb', '{}')",
            (950, "t-javdb", "javdb://t"),
        )
        conn.execute("UPDATE torrents SET source_id = ? WHERE infohash IN (?, ?)", (950, "a" * 40, "b" * 40))

    hits = call("GET", "/api/feed?tag=巨乳").json()
    assert hits["total"] == 1
    assert hits["items"][0]["infohash"] == "a" * 40
    assert "高清" in hits["items"][0]["tags"]

    assert call("GET", "/api/feed?tag=巨").json()["total"] == 0  # 整词匹配，不能被「巨乳」带出来

    facets = call("GET", "/api/javdb/facets").json()
    tags = {row["tag"]: row["count"] for row in facets["tags"]}
    assert tags["高清"] == 1 and tags["字幕"] == 1
    makers = {row["maker"]: row["count"] for row in facets["makers"]}
    assert makers["DAHLIA"] == 1

def test_downloaded_codes_hide_self_and_sibling_by_default() -> None:
    """台账里有的番号默认不显示；include_downloaded=1 才看得到，解除后又回来。"""
    with db.session() as conn:
        conn.execute("DELETE FROM download_log")
        conn.execute("DELETE FROM downloaded_codes")
    repo.log_download("a" * 40, qbit_hash="a" * 40, savepath="/downloads", category="suk", status="added")
    repo.record_code_for("a" * 40, status="added")
    try:
        body = call("GET", "/api/feed?limit=50").json()
        hashes = {item["infohash"] for item in body["items"]}
        # a 自己下过，b 是同番号的另一个版本：这个番号默认整个消失（列表按番号折叠成一张卡）
        assert "a" * 40 not in hashes
        assert "b" * 40 not in hashes
        assert body["total"] == len(SEED) - 2

        shown = call("GET", "/api/feed?include_downloaded=1&all_versions=1&limit=50").json()
        assert shown["total"] == len(SEED)
        assert {"a" * 40, "b" * 40} <= {i["infohash"] for i in shown["items"]}
        # 折叠后默认只留做种更多的 b
        collapsed = call("GET", "/api/feed?include_downloaded=1&limit=50").json()
        assert [i["infohash"] for i in collapsed["items"] if i["code_key"] == "FC25004007"] == ["b" * 40]

        # 解除拦截（行保留），默认视图又能看到
        key = repo.get("a" * 40)["code_key"]
        assert call("DELETE", f"/api/downloaded-codes/{key}").status_code == 200
        assert call("GET", "/api/feed?limit=50").json()["total"] == len(SEED) - 1
    finally:
        with db.session() as conn:
            conn.execute("DELETE FROM download_log")
            conn.execute("DELETE FROM downloaded_codes")

def test_javdb_source_shows_only_its_own_torrents():
    """JavDB 分类里不能冒出 nyaa 的种子：别的源先收录的番号，要等本源抓到详情页才出现。"""
    import time as _time

    from app import db, repo, sources

    src = sources.save_source({"name": "JD 测试源", "kind": "javdb", "params": {"scope": "censored"}})
    sid = src["id"]
    try:
        # c 是 nyaa 入库的，位次也记了——但它不属于这个源
        repo.touch_site_ranks([("SIRO-5715", 0)], at=int(_time.time()), source_id=sid)
        body = call("GET", f"/api/feed?source_id={sid}&sort=added&all_versions=1&limit=5").json()
        assert body["total"] == 0
        # 按源判重：nyaa 有这条不算本源已有
        assert repo.has_code_in_source("SIRO-5715", sid) is False

        # 本源自己抓到同番号的种子后才出现，分类按源口径显示
        repo.upsert_items(
            [_item("f" * 40, "[FHD] SIRO-5715 大学生 中字", size=3 * 1024**3, seeders=9)],
            source_id=sid,
        )
        body = call("GET", f"/api/feed?source_id={sid}&sort=added&all_versions=1&limit=5").json()
        assert [i["infohash"] for i in body["items"]] == ["f" * 40]
        assert body["items"][0]["category_name"] == "有碼"
        assert call("GET", f"/api/feed?source_id={sid}&category=censored").json()["total"] == 1
        assert call("GET", f"/api/feed?source_id={sid}&category=2_2").json()["total"] == 0
        assert repo.has_code_in_source("SIRO-5715", sid) is True
    finally:
        sources.delete_source(sid)
        with db.session() as conn:
            conn.execute("DELETE FROM site_codes")
            conn.execute("DELETE FROM torrents WHERE infohash=?", ("f" * 40,))
        # f 做种比 c 多，折叠时抢到了 SIRO5715 的代表位；删掉它必须重算，
        # 否则 c 的 is_primary 永远停在 0，后面的用例就看不到它了。
        repo.rebuild_primary()
        with db.session() as conn:
            conn.execute(
                "UPDATE torrents SET site_rank=NULL, site_rank_at=NULL WHERE infohash=?",
                ("c" * 40,),
            )


def test_added_sort_uses_first_seen_not_site_rank():
    """Mixed/global added uses global first_seen; JavDB rank/sample time cannot override it."""
    import time as _time

    from app import db

    now = int(_time.time())
    with db.session() as conn:
        # a has rank 0 and a fresh rank_at, but was first collected 2 days ago.
        conn.execute(
            "UPDATE torrents SET first_seen=?, site_rank=?, site_rank_at=? WHERE infohash=?",
            (now - 2 * 86400, 0, now, "a" * 40),
        )
        # b has rank 5 and an older rank_at, but is the newest global first_seen.
        conn.execute(
            "UPDATE torrents SET first_seen=?, site_rank=?, site_rank_at=? WHERE infohash=?",
            (now - 60, 5, now - 600, "b" * 40),
        )
        for h in ("c" * 40, "d" * 40, "e" * 40):
            conn.execute(
                "UPDATE torrents SET first_seen=? WHERE infohash=?",
                (now - 3 * 86400, h),
            )
    try:
        body = call("GET", "/api/feed?sort=added&all_versions=1&limit=5").json()
        assert [item["infohash"] for item in body["items"]][:3] == [
            "b" * 40, "a" * 40, "c" * 40
        ]
        # added + days also follows first_seen, not rank_at/sample time.
        body = call("GET", "/api/feed?sort=added&days=1&all_versions=1&limit=5").json()
        hashes = {item["infohash"] for item in body["items"]}
        assert hashes == {"b" * 40}
    finally:
        with db.session() as conn:
            conn.execute(
                "UPDATE torrents SET first_seen=?, site_rank=NULL, site_rank_at=NULL WHERE infohash=?",
                (now, "a" * 40),
            )
            conn.execute(
                "UPDATE torrents SET first_seen=?, site_rank=NULL, site_rank_at=NULL WHERE infohash=?",
                (now, "b" * 40),
            )
            for h in ("c" * 40, "d" * 40, "e" * 40):
                conn.execute(
                    "UPDATE torrents SET first_seen=? WHERE infohash=?", (now, h)
                )

def test_mark_viewed_and_hide_viewed() -> None:
    with db.session() as conn:
        conn.execute("DELETE FROM download_log")
        conn.execute("UPDATE torrents SET viewed_at = NULL")
    assert call("POST", "/api/torrents/" + "a" * 40 + "/viewed").status_code == 200
    body = call("GET", "/api/feed?hide_viewed=1&limit=50").json()
    hashes = {item["infohash"] for item in body["items"]}
    assert "a" * 40 not in hashes
    assert body["total"] == len(SEED) - 1
    first = call("GET", "/api/torrents/" + "a" * 40).json()
    assert first["viewed"] is True
    with db.session() as conn:
        conn.execute("UPDATE torrents SET viewed_at = NULL")

def test_added_sort_and_days_use_first_seen():
    """番号站会新收录很老的片：排序与「最近 N 天」都要看 first_seen，而不是发行日期。"""
    import time as _time

    from app import db

    now = int(_time.time())
    with db.session() as conn:
        # a：刚收录，但发行日期很久以前；b：发行日期是今天，但 40 天前就收录过
        conn.execute(
            "UPDATE torrents SET first_seen=?, published_at=? WHERE infohash=?",
            (now, now - 4000 * 86400, "a" * 40),
        )
        conn.execute(
            "UPDATE torrents SET first_seen=?, published_at=? WHERE infohash=?",
            (now - 40 * 86400, now, "b" * 40),
        )
    try:
        body = call("GET", "/api/feed?sort=added&all_versions=1&limit=5").json()
        assert [item["infohash"] for item in body["items"]][0] == "a" * 40
        body = call("GET", "/api/feed?days=1&sort=first_seen&all_versions=1&limit=5").json()
        hashes = {item["infohash"] for item in body["items"]}
        assert "a" * 40 in hashes and "b" * 40 not in hashes
    finally:
        with db.session() as conn:
            conn.execute(
                "UPDATE torrents SET first_seen=?, published_at=? WHERE infohash=?",
                (now, now - 3600, "a" * 40),
            )
            conn.execute(
                "UPDATE torrents SET first_seen=?, published_at=? WHERE infohash=?",
                (now, now - 7200, "b" * 40),
            )


def test_feed_min_year_filters_old_releases() -> None:
    """「只看 2020 年后的」：JavDB 的站点最新里混着 2015 年的补种老片，要能筛掉。"""
    old = int(time.mktime((2015, 5, 1, 0, 0, 0, 0, 0, -1)))
    with db.session() as conn:
        conn.execute("UPDATE torrents SET published_at=? WHERE infohash=?", (old, "c" * 40))
    try:
        body = call("GET", "/api/feed?min_year=2020&limit=50").json()
        assert "c" * 40 not in {i["infohash"] for i in body["items"]}
        # 不过滤时还在
        assert "c" * 40 in {i["infohash"] for i in call("GET", "/api/feed?limit=50").json()["items"]}
    finally:
        with db.session() as conn:
            conn.execute(
                "UPDATE torrents SET published_at=? WHERE infohash=?",
                (NOW - 1200, "c" * 40),
            )


def test_feed_min_rating_filters_unrated_rows() -> None:
    """按评分筛：没抓过评分的番号不该出现在「★4 以上」里。"""
    with db.session() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO code_ratings(code_key, score, votes, status, at) VALUES (?,?,?,?,?)",
            ("SIRO5715", 4.6, 120, "ok", NOW),
        )
    try:
        high = call("GET", "/api/feed?min_rating=4&limit=50").json()
        assert {i["infohash"] for i in high["items"]} == {"c" * 40}
        assert high["items"][0]["rating"] == 4.6
        # 门槛提高就筛光了
        assert call("GET", "/api/feed?min_rating=4.9&limit=50").json()["items"] == []
        # 其它条目还在（证明不是把整张表筛空）
        assert len(call("GET", "/api/feed?limit=50").json()["items"]) >= 4
    finally:
        with db.session() as conn:
            conn.execute("DELETE FROM code_ratings WHERE code_key = 'SIRO5715'")


def test_feed_unrated_only_skips_rows_with_score() -> None:
    """「未评分」这一档：只留还没抓到分的，抓到的要消失。"""
    with db.session() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO code_ratings(code_key, score, votes, status, at) VALUES (?,?,?,?,?)",
            ("SIRO5715", 4.6, 120, "ok", NOW),
        )
    try:
        body = call("GET", "/api/feed?unrated=1&all_versions=1&limit=50").json()
        hashes = {i["infohash"] for i in body["items"]}
        assert "c" * 40 not in hashes
        assert "a" * 40 in hashes  # 没评分的那条照常显示
    finally:
        with db.session() as conn:
            conn.execute("DELETE FROM code_ratings WHERE code_key = 'SIRO5715'")


def test_feed_cursor_pagination_survives_new_inserts() -> None:
    """滚动时抓取插了新种子，游标翻页不能把上一页的条目再发一遍。"""
    from urllib.parse import quote

    from app import repo

    first = call("GET", "/api/feed?limit=2&sort=date&all_versions=1").json()
    assert first["next_cursor"]
    seen = {i["infohash"] for i in first["items"]}
    repo.upsert_items([_item("9" * 40, "+++ NEW-999 刚抓到的", size=1024**3, seeders=1, age=-30)])
    second = call(
        "GET",
        f"/api/feed?limit=2&sort=date&all_versions=1&cursor={quote(first['next_cursor'])}",
    ).json()
    assert not seen & {i["infohash"] for i in second["items"]}
    # 清理
    with db.session() as conn:
        conn.execute("DELETE FROM torrents WHERE infohash=?", ("9" * 40,))


def test_feed_defers_hiding_fresh_downloads() -> None:
    """刚点的下载在本次浏览里继续显示，刷新页面（新的 hide_before）后才隐藏。"""
    from app import repo

    repo.record_code_for("c" * 40, status="added")
    fresh = call("GET", f"/api/feed?limit=50&hide_before={int(time.time()) - 60}").json()
    assert "c" * 40 in {i["infohash"] for i in fresh["items"]}
    reloaded = call("GET", "/api/feed?limit=50").json()
    assert "c" * 40 not in {i["infohash"] for i in reloaded["items"]}


def test_read_upto_marks_viewed_and_purges_covers(monkeypatch, tmp_path) -> None:
    """「已读至此」：一次把上面几百条标成已浏览，并删掉本地封面腾空间。"""
    from app import config, covers

    hashes = ["d" * 40, "e" * 40]
    repo.mark_viewed_many([])
    with db.session() as conn:
        conn.execute("DELETE FROM torrents WHERE infohash IN (?, ?)", tuple(hashes))
    repo.upsert_items(
        [
            _item(hashes[0], "D-001 alpha", size=1024**3, seeders=5, age=10),
            _item(hashes[1], "D-002 beta", size=1024**3, seeders=4, age=20),
        ]
    )
    monkeypatch.setattr(config, "COVER_DIR", tmp_path)
    for h in hashes:
        (tmp_path / f"{h}.webp").write_bytes(b"x" * 2048)
        repo.set_cover(h, url="https://example.com/a.jpg", path=f"{h}.webp", status="ok")

    body = call("POST", "/api/feed/read-upto", json={"hashes": hashes}).json()
    assert body["ok"] is True
    assert body["viewed"] == 2
    assert body["purged"] == 2
    assert body["freed_bytes"] == 4096
    assert not list(tmp_path.glob("*.webp"))
    # 封面文件没了要回退到「无封面」，否则前端会去取一个 404 的图
    row = call("GET", f"/api/torrents/{hashes[0]}").json()
    assert row["cover"] is None
    assert row["cover_status"] == "none"
    assert row["viewed"] is True
    # 打开「隐藏已浏览」后这一批不再出现
    assert hashes[0] not in {i["infohash"] for i in call("GET", "/api/feed?hide_viewed=1&limit=50").json()["items"]}
    # 再点一次不会刷新时间、也不会重复计数
    again = call("POST", "/api/feed/read-upto", json={"hashes": hashes}).json()
    assert again["viewed"] == 0


def test_site_view_uses_site_release_date_not_upload_time():
    """同一个种子先在 nyaa 入库时，published_at 是上传时刻；站点视图的「发行」要用站点的发售日。

    JavDB 只给日期（当地 0 点），nyaa 给的是精确上传时刻。两者差着几十天时，
    卡片上写哪个就是「跟源站对不对得上」的分水岭。
    """
    import time as _time

    from app import db, repo, sources

    upload = 1794892800  # nyaa 上传时刻（2026-11-17 04:00 左右）
    release = 1796947200  # 站点写的发售日（2026-12-11 当地 0 点）
    src = sources.save_source({"name": "JD 日期源", "kind": "javdb", "params": {"scope": "censored"}})
    sid = src["id"]
    h = "9" * 40  # 不能借用 SEED 里已有的 hash：UPDATE 路径不会改 published_at
    try:
        item = _item(h, "[FHD] SIRO-5715 大学生 中字", size=4 * 1024**3, seeders=3)
        item["published_at"] = upload
        repo.upsert_items([item])
        # 站点这一轮只记了位次和发售日（番号已有种子，详情页被跳过）
        repo.touch_site_ranks([("SIRO-5715", 0, release)], at=int(_time.time()), source_id=sid)
        with db.session() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO source_items(source_id, infohash, first_at, source_code_key, title) "
                "VALUES(?,?,?,?,?)",
                (sid, h, int(_time.time()), "SIRO-5715", "[FHD] SIRO-5715 大学生 中字"),
            )
        body = call("GET", f"/api/feed?source_id={sid}&all_versions=1&limit=5").json()
        row = next(i for i in body["items"] if i["infohash"] == h)
        # 上传时刻没被站点日期覆盖
        assert row["published_at"] == upload
        # 站点视图能拿到发售日
        assert row["site_release_at"] == release
        # 不带源筛选时不硬塞站点日期（nyaa 视图仍是上传时刻）
        plain = call("GET", "/api/feed?all_versions=1&limit=50").json()
        assert next(i for i in plain["items"] if i["infohash"] == h)["site_release_at"] is None
    finally:
        sources.delete_source(sid)
        with db.session() as conn:
            conn.execute("DELETE FROM site_codes WHERE source_id=?", (sid,))
            conn.execute("DELETE FROM source_items WHERE source_id=?", (sid,))
            conn.execute("DELETE FROM torrents WHERE infohash=?", (h,))


def test_site_view_reads_rank_from_site_codes_only():
    """位次只写 site_codes：nyaa 那行不能被 JavDB 的位次和「刚刚更新」污染。"""
    import time as _time

    from app import db, repo, sources

    src = sources.save_source({"name": "JD 位次源", "kind": "javdb", "params": {"scope": "censored"}})
    sid = src["id"]
    h = "8" * 40
    now = int(_time.time())
    old = now - 9000
    try:
        item = _item(h, "[FHD] SIRO-5716 大学生 中字", size=4 * 1024**3, seeders=3)
        repo.upsert_items([item])
        with db.session() as conn:
            conn.execute(
                "UPDATE torrents SET site_rank=7, site_rank_at=? WHERE infohash=?", (old, h)
            )
            conn.execute(
                "INSERT OR IGNORE INTO source_items(source_id, infohash, first_at, source_code_key, title) "
                "VALUES(?,?,?,?,?)",
                (sid, h, now, "SIRO-5716", "[FHD] SIRO-5716 大学生 中字"),
            )
        repo.touch_site_ranks([("SIRO-5716", 1)], at=now, source_id=sid)
        # 行上的位次没被改（否则 nyaa 视图的卡片会显示「更新 刚刚」）
        assert repo.get(h)["site_rank"] == 7
        assert repo.get(h)["site_rank_at"] == old
        body = call("GET", f"/api/feed?source_id={sid}&all_versions=1&limit=5").json()
        row = next(i for i in body["items"] if i["infohash"] == h)
        # 站点视图用 site_codes 的位次与快照时间
        assert row["site_rank"] == 1
        assert row["site_rank_at"] == now
        # nyaa 视图（不带源）仍是行自己的值，不会冒出一个「站点第 N 位」
        plain = call("GET", "/api/feed?all_versions=1&limit=50").json()
        assert next(i for i in plain["items"] if i["infohash"] == h)["site_rank"] == 7
    finally:
        sources.delete_source(sid)
        with db.session() as conn:
            conn.execute("DELETE FROM site_codes WHERE source_id=?", (sid,))
            conn.execute("DELETE FROM source_items WHERE source_id=?", (sid,))
            conn.execute("DELETE FROM torrents WHERE infohash=?", (h,))


def test_upsert_keeps_site_scope_apart_from_nyaa_category() -> None:
    """`source_scope` 只装番号站口径，nyaa 的 `2_2` 不会写进去（2026-11-24n）。"""
    now = int(time.time())
    repo.upsert_items([
        {"infohash": "a1" * 20, "title": "[FHD] SSIS-858 有碼", "size_bytes": 4 * 1024**3,
         "seeders": 10, "published_at": now, "view_url": "https://javdb.com/v/a",
         "category_id": "censored", "category_name": "有碼"},
    ])
    repo.upsert_items([
        {"infohash": "b2" * 20, "title": "Real Life - Videos 素人", "size_bytes": 2 * 1024**3,
         "seeders": 5, "published_at": now, "view_url": "https://sukebei.nyaa.si/view/1",
         "category_id": "2_2", "category_name": "Real Life - Videos"},
    ])
    with db.session() as conn:
        a = conn.execute("SELECT source_scope, category_id FROM torrents WHERE infohash=?", ("a1" * 20,)).fetchone()
        b = conn.execute("SELECT source_scope, category_id FROM torrents WHERE infohash=?", ("b2" * 20,)).fetchone()
    assert a["source_scope"] == "censored" and a["category_id"] == "censored"
    assert b["source_scope"] is None and b["category_id"] == "2_2"
    rows, _total = repo.list_torrents(scope="censored")
    assert [r["infohash"] for r in rows] == ["a1" * 20]
    rows, _total = repo.list_torrents(category="2_2")
    assert "b2" * 20 in [r["infohash"] for r in rows]
    with db.session() as conn:
        conn.execute("DELETE FROM torrents WHERE infohash IN (?,?)", ("a1" * 20, "b2" * 20))
    repo.rebuild_primary()


def test_site_view_presents_site_title_and_url_not_nyaa():
    """JavDB 视图里不能出现 nyaa 的标题与链接。

    同一个 infohash 可能先在 nyaa 入库，source_items 记的是「本源看到的那一份」。
    列表序列化必须用 source_items 的 title/url 覆盖 torrents 行的首见值。
    """
    import time as _time

    from app import db, repo, sources

    src = sources.save_source({"name": "JD 归属源", "kind": "javdb", "params": {"scope": "censored"}})
    sid = src["id"]
    h = "7" * 40
    now = int(_time.time())
    try:
        nyaa_item = _item(h, "[FHD] JUR-915 nyaa 标题", size=4 * 1024**3, seeders=5)
        nyaa_item["view_url"] = "https://sukebei.nyaa.si/view/4753514"
        repo.upsert_items([nyaa_item])
        jd_item = dict(nyaa_item)
        jd_item["title"] = "JUR-915 JavDB 标题"
        jd_item["view_url"] = "https://javdb.com/v/abc123"
        repo.upsert_items([jd_item], source_id=sid)

        body = call("GET", f"/api/feed?source_id={sid}&limit=5").json()
        row = next(i for i in body["items"] if i["infohash"] == h)
        assert row["title"] == "JUR-915 JavDB 标题"
        assert row["view_url"] == "https://javdb.com/v/abc123"
        assert row["source_kind"] == "javdb"

        # 不带源筛选时仍是首见来源的链接
        plain = call("GET", "/api/feed?limit=50").json()
        assert next(i for i in plain["items"] if i["infohash"] == h)["view_url"].startswith(
            "https://sukebei.nyaa.si/"
        )

        # 老映射没有 url 时，至少回落到 JavDB 搜索页，不把人带回 nyaa
        with db.session() as conn:
            conn.execute(
                "UPDATE source_items SET url=NULL, title=NULL WHERE source_id=? AND infohash=?",
                (sid, h),
            )
        fallback = call("GET", f"/api/feed?source_id={sid}&limit=5").json()
        assert next(i for i in fallback["items"] if i["infohash"] == h)["view_url"].startswith(
            "https://javdb.com/search"
        )
    finally:
        sources.delete_source(sid)
        with db.session() as conn:
            conn.execute("DELETE FROM site_codes WHERE source_id=?", (sid,))
            conn.execute("DELETE FROM source_items WHERE source_id=?", (sid,))
            conn.execute("DELETE FROM torrents WHERE infohash=?", (h,))


def test_site_view_folds_versions_and_keeps_ledger_fields():
    """站点视图折叠后仍要带台账字段，且不能把同一番号的两个版本都列出来。"""
    from app import sources

    src = sources.save_source({"name": "JD 折叠源", "kind": "javdb", "params": {"scope": "censored"}})
    sid = src["id"]
    h1, h2 = "8" * 40, "9" * 40
    try:
        repo.upsert_items(
            [
                _item(h1, "JUR-916 4K 版本", size=8 * 1024**3, seeders=10),
                _item(h2, "JUR-916 720p 版本", size=2 * 1024**3, seeders=99),
            ],
            source_id=sid,
        )
        body = call("GET", f"/api/feed?source_id={sid}&limit=5").json()
        rows = [i for i in body["items"] if i["infohash"] in (h1, h2)]
        assert body["total"] == 1
        assert len(rows) == 1
        assert rows[0]["infohash"] == h2
        assert rows[0]["variants"] == 2
        for key in ("download_progress", "code_status", "downloaded"):
            assert key in rows[0]
    finally:
        sources.delete_source(sid)
        with db.session() as conn:
            conn.execute("DELETE FROM site_codes WHERE source_id=?", (sid,))
            conn.execute("DELETE FROM source_items WHERE source_id=?", (sid,))
            conn.execute("DELETE FROM torrents WHERE infohash IN (?, ?)", (h1, h2))


def test_code_live_sorts_by_live_seeders(monkeypatch) -> None:
    from app.api import codes as codes_api

    monkeypatch.setattr(codes_api, "_key_of", lambda text: ("ABC-001", "ABC001"))
    monkeypatch.setattr(
        codes_api.selector,
        "version_rows",
        lambda key, limit=60, source_id=None: [
            {"infohash": "1" * 40, "title": "[1080p] small", "size_bytes": 2 * 1024**3,
             "published_at": NOW, "code": "ABC-001", "code_key": "ABC001", "source_kind": "javdb"},
            {"infohash": "2" * 40, "title": "[1080p] big", "size_bytes": 8 * 1024**3,
             "published_at": NOW, "code": "ABC-001", "code_key": "ABC001", "source_kind": "javdb"},
        ],
    )

    async def stats(rows):
        return {
            "1" * 40: {"seeders": 20, "leechers": 1, "completed": 3},
            "2" * 40: {"seeders": 5, "leechers": 2, "completed": 9},
        }

    monkeypatch.setattr(codes_api.selector, "live_stats", stats)
    body = call("GET", "/api/codes/ABC-001/live?refresh=1").json()
    # 新策略：先按体积降序（8GiB 在前），清晰度不参与。
    assert [item["infohash"] for item in body["items"]] == ["2" * 40, "1" * 40]
    assert body["items"][0]["seeders"] == 5
    assert body["items"][0]["size_bytes"] == 8 * 1024**3


def test_feed_marks_deferred_waiting() -> None:
    h = "a" * 40
    with db.session() as conn:
        conn.execute("DELETE FROM deferred_downloads WHERE infohash=?", (h,))
        conn.execute(
            """INSERT INTO deferred_downloads(
                   infohash, code_key, code, title, size_bytes, status, attempts,
                   first_at, last_at, next_at, error)
               VALUES(?,?,?,?,?,'waiting',0,?,?,?,?)""",
            (h, "FC2-PPV-5004007", "FC2-PPV-5004007", "deferred", 5 * 1024**3,
             NOW, NOW, NOW + 600, "dead"),
        )
    try:
        body = call("GET", "/api/feed?limit=100&all_versions=1").json()
        item = next(row for row in body["items"] if row["infohash"] == h)
        assert item["deferred"] is True
    finally:
        with db.session() as conn:
            conn.execute("DELETE FROM deferred_downloads WHERE infohash=?", (h,))
