"""LLM 服务：强制 structured output（Pydantic），长合同分块抽取。

- 有 LLM_API_KEY：调用 ChatOpenAI.with_structured_output（失败即抛 StructuredOutputError，
  由图中 extract 节点视为校验失败并进入重试）。
- 无 LLM_API_KEY：使用规则/别名启发式抽取（source=heuristic），保证本地可离线跑通全流程。
"""

from __future__ import annotations

import json
import re
from typing import Any

from pydantic import BaseModel, Field, create_model, field_validator, model_validator

from app.config import get_settings
from app.core.logging import get_logger
from app.schemas.field_schema import ContractTypeSchema
from app.services import schema_service
from app.services.validation.rules import normalize_currency, parse_date, parse_money

logger = get_logger(__name__)


class StructuredOutputError(RuntimeError):
    """LLM 返回内容不符合结构化 schema。"""


class FieldExtractionModel(BaseModel):
    value: str | None = Field(
        default=None, description="提取值；无法确定时必须为 null，并在 reason 说明原因"
    )
    evidence_quote: str = Field(default="", description="支持该值的原文逐字摘录，必须来自给定原文")
    page: int | None = Field(default=None, description="证据所在页码，从 1 开始")
    confidence: float = Field(default=0.0, description="0~1 的置信度")
    reason: str | None = Field(default=None, description="提取失败或为 null 的原因")

    @model_validator(mode="before")
    @classmethod
    def _from_scalar(cls, data: Any) -> Any:
        """兼容模型直接返回 "value" / 123 而非完整对象的情况。"""
        if isinstance(data, str):
            return {"value": data}
        if isinstance(data, (int, float)):
            return {"value": str(data)}
        return data

    @field_validator("value", mode="before")
    @classmethod
    def _coerce_value(cls, value: Any) -> str | None:
        return _to_text(value)

    @field_validator("evidence_quote", mode="before")
    @classmethod
    def _coerce_quote(cls, value: Any) -> str:
        return _to_text(value) or ""

    @field_validator("reason", mode="before")
    @classmethod
    def _coerce_reason(cls, value: Any) -> str | None:
        return _to_text(value)

    @field_validator("confidence", mode="before")
    @classmethod
    def _coerce_confidence(cls, value: Any) -> float:
        if isinstance(value, str):
            text = value.strip().lower()
            mapping = {
                "high": 0.9,
                "very high": 0.95,
                "medium": 0.7,
                "mid": 0.7,
                "low": 0.4,
                "very low": 0.2,
                "unknown": 0.0,
                "": 0.0,
            }
            if text in mapping:
                return mapping[text]
            percent = re.search(r"(\d+(?:\.\d+)?)\s*%", text)
            if percent:
                return max(0.0, min(1.0, float(percent.group(1)) / 100))
            number = re.search(r"\d+(?:\.\d+)?", text)
            if number:
                parsed = float(number.group())
                return max(0.0, min(1.0, parsed / 100 if parsed > 1 else parsed))
            return 0.0
        try:
            return max(0.0, min(1.0, float(value)))
        except (TypeError, ValueError):
            return 0.0

    @field_validator("page", mode="before")
    @classmethod
    def _coerce_page(cls, value: Any) -> int | None:
        if value is None or isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            return int(value)
        if isinstance(value, str):
            match = re.search(r"\d+", value)
            return int(match.group()) if match else None
        return None


class ClassifyResult(BaseModel):
    contract_type: str = Field(description="合同类型标识，只能是候选项之一")
    confidence: float = Field(description="0~1 的置信度")
    reason: str = Field(default="", description="判断依据")

    @field_validator("confidence", mode="before")
    @classmethod
    def _coerce_confidence(cls, value: Any) -> float:
        return FieldExtractionModel._coerce_confidence(value)


