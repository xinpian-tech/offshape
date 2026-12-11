"""Atomic `.offshape/` workspace file queue and lock management."""

from __future__ import annotations

import fcntl
import json
import os
import re
import tempfile
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

SEQ_DIR_RE = re.compile(r"^seq_(\d{4,})$")
REV_DIR_RE = re.compile(r"^rev_(\d{4,})$")


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Atomically write bytes to `path` via a same-directory temp file + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except Exception:
        with suppress(OSError):
            os.unlink(tmp_name)
        raise


def atomic_write_text(path: Path, text: str) -> None:
    """Atomically write UTF-8 text to `path`."""
    atomic_write_bytes(path, text.encode("utf-8"))


def atomic_write_json(path: Path, payload: Any, *, indent: int = 2) -> None:
    """Atomically write JSON to `path`."""
    text = json.dumps(payload, ensure_ascii=False, indent=indent) + "\n"
    atomic_write_text(path, text)


def read_json(path: Path) -> dict[str, Any] | None:
    """Read a JSON object from `path`, returning None if missing."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


@dataclass(frozen=True)
class Workspace:
    """Represents a project directory and its `.offshape/` IPC queue."""

    root: Path

    @classmethod
    def from_path(cls, path: Path | str | None = None) -> "Workspace":
        base = Path(path).resolve() if path is not None else Path.cwd().resolve()
        if base.is_file():
            base = base.parent
        return cls(root=base)

    @property
    def dir(self) -> Path:
        return self.root / ".offshape"

    @property
    def lock_file(self) -> Path:
        return self.dir / "server.lock"

    @property
    def session_file(self) -> Path:
        return self.dir / "session.json"

    @property
    def status_file(self) -> Path:
        return self.dir / "status.json"

    @property
    def scene_dir(self) -> Path:
        return self.dir / "scene"

    @property
    def latest_scene_file(self) -> Path:
        return self.scene_dir / "latest.json"

    @property
    def commits_dir(self) -> Path:
        return self.dir / "commits"

    def ensure_dirs(self) -> None:
        self.scene_dir.mkdir(parents=True, exist_ok=True)
        self.commits_dir.mkdir(parents=True, exist_ok=True)

    def rev_dir(self, rev: int) -> Path:
        return self.scene_dir / f"rev_{rev:04d}"

    def commit_dir(self, seq: int) -> Path:
        return self.commits_dir / f"seq_{seq:04d}"

    def read_session(self) -> dict[str, Any] | None:
        return read_json(self.session_file)

    def write_session(self, data: dict[str, Any]) -> None:
        self.ensure_dirs()
        atomic_write_json(self.session_file, data)

    def read_status(self) -> dict[str, Any] | None:
        return read_json(self.status_file)

    def write_status(
        self,
        *,
        state: str,
        message: str,
        seq: int | None = None,
        traceback_text: str | None = None,
    ) -> dict[str, Any]:
        self.ensure_dirs()
        if seq is None:
            seq = self.latest_commit_seq()
        payload: dict[str, Any] = {
            "state": state,
            "seq": seq,
            "message": message,
            "updated_at": utc_now_iso(),
        }
        if traceback_text:
            payload["traceback"] = traceback_text
        atomic_write_json(self.status_file, payload)
        return payload

    def read_latest_scene(self) -> dict[str, Any] | None:
        return read_json(self.latest_scene_file)

    def list_scene_revs(self) -> list[int]:
        return list(self._published_ids(self.scene_dir, REV_DIR_RE, "report.json"))

    @staticmethod
    def _published_ids(
        directory: Path, pattern: re.Pattern, marker: str, *, after: int = -1, newest_first: bool = False,
    ) -> Iterator[int]:
        try:
            entries = os.scandir(directory)
        except FileNotFoundError:
            return
        candidates = []
        with entries:
            for entry in entries:
                match = pattern.fullmatch(entry.name)
                if match and (number := int(match[1])) > after and entry.is_dir():
                    candidates.append((number, entry.path))

        # Latest-only callers stop at the first published directory. An
        # interrupted write can leave a newer directory without its marker.
        for number, path in sorted(candidates, reverse=newest_first):
            if os.path.isfile(os.path.join(path, marker)):
                yield number

    def next_scene_rev(self) -> int:
        latest = self.read_latest_scene()
        latest_rev = int(latest.get("rev", 0)) if latest else 0
        published = self._published_ids(self.scene_dir, REV_DIR_RE, "report.json", newest_first=True)
        return max(latest_rev, next(published, 0)) + 1

    def list_commit_seqs(self, *, after: int = -1) -> list[int]:
        return list(self._published_ids(self.commits_dir, SEQ_DIR_RE, "commit.json", after=after))

    def latest_commit_seq(self) -> int:
        published = self._published_ids(self.commits_dir, SEQ_DIR_RE, "commit.json", newest_first=True)
        return next(published, 0)

    def next_commit_seq(self) -> int:
        return self.latest_commit_seq() + 1

    def read_commit(self, seq: int) -> dict[str, Any] | None:
        return read_json(self.commit_dir(seq) / "commit.json")

    def resolve_model_path(self, explicit_path: str | Path | None = None) -> Path | None:
        if explicit_path is not None:
            p = Path(explicit_path)
            return p if p.is_absolute() else (self.root / p).resolve()
        session = self.read_session()
        if session and session.get("model_path"):
            p = Path(session["model_path"])
            return p if p.is_absolute() else (self.root / p).resolve()
        default_model = self.root / "model.py"
        if default_model.exists():
            return default_model.resolve()
        return None

    @contextmanager
    def acquire_server_lock(self) -> Iterator[int]:
        """Acquire exclusive non-blocking fcntl.flock on `.offshape/server.lock`."""
        self.ensure_dirs()
        fd = os.open(str(self.lock_file), os.O_CREAT | os.O_RDWR, 0o644)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError(
                    f"Another `offshape serve` instance is already running in {self.root} "
                    f"(lock held on {self.lock_file})."
                ) from exc
            os.ftruncate(fd, 0)
            os.write(fd, f"{os.getpid()}\n".encode("ascii"))
            try:
                yield fd
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
