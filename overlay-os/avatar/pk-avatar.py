#!/usr/bin/env python3
"""
Project_K — Avatar Bureau Cybernétique Minimaliste ("Capri / Jarvis Wireframe") (`overlay-os/avatar/pk-avatar.py`).
Petit widget flottant noir & blanc cybernétique (0% CPU au repos, LayerShell sans bordure)
épinglé dans le coin inférieur droit du bureau : un clic ouvre ou focalise l'Agent IA.
"""

import argparse
from ctypes import CDLL
import math
import os
from pathlib import Path
import socket
import subprocess
import sys
from typing import Any, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import cairo
import gi

if (
    os.environ.get("PROJECT_K_DRY_RUN") != "1"
    and os.environ.get("WAYLAND_DISPLAY")
    and "--self-test" not in sys.argv
    and "--check" not in sys.argv
):
    for _lib_name in ("libgtk-layer-shell.so.0", "libgtk-layer-shell.so"):
        try:
            CDLL(_lib_name)
            break
        except OSError:
            pass

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk

try:
    gi.require_version("GtkLayerShell", "0.1")
    from gi.repository import GtkLayerShell

    HAS_LAYER_SHELL = True
except Exception:
    GtkLayerShell = None
    HAS_LAYER_SHELL = False

from app.theme_engine import ThemeEngine, _hex_to_rgb  # noqa: E402


def _focus_or_launch_agent(dry_run: bool = False, action: str = "toggle") -> bool:
    """Bascule le HUD conversationnel Agent IA via `agent.sock` (toggle ou voice), sinon lance `pk_agent.py`."""
    if dry_run:
        return True
    act = "voice" if str(action).strip().lower() == "voice" else "toggle"
    xdg = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}").strip()
    agent_sock = Path(xdg) / "project_k" / "agent.sock"
    if not agent_sock.exists():
        agent_sock = Path(f"/tmp/project_k_{os.getuid()}") / "agent.sock"
    if agent_sock.exists():
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s_ipc:
                s_ipc.settimeout(0.15)
                s_ipc.connect(str(agent_sock))
                s_ipc.sendall((act + "\n").encode("utf-8"))
                s_ipc.recv(128)
            return True
        except OSError:
            pass

    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "").strip()
    sock = Path(xdg) / "hypr" / sig / ".socket.sock" if sig else None
    if sock is not None and sock.exists():
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(0.1)
                s.connect(str(sock))
                s.sendall(b"j/clients")
                chunks: list[bytes] = []
                while True:
                    chunk = s.recv(4096)
                    if not chunk:
                        break
                    chunks.append(chunk)
            import json

            clients = json.loads(b"".join(chunks).decode("utf-8", errors="ignore") or "[]")
            for c in clients:
                if "pk_agent" in str(c.get("class", "")).lower() or "agent ia" in str(c.get("title", "")).lower():
                    addr = str(c.get("address", ""))
                    if addr:
                        import json as _json

                        def _send_sock(cmd_s: str) -> bool:
                            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sx:
                                sx.settimeout(0.15)
                                sx.connect(str(sock))
                                sx.sendall(cmd_s.encode("utf-8"))
                                rep = sx.recv(1024).decode("utf-8", errors="ignore").lower()
                            return "error:" not in rep and "dispatch in lua" not in rep

                        if not _send_sock(
                            f"[[BATCH]]dispatch focuswindow address:{addr};dispatch alterzorder top,address:{addr}"
                        ):
                            a_lit = _json.dumps(f"address:{addr}")
                            _send_sock(f"dispatch hl.dsp.focus({{ window = {a_lit} }})")
                            _send_sock(f"dispatch hl.dsp.window.alter_zorder({{ mode = \"top\", window = {a_lit} }})")
                            _send_sock("dispatch hl.dsp.window.bring_to_top()")
                        return True
        except Exception:
            pass

    agent_py = PROJECT_ROOT / "app" / "pk_agent.py"
    if not agent_py.exists():
        agent_py = Path.home() / ".local" / "share" / "project_k" / "app" / "pk_agent.py"
    if agent_py.exists():
        subprocess.Popen([sys.executable, str(agent_py), "--voice" if act == "voice" else "--toggle"], start_new_session=True)
        return True
    return False


