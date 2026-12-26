#!/usr/bin/env python3
"""
Project_K — Application Centrale Ultra-Minimaliste & 100% Fonctionnelle.
Fonctionnalités :
  - Colonne gauche 100% éditable (épingler des dossiers OU des fichiers, renommer, changer cible, réordonner ↑/↓, supprimer)
  - Choix complet de l'application d'ouverture ("Ouvrir avec ▸" & "Toujours ouvrir les .ext avec ▸" + réglage global dans ⚙)
  - Navigation réelle complète dans tout le PC + Synchronisation bidirectionnelle temps-réel avec le Terminal Intégré
  - Switch de stockage par élément (LOCAL / SYNC / CLOUD)
  - Vraie transparence RGBA Cairo + Panneau Paramètres dédié (⚙ ou Ctrl+,)
"""

import argparse
import json
import math
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("Vte", "2.91")
from gi.repository import Gdk, GLib, Gtk, Pango, Vte

from app.ai_agent import ProjectKAIAgent
from app.pk_viewer import (
    PkHeaderBar,
    apply_saved_geometry,
    install_edge_resize,
    is_point_in_topbar_buttons,
    save_window_geometry,
)
from app.storage_engine import StorageEngine, VaultLockedError
from app.theme_engine import ThemeEngine, atomic_update_json, default_settings_dict


def _parse_int(
    value: Any,
    default: int,
    min_val: Optional[int] = None,
    max_val: Optional[int] = None,
) -> int:
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, float) and not math.isfinite(value):
        return default
    try:
        if isinstance(value, str):
            s = value.strip()
            if not s:
                return default
            parsed = int(s)
        else:
            parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if min_val is not None and parsed < min_val:
        return min_val if parsed > 0 else default
    if max_val is not None and parsed > max_val:
        return max_val
    return parsed


def _format_file_size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        kb = size / 1024.0
        return f"{kb:.0f} KB" if kb >= 100 else f"{kb:.1f} KB"
    if size < 1024 * 1024 * 1024:
        mb = size / (1024.0 * 1024.0)
        return f"{mb:.0f} MB" if mb >= 100 else f"{mb:.1f} MB"
    return f"{size / (1024.0 * 1024.0 * 1024.0):.2f} GB"


def _icon_name_for_item(name: str, is_dir: bool) -> str:
    if is_dir:
        return "folder-symbolic"
    ext = Path(name).suffix.lower()
    if ext in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".bmp", ".ico"):
        return "image-x-generic-symbolic"
    if ext in (".mp4", ".mkv", ".webm", ".avi", ".mov"):
        return "video-x-generic-symbolic"
    if ext in (".mp3", ".wav", ".flac", ".ogg", ".m4a"):
        return "audio-x-generic-symbolic"
    if ext in (".zip", ".tar", ".gz", ".xz", ".bz2", ".7z", ".rar", ".zst", ".deb"):
        return "package-x-generic-symbolic"
    return "text-x-generic-symbolic"


def _make_icon_label_box(
    icon_name: str,
    text: str,
    icon_css: str,
    pixel_size: int = 14,
    spacing: int = 7,
) -> Gtk.Box:
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=spacing)
    img = Gtk.Image.new_from_icon_name(icon_name, Gtk.IconSize.MENU)
    img.set_pixel_size(pixel_size)
    img.get_style_context().add_class(icon_css)
    box.pack_start(img, False, False, 0)

    lbl = Gtk.Label(label=text, xalign=0.0)
    lbl.set_ellipsize(Pango.EllipsizeMode.END)
    lbl.set_max_width_chars(1)
    lbl.set_hexpand(True)
    box.pack_start(lbl, True, True, 0)
    return box


class _SettingsGearIcon(Gtk.DrawingArea):
    """Icône engrenage Cairo nette (0 tofu, hérite de la couleur GTK du bouton parent)."""

    def __init__(self, size: int = 16) -> None:
        super().__init__()
        self._size = int(size)
        self.set_size_request(self._size, self._size)
        self.set_halign(Gtk.Align.CENTER)
        self.set_valign(Gtk.Align.CENTER)
        self.connect("draw", self._on_draw)

    def _on_draw(self, w_obj: Gtk.Widget, cr: cairo.Context) -> bool:
        import math

        w = max(10.0, float(w_obj.get_allocated_width() or self._size))
        h = max(10.0, float(w_obj.get_allocated_height() or self._size))
        cx, cy = w * 0.5, h * 0.5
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
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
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
        cr.restore()
        return False


def resolve_target_path_arg(raw: Optional[str]) -> Tuple[Optional[Path], Optional[Path]]:
    """Résout un chemin ou URI `file://` en `(dossier_cible, fichier_a_selectionner)`."""
    if not raw:
        return (None, None)
    text = str(raw).strip()
    if not text:
        return (None, None)
    if text.lower().startswith("file://"):
        parsed = urllib.parse.urlparse(text)
        text = urllib.parse.unquote(parsed.path or "")
        if not text:
            return (None, None)
    else:
        text = os.path.expanduser(text)
    try:
        p = Path(text)
        if p.is_dir():
            return (p.resolve(), None)
        if p.is_file():
            resolved = p.resolve()
            return (resolved.parent, resolved)
        if p.parent.is_dir():
            return (p.parent.resolve(), None)
    except OSError:
        return (None, None)
    return (None, None)


