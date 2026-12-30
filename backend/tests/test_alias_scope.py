"""Browse aliases are read-only; exact send/deferred scopes never inherit them."""
from __future__ import annotations

import asyncio
import uuid
from collections import OrderedDict
from weakref import WeakKeyDictionary

import httpx
import pytest

from app import config, db, deferred, identity, repo, selector, settings_store, sources
from app.api import codes as codes_api

GIB = 1024 ** 3


@pytest.fixture(autouse=True)
def _isolated_aliases(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "aliases.db")
    monkeypatch.setattr(deferred, "_PROBE_CACHE", {})
    monkeypatch.setattr(deferred, "_PREVIEWS", {})
    monkeypatch.setattr(codes_api, "_LIVE_CACHE", OrderedDict())
    monkeypatch.setattr(codes_api, "_LIVE_INFLIGHT", {})
    monkeypatch.setattr(codes_api, "_LIVE_SEMAPHORES", WeakKeyDictionary())
    db.init_db()
    settings_store.set_many({"auth.enabled": False})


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


@pytest.mark.parametrize("raw", ["ASCOPE-679", "AS123456-679"])
def test_exact_key_does_not_expand_verified_alias(raw: str) -> None:
    sid = _source()
    h1, h2 = _hash(), _hash()
    norm = raw.replace("-", "")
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


@pytest.mark.parametrize("raw", ["CFTEST-679", "110726-679-CF", "CF110726-679", "CF123456-679", "EX877885-123"])
def test_confirm_binds_exact_chosen_key(monkeypatch, raw: str) -> None:
    sid = _source()
    h1, h2 = "e" * 40, "a" * 40
    norm = selector.normalize_query(raw)
    assert norm and norm != raw
    repo.upsert_items([
        _item(h1, raw) | {"size_bytes": 9 * GIB},
        {**_item(h2, norm), "size_bytes": 8 * GIB},
    ], source_id=sid)
    assert identity.resolve_alias(norm)["status"] == "verified"
    monkeypatch.setattr(selector, "live_stats", lambda rows: _async({
        str(r["infohash"]): {"seeders": 7, "leechers": 0, "completed": 0} for r in rows
    }))
    monkeypatch.setattr(deferred, "_enabled", lambda: True)
    monkeypatch.setattr(deferred, "LOOP_ALIVE", True)
    monkeypatch.setattr(deferred, "_min_seeders", lambda: 2)
    preview = asyncio.run(deferred.preview_work_codes([raw]))
    item = preview["items"][0]
    assert item["probed"] == 2
    assert {c["source_id"] for c in item["candidates"]} == {sid}
    assert {(c["infohash"], c["code_key"]) for c in item["candidates"] if c["sendable"]} == {
        (h1, raw), (h2, norm),
    }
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
    assert row["selected_source_id"] == sid
    exact_pool = deferred._work_candidate_pool(row["auth_code_key"], [sid], exact=True)
    assert {c["row"]["infohash"] for c in exact_pool} == {h1}
    assert row["selected_rev"] == exact_pool[0]["evidence_rev"]
    if raw == "EX877885-123":
        assert not _hashes("877885123", sid)
        assert {c["row"]["infohash"] for c in deferred._work_candidate_pool(norm, [sid], exact=True)} == {h2}


async def _async(value):
    return value


def _hashes(key: str, sid: int) -> set[str]:
    return {c["row"]["infohash"] for c in deferred._work_candidate_pool(key, [sid])}


@pytest.mark.parametrize("title", ["[HD] ex877885-123 Synthetic", "Synthetic"])
def test_source_display_alone_matches_preview(monkeypatch, title: str) -> None:
    sid, h = _source(), _hash()
    repo.upsert_items([_item(h, "EX877885-123") | {"title": title}], source_id=sid)
    monkeypatch.setattr(selector, "live_stats", lambda rows: _async({h: {"seeders": 7}}))
    preview = asyncio.run(deferred.preview_work_codes(["EX877885-123", "EX877885123", "877885123"]))
    for item in preview["items"][:2]:
        assert item["chosen"]["infohash"] == h
        assert item["chosen"]["code_key"] == "EX877885-123"
    assert preview["items"][2]["candidates"] == []


def test_date_and_prefixes_do_not_share_versions(monkeypatch) -> None:
    sid = _source()
    codes = ["EX121626-001", "ZZ121626-001", "121626-001", "121626-001-CARIB", "121626_001-1PON"]
    hashes = [_hash() for _ in codes]
    repo.upsert_items([_item(h, code) for h, code in zip(hashes, codes)], source_id=sid)
    monkeypatch.setattr(selector, "live_stats", lambda rows: _async({
        r["infohash"]: {"seeders": 7} for r in rows
    }))
    queries = [code.replace("-", "").replace("_", "") for code in codes]
    preview = asyncio.run(deferred.preview_work_codes(queries))
    assert [[c["infohash"] for c in item["candidates"]] for item in preview["items"]] == [
        [h] for h in hashes
    ]
    batch = repo.versions_for_codes(queries, source_id=sid)
    for key, h in zip(queries, hashes):
        assert [r["infohash"] for r in batch[key]] == [h]


