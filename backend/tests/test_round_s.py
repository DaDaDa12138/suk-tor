"""v2026-12-19d: discovery scope, per-source translation revisions, JavDB detail evidence."""
from __future__ import annotations

import time

from app import db, discovery, repo, sites_javdb, source_health
from tests.test_api import call

GIB = 1024 ** 3
NOW = int(time.time())


def _item(h: str, title: str, size: int = 4 * GIB, published: int | None = None) -> dict:
    return {
        "infohash": h,
        "title": title,
        "view_url": f"https://example.org/view/{h}",
        "magnet": f"magnet:?xt=urn:btih:{h}",
        "category_id": "2_2",
        "category_name": "Real Life - Videos",
        "size_bytes": size,
        "seeders": 3,
        "published_at": published if published is not None else NOW - 60,
        "time_kind": "trusted",
        "trusted": True,
    }


def _reset() -> None:
    db.init_db()
    with db.session() as conn:
        for table in ("source_items", "torrents", "sources", "source_translations",
                      "detail_pending", "downloaded_codes"):
            conn.execute(f"DELETE FROM {table}")
        conn.execute(
            "INSERT INTO sources(id,name,url,enabled,kind,params) VALUES"
            "(1,'s1','https://example.org/rss',1,'rss','{\"title_language\":\"zh\"}'),"
            "(2,'s2','https://example.org/rss2',1,'rss','{\"title_language\":\"zh\"}'),"
            "(3,'s3','https://example.org/rss3',0,'rss','{\"title_language\":\"zh\"}')"
        )


def _seed(h: str, title: str, first_seen: int, *, source: int = 1, rel_at: int | None = None) -> None:
    repo.upsert_items([_item(h, title)])
    with db.session() as conn:
        conn.execute("UPDATE torrents SET first_seen=?, source_id=? WHERE infohash=?", (first_seen, source, h))
        conn.execute(
            "INSERT OR REPLACE INTO source_items(source_id,infohash,first_at,title,size_bytes,magnet)"
            " VALUES(?,?,?,?,?,?)",
            (source, h, rel_at if rel_at is not None else first_seen, title, 4 * GIB,
             f"magnet:?xt=urn:btih:{h}"),
        )


def test_discovery_categories_are_event_based_and_strict() -> None:
    _reset()
    old_a, old_b, new_c, new_d, new_e = ("a" * 40, "b" * 40, "c" * 40, "d" * 40, "e" * 40)
    _seed(old_a, "OLD-001 old", NOW - 86400 * 10)
    _seed(old_b, "REL-002 old", NOW - 86400 * 10)
    _seed(new_c, "NEW-003 fresh", NOW - 60)
    _seed(new_d, "OLD-001 new version", NOW - 120)
    _seed("0" * 40, "DL-005 old", NOW - 86400 * 10)
    _seed(new_e, "DL-005 fresh", NOW - 120)
    with db.session() as conn:
        # 禁用的来源关系不算新发现
        conn.execute(
            "INSERT INTO source_items(source_id,infohash,first_at,title,size_bytes,magnet) VALUES(3,?,?,?,?,?)",
            (old_a, NOW - 30, "OLD-001 old", 4 * GIB, f"magnet:?xt=urn:btih:{old_a}"),
        )
        # 启用的旧 hash 新关系
        conn.execute(
            "INSERT INTO source_items(source_id,infohash,first_at,title,size_bytes,magnet) VALUES(2,?,?,?,?,?)",
            (old_b, NOW - 30, "REL-002 old", 4 * GIB, f"magnet:?xt=urn:btih:{old_b}"),
        )
        conn.execute(
            "INSERT INTO downloaded_codes(code_key,code,infohash,status,first_at,last_at) VALUES('DL005','DL-005',?, 'done',?,?)",
            (new_e, NOW - 500, NOW - 500),
        )

    assert discovery.normalize_discover("all") == "all"
    assert discovery.normalize_discover("1") == "all"
    assert discovery.normalize_discover("") == ""
    try:
        discovery.normalize_discover("bogus")
        raise AssertionError("invalid discover must fail")
    except ValueError:
        pass

    bad = call("GET", "/api/feed?discover=bogus")
    assert bad.status_code == 400 and bad.json()["code"] == "discover_invalid"

    anchor = int(time.time()) + 10
    def hashes(cat: str, extra: str = "") -> set[str]:
        body = call("GET", f"/api/feed?discover={cat}&days=1&window_anchor={anchor}&include_downloaded=1&limit=50{extra}").json()
        return {row["infohash"] for row in body["items"]}

    assert hashes("all") == {old_b, new_c, new_d, new_e}
    assert hashes("new_work") == {new_c}
    assert hashes("new_version") == {new_d, new_e}
    assert hashes("new_relation") == {old_b}
    assert hashes("downloaded_new") == {new_e}
    # 来源视图只看该来源自己的关系时间：来源 2 只有旧 hash 新关系
    assert hashes("all", "&source_id=2") == {old_b}
    assert hashes("new_relation", "&source_id=2") == {old_b}
    # 来源 1 视图按它自己的关系时间：窗口内新收录的三个 hash
    assert hashes("all", "&source_id=1") == {new_c, new_d, new_e}
    assert hashes("new_work", "&source_id=1") == {new_c}