class ProjectKWindow(Gtk.Window):
    MODE_SHORT = {
        "local": "LOCAL",
        "synced": "SYNC",
        "cloud": "CLOUD",
    }

    def __init__(
        self,
        theme_engine: Optional[ThemeEngine] = None,
        storage_engine: Optional[StorageEngine] = None,
        ai_agent: Optional[ProjectKAIAgent] = None,
        start_timers: bool = True,
        spawn_shell: bool = True,
        export_on_init: bool = True,
        initial_path: Optional[Union[str, Path]] = None,
        select_path: Optional[Union[str, Path]] = None,
    ) -> None:
        super().__init__(title="project_k")
        gtk_settings = Gtk.Settings.get_default()
        if gtk_settings is not None:
            gtk_settings.set_property("gtk-application-prefer-dark-theme", True)
        self.set_decorated(True)
        self.set_resizable(True)

        self.theme_engine = theme_engine or ThemeEngine()
        apply_saved_geometry(self, self.theme_engine, "main_workspace", 1020, 680)
        self.storage_engine = storage_engine or StorageEngine()
        self.ai_agent = ai_agent or ProjectKAIAgent(self.theme_engine, self.storage_engine)

        compartments = self.storage_engine.get_compartments()
        self.active_compartment: str = compartments[0]["id"] if compartments else "home_ws"
        first_path = self.storage_engine.get_compartment_path(self.active_compartment)
        candidate_dir = first_path.parent if first_path.is_file() else first_path
        if not candidate_dir.exists() or not candidate_dir.is_dir():
            candidate_dir = self.storage_engine.root_dir
        self.current_dir: Path = candidate_dir.resolve()
        self.search_query: str = ""
        self.show_hidden: bool = bool(self.theme_engine.settings.get("show_hidden_files", False))

        self.clipboard_item: Optional[Tuple[Path, bool]] = None
        self.selected_item_path: Optional[Path] = None
        if initial_path is not None or select_path is not None:
            t_dir, t_sel = resolve_target_path_arg(str(initial_path) if initial_path is not None else None)
            if select_path is not None:
                sel_dir, sel_file = resolve_target_path_arg(str(select_path))
                if sel_file is not None:
                    t_sel = sel_file
                if t_dir is None and sel_dir is not None:
                    t_dir = sel_dir
            if t_dir is not None:
                self.current_dir = t_dir
            if t_sel is not None:
                self.selected_item_path = t_sel
                if t_sel.name.startswith("."):
                    self.show_hidden = True
        self._nav_history: List[Path] = [self.current_dir]
        self._nav_index: int = 0
        self.sort_by: str = "name"
        self.sort_desc: bool = False

        self.shell_pid: Optional[int] = None
        self._vte_shell_tmp_dir: Optional[tempfile.TemporaryDirectory[str]] = None
        self._vte_autoclear_hooked: bool = False
        self._last_dir_mtime: float = 0.0
        self._suppress_term_sync_until: float = 0.0
        self._is_fullscreen: bool = False
        self._save_paned_timer: Optional[int] = None
        self._suppress_paned_save: bool = False
        self._poll_timer_id: Optional[int] = None
        self._suppress_settings_callbacks: bool = False
        self._pending_ai_action_id: Optional[str] = None
        self._last_settings_mtime_ns: int = self._read_settings_mtime_ns()
        self._spawn_shell_enabled: bool = spawn_shell
        self._cached_bg_rgba: Tuple[float, float, float, float] = (0.04, 0.04, 0.04, 0.78)
        self._row_widgets: Dict[str, Gtk.Widget] = {}

        self.css_provider = Gtk.CssProvider()
        self._enable_rgba_transparency()
        self._apply_theme_css()
        if export_on_init:
            self.theme_engine.export_system_configs()
            self._record_own_settings_mtime()

        self._build_ui()
        self.connect("key-press-event", self._on_key_press)
        from app.pk_keynav import install_arrow_navigation

        install_arrow_navigation(self, on_focus_changed=self._on_arrow_focus_widget)
        self.connect("draw", self._on_window_draw)
        self.connect("window-state-event", self._on_window_state_event)
        self.connect("size-allocate", self._on_window_size_allocate)
        self.connect("destroy", self._on_window_destroy)

        self.refresh_all()
        if self.selected_item_path is not None:
            self._update_selected_row_style()
            target_sel_key = str(self.selected_item_path)

            def _focus_initial_selection() -> bool:
                row_w = self._row_widgets.get(target_sel_key)
                if row_w is not None and row_w.get_mapped():
                    parent = row_w.get_parent()
                    if parent is not None and parent.get_can_focus():
                        parent.grab_focus()
                    elif row_w.get_can_focus():
                        row_w.grab_focus()
                return False

            GLib.idle_add(_focus_initial_selection)
        self._sync_ai_pending_controls()
        if start_timers:
            self._poll_timer_id = GLib.timeout_add(600, self._poll_terminal_and_fs)

    def _read_settings_mtime_ns(self) -> int:
        try:
            return self.theme_engine.config_path.stat().st_mtime_ns
        except OSError:
            return 0

    def _record_own_settings_mtime(self) -> None:
        self._last_settings_mtime_ns = self._read_settings_mtime_ns()

    def _on_window_destroy(self, *_args: Any) -> None:
        save_window_geometry(self.theme_engine, "main_workspace", self, self._is_fullscreen)
        if self._poll_timer_id:
            try:
                GLib.source_remove(self._poll_timer_id)
            except Exception:
                pass
            self._poll_timer_id = None
        if self._save_paned_timer:
            try:
                GLib.source_remove(self._save_paned_timer)
            except Exception:
                pass
            self._save_paned_timer = None
        if self._vte_shell_tmp_dir is not None:
            try:
                self._vte_shell_tmp_dir.cleanup()
            except Exception:
                pass
            self._vte_shell_tmp_dir = None

    # --- Transparence RGBA Native (Cairo) ---
    def _enable_rgba_transparency(self) -> None:
        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual and screen.is_composited():
            self.set_visual(visual)
        self.set_app_paintable(True)

    def _refresh_cached_bg_rgba(self) -> None:
        theme = self.theme_engine.get_active_theme()
        r, g, b = theme["colors"]["bg_rgb"]
        opacity = self.theme_engine.get_opacity()
        self._cached_bg_rgba = (r / 255.0, g / 255.0, b / 255.0, opacity)

    def _on_window_draw(self, widget: Gtk.Widget, cr: cairo.Context) -> bool:
        r, g, b, opacity = self._cached_bg_rgba
        cr.save()
        cr.set_operator(cairo.OPERATOR_SOURCE)
        alloc = self.overlay.get_allocation() if (widget is self and hasattr(self, "overlay")) else None
        if widget is self and alloc is not None and alloc.width > 1 and alloc.height > 1:
            cr.set_source_rgba(0.0, 0.0, 0.0, 0.0)
            cr.paint()
            x0, y0 = float(alloc.x), float(alloc.y)
            x1, y1 = x0 + float(alloc.width), y0 + float(alloc.height)
            tb = self.get_titlebar()
            if tb is not None and tb.get_visible():
                tba = tb.get_allocation()
                if tba.width > 1 and tba.height > 1:
                    x0 = min(x0, float(tba.x))
                    y0 = min(y0, float(tba.y))
                    x1 = max(x1, float(tba.x + tba.width))
                    y1 = max(y1, float(tba.y + tba.height))
            cr.set_source_rgba(r, g, b, opacity)
            cr.rectangle(x0, y0, max(0.0, x1 - x0), max(0.0, y1 - y0))
            cr.fill()
        else:
            cr.set_source_rgba(r, g, b, opacity)
            cr.paint()
        cr.restore()
        return False

    def _apply_theme_css(self) -> None:
        self._refresh_cached_bg_rgba()
        css = self.theme_engine.build_gtk_css().encode("utf-8")
        self.css_provider.load_from_data(css)
        screen = Gdk.Screen.get_default()
        if screen:
            Gtk.StyleContext.add_provider_for_screen(
                screen,
                self.css_provider,
                Gtk.STYLE_PROVIDER_PRIORITY_USER,
            )
        self.queue_draw()

    # --- Construction de l'Interface Minimaliste ---
    def _build_ui(self) -> None:
        self.overlay = Gtk.Overlay()
        self.add(self.overlay)

        root_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        root_box.get_style_context().add_class("pk-frame")
        self.overlay.add(root_box)

        # 1. BARRE DE TITRE GTK NATIVE (Gtk.HeaderBar) — déplacement Wayland C natif comme GNOME
        self.topbar = PkHeaderBar()
        self.set_titlebar(self.topbar)
        install_edge_resize(self)

        self._topbar_spacer = Gtk.Box()
        self.topbar.set_custom_title(self._topbar_spacer)

        self.topbar_content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.topbar_content.set_hexpand(True)
        self.topbar_content.set_valign(Gtk.Align.CENTER)

        lbl_glyph = Gtk.Label(label="◈")
        lbl_glyph.set_valign(Gtk.Align.CENTER)
        lbl_glyph.get_style_context().add_class("pk-accent")
        self.topbar_content.pack_start(lbl_glyph, False, False, 3)

        self.lbl_path = Gtk.Label(label="", xalign=0)
        self.lbl_path.set_valign(Gtk.Align.CENTER)
        self.lbl_path.set_ellipsize(Pango.EllipsizeMode.START)
        self.lbl_path.set_max_width_chars(46)
        self.lbl_path.get_style_context().add_class("pk-accent")
        self.topbar_content.pack_start(self.lbl_path, True, True, 0)
        self.topbar.pack_start(self.topbar_content)

        self.win_controls_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.win_controls_box.set_valign(Gtk.Align.CENTER)

        self.lbl_status = Gtk.Label(label="", xalign=1)
        self.lbl_status.set_valign(Gtk.Align.CENTER)
        self.lbl_status.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_status.set_max_width_chars(30)
        self.lbl_status.set_margin_end(8)
        self.lbl_status.get_style_context().add_class("pk-muted")
        self.win_controls_box.pack_start(self.lbl_status, False, False, 0)

        self._ico_settings = _SettingsGearIcon(size=16)
        self.btn_settings = Gtk.Button()
        self.btn_settings.add(self._ico_settings)
        self.btn_settings.set_tooltip_text("Paramètres (Ctrl+,)")
        self.btn_settings.set_valign(Gtk.Align.CENTER)
        self.btn_settings.set_can_focus(False)
        self.btn_settings.get_style_context().add_class("pk-win-btn")
        self.btn_settings.connect("clicked", lambda *_: self.toggle_settings())
        self.win_controls_box.pack_start(self.btn_settings, False, False, 2)

        self.btn_minimize = Gtk.Button(label="−")
        self.btn_minimize.set_tooltip_text("Réduire")
        self.btn_minimize.set_valign(Gtk.Align.CENTER)
        self.btn_minimize.set_can_focus(False)
        self.btn_minimize.get_style_context().add_class("pk-win-btn")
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
        self.btn_fullscreen.set_tooltip_text("Plein écran (F11)")
        self.btn_fullscreen.set_valign(Gtk.Align.CENTER)
        self.btn_fullscreen.set_can_focus(False)
        self.btn_fullscreen.get_style_context().add_class("pk-win-btn")
        self.btn_fullscreen.connect("clicked", lambda *_: self.toggle_fullscreen())
        self.win_controls_box.pack_start(self.btn_fullscreen, False, False, 0)

        self.btn_close = Gtk.Button(label="×")
        self.btn_close.set_tooltip_text("Fermer")
        self.btn_close.set_valign(Gtk.Align.CENTER)
        self.btn_close.set_can_focus(False)
        self.btn_close.get_style_context().add_class("pk-win-close")
        self.btn_close.connect("clicked", lambda *_: self.close())
        self.win_controls_box.pack_start(self.btn_close, False, False, 0)

        self.topbar.pack_end(self.win_controls_box)

        # Emplacement de barre supérieure utilisé en mode plein écran (GTK3 masque le HeaderBar en fullscreen)
        self.fs_topbar_event = Gtk.EventBox()
        self.fs_topbar_event.set_visible_window(False)
        self.fs_topbar_event.connect("button-press-event", self._on_header_drag)
        self.fs_topbar_slot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        self.fs_topbar_slot.get_style_context().add_class("pk-topbar")
        self.fs_topbar_slot.get_style_context().add_class("pk-fs-topbar")
        self.fs_topbar_event.add(self.fs_topbar_slot)
        self.fs_topbar_event.set_no_show_all(True)
        self.fs_topbar_event.hide()
        root_box.pack_start(self.fs_topbar_event, False, False, 0)

        # 2. CORPS : DOUBLE PANED REDIMENSIONNABLE (Vertical: Explorateur/Terminal | Horizontal: Épinglés/Fichiers)
        self.vpaned = Gtk.Paned(orientation=Gtk.Orientation.VERTICAL)
        self.vpaned.set_wide_handle(False)
        self.vpaned.set_position(_parse_int(self.theme_engine.settings.get("vpaned_position"), 498, min_val=40, max_val=4000))
        self.vpaned.connect("notify::position", self._on_paned_position_changed)
        root_box.pack_start(self.vpaned, True, True, 0)

        self.hpaned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        self.hpaned.set_wide_handle(False)
        self.hpaned.set_position(_parse_int(self.theme_engine.settings.get("hpaned_position"), 175, min_val=40, max_val=4000))
        self.hpaned.connect("notify::position", self._on_paned_position_changed)
        self.hpaned.set_size_request(-1, 60)
        self.vpaned.pack1(self.hpaned, resize=True, shrink=True)

        # Colonne gauche minimaliste redimensionnable : épinglés (dossiers ou fichiers)
        sidebar_scroll = Gtk.ScrolledWindow()
        sidebar_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sidebar_scroll.set_size_request(110, 60)

        sidebar_event = Gtk.EventBox()
        sidebar_event.set_visible_window(False)
        sidebar_event.connect("button-press-event", self._on_sidebar_empty_press)

        sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        sidebar.get_style_context().add_class("pk-sidebar")
        sidebar_event.add(sidebar)
        sidebar_scroll.add(sidebar_event)
        self.hpaned.pack1(sidebar_scroll, resize=False, shrink=True)

        lbl_pins_hdr = Gtk.Label(label="ÉPINGLÉS", xalign=0)
        lbl_pins_hdr.get_style_context().add_class("pk-sidebar-header")
        sidebar.pack_start(lbl_pins_hdr, False, False, 0)

        self.comp_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        sidebar.pack_start(self.comp_list_box, True, True, 0)

        sep_trash = Gtk.Box()
        sep_trash.get_style_context().add_class("pk-sidebar-sep")
        sidebar.pack_end(sep_trash, False, False, 0)

        btn_trash = Gtk.Button()
        btn_trash.set_relief(Gtk.ReliefStyle.NONE)
        btn_trash.add(_make_icon_label_box("user-trash-symbolic", "corbeille", "pk-icon-file", pixel_size=13, spacing=6))
        btn_trash.get_style_context().add_class("pk-ghost")
        btn_trash.set_tooltip_text("Ouvrir la corbeille utilisateur (~/.local/share/Trash/files)")
        btn_trash.connect("clicked", lambda *_: self._open_trash_folder())
        sidebar.pack_end(btn_trash, False, False, 2)

        # Zone centrale redimensionnable : barre `❯` + liste des dossiers/fichiers
        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        content_box.get_style_context().add_class("pk-content")
        content_box.set_size_request(180, 60)
        self.hpaned.pack2(content_box, resize=True, shrink=True)

        # Barre de navigation rapide : historique ‹/› + fil d'Ariane cliquable + tri
        nav_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)

        self.btn_nav_back = Gtk.Button(label="‹")
        self.btn_nav_back.get_style_context().add_class("pk-ghost")
        self.btn_nav_back.set_tooltip_text("Dossier précédent (Alt+←)")
        self.btn_nav_back.connect("clicked", lambda *_: self.navigate_back())
        nav_bar.pack_start(self.btn_nav_back, False, False, 0)

        self.btn_nav_fwd = Gtk.Button(label="›")
        self.btn_nav_fwd.get_style_context().add_class("pk-ghost")
        self.btn_nav_fwd.set_tooltip_text("Dossier suivant (Alt+→)")
        self.btn_nav_fwd.connect("clicked", lambda *_: self.navigate_forward())
        nav_bar.pack_start(self.btn_nav_fwd, False, False, 0)

        self.breadcrumb_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        nav_bar.pack_start(self.breadcrumb_box, True, True, 2)

        self.btn_sort = Gtk.Button(label="tri: nom ↑")
        self.btn_sort.get_style_context().add_class("pk-tag")
        self.btn_sort.set_tooltip_text("Changer le tri (nom / taille / date)")
        self.btn_sort.connect("clicked", lambda *_: self._cycle_sort_mode())
        nav_bar.pack_end(self.btn_sort, False, False, 0)

        content_box.pack_start(nav_bar, False, False, 0)

        prompt_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        lbl_prompt = Gtk.Label(label="❯")
        lbl_prompt.get_style_context().add_class("pk-accent")
        prompt_row.pack_start(lbl_prompt, False, False, 0)

        self.omnibar = Gtk.Entry()
        self.omnibar.set_width_chars(12)
        self.omnibar.get_style_context().add_class("pk-minimal-entry")
        self.omnibar.set_placeholder_text("filtrer...  |  +fichier.txt  |  +dossier/  |  /chemin  |  ?commande IA")
        self.omnibar.connect("changed", self._on_omnibar_changed)
        self.omnibar.connect("activate", self._on_omnibar_activate)
        prompt_row.pack_start(self.omnibar, True, True, 0)
        content_box.pack_start(prompt_row, False, False, 0)

        self.ai_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.lbl_ai_reply = Gtk.Label(label="", xalign=0)
        self.lbl_ai_reply.set_line_wrap(True)
        self.lbl_ai_reply.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.lbl_ai_reply.set_max_width_chars(56)
        self.lbl_ai_reply.get_style_context().add_class("pk-muted")
        self.ai_bar.pack_start(self.lbl_ai_reply, True, True, 0)

        self.btn_cancel_ai = Gtk.Button(label="annuler")
        self.btn_cancel_ai.get_style_context().add_class("pk-tag")
        self.btn_cancel_ai.connect("clicked", self._on_cancel_ai)
        self.ai_bar.pack_end(self.btn_cancel_ai, False, False, 0)

        self.btn_confirm = Gtk.Button(label="confirmer")
        self.btn_confirm.get_style_context().add_class("pk-tag-active")
        self.btn_confirm.connect("clicked", self._on_confirm_ai)
        self.ai_bar.pack_end(self.btn_confirm, False, False, 0)
        self.ai_bar.set_no_show_all(True)
        self.ai_bar.hide()
        content_box.pack_start(self.ai_bar, False, False, 0)

        scroll_files = Gtk.ScrolledWindow()
        scroll_files.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll_files.set_hexpand(True)

        files_event_bg = Gtk.EventBox()
        files_event_bg.set_visible_window(False)
        files_event_bg.connect("button-press-event", self._on_empty_area_button_press)

        self.files_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        files_event_bg.add(self.files_box)
        scroll_files.add(files_event_bg)
        content_box.pack_start(scroll_files, True, True, 0)

        # 3. TERMINAL INTÉGRÉ PUR REDIMENSIONNABLE (VTE)
        term_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        term_wrap.get_style_context().add_class("pk-term-wrap")
        term_wrap.set_size_request(-1, 45)
        self.vpaned.pack2(term_wrap, resize=True, shrink=True)

        self.vte_term = Vte.Terminal()
        self.vte_term.set_size(40, 8)
        self.vte_term.set_scrollback_lines(4000)
        self.vte_term.set_font(Pango.FontDescription("Monospace 10"))
        self.vte_term.connect("key-press-event", self._on_vte_key_press)
        self.vte_term.connect("child-exited", self._on_vte_child_exited)
        self._apply_vte_colors()
        if self._spawn_shell_enabled:
            self._spawn_shell_in_vte()

        term_wrap.pack_start(self.vte_term, True, True, 0)

        bottom_grip_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.lbl_clipboard_hint = Gtk.Label(label="", xalign=0)
        self.lbl_clipboard_hint.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_clipboard_hint.set_max_width_chars(36)
        self.lbl_clipboard_hint.get_style_context().add_class("pk-muted")
        bottom_grip_row.pack_start(self.lbl_clipboard_hint, True, True, 4)

        resize_event = Gtk.EventBox()
        resize_event.set_visible_window(False)
        resize_event.connect("button-press-event", self._on_resize_grip_press)
        lbl_grip = Gtk.Label(label="◢")
        lbl_grip.set_tooltip_text("Redimensionner la fenêtre")
        lbl_grip.get_style_context().add_class("pk-muted")
        resize_event.add(lbl_grip)
        bottom_grip_row.pack_end(resize_event, False, False, 2)
        root_box.pack_end(bottom_grip_row, False, False, 0)

        # 4. PANNEAU DE PARAMÈTRES DÉDIÉ (⚙ ou Ctrl+,)
        self._build_settings_overlay()

    def _make_settings_section(self, title: str) -> Gtk.Box:
        sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        sec.get_style_context().add_class("pk-settings-section")
        lbl = Gtk.Label(label=title, xalign=0)
        lbl.get_style_context().add_class("pk-section-title")
        sec.pack_start(lbl, False, False, 0)
        return sec

    def _switch_settings_tab(self, tab_id: str) -> None:
        self.settings_stack.set_visible_child_name(tab_id)
        for tid, btn in self._settings_tab_buttons.items():
            ctx = btn.get_style_context()
            ctx.remove_class("pk-settings-tab")
            ctx.remove_class("pk-settings-tab-active")
            ctx.add_class("pk-settings-tab-active" if tid == tab_id else "pk-settings-tab")

    def _on_settings_backdrop_press(self, widget: Gtk.Widget, event: Gdk.EventButton) -> bool:
        if event.button == 1:
            self.toggle_settings(force=False)
            return True
        return False

    def _build_settings_overlay(self) -> None:
        self.settings_overlay = Gtk.EventBox()
        self.settings_overlay.set_visible_window(True)
        self.settings_overlay.get_style_context().add_class("pk-settings-backdrop")
        self.settings_overlay.connect("button-press-event", self._on_settings_backdrop_press)
        self.settings_overlay.set_no_show_all(True)
        self.settings_overlay.hide()

        card_event = Gtk.EventBox()
        card_event.set_visible_window(False)
        card_event.set_margin_top(16)
        card_event.set_margin_bottom(16)
        card_event.set_margin_start(24)
        card_event.set_margin_end(24)
        card_event.set_hexpand(True)
        card_event.set_vexpand(True)
        card_event.set_halign(Gtk.Align.FILL)
        card_event.set_valign(Gtk.Align.FILL)
        card_event.connect("button-press-event", lambda *_: True)

        card_shell = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        card_shell.get_style_context().add_class("pk-settings-card")
        card_event.add(card_shell)
        self.settings_overlay.add(card_event)

        # En-tête du panneau Paramètres
        s_top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        lbl_title = Gtk.Label(label="PARAMÈTRES // PROJECT_K", xalign=0)
        lbl_title.set_ellipsize(Pango.EllipsizeMode.END)
        lbl_title.get_style_context().add_class("pk-accent")
        s_top.pack_start(lbl_title, True, True, 0)

        btn_close_s = Gtk.Button(label="fermer [échap]")
        btn_close_s.get_style_context().add_class("pk-ghost")
        btn_close_s.connect("clicked", lambda *_: self.toggle_settings(force=False))
        s_top.pack_end(btn_close_s, False, False, 0)
        card_shell.pack_start(s_top, False, False, 0)

        # Barre d'onglets thématiques
        tabs_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        tabs_bar.get_style_context().add_class("pk-settings-tabs")
        self._settings_tab_buttons: Dict[str, Gtk.Button] = {}
        for tid, tlabel in [
            ("general", "Général"),
            ("cloud", "Cloud & Coffre"),
            ("ai", "Agent IA"),
            ("system", "Réseau & HUD"),
        ]:
            tb = Gtk.Button(label=tlabel)
            tb.get_style_context().add_class("pk-settings-tab")
            tb.connect("clicked", lambda _w, page_id=tid: self._switch_settings_tab(page_id))
            tabs_bar.pack_start(tb, False, False, 0)
            self._settings_tab_buttons[tid] = tb
        card_shell.pack_start(tabs_bar, False, False, 0)

        # Zone défilante unique entourant le Gtk.Stack
        self.settings_scroll = Gtk.ScrolledWindow()
        self.settings_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.settings_scroll.set_hexpand(True)
        self.settings_scroll.set_vexpand(True)

        self.settings_stack = Gtk.Stack()
        self.settings_stack.set_vhomogeneous(False)
        self.settings_stack.set_hhomogeneous(False)
        self.settings_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.settings_stack.set_transition_duration(120)
        self.settings_scroll.add(self.settings_stack)
        card_shell.pack_start(self.settings_scroll, True, True, 0)

        # ══════════════════════════════════════════════════════════════════════
        # ONGLET 1 : APPARENCE & FICHIERS
        # ══════════════════════════════════════════════════════════════════════
        page_general = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        page_general.set_margin_top(4)
        page_general.set_margin_bottom(4)
        page_general.set_margin_end(4)

        sec_look = self._make_settings_section("APPARENCE")
        row_op = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        lbl_op = Gtk.Label(label="Opacité des fenêtres (%)", xalign=0)
        lbl_op.set_ellipsize(Pango.EllipsizeMode.END)
        lbl_op.get_style_context().add_class("pk-muted")
        row_op.pack_start(lbl_op, True, True, 0)

        self.opacity_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 15, 100, 1)
        self.opacity_scale.set_draw_value(True)
        self.opacity_scale.set_size_request(180, -1)
        self.opacity_scale.set_value(int(round(self.theme_engine.get_opacity() * 100)))
        self.opacity_scale.connect("value-changed", self._on_opacity_changed)
        row_op.pack_end(self.opacity_scale, False, False, 0)
        sec_look.pack_start(row_op, False, False, 0)

        lbl_th = Gtk.Label(label="Thème visuel", xalign=0)
        lbl_th.get_style_context().add_class("pk-muted")
        sec_look.pack_start(lbl_th, False, False, 0)

        theme_flow = Gtk.FlowBox()
        theme_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        theme_flow.set_homogeneous(False)
        theme_flow.set_row_spacing(6)
        theme_flow.set_column_spacing(6)
        theme_flow.set_max_children_per_line(5)
        self.theme_buttons: Dict[str, Gtk.Button] = {}
        for tid, label in [
            ("monochrome-wireframe", "monochrome"),
            ("stealth-glass", "stealth"),
            ("neon-hud", "neon"),
            ("crimson-ember", "ember"),
            ("obsidian-slate", "slate"),
        ]:
            b = Gtk.Button(label=label)
            b.get_style_context().add_class("pk-tag")
            b.connect("clicked", self._on_theme_clicked, tid)
            theme_flow.add(b)
            self.theme_buttons[tid] = b
        sec_look.pack_start(theme_flow, False, False, 0)
        page_general.pack_start(sec_look, False, False, 0)

        sec_files = self._make_settings_section("EXPLORATEUR")
        row_hid = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        lbl_hid = Gtk.Label(label="Afficher les fichiers cachés (.dotfiles) [Ctrl+H]", xalign=0)
        lbl_hid.set_ellipsize(Pango.EllipsizeMode.END)
        lbl_hid.get_style_context().add_class("pk-muted")
        row_hid.pack_start(lbl_hid, True, True, 0)

        self.btn_toggle_hidden = Gtk.Button(label="OUI" if self.show_hidden else "NON")
        self.btn_toggle_hidden.get_style_context().add_class("pk-tag-active" if self.show_hidden else "pk-tag")
        self.btn_toggle_hidden.connect("clicked", lambda *_: self._toggle_hidden_files())
        row_hid.pack_end(self.btn_toggle_hidden, False, False, 0)
        sec_files.pack_start(row_hid, False, False, 0)

        row_open = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        lbl_open = Gtk.Label(label="Ouvrir fichiers texte / code par défaut", xalign=0)
        lbl_open.set_ellipsize(Pango.EllipsizeMode.END)
        lbl_open.get_style_context().add_class("pk-muted")
        row_open.pack_start(lbl_open, True, True, 0)

        self.opener_combo = Gtk.ComboBoxText()
        for cell in self.opener_combo.get_cells():
            if isinstance(cell, Gtk.CellRendererText):
                cell.set_property("ellipsize", Pango.EllipsizeMode.END)
                cell.set_property("max-width-chars", 28)
        self.opener_combo.set_size_request(180, -1)
        available_openers = self.storage_engine.get_available_openers()
        current_default_opener = self.storage_engine.get_default_text_opener()
        active_idx = 0
        for idx, (oid, olabel) in enumerate(available_openers):
            self.opener_combo.append(oid, olabel)
            if oid == current_default_opener:
                active_idx = idx
        self.opener_combo.set_active(active_idx)
        self.opener_combo.connect("changed", self._on_default_opener_changed)
        row_open.pack_end(self.opener_combo, False, False, 0)
        sec_files.pack_start(row_open, False, False, 0)
        page_general.pack_start(sec_files, False, False, 0)

        sec_pins = self._make_settings_section("ÉPINGLÉS (BARRE GAUCHE)")
        lbl_pins = Gtk.Label(label="Clic sur × pour retirer, ou clic droit dans la colonne de gauche.", xalign=0)
        lbl_pins.set_line_wrap(True)
        lbl_pins.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        lbl_pins.get_style_context().add_class("pk-muted")
        sec_pins.pack_start(lbl_pins, False, False, 0)

        self.settings_pins_box = Gtk.FlowBox()
        self.settings_pins_box.set_selection_mode(Gtk.SelectionMode.NONE)
        self.settings_pins_box.set_homogeneous(False)
        self.settings_pins_box.set_halign(Gtk.Align.START)
        self.settings_pins_box.set_row_spacing(4)
        self.settings_pins_box.set_column_spacing(4)
        self.settings_pins_box.set_max_children_per_line(6)
        sec_pins.pack_start(self.settings_pins_box, False, False, 0)

        row_comp = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.entry_new_comp = Gtk.Entry()
        self.entry_new_comp.set_width_chars(10)
        self.entry_new_comp.get_style_context().add_class("pk-minimal-entry")
        self.entry_new_comp.set_placeholder_text("nom:/chemin/dossier_ou_fichier")
        self.entry_new_comp.connect("activate", self._on_create_compartment)
        row_comp.pack_start(self.entry_new_comp, True, True, 0)

        btn_add_pin = Gtk.Button(label="ajouter")
        btn_add_pin.get_style_context().add_class("pk-tag")
        btn_add_pin.connect("clicked", lambda *_: self._on_create_compartment(self.entry_new_comp))
        row_comp.pack_end(btn_add_pin, False, False, 0)

        btn_pin_cur = Gtk.Button(label="+ dossier actuel")
        btn_pin_cur.get_style_context().add_class("pk-tag")
        btn_pin_cur.connect("clicked", self._on_pin_current_dir)
        row_comp.pack_end(btn_pin_cur, False, False, 0)
        sec_pins.pack_start(row_comp, False, False, 0)
        page_general.pack_start(sec_pins, False, False, 0)

        self.settings_stack.add_named(page_general, "general")

        # ══════════════════════════════════════════════════════════════════════
        # ONGLET 2 : CLOUD & COFFRE
        # ══════════════════════════════════════════════════════════════════════
        page_cloud = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        page_cloud.set_margin_top(4)
        page_cloud.set_margin_bottom(4)
        page_cloud.set_margin_end(4)

        sec_vault = self._make_settings_section("COFFRE-FORT & CHIFFREMENT (AEAD)")
        row_vault = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        lbl_vault = Gtk.Label(label="Master Password Cloud", xalign=0)
        lbl_vault.get_style_context().add_class("pk-muted")
        row_vault.pack_start(lbl_vault, False, False, 0)

        self.entry_master = Gtk.Entry()
        self.entry_master.set_width_chars(10)
        self.entry_master.set_visibility(False)
        self.entry_master.get_style_context().add_class("pk-minimal-entry")
        self.entry_master.set_placeholder_text("Mot de passe maître...")
        self.entry_master.connect("activate", self._on_unlock_master)
        row_vault.pack_start(self.entry_master, True, True, 0)

        btn_save_master = Gtk.Button(label="déverrouiller")
        btn_save_master.get_style_context().add_class("pk-tag")
        btn_save_master.connect("clicked", lambda *_: self._on_unlock_master(self.entry_master))
        row_vault.pack_end(btn_save_master, False, False, 0)
        sec_vault.pack_start(row_vault, False, False, 0)
        page_cloud.pack_start(sec_vault, False, False, 0)

        sec_gdrive = self._make_settings_section("GOOGLE DRIVE / RCLONE")
        self.lbl_cloud_state = Gtk.Label(label="Google Drive / Rclone", xalign=0)
        self.lbl_cloud_state.set_line_wrap(True)
        self.lbl_cloud_state.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.lbl_cloud_state.get_style_context().add_class("pk-muted")
        sec_gdrive.pack_start(self.lbl_cloud_state, False, False, 0)

        row_cloud_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.btn_connect_gdrive = Gtk.Button(label="connecter google drive")
        self.btn_connect_gdrive.get_style_context().add_class("pk-tag-active")
        self.btn_connect_gdrive.connect("clicked", self._on_connect_gdrive_clicked)
        row_cloud_btns.pack_start(self.btn_connect_gdrive, False, False, 0)

        btn_sync_cloud = Gtk.Button(label="synchroniser (pull/push)")
        btn_sync_cloud.get_style_context().add_class("pk-tag")
        btn_sync_cloud.connect("clicked", self._on_sync_cloud_clicked)
        row_cloud_btns.pack_start(btn_sync_cloud, False, False, 0)
        sec_gdrive.pack_start(row_cloud_btns, False, False, 0)
        page_cloud.pack_start(sec_gdrive, False, False, 0)

        self.settings_stack.add_named(page_cloud, "cloud")

        # ══════════════════════════════════════════════════════════════════════
        # ONGLET 3 : AGENT IA
        # ══════════════════════════════════════════════════════════════════════
        page_ai = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        page_ai.set_margin_top(4)
        page_ai.set_margin_bottom(4)
        page_ai.set_margin_end(4)

        sec_ai_main = self._make_settings_section("FOURNISSEUR & MODÈLE")
        grid_ai = Gtk.Grid()
        grid_ai.set_row_spacing(8)
        grid_ai.set_column_spacing(12)

        lbl_ai = Gtk.Label(label="Fournisseur IA", xalign=0)
        lbl_ai.get_style_context().add_class("pk-muted")
        self.provider_combo = Gtk.ComboBoxText()
        for p in ("gemini", "ollama", "openai"):
            self.provider_combo.append(p, p)
        self.provider_combo.connect("changed", self._on_provider_changed)
        grid_ai.attach(lbl_ai, 0, 0, 1, 1)
        grid_ai.attach(self.provider_combo, 1, 0, 1, 1)

        lbl_model = Gtk.Label(label="Modèle IA", xalign=0)
        lbl_model.get_style_context().add_class("pk-muted")
        self.entry_ai_model = Gtk.Entry()
        self.entry_ai_model.set_width_chars(12)
        self.entry_ai_model.set_hexpand(True)
        self.entry_ai_model.get_style_context().add_class("pk-minimal-entry")
        self.entry_ai_model.set_placeholder_text("gemini-helium / llama3.2 / gpt-4o-mini...")
        self.entry_ai_model.connect("activate", lambda *_: self._on_save_ai_settings())
        grid_ai.attach(lbl_model, 0, 1, 1, 1)
        grid_ai.attach(self.entry_ai_model, 1, 1, 1, 1)

        self.lbl_api_key = Gtk.Label(label="Clé API Gemini", xalign=0)
        self.lbl_api_key.get_style_context().add_class("pk-muted")
        row_key_in = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        row_key_in.set_hexpand(True)
        self.entry_api_key = Gtk.Entry()
        self.entry_api_key.set_width_chars(10)
        self.entry_api_key.set_visibility(False)
        self.entry_api_key.get_style_context().add_class("pk-minimal-entry")
        self.entry_api_key.set_placeholder_text("GEMINI_API_KEY...")
        self.entry_api_key.connect("activate", self._on_save_api_key)
        row_key_in.pack_start(self.entry_api_key, True, True, 0)

        btn_save_key = Gtk.Button(label="ok")
        btn_save_key.get_style_context().add_class("pk-tag")
        btn_save_key.connect("clicked", lambda *_: self._on_save_api_key(self.entry_api_key))
        row_key_in.pack_end(btn_save_key, False, False, 0)
        grid_ai.attach(self.lbl_api_key, 0, 2, 1, 1)
        grid_ai.attach(row_key_in, 1, 2, 1, 1)

        sec_ai_main.pack_start(grid_ai, False, False, 0)
        page_ai.pack_start(sec_ai_main, False, False, 0)

        sec_ai_urls = self._make_settings_section("ENDPOINTS LOCAUX / PERSONNALISÉS")
        grid_urls = Gtk.Grid()
        grid_urls.set_row_spacing(8)
        grid_urls.set_column_spacing(12)

        lbl_ollama = Gtk.Label(label="URL Ollama", xalign=0)
        lbl_ollama.get_style_context().add_class("pk-muted")
        self.entry_ollama_url = Gtk.Entry()
        self.entry_ollama_url.set_width_chars(12)
        self.entry_ollama_url.set_hexpand(True)
        self.entry_ollama_url.get_style_context().add_class("pk-minimal-entry")
        self.entry_ollama_url.set_placeholder_text("http://127.0.0.1:11434")
        self.entry_ollama_url.connect("activate", lambda *_: self._on_save_ai_settings())
        grid_urls.attach(lbl_ollama, 0, 0, 1, 1)
        grid_urls.attach(self.entry_ollama_url, 1, 0, 1, 1)

        lbl_openai_url = Gtk.Label(label="URL Base OpenAI", xalign=0)
        lbl_openai_url.get_style_context().add_class("pk-muted")
        self.entry_openai_base_url = Gtk.Entry()
        self.entry_openai_base_url.set_width_chars(12)
        self.entry_openai_base_url.set_hexpand(True)
        self.entry_openai_base_url.get_style_context().add_class("pk-minimal-entry")
        self.entry_openai_base_url.set_placeholder_text("https://api.openai.com/v1")
        self.entry_openai_base_url.connect("activate", lambda *_: self._on_save_ai_settings())
        grid_urls.attach(lbl_openai_url, 0, 1, 1, 1)
        grid_urls.attach(self.entry_openai_base_url, 1, 1, 1, 1)

        sec_ai_urls.pack_start(grid_urls, False, False, 0)

        row_ai_save = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.btn_save_ai = Gtk.Button(label="enregistrer IA")
        self.btn_save_ai.get_style_context().add_class("pk-tag-active")
        self.btn_save_ai.connect("clicked", lambda *_: self._on_save_ai_settings())
        row_ai_save.pack_end(self.btn_save_ai, False, False, 0)
        sec_ai_urls.pack_start(row_ai_save, False, False, 0)
        page_ai.pack_start(sec_ai_urls, False, False, 0)

        sec_ai_sec = self._make_settings_section("SÉCURITÉ")
        row_ai_confirm = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        lbl_ai_confirm = Gtk.Label(label="Confirmation obligatoire actions critiques IA", xalign=0)
        lbl_ai_confirm.set_ellipsize(Pango.EllipsizeMode.END)
        lbl_ai_confirm.get_style_context().add_class("pk-muted")
        row_ai_confirm.pack_start(lbl_ai_confirm, True, True, 0)
        self.btn_ai_confirm_critical = Gtk.Button(label="OUI")
        self.btn_ai_confirm_critical.get_style_context().add_class("pk-tag-active")
        self.btn_ai_confirm_critical.connect("clicked", lambda *_: self._on_toggle_ai_confirm_critical())
        row_ai_confirm.pack_end(self.btn_ai_confirm_critical, False, False, 0)
        sec_ai_sec.pack_start(row_ai_confirm, False, False, 0)
        page_ai.pack_start(sec_ai_sec, False, False, 0)

        self.settings_stack.add_named(page_ai, "ai")

        # ══════════════════════════════════════════════════════════════════════
        # ONGLET 4 : RÉSEAU & HUD
        # ══════════════════════════════════════════════════════════════════════
        page_system = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        page_system.set_margin_top(4)
        page_system.set_margin_bottom(4)
        page_system.set_margin_end(4)

        sec_net = self._make_settings_section("CIBLES RÉSEAU SSH / LAN")
        lbl_targets = Gtk.Label(label="Clic sur × pour retirer un hôte configuré.", xalign=0)
        lbl_targets.get_style_context().add_class("pk-muted")
        sec_net.pack_start(lbl_targets, False, False, 0)

        self.settings_targets_box = Gtk.FlowBox()
        self.settings_targets_box.set_selection_mode(Gtk.SelectionMode.NONE)
        self.settings_targets_box.set_homogeneous(False)
        self.settings_targets_box.set_halign(Gtk.Align.START)
        self.settings_targets_box.set_row_spacing(4)
        self.settings_targets_box.set_column_spacing(4)
        self.settings_targets_box.set_max_children_per_line(4)
        sec_net.pack_start(self.settings_targets_box, False, False, 0)

        grid_target = Gtk.Grid()
        grid_target.set_row_spacing(6)
        grid_target.set_column_spacing(6)

        self.entry_target_id = Gtk.Entry()
        self.entry_target_id.set_width_chars(8)
        self.entry_target_id.set_hexpand(True)
        self.entry_target_id.get_style_context().add_class("pk-minimal-entry")
        self.entry_target_id.set_placeholder_text("id (ex: nas)")

        self.entry_target_host = Gtk.Entry()
        self.entry_target_host.set_width_chars(10)
        self.entry_target_host.set_hexpand(True)
        self.entry_target_host.get_style_context().add_class("pk-minimal-entry")
        self.entry_target_host.set_placeholder_text("host / IP")

        self.entry_target_user = Gtk.Entry()
        self.entry_target_user.set_width_chars(7)
        self.entry_target_user.set_hexpand(True)
        self.entry_target_user.get_style_context().add_class("pk-minimal-entry")
        self.entry_target_user.set_placeholder_text("user")

        self.entry_target_port = Gtk.Entry()
        self.entry_target_port.set_width_chars(5)
        self.entry_target_port.get_style_context().add_class("pk-minimal-entry")
        self.entry_target_port.set_placeholder_text("22")

        self.entry_target_ssh_key = Gtk.Entry()
        self.entry_target_ssh_key.set_width_chars(12)
        self.entry_target_ssh_key.set_hexpand(True)
        self.entry_target_ssh_key.get_style_context().add_class("pk-minimal-entry")
        self.entry_target_ssh_key.set_placeholder_text("clé SSH (optionnel, ex: ~/.ssh/id_ed25519)")

        self.btn_add_target = Gtk.Button(label="+ ajouter hôte")
        self.btn_add_target.get_style_context().add_class("pk-tag-active")
        self.btn_add_target.connect("clicked", lambda *_: self._on_add_network_target())

        grid_target.attach(self.entry_target_id, 0, 0, 1, 1)
        grid_target.attach(self.entry_target_host, 1, 0, 1, 1)
        grid_target.attach(self.entry_target_user, 2, 0, 1, 1)
        grid_target.attach(self.entry_target_port, 3, 0, 1, 1)
        grid_target.attach(self.entry_target_ssh_key, 0, 1, 3, 1)
        grid_target.attach(self.btn_add_target, 3, 1, 1, 1)
        sec_net.pack_start(grid_target, False, False, 0)
        page_system.pack_start(sec_net, False, False, 0)

        sec_hud = self._make_settings_section("HUD & LOL FAST-SWITCH")
        row_hud_toggle = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        lbl_hud_lol = Gtk.Label(label="Activer LoL Fast-Switch (optionnel avec confirmation)", xalign=0)
        lbl_hud_lol.set_ellipsize(Pango.EllipsizeMode.END)
        lbl_hud_lol.get_style_context().add_class("pk-muted")
        row_hud_toggle.pack_start(lbl_hud_lol, True, True, 0)

        self.btn_lol_enabled = Gtk.Button(label="NON")
        self.btn_lol_enabled.get_style_context().add_class("pk-tag")
        self.btn_lol_enabled.connect("clicked", lambda *_: self._on_toggle_lol_enabled())
        row_hud_toggle.pack_end(self.btn_lol_enabled, False, False, 0)
        sec_hud.pack_start(row_hud_toggle, False, False, 0)

        grid_hud = Gtk.Grid()
        grid_hud.set_row_spacing(6)
        grid_hud.set_column_spacing(8)

        self.lol_mode_combo = Gtk.ComboBoxText()
        self.lol_mode_combo.set_hexpand(True)
        self.lol_mode_combo.append("efibootmgr", "efibootmgr")
        self.lol_mode_combo.append("moonlight", "moonlight")

        self.entry_lol_bootnum = Gtk.Entry()
        self.entry_lol_bootnum.set_width_chars(8)
        self.entry_lol_bootnum.set_hexpand(True)
        self.entry_lol_bootnum.get_style_context().add_class("pk-minimal-entry")
        self.entry_lol_bootnum.set_placeholder_text("BootNum (0001)")

        self.entry_lol_moonlight_host = Gtk.Entry()
        self.entry_lol_moonlight_host.set_width_chars(10)
        self.entry_lol_moonlight_host.set_hexpand(True)
        self.entry_lol_moonlight_host.get_style_context().add_class("pk-minimal-entry")
        self.entry_lol_moonlight_host.set_placeholder_text("Hôte Moonlight")

        self.entry_lol_moonlight_app = Gtk.Entry()
        self.entry_lol_moonlight_app.set_width_chars(10)
        self.entry_lol_moonlight_app.set_hexpand(True)
        self.entry_lol_moonlight_app.get_style_context().add_class("pk-minimal-entry")
        self.entry_lol_moonlight_app.set_placeholder_text("App Moonlight (Desktop)")

        grid_hud.attach(self.lol_mode_combo, 0, 0, 1, 1)
        grid_hud.attach(self.entry_lol_bootnum, 1, 0, 1, 1)
        grid_hud.attach(self.entry_lol_moonlight_host, 0, 1, 1, 1)
        grid_hud.attach(self.entry_lol_moonlight_app, 1, 1, 1, 1)
        sec_hud.pack_start(grid_hud, False, False, 0)

        row_hud_save = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.btn_save_hud = Gtk.Button(label="enregistrer HUD")
        self.btn_save_hud.get_style_context().add_class("pk-tag-active")
        self.btn_save_hud.connect("clicked", lambda *_: self._save_hud_settings())
        row_hud_save.pack_end(self.btn_save_hud, False, False, 0)
        sec_hud.pack_start(row_hud_save, False, False, 0)
        page_system.pack_start(sec_hud, False, False, 0)

        self.settings_stack.add_named(page_system, "system")

        self._switch_settings_tab("general")
        self._sync_ai_settings_widgets()
        self._sync_hud_settings_widgets()

        self.overlay.add_overlay(self.settings_overlay)

    # --- Terminal VTE & Synchronisation Bidirectionnelle ---
    def _apply_vte_colors(self) -> None:
        theme = self.theme_engine.get_active_theme()
        c = theme["colors"]
        r, gr, b = c["bg_rgb"]
        opacity = self.theme_engine.get_opacity()
        bg = Gdk.RGBA(r / 255.0, gr / 255.0, b / 255.0, max(0.30, opacity * 0.78))
        fg = Gdk.RGBA()
        fg.parse(c["fg"])
        self.vte_term.set_color_background(bg)
        self.vte_term.set_color_foreground(fg)

    def _prepare_vte_shell_spawn(self, shell: str) -> Tuple[List[str], List[str]]:
        """Configure le shell intégré pour auto-clear à chaque nouvelle commande (user ou app)."""
        shell_name = Path(shell).name.lower()
        if self._vte_shell_tmp_dir is not None:
            try:
                self._vte_shell_tmp_dir.cleanup()
            except Exception:
                pass
            self._vte_shell_tmp_dir = None

        env_map = os.environ.copy()
        env_map["TERM"] = "xterm-256color"
        env_map["COLORTERM"] = "truecolor"
        env_map["PK_NO_FETCH"] = "1"
        env_map["PK_EMBEDDED_TERM"] = "1"
        env_map.pop("KITTY_WINDOW_ID", None)

        if shell_name == "zsh":
            tmp_dir = tempfile.TemporaryDirectory(prefix="pk_vte_zsh_")
            self._vte_shell_tmp_dir = tmp_dir
            zdir = Path(tmp_dir.name)
            for rc in (".zshenv", ".zprofile", ".zlogin"):
                (zdir / rc).write_text(
                    f'_pk_o="${{_PK_ORIG_ZDOTDIR:-$HOME}}"\n'
                    f'[ -f "$_pk_o/{rc}" ] && source "$_pk_o/{rc}"\n',
                    encoding="utf-8",
                )
            (zdir / ".zshrc").write_text(
                '_pk_o="${_PK_ORIG_ZDOTDIR:-$HOME}"\n'
                'if [ -n "${_PK_ORIG_ZDOTDIR+x}" ]; then\n'
                '    export ZDOTDIR="$_PK_ORIG_ZDOTDIR"\n'
                'else\n'
                '    unset ZDOTDIR\n'
                'fi\n'
                'unset _PK_ORIG_ZDOTDIR\n'
                '[ -f "$_pk_o/.zshrc" ] && source "$_pk_o/.zshrc"\n'
                'unset _pk_o\n'
                '_pk_autoclear_preexec() { printf "\\033[2J\\033[3J\\033[H"; }\n'
                '_pk_clear_async_chpwd() { (( ${+_OMZ_ASYNC_OUTPUT} )) && _OMZ_ASYNC_OUTPUT=(); }\n'
                'autoload -Uz add-zsh-hook\n'
                'add-zsh-hook preexec _pk_autoclear_preexec\n'
                'add-zsh-hook chpwd _pk_clear_async_chpwd\n',
                encoding="utf-8",
            )
            orig_zdot = env_map.get("ZDOTDIR")
            if orig_zdot is not None:
                env_map["_PK_ORIG_ZDOTDIR"] = orig_zdot
            else:
                env_map.pop("_PK_ORIG_ZDOTDIR", None)
            env_map["ZDOTDIR"] = str(zdir)
            self._vte_autoclear_hooked = True
            return [shell], [f"{k}={v}" for k, v in env_map.items()]

        if shell_name == "bash":
            tmp_dir = tempfile.TemporaryDirectory(prefix="pk_vte_bash_")
            self._vte_shell_tmp_dir = tmp_dir
            rc_file = Path(tmp_dir.name) / ".bashrc"
            rc_file.write_text(
                '[ -f /etc/bash.bashrc ] && source /etc/bash.bashrc\n'
                '[ -f "$HOME/.bashrc" ] && source "$HOME/.bashrc"\n'
                '_pk_at_prompt=1\n'
                '_pk_autoclear_debug() {\n'
                '    if [ "${_pk_at_prompt:-0}" = "1" ]; then\n'
                '        case "$BASH_COMMAND" in\n'
                '            _pk_autoclear_prompt*) ;;\n'
                '            *)\n'
                '                _pk_at_prompt=0\n'
                '                printf "\\033[2J\\033[3J\\033[H"\n'
                '                ;;\n'
                '        esac\n'
                '    fi\n'
                '}\n'
                '_pk_autoclear_prompt() { _pk_at_prompt=1; }\n'
                'PROMPT_COMMAND="_pk_autoclear_prompt${PROMPT_COMMAND:+; $PROMPT_COMMAND}"\n'
                "trap '_pk_autoclear_debug' DEBUG\n",
                encoding="utf-8",
            )
            self._vte_autoclear_hooked = True
            return [shell, "--rcfile", str(rc_file)], [f"{k}={v}" for k, v in env_map.items()]

        if shell_name == "fish":
            self._vte_autoclear_hooked = True
            return [
                shell,
                "-C",
                'function _pk_autoclear --on-event fish_preexec; printf "\\e[2J\\e[3J\\e[H"; end',
            ], [f"{k}={v}" for k, v in env_map.items()]

        self._vte_autoclear_hooked = False
        return [shell], [f"{k}={v}" for k, v in env_map.items()]

    def _spawn_shell_in_vte(self) -> None:
        shell = os.environ.get("SHELL", "/bin/bash")
        start_dir = str(self.current_dir)
        argv, envv = self._prepare_vte_shell_spawn(shell)
        try:
            ok, pid = self.vte_term.spawn_sync(
                Vte.PtyFlags.DEFAULT,
                start_dir,
                argv,
                envv,
                GLib.SpawnFlags.DEFAULT,
                None,
                None,
            )
            if ok and pid:
                self.shell_pid = int(pid)
        except Exception:
            pass

    def _on_vte_key_press(self, widget: Gtk.Widget, event: Gdk.EventKey) -> bool:
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        shift = bool(event.state & Gdk.ModifierType.SHIFT_MASK)
        keyname = Gdk.keyval_name(event.keyval)
        if ctrl and shift and keyname in ("C", "c"):
            self.vte_term.copy_clipboard_format(Vte.Format.TEXT)
            return True
        if ctrl and shift and keyname in ("V", "v"):
            self.vte_term.paste_clipboard()
            return True
        return False

    def _on_vte_child_exited(self, *_args: Any) -> None:
        self.shell_pid = None

    def _get_shell_foreground_cwd(self) -> Optional[Path]:
        if self.shell_pid:
            try:
                target = os.readlink(f"/proc/{self.shell_pid}/cwd")
                return Path(target).resolve()
            except Exception:
                pass
        try:
            uri = self.vte_term.get_current_directory_uri()
            if uri:
                parsed = urllib.parse.urlparse(uri)
                if parsed.scheme == "file" and parsed.path:
                    return Path(urllib.parse.unquote(parsed.path)).resolve()
        except Exception:
            pass
        return None

    def _reload_external_settings(self) -> None:
        settings = self.theme_engine.load_settings()
        self.storage_engine.settings = self.storage_engine._load_settings()
        self.show_hidden = bool(settings.get("show_hidden_files", False))

        self._suppress_settings_callbacks = True
        try:
            self.opacity_scale.set_value(int(round(self.theme_engine.get_opacity() * 100)))
            self.btn_toggle_hidden.set_label("OUI" if self.show_hidden else "NON")
            ctx = self.btn_toggle_hidden.get_style_context()
            ctx.remove_class("pk-tag")
            ctx.remove_class("pk-tag-active")
            ctx.add_class("pk-tag-active" if self.show_hidden else "pk-tag")
            default_opener = self.storage_engine.get_default_text_opener()
            self.opener_combo.set_active_id(default_opener)
            self._sync_ai_settings_widgets()
            self._sync_hud_settings_widgets()
        finally:
            self._suppress_settings_callbacks = False
        self._apply_theme_css()
        self.queue_draw()

        self._apply_theme_css()
        self._apply_vte_colors()
        self.refresh_all()

    def _poll_terminal_and_fs(self) -> bool:
        import time

        cur_settings_mtime = self._read_settings_mtime_ns()
        if cur_settings_mtime and cur_settings_mtime != self._last_settings_mtime_ns:
            self._last_settings_mtime_ns = cur_settings_mtime
            self._reload_external_settings()

        now = time.time()
        if now >= self._suppress_term_sync_until:
            shell_cwd = self._get_shell_foreground_cwd()
            if shell_cwd and shell_cwd.exists() and shell_cwd.is_dir() and shell_cwd != self.current_dir:
                self.current_dir = shell_cwd
                self._sync_active_compartment_highlight()
                self._update_dir_mtime()
                self.refresh_all()

        try:
            mtime = self.current_dir.stat().st_mtime
            if self._last_dir_mtime and mtime != self._last_dir_mtime:
                self._last_dir_mtime = mtime
                self.refresh_files()
        except Exception:
            pass

        return True

    def _update_dir_mtime(self) -> None:
        try:
            self._last_dir_mtime = self.current_dir.stat().st_mtime
        except Exception:
            self._last_dir_mtime = 0.0

    def _sync_active_compartment_highlight(self) -> None:
        comps = [c for c in self.storage_engine.get_compartments() if not c.get("is_file")]
        for comp in comps:
            cpath = Path(comp["path"]).resolve()
            if self.current_dir == cpath:
                self.active_compartment = comp["id"]
                return
        best_id: Optional[str] = None
        best_len = -1
        for comp in comps:
            cpath = Path(comp["path"]).resolve()
            try:
                if self.current_dir.is_relative_to(cpath):
                    plen = len(str(cpath))
                    if plen > best_len:
                        best_len = plen
                        best_id = comp["id"]
            except Exception:
                continue
        if best_id is not None:
            self.active_compartment = best_id

    def navigate_to(
        self, target_dir: Path, sync_terminal: bool = True, record_history: bool = True
    ) -> None:
        import time

        resolved = target_dir.resolve()
        if not resolved.exists() or not resolved.is_dir():
            self._show_status_notice(f"dossier introuvable: {resolved}")
            return
        if record_history and (not self._nav_history or self._nav_history[self._nav_index] != resolved):
            self._nav_history = self._nav_history[: self._nav_index + 1]
            self._nav_history.append(resolved)
            if len(self._nav_history) > 64:
                self._nav_history = self._nav_history[-64:]
            self._nav_index = len(self._nav_history) - 1
        self.current_dir = resolved
        self._sync_active_compartment_highlight()
        self._update_dir_mtime()
        self.refresh_all()

        if sync_terminal:
            self._suppress_term_sync_until = time.time() + 0.9
            if self._vte_autoclear_hooked:
                cmd = f" cd {shlex.quote(str(resolved))}\n"
            else:
                cmd = f" cd {shlex.quote(str(resolved))} && clear\n"
            self.vte_term.feed_child(cmd.encode("utf-8"))

    def navigate_back(self) -> bool:
        if self._nav_index > 0:
            self._nav_index -= 1
            self.navigate_to(self._nav_history[self._nav_index], record_history=False)
            return True
        return False

    def navigate_forward(self) -> bool:
        if self._nav_index + 1 < len(self._nav_history):
            self._nav_index += 1
            self.navigate_to(self._nav_history[self._nav_index], record_history=False)
            return True
        return False

    def _cycle_sort_mode(self) -> None:
        order = [("name", False), ("name", True), ("size", True), ("mtime", True)]
        try:
            idx = order.index((self.sort_by, self.sort_desc))
        except ValueError:
            idx = -1
        self.sort_by, self.sort_desc = order[(idx + 1) % len(order)]
        labels = {
            ("name", False): "tri: nom ↑",
            ("name", True): "tri: nom ↓",
            ("size", True): "tri: taille ↓",
            ("mtime", True): "tri: date ↓",
        }
        self.btn_sort.set_label(labels.get((self.sort_by, self.sort_desc), "tri: nom ↑"))
        self.refresh_files()

    def _rebuild_breadcrumbs(self) -> None:
        if not hasattr(self, "breadcrumb_box"):
            return
        for ch in self.breadcrumb_box.get_children():
            self.breadcrumb_box.remove(ch)

        self.btn_nav_back.set_sensitive(self._nav_index > 0)
        self.btn_nav_fwd.set_sensitive(self._nav_index + 1 < len(self._nav_history))

        home = Path.home().resolve()
        cur = self.current_dir.resolve()
        segments: List[Tuple[str, Path]] = []
        if cur == home or cur.is_relative_to(home):
            rel_parts = cur.relative_to(home).parts
            segments.append(("~", home))
            acc = home
            for part in rel_parts:
                acc = acc / part
                segments.append((part, acc))
        else:
            segments.append(("/", Path("/")))
            acc = Path("/")
            for part in cur.parts[1:]:
                acc = acc / part
                segments.append((part, acc))

        # Limite à 4 segments affichés pour éviter tout débordement horizontal
        if len(segments) > 4:
            segments = [segments[0], ("…", segments[-4][1])] + segments[-3:]

        for idx, (label, path_target) in enumerate(segments):
            if idx > 0:
                sep = Gtk.Label(label="/")
                sep.get_style_context().add_class("pk-muted")
                self.breadcrumb_box.pack_start(sep, False, False, 0)
            is_last = idx == len(segments) - 1
            b = Gtk.Button(label=label if len(label) <= 18 else label[:16] + "…")
            b.set_relief(Gtk.ReliefStyle.NONE)
            b.set_tooltip_text(str(path_target))
            b.get_style_context().add_class("pk-accent" if is_last else "pk-ghost")
            b.connect("clicked", lambda *_, p=path_target: self.navigate_to(p))
            self.breadcrumb_box.pack_start(b, False, False, 0)
        self.breadcrumb_box.show_all()

    # --- Rafraîchissement de l'Interface ---
    def _sync_network_targets_widgets(self) -> None:
        if not hasattr(self, "settings_targets_box"):
            return
        for child in self.settings_targets_box.get_children():
            self.settings_targets_box.remove(child)
        for target in self.ai_agent.get_network_targets():
            tid = str(target.get("id", ""))
            host = str(target.get("host", ""))
            user = str(target.get("user", "")).strip()
            port = _parse_int(target.get("port"), 22, min_val=1, max_val=65535)
            user_prefix = f"{user}@" if user else ""
            btn = Gtk.Button(label=f"× {tid} ({user_prefix}{host}:{port})")
            btn.set_tooltip_text(f"Retirer la cible réseau {tid}")
            btn.get_style_context().add_class("pk-tag")
            btn.connect("clicked", self._on_remove_network_target_clicked, tid)
            self.settings_targets_box.add(btn)
        self.settings_targets_box.show_all()

    def refresh_all(self) -> None:
        active_theme = self.theme_engine.get_active_theme()["id"]
        for tid, btn in self.theme_buttons.items():
            ctx = btn.get_style_context()
            ctx.remove_class("pk-tag")
            ctx.remove_class("pk-tag-active")
            ctx.add_class("pk-tag-active" if tid == active_theme else "pk-tag")

        # 1. Colonne de gauche : Épinglés (dossiers ou fichiers)
        for child in self.comp_list_box.get_children():
            self.comp_list_box.remove(child)

        for child in self.settings_pins_box.get_children():
            self.settings_pins_box.remove(child)

        for comp in self.storage_engine.get_compartments():
            cid = comp["id"]
            cpath = Path(comp["path"]).resolve()
            is_file_pin = bool(comp.get("is_file"))
            target_exists = bool(comp.get("exists", True))
            is_current = (not is_file_pin) and (
                self.current_dir == cpath
                or (
                    cid == self.active_compartment
                    and str(self.current_dir).startswith(str(cpath) + "/")
                    and cid != "user_root"
                )
            )
            base_lbl = comp["name"] if is_file_pin else comp["name"].lower()
            pin_icon = (
                "dialog-warning-symbolic"
                if not target_exists
                else ("text-x-generic-symbolic" if is_file_pin else "folder-symbolic")
            )
            pin_icon_css = "pk-icon-dir" if (not is_file_pin and target_exists) else "pk-icon-file"
            btn = Gtk.Button()
            btn.set_relief(Gtk.ReliefStyle.NONE)
            btn.set_halign(Gtk.Align.FILL)
            btn.add(_make_icon_label_box(pin_icon, base_lbl, pin_icon_css, pixel_size=13, spacing=6))
            if target_exists:
                btn.set_tooltip_text(f"{comp['path']} (Clic droit pour modifier/retirer)")
            else:
                btn.set_tooltip_text(f"Cible introuvable: {comp['path']} (Clic droit pour modifier/retirer)")
            ctx = btn.get_style_context()
            ctx.add_class("pk-ghost-active" if is_current else "pk-ghost")
            btn.connect("clicked", self._on_compartment_selected, comp)
            btn.connect("button-press-event", self._on_sidebar_item_button_press, comp)
            self.comp_list_box.pack_start(btn, False, False, 0)

            # Tag dans le panneau Paramètres (⚙) pour retirer en 1 clic
            tag_btn = Gtk.Button(label=f"× {comp['name']}")
            tag_btn.set_tooltip_text(f"Retirer {comp['path']} des épinglés")
            tag_btn.get_style_context().add_class("pk-tag")
            tag_btn.connect("clicked", self._on_remove_pin_clicked, cid)
            self.settings_pins_box.add(tag_btn)

        self.comp_list_box.show_all()
        self.settings_pins_box.show_all()
        self._sync_network_targets_widgets()

        home_str = str(Path.home())
        cur_str = str(self.current_dir)
        pretty_path = "~" + cur_str[len(home_str) :] if cur_str.startswith(home_str) else cur_str
        self.lbl_path.set_text(pretty_path)
        self.lbl_path.set_tooltip_text(cur_str)

        bstat = self.storage_engine.get_backend_status()
        lock_state = "unlocked" if bstat["unlocked"] else "locked"
        cloud_tag = f"{bstat['configured_remote']}:ok" if bstat.get("remote_connected") else "cloud:local"
        status_txt = f"{cloud_tag}({bstat['vault_objects_count']}) • {lock_state}"
        self.lbl_status.set_text(status_txt)
        self.lbl_status.set_tooltip_text(status_txt)
        if hasattr(self, "lbl_cloud_state"):
            gdrive_display = str(self.storage_engine.gdrive_dir)
            if bstat.get("remote_connected"):
                self.lbl_cloud_state.set_text(f"Google Drive connecté ({bstat['configured_remote']}) • {gdrive_display}")
                self.btn_connect_gdrive.set_label("ouvrir google drive ✓")
            else:
                self.lbl_cloud_state.set_text("Rclone installé • Aucun Google Drive connecté")
                self.btn_connect_gdrive.set_label("connecter google drive")

        if self.clipboard_item:
            p, is_cut = self.clipboard_item
            op_lbl = "couper" if is_cut else "copier"
            self.lbl_clipboard_hint.set_text(f"presse-papiers ({op_lbl}): {p.name}  [Ctrl+V pour coller ici]")
        else:
            self.lbl_clipboard_hint.set_text("")

        self._rebuild_breadcrumbs()
        self.refresh_files()

    def _build_item_row(self, item: Dict[str, Any]) -> Gtk.EventBox:
        is_dir = bool(item["is_dir"])
        abs_path = str(item["abs_path"])

        row_event = Gtk.EventBox()
        row_event.set_visible_window(False)
        row_event.connect("button-press-event", self._on_item_button_press, item)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row.get_style_context().add_class("pk-row-dir" if is_dir else "pk-row-file")
        if self.selected_item_path is not None and str(self.selected_item_path) == abs_path:
            row.get_style_context().add_class("pk-row-selected")
        row_event.add(row)
        self._row_widgets[abs_path] = row

        icon_name = _icon_name_for_item(item["name"], is_dir)
        display_name = f"{item['name']}/" if is_dir else item["name"]
        btn_open = Gtk.Button()
        btn_open.set_relief(Gtk.ReliefStyle.NONE)
        btn_open.add(
            _make_icon_label_box(
                icon_name,
                display_name,
                "pk-icon-dir" if is_dir else "pk-icon-file",
                pixel_size=15 if is_dir else 14,
                spacing=8,
            )
        )
        btn_open.get_style_context().add_class("pk-item-dir" if is_dir else "pk-item-file")
        btn_open._pk_item_path = abs_path  # type: ignore[attr-defined]
        tip_extra = "Dossier" if is_dir else _format_file_size(int(item.get("size", 0)))
        btn_open.set_tooltip_text(f"{item['name']} — {tip_extra}\n{abs_path}")
        btn_open.connect("clicked", self._on_item_activated, item)
        btn_open.connect("button-press-event", self._on_item_button_press, item)
        row.pack_start(btn_open, True, True, 0)

        if is_dir:
            lbl_badge = Gtk.Label(label="DIR")
            lbl_badge.get_style_context().add_class("pk-badge-dir")
            lbl_badge.set_valign(Gtk.Align.CENTER)
            row.pack_start(lbl_badge, False, False, 4)
        else:
            lbl_sz = Gtk.Label(label=_format_file_size(int(item.get("size", 0))), xalign=1.0)
            lbl_sz.set_width_chars(9)
            lbl_sz.get_style_context().add_class("pk-size-col")
            row.pack_start(lbl_sz, False, False, 4)

        short_mode = self.MODE_SHORT.get(item["mode"], "LOCAL")
        btn_mode = Gtk.Button(label=short_mode)
        btn_mode.set_size_request(62, -1)
        btn_mode.get_style_context().add_class(
            "pk-tag-active" if item["mode"] in ("synced", "cloud") else "pk-tag"
        )
        btn_mode.connect("clicked", self._on_cycle_mode, abs_path)
        row.pack_end(btn_mode, False, False, 0)
        return row_event

    def refresh_files(self) -> None:
        self._update_dir_mtime()
        self._row_widgets.clear()
        for child in self.files_box.get_children():
            self.files_box.remove(child)

        if self.current_dir.parent != self.current_dir:
            up_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            up_row.get_style_context().add_class("pk-row-parent")
            btn_up = Gtk.Button()
            btn_up.set_relief(Gtk.ReliefStyle.NONE)
            btn_up.add(_make_icon_label_box("go-up-symbolic", "..  (dossier parent)", "pk-icon-file", pixel_size=14, spacing=8))
            btn_up.get_style_context().add_class("pk-ghost")
            btn_up.connect("clicked", lambda *_: self.navigate_to(self.current_dir.parent))
            up_row.pack_start(btn_up, True, True, 0)
            self.files_box.pack_start(up_row, False, False, 0)

        items = self.storage_engine.list_directory(
            self.current_dir, search_query=self.search_query, show_hidden=self.show_hidden
        )
        if not items:
            empty = Gtk.Label(label="dossier vide", xalign=0)
            empty.get_style_context().add_class("pk-muted")
            self.files_box.pack_start(empty, False, False, 8)
        else:
            def _sort_key(it: Dict[str, Any]) -> Any:
                if self.sort_by == "size":
                    return (int(it.get("size", 0)), str(it.get("name", "")).lower())
                if self.sort_by == "mtime":
                    try:
                        mt = Path(it["abs_path"]).stat().st_mtime
                    except OSError:
                        mt = 0.0
                    return (mt, str(it.get("name", "")).lower())
                return str(it.get("name", "")).lower()

            dirs = sorted((it for it in items if it["is_dir"]), key=_sort_key, reverse=self.sort_desc)
            files = sorted((it for it in items if not it["is_dir"]), key=_sort_key, reverse=self.sort_desc)

            if dirs:
                hdr_dirs = Gtk.Label(label=f"DOSSIERS ({len(dirs)})", xalign=0)
                hdr_dirs.get_style_context().add_class("pk-list-section")
                self.files_box.pack_start(hdr_dirs, False, False, 0)
                for item in dirs:
                    self.files_box.pack_start(self._build_item_row(item), False, False, 0)

            if files:
                hdr_files = Gtk.Label(label=f"FICHIERS ({len(files)})", xalign=0)
                hdr_files.get_style_context().add_class("pk-list-section")
                if dirs:
                    hdr_files.set_margin_top(6)
                self.files_box.pack_start(hdr_files, False, False, 0)
                for item in files:
                    self.files_box.pack_start(self._build_item_row(item), False, False, 0)

        self.files_box.show_all()

    # --- Gestion de la Colonne Gauche (Épinglés) ---
    def _get_item_mode(self, target: Path) -> str:
        resolved = target.resolve()
        if self.storage_engine._stub_path(resolved).exists():
            return "cloud"
        try:
            items = self.storage_engine.list_directory(
                resolved.parent, search_query=resolved.name, show_hidden=True
            )
            for it in items:
                if it.get("abs_path") == str(resolved):
                    return str(it.get("mode", "local"))
        except Exception:
            pass
        state = self.storage_engine._load_state()
        _, key = self.storage_engine._normalize_key(resolved)
        files_map = state.get("files") if isinstance(state, dict) else None
        entry_meta = files_map.get(key) if isinstance(files_map, dict) else None
        if isinstance(entry_meta, dict) and entry_meta.get("mode"):
            return str(entry_meta["mode"])
        gdrive_root = str(self.storage_engine.gdrive_dir.resolve())
        return "cloud" if str(resolved).startswith(gdrive_root) else "local"

    def _on_compartment_selected(self, btn: Optional[Gtk.Button], comp: Dict[str, Any]) -> None:
        self.active_compartment = comp["id"]
        target = Path(os.path.expanduser(comp["path"])).resolve()
        stub_exists = self.storage_engine._stub_path(target).exists()
        _, key = self.storage_engine._normalize_key(target)
        vault_exists = self.storage_engine._vault_target(key, ensure_parent=False).exists()
        if comp.get("is_file") or target.is_file() or stub_exists:
            if not target.exists() and not stub_exists and not vault_exists:
                self._show_status_notice(f"cible introuvable: {target}")
                return
            item_dict = {
                "name": target.name,
                "abs_path": str(target),
                "is_dir": False,
                "mode": self._get_item_mode(target),
            }
            self._open_file_with_configured_app(item_dict)
        else:
            if not target.exists() or not target.is_dir():
                self._show_status_notice(f"dossier introuvable: {target}")
                return
            self.navigate_to(target)

    def _on_sidebar_item_button_press(self, widget: Gtk.Widget, event: Gdk.EventButton, comp: Dict[str, Any]) -> bool:
        if event.button == 3:
            self._show_sidebar_context_menu(event, comp)
            return True
        return False

    def _open_trash_folder(self) -> None:
        trash_dir = Path.home() / ".local" / "share" / "Trash" / "files"
        trash_dir.mkdir(parents=True, exist_ok=True)
        self.navigate_to(trash_dir)

    def _on_sidebar_empty_press(self, widget: Gtk.Widget, event: Gdk.EventButton) -> bool:
        if event.button == 3:
            self._show_sidebar_context_menu(event, None)
            return True
        return False

    def _show_sidebar_context_menu(self, event: Gdk.EventButton, comp: Optional[Dict[str, Any]]) -> None:
        menu = Gtk.Menu()
        if comp is not None:
            cid = comp["id"]
            mi_ren = Gtk.MenuItem(label=f"renommer « {comp['name']} »...")
            mi_ren.connect("activate", lambda *_: self._prompt_edit_pin(comp, edit_path=False))
            menu.append(mi_ren)

            mi_path = Gtk.MenuItem(label="changer le dossier/fichier cible...")
            mi_path.connect("activate", lambda *_: self._prompt_edit_pin(comp, edit_path=True))
            menu.append(mi_path)

            mi_up = Gtk.MenuItem(label="monter (↑)")
            mi_up.connect(
                "activate",
                lambda *_: (
                    self.storage_engine.move_compartment(cid, -1),
                    self._record_own_settings_mtime(),
                    self.refresh_all(),
                ),
            )
            menu.append(mi_up)

            mi_down = Gtk.MenuItem(label="descendre (↓)")
            mi_down.connect(
                "activate",
                lambda *_: (
                    self.storage_engine.move_compartment(cid, 1),
                    self._record_own_settings_mtime(),
                    self.refresh_all(),
                ),
            )
            menu.append(mi_down)

            mi_rem = Gtk.MenuItem(label="retirer des épinglés (✕)")
            mi_rem.connect(
                "activate",
                lambda *_: (
                    self.storage_engine.remove_compartment(cid),
                    self._record_own_settings_mtime(),
                    self.refresh_all(),
                ),
            )
            menu.append(mi_rem)

            menu.append(Gtk.SeparatorMenuItem())

        mi_pin_cur = Gtk.MenuItem(label="+ épingler le dossier courant")
        mi_pin_cur.connect("activate", lambda *_: self._on_pin_current_dir(None))
        menu.append(mi_pin_cur)

        mi_pin_new = Gtk.MenuItem(label="+ épingler un autre dossier ou fichier...")
        mi_pin_new.connect("activate", lambda *_: self._prompt_add_pin())
        menu.append(mi_pin_new)

        menu.show_all()
        menu.popup_at_pointer(event)

    def _prompt_edit_pin(self, comp: Dict[str, Any], edit_path: bool = False) -> None:
        title = "changer la cible de l'épinglé" if edit_path else "renommer l'épinglé"
        dlg = Gtk.Dialog(title=title, transient_for=self, flags=0)
        dlg.add_buttons("annuler", Gtk.ResponseType.CANCEL, "valider", Gtk.ResponseType.OK)
        box = dlg.get_content_area()
        entry = Gtk.Entry()
        entry.set_text(comp["path"] if edit_path else comp["name"])
        entry.connect("activate", lambda *_: dlg.response(Gtk.ResponseType.OK))
        box.pack_start(entry, False, False, 8)
        dlg.show_all()
        if dlg.run() == Gtk.ResponseType.OK:
            val = entry.get_text().strip()
            if val:
                if edit_path:
                    self.storage_engine.update_compartment(comp["id"], new_path=val)
                else:
                    self.storage_engine.update_compartment(comp["id"], new_name=val)
                self._record_own_settings_mtime()
                self.refresh_all()
        dlg.destroy()

    def _prompt_add_pin(self) -> None:
        dlg = Gtk.Dialog(title="épingler un dossier ou fichier à gauche", transient_for=self, flags=0)
        dlg.add_buttons("annuler", Gtk.ResponseType.CANCEL, "épingler", Gtk.ResponseType.OK)
        box = dlg.get_content_area()
        box.set_spacing(6)
        entry_name = Gtk.Entry()
        entry_name.set_placeholder_text("Nom affiché à gauche (ex: notes, cours...)")
        entry_path = Gtk.Entry()
        entry_path.set_text(str(self.current_dir))
        entry_path.set_placeholder_text("Chemin du dossier ou fichier (ex: ~/Documents/notes.md)")
        entry_path.connect("activate", lambda *_: dlg.response(Gtk.ResponseType.OK))
        box.pack_start(entry_name, False, False, 4)
        box.pack_start(entry_path, False, False, 4)
        dlg.show_all()
        if dlg.run() == Gtk.ResponseType.OK:
            p = entry_path.get_text().strip()
            n = entry_name.get_text().strip() or Path(os.path.expanduser(p)).name
            if p and n:
                self.storage_engine.add_compartment(n, n, path=p)
                self._record_own_settings_mtime()
                self.refresh_all()
        dlg.destroy()

    def _on_remove_pin_clicked(self, btn: Optional[Gtk.Button], comp_id: str) -> None:
        self.storage_engine.remove_compartment(comp_id)
        self._record_own_settings_mtime()
        self.refresh_all()

    # --- Ouverture de Fichiers & Choix de l'Application ("Ouvrir avec...") ---
    def _on_item_activated(self, btn: Gtk.Button, item: Dict[str, Any]) -> None:
        target = Path(item["abs_path"])
        self.selected_item_path = target
        if item["is_dir"]:
            self.navigate_to(target)
        else:
            self._open_file_with_configured_app(item)

    def _open_file_with_configured_app(self, item: Dict[str, Any], force_opener: Optional[str] = None) -> None:
        target = Path(item["abs_path"])
        opener_id = (force_opener or self.storage_engine.get_opener_for_file(target)).strip()
        if opener_id == "builtin":
            self._open_text_editor(item)
            return
        if opener_id == "pk-view":
            self._open_pk_viewer(item)
            return
        try:
            action = self.storage_engine.launch_with_opener(target, opener_id)
        except (VaultLockedError, FileNotFoundError, ValueError, OSError, RuntimeError) as exc:
            self._show_status_notice(f"erreur ouverture: {exc}")
            return
        if action == "BUILTIN":
            self._open_text_editor(item)
        elif action is not None:
            # Exécution dans le terminal intégré (ex: term:nvim, term:vim, term:nano)
            self.vte_term.grab_focus()
            self.vte_term.feed_child(action.encode("utf-8"))

    def _open_pk_viewer(self, item: Dict[str, Any]) -> None:
        from app.pk_viewer import open_minimalist_viewer_window, write_docx_text

        target = Path(item["abs_path"])
        stub = self.storage_engine._stub_path(target)
        was_cloud_only = stub.exists() and not target.exists()
        try:
            local_p = self.storage_engine.ensure_local_for_open(target)
        except Exception as exc:
            self._show_status_notice(f"erreur ouverture: {exc}")
            return

        def on_save(new_text: str) -> None:
            if local_p.suffix.lower() == ".docx":
                write_docx_text(local_p, new_text)
                if was_cloud_only:
                    self.storage_engine.set_item_mode(local_p, "cloud")
            else:
                self.storage_engine.write_file_content(local_p, new_text)
            self.refresh_all()

        def on_close() -> None:
            if was_cloud_only and local_p.exists():
                try:
                    self.storage_engine.set_item_mode(local_p, "cloud")
                except Exception:
                    pass
                self.refresh_all()

        open_minimalist_viewer_window(
            local_p,
            theme_engine=self.theme_engine,
            standalone=False,
            on_save_callback=on_save,
            on_close_callback=on_close,
        )

    def _update_selected_row_style(self) -> None:
        sel = str(self.selected_item_path) if self.selected_item_path is not None else ""
        for path_key, row_widget in self._row_widgets.items():
            ctx = row_widget.get_style_context()
            if path_key == sel:
                ctx.add_class("pk-row-selected")
            else:
                ctx.remove_class("pk-row-selected")

    def _on_item_button_press(self, widget: Gtk.Widget, event: Gdk.EventButton, item: Dict[str, Any]) -> bool:
        self.selected_item_path = Path(item["abs_path"])
        self._update_selected_row_style()
        if event.button == 3:
            self._show_context_menu(event, item)
            return True
        return False

    def _on_empty_area_button_press(self, widget: Gtk.Widget, event: Gdk.EventButton) -> bool:
        if event.button == 3:
            self._show_context_menu(event, None)
            return True
        return False

    def _set_default_other_opener(self, opener_id: str) -> None:
        clean = (opener_id or "").strip()

        def _apply(data: Dict[str, Any]) -> None:
            cfg = data.get("file_openers")
            if not isinstance(cfg, dict):
                cfg = {"default_text": "builtin", "default_other": "xdg-open", "extensions": {}, "files": {}}
                data["file_openers"] = cfg
            cfg["default_other"] = clean

        self.theme_engine.settings = atomic_update_json(
            self.theme_engine.config_path,
            _apply,
            default_factory=default_settings_dict,
        )
        self.storage_engine.settings = self.storage_engine._load_settings()
        self._record_own_settings_mtime()

    def _set_file_opener_and_open(self, item: Dict[str, Any], opener_id: str) -> None:
        p = Path(item["abs_path"])
        self.storage_engine.set_file_opener(p, opener_id)
        self._record_own_settings_mtime()
        self._show_status_notice(f"{p.name} -> {opener_id}")
        self._open_file_with_configured_app(item, force_opener=opener_id)

    def _reset_file_opener(self, item: Dict[str, Any]) -> None:
        p = Path(item["abs_path"])
        self.storage_engine.set_file_opener(p, "")
        self._record_own_settings_mtime()
        self._show_status_notice(f"association réinitialisée: {p.name}")

    def _reset_extension_opener(self, ext: str) -> None:
        self.storage_engine.set_extension_opener(ext, "")
        self._record_own_settings_mtime()
        self._show_status_notice(f"association réinitialisée: {ext}")

    def _build_context_menu(self, item: Optional[Dict[str, Any]]) -> Gtk.Menu:
        menu = Gtk.Menu()

        if item is not None:
            p = Path(item["abs_path"])
            if item["is_dir"]:
                mi_enter = Gtk.MenuItem(label="ouvrir le dossier")
                mi_enter.connect("activate", lambda *_: self.navigate_to(p))
                menu.append(mi_enter)
            else:
                current_opener = self.storage_engine.get_opener_for_file(p)
                mi_open = Gtk.MenuItem(label=f"ouvrir ({current_opener})")
                mi_open.connect("activate", lambda *_: self._open_file_with_configured_app(item))
                menu.append(mi_open)

                # Sous-menu 1 : "ouvrir avec ▸"
                mi_open_with = Gtk.MenuItem(label="ouvrir avec ▸")
                sub_open = Gtk.Menu()
                for oid, olabel in self.storage_engine.get_available_openers():
                    mi_app = Gtk.MenuItem(label=olabel)
                    mi_app.connect("activate", lambda _w, app_id=oid: self._open_file_with_configured_app(item, app_id))
                    sub_open.append(mi_app)

                sub_open.append(Gtk.SeparatorMenuItem())
                mi_custom_once = Gtk.MenuItem(label="commande personnalisée...")
                mi_custom_once.connect("activate", lambda *_: self._prompt_custom_opener(item, scope="once"))
                sub_open.append(mi_custom_once)

                mi_open_with.set_submenu(sub_open)
                menu.append(mi_open_with)

                # Sous-menu 2 : "toujours ouvrir ce fichier avec ▸" (per-file)
                mi_always_file = Gtk.MenuItem(label="toujours ouvrir ce fichier avec ▸")
                sub_file = Gtk.Menu()
                for oid, olabel in self.storage_engine.get_available_openers():
                    mi_fapp = Gtk.MenuItem(label=olabel)
                    mi_fapp.connect("activate", lambda _w, app_id=oid: self._set_file_opener_and_open(item, app_id))
                    sub_file.append(mi_fapp)
                sub_file.append(Gtk.SeparatorMenuItem())
                mi_custom_file = Gtk.MenuItem(label="commande personnalisée pour ce fichier...")
                mi_custom_file.connect("activate", lambda *_: self._prompt_custom_opener(item, scope="file"))
                sub_file.append(mi_custom_file)
                mi_reset_file = Gtk.MenuItem(label="réinitialiser l'association du fichier")
                mi_reset_file.connect("activate", lambda *_: self._reset_file_opener(item))
                sub_file.append(mi_reset_file)
                mi_always_file.set_submenu(sub_file)
                menu.append(mi_always_file)

                # Sous-menu 3 : "toujours ouvrir les .ext / texte / binaires avec ▸"
                ext = p.suffix.lower()
                is_text = self.storage_engine.is_text_file(p)
                if ext:
                    ext_label = f"toujours ouvrir les « {ext} » avec ▸"
                    custom_scope = "ext"
                elif is_text:
                    ext_label = "toujours ouvrir les fichiers texte avec ▸"
                    custom_scope = "default_text"
                else:
                    ext_label = "toujours ouvrir les fichiers binaires/autres avec ▸"
                    custom_scope = "default_other"

                mi_always = Gtk.MenuItem(label=ext_label)
                sub_always = Gtk.Menu()
                for oid, olabel in self.storage_engine.get_available_openers():
                    mi_def = Gtk.MenuItem(label=olabel)
                    mi_def.connect(
                        "activate",
                        lambda _w, app_id=oid, file_ext=ext, txt_flag=is_text: self._set_default_opener_and_open(
                            item, file_ext, app_id, is_text=txt_flag
                        ),
                    )
                    sub_always.append(mi_def)

                sub_always.append(Gtk.SeparatorMenuItem())
                mi_custom_def = Gtk.MenuItem(label="commande personnalisée par défaut...")
                mi_custom_def.connect("activate", lambda *_: self._prompt_custom_opener(item, scope=custom_scope))
                sub_always.append(mi_custom_def)
                if ext:
                    mi_reset_ext = Gtk.MenuItem(label=f"réinitialiser l'association « {ext} »")
                    mi_reset_ext.connect("activate", lambda *_, file_ext=ext: self._reset_extension_opener(file_ext))
                    sub_always.append(mi_reset_ext)

                mi_always.set_submenu(sub_always)
                menu.append(mi_always)

            # Épingler / Désépingler de la colonne de gauche (fonctionne pour les dossiers ET les fichiers !)
            existing_pin_id = self.storage_engine.is_pinned(p)
            if existing_pin_id:
                mi_unpin = Gtk.MenuItem(label="retirer des épinglés à gauche (✕)")
                mi_unpin.connect(
                    "activate",
                    lambda *_: (
                        self.storage_engine.remove_compartment(existing_pin_id),
                        self._record_own_settings_mtime(),
                        self.refresh_all(),
                    ),
                )
                menu.append(mi_unpin)
            else:
                mi_pin = Gtk.MenuItem(label="épingler à gauche")
                mi_pin.connect(
                    "activate",
                    lambda *_: (
                        self.storage_engine.add_compartment(p.stem or p.name, p.name, path=str(p)),
                        self._record_own_settings_mtime(),
                        self.refresh_all(),
                    ),
                )
                menu.append(mi_pin)

            menu.append(Gtk.SeparatorMenuItem())

            mi_rename = Gtk.MenuItem(label="renommer [F2]")
            mi_rename.connect("activate", lambda *_: self._prompt_rename(p))
            menu.append(mi_rename)

            mi_copy = Gtk.MenuItem(label="copier [Ctrl+C]")
            mi_copy.connect("activate", lambda *_: self._set_clipboard(p, is_cut=False))
            menu.append(mi_copy)

            mi_cut = Gtk.MenuItem(label="couper [Ctrl+X]")
            mi_cut.connect("activate", lambda *_: self._set_clipboard(p, is_cut=True))
            menu.append(mi_cut)

            mi_del = Gtk.MenuItem(label="supprimer (corbeille) [Suppr]")
            mi_del.connect("activate", lambda *_: self._delete_path(p))
            menu.append(mi_del)

            menu.append(Gtk.SeparatorMenuItem())

        if self.clipboard_item is not None:
            mi_paste = Gtk.MenuItem(label=f"coller ici ({self.clipboard_item[0].name}) [Ctrl+V]")
            mi_paste.connect("activate", lambda *_: self._paste_clipboard_here())
            menu.append(mi_paste)

        mi_new_file = Gtk.MenuItem(label="nouveau fichier")
        mi_new_file.connect("activate", lambda *_: self._prompt_new_item(is_dir=False))
        menu.append(mi_new_file)

        mi_new_dir = Gtk.MenuItem(label="nouveau dossier")
        mi_new_dir.connect("activate", lambda *_: self._prompt_new_item(is_dir=True))
        menu.append(mi_new_dir)

        mi_hid = Gtk.MenuItem(
            label="masquer les fichiers cachés" if self.show_hidden else "afficher les fichiers cachés [Ctrl+H]"
        )
        mi_hid.connect("activate", lambda *_: self._toggle_hidden_files())
        menu.append(mi_hid)

        return menu

    def _show_context_menu(self, event: Gdk.EventButton, item: Optional[Dict[str, Any]]) -> None:
        menu = self._build_context_menu(item)
        menu.show_all()
        menu.popup_at_pointer(event)

    def _set_default_opener_and_open(
        self, item: Dict[str, Any], ext: str, opener_id: str, is_text: Optional[bool] = None
    ) -> None:
        p = Path(item["abs_path"])
        if ext:
            self.storage_engine.set_extension_opener(ext, opener_id)
            self._record_own_settings_mtime()
            self._show_status_notice(f"{ext} -> {opener_id}")
        else:
            txt_flag = self.storage_engine.is_text_file(p) if is_text is None else is_text
            if txt_flag:
                self.storage_engine.set_default_text_opener(opener_id)
                self._record_own_settings_mtime()
                self._show_status_notice(f"défaut texte -> {opener_id}")
            else:
                self._set_default_other_opener(opener_id)
                self._show_status_notice(f"défaut binaire/autre -> {opener_id}")
        self._open_file_with_configured_app(item, force_opener=opener_id)

    def _prompt_custom_opener(
        self,
        item: Dict[str, Any],
        remember_for_ext: bool = False,
        scope: Optional[str] = None,
    ) -> None:
        p = Path(item["abs_path"])
        ext = p.suffix.lower()
        is_text = self.storage_engine.is_text_file(p)
        resolved_scope = scope or (("ext" if ext else ("default_text" if is_text else "default_other")) if remember_for_ext else "once")
        dlg = Gtk.Dialog(title="ouvrir avec une commande personnalisée", transient_for=self, flags=0)
        dlg.add_buttons("annuler", Gtk.ResponseType.CANCEL, "ouvrir", Gtk.ResponseType.OK)
        box = dlg.get_content_area()
        box.set_spacing(6)
        lbl = Gtk.Label(
            label="Commande (ex: code, term:nvim, mpv, ou commande avec %f) :",
            xalign=0,
        )
        entry = Gtk.Entry()
        entry.set_placeholder_text("ex: code  ou  term:nvim  ou  gimp %f")
        entry.connect("activate", lambda *_: dlg.response(Gtk.ResponseType.OK))
        box.pack_start(lbl, False, False, 4)
        box.pack_start(entry, False, False, 4)
        dlg.show_all()
        if dlg.run() == Gtk.ResponseType.OK:
            cmd = entry.get_text().strip()
            if cmd:
                if resolved_scope == "file":
                    self.storage_engine.set_file_opener(p, cmd)
                    self._record_own_settings_mtime()
                elif resolved_scope == "ext" and ext:
                    self.storage_engine.set_extension_opener(ext, cmd)
                    self._record_own_settings_mtime()
                elif resolved_scope == "default_text":
                    self.storage_engine.set_default_text_opener(cmd)
                    self._record_own_settings_mtime()
                elif resolved_scope == "default_other":
                    self._set_default_other_opener(cmd)
                self._open_file_with_configured_app(item, force_opener=cmd)
        dlg.destroy()

    def _set_clipboard(self, path: Path, is_cut: bool) -> None:
        self.clipboard_item = (path, is_cut)
        self.refresh_all()

    def _paste_clipboard_here(self) -> None:
        if not self.clipboard_item:
            return
        src, is_cut = self.clipboard_item
        try:
            self.storage_engine.paste_item(src, self.current_dir, is_cut=is_cut)
            if is_cut:
                self.clipboard_item = None
            self.refresh_all()
        except Exception as e:
            self._show_status_notice(f"erreur collage: {e}")

    def _delete_path(self, path: Path) -> None:
        try:
            self.storage_engine.delete_item(path)
            self._show_status_notice(f"déplacé vers la corbeille: {path.name}")
            self.refresh_all()
        except Exception as e:
            self._show_status_notice(f"erreur suppression: {e}")

    def _prompt_rename(self, path: Path) -> None:
        dlg = Gtk.Dialog(title="renommer", transient_for=self, flags=0)
        dlg.add_buttons("annuler", Gtk.ResponseType.CANCEL, "valider", Gtk.ResponseType.OK)
        box = dlg.get_content_area()
        entry = Gtk.Entry()
        entry.set_text(path.name)
        entry.connect("activate", lambda *_: dlg.response(Gtk.ResponseType.OK))
        box.pack_start(entry, False, False, 8)
        dlg.show_all()
        if dlg.run() == Gtk.ResponseType.OK:
            new_name = entry.get_text().strip()
            if new_name and new_name != path.name:
                try:
                    self.storage_engine.rename_item(path, new_name)
                    self.refresh_all()
                except Exception as e:
                    self._show_status_notice(f"erreur: {e}")
        dlg.destroy()

    def _prompt_new_item(self, is_dir: bool = False) -> None:
        title = "nouveau dossier" if is_dir else "nouveau fichier"
        dlg = Gtk.Dialog(title=title, transient_for=self, flags=0)
        dlg.add_buttons("annuler", Gtk.ResponseType.CANCEL, "créer", Gtk.ResponseType.OK)
        box = dlg.get_content_area()
        entry = Gtk.Entry()
        entry.set_placeholder_text("nom...")
        entry.connect("activate", lambda *_: dlg.response(Gtk.ResponseType.OK))
        box.pack_start(entry, False, False, 8)
        dlg.show_all()
        if dlg.run() == Gtk.ResponseType.OK:
            name = entry.get_text().strip()
            if name:
                if is_dir:
                    self.storage_engine.create_folder(self.current_dir, name)
                else:
                    self.storage_engine.create_file_in_dir(self.current_dir, name, "")
                self.refresh_all()
        dlg.destroy()

    def _open_text_editor(self, item: Dict[str, Any]) -> None:
        target = Path(item["abs_path"])
        stub = self.storage_engine._stub_path(target)
        was_cloud_only = stub.exists() and not target.exists()
        stub_backup: Optional[bytes] = None
        if was_cloud_only:
            try:
                stub_backup = stub.read_bytes()
            except OSError:
                stub_backup = None
        try:
            content = self.storage_engine.read_file_content(item["abs_path"])
        except Exception as e:
            self._show_status_notice(f"erreur lecture: {e}")
            return

        dlg = Gtk.Dialog(title=item["name"], transient_for=self, flags=0)
        dlg.set_decorated(False)
        dlg.set_app_paintable(True)
        screen = dlg.get_screen()
        if screen is not None:
            vis = screen.get_rgba_visual()
            if vis is not None and screen.is_composited():
                dlg.set_visual(vis)
        dlg.connect("draw", self._on_window_draw)
        dlg.get_style_context().add_class("pk-frame")
        dlg.add_buttons("fermer", Gtk.ResponseType.CLOSE, "sauvegarder", Gtk.ResponseType.OK)
        dlg.set_default_size(640, 440)
        box = dlg.get_content_area()
        sc = Gtk.ScrolledWindow()
        tv = Gtk.TextView()
        tv.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        buf = tv.get_buffer()
        buf.set_text(content)
        sc.add(tv)
        box.pack_start(sc, True, True, 4)
        dlg.show_all()
        resp = dlg.run()
        if resp == Gtk.ResponseType.OK:
            s, e = buf.get_bounds()
            new_text = buf.get_text(s, e, True)
            try:
                if was_cloud_only and not stub.exists() and stub_backup is not None:
                    stub.write_bytes(stub_backup)
                self.storage_engine.write_file_content(item["abs_path"], new_text)
                self.refresh_all()
            except Exception as exc:
                self._show_status_notice(f"erreur sauvegarde: {exc}")
        elif was_cloud_only:
            try:
                if not stub.exists() and stub_backup is not None:
                    stub.write_bytes(stub_backup)
                if target.exists():
                    if stub.exists():
                        target.unlink(missing_ok=True)
                    else:
                        self.storage_engine.set_item_mode(target, "cloud")
            except Exception:
                pass
        dlg.destroy()

    def _show_status_notice(self, msg: str) -> None:
        self.lbl_status.set_text(msg)
        self.lbl_status.set_tooltip_text(msg)

    # --- Raccourcis Clavier & Déplacement/Redimensionnement ---
    def _on_window_size_allocate(self, widget: Gtk.Widget, allocation: Gdk.Rectangle) -> None:
        w = int(self.hpaned.get_allocated_width() or allocation.width)
        h = int(self.vpaned.get_allocated_height() or allocation.height)
        if w < 320 or h < 200:
            return
        max_h = max(120, w - 220)
        cur_h = int(self.hpaned.get_position())
        clamped_h = max(100, min(cur_h, max_h))

        max_v = max(160, h - 135)
        cur_v = int(self.vpaned.get_position())
        clamped_v = max(140, min(cur_v, max_v))

        if clamped_h != cur_h or clamped_v != cur_v:
            self._suppress_paned_save = True
            try:
                if clamped_h != cur_h:
                    self.hpaned.set_position(clamped_h)
                if clamped_v != cur_v:
                    self.vpaned.set_position(clamped_v)
            finally:
                self._suppress_paned_save = False

    def _on_paned_position_changed(self, paned: Gtk.Paned, param: Any) -> None:
        if getattr(self, "_suppress_paned_save", False) or getattr(self, "_is_fullscreen", False):
            return
        if getattr(self, "_save_paned_timer", None):
            GLib.source_remove(self._save_paned_timer)
        self._save_paned_timer = GLib.timeout_add(300, self._persist_paned_positions)

    def _persist_paned_positions(self) -> bool:
        self._save_paned_timer = None
        hpos = int(self.hpaned.get_position())
        vpos = int(self.vpaned.get_position())

        def _upd(data: Dict[str, Any]) -> None:
            data["hpaned_position"] = hpos
            data["vpaned_position"] = vpos

        self.theme_engine.settings = atomic_update_json(
            self.theme_engine.config_path,
            _upd,
            default_factory=default_settings_dict,
        )
        self._record_own_settings_mtime()
        return False

    def _sync_topbar_for_fullscreen(self, is_fs: bool) -> None:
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

    def toggle_fullscreen(self, force: Optional[bool] = None) -> None:
        target = (not self._is_fullscreen) if force is None else bool(force)
        self._is_fullscreen = target
        self._sync_topbar_for_fullscreen(target)
        if target:
            self.fullscreen()
            self.btn_fullscreen.set_label("❐")
        else:
            self.unfullscreen()
            self.btn_fullscreen.set_label("□")

    def _on_window_state_event(self, widget: Gtk.Widget, event: Gdk.EventWindowState) -> bool:
        is_fs = bool(event.new_window_state & Gdk.WindowState.FULLSCREEN)
        self._is_fullscreen = is_fs
        self._sync_topbar_for_fullscreen(is_fs)
        self.btn_fullscreen.set_label("❐" if is_fs else "□")
        return False

    def _on_header_drag(self, widget: Gtk.Widget, event: Gdk.EventButton) -> bool:
        if is_point_in_topbar_buttons(self, widget, event):
            return False
        if getattr(self, "_try_edge_resize", None) and self._try_edge_resize(widget, event):
            return True
        if event.button == 1:
            if event.type in (Gdk.EventType._2BUTTON_PRESS, Gdk.EventType.DOUBLE_BUTTON_PRESS):
                self.toggle_fullscreen()
                return True
            if (
                event.type == Gdk.EventType.BUTTON_PRESS
                and not self._is_fullscreen
                and self.get_realized()
                and self.get_window() is not None
            ):
                self.begin_move_drag(event.button, int(event.x_root), int(event.y_root), event.time)
                return True
        return False

    def _on_resize_grip_press(self, widget: Gtk.Widget, event: Gdk.EventButton) -> bool:
        if (
            event.button == 1
            and not self._is_fullscreen
            and self.get_realized()
            and self.get_window() is not None
        ):
            self.begin_resize_drag(
                Gdk.WindowEdge.SOUTH_EAST, event.button, int(event.x_root), int(event.y_root), event.time
            )
            return True
        return False

    def _on_arrow_focus_widget(self, widget: Gtk.Widget) -> None:
        item_p = getattr(widget, "_pk_item_path", None)
        if item_p:
            self._select_item(Path(item_p))

    def _on_key_press(self, widget: Gtk.Widget, event: Gdk.EventKey) -> bool:
        keyname = Gdk.keyval_name(event.keyval)
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        alt = bool(event.state & Gdk.ModifierType.MOD1_MASK)

        if keyname == "F11":
            self.toggle_fullscreen()
            return True

        if (ctrl and keyname == "comma") or keyname == "F1":
            self.toggle_settings()
            return True

        if ctrl and keyname in ("h", "H"):
            self._toggle_hidden_files()
            return True

        if ctrl and keyname in ("l", "L"):
            self.omnibar.grab_focus()
            return True

        focus = self.get_focus()
        in_text_or_term = isinstance(focus, (Gtk.Entry, Gtk.TextView, Vte.Terminal))

        if not in_text_or_term:
            if alt and keyname == "Left":
                self.navigate_back()
                return True
            if alt and keyname == "Right":
                self.navigate_forward()
                return True
            if keyname == "BackSpace" or (alt and keyname == "Up"):
                if self.current_dir.parent != self.current_dir:
                    self.navigate_to(self.current_dir.parent)
                return True
            if ctrl and keyname in ("c", "C") and self.selected_item_path:
                self._set_clipboard(self.selected_item_path, is_cut=False)
                return True
            if ctrl and keyname in ("x", "X") and self.selected_item_path:
                self._set_clipboard(self.selected_item_path, is_cut=True)
                return True
            if ctrl and keyname in ("v", "V") and self.clipboard_item:
                self._paste_clipboard_here()
                return True
            if keyname == "Delete" and self.selected_item_path:
                self._delete_path(self.selected_item_path)
                return True
            if keyname == "F2" and self.selected_item_path:
                self._prompt_rename(self.selected_item_path)
                return True

        if keyname == "Escape":
            if self.settings_overlay.get_visible():
                self.toggle_settings(force=False)
                return True
            if self.ai_bar.get_visible():
                self.ai_bar.hide()
                return True
        return False

    def _toggle_hidden_files(self) -> None:
        self.show_hidden = not self.show_hidden
        self.theme_engine.settings = atomic_update_json(
            self.theme_engine.config_path,
            lambda d: d.__setitem__("show_hidden_files", self.show_hidden),
            default_factory=default_settings_dict,
        )
        self._record_own_settings_mtime()
        self.btn_toggle_hidden.set_label("OUI" if self.show_hidden else "NON")
        ctx = self.btn_toggle_hidden.get_style_context()
        ctx.remove_class("pk-tag")
        ctx.remove_class("pk-tag-active")
        ctx.add_class("pk-tag-active" if self.show_hidden else "pk-tag")
        self.refresh_files()

    def toggle_settings(self, force: Optional[bool] = None) -> None:
        vis = not self.settings_overlay.get_visible() if force is None else force
        if vis:
            self._sync_ai_settings_widgets()
            self._sync_hud_settings_widgets()
            self._sync_network_targets_widgets()
            self.settings_overlay.show()
            for c in self.settings_overlay.get_children():
                c.show_all()
        else:
            self.settings_overlay.hide()

    # --- Barre `❯` ---
    def _sync_ai_pending_controls(self, preferred_id: Optional[str] = None) -> None:
        pending = self.ai_agent.list_pending_confirmations()
        chosen_id: Optional[str] = None
        if pending:
            if preferred_id and any(str(p.get("id")) == str(preferred_id) for p in pending):
                chosen_id = str(preferred_id)
            else:
                chosen_id = str(pending[-1].get("id"))
        self._pending_ai_action_id = chosen_id
        if chosen_id:
            self.btn_confirm.set_label(f"confirmer #{chosen_id}")
            self.btn_cancel_ai.set_label(f"annuler #{chosen_id}")
            self.btn_confirm.show()
            self.btn_cancel_ai.show()
            self.ai_bar.show()
            self.lbl_ai_reply.show()
        else:
            self.btn_confirm.hide()
            self.btn_cancel_ai.hide()

    def _on_omnibar_changed(self, entry: Gtk.Entry) -> None:
        txt = entry.get_text().strip()
        if txt.startswith(("?", "+", "~", "/")):
            return
        self.search_query = txt
        self.refresh_files()

    def _on_omnibar_activate(self, entry: Gtk.Entry) -> None:
        txt = entry.get_text().strip()
        if not txt:
            return

        if txt == ".." or txt.startswith(("/", "~")):
            target = (self.current_dir / "..") if txt == ".." else Path(os.path.expanduser(txt))
            if target.exists() and target.is_dir():
                entry.set_text("")
                self.search_query = ""
                self.navigate_to(target)
                return

        if txt.startswith("+"):
            name = txt[1:].strip()
            if name:
                if name.endswith("/"):
                    self.storage_engine.create_folder(self.current_dir, name.rstrip("/"))
                else:
                    self.storage_engine.create_file_in_dir(self.current_dir, name, "")
                entry.set_text("")
                self.search_query = ""
                self.refresh_all()
            return

        prompt = txt[1:].strip() if txt.startswith("?") else txt
        entry.set_text("")
        self.search_query = ""
        res = self.ai_agent.process_prompt(prompt)
        self.lbl_ai_reply.set_text(res.get("reply", "").replace("\n", " "))
        self.ai_bar.show()
        self.lbl_ai_reply.show()
        pending_obj = res.get("pending_confirmation")
        pref_id = pending_obj.get("id") if isinstance(pending_obj, dict) else None
        self._sync_ai_pending_controls(preferred_id=pref_id)
        if res.get("needs_ui_refresh"):
            self._apply_theme_css()
            self._apply_vte_colors()
            self._suppress_settings_callbacks = True
            try:
                self.opacity_scale.set_value(int(round(self.theme_engine.get_opacity() * 100)))
            finally:
                self._suppress_settings_callbacks = False
            self._record_own_settings_mtime()
            self.refresh_all()

    def _on_confirm_ai(self, btn: Optional[Gtk.Button] = None) -> None:
        action_id = self._pending_ai_action_id
        if not action_id:
            pending = self.ai_agent.list_pending_confirmations()
            if pending:
                action_id = str(pending[-1].get("id"))
        if not action_id:
            self._show_status_notice("aucune action IA en attente")
            self._sync_ai_pending_controls()
            return
        res = self.ai_agent.confirm_action(action_id)
        self.lbl_ai_reply.set_text(res.get("reply", "").replace("\n", " "))
        self.ai_bar.show()
        self.lbl_ai_reply.show()
        self._sync_ai_pending_controls()
        if res.get("needs_ui_refresh"):
            self._apply_theme_css()
            self._apply_vte_colors()
            self._suppress_settings_callbacks = True
            try:
                self.opacity_scale.set_value(int(round(self.theme_engine.get_opacity() * 100)))
            finally:
                self._suppress_settings_callbacks = False
            self._record_own_settings_mtime()
        self.refresh_all()

    def _on_cancel_ai(self, btn: Optional[Gtk.Button] = None) -> None:
        action_id = self._pending_ai_action_id
        if not action_id:
            pending = self.ai_agent.list_pending_confirmations()
            if pending:
                action_id = str(pending[-1].get("id"))
        if not action_id:
            self._show_status_notice("aucune action IA à annuler")
            self._sync_ai_pending_controls()
            return
        res = self.ai_agent.cancel_action(action_id)
        self.lbl_ai_reply.set_text(res.get("reply", "").replace("\n", " "))
        self.ai_bar.show()
        self.lbl_ai_reply.show()
        self._sync_ai_pending_controls()
        self.refresh_all()

    def _on_cycle_mode(self, btn: Gtk.Button, abs_path: str) -> None:
        import threading

        btn.set_sensitive(False)
        btn.set_label("...")
        self._show_status_notice("changement de mode cloud en cours...")

        def worker() -> None:
            try:
                res = self.storage_engine.cycle_item_mode(abs_path)
                mode_lbl = res.get("mode_label", res.get("mode", ""))

                def _on_ok() -> bool:
                    self.refresh_all()
                    self._show_status_notice(f"mode → {mode_lbl}")
                    return False

                GLib.idle_add(_on_ok)
            except Exception as e:
                err_msg = str(e)

                def _on_err() -> bool:
                    self.refresh_all()
                    self._show_status_notice(f"erreur: {err_msg}")
                    return False

                GLib.idle_add(_on_err)

        threading.Thread(target=worker, daemon=True).start()

    # --- Callbacks Paramètres ---
    def _sync_ai_settings_widgets(self) -> None:
        if not hasattr(self, "provider_combo"):
            return
        ai_cfg = self.ai_agent.get_ai_config()
        prov = str(ai_cfg.get("provider", "gemini")).lower()
        key_meta = {
            "gemini": ("Clé API Gemini", "GEMINI_API_KEY..."),
            "ollama": ("Clé API Ollama (optionnel)", "Optionnel pour Ollama local..."),
            "openai": ("Clé API OpenAI", "OPENAI_API_KEY (sk-...)..."),
        }
        lbl_txt, ph_txt = key_meta.get(prov, key_meta["gemini"])
        prev_suppress = self._suppress_settings_callbacks
        self._suppress_settings_callbacks = True
        try:
            self.provider_combo.set_active_id(prov)
            self.lbl_api_key.set_text(lbl_txt)
            self.entry_api_key.set_placeholder_text(ph_txt)
            self.entry_api_key.set_text(str(ai_cfg.get("api_key", "") or ""))
            self.entry_ai_model.set_text(str(ai_cfg.get("model", "") or ""))
            self.entry_ollama_url.set_text(str(ai_cfg.get("ollama_url", "http://127.0.0.1:11434") or ""))
            self.entry_openai_base_url.set_text(str(ai_cfg.get("openai_base_url", "https://api.openai.com/v1") or ""))
            req_conf = bool(ai_cfg.get("require_confirmation_for_critical", True))
            self.btn_ai_confirm_critical.set_label("OUI" if req_conf else "NON")
            ctx = self.btn_ai_confirm_critical.get_style_context()
            ctx.remove_class("pk-tag")
            ctx.remove_class("pk-tag-active")
            ctx.add_class("pk-tag-active" if req_conf else "pk-tag")
        finally:
            self._suppress_settings_callbacks = prev_suppress

    def _sync_hud_settings_widgets(self) -> None:
        if not hasattr(self, "btn_lol_enabled"):
            return
        settings = self.theme_engine.load_settings()
        raw_hud = settings.get("hud") if isinstance(settings, dict) else None
        hud = raw_hud if isinstance(raw_hud, dict) else {}
        enabled = bool(hud.get("lol_fastswitch_enabled", False))
        mode = str(hud.get("lol_mode") or "efibootmgr")
        bootnum = str(hud.get("lol_windows_bootnum") or "0001")
        ml_host = str(hud.get("lol_moonlight_host") or "")
        ml_app = str(hud.get("lol_moonlight_app") or "Desktop")
        prev_suppress = self._suppress_settings_callbacks
        self._suppress_settings_callbacks = True
        try:
            self.btn_lol_enabled.set_label("OUI" if enabled else "NON")
            ctx = self.btn_lol_enabled.get_style_context()
            ctx.remove_class("pk-tag")
            ctx.remove_class("pk-tag-active")
            ctx.add_class("pk-tag-active" if enabled else "pk-tag")
            self.lol_mode_combo.set_active_id(mode if mode in ("efibootmgr", "moonlight") else "efibootmgr")
            self.entry_lol_bootnum.set_text(bootnum)
            self.entry_lol_moonlight_host.set_text(ml_host)
            self.entry_lol_moonlight_app.set_text(ml_app)
        finally:
            self._suppress_settings_callbacks = prev_suppress

    def _on_opacity_changed(self, scale: Gtk.Scale) -> None:
        if self._suppress_settings_callbacks:
            return
        val = scale.get_value() / 100.0
        self.theme_engine.set_opacity(val)
        self._record_own_settings_mtime()
        self._apply_theme_css()
        self._apply_vte_colors()

    def _on_theme_clicked(self, btn: Optional[Gtk.Button], theme_id: str) -> None:
        self.theme_engine.set_active_theme(theme_id)
        self._record_own_settings_mtime()
        self._apply_theme_css()
        self._apply_vte_colors()
        self.refresh_all()

    def _on_default_opener_changed(self, combo: Gtk.ComboBoxText) -> None:
        if self._suppress_settings_callbacks:
            return
        oid = combo.get_active_id() or "builtin"
        self.storage_engine.set_default_text_opener(oid)
        self._record_own_settings_mtime()
        self._show_status_notice(f"ouverture texte -> {oid}")

    def _on_provider_changed(self, combo: Gtk.ComboBoxText) -> None:
        if self._suppress_settings_callbacks:
            return
        prov = (combo.get_active_id() or combo.get_active_text() or "gemini").lower()
        self.ai_agent.set_provider(prov)
        self.theme_engine.export_system_configs()
        self._record_own_settings_mtime()
        self._sync_ai_settings_widgets()
        self._show_status_notice(f"fournisseur IA -> {prov}")

    def _on_save_api_key(self, entry: Gtk.Entry) -> None:
        key = entry.get_text().strip()
        ai_cfg = self.ai_agent.get_ai_config()
        prov = (self.provider_combo.get_active_id() or ai_cfg.get("provider", "gemini")).lower()
        model = self.entry_ai_model.get_text().strip() or str(ai_cfg.get("model", "") or "")
        self.ai_agent.set_provider(prov, model=model or None, api_key=key)
        self.theme_engine.export_system_configs()
        self._record_own_settings_mtime()
        self._sync_ai_settings_widgets()
        self._show_status_notice("clé API sauvegardée")

    def _on_save_ai_settings(self) -> None:
        ai_cfg = self.ai_agent.get_ai_config()
        prov = (self.provider_combo.get_active_id() or ai_cfg.get("provider", "gemini")).lower()
        model = self.entry_ai_model.get_text().strip() or str(ai_cfg.get("model", "") or "")
        key = self.entry_api_key.get_text().strip()
        ollama_url = self.entry_ollama_url.get_text().strip() or "http://127.0.0.1:11434"
        openai_base_url = self.entry_openai_base_url.get_text().strip() or "https://api.openai.com/v1"
        self.ai_agent.set_provider(
            prov,
            model=model or None,
            api_key=key,
            ollama_url=ollama_url,
            openai_base_url=openai_base_url,
        )
        self.theme_engine.export_system_configs()
        self._record_own_settings_mtime()
        self._sync_ai_settings_widgets()
        self._show_status_notice(f"config IA enregistrée ({prov}/{self.ai_agent.get_ai_config().get('model')})")

    def _on_toggle_ai_confirm_critical(self) -> None:
        cur = bool(self.ai_agent.get_ai_config().get("require_confirmation_for_critical", True))
        new_val = not cur

        def _upd(data: Dict[str, Any]) -> None:
            ai_cfg = data.get("ai")
            if not isinstance(ai_cfg, dict):
                ai_cfg = {}
                data["ai"] = ai_cfg
            ai_cfg["require_confirmation_for_critical"] = new_val

        self.theme_engine.settings = atomic_update_json(
            self.theme_engine.config_path,
            _upd,
            default_factory=default_settings_dict,
        )
        self.theme_engine.export_system_configs()
        self._record_own_settings_mtime()
        self._sync_ai_settings_widgets()
        self._show_status_notice(f"confirmation critique IA: {'OUI' if new_val else 'NON'}")

    def _on_add_network_target(self) -> None:
        tid = self.entry_target_id.get_text().strip()
        host = self.entry_target_host.get_text().strip()
        user = self.entry_target_user.get_text().strip()
        port_raw = self.entry_target_port.get_text().strip() or "22"
        ssh_key = self.entry_target_ssh_key.get_text().strip()
        if not tid or not host:
            self._show_status_notice("erreur hôte: id et host obligatoires")
            return
        try:
            port = int(port_raw)
        except ValueError:
            self._show_status_notice(f"port invalide: {port_raw}")
            return
        if port < 1 or port > 65535:
            self._show_status_notice(f"port invalide (1-65535): {port_raw}")
            return
        try:
            self.ai_agent.add_network_target(
                tid,
                name=tid,
                host=host,
                user=user,
                port=port,
                ssh_key=ssh_key,
            )
        except Exception as exc:
            self._show_status_notice(f"erreur hôte: {exc}")
            return
        self.entry_target_id.set_text("")
        self.entry_target_host.set_text("")
        self.entry_target_user.set_text("")
        self.entry_target_port.set_text("")
        self.entry_target_ssh_key.set_text("")
        self._record_own_settings_mtime()
        self.refresh_all()
        self._show_status_notice(f"hôte ajouté: {tid}")

    def _on_remove_network_target_clicked(self, btn: Optional[Gtk.Button], target_id: str) -> None:
        self.ai_agent.remove_network_target(target_id)
        self._record_own_settings_mtime()
        self.refresh_all()
        self._show_status_notice(f"hôte retiré: {target_id}")

    def _on_toggle_lol_enabled(self) -> None:
        settings = self.theme_engine.load_settings()
        raw_hud = settings.get("hud") if isinstance(settings, dict) else None
        cur = bool(raw_hud.get("lol_fastswitch_enabled", False)) if isinstance(raw_hud, dict) else False
        new_val = not cur

        def _upd(data: Dict[str, Any]) -> None:
            hud = data.get("hud")
            if not isinstance(hud, dict):
                hud = dict(default_settings_dict()["hud"])
                data["hud"] = hud
            hud["lol_fastswitch_enabled"] = new_val

        self.theme_engine.settings = atomic_update_json(
            self.theme_engine.config_path,
            _upd,
            default_factory=default_settings_dict,
        )
        self.theme_engine.export_system_configs()
        self._record_own_settings_mtime()
        self._sync_hud_settings_widgets()
        self._show_status_notice(f"HUD LoL fast-switch: {'OUI' if new_val else 'NON'}")

    def _save_hud_settings(self) -> None:
        mode = self.lol_mode_combo.get_active_id() or "efibootmgr"
        bootnum = self.entry_lol_bootnum.get_text().strip() or "0001"
        ml_host = self.entry_lol_moonlight_host.get_text().strip()
        ml_app = self.entry_lol_moonlight_app.get_text().strip() or "Desktop"
        enabled = self.btn_lol_enabled.get_label().strip().upper() == "OUI"

        def _upd(data: Dict[str, Any]) -> None:
            hud = data.get("hud")
            if not isinstance(hud, dict):
                hud = dict(default_settings_dict()["hud"])
                data["hud"] = hud
            hud["lol_fastswitch_enabled"] = enabled
            hud["lol_mode"] = mode if mode in ("efibootmgr", "moonlight") else "efibootmgr"
            hud["lol_windows_bootnum"] = bootnum
            hud["lol_moonlight_host"] = ml_host
            hud["lol_moonlight_app"] = ml_app

        self.theme_engine.settings = atomic_update_json(
            self.theme_engine.config_path,
            _upd,
            default_factory=default_settings_dict,
        )
        self.theme_engine.export_system_configs()
        self._record_own_settings_mtime()
        self._sync_hud_settings_widgets()
        self._show_status_notice("paramètres HUD enregistrés")

    def _on_unlock_master(self, entry: Gtk.Entry) -> None:
        pwd = entry.get_text()
        entry.set_text("")
        ok, msg = self.storage_engine.set_or_unlock_master_password(pwd)
        self._show_status_notice(msg)
        if ok:
            self.refresh_all()

    def _on_connect_gdrive_clicked(self, btn: Gtk.Button) -> None:
        bstat = self.storage_engine.get_backend_status()
        gdrive_dir = self.storage_engine.gdrive_dir
        if bstat.get("remote_connected"):
            self.storage_engine.ensure_gdrive_mounted()
            self.storage_engine.add_compartment("gdrive_mount", "☁ google drive", path=str(gdrive_dir), default_mode="cloud")
            self._record_own_settings_mtime()
            self.toggle_settings(force=False)
            self.navigate_to(gdrive_dir)
            self._show_status_notice(f"Google Drive ouvert ({gdrive_dir})")
            return

        rbin = self.storage_engine._rclone_bin() or "rclone"
        self.toggle_settings(force=False)
        self.vte_term.grab_focus()
        quoted_gdrive = shlex.quote(str(gdrive_dir))
        cmd = (
            f"{shlex.quote(rbin)} config create gdrive drive && "
            f"mkdir -p {quoted_gdrive} && "
            f"{shlex.quote(rbin)} mount gdrive: {quoted_gdrive} --vfs-cache-mode writes --daemon && "
            f"cd {quoted_gdrive}\n"
        )
        self.vte_term.feed_child(cmd.encode("utf-8"))
        self._show_status_notice("autorise Google Drive dans ton navigateur...")

    def _on_sync_cloud_clicked(self, btn: Gtk.Button) -> None:
        import threading

        btn.set_sensitive(False)
        self._show_status_notice("synchronisation Google Drive en cours...")

        def worker() -> None:
            ok, msg = self.storage_engine.sync_all_with_remote()

            def done() -> bool:
                btn.set_sensitive(True)
                self.refresh_all()
                self._show_status_notice(msg)
                return False

            GLib.idle_add(done)

        threading.Thread(target=worker, daemon=True).start()

    def _on_create_compartment(self, entry: Gtk.Entry) -> None:
        raw = entry.get_text().strip()
        if not raw:
            return
        entry.set_text("")
        if ":" in raw:
            name, cpath = [x.strip() for x in raw.split(":", 1)]
        else:
            cpath = raw
            name = ""
        if not cpath:
            self._show_status_notice(f"chemin introuvable (non épinglé): {raw}")
            return
        p = Path(os.path.expanduser(cpath))
        if not p.is_absolute():
            p = (self.current_dir / p).resolve()
        else:
            p = p.resolve()
        exists = p.exists() or self.storage_engine._stub_path(p).exists()
        if not exists:
            self._show_status_notice(f"chemin introuvable (non épinglé): {cpath}")
            return
        pin_name = name or p.name or p.stem or "pin"
        comp = self.storage_engine.add_compartment(pin_name, pin_name, path=str(p))
        self._record_own_settings_mtime()
        self.active_compartment = comp["id"]
        cpath_obj = Path(comp["path"])
        if cpath_obj.is_dir():
            self.navigate_to(cpath_obj)
        else:
            self.refresh_all()

    def _on_pin_current_dir(self, btn: Optional[Gtk.Button]) -> None:
        name = self.current_dir.name or "racine"
        comp = self.storage_engine.add_compartment(name, name, path=str(self.current_dir))
        self._record_own_settings_mtime()
        self.active_compartment = comp["id"]
        self.refresh_all()
        self._show_status_notice(f"épinglé: {name}")


