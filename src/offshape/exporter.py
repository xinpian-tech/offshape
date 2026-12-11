"""Multi-format CAD & engineering drawing exporter (STEP, STL, 3MF, DXF, PDF, single-file HTML)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from importlib import resources
from pathlib import Path
from typing import Any

import build123d as bd

from .drawing import export_four_view_dxf, generate_four_view_svg
from .geometry import GeometryAnalysis, analyze_assembly
from .loader import LoadedModel
from .tessellator import tessellate_assembly
from .workspace import utc_now_iso

ALL_FORMATS = ("step", "stl", "3mf", "dxf", "pdf", "html")


def _safe_filename(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("_")
    return cleaned or "part"


def _export_step(parts: dict[str, bd.Shape], out_dir: Path) -> list[Path]:
    written: list[Path] = []
    children: list[bd.Shape] = []
    for name, shape in parts.items():
        shape.label = name
        children.append(shape)
        part_path = out_dir / f"{_safe_filename(name)}.step"
        bd.export_step(shape, str(part_path))
        written.append(part_path)

    assembly = bd.Compound(label="assembly", children=children)
    asm_path = out_dir / "assembly.step"
    bd.export_step(assembly, str(asm_path))
    written.append(asm_path)
    return written


def _export_stl(parts: dict[str, bd.Shape], out_dir: Path) -> list[Path]:
    written: list[Path] = []
    for name, shape in parts.items():
        part_path = out_dir / f"{_safe_filename(name)}.stl"
        bd.export_stl(shape, str(part_path))
        written.append(part_path)

    assembly = bd.Compound(label="assembly", children=list(parts.values()))
    asm_path = out_dir / "assembly.stl"
    bd.export_stl(assembly, str(asm_path))
    written.append(asm_path)
    return written


def _export_3mf(parts: dict[str, bd.Shape], out_dir: Path) -> list[Path]:
    out_path = out_dir / "assembly.3mf"
    mesher = bd.Mesher()
    for name, shape in parts.items():
        shape.label = name
        mesher.add_shape(shape)
    mesher.write(str(out_path))
    return [out_path]


def _export_dxf(parts: dict[str, bd.Shape], out_dir: Path) -> list[Path]:
    out_path = out_dir / "views.dxf"
    export_four_view_dxf(parts, str(out_path))
    return [out_path]


def _export_pdf(
    model_name: str,
    views_svg: str,
    analysis: GeometryAnalysis,
    out_dir: Path,
    *,
    paper: str = "a4",
) -> list[Path]:
    typst_bin = shutil.which("typst")
    if not typst_bin:
        raise RuntimeError("`typst` binary not found in PATH; cannot compile drawing.pdf")

    bom_rows: list[dict[str, str]] = []
    for part in analysis.report["parts"]:
        if part.get("is_keepout"):
            continue
        sx, sy, sz = part["bbox_mm"]["size"]
        bom_rows.append(
            {
                "name": str(part["name"]),
                "envelope": f"{sx:.2f} × {sy:.2f} × {sz:.2f}",
                "volume_cm3": f"{part['volume_mm3'] / 1000.0:.2f}",
            }
        )

    ex, ey, ez = analysis.report["assembly_bbox_mm"]["size"]
    meta = {
        "title": model_name,
        "paper": paper,
        "envelope": f"{ex:.2f} × {ey:.2f} × {ez:.2f} mm",
        "generated_at": utc_now_iso()[:19].replace("T", " ") + " UTC",
        "bom": bom_rows,
    }

    template_text = (
        resources.files("offshape").joinpath("templates/drawing.typ").read_text(encoding="utf-8")
    )

    out_path = out_dir / "drawing.pdf"
    with tempfile.TemporaryDirectory(prefix="offshape_pdf_") as td:
        tdir = Path(td)
        (tdir / "views.svg").write_text(views_svg, encoding="utf-8")
        (tdir / "drawing_meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        typ_file = tdir / "drawing.typ"
        typ_file.write_text(template_text, encoding="utf-8")

        proc = subprocess.run(
            [typst_bin, "compile", str(typ_file), str(out_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"typst compile failed:\n{proc.stderr}\n{proc.stdout}")

    return [out_path]


def _inline_static_bundle(static_dir: Path, offline_payload: dict[str, Any]) -> str | None:
    """Inline built Vite static assets (index.html + assets/*.js + assets/*.css) into one HTML."""
    index_path = static_dir / "index.html"
    if not index_path.is_file():
        return None

    html = index_path.read_text(encoding="utf-8")

    # Inline stylesheet <link rel="stylesheet" ... href="...">
    def _replace_css(match: re.Match[str]) -> str:
        href = match.group(1).lstrip("./")
        css_file = static_dir / href
        if css_file.is_file():
            css = css_file.read_text(encoding="utf-8").replace("</style>", "<\\/style>")
            return f"<style>\n{css}\n</style>"
        return match.group(0)

    html = re.sub(
        r'<link[^>]+rel=["\']stylesheet["\'][^>]+href=["\']([^"\']+)["\'][^>]*/?>',
        _replace_css,
        html,
    )

    # Inline module scripts <script type="module" ... src="..."></script>
    def _replace_js(match: re.Match[str]) -> str:
        src = match.group(1).lstrip("./")
        js_file = static_dir / src
        if js_file.is_file():
            js = js_file.read_text(encoding="utf-8").replace("</script>", "<\\/script>")
            return f'<script type="module">\n{js}\n</script>'
        return match.group(0)

    html = re.sub(
        r'<script[^>]+src=["\']([^"\']+)["\'][^>]*></script>',
        _replace_js,
        html,
    )

    safe_json = json.dumps(offline_payload, ensure_ascii=False).replace("</", "<\\/")
    bootstrap_script = f"<script>window.__OFFSHAPE_OFFLINE_DATA__ = {safe_json};</script>\n"
    if "</head>" in html:
        html = html.replace("</head>", bootstrap_script + "</head>", 1)
    else:
        html = bootstrap_script + html
    return html


