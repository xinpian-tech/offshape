"""Tests for multi-file hot-reload, build dedup, WS annotation sync, and Unix-socket `offshape fetch`."""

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
import websockets
from PIL import Image
from starlette.testclient import TestClient

from offshape.server import BridgeState, create_app
from offshape.workspace import Workspace

DIMS_V1 = "WIDTH = 40.0\nHOLE_RADIUS = 3.0\n"
DIMS_V2 = "WIDTH = 72.0\nHOLE_RADIUS = 4.5\n"

MULTIFILE_MODEL = """\
import build123d as bd
import dims


def build():
    with bd.BuildPart() as bp:
        bd.Box(dims.WIDTH, 30.0, 10.0)
        with bd.Locations(bp.faces().sort_by(bd.Axis.Z)[-1]):
            bd.Hole(radius=dims.HOLE_RADIUS)
    part = bp.part
    part.label = "plate"
    return {"plate": part}
"""


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _make_png_data_uri(color: tuple[int, int, int] = (40, 120, 220), size: tuple[int, int] = (40, 24)) -> str:
    img = Image.new("RGB", size, color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{b64}"


def _wait_healthy(ws: Workspace, timeout: float = 20.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        sess = ws.read_session()
        if sess and sess.get("port") and sess.get("token"):
            try:
                r = httpx.get(f"http://127.0.0.1:{sess['port']}/api/health", timeout=0.5)
                if r.status_code == 200 and r.json().get("ok"):
                    return sess
            except Exception:  # noqa: BLE001
                pass
        time.sleep(0.1)
    raise TimeoutError("Timed out waiting for offshape serve to become healthy")


def _run_fetch(*args: str, workspace: Path, timeout: float = 30.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "offshape.cli", "fetch", *args, "--workspace", str(workspace)],
        cwd=str(workspace),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
        check=False,
    )


def test_build_dedup_and_if_changed_cli(tmp_path: Path) -> None:
    """`offshape build --if-changed` skips redundant rebuilds when tracked source files are unchanged."""
    (tmp_path / "dims.py").write_text(DIMS_V1, encoding="utf-8")
    model = tmp_path / "model.py"
    model.write_text(MULTIFILE_MODEL, encoding="utf-8")

    p1 = subprocess.run(
        [sys.executable, "-m", "offshape.cli", "build", str(model), "--workspace", str(tmp_path), "--json"],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        check=False,
    )
    assert p1.returncode == 0, p1.stderr
    rep1 = json.loads(p1.stdout)
    assert rep1["rev"] == 1
    assert str((tmp_path / "dims.py").resolve()) in rep1["source_files"]

    p2 = subprocess.run(
        [
            sys.executable,
            "-m",
            "offshape.cli",
            "build",
            str(model),
            "--workspace",
            str(tmp_path),
            "--if-changed",
            "--json",
        ],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        check=False,
    )
    assert p2.returncode == 0, p2.stderr
    assert json.loads(p2.stdout)["rev"] == 1

    (tmp_path / "dims.py").write_text(DIMS_V2, encoding="utf-8")
    p3 = subprocess.run(
        [
            sys.executable,
            "-m",
            "offshape.cli",
            "build",
            str(model),
            "--workspace",
            str(tmp_path),
            "--if-changed",
            "--json",
        ],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        check=False,
    )
    assert p3.returncode == 0, p3.stderr
    rep3 = json.loads(p3.stdout)
    assert rep3["rev"] == 2
    assert abs(rep3["parts"][0]["bbox_mm"]["size"][0] - 72.0) < 0.05


def test_ws_annotations_sync_across_tabs_reload_and_socket_lifecycle(tmp_path: Path) -> None:
    """Browser annotations persist in `.offshape/annotations.json`, sync across tabs, hydrate on reload, and socket cleans up."""
    ws = Workspace.from_path(tmp_path)
    state = BridgeState(
        workspace=ws,
        token="secret-tok",
        model_path=None,
        allow_origins=[],
        static_dir=None,
        watch_model=False,
        watch_parent=None,
        idle_timeout_minutes=None,
    )
    app = create_app(state)

    with TestClient(app) as client:
        assert state.socket_path.exists()
        # Verify /mcp route no longer exists
        assert client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 404

        with client.websocket_connect("/ws/ui?token=secret-tok") as tab1, client.websocket_connect(
            "/ws/ui?token=secret-tok"
        ) as tab2:
            h1 = tab1.receive_json()
            tab1.receive_json()
            h2 = tab2.receive_json()
            tab2.receive_json()
            assert h1["annotations_state"]["annotations"] == []
            assert h2["annotations_state"]["version"] == 0

            tab1.send_json({
                "type": "annotations_update",
                "next_id": 2,
                "global_prompt": "Make the plate 72 mm wide",
                "annotations": [
                    {
                        "id": 1,
                        "type": "pin",
                        "entity_id": "plate:Face_0",
                        "pick_xyz_mm": [10.0, 0.0, 5.0],
                        "comment": "Increase hole diameter to 9 mm",
                    }
                ],
            })
            sync_msg = tab2.receive_json()
            assert sync_msg["type"] == "annotations_sync"
            assert sync_msg["origin"] == "browser"
            assert sync_msg["state"]["version"] == 1
            assert sync_msg["state"]["global_prompt"] == "Make the plate 72 mm wide"

        with client.websocket_connect("/ws/ui?token=secret-tok") as tab3:
            h3 = tab3.receive_json()
            tab3.receive_json()
            assert h3["annotations_state"]["version"] == 1
            assert h3["annotations_state"]["annotations"][0]["comment"] == "Increase hole diameter to 9 mm"

    assert not state.socket_path.exists()


def test_deep_workspace_socket_path_fallback(tmp_path: Path) -> None:
    """Deep workspace paths automatically fall back to a short runtime Unix socket path."""
    deep = tmp_path / ("very_long_directory_segment_" * 5) / "project"
    deep.mkdir(parents=True)
    ws = Workspace.from_path(deep)
    sock_path = ws.default_socket_path
    assert len(str(sock_path).encode("utf-8")) <= 96
    assert sock_path != ws.dir / "s.sock"


def test_multifile_hot_reload_and_full_fetch_review_loop(tmp_path: Path) -> None:
    """End-to-end test: multi-file hot reload + `offshape fetch` (state, annotations, --wait, status, build, topology, resolve)."""
    dims_file = tmp_path / "dims.py"
    model_file = tmp_path / "model.py"
    dims_file.write_text(DIMS_V1, encoding="utf-8")
    model_file.write_text(MULTIFILE_MODEL, encoding="utf-8")

    port = _free_port()
    ws = Workspace.from_path(tmp_path)

    server_proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "offshape.cli",
            "serve",
            str(model_file),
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
        sess = _wait_healthy(ws)
        token = sess["token"]
        sock_path = Path(sess["socket_path"])
        assert sock_path.exists()
        assert "mcp_url" not in sess

        # 1. `offshape fetch state`
        st_proc = _run_fetch("state", workspace=tmp_path)
        assert st_proc.returncode == 0, st_proc.stderr
        st_data = json.loads(st_proc.stdout)
        assert st_data["latest_rev"] == 1
        assert st_data["pending_annotation_count"] == 0
        assert st_data["socket_path"] == str(sock_path)

        # 2. Simulate live browser + `offshape fetch` loop
        async def _run_loop() -> None:
            overview_uri = _make_png_data_uri((30, 100, 220), (64, 48))
            sketch_uri = _make_png_data_uri((220, 40, 40), (64, 48))

            async with websockets.connect(
                f"ws://127.0.0.1:{port}/ws/ui?token={token}",
                origin=f"http://127.0.0.1:{port}",
            ) as sock:
                hello = json.loads(await asyncio.wait_for(sock.recv(), timeout=5.0))
                assert hello["type"] == "hello"
                assert hello["latest_rev"] == 1
                scene1 = json.loads(await asyncio.wait_for(sock.recv(), timeout=5.0))
                assert scene1["rev"] == 1

                # Start `offshape fetch annotations --wait` BEFORE human annotates
                wait_task = asyncio.create_task(
                    asyncio.to_thread(
                        _run_fetch,
                        "annotations",
                        "--wait",
                        "--after-version",
                        "0",
                        "--timeout",
                        "10",
                        "--no-overview",
                        workspace=tmp_path,
                    )
                )
                await asyncio.sleep(0.15)

                # Human adds Pin #1 and Sketch #2 + global prompt
                await sock.send(
                    json.dumps({
                        "type": "annotations_update",
                        "next_id": 3,
                        "global_prompt": "Widen plate to 72 mm and enlarge center hole to Ø9 mm",
                        "annotations": [
                            {
                                "id": 1,
                                "type": "pin",
                                "entity_id": "plate:Face_6",
                                "pick_xyz_mm": [3.0, 0.0, 5.0],
                                "comment": "Enlarge hole to Ø9 mm",
                            },
                            {
                                "id": 2,
                                "type": "sketch",
                                "source_view": "3d",
                                "comment": "Extend width symmetrically",
                                "sketch_png_base64": sketch_uri,
                            },
                        ],
                    })
                )

                wait_proc = await wait_task
                assert wait_proc.returncode == 0, wait_proc.stderr
                waited_data = json.loads(wait_proc.stdout)
                assert waited_data["version"] >= 1
                assert len(waited_data["annotations"]) == 2

                # Listen to browser events & answer capture_overview requests
                received_events: list[dict] = []

                async def _browser_listener() -> None:
                    while True:
                        raw = await sock.recv()
                        msg = json.loads(raw)
                        received_events.append(msg)
                        if msg.get("type") == "capture_overview":
                            await sock.send(
                                json.dumps({
                                    "type": "capture_overview_result",
                                    "req_id": msg["req_id"],
                                    "overview_png_base64": overview_uri,
                                })
                            )

                listener = asyncio.create_task(_browser_listener())
                try:
                    # 2a. `offshape fetch annotations` triggers live overview capture & saves PNGs
                    ann_proc = await asyncio.to_thread(_run_fetch, "annotations", workspace=tmp_path)
                    assert ann_proc.returncode == 0, ann_proc.stderr
                    pulled = json.loads(ann_proc.stdout)
                    pulled_version = pulled["version"]
                    assert len(pulled["annotations"]) == 2
                    assert "sketch_png_base64" not in pulled["annotations"][1]
                    assert Path(pulled["overview_path"]).read_bytes().startswith(b"\x89PNG")
                    assert Path(pulled["annotations"][1]["sketch_path"]).read_bytes().startswith(b"\x89PNG")

                    # Markdown output format works cleanly too
                    md_proc = await asyncio.to_thread(
                        _run_fetch, "annotations", "--format", "md", "--no-overview", "--no-snapshots", workspace=tmp_path
                    )
                    assert md_proc.returncode == 0, md_proc.stderr
                    assert "Enlarge hole to Ø9 mm" in md_proc.stdout
                    assert "Widen plate to 72 mm" in md_proc.stdout

                    # 2b. Human adds Pin #3 while agent is working
                    await sock.send(
                        json.dumps({
                            "type": "annotations_update",
                            "next_id": 4,
                            "global_prompt": pulled["global_prompt"],
                            "annotations": [
                                *ws.read_annotations()["annotations"],
                                {
                                    "id": 3,
                                    "type": "pin",
                                    "entity_id": "plate:Face_0",
                                    "pick_xyz_mm": [0.0, 15.0, 5.0],
                                    "comment": "Later: add corner fillets",
                                },
                            ],
                        })
                    )
                    await asyncio.sleep(0.15)

                    # 2c. Agent sets live UI status banner
                    status_proc = await asyncio.to_thread(
                        _run_fetch, "status", "Agent updating dims.py…", "--state", "working", workspace=tmp_path
                    )
                    assert status_proc.returncode == 0, status_proc.stderr

                    # 2d. Agent edits imported helper `dims.py` -> multi-file hot reload builds rev 2
                    dims_file.write_text(DIMS_V2, encoding="utf-8")

                    deadline = time.monotonic() + 15.0
                    rev2_scene = None
                    while time.monotonic() < deadline:
                        for ev in received_events:
                            if ev.get("type") == "scene" and ev.get("rev", 0) >= 2:
                                rev2_scene = ev
                                break
                        if rev2_scene is not None:
                            break
                        await asyncio.sleep(0.1)
                    assert rev2_scene is not None, "Multi-file edit to dims.py did not trigger hot reload"
                    assert rev2_scene["rev"] == 2
                    assert abs(rev2_scene["report"]["parts"][0]["bbox_mm"]["size"][0] - 72.0) < 0.05

                    # 2e. `offshape fetch build` deduplicates (skipped_unchanged=True, stays rev 2)
                    bld_proc = await asyncio.to_thread(_run_fetch, "build", workspace=tmp_path)
                    assert bld_proc.returncode == 0, bld_proc.stderr
                    bld_data = json.loads(bld_proc.stdout)
                    assert bld_data["ok"] is True
                    assert bld_data["rev"] == 2
                    assert bld_data["skipped_unchanged"] is True

                    # 2f. `offshape fetch topology` verifies new Ø9.0 mm hole
                    topo_proc = await asyncio.to_thread(
                        _run_fetch,
                        "topology",
                        "--part",
                        "plate",
                        "--kind",
                        "face",
                        "--surface",
                        "CYLINDER",
                        workspace=tmp_path,
                    )
                    assert topo_proc.returncode == 0, topo_proc.stderr
                    topo_data = json.loads(topo_proc.stdout)
                    assert topo_data["total_matched"] == 1
                    assert abs(topo_data["entries"][0]["diameter_mm"] - 9.0) < 1e-3

                    # 2g. Guard: `--all --expected-version <stale>` fails so Pin #3 isn't wiped
                    conflict_proc = await asyncio.to_thread(
                        _run_fetch,
                        "resolve",
                        "--all",
                        "--expected-version",
                        str(pulled_version),
                        workspace=tmp_path,
                    )
                    assert conflict_proc.returncode != 0
                    assert "version mismatch" in conflict_proc.stderr.lower()

                    # 2h. Resolve only addressed IDs 1,2 -> browser receives annotations_sync preserving Pin #3
                    res_proc = await asyncio.to_thread(
                        _run_fetch,
                        "resolve",
                        "--ids",
                        "1,2",
                        "--summary",
                        "Widened plate to 72 mm and enlarged hole to Ø9 mm",
                        workspace=tmp_path,
                    )
                    assert res_proc.returncode == 0, res_proc.stderr
                    res_data = json.loads(res_proc.stdout)
                    assert res_data["resolved_ids"] == [1, 2]
                    assert res_data["remaining_count"] == 1
                    assert Path(res_data["archive_path"]).is_file()

                    sync_deadline = time.monotonic() + 3.0
                    agent_sync = None
                    while time.monotonic() < sync_deadline:
                        for ev in received_events:
                            if ev.get("type") == "annotations_sync" and ev.get("origin") == "agent":
                                agent_sync = ev
                        if agent_sync is not None:
                            break
                        await asyncio.sleep(0.05)
                    assert agent_sync is not None
                    assert [a["id"] for a in agent_sync["state"]["annotations"]] == [3]
                    assert "72 mm" in agent_sync["resolved_summary"]

                    # 2i. Resolve final Pin #3 + clear global prompt
                    res2_proc = await asyncio.to_thread(
                        _run_fetch, "resolve", "--ids", "3", workspace=tmp_path
                    )
                    assert res2_proc.returncode == 0, res2_proc.stderr
                    res2_data = json.loads(res2_proc.stdout)
                    assert res2_data["remaining_count"] == 0
                    assert res2_data["cleared_prompt"] is True
                    assert ws.read_annotations()["annotations"] == []
                    assert ws.read_annotations()["global_prompt"] == ""
                finally:
                    listener.cancel()
                    try:
                        await listener
                    except asyncio.CancelledError:
                        pass

        asyncio.run(_run_loop())
    finally:
        server_proc.terminate()
        try:
            server_proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            server_proc.kill()


def test_fetch_without_running_server_reports_clear_error(tmp_path: Path) -> None:
    """`offshape fetch state` exits non-zero with a clear message when `offshape serve` is not running."""
    proc = _run_fetch("state", workspace=tmp_path)
    assert proc.returncode == 2
    assert "offshape serve" in proc.stderr