def run_check() -> int:
    """Diagnostic non-mutating check of runtime dependencies and config."""
    errors: List[str] = []
    if sys.version_info < (3, 10):
        errors.append(f"Python >= 3.10 requis (actuel: {sys.version.split()[0]})")

    try:
        import cryptography  # noqa: F401
    except Exception as exc:
        errors.append(f"cryptography indisponible: {exc}")

    try:
        te = ThemeEngine(dry_run=True)
        if te.config_path.exists():
            raw = te.config_path.read_text(encoding="utf-8").strip()
            if raw:
                parsed = json.loads(raw)
                if not isinstance(parsed, dict):
                    errors.append(f"Configuration invalide (dict attendu): {te.config_path}")
        themes = te.list_themes()
        if len(themes) < 1:
            errors.append("Aucun thème trouvé.")
        active_theme = te.get_active_theme()["id"]
    except Exception as exc:
        errors.append(f"ThemeEngine/config error: {exc}")
        themes = []
        active_theme = "unknown"
        te = None  # type: ignore[assignment]

    rclone_bin = shutil.which("rclone")
    if not rclone_bin:
        local_rc = Path.home() / ".local" / "bin" / "rclone"
        if local_rc.exists() and os.access(local_rc, os.X_OK):
            rclone_bin = str(local_rc)

    if errors:
        print("CHECK FAILED:", "; ".join(errors), file=sys.stderr)
        return 1

    print(
        "CHECK OK:",
        {
            "python": sys.version.split()[0],
            "gtk": f"{Gtk.get_major_version()}.{Gtk.get_minor_version()}.{Gtk.get_micro_version()}",
            "vte": f"{Vte.get_major_version()}.{Vte.get_minor_version()}.{Vte.get_micro_version()}",
            "active_theme": active_theme,
            "themes_count": len(themes),
            "config_path": str(te.config_path) if te else "",
            "rclone": rclone_bin,
        },
    )
    return 0


