"""Load user `model.py` scripts into normalized build123d parts and keepouts."""

from __future__ import annotations

import importlib.util
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import build123d as bd


@dataclass
class LoadedModel:
    """Normalized model loaded from a Python CAD script."""

    model_path: Path
    parts: dict[str, bd.Shape]
    keepouts: dict[str, bd.Shape]
    source_files: tuple[Path, ...] = ()


def _unwrap_builder_or_shape(obj: Any) -> bd.Shape:
    """Convert build123d builders (BuildPart/BuildSketch/BuildLine) or shapes to Shape."""
    if isinstance(obj, bd.BuildPart):
        return obj.part
    if isinstance(obj, bd.BuildSketch):
        return obj.sketch
    if isinstance(obj, bd.BuildLine):
        return obj.line
    if isinstance(obj, bd.Shape):
        return obj
    raise TypeError(
        f"Expected a build123d Shape or Builder (Part/Solid/Compound), got {type(obj).__name__}"
    )


def _extract_named_shapes(obj: Any, default_prefix: str = "part") -> dict[str, bd.Shape]:
    """Normalize a dict, single Shape, or labeled Compound into `{name: Shape}`."""
    if obj is None:
        return {}

    if isinstance(obj, dict):
        result: dict[str, bd.Shape] = {}
        for raw_name, raw_val in obj.items():
            name = str(raw_name).strip()
            if not name:
                raise ValueError("Part name in returned dict cannot be empty")
            shape = _unwrap_builder_or_shape(raw_val)
            if not shape.label:
                shape.label = name
            result[name] = shape
        return result

    shape = _unwrap_builder_or_shape(obj)

    # If a Compound has labeled children (or multiple solid children), split into parts tree
    if isinstance(shape, bd.Compound) and getattr(shape, "children", None):
        children = list(shape.children)
        if children and any(getattr(ch, "label", "") for ch in children):
            result = {}
            used: set[str] = set()
            for idx, child in enumerate(children, start=1):
                base_name = (getattr(child, "label", None) or f"{default_prefix}_{idx}").strip()
                name = base_name
                suffix = 2
                while name in used:
                    name = f"{base_name}_{suffix}"
                    suffix += 1
                used.add(name)
                if not child.label:
                    child.label = name
                result[name] = child
            return result

    label = (getattr(shape, "label", None) or default_prefix).strip()
    if not shape.label:
        shape.label = label
    return {label: shape}


def load_model(model_path: str | Path) -> LoadedModel:
    """Execute a `model.py` script in an isolated module namespace and extract parts & keepouts.

    Supported conventions (in priority order):
      1. `build()` function returning `dict[str, Shape]` or a single `Part / Compound`.
      2. Module-level `__offshape_parts__: dict[str, Shape]`.
      3. Optional module-level `__offshape_keepouts__: dict[str, Shape]` (also allowed
         if `build()` returns `{"parts": ..., "keepouts": ...}` with nested dicts).
    """
    path = Path(model_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Model file not found: {path}")

    module_name = f"_offshape_user_model_{abs(hash((str(path), path.stat().st_mtime_ns)))}"
    spec = importlib.util.spec_from_file_location(module_name, str(path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Unable to load Python module from {path}")

    module = importlib.util.module_from_spec(spec)
    parent_dir = str(path.parent)
    added_sys_path = False
    if parent_dir not in sys.path:
        sys.path.insert(0, parent_dir)
        added_sys_path = True

    raw_parts: Any = None
    raw_keepouts: Any = None
    watched_root = path.parent.resolve()
    discovered_sources: set[Path] = {path}

    try:
        sys.modules[module_name] = module
        spec.loader.exec_module(module)

        raw_keepouts = getattr(module, "__offshape_keepouts__", None)
        build_fn = getattr(module, "build", None)
        if callable(build_fn):
            built = build_fn()
            if (
                isinstance(built, dict)
                and set(built.keys()) <= {"parts", "keepouts"}
                and isinstance(built.get("parts"), dict)
            ):
                raw_parts = built["parts"]
                if "keepouts" in built and raw_keepouts is None:
                    raw_keepouts = built["keepouts"]
            else:
                raw_parts = built
        elif hasattr(module, "__offshape_parts__"):
            raw_parts = getattr(module, "__offshape_parts__")
        else:
            raise ValueError(
                f"{path} must define a `build()` function or `__offshape_parts__` dictionary."
            )

        for mod in list(sys.modules.values()):
            mod_file = getattr(mod, "__file__", None)
            if not isinstance(mod_file, str) or not mod_file.endswith(".py"):
                continue
            try:
                resolved_mod = Path(mod_file).resolve()
                resolved_mod.relative_to(watched_root)
            except (OSError, ValueError):
                continue
            if resolved_mod.is_file():
                discovered_sources.add(resolved_mod)
    finally:
        sys.modules.pop(module_name, None)
        if added_sys_path:
            try:
                sys.path.remove(parent_dir)
            except ValueError:
                pass

    parts = _extract_named_shapes(raw_parts, default_prefix=path.stem)
    keepouts = _extract_named_shapes(raw_keepouts, default_prefix="keepout") if raw_keepouts else {}

    overlap_names = set(parts.keys()) & set(keepouts.keys())
    if overlap_names:
        raise ValueError(f"Duplicate names between parts and keepouts: {sorted(overlap_names)}")

    if not parts:
        raise ValueError(f"{path} produced no parts.")

    return LoadedModel(
        model_path=path,
        parts=parts,
        keepouts=keepouts,
        source_files=tuple(sorted(discovered_sources, key=lambda p: str(p))),
    )
