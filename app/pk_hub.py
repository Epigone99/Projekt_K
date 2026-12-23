#!/usr/bin/env python3
"""
Project_K — Hub & Lanceur Local d'Applications (`app/pk_hub.py`).
Permet de parcourir, filtrer et lancer en 1 clic toutes les applications autonomes Project_K
(`app/`) sans toucher à la surcouche OS (`overlay-os/`).
"""

from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import sys
from typing import Any, Dict, List, Optional

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gtk, Pango  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.pk_viewer import BaseMinimalViewerWindow  # noqa: E402
from app.theme_engine import ThemeEngine  # noqa: E402

APP_CATALOG: List[Dict[str, str]] = [
    {
        "id": "files",
        "name": "Gestionnaire de fichiers",
        "script": "app/main.py",
        "icon": "system-file-manager-symbolic",
        "category": "SYSTÈME",
        "desc": "Explorateur hybride Local/Sync/Cloud, terminal VTE auto-clear, épinglés & IA.",
    },
    {
        "id": "vault",
        "name": "Vault (Mots de passe)",
        "script": "app/pk_vault.py",
        "icon": "dialog-password-symbolic",
        "category": "SYSTÈME",
        "desc": "Coffre autonome chiffré AES-256 (.pkv, sans KeePass) + compat .kdbx + extension Zen/Firefox.",
    },
    {
        "id": "term",
        "name": "Terminal",
        "script": "app/pk_term.py",
        "icon": "utilities-terminal-symbolic",
        "category": "SYSTÈME",
        "desc": "Terminal VTE minimaliste multi-onglets, zoom et thème synchronisé.",
    },
    {
        "id": "perf",
        "name": "Moniteur de performances",
        "script": "app/pk_perf.py",
        "icon": "utilities-system-monitor-symbolic",
        "category": "SYSTÈME",
        "desc": "Télémétrie CPU/RAM/Réseau/Disque temps réel + gestion des processus.",
    },
    {
        "id": "notes",
        "name": "Notes & Tâches",
        "script": "app/pk_notes.py",
        "icon": "accessories-text-editor-symbolic",
        "category": "PRODUCTIVITÉ",
        "desc": "Bloc-notes Markdown rapide, recherche instantanée et checklists interactives.",
    },
    {
        "id": "kanban",
        "name": "Kanban (Projets)",
        "script": "app/pk_kanban.py",
        "icon": "view-list-symbolic",
        "category": "PRODUCTIVITÉ",
        "desc": "Tableau Kanban 3 colonnes multi-projets, priorités, tags & recherche instantanée.",
    },
    {
        "id": "clock",
        "name": "Calendrier & Pomodoro",
        "script": "app/pk_clock.py",
        "icon": "x-office-calendar-symbolic",
        "category": "PRODUCTIVITÉ",
        "desc": "Agenda mensuel avec mémos par date, Pomodoro Cairo, minuteurs & chronomètre.",
    },
    {
        "id": "devtools",
        "name": "DevTools & Crypto",
        "script": "app/pk_devtools.py",
        "icon": "applications-engineering-symbolic",
        "category": "DEV & RÉSEAU",
        "desc": "Formateur JSON, Base64/URL/Hex, inspecteur JWT local, SHA/MD5/UUID, Regex & Diff.",
    },
    {
        "id": "nettools",
        "name": "Réseau & Diagnostics",
        "script": "app/pk_nettools.py",
        "icon": "network-wired-symbolic",
        "category": "DEV & RÉSEAU",
        "desc": "Interfaces & ports en écoute, courbe Ping Cairo, DNS, scanner TCP & cibles SSH.",
    },
    {
        "id": "calc",
        "name": "Calculatrice & Convertisseur",
        "script": "app/pk_calc.py",
        "icon": "accessories-calculator-symbolic",
        "category": "OUTILS & MÉDIA",
        "desc": "Expressions scientifiques, mode Programmeur (DEC/HEX/BIN/OCT) et unités.",
    },
    {
        "id": "color",
        "name": "Studio Couleur & WCAG",
        "script": "app/pk_color.py",
        "icon": "applications-graphics-symbolic",
        "category": "OUTILS & MÉDIA",
        "desc": "Sélecteur RGB/HEX, contraste WCAG AA/AAA, harmonies & export CSS/Hyprland.",
    },
    {
        "id": "media",
        "name": "Lecteur Audio",
        "script": "app/pk_media.py",
        "icon": "audio-x-generic-symbolic",
        "category": "OUTILS & MÉDIA",
        "desc": "Lecteur musique GStreamer natif avec barre d'onde Cairo, file de lecture & volume.",
    },
    {
        "id": "archive",
        "name": "Archives",
        "script": "app/pk_archive.py",
        "icon": "package-x-generic-symbolic",
        "category": "OUTILS & MÉDIA",
        "desc": "Inspection, extraction sécurisée et création d'archives .zip / .tar.gz / .tar.xz.",
    },
    {
        "id": "agent",
        "name": "Agent IA Cyberpunk",
        "script": "app/pk_agent.py",
        "icon": "utilities-terminal-symbolic",
        "category": "SYSTÈME",
        "desc": "Assistant IA minimaliste Project_K (Gemini Google AI Studio / Ollama) : fichiers, copier/coller & OS.",
    },
    {
        "id": "store",
        "name": "Finder IA (Apps & Auto-Update)",
        "script": "app/pk_store.py",
        "icon": "system-software-install-symbolic",
        "category": "SYSTÈME",
        "desc": "Tape un nom d'application : l'IA compare toutes les voies d'install et conseille celle avec auto-updates.",
    },
]

