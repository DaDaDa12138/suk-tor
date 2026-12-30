"""标题中文翻译：免密钥的 DeepL 通道。

两种 provider：

* ``oneshot``（默认）—— DeepL 网页版在用的 ``oneshot-free`` 接口，无需账号与 key：
  ``POST https://oneshot-free.www.deepl.com/v1/translate``，头 ``Authorization: None``，
  body ``{"text": ["..."], "target_lang": "zh-Hans"}``。
  我们参考了 guobao2333/DeepLX-Serverless 的实现（它把 ``zh`` 映射成 ``zh-Hans``），
  但直接在本进程里发请求，不再多起一个 Node 容器。

* ``deeplx`` —— 指向自建的 DLX / DeepLX-Serverless 的 ``/translate``，作为兜底。
  2026-11 实测 OwO-Network/DLX 的网页 JSON-RPC 通道会被 DeepL 直接 429。

几个必须记住的坑（都是实测出来的）：

* ``target_lang`` 大小写敏感：``zh-Hans`` / ``zh-Hant`` 才是中文；
  写 ``ZH`` 或 ``zh-CN`` 会**静默返回英文**。
* 一次可以传多条，返回顺序与请求一致；单条上限 1500 字符。
* 纯汉字、没有假名的日文标题会被判定成 ``zh`` 而原样返回 —— 这种标 skip，不重试。
"""

from __future__ import annotations

import html
import json
import logging
import re
import time
from typing import Any, Iterable
from urllib.parse import quote

import httpx

from . import net, settings_store

logger = logging.getLogger(__name__)

ONESHOT_DEFAULT = "https://oneshot-free.www.deepl.com/v1/translate"
PROVIDERS = ("oneshot", "deeplx", "off")
# 主通道挂了（429 / 5xx / 连不上）时按顺序自动切换的备用通道。都不需要 key。
FALLBACKS = ("mymemory", "google")
FALLBACK_LABEL = {"mymemory": "MyMemory", "google": "Google 翻译（gtx）"}
MYMEMORY_URL = "https://api.mymemory.translated.net/get"
GOOGLE_URL = "https://translate.googleapis.com/translate_a/single"
COOLDOWN_SECONDS = 600.0
_COOLDOWN: dict[str, float] = {}
TARGETS = {"zh-Hans": "简体中文", "zh-Hant": "繁體中文"}
MAX_CHARS = 1500
# 一次请求里所有文本的总字符上限：标题长的时候 20 条能到 3000+ 字，容易被上游 413/429
MAX_TOTAL_CHARS = 3000
SAMPLE = "新人NO.1STYLE 専属デビュー 巨乳 中出し"

# 运行状态，给 /api/translate 和 /api/health 看
LAST: dict[str, Any] = {"at": 0, "ok": False, "error": "", "count": 0, "ms": 0}
FAILS = 0
PAUSED_UNTIL = 0.0
STATE_VERSION = 0
PAUSE_SECONDS = 600.0
PAUSE_MAX = 3600.0
MAX_CONSECUTIVE_FAILS = 3

_KANA = re.compile(r"[\u3040-\u30ff]")
_CJK = re.compile(r"[\u3400-\u9fff]")
# Unicode scripts worth sending: Latin (incl. extensions), Japanese kana, CJK,
# Cyrillic, Greek, Arabic, Hebrew, Thai, Devanagari, Hangul.
_LETTER = re.compile(
    r"[A-Za-z\u00c0-\u024f\u0300-\u036f\u0370-\u03ff\u0400-\u052f"
    r"\u0590-\u06ff\u0900-\u097f\u0e00-\u0e7f"
    r"\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]"
)


class TranslateError(Exception):
    def __init__(self, message: str, *, status: int = 0, retry_after: float = 0.0) -> None:
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


