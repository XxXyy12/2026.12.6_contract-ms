"""MinIO / S3 对象存储封装；不可用时自动回退到本地文件系统（便于本地开发与测试）。

State 中只保存对象 key（引用），大文件永远不进入 State。
"""

from __future__ import annotations

import io
import json
import threading
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.config import Settings, get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)


class ObjectStorage:
    """对象存储统一接口：put/get/exists/delete/list。"""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._backend: str | None = None
        self._lock = threading.Lock()
        self._client: Any = None

    # ---------- 后端选择 ----------
    @property
    def backend(self) -> str:
        if self._backend is None:
            with self._lock:
                if self._backend is None:
                    self._backend = self._detect_backend()
                    logger.info("object storage backend = %s", self._backend)
        return self._backend

    def _detect_backend(self) -> str:
        configured = self.settings.storage_backend
        if configured == "local":
            return "local"
        if configured == "minio":
            return "minio"
        # auto：能连上 MinIO 就用 MinIO，否则回退本地
        try:
            client = self._minio_client()
            if client.bucket_exists(self.settings.s3_bucket):
                return "minio"
            client.make_bucket(self.settings.s3_bucket)
            return "minio"
        except Exception as exc:  # pragma: no cover - 依赖外部服务
            logger.warning("MinIO 不可用，回退本地存储: %s", exc)
            return "local"

    def _minio_client(self) -> Any:
        if self._client is None:
            from minio import Minio
            import urllib3

            http_client = urllib3.PoolManager(
                timeout=urllib3.Timeout(connect=1.5, read=5.0),
                retries=False,
                maxsize=10,
            )
            self._client = Minio(
                self.settings.s3_endpoint,
                access_key=self.settings.s3_access_key,
                secret_key=self.settings.s3_secret_key,
                secure=self.settings.s3_secure,
                http_client=http_client,
            )
        return self._client

    # ---------- 本地路径 ----------
    def _local_path(self, key: str) -> Path:
        safe = key.replace("..", "_").lstrip("/")
        path = self.settings.storage_dir / safe
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    # ---------- CRUD ----------
    def put_bytes(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> str:
        if self.backend == "minio":  # pragma: no cover - 依赖外部服务
            client = self._minio_client()
            client.put_object(
                self.settings.s3_bucket,
                key,
                io.BytesIO(data),
                length=len(data),
                content_type=content_type,
            )
            return f"s3://{self.settings.s3_bucket}/{key}"
        path = self._local_path(key)
        path.write_bytes(data)
        return f"file://{path}"

    def get_bytes(self, key: str) -> bytes:
        if self.backend == "minio":  # pragma: no cover
            client = self._minio_client()
            resp = client.get_object(self.settings.s3_bucket, key)
            try:
                return resp.read()
            finally:
                resp.close()
                resp.release_conn()
        path = self._local_path(key)
        if not path.exists():
            raise FileNotFoundError(f"对象不存在: {key}")
        return path.read_bytes()

    def exists(self, key: str) -> bool:
        if self.backend == "minio":  # pragma: no cover
            try:
                self._minio_client().stat_object(self.settings.s3_bucket, key)
                return True
            except Exception:
                return False
        return self._local_path(key).exists()

    def delete(self, key: str) -> None:
        if self.backend == "minio":  # pragma: no cover
            try:
                self._minio_client().remove_object(self.settings.s3_bucket, key)
            except Exception as exc:
                logger.warning("删除对象失败 %s: %s", key, exc)
            return
        path = self._local_path(key)
        if path.exists():
            path.unlink()

    def put_json(self, key: str, obj: Any) -> str:
        payload = json.dumps(obj, ensure_ascii=False, indent=2, default=str).encode("utf-8")
        return self.put_bytes(key, payload, content_type="application/json")

    def get_json(self, key: str) -> Any:
        return json.loads(self.get_bytes(key).decode("utf-8"))

    def list_keys(self, prefix: str) -> list[str]:
        if self.backend == "minio":  # pragma: no cover
            try:
                return [
                    obj.object_name
                    for obj in self._minio_client().list_objects(
                        self.settings.s3_bucket, prefix=prefix, recursive=True
                    )
                ]
            except Exception as exc:
                logger.warning("列举对象失败: %s", exc)
                return []
        root = self.settings.storage_dir / prefix
        if not root.exists():
            return []
        if root.is_file():
            return [prefix]
        return [str(p.relative_to(self.settings.storage_dir)).replace("\\", "/") for p in root.rglob("*") if p.is_file()]


@lru_cache
def get_storage() -> ObjectStorage:
    """全局单例；测试可 get_storage.cache_clear() 后重建。"""
    return ObjectStorage()
