#!/usr/bin/env python3
"""
Project_K — Historique du Presse-papier Minimaliste (`overlay-os/clipboard/pk-clip.py`).
Utilise `cliphist` si disponible (ou `wl-paste` en repli) dans le style wireframe 1px.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import List, Optional, Tuple

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gtk, Pango  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.pk_viewer import BaseMinimalViewerWindow  # noqa: E402
from app.theme_engine import ThemeEngine  # noqa: E402


def list_clipboard_entries(limit: int = 40) -> List[Tuple[str, str]]:
    """Retourne une liste de (id, aperçu) depuis cliphist ou wl-paste."""
    if shutil.which("cliphist"):
        try:
            proc = subprocess.run(["cliphist", "list"], capture_output=True, text=True, timeout=2.0)
            if proc.returncode == 0:
                items: List[Tuple[str, str]] = []
                for line in proc.stdout.splitlines()[:limit]:
                    if "\t" in line:
                        cid, preview = line.split("\t", 1)
                        items.append((cid.strip(), preview.strip()))
                    elif line.strip():
                        items.append((line.strip(), line.strip()))
                return items
        except Exception:
            pass
    if shutil.which("wl-paste"):
        try:
            proc = subprocess.run(["wl-paste", "--no-newline"], capture_output=True, text=True, timeout=1.5)
            if proc.returncode == 0 and proc.stdout.strip():
                return [("current", proc.stdout.strip().replace("\n", " ")[:120])]
        except Exception:
            pass
    return []


def copy_clipboard_entry(entry_id: str, preview: str) -> bool:
    if shutil.which("cliphist") and shutil.which("wl-copy") and entry_id != "current":
        try:
            p1 = subprocess.run(["cliphist", "decode", entry_id], capture_output=True, timeout=2.0)
            if p1.returncode == 0:
                p2 = subprocess.run(["wl-copy"], input=p1.stdout, timeout=2.0)
                return p2.returncode == 0
        except Exception:
            pass
    if shutil.which("wl-copy"):
        try:
            p = subprocess.run(["wl-copy"], input=preview.encode("utf-8"), timeout=2.0)
            return p.returncode == 0
        except Exception:
            pass
    return False


class ClipboardWindow(BaseMinimalViewerWindow):
    def __init__(self, theme_engine: Optional[ThemeEngine] = None, standalone: bool = False) -> None:
        super().__init__(
            Path("clipboard"),
            "clipboard",
            theme_engine=theme_engine,
            standalone=standalone,
            width=540,
            height=460,
        )
        self.lbl_title.set_text("Presse-papier")
        self.set_title("Presse-papier")
        self.entries: List[Tuple[str, str]] = list_clipboard_entries()

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        root.set_margin_start(8)
        root.set_margin_end(8)
        root.set_margin_top(6)
        root.set_margin_bottom(6)
        self.body_box.pack_start(root, True, True, 0)

        self.search_entry = Gtk.Entry()
        self.search_entry.set_placeholder_text("filtrer l'historique du presse-papier...")
        self.search_entry.get_style_context().add_class("pk-minimal-entry")
        self.search_entry.connect("changed", lambda *_: self._populate())
        root.pack_start(self.search_entry, False, False, 0)

        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        sc.add(self.list_box)
        root.pack_start(sc, True, True, 0)

        self._populate()
        self.connect(
            "key-press-event",
            lambda _w, ev: self.close_viewer() if Gdk.keyval_name(ev.keyval) == "Escape" else False,
        )

    def _populate(self) -> None:
        for ch in self.list_box.get_children():
            self.list_box.remove(ch)
        q = self.search_entry.get_text().strip().lower()
        filtered = [(cid, prev) for cid, prev in self.entries if not q or q in prev.lower()]
        if not filtered:
            lbl = Gtk.Label(label="Aucune entrée dans le presse-papier.", xalign=0)
            lbl.get_style_context().add_class("pk-muted")
            self.list_box.pack_start(lbl, False, False, 4)
        else:
            for cid, prev in filtered:
                b = Gtk.Button(label=prev[:72])
                b.get_style_context().add_class("pk-tag")
                for c in b.get_children():
                    if isinstance(c, Gtk.Label):
                        c.set_xalign(0.0)
                        c.set_ellipsize(Pango.EllipsizeMode.END)
                b.connect("clicked", lambda *_, i=cid, p=prev: self._pick(i, p))
                self.list_box.pack_start(b, False, False, 0)
        self.list_box.show_all()

    def _pick(self, entry_id: str, preview: str) -> None:
        ok = copy_clipboard_entry(entry_id, preview)
        self.lbl_status.set_text("copié" if ok else "wl-copy absent")
        if ok:
            self.close_viewer()


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Project_K — Historique Presse-Papier")
    parser.add_argument("--self-test", action="store_true", help="Auto-test sans fenêtre")
    args = parser.parse_args(argv)
    if args.self_test:
        items = list_clipboard_entries(limit=5)
        assert isinstance(items, list)
        print(f"CLIPBOARD SELF-TEST OK ({len(items)} entries)")
        return 0
    win = ClipboardWindow(standalone=True)
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
