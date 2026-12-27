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
