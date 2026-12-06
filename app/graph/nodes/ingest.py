"""接入节点：格式校验、哈希、去重、落库对象存储、写审计。"""

from __future__ import annotations

import hashlib
from pathlib import Path

from app.config import get_settings
from app.core.audit import audit_entry
from app.core.logging import get_logger
from app.core.storage import get_storage
from app.graph.state import ContractState

logger = get_logger(__name__)


def _reject(message: str, detail: dict | None = None) -> dict:
    return {
        "status": "failed",
        "review_required": True,
        "review_reason": message,
        "audit_trail": [audit_entry("ingest", status="failed", detail={"error": message, **(detail or {})})],
    }


def ingest_node(state: ContractState) -> dict:
    settings = get_settings()
    storage = get_storage()
    filename = state.get("filename") or ""
    suffix = Path(filename).suffix.lower()

    if suffix not in settings.allowed_extension_set:
        return _reject(f"不支持的文件格式: {suffix or '未知'}", {"allowed": sorted(settings.allowed_extension_set)})

    staging_key = state.get("storage_key") or ""
    if not staging_key:
        return _reject("缺少 storage_key，文件未上传到对象存储")

    try:
        data = storage.get_bytes(staging_key)
    except FileNotFoundError:
        return _reject(f"对象存储中找不到文件: {staging_key}")

    if not data:
        return _reject("文件内容为空")
    if len(data) > settings.upload_max_bytes:
        return _reject(f"文件超过大小限制 {settings.upload_max_mb}MB", {"size": len(data)})

    file_hash = hashlib.sha256(data).hexdigest()
    file_id = file_hash
    final_key = f"originals/{file_hash}{suffix}"
    if not storage.exists(final_key):
        storage.put_bytes(final_key, data, state.get("mime_type") or "application/octet-stream")
    if staging_key.startswith("staging/") and staging_key != final_key:
        storage.delete(staging_key)

    # 去重：已归档的同一文件直接复用（评测/回归可显式跳过）
    from app.services import search_service

    existing = None if state.get("skip_dedupe") else search_service.find_archived_file(file_id)
    if existing:
        logger.info("检测到重复合同 file_id=%s", file_id)
        return {
            "file_id": file_id,
            "file_hash": file_hash,
            "storage_key": final_key,
            "status": "duplicate",
            "duplicate_of": existing.get("file_id", file_id),
            "audit_trail": [
                audit_entry(
                    "ingest",
                    status="duplicate",
                    detail={"sha256": file_hash, "existing": existing.get("file_id", file_id)},
                    file_hash=file_hash,
                )
            ],
        }

    return {
        "file_id": file_id,
        "file_hash": file_hash,
        "storage_key": final_key,
        "file_size": len(data),
        "status": "ingested",
        "review_required": False,
        "audit_trail": [
            audit_entry(
                "ingest",
                status="ok",
                detail={
                    "filename": filename,
                    "sha256": file_hash,
                    "size": len(data),
                    "suffix": suffix,
                    "storage_key": final_key,
                    "dedupe": "none",
                },
                file_hash=file_hash,
            )
        ],
    }
