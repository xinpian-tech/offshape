"""Milestone 4 (M4) end-to-end tests: static web bundle, examples/bracket.py build & full export, live HTTP static serve."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

from offshape.workspace import Workspace

REPO_ROOT = Path(__file__).resolve().parent.parent
BRACKET_MODEL = REPO_ROOT / "examples" / "bracket.py"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_m4_nix_web_and_full_package_build() -> None:
    """Verify `nix build .#web` and `nix build` succeed with embedded static assets."""
    web_proc = subprocess.run(
        ["nix", "build", ".#web", "--no-link", "--print-out-paths"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert web_proc.returncode == 0, f"nix build .#web failed:\n{web_proc.stderr}"
    web_out = Path(web_proc.stdout.strip().splitlines()[-1])
    assert (web_out / "index.html").is_file()
    assert (web_out / "assets" / "app.js").is_file()
    assert (web_out / "assets" / "app.css").is_file()

    pkg_proc = subprocess.run(
        ["nix", "build", ".#default", "--no-link", "--print-out-paths"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert pkg_proc.returncode == 0, f"nix build failed:\n{pkg_proc.stderr}"
    pkg_out = Path(pkg_proc.stdout.strip().splitlines()[-1])
    offshape_bin = pkg_out / "bin" / "offshape"
    assert offshape_bin.is_file()

    # Ensure static bundle is embedded inside the installed Python package
    static_matches = list(pkg_out.glob("lib/python*/site-packages/offshape/static/index.html"))
    assert static_matches, f"Built static index.html missing from package {pkg_out}"


def test_m4_bracket_build_export_and_serve_static(tmp_path: Path) -> None:
    """Run packaged `offshape` binary on examples/bracket.py for build, full export, and live static serve."""
    pkg_proc = subprocess.run(
        ["nix", "build", ".#default", "--no-link", "--print-out-paths"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    offshape_bin = Path(pkg_proc.stdout.strip().splitlines()[-1]) / "bin" / "offshape"
    # Strip dev PYTHONPATH so the packaged Nix binary imports its own site-packages & embedded static/
    clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}

    # 1. `offshape build examples/bracket.py`
    build_proc = subprocess.run(
        [str(offshape_bin), "build", str(BRACKET_MODEL), "--workspace", str(tmp_path), "--json"],
        cwd=str(tmp_path),
        env=clean_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert build_proc.returncode == 0, f"bracket build failed:\n{build_proc.stdout}\n{build_proc.stderr}"
    report = json.loads(build_proc.stdout)
    assert report["valid"] is True
    assert report["total_collision_mm3"] == 0.0
    part_names = {p["name"] for p in report["parts"]}
    assert {"nema17_bracket", "motor_spacer", "extrusion_2020_ref"} == part_names

    # 2. `offshape export examples/bracket.py` all 6 formats
    export_dir = tmp_path / "exports"
    exp_proc = subprocess.run(
        [
            str(offshape_bin),
            "export",
            str(BRACKET_MODEL),
            "-o",
            str(export_dir),
            "--formats",
            "step,stl,3mf,dxf,pdf,html",
        ],
        cwd=str(tmp_path),
        env=clean_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert exp_proc.returncode == 0, f"bracket export failed:\n{exp_proc.stdout}\n{exp_proc.stderr}"

    expected = [
        export_dir / "nema17_bracket.step",
        export_dir / "motor_spacer.step",
        export_dir / "assembly.step",
        export_dir / "nema17_bracket.stl",
        export_dir / "motor_spacer.stl",
        export_dir / "assembly.stl",
        export_dir / "assembly.3mf",
        export_dir / "views.dxf",
        export_dir / "drawing.pdf",
        export_dir / "viewer.html",
    ]
    for p in expected:
        assert p.exists() and p.stat().st_size > 200, f"Missing export artifact: {p}"

    assert (export_dir / "drawing.pdf").read_bytes().startswith(b"%PDF-")
    viewer_html = (export_dir / "viewer.html").read_text(encoding="utf-8")
    assert "__OFFSHAPE_OFFLINE_DATA__" in viewer_html
    assert "<script type=\"module\">" in viewer_html
    assert "<style>" in viewer_html
    # Must have inlined the built three-cad-viewer JS bundle (> 1 MB)
    assert len(viewer_html) > 1_000_000, f"Expected full inlined offline viewer HTML, got {len(viewer_html)} bytes"

    # 3. Serve the built static UI from packaged `offshape serve`
    port = _free_port()
    ws = Workspace.from_path(tmp_path)
    srv = subprocess.Popen(
        [
            str(offshape_bin),
            "serve",
            str(BRACKET_MODEL),
            "--port",
            str(port),
            "--strict-port",
            "--no-watch-model",
            "--workspace",
            str(tmp_path),
        ],
        cwd=str(tmp_path),
        env=clean_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    try:
        deadline = time.monotonic() + 20.0
        sess = None
        while time.monotonic() < deadline:
            s = ws.read_session()
            if s and s.get("token"):
                try:
                    r = httpx.get(f"http://127.0.0.1:{port}/api/health", timeout=0.5)
                    if r.status_code == 200:
                        sess = s
                        break
                except Exception:
                    pass
            time.sleep(0.15)
        assert sess is not None, "Packaged offshape serve did not start in time"

        idx = httpx.get(f"http://127.0.0.1:{port}/", timeout=2.0)
        assert idx.status_code == 200
        assert "Offshape" in idx.text
        assert "./assets/app.js" in idx.text

        js_resp = httpx.get(f"http://127.0.0.1:{port}/assets/app.js", timeout=2.0)
        assert js_resp.status_code == 200
        assert len(js_resp.content) > 500_000

        css_resp = httpx.get(f"http://127.0.0.1:{port}/assets/app.css", timeout=2.0)
        assert css_resp.status_code == 200
        assert len(css_resp.content) > 20_000

        # Download single-file offline HTML via authenticated API endpoint
        dl = httpx.get(
            f"http://127.0.0.1:{port}/api/export/html?token={sess['token']}",
            timeout=5.0,
        )
        assert dl.status_code == 200
        assert "__OFFSHAPE_OFFLINE_DATA__" in dl.text
        assert len(dl.text) > 500_000
    finally:
        srv.terminate()
        try:
            srv.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            srv.kill()
