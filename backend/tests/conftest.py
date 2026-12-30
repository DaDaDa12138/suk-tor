import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# 必须在任何 app 模块被 import 之前改数据目录，否则 config 会把测试写进真库
if "SUK_DATA_DIR" not in os.environ:
    os.environ["SUK_DATA_DIR"] = tempfile.mkdtemp(prefix="suk-test-")

import pytest


@pytest.fixture(autouse=True)
def _auth_off():
    """接口测试默认关掉登录；test_auth.py 自己的 fixture 会再打开。"""
    from app import auth, db, settings_store

    db.init_db()
    # 测试进程没有经过 main.lifespan 时也按真实启动顺序先初始化服务密钥；
    # 这同时保证 test_auth 等后续设置密码哈希的用例不会把缺钥误判成旧安装。
    settings_store.ensure_secret_key()
    # 台账是最新加的全局状态，测试之间必须隔离，否则前一个用例下的种子会
    # 让后一个用例的 /api/feed 少几条（默认隐藏已下载番号）。
    with db.session() as conn:
        conn.execute("DELETE FROM downloaded_codes")
        conn.execute("DELETE FROM ingest_skips")
    settings_store.set_many({"auth.enabled": False})
    auth.reset_limits()
    try:
        from app import sites_javdb
        sites_javdb._DETAIL_CACHE.clear()
    except Exception:
        pass
    yield
