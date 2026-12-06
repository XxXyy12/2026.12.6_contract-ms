"""pytest 公共配置：临时本地存储、无数据库、独立 MemorySaver 图。"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import get_settings  # noqa: E402
from app.core.storage import get_storage  # noqa: E402
from app.db.session import dispose_engine  # noqa: E402
from app.graph.builder import build_contract_graph  # noqa: E402
from app.graph.state import initial_state  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "local_storage_dir", str(tmp_path / "storage"), raising=False)
    monkeypatch.setattr(settings, "storage_backend", "local", raising=False)
    monkeypatch.setattr(settings, "database_url", "", raising=False)
    monkeypatch.setattr(settings, "task_mode", "inline", raising=False)
    monkeypatch.setattr(settings, "llm_api_key", "", raising=False)
    monkeypatch.setattr(settings, "max_retries", 2, raising=False)
    get_storage.cache_clear()
    dispose_engine()
    yield
    get_storage.cache_clear()


@pytest.fixture
def graph():
    from langgraph.checkpoint.memory import MemorySaver

    return build_contract_graph(checkpointer=MemorySaver())


@pytest.fixture
def purchase_text() -> str:
    return (FIXTURES / "purchase_contract.txt").read_text(encoding="utf-8")


@pytest.fixture
def make_state():
    def _make(text: str, filename: str = "contract.txt", max_retries: int = 2):
        data = text.encode("utf-8")
        key = f"staging/{uuid.uuid4().hex}.txt"
        get_storage().put_bytes(key, data, "text/plain")
        return initial_state(
            staging_key=key,
            filename=filename,
            mime_type="text/plain",
            file_size=len(data),
            thread_id=uuid.uuid4().hex,
            max_retries=max_retries,
        )

    return _make


def interrupt_value(result: dict):
    raw = result.get("__interrupt__")
    if not raw:
        return None
    first = raw[0] if isinstance(raw, (list, tuple)) else raw
    return getattr(first, "value", first)
