"""条件边路由函数（纯函数，便于单测）。"""

from __future__ import annotations

from app.graph.state import ContractState


def route_after_ingest(state: ContractState) -> str:
    """接入失败/重复文件直接结束；正常进入 OCR。"""
    return "ocr" if state.get("status") == "ingested" else "end"


def route_after_ocr(state: ContractState) -> str:
    quality = state.get("ocr_quality") or {}
    return "classify" if quality.get("passed") else "human_review"


def route_after_classify(state: ContractState) -> str:
    if state.get("review_required") and not state.get("human_reviewed"):
        return "human_review"
    return "load_schema"


def route_after_load_schema(state: ContractState) -> str:
    return "extract" if state.get("schema") else "human_review"


def route_after_validate(state: ContractState) -> str:
    """唯一回边入口：retry -> validate；重试上限后转人工。"""
    errors = state.get("validation_errors") or []
    missing = state.get("missing_fields") or []
    if not errors and not missing:
        return "confidence"

    retry = int(state.get("retry") or 0)
    max_retries = int(state.get("max_retries") or 0)
    if retry < max_retries:
        return "retry"
    return "human_review"


def route_after_confidence(state: ContractState) -> str:
    """人工已确认过的结果不再重复打断，直接归档。"""
    if state.get("review_required") and not state.get("human_reviewed"):
        return "human_review"
    return "archive"


def route_after_human_review(state: ContractState) -> str:
    if state.get("status") == "rejected":
        return "end"
    if not (state.get("raw_text") or "").strip():
        return "archive"
    if not state.get("schema"):
        return "load_schema" if state.get("contract_type") else "classify"
    return "archive"