def test_date_suffix_cannot_borrow_another_source_prefix() -> None:
    sid, other, h = _source(), _source(), _hash()
    repo.upsert_items([_item(h, "EX121626-001")], source_id=sid)
    repo.upsert_items([_item(h, "ZZ121626-001")], source_id=other)
    assert _hashes("EX121626001", sid) == {h}
    assert _hashes("ZZ121626001", other) == {h}
    assert not _hashes("EX121626001", other)
    assert not _hashes("ZZ121626001", sid)
    assert not _hashes("121626001", sid) and not _hashes("121626001", other)


@pytest.mark.parametrize("title", ["ZZ121626-001", "XEX121626-001", "EX121626-001A",
                                   "EX121626-001 ZZ121626-001", "OTHER-456"])
def test_conflicting_source_token_never_proves_prefix(title: str) -> None:
    sid, h = _source(), _hash()
    repo.upsert_items([_item(h, "EX121626-001") | {"title": title}], source_id=sid)
    assert not _hashes("EX121626001", sid)
    assert not _hashes("121626001", sid)
    if title == "OTHER-456":
        assert _hashes("OTHER456", sid) == {h}


def test_untrusted_and_ambiguous_date_aliases_do_not_expand() -> None:
    sid, h = _source(), _hash()
    repo.upsert_items([_item(h, "EX877885-123"), _item(_hash(), "OTHER-456") | {
        "code_key": "EX877885123",
    }], source_id=sid)
    assert identity.resolve_alias("EX877885123")["status"] == "ambiguous"
    assert not _hashes("EX877885123", sid)
    assert not repo.versions("EX877885123", source_id=sid)
    assert not repo.versions_for_codes(["EX877885123"], source_id=sid)["EX877885123"]
    assert _hashes("EX877885-123", sid) == {h}
    with db.session() as conn:
        conn.execute("UPDATE source_items SET source_code_state='legacy_global' WHERE infohash=?", (h,))
    assert not _hashes("EX877885-123", sid)
    assert not _hashes("877885123", sid)


def test_source_date_evidence_survives_first_and_second_init() -> None:
    sid = _source()
    compact, lost, copy, version, date, display = [_hash() for _ in range(6)]
    raw = "EX877885-123"
    repo.upsert_items([
        _item(compact, "EX877885123") | {"title": raw + " Synthetic"},
        _item(lost, "877885123") | {"title": raw + " Synthetic"},
        _item(copy, raw) | {"title": "ZZ877885-123 Synthetic"},
        _item(version, raw) | {"title": "AAA-111", "version_title_raw": "BBB-222"},
        _item(date, raw) | {"title": "877885-123-1080P"},
        _item(display, raw) | {"title": "AAA-111", "version_title_raw": raw},
    ], source_id=sid)
    with db.session() as conn:
        conn.execute("UPDATE source_items SET source_code_state='unverified' WHERE infohash=?", (copy,))
    for phase in range(3):
        if phase:
            db.init_db()
        with db.session() as conn:
            stored = dict(conn.execute("SELECT infohash, source_code_key FROM source_items WHERE source_id=?", (sid,)))
        assert (stored[compact], stored[lost], stored[copy], stored[display]) == ("EX877885123", "877885123", raw, raw)
        assert selector.resolve_candidate(compact, sid)["code_key"] == "EX877885123"
        assert selector.resolve_candidate(version, sid)["code_key"] == "BBB-222"
        assert selector.resolve_candidate(date, sid)["code_key"] == "877885-123"
        assert selector.resolve_candidate(display, sid)["code_key"] == raw
        assert _hashes("877885123", sid) == {date}
        for h in (lost, copy):
            assert selector.resolve_candidate(h, sid)["error_code"] == "source_mismatch"
        assert {r["infohash"] for r in selector.version_rows(raw, source_id=sid, exact_key=raw)} == {display}


def test_source_live_display_and_date_have_separate_cache_keys(monkeypatch) -> None:
    sid, h1, h2 = _source(), _hash(), _hash()
    repo.upsert_items([_item(h1, "EX121626-001"), _item(h2, "121626-001")], source_id=sid)
    monkeypatch.setattr(selector, "live_stats", lambda rows: _async({
        r["infohash"]: {"seeders": 7} for r in rows
    }))
    for key, expected in [("EX121626-001", h1), ("121626-001", h2), ("EX121626001", h1)]:
        result = asyncio.run(codes_api.code_live(key, source_id=sid))
        assert [r["infohash"] for r in result["items"]] == [expected]