def test_discover_facets_respect_filters_and_keep_category_counts() -> None:
    _reset()
    new_c, new_d = "c" * 40, "d" * 40
    _seed("a" * 40, "OLD-001 old", NOW - 86400 * 10)
    _seed(new_c, "NEW-003 fresh", NOW - 60)
    _seed(new_d, "OLD-001 new version", NOW - 120)
    anchor = int(time.time()) + 10
    body = call("GET", f"/api/feed?discover=all&days=1&window_anchor={anchor}&code=NEW003&limit=50").json()
    disc = body["discover"]["counts"]
    assert disc["window"]["hashes"] == 2
    assert disc["filtered"]["hashes"] == 1
    assert disc["filtered"]["groups"] == 1
    # 分类计数保留其他筛选（code=NEW 命中 new_work 1、new_version 0）
    assert disc["window"]["categories"]["new_work"] == 1
    assert disc["window"]["categories"]["new_version"] == 1
    assert disc["filtered"]["categories"]["new_work"] == 1
    assert disc["filtered"]["categories"]["new_version"] == 0


def test_discover_facets_respect_work_prop_all_any_and_keep_other_categories() -> None:
    _reset()
    hashes = {
        "a1": "a1" * 20, "a2": "a2" * 20,  # same work/code NEW-201
        "b1": "b1" * 20,                    # NEW-202 (g1 only)
        "c1": "c1" * 20,                    # OLD-201 new version (g2 only)
        "c0": "c0" * 20,                    # OLD-201 prior hash (outside window)
    }
    work_rows = (
        ("NEW201", "NEW-201", ("a1", "a2"), (("g1", "Action"), ("g2", "Drama"))),
        ("NEW202", "NEW-202", ("b1",), (("g1", "Action"),)),
        ("OLD201", "OLD-201", ("c1",), (("g2", "Drama"),)),
    )
    with db.session() as conn:
        for table in ("source_work_properties", "source_work_versions", "source_works"):
            conn.execute(f"DELETE FROM {table} WHERE source_id=1")
        conn.execute(
            "DELETE FROM download_log WHERE infohash IN (" + ",".join("?" for _ in hashes.values()) + ")",
            tuple(hashes.values()),
        )
    try:
        _seed(hashes["a1"], "NEW-201 fresh", NOW - 60)
        _seed(hashes["a2"], "NEW-201 fresh copy", NOW - 60)
        _seed(hashes["b1"], "NEW-202 fresh", NOW - 60)
        _seed(hashes["c0"], "OLD-201 old", NOW - 86400 * 10)
        _seed(hashes["c1"], "OLD-201 new version", NOW - 60)
        with db.session() as conn:
            for work_key, work_id, hash_keys, props in work_rows:
                conn.execute(
                    "INSERT INTO source_works(source_id,work_key,work_id,title,metadata_status,observed_at)"
                    " VALUES(1,?,?,?, 'detail', ?)",
                    (work_key, work_id, work_id + " fresh", NOW - 60),
                )
                for hk in hash_keys:
                    conn.execute(
                        "INSERT INTO source_work_versions(source_id,work_key,infohash,first_at,last_at)"
                        " VALUES(1,?,?,?,?)",
                        (work_key, hashes[hk], NOW - 60, NOW - 60),
                    )
                for pid, name in props:
                    conn.execute(
                        "INSERT INTO source_work_properties(source_id,work_key,role,property_id,"
                        "name,name_key,legacy,observed_at,revision)"
                        " VALUES(1,?, 'genre', ?, ?, ?, 0, ?, 1)",
                        (work_key, pid, name, name.lower(), NOW - 60),
                    )
        anchor = int(time.time()) + 10
        common = (
            f"/api/feed?days=1&window_anchor={anchor}&source_id=1"
            "&work_prop=genre:g1,genre:g2"
        )
        base = common + "&discover=all&limit=50"

        # all: only NEW201 (two hashes, one folded group).
        body_all = call("GET", base + "&work_prop_mode=all").json()
        assert body_all["total"] == 1
        assert body_all["items"][0]["infohash"] in (hashes["a1"], hashes["a2"])
        disc_all = body_all["discover"]["counts"]
        assert disc_all["filtered"]["hashes"] == 2
        assert disc_all["filtered"]["groups"] == 1
        assert disc_all["filtered"]["categories"]["new_work"] == 2
        assert disc_all["filtered"]["categories"]["new_version"] == 0
        raw_all = call(
            "GET",
            common + "&discover=all&work_prop_mode=all&all_versions=1&limit=1",
        ).json()
        assert raw_all["total"] == disc_all["filtered"]["hashes"] == 2
        assert raw_all["discover"]["counts"]["filtered"]["groups"] == 1

        # any: NEW201 + NEW202 + OLD201; raw hashes 4, folded groups 3.
        body_any = call("GET", base + "&work_prop_mode=any").json()
        assert body_any["total"] == 3
        disc_any = body_any["discover"]["counts"]
        assert disc_any["filtered"]["hashes"] == 4
        assert disc_any["filtered"]["groups"] == 3
        assert disc_any["filtered"]["categories"]["new_work"] == 3
        assert disc_any["filtered"]["categories"]["new_version"] == 1
        raw_any = call(
            "GET",
            common + "&discover=all&work_prop_mode=any&all_versions=1&limit=1",
        ).json()
        assert raw_any["total"] == disc_any["filtered"]["hashes"] == 4
        assert raw_any["discover"]["counts"]["filtered"]["groups"] == 3

        # Current category=new_work must not zero/remove the other category counts.
        body_cur = call(
            "GET",
            common + "&discover=new_work&work_prop_mode=any&all_versions=1&limit=1",
        ).json()
        assert body_cur["total"] == 3
        cur = body_cur["discover"]["counts"]
        assert cur["filtered"]["hashes"] == cur["filtered"]["categories"]["new_work"] == 3
        assert cur["filtered"]["categories"]["new_version"] == 1
        assert cur["filtered"]["groups"] == 2
    finally:
        with db.session() as conn:
            for table in ("source_work_properties", "source_work_versions", "source_works"):
                conn.execute(f"DELETE FROM {table} WHERE source_id=1")
            conn.execute(
                "DELETE FROM download_log WHERE infohash IN (" + ",".join("?" for _ in hashes.values()) + ")",
                tuple(hashes.values()),
            )


