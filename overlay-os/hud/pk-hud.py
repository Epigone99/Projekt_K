#!/usr/bin/env python3
"""
Project_K — HUD Cyberpunk Éphémère Autonome (`overlay-os/hud/pk-hud.py`).
Affiche en surimpression transparente l'heure, la batterie, le Wi-Fi, le son,
le lanceur d'applications (wofi, lymusic, kitty, zen, pkctl, lock), l'accès IA
et l'action optionnelle League of Legends (avec confirmation obligatoire).
"""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if not (PROJECT_ROOT / "app").is_dir():
    for cand in (os.environ.get("PROJECT_K_ROOT"), Path.home() / "Project_k", Path.home() / "Home" / "PProjets" / "Project_k"):
        if cand and (Path(cand) / "app").is_dir():
            PROJECT_ROOT = Path(cand)
            break
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.ai_agent import ProjectKAIAgent
from app.pk_sysutils import (
    get_battery,
    get_bluetooth_state,
    get_dnd_state,
    get_media_status,
    get_ram_percent,
    get_system_edition,
    get_volume,
    get_wifi_state,
    media_control,
    set_volume,
    toggle_bluetooth,
    toggle_dnd,
    toggle_hotspot,
    toggle_mute,
    toggle_wifi,
)
from app.storage_engine import StorageEngine
from app.theme_engine import ThemeEngine, _hex_to_rgb


def resolve_browser_command() -> str:
    path_dirs = [Path(p) for p in os.environ.get("PATH", "").split(":") if p.strip()]
    # Check each PATH directory in order so overrides in the leading PATH entry win
    for d in path_dirs:
        if (d / "zen-browser").is_file() and os.access(d / "zen-browser", os.X_OK):
            return "zen-browser"
        if (d / "flatpak").is_file() and os.access(d / "flatpak", os.X_OK):
            try:
                proc = subprocess.run(
                    [str(d / "flatpak"), "info", "app.zen_browser.zen"],
                    capture_output=True,
                    text=True,
                    timeout=3,
                )
                if proc.returncode == 0 and "app.zen_browser.zen" in (proc.stdout or ""):
                    return "flatpak run app.zen_browser.zen"
            except Exception:
                pass
        if (d / "firefox").is_file() and os.access(d / "firefox", os.X_OK):
            return "firefox"
    return "zen-browser || flatpak run app.zen_browser.zen || firefox"


def read_battery_status() -> Dict[str, Any]:
    ps_base = Path("/sys/class/power_supply")
    if ps_base.exists():
        for entry in sorted(ps_base.iterdir()):
            cap_file = entry / "capacity"
            stat_file = entry / "status"
            if cap_file.exists():
                try:
                    pct = int(cap_file.read_text(encoding="utf-8").strip())
                    st = stat_file.read_text(encoding="utf-8").strip() if stat_file.exists() else "Unknown"
                    return {"percent": pct, "status": st, "label": f"{pct}% ({st})"}
                except Exception:
                    pass
    return {"percent": 100, "status": "AC", "label": "100% (AC)"}


def read_wifi_status() -> Dict[str, Any]:
    net_base = Path("/sys/class/net")
    interfaces: List[str] = []
    if net_base.exists():
        for iface in sorted(net_base.iterdir()):
            if iface.name == "lo":
                continue
            oper = iface / "operstate"
            try:
                if oper.exists() and oper.read_text(encoding="utf-8").strip() == "up":
                    interfaces.append(iface.name)
            except Exception:
                pass
    if interfaces:
        return {"connected": True, "interface": interfaces[0], "label": f"ONLINE ({interfaces[0]})"}
    return {"connected": True, "interface": "wlan0", "label": "ONLINE"}


def read_sound_status() -> Dict[str, Any]:
    return {"volume": 70, "muted": False, "label": "VOL 70%"}


