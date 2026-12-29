# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Render extension/website icon PNGs from the Hugeicons masters in extension/assets/hugeicons/.

Transparent background by default; dark-theme variants ({stem}_{size}_dark.png)
serve dark chrome. Stroke stays at the upstream thin 1.5. Run after changing a
master or color: ``.venv/bin/python scripts/render_hugeicons.py`` (needs ImageMagick).
Source glyphs and license: extension/assets/hugeicons/hugeicons.NOTICE.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXT_ASSETS = ROOT / "extension" / "assets"
WEB_ASSETS = ROOT / "website" / "assets" / "icons"
MASTERS = EXT_ASSETS / "hugeicons"
TMP = Path("/tmp/opencode/hugeicons_render")

WHITE = "#FFFFFF"
CELL_GREEN = "#107C41"


def _lighten(hex_color: str, factor: float = 0.35) -> str:
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) for i in (0, 2, 4))
    mix = lambda c: round(c + (255 - c) * factor)  # noqa: E731
    return "#%02X%02X%02X" % (mix(r), mix(g), mix(b))


def _render(master: str, color: str, size: int) -> Path:
    svg = (MASTERS / f"{master}.svg").read_text(encoding="utf-8").replace("#141B34", color)
    svg = svg.replace('width="24" height="24"', f'width="{size}" height="{size}"')
    TMP.mkdir(parents=True, exist_ok=True)
    svg_path = TMP / f"{master}_{size}_{color.lstrip('#')}.svg"
    svg_path.write_text(svg, encoding="utf-8")
    png_path = TMP / f"{master}_{size}_{color.lstrip('#')}.png"
    subprocess.run(["magick", "-background", "none", "-depth", "8", "-define", "png:exclude-chunk=time,date", str(svg_path), str(png_path)], check=True)
    return png_path


def _emit(png: Path, *destinations: Path) -> None:
    for dest in destinations:
        dest.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["cp", str(png), str(dest)], check=True)


def _clear_generated() -> None:
    """Remove every previously rendered PNG so no stale naming variant survives."""
    patterns = ("gear_*.png", "running_*.png", "stopped_*.png", "python_*.png", "logo_*.png", "writeragent_*.png", "extension_icon.png")
    for base in (EXT_ASSETS, WEB_ASSETS):
        for pattern in patterns:
            for path in base.glob(pattern):
                path.unlink()


def _render_glyph(master: str, stem: str, light: str, dark: str | None, sizes: tuple[int, ...]) -> None:
    for size in sizes:
        _emit(_render(master, light, size), EXT_ASSETS / f"{stem}_{size}.png", WEB_ASSETS / f"{stem}_{size}.png")
        if dark is not None:
            _emit(_render(master, dark, size), EXT_ASSETS / f"{stem}_{size}_dark.png", WEB_ASSETS / f"{stem}_{size}_dark.png")


def _render_cell(glyph_color: str, suffix: str) -> None:
    for n in (16, 24, 32, 40):
        logo = round(n * 0.55)
        glyph_png = _render("python", glyph_color, logo)
        square = round(n * 0.2)
        x0 = n - square - 1
        end = n - 2.5
        for base in (EXT_ASSETS, WEB_ASSETS):
            dest = base / f"python_cell_{n}{suffix}.png"
            subprocess.run(
                [
                    "magick",
                    "-size",
                    f"{n}x{n}",
                    "xc:none",
                    "-fill",
                    "white",
                    "-stroke",
                    CELL_GREEN,
                    "-strokewidth",
                    "2",
                    "-draw",
                    f"roundrectangle 1.5,1.5 {end},{end} 2,2",
                    str(glyph_png),
                    "-gravity",
                    "center",
                    "-composite",
                    "-gravity",
                    "northwest",
                    "-fill",
                    CELL_GREEN,
                    "-stroke",
                    "none",
                    "-draw",
                    f"rectangle {x0},{x0} {x0 + square - 1},{x0 + square - 1}",
                    "-depth",
                    "8",
                    "-define",
                    "png:exclude-chunk=time,date",
                    str(dest),
                ],
                check=True,
            )


def main() -> int:
    if subprocess.run(["magick", "-version"], capture_output=True, check=False).returncode != 0:
        print("render_hugeicons: ImageMagick `magick` not found on PATH", file=sys.stderr)
        return 1
    _clear_generated()
    _render_glyph("settings-01", "gear", "#82AEC0", _lighten("#82AEC0"), (32,))
    _render_glyph("play", "running", "#4CAF50", _lighten("#4CAF50"), (16, 24, 32, 40))
    _render_glyph("stop", "stopped", "#D32F2F", _lighten("#D32F2F"), (16, 24, 32, 40))
    _render_glyph("python", "python", "#3776AB", WHITE, (16, 24, 32, 40, 48))
    _render_glyph("ai-beautify", "logo", "#2563A8", WHITE, (24, 32))
    _render_glyph("ai-beautify", "writeragent", "#2563A8", WHITE, (32, 48))
    _render_cell("#3776AB", "")
    _render_cell(WHITE, "_dark")
    # Extension Manager icon: 84px glyph centered on the 94x84 (47:42) canvas.
    glyph_png = _render("ai-beautify", "#2563A8", 84)
    for base in (EXT_ASSETS, WEB_ASSETS):
        subprocess.run(["magick", str(glyph_png), "-background", "none", "-gravity", "center", "-extent", "94x84", "-depth", "8", "-define", "png:exclude-chunk=time,date", str(base / "extension_icon.png")], check=True)
    print("render_hugeicons: done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
