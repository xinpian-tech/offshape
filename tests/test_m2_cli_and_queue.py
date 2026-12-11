"""Milestone 2 (M2) acceptance tests: `.offshape/` atomic queue & core CLI."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

from offshape.workspace import Workspace, atomic_write_json


VALID_ASSEMBLY_MODEL = """\
import build123d as bd


def build():
    with bd.BuildPart() as plate_b:
        bd.Box(80, 50, 10)
        top = plate_b.faces().sort_by(bd.Axis.Z)[-1]
        with bd.Locations(top):
            with bd.GridLocations(50, 26, 2, 2):
                bd.Hole(radius=2.6)  # Ø5.20 mm cylindrical through-holes
    plate = plate_b.part
    plate.label = "base_plate"

    with bd.BuildPart() as post_b:
        with bd.Locations((0, 0, 15)):
            bd.Cylinder(radius=8.0, height=20.0)
    post = post_b.part
    post.label = "center_post"

    return {"base_plate": plate, "center_post": post}


__offshape_keepouts__ = {
    "clearance_rail": bd.Pos(0, 45, 0) * bd.Box(80, 10, 10),
}
"""

COLLIDING_ASSEMBLY_MODEL = """\
import build123d as bd


def build():
    # Two 20x20x20 boxes overlapping by 10x20x20 = 4000 mm^3
    part_a = bd.Box(20, 20, 20)
    part_b = bd.Pos(10, 0, 0) * bd.Box(20, 20, 20)
    return {"block_a": part_a, "block_b": part_b}