def settings() -> dict[str, Any]:
    provider = str(settings_store.get("translate.provider", "oneshot") or "oneshot").lower()
    if provider not in PROVIDERS:
        provider = "oneshot"
    target = str(settings_store.get("translate.target", "zh-Hans") or "zh-Hans")
    if target not in TARGETS:
        target = "zh-Hans"
    endpoint = str(settings_store.get("translate.endpoint", ONESHOT_DEFAULT) or "").strip()
    if not endpoint:
        endpoint = ONESHOT_DEFAULT
    try:
        batch = int(settings_store.get("translate.batch", 10) or 10)
    except (TypeError, ValueError):
        batch = 20
    try:
        delay = float(settings_store.get("translate.delay_sec", 2.0) or 2.0)
    except (TypeError, ValueError):
        delay = 1.0
    raw_fallback = str(settings_store.get("translate.fallback", "mymemory,google") or "")
    fallback = [x.strip().lower() for x in raw_fallback.split(",") if x.strip().lower() in FALLBACKS]
    return {
        "enabled": bool(settings_store.get("translate.enabled", True)),
        "provider": provider,
        "endpoint": endpoint,
        "target": target,
        "batch": max(1, min(50, batch)),
        "delay": max(0.2, min(10.0, delay)),
        "fallback": fallback,
    }


def status() -> dict[str, Any]:
    from . import repo

    cfg = settings()
    stats = repo.translation_stats()
    return {
        **cfg,
        "provider_label": {
            "oneshot": "DeepL 免密钥（直连）",
            "deeplx": "自建 DLX 兼容端点",
            "off": "已关闭",
        }.get(cfg["provider"], cfg["provider"]),
        "done": stats.get("done", 0),
        "pending": stats.get("pending", 0),
        "skip": stats.get("skip", 0),
        "failed": stats.get("failed", 0),
        "giveup": stats.get("giveup", 0),
        "fallback": cfg["fallback"],
        "fallback_label": [FALLBACK_LABEL.get(x, x) for x in cfg["fallback"]],
        "cooling": cooling(),
        "paused": time.time() < PAUSED_UNTIL,
        "paused_until": int(PAUSED_UNTIL),
        "fails": FAILS,
        "last": dict(LAST),
    }


