"""Browse aliases are read-only; exact send/deferred scopes never inherit them."""
from __future__ import annotations

import uuid

from app import db, deferred, identity, repo, selector, sources

GIB = 1024 ** 3


def _source() -> int:
    suffix = uuid.uuid4().hex
    return int(sources.save_source({
        "name": f"Alias scope {suffix}",
        "kind": "nyaa",
        "url": f"https://example.invalid/{suffix}/rss",
    })["id"])


def _hash() -> str:
    return uuid.uuid4().hex + "00000000"


def _item(infohash: str, code: str) -> dict:
    return {
        "infohash": infohash,
        "title": f"{code} Synthetic",
        "code": code,
        "code_key": code,
        "size_bytes": 8 * GIB,
        "seeders": 5,
        "leechers": 0,
        "completed": 0,
        "seeders_known": True,
        "magnet": f"magnet:?xt=urn:btih:{infohash}",
        "view_url": f"https://example.invalid/view/{infohash}",
    }


def test_exact_key_does_not_expand_verified_alias() -> None:
    sid = _source()
    h1, h2 = _hash(), _hash()
    tag = uuid.uuid4().hex[:6]
    raw = f"AS{tag}-679"
    norm = f"AS{tag}679"
    repo.upsert_items([_item(h1, raw), {**_item(h2, norm), "code_key": norm}], source_id=sid)

    resolved = identity.resolve_alias(norm)
    assert resolved["status"] == "verified"
    browse = selector.version_rows(norm, limit=100, source_id=sid, alias_keys=resolved["keys"])
    assert {r["infohash"] for r in browse} == {h1, h2}
    exact_norm = selector.version_rows(norm, limit=100, source_id=sid, exact_key=norm)
    assert {r["infohash"] for r in exact_norm} == {h2}
    exact_raw = selector.version_rows(raw, limit=100, source_id=sid, exact_key=raw)
    assert {r["infohash"] for r in exact_raw} == {h1}

    # Candidate resolution is exact-hash and exact-key: it must not borrow the
    # sibling alias row's evidence.
    assert selector.resolve_candidate(h1, sid)["ok"]
    assert selector.resolve_candidate(h2, sid)["ok"]
    pool_browse = deferred._work_candidate_pool(norm, [sid])
    assert {c["row"]["infohash"] for c in pool_browse} == {h1, h2}
    pool_norm = deferred._work_candidate_pool(norm, [sid], exact=True)
    assert {c["row"]["infohash"] for c in pool_norm} == {h2}
    pool_raw = deferred._work_candidate_pool(raw, [sid], exact=True)
    assert {c["row"]["infohash"] for c in pool_raw} == {h1}
    assert {c["row"]["code_key"] for c in pool_raw} == {raw}
    with db.session() as conn:
        stored = conn.execute(
            "SELECT source_code_key FROM source_items WHERE source_id=? AND infohash=?",
            (sid, h1),
        ).fetchone()
    assert stored["source_code_key"] == raw


def test_confirm_binds_exact_chosen_key(monkeypatch) -> None:
    import asyncio

    sid = _source()
    h1, h2 = _hash(), _hash()
    tag = uuid.uuid4().hex[:6]
    raw = f"CF{tag}-679"
    norm = selector.normalize_query(raw) or raw
    repo.upsert_items([
        _item(h1, raw) | {"size_bytes": 9 * GIB},
        {**_item(h2, norm), "size_bytes": 8 * GIB},
    ], source_id=sid)
    monkeypatch.setattr(selector, "live_stats", lambda rows: _async({
        str(r["infohash"]): {"seeders": 7, "leechers": 0, "completed": 0} for r in rows
    }))
    monkeypatch.setattr(deferred, "_enabled", lambda: True)
    monkeypatch.setattr(deferred, "LOOP_ALIVE", True)
    monkeypatch.setattr(deferred, "_min_seeders", lambda: 2)
    preview = asyncio.run(deferred.preview_work_codes([raw]))
    item = preview["items"][0]
    assert item["chosen"]["infohash"] == h1
    assert item["chosen"]["code_key"] == raw
    out = asyncio.run(deferred.confirm_work_codes(
        [{"code": raw, "preview_token": item["preview_token"]}], operator="tester", now=2000,
    ))
    assert out["ok_count"] == 1, out
    with db.session() as conn:
        row = dict(conn.execute(
            "SELECT * FROM deferred_downloads WHERE infohash=?", (f"wc:{norm}",)
        ).fetchone())
    assert row["auth_code_key"] == raw
    assert row["selected_hash"] == h1
    exact_pool = deferred._work_candidate_pool(row["auth_code_key"], [sid], exact=True)
    assert {c["row"]["infohash"] for c in exact_pool} == {h1}


