"""LangGraph agent loop.

State machine: agent -> (tools -> agent)* -> END. The `agent` node asks the LLM
(Claude or mock) for the next step; if it returns tool calls, the `tools` node
executes them and loops back. Every step is published to the log bus so the
admin dashboard sees the live reasoning trace.
"""

from __future__ import annotations

import json
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, StateGraph

from agent import llm
from agent.tools import run_tool
from logbus import log_event

MAX_STEPS = 8  # safety cap against runaway loops


def _append(left: list, right: list) -> list:
    return left + right


class AgentState(TypedDict):
    messages: Annotated[list[dict[str, Any]], _append]
    steps: int


def _agent_node(state: AgentState) -> dict[str, Any]:
    result = llm.complete(state["messages"])
    assistant_msg = {"role": "assistant", "content": result["content"]}
    for block in result["content"]:
        if block["type"] == "text" and block["text"].strip():
            log_event("assistant", "message", {"text": block["text"]})
    return {"messages": [assistant_msg], "steps": state["steps"] + 1}


def _tools_node(state: AgentState) -> dict[str, Any]:
    last = state["messages"][-1]
    tool_results = []
    for block in last["content"]:
        if block.get("type") != "tool_use":
            continue
        log_event("call", block["name"], {"input": block["input"]})
        output = run_tool(block["name"], block["input"])
        tool_results.append({
            "type": "tool_result",
            "tool_use_id": block["id"],
            "content": json.dumps(output),
            "is_error": "error" in output,
        })
    return {"messages": [{"role": "user", "content": tool_results}], "steps": state["steps"]}


def _route(state: AgentState) -> str:
    if state["steps"] >= MAX_STEPS:
        log_event("guard", "max_steps", {"steps": state["steps"]})
        return END
    last = state["messages"][-1]
    if isinstance(last["content"], list) and any(
        b.get("type") == "tool_use" for b in last["content"]
    ):
        return "tools"
    return END


def build_graph():
    g = StateGraph(AgentState)
    g.add_node("agent", _agent_node)
    g.add_node("tools", _tools_node)
    g.set_entry_point("agent")
    g.add_conditional_edges("agent", _route, {"tools": "tools", END: END})
    g.add_edge("tools", "agent")
    return g.compile()


_GRAPH = build_graph()


def run_turn(history: list[dict[str, Any]], user_message: str) -> dict[str, Any]:
    """Run one user turn through the agent. Returns the final assistant text and
    the updated message history (for multi-turn conversations)."""
    log_event("info", "user_turn", {"text": user_message})
    messages = history + [{"role": "user", "content": user_message}]
    final = _GRAPH.invoke({"messages": messages, "steps": 0})

    reply = ""
    for block in final["messages"][-1]["content"]:
        if isinstance(block, dict) and block.get("type") == "text":
            reply = block["text"]
    if not reply:  # ended on a tool step (cap hit) — surface a fallback
        reply = "I'm still working on that — could you rephrase your request?"
    return {"reply": reply, "history": final["messages"], "mode": llm.mode()}
