#!/usr/bin/env python3
"""
Project_K — Écran de Verrouillage Natif GTK3/Wayland (`overlay-os/lock/pk-lock.py`).
Utilisé automatiquement en repli si `hyprlock` échoue (ex. rendu logiciel en VM) ou est absent.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
from pathlib import Path
import pty
import select
import shutil
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Optional

from ctypes import CDLL

# Précharger libgtk-layer-shell avant libwayland-client sur Wayland/Hyprland
for _ls_lib in ("libgtk-layer-shell.so", "libgtk-layer-shell.so.0"):
    try:
        CDLL(_ls_lib)
        break
    except OSError:
        pass

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

try:
    from gi.repository import GdkPixbuf  # noqa: E402
except ImportError:
    GdkPixbuf = None  # type: ignore


def _resolve_lock_bg_path() -> Optional[Path]:
    home = Path.home()
    cache = home / ".cache" / "project_k"
    for cand in (cache / "lock_bg",):
        if cand.is_file():
            return cand
    last_ws = cache / "last_ws_wall"
    if last_ws.is_file():
        try:
            raw = last_ws.read_text(encoding="utf-8", errors="ignore").splitlines()[0].strip()
            if raw:
                p = Path(os.path.expanduser(raw))
                if p.is_file():
                    return p
        except (OSError, IndexError):
            pass
    cfg = home / ".config" / "project_k" / "wallpaper.json"
    if cfg.is_file():
        try:
            data = json.loads(cfg.read_text(encoding="utf-8"))
            raw = str(data.get("path") or "").strip()
            if raw:
                p = Path(os.path.expanduser(raw))
                if p.is_file():
                    return p
        except Exception:
            pass
    fallback = cache / "wallpaper.png"
    return fallback if fallback.is_file() else None

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if not (PROJECT_ROOT / "app").is_dir():
    for cand in (Path.home() / "Project_k", Path.home() / "Home" / "PProjets" / "Project_k"):
        if (cand / "app").is_dir():
            PROJECT_ROOT = cand
            break
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.theme_engine import ThemeEngine, _hex_to_rgb  # noqa: E402

try:
    gi.require_version("GtkLayerShell", "0.1")
    from gi.repository import GtkLayerShell  # type: ignore
except (ValueError, ImportError):
    GtkLayerShell = None


_BLOCKED_KEYS = {
    "Tab",
    "ISO_Left_Tab",
    "Escape",
    "Super_L",
    "Super_R",
    "Meta_L",
    "Meta_R",
    "Alt_L",
    "Alt_R",
    "Control_L",
    "Control_R",
    "Menu",
    "Print",
    *(f"F{i}" for i in range(1, 13)),
}
_ALLOWED_NAV_KEYS = {
    "Return",
    "KP_Enter",
    "BackSpace",
    "Delete",
    "Left",
    "Right",
    "Home",
    "End",
    "Shift_L",
    "Shift_R",
    "Caps_Lock",
    "Num_Lock",
    "ISO_Level3_Shift",
}


def lock_state_file() -> Path:
    env_p = os.environ.get("PROJECT_K_LOCK_FILE", "").strip()
    if env_p:
        return Path(os.path.expanduser(env_p))
    xdg = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    base = (Path(xdg) / "project_k") if xdg else Path(f"/tmp/project_k_{os.getuid()}")
    base.mkdir(parents=True, exist_ok=True)
    return base / "screen.lock"


def _hypr_socket_path() -> Optional[Path]:
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "").strip()
    if not sig:
        return None
    xdg = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}").strip()
    for base in (Path(xdg) / "hypr" / sig, Path("/tmp/hypr") / sig):
        cand = base / ".socket.sock"
        if cand.exists():
            return cand
    return None


def set_hypr_lock_submap(locked: bool) -> bool:
    """Bascule Hyprland dans le submap vide `pk_locked` (ou `reset`) pour neutraliser tous les raccourcis."""
    if os.environ.get("PROJECT_K_DRY_RUN") == "1":
        return False
    target = "pk_locked" if locked else "reset"
    sock_path = _hypr_socket_path()
    if sock_path is None:
        return False
    for payload in (f'dispatch hl.dsp.submap("{target}")', f"dispatch submap {target}"):
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(0.15)
                s.connect(str(sock_path))
                s.sendall(payload.encode("utf-8"))
                rep = s.recv(1024).decode("utf-8", errors="ignore").lower()
            if "error" not in rep and "dispatch in lua" not in rep:
                return True
        except Exception:
            continue
    return False


def is_key_allowed_while_locked(keyname: str, state: int = 0) -> bool:
    """N'autorise que la saisie du mot de passe : bloque tout modificateur, F1..F12, Tab, Escape, XF86*."""
    name = (keyname or "").strip()
    st = int(state or 0)
    blocked_mods = int(
        Gdk.ModifierType.CONTROL_MASK
        | Gdk.ModifierType.MOD1_MASK
        | Gdk.ModifierType.SUPER_MASK
        | Gdk.ModifierType.MOD4_MASK
        | Gdk.ModifierType.META_MASK
    )
    if st & blocked_mods:
        return False
    if name in _BLOCKED_KEYS or name.startswith("XF86"):
        return False
    if name in _ALLOWED_NAV_KEYS:
        return True
    return bool(name)


