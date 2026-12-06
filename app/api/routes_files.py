"""文件上传 / 扫描接入。"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from starlette.concurrency import run_in_threadpool

from app.api.deps import require_roles, summarize_state
from app.config import get_settings
from app.core.logging import get_logger
from app.core.security import Principal
from app.core.storage import get_storage
from app.graph.builder import run_workflow
from app.graph.state import initial_state
from app.schemas.contract import UploadResponse

logger = get_logger(__name__)

router = APIRouter(prefix="/files", tags=["files"])


async def _process_upload(file: UploadFile, principal: Principal, source: str) -> UploadResponse:
    settings = get_settings()
    filename = file.filename or "contract"
    suffix = Path(filename).suffix.lower()
    if suffix not in settings.allowed_extension_set:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的文件格式 {suffix}，允许: {sorted(settings.allowed_extension_set)}",
        )

    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="文件内容为空")
    if len(data) > settings.upload_max_bytes:
        raise HTTPException(status_code=413, detail=f"文件超过 {settings.upload_max_mb}MB 限制")

    storage = get_storage()
    staging_key = f"staging/{uuid.uuid4().hex}{suffix}"
    storage.put_bytes(staging_key, data, file.content_type or "application/octet-stream")

    thread_id = uuid.uuid4().hex
    state = initial_state(
        staging_key=staging_key,
        filename=filename,
        mime_type=file.content_type or "application/octet-stream",
        file_size=len(data),
        thread_id=thread_id,
    )

    if settings.task_mode == "celery":
        from app.workers.tasks import process_contract_task

        process_contract_task.delay(state)
        return UploadResponse(thread_id=thread_id, status="queued", task_mode="celery", source=source)

    try:
        result = await run_in_threadpool(lambda: run_workflow(state, thread_id=thread_id))
    except Exception as exc:  # 图上异常统一返回 500，审计在节点内部
        logger.exception("工作流执行失败")
        raise HTTPException(status_code=500, detail=f"工作流执行失败: {exc}") from exc

    summary = summarize_state(result, principal)
    return UploadResponse(
        file_id=summary.file_id,
        thread_id=thread_id,
        status=summary.status,
        task_mode="inline",
        source=source,
        result=summary,
    )


@router.post("/upload", response_model=UploadResponse, summary="上传合同文件并跑完整工作流")
async def upload_file(
    file: Annotated[UploadFile, File(description="合同文件：PDF/DOCX/图片/TXT")],
    principal: Annotated[Principal, Depends(require_roles("reviewer"))],
) -> UploadResponse:
    return await _process_upload(file, principal, "upload")


@router.post("/scan", response_model=UploadResponse, summary="扫描仪推流接入（等价上传）")
async def scan_file(
    file: Annotated[UploadFile, File(description="扫描仪生成的文件/图片")],
    principal: Annotated[Principal, Depends(require_roles("reviewer"))],
) -> UploadResponse:
    return await _process_upload(file, principal, "scan")