async def _async(value):
    return value


def test_legacy_normalized_work_auth_binds_selected_hash_exact_key(monkeypatch) -> None:
    sid = _source()
    h1, h2 = _hash(), _hash()
    tag = uuid.uuid4().hex[:6]
    raw = f"LG{tag}-679"
    norm = selector.normalize_query(raw) or raw
    repo.upsert_items([_item(h1, raw), {**_item(h2, norm), "code_key": norm}], source_id=sid)
    # Legacy work_code rows stored the normalized key; the selected hash is the
    # proof that lets us recover its own exact raw key without opening aliases.
    row = {
        "infohash": f"wc:{norm}", "code_key": norm, "auth_code_key": norm,
        "selected_hash": h1, "scope": "work_code", "status": "authorized_waiting",
        "auth_kind": "explicit_work_code", "auth_policy_version": deferred.WORK_RULE_VERSION,
        "auth_sources_json": f"[{sid}]", "auth_savepath": "", "auth_category": "",
    }
    assert deferred._auth_code_key(row) == raw
    pool = deferred._work_candidate_pool(deferred._auth_code_key(row), [sid], exact=True)
    assert {c["row"]["infohash"] for c in pool} == {h1}
    # If the selected hash no longer exists, the legacy key is not widened to
    # the sibling alias group; only the stored normalized-key group remains.
    row["selected_hash"] = "f" * 40
    assert deferred._auth_code_key(row) == norm
    fallback = deferred._work_candidate_pool(norm, [sid], exact=True)
    assert {c["row"]["infohash"] for c in fallback} == {h2}


def test_resolve_many_matches_single_resolution_and_precomputes_norms() -> None:
    """Batch resolution must equal per-key resolution; it also normalizes each
    stored key once instead of re-normalizing every key for every requested row."""
    sid = _source()
    tag = uuid.uuid4().hex[:6]
    raw, norm = f"AS{tag}-679", f"AS{tag}679"
    repo.upsert_items(
        [_item(_hash(), raw), {**_item(_hash(), norm), "code_key": norm}],
        source_id=sid,
    )
    keys = [raw, norm, f"AS{tag}-999", "not a code"]
    batch = identity.resolve_many(keys)
    assert set(batch) == set(keys)
    for key in keys:
        single = identity.resolve_alias(key)
        assert batch[key]["status"] == single["status"]
        assert batch[key]["keys"] == single["keys"]
        assert batch[key]["canonical_key"] == single["canonical_key"]
    assert batch[raw]["status"] == "verified"
    assert set(batch[raw]["keys"]) == {raw, norm}

    with db.session() as conn:
        stored = len(identity._all_keys(conn))
    calls: list[str] = []
    real_norm = identity._norm

    def counting(value):
        calls.append(str(value))
        return real_norm(value)

    identity._norm = counting
    try:
        identity.resolve_many(keys)
    finally:
        identity._norm = real_norm
    # One normalization pass over stored keys, not one per (row x stored key).
    assert len(calls) <= stored + 8 * len(keys)
