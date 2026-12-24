"""Local Unix domain socket NDJSON IPC server & client for `offshape fetch <command>`.

Runs inside `offshape serve`'s asyncio event loop and shares `BridgeState` directly so CLI
commands can pull annotations (triggering live browser WebGL overview captures), resolve and
clear browser annotations, query B-Rep topology, update the UI status banner, and trigger
deduplicated builds — with zero port/token configuration.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import time
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .workspace import Workspace, read_json

if TYPE_CHECKING:
    from .server import BridgeState

MAX_IPC_FRAME_BYTES = 16 * 1024 * 1024  # 16 MiB


class IPCConnectionError(RuntimeError):
    """Raised when `offshape fetch` cannot connect to the local `offshape serve` Unix socket."""


class IPCCommandError(RuntimeError):
    """Raised when the running `offshape serve` rejects or fails an IPC command."""


def _resolve_rev(ws: Workspace, requested_rev: int | None) -> int:
    if isinstance(requested_rev, int) and requested_rev > 0:
        return requested_rev
    latest = ws.read_latest_scene()
    if isinstance(latest, dict) and isinstance(latest.get("rev"), int):
        return int(latest["rev"])
    revs = ws.list_scene_revs()
    return revs[-1] if revs else 0


async def _wait_for_annotations_change(
    state: BridgeState,
    *,
    after_version: int | None,
    timeout: float | None,
) -> dict[str, Any]:
    """Wait without polling until `.offshape/annotations.json` advances past `after_version`."""
    cur = state.workspace.read_annotations()
    baseline = after_version if isinstance(after_version, int) else cur["version"]
    if cur["version"] > baseline:
        return cur

    deadline = (time.monotonic() + float(timeout)) if timeout is not None and timeout > 0 else None
    while True:
        ev = state.get_annotations_event()
        cur = state.workspace.read_annotations()
        if cur["version"] > baseline:
            return cur
        remaining: float | None = None
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return cur
        try:
            await asyncio.wait_for(ev.wait(), timeout=remaining)
        except TimeoutError:
            return state.workspace.read_annotations()


async def dispatch_ipc_command(
    cmd: str,
    args: dict[str, Any],
    state: BridgeState,
) -> dict[str, Any]:
    """Execute one IPC command against `BridgeState` and return its JSON-serializable data."""
    from .server import _save_snapshots

    ws = state.workspace
    state.touch()

    if cmd == "state":
        req_rev = args.get("rev") if isinstance(args.get("rev"), int) else None
        rev = _resolve_rev(ws, req_rev)
        revs = ws.list_scene_revs()
        report = read_json(ws.rev_dir(rev) / "report.json") if rev > 0 else None
        status = ws.read_status() or {"state": "idle", "message": "Ready"}
        ann_state = ws.read_annotations()
        return {
            "model_path": str(state.model_path) if state.model_path else "",
            "latest_rev": rev,
            "revs": revs,
            "status": status,
            "report": report,
            "connected_clients": len(state.clients),
            "annotations_version": ann_state["version"],
            "pending_annotation_count": len(ann_state["annotations"]),
            "has_global_prompt": bool(ann_state["global_prompt"].strip()),
            "socket_path": str(state.socket_path),
        }

    if cmd == "annotations":
        capture_overview = bool(args.get("capture_overview", True))
        save_snapshots = bool(args.get("save_snapshots", True))
        wait_flag = bool(args.get("wait", False))
        raw_after = args.get("after_version")
        after_version = raw_after if isinstance(raw_after, int) and not isinstance(raw_after, bool) else None
        raw_timeout = args.get("timeout")
        wait_timeout = float(raw_timeout) if isinstance(raw_timeout, (int, float)) else None

        if wait_flag or after_version is not None:
            ann_state = await _wait_for_annotations_change(
                state,
                after_version=after_version,
                timeout=wait_timeout,
            )
        else:
            ann_state = ws.read_annotations()

        rev = _resolve_rev(ws, None)
        report = read_json(ws.rev_dir(rev) / "report.json") if rev > 0 else None
        status = ws.read_status() or {"state": "idle", "message": "Ready"}

        overview_b64: str | None = None
        if capture_overview and state.clients:
            overview_b64 = await state.request_browser_overview(timeout=2.5)

        sketches_payload: list[dict[str, Any]] = []
        for item in ann_state["annotations"]:
            if isinstance(item, dict) and item.get("type") == "sketch":
                b64 = item.get("sketch_png_base64")
                if isinstance(b64, str) and b64.strip():
                    sketches_payload.append({"id": item.get("id"), "png_base64": b64})

        saved: dict[str, Any] | None = None
        if save_snapshots and (overview_b64 or sketches_payload):
            try:
                saved = await asyncio.to_thread(
                    _save_snapshots,
                    ws,
                    {
                        "overview_png_base64": overview_b64,
                        "sketches": sketches_payload,
                    },
                )
            except OSError:
                saved = None

        sanitized_annotations: list[dict[str, Any]] = []
        sketch_paths = (saved or {}).get("sketch_paths") or {}
        for item in ann_state["annotations"]:
            if not isinstance(item, dict):
                continue
            copy_item = {k: v for k, v in item.items() if k != "sketch_png_base64"}
            if item.get("type") == "sketch":
                aid = str(item.get("id", ""))
                if aid in sketch_paths:
                    copy_item["sketch_path"] = sketch_paths[aid]
            sanitized_annotations.append(copy_item)

        return {
            "version": ann_state["version"],
            "updated_at": ann_state["updated_at"],
            "model_path": str(state.model_path) if state.model_path else "",
            "rev": rev,
            "status": status,
            "report_summary": (
                {
                    "valid": report.get("valid"),
                    "total_collision_mm3": report.get("total_collision_mm3"),
                    "parts": [p.get("name") for p in report.get("parts", [])],
                    "collisions": report.get("collisions", []),
                }
                if isinstance(report, dict)
                else None
            ),
            "global_prompt": ann_state["global_prompt"],
            "annotations": sanitized_annotations,
            "snapshot_dir": (saved or {}).get("snapshot_dir"),
            "overview_path": (saved or {}).get("overview_path"),
            "connected_clients": len(state.clients),
        }

    if cmd == "resolve":
        clear_all = bool(args.get("all", False))
        raw_ids = args.get("ids")
        ids: list[int] | None = None
        if raw_ids is not None:
            if not isinstance(raw_ids, list) or not all(
                isinstance(x, int) and not isinstance(x, bool) for x in raw_ids
            ):
                raise IPCCommandError("`ids` must be a list of integers.")
            ids = [int(x) for x in raw_ids]

        clear_prompt = bool(args.get("clear_prompt", True))
        expected_version = args.get("expected_version")
        if expected_version is not None and (
            not isinstance(expected_version, int) or isinstance(expected_version, bool)
        ):
            raise IPCCommandError("`expected_version` must be an integer.")
        summary = str(args.get("summary") or "").strip()

        cur = ws.read_annotations()
        if not clear_all and not ids:
            if cur["annotations"]:
                raise IPCCommandError(
                    "Specify `--ids` (e.g. --ids 1,2) or `--all` to clear active annotations."
                )
            if not clear_prompt:
                return {
                    "resolved_ids": [],
                    "remaining_count": 0,
                    "cleared_prompt": False,
                    "version": cur["version"],
                    "archive_path": None,
                }

        try:
            result = await state.resolve_annotations_from_agent(
                ids=ids,
                clear_all=clear_all,
                clear_prompt=clear_prompt,
                expected_version=expected_version,
                summary=summary,
            )
        except ValueError as exc:
            raise IPCCommandError(str(exc)) from exc

        return {
            "resolved_ids": result["resolved_ids"],
            "remaining_count": result["remaining_count"],
            "cleared_prompt": result["cleared_prompt"],
            "version": result["state"]["version"],
            "archive_path": result["archive_path"],
        }

    if cmd == "build":
        force = bool(args.get("force", False))
        if state.model_path is None or not state.model_path.is_file():
            raise IPCCommandError(f"Model file does not exist yet: {state.model_path}")

        rc, skipped = await state.run_build_subprocess(force=force)
        rev = _resolve_rev(ws, None)
        report = read_json(ws.rev_dir(rev) / "report.json") if rev > 0 else None
        status = ws.read_status() or {}
        ok = rc == 0 and bool(report and report.get("valid"))
        return {
            "ok": ok,
            "return_code": rc,
            "rev": rev,
            "skipped_unchanged": skipped,
            "status": status,
            "report": report,
        }

    if cmd == "topology":
        req_rev = args.get("rev") if isinstance(args.get("rev"), int) else None
        rev = _resolve_rev(ws, req_rev)
        if rev <= 0:
            return {"rev": 0, "total_matched": 0, "returned": 0, "entries": []}
        topo = read_json(ws.rev_dir(rev) / "topology.json") or {}
        part_filter = args.get("part")
        kind_filter = args.get("kind")
        surf_filter = args.get("surface_type")
        hole_filter = args.get("is_hole")
        limit = args.get("limit", 200)
        if not isinstance(limit, int) or limit <= 0:
            limit = 200

        matched: list[dict[str, Any]] = []
        for entry in topo.values():
            if not isinstance(entry, dict):
                continue
            if part_filter and entry.get("part") != part_filter:
                continue
            if kind_filter and entry.get("kind") != kind_filter:
                continue
            if surf_filter and str(entry.get("surface_type", "")).upper() != str(surf_filter).upper():
                continue
            if hole_filter is not None and bool(entry.get("is_hole", False)) != bool(hole_filter):
                continue
            matched.append(entry)

        return {
            "rev": rev,
            "total_matched": len(matched),
            "returned": min(len(matched), limit),
            "entries": matched[:limit],
        }

    if cmd == "status":
        message = str(args.get("message") or "").strip()
        if not message:
            raise IPCCommandError("`message` is required and cannot be empty.")
        st_name = str(args.get("state") or "working").strip().lower()
        if st_name not in ("working", "idle", "error"):
            raise IPCCommandError("`state` must be one of: working, idle, error.")
        status = ws.write_status(state=st_name, message=message)
        await state.sync_workspace_broadcast()
        return {"ok": True, "status": status}

    raise IPCCommandError(f"Unknown IPC command: {cmd}")


async def start_ipc_server(state: BridgeState) -> tuple[asyncio.AbstractServer, Path]:
    """Start the Unix domain socket NDJSON IPC server bound to `state.socket_path`."""
    sock_path = state.socket_path
    sock_path.parent.mkdir(parents=True, exist_ok=True)
    with suppress(FileNotFoundError):
        sock_path.unlink()

    async def _handle_client(
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        try:
            raw_line = await reader.readline()
            if not raw_line:
                return
            try:
                req = json.loads(raw_line.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                resp: dict[str, Any] = {"ok": False, "error": f"Invalid JSON request: {exc}"}
            else:
                if not isinstance(req, dict) or not isinstance(req.get("cmd"), str):
                    resp = {"ok": False, "error": "Request must be a JSON object with string `cmd`."}
                else:
                    raw_args = req.get("args")
                    args = raw_args if isinstance(raw_args, dict) else {}
                    try:
                        data = await dispatch_ipc_command(req["cmd"], args, state)
                        resp = {"ok": True, "data": data}
                    except IPCCommandError as exc:
                        resp = {"ok": False, "error": str(exc)}
                    except Exception as exc:  # noqa: BLE001
                        resp = {"ok": False, "error": f"IPC execution failed: {exc}"}

            writer.write((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
            await writer.drain()
        finally:
            writer.close()
            with suppress(Exception):
                await writer.wait_closed()

    server = await asyncio.start_unix_server(
        _handle_client,
        path=str(sock_path),
        limit=MAX_IPC_FRAME_BYTES,
    )
    with suppress(OSError):
        os.chmod(sock_path, 0o600)
    return server, sock_path


async def stop_ipc_server(
    server: asyncio.AbstractServer | None,
    socket_path: Path | None,
) -> None:
    """Close the Unix socket server and remove its socket file."""
    if server is not None:
        server.close()
        with suppress(Exception):
            await server.wait_closed()
    if socket_path is not None:
        with suppress(FileNotFoundError, OSError):
            socket_path.unlink()


def send_ipc_request(
    workspace: Workspace,
    cmd: str,
    args: dict[str, Any] | None = None,
    *,
    socket_path: Path | None = None,
    timeout: float | None = 180.0,
) -> dict[str, Any]:
    """Send a synchronous NDJSON request to the local `offshape serve` Unix socket."""
    target = socket_path or workspace.resolve_socket_path()
    payload = (json.dumps({"cmd": cmd, "args": args or {}}, ensure_ascii=False) + "\n").encode("utf-8")

    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        if timeout is not None and timeout > 0:
            sock.settimeout(timeout)
        try:
            sock.connect(str(target))
        except (FileNotFoundError, ConnectionRefusedError, OSError) as exc:
            raise IPCConnectionError(
                f"Cannot connect to Offshape IPC socket at {target} ({exc}). "
                f"Start the preview server first with `offshape serve`."
            ) from exc

        sock.sendall(payload)
        sock.shutdown(socket.SHUT_WR)

        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > MAX_IPC_FRAME_BYTES:
                raise IPCCommandError("IPC response exceeded maximum frame size.")

    raw = b"".join(chunks).decode("utf-8", errors="replace").strip()
    if not raw:
        raise IPCConnectionError(f"Empty response from Offshape IPC socket {target}.")

    resp = json.loads(raw)
    if not isinstance(resp, dict):
        raise IPCCommandError("Malformed IPC response from Offshape server.")
    if not resp.get("ok"):
        raise IPCCommandError(str(resp.get("error") or "Unknown IPC error"))
    return resp.get("data")


def format_annotations_markdown(data: dict[str, Any]) -> str:
    """Format `fetch annotations` payload as concise structured Markdown for agent consumption."""
    model_path = data.get("model_path") or "model.py"
    rev = data.get("rev") or 0
    version = data.get("version") or 0
    lines: list[str] = [
        "## Offshape Review Annotations",
        f"- **Model:** `{model_path}` (Rev {rev}, annotation version {version})",
    ]

    summary = data.get("report_summary")
    if isinstance(summary, dict):
        valid = summary.get("valid")
        cols = summary.get("collisions") or []
        parts = ", ".join(str(p) for p in (summary.get("parts") or []))
        if valid:
            lines.append(f"- **Build Status:** Valid ({len(summary.get('parts') or [])} parts, 0 collisions)")
        else:
            lines.append(f"- **Build Status:** Invalid (collision: {summary.get('total_collision_mm3', 0.0):.4f} mm³)")
        if parts:
            lines.append(f"- **Parts:** {parts}")
        if cols:
            desc = "; ".join(f"{c['part_a']} <-> {c['part_b']}: {c['volume_mm3']:.4f} mm³" for c in cols)
            lines.append(f"- **Collisions:** {desc}")

    status = data.get("status")
    if isinstance(status, dict) and status.get("state") == "error":
        lines.append(f"- **Latest Build Error:** {status.get('message', '')}")

    if data.get("overview_path"):
        lines.append(f"- **Annotated 3D Overview:** `{data['overview_path']}`")

    prompt = str(data.get("global_prompt") or "").strip()
    if prompt:
        lines.extend(["", "### Review Notes", prompt])

    anns = data.get("annotations") or []
    if anns:
        lines.extend(["", "### Annotations"])
        for item in anns:
            if not isinstance(item, dict):
                continue
            aid = item.get("id")
            atype = item.get("type")
            comment = str(item.get("comment") or "").strip()
            if atype == "pin":
                lines.append(f"- **#{aid} Pin** on `{item.get('entity_id', '')}`")
                if item.get("pick_xyz_mm"):
                    x, y, z = item["pick_xyz_mm"]
                    lines.append(f"  - Pick point: ({x:.2f}, {y:.2f}, {z:.2f}) mm")
                delta = item.get("drag_delta_mm")
                if isinstance(delta, list) and any(abs(float(v)) > 1e-4 for v in delta):
                    lines.append(f"  - Requested offset: Δ=({delta[0]:.2f}, {delta[1]:.2f}, {delta[2]:.2f}) mm")
                if comment:
                    lines.append(f"  - Request: {comment}")
            elif atype == "dimension":
                lines.append(
                    f"- **#{aid} Measure** `{item.get('entity_a', '')}` <-> `{item.get('entity_b', '')}`: "
                    f"**{float(item.get('current_mm', 0.0)):.2f} mm** ({item.get('method', '')})"
                )
                if comment:
                    lines.append(f"  - Request: {comment}")
            elif atype == "sketch":
                view = str(item.get("source_view") or "3d").upper()
                lines.append(f"- **#{aid} Sketch** ({view} view)")
                if item.get("sketch_path"):
                    lines.append(f"  - Image: `{item['sketch_path']}`")
                if comment:
                    lines.append(f"  - Request: {comment}")

    return "\n".join(lines)
