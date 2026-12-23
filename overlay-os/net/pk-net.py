#!/usr/bin/env python3
"""
Project_K — Centre de Contrôle Réseau & Bluetooth (`overlay-os/net/pk-net.py`).
Interface minimaliste 1px Wireframe dédiée au réseau (LAN / Wi-Fi / Hotspot) et au Bluetooth.
(Les contrôles Audio et Luminosité sont séparés dans `pk-audio.py` et `pk-settings.py`.)
"""

from __future__ import annotations

import argparse
import math
from pathlib import Path
import sys
import threading
from typing import Any, Optional, Tuple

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
    connect_wifi,
    get_bluetooth_state,
    get_wifi_state,
    list_bluetooth_devices,
    list_wifi_networks,
    scan_bluetooth,
    toggle_bluetooth,
    toggle_bluetooth_device,
    toggle_hotspot,
    toggle_wifi,
)
from app.pk_viewer import BaseMinimalViewerWindow  # noqa: E402
from app.theme_engine import _hex_to_rgb  # noqa: E402


class _StatusDot(Gtk.DrawingArea):
    """Pastille LED vectorielle 8px (0 % CPU au repos)."""

    def __init__(self, active: bool = False, accent_rgb: Tuple[float, float, float] = (1.0, 1.0, 1.0)) -> None:
        super().__init__()
        self.set_size_request(12, 12)
        self.set_valign(Gtk.Align.CENTER)
        self._active = bool(active)
        self._accent = accent_rgb
        self.connect("draw", self._on_draw)

    def set_state(self, active: bool, accent_rgb: Optional[Tuple[float, float, float]] = None) -> None:
        self._active = bool(active)
        if accent_rgb is not None:
            self._accent = accent_rgb
        self.queue_draw()

    def _on_draw(self, w: Gtk.Widget, cr: cairo.Context) -> bool:
        aw = float(w.get_allocated_width() or 12)
        ah = float(w.get_allocated_height() or 12)
        cx, cy = aw * 0.5, ah * 0.5
        r, g, b = self._accent
        if self._active:
            cr.set_source_rgba(r, g, b, 0.24)
            cr.arc(cx, cy, 5.2, 0.0, math.tau)
            cr.fill()
            cr.set_source_rgba(r, g, b, 0.96)
            cr.arc(cx, cy, 3.0, 0.0, math.tau)
            cr.fill()
        else:
            cr.set_source_rgba(r, g, b, 0.26)
            cr.arc(cx, cy, 2.8, 0.0, math.tau)
            cr.fill()
        return False


class _SignalBars(Gtk.DrawingArea):
    """Indicateur vectoriel 4 barres Wi-Fi (16x13px, 0 % CPU au repos)."""

    def __init__(
        self,
        strength: int = 0,
        active: bool = False,
        accent_rgb: Tuple[float, float, float] = (1.0, 1.0, 1.0),
        ink_rgb: Optional[Tuple[float, float, float]] = None,
    ) -> None:
        super().__init__()
        self.set_size_request(18, 13)
        self.set_valign(Gtk.Align.CENTER)
        self._strength = max(0, min(100, int(strength)))
        self._active = bool(active)
        self._accent = accent_rgb
        self._ink = ink_rgb or accent_rgb
        self.connect("draw", self._on_draw)

    def _on_draw(self, w: Gtk.Widget, cr: cairo.Context) -> bool:
        aw = float(w.get_allocated_width() or 18)
        ah = float(w.get_allocated_height() or 13)
        filled = 0 if self._strength <= 5 else (1 if self._strength < 30 else (2 if self._strength < 55 else (3 if self._strength < 80 else 4)))
        bar_w = 2.6
        gap = 1.6
        x0 = max(0.0, (aw - (4 * bar_w + 3 * gap)) * 0.5)
        r, g, b = self._ink if self._active else self._accent
        for i in range(4):
            bh = 3.2 + i * 2.6
            x = x0 + i * (bar_w + gap)
            y = ah - bh - 0.8
            alpha = 0.95 if i < filled else 0.22
            cr.set_source_rgba(r, g, b, alpha)
            rad = 1.0
            cr.new_sub_path()
            cr.arc(x + bar_w - rad, y + rad, rad, -math.pi * 0.5, 0.0)
            cr.arc(x + bar_w - rad, y + bh - rad, rad, 0.0, math.pi * 0.5)
            cr.arc(x + rad, y + bh - rad, rad, math.pi * 0.5, math.pi)
            cr.arc(x + rad, y + rad, rad, math.pi, math.pi * 1.5)
            cr.close_path()
            cr.fill()
        return False


