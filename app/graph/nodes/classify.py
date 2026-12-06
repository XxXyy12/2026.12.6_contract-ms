"""合同类型识别节点；低置信度转人工选择类型。"""

from __future__ import annotations

from app.config import get_settings
from app.core.audit import audit_entry
from app.graph.state import ContractState
from app.services import llm_service, schema_service


def classify_node(state: ContractState) -> dict:
    settings = get_settings()
    candidates = [item["type"] for item in schema_service.list_contract_types()]
    raw_text = state.get("raw_text") or ""
    current = state.get("contract_type") or ""

    if current and state.get("human_reviewed"):
        # 人工已确认类型，不再识别
        return {
            "contract_type": current,
            "status": "classified",
            "review_required": False,
            "audit_trail": [
                audit_entry("classify", status="ok", detail={"contract_type": current, "source": "human"})
            ],
        }

    result = llm_service.classify_contract_type(raw_text, candidates)
    contract_type = result.get("contract_type") or ""
    confidence = float(result.get("confidence") or 0.0)

    review_required = (not contract_type) or confidence < settings.field_confidence_threshold
    if not candidates:
        review_required = True

    review_reason = ""
    if review_required:
        review_reason = "classify_low_confidence: " + (result.get("reason") or "无法确定合同类型")

    return {
        "contract_type": contract_type,
        "classify_confidence": confidence,
        "status": "classified" if not review_required else "pending_human_type",
        "review_required": review_required,
        "review_reason": review_reason,
        "audit_trail": [
            audit_entry(
                "classify",
                status="ok" if not review_required else "needs_review",
                detail={
                    "contract_type": contract_type,
                    "confidence": confidence,
                    "reason": result.get("reason"),
                    "source": result.get("source"),
                    "candidates": candidates,
                },
                model=llm_service.model_version(),
            )
        ],
    }
