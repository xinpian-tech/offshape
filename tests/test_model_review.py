from pathlib import Path

import build123d as bd
import pytest
from typer.testing import CliRunner

from offshape.builder import build_model
from offshape.cli import app
from offshape.exporter import export_model
from offshape.geometry import analyze_assembly
from offshape.loader import LoadedModel, load_model
from offshape.workspace import Workspace


def test_import_labeled_assembly_and_reference_geometry(tmp_path):
    (tmp_path / "hardware_dims.py").write_text("width = 12")
    model = tmp_path / "housing.py"
    model.write_text("""
import build123d as bd
from hardware_dims import width

def build():
    boxes = [bd.Pos(x, 0, 0) * bd.Box(width, 2, 4) for x in (0, 20, 40)]
    boxes[0].label = boxes[1].label = "rib"
    return bd.Compound(children=boxes)

__offshape_keepouts__ = {"rail": bd.Box(5, 5, 5)}
""")
    loaded = load_model(model)
    assert list(loaded.parts) == ["rib", "rib_2", "housing_3"]
    assert loaded.parts["rib"].volume == pytest.approx(96)
    assert list(loaded.keepouts) == ["rail"]


def test_model_can_return_builders_and_keepouts(tmp_path):
    model = tmp_path / "shaft.py"
    model.write_text("""
import build123d as bd

def build():
    with bd.BuildPart() as shaft:
        bd.Cylinder(3, 25)
    return {"parts": {"shaft": shaft}, "keepouts": {"bearing": bd.Sphere(4)}}
""")
    loaded = load_model(model)
    assert loaded.parts["shaft"].label == "shaft"
    assert loaded.keepouts["bearing"].label == "bearing"


@pytest.mark.parametrize(("source", "message"), [
    ("length = 20", "must define"),
    ("def build(): return {}", "produced no parts"),
    ("def build(): pass", "produced no parts"),
    ("def build(): return 3.0", "Expected a build123d Shape"),
    ("__offshape_parts__ = {' ': None}", "cannot be empty"),
    ("import build123d as bd\n__offshape_parts__ = __offshape_keepouts__ = {'pin': bd.Box(1,1,1)}",
     "Duplicate names"),
])
def test_invalid_model_has_actionable_diagnostic(tmp_path, source, message):
    model = tmp_path / "model.py"
    model.write_text(source)
    with pytest.raises((ValueError, TypeError), match=message):
        load_model(model)


def test_failed_edit_preserves_published_revision(tmp_path):
    message = "produced no parts"
    ws = Workspace.from_path(tmp_path)
    model = tmp_path / "model.py"
    model.write_text("import build123d as bd\n__offshape_parts__ = bd.Box(2, 3, 4)")
    previous = build_model(model, ws)
    assert previous.ok
    model.write_text("def build(): return {}")
    result = build_model(model, ws)
    assert not result.ok and message in result.error
    assert ws.read_latest_scene()["rev"] == previous.rev
    assert ws.read_status()["state"] == "error"
    assert message in ws.read_status()["traceback"]


def test_report_analytic_surfaces_and_elliptical_edge():
    parts = {
        "nozzle": bd.Cone(5, 2, 8),
        "o_ring": bd.Pos(30, 0, 0) * bd.Torus(8, 1.5),
        "ball": bd.Pos(60, 0, 0) * bd.Sphere(3),
        "oval": bd.Pos(80, 0, 0) * bd.extrude(bd.Ellipse(5, 3), amount=4),
    }
    analysis = analyze_assembly(parts)
    assert analysis.report["valid"]
    entries = list(analysis.topology.values())
    cone = next(e for e in entries if e.get("surface_type") == "CONE")
    assert abs(cone["semi_angle_deg"]) == pytest.approx(20.556, abs=0.001)
    torus = next(e for e in entries if e.get("surface_type") == "TORUS")
    assert (torus["major_radius_mm"], torus["minor_radius_mm"]) == (8, 1.5)
    sphere = next(e for e in entries if e.get("surface_type") == "SPHERE")
    assert sphere["sphere_center_mm"] == [60, 0, 0] and sphere["diameter_mm"] == 6
    ellipse = next(e for e in entries if e.get("curve_type") == "ELLIPSE")
    assert (ellipse["major_radius_mm"], ellipse["minor_radius_mm"]) == (5, 3)


