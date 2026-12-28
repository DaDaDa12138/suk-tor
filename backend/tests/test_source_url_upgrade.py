"""One-time URL correction on databases that already ran the original backfill."""
from __future__ import annotations

from app import config, db


def _seed(path, monkeypatch, items, ratings):
    monkeypatch.setattr(config, "DB_PATH", path)
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM settings WHERE key='migration.source_items_url_v2'")
        conn.executemany(
            "INSERT INTO sources(id,name,kind,url) VALUES(?,?,?,?)",
            [(1, "A", "javdb", "javdb://a"), (2, "B", "nyaa", "https://b.invalid/")],
        )
        conn.executemany(
            """INSERT INTO source_items(source_id,infohash,title,url,source_code_key,
                                        time_kind,time_precision,time_source)
               VALUES(?,?,?,?,?,'first_seen','second','first_seen')""",
            [(sid, ih, title, url, title.replace("-", "") if title else None)
             for sid, ih, title, url in items],
        )
        conn.executemany(
            "INSERT INTO code_ratings(code_key,url,status,attempt_status) VALUES(?,?,'ok','ok')",
            ratings,
        )


def test_url_correction_requires_exclusive_evidence_for_another_work(tmp_path, monkeypatch):
    # (source, title, original URL, expected URL)
    cases = [
        (1, "AAA-101", "shared", "shared"),  # matching and conflicting keys
        (1, "AAA-102", "shared", None),
        (1, "AAA-103", "unknown", "unknown"),
        (1, "AAA-104", "empty-key", "empty-key"),
        (1, "AAA-105", None, None),  # earlier backfill already ran
        (1, None, "shared", "shared"),
        (2, "AAA-107", "shared", "shared"),
        (1, "AAA-108", "", None),  # empty string is distinct from NULL
        (1, "AAA-109", "alias", "alias"),
    ]
    ratings = [("BBB002", "shared"), ("AAA-101", "shared"), ("AAA101", "shared"),
               ("", "empty-key"), ("AAA105", "unused"), ("BBB003", ""),
               ("AAA-109", "alias"), ("BBB004", None)]
    _seed(tmp_path / "cases.db", monkeypatch,
          [(sid, f"{i:040x}", title, url) for i, (sid, title, url, _) in enumerate(cases)], ratings)

    def snapshot():
        with db.session() as conn:
            return {table: [dict(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY rowid")]
                    for table in ("sources", "source_items", "code_ratings", "settings")}

    expected = snapshot()
    for item, case in zip(expected["source_items"], cases, strict=True):
        item["url"] = case[-1]
    db.init_db()
    actual = snapshot()
    marker = next(r for r in actual["settings"] if r["key"] == "migration.source_items_url_v2")
    assert marker["value"] == "1"
    expected["settings"].append(marker)
    assert actual == expected
    for _ in range(2):
        db.init_db()
        assert snapshot() == expected


def test_url_correction_sql_work_does_not_grow_quadratically(tmp_path, monkeypatch):
    # Measure SQLite VM work, independent of machine speed, disk and page-cache warmth.
    connect = db.connect

    def work(n):
        items = [(1, f"{i:040x}", f"ZZT-{i:05d}", f"url/{i}") for i in range(n)]
        ratings = [(f"ZZT{i:05d}", f"url/{i}") for i in range(n)]
        _seed(tmp_path / f"{n}.db", monkeypatch, items, ratings)
        steps = 0

        def count():
            nonlocal steps
            steps += 1
            return 0

        def measured_connect():
            conn = connect()
            conn.set_progress_handler(count, 1000)
            return conn

        with monkeypatch.context() as patch:
            patch.setattr(db, "connect", measured_connect)
            db.init_db()
        with db.session() as conn:
            assert conn.execute("SELECT count(url) FROM source_items").fetchone()[0] == n
            assert conn.execute("SELECT value FROM settings WHERE key='migration.source_items_url_v2'").fetchone()[0] == "1"
        return steps

    small, large = work(256), work(1024)
    # Quadrupling both tables used to take ~16x the work for correlated full scans.
    assert 0 < small < large < 8 * small, (small, large)
