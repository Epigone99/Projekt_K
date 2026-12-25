#!/usr/bin/env python3
"""
Project_K — Barre Supérieure Minimaliste Centrée & Thémée (`overlay-os/bar/pk-bar.py`).
Architecture 3 zones (Gauche : Bureaux 1..5 & Accès rapides | Centre géométrique exact : Date & Heure |
Droite : Capsules RAM, Réseau, Son, Batterie, Paramètres & Alimentation).
Optimisée basse consommation : lecture socket UNIX Hyprland sans fork, horloge 1 Hz pure Python,
télémétrie système découplée toutes les 4 s et synchronisation de thème en direct.
"""

from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Optional
import urllib.parse
import urllib.request

from ctypes import CDLL

# Précharger libgtk-layer-shell avant libwayland-client (sinon Hyprland ignore l'exclusive_zone)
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

from app.pk_sysutils import (  # noqa: E402
    get_battery,
    get_ram_percent,
    get_volume,
    get_wifi_state,
    set_volume,
    toggle_dnd,
    toggle_mute,
)
from app.theme_engine import ThemeEngine, _hex_to_rgb  # noqa: E402

try:
    gi.require_version("GtkLayerShell", "0.1")
    from gi.repository import GtkLayerShell  # type: ignore
except (ValueError, ImportError):
    GtkLayerShell = None

_FR_DAYS = ("LUN", "MAR", "MER", "JEU", "VEN", "SAM", "DIM")
_FR_MONTHS = ("JAN", "FÉV", "MAR", "AVR", "MAI", "JUIN", "JUIL", "AOÛ", "SEP", "OCT", "NOV", "DÉC")

BAR_CFG_PATH = Path.home() / ".config" / "project_k" / "bar.json"


def _bar_cfg_file() -> Path:
    env_p = os.environ.get("PROJECT_K_BAR_CFG_PATH", "").strip()
    if env_p:
        return Path(os.path.expanduser(env_p))
    return BAR_CFG_PATH


def load_bar_config() -> dict[str, Any]:
    """Charge la configuration de la barre (`floating`|`solid`, `top`|`bottom`)."""
    cfg: dict[str, Any] = {
        "style": "floating",
        "position": "top",
        "show_music_visualizer": True,
    }
    fp = _bar_cfg_file()
    try:
        if fp.is_file():
            raw = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                if raw.get("style") in ("floating", "solid"):
                    cfg["style"] = raw["style"]
                pos = raw.get("position")
                if pos in ("top", "bottom"):
                    cfg["position"] = pos
                elif pos == "autohide":
                    cfg["position"] = "top"
                if "show_music_visualizer" in raw:
                    cfg["show_music_visualizer"] = bool(raw["show_music_visualizer"])
    except Exception:
        pass
    return cfg