def run_self_test() -> int:
    has_isolation = all(
        bool(os.environ.get(k))
        for k in (
            "PROJECT_K_CONFIG_PATH",
            "PROJECT_K_EXPORT_ROOT",
            "PROJECT_K_VAULT_DIR",
            "PROJECT_K_GDRIVE_DIR",
        )
    )
    tmp_ctx: Optional[tempfile.TemporaryDirectory[str]] = None
    saved_env: Dict[str, Optional[str]] = {}
    try:
        if not has_isolation:
            tmp_ctx = tempfile.TemporaryDirectory(prefix="pk_selftest_")
            troot = Path(tmp_ctx.name)
            cfg_dir = troot / "config"
            cfg_dir.mkdir(parents=True, exist_ok=True)
            ws = troot / "compartments" / "workspace"
            ws.mkdir(parents=True, exist_ok=True)
            base_cfg = PROJECT_ROOT / "config" / "settings.json"
            if base_cfg.exists():
                cfg_data = json.loads(base_cfg.read_text(encoding="utf-8"))
            else:
                cfg_data = default_settings_dict()
            cfg_data["compartments_root"] = str(troot / "compartments")
            cfg_data["cloud_backend"]["gdrive_mount_dir"] = str(troot / "gdrive")
            cfg_data["cloud_backend"]["fallback_vault_dir"] = str(troot / "vault")
            cfg_data["compartments"] = [
                {
                    "id": "workspace",
                    "name": "workspace",
                    "path": str(ws),
                    "is_file": False,
                    "default_mode": "local",
                    "description": "Self-test workspace",
                }
            ]
            cfg_path = cfg_dir / "settings.json"
            cfg_path.write_text(json.dumps(cfg_data, indent=2, ensure_ascii=False), encoding="utf-8")
            state_path = cfg_dir / "storage_state.json"
            base_state = PROJECT_ROOT / "config" / "storage_state.json"
            if base_state.exists():
                shutil.copy2(base_state, state_path)

            overrides = {
                "PROJECT_K_CONFIG_PATH": str(cfg_path),
                "PROJECT_K_STATE_PATH": str(state_path),
                "PROJECT_K_CONFIRMATIONS_PATH": str(cfg_dir / "ai_confirmations.json"),
                "PROJECT_K_EXPORT_ROOT": str(troot / "exports"),
                "PROJECT_K_VAULT_DIR": str(troot / "vault"),
                "PROJECT_K_GDRIVE_DIR": str(troot / "gdrive"),
                "PROJECT_K_COMPARTMENTS_ROOT": str(troot / "compartments"),
                "PROJECT_K_TRASH_DIR": str(troot / "trash"),
                "PROJECT_K_SKIP_FUSERMOUNT": "1",
                "PROJECT_K_DRY_RUN": "1",
            }
            for k, v in overrides.items():
                saved_env[k] = os.environ.get(k)
                os.environ[k] = v

        te = ThemeEngine(dry_run=True)
        se = StorageEngine(dry_run=True, enable_mount_cleanup=False)
        ai = ProjectKAIAgent(te, se)
        exported = te.export_system_configs(reload=False)
        assert len(te.list_themes()) >= 3
        comps = se.get_compartments()
        openers = se.get_available_openers()
        assert len(openers) >= 2
        items = se.list_directory(comps[0]["path"]) if comps else []
        assert isinstance(items, list)
        res = ai.execute_tool("get_status")
        assert res.get("ok") is True and "reply" in res
        queued = ai.process_prompt("exec echo self_test")
        pending_obj = queued.get("pending_confirmation")
        assert isinstance(pending_obj, dict) and pending_obj.get("id")
        cancelled = ai.cancel_action(str(pending_obj["id"]))
        assert cancelled.get("ok") is True
        print(
            "SELF-TEST OK:",
            {
                "active_theme": te.get_active_theme()["id"],
                "compartments": [(c["id"], c["path"]) for c in comps],
                "available_openers": [o[0] for o in openers],
                "exported_configs": exported,
            },
        )
        return 0
    finally:
        for k, prev in saved_env.items():
            if prev is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = prev
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


def main() -> int:
    parser = argparse.ArgumentParser(prog="project_k_app", add_help=True)
    parser.add_argument("--check", action="store_true", help="Vérification non-mutante des dépendances et de la configuration")
    parser.add_argument("--self-test", action="store_true", help="Exécute un auto-test isolé sans lancer l'interface GTK")
    parser.add_argument("--select", dest="select_path", default=None, help="Fichier à sélectionner dans le dossier")
    parser.add_argument("path", nargs="?", default=None, help="Dossier, fichier ou URI file:// à ouvrir")
    args, _unknown = parser.parse_known_args()
    if args.check:
        return run_check()
    if args.self_test:
        return run_self_test()
    win = ProjectKWindow(initial_path=args.path, select_path=args.select_path)
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
