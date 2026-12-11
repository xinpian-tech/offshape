"""Zero-polling blocking commit waiter backed by `watchfiles` (inotify / FSEvents)."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from watchfiles import watch

from .workspace import Workspace


def _find_next_commit(ws: Workspace, after: int) -> tuple[int, dict[str, Any]] | None:
    for seq in ws.list_commit_seqs():
        if seq > after:
            data = ws.read_commit(seq)
            if data is not None:
                return seq, data
    return None


def wait_for_commit(
    workspace: Workspace,
    *,
    after: int,
    timeout: float | None = None,
) -> tuple[int, dict[str, Any]] | None:
    """Block until a commit with `seq > after` appears in `.offshape/commits/`.

    Returns `(seq, commit_dict)` for the lowest pending sequence number, or `None` on timeout.
    """
    workspace.ensure_dirs()

    # Fast path: commit already exists on disk
    existing = _find_next_commit(workspace, after)
    if existing is not None:
        return existing

    stop_event = threading.Event()
    timer: threading.Timer | None = None
    if timeout is not None:
        if timeout <= 0:
            return None
        timer = threading.Timer(timeout, stop_event.set)
        timer.daemon = True
        timer.start()

    try:
        # Use rust_timeout=100ms so stop_event/SIGINT is responsive while still pure inotify
        watcher = watch(
            workspace.commits_dir,
            debounce=20,
            step=20,
            rust_timeout=100,
            stop_event=stop_event,
            yield_on_timeout=True,
        )
        # Re-check right after watcher initialization to eliminate TOCTOU race
        existing = _find_next_commit(workspace, after)
        if existing is not None:
            return existing

        for _changes in watcher:
            found = _find_next_commit(workspace, after)
            if found is not None:
                return found
            if stop_event.is_set():
                return None
    finally:
        if timer is not None:
            timer.cancel()

    return _find_next_commit(workspace, after)
