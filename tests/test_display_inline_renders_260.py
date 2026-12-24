"""gh #260: rich inline content never rendered in the web chat.

No extractor was registered by default, the bundled ``display_inline`` keeps its data
in the tool artifact (which core didn't pass to extractors before 1.0.79), and only a
tool literally named ``display_inline`` was matched. The SSE stream had no
``extraction`` frame, so the card showed nothing.
"""

import asyncio
import json
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode

from langstage import config as cfg
from langstage.config import AppConfig
from langstage.server.main import create_fastapi_app, default_extractors
from langstage.tools import display_inline


@tool
def my_chart(x: str) -> str:
    """Own tool returning the display shape as JSON."""
    return json.dumps({"display_type": "html", "data": "<b>MINE</b>", "title": "Mine"})


def _graph(name, args):
    def call(s):
        return {"messages": [AIMessage("", tool_calls=[
            {"name": name, "args": args, "id": f"c{len(s['messages'])}"}])]}

    g = StateGraph(MessagesState)
    g.add_node("call", call)
    g.add_node("tools", ToolNode([display_inline, my_chart]))
    g.add_node("say", lambda s: {"messages": [AIMessage("done")]})
    g.add_edge(START, "call")
    g.add_edge("call", "tools")
    g.add_edge("tools", "say")
    g.add_edge("say", END)
    return g.compile(checkpointer=InMemorySaver())


async def _frames(app, message="go"):
    adapter = app.state.session_adapter
    session = adapter.submit_message("s1", message)
    out = []
    while True:
        frame = await asyncio.wait_for(session.event_queue.get(), 30)
        out.append(frame)
        if frame.get("type") in ("complete", "error", "cancelled"):
            return out


def _app(tmp_path: Path, graph, **kw):
    return create_fastapi_app(agent=graph, workspace=tmp_path,
                              config=AppConfig(workspace_root=tmp_path), **kw)


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg, "WORKSPACE_ROOT", tmp_path)
    (tmp_path / "hello.html").write_text("<h1>HELLO-RICH</h1>", encoding="utf-8")
    return tmp_path


def test_bundled_display_inline_sends_an_extraction_frame(workspace):
    app = _app(workspace, _graph("display_inline", {"file_path": "hello.html", "title": "Bundled"}))
    frames = asyncio.run(_frames(app))
    ex = [f for f in frames if f["type"] == "extraction"]
    assert len(ex) == 1, frames
    assert ex[0]["extracted_type"] == "display_inline"
    assert ex[0]["data"]["display_type"] == "html"
    assert "HELLO-RICH" in ex[0]["data"]["data"]


def test_a_tool_of_another_name_returning_the_shape_renders(workspace):
    app = _app(workspace, _graph("my_chart", {"x": "1"}))
    ex = [f for f in asyncio.run(_frames(app)) if f["type"] == "extraction"]
    assert [(e["tool_name"], e["extracted_type"]) for e in ex] == [("my_chart", "display_inline")]


def test_an_apps_own_extractors_are_added_and_win_on_a_shared_name():
    class Mine:
        tool_name = "display_inline"
        extracted_type = "mine"

        def extract(self, content):
            return {"x": 1}

    names = [type(e).__name__ for e in default_extractors([Mine()])]
    assert names == ["ThinkToolExtractor", "TodoExtractor", "DisplayInlineExtractor", "Mine"]
    by_tool = {e.tool_name: e for e in default_extractors([Mine()])}
    assert by_tool["display_inline"].extracted_type == "mine"
