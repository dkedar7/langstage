"""gh #265: charts, tables and HTML vanished from a chat rebuilt from the server.

The live stream sends an ``extraction`` frame for a rich result, but the transcript
behind History (and a reload while paused on an approval) carried no extraction, so
the card came back with nothing under it. The transcript now runs the stream's
extractors over each result and the tool's artifact.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

pytest.importorskip("langchain.agents")
from langchain.agents import create_agent  # noqa: E402

from langstage import config as cfg  # noqa: E402
from langstage import conversations as conv  # noqa: E402
from langstage.server.main import default_extractors  # noqa: E402
from langstage.tools import display_inline  # noqa: E402

from .test_conversations_232 import _Served  # noqa: E402

HTML = {"display_type": "html", "title": "My table", "data": "<h1>HELLO-HTML</h1>"}


def _messages(result: ToolMessage, name: str = "table") -> list:
    return [
        HumanMessage("show"),
        AIMessage("", tool_calls=[{"name": name, "args": {}, "id": "c1"}]),
        result,
        AIMessage("All shown."),
    ]


def _call(messages, **kw) -> dict:
    return conv.transcript(messages, extractors=default_extractors(), **kw)[1]["tool_calls"][0]


def test_a_tool_returning_the_shape_keeps_its_extraction():
    call = _call(_messages(ToolMessage(json.dumps(HTML), tool_call_id="c1")))
    assert call["extraction"]["extracted_type"] == "display_inline"
    assert call["extraction"]["data"]["data"] == "<h1>HELLO-HTML</h1>"


def test_the_data_kept_in_the_artifact_is_found():
    msg = ToolMessage("Displayed text inline: My csv", tool_call_id="c1",
                      artifact={"display_type": "text", "title": "My csv", "data": "shop,amount"})
    call = _call(_messages(msg, name="display_inline"))
    assert call["result"] == "Displayed text inline: My csv"
    assert call["extraction"]["data"]["data"] == "shop,amount"


def test_a_large_result_is_extracted_before_the_cut():
    big = dict(HTML, data="<p>" + "x" * 5000 + "</p>")
    call = _call(_messages(ToolMessage(json.dumps(big), tool_call_id="c1")), max_result_len=100)
    assert call["result"].endswith("…(truncated)")
    assert call["extraction"]["data"]["data"] == big["data"]


def test_a_failed_call_and_a_plain_result_carry_none():
    failed = _call(_messages(ToolMessage(json.dumps(HTML), tool_call_id="c1", status="error")))
    assert failed["status"] == "error" and "extraction" not in failed
    plain = _call(_messages(ToolMessage("just text", tool_call_id="c1")))
    assert "extraction" not in plain


def test_without_extractors_and_with_a_failing_one_the_transcript_still_reads():
    msgs = _messages(ToolMessage(json.dumps(HTML), tool_call_id="c1"))
    assert "extraction" not in conv.transcript(msgs)[1]["tool_calls"][0]

    class Broken:
        tool_name = "table"
        extracted_type = "x"

        def extract(self, content):
            raise RuntimeError("boom")

    call = conv.transcript(msgs, extractors=[Broken()])[1]["tool_calls"][0]
    assert call["result"] and "extraction" not in call


class _Model(BaseChatModel):
    """Calls ``display_inline`` once, then answers."""

    @property
    def _llm_type(self) -> str:
        return "fake"

    def bind_tools(self, tools: Any, **kwargs: Any):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        if isinstance(messages[-1], ToolMessage):
            msg = AIMessage("All shown.")
        else:
            msg = AIMessage("", tool_calls=[{"name": "display_inline", "id": "c1",
                                             "args": {"file_path": "e.csv", "title": "My csv"}}])
        return ChatResult(generations=[ChatGeneration(message=msg)])


async def test_a_conversation_reopened_from_history_keeps_its_rich_content(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg, "WORKSPACE_ROOT", tmp_path)
    (tmp_path / "e.csv").write_text("shop,amount\nKroger,82\n", encoding="utf-8")
    async with _Served(create_agent(_Model(), tools=[display_inline]), tmp_path) as s:
        thread = await s.turn("show")
        detail = (await s.client.get(f"/api/conversations/{thread}")).json()
        call = detail["messages"][1]["tool_calls"][0]
        assert call["name"] == "display_inline" and call["status"] == "success"
        assert call["extraction"]["extracted_type"] == "display_inline"
        assert "Kroger" in json.dumps(call["extraction"]["data"])
