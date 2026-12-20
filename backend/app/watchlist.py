"""我的关注：按 canonical code 订阅作品更新（纯本地，无抓取副作用）。

事件只来自已保存的 library 证据：
- 新版本：torrents.first_seen
- 已有版本新增来源：source_items.first_at（严格晚于该 hash 的 first_seen）
读状态保存精确边界：read_through + read_keys（同一秒内的已读事件键）。
新事件即使与已读边界同一秒，只要键不在 read_keys 中仍算未读。
"""
from __future__ import annotations

import json
import time
from typing import Any, Iterable

from . import db, redact
from .numbering import normalize_query
from .repo import DONE_STATUSES

_STATUS_SQL = "(" + ", ".join("'" + name + "'" for name in DONE_STATUSES) + ")"
_KIND_LABEL = {"new_version": "新增版本", "new_relation": "新增来源"}


def watch_codes(user: str) -> set[str]:
    """Canonical codes followed by one user (for server-side 只看关注 filter)."""
    if not user:
        return set()
    with db.session() as conn:
        rows = conn.execute(
            "SELECT code_key FROM work_watchlist WHERE user=?", (str(user),)
        ).fetchall()
    return {str(r["code_key"]) for r in rows}


def canonical_code(value: str) -> str:
    raw = str(value or "").strip()
    key = normalize_query(raw) or raw.upper()
    if not key or key.startswith("h:"):
        raise ValueError("该条目没有可靠番号，不能关注")
    return key


def _state(row: Any) -> dict[str, Any]:
    try:
        keys = json.loads(row["read_keys"] or "[]")
        if not isinstance(keys, list):
            keys = []
    except (ValueError, TypeError, json.JSONDecodeError):
        keys = []
    return {
        "followed_at": int(row["followed_at"] or 0),
        "read_through": int(row["read_through"] or 0),
        "read_keys": [str(k) for k in keys],
        "updated_at": int(row["updated_at"] or 0),
    }


def _boundary(state: dict[str, Any]) -> int:
    return max(int(state.get("followed_at") or 0), int(state.get("read_through") or 0))


def _is_read(event: dict[str, Any], state: dict[str, Any]) -> bool:
    at = int(event.get("at") or 0)
    boundary = _boundary(state)
    if at < boundary:
        return True
    if at == boundary and event["key"] in set(state.get("read_keys") or []):
        return True
    return False


def _event_row(row: Any, kind: str, at: int, key: str, source_id: int | None,
               source_name: Any, source_kind: Any, size_bytes: int,
               size_conflict: int = 0) -> dict[str, Any]:
    downloaded = bool(row["downloaded"])
    status = row["download_status"]
    title = row["title"] or row["code"] or row["code_key"]
    return {
        "key": key,
        "kind": kind,
        "kind_label": _KIND_LABEL.get(kind, kind),
        "at": int(at or 0),
        "infohash": str(row["infohash"] or "").lower(),
        "code_key": row["code_key"],
        "code": row["code"] or row["code_key"],
        "title": title,
        "size_bytes": int(size_bytes or 0),
        "size_conflict": int(size_conflict or 0),
        "source_id": int(source_id) if source_id else None,
        "source_name": redact.sanitize_error(str(source_name or ""), limit=80) or None,
        "source_kind": source_kind or "",
        "cover_path": row["cover_path"] or "",
        "cover_status": row["cover_status"] or "",
        "downloaded": downloaded,
        "download_status": status,
        "code_downloaded": bool(row["code_downloaded"]),
        "relation": "new_version" if kind == "new_version" else "new_relation",
    }


