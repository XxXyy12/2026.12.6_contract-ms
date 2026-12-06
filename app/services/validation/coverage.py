"""覆盖校验（防漏）：schema 中每个字段必须有结果，或显式 null + 原因。"""

from __future__ import annotations

from typing import Any


def _fields(schema: dict) -> list[dict]:
    return [f for f in (schema or {}).get("fields", []) if isinstance(f, dict) and f.get("name")]


def _is_blank(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str) and not value.strip():
        return True
    return False


def check_coverage(schema: dict, extracted: dict) -> list[str]:
    """返回缺失字段名（保持模板顺序）。

    规则：
    - 字段完全未出现 → 缺失
    - 字段值为空，且没有给出 reason → 缺失
    - 必填字段即使有 reason 也算缺失（未提取到必填项）
    """
    extracted = extracted or {}
    missing: list[str] = []
    for field in _fields(schema):
        name = field["name"]
        entry = extracted.get(name)
        if not isinstance(entry, dict):
            missing.append(name)
            continue
        required = bool(field.get("required", True))
        if _is_blank(entry.get("value")):
            reason = (entry.get("reason") or "").strip()
            if required or not reason:
                missing.append(name)
    return missing


def coverage_stats(schema: dict, extracted: dict) -> dict:
    fields = _fields(schema)
    missing = check_coverage(schema, extracted)
    total = len(fields)
    return {
        "total": total,
        "covered": total - len(missing),
        "missing": missing,
        "ratio": round((total - len(missing)) / total, 4) if total else 0.0,
    }
