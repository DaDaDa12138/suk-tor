"""发送历史：默认页只统计一次，筛选页保留当前用户的全量计数。"""

import asyncio
import logging

import httpx
import pytest

from app import auth, config, db, settings_store
from app.main import app


ROWS = [
    # request_id, user, code_key, status, created_at, updated_at
    ("req-1", "alice", "ABC001", "sent", 10, 50),
    ("req-2", "alice", "XYZ002", "sent", 20, 50),
    ("req-3", "alice", "ABC001", "failed", 30, 40),
    ("req-4", "alice", "ABC001", "in_progress", 5, 15),
    ("req-5", "alice", "XYZ002", "uncertain", 4, 16),
    ("req-6", "bob", "ABC001", "sent", 60, 60),
]
ALICE = ["req-5", "req-4", "req-2", "req-1", "req-3"]


@pytest.mark.parametrize("user, params, matches, global_total, counts", [
    ("alice", {}, ALICE, 5, 1),
    ("alice", {"limit": 2}, ALICE, 5, 1),
    ("alice", {"limit": 2, "offset": 2}, ALICE, 5, 1),
    ("alice", {"limit": 2, "offset": 4}, ALICE, 5, 1),
    ("alice", {"offset": 99}, ALICE, 5, 1),
    ("alice", {"status": "invalid", "request_ids": " , "}, ALICE, 5, 1),
    ("alice", {"status": "sent", "limit": 1}, ["req-2", "req-1"], 5, 2),
    ("alice", {"code_key": "ABC-001"}, ["req-4", "req-1", "req-3"], 5, 2),
    ("alice", {"request_ids": "req-1,req-4,req-6"}, ["req-4", "req-1"], 5, 2),
    ("alice", {"request_ids": "req-6"}, [], 5, 2),
    ("alice", {"status": "sent", "code_key": "ABC001", "offset": 1}, ["req-1"], 5, 2),
    ("alice", {"status": "sent", "code_key": "ABC001", "request_ids": "req-2,req-3,req-6"}, [], 5, 2),
    ("bob", {}, ["req-6"], 1, 1),
    ("bob", {"request_ids": "req-1,req-6"}, ["req-6"], 1, 2),
    ("empty", {}, [], 0, 1),
])
def test_operations_list(monkeypatch, tmp_path, user, params, matches, global_total, counts):
    _check_page(monkeypatch, tmp_path, ROWS, user, params, matches, global_total, counts)


ID_ROWS = [
    ("CAP8", "alice", "ABC001", "sent", 1, 1),  # 历史短编号
    ("CAP8-Ab_", "alice", "ABC001", "sent", 2, 2),
    ("req-a_01", "alice", "ABC001", "sent", 3, 3),
    ("Req-A_01", "alice", "XYZ002", "failed", 4, 4),
    ("legacy-1", "alice", "ABC001", "sent", 5, 5),
    ("LEGACY-1", "bob", "ABC001", "sent", 6, 6),
]


@pytest.mark.parametrize("user, ids, matches, filters", [
    ("alice", "CAP8", ["CAP8"], {}),
    ("alice", "CAP8-Ab_", ["CAP8-Ab_"], {}),
    ("alice", "cap8-ab_", [], {}),
    ("alice", "legacy-1", ["legacy-1"], {}),
    ("alice", "LEGACY-1", ["legacy-1"], {}),
    ("bob", "LEGACY-1", ["LEGACY-1"], {}),
    ("bob", "legacy-1,CAP8-Ab_", [], {}),
    ("alice", "req-a_01", ["req-a_01"], {}),
    ("alice", "Req-A_01", ["Req-A_01"], {}),
    ("alice", "REQ-A_01", ["req-a_01"], {}),
    ("alice", " Req-A_01, ,req-a_01,Req-A_01,REQ-A_01 ", ["Req-A_01", "req-a_01"], {}),
    # 精确编号已存在，筛选不符时不能改为返回另一条记录。
    ("alice", "Req-A_01", [], {"status": "sent"}),
    ("alice", "Req-A_01", [], {"code_key": "abc-001"}),
    ("alice", "missing," * 39 + "CAP8-Ab_,legacy-1", ["CAP8-Ab_"], {}),
    *[("alice", "Req-A_01,CAP8-Ab_,LEGACY-1,CAP8-Ab_", ["legacy-1", "CAP8-Ab_"],
       {"status": "sent", "code_key": "abc-001", "limit": 1, "offset": offset}) for offset in (0, 1, 2)],
])
def test_operations_request_ids(monkeypatch, tmp_path, user, ids, matches, filters):
    _check_page(monkeypatch, tmp_path, ID_ROWS, user, {"request_ids": ids, **filters}, matches,
                5 if user == "alice" else 1, 2)


def _check_page(monkeypatch, tmp_path, rows, user, params, matches, global_total, counts):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "history.db")
    db.init_db()
    settings_store.set_many({"auth.enabled": False})
    monkeypatch.setattr(auth, "current_user", lambda request: user)
    with db.session() as conn:
        conn.executemany(
            "INSERT INTO smart_operations(request_id,user,code_key,status,created_at,updated_at,fingerprint,mode) "
            "VALUES(?,?,?,?,?,?,'test','work')", rows,
        )

    statements = []
    connect = db.connect

    def traced_connect():
        conn = connect()
        conn.set_trace_callback(statements.append)
        return conn

    monkeypatch.setattr(db, "connect", traced_connect)

    async def get_page():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://suk.test") as client:
            return await client.get("/api/downloads/smart/operations", params=params)

    response = asyncio.run(get_page())
    queries = [s for s in statements if "smart_operations" in s.lower()]
    logging.info("%s %s %s %s", user, response.request.url, response.status_code, response.text)
    logging.info("SQL %s", queries)
    assert response.status_code == 200
    body = response.json()
    limit, offset = params.get("limit", 30), params.get("offset", 0)
    items = body.pop("items")
    assert body == {"ok": True, "total": len(matches), "global_total": global_total, "limit": limit, "offset": offset}
    assert [item["request_id"] for item in items] == matches[offset:offset + limit]
    for item in items:
        assert set(item) == {
            "request_id", "status", "stage", "submit_disposition", "mode", "code_key", "infohash",
            "created_at", "updated_at", "check_at", "resolved_at", "selected", "target", "summary",
            "result", "error", "policy_version",
        }
    assert len(queries) == counts + 1, queries
    assert sum("COUNT(" in q.upper() for q in queries) == counts
