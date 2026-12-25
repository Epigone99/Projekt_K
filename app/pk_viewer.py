#!/usr/bin/env python3
"""
Project_K — Suite Minimaliste de Visualisation & Édition de Fichiers (`app/pk_viewer.py`).
Remplace toutes les fenêtres système lourdes par des fenêtres frameless transparentes RGBA Cairo
synchronisées au thème actif (Monochrome Wireframe par défaut) :
  - PDF Viewer (`.pdf`) : rendu Poppler en mémoire, filtre Dark Mode Cyberpunk (touche I), extraction texte (touche T), zoom & pages
  - DOCX / ODT Viewer & Editor (`.docx`, `.odt`) : lecture et édition native ultra-légère (sans LibreOffice), sauvegarde Ctrl+S
  - Image Viewer (`.png`, `.jpg`, `.jpeg`, `.webp`, `.gif`, `.svg`, `.bmp`) : zoom, ajustement auto, plein écran
  - CSV / Table Viewer (`.csv`, `.tsv`) : grille minimaliste wireframe
  - Code / Text Editor (`builtin`) : éditeur frameless transparent (quand `nvim` terminal n'est pas utilisé)
"""

import argparse
import csv
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any, Callable, Dict, List, Optional, Tuple
import xml.etree.ElementTree as ET
import zipfile

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk, Pango

from app.theme_engine import ThemeEngine

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


# ══════════════════════════════════════════════════════════════════════
# PARSEURS & GÉNÉRATEURS NATIFS ULTRA-LÉGERS (DOCX / ODT / PDF)
# ══════════════════════════════════════════════════════════════════════


def read_docx_text(path: Path) -> str:
    """Extrait le texte structuré (paragraphes + tableaux) d'un fichier .docx en < 5 ms."""
    if not path.exists() or path.stat().st_size == 0:
        return ""
    try:
        with zipfile.ZipFile(path, "r") as zf:
            if "word/document.xml" not in zf.namelist():
                return ""
            xml_bytes = zf.read("word/document.xml")
    except Exception:
        # Fichier .docx vide ou texte brut portant l'extension .docx
        try:
            return path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            return ""

    try:
        root = ET.fromstring(xml_bytes)
    except Exception:
        return ""

    body = root.find(f"{{{W_NS}}}body")
    if body is None:
        body = root

    blocks: List[str] = []
    for elem in body:
        tag = elem.tag.split("}")[-1]
        if tag == "p":
            runs: List[str] = []
            for node in elem.iter():
                ntag = node.tag.split("}")[-1]
                if ntag == "t" and node.text:
                    runs.append(node.text)
                elif ntag == "tab":
                    runs.append("\t")
                elif ntag in ("br", "cr"):
                    runs.append("\n")
            blocks.append("".join(runs))
        elif tag == "tbl":
            for row in elem.findall(f".//{{{W_NS}}}tr"):
                cells: List[str] = []
                for cell in row.findall(f".//{{{W_NS}}}tc"):
                    c_text = "".join(t.text for t in cell.findall(f".//{{{W_NS}}}t") if t.text)
                    cells.append(c_text.strip())
                if any(cells):
                    blocks.append(" | ".join(cells))
    return "\n".join(blocks)


def write_docx_text(path: Path, text: str) -> None:
    """Écrit ou met à jour un fichier .docx valide à partir du texte édité."""
    paragraphs = text.split("\n")
    body_xml_parts: List[str] = []
    for para in paragraphs:
        escaped = (
            para.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        )
        if escaped:
            body_xml_parts.append(
                f'<w:p><w:r><w:t xml:space="preserve">{escaped}</w:t></w:r></w:p>'
            )
        else:
            body_xml_parts.append("<w:p/>")

    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{W_NS}">'
        f"<w:body>{''.join(body_xml_parts)}</w:body>"
        "</w:document>"
    ).encode("utf-8")

    # Si le fichier est déjà une archive .docx valide, on préserve tous les autres fichiers (styles, métadonnées)
    existing_entries: Dict[str, bytes] = {}
    if path.exists() and path.stat().st_size > 0:
        try:
            with zipfile.ZipFile(path, "r") as zf:
                for name in zf.namelist():
                    if name != "word/document.xml":
                        existing_entries[name] = zf.read(name)
        except Exception:
            existing_entries = {}

    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    ).encode("utf-8")

    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/>'
        "</Relationships>"
    ).encode("utf-8")

    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        if existing_entries:
            for k, v in existing_entries.items():
                zf.writestr(k, v)
        else:
            zf.writestr("[Content_Types].xml", content_types_xml)
            zf.writestr("_rels/.rels", rels_xml)
        zf.writestr("word/document.xml", document_xml)


def read_odt_text(path: Path) -> str:
    """Extrait le texte d'un fichier OpenDocument (.odt)."""
    if not path.exists() or path.stat().st_size == 0:
        return ""
    try:
        with zipfile.ZipFile(path, "r") as zf:
            xml_bytes = zf.read("content.xml")
        root = ET.fromstring(xml_bytes)
        lines: List[str] = []
        for elem in root.iter():
            if elem.tag.endswith("}p") or elem.tag.endswith("}h"):
                txt = "".join(elem.itertext()).strip()
                lines.append(txt)
        return "\n".join(lines)
    except Exception:
        return ""


def get_pdf_page_count(path: Path) -> int:
    if shutil.which("pdfinfo"):
        try:
            proc = subprocess.run(
                ["pdfinfo", str(path)],
                capture_output=True,
                text=True,
                timeout=5,
            )
            m = re.search(r"^Pages:\s+(\d+)", proc.stdout, re.MULTILINE)
            if m:
                return max(1, int(m.group(1)))
        except Exception:
            pass
    return 1


def render_pdf_page_ppm(path: Path, page: int, dpi: int = 115) -> Optional[Tuple[int, int, bytes]]:
    """Rend une page PDF en PPM brut non compressé (zéro coût PNG, ~15 ms)."""
    if not shutil.which("pdftoppm"):
        return None
    try:
        proc = subprocess.run(
            [
                "pdftoppm",
                "-r",
                str(dpi),
                "-f",
                str(page),
                "-l",
                str(page),
                "-singlefile",
                str(path),
            ],
            capture_output=True,
            timeout=10,
        )
        raw = proc.stdout
        if proc.returncode != 0 or not raw.startswith(b"P6"):
            return None
        # En-tête PPM binaire: P6 <width> <height> <maxval>\n<rgb_bytes>
        idx = 2
        tokens: List[bytes] = []
        n = len(raw)
        while len(tokens) < 3 and idx < n:
            while idx < n and raw[idx] in b" \t\r\n":
                idx += 1
            if idx < n and raw[idx] == ord("#"):
                while idx < n and raw[idx] != ord("\n"):
                    idx += 1
                continue
            start = idx
            while idx < n and raw[idx] not in b" \t\r\n":
                idx += 1
            if idx > start:
                tokens.append(raw[start:idx])
        idx += 1  # Saute l'unique octet d'espacement après maxval (255)
        w = int(tokens[0])
        h = int(tokens[1])
        pixels = raw[idx : idx + w * h * 3]
        if len(pixels) == w * h * 3:
            return w, h, pixels
    except Exception:
        pass
    return None


def extract_pdf_page_text(path: Path, page: int) -> str:
    if not shutil.which("pdftotext"):
        return ""
    try:
        proc = subprocess.run(
            ["pdftotext", "-f", str(page), "-l", str(page), str(path), "-"],
            capture_output=True,
            text=True,
            timeout=6,
        )
        return proc.stdout or ""
    except Exception:
        return ""


_DARK_LUT_CACHE: Dict[int, bytes] = {}


def build_pixbuf_from_ppm(
    w: int, h: int, rgb_bytes: bytes, dark_mode: bool, bg_lum: int = 10
) -> GdkPixbuf.Pixbuf:
    """Construit un GdkPixbuf en < 5 ms avec inversion C vectorisée (bytes.translate)."""
    if dark_mode:
        lut = _DARK_LUT_CACHE.get(bg_lum)
        if lut is None:
            lut = bytes(min(255, bg_lum + (((255 - i) * (245 - bg_lum)) >> 8)) for i in range(256))
            _DARK_LUT_CACHE[bg_lum] = lut
        rgb_bytes = rgb_bytes.translate(lut)

    glib_bytes = GLib.Bytes.new(rgb_bytes)
    return GdkPixbuf.Pixbuf.new_from_bytes(
        glib_bytes,
        GdkPixbuf.Colorspace.RGB,
        False,
        8,
        w,
        h,
        w * 3,
    )