AVATAR_POS_PATH = Path.home() / ".config" / "project_k" / "avatar_pos.json"


def _avatar_sock_path() -> Path:
    xdg = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    base = (Path(xdg) / "project_k") if xdg else Path(f"/tmp/project_k_{os.getuid()}")
    base.mkdir(parents=True, exist_ok=True)
    return base / "avatar.sock"


def _avatar_pos_file() -> Path:
    env_p = os.environ.get("PROJECT_K_AVATAR_POS_PATH", "").strip()
    if env_p:
        return Path(os.path.expanduser(env_p))
    return AVATAR_POS_PATH


def _load_avatar_state() -> dict[str, Any]:
    try:
        fp = _avatar_pos_file()
        if fp.is_file():
            import json as _json

            data = _json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _save_avatar_state(data: dict[str, Any]) -> None:
    try:
        import json as _json

        fp = _avatar_pos_file()
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(_json.dumps(data, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass


def load_avatar_pos() -> tuple[int, int]:
    """Charge la marge `(right, bottom)` persistée pour l'avatar flottant."""
    data = _load_avatar_state()
    try:
        r = max(0, min(3840, int(data.get("right", 18))))
        b = max(0, min(2160, int(data.get("bottom", 18))))
        return r, b
    except Exception:
        return 18, 18


def save_avatar_pos(right: int, bottom: int) -> tuple[int, int]:
    """Persiste la marge `(right, bottom)` de l'avatar flottant."""
    r = max(0, min(3840, int(right)))
    b = max(0, min(2160, int(bottom)))
    data = _load_avatar_state()
    data["right"] = r
    data["bottom"] = b
    _save_avatar_state(data)
    return r, b


def _hypr_sock_path() -> Optional[Path]:
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "").strip()
    if not sig:
        return None
    xdg = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}").strip()
    for base in (Path(xdg) / "hypr" / sig, Path("/tmp/hypr") / sig):
        cand = base / ".socket.sock"
        if cand.exists():
            return cand
    return None


def _hypr_query_json(cmd: bytes) -> Any:
    sp = _hypr_sock_path()
    if sp is None:
        return None
    try:
        import json as _json

        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(0.15)
            s.connect(str(sp))
            s.sendall(cmd)
            chunks: list[bytes] = []
            while True:
                part = s.recv(4096)
                if not part:
                    break
                chunks.append(part)
        return _json.loads(b"".join(chunks).decode("utf-8", errors="ignore") or "null")
    except Exception:
        return None


def _hypr_move_avatar(x: int, y: int) -> None:
    sp = _hypr_sock_path()
    if sp is None:
        return
    addr = ""
    clients = _hypr_query_json(b"j/clients")
    if isinstance(clients, list):
        for c in clients:
            if isinstance(c, dict) and str(c.get("title", "")).strip() == "PROJECT_K // AVATAR":
                addr = str(c.get("address", "")).strip()
                break
    cmds: list[str] = []
    if addr:
        cmds.append(f"dispatch movewindowpixel exact {int(x)} {int(y)},address:{addr}")
    cmds.append(f"dispatch movewindowpixel exact {int(x)} {int(y)},title:^(PROJECT_K // AVATAR)$")
    if addr:
        import json as _json

        a_lit = _json.dumps(f"address:{addr}")
        cmds.append(f"dispatch hl.dsp.window.move({{ x = {int(x)}, y = {int(y)}, relative = false, window = {a_lit} }})")
    for cmd in cmds:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(0.12)
                s.connect(str(sp))
                s.sendall(cmd.encode("utf-8"))
                rep = s.recv(512).decode("utf-8", errors="ignore").lower()
            if "error:" not in rep and "dispatch in lua" not in rep:
                return
        except Exception:
            continue


