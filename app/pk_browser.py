#!/usr/bin/env python3
"""
Project_K — Navigateur Web Minimaliste & Futuriste inspiré de Zen (`app/pk_browser.py`).
Barre latérale verticale à gauche (onglets verticaux, espaces de travail, onglets épinglés),
mode compact rétractable, vue scindée (Split View), onglets privés éphémères, recherche dans la page
et cadre transparent 1px Wireframe de Project_K.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any, Dict, List, Optional, Tuple
import urllib.parse

# Sous VM / rendu logiciel sans nœud DRM matériel, WebKit2 DMABuf affiche du vide
if not Path("/dev/dri/renderD128").exists():
    os.environ.setdefault("WEBKIT_DISABLE_DMABUF_RENDERER", "1")
    os.environ.setdefault("WEBKIT_DISABLE_COMPOSITING_MODE", "1")

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gtk, Pango  # noqa: E402

WEBKIT_AVAILABLE = False
WebKit2: Any = None
for _wk_ver in ("4.1", "4.0"):
    try:
        gi.require_version("WebKit2", _wk_ver)
        from gi.repository import WebKit2 as _WK  # noqa: E402

        WebKit2 = _WK
        WEBKIT_AVAILABLE = True
        break
    except (ValueError, ImportError):
        continue

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.pk_viewer import BaseMinimalViewerWindow  # noqa: E402
from app.theme_engine import ThemeEngine  # noqa: E402

SEARCH_ENGINES: List[Tuple[str, str]] = [
    ("duckduckgo", "https://duckduckgo.com/?q={q}"),
    ("startpage", "https://www.startpage.com/sp/search?query={q}"),
    ("brave", "https://search.brave.com/search?q={q}"),
    ("google", "https://www.google.com/search?q={q}"),
]

WORKSPACES: List[Tuple[str, str]] = [
    ("main", "◈ MAIN"),
    ("dev", "⚡ DEV"),
    ("media", "☾ MEDIA"),
]

_HOST_RE = re.compile(r"^(localhost|(\d{1,3}\.){3}\d{1,3}|[a-zA-Z0-9-]+(\.[a-zA-Z0-9-]+)+)(:\d+)?(/.*)?$")
BROWSER_CFG_PATH = Path(os.path.expanduser("~/.config/project_k/browser.json"))


def load_browser_state(cfg_path: Path = BROWSER_CFG_PATH) -> Dict[str, Any]:
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {}


def save_browser_state(state: Dict[str, Any], cfg_path: Path = BROWSER_CFG_PATH) -> None:
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")


def load_bookmarks(cfg_path: Path = BROWSER_CFG_PATH) -> List[Dict[str, str]]:
    data = load_browser_state(cfg_path)
    bms = data.get("bookmarks", [])
    return [b for b in bms if isinstance(b, dict) and b.get("url")]


def save_bookmarks(bookmarks: List[Dict[str, str]], cfg_path: Path = BROWSER_CFG_PATH) -> None:
    data = load_browser_state(cfg_path)
    data["bookmarks"] = bookmarks
    save_browser_state(data, cfg_path)


def resolve_omnibox_target(raw: str, engine_id: str = "duckduckgo") -> str:
    """Transforme une saisie en URL directe ou en requête vers le moteur de recherche."""
    text = raw.strip()
    if not text:
        return default_home_url()
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", text) or text.startswith("file://"):
        return text
    if " " not in text and _HOST_RE.match(text):
        scheme = "http://" if text.startswith(("localhost", "127.", "192.168.", "10.")) else "https://"
        return scheme + text
    tmpl = dict(SEARCH_ENGINES).get(engine_id, SEARCH_ENGINES[0][1])
    return tmpl.format(q=urllib.parse.quote_plus(text))


def default_home_url() -> str:
    sp = PROJECT_ROOT / "zen-custom" / "startpage" / "index.html"
    if sp.exists():
        return sp.as_uri()
    return "https://duckduckgo.com"


class BrowserWindow(BaseMinimalViewerWindow):
    """Navigateur Project_K style Zen (barre verticale à gauche, workspaces, split view)."""

    def __init__(
        self,
        initial_url: Optional[str] = None,
        theme_engine: Optional[ThemeEngine] = None,
        standalone: bool = False,
    ) -> None:
        super().__init__(
            Path("browser"),
            "browser",
            theme_engine=theme_engine,
            standalone=standalone,
            width=1140,
            height=720,
        )
        self.lbl_title.set_text("Navigateur")
        self.set_title("Navigateur")
        state = load_browser_state()
        self.engine_idx: int = int(state.get("engine_idx", 0)) % len(SEARCH_ENGINES)
        self.active_workspace: str = state.get("active_workspace", WORKSPACES[0][0])
        if self.active_workspace not in dict(WORKSPACES):
            self.active_workspace = WORKSPACES[0][0]
        self._compact_mode: bool = False
        self._tabs: List[Dict[str, Any]] = []
        self._closed_tabs: List[Dict[str, str]] = []
        self._downloads: List[Dict[str, str]] = []
        self._split_tab_idx: Optional[int] = None
        self._split_placeholder: Optional[Gtk.Widget] = None
        self.bookmarks: List[Dict[str, str]] = [
            b for b in state.get("bookmarks", []) if isinstance(b, dict) and b.get("url")
        ]
        self.history: List[Dict[str, str]] = [
            h for h in state.get("history", []) if isinstance(h, dict) and h.get("url")
        ][:80]
        self._adblock_enabled: bool = bool(state.get("adblock_enabled", True))
        self._content_filter: Any = None

        self._inject_browser_css()
        self._init_adblocker()
        self._build_browser_ui()
        self._hook_downloads()
        self.connect("key-press-event", self._on_browser_key)
        self.connect("destroy", lambda *_: self._save_session())

        saved_tabs = state.get("session_tabs", []) if not initial_url else []
        if isinstance(saved_tabs, list) and saved_tabs:
            for rec in saved_tabs[:24]:
                if isinstance(rec, dict) and rec.get("url"):
                    self.open_tab(
                        rec["url"],
                        workspace=rec.get("workspace", self.active_workspace),
                        pinned=bool(rec.get("pinned", False)),
                    )
        if not self._tabs:
            target = resolve_omnibox_target(initial_url, self._current_engine_id()) if initial_url else default_home_url()
            self.open_tab(target)

    def _current_engine_id(self) -> str:
        return SEARCH_ENGINES[self.engine_idx][0]

    def _inject_browser_css(self) -> None:
        css = """
        .pk-zen-sidebar {
            border-right: 1px solid rgba(255, 255, 255, 0.14);
            background-color: rgba(255, 255, 255, 0.02);
            padding: 8px;
        }
        .pk-zen-section {
            font-size: 9.5px;
            letter-spacing: 1.2px;
            opacity: 0.65;
            margin-top: 6px;
            margin-bottom: 2px;
        }
        .pk-zen-tab {
            padding: 5px 8px;
            border: 1px solid rgba(255, 255, 255, 0.08);
            border-radius: 3px;
            background-color: rgba(255, 255, 255, 0.02);
        }
        .pk-zen-tab-active {
            padding: 5px 8px;
            border: 1px solid rgba(255, 255, 255, 0.36);
            border-left: 2px solid #ffffff;
            border-radius: 3px;
            background-color: rgba(255, 255, 255, 0.09);
        }
        .pk-zen-findbar {
            border-top: 1px solid rgba(255, 255, 255, 0.14);
            padding: 4px 8px;
            background-color: rgba(255, 255, 255, 0.03);
        }
        .pk-zen-split-header {
            border-bottom: 1px solid rgba(255, 255, 255, 0.12);
            padding: 2px 6px;
            background-color: rgba(255, 255, 255, 0.03);
        }
        """
        prov = Gtk.CssProvider()
        prov.load_from_data(css.encode("utf-8"))
        scr = Gdk.Screen.get_default()
        if scr is not None:
            Gtk.StyleContext.add_provider_for_screen(scr, prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)

    def _build_browser_ui(self) -> None:
        # Contrôles discrets barre de titre (Compact Mode, Split View, Moteur)
        self.btn_compact = Gtk.Button(label="⊟ sidebar")
        self.btn_compact.get_style_context().add_class("pk-tag")
        self.btn_compact.set_tooltip_text("Mode compact Zen : masquer/afficher la barre latérale (Ctrl+B)")
        self.btn_compact.connect("clicked", lambda *_: self.toggle_compact_mode())
        self.controls_box.pack_start(self.btn_compact, False, False, 0)

        self.btn_split = Gtk.Button(label="⊞ split")
        self.btn_split.get_style_context().add_class("pk-tag")
        self.btn_split.set_tooltip_text("Vue scindée Zen : afficher 2 onglets côte à côte (Ctrl+Alt+V)")
        self.btn_split.connect("clicked", lambda *_: self.toggle_split_view())
        self.controls_box.pack_start(self.btn_split, False, False, 0)

        self.btn_engine = Gtk.Button(label=f"moteur: {self._current_engine_id()}")
        self.btn_engine.get_style_context().add_class("pk-tag")
        self.btn_engine.set_tooltip_text("Changer de moteur de recherche")
        self.btn_engine.connect("clicked", lambda *_: self._cycle_engine())
        self.controls_box.pack_start(self.btn_engine, False, False, 0)

        # Paned principal : barre latérale verticale à gauche | zone web à droite
        self.main_paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        self.main_paned.set_position(248)
        self.body_box.pack_start(self.main_paned, True, True, 0)

        # ── BARRE LATÉRALE VERTICALE GAUCHE (STYLE ZEN) ────────────────────
        self.sidebar_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.sidebar_box.get_style_context().add_class("pk-zen-sidebar")
        self.sidebar_box.set_size_request(190, -1)
        self.main_paned.pack1(self.sidebar_box, False, False)

        # 1. Contrôles de navigation compacts
        nav_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        self.btn_back = Gtk.Button(label="◀")
        self.btn_back.get_style_context().add_class("pk-ghost")
        self.btn_back.set_tooltip_text("Précédent (Alt+Gauche)")
        self.btn_back.connect("clicked", lambda *_: self._with_view(lambda v: v.go_back()))
        nav_row.pack_start(self.btn_back, False, False, 0)

        self.btn_fwd = Gtk.Button(label="▶")
        self.btn_fwd.get_style_context().add_class("pk-ghost")
        self.btn_fwd.set_tooltip_text("Suivant (Alt+Droite)")
        self.btn_fwd.connect("clicked", lambda *_: self._with_view(lambda v: v.go_forward()))
        nav_row.pack_start(self.btn_fwd, False, False, 0)

        self.btn_reload = Gtk.Button(label="↻")
        self.btn_reload.get_style_context().add_class("pk-ghost")
        self.btn_reload.set_tooltip_text("Recharger (Ctrl+R)")
        self.btn_reload.connect("clicked", lambda *_: self._with_view(lambda v: v.reload()))
        nav_row.pack_start(self.btn_reload, False, False, 0)

        btn_home = Gtk.Button(label="⌂")
        btn_home.get_style_context().add_class("pk-ghost")
        btn_home.set_tooltip_text("Page d'accueil Project_K")
        btn_home.connect("clicked", lambda *_: self._navigate(default_home_url()))
        nav_row.pack_start(btn_home, False, False, 0)

        self.btn_bookmark = Gtk.Button(label="★")
        self.btn_bookmark.get_style_context().add_class("pk-ghost")
        self.btn_bookmark.set_tooltip_text("Favoris / Essentials (Ctrl+D)")
        self.btn_bookmark.connect("clicked", lambda *_: self._toggle_bookmark())
        nav_row.pack_end(self.btn_bookmark, False, False, 0)

        btn_pin_cur = Gtk.Button(label="📌")
        btn_pin_cur.get_style_context().add_class("pk-ghost")
        btn_pin_cur.set_tooltip_text("Épingler / Désépingler l'onglet actif")
        btn_pin_cur.connect("clicked", lambda *_: self._toggle_pin_tab(self.notebook.get_current_page()))
        nav_row.pack_end(btn_pin_cur, False, False, 0)

        self.sidebar_box.pack_start(nav_row, False, False, 0)

        # 2. Barre d'adresse intégrée dans la sidebar (Zen Single-Toolbar)
        self.entry_url = Gtk.Entry()
        self.entry_url.set_placeholder_text("url / recherche (Ctrl+L)...")
        self.entry_url.get_style_context().add_class("pk-minimal-entry")
        self.entry_url.connect("activate", self._on_url_activate)
        self.sidebar_box.pack_start(self.entry_url, False, False, 0)

        # 3. Sélecteur d'Espaces de travail (Workspaces Zen)
        self.ws_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=3)
        self.sidebar_box.pack_start(self.ws_row, False, False, 0)
        self._rebuild_workspace_bar()

        # 4. Favoris & Onglets Épinglés (Essentials)
        self.lbl_essentials = Gtk.Label(label="ESSENTIALS & ÉPINGLÉS", xalign=0)
        self.lbl_essentials.get_style_context().add_class("pk-zen-section")
        self.sidebar_box.pack_start(self.lbl_essentials, False, False, 0)

        self.bm_strip = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        self.sidebar_box.pack_start(self.bm_strip, False, False, 0)

        # 5. Liste verticale défilante des onglets du workspace
        lbl_tabs = Gtk.Label(label="ONGLETS", xalign=0)
        lbl_tabs.get_style_context().add_class("pk-zen-section")
        self.sidebar_box.pack_start(lbl_tabs, False, False, 0)

        tab_scroll = Gtk.ScrolledWindow()
        tab_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.tab_strip = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        tab_scroll.add(self.tab_strip)
        self.sidebar_box.pack_start(tab_scroll, True, True, 0)

        # 6. Actions rapides en bas de barre latérale
        new_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        btn_new_tab = Gtk.Button(label="+ onglet")
        btn_new_tab.get_style_context().add_class("pk-tag")
        btn_new_tab.set_tooltip_text("Nouvel onglet (Ctrl+T)")
        btn_new_tab.connect("clicked", lambda *_: self.open_tab(default_home_url()))
        new_row.pack_start(btn_new_tab, True, True, 0)

        btn_priv = Gtk.Button(label="+ privé")
        btn_priv.get_style_context().add_class("pk-ghost")
        btn_priv.set_tooltip_text("Onglet privé éphémère (Ctrl+Shift+P)")
        btn_priv.connect("clicked", lambda *_: self.open_tab(default_home_url(), private=True))
        new_row.pack_start(btn_priv, False, False, 0)
        self.sidebar_box.pack_start(new_row, False, False, 0)

        util_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        btn_reopen = Gtk.Button(label="⎆")
        btn_reopen.get_style_context().add_class("pk-ghost")
        btn_reopen.set_tooltip_text("Rouvrir le dernier onglet fermé (Ctrl+Shift+T)")
        btn_reopen.connect("clicked", lambda *_: self.reopen_closed_tab())
        util_row.pack_start(btn_reopen, False, False, 0)

        btn_find = Gtk.Button(label="⌕")
        btn_find.get_style_context().add_class("pk-ghost")
        btn_find.set_tooltip_text("Chercher dans la page (Ctrl+F)")
        btn_find.connect("clicked", lambda *_: self.toggle_find_bar())
        util_row.pack_start(btn_find, False, False, 0)

        btn_hist = Gtk.Button(label="◷")
        btn_hist.get_style_context().add_class("pk-ghost")
        btn_hist.set_tooltip_text("Historique & Téléchargements (Ctrl+H)")
        btn_hist.connect("clicked", lambda *_: self.toggle_drawer())
        util_row.pack_start(btn_hist, False, False, 0)

        self.btn_shield = Gtk.Button(label="🛡" if self._adblock_enabled else "○")
        self.btn_shield.get_style_context().add_class("pk-tag-active" if self._adblock_enabled else "pk-ghost")
        self.btn_shield.set_tooltip_text("Bloqueur de pubs & trackers")
        self.btn_shield.connect("clicked", lambda *_: self._toggle_adblock())
        util_row.pack_start(self.btn_shield, False, False, 0)

        btn_z_out = Gtk.Button(label="−")
        btn_z_out.get_style_context().add_class("pk-ghost")
        btn_z_out.set_tooltip_text("Zoom arrière (Ctrl+-)")
        btn_z_out.connect("clicked", lambda *_: self._adjust_zoom(-0.1))
        util_row.pack_end(btn_z_out, False, False, 0)

        self.lbl_zoom = Gtk.Label(label="100%")
        self.lbl_zoom.get_style_context().add_class("pk-muted")
        util_row.pack_end(self.lbl_zoom, False, False, 4)

        btn_z_in = Gtk.Button(label="+")
        btn_z_in.get_style_context().add_class("pk-ghost")
        btn_z_in.set_tooltip_text("Zoom avant (Ctrl++)")
        btn_z_in.connect("clicked", lambda *_: self._adjust_zoom(0.1))
        util_row.pack_end(btn_z_in, False, False, 0)

        self.sidebar_box.pack_end(util_row, False, False, 0)

        # ── ZONE DROITE : WEBVIEW (+ SPLIT VIEW + BARRE DE RECHERCHE) ─────
        right_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.main_paned.pack2(right_box, True, True)

        self.web_paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        right_box.pack_start(self.web_paned, True, True, 0)

        self.notebook = Gtk.Notebook()
        self.notebook.set_show_tabs(False)
        self.notebook.set_show_border(False)
        self.web_paned.pack1(self.notebook, True, True)

        self.split_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        split_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        split_hdr.get_style_context().add_class("pk-zen-split-header")
        self.lbl_split_title = Gtk.Label(label="SPLIT // panneau secondaire", xalign=0)
        self.lbl_split_title.get_style_context().add_class("pk-muted")
        split_hdr.pack_start(self.lbl_split_title, True, True, 2)
        btn_close_split = Gtk.Button(label="×")
        btn_close_split.get_style_context().add_class("pk-ghost")
        btn_close_split.connect("clicked", lambda *_: self._exit_split_view())
        split_hdr.pack_end(btn_close_split, False, False, 0)
        self.split_box.pack_start(split_hdr, False, False, 0)

        self.split_slot = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.split_box.pack_start(self.split_slot, True, True, 0)
        self.web_paned.pack2(self.split_box, True, True)
        self.split_box.set_no_show_all(True)
        self.split_box.hide()

        # Barre de recherche dans la page (Ctrl+F)
        self.find_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.find_bar.get_style_context().add_class("pk-zen-findbar")
        self.entry_find = Gtk.Entry()
        self.entry_find.set_placeholder_text("chercher dans la page...")
        self.entry_find.get_style_context().add_class("pk-minimal-entry")
        self.entry_find.connect("changed", lambda *_: self._find_in_page(forward=True))
        self.entry_find.connect("activate", lambda *_: self._find_in_page(forward=True))
        self.find_bar.pack_start(self.entry_find, True, True, 0)

        btn_f_prev = Gtk.Button(label="▲")
        btn_f_prev.get_style_context().add_class("pk-ghost")
        btn_f_prev.connect("clicked", lambda *_: self._find_in_page(forward=False))
        self.find_bar.pack_start(btn_f_prev, False, False, 0)

        btn_f_next = Gtk.Button(label="▼")
        btn_f_next.get_style_context().add_class("pk-ghost")
        btn_f_next.connect("clicked", lambda *_: self._find_in_page(forward=True))
        self.find_bar.pack_start(btn_f_next, False, False, 0)

        btn_f_close = Gtk.Button(label="×")
        btn_f_close.get_style_context().add_class("pk-ghost")
        btn_f_close.connect("clicked", lambda *_: self.toggle_find_bar(force=False))
        self.find_bar.pack_end(btn_f_close, False, False, 0)

        right_box.pack_end(self.find_bar, False, False, 0)
        self.find_bar.set_no_show_all(True)
        self.find_bar.hide()

        # Tiroir Historique & Téléchargements (Ctrl+H)
        self.drawer_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.drawer_box.get_style_context().add_class("pk-zen-findbar")
        dr_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        dr_lbl = Gtk.Label(label="HISTORIQUE & TÉLÉCHARGEMENTS", xalign=0)
        dr_lbl.get_style_context().add_class("pk-zen-section")
        dr_hdr.pack_start(dr_lbl, True, True, 0)
        btn_dr_x = Gtk.Button(label="×")
        btn_dr_x.get_style_context().add_class("pk-ghost")
        btn_dr_x.connect("clicked", lambda *_: self.toggle_drawer(force=False))
        dr_hdr.pack_end(btn_dr_x, False, False, 0)
        self.drawer_box.pack_start(dr_hdr, False, False, 0)

        dr_sc = Gtk.ScrolledWindow()
        dr_sc.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        dr_sc.set_size_request(-1, 145)
        self.drawer_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        dr_sc.add(self.drawer_list)
        self.drawer_box.pack_start(dr_sc, True, True, 0)
        right_box.pack_end(self.drawer_box, False, False, 0)
        self.drawer_box.set_no_show_all(True)
        self.drawer_box.hide()

        self._rebuild_bookmarks_strip()

    def _rebuild_workspace_bar(self) -> None:
        for ch in self.ws_row.get_children():
            self.ws_row.remove(ch)
        for ws_id, ws_label in WORKSPACES:
            b = Gtk.Button(label=ws_label)
            b.get_style_context().add_class("pk-tag-active" if ws_id == self.active_workspace else "pk-ghost")
            b.connect("clicked", lambda *_, wid=ws_id: self.switch_workspace(wid))
            self.ws_row.pack_start(b, True, True, 0)
        self.ws_row.show_all()

    def switch_workspace(self, ws_id: str) -> None:
        if ws_id == self.active_workspace:
            return
        self.active_workspace = ws_id
        self._rebuild_workspace_bar()
        # Activer le premier onglet du workspace, sinon en ouvrir un
        for i, tab in enumerate(self._tabs):
            if tab["workspace"] == ws_id and not tab["pinned"]:
                self._switch_tab(i)
                return
        self.open_tab(default_home_url(), workspace=ws_id)

    def toggle_compact_mode(self, force: Optional[bool] = None) -> None:
        self._compact_mode = (not self._compact_mode) if force is None else force
        if self._compact_mode:
            self.sidebar_box.hide()
            self.btn_compact.set_label("⊞ sidebar")
        else:
            self.sidebar_box.show()
            self.btn_compact.set_label("⊟ sidebar")

    def toggle_split_view(self) -> None:
        if self._split_tab_idx is not None:
            self._exit_split_view()
            return
        cur = self.notebook.get_current_page()
        # Chercher un autre onglet ou en ouvrir un nouveau
        other = None
        for i in range(len(self._tabs)):
            if i != cur:
                other = i
                break
        if other is None:
            self.open_tab(default_home_url())
            other = len(self._tabs) - 1
            self.notebook.set_current_page(cur)
        self._enter_split_view(other)

    def _enter_split_view(self, tab_idx: int) -> None:
        if not (0 <= tab_idx < len(self._tabs)) or tab_idx == self.notebook.get_current_page():
            return
        self._exit_split_view()
        tab = self._tabs[tab_idx]
        w = tab["widget"]
        placeholder = Gtk.Box()
        self.notebook.remove_page(tab_idx)
        self.notebook.insert_page(placeholder, None, tab_idx)
        placeholder.show()
        self._split_placeholder = placeholder
        self._split_tab_idx = tab_idx
        self.split_slot.pack_start(w, True, True, 0)
        w.show_all()
        self.lbl_split_title.set_text(f"SPLIT // {(tab['title'] or 'onglet')[:30]}")
        self.split_box.show()
        self.split_box.show_all()
        alloc = self.web_paned.get_allocated_width()
        if alloc > 200:
            self.web_paned.set_position(alloc // 2)
        self.btn_split.get_style_context().remove_class("pk-tag")
        self.btn_split.get_style_context().add_class("pk-tag-active")
        self._rebuild_tab_strip()

    def _exit_split_view(self) -> None:
        if self._split_tab_idx is None:
            return
        idx = self._split_tab_idx
        self._split_tab_idx = None
        if 0 <= idx < len(self._tabs):
            w = self._tabs[idx]["widget"]
            if w.get_parent() is self.split_slot:
                self.split_slot.remove(w)
            cur = self.notebook.get_current_page()
            self.notebook.remove_page(idx)
            self.notebook.insert_page(w, None, idx)
            w.show_all()
            if cur >= 0:
                self.notebook.set_current_page(cur)
        self._split_placeholder = None
        self.split_box.hide()
        self.btn_split.get_style_context().remove_class("pk-tag-active")
        self.btn_split.get_style_context().add_class("pk-tag")
        self._rebuild_tab_strip()

    def toggle_find_bar(self, force: Optional[bool] = None) -> None:
        show = (not self.find_bar.get_visible()) if force is None else force
        if show:
            self.find_bar.show()
            self.find_bar.show_all()
            self.entry_find.grab_focus()
        else:
            self.find_bar.hide()
            v = self._current_view()
            if v is not None and WEBKIT_AVAILABLE:
                v.get_find_controller().search_finish()

    def _find_in_page(self, forward: bool = True) -> None:
        v = self._current_view()
        if v is None or not WEBKIT_AVAILABLE:
            return
        q = self.entry_find.get_text()
        fc = v.get_find_controller()
        if not q:
            fc.search_finish()
            return
        opts = WebKit2.FindOptions.CASE_INSENSITIVE | WebKit2.FindOptions.WRAP_AROUND
        if not forward:
            opts |= WebKit2.FindOptions.BACKWARDS
        fc.search(q, opts, 64)

    def _adjust_zoom(self, delta: Optional[float]) -> None:
        v = self._current_view()
        if v is None or not WEBKIT_AVAILABLE:
            return
        lvl = 1.0 if delta is None else max(0.5, min(2.5, v.get_zoom_level() + delta))
        v.set_zoom_level(lvl)
        self.lbl_zoom.set_text(f"{int(round(lvl * 100))}%")

    def _cycle_engine(self) -> None:
        self.engine_idx = (self.engine_idx + 1) % len(SEARCH_ENGINES)
        self.btn_engine.set_label(f"moteur: {self._current_engine_id()}")

    def _toggle_bookmark(self) -> None:
        v = self._current_view()
        uri = (v.get_uri() if v is not None and WEBKIT_AVAILABLE else self.entry_url.get_text()) or ""
        uri = uri.strip()
        if not uri:
            return
        title = (v.get_title() if v is not None and WEBKIT_AVAILABLE else uri) or uri
        existing = [b for b in self.bookmarks if b["url"] == uri]
        if existing:
            self.bookmarks = [b for b in self.bookmarks if b["url"] != uri]
        else:
            self.bookmarks.append({"title": title[:22], "url": uri})
        save_bookmarks(self.bookmarks)
        self._rebuild_bookmarks_strip()

    def _toggle_pin_tab(self, idx: int) -> None:
        if 0 <= idx < len(self._tabs):
            self._tabs[idx]["pinned"] = not self._tabs[idx]["pinned"]
            self._rebuild_bookmarks_strip()
            self._rebuild_tab_strip()

    def _rebuild_bookmarks_strip(self) -> None:
        for ch in self.bm_strip.get_children():
            self.bm_strip.remove(ch)
        pinned_tabs = [(i, t) for i, t in enumerate(self._tabs) if t.get("pinned")]
        if not self.bookmarks and not pinned_tabs:
            self.lbl_essentials.hide()
            self.bm_strip.hide()
            return
        self.lbl_essentials.show()
        for i, tab in pinned_tabs:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
            btn = Gtk.Button(label=f"📌 {(tab['title'] or 'épinglé')[:18]}")
            btn.get_style_context().add_class(
                "pk-zen-tab-active" if i == self.notebook.get_current_page() else "pk-zen-tab"
            )
            btn.connect("clicked", lambda *_, page=i: self._switch_tab(page))
            row.pack_start(btn, True, True, 0)
            b_unpin = Gtk.Button(label="×")
            b_unpin.get_style_context().add_class("pk-ghost")
            b_unpin.set_tooltip_text("Désépingler")
            b_unpin.connect("clicked", lambda *_, page=i: self._toggle_pin_tab(page))
            row.pack_end(b_unpin, False, False, 0)
            self.bm_strip.pack_start(row, False, False, 0)
        for bm in self.bookmarks:
            b = Gtk.Button(label=f"★ {bm['title']}")
            b.get_style_context().add_class("pk-ghost")
            for c in b.get_children():
                if isinstance(c, Gtk.Label):
                    c.set_xalign(0.0)
                    c.set_ellipsize(Pango.EllipsizeMode.END)
            b.connect("clicked", lambda *_, u=bm["url"]: self._navigate(u))
            self.bm_strip.pack_start(b, False, False, 0)
        self.bm_strip.show_all()

    def _current_view(self) -> Optional[Any]:
        idx = self.notebook.get_current_page()
        if 0 <= idx < len(self._tabs):
            return self._tabs[idx]["view"]
        return None

    def _with_view(self, fn: Any) -> None:
        v = self._current_view()
        if v is not None and WEBKIT_AVAILABLE:
            fn(v)

    def _navigate(self, url: str) -> None:
        v = self._current_view()
        if v is not None and WEBKIT_AVAILABLE:
            v.load_uri(url)

    def _on_url_activate(self, entry: Gtk.Entry) -> None:
        target = resolve_omnibox_target(entry.get_text(), self._current_engine_id())
        self._navigate(target)
        v = self._current_view()
        if v is not None:
            v.grab_focus()

    def open_tab(
        self,
        url: str,
        workspace: Optional[str] = None,
        pinned: bool = False,
        private: bool = False,
    ) -> None:
        ws = workspace or self.active_workspace
        if WEBKIT_AVAILABLE:
            settings = WebKit2.Settings()
            settings.set_enable_developer_extras(False)
            settings.set_enable_webgl(Path("/dev/dri/renderD128").exists())
            if private:
                ctx = WebKit2.WebContext.new_ephemeral()
                view = WebKit2.WebView.new_with_context(ctx)
                view.set_settings(settings)
            else:
                view = WebKit2.WebView.new_with_settings(settings)
            rgba = Gdk.RGBA(0.04, 0.04, 0.06, 1.0)
            view.set_background_color(rgba)
            self._apply_adblock_to_view(view)
            view.connect("notify::uri", self._on_view_uri_changed)
            view.connect("notify::title", self._on_view_title_changed)
            view.connect("load-changed", self._on_load_changed)
            view.connect("load-failed", self._on_load_failed)
            view.load_uri(url)
            widget = view
        else:
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            lbl = Gtk.Label(
                label="WebKit2GTK (gir1.2-webkit2-4.1) manquant.\nInstaller : sudo apt install gir1.2-webkit2-4.1"
            )
            lbl.get_style_context().add_class("pk-tag-danger")
            box.pack_start(lbl, True, True, 12)
            view = None
            widget = box

        page_idx = self.notebook.append_page(widget, None)
        tab_rec = {
            "view": view,
            "widget": widget,
            "title": "privé // nouvel onglet" if private else "nouvel onglet",
            "url": url,
            "workspace": ws,
            "pinned": pinned,
            "private": private,
        }
        self._tabs.append(tab_rec)
        widget.show_all()
        self.notebook.set_current_page(page_idx)
        self._rebuild_bookmarks_strip()
        self._rebuild_tab_strip()

    def close_tab(self, idx: int) -> None:
        if len(self._tabs) <= 1:
            self.close_viewer()
            return
        if 0 <= idx < len(self._tabs):
            if self._split_tab_idx is not None:
                was_split = self._split_tab_idx == idx
                self._exit_split_view()
                if was_split:
                    pass
            tab = self._tabs[idx]
            if not tab.get("private") and tab.get("url"):
                self._closed_tabs.append(
                    {"url": tab["url"], "title": tab["title"], "workspace": tab["workspace"]}
                )
            self.notebook.remove_page(idx)
            self._tabs.pop(idx)
            self._rebuild_bookmarks_strip()
            self._rebuild_tab_strip()
            self._sync_url_entry()

    def reopen_closed_tab(self) -> None:
        if not self._closed_tabs:
            return
        rec = self._closed_tabs.pop()
        self.open_tab(rec["url"], workspace=rec.get("workspace"))

    def _rebuild_tab_strip(self) -> None:
        for ch in self.tab_strip.get_children():
            self.tab_strip.remove(ch)
        cur = self.notebook.get_current_page()
        for i, tab in enumerate(self._tabs):
            if tab.get("pinned") or tab.get("workspace") != self.active_workspace:
                continue
            t_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=3)
            prefix = "◐ " if tab.get("private") else ("⊞ " if i == self._split_tab_idx else "▸ " if i == cur else "")
            title = f"{prefix}{(tab['title'] or 'onglet')[:22]}"
            btn = Gtk.Button(label=title)
            btn.get_style_context().add_class("pk-zen-tab-active" if i == cur else "pk-zen-tab")
            for c in btn.get_children():
                if isinstance(c, Gtk.Label):
                    c.set_xalign(0.0)
                    c.set_ellipsize(Pango.EllipsizeMode.END)
            btn.connect("clicked", lambda *_, page=i: self._switch_tab(page))
            t_box.pack_start(btn, True, True, 0)

            b_x = Gtk.Button(label="×")
            b_x.get_style_context().add_class("pk-ghost")
            b_x.connect("clicked", lambda *_, page=i: self.close_tab(page))
            t_box.pack_end(b_x, False, False, 0)
            self.tab_strip.pack_start(t_box, False, False, 0)
        self.tab_strip.show_all()

    def _switch_tab(self, page: int) -> None:
        if self._split_tab_idx == page:
            self._exit_split_view()
        self.notebook.set_current_page(page)
        self._rebuild_bookmarks_strip()
        self._rebuild_tab_strip()
        self._sync_url_entry()
        v = self._current_view()
        if v is not None and WEBKIT_AVAILABLE:
            self.lbl_zoom.set_text(f"{int(round(v.get_zoom_level() * 100))}%")

    def _sync_url_entry(self) -> None:
        v = self._current_view()
        if v is not None and WEBKIT_AVAILABLE:
            uri = v.get_uri() or ""
            if not self.entry_url.has_focus():
                self.entry_url.set_text(uri)

    def _on_view_uri_changed(self, view: Any, _param: Any) -> None:
        uri = view.get_uri() or ""
        for tab in self._tabs:
            if tab["view"] is view:
                tab["url"] = uri
                break
        if view == self._current_view():
            self._sync_url_entry()

    def _on_view_title_changed(self, view: Any, _param: Any) -> None:
        title = view.get_title() or "onglet"
        for i, tab in enumerate(self._tabs):
            if tab["view"] is view:
                tab["title"] = title
                if i == self._split_tab_idx:
                    self.lbl_split_title.set_text(f"SPLIT // {title[:30]}")
                break
        self._rebuild_bookmarks_strip()
        self._rebuild_tab_strip()
        if view == self._current_view():
            self.lbl_title.set_text(title[:42] or "Navigateur")

    def _on_load_changed(self, view: Any, event: Any) -> None:
        if not WEBKIT_AVAILABLE:
            return
        if event == WebKit2.LoadEvent.FINISHED:
            tab_rec = next((t for t in self._tabs if t["view"] is view), None)
            if not (tab_rec and tab_rec.get("private")):
                self._record_history(view.get_uri() or "", view.get_title() or "")
        if view != self._current_view():
            return
        if event == WebKit2.LoadEvent.STARTED:
            self.lbl_status.set_text("chargement...")
        elif event == WebKit2.LoadEvent.FINISHED:
            self.lbl_status.set_text("prêt")
            self.btn_back.set_sensitive(view.can_go_back())
            self.btn_fwd.set_sensitive(view.can_go_forward())

    def _on_load_failed(self, view: Any, _event: Any, failing_uri: str, error: Any) -> bool:
        if view == self._current_view():
            msg = getattr(error, "message", str(error))
            self.lbl_status.set_text(f"erreur : {msg[:48]}")
        return False

    def _hook_downloads(self) -> None:
        if not WEBKIT_AVAILABLE:
            return
        ctx = WebKit2.WebContext.get_default()
        if ctx is None:
            return

        def on_dl(_ctx: Any, dl: Any) -> None:
            dl_dir = Path.home() / "Téléchargements"
            if not dl_dir.exists():
                dl_dir = Path.home() / "Downloads"
            dl_dir.mkdir(parents=True, exist_ok=True)

            dl_rec: Dict[str, str] = {"name": "download.bin", "path": "", "status": "en cours"}

            def on_decide(_dl: Any, suggested: str) -> bool:
                dest = dl_dir / (suggested or "download.bin")
                _dl.set_destination(dest.as_uri())
                dl_rec["name"] = dest.name
                dl_rec["path"] = str(dest)
                self._downloads.insert(0, dl_rec)
                if self.drawer_box.get_visible():
                    self._rebuild_drawer()
                self.lbl_status.set_text(f"téléchargement : {dest.name}")
                return True

            def on_finished(_dl: Any) -> None:
                dl_rec["status"] = "terminé"
                if self.drawer_box.get_visible():
                    self._rebuild_drawer()
                self.lbl_status.set_text("téléchargement terminé")
                if shutil.which("notify-send"):
                    subprocess.Popen(["notify-send", "Project_K Browser", f"Téléchargement terminé dans {dl_dir.name}"])

            dl.connect("decide-destination", on_decide)
            dl.connect("finished", on_finished)

        ctx.connect("download-started", on_dl)

    def _init_adblocker(self) -> None:
        if not WEBKIT_AVAILABLE or not hasattr(WebKit2, "UserContentFilterStore"):
            return
        try:
            cache_dir = Path(os.path.expanduser("~/.cache/project_k/adblock"))
            cache_dir.mkdir(parents=True, exist_ok=True)
            store = WebKit2.UserContentFilterStore.new(str(cache_dir))
            rules = json.dumps(
                [
                    {
                        "trigger": {
                            "url-filter": ".*(doubleclick\\.net|googlesyndication\\.com|google-analytics\\.com|googletagmanager\\.com|adservice\\.google|facebook\\.net/en_US/fbevents|scorecardresearch\\.com).*"
                        },
                        "action": {"type": "block"},
                    }
                ]
            ).encode("utf-8")
            from gi.repository import GLib

            def _on_saved(st: Any, res: Any) -> None:
                try:
                    self._content_filter = st.save_finish(res)
                    if self._adblock_enabled:
                        for tab in self._tabs:
                            if tab.get("view") is not None:
                                self._apply_adblock_to_view(tab["view"])
                except Exception:
                    pass

            store.save("pk_shield", GLib.Bytes.new(rules), None, _on_saved)
        except Exception:
            pass

    def _apply_adblock_to_view(self, view: Any) -> None:
        if not WEBKIT_AVAILABLE or self._content_filter is None:
            return
        try:
            ucm = view.get_user_content_manager()
            ucm.remove_all_filters()
            if self._adblock_enabled:
                ucm.add_filter(self._content_filter)
        except Exception:
            pass

    def _toggle_adblock(self) -> None:
        self._adblock_enabled = not self._adblock_enabled
        self.btn_shield.set_label("🛡" if self._adblock_enabled else "○")
        ctx = self.btn_shield.get_style_context()
        ctx.remove_class("pk-tag-active" if not self._adblock_enabled else "pk-ghost")
        ctx.add_class("pk-tag-active" if self._adblock_enabled else "pk-ghost")
        for tab in self._tabs:
            if tab.get("view") is not None:
                self._apply_adblock_to_view(tab["view"])

    def _record_history(self, url: str, title: str) -> None:
        if not url or url.startswith(("about:", "file://")):
            return
        clean_title = (title or url)[:48]
        self.history = [h for h in self.history if h.get("url") != url]
        self.history.insert(0, {"url": url, "title": clean_title})
        self.history = self.history[:80]

    def _save_session(self) -> None:
        try:
            data = load_browser_state()
            data["bookmarks"] = self.bookmarks
            data["history"] = self.history[:80]
            data["engine_idx"] = self.engine_idx
            data["active_workspace"] = self.active_workspace
            data["adblock_enabled"] = self._adblock_enabled
            data["session_tabs"] = [
                {
                    "url": t.get("url") or default_home_url(),
                    "workspace": t.get("workspace", WORKSPACES[0][0]),
                    "pinned": bool(t.get("pinned", False)),
                }
                for t in self._tabs
                if not t.get("private") and t.get("url")
            ][:24]
            save_browser_state(data)
        except Exception:
            pass

    def toggle_drawer(self, force: Optional[bool] = None) -> None:
        show = (not self.drawer_box.get_visible()) if force is None else force
        if show:
            self._rebuild_drawer()
            self.drawer_box.show()
            self.drawer_box.show_all()
        else:
            self.drawer_box.hide()

    def _rebuild_drawer(self) -> None:
        for ch in self.drawer_list.get_children():
            self.drawer_list.remove(ch)
        if self._downloads:
            for dl in self._downloads[:6]:
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                lbl = Gtk.Label(label=f"↓ {dl['name']} ({dl['status']})", xalign=0)
                lbl.get_style_context().add_class("pk-accent")
                row.pack_start(lbl, True, True, 0)
                if dl.get("path") and Path(dl["path"]).exists():
                    b_open = Gtk.Button(label="ouvrir")
                    b_open.get_style_context().add_class("pk-tag")
                    b_open.connect(
                        "clicked",
                        lambda *_, p=dl["path"]: subprocess.Popen(["xdg-open", p]),
                    )
                    row.pack_end(b_open, False, False, 0)
                self.drawer_list.pack_start(row, False, False, 0)
        if self.history:
            for h in self.history[:18]:
                b = Gtk.Button(label=f"◷ {h.get('title', h['url'])}")
                b.get_style_context().add_class("pk-ghost")
                for c in b.get_children():
                    if isinstance(c, Gtk.Label):
                        c.set_xalign(0.0)
                        c.set_ellipsize(Pango.EllipsizeMode.END)
                b.connect("clicked", lambda *_, u=h["url"]: (self.open_tab(u), self.toggle_drawer(force=False)))
                self.drawer_list.pack_start(b, False, False, 0)
        if not self._downloads and not self.history:
            empty = Gtk.Label(label="Aucun téléchargement ou historique récent.", xalign=0)
            empty.get_style_context().add_class("pk-muted")
            self.drawer_list.pack_start(empty, False, False, 4)
        self.drawer_list.show_all()

    def _on_browser_key(self, _w: Gtk.Widget, event: Gdk.EventKey) -> bool:
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        shift = bool(event.state & Gdk.ModifierType.SHIFT_MASK)
        alt = bool(event.state & Gdk.ModifierType.MOD1_MASK)
        kv = event.keyval
        if ctrl and kv in (Gdk.KEY_l, Gdk.KEY_L):
            if self._compact_mode:
                self.toggle_compact_mode(force=False)
            self.entry_url.grab_focus()
            self.entry_url.select_region(0, -1)
            return True
        if ctrl and kv in (Gdk.KEY_b, Gdk.KEY_B):
            self.toggle_compact_mode()
            return True
        if ctrl and alt and kv in (Gdk.KEY_v, Gdk.KEY_V):
            self.toggle_split_view()
            return True
        if ctrl and shift and kv in (Gdk.KEY_t, Gdk.KEY_T):
            self.reopen_closed_tab()
            return True
        if ctrl and shift and kv in (Gdk.KEY_p, Gdk.KEY_P):
            self.open_tab(default_home_url(), private=True)
            return True
        if ctrl and kv in (Gdk.KEY_t, Gdk.KEY_T):
            self.open_tab(default_home_url())
            return True
        if ctrl and kv in (Gdk.KEY_w, Gdk.KEY_W):
            self.close_tab(self.notebook.get_current_page())
            return True
        if ctrl and kv in (Gdk.KEY_f, Gdk.KEY_F):
            self.toggle_find_bar()
            return True
        if ctrl and kv in (Gdk.KEY_h, Gdk.KEY_H):
            self.toggle_drawer()
            return True
        if ctrl and kv in (Gdk.KEY_d, Gdk.KEY_D):
            self._toggle_bookmark()
            return True
        if ctrl and kv in (Gdk.KEY_plus, Gdk.KEY_equal, Gdk.KEY_KP_Add):
            self._adjust_zoom(0.1)
            return True
        if ctrl and kv in (Gdk.KEY_minus, Gdk.KEY_KP_Subtract):
            self._adjust_zoom(-0.1)
            return True
        if ctrl and kv in (Gdk.KEY_0, Gdk.KEY_KP_0):
            self._adjust_zoom(None)
            return True
        if (ctrl and kv in (Gdk.KEY_r, Gdk.KEY_R)) or kv == Gdk.KEY_F5:
            self._with_view(lambda v: v.reload())
            return True
        if alt and kv == Gdk.KEY_Left:
            self._with_view(lambda v: v.go_back())
            return True
        if alt and kv == Gdk.KEY_Right:
            self._with_view(lambda v: v.go_forward())
            return True
        if kv == Gdk.KEY_Escape and self.find_bar.get_visible():
            self.toggle_find_bar(force=False)
            return True
        return False


def run_self_test() -> int:
    assert resolve_omnibox_target("https://example.com") == "https://example.com"
    assert resolve_omnibox_target("github.com") == "https://github.com"
    assert resolve_omnibox_target("localhost:8080") == "http://localhost:8080"
    assert "duckduckgo.com/?q=arch+linux" in resolve_omnibox_target("arch linux", "duckduckgo")
    assert "startpage.com" in resolve_omnibox_target("test", "startpage")
    print(f"BROWSER SELF-TEST OK (webkit2={WEBKIT_AVAILABLE})")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Project_K — Navigateur Minimaliste")
    parser.add_argument("url", nargs="?", default=None, help="URL ou recherche initiale")
    parser.add_argument("--check", "--self-test", dest="self_test", action="store_true", help="Auto-test sans fenêtre")
    args = parser.parse_args(argv)
    if args.self_test:
        return run_self_test()
    win = BrowserWindow(initial_url=args.url, standalone=True)
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
