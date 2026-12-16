"""台账批量迁移：完成/移除一次写完，且不把 times/last_at 当成写入次数。"""

from __future__ import annotations

import time

from app import db, notify, repo
from tests.test_api import SEED

H1 = "a" * 40
H2 = "b" * 40
H3 = "c" * 40


def _seed(hash_: str, code: str, key: str, status: str = "added") -> None:
    with db.session() as conn:
        conn.execute(
            """INSERT OR REPLACE INTO download_log(infohash, savepath, category, status,
                                                    added_at, finished_at)
               VALUES(?,?,?,?,?,?)""",
            (hash_, "", "", status, 1000, None),
        )
        conn.execute(
            """INSERT OR REPLACE INTO downloaded_codes(code, code_key, infohash, title, status,
                first_at, last_at, blocked, times, finished_at)
               VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (code, key, hash_, "t", status, 900, 1000, 1, 3, None),
        )


def _log(hash_: str) -> dict:
    with db.session() as conn:
        row = conn.execute("SELECT * FROM download_log WHERE infohash=?", (hash_,)).fetchone()
    return dict(row) if row else {}


def _code(key: str) -> dict:
    with db.session() as conn:
        row = conn.execute("SELECT * FROM downloaded_codes WHERE code_key=?", (key,)).fetchone()
    return dict(row) if row else {}


def test_complete_downloads_migrates_status_without_touching_times():
    _seed(H1, "AAA-001", "AAA001")
    changed = repo.complete_downloads([H1], finished_at=2000)
    assert changed == 1
    log = _log(H1)
    assert log["status"] == "completed" and log["finished_at"] == 2000
    code = _code("AAA001")
    assert code["status"] == "completed" and code["finished_at"] == 2000
    # 关键：完成一次不等于又下载了一次
    assert code["times"] == 3 and code["last_at"] == 1000


def test_complete_downloads_is_idempotent():
    _seed(H1, "AAA-001", "AAA001")
    assert repo.complete_downloads([H1], finished_at=2000) == 1
    assert repo.complete_downloads([H1], finished_at=3000) == 0
    assert _code("AAA001")["finished_at"] == 2000


def test_mark_completed_many_batches_and_returns_count():
    _seed(H1, "AAA-001", "AAA001")
    _seed(H2, "BBB-002", "BBB002")
    assert notify.mark_completed_many([H1, H2, H3]) == 2
    assert _log(H1)["status"] == _log(H2)["status"] == "completed"


def test_mark_removed_many_keeps_last_at_so_rows_stay_hidden():
    _seed(H1, "AAA-001", "AAA001")
    _seed(H2, "BBB-002", "BBB002")
    before = _code("AAA001")["last_at"]
    assert repo.mark_removed_many([H1, H2], removed_at=int(time.time())) >= 2
    assert _log(H1)["status"] == _log(H2)["status"] == "removed"
    assert _code("AAA001")["status"] == "removed"
    # 关键：last_at 是「第一次标记隐藏」的时间。移除任务时把它刷新到现在，
    # 会让 hide_before 之后的条目在会话中途重新冒出来，滚动位置跟着跳。
    assert _code("AAA001")["last_at"] == before


def test_download_progress_is_monotonic_and_batched():
    _seed(H1, "AAA-001", "AAA001")
    _seed(H2, "BBB-002", "BBB002")
    repo.set_download_progress([(H1, 0.4), (H2, 0.9)])
    repo.set_download_progress([(H1, 0.2), (H2, 1.0)])
    assert repo.download_progress([H1, H2]) == {H1: 0.4, H2: 1.0}
    assert repo.download_progress([]) == {}


def test_banner_hash_detects_image_reused_across_codes():
    for index, key in enumerate(("AD0001", "AD0002", "AD0003", "AD0004")):
        hash_ = f"{index:040x}"
        with db.session() as conn:
            conn.execute(
                """INSERT OR REPLACE INTO torrents(infohash, title, view_url, code_key, cover_status,
                                                    cover_hash, first_seen, last_seen, published_at, sort_added)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (hash_, "t", "u", key, "ok", "dead" * 10, 1000, 1000, 1000, 1000),
            )
    assert not repo.banner_hash("dead" * 10)
    with db.session() as conn:
        conn.execute(
            """INSERT OR REPLACE INTO torrents(infohash, title, view_url, code_key, cover_status,
                                                cover_hash, first_seen, last_seen, published_at, sort_added)
               VALUES(?,?,?,?,?,?,?,?,?,?)""",
            ("f" * 40, "t", "u", "AD0005", "ok", "dead" * 10, 1000, 1000, 1000, 1000),
        )
    assert repo.banner_hash("dead" * 10)


def test_repend_covers_only_touches_given_rows():
    repo.upsert_items([SEED[0]])
    hash_ = str(SEED[0]["infohash"])
    with db.session() as conn:
        conn.execute("UPDATE torrents SET cover_status='ok', cover_attempts=2 WHERE infohash=?", (hash_,))
    assert repo.repend_covers([hash_, H3]) == 1
    with db.session() as conn:
        row = conn.execute("SELECT cover_status, cover_attempts FROM torrents WHERE infohash=?", (hash_,)).fetchone()
    assert row["cover_status"] == "pending" and row["cover_attempts"] == 0


def test_known_hashes_returns_only_existing():
    repo.upsert_items([SEED[0]])
    hash_ = str(SEED[0]["infohash"])
    assert repo.known_hashes([hash_, H3]) == {hash_}
    assert repo.known_hashes([]) == set()


def test_set_peers_many_recomputes_primary_immediately():
    low, high = "1" * 40, "2" * 40
    repo.upsert_items([
        {"infohash": low, "title": "ABC-001 low", "view_url": f"https://x/{low}",
         "magnet": "", "size_bytes": 100, "seeders": 1, "published_at": 1000},
        {"infohash": high, "title": "ABC-001 high", "view_url": f"https://x/{high}",
         "magnet": "", "size_bytes": 100, "seeders": 2, "published_at": 1000},
    ])
    assert repo.get(high)["is_primary"] == 1
    repo.set_peers_many([(low, 999, 0, 0)])
    assert repo.get(low)["is_primary"] == 1
    assert repo.get(high)["is_primary"] == 0


def test_stalled_task_can_still_complete_after_manual_restart():
    h = "f" * 40
    _seed(h, "BBB-002", "BBB002", status="stalled")
    assert repo.complete_downloads([h], finished_at=2500) >= 1
    assert _log(h)["status"] == "completed"
    assert _code("BBB002")["status"] == "completed"