@pytest.mark.parametrize("kind", ["single", "mixed", "verified", "ambiguous"])
def test_source_code_filter_and_count_use_full_identity(kind, monkeypatch):
    from app.main import app

    sid = _source()
    raw, compact, date, zz = "EX121626-001", "EX121626001", "121626-001", "ZZ121626-001"
    h1, h2, h3 = _hash(), _hash(), _hash()
    records = [_item(h1, raw)]
    cases = {raw: {h1}, compact: {h1}}
    if kind == "mixed":
        records += [_item(h2, date), _item(h3, zz)]
        cases.update({date: {h2}, "121626001": {h2}, zz: {h3}, "ZZ121626001": {h3}})
    elif kind in ("verified", "ambiguous"):
        second = _item(h2, compact)
        if kind == "ambiguous":
            second["title"] = "Synthetic"
            cases[compact] = {h2}
        else:
            cases = {raw: {h1, h2}, compact: {h1, h2}}
        records.append(second)
    repo.upsert_items(records, source_id=sid)
    assert identity.resolve_alias(compact)["status"] == (kind if kind in ("verified", "ambiguous") else "unresolved")

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://memory.invalid") as client:
            for fts in (True, False):
                monkeypatch.setattr(db, "FTS_ENABLED", fts)
                for code, expected in cases.items():
                    kwargs = dict(source_id=sid, all_versions=True, code=code)
                    rows, total = repo.list_torrents(**kwargs)
                    assert {row["infohash"] for row in rows} == expected
                    assert total == len(expected)
                    assert repo.list_torrents(**kwargs, count_only=True) == ([], total)
                    result = await client.get("/api/feed", params=kwargs)
                    assert result.status_code == 200
                    assert {row["infohash"] for row in result.json()["items"]} == expected

    asyncio.run(run())


@pytest.mark.parametrize("valid_compact", [False, True])
def test_ambiguous_versions_and_preview_keep_requested_display(valid_compact, monkeypatch):
    from app.main import app

    sid, h1, h2 = _source(), _hash(), _hash()
    raw, compact = "EX121626-001", "EX121626001"
    sibling = (_item(h2, compact) | {"title": "Synthetic"} if valid_compact else
               _item(h2, "OTHER-456") | {"code_key": compact})
    repo.upsert_items([_item(h1, raw), sibling], source_id=sid)
    assert identity.resolve_alias(compact)["status"] == "ambiguous"
    monkeypatch.setattr(selector, "live_stats", lambda rows: _async({r["infohash"]: {"seeders": 7} for r in rows}))

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://memory.invalid") as client:
            for key, expected in ((raw, {h1}), (compact, {h2} if valid_compact else set())):
                assert {r["infohash"] for r in repo.versions(key, source_id=sid, alias_keys=[key])} == expected
                assert {r["infohash"] for r in selector.version_rows(key, source_id=sid)} == expected
                assert {r["infohash"] for r in repo.versions_for_codes([raw, compact], source_id=sid)[key]} == expected
                result = await client.get(f"/api/codes/{key}", params={"source_id": sid})
                assert result.status_code == (200 if expected else 404)
                if expected:
                    assert {r["infohash"] for r in result.json()["all_items"]} == expected
                    assert {r["infohash"] for r in result.json()["items"]} == expected
                live = await client.get(f"/api/codes/{key}/live", params={"source_id": sid})
                assert live.status_code == 200
                assert live.json()["identity"]["status"] == "ambiguous"
                assert {r["infohash"] for r in live.json()["items"]} == expected
                item = (await deferred.preview_work_codes([key]))["items"][0]
                assert item["code_key"] == compact
                assert {r["infohash"] for r in item["candidates"]} == expected

    asyncio.run(run())


def test_live_scope_changes_do_not_reuse_cache_or_inflight(monkeypatch):
    from app.main import app

    sid, other = _source(), _source()
    h1, h2, hd, hz, ho, conflict = [_hash() for _ in range(6)]
    raw, compact, date, zz = "EX121626-001", "EX121626001", "121626-001", "ZZ121626-001"
    repo.upsert_items([_item(h1, raw), _item(hd, date), _item(hz, zz)], source_id=sid)
    repo.upsert_items([_item(ho, raw)], source_id=other)
    batches = []
    block = None

    async def stats(rows):
        hashes = {r["infohash"] for r in rows}
        batches.append(hashes)
        if block is not None and hashes == {h1} and not block[0].is_set():
            block[0].set()
            await block[1].wait()
        await asyncio.sleep(0)
        return {h: {"seeders": 7} for h in hashes}

    monkeypatch.setattr(selector, "live_stats", stats)

    async def run():
        nonlocal block
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://memory.invalid") as client:
            async def live(code, source=sid, refresh=0):
                r = await client.get(f"/api/codes/{code}/live", params={"source_id": source, "refresh": refresh})
                assert r.status_code == 200
                payload = r.json()
                return {row["infohash"] for row in payload["items"]}, payload["identity"]["status"], payload["cached"]

            grouped = await asyncio.gather(live(raw), live(compact.lower()), live(date), live(zz), live(raw, other))
            assert [v[0] for v in grouped] == [{h1}, {h1}, {hd}, {hz}, {ho}]
            assert len(batches) == 4
            assert await live(compact) == ({h1}, "unresolved", True)

            block = asyncio.Event(), asyncio.Event()
            old = asyncio.create_task(live(raw, refresh=1))
            await asyncio.wait_for(block[0].wait(), timeout=10)
            repo.upsert_items([_item(conflict, "OTHER-456") | {"code_key": compact}], source_id=sid)
            assert await live(compact) == (set(), "ambiguous", False)
            assert await live(compact.lower()) == (set(), "ambiguous", True)
            assert await live(raw) == ({h1}, "ambiguous", False)
            assert await live(compact, refresh=1) == (set(), "ambiguous", False)
            block[1].set()
            assert await old == ({h1}, "unresolved", False)

            # Both variants now have own evidence, but alias verification still
            # fails until the compact relation's own title corroborates the key.
            with db.session() as conn:
                conn.execute("DELETE FROM source_items WHERE infohash=?", (conflict,))
                conn.execute("DELETE FROM torrents WHERE infohash=?", (conflict,))
            assert await live(compact) == ({h1}, "unresolved", False)
            assert await live(raw) == ({h1}, "unresolved", True)
            repo.upsert_items([_item(h2, compact) | {"title": "Synthetic"}], source_id=sid)
            assert await live(compact) == ({h2}, "ambiguous", False)
            assert await live(raw) == ({h1}, "ambiguous", False)
            distinct = await asyncio.gather(live(raw, refresh=1), live(compact, refresh=1), live(raw.lower(), refresh=1))
            assert distinct == [({h1}, "ambiguous", False), ({h2}, "ambiguous", False), ({h1}, "ambiguous", False)]
            assert batches[-2:] == [{h1}, {h2}]
            with db.session() as conn:
                conn.execute("UPDATE torrents SET title=? WHERE infohash=?", (compact + " Synthetic", h2))
            assert await live(raw) == ({h1, h2}, "verified", False)
            assert await live(compact) == ({h1, h2}, "verified", True)
            with db.session() as conn:
                conn.execute("UPDATE torrents SET title='Synthetic' WHERE infohash=?", (h2,))
            assert await live(compact) == ({h2}, "ambiguous", False)
            assert await live(raw) == ({h1}, "ambiguous", False)
            assert await live(compact) == ({h2}, "ambiguous", True)

    asyncio.run(run())