def _to_text(value: Any) -> str | None:
    """把模型返回的任意标量/列表/对象统一成文本，避免 json_mode 下的类型漂移。"""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (list, tuple)):
        parts = [_to_text(item) for item in value]
        return "\n".join(part for part in parts if part)
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def llm_available() -> bool:
    return bool(get_settings().llm_api_key.strip())


def model_version() -> str:
    return get_settings().llm_model if llm_available() else "heuristic"


def _build_llm() -> Any:
    from langchain_openai import ChatOpenAI

    settings = get_settings()
    kwargs: dict[str, Any] = {
        "model": settings.llm_model,
        "temperature": settings.llm_temperature,
        "api_key": settings.llm_api_key,
        "timeout": 120,
        "max_retries": 1,
    }
    if settings.llm_base_url:
        kwargs["base_url"] = settings.llm_base_url
    return ChatOpenAI(**kwargs)


def _bind_structured(llm: Any, output_model: type[BaseModel]) -> Any:
    """按配置绑定 structured output（DeepSeek 等网关只支持 json_mode）。"""
    mode = get_settings().llm_structured_mode
    if mode == "json_schema":
        return llm.with_structured_output(output_model)
    return llm.with_structured_output(output_model, method=mode)


def _build_output_model(field_names: list[str], descriptions: dict[str, str]) -> type[BaseModel]:
    fields: dict[str, Any] = {}
    for name in field_names:
        fields[name] = (
            FieldExtractionModel | None,
            Field(default=None, description=descriptions.get(name, "")),
        )
    # create_model 的字段名均来自受控 YAML 模板
    return create_model("ContractExtraction", **fields)  # type: ignore[call-overload]


def _chunk_text(pages: list[dict], max_chars: int) -> list[str]:
    """按页拼块；超长页二次切分并保留页码标记。"""
    chunks: list[str] = []
    current: list[str] = []
    size = 0
    for idx, page in enumerate(pages or [], start=1):
        number = page.get("page", idx)
        text = page.get("text") or ""
        if not text.strip():
            continue
        parts = [text[i : i + max_chars] for i in range(0, len(text), max_chars)] or [text]
        for part in parts:
            block = f"<<第{number}页>>\n{part.strip()}"
            if size + len(block) > max_chars and current:
                chunks.append("\n\n".join(current))
                current, size = [], 0
            current.append(block)
            size += len(block)
    if current:
        chunks.append("\n\n".join(current))
    return chunks


def _build_messages(
    chunk: str,
    payload: list[dict],
    feedback: str | None,
) -> list[Any]:
    from langchain_core.messages import HumanMessage, SystemMessage

    system = (
        "你是严谨的合同信息抽取器。只依据原文抽取，不得臆造。"
        "每个字段都必须返回：value、evidence_quote、page、confidence、reason。"
        "value 无法确定时必须为 null 并填写 reason；evidence_quote 必须逐字摘录原文（不能改写）。"
        "日期输出 YYYY-MM-DD；金额输出纯数字字符串（元）；币种输出 ISO 代码（CNY/USD/EUR/HKD/JPY）。"
        "page 为证据所在页码（从 1 开始），必须与原文页码标记一致。"
        "confidence 必须是 0~1 之间的数值（如 0.9），禁止使用 high/medium/low 等文字。"
        "信用代码、项目名称、生效条件、验收期限、知识产权归属、保密期限、违约金条款等字段，"
        "若原文没有明确依据必须返回 value=null 且填写 reason，禁止推测。"
        "必须为模板中的每个字段都返回一个对象（即使 value 为 null），不得省略字段。"
        "必须只返回一个 JSON 对象，键为字段名，值为包含上述键的对象，不要输出任何解释或 Markdown。"
    )
    if feedback:
        system += f"\n上一轮校验发现以下问题，请重点修正：\n{feedback}"

    human = (
        "字段模板（JSON）：\n"
        f"{json.dumps(payload, ensure_ascii=False)}\n\n"
        "原文如下（含页码标记）：\n"
        f"{chunk}"
    )
    return [SystemMessage(content=system), HumanMessage(content=human)]


