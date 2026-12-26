#!/usr/bin/env python3
"""
Project_K — Fichiers · K (Explorateur traditionnel complet + ADN Project_K).
Fonctionnalités :
  - Barre latérale : Emplacements XDG, Épinglés personnalisables, Disques & Clés USB (montage/démontage/éjection/propriétés), Corbeille
  - Multi-sélection réelle (clic, Ctrl+clic, Shift+clic, Ctrl+A, cases à cocher) & glisser-déposer (`text/uri-list`)
  - 3 modes de vue persistants : Liste détaillée (`list`, colonnes triables), Grille d'icônes/miniatures (`grid`), Compact (`compact`)
  - Barre d'actions contextuelle (Copier, Couper, Coller, Déplacer vers…, Renommer, Dupliquer, Compresser, Propriétés, Supprimer, Annuler)
  - Volet droit d'aperçu riche & propriétés rapides (Images, Texte/Code, DOCX/ODT, PDF, Archives, Dossiers) — F9 / Espace
  - Dialogue complet de propriétés (Fichier, Dossier récursif, Multi-sélection, Clé USB / Disque, chmod, SHA-256, Cloud)
  - Opérations par lot avec protection anti-collision, Undo (`Ctrl+Z`), « Déplacer vers… », « Vider la corbeille »
  - Terminal intégré VTE repliable (`F4`) synchronisé bidirectionnellement, Omnibar (`Ctrl+L` / `?IA` / `+fichier`), Paramètres (`Ctrl+,`)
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
import threading
import time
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
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Vte", "2.91")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, Pango, Vte

from app.ai_agent import ProjectKAIAgent
from app.pk_file_ops import (
    ARCHIVE_EXTENSIONS,
    IMAGE_EXTENSIONS,
    ThumbnailCache,
    apply_path_permissions,
    batch_compress_items,
    batch_duplicate_items,
    batch_paste_items,
    batch_permanent_delete,
    batch_trash_items,
    build_file_preview_data,
    compute_directory_stats,
    compute_file_sha256,
    compute_multi_stats,
    describe_file_type,
    discover_standard_places,
    eject_volume,
    empty_trash_dir,
    encode_uri_list_drag,
    extract_archive_to_folder,
    format_bytes_human,
    format_mtime_short,
    get_path_disk_free_summary,
    icon_name_for_path,
    inspect_path_properties,
    list_explorer_volumes,
    load_image_pixbuf,
    mount_volume,
    parse_uri_list_drop,
    unmount_volume,
)
from app.pk_viewer import (
    PkHeaderBar,
    apply_saved_geometry,
    install_edge_resize,
    is_point_in_topbar_buttons,
    save_window_geometry,
)
from app.storage_engine import StorageEngine, VaultLockedError
from app.theme_engine import ThemeEngine, atomic_update_json, default_settings_dict

_DND_TARGET_URI = Gtk.TargetEntry.new("text/uri-list", 0, 0)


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
    return format_bytes_human(size)


def _icon_name_for_item(name: str, is_dir: bool) -> str:
    return icon_name_for_path(name, is_dir)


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


def _make_sidebar_header_label(text: str) -> Gtk.Label:
    lbl = Gtk.Label(label=text, xalign=0)
    lbl.set_ellipsize(Pango.EllipsizeMode.END)
    lbl.set_max_width_chars(1)
    lbl.set_hexpand(True)
    lbl.get_style_context().add_class("pk-sidebar-header")
    return lbl


def _sanitize_saved_window_geometry(theme_engine: ThemeEngine, key: str) -> None:
    gp = theme_engine.config_path.parent / "window_geometry.json"
    if not gp.exists():
        return
    try:
        data = json.loads(gp.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return
        rec = data.get(key)
        if not isinstance(rec, dict):
            return
        w = int(rec.get("w", 1120))
        h = int(rec.get("h", 700))
        x = int(rec.get("x", -1))
        y = int(rec.get("y", -1))
        mon_w, mon_h = 1920, 1080
        disp = Gdk.Display.get_default()
        if disp is not None:
            mon = disp.get_primary_monitor()
            if mon is None and disp.get_n_monitors() > 0:
                mon = disp.get_monitor(0)
            if mon is not None:
                geo = mon.get_geometry()
                if geo.width >= 640 and geo.height >= 480:
                    mon_w, mon_h = int(geo.width), int(geo.height)
        changed = False
        new_w = max(480, min(mon_w, w))
        new_h = max(360, min(mon_h, h))
        if new_w != w or new_h != h:
            rec["w"] = new_w
            rec["h"] = new_h
            changed = True
        if x != -1 or y != -1:
            if (
                x < 0
                or y < 0
                or x > mon_w - 260
                or y > mon_h - 160
                or x + min(new_w, 300) > mon_w
                or y + min(new_h, 200) > mon_h
            ):
                rec["x"] = -1
                rec["y"] = -1
                changed = True
        if changed:
            data[key] = rec
            gp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except Exception:
        pass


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


def _pixbuf_from_ppm(width: int, height: int, rgb_bytes: bytes) -> Optional[GdkPixbuf.Pixbuf]:
    try:
        if width <= 0 or height <= 0 or len(rgb_bytes) < width * height * 3:
            return None
        gbytes = GLib.Bytes.new(rgb_bytes[: width * height * 3])
        return GdkPixbuf.Pixbuf.new_from_bytes(
            gbytes, GdkPixbuf.Colorspace.RGB, False, 8, width, height, width * 3
        )
    except Exception:
        return None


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
        super().__init__(title="Fichiers · K")
        gtk_settings = Gtk.Settings.get_default()
        if gtk_settings is not None:
            gtk_settings.set_property("gtk-application-prefer-dark-theme", True)
        self.set_decorated(True)
        self.set_resizable(True)

        self.theme_engine = theme_engine or ThemeEngine()
        _sanitize_saved_window_geometry(self.theme_engine, "main_workspace")
        apply_saved_geometry(self, self.theme_engine, "main_workspace", 1120, 700)
        self._geometry_saved: bool = False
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

        raw_vm = str(self.theme_engine.settings.get("file_view_mode") or "list").lower()
        self.view_mode: str = raw_vm if raw_vm in ("list", "grid", "compact") else "list"
        self.show_preview_pane: bool = bool(self.theme_engine.settings.get("show_preview_pane", True))
        self.show_terminal_panel: bool = bool(self.theme_engine.settings.get("show_terminal_panel", False))
        self._preview_pane_width: int = _parse_int(
            self.theme_engine.settings.get("preview_pane_width"), 272, min_val=185, max_val=520
        )
        self._preview_paned_initialized: bool = False
        self._places_sig: Optional[Any] = None
        self._comp_sig: Optional[Any] = None
        self._net_targets_sig: Optional[str] = None
        self._comp_widgets: List[Tuple[str, str, bool, Gtk.Widget]] = []
        self._drive_widgets: List[Tuple[str, bool, bool, Gtk.Widget]] = []
        self._cached_bstat: Optional[Dict[str, Any]] = None
        self._cached_bstat_ts: float = 0.0
        self._search_debounce_timer: Optional[int] = None
        self._preview_worker_timer: Optional[int] = None

        self.selected_paths: List[Path] = []
        self._selection_anchor: Optional[Path] = None
        self._ordered_item_paths: List[Path] = []
        self._items_by_path: Dict[str, Dict[str, Any]] = {}
        self.clipboard_items: List[Path] = []
        self.clipboard_is_cut: bool = False
        self._undo_stack: List[Dict[str, Any]] = []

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
                self.selected_paths = [t_sel]
                self._selection_anchor = t_sel
                if t_sel.name.startswith("."):
                    self.show_hidden = True

        self._nav_history: List[Path] = [self.current_dir]
        self._nav_index: int = 0
        self.sort_by: str = "name"
        self.sort_desc: bool = False

        self._volumes: List[Dict[str, Any]] = []
        self._volumes_sig: str = ""
        self._poll_tick_count: int = 0
        self._volumes_refreshing: bool = False
        self._thumb_cache = ThumbnailCache(160)
        self._render_generation: int = 0
        self._preview_generation: int = 0
        self._current_items: List[Dict[str, Any]] = []
        self._places_widgets: List[Tuple[str, Gtk.Widget]] = []
        self._is_dragging_out: bool = False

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
        self._cached_bg_rgba: Tuple[float, float, float, float] = (0.04, 0.04, 0.04, 0.84)
        self._row_widgets: Dict[str, Gtk.Widget] = {}
        self._check_buttons: Dict[str, Gtk.Button] = {}
        self._last_status_notice: str = ""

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
        self.connect("delete-event", self._on_window_delete_event)
        self.connect("destroy", self._on_window_destroy)

        # Chargement initial des volumes (synchrone en dry_run ou asynchrone hors blocage UI)
        if os.environ.get("PROJECT_K_DRY_RUN") == "1":
            self._volumes = list_explorer_volumes(dry_run=True)
            self._volumes_sig = self._compute_volumes_sig(self._volumes)
        else:
            self._refresh_volumes_async(force=True)

        self.refresh_all()
        if self.selected_paths:
            self._update_selected_row_style()
            target_sel_key = str(self.selected_paths[-1])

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
            # IMPORTANT : un seul GLib.timeout_add dans __init__ (contrat test_app_and_pkctl.py)
            self._poll_timer_id = GLib.timeout_add(600, self._poll_terminal_and_fs)

    # --- Propriétés rétrocompatibles (tests & API interne) ---
    @property
    def selected_item_path(self) -> Optional[Path]:
        return self.selected_paths[-1] if self.selected_paths else None

    @selected_item_path.setter
    def selected_item_path(self, val: Optional[Path]) -> None:
        if val is None:
            self.selected_paths = []
            self._selection_anchor = None
        else:
            self.selected_paths = [Path(val)]
            self._selection_anchor = Path(val)

    @property
    def clipboard_item(self) -> Optional[Tuple[Path, bool]]:
        if not self.clipboard_items:
            return None
        return (self.clipboard_items[0], self.clipboard_is_cut)

    @clipboard_item.setter
    def clipboard_item(self, val: Optional[Tuple[Path, bool]]) -> None:
        if val is None:
            self.clipboard_items = []
            self.clipboard_is_cut = False
        else:
            p, is_cut = val
            self.clipboard_items = [Path(p)]
            self.clipboard_is_cut = bool(is_cut)

    def _read_settings_mtime_ns(self) -> int:
        try:
            return self.theme_engine.config_path.stat().st_mtime_ns
        except OSError:
            return 0

    def _record_own_settings_mtime(self) -> None:
        self._last_settings_mtime_ns = self._read_settings_mtime_ns()

    def _on_window_delete_event(self, *_args: Any) -> bool:
        if self.get_mapped():
            save_window_geometry(self.theme_engine, "main_workspace", self, self._is_fullscreen)
            self._geometry_saved = True
        return False

    def _on_window_destroy(self, *_args: Any) -> None:
        if not getattr(self, "_geometry_saved", False) and self.get_mapped():
            save_window_geometry(self.theme_engine, "main_workspace", self, self._is_fullscreen)
            self._geometry_saved = True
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
        if self._search_debounce_timer:
            try:
                GLib.source_remove(self._search_debounce_timer)
            except Exception:
                pass
            self._search_debounce_timer = None
        if self._preview_worker_timer:
            try:
                GLib.source_remove(self._preview_worker_timer)
            except Exception:
                pass
            self._preview_worker_timer = None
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

    # --- Construction de l'Interface Explorateur Traditionnel + Project_K ---
    def _build_ui(self) -> None:
        self.overlay = Gtk.Overlay()
        self.add(self.overlay)

        root_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        root_box.get_style_context().add_class("pk-frame")
        self.overlay.add(root_box)

        # 1. BARRE DE TITRE GTK NATIVE (PkHeaderBar)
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
        self.lbl_status.set_margin_end(6)
        self.lbl_status.get_style_context().add_class("pk-muted")
        self.win_controls_box.pack_start(self.lbl_status, False, False, 0)

        self.btn_toggle_preview = Gtk.Button(label="◧")
        self.btn_toggle_preview.set_tooltip_text("Volet aperçu & propriétés (F9 / Espace)")
        self.btn_toggle_preview.set_valign(Gtk.Align.CENTER)
        self.btn_toggle_preview.set_can_focus(False)
        self.btn_toggle_preview.get_style_context().add_class(
            "pk-win-btn-active" if self.show_preview_pane else "pk-win-btn"
        )
        self.btn_toggle_preview.connect("clicked", lambda *_: self.toggle_preview_pane())
        self.win_controls_box.pack_start(self.btn_toggle_preview, False, False, 0)

        self.btn_toggle_term = Gtk.Button(label=">_")
        self.btn_toggle_term.set_tooltip_text("Terminal intégré (F4)")
        self.btn_toggle_term.set_valign(Gtk.Align.CENTER)
        self.btn_toggle_term.set_can_focus(False)
        self.btn_toggle_term.get_style_context().add_class(
            "pk-win-btn-active" if self.show_terminal_panel else "pk-win-btn"
        )
        self.btn_toggle_term.connect("clicked", lambda *_: self.toggle_terminal())
        self.win_controls_box.pack_start(self.btn_toggle_term, False, False, 0)

        self._ico_settings = _SettingsGearIcon(size=16)
        self.btn_settings = Gtk.Button()
        self.btn_settings.add(self._ico_settings)
        self.btn_settings.set_tooltip_text("Paramètres (Ctrl+,)")
        self.btn_settings.set_valign(Gtk.Align.CENTER)
        self.btn_settings.set_can_focus(False)
        self.btn_settings.get_style_context().add_class("pk-win-btn")
        self.btn_settings.connect("clicked", lambda *_: self.toggle_settings())
        self.win_controls_box.pack_start(self.btn_settings, False, False, 2)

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

        # Emplacement de barre supérieure en mode plein écran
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

        # 2. CORPS : DOUBLE PANED (Vertical: Explorateur/Terminal | Horizontal: Sidebar/Explorateur)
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

        # ─── BARRE LATÉRALE GAUCHE : Emplacements / Épinglés / Disques & USB / Corbeille ───
        sidebar_scroll = Gtk.ScrolledWindow()
        sidebar_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sidebar_scroll.set_size_request(140, 60)

        sidebar_event = Gtk.EventBox()
        sidebar_event.set_visible_window(False)
        sidebar_event.connect("button-press-event", self._on_sidebar_empty_press)

        sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        sidebar.get_style_context().add_class("pk-sidebar")
        sidebar_event.add(sidebar)
        sidebar_scroll.add(sidebar_event)
        self.hpaned.pack1(sidebar_scroll, resize=False, shrink=True)

        lbl_places_hdr = _make_sidebar_header_label("EMPLACEMENTS")
        sidebar.pack_start(lbl_places_hdr, False, False, 0)

        self.places_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        sidebar.pack_start(self.places_list_box, False, False, 0)

        sep_pins = Gtk.Box()
        sep_pins.get_style_context().add_class("pk-sidebar-sep")
        sidebar.pack_start(sep_pins, False, False, 0)

        lbl_pins_hdr = _make_sidebar_header_label("ÉPINGLÉS")
        sidebar.pack_start(lbl_pins_hdr, False, False, 0)

        self.comp_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        sidebar.pack_start(self.comp_list_box, False, False, 0)

        sep_drives = Gtk.Box()
        sep_drives.get_style_context().add_class("pk-sidebar-sep")
        sidebar.pack_start(sep_drives, False, False, 0)

        drives_hdr_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        lbl_drives_hdr = _make_sidebar_header_label("DISQUES & USB")
        drives_hdr_row.pack_start(lbl_drives_hdr, True, True, 0)
        btn_drives_ref = Gtk.Button(label="↻")
        btn_drives_ref.set_size_request(22, 22)
        btn_drives_ref.set_relief(Gtk.ReliefStyle.NONE)
        btn_drives_ref.set_tooltip_text("Actualiser les disques et clés USB")
        btn_drives_ref.get_style_context().add_class("pk-ghost")
        btn_drives_ref.set_can_focus(False)
        btn_drives_ref.connect("clicked", lambda *_: self._refresh_volumes_async(force=True))
        drives_hdr_row.pack_end(btn_drives_ref, False, False, 0)
        sidebar.pack_start(drives_hdr_row, False, False, 0)

        self.drives_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        sidebar.pack_start(self.drives_list_box, True, True, 0)

        sep_trash = Gtk.Box()
        sep_trash.get_style_context().add_class("pk-sidebar-sep")
        sidebar.pack_end(sep_trash, False, False, 0)

        self.btn_trash = Gtk.Button()
        self.btn_trash.set_relief(Gtk.ReliefStyle.NONE)
        self._trash_btn_box = _make_icon_label_box("user-trash-symbolic", "Corbeille", "pk-icon-file", pixel_size=13, spacing=6)
        self.btn_trash.add(self._trash_btn_box)
        self.btn_trash.get_style_context().add_class("pk-ghost")
        self.btn_trash.set_tooltip_text("Ouvrir la corbeille (déposer des fichiers ici pour supprimer)")
        self.btn_trash.connect("clicked", lambda *_: self._open_trash_folder())
        self._attach_drop_target(self.btn_trash, self._on_drop_to_trash, highlight_widget=self.btn_trash)
        sidebar.pack_end(self.btn_trash, False, False, 2)

        # ─── ZONE CENTRALE : Toolbar + Barres contextuelles + Fichiers + Aperçu ───
        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        content_box.get_style_context().add_class("pk-content")
        content_box.set_size_request(260, 60)
        self.hpaned.pack2(content_box, resize=True, shrink=True)

        # Ligne 1 : Barre d'outils traditionnelle (navigation + fil d'Ariane + création + vues + tri)
        nav_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        nav_bar.get_style_context().add_class("pk-toolbar")

        self.btn_nav_back = Gtk.Button(label="‹")
        self.btn_nav_back.get_style_context().add_class("pk-ghost")
        self.btn_nav_back.set_tooltip_text("Précédent (Alt+←)")
        self.btn_nav_back.set_can_focus(False)
        self.btn_nav_back.connect("clicked", lambda *_: self.navigate_back())
        nav_bar.pack_start(self.btn_nav_back, False, False, 0)

        self.btn_nav_fwd = Gtk.Button(label="›")
        self.btn_nav_fwd.get_style_context().add_class("pk-ghost")
        self.btn_nav_fwd.set_tooltip_text("Suivant (Alt+→)")
        self.btn_nav_fwd.set_can_focus(False)
        self.btn_nav_fwd.connect("clicked", lambda *_: self.navigate_forward())
        nav_bar.pack_start(self.btn_nav_fwd, False, False, 0)

        self.btn_nav_up = Gtk.Button(label="↑")
        self.btn_nav_up.get_style_context().add_class("pk-ghost")
        self.btn_nav_up.set_tooltip_text("Dossier parent (Alt+↑ / Retour arrière)")
        self.btn_nav_up.set_can_focus(False)
        self.btn_nav_up.connect("clicked", lambda *_: self._navigate_parent())
        nav_bar.pack_start(self.btn_nav_up, False, False, 0)

        self.btn_refresh = Gtk.Button(label="↻")
        self.btn_refresh.get_style_context().add_class("pk-ghost")
        self.btn_refresh.set_tooltip_text("Actualiser (F5 / Ctrl+R)")
        self.btn_refresh.set_can_focus(False)
        self.btn_refresh.connect("clicked", lambda *_: self.refresh_all(refresh_volumes=True))
        nav_bar.pack_start(self.btn_refresh, False, False, 0)

        bc_scroll = Gtk.ScrolledWindow()
        bc_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        bc_scroll.set_propagate_natural_height(True)
        self.breadcrumb_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        bc_scroll.add(self.breadcrumb_box)
        nav_bar.pack_start(bc_scroll, True, True, 4)

        btn_new_dir_tb = Gtk.Button(label="+ Dossier")
        btn_new_dir_tb.get_style_context().add_class("pk-ghost")
        btn_new_dir_tb.set_tooltip_text("Nouveau dossier (Ctrl+Shift+N)")
        btn_new_dir_tb.set_can_focus(False)
        btn_new_dir_tb.connect("clicked", lambda *_: self._prompt_new_item(is_dir=True))
        nav_bar.pack_start(btn_new_dir_tb, False, False, 0)

        btn_new_file_tb = Gtk.Button(label="+ Fichier")
        btn_new_file_tb.get_style_context().add_class("pk-ghost")
        btn_new_file_tb.set_tooltip_text("Nouveau fichier")
        btn_new_file_tb.set_can_focus(False)
        btn_new_file_tb.connect("clicked", lambda *_: self._prompt_new_item(is_dir=False))
        nav_bar.pack_start(btn_new_file_tb, False, False, 0)

        view_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=1)
        view_box.get_style_context().add_class("pk-segmented")
        self.btn_view_list = Gtk.Button(label="☰")
        self.btn_view_list.set_tooltip_text("Vue liste détaillée (Ctrl+1)")
        self.btn_view_list.set_can_focus(False)
        self.btn_view_list.connect("clicked", lambda *_: self.set_view_mode("list"))

        self.btn_view_grid = Gtk.Button(label="⊞")
        self.btn_view_grid.set_tooltip_text("Vue grille / icônes (Ctrl+2)")
        self.btn_view_grid.set_can_focus(False)
        self.btn_view_grid.connect("clicked", lambda *_: self.set_view_mode("grid"))

        self.btn_view_compact = Gtk.Button(label="▤")
        self.btn_view_compact.set_tooltip_text("Vue compacte (Ctrl+3)")
        self.btn_view_compact.set_can_focus(False)
        self.btn_view_compact.connect("clicked", lambda *_: self.set_view_mode("compact"))

        for vb in (self.btn_view_list, self.btn_view_grid, self.btn_view_compact):
            view_box.pack_start(vb, False, False, 0)
        nav_bar.pack_start(view_box, False, False, 2)

        self.btn_sort = Gtk.Button(label="tri: nom ↑")
        self.btn_sort.get_style_context().add_class("pk-tag")
        self.btn_sort.set_tooltip_text("Changer le tri (nom / taille / date / type)")
        self.btn_sort.set_can_focus(False)
        self.btn_sort.connect("clicked", lambda *_: self._cycle_sort_mode())
        nav_bar.pack_end(self.btn_sort, False, False, 0)

        content_box.pack_start(nav_bar, False, False, 0)

        # Ligne 2 : Omnibar compacte (recherche temps réel, /chemin, +fichier, ?commande IA)
        prompt_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        prompt_row.get_style_context().add_class("pk-omnibar-row")
        lbl_prompt = Gtk.Label(label="❯")
        lbl_prompt.get_style_context().add_class("pk-accent")
        prompt_row.pack_start(lbl_prompt, False, False, 0)

        self.omnibar = Gtk.Entry()
        self.omnibar.set_width_chars(12)
        self.omnibar.get_style_context().add_class("pk-minimal-entry")
        self.omnibar.set_placeholder_text("rechercher (Ctrl+F)  |  /chemin (Ctrl+L)  |  +fichier  |  ?commande IA")
        self.omnibar.connect("changed", self._on_omnibar_changed)
        self.omnibar.connect("activate", self._on_omnibar_activate)
        prompt_row.pack_start(self.omnibar, True, True, 0)
        content_box.pack_start(prompt_row, False, False, 0)

        # Ligne 3 : Barre de réponse / confirmation IA (cachée par défaut)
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

        # Ligne 4 : Barre d'actions contextuelle (multi-sélection / presse-papiers / Undo)
        self.selection_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.selection_bar.get_style_context().add_class("pk-action-bar")
        self.selection_bar.set_no_show_all(True)
        self.selection_bar.hide()

        self.lbl_sel_summary = Gtk.Label(label="", xalign=0)
        self.lbl_sel_summary.get_style_context().add_class("pk-accent")
        self.lbl_sel_summary.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_sel_summary.set_size_request(95, -1)
        self.lbl_sel_summary.set_valign(Gtk.Align.CENTER)
        self.selection_bar.pack_start(self.lbl_sel_summary, False, False, 2)

        self._sel_actions_flow = Gtk.FlowBox()
        self._sel_actions_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        self._sel_actions_flow.set_homogeneous(False)
        self._sel_actions_flow.set_row_spacing(3)
        self._sel_actions_flow.set_column_spacing(4)
        self._sel_actions_flow.set_min_children_per_line(1)
        self._sel_actions_flow.set_max_children_per_line(12)
        self._sel_actions_flow.set_valign(Gtk.Align.CENTER)
        self.selection_bar.pack_start(self._sel_actions_flow, True, True, 0)

        def _mk_act(lbl: str, tip: str, cls: str, cb: Any) -> Gtk.Button:
            b = Gtk.Button(label=lbl)
            b.get_style_context().add_class(cls)
            b.set_tooltip_text(tip)
            b.set_can_focus(False)
            b.connect("clicked", cb)
            self._sel_actions_flow.add(b)
            par = b.get_parent()
            if par is not None:
                par.set_can_focus(False)
            return b

        self.btn_act_open = _mk_act("Ouvrir", "Ouvrir l'élément sélectionné (Entrée)", "pk-tag", lambda *_: self._open_selected_single())
        self.btn_act_copy = _mk_act("Copier", "Copier la sélection (Ctrl+C)", "pk-tag", lambda *_: self._set_clipboard_multi(self.selected_paths, is_cut=False))
        self.btn_act_cut = _mk_act("Couper", "Couper la sélection (Ctrl+X)", "pk-tag", lambda *_: self._set_clipboard_multi(self.selected_paths, is_cut=True))
        self.btn_act_paste = _mk_act("Coller", "Coller ici (Ctrl+V)", "pk-tag-active", lambda *_: self._paste_clipboard_here())
        self.btn_act_move = _mk_act("Déplacer vers…", "Déplacer la sélection vers un dossier ou clé USB", "pk-tag", lambda *_: self._prompt_move_or_copy_to(self.selected_paths, is_move=True))
        self.btn_act_rename = _mk_act("Renommer", "Renommer (F2)", "pk-tag", lambda *_: self.selected_item_path and self._prompt_rename(self.selected_item_path))
        self.btn_act_zip = _mk_act("Zip", "Compresser la sélection en archive .zip", "pk-tag", lambda *_: self._compress_selected())
        self.btn_act_props = _mk_act("Propriétés", "Propriétés complètes (Alt+Entrée)", "pk-tag", lambda *_: self.open_properties_dialog(paths=list(self.selected_paths)))
        self.btn_act_delete = _mk_act("Supprimer", "Envoyer à la corbeille (Suppr)", "pk-tag-danger", lambda *_: self._delete_paths(list(self.selected_paths)))
        self.btn_act_undo = _mk_act("↶", "Annuler la dernière opération (Ctrl+Z)", "pk-ghost", lambda *_: self.undo_last_action())
        self.btn_act_clear = _mk_act("×", "Effacer la sélection (Échap)", "pk-ghost", lambda *_: self.clear_selection())
        content_box.pack_start(self.selection_bar, False, False, 0)

        # Ligne 5 : Bannière Corbeille (visible uniquement dans la corbeille)
        self.trash_banner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.trash_banner.get_style_context().add_class("pk-trash-banner")
        self.trash_banner.set_no_show_all(True)
        self.trash_banner.hide()
        lbl_tb_info = Gtk.Label(label="Corbeille — les éléments supprimés peuvent être restaurés ou effacés définitivement.", xalign=0)
        lbl_tb_info.set_ellipsize(Pango.EllipsizeMode.END)
        lbl_tb_info.get_style_context().add_class("pk-muted")
        self.trash_banner.pack_start(lbl_tb_info, True, True, 0)
        btn_empty_trash = Gtk.Button(label="Vider la corbeille")
        btn_empty_trash.get_style_context().add_class("pk-tag-danger")
        btn_empty_trash.connect("clicked", lambda *_: self._prompt_empty_trash())
        self.trash_banner.pack_end(btn_empty_trash, False, False, 0)
        content_box.pack_start(self.trash_banner, False, False, 0)

        # Ligne 6 : Split horizontal Liste/Grille <-> Volet Aperçu droit
        self.preview_paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        self.preview_paned.set_wide_handle(False)
        self.preview_paned.connect("notify::position", self._on_preview_paned_changed)
        content_box.pack_start(self.preview_paned, True, True, 0)

        files_pane_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        # En-têtes de colonnes triables (visibles en vue `list` uniquement)
        self.col_header_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.col_header_box.get_style_context().add_class("pk-col-header")
        self.col_header_box.set_no_show_all(True)
        self._col_hdr_buttons: Dict[str, Gtk.Button] = {}
        self._build_column_headers()
        files_pane_box.pack_start(self.col_header_box, False, False, 0)

        scroll_files = Gtk.ScrolledWindow()
        scroll_files.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll_files.set_hexpand(True)
        scroll_files.set_vexpand(True)

        files_event_bg = Gtk.EventBox()
        files_event_bg.set_visible_window(False)
        files_event_bg.connect("button-press-event", self._on_empty_area_button_press)
        self._attach_drop_target(files_event_bg, lambda paths: self._handle_dropped_paths(paths, self.current_dir, is_move=True))

        self.files_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.files_box.get_style_context().add_class("pk-files-list")
        files_event_bg.add(self.files_box)
        scroll_files.add(files_event_bg)
        files_pane_box.pack_start(scroll_files, True, True, 0)

        self.preview_paned.pack1(files_pane_box, resize=True, shrink=True)

        # Volet Aperçu & Propriétés rapides (à droite)
        self.preview_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.preview_wrap.get_style_context().add_class("pk-preview-pane")
        self.preview_wrap.set_size_request(185, -1)
        self.preview_wrap.set_no_show_all(True)
        self._build_preview_pane()
        self.preview_paned.pack2(self.preview_wrap, resize=False, shrink=True)
        if self.show_preview_pane:
            self.preview_wrap.show()
            for ch in self.preview_wrap.get_children():
                ch.show_all()
        else:
            self.preview_wrap.hide()

        # 3. TERMINAL INTÉGRÉ PUR (Gtk.Box parent obligatoire, repliable via F4)
        self.term_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.term_wrap.get_style_context().add_class("pk-term-wrap")
        self.term_wrap.set_size_request(-1, 45)
        self.term_wrap.set_no_show_all(True)
        self.vpaned.pack2(self.term_wrap, resize=True, shrink=True)

        self.vte_term = Vte.Terminal()
        self.vte_term.set_size(40, 8)
        self.vte_term.set_scrollback_lines(4000)
        self.vte_term.set_font(Pango.FontDescription("Monospace 10"))
        self.vte_term.connect("key-press-event", self._on_vte_key_press)
        self.vte_term.connect("child-exited", self._on_vte_child_exited)
        self._apply_vte_colors()
        if self._spawn_shell_enabled:
            self._spawn_shell_in_vte()

        self.term_wrap.pack_start(self.vte_term, True, True, 0)
        if self.show_terminal_panel:
            self.term_wrap.show()
            self.vte_term.show()
        else:
            self.term_wrap.hide()

        # 4. BARRE D'ÉTAT INFÉRIEURE (compteurs, presse-papiers, espace disque libre, poignée)
        bottom_grip_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        bottom_grip_row.get_style_context().add_class("pk-status-bar")

        self.lbl_status_count = Gtk.Label(label="", xalign=0)
        self.lbl_status_count.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_status_count.get_style_context().add_class("pk-muted")
        bottom_grip_row.pack_start(self.lbl_status_count, False, False, 2)

        self.lbl_clipboard_hint = Gtk.Label(label="", xalign=0)
        self.lbl_clipboard_hint.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_clipboard_hint.set_max_width_chars(38)
        self.lbl_clipboard_hint.get_style_context().add_class("pk-muted")
        bottom_grip_row.pack_start(self.lbl_clipboard_hint, True, True, 4)

        resize_event = Gtk.EventBox()
        resize_event.set_visible_window(False)
        resize_event.connect("button-press-event", self._on_resize_grip_press)
        lbl_grip = Gtk.Label(label="◢")
        lbl_grip.set_tooltip_text("Redimensionner la fenêtre")
        lbl_grip.get_style_context().add_class("pk-muted")
        resize_event.add(lbl_grip)
        self.resize_event = resize_event
        bottom_grip_row.pack_end(resize_event, False, False, 2)

        self.lbl_disk_free = Gtk.Label(label="", xalign=1)
        self.lbl_disk_free.get_style_context().add_class("pk-muted")
        bottom_grip_row.pack_end(self.lbl_disk_free, False, False, 6)
        root_box.pack_end(bottom_grip_row, False, False, 0)

        self._sync_view_mode_buttons()
        self._build_settings_overlay()

    def _build_column_headers(self) -> None:
        for ch in self.col_header_box.get_children():
            self.col_header_box.remove(ch)

        lead_spacer = Gtk.Box()
        lead_spacer.set_size_request(48, -1)
        self.col_header_box.pack_start(lead_spacer, False, False, 0)

        def _hdr(
            col_id: str,
            title: str,
            xalign: float = 0.0,
            min_w: int = -1,
            expand: bool = False,
        ) -> None:
            arrow = (" ↓" if self.sort_desc else " ↑") if self.sort_by == col_id else ""
            b = Gtk.Button(label=f"{title}{arrow}")
            b.set_relief(Gtk.ReliefStyle.NONE)
            b.set_can_focus(False)
            b.get_style_context().add_class("pk-col-hdr-btn")
            for c in b.get_children():
                if isinstance(c, Gtk.Label):
                    c.set_xalign(xalign)
            if min_w > 0:
                b.set_size_request(min_w, -1)
            b.connect("clicked", lambda *_, cid=col_id: self.set_sort(cid))
            self._col_hdr_buttons[col_id] = b
            self.col_header_box.pack_start(b, expand, expand, 0)

        _hdr("name", "NOM", xalign=0.0, expand=True)
        _hdr("type", "TYPE", xalign=0.0, min_w=104)
        _hdr("size", "TAILLE", xalign=1.0, min_w=68)
        _hdr("mtime", "MODIFIÉ", xalign=1.0, min_w=96)

    def _build_preview_pane(self) -> None:
        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        lbl_h = Gtk.Label(label="APERÇU & INFOS", xalign=0)
        lbl_h.get_style_context().add_class("pk-sidebar-header")
        hdr.pack_start(lbl_h, True, True, 0)
        btn_x = Gtk.Button(label="×")
        btn_x.set_relief(Gtk.ReliefStyle.NONE)
        btn_x.set_can_focus(False)
        btn_x.set_tooltip_text("Masquer le volet d'aperçu (F9)")
        btn_x.get_style_context().add_class("pk-ghost")
        btn_x.connect("clicked", lambda *_: self.toggle_preview_pane(force=False))
        hdr.pack_end(btn_x, False, False, 0)
        self.preview_wrap.pack_start(hdr, False, False, 0)

        self.preview_scroll = Gtk.ScrolledWindow()
        self.preview_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.preview_scroll.set_vexpand(True)

        self.preview_content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.preview_scroll.add(self.preview_content_box)
        self.preview_wrap.pack_start(self.preview_scroll, True, True, 0)

    # --- Panneau Paramètres (⚙ ou Ctrl+,) ---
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

        # ONGLET 1 : GÉNÉRAL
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

        # ONGLET 2 : CLOUD & COFFRE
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

        # ONGLET 3 : AGENT IA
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

        # ONGLET 4 : RÉSEAU & HUD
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

    # --- Helpers Drag & Drop (`text/uri-list`) ---
    def _attach_drag_source(self, widget: Gtk.Widget, item_path: Path) -> None:
        widget.drag_source_set(
            Gdk.ModifierType.BUTTON1_MASK,
            [_DND_TARGET_URI],
            Gdk.DragAction.COPY | Gdk.DragAction.MOVE,
        )

        def _on_drag_begin(*_a: Any) -> None:
            self._is_dragging_out = True

        def _on_drag_end(*_a: Any) -> None:
            self._is_dragging_out = False

        def _on_drag_data_get(_w: Gtk.Widget, _ctx: Any, sel: Gtk.SelectionData, _info: int, _t: int) -> None:
            if item_path in self.selected_paths:
                payload_paths = list(self.selected_paths)
            else:
                payload_paths = [item_path]
            raw = encode_uri_list_drag(payload_paths)
            sel.set(Gdk.Atom.intern("text/uri-list", False), 8, raw)

        widget.connect("drag-begin", _on_drag_begin)
        widget.connect("drag-end", _on_drag_end)
        widget.connect("drag-data-get", _on_drag_data_get)

    def _attach_drop_target(
        self,
        widget: Gtk.Widget,
        on_drop_paths: Any,
        highlight_widget: Optional[Gtk.Widget] = None,
    ) -> None:
        widget.drag_dest_set(
            Gtk.DestDefaults.ALL,
            [_DND_TARGET_URI],
            Gdk.DragAction.COPY | Gdk.DragAction.MOVE,
        )
        hl = highlight_widget or widget

        def _on_motion(_w: Gtk.Widget, _ctx: Any, _x: int, _y: int, _t: int) -> bool:
            hl.get_style_context().add_class("pk-drop-hover")
            return False

        def _on_leave(*_a: Any) -> None:
            hl.get_style_context().remove_class("pk-drop-hover")

        def _on_data_received(_w: Gtk.Widget, _ctx: Any, _x: int, _y: int, sel: Gtk.SelectionData, _info: int, _t: int) -> None:
            hl.get_style_context().remove_class("pk-drop-hover")
            raw = sel.get_data()
            if not raw:
                return
            dropped = parse_uri_list_drop(raw.decode("utf-8", errors="ignore"))
            if dropped:
                on_drop_paths(dropped)

        widget.connect("drag-motion", _on_motion)
        widget.connect("drag-leave", _on_leave)
        widget.connect("drag-data-received", _on_data_received)

    def _handle_dropped_paths(self, dropped: List[Path], dest_dir: Path, is_move: bool = True) -> None:
        res = batch_paste_items(dropped, dest_dir, is_cut=is_move, storage_engine=self.storage_engine)
        if res["moved_pairs"]:
            self._push_undo({"type": "move", "pairs": res["moved_pairs"]})
        if res["errors"]:
            self._show_status_notice("; ".join(res["errors"])[:120])
        else:
            op = "déplacé(s)" if is_move else "copié(s)"
            self._show_status_notice(f"{len(res['ok_paths'])} élément(s) {op} → {dest_dir.name or dest_dir}")
        self.refresh_all()

    def _on_drop_to_trash(self, dropped: List[Path]) -> None:
        self._delete_paths(dropped)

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

    def _open_dir_in_external_terminal(self, target_dir: Path) -> None:
        kitty_conf = PROJECT_ROOT / "overlay-os" / "kitty" / "kitty.conf"
        if shutil.which("kitty"):
            cmd = ["kitty"]
            if kitty_conf.is_file():
                cmd += ["--config", str(kitty_conf)]
            cmd += ["--directory", str(target_dir)]
            try:
                subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                return
            except OSError:
                pass
        self.toggle_terminal(force=True)
        self.vte_term.grab_focus()
        self.vte_term.feed_child(f" cd {shlex.quote(str(target_dir))}\n".encode("utf-8"))

    # --- Rechargement externe & Surveillance (FS + Settings + Hot-plug USB) ---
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
        self._cached_bstat_ts = 0.0
        self._comp_sig = None
        self._net_targets_sig = None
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

        self._poll_tick_count += 1
        if self._poll_tick_count % 4 == 0 and os.environ.get("PROJECT_K_DRY_RUN") != "1":
            self._refresh_volumes_async(force=False)

        return True

    def _update_dir_mtime(self) -> None:
        try:
            self._last_dir_mtime = self.current_dir.stat().st_mtime
        except Exception:
            self._last_dir_mtime = 0.0

    def _compute_volumes_sig(self, vols: List[Dict[str, Any]]) -> str:
        return json.dumps(
            [
                (
                    v.get("id"),
                    v.get("mounted"),
                    v.get("mountpoint"),
                    v.get("used_pct"),
                    v.get("size_bytes"),
                    v.get("label"),
                )
                for v in vols
            ],
            sort_keys=True,
        )

    def _refresh_volumes_async(self, force: bool = False) -> None:
        if self._volumes_refreshing:
            return
        if os.environ.get("PROJECT_K_DRY_RUN") == "1":
            vols = list_explorer_volumes(dry_run=True)
            sig = self._compute_volumes_sig(vols)
            if force or sig != self._volumes_sig:
                self._volumes = vols
                self._volumes_sig = sig
                self._rebuild_drives_sidebar()
            return
        self._volumes_refreshing = True

        def _worker() -> None:
            try:
                vols = list_explorer_volumes(dry_run=False)
            except Exception:
                vols = []

            def _done() -> bool:
                self._volumes_refreshing = False
                sig = self._compute_volumes_sig(vols)
                if force or sig != self._volumes_sig:
                    self._volumes = vols
                    self._volumes_sig = sig
                    self._rebuild_drives_sidebar()
                return False

            GLib.idle_add(_done)

        threading.Thread(target=_worker, daemon=True).start()

    # --- Navigation, Vues & Tri ---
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

    def _navigate_parent(self) -> None:
        if self.current_dir.parent != self.current_dir:
            self.navigate_to(self.current_dir.parent)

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
        self.selected_paths = []
        self._selection_anchor = None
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

    def _sync_view_mode_buttons(self) -> None:
        mapping = (
            ("list", self.btn_view_list),
            ("grid", self.btn_view_grid),
            ("compact", self.btn_view_compact),
        )
        for vm, btn in mapping:
            ctx = btn.get_style_context()
            ctx.remove_class("pk-seg-btn-active")
            ctx.remove_class("pk-seg-btn")
            ctx.remove_class("pk-tag-active")
            ctx.remove_class("pk-ghost")
            ctx.add_class("pk-seg-btn-active" if self.view_mode == vm else "pk-seg-btn")
        if hasattr(self, "col_header_box"):
            if self.view_mode == "list":
                self.col_header_box.show()
                for ch in self.col_header_box.get_children():
                    ch.show_all()
            else:
                self.col_header_box.hide()

    def set_view_mode(self, mode: str, persist: bool = True) -> None:
        clean = mode.lower().strip()
        if clean not in ("list", "grid", "compact"):
            return
        self.view_mode = clean
        if persist:
            self.theme_engine.settings = atomic_update_json(
                self.theme_engine.config_path,
                lambda d: d.__setitem__("file_view_mode", clean),
                default_factory=default_settings_dict,
            )
            self._record_own_settings_mtime()
        self._sync_view_mode_buttons()
        self.refresh_files()

    def toggle_preview_pane(self, force: Optional[bool] = None, persist: bool = True) -> None:
        target = (not self.show_preview_pane) if force is None else bool(force)
        self.show_preview_pane = target
        ctx = self.btn_toggle_preview.get_style_context()
        ctx.remove_class("pk-win-btn-active")
        ctx.remove_class("pk-tag-active")
        ctx.remove_class("pk-win-btn")
        ctx.add_class("pk-win-btn-active" if target else "pk-win-btn")
        if target:
            self.preview_wrap.show()
            for ch in self.preview_wrap.get_children():
                ch.show_all()
            self._update_preview_pane()
            GLib.idle_add(self._sync_preview_paned_position)
        else:
            self.preview_wrap.hide()
        if persist:
            self.theme_engine.settings = atomic_update_json(
                self.theme_engine.config_path,
                lambda d: d.__setitem__("show_preview_pane", target),
                default_factory=default_settings_dict,
            )
            self._record_own_settings_mtime()

    def _sync_terminal_vpaned_height(self) -> bool:
        if not self.show_terminal_panel or not self.term_wrap.get_visible():
            return False
        h = int(self.vpaned.get_allocated_height())
        if h >= 260:
            cur_v = int(self.vpaned.get_position())
            min_term_h = 135
            if cur_v > h - min_term_h or cur_v < 160:
                target_v = max(180, min(h - min_term_h, int(h * 0.68)))
                self._suppress_paned_save = True
                try:
                    self.vpaned.set_position(target_v)
                finally:
                    self._suppress_paned_save = False
        return False

    def toggle_terminal(self, force: Optional[bool] = None, persist: bool = True) -> None:
        target = (not self.show_terminal_panel) if force is None else bool(force)
        self.show_terminal_panel = target
        ctx = self.btn_toggle_term.get_style_context()
        ctx.remove_class("pk-win-btn-active")
        ctx.remove_class("pk-tag-active")
        ctx.remove_class("pk-win-btn")
        ctx.add_class("pk-win-btn-active" if target else "pk-win-btn")
        if target:
            self.term_wrap.show()
            self.vte_term.show()
            self._sync_terminal_vpaned_height()
            GLib.idle_add(self._sync_terminal_vpaned_height)
            self.vte_term.grab_focus()
        else:
            self.term_wrap.hide()
        if persist:
            self.theme_engine.settings = atomic_update_json(
                self.theme_engine.config_path,
                lambda d: d.__setitem__("show_terminal_panel", target),
                default_factory=default_settings_dict,
            )
            self._record_own_settings_mtime()

    def set_sort(self, col_id: str) -> None:
        if col_id not in ("name", "type", "size", "mtime"):
            return
        if self.sort_by == col_id:
            self.sort_desc = not self.sort_desc
        else:
            self.sort_by = col_id
            self.sort_desc = col_id in ("size", "mtime")
        self._sync_sort_labels()
        self.refresh_files()

    def _cycle_sort_mode(self) -> None:
        # Garde les 2 premiers passages ("name", True) puis ("size", True) pour compatibilité tests
        order = [("name", False), ("name", True), ("size", True), ("mtime", True), ("type", False)]
        try:
            idx = order.index((self.sort_by, self.sort_desc))
        except ValueError:
            idx = -1
        self.sort_by, self.sort_desc = order[(idx + 1) % len(order)]
        self._sync_sort_labels()
        self.refresh_files()

    def _sync_sort_labels(self) -> None:
        names = {"name": "nom", "size": "taille", "mtime": "date", "type": "type"}
        arrow = "↓" if self.sort_desc else "↑"
        self.btn_sort.set_label(f"tri: {names.get(self.sort_by, self.sort_by)} {arrow}")
        if hasattr(self, "col_header_box"):
            self._build_column_headers()
            if self.view_mode == "list":
                self.col_header_box.show()
                for ch in self.col_header_box.get_children():
                    ch.show_all()
            else:
                self.col_header_box.hide()

    def _rebuild_breadcrumbs(self) -> None:
        if not hasattr(self, "breadcrumb_box"):
            return
        for ch in self.breadcrumb_box.get_children():
            self.breadcrumb_box.remove(ch)

        self.btn_nav_back.set_sensitive(self._nav_index > 0)
        self.btn_nav_fwd.set_sensitive(self._nav_index + 1 < len(self._nav_history))
        self.btn_nav_up.set_sensitive(self.current_dir.parent != self.current_dir)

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

        if len(segments) > 5:
            segments = [segments[0], ("…", segments[-5][1])] + segments[-4:]

        for idx, (label, path_target) in enumerate(segments):
            if idx > 0:
                sep = Gtk.Label(label="/")
                sep.get_style_context().add_class("pk-muted")
                self.breadcrumb_box.pack_start(sep, False, False, 0)
            is_last = idx == len(segments) - 1
            b = Gtk.Button(label=label if len(label) <= 20 else label[:18] + "…")
            b.set_relief(Gtk.ReliefStyle.NONE)
            b.set_can_focus(False)
            b.set_tooltip_text(str(path_target))
            b.get_style_context().add_class("pk-accent" if is_last else "pk-ghost")
            b.connect("clicked", lambda *_, p=path_target: self.navigate_to(p))
            self.breadcrumb_box.pack_start(b, False, False, 0)
        self.breadcrumb_box.show_all()

    # --- Barre latérale : Emplacements / Épinglés / Disques & USB ---
    def _set_sidebar_btn_active(self, btn: Gtk.Widget, is_cur: bool, active_icon_css: Optional[bool] = None) -> None:
        ctx = btn.get_style_context()
        ctx.remove_class("pk-ghost-active")
        ctx.remove_class("pk-ghost")
        ctx.add_class("pk-ghost-active" if is_cur else "pk-ghost")
        if active_icon_css is None:
            return
        if isinstance(btn, Gtk.Container):
            for ch in btn.get_children():
                if isinstance(ch, Gtk.Container):
                    for sub in ch.get_children():
                        if isinstance(sub, Gtk.Image):
                            ictx = sub.get_style_context()
                            ictx.remove_class("pk-icon-dir")
                            ictx.remove_class("pk-icon-file")
                            ictx.add_class("pk-icon-dir" if active_icon_css else "pk-icon-file")
                            break

    def _rebuild_places_sidebar(self) -> None:
        if not hasattr(self, "places_list_box"):
            return
        places = discover_standard_places()
        sig = [(pl["name"], pl["path"]) for pl in places]
        cur_str = str(self.current_dir.resolve())
        if sig == self._places_sig and self._places_widgets:
            for p_str, btn in self._places_widgets:
                is_cur = p_str == cur_str
                self._set_sidebar_btn_active(btn, is_cur, active_icon_css=is_cur)
            return
        self._places_sig = sig
        for ch in self.places_list_box.get_children():
            self.places_list_box.remove(ch)
        self._places_widgets.clear()
        for pl in places:
            p_path = Path(pl["path"])
            p_res = str(p_path.resolve())
            is_cur = p_res == cur_str
            btn = Gtk.Button()
            btn.set_relief(Gtk.ReliefStyle.NONE)
            btn.set_can_focus(False)
            btn.set_halign(Gtk.Align.FILL)
            btn.add(
                _make_icon_label_box(
                    pl["icon"],
                    pl["name"],
                    "pk-icon-dir" if is_cur else "pk-icon-file",
                    pixel_size=13,
                    spacing=6,
                )
            )
            btn.set_tooltip_text(str(p_path))
            btn.get_style_context().add_class("pk-ghost-active" if is_cur else "pk-ghost")
            btn.connect("clicked", lambda *_, target=p_path: self.navigate_to(target))
            self._attach_drop_target(btn, lambda paths, dst=p_path: self._handle_dropped_paths(paths, dst, is_move=True), highlight_widget=btn)
            self.places_list_box.pack_start(btn, False, False, 0)
            self._places_widgets.append((p_res, btn))
        self.places_list_box.show_all()

    def _sync_drives_active_highlight(self) -> None:
        if not self._drive_widgets:
            return
        cur_str = str(self.current_dir.resolve())
        for mp, mounted, is_usb, btn_main in self._drive_widgets:
            is_cur = bool(mounted and mp and (cur_str == mp or (mp != "/" and cur_str.startswith(mp.rstrip("/") + "/"))))
            ctx = btn_main.get_style_context()
            ctx.remove_class("pk-ghost-active")
            ctx.remove_class("pk-ghost")
            ctx.add_class("pk-ghost-active" if is_cur else "pk-ghost")
            for vbox in btn_main.get_children():
                if isinstance(vbox, Gtk.Box):
                    for title_box in vbox.get_children():
                        if isinstance(title_box, Gtk.Box):
                            for sub in title_box.get_children():
                                if isinstance(sub, Gtk.Image):
                                    ictx = sub.get_style_context()
                                    ictx.remove_class("pk-icon-dir")
                                    ictx.remove_class("pk-icon-file")
                                    ictx.add_class("pk-icon-dir" if (is_usb or is_cur) else "pk-icon-file")
                                    break
                            break
                    break

    def _rebuild_drives_sidebar(self) -> None:
        if not hasattr(self, "drives_list_box"):
            return
        for ch in self.drives_list_box.get_children():
            self.drives_list_box.remove(ch)
        self._drive_widgets.clear()
        if not self._volumes:
            lbl_none = Gtk.Label(label="aucun disque détecté", xalign=0)
            lbl_none.set_ellipsize(Pango.EllipsizeMode.END)
            lbl_none.set_max_width_chars(1)
            lbl_none.get_style_context().add_class("pk-drive-meta")
            lbl_none.set_margin_start(8)
            self.drives_list_box.pack_start(lbl_none, False, False, 2)
            self.drives_list_box.show_all()
            return

        cur_str = str(self.current_dir.resolve())
        for vol in self._volumes:
            is_usb = vol.get("kind") == "usb"
            mounted = bool(vol.get("mounted"))
            mp = str(vol.get("mountpoint") or "")
            is_cur = bool(mounted and mp and (cur_str == mp or (mp != "/" and cur_str.startswith(mp.rstrip("/") + "/"))))

            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
            row.get_style_context().add_class("pk-drive-row")

            btn_main = Gtk.Button()
            btn_main.set_relief(Gtk.ReliefStyle.NONE)
            btn_main.set_can_focus(False)
            btn_main.set_halign(Gtk.Align.FILL)
            btn_main.get_style_context().add_class("pk-ghost-active" if is_cur else "pk-ghost")

            vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            icon_name = "drive-removable-media-usb-symbolic" if is_usb else "drive-harddisk-symbolic"
            title_box = _make_icon_label_box(
                icon_name,
                str(vol.get("name") or vol.get("part_name") or "Disque"),
                "pk-icon-dir" if (is_usb or is_cur) else "pk-icon-file",
                pixel_size=13,
                spacing=6,
            )
            vbox.pack_start(title_box, False, False, 0)

            if mounted and vol.get("usage_summary"):
                meta_txt = vol["usage_summary"]
            else:
                state_lbl = "non montée" if not mounted else "montée"
                fs_lbl = str(vol.get("fstype") or "")
                meta_txt = f"{vol.get('size_human', '')} · {fs_lbl} · {state_lbl}".strip(" ·")
            lbl_meta = Gtk.Label(label=meta_txt, xalign=0)
            lbl_meta.set_ellipsize(Pango.EllipsizeMode.END)
            lbl_meta.set_max_width_chars(1)
            lbl_meta.set_hexpand(True)
            lbl_meta.set_margin_start(19)
            lbl_meta.get_style_context().add_class("pk-drive-meta")
            vbox.pack_start(lbl_meta, False, False, 0)

            if mounted and float(vol.get("used_pct") or 0.0) >= 0:
                pbar = Gtk.ProgressBar()
                pbar.set_fraction(min(1.0, max(0.0, float(vol.get("used_pct") or 0.0) / 100.0)))
                pbar.set_size_request(24, -1)
                pbar.set_hexpand(True)
                pbar.get_style_context().add_class("pk-drive-bar")
                pbar.set_margin_start(19)
                vbox.pack_start(pbar, False, False, 1)

            btn_main.add(vbox)
            tip_lines = [
                f"{vol.get('name')} ({vol.get('part_path')})",
                f"Taille : {vol.get('size_human')} · FS : {vol.get('fstype')}",
                f"Montage : {mp if mounted else 'Non montée (clic pour monter)'}",
            ]
            if vol.get("usb_speed"):
                tip_lines.append(f"USB : {vol['usb_speed']} (port {vol.get('usb_port', '?')})")
            tip_lines.append("Clic droit : propriétés, monter/démonter, éjecter")
            btn_main.set_tooltip_text("\n".join(tip_lines))
            btn_main.connect("clicked", lambda *_, v=vol: self._on_volume_clicked(v))
            btn_main.connect("button-press-event", self._on_volume_button_press, vol)
            self._drive_widgets.append((mp, mounted, is_usb, btn_main))
            row.pack_start(btn_main, True, True, 0)

            if mounted and mp:
                self._attach_drop_target(
                    btn_main,
                    lambda paths, dst=Path(mp), usb=is_usb: self._handle_dropped_paths(paths, dst, is_move=not usb),
                    highlight_widget=row,
                )

            if is_usb:
                btn_ej = Gtk.Button(label="⏏")
                btn_ej.set_relief(Gtk.ReliefStyle.NONE)
                btn_ej.set_can_focus(False)
                btn_ej.set_valign(Gtk.Align.CENTER)
                btn_ej.set_tooltip_text("Éjecter la clé USB en toute sécurité")
                btn_ej.get_style_context().add_class("pk-eject-btn")
                btn_ej.connect("clicked", lambda *_, v=vol: self._action_volume_eject(v))
                row.pack_end(btn_ej, False, False, 0)

            self.drives_list_box.pack_start(row, False, False, 0)
        self.drives_list_box.show_all()

    def _on_volume_clicked(self, vol: Dict[str, Any]) -> None:
        if vol.get("mounted") and vol.get("mountpoint"):
            self.navigate_to(Path(vol["mountpoint"]))
            return
        self._action_volume_mount(vol, open_after=True)

    def _on_volume_button_press(self, _w: Gtk.Widget, event: Gdk.EventButton, vol: Dict[str, Any]) -> bool:
        if event.button == 3:
            menu = self._build_volume_context_menu(vol)
            menu.show_all()
            menu.popup_at_pointer(event)
            return True
        return False

    def _build_volume_context_menu(self, vol: Dict[str, Any]) -> Gtk.Menu:
        menu = Gtk.Menu()
        mounted = bool(vol.get("mounted"))
        mp = str(vol.get("mountpoint") or "")
        if mounted and mp:
            mi_open = Gtk.MenuItem(label="Ouvrir")
            mi_open.connect("activate", lambda *_: self.navigate_to(Path(mp)))
            menu.append(mi_open)

            mi_term = Gtk.MenuItem(label="Ouvrir dans le terminal")
            mi_term.connect("activate", lambda *_: self._open_dir_in_external_terminal(Path(mp)))
            menu.append(mi_term)

            if vol.get("ejectable"):
                mi_um = Gtk.MenuItem(label="Démonter")
                mi_um.connect("activate", lambda *_: self._action_volume_unmount(vol))
                menu.append(mi_um)
        else:
            mi_mnt = Gtk.MenuItem(label="Monter et ouvrir")
            mi_mnt.connect("activate", lambda *_: self._action_volume_mount(vol, open_after=True))
            menu.append(mi_mnt)

        if vol.get("ejectable"):
            mi_ej = Gtk.MenuItem(label="Éjecter en toute sécurité (⏏)")
            mi_ej.connect("activate", lambda *_: self._action_volume_eject(vol))
            menu.append(mi_ej)

        menu.append(Gtk.SeparatorMenuItem())
        mi_props = Gtk.MenuItem(label="Propriétés du disque / clé USB…")
        mi_props.connect("activate", lambda *_: self.open_properties_dialog(volume=vol))
        menu.append(mi_props)
        return menu

    def _evacuate_if_inside_mountpoint(self, mp: str) -> None:
        if not mp:
            return
        try:
            mp_p = Path(mp).resolve()
            cur_p = self.current_dir.resolve()
            if mp_p != Path("/") and (cur_p == mp_p or cur_p.is_relative_to(mp_p)):
                self.navigate_to(Path.home(), sync_terminal=True)
        except Exception:
            pass

    def _action_volume_mount(self, vol: Dict[str, Any], open_after: bool = True) -> None:
        is_dry = os.environ.get("PROJECT_K_DRY_RUN") == "1"
        self._show_status_notice(f"montage de {vol.get('name')}…")

        def _worker() -> None:
            ok, msg, mp = mount_volume(vol, dry_run=is_dry)

            def _done() -> bool:
                self._show_status_notice(msg)
                self._refresh_volumes_async(force=True)
                if ok and open_after and mp and Path(mp).is_dir():
                    self.navigate_to(Path(mp))
                return False

            GLib.idle_add(_done)

        threading.Thread(target=_worker, daemon=True).start()

    def _action_volume_unmount(self, vol: Dict[str, Any]) -> None:
        mp = str(vol.get("mountpoint") or "")
        self._evacuate_if_inside_mountpoint(mp)
        is_dry = os.environ.get("PROJECT_K_DRY_RUN") == "1"
        self._show_status_notice(f"démontage de {vol.get('name')}…")

        def _worker() -> None:
            _ok, msg = unmount_volume(vol, dry_run=is_dry)

            def _done() -> bool:
                self._show_status_notice(msg)
                self._refresh_volumes_async(force=True)
                return False

            GLib.idle_add(_done)

        threading.Thread(target=_worker, daemon=True).start()

    def _action_volume_eject(self, vol: Dict[str, Any]) -> None:
        mp = str(vol.get("mountpoint") or "")
        self._evacuate_if_inside_mountpoint(mp)
        is_dry = os.environ.get("PROJECT_K_DRY_RUN") == "1"
        self._show_status_notice(f"éjection de {vol.get('name')}…")

        def _worker() -> None:
            _ok, msg = eject_volume(vol, dry_run=is_dry)

            def _done() -> bool:
                self._show_status_notice(msg)
                self._refresh_volumes_async(force=True)
                return False

            GLib.idle_add(_done)

        threading.Thread(target=_worker, daemon=True).start()

    # --- Rafraîchissement global & rendu des 3 modes de vue ---
    def _sync_network_targets_widgets(self) -> None:
        if not hasattr(self, "settings_targets_box"):
            return
        targets = self.ai_agent.get_network_targets()
        sig = json.dumps(targets, sort_keys=True)
        if sig == self._net_targets_sig:
            return
        self._net_targets_sig = sig
        for child in self.settings_targets_box.get_children():
            self.settings_targets_box.remove(child)
        for target in targets:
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

    def _trash_item_count(self) -> int:
        try:
            td = self.storage_engine.trash_dir
            if td.is_dir():
                return sum(1 for _ in td.iterdir())
        except OSError:
            pass
        return 0

    def _is_in_trash_dir(self) -> bool:
        try:
            return self.current_dir.resolve() == self.storage_engine.trash_dir.resolve()
        except OSError:
            return False

    def _update_trash_ui(self) -> None:
        cnt = self._trash_item_count()
        lbl_txt = f"Corbeille ({cnt})" if cnt > 0 else "Corbeille"
        for ch in self._trash_btn_box.get_children():
            if isinstance(ch, Gtk.Label):
                ch.set_text(lbl_txt)
        if hasattr(self, "trash_banner"):
            if self._is_in_trash_dir():
                self.trash_banner.show()
                for ch in self.trash_banner.get_children():
                    ch.show_all()
            else:
                self.trash_banner.hide()

    def refresh_all(self, refresh_volumes: bool = False) -> None:
        active_theme = self.theme_engine.get_active_theme()["id"]
        for tid, btn in self.theme_buttons.items():
            ctx = btn.get_style_context()
            ctx.remove_class("pk-tag")
            ctx.remove_class("pk-tag-active")
            ctx.add_class("pk-tag-active" if tid == active_theme else "pk-tag")

        self._rebuild_places_sidebar()

        comps = self.storage_engine.get_compartments()
        comp_sig = [
            (c["id"], c["name"], c["path"], bool(c.get("is_file")), bool(c.get("exists", True)))
            for c in comps
        ]
        cur_str = str(self.current_dir)
        if comp_sig == self._comp_sig and self._comp_widgets:
            for cid, cpath_str, is_file_pin, btn in self._comp_widgets:
                is_current = (not is_file_pin) and (
                    cur_str == cpath_str
                    or (
                        cid == self.active_compartment
                        and cur_str.startswith(cpath_str + "/")
                        and cid != "user_root"
                    )
                )
                self._set_sidebar_btn_active(btn, is_current)
        else:
            self._comp_sig = comp_sig
            for child in self.comp_list_box.get_children():
                self.comp_list_box.remove(child)
            for child in self.settings_pins_box.get_children():
                self.settings_pins_box.remove(child)
            self._comp_widgets.clear()

            for comp in comps:
                cid = comp["id"]
                cpath = Path(comp["path"]).resolve()
                cpath_str = str(cpath)
                is_file_pin = bool(comp.get("is_file"))
                target_exists = bool(comp.get("exists", True))
                is_current = (not is_file_pin) and (
                    self.current_dir == cpath
                    or (
                        cid == self.active_compartment
                        and cur_str.startswith(cpath_str + "/")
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
                btn.set_can_focus(False)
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
                if not is_file_pin and target_exists:
                    self._attach_drop_target(btn, lambda paths, dst=cpath: self._handle_dropped_paths(paths, dst, is_move=True), highlight_widget=btn)
                self.comp_list_box.pack_start(btn, False, False, 0)
                self._comp_widgets.append((cid, cpath_str, is_file_pin, btn))

                tag_btn = Gtk.Button(label=f"× {comp['name']}")
                tag_btn.set_tooltip_text(f"Retirer {comp['path']} des épinglés")
                tag_btn.get_style_context().add_class("pk-tag")
                tag_btn.connect("clicked", self._on_remove_pin_clicked, cid)
                self.settings_pins_box.add(tag_btn)

            self.comp_list_box.show_all()
            self.settings_pins_box.show_all()

        if refresh_volumes:
            self._refresh_volumes_async(force=True)
        elif not self.drives_list_box.get_children():
            self._rebuild_drives_sidebar()
        else:
            self._sync_drives_active_highlight()
        self._sync_network_targets_widgets()

        home_str = str(Path.home())
        pretty_path = "~" + cur_str[len(home_str) :] if cur_str.startswith(home_str) else cur_str
        self.lbl_path.set_text(pretty_path)
        self.lbl_path.set_tooltip_text(cur_str)

        now_mono = time.monotonic()
        force_bstat = (
            refresh_volumes
            or self._cached_bstat is None
            or (now_mono - self._cached_bstat_ts) > 4.0
        )
        if force_bstat:
            self._cached_bstat = self.storage_engine.get_backend_status()
            self._cached_bstat_ts = now_mono
        bstat = self._cached_bstat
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

        self._update_trash_ui()
        self._sync_clipboard_hint()
        self._rebuild_breadcrumbs()
        self.refresh_files()

    def _sync_clipboard_hint(self) -> None:
        if self.clipboard_items:
            op_lbl = "couper" if self.clipboard_is_cut else "copier"
            if len(self.clipboard_items) == 1:
                txt = f"presse-papiers ({op_lbl}) : {self.clipboard_items[0].name}  [Ctrl+V]"
            else:
                txt = f"presse-papiers ({op_lbl}) : {len(self.clipboard_items)} éléments  [Ctrl+V]"
            self.lbl_clipboard_hint.set_text(txt)
        else:
            self.lbl_clipboard_hint.set_text("")

    def _sorted_items(self, items: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        enriched: List[Dict[str, Any]] = []
        for it in items:
            p = Path(it["abs_path"])
            is_dir = bool(it["is_dir"])
            t_lbl, _mime = describe_file_type(p, is_dir)
            if "mtime" in it:
                mt = float(it["mtime"])
            else:
                try:
                    mt = p.stat().st_mtime
                except OSError:
                    mt = 0.0
            copy_it = dict(it)
            copy_it["type_label"] = t_lbl
            copy_it["mtime"] = mt
            enriched.append(copy_it)

        def _sort_key(it: Dict[str, Any]) -> Any:
            if self.sort_by == "size":
                return (int(it.get("size", 0)), str(it.get("name", "")).lower())
            if self.sort_by == "mtime":
                return (float(it.get("mtime", 0.0)), str(it.get("name", "")).lower())
            if self.sort_by == "type":
                return (str(it.get("type_label", "")).lower(), str(it.get("name", "")).lower())
            return str(it.get("name", "")).lower()

        dirs = sorted((it for it in enriched if it["is_dir"]), key=_sort_key, reverse=self.sort_desc)
        files = sorted((it for it in enriched if not it["is_dir"]), key=_sort_key, reverse=self.sort_desc)
        return (dirs, files)

    def _is_path_selected(self, path_str: str) -> bool:
        return any(str(p) == path_str for p in self.selected_paths)

    def _make_check_button(self, item: Dict[str, Any], abs_path: str) -> Gtk.Button:
        sel = self._is_path_selected(abs_path)
        chk = Gtk.Button(label="☑" if sel else "☐")
        chk.set_relief(Gtk.ReliefStyle.NONE)
        chk.set_can_focus(False)
        chk.set_valign(Gtk.Align.CENTER)
        chk.set_tooltip_text("Sélectionner / désélectionner")
        ctx = chk.get_style_context()
        ctx.add_class("pk-sel-check")
        if sel:
            ctx.add_class("pk-sel-check-active")
        chk.connect("clicked", lambda *_, p=Path(abs_path): self._toggle_select_path(p))
        self._check_buttons[abs_path] = chk
        return chk

    def _wire_item_interactions(self, widget: Gtk.Widget, item: Dict[str, Any], highlight_target: Gtk.Widget) -> None:
        p = Path(item["abs_path"])
        widget.connect("button-press-event", self._on_item_button_press, item)
        self._attach_drag_source(widget, p)
        if item["is_dir"]:
            self._attach_drop_target(
                widget,
                lambda paths, dst=p: self._handle_dropped_paths(paths, dst, is_move=True),
                highlight_widget=highlight_target,
            )

    def _build_item_row_list(self, item: Dict[str, Any]) -> Gtk.EventBox:
        is_dir = bool(item["is_dir"])
        abs_path = str(item["abs_path"])

        row_event = Gtk.EventBox()
        row_event.set_visible_window(True)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        row.get_style_context().add_class("pk-row-dir" if is_dir else "pk-row-file")
        if self._is_path_selected(abs_path):
            row.get_style_context().add_class("pk-row-selected")
        row_event.add(row)
        self._row_widgets[abs_path] = row

        lead_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        lead_box.set_size_request(48, -1)
        chk = self._make_check_button(item, abs_path)
        lead_box.pack_start(chk, False, False, 0)

        icon_name = icon_name_for_path(item["name"], is_dir)
        img = Gtk.Image.new_from_icon_name(icon_name, Gtk.IconSize.MENU)
        img.set_pixel_size(15 if is_dir else 14)
        img.get_style_context().add_class("pk-icon-dir" if is_dir else "pk-icon-file")
        lead_box.pack_start(img, False, False, 0)
        row.pack_start(lead_box, False, False, 0)

        lbl_name = Gtk.Label(label=item["name"], xalign=0.0)
        lbl_name.set_ellipsize(Pango.EllipsizeMode.END)
        lbl_name.set_max_width_chars(1)
        lbl_name.set_hexpand(True)
        lbl_name.get_style_context().add_class("pk-accent" if is_dir else "pk-grid-label")
        row.pack_start(lbl_name, True, True, 0)

        mode = str(item.get("mode") or "local")
        if mode in ("synced", "cloud"):
            btn_mode = Gtk.Button(label=self.MODE_SHORT[mode])
            btn_mode.set_can_focus(False)
            btn_mode.get_style_context().add_class("pk-mode-badge")
            btn_mode.set_tooltip_text(f"Mode : {mode} (clic pour changer)")
            btn_mode.connect("clicked", self._on_cycle_mode, abs_path)
            row.pack_start(btn_mode, False, False, 0)

        lbl_type = Gtk.Label(label=str(item.get("type_label") or ""), xalign=0.0)
        lbl_type.set_size_request(104, -1)
        lbl_type.set_max_width_chars(1)
        lbl_type.set_ellipsize(Pango.EllipsizeMode.END)
        lbl_type.get_style_context().add_class("pk-size-col")
        row.pack_start(lbl_type, False, False, 0)

        sz_txt = "—" if is_dir else format_bytes_human(int(item.get("size", 0)))
        lbl_sz = Gtk.Label(label=sz_txt, xalign=1.0)
        lbl_sz.set_size_request(68, -1)
        lbl_sz.set_max_width_chars(1)
        lbl_sz.set_ellipsize(Pango.EllipsizeMode.END)
        lbl_sz.get_style_context().add_class("pk-size-col")
        row.pack_start(lbl_sz, False, False, 0)

        lbl_mt = Gtk.Label(label=format_mtime_short(float(item.get("mtime", 0.0))), xalign=1.0)
        lbl_mt.set_size_request(96, -1)
        lbl_mt.set_max_width_chars(1)
        lbl_mt.set_ellipsize(Pango.EllipsizeMode.END)
        lbl_mt.get_style_context().add_class("pk-size-col")
        row.pack_start(lbl_mt, False, False, 0)

        tip = f"{item['name']} — {item.get('type_label', '')} ({sz_txt})\nClic : sélectionner · Double-clic : ouvrir · Clic droit : actions"
        row_event.set_tooltip_text(tip)
        self._wire_item_interactions(row_event, item, row)
        return row_event

    def _build_item_row_compact(self, item: Dict[str, Any]) -> Gtk.EventBox:
        is_dir = bool(item["is_dir"])
        abs_path = str(item["abs_path"])

        row_event = Gtk.EventBox()
        row_event.set_visible_window(True)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        row.get_style_context().add_class("pk-row-compact")
        if self._is_path_selected(abs_path):
            row.get_style_context().add_class("pk-row-selected")
        row_event.add(row)
        self._row_widgets[abs_path] = row

        chk = self._make_check_button(item, abs_path)
        row.pack_start(chk, False, False, 0)

        img = Gtk.Image.new_from_icon_name(icon_name_for_path(item["name"], is_dir), Gtk.IconSize.MENU)
        img.set_pixel_size(13)
        img.get_style_context().add_class("pk-icon-dir" if is_dir else "pk-icon-file")
        row.pack_start(img, False, False, 0)

        lbl_name = Gtk.Label(label=f"{item['name']}/" if is_dir else item["name"], xalign=0.0)
        lbl_name.set_ellipsize(Pango.EllipsizeMode.END)
        lbl_name.get_style_context().add_class("pk-accent" if is_dir else "pk-grid-label")
        row.pack_start(lbl_name, True, True, 0)

        if not is_dir:
            lbl_sz = Gtk.Label(label=format_bytes_human(int(item.get("size", 0))), xalign=1.0)
            lbl_sz.get_style_context().add_class("pk-size-col")
            row.pack_end(lbl_sz, False, False, 2)

        self._wire_item_interactions(row_event, item, row)
        return row_event

    def _build_item_card_grid(self, item: Dict[str, Any], gen: int) -> Gtk.EventBox:
        is_dir = bool(item["is_dir"])
        abs_path = str(item["abs_path"])
        p = Path(abs_path)

        ev = Gtk.EventBox()
        ev.set_visible_window(True)

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        card.set_size_request(126, 128)
        card.get_style_context().add_class("pk-grid-card")
        if self._is_path_selected(abs_path):
            card.get_style_context().add_class("pk-row-selected")
        ev.add(card)
        self._row_widgets[abs_path] = card

        top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        chk = self._make_check_button(item, abs_path)
        top_row.pack_start(chk, False, False, 0)
        mode = str(item.get("mode") or "local")
        if mode in ("synced", "cloud"):
            b_m = Gtk.Label(label=self.MODE_SHORT[mode])
            b_m.get_style_context().add_class("pk-mode-badge")
            top_row.pack_end(b_m, False, False, 0)
        card.pack_start(top_row, False, False, 0)

        img = Gtk.Image.new_from_icon_name(icon_name_for_path(item["name"], is_dir), Gtk.IconSize.DIALOG)
        img.set_pixel_size(42)
        img.set_size_request(96, 62)
        img.get_style_context().add_class("pk-icon-dir" if is_dir else "pk-icon-file")
        card.pack_start(img, True, True, 0)

        if not is_dir and p.suffix.lower() in IMAGE_EXTENSIONS and p.exists():
            self._load_thumbnail_async(p, img, 96, 62, gen)

        lbl = Gtk.Label(label=item["name"])
        lbl.set_line_wrap(True)
        lbl.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        lbl.set_lines(2)
        lbl.set_max_width_chars(15)
        lbl.set_ellipsize(Pango.EllipsizeMode.END)
        lbl.set_justify(Gtk.Justification.CENTER)
        lbl.get_style_context().add_class("pk-grid-label")
        card.pack_start(lbl, False, False, 0)

        sub_txt = "Dossier" if is_dir else format_bytes_human(int(item.get("size", 0)))
        sub = Gtk.Label(label=sub_txt)
        sub.get_style_context().add_class("pk-grid-sub")
        card.pack_start(sub, False, False, 0)

        ev.set_tooltip_text(f"{item['name']}\n{item.get('type_label', '')} · {sub_txt}")
        self._wire_item_interactions(ev, item, card)
        return ev

    def _load_thumbnail_async(self, path: Path, img_widget: Gtk.Image, max_w: int, max_h: int, gen: int) -> None:
        try:
            mtime_ns = path.stat().st_mtime_ns
        except OSError:
            return
        cached = self._thumb_cache.get(str(path), mtime_ns, max_w, max_h)
        if cached is not None:
            img_widget.set_from_pixbuf(cached)
            return

        def _worker() -> None:
            pb = load_image_pixbuf(path, max_w, max_h)
            if pb is None:
                return
            self._thumb_cache.put(str(path), mtime_ns, max_w, max_h, pb)

            def _apply() -> bool:
                if gen == self._render_generation:
                    img_widget.set_from_pixbuf(pb)
                return False

            GLib.idle_add(_apply)

        threading.Thread(target=_worker, daemon=True).start()

    def refresh_files(self) -> None:
        self._render_generation += 1
        gen = self._render_generation
        self._update_dir_mtime()
        self._row_widgets.clear()
        self._check_buttons.clear()
        self._items_by_path.clear()
        self._ordered_item_paths.clear()

        for child in self.files_box.get_children():
            self.files_box.remove(child)

        items = self.storage_engine.list_directory(
            self.current_dir, search_query=self.search_query, show_hidden=self.show_hidden
        )
        dirs, files = self._sorted_items(items)
        ordered = dirs + files
        self._current_items = ordered
        for it in ordered:
            p = Path(it["abs_path"])
            self._ordered_item_paths.append(p)
            self._items_by_path[str(p)] = it

        # Filtrer la sélection pour ne conserver que des éléments encore présents
        present_keys = set(self._items_by_path.keys())
        self.selected_paths = [p for p in self.selected_paths if str(p) in present_keys]

        chunk_init = 80
        chunk_step = 60
        use_chunking = len(ordered) > 120

        if not ordered:
            empty = Gtk.Label(
                label="aucun résultat" if self.search_query else "dossier vide",
                xalign=0.5,
            )
            empty.set_margin_top(28)
            empty.get_style_context().add_class("pk-muted")
            self.files_box.pack_start(empty, False, False, 8)
            self.files_box.show_all()
        elif self.view_mode == "grid":
            fb = Gtk.FlowBox()
            fb.set_selection_mode(Gtk.SelectionMode.NONE)
            fb.set_homogeneous(True)
            fb.set_column_spacing(8)
            fb.set_row_spacing(8)
            fb.set_valign(Gtk.Align.START)
            fb.set_max_children_per_line(8)
            fb.set_min_children_per_line(2)
            first_slice = ordered[:chunk_init] if use_chunking else ordered
            for it in first_slice:
                fb.add(self._build_item_card_grid(it, gen))
            self.files_box.pack_start(fb, True, True, 4)
            self.files_box.show_all()
            if use_chunking:
                state_idx = {"i": chunk_init}

                def _append_grid_chunk() -> bool:
                    if gen != self._render_generation:
                        return False
                    start = state_idx["i"]
                    end = min(len(ordered), start + chunk_step)
                    for it in ordered[start:end]:
                        card = self._build_item_card_grid(it, gen)
                        card.show_all()
                        fb.add(card)
                    state_idx["i"] = end
                    return end < len(ordered)

                GLib.idle_add(_append_grid_chunk)
        else:
            builder = self._build_item_row_compact if self.view_mode == "compact" else self._build_item_row_list
            plan: List[Tuple[str, Any]] = []
            if dirs:
                plan.append(("hdr_d", f"DOSSIERS ({len(dirs)})"))
                for it in dirs:
                    plan.append(("item", it))
            if files:
                plan.append(("hdr_f", f"FICHIERS ({len(files)})"))
                for it in files:
                    plan.append(("item", it))

            def _emit_entry(kind: str, payload: Any) -> Gtk.Widget:
                if kind in ("hdr_d", "hdr_f"):
                    hdr = Gtk.Label(label=payload, xalign=0)
                    hdr.get_style_context().add_class("pk-list-section")
                    if kind == "hdr_f" and dirs:
                        hdr.set_margin_top(4)
                    self.files_box.pack_start(hdr, False, False, 0)
                    return hdr
                w_row = builder(payload)
                self.files_box.pack_start(w_row, False, False, 0)
                return w_row

            first_n = min(len(plan), chunk_init + 2) if use_chunking else len(plan)
            for idx in range(first_n):
                _emit_entry(plan[idx][0], plan[idx][1])
            self.files_box.show_all()
            if use_chunking and first_n < len(plan):
                state_idx = {"i": first_n}

                def _append_list_chunk() -> bool:
                    if gen != self._render_generation:
                        return False
                    start = state_idx["i"]
                    end = min(len(plan), start + chunk_step)
                    for idx in range(start, end):
                        w = _emit_entry(plan[idx][0], plan[idx][1])
                        w.show_all()
                    state_idx["i"] = end
                    return end < len(plan)

                GLib.idle_add(_append_list_chunk)

        self._sync_selection_ui()
        self._sync_status_bar(len(dirs), len(files))
        self._update_preview_pane()

    def _sync_status_bar(self, n_dirs: int, n_files: int) -> None:
        if hasattr(self, "lbl_status_count"):
            total_bytes = sum(int(it.get("size", 0)) for it in self._current_items if not it["is_dir"])
            base = f"{n_dirs} dossier(s), {n_files} fichier(s)"
            if n_files > 0:
                base += f" · {format_bytes_human(total_bytes)}"
            if self.selected_paths:
                sel_bytes = sum(
                    int((self._items_by_path.get(str(p)) or {}).get("size", 0))
                    for p in self.selected_paths
                )
                base += f"   |   {len(self.selected_paths)} sélectionné(s)"
                if sel_bytes > 0:
                    base += f" ({format_bytes_human(sel_bytes)})"
            self.lbl_status_count.set_text(base)
        if hasattr(self, "lbl_disk_free"):
            self.lbl_disk_free.set_text(get_path_disk_free_summary(self.current_dir))

    # --- Multi-sélection & Barre d'actions ---
    def _update_selected_row_style(self) -> None:
        sel_keys = {str(p) for p in self.selected_paths}
        for path_key, row_widget in self._row_widgets.items():
            ctx = row_widget.get_style_context()
            if path_key in sel_keys:
                ctx.add_class("pk-row-selected")
            else:
                ctx.remove_class("pk-row-selected")
        for path_key, chk in self._check_buttons.items():
            is_sel = path_key in sel_keys
            chk.set_label("☑" if is_sel else "☐")
            ctx = chk.get_style_context()
            if is_sel:
                ctx.add_class("pk-sel-check-active")
            else:
                ctx.remove_class("pk-sel-check-active")

    def _sync_selection_ui(self) -> None:
        self._update_selected_row_style()
        n_sel = len(self.selected_paths)
        n_clip = len(self.clipboard_items)
        has_undo = bool(self._undo_stack)
        if hasattr(self, "selection_bar"):
            if n_sel > 0 or n_clip > 0 or has_undo:
                if n_sel > 0:
                    sel_bytes = sum(
                        int((self._items_by_path.get(str(p)) or {}).get("size", 0))
                        for p in self.selected_paths
                    )
                    lbl = f"{n_sel} élément(s)" + (f" · {format_bytes_human(sel_bytes)}" if sel_bytes > 0 else "")
                elif n_clip > 0:
                    op = "coupé(s)" if self.clipboard_is_cut else "copié(s)"
                    lbl = f"{n_clip} {op} prêt(s) à coller"
                else:
                    lbl = "Dernière action annulable"
                self.lbl_sel_summary.set_text(lbl)

                def _set_act_vis(btn: Gtk.Button, vis: bool) -> None:
                    btn.set_visible(vis)
                    par = btn.get_parent()
                    if par is not None:
                        par.set_visible(vis)

                _set_act_vis(self.btn_act_open, n_sel == 1)
                _set_act_vis(self.btn_act_copy, n_sel >= 1)
                _set_act_vis(self.btn_act_cut, n_sel >= 1)
                _set_act_vis(self.btn_act_paste, n_clip >= 1)
                if n_clip >= 1:
                    self.btn_act_paste.set_label(f"Coller ({n_clip})")
                _set_act_vis(self.btn_act_move, n_sel >= 1)
                _set_act_vis(self.btn_act_rename, n_sel == 1)
                _set_act_vis(self.btn_act_zip, n_sel >= 1)
                _set_act_vis(self.btn_act_props, n_sel >= 1)
                _set_act_vis(self.btn_act_delete, n_sel >= 1)
                _set_act_vis(self.btn_act_undo, has_undo)
                _set_act_vis(self.btn_act_clear, n_sel >= 1)
                self.lbl_sel_summary.show()
                if hasattr(self, "_sel_actions_flow"):
                    self._sel_actions_flow.show()
                self.selection_bar.show()
            else:
                self.selection_bar.hide()

        n_dirs = sum(1 for it in self._current_items if it["is_dir"])
        n_files = len(self._current_items) - n_dirs
        if hasattr(self, "lbl_status_count"):
            total_bytes = sum(int(it.get("size", 0)) for it in self._current_items if not it["is_dir"])
            base = f"{n_dirs} dossier(s), {n_files} fichier(s)"
            if n_files > 0:
                base += f" · {format_bytes_human(total_bytes)}"
            if n_sel > 0:
                sel_bytes = sum(
                    int((self._items_by_path.get(str(p)) or {}).get("size", 0))
                    for p in self.selected_paths
                )
                base += f"   |   {n_sel} sélectionné(s)"
                if sel_bytes > 0:
                    base += f" ({format_bytes_human(sel_bytes)})"
            self.lbl_status_count.set_text(base)

    def _select_single_path(self, path: Path) -> None:
        self.selected_paths = [path]
        self._selection_anchor = path
        self._sync_selection_ui()
        self._update_preview_pane()

    def _toggle_select_path(self, path: Path) -> None:
        p_str = str(path)
        existing = [p for p in self.selected_paths if str(p) == p_str]
        if existing:
            self.selected_paths = [p for p in self.selected_paths if str(p) != p_str]
        else:
            self.selected_paths.append(path)
            self._selection_anchor = path
        self._sync_selection_ui()
        self._update_preview_pane()

    def _range_select_to(self, target_path: Path) -> None:
        ordered_strs = [str(p) for p in self._ordered_item_paths]
        if str(target_path) not in ordered_strs:
            self._select_single_path(target_path)
            return
        anchor = self._selection_anchor
        if anchor is None or str(anchor) not in ordered_strs:
            self._select_single_path(target_path)
            return
        i0 = ordered_strs.index(str(anchor))
        i1 = ordered_strs.index(str(target_path))
        lo, hi = (i0, i1) if i0 <= i1 else (i1, i0)
        self.selected_paths = list(self._ordered_item_paths[lo : hi + 1])
        self._sync_selection_ui()
        self._update_preview_pane()

    def select_all_items(self) -> None:
        self.selected_paths = list(self._ordered_item_paths)
        if self.selected_paths:
            self._selection_anchor = self.selected_paths[0]
        self._sync_selection_ui()
        self._update_preview_pane()

    def clear_selection(self) -> None:
        self.selected_paths = []
        self._selection_anchor = None
        self._sync_selection_ui()
        self._update_preview_pane()

    def _on_item_button_press(self, widget: Gtk.Widget, event: Gdk.EventButton, item: Dict[str, Any]) -> bool:
        p = Path(item["abs_path"])
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        shift = bool(event.state & Gdk.ModifierType.SHIFT_MASK)

        if event.button == 3:
            if not self._is_path_selected(str(p)):
                self._select_single_path(p)
            self._show_context_menu(event, item if len(self.selected_paths) <= 1 else None)
            return True

        if event.button == 1:
            if event.type in (Gdk.EventType._2BUTTON_PRESS, Gdk.EventType.DOUBLE_BUTTON_PRESS):
                self._on_item_activated(None, item)
                return True
            if ctrl:
                self._toggle_select_path(p)
            elif shift:
                self._range_select_to(p)
            else:
                self._select_single_path(p)
            return True
        return False

    def _on_empty_area_button_press(self, widget: Gtk.Widget, event: Gdk.EventButton) -> bool:
        if event.button == 1:
            self.clear_selection()
            return True
        if event.button == 3:
            self._show_context_menu(event, None, force_folder_menu=True)
            return True
        return False

    # --- Volet Aperçu & Propriétés Rapides ---
    def _update_preview_pane(self) -> None:
        if not hasattr(self, "preview_content_box") or not self.show_preview_pane:
            return
        if self._preview_worker_timer:
            try:
                GLib.source_remove(self._preview_worker_timer)
            except Exception:
                pass
            self._preview_worker_timer = None
        self._preview_generation += 1
        gen = self._preview_generation
        for ch in self.preview_content_box.get_children():
            self.preview_content_box.remove(ch)

        n_sel = len(self.selected_paths)
        if n_sel == 0:
            self._render_preview_current_dir()
            self.preview_content_box.show_all()
            return
        if n_sel > 1:
            self._render_preview_multi(list(self.selected_paths), gen)
            self.preview_content_box.show_all()
            return

        p = self.selected_paths[0]
        self._render_preview_single(p, gen)
        self.preview_content_box.show_all()

    def _add_prop_row(self, grid: Gtk.Grid, row_idx: int, key: str, val: str) -> None:
        lk = Gtk.Label(label=key, xalign=0)
        lk.get_style_context().add_class("pk-prop-key")
        lv = Gtk.Label(label=val, xalign=0)
        lv.set_ellipsize(Pango.EllipsizeMode.END)
        lv.set_max_width_chars(1)
        lv.set_hexpand(True)
        lv.set_selectable(True)
        lv.set_tooltip_text(val)
        lv.get_style_context().add_class("pk-prop-val")
        grid.attach(lk, 0, row_idx, 1, 1)
        grid.attach(lv, 1, row_idx, 1, 1)

    def _render_preview_current_dir(self) -> None:
        n_dirs = sum(1 for it in self._current_items if it["is_dir"])
        n_files = len(self._current_items) - n_dirs
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.get_style_context().add_class("pk-preview-card")
        ico = Gtk.Image.new_from_icon_name("folder-symbolic", Gtk.IconSize.DIALOG)
        ico.set_pixel_size(40)
        ico.get_style_context().add_class("pk-icon-dir")
        card.pack_start(ico, False, False, 4)
        lbl_t = Gtk.Label(label=self.current_dir.name or "/")
        lbl_t.set_ellipsize(Pango.EllipsizeMode.END)
        lbl_t.set_max_width_chars(1)
        lbl_t.set_hexpand(True)
        lbl_t.get_style_context().add_class("pk-accent")
        card.pack_start(lbl_t, False, False, 0)
        self.preview_content_box.pack_start(card, False, False, 0)

        grid = Gtk.Grid()
        grid.set_row_spacing(4)
        grid.set_column_spacing(6)
        self._add_prop_row(grid, 0, "Dossiers", str(n_dirs))
        self._add_prop_row(grid, 1, "Fichiers", str(n_files))
        free_s = get_path_disk_free_summary(self.current_dir)
        if free_s:
            self._add_prop_row(grid, 2, "Libre", free_s.replace(" libres / ", " / "))
        self.preview_content_box.pack_start(grid, False, False, 2)

        btn_p = Gtk.Button(label="Propriétés du dossier…")
        btn_p.get_style_context().add_class("pk-tag")
        btn_p.connect("clicked", lambda *_: self.open_properties_dialog(paths=[self.current_dir]))
        self.preview_content_box.pack_start(btn_p, False, False, 4)

    def _render_preview_multi(self, paths: List[Path], gen: int) -> None:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.get_style_context().add_class("pk-preview-card")
        ico = Gtk.Image.new_from_icon_name("edit-copy-symbolic", Gtk.IconSize.DIALOG)
        ico.set_pixel_size(38)
        ico.get_style_context().add_class("pk-icon-dir")
        card.pack_start(ico, False, False, 4)
        lbl_t = Gtk.Label(label=f"{len(paths)} éléments sélectionnés")
        lbl_t.get_style_context().add_class("pk-accent")
        card.pack_start(lbl_t, False, False, 0)
        self.preview_content_box.pack_start(card, False, False, 0)

        lbl_stats = Gtk.Label(label="Calcul de la taille totale…", xalign=0)
        lbl_stats.set_line_wrap(True)
        lbl_stats.get_style_context().add_class("pk-muted")
        self.preview_content_box.pack_start(lbl_stats, False, False, 2)

        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        b_mv = Gtk.Button(label="Déplacer…")
        b_mv.get_style_context().add_class("pk-tag")
        b_mv.connect("clicked", lambda *_: self._prompt_move_or_copy_to(paths, is_move=True))
        b_pr = Gtk.Button(label="Propriétés…")
        b_pr.get_style_context().add_class("pk-tag")
        b_pr.connect("clicked", lambda *_: self.open_properties_dialog(paths=paths))
        btn_box.pack_start(b_mv, True, True, 0)
        btn_box.pack_start(b_pr, True, True, 0)
        self.preview_content_box.pack_start(btn_box, False, False, 2)

        def _worker() -> None:
            st = compute_multi_stats(paths)

            def _apply() -> bool:
                if gen == self._preview_generation:
                    lbl_stats.set_text(
                        f"{st['dirs_count']} dossier(s), {st['files_count']} fichier(s)\n"
                        f"Taille totale : {st['size_human']}\n"
                        f"Origine : {st['common_parent']}"
                    )
                return False

            GLib.idle_add(_apply)

        threading.Thread(target=_worker, daemon=True).start()

    def _render_preview_single(self, path: Path, gen: int) -> None:
        meta = inspect_path_properties(path, storage_engine=self.storage_engine)
        preview_slot = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        preview_slot.get_style_context().add_class("pk-preview-card")
        ico = Gtk.Image.new_from_icon_name(icon_name_for_path(meta["name"], meta["is_dir"], meta["is_symlink"]), Gtk.IconSize.DIALOG)
        ico.set_pixel_size(44)
        ico.get_style_context().add_class("pk-icon-dir" if meta["is_dir"] else "pk-icon-file")
        preview_slot.pack_start(ico, False, False, 4)

        lbl_name = Gtk.Label(label=meta["name"])
        lbl_name.set_line_wrap(True)
        lbl_name.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        lbl_name.set_justify(Gtk.Justification.CENTER)
        lbl_name.set_max_width_chars(24)
        lbl_name.get_style_context().add_class("pk-accent" if meta["is_dir"] else "pk-grid-label")
        preview_slot.pack_start(lbl_name, False, False, 0)

        lbl_prev_sum = Gtk.Label(label="")
        lbl_prev_sum.set_ellipsize(Pango.EllipsizeMode.END)
        lbl_prev_sum.set_max_width_chars(1)
        lbl_prev_sum.set_hexpand(True)
        lbl_prev_sum.get_style_context().add_class("pk-drive-meta")
        preview_slot.pack_start(lbl_prev_sum, False, False, 0)
        self.preview_content_box.pack_start(preview_slot, False, False, 0)

        grid = Gtk.Grid()
        grid.set_row_spacing(4)
        grid.set_column_spacing(6)
        self._add_prop_row(grid, 0, "Type", meta["type_label"])
        lbl_sz_val = Gtk.Label(label=meta["size_human"], xalign=0)
        lbl_sz_val.set_ellipsize(Pango.EllipsizeMode.END)
        lbl_sz_val.set_max_width_chars(1)
        lbl_sz_val.set_hexpand(True)
        lbl_sz_val.get_style_context().add_class("pk-prop-val")
        lk_sz = Gtk.Label(label="Taille", xalign=0)
        lk_sz.get_style_context().add_class("pk-prop-key")
        grid.attach(lk_sz, 0, 1, 1, 1)
        grid.attach(lbl_sz_val, 1, 1, 1, 1)
        self._add_prop_row(grid, 2, "Modifié", meta["mtime_full"])
        self._add_prop_row(grid, 3, "Droits", f"{meta['perm_str']} ({meta['perm_octal']})")
        if meta["image_dimensions"]:
            w, h = meta["image_dimensions"]
            self._add_prop_row(grid, 4, "Image", f"{w} × {h} px")
        elif meta["is_symlink"] and meta["symlink_target"]:
            self._add_prop_row(grid, 4, "Cible", meta["symlink_target"])
        self.preview_content_box.pack_start(grid, False, False, 2)

        # Actions rapides
        acts = Gtk.FlowBox()
        acts.set_selection_mode(Gtk.SelectionMode.NONE)
        acts.set_row_spacing(4)
        acts.set_column_spacing(4)
        acts.set_min_children_per_line(1)
        acts.set_max_children_per_line(2)

        b_open = Gtk.Button(label="Ouvrir")
        b_open.get_style_context().add_class("pk-tag-active")
        b_open.connect("clicked", lambda *_: self._open_selected_single())
        acts.add(b_open)

        b_props = Gtk.Button(label="Propriétés…")
        b_props.get_style_context().add_class("pk-tag")
        b_props.connect("clicked", lambda *_: self.open_properties_dialog(paths=[path]))
        acts.add(b_props)

        b_cp = Gtk.Button(label="Chemin")
        b_cp.set_tooltip_text("Copier le chemin complet dans le presse-papiers")
        b_cp.get_style_context().add_class("pk-tag")
        b_cp.connect("clicked", lambda *_: self._copy_text_to_clipboard(str(path)))
        acts.add(b_cp)

        if not meta["is_dir"] and path.suffix.lower() in ARCHIVE_EXTENSIONS:
            b_ex = Gtk.Button(label="Extraire ici")
            b_ex.get_style_context().add_class("pk-tag")
            b_ex.connect("clicked", lambda *_: self._extract_archive_action(path))
            acts.add(b_ex)

        b_mode = Gtk.Button(label=f"Mode : {self.MODE_SHORT.get(meta['cloud_mode'], 'LOCAL')}")
        b_mode.get_style_context().add_class("pk-tag")
        b_mode.connect("clicked", lambda *_: self._on_cycle_mode(b_mode, str(path)))
        acts.add(b_mode)

        self.preview_content_box.pack_start(acts, False, False, 2)

        # Chargement asynchrone du contenu d'aperçu (miniature HD, PDF, texte, archive, dossier)
        def _worker() -> None:
            data = build_file_preview_data(path)
            pb = None
            if data.get("kind") == "image":
                pb = load_image_pixbuf(path, 220, 175)
            elif data.get("kind") == "pdf" and data.get("ppm"):
                pw, ph, raw_rgb = data["ppm"]
                pb = _pixbuf_from_ppm(pw, ph, raw_rgb)
            dir_stats = compute_directory_stats(path, max_entries=2500) if meta["is_dir"] and path.exists() else None

            def _apply() -> bool:
                if gen != self._preview_generation:
                    return False
                if dir_stats is not None:
                    suf = "+" if dir_stats["truncated"] else ""
                    lbl_sz_val.set_text(f"{dir_stats['size_human']} ({dir_stats['files_count']}{suf} fich.)")
                if data.get("summary"):
                    lbl_prev_sum.set_text(str(data["summary"]))
                if pb is not None:
                    ico.set_from_pixbuf(pb)
                if data.get("text"):
                    sc = Gtk.ScrolledWindow()
                    sc.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
                    sc.set_size_request(-1, 145)
                    tv = Gtk.TextView()
                    tv.set_editable(False)
                    tv.set_cursor_visible(False)
                    tv.set_wrap_mode(Gtk.WrapMode.NONE if data.get("kind") in ("archive", "directory") else Gtk.WrapMode.WORD_CHAR)
                    tv.get_style_context().add_class("pk-preview-text")
                    tv.get_buffer().set_text(str(data["text"]))
                    sc.add(tv)
                    preview_slot.pack_start(sc, False, False, 4)
                    sc.show_all()
                return False

            GLib.idle_add(_apply)

        def _launch_worker() -> bool:
            self._preview_worker_timer = None
            if gen == self._preview_generation:
                threading.Thread(target=_worker, daemon=True).start()
            return False

        self._preview_worker_timer = GLib.timeout_add(110, _launch_worker)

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
        trash_dir = self.storage_engine.trash_dir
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
        entry_path.set_placeholder_text("Chemin du dossier ou fichier")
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

    # --- Ouverture de Fichiers & Choix de l'Application ---
    def _open_selected_single(self) -> None:
        if len(self.selected_paths) != 1:
            return
        p = self.selected_paths[0]
        item = self._items_by_path.get(str(p))
        if item is None:
            item = {
                "name": p.name,
                "abs_path": str(p),
                "is_dir": p.is_dir(),
                "mode": self._get_item_mode(p),
            }
        self._on_item_activated(None, item)

    def _on_item_activated(self, btn: Optional[Gtk.Button], item: Dict[str, Any]) -> None:
        target = Path(item["abs_path"])
        self._select_single_path(target)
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
            self.toggle_terminal(force=True)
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

    # --- Menus Contextuels (Simple, Multi-sélection & Dossier) ---
    def _build_context_menu(self, item: Optional[Dict[str, Any]], force_folder_menu: bool = False) -> Gtk.Menu:
        menu = Gtk.Menu()
        sel_count = len(self.selected_paths)

        # Cas 1 : Multi-sélection (>= 2 éléments)
        if not force_folder_menu and item is None and sel_count >= 2:
            paths = list(self.selected_paths)
            hdr = Gtk.MenuItem(label=f"{sel_count} éléments sélectionnés")
            hdr.set_sensitive(False)
            menu.append(hdr)
            menu.append(Gtk.SeparatorMenuItem())

            mi_cp = Gtk.MenuItem(label=f"copier ({sel_count}) [Ctrl+C]")
            mi_cp.connect("activate", lambda *_: self._set_clipboard_multi(paths, is_cut=False))
            menu.append(mi_cp)

            mi_cut = Gtk.MenuItem(label=f"couper ({sel_count}) [Ctrl+X]")
            mi_cut.connect("activate", lambda *_: self._set_clipboard_multi(paths, is_cut=True))
            menu.append(mi_cut)

            mi_mv = Gtk.MenuItem(label="déplacer vers…")
            mi_mv.connect("activate", lambda *_: self._prompt_move_or_copy_to(paths, is_move=True))
            menu.append(mi_mv)

            mi_cp_to = Gtk.MenuItem(label="copier vers…")
            mi_cp_to.connect("activate", lambda *_: self._prompt_move_or_copy_to(paths, is_move=False))
            menu.append(mi_cp_to)

            mi_dup = Gtk.MenuItem(label="dupliquer [Ctrl+D]")
            mi_dup.connect("activate", lambda *_: self._duplicate_paths(paths))
            menu.append(mi_dup)

            mi_zip = Gtk.MenuItem(label="compresser en .zip")
            mi_zip.connect("activate", lambda *_: self._compress_paths(paths))
            menu.append(mi_zip)

            menu.append(Gtk.SeparatorMenuItem())

            mi_del = Gtk.MenuItem(label=f"supprimer (corbeille) ({sel_count}) [Suppr]")
            mi_del.connect("activate", lambda *_: self._delete_paths(paths))
            menu.append(mi_del)

            mi_pdel = Gtk.MenuItem(label="supprimer définitivement… [Shift+Suppr]")
            mi_pdel.connect("activate", lambda *_: self._prompt_permanent_delete(paths))
            menu.append(mi_pdel)

            menu.append(Gtk.SeparatorMenuItem())
            mi_props = Gtk.MenuItem(label="propriétés de la sélection… [Alt+Entrée]")
            mi_props.connect("activate", lambda *_: self.open_properties_dialog(paths=paths))
            menu.append(mi_props)
            return menu

        # Cas 2 : Élément unique
        if item is not None:
            p = Path(item["abs_path"])
            if item["is_dir"]:
                mi_enter = Gtk.MenuItem(label="ouvrir le dossier")
                mi_enter.connect("activate", lambda *_: self.navigate_to(p))
                menu.append(mi_enter)

                mi_term = Gtk.MenuItem(label="ouvrir dans le terminal")
                mi_term.connect("activate", lambda *_: self._open_dir_in_external_terminal(p))
                menu.append(mi_term)
            else:
                current_opener = self.storage_engine.get_opener_for_file(p)
                mi_open = Gtk.MenuItem(label=f"ouvrir ({current_opener})")
                mi_open.connect("activate", lambda *_: self._open_file_with_configured_app(item))
                menu.append(mi_open)

                if p.suffix.lower() in ARCHIVE_EXTENSIONS:
                    mi_ext = Gtk.MenuItem(label="extraire ici")
                    mi_ext.connect("activate", lambda *_: self._extract_archive_action(p))
                    menu.append(mi_ext)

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
            mi_copy.connect("activate", lambda *_: self._set_clipboard_multi([p], is_cut=False))
            menu.append(mi_copy)

            mi_cut = Gtk.MenuItem(label="couper [Ctrl+X]")
            mi_cut.connect("activate", lambda *_: self._set_clipboard_multi([p], is_cut=True))
            menu.append(mi_cut)

            mi_mv = Gtk.MenuItem(label="déplacer vers…")
            mi_mv.connect("activate", lambda *_: self._prompt_move_or_copy_to([p], is_move=True))
            menu.append(mi_mv)

            mi_cp_to = Gtk.MenuItem(label="copier vers…")
            mi_cp_to.connect("activate", lambda *_: self._prompt_move_or_copy_to([p], is_move=False))
            menu.append(mi_cp_to)

            mi_dup = Gtk.MenuItem(label="dupliquer [Ctrl+D]")
            mi_dup.connect("activate", lambda *_: self._duplicate_paths([p]))
            menu.append(mi_dup)

            mi_zip = Gtk.MenuItem(label="compresser en .zip")
            mi_zip.connect("activate", lambda *_: self._compress_paths([p]))
            menu.append(mi_zip)

            mi_cp_path = Gtk.MenuItem(label="copier le chemin complet")
            mi_cp_path.connect("activate", lambda *_: self._copy_text_to_clipboard(str(p)))
            menu.append(mi_cp_path)

            mi_del = Gtk.MenuItem(label="supprimer (corbeille) [Suppr]")
            mi_del.connect("activate", lambda *_: self._delete_paths([p]))
            menu.append(mi_del)

            mi_pdel = Gtk.MenuItem(label="supprimer définitivement… [Shift+Suppr]")
            mi_pdel.connect("activate", lambda *_: self._prompt_permanent_delete([p]))
            menu.append(mi_pdel)

            menu.append(Gtk.SeparatorMenuItem())

            mi_props = Gtk.MenuItem(label="propriétés… [Alt+Entrée]")
            mi_props.connect("activate", lambda *_: self.open_properties_dialog(paths=[p]))
            menu.append(mi_props)

            menu.append(Gtk.SeparatorMenuItem())

        # Zone vide / actions dossier courant
        if self.clipboard_items:
            lbl_p = (
                f"coller ici ({self.clipboard_items[0].name}) [Ctrl+V]"
                if len(self.clipboard_items) == 1
                else f"coller ici ({len(self.clipboard_items)} éléments) [Ctrl+V]"
            )
            mi_paste = Gtk.MenuItem(label=lbl_p)
            mi_paste.connect("activate", lambda *_: self._paste_clipboard_here())
            menu.append(mi_paste)

        mi_new_file = Gtk.MenuItem(label="nouveau fichier")
        mi_new_file.connect("activate", lambda *_: self._prompt_new_item(is_dir=False))
        menu.append(mi_new_file)

        mi_new_dir = Gtk.MenuItem(label="nouveau dossier [Ctrl+Shift+N]")
        mi_new_dir.connect("activate", lambda *_: self._prompt_new_item(is_dir=True))
        menu.append(mi_new_dir)

        mi_term_here = Gtk.MenuItem(label="ouvrir le terminal ici")
        mi_term_here.connect("activate", lambda *_: self._open_dir_in_external_terminal(self.current_dir))
        menu.append(mi_term_here)

        mi_hid = Gtk.MenuItem(
            label="masquer les fichiers cachés" if self.show_hidden else "afficher les fichiers cachés [Ctrl+H]"
        )
        mi_hid.connect("activate", lambda *_: self._toggle_hidden_files())
        menu.append(mi_hid)

        if item is None:
            mi_dir_props = Gtk.MenuItem(label="propriétés du dossier…")
            mi_dir_props.connect("activate", lambda *_: self.open_properties_dialog(paths=[self.current_dir]))
            menu.append(mi_dir_props)

        return menu

    def _show_context_menu(self, event: Gdk.EventButton, item: Optional[Dict[str, Any]], force_folder_menu: bool = False) -> None:
        menu = self._build_context_menu(item, force_folder_menu=force_folder_menu)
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
        lbl = Gtk.Label(label="Commande (ex: code, term:nvim, mpv, ou commande avec %f) :", xalign=0)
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

    # --- Presse-papiers, Undo & Opérations par lot ---
    def _copy_text_to_clipboard(self, text: str) -> None:
        try:
            cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
            cb.set_text(text, -1)
            cb.store()
        except Exception:
            pass
        self._show_status_notice(f"copié : {text}")

    def _set_clipboard(self, path: Path, is_cut: bool) -> None:
        self._set_clipboard_multi([path], is_cut=is_cut)

    def _set_clipboard_multi(self, paths: List[Path], is_cut: bool) -> None:
        if not paths:
            return
        self.clipboard_items = [Path(p) for p in paths]
        self.clipboard_is_cut = bool(is_cut)
        self._sync_clipboard_hint()
        self._sync_selection_ui()
        op = "coupé(s)" if is_cut else "copié(s)"
        self._show_status_notice(f"{len(self.clipboard_items)} élément(s) {op}")

    def _push_undo(self, action: Dict[str, Any]) -> None:
        self._undo_stack.append(action)
        if len(self._undo_stack) > 20:
            self._undo_stack = self._undo_stack[-20:]

    def undo_last_action(self) -> bool:
        if not self._undo_stack:
            self._show_status_notice("rien à annuler")
            return False
        act = self._undo_stack.pop()
        kind = act.get("type")
        ok_cnt = 0
        errs: List[str] = []
        if kind == "move":
            for src, dst in reversed(act.get("pairs", [])):
                try:
                    if dst.exists() or dst.is_symlink():
                        src.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(dst), str(src))
                        ok_cnt += 1
                except Exception as exc:
                    errs.append(str(exc))
        elif kind == "rename":
            old_p: Path = act["old_path"]
            new_p: Path = act["new_path"]
            try:
                if new_p.exists() or new_p.is_symlink():
                    self.storage_engine.rename_item(new_p, old_p.name)
                    ok_cnt += 1
            except Exception as exc:
                errs.append(str(exc))
        elif kind == "trash":
            for orig_p, trash_p in reversed(act.get("pairs", [])):
                try:
                    if trash_p.exists() or trash_p.is_symlink():
                        orig_p.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(trash_p), str(orig_p))
                        ok_cnt += 1
                except Exception as exc:
                    errs.append(str(exc))
        if errs:
            self._show_status_notice(f"annulation partielle : {errs[0]}")
        else:
            self._show_status_notice(f"action annulée ({ok_cnt} élément(s) restauré(s))")
        self.refresh_all()
        return ok_cnt > 0

    def _paste_clipboard_here(self) -> None:
        if not self.clipboard_items:
            return
        res = batch_paste_items(
            self.clipboard_items,
            self.current_dir,
            is_cut=self.clipboard_is_cut,
            storage_engine=self.storage_engine,
        )
        if res["moved_pairs"]:
            self._push_undo({"type": "move", "pairs": res["moved_pairs"]})
        if self.clipboard_is_cut and res["ok_paths"]:
            self.clipboard_items = []
            self.clipboard_is_cut = False
        if res["errors"]:
            self._show_status_notice("; ".join(res["errors"])[:120])
        else:
            self._show_status_notice(f"{len(res['ok_paths'])} élément(s) collé(s)")
        self.selected_paths = list(res["ok_paths"])
        self.refresh_all()

    def _delete_path(self, path: Path) -> None:
        self._delete_paths([path])

    def _delete_paths(self, paths: List[Path]) -> None:
        if not paths:
            return
        res = batch_trash_items(paths, self.storage_engine)
        if res["trashed_pairs"]:
            self._push_undo({"type": "trash", "pairs": res["trashed_pairs"]})
        self.selected_paths = []
        if res["errors"]:
            self._show_status_notice("; ".join(res["errors"])[:120])
        elif len(res["trashed_pairs"]) == 1:
            self._show_status_notice(f"déplacé vers la corbeille : {res['trashed_pairs'][0][0].name}")
        else:
            self._show_status_notice(f"{len(res['trashed_pairs'])} élément(s) déplacé(s) vers la corbeille")
        self.refresh_all()

    def _duplicate_paths(self, paths: List[Path]) -> None:
        if not paths:
            return
        res = batch_duplicate_items(paths)
        if res["errors"]:
            self._show_status_notice("; ".join(res["errors"])[:120])
        else:
            self._show_status_notice(f"{len(res['created'])} élément(s) dupliqué(s)")
        self.selected_paths = list(res["created"])
        self.refresh_all()

    def _compress_selected(self) -> None:
        self._compress_paths(list(self.selected_paths))

    def _compress_paths(self, paths: List[Path]) -> None:
        if not paths:
            return
        try:
            arc = batch_compress_items(paths, self.current_dir)
            self._show_status_notice(f"archive créée : {arc.name}")
            self.selected_paths = [arc]
            self.refresh_all()
        except Exception as exc:
            self._show_status_notice(f"erreur compression : {exc}")

    def _extract_archive_action(self, arc_path: Path) -> None:
        try:
            out_dir, count = extract_archive_to_folder(arc_path)
            self._show_status_notice(f"extrait {count} fichier(s) → {out_dir.name}")
            self.selected_paths = [out_dir]
            self.refresh_all()
        except Exception as exc:
            self._show_status_notice(f"erreur extraction : {exc}")

    # --- Dialogues sombres Project_K (Propriétés, Déplacer vers, Supprimer, Vider) ---
    def _style_dark_dialog(self, dlg: Gtk.Dialog, width: int = 480, height: int = -1) -> None:
        dlg.set_app_paintable(True)
        screen = dlg.get_screen()
        if screen is not None:
            vis = screen.get_rgba_visual()
            if vis is not None and screen.is_composited():
                dlg.set_visual(vis)
        dlg.connect("draw", self._on_window_draw)
        dlg.get_style_context().add_class("pk-props-dialog")
        area = dlg.get_content_area()
        area.get_style_context().add_class("pk-props-content")
        area.set_spacing(8)
        if height > 0:
            dlg.set_default_size(width, height)
        else:
            dlg.set_default_size(width, -1)

    def open_properties_dialog(
        self,
        paths: Optional[List[Path]] = None,
        volume: Optional[Dict[str, Any]] = None,
    ) -> None:
        if volume is not None:
            self._open_volume_properties_dialog(volume)
            return
        targets = [Path(p) for p in (paths if paths is not None else self.selected_paths)]
        if not targets:
            targets = [self.current_dir]
        if len(targets) == 1:
            self._open_single_properties_dialog(targets[0])
        else:
            self._open_multi_properties_dialog(targets)

    def _open_volume_properties_dialog(self, vol: Dict[str, Any]) -> None:
        dlg = Gtk.Dialog(title=f"Propriétés — {vol.get('name')}", transient_for=self, flags=0)
        self._style_dark_dialog(dlg, width=480)
        dlg.add_buttons("Fermer", Gtk.ResponseType.CLOSE)
        box = dlg.get_content_area()

        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        is_usb = vol.get("kind") == "usb"
        ico = Gtk.Image.new_from_icon_name(
            "drive-removable-media-usb-symbolic" if is_usb else "drive-harddisk-symbolic",
            Gtk.IconSize.DIALOG,
        )
        ico.set_pixel_size(40)
        ico.get_style_context().add_class("pk-icon-dir" if is_usb else "pk-icon-file")
        hdr.pack_start(ico, False, False, 0)
        tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        lbl_n = Gtk.Label(label=str(vol.get("name") or ""), xalign=0)
        lbl_n.get_style_context().add_class("pk-accent")
        lbl_st = Gtk.Label(
            label="Clé USB / Amovible" if is_usb else "Disque interne",
            xalign=0,
        )
        lbl_st.get_style_context().add_class("pk-muted")
        tbox.pack_start(lbl_n, False, False, 0)
        tbox.pack_start(lbl_st, False, False, 0)
        hdr.pack_start(tbox, True, True, 0)
        box.pack_start(hdr, False, False, 2)

        mounted = bool(vol.get("mounted"))
        if mounted:
            pbar = Gtk.ProgressBar()
            pbar.set_fraction(min(1.0, max(0.0, float(vol.get("used_pct") or 0.0) / 100.0)))
            pbar.set_text(f"{vol.get('usage_summary', '')} ({vol.get('used_pct', 0):.1f}%)")
            pbar.set_show_text(True)
            box.pack_start(pbar, False, False, 4)

        grid = Gtk.Grid()
        grid.set_row_spacing(6)
        grid.set_column_spacing(12)
        rows = [
            ("Périphérique", str(vol.get("part_path") or "—")),
            ("Disque parent", str(vol.get("disk_path") or "—")),
            ("Fabricant / Modèle", " · ".join(x for x in (vol.get("vendor"), vol.get("model")) if x) or "—"),
            ("Bus / Transport", str(vol.get("transport") or "—")),
            ("Port / Vitesse USB", f"port {vol.get('usb_port') or '—'} · {vol.get('usb_speed') or '—'}" if is_usb else "—"),
            ("Système de fichiers", str(vol.get("fstype") or "—")),
            ("UUID", str(vol.get("uuid") or "—")),
            ("Numéro de série", str(vol.get("serial") or "—")),
            ("Capacité", str(vol.get("size_human") or "—")),
            ("Espace libre", format_bytes_human(int(vol.get("free_bytes") or 0)) if mounted else "Non montée"),
            ("Point de montage", str(vol.get("mountpoint") or "Non montée")),
            ("Lecture seule", "Oui" if vol.get("readonly") else "Non"),
        ]
        for idx, (k, v) in enumerate(rows):
            self._add_prop_row(grid, idx, k, v)
        box.pack_start(grid, False, False, 4)

        act_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        if mounted and vol.get("mountpoint"):
            b_o = Gtk.Button(label="Ouvrir")
            b_o.get_style_context().add_class("pk-tag-active")
            b_o.connect("clicked", lambda *_: (self.navigate_to(Path(vol["mountpoint"])), dlg.response(Gtk.ResponseType.CLOSE)))
            act_row.pack_start(b_o, False, False, 0)
            if vol.get("ejectable"):
                b_u = Gtk.Button(label="Démonter")
                b_u.get_style_context().add_class("pk-tag")
                b_u.connect("clicked", lambda *_: (self._action_volume_unmount(vol), dlg.response(Gtk.ResponseType.CLOSE)))
                act_row.pack_start(b_u, False, False, 0)
        else:
            b_m = Gtk.Button(label="Monter & ouvrir")
            b_m.get_style_context().add_class("pk-tag-active")
            b_m.connect("clicked", lambda *_: (self._action_volume_mount(vol, open_after=True), dlg.response(Gtk.ResponseType.CLOSE)))
            act_row.pack_start(b_m, False, False, 0)

        if vol.get("ejectable"):
            b_e = Gtk.Button(label="Éjecter (⏏)")
            b_e.get_style_context().add_class("pk-tag-danger")
            b_e.connect("clicked", lambda *_: (self._action_volume_eject(vol), dlg.response(Gtk.ResponseType.CLOSE)))
            act_row.pack_start(b_e, False, False, 0)

        if vol.get("uuid"):
            b_u2 = Gtk.Button(label="Copier UUID")
            b_u2.get_style_context().add_class("pk-tag")
            b_u2.connect("clicked", lambda *_: self._copy_text_to_clipboard(str(vol["uuid"])))
            act_row.pack_end(b_u2, False, False, 0)

        box.pack_start(act_row, False, False, 4)
        dlg.show_all()
        dlg.run()
        dlg.destroy()

    def _open_single_properties_dialog(self, path: Path) -> None:
        meta = inspect_path_properties(path, storage_engine=self.storage_engine)
        dlg = Gtk.Dialog(title=f"Propriétés — {meta['name']}", transient_for=self, flags=0)
        self._style_dark_dialog(dlg, width=500, height=400)
        dlg.add_buttons("Fermer", Gtk.ResponseType.CLOSE)
        box = dlg.get_content_area()

        nb = Gtk.Notebook()
        box.pack_start(nb, True, True, 0)

        # Onglet 1 : Général
        pg_gen = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        pg_gen.set_margin_top(10)
        pg_gen.set_margin_bottom(10)
        pg_gen.set_margin_start(10)
        pg_gen.set_margin_end(10)

        name_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        entry_n = Gtk.Entry()
        entry_n.set_text(meta["name"])
        entry_n.get_style_context().add_class("pk-minimal-entry")
        btn_rn = Gtk.Button(label="Renommer")
        btn_rn.get_style_context().add_class("pk-tag")

        def _do_rn(*_a: Any) -> None:
            new_n = entry_n.get_text().strip()
            if new_n and new_n != path.name:
                try:
                    new_p = self.storage_engine.rename_item(path, new_n)
                    self._push_undo({"type": "rename", "old_path": path, "new_path": new_p})
                    self.selected_paths = [new_p]
                    self.refresh_all()
                    dlg.response(Gtk.ResponseType.CLOSE)
                except Exception as exc:
                    self._show_status_notice(f"erreur renommage : {exc}")

        btn_rn.connect("clicked", _do_rn)
        entry_n.connect("activate", _do_rn)
        name_row.pack_start(entry_n, True, True, 0)
        name_row.pack_end(btn_rn, False, False, 0)
        pg_gen.pack_start(name_row, False, False, 0)

        grid = Gtk.Grid()
        grid.set_row_spacing(6)
        grid.set_column_spacing(12)
        self._add_prop_row(grid, 0, "Type", f"{meta['type_label']} ({meta['mime']})")
        self._add_prop_row(grid, 1, "Emplacement", meta["parent"])
        lk_sz = Gtk.Label(label="Taille", xalign=0)
        lk_sz.get_style_context().add_class("pk-prop-key")
        lv_sz = Gtk.Label(label=meta["size_human"], xalign=0)
        lv_sz.get_style_context().add_class("pk-prop-val")
        lv_sz.set_selectable(True)
        grid.attach(lk_sz, 0, 2, 1, 1)
        grid.attach(lv_sz, 1, 2, 1, 1)
        self._add_prop_row(grid, 3, "Modifié", meta["mtime_full"])
        self._add_prop_row(grid, 4, "Accédé", meta["atime_full"])
        self._add_prop_row(grid, 5, "Créé / ctime", meta["ctime_full"])
        if meta["image_dimensions"]:
            self._add_prop_row(grid, 6, "Dimensions", f"{meta['image_dimensions'][0]} × {meta['image_dimensions'][1]} px")
        elif meta["is_symlink"]:
            self._add_prop_row(grid, 6, "Lien vers", meta["symlink_target"] or "—")
        pg_gen.pack_start(grid, False, False, 4)
        nb.append_page(pg_gen, Gtk.Label(label="Général"))

        if meta["is_dir"] and path.exists():
            def _calc_dir() -> None:
                ds = compute_directory_stats(path)
                suf = "+" if ds["truncated"] else ""
                GLib.idle_add(
                    lambda: (
                        lv_sz.set_text(
                            f"{ds['size_human']} ({ds['files_count']}{suf} fichier(s), {ds['dirs_count']} dossier(s))"
                        ),
                        False,
                    )[1]
                )

            threading.Thread(target=_calc_dir, daemon=True).start()

        # Onglet 2 : Permissions (chmod)
        pg_perm = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        pg_perm.set_margin_top(10)
        pg_perm.set_margin_bottom(10)
        pg_perm.set_margin_start(10)
        pg_perm.set_margin_end(10)

        p_grid = Gtk.Grid()
        p_grid.set_row_spacing(6)
        p_grid.set_column_spacing(12)
        self._add_prop_row(p_grid, 0, "Propriétaire", f"{meta['owner']}:{meta['group']}")
        lbl_oct = Gtk.Label(label=f"{meta['perm_str']} ({meta['perm_octal']})", xalign=0)
        lbl_oct.get_style_context().add_class("pk-prop-val")
        lk_o = Gtk.Label(label="Mode actuel", xalign=0)
        lk_o.get_style_context().add_class("pk-prop-key")
        p_grid.attach(lk_o, 0, 1, 1, 1)
        p_grid.attach(lbl_oct, 1, 1, 1, 1)
        pg_perm.pack_start(p_grid, False, False, 4)

        mode_state = [int(meta["mode_int"])]
        chk_exec = Gtk.CheckButton(label="Exécutable comme programme (+x)")
        chk_exec.set_active(bool(mode_state[0] & 0o100))
        pg_perm.pack_start(chk_exec, False, False, 2)

        bit_grid = Gtk.Grid()
        bit_grid.set_row_spacing(4)
        bit_grid.set_column_spacing(12)
        for ci, h in enumerate(("Portée", "Lecture (r)", "Écriture (w)", "Exécution (x)")):
            lh = Gtk.Label(label=h, xalign=0)
            lh.get_style_context().add_class("pk-prop-key")
            bit_grid.attach(lh, ci, 0, 1, 1)
        bit_checks: List[Tuple[int, Gtk.CheckButton]] = []
        for ri, (label, shift) in enumerate((("Propriétaire", 6), ("Groupe", 3), ("Autres", 0)), start=1):
            lr = Gtk.Label(label=label, xalign=0)
            lr.get_style_context().add_class("pk-prop-val")
            bit_grid.attach(lr, 0, ri, 1, 1)
            for ci, bit in enumerate((4, 2, 1), start=1):
                mask = bit << shift
                cb = Gtk.CheckButton()
                cb.set_active(bool(mode_state[0] & mask))
                bit_checks.append((mask, cb))
                bit_grid.attach(cb, ci, ri, 1, 1)
        pg_perm.pack_start(bit_grid, False, False, 4)

        lbl_pm_res = Gtk.Label(label="", xalign=0)
        lbl_pm_res.get_style_context().add_class("pk-muted")
        btn_apply_pm = Gtk.Button(label="Appliquer les permissions")
        btn_apply_pm.get_style_context().add_class("pk-tag-active")

        def _apply_pm(*_a: Any) -> None:
            new_m = mode_state[0] & 0o7000
            for mask, cb in bit_checks:
                if cb.get_active():
                    new_m |= mask
            if chk_exec.get_active():
                new_m |= 0o100
            ok, msg = apply_path_permissions(path, new_m)
            lbl_pm_res.set_text(msg)
            if ok:
                mode_state[0] = new_m
                import stat as _st

                lbl_oct.set_text(f"{_st.filemode(new_m)} ({new_m:04o})")
                self._update_preview_pane()

        btn_apply_pm.connect("clicked", _apply_pm)
        pg_perm.pack_start(btn_apply_pm, False, False, 2)
        pg_perm.pack_start(lbl_pm_res, False, False, 0)
        nb.append_page(pg_perm, Gtk.Label(label="Permissions"))

        # Onglet 3 : Détails & Cloud
        pg_det = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        pg_det.set_margin_top(10)
        pg_det.set_margin_bottom(10)
        pg_det.set_margin_start(10)
        pg_det.set_margin_end(10)

        d_grid = Gtk.Grid()
        d_grid.set_row_spacing(6)
        d_grid.set_column_spacing(12)
        self._add_prop_row(d_grid, 0, "Mode Project_K", self.MODE_SHORT.get(meta["cloud_mode"], "LOCAL"))
        self._add_prop_row(d_grid, 1, "Application", meta["opener"])
        pg_det.pack_start(d_grid, False, False, 4)

        lbl_sha = Gtk.Label(label="SHA-256 : (non calculé)", xalign=0)
        lbl_sha.set_line_wrap(True)
        lbl_sha.set_line_wrap_mode(Pango.WrapMode.CHAR)
        lbl_sha.set_selectable(True)
        lbl_sha.get_style_context().add_class("pk-prop-val")
        pg_det.pack_start(lbl_sha, False, False, 2)

        if not meta["is_dir"] and path.exists():
            btn_sha = Gtk.Button(label="Calculer l'empreinte SHA-256")
            btn_sha.get_style_context().add_class("pk-tag")

            def _do_sha(*_a: Any) -> None:
                btn_sha.set_sensitive(False)
                lbl_sha.set_text("SHA-256 : calcul en cours…")

                def _w() -> None:
                    try:
                        digest = compute_file_sha256(path)
                    except Exception as exc:
                        digest = f"erreur ({exc})"
                    GLib.idle_add(lambda: (lbl_sha.set_text(f"SHA-256 : {digest}"), btn_sha.set_sensitive(True), False)[2])

                threading.Thread(target=_w, daemon=True).start()

            btn_sha.connect("clicked", _do_sha)
            pg_det.pack_start(btn_sha, False, False, 2)

        btn_cp_full = Gtk.Button(label="Copier le chemin complet")
        btn_cp_full.get_style_context().add_class("pk-tag")
        btn_cp_full.connect("clicked", lambda *_: self._copy_text_to_clipboard(str(path)))
        pg_det.pack_start(btn_cp_full, False, False, 2)
        nb.append_page(pg_det, Gtk.Label(label="Détails & Cloud"))

        dlg.show_all()
        dlg.run()
        dlg.destroy()

    def _open_multi_properties_dialog(self, paths: List[Path]) -> None:
        dlg = Gtk.Dialog(title=f"Propriétés — {len(paths)} éléments", transient_for=self, flags=0)
        self._style_dark_dialog(dlg, width=440)
        dlg.add_buttons("Fermer", Gtk.ResponseType.CLOSE)
        box = dlg.get_content_area()

        lbl_head = Gtk.Label(label=f"{len(paths)} éléments sélectionnés", xalign=0)
        lbl_head.get_style_context().add_class("pk-accent")
        box.pack_start(lbl_head, False, False, 4)

        lbl_info = Gtk.Label(label="Calcul de la taille totale…", xalign=0)
        lbl_info.set_line_wrap(True)
        lbl_info.get_style_context().add_class("pk-prop-val")
        box.pack_start(lbl_info, False, False, 6)

        def _worker() -> None:
            st = compute_multi_stats(paths)
            GLib.idle_add(
                lambda: (
                    lbl_info.set_text(
                        f"Dossiers : {st['dirs_count']}\n"
                        f"Fichiers : {st['files_count']}\n"
                        f"Taille totale : {st['size_human']} ({st['total_bytes']} octets)\n"
                        f"Emplacement : {st['common_parent']}"
                    ),
                    False,
                )[1]
            )

        threading.Thread(target=_worker, daemon=True).start()
        dlg.show_all()
        dlg.run()
        dlg.destroy()

    def _prompt_move_or_copy_to(self, paths: List[Path], is_move: bool = True) -> None:
        if not paths:
            return
        title = "Déplacer vers…" if is_move else "Copier vers…"
        dlg = Gtk.Dialog(title=title, transient_for=self, flags=0)
        self._style_dark_dialog(dlg, width=460)
        dlg.add_buttons("Annuler", Gtk.ResponseType.CANCEL, "Déplacer" if is_move else "Copier", Gtk.ResponseType.OK)
        box = dlg.get_content_area()

        lbl = Gtk.Label(label=f"Destination pour {len(paths)} élément(s) :", xalign=0)
        lbl.get_style_context().add_class("pk-muted")
        box.pack_start(lbl, False, False, 2)

        entry = Gtk.Entry()
        entry.set_text(str(self.current_dir))
        entry.get_style_context().add_class("pk-minimal-entry")
        entry.connect("activate", lambda *_: dlg.response(Gtk.ResponseType.OK))
        box.pack_start(entry, False, False, 4)

        lbl_q = Gtk.Label(label="Accès rapides (Emplacements, Épinglés, Clés USB) :", xalign=0)
        lbl_q.get_style_context().add_class("pk-prop-key")
        box.pack_start(lbl_q, False, False, 2)

        flow = Gtk.FlowBox()
        flow.set_selection_mode(Gtk.SelectionMode.NONE)
        flow.set_row_spacing(4)
        flow.set_column_spacing(4)
        flow.set_max_children_per_line(3)

        seen: set[str] = set()
        quick_targets: List[Tuple[str, str]] = []
        for pl in discover_standard_places():
            quick_targets.append((pl["name"], pl["path"]))
        for comp in self.storage_engine.get_compartments():
            if not comp.get("is_file") and comp.get("exists", True):
                quick_targets.append((comp["name"], comp["path"]))
        for vol in self._volumes:
            if vol.get("mounted") and vol.get("mountpoint"):
                quick_targets.append((f"USB: {vol['name']}" if vol.get("kind") == "usb" else vol["name"], vol["mountpoint"]))

        for qname, qpath in quick_targets:
            if qpath in seen:
                continue
            seen.add(qpath)
            b = Gtk.Button(label=qname)
            b.get_style_context().add_class("pk-tag")
            b.set_tooltip_text(qpath)
            b.connect("clicked", lambda *_, dst=qpath: entry.set_text(dst))
            flow.add(b)
        box.pack_start(flow, False, False, 4)

        dlg.show_all()
        if dlg.run() == Gtk.ResponseType.OK:
            dst_raw = entry.get_text().strip()
            if dst_raw:
                dst = Path(os.path.expanduser(dst_raw))
                self._handle_dropped_paths(list(paths), dst, is_move=is_move)
        dlg.destroy()

    def _prompt_permanent_delete(self, paths: List[Path]) -> None:
        if not paths:
            return
        dlg = Gtk.Dialog(title="Suppression définitive", transient_for=self, flags=0)
        self._style_dark_dialog(dlg, width=420)
        dlg.add_buttons("Annuler", Gtk.ResponseType.CANCEL, "Supprimer définitivement", Gtk.ResponseType.OK)
        box = dlg.get_content_area()
        lbl = Gtk.Label(
            label=f"Supprimer définitivement {len(paths)} élément(s) ?\nCette action est irréversible (ne passe pas par la corbeille).",
            xalign=0,
        )
        lbl.set_line_wrap(True)
        lbl.get_style_context().add_class("pk-prop-val")
        box.pack_start(lbl, False, False, 8)
        dlg.show_all()
        if dlg.run() == Gtk.ResponseType.OK:
            res = batch_permanent_delete(paths)
            self.selected_paths = []
            if res["errors"]:
                self._show_status_notice("; ".join(res["errors"])[:120])
            else:
                self._show_status_notice(f"{len(res['deleted'])} élément(s) supprimé(s) définitivement")
            self.refresh_all()
        dlg.destroy()

    def _prompt_empty_trash(self) -> None:
        cnt = self._trash_item_count()
        if cnt == 0:
            self._show_status_notice("la corbeille est déjà vide")
            return
        dlg = Gtk.Dialog(title="Vider la corbeille", transient_for=self, flags=0)
        self._style_dark_dialog(dlg, width=400)
        dlg.add_buttons("Annuler", Gtk.ResponseType.CANCEL, "Vider définitivement", Gtk.ResponseType.OK)
        box = dlg.get_content_area()
        lbl = Gtk.Label(
            label=f"Effacer définitivement les {cnt} élément(s) de la corbeille ?",
            xalign=0,
        )
        lbl.set_line_wrap(True)
        box.pack_start(lbl, False, False, 8)
        dlg.show_all()
        if dlg.run() == Gtk.ResponseType.OK:
            removed, errs = empty_trash_dir(self.storage_engine.trash_dir)
            if errs:
                self._show_status_notice("; ".join(errs)[:120])
            else:
                self._show_status_notice(f"corbeille vidée ({removed} élément(s))")
            self.refresh_all()
        dlg.destroy()

    def _prompt_rename(self, path: Path) -> None:
        dlg = Gtk.Dialog(title="renommer", transient_for=self, flags=0)
        self._style_dark_dialog(dlg, width=380)
        dlg.add_buttons("annuler", Gtk.ResponseType.CANCEL, "valider", Gtk.ResponseType.OK)
        box = dlg.get_content_area()
        entry = Gtk.Entry()
        entry.set_text(path.name)
        entry.get_style_context().add_class("pk-minimal-entry")
        entry.connect("activate", lambda *_: dlg.response(Gtk.ResponseType.OK))
        box.pack_start(entry, False, False, 8)
        dlg.show_all()
        if dlg.run() == Gtk.ResponseType.OK:
            new_name = entry.get_text().strip()
            if new_name and new_name != path.name:
                try:
                    new_p = self.storage_engine.rename_item(path, new_name)
                    self._push_undo({"type": "rename", "old_path": path, "new_path": new_p})
                    self.selected_paths = [new_p]
                    self.refresh_all()
                except Exception as e:
                    self._show_status_notice(f"erreur: {e}")
        dlg.destroy()

    def _prompt_new_item(self, is_dir: bool = False) -> None:
        title = "nouveau dossier" if is_dir else "nouveau fichier"
        dlg = Gtk.Dialog(title=title, transient_for=self, flags=0)
        self._style_dark_dialog(dlg, width=360)
        dlg.add_buttons("annuler", Gtk.ResponseType.CANCEL, "créer", Gtk.ResponseType.OK)
        box = dlg.get_content_area()
        entry = Gtk.Entry()
        entry.set_placeholder_text("nom...")
        entry.get_style_context().add_class("pk-minimal-entry")
        entry.connect("activate", lambda *_: dlg.response(Gtk.ResponseType.OK))
        box.pack_start(entry, False, False, 8)
        dlg.show_all()
        if dlg.run() == Gtk.ResponseType.OK:
            name = entry.get_text().strip()
            if name:
                if is_dir:
                    created = self.storage_engine.create_folder(self.current_dir, name)
                    self.selected_paths = [created]
                else:
                    self.storage_engine.create_file_in_dir(self.current_dir, name, "")
                    self.selected_paths = [(self.current_dir / name).resolve()]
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
                        self._cached_bstat_ts = 0.0
            except Exception:
                pass
        dlg.destroy()

    def _show_status_notice(self, msg: str) -> None:
        self._last_status_notice = msg
        self.lbl_status.set_text(msg)
        self.lbl_status.set_tooltip_text(msg)

    # --- Raccourcis Clavier & Déplacement/Redimensionnement ---
    def _sync_preview_paned_position(self) -> bool:
        if not hasattr(self, "preview_paned") or not self.show_preview_pane:
            return False
        pw = int(self.preview_paned.get_allocated_width())
        if pw < 420:
            return False
        target_w = min(self._preview_pane_width, max(195, int(pw * 0.36)))
        desired_pos = max(320, min(pw - 185, pw - target_w))
        if abs(int(self.preview_paned.get_position()) - desired_pos) > 2:
            self._suppress_paned_save = True
            try:
                self.preview_paned.set_position(desired_pos)
            finally:
                self._suppress_paned_save = False
        self._preview_paned_initialized = True
        return False

    def _on_preview_paned_changed(self, paned: Gtk.Paned, param: Any) -> None:
        if (
            getattr(self, "_suppress_paned_save", False)
            or getattr(self, "_is_fullscreen", False)
            or not getattr(self, "_preview_paned_initialized", False)
        ):
            return
        if not self.show_preview_pane:
            return
        pw = int(paned.get_allocated_width())
        if pw < 420:
            return
        self._preview_pane_width = max(185, min(520, pw - int(paned.get_position())))
        if getattr(self, "_save_paned_timer", None):
            GLib.source_remove(self._save_paned_timer)
        self._save_paned_timer = GLib.timeout_add(300, self._persist_paned_positions)

    def _on_window_size_allocate(self, widget: Gtk.Widget, allocation: Gdk.Rectangle) -> None:
        w = int(self.hpaned.get_allocated_width() or allocation.width)
        h = int(self.vpaned.get_allocated_height() or allocation.height)
        if w < 320 or h < 200:
            return
        sidebar_child = self.hpaned.get_child1()
        sidebar_min = max(140, int(sidebar_child.get_preferred_width()[0])) if sidebar_child is not None else 160
        min_h = max(160, sidebar_min)
        max_h = max(min_h, w - 300)
        cur_h = int(self.hpaned.get_position())
        clamped_h = max(min_h, min(cur_h, max_h))

        clamped_v = int(self.vpaned.get_position())
        if self.show_terminal_panel and self.term_wrap.get_visible() and h >= 260:
            min_term_h = 135
            max_v = max(180, h - min_term_h)
            clamped_v = max(180, min(clamped_v, max_v))

        cur_v = int(self.vpaned.get_position())
        if clamped_h != cur_h or clamped_v != cur_v:
            self._suppress_paned_save = True
            try:
                if clamped_h != cur_h:
                    self.hpaned.set_position(clamped_h)
                if clamped_v != cur_v:
                    self.vpaned.set_position(clamped_v)
            finally:
                self._suppress_paned_save = False
        self._sync_preview_paned_position()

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
        prev_w = int(self._preview_pane_width)

        def _upd(data: Dict[str, Any]) -> None:
            data["hpaned_position"] = hpos
            data["vpaned_position"] = vpos
            data["preview_pane_width"] = prev_w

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
            self._select_single_path(Path(item_p))

    def _on_key_press(self, widget: Gtk.Widget, event: Gdk.EventKey) -> bool:
        keyname = Gdk.keyval_name(event.keyval)
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        shift = bool(event.state & Gdk.ModifierType.SHIFT_MASK)
        alt = bool(event.state & Gdk.ModifierType.MOD1_MASK)

        if keyname == "F11":
            self.toggle_fullscreen()
            return True
        if (ctrl and keyname == "comma") or keyname == "F1":
            self.toggle_settings()
            return True
        if keyname == "F4":
            self.toggle_terminal()
            return True
        if keyname == "F5" or (ctrl and keyname in ("r", "R")):
            self.refresh_all(refresh_volumes=True)
            return True
        if keyname == "F9":
            self.toggle_preview_pane()
            return True
        if ctrl and keyname in ("h", "H"):
            self._toggle_hidden_files()
            return True
        if ctrl and keyname in ("l", "L"):
            self.omnibar.grab_focus()
            return True
        if ctrl and keyname in ("f", "F"):
            self.omnibar.grab_focus()
            return True
        if ctrl and keyname in ("1", "2", "3"):
            self.set_view_mode({"1": "list", "2": "grid", "3": "compact"}[keyname])
            return True
        if ctrl and shift and keyname in ("n", "N"):
            self._prompt_new_item(is_dir=True)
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
                self._navigate_parent()
                return True
            if alt and keyname == "Return":
                self.open_properties_dialog(paths=list(self.selected_paths) or [self.current_dir])
                return True
            if keyname == "Return" and len(self.selected_paths) == 1:
                self._open_selected_single()
                return True
            if keyname == "space":
                self.toggle_preview_pane()
                return True
            if ctrl and keyname in ("a", "A"):
                self.select_all_items()
                return True
            if ctrl and keyname in ("z", "Z"):
                self.undo_last_action()
                return True
            if ctrl and keyname in ("d", "D") and self.selected_paths:
                self._duplicate_paths(list(self.selected_paths))
                return True
            if ctrl and keyname in ("c", "C") and self.selected_paths:
                self._set_clipboard_multi(list(self.selected_paths), is_cut=False)
                return True
            if ctrl and keyname in ("x", "X") and self.selected_paths:
                self._set_clipboard_multi(list(self.selected_paths), is_cut=True)
                return True
            if ctrl and keyname in ("v", "V") and self.clipboard_items:
                self._paste_clipboard_here()
                return True
            if keyname == "Delete" and self.selected_paths:
                if shift:
                    self._prompt_permanent_delete(list(self.selected_paths))
                else:
                    self._delete_paths(list(self.selected_paths))
                return True
            if keyname == "F2" and len(self.selected_paths) == 1:
                self._prompt_rename(self.selected_paths[0])
                return True

        if keyname == "Escape":
            if self.settings_overlay.get_visible():
                self.toggle_settings(force=False)
                return True
            if self.ai_bar.get_visible():
                self.ai_bar.hide()
                return True
            if self.selected_paths:
                self.clear_selection()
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

    # --- Barre `❯` (Omnibar + Agent IA) ---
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
        if self._search_debounce_timer:
            try:
                GLib.source_remove(self._search_debounce_timer)
            except Exception:
                pass
            self._search_debounce_timer = None
        if txt.startswith(("?", "+", "~", "/")):
            return
        if txt == "":
            if not self.search_query:
                return
            self.search_query = ""
            self.refresh_files()
            return
        self.search_query = txt

        def _fire_search() -> bool:
            self._search_debounce_timer = None
            self.refresh_files()
            return False

        self._search_debounce_timer = GLib.timeout_add(110, _fire_search)

    def _on_omnibar_activate(self, entry: Gtk.Entry) -> None:
        if self._search_debounce_timer:
            try:
                GLib.source_remove(self._search_debounce_timer)
            except Exception:
                pass
            self._search_debounce_timer = None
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
        btn.set_sensitive(False)
        btn.set_label("...")
        self._show_status_notice("changement de mode cloud en cours...")

        def worker() -> None:
            try:
                res = self.storage_engine.cycle_item_mode(abs_path)
                mode_lbl = res.get("mode_label", res.get("mode", ""))

                def _on_ok() -> bool:
                    self._cached_bstat_ts = 0.0
                    self.refresh_all()
                    self._show_status_notice(f"mode → {mode_lbl}")
                    return False

                GLib.idle_add(_on_ok)
            except Exception as e:
                err_msg = str(e)

                def _on_err() -> bool:
                    self._cached_bstat_ts = 0.0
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
        self._cached_bstat_ts = 0.0
        self._comp_sig = None
        self._net_targets_sig = None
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
            self._cached_bstat_ts = 0.0
            self.refresh_all()

    def _on_connect_gdrive_clicked(self, btn: Gtk.Button) -> None:
        self._cached_bstat_ts = 0.0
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
        self.toggle_terminal(force=True)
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
        btn.set_sensitive(False)
        self._show_status_notice("synchronisation Google Drive en cours...")

        def worker() -> None:
            ok, msg = self.storage_engine.sync_all_with_remote()

            def done() -> bool:
                btn.set_sensitive(True)
                self._cached_bstat_ts = 0.0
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
                "volumes_dry": len(list_explorer_volumes(dry_run=True)),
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
