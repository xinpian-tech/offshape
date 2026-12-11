import errno
import os

import pytest

from offshape.queue_wait import wait_for_commit
from offshape.workspace import Workspace, atomic_write_json


def test_server_shutdown_releases_lock_with_a_duplicate_descriptor(tmp_path):
    ws = Workspace.from_path(tmp_path)
    with ws.acquire_server_lock() as fd:
        duplicate = os.dup(fd)
    try:
        with ws.acquire_server_lock():
            assert os.path.samestat(os.fstat(duplicate), ws.lock_file.stat())
    finally:
        os.close(duplicate)


def test_resume_returns_earliest_published_feedback(tmp_path):
    ws = Workspace.from_path(tmp_path)
    ws.ensure_dirs()
    ws.commit_dir(9999).mkdir()  # A client disconnected before publishing.
    for seq in (9998, 10002, 10001):
        atomic_write_json(ws.commit_dir(seq) / "commit.json", {"seq": seq})
    assert wait_for_commit(ws, after=9998, timeout=0) == (10001, {"seq": 10001})
    assert wait_for_commit(ws, after=10001, timeout=0) == (10002, {"seq": 10002})
    assert wait_for_commit(ws, after=10002, timeout=0) is None


def test_empty_workspace_wait_times_out_without_a_commit(tmp_path):
    ws = Workspace.from_path(tmp_path)
    assert wait_for_commit(ws, after=0, timeout=0.35) is None
    assert ws.list_commit_seqs() == []


def test_model_resolution_and_revision_recovery(tmp_path):
    model = tmp_path / "plate.py"
    model.touch()
    ws = Workspace.from_path(model)
    assert ws.resolve_model_path() is None
    assert ws.resolve_model_path("plate.py") == model
    ws.write_session({"model_path": "plate.py"})
    assert ws.resolve_model_path() == model
    # Recover a published revision after an interruption updating latest.json.
    atomic_write_json(ws.rev_dir(3) / "report.json", {"valid": True})
    atomic_write_json(ws.latest_scene_file, {"rev": 2})
    ws.rev_dir(4).mkdir()
    assert ws.next_scene_rev() == 4


def test_disk_full_keeps_previous_status_and_removes_tempfile(tmp_path, monkeypatch):
    ws = Workspace.from_path(tmp_path)
    previous = ws.write_status(state="idle", message="Ready")

    def disk_full(fd):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr("offshape.workspace.os.fsync", disk_full)
    with pytest.raises(OSError, match="No space"):
        ws.write_status(state="working", message="Building")
    assert ws.read_status() == previous
    assert list(ws.dir.glob(".tmp_*")) == []


def test_commit_numbering_resumes_after_last_published_directory(tmp_path):
    ws = Workspace.from_path(tmp_path)
    for seq in (1, 4, 10):
        atomic_write_json(ws.commit_dir(seq) / "commit.json", {"seq": seq})
    ws.commit_dir(11).mkdir()
    (ws.commits_dir / "notes").mkdir()
    assert ws.next_commit_seq() == 11
    assert ws.list_commit_seqs() == [1, 4, 10]


def test_onboarding_exposes_live_review_urls(tmp_path):
    from typer.testing import CliRunner
    from offshape.cli import app
    from offshape import __version__

    runner = CliRunner()
    assert runner.invoke(app, ["--version"]).output.strip() == f"offshape {__version__}"
    ws = Workspace.from_path(tmp_path)
    ws.write_session({"port": 8765, "token": "example", "github_pages_url": "https://cad.github.io/review/"})
    output = runner.invoke(app, ["onboard", "--workspace", str(tmp_path)]).output
    assert "http://127.0.0.1:8765/#token=example" in output
    assert "https://cad.github.io/review/" in output
