#!/usr/bin/env python3
"""
Project_K — Tableau Kanban & Gestion de Projets Minimaliste (`app/pk_kanban.py`).
3 colonnes (`À FAIRE` / `EN COURS` / `TERMINÉ`), multi-tableaux, priorités (`HIGH`/`MED`/`LOW`),
tags, recherche instantanée et persistance JSON locale dans le style Wireframe 1px.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import uuid
from typing import Any, Dict, List, Optional, Tuple

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gtk, Pango  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.pk_viewer import BaseMinimalViewerWindow  # noqa: E402
from app.theme_engine import ThemeEngine  # noqa: E402

COLUMNS: List[Tuple[str, str]] = [
    ("todo", "À FAIRE"),
    ("doing", "EN COURS"),
    ("done", "TERMINÉ"),
]

PRIORITIES: List[str] = ["LOW", "MED", "HIGH"]


def default_kanban_path() -> Path:
    env_p = os.environ.get("PROJECT_K_KANBAN_PATH", "").strip()
    if env_p:
        return Path(os.path.expanduser(env_p)).resolve()
    return (Path.home() / "Project_K_Data" / "kanban.json").resolve()


class KanbanStore:
    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = (path or default_kanban_path()).resolve()
        self.data: Dict[str, Any] = self._load()

    def _default_data(self) -> Dict[str, Any]:
        return {
            "active_board": "Principal",
            "boards": {
                "Principal": [
                    {"id": "k1", "title": "Tester la suite Project_K", "col": "doing", "priority": "HIGH", "tag": "os"},
                    {"id": "k2", "title": "Configurer le pont Vault dans Zen", "col": "todo", "priority": "MED", "tag": "sécurité"},
                    {"id": "k3", "title": "Refonte UI gestionnaire de fichiers", "col": "done", "priority": "LOW", "tag": "ui"},
                ]
            },
        }

    def _load(self) -> Dict[str, Any]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("boards"), dict) and raw["boards"]:
                return raw
        except Exception:
            pass
        return self._default_data()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    def list_boards(self) -> List[str]:
        return list(self.data["boards"].keys())

    def get_active_board(self) -> str:
        ab = str(self.data.get("active_board") or "")
        if ab in self.data["boards"]:
            return ab
        first = next(iter(self.data["boards"].keys()))
        self.data["active_board"] = first
        return first

    def set_active_board(self, name: str) -> None:
        if name in self.data["boards"]:
            self.data["active_board"] = name
            self.save()

    def create_board(self, name: str) -> str:
        clean = name.strip()
        if not clean:
            raise ValueError("nom de tableau vide")
        if clean not in self.data["boards"]:
            self.data["boards"][clean] = []
        self.data["active_board"] = clean
        self.save()
        return clean

    def get_cards(self, board: Optional[str] = None) -> List[Dict[str, str]]:
        b = board or self.get_active_board()
        return list(self.data["boards"].get(b, []))

    def add_card(self, title: str, col: str = "todo", priority: str = "MED", tag: str = "") -> Dict[str, str]:
        clean = title.strip()
        if not clean:
            raise ValueError("titre vide")
        card = {
            "id": uuid.uuid4().hex[:8],
            "title": clean,
            "col": col if col in ("todo", "doing", "done") else "todo",
            "priority": priority if priority in PRIORITIES else "MED",
            "tag": tag.strip().lstrip("#"),
        }
        b = self.get_active_board()
        self.data["boards"].setdefault(b, []).insert(0, card)
        self.save()
        return card

    def move_card(self, card_id: str, delta: int) -> bool:
        order = [c[0] for c in COLUMNS]
        b = self.get_active_board()
        for card in self.data["boards"].get(b, []):
            if card.get("id") == card_id:
                try:
                    idx = order.index(card.get("col", "todo"))
                except ValueError:
                    idx = 0
                new_idx = max(0, min(len(order) - 1, idx + delta))
                card["col"] = order[new_idx]
                self.save()
                return True
        return False

    def cycle_priority(self, card_id: str) -> None:
        b = self.get_active_board()
        for card in self.data["boards"].get(b, []):
            if card.get("id") == card_id:
                cur = card.get("priority", "MED")
                idx = PRIORITIES.index(cur) if cur in PRIORITIES else 1
                card["priority"] = PRIORITIES[(idx + 1) % len(PRIORITIES)]
                self.save()
                return

    def delete_card(self, card_id: str) -> None:
        b = self.get_active_board()
        self.data["boards"][b] = [c for c in self.data["boards"].get(b, []) if c.get("id") != card_id]
        self.save()


class KanbanWindow(BaseMinimalViewerWindow):
    def __init__(
        self,
        kanban_path: Optional[Path] = None,
        theme_engine: Optional[ThemeEngine] = None,
        standalone: bool = True,
    ) -> None:
        self.store = KanbanStore(kanban_path)
        super().__init__(
            Path("kanban"),
            "kanban",
            theme_engine=theme_engine,
            standalone=standalone,
            width=940,
            height=600,
        )
        self.lbl_title.set_text("Kanban")
        self.set_title("Kanban")
        self._suppress_board_cb = False

        self._build_controls()
        self._build_ui()
        self._rebuild_board_combo()
        self.refresh_board()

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
        self.board_combo = Gtk.ComboBoxText()
        self.board_combo.connect("changed", self._on_board_changed)
        self.controls_box.pack_start(self.board_combo, False, False, 0)

        btn_new_b = Gtk.Button(label="+ tableau")
        btn_new_b.get_style_context().add_class("pk-tag")
        btn_new_b.connect("clicked", lambda *_: self._prompt_new_board())
        self.controls_box.pack_start(btn_new_b, False, False, 0)

    def _build_ui(self) -> None:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        root.set_border_width(10)
        self.body_box.pack_start(root, True, True, 0)

        # Barre d'ajout rapide + filtre
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.entry_new_card = Gtk.Entry()
        self.entry_new_card.set_width_chars(14)
        self.entry_new_card.set_placeholder_text("nouvelle tâche... (ex: Implémenter widget #ui)")
        self.entry_new_card.get_style_context().add_class("pk-minimal-entry")
        self.entry_new_card.connect("activate", lambda *_: self._on_add_card())
        bar.pack_start(self.entry_new_card, True, True, 0)

        self.prio_combo = Gtk.ComboBoxText()
        for p in PRIORITIES:
            self.prio_combo.append(p, p)
        self.prio_combo.set_active_id("MED")
        bar.pack_start(self.prio_combo, False, False, 0)

        btn_add = Gtk.Button(label="+ carte")
        btn_add.get_style_context().add_class("pk-tag-active")
        btn_add.connect("clicked", lambda *_: self._on_add_card())
        bar.pack_start(btn_add, False, False, 0)

        self.entry_filter = Gtk.Entry()
        self.entry_filter.set_width_chars(10)
        self.entry_filter.set_placeholder_text("filtrer...")
        self.entry_filter.get_style_context().add_class("pk-minimal-entry")
        self.entry_filter.connect("changed", lambda *_: self.refresh_board())
        bar.pack_end(self.entry_filter, False, False, 0)
        root.pack_start(bar, False, False, 0)

        # 3 colonnes homogènes
        cols_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        cols_row.set_homogeneous(True)
        self._col_boxes: Dict[str, Gtk.Box] = {}
        self._col_headers: Dict[str, Gtk.Label] = {}
        for col_id, col_title in COLUMNS:
            frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            frame.get_style_context().add_class("pk-settings-section")
            hdr = Gtk.Label(label=col_title, xalign=0)
            hdr.get_style_context().add_class("pk-section-title")
            frame.pack_start(hdr, False, False, 0)
            self._col_headers[col_id] = hdr

            sc = Gtk.ScrolledWindow()
            sc.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            cbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            sc.add(cbox)
            frame.pack_start(sc, True, True, 0)
            self._col_boxes[col_id] = cbox
            cols_row.pack_start(frame, True, True, 0)
        root.pack_start(cols_row, True, True, 0)

    def _rebuild_board_combo(self) -> None:
        self._suppress_board_cb = True
        try:
            self.board_combo.remove_all()
            ab = self.store.get_active_board()
            for name in self.store.list_boards():
                self.board_combo.append(name, name)
            self.board_combo.set_active_id(ab)
        finally:
            self._suppress_board_cb = False

    def _on_board_changed(self, combo: Gtk.ComboBoxText) -> None:
        if self._suppress_board_cb:
            return
        bid = combo.get_active_id()
        if bid:
            self.store.set_active_board(bid)
            self.refresh_board()

    def _prompt_new_board(self) -> None:
        dlg = Gtk.Dialog(title="nouveau tableau kanban", transient_for=self, flags=0)
        dlg.add_buttons("annuler", Gtk.ResponseType.CANCEL, "créer", Gtk.ResponseType.OK)
        box = dlg.get_content_area()
        ent = Gtk.Entry()
        ent.set_placeholder_text("nom du projet...")
        ent.connect("activate", lambda *_: dlg.response(Gtk.ResponseType.OK))
        box.pack_start(ent, False, False, 8)
        dlg.show_all()
        if dlg.run() == Gtk.ResponseType.OK:
            name = ent.get_text().strip()
            if name:
                self.store.create_board(name)
                self._rebuild_board_combo()
                self.refresh_board()
        dlg.destroy()

    def _on_add_card(self) -> None:
        raw = self.entry_new_card.get_text().strip()
        if not raw:
            return
        tag = ""
        parts = raw.split()
        kept: List[str] = []
        for tok in parts:
            if tok.startswith("#") and len(tok) > 1 and not tag:
                tag = tok[1:]
            else:
                kept.append(tok)
        title = " ".join(kept).strip() or raw
        prio = self.prio_combo.get_active_id() or "MED"
        self.store.add_card(title, col="todo", priority=prio, tag=tag)
        self.entry_new_card.set_text("")
        self.refresh_board()

    def refresh_board(self) -> None:
        q = self.entry_filter.get_text().strip().lower()
        cards = self.store.get_cards()
        for cid, cbox in self._col_boxes.items():
            for ch in cbox.get_children():
                cbox.remove(ch)

        counts = {cid: 0 for cid, _ in COLUMNS}
        for card in cards:
            cid = str(card.get("col", "todo"))
            if cid not in self._col_boxes:
                cid = "todo"
            title = str(card.get("title", ""))
            tag = str(card.get("tag", ""))
            prio = str(card.get("priority", "MED"))
            if q and q not in title.lower() and q not in tag.lower() and q not in prio.lower():
                continue
            counts[cid] += 1

            card_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
            card_box.get_style_context().add_class("pk-row-dir" if prio == "HIGH" else "pk-row-file")

            lbl_t = Gtk.Label(label=title, xalign=0)
            lbl_t.set_line_wrap(True)
            lbl_t.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
            lbl_t.set_max_width_chars(24)
            lbl_t.get_style_context().add_class("pk-accent" if prio == "HIGH" else "pk-muted")
            card_box.pack_start(lbl_t, False, False, 0)

            meta = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            b_prio = Gtk.Button(label=prio)
            b_prio.get_style_context().add_class("pk-tag-danger" if prio == "HIGH" else "pk-tag")
            b_prio.set_tooltip_text("Changer la priorité")
            b_prio.connect("clicked", lambda *_, k=card["id"]: (self.store.cycle_priority(k), self.refresh_board()))
            meta.pack_start(b_prio, False, False, 0)

            if tag:
                lt = Gtk.Label(label=f"#{tag}")
                lt.set_ellipsize(Pango.EllipsizeMode.END)
                lt.get_style_context().add_class("pk-badge-dir")
                meta.pack_start(lt, False, False, 0)

            bx = Gtk.Button(label="×")
            bx.get_style_context().add_class("pk-ghost")
            bx.set_tooltip_text("Supprimer la carte")
            bx.connect("clicked", lambda *_, k=card["id"]: (self.store.delete_card(k), self.refresh_board()))
            meta.pack_end(bx, False, False, 0)

            if cid != "done":
                br = Gtk.Button(label="→")
                br.get_style_context().add_class("pk-ghost")
                br.set_tooltip_text("Avancer")
                br.connect("clicked", lambda *_, k=card["id"]: (self.store.move_card(k, 1), self.refresh_board()))
                meta.pack_end(br, False, False, 0)

            if cid != "todo":
                bl = Gtk.Button(label="←")
                bl.get_style_context().add_class("pk-ghost")
                bl.set_tooltip_text("Reculer")
                bl.connect("clicked", lambda *_, k=card["id"]: (self.store.move_card(k, -1), self.refresh_board()))
                meta.pack_end(bl, False, False, 0)

            card_box.pack_start(meta, False, False, 0)
            self._col_boxes[cid].pack_start(card_box, False, False, 0)

        for cid, col_title in COLUMNS:
            self._col_headers[cid].set_text(f"{col_title} ({counts[cid]})")
            self._col_boxes[cid].show_all()

        total = sum(counts.values())
        self.lbl_status.set_text(f"{self.store.get_active_board()} • {total} carte(s)")
        self.lbl_footer.set_text(str(self.store.path))


def run_self_test() -> int:
    with tempfile.TemporaryDirectory(prefix="pk_kanban_st_") as td:
        st = KanbanStore(Path(td) / "kanban.json")
        c = st.add_card("Nouvelle tâche", col="todo", priority="HIGH", tag="test")
        assert st.move_card(c["id"], 1)
        moved = [x for x in st.get_cards() if x["id"] == c["id"]][0]
        assert moved["col"] == "doing"
        st.delete_card(c["id"])
    print("KANBAN SELF-TEST OK")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Project_K — Tableau Kanban")
    parser.add_argument("--check", "--self-test", dest="self_test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return run_self_test()
    win = KanbanWindow(standalone=True)
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
