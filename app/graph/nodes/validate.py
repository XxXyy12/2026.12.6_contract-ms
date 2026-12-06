"""校验节点（核心）：覆盖校验（防漏）+ 证据回查（防错）+ 规则校验。"""

from __future__ import annotations

from app.core.audit import audit_entry
from app.graph.state import ContractState
from app.services.validation import coverage, evidence, rules


def validate_node(state: ContractState) -> dict:
    schema = state.get("schema") or {}
    extracted = state.get("extracted") or {}
    pages = state.get("pages") or []

    missing_fields = coverage.check_coverage(schema, extracted)
    evidence_errors = evidence.check_evidence(extracted, pages)
    rule_errors = rules.check_rules(schema, extracted)
    validation_errors = evidence_errors + rule_errors

    passed = not missing_fields and not validation_errors
    stats = coverage.coverage_stats(schema, extracted)

    detail = {
        "coverage": stats,
        "missing_count": len(missing_fields),
        "evidence_error_count": len(evidence_errors),
        "rule_error_count": len(rule_errors),
        "errors": validation_errors[:20],
        "missing_fields": missing_fields,
    }

    return {
        "missing_fields": missing_fields,
        "validation_errors": validation_errors,
        "status": "validated" if passed else "invalid",
        "review_required": not passed,
        "audit_trail": [
            audit_entry(
                "validate",
                status="ok" if passed else "failed",
                attempt=int(state.get("retry") or 0),
                detail=detail,
            )
        ],
    }