def test_discover_facets_respect_both_history_hide_filters() -> None:
    _reset()
    hashes = {
        "a1": "d1" * 20, "a2": "d2" * 20,  # HIS-301: a1 downloaded
        "b1": "d3" * 20, "b2": "d4" * 20,  # HIS-302: no history
        "c0": "d5" * 20, "c1": "d6" * 20,  # HIS-303: c0 old, c1 new version
    }
    with db.session() as conn:
        conn.execute(
            "DELETE FROM download_log WHERE infohash IN (" + ",".join("?" for _ in hashes.values()) + ")",
            tuple(hashes.values()),
        )
        conn.execute("DELETE FROM downloaded_codes WHERE code_key IN ('HIS301','HIS302','HIS303')")
    try:
        _seed(hashes["a1"], "HIS-301 first", NOW - 60)
        _seed(hashes["a2"], "HIS-301 second", NOW - 60)
        _seed(hashes["b1"], "HIS-302 first", NOW - 60)
        _seed(hashes["b2"], "HIS-302 second", NOW - 60)
        _seed(hashes["c0"], "HIS-303 old", NOW - 86400 * 10)
        _seed(hashes["c1"], "HIS-303 new version", NOW - 60)
        with db.session() as conn:
            conn.execute(
                "INSERT INTO download_log(infohash,status,added_at,finished_at,progress)"
                " VALUES(?,?,?,?,?)",
                (hashes["a1"], "completed", NOW - 30, NOW - 20, 1.0),
            )
        anchor = int(time.time()) + 10
        common = f"/api/feed?days=1&window_anchor={anchor}&include_downloaded=1"
        base = common + "&discover=all&limit=50"

        # hide_exact_downloaded removes only a1; a2/HIS-301 remains.
        body_exact = call("GET", base + "&hide_exact_downloaded=1").json()
        disc_exact = body_exact["discover"]["counts"]
        assert body_exact["total"] == 3
        assert disc_exact["filtered"]["hashes"] == 4
        assert disc_exact["filtered"]["groups"] == 3
        assert disc_exact["filtered"]["categories"]["new_work"] == 3
        assert disc_exact["filtered"]["categories"]["new_version"] == 1
        raw_exact = call(
            "GET",
            common + "&discover=all&hide_exact_downloaded=1&all_versions=1&limit=1&page=1",
        ).json()
        assert raw_exact["total"] == disc_exact["filtered"]["hashes"] == 4
        assert raw_exact["discover"]["counts"]["filtered"]["groups"] == 3
        page2 = call(
            "GET",
            common + "&discover=all&hide_exact_downloaded=1&all_versions=1&limit=1&page=2",
        ).json()
        assert page2["total"] == 4
        folded_page2 = call(
            "GET",
            common + "&discover=all&hide_exact_downloaded=1&limit=1&page=2",
        ).json()
        assert folded_page2["total"] == disc_exact["filtered"]["groups"] == 3
        assert len(folded_page2["items"]) == 1

        # hide_code_history removes all HIS-301 hashes (a1 and a2).
        body_hist = call("GET", base + "&hide_code_history=1").json()
        disc_hist = body_hist["discover"]["counts"]
        assert body_hist["total"] == 2
        assert disc_hist["filtered"]["hashes"] == 3
        assert disc_hist["filtered"]["groups"] == 2
        assert disc_hist["filtered"]["categories"]["new_work"] == 2
        assert disc_hist["filtered"]["categories"]["new_version"] == 1
        raw_hist = call(
            "GET",
            common + "&discover=all&hide_code_history=1&all_versions=1&limit=1",
        ).json()
        assert raw_hist["total"] == disc_hist["filtered"]["hashes"] == 3
        assert raw_hist["discover"]["counts"]["filtered"]["groups"] == 2

        # Current category=new_version still exposes other category counts.
        body_cur = call(
            "GET",
            common + "&discover=new_version&hide_code_history=1&all_versions=1&limit=1",
        ).json()
        assert body_cur["total"] == 1
        cur = body_cur["discover"]["counts"]
        assert cur["filtered"]["hashes"] == cur["filtered"]["categories"]["new_version"] == 1
        assert cur["filtered"]["categories"]["new_work"] == 2
        assert cur["filtered"]["groups"] == 1
    finally:
        with db.session() as conn:
            conn.execute(
                "DELETE FROM download_log WHERE infohash IN (" + ",".join("?" for _ in hashes.values()) + ")",
                tuple(hashes.values()),
            )
            conn.execute("DELETE FROM downloaded_codes WHERE code_key IN ('HIS301','HIS302','HIS303')")


