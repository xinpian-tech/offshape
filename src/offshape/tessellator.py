"""Tessellate build123d parts and keepouts into three-cad-viewer / ocp-tessellate JSON."""

from __future__ import annotations

from typing import Any

import build123d as bd
import numpy as np
from ocp_tessellate.convert import tessellate_group, to_ocpgroup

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


def _as_json_values(value: Any) -> Any:
    """Keep full precision when lifting mesh buffers to Python numbers."""
    if isinstance(value, (np.ndarray, np.generic)):
        return value.tolist()
    if isinstance(value, dict):
        return {k: _as_json_values(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_as_json_values(v) for v in value]
    return value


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
    names = [*parts, *keepouts]
    colors = [PART_PALETTE[i % len(PART_PALETTE)] for i in range(len(parts))]
    colors.extend([KEEPOUT_COLOR] * len(keepouts))
    alphas = [1.0] * len(parts) + [KEEPOUT_ALPHA] * len(keepouts)
    meta_parts = [
        {"name": name, "is_keepout": i >= len(parts), "color": colors[i], "alpha": alphas[i]}
        for i, name in enumerate(names)
    ]

    ocp_group, instances = to_ocpgroup(
        *parts.values(), *keepouts.values(), names=names, colors=colors, alphas=alphas,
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

    return {
        "version": 3,
        "shapes": _as_json_values(shapes),
        "instances": _as_json_values(tess_instances),
        "meta": {
            "parts": meta_parts,
        },
    }