"""


def _run_cli(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "offshape.cli", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def test_m2_build_valid_assembly_and_topology(tmp_path: Path) -> None:
    """Valid assembly returns 0, publishes rev_0001, and extracts exact cylinder Ø & plane normals."""
    model = tmp_path / "model.py"
    model.write_text(VALID_ASSEMBLY_MODEL, encoding="utf-8")

    proc = _run_cli("build", str(model), "--workspace", str(tmp_path), cwd=tmp_path)
    assert proc.returncode == 0, f"build failed:\nstdout={proc.stdout}\nstderr={proc.stderr}"

    ws = Workspace.from_path(tmp_path)
    latest = ws.read_latest_scene()
    assert latest is not None
    assert latest["rev"] == 1
    assert latest["valid"] is True
    assert latest["total_collision_mm3"] == 0.0

    rev_dir = ws.rev_dir(1)
    report = json.loads((rev_dir / "report.json").read_text(encoding="utf-8"))
    assert report["valid"] is True
    assert report["total_collision_mm3"] == 0.0
    assert report["collisions"] == []
    assert len(report["parts"]) == 3  # 2 parts + 1 keepout

    topology = json.loads((rev_dir / "topology.json").read_text(encoding="utf-8"))
    # Verify Ø5.20 mm cylindrical through-holes on base_plate
    plate_cyls = [
        v
        for v in topology.values()
        if v["part"] == "base_plate"
        and v["kind"] == "face"
        and v["surface_type"] == "CYLINDER"
    ]
    assert len(plate_cyls) == 4
    for cyl in plate_cyls:
        assert abs(cyl["diameter_mm"] - 5.2) < 1e-3
        assert abs(abs(cyl["axis"][2]) - 1.0) < 1e-5

    # Verify planar faces with Z+ and Z- normals on base_plate
    plate_planes = [
        v
        for v in topology.values()
        if v["part"] == "base_plate"
        and v["kind"] == "face"
        and v["surface_type"] == "PLANE"
    ]
    normals = [tuple(round(c, 3) for c in p["normal"]) for p in plate_planes]
    assert (0.0, 0.0, 1.0) in normals
    assert (0.0, 0.0, -1.0) in normals

    # Verify scene.json matches topology face/edge counts
    scene = json.loads((rev_dir / "scene.json").read_text(encoding="utf-8"))
    assert len(scene["instances"]) == 3

    # Verify 4-view HLR SVG
    svg_text = (rev_dir / "views.svg").read_text(encoding="utf-8")
    assert "<svg" in svg_text
    assert 'id="view-front"' in svg_text
    assert 'id="view-top"' in svg_text
    assert 'id="view-right"' in svg_text
    assert 'id="view-iso"' in svg_text
    assert "stroke-dasharray" in svg_text

    # Verify status.json is idle
    status = ws.read_status()
    assert status is not None and status["state"] == "idle"


def test_m2_build_collision_detected_and_nonzero_exit(tmp_path: Path) -> None:
    """Overlapping parts must report exact intersection volume (4000 mm^3) and exit non-zero."""
    model = tmp_path / "colliding.py"
    model.write_text(COLLIDING_ASSEMBLY_MODEL, encoding="utf-8")

    proc = _run_cli("build", str(model), "--workspace", str(tmp_path), "--json", cwd=tmp_path)
    assert proc.returncode != 0, "Expected non-zero exit code for colliding assembly"

    report = json.loads(proc.stdout)
    assert report["valid"] is False
    assert len(report["collisions"]) == 1
    col = report["collisions"][0]
    assert {col["part_a"], col["part_b"]} == {"block_a", "block_b"}
    assert abs(col["volume_mm3"] - 4000.0) < 1.0
    assert abs(report["total_collision_mm3"] - 4000.0) < 1.0

    ws = Workspace.from_path(tmp_path)
    status = ws.read_status()
    assert status is not None and status["state"] == "error"


def test_m2_export_all_formats(tmp_path: Path) -> None:
    """Export STEP, STL, 3MF, DXF, Typst PDF drawing, and offline single-file HTML."""
    model = tmp_path / "model.py"
    model.write_text(VALID_ASSEMBLY_MODEL, encoding="utf-8")
    out_dir = tmp_path / "out"

    proc = _run_cli(
        "export",
        str(model),
        "-o",
        str(out_dir),
        "--formats",
        "step,stl,3mf,dxf,pdf,html",
        cwd=tmp_path,
    )
    assert proc.returncode == 0, f"export failed:\nstdout={proc.stdout}\nstderr={proc.stderr}"

    expected_files = [
        out_dir / "base_plate.step",
        out_dir / "center_post.step",
        out_dir / "assembly.step",
        out_dir / "base_plate.stl",
        out_dir / "assembly.stl",
        out_dir / "assembly.3mf",
        out_dir / "views.dxf",
        out_dir / "drawing.pdf",
        out_dir / "viewer.html",
    ]
    for f in expected_files:
        assert f.exists() and f.stat().st_size > 200, f"Missing or empty export artifact: {f}"

    # Keepout must NOT be exported as a manufacturing part STEP
    assert not (out_dir / "clearance_rail.step").exists()
    assert (out_dir / "drawing.pdf").read_bytes().startswith(b"%PDF-")
    assert "__OFFSHAPE_OFFLINE_DATA__" in (out_dir / "viewer.html").read_text(encoding="utf-8")


def test_m2_wait_wakes_immediately_on_atomic_commit(tmp_path: Path) -> None:
    """Background `offshape wait --after 0` must wake in <500ms when seq_0001/commit.json lands."""
    ws = Workspace.from_path(tmp_path)
    ws.ensure_dirs()

    proc = subprocess.Popen(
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

    try:
        # Give watchfiles a brief moment to attach inotify watch
        time.sleep(0.25)
        assert proc.poll() is None, "wait process exited prematurely before commit"

        commit_payload = {
            "seq": 1,
            "scene_rev": 1,
            "global_prompt": "Increase hole diameter to 6.0mm",
            "annotations": [
                {
                    "id": 1,
                    "type": "pin",
                    "entity_id": "base_plate:Face_6",
                    "comment": "Change to M6 clearance (Ø6.6 mm)",
                }
            ],
        }
        seq_dir = ws.commit_dir(1)
        seq_dir.mkdir(parents=True, exist_ok=True)

        t0 = time.monotonic()
        atomic_write_json(seq_dir / "commit.json", commit_payload)

        stdout, stderr = proc.communicate(timeout=3.0)
        elapsed_ms = (time.monotonic() - t0) * 1000.0
    finally:
        if proc.poll() is None:
            proc.kill()

    assert proc.returncode == 0, f"wait failed: stderr={stderr}"
    assert elapsed_ms < 500.0, f"Expected wake latency <500ms, got {elapsed_ms:.1f}ms"
    parsed = json.loads(stdout)
    assert parsed["seq"] == 1
    assert parsed["global_prompt"] == "Increase hole diameter to 6.0mm"
    assert parsed["annotations"][0]["entity_id"] == "base_plate:Face_6"


def test_m2_progress_and_onboard(tmp_path: Path) -> None:
    """Verify `offshape progress` writes status.json and `offshape onboard` prints SOP offline."""
    proc_p = _run_cli(
        "progress",
        "Adjusting counterbore depths...",
        "--state",
        "working",
        "--workspace",
        str(tmp_path),
        cwd=tmp_path,
    )
    assert proc_p.returncode == 0
    ws = Workspace.from_path(tmp_path)
    status = ws.read_status()
    assert status is not None
    assert status["state"] == "working"
    assert status["message"] == "Adjusting counterbore depths..."

    proc_o = _run_cli("onboard", "--workspace", str(tmp_path), cwd=tmp_path)
    assert proc_o.returncode == 0
    assert "offshape wait --after 0" in proc_o.stdout
    assert "offshape build" in proc_o.stdout
    assert "total_collision_mm3 == 0.0" in proc_o.stdout