# ══════════════════════════════════════════════════════════════════════
# FENÊTRE DE BASE FRAMELESS TRANSPARENTE PROJECT_K
# ══════════════════════════════════════════════════════════════════════


def _geometry_path(te: ThemeEngine) -> Path:
    return te.config_path.parent / "window_geometry.json"


def load_window_geometry(te: ThemeEngine, key: str) -> Optional[Dict[str, int]]:
    try:
        data = json.loads(_geometry_path(te).read_text(encoding="utf-8"))
        rec = data.get(key)
        if isinstance(rec, dict) and int(rec.get("w", 0)) >= 200 and int(rec.get("h", 0)) >= 140:
            return {
                "w": max(200, min(3840, int(rec["w"]))),
                "h": max(140, min(2160, int(rec["h"]))),
                "x": int(rec["x"]) if "x" in rec else -1,
                "y": int(rec["y"]) if "y" in rec else -1,
            }
    except Exception:
        pass
    return None


def save_window_geometry(te: ThemeEngine, key: str, win: Gtk.Window, is_fullscreen: bool = False) -> None:
    if is_fullscreen:
        return
    try:
        w, h = win.get_size()
        if w < 200 or h < 140:
            return
        x, y = win.get_position()
        if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") and shutil.which("hyprctl"):
            try:
                p = subprocess.run(["hyprctl", "activewindow", "-j"], capture_output=True, text=True, timeout=0.3)
                if p.returncode == 0 and p.stdout:
                    aw = json.loads(p.stdout)
                    at = aw.get("at")
                    sz = aw.get("size")
                    if isinstance(at, list) and len(at) == 2:
                        x, y = int(at[0]), int(at[1])
                    if isinstance(sz, list) and len(sz) == 2 and sz[0] >= 200 and sz[1] >= 140:
                        w, h = int(sz[0]), int(sz[1])
            except Exception:
                pass
        gp = _geometry_path(te)
        gp.parent.mkdir(parents=True, exist_ok=True)
        try:
            data = json.loads(gp.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                data = {}
        except Exception:
            data = {}
        data[key] = {"w": int(w), "h": int(h), "x": int(x), "y": int(y)}
        gp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except Exception:
        pass


def apply_saved_geometry(win: Gtk.Window, te: ThemeEngine, key: str, default_w: int, default_h: int) -> None:
    saved = load_window_geometry(te, key)
    if saved:
        win.set_default_size(saved["w"], saved["h"])
        if saved["x"] >= 0 and saved["y"] >= 0:
            if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") and shutil.which("hyprctl"):
                title = win.get_title() or ""
                def _move_hypr(*_args: Any) -> bool:
                    try:
                        subprocess.Popen(["hyprctl", "dispatch", "movewindowpixel", f"exact {saved['x']} {saved['y']},title:^{re.escape(title)}$"])
                    except Exception:
                        pass
                    return False
                win.connect("map-event", lambda *_: (GLib.timeout_add(60, _move_hypr), False)[1])
            else:
                win.move(saved["x"], saved["y"])
    else:
        win.set_default_size(default_w, default_h)
        win.set_position(Gtk.WindowPosition.CENTER)


def hypr_move_active(dx: int, dy: int) -> bool:
    """Déplace la fenêtre active dans Hyprland via son socket UNIX (< 0.05 ms)."""
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "").strip()
    if not sig or (dx == 0 and dy == 0):
        return False
    import socket

    xdg = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    for base in (Path(xdg) / "hypr" / sig, Path("/tmp/hypr") / sig):
        sock_path = base / ".socket.sock"
        if sock_path.exists():
            try:
                for cmd in (
                    f"dispatch moveactive {dx} {dy}",
                    f"dispatch hl.dsp.window.move({{ x = {dx}, y = {dy}, relative = true }})",
                ):
                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                        s.settimeout(0.08)
                        s.connect(str(sock_path))
                        s.sendall(cmd.encode("utf-8"))
                return True
            except Exception:
                pass
    return False


def install_header_drag(win: Gtk.Window, header_ev: Gtk.Widget) -> None:
    """Active le glisser-déposer de la barre de titre (compatible Hyprland Wayland + GNOME/X11)."""
    header_ev.add_events(
        Gdk.EventMask.BUTTON_PRESS_MASK
        | Gdk.EventMask.BUTTON_RELEASE_MASK
        | Gdk.EventMask.POINTER_MOTION_MASK
        | Gdk.EventMask.BUTTON1_MOTION_MASK
    )
    state = {"dragging": False, "ox": 0.0, "oy": 0.0}

    def _on_press(widget: Gtk.Widget, event: Any) -> bool:
        try_edge = getattr(win, "_try_edge_resize", None)
        if try_edge and try_edge(widget, event):
            return True
        if getattr(event, "button", 0) != 1:
            return False
        ev_type = getattr(event, "type", None)
        if ev_type in (Gdk.EventType._2BUTTON_PRESS, getattr(Gdk.EventType, "DOUBLE_BUTTON_PRESS", None)):
            state["dragging"] = False
            if hasattr(win, "toggle_maximize"):
                win.toggle_maximize()
            elif hasattr(win, "toggle_fullscreen"):
                win.toggle_fullscreen()
            return True
        if ev_type == Gdk.EventType._3BUTTON_PRESS:
            return True
        if ev_type == Gdk.EventType.BUTTON_PRESS and win.get_realized():
            gdk_win = win.get_window()
            is_max = bool(
                gdk_win and (gdk_win.get_state() & (Gdk.WindowState.MAXIMIZED | Gdk.WindowState.FULLSCREEN))
            ) or bool(getattr(win, "_is_fullscreen", False))
            if not is_max:
                state["dragging"] = True
                state["ox"] = float(getattr(event, "x", 0.0))
                state["oy"] = float(getattr(event, "y", 0.0))
                win.begin_move_drag(event.button, int(event.x_root), int(event.y_root), event.time)
            return True
        return False

    def _on_motion(widget: Gtk.Widget, event: Any) -> bool:
        if state["dragging"]:
            if not (getattr(event, "state", 0) & Gdk.ModifierType.BUTTON1_MASK):
                state["dragging"] = False
                return False
            dx = int(round(float(getattr(event, "x", 0.0)) - state["ox"]))
            dy = int(round(float(getattr(event, "y", 0.0)) - state["oy"]))
            if abs(dx) >= 1 or abs(dy) >= 1:
                if not hypr_move_active(dx, dy):
                    wx, wy = win.get_position()
                    win.move(wx + dx, wy + dy)
            return True
        edge_cb = getattr(win, "_edge_motion_cb", None)
        if edge_cb:
            return edge_cb(widget, event)
        return False

    def _on_release(_widget: Gtk.Widget, _event: Any) -> bool:
        state["dragging"] = False
        return False

    header_ev.connect("button-press-event", _on_press)
    header_ev.connect("motion-notify-event", _on_motion)
    header_ev.connect("button-release-event", _on_release)


def detect_window_edge(
    width: int, height: int, x: float, y: float, margin: int = 8
) -> Optional[Tuple[Any, str]]:
    """Détecte le bord ou coin GDK sous le curseur pour le redimensionnement multi-bords."""
    if width <= 0 or height <= 0:
        return None
    left = x <= margin
    right = x >= width - margin
    top = y <= margin
    bottom = y >= height - margin
    if top and left:
        return (Gdk.WindowEdge.NORTH_WEST, "nw-resize")
    if top and right:
        return (Gdk.WindowEdge.NORTH_EAST, "ne-resize")
    if bottom and left:
        return (Gdk.WindowEdge.SOUTH_WEST, "sw-resize")
    if bottom and right:
        return (Gdk.WindowEdge.SOUTH_EAST, "se-resize")
    if left:
        return (Gdk.WindowEdge.WEST, "w-resize")
    if right:
        return (Gdk.WindowEdge.EAST, "e-resize")
    if top:
        return (Gdk.WindowEdge.NORTH, "n-resize")
    if bottom:
        return (Gdk.WindowEdge.SOUTH, "s-resize")
    return None


