"""Reject on a plain ``interrupt(...)`` doesn't run the action (gh #276), using the
README's own agent file, in the chat and on the Board."""

import re
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from langstage.config import AppConfig
from langstage.server.main import create_fastapi_app

README = (Path(__file__).parent.parent / "README.md").read_text(encoding="utf-8")
CASES = [("approve", "Refund sent."), ("reject", "Cancelled, nothing was sent.")]


def readme_agent():
    [source] = re.findall(r"```python\n# my_agent\.py\n(.*?)```", README, re.S)
    namespace = {}
    exec(source, namespace)
    agent = namespace["agent"]
    agent.checkpointer = InMemorySaver()  # as CoworkApp does for an agent without one
    return agent


@pytest.fixture
def client(tmp_path):
    config = AppConfig(workspace_root=tmp_path)
    app = create_fastapi_app(agent=readme_agent(), workspace=tmp_path, config=config)
    with TestClient(app) as c:
        yield c


def settled(read, done):
    for _ in range(400):
        value = read()
        if done(value):
            return value
        time.sleep(0.05)
    raise AssertionError(f"never settled: {value}")


@pytest.mark.parametrize("verb, reply", CASES)
def test_in_the_chat(client, verb, reply):
    sid = client.post("/api/chat/complete", json={"content": "refund"}).json()["session_id"]
    answer = {"session_id": sid, "decisions": [{"type": verb}]}
    assert client.post("/api/chat/interrupt", json=answer).status_code == 200
    body = settled(
        lambda: client.get(f"/api/conversations/{sid}").json(), lambda b: "sent." in str(b)
    )
    assert reply in str(body)


@pytest.mark.parametrize("verb, reply", CASES)
def test_on_the_board(client, verb, reply):
    created = client.post("/api/tasks", json={"title": "t", "prompt": "refund"}).json()
    url = f"/api/tasks/{created['task_id']}"
    settled(lambda: client.get(url).json(), lambda t: t["state"] == "review_needed")
    assert client.post(f"{url}/resume", json={"decisions": [{"type": verb}]}).status_code == 200
    task = settled(lambda: client.get(url).json(), lambda t: t["state"] in ("done", "failed"))
    assert task["state"] == "done" and task["result"] == reply
