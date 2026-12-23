#!/usr/bin/env python3
"""
Project_K — Notes & Tâches Markdown Minimaliste (`app/pk_notes.py`).
Bloc-notes local `.md` ultra-rapide avec recherche instantanée, checklists interactives
(`- [ ]` / `- [x]`), sauvegarde automatique et thème Project_K synchronisé.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Any, Dict, List, Optional, Tuple

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.pk_viewer import BaseMinimalViewerWindow  # noqa: E402
from app.theme_engine import ThemeEngine  # noqa: E402

_TASK_RE = re.compile(r"^(\s*-\s*\[)([ xX])(\]\s*)(.*)$")


def default_notes_dir() -> Path:
    env_dir = os.environ.get("PROJECT_K_NOTES_DIR", "").strip()
    if env_dir:
        return Path(os.path.expanduser(env_dir)).resolve()
    return (Path.home() / "Project_K_Data" / "Notes").resolve()


def sanitize_note_filename(title: str) -> str:
    clean = re.sub(r"[^\w\s.-]+", "", (title or "").strip(), flags=re.UNICODE).strip()
    clean = re.sub(r"\s+", "_", clean)
    if not clean:
        clean = f"note_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    if not clean.lower().endswith(".md"):
        clean += ".md"
    return clean


def count_tasks(text: str) -> Tuple[int, int]:
    done = 0
    total = 0
    for line in text.splitlines():
        m = _TASK_RE.match(line)
        if m:
            total += 1
            if m.group(2).lower() == "x":
                done += 1
    return done, total


def toggle_task_line(text: str, line_index: int) -> str:
    lines = text.splitlines()
    if 0 <= line_index < len(lines):
        m = _TASK_RE.match(lines[line_index])
        if m:
            new_mark = " " if m.group(2).lower() == "x" else "x"
            lines[line_index] = f"{m.group(1)}{new_mark}{m.group(3)}{m.group(4)}"
    suffix = "\n" if text.endswith("\n") else ""
    return "\n".join(lines) + suffix


class NotesStore:
    """Persistance simple en fichiers Markdown dans un dossier local."""

    def __init__(self, notes_dir: Optional[Path] = None) -> None:
        self.notes_dir = (notes_dir or default_notes_dir()).resolve()
        self.notes_dir.mkdir(parents=True, exist_ok=True)

    def list_notes(self, query: str = "") -> List[Dict[str, Any]]:
        q = (query or "").strip().lower()
        out: List[Dict[str, Any]] = []
        for p in sorted(self.notes_dir.glob("*.md"), key=lambda x: x.stat().st_mtime, reverse=True):
            try:
                content = p.read_text(encoding="utf-8", errors="replace")
                mtime = p.stat().st_mtime
            except OSError:
                continue
            title = p.stem.replace("_", " ")
            first_line = next((ln.lstrip("# ").strip() for ln in content.splitlines() if ln.strip()), "")
            if first_line and len(first_line) <= 60:
                title = first_line
            if q and q not in title.lower() and q not in content.lower() and q not in p.name.lower():
                continue
            done, total = count_tasks(content)
            out.append(
                {
                    "path": p,
                    "name": p.name,
                    "title": title,
                    "content": content,
                    "mtime": mtime,
                    "tasks_done": done,
                    "tasks_total": total,
                }
            )
        return out

    def create_note(self, title: str, initial_content: str = "") -> Path:
        fname = sanitize_note_filename(title)
        dest = self.notes_dir / fname
        idx = 1
        while dest.exists():
            dest = self.notes_dir / f"{Path(fname).stem}_{idx}.md"
            idx += 1
        body = initial_content if initial_content else f"# {title.strip() or 'Nouvelle note'}\n\n"
        dest.write_text(body, encoding="utf-8")
        return dest

    def save_note(self, path: Path, content: str) -> None:
        path.write_text(content, encoding="utf-8")

    def delete_note(self, path: Path) -> None:
        if path.exists():
            path.unlink()


class NotesWindow(BaseMinimalViewerWindow):
    def __init__(
        self,
        notes_dir: Optional[Path] = None,
        theme_engine: Optional[ThemeEngine] = None,
        standalone: bool = True,
    ) -> None:
        self.store = NotesStore(notes_dir)
        super().__init__(
            self.store.notes_dir,
            "notes",
            theme_engine=theme_engine,
            standalone=standalone,
            width=900,
            height=600,
        )
        self.lbl_title.set_text("Notes")
        self.set_title("Notes")
        self.current_note: Optional[Path] = None
        self._suppress_buf = False
        self._autosave_id = 0
        self._checklist_mode = False

        self._build_controls()
        self._build_ui()
        self.connect("key-press-event", self._on_notes_key)
        self.connect("destroy", self._on_notes_destroy)

        notes = self.store.list_notes()
        if not notes:
            welcome = self.store.create_note(
                "Bienvenue",
                "# Bienvenue dans Project_K Notes\n\n"
                "- [x] Interface 1px Monochrome Wireframe\n"
                "- [ ] Ajouter tes notes & tâches ici\n"
                "- [ ] Basculer en vue checklist pour cocher rapidement\n",
            )
            self.current_note = welcome
        else:
            self.current_note = notes[0]["path"]
        self.refresh_list()
        if self.current_note:
            self.load_note(self.current_note)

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
        btn_new = Gtk.Button(label="+ note")
        btn_new.get_style_context().add_class("pk-tag-active")
        btn_new.set_tooltip_text("Nouvelle note (Ctrl+N)")
        btn_new.connect("clicked", lambda *_: self.create_new_note())
        self.controls_box.pack_start(btn_new, False, False, 0)

        self.btn_mode = Gtk.Button(label="checklist")
        self.btn_mode.get_style_context().add_class("pk-tag")
        self.btn_mode.set_tooltip_text("Basculer Éditeur / Checklist interactive")
        self.btn_mode.connect("clicked", lambda *_: self.toggle_checklist_mode())
        self.controls_box.pack_start(self.btn_mode, False, False, 0)

    def _build_ui(self) -> None:
        self.paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        self.paned.set_position(235)
        self.body_box.pack_start(self.paned, True, True, 0)

        # Sidebar gauche : recherche + liste des notes
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        left.get_style_context().add_class("pk-sidebar")
        left.set_size_request(150, -1)

        self.entry_search = Gtk.Entry()
        self.entry_search.set_width_chars(10)
        self.entry_search.set_placeholder_text("chercher note... (Ctrl+F)")
        self.entry_search.get_style_context().add_class("pk-minimal-entry")
        self.entry_search.connect("changed", lambda *_: self.refresh_list())
        left.pack_start(self.entry_search, False, False, 0)

        sc_list = Gtk.ScrolledWindow()
        sc_list.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.notes_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        sc_list.add(self.notes_list_box)
        left.pack_start(sc_list, True, True, 0)
        self.paned.pack1(left, False, True)

        # Zone droite : barre d'actions + éditeur / checklist
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        right.set_margin_start(8)
        right.set_margin_top(4)
        right.set_margin_bottom(4)

        action_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.lbl_note_file = Gtk.Label(label="", xalign=0)
        self.lbl_note_file.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_note_file.set_max_width_chars(30)
        self.lbl_note_file.get_style_context().add_class("pk-accent")
        action_row.pack_start(self.lbl_note_file, True, True, 0)

        btn_task = Gtk.Button(label="+ [ ] tâche")
        btn_task.get_style_context().add_class("pk-tag")
        btn_task.set_tooltip_text("Insérer une tâche (Ctrl+Shift+T)")
        btn_task.connect("clicked", lambda *_: self.insert_task())
        action_row.pack_start(btn_task, False, False, 0)

        btn_save = Gtk.Button(label="sauver")
        btn_save.get_style_context().add_class("pk-tag")
        btn_save.set_tooltip_text("Sauvegarder (Ctrl+S)")
        btn_save.connect("clicked", lambda *_: self.save_current())
        action_row.pack_start(btn_save, False, False, 0)

        btn_del = Gtk.Button(label="suppr")
        btn_del.get_style_context().add_class("pk-tag-danger")
        btn_del.set_tooltip_text("Supprimer la note active")
        btn_del.connect("clicked", lambda *_: self.delete_current())
        action_row.pack_end(btn_del, False, False, 0)
        right.pack_start(action_row, False, False, 0)

        self.view_stack = Gtk.Stack()
        self.view_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.view_stack.set_transition_duration(100)

        # Page éditeur Markdown
        sc_ed = Gtk.ScrolledWindow()
        sc_ed.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self.text_view = Gtk.TextView()
        self.text_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.text_view.set_left_margin(8)
        self.text_view.set_right_margin(8)
        self.text_view.set_top_margin(8)
        self.text_view.set_bottom_margin(8)
        self.text_buf = self.text_view.get_buffer()
        self.text_buf.connect("changed", self._on_buf_changed)
        sc_ed.add(self.text_view)
        self.view_stack.add_named(sc_ed, "editor")

        # Page checklist interactive
        sc_chk = Gtk.ScrolledWindow()
        sc_chk.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.checklist_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.checklist_box.set_border_width(8)
        sc_chk.add(self.checklist_box)
        self.view_stack.add_named(sc_chk, "checklist")

        right.pack_start(self.view_stack, True, True, 0)
        self.paned.pack2(right, True, True)

    def refresh_list(self) -> None:
        for ch in self.notes_list_box.get_children():
            self.notes_list_box.remove(ch)
        q = self.entry_search.get_text().strip()
        notes = self.store.list_notes(query=q)
        if not notes:
            lbl = Gtk.Label(label="aucune note", xalign=0)
            lbl.get_style_context().add_class("pk-muted")
            self.notes_list_box.pack_start(lbl, False, False, 6)
        else:
            for rec in notes:
                is_cur = self.current_note is not None and rec["path"] == self.current_note
                badge = f" [{rec['tasks_done']}/{rec['tasks_total']}]" if rec["tasks_total"] > 0 else ""
                btn = Gtk.Button()
                btn.set_relief(Gtk.ReliefStyle.NONE)
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
                lbl_t = Gtk.Label(label=rec["title"], xalign=0)
                lbl_t.set_ellipsize(Pango.EllipsizeMode.END)
                lbl_t.set_max_width_chars(1)
                lbl_t.set_hexpand(True)
                row.pack_start(lbl_t, True, True, 0)
                if badge:
                    lbl_b = Gtk.Label(label=badge.strip())
                    lbl_b.get_style_context().add_class("pk-muted")
                    row.pack_end(lbl_b, False, False, 0)
                btn.add(row)
                btn.get_style_context().add_class("pk-ghost-active" if is_cur else "pk-ghost")
                btn.set_tooltip_text(rec["name"])
                btn.connect("clicked", lambda *_, p=rec["path"]: self.load_note(p))
                self.notes_list_box.pack_start(btn, False, False, 0)
        self.notes_list_box.show_all()
        self.lbl_status.set_text(f"{len(notes)} note(s)")

    def load_note(self, path: Path) -> None:
        if self.current_note and self.current_note != path:
            self.save_current()
        self.current_note = path
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            content = ""
        self._suppress_buf = True
        try:
            self.text_buf.set_text(content)
        finally:
            self._suppress_buf = False
        self.lbl_note_file.set_text(path.name)
        done, total = count_tasks(content)
        extra = f"  •  tâches {done}/{total}" if total else ""
        self.lbl_footer.set_text(f"{path}{extra}")
        self._rebuild_checklist()
        self.refresh_list()

    def _get_text(self) -> str:
        s, e = self.text_buf.get_bounds()
        return self.text_buf.get_text(s, e, True)

    def _on_buf_changed(self, *_args: Any) -> None:
        if self._suppress_buf or self.current_note is None:
            return
        if self._autosave_id:
            GLib.source_remove(self._autosave_id)
        self._autosave_id = GLib.timeout_add(600, self._autosave_cb)

    def _autosave_cb(self) -> bool:
        self._autosave_id = 0
        self.save_current()
        return False

    def save_current(self) -> None:
        if self.current_note is None:
            return
        text = self._get_text()
        try:
            self.store.save_note(self.current_note, text)
            done, total = count_tasks(text)
            extra = f"  •  tâches {done}/{total}" if total else ""
            self.lbl_footer.set_text(f"sauvegardé : {self.current_note.name}{extra}")
            self.refresh_list()
        except OSError as exc:
            self.lbl_footer.set_text(f"erreur sauvegarde : {exc}")

    def create_new_note(self, title: Optional[str] = None) -> Path:
        self.save_current()
        t = title or f"Note {datetime.now().strftime('%d-%m %H:%M')}"
        p = self.store.create_note(t)
        self.load_note(p)
        if not self._checklist_mode:
            self.text_view.grab_focus()
        return p

    def insert_task(self) -> None:
        if self.current_note is None:
            self.create_new_note()
        text = self._get_text()
        prefix = "" if (not text or text.endswith("\n")) else "\n"
        self.text_buf.insert(self.text_buf.get_end_iter(), f"{prefix}- [ ] ")
        self.save_current()
        if self._checklist_mode:
            self._rebuild_checklist()
        else:
            self.text_view.grab_focus()

    def delete_current(self) -> None:
        if self.current_note is None:
            return
        target = self.current_note
        self.current_note = None
        self.store.delete_note(target)
        notes = self.store.list_notes()
        if notes:
            self.load_note(notes[0]["path"])
        else:
            self._suppress_buf = True
            try:
                self.text_buf.set_text("")
            finally:
                self._suppress_buf = False
            self.lbl_note_file.set_text("")
            self.refresh_list()

    def toggle_checklist_mode(self) -> None:
        self._checklist_mode = not self._checklist_mode
        if self._checklist_mode:
            self._rebuild_checklist()
            self.view_stack.set_visible_child_name("checklist")
            self.btn_mode.set_label("éditeur")
        else:
            self.view_stack.set_visible_child_name("editor")
            self.btn_mode.set_label("checklist")

    def _rebuild_checklist(self) -> None:
        for ch in self.checklist_box.get_children():
            self.checklist_box.remove(ch)
        text = self._get_text()
        tasks_found = 0
        for idx, line in enumerate(text.splitlines()):
            m = _TASK_RE.match(line)
            if not m:
                continue
            tasks_found += 1
            is_done = m.group(2).lower() == "x"
            label_txt = m.group(4).strip() or "(tâche vide)"
            cb = Gtk.CheckButton(label=label_txt)
            cb.set_active(is_done)
            cb.connect("toggled", self._on_task_toggled, idx)
            self.checklist_box.pack_start(cb, False, False, 0)
        if tasks_found == 0:
            lbl = Gtk.Label(label="Aucune tâche (- [ ] ...) dans cette note.\nClique sur « + [ ] tâche » pour en ajouter.", xalign=0)
            lbl.get_style_context().add_class("pk-muted")
            self.checklist_box.pack_start(lbl, False, False, 8)
        self.checklist_box.show_all()

    def _on_task_toggled(self, _cb: Gtk.CheckButton, line_idx: int) -> None:
        if self._suppress_buf:
            return
        new_text = toggle_task_line(self._get_text(), line_idx)
        self._suppress_buf = True
        try:
            self.text_buf.set_text(new_text)
        finally:
            self._suppress_buf = False
        self.save_current()

    def _on_notes_key(self, _w: Gtk.Widget, ev: Gdk.EventKey) -> bool:
        ctrl = bool(ev.state & Gdk.ModifierType.CONTROL_MASK)
        shift = bool(ev.state & Gdk.ModifierType.SHIFT_MASK)
        kn = Gdk.keyval_name(ev.keyval) or ""
        if ctrl and kn in ("s", "S"):
            self.save_current()
            return True
        if ctrl and kn in ("n", "N"):
            self.create_new_note()
            return True
        if ctrl and kn in ("f", "F"):
            self.entry_search.grab_focus()
            return True
        if ctrl and shift and kn in ("t", "T"):
            self.insert_task()
            return True
        return False

    def _on_notes_destroy(self, *_args: Any) -> None:
        if self._autosave_id:
            GLib.source_remove(self._autosave_id)
            self._autosave_id = 0
        self.save_current()


def run_self_test() -> int:
    with tempfile.TemporaryDirectory(prefix="pk_notes_st_") as td:
        st = NotesStore(Path(td))
        p = st.create_note("Test", "# Test\n- [ ] A\n- [x] B\n")
        assert count_tasks(p.read_text(encoding="utf-8")) == (1, 2)
        toggled = toggle_task_line(p.read_text(encoding="utf-8"), 1)
        assert count_tasks(toggled) == (2, 2)
        st.save_note(p, toggled)
        assert len(st.list_notes("Test")) == 1
    print("NOTES SELF-TEST OK")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Project_K — Notes & Tâches Markdown")
    parser.add_argument("--check", "--self-test", dest="self_test", action="store_true")
    parser.add_argument("--dir", type=str, default=None, help="Dossier de notes")
    args = parser.parse_args(argv)
    if args.self_test:
        return run_self_test()
    ndir = Path(os.path.expanduser(args.dir)) if args.dir else None
    win = NotesWindow(notes_dir=ndir, standalone=True)
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
