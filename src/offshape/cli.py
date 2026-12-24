"""Offshape CLI entrypoints (`build`, `export`, `serve`, `fetch`)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Annotated, Optional

import typer

from . import __version__
from .workspace import Workspace

ALL_FORMATS = ("step", "stl", "3mf", "dxf", "pdf", "html")

WorkspaceOption = Annotated[
    Path | None,
    typer.Option("--workspace", "-w", help="Workspace directory containing .offshape/ (defaults to CWD)."),
]

SocketOption = Annotated[
    Path | None,
    typer.Option("--socket", help="Explicit Unix socket path (defaults to .offshape/session.json)."),
]

app = typer.Typer(
    name="offshape",
    help="Lightweight local AI-CAD collaborative workbench (OpenCASCADE / build123d).",
    no_args_is_help=True,
)

fetch_app = typer.Typer(
    name="fetch",
    help="Interact with the running `offshape serve` instance over its local Unix domain socket.",
    no_args_is_help=True,
)
app.add_typer(fetch_app, name="fetch")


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
    workspace_dir: WorkspaceOption = None,
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Print full build report as JSON to stdout.",
    ),
    if_changed: bool = typer.Option(
        False,
        "--if-changed",
        help="Skip rebuilding when source files match the latest published revision digest.",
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

    result = build_model(resolved, workspace=ws, skip_if_unchanged=if_changed)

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
    workspace_dir: WorkspaceOption = None,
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
    workspace_dir: WorkspaceOption = None,
) -> None:
    """Start the lightweight Offshape local preview server (HTTP static + WebSocket /ws/ui)."""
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
        workspace_dir=workspace_dir,
    )


def _invoke_fetch(
    cmd: str,
    args: dict[str, object],
    *,
    workspace_dir: Path | None,
    socket_path: Path | None,
    timeout: float | None = 180.0,
) -> dict[str, object]:
    from .ipc import IPCCommandError, IPCConnectionError, send_ipc_request

    ws = Workspace.from_path(workspace_dir)
    try:
        return send_ipc_request(ws, cmd, args, socket_path=socket_path, timeout=timeout)
    except IPCConnectionError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=2)
    except IPCCommandError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1)


def _parse_id_list(raw_values: list[str]) -> list[int]:
    ids: list[int] = []
    for raw in raw_values:
        for part in raw.split(","):
            tok = part.strip()
            if not tok:
                continue
            try:
                ids.append(int(tok))
            except ValueError as exc:
                raise typer.BadParameter(f"Invalid annotation ID: {tok!r}") from exc
    return ids


@fetch_app.command("state")
def cmd_fetch_state(
    rev: Optional[int] = typer.Option(None, "--rev", help="Optional scene revision to inspect."),
    workspace_dir: WorkspaceOption = None,
    socket_path: SocketOption = None,
) -> None:
    """Get current model path, latest revision, build status, collisions, and pending annotation count."""
    args: dict[str, object] = {}
    if rev is not None:
        args["rev"] = rev
    data = _invoke_fetch("state", args, workspace_dir=workspace_dir, socket_path=socket_path)
    typer.echo(json.dumps(data, ensure_ascii=False, indent=2))


@fetch_app.command("annotations")
def cmd_fetch_annotations(
    overview: bool = typer.Option(
        True,
        "--overview/--no-overview",
        help="Request a live annotated 3D overview PNG from the connected browser.",
    ),
    snapshots: bool = typer.Option(
        True,
        "--snapshots/--no-snapshots",
        help="Save overview and sketch PNGs under .offshape/snapshots/.",
    ),
    wait: bool = typer.Option(
        False,
        "--wait",
        help="Block without polling until a new annotation update arrives from the browser.",
    ),
    after_version: Optional[int] = typer.Option(
        None,
        "--after-version",
        help="Block until annotation version exceeds this integer (implies waiting).",
    ),
    timeout: Optional[float] = typer.Option(
        None,
        "--timeout",
        help="Optional timeout in seconds when waiting for new annotations.",
    ),
    fmt: str = typer.Option(
        "json",
        "--format",
        "-f",
        help="Output format: `json` or `md`.",
    ),
    workspace_dir: WorkspaceOption = None,
    socket_path: SocketOption = None,
) -> None:
    """Pull pending human review annotations (pins, measures, sketches, notes) and snapshot paths."""
    from .ipc import format_annotations_markdown

    args: dict[str, object] = {
        "capture_overview": overview,
        "save_snapshots": snapshots,
        "wait": wait,
    }
    if after_version is not None:
        args["after_version"] = after_version
    if timeout is not None:
        args["timeout"] = timeout

    sock_timeout = (timeout + 10.0) if timeout is not None else (None if (wait or after_version is not None) else 30.0)
    data = _invoke_fetch(
        "annotations",
        args,
        workspace_dir=workspace_dir,
        socket_path=socket_path,
        timeout=sock_timeout,
    )
    if fmt.strip().lower() == "md":
        typer.echo(format_annotations_markdown(data))
    else:
        typer.echo(json.dumps(data, ensure_ascii=False, indent=2))


@fetch_app.command("resolve")
def cmd_fetch_resolve(
    ids: list[str] = typer.Option(
        [],
        "--ids",
        "--id",
        help="Annotation IDs to resolve (comma-separated or repeated, e.g. --ids 1,2).",
    ),
    clear_all: bool = typer.Option(
        False,
        "--all",
        help="Resolve and clear all active annotations.",
    ),
    clear_prompt: bool = typer.Option(
        True,
        "--clear-prompt/--keep-prompt",
        help="Clear the global review notes box when no annotations remain.",
    ),
    expected_version: Optional[int] = typer.Option(
        None,
        "--expected-version",
        help="Guard `--all` against clearing newly added human annotations.",
    ),
    summary: str = typer.Option(
        "",
        "--summary",
        "-s",
        help="Short summary shown in the browser UI after clearing.",
    ),
    workspace_dir: WorkspaceOption = None,
    socket_path: SocketOption = None,
) -> None:
    """Resolve and clear addressed annotations from the server and live browser UI."""
    parsed_ids = _parse_id_list(ids)
    args: dict[str, object] = {
        "all": clear_all,
        "clear_prompt": clear_prompt,
        "summary": summary,
    }
    if parsed_ids:
        args["ids"] = parsed_ids
    if expected_version is not None:
        args["expected_version"] = expected_version
    data = _invoke_fetch("resolve", args, workspace_dir=workspace_dir, socket_path=socket_path)
    typer.echo(json.dumps(data, ensure_ascii=False, indent=2))


@fetch_app.command("topology")
def cmd_fetch_topology(
    part: Optional[str] = typer.Option(None, "--part", help="Filter by exact part name."),
    kind: Optional[str] = typer.Option(None, "--kind", help="Filter by kind (`face` or `edge`)."),
    surface: Optional[str] = typer.Option(None, "--surface", help="Filter faces by surface type (e.g. CYLINDER, PLANE)."),
    holes: Optional[bool] = typer.Option(None, "--holes/--non-holes", help="Filter cylindrical faces by hole flag."),
    rev: Optional[int] = typer.Option(None, "--rev", help="Optional scene revision (defaults to latest)."),
    limit: int = typer.Option(200, "--limit", help="Maximum number of topology entries to return."),
    workspace_dir: WorkspaceOption = None,
    socket_path: SocketOption = None,
) -> None:
    """Query parsed OpenCASCADE B-Rep face and edge topology entries."""
    args: dict[str, object] = {"limit": limit}
    if part is not None:
        args["part"] = part
    if kind is not None:
        args["kind"] = kind
    if surface is not None:
        args["surface_type"] = surface
    if holes is not None:
        args["is_hole"] = holes
    if rev is not None:
        args["rev"] = rev
    data = _invoke_fetch("topology", args, workspace_dir=workspace_dir, socket_path=socket_path)
    typer.echo(json.dumps(data, ensure_ascii=False, indent=2))


@fetch_app.command("build")
def cmd_fetch_build(
    force: bool = typer.Option(
        False,
        "--force",
        help="Force a rebuild even if source files match the latest revision digest.",
    ),
    workspace_dir: WorkspaceOption = None,
    socket_path: SocketOption = None,
) -> None:
    """Trigger or await a deduplicated CAD build through the running `offshape serve` instance."""
    data = _invoke_fetch("build", {"force": force}, workspace_dir=workspace_dir, socket_path=socket_path)
    typer.echo(json.dumps(data, ensure_ascii=False, indent=2))
    if not data.get("ok"):
        raise typer.Exit(code=1)


@fetch_app.command("status")
def cmd_fetch_status(
    message: str = typer.Argument(..., help="Status message to display in the browser UI."),
    state: str = typer.Option(
        "working",
        "--state",
        help="Status state: `working`, `idle`, or `error`.",
    ),
    workspace_dir: WorkspaceOption = None,
    socket_path: SocketOption = None,
) -> None:
    """Update the live status banner in the connected Offshape browser UI."""
    data = _invoke_fetch(
        "status",
        {"message": message, "state": state},
        workspace_dir=workspace_dir,
        socket_path=socket_path,
    )
    typer.echo(json.dumps(data, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    app()