def events_for_code(code_key: str, conn: Any | None = None) -> list[dict[str, Any]]:
    """All watch events for a code, newest first, deduped by stable event key."""
    own = conn is None
    ctx = db.session() if own else None
    if own:
        conn = ctx.__enter__()
    try:
        rows = conn.execute(
            f"""SELECT t.infohash, t.code_key, t.code, t.title, t.title_zh, t.size_bytes,
                       t.first_seen, t.cover_path, t.cover_status, t.source_id,
                       ts.name AS owner_source_name, ts.kind AS owner_source_kind,
                       si.source_id AS rel_source_id, si.first_at AS rel_first_at,
                       si.size_bytes AS rel_size_bytes, si.size_conflict AS rel_size_conflict,
                       s.name AS rel_source_name, s.kind AS rel_source_kind,
                       s.enabled AS rel_source_enabled,
                       (SELECT d.status FROM download_log d WHERE d.infohash=t.infohash
                         ORDER BY d.added_at DESC, d.rowid DESC LIMIT 1) AS download_status,
                       EXISTS(SELECT 1 FROM download_log d WHERE d.infohash=t.infohash
                               AND d.status IN {_STATUS_SQL}) AS downloaded,
                       EXISTS(SELECT 1 FROM downloaded_codes dc
                               WHERE dc.code_key=t.code_key) AS code_downloaded
                  FROM torrents t
                  LEFT JOIN sources ts ON ts.id=t.source_id
                  LEFT JOIN source_items si ON si.infohash=t.infohash
                  LEFT JOIN sources s ON s.id=si.source_id
                 WHERE t.code_key=?
                 ORDER BY t.first_seen DESC, t.infohash ASC""",
            (code_key,),
        ).fetchall()
        out: dict[str, dict[str, Any]] = {}
        for row in rows:
            first_seen = int(row["first_seen"] or 0)
            if first_seen > 0:
                key = "v:" + str(row["infohash"]).lower()
                out.setdefault(key, _event_row(
                    row, "new_version", first_seen, key, row["source_id"],
                    row["owner_source_name"], row["owner_source_kind"],
                    int(row["size_bytes"] or 0),
                ))
            rel_at = int(row["rel_first_at"] or 0)
            rel_sid = int(row["rel_source_id"] or 0)
            # 初始入库关系不是「新增来源」；只有晚于该 hash 首次入库的来源才算事件。
            if rel_sid and rel_at > first_seen:
                key = f"r:{str(row['infohash']).lower()}:{rel_sid}"
                out.setdefault(key, _event_row(
                    row, "new_relation", rel_at, key, rel_sid,
                    row["rel_source_name"], row["rel_source_kind"],
                    int(row["rel_size_bytes"] or row["size_bytes"] or 0),
                    int(row["rel_size_conflict"] or 0),
                ))
        return sorted(out.values(), key=lambda e: (-int(e["at"]), e["kind"], e["infohash"], e["key"]))
    finally:
        if own:
            ctx.__exit__(None, None, None)


def _watch_row(conn: Any, user: str, code_key: str) -> Any:
    return conn.execute(
        "SELECT * FROM work_watchlist WHERE user=? AND code_key=?", (user, code_key)
    ).fetchone()


def get_watch(user: str, code_key: str) -> dict[str, Any] | None:
    with db.session() as conn:
        row = _watch_row(conn, user, code_key)
        if not row:
            return None
        state = _state(row)
        events = events_for_code(code_key, conn)
        return {"followed": True, "code_key": code_key, "state": state,
                "events": [dict(e, read=_is_read(e, state)) for e in events]}


def follow(user: str, code_key: str) -> dict[str, Any]:
    now = int(time.time())
    with db.session() as conn:
        exists = conn.execute(
            "SELECT 1 FROM torrents WHERE code_key=? AND code_key NOT LIKE 'h:%' LIMIT 1",
            (code_key,),
        ).fetchone()
        if not exists:
            raise LookupError("没有找到这个番号的入库记录，不能关注")
        row = _watch_row(conn, user, code_key)
        created = False
        if not row:
            # 关注前同一秒已存在的事件视为基线已读；之后同秒新增的事件仍会未读。
            baseline = [e["key"] for e in events_for_code(code_key, conn) if int(e["at"]) == now]
            conn.execute(
                """INSERT INTO work_watchlist(user, code_key, followed_at, read_through, read_keys, updated_at)
                   VALUES (?,?,?,?,?,?)""",
                (user, code_key, now, now, json.dumps(baseline), now),
            )
            created = True
            row = _watch_row(conn, user, code_key)
        state = _state(row)
    return {"ok": True, "followed": True, "created": created, "code_key": code_key, "state": state}


def unfollow(user: str, code_key: str) -> dict[str, Any]:
    with db.session() as conn:
        cur = conn.execute(
            "DELETE FROM work_watchlist WHERE user=? AND code_key=?", (user, code_key)
        )
        return {"ok": True, "followed": False, "removed": bool(cur.rowcount), "code_key": code_key}


