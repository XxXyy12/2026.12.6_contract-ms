"""人工复核节点：使用 LangGraph interrupt() 暂停，checkpoint 恢复后合并人工修正。"""

from __future__ import annotations

from typing import Any

from langgraph.types import interrupt

from app.core.audit import audit_entry
from app.core.logging import get_logger
from app.graph.state import ContractState
from app.services import schema_service, search_service

logger = get_logger(__name__)


def _fallback_type(current: str) -> str:
    candidates = [item["type"] for item in schema_service.list_contract_types()]
    if current in candidates:
        return current
    return candidates[0] if candidates else ""


def _extracted_summary(extracted: dict) -> dict:
    summary: dict[str, Any] = {}
    for name, entry in (extracted or {}).items():
        if not isinstance(entry, dict):
            continue
        summary[name] = {
            "value": entry.get("value"),
            "confidence": entry.get("confidence"),
            "source": entry.get("source"),
            "page": entry.get("page"),
            "evidence_quote": (entry.get("evidence_quote") or "")[:200],
        }
    return summary


def human_review_node(state: ContractState) -> dict:
    thread_id = state.get("thread_id") or state.get("file_id") or "unknown"
    reason = state.get("review_reason") or "manual_review"
    payload = {
        "file_id": state.get("file_id"),
        "thread_id": thread_id,
        "filename": state.get("filename"),
        "reason": reason,
        "contract_type": state.get("contract_type"),
        "missing_fields": state.get("missing_fields") or [],
        "validation_errors": state.get("validation_errors") or [],
        "confidence": state.get("confidence") or {},
        "retry": state.get("retry"),
        "ocr_quality": state.get("ocr_quality") or {},
        "extracted": _extracted_summary(state.get("extracted") or {}),
        "resume_hint": {
            "action": "approve / reject",
            "fields": "{字段名: 修正值}，人工修正字段 source=human，重试不可覆盖",
            "contract_type": "可选，人工指定合同类型",
            "raw_text": "可选，人工补录原文（OCR 失败时）",
        },
    }

    try:
        search_service.create_review_task(
            thread_id=thread_id,
            file_id=state.get("file_id") or "",
            reason=reason,
            payload=payload,
            assignee=None,
        )
    except Exception as exc:  # 复核任务落库失败不影响暂停
        logger.warning("创建复核任务失败: %s", exc)

    decision = interrupt(payload)
    if not isinstance(decision, dict):
        decision = {"action": str(decision)}
    action = str(decision.get("action") or "approve").lower()

    schema = state.get("schema") or {}
    schema_names = {f["name"] for f in schema.get("fields", []) if isinstance(f, dict) and f.get("name")}

    human_fields = decision.get("fields") or {}
    human_entries: dict[str, dict] = {}
    skipped_fields: list[str] = []
    if isinstance(human_fields, dict):
        for name, value in human_fields.items():
            if schema_names and name not in schema_names:
                skipped_fields.append(name)
                continue
            if not schema_names:
                skipped_fields.append(name)
                continue
            if isinstance(value, dict):
                entry = {
                    "value": value.get("value"),
                    "evidence_quote": (value.get("evidence_quote") or "").strip(),
                    "page": value.get("page"),
                    "confidence": 1.0 if value.get("value") not in (None, "") else 0.0,
                    "source": "human",
                    "reason": value.get("reason") or "人工复核修正",
                }
            else:
                entry = {
                    "value": value,
                    "evidence_quote": "",
                    "page": None,
                    "confidence": 1.0 if value not in (None, "") else 0.0,
                    "source": "human",
                    "reason": "人工复核修正",
                }
            human_entries[name] = entry

    updates: dict = {
        "extracted": human_entries,
        "human_reviewed": True,
        "human_decision": {
            "action": action,
            "fields": sorted(human_entries),
            "comment": decision.get("comment"),
        },
        "review_required": False,
        "review_reason": "",
        "status": "rejected" if action == "reject" else "review_approved",
    }

    chosen_type = decision.get("contract_type")
    if isinstance(chosen_type, str) and chosen_type.strip():
        updates["contract_type"] = chosen_type.strip()
    elif not state.get("contract_type"):
        updates["contract_type"] = _fallback_type("")

    raw_text = decision.get("raw_text")
    if isinstance(raw_text, str) and raw_text.strip():
        updates["raw_text"] = raw_text
        updates["pages"] = [
            {
                "page": 1,
                "text": raw_text,
                "blocks": [],
                "width": 0,
                "height": 0,
                "ocr": False,
                "human_supplied": True,
            }
        ]

    final_type = updates.get("contract_type") or state.get("contract_type") or ""
    if schema and final_type and schema.get("type") != final_type:
        # 人工改了类型：清空模板，路由回 load_schema 重新加载
        updates["schema"] = {}

    updates["audit_trail"] = [
        audit_entry(
            "human_review",
            status="rejected" if action == "reject" else "ok",
            attempt=int(state.get("retry") or 0),
            detail={
                "action": action,
                "reason": reason,
                "updated_fields": sorted(human_entries),
                "skipped_fields": skipped_fields,
                "contract_type": final_type,
                "comment": decision.get("comment"),
            },
        )
    ]

    try:
        search_service.complete_review_task(thread_id, decision)
    except Exception as exc:
        logger.warning("关闭复核任务失败: %s", exc)

    return updates
