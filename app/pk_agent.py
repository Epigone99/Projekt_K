#!/usr/bin/env python3
"""
Project_K // AGENT IA — Assistant Cyberpunk Minimaliste (`app/pk_agent.py`).
- Esthétique Cyberpunk futuriste / Edgerunners brute & minimaliste (bandeau vectoriel Cairo 0% CPU au repos).
- Connexion 1-clic style Antigravity vers Google AI Studio (`aistudio.google.com/apikey`), Ollama local ou OpenAI.
- Contrôle direct de l'OS : lecture/modification de fichiers, copier/coller, presse-papier, thèmes et commandes (confirmées par ID).
"""

from __future__ import annotations

import argparse
from ctypes import CDLL
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import threading
import webbrowser
from typing import Any, Dict, List, Optional

if (
    os.environ.get("PROJECT_K_DRY_RUN") != "1"
    and os.environ.get("WAYLAND_DISPLAY")
    and "--self-test" not in sys.argv
    and "--check" not in sys.argv
    and "--prompt" not in sys.argv
):
    for _ls_lib in ("libgtk-layer-shell.so.0", "libgtk-layer-shell.so"):
        try:
            CDLL(_ls_lib)
            break
        except OSError:
            pass

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

try:
    gi.require_version("GtkLayerShell", "0.1")
    from gi.repository import GtkLayerShell  # type: ignore

    HAS_LAYER_SHELL = True
except Exception:
    GtkLayerShell = None
    HAS_LAYER_SHELL = False

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.ai_agent import ProjectKAIAgent  # noqa: E402
from app.pk_viewer import BaseMinimalViewerWindow  # noqa: E402
from app.pk_voice import (  # noqa: E402
    VOICE_PRESETS,
    VoiceRecorder,
    VoiceSpeaker,
    _vosk_module_available,
    detect_stt_backends,
    find_vosk_model,
    get_selected_voice,
    get_tts_status,
    get_voice_settings,
    install_edge_tts_venv,
    install_piper_fr_voice,
    install_vosk_fr_model,
    set_selected_voice,
    set_voice_settings,
    transcribe_audio,
)
from app.pk_widgets import CyberSwitch, SecondBrainCanvas  # noqa: E402
from app.storage_engine import StorageEngine  # noqa: E402
from app.theme_engine import ThemeEngine, _hex_to_rgb  # noqa: E402


def _runtime_base_dir() -> Path:
    xdg = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    base = (Path(xdg) / "project_k") if xdg else Path(f"/tmp/project_k_{os.getuid()}")
    base.mkdir(parents=True, exist_ok=True)
    return base


def _agent_socket_path() -> Path:
    env_s = os.environ.get("PROJECT_K_AGENT_SOCK", "").strip()
    if env_s:
        return Path(os.path.expanduser(env_s)).resolve()
    return _runtime_base_dir() / "agent.sock"


def _agent_session_path() -> Path:
    env_p = os.environ.get("PROJECT_K_AGENT_SESSION_PATH", "").strip()
    if env_p:
        return Path(os.path.expanduser(env_p)).resolve()
    return _runtime_base_dir() / "agent_session.json"


def _avatar_pos_file() -> Path:
    env_p = os.environ.get("PROJECT_K_AVATAR_POS_PATH", "").strip()
    if env_p:
        return Path(os.path.expanduser(env_p))
    return Path.home() / ".config" / "project_k" / "avatar_pos.json"


def _read_avatar_xy() -> tuple[Optional[int], Optional[int]]:
    fp = _avatar_pos_file()
    try:
        if fp.is_file():
            data = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(data, dict) and "x" in data and "y" in data:
                return int(data["x"]), int(data["y"])
    except Exception:
        pass
    return None, None


def _focused_monitor_size() -> tuple[int, int]:
    mw, mh = 1440, 900
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "").strip()
    if not sig:
        return mw, mh
    xdg = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}").strip()
    for base in (Path(xdg) / "hypr" / sig, Path("/tmp/hypr") / sig):
        sock = base / ".socket.sock"
        if not sock.exists():
            continue
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(0.12)
                s.connect(str(sock))
                s.sendall(b"j/monitors")
                chunks: list[bytes] = []
                while True:
                    part = s.recv(4096)
                    if not part:
                        break
                    chunks.append(part)
            mons = json.loads(b"".join(chunks).decode("utf-8", errors="ignore") or "[]")
            if isinstance(mons, list) and mons:
                mon = next((m for m in mons if isinstance(m, dict) and m.get("focused")), mons[0])
                if isinstance(mon, dict):
                    return max(320, int(mon.get("width", mw) or mw)), max(240, int(mon.get("height", mh) or mh))
        except Exception:
            continue
    return mw, mh


def compute_hud_anchor_from_avatar(
    avatar_x: Optional[int],
    avatar_y: Optional[int],
    mon_w: int = 1440,
    mon_h: int = 900,
    hud_w: int = 450,
    hud_h: int = 540,
) -> Dict[str, Any]:
    """Calcule l'ancre LayerShell (`left`/`right`, `top`/`bottom`) et les marges pour ancrer le HUD à l'avatar."""
    mw = max(320, int(mon_w))
    mh = max(240, int(mon_h))
    ax = (mw - 86) if avatar_x is None else max(0, min(mw - 68, int(avatar_x)))
    ay = (mh - 86) if avatar_y is None else max(0, min(mh - 68, int(avatar_y)))

    cx = ax + 34
    cy = ay + 34
    anchor_left = cx < (mw * 0.5)
    anchor_top = cy < (mh * 0.5)

    max_mx = max(14, mw - hud_w - 14)
    max_my = max(48, mh - hud_h - 14)

    if anchor_left:
        margin_left = max(14, min(max_mx, ax))
        margin_right = 0
    else:
        margin_right = max(14, min(max_mx, mw - (ax + 68)))
        margin_left = 0

    if anchor_top:
        margin_top = max(48, min(max_my, ay))
        margin_bottom = 0
    else:
        margin_bottom = max(14, min(mh - hud_h - 48 if mh > hud_h + 62 else 14, mh - (ay + 68)))
        margin_top = 0

    return {
        "anchor_left": anchor_left,
        "anchor_right": not anchor_left,
        "anchor_top": anchor_top,
        "anchor_bottom": not anchor_top,
        "margin_left": int(margin_left),
        "margin_right": int(margin_right),
        "margin_top": int(margin_top),
        "margin_bottom": int(margin_bottom),
    }


def compute_agent_window_xy(
    avatar_x: Optional[int],
    avatar_y: Optional[int],
    mon_w: int = 1440,
    mon_h: int = 900,
    win_w: int = 460,
    win_h: int = 560,
) -> tuple[int, int]:
    """Calcule la position `(x, y)` flottante idéale de la fenêtre Agent IA collée au coin de l'avatar."""
    mw = max(320, int(mon_w))
    mh = max(240, int(mon_h))
    ww = max(260, min(mw - 20, int(win_w)))
    wh = max(280, min(mh - 62, int(win_h)))
    ax = (mw - 86) if avatar_x is None else max(0, min(mw - 68, int(avatar_x)))
    ay = (mh - 86) if avatar_y is None else max(0, min(mh - 68, int(avatar_y)))

    cx = ax + 34
    cy = ay + 34
    tx = ax if cx < (mw * 0.5) else (ax + 68 - ww)
    ty = ay if cy < (mh * 0.5) else (ay + 68 - wh)
    tx = max(12, min(mw - ww - 12, tx))
    ty = max(48, min(mh - wh - 12, ty))
    return int(tx), int(ty)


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
        return json.loads(b"".join(chunks).decode("utf-8", errors="ignore") or "null")
    except Exception:
        return None


def _find_agent_hypr_client() -> Optional[Dict[str, Any]]:
    clients = _hypr_query_json(b"j/clients")
    if not isinstance(clients, list):
        return None
    my_pid = os.getpid()
    for c in clients:
        if isinstance(c, dict) and int(c.get("pid") or -1) == my_pid:
            return c
    for c in clients:
        if isinstance(c, dict) and str(c.get("title") or "").strip() in ("Agent IA", "PROJECT_K // AGENT HUD"):
            return c
    return None


def _hypr_move_agent(x: int, y: int) -> None:
    sp = _hypr_sock_path()
    if sp is None:
        return
    c = _find_agent_hypr_client()
    addr = str(c.get("address") or "").strip() if isinstance(c, dict) else ""
    cmds: list[str] = []
    if addr:
        cmds.append(f"dispatch movewindowpixel exact {int(x)} {int(y)},address:{addr}")
    cmds.append(f"dispatch movewindowpixel exact {int(x)} {int(y)},title:^(Agent IA)$")
    if addr:
        a_lit = json.dumps(f"address:{addr}")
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


def send_agent_ipc(action: str = "toggle", socket_path: Optional[Path] = None, timeout: float = 0.15) -> bool:
    """Envoie une action (toggle / show / hide / close) au HUD Agent IA déjà lancé."""
    spath = Path(socket_path) if socket_path is not None else _agent_socket_path()
    if not spath.exists():
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as cli:
            cli.settimeout(timeout)
            cli.connect(str(spath))
            cli.sendall((action.strip() + "\n").encode("utf-8"))
            cli.recv(128)
        return True
    except OSError:
        return False


