"""ContractState：LangGraph 的共享小黑板。

约束：
- 只放可 JSON 序列化的数据；大文件放对象存储，State 只存 key。
- 节点返回 partial dict，绝不原地修改 State。
- extracted 使用 merge_dicts 归并；audit_trail 使用 operator.add 追加。
"""

from __future__ import annotations

import operator
from typing import Annotated, List, NotRequired, TypedDict

from app.config import get_settings


def merge_dicts(a: dict, b: dict) -> dict:
    """浅合并：后写入的字段覆盖同名旧字段（retry 合并回 extracted 时使用）。"""
    return {**(a or {}), **(b or {})}


class ContractState(TypedDict):
    # ---------- 核心（题目要求）----------
    file_id: str
    raw_text: str
    pages: List[dict]
    ocr_quality: dict
    contract_type: str
    schema: dict
    extracted: Annotated[dict, merge_dicts]
    missing_fields: List[str]
    validation_errors: List[dict]
    retry: int
    max_retries: int
    review_required: bool
    status: str
    audit_trail: Annotated[List[dict], operator.add]

    # ---------- 扩展（均为可 JSON 序列化的轻量数据）----------
    thread_id: NotRequired[str]
    filename: NotRequired[str]
    mime_type: NotRequired[str]
    file_size: NotRequired[int]
    file_hash: NotRequired[str]
    storage_key: NotRequired[str]
    duplicate_of: NotRequired[str]
    skip_dedupe: NotRequired[bool]
    ocr_attempts: NotRequired[int]
    schema_version: NotRequired[str]
    classify_confidence: NotRequired[float]
    confidence: NotRequired[dict]
    review_reason: NotRequired[str]
    human_reviewed: NotRequired[bool]
    human_decision: NotRequired[dict]
    archived_at: NotRequired[str]
    archive_uri: NotRequired[str]
    prompt_version: NotRequired[str]


def initial_state(
    *,
    staging_key: str,
    filename: str,
    mime_type: str = "application/octet-stream",
    file_size: int = 0,
    thread_id: str = "",
    max_retries: int | None = None,
    file_id: str = "",
    skip_dedupe: bool = False,
) -> ContractState:
    """构造一份完整初始 State（所有核心键都有默认值）。"""
    settings = get_settings()
    return ContractState(
        file_id=file_id,
        raw_text="",
        pages=[],
        ocr_quality={},
        contract_type="",
        schema={},
        extracted={},
        missing_fields=[],
        validation_errors=[],
        retry=0,
        max_retries=settings.max_retries if max_retries is None else max_retries,
        review_required=False,
        status="received",
        audit_trail=[],
        thread_id=thread_id,
        filename=filename,
        mime_type=mime_type,
        file_size=file_size,
        file_hash="",
        storage_key=staging_key,
        skip_dedupe=skip_dedupe,
        ocr_attempts=0,
        schema_version="",
        classify_confidence=0.0,
        confidence={},
        review_reason="",
        human_reviewed=False,
        human_decision={},
        prompt_version=settings.prompt_version,
    )
