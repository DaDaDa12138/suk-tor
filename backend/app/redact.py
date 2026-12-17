"""错误详情的脱敏与可行动建议。

采集源状态会直接展示给用户，源站报错里却经常带完整 URL、Cookie、代理订阅
地址或堆栈。这里统一把这类内容替换成占位符，再截断到适合卡片展示的长度。
只做展示层处理，不改变内部异常与日志排查所用的原始异常对象。
"""

from __future__ import annotations

import re

# URL / 代理订阅 / 磁力链接：整段隐藏，避免把带 token 的订阅地址或含凭据的
# 代理 URL 展示到页面上。前面不加 \b：中文和 URL 之间没有 ASCII 词边界。
_URL_RE = re.compile(
    r"(?i)(?:https?|socks5h?|socks4a?|vmess|vless|trojan|ss|ssr|hysteria2?|tuic|wireguard)://[^\s'\"<>]+"
)
_MAGNET_RE = re.compile(r"(?i)\bmagnet:\?[^\s'\"<>]+")

# Header 行单独处理：Cookie / Authorization 的值里可能含空格和分号，
# 只替换第一个 token 会漏掉后面的 session。
_HEADER_LINE_RE = re.compile(
    r"(?i)^\s*(cookie|set-cookie|authorization|proxy-authorization|x-api-key|x-auth-token|x-suk-token)\s*:\s*.*$"
)

# Bearer/Basic 凭据先于 key=value 处理，否则 Authorization: Bearer xxx
# 只会被替换成 Authorization=[已脱敏]，xxx 仍留在后面。
_AUTH_SCHEME_RE = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]+")

_SECRET_RE = re.compile(
    r"(?i)\b(cookie|set-cookie|authorization|proxy-authorization|token|access[_-]?token|"
    r"refresh[_-]?token|api[_-]?key|apikey|password|passwd|pwd|secret|session(?:id)?|"
    r"sub[_-]?url|subscription|subscribe|proxy|auth|x-api-key|x-auth-token|x-suk-token)\b"
    r"\s*[:=]\s*(\"[^\"]*\"|'[^']*'|[^\s,;]+)"
)

_TRACEBACK_FILE_RE = re.compile(r'^\s*File ".*", line \d+')
_CARET_RE = re.compile(r"^\s*[\^~]+\s*$")

_RATE_LIMIT_RE = re.compile(
    r"(?i)\b429\b|too many requests|rate[ -]?limit|ratelimit|throttl|限流|风控|banned|封禁|频繁"
)
_AUTH_RE = re.compile(
    r"(?i)\b(?:401|403)\b|unauthorized|forbidden|login|登录|cookie|session|认证|\bauth(?:orization)?\b|帳號|账号|密码|password"
)
_TIMEOUT_RE = re.compile(r"(?i)timeout|timed out|超时|deadline exceeded")
_NETWORK_RE = re.compile(
    r"(?i)dns|getaddrinfo|name or service not known|connect|connection|network|网络|解析|proxy|代理|tunnel"
)
_PARSE_RE = re.compile(r"(?i)parse|json|xml|empty|解析|为空|一条都没|no items|invalid")


def _strip_traceback(text: str) -> str:
    """保留异常的最后一行；没有 Traceback 头时至少去掉 File/^ 这些堆栈行。"""
    if "Traceback (most recent call last)" in text:
        tail = text.rsplit("Traceback (most recent call last)", 1)[1].strip()
        lines = [line for line in tail.splitlines() if line.strip()]
        if lines:
            text = lines[-1]
    lines = [
        line
        for line in text.splitlines()
        if not _TRACEBACK_FILE_RE.match(line) and not _CARET_RE.match(line)
    ]
    return "\n".join(lines)


def sanitize_error(value: object, limit: int = 240) -> str:
    """把异常文本变成可展示的短句：隐藏 URL/凭据/堆栈，合并空白并截断。"""
    text = str(value or "").strip()
    if not text:
        return "未知错误"
    text = _strip_traceback(text)

    # 先把整行敏感 Header 换成占位符。
    lines: list[str] = []
    for line in text.splitlines():
        match = _HEADER_LINE_RE.match(line)
        if match:
            lines.append(f"{match.group(1)}=[已脱敏]")
        else:
            lines.append(line)
    text = "\n".join(lines)

    text = _AUTH_SCHEME_RE.sub(lambda m: f"{m.group(1)} [已脱敏]", text)
    text = _SECRET_RE.sub(lambda m: f"{m.group(1)}=[已脱敏]", text)
    text = _URL_RE.sub("[链接已隐藏]", text)
    text = _MAGNET_RE.sub("[磁力链接已隐藏]", text)
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return "未知错误"
    if len(text) > limit:
        text = text[: max(1, limit - 1)].rstrip() + "…"
    return text


def is_rate_limit_error(value: object) -> bool:
    return bool(_RATE_LIMIT_RE.search(str(value or "")))


def is_auth_error(value: object) -> bool:
    text = str(value or "")
    return bool(_AUTH_RE.search(text)) and not _RATE_LIMIT_RE.search(text)


def advice_for_error(value: object) -> str:
    """根据错误类型给一句用户能执行的下一步，不承诺具体站点一定恢复。"""
    text = str(value or "")
    if _RATE_LIMIT_RE.search(text):
        return "触发限流或封禁：等退避结束后再试，不要连续手动检查。"
    if _TIMEOUT_RE.search(text):
        return "请求超时：检查网络、代理或源站连通性，稍后重试。"
    if _AUTH_RE.search(text):
        return "登录态可能失效：检查源站账号、Cookie 或认证配置后再试。"
    if _NETWORK_RE.search(text):
        return "连接失败：检查域名解析、代理配置或源站是否可用。"
    if _PARSE_RE.search(text):
        return "响应无法解析或为空：检查源地址、分类/关键词配置或站点是否改版。"
    return "查看源配置、代理和服务日志后再重试。"