def mark_read(user: str, code_key: str, keys: Iterable[dict[str, Any]]) -> dict[str, Any]:
    wanted: dict[str, int] = {}
    for item in keys:
        key = str(item.get("key") or "")
        try:
            at = int(item.get("at") or 0)
        except (TypeError, ValueError):
            at = 0
        if key:
            wanted[key] = at
    if not wanted:
        raise ValueError("没有指定要标记已阅的事件")
    with db.session() as conn:
        row = _watch_row(conn, user, code_key)
        if not row:
            raise LookupError("尚未关注这个作品")
        state = _state(row)
        previous = {"read_through": state["read_through"], "read_keys": state["read_keys"]}
        events = {e["key"]: e for e in events_for_code(code_key, conn)}
        unknown = [k for k in wanted if k not in events]
        if unknown:
            raise ValueError("事件不存在或已不在当前数据中：" + unknown[0])
        max_at = max(int(events[k]["at"]) for k in wanted)
        old_boundary = _boundary(state)
        new_boundary = max(old_boundary, max_at)
        old_keys = set(state["read_keys"]) if new_boundary == old_boundary else set()
        add_keys = {k for k, at in wanted.items() if int(events[k]["at"]) == new_boundary}
        new_keys = sorted(old_keys | add_keys)
        conn.execute(
            "UPDATE work_watchlist SET read_through=?, read_keys=?, updated_at=? WHERE user=? AND code_key=?",
            (new_boundary, json.dumps(new_keys), int(time.time()), user, code_key),
        )
        state = {"followed_at": state["followed_at"], "read_through": new_boundary,
                 "read_keys": new_keys, "updated_at": int(time.time())}
        unread = [e for e in events.values() if not _is_read(e, state)]
        return {"ok": True, "code_key": code_key, "state": state,
                "previous": previous, "unread": len(unread)}


def restore_read(user: str, code_key: str, state: dict[str, Any]) -> dict[str, Any]:
    with db.session() as conn:
        row = _watch_row(conn, user, code_key)
        if not row:
            raise LookupError("尚未关注这个作品")
        try:
            read_through = max(0, int(state.get("read_through") or 0))
            keys = state.get("read_keys") or []
            if not isinstance(keys, list):
                keys = []
            clean = sorted({str(k) for k in keys if isinstance(k, str)})[:10000]
        except (TypeError, ValueError) as exc:
            raise ValueError("撤销状态格式不正确") from exc
        conn.execute(
            "UPDATE work_watchlist SET read_through=?, read_keys=?, updated_at=? WHERE user=? AND code_key=?",
            (read_through, json.dumps(clean), int(time.time()), user, code_key),
        )
        return {"ok": True, "code_key": code_key,
                "state": {"read_through": read_through, "read_keys": clean}}


def unread_summary(user: str) -> dict[str, Any]:
    with db.session() as conn:
        rows = conn.execute(
            "SELECT * FROM work_watchlist WHERE user=?", (user,)
        ).fetchall()
    works = events = versions = relations = latest = 0
    for row in rows:
        state = _state(row)
        unread = [e for e in events_for_code(row["code_key"]) if not _is_read(e, state)]
        if unread:
            works += 1
            events += len(unread)
            versions += sum(1 for e in unread if e["kind"] == "new_version")
            relations += sum(1 for e in unread if e["kind"] == "new_relation")
            latest = max(latest, max(int(e["at"]) for e in unread))
    return {"works": works, "events": events, "new_versions": versions,
            "new_relations": relations, "latest_at": latest}


def _work_item(row: Any, state: dict[str, Any], trow: Any | None,
               events: list[dict[str, Any]]) -> dict[str, Any]:
    code_key = row["code_key"]
    unread = [e for e in events if not _is_read(e, state)]
    latest = events[0] if events else None
    # Representative display row: latest/primary version, not a new query per version.
    title = ""
    if trow is not None:
        title = (trow["work_title"] or trow["title_zh"] or trow["title"] or "")
    title = title or code_key
    code = (trow["code"] if trow is not None else "") or code_key
    downloaded = bool(trow["code_downloaded"]) if trow is not None else False
    status = None
    if trow is not None and "last_download_status" in trow.keys():
        status = trow["last_download_status"]
    return {
        "code_key": code_key,
        "code": code,
        "title": title,
        "title_zh": (trow["title_zh"] if trow is not None else None),
        "cover_path": (trow["cover_path"] if trow is not None else "") or "",
        "cover_status": (trow["cover_status"] if trow is not None else "") or "",
        "followed_at": state["followed_at"],
        "read_through": _boundary(state),
        "latest_at": int(latest["at"]) if latest else 0,
        "latest_event": latest,
        "unread_count": len(unread),
        "unread_versions": sum(1 for e in unread if e["kind"] == "new_version"),
        "unread_relations": sum(1 for e in unread if e["kind"] == "new_relation"),
        "event_count": len(events),
        "version_count": sum(1 for e in events if e["kind"] == "new_version"),
        "downloaded": downloaded,
        "download_status": status,
        "code_downloaded": downloaded,
        "missing": trow is None,
        "no_source": bool(trow is not None and not bool(trow["has_enabled_source"])),
    }


