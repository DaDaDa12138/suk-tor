"""Active deferred same-hash source switch identity regressions."""
from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any, Iterator

import pytest

from app import db, deferred, repo, selector, settings_store, sources

GIB = 1024 ** 3


def _hash() -> str:
    return uuid.uuid4().hex + "00000000"


def _source(kind: str) -> int:
    row = sources.save_source({
        "name": f"Deferred switch {kind} {time.time_ns()}",
        "kind": kind,
        "url": f"https://example.invalid/{kind}/{time.time_ns()}/rss" if kind != "javdb" else "javdb://default",
        "params": {"scope": "censored"} if kind == "javdb" else {},
        "enabled": True,
    })
    return int(row["id"])


def _item(h: str, code: str, title: str, *, size: int = 4 * GIB,
          category_id: str = "2_2", category_name: str = "Real Life - Videos",
          tags: list[str] | None = None, maker: str = "Maker") -> dict[str, Any]:
    return {
        "infohash": h,
        "title": title,
        "code": code,
        "code_key": code.replace("-", ""),
        "view_url": f"https://example.invalid/view/{h}",
        "magnet": f"magnet:?xt=urn:btih:{h}",
        "category_id": category_id,
        "category_name": category_name,
        "tags": tags or ["Tag"],
        "version_tags": tags or ["Tag"],
        "maker": maker,
        "size_bytes": size,
        "seeders": 5,
        "leechers": 1,
        "completed": 2,
        "published_at": int(time.time()) - 60,
        "torrent_posted_at": int(time.time()) - 60,
        "source_published_at": int(time.time()) - 60,
        "time_kind": "source_published",
        "time_precision": "second",
        "time_source": "synthetic",
        "trusted": True,
    }


class _Env:
    def __init__(self) -> None:
        self.sids: list[int] = []
        self.hashes: list[str] = []
        self.jd = self._add(_source("javdb"))
        self.suk = self._add(_source("nyaa"))
        self.h = _hash()
        self.hashes.append(self.h)
        repo.upsert_items([
            _item(self.h, "JAV-101", "JAV-101 JavDB shared title", size=5 * GIB,
                  category_id="censored", category_name="有碼", tags=["JDTag"], maker="JavDB Maker"),
        ], source_id=self.jd)
        repo.upsert_items([
            _item(self.h, "SUK-202", "SUK-202 SUK shared title", size=4 * GIB,
                  tags=["SUKTag"], maker="SUK Maker"),
        ], source_id=self.suk)
        self.rev_j = selector.resolve_candidate(self.h, self.jd)["evidence_rev"]
        self.rev_s = selector.resolve_candidate(self.h, self.suk)["evidence_rev"]

    def _add(self, sid: int) -> int:
        self.sids.append(sid)
        return sid

    def wait(self, sid: int, rev: str | None = None) -> dict[str, Any]:
        rev = rev if rev is not None else (self.rev_j if sid == self.jd else self.rev_s)
        return asyncio.run(deferred.register_wait(repo.get(self.h), sid, rev))

    def row(self, infohash: str | None = None) -> dict[str, Any]:
        with db.session() as conn:
            return dict(conn.execute(
                "SELECT * FROM deferred_downloads WHERE infohash=?",
                (infohash or self.h,),
            ).fetchone())


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Env]:
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM deferred_downloads")
    old_save = settings_store.get("qbit.savepath")
    old_cat = settings_store.get("qbit.category")
    settings_store.set_many({"qbit.savepath": "/tmp/opencode/deferred-switch-save",
                             "qbit.category": "deferred-switch"})
    monkeypatch.setattr(deferred, "_enabled", lambda: True)
    monkeypatch.setattr(deferred, "LOOP_ALIVE", True)
    e = _Env()
    try:
        yield e
    finally:
        with db.session() as conn:
            conn.execute("DELETE FROM deferred_downloads")
            for sid in e.sids:
                conn.execute("DELETE FROM source_items WHERE source_id=?", (sid,))
                conn.execute("DELETE FROM site_codes WHERE source_id=?", (sid,))
            for h in e.hashes:
                conn.execute("DELETE FROM torrents WHERE infohash=?", (h,))
            for sid in e.sids:
                conn.execute("DELETE FROM sources WHERE id=?", (sid,))
        settings_store.set_many({"qbit.savepath": old_save or "", "qbit.category": old_cat or ""})


def _assert_identity(row: dict[str, Any], *, sid: int, code: str, title: str,
                     size: int, rev: str, payload_key: str) -> None:
    assert row["source_id"] == sid
    assert row["auth_source_id"] == sid
    assert row["selected_source_id"] in (None, sid)
    assert row["code"] == code and row["code_key"] == code
    assert row["title"] == title
    assert row["size_bytes"] == size
    assert row["payload_key"] == payload_key
    assert row["evidence_rev"] == rev
    assert deferred._auth_sources(row) == [sid]
    pub = deferred.public_item(row, enabled=True, alive=True)
    assert pub["source_id"] == sid
    assert pub["auth_source_id"] == sid
    assert pub["selected_source_id"] == sid
    assert pub["code"] == code and pub["code_key"] == code
    assert pub["title"] == title
    assert pub["size_bytes"] == size
    assert pub["payload_key"] == payload_key
    assert pub["evidence_rev"] == rev
    assert pub["auth_sources"] == [sid]
    assert pub["auth_code_key"] == code


