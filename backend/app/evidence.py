"""Version-level evidence helpers: resolution quality from OWN tokens only.

Evidence rules (v2026-12-17m):
- 4K/2160p/UHD -> family 4K; 1080p/FHD -> 1080p; 720p; 480p; 360p.
- 360p and 480p are DIFFERENT families (conflict when both present).
- HD/SD generic labels are not resolution evidence and never earn a tier.
- Work title, work-level tags and shared page titles are never quality evidence.
- Legacy rows without version_title_raw/quality_evidence are parsed from title
  only when the title is clearly this version's own; a legacy JavDB row whose
  title is the shared work title (title == work_title or starts with it) is
  conservatively treated as unknown.
"""

from __future__ import annotations

import json
import re
from typing import Any

_RES_RE = re.compile(
    r"(?<![a-z0-9])(2160p|1080p|720p|480p|360p|4k|uhd|fhd|hd|sd)(?![a-z0-9])", re.I
)

# token -> (family, tier, label, confidence)
RES_TOKENS: dict[str, tuple[str, int, str, str]] = {
    "2160p": ("4k", 4, "4K", "high"),
    "4k": ("4k", 4, "4K", "high"),
    "uhd": ("4k", 4, "4K", "medium"),
    "1080p": ("1080p", 3, "1080p", "high"),
    "fhd": ("1080p", 3, "1080p", "medium"),
    "720p": ("720p", 2, "720p", "high"),
    "480p": ("480p", 1, "480p", "high"),
    "360p": ("360p", 1, "360p", "high"),
}
GENERIC_TOKENS = {"hd", "sd"}

_SECONDARY = (
    (r"(?<![a-z])(?:hdr10\+|hdr10|hdr|dolby\s*vision|dv)(?![a-z])", 3),
    (r"(?<![a-z])(?:hevc|h\.?265|x265|av1)(?![a-z0-9])", 2),
    (r"(?<![a-z])(?:x264|h\.?264|avc)(?![a-z0-9])", 1),
    (r"(?:中字|字幕|subtitle|sub)(?![a-z])", 1),
)

# Identity parsing accepts a complete metadata field only. Keep its vocabulary
# tied to the scoring rules without giving substrings (e.g. HDRX) tag status.
SECONDARY_TAG = re.compile("|".join(pattern for pattern, _ in _SECONDARY), re.I)


def compute_quality(
    version_text: str | None,
    version_tags: str | None = None,
    *,
    legacy_title: str | None = None,
    legacy_contaminated: bool = False,
) -> dict[str, Any]:
    """Compute resolution quality from OWN version text/tags (never work title)."""
    if legacy_contaminated:
        return {
            "tier": 0,
            "label": "清晰度未知（旧记录缺少版本级证据）",
            "confidence": "unknown",
            "evidence": [],
            "secondary": 0,
            "conflict": False,
            "source": "legacy_shared_title",
            "legacy": True,
        }
    parts: list[str] = []
    if legacy_title is not None:
        parts.append(str(legacy_title or "")[:300])
        source = "legacy_title"
    else:
        parts.append(str(version_text or "")[:300])
        source = "version_title"
    tags = str(version_tags or "")
    if tags:
        parts.append(tags)
    text = " ".join(p for p in parts if p)
    found: list[tuple[str, str, int, str, str]] = []
    generic: list[str] = []
    for m in _RES_RE.finditer(text):
        tok = m.group(1).lower()
        if tok in RES_TOKENS:
            fam, tier, label, conf = RES_TOKENS[tok]
            found.append((tok, fam, tier, label, conf))
        elif tok in GENERIC_TOKENS:
            generic.append(tok)
    families = sorted({f for _tok, f, _t, _l, _c in found})
    secondary = 0
    for pat, pts in _SECONDARY:
        if re.search(pat, text, re.I):
            secondary += pts
    evidence = sorted({tok for tok, *_ in found} | set(generic))
    if not found:
        return {
            "tier": 0,
            "label": "高清标签（具体分辨率未知）" if generic else "清晰度未知",
            "confidence": "low" if generic else "unknown",
            "evidence": evidence,
            "secondary": secondary,
            "conflict": False,
            "source": source,
            "legacy": legacy_title is not None,
        }
    if len(families) > 1:
        labels = sorted({label for _tok, _f, _t, label, _c in found})
        return {
            "tier": 0,
            "label": "清晰度冲突（" + " / ".join(labels) + "）",
            "confidence": "conflict",
            "evidence": evidence,
            "secondary": secondary,
            "conflict": True,
            "source": source,
            "legacy": legacy_title is not None,
        }
    fam = families[0]
    tier = max(t for _tok, f, t, _l, _c in found if f == fam)
    labels = sorted({label for _tok, f, _t, label, _c in found if f == fam})
    conf_rank = {"high": 3, "medium": 2, "low": 1}
    conf = max((c for _tok, f, _t, _l, c in found if f == fam), key=lambda c: conf_rank.get(c, 0))
    return {
        "tier": tier,
        "label": labels[0],
        "confidence": conf,
        "evidence": evidence,
        "secondary": secondary,
        "conflict": False,
        "source": source,
        "legacy": legacy_title is not None,
    }


def dumps(q: dict[str, Any]) -> str:
    """Compact JSON persisted in source_items/torrents.quality_evidence."""
    payload = {
        "tier": int(q.get("tier") or 0),
        "label": q.get("label") or "清晰度未知",
        "confidence": q.get("confidence") or "unknown",
        "evidence": list(q.get("evidence") or []),
        "secondary": int(q.get("secondary") or 0),
        "conflict": bool(q.get("conflict")),
        "source": q.get("source") or "version_title",
        "legacy": bool(q.get("legacy")),
    }
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def loads(raw: Any) -> dict[str, Any] | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, (list, tuple)):
        return None
    try:
        data = json.loads(str(raw))
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict) or "tier" not in data:
        return None
    out = dict(data)
    out.setdefault("evidence", [])
    out.setdefault("secondary", 0)
    out.setdefault("conflict", False)
    out.setdefault("confidence", "unknown")
    out.setdefault("label", "清晰度未知")
    out.setdefault("source", "version_title")
    out.setdefault("legacy", False)
    return out
