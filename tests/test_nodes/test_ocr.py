"""OCR 节点：质量门 + 换参数重试一次。"""

from __future__ import annotations

import io

from app.core.storage import get_storage
from app.graph.nodes.ocr import ocr_node
from app.graph.state import initial_state
from app.services import ocr_service


def _state() -> dict:
    key = "staging/scan.png"
    get_storage().put_bytes(key, b"fake-image-bytes", "image/png")
    return initial_state(staging_key=key, filename="scan.png", mime_type="image/png")


def test_quality_gate_retries_with_new_params_then_requires_review(monkeypatch):
    calls: list[dict] = []

    def fake_extract(data, filename, engine=None, params=None):
        calls.append(dict(params or {}))
        return {"text": "@@@\ufffd@@", "pages": [{"page": 1, "text": "@@@"}], "meta": {}}

    monkeypatch.setattr(ocr_service, "extract_document", fake_extract)

    result = ocr_node(_state())

    assert len(calls) == 2  # 初次 + 换参数一次
    assert calls[1]["dpi"] > calls[0]["dpi"]
    assert result["ocr_attempts"] == 2
    assert result["ocr_quality"]["passed"] is False
    assert result["review_required"] is True
    assert result["status"] == "review_required"
    assert result["audit_trail"][0]["attempt"] == 2


def test_quality_gate_passes_on_first_attempt(monkeypatch):
    text = (
        "采购合同\n合同编号：CG-2024-001\n甲方：北京星辰科技有限公司\n"
        "乙方：上海云启设备有限公司\n合同总金额：1200000.00元"
    )
    pages = [{"page": 1, "text": text}]

    def fake_extract(data, filename, engine=None, params=None):
        return {"text": text, "pages": pages, "meta": {"parser": "fake"}}

    monkeypatch.setattr(ocr_service, "extract_document", fake_extract)

    result = ocr_node(_state())

    assert result["ocr_attempts"] == 1
    assert result["ocr_quality"]["passed"] is True
    assert result["ocr_quality"]["key_terms_found"]
    assert result["status"] == "ocr_done"
    assert result["review_required"] is False
    assert result["pages"] == pages


def test_image_only_pdf_uses_configured_ocr_engine(monkeypatch):
    """扫描版 PDF（无文本层）应栅格化并调用指定引擎的 OCR。"""
    from PIL import Image
    import pymupdf

    image_buf = io.BytesIO()
    Image.new("RGB", (400, 200), "white").save(image_buf, format="PNG")
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_image(pymupdf.Rect(0, 0, 595, 842), stream=image_buf.getvalue())
    pdf_bytes = doc.tobytes()
    doc.close()

    calls: list[str | None] = []

    def fake_ocr(data, engine=None, params=None):
        calls.append(engine)
        text = "采购合同\n甲方：北京星辰科技有限公司\n乙方：上海云启设备有限公司\n合同总金额：1200000.00"
        return {"text": text, "blocks": [], "meta": {"engine": engine}}

    monkeypatch.setattr(ocr_service, "ocr_image", fake_ocr)

    result = ocr_service.extract_document(pdf_bytes, "scan.pdf", engine="paddle", params={"dpi": 150})

    assert calls == ["paddle"]
    assert result["pages"][0]["ocr"] is True
    assert "采购合同" in result["text"]
    assert result["meta"]["ocr_pages"] == 1
