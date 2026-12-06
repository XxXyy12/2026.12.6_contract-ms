"""全局配置：pydantic-settings，读取 .env / 环境变量。"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # 应用
    app_name: str = "contract-ms"
    env: str = "dev"
    debug: bool = True
    api_prefix: str = "/api"

    # 数据库
    database_url: str = ""
    auto_create_tables: bool = True

    # Redis / Celery
    redis_url: str = "redis://localhost:6379/0"
    celery_broker_url: str = "redis://localhost:6379/1"
    celery_result_backend: str = "redis://localhost:6379/2"
    task_mode: Literal["inline", "celery"] = "inline"

    # 对象存储
    storage_backend: Literal["auto", "minio", "local"] = "auto"
    s3_endpoint: str = "localhost:9000"
    s3_access_key: str = "minioadmin"
    s3_secret_key: str = "minioadmin"
    s3_bucket: str = "contracts"
    s3_secure: bool = False
    local_storage_dir: str = "var/storage"

    # OCR
    ocr_engine: Literal["tesseract", "paddle"] = "tesseract"
    ocr_lang: str = "chi_sim+eng"
    ocr_dpi: int = 300
    ocr_min_page_chars: int = 20
    # Windows 未把 tesseract 加入 PATH 时，可直接指定可执行文件路径
    tesseract_cmd: str = ""

    # 提取 / 校验 / 重试
    max_retries: int = 2
    confidence_threshold: float = 0.75
    field_confidence_threshold: float = 0.6
    llm_model: str = "gpt-4o-mini"
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_temperature: float = 0.0
    # structured output 绑定方式：json_schema(OpenAI) / json_mode(DeepSeek 等) / function_calling
    llm_structured_mode: Literal["json_schema", "json_mode", "function_calling"] = "json_schema"
    prompt_version: str = "extract.v1"
    llm_chunk_chars: int = 12000

    # 鉴权
    api_keys: str = "dev-admin-key:admin,dev-reviewer-key:reviewer,dev-viewer-key:viewer"
    dev_default_role: str = "admin"

    # 上传
    upload_max_mb: int = 30
    allowed_extensions: str = ".pdf,.docx,.doc,.png,.jpg,.jpeg,.tif,.tiff,.txt"

    # 字段模板
    schema_dir: str = "schemas/contract_types"

    # ---------- 派生属性 ----------
    @property
    def allowed_extension_set(self) -> set[str]:
        return {e.strip().lower() for e in self.allowed_extensions.split(",") if e.strip()}

    @property
    def api_key_map(self) -> dict[str, str]:
        mapping: dict[str, str] = {}
        for pair in self.api_keys.split(","):
            if ":" not in pair:
                continue
            key, role = pair.split(":", 1)
            if key.strip():
                mapping[key.strip()] = role.strip()
        return mapping

    @property
    def storage_dir(self) -> Path:
        p = Path(self.local_storage_dir)
        return p if p.is_absolute() else PROJECT_ROOT / p

    @property
    def schema_path(self) -> Path:
        p = Path(self.schema_dir)
        return p if p.is_absolute() else PROJECT_ROOT / p

    @property
    def is_production(self) -> bool:
        return self.env.lower() in {"prod", "production"}

    @property
    def upload_max_bytes(self) -> int:
        return self.upload_max_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()
