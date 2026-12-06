"""合同档案 / 检索。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.deps import require_roles
from app.core.security import Principal, has_role, mask_extracted
from app.schemas.contract import ContractListItem
from app.services import search_service

router = APIRouter(prefix="/contracts", tags=["contracts"])


@router.get("", response_model=list[ContractListItem], summary="检索已归档合同")
def list_contracts(
    principal: Annotated[Principal, Depends(require_roles("viewer"))],
    q: str = Query("", description="关键词（标题/编号/甲乙方/文件名）"),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> list[ContractListItem]:
    rows = search_service.search_contracts(q, limit=limit, offset=offset)
    return [ContractListItem(**row) for row in rows]


@router.get("/{file_id}", summary="合同详情（含每字段 value/evidence/page/confidence）")
def get_contract(
    file_id: str,
    principal: Annotated[Principal, Depends(require_roles("viewer"))],
) -> dict:
    doc = search_service.get_contract(file_id)
    if not doc:
        raise HTTPException(status_code=404, detail=f"合同不存在: {file_id}")
    if not has_role(principal, "reviewer"):
        doc = {**doc, "fields": mask_extracted(doc.get("fields") or {})}
    return doc


@router.get("/{file_id}/audit", summary="审计轨迹")
def get_contract_audit(
    file_id: str,
    principal: Annotated[Principal, Depends(require_roles("reviewer"))],
) -> dict:
    doc = search_service.get_contract(file_id)
    if not doc:
        raise HTTPException(status_code=404, detail=f"合同不存在: {file_id}")
    return {"file_id": file_id, "audit_trail": doc.get("audit_trail") or []}
