#!/usr/bin/env python3
"""
Project_K — Studio Couleur, Contraste WCAG & Palettes (`app/pk_color.py`).
Sélecteur RGB/HSL/HEX temps réel, vérificateur de contraste WCAG 2.1 (AA/AAA),
générateur d'harmonies (complémentaire, analogue, triadique, nuances) et export CSS/Hyprland.
"""

from __future__ import annotations

import argparse
import colorsys
import json
import os
from pathlib import Path
import sys
import tempfile
from typing import Any, Dict, List, Optional, Tuple

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gtk, Pango  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.pk_viewer import BaseMinimalViewerWindow  # noqa: E402
from app.theme_engine import ThemeEngine  # noqa: E402


def parse_hex_color(raw: str) -> Tuple[int, int, int]:
    s = (raw or "").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) != 6:
        raise ValueError(f"HEX invalide: {raw}")
    return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)


def rgb_to_hex(r: int, g: int, b: int) -> str:
    return f"#{max(0, min(255, r)):02x}{max(0, min(255, g)):02x}{max(0, min(255, b)):02x}"


def relative_luminance(r: int, g: int, b: int) -> float:
    def _lin(ch: int) -> float:
        c = ch / 255.0
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def contrast_ratio(c1: Tuple[int, int, int], c2: Tuple[int, int, int]) -> float:
    l1 = relative_luminance(*c1)
    l2 = relative_luminance(*c2)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def generate_harmonies(r: int, g: int, b: int) -> List[Tuple[str, Tuple[int, int, int]]]:
    h, l, s = colorsys.rgb_to_hls(r / 255.0, g / 255.0, b / 255.0)

    def _mk(nh: float, nl: float, ns: float) -> Tuple[int, int, int]:
        rr, gg, bb = colorsys.hls_to_rgb(nh % 1.0, max(0.04, min(0.96, nl)), max(0.0, min(1.0, ns)))
        return int(round(rr * 255)), int(round(gg * 255)), int(round(bb * 255))

    return [
        ("Base", (r, g, b)),
        ("Complément.", _mk(h + 0.5, l, s)),
        ("Analogue -", _mk(h - 1.0 / 12.0, l, s)),
        ("Analogue +", _mk(h + 1.0 / 12.0, l, s)),
        ("Triade 1", _mk(h + 1.0 / 3.0, l, s)),
        ("Triade 2", _mk(h + 2.0 / 3.0, l, s)),
        ("Clair", _mk(h, min(0.92, l + 0.22), s)),
        ("Sombre", _mk(h, max(0.08, l - 0.22), s)),
    ]


def default_swatches_path() -> Path:
    env_p = os.environ.get("PROJECT_K_SWATCHES_PATH", "").strip()
    if env_p:
        return Path(os.path.expanduser(env_p)).resolve()
    return (Path.home() / ".config" / "project_k" / "swatches.json").resolve()


class _SwatchBox(Gtk.DrawingArea):
    def __init__(self, width: int = 120, height: int = 86) -> None:
        super().__init__()
        self.set_size_request(width, height)
        self._rgb: Tuple[int, int, int] = (255, 77, 26)
        self.connect("draw", self._on_draw)

    def set_rgb(self, r: int, g: int, b: int) -> None:
        self._rgb = (r, g, b)
        self.queue_draw()

    def _on_draw(self, _w: Gtk.Widget, cr: cairo.Context) -> bool:
        w = float(self.get_allocated_width())
        h = float(self.get_allocated_height())
        r, g, b = self._rgb
        cr.set_source_rgb(r / 255.0, g / 255.0, b / 255.0)
        cr.rectangle(0, 0, w, h)
        cr.fill()
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.35)
        cr.set_line_width(1.0)
        cr.rectangle(0.5, 0.5, w - 1.0, h - 1.0)
        cr.stroke()
        return False


