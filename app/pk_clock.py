#!/usr/bin/env python3
"""
Project_K — Calendrier, Pomodoro, Minuteur & Chronomètre (`app/pk_clock.py`).
Agenda mensuel avec mémos persistants par date, anneau vectoriel Cairo pour Pomodoro/Minuteur
et chronomètre avec tours intermédiaires dans l'esthétique Wireframe 1px.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import time
from typing import Any, Dict, List, Optional, Tuple

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.pk_viewer import BaseMinimalViewerWindow  # noqa: E402
from app.pk_widgets import TacticalCalendar  # noqa: E402
from app.theme_engine import ThemeEngine, _hex_to_rgb  # noqa: E402


def default_calendar_path() -> Path:
    env_p = os.environ.get("PROJECT_K_CALENDAR_PATH", "").strip()
    if env_p:
        return Path(os.path.expanduser(env_p)).resolve()
    return (Path.home() / ".config" / "project_k" / "calendar_events.json").resolve()


def format_duration(seconds: float, show_centis: bool = False) -> str:
    sec = max(0.0, float(seconds))
    total_int = int(sec)
    h = total_int // 3600
    m = (total_int % 3600) // 60
    s = total_int % 60
    if show_centis:
        cs = int((sec - total_int) * 100)
        if h > 0:
            return f"{h:02d}:{m:02d}:{s:02d}.{cs:02d}"
        return f"{m:02d}:{s:02d}.{cs:02d}"
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


class CalendarStore:
    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = (path or default_calendar_path()).resolve()
        self.events: Dict[str, List[Dict[str, Any]]] = self._load()

    def _load(self) -> Dict[str, List[Dict[str, Any]]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {str(k): list(v) for k, v in data.items() if isinstance(v, list)}
        except Exception:
            pass
        return {}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.events, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    @staticmethod
    def _annual_key(date_key: str) -> Optional[str]:
        parts = str(date_key or "").split("-")
        if len(parts) == 3 and len(parts[1]) == 2 and len(parts[2]) == 2:
            return f"ANNUAL-{parts[1]}-{parts[2]}"
        if len(parts) == 2 and len(parts[0]) == 2 and len(parts[1]) == 2:
            return f"ANNUAL-{parts[0]}-{parts[1]}"
        if str(date_key).startswith("ANNUAL-") and len(str(date_key)) == 12:
            return str(date_key)
        return None

    def _day_entries(self, date_key: str) -> List[Tuple[str, int, Dict[str, Any]]]:
        out: List[Tuple[str, int, Dict[str, Any]]] = []
        if not str(date_key).startswith("ANNUAL-"):
            for i, rec in enumerate(self.events.get(date_key, [])):
                if isinstance(rec, dict):
                    out.append((date_key, i, rec))
        akey = self._annual_key(date_key)
        if akey:
            for i, rec in enumerate(self.events.get(akey, [])):
                if isinstance(rec, dict):
                    out.append((akey, i, rec))
        return out

    def get_day(self, date_key: str) -> List[Dict[str, Any]]:
        yr = str(date_key).split("-")[0] if not str(date_key).startswith("ANNUAL-") else ""
        res: List[Dict[str, Any]] = []
        for skey, sidx, rec in self._day_entries(date_key):
            item = dict(rec)
            is_yearly = skey.startswith("ANNUAL-") or bool(rec.get("yearly", False))
            item["yearly"] = is_yearly
            item["important"] = bool(rec.get("important", is_yearly))
            if is_yearly and yr:
                done_years = list(rec.get("done_years") or [])
                item["done"] = yr in done_years
            else:
                item["done"] = bool(rec.get("done", False))
            item["_store_key"] = skey
            item["_store_idx"] = sidx
            res.append(item)
        return res

    def add_event(
        self,
        date_key: str,
        text: str,
        yearly: bool = False,
        important: bool = False,
    ) -> Dict[str, Any]:
        clean = text.strip()
        if not clean:
            raise ValueError("texte vide")
        if yearly:
            akey = self._annual_key(date_key)
            if not akey:
                raise ValueError(f"date invalide : {date_key}")
            rec: Dict[str, Any] = {
                "text": clean,
                "done": False,
                "yearly": True,
                "important": bool(important or True),
                "done_years": [],
            }
            self.events.setdefault(akey, []).append(rec)
            self.save()
            return rec
        rec = {
            "text": clean,
            "done": False,
            "yearly": False,
            "important": bool(important),
        }
        self.events.setdefault(date_key, []).append(rec)
        self.save()
        return rec

    def toggle_event(self, date_key: str, idx: int) -> None:
        entries = self._day_entries(date_key)
        if not (0 <= idx < len(entries)):
            return
        skey, sidx, rec = entries[idx]
        if skey.startswith("ANNUAL-") and not str(date_key).startswith("ANNUAL-"):
            yr = str(date_key).split("-")[0]
            done_years = [str(y) for y in (rec.get("done_years") or [])]
            if yr in done_years:
                done_years.remove(yr)
            else:
                done_years.append(yr)
            rec["done_years"] = done_years
            rec["done"] = yr in done_years
        else:
            rec["done"] = not bool(rec.get("done", False))
        self.events[skey][sidx] = rec
        self.save()

    def toggle_important(self, date_key: str, idx: int) -> bool:
        entries = self._day_entries(date_key)
        if not (0 <= idx < len(entries)):
            return False
        skey, sidx, rec = entries[idx]
        rec["important"] = not bool(rec.get("important", False))
        self.events[skey][sidx] = rec
        self.save()
        return bool(rec["important"])

    def remove_by_store(self, store_key: str, store_idx: int) -> None:
        lst = self.events.get(store_key, [])
        if 0 <= store_idx < len(lst):
            lst.pop(store_idx)
            if not lst:
                self.events.pop(store_key, None)
            self.save()

    def remove_event(self, date_key: str, idx: int) -> None:
        entries = self._day_entries(date_key)
        if 0 <= idx < len(entries):
            skey, sidx, _rec = entries[idx]
            self.remove_by_store(skey, sidx)

    def get_month_marked_days(self, year: int, month: int) -> set[int]:
        days: set[int] = set()
        prefix = f"{int(year):04d}-{int(month):02d}-"
        a_prefix = f"ANNUAL-{int(month):02d}-"
        for k, evs in self.events.items():
            if not evs:
                continue
            if k.startswith(prefix) or k.startswith(a_prefix):
                try:
                    days.add(int(k.split("-")[-1]))
                except Exception:
                    pass
        return days

    def list_important_events(self, today: Optional[datetime] = None) -> List[Dict[str, Any]]:
        ref = (today or datetime.now()).date()
        out: List[Dict[str, Any]] = []
        for skey, evs in self.events.items():
            is_annual = skey.startswith("ANNUAL-")
            for sidx, rec in enumerate(evs):
                if not isinstance(rec, dict):
                    continue
                yearly = is_annual or bool(rec.get("yearly", False))
                important = bool(rec.get("important", False)) or yearly
                if not (yearly or important):
                    continue
                parts = skey.split("-")
                days_until = 9999
                label_date = skey
                jump_year, jump_month, jump_day = ref.year, ref.month, ref.day
                try:
                    if is_annual and len(parts) == 3:
                        mm, dd = int(parts[1]), int(parts[2])
                        cand = ref.replace(year=ref.year, month=mm, day=min(dd, 28 if mm == 2 else 30 if mm in (4, 6, 9, 11) else 31))
                        try:
                            cand = ref.replace(year=ref.year, month=mm, day=dd)
                        except ValueError:
                            pass
                        if cand < ref:
                            try:
                                cand = cand.replace(year=ref.year + 1)
                            except ValueError:
                                cand = ref.replace(year=ref.year + 1, month=mm, day=28)
                        days_until = (cand - ref).days
                        label_date = f"{dd:02d}/{mm:02d}"
                        jump_year, jump_month, jump_day = cand.year, cand.month, cand.day
                    elif len(parts) == 3:
                        yy, mm, dd = int(parts[0]), int(parts[1]), int(parts[2])
                        dt_ev = ref.replace(year=yy, month=mm, day=dd)
                        days_until = (dt_ev - ref).days
                        label_date = f"{dd:02d}/{mm:02d}/{yy:04d}"
                        jump_year, jump_month, jump_day = yy, mm, dd
                except Exception:
                    pass
                out.append(
                    {
                        "store_key": skey,
                        "store_idx": sidx,
                        "text": str(rec.get("text") or ""),
                        "yearly": yearly,
                        "important": important,
                        "days_until": days_until,
                        "label_date": label_date,
                        "jump_ymd": (jump_year, jump_month, jump_day),
                    }
                )
        out.sort(key=lambda x: (0 if x["days_until"] >= 0 else 1, abs(x["days_until"]), x["text"].lower()))
        return out


class _ProgressRing(Gtk.DrawingArea):
    def __init__(self, size: int = 216) -> None:
        super().__init__()
        self.set_size_request(size, size)
        self._fraction: float = 1.0
        self._label: str = "25:00"
        self._sub: str = "FOCUS"
        self._accent: Tuple[float, float, float] = (0.22, 0.74, 0.97)
        self._secondary: Tuple[float, float, float] = (1.0, 0.29, 0.17)
        self._muted: Tuple[float, float, float] = (0.6, 0.6, 0.65)
        self.connect("draw", self._on_draw)

    def set_theme_colors(
        self,
        accent: Tuple[float, float, float],
        muted: Tuple[float, float, float],
        secondary: Optional[Tuple[float, float, float]] = None,
    ) -> None:
        self._accent = accent
        self._muted = muted
        if secondary is not None:
            self._secondary = secondary
        self.queue_draw()

    def set_state(self, fraction: float, label: str, sub: str) -> None:
        self._fraction = max(0.0, min(1.0, fraction))
        self._label = label
        self._sub = sub
        self.queue_draw()

    def _on_draw(self, _w: Gtk.Widget, cr: cairo.Context) -> bool:
        w = max(80.0, float(self.get_allocated_width()))
        h = max(80.0, float(self.get_allocated_height()))
        cx, cy = w * 0.5, h * 0.5
        radius = max(36.0, min(w, h) * 0.5 - 16.0)
        ar, ag, ab = self._accent
        sr, sg, sb = self._secondary
        is_break = "PAUSE" in self._sub.upper()
        pr, pg, pb = (sr, sg, sb) if is_break else (ar, ag, ab)

        # Cadran télémétrique externe (60 graduations vectorielles façon HYPE)
        cr.set_line_width(1.2)
        ticks = 60
        lit_ticks = int(round(self._fraction * ticks))
        for i in range(ticks):
            ang = -math.pi * 0.5 + (i / ticks) * math.tau
            inner = radius - (10.0 if i % 5 == 0 else 6.0)
            outer = radius + 4.0
            if i < lit_ticks:
                cr.set_source_rgba(pr, pg, pb, 0.92 if i % 5 == 0 else 0.58)
            else:
                cr.set_source_rgba(*self._muted, 0.16)
            cr.move_to(cx + math.cos(ang) * inner, cy + math.sin(ang) * inner)
            cr.line_to(cx + math.cos(ang) * outer, cy + math.sin(ang) * outer)
        cr.stroke()

        # Cercle fin intérieur + réticules 4 axes
        cr.set_line_width(1.0)
        cr.set_source_rgba(pr, pg, pb, 0.22)
        cr.arc(cx, cy, radius - 18.0, 0.0, math.tau)
        cr.stroke()
        if self._fraction > 0.001:
            start = -math.pi * 0.5
            end = start + math.tau * self._fraction
            cr.set_line_width(3.0)
            cr.set_source_rgba(pr, pg, pb, 0.95)
            cr.arc(cx, cy, radius - 18.0, start, end)
            cr.stroke()
            # Balise de tête orbitale
            tx, ty = cx + math.cos(end) * (radius - 18.0), cy + math.sin(end) * (radius - 18.0)
            cr.set_source_rgba(pr, pg, pb, 1.0)
            cr.arc(tx, ty, 3.8, 0.0, math.tau)
            cr.fill()

        # Chiffres centraux centrés géométriquement
        cr.select_font_face("JetBrains Mono", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        cr.set_font_size(32.0)
        ext = cr.text_extents(self._label)
        cr.set_source_rgba(0.96, 0.98, 1.0, 1.0)
        cr.move_to(cx - ext.width * 0.5 - ext.x_bearing, cy + ext.height * 0.5 - 8.0)
        cr.show_text(self._label)

        cr.select_font_face("JetBrains Mono", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        cr.set_font_size(10.0)
        sext = cr.text_extents(self._sub)
        cr.set_source_rgba(pr, pg, pb, 0.92)
        cr.move_to(cx - sext.width * 0.5 - sext.x_bearing, cy + 26.0)
        cr.show_text(self._sub)
        return False


class ClockWindow(BaseMinimalViewerWindow):
    def __init__(
        self,
        calendar_path: Optional[Path] = None,
        theme_engine: Optional[ThemeEngine] = None,
        standalone: bool = True,
        start_timer: bool = True,
    ) -> None:
        self.store = CalendarStore(calendar_path)
        super().__init__(
            Path("clock"),
            "clock",
            theme_engine=theme_engine,
            standalone=standalone,
            width=700,
            height=540,
        )
        self.lbl_title.set_text("Horloge")
        self.set_title("Horloge")

        # État Pomodoro / Minuteur
        self._pomo_total: float = 25 * 60.0
        self._pomo_remaining: float = 25 * 60.0
        self._pomo_mode: str = "FOCUS"
        self._pomo_running: bool = False
        self._pomo_last_ts: float = 0.0

        # État Chronomètre
        self._sw_running: bool = False
        self._sw_elapsed: float = 0.0
        self._sw_start_ts: float = 0.0
        self._sw_laps: List[str] = []

        self._tick_id: int = 0
        self._build_ui()
        self._sync_ring_theme()
        self.connect("destroy", self._on_clock_destroy)
        if start_timer:
            self._tick_id = GLib.timeout_add(100, self._on_tick)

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

    def _sync_ring_theme(self) -> None:
        c = self.theme_engine.get_active_theme()["colors"]
        accent = tuple(v / 255.0 for v in _hex_to_rgb(c.get("accent", "#38bdf8")))
        secondary = tuple(v / 255.0 for v in _hex_to_rgb(c.get("accent_secondary", "#ff4b2b")))
        muted = tuple(v / 255.0 for v in _hex_to_rgb(c.get("fg_muted", "#a1a1aa")))
        self.ring.set_theme_colors(accent, muted, secondary)

    def _switch_tab(self, tab_id: str) -> None:
        self.stack.set_visible_child_name(tab_id)
        for tid, btn in self._tab_btns.items():
            ctx = btn.get_style_context()
            ctx.remove_class("pk-settings-tab")
            ctx.remove_class("pk-settings-tab-active")
            ctx.add_class("pk-settings-tab-active" if tid == tab_id else "pk-settings-tab")

    def _build_ui(self) -> None:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        root.set_border_width(10)
        self.body_box.pack_start(root, True, True, 0)

        tabs = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        tabs.get_style_context().add_class("pk-settings-tabs")
        self._tab_btns: Dict[str, Gtk.Button] = {}
        for tid, lbl in [("cal", "Calendrier"), ("imp", "Importants"), ("pomo", "Pomodoro & Minuteur")]:
            b = Gtk.Button(label=lbl)
            b.get_style_context().add_class("pk-settings-tab")
            b.connect("clicked", lambda *_, page=tid: self._switch_tab(page))
            tabs.pack_start(b, False, False, 0)
            self._tab_btns[tid] = b
        root.pack_start(tabs, False, False, 0)

        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_transition_duration(100)
        root.pack_start(self.stack, True, True, 0)

        self._build_calendar_page()
        self._build_important_page()
        self._build_pomo_page()
        self._switch_tab("cal")

    # ── Onglet 1 : Calendrier & Mémos ─────────────────────────────────────
    def _build_calendar_page(self) -> None:
        page = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)

        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        left.get_style_context().add_class("pk-settings-section")
        self.calendar = TacticalCalendar()
        self.calendar.connect("day-selected", lambda *_: self._refresh_day_events())
        self.calendar.connect("month-changed", lambda *_: self._mark_calendar_days())
        left.pack_start(self.calendar, True, True, 0)

        btn_today = Gtk.Button(label="◈ AUJOURD'HUI")
        btn_today.get_style_context().add_class("pk-tag-active")
        btn_today.connect("clicked", lambda *_: self._select_today())
        left.pack_start(btn_today, False, False, 0)
        page.pack_start(left, True, True, 0)

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        right.get_style_context().add_class("pk-settings-section")
        self.lbl_day_title = Gtk.Label(label="MÉMOS DU JOUR", xalign=0)
        self.lbl_day_title.get_style_context().add_class("pk-section-title")
        right.pack_start(self.lbl_day_title, False, False, 0)

        add_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.entry_event = Gtk.Entry()
        self.entry_event.set_width_chars(10)
        self.entry_event.set_placeholder_text("ajouter un mémo / rappel...")
        self.entry_event.get_style_context().add_class("pk-minimal-entry")
        self.entry_event.connect("activate", lambda *_: self._on_add_event())
        add_row.pack_start(self.entry_event, True, True, 0)

        btn_add = Gtk.Button(label="+")
        btn_add.get_style_context().add_class("pk-tag-active")
        btn_add.connect("clicked", lambda *_: self._on_add_event())
        add_row.pack_end(btn_add, False, False, 0)
        right.pack_start(add_row, False, False, 0)

        opts_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._opt_yearly = False
        self._opt_important = False
        self.btn_opt_yearly = Gtk.Button(label="↻ Tous les ans")
        self.btn_opt_yearly.get_style_context().add_class("pk-tag")
        self.btn_opt_yearly.connect("clicked", lambda *_: self._toggle_add_opt("yearly"))
        opts_row.pack_start(self.btn_opt_yearly, False, False, 0)

        self.btn_opt_important = Gtk.Button(label="★ Important")
        self.btn_opt_important.get_style_context().add_class("pk-tag")
        self.btn_opt_important.connect("clicked", lambda *_: self._toggle_add_opt("important"))
        opts_row.pack_start(self.btn_opt_important, False, False, 0)
        right.pack_start(opts_row, False, False, 0)

        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.events_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        sc.add(self.events_box)
        right.pack_start(sc, True, True, 0)

        page.pack_start(right, True, True, 0)
        self.stack.add_named(page, "cal")
        self._mark_calendar_days()
        self._refresh_day_events()

    def _toggle_add_opt(self, kind: str) -> None:
        if kind == "yearly":
            self._opt_yearly = not self._opt_yearly
            if self._opt_yearly:
                self._opt_important = True
        else:
            self._opt_important = not self._opt_important
        for btn, active in ((self.btn_opt_yearly, self._opt_yearly), (self.btn_opt_important, self._opt_important)):
            ctx = btn.get_style_context()
            ctx.remove_class("pk-tag")
            ctx.remove_class("pk-tag-active")
            ctx.add_class("pk-tag-active" if active else "pk-tag")

    def _selected_date_key(self) -> str:
        y, m, d = self.calendar.get_date()
        return f"{y:04d}-{m + 1:02d}-{d:02d}"

    def _select_today(self) -> None:
        now = datetime.now()
        self.calendar.select_month(now.month - 1, now.year)
        self.calendar.select_day(now.day)
        self._mark_calendar_days()
        self._refresh_day_events()

    def _mark_calendar_days(self) -> None:
        self.calendar.clear_marks()
        y, m, _d = self.calendar.get_date()
        for day in self.store.get_month_marked_days(y, m + 1):
            self.calendar.mark_day(day)

    def _refresh_day_events(self) -> None:
        dkey = self._selected_date_key()
        self.lbl_day_title.set_text(f"MÉMOS // {dkey}")
        for ch in self.events_box.get_children():
            self.events_box.remove(ch)
        evs = self.store.get_day(dkey)
        if not evs:
            lbl = Gtk.Label(label="Aucun mémo pour cette date.", xalign=0)
            lbl.get_style_context().add_class("pk-muted")
            self.events_box.pack_start(lbl, False, False, 6)
        else:
            for idx, rec in enumerate(evs):
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                row.get_style_context().add_class("pk-row-file")
                cb = Gtk.CheckButton(label=str(rec.get("text", "")))
                cb.set_active(bool(rec.get("done", False)))
                cb.connect("toggled", lambda *_, dk=dkey, i=idx: (self.store.toggle_event(dk, i), self._refresh_day_events()))
                row.pack_start(cb, True, True, 0)
                if rec.get("yearly"):
                    bdg = Gtk.Label(label="↻ ANNUEL")
                    bdg.get_style_context().add_class("pk-badge-dir")
                    row.pack_start(bdg, False, False, 0)
                b_imp = Gtk.Button(label="★" if rec.get("important") else "☆")
                b_imp.get_style_context().add_class("pk-ghost")
                b_imp.set_tooltip_text("Marquer / retirer des importants")
                b_imp.connect("clicked", lambda *_, dk=dkey, i=idx: (self.store.toggle_important(dk, i), self._refresh_day_events(), self._refresh_important_events()))
                row.pack_start(b_imp, False, False, 0)
                bx = Gtk.Button(label="×")
                bx.get_style_context().add_class("pk-ghost")
                bx.connect("clicked", lambda *_, dk=dkey, i=idx: (self.store.remove_event(dk, i), self._mark_calendar_days(), self._refresh_day_events(), self._refresh_important_events()))
                row.pack_end(bx, False, False, 0)
                self.events_box.pack_start(row, False, False, 0)
        self.events_box.show_all()

    def _on_add_event(self) -> None:
        txt = self.entry_event.get_text().strip()
        if not txt:
            return
        self.entry_event.set_text("")
        self.store.add_event(
            self._selected_date_key(),
            txt,
            yearly=self._opt_yearly,
            important=self._opt_important,
        )
        self._mark_calendar_days()
        self._refresh_day_events()
        self._refresh_important_events()

    # ── Onglet 2 : Dates importantes & Mémos annuels ─────────────────────
    def _build_important_page(self) -> None:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        sec.get_style_context().add_class("pk-settings-section")

        hdr = Gtk.Label(label="★ DATES IMPORTANTES & MÉMOS ANNUELS", xalign=0)
        hdr.get_style_context().add_class("pk-section-title")
        sec.pack_start(hdr, False, False, 0)

        add_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.entry_imp_date = Gtk.Entry()
        self.entry_imp_date.set_width_chars(7)
        self.entry_imp_date.set_placeholder_text("JJ/MM")
        self.entry_imp_date.get_style_context().add_class("pk-minimal-entry")
        add_row.pack_start(self.entry_imp_date, False, False, 0)

        self.entry_imp_text = Gtk.Entry()
        self.entry_imp_text.set_placeholder_text("ex: Anniversaire, renouvellement, échéance...")
        self.entry_imp_text.get_style_context().add_class("pk-minimal-entry")
        self.entry_imp_text.connect("activate", lambda *_: self._on_add_important())
        add_row.pack_start(self.entry_imp_text, True, True, 0)

        self._imp_yearly = True
        self._imp_star = True
        self.btn_imp_yearly = Gtk.Button(label="↻ Annuel")
        self.btn_imp_yearly.get_style_context().add_class("pk-tag-active")
        self.btn_imp_yearly.connect("clicked", lambda *_: self._toggle_imp_opt("yearly"))
        add_row.pack_start(self.btn_imp_yearly, False, False, 0)

        self.btn_imp_star = Gtk.Button(label="★")
        self.btn_imp_star.get_style_context().add_class("pk-tag-active")
        self.btn_imp_star.connect("clicked", lambda *_: self._toggle_imp_opt("important"))
        add_row.pack_start(self.btn_imp_star, False, False, 0)

        btn_imp_add = Gtk.Button(label="+")
        btn_imp_add.get_style_context().add_class("pk-tag-active")
        btn_imp_add.connect("clicked", lambda *_: self._on_add_important())
        add_row.pack_end(btn_imp_add, False, False, 0)
        sec.pack_start(add_row, False, False, 0)

        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.imp_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        sc.add(self.imp_box)
        sec.pack_start(sc, True, True, 0)

        page.pack_start(sec, True, True, 0)
        self.stack.add_named(page, "imp")
        self._refresh_important_events()

    def _toggle_imp_opt(self, kind: str) -> None:
        if kind == "yearly":
            self._imp_yearly = not self._imp_yearly
        else:
            self._imp_star = not self._imp_star
        for btn, active in ((self.btn_imp_yearly, self._imp_yearly), (self.btn_imp_star, self._imp_star)):
            ctx = btn.get_style_context()
            ctx.remove_class("pk-tag")
            ctx.remove_class("pk-tag-active")
            ctx.add_class("pk-tag-active" if active else "pk-tag")

    def _on_add_important(self) -> None:
        txt = self.entry_imp_text.get_text().strip()
        if not txt:
            return
        raw_d = self.entry_imp_date.get_text().strip()
        now = datetime.now()
        dkey = self._selected_date_key()
        if raw_d:
            sep = "/" if "/" in raw_d else "-"
            parts = [p.strip() for p in raw_d.split(sep) if p.strip()]
            try:
                if len(parts) == 2:
                    dd, mm = int(parts[0]), int(parts[1])
                    dkey = f"{now.year:04d}-{mm:02d}-{dd:02d}"
                elif len(parts) == 3:
                    if len(parts[0]) == 4:
                        yy, mm, dd = int(parts[0]), int(parts[1]), int(parts[2])
                    else:
                        dd, mm, yy = int(parts[0]), int(parts[1]), int(parts[2])
                    dkey = f"{yy:04d}-{mm:02d}-{dd:02d}"
            except ValueError:
                pass
        self.store.add_event(dkey, txt, yearly=self._imp_yearly, important=self._imp_star or self._imp_yearly)
        self.entry_imp_text.set_text("")
        self.entry_imp_date.set_text("")
        self._mark_calendar_days()
        self._refresh_day_events()
        self._refresh_important_events()

    def _jump_to_ymd(self, y: int, m: int, d: int) -> None:
        self.calendar.select_month(max(0, min(11, m - 1)), y)
        self.calendar.select_day(max(1, min(31, d)))
        self._mark_calendar_days()
        self._refresh_day_events()
        self._switch_tab("cal")

    def _refresh_important_events(self) -> None:
        if not hasattr(self, "imp_box"):
            return
        for ch in self.imp_box.get_children():
            self.imp_box.remove(ch)
        items = self.store.list_important_events()
        if not items:
            lbl = Gtk.Label(label="Aucune date importante ni mémo annuel.", xalign=0)
            lbl.get_style_context().add_class("pk-muted")
            self.imp_box.pack_start(lbl, False, False, 8)
        else:
            for it in items:
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                row.get_style_context().add_class("pk-row-dir")
                du = int(it["days_until"])
                cd = "AUJOURD'HUI" if du == 0 else (f"J-{du}" if du > 0 else f"J+{abs(du)}")
                b_jump = Gtk.Button(label=f"{it['label_date']}  ·  {cd}")
                b_jump.get_style_context().add_class("pk-tag-active" if du == 0 else "pk-tag")
                yy, mm, dd = it["jump_ymd"]
                b_jump.connect("clicked", lambda *_, y=yy, m=mm, d=dd: self._jump_to_ymd(y, m, d))
                row.pack_start(b_jump, False, False, 0)

                lt = Gtk.Label(label=it["text"], xalign=0)
                lt.set_ellipsize(Pango.EllipsizeMode.END)
                row.pack_start(lt, True, True, 0)

                if it["yearly"]:
                    bdg = Gtk.Label(label="↻ ANNUEL")
                    bdg.get_style_context().add_class("pk-badge-dir")
                    row.pack_start(bdg, False, False, 0)

                sk, si = str(it["store_key"]), int(it["store_idx"])
                bx = Gtk.Button(label="×")
                bx.get_style_context().add_class("pk-ghost")
                bx.connect("clicked", lambda *_, k=sk, i=si: (self.store.remove_by_store(k, i), self._mark_calendar_days(), self._refresh_day_events(), self._refresh_important_events()))
                row.pack_end(bx, False, False, 0)
                self.imp_box.pack_start(row, False, False, 0)
        self.imp_box.show_all()

    # ── Onglet 2 : Pomodoro & Minuteur (centré V+H + télémétrie) ───────────
    def _build_pomo_page(self) -> None:
        self._pomo_cycles = 0
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        sec.get_style_context().add_class("pk-settings-section")

        presets = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        presets.set_halign(Gtk.Align.CENTER)
        for lbl, mins, mode in [("Focus 25m", 25, "FOCUS"), ("Pause 5m", 5, "PAUSE"), ("Longue 15m", 15, "PAUSE"), ("Minuteur 10m", 10, "MINUTEUR")]:
            b = Gtk.Button(label=lbl)
            b.get_style_context().add_class("pk-tag")
            b.connect("clicked", lambda *_, m=mins, md=mode: self.set_pomo_minutes(m, md))
            presets.pack_start(b, False, False, 0)
        sec.pack_start(presets, False, False, 0)

        # Cadran parfaitement centré horizontalement & verticalement
        center_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        center_wrap.set_valign(Gtk.Align.CENTER)
        center_wrap.set_halign(Gtk.Align.CENTER)

        self.ring = _ProgressRing(size=220)
        self.ring.set_halign(Gtk.Align.CENTER)
        self.ring.set_valign(Gtk.Align.CENTER)
        center_wrap.pack_start(self.ring, False, False, 4)

        ctrl = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        ctrl.set_halign(Gtk.Align.CENTER)
        self.btn_pomo_start = Gtk.Button(label="▶ démarrer")
        self.btn_pomo_start.get_style_context().add_class("pk-tag-active")
        self.btn_pomo_start.connect("clicked", lambda *_: self.toggle_pomo())
        ctrl.pack_start(self.btn_pomo_start, False, False, 0)

        btn_pomo_reset = Gtk.Button(label="↺ reset")
        btn_pomo_reset.get_style_context().add_class("pk-tag")
        btn_pomo_reset.connect("clicked", lambda *_: self.reset_pomo())
        ctrl.pack_start(btn_pomo_reset, False, False, 0)

        self.entry_custom_min = Gtk.Entry()
        self.entry_custom_min.set_width_chars(5)
        self.entry_custom_min.set_placeholder_text("min")
        self.entry_custom_min.get_style_context().add_class("pk-minimal-entry")
        self.entry_custom_min.connect("activate", lambda *_: self._apply_custom_pomo())
        ctrl.pack_start(self.entry_custom_min, False, False, 0)

        btn_set_c = Gtk.Button(label="ok")
        btn_set_c.get_style_context().add_class("pk-tag")
        btn_set_c.connect("clicked", lambda *_: self._apply_custom_pomo())
        ctrl.pack_start(btn_set_c, False, False, 0)
        center_wrap.pack_start(ctrl, False, False, 0)
        sec.pack_start(center_wrap, True, True, 0)

        # Barre de télémétrie de session en bas (élimine tout espace vide)
        stat_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        stat_bar.get_style_context().add_class("pk-row-dir")
        self.lbl_pomo_state = Gtk.Label(label="ÉTAT // EN ATTENTE", xalign=0)
        self.lbl_pomo_state.get_style_context().add_class("pk-accent")
        stat_bar.pack_start(self.lbl_pomo_state, True, True, 4)

        self.lbl_pomo_cycles = Gtk.Label(label="CYCLES // 00   ·   SÉQUENCE // FOCUS 25m → PAUSE 5m", xalign=1)
        self.lbl_pomo_cycles.get_style_context().add_class("pk-muted")
        stat_bar.pack_end(self.lbl_pomo_cycles, False, False, 4)
        sec.pack_end(stat_bar, False, False, 0)

        page.pack_start(sec, True, True, 0)
        self.stack.add_named(page, "pomo")

    def set_pomo_minutes(self, minutes: float, mode: str = "MINUTEUR") -> None:
        self._pomo_running = False
        self._pomo_total = max(1.0, float(minutes) * 60.0)
        self._pomo_remaining = self._pomo_total
        self._pomo_mode = mode
        self.btn_pomo_start.set_label("▶ démarrer")
        if hasattr(self, "lbl_pomo_state"):
            self.lbl_pomo_state.set_text(f"ÉTAT // PRÊT ({self._pomo_mode})")
        self.ring.set_state(1.0, format_duration(self._pomo_remaining), self._pomo_mode)

    def _apply_custom_pomo(self) -> None:
        raw = self.entry_custom_min.get_text().strip().replace(",", ".")
        try:
            mins = float(raw)
            if mins > 0:
                self.set_pomo_minutes(mins, "MINUTEUR")
                self.entry_custom_min.set_text("")
        except ValueError:
            pass

    def toggle_pomo(self) -> None:
        self._pomo_running = not self._pomo_running
        if self._pomo_running:
            if self._pomo_remaining <= 0.1:
                self._pomo_remaining = self._pomo_total
            self._pomo_last_ts = time.monotonic()
            self.btn_pomo_start.set_label("⏸ pause")
            if hasattr(self, "lbl_pomo_state"):
                self.lbl_pomo_state.set_text(f"ÉTAT // EN COURS ({self._pomo_mode})")
        else:
            self.btn_pomo_start.set_label("▶ reprendre")
            if hasattr(self, "lbl_pomo_state"):
                self.lbl_pomo_state.set_text(f"ÉTAT // EN PAUSE ({self._pomo_mode})")

    def reset_pomo(self) -> None:
        self._pomo_running = False
        self._pomo_remaining = self._pomo_total
        self.btn_pomo_start.set_label("▶ démarrer")
        if hasattr(self, "lbl_pomo_state"):
            self.lbl_pomo_state.set_text(f"ÉTAT // PRÊT ({self._pomo_mode})")
        self.ring.set_state(1.0, format_duration(self._pomo_remaining), self._pomo_mode)

    # ── Onglet 3 : Chronomètre ────────────────────────────────────────────
    def _build_stopwatch_page(self) -> None:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        sec.get_style_context().add_class("pk-settings-section")

        self.lbl_sw = Gtk.Label(label="00:00.00")
        self.lbl_sw.get_style_context().add_class("pk-accent")
        sec.pack_start(self.lbl_sw, False, False, 8)

        ctrl = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        ctrl.set_halign(Gtk.Align.CENTER)
        self.btn_sw_start = Gtk.Button(label="démarrer")
        self.btn_sw_start.get_style_context().add_class("pk-tag-active")
        self.btn_sw_start.connect("clicked", lambda *_: self.toggle_stopwatch())
        ctrl.pack_start(self.btn_sw_start, False, False, 0)

        btn_lap = Gtk.Button(label="tour")
        btn_lap.get_style_context().add_class("pk-tag")
        btn_lap.connect("clicked", lambda *_: self.record_lap())
        ctrl.pack_start(btn_lap, False, False, 0)

        btn_sw_reset = Gtk.Button(label="reset")
        btn_sw_reset.get_style_context().add_class("pk-tag")
        btn_sw_reset.connect("clicked", lambda *_: self.reset_stopwatch())
        ctrl.pack_start(btn_sw_reset, False, False, 0)
        sec.pack_start(ctrl, False, False, 0)

        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.laps_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        sc.add(self.laps_box)
        sec.pack_start(sc, True, True, 0)

        page.pack_start(sec, True, True, 0)
        self.stack.add_named(page, "sw")

    def toggle_stopwatch(self) -> None:
        if self._sw_running:
            self._sw_elapsed += time.monotonic() - self._sw_start_ts
            self._sw_running = False
            self.btn_sw_start.set_label("reprendre")
        else:
            self._sw_start_ts = time.monotonic()
            self._sw_running = True
            self.btn_sw_start.set_label("pause")

    def record_lap(self) -> None:
        total = self._sw_elapsed + ((time.monotonic() - self._sw_start_ts) if self._sw_running else 0.0)
        self._sw_laps.insert(0, f"tour #{len(self._sw_laps) + 1:02d}  —  {format_duration(total, show_centis=True)}")
        for ch in self.laps_box.get_children():
            self.laps_box.remove(ch)
        for line in self._sw_laps[:30]:
            l = Gtk.Label(label=line, xalign=0)
            l.get_style_context().add_class("pk-muted")
            self.laps_box.pack_start(l, False, False, 2)
        self.laps_box.show_all()

    def reset_stopwatch(self) -> None:
        self._sw_running = False
        self._sw_elapsed = 0.0
        self._sw_laps.clear()
        self.btn_sw_start.set_label("démarrer")
        self.lbl_sw.set_text("00:00.00")
        for ch in self.laps_box.get_children():
            self.laps_box.remove(ch)

    def _on_tick(self) -> bool:
        now = time.monotonic()
        self.lbl_status.set_text(datetime.now().strftime("%H:%M:%S"))
        if self._pomo_running:
            dt = now - self._pomo_last_ts
            self._pomo_last_ts = now
            self._pomo_remaining = max(0.0, self._pomo_remaining - dt)
            frac = self._pomo_remaining / max(1.0, self._pomo_total)
            self.ring.set_state(frac, format_duration(self._pomo_remaining), self._pomo_mode)
            if self._pomo_remaining <= 0.0:
                self._pomo_running = False
                self.btn_pomo_start.set_label("démarrer")
                self.lbl_footer.set_text(f"Minuteur terminé ({self._pomo_mode}) !")
        if self._sw_running and hasattr(self, "lbl_sw"):
            total = self._sw_elapsed + (now - self._sw_start_ts)
            self.lbl_sw.set_text(format_duration(total, show_centis=True))
        return True

    def _on_clock_destroy(self, *_args: Any) -> None:
        if self._tick_id:
            GLib.source_remove(self._tick_id)
            self._tick_id = 0


def run_self_test() -> int:
    assert format_duration(1500) == "25:00"
    assert format_duration(3661) == "01:01:01"
    with tempfile.TemporaryDirectory(prefix="pk_clock_st_") as td:
        st = CalendarStore(Path(td) / "cal.json")
        st.add_event("2026-12-09", "Test meeting")
        assert len(st.get_day("2026-12-09")) == 1
        st.toggle_event("2026-12-09", 0)
        assert st.get_day("2026-12-09")[0]["done"] is True
        st.remove_event("2026-12-09", 0)
        assert st.get_day("2026-12-09") == []
    print("CLOCK SELF-TEST OK")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Project_K — Calendrier, Pomodoro & Chronomètre")
    parser.add_argument("--check", "--self-test", dest="self_test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return run_self_test()
    win = ClockWindow(standalone=True)
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
