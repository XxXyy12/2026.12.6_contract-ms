"""抽取节点：结构化输出成功 / 解析失败视为校验失败。"""

from __future__ import annotations

from app.graph.nodes.extract import extract_node
from app.graph.state import initial_state
from app.services import llm_service, schema_service


def _state(purchase_text: str) -> dict:
    schema = schema_service.load_contract_schema("purchase").to_state()
    state = initial_state(staging_key="staging/x.txt", filename="x.txt")
    return {
        **state,
        "schema": schema,
        "raw_text": purchase_text,
        "pages": [{"page": 1, "text": purchase_text}],
    }


def test_extract_merges_structured_fields(monkeypatch, purchase_text):
    fake = {
        "contract_no": {
            "value": "CG-2024-001",
            "evidence_quote": "合同编号：CG-2024-001",
            "page": 1,
            "confidence": 0.93,
            "source": "llm",
            "reason": None,
        },
        "title": {
            "value": "采购合同",
            "evidence_quote": "采购合同",
            "page": 1,
            "confidence": 0.9,
            "source": "llm",
            "reason": None,
        },
    }
    monkeypatch.setattr(llm_service, "extract_fields", lambda *a, **k: fake)

    result = extract_node(_state(purchase_text))

    assert result["status"] == "extracted"
    assert result["extracted"]["contract_no"]["value"] == "CG-2024-001"
    assert result["audit_trail"][0]["node"] == "extract"
    assert result["audit_trail"][0]["model"] == "heuristic"  # 无 LLM Key 时的模型标识


def test_extract_structured_output_failure_becomes_validation_error(monkeypatch, purchase_text):
    def boom(*args, **kwargs):
        raise llm_service.StructuredOutputError("模型返回了非法 JSON")

    monkeypatch.setattr(llm_service, "extract_fields", boom)

    result = extract_node(_state(purchase_text))

    assert result["status"] == "extract_failed"
    assert result["validation_errors"][0]["type"] == "llm_parse"
    assert result["audit_trail"][0]["status"] == "failed"