def _normalize_entry(name: str, raw: dict | None) -> dict:
    if not raw:
        return {
            "value": None,
            "evidence_quote": "",
            "page": None,
            "confidence": 0.0,
            "source": "llm",
            "reason": "LLM 未返回该字段",
        }
    try:
        confidence = float(raw.get("confidence") or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    confidence = max(0.0, min(1.0, confidence))
    page = raw.get("page")
    try:
        page = int(page) if page is not None else None
    except (TypeError, ValueError):
        page = None
    value = raw.get("value")
    if isinstance(value, str):
        value = value.strip()
        if value.lower() in {"null", "none", "n/a", ""}:
            value = None
    return {
        "value": value,
        "evidence_quote": (raw.get("evidence_quote") or "").strip(),
        "page": page,
        "confidence": confidence,
        "source": "llm",
        "reason": raw.get("reason"),
    }


def _merge_entries(left: dict, right: dict) -> dict:
    """多块抽取结果合并：非空优先，置信度高者优先。"""
    if not left:
        return right
    if not right:
        return left
    left_has = left.get("value") not in (None, "")
    right_has = right.get("value") not in (None, "")
    if left_has and not right_has:
        return left
    if right_has and not left_has:
        return right
    if right_has and left_has:
        if float(right.get("confidence") or 0) > float(left.get("confidence") or 0):
            return right
        return left
    return left


def extract_fields(
    text: str,
    pages: list[dict],
    schema: dict | ContractTypeSchema,
    *,
    field_names: list[str] | None = None,
    feedback: str | None = None,
    model: Any | None = None,
) -> dict[str, dict]:
    schema_obj = schema if isinstance(schema, ContractTypeSchema) else ContractTypeSchema.model_validate(schema)
    names = field_names or schema_obj.field_names
    payload = schema_obj.prompt_payload(names)
    descriptions = {item["name"]: item.get("description", "") for item in payload}

    if not llm_available() and model is None:
        return heuristic_extract(text, pages, schema_obj, names)

    settings = get_settings()
    llm = model or _build_llm()
    output_model = _build_output_model(names, descriptions)
    structured = _bind_structured(llm, output_model)

    chunk_source = pages if pages else [{"page": 1, "text": text}]
    chunks = _chunk_text(chunk_source, settings.llm_chunk_chars) or [text]
    merged: dict[str, dict] = {}

    for chunk in chunks:
        try:
            result = structured.invoke(_build_messages(chunk, payload, feedback))
        except Exception as exc:
            raise StructuredOutputError(f"LLM 结构化输出失败: {exc}") from exc
        data = result.model_dump() if hasattr(result, "model_dump") else dict(result or {})
        for name in names:
            entry = _normalize_entry(name, data.get(name))
            merged[name] = _merge_entries(merged.get(name, {}), entry)

    for name in names:
        if name not in merged:
            merged[name] = _normalize_entry(name, None)
    return merged


# ---------------------------------------------------------------------------
# 启发式兜底（无 LLM Key 时使用；不影响有 Key 时的结构化输出约束）
# ---------------------------------------------------------------------------
_STOP_TOKENS = ("（以下简称", "(以下简称", "以下简称", "，", "；", ";")


def _clean_value(raw: str, field_type: str) -> str:
    value = raw.strip().strip("：:=-—> ")
    if field_type != "text":
        for token in _STOP_TOKENS:
            if token in value:
                value = value.split(token)[0]
    value = value.strip(" 　\t,，。;；、\"'“”")
    if field_type == "date":
        parsed = parse_date(value)
        if parsed:
            return parsed.isoformat()
    if field_type in {"money", "number"}:
        amount = parse_money(value)
        if amount is not None:
            return str(int(amount)) if float(amount).is_integer() else f"{amount:g}"
    if field_type == "enum":
        return normalize_currency(value)
    return value[:200]


def heuristic_extract(
    text: str,
    pages: list[dict],
    schema: ContractTypeSchema,
    names: list[str] | None = None,
) -> dict[str, dict]:
    names = names or schema.field_names
    specs = schema.field_map()
    page_list = pages or [{"page": 1, "text": text}]
    lines_by_page: list[tuple[int, list[str]]] = []
    for idx, page in enumerate(page_list, start=1):
        number = int(page.get("page", idx) or idx)
        lines = [ln.strip() for ln in (page.get("text") or "").splitlines() if ln.strip()]
        lines_by_page.append((number, lines))

    results: dict[str, dict] = {}
    for name in names:
        spec = specs.get(name)
        if spec is None:
            continue
        aliases = sorted({spec.label, *spec.aliases, name}, key=len, reverse=True)
        found = None
        for number, lines in lines_by_page:
            for index, line in enumerate(lines):
                alias = next((a for a in aliases if a and a in line), None)
                if not alias:
                    continue
                remainder = line.split(alias, 1)[1]
                if not re.sub(r"[\s:：=\-—>]", "", remainder) and index + 1 < len(lines):
                    remainder = lines[index + 1]
                value = _clean_value(remainder, spec.type)
                if not value:
                    continue
                found = {
                    "value": value,
                    "evidence_quote": line[:300],
                    "page": number,
                    "confidence": 0.82 if len(value) > 1 else 0.5,
                    "source": "heuristic",
                    "reason": None,
                }
                break
            if found:
                break

        if not found and name == "title":
            for number, lines in lines_by_page:
                for line in lines[:10]:
                    if (
                        "合同" in line
                        and len(line) <= 60
                        and "编号" not in line
                        and "：" not in line
                        and ":" not in line
                    ):
                        found = {
                            "value": line.strip(),
                            "evidence_quote": line.strip(),
                            "page": number,
                            "confidence": 0.72,
                            "source": "heuristic",
                            "reason": None,
                        }
                        break
                if found:
                    break

        if not found:
            found = {
                "value": None,
                "evidence_quote": "",
                "page": None,
                "confidence": 0.0,
                "source": "heuristic",
                "reason": "未在文本中找到该字段（无匹配标签）",
            }
        results[name] = found
    return results


# ---------------------------------------------------------------------------
# 合同类型识别
# ---------------------------------------------------------------------------
def classify_contract_type(text: str, candidates: list[str]) -> dict:
    lowered = (text or "").lower()
    if llm_available():
        try:
            llm = _bind_structured(_build_llm(), ClassifyResult)
            prompt = (
                "请判断以下合同属于哪种类型，只能从候选中选择："
                f"{candidates}。\n"
                "必须只返回 JSON：{\"contract_type\": \"...\", \"confidence\": 0~1, \"reason\": \"...\"}。\n\n"
                f"合同文本（节选）：\n{text[:6000]}"
            )
            result = llm.invoke(prompt)
            data = result.model_dump() if hasattr(result, "model_dump") else dict(result or {})
            if data.get("contract_type") in candidates:
                return {
                    "contract_type": data["contract_type"],
                    "confidence": max(0.0, min(1.0, float(data.get("confidence") or 0.0))),
                    "reason": data.get("reason") or "LLM 分类",
                    "source": "llm",
                }
        except Exception as exc:
            logger.warning("LLM 类型识别失败，回退关键词打分: %s", exc)

    contract_type, confidence, hits = schema_service.score_contract_type(lowered)
    if not contract_type:
        return {
            "contract_type": "",
            "confidence": 0.0,
            "reason": "未命中任何合同类型关键词",
            "source": "heuristic",
        }
    return {
        "contract_type": contract_type,
        "confidence": confidence,
        "reason": f"关键词命中: {', '.join(hits)}",
        "source": "heuristic",
    }
