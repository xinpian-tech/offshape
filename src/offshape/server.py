"""Lightweight Offshape preview server: static web host, live hot-reload WebSocket & snapshot saver.

Intentionally avoids importing OpenCASCADE / build123d so the resident server stays ~35MB
and all CAD rebuilds happen in isolated `offshape build` subprocesses.
"""

from __future__ import annotations

import asyncio
import base64
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import fnmatch
import hmac
import json
import os
import secrets
import socket
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles
from starlette.websockets import WebSocket, WebSocketDisconnect
from watchfiles import awatch

from .ipc import start_ipc_server, stop_ipc_server
from .offline import find_static_dir, inline_static_bundle
from .workspace import Workspace, atomic_write_bytes, utc_now_iso

IGNORED_WATCH_DIRS = frozenset({
    ".offshape",
    ".git",
    "__pycache__",
    ".venv",
    "venv",
    "node_modules",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "dist",
    "build",
    "exports",
})


def _is_watched_python_file(candidate: str | Path, watch_root: Path) -> bool:
    """Return True if `candidate` is a non-ignored `.py` file inside `watch_root`."""
    try:
        resolved = Path(candidate).resolve()
        rel = resolved.relative_to(watch_root)
    except (OSError, ValueError):
        return False
    if resolved.suffix != ".py":
        return False
    for part in rel.parts[:-1]:
        if part in IGNORED_WATCH_DIRS or part.startswith("."):
            return False
    return not rel.name.startswith(".")


def _should_rebuild_for_changes(
    ws: Workspace,
    model_path: Path,
    changed_paths: set[Path],
) -> bool:
    """Decide whether a batch of changed `.py` files can affect `model_path`."""
    target = model_path.resolve()
    if target in changed_paths:
        return True
    status = ws.read_status() or {}
    if status.get("state") == "error":
        return True
    latest = ws.read_latest_scene()
    if not isinstance(latest, dict):
        return True
    raw_sources = latest.get("source_files")
    if not isinstance(raw_sources, list) or not raw_sources:
        return True
    tracked = {Path(p).resolve() for p in raw_sources if isinstance(p, str)}
    return bool(changed_paths & tracked)


DEFAULT_ALLOWED_ORIGIN_PATTERNS = (
    "http://127.0.0.1",
    "http://127.0.0.1:*",
    "http://localhost",
    "http://localhost:*",
    "http://[::1]",
    "http://[::1]:*",
)


def is_origin_allowed(origin: str | None, extra_patterns: list[str] | tuple[str, ...] = ()) -> bool:
    """Validate browser Origin header against localhost and user allowlist."""
    if not origin:
        return True
    origin_clean = origin.strip().rstrip("/")
    parsed = urllib.parse.urlparse(origin_clean)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False

    patterns = [*DEFAULT_ALLOWED_ORIGIN_PATTERNS, *(p.strip().rstrip("/") for p in extra_patterns if p.strip())]
    for pat in patterns:
        if fnmatch.fnmatch(origin_clean, pat):
            return True
    return False


def _build_cli_invocation(*args: str) -> tuple[list[str], dict[str, str]]:
    """Build a reliable subprocess command & env for re-invoking `offshape` CLI.

    In Nix `buildPythonApplication` wrappers, `sys.executable` is the bare Python
    interpreter without package paths because dependencies are injected into
    `sys.path` inside `.offshape-wrapped`. Re-invoking the wrapper (`sys.argv[0]`)
    when available—and propagating `sys.path` via `PYTHONPATH` as a fallback—works
    reliably across Nix packages, `nix develop`, virtualenvs, and `python -m`.
    """
    env = os.environ.copy()
    argv0 = Path(sys.argv[0]) if sys.argv and sys.argv[0] else None
    if (
        argv0 is not None
        and argv0.is_file()
        and os.access(argv0, os.X_OK)
        and "offshape" in argv0.name.lower()
    ):
        return [str(argv0), *args], env

    existing = [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]
    merged: list[str] = []
    seen: set[str] = set()
    for p in [*sys.path, *existing]:
        if p and p not in seen:
            seen.add(p)
            merged.append(p)
    if merged:
        env["PYTHONPATH"] = os.pathsep.join(merged)
    return [sys.executable, "-m", "offshape.cli", *args], env


