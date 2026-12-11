"""Tessellate build123d parts and keepouts into three-cad-viewer / ocp-tessellate JSON."""

from __future__ import annotations

import json
from typing import Any

import build123d as bd
from ocp_tessellate.convert import tessellate_group, to_ocpgroup
from ocp_tessellate.utils import numpy_to_json

# Curated CAD palette for distinguishing parts clearly in 3D view
PART_PALETTE = [
    "#4f86c6",
    "#e08e45",
    "#5ba87d",
    "#c95d63",
    "#8e7cc3",
    "#4ea5a5",
    "#d4a843",
    "#7c90a0",
]

KEEPOUT_COLOR = "#94a3b8"
KEEPOUT_ALPHA = 0.28


def tessellate_assembly(
    parts: dict[str, bd.Shape],
    keepouts: dict[str, bd.Shape] | None = None,
    *,
    deviation: float = 0.05,
    angular_tolerance: float = 0.2,
) -> dict[str, Any]:
    """Tessellate all parts and keepouts into a JSON-serializable scene payload.

    Returns a dictionary compatible with `three-cad-viewer` plus part metadata:
      {
        "version": 3,
        "shapes": <ocp-tessellate shapes tree>,
        "instances": <list of tessellated mesh buffers>,
        "meta": {
          "parts": [ { "name": ..., "is_keepout": ..., "color": ..., "alpha": ..., "id": ... } ]
        }
      }
    """
    keepouts = keepouts or {}
    cad_objs: list[bd.Shape] = []
    names: list[str] = []
    colors: list[str] = []
    alphas: list[float] = []
    meta_parts: list[dict[str, Any]] = []

    for idx, (name, shape) in enumerate(parts.items()):
        color = PART_PALETTE[idx % len(PART_PALETTE)]
        cad_objs.append(shape)
        names.append(name)
        colors.append(color)
        alphas.append(1.0)
        meta_parts.append(
            {
                "name": name,
                "is_keepout": False,
                "color": color,
                "alpha": 1.0,
            }
        )

    for name, shape in keepouts.items():
        cad_objs.append(shape)
        names.append(name)
        colors.append(KEEPOUT_COLOR)
        alphas.append(KEEPOUT_ALPHA)
        meta_parts.append(
            {
                "name": name,
                "is_keepout": True,
                "color": KEEPOUT_COLOR,
                "alpha": KEEPOUT_ALPHA,
            }
        )

    ocp_group, instances = to_ocpgroup(
        *cad_objs,
        names=names,
        colors=colors,
        alphas=alphas,
    )
    tess_instances, shapes, _mapping = tessellate_group(
        ocp_group,
        instances,
        kwargs={
            "deviation": deviation,
            "angular_tolerance": angular_tolerance,
            "render_edges": True,
        },
    )

    # Convert numpy arrays to plain JSON-safe lists via ocp-tessellate helper
    payload = {
        "version": 3,
        "shapes": shapes,
        "instances": tess_instances,
        "meta": {
            "parts": meta_parts,
        },
    }
    return json.loads(numpy_to_json(payload))
