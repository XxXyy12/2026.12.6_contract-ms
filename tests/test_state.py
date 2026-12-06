"""State（共享小黑板）合并语义测试。"""

from __future__ import annotations

from langgraph.graph import END, StateGraph

from app.graph.state import ContractState, initial_state, merge_dicts


def test_merge_dicts_returns_new_dict_with_right_precedence():
    a = {"x": 1, "y": {"v": 1}}
    b = {"y": {"v": 2}, "z": 3}
    merged = merge_dicts(a, b)
    assert merged == {"x": 1, "y": {"v": 2}, "z": 3}
    assert a == {"x": 1, "y": {"v": 1}}  # 未被原地修改
    assert b == {"y": {"v": 2}, "z": 3}


def test_graph_state_reducers_merge_extracted_and_append_audit():
    def node_a(state: ContractState) -> dict:
        return {"extracted": {"a": {"value": "1"}}, "audit_trail": [{"node": "a"}]}

    def node_b(state: ContractState) -> dict:
        # 能看到上游写入的 extracted
        assert state["extracted"]["a"]["value"] == "1"
        return {"extracted": {"b": {"value": "2"}}, "audit_trail": [{"node": "b"}]}

    workflow = StateGraph(ContractState)
    workflow.add_node("a", node_a)
    workflow.add_node("b", node_b)
    workflow.set_entry_point("a")
    workflow.add_edge("a", "b")
    workflow.add_edge("b", END)
    compiled = workflow.compile()

    result = compiled.invoke(initial_state(staging_key="x", filename="x.txt"))
    assert set(result["extracted"]) == {"a", "b"}
    assert [item["node"] for item in result["audit_trail"]] == ["a", "b"]