def build_offline_viewer_html(
    *,
    model_name: str,
    scene: dict[str, Any],
    topology: dict[str, Any],
    views_svg: str,
    report: dict[str, Any],
    static_dir: Path | None = None,
) -> str:
    """Create a standalone, zero-dependency single-file HTML viewer."""
    offline_payload = {
        "mode": "offline",
        "model_name": model_name,
        "rev": 0,
        "scene": scene,
        "topology": topology,
        "views_svg": views_svg,
        "report": report,
    }

    if static_dir is None:
        pkg_static = Path(__file__).resolve().parent / "static"
        dev_dist = Path(__file__).resolve().parent.parent.parent / "web" / "dist"
        if (pkg_static / "index.html").is_file():
            static_dir = pkg_static
        elif (dev_dist / "index.html").is_file():
            static_dir = dev_dist

    if static_dir is not None:
        inlined = _inline_static_bundle(static_dir, offline_payload)
        if inlined is not None:
            return inlined

    # Clean self-contained fallback when static web bundle is not built yet
    safe_json = json.dumps(offline_payload, ensure_ascii=False).replace("</", "<\\/")
    rows = "\n".join(
        f"<tr><td>{p['name']}</td><td>{p['bbox_mm']['size'][0]:.2f} × {p['bbox_mm']['size'][1]:.2f} × {p['bbox_mm']['size'][2]:.2f}</td><td>{p['volume_mm3']:.2f}</td><td>{'OK' if p['valid'] else 'INVALID'}</td></tr>"
        for p in report["parts"]
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<title>Offshape Offline Viewer — {model_name}</title>
<style>
  body {{ font-family: system-ui, sans-serif; margin: 0; background: #0f172a; color: #e2e8f0; }}
  header {{ padding: 14px 20px; background: #1e293b; border-bottom: 1px solid #334155; display: flex; justify-content: space-between; align-items: center; }}
  main {{ padding: 20px; max-width: 1280px; margin: 0 auto; }}
  .svg-wrap {{ background: #fff; border-radius: 8px; padding: 12px; overflow: auto; }}
  table {{ width: 100%; border-collapse: collapse; margin-top: 16px; background: #1e293b; border-radius: 8px; overflow: hidden; }}
  th, td {{ padding: 8px 12px; border-bottom: 1px solid #334155; text-align: left; font-size: 13px; }}
  th {{ background: #334155; }}
</style>
<script>window.__OFFSHAPE_OFFLINE_DATA__ = {safe_json};</script>
</head>
<body>
  <header>
    <strong>Offshape Offline Package — {model_name}</strong>
    <span>Parts: {len(report['parts'])} | Valid: {report['valid']}</span>
  </header>
  <main>
    <div class="svg-wrap">{views_svg}</div>
    <table>
      <thead><tr><th>Part</th><th>Size (mm)</th><th>Volume (mm³)</th><th>Status</th></tr></thead>
      <tbody>{rows}</tbody>
    </table>
  </main>
</body>
</html>
"""


def export_model(
    loaded: LoadedModel,
    out_dir: Path | str,
    formats: tuple[str, ...] | list[str] = ALL_FORMATS,
    *,
    paper: str = "a4",
    static_dir: Path | None = None,
) -> dict[str, list[Path]]:
    """Export the loaded model into requested formats under `out_dir`.

    Note: Keepouts are excluded from manufacturing exports (STEP/STL/3MF/DXF/BOM),
    while still included in the 3D scene preview inside offline HTML.
    """
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)

    normalized = [f.strip().lower() for f in formats if f.strip()]
    unknown = [f for f in normalized if f not in ALL_FORMATS]
    if unknown:
        raise ValueError(f"Unsupported export format(s): {unknown}. Allowed: {ALL_FORMATS}")

    analysis = analyze_assembly(loaded.parts, loaded.keepouts)
    views_svg: str | None = None
    if any(f in normalized for f in ("pdf", "html")):
        views_svg = generate_four_view_svg(loaded.parts, title=loaded.model_path.name)

    outputs: dict[str, list[Path]] = {}

    if "step" in normalized:
        outputs["step"] = _export_step(loaded.parts, out)
    if "stl" in normalized:
        outputs["stl"] = _export_stl(loaded.parts, out)
    if "3mf" in normalized:
        outputs["3mf"] = _export_3mf(loaded.parts, out)
    if "dxf" in normalized:
        outputs["dxf"] = _export_dxf(loaded.parts, out)
    if "pdf" in normalized:
        assert views_svg is not None
        outputs["pdf"] = _export_pdf(
            loaded.model_path.stem,
            views_svg,
            analysis,
            out,
            paper=paper,
        )
    if "html" in normalized:
        assert views_svg is not None
        scene = tessellate_assembly(loaded.parts, loaded.keepouts)
        html_text = build_offline_viewer_html(
            model_name=loaded.model_path.name,
            scene=scene,
            topology=analysis.topology,
            views_svg=views_svg,
            report=analysis.report,
            static_dir=static_dir,
        )
        html_path = out / "viewer.html"
        html_path.write_text(html_text, encoding="utf-8")
        outputs["html"] = [html_path]

    return outputs
