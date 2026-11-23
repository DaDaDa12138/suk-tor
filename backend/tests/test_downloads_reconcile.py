from app import db, repo


def _add(infohash: str, status: str, code: str = "") -> None:
    with db.session() as conn:
        conn.execute(
            """INSERT OR REPLACE INTO download_log(infohash, savepath, category, status,
                                                    added_at, finished_at)
               VALUES(?,?,?,?,?,?)""",
            (infohash, "", "", status, 1, 1 if status == "completed" else None),
        )
        if code:
            conn.execute(
                """INSERT OR REPLACE INTO downloaded_codes(code, code_key, infohash, title, status,
                    first_at, last_at, blocked, times, finished_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (code, code, infohash, "t", status, 1, 1, 1, 1,
                 1 if status == "completed" else None),
            )


def _status(infohash: str) -> str:
    with db.session() as conn:
        row = conn.execute(
            "SELECT status FROM download_log WHERE infohash=?", (infohash,)
        ).fetchone()
    return str(row["status"]) if row else ""


def test_reconcile_restores_jobs_that_are_still_in_qbit():
    live = "1" * 40
    _add(live, "removed", code="AAA-001")
    stats = repo.reconcile_downloads({live})
    assert stats["restored"] >= 1
    assert _status(live) == "added"
    with db.session() as conn:
        row = conn.execute(
            "SELECT status FROM downloaded_codes WHERE code_key='AAA-001'"
        ).fetchone()
    assert row["status"] == "added"


def test_reconcile_marks_vanished_jobs_as_removed():
    gone = "2" * 40
    _add(gone, "added", code="BBB-002")
    stats = repo.reconcile_downloads(set())
    assert stats["removed"] >= 1
    assert _status(gone) == "removed"


def test_reconcile_keeps_completed_records_that_are_still_there():
    done = "3" * 40
    _add(done, "completed", code="CCC-003")
    repo.reconcile_downloads({done})
    assert _status(done) == "completed"
