"""Deterministic, model-free agent for the History e2e tests (gh #232).

Compiled WITHOUT a checkpointer, so the server attaches its durable SQLite one and a
conversation survives a server restart, which is what the tests check.

Each turn calls a ``lookup`` tool and then replies ``reply <n> to: <what was typed>``,
where ``<n>`` counts the user messages in the thread. A reopened conversation that
really continues on its old thread therefore answers with the next number.

The tool call and the reply are two steps, so a turn's frames arrive in two parts:
the tool card first, the reply after. Three words in a message change the second step:

- ``slow``: the reply takes a few seconds, long enough for a second browser to find
  the conversation while its turn is still running, or for a page to be reloaded
  between the tool card and the reply;
- ``progress``: the step reports what it is doing for a few seconds first;
- ``approval``: the turn pauses on a human approval before it replies.

``parallel`` runs two branches that each pause on their own approval, instead of the
reply; each then says how it was answered (gh #272).

Another, ``rich``, makes the tool return HTML in the ``display_type`` shape, so its
card draws it inline (gh #265).
"""
from __future__ import annotations

import asyncio
import json

from langchain_core.messages import AIMessage, ToolMessage
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.types import interrupt

SLOW_SECONDS = 6


def _typed(content) -> str:
    """The user's text without the context lines the web stage puts before it."""
    text = content if isinstance(content, str) else str(content)
    head, sep, rest = text.partition("\n\n")
    return rest if sep and head.startswith("[") else text


def _answer(typed: str) -> str:
    if "rich" in typed:
        return json.dumps({"display_type": "html", "title": "Rich answer",
                           "data": f"<h1>HELLO-RICH {typed}</h1>"})
    return f"ANSWER for {typed}"


def _lookup(state: MessagesState) -> dict:
    humans = [m for m in state["messages"] if m.type == "human"]
    typed = _typed(humans[-1].content)
    call_id = f"call-{len(humans)}"
    return {"messages": [
        AIMessage(content="", tool_calls=[{"name": "lookup", "args": {"q": typed}, "id": call_id}]),
        ToolMessage(content=_answer(typed), tool_call_id=call_id, name="lookup"),
    ]}


async def _respond(state: MessagesState) -> dict:
    humans = [m for m in state["messages"] if m.type == "human"]
    n = len(humans)
    typed = _typed(humans[-1].content)
    suffix = ""
    if "approval" in typed:
        answer = interrupt({
            "action_requests": [{"name": "send_email", "args": {"to": "a@example.org"}}],
            "review_configs": [{"allowed_decisions": ["approve", "reject"]}],
        })
        decisions = answer.get("decisions") if isinstance(answer, dict) else None
        suffix = f" ({decisions[0]['type']})" if decisions else " (answered)"
    if "slow" in typed:
        await asyncio.sleep(SLOW_SECONDS)
    if "progress" in typed:
        write = get_stream_writer()
        for i in range(1, 9):
            write({"progress": f"checked {i}/8 packages"})
            await asyncio.sleep(0.4)
    return {"messages": [AIMessage(content=f"reply {n}{suffix} to: {typed}")]}


def _branch(who: str):
    def node(state: MessagesState) -> dict:
        answer = interrupt({
            "action_requests": [{"name": "send_email", "args": {"to": f"{who}@example.org"}}],
            "review_configs": [{"action_name": "send_email",
                                "allowed_decisions": ["approve", "edit", "reject"]}],
        })
        return {"messages": [AIMessage(content=f"{who}: {answer['decisions'][0]['type']}")]}

    return node


def _route(state: MessagesState) -> list[str]:
    humans = [m for m in state["messages"] if m.type == "human"]
    return ["alice", "bob"] if "parallel" in _typed(humans[-1].content) else ["respond"]


_builder = StateGraph(MessagesState)
_builder.add_node("alice", _branch("alice"))
_builder.add_node("bob", _branch("bob"))
_builder.add_node("lookup", _lookup)
_builder.add_node("respond", _respond)
_builder.add_edge(START, "lookup")
_builder.add_conditional_edges("lookup", _route, ["respond", "alice", "bob"])
_builder.add_edge("alice", END)
_builder.add_edge("bob", END)
_builder.add_edge("respond", END)

graph = _builder.compile()
graph.name = "History Stub"
