"""Build pipeline: execute model.py, validate B-Rep & collisions, tessellate, HLR SVG, atomic publish."""

from __future__ import annotations

import time
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import orjson

from .drawing import generate_four_view_svg
from .geometry import analyze_assembly
from .loader import load_model
from .tessellator import tessellate_assembly
from .workspace import (
    Workspace,
    atomic_write_bytes,
    atomic_write_json,
    atomic_write_text,
    compute_files_digest,
    utc_now_iso,
)


@dataclass
class BuildResult:
    ok: bool
    rev: int | None
    rev_dir: Path | None
    report: dict[str, Any]
    error: str | None = None
    skipped: bool = False


def build_model(
    model_path: str | Path,
    workspace: Workspace | None = None,
    *,
    skip_if_unchanged: bool = False,
) -> BuildResult:
    """Execute full `offshape build` pipeline and atomically publish a new `.offshape/scene/rev_NNNN`."""
    mpath = Path(model_path).resolve()
    ws = workspace or Workspace.from_path(mpath.parent)
    ws.ensure_dirs()

    with ws.acquire_build_lock():
        if skip_if_unchanged:
            up_to_date, existing_rev, existing_report = ws.is_latest_build_up_to_date(mpath)
            if up_to_date and existing_rev is not None and existing_report is not None:
                is_valid = bool(existing_report.get("valid"))
                return BuildResult(
                    ok=is_valid,
                    rev=existing_rev,
                    rev_dir=ws.rev_dir(existing_rev),
                    report=existing_report,
                    error=None if is_valid else "Validation failed",
                    skipped=True,
                )

        now_ms = int(time.time() * 1000)
        prev_status = ws.read_status() or {}
        prev_start = prev_status.get("started_at_ms")
        if (
            prev_status.get("state") == "working"
            and isinstance(prev_start, int)
            and 0 <= (now_ms - prev_start) < 600_000
        ):
            started_at_ms = prev_start
        else:
            started_at_ms = now_ms

        def _emit_stage(step: int, phase: str, progress: float, message: str) -> None:
            ws.write_status(
                state="working",
                message=message,
                phase=phase,
                step=step,
                total_steps=5,
                progress=progress,
                started_at_ms=started_at_ms,
                model_name=mpath.name,
            )

        try:
            _emit_stage(1, "load", 0.14, f"Executing {mpath.name}…")
            loaded = load_model(mpath)
            source_paths = list(loaded.source_files) if loaded.source_files else [mpath]
            source_digest = compute_files_digest(source_paths)
            source_file_strs = [str(p) for p in source_paths]

            n_parts = len(loaded.parts)
            part_word = "part" if n_parts == 1 else "parts"
            _emit_stage(
                2,
                "analyze",
                0.38,
                f"Validating B-Rep geometry and checking collisions ({n_parts} {part_word})…",
            )
            analysis = analyze_assembly(loaded.parts, loaded.keepouts)

            _emit_stage(
                3,
                "tessellate",
                0.62,
                f"Tessellating 3D assembly meshes ({n_parts} {part_word})…",
            )
            scene = tessellate_assembly(loaded.parts, loaded.keepouts)

            _emit_stage(4, "drawing", 0.82, "Projecting 2D orthographic HLR views…")
            views_svg = generate_four_view_svg(loaded.parts, title=mpath.name)

            _emit_stage(5, "publish", 0.95, "Publishing scene revision…")
            rev = ws.next_scene_rev()
            rev_dir = ws.rev_dir(rev)
            rev_dir.mkdir(parents=True, exist_ok=True)

            report: dict[str, Any] = {
                **analysis.report,
                "rev": rev,
                "model_path": str(mpath),
                "model_name": mpath.name,
                "source_files": source_file_strs,
                "source_digest": source_digest,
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
                    "model_path": str(mpath),
                    "model_name": mpath.name,
                    "source_files": source_file_strs,
                    "source_digest": source_digest,
                    "valid": report["valid"],
                    "total_collision_mm3": report["total_collision_mm3"],
                    "updated_at": report["updated_at"],
                },
            )

            if report["valid"]:
                keepout_note = (
                    f", {len(loaded.keepouts)} keepout" if loaded.keepouts else ""
                )
                part_word = "part" if len(loaded.parts) == 1 else "parts"
                ws.write_status(
                    state="idle",
                    message=f"Built rev {rev} ({len(loaded.parts)} {part_word}{keepout_note}, 0 collisions)",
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
            ws.write_status(state="error", message=f"Build rev {rev} failed: {err_msg}")
            return BuildResult(ok=False, rev=rev, rev_dir=rev_dir, report=report, error=err_msg)

        except Exception as exc:
            tb = traceback.format_exc()
            ws.write_status(
                state="error",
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