def _decode_base64_image(raw: str) -> bytes:
    """Decode raw base64 or `data:image/png;base64,...` data URI."""
    payload = raw.strip()
    if "," in payload and payload.lower().startswith("data:"):
        payload = payload.split(",", 1)[1]
    return base64.b64decode(payload, validate=True)


def _find_available_port(host: str, start_port: int, *, strict: bool = False) -> int:
    max_tries = 1 if strict else 25
    for offset in range(max_tries):
        candidate = start_port + offset
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((host, candidate))
                return candidate
            except OSError:
                if strict:
                    raise RuntimeError(f"Port {candidate} on {host} is already in use.")
    raise RuntimeError(f"Could not find an available port starting at {start_port} on {host}.")


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _load_scene_bundle(ws: Workspace, rev: int | None = None) -> dict[str, Any]:
    """Load a complete revision bundle from `.offshape/scene/rev_NNNN/`."""
    revs = ws.list_scene_revs()
    latest = ws.read_latest_scene()
    if rev is None:
        if latest and isinstance(latest.get("rev"), int):
            rev = int(latest["rev"])
        elif revs:
            rev = revs[-1]
        else:
            rev = 0

    rdir = ws.rev_dir(rev)
    scene_path = rdir / "scene.json"
    topo_path = rdir / "topology.json"
    svg_path = rdir / "views.svg"
    report_path = rdir / "report.json"

    if rev <= 0 or not scene_path.is_file() or not report_path.is_file():
        return {
            "type": "scene",
            "rev": 0,
            "revs": revs,
            "scene": None,
            "topology": {},
            "views_svg": "",
            "report": None,
        }

    return {
        "type": "scene",
        "rev": rev,
        "revs": revs,
        "scene": json.loads(scene_path.read_text(encoding="utf-8")),
        "topology": json.loads(topo_path.read_text(encoding="utf-8")) if topo_path.is_file() else {},
        "views_svg": svg_path.read_text(encoding="utf-8") if svg_path.is_file() else "",
        "report": json.loads(report_path.read_text(encoding="utf-8")),
    }


def _save_snapshots(ws: Workspace, payload: dict[str, Any]) -> dict[str, Any]:
    """Atomically save overview and sketch PNGs to `.offshape/snapshots/snap_<ts>/`."""
    ws.ensure_dirs()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    snap_dir = ws.snapshots_dir / f"snap_{stamp}"
    snap_dir.mkdir(parents=True, exist_ok=True)

    overview_path: str | None = None
    overview_b64 = payload.get("overview_png_base64")
    if isinstance(overview_b64, str) and overview_b64.strip():
        out = snap_dir / "overview.png"
        atomic_write_bytes(out, _decode_base64_image(overview_b64))
        overview_path = str(out)

    sketch_paths: dict[str, str] = {}
    sketches = payload.get("sketches")
    if isinstance(sketches, list):
        for idx, item in enumerate(sketches, start=1):
            if not isinstance(item, dict):
                continue
            b64 = item.get("png_base64")
            if not isinstance(b64, str) or not b64.strip():
                continue
            ann_id = str(item.get("id", idx))
            out = snap_dir / f"sketch_{idx:02d}.png"
            atomic_write_bytes(out, _decode_base64_image(b64))
            sketch_paths[ann_id] = str(out)

    return {
        "snapshot_dir": str(snap_dir),
        "overview_path": overview_path,
        "sketch_paths": sketch_paths,
    }


class _OriginCORSMiddleware(BaseHTTPMiddleware):
    """Enforce localhost/allowlisted Origin checks and no-store cache headers."""

    def __init__(self, app: Any, allow_origins: list[str]) -> None:
        super().__init__(app)
        self.allow_origins = allow_origins

    async def dispatch(self, request: Request, call_next: Any) -> Response:
        origin = request.headers.get("origin")
        origin_ok = is_origin_allowed(origin, self.allow_origins)

        if not origin_ok:
            return PlainTextResponse("Forbidden origin", status_code=403)
        resp = Response(status_code=204) if request.method == "OPTIONS" else await call_next(request)

        # Prevent browsers from applying multi-year heuristic caching on Nix store files (mtime=1970)
        resp.headers["Cache-Control"] = "no-store, max-age=0"
        if origin and origin_ok:
            resp.headers["Access-Control-Allow-Origin"] = origin
            resp.headers["Vary"] = "Origin"
            resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
            resp.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization"
        return resp


