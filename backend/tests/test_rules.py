from __future__ import annotations

import time

import pytest

from app import db, repo, rules


def item(**over: object) -> dict[str, object]:
    base = {
        "infohash": "a" * 40,
        "title": "+++ FC2-PPV-5004007 地方出身 4K",
        "code_key": "FC25004007",
        "size_bytes": 12 * 1024**3,
        "seeders": 40,
        "published_at": int(time.time()),
    }
    base.update(over)
    return base


def rule(**over: object) -> dict[str, object]:
    base = {
        "id": 1, "name": "r", "enabled": True, "priority": 100, "pattern": "",
        "exclude": "", "min_size": 0, "max_size": 0, "min_seeders": 0, "dry_run": False,
    }
    base.update(over)
    return base


def test_matches_code_token_without_dash() -> None:
    assert rules.matches(item(), rule(pattern="FC25004007"))
    assert rules.matches(item(), rule(pattern="fc2-ppv-5004007"))


def test_matches_rejects_other_code() -> None:
    assert not rules.matches(item(), rule(pattern="SIRO-5715"))


def test_size_and_seeders_bounds() -> None:
    assert not rules.matches(item(), rule(min_size=20 * 1024**3))
    assert rules.matches(item(), rule(min_size=5 * 1024**3))
    assert not rules.matches(item(), rule(max_size=1 * 1024**3))
    assert not rules.matches(item(), rule(min_seeders=100))


def test_exclude_wins_over_pattern() -> None:
    assert not rules.matches(item(), rule(pattern="FC2", exclude="4K"))
    assert rules.matches(item(), rule(pattern="FC2", exclude="1080p"))


def test_empty_pattern_matches_everything() -> None:
    assert rules.matches(item(), rule())


def test_first_enabled_rule_wins() -> None:
    disabled = rule(id=1, name="off", enabled=False, pattern="FC2")
    hit = rule(id=2, name="on", pattern="FC2")
    assert rules.match_rule(item(), [disabled, hit])["name"] == "on"  # type: ignore[index]
    assert rules.match_rule(item(), [disabled]) is None


# ---- 执行：规则只记录命中，绝不自动向 qB 发送 -----------------------------

class FakeClient:
    def __init__(self) -> None:
        self.added: list[str] = []

    async def add(self, magnet: str, **kwargs: object) -> bool:
        self.added.append(magnet)
        return True


@pytest.fixture()
def fresh_db() -> None:
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM rules")
        conn.execute("DELETE FROM rule_hits")
        conn.execute("DELETE FROM download_log")
        conn.execute("DELETE FROM downloaded_codes")
        conn.execute("DELETE FROM source_items")
        conn.execute("DELETE FROM torrents")
        conn.execute("DELETE FROM sources")
    yield
    with db.session() as conn:
        conn.execute("DELETE FROM rules")
        conn.execute("DELETE FROM rule_hits")
        conn.execute("DELETE FROM download_log")
        conn.execute("DELETE FROM downloaded_codes")
        conn.execute("DELETE FROM source_items")
        conn.execute("DELETE FROM torrents")
        conn.execute("DELETE FROM sources")


def _seed(infohash: str, title: str, size: int = 3 * 1024**3) -> None:
    repo.upsert_items([{
        "infohash": infohash, "title": title, "view_url": "https://x/view/" + infohash[:8],
        "magnet": "magnet:?xt=urn:btih:" + infohash, "size_bytes": size,
        "seeders": 10, "published_at": int(time.time()),
    }])


@pytest.mark.asyncio
async def test_apply_new_records_hit_without_qbit_write(fresh_db, monkeypatch) -> None:
    _seed("1" * 40, "+++ SIRO-5715 abc")
    rules.save_rule({"name": "追 SIRO", "pattern": "SIRO"})
    fake = FakeClient()
    monkeypatch.setattr(rules.qbit, "client_from_settings", lambda: fake)

    result = await rules.apply_new(["1" * 40])

    assert [r["action"] for r in result] == ["dry"]
    assert "仅记录命中" in result[0]["detail"]
    assert fake.added == []
    hits = rules.recent_hits()
    assert hits and hits[0]["action"] == "dry" and hits[0]["rule_name"] == "追 SIRO"