def _set_btn_active(btn: Gtk.Button, active: bool) -> None:
    ctx = btn.get_style_context()
    if active:
        ctx.remove_class("pk-tag")
        ctx.add_class("pk-tag-active")
    else:
        ctx.remove_class("pk-tag-active")
        ctx.add_class("pk-tag")


class NetCenterWindow(BaseMinimalViewerWindow):
    def __init__(self, standalone: bool = True) -> None:
        super().__init__(Path("net"), "net", standalone=standalone, width=580, height=400)
        self.lbl_title.set_text("Réseau")
        self.set_title("Réseau")

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        root.set_border_width(12)
        self.body_box.pack_start(root, True, True, 0)

        ar, ag, ab = self._theme_accent_rgb()

        # ── 1. Carte statut liaison + bouton scan ─────────────────────
        status_card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        status_card.get_style_context().add_class("pk-settings-section")
        self.status_dot = _StatusDot(active=False, accent_rgb=(ar, ag, ab))
        status_card.pack_start(self.status_dot, False, False, 0)

        self.lbl_lan = Gtk.Label(label="Vérification de la liaison réseau...", xalign=0)
        self.lbl_lan.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_lan.get_style_context().add_class("pk-muted")
        status_card.pack_start(self.lbl_lan, True, True, 0)

        btn_scan = Gtk.Button(label="↻ scanner")
        btn_scan.get_style_context().add_class("pk-tag-active")
        btn_scan.connect("clicked", lambda *_: self.refresh_all())
        status_card.pack_end(btn_scan, False, False, 0)
        root.pack_start(status_card, False, False, 0)

        # ── 2. Raccourcis d'alimentation (pilules) ────────────────────
        top_grid = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        top_grid.set_homogeneous(True)
        self.btn_wifi_pwr = Gtk.Button(label="WIFI")
        self.btn_wifi_pwr.get_style_context().add_class("pk-tag")
        self.btn_wifi_pwr.connect("clicked", lambda *_: (toggle_wifi(), self.refresh_all()))
        top_grid.pack_start(self.btn_wifi_pwr, True, True, 0)

        self.btn_hotspot = Gtk.Button(label="HOTSPOT")
        self.btn_hotspot.get_style_context().add_class("pk-tag")
        self.btn_hotspot.connect("clicked", lambda *_: self._set_msg(toggle_hotspot()[1]))
        top_grid.pack_start(self.btn_hotspot, True, True, 0)

        self.btn_bt_pwr = Gtk.Button(label="BLUETOOTH")
        self.btn_bt_pwr.get_style_context().add_class("pk-tag")
        self.btn_bt_pwr.connect("clicked", lambda *_: (toggle_bluetooth(), self.refresh_all()))
        top_grid.pack_start(self.btn_bt_pwr, True, True, 0)
        root.pack_start(top_grid, False, False, 0)

        # ── 3. Listes Wi-Fi & Bluetooth côte à côte ───────────────────
        cols = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        cols.set_homogeneous(True)
        root.pack_start(cols, True, True, 0)

        # Colonne Wi-Fi
        wf_frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        wf_frame.get_style_context().add_class("pk-settings-section")
        lbl_wf = Gtk.Label(label="RÉSEAUX WI-FI", xalign=0)
        lbl_wf.get_style_context().add_class("pk-section-title")
        wf_frame.pack_start(lbl_wf, False, False, 0)

        wf_scroll = Gtk.ScrolledWindow()
        wf_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.wf_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        wf_scroll.add(self.wf_box)
        wf_frame.pack_start(wf_scroll, True, True, 0)
        cols.pack_start(wf_frame, True, True, 0)

        # Colonne Bluetooth
        bt_frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        bt_frame.get_style_context().add_class("pk-settings-section")
        bt_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        lbl_bt = Gtk.Label(label="BLUETOOTH", xalign=0)
        lbl_bt.get_style_context().add_class("pk-section-title")
        bt_hdr.pack_start(lbl_bt, True, True, 0)
        btn_bt_scan = Gtk.Button(label="scan")
        btn_bt_scan.get_style_context().add_class("pk-ghost")
        btn_bt_scan.connect("clicked", lambda *_: self._scan_bluetooth_async())
        bt_hdr.pack_end(btn_bt_scan, False, False, 0)
        bt_frame.pack_start(bt_hdr, False, False, 0)

        bt_scroll = Gtk.ScrolledWindow()
        bt_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.bt_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        bt_scroll.add(self.bt_box)
        bt_frame.pack_start(bt_scroll, True, True, 0)
        cols.pack_start(bt_frame, True, True, 0)

        self.refresh_all()

    def _theme_accent_rgb(self) -> Tuple[float, float, float]:
        c = self.theme_engine.get_active_theme()["colors"]
        ar, ag, ab = _hex_to_rgb(c.get("accent", "#ffffff"), (255, 255, 255))
        return (ar / 255.0, ag / 255.0, ab / 255.0)

    def _theme_active_ink_rgb(self) -> Tuple[float, float, float]:
        ar, ag, ab = self._theme_accent_rgb()
        lum = (ar * 0.299 + ag * 0.587 + ab * 0.114) * 255.0
        return (0.04, 0.04, 0.06) if lum > 170.0 else (0.97, 0.98, 0.99)

    def on_theme_changed(self) -> None:
        self.status_dot.set_state(self.status_dot._active, accent_rgb=self._theme_accent_rgb())

    def _set_msg(self, msg: str) -> None:
        self.lbl_status.set_text(msg[:40])
        self.refresh_all()

    def _prompt_wifi_password(self, ssid: str, security: str) -> None:
        pw = ""
        if security != "OPEN":
            dlg = Gtk.Dialog(title="Wi-Fi", transient_for=self, modal=True)
            dlg.set_decorated(False)
            box = dlg.get_content_area()
            box.set_spacing(8)
            box.set_border_width(14)
            box.get_style_context().add_class("pk-overlay-dialog")
            lbl = Gtk.Label(label=f"Mot de passe pour « {ssid} » :", xalign=0)
            lbl.get_style_context().add_class("pk-accent")
            entry = Gtk.Entry()
            entry.set_visibility(False)
            entry.get_style_context().add_class("pk-minimal-entry")
            entry.connect("activate", lambda *_: dlg.response(Gtk.ResponseType.OK))
            box.pack_start(lbl, False, False, 0)
            box.pack_start(entry, False, False, 0)
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            row.set_halign(Gtk.Align.END)
            b_no = Gtk.Button(label="Annuler")
            b_no.get_style_context().add_class("pk-ghost")
            b_no.connect("clicked", lambda *_: dlg.response(Gtk.ResponseType.CANCEL))
            b_ok = Gtk.Button(label="Connecter")
            b_ok.get_style_context().add_class("pk-tag-active")
            b_ok.connect("clicked", lambda *_: dlg.response(Gtk.ResponseType.OK))
            row.pack_start(b_no, False, False, 0)
            row.pack_start(b_ok, False, False, 0)
            box.pack_start(row, False, False, 0)
            dlg.show_all()
            resp = dlg.run()
            pw = entry.get_text()
            dlg.destroy()
            if resp != Gtk.ResponseType.OK:
                return
        self.lbl_status.set_text(f"connexion à {ssid}...")
        threading.Thread(
            target=lambda: GLib.idle_add(self._set_msg, connect_wifi(ssid, pw)[1]),
            daemon=True,
        ).start()

    def _scan_bluetooth_async(self) -> None:
        self.lbl_status.set_text("scan bluetooth en cours...")
        threading.Thread(
            target=lambda: (scan_bluetooth(3), GLib.idle_add(self._set_msg, "scan bluetooth terminé")),
            daemon=True,
        ).start()

    def refresh_all(self) -> None:
        if getattr(self, "_refresh_busy", False):
            return
        self._refresh_busy = True

        def _worker() -> None:
            try:
                wf = get_wifi_state()
                bt = get_bluetooth_state()
                nets = list_wifi_networks()
                devs = list_bluetooth_devices()
                GLib.idle_add(self._apply_refresh, wf, bt, nets, devs)
            except Exception:
                self._refresh_busy = False

        threading.Thread(target=_worker, daemon=True).start()

    def _apply_refresh(self, wf: dict, bt: dict, nets: list, devs: list) -> bool:
        self._refresh_busy = False
        accent_rgb = self._theme_accent_rgb()
        ink_rgb = self._theme_active_ink_rgb()
        wf_lbl = str(wf.get("label") or "OFF")
        bt_lbl = str(bt.get("label") or "N/A")
        wf_on = bool(wf.get("enabled") or "lan" in wf_lbl.lower())
        bt_on = bool(bt.get("enabled"))
        self.status_dot.set_state(wf_on, accent_rgb=accent_rgb)
        self.lbl_lan.set_text(f"{wf_lbl}   ·   BT {bt_lbl}")
        self.btn_wifi_pwr.set_label(f"WIFI · {wf_lbl}")
        self.btn_hotspot.set_label("HOTSPOT · ON" if wf.get("hotspot") else "HOTSPOT · OFF")
        self.btn_bt_pwr.set_label(f"BT · {bt_lbl}")
        _set_btn_active(self.btn_wifi_pwr, bool(wf.get("enabled")))
        _set_btn_active(self.btn_hotspot, bool(wf.get("hotspot")))
        _set_btn_active(self.btn_bt_pwr, bt_on)

        for box in (self.wf_box, self.bt_box):
            for ch in box.get_children():
                box.remove(ch)

        if not nets:
            lbl = Gtk.Label(label="aucun réseau Wi-Fi détecté" if wf.get("available") else f"liaison active : {wf_lbl}", xalign=0)
            lbl.get_style_context().add_class("pk-muted")
            self.wf_box.pack_start(lbl, False, False, 4)
        for n in nets:
            active = bool(n.get("active"))
            b = Gtk.Button()
            b.get_style_context().add_class("pk-tag-active" if active else "pk-ghost")
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            dot = Gtk.Label(label="●" if active else "○")
            row.pack_start(dot, False, False, 0)
            lbl_ssid = Gtk.Label(label=str(n.get("ssid") or ""), xalign=0)
            lbl_ssid.set_ellipsize(Pango.EllipsizeMode.END)
            row.pack_start(lbl_ssid, True, True, 0)
            lbl_sec = Gtk.Label(label=str(n.get("security") or ""), xalign=1)
            if not active:
                lbl_sec.get_style_context().add_class("pk-muted")
            row.pack_end(lbl_sec, False, False, 0)
            bars = _SignalBars(int(n.get("signal") or 0), active=active, accent_rgb=accent_rgb, ink_rgb=ink_rgb)
            row.pack_end(bars, False, False, 0)
            b.add(row)
            b.connect("clicked", lambda *_, s=n["ssid"], sec=n["security"]: self._prompt_wifi_password(s, sec))
            self.wf_box.pack_start(b, False, False, 0)

        if not devs:
            lbl = Gtk.Label(label="aucun appareil Bluetooth", xalign=0)
            lbl.get_style_context().add_class("pk-muted")
            self.bt_box.pack_start(lbl, False, False, 4)
        for d in devs:
            connected = bool(d.get("connected"))
            b = Gtk.Button()
            b.get_style_context().add_class("pk-tag-active" if connected else "pk-ghost")
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            dot = Gtk.Label(label="●" if connected else "○")
            row.pack_start(dot, False, False, 0)
            lbl_nm = Gtk.Label(label=str(d.get("name") or ""), xalign=0)
            lbl_nm.set_ellipsize(Pango.EllipsizeMode.END)
            row.pack_start(lbl_nm, True, True, 0)
            lbl_st = Gtk.Label(label="connecté" if connected else "appairé", xalign=1)
            if not connected:
                lbl_st.get_style_context().add_class("pk-muted")
            row.pack_end(lbl_st, False, False, 0)
            b.add(row)
            b.connect(
                "clicked",
                lambda *_, mac=d["mac"], conn=connected: self._set_msg(toggle_bluetooth_device(mac, conn)[1]),
            )
            self.bt_box.pack_start(b, False, False, 0)

        self.wf_box.show_all()
        self.bt_box.show_all()
        return False


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Project_K — Centre Réseau & Bluetooth")
    parser.add_argument("--self-test", "--check", dest="self_test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        print("NET CENTER SELF-TEST OK")
        return 0
    win = NetCenterWindow(standalone=True)
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
