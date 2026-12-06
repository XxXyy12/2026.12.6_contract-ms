"""证据回查（防错）：evidence_quote 必须能在对应页的 raw_text 中找到。

纯函数，无 IO，便于单测。
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

PUNCT_RE = re.compile(r"[\s\u3000:：,，。;；、!！?？\"'“”‘’()（）\[\]【】<>《》|/\\_\-]+")


def normalize(text: str) -> str:
    return PUNCT_RE.sub("", (text or "").lower())


def similarity(quote: str, text: str) -> float:
    """模糊匹配：在 text 中滑动窗口找与 quote 最相似的片段，返回 0~1。"""
    q = normalize(quote)
    t = normalize(text)
    if not q or not t:
        return 0.0
    if q in t:
        return 1.0
    win = len(q)
    if len(t) < win:
        return SequenceMatcher(None, q, t).ratio()

    best = 0.0
    # 先按锚点快速定位，找不到再做有上限的滑动窗口
    anchor = q[: min(12, len(q))]
    positions = [m.start() for m in re.finditer(re.escape(anchor), t)][:20] if anchor else []
    if positions:
        for start in positions:
            window = t[max(0, start - 10) : start + win + 10]
            best = max(best, SequenceMatcher(None, q, window).ratio())
            if best >= 0.99:
                return best

    max_windows = 2000
    span = max(1, len(t) - win + 1)
    step = max(1, span // max_windows)
    for start in range(0, span, step):
        score = SequenceMatcher(None, q, t[start : start + win]).ratio()
        if score > best:
            best = score
            if best >= 0.99:
                break
    return round(best, 4)


def page_text_map(pages: list[dict]) -> dict[int, str]:
    result: dict[int, str] = {}
    for idx, page in enumerate(pages or [], start=1):
        if not isinstance(page, dict):
            continue
        number = page.get("page", idx)
        try:
            number = int(number)
        except (TypeError, ValueError):
            number = idx
        result[number] = page.get("text") or ""
    return result


def check_evidence(
    extracted: dict,
    pages: list[dict],
    *,
    threshold: float = 0.85,
    skip_sources: tuple[str, ...] = ("human",),
) -> list[dict]:
    """返回证据错误列表；人工录入字段（source=human）跳过。"""
    errors: list[dict] = []
    texts = page_text_map(pages)

    for name, entry in (extracted or {}).items():
        if not isinstance(entry, dict):
            continue
        value = entry.get("value")
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        if entry.get("source") in skip_sources:
            continue
        quote = (entry.get("evidence_quote") or "").strip()
        if not quote:
            errors.append(
                {
                    "type": "evidence",
                    "field": name,
                    "message": "缺少 evidence_quote，无法回查原文",
                    "page": entry.get("page"),
                }
            )
            continue
        if not texts:
            errors.append(
                {
                    "type": "evidence",
                    "field": name,
                    "message": "缺少页面文本，无法回查证据",
                    "page": entry.get("page"),
                }
            )
            continue

        raw_page = entry.get("page")
        page: int | None
        try:
            page = int(raw_page) if raw_page is not None else None
        except (TypeError, ValueError):
            page = None

        if page is not None and page in texts:
            score = similarity(quote, texts[page])
            if score >= threshold:
                continue
            # 在本页没找到时，检查是否串页，给出更精确的错误信息
            elsewhere = [p for p, text in texts.items() if p != page and similarity(quote, text) >= threshold]
            if elsewhere:
                errors.append(
                    {
                        "type": "evidence",
                        "field": name,
                        "message": f"证据出现在第 {elsewhere[0]} 页，而非标注的第 {page} 页",
                        "page": page,
                        "score": score,
                    }
                )
            else:
                errors.append(
                    {
                        "type": "evidence",
                        "field": name,
                        "message": f"证据无法在第 {page} 页原文中匹配（相似度 {score:.2f} < {threshold}）",
                        "page": page,
                        "score": score,
                    }
                )
            continue

        if page is not None and page not in texts:
            errors.append(
                {
                    "type": "evidence",
                    "field": name,
                    "message": f"页码 {page} 超出文档页数（共 {len(texts)} 页）",
                    "page": page,
                }
            )
            continue

        # 未标注页码：任意页命中即可
        best_page, best_score = None, 0.0
        for p, text in texts.items():
            score = similarity(quote, text)
            if score > best_score:
                best_page, best_score = p, score
            if score >= threshold:
                break
        if best_score < threshold:
            errors.append(
                {
                    "type": "evidence",
                    "field": name,
                    "message": f"证据无法在任何页面匹配（最高相似度 {best_score:.2f} < {threshold}）",
                    "page": None,
                    "score": best_score,
                }
            )
    return errors
