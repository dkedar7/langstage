"""CLI surface tests: --show-config, --demo, and flag wiring."""

from typing import ClassVar

import pytest

from click.testing import CliRunner

from langstage import cli as cli_mod


class FakeApp:
    """Stands in for CoworkApp so CLI tests never start a server."""

    captured: ClassVar[dict] = {}

    def __init__(self, **kwargs):
        FakeApp.captured = dict(kwargs)

    def run(self, open_browser=True):
        FakeApp.captured["open_browser"] = open_browser


def test_show_config_prints_resolved_config():
    result = CliRunner().invoke(cli_mod.main, ["--show-config"])
    assert result.exit_code == 0
    assert "DEEPAGENT_AGENT_SPEC" in result.output


def test_show_config_auth_username_default_is_admin():
    # gh #35: the effective default (and what the server enforces) is "admin";
    # --show-config must not show it as blank.
    from langstage.config import AppConfig

    assert AppConfig().auth_username == "admin"
    result = CliRunner().invoke(cli_mod.main, ["--show-config"])
    assert result.exit_code == 0
    import re

    assert re.search(r"auth_username\s*=\s*admin", result.output), result.output


def test_bare_invocation_prints_help():
    result = CliRunner().invoke(cli_mod.main, [])
    assert result.exit_code == 0
    assert "run" in result.output


def test_demo_routes_to_the_stub_spec(monkeypatch):
    monkeypatch.setattr(cli_mod, "CoworkApp", FakeApp)
    result = CliRunner().invoke(cli_mod.main, ["run", "--demo", "--no-browser"])
    assert result.exit_code == 0, result.output
    assert FakeApp.captured["agent_spec"] == cli_mod.DEMO_AGENT_SPEC
    assert FakeApp.captured["open_browser"] is False


def test_demo_and_agent_are_mutually_exclusive():
    result = CliRunner().invoke(cli_mod.main, ["run", "--demo", "--agent", "x.py:g"])
    assert result.exit_code != 0
    assert "mutually exclusive" in result.output


def test_agent_short_flag(monkeypatch):
    monkeypatch.setattr(cli_mod, "CoworkApp", FakeApp)
    result = CliRunner().invoke(cli_mod.main, ["run", "-a", "my.py:g", "--no-browser"])
    assert result.exit_code == 0, result.output
    assert FakeApp.captured["agent_spec"] == "my.py:g"


def _write(tmp_path, name, body):
    p = tmp_path / name
    p.write_text(body)
    return p


# ── run: clean CLI error on a bad --agent spec, not a raw traceback (gh #90) ──


def _assert_clean_run_error(result):
    """A bad `run --agent` must exit non-zero with click's clean `Error: …` line —
    NOT let the loader's raw exception escape as an unhandled traceback."""
    assert result.exit_code != 0, result.output
    # The raw loader exception must not leak out unhandled (that's the traceback bug).
    assert not isinstance(
        result.exception, (FileNotFoundError, AttributeError, ValueError, ImportError)
    ), f"raw {type(result.exception).__name__} escaped instead of a clean ClickException"
    # click formats a ClickException as a one-line "Error: <message>".
    assert "Error:" in result.output, result.output


def test_run_bad_agent_path_is_clean_error(tmp_path):
    """CASE 1 — `--agent` points at a file that doesn't exist (a path typo)."""
    missing = tmp_path / "bad.py"  # never created
    result = CliRunner().invoke(
        cli_mod.main, ["run", "--agent", f"{missing}:graph", "--no-browser"]
    )
    _assert_clean_run_error(result)


def test_run_missing_attr_is_clean_error(tmp_path):
    """CASE 2 — file exists but has no such attribute (AttributeError)."""
    agent = _write(tmp_path, "mod.py", "x = 1\n")
    result = CliRunner().invoke(
        cli_mod.main, ["run", "--agent", f"{agent}:graph", "--no-browser"]
    )
    _assert_clean_run_error(result)


def test_run_malformed_spec_is_clean_error():
    """CASE 3 — malformed spec, missing the required ':attr' suffix (ValueError)."""
    result = CliRunner().invoke(
        cli_mod.main, ["run", "--agent", "mymodule", "--no-browser"]
    )
    _assert_clean_run_error(result)


# ── message-less load exceptions surface the class name, not a blank error (gh #92) ──
#
# A load failure whose `str(exc)` is empty — e.g. `NotImplementedError()`, which any
# model that doesn't support tool-calling raises from `bind_tools()` inside
# `create_react_agent(...)` — used to print a bare `Error: ` / `[fail] failed to load: `
# with nothing after the colon (a follow-on gap from the #90 broadening). Both surfaces
# must now fall back to the exception class name.