def save_bar_config(cfg: dict[str, Any]) -> dict[str, Any]:
    """Persiste la configuration de la barre dans `~/.config/project_k/bar.json`."""
    cur = load_bar_config()
    if cfg.get("style") in ("floating", "solid"):
        cur["style"] = cfg["style"]
    pos = cfg.get("position")
    if pos in ("top", "bottom"):
        cur["position"] = pos
    elif pos == "autohide":
        cur["position"] = "top"
    if "show_music_visualizer" in cfg:
        cur["show_music_visualizer"] = bool(cfg["show_music_visualizer"])
    fp = _bar_cfg_file()
    try:
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(json.dumps(cur, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass
    return cur


def _query_active_media() -> dict[str, Any]:
    """Détecte le premier lecteur audio/vidéo actif (YouTube/Zen, LiMusic, mpv, VLC via MPRIS, puis fallback pactl)."""
    res: dict[str, Any] = {"playing": False, "title": "", "art_url": "", "player": ""}
    if os.environ.get("PROJECT_K_DRY_RUN") == "1":
        return res
    if shutil.which("playerctl"):
        try:
            proc = subprocess.run(
                [
                    "playerctl",
                    "-a",
                    "metadata",
                    "--format",
                    "{{playerName}}||{{status}}||{{artist}}||{{title}}||{{mpris:artUrl}}",
                ],
                capture_output=True,
                text=True,
                timeout=0.5,
            )
            if proc.returncode == 0 and proc.stdout:
                for raw_line in proc.stdout.splitlines():
                    parts = raw_line.split("||")
                    if len(parts) < 5:
                        continue
                    pname, pstat, artist, title, art_url = [p.strip() for p in parts[:5]]
                    if pstat == "Playing":
                        lbl = f"{artist} · {title}".strip(" ·") if artist else title
                        return {
                            "playing": True,
                            "title": lbl or pname or "Lecture en cours",
                            "art_url": art_url,
                            "player": pname,
                        }
        except Exception:
            pass
    if shutil.which("pactl"):
        try:
            proc = subprocess.run(["pactl", "list", "sink-inputs"], capture_output=True, text=True, timeout=0.45)
            if proc.returncode == 0 and proc.stdout:
                blocks = proc.stdout.split("Sink Input #")
                for blk in blocks[1:]:
                    if "Corked: no" not in blk:
                        continue
                    media_name = ""
                    app_name = ""
                    for ln in blk.splitlines():
                        s = ln.strip()
                        if s.startswith("media.name = "):
                            media_name = s.split("=", 1)[1].strip().strip('"')
                        elif s.startswith("application.name = "):
                            app_name = s.split("=", 1)[1].strip().strip('"')
                    lbl = media_name or app_name
                    if lbl:
                        return {"playing": True, "title": lbl, "art_url": "", "player": ""}
        except Exception:
            pass
    return res


def _load_art_pixbuf(art_url: str, cache: dict[str, Any], size: int = 20) -> Any:
    """Charge et met en cache (max 16 entrées) la miniature pochette / YouTube (`file://` ou `https://`)."""
    url = (art_url or "").strip()
    if not url:
        return None
    if url in cache:
        return cache[url]
    try:
        from gi.repository import GdkPixbuf

        raw_bytes: Optional[bytes] = None
        if url.startswith("file://"):
            p = Path(urllib.parse.unquote(urllib.parse.urlparse(url).path))
            if p.is_file() and p.stat().st_size <= 4 * 1024 * 1024:
                raw_bytes = p.read_bytes()
        elif url.startswith(("https://", "http://")):
            req = urllib.request.Request(url, headers={"User-Agent": "ProjectK-Bar/1.0"})
            with urllib.request.urlopen(req, timeout=1.5) as resp:
                data = resp.read(2 * 1024 * 1024)
                if data:
                    raw_bytes = data
        if not raw_bytes:
            return None
        loader = GdkPixbuf.PixbufLoader()
        loader.write(raw_bytes)
        loader.close()
        pb = loader.get_pixbuf()
        if pb is None:
            return None
        scaled = pb.scale_simple(size, size, GdkPixbuf.InterpType.BILINEAR)
        if scaled is not None:
            if len(cache) >= 16:
                cache.pop(next(iter(cache)))
            cache[url] = scaled
            return scaled
    except Exception:
        pass
    return None


class BarVectorIcon(Gtk.DrawingArea):
    """Icône vectorielle Cairo ultra-nette (0 dépendance police/emoji, 0 tofu, 0 Mo RAM extra)."""

    def __init__(
        self,
        kind: str,
        accent_rgb: tuple[int, int, int] = (244, 244, 245),
        fg_rgb: tuple[int, int, int] = (244, 244, 245),
    ) -> None:
        super().__init__()
        self.kind = kind
        self._accent = accent_rgb
        self._fg = fg_rgb
        self._value: float = 0.0
        self._mode: str = "lan"
        self._muted: bool = False
        self._charging: bool = False
        w = 22 if kind == "bat" else (20 if kind in ("ram", "vol") else 18)
        self.set_size_request(w, 18)
        self.set_halign(Gtk.Align.CENTER)
        self.set_valign(Gtk.Align.CENTER)
        self.connect("draw", self._on_draw)

    def set_theme_colors(self, accent_rgb: tuple[int, int, int], fg_rgb: tuple[int, int, int]) -> None:
        self._accent = accent_rgb
        self._fg = fg_rgb
        self.queue_draw()

    def set_state(
        self,
        value: float = 0.0,
        mode: str = "",
        muted: bool = False,
        charging: bool = False,
    ) -> None:
        self._value = max(0.0, min(100.0, float(value)))
        if mode:
            self._mode = mode
        self._muted = bool(muted)
        self._charging = bool(charging)
        self.queue_draw()

    def _on_draw(self, w_obj: Gtk.Widget, cr: cairo.Context) -> bool:
        w = max(12.0, float(w_obj.get_allocated_width()))
        h = max(10.0, float(w_obj.get_allocated_height()))
        cx, cy = w * 0.5, h * 0.5
        ar, ag, ab = self._accent[0] / 255.0, self._accent[1] / 255.0, self._accent[2] / 255.0
        fr, fg, fb = self._fg[0] / 255.0, self._fg[1] / 255.0, self._fg[2] / 255.0
        hovered = bool(w_obj.get_style_context().get_state() & Gtk.StateFlags.PRELIGHT)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)

        if self.kind == "menu":
            cr.set_source_rgba(*( (ar, ag, ab, 0.96) if hovered else (fr, fg, fb, 0.82) ))
            cr.set_line_width(1.08)
            cr.set_line_cap(cairo.LINE_CAP_BUTT)
            for dy in (-3.3, 0.0, 3.3):
                cr.move_to(cx - 5.0, round(cy + dy) + 0.5)
                cr.line_to(cx + 5.0, round(cy + dy) + 0.5)
            cr.stroke()
            return False

        if self.kind == "power":
            cr.set_source_rgba(*( (0.94, 0.27, 0.27, 0.96) if hovered else (fr, fg, fb, 0.82) ))
            cr.set_line_width(1.1)
            cr.set_line_cap(cairo.LINE_CAP_ROUND)
            cr.new_sub_path()
            cr.arc(cx, cy + 0.5, 4.3, -0.28 * math.pi, 1.28 * math.pi)
            cr.stroke()
            cr.move_to(cx, cy - 5.1)
            cr.line_to(cx, cy - 0.6)
            cr.stroke()
            return False

        if self.kind == "notif":
            return self._draw_notif_icon(cr, cx, cy, ar, ag, ab, fr, fg, fb, hovered=hovered)
        if self.kind == "ram":
            bw, bh = 11.0, 6.4
            bx, by = round(cx - bw * 0.5) + 0.5, round(cy - bh * 0.5) + 0.5
            cr.set_source_rgba(fr, fg, fb, 0.44)
            cr.set_line_width(0.95)
            for i in range(3):
                px = round(bx + 2.2 + i * 3.1) + 0.5
                cr.move_to(px, by - 1.8)
                cr.line_to(px, by)
                cr.move_to(px, by + bh)
                cr.line_to(px, by + bh + 1.8)
            cr.stroke()
            cr.set_source_rgba(fr, fg, fb, 0.80)
            cr.set_line_width(1.0)
            cr.rectangle(bx, by, bw, bh)
            cr.stroke()
            fill_w = max(1.0, (bw - 3.0) * (self._value / 100.0))
            cr.set_source_rgba(ar, ag, ab, 0.88)
            cr.rectangle(bx + 1.5, by + 1.5, fill_w, bh - 3.0)
            cr.fill()
            return False

        if self.kind == "net":
            if self._mode == "off":
                cr.set_source_rgba(fr, fg, fb, 0.36)
                cr.set_line_width(1.05)
                cr.move_to(cx - 4.2, cy - 3.5)
                cr.line_to(cx + 4.2, cy + 3.5)
                cr.move_to(cx + 4.2, cy - 3.5)
                cr.line_to(cx - 4.2, cy + 3.5)
                cr.stroke()
                return False
            if self._mode == "wifi":
                cr.set_source_rgba(*( (ar, ag, ab, 0.94) if hovered else (fr, fg, fb, 0.84) ))
                cr.set_line_width(1.08)
                wy = cy + 4.0
                for rad in (3.0, 5.6, 8.2):
                    cr.new_sub_path()
                    cr.arc(cx, wy, rad, -math.pi * 0.78, -math.pi * 0.22)
                cr.stroke()
                cr.arc(cx, wy - 0.5, 1.05, 0.0, math.tau)
                cr.fill()
                return False
            cr.set_source_rgba(*( (ar, ag, ab, 0.94) if hovered else (fr, fg, fb, 0.84) ))
            cr.set_line_width(1.0)
            cr.rectangle(round(cx - 4.5) + 0.5, round(cy - 4.0) + 0.5, 9.0, 5.8)
            cr.stroke()
            for dx in (-2.0, 0.0, 2.0):
                px = round(cx + dx) + 0.5
                cr.move_to(px, cy - 2.2)
                cr.line_to(px, cy - 0.4)
            cr.move_to(cx, cy + 1.8)
            cr.line_to(cx, cy + 4.5)
            cr.move_to(cx - 3.8, round(cy + 4.5) + 0.5)
            cr.line_to(cx + 3.8, round(cy + 4.5) + 0.5)
            cr.stroke()
            return False

        if self.kind == "vol":
            col = (0.94, 0.28, 0.28, 0.88) if self._muted else (fr, fg, fb, 0.86)
            cr.set_source_rgba(*col)
            cr.set_line_width(1.05)
            cr.new_path()
            cr.move_to(cx - 5.2, cy - 1.9)
            cr.line_to(cx - 3.1, cy - 1.9)
            cr.line_to(cx - 0.6, cy - 4.2)
            cr.line_to(cx - 0.6, cy + 4.2)
            cr.line_to(cx - 3.1, cy + 1.9)
            cr.line_to(cx - 5.2, cy + 1.9)
            cr.close_path()
            cr.stroke()
            if self._muted:
                cr.move_to(cx + 1.5, cy - 2.0)
                cr.line_to(cx + 5.1, cy + 2.0)
                cr.move_to(cx + 5.1, cy - 2.0)
                cr.line_to(cx + 1.5, cy + 2.0)
                cr.stroke()
            else:
                cr.set_source_rgba(ar, ag, ab, 0.86)
                cr.set_line_width(1.0)
                if self._value > 0:
                    cr.new_sub_path()
                    cr.arc(cx - 0.4, cy, 2.8, -0.72, 0.72)
                if self._value >= 45:
                    cr.new_sub_path()
                    cr.arc(cx - 0.4, cy, 5.0, -0.68, 0.68)
                cr.stroke()
            return False

        bw, bh = 13.0, 7.0
        bx, by = round(cx - bw * 0.5 - 0.8) + 0.5, round(cy - bh * 0.5) + 0.5
        cr.set_source_rgba(fr, fg, fb, 0.82)
        cr.set_line_width(1.0)
        cr.rectangle(bx, by, bw, bh)
        cr.stroke()
        cr.rectangle(bx + bw + 0.8, cy - 1.6, 1.3, 3.2)
        cr.fill()
        pct = self._value / 100.0
        if not self._charging and self._value <= 20:
            cr.set_source_rgba(0.94, 0.27, 0.27, 0.92)
        else:
            cr.set_source_rgba(ar, ag, ab, 0.86 if self._charging else 0.72)
        fw = max(1.2, (bw - 3.0) * pct)
        cr.rectangle(bx + 1.5, by + 1.5, fw, bh - 3.0)
        cr.fill()
        if self._charging:
            cr.set_source_rgba(0.06, 0.07, 0.09, 0.92)
            cr.new_path()
            ex = bx + bw * 0.5
            cr.move_to(ex + 0.9, by + 0.8)
            cr.line_to(ex - 1.4, cy + 0.2)
            cr.line_to(ex + 0.1, cy + 0.2)
            cr.line_to(ex - 0.9, by + bh - 0.8)
            cr.line_to(ex + 1.5, cy - 0.2)
            cr.line_to(ex - 0.1, cy - 0.2)
            cr.close_path()
            cr.fill()
        return False

    def _draw_notif_icon(
        self,
        cr: cairo.Context,
        cx: float,
        cy: float,
        ar: float,
        ag: float,
        ab: float,
        fr: float,
        fg: float,
        fb: float,
        hovered: bool = False,
    ) -> bool:
        if self._muted:
            cr.set_source_rgba(fr, fg, fb, 0.42)
        elif self._value > 0 or hovered:
            cr.set_source_rgba(ar, ag, ab, 0.95)
        else:
            cr.set_source_rgba(fr, fg, fb, 0.82)
        cr.set_line_width(1.05)
        cr.arc(cx, cy - 1.1, 3.2, math.pi, 0.0)
        cr.line_to(cx + 4.3, cy + 2.5)
        cr.line_to(cx - 4.3, cy + 2.5)
        cr.close_path()
        cr.stroke()
        cr.arc(cx, cy + 3.6, 1.0, 0.0, math.pi)
        cr.stroke()
        if self._muted:
            cr.set_source_rgba(fr, fg, fb, 0.62)
            cr.move_to(cx - 4.4, cy - 4.0)
            cr.line_to(cx + 4.4, cy + 4.2)
            cr.stroke()
        elif self._value > 0:
            cr.set_source_rgba(ar, ag, ab, 1.0)
            cr.arc(cx + 3.8, cy - 3.4, 1.65, 0.0, math.tau)
            cr.fill()
        return False


class AudioSpectrumPill(Gtk.Box):
    """Onde audio compacte intégrée dans la capsule SON (7 barres Cairo fluides + miniature 14px, 0 % CPU au repos)."""

    def __init__(self, accent_rgb: tuple[int, int, int] = (56, 189, 248)) -> None:
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.set_valign(Gtk.Align.CENTER)
        self._accent = accent_rgb
        self._playing = False
        self._active_player = ""
        self._phase = 0.0
        self._anim_id = 0
        self._bars: list[float] = [0.22] * 7

        self.art_img = Gtk.Image()
        self.art_img.set_size_request(14, 14)
        self.art_img.set_no_show_all(True)
        self.art_img.hide()
        self.pack_start(self.art_img, False, False, 0)

        self.wave = Gtk.DrawingArea()
        self.wave.set_size_request(28, 14)
        self.wave.connect("draw", self._on_draw_wave)
        self.pack_start(self.wave, False, False, 0)

        # Conservé caché pour compatibilité (titre affiché en infobulle de la capsule SON)
        self.lbl_track = Gtk.Label(label="", xalign=0)
        self.lbl_track.set_no_show_all(True)
        self.lbl_track.hide()

        self.set_no_show_all(True)
        self.hide()

    def set_accent(self, rgb: tuple[int, int, int]) -> None:
        self._accent = rgb
        self.wave.queue_draw()

    def _run_playerctl(self, subcmd: str) -> None:
        if shutil.which("playerctl"):
            cmd = ["playerctl"]
            if self._active_player:
                cmd.extend(["-p", self._active_player])
            cmd.append(subcmd)
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def update_state(
        self,
        playing: bool,
        title: str,
        enabled: bool = True,
        art_pixbuf: Any = None,
        player: str = "",
    ) -> None:
        if not enabled or not playing:
            self._playing = False
            self._active_player = ""
            if self._anim_id:
                GLib.source_remove(self._anim_id)
                self._anim_id = 0
            self.art_img.hide()
            self.hide()
            return
        self._playing = True
        self._active_player = str(player or "")
        short_t = (title or "Lecture en cours").strip()[:30]
        self.lbl_track.set_text(short_t)
        if art_pixbuf is not None:
            self.art_img.set_from_pixbuf(art_pixbuf)
            self.art_img.show()
        else:
            self.art_img.clear()
            self.art_img.hide()
        self.show()
        self.wave.show()
        if not self._anim_id:
            self._anim_id = GLib.timeout_add(48, self._tick_wave)

    def _tick_wave(self) -> bool:
        if not self._playing:
            self._anim_id = 0
            return False
        self._phase += 0.28
        for i in range(len(self._bars)):
            bass_env = 1.0 - abs(i - 3.0) / 4.2
            v = 0.22 + 0.76 * bass_env * (0.5 + 0.5 * math.sin(self._phase * (1.15 + i * 0.31) + i * 0.95))
            self._bars[i] = max(0.14, min(1.0, v))
        self.wave.queue_draw()
        return True

    def _on_draw_wave(self, w_obj: Gtk.Widget, cr: cairo.Context) -> bool:
        w = max(1.0, float(w_obj.get_allocated_width()))
        h = max(1.0, float(w_obj.get_allocated_height()))
        ar, ag, ab = self._accent
        n = len(self._bars)
        gap = 1.6
        bw = max(2.0, (w - gap * (n - 1)) / n)
        cr.set_source_rgba(ar / 255.0, ag / 255.0, ab / 255.0, 0.94)
        for i, val in enumerate(self._bars):
            bh = max(2.0, val * (h - 2.0))
            x = i * (bw + gap)
            y = (h - bh) * 0.5
            cr.rectangle(x, y, bw, bh)
        cr.fill()
        return False

    def stop(self) -> None:
        self._playing = False
        if self._anim_id:
            try:
                GLib.source_remove(self._anim_id)
            except Exception:
                pass
            self._anim_id = 0


def format_centered_clock(now: Optional[time.struct_time] = None) -> str:
    lt = now or time.localtime()
    day_name = _FR_DAYS[lt.tm_wday % 7]
    mon_name = _FR_MONTHS[(lt.tm_mon - 1) % 12]
    return f"◈  {day_name} {lt.tm_mday:02d} {mon_name}  ·  {lt.tm_hour:02d}:{lt.tm_min:02d}:{lt.tm_sec:02d}"


def _hypr_socket_path(sock_name: str = ".socket.sock") -> Optional[Path]:
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "").strip()
    if not sig:
        return None
    xdg = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}").strip()
    for base in (Path(xdg) / "hypr" / sig, Path("/tmp/hypr") / sig):
        cand = base / sock_name
        if cand.exists():
            return cand
    return None


