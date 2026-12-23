#!/usr/bin/env python3
"""
Project_K — Écran de Verrouillage Natif GTK3/Wayland (`overlay-os/lock/pk-lock.py`).
Utilisé automatiquement en repli si `hyprlock` échoue (ex. rendu logiciel en VM) ou est absent.
"""

from __future__ import annotations

import argparse
import getpass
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
        pr, pg, pb = c.get("panel_rgb", (14, 15, 20))
        rr = 10 if str(self.te.get_window_rounding_mode()).lower() == "rounded" else 2
        prov = Gtk.CssProvider()
        prov.load_from_data(
            f"""
            window, box {{
                font-family: "JetBrains Mono", "Monospace", monospace;
            }}
            .pk-lock-card {{
                background-color: rgba({pr}, {pg}, {pb}, 0.78);
                border: 1px solid rgba({ar}, {ag}, {ab}, 0.36);
                border-radius: {rr}px;
                padding: 32px 44px;
            }}
            .pk-lock-time {{
                font-size: 68px;
                font-weight: bold;
                color: {c.get("fg", "#f4f4f5")};
                letter-spacing: 3px;
            }}
            .pk-lock-badge {{
                font-size: 10px;
                font-weight: bold;
                color: {c.get("accent", "#ffffff")};
                letter-spacing: 1.8px;
            }}
            .pk-lock-sub {{
                font-size: 10.5px;
                color: {c.get("fg_muted", c.get("muted", "#a1a1aa"))};
                letter-spacing: 1.4px;
            }}
            .pk-lock-sep {{
                background-color: rgba({ar}, {ag}, {ab}, 0.22);
                min-height: 1px;
            }}
            .pk-lock-err {{
                font-size: 11px;
                font-weight: bold;
                color: {c.get("danger", "#ef4444")};
                letter-spacing: 1.1px;
            }}
            entry.pk-lock-entry {{
                background-image: none;
                background-color: rgba(8, 9, 12, 0.88);
                color: {c.get("fg", "#f4f4f5")};
                border: 1px solid rgba({ar}, {ag}, {ab}, 0.44);
                border-radius: {rr}px;
                padding: 10px 14px;
                font-size: 12.5px;
                box-shadow: none;
            }}
            button.pk-lock-btn {{
                background-image: none;
                background-color: rgba({ar}, {ag}, {ab}, 0.10);
                color: {c.get("accent", "#ffffff")};
                border: 1px solid rgba({ar}, {ag}, {ab}, 0.42);
                border-radius: {rr}px;
                padding: 8px 18px;
                font-size: 11px;
                font-weight: bold;
                letter-spacing: 1.4px;
                box-shadow: none;
            }}
            button.pk-lock-btn:hover {{
                background-color: rgba({ar}, {ag}, {ab}, 0.20);
            }}
            """.encode("utf-8")
        )
        scr = Gdk.Screen.get_default()
        if scr is not None:
            Gtk.StyleContext.add_provider_for_screen(scr, prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 2)

    def _build_ui(self) -> None:
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        outer.set_margin_start(28)
        outer.set_margin_end(28)
        outer.set_margin_top(22)
        outer.set_margin_bottom(22)
        self.add(outer)

        # Barre télémétrie supérieure
        hud_top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        lbl_sys = Gtk.Label(label="SYS // PROJECT_K", xalign=0)
        lbl_sys.get_style_context().add_class("pk-lock-sub")
        lbl_sec = Gtk.Label(label="SEC-LOCK // ACTIVE", xalign=1)
        lbl_sec.get_style_context().add_class("pk-lock-badge")
        hud_top.pack_start(lbl_sys, True, True, 0)
        hud_top.pack_end(lbl_sec, False, False, 0)
        outer.pack_start(hud_top, False, False, 0)

        # Monolithe central verre obsidienne
        center = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        center.set_valign(Gtk.Align.CENTER)
        center.set_halign(Gtk.Align.CENTER)
        center.set_size_request(440, -1)
        center.get_style_context().add_class("pk-lock-card")
        outer.pack_start(center, True, True, 0)

        lbl_user = Gtk.Label(label=f"AUTH REQUIRED // {self.user.upper()}")
        lbl_user.get_style_context().add_class("pk-lock-badge")
        center.pack_start(lbl_user, False, False, 0)

        sep1 = Gtk.Box()
        sep1.get_style_context().add_class("pk-lock-sep")
        center.pack_start(sep1, False, False, 2)

        self.lbl_time = Gtk.Label(label=time.strftime("%H:%M:%S"))
        self.lbl_time.get_style_context().add_class("pk-lock-time")
        center.pack_start(self.lbl_time, False, False, 2)

        lbl_date = Gtk.Label(label=time.strftime("%a %d %b %Y").upper())
        lbl_date.get_style_context().add_class("pk-lock-sub")
        center.pack_start(lbl_date, False, False, 0)

        self.entry = Gtk.Entry()
        self.entry.set_visibility(False)
        self.entry.set_width_chars(28)
        self.entry.set_alignment(0.5)
        self.entry.set_placeholder_text("ACCESS KEY // ...")
        self.entry.get_style_context().add_class("pk-lock-entry")
        self.entry.connect("activate", self._on_submit)
        center.pack_start(self.entry, False, False, 8)

        btn_unlock = Gtk.Button(label="UNLOCK")
        btn_unlock.get_style_context().add_class("pk-lock-btn")
        btn_unlock.connect("clicked", lambda *_: self._on_submit(self.entry))
        center.pack_start(btn_unlock, False, False, 2)

        sep2 = Gtk.Box()
        sep2.get_style_context().add_class("pk-lock-sep")
        center.pack_start(sep2, False, False, 2)

        hint = f"ENTER TO UNLOCK · VM: {self.user.upper()}" if self.user in ("arch", "ubuntu") else "ENTER TO UNLOCK  ·  ESC CLEAR"
        self.lbl_msg = Gtk.Label(label=hint)
        self.lbl_msg.get_style_context().add_class("pk-lock-sub")
        center.pack_start(self.lbl_msg, False, False, 0)

    def _on_draw(self, _w: Any, cr: cairo.Context) -> bool:
        t = self.te.get_active_theme()
        r, g, b = t["colors"]["bg_rgb"]
        ar, ag, ab = _hex_to_rgb(t["colors"].get("accent", "#38bdf8"))
        sr, sg, sb = _hex_to_rgb(t["colors"].get("accent_secondary", "#ff4b2b"))
        cr.save()
        # Fond 100 % opaque : zéro visibilité sur la barre, la RAM ou les fenêtres derrière
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgb(min(r, 8) / 255.0, min(g, 10) / 255.0, min(b, 14) / 255.0)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)
        w = max(1.0, float(self.get_allocated_width()))
        h = max(1.0, float(self.get_allocated_height()))

        # Grille architecturale ultra-discrète façon Nihei/HYPE
        cr.set_source_rgba(ar / 255.0, ag / 255.0, ab / 255.0, 0.045)
        cr.set_line_width(1.0)
        for gx in range(80, int(w), 120):
            cr.move_to(float(gx), 0.0)
            cr.line_to(float(gx), h)
        for gy in range(80, int(h), 120):
            cr.move_to(0.0, float(gy))
            cr.line_to(w, float(gy))
        cr.stroke()

        # Cadre de verrouillage + réticules de coins
        cr.set_source_rgba(ar / 255.0, ag / 255.0, ab / 255.0, 0.42)
        cr.set_line_width(1.2)
        m = 28.0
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

        # Ligne de statut supérieure vermillon discrète
        cr.set_source_rgba(sr / 255.0, sg / 255.0, sb / 255.0, 0.55)
        cr.move_to(w * 0.5 - 120.0, m)
        cr.line_to(w * 0.5 + 120.0, m)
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
        self.lbl_time.set_text(time.strftime("%H:%M:%S"))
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
