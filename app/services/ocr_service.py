"""文档解析 / OCR 服务：PDF、Word、图片、纯文本。

- PDF 优先抽取文本层（PyMuPDF），文本层不足时栅格化后 OCR；PyMuPDF 失败回退 pdfplumber。
- OCR 引擎支持 tesseract / paddle，可配置。
- 输出 pages（含坐标 blocks），供证据回查与版面质量评估使用。
"""

from __future__ import annotations

import io
import re
from pathlib import Path
from typing import Any

from app.config import get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)

KEY_TERMS = ("甲方", "乙方", "合同", "协议", "金额")


class OCRRuntimeError(RuntimeError):
    pass


def _decode_text(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _line_blocks_from_tesseract(data: dict) -> list[dict]:
    lines: dict[tuple[int, int, int], dict] = {}
    for i, word in enumerate(data.get("text", [])):
        text = (word or "").strip()
        if not text:
            continue
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        try:
            conf = float(data["conf"][i])
        except (TypeError, ValueError):
            conf = -1.0
        left, top = data["left"][i], data["top"][i]
        width, height = data["width"][i], data["height"][i]
        block = lines.setdefault(
            key,
            {"text": "", "bbox": [left, top, left + width, top + height], "confidence": conf},
        )
        block["text"] = f"{block['text']} {text}".strip()
        block["bbox"] = [
            min(block["bbox"][0], left),
            min(block["bbox"][1], top),
            max(block["bbox"][2], left + width),
            max(block["bbox"][3], top + height),
        ]
        block["confidence"] = max(block["confidence"], conf)
    return list(lines.values())


def _configure_tesseract(pytesseract: Any) -> None:
    """支持通过 TESSERACT_CMD 指定 Windows 下的 tesseract.exe 路径。"""
    cmd = get_settings().tesseract_cmd.strip()
    if cmd:
        pytesseract.pytesseract.tesseract_cmd = cmd


def _ocr_image_tesseract(data: bytes, lang: str, psm: int) -> tuple[str, list[dict], dict]:
    try:
        import pytesseract
        from PIL import Image
        from pytesseract import Output
    except ImportError as exc:  # pragma: no cover
        raise OCRRuntimeError(f"pytesseract/Pillow 未安装: {exc}") from exc

    _configure_tesseract(pytesseract)
    image = Image.open(io.BytesIO(data))
    if image.mode not in ("L", "RGB"):
        image = image.convert("RGB")
    try:
        payload = pytesseract.image_to_data(
            image,
            lang=lang,
            config=f"--oem 3 --psm {psm}",
            output_type=Output.DICT,
        )
    except Exception as exc:  # pragma: no cover - 依赖本机 tesseract
        raise OCRRuntimeError(
            "Tesseract OCR 执行失败，请确认已安装 tesseract 可执行文件并配置 OCR_LANG（chi_sim+eng）"
        ) from exc

    blocks = _line_blocks_from_tesseract(payload)
    text = "\n".join(b["text"] for b in blocks if b["text"]).strip()
    confs = [b["confidence"] for b in blocks if b["confidence"] >= 0]
    meta = {
        "engine": "tesseract",
        "psm": psm,
        "lang": lang,
        "avg_confidence": round(sum(confs) / len(confs) / 100, 4) if confs else 0.0,
    }
    return text, blocks, meta


def _ocr_image_paddle(data: bytes, lang: str, psm: int) -> tuple[str, list[dict], dict]:  # pragma: no cover
    try:
        import numpy as np
        from PIL import Image
        from paddleocr import PaddleOCR
    except ImportError as exc:
        raise OCRRuntimeError("PaddleOCR 未安装（pip install paddleocr paddlepaddle）") from exc

    image = np.array(Image.open(io.BytesIO(data)).convert("RGB"))
    paddle_lang = "ch" if "chi" in (lang or "").lower() else "en"
    try:
        ocr = PaddleOCR(use_angle_cls=True, lang=paddle_lang, show_log=False)
    except TypeError:  # PaddleOCR 版本差异
        ocr = PaddleOCR(use_angle_cls=True, lang=paddle_lang)
    result = ocr.ocr(image, cls=True) or []
    blocks: list[dict] = []
    lines: list[str] = []
    confs: list[float] = []
    for page in result:
        for item in page or []:
            box, (text, conf) = item
            xs = [p[0] for p in box]
            ys = [p[1] for p in box]
            blocks.append(
                {"text": text, "bbox": [min(xs), min(ys), max(xs), max(ys)], "confidence": round(float(conf), 4)}
            )
            lines.append(text)
            confs.append(float(conf))
    meta = {
        "engine": "paddle",
        "lang": "ch",
        "avg_confidence": round(sum(confs) / len(confs), 4) if confs else 0.0,
    }
    return "\n".join(lines).strip(), blocks, meta


def ocr_image(data: bytes, engine: str | None = None, params: dict | None = None) -> dict:
    settings = get_settings()
    params = params or {}
    engine = engine or params.get("engine") or settings.ocr_engine
    lang = params.get("lang") or settings.ocr_lang
    psm = int(params.get("psm", 3))
    if engine == "paddle":  # pragma: no cover
        text, blocks, meta = _ocr_image_paddle(data, lang, psm)
    else:
        text, blocks, meta = _ocr_image_tesseract(data, lang, psm)
    return {"text": text, "blocks": blocks, "meta": meta}


def _pdf_with_fitz(data: bytes, params: dict) -> dict:
    try:
        import pymupdf as fitz  # PyMuPDF >= 1.24 推荐入口
    except ImportError:  # pragma: no cover - 旧版本兼容
        import fitz

    settings = get_settings()
    dpi = int(params.get("dpi", settings.ocr_dpi))
    min_chars = int(params.get("min_page_chars", settings.ocr_min_page_chars))
    pages: list[dict] = []
    meta: dict = {"parser": "pymupdf", "ocr_pages": 0}

    doc = fitz.open(stream=data, filetype="pdf")
    try:
        for index, page in enumerate(doc, start=1):
            raw_text = page.get_text("text") or ""
            blocks = []
            for block in page.get_text("blocks"):
                if len(block) >= 5 and block[6] == 0:
                    blocks.append(
                        {
                            "text": str(block[4]).strip(),
                            "bbox": [round(float(v), 2) for v in block[:4]],
                        }
                    )
            used_ocr = False
            if len(re.sub(r"\s", "", raw_text)) < min_chars:
                try:
                    pix = page.get_pixmap(dpi=dpi)
                    ocr_result = ocr_image(
                        pix.tobytes("png"),
                        engine=params.get("engine"),
                        params=params,
                    )
                    if ocr_result["text"].strip():
                        raw_text = ocr_result["text"]
                        blocks = ocr_result["blocks"]
                        used_ocr = True
                        meta["ocr_pages"] += 1
                except OCRRuntimeError as exc:
                    logger.warning("第 %s 页 OCR 失败（保留文本层）: %s", index, exc)
                    meta.setdefault("ocr_errors", []).append(str(exc))
            pages.append(
                {
                    "page": index,
                    "text": raw_text.strip(),
                    "blocks": blocks,
                    "width": round(page.rect.width, 2),
                    "height": round(page.rect.height, 2),
                    "ocr": used_ocr,
                }
            )
    finally:
        doc.close()

    text = "\n\n".join(p["text"] for p in pages if p["text"])
    return {"text": text, "pages": pages, "meta": meta}


def _pdf_with_pdfplumber(data: bytes) -> dict:  # pragma: no cover - 兜底路径
    import pdfplumber

    pages: list[dict] = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for index, page in enumerate(pdf.pages, start=1):
            text = (page.extract_text() or "").strip()
            pages.append(
                {
                    "page": index,
                    "text": text,
                    "blocks": [],
                    "width": float(page.width),
                    "height": float(page.height),
                    "ocr": False,
                }
            )
    text = "\n\n".join(p["text"] for p in pages if p["text"])
    return {"text": text, "pages": pages, "meta": {"parser": "pdfplumber"}}


def _docx(data: bytes) -> dict:
    from docx import Document

    document = Document(io.BytesIO(data))
    chunks: list[str] = [p.text.strip() for p in document.paragraphs if p.text.strip()]
    for table in document.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells if c.text.strip()]
            if cells:
                chunks.append(" | ".join(cells))
    text = "\n".join(chunks)
    return {
        "text": text,
        "pages": [{"page": 1, "text": text, "blocks": [], "width": 0, "height": 0, "ocr": False}],
        "meta": {"parser": "python-docx", "paragraphs": len(document.paragraphs)},
    }