def test_discover_counts_source_window_isolates_sources_and_keeps_mixed_window() -> None:
    _reset()
    hashes = {
        "s1_new": "e1" * 20,
        "s2_new": "e2" * 20,
        "s1_old_miss": "e3" * 20,
        "s2_new_relation": "e4" * 20,
        "s1_new_version": "e5" * 20,
        "s1_prior": "e6" * 20,
    }
    _seed(hashes["s1_new"], "SRC1-001 fresh", NOW - 60, source=1)
    _seed(hashes["s2_new"], "SRC2-001 fresh", NOW - 60, source=2)
    _seed(hashes["s1_old_miss"], "SRC1-003 old", NOW - 86400 * 10, source=1)
    _seed(hashes["s2_new_relation"], "REL-002 old", NOW - 86400 * 10, source=1)
    with db.session() as conn:
        conn.execute(
            "INSERT INTO source_items(source_id,infohash,first_at,title,size_bytes,magnet)"
            " VALUES(2,?,?,?,?,?)",
            (hashes["s2_new_relation"], NOW - 60, "REL-002 old", 4 * 1024 ** 3,
             f"magnet:?xt=urn:btih:{hashes['s2_new_relation']}"),
        )
    _seed(hashes["s1_prior"], "VER-001 old", NOW - 86400 * 10, source=1)
    _seed(hashes["s1_new_version"], "VER-001 new version", NOW - 60, source=1)
    anchor = int(time.time()) + 10

    # Source 1 window: own new work + own new version only; source 2's new work
    # and new relation must not leak in; old miss stays out of the window.
    body_s1 = call(
        "GET",
        f"/api/feed?discover=all&days=1&window_anchor={anchor}&source_id=1&limit=1",
    ).json()
    window_s1 = body_s1["discover"]["counts"]["window"]
    assert window_s1["hashes"] == 2
    assert window_s1["categories"] == {
        "new_work": 1, "new_version": 1, "new_relation": 0, "downloaded_new": 0,
    }

    # Source 2 window: own new work + own new relation only.
    body_s2 = call(
        "GET",
        f"/api/feed?discover=all&days=1&window_anchor={anchor}&source_id=2&limit=1",
    ).json()
    window_s2 = body_s2["discover"]["counts"]["window"]
    assert window_s2["hashes"] == 2
    assert window_s2["categories"] == {
        "new_work": 1, "new_version": 0, "new_relation": 1, "downloaded_new": 0,
    }

    # Mixed/global window counts all sources once each and still excludes the
    # out-of-window old hash without a new enabled relation.
    body_all = call(
        "GET",
        f"/api/feed?discover=all&days=1&window_anchor={anchor}&limit=1",
    ).json()
    window_all = body_all["discover"]["counts"]["window"]
    assert window_all["hashes"] == 4
    assert window_all["categories"] == {
        "new_work": 2, "new_version": 1, "new_relation": 1, "downloaded_new": 0,
    }