def open_browser_url(url: str) -> bool:
    """Ouvre une URL dans Zen Browser / Firefox ou xdg-open sans bloquer l'interface."""
    env = dict(os.environ)
    env.setdefault("MOZ_ENABLE_WAYLAND", "1")
    for candidate in ("zen-browser", "zen", "firefox", "xdg-open"):
        if shutil.which(candidate):
            try:
                subprocess.Popen(
                    [candidate, url],
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                return True
            except Exception:
                pass
    if shutil.which("flatpak"):
        try:
            chk = subprocess.run(["flatpak", "info", "app.zen_browser.zen"], capture_output=True, timeout=2.0)
            if chk.returncode == 0:
                subprocess.Popen(
                    ["flatpak", "run", "app.zen_browser.zen", url],
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                return True
        except Exception:
            pass
    try:
        webbrowser.open(url)
        return True
    except Exception:
        return False


class _AgentIcon(Gtk.DrawingArea):
    """Icône vectorielle Cairo nette (0 tofu, 0 % CPU) héritant de la couleur GTK du bouton parent."""

    def __init__(self, kind: str, size: int = 14) -> None:
        super().__init__()
        self.kind = kind
        self._size = int(size)
        self.set_size_request(self._size, self._size)
        self.set_halign(Gtk.Align.CENTER)
        self.set_valign(Gtk.Align.CENTER)
        self.connect("draw", self._on_draw)

    def set_kind(self, kind: str) -> None:
        if self.kind != kind:
            self.kind = kind
            self.queue_draw()

    def _on_draw(self, w_obj: Gtk.Widget, cr: cairo.Context) -> bool:
        import math

        w = max(10.0, float(w_obj.get_allocated_width() or self._size))
        h = max(10.0, float(w_obj.get_allocated_height() or self._size))
        cx, cy = w * 0.5, h * 0.5
        sc_f = min(w, h) / 14.0

        try:
            ctx = w_obj.get_style_context()
            rgba = ctx.get_color(ctx.get_state())
            r, g, b, a = float(rgba.red), float(rgba.green), float(rgba.blue), float(rgba.alpha)
            if a <= 0.01:
                r, g, b, a = 0.94, 0.95, 0.97, 0.94
        except Exception:
            r, g, b, a = 0.94, 0.95, 0.97, 0.94

        cr.save()
        cr.translate(cx, cy)
        cr.scale(min(w, h) / 11.6, min(w, h) / 11.6)
        cr.set_source_rgba(r, g, b, a)
        cr.set_line_width(1.45)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)

        if self.kind == "settings":
            n_teeth = 8
            r_in, r_out = 3.55, 5.15
            cr.new_path()
            for i in range(n_teeth):
                a0 = (i / n_teeth) * math.tau - math.pi / 2.0
                da = math.tau / n_teeth
                pts = (
                    (r_in * math.cos(a0 + da * 0.14), r_in * math.sin(a0 + da * 0.14)),
                    (r_out * math.cos(a0 + da * 0.28), r_out * math.sin(a0 + da * 0.28)),
                    (r_out * math.cos(a0 + da * 0.56), r_out * math.sin(a0 + da * 0.56)),
                    (r_in * math.cos(a0 + da * 0.70), r_in * math.sin(a0 + da * 0.70)),
                )
                for j, (px, py) in enumerate(pts):
                    if i == 0 and j == 0:
                        cr.move_to(px, py)
                    else:
                        cr.line_to(px, py)
            cr.close_path()
            cr.set_line_width(1.3)
            cr.stroke()
            cr.new_sub_path()
            cr.arc(0.0, 0.0, 1.8, 0.0, math.tau)
            cr.stroke()
        elif self.kind == "send":
            cr.move_to(3.8, -3.2)
            cr.line_to(3.8, 1.2)
            cr.line_to(-4.2, 1.2)
            cr.move_to(-1.6, -1.5)
            cr.line_to(-4.2, 1.2)
            cr.line_to(-1.6, 3.9)
            cr.stroke()
        elif self.kind == "mic":
            cr.new_sub_path()
            cr.arc(0.0, -3.4, 2.0, math.pi, 0.0)
            cr.line_to(2.0, 0.2)
            cr.arc(0.0, 0.2, 2.0, 0.0, math.pi)
            cr.close_path()
            cr.stroke()
            cr.new_sub_path()
            cr.arc(0.0, 0.2, 4.1, 0.12 * math.pi, 0.88 * math.pi)
            cr.stroke()
            cr.move_to(0.0, 4.3)
            cr.line_to(0.0, 6.0)
            cr.move_to(-2.4, 6.0)
            cr.line_to(2.4, 6.0)
            cr.stroke()
        elif self.kind == "stop":
            rad = 1.2
            x0, y0, s = -3.2, -3.2, 6.4
            cr.new_sub_path()
            cr.arc(x0 + s - rad, y0 + rad, rad, -0.5 * math.pi, 0.0)
            cr.arc(x0 + s - rad, y0 + s - rad, rad, 0.0, 0.5 * math.pi)
            cr.arc(x0 + rad, y0 + s - rad, rad, 0.5 * math.pi, math.pi)
            cr.arc(x0 + rad, y0 + rad, rad, math.pi, 1.5 * math.pi)
            cr.close_path()
            cr.fill()
        elif self.kind in ("vol_on", "vol_off"):
            cr.move_to(-5.2, -1.9)
            cr.line_to(-3.1, -1.9)
            cr.line_to(-0.6, -4.3)
            cr.line_to(-0.6, 4.3)
            cr.line_to(-3.1, 1.9)
            cr.line_to(-5.2, 1.9)
            cr.close_path()
            cr.stroke()
            if self.kind == "vol_on":
                cr.new_sub_path()
                cr.arc(-0.4, 0.0, 2.5, -0.35 * math.pi, 0.35 * math.pi)
                cr.stroke()
                cr.new_sub_path()
                cr.arc(-0.4, 0.0, 4.6, -0.35 * math.pi, 0.35 * math.pi)
                cr.stroke()
            else:
                cr.move_to(1.2, -2.2)
                cr.line_to(5.0, 2.2)
                cr.move_to(5.0, -2.2)
                cr.line_to(1.2, 2.2)
                cr.stroke()
        elif self.kind == "trash":
            cr.move_to(-4.8, -3.0)
            cr.line_to(4.8, -3.0)
            cr.move_to(-1.8, -4.7)
            cr.line_to(1.8, -4.7)
            cr.move_to(-3.5, -3.0)
            cr.line_to(-2.9, 4.6)
            cr.line_to(2.9, 4.6)
            cr.line_to(3.5, -3.0)
            cr.move_to(-1.1, -0.8)
            cr.line_to(-1.1, 2.8)
            cr.move_to(1.1, -0.8)
            cr.line_to(1.1, 2.8)
            cr.stroke()
        elif self.kind == "paste":
            cr.move_to(-1.8, -3.4)
            cr.line_to(-3.8, -3.4)
            cr.line_to(-3.8, 4.8)
            cr.line_to(3.8, 4.8)
            cr.line_to(3.8, -3.4)
            cr.line_to(1.8, -3.4)
            cr.stroke()
            cr.rectangle(-1.8, -4.8, 3.6, 2.4)
            cr.stroke()
        cr.restore()
        return False


class AgentWindow(BaseMinimalViewerWindow):
    def __init__(
        self,
        theme_engine: Optional[ThemeEngine] = None,
        storage_engine: Optional[StorageEngine] = None,
        ai_agent: Optional[ProjectKAIAgent] = None,
        standalone: bool = True,
        force_window: bool = False,
        start_voice: bool = False,
    ) -> None:
        # Fenêtre flottante native Hyprland : 100 % déplaçable & redimensionnable, zéro double bordure.
        want_hud = False
        super().__init__(
            Path("agent"),
            "agent",
            theme_engine=theme_engine,
            standalone=standalone,
            width=460,
            height=560,
            layer_shell_mode=False,
        )
        self.storage_engine = storage_engine or StorageEngine(config_path=self.theme_engine.config_path)
        self.ai_agent = ai_agent or ProjectKAIAgent(self.theme_engine, self.storage_engine)
        self.history: List[Dict[str, str]] = []
        self._busy = False
        self._alive = True
        self._start_voice = bool(start_voice)
        self._tts_enabled = bool(get_voice_settings().get("auto_speak", False))
        self._dialogue_mode = False
        self._listening = False
        self._speaking = False
        self._voice_installing = False
        self._voice_level = 0.0
        self._voice_anim_id: int = 0
        self._voice_recorder = VoiceRecorder()
        self._speaker = VoiceSpeaker()
        self._agy_signed_in: Optional[bool] = None
        self._agy_check_pending = False
        self._agy_login_proc: Optional[subprocess.Popen[str]] = None
        self._pending_confirm_id: Optional[str] = None
        self._ipc_srv: Optional[socket.socket] = None
        self._ipc_watch: int = 0
        self._ipc_path: Optional[Path] = None
        self._models_req_id: int = 0
        self._selected_models_prov: str = str(self.ai_agent.get_ai_config().get("provider") or "gemini").lower()
        self._connect_notebook: Optional[Gtk.Notebook] = None

        self._hud_mode = bool(want_hud)
        self._force_window_arg = bool(force_window)
        self.lbl_title.set_text("Agent IA")
        self.set_title("Agent IA")
        self.set_default_size(460, 560)
        self.set_size_request(380, 440)
        # Remplacer la fermeture brutale du bouton × par un masquage propre quand le serveur IPC est actif
        self.connect("delete-event", self._on_delete_event)

        self._hud_css = Gtk.CssProvider()
        self._apply_hud_css()

        # Contrôles intégrés (accessibles à la fois en HUD flottant LayerShell et en mode fenêtre)
        self.btn_model = Gtk.Button(label=self._short_model_label(str(self.ai_agent.get_ai_config().get("model") or "")))
        self.btn_model.get_style_context().add_class("pk-tag")
        self.btn_model.set_tooltip_text("Choisir le fournisseur et le modèle IA")
        self.btn_model.connect("clicked", lambda *_: self._toggle_models_view())

        self.btn_connect = Gtk.Button(label="⚡ compte")
        self.btn_connect.get_style_context().add_class("pk-tag-active")
        self.btn_connect.set_tooltip_text("Connecter Compte Google (`agy login`), Super_Swarm ou Clé API")
        self.btn_connect.connect("clicked", lambda *_: self._toggle_connect_view())

        self._ico_tts = _AgentIcon("vol_on" if self._tts_enabled else "vol_off", size=16)
        self._lbl_tts = Gtk.Label(label="Actif" if self._tts_enabled else "Coupé")
        _tts_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        _tts_box.set_halign(Gtk.Align.CENTER)
        _tts_box.pack_start(self._ico_tts, False, False, 0)
        _tts_box.pack_start(self._lbl_tts, False, False, 0)
        self.btn_tts = Gtk.Button()
        self.btn_tts.add(_tts_box)
        self.btn_tts.set_can_focus(False)
        self._sync_tts_button()
        self.btn_tts.connect("clicked", lambda *_: self._toggle_tts())

        self._ico_clear = _AgentIcon("trash", size=16)
        _clr_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        _clr_box.set_halign(Gtk.Align.CENTER)
        _clr_box.pack_start(self._ico_clear, False, False, 0)
        _clr_box.pack_start(Gtk.Label(label="Vider"), False, False, 0)
        self._btn_clear = Gtk.Button()
        self._btn_clear.add(_clr_box)
        self._btn_clear.get_style_context().add_class("pk-tag")
        self._btn_clear.set_tooltip_text("Vider l'historique de conversation")
        self._btn_clear.connect("clicked", lambda *_: self._clear_chat())

        self._build_ui()
        if standalone and os.environ.get("PROJECT_K_DRY_RUN") != "1":
            self._start_ipc_server()
        self.connect("map-event", self._on_hud_mapped)
        self.connect("destroy", self._on_agent_destroy)
        self._refresh_connection_badge()
        self._probe_agy_async()
        self._append_system_banner()
        self._restore_session()

    def _save_agent_pos(self) -> None:
        if os.environ.get("PROJECT_K_DRY_RUN") == "1" or not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
            return
        c = _find_agent_hypr_client()
        if not isinstance(c, dict):
            return
        at = c.get("at")
        if not (isinstance(at, (list, tuple)) and len(at) >= 2):
            return
        fp = _avatar_pos_file()
        try:
            data = json.loads(fp.read_text(encoding="utf-8")) if fp.is_file() else {}
            if not isinstance(data, dict):
                data = {}
        except Exception:
            data = {}
        ax, ay = _read_avatar_xy()
        data["agent_x"] = int(at[0])
        data["agent_y"] = int(at[1])
        if ax is not None and ay is not None:
            data["agent_for_avatar"] = [int(ax), int(ay)]
        try:
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        except OSError:
            pass

    def _compute_restore_xy(self) -> tuple[int, int]:
        ax, ay = _read_avatar_xy()
        mw, mh = _focused_monitor_size()
        fp = _avatar_pos_file()
        try:
            data = json.loads(fp.read_text(encoding="utf-8")) if fp.is_file() else {}
            if isinstance(data, dict) and "agent_x" in data and "agent_y" in data:
                for_av = data.get("agent_for_avatar")
                av_unchanged = (
                    ax is None
                    or ay is None
                    or (
                        isinstance(for_av, list)
                        and len(for_av) >= 2
                        and abs(int(for_av[0]) - int(ax)) <= 24
                        and abs(int(for_av[1]) - int(ay)) <= 24
                    )
                )
                if av_unchanged:
                    tx = max(12, min(mw - 460 - 12, int(data["agent_x"])))
                    ty = max(48, min(mh - 560 - 12, int(data["agent_y"])))
                    return tx, ty
        except Exception:
            pass
        return compute_agent_window_xy(ax, ay, mon_w=mw, mon_h=mh, win_w=460, win_h=560)

    def _place_agent_window(self) -> bool:
        if os.environ.get("PROJECT_K_DRY_RUN") == "1" or not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
            return False
        if self._force_window_arg:
            return False
        tx, ty = self._compute_restore_xy()
        _hypr_move_agent(tx, ty)
        return False

    def _sync_hud_position_to_avatar(self) -> None:
        self._place_agent_window()

    def _keep_resident(self) -> bool:
        return os.environ.get("PROJECT_K_AGENT_KEEP_RESIDENT") == "1"

    def _save_session(self) -> None:
        if os.environ.get("PROJECT_K_DRY_RUN") == "1" and not os.environ.get("PROJECT_K_AGENT_SESSION_PATH"):
            return
        sp = _agent_session_path()
        try:
            recent = [
                {"role": str(it.get("role") or ""), "text": str(it.get("text") or "")}
                for it in self.history[-24:]
                if isinstance(it, dict) and str(it.get("text") or "").strip()
            ]
            if not recent:
                sp.unlink(missing_ok=True)
                return
            sp.parent.mkdir(parents=True, exist_ok=True)
            tmp = sp.with_suffix(".tmp")
            tmp.write_text(json.dumps({"history": recent}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.chmod(tmp, 0o600)
            tmp.replace(sp)
        except OSError:
            pass

    def _restore_session(self) -> None:
        if os.environ.get("PROJECT_K_DRY_RUN") == "1" and not os.environ.get("PROJECT_K_AGENT_SESSION_PATH"):
            return
        sp = _agent_session_path()
        try:
            if not sp.is_file():
                return
            raw = json.loads(sp.read_text(encoding="utf-8"))
            items = raw.get("history") if isinstance(raw, dict) else None
            if not isinstance(items, list):
                return
            for it in items[-24:]:
                if not isinstance(it, dict):
                    continue
                role = str(it.get("role") or "").strip().lower()
                text = str(it.get("text") or "").strip()
                if not text:
                    continue
                if role in ("user", "assistant"):
                    self.history.append({"role": role, "text": text})
                    self._add_bubble("USER" if role == "user" else "AGENT", text)
        except Exception:
            pass

    def _on_delete_event(self, *_args: Any) -> bool:
        self._save_agent_pos()
        self._save_session()
        if self._keep_resident() and self._ipc_srv is not None and not self._force_window_arg:
            self.hide()
            return True
        self._notify_avatar("show")
        return False

    def close_viewer(self, force_quit: bool = False) -> None:
        self._save_agent_pos()
        self._save_session()
        if not force_quit and self._keep_resident() and self._ipc_srv is not None and not self._force_window_arg:
            self.hide()
            return
        self._notify_avatar("show")
        super().close_viewer()

    def _focus_prompt_clean(self) -> bool:
        """Concentre le focus sur le champ de saisie sans aucune sélection bleue sur les bulles."""
        if hasattr(self, "chat_box"):
            def _clear_labels(w: Gtk.Widget) -> None:
                if isinstance(w, Gtk.Label) and w.get_selectable():
                    w.set_can_focus(False)
                    w.select_region(0, 0)
                elif isinstance(w, Gtk.Container):
                    for ch in w.get_children():
                        _clear_labels(ch)

            _clear_labels(self.chat_box)
        if hasattr(self, "entry_prompt"):
            self.set_focus(self.entry_prompt)
            self.entry_prompt.grab_focus_without_selecting()
            self.entry_prompt.set_position(-1)
        return False

    def _on_hud_mapped(self, *_args: Any) -> bool:
        self._place_agent_window()
        GLib.timeout_add(35, self._place_agent_window)
        if self._start_voice:
            self._start_voice = False
            GLib.idle_add(lambda: (self.toggle_voice_capture(force_start=True), False)[1])
        else:
            self._focus_prompt_clean()
            GLib.idle_add(self._focus_prompt_clean)
        return False

    def _apply_hud_css(self) -> None:
        theme = self.theme_engine.get_active_theme()
        c = theme["colors"]
        ar, ag, ab = _hex_to_rgb(c.get("accent", "#38bdf8"), (56, 189, 248))
        sr, sg, sb = _hex_to_rgb(c.get("accent_secondary", "#ff4b2b"), (255, 75, 43))
        pr, pg, pb = c.get("panel_rgb", [10, 14, 20])
        fg = c.get("fg", "#e8edf3")
        muted = c.get("fg_muted", "#6b7b8d")
        css = f"""
        .pk-hud-shell {{
            background-color: transparent;
            border: 1px solid rgba({ar}, {ag}, {ab}, 0.18);
            border-radius: 10px;
            padding: 10px 12px 12px 12px;
        }}
        .pk-hud-shell-flat {{
            background-color: transparent;
            border: none;
            padding: 2px 4px 4px 4px;
        }}
        .pk-turn-user {{
            background-color: rgba({sr}, {sg}, {sb}, 0.08);
            border-left: 2px solid rgba({sr}, {sg}, {sb}, 0.86);
            border-radius: 8px;
            padding: 7px 11px;
            color: {fg};
        }}
        .pk-turn-agent {{
            background-color: rgba({pr}, {pg}, {pb}, 0.56);
            border-left: 2px solid rgba({ar}, {ag}, {ab}, 0.88);
            border-radius: 8px;
            padding: 7px 11px;
            color: {fg};
        }}
        .pk-turn-sys {{
            background-color: rgba({pr}, {pg}, {pb}, 0.30);
            border-left: 1px solid rgba({ar}, {ag}, {ab}, 0.24);
            border-radius: 8px;
            padding: 5px 10px;
            color: {muted};
        }}
        .pk-turn-role-agent {{
            font-size: 9px;
            font-weight: bold;
            letter-spacing: 1.0px;
            color: {c.get("accent", "#38bdf8")};
        }}
        .pk-turn-role-user {{
            font-size: 9px;
            font-weight: bold;
            letter-spacing: 1.0px;
            color: {c.get("accent_secondary", "#ff4b2b")};
        }}
        .pk-turn-role-sys {{
            font-size: 9px;
            letter-spacing: 0.9px;
            color: {muted};
        }}
        button.pk-agent-icon-btn {{
            padding: 2px;
            min-width: 30px;
            min-height: 28px;
        }}
        label selection, entry selection {{
            background-color: rgba({ar}, {ag}, {ab}, 0.28);
            color: {fg};
        }}
        """
        self._hud_css.load_from_data(css.encode("utf-8"))
        screen = Gdk.Screen.get_default()
        if screen is not None:
            Gtk.StyleContext.add_provider_for_screen(
                screen, self._hud_css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 8
            )

    @staticmethod
    def _notify_avatar(cmd: str) -> None:
        """Masque le bouton flottant quand l'Agent est ouvert, le réaffiche à la fermeture."""
        if os.environ.get("PROJECT_K_DRY_RUN") == "1":
            return
        sp = _runtime_base_dir() / "avatar.sock"
        if not sp.exists():
            return
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(0.08)
                s.connect(str(sp))
                s.sendall((cmd + "\n").encode("utf-8"))
        except OSError:
            pass

    def _start_ipc_server(self) -> None:
        self.connect("show", lambda *_: self._notify_avatar("hide"))
        self.connect("map-event", lambda *_: (self._notify_avatar("hide"), False)[1])
        self.connect("hide", lambda *_: self._notify_avatar("show"))
        self.connect("destroy", lambda *_: self._notify_avatar("show"))
        spath = _agent_socket_path()
        spath.parent.mkdir(parents=True, exist_ok=True)
        spath.unlink(missing_ok=True)
        try:
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(str(spath))
            os.chmod(spath, 0o600)
            srv.listen(6)
            srv.setblocking(False)
            self._ipc_srv = srv
            self._ipc_path = spath
        except OSError:
            self._ipc_srv = None
            return

        def _on_accept(_fd: int, _cond: Any) -> bool:
            srv_obj = self._ipc_srv
            if srv_obj is None:
                return False
            try:
                conn, _ = srv_obj.accept()
            except BlockingIOError:
                return True
            except OSError:
                return False
            try:
                conn.settimeout(0.1)
                cmd = conn.recv(128).decode("utf-8", errors="ignore").strip().lower()
                conn.sendall(b"OK\n")
                if cmd == "toggle":
                    if self.get_visible():
                        if self._keep_resident():
                            self._save_agent_pos()
                            self._save_session()
                            self.hide()
                        else:
                            GLib.idle_add(lambda: (self.close_viewer(), False)[1])
                    else:
                        self.show()
                        self.present()
                        self._place_agent_window()
                        GLib.timeout_add(35, self._place_agent_window)
                        GLib.idle_add(self._focus_prompt_clean)
                elif cmd == "show":
                    self.show()
                    self.present()
                    self._place_agent_window()
                    GLib.timeout_add(35, self._place_agent_window)
                    GLib.idle_add(self._focus_prompt_clean)
                elif cmd == "voice":
                    if hasattr(self, "view_stack"):
                        self.view_stack.set_visible_child_name("chat")
                    self.show()
                    self.present()
                    self._place_agent_window()
                    GLib.timeout_add(35, self._place_agent_window)
                    GLib.idle_add(lambda: (self.toggle_voice_capture(force_start=True), False)[1])
                elif cmd == "hide":
                    if self._keep_resident():
                        self._save_agent_pos()
                        self._save_session()
                        self.hide()
                    else:
                        GLib.idle_add(lambda: (self.close_viewer(), False)[1])
                elif cmd == "close":
                    self.close_viewer(force_quit=True)
            except OSError:
                pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass
            return True

        self._ipc_watch = GLib.io_add_watch(srv.fileno(), GLib.IO_IN, _on_accept)

    def _on_agent_destroy(self, *_args: Any) -> None:
        self._alive = False
        self._listening = False
        self._dialogue_mode = False
        if getattr(self, "_voice_anim_id", 0):
            try:
                GLib.source_remove(self._voice_anim_id)
            except Exception:
                pass
            self._voice_anim_id = 0
        try:
            self._voice_recorder.stop()
        except Exception:
            pass
        try:
            self._speaker.stop()
        except Exception:
            pass
        self._cleanup_agy_proc()
        if getattr(self, "_ipc_watch", 0):
            try:
                GLib.source_remove(self._ipc_watch)
            except Exception:
                pass
            self._ipc_watch = 0
        if getattr(self, "_ipc_srv", None) is not None:
            try:
                self._ipc_srv.close()
            except OSError:
                pass
            self._ipc_srv = None
        if getattr(self, "_ipc_path", None) is not None:
            try:
                self._ipc_path.unlink(missing_ok=True)
            except OSError:
                pass

    def _cleanup_agy_proc(self) -> None:
        proc = getattr(self, "_agy_login_proc", None)
        self._agy_login_proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except Exception:
                    pass

    def _on_base_key_press(self, _widget: Gtk.Widget, event: Gdk.EventKey) -> bool:
        keyname = Gdk.keyval_name(event.keyval) or ""
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        if keyname == "F11" and not self._hud_mode:
            self.toggle_fullscreen()
            return True
        if keyname == "Escape":
            if self._listening or self._dialogue_mode:
                self._dialogue_mode = False
                self._stop_voice_capture(cancel=True)
                return True
            if hasattr(self, "view_stack") and self.view_stack.get_visible_child_name() in ("connect", "models", "voice", "settings"):
                self.view_stack.set_visible_child_name("chat")
                return True
            if self.entry_prompt.get_text().strip():
                self.entry_prompt.set_text("")
                return True
            if self._ipc_srv is not None and not self._force_window_arg:
                self._save_agent_pos()
                self.hide()
            else:
                self.close_viewer()
            return True
        if ctrl and keyname in ("q", "Q", "w", "W"):
            self.close_viewer(force_quit=(keyname in ("q", "Q")))
            return True
        return False

    def _build_ui(self) -> None:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        root.get_style_context().add_class("pk-hud-shell-flat")
        self.body_box.pack_start(root, True, True, 0)

        # 1. Bandeau vectoriel Cairo minimaliste faisant aussi office de poignée de déplacement
        drag_eb = Gtk.EventBox()
        drag_eb.set_visible_window(False)
        drag_eb.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)

        def _on_strip_drag(_w: Gtk.Widget, ev: Any) -> bool:
            if getattr(ev, "button", 0) == 1:
                try:
                    self.begin_move_drag(1, int(getattr(ev, "x_root", 0)), int(getattr(ev, "y_root", 0)), int(getattr(ev, "time", 0)))
                except Exception:
                    pass
                return True
            return False

        drag_eb.connect("button-press-event", _on_strip_drag)
        self.cyber_strip = Gtk.DrawingArea()
        self.cyber_strip.set_size_request(-1, 26)
        self.cyber_strip.connect("draw", self._draw_cyber_strip)
        drag_eb.add(self.cyber_strip)
        root.pack_start(drag_eb, False, False, 0)

        # 2. En-tête épuré : statut discret + un seul bouton Paramètres (⚙)
        meta_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.lbl_conn_info = Gtk.Label(label="", xalign=0)
        self.lbl_conn_info.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_conn_info.set_max_width_chars(28)
        self.lbl_conn_info.get_style_context().add_class("pk-muted")
        meta_row.pack_start(self.lbl_conn_info, True, True, 0)

        self._ico_settings = _AgentIcon("settings", size=18)
        self.btn_settings = Gtk.Button()
        self.btn_settings.add(self._ico_settings)
        self.btn_settings.set_can_focus(False)
        self.btn_settings.get_style_context().add_class("pk-tag")
        self.btn_settings.get_style_context().add_class("pk-agent-icon-btn")
        self.btn_settings.set_tooltip_text("Paramètres de l'Agent (modèle, compte, voix, Super Swarm)")
        self.btn_settings.connect("clicked", lambda *_: self._toggle_settings_view())
        meta_row.pack_end(self.btn_settings, False, False, 0)

        root.pack_start(meta_row, False, False, 0)

        # Contrôles regroupés dans la page dédiée « Paramètres » (tous les attributs conservés)
        self.btn_brain = Gtk.Button(label="◎ Graphe Second Cerveau")
        self.btn_brain.get_style_context().add_class("pk-tag")
        self.btn_brain.set_tooltip_text("Afficher / masquer le graphe Second Cerveau (visualiseur IA)")
        self.btn_brain.connect("clicked", lambda *_: (self._toggle_brain_view(), self.view_stack.set_visible_child_name("chat")))

        self.btn_voice_set = Gtk.Button(label="♪ Voix")
        self.btn_voice_set.get_style_context().add_class("pk-tag")
        self.btn_voice_set.set_tooltip_text("Choisir et écouter un exemple de voix IA")
        self.btn_voice_set.connect("clicked", lambda *_: self._open_voice_picker())

        _ai_cfg = self.ai_agent.get_ai_config()
        _tc = self.theme_engine.get_active_theme()["colors"]
        swarm_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        lbl_sw = Gtk.Label(label="⚡ Mode éco Super Swarm (délégation auto tokens)", xalign=0)
        lbl_sw.set_ellipsize(Pango.EllipsizeMode.END)
        lbl_sw.get_style_context().add_class("pk-muted")
        swarm_row.pack_start(lbl_sw, True, True, 0)
        self.sw_swarm = CyberSwitch(
            active=bool(_ai_cfg.get("super_swarm_enabled", False)),
            accent_hex=_tc.get("accent", "#38bdf8"),
            secondary_hex=_tc.get("accent_secondary", "#ff4b2b"),
            width=54,
            height=20,
        )
        self.sw_swarm.connect_toggled(lambda _w, st: self._on_swarm_toggled(st))
        swarm_row.pack_end(self.sw_swarm, False, False, 0)
        self._swarm_row = swarm_row

        # 2c. Graphe Orbital Second Cerveau façon Neomas/Jarvis (affiché à la demande, 0 % CPU au repos)
        self.brain_canvas = SecondBrainCanvas(
            accent_hex=_tc.get("accent", "#38bdf8"),
            secondary_hex=_tc.get("accent_secondary", "#ff4b2b"),
        )
        self.brain_canvas.set_no_show_all(True)
        self.brain_canvas.hide()
        root.pack_start(self.brain_canvas, False, False, 0)

        # 3. Pile principale : vue conversationnelle fluide + panneau Connexion intégré
        self.view_stack = Gtk.Stack()
        self.view_stack.set_homogeneous(False)
        self.view_stack.set_hhomogeneous(False)
        self.view_stack.set_vhomogeneous(False)
        self.view_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.view_stack.set_transition_duration(90)
        root.pack_start(self.view_stack, True, True, 0)

        chat_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)

        # 3a. Flux de discussion minimaliste sans cartes encadrées
        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.chat_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        sc.add(self.chat_box)
        self.chat_scroll = sc
        chat_page.pack_start(sc, True, True, 0)

        # 3b. Barre de confirmation critique contextuelle (cachée par défaut)
        self.confirm_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.confirm_bar.get_style_context().add_class("pk-turn-agent")
        self.lbl_confirm_txt = Gtk.Label(label="", xalign=0)
        self.lbl_confirm_txt.set_ellipsize(Pango.EllipsizeMode.END)
        self.confirm_bar.pack_start(self.lbl_confirm_txt, True, True, 4)

        btn_yes = Gtk.Button(label="✓ confirmer")
        btn_yes.get_style_context().add_class("pk-tag-active")
        btn_yes.connect("clicked", lambda *_: self._resolve_pending(confirm=True))
        self.confirm_bar.pack_start(btn_yes, False, False, 0)

        btn_no = Gtk.Button(label="× annuler")
        btn_no.get_style_context().add_class("pk-ghost")
        btn_no.connect("clicked", lambda *_: self._resolve_pending(confirm=False))
        self.confirm_bar.pack_start(btn_no, False, False, 0)
        self.confirm_bar.set_no_show_all(True)
        self.confirm_bar.hide()
        chat_page.pack_start(self.confirm_bar, False, False, 0)

        # 3c. Champ de saisie conversationnel fluide + micro vocal
        in_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._ico_voice = _AgentIcon("mic", size=18)
        self.btn_voice = Gtk.Button()
        self.btn_voice.add(self._ico_voice)
        self.btn_voice.set_size_request(32, 30)
        self.btn_voice.get_style_context().add_class("pk-tag")
        self.btn_voice.get_style_context().add_class("pk-agent-icon-btn")
        self.btn_voice.set_can_focus(False)
        self.btn_voice.set_tooltip_text("Commande vocale (clic ou Super+Shift+G)")
        self.btn_voice.connect("clicked", lambda *_: self.toggle_voice_capture())
        in_row.pack_start(self.btn_voice, False, False, 0)

        self.entry_prompt = Gtk.Entry()
        self.entry_prompt.set_width_chars(12)
        self.entry_prompt.set_placeholder_text("❯ parle ou pilote l'OS (ex: ferme zen, ouvre perf, thème cosmic)...")
        self.entry_prompt.get_style_context().add_class("pk-minimal-entry")
        self.entry_prompt.connect("activate", lambda *_: self.send_prompt(self.entry_prompt.get_text()))
        in_row.pack_start(self.entry_prompt, True, True, 0)

        self._ico_send = _AgentIcon("send", size=17)
        self.btn_send = Gtk.Button()
        self.btn_send.add(self._ico_send)
        self.btn_send.set_size_request(32, 30)
        self.btn_send.set_can_focus(False)
        self.btn_send.get_style_context().add_class("pk-tag-active")
        self.btn_send.get_style_context().add_class("pk-agent-icon-btn")
        self.btn_send.set_tooltip_text("Envoyer")
        self.btn_send.connect("clicked", lambda *_: self.send_prompt(self.entry_prompt.get_text()))
        in_row.pack_start(self.btn_send, False, False, 0)
        chat_page.pack_end(in_row, False, False, 0)

        self.view_stack.add_named(chat_page, "chat")
        self.view_stack.add_named(self._build_settings_page(), "settings")
        self.view_stack.add_named(self._build_models_page(), "models")
        self.view_stack.add_named(self._build_voice_page(), "voice")
        self.view_stack.add_named(self._build_connect_page(), "connect")
        self.view_stack.show_all()
        self.view_stack.set_visible_child_name("chat")
        self.set_focus(self.entry_prompt)

    def _toggle_settings_view(self) -> None:
        cur = self.view_stack.get_visible_child_name()
        self.view_stack.set_visible_child_name("chat" if cur == "settings" else "settings")

    def _build_settings_page(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_border_width(6)

        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        lbl_h = Gtk.Label(label="⚙ PARAMÈTRES AGENT IA", xalign=0)
        lbl_h.get_style_context().add_class("pk-section-title")
        hdr.pack_start(lbl_h, True, True, 0)
        btn_back = Gtk.Button(label="← Chat")
        btn_back.get_style_context().add_class("pk-tag")
        btn_back.connect("clicked", lambda *_: self.view_stack.set_visible_child_name("chat"))
        hdr.pack_end(btn_back, False, False, 0)
        box.pack_start(hdr, False, False, 0)

        c_ai = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        c_ai.get_style_context().add_class("pk-settings-section")
        lbl_c_ai = Gtk.Label(label="FOURNISSEUR & MODÈLE", xalign=0)
        lbl_c_ai.get_style_context().add_class("pk-section-title")
        c_ai.pack_start(lbl_c_ai, False, False, 0)
        row_ai = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        row_ai.pack_start(self.btn_connect, True, True, 0)
        row_ai.pack_start(self.btn_model, True, True, 0)
        c_ai.pack_start(row_ai, False, False, 0)
        box.pack_start(c_ai, False, False, 0)

        c_voice = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        c_voice.get_style_context().add_class("pk-settings-section")
        lbl_c_v = Gtk.Label(label="VOIX & LECTURE", xalign=0)
        lbl_c_v.get_style_context().add_class("pk-section-title")
        c_voice.pack_start(lbl_c_v, False, False, 0)
        row_v = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        row_v.pack_start(self.btn_voice_set, True, True, 0)
        row_v.pack_start(self.btn_tts, False, False, 0)
        c_voice.pack_start(row_v, False, False, 0)
        box.pack_start(c_voice, False, False, 0)

        c_opt = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        c_opt.get_style_context().add_class("pk-settings-section")
        lbl_c_o = Gtk.Label(label="OPTIMISATION & OUTILS", xalign=0)
        lbl_c_o.get_style_context().add_class("pk-section-title")
        c_opt.pack_start(lbl_c_o, False, False, 0)
        c_opt.pack_start(self._swarm_row, False, False, 0)
        row_tools = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        row_tools.pack_start(self.btn_brain, True, True, 0)
        row_tools.pack_start(self._btn_clear, False, False, 0)
        c_opt.pack_start(row_tools, False, False, 0)
        box.pack_start(c_opt, False, False, 0)

        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sc.add(box)
        return sc

    def _draw_cyber_strip(self, da: Gtk.DrawingArea, cr: cairo.Context) -> bool:
        theme = self.theme_engine.get_active_theme()
        c = theme["colors"]
        ar, ag, ab = _hex_to_rgb(c.get("accent", "#38bdf8"), (56, 189, 248))
        sr, sg, sb = _hex_to_rgb(c.get("accent_secondary", "#ff4b2b"), (255, 75, 43))
        pr, pg, pb = c.get("panel_rgb", [10, 14, 20])

        w = float(da.get_allocated_width())
        h = float(da.get_allocated_height())

        cr.set_source_rgba(pr / 255.0, pg / 255.0, pb / 255.0, 0.72)
        cr.rectangle(0, 0, w, h)
        cr.fill()

        # Repère d'échelle vectoriel & onde discrète (Space Telemetry)
        cr.set_source_rgba(ar / 255.0, ag / 255.0, ab / 255.0, 0.65)
        cr.set_line_width(1.0)
        cr.move_to(0, h - 1.5)
        cr.line_to(w - 76, h - 1.5)
        cr.line_to(w - 64, 3.0)
        cr.line_to(w, 3.0)
        cr.stroke()

        # Ticks de télémétrie en haut à droite
        cr.set_source_rgba(ar / 255.0, ag / 255.0, ab / 255.0, 0.35)
        for tx in range(int(w - 58), int(w - 8), 8):
            cr.move_to(float(tx), 6.0)
            cr.line_to(float(tx), 10.0)
        cr.stroke()

        # Point d'état actif (vermillon si écoute/busy/offline, cyan si connecté)
        cfg = self.ai_agent.get_ai_config()
        prov = str(cfg.get("provider", "gemini")).upper()
        mdl = str(cfg.get("model", "gemini-helium"))
        live = (
            (prov == "AGY" and bool(self._agy_signed_in))
            or (prov == "GEMINI" and bool(cfg.get("api_key")))
            or prov == "OLLAMA"
            or (prov == "OPENAI" and ("127.0.0.1" in str(cfg.get("openai_base_url") or "") or bool(cfg.get("api_key"))))
        )
        if self._listening or self._busy or not live:
            cr.set_source_rgba(sr / 255.0, sg / 255.0, sb / 255.0, 0.94)
        else:
            cr.set_source_rgba(ar / 255.0, ag / 255.0, ab / 255.0, 0.94)
        cr.arc(10.0, h * 0.5, 3.0, 0.0, 6.28318)
        cr.fill()

        cr.select_font_face("JetBrains Mono", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        cr.set_font_size(9.5)
        if self._listening:
            cr.set_source_rgba(sr / 255.0, sg / 255.0, sb / 255.0, 0.95)
            cr.move_to(20.0, 16.0)
            cr.show_text("NETRUNNER // ÉCOUTE VOCALE")
            lvl = min(1.0, max(0.08, self._voice_level * 6.0))
            for bi in range(10):
                bx = w - 62.0 + bi * 5.0
                weight = max(0.2, 1.0 - abs(bi - 4.5) * 0.14)
                bh = max(3.0, min(h - 8.0, (h - 8.0) * lvl * weight))
                cr.rectangle(bx, h * 0.5 - bh * 0.5, 2.5, bh)
            cr.fill()
        elif self._speaking:
            cr.set_source_rgba(ar / 255.0, ag / 255.0, ab / 255.0, 0.95)
            cr.move_to(20.0, 16.0)
            cr.show_text("NETRUNNER // VOIX ACTIVE")
        else:
            cr.set_source_rgba(ar / 255.0, ag / 255.0, ab / 255.0, 0.92)
            cr.move_to(20.0, 16.0)
            cr.show_text(f"NETRUNNER // {prov} :: {mdl}")
        return False

    def on_theme_changed(self) -> None:
        self._apply_hud_css()
        tc = self.theme_engine.get_active_theme()["colors"]
        ac = tc.get("accent", "#38bdf8")
        sc = tc.get("accent_secondary", "#ff4b2b")
        if hasattr(self, "sw_swarm"):
            self.sw_swarm.set_theme_colors(ac, sc)
        if hasattr(self, "brain_canvas"):
            self.brain_canvas.set_theme_colors(ac, sc)
        self.cyber_strip.queue_draw()

    def _toggle_brain_view(self) -> None:
        if not hasattr(self, "brain_canvas"):
            return
        if self.brain_canvas.get_visible():
            self.brain_canvas.hide()
            self.brain_canvas.set_no_show_all(True)
            self.btn_brain.get_style_context().remove_class("pk-tag-active")
            self.btn_brain.get_style_context().add_class("pk-tag")
        else:
            self.brain_canvas.set_no_show_all(False)
            self.brain_canvas.show()
            self.btn_brain.get_style_context().remove_class("pk-tag")
            self.btn_brain.get_style_context().add_class("pk-tag-active")

    def _on_swarm_toggled(self, enabled: bool) -> None:
        self.ai_agent.set_super_swarm_mode(bool(enabled))
        self.lbl_status.set_text("super swarm éco : ON" if enabled else "super swarm éco : OFF")
        if hasattr(self, "brain_canvas"):
            self.brain_canvas.set_working(bool(enabled), "SWARM", "SWARM ECO ON" if enabled else "SWARM ECO OFF")
            if not enabled:
                self.brain_canvas.set_working(False, "CORE", "IDLE // SYNCHRONISÉ")

    @staticmethod
    def _voice_tier_badge(tier: str) -> str:
        t = (tier or "").upper()
        if "NEURAL" in t:
            return "[HD]"
        if "STUDIO" in t:
            return "[API]"
        if "OFFLINE" in t:
            return "[OFFLINE]"
        return "[SECOURS]"

    def _select_voice_id(self, vid: str) -> str:
        saved = set_selected_voice(vid)
        if hasattr(self, "_voice_sel_btns"):
            for k, b in self._voice_sel_btns.items():
                ctx = b.get_style_context()
                ctx.remove_class("pk-tag-active")
                ctx.remove_class("pk-tag")
                ctx.add_class("pk-tag-active" if k == saved else "pk-tag")
        self.lbl_status.set_text(f"voix : {saved.split(':')[-1]}")
        return saved

    def _preview_voice_id(self, vid: str) -> bool:
        saved = self._select_voice_id(vid)
        short = saved.split(":")[-1]
        self._speaking = True
        self.cyber_strip.queue_draw()

        def _on_eng(eng: str) -> None:
            def _upd() -> bool:
                if not getattr(self, "_alive", False):
                    return False
                if eng == "espeak":
                    self.lbl_status.set_text("voix : eSpeak secours (clique ⬇ Edge Neural)")
                else:
                    self.lbl_status.set_text(f"voix : {short} · {eng}")
                return False

            GLib.idle_add(_upd)

        def _on_done() -> None:
            def _clr() -> bool:
                if not getattr(self, "_alive", False):
                    return False
                self._speaking = False
                self.cyber_strip.queue_draw()
                return False

            GLib.idle_add(_clr)

        started = self._speaker.preview_voice(
            saved,
            ai_agent=self.ai_agent,
            on_done=_on_done,
            on_engine=_on_eng,
        )
        if not started:
            self._speaking = False
            self.cyber_strip.queue_draw()
        return started

    def _adjust_voice_speed(self, delta: float = 0.0, reset: bool = False) -> float:
        cur = float(get_voice_settings().get("speed", 1.04))
        target = 1.04 if reset else round(cur + float(delta), 2)
        updated = set_voice_settings(speed=target)
        spd = float(updated["speed"])
        if hasattr(self, "_lbl_voice_speed"):
            self._lbl_voice_speed.set_text(f"{spd:.2f}×")
        self.lbl_status.set_text(f"débit vocal : {spd:.2f}×")
        return spd

    def _refresh_voice_page_status(self) -> None:
        if not hasattr(self, "_lbl_voice_engine"):
            return
        st = get_tts_status(ai_agent=self.ai_agent)
        prim = str(st.get("primary_engine") or "none")
        labels = {
            "edge-tts": "Edge Neural HD (streaming)",
            "gemini-tts": "Gemini Native TTS (API Studio)",
            "openai-tts": "OpenAI / Compatible (/v1/audio/speech)",
            "kokoro-onnx": "Kokoro 82M ONNX (hors-ligne HD)",
            "piper": "Piper VITS ONNX (hors-ligne)",
            "espeak-ng": "eSpeak secours — clique ⬇ Edge Neural HD",
            "spd-say": "spd-say secours — clique ⬇ Edge Neural HD",
            "none": "Aucun moteur TTS détecté",
        }
        disp = labels.get(prim, prim)
        piper_n = len(st.get("installed_piper_voices") or [])
        suffix = f" · Piper FR : {piper_n}" if piper_n else ""
        self._lbl_voice_engine.set_text(f"Moteur actif : {disp}{suffix}")
        if hasattr(self, "_lbl_voice_speed"):
            self._lbl_voice_speed.set_text(f"{float(st.get('speed', 1.04)):.2f}×")
        cur_vid = str(st.get("selected_voice") or get_selected_voice())
        if hasattr(self, "_voice_sel_btns"):
            for k, b in self._voice_sel_btns.items():
                ctx = b.get_style_context()
                ctx.remove_class("pk-tag-active")
                ctx.remove_class("pk-tag")
                ctx.add_class("pk-tag-active" if k == cur_vid else "pk-tag")

    def _run_voice_installer(self, kind: str) -> None:
        if self._voice_installing:
            return
        if os.environ.get("PROJECT_K_DRY_RUN") == "1":
            if hasattr(self, "_lbl_voice_install_msg"):
                self._lbl_voice_install_msg.set_text("Mode dry-run : installation désactivée.")
            return
        self._voice_installing = True
        for attr in ("_btn_install_edge", "_btn_install_piper"):
            btn = getattr(self, attr, None)
            if btn is not None:
                btn.set_sensitive(False)
        if hasattr(self, "_lbl_voice_install_msg"):
            self._lbl_voice_install_msg.set_text("Installation isolée en cours...")

        def _progress(msg: str) -> None:
            def _upd() -> bool:
                if getattr(self, "_alive", False) and hasattr(self, "_lbl_voice_install_msg"):
                    self._lbl_voice_install_msg.set_text(msg[:120])
                return False

            GLib.idle_add(_upd)

        def _bg() -> None:
            if kind == "piper":
                ok, res_msg = install_piper_fr_voice("fr_FR-siwis-medium", progress_cb=_progress)
            else:
                ok, res_msg = install_edge_tts_venv(progress_cb=_progress)

            def _done() -> bool:
                self._voice_installing = False
                if not getattr(self, "_alive", False):
                    return False
                for attr in ("_btn_install_edge", "_btn_install_piper"):
                    btn = getattr(self, attr, None)
                    if btn is not None:
                        btn.set_sensitive(True)
                if hasattr(self, "_lbl_voice_install_msg"):
                    self._lbl_voice_install_msg.set_text(("✓ " if ok else "× ") + res_msg[:120])
                self._refresh_voice_page_status()
                return False

            GLib.idle_add(_done)

        threading.Thread(target=_bg, daemon=True).start()

    def _build_voice_page(self) -> Gtk.Widget:
        """Construit le panneau intégré de synthèse vocale (zéro Gtk.Popover Wayland)."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_border_width(8)
        box.get_style_context().add_class("pk-row-dir")

        hdr_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        lbl_h = Gtk.Label(label="VOIX IA // SYNTHÈSE NEURONALE", xalign=0)
        lbl_h.set_ellipsize(Pango.EllipsizeMode.END)
        lbl_h.set_max_width_chars(24)
        lbl_h.get_style_context().add_class("pk-accent")
        hdr_row.pack_start(lbl_h, True, True, 0)

        btn_stop = Gtk.Button(label="■ Stop")
        btn_stop.get_style_context().add_class("pk-ghost")
        btn_stop.set_can_focus(False)
        btn_stop.connect(
            "clicked",
            lambda *_: (self._speaker.stop(), setattr(self, "_speaking", False), self.cyber_strip.queue_draw()),
        )
        hdr_row.pack_end(btn_stop, False, False, 0)

        btn_back = Gtk.Button(label="← Chat")
        btn_back.get_style_context().add_class("pk-ghost")
        btn_back.set_can_focus(False)
        btn_back.connect("clicked", lambda *_: self.view_stack.set_visible_child_name("chat"))
        hdr_row.pack_end(btn_back, False, False, 0)
        box.pack_start(hdr_row, False, False, 0)

        self._lbl_voice_engine = Gtk.Label(label="Moteur actif : ...", xalign=0)
        self._lbl_voice_engine.set_ellipsize(Pango.EllipsizeMode.END)
        self._lbl_voice_engine.get_style_context().add_class("pk-muted")
        box.pack_start(self._lbl_voice_engine, False, False, 0)

        spd_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        lbl_spd_t = Gtk.Label(label="Débit", xalign=0)
        lbl_spd_t.get_style_context().add_class("pk-muted")
        spd_row.pack_start(lbl_spd_t, False, False, 0)

        btn_s_minus = Gtk.Button(label="−")
        btn_s_minus.get_style_context().add_class("pk-tag")
        btn_s_minus.set_can_focus(False)
        btn_s_minus.connect("clicked", lambda *_: self._adjust_voice_speed(-0.05))
        spd_row.pack_start(btn_s_minus, False, False, 0)

        cur_spd = float(get_voice_settings().get("speed", 1.04))
        self._lbl_voice_speed = Gtk.Label(label=f"{cur_spd:.2f}×")
        self._lbl_voice_speed.get_style_context().add_class("pk-accent")
        self._lbl_voice_speed.set_width_chars(6)
        spd_row.pack_start(self._lbl_voice_speed, False, False, 0)

        btn_s_plus = Gtk.Button(label="+")
        btn_s_plus.get_style_context().add_class("pk-tag")
        btn_s_plus.set_can_focus(False)
        btn_s_plus.connect("clicked", lambda *_: self._adjust_voice_speed(0.05))
        spd_row.pack_start(btn_s_plus, False, False, 0)

        btn_s_reset = Gtk.Button(label="Reset")
        btn_s_reset.get_style_context().add_class("pk-ghost")
        btn_s_reset.set_can_focus(False)
        btn_s_reset.connect("clicked", lambda *_: self._adjust_voice_speed(reset=True))
        spd_row.pack_end(btn_s_reset, False, False, 0)
        box.pack_start(spd_row, False, False, 2)

        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        cur_vid = get_selected_voice()
        self._voice_sel_btns: Dict[str, Gtk.Button] = {}
        for preset in VOICE_PRESETS:
            vid = preset["id"]
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            badge = self._voice_tier_badge(preset.get("tier", ""))
            lbl_badge = Gtk.Label(label=badge, xalign=0)
            lbl_badge.set_width_chars(9)
            lbl_badge.get_style_context().add_class("pk-muted")
            row.pack_start(lbl_badge, False, False, 0)

            b_sel = Gtk.Button(label=preset["label"])
            b_lbl = b_sel.get_child()
            if isinstance(b_lbl, Gtk.Label):
                b_lbl.set_xalign(0.0)
            b_sel.set_tooltip_text(preset["desc"])
            b_sel.set_can_focus(False)
            b_sel.get_style_context().add_class("pk-tag-active" if vid == cur_vid else "pk-tag")
            b_sel.connect("clicked", lambda *_a, v=vid: self._select_voice_id(v))
            self._voice_sel_btns[vid] = b_sel
            row.pack_start(b_sel, True, True, 0)

            b_play = Gtk.Button(label="▶")
            b_play.set_tooltip_text("Tester cette voix")
            b_play.set_can_focus(False)
            b_play.get_style_context().add_class("pk-tag")
            b_play.connect("clicked", lambda *_a, v=vid: self._preview_voice_id(v))
            row.pack_end(b_play, False, False, 0)
            list_box.pack_start(row, False, False, 0)
        sc.add(list_box)
        box.pack_start(sc, True, True, 2)

        inst_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._btn_install_edge = Gtk.Button(label="⬇ Edge Neural HD")
        self._btn_install_edge.get_style_context().add_class("pk-tag-active")
        self._btn_install_edge.set_can_focus(False)
        self._btn_install_edge.set_tooltip_text("Installer edge-tts >= 7.3.0 dans un environnement isolé")
        self._btn_install_edge.connect("clicked", lambda *_: self._run_voice_installer("edge"))
        inst_row.pack_start(self._btn_install_edge, True, True, 0)

        self._btn_install_piper = Gtk.Button(label="⬇ Piper Offline FR")
        self._btn_install_piper.get_style_context().add_class("pk-tag")
        self._btn_install_piper.set_can_focus(False)
        self._btn_install_piper.set_tooltip_text("Installer Piper et la voix française Siwis (~63 Mo)")
        self._btn_install_piper.connect("clicked", lambda *_: self._run_voice_installer("piper"))
        inst_row.pack_start(self._btn_install_piper, True, True, 0)
        box.pack_start(inst_row, False, False, 0)

        self._lbl_voice_install_msg = Gtk.Label(label="", xalign=0)
        self._lbl_voice_install_msg.set_line_wrap(True)
        self._lbl_voice_install_msg.set_ellipsize(Pango.EllipsizeMode.END)
        self._lbl_voice_install_msg.get_style_context().add_class("pk-muted")
        box.pack_start(self._lbl_voice_install_msg, False, False, 0)

        self._refresh_voice_page_status()
        return box

    def _open_voice_picker(self) -> None:
        if hasattr(self, "view_stack") and self.view_stack.get_visible_child_name() == "voice":
            self.view_stack.set_visible_child_name("chat")
            return
        self._refresh_voice_page_status()
        if hasattr(self, "view_stack"):
            self.view_stack.show_all()
            self.view_stack.set_visible_child_name("voice")

    @staticmethod
    def _short_model_label(model_id: str) -> str:
        raw = (model_id or "modèle").strip()
        short_map = {
            "gemini-4-carbon-medium": "Carbon Med",
            "gemini-4-carbon-high": "Carbon High",
            "gemini-4-carbon-low": "Carbon Low",
            "gemini-4-neon-medium": "Neon Med",
            "gemini-4-neon-high": "Neon High",
            "gemini-4-neon-xhigh": "Neon XH",
            "gemini-4-neon-low": "Neon Low",
            "gemini-helium-medium": "Helium Med",
            "gemini-helium-high": "Helium High",
            "gemini-4-hydrogen-medium": "H2 Med",
            "gemini-pro-orchestrator": "Orch Carbon",
            "gemini-pro-orchestrator-neon": "Orch Neon",
            "claude-sonnet-5-5-medium": "Sonnet 5.5",
            "claude-sonnet-5-5-high": "Sonnet High",
            "claude-opus-5-5-medium": "Opus 5.5",
            "gemini-helium": "Helium",
            "gemini-4-neon": "4 Neon",
            "gemini-4-carbon": "4 Carbon",
            "gemini-3.5-flash-lite": "3.5 Lite",
            "gemini-4-hydrogen": "4 H2",
            "super-swarm": "Super_Swarm",
        }
        lbl = short_map.get(raw, raw[:14])
        return f"◈ {lbl} ▾"

    def _sync_tts_button(self) -> None:
        self._ico_tts.set_kind("vol_on" if self._tts_enabled else "vol_off")
        self._lbl_tts.set_text("Actif" if self._tts_enabled else "Coupé")
        ctx = self.btn_tts.get_style_context()
        ctx.remove_class("pk-tag-active")
        ctx.remove_class("pk-tag")
        ctx.add_class("pk-tag-active" if self._tts_enabled else "pk-tag")
        self.btn_tts.set_tooltip_text(
            "Lecture vocale : ON (cliquer pour couper)"
            if self._tts_enabled
            else "Lecture vocale : OFF (cliquer pour activer)"
        )

    def _toggle_tts(self) -> None:
        self._tts_enabled = not self._tts_enabled
        if not self._tts_enabled:
            self._speaker.stop()
            self._speaking = False
            self.cyber_strip.queue_draw()
        self._sync_tts_button()
        if os.environ.get("PROJECT_K_DRY_RUN") != "1" or os.environ.get("PROJECT_K_VOICE_CFG_PATH"):
            set_voice_settings(auto_speak=self._tts_enabled)

    def _toggle_models_view(self) -> None:
        if hasattr(self, "view_stack") and self.view_stack.get_visible_child_name() == "models":
            self.view_stack.set_visible_child_name("chat")
        else:
            self.open_models_dialog()

    def open_models_dialog(self, provider: Optional[str] = None) -> None:
        """Ouvre le sélecteur de fournisseur et modèles intégré au HUD."""
        prov = (provider or str(self.ai_agent.get_ai_config().get("provider") or "gemini")).lower()
        self._selected_models_prov = prov
        if hasattr(self, "_model_prov_btns"):
            for p_id, b_obj in self._model_prov_btns.items():
                ctx = b_obj.get_style_context()
                ctx.remove_class("pk-tag-active")
                ctx.remove_class("pk-tag")
                ctx.add_class("pk-tag-active" if p_id == prov else "pk-tag")
        if hasattr(self, "view_stack"):
            self.view_stack.show_all()
            self.view_stack.set_visible_child_name("models")
        self._refresh_models_async(prov)

    def select_model(self, provider: str, model_id: str) -> None:
        """Active un fournisseur et son modèle compatible puis retourne au chat."""
        prov = (provider or "gemini").strip().lower()
        mdl = (model_id or "").strip()
        if prov == "openai" and mdl == "super-swarm":
            cur_url = str(self.ai_agent.get_ai_config().get("openai_base_url") or "")
            if not cur_url or "api.openai.com" in cur_url:
                self.ai_agent.set_provider("openai", model=mdl, openai_base_url="http://127.0.0.1:8787/v1")
            else:
                self.ai_agent.set_provider("openai", model=mdl)
        else:
            self.ai_agent.set_provider(prov, model=mdl)
        self._refresh_connection_badge()
        self.cyber_strip.queue_draw()
        if hasattr(self, "view_stack"):
            self.view_stack.set_visible_child_name("chat")

    def _refresh_models_async(self, provider: Optional[str] = None) -> None:
        prov = (provider or self._selected_models_prov or "gemini").lower()
        self._selected_models_prov = prov
        if not hasattr(self, "_models_list_box"):
            return
        self._models_req_id += 1
        req_id = self._models_req_id

        cfg = self.ai_agent.get_ai_config()
        if hasattr(self, "_lbl_models_state"):
            tab_idx = {"agy": 0, "openai": 1, "gemini": 2, "ollama": 0}.get(prov, 0)
            needs_conn = False
            if prov == "agy" and not self._agy_signed_in:
                self._lbl_models_state.set_text("Compte Google (`agy`) non connecté.")
                self._models_conn_tab = 0
                needs_conn = True
            elif prov == "gemini" and not (cfg.get("api_key") or os.environ.get("GEMINI_API_KEY")):
                self._lbl_models_state.set_text("Clé API Google AI Studio requise pour `gemini`.")
                self._models_conn_tab = 2
                needs_conn = True
            elif prov == "openai" and "api.openai.com" in str(cfg.get("openai_base_url") or "") and not cfg.get("api_key"):
                self._lbl_models_state.set_text("Configure l'URL Super_Swarm ou une clé OpenAI.")
                self._models_conn_tab = 1
                needs_conn = True
            else:
                self._models_conn_tab = tab_idx
                self._lbl_models_state.set_text(f"Modèles disponibles ({prov.upper()}) :")

            if needs_conn:
                self._btn_models_conn.set_no_show_all(False)
                self._btn_models_conn.show_all()
            else:
                self._btn_models_conn.hide()
                self._btn_models_conn.set_no_show_all(True)

        for ch in self._models_list_box.get_children():
            self._models_list_box.remove(ch)
        lbl_wait = Gtk.Label(label=f"Chargement des modèles `{prov}`...", xalign=0)
        lbl_wait.get_style_context().add_class("pk-muted")
        self._models_list_box.pack_start(lbl_wait, False, False, 4)
        self._models_list_box.show_all()

        def _bg_models() -> None:
            models = self.ai_agent.list_available_models(prov)

            def _apply_models() -> bool:
                if not getattr(self, "_alive", False) or req_id != self._models_req_id:
                    return False
                for ch in self._models_list_box.get_children():
                    self._models_list_box.remove(ch)
                cur_cfg = self.ai_agent.get_ai_config()
                cur_p = str(cur_cfg.get("provider") or "").lower()
                cur_m = str(cur_cfg.get("model") or "")
                for item in models:
                    mid = str(item.get("id") or "").strip()
                    lbl_txt = str(item.get("label") or mid).strip()
                    is_cur = (cur_p == prov and cur_m == mid)
                    prefix = "● " if is_cur else "○ "
                    disp = f"{prefix}{lbl_txt}" if lbl_txt == mid else f"{prefix}{lbl_txt}  [{mid}]"
                    btn = Gtk.Button(label=disp)
                    btn.set_alignment(0.0, 0.5)
                    btn.get_style_context().add_class("pk-tag-active" if is_cur else "pk-tag")
                    btn.connect("clicked", lambda *_a, p=prov, m=mid: self.select_model(p, m))
                    self._models_list_box.pack_start(btn, False, False, 0)
                if not models:
                    lbl_empty = Gtk.Label(label="Aucun modèle détecté pour ce fournisseur.", xalign=0)
                    lbl_empty.get_style_context().add_class("pk-muted")
                    self._models_list_box.pack_start(lbl_empty, False, False, 4)
                self._models_list_box.show_all()
                return False

            GLib.idle_add(_apply_models)

        threading.Thread(target=_bg_models, daemon=True).start()

    def _build_models_page(self) -> Gtk.Widget:
        """Construit le panneau intégré de choix de fournisseur et modèles (zéro popup Wayland)."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_border_width(8)
        box.get_style_context().add_class("pk-row-dir")

        hdr_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        lbl_h = Gtk.Label(label="MODÈLES IA // FOURNISSEUR ACTIF", xalign=0)
        lbl_h.set_ellipsize(Pango.EllipsizeMode.END)
        lbl_h.set_max_width_chars(24)
        lbl_h.get_style_context().add_class("pk-accent")
        hdr_row.pack_start(lbl_h, True, True, 0)

        btn_ref = Gtk.Button(label="↻")
        btn_ref.get_style_context().add_class("pk-ghost")
        btn_ref.set_tooltip_text("Rafraîchir la liste réelle des modèles")
        btn_ref.set_can_focus(False)
        btn_ref.connect("clicked", lambda *_: self._refresh_models_async(self._selected_models_prov))
        hdr_row.pack_end(btn_ref, False, False, 0)

        btn_back = Gtk.Button(label="← Chat")
        btn_back.get_style_context().add_class("pk-ghost")
        btn_back.set_can_focus(False)
        btn_back.connect("clicked", lambda *_: self.view_stack.set_visible_child_name("chat"))
        hdr_row.pack_end(btn_back, False, False, 0)
        box.pack_start(hdr_row, False, False, 0)

        prov_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self._model_prov_btns: Dict[str, Gtk.Button] = {}
        for pid, plbl in (
            ("agy", "Google agy"),
            ("gemini", "Gemini API"),
            ("ollama", "Ollama"),
            ("openai", "OpenAI"),
        ):
            bp = Gtk.Button(label=plbl)
            bp.get_style_context().add_class("pk-tag-active" if pid == self._selected_models_prov else "pk-tag")
            bp.set_can_focus(False)
            bp.connect("clicked", lambda *_a, p=pid: self.open_models_dialog(p))
            self._model_prov_btns[pid] = bp
            prov_row.pack_start(bp, True, True, 0)
        box.pack_start(prov_row, False, False, 2)

        state_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._lbl_models_state = Gtk.Label(label="Modèles disponibles :", xalign=0)
        self._lbl_models_state.set_ellipsize(Pango.EllipsizeMode.END)
        self._lbl_models_state.set_max_width_chars(30)
        self._lbl_models_state.get_style_context().add_class("pk-muted")
        state_row.pack_start(self._lbl_models_state, True, True, 0)

        self._models_conn_tab = 0
        self._btn_models_conn = Gtk.Button(label="→ Connecter")
        self._btn_models_conn.get_style_context().add_class("pk-tag-active")
        self._btn_models_conn.set_can_focus(False)
        self._btn_models_conn.connect("clicked", lambda *_: self.open_connect_dialog(self._models_conn_tab))
        self._btn_models_conn.set_no_show_all(True)
        self._btn_models_conn.hide()
        state_row.pack_end(self._btn_models_conn, False, False, 0)
        box.pack_start(state_row, False, False, 0)

        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._models_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        sc.add(self._models_list_box)
        box.pack_start(sc, True, True, 2)
        return box

    def _probe_agy_async(self) -> None:
        if os.environ.get("PROJECT_K_DRY_RUN") == "1":
            self._agy_signed_in = bool(ProjectKAIAgent.find_agy_bin())
            return
        if self._agy_check_pending:
            return
        self._agy_check_pending = True

        def _bg() -> None:
            ok_agy, _ = ProjectKAIAgent.check_agy_status(timeout=2.0)

            def _apply() -> bool:
                self._agy_check_pending = False
                if not getattr(self, "_alive", False):
                    return False
                self._agy_signed_in = ok_agy
                cfg = self.ai_agent.get_ai_config()
                if ok_agy and cfg.get("provider") == "gemini" and not cfg.get("api_key"):
                    self.ai_agent.set_provider("agy", model="gemini-4-neon-medium")
                elif cfg.get("provider") == "agy" and not ProjectKAIAgent._is_valid_agy_model(str(cfg.get("model") or "")):
                    self.ai_agent.set_provider("agy", model="gemini-4-neon-medium")
                self._refresh_connection_badge()
                return False

            GLib.idle_add(_apply)

        threading.Thread(target=_bg, daemon=True).start()

    def _toggle_connect_view(self) -> None:
        if hasattr(self, "view_stack") and self.view_stack.get_visible_child_name() == "connect":
            self.view_stack.set_visible_child_name("chat")
        else:
            self.open_connect_dialog()

    def _refresh_connection_badge(self) -> None:
        cfg = self.ai_agent.get_ai_config()
        prov = str(cfg.get("provider", "gemini")).lower()
        mdl = str(cfg.get("model", ""))
        key = str(cfg.get("api_key") or os.environ.get("GEMINI_API_KEY") or os.environ.get("OPENAI_API_KEY") or "").strip()
        if hasattr(self, "btn_model"):
            self.btn_model.set_label(self._short_model_label(mdl))

        if prov == "agy":
            if self._agy_signed_in is None:
                self._probe_agy_async()
            if self._agy_signed_in:
                self.btn_connect.set_label("✓ google")
                self.lbl_conn_info.set_text(f"GOOGLE ACTIF · {mdl}")
                self.lbl_status.set_text("connecté")
            elif self._agy_signed_in is False:
                self.btn_connect.set_label("⚡ compte")
                self.lbl_conn_info.set_text("GOOGLE NON CONNECTÉ")
                self.lbl_status.set_text("connexion")
            else:
                self.btn_connect.set_label("⚡ compte")
                self.lbl_conn_info.set_text("VÉRIF GOOGLE...")
                self.lbl_status.set_text("vérif...")
        elif prov == "gemini":
            if key:
                self.btn_connect.set_label("✓ gemini")
                self.lbl_conn_info.set_text(f"GEMINI ACTIF · {mdl}")
                self.lbl_status.set_text("connecté")
            else:
                self.btn_connect.set_label("⚡ compte")
                self.lbl_conn_info.set_text("LOCAL · commandes OS actives")
                self.lbl_status.set_text("local")
        elif prov == "ollama":
            self.btn_connect.set_label("⚙ ollama")
            self.lbl_conn_info.set_text(f"OLLAMA · {mdl}")
            self.lbl_status.set_text("ollama")
        else:
            burl = str(cfg.get("openai_base_url") or "")
            tag = "SUPER_SWARM" if ("127.0.0.1" in burl or "localhost" in burl or mdl == "super-swarm") else "ROUTEUR API"
            self.btn_connect.set_label("⚙ swarm")
            self.lbl_conn_info.set_text(f"{tag} · {mdl}")
            self.lbl_status.set_text("routeur")
        self.cyber_strip.queue_draw()

    def _append_system_banner(self) -> None:
        self._add_bubble(
            "SYSTEM",
            "Flux Netrunner actif · « ferme zen », « ouvre perf », « thème cosmic », fichiers ou presse-papier.",
        )

    def _clear_chat(self) -> None:
        self.history.clear()
        if os.environ.get("PROJECT_K_DRY_RUN") != "1" or os.environ.get("PROJECT_K_AGENT_SESSION_PATH"):
            try:
                _agent_session_path().unlink(missing_ok=True)
            except OSError:
                pass
        for ch in self.chat_box.get_children():
            self.chat_box.remove(ch)
        self._append_system_banner()
        try:
            from app.pk_mem import trim_process_memory

            trim_process_memory()
        except Exception:
            pass

    def _add_bubble(self, role: str, text: str) -> None:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        if role == "USER":
            card.get_style_context().add_class("pk-turn-user")
            hdr_txt, hdr_cls = "YOU ›", "pk-turn-role-user"
        elif role == "AGENT":
            card.get_style_context().add_class("pk-turn-agent")
            hdr_txt, hdr_cls = "CORE // NETRUNNER", "pk-turn-role-agent"
        else:
            card.get_style_context().add_class("pk-turn-sys")
            hdr_txt, hdr_cls = "SYS ·", "pk-turn-role-sys"

        hdr = Gtk.Label(label=hdr_txt, xalign=0)
        hdr.get_style_context().add_class(hdr_cls)
        card.pack_start(hdr, False, False, 0)

        lbl = Gtk.Label(label=text, xalign=0)
        lbl.set_line_wrap(True)
        lbl.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        lbl.set_selectable(True)
        lbl.set_can_focus(False)
        lbl.select_region(0, 0)
        lbl.set_max_width_chars(42 if self._hud_mode else 74)
        card.pack_start(lbl, False, False, 0)

        self.chat_box.pack_start(card, False, False, 0)
        self.chat_box.show_all()
        GLib.idle_add(self._scroll_to_bottom)

    def _scroll_to_bottom(self) -> bool:
        adj = self.chat_scroll.get_vadjustment()
        if adj is not None:
            adj.set_value(max(0.0, adj.get_upper() - adj.get_page_size()))
        return False

    def _resolve_pending(self, confirm: bool) -> None:
        aid = self._pending_confirm_id
        self.confirm_bar.hide()
        self.confirm_bar.set_no_show_all(True)
        self._pending_confirm_id = None
        if not aid:
            return
        res = self.ai_agent.confirm_action(aid) if confirm else self.ai_agent.cancel_action(aid)
        self._add_bubble("AGENT", str(res.get("reply") or "Terminé."))
        if res.get("needs_ui_refresh"):
            self._refresh_connection_badge()

    def toggle_voice_capture(self, force_start: bool = False) -> None:
        """Démarre ou arrête le mode dialogue vocal continu vers l'Agent IA."""
        if self._busy:
            return
        if self._voice_recorder.is_recording or self._listening or self._dialogue_mode:
            if not force_start:
                self._dialogue_mode = False
                self._stop_voice_capture(cancel=False)
            return
        self._dialogue_mode = True
        self._start_voice_capture()

    def _start_voice_capture(self) -> None:
        if os.environ.get("PROJECT_K_DRY_RUN") == "1":
            self._add_bubble("SYSTEM", "Mode dry-run : micro désactivé.")
            return
        self._speaker.stop()
        self._speaking = False
        self._voice_level = 0.0

        def _on_lvl(rms: float) -> None:
            self._voice_level = rms

        def _on_auto() -> None:
            GLib.idle_add(lambda: (self._stop_voice_capture(cancel=False), False)[1] if getattr(self, "_alive", False) else False)

        ok, msg = self._voice_recorder.start(on_level=_on_lvl, on_auto_stop=_on_auto)
        if not ok:
            self._add_bubble("SYSTEM", msg)
            self.lbl_status.set_text("micro indisponible")
            return

        self._listening = True
        self._ico_voice.set_kind("stop")
        ctx = self.btn_voice.get_style_context()
        ctx.remove_class("pk-tag")
        ctx.add_class("pk-tag-active")
        self.lbl_status.set_text("dialogue vocal..." if self._dialogue_mode else "écoute...")
        if hasattr(self, "brain_canvas"):
            self.brain_canvas.set_working(True, "VOICE", "ÉCOUTE VOCALE...")
        self.cyber_strip.queue_draw()
        if not self._voice_anim_id:
            self._voice_anim_id = GLib.timeout_add(50, lambda: (self.cyber_strip.queue_draw(), self._listening)[1])

    def _stop_voice_capture(self, cancel: bool = False) -> None:
        was_listening = self._listening or self._voice_recorder.is_recording
        self._listening = False
        self._voice_level = 0.0
        if self._voice_anim_id:
            try:
                GLib.source_remove(self._voice_anim_id)
            except Exception:
                pass
            self._voice_anim_id = 0
        self._ico_voice.set_kind("mic")
        ctx = self.btn_voice.get_style_context()
        ctx.remove_class("pk-tag-active")
        ctx.add_class("pk-tag")
        self.cyber_strip.queue_draw()

        if not was_listening:
            return
        wav_path = self._voice_recorder.stop()
        if cancel or wav_path is None:
            if wav_path is not None:
                wav_path.unlink(missing_ok=True)
            self.lbl_status.set_text("annulé" if cancel else "audio trop court")
            return

        self.lbl_status.set_text("transcription...")

        def _bg_stt() -> None:
            ok_stt, txt, engine = transcribe_audio(wav_path, ai_agent=self.ai_agent, lang="fr")
            wav_path.unlink(missing_ok=True)

            def _apply_stt() -> bool:
                if not getattr(self, "_alive", False):
                    return False
                if ok_stt and txt.strip():
                    clean_t = txt.strip()
                    if clean_t.lower() in ("stop", "arrête", "arrete", "au revoir", "ferme le micro"):
                        self._dialogue_mode = False
                        self._add_bubble("SYSTEM", "Dialogue vocal terminé.")
                        if hasattr(self, "brain_canvas"):
                            self.brain_canvas.set_working(False, "CORE", "DIALOGUE TERMINÉ")
                        return False
                    self.lbl_status.set_text(f"voix ({engine})")
                    self.send_prompt(clean_t, from_voice=True)
                else:
                    self._dialogue_mode = False
                    self._add_bubble("SYSTEM", f"Voix ({engine}) : {txt}")
                    if hasattr(self, "brain_canvas"):
                        self.brain_canvas.set_working(False, "CORE", "IDLE // SYNCHRONISÉ")
                    self._refresh_connection_badge()
                return False

            GLib.idle_add(_apply_stt)

        threading.Thread(target=_bg_stt, daemon=True).start()

    def send_prompt(self, raw_text: str, from_voice: bool = False) -> None:
        text = (raw_text or "").strip()
        if not text or self._busy:
            return
        self.entry_prompt.set_text("")
        self._add_bubble("USER", f"◎ {text}" if from_voice else text)
        self._busy = True
        self.btn_send.set_sensitive(False)
        self.lbl_status.set_text("traitement...")
        if hasattr(self, "brain_canvas"):
            active_n = "SWARM" if self.ai_agent.get_ai_config().get("super_swarm_enabled") else "CORE"
            self.brain_canvas.set_working(True, active_n, "TRAITEMENT IA...")
        self.cyber_strip.queue_draw()

        hist_snap = list(self.history)

        def _worker() -> None:
            res = self.ai_agent.process_chat(text, history=hist_snap)

            def _apply() -> bool:
                self._busy = False
                self.btn_send.set_sensitive(True)
                reply = str(res.get("reply") or "").strip() or "(aucune réponse)"
                self._add_bubble("AGENT", reply)
                if hasattr(self, "brain_canvas"):
                    done_node = "TOOLS" if res.get("action_taken") else ("SWARM" if res.get("via_swarm") else "CORE")
                    self.brain_canvas.set_working(False, done_node, f"PRÊT // {done_node}")
                if from_voice or self._tts_enabled:
                    self._speaking = True
                    self.cyber_strip.queue_draw()

                    def _on_tts_engine(eng: str) -> None:
                        def _upd_eng() -> bool:
                            if not getattr(self, "_alive", False):
                                return False
                            if eng == "espeak":
                                self.lbl_status.set_text("voix : eSpeak secours (clique ⬇ Edge Neural)")
                            else:
                                cur_short = get_selected_voice().split(":")[-1]
                                self.lbl_status.set_text(f"voix : {cur_short} · {eng}")
                            return False

                        GLib.idle_add(_upd_eng)

                    def _after_tts() -> None:
                        def _clear_sp() -> bool:
                            if not getattr(self, "_alive", False):
                                return False
                            self._speaking = False
                            self.cyber_strip.queue_draw()
                            if self._dialogue_mode and from_voice and not self._busy:
                                self._start_voice_capture()
                            return False

                        GLib.idle_add(_clear_sp)

                    started_tts = self._speaker.speak(
                        reply,
                        on_done=_after_tts,
                        ai_agent=self.ai_agent,
                        on_engine=_on_tts_engine,
                    )
                    if not started_tts:
                        self._speaking = False
                        self.cyber_strip.queue_draw()
                self.history.append({"role": "user", "text": text})
                self.history.append({"role": "assistant", "text": reply})
                if len(self.history) > 24:
                    self.history = self.history[-24:]

                pending = res.get("pending_confirmation")
                if isinstance(pending, dict) and pending.get("id"):
                    self._pending_confirm_id = str(pending["id"])
                    self.lbl_confirm_txt.set_text(f"Action #{self._pending_confirm_id} : {pending.get('description', '')}")
                    self.confirm_bar.set_no_show_all(False)
                    self.confirm_bar.show_all()
                self._refresh_connection_badge()
                return False

            GLib.idle_add(_apply)

        threading.Thread(target=_worker, daemon=True).start()

    def _paste_to_entry_async(self, target_entry: Gtk.Entry, status_lbl: Gtk.Label, empty_msg: str) -> None:
        def _bg_clip() -> None:
            ok_r, clip_txt = ProjectKAIAgent.clipboard_read()
            txt = clip_txt.strip() if ok_r else ""

            def _apply_clip() -> bool:
                if not getattr(self, "_alive", False):
                    return False
                if txt:
                    target_entry.set_text(txt)
                    status_lbl.set_text("Collé depuis le presse-papier.")
                else:
                    status_lbl.set_text(empty_msg)
                return False

            GLib.idle_add(_apply_clip)

        threading.Thread(target=_bg_clip, daemon=True).start()

    def _build_connect_page(self) -> Gtk.Widget:
        """Construit le panneau de connexion intégré (aucune fenêtre modale susceptible de figer l'UI)."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_border_width(8)
        box.get_style_context().add_class("pk-row-dir")

        hdr_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        lbl_h = Gtk.Label(label="CONNEXION IA // GOOGLE · SWARM · API", xalign=0)
        lbl_h.set_ellipsize(Pango.EllipsizeMode.END)
        lbl_h.set_max_width_chars(28)
        lbl_h.get_style_context().add_class("pk-accent")
        hdr_row.pack_start(lbl_h, True, True, 0)

        btn_back = Gtk.Button(label="← Chat")
        btn_back.get_style_context().add_class("pk-ghost")
        btn_back.set_can_focus(False)
        btn_back.connect("clicked", lambda *_: self.view_stack.set_visible_child_name("chat"))
        hdr_row.pack_end(btn_back, False, False, 0)
        box.pack_start(hdr_row, False, False, 0)

        sc_nb = Gtk.ScrolledWindow()
        sc_nb.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        nb = Gtk.Notebook()
        nb.set_tab_pos(Gtk.PositionType.TOP)
        nb.set_show_border(False)
        self._connect_notebook = nb
        sc_nb.add(nb)
        box.pack_start(sc_nb, True, True, 2)

        cfg = self.ai_agent.get_ai_config()

        # ── ONGLET 1 : COMPTE GOOGLE DIRECT (`agy login --no-browser`) ──
        tab_google = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        tab_google.set_border_width(8)
        has_agy = bool(ProjectKAIAgent.find_agy_bin())
        lbl_g_info = Gtk.Label(
            label=(
                "Connecte ton compte Google via `agy login --no-browser` sans clé Google AI Studio.\n"
                "Ouvre la page Google dans Zen Browser, puis colle le code ou l'URL callback."
            ),
            xalign=0,
        )
        lbl_g_info.set_line_wrap(True)
        lbl_g_info.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        lbl_g_info.set_max_width_chars(40)
        lbl_g_info.get_style_context().add_class("pk-muted")
        tab_google.pack_start(lbl_g_info, False, False, 0)

        lbl_g_status = Gtk.Label(
            label=("Statut : CLI `agy` détectée." if has_agy else "Statut : CLI `agy` absente (installation auto proposée)."),
            xalign=0,
        )
        lbl_g_status.set_line_wrap(True)
        lbl_g_status.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        lbl_g_status.set_max_width_chars(40)
        lbl_g_status.set_selectable(True)
        lbl_g_status.set_can_focus(False)
        lbl_g_status.select_region(0, 0)
        lbl_g_status.get_style_context().add_class("pk-muted")

        row_g_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_g_login = Gtk.Button(label="↗ Connexion Google" if has_agy else "⬇ Installer `agy`")
        btn_g_login.get_style_context().add_class("pk-tag-active")
        self._btn_g_login = btn_g_login
        row_g_btns.pack_start(btn_g_login, False, False, 0)

        btn_g_check = Gtk.Button(label="↻ Vérifier")
        btn_g_check.get_style_context().add_class("pk-tag")
        row_g_btns.pack_start(btn_g_check, False, False, 0)
        tab_google.pack_start(row_g_btns, False, False, 2)
        tab_google.pack_start(lbl_g_status, False, False, 2)

        # Zone de saisie du code OAuth (révélée dès l'ouverture du lien OAuth)
        self._agy_code_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.entry_agy_code = Gtk.Entry()
        self.entry_agy_code.set_width_chars(10)
        self.entry_agy_code.set_placeholder_text("Code OAuth ou URL callback...")
        self.entry_agy_code.get_style_context().add_class("pk-minimal-entry")
        self._agy_code_row.pack_start(self.entry_agy_code, True, True, 0)

        btn_g_paste = Gtk.Button()
        btn_g_paste.add(_AgentIcon("paste", size=17))
        btn_g_paste.set_size_request(30, 28)
        btn_g_paste.set_tooltip_text("Coller depuis le presse-papiers")
        btn_g_paste.get_style_context().add_class("pk-tag")
        btn_g_paste.get_style_context().add_class("pk-agent-icon-btn")
        btn_g_paste.connect(
            "clicked",
            lambda *_: self._paste_to_entry_async(self.entry_agy_code, lbl_g_status, "Presse-papier vide."),
        )
        self._agy_code_row.pack_start(btn_g_paste, False, False, 0)

        btn_g_submit = Gtk.Button(label="✓ Valider")
        btn_g_submit.get_style_context().add_class("pk-tag-active")
        self._agy_code_row.pack_start(btn_g_submit, False, False, 0)
        self._agy_code_row.set_no_show_all(True)
        self._agy_code_row.hide()
        tab_google.pack_start(self._agy_code_row, False, False, 2)

        def _finish_agy_activation(ok_st: bool, st_msg: str) -> None:
            if not getattr(self, "_alive", False):
                return
            self._agy_signed_in = ok_st
            lbl_g_status.set_text(st_msg)
            if ok_st:
                self.ai_agent.set_provider("agy", model="gemini-4-neon-medium")
                self._refresh_connection_badge()
                self._refresh_models_async("agy")
                self._add_bubble("SYSTEM", st_msg)
                self.entry_agy_code.set_text("")
                self._agy_code_row.hide()
                self._agy_code_row.set_no_show_all(True)
                self.view_stack.set_visible_child_name("chat")

        def _reveal_agy_code_row() -> None:
            self._agy_code_row.set_no_show_all(False)
            self._agy_code_row.show_all()

        def _launch_agy_login(*_a: Any) -> None:
            if os.environ.get("PROJECT_K_DRY_RUN") == "1":
                _reveal_agy_code_row()
                _finish_agy_activation(True, "Dry-run Google `agy` activé.")
                return
            btn_g_login.set_sensitive(False)
            _reveal_agy_code_row()
            lbl_g_status.set_text("Préparation de l'URL OAuth Google (`agy login --no-browser`)...")

            def _bg_login() -> None:
                self._cleanup_agy_proc()
                agy_bin = ProjectKAIAgent.find_agy_bin()
                if not agy_bin:
                    subprocess.run(
                        ["bash", "-c", "curl -fsSL https://antigravity.google/cli/install.sh | bash"],
                        capture_output=True,
                        text=True,
                        timeout=60,
                    )
                    agy_bin = ProjectKAIAgent.find_agy_bin()
                if not agy_bin:
                    GLib.idle_add(
                        lambda: (
                            btn_g_login.set_sensitive(True),
                            lbl_g_status.set_text("CLI `agy` introuvable ou hors ligne. Utilise Super_Swarm ou Clé API."),
                            False,
                        )[2]
                        if getattr(self, "_alive", False)
                        else False
                    )
                    return

                try:
                    proc = subprocess.Popen(
                        [agy_bin, "login", "--no-browser"],
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        bufsize=1,
                    )
                    self._agy_login_proc = proc
                except Exception as exc:
                    GLib.idle_add(
                        lambda: (btn_g_login.set_sensitive(True), lbl_g_status.set_text(f"Erreur `agy login` : {exc}"), False)[2]
                        if getattr(self, "_alive", False)
                        else False
                    )
                    return

                oauth_url = ""
                captured: List[str] = []
                assert proc.stdout is not None
                for raw_line in iter(proc.stdout.readline, ""):
                    captured.append(raw_line)
                    m_url = re.search(r"https://accounts\.google\.com/[^\s]+", raw_line)
                    if m_url:
                        oauth_url = m_url.group(0).strip()
                        break

                if not oauth_url:
                    try:
                        proc.wait(timeout=2.0)
                    except Exception:
                        pass
                    self._agy_login_proc = None

                def _show_code_prompt() -> bool:
                    if not getattr(self, "_alive", False):
                        return False
                    btn_g_login.set_sensitive(True)
                    if oauth_url:
                        open_browser_url(oauth_url)
                        _reveal_agy_code_row()
                        lbl_g_status.set_text(
                            "Page Google ouverte dans Zen Browser : connecte-toi puis colle le code ou l'URL ci-dessous."
                        )
                        self.entry_agy_code.grab_focus_without_selecting()
                    else:
                        msg = "".join(captured).strip() or "Session prête ou échec d'extraction URL."
                        lbl_g_status.set_text(msg[:220])
                    return False

                GLib.idle_add(_show_code_prompt)

            threading.Thread(target=_bg_login, daemon=True).start()

        def _submit_agy_code(*_a: Any) -> None:
            code_txt = self.entry_agy_code.get_text().strip()
            if not code_txt:
                lbl_g_status.set_text("Colle d'abord le code d'autorisation ou l'URL callback.")
                return
            proc = self._agy_login_proc
            if proc is None or proc.poll() is not None or proc.stdin is None:
                lbl_g_status.set_text("Session OAuth expirée : clique de nouveau sur « Ouvrir connexion Google ».")
                return
            btn_g_submit.set_sensitive(False)
            lbl_g_status.set_text("Validation du jeton Google en cours...")

            def _bg_submit() -> None:
                try:
                    assert proc.stdin is not None
                    proc.stdin.write(code_txt + "\n")
                    proc.stdin.flush()
                    proc.stdin.close()
                    rest = proc.stdout.read() if proc.stdout is not None else ""
                    proc.wait(timeout=15)
                except Exception as exc:
                    rest = str(exc)
                self._agy_login_proc = None
                ok_st, st_msg = ProjectKAIAgent.check_agy_status(timeout=4.0)

                def _done_sub() -> bool:
                    if not getattr(self, "_alive", False):
                        return False
                    btn_g_submit.set_sensitive(True)
                    if ok_st:
                        _finish_agy_activation(True, st_msg)
                    else:
                        lbl_g_status.set_text(f"{st_msg} {(rest or '').strip()}"[:220])
                    return False

                GLib.idle_add(_done_sub)

            threading.Thread(target=_bg_submit, daemon=True).start()

        def _activate_agy(*_a: Any) -> None:
            if os.environ.get("PROJECT_K_DRY_RUN") == "1":
                _finish_agy_activation(True, "Dry-run Google `agy` activé.")
                return
            btn_g_check.set_sensitive(False)
            lbl_g_status.set_text("Vérification de la session Google `agy`...")

            def _bg_chk() -> None:
                ok_st, st_msg = ProjectKAIAgent.check_agy_status(timeout=3.0)

                def _done_chk() -> bool:
                    if not getattr(self, "_alive", False):
                        return False
                    btn_g_check.set_sensitive(True)
                    _finish_agy_activation(ok_st, st_msg)
                    return False

                GLib.idle_add(_done_chk)

            threading.Thread(target=_bg_chk, daemon=True).start()

        btn_g_login.connect("clicked", _launch_agy_login)
        btn_g_check.connect("clicked", _activate_agy)
        btn_g_submit.connect("clicked", _submit_agy_code)
        self.entry_agy_code.connect("activate", _submit_agy_code)
        nb.append_page(tab_google, Gtk.Label(label="Compte Google"))

        # ── ONGLET 2 : CLÉ API GOOGLE AI STUDIO (REPLI OPTIONNEL) ──
        # (Super Swarm est géré comme un outil interne via le switch ⚡ Éco Super Swarm en haut du chat.)
        tab_key = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        tab_key.set_border_width(8)
        lbl_steps = Gtk.Label(
            label="Option de repli par clé API Google AI Studio (`aistudio.google.com/apikey`).",
            xalign=0,
        )
        lbl_steps.set_line_wrap(True)
        lbl_steps.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        lbl_steps.set_max_width_chars(40)
        lbl_steps.get_style_context().add_class("pk-muted")
        tab_key.pack_start(lbl_steps, False, False, 0)

        row_open = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_open_web = Gtk.Button(label="↗ AI Studio")
        btn_open_web.get_style_context().add_class("pk-tag")
        btn_open_web.connect("clicked", lambda *_: open_browser_url(ProjectKAIAgent.GOOGLE_AI_STUDIO_URL))
        row_open.pack_start(btn_open_web, False, False, 0)

        _paste_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        _paste_box.set_halign(Gtk.Align.CENTER)
        _paste_box.pack_start(_AgentIcon("paste", size=16), False, False, 0)
        _paste_box.pack_start(Gtk.Label(label="Coller"), False, False, 0)
        btn_paste = Gtk.Button()
        btn_paste.add(_paste_box)
        btn_paste.get_style_context().add_class("pk-tag")
        row_open.pack_start(btn_paste, False, False, 0)
        tab_key.pack_start(row_open, False, False, 2)

        entry_key = Gtk.Entry()
        entry_key.set_width_chars(12)
        entry_key.set_visibility(False)
        entry_key.set_text(str(cfg.get("api_key") or ""))
        entry_key.set_placeholder_text("AIzaSy... (optionnel)")
        entry_key.get_style_context().add_class("pk-minimal-entry")
        tab_key.pack_start(entry_key, False, False, 2)

        lbl_msg = Gtk.Label(label="", xalign=0)
        lbl_msg.set_line_wrap(True)
        lbl_msg.get_style_context().add_class("pk-muted")
        tab_key.pack_start(lbl_msg, False, False, 2)

        btn_paste.connect(
            "clicked",
            lambda *_: self._paste_to_entry_async(entry_key, lbl_msg, "Presse-papier vide."),
        )

        btn_verify = Gtk.Button(label="✓ Vérifier & Connecter Clé")
        btn_verify.get_style_context().add_class("pk-tag-active")

        def _do_verify(*_a: Any) -> None:
            raw_k = entry_key.get_text().strip()
            if not raw_k:
                lbl_msg.set_text("Colle d'abord une clé API.")
                return
            cur_m = str(self.ai_agent.get_ai_config().get("model") or "")
            valid_api = {m[0] for m in ProjectKAIAgent.GEMINI_API_MODELS}
            mdl = cur_m if cur_m in valid_api else ProjectKAIAgent.DEFAULT_GEMINI_MODEL
            if os.environ.get("PROJECT_K_DRY_RUN") == "1":
                self.ai_agent.set_provider("gemini", model=mdl, api_key=raw_k)
                self._refresh_connection_badge()
                self.view_stack.set_visible_child_name("chat")
                return

            btn_verify.set_sensitive(False)
            lbl_msg.set_text("Vérification auprès de Google AI...")

            def _bg() -> None:
                ok, info_msg = ProjectKAIAgent.verify_gemini_key(raw_k, model=mdl)

                def _done() -> bool:
                    if not getattr(self, "_alive", False):
                        return False
                    btn_verify.set_sensitive(True)
                    lbl_msg.set_text(info_msg)
                    if ok:
                        self.ai_agent.set_provider("gemini", model=mdl, api_key=raw_k)
                        self._refresh_connection_badge()
                        self._refresh_models_async("gemini")
                        self._add_bubble("SYSTEM", info_msg)
                        self.view_stack.set_visible_child_name("chat")
                    return False

                GLib.idle_add(_done)

            threading.Thread(target=_bg, daemon=True).start()

        btn_verify.connect("clicked", _do_verify)
        entry_key.connect("activate", _do_verify)
        tab_key.pack_start(btn_verify, False, False, 2)
        nb.append_page(tab_key, Gtk.Label(label="Clé API"))

        # Ligne compacte Voix hors-ligne (Vosk FR)
        voice_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        has_vosk_mod = _vosk_module_available()
        has_vosk_mdl = find_vosk_model() is not None
        stt_list = detect_stt_backends(self.ai_agent)
        if has_vosk_mod and has_vosk_mdl:
            v_txt = "◎ Voix FR hors-ligne : Vosk prêt"
        elif stt_list:
            v_txt = f"◎ Voix : {', '.join(stt_list)}"
        else:
            v_txt = "◎ Voix hors-ligne : modèle FR requis"
        lbl_voice_st = Gtk.Label(label=v_txt, xalign=0)
        lbl_voice_st.set_ellipsize(Pango.EllipsizeMode.END)
        lbl_voice_st.set_max_width_chars(30)
        lbl_voice_st.get_style_context().add_class("pk-muted")
        voice_row.pack_start(lbl_voice_st, True, True, 0)

        if has_vosk_mod and not has_vosk_mdl:
            btn_dl_vosk = Gtk.Button(label="⬇ Modèle FR (41 Mo)")
            btn_dl_vosk.get_style_context().add_class("pk-tag")

            def _dl_vosk(*_a: Any) -> None:
                btn_dl_vosk.set_sensitive(False)
                lbl_voice_st.set_text("Téléchargement modèle Vosk FR...")

                def _bg_dl() -> None:
                    ok_dl, msg_dl = install_vosk_fr_model()

                    def _done_dl() -> bool:
                        if not getattr(self, "_alive", False):
                            return False
                        btn_dl_vosk.set_sensitive(not ok_dl)
                        lbl_voice_st.set_text("◎ Voix FR hors-ligne : Vosk prêt" if ok_dl else msg_dl[:48])
                        if ok_dl:
                            btn_dl_vosk.hide()
                        return False

                    GLib.idle_add(_done_dl)

                threading.Thread(target=_bg_dl, daemon=True).start()

            btn_dl_vosk.connect("clicked", _dl_vosk)
            voice_row.pack_end(btn_dl_vosk, False, False, 0)
        box.pack_end(voice_row, False, False, 0)

        return box

    def open_connect_dialog(self, tab_index: Optional[int] = None) -> None:
        """Affiche le panneau de connexion intégré dans AgentWindow sans bloquer GTK."""
        if tab_index is not None and self._connect_notebook is not None:
            try:
                self._connect_notebook.set_current_page(int(tab_index))
            except Exception:
                pass
        if hasattr(self, "view_stack"):
            self.view_stack.show_all()
            self.view_stack.set_visible_child_name("connect")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Project_K — Agent IA Cyberpunk Minimaliste")
    parser.add_argument("--check", "--self-test", dest="self_test", action="store_true")
    parser.add_argument("--prompt", type=str, default=None, help="Envoyer une requête rapide en CLI")
    parser.add_argument("--toggle", action="store_true", help="Basculer l'affichage du HUD conversationnel déjà actif")
    parser.add_argument("--voice", action="store_true", help="Ouvrir le HUD et démarrer la commande vocale")
    parser.add_argument("--window", action="store_true", help="Forcer le mode fenêtre standard au lieu du HUD flottant")
    args = parser.parse_args(argv)

    if args.self_test:
        os.environ["PROJECT_K_DRY_RUN"] = "1"
        te = ThemeEngine(dry_run=True)
        se = StorageEngine(config_path=te.config_path)
        ag = ProjectKAIAgent(te, se)
        res = ag.execute_tool("get_status")
        assert res["ok"]
        print("AGENT SELF-TEST OK")
        return 0

    if args.prompt:
        te = ThemeEngine(dry_run=True)
        se = StorageEngine(config_path=te.config_path)
        ag = ProjectKAIAgent(te, se)
        res = ag.process_chat(args.prompt)
        print(res.get("reply", ""))
        return 0

    if not args.window and os.environ.get("PROJECT_K_DRY_RUN") != "1":
        if args.voice:
            if send_agent_ipc("voice"):
                return 0
        elif send_agent_ipc("toggle"):
            return 0

    win = AgentWindow(standalone=True, force_window=args.window, start_voice=args.voice)
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