def test_prefixed_alias_lookup_matches_batch_without_global_scan(monkeypatch):
    sid = _source()
    keys = ["EX877885123", "ex877885-123", "E_X877885123", "-EX877885123", "\u3000EX877885123",
            "FC25009781", "FC2-PPV-5009781"]
    repo.upsert_items([_item(_hash(), key) for key in keys], source_id=sid)
    expected = identity.resolve_many(keys)
    assert expected[keys[0]]["evidence"]["candidates"] == 5
    assert expected[keys[-1]]["evidence"]["candidates"] == 2
    monkeypatch.setattr(identity, "_all_keys", lambda conn: pytest.fail("unexpected global scan"))
    for key in keys:
        assert identity.resolve_alias(key) == expected[key]


@pytest.mark.parametrize("alias", [
    "-EX121626-001", "EX-121626-001", "_eX121626_001", "e_X-121626_001",
    "EX121626001", "-ex121626001", "EX 121626-001", "EX-121-626-001",
])
def test_cross_source_alias_never_adds_date_to_browse(alias, monkeypatch):
    from app.main import app

    sid, other = _source(), _source()
    raw, compact, date = "EX121626-001", "EX121626001", "121626-001"
    h, hd, hz, near, sibling = [f"{n:040x}" for n in range(1, 6)]
    repo.upsert_items([_item(h, raw), _item(hd, date), _item(hz, "ZZ121626-001"),
                       _item(near, "EX121626-00")], source_id=sid)
    monkeypatch.setattr(selector, "live_stats", lambda rows: _async({r["infohash"]: {"seeders": 7} for r in rows}))

    def hashes(rows):
        return sorted(row["infohash"] for row in rows)

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://memory.invalid") as client:
            for added in (False, True):
                if added:
                    repo.upsert_items([_item(sibling, alias)], source_id=other)
                group = identity.resolve_alias(compact)
                assert group["status"] == ("verified" if added else "unresolved")
                assert set(group["keys"]) == ({raw, alias} if added else {raw})
                assert repo._normalize_code_key_list(group["keys"]) == [compact]
                cases = {compact: h, raw: h, alias: h, date: hd, "121626001": hd,
                         "ZZ121626001": hz, "ex12162600": near}
                batch = repo.versions_for_codes(list(cases), source_id=sid)
                for key, expected in cases.items():
                    assert hashes(batch[key]) == [expected]
                    assert hashes(repo.versions(key, source_id=sid)) == [expected]
                for key in dict.fromkeys((compact, alias, date)):
                    expected = cases[key]
                    for fts in (True, False):
                        monkeypatch.setattr(db, "FTS_ENABLED", fts)
                        args = dict(code=key, source_id=sid, all_versions=True)
                        rows, total = repo.list_torrents(**args)
                        assert (hashes(rows), total) == ([expected], 1)
                        assert repo.list_torrents(**args, count_only=True) == ([], 1)
                        feed = await client.get("/api/feed", params=args)
                        assert feed.status_code == 200
                        assert (hashes(feed.json()["items"]), feed.json()["total"]) == ([expected], 1)
                    response = await client.get(f"/api/codes/{key}", params={"source_id": sid})
                    assert response.status_code == 200
                    assert hashes(response.json()["items"]) == hashes(response.json()["all_items"]) == [expected]
                    live = await client.get(f"/api/codes/{key}/live", params={"source_id": sid})
                    assert live.status_code == 200
                    assert hashes(live.json()["items"]) == [expected]
                    preview = await client.post("/api/deferred/work/preview", json={"codes": [key]})
                    assert preview.status_code == 200
                    candidates = preview.json()["items"][0]["candidates"]
                    # Preview includes all enabled sources; compare each source separately.
                    assert hashes(c for c in candidates if c["source_id"] == sid) == [expected]
                    assert hashes(c for c in candidates if c["source_id"] == other) == (
                        [sibling] if added and expected == h else [])
                assert hashes(repo.versions(compact, source_id=other)) == ([sibling] if added else [])
                assert not repo.versions(date, source_id=other)
                assert not selector.version_rows(alias, source_id=sid, exact_key=alias)
                assert hashes(selector.version_rows(alias, source_id=other, exact_key=alias)) == (
                    [sibling] if added else [])

    asyncio.run(run())