class BridgeState:
    """In-memory runtime state for the lightweight preview server."""

    def __init__(
        self,
        *,
        workspace: Workspace,
        token: str,
        model_path: Path | None,
        allow_origins: list[str],
        static_dir: Path | None,
        watch_model: bool,
        watch_parent: int | None,
        idle_timeout_minutes: float | None,
        initial_build_on_start: bool = False,
        socket_path: Path | None = None,
    ) -> None:
        self.workspace = workspace
        self.token = token
        self.model_path = model_path
        self.allow_origins = allow_origins
        self.static_dir = static_dir
        self.watch_model = watch_model
        self.watch_parent = watch_parent
        self.idle_timeout_seconds = (
            float(idle_timeout_minutes) * 60.0 if idle_timeout_minutes is not None else None
        )
        self.initial_build_pending = bool(initial_build_on_start)
        self.socket_path = socket_path or workspace.default_socket_path
        self.clients: set[WebSocket] = set()
        self.client_order: list[WebSocket] = []
        self._pending_captures: dict[str, asyncio.Future[str | None]] = {}
        self._annotations_event: asyncio.Event | None = None
        self.last_activity = time.monotonic()
        self.build_lock = asyncio.Lock()
        self._active_build_proc: asyncio.subprocess.Process | None = None
        self._build_generation = 0
        self._pending_rebuild: asyncio.Event | None = None
        self.uvicorn_server: uvicorn.Server | None = None
        self._last_scene_sig: str | None = None
        self._last_status_sig: str | None = None

    def get_annotations_event(self) -> asyncio.Event:
        if self._annotations_event is None:
            self._annotations_event = asyncio.Event()
        return self._annotations_event

    def notify_annotations_changed(self) -> None:
        old = self._annotations_event
        self._annotations_event = asyncio.Event()
        if old is not None:
            old.set()

    def touch(self) -> None:
        self.last_activity = time.monotonic()

    def verify_token(self, provided: str | None) -> bool:
        if not provided:
            return False
        return hmac.compare_digest(provided, self.token)

    def mark_client_active(self, ws: WebSocket) -> None:
        self.clients.add(ws)
        if ws in self.client_order:
            self.client_order.remove(ws)
        self.client_order.append(ws)

    def remove_client(self, ws: WebSocket) -> None:
        self.clients.discard(ws)
        if ws in self.client_order:
            self.client_order.remove(ws)

    async def broadcast(self, message: dict[str, Any], *, exclude: WebSocket | None = None) -> None:
        if not self.clients:
            return
        raw = json.dumps(message, ensure_ascii=False)
        for ws in list(self.clients):
            if ws is exclude:
                continue
            try:
                await ws.send_text(raw)
            except Exception:
                self.remove_client(ws)

    async def update_annotations_from_browser(
        self,
        *,
        annotations: list[dict[str, Any]],
        global_prompt: str,
        next_id: int | None,
        source_ws: WebSocket,
    ) -> dict[str, Any]:
        """Persist browser annotation updates and mirror them to other connected tabs."""
        new_state = await asyncio.to_thread(
            self.workspace.write_annotations,
            annotations,
            global_prompt,
            next_id=next_id,
        )
        self.notify_annotations_changed()
        await self.broadcast(
            {
                "type": "annotations_sync",
                "state": new_state,
                "origin": "browser",
                "resolved_summary": None,
            },
            exclude=source_ws,
        )
        return new_state

    async def resolve_annotations_from_agent(
        self,
        *,
        ids: list[int] | None,
        clear_all: bool,
        clear_prompt: bool,
        expected_version: int | None,
        summary: str,
    ) -> dict[str, Any]:
        """Resolve annotations requested by MCP and push the cleared state to all browsers."""
        res = await asyncio.to_thread(
            self.workspace.resolve_annotations,
            ids=ids,
            clear_all=clear_all,
            clear_prompt=clear_prompt,
            expected_version=expected_version,
            summary=summary,
        )
        self.notify_annotations_changed()
        await self.broadcast({
            "type": "annotations_sync",
            "state": res["state"],
            "origin": "agent",
            "resolved_summary": summary or None,
        })
        return res

    async def request_browser_overview(self, *, timeout: float = 2.5) -> str | None:
        """Ask the most recently active browser tab for a live annotated 3D overview PNG."""
        target: WebSocket | None = None
        for ws in reversed(self.client_order):
            if ws in self.clients:
                target = ws
                break
        if target is None:
            return None

        req_id = secrets.token_urlsafe(12)
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[str | None] = loop.create_future()
        self._pending_captures[req_id] = fut
        try:
            await target.send_json({"type": "capture_overview", "req_id": req_id})
            return await asyncio.wait_for(fut, timeout=timeout)
        except Exception:
            return None
        finally:
            self._pending_captures.pop(req_id, None)

    def complete_browser_overview(self, req_id: str, overview_png_base64: str | None) -> None:
        fut = self._pending_captures.get(req_id)
        if fut is not None and not fut.done():
            val = overview_png_base64 if isinstance(overview_png_base64, str) and overview_png_base64.strip() else None
            fut.set_result(val)

    def request_watcher_rebuild(self) -> None:
        """Mark sources dirty, cancel any stale in-flight build subprocess, and wake the worker."""
        self._build_generation += 1
        proc = self._active_build_proc
        if proc is not None and proc.returncode is None:
            try:
                proc.terminate()
            except ProcessLookupError:
                pass
        if self._pending_rebuild is not None:
            self._pending_rebuild.set()

    async def sync_workspace_broadcast(self) -> None:
        """Check `latest.json` and `status.json` signatures and broadcast changes immediately."""
        latest_file = self.workspace.latest_scene_file
        if latest_file.is_file():
            try:
                sig = latest_file.read_text(encoding="utf-8")
                if sig != self._last_scene_sig:
                    self._last_scene_sig = sig
                    self.touch()
                    bundle = await asyncio.to_thread(_load_scene_bundle, self.workspace)
                    await self.broadcast(bundle)
            except Exception:
                pass

        status_file = self.workspace.status_file
        if status_file.is_file():
            try:
                ssig = status_file.read_text(encoding="utf-8")
                if ssig != self._last_status_sig:
                    self._last_status_sig = ssig
                    self.touch()
                    st = json.loads(ssig)
                    await self.broadcast({"type": "status", "status": st})
            except Exception:
                pass

    async def run_build_subprocess(
        self,
        *,
        preserve_start_time: bool = False,
        force: bool = True,
    ) -> tuple[int, bool]:
        """Invoke `offshape build` in a fresh subprocess so OCCT never resides in the server.

        Returns `(return_code, skipped_unchanged)`.
        """
        if self.model_path is None or not self.model_path.is_file():
            return 0, True
        async with self.build_lock:
            self.touch()
            if not force:
                up_to_date, _existing_rev, existing_report = await asyncio.to_thread(
                    self.workspace.is_latest_build_up_to_date,
                    self.model_path,
                )
                if up_to_date and existing_report is not None:
                    await self.sync_workspace_broadcast()
                    return (0 if existing_report.get("valid") else 1), True

            gen = self._build_generation
            now_ms = int(time.time() * 1000)
            prev = self.workspace.read_status() or {}
            started_ms = (
                int(prev["started_at_ms"])
                if preserve_start_time and isinstance(prev.get("started_at_ms"), int)
                else now_ms
            )
            st = self.workspace.write_status(
                state="working",
                message=f"Starting CAD compiler for {self.model_path.name}…",
                phase="starting",
                step=0,
                total_steps=5,
                progress=0.05,
                started_at_ms=started_ms,
                model_name=self.model_path.name,
            )
            self._last_status_sig = self.workspace.status_file.read_text(encoding="utf-8")
            await self.broadcast({"type": "status", "status": st})

            cmd, env = _build_cli_invocation(
                "build",
                str(self.model_path),
                "--workspace",
                str(self.workspace.root),
            )
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                env=env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            self._active_build_proc = proc

            # Poll status.json every 80ms during subprocess execution so rapid build stages
            # stream live to connected WebSocket clients without filesystem watcher lag.
            comm_task = asyncio.create_task(proc.communicate())
            try:
                while not comm_task.done():
                    done, _ = await asyncio.wait({comm_task}, timeout=0.08)
                    await self.sync_workspace_broadcast()
                    if done:
                        break
                _out, err = await comm_task
            except asyncio.CancelledError:
                if proc.returncode is None:
                    proc.terminate()
                raise
            finally:
                if self._active_build_proc is proc:
                    self._active_build_proc = None

            rc = proc.returncode or 0
            # If superseded by a newer file edit mid-build, skip error reporting so the next build runs cleanly.
            if self._build_generation != gen and rc != 0:
                return rc, False

            if rc != 0 and err:
                status = self.workspace.read_status() or {}
                if status.get("state") != "error":
                    err_text = err.decode("utf-8", errors="replace").strip()
                    last_line = err_text.splitlines()[-1] if err_text else "Build failed"
                    self.workspace.write_status(
                        state="error",
                        message=last_line,
                        traceback_text=err_text,
                        model_name=self.model_path.name,
                    )
            await self.sync_workspace_broadcast()
            return rc, False


