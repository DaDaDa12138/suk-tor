from __future__ import annotations

import time

import httpx
import pytest
import respx

from app import db, qbit, repo, videofilter


def test_ext_of() -> None:
    assert videofilter.ext_of("a/b/C.MP4") == "mp4"
    assert videofilter.ext_of("no-ext") == ""
    assert videofilter.ext_of("dir.with.dots/file.mkv") == "mkv"


def test_plan_skip_keeps_video_and_subs() -> None:
    files = [
        {"index": 0, "name": "Movie/movie.mkv"},
        {"index": 1, "name": "Movie/poster.jpg"},
        {"index": 2, "name": "Movie/subs.ass"},
        {"index": 3, "name": "Movie/网址.url"},
        {"index": 4, "name": "Movie/sample.MP4"},
    ]
    skip, videos, total = videofilter.plan_skip(files)
    assert videos == 2 and total == 5
    assert skip == [1, 3]


def test_plan_skip_marks_pure_image_torrent() -> None:
    files = [{"index": 0, "name": "1.jpg"}, {"index": 1, "name": "2.png"}]
    skip, videos, total = videofilter.plan_skip(files)
    assert videos == 0 and skip == [0, 1]


@pytest.mark.asyncio
async def test_apply_filter_no_metadata() -> None:
    class Client:
        async def files(self, infohash):
            return []

    assert await videofilter.apply_video_filter(Client(), "a" * 40) == "no-metadata"


@pytest.mark.asyncio
async def test_apply_filter_skips_non_video() -> None:
    calls: list[list[int]] = []

    class Client:
        async def files(self, infohash):
            return [
                {"index": 0, "name": "x.mp4"},
                {"index": 1, "name": "x.jpg"},
            ]

        async def skip_files(self, infohash, ids):
            calls.append(ids)

    result = await videofilter.apply_video_filter(Client(), "b" * 40)
    assert result.startswith("skipped 1/2")
    assert calls == [[1]]


@pytest.mark.asyncio
async def test_apply_filter_keeps_torrent_without_video() -> None:
    calls: list[list[int]] = []

    class Client:
        async def files(self, infohash):
            return [{"index": 0, "name": "readme.txt"}]

        async def skip_files(self, infohash, ids):
            calls.append(ids)

    assert await videofilter.apply_video_filter(Client(), "c" * 40) == "no-video"
    assert calls == []


def test_pending_only_marks_unfiltered(monkeypatch) -> None:
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM download_log")
        conn.execute("DELETE FROM torrents")
    repo.upsert_items([
        {
            "infohash": "d" * 40, "title": "+++ SIRO-1 x", "view_url": "https://x/view/1",
            "magnet": "magnet:?xt=urn:btih:" + "d" * 40, "size_bytes": 1,
            "seeders": 1, "published_at": int(time.time()),
        },
    ])
    repo.log_download("d" * 40, qbit_hash=None, savepath="/d", category="suk",
                      status="added", only_video=True)
    assert videofilter.pending() == ["d" * 40]
    videofilter.mark_filtered("d" * 40, "clean")
    assert videofilter.pending() == []


@pytest.mark.asyncio
async def test_qbit_file_and_limit_endpoints(monkeypatch) -> None:
    async def no_login(self):
        return None

    monkeypatch.setattr(qbit.QbitClient, "login", no_login)
    client = qbit.QbitClient("http://127.0.0.1:8080", "admin", "x")
    with respx.mock(assert_all_called=False) as mock:
        files = mock.get("http://127.0.0.1:8080/api/v2/torrents/files").mock(
            return_value=httpx.Response(200, json=[{"index": 0, "name": "a.mp4"}])
        )
        prio = mock.post("http://127.0.0.1:8080/api/v2/torrents/filePrio").mock(
            return_value=httpx.Response(200)
        )
        limit = mock.post("http://127.0.0.1:8080/api/v2/torrents/setDownloadLimit").mock(
            return_value=httpx.Response(200)
        )
        prefs = mock.post("http://127.0.0.1:8080/api/v2/app/setPreferences").mock(
            return_value=httpx.Response(200)
        )
        glob = mock.post("http://127.0.0.1:8080/api/v2/transfer/setDownloadLimit").mock(
            return_value=httpx.Response(200)
        )

        assert (await client.files("e" * 40))[0]["name"] == "a.mp4"
        await client.skip_files("e" * 40, [1, 2])
        await client.set_download_limit(["e" * 40], 1024 * 1024)
        await client.set_preferences({"max_active_downloads": 3})
        await client.set_global_download_limit(2 * 1024 * 1024)
        await client.close()

    assert b"priority=0" in prio.calls[0].request.content
    assert b"limit=1048576" in limit.calls[0].request.content
    assert b"max_active_downloads" in prefs.calls[0].request.content
    assert b"limit=2097152" in glob.calls[0].request.content
    assert files.call_count == 1


# ---- 广告小视频（真实样本体积） ------------------------------------------------

GB = 1024 ** 3
MB = 1024 ** 2


def _ad_pack() -> list[dict]:
    """真实样本：SIRO-5715，正片 2.3 GB + 1.9 MB 的「18+游戏大全」mp4。"""
    return [
        {"index": 0, "name": "SIRO-5715/SIRO-5715.mp4", "size": int(2.3 * GB)},
        {"index": 1, "name": "SIRO-5715/18+游戏大全(996gg.cc)-七龍珠H版-三國志H版-三國群淫傳等.mp4",
         "size": int(1.9 * MB)},
    ]


def test_drops_ad_mp4_next_to_real_video() -> None:
    skip, videos, total = videofilter.plan_skip(_ad_pack(), ad_max_bytes=200 * MB)
    assert videos == 2 and total == 2
    assert skip == [1]


