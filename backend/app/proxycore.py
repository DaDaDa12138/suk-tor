"""自带代理池的内核进程管理。

项目不依赖宿主机有没有装代理：设置页贴一条 Clash 订阅，这里就生成一份
最小配置、拉起 mihomo 子进程，把订阅展开成 N 个本地 HTTP 槽位
（127.0.0.1:17901..17908），抓取侧按槽位分流。

几个刻意的取舍：

* 节点不落库、不由 Python 解析：订阅动辄 2MB / 600 个节点、十几种协议，
  解析完还得实现 vless / hysteria2 才算能用。``proxy-providers`` 把拉取、
  解析、健康检查全交给内核，我们只写三十行 YAML。
* 子进程崩溃按 5s/10s/30s 退避重拉，拉不起来就保持「直连」——
  代理池是加速器，不是单点故障。
* 内核只在 ``net.proxy_enabled`` 且填了订阅时启动。本地开发默认关，
  行为和没有这个功能完全一致。
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import shutil
import subprocess
import time
from pathlib import Path

from . import config, settings_store
from .settings_store import int_setting as _int_setting

log = logging.getLogger("suk.proxycore")

BINARY = "mihomo"
CORE_DIR = config.DATA_DIR / "mihomo"
CONFIG_PATH = CORE_DIR / "config.yaml"
PROVIDER_DIR = CORE_DIR / "providers"
CACHE_DIR = CORE_DIR / "cache"
LOG_PATH = config.LOG_DIR / "mihomo.log"

MAX_SLOTS = 8
DEFAULT_PORT_BASE = 17901
DEFAULT_CONTROLLER_PORT = 19090
HEALTH_URL = "https://www.gstatic.com/generate_204"


def health_url() -> str:
    """体检目标：默认拿 javdb 的 robots.txt（小、同域，能反映「能不能抓站」）。"""
    value = str(settings_store.get("net.sweep_url", "") or "").strip()
    return value or HEALTH_URL


def sweep_hours() -> int:
    try:
        hours = int(settings_store.get("net.sweep_hours", 2) or 2)
    except (TypeError, ValueError):
        hours = 2
    return max(1, min(168, hours))
SUBSCRIPTION_INTERVAL_MIN = 3600

_proc: subprocess.Popen | None = None
_started_at: float = 0.0
_restarts: int = 0
_last_exit: str = ""
_version: str | None = None


def _q(value: str) -> str:
    """YAML 标量用 JSON 引号包裹：YAML 是 JSON 的超集，这样订阅地址/正则里
    的引号、冒号、井号都不会把配置写坏（用户输入不能直接拼进配置）。"""
    return json.dumps(str(value or ""), ensure_ascii=False)


def enabled() -> bool:
    return bool(settings_store.get("net.proxy_enabled", False))


def subscription() -> str:
    return str(settings_store.get("net.sub_url", "") or "").strip()


def slots() -> int:
    return _int_setting("net.slots", 8, 1, MAX_SLOTS)


def port_base() -> int:
    return _int_setting("net.slot_port_base", DEFAULT_PORT_BASE, 1024, 65000)


def controller_port() -> int:
    return _int_setting("net.core_port", DEFAULT_CONTROLLER_PORT, 1024, 65000)


def slot_names() -> list[str]:
    return [f"suk-{i + 1:02d}" for i in range(slots())]


def slot_ports() -> list[int]:
    base = port_base()
    return [base + i for i in range(slots())]


def available() -> bool:
    return shutil.which(BINARY) is not None


def version() -> str:
    """``mihomo -v`` 打一次记下来，面板上显示内核版本。"""
    global _version
    if _version is not None:
        return _version
    if not available():
        _version = ""
        return _version
    try:
        out = subprocess.run([BINARY, "-v"], capture_output=True, text=True, timeout=8)
        _version = (out.stdout or out.stderr).strip().splitlines()[0] if (out.stdout or out.stderr) else ""
    except (OSError, subprocess.SubprocessError):
        _version = ""
    return _version


def secret() -> str:
    """控制面密钥：数据目录里生成一次，之后固定。"""
    value = str(settings_store.get("net.core_secret", "") or "").strip()
    if value:
        return value
    value = secrets.token_hex(16)
    settings_store.set_many({"net.core_secret": value})
    return value


def wanted() -> bool:
    """该不该有内核在跑。"""
    return available() and enabled() and bool(subscription())


def build_config() -> str:
    """按当前设置拼一份 mihomo 配置（纯字符串，节点交给订阅）。"""
    sub = subscription()
    hours = _int_setting("net.sub_hours", 6, 1, 168)
    interval = max(SUBSCRIPTION_INTERVAL_MIN, hours * 3600)
    node_filter = str(settings_store.get("net.node_filter", "") or "").strip()
    lines: list[str] = [
        "# 由 Suk 生成，改这里没用：改设置页，然后点「重启内核」",
        "allow-lan: false",
        "bind-address: 127.0.0.1",
        "mode: rule",
        "log-level: warning",
        "ipv6: false",
        "unified-delay: true",
        "find-process-mode: off",
        "global-client-fingerprint: chrome",
        f"external-controller: 127.0.0.1:{controller_port()}",
        f"secret: {_q(secret())}",
        "profile:",
        "  store-selected: true",
        "  store-fake-ip: false",
        "dns:",
        "  enable: false",
        "proxy-providers:",
        "  sub:",
        "    type: http",
        f"    url: {_q(sub)}",
        f"    interval: {interval}",
        "    path: ./providers/sub.yaml",
        "    proxy: DIRECT",
        # 这段不能删：mihomo 的 /providers/.../healthcheck 接口依赖它存在，
        # 删掉后接口直接返回 204 但不测任何节点，Suk 的节点测活会全判死。
        # 自动周期拉到 24h，实际由 proxy_pool 的 sweep 按需触发。
        "    health-check:",
        "      enable: true",
        "      lazy: true",
        f"      url: {_q(health_url())}",
        "      interval: 86400",
    ]
    if node_filter:
        lines.append(f"    filter: {_q(node_filter)}")
    lines.append("proxy-groups:")
    for name in slot_names():
        lines += [
            f"  - name: {_q(name)}",
            "    type: select",
            "    use:",
            "      - sub",
        ]
    lines.append("listeners:")
    for name, port in zip(slot_names(), slot_ports()):
        lines += [
            f"  - name: in-{name}",
            "    type: http",
            f"    port: {port}",
            "    listen: 127.0.0.1",
            f"    proxy: {name}",
        ]
    lines += ["rules:", "  - MATCH,DIRECT", ""]
    return "\n".join(lines)


def write_config() -> Path:
    CORE_DIR.mkdir(parents=True, exist_ok=True)
    PROVIDER_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(build_config(), encoding="utf-8")
    return CONFIG_PATH


def running() -> bool:
    return _proc is not None and _proc.poll() is None


def _spawn() -> bool:
    global _proc, _started_at, _last_exit
    if not available() or not subscription():
        return False
    write_config()
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    out = open(LOG_PATH, "ab", buffering=0)
    try:
        _proc = subprocess.Popen(  # noqa: S603 - 固定二进制、固定参数
            [BINARY, "-d", str(CORE_DIR)],
            stdout=out,
            stderr=subprocess.STDOUT,
            cwd=str(CORE_DIR),
            env={
                **os.environ,
                "SAFE_PATHS": "",
                # Go 默认 GOGC=100 且用 MADV_FREE 还页，峰值过去后 RSS 也长期挂着。
                # 384MiB 是软上限（活堆只有几十 MB），配合 madvdontneed 让空闲页立刻归还。
                "GOMEMLIMIT": "384MiB",
                "GODEBUG": "madvdontneed=1",
            },
        )
    except OSError as exc:  # 二进制没有执行权限之类
        _last_exit = f"启动失败：{exc}"
        log.warning("mihomo 启动失败：%s", exc)
        return False
    finally:
        out.close()
    _started_at = time.time()
    log.info("mihomo 已启动 pid=%s 槽位=%s", _proc.pid, slots())
    return True


def start() -> bool:
    if running():
        return True
    if not wanted():
        return False
    return _spawn()


def stop(timeout: float = 6.0) -> None:
    global _proc
    proc = _proc
    _proc = None
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
    except OSError:
        pass
    log.info("mihomo 已停止")


def restart() -> bool:
    stop()
    return start()


def reload_config() -> bool:
    """配置热加载：订阅地址 / 节点过滤变了不必重启内核。"""
    if not running():
        return False
    from . import mihomo

    return mihomo.reload(str(CONFIG_PATH))


def supervise_tick() -> None:
    """给后台守护协程调用：内核意外退出就按退避重拉。"""
    global _restarts, _last_exit, _proc
    if not wanted():
        if running():
            stop()
        return
    if running():
        _restarts = 0
        return
    if _proc is not None:
        code = _proc.poll()
        _last_exit = f"退出码 {code}"
        _proc = None
    delay = min(30.0, 5.0 * (2 ** min(_restarts, 3)))
    if _started_at and time.time() - _started_at < delay:
        return
    _restarts += 1
    _spawn()


async def core_loop(interval: float = 10.0) -> None:
    """守护协程：先等 3 秒让数据库/网络就绪，之后每 10 秒看一眼内核。"""
    import asyncio

    await asyncio.sleep(3)
    # 延迟导入：proxy_pool 顶部会 import proxycore，模块级导入会成环
    from . import proxy_pool

    warmed = False
    while True:
        try:
            supervise_tick()
            if running():
                if not warmed:
                    warmed = bool(await proxy_pool.warm())
                if proxy_pool.sweep_due():
                    result = await proxy_pool.sweep()
                    log.info("自动测活：%s", result)
                if proxy_pool.prune_due():
                    pruned = await proxy_pool.prune_nodes()
                    if pruned.get("removed"):
                        log.info("清理失效节点：%s", pruned)
        except Exception as exc:  # noqa: BLE001 - 守护线程不能因为一次异常就退出
            log.warning("代理内核守护异常：%s", exc)
        await asyncio.sleep(interval)


def log_tail(lines: int = 40) -> list[str]:
    try:
        with open(LOG_PATH, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - 32_000))
            text = handle.read().decode("utf-8", errors="replace")
    except OSError:
        return []
    return [line for line in text.splitlines() if line.strip()][-lines:]


def status() -> dict:
    return {
        "available": available(),
        "running": running(),
        "pid": _proc.pid if running() and _proc else 0,
        "uptime": int(time.time() - _started_at) if running() and _started_at else 0,
        "version": version(),
        "config": str(CONFIG_PATH),
        "restarts": _restarts,
        "last_exit": _last_exit,
        "slots": slots(),
        "ports": slot_ports(),
        "controller": f"http://127.0.0.1:{controller_port()}",
    }
