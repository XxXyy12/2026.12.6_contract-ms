"""审计日志：生成写入 State 的条目，以及 best-effort 落库。"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from app.core.logging import get_logger

logger = get_logger(__name__)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def safe_json(obj: Any) -> Any:
    """保证 detail 一定可 JSON 序列化（State 约束）。"""
    try:
        return json.loads(json.dumps(obj, ensure_ascii=False, default=str))
    except Exception:
        return {"_unserializable": str(obj)}


def audit_entry(
    node: str,
    *,
    status: str = "ok",
    attempt: int = 0,
    detail: Any = None,
    model: str | None = None,
    prompt_version: str | None = None,
    **extra: Any,
) -> dict:
    entry = {
        "node": node,
        "status": status,
        "attempt": attempt,
        "ts": utc_now_iso(),
        "detail": safe_json(detail) if detail is not None else None,
        "model": model,
        "prompt_version": prompt_version,
    }
    entry.update(safe_json(extra))
    logger.info(
        "audit node=%s status=%s attempt=%s detail=%s",
        node,
        status,
        attempt,
        json.dumps(entry.get("detail"), ensure_ascii=False)[:500] if entry.get("detail") else "",
    )
    return entry


def record_audit(
    db: Any,
    *,
    node: str,
    file_id: str | None = None,
    thread_id: str | None = None,
    attempt: int = 0,
    status: str = "ok",
    detail: Any = None,
    model: str | None = None,
    prompt_version: str | None = None,
) -> None:
    """写 audit_logs 表；数据库不可用时只记本地日志，不影响主流程。"""
    if db is None:
        return
    try:
        from app.db.models import AuditLog

        db.add(
            AuditLog(
                file_id=file_id,
                thread_id=thread_id,
                node=node,
                attempt=attempt,
                status=status,
                detail=safe_json(detail) if detail is not None else None,
                model=model,
                prompt_version=prompt_version,
            )
        )
        db.commit()
    except Exception as exc:  # pragma: no cover - 依赖外部数据库
        logger.warning("审计落库失败 node=%s: %s", node, exc)
        try:
            db.rollback()
        except Exception:
            pass


def record_audit_trail(db: Any, trail: list[dict], file_id: str | None, thread_id: str | None) -> None:
    for item in trail or []:
        record_audit(
            db,
            node=item.get("node", "unknown"),
            file_id=file_id,
            thread_id=thread_id,
            attempt=int(item.get("attempt", 0) or 0),
            status=item.get("status", "ok"),
            detail=item.get("detail"),
            model=item.get("model"),
            prompt_version=item.get("prompt_version"),
        )