@pytest.mark.asyncio
async def test_auto_delivery_is_off_and_never_writes_even_if_flag_true(fresh_db, monkeypatch) -> None:
    _seed("9" * 40, "+++ SIRO-5799 abc")
    rules.save_rule({"name": "追 SIRO", "pattern": "SIRO"})
    monkeypatch.setattr(rules, "AUTO_DELIVER", True)
    fake = FakeClient()
    monkeypatch.setattr(rules.qbit, "client_from_settings", lambda: fake)

    result = await rules.apply_new(["9" * 40])

    assert [r["action"] for r in result] == ["dry"]
    assert fake.added == []


@pytest.mark.asyncio
async def test_max_per_run_caps_matches(fresh_db, monkeypatch) -> None:
    items = []
    for i in (3, 4, 5):
        _seed(str(i) * 40, f"+++ IPX-{100 + i} x", 2 * 1024**3)
        items.append(str(i) * 40)
    rules.save_rule({"name": "IPX", "pattern": "IPX", "max_per_run": 2})
    fake = FakeClient()
    monkeypatch.setattr(rules.qbit, "client_from_settings", lambda: fake)

    result = await rules.apply_new(items)

    actions = [r["action"] for r in result]
    assert actions.count("dry") == 2
    assert actions.count("limit") == 1
    assert fake.added == []


@pytest.mark.asyncio
async def test_apply_new_skips_already_downloaded(fresh_db, monkeypatch) -> None:
    _seed("6" * 40, "+++ SIRO-5717 abc")
    repo.log_download("6" * 40, qbit_hash=None, savepath="/downloads", category="suk",
                      status="added")
    rules.save_rule({"name": "SIRO", "pattern": "SIRO"})
    fake = FakeClient()
    monkeypatch.setattr(rules.qbit, "client_from_settings", lambda: fake)

    result = await rules.apply_new(["6" * 40])

    assert [r["action"] for r in result] == ["dup"]
    assert fake.added == []


# ---- 标签 / 片商 / 评分条件（2026-11-24l 起） -------------------------------

def test_want_tags_needs_any_hit():
    r = rule(want_tags="高清,中出")
    assert rules.matches(item(tags="|高清|巨乳|"), r)
    assert rules.matches(item(tags="|中出|"), r)
    assert not rules.matches(item(tags="|巨乳|"), r)
    assert not rules.matches(item(tags=""), r)


def test_want_tags_accepts_other_separators():
    """库里的写法是 |a|b|，但手填的规则可能写逗号或空格，两种都认。"""
    assert rules.matches(item(tags="高清,巨乳"), rule(want_tags="巨乳"))
    assert rules.matches(item(tags="高清 巨乳"), rule(want_tags="巨乳"))


def test_exclude_tags_blocks_whole_word():
    """排除标签跟筛选标签一样是**整词**匹配：写「破解」不会顺手挡掉「無碼破解」。"""
    assert not rules.matches(item(tags="|無碼破解|"), rule(exclude_tags="無碼破解"))
    assert rules.matches(item(tags="|無碼破解|"), rule(exclude_tags="破解"))
    assert rules.matches(item(tags="|高清|"), rule(exclude_tags="破解"))


def test_want_maker_is_substring_match():
    assert rules.matches(item(maker="S1 NO.1 STYLE"), rule(want_maker="s1"))
    assert not rules.matches(item(maker="MOODYZ"), rule(want_maker="S1"))
    assert not rules.matches(item(maker=None), rule(want_maker="S1"))


def test_min_score_skips_unrated_and_low():
    r = rule(min_score=4)
    assert rules.matches(item(score=4.6, votes=100), r)
    assert not rules.matches(item(score=3.9, votes=100), r)
    assert not rules.matches(item(score=None, votes=0), r)


