#!/usr/bin/env python3
"""
Project_K — Écran de Bienvenue & Mémo Raccourcis (`overlay-os/welcome/pk-welcome.py`).
Aide les nouveaux utilisateurs à découvrir le bureau "Zéro Barre", choisir le thème,
changer la disposition clavier et lancer les applications principales.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import subprocess
import sys
from typing import List, Optional

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if not (PROJECT_ROOT / "app").is_dir():
    for cand in (Path.home() / "Project_k", Path.home() / "Home" / "PProjets" / "Project_k"):
        if (cand / "app").is_dir():
            PROJECT_ROOT = cand
            break
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.pk_sysutils import get_system_edition, set_system_edition  # noqa: E402
from app.pk_viewer import BaseMinimalViewerWindow  # noqa: E402
from app.theme_engine import ThemeEngine  # noqa: E402

SHORTCUTS = [
    ("Super+T / Ctrl+Alt+T", "Ouvrir le terminal Kitty (Super+Entrée pour terminal onglets)"),
    ("Ctrl + Espace / Alt+F2", "Lanceur d'applications Wofi | Super+Espace : changer clavier FR/US"),
    ("Super + A / Super + H", "Hub complet de la suite Project_K (14 applications)"),
    ("Super + I", "Installateur Universel d'Applications par IA (locale ou cloud)"),
    ("Super + P", "Configuration Écrans (Cloner / Étendre) | Super+Shift+P : Perf"),
    ("Super + S", "Paramètres Ubuntu-grade (Son, Wi-Fi, BT, Écrans, Souris, Énergie)"),
    ("Alt + Tab / Super + Tab", "Basculer entre les fenêtres ouvertes | Alt+F10 : Plein écran"),
    ("Alt + F4 / Super + Q", "Fermer la fenêtre active | Ctrl+Alt+Flèches : Changer de bureau"),
    ("Super + E / B / K", "Fichiers (E), Zen Browser (B), Vault (K), Presse-papier (Super+V)"),
    ("Super + L / F1", "Verrouiller l'écran (L) | Ouvrir le Cyber HUD (F1)"),
]


class WelcomeWindow(BaseMinimalViewerWindow):
    def __init__(self, theme_engine: Optional[ThemeEngine] = None, standalone: bool = True) -> None:
        super().__init__(Path("welcome"), "guide", theme_engine=theme_engine, standalone=standalone, width=720, height=520)
        self.lbl_title.set_text("Guide")
        self.set_title("Guide")

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        root.set_border_width(14)
        self.body_box.pack_start(root, True, True, 0)

        intro = Gtk.Label(
            label="◈  BIENVENUE SUR PROJECT_K  ◈\nInterface minimaliste centrée, transparente et ultra-légère.",
            xalign=0.5,
        )
        intro.set_justify(Gtk.Justification.CENTER)
        intro.set_halign(Gtk.Align.CENTER)
        intro.set_line_wrap(True)
        intro.get_style_context().add_class("pk-accent")
        root.pack_start(intro, False, False, 2)

        # Sélecteur des modes d'utilisation au premier lancement
        mode_hdr = Gtk.Label(
            label="CHOISIS TON MODE SYSTÈME (modifiable à tout moment dans Paramètres) :",
            xalign=0.5,
        )
        mode_hdr.set_halign(Gtk.Align.CENTER)
        mode_hdr.get_style_context().add_class("pk-muted")
        root.pack_start(mode_hdr, False, False, 0)

        mode_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        cur_ed = get_system_edition()["edition"]
        self._mode_btns = {}
        for mid, mlabel, mtip in (
            ("normal", "◈ NORMAL (Bureau, Zen, Discord & Steam)", "Bureau Hyprland complet + Zen Browser + Discord + Steam"),
            ("server", "▤ SERVEUR (TTY Only)", "Mode Console TTY uniquement (sans interface graphique au prochain login)"),
        ):
            bm = Gtk.Button(label=mlabel)
            bm.set_tooltip_text(mtip)
            bm.get_style_context().add_class("pk-tag-active" if mid == cur_ed else "pk-tag")
            bm.connect("clicked", lambda *_, m=mid: self._select_mode(m))
            self._mode_btns[mid] = bm
            mode_row.pack_start(bm, True, True, 0)
        root.pack_start(mode_row, False, False, 2)

        # Raccourcis essentiels dans une carte centrée
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        card.get_style_context().add_class("pk-settings-section")
        grid = Gtk.Grid()
        grid.set_halign(Gtk.Align.CENTER)
        grid.set_valign(Gtk.Align.CENTER)
        grid.set_column_spacing(22)
        grid.set_row_spacing(6)
        for row_idx, (key, desc) in enumerate(SHORTCUTS):
            lk = Gtk.Label(label=key, xalign=1.0)
            lk.get_style_context().add_class("pk-accent")
            ld = Gtk.Label(label=desc, xalign=0.0)
            ld.get_style_context().add_class("pk-muted")
            grid.attach(lk, 0, row_idx, 1, 1)
            grid.attach(ld, 1, row_idx, 1, 1)
        card.pack_start(grid, True, True, 4)
        root.pack_start(card, True, True, 4)

        # Sélecteur Clavier & Écran externe
        hw_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        lbl_kb = Gtk.Label(label="Clavier :")
        lbl_kb.get_style_context().add_class("pk-muted")
        hw_row.pack_start(lbl_kb, False, False, 0)
        for layout in ("fr", "us", "be", "ch"):
            b = Gtk.Button(label=layout.upper())
            b.get_style_context().add_class("pk-tag")
            b.connect("clicked", lambda *_, l=layout: self._set_kb(l))
            hw_row.pack_start(b, False, False, 0)

        b_mon = Gtk.Button(label="Détecter écran externe")
        b_mon.get_style_context().add_class("pk-tag")
        b_mon.connect("clicked", lambda *_: self._detect_monitors())
        hw_row.pack_end(b_mon, False, False, 0)
        root.pack_start(hw_row, False, False, 2)

        # Actions rapides
        act_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        pkctl = str(PROJECT_ROOT / "pkctl")
        for lbl, cmd in (
            ("Store IA", [pkctl, "store"]),
            ("Hub Apps", [pkctl, "hub"]),
            ("Fichiers", [pkctl, "app"]),
            ("Navigateur", [pkctl, "browser"]),
            ("Écrans / Son", [pkctl, "settings"]),
        ):
            b = Gtk.Button(label=lbl)
            b.get_style_context().add_class("pk-tag-active")
            b.connect("clicked", lambda *_, c=cmd: subprocess.Popen(c))
            act_row.pack_start(b, False, False, 0)

        b_ok = Gtk.Button(label="Compris (Fermer)")
        b_ok.get_style_context().add_class("pk-ghost")
        b_ok.connect("clicked", lambda *_: self.close_viewer())
        act_row.pack_end(b_ok, False, False, 0)
        root.pack_start(act_row, False, False, 0)

    def _set_kb(self, layout: str) -> None:
        if shutil.which("hyprctl"):
            subprocess.run(["hyprctl", "keyword", "input:kb_layout", layout], capture_output=True)
            self.lbl_status.set_text(f"clavier : {layout.upper()}")
        else:
            self.lbl_status.set_text(f"clavier {layout.upper()} (nécessite Hyprland)")

    def _detect_monitors(self) -> None:
        if shutil.which("hyprctl"):
            subprocess.run(["hyprctl", "keyword", "monitor", ",preferred,auto,1"], capture_output=True)
            self.lbl_status.set_text("écrans rafraîchis")
        else:
            self.lbl_status.set_text("détection écrans : nécessite Hyprland")

    def _select_mode(self, mode_id: str) -> None:
        ok, msg = set_system_edition(mode_id, install_extras=True)
        self.lbl_status.set_text(msg)
        if ok:
            for k, b in self._mode_btns.items():
                ctx = b.get_style_context()
                ctx.remove_class("pk-tag-active")
                ctx.remove_class("pk-tag")
                ctx.add_class("pk-tag-active" if k == mode_id else "pk-tag")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Project_K — Guide de démarrage")
    parser.add_argument("--self-test", "--check", dest="self_test", action="store_true")
    parser.add_argument("--first-run", action="store_true", help="N'ouvre qu'au tout premier lancement")
    args = parser.parse_args(argv)
    if args.self_test:
        assert len(SHORTCUTS) >= 8
        print("WELCOME SELF-TEST OK")
        return 0
    marker = Path.home() / ".config" / "project_k" / ".welcomed"
    if args.first_run:
        if marker.exists():
            return 0
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("1\n", encoding="utf-8")
    win = WelcomeWindow(standalone=True)
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