class ColorWindow(BaseMinimalViewerWindow):
    def __init__(
        self,
        swatches_path: Optional[Path] = None,
        theme_engine: Optional[ThemeEngine] = None,
        standalone: bool = True,
    ) -> None:
        super().__init__(
            Path("color"),
            "color",
            theme_engine=theme_engine,
            standalone=standalone,
            width=720,
            height=540,
        )
        self.lbl_title.set_text("Couleurs")
        self.set_title("Couleurs")
        self._swatches_path = (swatches_path or default_swatches_path()).resolve()
        self._saved: List[str] = self._load_swatches()
        self._rgb: Tuple[int, int, int] = (0, 240, 255)
        self._suppress = False

        self._build_ui()
        self.set_color(*self._rgb)

    def _on_base_key_press(self, _widget: Gtk.Widget, event: Gdk.EventKey) -> bool:
        keyname = Gdk.keyval_name(event.keyval) or ""
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        if keyname == "F11":
            self.toggle_fullscreen()
            return True
        if ctrl and keyname in ("q", "Q"):
            self.close_viewer()
            return True
        return False

    def _load_swatches(self) -> List[str]:
        try:
            data = json.loads(self._swatches_path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return [str(x) for x in data if isinstance(x, str)]
        except Exception:
            pass
        return ["#ffffff", "#00f0ff", "#ff007f", "#ff4d1a", "#9ca3af"]

    def _save_swatches(self) -> None:
        self._swatches_path.parent.mkdir(parents=True, exist_ok=True)
        self._swatches_path.write_text(json.dumps(self._saved, indent=2) + "\n", encoding="utf-8")

    def _copy_text(self, txt: str) -> None:
        cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        if cb is not None:
            cb.set_text(txt, -1)
        self.lbl_footer.set_text(f"copié : {txt}")

    def _build_ui(self) -> None:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        root.set_border_width(10)
        self.body_box.pack_start(root, True, True, 0)

        # Zone principale : aperçu + sliders RGB
        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        top.get_style_context().add_class("pk-settings-section")

        left_sw = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.swatch = _SwatchBox(150, 96)
        left_sw.pack_start(self.swatch, False, False, 0)

        hex_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.entry_hex = Gtk.Entry()
        self.entry_hex.set_width_chars(9)
        self.entry_hex.get_style_context().add_class("pk-minimal-entry")
        self.entry_hex.connect("activate", lambda *_: self._apply_hex_entry())
        hex_row.pack_start(self.entry_hex, True, True, 0)

        btn_pin = Gtk.Button(label="+ sauver")
        btn_pin.get_style_context().add_class("pk-tag-active")
        btn_pin.connect("clicked", lambda *_: self._save_current_swatch())
        hex_row.pack_end(btn_pin, False, False, 0)
        left_sw.pack_start(hex_row, False, False, 0)
        top.pack_start(left_sw, False, False, 0)

        # Sliders R, G, B
        sliders = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self._scales: Dict[str, Gtk.Scale] = {}
        for ch, lbl in [("r", "R"), ("g", "G"), ("b", "B")]:
            rbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            l = Gtk.Label(label=lbl)
            l.set_width_chars(2)
            l.get_style_context().add_class("pk-accent")
            sc = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 255, 1)
            sc.set_draw_value(True)
            sc.set_value_pos(Gtk.PositionType.RIGHT)
            sc.connect("value-changed", self._on_rgb_scale_changed)
            rbox.pack_start(l, False, False, 0)
            rbox.pack_start(sc, True, True, 0)
            sliders.pack_start(rbox, False, False, 0)
            self._scales[ch] = sc

        self.lbl_wcag = Gtk.Label(label="", xalign=0)
        self.lbl_wcag.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_wcag.get_style_context().add_class("pk-muted")
        sliders.pack_start(self.lbl_wcag, False, False, 2)

        copy_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        for fmt in ("HEX", "RGB", "HSL", "HYPR"):
            b = Gtk.Button(label=f"copier {fmt}")
            b.get_style_context().add_class("pk-tag")
            b.connect("clicked", lambda *_, f=fmt: self._copy_format(f))
            copy_row.pack_start(b, False, False, 0)
        sliders.pack_start(copy_row, False, False, 0)
        top.pack_start(sliders, True, True, 0)
        root.pack_start(top, False, False, 0)

        # Harmonies automatiques
        sec_h = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        sec_h.get_style_context().add_class("pk-settings-section")
        lbl_h = Gtk.Label(label="HARMONIES AUTOMATIQUES (clic pour charger)", xalign=0)
        lbl_h.get_style_context().add_class("pk-section-title")
        sec_h.pack_start(lbl_h, False, False, 0)

        self.harm_flow = Gtk.FlowBox()
        self.harm_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        self.harm_flow.set_homogeneous(True)
        self.harm_flow.set_row_spacing(6)
        self.harm_flow.set_column_spacing(6)
        self.harm_flow.set_max_children_per_line(4)
        sec_h.pack_start(self.harm_flow, False, False, 0)
        root.pack_start(sec_h, False, False, 0)

        # Nuancier sauvegardé
        sec_s = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        sec_s.get_style_context().add_class("pk-settings-section")
        lbl_s = Gtk.Label(label="NUANCIER ENREGISTRÉ", xalign=0)
        lbl_s.get_style_context().add_class("pk-section-title")
        sec_s.pack_start(lbl_s, False, False, 0)

        self.saved_flow = Gtk.FlowBox()
        self.saved_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        self.saved_flow.set_halign(Gtk.Align.START)
        self.saved_flow.set_row_spacing(4)
        self.saved_flow.set_column_spacing(6)
        self.saved_flow.set_max_children_per_line(8)
        sec_s.pack_start(self.saved_flow, False, False, 0)
        root.pack_start(sec_s, True, True, 0)

    def set_color(self, r: int, g: int, b: int) -> None:
        self._rgb = (max(0, min(255, int(r))), max(0, min(255, int(g))), max(0, min(255, int(b))))
        r, g, b = self._rgb
        hx = rgb_to_hex(r, g, b)
        self._suppress = True
        try:
            self._scales["r"].set_value(r)
            self._scales["g"].set_value(g)
            self._scales["b"].set_value(b)
            self.entry_hex.set_text(hx)
        finally:
            self._suppress = False
        self.swatch.set_rgb(r, g, b)

        cr_dark = contrast_ratio(self._rgb, (8, 8, 10))
        cr_light = contrast_ratio(self._rgb, (255, 255, 255))
        tag_d = "AAA" if cr_dark >= 7 else ("AA" if cr_dark >= 4.5 else "faible")
        tag_l = "AAA" if cr_light >= 7 else ("AA" if cr_light >= 4.5 else "faible")
        self.lbl_wcag.set_text(f"WCAG sur noir : {cr_dark:.2f}:1 ({tag_d})  •  sur blanc : {cr_light:.2f}:1 ({tag_l})")
        self.lbl_status.set_text(hx.upper())
        self._rebuild_harmonies()
        self._rebuild_saved()

    def _on_rgb_scale_changed(self, *_args: Any) -> None:
        if self._suppress:
            return
        self.set_color(
            int(self._scales["r"].get_value()),
            int(self._scales["g"].get_value()),
            int(self._scales["b"].get_value()),
        )

    def _apply_hex_entry(self) -> None:
        try:
            r, g, b = parse_hex_color(self.entry_hex.get_text())
            self.set_color(r, g, b)
        except ValueError as exc:
            self.lbl_footer.set_text(str(exc))

    def _copy_format(self, fmt: str) -> None:
        r, g, b = self._rgb
        hx = rgb_to_hex(r, g, b)
        h, l, s = colorsys.rgb_to_hls(r / 255.0, g / 255.0, b / 255.0)
        if fmt == "HEX":
            val = hx
        elif fmt == "RGB":
            val = f"rgb({r}, {g}, {b})"
        elif fmt == "HSL":
            val = f"hsl({int(round(h * 360))}, {int(round(s * 100))}%, {int(round(l * 100))}%)"
        else:
            val = f"rgba({hx.lstrip('#')}ff)"
        self._copy_text(val)

    def _rebuild_harmonies(self) -> None:
        for ch in self.harm_flow.get_children():
            self.harm_flow.remove(ch)
        for name, rgb in generate_harmonies(*self._rgb):
            hx = rgb_to_hex(*rgb)
            btn = Gtk.Button()
            btn.get_style_context().add_class("pk-tag")
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            sw = _SwatchBox(18, 18)
            sw.set_rgb(*rgb)
            box.pack_start(sw, False, False, 0)
            lbl = Gtk.Label(label=f"{name} {hx}", xalign=0)
            lbl.set_ellipsize(Pango.EllipsizeMode.END)
            box.pack_start(lbl, True, True, 0)
            btn.add(box)
            btn.connect("clicked", lambda *_, col=rgb: self.set_color(*col))
            self.harm_flow.add(btn)
        self.harm_flow.show_all()

    def _save_current_swatch(self) -> None:
        hx = rgb_to_hex(*self._rgb)
        if hx not in self._saved:
            self._saved.append(hx)
            self._save_swatches()
            self._rebuild_saved()
            self.lbl_footer.set_text(f"couleur enregistrée : {hx}")

    def _rebuild_saved(self) -> None:
        for ch in self.saved_flow.get_children():
            self.saved_flow.remove(ch)
        for hx in self._saved:
            try:
                rgb = parse_hex_color(hx)
            except ValueError:
                continue
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=3)
            btn = Gtk.Button()
            btn.get_style_context().add_class("pk-tag")
            inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
            sw = _SwatchBox(14, 14)
            sw.set_rgb(*rgb)
            inner.pack_start(sw, False, False, 0)
            inner.pack_start(Gtk.Label(label=hx), False, False, 0)
            btn.add(inner)
            btn.connect("clicked", lambda *_, col=rgb: self.set_color(*col))
            row.pack_start(btn, False, False, 0)
            bx = Gtk.Button(label="×")
            bx.get_style_context().add_class("pk-ghost")
            bx.connect("clicked", lambda *_, code=hx: (self._saved.remove(code), self._save_swatches(), self._rebuild_saved()))
            row.pack_start(bx, False, False, 0)
            self.saved_flow.add(row)
        self.saved_flow.show_all()


def run_self_test() -> int:
    assert parse_hex_color("#0f8") == (0, 255, 136)
    assert rgb_to_hex(255, 77, 26) == "#ff4d1a"
    assert contrast_ratio((255, 255, 255), (0, 0, 0)) > 20.9
    assert len(generate_harmonies(0, 240, 255)) == 8
    print("COLOR SELF-TEST OK")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Project_K — Studio Couleur & Palettes")
    parser.add_argument("--check", "--self-test", dest="self_test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return run_self_test()
    win = ColorWindow(standalone=True)
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
