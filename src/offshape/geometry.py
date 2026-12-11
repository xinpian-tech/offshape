"""OpenCASCADE B-Rep validation, pairwise collision detection, and analytic topology extraction."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import build123d as bd
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
from OCP.BRepGProp import BRepGProp
from OCP.GeomAbs import (
    GeomAbs_BSplineCurve,
    GeomAbs_BSplineSurface,
    GeomAbs_BezierCurve,
    GeomAbs_BezierSurface,
    GeomAbs_Circle,
    GeomAbs_Cone,
    GeomAbs_Cylinder,
    GeomAbs_Ellipse,
    GeomAbs_Hyperbola,
    GeomAbs_Line,
    GeomAbs_OffsetCurve,
    GeomAbs_OffsetSurface,
    GeomAbs_Parabola,
    GeomAbs_Plane,
    GeomAbs_Sphere,
    GeomAbs_SurfaceOfExtrusion,
    GeomAbs_SurfaceOfRevolution,
    GeomAbs_Torus,
)
from OCP.GProp import GProp_GProps
from OCP.TopAbs import TopAbs_REVERSED
from OCP.TopoDS import TopoDS_Edge, TopoDS_Face, TopoDS_Shape
from ocp_tessellate.convert import get_edges, get_faces

COLLISION_VOLUME_THRESHOLD_MM3 = 1e-4

_SURFACE_TYPE_NAMES = {
    GeomAbs_Plane: "PLANE",
    GeomAbs_Cylinder: "CYLINDER",
    GeomAbs_Cone: "CONE",
    GeomAbs_Sphere: "SPHERE",
    GeomAbs_Torus: "TORUS",
    GeomAbs_BezierSurface: "BEZIER",
    GeomAbs_BSplineSurface: "BSPLINE",
    GeomAbs_SurfaceOfRevolution: "REVOLUTION",
    GeomAbs_SurfaceOfExtrusion: "EXTRUSION",
    GeomAbs_OffsetSurface: "OFFSET",
}

_CURVE_TYPE_NAMES = {
    GeomAbs_Line: "LINE",
    GeomAbs_Circle: "CIRCLE",
    GeomAbs_Ellipse: "ELLIPSE",
    GeomAbs_Hyperbola: "HYPERBOLA",
    GeomAbs_Parabola: "PARABOLA",
    GeomAbs_BezierCurve: "BEZIER",
    GeomAbs_BSplineCurve: "BSPLINE",
    GeomAbs_OffsetCurve: "OFFSET",
}


def _round_vec(xyz: tuple[float, float, float], ndigits: int = 4) -> list[float]:
    return [round(float(v), ndigits) for v in xyz]


def _bbox_dict(shape: bd.Shape) -> dict[str, list[float]]:
    bb = shape.bounding_box()
    return {
        "min": _round_vec((bb.min.X, bb.min.Y, bb.min.Z)),
        "max": _round_vec((bb.max.X, bb.max.Y, bb.max.Z)),
        "size": _round_vec((bb.size.X, bb.size.Y, bb.size.Z)),
    }


def _aabb_overlaps(a: bd.BoundBox, b: bd.BoundBox, tol: float = 1e-6) -> bool:
    return (
        a.min.X < b.max.X - tol
        and a.max.X > b.min.X + tol
        and a.min.Y < b.max.Y - tol
        and a.max.Y > b.min.Y + tol
        and a.min.Z < b.max.Z - tol
        and a.max.Z > b.min.Z + tol
    )


def _shape_volume(ocp_shape: TopoDS_Shape) -> float:
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(ocp_shape, props)
    return float(props.Mass())


def _face_area_and_center(face: TopoDS_Face) -> tuple[float, tuple[float, float, float]]:
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, props)
    area = float(props.Mass())
    com = props.CentreOfMass()
    return area, (float(com.X()), float(com.Y()), float(com.Z()))


def _edge_length_and_center(edge: TopoDS_Edge) -> tuple[float, tuple[float, float, float]]:
    props = GProp_GProps()
    BRepGProp.LinearProperties_s(edge, props)
    length = float(props.Mass())
    com = props.CentreOfMass()
    return length, (float(com.X()), float(com.Y()), float(com.Z()))


def _ordered_ocp_edges(shape: TopoDS_Shape) -> list[TopoDS_Edge]:
    """Return non-degenerated edges in the exact IndexedMap order used by ocp-tessellate."""
    return [edge for edge in get_edges(shape) if not BRep_Tool.Degenerated_s(edge)]


def _inspect_face(part_name: str, idx: int, face: TopoDS_Face) -> dict[str, Any]:
    surf = BRepAdaptor_Surface(face, True)
    stype = surf.GetType()
    stype_name = _SURFACE_TYPE_NAMES.get(stype, "OTHER")
    area, center = _face_area_and_center(face)
    is_reversed = face.Orientation() == TopAbs_REVERSED
    sign = -1.0 if is_reversed else 1.0

    info: dict[str, Any] = {
        "id": f"{part_name}:Face_{idx}",
        "part": part_name,
        "kind": "face",
        "index": idx,
        "surface_type": stype_name,
        "center_mm": _round_vec(center),
        "area_mm2": round(area, 4),
    }

    if stype == GeomAbs_Plane:
        pln = surf.Plane()
        n = pln.Axis().Direction()
        info["normal"] = _round_vec((n.X() * sign, n.Y() * sign, n.Z() * sign), 6)
    elif stype == GeomAbs_Cylinder:
        cyl = surf.Cylinder()
        radius = float(cyl.Radius())
        ax = cyl.Axis()
        loc = ax.Location()
        d = ax.Direction()
        info["radius_mm"] = round(radius, 4)
        info["diameter_mm"] = round(radius * 2.0, 4)
        info["axis"] = _round_vec((d.X(), d.Y(), d.Z()), 6)
        info["axis_origin_mm"] = _round_vec((loc.X(), loc.Y(), loc.Z()))
        info["is_hole"] = is_reversed
    elif stype == GeomAbs_Cone:
        cone = surf.Cone()
        ax = cone.Axis()
        loc = ax.Location()
        d = ax.Direction()
        info["ref_radius_mm"] = round(float(cone.RefRadius()), 4)
        info["semi_angle_deg"] = round(math.degrees(float(cone.SemiAngle())), 4)
        info["axis"] = _round_vec((d.X(), d.Y(), d.Z()), 6)
        info["axis_origin_mm"] = _round_vec((loc.X(), loc.Y(), loc.Z()))
    elif stype == GeomAbs_Sphere:
        sph = surf.Sphere()
        radius = float(sph.Radius())
        loc = sph.Location()
        info["radius_mm"] = round(radius, 4)
        info["diameter_mm"] = round(radius * 2.0, 4)
        info["sphere_center_mm"] = _round_vec((loc.X(), loc.Y(), loc.Z()))
    elif stype == GeomAbs_Torus:
        tor = surf.Torus()
        ax = tor.Axis()
        d = ax.Direction()
        loc = ax.Location()
        info["major_radius_mm"] = round(float(tor.MajorRadius()), 4)
        info["minor_radius_mm"] = round(float(tor.MinorRadius()), 4)
        info["axis"] = _round_vec((d.X(), d.Y(), d.Z()), 6)
        info["axis_origin_mm"] = _round_vec((loc.X(), loc.Y(), loc.Z()))

    return info


def _inspect_edge(part_name: str, idx: int, edge: TopoDS_Edge) -> dict[str, Any]:
    curve = BRepAdaptor_Curve(edge)
    ctype = curve.GetType()
    ctype_name = _CURVE_TYPE_NAMES.get(ctype, "OTHER")
    length, midpoint = _edge_length_and_center(edge)
    first = curve.FirstParameter()
    last = curve.LastParameter()
    p0 = curve.Value(first)
    p1 = curve.Value(last)

    info: dict[str, Any] = {
        "id": f"{part_name}:Edge_{idx}",
        "part": part_name,
        "kind": "edge",
        "index": idx,
        "curve_type": ctype_name,
        "length_mm": round(length, 4),
        "start_mm": _round_vec((p0.X(), p0.Y(), p0.Z())),
        "end_mm": _round_vec((p1.X(), p1.Y(), p1.Z())),
        "midpoint_mm": _round_vec(midpoint),
    }

    if ctype == GeomAbs_Line:
        d = curve.Line().Direction()
        info["direction"] = _round_vec((d.X(), d.Y(), d.Z()), 6)
    elif ctype == GeomAbs_Circle:
        circ = curve.Circle()
        r = float(circ.Radius())
        loc = circ.Location()
        n = circ.Axis().Direction()
        info["radius_mm"] = round(r, 4)
        info["diameter_mm"] = round(r * 2.0, 4)
        info["center_mm"] = _round_vec((loc.X(), loc.Y(), loc.Z()))
        info["normal"] = _round_vec((n.X(), n.Y(), n.Z()), 6)
        info["is_closed"] = bool(curve.IsClosed())
    elif ctype == GeomAbs_Ellipse:
        el = curve.Ellipse()
        loc = el.Location()
        n = el.Axis().Direction()
        info["major_radius_mm"] = round(float(el.MajorRadius()), 4)
        info["minor_radius_mm"] = round(float(el.MinorRadius()), 4)
        info["center_mm"] = _round_vec((loc.X(), loc.Y(), loc.Z()))
        info["normal"] = _round_vec((n.X(), n.Y(), n.Z()), 6)

    return info


@dataclass
class GeometryAnalysis:
    report: dict[str, Any]
    topology: dict[str, dict[str, Any]]


def analyze_assembly(
    parts: dict[str, bd.Shape],
    keepouts: dict[str, bd.Shape] | None = None,
) -> GeometryAnalysis:
    """Validate all parts, run exact pairwise B-Rep collision checks, and extract topology."""
    keepouts = keepouts or {}
    all_items: list[tuple[str, bd.Shape, bool]] = [
        *[(name, shape, False) for name, shape in parts.items()],
        *[(name, shape, True) for name, shape in keepouts.items()],
    ]

    part_reports: list[dict[str, Any]] = []
    topology: dict[str, dict[str, Any]] = {}
    all_valid = True

    bboxes: dict[str, bd.BoundBox] = {}
    for name, shape, is_keepout in all_items:
        is_valid = bool(shape.is_valid)
        volume = float(shape.volume)
        area = float(shape.area)
        bb = shape.bounding_box()
        bboxes[name] = bb

        faces = list(get_faces(shape.wrapped))
        edges = _ordered_ocp_edges(shape.wrapped)

        errors: list[str] = []
        if not is_valid:
            errors.append("BRepCheck_Analyzer failed (shape.is_valid == False)")
        if volume <= 0.0:
            errors.append(f"Non-positive solid volume: {volume:.6f} mm^3")

        part_ok = len(errors) == 0
        if not part_ok:
            all_valid = False

        part_reports.append(
            {
                "name": name,
                "is_keepout": is_keepout,
                "valid": part_ok,
                "volume_mm3": round(volume, 4),
                "area_mm2": round(area, 4),
                "bbox_mm": _bbox_dict(shape),
                "face_count": len(faces),
                "edge_count": len(edges),
                "errors": errors,
            }
        )

        for idx, face in enumerate(faces):
            finfo = _inspect_face(name, idx, face)
            topology[finfo["id"]] = finfo

        for idx, edge in enumerate(edges):
            einfo = _inspect_edge(name, idx, edge)
            topology[einfo["id"]] = einfo

    # Pairwise AABB-filtered exact B-Rep intersection collision detection
    collisions: list[dict[str, Any]] = []
    total_collision_mm3 = 0.0
    n = len(all_items)
    for i in range(n):
        name_a, shape_a, keepout_a = all_items[i]
        bb_a = bboxes[name_a]
        for j in range(i + 1, n):
            name_b, shape_b, keepout_b = all_items[j]
            # Keepout-vs-keepout reference geometry does not block user part collisions
            if keepout_a and keepout_b:
                continue
            bb_b = bboxes[name_b]
            if not _aabb_overlaps(bb_a, bb_b):
                continue

            common_op = BRepAlgoAPI_Common(shape_a.wrapped, shape_b.wrapped)
            common_op.Build()
            if not common_op.IsDone():
                continue
            inter_shape = common_op.Shape()
            inter_vol = _shape_volume(inter_shape)
            if inter_vol >= COLLISION_VOLUME_THRESHOLD_MM3:
                total_collision_mm3 += inter_vol
                inter_bd = bd.Shape(inter_shape)
                collisions.append(
                    {
                        "part_a": name_a,
                        "part_b": name_b,
                        "volume_mm3": round(inter_vol, 4),
                        "bbox_mm": _bbox_dict(inter_bd),
                    }
                )

    has_collisions = len(collisions) > 0
    overall_bbox = (
        _bbox_dict(bd.Compound(children=[s for _, s, _ in all_items]))
        if all_items
        else {"min": [0, 0, 0], "max": [0, 0, 0], "size": [0, 0, 0]}
    )

    report = {
        "valid": all_valid and not has_collisions,
        "geometry_valid": all_valid,
        "parts": part_reports,
        "collisions": collisions,
        "total_collision_mm3": round(total_collision_mm3, 4),
        "assembly_bbox_mm": overall_bbox,
    }
    return GeometryAnalysis(report=report, topology=topology)
