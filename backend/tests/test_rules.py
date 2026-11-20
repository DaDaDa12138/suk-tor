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
