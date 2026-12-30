"""从标题里抽番号（作品编号）。

sukebei 的标题是自由文本，同一部片可能写成 `FC2-PPV-5004007`、`FC2PPV 5004007`、
`[FHD] SIRO-5715`、`300MIUM-1451`。这里统一抽出两类值：

- ``code``     展示用，分隔符归一成 ``-``（`FC2-PPV-5004007` / `SIRO-5715`）
- ``code_key`` 搜索/聚合用，只保留大写字母数字（`FC2PPV5004007` / `SIRO5715`）

覆盖的常见形态（按优先级从高到低匹配，命中即返回）：

1. FC2：``FC2-PPV-1234567`` / ``FC2PPV1234567`` / ``FC2 PPV 1234567``
2. 数字+字母：``300MIUM-1451`` / ``300MIUM1451``（三位厂牌数字 + 字母 + 序号）
3. 字母+数字：``SIRO-5715`` / ``IPX-123`` / ``SSIS-001``
4. 日期式：``110726-001-CARIB``（6 位日期 + 序号 + 可选厂牌，Caribbeancom 一类）。
   厂牌后缀必须一起进 key —— 同一天的 ``110726-001-CARIB`` 和 ``110726_001-1PON``
   是两家厂牌的两部不同作品，只按日期聚合会把它们错并成「同番号多版本」。
"""

from __future__ import annotations

import re
from functools import lru_cache
import unicodedata

from .evidence import GENERIC_TOKENS, RES_TOKENS, SECONDARY_TAG

_FC2 = re.compile(r"FC2[\s_-]*PPV[\s_-]*(\d{5,8})", re.I)
# JavDB 的 FC2 页把番号写成 `FC2-5009781`（没有 PPV 三个字）。key 必须和
# `normalize_query("FC2-5009781")` 一致（都是 FC25009781），否则站点的位次/分类
# 写进 site_codes 后，跟 torrents.code_key 对不上，详情里就退回 nyaa 的分类。
_FC2_SHORT = re.compile(r"(?<![A-Z0-9])FC2[\s_-]?(\d{6,8})(?![0-9])", re.I)
# 厂牌字母必须大写（标题里的番号几乎都是大写），否则 `some video 60fps` 会被误判成 VIDEO-60。
# 数字前缀与字母之间**不允许空格**：真实的三位数字厂牌（300MIUM / 259LUXU）都是紧凑写法，
# 而 `SSNI-392 SSNI-392 婚約者…` 这种「番号重复一遍」的标题会被空格版正则吃成
# `392SSNI-392`——key 变成 `392SSNI392` 之后跟真正的 `SSNI392` 永远合不到一组，
# 首页显示两张卡、versions() 里互相看不见。
_DIGIT_PREFIX = re.compile(r"(?<![0-9A-Z])(\d{3})([A-Z]{2,6})[-_]?(\d{3,5})(?![0-9])")
_LETTER_PREFIX = re.compile(r"(?<![A-Z0-9])([A-Z]{2,6})[-_](\d{2,5})(?![0-9])")
_DATE_PREFIX = re.compile(r"(?<!\d)([0-9]{6})[-_]+([0-9]{2,3})([-_][A-Za-z0-9_-]*)?(?![A-Za-z0-9])")
_DATE_WITH_SUFFIX = re.compile(r"(?<!\d)[0-9]{6}[-_]*[0-9]{2,3}[-_ ][A-Za-z0-9_-]+")
_DATE_STUDIO = re.compile(r"(?=[A-Z0-9]*[A-Z])[A-Z0-9]{2,7}")
_QUALITY_SUFFIX = re.compile(r"(?:[0-9]{3,4}[PIK]|[248]K)")

# 这些是标题里的画质/格式词，别被 `[A-Z]{2,6}-\d+` 误当成番号
_BLOCKLIST = {
    "FHD", "HD", "UHD", "SD", "MP4", "AVI", "MKV", "WMV", "HEVC", "H264", "H265",
    "X264", "X265", "AVC", "AAC", "AC3", "WEB", "WEBRIP", "BLURAY", "DVD", "ISO",
    "PART", "DISC", "CD", "VOL", "EP", "SP", "PV",
}

# Only whole, delimited tags are metadata. Keep resolution recognition in
# sync with version evidence without assigning any quality tier here.
_DATE_TAGS = _BLOCKLIST | {s.upper() for s in (*RES_TOKENS, *GENERIC_TOKENS)}
_SPECIAL_TAG = re.compile(rf"(?<=[-_])(?:{SECONDARY_TAG.pattern})(?![A-Za-z0-9])", SECONDARY_TAG.flags)


