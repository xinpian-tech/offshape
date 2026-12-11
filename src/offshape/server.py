"""Lightweight Offshape bridge server: static web host + authenticated WebSocket + file-queue watchers.

Intentionally avoids importing OpenCASCADE / build123d so the resident server stays ~35MB
and all CAD rebuilds happen in isolated `offshape build` subprocesses.
"""

from __future__ import annotations

import asyncio
import base64
from contextlib import asynccontextmanager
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

from .workspace import Workspace, atomic_write_bytes, atomic_write_json, utc_now_iso

DEFAULT_ALLOWED_ORIGIN_PATTERNS = (
    "http://127.0.0.1",
    "http://127.0.0.1:*",
    "http://localhost",
    "http://localhost:*",
    "http://[::1]",
    "http://[::1]:*",
    "https://*.github.io",
)


def is_origin_allowed(origin: str | None, extra_patterns: list[str] | tuple[str, ...] = ()) -> bool:
    """Validate browser Origin header against localhost, *.github.io, and user allowlist."""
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
        # Process exists, owned by another user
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

    if rev <= 0:
        return {
            "type": "scene",
            "rev": 0,
            "revs": revs,
            "scene": None,
            "topology": {},
            "views_svg": "",
            "report": None,
        }

    rdir = ws.rev_dir(rev)
    scene_path = rdir / "scene.json"
    topo_path = rdir / "topology.json"
    svg_path = rdir / "views.svg"
    report_path = rdir / "report.json"

    if not scene_path.is_file() or not report_path.is_file():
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


def _persist_commit(ws: Workspace, msg: dict[str, Any]) -> dict[str, Any]:
    """Atomically write a user commit (overview.png, sketch_NN.png, commit.json) to `.offshape/commits/`."""
    ws.ensure_dirs()
    seq = ws.next_commit_seq()
    seq_dir = ws.commit_dir(seq)
    seq_dir.mkdir(parents=True, exist_ok=True)

    saved_files: list[str] = []

    overview_b64 = msg.get("overview_png_base64")
    overview_file: str | None = None
    if isinstance(overview_b64, str) and overview_b64.strip():
        overview_bytes = _decode_base64_image(overview_b64)
        overview_path = seq_dir / "overview.png"
        atomic_write_bytes(overview_path, overview_bytes)
        overview_file = "overview.png"
        saved_files.append(overview_file)

    annotations_in = msg.get("annotations") or []
    annotations_out: list[dict[str, Any]] = []
    sketch_counter = 0

    for idx, raw_ann in enumerate(annotations_in, start=1):
        ann = dict(raw_ann)
        ann.setdefault("id", idx)
        # Support embedded sketch PNG directly on sketch annotations
        sketch_b64 = ann.pop("sketch_png_base64", None) or ann.pop("png_base64", None)
        if isinstance(sketch_b64, str) and sketch_b64.strip():
            sketch_counter += 1
            fname = f"sketch_{sketch_counter:02d}.png"
            atomic_write_bytes(seq_dir / fname, _decode_base64_image(sketch_b64))
            ann["sketch_file"] = fname
            saved_files.append(fname)
        annotations_out.append(ann)

    # Also support separate `sketches` array if provided by client
    for sk in msg.get("sketches") or []:
        b64 = sk.get("png_base64") or sk.get("data_url")
        if isinstance(b64, str) and b64.strip():
            sketch_counter += 1
            fname = f"sketch_{sketch_counter:02d}.png"
            atomic_write_bytes(seq_dir / fname, _decode_base64_image(b64))
            saved_files.append(fname)

    latest = ws.read_latest_scene() or {}
    scene_rev = msg.get("scene_rev", latest.get("rev", 0))

    commit_record = {
        "seq": seq,
        "scene_rev": scene_rev,
        "created_at": utc_now_iso(),
        "global_prompt": str(msg.get("global_prompt") or "").strip(),
        "annotations": annotations_out,
        "overview_file": overview_file,
        "saved_files": saved_files,
        "camera": msg.get("camera"),
    }

    # Write commit.json LAST via atomic rename so `offshape wait` sees all PNGs already on disk
    atomic_write_json(seq_dir / "commit.json", commit_record)
    saved_files.append("commit.json")

    ws.write_status(
        state="working",
        seq=seq,
        message=f"Commit #{seq} submitted — waiting for Agent response...",
    )
    return {
        "seq": seq,
        "commit_dir": str(seq_dir),
        "saved_files": saved_files,
    }


