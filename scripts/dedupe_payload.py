"""把「同一个文件」的多张封面合成一份（硬链接），回收重复占用的磁盘。

一个番号常有 4K / 1080p / 中字几个**真不同**的版本，但也常有两个站把**同一个
文件**各发一遍（体积差不到 1%）。这种行服务端已经给了同一个 `payload_key`，
封面抓下来也是同一张图——但每行各存了一份 `data/covers/<infohash>.webp`。

这里不做删除：把重复的那份换成指向主行文件的**硬链接**。好处是
`/covers/<infohash>.webp` 这个 URL 全都还能正常访问（前端一行不用改），
而磁盘上只剩一份数据块。

默认只报告，不动文件；确认后加 `--apply`。

    ./.venv/bin/python scripts/dedupe_payload.py            # 看看能省多少
    ./.venv/bin/python scripts/dedupe_payload.py --apply    # 真的做
"""

from __future__ import annotations

import argparse
import os
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app import config, db  # noqa: E402

GB = 1024**3


def clusters() -> dict[str, list[dict]]:
    with db.session() as conn:
        rows = conn.execute(
            """SELECT infohash, payload_key, code, size_bytes, seeders, cover_status,
                      cover_path, cover_w, cover_h
               FROM torrents
               WHERE payload_key IS NOT NULL
               ORDER BY payload_key, seeders DESC, size_bytes DESC, rowid ASC"""
        ).fetchall()
    grouped: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        grouped[row["payload_key"]].append(dict(row))
    return {key: rows for key, rows in grouped.items() if len(rows) > 1}


def cover_file(row: dict) -> Path | None:
    name = row.get("cover_path")
    if row.get("cover_status") != "ok" or not name:
        return None
    # 库里存的是文件名；历史上存过绝对路径，这里只用 basename，绝不跟着绝对路径走
    path = config.COVER_DIR / Path(name).name
    return path if path.exists() else None


def dedupe(apply: bool) -> dict:
    groups = clusters()
    linked = 0
    skipped = 0
    saved_bytes = 0
    for key, rows in groups.items():
        files = [(row, cover_file(row)) for row in rows]
        files = [(row, path) for row, path in files if path]
        if len(files) < 2:
            continue
        primary_row, primary_path = files[0]
        primary_stat = primary_path.stat()
        for mate_row, mate_path in files[1:]:
            if mate_path.stat().st_ino == primary_stat.st_ino:
                skipped += 1  # 已经是同一份（上次跑过）
                continue
            saved_bytes += mate_path.stat().st_size
            if not apply:
                linked += 1
                continue
            tmp = mate_path.with_suffix(".link")
            try:
                tmp.unlink(missing_ok=True)
                os.link(primary_path, tmp)
                os.replace(tmp, mate_path)
            except OSError as exc:  # 跨文件系统/配额满时别把文件弄丢
                tmp.unlink(missing_ok=True)
                skipped += 1
                print(f"  跳过 {mate_row['infohash'][:10]}：{exc}")
                continue
            linked += 1
    return {
        "groups": len(groups),
        "mates": sum(len(rows) - 1 for rows in groups.values()),
        "linked": linked,
        "skipped": skipped,
        "reclaim_bytes": saved_bytes,
        "reclaim_human": f"{saved_bytes / 1024 / 1024:.1f} MB",
        "applied": apply,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="同一份文件的重复封面合成硬链接")
    parser.add_argument("--apply", action="store_true", help="真的改文件（默认只看）")
    args = parser.parse_args()
    db.init_db()
    result = dedupe(args.apply)
    result["covers_dir"] = str(config.COVER_DIR)
    print(result)
    if not args.apply and result["linked"]:
        print("加 --apply 才会真的建硬链接（不会删除任何封面 URL）")


if __name__ == "__main__":
    main()
