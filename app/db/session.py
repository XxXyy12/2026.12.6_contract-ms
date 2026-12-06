"""SQLAlchemy 2.x 会话管理。数据库未配置时保持可运行（best-effort）。"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)

_engine: Engine | None = None
_session_factory: sessionmaker[Session] | None = None


def db_configured() -> bool:
    return bool(get_settings().database_url)


def get_engine() -> Engine | None:
    global _engine, _session_factory
    if not db_configured():
        return None
    if _engine is None:
        url = get_settings().database_url
        connect_args: dict = {}
        if url.startswith("postgresql"):
            # 数据库未启动时快速失败，回退本地归档，避免请求长时间挂起
            connect_args["connect_timeout"] = 3
        _engine = create_engine(
            url,
            pool_pre_ping=True,
            pool_size=5,
            max_overflow=10,
            future=True,
            connect_args=connect_args,
        )
        _session_factory = sessionmaker(bind=_engine, autoflush=False, expire_on_commit=False)
    return _engine


def get_session_factory() -> sessionmaker[Session] | None:
    get_engine()
    return _session_factory


@contextmanager
def session_scope() -> Generator[Session | None, None, None]:
    """事务性会话；无数据库时 yield None，由调用方决定降级逻辑。"""
    factory = get_session_factory()
    if factory is None:
        yield None
        return
    db = factory()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def init_db() -> None:
    """开发环境自动建表；生产请使用 Alembic。"""
    engine = get_engine()
    if engine is None:
        logger.info("DATABASE_URL 未配置，跳过建表（使用本地/内存降级模式）")
        return
    if not get_settings().auto_create_tables:
        return
    from app.db import models  # noqa: F401  确保模型注册
    from app.db.models import Base

    Base.metadata.create_all(bind=engine)
    logger.info("数据库表已就绪（create_all）")


def get_db() -> Generator[Session, None, None]:
    """FastAPI 依赖：要求数据库可用，否则 503。"""
    from fastapi import HTTPException

    factory = get_session_factory()
    if factory is None:
        raise HTTPException(status_code=503, detail="数据库未配置（DATABASE_URL）")
    db = factory()
    try:
        yield db
    finally:
        db.close()


def dispose_engine() -> None:
    global _engine, _session_factory
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _session_factory = None


def db_health() -> dict[str, Any]:
    engine = get_engine()
    if engine is None:
        return {"configured": False, "ok": False}
    try:
        from sqlalchemy import text

        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return {"configured": True, "ok": True}
    except Exception as exc:  # pragma: no cover
        return {"configured": True, "ok": False, "error": str(exc)}
