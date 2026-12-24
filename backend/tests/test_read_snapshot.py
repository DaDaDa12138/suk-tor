import asyncio
import sqlite3

import pytest

from app import db


def _set(conn, key, value="1"):
    conn.execute(
        "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES(?,?,?)",
        (key, value, 1),
    )


def _get(conn, key):
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row[0] if row else None


def test_snapshot_isolates_concurrent_commit_and_advances_next_read():
    key = "snapshot.isolation.test"
    writer = db.connect()
    writer.execute("DELETE FROM settings WHERE key=?", (key,))
    writer.commit()
    try:
        with db.read_snapshot() as snap:
            assert _get(snap, key) is None
            _set(writer, key, "v1")
            writer.commit()
            # The first SELECT established the snapshot; the writer's commit is
            # invisible inside this transaction.
            assert _get(snap, key) is None
        with db.read_snapshot() as next_snap:
            assert _get(next_snap, key) == "v1"
    finally:
        writer.execute("DELETE FROM settings WHERE key=?", (key,))
        writer.commit()
        writer.close()


def test_snapshot_is_query_only_and_recovers_after_error():
    with pytest.raises(sqlite3.OperationalError):
        with db.read_snapshot() as snap:
            _set(snap, "snapshot.write.test", "1")
    # The failed block must not leak its connection or query_only flag.
    with db.read_snapshot() as snap:
        assert snap.execute("SELECT 1").fetchone()[0] == 1
    with db.session() as conn:
        conn.execute("DELETE FROM settings WHERE key='snapshot.write.test'")


def test_nested_snapshot_reuses_the_same_transaction():
    with db.read_snapshot() as outer:
        with db.read_snapshot() as inner:
            assert outer is inner


def test_snapshot_cannot_be_joined_by_atomic_write():
    with db.read_snapshot():
        with pytest.raises(RuntimeError):
            with db.atomic():
                pass


def test_child_asyncio_task_gets_its_own_snapshot():
    key = "snapshot.child.test"
    writer = db.connect()
    writer.execute("DELETE FROM settings WHERE key=?", (key,))
    writer.commit()

    async def scenario():
        with db.read_snapshot() as parent:
            assert _get(parent, key) is None
            _set(writer, key, "child-visible")
            writer.commit()

            async def child():
                with db.read_snapshot() as own:
                    assert own is not parent
                    return _get(own, key)

            assert await asyncio.create_task(child()) == "child-visible"
            # The parent's snapshot is still isolated from the writer commit.
            assert _get(parent, key) is None

    try:
        asyncio.run(scenario())
    finally:
        writer.execute("DELETE FROM settings WHERE key=?", (key,))
        writer.commit()
        writer.close()
