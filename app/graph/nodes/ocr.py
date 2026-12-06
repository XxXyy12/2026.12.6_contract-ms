"""OCR 节点：解析 + 质量门（不达标换参数重试一次，仍失败转人工）。"""

from __future__ import annotations

from typing import Any

from app.config import get_settings
from app.core.audit import audit_entry
from app.core.logging import get_logger
from app.core.storage import get_storage
from app.graph.state import ContractState
from app.services import ocr_service

logger = get_logger(__name__)


def ocr_node(state: ContractState) -> dict:
    settings = get_settings()
    storage = get_storage()
    filename = state.get("filename") or "document"
    storage_key = state.get("storage_key") or ""

    try:
        data = storage.get_bytes(storage_key)
    except FileNotFoundError:
        quality = {
            "passed": False,
            "score": 0.0,
            "reasons": ["原始文件不存在，无法解析"],
            "page_count": 0,
            "attempt": 0,
        }
        return {
            "ocr_quality": quality,
            "status": "review_required",
            "review_required": True,
            "review_reason": "ocr_quality: 原始文件不存在",
            "audit_trail": [audit_entry("ocr", status="failed", detail=quality)],
        }

    params: dict[str, Any] = {
        "dpi": settings.ocr_dpi,
        "min_page_chars": settings.ocr_min_page_chars,
        "lang": settings.ocr_lang,
    }
    result: dict = {"text": "", "pages": [], "meta": {}}
    quality: dict = {}
    attempts = 0

    for attempt in range(2):
        attempts = attempt + 1
        try:
            result = ocr_service.extract_document(
                data,
                filename,
                engine=settings.ocr_engine,
                params=params,
            )
            quality = ocr_service.assess_quality(result.get("text", ""), result.get("pages", []))
        except ocr_service.OCRRuntimeError as exc:
            quality = {
                "passed": False,
                "score": 0.0,
                "reasons": [f"OCR 执行失败: {exc}"],
                "page_count": 0,
                "empty_page_ratio": 1.0,
                "garbage_ratio": 0.0,
                "key_terms_found": [],
                "char_count": 0,
                "error": str(exc),
            }
            result = {"text": "", "pages": [], "meta": {}}
        except Exception as exc:  # 解析异常同样进入质量门
            logger.exception("文档解析异常")
            quality = {
                "passed": False,
                "score": 0.0,
                "reasons": [f"文档解析异常: {exc}"],
                "page_count": 0,
                "empty_page_ratio": 1.0,
                "garbage_ratio": 0.0,
                "key_terms_found": [],
                "char_count": 0,
                "error": str(exc),
            }
            result = {"text": "", "pages": [], "meta": {}}

        quality["attempt"] = attempts
        quality["params"] = {
            "dpi": params.get("dpi"),
            "psm": params.get("psm", 3),
            "engine": settings.ocr_engine,
        }
        if quality.get("passed"):
            break
        if attempt == 0:
            params = ocr_service.alternative_params(params)
            logger.warning("OCR 质量不达标，换参数重试一次: %s", quality.get("reasons"))

    passed = bool(quality.get("passed"))
    updates: dict = {
        "raw_text": result.get("text", ""),
        "pages": result.get("pages", []),
        "ocr_quality": quality,
        "ocr_attempts": attempts,
        "status": "ocr_done" if passed else "review_required",
        "review_required": not passed,
        "review_reason": ""
        if passed
        else "ocr_quality: " + "；".join(quality.get("reasons") or ["质量不达标"]),
        "audit_trail": [
            audit_entry(
                "ocr",
                status="ok" if passed else "failed",
                attempt=attempts,
                detail={
                    "quality": quality,
                    "page_count": len(result.get("pages", [])),
                    "char_count": len(result.get("text", "")),
                    "meta": result.get("meta", {}),
                },
            )
        ],
    }
    return updates
