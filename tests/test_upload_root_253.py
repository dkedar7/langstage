"""An upload whose destination is a directory never writes outside the workspace (gh #253).

``upload?path=x/&unique=true`` with the multipart filename ``..`` resolved to the
workspace root, which passed the containment check. The root can't be opened, so the
numbered-copy loop tried ``<workspace> (1)``: a sibling of the workspace, never checked,
written, and then reported as a 400 that also showed the server's absolute paths.
"""

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from langstage.server.routes_files import create_files_router
from langstage.workspace.file_manager import FileManager


@pytest.fixture
def workspace(tmp_path):
    ws = tmp_path / "proj"
    (ws / "data").mkdir(parents=True)
    return ws


@pytest.fixture
async def client(workspace):
    app = FastAPI()
    app.include_router(create_files_router(FileManager(workspace)))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


def _outside(workspace):
    return sorted(p.name for p in workspace.parent.iterdir() if p != workspace)


@pytest.mark.parametrize("unique", ["true", "false"])
@pytest.mark.parametrize(
    "path,name",
    [("x/", ".."), ("/", ".."), ("data/", ".."), ("data/", "."), ("/", ".")],
)
async def test_a_directory_destination_is_refused_and_nothing_is_written(client, workspace, unique, path, name):
    for _ in range(3):
        resp = await client.post(
            "/api/files/upload",
            params={"path": path, "unique": unique},
            files={"file": (name, b"written outside the workspace\n")},
        )
        assert resp.status_code == 400, resp.text
        assert str(workspace) not in resp.text  # no server paths in the detail
    assert _outside(workspace) == []
    assert sorted(p.name for p in workspace.iterdir()) == ["data"]


def test_save_upload_refuses_the_root_and_existing_dirs(workspace):
    fm = FileManager(workspace)
    for dest in ("", "/", "x/..", "data", "data/"):
        with pytest.raises(IsADirectoryError):
            fm.save_upload(dest, b"x", unique=True)
    assert _outside(workspace) == []


async def test_the_numbered_copy_still_works(client, workspace):
    (workspace / "data" / "a.csv").write_text("old")
    resp = await client.post(
        "/api/files/upload", params={"path": "data/", "unique": "true"}, files={"file": ("a.csv", b"new")}
    )
    assert resp.json()["path"] == "/data/a (1).csv"
    assert (workspace / "data" / "a.csv").read_text() == "old"