def _build_offline_html_from_rev(state: BridgeState, rev: int | None) -> str:
    """Build an offline viewer HTML directly from stored rev files without importing build123d."""
    bundle = _load_scene_bundle(state.workspace, rev=rev)
    offline_payload = {
        "mode": "offline",
        "model_name": (bundle.get("report") or {}).get("model_name")
        or (state.model_path.name if state.model_path else "offshape"),
        "rev": bundle["rev"],
        "scene": bundle["scene"],
        "topology": bundle["topology"],
        "views_svg": bundle["views_svg"],
        "report": bundle["report"],
    }
    if state.static_dir:
        html = inline_static_bundle(state.static_dir, offline_payload)
        if html is not None:
            return html

    safe_json = json.dumps(offline_payload, ensure_ascii=False).replace("</", "<\\/")
    return (
        "<!DOCTYPE html><html><head><meta charset='utf-8'><title>Offshape Offline</title>"
        f"<script>window.__OFFSHAPE_OFFLINE_DATA__ = {safe_json};</script></head>"
        f"<body>{bundle['views_svg']}</body></html>"
    )


def create_app(state: BridgeState) -> Starlette:
    """Build the Starlette ASGI application for `offshape serve`."""
    stop_event = asyncio.Event()
    bg_tasks: list[asyncio.Task[Any]] = []

    async def health_endpoint(request: Request) -> JSONResponse:
        state.touch()
        latest = state.workspace.read_latest_scene() or {}
        if state.initial_build_pending:
            return JSONResponse(
                {
                    "ok": False,
                    "pid": os.getpid(),
                    "building_initial": True,
                    "latest_rev": latest.get("rev", 0),
                },
                status_code=503,
            )
        return JSONResponse(
            {
                "ok": True,
                "pid": os.getpid(),
                "latest_rev": latest.get("rev", 0),
            }
        )

    async def export_html_endpoint(request: Request) -> Response:
        token = request.query_params.get("token")
        if not state.verify_token(token):
            return PlainTextResponse("Unauthorized", status_code=401)
        state.touch()
        rev_param = request.query_params.get("rev")
        rev = int(rev_param) if rev_param and rev_param.isdigit() else None
        html = _build_offline_html_from_rev(state, rev=rev)
        return HTMLResponse(
            html,
            headers={"Content-Disposition": 'attachment; filename="offshape-viewer.html"'},
        )

    async def snapshots_endpoint(request: Request) -> Response:
        token = request.query_params.get("token")
        if not state.verify_token(token):
            return PlainTextResponse("Unauthorized", status_code=401)
        state.touch()
        try:
            body = await request.json()
            if not isinstance(body, dict):
                return JSONResponse({"error": "Invalid JSON body"}, status_code=400)
            saved = await asyncio.to_thread(_save_snapshots, state.workspace, body)
            return JSONResponse(saved)
        except Exception as exc:
            return JSONResponse({"error": f"Snapshot save failed: {exc}"}, status_code=400)

    async def ws_ui_endpoint(websocket: WebSocket) -> None:
        origin = websocket.headers.get("origin")
        if not is_origin_allowed(origin, state.allow_origins):
            await websocket.close(code=4403, reason="Forbidden origin")
            return

        query_token = websocket.query_params.get("token")
        authed = state.verify_token(query_token)

        if query_token is not None and not authed:
            await websocket.close(code=4401, reason="Invalid token")
            return

        await websocket.accept()

        # If token wasn't passed in query string, require first-frame auth handshake
        if not authed:
            try:
                first_msg = await asyncio.wait_for(websocket.receive_json(), timeout=5.0)
            except Exception:
                await websocket.close(code=4401, reason="Missing auth handshake")
                return
            if not isinstance(first_msg, dict) or first_msg.get("type") != "auth" or not state.verify_token(first_msg.get("token")):
                await websocket.close(code=4401, reason="Invalid token")
                return

        state.mark_client_active(websocket)
        state.touch()
        try:
            session = state.workspace.read_session() or {}
            safe_session = {k: v for k, v in session.items() if k != "token"}
            revs = state.workspace.list_scene_revs()
            latest_meta = state.workspace.read_latest_scene() or {}
            latest_rev = (
                int(latest_meta["rev"])
                if isinstance(latest_meta.get("rev"), int)
                else (revs[-1] if revs else 0)
            )
            status = state.workspace.read_status() or {
                "state": "idle",
                "message": "Ready",
                "updated_at": utc_now_iso(),
            }
            annotations_state = state.workspace.read_annotations()
            # Send lightweight hello + current compile status immediately before reading
            # potentially huge scene.json from disk so the UI renders progress right away.
            await websocket.send_json({
                "type": "hello",
                "session": safe_session,
                "revs": revs,
                "latest_rev": latest_rev,
                "status": status,
                "annotations_state": annotations_state,
            })
            await asyncio.sleep(0)

            latest_bundle = await asyncio.to_thread(_load_scene_bundle, state.workspace)
            await websocket.send_json(latest_bundle)

            while True:
                raw_text = await websocket.receive_text()
                state.mark_client_active(websocket)
                state.touch()
                try:
                    msg = json.loads(raw_text)
                except json.JSONDecodeError:
                    await websocket.send_json({"type": "error", "message": "Invalid JSON message"})
                    continue

                mtype = msg.get("type")
                if mtype == "ping":
                    await websocket.send_json({"type": "pong"})
                elif mtype == "load_rev":
                    req_rev = msg.get("rev")
                    rev_int = int(req_rev) if isinstance(req_rev, int) else None
                    bundle = await asyncio.to_thread(_load_scene_bundle, state.workspace, rev=rev_int)
                    await websocket.send_json(bundle)
                elif mtype == "annotations_update":
                    raw_anns = msg.get("annotations")
                    if not isinstance(raw_anns, list):
                        await websocket.send_json({"type": "error", "message": "Invalid annotations payload"})
                        continue
                    prompt_val = str(msg.get("global_prompt") or "")
                    next_id_val = msg.get("next_id") if isinstance(msg.get("next_id"), int) else None
                    await state.update_annotations_from_browser(
                        annotations=raw_anns,
                        global_prompt=prompt_val,
                        next_id=next_id_val,
                        source_ws=websocket,
                    )
                elif mtype == "capture_overview_result":
                    req_id = str(msg.get("req_id") or "")
                    if req_id:
                        state.complete_browser_overview(req_id, msg.get("overview_png_base64"))
                else:
                    await websocket.send_json({"type": "error", "message": f"Unknown message type: {mtype}"})
        except WebSocketDisconnect:
            pass
        finally:
            state.remove_client(websocket)

    async def _watch_offshape_dir() -> None:
        state.workspace.ensure_dirs()
        async for _changes in awatch(
            state.workspace.dir,
            debounce=50,
            step=25,
            rust_timeout=250,
            stop_event=stop_event,
        ):
            await state.sync_workspace_broadcast()

    async def _build_worker() -> None:
        assert state._pending_rebuild is not None
        while not stop_event.is_set():
            wait_rebuild = asyncio.create_task(state._pending_rebuild.wait())
            wait_stop = asyncio.create_task(stop_event.wait())
            try:
                done, pending = await asyncio.wait(
                    {wait_rebuild, wait_stop},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in pending:
                    task.cancel()
                if stop_event.is_set():
                    return
                state._pending_rebuild.clear()
                if state.model_path is not None and state.model_path.is_file():
                    await state.run_build_subprocess(force=False)
            except asyncio.CancelledError:
                wait_rebuild.cancel()
                wait_stop.cancel()
                raise

    async def _watch_model_file(model_path: Path) -> None:
        watch_dir = model_path.parent.resolve()
        watch_dir.mkdir(parents=True, exist_ok=True)
        target = model_path.resolve()
        async for changes in awatch(
            watch_dir,
            watch_filter=lambda _chg, p: _is_watched_python_file(p, watch_dir),
            debounce=200,
            step=50,
            rust_timeout=250,
            stop_event=stop_event,
        ):
            if not changes or not target.is_file():
                continue
            changed_paths = {Path(p).resolve() for _chg, p in changes}
            if not _should_rebuild_for_changes(state.workspace, target, changed_paths):
                continue
            if not state.build_lock.locked():
                up_to_date, _, _ = await asyncio.to_thread(
                    state.workspace.is_latest_build_up_to_date,
                    target,
                )
                if up_to_date:
                    continue
            state.request_watcher_rebuild()

    async def _watch_parent_watchdog(pid: int) -> None:
        while not stop_event.is_set():
            if not _is_pid_alive(pid):
                if state.uvicorn_server is not None:
                    state.uvicorn_server.should_exit = True
                stop_event.set()
                return
            await asyncio.sleep(0.4)

    async def _idle_timeout_watchdog(timeout: float) -> None:
        while not stop_event.is_set():
            if state.build_lock.locked():
                state.touch()
            elif (time.monotonic() - state.last_activity) >= timeout:
                if state.uvicorn_server is not None:
                    state.uvicorn_server.should_exit = True
                stop_event.set()
                return
            await asyncio.sleep(1.0)

    async def _run_initial_build() -> None:
        try:
            rc, _skipped = await state.run_build_subprocess(preserve_start_time=True, force=True)
            latest = state.workspace.read_latest_scene() or {}
            rev = latest.get("rev", 0)
            if rc == 0 and rev:
                print(f"  Initial build:   Ready (rev {rev})", flush=True)
            else:
                print("  Initial build:   Completed with errors (see UI build log)", flush=True)
        finally:
            state.initial_build_pending = False

    @asynccontextmanager
    async def lifespan(_app: Starlette):
        state._pending_rebuild = asyncio.Event()
        state._annotations_event = asyncio.Event()
        ipc_server: asyncio.AbstractServer | None = None
        ipc_sock_path: Path | None = None
        if state.workspace.latest_scene_file.is_file():
            state._last_scene_sig = state.workspace.latest_scene_file.read_text(encoding="utf-8")
        if state.workspace.status_file.is_file():
            state._last_status_sig = state.workspace.status_file.read_text(encoding="utf-8")
        ipc_server, ipc_sock_path = await start_ipc_server(state)
        bg_tasks.append(asyncio.create_task(_watch_offshape_dir()))
        if state.initial_build_pending:
            bg_tasks.append(asyncio.create_task(_run_initial_build()))
        if state.watch_model and state.model_path is not None:
            bg_tasks.append(asyncio.create_task(_build_worker()))
            bg_tasks.append(asyncio.create_task(_watch_model_file(state.model_path)))
        if state.watch_parent is not None:
            bg_tasks.append(asyncio.create_task(_watch_parent_watchdog(state.watch_parent)))
        if state.idle_timeout_seconds is not None:
            bg_tasks.append(asyncio.create_task(_idle_timeout_watchdog(state.idle_timeout_seconds)))
        try:
            yield
        finally:
            stop_event.set()
            for task in bg_tasks:
                task.cancel()
            if bg_tasks:
                await asyncio.gather(*bg_tasks, return_exceptions=True)
            await stop_ipc_server(ipc_server, ipc_sock_path)

    routes: list[Any] = [
        Route("/api/health", health_endpoint, methods=["GET"]),
        Route("/api/export/html", export_html_endpoint, methods=["GET"]),
        Route("/api/snapshots", snapshots_endpoint, methods=["POST"]),
        WebSocketRoute("/ws/ui", ws_ui_endpoint),
    ]

    if state.static_dir and (state.static_dir / "index.html").is_file():
        routes.append(Mount("/", app=StaticFiles(directory=str(state.static_dir), html=True), name="static"))
    else:
        async def fallback_index(_request: Request) -> HTMLResponse:
            return HTMLResponse(
                "<!DOCTYPE html><html><head><meta charset='utf-8'><title>Offshape Bridge</title></head>"
                "<body><h1>Offshape Bridge Running</h1>"
                "<p>Connect via WebSocket <code>/ws/ui</code> or build the static frontend bundle.</p></body></html>"
            )

        routes.append(Route("/", fallback_index, methods=["GET"]))

    app = Starlette(routes=routes, lifespan=lifespan)
    app.add_middleware(_OriginCORSMiddleware, allow_origins=state.allow_origins)
    return app


def run_serve(
    *,
    model_path: Path | None = None,
    host: str = "127.0.0.1",
    port: int = 8765,
    strict_port: bool = False,
    watch_model: bool = True,
    watch_parent: int | None = None,
    idle_timeout_minutes: float | None = None,
    allow_origins: list[str] | None = None,
    workspace_dir: Path | None = None,
) -> None:
    """Acquire `.offshape/server.lock`, initialize session, run initial build if present, and serve."""
    ws = Workspace.from_path(workspace_dir)
    ws.ensure_dirs()

    resolved_model: Path | None = None
    if model_path is not None:
        p = Path(model_path)
        resolved_model = p if p.is_absolute() else (ws.root / p).resolve()
    else:
        default_m = ws.root / "model.py"
        resolved_model = default_m.resolve()

    with ws.acquire_server_lock():
        bound_port = _find_available_port(host, port, strict=strict_port)
        token = secrets.token_urlsafe(32)

        local_url = f"http://{host}:{bound_port}/#token={token}"
        sock_path = ws.default_socket_path

        ws.write_session(
            {
                "pid": os.getpid(),
                "host": host,
                "port": bound_port,
                "token": token,
                "model_path": str(resolved_model) if resolved_model else "",
                "started_at": utc_now_iso(),
                "local_url": local_url,
                "socket_path": str(sock_path),
            }
        )

        # Start HTTP/WebSocket server immediately so browsers can view live compile stages
        # instead of appearing to hang while large CAD assemblies compile.
        needs_initial_build = bool(resolved_model is not None and resolved_model.is_file())
        if needs_initial_build and resolved_model is not None:
            ws.write_status(
                state="working",
                message=f"Starting CAD compiler for {resolved_model.name}…",
                phase="starting",
                step=0,
                total_steps=5,
                progress=0.05,
                started_at_ms=int(time.time() * 1000),
                model_name=resolved_model.name,
            )
        else:
            ws.write_status(
                state="idle",
                message="No model.py yet — copy a prompt to your AI assistant to create one",
            )

        state = BridgeState(
            workspace=ws,
            token=token,
            model_path=resolved_model,
            allow_origins=list(allow_origins or []),
            static_dir=find_static_dir(),
            watch_model=watch_model,
            watch_parent=watch_parent,
            idle_timeout_minutes=idle_timeout_minutes,
            initial_build_on_start=needs_initial_build,
            socket_path=sock_path,
        )

        print(f"Offshape server listening on http://{host}:{bound_port}", flush=True)
        print(f"  Local UI:        {local_url}", flush=True)
        print(f"  IPC socket:      {sock_path}  (use `offshape fetch <command>`)", flush=True)
        if needs_initial_build and resolved_model is not None:
            print(f"  Initial build:   Compiling {resolved_model.name} in background…", flush=True)

        app = create_app(state)
        config = uvicorn.Config(
            app,
            host=host,
            port=bound_port,
            log_level="warning",
            access_log=False,
        )
        server = uvicorn.Server(config)
        state.uvicorn_server = server
        server.run()
