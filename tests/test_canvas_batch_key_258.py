"""gh #258: the #218 order cache was keyed by the message's tool-call ids alone.

LangGraph only requires tool-call ids to be unique within one message, so a later
turn that reused them (``c1``, ``c2``, ... from a scripted or local model) found the
earlier turn's batch and put its items inside the earlier report.
"""

from pathlib import Path

from langstage import tools as tools_mod
from langstage.canvas import load_canvas_from_markdown

from tests.test_canvas_report import _run_parallel_canvas_calls, tmp_workspace  # noqa: F401


def _report(prefix):
    return [
        {"name": "add_canvas_section", "args": {"title": f"{prefix} intro", "item_id": f"{prefix}_s1"}, "id": "c1"},
        {"name": "add_to_canvas", "args": {"content": f"{prefix} text.", "item_id": f"{prefix}_m1"}, "id": "c2"},
        {"name": "add_canvas_section", "args": {"title": f"{prefix} more", "item_id": f"{prefix}_s2"}, "id": "c3"},
        {"name": "add_to_canvas", "args": {"content": f"{prefix} more text.", "item_id": f"{prefix}_m2"}, "id": "c4"},
    ]


def _order(prefix):
    return [f"{prefix}_s1", f"{prefix}_m1", f"{prefix}_s2", f"{prefix}_m2"]


def test_a_later_turn_reusing_call_ids_lands_after_the_earlier_one(tmp_workspace: Path, monkeypatch):
    tools_mod._CANVAS_BATCHES.clear()
    _run_parallel_canvas_calls(_report("a"), monkeypatch, {"a_s1": 0.2, "a_m1": 0.15, "a_s2": 0.1})
    # Turn b's first-listed call finishes first: with the old key it went in before
    # turn a's second item.
    _run_parallel_canvas_calls(_report("b"), monkeypatch, {"b_m1": 0.1, "b_s2": 0.15, "b_m2": 0.2})
    ids = [i["id"] for i in load_canvas_from_markdown(tmp_workspace)]
    assert ids == _order("a") + _order("b")


def test_three_turns_with_the_same_ids_stay_in_turn_order(tmp_workspace: Path, monkeypatch):
    tools_mod._CANVAS_BATCHES.clear()
    for prefix in "abc":
        delays = {f"{prefix}_s1": 0.0, f"{prefix}_m1": 0.2, f"{prefix}_s2": 0.1, f"{prefix}_m2": 0.05}
        _run_parallel_canvas_calls(_report(prefix), monkeypatch, delays)
    ids = [i["id"] for i in load_canvas_from_markdown(tmp_workspace)]
    assert ids == _order("a") + _order("b") + _order("c")


def test_each_message_gets_its_own_batch():
    # Same ids, different messages: two batch keys, not one.
    from types import SimpleNamespace

    from langchain_core.messages import AIMessage

    calls = [{"name": "x", "args": {}, "id": "c1"}, {"name": "y", "args": {}, "id": "c2"}]
    first = AIMessage(content="", tool_calls=calls, id="m-1")
    second = AIMessage(content="", tool_calls=calls, id="m-2")
    one = tools_mod._canvas_call_position(SimpleNamespace(tool_call_id="c1", state={"messages": [first]}))
    two = tools_mod._canvas_call_position(
        SimpleNamespace(tool_call_id="c1", state={"messages": [first, second]}))
    assert one is not None and two is not None
    assert one[0] != two[0]
    assert one[1] == two[1] == 0
