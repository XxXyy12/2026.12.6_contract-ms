"""加载字段模板节点。"""

from __future__ import annotations

from app.core.audit import audit_entry
from app.graph.state import ContractState
from app.services import schema_service


def load_schema_node(state: ContractState) -> dict:
    contract_type = state.get("contract_type") or ""
    try:
        schema = schema_service.load_contract_schema(contract_type)
    except schema_service.SchemaLoadError as exc:
        return {
            "schema": {},
            "status": "review_required",
            "review_required": True,
            "review_reason": f"schema_load_failed: {exc}",
            "audit_trail": [
                audit_entry(
                    "load_schema",
                    status="failed",
                    detail={"contract_type": contract_type, "error": str(exc)},
                )
            ],
        }

    return {
        "schema": schema.to_state(),
        "schema_version": f"{schema.type}:{schema.version}",
        "status": "schema_loaded",
        "review_required": False,
        "audit_trail": [
            audit_entry(
                "load_schema",
                status="ok",
                detail={
                    "contract_type": schema.type,
                    "schema_version": schema.version,
                    "field_count": len(schema.fields),
                    "required_count": len(schema.required_names),
                },
            )
        ],
    }
