"""抽取节点：按 schema 结构化抽取，每字段带 value/evidence/page/confidence/source。"""

from __future__ import annotations

from app.config import get_settings
from app.core.audit import audit_entry
from app.core.logging import get_logger
from app.graph.state import ContractState
from app.services import llm_service

logger = get_logger(__name__)


def extract_node(state: ContractState) -> dict:
    settings = get_settings()
    schema = state.get("schema") or {}
    if not schema:
        error = {"type": "schema", "field": "*", "message": "schema 为空，无法抽取"}
        return {
            "status": "extract_failed",
            "validation_errors": [error],
            "audit_trail": [audit_entry("extract", status="failed", detail=error)],
        }

    try:
        extracted = llm_service.extract_fields(
            state.get("raw_text") or "",
            state.get("pages") or [],
            schema,
        )
    except llm_service.StructuredOutputError as exc:
        error = {"type": "llm_parse", "field": "*", "message": str(exc)}
        logger.warning("结构化抽取失败: %s", exc)
        return {
            "status": "extract_failed",
            "validation_errors": [error],
            "audit_trail": [
                audit_entry(
                    "extract",
                    status="failed",
                    attempt=int(state.get("retry") or 0),
                    detail=error,
                    model=llm_service.model_version(),
                    prompt_version=settings.prompt_version,
                )
            ],
        }

    schema_fields = {f["name"] for f in schema.get("fields", []) if isinstance(f, dict) and f.get("name")}
    extracted = {k: v for k, v in extracted.items() if k in schema_fields}

    # 人工修正字段不可被机器抽取覆盖（例如人工更换类型后重新抽取）
    human_entries = {
        name: entry
        for name, entry in (state.get("extracted") or {}).items()
        if isinstance(entry, dict) and entry.get("source") == "human"
    }
    extracted.update({k: v for k, v in human_entries.items() if k in schema_fields})
    null_fields = [name for name, entry in extracted.items() if entry.get("value") in (None, "")]
    confidences = [float(entry.get("confidence") or 0.0) for entry in extracted.values()]
    avg_conf = round(sum(confidences) / len(confidences), 4) if confidences else 0.0

    return {
        "extracted": extracted,
        "status": "extracted",
        "review_required": False,
        "audit_trail": [
            audit_entry(
                "extract",
                status="ok",
                attempt=int(state.get("retry") or 0),
                detail={
                    "field_count": len(extracted),
                    "null_fields": null_fields,
                    "avg_confidence": avg_conf,
                    "sources": sorted({str(e.get("source")) for e in extracted.values()}),
                },
                model=llm_service.model_version(),
                prompt_version=settings.prompt_version,
            )
        ],
    }
