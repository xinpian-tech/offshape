"""Offshape CLI entrypoints (`build`, `export`, `onboard`, `wait`, `progress`, `serve`)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Optional

import typer

from . import __version__
from .queue_wait import wait_for_commit
from .workspace import Workspace

ALL_FORMATS = ("step", "stl", "3mf", "dxf", "pdf", "html")

app = typer.Typer(
    name="offshape",
    help="Lightweight local AI-CAD collaborative workbench (OpenCASCADE / build123d).",
    no_args_is_help=True,
)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"offshape {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: bool = typer.Option(
        False,
        "--version",
        "-V",
        callback=_version_callback,
        is_eager=True,
        help="Show offshape version and exit.",
    ),
) -> None:
    """Offshape CLI."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


@app.command("build")
def cmd_build(
    model_path: Optional[Path] = typer.Argument(
        None,
        help="Path to model.py (defaults to session model_path or ./model.py).",
    ),
    workspace_dir: Optional[Path] = typer.Option(
        None,
        "--workspace",
        "-w",
        help="Workspace directory containing .offshape/ (defaults to CWD).",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Print full build report as JSON to stdout.",
    ),
) -> None:
    """Run build123d model in a clean process, validate B-Rep & collisions, and publish scene."""
    from .builder import build_model

    ws = Workspace.from_path(workspace_dir)
    resolved = ws.resolve_model_path(model_path)
    if resolved is None:
        typer.echo(
            "Error: No model path specified and neither .offshape/session.json nor ./model.py exists.",
            err=True,
        )
        raise typer.Exit(code=2)

    result = build_model(resolved, workspace=ws)

    if json_output:
        typer.echo(json.dumps(result.report, ensure_ascii=False, indent=2))
    else:
        if result.ok:
            typer.echo(
                f"OK: rev={result.rev} parts={len(result.report['parts'])} "
                f"valid=true total_collision_mm3={result.report['total_collision_mm3']:.4f}"
            )
            for p in result.report["parts"]:
                tag = " [keepout]" if p["is_keepout"] else ""
                sx, sy, sz = p["bbox_mm"]["size"]
                typer.echo(
                    f"  - {p['name']}{tag}: {sx:.2f}x{sy:.2f}x{sz:.2f} mm, "
                    f"vol={p['volume_mm3']:.2f} mm³, faces={p['face_count']}, edges={p['edge_count']}"
                )
        else:
            typer.echo(f"FAILED: {result.error}", err=True)
            for col in result.report.get("collisions", []):
                typer.echo(
                    f"  COLLISION: {col['part_a']} <-> {col['part_b']} = {col['volume_mm3']:.4f} mm³",
                    err=True,
                )
            if result.report.get("traceback"):
                typer.echo(result.report["traceback"], err=True)

    if not result.ok:
        raise typer.Exit(code=1)


@app.command("export")
def cmd_export(
    model_path: Optional[Path] = typer.Argument(
        None,
        help="Path to model.py (defaults to session model_path or ./model.py).",
    ),
    out_dir: Path = typer.Option(
        Path("exports"),
        "-o",
        "--out-dir",
        help="Output directory for exported artifacts.",
    ),
    formats: str = typer.Option(
        ",".join(ALL_FORMATS),
        "--formats",
        "-f",
        help="Comma-separated list of formats: step,stl,3mf,dxf,pdf,html",
    ),
    paper: str = typer.Option(
        "a4",
        "--paper",
        help="Paper size for PDF engineering drawing (a4 or a3).",
    ),
    workspace_dir: Optional[Path] = typer.Option(
        None,
        "--workspace",
        "-w",
        help="Workspace directory containing .offshape/ (defaults to CWD).",
    ),
) -> None:
    """Export CAD assembly to STEP, STL, 3MF, DXF, Typst PDF drawing, and offline single-file HTML."""
    from .exporter import export_model
    from .loader import load_model

    ws = Workspace.from_path(workspace_dir)
    resolved = ws.resolve_model_path(model_path)
    if resolved is None:
        typer.echo("Error: Model path not found.", err=True)
        raise typer.Exit(code=2)

    fmt_list = [f.strip().lower() for f in formats.split(",") if f.strip()]
    loaded = load_model(resolved)
    outputs = export_model(loaded, out_dir, fmt_list, paper=paper)
    for fmt, paths in outputs.items():
        for p in paths:
            typer.echo(f"[{fmt}] {p}")


