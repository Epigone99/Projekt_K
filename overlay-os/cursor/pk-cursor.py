#!/usr/bin/env python3
"""
Project_K — Générateur de Curseur Minimaliste Futuriste (`overlay-os/cursor/pk-cursor.py`).
Génère un thème XCursor vectoriel via Cairo (flèche géométrique wireframe, viseur,
flèches de redimensionnement nettes) dans `~/.icons/Project_K_Cursor`.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import struct
import sys
from typing import Callable, Dict, List, Tuple

import cairo


def _encode_xcursor(images: List[Tuple[int, int, int, bytes]]) -> bytes:
    """Encode une liste de (size, xhot, yhot, argb_bytes) au format binaire XCursor."""
    # Header: "Xcur", header_size=16, version=0x10000, ntoc=len(images)
    n = len(images)
    toc_offset = 16
    data_offset = toc_offset + n * 12
    chunks: List[bytes] = []
    toc: List[bytes] = []
    cur_off = data_offset

    for size, xhot, yhot, argb in images:
        # Image chunk: header_size=36, type=0xfffd0002, subtype=size, version=1,
        # width, height, xhot, yhot, delay=0, followed by ARGB pixels
        toc.append(struct.pack("<III", 0xFFFD0002, size, cur_off))
        chunk = struct.pack("<IIIIIIIII", 36, 0xFFFD0002, size, 1, size, size, xhot, yhot, 0) + argb
        chunks.append(chunk)
        cur_off += len(chunk)

    header = struct.pack("<4sIII", b"Xcur", 16, 0x10000, n)
    return header + b"".join(toc) + b"".join(chunks)


def _render_cairo_cursor(size: int, draw_fn: Callable[[cairo.Context, float], None]) -> bytes:
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
    cr = cairo.Context(surf)
    cr.set_operator(cairo.OPERATOR_SOURCE)
    cr.set_source_rgba(0, 0, 0, 0)
    cr.paint()
    cr.set_operator(cairo.OPERATOR_OVER)
    draw_fn(cr, float(size))
    surf.flush()
    return bytes(surf.get_data())


def _draw_arrow(cr: cairo.Context, s: float) -> None:
    u = s / 24.0
    # Chevron géométrique minimaliste (noir + contour blanc net)
    pts = [(2 * u, 2 * u), (18 * u, 11 * u), (10.5 * u, 12.5 * u), (7 * u, 20 * u)]
    cr.move_to(*pts[0])
    for x, y in pts[1:]:
        cr.line_to(x, y)
    cr.close_path()
    cr.set_source_rgba(0.03, 0.03, 0.05, 0.92)
    cr.fill_preserve()
    cr.set_source_rgba(1.0, 1.0, 1.0, 0.98)
    cr.set_line_width(1.4 * u)
    cr.set_line_join(cairo.LINE_JOIN_MITER)
    cr.stroke()


def _draw_pointer(cr: cairo.Context, s: float) -> None:
    u = s / 24.0
    # Losange viseur futuriste
    cx, cy, r = 12 * u, 12 * u, 6.5 * u
    cr.move_to(cx, cy - r)
    cr.line_to(cx + r, cy)
    cr.line_to(cx, cy + r)
    cr.line_to(cx - r, cy)
    cr.close_path()
    cr.set_source_rgba(0.03, 0.03, 0.05, 0.88)
    cr.fill_preserve()
    cr.set_source_rgba(1.0, 1.0, 1.0, 0.98)
    cr.set_line_width(1.3 * u)
    cr.stroke()
    cr.arc(cx, cy, 1.6 * u, 0, 6.28318)
    cr.fill()


def _draw_text(cr: cairo.Context, s: float) -> None:
    u = s / 24.0
    cr.set_source_rgba(1.0, 1.0, 1.0, 0.96)
    cr.set_line_width(1.4 * u)
    cr.move_to(12 * u, 4 * u)
    cr.line_to(12 * u, 20 * u)
    cr.move_to(8 * u, 4 * u)
    cr.line_to(16 * u, 4 * u)
    cr.move_to(8 * u, 20 * u)
    cr.line_to(16 * u, 20 * u)
    cr.stroke()


def _draw_resize_h(cr: cairo.Context, s: float) -> None:
    u = s / 24.0
    cr.set_source_rgba(1.0, 1.0, 1.0, 0.98)
    cr.set_line_width(1.5 * u)
    cr.move_to(3 * u, 12 * u)
    cr.line_to(21 * u, 12 * u)
    cr.move_to(7 * u, 8 * u)
    cr.line_to(3 * u, 12 * u)
    cr.line_to(7 * u, 16 * u)
    cr.move_to(17 * u, 8 * u)
    cr.line_to(21 * u, 12 * u)
    cr.line_to(17 * u, 16 * u)
    cr.stroke()


def _draw_resize_v(cr: cairo.Context, s: float) -> None:
    u = s / 24.0
    cr.set_source_rgba(1.0, 1.0, 1.0, 0.98)
    cr.set_line_width(1.5 * u)
    cr.move_to(12 * u, 3 * u)
    cr.line_to(12 * u, 21 * u)
    cr.move_to(8 * u, 7 * u)
    cr.line_to(12 * u, 3 * u)
    cr.line_to(16 * u, 7 * u)
    cr.move_to(8 * u, 17 * u)
    cr.line_to(12 * u, 21 * u)
    cr.line_to(16 * u, 17 * u)
    cr.stroke()


def _draw_resize_diag(cr: cairo.Context, s: float, flip: bool = False) -> None:
    u = s / 24.0
    cr.save()
    if flip:
        cr.translate(s, 0)
        cr.scale(-1, 1)
    cr.set_source_rgba(1.0, 1.0, 1.0, 0.98)
    cr.set_line_width(1.5 * u)
    cr.move_to(4 * u, 4 * u)
    cr.line_to(20 * u, 20 * u)
    cr.move_to(4 * u, 10 * u)
    cr.line_to(4 * u, 4 * u)
    cr.line_to(10 * u, 4 * u)
    cr.move_to(14 * u, 20 * u)
    cr.line_to(20 * u, 20 * u)
    cr.line_to(20 * u, 14 * u)
    cr.stroke()
    cr.restore()


def _draw_move(cr: cairo.Context, s: float) -> None:
    _draw_resize_h(cr, s)
    _draw_resize_v(cr, s)


def generate_cursor_theme(theme_dir: Path) -> Path:
    cursors_dir = theme_dir / "cursors"
    cursors_dir.mkdir(parents=True, exist_ok=True)
    (theme_dir / "index.theme").write_text(
        "[Icon Theme]\nName=Project_K_Cursor\nComment=Minimalist Wireframe Cursor\n",
        encoding="utf-8",
    )

    specs: Dict[str, Tuple[Callable[[cairo.Context, float], None], float, float, List[str]]] = {
        "left_ptr": (_draw_arrow, 2 / 24, 2 / 24, ["default", "arrow", "top_left_arrow"]),
        "pointer": (_draw_pointer, 12 / 24, 12 / 24, ["hand2", "hand1", "hand"]),
        "xterm": (_draw_text, 12 / 24, 12 / 24, ["text", "ibeam"]),
        "sb_h_double_arrow": (_draw_resize_h, 12 / 24, 12 / 24, ["ew-resize", "col-resize", "h_double_arrow", "left_side", "right_side"]),
        "sb_v_double_arrow": (_draw_resize_v, 12 / 24, 12 / 24, ["ns-resize", "row-resize", "v_double_arrow", "top_side", "bottom_side"]),
        "nwse-resize": (lambda c, s: _draw_resize_diag(c, s, False), 12 / 24, 12 / 24, ["top_left_corner", "bottom_right_corner", "se-resize", "nw-resize", "fd_double_arrow"]),
        "nesw-resize": (lambda c, s: _draw_resize_diag(c, s, True), 12 / 24, 12 / 24, ["top_right_corner", "bottom_left_corner", "sw-resize", "ne-resize", "bd_double_arrow"]),
        "fleur": (_draw_move, 12 / 24, 12 / 24, ["move", "all-scroll", "grabbing", "grab"]),
        "crosshair": (_draw_pointer, 12 / 24, 12 / 24, ["cross", "tcross"]),
    }

    sizes = (24, 32)
    for name, (fn, hx, hy, aliases) in specs.items():
        imgs = [(sz, int(round(sz * hx)), int(round(sz * hy)), _render_cairo_cursor(sz, fn)) for sz in sizes]
        target = cursors_dir / name
        target.write_bytes(_encode_xcursor(imgs))
        for al in aliases:
            link = cursors_dir / al
            if link.exists() or link.is_symlink():
                link.unlink()
            link.symlink_to(name)

    return theme_dir


def main() -> int:
    parser = argparse.ArgumentParser(description="Project_K — Générateur de curseur")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--out", type=str, default=str(Path.home() / ".icons" / "Project_K_Cursor"))
    args = parser.parse_args()

    out = generate_cursor_theme(Path(args.out))
    if args.self_test:
        assert (out / "cursors" / "left_ptr").read_bytes()[:4] == b"Xcur"
        print(f"CURSOR SELF-TEST OK: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
