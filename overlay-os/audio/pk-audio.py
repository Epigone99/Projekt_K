#!/usr/bin/env python3
"""
Project_K — Panneau Audio Dédié (`overlay-os/audio/pk-audio.py`).
Contrôle rapide du volume principal (segments LED), muet, périphériques de sortie,
microphone et lien direct vers les paramètres audio complets.
"""

from __future__ import annotations

import argparse
import math
import os
from pathlib import Path
import subprocess
import sys
import threading
from typing import Optional, Tuple

import cairo
import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk, Pango  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if not (PROJECT_ROOT / "app").is_dir():
    for cand in (Path.home() / "Project_k", Path.home() / "Home" / "PProjets" / "Project_k"):
        if (cand / "app").is_dir():
            PROJECT_ROOT = cand
            break
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.pk_sysutils import (  # noqa: E402
    get_audio_settings,
    get_mic_volume,
    get_volume,
    list_audio_sinks,
    list_audio_sources,
    set_default_audio_sink,
    set_default_audio_source,
    set_mic_volume,
    set_volume,
    toggle_mute,
)
from app.pk_viewer import BaseMinimalViewerWindow  # noqa: E402
from app.pk_widgets import SegmentedSlider  # noqa: E402
from app.theme_engine import _hex_to_rgb  # noqa: E402


class _AudioGlyph(Gtk.DrawingArea):
    """Icône vectorielle Cairo (haut-parleur / muet / micro, 0 % CPU au repos)."""

    def __init__(self, kind: str = "speaker", accent_rgb: Tuple[float, float, float] = (1.0, 1.0, 1.0)) -> None:
        super().__init__()
        self.set_size_request(18, 18)
        self.set_valign(Gtk.Align.CENTER)
        self._kind = kind
        self._accent = accent_rgb
        self.connect("draw", self._on_draw)

    def set_kind(self, kind: str, accent_rgb: Optional[Tuple[float, float, float]] = None) -> None:
        self._kind = kind
        if accent_rgb is not None:
            self._accent = accent_rgb
        self.queue_draw()

    def _on_draw(self, w: Gtk.Widget, cr: cairo.Context) -> bool:
        aw = float(w.get_allocated_width() or 18)
        ah = float(w.get_allocated_height() or 18)
        cx, cy = aw * 0.5, ah * 0.5
        r, g, b = self._accent
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        if self._kind == "mic":
            cr.set_source_rgba(r, g, b, 0.88)
            cr.set_line_width(1.35)
            cr.arc(cx, cy - 2.6, 2.5, math.pi, 0.0)
            cr.line_to(cx + 2.5, cy + 0.8)
            cr.arc(cx, cy + 0.8, 2.5, 0.0, math.pi)
            cr.close_path()
            cr.stroke()
            cr.arc(cx, cy + 0.5, 4.9, 0.15, math.pi - 0.15)
            cr.stroke()
            cr.move_to(cx, cy + 5.4)
            cr.line_to(cx, cy + 7.4)
            cr.stroke()
        else:
            cr.set_source_rgba(r, g, b, 0.50 if self._kind == "muted" else 0.92)
            cr.move_to(cx - 5.8, cy - 2.4)
            cr.line_to(cx - 3.0, cy - 2.4)
            cr.line_to(cx + 0.2, cy - 5.2)
            cr.line_to(cx + 0.2, cy + 5.2)
            cr.line_to(cx - 3.0, cy + 2.4)
            cr.line_to(cx - 5.8, cy + 2.4)
            cr.close_path()
            cr.fill()
            cr.set_line_width(1.35)
            if self._kind == "muted":
                cr.set_source_rgba(0.94, 0.27, 0.27, 0.92)
                cr.move_to(cx + 2.5, cy - 2.8)
                cr.line_to(cx + 6.5, cy + 2.8)
                cr.move_to(cx + 6.5, cy - 2.8)
                cr.line_to(cx + 2.5, cy + 2.8)
                cr.stroke()
            else:
                cr.set_source_rgba(r, g, b, 0.85)
                cr.arc(cx + 0.4, cy, 3.2, -0.78, 0.78)
                cr.stroke()
                cr.set_source_rgba(r, g, b, 0.45)
                cr.arc(cx + 0.4, cy, 5.8, -0.72, 0.72)
                cr.stroke()
        return False


