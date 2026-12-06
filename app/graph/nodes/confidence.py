"""置信度评估节点：整体/字段分级，低置信要求人工复核。"""

from __future__ import annotations

from app.config import get_settings
from app.core.audit import audit_entry
from app.graph.state import ContractState


def confidence_node(state: ContractState) -> dict:
    settings = get_settings()
    schema = state.get("schema") or {}
    extracted = state.get("extracted") or {}

    per_field: dict[str, dict] = {}
    required_scores: list[float] = []
    low_fields: list[str] = []

    for field in schema.get("fields", []):
        if not isinstance(field, dict) or not field.get("name"):
            continue
        name = field["name"]
        entry = extracted.get(name) or {}
        confidence = float(entry.get("confidence") or 0.0)
        present = entry.get("value") not in (None, "")
        per_field[name] = {
            "confidence": round(confidence, 4),
            "value_present": present,
            "source": entry.get("source"),
        }
        if field.get("required", True):
            required_scores.append(confidence if present else 0.0)
            if (not present) or confidence < settings.field_confidence_threshold:
                low_fields.append(name)

    overall = round(sum(required_scores) / len(required_scores), 4) if required_scores else 0.0
    review_required = bool(low_fields) or overall < settings.confidence_threshold
    reason = ""
    if review_required:
        reason = (
            f"confidence_low: overall={overall:.2f} < {settings.confidence_threshold}"
            f", low_fields={low_fields}"
        )

    return {
        "confidence": {
            "overall": overall,
            "per_field": per_field,
            "low_fields": low_fields,
            "threshold": settings.confidence_threshold,
            "field_threshold": settings.field_confidence_threshold,
        },
        "status": "confidence_scored",
        "review_required": review_required,
        "review_reason": reason,
        "audit_trail": [
            audit_entry(
                "confidence",
                status="needs_review" if review_required else "ok",
                attempt=int(state.get("retry") or 0),
                detail={"overall": overall, "low_fields": low_fields},
            )
        ],
    }
