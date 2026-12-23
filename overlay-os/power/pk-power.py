#!/usr/bin/env python3
"""
Project_K — Menu Alimentation Minimaliste (`overlay-os/power/pk-power.py`).
Actions : Verrouiller, Veille, Redémarrer, Éteindre, Déconnexion Hyprland.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any, Dict, List, Optional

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

from app.pk_sysutils import get_power_profile, set_power_profile  # noqa: E402
from app.pk_viewer import BaseMinimalViewerWindow  # noqa: E402


def build_power_actions(dry_run: bool = False) -> List[dict[str, Any]]:
    lock_sh = str(PROJECT_ROOT / "overlay-os" / "lock" / "lock.sh")
    return [
        {"id": "lock", "label": "Verrouiller (Super+L)", "cmd": [lock_sh], "confirm": False, "danger": False},
        {"id": "suspend", "label": "Mettre en veille", "cmd": ["systemctl", "suspend"], "confirm": False, "danger": False},
        {"id": "logout", "label": "Fermer la session Hyprland", "cmd": ["hyprctl", "dispatch", "exit"], "confirm": True, "danger": False},
        {"id": "reboot", "label": "Redémarrer le PC", "cmd": ["systemctl", "reboot", "-i"], "confirm": True, "danger": True},
        {"id": "poweroff", "label": "Éteindre le PC", "cmd": ["systemctl", "poweroff", "-i"], "confirm": True, "danger": True},
    ]


class PowerMenuWindow(BaseMinimalViewerWindow):
    def __init__(self, dry_run: bool = False, standalone: bool = True) -> None:
        super().__init__(Path("power"), "power", standalone=standalone, width=380, height=340)
        self.dry_run = dry_run or os.environ.get("PROJECT_K_DRY_RUN") == "1"
        self.lbl_title.set_text("Alimentation")
        self.set_title("Alimentation")

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_border_width(16)
        box.set_valign(Gtk.Align.CENTER)
        self.body_box.pack_start(box, True, True, 0)

        hdr = Gtk.Label(label="⏻  SESSION & ÉNERGIE", xalign=0.5)
        hdr.set_halign(Gtk.Align.CENTER)
        hdr.get_style_context().add_class("pk-accent")
        box.pack_start(hdr, False, False, 2)

        self._pending_id: Optional[str] = None
        for act in build_power_actions(self.dry_run):
            btn = Gtk.Button(label=act["label"])
            btn.get_style_context().add_class("pk-tag-danger" if act["danger"] else "pk-tag")
            btn.connect("clicked", lambda b, a=act: self._on_action(b, a))
            box.pack_start(btn, False, False, 0)

        lbl_prof = Gtk.Label(label="PROFIL D'ÉNERGIE", xalign=0.5)
        lbl_prof.set_halign(Gtk.Align.CENTER)
        lbl_prof.get_style_context().add_class("pk-section-title")
        box.pack_start(lbl_prof, False, False, 4)

        # Profils d'énergie (power-profiles-daemon)
        prof_info = get_power_profile()
        prof_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        prof_row.set_homogeneous(True)
        self._prof_btns: Dict[str, Gtk.Button] = {}
        for pid, plabel in (("power-saver", "ÉCO"), ("balanced", "ÉQUILIBRÉ"), ("performance", "PERF")):
            pb = Gtk.Button(label=plabel)
            pb.get_style_context().add_class("pk-tag-active" if pid == prof_info["active"] else "pk-tag")
            pb.connect("clicked", lambda *_, p=pid: self._select_profile(p))
            self._prof_btns[pid] = pb
            prof_row.pack_start(pb, True, True, 0)
        box.pack_start(prof_row, False, False, 0)

    def _select_profile(self, pid: str) -> None:
        if self.dry_run:
            self.lbl_status.set_text(f"DRY-RUN: profil {pid}")
            return
        ok, msg = set_power_profile(pid)
        self.lbl_status.set_text(msg)
        if ok:
            for k, b in self._prof_btns.items():
                ctx = b.get_style_context()
                ctx.remove_class("pk-tag-active")
                ctx.remove_class("pk-tag")
                ctx.remove_class("pk-ghost")
                ctx.add_class("pk-tag-active" if k == pid else "pk-tag")

    def _on_action(self, btn: Gtk.Button, act: dict[str, Any]) -> None:
        if act["confirm"] and self._pending_id != act["id"]:
            self._pending_id = act["id"]
            btn.set_label(f"Confirmer : {act['label']} ?")
            self.lbl_status.set_text("clique encore pour confirmer")
            return
        if self.dry_run:
            self.lbl_status.set_text(f"DRY-RUN: {' '.join(act['cmd'])}")
            return
        if act["id"] == "logout":
            self._logout_session()
            return
        if shutil.which(act["cmd"][0]) or Path(act["cmd"][0]).exists():
            subprocess.Popen(act["cmd"])
            self.close_viewer()
        else:
            self.lbl_status.set_text(f"introuvable : {act['cmd'][0]}")

    def _logout_session(self) -> None:
        # Nettoyer les daemons d'overlay avant de quitter Hyprland pour éviter les boucles/processus orphelins
        for proc_pat in ("pk-shelld", "pk-bar.py", "pk-wall.py", "native/bin/pk-wall", "hypridle", "mako"):
            subprocess.run(["pkill", "-f", proc_pat], capture_output=True)
        self.close_viewer()
        if shutil.which("hyprctl") and os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
            rc = subprocess.run(["hyprctl", "dispatch", "exit"], capture_output=True).returncode
            if rc == 0:
                return
        sid = os.environ.get("XDG_SESSION_ID", "").strip()
        if sid and shutil.which("loginctl"):
            subprocess.Popen(["loginctl", "terminate-session", sid])


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Project_K — Menu Alimentation")
    parser.add_argument("--self-test", "--check", dest="self_test", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        acts = build_power_actions(dry_run=True)
        assert len(acts) == 5
        print("POWER MENU SELF-TEST OK")
        return 0
    win = PowerMenuWindow(dry_run=args.dry_run, standalone=True)
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
