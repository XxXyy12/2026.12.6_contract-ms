"""FastAPI 入口。"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.api import routes_contracts, routes_files, routes_review
from app.config import get_settings
from app.core.logging import get_logger, setup_logging
from app.db.session import db_configured, db_health, dispose_engine, init_db
from app.graph.checkpointer import checkpointer_info, close_checkpointer
from app.services.ocr_service import ocr_health

logger = get_logger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    try:
        init_db()
    except Exception as exc:  # 数据库不可用不阻塞 API 启动
        logger.warning("数据库初始化失败（将以本地降级模式运行）: %s", exc)
    yield
    close_checkpointer()
    dispose_engine()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="Contract Management System (MVP)",
        version="0.1.0",
        description="LangGraph 驱动的合同 OCR → 提取 → 校验 → 重试 → 人工复核 → 归档工作流",
        lifespan=lifespan,
    )

    app.include_router(routes_files.router, prefix=settings.api_prefix)
    app.include_router(routes_contracts.router, prefix=settings.api_prefix)
    app.include_router(routes_review.router, prefix=settings.api_prefix)

    if STATIC_DIR.exists():
        app.mount("/ui", StaticFiles(directory=STATIC_DIR, html=True), name="ui")

    @app.get("/", include_in_schema=False)
    def index() -> RedirectResponse:
        return RedirectResponse(url="/ui/")

    @app.get("/health", tags=["system"])
    def health() -> dict:
        return {
            "app": settings.app_name,
            "env": settings.env,
            "database_configured": db_configured(),
            "database": db_health(),
            "checkpointer": checkpointer_info(),
            "storage": settings.storage_backend,
            "llm": "configured" if settings.llm_api_key else "heuristic-fallback",
            "ocr": ocr_health(),
        }

    return app


app = create_app()
