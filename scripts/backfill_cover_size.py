"""把已有封面文件的宽高补进库（cover_w / cover_h）。

卡片按图片原始比例渲染（不再裁切、也不再用模糊底填空），所以前端需要知道
每张封面的真实尺寸。新封面在生成时就会写入，这个脚本只处理历史数据，可重复执行。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from PIL import Image  # noqa: E402

from app import config, db  # noqa: E402


def main() -> None:
    db.init_db()
    with db.session() as conn:
        rows = conn.execute(
            "SELECT infohash, cover_path FROM torrents "
            "WHERE cover_status = 'ok' AND cover_path IS NOT NULL AND cover_w IS NULL"
        ).fetchall()
    updated = 0
    for row in rows:
        path = config.COVER_DIR / row["cover_path"]
        if not path.exists():
            continue
        try:
            with Image.open(path) as img:
                width, height = img.size
        except Exception:  # noqa: BLE001 - 坏图跳过，交给重抓
            continue
        with db.session() as conn:
            conn.execute(
                "UPDATE torrents SET cover_w = ?, cover_h = ? WHERE infohash = ?",
                (width, height, row["infohash"]),
            )
        updated += 1
    print({"scanned": len(rows), "updated": updated})


if __name__ == "__main__":
    main()
