#!/usr/bin/env python3
"""Synthetic feed benchmark: SQL count/rows, overlay, recommendation, serialize, HTTP.

Usage:
  python scripts/bench_feed.py --repo /path/to/suk --n 22000 --build
  python scripts/bench_feed.py --repo /tmp/suk-bench-base --n 22000 --samples 30

Fixture is generated with the *current* schema and copied per run; both baseline and
candidate read identical data. Read-only: no sends, no qBittorrent, no network.
"""
from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import os
import pathlib
import shutil
import sqlite3
import statistics
import sys
import tempfile
import time

BASE = pathlib.Path(__file__).resolve().parents[1]


def _size_bytes(v: int) -> int:
    if v % 17 == 0:
        return 0
    if v % 19 == 0:
        return None
    if v % 11 == 0:
        return 512 * 1024 * 1024
    if v % 13 == 0:
        return 12 * 1024 * 1024 * 1024
    return (4 + (v % 7)) * 1024 * 1024 * 1024 + (v % 3) * 512 * 1024 * 1024


def build_fixture(path: pathlib.Path, n: int, schema_repo: pathlib.Path) -> None:
    if path.exists():
        path.unlink()
    data = path.parent / (path.stem + "-init")
    if data.exists():
        shutil.rmtree(data)
    data.mkdir(parents=True)
    env = dict(os.environ)
    env["SUK_DATA_DIR"] = str(data)
    code = "import sys; sys.path.insert(0, %r); from app import db; db.init_db()" % str(schema_repo / "backend")
    import subprocess
    subprocess.run([sys.executable, "-c", code], check=True, env=env)
    src = data / "suk.db"
    shutil.move(str(src), str(path))
    shutil.rmtree(data)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA synchronous=OFF")
    now = int(time.time())
    conn.executemany(
        "INSERT INTO sources(id,name,url,enabled,kind,created_at,last_ok,last_run) VALUES(?,?,?,?,?,?,?,?)",
        [
            (1, "JavDB 合成主源", "https://javdb.invalid", 1, "javdb", now, now, now),
            (2, "JavDB 合成备用", "https://javdb2.invalid", 1, "javdb", now, now, now),
            (3, "Nyaa 合成源", "https://nyaa.invalid", 1, "nyaa", now, now, now),
        ],
    )
    works = max(1, int(n / 1.62))
    rows, items, sites, ratings = [], [], [], []
    for w in range(works):
        code = f"MAT{w:05d}"
        versions = 1 + (1 if w % 3 == 0 else 0) + (1 if w % 7 == 0 else 0)
        if w % 5 == 0:
            ratings.append((code, 3.5 + (w % 15) / 10.0, 10 + w % 300, "ok", f"https://javdb.invalid/t/{w}", now - 3600, 1, None))
        for v in range(versions):
            infohash = hashlib.sha1(f"{w}-{v}".encode()).hexdigest()
            size = _size_bytes(w * 3 + v)
            source_id = 1 if w % 9 else (2 if w % 2 else 3)
            published = now - ((w * 37 + v * 101) % (400 * 86400)) - 3600
            first_seen = published + (v * 600)
            title = f"[合成数据] {code} sample release {v} {w}"
            rows.append((
                infohash, title, title, f"https://javdb.invalid/v/{w}-{v}", f"https://example.invalid/{infohash}.torrent",
                "magnet:?xt=urn:btih:" + infohash, "cat" + str(w % 6), "合成分类", "", code, code,
                size or 0, (w * 13 + v * 7) % 100, (w * 3 + v) % 20, (w * 7) % 500,
                published, published, published, published, "", "source_published", "second", "source",
                1 if w % 4 else 0, 1 if w % 11 else 0, "synthetic", f"https://img.invalid/{w}.jpg", "", "ok", 0,
                "[]", "idle", None, "", "tagA,tagB", "Maker" + str(w % 30), "[]", now, None,
                None, None, "", "[]", now, first_seen, first_seen, None, title, "done", now, 0, "", "",
                1, code, first_seen, source_id, w, published,
            ))
            items.append((source_id, infohash, published, published, title, f"https://javdb.invalid/v/{w}-{v}", size, "magnet:?xt=urn:btih:" + infohash, "", title, "source_published", "second", "source", 0))
        if w % 9:
            sites.append((code, 1 if w % 3 else 2, w, now - (w % 20) * 3600, now - (w % 30) * 86400, "cat" + str(w % 6), "合成分类", now - (w % 45) * 86400))
    conn.executemany(
        "INSERT INTO torrents(infohash,title,work_title,view_url,torrent_url,magnet,category_id,category_name,source_scope,code,code_key,"
        "size_bytes,seeders,leechers,completed,published_at,source_posted_at,torrent_posted_at,source_published_at,version_tags,time_kind,time_precision,time_source,"
        "trusted,remake,submitter,cover_url,cover_path,cover_status,cover_attempts,gallery_json,gallery_status,gallery_at,desc_text,tags,maker,samples,meta_at,viewed_at,"
        "cover_w,cover_h,cover_hash,files_json,detail_at,first_seen,last_seen,peers_at,title_zh,title_zh_status,title_zh_at,title_zh_attempts,title_src_hash,payload_key,"
        "is_primary,primary_key,sort_added,source_id,site_rank,site_rank_at) VALUES(" + ",".join("?" for _ in rows[0]) + ")",
        rows,
    )
    conn.executemany("INSERT INTO source_items(source_id,infohash,first_at,posted_at,title,url,size_bytes,magnet,version_tags,work_title,time_kind,time_precision,time_source,size_conflict) VALUES(" + ",".join("?" for _ in items[0]) + ")", items)
    conn.executemany("INSERT INTO site_codes(code_key,source_id,site_rank,site_rank_at,first_at,category_id,category_name,release_at) VALUES(?,?,?,?,?,?,?,?)", sites)
    conn.executemany("INSERT INTO code_ratings(code_key,score,votes,status,url,at,attempts,error) VALUES(?,?,?,?,?,?,?,?)", ratings)
    conn.commit()
    conn.execute("ANALYZE")
    conn.commit()
    conn.close()