_EMPTY_MSG_AGENT = "raise NotImplementedError\n"  # str(NotImplementedError()) == ""


def test_run_message_less_load_error_falls_back_to_class_name(tmp_path):
    """`run`: a message-less load exception surfaces its class name, not `Error: ` (empty)."""
    agent = _write(tmp_path, "emptyerr.py", _EMPTY_MSG_AGENT)
    result = CliRunner().invoke(
        cli_mod.main, ["run", "--agent", f"{agent}:graph", "--no-browser"]
    )
    assert result.exit_code != 0, result.output
    # Fail-before/pass-after: pre-fix the whole message was empty (`Error: \n`).
    assert "Error: NotImplementedError" in result.output, result.output


def test_check_message_less_load_error_falls_back_to_class_name(tmp_path):
    """`check` human line: names the class instead of ending at `failed to load: `."""
    agent = _write(tmp_path, "emptyerr.py", _EMPTY_MSG_AGENT)
    result = CliRunner().invoke(cli_mod.main, ["check", "--agent", f"{agent}:graph"])
    assert result.exit_code == 1, result.output
    assert "failed to load: NotImplementedError" in result.output, result.output


def test_check_json_message_less_load_error_trims_trailing_colon(tmp_path):
    """`check --json`: the error is the bare class name, not `NotImplementedError: `
    with a dangling colon-space (the pre-fix `f"{type(e).__name__}: {e}"` on empty e)."""
    import json

    agent = _write(tmp_path, "emptyerr.py", _EMPTY_MSG_AGENT)
    result = CliRunner().invoke(
        cli_mod.main, ["check", "--agent", f"{agent}:graph", "--json"]
    )
    assert result.exit_code == 1, result.output
    report = json.loads(result.output)
    assert report["loads"] is False
    assert report["error"] == "NotImplementedError", report["error"]


def test_check_fails_on_uncompiled_stategraph(tmp_path):
    """Preflight must catch the #1 BYO mistake — exporting the builder, not the
    compiled graph — instead of a confident `[ ok ] loads` + exit 0. (gh #39)"""
    agent = _write(tmp_path, "uncompiled.py",
                   "from langgraph.graph import StateGraph, MessagesState\n"
                   "b = StateGraph(MessagesState)\n"
                   "b.add_node('respond', lambda s: {'messages': []})\n"
                   "b.set_entry_point('respond')\n"
                   "graph = b  # forgot .compile()\n")
    result = CliRunner().invoke(cli_mod.main, ["check", "--agent", f"{agent}:graph"])
    assert result.exit_code == 1, result.output
    assert "not runnable" in result.output
    assert "uncompiled" in result.output
    assert "[ ok ] loads" not in result.output


def test_check_fails_on_non_graph_object(tmp_path):
    """A dict / int / str is not a runnable graph; preflight must fail, not pass."""
    for body in ("graph = 42\n", "graph = {'x': 1}\n", "graph = 'my_agent'\n"):
        agent = _write(tmp_path, "obj.py", body)
        result = CliRunner().invoke(cli_mod.main, ["check", "--agent", f"{agent}:graph"])
        assert result.exit_code == 1, result.output
        # Since langstage-core 1.0.36 the loader itself rejects a str attribute (it used
        # to be re-read as another spec), so that one fails at load, not at the
        # runnability check.
        expected = "not an agent" if "my_agent" in body else "not runnable"
        assert expected in result.output
        assert "[ ok ] loads" not in result.output


def test_check_passes_for_demo_agent():
    """A real compiled graph still preflights green."""
    result = CliRunner().invoke(cli_mod.main, ["check", "--demo"])
    assert result.exit_code == 0, result.output
    assert "[ ok ] loads" in result.output


def test_check_static_default_runs_no_live_turn():
    """Default `check` stays static/fast/keyless — no live turn (backward-compat)."""
    result = CliRunner().invoke(cli_mod.main, ["check", "--demo"])
    assert result.exit_code == 0, result.output
    assert "live turn" not in result.output


def test_check_live_passes_for_demo_agent():
    """`--live` runs one real turn through core.verify; the keyless stub completes
    it, so the check is green and reports the live verdict. (ADR 0004)"""
    result = CliRunner().invoke(cli_mod.main, ["check", "--demo", "--live"])
    assert result.exit_code == 0, result.output
    assert "[ ok ] live turn" in result.output