@app.command("onboard")
def cmd_onboard(
    workspace_dir: Optional[Path] = typer.Option(
        None,
        "--workspace",
        "-w",
        help="Workspace directory containing .offshape/ (defaults to CWD).",
    ),
) -> None:
    """Print current session state and standard Agent workflow SOP (offline, zero network)."""
    ws = Workspace.from_path(workspace_dir)
    session = ws.read_session() or {}
    latest = ws.read_latest_scene() or {}
    current_seq = ws.latest_commit_seq()

    model_path = session.get("model_path") or str(ws.resolve_model_path() or "model.py")
    scene_rev = latest.get("rev", 0)
    port = session.get("port")
    token = session.get("token")
    local_url = f"http://127.0.0.1:{port}/#token={token}" if port and token else "(serve not running)"
    gh_url = session.get("github_pages_url", "")

    lines = [
        "=== Offshape Agent Session ===",
        f"workspace:      {ws.root}",
        f"model_path:     {model_path}",
        f"scene_rev:      {scene_rev}",
        f"commit_seq:     {current_seq}",
        f"local_ui_url:   {local_url}",
    ]
    if gh_url:
        lines.append(f"pages_ui_url:   {gh_url}")
    lines.extend(
        [
            "",
            "=== Agent Loop SOP ===",
            f"1. Run `offshape wait --after {current_seq}` to block until the user submits annotations.",
            "2. After receiving commit.json, run `offshape progress \"Updating model based on annotations...\"`.",
            "3. Inspect overview.png / sketch_NN.png and exact B-Rep `annotations` data, then edit model_path.",
            f"4. Run `offshape build {model_path}` and verify `valid == true` and `total_collision_mm3 == 0.0`.",
            "5. If build fails or reports collisions, fix model_path and re-run `offshape build` until green.",
            "6. Loop back to `offshape wait --after <resolved_seq>` for the next user review round.",
        ]
    )
    typer.echo("\n".join(lines))


@app.command("wait")
def cmd_wait(
    after: int = typer.Option(
        ...,
        "--after",
        help="Wait for the next commit with sequence number strictly greater than this value.",
    ),
    timeout: Optional[float] = typer.Option(
        None,
        "--timeout",
        help="Optional timeout in seconds (exits with code 124 on timeout).",
    ),
    workspace_dir: Optional[Path] = typer.Option(
        None,
        "--workspace",
        "-w",
        help="Workspace directory containing .offshape/ (defaults to CWD).",
    ),
) -> None:
    """Zero-polling blocking wait for the next user commit in `.offshape/commits/`."""
    ws = Workspace.from_path(workspace_dir)
    found = wait_for_commit(ws, after=after, timeout=timeout)
    if found is None:
        typer.echo(f"Timed out waiting for commit after seq {after}.", err=True)
        raise typer.Exit(code=124)

    seq, data = found
    # Ensure seq and commit_dir paths are always clear for the agent
    enriched = {
        **data,
        "seq": data.get("seq", seq),
        "commit_dir": str(ws.commit_dir(seq)),
    }
    typer.echo(json.dumps(enriched, ensure_ascii=False, indent=2))


@app.command("progress")
def cmd_progress(
    message: str = typer.Argument(..., help="Progress banner message shown in the Web UI."),
    state: str = typer.Option(
        "working",
        "--state",
        "-s",
        help="Status state: working, idle, or error.",
    ),
    workspace_dir: Optional[Path] = typer.Option(
        None,
        "--workspace",
        "-w",
        help="Workspace directory containing .offshape/ (defaults to CWD).",
    ),
) -> None:
    """Atomically update `.offshape/status.json` for real-time Web UI progress display."""
    if state not in ("working", "idle", "error"):
        typer.echo("Error: --state must be one of: working, idle, error", err=True)
        raise typer.Exit(code=2)
    ws = Workspace.from_path(workspace_dir)
    payload = ws.write_status(state=state, message=message)
    typer.echo(json.dumps(payload, ensure_ascii=False))


@app.command("serve")
def cmd_serve(
    model_path: Optional[Path] = typer.Argument(
        None,
        help="Optional path to model.py (if absent, starts in empty 0->1 bootstrap state).",
    ),
    host: str = typer.Option("127.0.0.1", "--host", help="Bind host address."),
    port: int = typer.Option(8765, "--port", help="Bind port (auto-increments if busy unless --strict-port)."),
    strict_port: bool = typer.Option(False, "--strict-port", help="Fail instead of incrementing port if busy."),
    watch_model: bool = typer.Option(True, "--watch-model/--no-watch-model", help="Auto-rebuild when model.py changes."),
    watch_parent: Optional[int] = typer.Option(None, "--watch-parent", help="Exit cleanly if this parent PID dies."),
    idle_timeout: Optional[float] = typer.Option(None, "--idle-timeout", help="Optional idle timeout in minutes."),
    allow_origin: list[str] = typer.Option([], "--allow-origin", help="Additional allowed Origin patterns."),
    github_pages_url: str = typer.Option(
        "https://offshape.github.io/offshape/",
        "--github-pages-url",
        help="Base GitHub Pages static viewer URL printed at startup.",
    ),
    workspace_dir: Optional[Path] = typer.Option(
        None,
        "--workspace",
        "-w",
        help="Workspace directory containing .offshape/ (defaults to CWD).",
    ),
) -> None:
    """Start the lightweight Offshape local bridge server (HTTP static + WebSocket /ws/ui)."""
    from .server import run_serve

    run_serve(
        model_path=model_path,
        host=host,
        port=port,
        strict_port=strict_port,
        watch_model=watch_model,
        watch_parent=watch_parent,
        idle_timeout_minutes=idle_timeout,
        allow_origins=allow_origin,
        github_pages_url=github_pages_url,
        workspace_dir=workspace_dir,
    )


if __name__ == "__main__":
    app()