class _LNACORSMiddleware(BaseHTTPMiddleware):
    """Add Chromium Local Network Access (LNA) & origin-checked CORS headers."""

    def __init__(self, app: Any, allow_origins: list[str]) -> None:
        super().__init__(app)
        self.allow_origins = allow_origins

    async def dispatch(self, request: Request, call_next: Any) -> Response:
        origin = request.headers.get("origin")
        origin_ok = is_origin_allowed(origin, self.allow_origins)

        if request.method == "OPTIONS":
            if not origin_ok:
                return PlainTextResponse("Forbidden origin", status_code=403)
            resp = Response(status_code=204)
        else:
            if origin and not origin_ok:
                return PlainTextResponse("Forbidden origin", status_code=403)
            resp = await call_next(request)

        resp.headers["Access-Control-Allow-Private-Network"] = "true"
        if origin and origin_ok:
            resp.headers["Access-Control-Allow-Origin"] = origin
            resp.headers["Vary"] = "Origin"
            resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
            resp.headers["Access-Control-Allow-Headers"] = "*"
        return resp


class BridgeState:
    """Shared runtime state for the lightweight bridge server."""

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
    ) -> None:
        self.workspace = workspace
        self.token = token
        self.model_path = model_path
        self.allow_origins = allow_origins
        self.static_dir = static_dir
        self.watch_model = watch_model
        self.watch_parent = watch_parent
        self.idle_timeout_seconds = (
            idle_timeout_minutes * 60.0 if idle_timeout_minutes is not None else None
        )
        self.clients: set[WebSocket] = set()
        self.last_activity = time.monotonic()
        self.build_lock = asyncio.Lock()
        self.uvicorn_server: uvicorn.Server | None = None
        self._last_scene_sig: str | None = None
        self._last_status_sig: str | None = None

    def touch(self) -> None:
        self.last_activity = time.monotonic()

    def verify_token(self, candidate: str | None) -> bool:
        if not candidate:
            return False
        return hmac.compare_digest(candidate, self.token)

    async def broadcast(self, message: dict[str, Any]) -> None:
        if not self.clients:
            return
        text = json.dumps(message, ensure_ascii=False)
        dead: list[WebSocket] = []
        for ws in list(self.clients):
            try:
                await ws.send_text(text)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)

    async def run_build_subprocess(self) -> int:
        """Invoke `offshape build` in a fresh subprocess so OCCT never resides in the server."""
        if self.model_path is None or not self.model_path.is_file():
            return 0
        async with self.build_lock:
            self.touch()
            self.workspace.write_status(
                state="working",
                message=f"Building {self.model_path.name}...",
            )
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "offshape.cli",
                "build",
                str(self.model_path),
                "--workspace",
                str(self.workspace.root),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            await proc.communicate()
            return proc.returncode or 0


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
    if state.static_dir and (state.static_dir / "index.html").is_file():
        # Reuse pure-Python static inliner from exporter without importing build123d
        import re

        html = (state.static_dir / "index.html").read_text(encoding="utf-8")

        def _rep_css(m: re.Match[str]) -> str:
            p = state.static_dir / m.group(1).lstrip("./")  # type: ignore[operator]
            if p.is_file():
                css = p.read_text(encoding="utf-8").replace("</style>", "<\\/style>")
                return f"<style>\n{css}\n</style>"
            return m.group(0)

        def _rep_js(m: re.Match[str]) -> str:
            p = state.static_dir / m.group(1).lstrip("./")  # type: ignore[operator]
            if p.is_file():
                js = p.read_text(encoding="utf-8").replace("</script>", "<\\/script>")
                return f'<script type="module">\n{js}\n</script>'
            return m.group(0)

        html = re.sub(
            r'<link[^>]+rel=["\']stylesheet["\'][^>]+href=["\']([^"\']+)["\'][^>]*/?>',
            _rep_css,
            html,
        )
        html = re.sub(
            r'<script[^>]+src=["\']([^"\']+)["\'][^>]*></script>',
            _rep_js,
            html,
        )
        safe_json = json.dumps(offline_payload, ensure_ascii=False).replace("</", "<\\/")
        boot = f"<script>window.__OFFSHAPE_OFFLINE_DATA__ = {safe_json};</script>\n"
        return html.replace("</head>", boot + "</head>", 1) if "</head>" in html else boot + html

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
        return JSONResponse(
            {
                "ok": True,
                "pid": os.getpid(),
                "latest_rev": latest.get("rev", 0),
                "latest_commit_seq": state.workspace.latest_commit_seq(),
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
                raw_first = await asyncio.wait_for(websocket.receive_text(), timeout=5.0)
                first_msg = json.loads(raw_first)
            except Exception:
                await websocket.close(code=4401, reason="Missing auth handshake")
                return
            if not isinstance(first_msg, dict) or first_msg.get("type") != "auth" or not state.verify_token(first_msg.get("token")):
                await websocket.close(code=4401, reason="Invalid token")
                return

        state.clients.add(websocket)
        state.touch()
        try:
            session = state.workspace.read_session() or {}
            safe_session = {k: v for k, v in session.items() if k != "token"}
            latest_bundle = _load_scene_bundle(state.workspace)
            status = state.workspace.read_status() or {
                "state": "idle",
                "seq": state.workspace.latest_commit_seq(),
                "message": "Ready",
                "updated_at": utc_now_iso(),
            }
            await websocket.send_text(
                json.dumps(
                    {
                        "type": "hello",
                        "session": safe_session,
                        "revs": latest_bundle["revs"],
                        "latest_rev": latest_bundle["rev"],
                        "latest_commit_seq": state.workspace.latest_commit_seq(),
                        "status": status,
                    },
                    ensure_ascii=False,
                )
            )
            await websocket.send_text(json.dumps(latest_bundle, ensure_ascii=False))

            while True:
                raw_text = await websocket.receive_text()
                state.touch()
                try:
                    msg = json.loads(raw_text)
                except json.JSONDecodeError:
                    await websocket.send_text(
                        json.dumps({"type": "error", "message": "Invalid JSON message"})
                    )
                    continue

                mtype = msg.get("type")
                if mtype == "ping":
                    await websocket.send_text(json.dumps({"type": "pong"}))
                elif mtype == "load_rev":
                    req_rev = msg.get("rev")
                    rev_int = int(req_rev) if isinstance(req_rev, int) else None
                    bundle = _load_scene_bundle(state.workspace, rev=rev_int)
                    await websocket.send_text(json.dumps(bundle, ensure_ascii=False))
                elif mtype == "commit":
                    try:
                        ack = await asyncio.to_thread(_persist_commit, state.workspace, msg)
                        await websocket.send_text(
                            json.dumps({"type": "commit_ack", **ack}, ensure_ascii=False)
                        )
                        status_now = state.workspace.read_status()
                        if status_now:
                            await state.broadcast({"type": "status", "status": status_now})
                    except Exception as exc:
                        await websocket.send_text(
                            json.dumps(
                                {"type": "error", "message": f"Commit failed: {exc}"},
                                ensure_ascii=False,
                            )
                        )
                else:
                    await websocket.send_text(
                        json.dumps({"type": "error", "message": f"Unknown message type: {mtype}"})
                    )
        except WebSocketDisconnect:
            pass
        finally:
            state.clients.discard(websocket)

    async def _watch_offshape_dir() -> None:
        ws = state.workspace
        ws.ensure_dirs()
        async for _changes in awatch(
            ws.dir,
            debounce=50,
            step=50,
            rust_timeout=200,
            stop_event=stop_event,
        ):
            # Check latest.json updates
            if ws.latest_scene_file.is_file():
                try:
                    raw_latest = ws.latest_scene_file.read_text(encoding="utf-8")
                    if raw_latest != state._last_scene_sig:
                        state._last_scene_sig = raw_latest
                        state.touch()
                        bundle = _load_scene_bundle(ws)
                        await state.broadcast(bundle)
                except Exception:
                    pass

            # Check status.json updates
            if ws.status_file.is_file():
                try:
                    raw_status = ws.status_file.read_text(encoding="utf-8")
                    if raw_status != state._last_status_sig:
                        state._last_status_sig = raw_status
                        state.touch()
                        await state.broadcast({"type": "status", "status": json.loads(raw_status)})
                except Exception:
                    pass

    async def _watch_model_file() -> None:
        if not state.watch_model or state.model_path is None:
            return
        target = state.model_path.resolve()
        parent = target.parent
        parent.mkdir(parents=True, exist_ok=True)
        async for changes in awatch(
            parent,
            debounce=200,
            step=50,
            rust_timeout=250,
            stop_event=stop_event,
        ):
            touched = any(Path(path).resolve() == target for _chg, path in changes)
            if touched and target.is_file():
                await state.run_build_subprocess()

    async def _watch_parent_watchdog() -> None:
        if state.watch_parent is None:
            return
        pid = state.watch_parent
        while not stop_event.is_set():
            if not _is_pid_alive(pid):
                if state.uvicorn_server is not None:
                    state.uvicorn_server.should_exit = True
                stop_event.set()
                return
            await asyncio.sleep(0.4)

    async def _idle_timeout_watchdog() -> None:
        if state.idle_timeout_seconds is None:
            return
        while not stop_event.is_set():
            if (time.monotonic() - state.last_activity) >= state.idle_timeout_seconds:
                if state.uvicorn_server is not None:
                    state.uvicorn_server.should_exit = True
                stop_event.set()
                return
            await asyncio.sleep(1.0)

    @asynccontextmanager
    async def lifespan(_app: Starlette):
        if state.workspace.latest_scene_file.is_file():
            state._last_scene_sig = state.workspace.latest_scene_file.read_text(encoding="utf-8")
        if state.workspace.status_file.is_file():
            state._last_status_sig = state.workspace.status_file.read_text(encoding="utf-8")
        bg_tasks.append(asyncio.create_task(_watch_offshape_dir()))
        if state.watch_model and state.model_path is not None:
            bg_tasks.append(asyncio.create_task(_watch_model_file()))
        if state.watch_parent is not None:
            bg_tasks.append(asyncio.create_task(_watch_parent_watchdog()))
        if state.idle_timeout_seconds is not None:
            bg_tasks.append(asyncio.create_task(_idle_timeout_watchdog()))
        try:
            yield
        finally:
            stop_event.set()
            for task in bg_tasks:
                task.cancel()
            if bg_tasks:
                await asyncio.gather(*bg_tasks, return_exceptions=True)

    routes: list[Any] = [
        Route("/api/health", health_endpoint, methods=["GET"]),
        Route("/api/export/html", export_html_endpoint, methods=["GET"]),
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
    app.add_middleware(_LNACORSMiddleware, allow_origins=state.allow_origins)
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
    github_pages_url: str = "https://offshape.github.io/offshape/",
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

        ws_url = f"ws://{host}:{bound_port}/ws/ui"
        local_url = f"http://{host}:{bound_port}/#token={token}"
        pages_base = github_pages_url.rstrip("/") + "/"
        pages_url = f"{pages_base}#ws={ws_url}&token={token}"

        ws.write_session(
            {
                "pid": os.getpid(),
                "host": host,
                "port": bound_port,
                "token": token,
                "model_path": str(resolved_model) if resolved_model else "",
                "started_at": utc_now_iso(),
                "local_url": local_url,
                "github_pages_url": pages_url,
            }
        )

        # If model exists on disk, run clean subprocess initial build before serving
        if resolved_model is not None and resolved_model.is_file():
            import subprocess

            subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "offshape.cli",
                    "build",
                    str(resolved_model),
                    "--workspace",
                    str(ws.root),
                ],
                check=False,
            )
        else:
            ws.write_status(
                state="idle",
                seq=ws.latest_commit_seq(),
                message="Bootstrap mode (no model.py yet) — describe your part in Global Prompt",
            )

        pkg_static = Path(__file__).resolve().parent / "static"
        dev_dist = Path(__file__).resolve().parent.parent.parent / "web" / "dist"
        if (pkg_static / "index.html").is_file():
            static_dir = pkg_static
        elif (dev_dist / "index.html").is_file():
            static_dir = dev_dist
        else:
            static_dir = None

        state = BridgeState(
            workspace=ws,
            token=token,
            model_path=resolved_model,
            allow_origins=list(allow_origins or []),
            static_dir=static_dir,
            watch_model=watch_model,
            watch_parent=watch_parent,
            idle_timeout_minutes=idle_timeout_minutes,
        )

        print(f"Offshape server listening on http://{host}:{bound_port}", flush=True)
        print(f"  Local UI:        {local_url}", flush=True)
        print(f"  GitHub Pages UI: {pages_url}", flush=True)
        print("  Agent connect:   Run `offshape onboard` in your AI Agent", flush=True)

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
