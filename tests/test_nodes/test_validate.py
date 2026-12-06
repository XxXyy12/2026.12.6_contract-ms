"""校验纯函数测试：覆盖（防漏）/ 证据（防错）/ 规则。"""

from __future__ import annotations

from app.services import schema_service
from app.services.validation import coverage, evidence, rules


def _entry(value, quote="", page=1, source="llm", confidence=0.9):
    return {
        "value": value,
        "evidence_quote": quote,
        "page": page,
        "confidence": confidence,
        "source": source,
        "reason": None,
    }


def test_coverage_flags_missing_and_unexplained_null():
    schema = {
        "fields": [
            {"name": "a", "required": True},
            {"name": "b", "required": False},
            {"name": "c", "required": True},
            {"name": "d", "required": False},
        ]
    }
    extracted = {
        "a": {"value": "x", "reason": None},
        "b": {"value": None, "reason": "原文未提及"},  # 选填 + 显式原因 → 不算缺失
        "c": {"value": None, "reason": None},  # 必填空值 → 缺失
    }
    assert coverage.check_coverage(schema, extracted) == ["c", "d"]
    stats = coverage.coverage_stats(schema, extracted)
    assert stats["total"] == 4 and stats["covered"] == 2


def test_evidence_exact_fuzzy_page_mismatch_and_missing(purchase_text):
    pages = [{"page": 1, "text": purchase_text}]
    extracted = {
        "contract_no": _entry("CG-2024-001", "合同编号：CG-2024-001"),
        "party_a": _entry("北京星辰科技有限公司", "甲方: 北京星辰科技有限公司"),  # 标点/空格差异
        "party_b": _entry("上海云启设备有限公司", "乙方：深圳某某有限公司"),  # 原文不存在
        "title": _entry("采购合同", "采购合同", page=2),  # 页码越界
        "note": _entry("人工值", "", page=None, source="human"),  # 人工字段跳过证据回查
    }

    errors = evidence.check_evidence(extracted, pages)
    fields = {err["field"] for err in errors}
    assert fields == {"party_b", "title"}
    title_error = next(err for err in errors if err["field"] == "title")
    assert "超出文档页数" in title_error["message"]
    assert all(err["type"] == "evidence" for err in errors)


def test_rules_cover_type_dates_amount_currency_and_cross_field(purchase_text):
    schema = schema_service.load_contract_schema("purchase").to_state()
    extracted = {
        "contract_no": _entry("!!bad!!"),
        "signing_date": _entry("2024-05-10"),
        "effective_date": _entry("2024-04-10"),
        "expiry_date": _entry("2024-06-01"),
        "total_amount": _entry("-100"),
        "amount_in_words": _entry("人民币壹拾万元整"),
        "currency": _entry("ABC"),
        "party_a": _entry("同一公司"),
        "party_b": _entry("同一公司"),
    }

    found = {err["rule"] for err in rules.check_rules(schema, extracted)}
    assert {
        "pattern",
        "date_order",
        "amount_positive",
        "amount_words_mismatch",
        "currency",
        "party_conflict",
    } <= found


def test_rules_accept_valid_entries(purchase_text):
    schema = schema_service.load_contract_schema("purchase").to_state()
    extracted = {
        "contract_no": _entry("CG-2024-001"),
        "signing_date": _entry("2024-03-01"),
        "effective_date": _entry("2024-03-05"),
        "expiry_date": _entry("2025-03-04"),
        "total_amount": _entry("1200000"),
        "amount_in_words": _entry("人民币壹佰贰拾万元整"),
        "currency": _entry("CNY"),
        "party_a": _entry("北京星辰科技有限公司"),
        "party_b": _entry("上海云启设备有限公司"),
    }
    assert rules.check_rules(schema, extracted) == []