def test_active_wait_switch_bidirectional_syncs_identity_and_preserves_row(env: _Env) -> None:
    first = env.wait(env.jd)
    assert first["ok"] is True and first["http"] == 202
    # Preserve existing row facts across active switches.
    with db.session() as conn:
        conn.execute(
            """UPDATE deferred_downloads
                  SET first_at=111, attempts=3, error='previous probe error',
                      last_check_at=222, seeders_known=1
                WHERE infohash=?""",
            (env.h,),
        )
    before = env.row()
    res_j = selector.resolve_candidate(env.h, env.jd)
    res_s = selector.resolve_candidate(env.h, env.suk)

    switched_s = env.wait(env.suk)
    assert switched_s["ok"] is True and switched_s["http"] == 202
    row_s = env.row()
    assert row_s["infohash"] == env.h and row_s["status"] == "authorized_waiting"
    assert row_s["policy_state"] == "authorized" and row_s["auth_kind"] == "explicit_wait"
    assert row_s["scope"] == "exact_hash"
    assert row_s["first_at"] == 111 and row_s["attempts"] == 3
    assert row_s["error"] == "previous probe error"
    assert row_s["last_check_at"] == 222 and row_s["seeders_known"] == 1
    assert row_s["sent_at"] == before["sent_at"]
    assert row_s["auth_code_key"] is None
    assert row_s["selected_source_id"] == env.suk
    assert row_s["selected_hash"] == env.h and row_s["selected_rev"] == env.rev_s
    _assert_identity(
        row_s, sid=env.suk, code="SUK202", title="SUK-202 SUK shared title",
        size=4 * GIB, rev=env.rev_s, payload_key=res_s["row"]["payload_key"],
    )
    assert switched_s["item"]["source_id"] == env.suk
    assert switched_s["item"]["selected_source_id"] == env.suk
    assert switched_s["item"]["code"] == "SUK202"
    assert switched_s["item"]["title"] == "SUK-202 SUK shared title"
    assert switched_s["item"]["size_bytes"] == 4 * GIB
    assert switched_s["item"]["payload_key"] == res_s["row"]["payload_key"]
    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM deferred_downloads").fetchone()[0] == 1

    # Switch back SUK -> JavDB on the same active row.
    switched_j = env.wait(env.jd)
    assert switched_j["ok"] is True and switched_j["http"] == 202
    row_j = env.row()
    assert row_j["status"] == "authorized_waiting"
    assert row_j["first_at"] == 111 and row_j["attempts"] == 3
    assert row_j["error"] == "previous probe error"
    assert row_j["sent_at"] == before["sent_at"]
    assert row_j["auth_code_key"] is None
    assert row_j["selected_source_id"] == env.jd
    assert row_j["selected_hash"] == env.h and row_j["selected_rev"] == env.rev_j
    _assert_identity(
        row_j, sid=env.jd, code="JAV101", title="JAV-101 JavDB shared title",
        size=5 * GIB, rev=env.rev_j, payload_key=res_j["row"]["payload_key"],
    )
    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM deferred_downloads").fetchone()[0] == 1
    listed = deferred.list_page(status="waiting", limit=50)["items"]
    assert len(listed) == 1
    _assert_identity(
        listed[0], sid=env.jd, code="JAV101", title="JAV-101 JavDB shared title",
        size=5 * GIB, rev=env.rev_j, payload_key=res_j["row"]["payload_key"],
    )


def test_active_wait_same_source_reregister_preserves_identity_and_row_facts(env: _Env) -> None:
    assert env.wait(env.jd)["ok"] is True
    with db.session() as conn:
        conn.execute(
            "UPDATE deferred_downloads SET first_at=333, attempts=2, last_check_at=444 WHERE infohash=?",
            (env.h,),
        )
    res_j = selector.resolve_candidate(env.h, env.jd)
    out = env.wait(env.jd)
    assert out["ok"] is True and out["http"] == 202
    row = env.row()
    assert row["status"] == "authorized_waiting"
    assert row["first_at"] == 333 and row["attempts"] == 2 and row["last_check_at"] == 444
    _assert_identity(
        row, sid=env.jd, code="JAV101", title="JAV-101 JavDB shared title",
        size=5 * GIB, rev=env.rev_j, payload_key=res_j["row"]["payload_key"],
    )
    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM deferred_downloads").fetchone()[0] == 1