def parse_hypr_ws_event(line: str) -> Optional[int]:
    """Extrait l'ID de bureau depuis une ligne d'événement Socket 2 Hyprland."""
    raw = (line or "").strip()
    if ">>" not in raw:
        return None
    ev_name, payload = raw.split(">>", 1)
    ws_str = ""
    if ev_name in ("workspace", "workspacev2"):
        ws_str = payload.split(",", 1)[0].strip()
    elif ev_name in ("focusedmon", "focusedmonv2"):
        parts = payload.split(",")
        if len(parts) >= 2:
            ws_str = parts[1].strip()
    else:
        return None
    try:
        ws_id = int(ws_str)
        return ws_id if ws_id > 0 else None
    except ValueError:
        return None


def is_true_fullscreen_mode(val: Any) -> bool:
    """Retourne True uniquement pour un vrai plein écran Hyprland (bitmask `& 2 != 0`).
    `0` = normal, `1` = maximisé (grand format), `2` = plein écran, `3` = maximisé + plein écran.
    """
    if isinstance(val, bool):
        return val
    try:
        return bool(int(val) & 2)
    except (TypeError, ValueError):
        return False


def parse_hypr_fullscreen_event(line: str) -> Optional[bool]:
    """Extrait l'état depuis un événement Hyprland `fullscreen>>1|0`."""
    raw = (line or "").strip()
    if not raw.startswith("fullscreen>>"):
        return None
    payload = raw.split(">>", 1)[1].strip()
    if payload == "1":
        return True
    if payload == "0":
        return False
    return None


def _hypr_query_json_fast(query: str) -> Any:
    """Interroge rapidement le socket UNIX Hyprland (0 fork, timeout 0.08 s)."""
    sock_path = _hypr_socket_path(".socket.sock")
    if sock_path is None:
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(0.08)
            s.connect(str(sock_path))
            s.sendall(query.encode("utf-8"))
            chunks: list[bytes] = []
            while True:
                part = s.recv(4096)
                if not part:
                    break
                chunks.append(part)
        raw = b"".join(chunks).decode("utf-8", errors="ignore").strip()
        if raw:
            return json.loads(raw)
    except Exception:
        return None
    return None


_TASK_IGNORE_TITLES = {
    "PROJECT_K // BAR",
    "PROJECT_K // WALLPAPER",
    "PROJECT_K // LOCK",
    "PROJECT_K // NOTIFY",
    "PROJECT_K // SWITCH",
    "PROJECT_K // AVATAR",
}

_TASK_IGNORE_CLASSES = {
    "pk-bar.py",
    "pk-wall.py",
    "pk-notify.py",
    "pk-switch.py",
    "pk-avatar.py",
    "pk-shelld",
    "wofi",
}


def filter_workspace_tasks(
    clients: list[dict[str, Any]],
    active_ws: int,
    minimized_origins: Optional[dict[str, int]] = None,
    active_addr: str = "",
) -> list[dict[str, Any]]:
    """Filtre uniquement les fenêtres (actives ou réduites) du bureau `active_ws`."""
    origins = minimized_origins or {}
    out: list[dict[str, Any]] = []
    for c in clients:
        if not isinstance(c, dict):
            continue
        if c.get("mapped") is False:
            continue
        title = str(c.get("title") or "").strip()
        cls = str(c.get("class") or "").strip()
        if title in _TASK_IGNORE_TITLES or cls.lower() in _TASK_IGNORE_CLASSES:
            continue
        addr = str(c.get("address") or "").strip()
        ws_obj = c.get("workspace") if isinstance(c.get("workspace"), dict) else {}
        ws_name = str(ws_obj.get("name") or "")
        ws_id = int(ws_obj.get("id", 0) or 0)
        is_min = ws_name == "special:minimized"
        if is_min:
            orig_ws = int(origins.get(addr, active_ws) or active_ws)
            if orig_ws != active_ws:
                continue
        elif ws_id != active_ws:
            continue
        label = (title or cls or "App").strip()
        out.append(
            {
                "address": addr,
                "label": label,
                "class": cls,
                "minimized": is_min,
                "active": (not is_min) and bool(active_addr) and addr == active_addr,
            }
        )
    out.sort(key=lambda x: (1 if x["minimized"] else 0, x["label"].lower()))
    return out


def _read_minimized_origins() -> dict[str, int]:
    env_p = os.environ.get("PROJECT_K_MINIMIZED_MAP", "").strip()
    fp = Path(os.path.expanduser(env_p)) if env_p else (Path.home() / ".cache" / "project_k" / "minimized_ws.json")
    try:
        if fp.is_file():
            raw = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return {str(k): int(v) for k, v in raw.items() if str(k)}
    except Exception:
        pass
    return {}


def query_hypr_true_fullscreen_fast() -> Optional[bool]:
    """Vérifie si le bureau actif possède une fenêtre en vrai plein écran (`fullscreen & 2 != 0`).
    Retourne `None` hors Hyprland / sans socket.
    """
    if _hypr_socket_path(".socket.sock") is None:
        return None
    ws = _hypr_query_json_fast("j/activeworkspace")
    if not isinstance(ws, dict):
        return None
    if not ws.get("hasfullscreen", False):
        return False
    ws_id = int(ws.get("id", 0) or 0)
    win = _hypr_query_json_fast("j/activewindow")
    if isinstance(win, dict):
        win_ws = int((win.get("workspace") or {}).get("id", -1) or -1)
        if win_ws == ws_id and is_true_fullscreen_mode(win.get("fullscreen", 0)):
            return True
    clients = _hypr_query_json_fast("j/clients")
    if isinstance(clients, list):
        return any(
            isinstance(c, dict)
            and int((c.get("workspace") or {}).get("id", -1) or -1) == ws_id
            and bool(c.get("mapped", True))
            and is_true_fullscreen_mode(c.get("fullscreen", 0))
            for c in clients
        )
    return False


def _to_hypr_lua_ws_cmd(cmd: str) -> Optional[str]:
    raw = (cmd or "").strip()
    if raw.startswith("dispatch workspace "):
        arg = raw[len("dispatch workspace "):].strip()
        try:
            ws_expr = str(int(arg))
        except ValueError:
            ws_expr = json.dumps(arg)
        return f"dispatch hl.dsp.focus({{ workspace = {ws_expr} }})"
    if raw.startswith("dispatch movetoworkspace "):
        arg = raw[len("dispatch movetoworkspace "):].strip()
        try:
            ws_expr = str(int(arg))
        except ValueError:
            ws_expr = json.dumps(arg)
        return f"dispatch hl.dsp.window.move({{ workspace = {ws_expr} }})"
    return None


def _hypr_send_once(sock_path: Path, payload: str) -> tuple[bool, str]:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(0.12)
            s.connect(str(sock_path))
            s.sendall(payload.encode("utf-8"))
            rep = s.recv(2048).decode("utf-8", errors="ignore")
        low = rep.lower()
        return ("error:" not in low and "dispatch in lua" not in low), rep
    except Exception as exc:
        return False, str(exc)


def _hypr_dispatch_fast(cmd: str) -> bool:
    sock_path = _hypr_socket_path(".socket.sock")
    if sock_path is not None:
        ok, _rep = _hypr_send_once(sock_path, cmd)
        if ok:
            return True
        lua_cmd = _to_hypr_lua_ws_cmd(cmd)
        if lua_cmd:
            ok_lua, _rep_lua = _hypr_send_once(sock_path, lua_cmd)
            if ok_lua:
                return True
    return False