SCENARIOS = {
    "default": dict(preferred="", days=0, all_versions=False, source_id=0, sort="date"),
    "30d": dict(preferred="", days=30, all_versions=False, source_id=0, sort="date"),
    "all_versions": dict(preferred="", days=0, all_versions=True, source_id=0, sort="date"),
    "preferred": dict(preferred="preferred", days=0, all_versions=False, source_id=0, sort="date"),
    "source": dict(preferred="", days=0, all_versions=False, source_id=1, sort="date"),
    "rating": dict(preferred="", days=0, all_versions=False, source_id=0, sort="rating"),
}


def run(repo: pathlib.Path, fixture: pathlib.Path, scenario: str, samples: int, warmup: int):
    sc = SCENARIOS[scenario]
    data = pathlib.Path(tempfile.mkdtemp(prefix="suk-bench-run-"))
    shutil.copy(fixture, data / "suk.db")
    dbc = sqlite3.connect(data / "suk.db")
    dbc.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('auth.enabled','false',?)", (int(time.time()),))
    dbc.commit()
    dbc.close()
    os.environ["SUK_DATA_DIR"] = str(data)
    os.environ["SUK_WORKERS"] = "0"
    sys.path.insert(0, str(repo / "backend"))
    from app import config as app_config, repo, repo_list, selector
    from app.api import feed
    from app.main import app
    from fastapi.testclient import TestClient
    # Modules stay imported across scenarios in this process; point the shared
    # config at this run's copied DB (db.connect reads config.DB_PATH each time).
    app_config.DB_PATH = str(data / "suk.db")
    conn = sqlite3.connect(fixture)
    dist = {
        "torrents": conn.execute("SELECT COUNT(*) FROM torrents").fetchone()[0],
        "codes": conn.execute("SELECT COUNT(DISTINCT code_key) FROM torrents WHERE code_key IS NOT NULL").fetchone()[0],
        "sources": conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0],
        "null_size": conn.execute("SELECT COUNT(*) FROM torrents WHERE size_bytes=0").fetchone()[0],
        "over_10g": conn.execute("SELECT COUNT(*) FROM torrents WHERE size_bytes>=10737418240").fetchone()[0],
    }
    conn.close()
    client = TestClient(app)
    params = {"limit": 48, "sort": sc["sort"]}
    if sc["preferred"]:
        params["preferred"] = sc["preferred"]
    if sc["days"]:
        params["days"] = sc["days"]
    if sc["all_versions"]:
        params["all_versions"] = "true"
    if sc["source_id"]:
        params["source_id"] = sc["source_id"]
    now = int(time.time())
    result = {"scenario": scenario, "rows": None, "total": None, "dist": dist}

    def once(measure: bool):
        t0 = time.perf_counter()
        lt_kwargs = dict(
            page=1, limit=48, sort=sc["sort"], preferred=sc["preferred"], days=sc["days"],
            all_versions=sc["all_versions"], source_id=sc["source_id"],
            code_source_id=sc["source_id"],
        )
        if "window_anchor" in inspect.signature(repo_list.list_torrents).parameters:
            lt_kwargs["window_anchor"] = now if sc["days"] else 0
        rows, total = repo_list.list_torrents(**lt_kwargs)
        sql_t = time.perf_counter() - t0
        breakdown = dict(getattr(repo_list, "LAST_BREAKDOWN", {}))
        t1 = time.perf_counter()
        repo.apply_source_evidence(rows, sc["source_id"] or None)
        keys = [r["code_key"] for r in rows if r.get("code_key")]
        versions = repo.versions_for_codes(keys, sc["source_id"] or None)
        scoped_count = 0
        best = None
        for r in rows:
            if r.get("code_key") in versions:
                sv_kwargs = dict(
                    preferred=sc["preferred"], days=sc["days"],
                    source_id=sc["source_id"], sort=sc["sort"], now=now,
                )
                if "window_anchor" in inspect.signature(selector.scope_versions).parameters:
                    sv_kwargs["window_anchor"] = now if sc["days"] else 0
                scoped = selector.scope_versions(versions[r["code_key"]], **sv_kwargs)
                scoped_count += len(scoped)
                if not sc["all_versions"]:
                    best = selector.static_best(scoped)
        overlay_t = time.perf_counter() - t1
        t2 = time.perf_counter()
        for r in rows:
            if r.get("code_key") in versions:
                selector.static_best(selector.scope_versions(versions[r["code_key"]], **sv_kwargs))
        selector.source_options([r for rs in versions.values() for r in rs])
        rec_t = time.perf_counter() - t2
        t3 = time.perf_counter()
        blob = json.dumps([feed.serialize(r) for r in rows])
        ser_t = time.perf_counter() - t3
        t4 = time.perf_counter()
        resp = client.get("/api/feed", params=params)
        http_t = time.perf_counter() - t4
        assert resp.status_code == 200, resp.text[:200]
        return {
            "sql_ms": sql_t * 1000, "count_ms": breakdown.get("count_ms"), "rows_ms": breakdown.get("rows_ms"),
            "site_ms": breakdown.get("site_ms"), "overlay_ms": overlay_t * 1000, "recommend_ms": rec_t * 1000,
            "serialize_ms": ser_t * 1000, "http_ms": http_t * 1000,
            "rows": len(rows), "total": total, "scoped": scoped_count, "serialized_bytes": len(blob),
        }

    for _ in range(warmup):
        once(False)
    vals = [once(True) for _ in range(samples)]
    result["rows"] = vals[-1]["rows"]
    result["total"] = vals[-1]["total"]
    result["scoped"] = vals[-1]["scoped"]
    result["serialized_bytes"] = vals[-1]["serialized_bytes"]
    keys = ["sql_ms", "count_ms", "rows_ms", "site_ms", "overlay_ms", "recommend_ms", "serialize_ms", "http_ms"]
    result["metrics"] = {}
    for k in keys:
        xs = [v[k] for v in vals if v.get(k) is not None]
        if not xs:
            continue
        xs_sorted = sorted(xs)
        p50 = statistics.median(xs_sorted)
        p95 = xs_sorted[min(len(xs_sorted) - 1, int(round(0.95 * (len(xs_sorted) - 1))))]
        result["metrics"][k] = {"p50": round(p50, 2), "p95": round(p95, 2), "max": round(max(xs_sorted), 2), "min": round(min(xs_sorted), 2)}
    shutil.rmtree(data, ignore_errors=True)
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=str(BASE))
    ap.add_argument("--n", type=int, action="append", default=None)
    ap.add_argument("--samples", type=int, default=30)
    ap.add_argument("--warmup", type=int, default=5)
    ap.add_argument("--scenario", action="append", default=None)
    ap.add_argument("--build", action="store_true")
    ap.add_argument("--fixture-dir", default="/tmp/suk-bench-v17l")
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    repo = pathlib.Path(args.repo).resolve()
    ns = args.n or [22000]
    scenarios = args.scenario or list(SCENARIOS)
    fdir = pathlib.Path(args.fixture_dir)
    fdir.mkdir(parents=True, exist_ok=True)
    results = []
    for n in ns:
        fixture = fdir / f"fixture-{n}.db"
        if args.build or not fixture.exists():
            build_fixture(fixture, n, BASE)
        for scenario in scenarios:
            res = run(repo, fixture, scenario, args.samples, args.warmup)
            res["repo"] = str(repo)
            res["n"] = n
            results.append(res)
            print(json.dumps({k: res[k] for k in ("repo", "n", "scenario", "rows", "total", "scoped", "serialized_bytes", "metrics")}, ensure_ascii=False))
    if args.out:
        pathlib.Path(args.out).write_text(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
