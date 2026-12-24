"""选种策略：1 GiB ≤ 大小 < 10 GiB（右开），质量只看种子自身证据，活种需实测。"""

from __future__ import annotations

import time

import pytest

from app import db, repo, selector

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
          completed: int = 0, title: str | None = None, tags: str = "") -> dict[str, object]:
    return {
        "infohash": infohash, "title": title or f"+++ {code} 1080p test",
        "view_url": f"https://x/{infohash}",
        "magnet": "magnet:?xt=urn:btih:" + infohash, "size_bytes": size,
        "seeders": seeders, "completed": completed, "code": code,
        "code_key": code.replace("-", ""),
        "tags": tags, "source_id": source_id, "published_at": int(time.time()),
        # Unit rows stand in for repo.apply_source_evidence output.
        "evidence_source": "source", "source_enabled": True,
    }


def _stats(*hashes: str, seeders: int = 5) -> dict[str, dict[str, int]]:
    return {h: {"seeders": seeders, "leechers": 0, "completed": 1} for h in hashes}


def test_size_boundaries_are_closed_lower_open_upper() -> None:
    assert selector.size_eligible(1 * GIB)
    assert not selector.size_eligible(1 * GIB - 1)
    assert selector.size_eligible(10 * GIB - 1)
    assert not selector.size_eligible(10 * GIB)
    assert not selector.size_eligible(0)
    assert not selector.size_eligible(-1)