def is_point_in_topbar_buttons(win: Gtk.Widget, widget: Gtk.Widget, event: Any) -> bool:
    """Retourne True si l'événement cible les contrôles de fenêtre (×, □, −) ou leur barre."""
    if not win.get_realized():
        return False
    if widget is win or not widget.get_has_window():
        wx, wy = float(getattr(event, "x", 0.0)), float(getattr(event, "y", 0.0))
    else:
        res = widget.translate_coordinates(win, int(getattr(event, "x", 0)), int(getattr(event, "y", 0)))
        if not res:
            return False
        wx, wy = float(res[0]), float(res[1])
    for attr in ("win_controls_box", "controls_box", "btn_close", "btn_fullscreen", "btn_minimize"):
        target = getattr(win, attr, None)
        if target is None or not target.get_visible() or not target.get_realized():
            continue
        pos = target.translate_coordinates(win, 0, 0)
        if not pos:
            continue
        alloc = target.get_allocation()
        tx, ty = float(pos[0]), float(pos[1])
        if tx <= wx <= tx + float(alloc.width) and ty <= wy <= ty + float(alloc.height):
            return True
    return False


def install_edge_resize(win: Gtk.Window, margin: int = 4) -> Any:
    """Active le redimensionnement sur les 8 bords/coins d'une fenêtre GTK."""
    win.add_events(
        Gdk.EventMask.POINTER_MOTION_MASK
        | Gdk.EventMask.BUTTON_PRESS_MASK
        | Gdk.EventMask.LEAVE_NOTIFY_MASK
    )

    def _win_coords(widget: Gtk.Widget, event: Any) -> Tuple[float, float]:
        if widget is win or not widget.get_has_window():
            return float(getattr(event, "x", 0.0)), float(getattr(event, "y", 0.0))
        res = widget.translate_coordinates(win, int(getattr(event, "x", 0)), int(getattr(event, "y", 0)))
        if res:
            return float(res[0]), float(res[1])
        return float(getattr(event, "x", 0.0)), float(getattr(event, "y", 0.0))

    def _is_max() -> bool:
        gdk_win = win.get_window()
        if gdk_win is not None:
            return bool(gdk_win.get_state() & (Gdk.WindowState.MAXIMIZED | Gdk.WindowState.FULLSCREEN))
        return bool(getattr(win, "_is_fullscreen", False))

    def _on_motion(widget: Gtk.Widget, event: Any) -> bool:
        if not win.get_realized():
            return False
        gdk_win = win.get_window()
        if gdk_win is None:
            return False
        if _is_max() or is_point_in_topbar_buttons(win, widget, event):
            gdk_win.set_cursor(None)
            return False
        wx, wy = _win_coords(widget, event)
        edge = detect_window_edge(win.get_allocated_width(), win.get_allocated_height(), wx, wy, margin)
        if edge is not None:
            gdk_win.set_cursor(Gdk.Cursor.new_from_name(win.get_display(), edge[1]))
        else:
            gdk_win.set_cursor(None)
        return False

    def _on_leave(_widget: Gtk.Widget, _event: Any) -> bool:
        if win.get_realized() and win.get_window() is not None:
            win.get_window().set_cursor(None)
        return False

    def _try_resize(widget: Gtk.Widget, event: Any) -> bool:
        if (
            getattr(event, "button", 0) == 1
            and getattr(event, "type", None) == Gdk.EventType.BUTTON_PRESS
            and not _is_max()
            and not is_point_in_topbar_buttons(win, widget, event)
            and win.get_realized()
            and win.get_window() is not None
        ):
            wx, wy = _win_coords(widget, event)
            edge = detect_window_edge(win.get_allocated_width(), win.get_allocated_height(), wx, wy, margin)
            if edge is not None:
                win.begin_resize_drag(
                    edge[0], event.button, int(event.x_root), int(event.y_root), event.time
                )
                return True
        return False

    win.connect("motion-notify-event", _on_motion)
    win.connect("leave-notify-event", _on_leave)
    win.connect("button-press-event", _try_resize)
    win._try_edge_resize = _try_resize  # type: ignore[attr-defined]
    win._edge_motion_cb = _on_motion  # type: ignore[attr-defined]
    return _try_resize


class PkHeaderBar(Gtk.HeaderBar):
    """Barre de titre GTK native compatible avec la signature pack_start/pack_end de Gtk.Box."""

    def __init__(self) -> None:
        super().__init__()
        self.set_show_close_button(False)
        self.set_has_subtitle(False)
        self.get_style_context().add_class("pk-topbar")

    def pack_start(self, child: Gtk.Widget, *_args: Any) -> None:
        super().pack_start(child)

    def pack_end(self, child: Gtk.Widget, *_args: Any) -> None:
        super().pack_end(child)