def test_get_code_discover_scope_and_invalid_rejected() -> None:
    _reset()
    h = "c" * 40
    _seed(h, "NEW-003 fresh", NOW - 60)
    anchor = int(time.time()) + 10
    resp = call("GET", f"/api/codes/NEW003?discover=all&days=1&window_anchor={anchor}")
    assert resp.status_code == 200
    body = resp.json()
    assert body["discover"]["category"] == "all"
    row = body["items"][0]
    assert "all" in row["discovery_categories"] and "new_work" in row["discovery_categories"]
    assert row["discovered_at"] == row["first_seen"]
    bad = call("GET", "/api/codes/NEW003?discover=bogus")
    assert bad.status_code == 400



def test_discover_card_recommendation_uses_event_time_for_old_hash_relation() -> None:
    _reset()
    old_b = "b" * 40
    _seed(old_b, "REL-002 old", NOW - 86400 * 10)
    with db.session() as conn:
        conn.execute(
            "INSERT INTO source_items(source_id,infohash,first_at,title,size_bytes,magnet) VALUES(2,?,?,?,?,?)",
            (old_b, NOW - 30, "REL-002 old", 4 * GIB, f"magnet:?xt=urn:btih:{old_b}"),
        )
    anchor = int(time.time()) + 10
    body = call("GET", f"/api/feed?discover=all&days=1&window_anchor={anchor}&limit=50").json()
    row = next(r for r in body["items"] if r["infohash"] == old_b)
    rec = row["recommended_version"]
    assert isinstance(rec, dict) and rec["infohash"] == old_b
    assert row["scoped_version_count"] == 1


