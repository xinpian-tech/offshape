"""Exact OCCT HLRBRep_Algo 4-view orthographic + isometric engineering drawing SVG generator."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable
from xml.sax.saxutils import escape

import build123d as bd
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.GCPnts import GCPnts_UniformDeflection


@dataclass
class ProjectedView:
    name: str
    label: str
    viewpoint: tuple[float, float, float]
    up: tuple[float, float, float]
    visible_polylines: list[list[tuple[float, float]]]
    hidden_polylines: list[list[tuple[float, float]]]
    xmin: float
    xmax: float
    ymin: float
    ymax: float

    @property
    def width(self) -> float:
        return max(self.xmax - self.xmin, 1e-3)

    @property
    def height(self) -> float:
        return max(self.ymax - self.ymin, 1e-3)


def _sample_2d_edges(shapes: Iterable[bd.Edge], deflection: float = 0.08) -> list[list[tuple[float, float]]]:
    """Discretize projected 2D OCCT edges (Z=0 plane) into crisp SVG polylines."""
    polylines: list[list[tuple[float, float]]] = []
    if hasattr(shapes, "edges"):
        edge_iter = shapes.edges()
    else:
        edge_iter = shapes
    for bd_edge in edge_iter:
        edge = bd_edge.wrapped
        try:
            curve = BRepAdaptor_Curve(edge)
            discretizer = GCPnts_UniformDeflection(curve, deflection)
            pts: list[tuple[float, float]] = []
            if discretizer.IsDone() and discretizer.NbPoints() >= 2:
                for i in range(1, discretizer.NbPoints() + 1):
                    p = curve.Value(discretizer.Parameter(i))
                    pts.append((float(p.X()), float(p.Y())))
            else:
                p0 = curve.Value(curve.FirstParameter())
                p1 = curve.Value(curve.LastParameter())
                pts = [(float(p0.X()), float(p0.Y())), (float(p1.X()), float(p1.Y()))]
            if len(pts) >= 2:
                polylines.append(pts)
        except Exception:
            continue
    return polylines


def _compute_bounds(polylines: Iterable[list[tuple[float, float]]]) -> tuple[float, float, float, float]:
    xs: list[float] = []
    ys: list[float] = []
    for pl in polylines:
        for x, y in pl:
            xs.append(x)
            ys.append(y)
    if not xs:
        return (0.0, 1.0, 0.0, 1.0)
    return (min(xs), max(xs), min(ys), max(ys))


def _project_view(
    assembly: bd.Compound,
    *,
    name: str,
    label: str,
    viewpoint: tuple[float, float, float],
    up: tuple[float, float, float],
) -> ProjectedView:
    vis, hid = assembly.drawing_view(viewpoint, up=up)
    vis_pl = _sample_2d_edges(vis)
    hid_pl = _sample_2d_edges(hid)
    xmin, xmax, ymin, ymax = _compute_bounds([*vis_pl, *hid_pl])
    return ProjectedView(
        name=name,
        label=label,
        viewpoint=viewpoint,
        up=up,
        visible_polylines=vis_pl,
        hidden_polylines=hid_pl,
        xmin=xmin,
        xmax=xmax,
        ymin=ymin,
        ymax=ymax,
    )


def _format_polyline(
    pts: list[tuple[float, float]],
    *,
    tx: float,
    ty: float,
    scale: float,
    ymax: float,
) -> str:
    # Flip Y for SVG coordinate system (Y grows downward)
    coords = [f"{tx + x * scale:.3f},{ty + (ymax - y) * scale:.3f}" for x, y in pts]
    return " ".join(coords)


def _dimension_line_svg(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    text: str,
    *,
    horizontal: bool = True,
) -> str:
    mx = (x1 + x2) / 2.0
    my = (y1 + y2) / 2.0
    parts = [
        f'<line x1="{x1:.2f}" y1="{y1:.2f}" x2="{x2:.2f}" y2="{y2:.2f}" '
        f'stroke="#1d4ed8" stroke-width="0.9" marker-start="url(#arrow-start)" marker-end="url(#arrow-end)" />',
    ]
    if horizontal:
        parts.append(
            f'<text x="{mx:.2f}" y="{my - 4:.2f}" text-anchor="middle" '
            f'font-family="monospace" font-size="11" fill="#1d4ed8">{escape(text)}</text>'
        )
    else:
        parts.append(
            f'<text x="{mx - 6:.2f}" y="{my:.2f}" text-anchor="middle" '
            f'transform="rotate(-90 {mx - 6:.2f} {my:.2f})" '
            f'font-family="monospace" font-size="11" fill="#1d4ed8">{escape(text)}</text>'
        )
    return "\n".join(parts)


def generate_four_view_svg(
    parts: dict[str, bd.Shape],
    *,
    title: str = "Offshape Engineering Views",
    canvas_width: float = 1200.0,
    canvas_height: float = 840.0,
) -> str:
    """Generate a crisp 4-view (Front / Top / Right / Isometric) engineering drawing SVG.

    Uses OpenCASCADE HLRBRep_Algo via `build123d` `drawing_view`:
      - Front: (0, -1, 0), up (0, 0, 1)
      - Top:   (0, 0, 1),  up (0, 1, 0)
      - Right: (1, 0, 0),  up (0, 0, 1)
      - Iso:   (1, -1, 1), up (0, 0, 1)
    Includes solid visible edges, ISO-dashed hidden edges, and overall envelope dimensions (mm).
    """
    assembly = bd.Compound(children=list(parts.values()))
    bb = assembly.bounding_box()
    size_x = float(bb.size.X)
    size_y = float(bb.size.Y)
    size_z = float(bb.size.Z)

    views = {
        "top": _project_view(
            assembly,
            name="top",
            label="TOP VIEW (XY)",
            viewpoint=(0, 0, 1),
            up=(0, 1, 0),
        ),
        "front": _project_view(
            assembly,
            name="front",
            label="FRONT VIEW (XZ)",
            viewpoint=(0, -1, 0),
            up=(0, 0, 1),
        ),
        "right": _project_view(
            assembly,
            name="right",
            label="RIGHT VIEW (YZ)",
            viewpoint=(1, 0, 0),
            up=(0, 0, 1),
        ),
        "iso": _project_view(
            assembly,
            name="iso",
            label="ISOMETRIC VIEW",
            viewpoint=(1, -1, 1),
            up=(0, 0, 1),
        ),
    }

    # Layout in 2x2 grid (Third-angle style: Top above Front, Right beside Front, Iso top-right)
    margin = 36.0
    header_h = 34.0
    cell_gap = 24.0
    inner_w = canvas_width - 2 * margin - cell_gap
    inner_h = canvas_height - 2 * margin - header_h - cell_gap
    cell_w = inner_w / 2.0
    cell_h = inner_h / 2.0
    pad_x = 58.0
    pad_y = 48.0

    # Shared uniform scale across all three orthographic views for 1:1 visual proportionality
    ortho_max_w = max(views["top"].width, views["front"].width, views["right"].width)
    ortho_max_h = max(views["top"].height, views["front"].height, views["right"].height)
    ortho_scale = min((cell_w - 2 * pad_x) / ortho_max_w, (cell_h - 2 * pad_y) / ortho_max_h)
    iso_scale = min(
        (cell_w - 2 * pad_x) / views["iso"].width,
        (cell_h - 2 * pad_y) / views["iso"].height,
    )

    grid_positions = {
        "top": (margin, margin + header_h),
        "iso": (margin + cell_w + cell_gap, margin + header_h),
        "front": (margin, margin + header_h + cell_h + cell_gap),
        "right": (margin + cell_w + cell_gap, margin + header_h + cell_h + cell_gap),
    }

    svg_lines: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {canvas_width:.0f} {canvas_height:.0f}" '
        f'width="{canvas_width:.0f}" height="{canvas_height:.0f}">',
        "<defs>",
        '  <marker id="arrow-end" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto">',
        '    <path d="M 0 1 L 10 5 L 0 9 z" fill="#1d4ed8"/>',
        "  </marker>",
        '  <marker id="arrow-start" viewBox="0 0 10 10" refX="1" refY="5" markerWidth="6" markerHeight="6" orient="auto">',
        '    <path d="M 10 1 L 0 5 L 10 9 z" fill="#1d4ed8"/>',
        "  </marker>",
        "</defs>",
        f'<rect x="0" y="0" width="{canvas_width:.0f}" height="{canvas_height:.0f}" fill="#ffffff"/>',
        f'<rect x="12" y="12" width="{canvas_width - 24:.0f}" height="{canvas_height - 24:.0f}" '
        f'fill="none" stroke="#1e293b" stroke-width="1.5"/>',
        f'<text x="28" y="38" font-family="sans-serif" font-size="15" font-weight="600" fill="#0f172a">'
        f'{escape(title)}</text>',
        f'<text x="{canvas_width - 28:.0f}" y="38" text-anchor="end" font-family="monospace" font-size="12" fill="#334155">'
        f'Envelope: {size_x:.2f} x {size_y:.2f} x {size_z:.2f} mm | Ortho Scale: {ortho_scale:.3f}:1</text>',
    ]

    for key in ("top", "iso", "front", "right"):
        v = views[key]
        cx, cy = grid_positions[key]
        sc = iso_scale if key == "iso" else ortho_scale
        draw_w = v.width * sc
        draw_h = v.height * sc
        tx = cx + (cell_w - draw_w) / 2.0 - v.xmin * sc
        ty = cy + (cell_h - draw_h) / 2.0
        box_x0 = cx + (cell_w - draw_w) / 2.0
        box_y0 = ty
        box_x1 = box_x0 + draw_w
        box_y1 = box_y0 + draw_h

        svg_lines.append(f'<g id="view-{key}">')
        svg_lines.append(
            f'  <rect x="{cx:.1f}" y="{cy:.1f}" width="{cell_w:.1f}" height="{cell_h:.1f}" '
            f'fill="#f8fafc" stroke="#cbd5e1" stroke-width="1"/>'
        )
        svg_lines.append(
            f'  <text x="{cx + 12:.1f}" y="{cy + 20:.1f}" font-family="monospace" '
            f'font-size="11" font-weight="600" fill="#475569">{escape(v.label)}</text>'
        )

        # Hidden edges layer (ISO dashed thin gray)
        svg_lines.append(
            '  <g class="hidden-lines" fill="none" stroke="#64748b" stroke-width="0.85" '
            'stroke-dasharray="5,3" stroke-linecap="round" stroke-linejoin="round">'
        )
        for pl in v.hidden_polylines:
            pts_str = _format_polyline(pl, tx=tx, ty=ty, scale=sc, ymax=v.ymax)
            svg_lines.append(f'    <polyline points="{pts_str}"/>')
        svg_lines.append("  </g>")

        # Visible edges layer (crisp solid black)
        svg_lines.append(
            '  <g class="visible-lines" fill="none" stroke="#0f172a" stroke-width="1.6" '
            'stroke-linecap="round" stroke-linejoin="round">'
        )
        for pl in v.visible_polylines:
            pts_str = _format_polyline(pl, tx=tx, ty=ty, scale=sc, ymax=v.ymax)
            svg_lines.append(f'    <polyline points="{pts_str}"/>')
        svg_lines.append("  </g>")

        # Overall envelope dimensions on orthographic views
        if key == "front":
            # Width (X) below, Height (Z) on left
            dim_y = min(box_y1 + 22.0, cy + cell_h - 14.0)
            dim_x = max(box_x0 - 22.0, cx + 24.0)
            svg_lines.append(
                f'  <line x1="{box_x0:.2f}" y1="{box_y1 + 3:.2f}" x2="{box_x0:.2f}" y2="{dim_y + 4:.2f}" stroke="#93c5fd" stroke-width="0.7"/>'
            )
            svg_lines.append(
                f'  <line x1="{box_x1:.2f}" y1="{box_y1 + 3:.2f}" x2="{box_x1:.2f}" y2="{dim_y + 4:.2f}" stroke="#93c5fd" stroke-width="0.7"/>'
            )
            svg_lines.append(_dimension_line_svg(box_x0, dim_y, box_x1, dim_y, f"X = {size_x:.2f} mm", horizontal=True))
            svg_lines.append(
                f'  <line x1="{box_x0 - 3:.2f}" y1="{box_y0:.2f}" x2="{dim_x - 4:.2f}" y2="{box_y0:.2f}" stroke="#93c5fd" stroke-width="0.7"/>'
            )
            svg_lines.append(
                f'  <line x1="{box_x0 - 3:.2f}" y1="{box_y1:.2f}" x2="{dim_x - 4:.2f}" y2="{box_y1:.2f}" stroke="#93c5fd" stroke-width="0.7"/>'
            )
            svg_lines.append(_dimension_line_svg(dim_x, box_y0, dim_x, box_y1, f"Z = {size_z:.2f} mm", horizontal=False))
        elif key == "top":
            dim_x = max(box_x0 - 22.0, cx + 24.0)
            svg_lines.append(
                f'  <line x1="{box_x0 - 3:.2f}" y1="{box_y0:.2f}" x2="{dim_x - 4:.2f}" y2="{box_y0:.2f}" stroke="#93c5fd" stroke-width="0.7"/>'
            )
            svg_lines.append(
                f'  <line x1="{box_x0 - 3:.2f}" y1="{box_y1:.2f}" x2="{dim_x - 4:.2f}" y2="{box_y1:.2f}" stroke="#93c5fd" stroke-width="0.7"/>'
            )
            svg_lines.append(_dimension_line_svg(dim_x, box_y0, dim_x, box_y1, f"Y = {size_y:.2f} mm", horizontal=False))
        elif key == "right":
            dim_y = min(box_y1 + 22.0, cy + cell_h - 14.0)
            svg_lines.append(
                f'  <line x1="{box_x0:.2f}" y1="{box_y1 + 3:.2f}" x2="{box_x0:.2f}" y2="{dim_y + 4:.2f}" stroke="#93c5fd" stroke-width="0.7"/>'
            )
            svg_lines.append(
                f'  <line x1="{box_x1:.2f}" y1="{box_y1 + 3:.2f}" x2="{box_x1:.2f}" y2="{dim_y + 4:.2f}" stroke="#93c5fd" stroke-width="0.7"/>'
            )
            svg_lines.append(_dimension_line_svg(box_x0, dim_y, box_x1, dim_y, f"Y = {size_y:.2f} mm", horizontal=True))

        svg_lines.append("</g>")

    svg_lines.append("</svg>\n")
    return "\n".join(svg_lines)


def export_four_view_dxf(parts: dict[str, bd.Shape], out_path: str) -> None:
    """Export 1:1 mm exact 2D orthographic projections (Front / Top / Right) to a DXF file."""
    assembly = bd.Compound(children=list(parts.values()))
    bb = assembly.bounding_box()
    gap = max(float(bb.size.X), float(bb.size.Y), float(bb.size.Z)) * 0.35 + 15.0

    front_vis, front_hid = assembly.drawing_view((0, -1, 0), up=(0, 0, 1))
    top_vis, top_hid = assembly.drawing_view((0, 0, 1), up=(0, 1, 0))
    right_vis, right_hid = assembly.drawing_view((1, 0, 0), up=(0, 0, 1))

    # Offset top above front, right to the right of front (1:1 mm)
    front_vis_c = bd.Compound(children=list(front_vis)) if len(front_vis) else None
    front_hid_c = bd.Compound(children=list(front_hid)) if len(front_hid) else None
    top_vis_c = bd.Compound(children=list(top_vis)) if len(top_vis) else None
    top_hid_c = bd.Compound(children=list(top_hid)) if len(top_hid) else None
    right_vis_c = bd.Compound(children=list(right_vis)) if len(right_vis) else None
    right_hid_c = bd.Compound(children=list(right_hid)) if len(right_hid) else None

    fb = front_vis_c.bounding_box() if front_vis_c else bb
    tb = top_vis_c.bounding_box() if top_vis_c else bb
    rb = right_vis_c.bounding_box() if right_vis_c else bb

    top_dy = (fb.max.Y - tb.min.Y) + gap
    right_dx = (fb.max.X - rb.min.X) + gap

    dxf = bd.ExportDXF(unit=bd.Unit.MM)
    dxf.add_layer("VISIBLE", color="#000000", line_weight=0.35, line_type=bd.LineType.CONTINUOUS)
    dxf.add_layer("HIDDEN", color="#666666", line_weight=0.18, line_type=bd.LineType.ISO_DASH)

    for vis_c, hid_c, offset in [
        (front_vis_c, front_hid_c, bd.Pos(0, 0, 0)),
        (top_vis_c, top_hid_c, bd.Pos(0, top_dy, 0)),
        (right_vis_c, right_hid_c, bd.Pos(right_dx, 0, 0)),
    ]:
        if vis_c is not None:
            dxf.add_shape(offset * vis_c, layer="VISIBLE")
        if hid_c is not None:
            dxf.add_shape(offset * hid_c, layer="HIDDEN")

    dxf.write(out_path)