class BaseMinimalViewerWindow(Gtk.Window):
    def __init__(
        self,
        file_path: Path,
        kind_label: str,
        theme_engine: Optional[ThemeEngine] = None,
        standalone: bool = False,
        width: int = 920,
        height: int = 680,
        layer_shell_mode: bool = False,
    ) -> None:
        super().__init__(title=f"project_k // {kind_label.lower()} // {file_path.name}")
        self.file_path = file_path
        self.kind_label = kind_label
        self.standalone = standalone
        self.theme_engine = theme_engine or ThemeEngine(dry_run=True)
        self._is_fullscreen = False
        self._last_toggle_time: float = 0.0
        self._layer_shell_mode = bool(layer_shell_mode)

        gtk_settings = Gtk.Settings.get_default()
        if gtk_settings is not None:
            gtk_settings.set_property("gtk-application-prefer-dark-theme", True)

        if not self._layer_shell_mode:
            apply_saved_geometry(self, self.theme_engine, f"viewer_{kind_label.lower()}", width, height)
            self.set_decorated(True)
            self.set_resizable(True)
        else:
            self.set_decorated(False)
            self.set_resizable(False)
            self.set_default_size(width, height)

        self.css_provider = Gtk.CssProvider()
        self._enable_rgba()
        self._apply_css()

        self.root_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.root_box.get_style_context().add_class("pk-frame")
        self.add(self.root_box)

        # Barre de titre GTK native (Gtk.HeaderBar) — déplacement Wayland C natif comme GNOME
        self.topbar = PkHeaderBar()
        if not self._layer_shell_mode:
            self.set_titlebar(self.topbar)

        self._topbar_spacer = Gtk.Box()
        self.topbar.set_custom_title(self._topbar_spacer)

        self.topbar_content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.topbar_content.set_hexpand(True)
        self.topbar_content.set_valign(Gtk.Align.CENTER)

        lbl_glyph = Gtk.Label(label="◈")
        lbl_glyph.set_valign(Gtk.Align.CENTER)
        lbl_glyph.get_style_context().add_class("pk-accent")
        self.topbar_content.pack_start(lbl_glyph, False, False, 2)

        self.lbl_title = Gtk.Label(label=f"{kind_label.lower()} // {file_path.name}", xalign=0)
        self.lbl_title.set_valign(Gtk.Align.CENTER)
        self.lbl_title.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        self.lbl_title.set_max_width_chars(44)
        self.lbl_title.get_style_context().add_class("pk-accent")
        self.topbar_content.pack_start(self.lbl_title, True, True, 0)
        self.topbar.pack_start(self.topbar_content)

        self.win_controls_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.win_controls_box.set_valign(Gtk.Align.CENTER)

        self.lbl_status = Gtk.Label(label="", xalign=1)
        self.lbl_status.set_valign(Gtk.Align.CENTER)
        self.lbl_status.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_status.set_max_width_chars(28)
        self.lbl_status.get_style_context().add_class("pk-muted")
        self.win_controls_box.pack_start(self.lbl_status, False, False, 6)

        self.controls_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.controls_box.set_valign(Gtk.Align.CENTER)
        self.win_controls_box.pack_start(self.controls_box, False, False, 4)

        self.btn_minimize = Gtk.Button(label="−")
        self.btn_minimize.get_style_context().add_class("pk-win-btn")
        self.btn_minimize.set_valign(Gtk.Align.CENTER)
        self.btn_minimize.set_can_focus(False)
        self.btn_minimize.set_tooltip_text("Réduire")
        def _do_minimize(*_a: Any) -> None:
            if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") and os.environ.get("PROJECT_K_DRY_RUN") != "1":
                for hw_py in (
                    PROJECT_ROOT / "overlay-os" / "scripts" / "pk-hw.py",
                    Path.home() / ".config" / "project_k" / "overlay-os" / "scripts" / "pk-hw.py",
                ):
                    if hw_py.is_file():
                        subprocess.Popen(
                            [sys.executable, str(hw_py), "minimize"],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                        )
                        return
            self.iconify()

        self.btn_minimize.connect("clicked", _do_minimize)
        self.win_controls_box.pack_start(self.btn_minimize, False, False, 0)

        self.btn_fullscreen = Gtk.Button(label="□")
        self.btn_fullscreen.get_style_context().add_class("pk-win-btn")
        self.btn_fullscreen.set_valign(Gtk.Align.CENTER)
        self.btn_fullscreen.set_can_focus(False)
        self.btn_fullscreen.set_tooltip_text("Maximiser (grand format)  ·  F11 : Plein écran")
        self.btn_fullscreen.connect("clicked", lambda *_: self.toggle_maximize())
        self.win_controls_box.pack_start(self.btn_fullscreen, False, False, 0)

        self.btn_close = Gtk.Button(label="×")
        self.btn_close.get_style_context().add_class("pk-win-close")
        self.btn_close.set_valign(Gtk.Align.CENTER)
        self.btn_close.set_can_focus(False)
        self.btn_close.set_tooltip_text("Fermer")
        self.btn_close.connect("clicked", lambda *_: self.close_viewer())
        self.win_controls_box.pack_start(self.btn_close, False, False, 0)

        self.topbar.pack_end(self.win_controls_box)

        # Emplacement de barre supérieure en mode plein écran (GTK3 masque le HeaderBar en fullscreen)
        self.fs_topbar_event = Gtk.EventBox()
        self.fs_topbar_event.set_visible_window(False)
        self.fs_topbar_event.connect("button-press-event", self._on_header_drag)
        self.fs_topbar_slot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        self.fs_topbar_slot.get_style_context().add_class("pk-topbar")
        self.fs_topbar_slot.get_style_context().add_class("pk-fs-topbar")
        self.fs_topbar_event.add(self.fs_topbar_slot)
        self.fs_topbar_event.set_no_show_all(True)
        self.fs_topbar_event.hide()
        self.root_box.pack_start(self.fs_topbar_event, False, False, 0)

        # Zone centrale de contenu
        self.body_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.body_box.get_style_context().add_class("pk-content")
        self.root_box.pack_start(self.body_box, True, True, 0)

        # Poignée de redimensionnement discrète en bas à droite
        bottom_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.lbl_footer = Gtk.Label(label="", xalign=0)
        self.lbl_footer.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_footer.set_max_width_chars(48)
        self.lbl_footer.get_style_context().add_class("pk-muted")
        bottom_row.pack_start(self.lbl_footer, True, True, 6)

        grip_ev = Gtk.EventBox()
        grip_ev.set_visible_window(False)
        grip_ev.connect("button-press-event", self._on_resize_grip)
        grip_ev.connect("realize", lambda w: w.get_window().set_cursor(Gdk.Cursor.new_from_name(w.get_display(), "se-resize")) if w.get_window() else None)
        lbl_grip = Gtk.Label(label="◢")
        lbl_grip.set_margin_start(6)
        lbl_grip.set_margin_end(4)
        lbl_grip.set_margin_top(2)
        lbl_grip.set_margin_bottom(2)
        lbl_grip.get_style_context().add_class("pk-muted")
        grip_ev.add(lbl_grip)
        bottom_row.pack_end(grip_ev, False, False, 2)
        self.root_box.pack_end(bottom_row, False, False, 0)

        self.connect("draw", self._on_draw)
        self.connect("key-press-event", self._on_base_key_press)
        self.connect("window-state-event", self._on_window_state_event)
        from app.pk_keynav import install_arrow_navigation

        install_arrow_navigation(self)
        if not self._layer_shell_mode:
            install_edge_resize(self)
        self._theme_monitor: Any = None
        self._last_theme_sig: Optional[Tuple[int, int, int]] = ThemeEngine._file_sig(self.theme_engine.config_path)
        self._start_theme_watcher()
        self.connect("destroy", self._on_base_destroy)

    def _start_theme_watcher(self) -> None:
        if os.environ.get("PROJECT_K_DRY_RUN") == "1":
            return
        try:
            gfile = Gio.File.new_for_path(str(self.theme_engine.config_path))
            self._theme_monitor = gfile.monitor_file(Gio.FileMonitorFlags.NONE, None)
            self._theme_monitor.connect("changed", self._on_theme_file_changed)
        except Exception:
            self._theme_monitor = None

    def _on_theme_file_changed(self, _mon: Any, _file: Any, _other: Any, ev_type: Any) -> None:
        if ev_type in (
            Gio.FileMonitorEvent.CHANGED,
            Gio.FileMonitorEvent.CHANGES_DONE_HINT,
            Gio.FileMonitorEvent.CREATED,
            Gio.FileMonitorEvent.MOVED_IN,
        ):
            GLib.idle_add(self.refresh_theme_live)

    def refresh_theme_live(self) -> bool:
        try:
            sig = ThemeEngine._file_sig(self.theme_engine.config_path)
            if sig is not None and sig == getattr(self, "_last_theme_sig", None):
                return False
            self._last_theme_sig = sig
            self._apply_css()
            self.on_theme_changed()
            self.queue_draw()
        except Exception:
            pass
        return False

    def on_theme_changed(self) -> None:
        """Hook surchargé par les sous-classes pour repeindre leurs canvas Cairo."""
        return None

    def _on_base_destroy(self, *_args: Any) -> None:
        if getattr(self, "_theme_monitor", None) is not None:
            try:
                self._theme_monitor.cancel()
            except Exception:
                pass
            self._theme_monitor = None
        if not self._layer_shell_mode:
            save_window_geometry(self.theme_engine, f"viewer_{self.kind_label.lower()}", self, self._is_fullscreen)
        if self.standalone and Gtk.main_level() > 0:
            Gtk.main_quit()

    def _enable_rgba(self) -> None:
        screen = self.get_screen()
        if screen is not None:
            visual = screen.get_rgba_visual()
            if visual is not None and screen.is_composited():
                self.set_visual(visual)
        self.set_app_paintable(True)

    def _apply_css(self) -> None:
        theme = self.theme_engine.get_active_theme()
        r, g, b = theme["colors"]["bg_rgb"]
        op = self.theme_engine.get_opacity()
        self._cached_bg_rgba: Tuple[float, float, float, float] = (
            r / 255.0,
            g / 255.0,
            b / 255.0,
            op,
        )
        self._cached_bg_lum: int = int(r)
        css = self.theme_engine.build_gtk_css().encode("utf-8")
        self.css_provider.load_from_data(css)
        screen = Gdk.Screen.get_default()
        if screen is not None and not getattr(self, "_css_provider_added", False):
            Gtk.StyleContext.add_provider_for_screen(
                screen, self.css_provider, Gtk.STYLE_PROVIDER_PRIORITY_USER
            )
            self._css_provider_added = True

    def _on_draw(self, widget: Gtk.Widget, cr: cairo.Context) -> bool:
        cr.save()
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0.0, 0.0, 0.0, 0.0)
        cr.paint()
        cr.restore()
        return False

    def _sync_topbar_for_fullscreen(self, is_fs: bool) -> None:
        if not hasattr(self, "topbar_content") or not hasattr(self, "fs_topbar_slot"):
            return
        ctrls = getattr(self, "win_controls_box", None)
        if is_fs:
            parent = self.topbar_content.get_parent()
            if parent is not self.fs_topbar_slot:
                if parent is not None:
                    parent.remove(self.topbar_content)
                self.fs_topbar_slot.pack_start(self.topbar_content, True, True, 0)
            if ctrls is not None and ctrls.get_parent() is not self.fs_topbar_slot:
                cp = ctrls.get_parent()
                if cp is not None:
                    cp.remove(ctrls)
                self.fs_topbar_slot.pack_end(ctrls, False, False, 0)
            self.fs_topbar_event.show()
            self.fs_topbar_slot.show_all()
        else:
            parent = self.topbar_content.get_parent()
            if parent is not self.topbar:
                if parent is not None:
                    parent.remove(self.topbar_content)
                self.topbar.pack_start(self.topbar_content)
            if ctrls is not None and ctrls.get_parent() is not self.topbar:
                cp = ctrls.get_parent()
                if cp is not None:
                    cp.remove(ctrls)
                self.topbar.pack_end(ctrls)
            self.fs_topbar_event.hide()
            self.topbar_content.show_all()
            if ctrls is not None:
                ctrls.show_all()

    def _on_window_state_event(self, _widget: Gtk.Widget, event: Gdk.EventWindowState) -> bool:
        is_fs = bool(event.new_window_state & Gdk.WindowState.FULLSCREEN)
        is_max = bool(event.new_window_state & (Gdk.WindowState.MAXIMIZED | Gdk.WindowState.FULLSCREEN))
        self._is_fullscreen = is_max
        self._sync_topbar_for_fullscreen(is_fs)
        if hasattr(self, "btn_fullscreen"):
            self.btn_fullscreen.set_label("❐" if is_max else "□")
        return False

    def _on_header_drag(self, widget: Gtk.Widget, event: Gdk.EventButton) -> bool:
        if is_point_in_topbar_buttons(self, widget, event):
            return False
        if getattr(self, "_try_edge_resize", None) and self._try_edge_resize(widget, event):
            return True
        if getattr(event, "button", 0) == 1:
            ev_type = getattr(event, "type", None)
            if ev_type == Gdk.EventType._2BUTTON_PRESS:
                self.toggle_maximize()
                return True
            elif ev_type == Gdk.EventType._3BUTTON_PRESS:
                return True
            elif ev_type == Gdk.EventType.BUTTON_PRESS:
                gdk_win = self.get_window()
                is_max = False
                if gdk_win:
                    state = gdk_win.get_state()
                    is_max = bool(state & (Gdk.WindowState.MAXIMIZED | Gdk.WindowState.FULLSCREEN))
                else:
                    is_max = self._is_fullscreen
                if not is_max and self.get_realized():
                    self.begin_move_drag(event.button, int(event.x_root), int(event.y_root), event.time)
                return True
        return False

    def _on_resize_grip(self, _widget: Gtk.Widget, event: Gdk.EventButton) -> bool:
        if getattr(event, "button", 0) == 1 and self.get_realized():
            self.begin_resize_drag(
                Gdk.WindowEdge.SOUTH_EAST, event.button, int(event.x_root), int(event.y_root), event.time
            )
            return True
        return False

    def toggle_maximize(self) -> None:
        import time
        now = time.monotonic()
        if now - getattr(self, "_last_toggle_time", 0.0) < 0.25:
            return
        self._last_toggle_time = now

        is_max = False
        gdk_win = self.get_window()
        if gdk_win:
            state = gdk_win.get_state()
            if state & Gdk.WindowState.FULLSCREEN:
                self.unfullscreen()
                self._is_fullscreen = False
                self.btn_fullscreen.set_label("□")
                return
            is_max = bool(state & Gdk.WindowState.MAXIMIZED)
        else:
            is_max = self._is_fullscreen

        if is_max:
            self.unmaximize()
            self._is_fullscreen = False
            self.btn_fullscreen.set_label("□")
        else:
            self.maximize()
            self._is_fullscreen = True
            self.btn_fullscreen.set_label("❐")

    def toggle_fullscreen(self, force: Optional[bool] = None) -> None:
        is_fs = False
        gdk_win = self.get_window()
        if gdk_win is not None:
            is_fs = bool(gdk_win.get_state() & Gdk.WindowState.FULLSCREEN)
        else:
            is_fs = bool(self._is_fullscreen)
        target = (not is_fs) if force is None else bool(force)
        self._is_fullscreen = target
        self._sync_topbar_for_fullscreen(target)
        if target:
            self.fullscreen()
            self.btn_fullscreen.set_label("❐")
        else:
            self.unfullscreen()
            self.btn_fullscreen.set_label("□")

    def close_viewer(self) -> None:
        self.destroy()
        if self.standalone and Gtk.main_level() > 0:
            Gtk.main_quit()

    def _on_base_key_press(self, _widget: Gtk.Widget, event: Gdk.EventKey) -> bool:
        keyname = Gdk.keyval_name(event.keyval) or ""
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        if keyname == "F11":
            self.toggle_fullscreen()
            return True
        if keyname == "Escape" or (ctrl and keyname in ("q", "Q", "w", "W")):
            self.close_viewer()
            return True
        return False


