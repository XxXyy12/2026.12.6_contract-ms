"""重试节点：读取校验结果，构造定向修复提示，只重提取出错/缺失字段。"""

from __future__ import annotations

from app.config import get_settings
from app.core.audit import audit_entry
from app.core.logging import get_logger
from app.graph.state import ContractState
from app.services import llm_service

logger = get_logger(__name__)


def _build_feedback(state: ContractState, targets: list[str], labels: dict[str, str]) -> str:
    extracted = state.get("extracted") or {}
    missing = state.get("missing_fields") or []
    errors = state.get("validation_errors") or []
    lines: list[str] = []

    for name in missing:
        lines.append(f"- 缺失字段 {name}（{labels.get(name, name)}）：未提取到值，请在原文中重新查找")

    for error in errors:
        field = error.get("field") or "*"
        message = error.get("message") or error.get("type")
        current = ""
        entry = extracted.get(field) if field != "*" else None
        if isinstance(entry, dict) and entry.get("value") not in (None, ""):
            current = f"（当前值: {entry.get('value')!r}，原证据: {(entry.get('evidence_quote') or '')[:80]!r}）"
        lines.append(f"- {field}: {message}{current}")

    lines.append(
        "请只重新抽取这些字段："
        f"{targets}。必须逐字摘录原文作为 evidence_quote，并给出正确页码；"
        "仍无法确定的字段返回 null 并说明原因，禁止编造。"
    )
    return "\n".join(lines)


def retry_node(state: ContractState) -> dict:
    settings = get_settings()
    schema = state.get("schema") or {}
    extracted = state.get("extracted") or {}
    attempt = int(state.get("retry") or 0) + 1
    max_retries = int(state.get("max_retries") or settings.max_retries)

    fields = [f for f in schema.get("fields", []) if isinstance(f, dict) and f.get("name")]
    labels = {f["name"]: f.get("label", f["name"]) for f in fields}
    ordered_names = [f["name"] for f in fields]

    error_fields = [
        e.get("field")
        for e in (state.get("validation_errors") or [])
        if isinstance(e, dict) and e.get("field") not in (None, "", "*")
    ]
    if any(isinstance(e, dict) and e.get("field") == "*" for e in state.get("validation_errors") or []):
        candidates = ordered_names
    else:
        candidates = [*error_fields, *(state.get("missing_fields") or [])]

    human_fields = {
        name for name, entry in extracted.items() if isinstance(entry, dict) and entry.get("source") == "human"
    }
    targets = [name for name in ordered_names if name in set(candidates) and name not in human_fields]
    if not targets:
        targets = [name for name in ordered_names if name not in human_fields]

    feedback = _build_feedback(state, targets, labels)
    logger.info("retry #%s/%s targets=%s", attempt, max_retries, targets)

    try:
        refreshed = llm_service.extract_fields(
            state.get("raw_text") or "",
            state.get("pages") or [],
            schema,
            field_names=targets,
            feedback=feedback,
        )
    except llm_service.StructuredOutputError as exc:
        logger.warning("retry 结构化输出失败: %s", exc)
        return {
            "retry": attempt,
            "status": "retry_failed",
            "audit_trail": [
                audit_entry(
                    "retry",
                    status="failed",
                    attempt=attempt,
                    detail={
                        "target_fields": targets,
                        "feedback": feedback,
                        "error": str(exc),
                    },
                    model=llm_service.model_version(),
                    prompt_version=settings.prompt_version,
                )
            ],
        }

    new_entries = {
        name: entry
        for name, entry in (refreshed or {}).items()
        if name in set(targets) and name not in human_fields
    }

    return {
        "extracted": new_entries,
        "retry": attempt,
        "status": "retried",
        "audit_trail": [
            audit_entry(
                "retry",
                status="ok",
                attempt=attempt,
                detail={
                    "target_fields": targets,
                    "preserved_human_fields": sorted(human_fields & set(targets)),
                    "feedback": feedback,
                    "updated_fields": sorted(new_entries),
                },
                model=llm_service.model_version(),
                prompt_version=settings.prompt_version,
            )
        ],
    }