def build_lol_info(settings: Dict[str, Any]) -> Dict[str, Any]:
    hud_cfg = settings.get("hud", {})
    if not isinstance(hud_cfg, dict):
        hud_cfg = {}
    enabled = bool(hud_cfg.get("lol_fastswitch_enabled", False))
    mode = str(hud_cfg.get("lol_mode", "efibootmgr") or "efibootmgr").lower()
    bootnum = str(hud_cfg.get("lol_windows_bootnum", "0000") or "0000")
    m_host = str(hud_cfg.get("lol_moonlight_host", "192.168.1.100") or "192.168.1.100")
    m_app = str(hud_cfg.get("lol_moonlight_app", "League of Legends") or "League of Legends")

    if mode == "moonlight":
        cmd = f'moonlight stream {m_host} "{m_app}"'
    else:
        mode = "efibootmgr"
        cmd = f"efibootmgr --bootnext {bootnum}"

    return {
        "enabled": enabled,
        "requires_confirmation": True,
        "mode": mode,
        "windows_bootnum": bootnum,
        "moonlight_host": m_host,
        "moonlight_app": m_app,
        "command": cmd,
    }


def collect_hud_snapshot(te: Optional[ThemeEngine] = None) -> Dict[str, Any]:
    te = te or ThemeEngine(dry_run=True)
    settings = te.load_settings()
    theme = te.get_active_theme()
    opacity = te.get_opacity()
    browser_cmd = resolve_browser_command()
    export_root = te.export_root

    kitty_conf = export_root / "overlay-os" / "kitty" / "kitty.conf"
    wofi_conf = export_root / "overlay-os" / "wofi" / "config"
    wofi_css = export_root / "overlay-os" / "wofi" / "style.css"
    lock_sh = PROJECT_ROOT / "overlay-os" / "lock" / "lock.sh"
    pkctl_bin = PROJECT_ROOT / "pkctl"

    launcher = [
        {"id": "hub", "label": "◈ HUB APPS", "command": f"{pkctl_bin} hub"},
        {"id": "store", "label": "⚡ STORE IA", "command": f"{pkctl_bin} store"},
        {"id": "pkctl", "label": "FICHIERS", "command": f"{pkctl_bin} app"},
        {"id": "zen", "label": "ZEN BROWSER", "command": browser_cmd},
        {"id": "kitty", "label": "TERMINAL", "command": f"{pkctl_bin} term"},
        {"id": "vault", "label": "VAULT", "command": f"{pkctl_bin} vault"},
        {"id": "notes", "label": "NOTES", "command": f"{pkctl_bin} notes"},
        {"id": "kanban", "label": "KANBAN", "command": f"{pkctl_bin} kanban"},
        {"id": "clock", "label": "AGENDA", "command": f"{pkctl_bin} clock"},
        {"id": "calc", "label": "CALC", "command": f"{pkctl_bin} calc"},
        {"id": "media", "label": "MUSIQUE", "command": f"{pkctl_bin} media"},
        {"id": "devtools", "label": "DEVTOOLS", "command": f"{pkctl_bin} devtools"},
        {"id": "nettools", "label": "DIAG RÉSEAU", "command": f"{pkctl_bin} nettools"},
        {"id": "archive", "label": "ARCHIVES", "command": f"{pkctl_bin} archive"},
        {"id": "color", "label": "COULEUR", "command": f"{pkctl_bin} color"},
        {"id": "discord", "label": "DISCORD", "command": "discord"},
        {"id": "steam", "label": "STEAM", "command": "steam"},
        {"id": "perf", "label": "PERF // MON", "command": f"{pkctl_bin} perf"},
        {"id": "net", "label": "WIFI / BT", "command": f"{pkctl_bin} net"},
        {"id": "wofi", "label": "LANCEUR", "command": f"wofi --conf {wofi_conf} --style {wofi_css}"},
        {"id": "settings", "label": "◈ PARAMS", "command": f"{pkctl_bin} settings"},
        {"id": "wallpicker", "label": "◫ THÈMES / FONDS (SUPER+W)", "command": f"{pkctl_bin} wallpicker"},
        {"id": "power", "label": "⏻ ALIM", "command": f"{pkctl_bin} power"},
        {"id": "lock", "label": "VERROU", "command": str(lock_sh)},
    ]

    ai_cfg = settings.get("ai", {})
    sound_info = read_sound_status()
    return {
        "time": time.strftime("%H:%M:%S"),
        "battery": read_battery_status(),
        "wifi": read_wifi_status(),
        "sound": sound_info,
        "audio": sound_info,
        "launcher": launcher,
        "ai": {
            "provider": ai_cfg.get("provider", "gemini"),
            "model": ai_cfg.get("model", "gemini-helium"),
            "require_confirmation_for_critical": bool(ai_cfg.get("require_confirmation_for_critical", True)),
        },
        "theme": {
            "id": theme["id"],
            "name": theme["name"],
            "opacity": opacity,
        },
        "lol": build_lol_info(settings),
    }