def normalize(text: str) -> str:
    text = html.unescape(str(text or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text[:MAX_CHARS]


def worth_translating(title: str) -> bool:
    """纯数字/符号的标题没必要发出去。"""
    return bool(_LETTER.search(normalize(title)))


def looks_untranslated(source: str, result: str) -> bool:
    """上游把纯汉字日文当成中文原样返回时，用来判定「没翻」。"""
    return normalize(source) == normalize(result)


def _split_by_chars(texts: list[str], limit: int) -> list[list[str]]:
    """按总字符数分组；单条超长时自己一组（上游会自己截断/拒绝）。"""
    groups: list[list[str]] = []
    current: list[str] = []
    size = 0
    for text in texts:
        cost = len(text) + 8
        if current and size + cost > limit:
            groups.append(current)
            current, size = [], 0
        current.append(text)
        size += cost
    if current:
        groups.append(current)
    return groups


def chunk(texts: Iterable[str], size: int) -> list[list[str]]:
    items = [normalize(t) for t in texts]
    size = max(1, size)
    return [items[i : i + size] for i in range(0, len(items), size)]


def _parse_oneshot(payload: bytes | str) -> list[str]:
    try:
        data = json.loads(payload)
    except (TypeError, ValueError) as exc:
        raise TranslateError(f"上游返回的不是 JSON：{str(payload)[:120]}") from exc
    rows = data.get("translations") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise TranslateError(f"上游响应缺少 translations：{str(payload)[:160]}")
    return [str((row or {}).get("text") or "") for row in rows]


def _parse_deeplx(payload: bytes | str, count: int) -> list[str]:
    try:
        data = json.loads(payload)
    except (TypeError, ValueError) as exc:
        raise TranslateError(f"端点返回的不是 JSON：{str(payload)[:120]}") from exc
    if not isinstance(data, dict):
        raise TranslateError(f"端点响应格式不对：{str(payload)[:160]}")
    code = int(data.get("code") or 0)
    if code and code != 200:
        raise TranslateError(str(data.get("message") or f"端点返回 code={code}"), status=code)
    body = data.get("data")
    if isinstance(body, str):
        return [body]
    if isinstance(body, list):
        return [str(x) for x in body]
    rows = data.get("translations")
    if isinstance(rows, list):
        return [str((row or {}).get("text") or "") for row in rows]
    raise TranslateError(f"端点响应里没有译文：{str(payload)[:160]}（请求 {count} 条）")


def cooling() -> list[dict[str, Any]]:
    """还在冷却期里的通道（刚失败过，先不去碰它）。"""
    now = time.time()
    return [
        {"provider": name, "seconds": int(until - now)}
        for name, until in _COOLDOWN.items()
        if until > now
    ]


def _http_error(exc: Exception) -> TranslateError:
    if isinstance(exc, httpx.HTTPStatusError):
        status_code = exc.response.status_code
        try:
            retry_after = float(exc.response.headers.get("retry-after") or 0)
        except (TypeError, ValueError):
            retry_after = 0.0
        body = ""
        try:
            body = exc.response.text[:160]
        except Exception:  # noqa: BLE001
            pass
        if status_code == 429:
            return TranslateError("上游限流了（429），稍后再试", status=429, retry_after=retry_after)
        return TranslateError(f"翻译接口返回 {status_code}：{body}", status=status_code)
    return TranslateError(f"翻译接口连不上：{exc}")


def _parse_google(payload: bytes | str) -> str:
    try:
        data = json.loads(payload)
    except (TypeError, ValueError) as exc:
        raise TranslateError(f"Google 返回的不是 JSON：{str(payload)[:120]}") from exc
    if not isinstance(data, list) or not data or not isinstance(data[0], list):
        raise TranslateError(f"Google 响应格式不对：{str(payload)[:160]}")
    out = []
    for seg in data[0]:
        if isinstance(seg, list) and seg and isinstance(seg[0], str):
            out.append(seg[0])
    if not out:
        raise TranslateError(f"Google 响应里没有译文：{str(payload)[:160]}")
    return "".join(out)


def _parse_mymemory(payload: bytes | str) -> str:
    try:
        data = json.loads(payload)
    except (TypeError, ValueError) as exc:
        raise TranslateError(f"MyMemory 返回的不是 JSON：{str(payload)[:120]}") from exc
    if not isinstance(data, dict):
        raise TranslateError(f"MyMemory 响应格式不对：{str(payload)[:160]}")
    if data.get("quotaFinished"):
        raise TranslateError("MyMemory 今日免费额度用完了", status=429)
    status = int(data.get("responseStatus") or 0)
    if status != 200:
        raise TranslateError(str(data.get("responseDetails") or f"MyMemory 返回 {status}"), status=status if status >= 400 else 0)
    text = str(((data.get("responseData") or {}) if isinstance(data.get("responseData"), dict) else {}).get("translatedText") or "")
    if not text:
        raise TranslateError(f"MyMemory 响应里没有译文：{str(payload)[:160]}")
    return html.unescape(text)


async def _call_provider(
    name: str,
    texts: list[str],
    *,
    endpoint: str,
    target: str,
    timeout: float,
) -> list[str]:
    """按通道发请求，返回与 texts 等长的译文列表；失败抛 TranslateError。"""
    try:
        if name == "oneshot":
            out: list[str] = []
            for group in _split_by_chars(texts, MAX_TOTAL_CHARS):
                raw, _ctype, _url = await net.get(
                    endpoint,
                    method="POST",
                    json_body={"text": group, "target_lang": target},
                    headers={
                        "Authorization": "None",
                        "Content-Type": "application/json",
                        "Accept": "*/*",
                    },
                    timeout=timeout,
                )
                out.extend(_parse_oneshot(raw))
            return out

        if name == "deeplx":
            url = endpoint.rstrip("/")
            if not url.endswith("/translate"):
                url += "/translate"
            raw, _ctype, _url = await net.get(
                url,
                method="POST",
                json_body={"text": texts if len(texts) > 1 else texts[0], "target_lang": target},
                headers={"Content-Type": "application/json"},
                timeout=timeout,
            )
            return _parse_deeplx(raw, len(texts))

        if name == "mymemory":
            pair = "Autodetect|" + ("zh-TW" if target == "zh-Hant" else "zh-CN")
            out = []
            for text in texts:
                url = f"{MYMEMORY_URL}?q={quote(text[:500])}&langpair={quote(pair)}"
                raw, _ctype, _url = await net.get(url, headers={"Accept": "application/json"}, timeout=timeout)
                out.append(_parse_mymemory(raw))
            return out

        if name == "google":
            tl = "zh-TW" if target == "zh-Hant" else "zh-CN"
            out = []
            for text in texts:
                url = f"{GOOGLE_URL}?client=gtx&sl=auto&tl={tl}&dt=t&q={quote(text)}"
                raw, _ctype, _url = await net.get(url, headers={"Accept": "application/json"}, timeout=timeout)
                out.append(_parse_google(raw))
            return out
    except TranslateError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _http_error(exc) from exc
    raise TranslateError(f"未知的翻译通道：{name}")


async def translate_batch(
    texts: list[str],
    *,
    provider: str | None = None,
    endpoint: str | None = None,
    target: str | None = None,
    timeout: float = 20.0,
) -> list[str]:
    """翻译一批标题，返回与输入等长的列表。

    先走主通道；主通道失败（429 / 5xx / 连不上）就按 ``translate.fallback``
    里的顺序换备用通道，全挂才抛 TranslateError。失败过的通道冷却 10 分钟。
    """
    cfg = settings()
    provider = (provider or cfg["provider"]).lower()
    target = target or cfg["target"]
    endpoint = (endpoint or cfg["endpoint"]).strip()
    if target not in TARGETS:
        raise TranslateError(f"不支持的目标语言：{target}")
    cleaned = [normalize(t) for t in texts]
    if not cleaned:
        return []
    if provider == "off":
        raise TranslateError("翻译已关闭")

    chain = [provider] + [x for x in cfg["fallback"] if x != provider]
    now = time.time()
    alive = [name for name in chain if _COOLDOWN.get(name, 0) <= now]
    if not alive:
        # 全都在冷却：仍然硬着头皮试一次主通道，否则只会得到一句没信息量的「冷却中」
        alive = chain[:1]
    errors: list[str] = []
    last_status = 0
    last_retry = 0.0
    started = time.perf_counter()
    for name in alive:
        try:
            out = await _call_provider(name, cleaned, endpoint=endpoint, target=target, timeout=timeout)
        except TranslateError as exc:
            _COOLDOWN[name] = time.time() + COOLDOWN_SECONDS
            errors.append(f"{name}: {exc}")
            last_status = exc.status
            last_retry = exc.retry_after
            logger.warning("translate via %s failed: %s", name, exc)
            continue
        if len(out) != len(cleaned):
            _COOLDOWN[name] = time.time() + COOLDOWN_SECONDS
            errors.append(f"{name}: 返回条数不对（{len(out)}/{len(cleaned)}）")
            continue
        _COOLDOWN.pop(name, None)
        ms = int((time.perf_counter() - started) * 1000)
        LAST.update({"at": int(time.time()), "ok": True, "error": "", "count": len(out), "ms": ms, "provider": name})
        logger.info("translate %d item(s) in %d ms via %s", len(out), ms, name)
        return out

    raise TranslateError(
        "；".join(errors) or "所有翻译通道都不可用", status=last_status, retry_after=last_retry
    )


def state_version() -> int:
    """Monotonic state generation; prevents stale success from clearing new failures."""
    return STATE_VERSION


def note_success(*, expected_version: int | None = None) -> bool:
    global FAILS, PAUSED_UNTIL
    if expected_version is not None and expected_version != STATE_VERSION:
        return False
    FAILS = 0
    PAUSED_UNTIL = 0.0
    return True


def note_failure(error: str, *, status: int = 0) -> None:
    """连续失败就暂停一会儿，别把时间耗在必然失败的请求上。

    429（限流）单独处理：立刻暂停，并且等待时间翻倍（10 分钟 → 20 → 40 → 60 分钟封顶）。
    """
    global FAILS, PAUSED_UNTIL, STATE_VERSION
    FAILS += 1
    STATE_VERSION += 1
    LAST.update({"at": int(time.time()), "ok": False, "error": error[:200], "count": 0, "ms": 0})
    if status == 429:
        wait = min(PAUSE_MAX, PAUSE_SECONDS * (2 ** min(FAILS - 1, 3)))
        PAUSED_UNTIL = time.time() + wait
        logger.warning("translate rate limited (429); pause %ds (fails=%d)", int(wait), FAILS)
    elif FAILS >= MAX_CONSECUTIVE_FAILS:
        PAUSED_UNTIL = time.time() + PAUSE_SECONDS
        logger.warning("translate paused for %ds after %d failures: %s", int(PAUSE_SECONDS), FAILS, error[:160])


def reset_pause() -> None:
    global FAILS, PAUSED_UNTIL, STATE_VERSION
    FAILS = 0
    PAUSED_UNTIL = 0.0
    STATE_VERSION += 1
