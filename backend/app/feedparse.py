"""Structured, safety-limited RSS 2.0 / Atom / Torznab feed parsing.

No invented magnet links and no now() timestamps. XML is parsed with a
restricted ElementTree setup: DTD/ENTITY declarations are rejected before
parsing, input/entry/field sizes are capped.
"""

from __future__ import annotations

import asyncio
import base64
import email.utils
import ipaddress
import socket
import html
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

MAX_BYTES = 2 * 1024 * 1024
MAX_ENTRIES = 200
MAX_FIELD = 1000

_BTIH_RE = re.compile(r"urn:btih:([0-9a-zA-Z]{32,40})", re.I)
_HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
_B32_RE = re.compile(r"^[A-Z2-7]{32}$")
_MAGNET_RE = re.compile(r"magnet:\?[^\s\"'<>]+", re.I)
_SIZE_RE = re.compile(r"([\d.]+)\s*([KMGT]?i?B)", re.I)
_UNITS = {
    "B": 1, "KB": 1000, "MB": 1000**2, "GB": 1000**3, "TB": 1000**4,
    "KIB": 1024, "MIB": 1024**2, "GIB": 1024**3, "TIB": 1024**4,
}
_DOCTYPE_RE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.I)
_XML_DECL_RE = re.compile(r"^\s*<\?xml[^>]*encoding\s*=\s*[\"']([A-Za-z0-9._-]+)[\"']", re.I)
_CHARSET_RE = re.compile(r"charset\s*=\s*[\"']?([A-Za-z0-9._-]+)", re.I)


@dataclass
class FeedCapability:
    root: str = ""
    version: str = ""
    has_rss: bool = False
    has_atom: bool = False
    has_torznab: bool = False
    fields: set[str] = field(default_factory=set)


@dataclass
class ParseResult:
    kind: str = "parse_error"
    items: list[dict[str, Any]] = field(default_factory=list)
    message: str = ""
    root: str = ""
    version: str = ""
    encoding: str = ""
    entries: int = 0
    versions: int = 0
    truncated: bool = False
    missing_fields: dict[str, int] = field(default_factory=dict)
    conflicts: dict[str, int] = field(default_factory=dict)
    capabilities: FeedCapability = field(default_factory=FeedCapability)
    evidence: dict[str, int] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        # metadata_only is a parsed diagnostic result, not a successful ingest.
        return self.kind in ("ok", "ok_empty", "partial")

    @property
    def complete(self) -> bool:
        return self.kind == "ok" and not self.truncated


class FeedFetchError(RuntimeError):
    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if "}" in tag else tag.lower()


def _norm_hash(raw: str | None) -> str:
    value = (raw or "").strip()
    if _HEX40_RE.match(value.lower()):
        return value.lower()
    if _B32_RE.match(value.upper()):
        try:
            decoded = base64.b32decode(value.upper()).hex()
            return decoded if _HEX40_RE.match(decoded) else ""
        except Exception:  # noqa: BLE001
            return ""
    return ""


def _hash_from_magnet(magnet: str | None) -> str:
    if not magnet:
        return ""
    m = _BTIH_RE.search(magnet)
    return _norm_hash(m.group(1)) if m else ""


def _parse_time(text: str | None) -> tuple[int | None, str, str]:
    value = (text or "").strip()
    if not value:
        return None, "unknown", ""
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            dt = datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            return int(dt.timestamp()), "day", "feed_date"
        dt = email.utils.parsedate_to_datetime(value)
        if dt is None:
            return None, "unknown", ""
        if dt.tzinfo is None:
            # Without an offset the calendar date is observable, but the exact
            # instant is not. Keep day precision instead of assuming UTC midnight.
            return int(datetime(dt.year, dt.month, dt.day, tzinfo=timezone.utc).timestamp()), "day", "feed_pubdate_no_tz"
        # An explicit timezone makes the instant exact, including 00:00:00.
        return int(dt.timestamp()), "second", "feed_pubdate"
    except (TypeError, ValueError, OverflowError):
        pass
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            return int(datetime(dt.year, dt.month, dt.day, tzinfo=timezone.utc).timestamp()), "day", "feed_iso_no_tz"
        return int(dt.timestamp()), "second", "feed_iso"
    except (TypeError, ValueError, OverflowError):
        return None, "unknown", ""