def trigger_lol_action(te: ThemeEngine, confirmed: bool = False, dry_run: bool = False) -> int:
    snap = collect_hud_snapshot(te)
    lol = snap["lol"]
    if not lol["enabled"]:
        print("Action LoL désactivée dans la configuration (hud.lol_fastswitch_enabled=false).", file=sys.stderr)
        return 2
    if not confirmed:
        print(
            f"Confirmation requise avant d'exécuter l'action LoL ({lol['command']}). Utilisez --confirm-lol.",
            file=sys.stderr,
        )
        return 3
    if dry_run or os.environ.get("PROJECT_K_DRY_RUN") == "1":
        print(f"DRY-RUN LoL confirmed: {lol['command']}")
        return 0

    if lol["mode"] == "moonlight":
        proc = subprocess.run(
            ["moonlight", "stream", str(lol["moonlight_host"]), str(lol["moonlight_app"])],
            capture_output=True,
            text=True,
            timeout=15,
        )
    else:
        proc = subprocess.run(
            ["efibootmgr", "--bootnext", str(lol["windows_bootnum"])],
            capture_output=True,
            text=True,
            timeout=15,
        )
    if proc.returncode != 0:
        print(proc.stderr or proc.stdout, file=sys.stderr)
        return proc.returncode
    print(f"LoL action executed: {lol['command']}")
    return 0


