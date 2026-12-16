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


# ---- 执行 -----------------------------------------------------------------

class FakeClient:
    def __init__(self) -> None:
        self.added: list[str] = []

    async def ensure_category(self, name: str, savepath: str | None = None) -> None:
        return None

    async def add(self, magnet: str, **kwargs: object) -> bool:
        self.added.append(magnet)
        return True

    async def close(self) -> None:
        return None


@pytest.fixture(autouse=True)
def _legacy_auto_delivery(monkeypatch) -> None:
    """这些用例验证旧的投递分支；生产默认 AUTO_DELIVER=False。"""
    monkeypatch.setattr(rules, "AUTO_DELIVER", True)


@pytest.fixture()
def fresh_db() -> None:
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM rules")
        conn.execute("DELETE FROM rule_hits")
        conn.execute("DELETE FROM download_log")


@pytest.mark.asyncio
async def test_apply_new_delivers_matching_item(fresh_db, monkeypatch) -> None:
    repo.upsert_items([
        {
            "infohash": "1" * 40, "title": "+++ SIRO-5715 abc", "view_url": "https://x/view/1",
            "magnet": "magnet:?xt=urn:btih:" + "1" * 40, "size_bytes": 3 * 1024**3,
            "seeders": 10, "published_at": int(time.time()),
        },
    ])
    rules.save_rule({"name": "追 SIRO", "pattern": "SIRO"})
    fake = FakeClient()
    monkeypatch.setattr(rules.qbit, "client_from_settings", lambda: fake)

    result = await rules.apply_new(["1" * 40])

    assert [r["action"] for r in result] == ["added"]
    assert fake.added and "1111" in fake.added[0]
    hits = rules.recent_hits()
    assert hits and hits[0]["action"] == "added" and hits[0]["rule_name"] == "追 SIRO"


@pytest.mark.asyncio
async def test_auto_delivery_is_off_by_default(fresh_db, monkeypatch) -> None:
    repo.upsert_items([
        {
            "infohash": "9" * 40, "title": "+++ SIRO-5799 abc", "view_url": "https://x/view/9",
            "magnet": "magnet:?xt=urn:btih:" + "9" * 40, "size_bytes": 3 * 1024**3,
            "seeders": 10, "published_at": int(time.time()),
        },
    ])
    rules.save_rule({"name": "追 SIRO", "pattern": "SIRO"})
    monkeypatch.setattr(rules, "AUTO_DELIVER", False)
    fake = FakeClient()
    monkeypatch.setattr(rules.qbit, "client_from_settings", lambda: fake)

    result = await rules.apply_new(["9" * 40])

    assert [r["action"] for r in result] == ["dry"]
    assert fake.added == []


@pytest.mark.asyncio
async def test_dry_run_does_not_add(fresh_db, monkeypatch) -> None:
    repo.upsert_items([
        {
            "infohash": "2" * 40, "title": "+++ SIRO-5716 abc", "view_url": "https://x/view/2",
            "magnet": "magnet:?xt=urn:btih:" + "2" * 40, "size_bytes": 3 * 1024**3,
            "seeders": 10, "published_at": int(time.time()),
        },
    ])
    rules.save_rule({"name": "试跑", "pattern": "SIRO", "dry_run": True})
    fake = FakeClient()
    monkeypatch.setattr(rules.qbit, "client_from_settings", lambda: fake)

    result = await rules.apply_new(["2" * 40])

    assert [r["action"] for r in result] == ["dry"]
    assert fake.added == []


@pytest.mark.asyncio
async def test_max_per_run_caps_matches(fresh_db, monkeypatch) -> None:
    items = [
        {
            "infohash": str(i) * 40, "title": f"+++ IPX-{100 + i} x",
            "view_url": f"https://x/view/{i}", "magnet": "magnet:?xt=urn:btih:" + str(i) * 40,
            "size_bytes": 2 * 1024**3, "seeders": 5, "published_at": int(time.time()),
        }
        for i in (3, 4, 5)
    ]
    repo.upsert_items(items)
    rules.save_rule({"name": "IPX", "pattern": "IPX", "max_per_run": 2})
    fake = FakeClient()
    monkeypatch.setattr(rules.qbit, "client_from_settings", lambda: fake)

    result = await rules.apply_new([str(i) * 40 for i in (3, 4, 5)])

    actions = [r["action"] for r in result]
    assert actions.count("added") == 2
    assert actions.count("limit") == 1


@pytest.mark.asyncio
async def test_apply_new_skips_already_downloaded(fresh_db, monkeypatch) -> None:
    repo.upsert_items([
        {
            "infohash": "6" * 40, "title": "+++ SIRO-5717 abc", "view_url": "https://x/view/6",
            "magnet": "magnet:?xt=urn:btih:" + "6" * 40, "size_bytes": 3 * 1024**3,
            "seeders": 10, "published_at": int(time.time()),
        },
    ])
    repo.log_download("6" * 40, qbit_hash=None, savepath="/downloads", category="suk",
                      status="added")
    rules.save_rule({"name": "SIRO", "pattern": "SIRO"})
    fake = FakeClient()
    monkeypatch.setattr(rules.qbit, "client_from_settings", lambda: fake)

    result = await rules.apply_new(["6" * 40])

    assert [r["action"] for r in result] == ["dup"]
    assert fake.added == []


@pytest.mark.asyncio
async def test_rule_delivery_error_is_recorded_not_raised(fresh_db, monkeypatch) -> None:
    repo.upsert_items([
        {
            "infohash": "7" * 40, "title": "+++ SIRO-5718 abc", "view_url": "https://x/view/7",
            "magnet": "magnet:?xt=urn:btih:" + "7" * 40, "size_bytes": 3 * 1024**3,
            "seeders": 10, "published_at": int(time.time()),
        },
    ])
    rules.save_rule({"name": "SIRO", "pattern": "SIRO"})

    class Boom(FakeClient):
        async def add(self, magnet: str, **kwargs: object) -> bool:
            raise RuntimeError("qBittorrent 挂了")

    monkeypatch.setattr(rules.qbit, "client_from_settings", lambda: Boom())

    result = await rules.apply_new(["7" * 40])

    assert result[0]["action"] == "error"
    assert "qBittorrent 挂了" in str(result[0]["detail"])
    assert rules.recent_hits()[0]["action"] == "error"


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
