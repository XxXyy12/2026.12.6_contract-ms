"""重试节点：定向修复、人工字段保护、重试上限与路由。"""

from __future__ import annotations

from app.graph.nodes.retry import retry_node
from app.graph.routers import route_after_validate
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
        "retry": 0,
        "max_retries": 2,
        "extracted": {
            "party_a": {
                "value": "人工确认的甲方",
                "evidence_quote": "",
                "page": None,
                "confidence": 1.0,
                "source": "human",
                "reason": "人工复核修正",
            },
            "total_amount": {
                "value": "abc",
                "evidence_quote": "原文中不存在的金额",
                "page": 1,
                "confidence": 0.8,
                "source": "llm",
                "reason": None,
            },
        },
        "validation_errors": [
            {"type": "rule", "field": "total_amount", "message": "不是合法数值"},
            {"type": "evidence", "field": "party_a", "message": "人工字段证据缺失"},
        ],
        "missing_fields": ["currency"],
    }


def test_retry_only_reextracts_error_fields_and_preserves_human(monkeypatch, purchase_text):
    calls: list[dict] = []

    def fake_extract(text, pages, schema, field_names=None, feedback=None, model=None):
        calls.append({"field_names": field_names, "feedback": feedback})
        return {
            name: {
                "value": "fixed",
                "evidence_quote": "采购合同",
                "page": 1,
                "confidence": 0.9,
                "source": "llm",
                "reason": None,
            }
            for name in field_names or []
        }

    monkeypatch.setattr(llm_service, "extract_fields", fake_extract)

    result = retry_node(_state(purchase_text))

    assert result["retry"] == 1
    assert calls, "应调用抽取服务"
    assert set(calls[0]["field_names"]) == {"total_amount", "currency"}
    assert "party_a" not in calls[0]["field_names"], "人工字段不得被重试覆盖"
    assert "currency" in calls[0]["feedback"]
    assert "total_amount" in calls[0]["feedback"]
    assert "party_a" not in result["extracted"]
    assert result["audit_trail"][0]["attempt"] == 1
    assert result["audit_trail"][0]["detail"]["target_fields"] == ["total_amount", "currency"]


def test_route_after_validate_retry_cap_and_success():
    def state(errors, missing, retry, max_retries):
        return {
            "validation_errors": errors,
            "missing_fields": missing,
            "retry": retry,
            "max_retries": max_retries,
        }

    assert route_after_validate(state([], [], 0, 2)) == "confidence"
    assert route_after_validate(state([], ["currency"], 0, 2)) == "retry"
    assert route_after_validate(state([{"field": "x"}], [], 0, 2)) == "retry"
    assert route_after_validate(state([{"field": "x"}], [], 1, 2)) == "retry"
    assert route_after_validate(state([{"field": "x"}], [], 2, 2)) == "human_review"
    assert route_after_validate(state([{"field": "x"}], [], 0, 0)) == "human_review"