def _single_field(match: re.Match[str]) -> str:
    tag = match[0]
    if tag.isascii() and tag.isalnum():
        return tag
    return _clean(tag) or "SUB"


def date_title_tokens(text: str) -> str:
    """Keep H.265, HDR10+, Dolby Vision and subtitle tags inside the date token.

    Normalize these to their single-field spellings only inside titles.
    The version text used for scoring and the stored key stay untouched.
    """
    if "." in text or "+" in text or not text.isascii() or "dolby" in text.lower():
        return _SPECIAL_TAG.sub(_single_field, text)
    return text


def date_title_boundary(text: str, end: int) -> bool:
    """Check where a complete ASCII date field gives way to title text."""
    if end == len(text):
        return True
    ch = text[end]
    if ch == ".":
        # Sentence-ending periods and ellipses delimit a title. An internal
        # dot in an unrecognized field such as H.265X stays in the field.
        end += 1
        while end < len(text) and text[end] == ".":
            end += 1
        if end == len(text):
            return True
        ch = text[end]
    if ch.isspace() or ch in "[](){}<>,:;!?\"'|/\\":
        return True
    if ch.isascii():
        return False
    category = unicodedata.category(ch)
    if category in ("Pd", "Ps", "Pe", "Pi", "Pf", "Po"):
        return True
    # Titles can start right after the code (CARIB作品). A preceding field
    # separator or dot still introduces a suffix, and wide ASCII letters
    # cannot act as a boundary for an otherwise glued ASCII field.
    return (category.startswith("L") and end > 0 and text[end - 1] not in "-_."
            and not unicodedata.normalize("NFKC", ch).isascii())


@lru_cache(maxsize=1024)
def is_date_tag(token: str) -> bool:
    tag = token.upper()
    return tag in _DATE_TAGS or bool(_QUALITY_SUFFIX.fullmatch(tag) or SECONDARY_TAG.fullmatch(token))


def _date_code(match: re.Match[str]) -> tuple[str, str] | None:
    if not date_title_boundary(match.string, match.end()):
        return None
    day, serial, suffix = match.groups()
    display = f"{day}-{serial}"
    if suffix:
        studios = [s.upper() for s in re.split(r"[-_]+", suffix) if s and not is_date_tag(s)]
        if studios:
            if len(studios) != 1 or not _DATE_STUDIO.fullmatch(studios[0]):
                return None  # Never truncate a longer or conflicting studio to a bare date.
            display += "-" + studios[0]
    return display, _clean(display)


def _date_tag_overlap(match: re.Match[str]) -> bool:
    # The generic prefix patterns can read CARIB-1080 inside a date's
    # -CARIB-1080P. Keep their priority for independent titles like ABC-1080.
    text = match.string
    end = match.end()
    if end == len(text) or text[end] not in "PpIiKk":
        return False
    # Mask complete secondary fields without moving offsets. This keeps
    # VISION-2160 in a Dolby Vision-2160P suffix inside the date token.
    text = _SPECIAL_TAG.sub(lambda m: "_" * len(m[0]), text)
    return any(date.start() < match.start() < date.end() for date in _DATE_WITH_SUFFIX.finditer(text))