def test_candidate_rows_keeps_one_to_ten_gib_for_any_source() -> None:
    source = _source("nyaa")
    repo.upsert_items([
        _item(source, "a1" * 20, "SIRO-9001", 1 * GIB // 2, 9),
        _item(source, "a2" * 20, "SIRO-9001", 8 * GIB, 3),
        _item(source, "a3" * 20, "SIRO-9001", 10 * GIB, 1),
        _item(source, "a4" * 20, "SIRO-9001", 21 * GIB, 50),
    ], source_id=source)

    rows = selector.candidate_rows("SIRO-9001")
    assert {r["infohash"] for r in rows} == {"a2" * 20}
    all_rows = selector.version_rows("SIRO-9001")
    assert {r["infohash"] for r in all_rows} == {"a1" * 20, "a2" * 20, "a3" * 20, "a4" * 20}


def test_quality_only_from_own_title_and_version_tags() -> None:
    high = selector.quality_of({"title": "SSIS-001 2160p", "tags": ""})
    assert high["tier"] == 4 and high["label"] == "4K"
    low = selector.quality_of({"title": "SSIS-001", "tags": ""})
    assert low["tier"] == 0 and "未知" in low["label"]
    conflict = selector.quality_of({"title": "SSIS-001 2160p", "version_tags": "1080p"})
    assert conflict["tier"] == 0 and "冲突" in conflict["label"]
    # shared site tags claiming 4K do not influence a row with no own evidence
    unknown = selector.quality_of({"title": "SSIS-001", "tags": "|4K|2160p|"})
    assert unknown["tier"] == 0


def test_three_versions_example_6gib_1080p_beats_4gib_720p() -> None:
    source = _source()
    rows = [
        _item(source, "b1" * 20, "SIRO-9002", 25 * GIB, 0, title="+++ SIRO-9002 2160p"),
        _item(source, "b2" * 20, "SIRO-9002", 6 * GIB, 3, title="+++ SIRO-9002 1080p"),
        _item(source, "b3" * 20, "SIRO-9002", 4 * GIB, 30, title="+++ SIRO-9002 720p"),
    ]
    stats = _stats("b1" * 20, "b2" * 20, "b3" * 20)
    out = selector.recommend(rows, stats, threshold=2)
    assert len(out["items"]) == 3
    assert out["items"][0]["reasons"] and "oversize_confirmation_required" in out["items"][0]["reasons"]
    assert out["recommended_hash"] == "b2" * 20
    assert out["items"][1]["quality_label"].startswith("1080p")
    assert out["items"][2]["quality_label"].startswith("720p")


def test_higher_quality_beats_higher_seeders_when_both_healthy() -> None:
    source = _source()
    rows = [
        _item(source, "c1" * 20, "SIRO-9003", 8 * GIB, 0, title="+++ SIRO-9003 2160p"),
        _item(source, "c2" * 20, "SIRO-9003", 5 * GIB, 0, title="+++ SIRO-9003 1080p"),
    ]
    stats = {
        "c1" * 20: {"seeders": 2, "leechers": 0, "completed": 0},
        "c2" * 20: {"seeders": 99, "leechers": 0, "completed": 0},
    }
    out = selector.recommend(rows, stats, threshold=2)
    assert out["recommended_hash"] == "c1" * 20
    assert [r["infohash"] for r in out["items"]] == ["c1" * 20, "c2" * 20]


def test_higher_quality_unavailable_is_wait_candidate_not_auto_sent() -> None:
    source = _source()
    rows = [
        _item(source, "d1" * 20, "SIRO-9004", 8 * GIB, 0, title="+++ SIRO-9004 2160p"),
        _item(source, "d2" * 20, "SIRO-9004", 5 * GIB, 0, title="+++ SIRO-9004 1080p"),
    ]
    stats = {"d2" * 20: {"seeders": 5, "leechers": 0, "completed": 0}}
    out = selector.recommend(rows, stats, threshold=2)
    by_hash = {r["infohash"]: r for r in out["items"]}
    assert out["recommended_hash"] == "d2" * 20
    assert by_hash["d1" * 20]["sendable"] is False
    assert by_hash["d1" * 20]["availability"] == "unprobed"
    # 新策略：不再按清晰度等待；已实测可发送的 5GiB 版本胜出。
    assert by_hash["d1" * 20]["wait_candidate"] is False
    assert by_hash["d2" * 20]["sendable"] is True


def test_unknown_size_never_recommended_or_sent() -> None:
    source = _source()
    rows = [_item(source, "e1" * 20, "SIRO-9005", 0, 0, title="+++ SIRO-9005 2160p")]
    out = selector.recommend(rows, _stats("e1" * 20), threshold=1)
    item = out["items"][0]
    assert item["eligible"] is False and item["sendable"] is False
    assert "size_unknown" in item["reasons"]
    assert out["recommended_hash"] is None


def test_9gib_unknown_quality_ranks_behind_reliable_1080p() -> None:
    source = _source()
    rows = [
        _item(source, "f1" * 20, "SIRO-9006", 9 * GIB, 0, title="+++ SIRO-9006"),
        _item(source, "f2" * 20, "SIRO-9006", 3 * GIB, 0, title="+++ SIRO-9006 1080p"),
    ]
    out = selector.recommend(rows, _stats("f1" * 20, "f2" * 20), threshold=2)
    by_hash = {r["infohash"]: r for r in out["items"]}
    # 新策略：9GiB 且实测达标，即使清晰度未知也优先于 3GiB。
    assert out["recommended_hash"] == "f1" * 20
    assert by_hash["f1" * 20]["quality_tier"] == 0
    assert "quality_unknown" not in by_hash["f1" * 20]["reasons"]


def test_sample_and_unrelated_titles_are_excluded() -> None:
    source = _source()
    rows = [
        _item(source, "g1" * 20, "SIRO-9007", 3 * GIB, 0, title="+++ SIRO-9007 1080p sample"),
        _item(source, "g2" * 20, "SIRO-9007", 3 * GIB, 0, title="+++ SIRO-9007 1080p 合集 100部"),
    ]
    out = selector.recommend(rows, _stats("g1" * 20, "g2" * 20), threshold=1)
    by_hash = {r["infohash"]: r for r in out["items"]}
    assert "sample_or_trailer" in by_hash["g1" * 20]["reasons"]
    assert "unrelated_collection" in by_hash["g2" * 20]["reasons"]
    assert out["recommended_hash"] is None