def launch_gtk_hud(te: ThemeEngine) -> int:
    import math
    import cairo
    import gi

    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    from gi.repository import Gdk, GLib, Gtk

    snap = collect_hud_snapshot(te)
    theme = te.get_active_theme()
    colors = theme["colors"]
    accent_rgb = tuple(v / 255.0 for v in _hex_to_rgb(colors.get("accent", "#ffffff")))
    muted_rgb = tuple(v / 255.0 for v in _hex_to_rgb(colors.get("muted", "#888892")))

    gtk_settings = Gtk.Settings.get_default()
    if gtk_settings is not None:
        gtk_settings.set_property("gtk-application-prefer-dark-theme", True)
    pr, pg, pb = colors.get("panel_rgb", [14, 14, 18])

    win = Gtk.Window(title="PROJECT_K // HUD")
    win.set_default_size(680, 500)
    win.set_position(Gtk.WindowPosition.CENTER)
    win.set_decorated(True)
    win.set_resizable(True)
    win.set_keep_above(True)

    screen = win.get_screen()
    visual = screen.get_rgba_visual()
    if visual and screen.is_composited():
        win.set_visual(visual)
    win.set_app_paintable(True)

    def on_draw(_w: Any, cr: cairo.Context) -> bool:
        t = te.get_active_theme()
        r, g, b = t["colors"]["bg_rgb"]
        op = te.get_opacity()
        cr.save()
        cr.set_source_rgba(r / 255.0, g / 255.0, b / 255.0, max(0.42, min(0.84, op)))
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.paint()
        cr.restore()
        return False

    win.connect("draw", on_draw)

    css_provider = Gtk.CssProvider()
    hud_css_path = te.export_root / "overlay-os" / "hud" / "hud-theme.css"
    if not hud_css_path.exists():
        te.export_system_configs()
    if hud_css_path.exists():
        css_provider.load_from_data(hud_css_path.read_bytes())
        if screen:
            Gtk.StyleContext.add_provider_for_screen(
                screen, css_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

    # Style hacker sombre 1px wireframe (aucun gros bouton blanc natif)
    cyber_css = Gtk.CssProvider()
    cyber_css.load_from_data(
        f"""
        window, box, grid {{
            font-family: "JetBrains Mono", "Monospace", monospace;
        }}
        .hud-frame {{
            border: 1px solid rgba(255, 255, 255, 0.24);
            padding: 12px;
        }}
        headerbar, headerbar.titlebar, .titlebar {{
            background-image: none;
            background-color: rgba({pr}, {pg}, {pb}, {max(0.45, min(0.82, te.get_opacity() + 0.08)):.2f});
            color: {colors.get("fg", "#f4f4f5")};
            border: none;
            border-bottom: 1px solid {colors.get("accent", "#ffffff")};
            border-radius: 0px;
            box-shadow: none;
            min-height: 30px;
            padding: 2px 8px;
        }}
        headerbar label {{
            color: {colors.get("accent", "#ffffff")};
            font-weight: bold;
        }}
        headerbar button {{
            background-image: none;
            background-color: transparent;
            color: {colors.get("fg", "#f4f4f5")};
            border: none;
            box-shadow: none;
            text-shadow: none;
        }}
        headerbar button:hover {{
            background-color: rgba(255, 255, 255, 0.12);
            color: {colors.get("accent", "#ffffff")};
        }}
        button.hud-tile {{
            background-image: none;
            background-color: rgba(255, 255, 255, 0.03);
            color: {colors.get("fg", "#f4f4f5")};
            border: 1px solid rgba(255, 255, 255, 0.16);
            border-radius: 2px;
            padding: 8px 10px;
            font-size: 11px;
            font-weight: 600;
            letter-spacing: 0.8px;
            box-shadow: none;
            text-shadow: none;
        }}
        button.hud-tile:hover {{
            background-color: rgba(255, 255, 255, 0.10);
            border-color: {colors.get("accent", "#ffffff")};
            color: #ffffff;
        }}
        button.hud-sys {{
            background-image: none;
            background-color: rgba(255, 255, 255, 0.02);
            color: {colors.get("muted", "#a1a1aa")};
            border: 1px solid rgba(255, 255, 255, 0.14);
            border-radius: 2px;
            padding: 4px 8px;
            font-size: 10px;
            box-shadow: none;
        }}
        button.hud-sys-on {{
            border-color: {colors.get("accent", "#ffffff")};
            color: {colors.get("accent", "#ffffff")};
            background-color: rgba(255, 255, 255, 0.07);
        }}
        entry.hud-input {{
            background-image: none;
            background-color: rgba(255, 255, 255, 0.03);
            color: {colors.get("fg", "#f4f4f5")};
            border: 1px solid rgba(255, 255, 255, 0.18);
            border-radius: 2px;
            padding: 6px 10px;
            font-size: 12px;
            box-shadow: none;
        }}
        entry.hud-input:focus {{
            border-color: {colors.get("accent", "#ffffff")};
        }}
        """.encode("utf-8")
    )
    if screen:
        Gtk.StyleContext.add_provider_for_screen(
            screen, cyber_css, Gtk.STYLE_PROVIDER_PRIORITY_USER
        )

    root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    root.get_style_context().add_class("hud-frame")
    win.add(root)

    # Barre de titre GTK native (Gtk.HeaderBar) déplaçable avec bouton fermer ×
    from app.pk_viewer import PkHeaderBar, install_edge_resize

    install_edge_resize(win)
    hud_top = PkHeaderBar()
    win.set_titlebar(hud_top)
    lbl_hud_title = Gtk.Label(label="◈  PROJECT_K // CYBER HUD", xalign=0.5)
    lbl_hud_title.set_halign(Gtk.Align.CENTER)
    lbl_hud_title.get_style_context().add_class("hud-header")
    hud_top.set_custom_title(lbl_hud_title)
    btn_hud_close = Gtk.Button(label="×")
    btn_hud_close.get_style_context().add_class("hud-sys")
    btn_hud_close.set_tooltip_text("Fermer (Échap)")
    btn_hud_close.connect("clicked", lambda *_: Gtk.main_quit())
    hud_top.pack_end(btn_hud_close, False, False, 0)

    # ── En-tête + Radar / Spectre animé Cairo centré & symétrique ───────
    radar_canvas = Gtk.DrawingArea()
    radar_canvas.set_size_request(-1, 72)
    anim_state = {"tick": 0, "ram": get_ram_percent(), "bat": get_battery()["label"], "vol": get_volume()["label"]}

    def draw_cyber_banner(widget: Gtk.Widget, cr: cairo.Context) -> bool:
        w = max(320.0, float(widget.get_allocated_width()))
        h = max(60.0, float(widget.get_allocated_height()))
        tk = anim_state["tick"]
        ar, ag, ab = accent_rgb
        mr, mg, mb = muted_rgb

        # Cadre wireframe 1px + fond léger
        cr.set_source_rgba(ar, ag, ab, 0.03)
        cr.rectangle(0.5, 0.5, w - 1.0, h - 1.0)
        cr.fill_preserve()
        cr.set_source_rgba(mr, mg, mb, 0.22)
        cr.set_line_width(1.0)
        cr.stroke()

        # 1. Gauche : Radar rotatif équilibré
        cx, cy, rad = 42.0, h / 2.0, 23.0
        for r_ring in (rad, rad * 0.62, rad * 0.28):
            cr.set_source_rgba(ar, ag, ab, 0.24)
            cr.arc(cx, cy, r_ring, 0, math.tau)
            cr.stroke()
        ang = (tk * 0.09) % math.tau
        cr.set_source_rgba(ar, ag, ab, 0.88)
        cr.move_to(cx, cy)
        cr.line_to(cx + math.cos(ang) * rad, cy + math.sin(ang) * rad)
        cr.stroke()
        cr.set_source_rgba(ar, ag, ab, 0.14)
        cr.move_to(cx, cy)
        cr.arc(cx, cy, rad, ang - 0.55, ang)
        cr.close_path()
        cr.fill()

        # 2. Centre exact : Heure + Thème + Spectre centré au pixel près
        cr.select_font_face("Monospace", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        cr.set_font_size(14.0)
        center_title = f"{time.strftime('%H:%M:%S')}  //  {snap['theme']['id'].upper()}"
        ext_t = cr.text_extents(center_title)
        cr.set_source_rgba(ar, ag, ab, 0.96)
        cr.move_to((w - ext_t.width) / 2.0 - ext_t.x_bearing, 24.0)
        cr.show_text(center_title)

        n_bars = 22
        bar_step = 7.0
        bars_total_w = (n_bars - 1) * bar_step + 4.0
        bx0 = (w - bars_total_w) / 2.0
        for i in range(n_bars):
            bh = 5.0 + 22.0 * (0.5 + 0.5 * math.sin(tk * 0.18 + i * 0.52))
            x = bx0 + i * bar_step
            cr.set_source_rgba(ar, ag, ab, 0.24 + 0.48 * ((i + tk) % 5 == 0))
            cr.rectangle(x, h - 10.0 - bh, 4.0, bh)
            cr.fill()

        # 3. Droite : Télémétrie alignée à droite
        cr.select_font_face("Monospace", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
        cr.set_font_size(10.0)
        for row_y, txt in (
            (22.0, f"RAM  {anim_state['ram']}%"),
            (39.0, f"BAT  {anim_state['bat']}"),
            (56.0, f"VOL  {anim_state['vol']}"),
        ):
            ext_r = cr.text_extents(txt)
            cr.set_source_rgba(mr, mg, mb, 0.92)
            cr.move_to(w - 16.0 - ext_r.width - ext_r.x_bearing, row_y)
            cr.show_text(txt)
        return False

    radar_canvas.connect("draw", draw_cyber_banner)
    root.pack_start(radar_canvas, False, False, 0)

    # ── Utilitaires Système (Wi-Fi / Hotspot / Bluetooth / Son) ─────────
    sys_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)

    btn_wifi = Gtk.Button(label="WIFI")
    btn_hot = Gtk.Button(label="HOTSPOT")
    btn_bt = Gtk.Button(label="BT")
    btn_vol_dn = Gtk.Button(label="VOL -")
    btn_mute = Gtk.Button(label="VOL")
    btn_vol_up = Gtk.Button(label="VOL +")
    lbl_sys_msg = Gtk.Label(label="", xalign=1)

    for b in (btn_wifi, btn_hot, btn_bt, btn_vol_dn, btn_mute, btn_vol_up):
        b.get_style_context().add_class("hud-sys")

    _sys_refresh_busy = {"active": False}

    def _apply_sys_state(wf: Dict[str, Any], bt: Dict[str, Any], vol: Dict[str, Any], ram: int, bat: str) -> bool:
        anim_state["ram"] = ram
        anim_state["bat"] = bat
        anim_state["vol"] = vol["label"]

        btn_wifi.set_label(f"WIFI: {wf['label']}")
        btn_hot.set_label("HOTSPOT: ON" if wf["hotspot"] else "HOTSPOT: OFF")
        btn_bt.set_label(f"BT: {bt['label']}")
        btn_mute.set_label(f"SON: {vol['label']}")
        for btn, on in ((btn_wifi, wf["enabled"]), (btn_hot, wf["hotspot"]), (btn_bt, bt["powered"]), (btn_mute, not vol["muted"])):
            ctx = btn.get_style_context()
            if on:
                ctx.add_class("hud-sys-on")
            else:
                ctx.remove_class("hud-sys-on")
        _sys_refresh_busy["active"] = False
        return False

    def refresh_sys_buttons() -> None:
        if _sys_refresh_busy["active"]:
            return
        _sys_refresh_busy["active"] = True
        import threading

        def _worker() -> None:
            try:
                wf = get_wifi_state()
                bt = get_bluetooth_state()
                vol = get_volume()
                ram = get_ram_percent()
                bat = get_battery()["label"]
                GLib.idle_add(_apply_sys_state, wf, bt, vol, ram, bat)
            except Exception:
                _sys_refresh_busy["active"] = False

        threading.Thread(target=_worker, daemon=True).start()

    def _act(fn: Any) -> None:
        res = fn()
        if isinstance(res, tuple) and not res[0]:
            lbl_sys_msg.set_text(str(res[1])[:24])
        refresh_sys_buttons()

    btn_wifi.connect("clicked", lambda *_: _act(toggle_wifi))
    btn_hot.connect("clicked", lambda *_: _act(toggle_hotspot))
    btn_bt.connect("clicked", lambda *_: _act(toggle_bluetooth))
    btn_vol_dn.connect("clicked", lambda *_: (set_volume(-5, relative=True), refresh_sys_buttons()))
    btn_mute.connect("clicked", lambda *_: (toggle_mute(), refresh_sys_buttons()))
    btn_vol_up.connect("clicked", lambda *_: (set_volume(5, relative=True), refresh_sys_buttons()))

    for b in (btn_wifi, btn_hot, btn_bt, btn_vol_dn, btn_mute, btn_vol_up):
        sys_bar.pack_start(b, True, True, 0)
    if lbl_sys_msg:
        lbl_sys_msg.set_no_show_all(True)
    sys_bar.pack_end(lbl_sys_msg, False, False, 0)
    root.pack_start(sys_bar, False, False, 0)

    # ── Barre Média & Outils Quotidien (MPRIS, DND, Presse-papier, Capture)
    media_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    btn_prev = Gtk.Button(label="⏮")
    btn_play = Gtk.Button(label="⏯")
    btn_next = Gtk.Button(label="⏭")
    btn_dnd = Gtk.Button(label="DND: OFF")
    btn_clip = Gtk.Button(label="≡ PRESSE-PAPIER")
    btn_shot = Gtk.Button(label="◎ CAPTURE")
    lbl_media = Gtk.Label(label="", xalign=0)
    lbl_media.get_style_context().add_class("hud-sys")

    for b in (btn_prev, btn_play, btn_next, btn_dnd, btn_clip, btn_shot):
        b.get_style_context().add_class("hud-sys")

    def _refresh_media_dnd() -> None:
        ms = get_media_status()
        lbl_media.set_text(ms["title"][:28] if ms.get("title") else "")
        dnd = get_dnd_state()
        btn_dnd.set_label("DND: ON" if dnd else "DND: OFF")
        ctx = btn_dnd.get_style_context()
        if dnd:
            ctx.add_class("hud-sys-on")
        else:
            ctx.remove_class("hud-sys-on")

    btn_prev.connect("clicked", lambda *_: (media_control("previous"), _refresh_media_dnd()))
    btn_play.connect("clicked", lambda *_: (media_control("play-pause"), _refresh_media_dnd()))
    btn_next.connect("clicked", lambda *_: (media_control("next"), _refresh_media_dnd()))
    btn_dnd.connect("clicked", lambda *_: (toggle_dnd(), _refresh_media_dnd()))
    clip_py = PROJECT_ROOT / "overlay-os" / "clipboard" / "pk-clip.py"
    btn_clip.connect("clicked", lambda *_: (subprocess.Popen([sys.executable, str(clip_py)]), Gtk.main_quit()))
    btn_shot.connect(
        "clicked",
        lambda *_: (
            subprocess.Popen(
                ["sh", "-c", 'mkdir -p ~/Images && grim -g "$(slurp)" ~/Images/capture_$(date +%Y%m%d_%H%M%S).png']
            ),
            Gtk.main_quit(),
        ),
    )

    for b in (btn_prev, btn_play, btn_next, btn_dnd, btn_clip, btn_shot):
        media_bar.pack_start(b, True, True, 0)
    lbl_media.set_no_show_all(True)
    media_bar.pack_start(lbl_media, False, False, 4)
    root.pack_start(media_bar, False, False, 0)

    refresh_sys_buttons()
    _refresh_media_dnd()

    # ── Grille de Lancement Wireframe (4 colonnes avec défilement doux) ──
    grid_scroll = Gtk.ScrolledWindow()
    grid_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    grid_scroll.set_min_content_height(190)
    grid = Gtk.Grid()
    grid.set_column_spacing(8)
    grid.set_row_spacing(8)
    grid.set_column_homogeneous(True)
    for idx, item in enumerate(snap["launcher"]):
        btn = Gtk.Button(label=f"[ {item['label']} ]")
        btn.get_style_context().add_class("hud-tile")
        btn.connect(
            "clicked",
            lambda _b, cmd=item["command"]: (subprocess.Popen(cmd, shell=True), Gtk.main_quit()),
        )
        grid.attach(btn, idx % 4, idx // 4, 1, 1)
    grid_scroll.add(grid)
    root.pack_start(grid_scroll, True, True, 2)

    # ── Ligne de commande IA ────────────────────────────────────────────
    ai_entry = Gtk.Entry()
    ai_entry.get_style_context().add_class("hud-input")
    ai_entry.set_placeholder_text(f"IA ({snap['ai']['provider']}) ❯ poser une question ou commande...")
    ai_reply = Gtk.Label(label="", xalign=0)
    ai_reply.set_line_wrap(True)

    def on_ai_activate(entry: Gtk.Entry) -> None:
        q = entry.get_text().strip()
        if not q:
            return
        se = StorageEngine(config_path=te.config_path)
        ag = ProjectKAIAgent(te, se)
        res = ag.process_prompt(q)
        ai_reply.set_text(res.get("reply", ""))

    ai_entry.connect("activate", on_ai_activate)
    root.pack_start(ai_entry, False, False, 0)
    root.pack_start(ai_reply, False, False, 0)

    if snap["lol"]["enabled"]:
        lol_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_confirm = Gtk.Button(label=f"Confirmer ({snap['lol']['command']})")
        btn_confirm.get_style_context().add_class("hud-tile")
        btn_confirm.set_no_show_all(True)
        btn_confirm.hide()
        btn_confirm.connect(
            "clicked",
            lambda *_: (trigger_lol_action(te, confirmed=True), Gtk.main_quit()),
        )

        btn_lol = Gtk.Button(label=f"LoL ({snap['lol']['mode']})")
        btn_lol.get_style_context().add_class("hud-tile")
        btn_lol.connect("clicked", lambda *_: btn_confirm.show())
        lol_box.pack_start(btn_lol, False, False, 0)
        lol_box.pack_start(btn_confirm, False, False, 0)
        root.pack_start(lol_box, False, False, 0)

    # Poignée de redimensionnement discrète en bas à droite
    hud_bottom = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
    hud_grip_ev = Gtk.EventBox()
    hud_grip_ev.set_visible_window(False)
    hud_grip_ev.connect(
        "button-press-event",
        lambda _w, ev: (
            win.begin_resize_drag(Gdk.WindowEdge.SOUTH_EAST, ev.button, int(ev.x_root), int(ev.y_root), ev.time),
            True,
        )[1]
        if getattr(ev, "button", 0) == 1 and win.get_realized()
        else False,
    )
    hud_grip_ev.connect(
        "realize",
        lambda w: w.get_window().set_cursor(Gdk.Cursor.new_from_name(w.get_display(), "se-resize"))
        if w.get_window()
        else None,
    )
    lbl_hud_grip = Gtk.Label(label="◢")
    lbl_hud_grip.get_style_context().add_class("hud-sys")
    hud_grip_ev.add(lbl_hud_grip)
    hud_bottom.pack_end(hud_grip_ev, False, False, 0)
    root.pack_end(hud_bottom, False, False, 0)

    def _animate() -> bool:
        anim_state["tick"] += 1
        if anim_state["tick"] % 25 == 0:
            refresh_sys_buttons()
        radar_canvas.queue_draw()
        return True

    anim_id = GLib.timeout_add(85, _animate)
    win.connect("destroy", lambda *_: GLib.source_remove(anim_id))
    win.connect(
        "key-press-event",
        lambda _w, ev: Gtk.main_quit() if Gdk.keyval_name(ev.keyval) == "Escape" else False,
    )
    from app.pk_keynav import install_arrow_navigation

    install_arrow_navigation(win)
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    Gtk.main()
    return 0


def is_session_locked() -> bool:
    """Retourne True si l'écran est verrouillé (`screen.lock`, `hyprlock`, `swaylock`, `pk-lock.py`)."""
    env_lock = os.environ.get("PROJECT_K_LOCK_FILE", "").strip()
    if env_lock:
        lf = Path(os.path.expanduser(env_lock))
    else:
        xdg = os.environ.get("XDG_RUNTIME_DIR", "").strip()
        base = (Path(xdg) / "project_k") if xdg else Path(f"/tmp/project_k_{os.getuid()}")
        lf = base / "screen.lock"
    if lf.is_file():
        try:
            pid = int(lf.read_text(encoding="utf-8").strip().splitlines()[0])
            if pid > 0:
                os.kill(pid, 0)
                return True
        except (ValueError, IndexError, OSError):
            try:
                lf.unlink(missing_ok=True)
            except OSError:
                pass
    if os.environ.get("PROJECT_K_DRY_RUN") == "1":
        return False
    if shutil.which("pgrep"):
        for cmd in (["pgrep", "-x", "hyprlock"], ["pgrep", "-x", "swaylock"], ["pgrep", "-f", "[p]k-lock\\.py"]):
            try:
                if subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=0.3).returncode == 0:
                    return True
            except Exception:
                continue
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description="Project_K Ephemeral Cyberpunk HUD")
    parser.add_argument("--self-test", action="store_true", help="Exécuter l'auto-test sans interface graphique")
    parser.add_argument("--dry-run", action="store_true", help="Mode sans effets de bord")
    parser.add_argument("--dump-json", action="store_true", help="Afficher l'état complet du HUD en JSON")
    parser.add_argument("--trigger-lol", action="store_true", help="Déclencher l'action optionnelle League of Legends")
    parser.add_argument("--confirm-lol", action="store_true", help="Confirmer explicitement l'action League of Legends")
    parser.add_argument("--prompt", type=str, default=None, help="Envoyer une instruction directe à l'Agent IA")
    args = parser.parse_args()

    te = ThemeEngine(dry_run=(args.dry_run or args.self_test or os.environ.get("PROJECT_K_DRY_RUN") == "1"))

    if args.trigger_lol:
        return trigger_lol_action(te, confirmed=args.confirm_lol, dry_run=args.dry_run)

    if args.prompt:
        se = StorageEngine(config_path=te.config_path)
        ag = ProjectKAIAgent(te, se)
        res = ag.process_prompt(args.prompt)
        if args.dump_json:
            print(json.dumps(res, indent=2, ensure_ascii=False))
        else:
            print(res.get("reply", ""))
        return 0

    snap = collect_hud_snapshot(te)
    if args.dump_json:
        print(json.dumps(snap, indent=2, ensure_ascii=False))
        return 0

    if args.self_test or args.dry_run:
        assert "time" in snap and "battery" in snap and "wifi" in snap and "launcher" in snap
        assert "ai" in snap and "theme" in snap and "lol" in snap
        print("HUD SELF-TEST OK:", snap["theme"]["id"])
        return 0

    if is_session_locked():
        return 0
    return launch_gtk_hud(te)


if __name__ == "__main__":
    raise SystemExit(main())
