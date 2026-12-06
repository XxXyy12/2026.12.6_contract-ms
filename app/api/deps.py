"""FastAPI 依赖：鉴权、RBAC、结果序列化。"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Header, HTTPException

from app.core.security import Principal, authenticate, has_role, mask_extracted
from app.schemas.contract import FieldResult, WorkflowSummary


def get_principal(x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None) -> Principal:
    principal = authenticate(x_api_key)
    if principal is None:
        raise HTTPException(status_code=401, detail="无效的 API Key")
    return principal


def require_roles(*roles: str):
    def dependency(principal: Annotated[Principal, Depends(get_principal)]) -> Principal:
        if not has_role(principal, *roles):
            raise HTTPException(status_code=403, detail=f"需要角色: {'/'.join(roles)}")
        return principal

    return dependency


def _interrupt_payload(state: dict) -> dict | None:
    interrupts = state.get("__interrupt__")
    if not interrupts:
        return None
    first = interrupts[0] if isinstance(interrupts, (list, tuple)) else interrupts
    value = getattr(first, "value", None)
    if value is None and isinstance(first, dict):
        value = first.get("value", first)
    return value if isinstance(value, dict) else {"payload": value}


def summarize_state(state: dict, principal: Principal | None = None) -> WorkflowSummary:
    extracted = state.get("extracted") or {}
    if principal is not None and not has_role(principal, "reviewer"):
        extracted = mask_extracted(extracted)

    return WorkflowSummary(
        file_id=state.get("file_id") or "",
        thread_id=state.get("thread_id") or "",
        status=state.get("status") or "",
        contract_type=state.get("contract_type") or "",
        schema_version=state.get("schema_version") or "",
        confidence=state.get("confidence") or {},
        ocr_quality=state.get("ocr_quality") or {},
        missing_fields=state.get("missing_fields") or [],
        validation_errors=state.get("validation_errors") or [],
        extracted={k: FieldResult(**v) for k, v in extracted.items() if isinstance(v, dict)},
        review_required=bool(state.get("review_required")),
        review_reason=state.get("review_reason") or "",
        retry=int(state.get("retry") or 0),
        archive_uri=state.get("archive_uri") or "",
        interrupt=_interrupt_payload(state),
        audit_trail=state.get("audit_trail") or [],
    )
