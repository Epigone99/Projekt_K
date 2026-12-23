#!/usr/bin/env python3
"""
Project_K — Widgets Cinétiques Cyberpunk (`app/pk_widgets.py`).
Composants Cairo/GTK3 100 % vectoriels, ultra-légers (0 % CPU au repos) :
  - `CyberSwitch`       : interrupteur angulaire biseauté avec animation cinétique 150 ms
  - `SegmentedSlider`   : barre/curseur en segments carrés LED (interactif ou indicateur)
  - `TacticalCalendar`  : calendrier mensuel aéré style télémétrie futuriste
  - `SecondBrainCanvas` : graphe orbital vivant façon Neomas/Jarvis (actif uniquement pendant le travail IA)
"""

from __future__ import annotations

import calendar
from datetime import date, datetime
import math
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, GObject, Gtk  # noqa: E402

_FR_WEEKDAYS = ("LUN", "MAR", "MER", "JEU", "VEN", "SAM", "DIM")
_FR_MONTHS_FULL = (
    "JANVIER",
    "FÉVRIER",
    "MARS",
    "AVRIL",
    "MAI",
    "JUIN",
    "JUILLET",
    "AOÛT",
    "SEPTEMBRE",
    "OCTOBRE",
    "NOVEMBRE",
    "DÉCEMBRE",
)


def _hex_rgb01(hex_color: str, fallback: Tuple[float, float, float] = (0.22, 0.74, 0.97)) -> Tuple[float, float, float]:
    raw = (hex_color or "").strip().lstrip("#")
    if len(raw) == 3:
        raw = "".join(ch * 2 for ch in raw)
    if len(raw) != 6:
        return fallback
    try:
        return (int(raw[0:2], 16) / 255.0, int(raw[2:4], 16) / 255.0, int(raw[4:6], 16) / 255.0)
    except ValueError:
        return fallback


def _beveled_rect(cr: cairo.Context, x: float, y: float, w: float, h: float, cut: float = 5.0) -> None:
    c = max(0.0, min(cut, w * 0.4, h * 0.4))
    cr.new_path()
    cr.move_to(x + c, y)
    cr.line_to(x + w, y)
    cr.line_to(x + w, y + h - c)
    cr.line_to(x + w - c, y + h)
    cr.line_to(x, y + h)
    cr.line_to(x, y + c)
    cr.close_path()


