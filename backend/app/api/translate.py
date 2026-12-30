from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query

from .. import repo, translate_worker, translator

router = APIRouter()


@router.get("/api/translate")
async def get_translate() -> dict[str, Any]:
    overview = translate_worker._overview_cached()
    return {
        "status": translator.status(),
        "worker": translate_worker.status(),
        "overview": overview,
        "recent": repo.recent_translations(8),
        "sample": translator.SAMPLE,
        "providers": [
            {"key": "oneshot", "label": "DeepL 免密钥（直连）"},
            {"key": "deeplx", "label": "自建 DLX 兼容端点"},
            {"key": "off", "label": "关闭"},
        ],
        "targets": [{"key": k, "label": v} for k, v in translator.TARGETS.items()],
    }


@router.post("/api/translate/run")
async def run_translate() -> dict[str, Any]:
    """Per-source backfill across every enabled source (no global torrent write)."""
    return translate_worker.backfill_all()


@router.post("/api/translate/test")
async def test_translate() -> dict[str, Any]:
    import time

    started = time.perf_counter()
    version_before = translator.state_version()
    try:
        out = (await translator.translate_batch([translator.SAMPLE]))[0]
    except translator.TranslateError as exc:
        translate_worker.record_failure(str(exc), status=exc.status)
        return {"ok": False, "error": str(exc), "source": translator.SAMPLE}
    translate_worker.record_success(version_before)
    return {
        "ok": True,
        "source": translator.SAMPLE,
        "result": out,
        "ms": int((time.perf_counter() - started) * 1000),
        "provider": translator.LAST.get("provider") or translator.settings()["provider"],
    }


@router.post("/api/torrents/{infohash}/translate")
async def translate_torrent(infohash: str, source_id: int | None = Query(default=None)) -> dict[str, Any]:
    """Explicit source_id, or every enabled relation with per-item results."""
    return await translate_worker.translate_one(infohash.lower(), source_id=source_id)
