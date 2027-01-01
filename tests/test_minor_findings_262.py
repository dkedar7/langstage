"""Small findings from gh #262, and what `chat` prints for a graph's own question (gh #279)."""
import sys

from langstage.cli import _interrupt_lines
from langstage.tools import _process_csv_for_display


def test_a_csv_is_a_table_without_pandas(monkeypatch):
    monkeypatch.setitem(sys.modules, "pandas", None)  # `import pandas` raises ImportError
    shown = _process_csv_for_display('shop,note\nKroger,"<b>, ok"\nAldi\n', ",", "Shops")
    assert shown["display_type"] == "dataframe" and shown["error"] is None
    assert shown["data"]["records"] == [{"shop": "Kroger", "note": "<b>, ok"}, {"shop": "Aldi", "note": ""}]
    assert "&lt;b&gt;, ok" in shown["data"]["html"] and "<b>" not in shown["data"]["html"]
    assert shown["preview"]["total_rows"] == 2


def test_chat_prints_all_of_a_graphs_own_question():
    lines = _interrupt_lines({
        "action_requests": [{"question": "Refund?", "amount": 129.5}],
        "allowed_decisions": ["approve", "reject"],
    })
    assert "  question: Refund?" in lines and "  amount: 129.5" in lines


def test_only_the_heading_is_left_out():
    """gh #283: "delete customer Acme Corp" read as just "delete_customer"."""
    def shown(request):
        return _interrupt_lines({"action_requests": [request]})[1:]

    assert shown({"action": "delete_customer", "name": "Acme Corp"}) == ["  delete_customer", "    name: Acme Corp"]
    assert shown({"question": "Delete this record?", "id": 4711}) == ["  question: Delete this record?", "  id: 4711"]
    assert "  type: P1 outage" in shown({"question": "Open a ticket?", "type": "P1 outage"})
    assert shown({"name": "ask_user", "action": "ask_user"}) == ["  ask_user"]
    assert shown({"name": "send", "args": {}, "id": "call_1", "type": "tool_call"}) == ["  send"]