def _clean(text: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", text.upper())


def parse_code(title: str) -> tuple[str, str] | None:
    """返回 (展示用番号, 搜索用 key)；抽不到返回 None。"""
    if not title:
        return None

    match = _FC2.search(title)
    if match:
        # key 统一成 FC2<数字>：站点的 FC2 页写作 `FC2-5009781`（没有 PPV），
        # 同一个作品两种写法必须落到同一个 key，否则站点的位次/分类挂不上去，
        # 首页折叠也会把同一部片算成两条
        display = f"FC2-PPV-{match.group(1)}"
        return display, f"FC2{match.group(1)}"

    match = _FC2_SHORT.search(title)
    if match:
        display = f"FC2-{match.group(1)}"
        return display, f"FC2{match.group(1)}"

    match = _DIGIT_PREFIX.search(title)
    if match and not _date_tag_overlap(match):
        display = f"{match.group(1)}{match.group(2).upper()}-{match.group(3)}"
        return display, _clean(display)

    for match in _LETTER_PREFIX.finditer(title):
        prefix = match.group(1).upper()
        if prefix in _BLOCKLIST or (match.start() and _date_tag_overlap(match)):
            continue
        # `4K`/`8K` 之类不会走到这里（必须有短横线/下划线），但仍兜一层
        display = f"{prefix}-{match.group(2)}"
        return display, _clean(display)

    match = _DATE_PREFIX.search(date_title_tokens(title))
    return _date_code(match) if match else None


@lru_cache(maxsize=65536)
def normalize_query(text: str) -> str | None:
    """把用户输入的关键词归一成 code_key；不像番号就返回 None（用于搜索）。

    Pure function, and identity resolution calls it once per stored code key per
    request (~17k times, ~0.2s in the feed path) — the cache turns that into a
    dict lookup.  Only strings flow in and out, so sharing the cache across
    requests cannot leak anything.
    """
    if not text:
        return None
    raw = text.strip()
    if not re.fullmatch(r"[A-Za-z0-9 _-]{4,24}", raw):
        return None
    key = _clean(raw)
    # FC2 有两种写法（FC2-PPV-5004007 / FC2-5004007），key 都归一成 FC2<数字>
    if key.startswith("FC2PPV") and key[6:].isdigit():
        key = "FC2" + key[6:]
    # 至少同时含字母和数字，避免把普通英文单词当番号
    if len(key) < 5 or not re.search(r"[A-Z]", key) or not re.search(r"\d", key):
        return None
    return key


_DETAIL_FC2_RE = re.compile(r"FC2[\s_-]*(?:PPV[\s_-]*)?\d{5,8}", re.I)
_DETAIL_TITLE_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*")
# 原始 token 的合法位置先校验：分隔符只能出现在已知番号形态的边界，
# 避免 SSIS-85-8 / H264-10 / FHD-1080P-60 被 _clean 后误并成 SSIS858 等。
_DETAIL_RAW_RE = re.compile(
    r"(?:"
    r"FC2[\s_-]*(?:PPV[\s_-]*)?\d{5,8}"
    r"|\d{6}[-_]?\d{2,3}(?:[-_]?[A-Za-z0-9]{2,7})?"
    r"|\d{1,3}[A-Za-z]{2,10}[-_]?\d{2,6}"
    r"|[A-Za-z]{2,10}[-_]?\d{2,6}"
    r"|[A-Za-z]\d{1,2}[-_]\d{2,6}"
    r"|[A-Za-z][-_]?\d{4,6}"
    r"|[A-Za-z]\d[A-Za-z][-_]?\d{2,6}"
    r")",
    re.I,
)


def normalize_detail_code(text: str) -> str | None:
    """严格归一一个**页面身份字段里的完整番号**；只用于详情页身份核对。

    与 ``normalize_query`` 的区别是允许无码常见的纯数字日期式番号
    （``121626-001``、``112826_01``，即 6 位日期 + 2~3 位序号），
    但仍要求整个值是一个完整、可识别的番号——不做子串、不猜前缀、
    不把带额外文字的字段当成证据。搜索行为不受影响。
    """
    if not text:
        return None
    raw = unicodedata.normalize("NFKC", str(text)).strip().strip(":：").strip()
    # NFKC 把全角兼容字符规范成 ASCII 后，剩余任何非 ASCII 字符都不是番号；
    # 不能交给 _clean() 静默删除（例如 SSIS-858中 / 零宽字符）。
    if not raw or not raw.isascii():
        return None
    # Allow spaces only inside the FC2/PPV spelling; other identity values must
    # be a single tight token with separators in legal code positions.
    if not _DETAIL_RAW_RE.fullmatch(raw):
        return None
    if not _DETAIL_FC2_RE.fullmatch(raw) and not (4 <= len(raw) <= 32):
        return None
    key = _clean(raw)
    if any(key.startswith(word) and key[len(word):].isdigit() for word in _BLOCKLIST):
        return None
    if key.startswith("FC2PPV") and key[6:].isdigit():
        key = "FC2" + key[6:]
    if re.fullmatch(r"FC2\d{5,8}", key):
        return key
    if re.fullmatch(r"\d{6}\d{2,3}", key):
        return key
    if re.fullmatch(r"\d{6}\d{2,3}[A-Z0-9]{2,7}", key) and re.search(r"[A-Z]", key[8:]):
        return key
    # 数字前缀厂牌：300MIUM-1451 / 3DSVR-1912（前缀不一定恰好三位）。
    if re.fullmatch(r"\d{1,3}[A-Z]{2,10}\d{2,6}", key):
        return key
    # 字母厂牌 + 序号：SSIS-858 / MURIKURI-013 / T28-123 / N1234 / AB-12。
    # 保留旧规则 [A-Z]{2,6}\d{2,5} 的有效输入（如 AB-12），同时允许长厂牌和
    # 单字母厂牌；单字母前缀要求至少 4 位数字，避免把 H264 一类词当番号。
    match = re.fullmatch(r"([A-Z]{1,10})(\d{2,6})", key)
    if match and match.group(1) not in _BLOCKLIST and key not in _BLOCKLIST:
        letters, digits = match.groups()
        if len(letters) >= 2 or len(digits) >= 4:
            return key
    # 字母/数字交替厂牌：S2M-123 一类。
    if re.fullmatch(r"[A-Z]{1,10}\d{1,6}[A-Z]{1,10}\d{2,6}", key):
        return key
    return None


def _detail_title_boundary_ok(raw: str, end: int) -> bool:
    """Reject a code prefix glued to a following alnum/Unicode character."""
    if end >= len(raw):
        return True
    ch = raw[end]
    if not ch.isascii():
        # Unicode whitespace (e.g. NBSP in existing fixtures) is a separator;
        # any other adjacent Unicode character must not be truncated.
        return ch.isspace()
    return not (ch.isalnum() or ch in "_-")


def normalize_detail_title_prefix(title: str) -> str | None:
    """从详情页标题开头取出完整番号，并用与面板值相同的规则归一。

    只取标题最前面的完整 ASCII token（或 FC2 允许空格的形式），不截断更长的
    数字/字母/Unicode 后缀；再由 ``normalize_detail_code`` 做最终验证，保证
    标题回退与面板身份证据使用同一套白名单。
    """
    raw = unicodedata.normalize("NFKC", str(title or "")).strip()
    if not raw:
        return None
    m = _DETAIL_FC2_RE.match(raw)
    if m:
        if _detail_title_boundary_ok(raw, m.end()):
            return normalize_detail_code(m.group(0))
    m = _DETAIL_TITLE_TOKEN_RE.match(raw)
    if not m or not _detail_title_boundary_ok(raw, m.end()):
        return None
    return normalize_detail_code(m.group(0))

# ---------------------------------------------------------------------------
# 同一份文件：番号 + 体积
# ---------------------------------------------------------------------------
# 一个番号常有 4K / 1080p / 中字 / 无码破解 好几个版本，那些是不同版本，
# 该各占一行；但同一个片被两个站（或同站不同人）重发，体积几乎一模一样，
# 那其实是同一份文件。用「番号 + 体积桶」把它们认出来，避免重复抓封面、
# 重复翻译、在「版本」弹窗里列成一堆看起来不同的选择。
#
# 桶宽取 max(64MB, 1%)：1% 容得下不同打包方式（多一个字幕文件）的差异，
# 又不会把 4K(12GB) 和 1080p(5GB) 混成一个；下限 64MB 保证几百 MB 的短片
# 不会因为 1% 太小而被拆开。

PAYLOAD_BUCKET_BYTES = 64 * 1024 * 1024
PAYLOAD_MIN_BUCKET = PAYLOAD_BUCKET_BYTES
PAYLOAD_TOLERANCE = 0.01


def payload_bucket(size_bytes: int) -> int:
    """Fixed 64 MiB coarse bucket. Unknown/zero sizes never form a payload group."""
    size = max(0, int(size_bytes or 0))
    if size == 0:
        return 0
    return size // PAYLOAD_BUCKET_BYTES


def payload_tolerance(size_bytes: int) -> int:
    """Pairwise tolerance: at least 64 MiB, or 1% of the smaller size."""
    size = max(0, int(size_bytes or 0))
    return max(PAYLOAD_MIN_BUCKET, int(size * PAYLOAD_TOLERANCE))


def payload_same_size(a: int | None, b: int | None) -> bool:
    """Unknown sizes never match; comparison is direct, callers must not chain groups."""
    x, y = int(a or 0), int(b or 0)
    if x <= 0 or y <= 0:
        return False
    return abs(x - y) <= payload_tolerance(min(x, y))


def payload_key(code_key: str | None, infohash: str, size_bytes: int) -> str | None:
    """Coarse discovery key; pairwise checks are still required before reuse."""
    size = int(size_bytes or 0)
    if size <= 0:
        return None
    ident = code_key or f"h:{infohash}"
    return f"{ident}:{payload_bucket(size)}"