class CyberAvatarWindow(Gtk.Window):
    """Widget bureau ultra-léger façon noyau Jarvis/Capri (fenêtre flottante native Hyprland, drag fluide)."""

    def __init__(self, theme_engine: Optional[ThemeEngine] = None, standalone: bool = True) -> None:
        super().__init__(title="PROJECT_K // AVATAR")
        self.te = theme_engine or ThemeEngine(dry_run=os.environ.get("PROJECT_K_DRY_RUN") == "1")
        self.standalone = standalone
        self._hovered = False
        self._theme_mon: Any = None
        self._margin_right, self._margin_bottom = load_avatar_pos()
        self._press_xy: Optional[tuple[float, float]] = None
        self._drag_started = False
        self._save_timer_id = 0
        self._masked: bool = False
        self._input_region_active: bool = True
        self._boot_positioned: bool = (
            os.environ.get("PROJECT_K_DRY_RUN") == "1"
            or not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
        )

        self.set_decorated(False)
        self.set_resizable(False)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_keep_above(True)
        self.set_default_size(68, 68)
        self.set_size_request(68, 68)
        self.set_accept_focus(False)

        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual and screen.is_composited():
            self.set_visual(visual)
        self.set_app_paintable(True)

        self.canvas = Gtk.DrawingArea()
        self.canvas.set_size_request(68, 68)
        self.canvas.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.BUTTON_RELEASE_MASK
            | Gdk.EventMask.POINTER_MOTION_MASK
            | Gdk.EventMask.ENTER_NOTIFY_MASK
            | Gdk.EventMask.LEAVE_NOTIFY_MASK
        )
        self.canvas.connect("draw", self._on_draw)
        self.canvas.connect("enter-notify-event", self._on_enter)
        self.canvas.connect("leave-notify-event", self._on_leave)
        self.canvas.connect("button-press-event", self._on_press)
        self.canvas.connect("motion-notify-event", self._on_motion)
        self.canvas.connect("button-release-event", self._on_release)
        self.add(self.canvas)

        self._ipc_srv: Optional[socket.socket] = None
        self._ipc_watch_id: int = 0
        self._watch_theme_file()
        self.connect("map-event", self._on_map_event)
        self.connect("destroy", self._on_destroy)
        if os.environ.get("PROJECT_K_DRY_RUN") != "1":
            self._start_avatar_ipc()
        if os.environ.get("PROJECT_K_DRY_RUN") != "1" and os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
            GLib.idle_add(self._restore_initial_pos)
            GLib.timeout_add(40, self._restore_initial_pos)

    def _start_avatar_ipc(self) -> None:
        sp = _avatar_sock_path()
        try:
            sp.unlink(missing_ok=True)
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(str(sp))
            os.chmod(sp, 0o600)
            srv.listen(4)
            srv.setblocking(False)
            self._ipc_srv = srv
            self._ipc_watch_id = GLib.io_add_watch(srv.fileno(), GLib.IO_IN, self._on_avatar_ipc)
        except OSError:
            self._ipc_srv = None

    def set_masked(self, masked: bool) -> None:
        """Masque ou réaffiche l'avatar sans détruire sa surface Wayland (réactive explicitement la zone de clic)."""
        self._masked = bool(masked)
        self._input_region_active = not self._masked
        if self._masked:
            self._hovered = False
            self._press_xy = None
            self._drag_started = False
            reg = cairo.Region()
        else:
            w = max(68, int(self.get_allocated_width() or 68))
            h = max(68, int(self.get_allocated_height() or 68))
            reg = cairo.Region(cairo.RectangleInt(0, 0, w, h))
        try:
            self.input_shape_combine_region(reg)
        except Exception:
            pass
        gdk_win = self.get_window()
        if gdk_win is not None:
            try:
                gdk_win.input_shape_combine_region(reg, 0, 0)
            except Exception:
                pass
        self.canvas.queue_draw()

    def _on_avatar_ipc(self, _fd: int, _cond: Any) -> bool:
        if self._ipc_srv is None:
            return False
        try:
            conn, _ = self._ipc_srv.accept()
            with conn:
                conn.settimeout(0.1)
                cmd = conn.recv(64).decode("utf-8", errors="ignore").strip().lower()
                if cmd == "hide":
                    self.set_masked(True)
                elif cmd == "show":
                    self.set_masked(False)
                conn.sendall(b"OK\n")
        except OSError:
            pass
        return True

    def _watch_theme_file(self) -> None:
        try:
            gfile = Gio.File.new_for_path(str(self.te.config_path))
            self._theme_mon = gfile.monitor_file(Gio.FileMonitorFlags.NONE, None)
            self._theme_mon.connect("changed", lambda *_a: (self.te.load_settings(force=True) if hasattr(self.te, "load_settings") else None, self.canvas.queue_draw()))
        except Exception:
            self._theme_mon = None

    def _on_destroy(self, *_args: Any) -> None:
        if self._ipc_watch_id:
            try:
                GLib.source_remove(self._ipc_watch_id)
            except Exception:
                pass
            self._ipc_watch_id = 0
        if self._ipc_srv is not None:
            try:
                self._ipc_srv.close()
                _avatar_sock_path().unlink(missing_ok=True)
            except Exception:
                pass
            self._ipc_srv = None
        if self._theme_mon is not None:
            try:
                self._theme_mon.cancel()
            except Exception:
                pass
            self._theme_mon = None
        if self.standalone:
            Gtk.main_quit()

    def _on_enter(self, *_args: Any) -> bool:
        self._hovered = True
        self.canvas.queue_draw()
        return False

    def _on_leave(self, *_args: Any) -> bool:
        self._hovered = False
        self.canvas.queue_draw()
        return False

    def _focused_monitor_size(self) -> tuple[int, int]:
        mw, mh = 1440, 900
        mons = _hypr_query_json(b"j/monitors")
        if isinstance(mons, list) and mons:
            mon = next((m for m in mons if isinstance(m, dict) and m.get("focused")), mons[0])
            if isinstance(mon, dict):
                mw = max(320, int(mon.get("width", mw) or mw))
                mh = max(240, int(mon.get("height", mh) or mh))
        return mw, mh

    def _on_map_event(self, *_args: Any) -> bool:
        if not self._boot_positioned and os.environ.get("PROJECT_K_DRY_RUN") != "1" and os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
            self._restore_initial_pos()
            GLib.timeout_add(40, self._restore_initial_pos)
        return False

    def _default_bottom_right_xy(self) -> tuple[int, int]:
        mw, mh = self._focused_monitor_size()
        r, b = load_avatar_pos()
        return max(0, mw - 68 - r), max(0, mh - 68 - b)

    def _restore_initial_pos(self) -> bool:
        data = _load_avatar_state()
        mw, mh = self._focused_monitor_size()
        if "x" in data and "y" in data:
            try:
                tx = max(0, min(mw - 68, int(data["x"])))
                ty = max(0, min(mh - 68, int(data["y"])))
                _hypr_move_avatar(tx, ty)
                self._boot_positioned = True
                self.canvas.queue_draw()
                return False
            except Exception:
                pass
        tx, ty = self._default_bottom_right_xy()
        _hypr_move_avatar(tx, ty)
        self._boot_positioned = True
        self.canvas.queue_draw()
        return False

    def _persist_hypr_pos(self) -> bool:
        self._save_timer_id = 0
        clients = _hypr_query_json(b"j/clients")
        if isinstance(clients, list):
            for c in clients:
                if isinstance(c, dict) and str(c.get("title", "")).strip() == "PROJECT_K // AVATAR":
                    at = c.get("at")
                    if isinstance(at, (list, tuple)) and len(at) >= 2:
                        data = _load_avatar_state()
                        data["x"] = int(at[0])
                        data["y"] = int(at[1])
                        _save_avatar_state(data)
                        break
        return False

    def _reset_position(self) -> None:
        data = {"right": 18, "bottom": 18}
        _save_avatar_state(data)
        self._margin_right, self._margin_bottom = 18, 18
        if os.environ.get("PROJECT_K_DRY_RUN") != "1":
            tx, ty = self._default_bottom_right_xy()
            _hypr_move_avatar(tx, ty)

    def _on_press(self, _w: Gtk.Widget, ev: Any) -> bool:
        if self._masked:
            return False
        btn = getattr(ev, "button", 1)
        dry = os.environ.get("PROJECT_K_DRY_RUN") == "1"
        if btn == 1:
            self._press_xy = (float(getattr(ev, "x", 0.0)), float(getattr(ev, "y", 0.0)))
            self._drag_started = False
            return True
        if btn == 2:
            if not dry:
                self._persist_hypr_pos()
                self.set_masked(True)
            _focus_or_launch_agent(dry_run=dry, action="voice")
            return True
        if btn == 3:
            menu = Gtk.Menu()
            it_voice = Gtk.MenuItem(label="◎ Commande vocale")
            it_voice.connect("activate", lambda *_: _focus_or_launch_agent(dry_run=dry, action="voice"))
            menu.append(it_voice)
            it_open = Gtk.MenuItem(label="⚡ Ouvrir Agent IA")
            it_open.connect("activate", lambda *_: _focus_or_launch_agent(dry_run=dry, action="toggle"))
            menu.append(it_open)
            it_3d = Gtk.MenuItem(label="◈ Second Cerveau 3D")
            it_3d.connect(
                "activate",
                lambda *_: (None if dry else subprocess.Popen([str(PROJECT_ROOT / "pkctl"), "spatial3d"], start_new_session=True)),
            )
            menu.append(it_3d)
            it_reset = Gtk.MenuItem(label="↺ Réinitialiser la position")
            it_reset.connect("activate", lambda *_: self._reset_position())
            menu.append(it_reset)
            it_hide = Gtk.MenuItem(label="× Masquer l'avatar")
            it_hide.connect("activate", lambda *_: self.destroy())
            menu.append(it_hide)
            menu.show_all()
            menu.popup_at_pointer(ev)
            return True
        return False

    def _on_motion(self, _w: Gtk.Widget, ev: Any) -> bool:
        if self._masked or self._press_xy is None or self._drag_started:
            return False
        state = getattr(ev, "state", 0)
        if not (state & Gdk.ModifierType.BUTTON1_MASK):
            return False
        dx = float(getattr(ev, "x", 0.0)) - self._press_xy[0]
        dy = float(getattr(ev, "y", 0.0)) - self._press_xy[1]
        if math.hypot(dx, dy) > 6.0:
            self._drag_started = True
            self._press_xy = None
            try:
                self.begin_move_drag(
                    1,
                    int(getattr(ev, "x_root", 0)),
                    int(getattr(ev, "y_root", 0)),
                    int(getattr(ev, "time", 0)),
                )
            except Exception:
                pass
            if self._save_timer_id:
                try:
                    GLib.source_remove(self._save_timer_id)
                except Exception:
                    pass
            self._save_timer_id = GLib.timeout_add(600, self._persist_hypr_pos)
            return True
        return False

    def _on_release(self, _w: Gtk.Widget, ev: Any) -> bool:
        if self._masked or getattr(ev, "button", 1) != 1:
            return False
        was_drag = self._drag_started
        self._press_xy = None
        self._drag_started = False
        if was_drag:
            if self._save_timer_id:
                try:
                    GLib.source_remove(self._save_timer_id)
                except Exception:
                    pass
            self._save_timer_id = GLib.timeout_add(250, self._persist_hypr_pos)
            return True
        dry = os.environ.get("PROJECT_K_DRY_RUN") == "1"
        if not dry:
            self._persist_hypr_pos()
            self.set_masked(True)
        _focus_or_launch_agent(dry_run=dry, action="toggle")
        return True

    def _on_draw(self, da: Gtk.DrawingArea, cr: cairo.Context) -> bool:
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        if self._masked or not self._boot_positioned:
            return False
        cr.set_operator(cairo.OPERATOR_OVER)
        try:
            self.te.settings = self.te.load_settings()
        except Exception:
            pass
        theme = self.te.get_active_theme()
        c = theme["colors"]
        ar, ag, ab = _hex_to_rgb(c.get("accent", "#ffffff"), (255, 255, 255))
        sr, sg, sb = _hex_to_rgb(c.get("accent_secondary", "#ff4b2b"), (255, 75, 43))
        br, bg, bb = c.get("bg_rgb", [8, 8, 12])

        w = float(da.get_allocated_width() or 68)
        h = float(da.get_allocated_height() or 68)
        cx, cy = w * 0.5, h * 0.5
        R = min(w, h) * 0.43

        # Halo radial discret (verre optique cyberpunk, 0 % CPU au repos)
        glow = cairo.RadialGradient(cx, cy, R * 0.15, cx, cy, R * 1.15)
        glow.add_color_stop_rgba(0.0, ar / 255.0, ag / 255.0, ab / 255.0, 0.24 if self._hovered else 0.12)
        glow.add_color_stop_rgba(0.75, ar / 255.0, ag / 255.0, ab / 255.0, 0.08 if self._hovered else 0.02)
        glow.add_color_stop_rgba(1.0, 0.0, 0.0, 0.0, 0.0)
        cr.set_source(glow)
        cr.arc(cx, cy, R * 1.15, 0.0, math.tau)
        cr.fill()

        # Disque obsidienne translucide + anneau externe fin
        cr.arc(cx, cy, R, 0.0, math.tau)
        cr.set_source_rgba(br / 255.0, bg / 255.0, bb / 255.0, 0.90 if self._hovered else 0.80)
        cr.fill_preserve()
        cr.set_source_rgba(ar / 255.0, ag / 255.0, ab / 255.0, 0.72 if self._hovered else 0.34)
        cr.set_line_width(1.25 if self._hovered else 0.95)
        cr.stroke()

        # Arcs orbitaux asymétriques style Jarvis / Neomas
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_source_rgba(ar / 255.0, ag / 255.0, ab / 255.0, 0.95 if self._hovered else 0.65)
        cr.set_line_width(1.9 if self._hovered else 1.5)
        cr.arc(cx, cy, R * 0.79, -math.pi * 0.78, math.pi * 0.18)
        cr.stroke()
        cr.set_source_rgba(sr / 255.0, sg / 255.0, sb / 255.0, 0.92 if self._hovered else 0.70)
        cr.set_line_width(1.5)
        cr.arc(cx, cy, R * 0.79, math.pi * 0.42, math.pi * 0.95)
        cr.stroke()

        # 4 micro-repères cardinaux fins
        cr.set_source_rgba(ar / 255.0, ag / 255.0, ab / 255.0, 0.46 if self._hovered else 0.28)
        cr.set_line_width(0.9)
        for deg in (0, 90, 180, 270):
            rad = math.radians(deg)
            cr.move_to(cx + R * 0.56 * math.cos(rad), cy + R * 0.56 * math.sin(rad))
            cr.line_to(cx + R * 0.66 * math.cos(rad), cy + R * 0.66 * math.sin(rad))
        cr.stroke()

        # Noyau losange lumineux central (signature épurée sans visage enfantin)
        d_out = R * (0.44 if self._hovered else 0.39)
        cr.new_path()
        cr.move_to(cx, cy - d_out)
        cr.line_to(cx + d_out, cy)
        cr.line_to(cx, cy + d_out)
        cr.line_to(cx - d_out, cy)
        cr.close_path()
        cr.set_source_rgba(ar / 255.0, ag / 255.0, ab / 255.0, 0.18 if self._hovered else 0.10)
        cr.fill_preserve()
        cr.set_source_rgba(ar / 255.0, ag / 255.0, ab / 255.0, 0.98 if self._hovered else 0.86)
        cr.set_line_width(1.5 if self._hovered else 1.2)
        cr.stroke()

        # Cœur focal net
        d_in = R * 0.14
        cr.arc(cx, cy, d_in, 0.0, math.tau)
        cr.set_source_rgba(ar / 255.0, ag / 255.0, ab / 255.0, 1.0)
        cr.fill()
        cr.arc(cx + R * 0.56, cy - R * 0.56, 2.1, 0.0, math.tau)
        cr.set_source_rgba(sr / 255.0, sg / 255.0, sb / 255.0, 0.95)
        cr.fill()
        return False


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Project_K — Avatar Bureau Cybernétique")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--self-test", "--check", dest="self_test", action="store_true")
    args = parser.parse_args(argv)

    if args.self_test:
        os.environ["PROJECT_K_DRY_RUN"] = "1"
        win = CyberAvatarWindow(theme_engine=ThemeEngine(dry_run=True), standalone=False)
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 68, 68)
        cr = cairo.Context(surf)
        win._on_draw(win.canvas, cr)
        assert _focus_or_launch_agent(dry_run=True) is True
        win.destroy()
        print("AVATAR SELF-TEST OK")
        return 0

    win = CyberAvatarWindow(standalone=True)
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