def test_separated_alias_title_evidence_and_studios_survive_reinit():
    sid = _source()
    keys = ["-EX121626-001", "EX_121626_001", "121626-001", "121626-001-carib",
            "121626_001-1PON", "START-679", "ZZ121626-001"]
    hashes = [f"{n:040x}" for n in range(len(keys))]
    repo.upsert_items([_item(h, key) | {"site_release_at": 1700000000 + i}
                       for i, (h, key) in enumerate(zip(hashes, keys))], source_id=sid)
    for phase in range(3):
        if phase:
            db.init_db()
        for i, key in enumerate(keys):
            rows = repo.versions(key, source_id=sid)
            expected = hashes[:2] if i < 2 else [hashes[i]]
            assert sorted(r["infohash"] for r in rows) == expected
            assert {r["work_release_at"] for r in rows} == {1700000000 + max(1, i)}
            assert [r["infohash"] for r in selector.version_rows(key, source_id=sid, exact_key=key)] == [hashes[i]]
        for bad in ("-EX121626-001A", "ex-121626_002", "EX-1216-26-0010", "EX.121626-001", "!121626-001"):
            assert not repo.versions(bad, source_id=sid)
        assert not db.source_identity_value("121626001", None, "-EX121626-001", source_code_state="source")
        assert not db.source_identity_value(keys[0], None, "ZZ-121626-001", source_code_state="source")
        assert not db.source_identity_value(keys[0], None, keys[0], source_code_state="legacy_global")
        assert db.source_identity_value("EX121626001", None, "EX-12--1626001", source_code_state="source") == "EX121626001"


def test_spaced_title_needs_independent_source_key_provenance():
    sid = _source()
    compact = "EX121626001"
    title = "[HD] ex 121626-001 Synthetic"
    h = _hash()
    repo.upsert_items([_item(h, compact) | {"title": title}], source_id=sid)
    for state, expected in (("source", compact), ("legacy_global", ""), ("unverified", "")):
        with db.session() as conn:
            conn.execute("UPDATE source_items SET source_code_state=? WHERE infohash=?", (state, h))
        db.init_db()
        assert db.source_identity_value(compact, None, title, source_code_state=state) == expected
        assert [r["infohash"] for r in repo.versions(compact, source_id=sid)] == ([h] if expected else [])
        assert not repo.versions("121626001", source_id=sid)


def test_date_studio_and_quality_tokens_are_complete():
    from app import evidence, numbering

    for serial in ("01", "001"):
        for sep in ("-", "_", "_-", "--"):
            for studio in ("", "carib", "1PoN", "CF", "4KX", "123ABC"):
                display = f"121626-{serial}" + ("-" + studio.upper() if studio else "")
                key = display.replace("-", "")
                for tag in (*evidence.RES_TOKENS, *evidence.GENERIC_TOKENS, "1080I", "8K", "HEVC"):
                    for fields in ((studio, tag), (tag.upper(), studio, "x265"), (studio.upper(), tag.upper())):
                        token = sep.join(x for x in ("121626", serial, *fields) if x)
                        title = f"[HD] {token} Synthetic"
                        assert numbering.parse_code(title) == (display, key), title
                        for raw in (display, key, display.lower().replace("-", "_")):
                            args = (raw, title, "Synthetic")
                            assert db.source_identity_value(*args, source_code_state="source") == key, args
                            assert db.source_display_value(*args, source_code_state="source") == raw, args
    assert evidence.compute_quality("121626-001-4k Synthetic")["tier"] == 4
    assert numbering.parse_code("CARIB-1080") == ("CARIB-1080", "CARIB1080")
    assert numbering.normalize_query("121626-001-4K") == "1216260014K"


def test_date_secondary_quality_fields_are_whole_tokens():
    from itertools import permutations
    from app import evidence, numbering

    for tag in ("hdr", "HDR10", "hdr10+", "Dolby Vision", "dolbyvision", "DV", "HEVC",
                "H.265", "h265", "X265", "av1", "x264", "H.264", "H264", "AVC",
                "中字", "字幕", "subtitle", "sub"):
        assert evidence.compute_quality(tag)["secondary"] > 0
        assert numbering.is_date_tag(tag)
        assert numbering.parse_code(f"121626-001-{tag.upper()}-2160P-HEVC") == ("121626-001", "121626001")
        for sep in ("-", "_", "--", "_-"):
            for key in ("121626-001", "121626-001-CARIB", "121626-001-1PON", "EX121626-001", "ZZ121626-001"):
                day, serial, *studio = key.split("-")
                fields = (*studio, tag, "1080P")
                for parts in [(*studio, tag), *permutations(fields)]:
                    title = sep.join((day, serial, *parts))
                    norm = key.replace("-", "")
                    if key[0].isdigit():
                        assert numbering.parse_code(title) == (key, norm), title
                    assert db.source_identity_value(key, title, None, source_code_state="source") == norm, title
                    assert db.source_display_value(key, title, None, source_code_state="source") == key, title
    for studio in ("HDRX", "AV12", "DVX", "SUB1", "4KX"):
        key = "121626-001-" + studio
        assert numbering.parse_code(key + "-hdr-4k") == (key, key.replace("-", ""))
        assert not numbering.parse_code(key + "-HDR-CARIB-4K")


