"""StateGraph 构建与运行辅助。"""

from __future__ import annotations

import uuid
from functools import lru_cache
from typing import Any

from langgraph.graph import END, StateGraph

from app.core.logging import get_logger
from app.graph import routers
from app.graph.checkpointer import get_checkpointer
from app.graph.nodes.archive import archive_node
from app.graph.nodes.classify import classify_node
from app.graph.nodes.confidence import confidence_node
from app.graph.nodes.extract import extract_node
from app.graph.nodes.human_review import human_review_node
from app.graph.nodes.ingest import ingest_node
from app.graph.nodes.load_schema import load_schema_node
from app.graph.nodes.ocr import ocr_node
from app.graph.nodes.retry import retry_node
from app.graph.nodes.validate import validate_node
from app.graph.state import ContractState

logger = get_logger(__name__)

NODES = {
    "ingest": ingest_node,
    "ocr": ocr_node,
    "classify": classify_node,
    "load_schema": load_schema_node,
    "extract": extract_node,
    "validate": validate_node,
    "retry": retry_node,
    "confidence": confidence_node,
    "human_review": human_review_node,
    "archive": archive_node,
}


def build_contract_graph(checkpointer: Any | None = None) -> Any:
    """构建并编译工作流。

    拓扑：
        ingest → ocr → classify → load_schema → extract → validate
                                                        ↑        ↓
                                                       retry ←──┤
                                                                 ↓
                                          confidence ──→ human_review
                                                ↓              ↓
                                              archive ←────────┘
    """
    workflow = StateGraph(ContractState)
    for name, fn in NODES.items():
        workflow.add_node(name, fn)

    workflow.set_entry_point("ingest")
    workflow.add_conditional_edges("ingest", routers.route_after_ingest, {"ocr": "ocr", "end": END})
    workflow.add_conditional_edges(
        "ocr", routers.route_after_ocr, {"classify": "classify", "human_review": "human_review"}
    )
    workflow.add_conditional_edges(
        "classify", routers.route_after_classify, {"load_schema": "load_schema", "human_review": "human_review"}
    )
    workflow.add_conditional_edges(
        "load_schema", routers.route_after_load_schema, {"extract": "extract", "human_review": "human_review"}
    )
    workflow.add_edge("extract", "validate")
    workflow.add_conditional_edges(
        "validate",
        routers.route_after_validate,
        {"confidence": "confidence", "retry": "retry", "human_review": "human_review"},
    )
    # 唯一回边
    workflow.add_edge("retry", "validate")
    workflow.add_conditional_edges(
        "confidence", routers.route_after_confidence, {"human_review": "human_review", "archive": "archive"}
    )
    workflow.add_conditional_edges(
        "human_review",
        routers.route_after_human_review,
        {"archive": "archive", "load_schema": "load_schema", "classify": "classify", "end": END},
    )
    workflow.add_edge("archive", END)

    compiled = workflow.compile(checkpointer=checkpointer or get_checkpointer())
    logger.info("LangGraph 工作流已编译")
    return compiled


@lru_cache(maxsize=1)
def get_compiled_graph() -> Any:
    return build_contract_graph()


def graph_config(thread_id: str) -> dict:
    return {"configurable": {"thread_id": thread_id}, "recursion_limit": 100}


def run_workflow(
    state: ContractState,
    *,
    thread_id: str | None = None,
    graph: Any | None = None,
) -> dict:
    """运行工作流；遇到 interrupt 时返回带 __interrupt__ 的状态。"""
    tid = thread_id or state.get("thread_id") or uuid.uuid4().hex
    if not state.get("thread_id"):
        state = {**state, "thread_id": tid}  # type: ignore[assignment]
    compiled = graph or get_compiled_graph()
    return compiled.invoke(state, config=graph_config(tid))


def resume_workflow(
    thread_id: str,
    decision: dict,
    *,
    graph: Any | None = None,
) -> dict:
    """从 checkpoint 恢复被 interrupt() 暂停的图。"""
    from langgraph.types import Command

    compiled = graph or get_compiled_graph()
    return compiled.invoke(Command(resume=decision), config=graph_config(thread_id))
