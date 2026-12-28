"""Parallel approvals can be answered over REST and are all reported (gh #272)."""
import json
import time

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.types import interrupt

from langstage.approvals import answer_problems, pending_approvals
from langstage.config import AppConfig
from langstage.oneturn import run_turn_sync
from langstage.server.main import create_fastapi_app

APPROVE, REJECT = [{"type": "approve"}], [{"type": "reject"}]


def two_branches(log):
    def branch(who):
        def node(state):
            answer = interrupt({
                "action_requests": [{"name": "send_email", "args": {"to": who}}],
                "review_configs": [{"action_name": "send_email",
                                    "allowed_decisions": ["approve", "reject"]}],
            })
            log.append((who, answer["decisions"][0]["type"]))
            return {"messages": [AIMessage(f"{who} done")]}

        return node

    g = StateGraph(MessagesState)
    for who in ("alice", "bob"):
        g.add_node(who, branch(who))
        g.add_edge(START, who)
    return g.compile(checkpointer=InMemorySaver())


@pytest.fixture
def client(tmp_path):
    log = []
    app = create_fastapi_app(agent=two_branches(log), workspace=tmp_path, config=AppConfig(workspace_root=tmp_path))
    with TestClient(app) as c:
        c.log = log
        yield c


def by_who(interrupt):
    return {a["action_requests"][0]["args"]["to"]: a["interrupt_id"] for a in interrupt["interrupts"]}


def settled(read, done):
    for _ in range(200):
        value = read()
        if done(value):
            return value
        time.sleep(0.05)
    raise AssertionError(f"never settled: {value}")


def test_a_chat_with_two_approvals(client):
    body = client.post("/api/chat/complete", json={"content": "email both"}).json()
    sid = body["session_id"]
    assert body["outcome"] == "interrupted" and len(body["interrupts"]) == 2

    # The reopened conversation offers both, with their ids.
    ids = by_who(client.get(f"/api/conversations/{sid}").json()["interrupt"])
    assert set(ids) == {"alice", "bob"}

    def answer(decisions):
        return client.post("/api/chat/interrupt", json={"session_id": sid, "decisions": decisions})

    plain = answer(APPROVE)
    assert plain.status_code == 400 and "2 approvals are waiting" in plain.json()["detail"]
    unknown = answer({"nope": APPROVE})
    assert unknown.status_code == 400 and "'nope'" in unknown.json()["detail"]
    assert answer({}).status_code == 400
    bad = answer({ids["alice"]: [{"type": "dance"}], ids["bob"]: APPROVE})
    assert bad.status_code == 400 and ids["alice"] in bad.json()["detail"]
    assert client.log == []

    assert answer({ids["alice"]: APPROVE, ids["bob"]: REJECT}).status_code == 200
    settled(lambda: client.log, lambda log: len(log) == 2)
    assert sorted(client.log) == [("alice", "approve"), ("bob", "reject")]


def test_a_task_with_two_approvals(client):
    tid = client.post("/api/tasks", json={"prompt": "email both"}).json()["task_id"]

    def read():
        return client.get(f"/api/tasks/{tid}").json()

    task = settled(read, lambda t: t["state"] == "review_needed")
    plain = client.post(f"/api/tasks/{tid}/resume", json={"decisions": APPROVE})
    assert plain.status_code == 400 and "2 approvals" in plain.json()["detail"]
    assert read()["state"] == "review_needed"

    answers = {iid: APPROVE for iid in by_who(task["interrupt"]).values()}
    assert client.post(f"/api/tasks/{tid}/resume", json={"decisions": answers}).status_code == 200
    assert settled(read, lambda t: t["state"] not in ("queued", "ongoing"))["state"] == "done"
    assert sorted(client.log) == [("alice", "approve"), ("bob", "approve")]


def test_one_turn_reports_every_approval():
    from langstage.cli import _paused_lines

    result = run_turn_sync(two_branches([]), "email both")
    lines = _paused_lines(result)
    assert "2 decisions" in lines[0]
    assert json.dumps(lines).count("send_email") == 2


def test_a_single_approval_takes_a_list_or_its_id():
    one = {"interrupt_id": "i1", "action_requests": [{"name": "x", "args": {}}],
           "allowed_decisions": ["approve"], "hitl": True}
    assert pending_approvals(one) == [one] and pending_approvals(None) == []
    assert answer_problems(APPROVE, [one]) == answer_problems({"i1": APPROVE}, [one]) == []
    assert answer_problems({"i1": APPROVE}, []) == []  # unknown here: core checks it
