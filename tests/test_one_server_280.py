"""One server per workspace: a second one re-ran the first's tasks (gh #280)."""
import os
import socket
import subprocess
import sys

import pytest
from click.testing import CliRunner

from langstage import CoworkApp
from langstage.cli import main
from langstage.server.lock import WorkspaceInUseError, WorkspaceLock

DEMO = "langstage_core.demo.stub:graph"

HOLD = """
import sys
from langstage.server.lock import WorkspaceLock
lock = WorkspaceLock(sys.argv[1])
print("held", flush=True)
sys.stdin.read()
"""


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def other_server(tmp_path):
    """Another process that holds the workspace, as a running server does."""
    proc = subprocess.Popen([sys.executable, "-c", HOLD, str(tmp_path)],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    assert proc.stdout.readline().strip() == "held"
    yield proc
    proc.kill()
    proc.communicate()


def test_a_second_run_exits_1_with_one_line(tmp_path, other_server, monkeypatch):
    monkeypatch.setattr("langstage.app._serve_blocking", lambda *a, **k: pytest.fail("served"))
    result = CliRunner().invoke(
        main, ["run", "--demo", "--no-browser", "--workspace", str(tmp_path), "--port", str(_free_port())]
    )
    assert result.exit_code == 1
    assert "already running" in result.output and "--workspace" in result.output
    assert "Traceback" not in result.output and "LangStage: http" not in result.output


def test_the_lock_goes_away_with_the_process(tmp_path, other_server):
    with pytest.raises(WorkspaceInUseError):
        WorkspaceLock(tmp_path)
    other_server.kill()  # a crash, not a clean stop
    other_server.wait(10)
    WorkspaceLock(tmp_path).release()


async def test_a_notebook_can_serve_again_after_stop(tmp_path):
    cwd = os.getcwd()
    try:
        for _ in range(2):
            app = CoworkApp(agent_spec=DEMO, workspace=tmp_path, port=_free_port())
            handle = app.run(open_browser=False)
            try:
                with pytest.raises(WorkspaceInUseError):
                    CoworkApp(agent_spec=DEMO, workspace=tmp_path, port=_free_port()).run(open_browser=False)
            finally:
                handle.stop(20)
    finally:
        os.chdir(cwd)


def test_a_folder_that_cannot_be_locked_still_serves(tmp_path, monkeypatch):
    def unsupported(fd):
        raise OSError(95, "Operation not supported")

    monkeypatch.setattr("langstage.server.lock._lock", unsupported)
    with WorkspaceLock(tmp_path):
        pass


def test_ctrl_c_is_a_clean_exit(tmp_path, monkeypatch):
    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr("langstage.app._serve_blocking", interrupted)
    cwd = os.getcwd()
    try:
        result = CliRunner().invoke(
            main, ["run", "--demo", "--no-browser", "--workspace", str(tmp_path), "--port", str(_free_port())]
        )
    finally:
        os.chdir(cwd)
    assert result.exit_code == 0 and "Aborted" not in result.output
