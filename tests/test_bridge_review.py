import json

from starlette.testclient import TestClient

from offshape.server import BridgeState, create_app
from offshape.workspace import Workspace, atomic_write_json


def review_client(workspace, static_dir=None):
    state = BridgeState(
        workspace=workspace, token="session-key", model_path=None, allow_origins=[],
        static_dir=static_dir, watch_model=False, watch_parent=None, idle_timeout_minutes=None,
    )
    return TestClient(create_app(state))


def receive_commit_ack(sock):
    message = sock.receive_json()
    while message["type"] == "status":
        message = sock.receive_json()
    assert message["type"] == "commit_ack"
    return message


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
        '<head><link rel="stylesheet" href="./app.css"></head>'
        '<script type="module" src="./app.js"></script>'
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
        html = response.text
        assert "body { color: navy }" in html and "window.ready = true" in html
        data = json.loads(html.split("__OFFSHAPE_OFFLINE_DATA__ = ")[1].split(";</script>")[0])
        assert data["model_name"] == "支架.py"
        assert data["views_svg"] == "<svg><title>支架</title></svg>"
        assert data["rev"] == 1


def test_empty_workspace_download_and_prompt_only_review(tmp_path):
    ws = Workspace.from_path(tmp_path)
    with review_client(ws) as client:
        assert "Offshape Bridge Running" in client.get("/").text
        assert client.get("/api/export/html").status_code == 401
        html = client.get("/api/export/html?token=session-key").text
        assert "window.__OFFSHAPE_OFFLINE_DATA__" in html
        with client.websocket_connect("/ws/ui?token=session-key") as sock:
            assert sock.receive_json()["latest_rev"] == 0
            assert sock.receive_json()["scene"] is None
            sock.send_json({"type": "commit", "global_prompt": "Design a spacer for an M4 screw"})
            assert receive_commit_ack(sock)["seq"] == 1
            commit = ws.read_commit(1)
            assert commit["global_prompt"] == "Design a spacer for an M4 screw"
            assert commit["scene_rev"] == 0
            assert commit["annotations"] == []


def test_post_screenshot_from_separate_sketch_attachment(tmp_path):
    import base64
    import io

    from PIL import Image

    image = io.BytesIO()
    Image.new("RGB", (24, 16), "navy").save(image, "PNG")
    data_url = "data:image/png;base64," + base64.b64encode(image.getvalue()).decode()
    ws = Workspace.from_path(tmp_path)
    with review_client(ws) as client, client.websocket_connect("/ws/ui?token=session-key") as sock:
        sock.receive_json()
        sock.receive_json()
        sock.send_json({"type": "commit", "sketches": [{"data_url": data_url}]})
        reply = receive_commit_ack(sock)
        assert reply["saved_files"] == ["sketch_01.png", "commit.json"]
        assert (ws.commit_dir(1) / "sketch_01.png").read_bytes() == image.getvalue()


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
        sock.send_json({"type": "commit", "overview_png_base64": "truncated image"})
        assert "Commit failed" in sock.receive_json()["message"]
        assert ws.list_commit_seqs() == []
        sock.send_json({"type": "ping"})
        assert sock.receive_json() == {"type": "pong"}
