"""Celery 异步任务：在 worker 中执行合同工作流。"""

from __future__ import annotations

from typing import Any

from celery import Celery

from app.config import get_settings
from app.core.logging import get_logger, setup_logging

logger = get_logger(__name__)

settings = get_settings()

celery_app = Celery(
    "contract_ms",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
)
celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="Asia/Shanghai",
    enable_utc=True,
    task_track_started=True,
    task_time_limit=600,
    worker_hijack_root_logger=False,
)


def _interrupt_value(result: dict) -> Any:
    raw = result.get("__interrupt__")
    if not raw:
        return None
    first = raw[0] if isinstance(raw, (list, tuple)) else raw
    return getattr(first, "value", None)


@celery_app.task(name="contract_ms.process_contract", bind=True, max_retries=0)
def process_contract_task(self, state: dict) -> dict:
    setup_logging()
    from app.graph.builder import run_workflow

    try:
        result = run_workflow(state, thread_id=state.get("thread_id"))
    except Exception as exc:
        logger.exception("Celery 工作流执行失败")
        return {
            "thread_id": state.get("thread_id"),
            "file_id": state.get("file_id"),
            "status": "failed",
            "error": str(exc),
        }

    return {
        "thread_id": result.get("thread_id"),
        "file_id": result.get("file_id"),
        "status": result.get("status"),
        "contract_type": result.get("contract_type"),
        "review_required": bool(result.get("review_required")),
        "review_reason": result.get("review_reason"),
        "retry": result.get("retry"),
        "archive_uri": result.get("archive_uri"),
        "missing_fields": result.get("missing_fields") or [],
        "validation_errors": result.get("validation_errors") or [],
        "extracted": result.get("extracted") or {},
        "interrupt": _interrupt_value(result),
    }