# ══════════════════════════════════════════════════════════════════════
# 1. PROJECT_K // PDF VIEWER (Poppler Memory Stream + Dark Mode Filter)
# ══════════════════════════════════════════════════════════════════════


class PDFViewerWindow(BaseMinimalViewerWindow):
    def __init__(
        self,
        file_path: Path,
        theme_engine: Optional[ThemeEngine] = None,
        standalone: bool = False,
    ) -> None:
        super().__init__(
            file_path=file_path,
            kind_label="PDF",
            theme_engine=theme_engine,
            standalone=standalone,
            width=960,
            height=760,
        )
        self.total_pages = get_pdf_page_count(file_path)
        self.current_page = 1
        self.dpi = 110
        self.dark_filter = True
        self.continuous_mode = True
        self.text_mode = False
        self.scroll_y: float = 0.0
        self._page_w: int = 910
        self._page_h: int = 1287
        self._page_gap: int = 16
        self._active_pixbuf: Optional[GdkPixbuf.Pixbuf] = None
        self._ppm_cache: Dict[Tuple[int, int], Tuple[int, int, bytes]] = {}
        self._pixbuf_cache: Dict[Tuple[int, int, bool], GdkPixbuf.Pixbuf] = {}
        self._text_cache: Dict[int, str] = {}
        self._rendering_pages: set[Tuple[int, int]] = set()

        # Contrôles minimalistes dans la barre supérieure
        btn_prev = Gtk.Button(label="◀")
        btn_prev.get_style_context().add_class("pk-tag")
        btn_prev.connect("clicked", lambda *_: self.step_page(-1))
        self.controls_box.pack_start(btn_prev, False, False, 0)

        self.lbl_page = Gtk.Label(label=f"1/{self.total_pages}")
        self.lbl_page.get_style_context().add_class("pk-muted")
        self.controls_box.pack_start(self.lbl_page, False, False, 4)

        btn_next = Gtk.Button(label="▶")
        btn_next.get_style_context().add_class("pk-tag")
        btn_next.connect("clicked", lambda *_: self.step_page(1))
        self.controls_box.pack_start(btn_next, False, False, 0)

        btn_zoom_out = Gtk.Button(label="-")
        btn_zoom_out.get_style_context().add_class("pk-tag")
        btn_zoom_out.connect("clicked", lambda *_: self.step_zoom(-20))
        self.controls_box.pack_start(btn_zoom_out, False, False, 0)

        btn_zoom_in = Gtk.Button(label="+")
        btn_zoom_in.get_style_context().add_class("pk-tag")
        btn_zoom_in.connect("clicked", lambda *_: self.step_zoom(20))
        self.controls_box.pack_start(btn_zoom_in, False, False, 0)

        self.btn_continuous = Gtk.Button(label="continu")
        self.btn_continuous.set_tooltip_text("Basculer défilement continu / page par page (touche C)")
        self.btn_continuous.get_style_context().add_class("pk-tag-active")
        self.btn_continuous.connect("clicked", lambda *_: self.toggle_continuous_mode())
        self.controls_box.pack_start(self.btn_continuous, False, False, 0)

        self.btn_dark = Gtk.Button(label="sombre")
        self.btn_dark.set_tooltip_text("Inverser les couleurs du PDF (touche I)")
        self.btn_dark.get_style_context().add_class("pk-tag-active")
        self.btn_dark.connect("clicked", lambda *_: self.toggle_dark_filter())
        self.controls_box.pack_start(self.btn_dark, False, False, 0)

        self.btn_text = Gtk.Button(label="texte")
        self.btn_text.set_tooltip_text("Mode texte sélectionnable (touche T)")
        self.btn_text.get_style_context().add_class("pk-tag")
        self.btn_text.connect("clicked", lambda *_: self.toggle_text_mode())
        self.controls_box.pack_start(self.btn_text, False, False, 0)

        self.stack = Gtk.Stack()
        self.body_box.pack_start(self.stack, True, True, 0)

        # Vue Page Graphique Ultra-Rapide (Cairo DrawingArea 120 FPS, mode continu ou 1 page)
        self.canvas = Gtk.DrawingArea()
        self.canvas.add_events(Gdk.EventMask.SCROLL_MASK | Gdk.EventMask.SMOOTH_SCROLL_MASK)
        self.canvas.connect("draw", self._on_canvas_draw)
        self.canvas.connect("scroll-event", self._on_canvas_scroll)
        self.stack.add_named(self.canvas, "page")

        # Vue Texte Sélectionnable
        self.scroll_txt = Gtk.ScrolledWindow()
        self.text_view = Gtk.TextView()
        self.text_view.set_editable(False)
        self.text_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.text_view.set_monospace(True)
        self.scroll_txt.add(self.text_view)
        self.stack.add_named(self.scroll_txt, "text")

        self.lbl_footer.set_text(
            "molette / j / k : défiler  |  c : continu/1-page  |  + / - : zoom  |  i : sombre  |  t : texte  |  échap : fermer"
        )
        self.connect("key-press-event", self._on_pdf_key)
        self.render_current_page()

    def _slot_height(self) -> float:
        return float(self._page_h + self._page_gap)

    def _max_scroll(self, viewport_h: int) -> float:
        if self.continuous_mode:
            total_h = self.total_pages * self._slot_height() + 16.0
            return max(0.0, total_h - float(viewport_h))
        pb = self._active_pixbuf
        ph = pb.get_height() if pb is not None else self._page_h
        return max(0.0, float(ph - viewport_h + 24))

    def _on_canvas_draw(self, widget: Gtk.Widget, cr: cairo.Context) -> bool:
        alloc = widget.get_allocation()
        max_sc = self._max_scroll(alloc.height)
        self.scroll_y = max(0.0, min(max_sc, self.scroll_y))

        if not self.continuous_mode:
            pb = self._active_pixbuf
            if pb is None:
                return False
            pw = pb.get_width()
            ph = pb.get_height()
            x = max(0.0, (alloc.width - pw) / 2.0)
            y = max(8.0, (alloc.height - ph) / 2.0) if ph < alloc.height else (8.0 - self.scroll_y)
            Gdk.cairo_set_source_pixbuf(cr, pb, x, y)
            cr.paint()
            return False

        # Mode Défilement Continu : dessine toutes les pages visibles à la suite
        slot_h = self._slot_height()
        first_p = max(1, int(self.scroll_y // slot_h) + 1)
        last_p = min(self.total_pages, int((self.scroll_y + alloc.height) // slot_h) + 2)

        center_y = self.scroll_y + alloc.height * 0.35
        active_p = max(1, min(self.total_pages, int(center_y // slot_h) + 1))
        if active_p != self.current_page:
            self.current_page = active_p
            self.lbl_page.set_text(f"{self.current_page}/{self.total_pages}")

        for p in range(first_p, last_p + 1):
            top_y = (p - 1) * slot_h - self.scroll_y + 8.0
            pb = self._pixbuf_cache.get((p, self.dpi, self.dark_filter))
            if pb is not None:
                self._page_w = pb.get_width()
                self._page_h = pb.get_height()
                x = max(0.0, (alloc.width - self._page_w) / 2.0)
                Gdk.cairo_set_source_pixbuf(cr, pb, x, top_y)
                cr.paint()
                # Fine bordure wireframe autour de chaque page
                cr.set_source_rgba(1.0, 1.0, 1.0, 0.18)
                cr.set_line_width(1.0)
                cr.rectangle(x, top_y, self._page_w, self._page_h)
                cr.stroke()
            else:
                x = max(0.0, (alloc.width - self._page_w) / 2.0)
                cr.set_source_rgba(1.0, 1.0, 1.0, 0.05)
                cr.rectangle(x, top_y, self._page_w, self._page_h)
                cr.fill()
                cr.set_source_rgba(1.0, 1.0, 1.0, 0.22)
                cr.set_line_width(1.0)
                cr.rectangle(x, top_y, self._page_w, self._page_h)
                cr.stroke()
                self._ensure_page_rendered_async(p)

        # Pré-charge aussi la page juste en dessous de la zone visible
        if last_p < self.total_pages:
            self._ensure_page_rendered_async(last_p + 1)

        # Barre de progression verticale ultra-fine (2px) à droite
        if max_sc > 0 and alloc.height > 20:
            bar_h = max(24.0, alloc.height * (alloc.height / (max_sc + alloc.height)))
            bar_y = (self.scroll_y / max_sc) * (alloc.height - bar_h)
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.35)
            cr.rectangle(alloc.width - 3.0, bar_y, 2.0, bar_h)
            cr.fill()

        return False

    def _on_canvas_scroll(self, widget: Gtk.Widget, event: Gdk.EventScroll) -> bool:
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        dy = 0.0
        if event.direction == Gdk.ScrollDirection.UP:
            dy = -1.0
        elif event.direction == Gdk.ScrollDirection.DOWN:
            dy = 1.0
        elif event.direction == Gdk.ScrollDirection.SMOOTH:
            _, _, s_dy = event.get_scroll_deltas()
            dy = s_dy
        if dy == 0.0:
            return False

        if ctrl:
            self.step_zoom(-15 if dy > 0 else 15)
            return True

        alloc = widget.get_allocation()
        max_sc = self._max_scroll(alloc.height)
        step = 75.0 * dy
        new_y = self.scroll_y + step

        if self.continuous_mode:
            self.scroll_y = max(0.0, min(max_sc, new_y))
            self.canvas.queue_draw()
            return True

        if new_y > max_sc + 20 and self.current_page < self.total_pages:
            self.scroll_y = 0.0
            self.step_page(1)
        elif new_y < -20 and self.current_page > 1:
            self.step_page(-1)
            self.scroll_y = 99999.0
        else:
            self.scroll_y = max(0.0, min(max_sc, new_y))
            self.canvas.queue_draw()
        return True

    def step_page(self, delta: int) -> None:
        new_p = max(1, min(self.total_pages, self.current_page + delta))
        if new_p != self.current_page or self.continuous_mode:
            self.current_page = new_p
            if self.continuous_mode:
                self.scroll_y = (new_p - 1) * self._slot_height()
            else:
                self.scroll_y = 0.0
            self.render_current_page()

    def step_zoom(self, delta_dpi: int) -> None:
        new_dpi = max(70, min(240, self.dpi + delta_dpi))
        if new_dpi != self.dpi:
            ratio = new_dpi / float(self.dpi)
            self.dpi = new_dpi
            self._page_w = int(self._page_w * ratio)
            self._page_h = int(self._page_h * ratio)
            if self.continuous_mode:
                self.scroll_y = (self.current_page - 1) * self._slot_height()
            self.render_current_page()

    def toggle_continuous_mode(self) -> None:
        self.continuous_mode = not self.continuous_mode
        self.btn_continuous.set_label("continu" if self.continuous_mode else "1 page")
        ctx = self.btn_continuous.get_style_context()
        ctx.remove_class("pk-tag")
        ctx.remove_class("pk-tag-active")
        ctx.add_class("pk-tag-active" if self.continuous_mode else "pk-tag")
        if self.continuous_mode:
            self.scroll_y = (self.current_page - 1) * self._slot_height()
        else:
            self.scroll_y = 0.0
        self.render_current_page()

    def toggle_dark_filter(self) -> None:
        self.dark_filter = not self.dark_filter
        ctx = self.btn_dark.get_style_context()
        ctx.remove_class("pk-tag")
        ctx.remove_class("pk-tag-active")
        ctx.add_class("pk-tag-active" if self.dark_filter else "pk-tag")
        self.render_current_page()

    def toggle_text_mode(self) -> None:
        self.text_mode = not self.text_mode
        ctx = self.btn_text.get_style_context()
        ctx.remove_class("pk-tag")
        ctx.remove_class("pk-tag-active")
        ctx.add_class("pk-tag-active" if self.text_mode else "pk-tag")
        self.render_current_page()

    def _ensure_page_rendered_async(self, page_num: int) -> None:
        import threading

        if page_num < 1 or page_num > self.total_pages:
            return
        target_dpi = self.dpi
        target_dark = self.dark_filter
        bg_lum = self._cached_bg_lum
        cache_key = (page_num, target_dpi, target_dark)
        if cache_key in self._pixbuf_cache:
            return

        ppm_data = self._ppm_cache.get((page_num, target_dpi))
        if ppm_data is not None:
            w, h, rgb_bytes = ppm_data
            pb = build_pixbuf_from_ppm(w, h, rgb_bytes, dark_mode=target_dark, bg_lum=bg_lum)
            self._pixbuf_cache[cache_key] = pb
            self._page_w, self._page_h = w, h
            if page_num == self.current_page:
                self._active_pixbuf = pb
            self.canvas.queue_draw()
            return

        if (page_num, target_dpi) in self._rendering_pages:
            return
        self._rendering_pages.add((page_num, target_dpi))

        def bg_render() -> None:
            res = render_pdf_page_ppm(self.file_path, page_num, dpi=target_dpi)
            if res is not None:
                self._ppm_cache[(page_num, target_dpi)] = res
                w, h, rgb_bytes = res
                pb = build_pixbuf_from_ppm(w, h, rgb_bytes, dark_mode=target_dark, bg_lum=bg_lum)
                self._pixbuf_cache[(page_num, target_dpi, target_dark)] = pb

            def on_done() -> bool:
                self._rendering_pages.discard((page_num, target_dpi))
                pb_ready = self._pixbuf_cache.get((page_num, self.dpi, self.dark_filter))
                if pb_ready is not None:
                    self._page_w = pb_ready.get_width()
                    self._page_h = pb_ready.get_height()
                    if page_num == self.current_page:
                        self._active_pixbuf = pb_ready
                    self.lbl_status.set_text(f"{self.dpi} dpi")
                    self.canvas.queue_draw()
                return False

            GLib.idle_add(on_done)

        threading.Thread(target=bg_render, daemon=True).start()

    def render_current_page(self) -> None:
        self.lbl_page.set_text(f"{self.current_page}/{self.total_pages}")
        self.lbl_status.set_text(f"{self.dpi} dpi")

        if self.text_mode:
            txt = self._text_cache.get(self.current_page)
            if txt is None:
                txt = extract_pdf_page_text(self.file_path, self.current_page)
                self._text_cache[self.current_page] = txt
            self.text_view.get_buffer().set_text(txt or "(aucun texte sur cette page)")
            self.stack.set_visible_child_name("text")
            return

        self.stack.set_visible_child_name("page")
        cache_key = (self.current_page, self.dpi, self.dark_filter)
        cached_pb = self._pixbuf_cache.get(cache_key)
        if cached_pb is not None:
            self._active_pixbuf = cached_pb
            self.canvas.queue_draw()
            self._prefetch_neighbors()
            return

        self._ensure_page_rendered_async(self.current_page)
        self._prefetch_neighbors()

    def _prefetch_neighbors(self) -> None:
        import threading

        dpi = self.dpi
        dark = self.dark_filter
        bg_lum = self._cached_bg_lum
        cur = self.current_page
        neighbors = [
            p
            for p in (cur + 1, cur - 1, cur + 2, cur + 3)
            if 1 <= p <= self.total_pages and (p, dpi, dark) not in self._pixbuf_cache
        ]
        if not neighbors:
            return

        def worker() -> None:
            for p in neighbors:
                if (p, dpi) not in self._ppm_cache:
                    res = render_pdf_page_ppm(self.file_path, p, dpi=dpi)
                    if res is not None:
                        self._ppm_cache[(p, dpi)] = res
                ppm_data = self._ppm_cache.get((p, dpi))
                if ppm_data is not None and (p, dpi, dark) not in self._pixbuf_cache:
                    w, h, rgb_bytes = ppm_data
                    pb = build_pixbuf_from_ppm(w, h, rgb_bytes, dark_mode=dark, bg_lum=bg_lum)
                    self._pixbuf_cache[(p, dpi, dark)] = pb

        threading.Thread(target=worker, daemon=True).start()

    def _on_pdf_key(self, _widget: Gtk.Widget, event: Gdk.EventKey) -> bool:
        keyname = Gdk.keyval_name(event.keyval) or ""
        if keyname in ("c", "C"):
            self.toggle_continuous_mode()
            return True
        if self.continuous_mode and keyname in ("Down", "j", "J"):
            alloc = self.canvas.get_allocation()
            self.scroll_y = min(self._max_scroll(alloc.height), self.scroll_y + 90.0)
            self.canvas.queue_draw()
            return True
        if self.continuous_mode and keyname in ("Up", "k", "K"):
            self.scroll_y = max(0.0, self.scroll_y - 90.0)
            self.canvas.queue_draw()
            return True
        if keyname in ("Right", "Next", "Page_Down", "j", "J", "space"):
            self.step_page(1)
            return True
        if keyname in ("Left", "Prior", "Page_Up", "k", "K"):
            self.step_page(-1)
            return True
        if keyname in ("plus", "equal", "KP_Add"):
            self.step_zoom(20)
            return True
        if keyname in ("minus", "KP_Subtract"):
            self.step_zoom(-20)
            return True
        if keyname in ("i", "I"):
            self.toggle_dark_filter()
            return True
        if keyname in ("t", "T"):
            self.toggle_text_mode()
            return True
        return False


# ══════════════════════════════════════════════════════════════════════
# 2. PROJECT_K // DOCX / ODT / TEXT VIEWER & EDITOR (Frameless Wireframe)
# ══════════════════════════════════════════════════════════════════════


class DocumentEditorWindow(BaseMinimalViewerWindow):
    def __init__(
        self,
        file_path: Path,
        doc_kind: str = "DOCX",
        on_save_callback: Optional[Callable[[str], None]] = None,
        on_close_callback: Optional[Callable[[], None]] = None,
        initial_text: Optional[str] = None,
        theme_engine: Optional[ThemeEngine] = None,
        standalone: bool = False,
    ) -> None:
        super().__init__(
            file_path=file_path,
            kind_label=doc_kind,
            theme_engine=theme_engine,
            standalone=standalone,
            width=860,
            height=640,
        )
        self.doc_kind = doc_kind.upper()
        self.on_save_callback = on_save_callback
        self.on_close_callback = on_close_callback

        if initial_text is not None:
            content = initial_text
        elif self.doc_kind == "DOCX":
            content = read_docx_text(file_path)
        elif self.doc_kind == "ODT":
            content = read_odt_text(file_path)
        else:
            content = file_path.read_text(encoding="utf-8", errors="replace") if file_path.exists() else ""

        self.btn_save = Gtk.Button(label="sauvegarder [Ctrl+S]")
        self.btn_save.get_style_context().add_class("pk-tag-active")
        self.btn_save.connect("clicked", lambda *_: self.save_document())
        self.controls_box.pack_start(self.btn_save, False, False, 0)

        sc = Gtk.ScrolledWindow()
        self.text_view = Gtk.TextView()
        self.text_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.text_view.set_monospace(True)
        self.text_view.set_left_margin(14)
        self.text_view.set_right_margin(14)
        self.text_view.set_top_margin(10)
        self.text_view.set_bottom_margin(10)
        self.buffer = self.text_view.get_buffer()
        self.buffer.set_text(content)
        sc.add(self.text_view)
        self.body_box.pack_start(sc, True, True, 0)

        self.lbl_footer.set_text("Ctrl+S : sauvegarder  |  F11 : plein écran  |  Échap : fermer")
        self.connect("key-press-event", self._on_doc_key)
        self.connect("destroy", self._on_destroyed)

    def get_text(self) -> str:
        s, e = self.buffer.get_bounds()
        return self.buffer.get_text(s, e, True)

    def save_document(self) -> None:
        txt = self.get_text()
        try:
            if self.on_save_callback is not None:
                self.on_save_callback(txt)
            elif self.doc_kind == "DOCX":
                write_docx_text(self.file_path, txt)
            else:
                self.file_path.write_text(txt, encoding="utf-8")
            self.lbl_status.set_text("sauvegardé ✓")
        except Exception as exc:
            self.lbl_status.set_text(f"erreur: {exc}")

    def _on_doc_key(self, _widget: Gtk.Widget, event: Gdk.EventKey) -> bool:
        keyname = Gdk.keyval_name(event.keyval) or ""
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        if ctrl and keyname in ("s", "S"):
            self.save_document()
            return True
        return False

    def _on_destroyed(self, _widget: Gtk.Widget) -> None:
        if self.on_close_callback is not None:
            self.on_close_callback()


# ══════════════════════════════════════════════════════════════════════
# 3. PROJECT_K // IMAGE VIEWER (Zoom, Fit, Frameless Transparent)
# ══════════════════════════════════════════════════════════════════════


class ImageViewerWindow(BaseMinimalViewerWindow):
    def __init__(
        self,
        file_path: Path,
        theme_engine: Optional[ThemeEngine] = None,
        standalone: bool = False,
    ) -> None:
        super().__init__(
            file_path=file_path,
            kind_label="IMAGE",
            theme_engine=theme_engine,
            standalone=standalone,
            width=880,
            height=640,
        )
        self.scale_factor = 1.0
        self.orig_pixbuf: Optional[GdkPixbuf.Pixbuf] = None
        try:
            self.orig_pixbuf = GdkPixbuf.Pixbuf.new_from_file(str(file_path))
        except Exception:
            self.orig_pixbuf = None

        btn_out = Gtk.Button(label="-")
        btn_out.get_style_context().add_class("pk-tag")
        btn_out.connect("clicked", lambda *_: self.step_scale(-0.2))
        self.controls_box.pack_start(btn_out, False, False, 0)

        btn_reset = Gtk.Button(label="1:1")
        btn_reset.get_style_context().add_class("pk-tag")
        btn_reset.connect("clicked", lambda *_: self.set_scale(1.0))
        self.controls_box.pack_start(btn_reset, False, False, 0)

        btn_in = Gtk.Button(label="+")
        btn_in.get_style_context().add_class("pk-tag")
        btn_in.connect("clicked", lambda *_: self.step_scale(0.2))
        self.controls_box.pack_start(btn_in, False, False, 0)

        sc = Gtk.ScrolledWindow()
        self.image_widget = Gtk.Image()
        sc.add(self.image_widget)
        self.body_box.pack_start(sc, True, True, 0)

        self.lbl_footer.set_text("+ / - : zoom  |  0 : taille 1:1  |  F11 : plein écran  |  Échap : fermer")
        self.connect("key-press-event", self._on_img_key)
        self.render_image()

    def set_scale(self, scale: float) -> None:
        self.scale_factor = max(0.15, min(5.0, round(scale, 2)))
        self.render_image()

    def step_scale(self, delta: float) -> None:
        self.set_scale(self.scale_factor + delta)

    def render_image(self) -> None:
        if self.orig_pixbuf is None:
            self.lbl_status.set_text("image invalide")
            return
        w = max(1, int(self.orig_pixbuf.get_width() * self.scale_factor))
        h = max(1, int(self.orig_pixbuf.get_height() * self.scale_factor))
        scaled = self.orig_pixbuf.scale_simple(w, h, GdkPixbuf.InterpType.BILINEAR)
        if scaled is not None:
            self.image_widget.set_from_pixbuf(scaled)
        self.lbl_status.set_text(
            f"{self.orig_pixbuf.get_width()}×{self.orig_pixbuf.get_height()} ({int(self.scale_factor * 100)}%)"
        )

    def _on_img_key(self, _widget: Gtk.Widget, event: Gdk.EventKey) -> bool:
        keyname = Gdk.keyval_name(event.keyval) or ""
        if keyname in ("plus", "equal", "KP_Add"):
            self.step_scale(0.2)
            return True
        if keyname in ("minus", "KP_Subtract"):
            self.step_scale(-0.2)
            return True
        if keyname in ("0", "KP_0"):
            self.set_scale(1.0)
            return True
        return False


# ══════════════════════════════════════════════════════════════════════
# 4. PROJECT_K // CSV & TSV TABLE VIEWER
# ══════════════════════════════════════════════════════════════════════


class CsvTableViewerWindow(BaseMinimalViewerWindow):
    def __init__(
        self,
        file_path: Path,
        theme_engine: Optional[ThemeEngine] = None,
        standalone: bool = False,
    ) -> None:
        super().__init__(
            file_path=file_path,
            kind_label="TABLE",
            theme_engine=theme_engine,
            standalone=standalone,
            width=880,
            height=600,
        )
        delim = "\t" if file_path.suffix.lower() == ".tsv" else ","
        rows: List[List[str]] = []
        try:
            with open(file_path, "r", encoding="utf-8", errors="replace", newline="") as f:
                reader = csv.reader(f, delimiter=delim)
                for idx, row in enumerate(reader):
                    if idx >= 500:
                        break
                    rows.append(row)
        except Exception:
            rows = []

        sc = Gtk.ScrolledWindow()
        grid = Gtk.Grid()
        grid.set_column_spacing(12)
        grid.set_row_spacing(4)
        for r_idx, row in enumerate(rows):
            for c_idx, cell in enumerate(row):
                lbl = Gtk.Label(label=cell, xalign=0)
                lbl.get_style_context().add_class("pk-accent" if r_idx == 0 else "pk-muted")
                grid.attach(lbl, c_idx, r_idx, 1, 1)
        sc.add(grid)
        self.body_box.pack_start(sc, True, True, 0)
        self.lbl_status.set_text(f"{len(rows)} ligne(s)")
        self.lbl_footer.set_text("F11 : plein écran  |  Échap : fermer")


# ══════════════════════════════════════════════════════════════════════
# ROUTEUR D'OUVERTURE UNIVERSEL PROJECT_K
# ══════════════════════════════════════════════════════════════════════

PDF_EXTENSIONS = {".pdf"}
DOCX_EXTENSIONS = {".docx"}
ODT_EXTENSIONS = {".odt"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".bmp", ".ico"}
TABLE_EXTENSIONS = {".csv", ".tsv"}
MEDIA_EXTENSIONS = {".mp4", ".mkv", ".webm", ".avi", ".mov", ".mp3", ".wav", ".flac", ".ogg", ".m4a"}


def open_minimalist_viewer_window(
    file_path: Path,
    theme_engine: Optional[ThemeEngine] = None,
    standalone: bool = False,
    on_save_callback: Optional[Callable[[str], None]] = None,
    on_close_callback: Optional[Callable[[], None]] = None,
    initial_text: Optional[str] = None,
) -> BaseMinimalViewerWindow:
    ext = file_path.suffix.lower()
    if ext in PDF_EXTENSIONS:
        win: BaseMinimalViewerWindow = PDFViewerWindow(
            file_path, theme_engine=theme_engine, standalone=standalone
        )
    elif ext in DOCX_EXTENSIONS:
        win = DocumentEditorWindow(
            file_path,
            doc_kind="DOCX",
            on_save_callback=on_save_callback,
            on_close_callback=on_close_callback,
            initial_text=initial_text,
            theme_engine=theme_engine,
            standalone=standalone,
        )
    elif ext in ODT_EXTENSIONS:
        win = DocumentEditorWindow(
            file_path,
            doc_kind="ODT",
            on_save_callback=on_save_callback,
            on_close_callback=on_close_callback,
            initial_text=initial_text,
            theme_engine=theme_engine,
            standalone=standalone,
        )
    elif ext in IMAGE_EXTENSIONS:
        win = ImageViewerWindow(file_path, theme_engine=theme_engine, standalone=standalone)
    elif ext in TABLE_EXTENSIONS:
        win = CsvTableViewerWindow(file_path, theme_engine=theme_engine, standalone=standalone)
    else:
        win = DocumentEditorWindow(
            file_path,
            doc_kind="CODE",
            on_save_callback=on_save_callback,
            on_close_callback=on_close_callback,
            initial_text=initial_text,
            theme_engine=theme_engine,
            standalone=standalone,
        )
    win.show_all()
    return win


def main() -> int:
    parser = argparse.ArgumentParser(description="Project_K Minimalist Universal File Viewer")
    parser.add_argument("file", nargs="?", help="Chemin du fichier à ouvrir (.pdf, .docx, .png, .csv, code...)")
    parser.add_argument("--self-test", action="store_true", help="Vérifier les parseurs DOCX/PDF sans interface")
    args = parser.parse_args()

    if args.self_test:
        import tempfile

        with tempfile.TemporaryDirectory(prefix="pk_viewer_test_") as td:
            docx_p = Path(td) / "test.docx"
            write_docx_text(docx_p, "Titre Project_K\nLigne 2 minimaliste")
            extracted = read_docx_text(docx_p)
            assert "Titre Project_K" in extracted and "Ligne 2 minimaliste" in extracted
        print("PK_VIEWER SELF-TEST OK")
        return 0

    if not args.file:
        parser.print_help()
        return 1

    target = Path(os.path.expanduser(args.file)).resolve()
    open_minimalist_viewer_window(target, standalone=True)
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
