#!/usr/bin/env python
"""Golden Set 评测：在 eval/golden_set 上跑完整 LangGraph 工作流，统计字段准确率与证据覆盖率。

用法：
    python scripts/eval_extraction.py
    python scripts/eval_extraction.py --verbose --min-accuracy 0.9

无 LLM_API_KEY 时走启发式抽取（离线可跑）；配置 Key 后自动切换为结构化 LLM 抽取。
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import get_settings  # noqa: E402
from app.core.storage import get_storage  # noqa: E402
from app.graph.builder import build_contract_graph, run_workflow  # noqa: E402
from app.graph.state import initial_state  # noqa: E402
from app.services.validation.evidence import similarity  # noqa: E402

GOLDEN_DIR = ROOT / "eval" / "golden_set"


def _norm(value) -> str:
    if value is None:
        return ""
    text = str(value).strip().lower().replace(",", "").replace("，", "").replace(" ", "").replace("　", "")
    text = text.replace("元", "").replace("￥", "").replace("¥", "")
    try:
        number = float(text)
        return str(int(number)) if number.is_integer() else str(number)
    except ValueError:
        return text


def evaluate_sample(sample_file: Path, graph, verbose: bool = False) -> dict:
    sample = json.loads(sample_file.read_text(encoding="utf-8"))
    data = (sample_file.parent / sample["file"]).read_bytes()
    key = f"staging/eval-{sample['id']}.txt"
    get_storage().put_bytes(key, data, "text/plain")
    state = initial_state(
        staging_key=key,
        filename=sample["file"],
        mime_type="text/plain",
        file_size=len(data),
        thread_id=uuid.uuid4().hex,
        max_retries=0,
        skip_dedupe=True,  # 评测每次重新提取，避免命中历史归档
    )
    result = run_workflow(state, graph=graph)

    fields = result.get("extracted") or {}
    pages = {p.get("page"): p.get("text") or "" for p in result.get("pages") or []}
    expected = sample.get("expected") or {}

    correct = 0
    evidence_ok = 0
    details = []
    for name, gold in expected.items():
        entry = fields.get(name) or {}
        predicted = entry.get("value")
        is_correct = _norm(predicted) == _norm(gold)
        quote = entry.get("evidence_quote") or ""
        page = entry.get("page")
        has_evidence = bool(quote and page in pages and similarity(quote, pages[page]) >= 0.85)
        correct += int(is_correct)
        evidence_ok += int(has_evidence)
        details.append(
            {
                "field": name,
                "expected": gold,
                "predicted": predicted,
                "correct": is_correct,
                "evidence_ok": has_evidence,
                "source": entry.get("source"),
                "confidence": entry.get("confidence"),
            }
        )
        if verbose or not is_correct:
            mark = "OK  " if is_correct else "FAIL"
            print(f"    {mark} {name:<24} expected={gold!r:<36} predicted={predicted!r}")

    total = len(expected) or 1
    summary = {
        "sample": sample["id"],
        "expected_type": sample.get("contract_type"),
        "predicted_type": result.get("contract_type"),
        "type_correct": result.get("contract_type") == sample.get("contract_type"),
        "status": result.get("status"),
        "retry": result.get("retry"),
        "field_total": len(expected),
        "field_correct": correct,
        "accuracy": round(correct / total, 4),
        "evidence_rate": round(evidence_ok / total, 4),
        "interrupted": bool(result.get("__interrupt__")),
        "details": details,
    }
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="合同字段抽取 Golden Set 评测")
    parser.add_argument("--golden-dir", default=str(GOLDEN_DIR), help="golden set 目录")
    parser.add_argument("--sample", action="append", help="只评测指定 sample id（可重复）")
    parser.add_argument("--verbose", action="store_true", help="打印每个字段")
    parser.add_argument("--min-accuracy", type=float, default=0.0, help="低于该准确率时退出码为 1")
    args = parser.parse_args()

    golden_dir = Path(args.golden_dir)
    sample_files = sorted(golden_dir.glob("*.json"))
    if args.sample:
        wanted = set(args.sample)
        sample_files = [p for p in sample_files if p.stem in wanted or json.loads(p.read_text(encoding="utf-8")).get("id") in wanted]

    if not sample_files:
        print(f"未找到 golden set: {golden_dir}")
        return 2

    settings = get_settings()
    # 评测只依赖对象存储/本地归档，不写数据库、不依赖 Postgres checkpointer
    settings.database_url = ""
    print(f"extractor = {'llm:' + settings.llm_model if settings.llm_api_key else 'heuristic(offline)'}")
    print(f"structured_mode = {settings.llm_structured_mode}")
    print(f"golden set = {golden_dir} ({len(sample_files)} samples)\n")

    from langgraph.checkpoint.memory import MemorySaver

    graph = build_contract_graph(checkpointer=MemorySaver())
    summaries = []
    for sample_file in sample_files:
        print(f"[{sample_file.stem}]")
        try:
            summary = evaluate_sample(sample_file, graph, verbose=args.verbose)
        except Exception as exc:
            print(f"  ERROR: {exc}")
            summaries.append({"sample": sample_file.stem, "error": str(exc), "accuracy": 0.0})
            continue
        summaries.append(summary)
        print(
            f"  type={summary['predicted_type']} ({'OK' if summary['type_correct'] else 'MISMATCH'}) "
            f"status={summary['status']} retry={summary['retry']} interrupted={summary['interrupted']}"
        )
        print(f"  accuracy={summary['accuracy']:.1%} evidence={summary['evidence_rate']:.1%}\n")

    total_fields = sum(s.get("field_total", 0) for s in summaries)
    total_correct = sum(s.get("field_correct", 0) for s in summaries)
    accuracy = total_correct / total_fields if total_fields else 0.0
    print(f"OVERALL accuracy = {total_correct}/{total_fields} = {accuracy:.1%}")
    print(
        json.dumps(
            {
                "extractor": "llm" if settings.llm_api_key else "heuristic",
                "samples": [s.get("sample") for s in summaries],
                "accuracy": round(accuracy, 4),
            },
            ensure_ascii=False,
        )
    )
    return 0 if accuracy >= args.min_accuracy else 1


if __name__ == "__main__":
    raise SystemExit(main())