def test_min_votes_skips_thin_samples():
    r = rule(min_votes=50)
    assert rules.matches(item(score=4.8, votes=120), r)
    assert not rules.matches(item(score=4.8, votes=3), r)


def test_tag_rule_does_not_need_pattern():
    """只配标签、不配番号时，等价于「所有带这个标签的新种子」。"""
    assert rules.matches(item(title="随便什么标题", tags="|高清|"), rule(want_tags="高清"))
    assert not rules.matches(item(title="随便什么标题", tags="|巨乳|"), rule(want_tags="高清"))


def test_meta_of_fills_tags_maker_and_score():
    now = int(time.time())
    repo.upsert_items([
        {"infohash": "e" * 40, "title": "[FHD] SSIS-858 テスト", "size_bytes": 5 * 1024**3,
         "seeders": 12, "published_at": now, "view_url": "https://javdb.com/v/x",
         "tags": "|高清|中出|", "maker": "S1 NO.1 STYLE"},
    ])
    with db.session() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO code_ratings(code_key, score, votes, status, at)"
            " VALUES ('SSIS858', 4.7, 210, 'ok', ?)", (now,)
        )
    meta = rules._meta_of(["e" * 40])
    assert set(meta) == {"e" * 40}
    assert rules._tag_set(meta["e" * 40]["tags"]) == {"高清", "中出"}
    assert meta["e" * 40]["maker"] == "S1 NO.1 STYLE"
    assert meta["e" * 40]["score"] == 4.7
    assert meta["e" * 40]["votes"] == 210
    with db.session() as conn:
        conn.execute("DELETE FROM code_ratings WHERE code_key='SSIS858'")
        conn.execute("DELETE FROM torrents WHERE infohash=?", ("e" * 40,))
    repo.rebuild_primary()


def test_save_rule_persists_the_five_new_columns():
    saved = rules.save_rule({
        "name": "只要高清中出", "want_tags": "高清,中出", "exclude_tags": "破解",
        "want_maker": "S1", "min_score": 4.2, "min_votes": 50,
    })
    try:
        assert saved["want_tags"] == "高清,中出"
        assert saved["exclude_tags"] == "破解"
        assert saved["want_maker"] == "S1"
        assert float(saved["min_score"]) == 4.2
        assert int(saved["min_votes"]) == 50
        again = rules.get_rule(saved["id"])
        assert again is not None and again["want_tags"] == "高清,中出"
    finally:
        rules.delete_rule(saved["id"])


@pytest.mark.asyncio
async def test_scan_history_single_rule_only_evaluates_and_writes_that_rule(fresh_db) -> None:
    _seed("7" * 40, "+++ AAA-111 synthetic")
    _seed("8" * 40, "+++ BBB-222 synthetic")
    r1 = rules.save_rule({"name": "only AAA", "pattern": "AAA-111"})
    r2 = rules.save_rule({"name": "only BBB", "pattern": "BBB-222"})
    with db.session() as conn:
        conn.execute("DELETE FROM rule_hits")

    single = await rules.scan_history(10, rule_id=int(r1["id"]))
    assert single["ok"] is True and single["scanned"] >= 2
    assert {item["rule"] for item in single["results"]} == {"only AAA"}
    hits = rules.recent_hits(20)
    assert hits and {hit["rule_id"] for hit in hits} == {int(r1["id"])}

    with db.session() as conn:
        conn.execute("DELETE FROM rule_hits")
    every = await rules.scan_history(10)
    assert every["ok"] is True
    assert {item["rule"] for item in every["results"]} == {"only AAA", "only BBB"}
    assert {hit["rule_id"] for hit in rules.recent_hits(20)} == {int(r1["id"]), int(r2["id"])}

    missing = await rules.scan_history(10, rule_id=999999)
    assert missing["ok"] is False and "不存在" in missing["error"]
    rules.save_rule({"name": "disabled", "pattern": "AAA", "enabled": False}, int(r2["id"]))
    disabled = await rules.scan_history(10, rule_id=int(r2["id"]))
    assert disabled["ok"] is False and "禁用" in disabled["error"]