def test_date_tail_distinguishes_punctuation_from_an_incomplete_field():
    from app.numbering import parse_code

    date, carib = "121626-001", "121626-001-CARIB"
    norm = "121626001CARIB"
    for title in (
        f"[{carib}-4K-HDR10+] Synthetic", f"{carib}-H.265, Synthetic",
        f"{carib}-4K：Synthetic", f"{carib}... Synthetic", f"{carib}.",
    ):
        assert parse_code(title) == (carib, norm), title
        assert db.source_identity_value(carib, title, None, source_code_state="source") == norm, title

    for suffix in ("-4K-HDR10+X", "-4K-HDR10++", "-4K-HDR10+-1PON", "-4K-HDRX-1PON",
                   "-4K-HDR10+X-1PON", "-4K+X", "-4K@X", "-4K-H.265X", "-4K-H.265-UNKNOWN"):
        title = carib + suffix
        assert parse_code(title) is None, title
        assert db.source_identity_value(carib, title, None, source_code_state="source") == "", title
    assert parse_code(date + "+X") is None
    assert db.source_identity_value(date, date + "+X", None, source_code_state="source") == ""

    for key, title in (
        (carib, date + " CARIB-4K-HDR10+X-1PON"),
        (carib, "121626001-CARIB-4K-HDR10+X-1PON"),
        ("EX" + date, "EX" + date + "-4K-HDR10+X-1PON"),
    ):
        assert db.source_identity_value(key, title, None, source_code_state="source") == "", title


def test_repeated_date_checks_complete_normalized_fields():
    from app.numbering import parse_code

    date = "121626-001"
    for key in (date, date + "-CARIB"):
        norm = key.replace("-", "")
        for tag in ("H.265", "Dolby Vision", "HDR10+", "字幕"):
            tagged = key + "-" + tag
            for title in (f"{tagged} {key}", f"[{key}] [{tagged}]", f"{tagged} {tagged}"):
                assert parse_code(title) == (key, norm), title
                assert db.source_identity_value(key, title, None, source_code_state="source") == norm, title
        for tail in (f"{date}-1PON-H.265", f"{key}-4K-HDR10+X-1PON", f"{key}-4K-HDR10++"):
            title = f"{key} {tail}"
            assert db.source_identity_value(key, title, None, source_code_state="source") == "", title


@pytest.mark.parametrize("suffix,accepted", [
    ("-4K-HDR10+X-1PON", False),
    ("-4K-HDR10+", True),
])
def test_hdr10_plus_selection_across_restarts(monkeypatch, suffix, accepted):
    _check_date_title_selection(monkeypatch, "121626-001-CARIB", suffix, accepted)


@pytest.mark.parametrize("key,suffix", [
    ("121626-001-CARIB", "作品タイトル"),
    ("121626-001", "作品タイトル"),
    ("EX121626-001", "作品タイトル"),
    ("121626-001-CARIB", " 作品タイトル"),
    ("121626-001-CARIB", "：中文作品"),
    ("121626-001-CARIB", "-4K-HDR10+中文作品"),
])
def test_cjk_date_title_selection_across_restarts(monkeypatch, key, suffix):
    _check_date_title_selection(monkeypatch, key, suffix, True)


def test_cjk_date_title_boundary_preserves_field_validation():
    from app.numbering import parse_code

    date, carib = "121626-001", "121626-001-CARIB"
    for title in (carib + "タイトル", carib + "中文作品", carib + "-H.265作品タイトル",
                  carib + "-Dolby Vision影片", carib + "作品 " + carib + "タイトル", carib + "Épisode"):
        assert parse_code(title) == (carib, "121626001CARIB"), title
        assert db.source_identity_value(carib, title, None, source_code_state="source") == "121626001CARIB", title
    for title in (date + " CARIB-1080P作品", "121626001-CARIB-1080P影片"):
        assert db.source_identity_value(carib, title, None, source_code_state="source") == "121626001CARIB", title
    assert db.source_identity_value(date, date + "-HDR10X作品", None, source_code_state="source") == ""
    for suffix in ("1PON作品", "-HDR10X作品", "-HDR10++作品", "-HDR10+X-1PON作品", "-4K+X作品",
                   "-4K@作品", "-H.265X作品", "-4K.作品", "-4K-UNKNOWN作品", "-4K-未知-1PON", "Ｘ作品"):
        title = carib + suffix
        assert parse_code(title) is None, title
        assert db.source_identity_value(carib, title, None, source_code_state="source") == "", title
    for suffix in ("A作品", "+作品", "@作品", ".作品", "-4K-HDR10+X-1PON作品"):
        key = "EX" + date
        assert db.source_identity_value(key, key + suffix, None, source_code_state="source") == "", suffix