def query_hypr_workspaces_fast() -> Optional[list[int]]:
    """Lit la liste des IDs de bureaux existants via socket UNIX Hyprland (< 0.05 ms)."""
    sock_path = _hypr_socket_path(".socket.sock")
    if sock_path is not None:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(0.08)
                s.connect(str(sock_path))
                s.sendall(b"j/workspaces")
                chunks: list[bytes] = []
                while True:
                    part = s.recv(4096)
                    if not part:
                        break
                    chunks.append(part)
            raw = b"".join(chunks).decode("utf-8", errors="ignore").strip()
            if raw:
                data = json.loads(raw)
                if isinstance(data, list):
                    ids = sorted({int(w.get("id", 0)) for w in data if isinstance(w, dict) and int(w.get("id", 0)) > 0})
                    if ids:
                        return ids
        except Exception:
            pass
    return None


def compute_workspace_strip_spec(active_ws: int, populated_ws: Optional[list[int]] = None) -> tuple[str, list[int]]:
    """
    Adapte dynamiquement l'affichage des bureaux virtuels :
    - Jusqu'à 5 bureaux max : boutons numérotés (`1..N`).
    - Au-delà de 5 (ex. bureau 6, 7, 8, 9...) : badge explicite `WS XX` + points cliquables (`dot`).
    """
    cur = max(1, int(active_ws or 1))
    ws_set = {w for w in (populated_ws or []) if isinstance(w, int) and w > 0}
    ws_set.add(1)
    ws_set.add(cur)
    max_ws = max(ws_set)
    if max_ws <= 5 and len(ws_set) <= 5:
        ids = sorted(ws_set)
        return "numbered", ids
    ids = sorted(ws_set)
    return "compact_dots", ids


def query_hypr_active_ws_fast() -> Optional[int]:
    """Lit le bureau actif via le socket UNIX Hyprland (< 0.05 ms, zéro fork processus)."""
    sock_path = _hypr_socket_path(".socket.sock")
    if sock_path is not None:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(0.08)
                s.connect(str(sock_path))
                s.sendall(b"j/activeworkspace")
                chunks: list[bytes] = []
                while True:
                    part = s.recv(4096)
                    if not part:
                        break
                    chunks.append(part)
            raw = b"".join(chunks).decode("utf-8", errors="ignore").strip()
            if raw:
                return int(json.loads(raw).get("id", 1))
        except Exception:
            pass
    if shutil.which("hyprctl"):
        try:
            p = subprocess.run(["hyprctl", "activeworkspace", "-j"], capture_output=True, text=True, timeout=0.35)
            if p.returncode == 0 and p.stdout:
                return int(json.loads(p.stdout).get("id", 1))
        except Exception:
            pass
    return None


def query_notify_status_fast() -> Optional[dict[str, Any]]:
    """Interroge rapidement `pk-notify` via sa socket UNIX (0.05s max, zéro fork)."""
    candidates: list[Path] = []
    env_sock = os.environ.get("PROJECT_K_NOTIFY_SOCK", "").strip()
    if env_sock:
        candidates.append(Path(os.path.expanduser(env_sock)).resolve())
    else:
        xdg = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}").strip()
        if xdg:
            candidates.append(Path(xdg) / "project_k" / "notify.sock")
        candidates.append(Path(f"/tmp/project_k_{os.getuid()}") / "notify.sock")

    for spath in candidates:
        if not spath.exists():
            continue
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as cli:
                cli.settimeout(0.05)
                cli.connect(str(spath))
                cli.sendall(b'{"action":"status"}\n')
                raw = cli.recv(4096).split(b"\n", 1)[0].decode("utf-8", errors="ignore").strip()
                if raw:
                    data = json.loads(raw)
                    if isinstance(data, dict) and data.get("ok"):
                        return data
        except Exception:
            continue
    return None


