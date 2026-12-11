"""Build pipeline: execute model.py, validate B-Rep & collisions, tessellate, HLR SVG, atomic publish."""

from __future__ import annotations

import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import orjson

from .drawing import generate_four_view_svg
from .geometry import analyze_assembly
from .loader import load_model
from .tessellator import tessellate_assembly
from .workspace import Workspace, atomic_write_bytes, atomic_write_json, atomic_write_text, utc_now_iso


@dataclass
class BuildResult:
    ok: bool
    rev: int | None
    rev_dir: Path | None
    report: dict[str, Any]
    error: str | None = None


def build_model(
    model_path: str | Path,
    workspace: Workspace | None = None,
    *,
    commit_seq: int | None = None,
) -> BuildResult:
    """Execute full `offshape build` pipeline and atomically publish a new `.offshape/scene/rev_NNNN`."""
    mpath = Path(model_path).resolve()
    ws = workspace or Workspace.from_path(mpath.parent)
    ws.ensure_dirs()
    seq = commit_seq if commit_seq is not None else ws.latest_commit_seq()

    try:
        loaded = load_model(mpath)
        analysis = analyze_assembly(loaded.parts, loaded.keepouts)
        scene = tessellate_assembly(loaded.parts, loaded.keepouts)
        views_svg = generate_four_view_svg(loaded.parts, title=mpath.name)

        rev = ws.next_scene_rev()
        rev_dir = ws.rev_dir(rev)
        rev_dir.mkdir(parents=True, exist_ok=True)

        report = {
            **analysis.report,
            "rev": rev,
            "commit_seq": seq,
            "model_path": str(mpath),
            "model_name": mpath.name,
            "updated_at": utc_now_iso(),
        }

        atomic_write_bytes(rev_dir / "scene.json", orjson.dumps(scene, option=orjson.OPT_APPEND_NEWLINE))
        atomic_write_json(rev_dir / "topology.json", analysis.topology)
        atomic_write_text(rev_dir / "views.svg", views_svg)
        atomic_write_json(rev_dir / "report.json", report)

        # Publish latest.json last so watchers always observe a complete rev directory
        atomic_write_json(
            ws.latest_scene_file,
            {
                "rev": rev,
                "commit_seq": seq,
                "model_path": str(mpath),
                "model_name": mpath.name,
                "valid": report["valid"],
                "total_collision_mm3": report["total_collision_mm3"],
                "updated_at": report["updated_at"],
            },
        )

        if report["valid"]:
            ws.write_status(
                state="idle",
                seq=seq,
                message=f"Built rev {rev} ({len(loaded.parts)} parts, 0 collisions)",
            )
            return BuildResult(ok=True, rev=rev, rev_dir=rev_dir, report=report)

        # Model built and rendered so user can inspect collisions/invalidity in 3D,
        # but status is marked error and CLI returns non-zero.
        reasons: list[str] = []
        if not report["geometry_valid"]:
            bad = [p["name"] for p in report["parts"] if not p["valid"]]
            reasons.append(f"invalid B-Rep parts: {', '.join(bad)}")
        if report["collisions"]:
            col_desc = ", ".join(
                f"{c['part_a']}<->{c['part_b']} ({c['volume_mm3']:.4f} mm³)"
                for c in report["collisions"]
            )
            reasons.append(
                f"collisions detected ({report['total_collision_mm3']:.4f} mm³): {col_desc}"
            )
        err_msg = "; ".join(reasons) or "Validation failed"
        ws.write_status(state="error", seq=seq, message=f"Build rev {rev} failed: {err_msg}")
        return BuildResult(ok=False, rev=rev, rev_dir=rev_dir, report=report, error=err_msg)

    except Exception as exc:
        tb = traceback.format_exc()
        ws.write_status(
            state="error",
            seq=seq,
            message=f"Build exception: {exc}",
            traceback_text=tb,
        )
        return BuildResult(
            ok=False,
            rev=None,
            rev_dir=None,
            report={
                "valid": False,
                "parts": [],
                "collisions": [],
                "total_collision_mm3": 0.0,
                "error": str(exc),
                "traceback": tb,
            },
            error=str(exc),
        )
