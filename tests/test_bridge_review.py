import base64
import io
import json
from pathlib import Path

from PIL import Image
from starlette.testclient import TestClient

from offshape.server import BridgeState, create_app
from offshape.workspace import Workspace, atomic_write_json


def review_client(workspace, static_dir=None):
    state = BridgeState(
        workspace=workspace, token="session-key", model_path=None, allow_origins=[],
        static_dir=static_dir, watch_model=False, watch_parent=None, idle_timeout_minutes=None,
    )
    return TestClient(create_app(state))


def test_review_history_with_missing_latest_pointer(tmp_path):
    ws = Workspace.from_path(tmp_path)
    for rev in (2, 5):
        atomic_write_json(ws.rev_dir(rev) / "scene.json", {"version": 3, "instances": []})
        atomic_write_json(ws.rev_dir(rev) / "report.json", {"model_name": f"plate-{rev}.py"})
    ws.write_session({"model_path": "plate.py", "token": "session-key"})
    with review_client(ws) as client, client.websocket_connect("/ws/ui") as sock:
        sock.send_json({"type": "auth", "token": "session-key"})
        hello = sock.receive_json()
        assert hello["session"] == {"model_path": "plate.py"}
        assert hello["revs"] == [2, 5]
        assert sock.receive_json()["report"]["model_name"] == "plate-5.py"
        for rev, expected in [(2, 2), (3, 0), (0, 0)]:
            sock.send_json({"type": "load_rev", "rev": rev})
            scene = sock.receive_json()
            assert scene["rev"] == expected
            assert scene["topology"] == {}
        sock.send_json({"type": "ping"})
        assert sock.receive_json() == {"type": "pong"}


def test_download_offline_revision_with_unicode_model_name(tmp_path):
    ws = Workspace.from_path(tmp_path)
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text(
        '<head><link rel="stylesheet" href="./app.css?v=abc123"></head>'
        '<script type="module" src="./app.js?v=def456"></script>'
    )
    (static / "app.css").write_text("body { color: navy }")
    (static / "app.js").write_text("window.ready = true")
    rev = ws.rev_dir(1)
    atomic_write_json(rev / "report.json", {"model_name": "支架.py"})
    atomic_write_json(rev / "scene.json", {"version": 3})
    (rev / "views.svg").write_text("<svg><title>支架</title></svg>")
    with review_client(ws, static) as client:
        response = client.get("/api/export/html?token=session-key&rev=1")
        assert response.status_code == 200
        assert "attachment" in response.headers["content-disposition"]
        assert "no-store" in response.headers["cache-control"]
        html = response.text
        assert "body { color: navy }" in html and "window.ready = true" in html
        data = json.loads(html.split("__OFFSHAPE_OFFLINE_DATA__ = ")[1].split(";</script>")[0])
        assert data["model_name"] == "支架.py"
        assert data["views_svg"] == "<svg><title>支架</title></svg>"
        assert data["rev"] == 1


def test_empty_workspace_download_and_snapshot_endpoint(tmp_path):
    image = io.BytesIO()
    Image.new("RGB", (24, 16), "navy").save(image, "PNG")
    data_url = "data:image/png;base64," + base64.b64encode(image.getvalue()).decode()

    ws = Workspace.from_path(tmp_path)
    with review_client(ws) as client:
        assert "Offshape Bridge Running" in client.get("/").text
        assert client.get("/api/export/html").status_code == 401
        assert client.post("/api/snapshots", json={}).status_code == 401

        html = client.get("/api/export/html?token=session-key").text
        assert "window.__OFFSHAPE_OFFLINE_DATA__" in html

        snap = client.post(
            "/api/snapshots?token=session-key",
            json={
                "overview_png_base64": data_url,
                "sketches": [{"id": 3, "png_base64": data_url}],
            },
        )
        assert snap.status_code == 200
        body = snap.json()
        assert Path(body["overview_path"]).read_bytes() == image.getvalue()
        assert Path(body["sketch_paths"]["3"]).read_bytes() == image.getvalue()


def test_idle_bridge_exits_and_releases_workspace(tmp_path):
    import subprocess
    import sys

    process = subprocess.run(
        [sys.executable, "-m", "offshape.cli", "serve", "--workspace", str(tmp_path),
         "--no-watch-model", "--idle-timeout", "0.003"],
        capture_output=True, text=True, timeout=8,
    )
    assert process.returncode == 0, process.stderr
    ws = Workspace.from_path(tmp_path)
    assert ws.read_status()["state"] == "idle"
    with ws.acquire_server_lock():
        assert ws.lock_file.is_file()


def test_older_client_receives_an_error_and_can_keep_reviewing(tmp_path):
    ws = Workspace.from_path(tmp_path)
    with review_client(ws) as client, client.websocket_connect("/ws/ui?token=session-key") as sock:
        sock.receive_json()
        sock.receive_json()
        sock.send_json({"type": "save_draft"})
        assert "Unknown message type" in sock.receive_json()["message"]
        bad = client.post(
            "/api/snapshots?token=session-key",
            json={"overview_png_base64": "truncated image"},
        )
        assert bad.status_code == 400
        sock.send_json({"type": "ping"})
        assert sock.receive_json() == {"type": "pong"}
