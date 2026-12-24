"""Exact OCCT HLRBRep_Algo 4-view orthographic + isometric engineering drawing SVG generator."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable
from xml.sax.saxutils import escape

import build123d as bd
from build123d.topology.one_d import TOLERANCE, _drop_subset_edges, _merge_edges
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRepLib import BRepLib
from OCP.GCPnts import GCPnts_UniformDeflection
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
from OCP.HLRAlgo import HLRAlgo_Projector
from OCP.HLRBRep import HLRBRep_Algo, HLRBRep_HLRToShape
from OCP.TopAbs import TopAbs_EDGE
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS


# View direction and up vectors in model coordinates.
_VIEWS = {
    "top": ("TOP VIEW (XY)", (0, 0, 1), (0, 1, 0)),
    "front": ("FRONT VIEW (XZ)", (0, -1, 0), (0, 0, 1)),
    "right": ("RIGHT VIEW (YZ)", (1, 0, 0), (0, 0, 1)),
    "iso": ("ISOMETRIC VIEW", (1, -1, 1), (0, 0, 1)),
}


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


def _sample_view(name: str, vis: bd.ShapeList, hid: bd.ShapeList) -> ProjectedView:
    label, viewpoint, up = _VIEWS[name]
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


def _edge_quant_key(
    bd_edge: bd.Edge,
) -> tuple[tuple[float, float], tuple[float, float], tuple[float, float]] | None:
    """Return a quantized symmetric endpoint/midpoint key for O(N) projected-edge deduplication."""
    try:
        curve = BRepAdaptor_Curve(bd_edge.wrapped)
        t0 = curve.FirstParameter()
        t1 = curve.LastParameter()
        p0 = curve.Value(t0)
        pm = curve.Value(0.5 * (t0 + t1))
        p1 = curve.Value(t1)
    except Exception:
        return None
    if (
        abs(p0.X() - p1.X()) < 1e-3
        and abs(p0.Y() - p1.Y()) < 1e-3
        and abs(p0.X() - pm.X()) < 1e-3
        and abs(p0.Y() - pm.Y()) < 1e-3
    ):
        return None
    k0 = (round(float(p0.X()), 2), round(float(p0.Y()), 2))
    km = (round(float(pm.X()), 2), round(float(pm.Y()), 2))
    k1 = (round(float(p1.X()), 2), round(float(p1.Y()), 2))
    return (k0, km, k1) if k0 <= k1 else (k1, km, k0)


def _extract_ocp_edges(compounds: tuple[Any, ...]) -> list[Any]:
    """Extract OCCT TopoDS_Edge objects from HLR result compounds and build 3D curves."""
    edges: list[Any] = []
    for comp in compounds:
        if comp.IsNull():
            continue
        explorer = TopExp_Explorer(comp, TopAbs_EDGE)
        while explorer.More():
            edge = TopoDS.Edge(explorer.Current())
            BRepLib.BuildCurves3d_s(edge, TOLERANCE)
            edges.append(edge)
            explorer.Next()
    return edges


def _dedup_edges_fast(edges: list[bd.Edge], seen_keys: set[Any] | None = None) -> list[bd.Edge]:
    keys = seen_keys if seen_keys is not None else set()
    kept: list[bd.Edge] = []
    for edge in edges:
        k = _edge_quant_key(edge)
        if k is not None and k not in keys:
            keys.add(k)
            kept.append(edge)
    return kept


def _project_hlr_view(
    assembly: bd.Compound,
    direction: tuple[float, float, float],
    up: tuple[float, float, float],
) -> tuple[bd.ShapeList, bd.ShapeList]:
    """Project an assembly along a true orthographic direction using OCCT HLRBRep_Algo."""
    if assembly.is_empty:
        return (bd.ShapeList(), bd.ShapeList())

    hlr = HLRBRep_Algo()
    hlr.Add(assembly.wrapped)
    ax2 = gp_Ax2(
        gp_Pnt(0.0, 0.0, 0.0),
        gp_Dir(float(direction[0]), float(direction[1]), float(direction[2])),
    )
    ax2.SetYDirection(gp_Dir(float(up[0]), float(up[1]), float(up[2])))
    hlr.Projector(HLRAlgo_Projector(ax2))
    hlr.Update()
    hlr.Hide()
    hlr_shapes = HLRBRep_HLRToShape(hlr)

    vis_ocp = _extract_ocp_edges(
        (hlr_shapes.VCompound(), hlr_shapes.Rg1LineVCompound(), hlr_shapes.OutLineVCompound())
    )
    hid_ocp = _extract_ocp_edges(
        (hlr_shapes.HCompound(), hlr_shapes.OutLineHCompound(), hlr_shapes.Rg1LineHCompound())
    )

    vis_analytic = [bd.Edge(e).to_analytic() for e in vis_ocp]
    if len(vis_analytic) <= 1200:
        visible = _merge_edges(_drop_subset_edges(vis_analytic, None, TOLERANCE), TOLERANCE)
    else:
        visible = _dedup_edges_fast(vis_analytic)

    if len(hid_ocp) <= 800:
        hid_analytic = [bd.Edge(e).to_analytic() for e in hid_ocp]
        hidden = _merge_edges(_drop_subset_edges(hid_analytic, visible, TOLERANCE), TOLERANCE)
    else:
        seen_keys = {k for k in (_edge_quant_key(e) for e in visible) if k is not None}
        hidden = _dedup_edges_fast([bd.Edge(e) for e in hid_ocp], seen_keys=seen_keys)

    return (bd.ShapeList(visible), bd.ShapeList(hidden))


class DrawingViews:
    """Share exact visible and hidden edges between vector exports of one model."""

    def __init__(self, parts: dict[str, bd.Shape], *, include_iso: bool = True) -> None:
        assembly = bd.Compound(children=list(parts.values()))
        self.bounds = assembly.bounding_box()
        self.projections = {
            name: _project_hlr_view(assembly, direction, up)
            for name, (_, direction, up) in _VIEWS.items()
            if include_iso or name != "iso"
        }

    def svg(
        self,
        *,
        title: str = "Offshape Engineering Views",
        canvas_width: float = 1200.0,
        canvas_height: float = 840.0,
    ) -> str:
        """Render four views with a shared orthographic scale and envelope dimensions."""
        size_x, size_y, size_z = self.bounds.size
        views = {name: _sample_view(name, *edges) for name, edges in self.projections.items()}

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

            if key in ("front", "right"):
                dim_y = min(box_y1 + 22.0, cy + cell_h - 14.0)
                label = f"X = {size_x:.2f} mm" if key == "front" else f"Y = {size_y:.2f} mm"
                for x in (box_x0, box_x1):
                    svg_lines.append(
                        f'  <line x1="{x:.2f}" y1="{box_y1 + 3:.2f}" x2="{x:.2f}" y2="{dim_y + 4:.2f}" stroke="#93c5fd" stroke-width="0.7"/>'
                    )
                svg_lines.append(_dimension_line_svg(box_x0, dim_y, box_x1, dim_y, label))
            if key in ("front", "top"):
                dim_x = max(box_x0 - 22.0, cx + 24.0)
                label = f"Z = {size_z:.2f} mm" if key == "front" else f"Y = {size_y:.2f} mm"
                for y in (box_y0, box_y1):
                    svg_lines.append(
                        f'  <line x1="{box_x0 - 3:.2f}" y1="{y:.2f}" x2="{dim_x - 4:.2f}" y2="{y:.2f}" stroke="#93c5fd" stroke-width="0.7"/>'
                    )
                svg_lines.append(_dimension_line_svg(dim_x, box_y0, dim_x, box_y1, label, horizontal=False))

            svg_lines.append("</g>")

        svg_lines.append("</svg>\n")
        return "\n".join(svg_lines)

    def write_dxf(self, out_path: str) -> None:
        """Write the three orthographic views at 1:1 scale in millimetres."""
        gap = max(self.bounds.size) * 0.35 + 15.0
        dxf = bd.ExportDXF(unit=bd.Unit.MM)
        dxf.add_layer("VISIBLE", color="#000000", line_weight=0.35, line_type=bd.LineType.CONTINUOUS)
        dxf.add_layer("HIDDEN", color="#666666", line_weight=0.18, line_type=bd.LineType.ISO_DASH)

        for name in ("front", "top", "right"):
            visible, hidden = self.projections[name]
            vis = bd.Compound(children=list(visible)) if visible else None
            bounds = vis.bounding_box() if vis else self.bounds
            if name == "front":
                front = bounds
                offset = bd.Pos(0, 0, 0)
            elif name == "top":
                offset = bd.Pos(0, front.max.Y - bounds.min.Y + gap, 0)
            else:
                offset = bd.Pos(front.max.X - bounds.min.X + gap, 0, 0)
            if vis is not None:
                dxf.add_shape(offset * vis, layer="VISIBLE")
            if hidden:
                dxf.add_shape(offset * bd.Compound(children=list(hidden)), layer="HIDDEN")
        dxf.write(out_path)


def generate_four_view_svg(
    parts: dict[str, bd.Shape], *, title: str = "Offshape Engineering Views",
    canvas_width: float = 1200.0, canvas_height: float = 840.0,
) -> str:
    return DrawingViews(parts).svg(title=title, canvas_width=canvas_width, canvas_height=canvas_height)


def export_four_view_dxf(parts: dict[str, bd.Shape], out_path: str) -> None:
    DrawingViews(parts, include_iso=False).write_dxf(out_path)
