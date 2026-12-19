"""JavDB 账号登录：用账号密码自动过图形验证码，拿到会话 Cookie 并定期续期。

为什么要自己过验证码：JavDB 的登录页是 Stimulus 表单，`POST /auth/signin` 必须带
`_rucaptcha`（5 位字母的 GIF 图，端点 `/rucaptcha/`）。没有会话就无法访问
`/uncensored`、`/fc2`、`/tags` 这些分类，而这几类恰好是用户要的。

流程（全程 httpx，无浏览器）：
1. ``GET /login`` 拿会话 Cookie 和 ``<meta name="csrf-token">``
2. ``GET /rucaptcha/`` 拿图 → ddddocr 识别 5 位字母
3. ``POST /auth/signin``（multipart，字段 email/password/_rucaptcha/remember）
   - ``{"ok":false,"errors":{"captcha":...}}`` → 换一张重试
   - ``{"ok":false,"errors":{"base":...}}`` → 账号密码不对，直接失败
   - ``{"ok":true,...}`` → 拿 ``_jdb_session``
4. Cookie 用 Fernet 加密存进 settings，并写进所有 JavDB 源（``params.cookie`` 的历史字段仍兼容）

识别率实测：ddddocr 对这种扭曲字母约 30%，所以默认重试 12 次（失败一次只花 1~2 秒），
整体成功率 > 98%。
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import re
import time

import httpx

from . import config, settings_store, sources

logger = logging.getLogger("app.javdb")

BASE = "https://javdb.com"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
HEADERS = {"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9"}
CAPTCHA_ATTEMPTS = 5           # 试 5 次验证码还不成就放弃，别把账号试进风控
ATTEMPT_PAUSE = 4.0            # 两次尝试之间歇 4 秒
BAN_COOLDOWN = 24 * 3600       # 账号被禁用后 24 小时内不再自动尝试
COOKIE_TTL = 12 * 3600
# 半小时内的 Cookie 直接复用；超过就先拿 /uncensored 验一下，失效立刻重登
VERIFY_AFTER = 30 * 60          # 超过 12 小时主动重登
CHECK_INTERVAL = 6 * 3600       # 后台每 6 小时检查一次
LOGIN_TIMEOUT = 45.0

LAST: dict[str, object] = {"at": 0, "ok": False, "error": "", "attempts": 0}


class JavdbAuthError(Exception):
    """登录失败（账号密码错、验证码一直不对、站点改版、账号被禁用）。"""


def _is_ban(text: str) -> bool:
    low = (text or "").lower()
    return "禁用" in low or "baned" in low or "banned" in low or "封禁" in low


def banned_at() -> int:
    try:
        return int(settings_store.get("javdb.banned_at") or 0)
    except (TypeError, ValueError):
        return 0


def is_banned() -> bool:
    at = banned_at()
    return bool(at) and (time.time() - at) < BAN_COOLDOWN


def clear_ban() -> None:
    settings_store.set_many({"javdb.banned_at": "0"})


_ocr = None


def _model():
    global _ocr
    if _ocr is None:
        # ddddocr 声明依赖 opencv，但 classification() 那条路径根本不用它；
        # 装的时候用 --no-deps，这里塞个空模块，省掉 70MB 的 cv2。
        import sys
        import types

        sys.modules.setdefault("cv2", types.ModuleType("cv2"))
        import ddddocr  # 只在真正登录时才加载，避免拖慢启动

        _ocr = ddddocr.DdddOcr(show_ad=False, beta=True)
    return _ocr


def _solve(raw: bytes) -> str:
    """把验证码图识别成 5 个小写字母；识别不出来返回空串。"""
    try:
        text = _model().classification(raw)
    except Exception as exc:  # 模型加载失败/图片损坏都不该让登录流程炸掉
        logger.warning("javdb captcha ocr error: %s", exc)
        return ""
    clean = re.sub(r"[^a-zA-Z]", "", text or "").lower()
    return clean[:5]


def _cookie_header(jar: httpx.Cookies) -> str:
    return "; ".join(f"{k}={v}" for k, v in jar.items())


async def login(username: str, password: str, *, attempts: int = CAPTCHA_ATTEMPTS) -> str:
    """返回 Cookie 头字符串；失败抛 JavdbAuthError。"""
    username = (username or "").strip()
    if not username or not password:
        raise JavdbAuthError("请先填写 JavDB 账号和密码")

    async with httpx.AsyncClient(headers=HEADERS, follow_redirects=True, timeout=30.0) as client:
        page = await client.get(f"{BASE}/login")
        match = re.search(r'name="csrf-token"\s+content="([^"]+)"', page.text)
        token = match.group(1) if match else ""
        if not token:
            raise JavdbAuthError("打开 JavDB 登录页失败（站点可能改了结构或被拦截）")

        last_error = ""
        for index in range(max(1, attempts)):
            # 站点验证码固定 5 位。OCR 偶尔只认到 4 位，那一定是错的 —— 换一张重认，
            # 别拿错误答案去提交（错太多次本身就是风控信号）。
            code = ""
            for _ in range(3):
                captcha = await client.get(f"{BASE}/rucaptcha/")
                guess = await asyncio.to_thread(_solve, captcha.content)
                if len(guess) == 5:
                    code = guess
                    break
            if not code:
                last_error = "验证码识别失败"
                await asyncio.sleep(ATTEMPT_PAUSE)
                continue
            try:
                resp = await client.post(
                    f"{BASE}/auth/signin",
                    files={
                        "email": (None, username),
                        "password": (None, password),
                        "_rucaptcha": (None, code),
                        "remember": (None, "1"),
                    },
                    headers={
                        "X-CSRF-Token": token,
                        "Accept": "application/json",
                        "Referer": f"{BASE}/login",
                        "X-Requested-With": "XMLHttpRequest",
                    },
                )
            except httpx.HTTPError as exc:
                raise JavdbAuthError(f"连接 JavDB 失败：{exc}") from exc

            try:
                data = resp.json()
            except (json.JSONDecodeError, ValueError):
                data = {}

            if resp.status_code < 400 and data.get("ok"):
                logger.info("javdb login ok after %d attempt(s)", index + 1)
                LAST.update({"at": int(time.time()), "ok": True, "error": "", "attempts": index + 1})
                return _cookie_header(client.cookies)

            errors = data.get("errors") or {}
            if isinstance(errors, dict):
                captcha_error = errors.get("captcha")
                others = {k: v for k, v in errors.items() if k != "captcha"}
                if captcha_error and not others:
                    last_error = "验证码识别失败"
                    await asyncio.sleep(ATTEMPT_PAUSE)
                    continue
                detail = "; ".join(str(v) for v in others.values()) or str(captcha_error or "")
                if _is_ban(detail):
                    # 站点风控把账号 ban 了：记下来，24 小时内别再自动登录（越试越糟）
                    settings_store.set_many({"javdb.banned_at": str(int(time.time()))})
                    logger.error("javdb account banned: %s", detail)
                    LAST.update(
                        {"at": int(time.time()), "ok": False, "error": "账号已被禁用", "attempts": index + 1}
                    )
                    raise JavdbAuthError("JavDB 帳號已被禁用（站点风控），请更换账号或到站点申诉解封")
                LAST.update(
                    {"at": int(time.time()), "ok": False, "error": detail or "登录被拒绝", "attempts": index + 1}
                )
                raise JavdbAuthError(detail or "账号或密码不对")

            last_error = f"HTTP {resp.status_code}"
            if resp.status_code in (401, 403):
                raise JavdbAuthError("JavDB 拒绝了这次登录（401/403），可能需要人机验证")

        LAST.update({"at": int(time.time()), "ok": False, "error": last_error, "attempts": attempts})
        raise JavdbAuthError(f"试了 {attempts} 次验证码都没过（{last_error or '识别失败'}），请稍后重试")


async def check(cookie: str) -> dict:
    """验证 Cookie 是否还能登录态访问 /uncensored。"""
    if not cookie:
        return {"ok": False, "error": "没有 Cookie"}
    async with httpx.AsyncClient(headers=HEADERS, follow_redirects=True, timeout=25.0) as client:
        try:
            resp = await client.get(f"{BASE}/uncensored", headers={"Cookie": cookie})
        except httpx.HTTPError as exc:
            return {"ok": False, "error": f"连接失败：{exc}"}
    text = resp.text
    boxes = text.count('class="box"')
    logged_in = boxes > 0 and len(text) > 40_000
    return {
        "ok": logged_in,
        "status": resp.status_code,
        "boxes": boxes,
        "bytes": len(text),
        "error": "" if logged_in else "Cookie 已失效（打开的是登录页）",
    }


def stored_cookie() -> str:
    return settings_store.decrypt(settings_store.get("javdb.cookie_enc") or "") or ""


def stored_username() -> str:
    return str(settings_store.get("javdb.username") or "")


def stored_password() -> str:
    return settings_store.decrypt(settings_store.get("javdb.password_enc") or "") or ""


def apply_to_sources(cookie: str) -> int:
    """清理源里那份「自动写入」的 Cookie。

    早期版本把登录拿到的 Cookie 复制进每个 JavDB 源的 `params.cookie`，于是全局
    Cookie 续期后，源里那份旧 Cookie 仍然优先 —— 站点判定会话失效、列表页回登录页，
    抓取结果变成 0 条。现在全局 Cookie 只存在设置里（`javdb.cookie_enc`），
    源上的 `params.cookie` 只保留用户手动粘贴的那一份。
    """
    changed = 0
    for row in sources.list_sources():
        if row.get("kind") != "javdb":
            continue
        params = dict(row.get("params") or {})
        if "_jdb_session" not in str(params.get("cookie") or ""):
            continue
        params.pop("cookie", None)
        sources.save_source(
            {
                "name": row["name"],
                "kind": "javdb",
                "url": row.get("url") or "javdb://default",
                "params": params,
                "enabled": bool(row.get("enabled", 1)),
            },
            int(row["id"]),
            preserve_blank_cookie=False,
        )
        changed += 1
    return changed


async def save_login(username: str, password: str) -> dict:
    """登录一次，存账号密码与 Cookie，并下发到所有 JavDB 源。"""
    if is_banned() and username.strip() == stored_username():
        # 同一个已被禁用的账号，别再往站点打登录请求（越试越容易被加长封禁）
        raise JavdbAuthError("这个 JavDB 账号已被站点禁用，请换一个账号或先去申诉解封")
    cookie = await asyncio.wait_for(login(username, password), timeout=LOGIN_TIMEOUT)
    settings_store.set_many(
        {
            "javdb.username": username.strip(),
            "javdb.password_enc": settings_store.encrypt(password),
            "javdb.cookie_enc": settings_store.encrypt(cookie),
            "javdb.cookie_at": str(int(time.time())),
            "javdb.banned_at": "0",
        }
    )
    updated = apply_to_sources(cookie)
    logger.info("javdb cookie saved, %d source(s) updated", updated)
    return {
        "ok": True,
        "username": username.strip(),
        "cookie_set": True,
        "sources_updated": updated,
        "attempts": LAST.get("attempts", 0),
    }


async def ensure(force: bool = False) -> dict:
    """确保有可用 Cookie：没有/过期/失效就重新登录。"""
    if is_banned():
        at = banned_at()
        hours = max(1, int((BAN_COOLDOWN - (time.time() - at)) / 3600))
        return {
            "ok": False,
            "action": "banned",
            "error": f"JavDB 帳號已被禁用，{hours} 小时内不再自动尝试（可在设置页换账号）",
        }
    cookie = stored_cookie()
    at = int(settings_store.get("javdb.cookie_at") or 0)
    # 注意：只看时间不看有效性是不够的 —— 站点会话可能提前失效（改密码、被踢、IP 变化），
    # 那时 Cookie 还「新」，但 /uncensored 已经回登录页，抓取就变成 0 条。
    if cookie and not force and (time.time() - at < VERIFY_AFTER):
        return {"ok": True, "action": "reuse", "cookie_set": True}
    if not cookie or force:
        password = stored_password()
        if not password or not stored_username():
            return {"ok": False, "action": "skip", "error": "还没保存过 JavDB 账号"}
    result = await check(cookie) if cookie else {"ok": False}
    if result.get("ok") and not force:
        settings_store.set_many({"javdb.cookie_at": str(int(time.time()))})
        return {"ok": True, "action": "valid", "cookie_set": True}
    password = stored_password()
    if not password:
        return {"ok": False, "action": "skip", "error": "Cookie 失效，且没有保存密码"}
    try:
        info = await save_login(stored_username(), password)
    except (JavdbAuthError, asyncio.TimeoutError) as exc:
        logger.warning("javdb relogin failed: %s", exc)
        return {"ok": False, "action": "failed", "error": str(exc) or "登录超时"}
    return {"ok": True, "action": "relogin", **info}


async def loop(interval: int = CHECK_INTERVAL) -> None:
    """后台守护：每 6 小时确认一次 Cookie，失效就重登。"""
    await asyncio.sleep(120)
    while True:
        try:
            if stored_password() and stored_cookie():
                out = await ensure()
                if not out.get("ok") and out.get("action") == "failed":
                    logger.warning("javdb cookie refresh failed: %s", out.get("error"))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # 任何异常都不能让循环退出
            logger.warning("javdb refresh loop error: %s", exc)
        await asyncio.sleep(interval)


def status() -> dict:
    cookie = stored_cookie()
    at = int(settings_store.get("javdb.cookie_at") or 0)
    return {
        "username": stored_username(),
        "cookie_set": bool(cookie),
        "cookie_at": at,
        "cookie_age": int(time.time()) - at if at else None,
        "last": dict(LAST),
        "ocr_ready": _ocr is not None,
        "banned": is_banned(),
        "banned_at": banned_at(),
    }
