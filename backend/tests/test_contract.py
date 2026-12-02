"""前后端契约：serialize() 新加的字段必须同步进 TS 的 Torrent 类型。

手写类型不会在字段增减时自动报错，这个测试用「TS 接口里有没有这个键名」
当最小护栏；真正生成类型（openapi-typescript）留给后续。
"""

from __future__ import annotations

import re
from pathlib import Path

from app import repo
from app.api.feed import serialize
from tests.test_api import SEED

TS = Path(__file__).resolve().parents[2] / "frontend/src/types.ts"


def _ts_torrent_fields() -> set[str]:
    source = TS.read_text()
    match = re.search(r"export type Torrent = \{(.*?)\n\};", source, re.S)
    assert match, "types.ts 里找不到 Torrent 类型"
    return set(re.findall(r"^\s{2}([a-zA-Z_][\w]*)\??:", match.group(1), re.M))


def test_serialize_keys_exist_in_ts_type():
    repo.upsert_items([SEED[0]])
    row = repo.get(str(SEED[0]["infohash"]))
    assert row is not None
    payload = serialize(row)
    fields = _ts_torrent_fields()
    missing = sorted(set(payload) - fields)
    assert not missing, f"types.ts 的 Torrent 缺少字段：{missing}"
