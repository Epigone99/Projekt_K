#!/usr/bin/env python3
"""
Project_K — Panneau Paramètres OS Ubuntu-Grade (`overlay-os/settings/pk-settings.py`).
Interface 2 volets (catégories à gauche, cartes 1px Wireframe à droite) :
  1. Wi-Fi & Réseau       5. Énergie
  2. Bluetooth           6. Souris & Pavé tactile
  3. Écrans & Partage    7. Clavier & Raccourcis
  4. Son (Sortie/Entrée) 8. Apparence & Système
Optimisé pour ouverture instantanée (0 subprocess synchrone, cache vignettes RAM/disque,
chargement asynchrone par lots, sliders debouncés et mise à jour in-place de la galerie).
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, Pango  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if not (PROJECT_ROOT / "app").is_dir():
    for cand in (Path.home() / "Project_k", Path.home() / "Home" / "PProjets" / "Project_k"):
        if (cand / "app").is_dir():
            PROJECT_ROOT = cand
            break
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.pk_sysutils import (  # noqa: E402
    apply_display_config,
    apply_input_settings,
    connect_wifi,
    get_audio_settings,
    get_battery,
    get_bluetooth_state,
    get_brightness,
    get_display_config,
    get_dnd_state,
    get_idle_timeout,
    get_input_settings,
    get_mic_volume,
    get_power_profile,
    get_ram_percent,
    get_system_edition,
    get_volume,
    get_wifi_state,
    list_audio_sinks,
    list_audio_sources,
    list_audio_streams,
    list_bluetooth_devices,
    list_monitors,
    list_wifi_networks,
    load_custom_keybindings,
    restart_screenshare_portal,
    save_audio_settings,
    save_custom_keybindings,
    scan_bluetooth,
    set_audio_balance,
    set_brightness,
    set_default_audio_sink,
    set_default_audio_source,
    set_idle_timeout,
    set_mic_volume,
    set_power_profile,
    set_stream_volume,
    set_volume,
    test_audio_output,
    toggle_bluetooth,
    toggle_bluetooth_device,
    toggle_dnd,
    toggle_hotspot,
    toggle_mic_mute,
    toggle_mute,
    toggle_wifi,
)
from app.pk_apps_manager import (  # noqa: E402
    SOURCE_LABELS,
    find_app_user_paths,
    format_size_bytes,
    list_installed_apps,
    uninstall_app,
)
from app.pk_devices_manager import (  # noqa: E402
    CATEGORY_LABELS,
    list_all_devices,
    run_device_action,
)
from app.pk_viewer import BaseMinimalViewerWindow  # noqa: E402
from app.pk_widgets import CyberSwitch, SegmentedSlider  # noqa: E402
from app.theme_engine import ACCENT_PRESETS, ThemeEngine, _hex_to_rgb  # noqa: E402

VALID_PAGES = (
    "network",
    "bluetooth",
    "displays",
    "sound",
    "power",
    "mouse",
    "keyboard",
    "appearance",
    "apps",
    "devices",
    "system",
)

THUMB_CACHE_DIR = Path.home() / ".cache" / "project_k" / "wall_thumbs"
_THUMB_CACHE_MAX = 96


def _load_wall_mod() -> Any:
    spec = importlib.util.spec_from_file_location("pk_wall", str(PROJECT_ROOT / "overlay-os" / "wallpaper" / "pk-wall.py"))
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def _make_swatch(bg_rgb: List[int], accent_hex: str, fg_hex: str) -> Gtk.DrawingArea:
    da = Gtk.DrawingArea()
    da.set_size_request(44, 16)
    ar, ag, ab = _hex_to_rgb(accent_hex)
    fr, fg, fb = _hex_to_rgb(fg_hex)

    def _draw(_w: Gtk.Widget, cr: cairo.Context) -> bool:
        cr.set_source_rgb(bg_rgb[0] / 255.0, bg_rgb[1] / 255.0, bg_rgb[2] / 255.0)
        cr.rectangle(0.5, 0.5, 43, 15)
        cr.fill_preserve()
        cr.set_source_rgba(1, 1, 1, 0.3)
        cr.set_line_width(1.0)
        cr.stroke()
        cr.set_source_rgb(ar / 255.0, ag / 255.0, ab / 255.0)
        cr.rectangle(4, 4, 16, 8)
        cr.fill()
        cr.set_source_rgb(fr / 255.0, fg / 255.0, fb / 255.0)
        cr.rectangle(24, 4, 16, 8)
        cr.fill()
        return False

    da.connect("draw", _draw)
    return da


class SettingsWindow(BaseMinimalViewerWindow):
    def __init__(
        self,
        theme_engine: Optional[ThemeEngine] = None,
        standalone: bool = True,
        initial_page: str = "displays",
    ) -> None:
        te = theme_engine if theme_engine is not None else ThemeEngine(dry_run=(os.environ.get("PROJECT_K_DRY_RUN") == "1"))
        super().__init__(Path("settings"), "settings", theme_engine=te, standalone=standalone, width=780, height=560)
        self.lbl_title.set_text("Paramètres")
        self.set_title("Paramètres")
        self._wall_mod = _load_wall_mod()
        self._initial_page = initial_page if initial_page in VALID_PAGES else "appearance"
        self._mon_list: List[Dict[str, Any]] = []
        self._audio_lock = False
        self._open_wall_folder: str = ""
        self._dnd_targets = [Gtk.TargetEntry.new("text/plain", Gtk.TargetFlags.SAME_APP, 0)]

        # Caches, contrôle asynchrone et anti-rebond (debounce)
        self._thumb_cache: Dict[Tuple[str, int, int, int], Any] = {}
        self._accent_cache: Dict[Tuple[str, int], str] = {}
        self._thumb_gen: int = 0
        self._drawer_thumb_gen: int = 0
        self._destroyed: bool = False
        self._apply_lock = threading.Lock()
        self._debounce_ids: Dict[str, int] = {}
        self._last_refresh_ts: Dict[str, float] = {}
        self._wall_tile_widgets: Dict[str, Tuple[Gtk.Button, Gtk.Overlay, Gtk.Label]] = {}
        self._folder_tile_widgets: Dict[str, Tuple[Gtk.Button, Gtk.Label]] = {}
        self._wall_drag_scroll_id: int = 0
        self.connect("destroy", self._on_destroy_cleanup)

        self._inject_settings_css()
        self._build_ui()

    def _on_destroy_cleanup(self, *_args: Any) -> None:
        self._destroyed = True
        self._thumb_gen += 1
        self._drawer_thumb_gen += 1
        self._stop_wall_drag_autoscroll()
        for tid in list(self._debounce_ids.values()):
            try:
                GLib.source_remove(tid)
            except Exception:
                pass
        self._debounce_ids.clear()

    def _debounce(self, key: str, delay_ms: int, fn: Callable[[], None]) -> None:
        if self._destroyed:
            return
        prev = self._debounce_ids.pop(key, 0)
        if prev:
            try:
                GLib.source_remove(prev)
            except Exception:
                pass
        if self.theme_engine.dry_run or os.environ.get("PROJECT_K_DRY_RUN") == "1":
            fn()
            return

        def _fire() -> bool:
            self._debounce_ids.pop(key, None)
            if not self._destroyed:
                fn()
            return False

        self._debounce_ids[key] = GLib.timeout_add(delay_ms, _fire)

    def _run_bg(self, fn: Callable[[], Any], on_ui: Optional[Callable[[Any], None]] = None) -> None:
        if self.theme_engine.dry_run or os.environ.get("PROJECT_K_DRY_RUN") == "1":
            res = fn()
            if on_ui is not None and not self._destroyed:
                on_ui(res)
            return

        def _worker() -> None:
            with self._apply_lock:
                res = fn()
            if on_ui is not None and not self._destroyed:
                def _apply() -> bool:
                    if not self._destroyed:
                        on_ui(res)
                    return False

                GLib.idle_add(_apply)

        threading.Thread(target=_worker, daemon=True).start()

    def _inject_settings_css(self) -> None:
        prov = Gtk.CssProvider()
        prov.load_from_data(
            b"""
            .pk-set-sidebar {
                border-right: 1px solid rgba(255, 255, 255, 0.08);
                padding: 10px 8px;
                background-color: rgba(255, 255, 255, 0.02);
            }
            .pk-set-card {
                border: 1px solid rgba(255, 255, 255, 0.10);
                background-color: rgba(255, 255, 255, 0.035);
                padding: 14px;
                border-radius: 10px;
            }
            .pk-set-h1 {
                font-size: 12.5px;
                font-weight: bold;
                letter-spacing: 0.9px;
            }
            button.pk-nav-btn {
                background-image: none;
                background-color: transparent;
                border: 1px solid transparent;
                border-radius: 7px;
                padding: 7px 10px;
                font-size: 11px;
                letter-spacing: 0.4px;
                color: #a1a1aa;
            }
            button.pk-nav-btn:hover {
                background-color: rgba(255, 255, 255, 0.06);
                color: #f4f4f5;
            }
            button.pk-nav-btn:focus {
                border-color: rgba(255, 255, 255, 0.52);
                background-color: rgba(255, 255, 255, 0.10);
                color: #ffffff;
            }
            button.pk-nav-active {
                background-color: rgba(255, 255, 255, 0.11);
                border-color: rgba(255, 255, 255, 0.24);
                color: #ffffff;
                font-weight: bold;
            }
            .pk-wall-drop-hover {
                border: 2px solid #ffffff;
                background-color: rgba(255, 255, 255, 0.14);
                box-shadow: 0 0 12px rgba(255, 255, 255, 0.35);
            }
            .pk-wall-folder-bar {
                background-color: rgba(8, 8, 12, 0.80);
                border-top: 1px solid rgba(255, 255, 255, 0.12);
                padding: 2px 6px;
                font-size: 10px;
                font-weight: bold;
                color: #f4f4f5;
            }
            .pk-wall-drawer {
                border: 1px solid rgba(255, 255, 255, 0.12);
                background-color: rgba(12, 12, 16, 0.56);
                border-radius: 8px;
                padding: 10px;
            }
            .pk-wall-ws-badge {
                background-color: rgba(8, 8, 12, 0.86);
                border: 1px solid rgba(255, 255, 255, 0.22);
                border-radius: 5px;
                padding: 1px 5px;
                font-size: 9.5px;
                font-weight: bold;
                color: #ffffff;
            }
            list, list row, list row:hover, list row:selected,
            flowbox, flowboxchild, flowboxchild:hover, flowboxchild:selected {
                background-image: none;
                background-color: transparent;
                border: none;
                box-shadow: none;
                padding: 0px;
            }
            dialog.pk-root, dialog.pk-root > box {
                background-image: none;
                background-color: #0b0c10;
                color: #f4f4f5;
            }
            .pk-app-row {
                border: 1px solid rgba(255, 255, 255, 0.10);
                background-color: rgba(16, 17, 22, 0.72);
                border-radius: 8px;
                padding: 7px 10px;
            }
            .pk-app-row:hover {
                border-color: rgba(255, 255, 255, 0.22);
                background-color: rgba(24, 26, 34, 0.84);
            }
            .pk-src-badge {
                border-radius: 4px;
                padding: 1px 6px;
                font-size: 9px;
                font-weight: bold;
                letter-spacing: 0.4px;
                border: 1px solid rgba(255, 255, 255, 0.20);
                background-color: rgba(255, 255, 255, 0.08);
                color: #e4e4e7;
            }
            .pk-src-pacman {
                background-color: rgba(56, 189, 248, 0.16);
                border-color: rgba(56, 189, 248, 0.45);
                color: #bae6fd;
            }
            .pk-src-aur {
                background-color: rgba(168, 85, 247, 0.18);
                border-color: rgba(168, 85, 247, 0.48);
                color: #e9d5ff;
            }
            .pk-src-flatpak {
                background-color: rgba(34, 197, 94, 0.16);
                border-color: rgba(34, 197, 94, 0.42);
                color: #bbf7d0;
            }
            .pk-src-snap {
                background-color: rgba(251, 146, 60, 0.16);
                border-color: rgba(251, 146, 60, 0.45);
                color: #fed7aa;
            }
            .pk-src-appimage {
                background-color: rgba(234, 179, 8, 0.16);
                border-color: rgba(234, 179, 8, 0.45);
                color: #fef08a;
            }
            .pk-src-manual {
                background-color: rgba(244, 114, 182, 0.16);
                border-color: rgba(244, 114, 182, 0.42);
                color: #fbcfe8;
            }
            .pk-src-steam {
                background-color: rgba(96, 165, 250, 0.16);
                border-color: rgba(96, 165, 250, 0.45);
                color: #bfdbfe;
            }
            .pk-src-projectk {
                background-color: rgba(255, 255, 255, 0.12);
                border-color: rgba(255, 255, 255, 0.34);
                color: #f4f4f5;
            }
            .pk-src-orphan {
                background-color: rgba(248, 113, 113, 0.16);
                border-color: rgba(248, 113, 113, 0.48);
                color: #fecaca;
            }
            button.pk-btn-danger {
                background-image: none;
                background-color: rgba(239, 68, 68, 0.16);
                border: 1px solid rgba(239, 68, 68, 0.48);
                border-radius: 6px;
                padding: 4px 10px;
                font-size: 10.5px;
                font-weight: bold;
                color: #fecaca;
            }
            button.pk-btn-danger:hover {
                background-color: rgba(239, 68, 68, 0.30);
                border-color: rgba(248, 113, 113, 0.85);
                color: #ffffff;
            }
            .pk-dev-usbstorage {
                background-color: rgba(234, 179, 8, 0.18);
                border-color: rgba(234, 179, 8, 0.50);
                color: #fef08a;
            }
            .pk-dev-disk {
                background-color: rgba(148, 163, 184, 0.14);
                border-color: rgba(148, 163, 184, 0.38);
                color: #e2e8f0;
            }
            .pk-dev-input {
                background-color: rgba(56, 189, 248, 0.15);
                border-color: rgba(56, 189, 248, 0.42);
                color: #bae6fd;
            }
            .pk-dev-audio {
                background-color: rgba(168, 85, 247, 0.16);
                border-color: rgba(168, 85, 247, 0.45);
                color: #e9d5ff;
            }
            .pk-dev-camera {
                background-color: rgba(244, 114, 182, 0.16);
                border-color: rgba(244, 114, 182, 0.45);
                color: #fbcfe8;
            }
            .pk-dev-display {
                background-color: rgba(96, 165, 250, 0.16);
                border-color: rgba(96, 165, 250, 0.42);
                color: #bfdbfe;
            }
            .pk-dev-network {
                background-color: rgba(34, 197, 94, 0.15);
                border-color: rgba(34, 197, 94, 0.42);
                color: #bbf7d0;
            }
            .pk-dev-bluetooth {
                background-color: rgba(59, 130, 246, 0.18);
                border-color: rgba(59, 130, 246, 0.45);
                color: #dbeafe;
            }
            .pk-dev-power {
                background-color: rgba(251, 146, 60, 0.15);
                border-color: rgba(251, 146, 60, 0.42);
                color: #fed7aa;
            }
            .pk-dev-usb {
                background-color: rgba(45, 212, 191, 0.16);
                border-color: rgba(45, 212, 191, 0.44);
                color: #99f6e4;
            }
            .pk-dev-ok {
                background-color: rgba(34, 197, 94, 0.15);
                border-color: rgba(34, 197, 94, 0.42);
                color: #bbf7d0;
            }
            .pk-dev-warn {
                background-color: rgba(251, 146, 60, 0.18);
                border-color: rgba(251, 146, 60, 0.48);
                color: #fed7aa;
            }
            """
        )
        scr = Gdk.Screen.get_default()
        if scr is not None:
            Gtk.StyleContext.add_provider_for_screen(scr, prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 2)

    def _build_ui(self) -> None:
        main = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        self.body_box.pack_start(main, True, True, 0)

        # ── Colonne Catégories (Gauche) ─────────────────────────────────
        side_sc = Gtk.ScrolledWindow()
        side_sc.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        side_sc.set_size_request(165, -1)
        side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        side.get_style_context().add_class("pk-set-sidebar")
        side_sc.add(side)
        main.pack_start(side_sc, False, False, 0)

        self.stack = Gtk.Stack()
        self.stack.set_vhomogeneous(False)
        self.stack.set_transition_type(Gtk.StackTransitionType.NONE)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.add(self.stack)
        self.main_scroll = scroll
        main.pack_start(scroll, True, True, 0)

        self._nav_btns: Dict[str, Gtk.Button] = {}
        pages = [
            ("network", "◎ Wi-Fi & Réseau", self._build_network_page()),
            ("bluetooth", "◇ Bluetooth", self._build_bluetooth_page()),
            ("displays", "◈ Écrans & Partage", self._build_displays_page()),
            ("sound", "♪ Son", self._build_sound_page()),
            ("power", "⚡ Énergie", self._build_power_page()),
            ("mouse", "▸ Souris & Pavé", self._build_mouse_page()),
            ("keyboard", "⌨ Clavier & Racc.", self._build_keyboard_page()),
            ("appearance", "◆ Apparence", self._build_appearance_page()),
            ("apps", "□ Applications", self._build_apps_page()),
            ("devices", "◉ Périphériques", self._build_devices_page()),
            ("system", "❖ Système & MÀJ", self._build_system_page()),
        ]
        for pid, label, widget in pages:
            widget.show_all()
            self.stack.add_named(widget, pid)
            b = Gtk.Button(label=label)
            b.get_style_context().add_class("pk-nav-btn")
            for c in b.get_children():
                if isinstance(c, Gtk.Label):
                    c.set_xalign(0.0)
            b.connect("clicked", lambda *_, p=pid: self._select_page(p))
            self._nav_btns[pid] = b
            side.pack_start(b, False, False, 0)

        self._select_page(self._initial_page)

    def _should_refresh(self, pid: str, force: bool = False, min_interval_s: float = 2.5) -> bool:
        now = time.monotonic()
        if not force and (now - self._last_refresh_ts.get(pid, -999.0)) < min_interval_s:
            return False
        self._last_refresh_ts[pid] = now
        return True

    def _select_page(self, pid: str) -> None:
        self.stack.set_visible_child_name(pid)
        for k, b in self._nav_btns.items():
            ctx = b.get_style_context()
            if k == pid:
                ctx.add_class("pk-nav-active")
            else:
                ctx.remove_class("pk-nav-active")
        if os.environ.get("PROJECT_K_DRY_RUN") != "1":
            if pid == "network":
                self._refresh_wifi_async(force=False)
            elif pid == "bluetooth":
                self._refresh_bt_async(force=False)
            elif pid == "displays":
                self._refresh_displays_async(force=False)
            elif pid == "sound":
                self._refresh_sound_async(force=False)
            elif pid == "power":
                self._refresh_power_async(force=False)
            elif pid == "apps":
                self._refresh_apps_async(force=False)
            elif pid == "devices":
                self._refresh_devices_async(force=False)
            elif pid == "system":
                self._refresh_system_async(force=False)

    def _make_card(self, title: str) -> Gtk.Box:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        card.get_style_context().add_class("pk-set-card")
        lbl = Gtk.Label(label=title, xalign=0)
        lbl.get_style_context().add_class("pk-set-h1")
        lbl.get_style_context().add_class("pk-accent")
        card.pack_start(lbl, False, False, 0)
        return card

    # ── 1. WI-FI & RÉSEAU ───────────────────────────────────────────────
    def _build_network_page(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        page.set_border_width(14)

        c_ctrl = self._make_card("CONTRÔLE WI-FI & PARTAGE DE CONNEXION")
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.btn_wf_toggle = Gtk.Button(label="Wi-Fi : ...")
        self.btn_wf_toggle.get_style_context().add_class("pk-tag")
        self.btn_wf_toggle.connect(
            "clicked",
            lambda *_: self._run_bg(toggle_wifi, lambda _r: self._refresh_wifi_async(force=True)),
        )
        row.pack_start(self.btn_wf_toggle, False, False, 0)

        self.btn_hot_toggle = Gtk.Button(label="Partage Wi-Fi (Hotspot)")
        self.btn_hot_toggle.get_style_context().add_class("pk-tag")
        self.btn_hot_toggle.connect(
            "clicked",
            lambda *_: self._run_bg(
                lambda: toggle_hotspot()[1],
                lambda msg: (self.lbl_status.set_text(msg), self._refresh_wifi_async(force=True)),
            ),
        )
        row.pack_start(self.btn_hot_toggle, False, False, 0)

        b_scan = Gtk.Button(label="↻ Scanner")
        b_scan.get_style_context().add_class("pk-tag-active")
        b_scan.connect("clicked", lambda *_: self._refresh_wifi_async(force=True))
        row.pack_end(b_scan, False, False, 0)
        c_ctrl.pack_start(row, False, False, 0)
        page.pack_start(c_ctrl, False, False, 0)

        c_list = self._make_card("RÉSEAUX WI-FI DISPONIBLES")
        self.wf_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        c_list.pack_start(self.wf_list_box, False, False, 0)
        page.pack_start(c_list, False, False, 0)
        return page

    def _refresh_wifi_async(self, force: bool = True) -> None:
        if not self._should_refresh("network", force=force):
            return
        self.lbl_status.set_text("scan Wi-Fi...")

        def _w() -> None:
            st = get_wifi_state()
            nets = list_wifi_networks()

            def _apply() -> bool:
                if self._destroyed:
                    return False
                self.btn_wf_toggle.set_label(f"Wi-Fi : {'ON' if st['enabled'] else 'OFF'} ({st['label']})")
                for ch in self.wf_list_box.get_children():
                    self.wf_list_box.remove(ch)
                if not nets:
                    l = Gtk.Label(label="Aucun réseau Wi-Fi listé (ou Ethernet actif).", xalign=0)
                    l.get_style_context().add_class("pk-muted")
                    self.wf_list_box.pack_start(l, False, False, 0)
                for n in nets[:12]:
                    tag = "✓ CONNECTÉ · " if n["active"] else ""
                    b = Gtk.Button(label=f"{tag}{n['ssid']}   ({n['signal']}% · {n['security']})")
                    b.get_style_context().add_class("pk-tag-active" if n["active"] else "pk-tag")
                    for ch in b.get_children():
                        if isinstance(ch, Gtk.Label):
                            ch.set_xalign(0.0)
                    b.connect("clicked", lambda *_, s=n["ssid"], sec=n["security"]: self._prompt_wifi(s, sec))
                    self.wf_list_box.pack_start(b, False, False, 0)
                self.wf_list_box.show_all()
                self.lbl_status.set_text(f"Wi-Fi : {st['label']}")
                return False

            GLib.idle_add(_apply)

        threading.Thread(target=_w, daemon=True).start()

    def _prompt_wifi(self, ssid: str, security: str) -> None:
        pw = ""
        if security != "OPEN":
            dlg = Gtk.Dialog(title="Wi-Fi", transient_for=self, modal=True)
            area = dlg.get_content_area()
            area.set_spacing(8)
            area.set_border_width(14)
            lbl = Gtk.Label(label=f"Mot de passe pour « {ssid} » :", xalign=0)
            entry = Gtk.Entry()
            entry.set_visibility(False)
            entry.get_style_context().add_class("pk-minimal-entry")
            entry.connect("activate", lambda *_: dlg.response(Gtk.ResponseType.OK))
            area.pack_start(lbl, False, False, 0)
            area.pack_start(entry, False, False, 0)
            dlg.add_button("Annuler", Gtk.ResponseType.CANCEL)
            dlg.add_button("Connecter", Gtk.ResponseType.OK)
            dlg.show_all()
            resp = dlg.run()
            pw = entry.get_text()
            dlg.destroy()
            if resp != Gtk.ResponseType.OK:
                return
        self.lbl_status.set_text(f"connexion à {ssid}...")
        self._run_bg(
            lambda: connect_wifi(ssid, pw)[1],
            lambda m: (self.lbl_status.set_text(m), self._refresh_wifi_async(force=True)),
        )

    # ── 2. BLUETOOTH ────────────────────────────────────────────────────
    def _build_bluetooth_page(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        page.set_border_width(14)

        c_ctrl = self._make_card("CONTRÔLEUR BLUETOOTH")
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.btn_bt_toggle = Gtk.Button(label="Bluetooth : ...")
        self.btn_bt_toggle.get_style_context().add_class("pk-tag")
        self.btn_bt_toggle.connect(
            "clicked",
            lambda *_: self._run_bg(toggle_bluetooth, lambda _r: self._refresh_bt_async(force=True)),
        )
        row.pack_start(self.btn_bt_toggle, False, False, 0)

        b_scan = Gtk.Button(label="↻ Découvrir appareils (4s)")
        b_scan.get_style_context().add_class("pk-tag-active")
        b_scan.connect("clicked", lambda *_: self._scan_bt_async())
        row.pack_end(b_scan, False, False, 0)
        c_ctrl.pack_start(row, False, False, 0)
        page.pack_start(c_ctrl, False, False, 0)

        c_devs = self._make_card("APPAREILS BLUETOOTH")
        self.bt_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        c_devs.pack_start(self.bt_list_box, False, False, 0)
        page.pack_start(c_devs, False, False, 0)
        return page

    def _scan_bt_async(self) -> None:
        self.lbl_status.set_text("scan Bluetooth (4s)...")
        threading.Thread(
            target=lambda: (scan_bluetooth(3), GLib.idle_add(lambda: (self._refresh_bt_async(force=True), False)[1])),
            daemon=True,
        ).start()

    def _refresh_bt_async(self, force: bool = True) -> None:
        if not self._should_refresh("bluetooth", force=force):
            return

        def _w() -> None:
            st = get_bluetooth_state()
            devs = list_bluetooth_devices()

            def _apply() -> bool:
                if self._destroyed:
                    return False
                self.btn_bt_toggle.set_label(f"Bluetooth : {st['label']}")
                for ch in self.bt_list_box.get_children():
                    self.bt_list_box.remove(ch)
                if not devs:
                    l = Gtk.Label(label="Aucun appareil Bluetooth détecté.", xalign=0)
                    l.get_style_context().add_class("pk-muted")
                    self.bt_list_box.pack_start(l, False, False, 0)
                for d in devs:
                    state_lbl = "✓ Connecté" if d["connected"] else ("Appairé" if d["paired"] else "Découvert")
                    b = Gtk.Button(label=f"{d['name']}  [{state_lbl}]  ({d['mac']})")
                    b.get_style_context().add_class("pk-tag-active" if d["connected"] else "pk-tag")
                    for ch in b.get_children():
                        if isinstance(ch, Gtk.Label):
                            ch.set_xalign(0.0)
                    b.connect("clicked", lambda *_, mac=d["mac"], con=d["connected"]: self._toggle_bt_dev(mac, con))
                    self.bt_list_box.pack_start(b, False, False, 0)
                self.bt_list_box.show_all()
                return False

            GLib.idle_add(_apply)

        threading.Thread(target=_w, daemon=True).start()

    def _toggle_bt_dev(self, mac: str, connected: bool) -> None:
        self.lbl_status.set_text("Bluetooth...")
        self._run_bg(
            lambda: toggle_bluetooth_device(mac, connected)[1],
            lambda m: (self.lbl_status.set_text(m), self._refresh_bt_async(force=True)),
        )

    # ── 3. ÉCRANS MULTI-MONITEURS, CLONAGE & PARTAGE D'ÉCRAN ────────────
    def _build_displays_page(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        page.set_border_width(14)

        cfg = get_display_config()
        c_layout = self._make_card("MULTI-ÉCRANS : ÉTENDRE OU CLONER (MIRROR)")

        self.lbl_mons = Gtk.Label(label="Écrans détectés : ...", xalign=0)
        self.lbl_mons.set_line_wrap(True)
        self.lbl_mons.get_style_context().add_class("pk-muted")
        c_layout.pack_start(self.lbl_mons, False, False, 0)

        sel_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        sel_row.pack_start(Gtk.Label(label="Principal :"), False, False, 0)
        self.combo_prim = Gtk.ComboBoxText()
        sel_row.pack_start(self.combo_prim, True, True, 0)
        sel_row.pack_start(Gtk.Label(label="Externe :"), False, False, 0)
        self.combo_sec = Gtk.ComboBoxText()
        sel_row.pack_start(self.combo_sec, True, True, 0)
        b_det = Gtk.Button(label="↻ Détecter")
        b_det.get_style_context().add_class("pk-tag")
        b_det.connect("clicked", lambda *_: self._refresh_displays_async(force=True))
        sel_row.pack_end(b_det, False, False, 0)
        c_layout.pack_start(sel_row, False, False, 0)

        self._disp_mode = str(cfg.get("layout_mode", "extend-right"))
        self._disp_mode_btns: Dict[str, Gtk.Button] = {}
        modes_grid = Gtk.Grid()
        modes_grid.set_column_spacing(6)
        modes_grid.set_row_spacing(6)
        modes_grid.set_column_homogeneous(True)
        for idx, (mid, mlbl) in enumerate(
            (
                ("extend-right", "▭ ▭ Étendre droite"),
                ("extend-left", "▭ ▭ Étendre gauche"),
                ("extend-above", "▯ Étendre haut"),
                ("mirror", "❐ Cloner / Miroir"),
                ("primary-only", "▣ Principal seul"),
                ("secondary-only", "▢ Externe seul"),
            )
        ):
            bm = Gtk.Button(label=mlbl)
            bm.get_style_context().add_class("pk-tag-active" if mid == self._disp_mode else "pk-tag")
            bm.connect("clicked", lambda *_, m=mid: self._select_display_mode(m))
            self._disp_mode_btns[mid] = bm
            modes_grid.attach(bm, idx % 3, idx // 3, 1, 1)
        c_layout.pack_start(modes_grid, False, False, 0)

        opt_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        opt_row.pack_start(Gtk.Label(label="Résol :"), False, False, 0)
        self.combo_res = Gtk.ComboBoxText()
        for r_val in ("preferred", "1920x1080@60", "1920x1080@144", "2560x1440@60", "3840x2160@60", "1366x768@60"):
            self.combo_res.append(r_val, r_val)
        self.combo_res.set_active_id(str(cfg.get("resolution", "preferred")))
        if self.combo_res.get_active_id() is None:
            self.combo_res.set_active(0)
        opt_row.pack_start(self.combo_res, True, True, 0)

        opt_row.pack_start(Gtk.Label(label="Échelle :"), False, False, 0)
        self.combo_scale = Gtk.ComboBoxText()
        for s_val, s_lbl in (("1.0", "100%"), ("1.25", "125%"), ("1.5", "150%"), ("2.0", "200%")):
            self.combo_scale.append(s_val, s_lbl)
        self.combo_scale.set_active_id(str(cfg.get("scale", 1.0)))
        if self.combo_scale.get_active_id() is None:
            self.combo_scale.set_active(0)
        opt_row.pack_start(self.combo_scale, False, False, 0)

        opt_row.pack_start(Gtk.Label(label="Rot :"), False, False, 0)
        self.combo_rot = Gtk.ComboBoxText()
        for t_id, t_lbl in (("0", "0°"), ("1", "90°"), ("2", "180°"), ("3", "270°")):
            self.combo_rot.append(t_id, t_lbl)
        self.combo_rot.set_active_id(str(cfg.get("transform", 0)))
        if self.combo_rot.get_active_id() is None:
            self.combo_rot.set_active(0)
        opt_row.pack_start(self.combo_rot, False, False, 0)
        c_layout.pack_start(opt_row, False, False, 0)

        apply_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        b_apply_disp = Gtk.Button(label="✓ Appliquer la configuration multi-écrans")
        b_apply_disp.get_style_context().add_class("pk-tag-active")
        b_apply_disp.connect("clicked", lambda *_: self._apply_displays())
        apply_row.pack_end(b_apply_disp, False, False, 0)
        c_layout.pack_start(apply_row, False, False, 0)
        page.pack_start(c_layout, False, False, 0)

        c_extra = self._make_card("LUMINOSITÉ, FILTRE NUIT & PARTAGE D'ÉCRAN")
        bri_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.lbl_bri = Gtk.Label(label="Luminosité : ...", xalign=0)
        bri_row.pack_start(self.lbl_bri, False, False, 0)
        for lbl, delta in (("− 10%", -10), ("+ 10%", 10)):
            b = Gtk.Button(label=lbl)
            b.get_style_context().add_class("pk-tag")
            b.connect(
                "clicked",
                lambda *_, d=delta: self._run_bg(
                    lambda: (set_brightness(d), get_brightness())[1],
                    self._apply_bri_info,
                ),
            )
            bri_row.pack_start(b, False, False, 0)
        c_extra.pack_start(bri_row, False, False, 0)

        night_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        b_n_on = Gtk.Button(label="◐ Filtre nuit (4000K)")
        b_n_on.get_style_context().add_class("pk-tag")
        b_n_on.connect("clicked", lambda *_: self._toggle_night_light(True))
        b_n_off = Gtk.Button(label="Jour (Off)")
        b_n_off.get_style_context().add_class("pk-ghost")
        b_n_off.connect("clicked", lambda *_: self._toggle_night_light(False))
        night_row.pack_start(b_n_on, False, False, 0)
        night_row.pack_start(b_n_off, False, False, 0)
        c_extra.pack_start(night_row, False, False, 0)

        share_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        b_portal = Gtk.Button(label="↻ Réinitialiser le partage d'écran (Discord / Zen / OBS)")
        b_portal.get_style_context().add_class("pk-tag")
        b_portal.connect(
            "clicked",
            lambda *_: self._run_bg(
                lambda: restart_screenshare_portal()[1],
                lambda msg: self.lbl_status.set_text(msg),
            ),
        )
        share_row.pack_start(b_portal, False, False, 0)
        c_extra.pack_start(share_row, False, False, 0)
        page.pack_start(c_extra, False, False, 0)
        return page

    def _apply_bri_info(self, bri: Dict[str, Any]) -> None:
        self.lbl_bri.set_text(f"Luminosité : {bri['percent']}%" if bri.get("available") else "Luminosité : Contrôle direct")

    def _update_bri_lbl(self) -> None:
        self._run_bg(get_brightness, self._apply_bri_info)

    def _refresh_displays_ui(self) -> None:
        self._refresh_displays_async(force=True)

    def _refresh_displays_async(self, force: bool = True) -> None:
        if not self._should_refresh("displays", force=force):
            return

        def _w() -> None:
            mons = list_monitors()
            bri = get_brightness()

            def _apply() -> bool:
                if self._destroyed:
                    return False
                self._mon_list = mons
                desc = "   |   ".join(f"{m['name']} ({m['width']}x{m['height']}@{m['refresh']}Hz)" for m in mons)
                self.lbl_mons.set_text(f"Écrans détectés : {desc}")
                self.combo_prim.remove_all()
                self.combo_sec.remove_all()
                self.combo_sec.append("", "(Aucun)")
                for m in mons:
                    nm = m["name"]
                    self.combo_prim.append(nm, f"{nm} ({m['width']}x{m['height']})")
                    self.combo_sec.append(nm, f"{nm} ({m['width']}x{m['height']})")
                self.combo_prim.set_active(0)
                self.combo_sec.set_active(2 if len(mons) > 1 else 0)
                if len(mons) > 1:
                    self.combo_sec.set_active_id(mons[1]["name"])
                self._apply_bri_info(bri)
                return False

            GLib.idle_add(_apply)

        threading.Thread(target=_w, daemon=True).start()

    def _select_display_mode(self, mid: str) -> None:
        self._disp_mode = mid
        for k, b in self._disp_mode_btns.items():
            ctx = b.get_style_context()
            ctx.remove_class("pk-tag-active")
            ctx.remove_class("pk-tag")
            ctx.add_class("pk-tag-active" if k == mid else "pk-tag")

    def _apply_displays(self) -> None:
        prim = self.combo_prim.get_active_id() or (self._mon_list[0]["name"] if self._mon_list else "eDP-1")
        sec = self.combo_sec.get_active_id() or ""
        res = self.combo_res.get_active_id() or "preferred"
        scale = float(self.combo_scale.get_active_id() or "1.0")
        rot = int(self.combo_rot.get_active_id() or "0")
        mode = self._disp_mode
        self.lbl_status.set_text("application multi-écrans...")

        def _after(pair: Tuple[bool, str]) -> None:
            ok, msg = pair
            self.lbl_status.set_text(msg)
            if ok and os.environ.get("PROJECT_K_DRY_RUN") != "1":
                GLib.timeout_add(400, lambda: (self._refresh_displays_async(force=True), False)[1])

        self._run_bg(lambda: apply_display_config(mode, prim, sec, res, scale, rot), _after)

    # ── 4. SON (COMPLET COMME UBUNTU : SORTIE, BALANCE, OVERAMP, ENTRÉE)
    def _build_sound_page(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        page.set_border_width(14)

        aud_cfg = get_audio_settings()

        c_out = self._make_card("SORTIE AUDIO")
        out_dev_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        out_dev_row.pack_start(Gtk.Label(label="Périphérique :"), False, False, 0)
        self.combo_sink = Gtk.ComboBoxText()
        self.combo_sink.connect("changed", self._on_sink_changed)
        out_dev_row.pack_start(self.combo_sink, True, True, 0)
        b_test = Gtk.Button(label="• Test...")
        b_test.get_style_context().add_class("pk-tag")
        b_test.connect(
            "clicked",
            lambda *_: self._run_bg(lambda: test_audio_output()[1], lambda msg: self.lbl_status.set_text(msg)),
        )
        out_dev_row.pack_end(b_test, False, False, 0)
        c_out.pack_start(out_dev_row, False, False, 0)

        vol_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        vol_row.pack_start(Gtk.Label(label="Volume de sortie :"), False, False, 0)
        max_lim = 150 if aud_cfg["overamplification"] else 100
        _tc = self.theme_engine.get_active_theme()["colors"]
        _ac, _sc = _tc.get("accent", "#38bdf8"), _tc.get("accent_secondary", "#ff4b2b")
        self.scale_vol = SegmentedSlider(0, max_lim, 2, min(max_lim, 70), segments=20, accent_hex=_ac, secondary_hex=_sc, warn_above=100)
        self.scale_vol.connect_changed(self._on_vol_scale)
        vol_row.pack_start(self.scale_vol, True, True, 0)
        self.lbl_out_vol = Gtk.Label(label="...", xalign=1)
        self.lbl_out_vol.set_width_chars(6)
        vol_row.pack_start(self.lbl_out_vol, False, False, 0)
        b_mute = Gtk.Button(label="Muet")
        b_mute.get_style_context().add_class("pk-tag")
        b_mute.connect(
            "clicked",
            lambda *_: self._run_bg(toggle_mute, lambda _r: self._refresh_sound_async(force=True)),
        )
        vol_row.pack_end(b_mute, False, False, 0)
        c_out.pack_start(vol_row, False, False, 0)

        bal_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        bal_row.pack_start(Gtk.Label(label="Balance (G / D) :"), False, False, 0)
        self.scale_bal = SegmentedSlider(-1.0, 1.0, 0.1, aud_cfg["balance"], segments=15, accent_hex=_ac, secondary_hex=_sc)
        self.scale_bal.connect_changed(self._on_bal_scale)
        bal_row.pack_start(self.scale_bal, True, True, 0)
        b_bal_rst = Gtk.Button(label="Centrer")
        b_bal_rst.get_style_context().add_class("pk-ghost")
        b_bal_rst.connect("clicked", lambda *_: self.scale_bal.set_value(0.0, emit=True))
        bal_row.pack_end(b_bal_rst, False, False, 0)
        c_out.pack_start(bal_row, False, False, 0)

        amp_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        lbl_amp = Gtk.Label(label="Overamplification (autoriser le volume jusqu'à 150%)", xalign=0)
        lbl_amp.set_line_wrap(True)
        lbl_amp.get_style_context().add_class("pk-muted")
        amp_row.pack_start(lbl_amp, True, True, 0)
        self.sw_overamp = CyberSwitch(active=bool(aud_cfg["overamplification"]), accent_hex=_ac, secondary_hex=_sc)
        self.sw_overamp.connect_toggled(lambda sw, _st: self._on_overamp_toggled(sw, None))
        amp_row.pack_end(self.sw_overamp, False, False, 0)
        c_out.pack_start(amp_row, False, False, 0)
        page.pack_start(c_out, False, False, 0)

        c_in = self._make_card("ENTRÉE MICROPHONE")
        in_dev_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        in_dev_row.pack_start(Gtk.Label(label="Périphérique :"), False, False, 0)
        self.combo_source = Gtk.ComboBoxText()
        self.combo_source.connect("changed", self._on_source_changed)
        in_dev_row.pack_start(self.combo_source, True, True, 0)
        c_in.pack_start(in_dev_row, False, False, 0)

        mic_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        mic_row.pack_start(Gtk.Label(label="Volume d'entrée :"), False, False, 0)
        self.scale_mic = SegmentedSlider(0, 150, 2, 50, segments=20, accent_hex=_ac, secondary_hex=_sc, warn_above=100)
        self.scale_mic.connect_changed(self._on_mic_scale)
        mic_row.pack_start(self.scale_mic, True, True, 0)
        self.lbl_mic_vol = Gtk.Label(label="...", xalign=1)
        self.lbl_mic_vol.set_width_chars(6)
        mic_row.pack_start(self.lbl_mic_vol, False, False, 0)
        b_mic_mute = Gtk.Button(label="Muet micro")
        b_mic_mute.get_style_context().add_class("pk-tag")
        b_mic_mute.connect(
            "clicked",
            lambda *_: self._run_bg(toggle_mic_mute, lambda _r: self._refresh_sound_async(force=True)),
        )
        mic_row.pack_end(b_mic_mute, False, False, 0)
        c_in.pack_start(mic_row, False, False, 0)
        page.pack_start(c_in, False, False, 0)

        c_apps = self._make_card("NIVEAUX PAR APPLICATION & NOTIFICATIONS")
        dnd_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        dnd_row.pack_start(Gtk.Label(label="Ne pas déranger (couper les popups notifications) :", xalign=0), True, True, 0)
        self.sw_dnd = CyberSwitch(active=False, accent_hex=_ac, secondary_hex=_sc)
        self.sw_dnd.connect_toggled(self._on_dnd_toggled)
        dnd_row.pack_end(self.sw_dnd, False, False, 0)
        c_apps.pack_start(dnd_row, False, False, 0)

        self.streams_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        c_apps.pack_start(self.streams_box, False, False, 0)
        page.pack_start(c_apps, False, False, 0)
        return page

    def _on_dnd_toggled(self, *_args: Any) -> None:
        if self._audio_lock:
            return
        self._run_bg(toggle_dnd, lambda _r: self.lbl_status.set_text("DND modifié"))

    def _on_bal_scale(self, s: Any) -> None:
        if self._audio_lock:
            return
        val = float(s.get_value())
        self.lbl_status.set_text(f"balance : {val:+.1f}")
        self._debounce("aud_bal", 60, lambda v=val: self._run_bg(lambda: set_audio_balance(v)))

    def _on_overamp_toggled(self, sw: Any, _pspec: Any) -> None:
        on = bool(sw.get_active())
        max_lim = 150 if on else 100
        self.scale_vol.set_range(0, max_lim)
        if not on and self.scale_vol.get_value() > 100:
            self.scale_vol.set_value(100)
        self.lbl_status.set_text(f"Overamplification : {'150%' if on else '100%'}")
        self._run_bg(lambda: save_audio_settings(overamplification=on))

    def _on_vol_scale(self, scale: Any) -> None:
        if self._audio_lock:
            return
        v = int(round(scale.get_value()))
        max_lim = 150 if self.sw_overamp.get_active() else 100
        self.lbl_out_vol.set_text(f"{v}%")
        self._debounce("aud_vol", 60, lambda val=v, mx=max_lim: self._run_bg(lambda: set_volume(val, relative=False, max_pct=mx)))

    def _on_mic_scale(self, scale: Any) -> None:
        if self._audio_lock:
            return
        v = int(round(scale.get_value()))
        self.lbl_mic_vol.set_text(f"{v}%")
        self._debounce("aud_mic", 60, lambda val=v: self._run_bg(lambda: set_mic_volume(val)))

    def _on_sink_changed(self, combo: Gtk.ComboBoxText) -> None:
        if self._audio_lock:
            return
        sid = combo.get_active_id()
        if sid:
            self._run_bg(lambda s=sid: set_default_audio_sink(s)[1], lambda msg: self.lbl_status.set_text(msg))

    def _on_source_changed(self, combo: Gtk.ComboBoxText) -> None:
        if self._audio_lock:
            return
        sid = combo.get_active_id()
        if sid:
            self._run_bg(lambda s=sid: set_default_audio_source(s)[1], lambda msg: self.lbl_status.set_text(msg))

    def _refresh_sound_async(self, force: bool = True) -> None:
        if not self._should_refresh("sound", force=force):
            return

        def _w() -> None:
            sinks = list_audio_sinks()
            sources = list_audio_sources()
            streams = list_audio_streams()
            vol = get_volume()
            mic = get_mic_volume()
            dnd = get_dnd_state()

            def _apply() -> bool:
                if self._destroyed:
                    return False
                self._audio_lock = True
                try:
                    self.combo_sink.remove_all()
                    for sk in sinks:
                        self.combo_sink.append(sk["id"], sk["label"])
                        if sk["active"]:
                            self.combo_sink.set_active_id(sk["id"])
                    self.combo_source.remove_all()
                    for sr in sources:
                        self.combo_source.append(sr["id"], sr["label"])
                        if sr["active"]:
                            self.combo_source.set_active_id(sr["id"])
                    max_lim = 150 if self.sw_overamp.get_active() else 100
                    self.scale_vol.set_value(min(max_lim, vol["percent"]), emit=False)
                    self.scale_mic.set_value(min(150, mic["percent"]), emit=False)
                    self.sw_dnd.set_active(bool(dnd), emit=False)
                    self.lbl_out_vol.set_text(vol["label"])
                    self.lbl_mic_vol.set_text(mic["label"])
                    for ch in self.streams_box.get_children():
                        self.streams_box.remove(ch)
                    if not streams:
                        l = Gtk.Label(label="Aucune application audio en lecture actuellement.", xalign=0)
                        l.get_style_context().add_class("pk-muted")
                        self.streams_box.pack_start(l, False, False, 0)
                    _tc = self.theme_engine.get_active_theme()["colors"]
                    for st in streams:
                        r = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                        r.pack_start(Gtk.Label(label=st["name"], xalign=0), False, False, 0)
                        sc = SegmentedSlider(
                            0, 150, 2, st["volume"], segments=16,
                            accent_hex=_tc.get("accent", "#38bdf8"),
                            secondary_hex=_tc.get("accent_secondary", "#ff4b2b"),
                            warn_above=100,
                        )
                        sc.connect_changed(
                            lambda w, i=st["id"]: self._debounce(
                                f"stream_{i}",
                                60,
                                lambda sid=i, val=int(round(w.get_value())): self._run_bg(lambda: set_stream_volume(sid, val)),
                            )
                        )
                        r.pack_start(sc, True, True, 0)
                        self.streams_box.pack_start(r, False, False, 0)
                    self.streams_box.show_all()
                finally:
                    self._audio_lock = False
                return False

            GLib.idle_add(_apply)

        threading.Thread(target=_w, daemon=True).start()

    # ── 5. ÉNERGIE & VEILLE ─────────────────────────────────────────────
    def _build_power_page(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        page.set_border_width(14)

        c_bat = self._make_card("ALIMENTATION & PROFIL D'ÉNERGIE")
        self.lbl_bat_ram = Gtk.Label(label="Batterie : ...   |   RAM utilisée : ...", xalign=0)
        c_bat.pack_start(self.lbl_bat_ram, False, False, 0)

        row_p = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._pow_btns: Dict[str, Gtk.Button] = {}
        for pid, plbl in (("power-saver", "◇ Économie"), ("balanced", "≡ Équilibré"), ("performance", "⚡ Performance MAX")):
            b = Gtk.Button(label=plbl)
            b.get_style_context().add_class("pk-tag-active" if pid == "balanced" else "pk-tag")
            b.connect("clicked", lambda *_, p=pid: self._select_power_profile(p))
            self._pow_btns[pid] = b
            row_p.pack_start(b, True, True, 0)
        c_bat.pack_start(row_p, False, False, 0)

        self._pow_descs = {
            "power-saver": "ÉCO : bride le CPU, coupe animations/blur/fond animé et passe en veille après 2 min.",
            "balanced": "ÉQUILIBRÉ : bureau complet normal avec animations, fond choisi et veille 10 min.",
            "performance": "FULL PERF : coupe tous les démons de fond (avatar, fond animé, effets) pour dédier 100 % au jeu / apps actives.",
        }
        self.lbl_pow_desc = Gtk.Label(label=self._pow_descs["balanced"], xalign=0)
        self.lbl_pow_desc.set_line_wrap(True)
        self.lbl_pow_desc.get_style_context().add_class("pk-muted")
        c_bat.pack_start(self.lbl_pow_desc, False, False, 0)
        page.pack_start(c_bat, False, False, 0)

        c_idle = self._make_card("DÉLAI AVANT VERROUILLAGE & VEILLE ÉCRAN")
        row_i = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._idle_btns: Dict[int, Gtk.Button] = {}
        for mins, lbl in ((2, "2 min"), (5, "5 min"), (10, "10 min"), (15, "15 min"), (30, "30 min"), (0, "Jamais")):
            b = Gtk.Button(label=lbl)
            b.get_style_context().add_class("pk-tag-active" if mins == 10 else "pk-tag")
            b.connect("clicked", lambda *_, m=mins: self._select_idle(m))
            self._idle_btns[mins] = b
            row_i.pack_start(b, True, True, 0)
        c_idle.pack_start(row_i, False, False, 0)
        page.pack_start(c_idle, False, False, 0)
        return page

    def _refresh_power_async(self, force: bool = True) -> None:
        if not self._should_refresh("power", force=force):
            return

        def _w() -> None:
            bat = get_battery()
            ram = get_ram_percent()
            prof = get_power_profile()
            idle_m = get_idle_timeout()

            def _apply() -> bool:
                if self._destroyed:
                    return False
                self.lbl_bat_ram.set_text(f"Batterie : {bat['percent']}% ({bat['status']})   |   RAM utilisée : {ram}%")
                act_p = prof.get("active", "balanced")
                self.lbl_pow_desc.set_text(self._pow_descs.get(act_p, self._pow_descs["balanced"]))
                for k, b in self._pow_btns.items():
                    ctx = b.get_style_context()
                    ctx.remove_class("pk-tag-active")
                    ctx.remove_class("pk-tag")
                    ctx.add_class("pk-tag-active" if k == act_p else "pk-tag")
                for k, b in self._idle_btns.items():
                    ctx = b.get_style_context()
                    ctx.remove_class("pk-tag-active")
                    ctx.remove_class("pk-tag")
                    ctx.add_class("pk-tag-active" if k == idle_m else "pk-tag")
                return False

            GLib.idle_add(_apply)

        threading.Thread(target=_w, daemon=True).start()

    def _select_power_profile(self, pid: str) -> None:
        for k, b in self._pow_btns.items():
            ctx = b.get_style_context()
            ctx.remove_class("pk-tag-active")
            ctx.remove_class("pk-tag")
            ctx.add_class("pk-tag-active" if k == pid else "pk-tag")
        if hasattr(self, "lbl_pow_desc"):
            self.lbl_pow_desc.set_text(self._pow_descs.get(pid, self._pow_descs["balanced"]))
        self.lbl_status.set_text(f"profil : {pid}...")
        self._run_bg(
            lambda: set_power_profile(pid)[1],
            lambda msg: (self.lbl_status.set_text(msg), self.lbl_pow_desc.set_text(msg) if hasattr(self, "lbl_pow_desc") else None),
        )

    def _select_idle(self, mins: int) -> None:
        for k, b in self._idle_btns.items():
            ctx = b.get_style_context()
            ctx.remove_class("pk-tag-active")
            ctx.remove_class("pk-tag")
            ctx.add_class("pk-tag-active" if k == mins else "pk-tag")
        self._run_bg(
            lambda: set_idle_timeout(mins)[1],
            lambda msg: self.lbl_status.set_text(msg),
        )

    # ── 6. SOURIS & PAVÉ TACTILE ────────────────────────────────────────
    def _build_mouse_page(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        page.set_border_width(14)

        inc = get_input_settings()
        _tc = self.theme_engine.get_active_theme()["colors"]
        _ac, _sc = _tc.get("accent", "#38bdf8"), _tc.get("accent_secondary", "#ff4b2b")
        c_m = self._make_card("SOURIS & PAVÉ TACTILE (TRACKPAD)")

        r_sp = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        r_sp.pack_start(Gtk.Label(label="Vitesse curseur :"), False, False, 0)
        self.scale_sens = SegmentedSlider(-1.0, 1.0, 0.05, inc["sensitivity"], segments=20, accent_hex=_ac, secondary_hex=_sc)
        self.lbl_sens_val = Gtk.Label(label=f"{inc['sensitivity']:+.2f}", xalign=1)
        self.lbl_sens_val.set_width_chars(6)
        self.scale_sens.connect_changed(lambda s: self.lbl_sens_val.set_text(f"{s.get_value():+.2f}"))
        r_sp.pack_start(self.scale_sens, True, True, 0)
        r_sp.pack_end(self.lbl_sens_val, False, False, 0)
        c_m.pack_start(r_sp, False, False, 0)

        r_ac = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        r_ac.pack_start(Gtk.Label(label="Profil accélération :"), False, False, 0)
        self.combo_accel = Gtk.ComboBoxText()
        self.combo_accel.append("adaptive", "Adaptative (confort)")
        self.combo_accel.append("flat", "Linéaire / Flat (gaming précis)")
        self.combo_accel.set_active_id(inc["accel_profile"])
        r_ac.pack_start(self.combo_accel, True, True, 0)
        c_m.pack_start(r_ac, False, False, 0)

        self.sw_lh = CyberSwitch(active=bool(inc["left_handed"]), accent_hex=_ac, secondary_hex=_sc)
        self.sw_nat = CyberSwitch(active=bool(inc["natural_scroll"]), accent_hex=_ac, secondary_hex=_sc)
        self.sw_tap = CyberSwitch(active=bool(inc["tap_to_click"]), accent_hex=_ac, secondary_hex=_sc)
        for lbl, sw in (
            ("Mode gaucher (inverser clics gauche/droite)", self.sw_lh),
            ("Défilement naturel (touchpad)", self.sw_nat),
            ("Taper pour cliquer (touchpad)", self.sw_tap),
        ):
            r = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            r.pack_start(Gtk.Label(label=lbl, xalign=0), True, True, 0)
            r.pack_end(sw, False, False, 0)
            c_m.pack_start(r, False, False, 0)

        b_app = Gtk.Button(label="✓ Appliquer Souris & Pavé tactile")
        b_app.get_style_context().add_class("pk-tag-active")
        b_app.connect(
            "clicked",
            lambda *_: self._run_bg(
                lambda sens=self.scale_sens.get_value(), acc=self.combo_accel.get_active_id() or "adaptive",
                lh=self.sw_lh.get_active(), nat=self.sw_nat.get_active(), tap=self.sw_tap.get_active():
                apply_input_settings(sens, acc, lh, nat, tap)[1],
                lambda msg: self.lbl_status.set_text(msg),
            ),
        )
        c_m.pack_start(b_app, False, False, 0)
        page.pack_start(c_m, False, False, 0)
        return page

    # ── 7. CLAVIER & RACCOURCIS PERSONNALISABLES ────────────────────────
    def _build_keyboard_page(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        page.set_border_width(14)

        c_kb = self._make_card("DISPOSITION CLAVIER")
        kb_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        for layout, name in (("fr", "FR (AZERTY)"), ("us", "US (QWERTY)"), ("be", "BE"), ("ch", "CH")):
            b = Gtk.Button(label=name)
            b.get_style_context().add_class("pk-tag")
            b.connect("clicked", lambda *_, l=layout: self._set_kb(l))
            kb_row.pack_start(b, False, False, 0)
        c_kb.pack_start(kb_row, False, False, 0)
        page.pack_start(c_kb, False, False, 0)

        c_sc = self._make_card("RACCOURCIS CLAVIER PERSONNALISABLES (SYNCHRO HYPRLAND)")
        self._kb_entries: Dict[str, Gtk.Entry] = {}
        sc_win = Gtk.ScrolledWindow()
        sc_win.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sc_win.set_min_content_height(260)
        grid = Gtk.Grid()
        grid.set_column_spacing(10)
        grid.set_row_spacing(6)
        for idx, rec in enumerate(load_custom_keybindings()):
            ld = Gtk.Label(label=rec["label"], xalign=0)
            ld.set_ellipsize(Pango.EllipsizeMode.END)
            ld.get_style_context().add_class("pk-muted")
            ent = Gtk.Entry()
            ent.set_width_chars(18)
            ent.set_text(rec["keys"])
            ent.get_style_context().add_class("pk-minimal-entry")
            ent.set_tooltip_text("Ex: SUPER + T, CTRL + ALT + T, SUPER + SHIFT + 3")
            self._kb_entries[rec["id"]] = ent
            grid.attach(ld, 0, idx, 1, 1)
            grid.attach(ent, 1, idx, 1, 1)
        sc_win.add(grid)
        c_sc.pack_start(sc_win, True, True, 0)

        kb_act = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        b_save_kb = Gtk.Button(label="✓ Enregistrer & Appliquer")
        b_save_kb.get_style_context().add_class("pk-tag-active")
        b_save_kb.connect("clicked", lambda *_: self._save_keybindings())
        kb_act.pack_start(b_save_kb, True, True, 0)

        b_rst_kb = Gtk.Button(label="↺ Réinitialiser")
        b_rst_kb.get_style_context().add_class("pk-tag")
        b_rst_kb.connect("clicked", lambda *_: self._reset_keybindings())
        kb_act.pack_start(b_rst_kb, False, False, 0)
        c_sc.pack_start(kb_act, False, False, 0)
        page.pack_start(c_sc, True, True, 0)
        return page

    def _save_keybindings(self) -> None:
        mapping = {k: e.get_text().strip() for k, e in self._kb_entries.items() if e.get_text().strip()}
        self.lbl_status.set_text("application des raccourcis...")
        self._run_bg(
            lambda: save_custom_keybindings(mapping)[1],
            lambda msg: self.lbl_status.set_text(msg),
        )

    def _reset_keybindings(self) -> None:
        from app.pk_sysutils import DEFAULT_KEYBINDINGS

        for rec in DEFAULT_KEYBINDINGS:
            if rec["id"] in self._kb_entries:
                self._kb_entries[rec["id"]].set_text(rec["keys"])
        self._run_bg(
            lambda: save_custom_keybindings({}),
            lambda _r: self.lbl_status.set_text("Raccourcis réinitialisés par défaut"),
        )

    # ── 8. APPARENCE, ACCENTUATION & FONDS DYNAMIQUES ───────────────────
    def _build_appearance_page(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        page.set_border_width(14)
        _tc = self.theme_engine.get_active_theme()["colors"]
        _ac, _sc = _tc.get("accent", "#38bdf8"), _tc.get("accent_secondary", "#ff4b2b")

        c_acc = self._make_card("COULEUR D'ACCENTUATION (SUR BASE MONOCHROME)")
        acc_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._accent_btns: Dict[str, Gtk.Button] = {}
        cur_acc = self.theme_engine.get_accent_color().lower()
        for _aid, aname, ahex, asec in ACCENT_PRESETS:
            b = Gtk.Button(label=aname.split()[0])
            b.set_tooltip_text(f"{aname} ({ahex})")
            b.get_style_context().add_class("pk-tag-active" if ahex.lower() == cur_acc else "pk-tag")
            b.connect("clicked", lambda *_a, hx=ahex, sc=asec: self._set_accent(hx, sc))
            self._accent_btns[ahex.lower()] = b
            acc_row.pack_start(b, True, True, 0)
        c_acc.pack_start(acc_row, False, False, 0)

        custom_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        custom_row.pack_start(Gtk.Label(label="Accent libre (#HEX) :", xalign=0), False, False, 0)
        self.entry_accent = Gtk.Entry()
        self.entry_accent.set_width_chars(10)
        self.entry_accent.set_text(cur_acc)
        self.entry_accent.get_style_context().add_class("pk-minimal-entry")
        self.entry_accent.connect("activate", lambda *_: self._set_accent(self.entry_accent.get_text(), None))
        custom_row.pack_start(self.entry_accent, False, False, 0)
        btn_acc_ok = Gtk.Button(label="Appliquer")
        btn_acc_ok.get_style_context().add_class("pk-tag-active")
        btn_acc_ok.connect("clicked", lambda *_: self._set_accent(self.entry_accent.get_text(), None))
        custom_row.pack_start(btn_acc_ok, False, False, 0)
        c_acc.pack_start(custom_row, False, False, 0)
        page.pack_start(c_acc, False, False, 0)

        c_theme = self._make_card("PRÉRÉGLAGES DE THÈME")
        self._theme_btns: Dict[str, Gtk.Button] = {}
        active_id = self.theme_engine.get_active_theme()["id"]
        for t in self.theme_engine.list_themes():
            tid = t["id"]
            col = t["colors"]
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            row.pack_start(_make_swatch(col["bg_rgb"], col.get("accent", "#ffffff"), col.get("fg", "#f4f4f5")), False, False, 0)
            b = Gtk.Button(label=t.get("name", tid))
            b.get_style_context().add_class("pk-tag-active" if tid == active_id else "pk-tag")
            b.connect("clicked", lambda *_, x=tid: self._set_theme(x))
            self._theme_btns[tid] = b
            row.pack_start(b, True, True, 0)
            c_theme.pack_start(row, False, False, 0)
        page.pack_start(c_theme, False, False, 0)

        c_op = self._make_card("TRANSPARENCE DES FENÊTRES")
        op_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        pct_init = int(round(self.theme_engine.get_opacity() * 100))
        self.lbl_op_val = Gtk.Label(label=f"{pct_init}%", xalign=0)
        self.lbl_op_val.set_width_chars(5)
        self.lbl_op_val.get_style_context().add_class("pk-accent")
        self.scale_op = SegmentedSlider(15, 100, 1, pct_init, segments=22, accent_hex=_ac, secondary_hex=_sc)
        self.scale_op.connect_changed(self._on_opacity_changed)
        op_row.pack_start(self.scale_op, True, True, 0)
        op_row.pack_end(self.lbl_op_val, False, False, 0)
        c_op.pack_start(op_row, False, False, 0)
        page.pack_start(c_op, False, False, 0)

        c_round = self._make_card("STYLE DES FENÊTRES (COINS)")
        round_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        round_row.set_homogeneous(True)
        cur_rm = self.theme_engine.get_window_rounding_mode()
        self.btn_round_sharp = Gtk.Button(label="▢ Angles nets")
        self.btn_round_sharp.get_style_context().add_class("pk-tag-active" if cur_rm == "sharp" else "pk-tag")
        self.btn_round_sharp.connect("clicked", lambda *_: self._set_window_rounding_mode("sharp"))
        round_row.pack_start(self.btn_round_sharp, True, True, 0)

        self.btn_round_soft = Gtk.Button(label="◯ Fenêtres arrondies (12 px)")
        self.btn_round_soft.get_style_context().add_class("pk-tag-active" if cur_rm == "rounded" else "pk-tag")
        self.btn_round_soft.connect("clicked", lambda *_: self._set_window_rounding_mode("rounded"))
        round_row.pack_start(self.btn_round_soft, True, True, 0)
        c_round.pack_start(round_row, False, False, 0)
        page.pack_start(c_round, False, False, 0)

        c_wall = self._make_card("ARRIÈRE-PLAN & DOSSIERS PAR BUREAU")
        wcfg = self._wall_mod.load_wallpaper_config(self._wall_cfg_path())
        self._wall_btns: Dict[str, Gtk.Button] = {}

        wall_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        b_add_img = Gtk.Button(label="+ Image")
        b_add_img.set_tooltip_text("Importer une image dans la galerie de fonds d'écran")
        b_add_img.get_style_context().add_class("pk-tag-active")
        b_add_img.connect("clicked", lambda *_: self._choose_wallpaper_image())
        self._wall_btns["image"] = b_add_img
        wall_hdr.pack_start(b_add_img, False, False, 0)

        b_add_vid = Gtk.Button(label="+ Vidéo / GIF")
        b_add_vid.get_style_context().add_class("pk-tag")
        b_add_vid.connect("clicked", lambda *_: self._choose_wallpaper_video())
        self._wall_btns["video"] = b_add_vid
        wall_hdr.pack_start(b_add_vid, False, False, 0)

        b_adapt = Gtk.Button(label="◈ Adapter")
        b_adapt.get_style_context().add_class("pk-tag")
        b_adapt.set_tooltip_text("Extrait la couleur dominante du fond actif pour teinter le thème")
        b_adapt.connect("clicked", lambda *_: self._adapt_accent_to_wallpaper())
        wall_hdr.pack_end(b_adapt, False, False, 0)
        c_wall.pack_start(wall_hdr, False, False, 0)

        b_picker = Gtk.Button(label="◫ Carrousel thèmes & fonds  (Super+W)")
        b_picker.get_style_context().add_class("pk-tag")
        b_picker.set_tooltip_text("Ouvrir le sélecteur interactif de thèmes & fonds d'écran")
        b_picker.connect("clicked", lambda *_: self._open_wallpicker())
        c_wall.pack_start(b_picker, False, False, 0)

        adapt_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        la_auto = Gtk.Label(label="Adapter automatiquement la couleur d'accent au fond d'écran", xalign=0)
        la_auto.get_style_context().add_class("pk-muted")
        adapt_row.pack_start(la_auto, True, True, 0)
        self.sw_auto_adapt = CyberSwitch(active=bool(wcfg.get("auto_adapt", True)), accent_hex=_ac, secondary_hex=_sc)
        self.sw_auto_adapt.connect_toggled(lambda _w, *_a: self._toggle_auto_adapt(self.sw_auto_adapt.get_active()))
        adapt_row.pack_end(self.sw_auto_adapt, False, False, 0)
        c_wall.pack_start(adapt_row, False, False, 0)

        lbl_dnd_hint = Gtk.Label(
            label="Glisse une image sur une autre pour créer un dossier (B1, B2… puis répétition). Clique sur un dossier pour l'appliquer.",
            xalign=0,
        )
        lbl_dnd_hint.set_line_wrap(True)
        lbl_dnd_hint.get_style_context().add_class("pk-muted")
        c_wall.pack_start(lbl_dnd_hint, False, False, 0)

        self.wall_flow = Gtk.FlowBox()
        self.wall_flow.set_max_children_per_line(3)
        self.wall_flow.set_min_children_per_line(2)
        self.wall_flow.set_homogeneous(True)
        self.wall_flow.set_row_spacing(8)
        self.wall_flow.set_column_spacing(8)
        self.wall_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        c_wall.pack_start(self.wall_flow, False, False, 4)

        self.folder_drawer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.folder_drawer.get_style_context().add_class("pk-wall-drawer")
        self.folder_drawer.set_no_show_all(True)
        self.folder_drawer.hide()
        c_wall.pack_start(self.folder_drawer, False, False, 2)

        self.lbl_wall_path = Gtk.Label(
            label=wcfg["path"] if (wcfg["mode"] in ("image", "video") and wcfg["path"]) else "PNG / JPG / WEBP / MP4 / GIF",
            xalign=0,
        )
        self.lbl_wall_path.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        self.lbl_wall_path.get_style_context().add_class("pk-muted")
        c_wall.pack_start(self.lbl_wall_path, False, False, 0)

        gen_row1 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        gen_row2 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        for idx, (mode, title, desc) in enumerate(
            (
                ("black", "Noir pur", "Fond noir 0 % GPU"),
                ("wireframe", "Grille", "Grille technique 0 % CPU"),
                ("cosmic", "Cosmic", "Citadelle monolithique"),
                ("animated", "Constellation", "Particules animées"),
                ("animated_orbital", "Orbital animé", "Orbite lumineuse Jarvis"),
                ("animated_hype", "HYPE animé", "Grille radar perspective"),
            )
        ):
            b = Gtk.Button(label=title)
            b.set_tooltip_text(desc)
            b.get_style_context().add_class("pk-tag-active" if (not wcfg.get("per_workspace") and wcfg["mode"] == mode) else "pk-tag")
            b.connect("clicked", lambda *_, m=mode: self._set_wallpaper(m, ""))
            self._wall_btns[mode] = b
            (gen_row1 if idx < 3 else gen_row2).pack_start(b, True, True, 0)
        c_wall.pack_start(gen_row1, False, False, 0)
        c_wall.pack_start(gen_row2, False, False, 0)
        page.pack_start(c_wall, False, False, 0)
        self._rebuild_wallpaper_gallery()

        c_bar = self._make_card("BARRE & ANIMATIONS")
        bcfg = self._load_bar_cfg()
        self._bar_style_btns: Dict[str, Gtk.Button] = {}
        self._bar_pos_btns: Dict[str, Gtk.Button] = {}

        st_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        st_row.pack_start(Gtk.Label(label="Style :", xalign=0), False, False, 0)
        for sid, slbl in (("floating", "Pilules flottantes"), ("solid", "Barre continue")):
            bs = Gtk.Button(label=slbl)
            bs.get_style_context().add_class("pk-tag-active" if bcfg.get("style") == sid else "pk-tag")
            bs.connect("clicked", lambda *_, s=sid: self._update_bar_cfg(style=s))
            self._bar_style_btns[sid] = bs
            st_row.pack_start(bs, True, True, 0)
        c_bar.pack_start(st_row, False, False, 0)

        pos_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        pos_row.pack_start(Gtk.Label(label="Position :", xalign=0), False, False, 0)
        for pid, plbl in (("top", "Haut"), ("bottom", "Bas")):
            bp = Gtk.Button(label=plbl)
            bp.get_style_context().add_class("pk-tag-active" if bcfg.get("position") == pid else "pk-tag")
            bp.connect("clicked", lambda *_, p=pid: self._update_bar_cfg(position=p))
            self._bar_pos_btns[pid] = bp
            pos_row.pack_start(bp, True, True, 0)
        c_bar.pack_start(pos_row, False, False, 0)
        lbl_fs_hint = Gtk.Label(
            label="Repli automatique uniquement en plein écran (F11 / Alt+F10 / Super+F)",
            xalign=0,
        )
        lbl_fs_hint.get_style_context().add_class("pk-muted")
        c_bar.pack_start(lbl_fs_hint, False, False, 0)

        viz_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        lvz = Gtk.Label(label="Visualiseur audio / musique dans la barre", xalign=0)
        lvz.get_style_context().add_class("pk-muted")
        viz_row.pack_start(lvz, True, True, 0)
        self.sw_music_viz = CyberSwitch(active=bool(bcfg.get("show_music_visualizer", True)), accent_hex=_ac, secondary_hex=_sc)
        self.sw_music_viz.connect_toggled(lambda _w, *_a: self._update_bar_cfg(show_music_visualizer=self.sw_music_viz.get_active()))
        viz_row.pack_end(self.sw_music_viz, False, False, 0)
        c_bar.pack_start(viz_row, False, False, 0)

        cur_fx_style = str(bcfg.get("fx_style") or ("off" if not bcfg.get("ascii_fx_enabled", True) else "cyber_scan"))
        if cur_fx_style not in ("cyber_scan", "minimal_frame", "off"):
            cur_fx_style = "cyber_scan"
        self._fx_style_btns: Dict[str, Gtk.Button] = {}
        fx_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        fx_row.pack_start(Gtk.Label(label="Animation fenêtres :", xalign=0), False, False, 0)
        for fid, flbl in (("cyber_scan", "Scan Cyber"), ("minimal_frame", "Cadre Minimal"), ("off", "Désactivée")):
            bf = Gtk.Button(label=flbl)
            bf.get_style_context().add_class("pk-tag-active" if cur_fx_style == fid else "pk-tag")
            bf.connect("clicked", lambda *_, s=fid: self._set_fx_style(s))
            self._fx_style_btns[fid] = bf
            fx_row.pack_start(bf, True, True, 0)
        c_bar.pack_start(fx_row, False, False, 0)
        page.pack_start(c_bar, False, False, 0)
        return page

    # ── 8b. APPLICATIONS INSTALLÉES & DÉSINSTALLATION ───────────────────
    def _build_apps_page(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        page.set_border_width(14)

        self._apps_all: List[Dict[str, Any]] = []
        self._apps_filter: str = "all"
        self._apps_include_deps: bool = False
        self._apps_visible_limit: int = 80
        self._apps_filter_btns: Dict[str, Gtk.Button] = {}
        self._apps_loaded: bool = False

        c_apps = self._make_card("APPLICATIONS INSTALLÉES")

        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.lbl_apps_summary = Gtk.Label(label="Clique sur ↻ ou ouvre l'onglet pour scanner...", xalign=0)
        self.lbl_apps_summary.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_apps_summary.set_max_width_chars(40)
        self.lbl_apps_summary.get_style_context().add_class("pk-muted")
        hdr.pack_start(self.lbl_apps_summary, True, True, 0)

        self.btn_apps_refresh = Gtk.Button(label="↻")
        self.btn_apps_refresh.set_tooltip_text("Rescanner les applications installées")
        self.btn_apps_refresh.get_style_context().add_class("pk-tag")
        self.btn_apps_refresh.connect("clicked", lambda *_: self._refresh_apps_async(force=True))
        hdr.pack_end(self.btn_apps_refresh, False, False, 0)
        c_apps.pack_start(hdr, False, False, 0)

        self.entry_apps_search = Gtk.Entry()
        self.entry_apps_search.set_placeholder_text("Filtrer par nom, paquet ou source...")
        self.entry_apps_search.set_width_chars(24)
        self.entry_apps_search.get_style_context().add_class("pk-minimal-entry")
        self.entry_apps_search.connect(
            "changed",
            lambda *_: self._debounce("apps_search", 120, self._on_apps_search_changed),
        )
        c_apps.pack_start(self.entry_apps_search, False, False, 0)

        fb = Gtk.FlowBox()
        fb.set_selection_mode(Gtk.SelectionMode.NONE)
        fb.set_homogeneous(False)
        fb.set_column_spacing(5)
        fb.set_row_spacing(5)
        fb.set_max_children_per_line(8)
        fb.set_min_children_per_line(2)
        filters = [
            ("all", "TOUT"),
            ("gui", "APPS GUI"),
            ("pacman", "PACMAN"),
            ("aur", "AUR"),
            ("manual", "MANUEL"),
            ("project_k", "PROJECT_K"),
            ("orphan", "ORPHELINS"),
        ]
        for fid, flbl in filters:
            bf = Gtk.Button(label=flbl)
            bf.get_style_context().add_class("pk-tag-active" if fid == "all" else "pk-tag")
            bf.connect("clicked", lambda *_, f=fid: self._set_apps_filter(f))
            self._apps_filter_btns[fid] = bf
            fb.add(bf)

        self.btn_apps_deps = Gtk.Button(label="+ Dépendances")
        self.btn_apps_deps.get_style_context().add_class("pk-tag")
        self.btn_apps_deps.set_tooltip_text("Inclure aussi les paquets système installés en tant que dépendances")
        self.btn_apps_deps.connect("clicked", self._toggle_apps_deps)
        fb.add(self.btn_apps_deps)
        c_apps.pack_start(fb, False, False, 0)

        self.lbl_apps_breakdown = Gtk.Label(label="", xalign=0)
        self.lbl_apps_breakdown.set_line_wrap(True)
        self.lbl_apps_breakdown.set_max_width_chars(52)
        self.lbl_apps_breakdown.get_style_context().add_class("pk-muted")
        c_apps.pack_start(self.lbl_apps_breakdown, False, False, 0)

        self.apps_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        c_apps.pack_start(self.apps_list_box, True, True, 0)

        self.btn_apps_more = Gtk.Button(label="Afficher plus...")
        self.btn_apps_more.get_style_context().add_class("pk-tag")
        self.btn_apps_more.connect("clicked", self._show_more_apps)
        self.btn_apps_more.set_no_show_all(True)
        c_apps.pack_start(self.btn_apps_more, False, False, 0)

        page.pack_start(c_apps, True, True, 0)

        if self.theme_engine.dry_run or os.environ.get("PROJECT_K_DRY_RUN") == "1":
            self._apps_all = list_installed_apps(include_deps=False, dry_run=True)
            self._apps_loaded = True
            self._render_apps_list()

        return page

    def _on_apps_search_changed(self) -> None:
        self._apps_visible_limit = 80
        self._render_apps_list()

    def _set_apps_filter(self, fid: str) -> None:
        self._apps_filter = fid
        self._apps_visible_limit = 80
        for k, b in self._apps_filter_btns.items():
            ctx = b.get_style_context()
            ctx.remove_class("pk-tag-active")
            ctx.remove_class("pk-tag")
            ctx.add_class("pk-tag-active" if k == fid else "pk-tag")
        self._render_apps_list()

    def _toggle_apps_deps(self, *_args: Any) -> None:
        self._apps_include_deps = not self._apps_include_deps
        ctx = self.btn_apps_deps.get_style_context()
        ctx.remove_class("pk-tag-active")
        ctx.remove_class("pk-tag")
        ctx.add_class("pk-tag-active" if self._apps_include_deps else "pk-tag")
        self._apps_visible_limit = 80
        self._refresh_apps_async(force=True)

    def _show_more_apps(self, *_args: Any) -> None:
        self._apps_visible_limit += 80
        self._render_apps_list()

    def _refresh_apps_async(self, force: bool = True) -> None:
        if not self._should_refresh("apps", force=force, min_interval_s=8.0) and self._apps_loaded:
            return
        self.lbl_apps_summary.set_text("Analyse des applications installées...")
        inc_deps = self._apps_include_deps

        def _scan() -> List[Dict[str, Any]]:
            return list_installed_apps(
                include_deps=inc_deps,
                dry_run=(self.theme_engine.dry_run or os.environ.get("PROJECT_K_DRY_RUN") == "1"),
            )

        def _done(items: List[Dict[str, Any]]) -> None:
            self._apps_all = items
            self._apps_loaded = True
            self._render_apps_list()

        self._run_bg(_scan, _done)

    def _filtered_apps(self) -> List[Dict[str, Any]]:
        q = self.entry_apps_search.get_text().strip().lower() if hasattr(self, "entry_apps_search") else ""
        flt = self._apps_filter
        out: List[Dict[str, Any]] = []
        for a in self._apps_all:
            src = a.get("source", "")
            if flt == "gui" and not a.get("is_gui"):
                continue
            elif flt == "manual" and src not in ("manual", "appimage", "steam"):
                continue
            elif flt in ("pacman", "aur", "project_k", "orphan") and src != flt:
                continue
            if q:
                hay = f"{a.get('name', '')} {a.get('pkg_name', '')} {a.get('description', '')} {a.get('install_detail', '')} {SOURCE_LABELS.get(src, src)}".lower()
                if q not in hay:
                    continue
            out.append(a)
        return out

    def _render_apps_list(self) -> None:
        if not hasattr(self, "apps_list_box"):
            return
        for ch in list(self.apps_list_box.get_children()):
            self.apps_list_box.remove(ch)

        counts: Dict[str, int] = {}
        for a in self._apps_all:
            s = str(a.get("source", "other"))
            counts[s] = counts.get(s, 0) + 1
        parts = [f"{SOURCE_LABELS.get(k, k.upper())} : {v}" for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]
        self.lbl_apps_breakdown.set_text("  ·  ".join(parts) if parts else "")

        filtered = self._filtered_apps()
        total = len(self._apps_all)
        shown = filtered[: self._apps_visible_limit]
        self.lbl_apps_summary.set_text(f"{len(filtered)} / {total} entrée(s) affichée(s)")

        if not shown:
            empty = Gtk.Label(label="Aucune application ne correspond à ce filtre.", xalign=0.5)
            empty.get_style_context().add_class("pk-muted")
            empty.set_margin_top(12)
            empty.set_margin_bottom(12)
            self.apps_list_box.pack_start(empty, False, False, 0)
        else:
            for entry in shown:
                self.apps_list_box.pack_start(self._make_app_row(entry), False, False, 0)

        self.apps_list_box.show_all()
        rem = len(filtered) - len(shown)
        if rem > 0:
            self.btn_apps_more.set_label(f"Afficher plus ({rem} restante(s))...")
            self.btn_apps_more.show()
        else:
            self.btn_apps_more.hide()

    def _make_app_row(self, entry: Dict[str, Any]) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        box.get_style_context().add_class("pk-app-row")

        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)

        lbl_name = Gtk.Label(label=str(entry.get("name", "?")), xalign=0)
        lbl_name.set_ellipsize(Pango.EllipsizeMode.END)
        lbl_name.set_max_width_chars(22)
        lbl_name.set_attributes(None)
        lbl_name.set_markup(f"<b>{GLib.markup_escape_text(str(entry.get('name', '?')))}</b>")
        top.pack_start(lbl_name, False, False, 0)

        src = str(entry.get("source", ""))
        lbl_badge = Gtk.Label(label=SOURCE_LABELS.get(src, src.upper()))
        bctx = lbl_badge.get_style_context()
        bctx.add_class("pk-src-badge")
        bctx.add_class(f"pk-src-{src.replace('_', '')}")
        top.pack_start(lbl_badge, False, False, 0)

        ver = str(entry.get("version", ""))
        if ver:
            lbl_ver = Gtk.Label(label=ver, xalign=0)
            lbl_ver.set_ellipsize(Pango.EllipsizeMode.END)
            lbl_ver.set_max_width_chars(12)
            lbl_ver.get_style_context().add_class("pk-muted")
            top.pack_start(lbl_ver, False, False, 0)

        left.pack_start(top, False, False, 0)

        detail = str(entry.get("install_detail") or entry.get("description") or "")
        lbl_det = Gtk.Label(label=detail, xalign=0)
        lbl_det.set_ellipsize(Pango.EllipsizeMode.END)
        lbl_det.set_max_width_chars(46)
        lbl_det.get_style_context().add_class("pk-muted")
        left.pack_start(lbl_det, False, False, 0)
        box.pack_start(left, True, True, 0)

        right = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        sz_lbl = Gtk.Label(label=str(entry.get("size_human", "—")), xalign=1)
        sz_lbl.get_style_context().add_class("pk-muted")
        right.pack_start(sz_lbl, False, False, 0)

        if entry.get("protected"):
            p_lbl = Gtk.Label(label="INTÉGRÉ" if src == "project_k" else "SYSTÈME")
            p_lbl.get_style_context().add_class("pk-src-badge")
            p_lbl.set_tooltip_text("Protégé pour préserver la stabilité de l'OS.")
            right.pack_start(p_lbl, False, False, 0)
        else:
            b_lbl = "Retirer" if src in ("orphan", "steam") else "Désinstaller"
            btn_rm = Gtk.Button(label=b_lbl)
            btn_rm.get_style_context().add_class("pk-btn-danger")
            btn_rm.connect("clicked", lambda b, e=entry: self._confirm_uninstall_app(e, b))
            right.pack_start(btn_rm, False, False, 0)

        box.pack_end(right, False, False, 0)
        return box

    def _confirm_uninstall_app(self, entry: Dict[str, Any], trigger_btn: Optional[Gtk.Button] = None) -> None:
        src = str(entry.get("source", ""))
        name = str(entry.get("name", ""))
        is_shortcut_only = src in ("orphan", "steam")
        user_paths = {"cache": [], "config_data": []} if is_shortcut_only else find_app_user_paths(entry)
        cache_bytes = sum(int(x.get("size_bytes", 0)) for x in user_paths["cache"])
        cfg_bytes = sum(int(x.get("size_bytes", 0)) for x in user_paths["config_data"])

        dlg = Gtk.Dialog(
            title=f"Désinstaller {name}",
            transient_for=self,
            modal=True,
        )
        dlg.get_style_context().add_class("pk-root")
        dlg.set_default_size(480, -1)
        content = dlg.get_content_area()
        content.set_spacing(10)
        content.set_border_width(14)

        lbl_head = Gtk.Label(xalign=0)
        lbl_head.set_markup(f"<b>{GLib.markup_escape_text(name)}</b>  ({GLib.markup_escape_text(SOURCE_LABELS.get(src, src.upper()))} · {GLib.markup_escape_text(str(entry.get('version', '')))})")
        content.pack_start(lbl_head, False, False, 0)

        lbl_det = Gtk.Label(label=f"Origine : {entry.get('install_detail', '')}\nTaille installée : {entry.get('size_human', '—')}", xalign=0)
        lbl_det.set_line_wrap(True)
        lbl_det.get_style_context().add_class("pk-muted")
        content.pack_start(lbl_det, False, False, 0)

        req_by = entry.get("required_by") or []
        if req_by:
            lbl_warn = Gtk.Label(
                label=f"Attention : requis par {', '.join(req_by[:8])}" + ("..." if len(req_by) > 8 else ""),
                xalign=0,
            )
            lbl_warn.set_line_wrap(True)
            lbl_warn.get_style_context().add_class("pk-src-orphan")
            content.pack_start(lbl_warn, False, False, 0)

        if not is_shortcut_only:
            lines: List[str] = []
            lines.append(f"Config & données perso : {format_size_bytes(cfg_bytes)} ({len(user_paths['config_data'])} dossier(s))")
            for item in user_paths["config_data"][:5]:
                lines.append("  - " + str(item["path"]).replace(str(Path.home()), "~") + f" ({item['size_human']})")
            lines.append(f"Cache : {format_size_bytes(cache_bytes)} ({len(user_paths['cache'])} dossier(s))")
            for item in user_paths["cache"][:5]:
                lines.append("  - " + str(item["path"]).replace(str(Path.home()), "~") + f" ({item['size_human']})")
            lbl_paths = Gtk.Label(label="\n".join(lines), xalign=0)
            lbl_paths.set_line_wrap(True)
            lbl_paths.set_max_width_chars(56)
            lbl_paths.get_style_context().add_class("pk-muted")
            content.pack_start(lbl_paths, False, False, 0)

            lbl_hint = Gtk.Label(
                label="Garder réglages préserve tes profils/préférences si tu réinstalles ; Purger tout libère aussi config & cache.",
                xalign=0,
            )
            lbl_hint.set_line_wrap(True)
            lbl_hint.set_max_width_chars(56)
            lbl_hint.get_style_context().add_class("pk-muted")
            content.pack_start(lbl_hint, False, False, 0)

        btn_cancel = dlg.add_button("Annuler", Gtk.ResponseType.CANCEL)
        btn_cancel.get_style_context().add_class("pk-tag")
        if is_shortcut_only:
            btn_ok = dlg.add_button("Supprimer le raccourci", Gtk.ResponseType.OK)
            btn_ok.get_style_context().add_class("pk-btn-danger")
        else:
            btn_keep = dlg.add_button("Désinstaller (garder réglages)", 1)
            btn_keep.get_style_context().add_class("pk-tag")
            btn_purge = dlg.add_button("Purger tout (+ config & cache)", 2)
            btn_purge.get_style_context().add_class("pk-btn-danger")

        dlg.show_all()
        resp = dlg.run()
        dlg.destroy()

        if resp not in (1, 2, Gtk.ResponseType.OK):
            return
        mode = "purge" if resp == 2 else "keep_data"
        if trigger_btn is not None:
            trigger_btn.set_sensitive(False)
            trigger_btn.set_label("Suppression...")
        self.lbl_status.set_text(f"suppression de {name}...")

        dry = self.theme_engine.dry_run or os.environ.get("PROJECT_K_DRY_RUN") == "1"

        def _do() -> Tuple[bool, str]:
            return uninstall_app(entry, mode=mode, dry_run=dry)

        def _done(res: Tuple[bool, str]) -> None:
            _ok, msg = res
            self.lbl_status.set_text(msg)
            self._refresh_apps_async(force=True)

        self._run_bg(_do, _done)

    # ── 8c. PÉRIPHÉRIQUES & CLÉS USB ────────────────────────────────────
    def _build_devices_page(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        page.set_border_width(14)

        self._devices_all: List[Dict[str, Any]] = []
        self._devices_filter: str = "all"
        self._devices_filter_btns: Dict[str, Gtk.Button] = {}
        self._devices_loaded: bool = False

        c_dev = self._make_card("PÉRIPHÉRIQUES & CLÉS USB")

        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.lbl_dev_summary = Gtk.Label(label="Clique sur ↻ ou ouvre l'onglet pour scanner...", xalign=0)
        self.lbl_dev_summary.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_dev_summary.set_max_width_chars(40)
        self.lbl_dev_summary.get_style_context().add_class("pk-muted")
        hdr.pack_start(self.lbl_dev_summary, True, True, 0)

        self.btn_dev_refresh = Gtk.Button(label="↻")
        self.btn_dev_refresh.set_tooltip_text("Rescanner les périphériques et clés USB")
        self.btn_dev_refresh.get_style_context().add_class("pk-tag")
        self.btn_dev_refresh.connect("clicked", lambda *_: self._refresh_devices_async(force=True))
        hdr.pack_end(self.btn_dev_refresh, False, False, 0)
        c_dev.pack_start(hdr, False, False, 0)

        self.entry_dev_search = Gtk.Entry()
        self.entry_dev_search.set_placeholder_text("Filtrer par nom, clé USB, port ou type...")
        self.entry_dev_search.set_width_chars(24)
        self.entry_dev_search.get_style_context().add_class("pk-minimal-entry")
        self.entry_dev_search.connect(
            "changed",
            lambda *_: self._debounce("dev_search", 120, self._render_devices_list),
        )
        c_dev.pack_start(self.entry_dev_search, False, False, 0)

        fb = Gtk.FlowBox()
        fb.set_selection_mode(Gtk.SelectionMode.NONE)
        fb.set_homogeneous(False)
        fb.set_column_spacing(5)
        fb.set_row_spacing(5)
        fb.set_max_children_per_line(8)
        fb.set_min_children_per_line(2)
        filters = [
            ("all", "TOUT"),
            ("usb_storage", "CLÉS USB"),
            ("disk", "DISQUES"),
            ("input", "ENTRÉES"),
            ("audio", "AUDIO"),
            ("camera", "CAMÉRA"),
            ("net_bt", "RÉSEAU & BT"),
            ("other", "USB / AUTRES"),
        ]
        for fid, flbl in filters:
            bf = Gtk.Button(label=flbl)
            bf.get_style_context().add_class("pk-tag-active" if fid == "all" else "pk-tag")
            bf.connect("clicked", lambda *_, f=fid: self._set_devices_filter(f))
            self._devices_filter_btns[fid] = bf
            fb.add(bf)
        c_dev.pack_start(fb, False, False, 0)

        self.lbl_dev_breakdown = Gtk.Label(label="", xalign=0)
        self.lbl_dev_breakdown.set_line_wrap(True)
        self.lbl_dev_breakdown.set_max_width_chars(52)
        self.lbl_dev_breakdown.get_style_context().add_class("pk-muted")
        c_dev.pack_start(self.lbl_dev_breakdown, False, False, 0)

        self.devices_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        c_dev.pack_start(self.devices_list_box, True, True, 0)

        page.pack_start(c_dev, True, True, 0)

        if self.theme_engine.dry_run or os.environ.get("PROJECT_K_DRY_RUN") == "1":
            self._devices_all = list_all_devices(dry_run=True)
            self._devices_loaded = True
            self._render_devices_list()

        return page

    def _set_devices_filter(self, fid: str) -> None:
        self._devices_filter = fid
        for k, b in self._devices_filter_btns.items():
            ctx = b.get_style_context()
            ctx.remove_class("pk-tag-active")
            ctx.remove_class("pk-tag")
            ctx.add_class("pk-tag-active" if k == fid else "pk-tag")
        self._render_devices_list()

    def _refresh_devices_async(self, force: bool = True) -> None:
        if not self._should_refresh("devices", force=force, min_interval_s=4.0) and self._devices_loaded:
            return
        self.lbl_dev_summary.set_text("Analyse des périphériques...")

        def _scan() -> List[Dict[str, Any]]:
            return list_all_devices(
                dry_run=(self.theme_engine.dry_run or os.environ.get("PROJECT_K_DRY_RUN") == "1")
            )

        def _done(items: List[Dict[str, Any]]) -> None:
            self._devices_all = items
            self._devices_loaded = True
            self._render_devices_list()

        self._run_bg(_scan, _done)

    def _filtered_devices(self) -> List[Dict[str, Any]]:
        q = self.entry_dev_search.get_text().strip().lower() if hasattr(self, "entry_dev_search") else ""
        flt = self._devices_filter
        out: List[Dict[str, Any]] = []
        for d in self._devices_all:
            cat = str(d.get("category", ""))
            if flt == "net_bt" and cat not in ("network", "bluetooth"):
                continue
            elif flt == "other" and cat not in ("usb", "display", "power"):
                continue
            elif flt in ("usb_storage", "disk", "input", "audio", "camera") and cat != flt:
                continue
            if q:
                hay = f"{d.get('name', '')} {d.get('status', '')} {d.get('detail', '')} {CATEGORY_LABELS.get(cat, cat)}".lower()
                if q not in hay:
                    continue
            out.append(d)
        return out

    def _device_action_label(self, entry: Dict[str, Any], action: str) -> str:
        if action == "toggle_usb_power":
            return "Éco USB : AUTO" if entry.get("power_control") == "auto" else "Éco USB : ON"
        if action == "toggle_usb_authorized":
            return "Couper matériellement" if entry.get("authorized", True) else "Réactiver caméra"
        if action == "toggle_audio_mute":
            return "Réactiver" if entry.get("muted") else "Muet"
        if action == "toggle_net_dev":
            return "Déconnecter" if entry.get("connected") else "Connecter"
        if action == "toggle_bt_device":
            return "Déconnecter" if entry.get("connected") else "Connecter"
        return {
            "mount": "Monter",
            "open": "Ouvrir",
            "unmount": "Démonter",
            "eject": "Éjecter",
            "reset_usb_device": "Réinitialiser",
            "test_camera": "Tester",
            "set_audio_default": "Par défaut",
            "open_mouse_settings": "Réglages souris",
            "open_keyboard_settings": "Réglages clavier",
            "open_sound_settings": "Réglages son",
            "open_displays_settings": "Réglages écrans",
            "open_network_settings": "Réglages réseau",
            "open_bt_settings": "Réglages BT",
            "open_power_settings": "Réglages énergie",
        }.get(action, action)

    def _render_devices_list(self) -> None:
        if not hasattr(self, "devices_list_box"):
            return
        for ch in list(self.devices_list_box.get_children()):
            self.devices_list_box.remove(ch)

        counts: Dict[str, int] = {}
        for d in self._devices_all:
            c = str(d.get("category", "usb"))
            counts[c] = counts.get(c, 0) + 1
        parts = [f"{CATEGORY_LABELS.get(k, k.upper())} : {v}" for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]
        self.lbl_dev_breakdown.set_text("  ·  ".join(parts) if parts else "")

        filtered = self._filtered_devices()
        total = len(self._devices_all)
        self.lbl_dev_summary.set_text(f"{len(filtered)} / {total} périphérique(s)")

        if not filtered:
            empty = Gtk.Label(label="Aucun périphérique ne correspond à ce filtre.", xalign=0.5)
            empty.get_style_context().add_class("pk-muted")
            empty.set_margin_top(12)
            empty.set_margin_bottom(12)
            self.devices_list_box.pack_start(empty, False, False, 0)
        else:
            for entry in filtered:
                self.devices_list_box.pack_start(self._make_device_row(entry), False, False, 0)

        self.devices_list_box.show_all()

    def _make_device_row(self, entry: Dict[str, Any]) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        card.get_style_context().add_class("pk-app-row")

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        lbl_name = Gtk.Label(xalign=0)
        lbl_name.set_ellipsize(Pango.EllipsizeMode.END)
        lbl_name.set_max_width_chars(26)
        lbl_name.set_markup(f"<b>{GLib.markup_escape_text(str(entry.get('name', '?')))}</b>")
        top.pack_start(lbl_name, False, False, 0)

        cat = str(entry.get("category", "usb"))
        lbl_cat = Gtk.Label(label=CATEGORY_LABELS.get(cat, cat.upper()))
        cctx = lbl_cat.get_style_context()
        cctx.add_class("pk-src-badge")
        cctx.add_class(f"pk-dev-{cat.replace('_', '')}")
        top.pack_start(lbl_cat, False, False, 0)

        st_txt = str(entry.get("status", ""))
        if st_txt:
            lbl_st = Gtk.Label(label=st_txt)
            sctx = lbl_st.get_style_context()
            sctx.add_class("pk-src-badge")
            tone = str(entry.get("status_tone", "neutral"))
            if tone == "ok":
                sctx.add_class("pk-dev-ok")
            elif tone == "warn":
                sctx.add_class("pk-dev-warn")
            top.pack_end(lbl_st, False, False, 0)

        card.pack_start(top, False, False, 0)

        detail = str(entry.get("detail") or "")
        if detail:
            lbl_det = Gtk.Label(label=detail, xalign=0)
            lbl_det.set_ellipsize(Pango.EllipsizeMode.END)
            lbl_det.set_max_width_chars(56)
            lbl_det.get_style_context().add_class("pk-muted")
            card.pack_start(lbl_det, False, False, 0)

        actions = list(entry.get("actions") or [])
        if actions:
            act_box = Gtk.FlowBox()
            act_box.set_selection_mode(Gtk.SelectionMode.NONE)
            act_box.set_homogeneous(False)
            act_box.set_column_spacing(6)
            act_box.set_row_spacing(4)
            act_box.set_max_children_per_line(6)
            for act in actions:
                b = Gtk.Button(label=self._device_action_label(entry, act))
                is_danger = (act == "eject") or (act == "toggle_usb_authorized" and entry.get("authorized", True))
                b.get_style_context().add_class("pk-btn-danger" if is_danger else "pk-tag")
                b.connect("clicked", lambda btn, e=entry, a=act: self._on_device_action_clicked(e, a, btn))
                act_box.add(b)
            card.pack_start(act_box, False, False, 0)

        return card

    def _on_device_action_clicked(self, entry: Dict[str, Any], action: str, btn: Optional[Gtk.Button] = None) -> None:
        nav_map = {
            "open_mouse_settings": "mouse",
            "open_keyboard_settings": "keyboard",
            "open_sound_settings": "sound",
            "open_displays_settings": "displays",
            "open_network_settings": "network",
            "open_bt_settings": "bluetooth",
            "open_power_settings": "power",
        }
        if action in nav_map:
            self._select_page(nav_map[action])
            return

        if btn is not None:
            btn.set_sensitive(False)
            btn.set_label("...")
        name = str(entry.get("name", ""))
        self.lbl_status.set_text(f"{action} : {name}...")
        dry = self.theme_engine.dry_run or os.environ.get("PROJECT_K_DRY_RUN") == "1"

        def _do() -> Tuple[bool, str]:
            return run_device_action(entry, action, dry_run=dry)

        def _done(res: Tuple[bool, str]) -> None:
            _ok, msg = res
            self.lbl_status.set_text(msg)
            if action != "open" and action != "test_camera":
                self._refresh_devices_async(force=True)
            elif btn is not None:
                btn.set_sensitive(True)
                btn.set_label(self._device_action_label(entry, action))

        self._run_bg(_do, _done)

    # ── 9. SYSTÈME & MISES À JOUR (séparé de Apparence) ─────────────────
    def _build_system_page(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        page.set_border_width(14)

        c_sys = self._make_card("MISES À JOUR & SYSTÈME")
        ed_info = get_system_edition()
        self._sys_edition = ed_info["edition"].upper()
        self.lbl_sys_info = Gtk.Label(
            label=f"Édition installée : {self._sys_edition} (fixée à l'installation)   |   RAM : ...",
            xalign=0,
        )
        self.lbl_sys_info.get_style_context().add_class("pk-muted")
        c_sys.pack_start(self.lbl_sys_info, False, False, 0)
        b_upd = Gtk.Button(label="↻ Lancer les mises à jour système")
        b_upd.get_style_context().add_class("pk-tag-active")
        b_upd.connect(
            "clicked",
            lambda *_: subprocess.Popen(
                ["kitty", "-e", "sh", "-c", "if command -v yay >/dev/null 2>&1; then yay -Syu; elif command -v pacman >/dev/null 2>&1; then sudo pacman -Syu; else sudo apt update && sudo apt upgrade; fi; read -p 'Entrée...' _"]
            ),
        )
        c_sys.pack_start(b_upd, False, False, 0)
        page.pack_start(c_sys, False, False, 0)

        c_sync = self._make_card("SYNCHRONISATION PROJECT_K (MULTI-PC)")
        self.lbl_pk_sync_status = Gtk.Label(label="Dépôt local : vérification...", xalign=0)
        self.lbl_pk_sync_status.set_line_wrap(True)
        self.lbl_pk_sync_status.set_max_width_chars(52)
        self.lbl_pk_sync_status.get_style_context().add_class("pk-muted")
        c_sync.pack_start(self.lbl_pk_sync_status, False, False, 0)

        lbl_sync_hint = Gtk.Label(
            label="Récupère les nouveautés depuis GitHub, recompile C/Rust si besoin et recharge la session sans écraser tes réglages locaux.",
            xalign=0,
        )
        lbl_sync_hint.set_line_wrap(True)
        lbl_sync_hint.set_max_width_chars(52)
        lbl_sync_hint.get_style_context().add_class("pk-muted")
        c_sync.pack_start(lbl_sync_hint, False, False, 0)

        sync_fb = Gtk.FlowBox()
        sync_fb.set_selection_mode(Gtk.SelectionMode.NONE)
        sync_fb.set_homogeneous(False)
        sync_fb.set_column_spacing(6)
        sync_fb.set_row_spacing(6)
        sync_fb.set_max_children_per_line(3)

        self.btn_pk_sync = Gtk.Button(label="↻ Synchroniser Project_K (Git + build)")
        self.btn_pk_sync.get_style_context().add_class("pk-tag-active")
        self.btn_pk_sync.connect("clicked", lambda *_: self._launch_pk_git_sync())
        sync_fb.add(self.btn_pk_sync)

        self.btn_pk_sync_check = Gtk.Button(label="Vérifier GitHub")
        self.btn_pk_sync_check.get_style_context().add_class("pk-tag")
        self.btn_pk_sync_check.connect("clicked", lambda *_: self._check_pk_git_updates_async())
        sync_fb.add(self.btn_pk_sync_check)

        c_sync.pack_start(sync_fb, False, False, 0)
        page.pack_start(c_sync, False, False, 0)
        return page

    def _launch_pk_git_sync(self) -> None:
        sync_sh = PROJECT_ROOT / "install" / "sync-project-k.sh"
        if not sync_sh.is_file():
            self.lbl_pk_sync_status.set_text(f"Script introuvable : {sync_sh}")
            return
        if self.theme_engine.dry_run or os.environ.get("PROJECT_K_DRY_RUN") == "1":
            self.lbl_pk_sync_status.set_text("DRY-RUN : synchronisation Project_K simulée.")
            return
        cmd = ["kitty", "-e", "bash", str(sync_sh)] if shutil.which("kitty") else ["sh", "-c", f"bash '{sync_sh}' --no-pause"]
        try:
            subprocess.Popen(cmd, start_new_session=True)
            self.lbl_status.set_text("synchronisation Project_K lancée")
        except OSError as exc:
            self.lbl_pk_sync_status.set_text(f"Impossible de lancer la synchro : {exc}")

    def _read_local_git_status(self) -> str:
        try:
            br = subprocess.run(
                ["git", "-C", str(PROJECT_ROOT), "rev-parse", "--abbrev-ref", "HEAD"],
                capture_output=True,
                text=True,
                timeout=1.5,
            )
            sha = subprocess.run(
                ["git", "-C", str(PROJECT_ROOT), "rev-parse", "--short", "HEAD"],
                capture_output=True,
                text=True,
                timeout=1.5,
            )
            if br.returncode == 0 and sha.returncode == 0:
                return f"Version locale : {br.stdout.strip()} · {sha.stdout.strip()}"
        except Exception:
            pass
        return "Dépôt Git local non détecté"

    def _check_pk_git_updates_async(self) -> None:
        sync_sh = PROJECT_ROOT / "install" / "sync-project-k.sh"
        if not sync_sh.is_file():
            self.lbl_pk_sync_status.set_text("Script sync-project-k.sh manquant.")
            return
        self.btn_pk_sync_check.set_sensitive(False)
        self.lbl_pk_sync_status.set_text("Vérification GitHub en cours...")

        def _do() -> str:
            if self.theme_engine.dry_run or os.environ.get("PROJECT_K_DRY_RUN") == "1":
                return "UP_TO_DATE main dryrun"
            try:
                p = subprocess.run(["bash", str(sync_sh), "--check"], capture_output=True, text=True, timeout=14.0)
                return (p.stdout or p.stderr or "").strip()
            except Exception as exc:
                return f"ERROR {exc}"

        def _done(raw: str) -> None:
            self.btn_pk_sync_check.set_sensitive(True)
            lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
            first = lines[0] if lines else ""
            parts = first.split()
            if first.startswith("UP_TO_DATE") and len(parts) >= 3:
                self.lbl_pk_sync_status.set_text(f"À jour avec GitHub ({parts[1]} · {parts[2]})")
            elif first.startswith("BEHIND") and len(parts) >= 5:
                extra = f"\nDernier : {lines[1]}" if len(lines) > 1 else ""
                self.lbl_pk_sync_status.set_text(
                    f"{parts[1]} mise(s) à jour disponibles sur GitHub ({parts[3]} -> {parts[4]}){extra}"
                )
            elif first.startswith("OFFLINE") and len(parts) >= 3:
                self.lbl_pk_sync_status.set_text(f"Hors ligne — version locale {parts[1]} · {parts[2]}")
            else:
                self.lbl_pk_sync_status.set_text(first or "Impossible de vérifier GitHub.")

        self._run_bg(_do, _done)

    def _refresh_system_async(self, force: bool = True) -> None:
        if not self._should_refresh("system", force=force):
            return

        def _read() -> Tuple[int, str]:
            return (get_ram_percent(), self._read_local_git_status())

        def _apply(res: Tuple[int, str]) -> None:
            ram, git_txt = res
            self.lbl_sys_info.set_text(
                f"Édition installée : {self._sys_edition} (fixée à l'installation)   |   RAM : {ram}%"
            )
            if hasattr(self, "lbl_pk_sync_status"):
                self.lbl_pk_sync_status.set_text(git_txt)

        self._run_bg(_read, _apply)

    def _wall_cfg_path(self) -> Path:
        env_p = os.environ.get("PROJECT_K_WALL_CFG_PATH", "").strip()
        if env_p:
            return Path(os.path.expanduser(env_p))
        return self._wall_mod.WALL_CFG_PATH

    def _get_active_hypr_ws(self) -> int:
        if os.environ.get("PROJECT_K_DRY_RUN") == "1":
            return 1
        sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "").strip()
        if not sig:
            return 1
        import json as _json
        import socket as _socket

        xdg = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}").strip()
        for base in (Path(xdg) / "hypr" / sig, Path("/tmp/hypr") / sig):
            spath = base / ".socket.sock"
            if not spath.exists():
                continue
            try:
                with _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM) as s:
                    s.settimeout(0.08)
                    s.connect(str(spath))
                    s.sendall(b"j/activeworkspace")
                    raw = s.recv(4096).decode("utf-8", errors="ignore").strip()
                if raw:
                    return max(1, int(_json.loads(raw).get("id", 1)))
            except Exception:
                continue
        return 1

    # ── Vignettes avec cache RAM + Disque + chargement asynchrone ───────
    def _file_sig(self, wp: Path) -> Tuple[str, int]:
        norm = self._wall_mod._norm_wall_path(wp)
        try:
            mtime_ns = int(wp.stat().st_mtime_ns)
        except OSError:
            mtime_ns = 0
        return (norm, mtime_ns)

    def _thumb_disk_path(self, norm: str, mtime_ns: int, w: int, h: int) -> Path:
        digest = hashlib.sha1(norm.encode("utf-8", errors="ignore")).hexdigest()[:12]
        return THUMB_CACHE_DIR / f"{digest}_{mtime_ns}_{w}x{h}.jpg"

    def _cache_put_thumb(self, key: Tuple[str, int, int, int], pb: Any) -> None:
        if len(self._thumb_cache) >= _THUMB_CACHE_MAX:
            try:
                self._thumb_cache.pop(next(iter(self._thumb_cache)))
            except StopIteration:
                pass
        self._thumb_cache[key] = pb

    def _load_thumb_pixbuf(self, wp: Path, w: int, h: int) -> Any:
        norm, mtime_ns = self._file_sig(wp)
        key = (norm, mtime_ns, w, h)
        cached = self._thumb_cache.get(key)
        if cached is not None:
            return cached

        dry_run = os.environ.get("PROJECT_K_DRY_RUN") == "1"
        disk_p = self._thumb_disk_path(norm, mtime_ns, w, h)
        if not dry_run and disk_p.is_file():
            try:
                pb = GdkPixbuf.Pixbuf.new_from_file(str(disk_p))
                self._cache_put_thumb(key, pb)
                return pb
            except Exception:
                pass

        pb = None
        try:
            pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(wp), w, h, True)
        except Exception:
            try:
                import io
                from PIL import Image

                with Image.open(str(wp)) as im:
                    im = im.convert("RGBA")
                    im.thumbnail((w, h))
                    buf = io.BytesIO()
                    im.save(buf, format="PNG")
                loader = GdkPixbuf.PixbufLoader.new_with_type("png")
                loader.write(buf.getvalue())
                loader.close()
                pb = loader.get_pixbuf()
            except Exception:
                return None

        if pb is not None:
            self._cache_put_thumb(key, pb)
            if not dry_run and mtime_ns > 0:
                try:
                    THUMB_CACHE_DIR.mkdir(parents=True, exist_ok=True)
                    tmp_p = disk_p.with_suffix(f".tmp.{threading.get_ident()}")
                    pb.savev(str(tmp_p), "jpeg", ["quality"], ["85"])
                    os.replace(tmp_p, disk_p)
                except Exception:
                    try:
                        tmp_p.unlink(missing_ok=True)
                    except Exception:
                        pass
        return pb

    def _extract_accent_cached(self, wp: Path) -> str:
        norm, mtime_ns = self._file_sig(wp)
        ckey = (norm, mtime_ns)
        if ckey in self._accent_cache:
            return self._accent_cache[ckey]
        src = wp
        if os.environ.get("PROJECT_K_DRY_RUN") != "1":
            disk_thumb = self._thumb_disk_path(norm, mtime_ns, 156, 88)
            if disk_thumb.is_file():
                src = disk_thumb
        col = self._wall_mod.extract_dominant_accent(src)
        self._accent_cache[ckey] = col
        return col

    def _load_thumbs_async(self, gen: int, is_drawer: bool, items: List[Tuple[Path, int, int, Gtk.Image, Optional[List[Any]]]]) -> None:
        if not items:
            return

        def _worker() -> None:
            batch: List[Tuple[Gtk.Image, Any, Optional[List[Any]]]] = []

            def _flush(b: List[Tuple[Gtk.Image, Any, Optional[List[Any]]]]) -> bool:
                if self._destroyed:
                    return False
                cur_gen = self._drawer_thumb_gen if is_drawer else self._thumb_gen
                if cur_gen != gen:
                    return False
                for img_w, pb_obj, drag_ref in b:
                    if drag_ref is not None:
                        drag_ref[0] = pb_obj
                    img_w.set_from_pixbuf(pb_obj)
                    img_w.show()
                return False

            for wp, tw, th, img_w, drag_ref in items:
                if self._destroyed:
                    return
                cur_gen = self._drawer_thumb_gen if is_drawer else self._thumb_gen
                if cur_gen != gen:
                    return
                pb = self._load_thumb_pixbuf(wp, tw, th)
                if pb is None:
                    continue
                batch.append((img_w, pb, drag_ref))
                if len(batch) >= 4:
                    payload = batch
                    batch = []
                    GLib.idle_add(_flush, payload)
            if batch:
                GLib.idle_add(_flush, batch)
            try:
                from app.pk_mem import trim_process_memory

                trim_process_memory()
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _sync_accent_ui(self, ac: str, sc: str) -> None:
        cur_acc = ac.lower()
        for hx, b in getattr(self, "_accent_btns", {}).items():
            ctx = b.get_style_context()
            ctx.remove_class("pk-tag-active")
            ctx.remove_class("pk-tag")
            ctx.add_class("pk-tag-active" if hx == cur_acc else "pk-tag")
        if hasattr(self, "entry_accent"):
            self.entry_accent.set_text(cur_acc)
        for attr in ("scale_vol", "scale_bal", "scale_mic", "scale_sens", "scale_op", "sw_overamp", "sw_dnd", "sw_lh", "sw_nat", "sw_tap", "sw_auto_adapt", "sw_music_viz"):
            w = getattr(self, attr, None)
            if w is not None and hasattr(w, "set_theme_colors"):
                w.set_theme_colors(ac, sc)

    def _set_accent(self, hex_color: str, secondary: Optional[str]) -> None:
        clean = (hex_color or "").strip()
        if not clean.startswith("#"):
            clean = "#" + clean
        self.lbl_status.set_text(f"accent : {clean}...")

        def _do() -> Tuple[str, str]:
            self.theme_engine.set_accent_color(clean, secondary=secondary)
            theme = self.theme_engine.get_active_theme()
            return (theme["colors"].get("accent", clean), theme["colors"].get("accent_secondary", "#ff4b2b"))

        def _done(_res: Tuple[str, str]) -> None:
            self._apply_css()
            self.on_theme_changed()
            self.lbl_status.set_text(f"accent : {self.theme_engine.get_accent_color()}")
            self.queue_draw()

        self._run_bg(_do, _done)

    def _set_window_rounding_mode(self, mode: str) -> None:
        for k, b in (("sharp", getattr(self, "btn_round_sharp", None)), ("rounded", getattr(self, "btn_round_soft", None))):
            if b is None:
                continue
            ctx = b.get_style_context()
            ctx.remove_class("pk-tag-active")
            ctx.remove_class("pk-tag")
            ctx.add_class("pk-tag-active" if k == mode else "pk-tag")

        def _done(eff: str) -> None:
            self._apply_css()
            for k, b in (("sharp", getattr(self, "btn_round_sharp", None)), ("rounded", getattr(self, "btn_round_soft", None))):
                if b is None:
                    continue
                ctx = b.get_style_context()
                ctx.remove_class("pk-tag-active")
                ctx.remove_class("pk-tag")
                ctx.add_class("pk-tag-active" if k == eff else "pk-tag")
            self.lbl_status.set_text(f"coins : {'arrondis 12 px' if eff == 'rounded' else 'angles nets'}")
            self.queue_draw()

        self._run_bg(
            lambda: self.theme_engine.set_window_rounding_mode(mode, reload=not self.theme_engine.dry_run),
            _done,
        )

    def _set_theme(self, tid: str) -> None:
        for k, b in getattr(self, "_theme_btns", {}).items():
            ctx = b.get_style_context()
            ctx.remove_class("pk-tag-active")
            ctx.remove_class("pk-tag")
            ctx.add_class("pk-tag-active" if k == tid else "pk-tag")
        self.lbl_status.set_text(f"thème : {tid}...")

        def _do() -> None:
            self.theme_engine.set_active_theme(tid)
            if not self.theme_engine.dry_run:
                try:
                    wcfg = self._wall_mod.load_wallpaper_config()
                    if wcfg.get("mode") in ("wireframe", "cosmic"):
                        self._wall_mod.apply_wallpaper(wcfg["mode"], "")
                except Exception:
                    pass

        def _done(_r: Any) -> None:
            self._apply_css()
            self.on_theme_changed()
            self.lbl_status.set_text(f"thème : {tid}")
            self.queue_draw()

        self._run_bg(_do, _done)

    def on_theme_changed(self) -> None:
        theme = self.theme_engine.get_active_theme()
        tid = theme["id"]
        ac = theme["colors"].get("accent", "#38bdf8")
        sc = theme["colors"].get("accent_secondary", "#ff4b2b")
        for k, b in getattr(self, "_theme_btns", {}).items():
            ctx = b.get_style_context()
            ctx.remove_class("pk-tag-active")
            ctx.remove_class("pk-tag")
            ctx.add_class("pk-tag-active" if k == tid else "pk-tag")
        self._sync_accent_ui(ac, sc)

    def _on_opacity_changed(self, scale: Any) -> None:
        pct = int(round(scale.get_value()))
        self.lbl_op_val.set_text(f"{pct}%")
        val = round(pct / 100.0, 2)
        self._debounce(
            "opacity",
            90,
            lambda v=val: self._run_bg(
                lambda: self.theme_engine.set_opacity(v),
                lambda _r: (self._apply_css(), self.queue_draw()),
            ),
        )

    def _sync_gallery_active_state(self, per_ws: bool, active_library: str, active_path: str) -> None:
        norm_act = self._wall_mod._norm_wall_path(active_path) if active_path else ""
        for fname, (card_btn, ck_lbl) in self._folder_tile_widgets.items():
            is_act = per_ws and (active_library == fname)
            ctx = card_btn.get_style_context()
            ctx.remove_class("pk-tag-active")
            ctx.remove_class("pk-tag")
            ctx.add_class("pk-tag-active" if is_act else "pk-tag")
            ck_lbl.set_visible(is_act)
        for wp_norm, (card_btn, _ov, badge_lbl) in self._wall_tile_widgets.items():
            is_act = (not per_ws) and bool(norm_act) and (wp_norm == norm_act)
            ctx = card_btn.get_style_context()
            ctx.remove_class("pk-tag-active")
            ctx.remove_class("pk-tag")
            ctx.add_class("pk-tag-active" if is_act else "pk-tag")
            badge_lbl.set_visible(is_act)

    def _set_wallpaper(self, mode: str, path: str) -> None:
        cfg_p = self._wall_cfg_path()
        wcfg_prev = self._wall_mod.load_wallpaper_config(cfg_p)
        auto_adapt = bool(wcfg_prev.get("auto_adapt", True))
        self._wall_mod.save_wallpaper_config(
            mode,
            path,
            cfg_path=cfg_p,
            auto_adapt=auto_adapt,
            active_library="",
            per_workspace=False,
        )
        for m, b in self._wall_btns.items():
            ctx = b.get_style_context()
            ctx.remove_class("pk-tag-active")
            ctx.remove_class("pk-tag")
            ctx.add_class("pk-tag-active" if m == mode else "pk-tag")
        self.lbl_wall_path.set_text(path if (mode in ("image", "video") and path) else "PNG / JPG / WEBP / MP4 / GIF")

        if self._wall_tile_widgets or self._folder_tile_widgets:
            self._sync_gallery_active_state(False, "", path if mode in ("image", "video") else "")
        elif hasattr(self, "wall_flow"):
            self._rebuild_wallpaper_gallery()

        if self.theme_engine.dry_run:
            if auto_adapt and mode == "image" and path:
                try:
                    col = self._extract_accent_cached(Path(os.path.expanduser(path)))
                    self._set_accent(col, None)
                    self.lbl_status.set_text(f"fond d'écran : {mode} · accent auto {col}")
                except Exception:
                    self.lbl_status.set_text(f"fond d'écran : {mode}")
            else:
                self.lbl_status.set_text(f"fond d'écran : {mode}")
            return

        self.lbl_status.set_text(f"application du fond ({mode})...")

        def _do() -> Optional[str]:
            # apply_wallpaper gère déjà extract_dominant_accent + set_accent_color(reload=True)
            self._wall_mod.apply_wallpaper(mode, path)
            if auto_adapt and mode == "image" and path:
                try:
                    self.theme_engine.load_settings()
                    return self.theme_engine.get_accent_color()
                except Exception:
                    return None
            return None

        def _done(col: Optional[str]) -> None:
            if col:
                self._apply_css()
                self.on_theme_changed()
                self.lbl_status.set_text(f"fond d'écran : {mode} · accent auto {col}")
            else:
                self.lbl_status.set_text(f"fond d'écran : {mode}")
            self.queue_draw()

        self._run_bg(_do, _done)

    def _open_wallpicker(self) -> None:
        wp = PROJECT_ROOT / "overlay-os" / "wallpaper" / "pk-wallpicker.py"
        if wp.is_file() and not self.theme_engine.dry_run:
            subprocess.Popen(
                [sys.executable, str(wp)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            self.lbl_status.set_text("carrousel thèmes & fonds lancé (Super+W)")

    def _toggle_auto_adapt(self, enabled: bool) -> None:
        cfg_p = self._wall_cfg_path()
        wcfg = self._wall_mod.load_wallpaper_config(cfg_p)
        self._wall_mod.save_wallpaper_config(wcfg["mode"], wcfg["path"], cfg_path=cfg_p, auto_adapt=bool(enabled))
        if enabled and wcfg.get("mode") == "image" and wcfg.get("path"):
            p = Path(os.path.expanduser(str(wcfg["path"])))
            self._run_bg(
                lambda: self._extract_accent_cached(p),
                lambda col: (self._set_accent(col, None), self.lbl_status.set_text(f"adaptation auto ON · accent {col}")),
            )
        else:
            self.lbl_status.set_text("adaptation auto : ON" if enabled else "adaptation auto : OFF")

    def _set_fx_style(self, style: str) -> None:
        if style not in ("cyber_scan", "minimal_frame", "off"):
            style = "cyber_scan"
        for fid, bf in getattr(self, "_fx_style_btns", {}).items():
            ctx = bf.get_style_context()
            ctx.remove_class("pk-tag-active")
            ctx.remove_class("pk-tag")
            ctx.add_class("pk-tag-active" if fid == style else "pk-tag")
        labels = {"cyber_scan": "Scan Cyber", "minimal_frame": "Cadre Minimal", "off": "Désactivée"}
        self.lbl_status.set_text(f"animation fenêtres : {labels[style]}")
        self._update_bar_cfg(fx_style=style, ascii_fx_enabled=(style != "off"), restart_bar=False)
        fx_bin = PROJECT_ROOT / "native" / "bin" / "pk-fx"
        if not self.theme_engine.dry_run and os.environ.get("WAYLAND_DISPLAY"):
            def _notify_fx() -> None:
                shelld_chk = subprocess.run(["pgrep", "-x", "pk-shelld"], capture_output=True)
                if shelld_chk.returncode == 0:
                    subprocess.run(["pkill", "-USR1", "-x", "pk-shelld"], capture_output=True)
                elif fx_bin.exists():
                    chk = subprocess.run(["pgrep", "-x", "pk-fx"], capture_output=True)
                    if chk.returncode != 0:
                        subprocess.Popen([str(fx_bin)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

            self._run_bg(_notify_fx)

    def _toggle_ascii_fx(self, enabled: bool) -> None:
        self._set_fx_style("cyber_scan" if enabled else "off")

    def _extract_drag_wall_path(self, selection_data: Any) -> str:
        try:
            raw = selection_data.get_text() or ""
        except Exception:
            raw = ""
        raw = str(raw).strip()
        if raw.startswith("pk-wall:"):
            return raw[len("pk-wall:"):].strip()
        return ""

    @staticmethod
    def compute_drag_autoscroll_delta(
        rel_y: float,
        view_h: float,
        margin: float = 68.0,
        max_step: float = 22.0,
    ) -> float:
        """Calcule le décalage vertical d'auto-scroll pendant un drag de fond d'écran."""
        if view_h <= 0.0 or margin <= 0.0:
            return 0.0
        if 0.0 <= rel_y < margin:
            ratio = (margin - rel_y) / margin
            return -(5.0 + (max_step - 5.0) * max(0.0, min(1.0, ratio)))
        if (view_h - margin) < rel_y <= view_h:
            ratio = (rel_y - (view_h - margin)) / margin
            return 5.0 + (max_step - 5.0) * max(0.0, min(1.0, ratio))
        return 0.0

    def _start_wall_drag_autoscroll(self) -> None:
        if self._wall_drag_scroll_id or self._destroyed:
            return
        self._wall_drag_scroll_id = GLib.timeout_add(24, self._tick_wall_drag_autoscroll)

    def _stop_wall_drag_autoscroll(self) -> None:
        tid = getattr(self, "_wall_drag_scroll_id", 0)
        if tid:
            try:
                GLib.source_remove(tid)
            except Exception:
                pass
            self._wall_drag_scroll_id = 0

    def _tick_wall_drag_autoscroll(self) -> bool:
        if self._destroyed or not hasattr(self, "main_scroll"):
            self._wall_drag_scroll_id = 0
            return False
        sc = self.main_scroll
        gdk_win = sc.get_window()
        disp = sc.get_display()
        if gdk_win is None or disp is None:
            return True
        seat = disp.get_default_seat()
        dev = seat.get_pointer() if seat is not None else None
        if dev is None:
            return True
        _ok, _px, py, _mask = gdk_win.get_device_position(dev)
        view_h = float(sc.get_allocated_height())
        delta = self.compute_drag_autoscroll_delta(float(py), view_h)
        if abs(delta) > 0.1:
            vadj = sc.get_vadjustment()
            if vadj is not None:
                upper = max(vadj.get_lower(), vadj.get_upper() - vadj.get_page_size())
                nxt = max(vadj.get_lower(), min(upper, vadj.get_value() + delta))
                if abs(nxt - vadj.get_value()) > 0.1:
                    vadj.set_value(nxt)
        return True

    def _wire_wall_drop_highlight(self, widget: Gtk.Widget) -> None:
        def _on_motion(_w: Gtk.Widget, ctx: Any, _x: int, _y: int, ts: int) -> bool:
            widget.get_style_context().add_class("pk-wall-drop-hover")
            Gdk.drag_status(ctx, Gdk.DragAction.MOVE, ts)
            return True

        def _on_leave(_w: Gtk.Widget, _ctx: Any, _ts: int) -> None:
            widget.get_style_context().remove_class("pk-wall-drop-hover")

        widget.connect("drag-motion", _on_motion)
        widget.connect("drag-leave", _on_leave)

    def _rebuild_wallpaper_gallery(self) -> None:
        self._thumb_gen += 1
        gen = self._thumb_gen
        self._wall_tile_widgets.clear()
        self._folder_tile_widgets.clear()
        for ch in self.wall_flow.get_children():
            self.wall_flow.remove(ch)

        dry_run = os.environ.get("PROJECT_K_DRY_RUN") == "1"
        pending_thumbs: List[Tuple[Path, int, int, Gtk.Image, Optional[List[Any]]]] = []

        cfg_p = self._wall_cfg_path()
        wcfg = self._wall_mod.load_wallpaper_config(cfg_p)
        libs = wcfg.get("libraries") if isinstance(wcfg.get("libraries"), dict) else {}
        act_lib = str(wcfg.get("active_library") or "")
        per_ws = bool(wcfg.get("per_workspace", False))
        active_path = ""
        if wcfg.get("mode") in ("image", "video") and wcfg.get("path"):
            active_path = self._wall_mod._norm_wall_path(wcfg["path"])

        grouped_paths: set[str] = set()
        folder_entries: List[tuple[str, List[str]]] = []
        for fname, fpaths in libs.items():
            clean_list = [str(p) for p in (fpaths or []) if str(p).strip()]
            if not clean_list:
                continue
            folder_entries.append((str(fname), clean_list))
            for p in clean_list:
                grouped_paths.add(self._wall_mod._norm_wall_path(p))

        # A. Tuiles Dossiers (mosaïque 2x2)
        for fname, fpaths in folder_entries:
            is_active_folder = per_ws and (act_lib == fname)
            card_btn = Gtk.Button()
            card_btn.set_size_request(164, 96)
            card_btn.get_style_context().add_class("pk-tag-active" if is_active_folder else "pk-tag")
            card_btn.set_tooltip_text(
                f"Dossier « {fname} » ({len(fpaths)} images) — Clic : appliquer en rotation B1→B{len(fpaths)} · Dépose une image ici pour l'ajouter"
            )
            card_btn.connect("clicked", lambda *_a, n=fname: self._activate_wall_folder(n))

            grid = Gtk.Grid()
            grid.set_row_spacing(2)
            grid.set_column_spacing(2)
            grid.set_row_homogeneous(True)
            grid.set_column_homogeneous(True)
            for idx in range(4):
                row_i, col_i = divmod(idx, 2)
                cell = Gtk.Box()
                cell.set_size_request(74, 34)
                if idx < len(fpaths):
                    if idx == 3 and len(fpaths) > 4:
                        extra = Gtk.Label(label=f"+{len(fpaths) - 3}")
                        extra.get_style_context().add_class("pk-accent")
                        cell.pack_start(extra, True, True, 0)
                    else:
                        fp = Path(os.path.expanduser(fpaths[idx]))
                        norm, mtime_ns = self._file_sig(fp)
                        pb_ram = self._thumb_cache.get((norm, mtime_ns, 74, 34))
                        if pb_ram is not None or dry_run:
                            pb = pb_ram if pb_ram is not None else self._load_thumb_pixbuf(fp, 74, 34)
                            if pb is not None:
                                cell.pack_start(Gtk.Image.new_from_pixbuf(pb), True, True, 0)
                            else:
                                lf = Gtk.Label(label=f"B{idx + 1}")
                                lf.get_style_context().add_class("pk-muted")
                                cell.pack_start(lf, True, True, 0)
                        else:
                            img_slot = Gtk.Image()
                            cell.pack_start(img_slot, True, True, 0)
                            pending_thumbs.append((fp, 74, 34, img_slot, None))
                grid.attach(cell, col_i, row_i, 1, 1)

            card_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            card_box.pack_start(grid, True, True, 0)
            bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            bar.get_style_context().add_class("pk-wall-folder-bar")
            lbl_f = Gtk.Label(label=f"◫ {fname} · {len(fpaths)}", xalign=0)
            lbl_f.set_ellipsize(Pango.EllipsizeMode.END)
            lbl_f.set_max_width_chars(16)
            bar.pack_start(lbl_f, True, True, 0)
            ck = Gtk.Label(label="✓")
            ck.get_style_context().add_class("pk-accent")
            ck.set_no_show_all(True)
            ck.set_visible(is_active_folder)
            bar.pack_end(ck, False, False, 0)
            card_box.pack_end(bar, False, False, 0)
            card_btn.add(card_box)

            self._folder_tile_widgets[fname] = (card_btn, ck)

            card_btn.drag_dest_set(
                Gtk.DestDefaults.ALL,
                self._dnd_targets,
                Gdk.DragAction.MOVE | Gdk.DragAction.COPY,
            )
            self._wire_wall_drop_highlight(card_btn)

            def _on_folder_drop(_w: Gtk.Widget, ctx: Any, _x: int, _y: int, sel: Any, _info: int, ts: int, fn: str = fname) -> None:
                _w.get_style_context().remove_class("pk-wall-drop-hover")
                src = self._extract_drag_wall_path(sel)
                ok = bool(src) and self._on_drop_onto_folder(src, fn)
                Gtk.drag_finish(ctx, ok, False, ts)

            card_btn.connect("drag-data-received", _on_folder_drop)

            ov = Gtk.Overlay()
            ov.add(card_btn)
            btn_edit = Gtk.Button(label="✎")
            btn_edit.set_halign(Gtk.Align.END)
            btn_edit.set_valign(Gtk.Align.START)
            btn_edit.set_margin_top(4)
            btn_edit.set_margin_end(4)
            btn_edit.set_tooltip_text(f"Modifier l'ordre ou renommer « {fname} »")
            btn_edit.get_style_context().add_class("pk-ghost")
            btn_edit.connect("clicked", lambda *_a, n=fname: self._toggle_folder_drawer(n))
            ov.add_overlay(btn_edit)
            self.wall_flow.add(ov)

        # B. Tuiles Images / Vidéos autonomes
        items = self._wall_mod.list_gallery_wallpapers()
        standalone_items = [wp for wp in items if self._wall_mod._norm_wall_path(wp) not in grouped_paths]

        if not folder_entries and not standalone_items:
            lbl_empty = Gtk.Label(
                label="Aucun fond importé — clique sur « + Ajouter une image... »",
                xalign=0,
            )
            lbl_empty.get_style_context().add_class("pk-muted")
            self.wall_flow.add(lbl_empty)
            self.wall_flow.show_all()
            self._rebuild_folder_drawer()
            return

        video_exts = getattr(self._wall_mod, "VIDEO_EXTS", {".mp4", ".webm", ".mkv", ".gif"})
        for wp in standalone_items[:24]:
            wp_norm = self._wall_mod._norm_wall_path(wp)
            is_active = (not per_ws) and (wp_norm == active_path)
            is_video = wp.suffix.lower() in video_exts

            card_btn = Gtk.Button()
            card_btn.set_size_request(164, 96)
            card_btn.get_style_context().add_class("pk-tag-active" if is_active else "pk-tag")
            card_btn.set_tooltip_text(
                wp.name if is_video else f"{wp.name} — Glisse sur une autre image pour créer un dossier"
            )
            card_btn.connect(
                "clicked",
                lambda *_a, p=wp, vid=is_video: self._set_wallpaper("video" if vid else "image", str(p)),
            )

            ov = Gtk.Overlay()
            if is_video:
                vb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
                vb.set_halign(Gtk.Align.CENTER)
                vb.set_valign(Gtk.Align.CENTER)
                vb.pack_start(Gtk.Label(label="▶ VIDÉO"), False, False, 0)
                ln = Gtk.Label(label=wp.name)
                ln.set_ellipsize(Pango.EllipsizeMode.END)
                ln.set_max_width_chars(18)
                ln.get_style_context().add_class("pk-muted")
                vb.pack_start(ln, False, False, 0)
                card_btn.add(vb)
            else:
                norm, mtime_ns = self._file_sig(wp)
                pb_ram = self._thumb_cache.get((norm, mtime_ns, 156, 88))
                drag_ref: List[Any] = [pb_ram]
                if pb_ram is not None or dry_run:
                    thumb_pb = pb_ram if pb_ram is not None else self._load_thumb_pixbuf(wp, 156, 88)
                    drag_ref[0] = thumb_pb
                    if thumb_pb is not None:
                        card_btn.add(Gtk.Image.new_from_pixbuf(thumb_pb))
                    else:
                        ln = Gtk.Label(label=wp.name)
                        ln.set_ellipsize(Pango.EllipsizeMode.END)
                        ln.set_max_width_chars(18)
                        card_btn.add(ln)
                else:
                    img_slot = Gtk.Image()
                    img_slot.set_size_request(156, 88)
                    card_btn.add(img_slot)
                    pending_thumbs.append((wp, 156, 88, img_slot, drag_ref))

                card_btn.drag_source_set(
                    Gdk.ModifierType.BUTTON1_MASK,
                    self._dnd_targets,
                    Gdk.DragAction.MOVE | Gdk.DragAction.COPY,
                )

                def _on_drag_begin(_w: Gtk.Widget, ctx: Any, dref: List[Any] = drag_ref) -> None:
                    self._start_wall_drag_autoscroll()
                    pb_icon = dref[0]
                    if pb_icon is not None:
                        try:
                            Gtk.drag_set_icon_pixbuf(
                                ctx,
                                pb_icon,
                                pb_icon.get_width() // 2,
                                pb_icon.get_height() // 2,
                            )
                        except Exception:
                            pass

                def _on_drag_end(_w: Gtk.Widget, _ctx: Any) -> None:
                    self._stop_wall_drag_autoscroll()

                def _on_drag_get(_w: Gtk.Widget, _ctx: Any, sel: Any, _info: int, _ts: int, path_s: str = wp_norm) -> None:
                    sel.set_text(f"pk-wall:{path_s}", -1)

                card_btn.connect("drag-begin", _on_drag_begin)
                card_btn.connect("drag-end", _on_drag_end)
                card_btn.connect("drag-data-get", _on_drag_get)

                card_btn.drag_dest_set(
                    Gtk.DestDefaults.ALL,
                    self._dnd_targets,
                    Gdk.DragAction.MOVE | Gdk.DragAction.COPY,
                )
                self._wire_wall_drop_highlight(card_btn)

                def _on_img_drop(_w: Gtk.Widget, ctx: Any, _x: int, _y: int, sel: Any, _info: int, ts: int, dst_s: str = wp_norm) -> None:
                    _w.get_style_context().remove_class("pk-wall-drop-hover")
                    src = self._extract_drag_wall_path(sel)
                    ok = bool(src) and src != dst_s and self._on_drop_image_on_image(src, dst_s)
                    Gtk.drag_finish(ctx, ok, False, ts)

                card_btn.connect("drag-data-received", _on_img_drop)

            ov.add(card_btn)

            btn_del = Gtk.Button(label="×")
            btn_del.set_halign(Gtk.Align.END)
            btn_del.set_valign(Gtk.Align.START)
            btn_del.set_margin_top(4)
            btn_del.set_margin_end(4)
            btn_del.set_tooltip_text(f"Supprimer {wp.name} de la galerie")
            btn_del.get_style_context().add_class("pk-ghost")
            btn_del.connect("clicked", lambda *_a, p=wp: self._delete_gallery_wallpaper(p))
            ov.add_overlay(btn_del)

            badge = Gtk.Label(label="✓")
            badge.set_halign(Gtk.Align.END)
            badge.set_valign(Gtk.Align.END)
            badge.set_margin_bottom(6)
            badge.set_margin_end(6)
            badge.get_style_context().add_class("pk-accent")
            badge.set_no_show_all(True)
            badge.set_visible(is_active)
            ov.add_overlay(badge)

            self._wall_tile_widgets[wp_norm] = (card_btn, ov, badge)
            self.wall_flow.add(ov)

        self.wall_flow.show_all()
        self._rebuild_folder_drawer()
        if pending_thumbs:
            self._load_thumbs_async(gen, False, pending_thumbs)

    def _rebuild_folder_drawer(self) -> None:
        if not hasattr(self, "folder_drawer"):
            return
        self._drawer_thumb_gen += 1
        dgen = self._drawer_thumb_gen
        for ch in self.folder_drawer.get_children():
            self.folder_drawer.remove(ch)
        wcfg = self._wall_mod.load_wallpaper_config(self._wall_cfg_path())
        libs = wcfg.get("libraries") if isinstance(wcfg.get("libraries"), dict) else {}
        fname = self._open_wall_folder
        if not fname or fname not in libs:
            self._open_wall_folder = ""
            self.folder_drawer.hide()
            return
        fpaths = list(libs.get(fname) or [])
        dry_run = os.environ.get("PROJECT_K_DRY_RUN") == "1"
        pending_drawer: List[Tuple[Path, int, int, Gtk.Image, Optional[List[Any]]]] = []

        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.entry_folder_rename = Gtk.Entry()
        self.entry_folder_rename.set_text(fname)
        self.entry_folder_rename.get_style_context().add_class("pk-minimal-entry")
        self.entry_folder_rename.connect("activate", lambda *_: self._rename_open_wall_folder())
        hdr.pack_start(self.entry_folder_rename, True, True, 0)

        b_ren = Gtk.Button(label="Renommer")
        b_ren.get_style_context().add_class("pk-tag")
        b_ren.connect("clicked", lambda *_: self._rename_open_wall_folder())
        hdr.pack_start(b_ren, False, False, 0)

        b_use = Gtk.Button(label="✓ Utiliser en fond")
        b_use.get_style_context().add_class("pk-tag-active")
        b_use.connect("clicked", lambda *_a, n=fname: self._activate_wall_folder(n))
        hdr.pack_start(b_use, False, False, 0)

        b_ung = Gtk.Button(label="⇪ Dégrouper")
        b_ung.get_style_context().add_class("pk-tag-danger")
        b_ung.connect("clicked", lambda *_a, n=fname: self._dissolve_wall_folder(n))
        hdr.pack_start(b_ung, False, False, 0)

        b_cls = Gtk.Button(label="×")
        b_cls.get_style_context().add_class("pk-ghost")
        b_cls.connect("clicked", lambda *_: self._toggle_folder_drawer(""))
        hdr.pack_end(b_cls, False, False, 0)
        self.folder_drawer.pack_start(hdr, False, False, 0)

        lbl_info = Gtk.Label(
            label=f"Rotation cyclique : Bureau 1 → {len(fpaths)} (puis répétition automatique sur les bureaux suivants)",
            xalign=0,
        )
        lbl_info.get_style_context().add_class("pk-muted")
        self.folder_drawer.pack_start(lbl_info, False, False, 0)

        flow = Gtk.FlowBox()
        flow.set_selection_mode(Gtk.SelectionMode.NONE)
        flow.set_column_spacing(6)
        flow.set_row_spacing(6)
        flow.set_max_children_per_line(4)
        for idx, lp in enumerate(fpaths):
            item_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            fp = Path(os.path.expanduser(str(lp)))
            ov = Gtk.Overlay()
            norm, mtime_ns = self._file_sig(fp)
            pb_ram = self._thumb_cache.get((norm, mtime_ns, 96, 54))
            if pb_ram is not None or dry_run:
                pb = pb_ram if pb_ram is not None else self._load_thumb_pixbuf(fp, 96, 54)
                if pb is not None:
                    ov.add(Gtk.Image.new_from_pixbuf(pb))
                else:
                    lf = Gtk.Label(label=fp.name)
                    lf.set_ellipsize(Pango.EllipsizeMode.END)
                    lf.set_max_width_chars(12)
                    ov.add(lf)
            else:
                img_slot = Gtk.Image()
                img_slot.set_size_request(96, 54)
                ov.add(img_slot)
                pending_drawer.append((fp, 96, 54, img_slot, None))

            b_ws = Gtk.Label(label=f"B{idx + 1}")
            b_ws.get_style_context().add_class("pk-wall-ws-badge")
            b_ws.set_halign(Gtk.Align.START)
            b_ws.set_valign(Gtk.Align.START)
            b_ws.set_margin_top(2)
            b_ws.set_margin_start(2)
            ov.add_overlay(b_ws)
            item_box.pack_start(ov, False, False, 0)

            ctrl = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
            b_l = Gtk.Button(label="◀")
            b_l.get_style_context().add_class("pk-ghost")
            b_l.set_sensitive(idx > 0)
            b_l.connect("clicked", lambda *_a, n=fname, i=idx: self._reorder_wall_folder(n, i, -1))
            b_r = Gtk.Button(label="▶")
            b_r.get_style_context().add_class("pk-ghost")
            b_r.set_sensitive(idx < len(fpaths) - 1)
            b_r.connect("clicked", lambda *_a, n=fname, i=idx: self._reorder_wall_folder(n, i, 1))
            b_rm = Gtk.Button(label="×")
            b_rm.get_style_context().add_class("pk-ghost")
            b_rm.set_tooltip_text("Retirer du dossier (l'image reste dans la galerie)")
            b_rm.connect("clicked", lambda *_a, n=fname, p=str(lp): self._remove_from_wall_folder(p, n))
            ctrl.pack_start(b_l, True, True, 0)
            ctrl.pack_start(b_r, True, True, 0)
            ctrl.pack_start(b_rm, True, True, 0)
            item_box.pack_start(ctrl, False, False, 0)
            flow.add(item_box)

        self.folder_drawer.pack_start(flow, False, False, 0)
        for ch in self.folder_drawer.get_children():
            ch.show_all()
        self.folder_drawer.show()
        if pending_drawer:
            self._load_thumbs_async(dgen, True, pending_drawer)

    def _toggle_folder_drawer(self, folder_name: str) -> None:
        if not folder_name or self._open_wall_folder == folder_name:
            self._open_wall_folder = ""
        else:
            self._open_wall_folder = folder_name
        self._rebuild_folder_drawer()

    def _on_drop_image_on_image(self, source_path: str, target_path: str) -> bool:
        fname, _cfg = self._wall_mod.merge_wallpapers_into_folder(
            source_path, target_path, cfg_path=self._wall_cfg_path()
        )
        if not fname:
            return False
        self._open_wall_folder = fname
        self.lbl_status.set_text(f"dossier créé : {fname} (B1 → B2) — clique dessus pour l'appliquer")
        self._rebuild_wallpaper_gallery()
        return True

    def _on_drop_onto_folder(self, source_path: str, folder_name: str) -> bool:
        self._wall_mod.add_wallpaper_to_folder(source_path, folder_name, cfg_path=self._wall_cfg_path())
        self._open_wall_folder = folder_name
        self.lbl_status.set_text(f"ajouté au dossier « {folder_name} »")
        self._rebuild_wallpaper_gallery()
        return True

    def _activate_wall_folder(self, folder_name: str) -> None:
        cfg_p = self._wall_cfg_path()
        ws_id = self._get_active_hypr_ws()
        applied = self._wall_mod.activate_wallpaper_folder(
            folder_name,
            ws_id=ws_id,
            cfg_path=cfg_p,
            dry_run=self.theme_engine.dry_run,
        )
        if not applied:
            return
        for _m, b in self._wall_btns.items():
            ctx = b.get_style_context()
            ctx.remove_class("pk-tag-active")
            ctx.remove_class("pk-tag")
            ctx.add_class("pk-tag")
        wcfg = self._wall_mod.load_wallpaper_config(cfg_p)
        n_imgs = len((wcfg.get("libraries") or {}).get(folder_name) or [])
        self.lbl_wall_path.set_text(f"Dossier actif : {folder_name} ({n_imgs} images · B1→B{n_imgs} en boucle)")
        if self._wall_tile_widgets or self._folder_tile_widgets:
            self._sync_gallery_active_state(True, folder_name, "")
        else:
            self._rebuild_wallpaper_gallery()
        self.lbl_status.set_text(f"dossier actif : {folder_name} (bureau {ws_id})")
        if wcfg.get("auto_adapt", True) and not self.theme_engine.dry_run:
            p = Path(os.path.expanduser(applied))
            self._run_bg(
                lambda: self._extract_accent_cached(p),
                lambda col: self._set_accent(col, None) if col else None,
            )

    def _rename_open_wall_folder(self) -> None:
        if not self._open_wall_folder or not hasattr(self, "entry_folder_rename"):
            return
        new_n = self.entry_folder_rename.get_text().strip()
        final_n, _cfg = self._wall_mod.rename_wallpaper_folder(
            self._open_wall_folder, new_n, cfg_path=self._wall_cfg_path()
        )
        self._open_wall_folder = final_n
        self.lbl_status.set_text(f"dossier : {final_n}")
        self._rebuild_wallpaper_gallery()

    def _dissolve_wall_folder(self, folder_name: str) -> None:
        self._wall_mod.dissolve_wallpaper_folder(folder_name, cfg_path=self._wall_cfg_path())
        if self._open_wall_folder == folder_name:
            self._open_wall_folder = ""
        self.lbl_status.set_text(f"dossier dégroupé : {folder_name}")
        self._rebuild_wallpaper_gallery()

    def _remove_from_wall_folder(self, image_path: str, folder_name: str) -> None:
        saved = self._wall_mod.remove_wallpaper_from_folder(
            image_path, folder_name, cfg_path=self._wall_cfg_path()
        )
        if folder_name not in (saved.get("libraries") or {}) and self._open_wall_folder == folder_name:
            self._open_wall_folder = ""
        self.lbl_status.set_text(f"image retirée de « {folder_name} »")
        self._rebuild_wallpaper_gallery()

    def _reorder_wall_folder(self, folder_name: str, index: int, delta: int) -> None:
        cfg_p = self._wall_cfg_path()
        saved = self._wall_mod.reorder_folder_wallpaper(
            folder_name, index, delta, cfg_path=cfg_p
        )
        if saved.get("per_workspace") and saved.get("active_library") == folder_name and not self.theme_engine.dry_run:
            ws_id = self._get_active_hypr_ws()
            self._run_bg(lambda: self._wall_mod.apply_workspace_wallpaper(ws_id, cfg_path=cfg_p, dry_run=False, force=True))
        self._rebuild_wallpaper_gallery()

    def _delete_gallery_wallpaper(self, wp: Path) -> None:
        if self._wall_mod.remove_wallpaper_from_gallery(wp):
            self.lbl_status.set_text(f"supprimé : {wp.name}")
            self._rebuild_wallpaper_gallery()

    def _adapt_accent_to_wallpaper(self) -> None:
        wcfg = self._wall_mod.load_wallpaper_config()
        if wcfg.get("mode") == "image" and wcfg.get("path"):
            p = Path(os.path.expanduser(str(wcfg["path"])))
            self._run_bg(
                lambda: self._extract_accent_cached(p),
                lambda col: (self._set_accent(col, None), self.lbl_status.set_text(f"accent adapté au fond : {col}")),
            )
        else:
            self.lbl_status.set_text("sélectionne d'abord une image de fond")

    def _bar_cfg_path(self) -> Path:
        env_p = os.environ.get("PROJECT_K_BAR_CFG_PATH", "").strip()
        if env_p:
            return Path(os.path.expanduser(env_p))
        return Path.home() / ".config" / "project_k" / "bar.json"

    def _load_bar_cfg(self) -> Dict[str, Any]:
        import json as _json

        defaults: Dict[str, Any] = {
            "style": "floating",
            "position": "top",
            "show_music_visualizer": True,
            "fx_style": "cyber_scan",
            "ascii_fx_enabled": True,
        }
        fp = self._bar_cfg_path()
        try:
            if fp.is_file():
                data = _json.loads(fp.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    defaults.update(data)
        except Exception:
            pass
        if defaults.get("position") == "autohide":
            defaults["position"] = "top"
        return defaults

    def _update_bar_cfg(self, restart_bar: bool = True, **kwargs: Any) -> None:
        import json as _json

        cfg = self._load_bar_cfg()
        cfg.update(kwargs)
        fp = self._bar_cfg_path()
        try:
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(_json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        except OSError:
            pass
        for sid, b in getattr(self, "_bar_style_btns", {}).items():
            ctx = b.get_style_context()
            ctx.remove_class("pk-tag-active")
            ctx.remove_class("pk-tag")
            ctx.add_class("pk-tag-active" if cfg.get("style") == sid else "pk-tag")
        for pid, b in getattr(self, "_bar_pos_btns", {}).items():
            ctx = b.get_style_context()
            ctx.remove_class("pk-tag-active")
            ctx.remove_class("pk-tag")
            ctx.add_class("pk-tag-active" if cfg.get("position") == pid else "pk-tag")
        cur_fx = str(cfg.get("fx_style") or ("off" if not cfg.get("ascii_fx_enabled", True) else "cyber_scan"))
        for fid, b in getattr(self, "_fx_style_btns", {}).items():
            ctx = b.get_style_context()
            ctx.remove_class("pk-tag-active")
            ctx.remove_class("pk-tag")
            ctx.add_class("pk-tag-active" if cur_fx == fid else "pk-tag")
        if restart_bar:
            self.lbl_status.set_text(f"barre : {cfg.get('style')} / {cfg.get('position')}")
            if not self.theme_engine.dry_run and os.environ.get("WAYLAND_DISPLAY"):
                def _reload_bar() -> None:
                    shelld_chk = subprocess.run(["pgrep", "-x", "pk-shelld"], capture_output=True)
                    if shelld_chk.returncode == 0:
                        subprocess.run(["pkill", "-USR1", "-x", "pk-shelld"], capture_output=True)
                    else:
                        bar_py = PROJECT_ROOT / "overlay-os" / "bar" / "pk-bar.py"
                        if bar_py.exists():
                            subprocess.run(["pkill", "-f", "pk-bar.py"], capture_output=True)
                            subprocess.Popen([sys.executable, str(bar_py)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

                self._run_bg(_reload_bar)

    def _choose_wallpaper_image(self) -> None:
        from app.pk_vault import ProjectKFilePickerDialog

        dlg = ProjectKFilePickerDialog(
            parent_window=self,
            title="project_k // choisir une image",
            start_dir=Path.home() / "Images" if (Path.home() / "Images").is_dir() else Path.home(),
            file_patterns=[".png", ".jpg", ".jpeg", ".webp"],
            filter_label="images (*.png, *.jpg, *.webp)",
        )
        dlg.show_all()
        resp = dlg.run()
        sel = dlg.selected_path
        dlg.destroy()
        if resp == Gtk.ResponseType.ACCEPT and sel:
            try:
                imported = self._wall_mod.import_wallpaper_to_gallery(Path(sel))
                self._rebuild_wallpaper_gallery()
                self._set_wallpaper("image", str(imported))
            except Exception:
                self._set_wallpaper("image", str(sel))

    def _choose_wallpaper_video(self) -> None:
        from app.pk_vault import ProjectKFilePickerDialog

        dlg = ProjectKFilePickerDialog(
            parent_window=self,
            title="project_k // choisir une vidéo ou GIF animé",
            start_dir=Path.home() / "Vidéos" if (Path.home() / "Vidéos").is_dir() else Path.home(),
            file_patterns=[".mp4", ".webm", ".mkv", ".gif"],
            filter_label="vidéos / GIF (*.mp4, *.webm, *.mkv, *.gif)",
        )
        dlg.show_all()
        resp = dlg.run()
        sel = dlg.selected_path
        dlg.destroy()
        if resp == Gtk.ResponseType.ACCEPT and sel:
            try:
                imported = self._wall_mod.import_wallpaper_to_gallery(Path(sel))
                self._rebuild_wallpaper_gallery()
                self._set_wallpaper("video", str(imported))
            except Exception:
                self._set_wallpaper("video", str(sel))

    def _set_kb(self, layout: str) -> None:
        self.lbl_status.set_text(f"clavier : {layout.upper()}")
        if shutil.which("hyprctl"):
            self._run_bg(lambda: subprocess.run(["hyprctl", "keyword", "input:kb_layout", layout], capture_output=True))

    def _toggle_night_light(self, enable: bool) -> None:
        def _do() -> str:
            subprocess.run(["pkill", "-x", "hyprsunset"], capture_output=True)
            subprocess.run(["pkill", "-x", "wlsunset"], capture_output=True)
            if not enable:
                return "filtre nuit : désactivé"
            if shutil.which("hyprsunset"):
                subprocess.Popen(["hyprsunset", "-t", "4000"])
                return "filtre nuit : hyprsunset 4000K"
            if shutil.which("wlsunset"):
                subprocess.Popen(["wlsunset", "-T", "4000", "-t", "3800"])
                return "filtre nuit : wlsunset 4000K"
            return "hyprsunset / wlsunset absent"

        self._run_bg(_do, lambda msg: self.lbl_status.set_text(msg))


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Project_K — Paramètres OS")
    parser.add_argument("--page", type=str, default="appearance", help="Onglet initial (network|bluetooth|displays|sound|power|mouse|keyboard|appearance|apps|devices|system)")
    parser.add_argument("--self-test", "--check", dest="self_test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        os.environ["PROJECT_K_DRY_RUN"] = "1"
        assert len(list_monitors()) >= 1
        print("SETTINGS SELF-TEST OK")
        return 0
    win = SettingsWindow(standalone=True, initial_page=args.page)
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