def list_works(user: str, *, tab: str = "all", q: str = "", sort: str = "updated",
               limit: int = 20, offset: int = 0) -> dict[str, Any]:
    limit = max(1, min(int(limit or 20), 50))
    offset = max(0, int(offset or 0))
    tab = tab if tab in ("all", "updates", "read") else "all"
    sort = sort if sort in ("updated", "followed") else "updated"
    with db.session() as conn:
        rows = conn.execute(
            "SELECT * FROM work_watchlist WHERE user=? ORDER BY followed_at DESC, code_key ASC",
            (user,),
        ).fetchall()
    if not rows:
        return {"items": [], "total": 0, "limit": limit, "offset": offset,
                "tab": tab, "sort": sort, "q": q, "summary": unread_summary(user)}
    codes = [r["code_key"] for r in rows]
    torrent_rows: dict[str, Any] = {}
    with db.session() as conn:
        for start in range(0, len(codes), 200):
            chunk = codes[start:start + 200]
            marks = ",".join("?" for _ in chunk)
            for tr in conn.execute(
                f"""SELECT t.*,
                           (SELECT d.status FROM download_log d WHERE d.infohash=t.infohash
                             ORDER BY d.added_at DESC, d.rowid DESC LIMIT 1) AS last_download_status,
                           EXISTS(SELECT 1 FROM download_log d WHERE d.infohash=t.infohash
                                   AND d.status IN {_STATUS_SQL}) AS code_downloaded,
                           EXISTS(SELECT 1 FROM downloaded_codes dc WHERE dc.code_key=t.code_key) AS ledger_downloaded,
                           (EXISTS(SELECT 1 FROM source_items sx JOIN sources s ON s.id=sx.source_id
                                    WHERE sx.infohash=t.infohash AND s.enabled=1)
                            OR EXISTS(SELECT 1 FROM sources s2 WHERE s2.id=t.source_id AND s2.enabled=1)
                           ) AS has_enabled_source
                      FROM torrents t
                     WHERE t.code_key IN ({marks})
                     ORDER BY t.code_key, t.is_primary DESC, t.seeders DESC, t.size_bytes DESC""",
                chunk,
            ).fetchall():
                torrent_rows.setdefault(tr["code_key"], tr)
    needle = (q or "").strip().lower()
    items = []
    for row in rows:
        state = _state(row)
        events = events_for_code(row["code_key"])
        item = _work_item(row, state, torrent_rows.get(row["code_key"]), events)
        item["downloaded"] = bool(item["downloaded"] or (
            torrent_rows.get(row["code_key"]) is not None
            and bool(torrent_rows[row["code_key"]]["ledger_downloaded"])
        ))
        item["code_downloaded"] = item["downloaded"]
        if tab == "updates" and not item["unread_count"]:
            continue
        if tab == "read" and item["unread_count"]:
            continue
        if needle:
            hay = " ".join(str(x or "") for x in (
                item["code_key"], item["code"], item["title"], item["title_zh"],
            )).lower()
            if needle not in hay:
                continue
        items.append(item)
    if sort == "followed":
        items.sort(key=lambda i: (-int(i["followed_at"]), i["code_key"]))
    else:
        items.sort(key=lambda i: (-int(i["latest_at"]), -int(i["followed_at"]), i["code_key"]))
    total = len(items)
    return {"items": items[offset:offset + limit], "total": total, "limit": limit,
            "offset": offset, "tab": tab, "sort": sort, "q": q,
            "summary": unread_summary(user)}


def events_page(user: str, code_key: str, *, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    with db.session() as conn:
        row = _watch_row(conn, user, code_key)
    if not row:
        raise LookupError("尚未关注这个作品")
    state = _state(row)
    events = [dict(e, read=_is_read(e, state)) for e in events_for_code(code_key)]
    limit = max(1, min(int(limit or 50), 100))
    offset = max(0, int(offset or 0))
    return {"code_key": code_key, "items": events[offset:offset + limit],
            "total": len(events), "limit": limit, "offset": offset, "state": state}
