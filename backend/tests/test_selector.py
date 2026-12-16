from __future__ import annotations

import time

import pytest

from app import db, repo, rules, selector

GIB = 1024**3


def _source(kind: str = "javdb") -> int:
    with db.session() as conn:
        cur = conn.execute(
            """INSERT INTO sources(name, url, enabled, kind, params, created_at)
               VALUES(?,?,?,?,?,?)""",
            (f"test-{kind}", f"https://example.com/{kind}", 1, kind, "{}", int(time.time())),
        )
        return int(cur.lastrowid)


def _item(source_id: int, infohash: str, code: str, size: int, seeders: int,
          completed: int = 0) -> dict[str, object]:
    return {
        "infohash": infohash, "title": f"+++ {code} test", "view_url": f"https://x/{infohash}",
        "magnet": "magnet:?xt=urn:btih:" + infohash, "size_bytes": size,
        "seeders": seeders, "completed": completed, "code_key": code,
        "source_id": source_id, "published_at": int(time.time()),
    }


def test_candidate_rows_keeps_only_one_to_twenty_gib() -> None:
    source = _source()
    repo.upsert_items([
        _item(source, "a1" * 20, "SIRO-9001", 1 * GIB // 2, 9),
        _item(source, "a2" * 20, "SIRO-9001", 8 * GIB, 3),
        _item(source, "a3" * 20, "SIRO-9001", 18 * GIB, 1),
        _item(source, "a4" * 20, "SIRO-9001", 21 * GIB, 50),
    ], source_id=source)

    rows = selector.candidate_rows("SIRO-9001")
    assert {r["infohash"] for r in rows} == {"a2" * 20, "a3" * 20}


def test_rank_requires_live_seeders_and_prefers_preferred_size_on_tie() -> None:
    source = _source()
    repo.upsert_items([
        _item(source, "a5" * 20, "SIRO-9002", 18 * GIB, 0),
        _item(source, "a6" * 20, "SIRO-9002", 8 * GIB, 0),
    ], source_id=source)
    rows = selector.candidate_rows("SIRO-9002")
    stats = {
        "a5" * 20: {"seeders": 3, "leechers": 0, "completed": 10},
        "a6" * 20: {"seeders": 3, "leechers": 0, "completed": 10},
    }
    ranked = selector.rank(rows, stats)
    assert [r["infohash"] for r in ranked] == ["a6" * 20, "a5" * 20]

    assert selector.rank(rows, {}) == []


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
    """选择器测试覆盖旧的投递路径；生产默认 AUTO_DELIVER=False。"""
    monkeypatch.setattr(rules, "AUTO_DELIVER", True)


@pytest.mark.asyncio
async def test_javdb_group_sends_only_the_best_live_variant(monkeypatch) -> None:
    source = _source()
    repo.upsert_items([
        _item(source, "a7" * 20, "SIRO-9003", 8 * GIB, 1, 5),
        _item(source, "a8" * 20, "SIRO-9003", 12 * GIB, 0, 50),
    ], source_id=source)
    rules.save_rule({"name": "SIRO", "pattern": "SIRO", "min_seeders": 5})

    async def fake_stats(rows):
        return {
            "a7" * 20: {"seeders": 1, "leechers": 0, "completed": 5},
            "a8" * 20: {"seeders": 9, "leechers": 0, "completed": 80},
        }

    monkeypatch.setattr(selector, "live_stats", fake_stats)
    fake = FakeClient()
    monkeypatch.setattr(rules.qbit, "client_from_settings", lambda: fake)

    result = await rules.apply_new(["a7" * 20, "a8" * 20])

    assert [r["action"] for r in result] == ["added"]
    assert len(fake.added) == 1
    assert "a8" * 20 in fake.added[0]
    assert "tr=" in fake.added[0]


@pytest.mark.asyncio
async def test_javdb_group_does_not_send_when_all_candidates_are_dead(monkeypatch) -> None:
    source = _source()
    repo.upsert_items([_item(source, "a9" * 20, "SIRO-9004", 6 * GIB, 0)], source_id=source)
    rules.save_rule({"name": "SIRO", "pattern": "SIRO"})

    async def no_stats(rows):
        return {}

    monkeypatch.setattr(selector, "live_stats", no_stats)
    fake = FakeClient()
    monkeypatch.setattr(rules.qbit, "client_from_settings", lambda: fake)

    result = await rules.apply_new(["a9" * 20])

    assert result[0]["action"] == "dead"
    assert fake.added == []


@pytest.mark.asyncio
async def test_javdb_without_code_still_checks_live_seed(monkeypatch) -> None:
    source = _source()
    item = _item(source, "aa" * 20, "NOCODE", 6 * GIB, 0)
    item["title"] = "[javdb.com] no code here"
    item["code_key"] = None
    repo.upsert_items([item], source_id=source)
    rules.save_rule({"name": "javdb", "pattern": "javdb"})

    async def live(rows):
        return {"aa" * 20: {"seeders": 4, "leechers": 0, "completed": 1}}

    monkeypatch.setattr(selector, "live_stats", live)
    fake = FakeClient()
    monkeypatch.setattr(rules.qbit, "client_from_settings", lambda: fake)

    result = await rules.apply_new(["aa" * 20])

    assert [r["action"] for r in result] == ["added"]
    assert len(fake.added) == 1
    assert "tr=" in fake.added[0]