def test_translation_revision_cas_and_failure_reset() -> None:
    _reset()
    h = "f" * 40
    _seed(h, "GLOBAL TITLE", NOW - 60, source=1)
    with db.session() as conn:
        conn.execute("UPDATE torrents SET title='GLOBAL TITLE' WHERE infohash=?", (h,))
        conn.execute("INSERT INTO source_items(source_id,infohash,first_at,title,size_bytes,magnet) VALUES(2,?,?,?,?,?)",
                     (h, NOW - 60, "SRC2 TITLE", 4 * GIB, f"magnet:?xt=urn:btih:{h}"))
        conn.execute("UPDATE source_items SET title='SRC1 TITLE' WHERE source_id=1 AND infohash=?", (h,))

    assert repo.set_source_translation(1, h, "旧译文", src_hash=repo.title_hash("SRC1 TITLE"))
    assert repo.source_translation_stats(1)["ok"] == 1
    # 来源 2 不继承来源 1 的译文
    other = repo.source_title_overrides([(2, h)]).get((2, h), {})
    assert not other.get("title_zh")

    with db.session() as conn:
        conn.execute("UPDATE source_items SET title='SRC1 TITLE V2' WHERE source_id=1 AND infohash=?", (h,))
    stats = repo.source_translation_stats(1)
    assert stats["stale"] == 1 and stats["ok"] == 0
    missing = repo.rows_missing_source_translation(1)
    assert missing and missing[0]["title"] == "SRC1 TITLE V2"
    assert missing[0]["title_src_hash"] == repo.title_hash("SRC1 TITLE V2")
    assert missing[0]["title_src_hash"] != repo.title_hash("SRC1 TITLE")

    # 新修订可以覆盖旧行（旧实现 WHERE src_hash 相等会拒绝）
    assert repo.set_source_translation(1, h, "新译文", src_hash=repo.title_hash("SRC1 TITLE V2"))
    assert repo.source_translation_stats(1)["ok"] == 1
    assert repo.source_title_overrides([(1, h)])[(1, h)]["title_zh"] == "新译文"

    # 失败计数按修订重置：新修订第一次失败 attempts=1 且清空旧译文
    with db.session() as conn:
        conn.execute("UPDATE source_items SET title='SRC1 TITLE V3' WHERE source_id=1 AND infohash=?", (h,))
    assert repo.mark_source_translation_failed(1, h, src_hash=repo.title_hash("SRC1 TITLE V3")) == 1
    row = repo.source_title_overrides([(1, h)]).get((1, h), {})
    assert row.get("title_zh") in (None, "")
    for _ in range(4):
        repo.mark_source_translation_failed(1, h, src_hash=repo.title_hash("SRC1 TITLE V3"))
    assert repo.source_translation_targets(1, [h]) == []
    # 新修订再次重置并重新进入待译
    with db.session() as conn:
        conn.execute("UPDATE source_items SET title='SRC1 TITLE V4' WHERE source_id=1 AND infohash=?", (h,))
    targets = repo.source_translation_targets(1, [h])
    assert targets and targets[0]["title"] == "SRC1 TITLE V4"