HUB_CATEGORIES: List[str] = ["TOUT", "SYSTÈME", "PRODUCTIVITÉ", "DEV & RÉSEAU", "OUTILS & MÉDIA"]


def available_apps() -> List[Dict[str, str]]:
    return [a for a in APP_CATALOG if (PROJECT_ROOT / a["script"]).exists()]


class HubWindow(BaseMinimalViewerWindow):
    def __init__(self, theme_engine: Optional[ThemeEngine] = None, standalone: bool = True) -> None:
        super().__init__(
            Path("hub"),
            "hub",
            theme_engine=theme_engine,
            standalone=standalone,
            width=760,
            height=540,
        )
        self.lbl_title.set_text("Hub")
        self.set_title("Hub")
        self._active_category: str = "TOUT"
        self._cat_btns: Dict[str, Gtk.Button] = {}
        self._filtered: List[Dict[str, str]] = []
        self._build_ui()
        self._render_cards()

    def _on_base_key_press(self, _widget: Gtk.Widget, event: Gdk.EventKey) -> bool:
        keyname = Gdk.keyval_name(event.keyval) or ""
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        if keyname == "F11":
            self.toggle_fullscreen()
            return True
        if keyname == "Escape" or (ctrl and keyname in ("q", "Q")):
            self.close_viewer()
            return True
        return False

    def _build_ui(self) -> None:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        root.set_border_width(12)
        self.body_box.pack_start(root, True, True, 0)

        top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.entry_search = Gtk.Entry()
        self.entry_search.set_width_chars(12)
        self.entry_search.set_placeholder_text("chercher une app et appuyer sur Entrée...")
        self.entry_search.get_style_context().add_class("pk-minimal-entry")
        self.entry_search.connect("changed", lambda *_: self._render_cards())
        self.entry_search.connect("activate", lambda *_: self._launch_first())
        top_row.pack_start(self.entry_search, True, True, 0)

        # Sélecteur rapide de thème
        self.theme_combo = Gtk.ComboBoxText()
        active_id = self.theme_engine.get_active_theme()["id"]
        active_idx = 0
        for idx, th in enumerate(self.theme_engine.list_themes()):
            tid = str(th["id"])
            self.theme_combo.append(tid, tid.split("-")[0])
            if tid == active_id:
                active_idx = idx
        self.theme_combo.set_active(active_idx)
        self.theme_combo.connect("changed", self._on_theme_changed)
        top_row.pack_end(self.theme_combo, False, False, 0)
        root.pack_start(top_row, False, False, 0)

        cat_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        cat_bar.get_style_context().add_class("pk-settings-tabs")
        for cat in HUB_CATEGORIES:
            b = Gtk.Button(label=cat)
            b.get_style_context().add_class("pk-settings-tab-active" if cat == "TOUT" else "pk-settings-tab")
            b.connect("clicked", lambda *_, c=cat: self._select_category(c))
            cat_bar.pack_start(b, False, False, 0)
            self._cat_btns[cat] = b
        root.pack_start(cat_bar, False, False, 0)

        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.flow = Gtk.FlowBox()
        self.flow.set_selection_mode(Gtk.SelectionMode.NONE)
        self.flow.set_homogeneous(True)
        self.flow.set_row_spacing(8)
        self.flow.set_column_spacing(8)
        self.flow.set_max_children_per_line(2)
        self.flow.set_min_children_per_line(1)
        sc.add(self.flow)
        root.pack_start(sc, True, True, 0)

    def _on_theme_changed(self, combo: Gtk.ComboBoxText) -> None:
        tid = combo.get_active_id()
        if tid:
            try:
                self.theme_engine.set_active_theme(tid)
                self._apply_css()
                self.queue_draw()
                self.lbl_footer.set_text(f"thème actif : {tid}")
            except Exception as exc:
                self.lbl_footer.set_text(f"erreur thème : {exc}")

    def _select_category(self, cat: str) -> None:
        self._active_category = cat
        for c, btn in self._cat_btns.items():
            ctx = btn.get_style_context()
            ctx.remove_class("pk-settings-tab")
            ctx.remove_class("pk-settings-tab-active")
            ctx.add_class("pk-settings-tab-active" if c == cat else "pk-settings-tab")
        self._render_cards()

    def _render_cards(self) -> None:
        for ch in self.flow.get_children():
            self.flow.remove(ch)
        q = self.entry_search.get_text().strip().lower()
        apps = available_apps()
        self._filtered = [
            a
            for a in apps
            if (self._active_category == "TOUT" or a["category"] == self._active_category)
            and (
                not q
                or q in a["name"].lower()
                or q in a["desc"].lower()
                or q in a["category"].lower()
                or q in a["id"].lower()
            )
        ]
        for app_rec in self._filtered:
            btn = Gtk.Button()
            btn.set_relief(Gtk.ReliefStyle.NONE)
            btn.get_style_context().add_class("pk-settings-section")

            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            img = Gtk.Image.new_from_icon_name(app_rec["icon"], Gtk.IconSize.BUTTON)
            img.set_pixel_size(16)
            img.get_style_context().add_class("pk-icon-dir")
            hdr.pack_start(img, False, False, 0)

            lbl_n = Gtk.Label(label=app_rec["name"], xalign=0)
            lbl_n.set_ellipsize(Pango.EllipsizeMode.END)
            lbl_n.get_style_context().add_class("pk-accent")
            hdr.pack_start(lbl_n, True, True, 0)

            lbl_cat = Gtk.Label(label=app_rec["category"])
            lbl_cat.get_style_context().add_class("pk-badge-dir")
            hdr.pack_end(lbl_cat, False, False, 0)
            card.pack_start(hdr, False, False, 0)

            lbl_d = Gtk.Label(label=app_rec["desc"], xalign=0)
            lbl_d.set_line_wrap(True)
            lbl_d.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
            lbl_d.set_max_width_chars(34)
            lbl_d.get_style_context().add_class("pk-muted")
            card.pack_start(lbl_d, True, True, 0)

            btn.add(card)
            btn.connect("clicked", lambda *_, rec=app_rec: self.launch_app(rec))
            self.flow.add(btn)

        self.flow.show_all()
        self.lbl_status.set_text(f"{len(self._filtered)} app(s)")

    def _launch_first(self) -> None:
        if self._filtered:
            self.launch_app(self._filtered[0])

    def launch_app(self, app_rec: Dict[str, str]) -> Optional[subprocess.Popen[bytes]]:
        script_path = PROJECT_ROOT / app_rec["script"]
        if not script_path.exists():
            self.lbl_footer.set_text(f"introuvable : {script_path}")
            return None
        try:
            proc = subprocess.Popen(
                [sys.executable, str(script_path)],
                cwd=str(PROJECT_ROOT),
                start_new_session=True,
            )
            self.lbl_footer.set_text(f"lancé : {app_rec['name']} (pid {proc.pid})")
            return proc
        except Exception as exc:
            self.lbl_footer.set_text(f"erreur lancement : {exc}")
            return None


def run_self_test() -> int:
    apps = available_apps()
    assert len(apps) >= 7, f"expected >= 7 apps, got {len(apps)}"
    print(f"HUB SELF-TEST OK ({len(apps)} apps)")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Project_K — Hub d'applications local")
    parser.add_argument("--check", "--self-test", dest="self_test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return run_self_test()
    win = HubWindow(standalone=True)
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