class CyberSwitch(Gtk.DrawingArea):
    """Interrupteur Cyberpunk angulaire avec flash cinétique 150 ms (0 % CPU au repos)."""

    __gsignals__ = {
        "toggled": (GObject.SignalFlags.RUN_FIRST, None, (bool,)),
    }

    def __init__(
        self,
        active: bool = False,
        accent_hex: str = "#38bdf8",
        secondary_hex: str = "#ff4b2b",
        width: int = 58,
        height: int = 24,
    ) -> None:
        super().__init__()
        self._active: bool = bool(active)
        self._pos: float = 1.0 if self._active else 0.0
        self._pos_from: float = self._pos
        self._anim_start: float = 0.0
        self._anim_id: int = 0
        self._hover: bool = False
        self._accent = _hex_rgb01(accent_hex, (0.22, 0.74, 0.97))
        self._secondary = _hex_rgb01(secondary_hex, (1.0, 0.29, 0.17))
        self._toggled_cbs: List[Callable[[Any, Any], Any]] = []

        self.set_size_request(width, height)
        self.set_valign(Gtk.Align.CENTER)
        self.set_halign(Gtk.Align.END)
        self.set_can_focus(True)
        self.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.ENTER_NOTIFY_MASK
            | Gdk.EventMask.LEAVE_NOTIFY_MASK
            | Gdk.EventMask.KEY_PRESS_MASK
            | Gdk.EventMask.FOCUS_CHANGE_MASK
        )
        self.connect("draw", self._on_draw)
        self.connect("button-press-event", self._on_press)
        self.connect("enter-notify-event", self._on_enter)
        self.connect("leave-notify-event", self._on_leave)
        self.connect("focus-in-event", lambda *_: (self.queue_draw(), False)[1])
        self.connect("focus-out-event", lambda *_: (self.queue_draw(), False)[1])
        self.connect("key-press-event", self._on_key)
        self.connect("destroy", self._stop_anim)

    def set_theme_colors(self, accent_hex: str, secondary_hex: str = "#ff4b2b") -> None:
        self._accent = _hex_rgb01(accent_hex, self._accent)
        self._secondary = _hex_rgb01(secondary_hex, self._secondary)
        self.queue_draw()

    def get_active(self) -> bool:
        return self._active

    def set_active(self, value: bool, emit: bool = True) -> None:
        nv = bool(value)
        if nv == self._active:
            return
        self._active = nv
        self._pos_from = self._pos
        self._anim_start = time.monotonic()
        self._start_anim()
        if emit:
            self._emit_change()

    def toggle(self) -> None:
        self.set_active(not self._active, emit=True)

    def connect_toggled(self, cb: Callable[[Any, Any], Any]) -> None:
        self._toggled_cbs.append(cb)

    def _emit_change(self) -> None:
        self.emit("toggled", self._active)
        for cb in list(self._toggled_cbs):
            try:
                cb(self, self._active)
            except TypeError:
                cb(self)

    def _stop_anim(self, *_args: Any) -> None:
        if self._anim_id:
            try:
                GLib.source_remove(self._anim_id)
            except Exception:
                pass
            self._anim_id = 0

    def _start_anim(self) -> None:
        if self._anim_id:
            return
        self._anim_id = GLib.timeout_add(16, self._tick_anim)

    def _tick_anim(self) -> bool:
        dur = 0.16
        p = min(1.0, (time.monotonic() - self._anim_start) / dur)
        eased = 1.0 - (1.0 - p) ** 3
        target = 1.0 if self._active else 0.0
        self._pos = self._pos_from + (target - self._pos_from) * eased
        self.queue_draw()
        if p >= 1.0:
            self._pos = target
            self._anim_id = 0
            return False
        return True

    def _on_press(self, _w: Any, ev: Gdk.EventButton) -> bool:
        if getattr(ev, "button", 0) == 1:
            self.grab_focus()
            self.toggle()
            return True
        return False

    def _on_enter(self, *_args: Any) -> bool:
        self._hover = True
        self.queue_draw()
        return False

    def _on_leave(self, *_args: Any) -> bool:
        self._hover = False
        self.queue_draw()
        return False

    def _on_key(self, _w: Any, ev: Gdk.EventKey) -> bool:
        kn = Gdk.keyval_name(ev.keyval) or ""
        if kn in ("space", "Return", "KP_Enter"):
            self.toggle()
            return True
        return False

    def _on_draw(self, _w: Gtk.Widget, cr: cairo.Context) -> bool:
        alloc_w = max(44.0, float(self.get_allocated_width()))
        alloc_h = max(20.0, float(self.get_allocated_height()))
        pad = 2.0
        w = alloc_w - pad * 2.0
        h = alloc_h - pad * 2.0
        ar, ag, ab = self._accent
        p = self._pos
        burst = 0.0
        if self._anim_id:
            el = min(1.0, (time.monotonic() - self._anim_start) / 0.16)
            burst = max(0.0, 1.0 - el)

        # Rail biseauté Cyberpunk
        _beveled_rect(cr, pad, pad, w, h, cut=5.0)
        cr.set_source_rgba(ar * 0.14 * p + 0.04, ag * 0.14 * p + 0.05, ab * 0.14 * p + 0.07, 0.96)
        cr.fill_preserve()
        focused = self.has_focus()
        border_alpha = 0.98 if focused else (0.35 + 0.58 * p + (0.15 if self._hover else 0.0))
        cr.set_source_rgba(ar if (p > 0.2 or focused) else 0.55, ag if (p > 0.2 or focused) else 0.60, ab if (p > 0.2 or focused) else 0.68, min(1.0, border_alpha))
        cr.set_line_width(1.7 if focused else (1.2 if self._hover else 1.0))
        cr.stroke()

        # Micro-étiquette OFF / ON
        cr.select_font_face("JetBrains Mono", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        cr.set_font_size(8.0)
        if p > 0.55:
            cr.set_source_rgba(ar, ag, ab, 0.92)
            cr.move_to(pad + 6.0, pad + h * 0.5 + 3.0)
            cr.show_text("ON")
        else:
            cr.set_source_rgba(0.58, 0.64, 0.72, 0.72)
            cr.move_to(pad + w - 21.0, pad + h * 0.5 + 3.0)
            cr.show_text("OFF")

        # Curseur carré biseauté glissant
        knob_w = max(14.0, h - 4.0)
        knob_h = h - 6.0
        kx = pad + 3.0 + p * (w - knob_w - 6.0)
        ky = pad + 3.0
        _beveled_rect(cr, kx, ky, knob_w, knob_h, cut=3.0)
        if p > 0.5:
            cr.set_source_rgba(ar, ag, ab, 0.95)
        else:
            cr.set_source_rgba(0.62, 0.67, 0.74, 0.85)
        cr.fill()

        # Encoche centrale lumineuse sur le curseur
        cr.set_source_rgba(0.03, 0.04, 0.06, 0.9)
        cr.rectangle(kx + knob_w * 0.5 - 1.0, ky + 3.0, 2.0, knob_h - 6.0)
        cr.fill()

        # Flash cinétique radial (disparaît à 150 ms -> 0 % CPU au repos)
        if burst > 0.02:
            sr, sg, sb = self._accent if self._active else self._secondary
            cr.set_source_rgba(sr, sg, sb, burst * 0.75)
            cr.set_line_width(1.2)
            ex = (1.0 - burst) * 5.0
            _beveled_rect(cr, pad - ex * 0.4, pad - ex * 0.3, w + ex * 0.8, h + ex * 0.6, cut=5.0)
            cr.stroke()
        return False


class SegmentedSlider(Gtk.DrawingArea):
    """Barre / curseur segmenté en blocs carrés LED cliquable et glissable (0 % CPU au repos)."""

    __gsignals__ = {
        "value-changed": (GObject.SignalFlags.RUN_FIRST, None, (float,)),
    }

    def __init__(
        self,
        min_val: float = 0.0,
        max_val: float = 100.0,
        step: float = 1.0,
        value: float = 50.0,
        segments: int = 20,
        accent_hex: str = "#38bdf8",
        secondary_hex: str = "#ff4b2b",
        interactive: bool = True,
        height: int = 22,
        warn_above: Optional[float] = None,
    ) -> None:
        super().__init__()
        self._min = float(min_val)
        self._max = max(self._min + 1e-6, float(max_val))
        self._step = max(1e-4, float(step))
        self._value = self._clamp(value)
        self._segments = max(4, int(segments))
        self._accent = _hex_rgb01(accent_hex, (0.22, 0.74, 0.97))
        self._secondary = _hex_rgb01(secondary_hex, (1.0, 0.29, 0.17))
        self._interactive = bool(interactive)
        self._warn_above = warn_above
        self._dragging = False
        self._hover_idx: int = -1
        self._flash_idx: int = -1
        self._flash_start: float = 0.0
        self._flash_id: int = 0
        self._cbs: List[Callable[[Any], Any]] = []

        self.set_size_request(110, height)
        self.set_hexpand(True)
        self.set_valign(Gtk.Align.CENTER)
        if self._interactive:
            self.set_can_focus(True)
            self.add_events(
                Gdk.EventMask.BUTTON_PRESS_MASK
                | Gdk.EventMask.BUTTON_RELEASE_MASK
                | Gdk.EventMask.POINTER_MOTION_MASK
                | Gdk.EventMask.LEAVE_NOTIFY_MASK
                | Gdk.EventMask.SCROLL_MASK
                | Gdk.EventMask.KEY_PRESS_MASK
                | Gdk.EventMask.FOCUS_CHANGE_MASK
            )
            self.connect("button-press-event", self._on_press)
            self.connect("button-release-event", self._on_release)
            self.connect("motion-notify-event", self._on_motion)
            self.connect("leave-notify-event", self._on_leave)
            self.connect("scroll-event", self._on_scroll)
            self.connect("key-press-event", self._on_key)
            self.connect("focus-in-event", lambda *_: (self.queue_draw(), False)[1])
            self.connect("focus-out-event", lambda *_: (self.queue_draw(), False)[1])
        self.connect("draw", self._on_draw)
        self.connect("destroy", self._stop_flash)

    def _clamp(self, v: float) -> float:
        cl = max(self._min, min(self._max, float(v)))
        snapped = round((cl - self._min) / self._step) * self._step + self._min
        return max(self._min, min(self._max, snapped))

    def set_theme_colors(self, accent_hex: str, secondary_hex: str = "#ff4b2b") -> None:
        self._accent = _hex_rgb01(accent_hex, self._accent)
        self._secondary = _hex_rgb01(secondary_hex, self._secondary)
        self.queue_draw()

    def set_range(self, min_val: float, max_val: float) -> None:
        self._min = float(min_val)
        self._max = max(self._min + 1e-6, float(max_val))
        self._value = self._clamp(self._value)
        self.queue_draw()

    def get_value(self) -> float:
        return self._value

    def set_value(self, value: float, emit: bool = False) -> None:
        nv = self._clamp(value)
        changed = abs(nv - self._value) > 1e-5
        self._value = nv
        self.queue_draw()
        if changed and emit:
            self._emit_changed()

    def connect_changed(self, cb: Callable[[Any], Any]) -> None:
        self._cbs.append(cb)

    def _emit_changed(self) -> None:
        self.emit("value-changed", self._value)
        for cb in list(self._cbs):
            cb(self)

    def _trigger_flash(self, seg_idx: int) -> None:
        self._flash_idx = seg_idx
        self._flash_start = time.monotonic()
        if not self._flash_id:
            self._flash_id = GLib.timeout_add(18, self._tick_flash)

    def _stop_flash(self, *_args: Any) -> None:
        if self._flash_id:
            try:
                GLib.source_remove(self._flash_id)
            except Exception:
                pass
            self._flash_id = 0

    def _tick_flash(self) -> bool:
        if (time.monotonic() - self._flash_start) >= 0.16:
            self._flash_id = 0
            self._flash_idx = -1
            self.queue_draw()
            return False
        self.queue_draw()
        return True

    def _x_to_value(self, x: float) -> float:
        w = max(10.0, float(self.get_allocated_width()) - 4.0)
        frac = max(0.0, min(1.0, (x - 2.0) / w))
        return self._clamp(self._min + frac * (self._max - self._min))

    def _x_to_seg(self, x: float) -> int:
        w = max(10.0, float(self.get_allocated_width()) - 4.0)
        frac = max(0.0, min(0.9999, (x - 2.0) / w))
        return int(frac * self._segments)

    def _on_press(self, _w: Any, ev: Gdk.EventButton) -> bool:
        if getattr(ev, "button", 0) != 1:
            return False
        self.grab_focus()
        self._dragging = True
        nv = self._x_to_value(float(ev.x))
        if abs(nv - self._value) > 1e-5:
            self._value = nv
            self._trigger_flash(self._x_to_seg(float(ev.x)))
            self._emit_changed()
        else:
            self._trigger_flash(self._x_to_seg(float(ev.x)))
        self.queue_draw()
        return True

    def _on_release(self, *_args: Any) -> bool:
        self._dragging = False
        return False

    def _on_motion(self, _w: Any, ev: Gdk.EventMotion) -> bool:
        self._hover_idx = self._x_to_seg(float(ev.x))
        if self._dragging and (getattr(ev, "state", 0) & Gdk.ModifierType.BUTTON1_MASK):
            nv = self._x_to_value(float(ev.x))
            if abs(nv - self._value) > 1e-5:
                self._value = nv
                self._flash_idx = self._hover_idx
                self._flash_start = time.monotonic()
                self._emit_changed()
        self.queue_draw()
        return False

    def _on_leave(self, *_args: Any) -> bool:
        self._hover_idx = -1
        self.queue_draw()
        return False

    def _on_key(self, _w: Any, ev: Gdk.EventKey) -> bool:
        kn = Gdk.keyval_name(ev.keyval) or ""
        step = max(self._step, (self._max - self._min) / max(10.0, float(self._segments)))
        if kn in ("Left", "KP_Left"):
            self.set_value(self._value - step, emit=True)
            self._trigger_flash(max(0, int(((self._value - self._min) / (self._max - self._min)) * (self._segments - 1))))
            return True
        if kn in ("Right", "KP_Right"):
            self.set_value(self._value + step, emit=True)
            self._trigger_flash(min(self._segments - 1, int(((self._value - self._min) / (self._max - self._min)) * (self._segments - 1))))
            return True
        if kn == "Home":
            self.set_value(self._min, emit=True)
            return True
        if kn == "End":
            self.set_value(self._max, emit=True)
            return True
        return False

    def _on_scroll(self, _w: Any, ev: Gdk.EventScroll) -> bool:
        delta = (self._max - self._min) / max(10.0, float(self._segments))
        if ev.direction == Gdk.ScrollDirection.UP:
            self.set_value(self._value + delta, emit=True)
            self._trigger_flash(int(((self._value - self._min) / (self._max - self._min)) * (self._segments - 1)))
            return True
        if ev.direction == Gdk.ScrollDirection.DOWN:
            self.set_value(self._value - delta, emit=True)
            return True
        return False

    def _on_draw(self, _w: Gtk.Widget, cr: cairo.Context) -> bool:
        w = max(20.0, float(self.get_allocated_width()))
        h = max(12.0, float(self.get_allocated_height()))
        gap = 3.0
        n = self._segments
        pad_x = 2.0
        seg_w = max(2.0, (w - pad_x * 2.0 - gap * (n - 1)) / n)
        seg_h = max(6.0, h - 8.0)
        y = (h - seg_h) * 0.5
        frac = (self._value - self._min) / (self._max - self._min)
        active_n = int(round(frac * n))
        ar, ag, ab = self._accent
        sr, sg, sb = self._secondary

        flash_p = 0.0
        if self._flash_id and self._flash_idx >= 0:
            flash_p = max(0.0, 1.0 - (time.monotonic() - self._flash_start) / 0.16)

        for i in range(n):
            sx = pad_x + i * (seg_w + gap)
            is_on = i < active_n
            seg_val = self._min + ((i + 1) / n) * (self._max - self._min)
            is_warn = self._warn_above is not None and seg_val > self._warn_above

            if is_on:
                r, g, b = (sr, sg, sb) if is_warn else (ar, ag, ab)
                alpha = 0.92 if (i == active_n - 1) else 0.78
                if i == self._flash_idx and flash_p > 0.01:
                    alpha = min(1.0, alpha + 0.22 * flash_p)
                    cr.set_source_rgba(r, g, b, alpha)
                    cr.rectangle(sx, y - 2.0 * flash_p, seg_w, seg_h + 4.0 * flash_p)
                else:
                    cr.set_source_rgba(r, g, b, alpha)
                    cr.rectangle(sx, y, seg_w, seg_h)
                cr.fill()
            else:
                cr.set_source_rgba(0.32, 0.37, 0.45, 0.28 if i != self._hover_idx else 0.55)
                cr.rectangle(sx, y + 1.0, seg_w, seg_h - 2.0)
                cr.fill()
                cr.set_source_rgba(ar, ag, ab, 0.14 if i != self._hover_idx else 0.42)
                cr.set_line_width(0.8)
                cr.rectangle(sx + 0.4, y + 1.4, max(1.0, seg_w - 0.8), max(1.0, seg_h - 2.8))
                cr.stroke()
        if self.has_focus():
            cr.set_source_rgba(ar, ag, ab, 0.88)
            cr.set_line_width(1.2)
            cr.rectangle(0.6, 0.6, max(4.0, w - 1.2), max(4.0, h - 1.2))
            cr.stroke()
        return False


class TacticalCalendar(Gtk.Box):
    """Calendrier mensuel aéré et futuriste remplaçant `Gtk.Calendar` compact."""

    def __init__(self, on_day_selected: Optional[Callable[[], None]] = None, on_month_changed: Optional[Callable[[], None]] = None) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        now = datetime.now()
        self._year = now.year
        self._month = now.month  # 1..12
        self._day = now.day
        self._marks: Set[int] = set()
        self._day_cbs: List[Callable[[], None]] = [on_day_selected] if on_day_selected else []
        self._month_cbs: List[Callable[[], None]] = [on_month_changed] if on_month_changed else []
        self._day_btns: Dict[int, Gtk.Button] = {}
        self._day_dot_lbls: Dict[int, Gtk.Label] = {}

        # En-tête mois / année avec navigation nette
        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        b_prev = Gtk.Button(label="◀")
        b_prev.get_style_context().add_class("pk-tag")
        b_prev.connect("clicked", lambda *_: self._shift_month(-1))
        hdr.pack_start(b_prev, False, False, 0)

        self.lbl_month = Gtk.Label(label="", xalign=0.5)
        self.lbl_month.get_style_context().add_class("pk-section-title")
        hdr.pack_start(self.lbl_month, True, True, 0)

        b_next = Gtk.Button(label="▶")
        b_next.get_style_context().add_class("pk-tag")
        b_next.connect("clicked", lambda *_: self._shift_month(1))
        hdr.pack_end(b_next, False, False, 0)
        self.pack_start(hdr, False, False, 2)

        # Jours de la semaine espacés
        wk_row = Gtk.Grid()
        wk_row.set_column_homogeneous(True)
        wk_row.set_column_spacing(4)
        for ci, wn in enumerate(_FR_WEEKDAYS):
            lbl = Gtk.Label(label=wn, xalign=0.5)
            lbl.get_style_context().add_class("pk-muted")
            wk_row.attach(lbl, ci, 0, 1, 1)
        self.pack_start(wk_row, False, False, 0)

        # Grille des jours (6x7 généreuse)
        self.grid = Gtk.Grid()
        self.grid.set_column_homogeneous(True)
        self.grid.set_row_homogeneous(True)
        self.grid.set_column_spacing(4)
        self.grid.set_row_spacing(6)
        self.pack_start(self.grid, True, True, 0)
        self._rebuild_grid()

    def connect(self, signal_name: str, handler: Callable[..., Any], *args: Any) -> Any:  # type: ignore[override]
        if signal_name == "day-selected":
            self._day_cbs.append(lambda: handler(self, *args))
            return len(self._day_cbs)
        if signal_name == "month-changed":
            self._month_cbs.append(lambda: handler(self, *args))
            return len(self._month_cbs)
        return super().connect(signal_name, handler, *args)

    def get_date(self) -> Tuple[int, int, int]:
        """Retourne `(year, month_0_based, day)` compatible avec `Gtk.Calendar`."""
        return (self._year, self._month - 1, self._day)

    def select_month(self, month_zero_based: int, year: int) -> None:
        m = max(1, min(12, int(month_zero_based) + 1))
        y = max(1970, min(2100, int(year)))
        changed = (m != self._month or y != self._year)
        self._year, self._month = y, m
        max_d = calendar.monthrange(self._year, self._month)[1]
        self._day = min(self._day, max_d)
        self._rebuild_grid()
        if changed:
            for cb in list(self._month_cbs):
                cb()

    def select_day(self, day: int) -> None:
        max_d = calendar.monthrange(self._year, self._month)[1]
        self._day = max(1, min(max_d, int(day)))
        self._rebuild_grid()
        for cb in list(self._day_cbs):
            cb()

    def mark_day(self, day: int) -> None:
        self._marks.add(int(day))
        self._update_btn_labels()

    def clear_marks(self) -> None:
        self._marks.clear()
        self._update_btn_labels()

    def _shift_month(self, delta: int) -> None:
        m = self._month + delta
        y = self._year
        if m < 1:
            m, y = 12, y - 1
        elif m > 12:
            m, y = 1, y + 1
        self.select_month(m - 1, y)

    def _update_btn_labels(self) -> None:
        today = date.today()
        for d, lbl_dot in self._day_dot_lbls.items():
            is_today = (self._year == today.year and self._month == today.month and d == today.day)
            if d in self._marks:
                lbl_dot.set_text("●")
                lbl_dot.set_opacity(1.0)
            elif is_today:
                lbl_dot.set_text("─")
                lbl_dot.set_opacity(0.85)
            else:
                lbl_dot.set_text(" ")
                lbl_dot.set_opacity(0.0)

    def _rebuild_grid(self) -> None:
        self.lbl_month.set_text(f"{_FR_MONTHS_FULL[self._month - 1].capitalize()} {self._year}")
        for ch in self.grid.get_children():
            self.grid.remove(ch)
        self._day_btns.clear()
        self._day_dot_lbls.clear()

        cal = calendar.Calendar(firstweekday=0)
        today = date.today()
        for ri, week in enumerate(cal.monthdayscalendar(self._year, self._month)):
            for ci, day_num in enumerate(week):
                if day_num == 0:
                    sp = Gtk.Label(label="")
                    self.grid.attach(sp, ci, ri, 1, 1)
                    continue
                is_sel = day_num == self._day
                is_today = (self._year == today.year and self._month == today.month and day_num == today.day)
                cell = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
                cell.set_halign(Gtk.Align.CENTER)
                cell.set_valign(Gtk.Align.CENTER)
                lbl_num = Gtk.Label(label=f"{day_num}")
                lbl_dot = Gtk.Label(label="●" if day_num in self._marks else ("─" if is_today else " "))
                lbl_dot.set_opacity(1.0 if day_num in self._marks else (0.85 if is_today else 0.0))
                cell.pack_start(lbl_num, False, False, 0)
                cell.pack_start(lbl_dot, False, False, 0)
                b = Gtk.Button()
                b.add(cell)
                b.set_size_request(40, 38)
                b.set_can_focus(False)
                ctx = b.get_style_context()
                ctx.add_class("pk-tag-active" if is_sel else ("pk-ghost-active" if is_today else "pk-tag"))
                b.connect("clicked", lambda *_a, dn=day_num: self.select_day(dn))
                self._day_btns[day_num] = b
                self._day_dot_lbls[day_num] = lbl_dot
                self.grid.attach(b, ci, ri, 1, 1)
        self.grid.show_all()


class SecondBrainCanvas(Gtk.DrawingArea):
    """
    Visualiseur Orbital Second Cerveau façon Neomas / Jarvis.
    0 % CPU au repos : n'anime qu'en cours de réflexion IA (`set_working(True)`) ou sur pulse court.
    """

    def __init__(self, accent_hex: str = "#38bdf8", secondary_hex: str = "#ff4b2b") -> None:
        super().__init__()
        self._accent = _hex_rgb01(accent_hex, (0.22, 0.74, 0.97))
        self._secondary = _hex_rgb01(secondary_hex, (1.0, 0.29, 0.17))
        self._working = False
        self._active_node = "CORE"
        self._status_label = "IDLE // EN VEILLE"
        self._phase = 0.0
        self._anim_id = 0
        self._pulse_until = 0.0
        self._nodes: List[Dict[str, Any]] = [
            {"id": "YOU", "label": "YOU", "orbit": 0.0, "ang": 0.0, "rad": 14.0},
            {"id": "CORE", "label": "CORE", "orbit": 0.28, "ang": -0.5, "rad": 11.0},
            {"id": "SWARM", "label": "SWARM", "orbit": 0.44, "ang": 0.7, "rad": 9.0},
            {"id": "TOOLS", "label": "TOOLS", "orbit": 0.42, "ang": 2.3, "rad": 9.0},
            {"id": "FILES", "label": "FILES", "orbit": 0.48, "ang": 3.8, "rad": 9.0},
            {"id": "VOICE", "label": "VOICE", "orbit": 0.34, "ang": 5.1, "rad": 8.5},
        ]
        self.set_size_request(-1, 142)
        self.connect("draw", self._on_draw)
        self.connect("destroy", self._stop_anim)

    def set_theme_colors(self, accent_hex: str, secondary_hex: str = "#ff4b2b") -> None:
        self._accent = _hex_rgb01(accent_hex, self._accent)
        self._secondary = _hex_rgb01(secondary_hex, self._secondary)
        self.queue_draw()

    def set_working(self, working: bool, active_node: str = "CORE", status: str = "") -> None:
        self._working = bool(working)
        if active_node:
            self._active_node = active_node.upper()
        if status:
            self._status_label = status[:34].upper()
        elif self._working:
            self._status_label = f"ACTIVE // {self._active_node}"
        else:
            self._status_label = "IDLE // SYNCHRONISÉ"
        self._pulse_until = time.monotonic() + (9999.0 if self._working else 0.45)
        self._ensure_anim()
        self.queue_draw()

    def _stop_anim(self, *_args: Any) -> None:
        if self._anim_id:
            try:
                GLib.source_remove(self._anim_id)
            except Exception:
                pass
            self._anim_id = 0

    def _ensure_anim(self) -> None:
        if not self._anim_id:
            self._anim_id = GLib.timeout_add(33, self._tick)

    def _tick(self) -> bool:
        self._phase += 0.055 if self._working else 0.03
        self.queue_draw()
        if not self._working and time.monotonic() >= self._pulse_until:
            self._anim_id = 0
            return False
        return True

    def _on_draw(self, _w: Gtk.Widget, cr: cairo.Context) -> bool:
        w = max(80.0, float(self.get_allocated_width()))
        h = max(80.0, float(self.get_allocated_height()))
        cx, cy = w * 0.5, h * 0.52
        rx_max, ry_max = w * 0.44, h * 0.40
        ar, ag, ab = self._accent
        sr, sg, sb = self._secondary

        # Fond obsidienne + réticules aux coins
        cr.set_source_rgba(0.02, 0.03, 0.05, 0.94)
        cr.rectangle(0, 0, w, h)
        cr.fill()
        cr.set_source_rgba(ar, ag, ab, 0.28)
        cr.set_line_width(1.0)
        for x, y, dx, dy in (
            (8, 8, 8, 8),
            (w - 8, 8, -8, 8),
            (8, h - 8, 8, -8),
            (w - 8, h - 8, -8, -8),
        ):
            cr.move_to(x, y)
            cr.line_to(x + dx, y)
            cr.move_to(x, y)
            cr.line_to(x, y + dy)
        cr.stroke()

        # Orbites isométriques subtiles
        cr.set_line_width(0.8)
        for frac in (0.28, 0.42, 0.48):
            cr.save()
            cr.translate(cx, cy)
            cr.scale(1.0, (ry_max / max(1.0, rx_max)))
            cr.set_source_rgba(ar, ag, ab, 0.14)
            cr.arc(0, 0, rx_max * (frac / 0.48), 0, math.tau)
            cr.stroke()
            cr.restore()

        pts: Dict[str, Tuple[float, float]] = {}
        for n in self._nodes:
            if n["orbit"] <= 0.0:
                pts[n["id"]] = (cx, cy)
            else:
                speed = 0.7 / max(0.2, n["orbit"])
                ang = n["ang"] + self._phase * speed
                scale = n["orbit"] / 0.48
                pts[n["id"]] = (cx + math.cos(ang) * rx_max * scale, cy + math.sin(ang) * ry_max * scale)

        # Liens synaptiques
        you_x, you_y = pts["YOU"]
        for n in self._nodes:
            nid = n["id"]
            if nid == "YOU":
                continue
            nx, ny = pts[nid]
            is_act = self._working and nid == self._active_node
            cr.set_source_rgba(sr if is_act else ar, sg if is_act else ag, sb if is_act else ab, 0.85 if is_act else 0.25)
            cr.set_line_width(1.6 if is_act else 0.9)
            cr.move_to(you_x, you_y)
            cr.line_to(nx, ny)
            cr.stroke()

        # Nœuds lumineux + labels
        cr.select_font_face("JetBrains Mono", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        cr.set_font_size(8.0)
        for n in self._nodes:
            nid = n["id"]
            nx, ny = pts[nid]
            rad = n["rad"]
            is_act = nid == self._active_node
            r, g, b = (sr, sg, sb) if (is_act and self._working) else (ar, ag, ab)
            if is_act or (nid == "YOU" and self._working):
                pr = rad + 4.0 + ((self._phase * 14.0) % 14.0)
                pa = max(0.0, 0.55 * (1.0 - (pr - rad) / 18.0))
                cr.set_source_rgba(r, g, b, pa)
                cr.set_line_width(1.2)
                cr.arc(nx, ny, pr, 0, math.tau)
                cr.stroke()
            cr.set_source_rgba(0.04, 0.06, 0.09, 0.96)
            cr.arc(nx, ny, rad, 0, math.tau)
            cr.fill_preserve()
            cr.set_source_rgba(r, g, b, 0.95 if (is_act or nid == "YOU") else 0.55)
            cr.set_line_width(1.4 if is_act else 1.0)
            cr.stroke()

            ext = cr.text_extents(n["label"])
            cr.set_source_rgba(0.92, 0.95, 0.98, 0.92 if (is_act or nid == "YOU") else 0.65)
            cr.move_to(nx - ext.width * 0.5 - ext.x_bearing, ny + rad + 10.0)
            cr.show_text(n["label"])

        # Télémétrie en haut gauche
        cr.set_font_size(8.0)
        cr.set_source_rgba(sr if self._working else ar, sg if self._working else ag, sb if self._working else ab, 0.85)
        cr.move_to(14.0, 16.0)
        cr.show_text(f"◈ {self._status_label}")
        return False


def _run_self_test() -> int:
    sw = CyberSwitch(active=False)
    sw.set_active(True, emit=False)
    assert sw.get_active() is True
    sl = SegmentedSlider(0, 100, 1, 40)
    sl.set_value(75, emit=False)
    assert abs(sl.get_value() - 75.0) < 0.01
    cal = TacticalCalendar()
    cal.select_month(11, 2026)
    cal.select_day(19)
    assert cal.get_date() == (2026, 11, 19)
    cal.mark_day(19)
    cal.clear_marks()
    sb = SecondBrainCanvas()
    sb.set_working(True, "SWARM")
    sb.set_working(False, "CORE")
    sb._stop_anim()
    print("WIDGETS SELF-TEST OK")
    return 0


if __name__ == "__main__":
    import sys

    if "--self-test" in sys.argv or "--check" in sys.argv:
        raise SystemExit(_run_self_test())