class RetractableTopBar(Gtk.Window):
    COLLAPSED_H = 4
    EXPANDED_H = 40

    def __init__(self, te: Optional[ThemeEngine] = None, standalone: bool = True) -> None:
        super().__init__(title="PROJECT_K // BAR")
        self.te = te or ThemeEngine(dry_run=True)
        self.bar_cfg = load_bar_config()
        self.bar_style = str(self.bar_cfg.get("style", "floating"))
        raw_pos = str(self.bar_cfg.get("position", "top"))
        self.bar_pos = "bottom" if raw_pos == "bottom" else "top"
        self.show_music_viz = bool(self.bar_cfg.get("show_music_visualizer", True))
        self.standalone = standalone
        self.expanded = False
        self._fullscreen_active: bool = False
        self._collapse_timer: int = 0
        self._tick_idx: int = 0
        self._bg_busy: bool = False
        self._art_cache: dict[str, Any] = {}
        self._last_wall_ws: int = 0
        self._cfg_mtime_ns: int = self._read_cfg_mtime()
        self._ev_sock: Optional[socket.socket] = None
        self._ev_watch_id: int = 0
        self._ev_buf: str = ""
        self._css_provider = Gtk.CssProvider()

        self.get_style_context().add_class("pk-bar-win")
        self.set_decorated(False)
        self.set_keep_above(True)
        self.set_accept_focus(False)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)

        screen = self.get_screen()
        mon_w = 1600
        if screen is not None:
            vis = screen.get_rgba_visual()
            if vis is not None and screen.is_composited():
                self.set_visual(vis)
            Gtk.StyleContext.add_provider_for_screen(
                screen, self._css_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 3
            )
            disp = Gdk.Display.get_default()
            if disp is not None:
                mon = disp.get_primary_monitor() or disp.get_monitor(0)
                if mon is not None:
                    mon_w = mon.get_geometry().width
        self.bar_width = mon_w
        self.set_app_paintable(True)

        if GtkLayerShell is not None:
            GtkLayerShell.init_for_window(self)
            if hasattr(GtkLayerShell, "set_namespace"):
                GtkLayerShell.set_namespace(self, "pk-bar")
            GtkLayerShell.set_layer(self, GtkLayerShell.Layer.TOP)
            edge = GtkLayerShell.Edge.BOTTOM if self.bar_pos == "bottom" else GtkLayerShell.Edge.TOP
            GtkLayerShell.set_anchor(self, edge, True)
            GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.LEFT, True)
            GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.RIGHT, True)
            GtkLayerShell.set_exclusive_zone(self, self._normal_exclusive_zone())

        self._apply_css()
        self._build_ui()
        self.root.show_all()
        self.expanded = True
        self.set_default_size(self.bar_width, self.EXPANDED_H)
        self._expand_now()

        self.add_events(
            Gdk.EventMask.ENTER_NOTIFY_MASK
            | Gdk.EventMask.LEAVE_NOTIFY_MASK
            | Gdk.EventMask.SCROLL_MASK
        )
        self.connect("draw", self._on_draw)
        self.connect("enter-notify-event", self._on_enter)
        self.connect("leave-notify-event", self._on_leave)
        self.connect("scroll-event", self._on_scroll)
        self.connect("destroy", self._on_bar_destroy)
        if standalone:
            self.connect("destroy", Gtk.main_quit)

        self._start_hypr_event_listener()
        self._sync_fullscreen_state()
        self._refresh(force_full=True)
        self._timer_id = GLib.timeout_add(1000, self._on_tick)

    def _normal_exclusive_zone(self) -> int:
        return self.EXPANDED_H + (4 if self.bar_style == "floating" else 0)

    def _should_autohide(self) -> bool:
        """La barre se replie uniquement lorsqu'une fenêtre est en vrai plein écran."""
        return bool(self._fullscreen_active)

    def _set_fullscreen_state(self, is_fs: bool) -> None:
        target = bool(is_fs)
        if target == self._fullscreen_active:
            if not target and not self.expanded:
                self._expand_now()
            return
        self._fullscreen_active = target
        if GtkLayerShell is not None:
            if target:
                GtkLayerShell.set_layer(self, GtkLayerShell.Layer.OVERLAY)
                GtkLayerShell.set_exclusive_zone(self, 0)
            else:
                GtkLayerShell.set_layer(self, GtkLayerShell.Layer.TOP)
                GtkLayerShell.set_exclusive_zone(self, self._normal_exclusive_zone())
        if target:
            self._collapse_now()
        else:
            self._expand_now()

    def _sync_fullscreen_state(self) -> None:
        if os.environ.get("PROJECT_K_DRY_RUN") == "1":
            return
        fs = query_hypr_true_fullscreen_fast()
        if fs is not None:
            self._set_fullscreen_state(fs)

    def _on_bar_destroy(self, *_args: Any) -> None:
        self._stop_hypr_event_listener()
        if hasattr(self, "music_pill"):
            self.music_pill.stop()
        if getattr(self, "_timer_id", 0):
            GLib.source_remove(self._timer_id)
            self._timer_id = 0

    def _stop_hypr_event_listener(self) -> None:
        if self._ev_watch_id:
            try:
                GLib.source_remove(self._ev_watch_id)
            except Exception:
                pass
            self._ev_watch_id = 0
        if self._ev_sock is not None:
            try:
                self._ev_sock.close()
            except Exception:
                pass
            self._ev_sock = None
        self._ev_buf = ""

    def _start_hypr_event_listener(self) -> bool:
        if self._ev_sock is not None:
            return True
        sock2 = _hypr_socket_path(".socket2.sock")
        if sock2 is None:
            return False
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.connect(str(sock2))
            s.setblocking(False)
            self._ev_sock = s
            self._ev_buf = ""
            self._ev_watch_id = GLib.io_add_watch(
                s.fileno(),
                GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR,
                self._on_hypr_socket_event,
            )
            return True
        except Exception:
            self._stop_hypr_event_listener()
            return False

    def _on_hypr_socket_event(self, _fd: int, cond: Any) -> bool:
        if self._ev_sock is None:
            return False
        try:
            data = self._ev_sock.recv(4096)
        except BlockingIOError:
            return True
        except Exception:
            self._stop_hypr_event_listener()
            return False

        if not data:
            self._stop_hypr_event_listener()
            return False

        self._ev_buf += data.decode("utf-8", errors="ignore")
        need_fs_sync = False
        need_tasks_sync = False
        while "\n" in self._ev_buf:
            line, self._ev_buf = self._ev_buf.split("\n", 1)
            ws_id = parse_hypr_ws_event(line)
            if ws_id is not None:
                self._highlight_ws(ws_id)
                self._trigger_workspace_wallpaper(ws_id)
                need_fs_sync = True
                need_tasks_sync = True
            elif parse_hypr_fullscreen_event(line) is not None or line.startswith(
                ("closewindow>>", "activewindow>>", "activewindowv2>>")
            ):
                need_fs_sync = True
                need_tasks_sync = True
            elif line.startswith(("openwindow>>", "movewindow>>", "movewindowv2>>", "windowtitle>>")):
                need_tasks_sync = True
        if need_fs_sync:
            self._sync_fullscreen_state()
        if need_tasks_sync:
            self._refresh_tasks()

        if cond & (GLib.IO_HUP | GLib.IO_ERR):
            self._stop_hypr_event_listener()
            return False
        return True

    def _read_cfg_mtime(self) -> int:
        try:
            return self.te.config_path.stat().st_mtime_ns
        except OSError:
            return 0

    def _apply_css(self) -> None:
        theme = self.te.get_active_theme()
        c = theme["colors"]
        g = theme.get("geometry", {})
        pr, pg, pb = c.get("panel_rgb", [14, 14, 18])
        br, bg_c, bb = c.get("bg_rgb", [8, 8, 10])
        ar, ag, ab = _hex_to_rgb(c.get("accent", "#ffffff"), (255, 255, 255))
        fg = c.get("fg", "#f4f4f5")
        muted = c.get("fg_muted", "#a1a1aa")
        accent = c.get("accent", "#ffffff")
        danger = c.get("danger", "#ef4444")
        rad = 10 if self.bar_style == "floating" else max(3, int(g.get("border_radius", 2)))
        pad_v = "5px" if self.bar_style == "floating" else "3px"
        if hasattr(self, "music_pill"):
            self.music_pill.set_accent((ar, ag, ab))
        fg_rgb = _hex_to_rgb(fg, (244, 244, 245))
        for ico_name in ("ico_ram", "ico_net", "ico_vol", "ico_bat", "ico_notif", "ico_menu", "ico_power"):
            ico = getattr(self, ico_name, None)
            if ico is not None:
                ico.set_theme_colors((ar, ag, ab), fg_rgb)

        css = f"""
        window.pk-bar-win {{
            background-color: transparent;
            background-image: none;
            border: none;
            box-shadow: none;
        }}
        .pk-bar-root {{
            background-color: transparent;
            background-image: none;
            font-family: "JetBrains Mono", "Fira Code", "Monospace", monospace;
            font-size: 11px;
            padding: {pad_v} 10px;
        }}
        .pk-bar-root.pk-bar-collapsed {{
            padding: 0px;
            min-height: 0px;
        }}
        .pk-ws-group, .pk-pill-group {{
            background-color: rgba({pr}, {pg}, {pb}, 0.72);
            border: 1px solid rgba({ar}, {ag}, {ab}, 0.24);
            border-radius: {rad}px;
            padding: 1px 4px;
        }}
        button.pk-ws-btn {{
            background-image: none;
            background-color: transparent;
            color: {muted};
            border: none;
            border-radius: {max(2, rad - 1)}px;
            padding: 2px 8px;
            min-height: 20px;
            min-width: 22px;
            font-size: 11px;
            font-weight: 600;
            box-shadow: none;
        }}
        button.pk-ws-btn:hover {{
            background-color: rgba({ar}, {ag}, {ab}, 0.14);
            color: {fg};
        }}
        button.pk-ws-active {{
            background-color: {accent};
            color: rgb({br}, {bg_c}, {bb});
            font-weight: bold;
        }}
        button.pk-ws-active:hover {{
            background-color: {accent};
            color: rgb({br}, {bg_c}, {bb});
        }}
        button.pk-bar-btn {{
            background-image: none;
            background-color: transparent;
            color: {fg};
            border: 1px solid transparent;
            border-radius: {max(2, rad - 1)}px;
            padding: 2px 8px;
            min-height: 22px;
            font-size: 10.5px;
            font-weight: 600;
            letter-spacing: 0.4px;
            box-shadow: none;
        }}
        button.pk-bar-btn:hover {{
            background-color: rgba({ar}, {ag}, {ab}, 0.14);
            border-color: rgba({ar}, {ag}, {ab}, 0.35);
            color: {accent};
        }}
        button.pk-bar-clock-btn {{
            background-image: none;
            background-color: rgba({pr}, {pg}, {pb}, 0.85);
            border: 1px solid rgba({ar}, {ag}, {ab}, 0.36);
            border-radius: {rad + 2}px;
            padding: 2px 14px;
            min-height: 24px;
            box-shadow: none;
        }}
        button.pk-bar-clock-btn:hover {{
            background-color: rgba({ar}, {ag}, {ab}, 0.14);
            border-color: {accent};
        }}
        .pk-bar-clock {{
            font-size: 11.5px;
            font-weight: bold;
            color: {fg};
            letter-spacing: 0.9px;
        }}
        .pk-bar-pill, .pk-bar-ram {{
            font-size: 10.5px;
            font-weight: 600;
            color: {fg};
            background-color: rgba({pr}, {pg}, {pb}, 0.72);
            border: 1px solid rgba({ar}, {ag}, {ab}, 0.22);
            border-radius: {rad}px;
            padding: 2px 7px;
            min-height: 24px;
        }}
        button.pk-bar-pill-btn {{
            background-image: none;
            background-color: rgba({pr}, {pg}, {pb}, 0.72);
            color: {fg};
            border: 1px solid rgba({ar}, {ag}, {ab}, 0.22);
            border-radius: {rad}px;
            padding: 2px 8px;
            min-height: 24px;
            font-size: 10.5px;
            font-weight: 600;
            box-shadow: none;
        }}
        button.pk-bar-icon-btn {{
            background-image: none;
            background-color: rgba({pr}, {pg}, {pb}, 0.72);
            color: {fg};
            border: 1px solid rgba({ar}, {ag}, {ab}, 0.22);
            border-radius: {rad}px;
            padding: 2px 4px;
            min-width: 26px;
            min-height: 24px;
            box-shadow: none;
        }}
        button.pk-bar-pill-btn:hover, button.pk-bar-icon-btn:hover {{
            background-color: rgba({ar}, {ag}, {ab}, 0.14);
            border-color: {accent};
            color: {accent};
        }}
        .pk-task-group {{
            background-color: transparent;
        }}
        button.pk-task-btn {{
            background-image: none;
            background-color: rgba({pr}, {pg}, {pb}, 0.62);
            color: {muted};
            border: 1px solid rgba({ar}, {ag}, {ab}, 0.16);
            border-radius: {rad}px;
            padding: 2px 8px;
            min-height: 22px;
            font-size: 10px;
            font-weight: 600;
            box-shadow: none;
        }}
        button.pk-task-btn:hover {{
            background-color: rgba({ar}, {ag}, {ab}, 0.12);
            border-color: rgba({ar}, {ag}, {ab}, 0.34);
            color: {fg};
        }}
        button.pk-task-active {{
            background-color: rgba({ar}, {ag}, {ab}, 0.18);
            border-color: {accent};
            color: {fg};
            font-weight: bold;
        }}
        button.pk-task-minimized {{
            background-color: rgba({pr}, {pg}, {pb}, 0.38);
            border-color: rgba({ar}, {ag}, {ab}, 0.10);
            color: {muted};
            font-style: italic;
        }}
        button.pk-bar-notif-unread {{
            border-color: {accent};
            background-color: rgba({ar}, {ag}, {ab}, 0.16);
            color: {accent};
        }}
        button.pk-bar-notif-dnd {{
            border-color: rgba({ar}, {ag}, {ab}, 0.16);
            color: {muted};
        }}
        button.pk-bar-pwr-btn {{
            background-image: none;
            background-color: rgba({pr}, {pg}, {pb}, 0.72);
            color: {fg};
            border: 1px solid rgba({ar}, {ag}, {ab}, 0.22);
            border-radius: {rad}px;
            padding: 2px 4px;
            min-height: 24px;
            min-width: 26px;
            box-shadow: none;
        }}
        button.pk-bar-pwr-btn:hover {{
            background-color: rgba(239, 68, 68, 0.22);
            border-color: {danger};
            color: {danger};
        }}
        """
        self._css_provider.load_from_data(css.encode("utf-8"))

    def _build_ui(self) -> None:
        self.root = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        self.root.get_style_context().add_class("pk-bar-root")
        self.add(self.root)

        # Conteneur 3 zones avec widget central géométriquement centré sur l'écran
        self.inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.inner.set_valign(Gtk.Align.CENTER)
        self.root.pack_start(self.inner, True, True, 0)

        pkctl_bin = str(PROJECT_ROOT / "pkctl")
        hud_py = str(PROJECT_ROOT / "overlay-os" / "hud" / "pk-hud.py")

        # ── ZONE GAUCHE : Bureaux [1..5] uniquement (barre épurée) ──────
        left_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        left_box.set_valign(Gtk.Align.CENTER)

        self._ws_group = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        self._ws_group.get_style_context().add_class("pk-ws-group")
        self._ws_group.set_valign(Gtk.Align.CENTER)
        self._ws_btns: dict[int, Gtk.Button] = {}
        self._ws_badge = Gtk.Label(label="")
        self._ws_badge.get_style_context().add_class("pk-accent")
        self._ws_badge.set_margin_start(4)
        self._ws_badge.set_margin_end(4)
        self._ws_layout_sig: tuple[str, tuple[int, ...]] = ("", ())
        self._active_ws: int = 1
        self._populated_ws: list[int] = [1]
        self._rebuild_ws_strip(1, [1])
        left_box.pack_start(self._ws_group, False, False, 0)

        self.inner.pack_start(left_box, False, False, 0)

        btn_3d = Gtk.Button(label="◈ 3D")
        btn_3d.get_style_context().add_class("pk-bar-pill-btn")
        btn_3d.set_valign(Gtk.Align.CENTER)
        btn_3d.set_tooltip_text("Mode 3D : Cerveau Virtuel · Map Réseau 3D")

        def _open_3d_menu(btn: Gtk.Button) -> None:
            menu = Gtk.Menu()
            menu.get_style_context().add_class("pk-bar-menu")
            mi_brain = Gtk.MenuItem(label="◈ Cerveau Virtuel 3D")
            mi_brain.connect("activate", lambda *_: subprocess.Popen([pkctl_bin, "spatial3d"]))
            mi_net = Gtk.MenuItem(label="◉ Map Réseau 3D")
            mi_net.connect("activate", lambda *_: subprocess.Popen([pkctl_bin, "netmap3d"]))
            menu.append(mi_brain)
            menu.append(mi_net)
            menu.show_all()
            is_bot = str(self._cfg.get("position") or "top") == "bottom"
            menu.popup_at_widget(
                btn,
                Gdk.Gravity.NORTH_WEST if is_bot else Gdk.Gravity.SOUTH_WEST,
                Gdk.Gravity.SOUTH_WEST if is_bot else Gdk.Gravity.NORTH_WEST,
                None,
            )

        btn_3d.connect("clicked", _open_3d_menu)
        left_box.pack_start(btn_3d, False, False, 0)

        # Mini gestionnaire des fenêtres du bureau actif (juste à gauche de l'horloge)
        self._tasks_sig: tuple[Any, ...] = ()
        self._tasks_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self._tasks_box.get_style_context().add_class("pk-task-group")
        self._tasks_box.set_valign(Gtk.Align.CENTER)
        left_box.pack_start(self._tasks_box, False, False, 4)
        if os.environ.get("PROJECT_K_DRY_RUN") != "1":
            GLib.idle_add(lambda: (self._refresh_tasks(), False)[1])

        # ── ZONE CENTRALE EXACTE : Horloge seule verrouillée au centre ──
        self.lbl_clock = Gtk.Label(label=format_centered_clock(), xalign=0.5)
        self.lbl_clock.set_justify(Gtk.Justification.CENTER)
        self.lbl_clock.get_style_context().add_class("pk-bar-clock")

        btn_clock = Gtk.Button()
        btn_clock.get_style_context().add_class("pk-bar-clock-btn")
        btn_clock.set_valign(Gtk.Align.CENTER)
        btn_clock.set_tooltip_text("Ouvrir Calendrier & Pomodoro")
        btn_clock.add(self.lbl_clock)
        btn_clock.connect("clicked", lambda *_: subprocess.Popen([pkctl_bin, "clock"]))
        self.inner.set_center_widget(btn_clock)

        # ── ZONE DROITE : Capsules vectorielles modernes (0 tofu) ───────
        _tc_init = self.te.get_active_theme()["colors"]
        _ac_init = _hex_to_rgb(_tc_init.get("accent", "#f4f4f5"), (244, 244, 245))
        _fg_init = _hex_to_rgb(_tc_init.get("fg", "#f4f4f5"), (244, 244, 245))

        right_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        right_box.set_valign(Gtk.Align.CENTER)

        # RAM : puce mémoire vectorielle + % compact
        ram_inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.ico_ram = BarVectorIcon("ram", _ac_init, _fg_init)
        self.lbl_ram = Gtk.Label(label="0%", xalign=0.5)
        ram_inner.pack_start(self.ico_ram, False, False, 0)
        ram_inner.pack_start(self.lbl_ram, False, False, 0)
        self.btn_ram = Gtk.Button()
        self.btn_ram.get_style_context().add_class("pk-bar-pill-btn")
        self.btn_ram.set_valign(Gtk.Align.CENTER)
        self.btn_ram.set_tooltip_text("RAM — Moniteur de performances (Super+Shift+P)")
        self.btn_ram.add(ram_inner)
        self.btn_ram.connect("clicked", lambda *_: subprocess.Popen([pkctl_bin, "perf"]))
        right_box.pack_start(self.btn_ram, False, False, 0)

        # Réseau : icône vectorielle Wi-Fi / LAN moderne seule + tooltip complet
        self.ico_net = BarVectorIcon("net", _ac_init, _fg_init)
        self.btn_wifi = Gtk.Button()
        self.btn_wifi.get_style_context().add_class("pk-bar-icon-btn")
        self.btn_wifi.set_valign(Gtk.Align.CENTER)
        self.btn_wifi.set_tooltip_text("Réseau — Wi-Fi / Bluetooth (Super+N)")
        self.btn_wifi.add(self.ico_net)
        self.btn_wifi.connect("clicked", lambda *_: subprocess.Popen([pkctl_bin, "net"]))
        right_box.pack_start(self.btn_wifi, False, False, 0)

        # Son : haut-parleur vectoriel + % + onde animée compacte intégrée
        vol_inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.ico_vol = BarVectorIcon("vol", _ac_init, _fg_init)
        self.lbl_vol = Gtk.Label(label="70%", xalign=0.5)
        self.music_pill = AudioSpectrumPill(accent_rgb=_ac_init)
        vol_inner.pack_start(self.ico_vol, False, False, 0)
        vol_inner.pack_start(self.lbl_vol, False, False, 0)
        vol_inner.pack_start(self.music_pill, False, False, 0)
        self.btn_vol = Gtk.Button()
        self.btn_vol.get_style_context().add_class("pk-bar-pill-btn")
        self.btn_vol.set_valign(Gtk.Align.CENTER)
        self.btn_vol.set_tooltip_text("Clic gauche : Panneau Audio | Clic droit : Muet | Molette : Volume +/-")
        self.btn_vol.add(vol_inner)
        self.btn_vol.connect("clicked", lambda *_: subprocess.Popen([pkctl_bin, "audio"]))
        self.btn_vol.connect(
            "button-press-event",
            lambda _w, ev: (toggle_mute(), self._refresh(force_full=True), True)[2] if getattr(ev, "button", 0) in (2, 3) else False,
        )
        right_box.pack_start(self.btn_vol, False, False, 0)

        # Batterie : petite batterie vectorielle moderne + éclair si charge/AC
        self.bat_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.bat_box.get_style_context().add_class("pk-bar-pill")
        self.bat_box.set_valign(Gtk.Align.CENTER)
        self.ico_bat = BarVectorIcon("bat", _ac_init, _fg_init)
        self.lbl_bat = Gtk.Label(label="", xalign=0.5)
        self.lbl_bat.set_no_show_all(True)
        self.lbl_bat.hide()
        self.bat_box.pack_start(self.ico_bat, False, False, 0)
        self.bat_box.pack_start(self.lbl_bat, False, False, 0)
        right_box.pack_start(self.bat_box, False, False, 0)

        self._notif_inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        self._notif_inner.set_halign(Gtk.Align.CENTER)
        self.ico_notif = BarVectorIcon("notif", _ac_init, _fg_init)
        self.lbl_notif = Gtk.Label(label="", xalign=0.5)
        self.lbl_notif.set_no_show_all(True)
        self.lbl_notif.hide()
        self._notif_inner.pack_start(self.ico_notif, False, False, 0)
        self._notif_inner.pack_start(self.lbl_notif, False, False, 0)
        self.btn_notif = Gtk.Button()
        self.btn_notif.get_style_context().add_class("pk-bar-icon-btn")
        self.btn_notif.set_valign(Gtk.Align.CENTER)
        self.btn_notif.set_tooltip_text("Clic gauche : Centre de notifications (Super+Shift+N) | Clic droit : Ne pas déranger")
        self.btn_notif.add(self._notif_inner)
        self.btn_notif.connect("clicked", lambda *_: subprocess.Popen([pkctl_bin, "notify", "--center"]))
        self.btn_notif.connect(
            "button-press-event",
            lambda _w, ev: (toggle_dnd(), self._refresh(force_full=True), True)[2] if getattr(ev, "button", 0) == 3 else False,
        )
        right_box.pack_start(self.btn_notif, False, False, 0)

        self.ico_menu = BarVectorIcon("menu", _ac_init, _fg_init)
        self.btn_settings = Gtk.Button()
        self.btn_settings.add(self.ico_menu)
        self.btn_settings.get_style_context().add_class("pk-bar-icon-btn")
        self.btn_settings.set_valign(Gtk.Align.CENTER)
        self.btn_settings.set_tooltip_text("Paramètres OS (Super+S)")
        self.btn_settings.connect("clicked", lambda *_: subprocess.Popen([pkctl_bin, "settings"]))
        right_box.pack_start(self.btn_settings, False, False, 0)

        self.ico_power = BarVectorIcon("power", _ac_init, _fg_init)
        self.btn_power = Gtk.Button()
        self.btn_power.add(self.ico_power)
        self.btn_power.get_style_context().add_class("pk-bar-pwr-btn")
        self.btn_power.set_valign(Gtk.Align.CENTER)
        self.btn_power.set_tooltip_text("Alimentation (Veille / Redémarrer / Éteindre)")
        self.btn_power.connect("clicked", lambda *_: subprocess.Popen([pkctl_bin, "power"]))
        right_box.pack_start(self.btn_power, False, False, 0)

        self.inner.pack_end(right_box, False, False, 0)

    def _on_draw(self, widget: Gtk.Widget, cr: cairo.Context) -> bool:
        t = self.te.get_active_theme()
        r, g, b = t["colors"]["bg_rgb"]
        ar, ag, ab = _hex_to_rgb(t["colors"].get("accent", "#ffffff"))
        w = float(widget.get_allocated_width())
        h = float(widget.get_allocated_height())
        cr.save()
        cr.set_operator(cairo.OPERATOR_SOURCE)
        if self.expanded:
            if self.bar_style == "floating":
                cr.set_source_rgba(0.0, 0.0, 0.0, 0.0)
                cr.paint()
            else:
                cr.set_source_rgba(r / 255.0, g / 255.0, b / 255.0, 0.88)
                cr.paint()
                cr.set_operator(cairo.OPERATOR_OVER)
                cr.set_source_rgba(ar / 255.0, ag / 255.0, ab / 255.0, 0.30)
                cr.set_line_width(1.0)
                y_line = 0.5 if self.bar_pos == "bottom" else (h - 0.5)
                cr.move_to(0.0, y_line)
                cr.line_to(w, y_line)
                cr.stroke()
        else:
            cr.set_source_rgba(0.0, 0.0, 0.0, 0.0)
            cr.paint()
            cr.restore()
            return True
        cr.restore()
        return False

    def _expand_now(self) -> None:
        if self._collapse_timer:
            GLib.source_remove(self._collapse_timer)
            self._collapse_timer = 0
        if self.expanded:
            return
        self.expanded = True
        self.root.get_style_context().remove_class("pk-bar-collapsed")
        self.root.set_size_request(-1, -1)
        self.inner.show_all()
        if GtkLayerShell is not None:
            self.set_size_request(-1, self.EXPANDED_H)
            self.resize(max(1, self.get_allocated_width()), self.EXPANDED_H)
        else:
            self.set_size_request(self.bar_width, self.EXPANDED_H)
            self.resize(self.bar_width, self.EXPANDED_H)
        self._refresh(force_full=True)
        self.queue_draw()

    def _collapse_now(self) -> None:
        if not self._should_autohide():
            self._expand_now()
            return
        if self._collapse_timer:
            GLib.source_remove(self._collapse_timer)
            self._collapse_timer = 0
        self.expanded = False
        self.inner.hide()
        self.root.get_style_context().add_class("pk-bar-collapsed")
        self.root.set_size_request(-1, 1)
        if GtkLayerShell is not None:
            self.set_size_request(-1, self.COLLAPSED_H)
            self.resize(max(1, self.get_allocated_width()), self.COLLAPSED_H)
        else:
            self.set_size_request(self.bar_width, self.COLLAPSED_H)
            self.resize(self.bar_width, self.COLLAPSED_H)
        self.queue_draw()

    def _on_enter(self, *_args: Any) -> bool:
        self._expand_now()
        return False

    def _on_leave_timeout(self) -> bool:
        self._collapse_timer = 0
        if self._should_autohide():
            self._collapse_now()
        return False

    def _on_leave(self, _w: Gtk.Widget, _ev: Gdk.EventCrossing) -> bool:
        if _ev is not None and getattr(_ev, "detail", None) == Gdk.NotifyType.INFERIOR:
            return False
        if self._should_autohide():
            if self._collapse_timer:
                GLib.source_remove(self._collapse_timer)
            self._collapse_timer = GLib.timeout_add(450, self._on_leave_timeout)
        return False

    def _on_scroll(self, _w: Gtk.Widget, ev: Gdk.EventScroll) -> bool:
        if ev.direction == Gdk.ScrollDirection.UP:
            set_volume(5, relative=True)
            self._refresh(force_full=True)
        elif ev.direction == Gdk.ScrollDirection.DOWN:
            set_volume(-5, relative=True)
            self._refresh(force_full=True)
        return True

    def _on_task_clicked(self, task: dict[str, Any]) -> None:
        addr = str(task.get("address") or "")
        if not addr:
            return
        if task.get("active"):
            hw_py = PROJECT_ROOT / "overlay-os" / "scripts" / "pk-hw.py"
            if hw_py.is_file():
                subprocess.Popen([sys.executable, str(hw_py), "minimize"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        ws = max(1, int(getattr(self, "_active_ws", 1) or 1))
        if task.get("minimized"):
            if not _hypr_dispatch_fast(f"dispatch movetoworkspace {ws},address:{addr}"):
                _hypr_dispatch_fast(f'dispatch hl.dsp.window.move({{ workspace = {ws}, window = "address:{addr}" }})')
        if not _hypr_dispatch_fast(f"dispatch focuswindow address:{addr}"):
            _hypr_dispatch_fast(f'dispatch hl.dsp.focus({{ window = "address:{addr}" }})')
        _hypr_dispatch_fast(f"dispatch alterzorder top,address:{addr}")
        GLib.timeout_add(30, lambda: (self._refresh_tasks(), False)[1])

    def _refresh_tasks(self) -> None:
        if not hasattr(self, "_tasks_box"):
            return
        if os.environ.get("PROJECT_K_DRY_RUN") == "1" or _hypr_socket_path(".socket.sock") is None:
            return
        ws_obj = _hypr_query_json_fast("j/activeworkspace")
        active_ws = int(ws_obj.get("id", self._active_ws) or self._active_ws) if isinstance(ws_obj, dict) else self._active_ws
        act_obj = _hypr_query_json_fast("j/activewindow")
        active_addr = str(act_obj.get("address") or "") if isinstance(act_obj, dict) else ""
        clients = _hypr_query_json_fast("j/clients")
        if not isinstance(clients, list):
            return
        tasks = filter_workspace_tasks(clients, active_ws, _read_minimized_origins(), active_addr)[:5]
        sig = tuple((t["address"], t["label"], t["minimized"], t["active"]) for t in tasks)
        if sig == self._tasks_sig:
            return
        self._tasks_sig = sig
        for ch in self._tasks_box.get_children():
            self._tasks_box.remove(ch)
        for t in tasks:
            short = t["label"][:13] + ("…" if len(t["label"]) > 13 else "")
            prefix = "⌄ " if t["minimized"] else ("▸ " if t["active"] else "")
            b = Gtk.Button(label=f"{prefix}{short}")
            ctx = b.get_style_context()
            ctx.add_class("pk-task-btn")
            if t["active"]:
                ctx.add_class("pk-task-active")
            elif t["minimized"]:
                ctx.add_class("pk-task-minimized")
            b.set_can_focus(False)
            b.set_tooltip_text(
                f"{t['label']} — cliquer pour {'restaurer' if t['minimized'] else ('minimiser' if t['active'] else 'afficher')}"
            )
            b.connect("clicked", lambda *_a, item=t: self._on_task_clicked(item))
            self._tasks_box.pack_start(b, False, False, 0)
        self._tasks_box.show_all()

    def _switch_ws(self, ws: int) -> None:
        if not _hypr_dispatch_fast(f"dispatch workspace {ws}") and shutil.which("hyprctl"):
            subprocess.Popen(
                [
                    "sh",
                    "-c",
                    f"hyprctl dispatch workspace {ws} >/dev/null 2>&1 || hyprctl dispatch 'hl.dsp.focus({{ workspace = {ws} }})' >/dev/null 2>&1",
                ]
            )
        self._highlight_ws(ws)

    def _move_win_to_ws(self, ws: int) -> None:
        if not _hypr_dispatch_fast(f"dispatch movetoworkspace {ws}") and shutil.which("hyprctl"):
            subprocess.Popen(
                [
                    "sh",
                    "-c",
                    f"hyprctl dispatch movetoworkspace {ws} >/dev/null 2>&1 || hyprctl dispatch 'hl.dsp.window.move({{ workspace = {ws} }})' >/dev/null 2>&1",
                ]
            )
        self._highlight_ws(ws)

    def _rebuild_ws_strip(self, active_ws: int, populated_ws: list[int]) -> None:
        mode, ids = compute_workspace_strip_spec(active_ws, populated_ws)
        sig = (mode, tuple(ids))
        if sig == self._ws_layout_sig:
            self._highlight_ws_only(active_ws, mode)
            return
        self._ws_layout_sig = sig
        for ch in self._ws_group.get_children():
            self._ws_group.remove(ch)
        self._ws_btns.clear()

        if mode == "compact_dots":
            self._ws_badge.set_text(f"WS {active_ws:02d}")
            self._ws_group.pack_start(self._ws_badge, False, False, 0)
            for ws in ids:
                lbl = "●" if ws == active_ws else "▪"
                bw = Gtk.Button(label=lbl)
                bw.get_style_context().add_class("pk-ws-btn")
                if ws == active_ws:
                    bw.get_style_context().add_class("pk-ws-active")
                bw.set_valign(Gtk.Align.CENTER)
                bw.set_tooltip_text(f"Bureau {ws} (clic droit : envoyer fenêtre)")
                bw.connect("clicked", lambda *_, n=ws: self._switch_ws(n))
                bw.connect(
                    "button-press-event",
                    lambda _w, ev, n=ws: (self._move_win_to_ws(n), True)[1] if getattr(ev, "button", 0) == 3 else False,
                )
                self._ws_btns[ws] = bw
                self._ws_group.pack_start(bw, False, False, 0)
        else:
            for ws in ids:
                bw = Gtk.Button(label=str(ws))
                bw.get_style_context().add_class("pk-ws-btn")
                if ws == active_ws:
                    bw.get_style_context().add_class("pk-ws-active")
                bw.set_valign(Gtk.Align.CENTER)
                bw.set_tooltip_text(f"Clic gauche : Bureau {ws} | Clic droit : Envoyer la fenêtre sur Bureau {ws}")
                bw.connect("clicked", lambda *_, n=ws: self._switch_ws(n))
                bw.connect(
                    "button-press-event",
                    lambda _w, ev, n=ws: (self._move_win_to_ws(n), True)[1] if getattr(ev, "button", 0) == 3 else False,
                )
                self._ws_btns[ws] = bw
                self._ws_group.pack_start(bw, False, False, 0)
        self._ws_group.show_all()

    def _highlight_ws_only(self, active_ws: int, mode: str) -> None:
        if mode == "compact_dots":
            self._ws_badge.set_text(f"WS {active_ws:02d}")
        for ws, b in self._ws_btns.items():
            ctx = b.get_style_context()
            if mode == "compact_dots":
                b.set_label("●" if ws == active_ws else "▪")
            if ws == active_ws:
                ctx.add_class("pk-ws-active")
            else:
                ctx.remove_class("pk-ws-active")

    def _highlight_ws(self, active_ws: int, populated_ws: Optional[list[int]] = None) -> None:
        self._active_ws = max(1, int(active_ws or 1))
        if populated_ws is not None:
            self._populated_ws = sorted({w for w in populated_ws if w > 0} | {1, self._active_ws})
        elif self._active_ws not in self._populated_ws:
            self._populated_ws = sorted(set(self._populated_ws) | {self._active_ws})
        self._rebuild_ws_strip(self._active_ws, self._populated_ws)

    def _trigger_workspace_wallpaper(self, ws_id: int) -> None:
        if os.environ.get("PROJECT_K_DRY_RUN") == "1" or ws_id == self._last_wall_ws:
            return
        wcfg_p = Path.home() / ".config" / "project_k" / "wallpaper.json"
        try:
            if not wcfg_p.is_file():
                return
            raw = json.loads(wcfg_p.read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or not raw.get("per_workspace"):
                return
        except Exception:
            return
        self._last_wall_ws = ws_id
        # Marque atomiquement le bureau souhaité pour ignorer tout changement obsolète lors d'un switch rapide
        try:
            cache_dir = Path.home() / ".cache" / "project_k"
            cache_dir.mkdir(parents=True, exist_ok=True)
            desired_p = cache_dir / "desired_ws_wall"
            tmp_p = cache_dir / "desired_ws_wall.tmp"
            tmp_p.write_text(str(int(ws_id)), encoding="utf-8")
            os.replace(tmp_p, desired_p)
        except OSError:
            pass
        # Voie ultra-rapide (< 0.2 ms, zéro fork) vers le démon natif `pk-walld` si actif
        act_lib = str(raw.get("active_library") or "").strip()
        libs = raw.get("libraries") if isinstance(raw.get("libraries"), dict) else {}
        lib_list = libs.get(act_lib) if act_lib else None
        if isinstance(lib_list, list) and lib_list:
            cand_raw = str(lib_list[(max(1, int(ws_id)) - 1) % len(lib_list)] or "").strip()
            if cand_raw:
                xdg_r = os.environ.get("XDG_RUNTIME_DIR", "").strip()
                wall_sock = (Path(xdg_r) / "project_k" / "wall.sock") if xdg_r else (Path(f"/tmp/project_k_{os.getuid()}") / "project_k" / "wall.sock")
                if wall_sock.exists():
                    target_p = Path(os.path.expanduser(cand_raw))
                    if target_p.is_file():
                        try:
                            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as ws_cli:
                                ws_cli.settimeout(0.15)
                                ws_cli.connect(str(wall_sock))
                                ws_cli.sendall(f"SET {target_p}\n".encode("utf-8"))
                                if ws_cli.recv(64).strip().upper() == b"OK":
                                    return
                        except OSError:
                            pass
        wall_py = PROJECT_ROOT / "overlay-os" / "wallpaper" / "pk-wall.py"
        if wall_py.is_file():
            subprocess.Popen(
                [sys.executable, str(wall_py), "--workspace", str(int(ws_id))],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )

    def _check_theme_watch(self) -> None:
        cur_mtime = self._read_cfg_mtime()
        if cur_mtime and cur_mtime != self._cfg_mtime_ns:
            self._cfg_mtime_ns = cur_mtime
            self._apply_css()
            self.queue_draw()

    def _refresh(self, force_full: bool = False) -> None:
        # 1. Horloge (0 fork, < 0.05 ms) + détection changement de thème
        self.lbl_clock.set_text(format_centered_clock())
        self._check_theme_watch()

        # 2. Bureau actif via écoute Socket 2 (< 1 ms) + repli Socket 1
        if self._ev_sock is None:
            self._start_hypr_event_listener()
        if force_full or self._ev_sock is None or self._tick_idx % 2 == 0:
            ws_fast = query_hypr_active_ws_fast()
            ws_all = query_hypr_workspaces_fast()
            if ws_fast is not None:
                self._highlight_ws(ws_fast, ws_all)
            elif ws_all is not None:
                self._highlight_ws(self._active_ws, ws_all)

        # 2b. État notifications & NPD via socket UNIX (< 0.05 ms, zéro fork, icône cloche vectorielle)
        if force_full or (self._tick_idx % 2 == 0):
            nst = query_notify_status_fast()
            nctx = self.btn_notif.get_style_context()
            if nst is not None and nst.get("dnd"):
                self.ico_notif.set_state(value=0, muted=True)
                self.lbl_notif.hide()
                self._notif_inner.set_spacing(0)
                self.btn_notif.set_tooltip_text("Ne pas déranger ACTIF — Clic : Centre | Clic droit : Désactiver")
                nctx.add_class("pk-bar-notif-dnd")
                nctx.remove_class("pk-bar-notif-unread")
            elif nst is not None and int(nst.get("unread_count") or 0) > 0:
                cnt_u = int(nst["unread_count"])
                self.ico_notif.set_state(value=cnt_u, muted=False)
                self.lbl_notif.set_text(str(cnt_u))
                self.lbl_notif.show()
                self._notif_inner.set_spacing(4)
                self.btn_notif.set_tooltip_text(f"{cnt_u} notification(s) non lue(s) — Clic : Centre | Clic droit : NPD")
                nctx.add_class("pk-bar-notif-unread")
                nctx.remove_class("pk-bar-notif-dnd")
            else:
                self.ico_notif.set_state(value=0, muted=False)
                self.lbl_notif.hide()
                self._notif_inner.set_spacing(0)
                self.btn_notif.set_tooltip_text("Clic gauche : Centre de notifications (Super+Shift+N) | Clic droit : Ne pas déranger")
                nctx.remove_class("pk-bar-notif-unread")
                nctx.remove_class("pk-bar-notif-dnd")

        # 3. Lectures /proc & /sys légères toutes les 3 s (icônes vectorielles modernes)
        if force_full or (self._tick_idx % 3 == 0):
            ram_pct = get_ram_percent()
            self.lbl_ram.set_text(f"{ram_pct}%")
            self.ico_ram.set_state(value=ram_pct)
            self.btn_ram.set_tooltip_text(f"RAM {ram_pct}% — Moniteur de performances (Super+Shift+P)")

            bat = get_battery()
            b_present = bool(bat.get("present"))
            b_pct = int(bat.get("percent", 100) or 100)
            b_stat = str(bat.get("status") or "AC")
            b_charging = (not b_present) or b_stat.lower() in ("charging", "full", "ac", "not charging")
            self.ico_bat.set_state(value=b_pct, charging=b_charging)
            if b_present and b_stat.lower() == "discharging":
                self.lbl_bat.set_text(f"{b_pct}%")
                self.lbl_bat.show()
                self.bat_box.set_tooltip_text(f"Batterie {b_pct}% ({b_stat})")
            else:
                self.lbl_bat.hide()
                tip_b = f"Secteur (AC · {b_pct}%)" if b_present else "Secteur (AC)"
                self.bat_box.set_tooltip_text(tip_b)

        # 4. Commandes externes (Wi-Fi / Volume) toutes les 4 s sans empilement de threads
        if (force_full or (self._tick_idx % 4 == 0)) and not self._bg_busy:
            self._bg_busy = True

            def _bg() -> None:
                try:
                    wf = get_wifi_state()
                    vol = get_volume()
                    m_info = {"playing": False, "title": "", "art_url": "", "player": ""}
                    m_art = None
                    if self.show_music_viz and os.environ.get("PROJECT_K_DRY_RUN") != "1":
                        m_info = _query_active_media()
                        if m_info.get("playing") and m_info.get("art_url"):
                            m_art = _load_art_pixbuf(str(m_info["art_url"]), self._art_cache, size=14)

                    def _apply() -> bool:
                        wf_lbl = str(wf.get("label") or "OFF")
                        if not wf.get("enabled"):
                            n_mode = "off"
                        elif "lan" in wf_lbl.lower():
                            n_mode = "lan"
                        else:
                            n_mode = "wifi"
                        self.ico_net.set_state(mode=n_mode)
                        self.btn_wifi.set_tooltip_text(f"Réseau : {wf_lbl} — Wi-Fi / Bluetooth (Super+N)")

                        v_muted = bool(vol.get("muted"))
                        v_pct = int(vol.get("percent", 70) or 0)
                        self.ico_vol.set_state(value=v_pct, muted=v_muted)
                        self.lbl_vol.set_text("MUET" if v_muted else f"{v_pct}%")

                        is_playing = bool(m_info.get("playing"))
                        m_title = str(m_info.get("title") or "")
                        if is_playing and m_title:
                            self.btn_vol.set_tooltip_text(f"♪ {m_title} — Clic : Audio | Clic droit : Muet | Molette : Volume")
                        else:
                            self.btn_vol.set_tooltip_text("Clic gauche : Panneau Audio | Clic droit : Muet | Molette : Volume +/-")
                        if hasattr(self, "music_pill"):
                            self.music_pill.update_state(
                                is_playing,
                                m_title,
                                enabled=self.show_music_viz,
                                art_pixbuf=m_art,
                                player=str(m_info.get("player") or ""),
                            )
                        self._bg_busy = False
                        return False

                    GLib.idle_add(_apply)
                except Exception:
                    self._bg_busy = False

            threading.Thread(target=_bg, daemon=True).start()

    def _on_tick(self) -> bool:
        self._tick_idx += 1
        if self._ev_sock is None:
            self._start_hypr_event_listener()
        if self._tick_idx % 2 == 0:
            self._sync_fullscreen_state()
        if self.expanded:
            self._refresh(force_full=False)
        return True


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Project_K — Barre supérieure centrée")
    parser.add_argument("--self-test", "--check", dest="self_test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        assert get_ram_percent() >= 0
        assert "·" in format_centered_clock()
        print("PK-BAR SELF-TEST OK")
        return 0
    win = RetractableTopBar(standalone=True)
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
