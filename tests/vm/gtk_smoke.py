#!/usr/bin/env python3
"""Smoke test GTK sous un vrai compositeur Wayland (ou X11/Xvfb) — reproduit les crashs de surface.

Ouvre VaultWindow, l'explorateur ProjectKFilePickerDialog (show_all + run modal fermé par timer),
simule la saisie dans le filtre (debounce), navigue, puis détruit tout. Mesure aussi les temps de
construction. Code de sortie 0 si le processus survit et que les budgets de temps sont respectés.
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import gi  # noqa: E402

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk  # noqa: E402

from app.pk_vault import ProjectKFilePickerDialog, VaultWindow  # noqa: E402

BUDGET_WINDOW_S = float(os.environ.get("PK_BUDGET_WINDOW_S", "1.5"))
BUDGET_PICKER_S = float(os.environ.get("PK_BUDGET_PICKER_S", "1.0"))


def pump(ms: int) -> None:
    end = time.monotonic() + ms / 1000.0
    ctx = GLib.MainContext.default()
    while time.monotonic() < end:
        while ctx.pending():
            ctx.iteration(False)
        time.sleep(0.005)


def main() -> int:
    backend = os.environ.get("GDK_BACKEND") or ("wayland" if os.environ.get("WAYLAND_DISPLAY") else "x11")
    print(f"backend={backend} WAYLAND_DISPLAY={os.environ.get('WAYLAND_DISPLAY')} DISPLAY={os.environ.get('DISPLAY')}")
    failures = []

    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        (tdp / "passwords.kdbx").write_bytes(b"x")
        (tdp / "key").write_bytes(b"k")
        sub = tdp / "sub"
        sub.mkdir()
        (sub / "deep.kdbx").write_bytes(b"x")

        t = time.perf_counter()
        win = VaultWindow(tdp / "passwords.kdbx", tdp / "key")
        win.show_all()
        pump(300)
        dt = time.perf_counter() - t
        print(f"VaultWindow affichée en {dt:.2f}s (budget {BUDGET_WINDOW_S}s)")
        if dt > BUDGET_WINDOW_S:
            failures.append("VaultWindow trop lente")

        # Explorateur modal : show_all + run, fermé automatiquement
        t = time.perf_counter()
        dlg = ProjectKFilePickerDialog(
            parent_window=win, title="smoke", start_dir=tdp, file_patterns=[".kdbx"], filter_label="kdbx"
        )
        dt = time.perf_counter() - t
        print(f"ProjectKFilePickerDialog construit en {dt:.2f}s (budget {BUDGET_PICKER_S}s)")
        if dt > BUDGET_PICKER_S:
            failures.append("sélecteur trop lent")
        dlg.show_all()

        def drive() -> bool:
            for chunk in ("d", "de", "dee", "deep"):
                dlg.entry_search.set_text(chunk)
            GLib.timeout_add(250, finish)
            return False

        def finish() -> bool:
            labels = []
            for ch in dlg.files_list_box.get_children():
                if isinstance(ch, Gtk.Box):
                    labels += [b.get_label().strip() for b in ch.get_children() if isinstance(b, Gtk.Button)]
            if not any("deep.kdbx" in lb for lb in labels):
                failures.append(f"recherche récursive: deep.kdbx absent ({labels})")
            dlg.response(Gtk.ResponseType.CANCEL)
            return False

        GLib.timeout_add(100, drive)
        resp = dlg.run()
        dlg.destroy()
        print(f"dialogue modal fermé proprement (réponse={resp})")

        # Frappes rapides sans dialogue (tempête d'événements)
        for i in range(50):
            win.queue_draw()
            pump(2)
        win.destroy()
        pump(100)

    if failures:
        print("ÉCHEC:", "; ".join(failures))
        return 1
    print("SMOKE GTK OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
