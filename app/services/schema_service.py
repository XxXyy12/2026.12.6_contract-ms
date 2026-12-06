"""字段模板加载与合同类型关键词打分。"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml

from app.config import get_settings
from app.core.logging import get_logger
from app.schemas.field_schema import ContractTypeSchema

logger = get_logger(__name__)


class SchemaLoadError(RuntimeError):
    pass


@lru_cache(maxsize=64)
def _load_schema_file(path_str: str, mtime: float) -> ContractTypeSchema:
    path = Path(path_str)
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        return ContractTypeSchema.model_validate(data)
    except Exception as exc:
        raise SchemaLoadError(f"字段模板加载失败 {path.name}: {exc}") from exc


def schema_dir() -> Path:
    return get_settings().schema_path


def list_schema_paths() -> list[Path]:
    return sorted(schema_dir().glob("*.yaml"))


def load_contract_schema(contract_type: str) -> ContractTypeSchema:
    if not contract_type or not contract_type.replace("_", "").isalnum():
        raise SchemaLoadError(f"非法合同类型: {contract_type!r}")
    path = schema_dir() / f"{contract_type}.yaml"
    if not path.exists():
        raise SchemaLoadError(f"未找到合同类型模板: {contract_type}")
    return _load_schema_file(str(path), path.stat().st_mtime)


def list_contract_types() -> list[dict]:
    items: list[dict] = []
    for path in list_schema_paths():
        try:
            schema = _load_schema_file(str(path), path.stat().st_mtime)
            items.append(
                {
                    "type": schema.type,
                    "name": schema.name,
                    "description": schema.description,
                    "keywords": schema.keywords,
                    "field_count": len(schema.fields),
                }
            )
        except SchemaLoadError as exc:
            logger.warning("%s", exc)
    return items


def score_contract_type(text: str) -> tuple[str, float, list[str]]:
    """按关键词命中情况给各类型打分，返回 (type, confidence, hits)。"""
    lowered = (text or "").lower()
    if not lowered.strip():
        return "", 0.0, []

    scored: list[tuple[str, float, list[str]]] = []
    for path in list_schema_paths():
        try:
            schema = _load_schema_file(str(path), path.stat().st_mtime)
        except SchemaLoadError:
            continue
        hits = [kw for kw in schema.keywords if kw and kw.lower() in lowered]
        # 合同标题/开头出现的权重更高
        head = lowered[:400]
        head_hits = [kw for kw in schema.keywords if kw and kw.lower() in head]
        score = len(hits) + 1.5 * len(head_hits)
        scored.append((schema.type, score, hits))

    if not scored:
        return "", 0.0, []
    scored.sort(key=lambda item: item[1], reverse=True)
    best_type, best_score, hits = scored[0]
    second = scored[1][1] if len(scored) > 1 else 0.0
    if best_score <= 0:
        return "", 0.0, []
    # 归一化到 0~1：命中越多越自信，且与第二名拉开差距才更自信
    raw = min(1.0, best_score / 4.0)
    margin = 1.0 if best_score > second * 1.5 else 0.6
    confidence = round(min(0.95, max(0.3, raw * margin)), 3)
    return best_type, confidence, hits