def extract_document(
    data: bytes,
    filename: str,
    *,
    engine: str | None = None,
    params: dict | None = None,
) -> dict:
    """按扩展名解析文档，返回 {text, pages, meta}。"""
    settings = get_settings()
    params = dict(params or {})
    if engine:
        params["engine"] = engine
    suffix = Path(filename or "").suffix.lower()

    if suffix in {".txt", ".md"}:
        text = _decode_text(data)
        return {
            "text": text,
            "pages": [{"page": 1, "text": text, "blocks": [], "width": 0, "height": 0, "ocr": False}],
            "meta": {"parser": "text"},
        }

    if suffix in {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp"}:
        result = ocr_image(data, engine=engine, params=params)
        return {
            "text": result["text"],
            "pages": [
                {
                    "page": 1,
                    "text": result["text"],
                    "blocks": result["blocks"],
                    "width": 0,
                    "height": 0,
                    "ocr": True,
                }
            ],
            "meta": {**result["meta"], "parser": "image-ocr"},
        }

    if suffix == ".docx":
        return _docx(data)

    if suffix == ".doc":
        raise OCRRuntimeError("暂不支持旧版 .doc，请转换为 .docx 或 PDF 后上传")

    if suffix == ".pdf":
        try:
            return _pdf_with_fitz(data, params)
        except OCRRuntimeError:
            raise
        except Exception as exc:  # pragma: no cover
            logger.warning("PyMuPDF 解析失败，回退 pdfplumber: %s", exc)
            return _pdf_with_pdfplumber(data)

    # 未知类型：按图片尝试 OCR，再退化为文本
    try:
        return extract_document(data, filename + ".png", engine=engine, params=params)
    except Exception:
        text = _decode_text(data)
        return {
            "text": text,
            "pages": [{"page": 1, "text": text, "blocks": [], "width": 0, "height": 0, "ocr": False}],
            "meta": {"parser": "fallback-text", "note": "unknown extension"},
        }


def assess_quality(text: str, pages: list[dict], key_terms: tuple[str, ...] = KEY_TERMS) -> dict:
    """OCR 质量门：空页率、乱码率、关键区域命中。"""
    settings = get_settings()
    min_chars = settings.ocr_min_page_chars
    page_list = pages or []
    empty_pages = sum(1 for p in page_list if len(re.sub(r"\s", "", p.get("text") or "")) < min_chars)
    empty_ratio = empty_pages / len(page_list) if page_list else 1.0

    content = text or ""
    total = len(content.replace("\n", ""))
    allowed_punct = "：，。；！？、（）【】《》“”‘’￥·…—〈〉「」『』"
    garbage = 0
    for ch in content:
        if ch.isspace() or ch in "\n\r\t":
            continue
        if ch == "\ufffd":
            garbage += 1
            continue
        code = ord(ch)
        is_cjk = 0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF
        is_ascii = ch.isascii() and (ch.isalnum() or ch in ".,;:!?()[]{}<>/@#$%^&*+-=_|\\'\"")
        if not (is_cjk or is_ascii or ch in allowed_punct):
            garbage += 1
    garbage_ratio = garbage / total if total else 1.0

    hits = [term for term in key_terms if term in content]
    score = 0.5 * (1 - empty_ratio) + 0.35 * (1 - min(garbage_ratio / 0.1, 1)) + 0.15 * (len(hits) / len(key_terms))

    reasons: list[str] = []
    if len(content) < 30:
        reasons.append("文本过短")
    if empty_ratio > 0.2:
        reasons.append(f"空页率过高({empty_ratio:.0%})")
    if garbage_ratio > 0.05:
        reasons.append(f"乱码率过高({garbage_ratio:.1%})")
    if len(hits) < 2:
        reasons.append("未命中关键区域（甲方/乙方/合同/金额）")

    return {
        "passed": not reasons,
        "score": round(score, 4),
        "empty_page_ratio": round(empty_ratio, 4),
        "garbage_ratio": round(garbage_ratio, 4),
        "key_terms_found": hits,
        "char_count": total,
        "page_count": len(page_list),
        "reasons": reasons,
    }


def alternative_params(params: dict | None = None) -> dict:
    """质量不达标时换一组更激进的 OCR 参数重试一次。"""
    params = dict(params or {})
    params.update(
        {
            "dpi": max(int(params.get("dpi", 300)) + 100, 400),
            "psm": 6,
            "min_page_chars": 99999,  # 强制所有页都走 OCR
        }
    )
    return params


def ocr_health() -> dict[str, Any]:
    """检查 OCR 引擎是否可用（用于 /health 展示）。"""
    engine = get_settings().ocr_engine
    if engine == "paddle":  # pragma: no cover
        try:
            import paddleocr  # noqa: F401

            return {"engine": "paddle", "ok": True}
        except ImportError as exc:
            return {"engine": "paddle", "ok": False, "error": str(exc)}
    try:
        import pytesseract

        _configure_tesseract(pytesseract)
        version = pytesseract.get_tesseract_version()
        return {
            "engine": "tesseract",
            "ok": True,
            "version": str(version),
            "langs": _tesseract_langs(pytesseract),
        }
    except Exception as exc:
        return {"engine": "tesseract", "ok": False, "error": str(exc)}


def _tesseract_langs(pytesseract: Any) -> list[str]:
    try:
        return list(pytesseract.get_languages(config=""))
    except Exception:
        return []
