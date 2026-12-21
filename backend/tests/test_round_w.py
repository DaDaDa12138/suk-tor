"""v2026-12-21b: JavDB 详情身份三态与严格番号归一回归。"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from selectolax.lexbor import LexborHTMLParser

from app import db, repo, sites, sites_javdb, sources
from app.numbering import normalize_detail_code, normalize_query

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "contracts" / "identity-fixtures" / "cases.json"


def _list_html(code: str, title: str) -> str:
    return f"""
    <html><body><div class="movie-list">
      <a href="/v/AAA111" class="box">
        <div class="cover"><img src="https://c0.jdbstatic.com/covers/aa/AAA111.jpg"></div>
        <div class="video-title"><strong>{code}</strong> {title}</div>
        <div class="meta">2026-12-20</div>
      </a>
    </div></body></html>
    """


def _detail_html(code: str, *, panel: str | None = None, title: str | None = None,
                 extra: str = "", magnet: bool = True) -> str:
    panel_html = "" if panel is None else (
        f'<div class="panel-block"><strong>番號:</strong><span class="value">{panel}</span></div>'
    )
    magnet_html = "" if not magnet else (
        '<div class="magnet-name"><div class="item" data-size="6000">'
        '<a href="magnet:?xt=urn:btih:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa">x</a>'
        "</div></div>"
    )
    return f"""
    <html><body>
      <h2 class="title">{title if title is not None else code + " 合成标题"}</h2>
      <div class="rating"><span class="score-stars">x</span> 4.5 由 100 人</div>
      {panel_html}
      {magnet_html}
      {extra}
    </body></html>
    """


def _fetch(monkeypatch, *, list_html: str, detail_html: str, sid: int = 7711) -> tuple[list[dict], dict]:
    async def fake_get(url, **kwargs):
        return (detail_html if "/v/" in url else list_html).encode(), "text/html", url
    monkeypatch.setattr(sites.net, "get", fake_get)
    sites_javdb._DETAIL_CACHE.clear()
    with db.session() as conn:
        conn.execute("DELETE FROM detail_state WHERE source_id=?", (sid,))
        conn.execute("DELETE FROM detail_pending WHERE source_id=?", (sid,))
    stats: dict = {}
    items = asyncio.run(sites.fetch(
        "javdb",
        {"id": sid, "kind": "javdb", "params": {"scope": "uncensored", "pages": 1, "max_details": 1}},
        stats_out=stats,
    ))
    return items, stats


def _pending_count(sid: int) -> int:
    with db.session() as conn:
        return int(conn.execute(
            "SELECT COUNT(*) AS n FROM detail_pending WHERE source_id=?", (sid,)
        ).fetchone()["n"])


def test_numeric_date_style_query_is_not_loosened_but_detail_identity_accepts_exact_key():
    assert normalize_query("121626-001") is None
    assert normalize_query("112826_01") is None
    assert normalize_detail_code("121626-001") == "121626001"
    assert normalize_detail_code("112826_01") == "11282601"
    assert normalize_detail_code("１２１６２６－００１") == "121626001"
    assert normalize_detail_code("121626-001 extra") is None
    assert normalize_detail_code("1216260") is None
    assert normalize_detail_code("FC2-PPV-5009781") == "FC25009781"
    assert normalize_detail_code("300MIUM-1451") == "300MIUM1451"


@pytest.mark.parametrize("case", json.loads(FIXTURES.read_text()), ids=lambda c: c["id"])
def test_shared_identity_fixture_matrix(case: dict):
    detail = LexborHTMLParser(case["dom"])
    result = sites_javdb._detail_identity_result(detail, case["code_key"])
    assert result.status == case["expected_status"]
    assert result.evidence == case["expected_evidence"]


def test_numeric_detail_with_panel_label_is_matched_and_commits_pending(monkeypatch):
    sid = 7721
    list_html = _list_html("121626-001", "合成标题")
    detail_html = _detail_html("121626-001", panel="121626-001")
    calls: list[dict] = []
    monkeypatch.setattr(repo, "set_rating", lambda *a, **k: calls.append(k))
    items, stats = _fetch(monkeypatch, list_html=list_html, detail_html=detail_html, sid=sid)
    assert [i["code"] for i in items] == ["121626-001"]
    assert stats["details_success"] == 1
    assert stats["identity_matched"] == 1
    assert stats["identity_mismatched"] == 0
    assert stats["identity_evidence_panel_label"] == 1
    assert calls, "matched detail should still save its rating"
    assert _pending_count(sid) == 1
    sites_javdb.javdb_commit_success(sid, stats.get("_detail_success") or [])
    assert _pending_count(sid) == 0


def test_numeric_detail_title_prefix_without_panel_is_matched(monkeypatch):
    detail_html = _detail_html("112826_01", panel=None, title="112826_01 合成标题")
    items, stats = _fetch(
        monkeypatch,
        list_html=_list_html("112826_01", "合成标题"),
        detail_html=detail_html,
        sid=7722,
    )
    assert len(items) == 1
    assert stats["identity_matched"] == 1
    assert stats["identity_evidence_title_prefix"] == 1


def test_other_panel_code_is_mismatched_keeps_pending_and_never_writes_rating(monkeypatch):
    sid = 7723
    calls: list[dict] = []
    monkeypatch.setattr(repo, "set_rating", lambda *a, **k: calls.append(k))
    detail_html = _detail_html("SSIS-002", panel="SSIS-002", title="SSIS-002 合成标题")
    items, stats = _fetch(
        monkeypatch,
        list_html=_list_html("SSIS-001", "合成标题"),
        detail_html=detail_html,
        sid=sid,
    )
    assert items == []
    assert stats["details_success"] == 0
    assert stats["details_failed"] == 1
    assert stats["identity_mismatched"] == 1
    assert stats["identity_evidence_panel_label"] == 1
    assert stats.get("identity_matched", 0) == 0
    assert calls == []
    sites_javdb.javdb_commit_success(sid, stats.get("_detail_success") or [])
    assert _pending_count(sid) == 1


def test_unreadable_identity_is_structure_unknown_not_mismatch(monkeypatch):
    sid = 7724
    calls: list[dict] = []
    monkeypatch.setattr(repo, "set_rating", lambda *a, **k: calls.append(k))
    detail_html = _detail_html("", panel=None, title="合成标题", extra='<div class="panel-block"><strong>片商:</strong><span class="value">合成</span></div>')
    items, stats = _fetch(
        monkeypatch,
        list_html=_list_html("IPX-123", "合成标题"),
        detail_html=detail_html,
        sid=sid,
    )
    assert items == []
    assert stats["details_failed"] == 1
    assert stats["detail_structure_unknown"] == 1
    assert stats["identity_unreadable"] == 1
    assert stats.get("identity_mismatch", 0) == 0
    assert stats.get("identity_mismatched", 0) == 0
    assert calls == []
    sites_javdb.javdb_commit_success(sid, stats.get("_detail_success") or [])
    assert _pending_count(sid) == 1


def test_permission_page_wins_over_other_panel_code_and_keeps_pending(monkeypatch):
    sid = 7725
    detail_html = _detail_html(
        "SSIS-002",
        panel="SSIS-002",
        title="登录",
        extra='<form action="/login"><input type="password" name="password"><button type="submit">登录</button></form>',
    )
    items, stats = _fetch(
        monkeypatch,
        list_html=_list_html("SSIS-001", "合成标题"),
        detail_html=detail_html,
        sid=sid,
    )
    assert items == []
    assert stats["details_failed"] == 1
    assert stats["detail_permission_denied"] == 1
    assert stats.get("identity_mismatched", 0) == 0
    assert stats.get("identity_unreadable", 0) == 0
    sites_javdb.javdb_commit_success(sid, stats.get("_detail_success") or [])
    assert _pending_count(sid) == 1


def test_identity_stats_are_whitelisted_and_no_claim_or_url_leaks():
    clean = json.loads(sources._safe_stats({
        "identity_matched": 2,
        "identity_mismatched": 1,
        "identity_unreadable": 3,
        "identity_evidence_panel_label": 2,
        "identity_evidence_title_prefix": 1,
        "identity_evidence_canonical": 0,
        "identity_evidence_structured_attribute": 0,
        "raw_html": "<html>",
        "claimed": "http://user:pass@example.invalid/v/x?token=secret",
    }))
    assert clean["identity_matched"] == 2
    assert clean["identity_mismatched"] == 1
    assert clean["identity_unreadable"] == 3
    assert clean["identity_evidence_panel_label"] == 2
    assert "raw_html" not in clean and "claimed" not in clean
