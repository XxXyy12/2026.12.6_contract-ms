"""LangGraph checkpointer：优先 PostgreSQL，未配置/不可用时回退内存（仅开发）。"""

from __future__ import annotations

import threading
from functools import lru_cache
from typing import Any

from app.config import get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)

_lock = threading.Lock()
_pg_cm: Any = None


def _memory_saver() -> Any:
    try:
        from langgraph.checkpoint.memory import MemorySaver

        logger.warning("使用内存 Checkpointer（进程重启后 interrupt 状态会丢失，生产请配置 DATABASE_URL）")
        return MemorySaver()
    except Exception:  # pragma: no cover - 兼容新版本命名
        from langgraph.checkpoint.memory import InMemorySaver

        return InMemorySaver()


@lru_cache(maxsize=1)
def get_checkpointer() -> Any:
    global _pg_cm
    settings = get_settings()
    if not settings.database_url:
        return _memory_saver()

    with _lock:
        try:
            from langgraph.checkpoint.postgres import PostgresSaver

            conn_string = settings.database_url.replace("postgresql+psycopg://", "postgresql://")
            if "connect_timeout" not in conn_string:
                conn_string += ("&" if "?" in conn_string else "?") + "connect_timeout=3"
            _pg_cm = PostgresSaver.from_conn_string(conn_string)
            saver = _pg_cm.__enter__()
            saver.setup()
            logger.info("使用 PostgresSaver 持久化图状态")
            return saver
        except Exception as exc:  # pragma: no cover - 依赖外部数据库
            logger.warning("PostgresSaver 初始化失败，回退内存 Checkpointer: %s", exc)
            if _pg_cm is not None:
                try:
                    _pg_cm.__exit__(None, None, None)
                except Exception:
                    pass
                _pg_cm = None
            return _memory_saver()


def close_checkpointer() -> None:
    global _pg_cm
    if _pg_cm is not None:
        try:
            _pg_cm.__exit__(None, None, None)
        except Exception:
            pass
        _pg_cm = None
    get_checkpointer.cache_clear()


def checkpointer_info() -> dict:
    return {
        "backend": "postgres" if _pg_cm is not None else "memory",
        "persistent": _pg_cm is not None,
    }
