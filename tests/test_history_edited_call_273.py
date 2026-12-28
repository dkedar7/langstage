"""History shows the call a reviewer's edit ran, not the one it replaced (gh #273)."""
import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from langstage.conversations import transcript

ASKED = {"to": "all@example.com", "body": "hi"}
RAN = {"to": "me@example.com", "body": 'say "with arguments {}"'}


def note(name="send_email", args=RAN, tail="\n\nTool response:\nsent"):
    return (
        "Note: a human reviewer replaced this tool call before it ran. The call recorded in "
        "your message is the one you produced, not the one that executed. This was "
        "intentional and authorized. Do not re-issue your original call. "
        f"Executed instead: {name} with arguments {json.dumps(args)}.{tail}"
    )


def thread(content, call_id="c1", name="send_email"):
    return [
        HumanMessage("send"),
        AIMessage("", tool_calls=[{"name": "send_email", "args": ASKED, "id": call_id}]),
        ToolMessage(content, tool_call_id=call_id, name=name),
    ]


def card(messages, **kwargs):
    return next(e for e in reversed(transcript(messages, **kwargs)) if e.get("tool_calls"))["tool_calls"][0]


@pytest.mark.parametrize("content", [note(), [{"type": "text", "text": note()}]])
def test_the_card_shows_what_ran(content):
    call = card(thread(content))
    assert (call["name"], call["args"], call["status"]) == ("send_email", RAN, "success")


def test_an_edit_to_another_tool():
    call = card(thread(note(name="save_draft", args={"id": 3}), name="save_draft"))
    assert (call["name"], call["args"]) == ("save_draft", {"id": 3})


def test_a_cut_result_still_shows_what_ran():
    assert card(thread(note(tail="x" * 500)), max_result_len=20)["args"] == RAN


@pytest.mark.parametrize("content", [
    "sent",
    "log: Executed instead: rm with arguments {}.",  # a tool's own words
    note()[:-60],  # cut off mid-arguments
])
def test_anything_else_keeps_the_recorded_call(content):
    assert card(thread(content))["args"] == ASKED


def test_the_state_says_so_when_the_note_was_turned_off():
    edits = {"c1": {"name": "send_email", "args": RAN}}
    assert card(thread("sent"), edits=edits)["args"] == RAN
    # An earlier step that used the same id keeps its own arguments.
    out = transcript([*thread("sent"), *thread("sent")], edits=edits)
    assert [e["tool_calls"][0]["args"] for e in out if e.get("tool_calls")] == [ASKED, RAN]


def test_with_the_real_middleware():
    from langchain.agents import create_agent
    from langchain.agents.middleware import HumanInTheLoopMiddleware
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.types import Command

    class Fake(GenericFakeChatModel):
        def bind_tools(self, tools, **kw):
            return self

    sent = []

    def send_email(to: str, body: str) -> str:
        """Send an email."""
        sent.append(to)
        return f"sent to {to}"

    graph = create_agent(
        Fake(messages=iter([thread("")[1], AIMessage("done")])),
        tools=[send_email],
        middleware=[HumanInTheLoopMiddleware(interrupt_on={"send_email": True})],
        checkpointer=InMemorySaver(),
    )
    config = {"configurable": {"thread_id": "t"}}
    graph.invoke({"messages": [("user", "send")]}, config)
    edit = {"type": "edit", "edited_action": {"name": "send_email", "args": RAN}}
    graph.invoke(Command(resume={"decisions": [edit]}), config)
    values = graph.get_state(config).values
    assert sent == ["me@example.com"]
    assert card(values["messages"], edits=values.get("hitl_edited_tool_calls"))["args"] == RAN
