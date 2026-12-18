import pathlib
from app import selector
from app.sites_javdb import _submit_rank_key

GIB = 1024**3
NOW = 1_800_000_000


def _row(h: str, size: int, title: str, tags: str = "", code: str = "POL-001") -> dict:
    return {
        "infohash": h * 40, "code": code, "code_key": code.replace("-", ""),
        "title": title, "version_tags": tags, "source_id": 1, "source_enabled": True,
        "evidence_source": "source", "evidence_rev": "r", "size_bytes": size,
        "seeders": 0, "leechers": 0, "completed": 0, "published_at": NOW,
    }


def _stats(mapping: dict[str, int]) -> dict:
    return {h * 40: {"seeders": n, "leechers": 0, "completed": 0, "checked_at": NOW} for h, n in mapping.items()}


def test_larger_size_beats_quality_and_seeders() -> None:
    rows = [_row("1", 9 * GIB, "POL-001"), _row("2", 3 * GIB, "POL-001 2160p 4K")]
    out = selector.recommend(rows, _stats({"1": 5, "2": 100}), threshold=2, now=NOW)
    assert out["recommended_hash"] == "1" * 40


def test_equal_size_more_seeders_then_hash_tiebreak() -> None:
    rows = [_row("3", 8 * GIB, "POL-001 1080p"), _row("4", 8 * GIB, "POL-001 4K")]
    out = selector.recommend(rows, _stats({"3": 5, "4": 10}), threshold=2, now=NOW)
    assert out["recommended_hash"] == "4" * 40
    out = selector.recommend(rows, _stats({"3": 10, "4": 10}), threshold=2, now=NOW)
    assert out["recommended_hash"] == "3" * 40


def test_quality_conflict_does_not_block_or_change_ranking() -> None:
    rows = [_row("5", 8 * GIB, "POL-001 2160p", "1080p"), _row("6", 6 * GIB, "POL-001 4K")]
    out = selector.recommend(rows, _stats({"5": 5, "6": 100}), threshold=2, now=NOW)
    assert out["recommended_hash"] == "5" * 40
    assert all("quality_conflict" not in r["reasons"] for r in out["items"])


def test_threshold_is_min_seeders_and_inactive_larger_loses() -> None:
    rows = [_row("7", 9 * GIB, "POL-001 4K"), _row("8", 6 * GIB, "POL-001 1080p")]
    out = selector.recommend(rows, _stats({"7": 2, "8": 3}), threshold=3, now=NOW)
    assert out["recommended_hash"] == "8" * 40


def test_size_boundaries_exclusive_upper_inclusive_lower() -> None:
    rows = [_row("9", 10 * GIB, "POL-001"), _row("a", 10 * GIB - 1, "POL-001"),
            _row("b", GIB - 1, "POL-001"), _row("c", GIB, "POL-001")]
    ev = {r["infohash"][0]: r for r in selector.evaluate(rows, _stats({"9": 9, "a": 9, "b": 9, "c": 9}), threshold=1, now=NOW)}
    assert not ev["9"]["eligible"] and ev["a"]["eligible"]
    assert not ev["b"]["eligible"] and ev["c"]["eligible"]


def test_javdb_submit_cap_keeps_largest_in_range() -> None:
    items = [{"size_bytes": (i + 1) * 100 * 1024**2, "quality_tier": 4 - (i % 4)} for i in range(45)]
    items += [{"size_bytes": 20 * GIB, "quality_tier": 4}, {"size_bytes": 9 * GIB, "quality_tier": 1}]
    kept = sorted(items, key=_submit_rank_key, reverse=True)[:40]
    sizes = [it["size_bytes"] for it in kept]
    assert 20 * GIB not in sizes
    assert max(sizes) == 9 * 1024**3
    assert len(kept) == 40


def _cand(i: int, size: int, seeders: int = 1, static_ok: bool = True) -> dict:
    return {"infohash": f"{i:040x}", "source_id": 1, "static_ok": static_ok,
            "row": {"size_bytes": size, "seeders": seeders, "quality_label": "4K" if i % 2 else "720p"}}


def test_pool_selects_largest_24_unique_hashes_without_quality_quota() -> None:
    from app import smart
    cands = [_cand(i, (1000 - i) * 1024 * 1024, seeders=i) for i in range(30)]
    # 同 hash 多来源只保留一个最佳来源
    dup = _cand(0, 900 * 1024 * 1024, seeders=999)
    dup["source_id"] = 2
    pool, eligible, all_hashes, truncated = smart._select_pool(cands + [dup])
    hashes = {c["infohash"] for c in pool}
    assert len(hashes) == 24 and truncated
    assert {f"{i:040x}" for i in range(24)} == hashes
    assert len(eligible) == 30 and len(all_hashes) == 30


def test_pool_ignores_quality_tier_entirely() -> None:
    from app import smart
    cands = [_cand(0, 9 * GIB), _cand(1, 8 * GIB), _cand(2, 7 * GIB)]
    for i, c in enumerate(cands):
        c["row"]["quality_label"] = ["2160p", "1080p", "未知"][i]
    pool, *_ = smart._select_pool(cands)
    assert {c["infohash"] for c in pool} == {c["infohash"] for c in cands}


def test_lower_threshold_uses_min_seeders_configuration() -> None:
    rows = [_row("d", 8 * GIB, "POL-001"), _row("e", 6 * GIB, "POL-001")]
    out = selector.recommend(rows, _stats({"d": 1, "e": 2}), threshold=1, now=NOW)
    assert out["recommended_hash"] == "d" * 40
    out = selector.recommend(rows, _stats({"d": 1, "e": 2}), threshold=2, now=NOW)
    assert out["recommended_hash"] == "e" * 40


def test_real_size_conflict_excluded_but_quality_conflict_allowed() -> None:
    base = _row("f", 8 * GIB, "POL-001 2160p", "1080p")
    conflict = {**base, "infohash": "1" * 40, "size_conflict": 1}
    rows = [base, conflict]
    ev = {r["infohash"][0]: r for r in selector.evaluate(rows, _stats({"f": 5, "1": 5}), threshold=1, now=NOW)}
    assert ev["f"]["eligible"] and "quality_conflict" not in ev["f"]["reasons"]
    assert not ev["1"]["eligible"] and "size_conflict" in ev["1"]["reasons"]