def _check_date_title_selection(monkeypatch, key, suffix, accepted):
    from app.main import app

    sid, h = _source(), _hash()
    want = [h] if accepted else []
    repo.upsert_items([_item(h, key) | {"title": key + suffix}], source_id=sid)
    monkeypatch.setattr(selector, "live_stats", lambda rows: _async({r["infohash"]: {"seeders": 7} for r in rows}))

    def ids(rows):
        return [r["infohash"] for r in rows]

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://memory.invalid") as client:
            for phase in range(3):
                if phase:
                    db.init_db()
                with db.session() as conn:
                    row = conn.execute(
                        f"SELECT si.source_code_key, si.source_code_state, {db.source_identity_sql()}, "
                        f"{db.source_display_sql()} FROM source_items si JOIN torrents t USING(infohash)"
                    ).fetchone()
                state, ident, display = ("own", key.replace("-", ""), key) if accepted else ("source", None, None)
                assert tuple(row) == (key, state, ident, display)
                for fts in (True, False):
                    monkeypatch.setattr(db, "FTS_ENABLED", fts)
                    args = dict(source_id=sid, all_versions=True, code=key)
                    feed = await client.get("/api/feed", params=args)
                    assert feed.status_code == 200
                    assert (ids(feed.json()["items"]), feed.json()["total"]) == (want, len(want))
                    assert repo.list_torrents(**args, count_only=True) == ([], len(want))
                versions = await client.get(f"/api/codes/{key}", params={"source_id": sid})
                assert versions.status_code == (200 if accepted else 404)
                assert ids(versions.json().get("items", [])) == ids(versions.json().get("all_items", [])) == want
                assert ids(repo.versions_for_codes([key], source_id=sid)[key]) == want
                assert ids(selector.version_rows(key, source_id=sid, exact_key=key)) == want
                live = await client.get(f"/api/codes/{key}/live", params={"source_id": sid, "refresh": 1})
                assert live.status_code == 200 and ids(live.json()["items"]) == want
                preview = await client.post("/api/deferred/work/preview", json={"codes": [key]})
                assert preview.status_code == 200
                item = preview.json()["items"][0]
                assert ids(item["candidates"]) == want and ids([item["chosen"]] if item["chosen"] else []) == want
                resolved = selector.resolve_candidate(h, sid)
                assert resolved["ok"] == accepted
                if not accepted:
                    assert resolved["error_code"] == "source_mismatch"
                pool = deferred._work_candidate_pool(key, [sid], exact=True)
                assert ids(c["row"] for c in pool) == want

    asyncio.run(run())


def test_conflicting_date_studio_never_repairs_or_authorizes_a_guess():
    sid = _source()
    date, carib = "121626-001", "121626-001-CARIB"
    cases = [
        (date, date + "-carib-1080p"), (date + "-4K", date + "-4k"),
        ("CARIB-1080", carib + "-1080P"), (carib, date + "-1pon-4K"),
        (carib, date + "-1080p"), (date, date + "-CARIB-1PON-4K"),
        (date, date + "-CARIBXXX-4K"), (date, date + "A-1080P"),
        (date, date + " " + carib + "-4K"), (date, "121626001-carib-1080p"),
        ("EX" + date, "ZZ " + date + "-1080P"), ("EX" + date, "EX " + date + "A"),
        ("EX" + date, "EX" + date + "-1080P ZZ" + date + "-4k"),
        (date + "-HDR", date + "-4k-hdr"), (carib, carib + "-4K-HDR-1PON"),
        (date, carib + "-4K-DV"), (carib, carib + "-hdr10+-1PON-HEVC"),
        ("EX" + date, "EX" + date + "-hdr-av1-ZZ"), (date, carib + "-AV1-UNKNOWN"),
    ]
    items = [_item(_hash(), key) | {"title": title + " Synthetic"} for key, title in cases]
    repo.upsert_items(items, source_id=sid)
    for phase in range(3):
        if phase:
            db.init_db()
        with db.session() as conn:
            stored = dict(conn.execute("SELECT infohash,source_code_key FROM source_items"))
        for item in items:
            h, key = item["infohash"], item["code_key"]
            assert stored[h] == key, item
            assert selector.resolve_candidate(h, sid)["error_code"] == "source_mismatch", item
            assert not selector.version_rows(key, source_id=sid, exact_key=key)
        for key in (date, carib, "1216260011PON", "EX121626001", "CARIB1080"):
            assert not _hashes(key, sid)


def test_source_quality_and_studio_selection_across_restarts(monkeypatch):
    date, carib, pon = "121626-001", "121626-001-CARIB", "121626_001-1PON"
    ex, zz = "EX" + date, "ZZ" + date
    cases = [
        (date, date), (date, date + "-4k"), (date, date + "-1080p"),
        (carib, date + "-carib-1080p"), (carib, carib + "-1080P"),
        (pon, "121626_001_1pon_4k"), (pon, "121626-001-1PoN-720P"),
        (ex, ex + "-1080P"), (ex, "ex 121626_001-4K"), (zz, "zz_121626-001_UHD"),
        (date, "121626_001-4K_FHD"), (carib, "121626_001_CaRiB-4K"),
        (carib, "121626-001 CARIB-1080P"), (carib, "121626001-CARIB-1080P"),
    ]
    groups = {date: [1, 2, 3, 11], carib: [4, 5, 12, 13, 14], pon: [6, 7], ex: [8, 9], zz: [10],
              date + "-4K": [], "CARIB1080": []}
    _check_quality_selection(monkeypatch, [(key, title + " Synthetic") for key, title in cases], groups, larger=4)


