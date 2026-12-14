"""Static viewer discovery and self-contained HTML packaging for the CLI and bridge."""

import json
import re
from pathlib import Path
from typing import Any


def find_static_dir() -> Path | None:
    package = Path(__file__).resolve().parent
    for directory in (package / "static", package.parent.parent / "web" / "dist"):
        if (directory / "index.html").is_file():
            return directory
    return None


def inline_static_bundle(static_dir: Path, offline_payload: dict[str, Any]) -> str | None:
    """Inline built Vite static assets (index.html + assets/*.js + assets/*.css) into one HTML."""
    index_path = static_dir / "index.html"
    if not index_path.is_file():
        return None

    html = index_path.read_text(encoding="utf-8")

    # Inline stylesheet <link rel="stylesheet" ... href="...">
    def _replace_css(match: re.Match[str]) -> str:
        href = match.group(1).split("?", 1)[0].lstrip("./")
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
        src = match.group(1).split("?", 1)[0].lstrip("./")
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
