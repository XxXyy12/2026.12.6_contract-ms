"""整图闭环测试：正常归档 / 校验失败重试上限转人工 / 人工恢复归档。"""

from __future__ import annotations

from app.core.storage import get_storage
from app.graph.builder import resume_workflow, run_workflow
from app.services import llm_service, ocr_service, search_service
from app.services.validation import evidence


def _interrupt_value(result: dict):
    raw = result.get("__interrupt__")
    if not raw:
        return None
    first = raw[0] if isinstance(raw, (list, tuple)) else raw
    return getattr(first, "value", first)


def test_happy_path_archives_structured_fields(graph, make_state, purchase_text):
    state = make_state(purchase_text)

    result = run_workflow(state, graph=graph)

    assert result["status"] == "archived", result.get("review_reason")
    assert "__interrupt__" not in result
    assert result["retry"] == 0
    assert result["file_id"]

    fields = result["extracted"]
    assert fields["contract_no"]["value"] == "CG-2024-001"
    assert fields["party_a"]["value"] == "北京星辰科技有限公司"
    assert fields["party_b"]["value"] == "上海云启设备有限公司"
    assert fields["total_amount"]["value"] == "1200000"
    assert fields["signing_date"]["value"] == "2024-03-01"

    # 每个非空字段都有可回查证据
    texts = {p["page"]: p["text"] for p in result["pages"]}
    for name, entry in fields.items():
        if entry.get("value") in (None, ""):
            continue
        assert entry.get("evidence_quote"), name
        assert evidence.similarity(entry["evidence_quote"], texts[entry["page"]]) >= 0.85, name

    node_sequence = [item["node"] for item in result["audit_trail"]]
    for expected in ["ingest", "ocr", "classify", "load_schema", "extract", "validate", "confidence", "archive"]:
        assert expected in node_sequence
    assert "retry" not in node_sequence
    assert result["audit_trail"][-1]["node"] == "archive"

    archived = search_service.get_contract(result["file_id"])
    assert archived is not None
    assert archived["fields"]["total_amount"]["value"] == "1200000"
    assert archived["status"] == "archived"
    assert archived["audit_trail"]


def test_invalid_evidence_retries_then_escalates_and_resume_archives(
    graph, make_state, monkeypatch, purchase_text
):
    calls: list[int] = []

    def fake_extract(text, pages, schema, field_names=None, feedback=None, model=None):
        calls.append(len(field_names or []))
        specs = schema.get("fields", []) if isinstance(schema, dict) else []
        names = field_names or [f["name"] for f in specs]
        return {
            name: {
                "value": "待复核值",
                "evidence_quote": "这段证据并不存在于原文中",
                "page": 1,
                "confidence": 0.4,
                "source": "llm",
                "reason": None,
            }
            for name in names
        }

    monkeypatch.setattr(llm_service, "extract_fields", fake_extract)

    state = make_state(purchase_text, max_retries=1)
    result = run_workflow(state, graph=graph)

    payload = _interrupt_value(result)
    assert payload is not None, "超过重试上限后应 interrupt 等待人工"
    assert result["review_required"] is True
    assert result["retry"] == 1
    assert result["missing_fields"] == []  # 字段都有值，错误来自证据/规则
    assert result["validation_errors"]

    retry_entries = [e for e in result["audit_trail"] if e["node"] == "retry"]
    assert len(retry_entries) == 1
    assert retry_entries[0]["attempt"] == 1
    assert retry_entries[0]["detail"]["feedback"]
    assert "validation_errors" in payload

    # 人工复核后恢复：修正字段应写回，然后归档
    resumed = resume_workflow(
        result["thread_id"],
        {
            "action": "approve",
            "fields": {
                "party_a": "北京星辰科技有限公司",
                "total_amount": "1200000",
            },
            "comment": "已核对原件",
        },
        graph=graph,
    )

    assert resumed["status"] == "archived"
    assert resumed["extracted"]["party_a"]["source"] == "human"
    assert resumed["extracted"]["party_a"]["value"] == "北京星辰科技有限公司"
    assert resumed["human_reviewed"] is True
    assert resumed["human_decision"]["action"] == "approve"

    nodes = [item["node"] for item in resumed["audit_trail"]]
    assert nodes.count("retry") == 1
    assert "human_review" in nodes
    assert nodes[-1] == "archive"


def test_ocr_quality_failure_goes_to_human_and_reject_ends(graph, make_state, monkeypatch):
    def bad_ocr(data, filename, engine=None, params=None):
        return {"text": "@@\ufffd", "pages": [{"page": 1, "text": "@@"}], "meta": {}}

    monkeypatch.setattr(ocr_service, "extract_document", bad_ocr)

    state = make_state("这是一个无法识别的扫描件", filename="scan.png")
    result = run_workflow(state, graph=graph)

    payload = _interrupt_value(result)
    assert payload is not None
    assert result["ocr_quality"]["passed"] is False
    assert result["retry"] == 0
    assert "ocr_quality" in result["review_reason"]

    resumed = resume_workflow(result["thread_id"], {"action": "reject", "comment": "扫描件不可用"}, graph=graph)

    assert resumed["status"] == "rejected"
    assert not get_storage().exists(f"archives/{resumed['file_id']}.json")
    assert [item["node"] for item in resumed["audit_trail"]][-1] == "human_review"