def test_javdb_detail_structure_permission_and_rating_evidence() -> None:
    from selectolax.lexbor import LexborHTMLParser as HTMLParser

    def soup(html: str):
        return HTMLParser(html)

    # A container alone is not proof of an empty list (renamed anchors/loading).
    assert sites_javdb._detail_magnet_structure(soup("<div id='magnets-content'></div>"), []) == "unknown"
    assert sites_javdb._detail_magnet_structure(soup("<div>普通区块</div>"), []) == "unknown"
    assert sites_javdb._detail_magnet_structure(
        soup("<div id='magnets-content'>暫無磁力鏈接</div>"), []) == "empty"
    assert sites_javdb._detail_magnet_structure(
        soup("<div class='magnet-empty'>暫無磁力鏈接</div>"), []) == "empty"
    assert sites_javdb._detail_magnet_structure(
        soup("<div class='notice'>暫無磁力鏈接</div>"), []) == "unknown"
    assert sites_javdb._detail_magnet_structure(soup("<div>暫無磁力鏈接</div>"), []) == "unknown"
    assert sites_javdb._detail_magnet_structure(soup("<div>請先登入</div>"), [], True) == "permission"
    anchors = [{"magnet": "magnet:?xt=urn:btih:" + "a" * 40}]
    assert sites_javdb._detail_magnet_structure(soup("<div class='magnet-name'>x</div>"), anchors) == "anchors"
    # 证据强度：登录表单需有动作/提交；仅一个密码框不构成权限页证据。
    assert sites_javdb._detail_permission_hint(soup("<form><input type='password'></form>")) is False
    assert sites_javdb._detail_permission_hint(soup("<form action='/login'><input type='password'></form>")) is True
    assert sites_javdb._detail_permission_hint(soup("<form><input type='password'><button>登录</button></form>")) is True
    assert sites_javdb._detail_permission_hint(soup("<h2>請先登入</h2>")) is True
    assert sites_javdb._detail_permission_hint(soup("<div>正常页面</div>")) is False
    assert "detail_structure_unknown" in sites_javdb.DETAIL_FAILURE_RESULTS
    assert "detail_permission_denied" in sites_javdb.DETAIL_FAILURE_RESULTS
    assert "detail_structure_unknown" not in sites_javdb.DETAIL_SUCCESS_RESULTS
    info = sites_javdb._parse_rating_info(soup("<div class='panel'><strong>評分</strong><span class='score-stars'></span></div>"))
    assert info == {"score": None, "votes": None, "status": "schema_changed"}