def _parse_size(value: Any) -> int:
    if value is None:
        return 0
    text = str(value).strip().replace(",", "")
    if text.isdigit():
        return int(text)
    m = _SIZE_RE.search(text)
    if not m:
        return 0
    try:
        return int(float(m.group(1)) * _UNITS.get(m.group(2).upper(), 1))
    except (ValueError, OverflowError):
        return 0


def decode_xml(raw: bytes, content_type: str = "") -> tuple[str, str]:
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig"), "utf-8"
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16"), "utf-16"
    enc = ""
    m = _CHARSET_RE.search(content_type or "")
    if m:
        enc = m.group(1)
    if not enc:
        head = raw[:1024].decode("ascii", errors="ignore")
        m2 = _XML_DECL_RE.match(head)
        if m2:
            enc = m2.group(1)
    enc = (enc or "utf-8").lower()
    try:
        return raw.decode(enc, errors="strict"), enc
    except (LookupError, UnicodeDecodeError):
        if enc not in ("utf-8", "utf8"):
            return raw.decode("utf-8", errors="strict"), "utf-8"
        raise


def parse_feed(raw: bytes | str, content_type: str = "", *, declared_version: str = "",
               observed_at: int | None = None) -> ParseResult:
    text = raw if isinstance(raw, str) else None
    encoding = "unicode" if text is not None else "utf-8"
    if isinstance(raw, (bytes, bytearray)):
        if len(raw) > MAX_BYTES:
            return ParseResult(kind="parse_error", message="feed 超出 2 MiB 上限")
        try:
            text, encoding = decode_xml(bytes(raw), content_type)
        except (LookupError, UnicodeDecodeError):
            return ParseResult(kind="parse_error", message="feed 编码无法严格解码")
    assert text is not None
    if len(text) > MAX_BYTES:
        return ParseResult(kind="parse_error", message="feed 文本超出上限")
    head = text.lstrip()[:512].lower()
    if _DOCTYPE_RE.search(text) or "<!entity" in head:
        return ParseResult(kind="parse_error", message="拒绝带 DTD/实体声明的 XML")
    if head.startswith("<!doctype html") or head.startswith("<html") or "<html" in head[:200]:
        return ParseResult(kind="unsupported_format", message="响应是 HTML 而非 RSS/Atom XML")
    try:
        import xml.etree.ElementTree as ET

        root = ET.fromstring(text)
    except Exception:  # noqa: BLE001
        return ParseResult(kind="parse_error", message="XML 解析失败", encoding=encoding)
    root_name = _local(root.tag)
    if root_name not in ("rss", "feed", "rdf"):
        return ParseResult(kind="unsupported_format", message="根元素不是 rss/feed/rdf", root=root_name, encoding=encoding)
    version = root.attrib.get("version", "") or ("1.0" if root_name == "rdf" else "")
    is_atom = root_name == "feed"
    cap = FeedCapability(root=root_name, version=version, has_rss=not is_atom, has_atom=is_atom)
    entry_name = "entry" if is_atom else "item"
    nodes = [node for node in list(root) if _local(node.tag) in (entry_name, "item")] if is_atom else list(root.iter())
    if not is_atom:
        nodes = [n for n in nodes if _local(n.tag) in ("item", "entry")]
    if is_atom:
        nodes = [n for n in nodes if _local(n.tag) == "entry"]
    else:
        nodes = [n for n in nodes if _local(n.tag) == "item"]
    truncated = len(nodes) > MAX_ENTRIES
    if truncated:
        nodes = nodes[:MAX_ENTRIES]
    items: list[dict[str, Any]] = []
    missing = {"title": 0, "hash": 0, "magnet": 0, "size": 0, "published": 0, "seeders": 0}
    conflicts = {"hash_magnet": 0, "hash_fields": 0, "invalid_magnet": 0, "seeders": 0}
    evidence = {
        "entries_seen": 0, "items_kept": 0, "items_dropped": 0,
        "seeders_provided": 0, "seeders_zero": 0, "seeders_missing": 0,
        "seeders_conflict": 0, "seeders_attr": 0, "seeders_field": 0,
        "seeders_description": 0,
        "time_source_published": 0, "time_article_only": 0, "time_both": 0,
        "time_unknown": 0, "time_exact_midnight": 0,
    }
    observed = int(observed_at or 0)
    seen_entries = 0
    for node in nodes:
        seen_entries += 1
        fields: dict[str, str] = {}
        link_hrefs: list[tuple[str, str, str]] = []  # (rel, type, href)
        enclosures: list[tuple[str, str, str]] = []
        attrs: dict[str, str] = {}
        seed_attr_values: list[str] = []
        seed_field_values: list[str] = []
        for child in list(node):
            name = _local(child.tag)
            ns = child.tag.split("}", 1)[0][1:] if "}" in child.tag else ""
            text_val = (child.text or "").strip()
            if name == "attr" and "torznab" in ns.lower() or name == "attr" and child.attrib.get("name"):
                key = (child.attrib.get("name") or "").lower()
                if key in ("seeders", "seeds"):
                    seed_attr_values.append(child.attrib.get("value", ""))
                if key and key not in attrs:
                    attrs[key] = child.attrib.get("value", "")
            if name == "link":
                rel = (child.attrib.get("rel") or "alternate").lower()
                typ = (child.attrib.get("type") or "").lower()
                href = child.attrib.get("href") or text_val
                link_hrefs.append((rel, typ, href))
                if rel == "enclosure" and href:
                    enclosures.append((href, typ, child.attrib.get("length") or ""))
                if href and "link" not in fields and rel == "alternate":
                    fields["link"] = href
            elif name == "enclosure":
                href = child.attrib.get("url") or ""
                if href:
                    enclosures.append((href, (child.attrib.get("type") or "").lower(), child.attrib.get("length") or ""))
            elif name == "id" and "guid" not in fields:
                fields["guid"] = text_val
            elif name in ("title", "description", "pubdate", "published", "updated", "date", "guid", "category", "infohash", "magneturi", "magnet", "size", "seeders", "seeds", "peers", "leechers", "language"):
                key = {"pubdate": "published", "seeds": "seeders"}.get(name, name)
                if name in ("seeders", "seeds"):
                    seed_field_values.append(text_val)
                if key not in fields or (name == "published" and "published" not in fields):
                    fields[key] = text_val
            if child.attrib:
                for ak, av in child.attrib.items():
                    lk = _local(ak)
                    if lk in ("infohash", "info_hash", "btih", "magnet", "magneturl", "size", "length", "seeders", "seeds", "peers", "leechers", "type"):
                        attrs.setdefault(lk, av or "")
        title = html.unescape(fields.get("title", "")).strip()[:MAX_FIELD]
        if not title:
            missing["title"] += 1
            continue
        blob_parts = [fields.get(k, "") for k in ("description", "link", "guid", "magneturi", "magnet")]
        blob = html.unescape(" ".join(p for p in blob_parts if p))
        blob += " " + " ".join(h for _r, _t, h in link_hrefs)
        blob += " " + " ".join(h for h, _t, _l in enclosures)
        magnet = ""
        for candidate in [attrs.get("magneturl", ""), attrs.get("magnet", ""), fields.get("magneturi", ""), fields.get("magnet", "")]:
            if candidate and candidate.lower().startswith("magnet:"):
                magnet = candidate
                break
        if not magnet:
            m = _MAGNET_RE.search(blob)
            if m:
                magnet = html.unescape(m.group(0))
        torrent_url = ""
        for href, typ, _length in enclosures:
            if href and (".torrent" in href.lower() or "bittorrent" in typ):
                torrent_url = href
                break
        # Independent identity evidence: explicit hash attrs/fields must agree with
        # each other and with the magnet's BTIH. A conflict is quarantined, never
        # silently resolved by preferring one of the two values.
        explicit_hashes: list[str] = []
        for key in ("infohash", "info_hash", "btih"):
            h = _norm_hash(attrs.get(key))
            if h:
                explicit_hashes.append(h)
        for key in ("infohash", "magneturi", "magnet"):
            raw_value = fields.get(key) or ""
            h = _hash_from_magnet(raw_value) if raw_value.lower().startswith("magnet:") else _norm_hash(raw_value)
            if h:
                explicit_hashes.append(h)
        magnet_hash = _hash_from_magnet(magnet) if magnet else ""
        if magnet and not magnet_hash:
            conflicts["invalid_magnet"] += 1
            magnet = ""
        unique_explicit = set(explicit_hashes)
        if len(unique_explicit) > 1:
            conflicts["hash_fields"] += 1
            missing["hash"] += 1
            continue
        explicit_hash = next(iter(unique_explicit), "")
        if explicit_hash and magnet_hash and explicit_hash != magnet_hash:
            conflicts["hash_magnet"] += 1
            missing["hash"] += 1
            continue
        infohash = explicit_hash or magnet_hash
        if not infohash and blob:
            infohash = _hash_from_magnet(blob)
        if not infohash:
            missing["hash"] += 1
            continue
        if magnet_hash and infohash != magnet_hash:
            conflicts["hash_magnet"] += 1
            missing["hash"] += 1
            continue
        if not magnet:
            missing["magnet"] += 1
        # Enclosure length is attachment bytes, not video payload size. Only
        # explicit feed fields (Torznab size attr / <size> element) are evidence.
        size = 0
        if attrs.get("size"):
            size = _parse_size(attrs["size"])
        if not size and fields.get("size"):
            size = _parse_size(fields["size"])
        if not size:
            # Explicit <size>…</size> field in an HTML description is still a
            # declared payload size; enclosure length and free-text blobs are not.
            m = re.search(r"<size>\s*([\d.]+)\s*([KMGT]?i?B)?\s*</size>", blob, re.I)
            if m:
                size = _parse_size(m.group(0).replace("<size>", "").replace("</size>", ""))
        if not size:
            missing["size"] += 1
        # Seeders are optional feed evidence. A real 0 is preserved; a missing
        # value stays unknown and conflicting declarations are never resolved
        # by preferring one source. None of this creates send eligibility.
        seed_values: list[tuple[int, str]] = []
        for raw in seed_attr_values:
            v = str(raw).strip()
            if v.isdigit():
                seed_values.append((int(v), "torznab_attr"))
        for raw in seed_field_values:
            v = str(raw).strip()
            if v.isdigit():
                seed_values.append((int(v), "field"))
        for m in re.finditer(r"<(?:torrent:)?seeders>\s*(\d+)\s*</(?:torrent:)?seeders>", blob, re.I):
            seed_values.append((int(m.group(1)), "description"))
        seeders: int | None = None
        seeders_status = "missing"
        seeders_source = ""
        distinct_seeders = {v for v, _src in seed_values}
        if len(distinct_seeders) > 1:
            seeders_status = "conflict"
            conflicts["seeders"] += 1
            evidence["seeders_conflict"] += 1
        elif len(distinct_seeders) == 1:
            seeders, seeders_source = seed_values[0]
            seeders_status = "provided"
            evidence["seeders_provided"] += 1
            if seeders == 0:
                evidence["seeders_zero"] += 1
            evidence["seeders_" + {"torznab_attr": "attr", "field": "field", "description": "description"}[seeders_source]] += 1
        else:
            missing["seeders"] += 1
            evidence["seeders_missing"] += 1
        # RSS/Atom <pubDate> is the subscription article date. It is not proof
        # that the torrent was uploaded at that time. Only an explicit Torznab
        # pubdate attr is treated as source publish time.
        article_ts, article_precision, article_source = _parse_time(fields.get("published"))
        seed_ts, seed_precision, seed_source = _parse_time(attrs.get("pubdate") or attrs.get("publishdate"))
        if seed_ts:
            ts, precision, time_source = seed_ts, seed_precision, "torznab_pubdate"
            time_kind = "source_published"
            evidence["time_source_published"] += 1
            if article_ts:
                evidence["time_both"] += 1
            if seed_precision == "second" and (ts % 86400 == 0):
                evidence["time_exact_midnight"] += 1
        else:
            ts, precision, time_source = None, "unknown", ""
            time_kind = "unknown"
            if article_ts is None:
                missing["published"] += 1
                evidence["time_unknown"] += 1
            else:
                evidence["time_article_only"] += 1
        if article_ts is not None:
            evidence["time_article_date"] = evidence.get("time_article_date", 0) + 1
        guid = fields.get("guid", "")
        view_url = fields.get("link") or (guid if guid.startswith(("http://", "https://")) else "")
        for k in ("rss", "torznab", "atom", "size", "seeders", "guid", "enclosure", "magnet"):
            if (k in attrs) or k in fields or (k == "size" and size) or (k == "seeders" and seeders_status == "provided"):
                cap.fields.add(k)
        if attrs:
            cap.has_torznab = True
        items.append({
            "infohash": infohash,
            "title": title,
            "view_url": view_url[:MAX_FIELD],
            "torrent_url": torrent_url[:MAX_FIELD] or None,
            "magnet": magnet[:4096] or None,
            "guid": guid[:MAX_FIELD],
            "category_id": None,
            "category_name": (fields.get("category") or "").strip()[:200] or None,
            "size_bytes": size,
            "seeders": seeders,
            "seeders_status": seeders_status,
            "seeders_source": seeders_source,
            "seeders_observed_at": observed,
            "time_observed_at": observed,
            "leechers": int(fields.get("leechers") or 0) if str(fields.get("leechers") or "0").isdigit() else 0,
            "completed": 0,
            "published_at": ts or 0,
            "torrent_posted_at": ts,
            "source_published_at": ts,
            "time_kind": time_kind,
            "time_precision": precision,
            "time_source": time_source,
            "feed_published_at": article_ts or 0,
            "feed_time_precision": article_precision,
            "feed_time_source": article_source,
            "trusted": False,
            "remake": False,
        })
    evidence["entries_seen"] = seen_entries
    evidence["items_kept"] = len(items)
    evidence["items_dropped"] = max(0, seen_entries - len(items))
    if not items:
        if seen_entries and any(missing.values()):
            return ParseResult(kind="metadata_only", message="条目存在但缺少可验证 hash/身份字段", root=root_name, version=version, encoding=encoding, entries=seen_entries, truncated=truncated, missing_fields=missing, conflicts=conflicts, capabilities=cap, evidence=evidence)
        return ParseResult(kind="ok_empty", message="feed 有效但暂无条目", root=root_name, version=version, encoding=encoding, entries=seen_entries, truncated=truncated, missing_fields=missing, conflicts=conflicts, capabilities=cap, evidence=evidence)
    # Incomplete identities, dropped entries or a truncated list mean the parsed
    # result is usable but not a complete feed: never label it plain "ok".
    partial = bool(truncated or len(items) < seen_entries or any(it.get("magnet") is None for it in items))
    kind = "partial" if partial else "ok"
    return ParseResult(kind=kind, items=items, root=root_name, version=version, encoding=encoding, entries=seen_entries, versions=len(items), truncated=truncated, missing_fields=missing, conflicts=conflicts, capabilities=cap, evidence=evidence)


async def validate_feed_url(url: str, allow_hosts: list[str] | None = None) -> tuple[bool, str]:
    """Validate an untrusted feed URL before network access.

    Rejects non-http(s), embedded credentials, and private/loopback/link-local
    resolutions unless the exact hostname is explicitly allowed by an admin.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return False, "URL 无效"
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return False, "只接受 http/https URL"
    if parts.username or parts.password:
        return False, "订阅 URL 不应包含内嵌凭证"
    host = parts.hostname.lower()
    allowed = {str(h).lower() for h in (allow_hosts or []) if h}
    if host in allowed:
        return True, ""
    try:
        infos = await asyncio.to_thread(socket.getaddrinfo, host, parts.port or (443 if parts.scheme == "https" else 80), type=socket.SOCK_STREAM)
    except OSError:
        return False, "订阅域名无法解析"
    if not infos:
        return False, "订阅域名无法解析"
    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr.split("%", 1)[0])
        except ValueError:
            return False, "订阅域名解析结果无效"
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
                or ip.is_reserved or ip.is_unspecified):
            return False, "订阅目标位于内网或保留地址，未在管理员白名单中"
    return True, ""
