#!/usr/bin/env python3
"""
Project_K — Gestionnaire d'Archives Minimaliste (`app/pk_archive.py`).
Inspection, extraction sécurisée (anti path-traversal / zip-slip) et création d'archives
`.zip`, `.tar`, `.tar.gz`, `.tar.xz`, `.tar.bz2` dans le style Wireframe 1px.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
import tarfile
import tempfile
from typing import Any, Dict, List, Optional
import zipfile

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gtk, Pango  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.pk_viewer import BaseMinimalViewerWindow  # noqa: E402
from app.theme_engine import ThemeEngine  # noqa: E402


def _fmt_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024.0:.1f} KB"
    if n < 1024**3:
        return f"{n / (1024.0**2):.1f} MB"
    return f"{n / (1024.0**3):.2f} GB"


def _is_safe_member_path(dest_dir: Path, member_name: str) -> Path:
    base = dest_dir.resolve()
    target = (base / member_name).resolve()
    if target != base and not target.is_relative_to(base):
        raise ValueError(f"chemin d'archive dangereux refusé (path traversal): {member_name}")
    return target


def list_archive(archive_path: Path) -> List[Dict[str, Any]]:
    p = archive_path.resolve()
    if not p.exists():
        raise FileNotFoundError(f"Archive introuvable: {p}")
    entries: List[Dict[str, Any]] = []
    if zipfile.is_zipfile(p):
        with zipfile.ZipFile(p, "r") as zf:
            for info in zf.infolist():
                entries.append(
                    {
                        "name": info.filename,
                        "is_dir": info.is_dir(),
                        "size": int(info.file_size),
                        "compressed": int(info.compress_size),
                    }
                )
        return entries
    if tarfile.is_tarfile(p):
        with tarfile.open(p, "r:*") as tf:
            for m in tf.getmembers():
                entries.append(
                    {
                        "name": m.name,
                        "is_dir": m.isdir(),
                        "size": int(m.size),
                        "compressed": int(m.size),
                    }
                )
        return entries
    raise ValueError(f"Format d'archive non supporté: {p.name}")


def extract_archive(archive_path: Path, dest_dir: Path, members: Optional[List[str]] = None) -> int:
    p = archive_path.resolve()
    dest = dest_dir.resolve()
    dest.mkdir(parents=True, exist_ok=True)
    selected = set(members) if members else None
    extracted = 0

    if zipfile.is_zipfile(p):
        with zipfile.ZipFile(p, "r") as zf:
            for info in zf.infolist():
                if selected is not None and info.filename not in selected:
                    continue
                target = _is_safe_member_path(dest, info.filename)
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info, "r") as src, open(target, "wb") as out:
                        out.write(src.read())
                extracted += 1
        return extracted

    if tarfile.is_tarfile(p):
        with tarfile.open(p, "r:*") as tf:
            for m in tf.getmembers():
                if selected is not None and m.name not in selected:
                    continue
                if m.issym() or m.islnk():
                    raise ValueError(f"lien symbolique/dur refusé par sécurité dans l'archive: {m.name}")
                target = _is_safe_member_path(dest, m.name)
                if m.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                elif m.isfile():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    fobj = tf.extractfile(m)
                    if fobj is not None:
                        with fobj, open(target, "wb") as out:
                            out.write(fobj.read())
                extracted += 1
        return extracted

    raise ValueError(f"Format d'archive non supporté: {p.name}")


def create_archive(sources: List[Path], dest_archive: Path) -> Path:
    dest = dest_archive.resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    name_low = dest.name.lower()

    if name_low.endswith(".zip"):
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as zf:
            for src in sources:
                sp = src.resolve()
                if sp.is_dir():
                    for root, _dirs, files in os.walk(sp):
                        for fn in files:
                            fp = Path(root) / fn
                            zf.write(fp, fp.relative_to(sp.parent))
                elif sp.is_file():
                    zf.write(sp, sp.name)
        return dest

    mode = "w"
    if name_low.endswith((".tar.gz", ".tgz")):
        mode = "w:gz"
    elif name_low.endswith((".tar.xz", ".txz")):
        mode = "w:xz"
    elif name_low.endswith((".tar.bz2", ".tbz2")):
        mode = "w:bz2"
    elif not name_low.endswith(".tar"):
        raise ValueError(f"Extension cible non supportée: {dest.name}")

    with tarfile.open(dest, mode) as tf:
        for src in sources:
            sp = src.resolve()
            if sp.exists():
                tf.add(sp, arcname=sp.name)
    return dest


class ArchiveWindow(BaseMinimalViewerWindow):
    def __init__(
        self,
        archive_path: Optional[Path] = None,
        theme_engine: Optional[ThemeEngine] = None,
        standalone: bool = True,
    ) -> None:
        self.archive_path: Optional[Path] = archive_path.resolve() if archive_path else None
        super().__init__(
            self.archive_path or Path("archive"),
            "archive",
            theme_engine=theme_engine,
            standalone=standalone,
            width=820,
            height=560,
        )
        self.lbl_title.set_text(
            f"Archives · {self.archive_path.name}" if self.archive_path else "Archives"
        )
        self.set_title("Archives")
        self._entries: List[Dict[str, Any]] = []

        self._build_controls()
        self._build_ui()
        if self.archive_path and self.archive_path.exists():
            self.load_archive(self.archive_path)

    def _on_base_key_press(self, _widget: Gtk.Widget, event: Gdk.EventKey) -> bool:
        keyname = Gdk.keyval_name(event.keyval) or ""
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        if keyname == "F11":
            self.toggle_fullscreen()
            return True
        if ctrl and keyname in ("q", "Q"):
            self.close_viewer()
            return True
        return False

    def _build_controls(self) -> None:
        btn_open = Gtk.Button(label="ouvrir")
        btn_open.get_style_context().add_class("pk-tag")
        btn_open.connect("clicked", lambda *_: self._prompt_open())
        self.controls_box.pack_start(btn_open, False, False, 0)

        btn_create = Gtk.Button(label="+ créer")
        btn_create.get_style_context().add_class("pk-tag")
        btn_create.connect("clicked", lambda *_: self._prompt_create())
        self.controls_box.pack_start(btn_create, False, False, 0)

        self.btn_extract = Gtk.Button(label="extraire tout")
        self.btn_extract.get_style_context().add_class("pk-tag-active")
        self.btn_extract.set_sensitive(False)
        self.btn_extract.connect("clicked", lambda *_: self._prompt_extract())
        self.controls_box.pack_start(self.btn_extract, False, False, 0)

    def _build_ui(self) -> None:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        root.set_border_width(10)
        self.body_box.pack_start(root, True, True, 0)

        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.entry_filter = Gtk.Entry()
        self.entry_filter.set_width_chars(12)
        self.entry_filter.set_placeholder_text("filtrer le contenu de l'archive...")
        self.entry_filter.get_style_context().add_class("pk-minimal-entry")
        self.entry_filter.connect("changed", lambda *_: self._render_entries())
        bar.pack_start(self.entry_filter, True, True, 0)

        self.lbl_summary = Gtk.Label(label="aucune archive ouverte", xalign=1)
        self.lbl_summary.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_summary.get_style_context().add_class("pk-muted")
        bar.pack_end(self.lbl_summary, False, False, 0)
        root.pack_start(bar, False, False, 0)

        self.store = Gtk.ListStore(str, str, str, str)
        self.tree = Gtk.TreeView(model=self.store)
        for title, col_i, min_w, xalign in [
            ("TYPE", 0, 56, 0.5),
            ("CHEMIN DANS L'ARCHIVE", 1, 240, 0.0),
            ("TAILLE", 2, 90, 1.0),
            ("COMPRESSÉ", 3, 95, 1.0),
        ]:
            r = Gtk.CellRendererText(xalign=xalign)
            r.set_property("ellipsize", Pango.EllipsizeMode.END)
            col = Gtk.TreeViewColumn(title, r, text=col_i)
            col.set_min_width(min_w)
            col.set_expand(col_i == 1)
            self.tree.append_column(col)

        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sc.get_style_context().add_class("pk-settings-section")
        sc.add(self.tree)
        root.pack_start(sc, True, True, 0)

    def load_archive(self, path: Path) -> None:
        try:
            self._entries = list_archive(path)
            self.archive_path = path.resolve()
            self.lbl_title.set_text(f"Archives · {self.archive_path.name}")
            self.btn_extract.set_sensitive(True)
            tot_raw = sum(e["size"] for e in self._entries if not e["is_dir"])
            tot_cmp = sum(e["compressed"] for e in self._entries if not e["is_dir"])
            ratio = f" ({int(round((1 - tot_cmp / tot_raw) * 100))}% gagné)" if tot_raw > 0 and tot_cmp < tot_raw else ""
            self.lbl_summary.set_text(f"{len(self._entries)} éléments  •  {_fmt_size(tot_raw)}{ratio}")
            self.lbl_footer.set_text(str(self.archive_path))
            self._render_entries()
        except Exception as exc:
            self.lbl_footer.set_text(f"erreur ouverture : {exc}")

    def _render_entries(self) -> None:
        self.store.clear()
        q = self.entry_filter.get_text().strip().lower()
        for e in self._entries:
            if q and q not in e["name"].lower():
                continue
            self.store.append(
                [
                    "DIR" if e["is_dir"] else "FILE",
                    e["name"],
                    "—" if e["is_dir"] else _fmt_size(e["size"]),
                    "—" if e["is_dir"] else _fmt_size(e["compressed"]),
                ]
            )

    def _prompt_open(self) -> None:
        dlg = Gtk.FileChooserDialog(
            title="Ouvrir une archive",
            parent=self,
            action=Gtk.FileChooserAction.OPEN,
        )
        dlg.add_buttons("annuler", Gtk.ResponseType.CANCEL, "ouvrir", Gtk.ResponseType.OK)
        if dlg.run() == Gtk.ResponseType.OK:
            fn = dlg.get_filename()
            if fn:
                self.load_archive(Path(fn))
        dlg.destroy()

    def _prompt_extract(self) -> None:
        if not self.archive_path:
            return
        dlg = Gtk.FileChooserDialog(
            title="Dossier de destination pour l'extraction",
            parent=self,
            action=Gtk.FileChooserAction.SELECT_FOLDER,
        )
        dlg.set_current_folder(str(self.archive_path.parent))
        dlg.add_buttons("annuler", Gtk.ResponseType.CANCEL, "extraire ici", Gtk.ResponseType.OK)
        if dlg.run() == Gtk.ResponseType.OK:
            folder = dlg.get_filename()
            if folder:
                try:
                    n = extract_archive(self.archive_path, Path(folder))
                    self.lbl_footer.set_text(f"extrait : {n} élément(s) → {folder}")
                except Exception as exc:
                    self.lbl_footer.set_text(f"erreur extraction : {exc}")
        dlg.destroy()

    def _prompt_create(self) -> None:
        dlg = Gtk.FileChooserDialog(
            title="Choisir les fichiers à archiver",
            parent=self,
            action=Gtk.FileChooserAction.OPEN,
        )
        dlg.set_select_multiple(True)
        dlg.add_buttons("annuler", Gtk.ResponseType.CANCEL, "suivant", Gtk.ResponseType.OK)
        sources: List[Path] = []
        if dlg.run() == Gtk.ResponseType.OK:
            sources = [Path(f) for f in dlg.get_filenames()]
        dlg.destroy()
        if not sources:
            return

        save_dlg = Gtk.FileChooserDialog(
            title="Enregistrer l'archive (.zip, .tar.gz, .tar.xz)",
            parent=self,
            action=Gtk.FileChooserAction.SAVE,
        )
        save_dlg.set_current_name("archive.zip")
        save_dlg.set_current_folder(str(sources[0].parent))
        save_dlg.add_buttons("annuler", Gtk.ResponseType.CANCEL, "créer", Gtk.ResponseType.OK)
        if save_dlg.run() == Gtk.ResponseType.OK:
            dest = save_dlg.get_filename()
            if dest:
                try:
                    out = create_archive(sources, Path(dest))
                    self.load_archive(out)
                    self.lbl_footer.set_text(f"archive créée : {out}")
                except Exception as exc:
                    self.lbl_footer.set_text(f"erreur création : {exc}")
        save_dlg.destroy()


def run_self_test() -> int:
    with tempfile.TemporaryDirectory(prefix="pk_arch_st_") as td:
        tdir = Path(td)
        src = tdir / "hello.txt"
        src.write_text("project_k archive test\n", encoding="utf-8")
        zp = create_archive([src], tdir / "test.zip")
        listed = list_archive(zp)
        assert len(listed) == 1 and listed[0]["name"] == "hello.txt"
        out_dir = tdir / "out"
        n = extract_archive(zp, out_dir)
        assert n == 1 and (out_dir / "hello.txt").read_text(encoding="utf-8") == "project_k archive test\n"

        # Vérifie le blocage zip-slip (path traversal)
        bad_zip = tdir / "evil.zip"
        with zipfile.ZipFile(bad_zip, "w") as zf:
            zf.writestr("../../evil.txt", "nope")
        blocked = False
        try:
            extract_archive(bad_zip, out_dir)
        except ValueError:
            blocked = True
        assert blocked, "zip-slip must be blocked"
    print("ARCHIVE SELF-TEST OK")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Project_K — Gestionnaire d'archives")
    parser.add_argument("path", nargs="?", default=None, help="Archive à ouvrir")
    parser.add_argument("--check", "--self-test", dest="self_test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return run_self_test()
    p = Path(os.path.expanduser(args.path)) if args.path else None
    win = ArchiveWindow(archive_path=p, standalone=True)
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
