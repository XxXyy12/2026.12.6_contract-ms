"""归档节点：写元数据、归档 JSON（索引）、审计。"""

from __future__ import annotations

from app.core.audit import audit_entry
from app.core.logging import get_logger
from app.graph.state import ContractState
from app.services import search_service

logger = get_logger(__name__)


def archive_node(state: ContractState) -> dict:
    entry = audit_entry(
        "archive",
        status="ok",
        attempt=int(state.get("retry") or 0),
        detail={
            "contract_type": state.get("contract_type"),
            "status": state.get("status"),
            "field_count": len(state.get("extracted") or {}),
            "retry": state.get("retry"),
            "human_reviewed": state.get("human_reviewed", False),
        },
    )

    try:
        result = search_service.persist_archive(state, extra_audit=entry)
    except Exception as exc:
        logger.exception("归档失败")
        failed = audit_entry("archive", status="failed", detail={"error": str(exc)})
        return {
            "status": "archive_failed",
            "review_required": True,
            "review_reason": f"archive_failed: {exc}",
            "audit_trail": [failed],
        }

    return {
        "status": "archived",
        "archived_at": entry["ts"],
        "archive_uri": result.get("uri", ""),
        "review_required": False,
        "review_reason": "",
        "audit_trail": [entry],
    }
