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


def test_m3_serve_security_commit_wait_and_hot_reload(tmp_path: Path) -> None:
    """Verify Origin/Token rejection, initial sync, Pin+Dimension+Sketch commit -> wait wakeup, and watch-model."""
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

        # Check LNA CORS headers on HTTP
        resp = httpx.options(
            f"http://127.0.0.1:{port}/api/health",
            headers={"Origin": "https://example.github.io"},
            timeout=2.0,
        )
        assert resp.status_code == 204
        assert resp.headers.get("access-control-allow-private-network") == "true"
        assert resp.headers.get("access-control-allow-origin") == "https://example.github.io"

        # Disallowed origin on HTTP must be 403
        bad_http = httpx.get(
            f"http://127.0.0.1:{port}/api/health",
            headers={"Origin": "https://evil.example.com"},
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

        # Start `offshape wait --after 0` in background to verify instant wakeup on WS commit
        wait_proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "offshape.cli",
                "wait",
                "--after",
                "0",
                "--timeout",
                "10",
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
                origin="https://offshape.github.io",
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

                # Send a multi-modal commit (Pin + Dimension + Sketch 2D + overview PNG)
                commit_msg = {
                    "type": "commit",
                    "scene_rev": 1,
                    "global_prompt": "Enlarge plate to 65x35x14 and open hole to Ø8",
                    "overview_png_base64": _make_sample_png_data_uri((30, 120, 220)),
                    "annotations": [
                        {
                            "id": 1,
                            "type": "pin",
                            "entity_id": "plate:Face_6",
                            "pick_xyz_mm": [0.0, 0.0, 6.0],
                            "brep_info": {"surface_type": "CYLINDER", "diameter_mm": 6.0},
                            "comment": "Change hole to Ø8.0 mm",
                        },
                        {
                            "id": 2,
                            "type": "dimension",
                            "entity_a": "plate:Face_0",
                            "entity_b": "plate:Face_1",
                            "current_mm": 50.0,
                            "comment": "Increase width to 65 mm",
                        },
                        {
                            "id": 3,
                            "type": "sketch",
                            "comment": "Add chamfer around perimeter",
                            "sketch_png_base64": _make_sample_png_data_uri((220, 40, 40)),
                        },
                    ],
                }
                await sock.send(json.dumps(commit_msg))

                # Receive commit_ack (possibly interleaved with status broadcast)
                ack = None
                for _ in range(4):
                    frame = json.loads(await asyncio.wait_for(sock.recv(), timeout=5.0))
                    if frame["type"] == "commit_ack":
                        ack = frame
                        break
                assert ack is not None
                assert ack["seq"] == 1
                assert "overview.png" in ack["saved_files"]
                assert "sketch_01.png" in ack["saved_files"]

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

        try:
            asyncio.run(_ws_scenario())
            wait_stdout, wait_stderr = wait_proc.communicate(timeout=5.0)
            assert wait_proc.returncode == 0, f"wait failed: {wait_stderr}"
            waited_commit = json.loads(wait_stdout)
            assert waited_commit["seq"] == 1
            assert len(waited_commit["annotations"]) == 3
            assert waited_commit["overview_file"] == "overview.png"

            seq1 = ws.commit_dir(1)
            assert (seq1 / "overview.png").read_bytes().startswith(b"\x89PNG")
            assert (seq1 / "sketch_01.png").read_bytes().startswith(b"\x89PNG")
        finally:
            if wait_proc.poll() is None:
                wait_proc.kill()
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