def test_javdb_detail_empty_marker_matching_is_narrow_and_whitespace_tolerant() -> None:
    from selectolax.lexbor import LexborHTMLParser as HTMLParser

    def soup(html: str):
        return HTMLParser(html)

    anchors = [{"magnet": "magnet:?xt=urn:btih:" + "a" * 40}]
    # 中文显式标记允许字符间空白（DOM 文本节点拼接会产生空格/换行），
    # 但只从磁力区或磁力空态专用节点读取。
    assert sites_javdb._detail_magnet_structure(
        soup("<div id='magnets-content'><span>暫無</span><span>磁力</span></div>"), []) == "empty"
    assert sites_javdb._detail_magnet_structure(
        soup("<div class='magnet-empty'>暫無 磁力鏈接</div>"), []) == "empty"
    assert sites_javdb._detail_magnet_structure(
        soup("<div class='magnet-empty-state'>暫 無 磁 力</div>"), []) == "empty"
    assert sites_javdb._detail_magnet_structure(
        soup("<div id='magnets-content'>暂\n无 磁力</div>"), []) == "empty"
    # 英文忽略大小写，但保留词边界和单词间空白。
    assert sites_javdb._detail_magnet_structure(
        soup("<div id='magnets-content'>No Magnets</div>"), []) == "empty"
    assert sites_javdb._detail_magnet_structure(
        soup("<div class='magnet-empty'>NO MAGNET LINKS</div>"), []) == "empty"
    assert sites_javdb._detail_magnet_structure(
        soup("<div id='magnets-content'>No\nMagnets</div>"), []) == "empty"
    assert sites_javdb._detail_magnet_structure(
        soup("<div id='magnets-content'>NoMagnets</div>"), []) == "unknown"
    assert sites_javdb._detail_magnet_structure(
        soup("<div id='magnets-content'>no magnetsXYZ</div>"), []) == "unknown"
    assert sites_javdb._detail_magnet_structure(
        soup("<div id='magnets-content'>Xno magnets</div>"), []) == "unknown"
    assert sites_javdb._detail_magnet_structure(
        soup("<div id='magnets-content'>no magnetlinks</div>"), []) == "unknown"
    assert sites_javdb._detail_magnet_structure(
        soup("<div id='magnets-content'>暫-無-磁-力</div>"), []) == "unknown"
    # 通用 div、区外通用通知、帮助链接、标题/提示句片段都不算空态证据。
    assert sites_javdb._detail_magnet_structure(soup("<div>暫無磁力鏈接</div>"), []) == "unknown"
    assert sites_javdb._detail_magnet_structure(
        soup("<div class='notice'><a href='/help'>暫無磁力時怎麼辦？</a></div>"), []) == "unknown"
    assert sites_javdb._detail_magnet_structure(
        soup("<div class='notice'>NO MAGNETS</div>"), []) == "unknown"
    assert sites_javdb._detail_magnet_structure(
        soup("<div id='magnets-content'><a href='/help'>暫無磁力時怎麼辦？</a></div>"), []) == "unknown"
    assert sites_javdb._detail_magnet_structure(
        soup("<div id='magnets-content'><a href='/help'>暫無磁力</a></div>"), []) == "unknown"
    assert sites_javdb._detail_magnet_structure(
        soup("<div id='magnets-content'>暫無磁力時怎麼辦？</div>"), []) == "unknown"
    assert sites_javdb._detail_magnet_structure(
        soup("<div id='magnets-content'><div class='help'>暫無磁力</div></div>"), []) == "unknown"
    assert sites_javdb._detail_magnet_structure(
        soup("<div id='magnets-content'><a href='/help'><span class='magnet-name'>暫無磁力</span></a></div>"), []) == "unknown"
    assert sites_javdb._detail_magnet_structure(
        soup("<div id='magnets-content'><div class='help'><span class='magnet-name'>暫無磁力</span></div></div>"), []) == "unknown"
    assert sites_javdb._detail_magnet_structure(
        soup("<a href='/help'><div class='magnet-empty'>NO MAGNETS</div></a>"), []) == "unknown"
    assert sites_javdb._detail_magnet_structure(
        soup("<div class='hint'><span class='magnet-empty-state'>暫無磁力</span></div>"), []) == "unknown"
    assert sites_javdb._detail_magnet_structure(
        soup("<div id='magnets-content'><span class='magnet-empty'>暫無磁力</span></div>"), []) == "empty"
    assert sites_javdb._detail_magnet_structure(
        soup("<div id='magnets-content'>暫無磁力 <a href='/help'>幫助</a></div>"), []) == "empty"
    legal_page = """
    <html><body>
      <h2 class="title">SSIS-858 暫無磁力 合成标题</h2>
      <div class="panel-block"><strong>番號:</strong><span class="value">SSIS-858</span></div>
      <div class="panel-block"><strong>簡介:</strong><span class="value">简介提到暫無磁力鏈接</span></div>
      <div id="magnets-content"></div>
    </body></html>
    """
    assert sites_javdb._detail_magnet_structure(soup(legal_page), []) == "unknown"
    # 真实链接优先；空容器、加载中或不明确提示保持 unknown。
    assert sites_javdb._detail_magnet_structure(
        soup("<div id='magnets-content'>暫無磁力</div><div class='magnet-name'>x</div>"), anchors) == "anchors"
    assert sites_javdb._detail_magnet_structure(
        soup("<div class='magnet-empty'>No magnets</div>"), anchors, True) == "anchors"
    assert sites_javdb._detail_magnet_structure(soup("<div id='magnets-content'></div>"), []) == "unknown"
    assert sites_javdb._detail_magnet_structure(soup("<div class='magnet-name'>loading</div>"), []) == "unknown"
    assert sites_javdb._detail_magnet_structure(soup("<div class='magnet-empty'>磁力暫時不可用</div>"), []) == "unknown"


def test_source_health_reports_translation_and_rating_counters() -> None:
    _reset()
    h = "5a" * 20
    _seed(h, "T-001 title", NOW - 60, source=1)
    with db.session() as conn:
        conn.execute("UPDATE sources SET params=? WHERE id=1", ('{"title_language":"zh"}',))
        conn.execute(
            "UPDATE sources SET last_stats=? WHERE id=1",
            ('{"detail_structure_unknown":2,"detail_permission_denied":1,"rating_saved":3,'
             '"rating_schema_changed":1,"rating_unknown_votes":2}',),
        )
    body = source_health.snapshot(NOW)
    item = next(i for i in body["items"] if i["id"] == 1)
    assert item["translation"]["preference"] == "zh"
    assert item["translation"]["counts"]["total"] == 1
    ev = body["summary"]["evidence"]
    assert ev["detail_structure_unknown"]["sum"] == 2
    assert ev["detail_permission_denied"]["sum"] == 1
    assert ev["rating_saved"]["sum"] == 3
    assert ev["rating_schema_changed"]["sum"] == 1
    assert ev["rating_unknown_votes"]["sum"] == 2
