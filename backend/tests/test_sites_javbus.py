from __future__ import annotations

import asyncio
import json

from app import sites, sites_javbus

HASH = "a" * 40


def test_javbus_adapter_uses_bounded_paths_and_real_magnets(monkeypatch) -> None:
    seen: list[str] = []

    async def fake_fetch(url, **kwargs):
        seen.append(url)
        assert kwargs["headers"]["j-auth-token"] == "test-token"
        assert kwargs["allow_redirects"] is False
        if url.endswith("/api/movies?page=1&magnet=all"):
            body = {
                "movies": [
                    {"date": "2022-05-20", "id": "SSIS-406", "title": "private-title-xyz",
                     "tags": ["高清"], "img": "https://example.test/cover.jpg"},
                    {"date": "2022-05-21", "id": "SSIS-407", "title": "second-title",
                     "tags": []},
                ],
                "pagination": {"currentPage": 1, "hasNextPage": True,
                               "nextPage": 2, "pages": [1, 2]},
            }
            return json.dumps(body).encode(), "application/json", url
        if url.endswith("/api/movies/SSIS-406"):
            body = {"id": "SSIS-406", "date": "2022-05-20", "gid": "g1", "uc": "u1",
                    "genres": ["剧情"], "director": "导演甲", "stars": ["演员乙"]}
            return json.dumps(body).encode(), "application/json", url
        if "/api/magnets/SSIS-406?gid=g1&uc=u1" in url:
            body = [
                {"link": "magnet:?xt=urn:btih:short", "size": "1GB"},
                {"link": f"magnet:?xt=urn:btih:{HASH}", "size": "7.35GB",
                 "shareDate": "2022-05-21 12:00:00", "title": "字幕版"},
            ]
            return json.dumps(body).encode(), "application/json", url
        raise AssertionError(url)

    monkeypatch.setattr(sites_javbus.external_api, "_token", lambda: "test-token")
    monkeypatch.setattr(sites_javbus.safefetch, "fetch", fake_fetch)
    stats: dict = {}
    items = asyncio.run(sites.fetch(
        "javbus",
        {"url": "https://api.example.test",
         "params": {"origin": "https://api.example.test", "max_pages": 3, "max_details": 30}},
        limit=1,
        stats_out=stats,
    ))

    assert len(items) == 1
    assert seen == [
        "https://api.example.test/api/movies?page=1&magnet=all",
        "https://api.example.test/api/movies/SSIS-406",
        "https://api.example.test/api/magnets/SSIS-406?gid=g1&uc=u1&sortBy=date&sortOrder=desc",
    ]
    item = items[0]
    assert item["infohash"] == HASH
    assert item["seeders"] == 0 and item["leechers"] == 0
    assert item["seeders_known"] is False
    assert item["size_bytes"] > 0
    assert item["time_kind"] == "source_published"
    assert item["view_url"] == "https://javbus.com/SSIS-406"
    assert stats["javbus_lists"] == 1
    assert stats["javbus_movies"] == 2
    assert stats["javbus_details_ok"] == 1
    assert stats["javbus_magnets"] == 2
    assert stats["javbus_magnets_rejected"] == 1
    assert stats["javbus_items"] == 1


def test_javbus_adapter_rejects_unverifiable_magnets() -> None:
    movie = {"id": "SSIS-406", "title": "t", "date": "2022-05-20"}
    detail = {"id": "SSIS-406", "date": "2022-05-20"}
    assert sites_javbus._work_item(movie, detail, {"link": f"magnet:?xt=urn:btih:{HASH}",
                                                  "size": "7GB", "shareDate": "2022-05-21 12:00:00"}) is not None
    # Missing share time is a legal record: keep it with unknown time, never invent a date.
    missing_time = sites_javbus._work_item(movie, detail, {"link": f"magnet:?xt=urn:btih:{HASH}",
                                                           "size": "7GB"})
    assert missing_time is not None
    assert missing_time["time_kind"] == "unknown"
    assert missing_time["source_published_at"] == 0
    assert sites_javbus._work_item(movie, detail, {"link": "https://example.test/x",
                                                  "size": "7GB", "shareDate": "2022-05-21 12:00:00"}) is None


def test_javbus_property_metadata_and_size_evidence() -> None:
    movie = {"id": "SSIS-406", "title": "t", "date": "2022-05-20"}
    detail = {"id": "SSIS-406", "date": "2022-05-20",
              "director": {"id": "d1", "name": "导演甲"},
              "producer": "制作乙", "series": None,
              "genres": [{"id": "g1", "name": "剧情"}, "高清"]}
    item = sites_javbus._work_item(movie, detail, {"link": f"magnet:?xt=urn:btih:{HASH}",
                                                   "size": "7GB", "numberSize": 7 * 1024 ** 3,
                                                   "shareDate": "2022-05-21 12:00:00"})
    assert item is not None
    assert item["maker"] == "制作乙"
    assert "导演：导演甲" in item["desc_text"]
    assert "制作：制作乙" in item["desc_text"]
    assert item["tags"] == ["剧情", "高清"]
    assert item["size_bytes"] == 7 * 1024 ** 3
    assert item["size_conflict"] == 0

    conflict = sites_javbus._work_item(movie, detail, {"link": f"magnet:?xt=urn:btih:{HASH}",
                                                        "size": "7GB", "numberSize": 1 * 1024 ** 3,
                                                        "shareDate": "2022-05-21 12:00:00"})
    assert conflict is not None
    assert conflict["size_conflict"] == 1