def test_active_wait_failed_switch_does_not_leave_mixed_identity(env: _Env) -> None:
    assert env.wait(env.jd)["ok"] is True
    res_j = selector.resolve_candidate(env.h, env.jd)

    # Wrong evidence revision: validation fails before any identity write.
    failed = env.wait(env.suk, "deadbeef")
    assert failed["ok"] is False and failed["http"] == 409
    assert failed["code"] == "evidence_changed"
    row = env.row()
    assert row["status"] == "authorized_waiting"
    assert row["policy_state"] == "blocked"  # existing protection
    _assert_identity(
        row, sid=env.jd, code="JAV101", title="JAV-101 JavDB shared title",
        size=5 * GIB, rev=env.rev_j, payload_key=res_j["row"]["payload_key"],
    )
    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM deferred_downloads").fetchone()[0] == 1

    # Valid same-source re-register recovers the existing blocked active row.
    recovered = env.wait(env.jd)
    assert recovered["ok"] is True and recovered["http"] == 202
    assert env.row()["policy_state"] == "authorized"

    # Ineligible candidate source: resolve succeeds but policy fails; old identity stays.
    big = env._add(_source("nyaa"))
    env.hashes.append(env.h)
    repo.upsert_items([
        _item(env.h, "BIG-999", "BIG-999 oversized", size=25 * GIB, tags=["Big"], maker="Big"),
    ], source_id=big)
    big_rev = selector.resolve_candidate(env.h, big)["evidence_rev"]
    ineligible = env.wait(big, big_rev)
    assert ineligible["ok"] is False and ineligible["http"] == 409
    assert ineligible["code"] == "policy_blocked"
    row = env.row()
    assert row["policy_state"] == "blocked"
    _assert_identity(
        row, sid=env.jd, code="JAV101", title="JAV-101 JavDB shared title",
        size=5 * GIB, rev=env.rev_j, payload_key=res_j["row"]["payload_key"],
    )
    assert deferred._auth_sources(row) == [env.jd]


def test_active_wait_protects_claimed_and_work_code_rows(env: _Env) -> None:
    assert env.wait(env.jd)["ok"] is True
    res_j = selector.resolve_candidate(env.h, env.jd)
    with db.session() as conn:
        conn.execute(
            "UPDATE deferred_downloads SET claim_at=?, claim_owner=? WHERE infohash=?",
            (int(time.time()), deferred._INSTANCE_ID, env.h),
        )
    claimed = env.wait(env.suk)
    assert claimed["ok"] is False and claimed["http"] == 409
    assert claimed["code"] == "checking"
    row = env.row()
    assert row["claim_at"] > 0 and row["claim_owner"] == deferred._INSTANCE_ID
    assert row["policy_state"] == "authorized"
    _assert_identity(
        row, sid=env.jd, code="JAV101", title="JAV-101 JavDB shared title",
        size=5 * GIB, rev=env.rev_j, payload_key=res_j["row"]["payload_key"],
    )

    # Active work_code authorization is a multi-field snapshot; exact-hash
    # re-registration must refuse to rewrite it.
    with db.session() as conn:
        conn.execute("DELETE FROM deferred_downloads WHERE infohash=?", (env.h,))
        conn.execute(
            """INSERT INTO deferred_downloads(
                   infohash, code_key, code, title, size_bytes, source_id, payload_key,
                   status, attempts, first_at, last_at, next_at, policy_state,
                   auth_kind, auth_at, auth_hash, auth_policy_version,
                   auth_savepath, auth_category, auth_source_id, evidence_rev,
                   lifecycle_state, scope, auth_code_key, auth_rule_version,
                   auth_sources_json, selected_hash, selected_source_id, selected_rev)
               VALUES(?,?,?,?,?,?,?,'authorized_waiting',0,100,100,100,'authorized',
                      'explicit_work_code',100,?,?,?,?,?,?,'authorized_waiting',
                      'work_code',?,?,?,?,?,?)""",
            (env.h, "JAV101", "JAV101", "JAV-101 JavDB shared title", 5 * GIB,
             env.jd, res_j["row"]["payload_key"], env.h, deferred.AUTH_POLICY_VERSION,
             "/tmp/opencode/deferred-switch-save", "deferred-switch", env.jd, env.rev_j,
             "JAV101", deferred.WORK_RULE_VERSION, f"[{env.jd}]", env.h, env.jd, env.rev_j),
        )
    blocked = env.wait(env.suk)
    assert blocked["ok"] is False and blocked["http"] == 409
    assert blocked["code"] == "policy_blocked"
    row = env.row()
    assert row["scope"] == "work_code" and row["auth_kind"] == "explicit_work_code"
    assert row["source_id"] == env.jd and row["auth_source_id"] == env.jd
    assert row["code_key"] == "JAV101" and row["title"] == "JAV-101 JavDB shared title"
    assert row["selected_source_id"] == env.jd
    assert deferred._auth_sources(row) == [env.jd]