def test_ad_filter_off_by_default() -> None:
    skip, _, _ = videofilter.plan_skip(_ad_pack())
    assert skip == []


def test_keeps_fc2_multi_part_release() -> None:
    """FC2-PPV-5004007：5.4 GB 正片 + 293.9 MB 的第二段，占 5.3%，不能砍。"""
    files = [
        {"index": 0, "name": "FC2-PPV-5004007/a.mp4", "size": int(5.4 * GB)},
        {"index": 1, "name": "FC2-PPV-5004007/4k688.com@FC2-PPV-5004007_2.mp4", "size": 293 * MB},
    ]
    skip, _, _ = videofilter.plan_skip(files, ad_max_bytes=200 * MB)
    assert skip == []
    # 阈值调大到 400 MB 时，比例守卫（2%）仍然拦住它
    skip, _, _ = videofilter.plan_skip(files, ad_max_bytes=400 * MB)
    assert skip == []


def test_keeps_medium_part_just_above_ratio() -> None:
    files = [
        {"index": 0, "name": "x/main.mp4", "size": int(6 * GB)},
        {"index": 1, "name": "x/part2.mp4", "size": 190 * MB},  # 3.1%
    ]
    assert videofilter.plan_skip(files, ad_max_bytes=200 * MB)[0] == []


def test_single_video_never_dropped() -> None:
    files = [{"index": 0, "name": "only.mp4", "size": 3 * MB}]
    assert videofilter.plan_skip(files, ad_max_bytes=200 * MB)[0] == []


def test_two_small_videos_are_both_kept() -> None:
    """两段都很小的时候比例守卫失效（最大那个必然占 100%），一个都不能跳。"""
    files = [
        {"index": 0, "name": "a.mp4", "size": 2 * MB},
        {"index": 1, "name": "b.mp4", "size": 5 * MB},
    ]
    skip, videos, _ = videofilter.plan_skip(files, ad_max_bytes=200 * MB)
    assert videos == 2 and skip == []


def test_missing_size_is_kept() -> None:
    files = [
        {"index": 0, "name": "main.mp4", "size": int(2 * GB)},
        {"index": 1, "name": "unknown.mp4"},
    ]
    assert videofilter.plan_skip(files, ad_max_bytes=200 * MB)[0] == []


@pytest.mark.asyncio
async def test_apply_filter_drops_ad_file() -> None:
    calls: list[list[int]] = []

    class Client:
        async def files(self, infohash):
            return _ad_pack()

        async def skip_files(self, infohash, ids):
            calls.append(ids)

    result = await videofilter.apply_video_filter(Client(), "f" * 40, ad_max_bytes=200 * MB)
    assert result == "skipped 1/2"
    assert calls == [[1]]


def test_ad_bytes_follows_settings(monkeypatch) -> None:
    monkeypatch.setattr(videofilter.settings_store, "get",
                        lambda key, default=None: {"qbit.drop_small_videos": True,
                                                   "qbit.small_video_mb": 200}.get(key, default))
    assert videofilter.ad_bytes() == 200 * MB
    monkeypatch.setattr(videofilter.settings_store, "get",
                        lambda key, default=None: {"qbit.drop_small_videos": False,
                                                   "qbit.small_video_mb": 200}.get(key, default))
    assert videofilter.ad_bytes() == 0


def test_requeue_clears_filtered_marker() -> None:
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM download_log")
        conn.execute("DELETE FROM torrents")
    repo.upsert_items([
        {"infohash": "9" * 40, "title": "+++ SIRO-9 x", "view_url": "https://x/view/9",
         "magnet": "magnet:?xt=urn:btih:" + "9" * 40, "size_bytes": 1,
         "seeders": 1, "published_at": int(time.time())},
    ])
    repo.log_download("9" * 40, qbit_hash=None, savepath="/d", category="suk",
                      status="added", only_video=True)
    videofilter.mark_filtered("9" * 40, "clean")
    assert videofilter.pending() == []
    assert videofilter.requeue() == 1
    assert videofilter.pending() == ["9" * 40]


def test_vanished_torrent_stops_retrying(monkeypatch):
    import asyncio

    from app import qbit, videofilter

    class Gone:
        async def files(self, infohash):
            raise qbit.QbitError("qBittorrent GET /api/v2/torrents/files -> 404: Not Found")

        async def close(self):
            return None

    marked: list[tuple[str, str]] = []
    monkeypatch.setattr(videofilter, "pending", lambda limit=20: ["deadbeef"])
    monkeypatch.setattr(videofilter.qbit, "client_from_settings", lambda: Gone())
    monkeypatch.setattr(videofilter, "mark_filtered", lambda h, d="": marked.append((h, d)))

    asyncio.run(videofilter.tick())
    assert marked == [("deadbeef", "gone")]


@pytest.mark.asyncio
async def test_tick_clears_stale_error_when_404_is_normal(monkeypatch):
    class Client:
        async def close(self):
            return None

    marked = []
    monkeypatch.setattr(videofilter, "pending", lambda limit=20: ["a" * 40])
    monkeypatch.setattr(videofilter, "ad_bytes", lambda: 0)
    monkeypatch.setattr(videofilter.qbit, "client_from_settings", lambda: Client())
    monkeypatch.setattr(videofilter, "mark_filtered", lambda h, detail="": marked.append((h, detail)))

    async def gone(_client, _hash, *, ad_max_bytes=0):
        raise RuntimeError("qBittorrent GET /api/v2/torrents/files -> 404: Not Found")

    monkeypatch.setattr(videofilter, "apply_video_filter", gone)
    videofilter.LAST_ERROR = "old error"
    assert await videofilter.tick() == 0
    assert marked == [("a" * 40, "gone")]
    assert videofilter.LAST_ERROR is None