def test_secondary_quality_selection_across_restarts(monkeypatch):
    date = "121626-001"
    carib, ex = date + "-CARIB", "EX" + date
    cases = [(carib, carib + "-4k-hdr"), (date, date + "-4K-HDR"), (ex, ex + "-2160p-hdr10"),
             (date, "121626_001_AV1_1080p"), (carib, "121626--001--4k--dv--carib"),
             (ex, "ex_121626_001-4k-hdr10-HEVC"), (carib, carib + "-4K-HDR"), (date, date + "-DV")]
    _check_quality_selection(monkeypatch, cases, {carib: [1, 5, 7], date: [2, 4, 8], ex: [3, 6],
                                                date + "-HDR": [], "HDR1080": []}, larger=1)


def _check_quality_selection(monkeypatch, cases, groups, *, larger):
    from app.main import app

    sid = _source()
    items = [_item(f"{i:040x}", key) | {"title": title, "size_bytes": (9 if i == larger else 8) * GIB}
             for i, (key, title) in enumerate(cases, 1)]
    repo.upsert_items(items, source_id=sid)
    monkeypatch.setattr(selector, "live_stats", lambda rows: _async({r["infohash"]: {"seeders": 7} for r in rows}))

    def ids(rows):
        return sorted(int(r["infohash"], 16) for r in rows)

    queries = {q: key for key in groups for q in (key, key.replace("-", "").replace("_", "").lower())}

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://memory.invalid") as client:
            for phase in range(3):
                if phase:
                    db.init_db()
                with db.session() as conn:
                    stored = dict(conn.execute("SELECT infohash,source_code_key FROM source_items"))
                assert stored == {item["infohash"]: item["code_key"] for item in items}
                batch = repo.versions_for_codes(list(queries), source_id=sid)
                for q, key in queries.items():
                    want = groups[key]
                    assert ids(batch[q]) == want
                    assert ids(selector.version_rows(q, source_id=sid, exact_key=q)) == (want if q == key else [])
                    for fts in (True, False):
                        monkeypatch.setattr(db, "FTS_ENABLED", fts)
                        args = dict(source_id=sid, all_versions=True, code=q)
                        feed = await client.get("/api/feed", params=args)
                        assert feed.status_code == 200
                        assert (ids(feed.json()["items"]), feed.json()["total"]) == (want, len(want))
                        assert repo.list_torrents(**args, count_only=True) == ([], len(want))
                    versions = await client.get(f"/api/codes/{q}", params={"source_id": sid})
                    assert versions.status_code == (200 if want else 404), q
                    if want:
                        assert ids(versions.json()["items"]) == ids(versions.json()["all_items"]) == want
                    live = await client.get(f"/api/codes/{q}/live", params={"source_id": sid, "refresh": 1})
                    assert live.status_code == 200 and ids(live.json()["items"]) == want
                    preview = await client.post("/api/deferred/work/preview", json={"codes": [q]})
                    assert preview.status_code == 200
                    result = preview.json()["items"][0]
                    assert ids(result["candidates"]) == want
                    if want:
                        assert ids([result["chosen"]]) == want[:1]
                        assert result["chosen"]["code_key"] == key
                    else:
                        assert not result["chosen"]

    asyncio.run(run())


def test_source_alias_batch_boundary_and_ordinary_ambiguity(monkeypatch):
    sid, h1, h2 = _source(), _hash(), _hash()
    raw, alias = "START-679", "-start_679"
    repo.upsert_items([_item(h1, raw), _item(h2, alias)], source_id=sid)
    # These unrelated, missing keys separate the two displays across SQL chunks.
    keys = [f"ABC{i:04d}" for i in range(200)] + [raw, alias]
    batch = repo.versions_for_codes(keys, source_id=sid)
    for key in (raw, alias):
        assert sorted(row["infohash"] for row in batch[key]) == sorted([h1, h2])
    with db.session() as conn:
        conn.execute("UPDATE torrents SET title='Synthetic' WHERE infohash=?", (h2,))
    expected = identity.resolve_many([raw, alias, "START679"])
    monkeypatch.setattr(identity, "_all_keys", lambda conn: pytest.fail("unexpected global scan"))
    for key, hashes in ((raw, [h1]), (alias, [h2]), ("START679", [])):
        assert identity.resolve_alias(key) == expected[key]
        assert expected[key]["status"] == "ambiguous"
        for fn in (repo.versions, selector.version_rows):
            assert [row["infohash"] for row in fn(key, source_id=sid, alias_keys=[key])] == hashes


def test_legacy_normalized_work_auth_binds_selected_hash_exact_key(monkeypatch) -> None:
    sid = _source()
    h1, h2 = _hash(), _hash()
    raw = "LGTEST-679"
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
    raw, norm = "BATCH-679", "BATCH679"
    repo.upsert_items(
        [_item(_hash(), raw), {**_item(_hash(), norm), "code_key": norm}],
        source_id=sid,
    )
    keys = [raw, norm, "BATCH-999", "not a code"]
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
