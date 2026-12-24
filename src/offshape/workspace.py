"""Atomic `.offshape/` workspace storage and lock management."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import tempfile
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

REV_DIR_RE = re.compile(r"^rev_(\d{4,})$")
REVIEW_BATCH_RE = re.compile(r"^batch_(\d{4,})\.json$")
UNIX_SOCKET_MAX_BYTES = 96


def compute_files_digest(paths: Iterable[Path]) -> str:
    """Compute a deterministic SHA-256 digest over the sorted paths and contents of existing files."""
    h = hashlib.sha256()
    seen: set[Path] = set()
    resolved: list[Path] = []
    for raw in paths:
        p = Path(raw).resolve()
        if p not in seen:
            seen.add(p)
            resolved.append(p)
    for p in sorted(resolved, key=lambda x: str(x)):
        h.update(str(p).encode("utf-8"))
        h.update(b"\0")
        try:
            data = p.read_bytes()
        except OSError:
            h.update(b"<missing>")
        else:
            h.update(hashlib.sha256(data).digest())
        h.update(b"\0")
    return h.hexdigest()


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
    """Represents a project directory and its `.offshape/` scene & snapshot store."""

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
    def default_socket_path(self) -> Path:
        """Return `.offshape/s.sock`, falling back to a short runtime path if `sun_path` would overflow."""
        candidate = self.dir / "s.sock"
        if len(str(candidate).encode("utf-8")) <= UNIX_SOCKET_MAX_BYTES:
            return candidate
        runtime_base = Path(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir())
        digest = hashlib.sha256(str(self.root).encode("utf-8")).hexdigest()[:12]
        return runtime_base / f"offshape-{os.getuid()}-{digest}.sock"

    def resolve_socket_path(self) -> Path:
        """Resolve the active Unix socket path from `.offshape/session.json` or default location."""
        session = self.read_session()
        if isinstance(session, dict):
            raw = session.get("socket_path")
            if isinstance(raw, str) and raw.strip():
                return Path(raw)
        return self.default_socket_path

    @property
    def build_lock_file(self) -> Path:
        return self.dir / "build.lock"

    @property
    def session_file(self) -> Path:
        return self.dir / "session.json"

    @property
    def status_file(self) -> Path:
        return self.dir / "status.json"

    @property
    def annotations_file(self) -> Path:
        return self.dir / "annotations.json"

    @property
    def reviews_dir(self) -> Path:
        return self.dir / "reviews"

    @property
    def scene_dir(self) -> Path:
        return self.dir / "scene"

    @property
    def latest_scene_file(self) -> Path:
        return self.scene_dir / "latest.json"

    @property
    def snapshots_dir(self) -> Path:
        return self.dir / "snapshots"

    def ensure_dirs(self) -> None:
        self.scene_dir.mkdir(parents=True, exist_ok=True)
        self.snapshots_dir.mkdir(parents=True, exist_ok=True)
        self.reviews_dir.mkdir(parents=True, exist_ok=True)

    def rev_dir(self, rev: int) -> Path:
        return self.scene_dir / f"rev_{rev:04d}"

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
        traceback_text: str | None = None,
        phase: str | None = None,
        step: int | None = None,
        total_steps: int | None = None,
        progress: float | None = None,
        started_at_ms: int | None = None,
        model_name: str | None = None,
    ) -> dict[str, Any]:
        self.ensure_dirs()
        payload: dict[str, Any] = {
            "state": state,
            "message": message,
            "updated_at": utc_now_iso(),
        }
        if traceback_text:
            payload["traceback"] = traceback_text
        if phase is not None:
            payload["phase"] = phase
        if step is not None:
            payload["step"] = step
        if total_steps is not None:
            payload["total_steps"] = total_steps
        if progress is not None:
            payload["progress"] = round(float(progress), 3)
        if started_at_ms is not None:
            payload["started_at_ms"] = int(started_at_ms)
        if model_name is not None:
            payload["model_name"] = model_name
        atomic_write_json(self.status_file, payload)
        return payload

    def read_annotations(self) -> dict[str, Any]:
        """Read current active browser/MCP annotations state, returning empty defaults if absent."""
        data = read_json(self.annotations_file)
        if not isinstance(data, dict):
            return {
                "version": 0,
                "next_id": 1,
                "global_prompt": "",
                "annotations": [],
                "updated_at": None,
            }
        items = data.get("annotations")
        if not isinstance(items, list):
            items = []
        max_id = max(
            (int(it["id"]) for it in items if isinstance(it, dict) and isinstance(it.get("id"), int)),
            default=0,
        )
        raw_next = data.get("next_id")
        next_id = max(int(raw_next) if isinstance(raw_next, int) else 1, max_id + 1)
        return {
            "version": int(data.get("version", 0)) if isinstance(data.get("version"), int) else 0,
            "next_id": next_id,
            "global_prompt": str(data.get("global_prompt", "")),
            "annotations": items,
            "updated_at": data.get("updated_at"),
        }

    def write_annotations(
        self,
        annotations: list[dict[str, Any]],
        global_prompt: str = "",
        *,
        next_id: int | None = None,
    ) -> dict[str, Any]:
        """Atomically persist active annotations and increment the monotonic state version."""
        self.ensure_dirs()
        cur = self.read_annotations()
        clean_items = [it for it in annotations if isinstance(it, dict)]
        max_id = max(
            (int(it["id"]) for it in clean_items if isinstance(it.get("id"), int)),
            default=0,
        )
        computed_next = max(cur["next_id"], max_id + 1, int(next_id) if isinstance(next_id, int) else 1)
        payload = {
            "version": cur["version"] + 1,
            "next_id": computed_next,
            "global_prompt": str(global_prompt or ""),
            "annotations": clean_items,
            "updated_at": utc_now_iso(),
        }
        atomic_write_json(self.annotations_file, payload)
        return payload

    def _next_review_batch_id(self) -> int:
        highest = 0
        try:
            with os.scandir(self.reviews_dir) as entries:
                for entry in entries:
                    m = REVIEW_BATCH_RE.fullmatch(entry.name)
                    if m and entry.is_file():
                        highest = max(highest, int(m[1]))
        except FileNotFoundError:
            pass
        return highest + 1

    def resolve_annotations(
        self,
        *,
        ids: list[int] | None = None,
        clear_all: bool = False,
        clear_prompt: bool = True,
        expected_version: int | None = None,
        summary: str = "",
    ) -> dict[str, Any]:
        """Resolve (remove & archive) specific annotation IDs or all active annotations."""
        self.ensure_dirs()
        cur = self.read_annotations()
        if expected_version is not None and cur["version"] != expected_version and (clear_all or ids is None):
            raise ValueError(
                f"Annotation version mismatch: expected {expected_version}, current is {cur['version']}. "
                "Pull the latest annotations before clearing all."
            )

        items = cur["annotations"]
        if clear_all:
            target_ids = {
                int(it["id"]) for it in items if isinstance(it, dict) and isinstance(it.get("id"), int)
            }
        else:
            target_ids = {int(i) for i in (ids or [])}

        resolved_items: list[dict[str, Any]] = []
        remaining_items: list[dict[str, Any]] = []
        for it in items:
            item_id = it.get("id") if isinstance(it, dict) else None
            if isinstance(item_id, int) and item_id in target_ids:
                resolved_items.append(it)
            else:
                remaining_items.append(it)

        resolved_ids = [
            int(it["id"]) for it in resolved_items if isinstance(it.get("id"), int)
        ]

        should_clear_prompt = bool(clear_prompt) and (clear_all or len(remaining_items) == 0)
        resolved_prompt = cur["global_prompt"] if should_clear_prompt else ""
        new_prompt = "" if should_clear_prompt else cur["global_prompt"]

        archive_path: str | None = None
        if resolved_items or resolved_prompt:
            batch_id = self._next_review_batch_id()
            arch_file = self.reviews_dir / f"batch_{batch_id:04d}.json"
            atomic_write_json(
                arch_file,
                {
                    "batch_id": batch_id,
                    "resolved_at": utc_now_iso(),
                    "from_version": cur["version"],
                    "summary": summary.strip(),
                    "global_prompt": resolved_prompt,
                    "annotations": resolved_items,
                },
            )
            archive_path = str(arch_file)

        changed = bool(resolved_items) or (new_prompt != cur["global_prompt"])
        if changed:
            new_state = self.write_annotations(
                remaining_items,
                new_prompt,
                next_id=cur["next_id"],
            )
        else:
            new_state = cur

        return {
            "resolved_ids": resolved_ids,
            "remaining_count": len(remaining_items),
            "cleared_prompt": should_clear_prompt and bool(resolved_prompt),
            "archive_path": archive_path,
            "state": new_state,
        }

    def read_latest_scene(self) -> dict[str, Any] | None:
        return read_json(self.latest_scene_file)

    def is_latest_build_up_to_date(
        self, model_path: Path
    ) -> tuple[bool, int | None, dict[str, Any] | None]:
        """Check if latest published scene rev already matches the current source files digest."""
        latest = self.read_latest_scene()
        if not isinstance(latest, dict):
            return False, None, None
        if latest.get("model_path") != str(model_path.resolve()):
            return False, None, None
        rev = latest.get("rev")
        expected_digest = latest.get("source_digest")
        raw_files = latest.get("source_files")
        if (
            not isinstance(rev, int)
            or rev <= 0
            or not isinstance(expected_digest, str)
            or not isinstance(raw_files, list)
        ):
            return False, None, None
        source_paths = [Path(p) for p in raw_files if isinstance(p, str)]
        if not source_paths:
            source_paths = [model_path.resolve()]
        if compute_files_digest(source_paths) != expected_digest:
            return False, None, None
        report = read_json(self.rev_dir(rev) / "report.json")
        if report is None:
            return False, None, None
        return True, rev, report

    def list_scene_revs(self) -> list[int]:
        return list(self._published_ids(self.scene_dir, REV_DIR_RE, "report.json"))

    @staticmethod
    def _published_ids(
        directory: Path, pattern: re.Pattern, marker: str, *, newest_first: bool = False,
    ) -> Iterator[int]:
        try:
            entries = os.scandir(directory)
        except FileNotFoundError:
            return
        candidates = []
        with entries:
            for entry in entries:
                match = pattern.fullmatch(entry.name)
                if match and entry.is_dir():
                    candidates.append((int(match[1]), entry.path))

        for number, path in sorted(candidates, reverse=newest_first):
            if os.path.isfile(os.path.join(path, marker)):
                yield number

    def next_scene_rev(self) -> int:
        latest = self.read_latest_scene()
        latest_rev = int(latest.get("rev", 0)) if latest else 0
        published = self._published_ids(self.scene_dir, REV_DIR_RE, "report.json", newest_first=True)
        return max(latest_rev, next(published, 0)) + 1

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
    def acquire_build_lock(self) -> Iterator[int]:
        """Acquire exclusive blocking fcntl.flock on `.offshape/build.lock` to serialize builds."""
        self.ensure_dirs()
        fd = os.open(str(self.build_lock_file), os.O_CREAT | os.O_RDWR, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            os.ftruncate(fd, 0)
            os.write(fd, f"{os.getpid()}\n".encode("ascii"))
            try:
                yield fd
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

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