def verify_unix_password(user: str, password: str) -> bool:
    """Vérifie le mot de passe système de l'utilisateur courant via PTY `su`."""
    if not password:
        return False
    pid, master_fd = pty.fork()
    if pid == 0:
        env = dict(os.environ)
        env["LC_ALL"] = "C"
        os.execvpe("su", ["su", "-c", "true", user], env)
    try:
        deadline = time.monotonic() + 4.0
        sent = False
        while time.monotonic() < deadline:
            r, _, _ = select.select([master_fd], [], [], 0.1)
            if r:
                try:
                    chunk = os.read(master_fd, 512).decode("utf-8", errors="ignore").lower()
                except OSError:
                    break
                if not sent and ("password" in chunk or "mot de passe" in chunk or ":" in chunk):
                    os.write(master_fd, (password + "\n").encode("utf-8"))
                    sent = True
            res_pid, status = os.waitpid(pid, os.WNOHANG)
            if res_pid == pid:
                return os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0
        _, status = os.waitpid(pid, 0)
        return os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0
    except Exception:
        return False
    finally:
        try:
            os.close(master_fd)
        except OSError:
            pass


class LockScreenWindow(Gtk.Window):
    def __init__(self, te: Optional[ThemeEngine] = None) -> None:
        super().__init__(title="PROJECT_K // LOCK")
        self.te = te or ThemeEngine(dry_run=True)
        self.user = getpass.getuser()
        self._checking = False
        self._unlocked = False
        self._guard_engaged = False
        self._grabbed_seat: Any = None
        self._bg_pixbuf: Any = None
        self._bg_surf: Any = None
        self._bg_size: tuple[int, int] = (0, 0)
        if os.environ.get("PROJECT_K_DRY_RUN") != "1" and GdkPixbuf is not None:
            bgp = _resolve_lock_bg_path()
            if bgp is not None:
                try:
                    self._bg_pixbuf = GdkPixbuf.Pixbuf.new_from_file(str(bgp))
                except Exception:
                    self._bg_pixbuf = None

        self.set_decorated(False)
        self.set_keep_above(True)

        mon_w, mon_h = 1920, 1080
        disp = Gdk.Display.get_default()
        if disp is not None:
            mon = disp.get_primary_monitor() or (disp.get_monitor(0) if disp.get_n_monitors() > 0 else None)
            if mon is not None:
                geo = mon.get_geometry()
                mon_w, mon_h = geo.width, geo.height
        # Surface 100 % opaque : aucune transparence RGBA (empêche toute fuite de pk-bar/bureaux)
        self.set_app_paintable(True)

        if GtkLayerShell is not None:
            GtkLayerShell.init_for_window(self)
            GtkLayerShell.set_layer(self, GtkLayerShell.Layer.OVERLAY)
            GtkLayerShell.set_namespace(self, "pk-lock")
            GtkLayerShell.set_exclusive_zone(self, -1)
            for edge in (GtkLayerShell.Edge.TOP, GtkLayerShell.Edge.BOTTOM, GtkLayerShell.Edge.LEFT, GtkLayerShell.Edge.RIGHT):
                GtkLayerShell.set_anchor(self, edge, True)
                GtkLayerShell.set_margin(self, edge, 0)
            GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.EXCLUSIVE)
        else:
            self.set_default_size(mon_w, mon_h)
            self.fullscreen()

        self._apply_css()
        self._build_ui()
        self.connect("draw", self._on_draw)
        self.connect("key-press-event", self._on_key)
        self.connect("delete-event", self._on_delete_event)
        self.connect("map-event", self._on_map_event)
        self.connect("destroy", self._on_lock_destroy)
        GLib.timeout_add(1000, self._tick_clock)

    def _apply_css(self) -> None:
        t = self.te.get_active_theme()
        c = t["colors"]
        ar, ag, ab = _hex_to_rgb(c.get("accent", "#ffffff"))
        r, g, b = c["bg_rgb"]
        prov = Gtk.CssProvider()
        prov.load_from_data(
            f"""
            window, box {{
                font-family: "JetBrains Mono", "Monospace", monospace;
            }}
            .pk-lock-hh {{
                font-size: 122px;
                font-weight: 800;
                color: {c.get("fg", "#f4f4f5")};
                letter-spacing: -2px;
            }}
            .pk-lock-mm {{
                font-size: 122px;
                font-weight: 100;
                color: rgba({ar}, {ag}, {ab}, 0.86);
                letter-spacing: -2px;
            }}
            .pk-lock-accent-bar {{
                background-color: {c.get("accent", "#ffffff")};
                min-width: 2px;
                border-radius: 1px;
            }}
            .pk-lock-badge {{
                font-size: 9.5px;
                font-weight: 500;
                color: {c.get("accent", "#ffffff")};
                letter-spacing: 1.8px;
            }}
            .pk-lock-date {{
                font-size: 11px;
                font-weight: 300;
                color: {c.get("fg", "#f4f4f5")};
                letter-spacing: 1.6px;
            }}
            .pk-lock-sub {{
                font-size: 9px;
                font-weight: 500;
                color: {c.get("fg_muted", c.get("muted", "#a1a1aa"))};
                letter-spacing: 1.4px;
            }}
            .pk-lock-sep {{
                background-color: rgba({ar}, {ag}, {ab}, 0.22);
                min-height: 1px;
            }}
            .pk-lock-err {{
                font-size: 10px;
                font-weight: bold;
                color: {c.get("danger", "#ef4444")};
                letter-spacing: 1.1px;
            }}
            entry.pk-lock-entry {{
                background-image: none;
                background-color: rgba({r}, {g}, {b}, 0.46);
                color: {c.get("fg", "#f4f4f5")};
                border: 1px solid rgba({ar}, {ag}, {ab}, 0.44);
                border-radius: 2px;
                padding: 9px 12px;
                font-size: 11.5px;
                letter-spacing: 1.2px;
                box-shadow: none;
            }}
            """.encode("utf-8")
        )
        scr = Gdk.Screen.get_default()
        if scr is not None:
            Gtk.StyleContext.add_provider_for_screen(scr, prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 2)

    def _build_ui(self) -> None:
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        outer.set_margin_start(68)
        outer.set_margin_end(68)
        outer.set_margin_top(34)
        outer.set_margin_bottom(34)
        self.add(outer)

        # Télémétrie supérieure discrète
        hud_top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        lbl_sys = Gtk.Label(label="01 // PROJECT_K", xalign=0)
        lbl_sys.get_style_context().add_class("pk-lock-sub")
        lbl_sec = Gtk.Label(label="◈  LOCKED", xalign=1)
        lbl_sec.get_style_context().add_class("pk-lock-badge")
        hud_top.pack_start(lbl_sys, True, True, 0)
        hud_top.pack_end(lbl_sec, False, False, 0)
        outer.pack_start(hud_top, False, False, 0)

        # Colonne éditoriale asymétrique alignée à gauche (laisse les 65 % droits au fond d'écran)
        left_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        left_col.set_valign(Gtk.Align.CENTER)
        left_col.set_halign(Gtk.Align.START)
        left_col.set_margin_start(20)
        outer.pack_start(left_col, True, True, 0)

        time_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=22)
        time_row.set_halign(Gtk.Align.START)
        accent_bar = Gtk.Box()
        accent_bar.set_size_request(2, 244)
        accent_bar.set_valign(Gtk.Align.CENTER)
        accent_bar.get_style_context().add_class("pk-lock-accent-bar")
        time_row.pack_start(accent_bar, False, False, 0)

        digits = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.lbl_time = Gtk.Label(label=time.strftime("%H"), xalign=0)
        self.lbl_time.get_style_context().add_class("pk-lock-hh")
        self.lbl_min = Gtk.Label(label=time.strftime("%M"), xalign=0)
        self.lbl_min.get_style_context().add_class("pk-lock-mm")
        self.lbl_min.set_margin_top(-6)
        digits.pack_start(self.lbl_time, False, False, 0)
        digits.pack_start(self.lbl_min, False, False, 0)
        time_row.pack_start(digits, False, False, 0)
        left_col.pack_start(time_row, False, False, 0)

        sep = Gtk.Box()
        sep.set_size_request(264, 1)
        sep.set_halign(Gtk.Align.START)
        sep.set_margin_top(16)
        sep.get_style_context().add_class("pk-lock-sep")
        left_col.pack_start(sep, False, False, 0)

        lbl_date = Gtk.Label(label=time.strftime("%A  ·  %d %B %Y").upper(), xalign=0)
        lbl_date.set_margin_top(14)
        lbl_date.get_style_context().add_class("pk-lock-date")
        left_col.pack_start(lbl_date, False, False, 0)

        self.entry = Gtk.Entry()
        self.entry.set_visibility(False)
        self.entry.set_size_request(264, 42)
        self.entry.set_halign(Gtk.Align.START)
        self.entry.set_alignment(0.0)
        self.entry.set_margin_top(20)
        self.entry.set_placeholder_text("  PASSPHRASE")
        self.entry.get_style_context().add_class("pk-lock-entry")
        self.entry.connect("activate", self._on_submit)
        left_col.pack_start(self.entry, False, False, 0)

        self.lbl_msg = Gtk.Label(label="", xalign=0)
        self.lbl_msg.set_margin_top(8)
        self.lbl_msg.get_style_context().add_class("pk-lock-sub")
        left_col.pack_start(self.lbl_msg, False, False, 0)

        # Télémétrie inférieure discrète
        hud_bot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        lbl_u = Gtk.Label(label=f"{self.user.upper()}  ·  HYPRLAND", xalign=0)
        lbl_u.get_style_context().add_class("pk-lock-sub")
        lbl_hint = Gtk.Label(label="ENTER UNLOCK  ·  ESC CLEAR", xalign=1)
        lbl_hint.get_style_context().add_class("pk-lock-sub")
        hud_bot.pack_start(lbl_u, True, True, 0)
        hud_bot.pack_end(lbl_hint, False, False, 0)
        outer.pack_end(hud_bot, False, False, 0)

    def _on_draw(self, _w: Any, cr: cairo.Context) -> bool:
        t = self.te.get_active_theme()
        r, g, b = t["colors"]["bg_rgb"]
        ar, ag, ab = _hex_to_rgb(t["colors"].get("accent", "#ffffff"))
        w = max(1.0, float(self.get_allocated_width()))
        h = max(1.0, float(self.get_allocated_height()))
        iw, ih = max(1, int(w)), max(1, int(h))

        cr.save()
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgb(min(r, 10) / 255.0, min(g, 11) / 255.0, min(b, 14) / 255.0)
        cr.paint()

        if self._bg_pixbuf is not None:
            if self._bg_surf is None or self._bg_size != (iw, ih):
                surf = cairo.ImageSurface(cairo.FORMAT_RGB24, iw, ih)
                scr = cairo.Context(surf)
                pw = float(self._bg_pixbuf.get_width())
                ph = float(self._bg_pixbuf.get_height())
                sc = max(w / max(1.0, pw), h / max(1.0, ph))
                scr.translate((w - pw * sc) * 0.5, (h - ph * sc) * 0.5)
                scr.scale(sc, sc)
                Gdk.cairo_set_source_pixbuf(scr, self._bg_pixbuf, 0.0, 0.0)
                scr.get_source().set_filter(cairo.FILTER_GOOD)
                scr.paint()
                self._bg_surf = surf
                self._bg_size = (iw, ih)
            cr.set_source_surface(self._bg_surf, 0.0, 0.0)
            cr.paint()

        cr.set_operator(cairo.OPERATOR_OVER)
        # Voile dégradé discret côté gauche pour une lisibilité éditoriale parfaite tout en libérant l'artwork
        grad = cairo.LinearGradient(0.0, 0.0, w * 0.68, 0.0)
        grad.add_color_stop_rgba(0.0, min(r, 8) / 255.0, min(g, 9) / 255.0, min(b, 12) / 255.0, 0.72)
        grad.add_color_stop_rgba(0.55, min(r, 8) / 255.0, min(g, 9) / 255.0, min(b, 12) / 255.0, 0.28)
        grad.add_color_stop_rgba(1.0, 0.0, 0.0, 0.0, 0.06)
        cr.set_source(grad)
        cr.rectangle(0.0, 0.0, w, h)
        cr.fill()

        # Équerres viseur 1 px aux 4 coins
        cr.set_source_rgba(ar / 255.0, ag / 255.0, ab / 255.0, 0.34)
        cr.set_line_width(1.0)
        m = 32.0
        cl = 22.0
        for cx_p, cy_p, dx, dy in (
            (m, m, cl, cl),
            (w - m, m, -cl, cl),
            (m, h - m, cl, -cl),
            (w - m, h - m, -cl, -cl),
        ):
            cr.move_to(cx_p, cy_p)
            cr.line_to(cx_p + dx, cy_p)
            cr.move_to(cx_p, cy_p)
            cr.line_to(cx_p, cy_p + dy)
        cr.stroke()
        cr.restore()
        return False

    def _on_delete_event(self, *_args: Any) -> bool:
        # Interdit toute fermeture externe (Alt+F4, wmctrl, clic X) tant que non déverrouillé
        return not self._unlocked

    def _on_map_event(self, *_args: Any) -> bool:
        if os.environ.get("PROJECT_K_DRY_RUN") != "1":
            self._engage_lock_guard()
        return False

    def _on_lock_destroy(self, *_args: Any) -> None:
        self._release_lock_guard()
        if Gtk.main_level() > 0:
            Gtk.main_quit()

    def _engage_lock_guard(self) -> None:
        if self._guard_engaged:
            return
        self._guard_engaged = True
        try:
            lf = lock_state_file()
            lf.parent.mkdir(parents=True, exist_ok=True)
            lf.write_text(f"{os.getpid()}\n", encoding="utf-8")
        except OSError:
            pass
        if shutil.which("pkill"):
            for pat in ("[p]k-switch\\.py", "[p]k-hud\\.py"):
                subprocess.run(["pkill", "-f", pat], capture_output=True)
            subprocess.run(["pkill", "-x", "wofi"], capture_output=True)
        set_hypr_lock_submap(True)
        try:
            disp = self.get_display()
            gdk_win = self.get_window()
            if disp is not None and gdk_win is not None:
                seat = disp.get_default_seat()
                if seat is not None:
                    status = seat.grab(gdk_win, Gdk.SeatCapabilities.ALL, True, None, None, None)
                    if status == Gdk.GrabStatus.SUCCESS:
                        self._grabbed_seat = seat
        except Exception:
            self._grabbed_seat = None

    def _release_lock_guard(self) -> None:
        if self._grabbed_seat is not None:
            try:
                self._grabbed_seat.ungrab()
            except Exception:
                pass
            self._grabbed_seat = None
        if self._guard_engaged:
            self._guard_engaged = False
            set_hypr_lock_submap(False)
            try:
                lock_state_file().unlink(missing_ok=True)
            except OSError:
                pass

    def _tick_clock(self) -> bool:
        self.lbl_time.set_text(time.strftime("%H"))
        if hasattr(self, "lbl_min"):
            self.lbl_min.set_text(time.strftime("%M"))
        return True

    def _on_key(self, _w: Any, ev: Gdk.EventKey) -> bool:
        keyname = Gdk.keyval_name(ev.keyval) or ""
        if not is_key_allowed_while_locked(keyname, int(getattr(ev, "state", 0) or 0)):
            return True
        if not self.entry.has_focus():
            self.entry.grab_focus()
        return False

    def _on_submit(self, entry: Gtk.Entry) -> None:
        if self._checking:
            return
        pw = entry.get_text()
        self._checking = True
        self.entry.set_sensitive(False)
        self.lbl_msg.set_text("vérification...")

        def worker() -> None:
            ok = verify_unix_password(self.user, pw)
            GLib.idle_add(self._on_auth_done, ok)

        threading.Thread(target=worker, daemon=True).start()

    def _on_auth_done(self, ok: bool) -> bool:
        self._checking = False
        if ok:
            self._unlocked = True
            self._release_lock_guard()
            if Gtk.main_level() > 0:
                Gtk.main_quit()
        else:
            self.entry.set_sensitive(True)
            self.entry.set_text("")
            self.entry.grab_focus()
            self.lbl_msg.get_style_context().remove_class("pk-lock-sub")
            self.lbl_msg.get_style_context().add_class("pk-lock-err")
            self.lbl_msg.set_text("ACCÈS REFUSÉ — réessaie")
        return False


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Project_K — Écran de verrouillage natif")
    parser.add_argument("--self-test", "--check", dest="self_test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        assert not is_key_allowed_while_locked("Tab", 0)
        assert not is_key_allowed_while_locked("F4", int(Gdk.ModifierType.MOD1_MASK))
        assert is_key_allowed_while_locked("a", 0)
        assert is_key_allowed_while_locked("Return", 0)
        print(f"LOCK SELF-TEST OK (layershell={GtkLayerShell is not None})")
        return 0
    win = LockScreenWindow()
    covers: list[Gtk.Window] = []
    disp = Gdk.Display.get_default()
    if disp is not None and GtkLayerShell is not None and disp.get_n_monitors() > 1:
        prim = disp.get_primary_monitor() or disp.get_monitor(0)
        for mi in range(disp.get_n_monitors()):
            mon = disp.get_monitor(mi)
            if mon is None or mon == prim:
                continue
            cw = Gtk.Window(title="PROJECT_K // LOCK")
            cw.set_decorated(False)
            cw.set_app_paintable(True)
            cw.connect("draw", lambda _w, cr: (cr.set_operator(cairo.OPERATOR_SOURCE), cr.set_source_rgb(0.02, 0.024, 0.032), cr.paint(), False)[3])
            GtkLayerShell.init_for_window(cw)
            GtkLayerShell.set_monitor(cw, mon)
            GtkLayerShell.set_layer(cw, GtkLayerShell.Layer.OVERLAY)
            GtkLayerShell.set_namespace(cw, "pk-lock-cover")
            GtkLayerShell.set_exclusive_zone(cw, -1)
            for edge in (GtkLayerShell.Edge.TOP, GtkLayerShell.Edge.BOTTOM, GtkLayerShell.Edge.LEFT, GtkLayerShell.Edge.RIGHT):
                GtkLayerShell.set_anchor(cw, edge, True)
                GtkLayerShell.set_margin(cw, edge, 0)
            cw.show_all()
            covers.append(cw)
    win.show_all()
    win.present()
    GLib.idle_add(win.entry.grab_focus)
    try:
        Gtk.main()
    finally:
        win._release_lock_guard()
        for cw in covers:
            cw.destroy()
    return 0


if __name__ == "__main__":
    sys.exit(main())