class AudioControlWindow(BaseMinimalViewerWindow):
    def __init__(self, standalone: bool = True) -> None:
        super().__init__(Path("audio"), "audio", standalone=standalone, width=460, height=500)
        self.lbl_title.set_text("Audio")
        self.set_title("Audio")
        self._syncing = False

        theme = self.theme_engine.get_active_theme()
        ac = theme["colors"].get("accent", "#38bdf8")
        sc = theme["colors"].get("accent_secondary", "#ff4b2b")
        ar, ag, ab = _hex_to_rgb(ac, (56, 189, 248))
        accent_rgb = (ar / 255.0, ag / 255.0, ab / 255.0)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        root.set_border_width(12)
        self.body_box.pack_start(root, True, True, 0)

        # ── Volume principal ───────────────────────────────────────────
        out_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        out_card.get_style_context().add_class("pk-settings-section")
        out_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        lbl_out = Gtk.Label(label="SORTIE PRINCIPALE", xalign=0)
        lbl_out.get_style_context().add_class("pk-section-title")
        out_hdr.pack_start(lbl_out, True, True, 0)
        self.lbl_vol_val = Gtk.Label(label="70%", xalign=1)
        self.lbl_vol_val.get_style_context().add_class("pk-badge-dir")
        out_hdr.pack_end(self.lbl_vol_val, False, False, 0)
        out_card.pack_start(out_hdr, False, False, 0)

        vol_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.btn_mute = Gtk.Button()
        self.btn_mute.get_style_context().add_class("pk-tag")
        self.glyph_out = _AudioGlyph(kind="speaker", accent_rgb=accent_rgb)
        self.btn_mute.add(self.glyph_out)
        self.btn_mute.set_tooltip_text("Activer / couper le son")
        self.btn_mute.connect("clicked", lambda *_: (toggle_mute(), self.refresh_all()))
        vol_row.pack_start(self.btn_mute, False, False, 0)

        max_vol = 150 if get_audio_settings().get("overamplification") else 100
        self.slider_vol = SegmentedSlider(
            0, max_vol, 2, 70, segments=20, accent_hex=ac, secondary_hex=sc, warn_above=100
        )
        self.slider_vol.connect_changed(self._on_vol_changed)
        vol_row.pack_start(self.slider_vol, True, True, 0)
        out_card.pack_start(vol_row, False, False, 0)
        root.pack_start(out_card, False, False, 0)

        # ── Microphone ─────────────────────────────────────────────────
        mic_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        mic_card.get_style_context().add_class("pk-settings-section")
        mic_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.glyph_mic = _AudioGlyph(kind="mic", accent_rgb=accent_rgb)
        mic_hdr.pack_start(self.glyph_mic, False, False, 0)
        lbl_mic = Gtk.Label(label="ENTRÉE MICROPHONE", xalign=0)
        lbl_mic.get_style_context().add_class("pk-section-title")
        mic_hdr.pack_start(lbl_mic, True, True, 0)
        self.lbl_mic_val = Gtk.Label(label="100%", xalign=1)
        self.lbl_mic_val.get_style_context().add_class("pk-badge-dir")
        mic_hdr.pack_end(self.lbl_mic_val, False, False, 0)
        mic_card.pack_start(mic_hdr, False, False, 0)

        self.slider_mic = SegmentedSlider(
            0, 150, 2, 100, segments=20, accent_hex=ac, secondary_hex=sc, warn_above=100
        )
        self.slider_mic.connect_changed(self._on_mic_changed)
        mic_card.pack_start(self.slider_mic, False, False, 0)
        root.pack_start(mic_card, False, False, 0)

        # ── Périphériques de sortie (cartes & ports : Haut-parleurs / Casque) ──
        dev_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        dev_card.get_style_context().add_class("pk-settings-section")
        lbl_dev = Gtk.Label(label="PÉRIPHÉRIQUES DE SORTIE", xalign=0)
        lbl_dev.get_style_context().add_class("pk-section-title")
        dev_card.pack_start(lbl_dev, False, False, 0)
        sc_win = Gtk.ScrolledWindow()
        sc_win.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.sinks_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        sc_win.add(self.sinks_box)
        dev_card.pack_start(sc_win, True, True, 0)
        root.pack_start(dev_card, True, True, 0)

        # ── Périphériques d'entrée (microphones & ports) ───────────────
        in_dev_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        in_dev_card.get_style_context().add_class("pk-settings-section")
        lbl_in_dev = Gtk.Label(label="PÉRIPHÉRIQUES D'ENTRÉE", xalign=0)
        lbl_in_dev.get_style_context().add_class("pk-section-title")
        in_dev_card.pack_start(lbl_in_dev, False, False, 0)
        sc_in = Gtk.ScrolledWindow()
        sc_in.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.sources_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        sc_in.add(self.sources_box)
        in_dev_card.pack_start(sc_in, True, True, 0)
        root.pack_start(in_dev_card, True, True, 0)

        # ── Pied de page : lien rapide Paramètres Son ──────────────────
        foot_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_ref = Gtk.Button(label="↻ Actualiser")
        btn_ref.get_style_context().add_class("pk-tag")
        btn_ref.connect("clicked", lambda *_: self.refresh_all())
        foot_row.pack_start(btn_ref, False, False, 0)

        btn_set = Gtk.Button(label="◈ Paramètres Son")
        btn_set.get_style_context().add_class("pk-tag-active")
        set_py = str(PROJECT_ROOT / "overlay-os" / "settings" / "pk-settings.py")
        btn_set.connect("clicked", lambda *_: subprocess.Popen([sys.executable, set_py, "--page", "sound"]))
        foot_row.pack_end(btn_set, False, False, 0)
        root.pack_end(foot_row, False, False, 0)

        self.refresh_all()

    def on_theme_changed(self) -> None:
        theme = self.theme_engine.get_active_theme()
        ac = theme["colors"].get("accent", "#38bdf8")
        sc = theme["colors"].get("accent_secondary", "#ff4b2b")
        ar, ag, ab = _hex_to_rgb(ac, (56, 189, 248))
        accent_rgb = (ar / 255.0, ag / 255.0, ab / 255.0)
        self.slider_vol.set_theme_colors(ac, sc)
        self.slider_mic.set_theme_colors(ac, sc)
        self.glyph_out.set_kind(self.glyph_out._kind, accent_rgb=accent_rgb)
        self.glyph_mic.set_kind("mic", accent_rgb=accent_rgb)

    def _on_vol_changed(self, sl: SegmentedSlider) -> None:
        if self._syncing:
            return
        pct = int(round(sl.get_value()))
        self.lbl_vol_val.set_text(f"{pct}%")
        set_volume(pct, relative=False, max_pct=150 if get_audio_settings().get("overamplification") else 100)

    def _on_mic_changed(self, sl: SegmentedSlider) -> None:
        if self._syncing:
            return
        pct = int(round(sl.get_value()))
        self.lbl_mic_val.set_text(f"{pct}%")
        set_mic_volume(pct)

    def refresh_all(self) -> None:
        if os.environ.get("PROJECT_K_DRY_RUN") == "1":
            self.lbl_status.set_text("audio prêt")
            return

        def _w() -> None:
            vol = get_volume()
            mic = get_mic_volume()
            sinks = list_audio_sinks()
            sources = list_audio_sources()
            GLib.idle_add(self._apply, vol, mic, sinks, sources)

        threading.Thread(target=_w, daemon=True).start()

    def _populate_device_box(self, box: Gtk.Box, items: list, empty_msg: str, setter: object) -> None:
        for ch in box.get_children():
            box.remove(ch)
        if not items:
            lbl = Gtk.Label(label=empty_msg, xalign=0)
            lbl.get_style_context().add_class("pk-muted")
            box.pack_start(lbl, False, False, 2)
        for dev in items:
            active = bool(dev.get("active"))
            mark = "● " if active else "○ "
            b = Gtk.Button(label=f"{mark}{dev['label']}")
            for ch in b.get_children():
                if isinstance(ch, Gtk.Label):
                    ch.set_xalign(0.0)
                    ch.set_ellipsize(Pango.EllipsizeMode.END)
            b.get_style_context().add_class("pk-tag-active" if active else "pk-ghost")
            b.connect(
                "clicked",
                lambda *_a, did=dev["id"], fn=setter: (self.lbl_status.set_text(fn(did)[1]), self.refresh_all()),
            )
            box.pack_start(b, False, False, 0)
        box.show_all()

    def _apply(self, vol: dict, mic: dict, sinks: list, sources: Optional[list] = None) -> bool:
        self._syncing = True
        try:
            max_vol = 150 if get_audio_settings().get("overamplification") else 100
            self.slider_vol.set_range(0, max_vol)
            self.slider_vol.set_value(int(vol.get("percent", 70)), emit=False)
            self.lbl_vol_val.set_text(str(vol.get("label", "70%")))
            muted = bool(vol.get("muted"))
            self.glyph_out.set_kind("muted" if muted else "speaker")
            self.slider_mic.set_value(int(mic.get("percent", 100)), emit=False)
            self.lbl_mic_val.set_text(f"{int(mic.get('percent', 100))}%")
        finally:
            self._syncing = False

        self._populate_device_box(self.sinks_box, sinks, "Aucune sortie audio détectée.", set_default_audio_sink)
        self._populate_device_box(
            self.sources_box,
            sources if sources is not None else [],
            "Aucune entrée microphone détectée.",
            set_default_audio_source,
        )
        self.lbl_status.set_text("audio synchronisé")
        return False


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Project_K — Contrôle Audio Dédié")
    parser.add_argument("--self-test", "--check", dest="self_test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        os.environ["PROJECT_K_DRY_RUN"] = "1"
        win = AudioControlWindow(standalone=False)
        win.destroy()
        print("AUDIO SELF-TEST OK")
        return 0
    win = AudioControlWindow(standalone=True)
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
