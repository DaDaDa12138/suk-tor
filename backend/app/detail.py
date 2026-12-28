from __future__ import annotations

import html as html_lib
import re

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from . import db, net, repo, settings_store

_COMMENTS_RE = re.compile(r"Comments\s*-\s*(\d+)")


def _folder_prefix(li) -> str:
    """Build "folder/sub" for files nested inside folder rows."""
    parts: list[str] = []
    node = li.parent
    while node is not None:
        if node.tag in ("li",):
            link = node.css_first("a.folder")
            if link:
                parts.append(link.text(strip=True))
        node = node.parent
    return "/".join(reversed(parts))


def _parse_files(tree) -> list[dict[str, str]]:
    files: list[dict[str, str]] = []
    for li in tree.css(".torrent-file-list li"):
        # folder rows contain a nested <ul>; only leaf rows carry a size
        if li.css_first("ul") is not None:
            continue
        size_node = li.css_first(".file-size")
        if size_node is None:
            continue
        size_text = size_node.text(strip=True)
        name = li.text(separator=" ", strip=True).replace(size_text, "").strip()
        prefix = _folder_prefix(li)
        files.append({"name": f"{prefix}/{name}" if prefix else name,
                      "size": size_text.strip("()")})
    return files


def parse_view(page: str) -> dict:
    tree = HTMLParser(page)
    desc_node = tree.css_first("#torrent-description")
    desc_text = desc_node.text(separator="\n") if desc_node else ""
    if desc_text and ("&#" in desc_text or "&amp;" in desc_text):
        desc_text = html_lib.unescape(desc_text)

    magnet_node = tree.css_first('a[href^="magnet:"]')
    magnet = magnet_node.attributes.get("href") if magnet_node else None

    submitter_node = tree.css_first('a[href^="/user/"]')
    submitter = submitter_node.text(strip=True) if submitter_node else None

    files = _parse_files(tree)

    comments = 0
    match = _COMMENTS_RE.search(tree.text() or "")
    if match:
        comments = int(match.group(1))

    return {
        "desc_text": desc_text.strip(),
        "magnet": magnet,
        "submitter": submitter,
        "files": files[:80],
        "comments": comments,
    }


async def fetch_detail(
    infohash: str, *, force: bool = False, source_id: int | None = None,
) -> dict | None:
    row = repo.get(infohash)
    if not row:
        return None
    sid = int(source_id) if source_id is not None else None
    local_detail_at: int | None = None
    if sid is not None:
        with db.session() as conn:
            rel = conn.execute(
                """SELECT url, source_code_key, version_title_raw, title, source_code_state
                     FROM source_items WHERE source_id=? AND infohash=?""",
                (sid, infohash),
            ).fetchone()
            if rel is None:
                return row
            local = conn.execute(
                "SELECT value FROM source_detail_fields "
                "WHERE source_id=? AND infohash=? AND field='detail_at'",
                (sid, infohash),
            ).fetchone()
            url = db.source_detail_url_value(
                conn,
                url=rel["url"],
                source_code_key=rel["source_code_key"],
                version_title_raw=rel["version_title_raw"],
                title=rel["title"],
                source_code_state=rel["source_code_state"],
            )
        if local and local["value"] not in (None, ""):
            try:
                local_detail_at = int(local["value"])
            except (TypeError, ValueError):
                local_detail_at = None
        if not force and (
            local_detail_at
            or (row.get("detail_at") and row.get("desc_text") is not None)
        ):
            return row
        if not url:
            # No confirmed source-local URL: never borrow the global/owner URL.
            return row
    else:
        if not force and row.get("detail_at") and row.get("desc_text") is not None:
            return row
        url = str(row.get("view_url") or "").strip()
        if not url:
            return row
    # 详情页只有几十 KB，抓封面时是整条链路的瓶颈：把起跑间隔压到 cover.delay_sec
    # 的一半（最低 0.6s）并允许 3 个并发，单条链路大约快一倍。
    delay = float(settings_store.get("cover.delay_sec") or 2.0)
    try:
        body, _ctype, _final = await net.get(
            url, delay=max(0.6, delay / 2), concurrency=3
        )
    except Exception:  # noqa: BLE001 - caller decides
        return row
    data = parse_view(body.decode("utf-8", errors="replace"))
    repo.save_detail(
        infohash,
        desc_text=data["desc_text"],
        files=data["files"],
        magnet=data["magnet"],
        submitter=data["submitter"],
        source_id=sid,
    )
    return repo.get(infohash)