def test_crossed_profile_reports_invalid_brep():
    profile = bd.Wire.make_polygon([(0, 0), (4, 4), (0, 4), (4, 0)], close=True)
    report = analyze_assembly({"profile": bd.Face(profile)}).report
    assert not report["valid"]
    assert any("BRepCheck_Analyzer failed" in error for error in report["parts"][0]["errors"])


def test_passing_a_step_file_as_a_python_model(tmp_path):
    model = tmp_path / "plate.step"
    bd.export_step(bd.Box(2, 2, 1), model)
    with pytest.raises(ImportError, match="Unable to load Python module"):
        load_model(model)


def test_clearance_checks_ignore_coincident_reference_solids():
    part = bd.Box(6, 6, 6)
    reference = bd.Pos(30, 0, 0) * part
    analysis = analyze_assembly({"part": part}, {"fixture": reference, "travel": reference})
    assert analysis.report["valid"]
    assert analysis.report["collisions"] == []
    assert analysis.report["assembly_bbox_mm"]["size"] == [36, 6, 6]


def test_single_format_exports_keep_part_names_and_omit_reference(tmp_path):
    loaded = LoadedModel(Path("plate.py"), {"base plate": bd.Box(2, 3, 4)}, {"keepout": bd.Box(9, 9, 9)})
    paths = export_model(loaded, tmp_path, ["  STEP ", "", "step"])
    assert paths == {"step": [tmp_path / "base_plate.step", tmp_path / "assembly.step"]}
    assert set(tmp_path.iterdir()) == set(paths["step"])
    assert bd.import_step(paths["step"][1]).volume == pytest.approx(24)
    with pytest.raises(ValueError, match="Unsupported export format"):
        export_model(loaded, tmp_path, ["obj"])


@pytest.mark.parametrize(("command", "code", "message"), [
    (["build"], 2, "No model path specified"),
    (["export"], 2, "Model path not found"),
])
def test_cli_guides_user_in_an_empty_workspace(tmp_path, command, code, message):
    result = CliRunner().invoke(app, [*command, "--workspace", str(tmp_path)])
    assert result.exit_code == code
    assert message in result.output


def test_unextruded_sketch_can_be_reviewed_as_an_invalid_solid(tmp_path):
    model = tmp_path / "model.py"
    model.write_text("""
import build123d as bd

with bd.BuildSketch() as outline:
    bd.Rectangle(15, 8)
__offshape_parts__ = {"profile": outline}
""")
    result = build_model(model, Workspace.from_path(tmp_path))
    assert not result.ok
    assert result.rev == 1 and result.report["geometry_valid"] is False
    assert result.report["parts"][0]["volume_mm3"] == 0
    assert "Non-positive solid volume" in result.report["parts"][0]["errors"][0]
    assert "invalid B-Rep parts: profile" in result.error


def test_line_builder_and_missing_model_on_disk(tmp_path):
    model = tmp_path / "wire.py"
    with pytest.raises(FileNotFoundError, match="Model file not found"):
        load_model(model)
    model.write_text("""
import build123d as bd

with bd.BuildLine() as path:
    bd.Polyline((0, 0), (4, 0), (4, 8))
__offshape_parts__ = path
""")
    assert sum(e.length for e in load_model(model).parts["wire"].edges()) == pytest.approx(12)


def test_pdf_export_reports_unavailable_typesetter(tmp_path, monkeypatch):
    loaded = LoadedModel(Path("plate.py"), {"plate": bd.Box(4, 3, 2)}, {})
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(RuntimeError, match="typst.*not found"):
        export_model(loaded, tmp_path, ["pdf"])
    assert not (tmp_path / "drawing.pdf").exists()


