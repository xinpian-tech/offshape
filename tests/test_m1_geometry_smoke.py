"""Milestone 1 (M1) pure-source Nix build & OpenCASCADE/build123d geometry smoke test."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import build123d as bd
from ocp_tessellate.convert import tessellate_group, to_ocpgroup
from ocp_tessellate.utils import numpy_to_json


def _make_smoke_assembly() -> dict[str, bd.Part]:
    """Build a test assembly with a counterbored & filleted base plate and a mating spacer."""
    with bd.BuildPart() as base_builder:
        bd.Box(60, 40, 12)
        bd.fillet(base_builder.edges().filter_by(bd.Axis.Z), radius=4.0)
        top_face = base_builder.faces().sort_by(bd.Axis.Z)[-1]
        with bd.Locations(top_face):
            with bd.GridLocations(36, 20, 2, 2):
                bd.CounterBoreHole(
                    radius=2.6,
                    counter_bore_radius=5.0,
                    counter_bore_depth=3.2,
                )
    base = base_builder.part
    base.label = "base_plate"

    with bd.BuildPart() as spacer_builder:
        with bd.Locations((0, 0, 11)):
            bd.Cylinder(radius=10.0, height=10.0)
            bd.Hole(radius=4.0)
        bd.chamfer(spacer_builder.edges().sort_by(bd.Axis.Z)[-1], length=1.0)
    spacer = spacer_builder.part
    spacer.label = "top_spacer"

    return {"base_plate": base, "top_spacer": spacer}


def test_pure_source_nix_constraints() -> None:
    """Verify flake & nix expressions contain no wheel/binary hacks or autoPatchelfHook."""
    repo_root = Path(__file__).resolve().parent.parent
    nix_files = [repo_root / "flake.nix", *sorted((repo_root / "nix").glob("*.nix"))]
    assert nix_files, "Expected flake.nix and nix/*.nix"
    for nf in nix_files:
        text = nf.read_text(encoding="utf-8")
        assert "autoPatchelfHook" not in text, f"Forbidden autoPatchelfHook in {nf}"
        assert ".whl" not in text, f"Forbidden prebuilt wheel reference in {nf}"
        assert "pip install" not in text, f"Forbidden runtime pip install in {nf}"


def test_m1_geometry_step_3mf_tessellate_svg_pdf(tmp_path: Path) -> None:
    """End-to-end M1 smoke test: B-Rep, STEP, 3MF, ocp-tessellate, HLR SVG, Typst PDF."""
    parts = _make_smoke_assembly()
    for name, part in parts.items():
        assert part.is_valid, f"Part {name} failed BRepCheck_Analyzer"
        assert part.volume > 0, f"Part {name} volume must be > 0"

    assembly = bd.Compound(label="smoke_assembly", children=list(parts.values()))

    # 1. Export STEP
    step_path = tmp_path / "assembly.step"
    bd.export_step(assembly, str(step_path))
    assert step_path.exists() and step_path.stat().st_size > 1024
    assert "ISO-10303-21" in step_path.read_text(encoding="utf-8", errors="ignore")

    # 2. Export 3MF via pure-source py-lib3mf backed by nixpkgs lib3mf.so
    threemf_path = tmp_path / "assembly.3mf"
    mesher = bd.Mesher()
    for part in parts.values():
        mesher.add_shape(part)
    mesher.write(str(threemf_path))
    assert threemf_path.exists() and threemf_path.stat().st_size > 1024

    # 3. Tessellate to ocp-tessellate JSON with Face/Edge topology metadata
    ocp_group, instances = to_ocpgroup(*parts.values(), names=list(parts.keys()))
    tess_instances, shapes, _mapping = tessellate_group(ocp_group, instances)
    scene_payload = {"shapes": shapes, "instances": tess_instances}
    scene_json_str = numpy_to_json(scene_payload)
    scene_json_path = tmp_path / "scene.json"
    scene_json_path.write_text(scene_json_str, encoding="utf-8")
    parsed = json.loads(scene_json_str)
    assert len(parsed["instances"]) == 2
    for inst in parsed["instances"]:
        assert len(inst["triangles_per_face"]) > 0
        assert len(inst["segments_per_edge"]) > 0

    # 4. Run OCCT HLRBRep_Algo (drawing_view) -> views.svg
    vis, hid = assembly.drawing_view((0, -1, 0), up=(0, 0, 1))
    assert len(vis.edges()) > 0
    assert len(hid.edges()) > 0

    svg_path = tmp_path / "views.svg"
    exporter = bd.ExportSVG(scale=1.0, margin=5.0)
    exporter.add_layer("Visible", line_weight=0.35, line_color="#000000")
    exporter.add_layer(
        "Hidden",
        line_weight=0.18,
        line_color="#666666",
        line_type=bd.LineType.ISO_DASH,
    )
    exporter.add_shape(vis, layer="Visible")
    exporter.add_shape(hid, layer="Hidden")
    exporter.write(str(svg_path))
    svg_text = svg_path.read_text(encoding="utf-8")
    assert "<svg" in svg_text
    assert "stroke-dasharray" in svg_text, "Expected hidden-line dashed strokes in views.svg"

    # 5. Compile views.svg into vector drawing.pdf using nixpkgs typst
    typ_path = tmp_path / "drawing.typ"
    pdf_path = tmp_path / "drawing.pdf"
    typ_path.write_text(
        """#set page(paper: "a4", flipped: true, margin: 12mm)
#set text(size: 10pt)
= Offshape M1 Smoke Drawing
#rect(width: 100%, height: 75%, stroke: 0.8pt)[
  #align(center + horizon)[
    #image("views.svg", width: 85%)
  ]
]
""",
        encoding="utf-8",
    )
    proc = subprocess.run(
        ["typst", "compile", str(typ_path), str(pdf_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"typst failed: {proc.stderr}"
    assert pdf_path.exists() and pdf_path.read_bytes().startswith(b"%PDF-")
