"""归档索引、检索与人工复核任务（PostgreSQL 优先，本地归档 JSON 兜底）。"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import or_, select

from app.core.audit import record_audit_trail, utc_now_iso
from app.core.logging import get_logger
from app.core.storage import get_storage
from app.db.session import session_scope

logger = get_logger(__name__)

ARCHIVE_PREFIX = "archives/"
REVIEW_PREFIX = "review_tasks/"


def _field_values(extracted: dict) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for name, entry in (extracted or {}).items():
        if isinstance(entry, dict):
            values[name] = entry.get("value")
        else:
            values[name] = entry
    return values


def _search_text(state: dict) -> str:
    values = _field_values(state.get("extracted") or {})
    parts = [
        str(state.get("filename") or ""),
        str(state.get("contract_type") or ""),
        str(values.get("title") or ""),
        str(values.get("contract_no") or ""),
        str(values.get("party_a") or ""),
        str(values.get("party_b") or ""),
        str(values.get("service_scope") or ""),
    ]
    return " ".join(p for p in parts if p and p != "None")


def build_archive_doc(state: dict, extra_audit: dict | None = None) -> dict:
    trail = list(state.get("audit_trail") or [])
    if extra_audit:
        trail = [*trail, extra_audit]
    values = _field_values(state.get("extracted") or {})
    archived_at = utc_now_iso()
    return {
        "file_id": state.get("file_id"),
        "thread_id": state.get("thread_id"),
        "filename": state.get("filename"),
        "file_hash": state.get("file_hash"),
        "mime_type": state.get("mime_type"),
        "storage_key": state.get("storage_key"),
        "contract_type": state.get("contract_type"),
        "schema_version": state.get("schema_version"),
        "status": "archived",
        "previous_status": state.get("status"),
        "archived_at": archived_at,
        "title": values.get("title") or state.get("filename"),
        "search_text": _search_text(state),
        "fields": state.get("extracted") or {},
        "missing_fields": state.get("missing_fields") or [],
        "validation_errors": state.get("validation_errors") or [],
        "confidence": state.get("confidence") or {},
        "ocr_quality": state.get("ocr_quality") or {},
        "ocr_attempts": state.get("ocr_attempts", 0),
        "retry": state.get("retry", 0),
        "human_reviewed": bool(state.get("human_reviewed")),
        "audit_trail": trail,
    }


def _save_to_db(state: dict, doc: dict) -> bool:
    from app.db.models import Contract, ContractVersion, ExtractedField

    with session_scope() as db:
        if db is None:
            return False
        contract = db.execute(select(Contract).where(Contract.file_id == state.get("file_id"))).scalar_one_or_none()
        if contract is None:
            contract = Contract(file_id=state.get("file_id") or "")
            db.add(contract)
            db.flush()
        contract.file_hash = state.get("file_hash")
        contract.filename = state.get("filename")
        contract.content_type = state.get("mime_type")
        contract.contract_type = state.get("contract_type")
        contract.title = doc.get("title")
        contract.status = "archived"

        version_no = (db.query(ContractVersion).filter(ContractVersion.contract_id == contract.id).count()) + 1
        version = ContractVersion(
            contract_id=contract.id,
            version_no=version_no,
            storage_key=state.get("storage_key"),
            raw_text=state.get("raw_text"),
            pages={"pages": state.get("pages") or []},
            ocr_quality=state.get("ocr_quality"),
            schema_snapshot=state.get("schema"),
        )
        db.add(version)
        db.flush()
        for name, entry in (state.get("extracted") or {}).items():
            if not isinstance(entry, dict):
                continue
            value = entry.get("value")
            db.add(
                ExtractedField(
                    version_id=version.id,
                    field_name=name,
                    value_text=None if value is None else str(value),
                    value_json=entry,
                    evidence_quote=entry.get("evidence_quote"),
                    page=entry.get("page"),
                    confidence=float(entry.get("confidence") or 0.0),
                    source=entry.get("source"),
                )
            )
        contract.current_version_id = version.id
        db.flush()
        record_audit_trail(db, doc.get("audit_trail") or [], state.get("file_id"), state.get("thread_id"))
        return True


def persist_archive(state: dict, extra_audit: dict | None = None) -> dict:
    storage = get_storage()
    doc = build_archive_doc(state, extra_audit)
    file_id = state.get("file_id") or "unknown"
    uri = storage.put_json(f"{ARCHIVE_PREFIX}{file_id}.json", doc)

    db_saved = False
    try:
        db_saved = _save_to_db(state, doc)
    except Exception as exc:  # pragma: no cover - 依赖外部数据库
        logger.warning("归档元数据落库失败，已保留本地归档 JSON: %s", exc)

    return {"uri": uri, "db_saved": db_saved, "doc": doc}


def find_archived_file(file_id: str) -> dict | None:
    if not file_id:
        return None
    storage = get_storage()
    if storage.exists(f"{ARCHIVE_PREFIX}{file_id}.json"):
        try:
            return storage.get_json(f"{ARCHIVE_PREFIX}{file_id}.json")
        except Exception:
            pass
    try:
        from app.db.models import Contract

        with session_scope() as db:
            if db is None:
                return None
            contract = db.execute(
                select(Contract).where(Contract.file_id == file_id, Contract.status == "archived")
            ).scalar_one_or_none()
            if contract:
                return {"file_id": contract.file_id, "status": contract.status}
    except Exception as exc:  # pragma: no cover
        logger.warning("查询归档记录失败: %s", exc)
    return None


def get_contract(file_id: str) -> dict | None:
    storage = get_storage()
    key = f"{ARCHIVE_PREFIX}{file_id}.json"
    if storage.exists(key):
        try:
            return storage.get_json(key)
        except Exception as exc:
            logger.warning("读取归档 JSON 失败: %s", exc)
    # DB 兜底：重建一个简版文档
    try:
        from app.db.models import Contract, ContractVersion, ExtractedField

        with session_scope() as db:
            if db is None:
                return None
            contract = db.execute(select(Contract).where(Contract.file_id == file_id)).scalar_one_or_none()
            if contract is None:
                return None
            version = (
                db.execute(
                    select(ContractVersion)
                    .where(ContractVersion.contract_id == contract.id)
                    .order_by(ContractVersion.version_no.desc())
                )
                .scalars()
                .first()
            )
            fields: dict = {}
            if version:
                for row in db.query(ExtractedField).filter(ExtractedField.version_id == version.id).all():
                    fields[row.field_name] = {
                        "value": row.value_text,
                        "evidence_quote": row.evidence_quote,
                        "page": row.page,
                        "confidence": row.confidence,
                        "source": row.source,
                    }
            return {
                "file_id": contract.file_id,
                "contract_type": contract.contract_type,
                "status": contract.status,
                "title": contract.title,
                "filename": contract.filename,
                "fields": fields,
            }
    except Exception as exc:  # pragma: no cover
        logger.warning("查询合同详情失败: %s", exc)
    return None


def list_archives() -> list[dict]:
    storage = get_storage()
    docs: list[dict] = []
    for key in storage.list_keys(ARCHIVE_PREFIX):
        if not key.endswith(".json"):
            continue
        try:
            doc = storage.get_json(key)
            docs.append(
                {
                    "file_id": doc.get("file_id"),
                    "filename": doc.get("filename"),
                    "contract_type": doc.get("contract_type"),
                    "title": doc.get("title"),
                    "status": doc.get("status"),
                    "archived_at": doc.get("archived_at"),
                    "search_text": doc.get("search_text", ""),
                }
            )
        except Exception:
            continue
    return docs


def search_contracts(query: str, limit: int = 20, offset: int = 0) -> list[dict]:
    query = (query or "").strip()
    try:
        from app.db.models import Contract, ExtractedField

        with session_scope() as db:
            if db is not None:
                stmt = select(Contract).where(Contract.status == "archived")
                if query:
                    pattern = f"%{query}%"
                    sub = (
                        select(Contract.file_id)
                        .join(ExtractedField, ExtractedField.version_id == Contract.current_version_id)
                        .where(ExtractedField.value_text.ilike(pattern))
                    )
                    stmt = stmt.where(
                        or_(
                            Contract.title.ilike(pattern),
                            Contract.filename.ilike(pattern),
                            Contract.file_id.ilike(pattern),
                            Contract.file_id.in_(sub),
                        )
                    )
                stmt = stmt.order_by(Contract.updated_at.desc()).offset(offset).limit(limit)
                rows = db.execute(stmt).scalars().all()
                return [
                    {
                        "file_id": row.file_id,
                        "title": row.title,
                        "filename": row.filename,
                        "contract_type": row.contract_type,
                        "status": row.status,
                        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
                    }
                    for row in rows
                ]
    except Exception as exc:  # pragma: no cover
        logger.warning("数据库检索失败，回退本地索引: %s", exc)

    docs = list_archives()
    if query:
        lowered = query.lower()
        docs = [
            d
            for d in docs
            if lowered in json.dumps(d, ensure_ascii=False).lower()
            or lowered in (d.get("filename") or "").lower()
        ]
    docs.sort(key=lambda d: d.get("archived_at") or "", reverse=True)
    return docs[offset : offset + limit]


# ---------------------------------------------------------------------------
# 人工复核任务
# ---------------------------------------------------------------------------
def _review_key(thread_id: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", thread_id or "unknown")
    return f"{REVIEW_PREFIX}{safe}.json"


def create_review_task(
    *,
    thread_id: str,
    file_id: str,
    reason: str,
    payload: dict,
    assignee: str | None = None,
) -> dict:
    task = {
        "thread_id": thread_id,
        "file_id": file_id,
        "status": "pending",
        "reason": reason,
        "payload": payload,
        "assignee": assignee,
        "created_at": utc_now_iso(),
        "decision": None,
    }
    storage = get_storage()
    key = _review_key(thread_id)
    if storage.exists(key):
        try:
            existing = storage.get_json(key)
            task["created_at"] = existing.get("created_at") or task["created_at"]
            if existing.get("status") == "pending":
                task["payload"] = existing.get("payload") or payload
        except Exception:
            pass
    storage.put_json(key, task)

    try:
        from app.db.models import Contract, ReviewTask

        with session_scope() as db:
            if db is not None:
                contract = db.execute(select(Contract).where(Contract.file_id == file_id)).scalar_one_or_none()
                row = db.execute(select(ReviewTask).where(ReviewTask.thread_id == thread_id)).scalar_one_or_none()
                if row is None:
                    row = ReviewTask(thread_id=thread_id)
                    db.add(row)
                row.file_id = file_id
                row.contract_id = contract.id if contract else None
                row.status = "pending"
                row.reason = reason
                row.payload = payload
                row.assignee = assignee
                row.resolved_at = None
    except Exception as exc:  # pragma: no cover
        logger.warning("复核任务落库失败: %s", exc)
    return task


def complete_review_task(thread_id: str, decision: dict) -> None:
    storage = get_storage()
    key = _review_key(thread_id)
    if storage.exists(key):
        try:
            task = storage.get_json(key)
            task["status"] = "resolved"
            task["decision"] = decision
            task["resolved_at"] = utc_now_iso()
            storage.put_json(key, task)
        except Exception as exc:
            logger.warning("更新本地复核任务失败: %s", exc)

    try:
        from app.db.models import ReviewTask

        with session_scope() as db:
            if db is not None:
                row = db.execute(select(ReviewTask).where(ReviewTask.thread_id == thread_id)).scalar_one_or_none()
                if row:
                    row.status = "resolved"
                    row.decision = decision
                    row.resolved_at = datetime.now(timezone.utc)
    except Exception as exc:  # pragma: no cover
        logger.warning("更新复核任务失败: %s", exc)


def list_review_tasks(status: str | None = "pending", limit: int = 50) -> list[dict]:
    tasks: list[dict] = []
    try:
        from app.db.models import ReviewTask

        with session_scope() as db:
            if db is not None:
                stmt = select(ReviewTask)
                if status:
                    stmt = stmt.where(ReviewTask.status == status)
                stmt = stmt.order_by(ReviewTask.created_at.desc()).limit(limit)
                rows = db.execute(stmt).scalars().all()
                if rows:
                    return [
                        {
                            "thread_id": r.thread_id,
                            "file_id": r.file_id,
                            "status": r.status,
                            "reason": r.reason,
                            "payload": r.payload,
                            "assignee": r.assignee,
                            "created_at": r.created_at.isoformat() if r.created_at else None,
                            "resolved_at": r.resolved_at.isoformat() if r.resolved_at else None,
                        }
                        for r in rows
                    ]
    except Exception as exc:  # pragma: no cover
        logger.warning("查询复核任务失败，回退本地: %s", exc)

    storage = get_storage()
    for key in storage.list_keys(REVIEW_PREFIX):
        if not key.endswith(".json"):
            continue
        try:
            task = storage.get_json(key)
        except Exception:
            continue
        if status and task.get("status") != status:
            continue
        tasks.append(task)
    tasks.sort(key=lambda t: t.get("created_at") or "", reverse=True)
    return tasks[:limit]