def test_cli_reports_colliding_pair_and_unreadable_model(tmp_path):
    model = tmp_path / "model.py"
    model.write_text("""
import build123d as bd
__offshape_parts__ = {"lid": bd.Box(4, 2, 2), "case": bd.Pos(3, 0, 0) * bd.Box(4, 2, 2)}
""")
    runner = CliRunner()
    result = runner.invoke(app, ["build", "--workspace", str(tmp_path)])
    assert result.exit_code == 1 and "lid <-> case = 4.0000" in result.output
    model.unlink()
    result = runner.invoke(app, ["build", str(model), "--workspace", str(tmp_path)])
    assert result.exit_code == 1 and "FileNotFoundError" in result.output


def test_dxf_preserves_hole_diameter_and_hidden_edges(tmp_path):
    import ezdxf

    from offshape.drawing import export_four_view_dxf

    plate = bd.Box(40, 24, 5) - bd.Cylinder(3, 6)
    path = tmp_path / "plate.dxf"
    export_four_view_dxf({"plate": plate}, str(path))
    drawing = ezdxf.readfile(path)
    entities = drawing.modelspace()
    assert drawing.units == ezdxf.units.MM
    assert len(entities.query('*[layer=="HIDDEN"]')) > 0
    assert any(e.dxf.radius == pytest.approx(3) for e in entities.query('CIRCLE[layer=="VISIBLE"]'))


def test_offline_viewer_without_web_bundle_includes_drawing_and_bom(tmp_path):
    loaded = LoadedModel(Path("bracket.py"), {"plate": bd.Box(12, 8, 2)}, {})
    paths = export_model(loaded, tmp_path, ["html"], static_dir=tmp_path / "unbuilt")
    html = paths["html"][0].read_text(encoding="utf-8")
    assert "<svg" in html and "12.00 × 8.00 × 2.00" in html
    assert "<td>plate</td>" in html
    assert "window.__OFFSHAPE_OFFLINE_DATA__" in html


def test_typesetter_diagnostics_include_invalid_paper_size(tmp_path):
    loaded = LoadedModel(Path("panel.py"), {"panel": bd.Box(20, 15, 2)}, {})
    with pytest.raises(RuntimeError, match="typst compile failed") as error:
        export_model(loaded, tmp_path, ["pdf"], paper="a44")
    assert "paper" in str(error.value) and "drawing.typ" in str(error.value)


def test_tessellated_pick_indices_match_brep_report_for_part_and_reference():
    from offshape.tessellator import tessellate_assembly

    parts = {"flange": bd.Box(20, 16, 4) - bd.Cylinder(3, 6)}
    keepouts = {"clearance": bd.Pos(30, 0, 0) * bd.Sphere(4)}
    scene = tessellate_assembly(parts, keepouts)
    analysis = analyze_assembly(parts, keepouts)
    assert [item["is_keepout"] for item in scene["meta"]["parts"]] == [False, True]
    for meta, mesh in zip(scene["meta"]["parts"], scene["instances"], strict=True):
        entries = [item for item in analysis.topology.values() if item["part"] == meta["name"]]
        faces = [item["index"] for item in entries if item["kind"] == "face"]
        edges = [item["index"] for item in entries if item["kind"] == "edge"]
        assert faces == list(range(len(mesh["triangles_per_face"])))
        assert edges == list(range(len(edges)))
        picks = [e.get("mesh_index", e["index"]) for e in entries if e["kind"] == "edge"]
        if meta["is_keepout"]:
            assert picks == [1]  # the seam sits between the two collapsed pole edges
        else:
            assert picks == list(range(len(mesh["segments_per_edge"])))
        assert sum(mesh["triangles_per_face"]) * 3 == len(mesh["triangles"])


def test_off_origin_orthographic_views_preserve_true_dimensions():
    from offshape.drawing import DrawingViews

    block = bd.Pos(750, -450, 700) * bd.Box(40, 80, 120)
    views = DrawingViews({"wing_block": block})

    expected_sizes = {
        "top": (40.0, 80.0),
        "front": (40.0, 120.0),
        "right": (80.0, 120.0),
    }
    for name, (exp_x, exp_y) in expected_sizes.items():
        visible, _hidden = views.projections[name]
        bb = bd.Compound(children=list(visible)).bounding_box()
        assert bb.size.X == pytest.approx(exp_x, abs=0.05)
        assert bb.size.Y == pytest.approx(exp_y, abs=0.05)
