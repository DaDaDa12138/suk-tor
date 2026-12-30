"""Field-level 4xx validation for settings and source params."""
from __future__ import annotations

import asyncio
from typing import Any

import httpx

from app import db, settings_store
from app.main import app


def call(method: str, path: str, **kwargs: Any) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://suk.test") as c:
            return await c.request(method, path, **kwargs)
    return asyncio.run(run())


def test_invalid_numeric_settings_return_field_level_400() -> None:
    old = settings_store.get("feed.interval_sec")
    try:
        bad = call("PUT", "/api/settings", json={"feed.interval_sec": "not-a-number"})
        assert bad.status_code == 400, bad.text
        assert "feed.interval_sec" in bad.json()["detail"]
        assert settings_store.get("feed.interval_sec") == old

        bad_float = call("PUT", "/api/settings", json={"cover.delay_sec": "not-a-float"})
        assert bad_float.status_code == 400, bad_float.text
        assert "cover.delay_sec" in bad_float.json()["detail"]

        good = call("PUT", "/api/settings", json={"feed.interval_sec": "600"})
        assert good.status_code == 200 and good.json()["settings"]["feed.interval_sec"] == 600
    finally:
        settings_store.set_many({"feed.interval_sec": old if old is not None else 600})


def test_non_object_source_params_return_400_without_creating_source() -> None:
    url = "https://validation.example/rss"
    for bad_params in ("not-an-object", ["not", "an", "object"]):
        r = call("POST", "/api/sources", json={"kind": "rss", "url": url, "params": bad_params})
        assert r.status_code == 400, r.text
        assert "params" in r.json()["detail"]
    listed = call("GET", "/api/sources").json()["items"]
    assert not any(item["url"] == url for item in listed)

    # Missing params remains valid for legacy/simple source creation.
    created = call("POST", "/api/sources", json={"kind": "rss", "url": url, "name": "valid"})
    assert created.status_code == 200, created.text
    sid = created.json()["source"]["id"]
    deleted = call("DELETE", f"/api/sources/{sid}")
    assert deleted.status_code == 200


def test_rule_scan_rejects_invalid_limit_and_rule_id_without_full_fallback() -> None:
    from app import rules

    saved = rules.save_rule({"name": "synthetic scan boundary", "pattern": "ZZZ-999"})
    rid = int(saved["id"])
    try:
        with db.session() as conn:
            hits_before = conn.execute("SELECT COUNT(*) AS c FROM rule_hits").fetchone()["c"]
        for bad_limit in ("abc", 0, -1, 1.5, True, "1e999", "9" * 5000):
            r = call("POST", "/api/rules/scan", json={"limit": bad_limit})
            assert r.status_code == 400, (bad_limit, r.text)
            assert "limit" in r.json()["detail"]
        for bad_rule in (0, -2, "abc", 1.5, True, "1e999", "9" * 5000):
            r = call("POST", "/api/rules/scan", json={"rule_id": bad_rule, "limit": 5})
            assert r.status_code == 400, (bad_rule, r.text)
            assert "rule_id" in r.json()["detail"]
        with db.session() as conn:
            assert conn.execute("SELECT COUNT(*) AS c FROM rule_hits").fetchone()["c"] == hits_before

        # Missing/None rule_id keeps the full-scan entry; valid existing range works.
        for body in ({}, {"limit": 5}, {"limit": "5", "rule_id": None}):
            r = call("POST", "/api/rules/scan", json=body)
            assert r.status_code == 200 and r.json()["ok"] is True, r.text
        single = call("POST", "/api/rules/scan", json={"limit": 5, "rule_id": rid})
        assert single.status_code == 200 and single.json()["ok"] is True, single.text
        single_str = call("POST", "/api/rules/scan", json={"limit": 5, "rule_id": str(rid)})
        assert single_str.status_code == 200 and single_str.json()["ok"] is True
    finally:
        rules.delete_rule(rid)


def _raw_json_call(payload: str) -> httpx.Response:
    return call(
        "PUT", "/api/settings",
        content=payload.encode("utf-8"),
        headers={"content-type": "application/json"},
    )


def test_non_finite_numeric_settings_are_field_level_400_without_writes() -> None:
    cases = [
        ("feed.interval_sec", "1e999"),
        ("feed.interval_sec", "Infinity"),
        ("feed.interval_sec", "NaN"),
        ("cover.delay_sec", "1e999"),
        ("cover.delay_sec", "Infinity"),
        ("cover.delay_sec", "NaN"),
        ("translate.delay_sec", "1e999"),
        ("translate.delay_sec", "NaN"),
    ]
    for key, raw in cases:
        old = settings_store.get(key)
        r = _raw_json_call('{"%s": %s}' % (key, raw))
        assert r.status_code == 400, (key, raw, r.text)
        assert key in r.json()["detail"]
        assert settings_store.get(key) == old
    # Supported finite values remain accepted.
    old_cover = settings_store.get("cover.delay_sec")
    old_translate = settings_store.get("translate.delay_sec")
    try:
        ok_cover = call("PUT", "/api/settings", json={"cover.delay_sec": 1.5})
        assert ok_cover.status_code == 200 and ok_cover.json()["settings"]["cover.delay_sec"] == 1.5
        ok_tr = call("PUT", "/api/settings", json={"translate.delay_sec": "2.5"})
        assert ok_tr.status_code == 200 and ok_tr.json()["settings"]["translate.delay_sec"] == 2.5
    finally:
        settings_store.set_many({"cover.delay_sec": old_cover, "translate.delay_sec": old_translate})


def test_numeric_settings_reject_boolean_but_keep_bool_switches() -> None:
    numeric_cases = [
        ("feed.interval_sec", True),
        ("feed.interval_sec", False),
        ("cover.delay_sec", True),
        ("cover.delay_sec", False),
        ("translate.delay_sec", True),
        ("translate.delay_sec", False),
    ]
    for key, value in numeric_cases:
        old = settings_store.get(key)
        r = call("PUT", "/api/settings", json={key: value})
        assert r.status_code == 400, (key, value, r.text)
        assert key in r.json()["detail"]
        assert settings_store.get(key) == old

    # Boolean switches remain legal; finite numeric strings remain legal.
    old_switch = settings_store.get("gallery.enabled")
    old_int = settings_store.get("feed.interval_sec")
    old_float = settings_store.get("cover.delay_sec")
    try:
        switched = call("PUT", "/api/settings", json={"gallery.enabled": False})
        assert switched.status_code == 200
        assert switched.json()["settings"]["gallery.enabled"] is False
        good_int = call("PUT", "/api/settings", json={"feed.interval_sec": "600"})
        assert good_int.status_code == 200 and good_int.json()["settings"]["feed.interval_sec"] == 600
        good_float = call("PUT", "/api/settings", json={"cover.delay_sec": "1.5"})
        assert good_float.status_code == 200 and good_float.json()["settings"]["cover.delay_sec"] == 1.5
    finally:
        settings_store.set_many({
            "gallery.enabled": old_switch,
            "feed.interval_sec": old_int,
            "cover.delay_sec": old_float,
        })
