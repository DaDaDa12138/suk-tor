"""JavDB 搜索页补封面：只认标题里带目标番号的那一条，别拿第一张。"""
import asyncio

from app import sites_javdb

HTML = """
<div class="movie-list">
  <div class="item">
    <a class="box" href="/v/aaa"><div class="cover"><img src="https://c0.jdbstatic.com/covers/aa/aaa.jpg"></div>
      <div class="video-title">ABP-123 别的片</div></a>
  </div>
  <div class="item">
    <a class="box" href="/v/bbb"><div class="cover"><img src="https://c0.jdbstatic.com/covers/bb/bbb.jpg"></div>
      <div class="video-title">SIMO-027 正片</div></a>
  </div>
</div>
"""


def test_search_cover_matches_code(monkeypatch):
    async def fake_get(url, **_kw):
        return HTML.encode(), "text/html", url

    monkeypatch.setattr(sites_javdb.net, "get", fake_get)
    assert asyncio.run(sites_javdb.search_cover("SIMO-027")) == "https://c0.jdbstatic.com/covers/bb/bbb.jpg"


def test_search_cover_returns_none_when_no_match(monkeypatch):
    async def fake_get(url, **_kw):
        return HTML.encode(), "text/html", url

    monkeypatch.setattr(sites_javdb.net, "get", fake_get)
    assert asyncio.run(sites_javdb.search_cover("ZZZ-999")) is None


def test_search_cover_swallows_network_error(monkeypatch):
    async def boom(url, **_kw):
        raise RuntimeError("blocked")

    monkeypatch.setattr(sites_javdb.net, "get", boom)
    assert asyncio.run(sites_javdb.search_cover("SIMO-027")) is None
