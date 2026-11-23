"""修 `_DIGIT_PREFIX` 的误判：把 `392SSNI392` 这类 key 重新解析成 `SSNI392`。

2026-11-24h 之前，`numbering._DIGIT_PREFIX` 允许「三位数字 + 空格 + 字母」，
于是 `SSNI-392 SSNI-392 婚約者…` 这种把番号写两遍的标题被解析成 `392SSNI-392`
（key `392SSNI392`）。key 是去重的分组键，错一个字符这部片就永远和真正的
`SSNI392` 合不到一组——首页两张卡、版本弹窗里互相看不见。

用法：
    python scripts/fix_digit_prefix_codes.py            # 只报告
    python scripts/fix_digit_prefix_codes.py --apply    # 落库 + 重算代表行
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from app import db, repo  # noqa: E402
from app.numbering import parse_code  # noqa: E402


def scan() -> list[dict]:
    with db.session() as conn:
        rows = conn.execute(
            """SELECT infohash, title, code, code_key FROM torrents
                WHERE code_key GLOB '[0-9][0-9][0-9][A-Z]*' AND code_key IS NOT NULL"""
        ).fetchall()
    out = []
    for row in rows:
        parsed = parse_code(row["title"])
        if not parsed:
            continue
        code, key = parsed
        if key == row["code_key"]:
            continue
        out.append({"infohash": row["infohash"], "old_key": row["code_key"],
                    "old_code": row["code"], "new_key": key, "new_code": code,
                    "title": row["title"][:70]})
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真的写库（默认只报告）")
    args = ap.parse_args()
    db.init_db()
    hits = scan()
    print(f"需要重解析：{len(hits)} 行")
    for h in hits[:20]:
        print(f"  {h['old_key']:>16} -> {h['new_key']:<16} {h['title']}")
    if not hits:
        return
    if not args.apply:
        print("（只报告，加 --apply 才写库）")
        return
    with db.session() as conn:
        for h in hits:
            conn.execute("UPDATE torrents SET code_key=?, code=? WHERE infohash=?",
                         (h["new_key"], h["new_code"], h["infohash"]))
    db.rebuild_primary()
    print(f"已写库 {len(hits)} 行，并重算代表行")


if __name__ == "__main__":
    main()
