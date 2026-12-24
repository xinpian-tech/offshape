"""Milestone 3 (M3) integration tests: `offshape serve` WebSocket, security, commit queue & watchdog."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
import websockets
from PIL import Image

from offshape.workspace import Workspace

SIMPLE_MODEL = """\
import build123d as bd


def build():
    with bd.BuildPart() as bp:
        bd.Box(50, 30, 12)
        with bd.Locations(bp.faces().sort_by(bd.Axis.Z)[-1]):
            bd.Hole(radius=3.0)
    part = bp.part
    part.label = "plate"
    return {"plate": part}
"""

UPDATED_MODEL = """\
import build123d as bd


def build():
    with bd.BuildPart() as bp:
        bd.Box(65, 35, 14)
        with bd.Locations(bp.faces().sort_by(bd.Axis.Z)[-1]):
            bd.Hole(radius=4.0)
    part = bp.part
    part.label = "plate"
    return {"plate": part}
"""


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _make_sample_png_data_uri(color: tuple[int, int, int] = (220, 40, 40)) -> str:
    img = Image.new("RGB", (32, 24), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{b64}"


def _wait_for_session_and_health(ws: Workspace, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        sess = ws.read_session()
        if sess and sess.get("port") and sess.get("token"):
            try:
                r = httpx.get(f"http://127.0.0.1:{sess['port']}/api/health", timeout=0.5)
                if r.status_code == 200 and r.json().get("ok"):
                    return sess
            except Exception:
                pass
        time.sleep(0.1)
    raise TimeoutError("Timed out waiting for offshape serve to become healthy")


def test_m3_serve_security_snapshots_and_hot_reload(tmp_path: Path) -> None:
    """Verify Origin/Token rejection, initial sync, snapshot saving, and --watch-model hot reload."""
    model = tmp_path / "model.py"
    model.write_text(SIMPLE_MODEL, encoding="utf-8")
    port = _free_port()
    ws = Workspace.from_path(tmp_path)

    server_proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "offshape.cli",
            "serve",
            str(model),
            "--port",
            str(port),
            "--strict-port",
            "--workspace",
            str(tmp_path),
        ],
        cwd=str(tmp_path),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    try:
        sess = _wait_for_session_and_health(ws)
        token = sess["token"]
        actual_port = sess["port"]
        assert actual_port == port

        local_origin = f"http://127.0.0.1:{port}"
        # Check localhost CORS preflight headers on HTTP
        resp = httpx.options(
            f"http://127.0.0.1:{port}/api/health",
            headers={"Origin": local_origin},
            timeout=2.0,
        )
        assert resp.status_code == 204
        assert resp.headers.get("access-control-allow-origin") == local_origin
        assert "github_pages_url" not in sess

        # Disallowed external origins (including github.io) must be 403
        for forbidden_origin in ("https://evil.example.com", "https://offshape.github.io"):
            bad_http = httpx.get(
                f"http://127.0.0.1:{port}/api/health",
                headers={"Origin": forbidden_origin},
                timeout=2.0,
            )
            assert bad_http.status_code == 403

        # Single-instance server.lock must prevent a second serve in the same workspace
        dup_proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "offshape.cli",
                "serve",
                str(model),
                "--port",
                str(_free_port()),
                "--workspace",
                str(tmp_path),
            ],
            cwd=str(tmp_path),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=5.0,
        )
        assert dup_proc.returncode != 0

        # Save overview + sketch snapshots via authenticated POST /api/snapshots
        unauth = httpx.post(
            f"http://127.0.0.1:{port}/api/snapshots",
            json={"overview_png_base64": _make_sample_png_data_uri((30, 120, 220))},
            timeout=3.0,
        )
        assert unauth.status_code == 401

        snap_resp = httpx.post(
            f"http://127.0.0.1:{port}/api/snapshots?token={token}",
            headers={"Origin": local_origin},
            json={
                "overview_png_base64": _make_sample_png_data_uri((30, 120, 220)),
                "sketches": [
                    {"id": 3, "png_base64": _make_sample_png_data_uri((220, 40, 40))},
                ],
            },
            timeout=5.0,
        )
        assert snap_resp.status_code == 200
        snap_body = snap_resp.json()
        assert Path(snap_body["overview_path"]).read_bytes().startswith(b"\x89PNG")
        assert Path(snap_body["sketch_paths"]["3"]).read_bytes().startswith(b"\x89PNG")

        async def _ws_scenario() -> None:
            # 1a. Reject invalid token
            with pytest.raises(Exception):
                async with websockets.connect(
                    f"ws://127.0.0.1:{port}/ws/ui?token=wrong-token",
                    origin="http://127.0.0.1:8765",
                ) as sock:
                    await sock.recv()

            # 1b. Reject forbidden Origin even with valid token
            with pytest.raises(Exception):
                async with websockets.connect(
                    f"ws://127.0.0.1:{port}/ws/ui?token={token}",
                    origin="https://malicious.attacker.org",
                ) as sock:
                    await sock.recv()

            # 2. Valid connection receives hello + scene + views.svg
            async with websockets.connect(
                f"ws://127.0.0.1:{port}/ws/ui?token={token}",
                origin=local_origin,
            ) as sock:
                hello = json.loads(await asyncio.wait_for(sock.recv(), timeout=5.0))
                assert hello["type"] == "hello"
                assert hello["latest_rev"] == 1

                scene_msg = json.loads(await asyncio.wait_for(sock.recv(), timeout=5.0))
                assert scene_msg["type"] == "scene"
                assert scene_msg["rev"] == 1
                assert scene_msg["scene"] is not None
                assert "<svg" in scene_msg["views_svg"]
                assert len(scene_msg["topology"]) > 0

                # 3. Verify --watch-model auto-rebuilds when model.py is edited and pushes rev 2
                model.write_text(UPDATED_MODEL, encoding="utf-8")
                pushed_rev2 = None
                deadline = time.monotonic() + 12.0
                while time.monotonic() < deadline:
                    frame = json.loads(await asyncio.wait_for(sock.recv(), timeout=12.0))
                    if frame.get("type") == "scene" and frame.get("rev", 0) >= 2:
                        pushed_rev2 = frame
                        break
                assert pushed_rev2 is not None
                assert pushed_rev2["rev"] == 2
                assert pushed_rev2["report"]["valid"] is True

        asyncio.run(_ws_scenario())
    finally:
        server_proc.terminate()
        try:
            server_proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            server_proc.kill()


def test_m3_watch_parent_exits_cleanly_and_releases_lock(tmp_path: Path) -> None:
    """When the `--watch-parent` PID exits, `offshape serve` must exit within 2s and release lock."""
    ws = Workspace.from_path(tmp_path)
    port = _free_port()

    # Spawn a dummy parent process to watch
    dummy_parent = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    server_proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "offshape.cli",
            "serve",
            "--port",
            str(port),
            "--strict-port",
            "--no-watch-model",
            "--watch-parent",
            str(dummy_parent.pid),
            "--workspace",
            str(tmp_path),
        ],
        cwd=str(tmp_path),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    try:
        _wait_for_session_and_health(ws)

        # Terminate dummy parent and measure exit time of `offshape serve`
        t0 = time.monotonic()
        dummy_parent.terminate()
        dummy_parent.wait(timeout=2.0)

        rc = server_proc.wait(timeout=2.5)
        elapsed = time.monotonic() - t0
        assert rc == 0, f"Expected clean exit 0, got {rc}"
        assert elapsed < 2.0, f"Expected serve to exit within 2.0s after parent death, took {elapsed:.2f}s"

        # Verify server.lock is released and can be acquired immediately
        with ws.acquire_server_lock():
            pass
    finally:
        if dummy_parent.poll() is None:
            dummy_parent.kill()
        if server_proc.poll() is None:
            server_proc.kill()


def test_m3_serve_streams_initial_compile_progress_without_hanging_http(tmp_path: Path) -> None:
    """`offshape serve` must listen immediately during a slow initial build and stream stage progress."""
    slow_model = tmp_path / "slow.py"
    slow_model.write_text(
        "import time\nimport build123d as bd\n"
        "def build():\n"
        "    time.sleep(1.8)\n"
        "    p = bd.Box(20, 20, 10)\n"
        "    p.label = 'block'\n"
        "    return {'block': p}\n",
        encoding="utf-8",
    )
    port = _free_port()
    ws = Workspace.from_path(tmp_path)

    server_proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "offshape.cli",
            "serve",
            str(slow_model),
            "--port",
            str(port),
            "--strict-port",
            "--no-watch-model",
            "--workspace",
            str(tmp_path),
        ],
        cwd=str(tmp_path),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    try:
        # HTTP listener & session.json must come up BEFORE the 1.8s compile finishes
        sess = None
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            s = ws.read_session()
            if s and s.get("token"):
                try:
                    r = httpx.get(f"http://127.0.0.1:{port}/api/health", timeout=0.4)
                    if r.status_code in (200, 503):
                        sess = s
                        break
                except Exception:
                    pass
            time.sleep(0.05)
        assert sess is not None

        token = sess["token"]
        observed_working = False

        async def _watch_compile() -> None:
            nonlocal observed_working
            async with websockets.connect(
                f"ws://127.0.0.1:{port}/ws/ui?token={token}",
                origin=f"http://127.0.0.1:{port}",
            ) as sock:
                hello = json.loads(await asyncio.wait_for(sock.recv(), timeout=5.0))
                assert hello["type"] == "hello"
                if hello.get("status", {}).get("state") == "working":
                    observed_working = True
                    assert hello["status"].get("total_steps") == 5
                    assert isinstance(hello["status"].get("started_at_ms"), int)

                end = time.monotonic() + 15.0
                while time.monotonic() < end:
                    frame = json.loads(await asyncio.wait_for(sock.recv(), timeout=10.0))
                    if frame.get("type") == "status" and frame.get("status", {}).get("state") == "working":
                        observed_working = True
                    if frame.get("type") == "scene" and frame.get("rev", 0) >= 1:
                        assert frame["scene"] is not None
                        break

        asyncio.run(_watch_compile())
        assert observed_working, "Expected live working compile status over WebSocket during slow build"
        final_health = _wait_for_session_and_health(ws)
        assert final_health["port"] == port
    finally:
        server_proc.terminate()
        try:
            server_proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            server_proc.kill()
