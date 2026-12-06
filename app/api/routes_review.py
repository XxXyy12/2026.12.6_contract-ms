"""人工复核：任务列表与 resume。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from starlette.concurrency import run_in_threadpool

from app.api.deps import require_roles, summarize_state
from app.core.logging import get_logger
from app.core.security import Principal
from app.graph.builder import resume_workflow
from app.schemas.contract import ResumeRequest, ReviewTaskItem, WorkflowSummary
from app.services import search_service

logger = get_logger(__name__)

router = APIRouter(prefix="/review", tags=["review"])


@router.get("/tasks", response_model=list[ReviewTaskItem], summary="待人工复核任务")
def list_tasks(
    principal: Annotated[Principal, Depends(require_roles("reviewer"))],
    status: str = Query("pending", description="pending / resolved，空串表示全部"),
    limit: int = Query(50, ge=1, le=200),
) -> list[ReviewTaskItem]:
    tasks = search_service.list_review_tasks(status=status or None, limit=limit)
    return [ReviewTaskItem(**task) for task in tasks]


@router.post("/{thread_id}/resume", response_model=WorkflowSummary, summary="提交人工复核结果并恢复工作流")
async def resume_review(
    thread_id: str,
    payload: ResumeRequest,
    principal: Annotated[Principal, Depends(require_roles("reviewer"))],
) -> WorkflowSummary:
    decision = payload.model_dump(exclude_none=True)
    try:
        result = await run_in_threadpool(lambda: resume_workflow(thread_id, decision))
    except Exception as exc:
        logger.exception("恢复工作流失败 thread_id=%s", thread_id)
        raise HTTPException(
            status_code=409,
            detail=f"无法恢复 thread {thread_id}（可能不存在或未持久化 checkpointer）: {exc}",
        ) from exc
    return summarize_state(result, principal)