def test_check_live_fails_on_runnable_but_broken_agent(tmp_path):
    """The gap #39 left open: a runnable graph that errors at turn time passes the
    static checks but must FAIL `--live` (exit 1) — the readiness a first chat proves."""
    agent = _write(tmp_path, "broken.py",
                   "from langgraph.graph import StateGraph, START, END, MessagesState\n"
                   "def boom(s):\n"
                   "    raise RuntimeError('tool exploded')\n"
                   "b = StateGraph(MessagesState)\n"
                   "b.add_node('boom', boom)\n"
                   "b.add_edge(START, 'boom')\n"
                   "b.add_edge('boom', END)\n"
                   "graph = b.compile()\n")
    result = CliRunner().invoke(cli_mod.main, ["check", "--agent", f"{agent}:graph", "--live"])
    assert result.exit_code == 1, result.output
    assert "[ ok ] loads" in result.output  # static gates passed...
    assert "live turn failed" in result.output  # ...but the real turn caught it


# ── check --json / config --json (gh #73: machine-readable CI gate) ──────────


def test_check_json_emits_structured_report_for_demo():
    """gh #73: `check --json` emits a stable object CI can gate on — not human lines."""
    import json

    result = CliRunner().invoke(cli_mod.main, ["check", "--demo", "--json"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)  # the WHOLE output is JSON (no human lines mixed in)
    assert report["spec"] == "langstage_core.demo.stub:graph"
    assert report["loads"] is True
    assert report["ok"] is True
    # every advertised check key is present with an ok/detail shape
    for key in ("checkpointer", "canvas", "write_todos", "async_tasks", "schedules"):
        assert set(report["checks"][key]) == {"ok", "detail"}
    assert report["live"] == {"ran": False}
    # no ANSI/human markers leaked into the JSON stream
    assert "[ ok ]" not in result.output and "[warn]" not in result.output


def test_agent_tool_names_detects_middleware_tools():
    """Middleware-provided tools should be reported without guessing from node names."""

    class Tool:
        name = "write_todos"

    class Middleware:
        def __init__(self):
            self.tools = [Tool()]

    class Agent:
        def __init__(self):
            self.middleware = [Middleware()]
            self.nodes = {
                "__start__": None,
                "model": None,
                "tools": None,
                "TodoListMiddleware.after_model": None,
            }

    assert "write_todos" in (cli_mod._agent_tool_names(Agent()) or set())


def test_agent_tool_names_does_not_guess_from_todo_node_name():
    class Agent:
        def __init__(self):
            self.nodes = {"TodoListMiddleware.after_model": None}

    assert "write_todos" not in (cli_mod._agent_tool_names(Agent()) or set())


def test_check_json_load_failure_still_json_and_exit_1():
    """A load failure preserves exit 1 AND still emits JSON (loads:false, ok:false, error)."""
    import json

    result = CliRunner().invoke(cli_mod.main, ["check", "--agent", "nope.py:missing", "--json"])
    assert result.exit_code == 1, result.output
    report = json.loads(result.output)
    assert report["loads"] is False
    assert report["ok"] is False
    assert "error" in report


def test_check_json_gate_example_from_the_readme(tmp_path):
    """The advertised gate `.loads and .checks.canvas.ok` is False for a canvas-less agent."""
    import json

    result = CliRunner().invoke(cli_mod.main, ["check", "--demo", "--json"])
    report = json.loads(result.output)
    assert (report["loads"] and report["checks"]["canvas"]["ok"]) is False


def test_check_json_live_failure_records_error_and_exits_1(tmp_path):
    """`--live --json` on a runnable-but-broken agent → exit 1 with live.ok false + error."""
    import json

    agent = _write(tmp_path, "broken.py",
                   "from langgraph.graph import StateGraph, START, END, MessagesState\n"
                   "def boom(s):\n"
                   "    raise RuntimeError('tool exploded')\n"
                   "b = StateGraph(MessagesState)\n"
                   "b.add_node('boom', boom)\n"
                   "b.add_edge(START, 'boom')\n"
                   "b.add_edge('boom', END)\n"
                   "graph = b.compile()\n")
    result = CliRunner().invoke(cli_mod.main, ["check", "--agent", f"{agent}:graph", "--live", "--json"])
    assert result.exit_code == 1, result.output
    report = json.loads(result.output)
    assert report["loads"] is True  # static gates passed
    assert report["live"]["ran"] is True and report["live"]["ok"] is False
    assert "error" in report["live"]


def test_config_json_emits_value_and_source_per_field():
    """gh #73: `config --json` lets automation read the resolved config structurally."""
    import json

    result = CliRunner().invoke(cli_mod.main, ["config", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert "config" in payload and "toml_read_from" in payload
    # a representative field carries both its value and its source
    # (plus, since core 1.0.36's config_dict(), the env var / TOML key that sets it)
    assert set(payload["config"]["port"]) >= {"value", "source", "env", "toml"}
    assert payload["config"]["port"]["value"] == 8050


# ── chat: headless one-turn (gh #101) ────────────────────────────────────────


def test_chat_demo_prints_the_reply():
    """`chat --demo` drives one real turn and prints the assistant reply to stdout —
    the answer `check --live` throws away."""
    result = CliRunner().invoke(cli_mod.main, ["chat", "--demo", "hello there"])
    assert result.exit_code == 0, result.output
    # the keyless stub echoes the user's message back
    assert "hello there" in result.output


def test_chat_json_emits_content_and_tool_calls():
    import json

    result = CliRunner().invoke(cli_mod.main, ["chat", "--demo", "--json", "hi json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert "hi json" in payload["content"]
    assert payload["tool_calls"] == []  # demo has no tools


def test_chat_demo_and_agent_are_mutually_exclusive():
    result = CliRunner().invoke(cli_mod.main, ["chat", "--demo", "--agent", "x.py:g", "hi"])
    assert result.exit_code != 0
    assert "mutually exclusive" in result.output


def test_chat_requires_a_prompt():
    result = CliRunner().invoke(cli_mod.main, ["chat", "--demo"])
    assert result.exit_code != 0  # PROMPT is a required argument



def test_chat_nonzero_exit_when_the_agent_errors(tmp_path):
    """Like `check --live`, a turn that errors exits non-zero — so `chat` doubles as
    a readiness gate that also shows the answer. The error goes to stderr."""
    agent = _write(tmp_path, "broken.py",
                   "from langgraph.graph import StateGraph, START, END, MessagesState\n"
                   "def boom(s):\n"
                   "    raise RuntimeError('tool exploded')\n"
                   "b = StateGraph(MessagesState)\n"
                   "b.add_node('boom', boom)\n"
                   "b.add_edge(START, 'boom')\n"
                   "b.add_edge('boom', END)\n"
                   "graph = b.compile()\n")
    result = CliRunner().invoke(cli_mod.main, ["chat", "--agent", f"{agent}:graph", "hi"])
    assert result.exit_code == 1, result.output
    assert "tool exploded" in result.output


def test_chat_bad_agent_spec_is_a_clean_error():
    """A load failure surfaces as click's one-line `Error: …`, mirroring run/check."""
    result = CliRunner().invoke(cli_mod.main, ["chat", "--agent", "mymodule", "hi"])
    _assert_clean_run_error(result)


def test_chat_json_load_failure_is_still_json():
    """gh #189: with --json a load failure prints the turn-error object to stdout (exit 1),
    so `chat --json | jq -e .error` reads the error instead of failing to parse."""
    import json

    result = CliRunner().invoke(
        cli_mod.main, ["chat", "--json", "--agent", "nope_missing_mod:graph", "hi"]
    )
    assert result.exit_code == 1, result.output
    payload = json.loads(result.stdout)
    assert payload["content"] == "" and payload["tool_calls"] == []
    assert payload["error"].startswith("ModuleNotFoundError")
    assert "nope_missing_mod" in payload["error"]


def test_chat_json_default_agent_unavailable_is_still_json(tmp_path, monkeypatch):
    """The no-config path (default agent without the deepagents extra) keeps --json too."""
    import json

    import langstage.default_agent as da

    _nothing_configured(tmp_path, monkeypatch)

    def _missing(_ws):
        raise RuntimeError('needs the deepagents extra: pip install "langstage[deepagents]"')

    monkeypatch.setattr(da, "create_default_agent", _missing)
    result = CliRunner().invoke(cli_mod.main, ["chat", "--json", "hi"])
    assert result.exit_code == 1, result.output
    assert "deepagents" in json.loads(result.stdout)["error"]


# ── chat: a turn that pauses on a HITL interrupt (gh #203) ───────────────────
# A paused turn exits 2 (ADR 0007). It used to drop the interrupt and report the pause
# as an error: `--json` gave `{"error": "turn did not complete: interrupted"}` with no
# `outcome` / `interrupt`, and human mode printed only `Error: ...`, so the agent's
# question never showed. `--json` now reports `outcome` + `interrupt` the way
# `POST /api/chat/complete` does, and human mode prints what the agent is waiting for.

_TOOLS_DEMO = "langstage_core.demo.tools:graph"  # "ask me" raises a HITL interrupt
_ASK_USER = {"action": "ask_user", "args": {"question": "What should I call you?"}}


def _chat(tmp_path, *args):
    return CliRunner().invoke(
        cli_mod.main, ["chat", "--workspace", str(tmp_path), "--no-context", *args]
    )


def test_chat_json_paused_turn_reports_outcome_and_interrupt(tmp_path):
    import json

    pytest.importorskip("ag_ui_langgraph")
    result = _chat(tmp_path, "--agent", _TOOLS_DEMO, "--json", "ask me")
    assert result.exit_code == 2, result.output
    payload = json.loads(result.stdout)
    assert payload["outcome"] == "interrupted"
    assert payload["error"] is None  # a pause is not an error
    # core 1.0.72 gives the demo approval the HITLRequest shape (name + review_configs,
    # core gh #262); the request's own keys are the same either way.
    (request,) = payload["interrupt"]["action_requests"]
    assert {k: request[k] for k in _ASK_USER} == _ASK_USER
    assert isinstance(payload["interrupt"]["review_configs"], list)
    assert payload["interrupt"]["allowed_decisions"] == ["respond", "approve"]
    # the existing keys stay, so scripts reading them don't break
    assert payload["content"] == "" and payload["tool_calls"] == []


def test_chat_json_interrupt_matches_the_rest_route(tmp_path):
    """`chat --json` and `POST /api/chat/complete` run the same one-turn path, so they
    report the same `outcome` and `interrupt` for the same paused turn."""
    import asyncio
    import json

    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from langstage_core import load_agent_spec
    from langstage_core.adapters import SessionAdapter

    from langstage.server.routes_chat import create_chat_router

    pytest.importorskip("ag_ui_langgraph")

    async def _rest():
        app = FastAPI()
        app.include_router(create_chat_router(SessionAdapter(graph=load_agent_spec(_TOOLS_DEMO))))
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            r = await c.post("/api/chat/complete", json={"content": "ask me"})
        assert r.status_code == 200
        return r.json()

    rest = asyncio.run(_rest())
    cli = json.loads(_chat(tmp_path, "--agent", _TOOLS_DEMO, "--json", "ask me").stdout)
    assert cli["outcome"] == rest["outcome"] == "interrupted"
    # Two runs, so two interrupt ids (core gh #278); everything else matches.
    cli["interrupt"].pop("interrupt_id", None)
    rest["interrupt"].pop("interrupt_id", None)
    assert cli["interrupt"] == rest["interrupt"]


def test_chat_paused_turn_shows_the_question_not_an_error(tmp_path):
    pytest.importorskip("ag_ui_langgraph")
    result = _chat(tmp_path, "--agent", _TOOLS_DEMO, "ask me")
    assert result.exit_code == 2, result.output
    # What the agent is waiting for goes to stderr with the other diagnostics; stdout
    # carries only the reply (none here), so `reply=$(langstage chat ...)` stays clean.
    assert result.stdout == ""
    assert "Paused" in result.stderr
    assert "waiting for a decision" in result.stderr
    assert "ask_user" in result.stderr
    assert "What should I call you?" in result.stderr
    assert "respond, approve" in result.stderr
    assert "Error" not in result.stderr


def _hint_tail(stderr: str) -> list[str]:
    lines = stderr.rstrip("\n").splitlines()
    i = next(n for n, line in enumerate(lines) if line.startswith("Allowed decisions"))
    return lines[i + 1:]


def test_chat_paused_turn_says_how_to_answer_with_the_agent_that_ran(tmp_path):
    """gh #205: after the allowed decisions, name the commands that can answer the
    pause, with the agent spec the turn ran, so they can be copied as-is."""
    pytest.importorskip("ag_ui_langgraph")
    result = _chat(tmp_path, "--agent", _TOOLS_DEMO, "ask me")
    assert result.exit_code == 2, result.output
    assert result.stdout == ""  # the hint is stderr-only too
    tail = _hint_tail(result.stderr)
    assert tail[0] == "To answer it, run the prompt where you can decide:"
    assert len(tail) == 3, tail
    assert tail[1].strip().startswith(f"langstage run -a {_TOOLS_DEMO} --workspace ")
    assert "web app's approval dialog" in tail[1]
    assert tail[2].strip().startswith(f"langstage-cli -a {_TOOLS_DEMO} ")
    assert "approval menu" in tail[2] and "with langstage-cli installed" in tail[2]


def test_chat_paused_demo_turn_hint_names_demo(tmp_path, monkeypatch):
    _fake_turn(
        monkeypatch, content="", outcome="interrupted",
        interrupt={"action_requests": [_ASK_USER], "allowed_decisions": ["respond"]},
    )
    result = _chat(tmp_path, "--demo", "go")
    assert result.exit_code == 2, result.output
    tail = _hint_tail(result.stderr)
    assert tail[1].strip().startswith("langstage run --demo --workspace ")
    assert tail[2].strip().startswith("langstage-cli --demo ")
    assert "-a" not in "".join(tail)


def test_chat_paused_turn_hint_quotes_a_spec_with_spaces():
    from langstage import cli

    lines = cli._decide_hint_lines("C:/My Agents/a.py:graph", False, None)
    assert 'langstage run -a "C:/My Agents/a.py:graph"' in lines[1]
    assert 'langstage-cli -a "C:/My Agents/a.py:graph"' in lines[2]
    # The built-in default agent: no spec langstage-cli could load, so only `run`.
    assert cli._decide_hint_lines(None, False, None)[1:] == [
        "  langstage run   (the web app's approval dialog)"
    ]


def test_chat_json_paused_turn_has_no_hint(tmp_path):
    import json

    pytest.importorskip("ag_ui_langgraph")
    result = _chat(tmp_path, "--agent", _TOOLS_DEMO, "--json", "ask me")
    assert result.exit_code == 2, result.output
    payload = json.loads(result.stdout)
    assert set(payload) == {
        "content", "tool_calls", "outcome", "interrupt", "interrupts", "error"}
    assert payload["interrupts"] == [payload["interrupt"]]
    assert "To answer it" not in result.stderr


def _fake_turn(monkeypatch, **fields):
    """Make `chat` return a canned one-turn result, to cover interrupt shapes the demo
    agent doesn't produce."""
    from langstage import oneturn

    result = oneturn.OneTurnResult(session_id="s", **fields)
    monkeypatch.setattr(oneturn, "run_turn_sync", lambda *a, **k: result)


def test_chat_paused_turn_renders_each_request_shape(tmp_path, monkeypatch):
    """A LangChain HITL request (`name` + `description` + args), a bare-string request,
    and a reply written before the pause, which stays alone on stdout."""
    _fake_turn(
        monkeypatch,
        content="Let me check first.",
        outcome="interrupted",
        interrupt={
            "type": "interrupt",
            "action_requests": [
                {"name": "write_file", "description": "Write the report",
                 "args": {"path": "out.md", "lines": [1, 2]}},
                "Approve deleting old.log?",
            ],
            "review_configs": [],
            "allowed_decisions": ["approve", "edit", "reject"],
        },
    )
    result = _chat(tmp_path, "--demo", "go")
    assert result.exit_code == 2, result.output
    assert result.stdout == "Let me check first.\n"
    err = result.stderr
    for text in ("write_file", "Write the report", "path: out.md", "lines: [1, 2]",
                 "Approve deleting old.log?", "approve, edit, reject"):
        assert text in err, err


def test_chat_paused_turn_without_details_still_says_paused(tmp_path, monkeypatch):
    _fake_turn(monkeypatch, content="", outcome="interrupted", interrupt=None)
    result = _chat(tmp_path, "--demo", "go")
    assert result.exit_code == 2, result.output
    assert "waiting for a decision" in result.stderr
    assert "Error" not in result.stderr


def test_chat_json_completed_turn_has_the_same_keys(tmp_path):
    import json

    result = _chat(tmp_path, "--demo", "--json", "hi json")
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert "hi json" in payload["content"] and payload["tool_calls"] == []
    assert payload["outcome"] == "complete"
    assert payload["interrupt"] is None and payload["error"] is None


_BROKEN_AGENT = (
    "from langgraph.graph import StateGraph, START, END, MessagesState\n"
    "def boom(s):\n"
    "    raise RuntimeError('tool exploded')\n"
    "b = StateGraph(MessagesState)\n"
    "b.add_node('boom', boom)\n"
    "b.add_edge(START, 'boom')\n"
    "b.add_edge('boom', END)\n"
    "graph = b.compile()\n"
)


def test_chat_json_errored_turn_is_still_an_error(tmp_path):
    import json

    agent = _write(tmp_path, "broken.py", _BROKEN_AGENT)
    result = _chat(tmp_path, "--agent", f"{agent}:graph", "--json", "hi")
    assert result.exit_code == 1, result.output
    payload = json.loads(result.stdout)
    assert payload["outcome"] == "error"
    assert "tool exploded" in payload["error"]
    assert payload["interrupt"] is None


def test_chat_errored_turn_still_prints_error(tmp_path):
    agent = _write(tmp_path, "broken.py", _BROKEN_AGENT)
    result = _chat(tmp_path, "--agent", f"{agent}:graph", "hi")
    assert result.exit_code == 1, result.output
    assert result.stdout == ""
    assert result.stderr.startswith("Error: ")
    assert "tool exploded" in result.stderr
    assert "Paused" not in result.stderr


def test_chat_json_load_failure_has_the_same_keys():
    import json

    result = CliRunner().invoke(
        cli_mod.main, ["chat", "--json", "--agent", "nope_missing_mod:graph", "hi"]
    )
    assert result.exit_code == 1, result.output
    payload = json.loads(result.stdout)
    assert payload["outcome"] == "error" and payload["interrupt"] is None
    assert payload["error"].startswith("ModuleNotFoundError")


# ── check / chat honor the resolved agent_spec (gh #143) ─────────────────────
# `run` serves LANGSTAGE_AGENT_SPEC / `[agent] spec` with no --agent; check and chat
# used to guard on the raw flag and demand --agent anyway.

_STUB = "langstage_core.demo.stub:graph"


def test_check_honors_agent_spec_from_env(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LANGSTAGE_AGENT_SPEC", _STUB)
    result = CliRunner().invoke(cli_mod.main, ["check"])
    assert result.exit_code == 0, result.output
    assert _STUB in result.output


def test_check_honors_agent_spec_from_toml(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("LANGSTAGE_AGENT_SPEC", raising=False)
    monkeypatch.delenv("DEEPAGENT_AGENT_SPEC", raising=False)
    (tmp_path / "langstage.toml").write_text(f'[agent]\nspec = "{_STUB}"\n')
    result = CliRunner().invoke(cli_mod.main, ["check", "--json"])
    assert result.exit_code == 0, result.output
    import json

    assert json.loads(result.output)["spec"] == _STUB


def test_check_toml_file_spec_resolves_relative_to_the_toml(tmp_path, monkeypatch):
    """A relative `file.py:attr` in a parent langstage.toml loads from the toml's
    directory, exactly as `run` does, not from the cwd."""
    monkeypatch.delenv("LANGSTAGE_AGENT_SPEC", raising=False)
    monkeypatch.delenv("DEEPAGENT_AGENT_SPEC", raising=False)
    (tmp_path / "agent.py").write_text("from langstage_core.demo.stub import graph\n")
    (tmp_path / "langstage.toml").write_text('[agent]\nspec = "agent.py:graph"\n')
    sub = tmp_path / "sub"
    sub.mkdir()
    monkeypatch.chdir(sub)
    result = CliRunner().invoke(cli_mod.main, ["check"])
    assert result.exit_code == 0, result.output


def test_chat_honors_agent_spec_from_env(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LANGSTAGE_AGENT_SPEC", _STUB)
    result = CliRunner().invoke(cli_mod.main, ["chat", "--workspace", str(tmp_path), "hello resolved"])
    assert result.exit_code == 0, result.output
    assert "hello resolved" in result.output


# ── gh #187: with nothing configured, check / chat use the default agent `run` serves ──


def _nothing_configured(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("LANGSTAGE_AGENT_SPEC", raising=False)
    monkeypatch.delenv("DEEPAGENT_AGENT_SPEC", raising=False)
    monkeypatch.setenv("LANGSTAGE_CONFIG_HOME", str(tmp_path / "no-global"))
    monkeypatch.setenv("LANGSTAGE_WORKSPACE_ROOT", str(tmp_path))


def test_check_with_nothing_configured_preflights_the_default_agent(tmp_path, monkeypatch):
    import json

    pytest.importorskip("deepagents")
    _nothing_configured(tmp_path, monkeypatch)
    result = CliRunner().invoke(cli_mod.main, ["check", "--json"])
    report = json.loads(result.stdout)
    assert report["default_agent"] is True and report["spec"] is None
    assert report["loads"] is True, report
    assert report["agent_name"] == "LangStage"


def test_check_with_nothing_configured_says_so(tmp_path, monkeypatch):
    pytest.importorskip("deepagents")
    _nothing_configured(tmp_path, monkeypatch)
    result = CliRunner().invoke(cli_mod.main, ["check"])
    assert "built-in default agent" in result.output
    assert "No agent to use" not in result.output


def test_check_default_agent_without_deepagents_is_a_load_failure(tmp_path, monkeypatch):
    """No `deepagents` extra: the same install hint `run` gives, as a load failure (1)."""
    import langstage.default_agent as da

    _nothing_configured(tmp_path, monkeypatch)

    def _missing(_ws):
        raise RuntimeError('needs the deepagents extra: pip install "langstage[deepagents]"')

    monkeypatch.setattr(da, "create_default_agent", _missing)
    result = CliRunner().invoke(cli_mod.main, ["check"])
    assert result.exit_code == 1, result.output
    assert "failed to load" in result.output and "deepagents" in result.output


def test_chat_with_nothing_configured_uses_the_default_agent(tmp_path, monkeypatch):
    """`chat` builds the agent `run` would serve; the keyless stub stands in for the
    default agent here, which would need a model key to answer."""
    import langstage.default_agent as da
    from langstage_core import load_agent_spec

    _nothing_configured(tmp_path, monkeypatch)
    seen = {}

    def _default(ws):
        seen["workspace"] = ws
        return load_agent_spec(_STUB)

    monkeypatch.setattr(da, "create_default_agent", _default)
    result = CliRunner().invoke(cli_mod.main, ["chat", "--no-context", "hello default"])
    assert result.exit_code == 0, result.output
    assert "hello default" in result.output
    assert seen["workspace"] is not None


# ── gh #183: check reports the checkpointer `run` will actually use ──────────


def _graph_file(tmp_path, checkpointer_expr="None"):
    agent = tmp_path / "ckpt_agent.py"
    agent.write_text(
        "from langgraph.graph import StateGraph, MessagesState, START, END\n"
        "from langgraph.checkpoint.memory import InMemorySaver\n"
        "g = StateGraph(MessagesState)\n"
        "g.add_node('n', lambda s: {'messages': []})\n"
        "g.add_edge(START, 'n'); g.add_edge('n', END)\n"
        f"graph = g.compile(checkpointer={checkpointer_expr})\n"
    )
    return f"{agent}:graph"


def test_check_reports_sqlite_checkpointer_run_attaches(tmp_path):
    """A graph without a checkpointer is served with a durable SQLite one (the server
    upgrades the auto-attached saver at startup), so `check` must not call it
    in-memory."""
    import json

    spec = _graph_file(tmp_path)
    human = CliRunner().invoke(cli_mod.main, ["check", "--agent", spec])
    assert human.exit_code == 0, human.output
    line = next(ln for ln in human.output.splitlines() if "checkpointer" in ln)
    assert "SQLite" in line and "checkpoints.db" in line, line
    assert "in-memory" not in line and "[warn]" not in line, line

    result = CliRunner().invoke(cli_mod.main, ["check", "--agent", spec, "--json"])
    ckpt = json.loads(result.output)["checks"]["checkpointer"]
    assert ckpt["ok"] is True
    assert "SQLite" in ckpt["detail"] and "in-memory" not in ckpt["detail"]


def test_check_reports_user_checkpointer_by_type(tmp_path):
    """A graph's own checkpointer is used as is; `check` names it (an in-memory one
    the user chose is not durable, so it warns)."""
    import json

    spec = _graph_file(tmp_path, "InMemorySaver()")
    result = CliRunner().invoke(cli_mod.main, ["check", "--agent", spec, "--json"])
    ckpt = json.loads(result.output)["checks"]["checkpointer"]
    assert "InMemorySaver" in ckpt["detail"]
    assert "SQLite" not in ckpt["detail"]


def test_check_reports_in_memory_when_sqlite_unavailable(tmp_path, monkeypatch):
    """If the SQLite saver can't be imported the server keeps the in-memory one, and
    `check` says so."""
    import json

    from langstage import app as app_mod

    monkeypatch.setattr(app_mod, "_sqlite_checkpointer_available", lambda: False)
    spec = _graph_file(tmp_path)
    result = CliRunner().invoke(cli_mod.main, ["check", "--agent", spec, "--json"])
    ckpt = json.loads(result.output)["checks"]["checkpointer"]
    assert ckpt["ok"] is False
    assert "in-memory" in ckpt["detail"]
