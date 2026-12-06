"""字段模板的 Pydantic 模型（与 schemas/contract_types/*.yaml 对应）。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

FieldType = Literal["string", "text", "number", "money", "date", "enum"]


class FieldSpec(BaseModel):
    name: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    label: str
    type: FieldType = "string"
    required: bool = True
    description: str = ""
    aliases: list[str] = Field(default_factory=list)
    pii: bool = False
    pattern: str | None = None
    enum: list[str] = Field(default_factory=list)

    @field_validator("aliases")
    @classmethod
    def _clean_aliases(cls, value: list[str]) -> list[str]:
        return [v.strip() for v in value if v and v.strip()]


class ContractTypeSchema(BaseModel):
    type: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    name: str
    version: str = "v1"
    description: str = ""
    keywords: list[str] = Field(default_factory=list)
    fields: list[FieldSpec]
    rules: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def _unique_fields(self) -> "ContractTypeSchema":
        names = [f.name for f in self.fields]
        if len(names) != len(set(names)):
            raise ValueError(f"字段模板中存在重复字段: {self.type}")
        return self

    # ---------- 便捷访问 ----------
    @property
    def field_names(self) -> list[str]:
        return [f.name for f in self.fields]

    @property
    def required_names(self) -> list[str]:
        return [f.name for f in self.fields if f.required]

    @property
    def pii_fields(self) -> set[str]:
        return {f.name for f in self.fields if f.pii}

    def field_map(self) -> dict[str, FieldSpec]:
        return {f.name: f for f in self.fields}

    def prompt_payload(self, field_names: list[str] | None = None) -> list[dict]:
        """给 LLM 的字段说明（只保留必要信息，降低 token）。"""
        wanted = set(field_names) if field_names else None
        return [
            {
                "name": f.name,
                "label": f.label,
                "type": f.type,
                "required": f.required,
                "description": f.description,
                "aliases": f.aliases,
                "enum": f.enum,
            }
            for f in self.fields
            if wanted is None or f.name in wanted
        ]

    def to_state(self) -> dict:
        """JSON 可序列化，写入 ContractState.schema。"""
        return self.model_dump()

    @classmethod
    def from_state(cls, data: dict) -> "ContractTypeSchema":
        return cls.model_validate(data)
