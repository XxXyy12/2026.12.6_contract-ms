"""API 请求/响应模型。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class FieldResult(BaseModel):
    value: Any = None
    evidence_quote: str = ""
    page: int | None = None
    confidence: float = 0.0
    source: str = ""
    reason: str | None = None


class WorkflowSummary(BaseModel):
    file_id: str = ""
    thread_id: str = ""
    status: str = ""
    contract_type: str = ""
    schema_version: str = ""
    confidence: dict = Field(default_factory=dict)
    ocr_quality: dict = Field(default_factory=dict)
    missing_fields: list[str] = Field(default_factory=list)
    validation_errors: list[dict] = Field(default_factory=list)
    extracted: dict[str, FieldResult] = Field(default_factory=dict)
    review_required: bool = False
    review_reason: str = ""
    retry: int = 0
    archive_uri: str = ""
    interrupt: dict | None = None
    audit_trail: list[dict] = Field(default_factory=list)


class UploadResponse(BaseModel):
    file_id: str = ""
    thread_id: str
    status: str
    task_mode: str = "inline"
    source: str = "upload"
    result: WorkflowSummary | None = None


class ResumeRequest(BaseModel):
    action: Literal["approve", "reject"] = "approve"
    fields: dict[str, Any] = Field(default_factory=dict, description="人工修正的字段：{字段名: 值}")
    contract_type: str | None = None
    raw_text: str | None = None
    comment: str | None = None


class ContractListItem(BaseModel):
    file_id: str
    title: str | None = None
    filename: str | None = None
    contract_type: str | None = None
    status: str | None = None
    archive_uri: str | None = None
    archived_at: str | None = None


class ReviewTaskItem(BaseModel):
    thread_id: str
    file_id: str | None = None
    status: str = "pending"
    reason: str | None = None
    payload: dict | None = None
    assignee: str | None = None
    created_at: str | None = None
    resolved_at: str | None = None
    decision: dict | None = None
