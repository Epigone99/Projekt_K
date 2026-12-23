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
from app.pk_widgets import CyberSwitch, TacticalCalendar  # noqa: E402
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


IMPORTANT_CATEGORIES: Tuple[Tuple[str, str, str], ...] = (
    ("event", "◈", "Événement"),
    ("birthday", "◎", "Anniversaire"),
    ("deadline", "◆", "Échéance"),
    ("bill", "◇", "Facture"),
    ("health", "✓", "Santé"),
)
CATEGORY_META: Dict[str, Tuple[str, str]] = {cid: (glyph, label) for cid, glyph, label in IMPORTANT_CATEGORIES}
REMIND_CHOICES: Tuple[int, ...] = (-1, 0, 1, 3, 7)
REMIND_LABELS: Dict[int, str] = {-1: "Aucun", 0: "Jour J", 1: "J-1", 3: "J-3", 7: "J-7"}
REPEAT_CHOICES: Tuple[Tuple[str, str], ...] = (
    ("none", "Une fois"),
    ("monthly", "Mensuel"),
    ("yearly", "Annuel"),
)


def parse_time_input(raw_t: str) -> Tuple[Optional[str], str]:
    """Valide une heure optionnelle `HH:MM` (`""` = journée entière)."""
    clean = (raw_t or "").strip().replace("h", ":").replace("H", ":")
    if not clean:
        return "", ""
    parts = clean.split(":")
    if len(parts) == 1 and parts[0].isdigit():
        hh, mm = int(parts[0]), 0
    elif len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
        hh, mm = int(parts[0]), int(parts[1])
    else:
        return None, "Heure invalide (ex : 14:30)"
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return None, "Heure hors plage (00:00 – 23:59)"
    return f"{hh:02d}:{mm:02d}", ""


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

    @staticmethod
    def _monthly_key(date_key: str) -> Optional[str]:
        parts = str(date_key or "").split("-")
        if len(parts) == 3 and parts[2].isdigit():
            return f"MONTHLY-{int(parts[2]):02d}"
        if str(date_key).startswith("MONTHLY-") and len(parts) == 2 and parts[1].isdigit():
            return f"MONTHLY-{int(parts[1]):02d}"
        return None

    def _day_entries(self, date_key: str) -> List[Tuple[str, int, Dict[str, Any]]]:
        out: List[Tuple[str, int, Dict[str, Any]]] = []
        if not str(date_key).startswith(("ANNUAL-", "MONTHLY-")):
            for i, rec in enumerate(self.events.get(date_key, [])):
                if isinstance(rec, dict):
                    out.append((date_key, i, rec))
        akey = self._annual_key(date_key)
        if akey:
            for i, rec in enumerate(self.events.get(akey, [])):
                if isinstance(rec, dict):
                    out.append((akey, i, rec))
        mkey = self._monthly_key(date_key)
        if mkey:
            for i, rec in enumerate(self.events.get(mkey, [])):
                if isinstance(rec, dict):
                    out.append((mkey, i, rec))
        return out

    def get_day(self, date_key: str) -> List[Dict[str, Any]]:
        parts = str(date_key).split("-")
        yr = parts[0] if (len(parts) == 3 and not str(date_key).startswith(("ANNUAL-", "MONTHLY-"))) else ""
        ym = f"{parts[0]}-{parts[1]}" if len(parts) == 3 and yr else ""
        res: List[Dict[str, Any]] = []
        for skey, sidx, rec in self._day_entries(date_key):
            item = dict(rec)
            is_yearly = skey.startswith("ANNUAL-") or bool(rec.get("yearly", False))
            is_monthly = skey.startswith("MONTHLY-") or str(rec.get("repeat", "")) == "monthly"
            item["yearly"] = is_yearly
            item["repeat"] = "yearly" if is_yearly else ("monthly" if is_monthly else "none")
            item["important"] = bool(rec.get("important", is_yearly or is_monthly))
            item["time_str"] = str(rec.get("time_str") or "")
            item["notes"] = str(rec.get("notes") or "")
            item["category"] = str(rec.get("category") or "event")
            if item["category"] not in CATEGORY_META:
                item["category"] = "event"
            try:
                rem = int(rec.get("remind_days", 1))
            except (TypeError, ValueError):
                rem = 1
            item["remind_days"] = rem if rem in REMIND_CHOICES else 1
            if is_yearly and yr:
                item["done"] = yr in list(rec.get("done_years") or [])
            elif is_monthly and ym:
                item["done"] = ym in list(rec.get("done_months") or [])
            else:
                item["done"] = bool(rec.get("done", False))
            item["_store_key"] = skey
            item["_store_idx"] = sidx
            res.append(item)
        res.sort(key=lambda r: (0 if r["time_str"] else 1, r["time_str"], str(r.get("text", "")).lower()))
        return res

    def add_event(
        self,
        date_key: str,
        text: str,
        yearly: bool = False,
        important: bool = False,
        category: str = "event",
        remind_days: int = 1,
        repeat: Optional[str] = None,
        time_str: str = "",
        notes: str = "",
    ) -> Dict[str, Any]:
        clean = text.strip()
        if not clean:
            raise ValueError("texte vide")
        cat = category if category in CATEGORY_META else "event"
        rem = int(remind_days) if int(remind_days) in REMIND_CHOICES else 1
        rep = str(repeat).lower() if repeat else ("yearly" if yearly else "none")
        if rep not in ("none", "monthly", "yearly"):
            rep = "yearly" if yearly else "none"
        is_yearly = rep == "yearly"
        if is_yearly:
            target_key = self._annual_key(date_key)
            if not target_key:
                raise ValueError(f"date invalide : {date_key}")
        elif rep == "monthly":
            target_key = self._monthly_key(date_key)
            if not target_key:
                raise ValueError(f"date invalide : {date_key}")
        else:
            target_key = date_key
        rec: Dict[str, Any] = {
            "text": clean,
            "done": False,
            "yearly": is_yearly,
            "repeat": rep,
            "important": bool(important or is_yearly or rep == "monthly"),
            "category": cat,
            "remind_days": rem,
            "time_str": (time_str or "").strip(),
            "notes": (notes or "").strip(),
        }
        if is_yearly:
            rec["done_years"] = []
        elif rep == "monthly":
            rec["done_months"] = []
        self.events.setdefault(target_key, []).append(rec)
        self.save()
        return rec

    def update_important_event(
        self,
        store_key: str,
        store_idx: int,
        text: Optional[str] = None,
        category: Optional[str] = None,
        yearly: Optional[bool] = None,
        remind_days: Optional[int] = None,
        date_key: Optional[str] = None,
        repeat: Optional[str] = None,
        important: Optional[bool] = None,
        time_str: Optional[str] = None,
        notes: Optional[str] = None,
    ) -> bool:
        lst = self.events.get(store_key, [])
        if not (0 <= store_idx < len(lst)):
            return False
        rec = dict(lst[store_idx])
        if text is not None:
            clean = text.strip()
            if not clean:
                return False
            rec["text"] = clean
        if category is not None and category in CATEGORY_META:
            rec["category"] = category
        if remind_days is not None and int(remind_days) in REMIND_CHOICES:
            rec["remind_days"] = int(remind_days)
        if time_str is not None:
            rec["time_str"] = time_str.strip()
        if notes is not None:
            rec["notes"] = notes.strip()
        if important is not None:
            rec["important"] = bool(important)

        cur_rep = str(rec.get("repeat") or ("yearly" if store_key.startswith("ANNUAL-") else ("monthly" if store_key.startswith("MONTHLY-") else "none")))
        if repeat is not None and repeat in ("none", "monthly", "yearly"):
            new_rep = repeat
        elif yearly is not None:
            new_rep = "yearly" if yearly else ("none" if cur_rep == "yearly" else cur_rep)
        else:
            new_rep = cur_rep

        base_date = date_key or store_key
        if new_rep == "yearly":
            target_key = self._annual_key(base_date) or self._annual_key(store_key) or store_key
            rec["yearly"] = True
            rec["repeat"] = "yearly"
            rec["important"] = True if important is None else bool(important)
            rec.setdefault("done_years", [])
        elif new_rep == "monthly":
            target_key = self._monthly_key(base_date) or self._monthly_key(store_key) or store_key
            rec["yearly"] = False
            rec["repeat"] = "monthly"
            rec["important"] = True if important is None else bool(important)
            rec.setdefault("done_months", [])
        else:
            rec["yearly"] = False
            rec["repeat"] = "none"
            if date_key and not date_key.startswith(("ANNUAL-", "MONTHLY-")):
                target_key = date_key
            elif store_key.startswith("ANNUAL-"):
                p = store_key.split("-")
                target_key = f"{datetime.now().year:04d}-{p[1]}-{p[2]}" if len(p) == 3 else store_key
            elif store_key.startswith("MONTHLY-"):
                p = store_key.split("-")
                now = datetime.now()
                target_key = f"{now.year:04d}-{now.month:02d}-{p[1]}" if len(p) == 2 else store_key
            else:
                target_key = store_key

        if target_key != store_key:
            lst.pop(store_idx)
            if not lst:
                self.events.pop(store_key, None)
            self.events.setdefault(target_key, []).append(rec)
        else:
            self.events[store_key][store_idx] = rec
        self.save()
        return True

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
            if k.startswith(prefix) or k.startswith(a_prefix) or k.startswith("MONTHLY-"):
                try:
                    days.add(int(k.split("-")[-1]))
                except Exception:
                    pass
        return days

    def list_important_events(self, today: Optional[datetime] = None) -> List[Dict[str, Any]]:
        import calendar as _cal

        ref = (today or datetime.now()).date()
        out: List[Dict[str, Any]] = []
        for skey, evs in self.events.items():
            is_annual = skey.startswith("ANNUAL-")
            is_monthly = skey.startswith("MONTHLY-")
            for sidx, rec in enumerate(evs):
                if not isinstance(rec, dict):
                    continue
                yearly = is_annual or bool(rec.get("yearly", False))
                repeat = "yearly" if yearly else ("monthly" if (is_monthly or str(rec.get("repeat", "")) == "monthly") else "none")
                important = bool(rec.get("important", False)) or yearly or is_monthly
                if not (yearly or is_monthly or important):
                    continue
                parts = skey.split("-")
                days_until = 9999
                label_date = skey
                jump_year, jump_month, jump_day = ref.year, ref.month, ref.day
                try:
                    if is_annual and len(parts) == 3:
                        mm, dd = int(parts[1]), int(parts[2])
                        max_d = _cal.monthrange(ref.year, mm)[1]
                        cand = ref.replace(year=ref.year, month=mm, day=min(dd, max_d))
                        if cand < ref:
                            ny = ref.year + 1
                            cand = ref.replace(year=ny, month=mm, day=min(dd, _cal.monthrange(ny, mm)[1]))
                        days_until = (cand - ref).days
                        label_date = f"{dd:02d}/{mm:02d}"
                        jump_year, jump_month, jump_day = cand.year, cand.month, cand.day
                    elif is_monthly and len(parts) == 2:
                        dd = int(parts[1])
                        max_d = _cal.monthrange(ref.year, ref.month)[1]
                        cand = ref.replace(day=min(dd, max_d))
                        if cand < ref:
                            nm = ref.month + 1
                            ny = ref.year + (1 if nm > 12 else 0)
                            nm = 1 if nm > 12 else nm
                            cand = ref.replace(year=ny, month=nm, day=min(dd, _cal.monthrange(ny, nm)[1]))
                        days_until = (cand - ref).days
                        label_date = f"le {dd:02d}"
                        jump_year, jump_month, jump_day = cand.year, cand.month, cand.day
                    elif len(parts) == 3:
                        yy, mm, dd = int(parts[0]), int(parts[1]), int(parts[2])
                        dt_ev = ref.replace(year=yy, month=mm, day=dd)
                        days_until = (dt_ev - ref).days
                        label_date = f"{dd:02d}/{mm:02d}/{yy:04d}"
                        jump_year, jump_month, jump_day = yy, mm, dd
                except Exception:
                    pass
                cat = str(rec.get("category") or "event")
                if cat not in CATEGORY_META:
                    cat = "event"
                try:
                    rem = int(rec.get("remind_days", 1))
                except (TypeError, ValueError):
                    rem = 1
                out.append(
                    {
                        "store_key": skey,
                        "store_idx": sidx,
                        "text": str(rec.get("text") or ""),
                        "yearly": yearly,
                        "repeat": repeat,
                        "important": important,
                        "category": cat,
                        "remind_days": rem if rem in REMIND_CHOICES else 1,
                        "time_str": str(rec.get("time_str") or ""),
                        "notes": str(rec.get("notes") or ""),
                        "days_until": days_until,
                        "label_date": label_date,
                        "jump_ymd": (jump_year, jump_month, jump_day),
                    }
                )
        out.sort(key=lambda x: (0 if x["days_until"] >= 0 else 1, abs(x["days_until"]), x["time_str"], x["text"].lower()))
        return out

    def upcoming_reminders(self, today: Optional[datetime] = None) -> List[Dict[str, Any]]:
        """Retourne les dates importantes dont l'échéance entre dans leur fenêtre de rappel."""
        return [
            it
            for it in self.list_important_events(today=today)
            if int(it.get("remind_days", 1)) >= 0 and 0 <= int(it["days_until"]) <= int(it.get("remind_days", 1))
        ]


def parse_important_date_input(raw_d: str, fallback_key: str, ref_year: Optional[int] = None) -> Tuple[Optional[str], str]:
    """Valide une saisie JJ/MM ou JJ/MM/AAAA (ou AAAA-MM-JJ) et retourne `(date_key, erreur)`."""
    clean = (raw_d or "").strip()
    if not clean:
        return fallback_key, ""
    yr_now = int(ref_year or datetime.now().year)
    sep = "/" if "/" in clean else "-"
    parts = [p.strip() for p in clean.split(sep) if p.strip()]
    try:
        if len(parts) == 2:
            dd, mm = int(parts[0]), int(parts[1])
            yy = yr_now
        elif len(parts) == 3:
            if len(parts[0]) == 4:
                yy, mm, dd = int(parts[0]), int(parts[1]), int(parts[2])
            else:
                dd, mm, yy = int(parts[0]), int(parts[1]), int(parts[2])
        else:
            return None, "Format attendu : JJ/MM ou JJ/MM/AAAA"
        # Valider le jour réel (accepte 29/02 même hors année bissextile)
        chk_y = yy if not (mm == 2 and dd == 29 and len(parts) == 2) else 2024
        datetime(chk_y, mm, dd)
        return f"{yy:04d}-{mm:02d}-{dd:02d}", ""
    except ValueError:
        return None, f"Date invalide : {clean}"


def check_and_notify_reminders(store: Optional[CalendarStore] = None, force: bool = False) -> int:
    """Envoie une notification bureau par échéance proche (max 1×/jour sauf `force=True`)."""
    st = store or CalendarStore()
    due = st.upcoming_reminders()
    if not due:
        return 0
    if os.environ.get("PROJECT_K_DRY_RUN") == "1":
        return len(due)
    today_tag = datetime.now().strftime("%Y-%m-%d")
    stamp = Path.home() / ".cache" / "project_k" / "clock_reminders_last.txt"
    if not force:
        try:
            if stamp.is_file() and stamp.read_text(encoding="utf-8").strip() == today_tag:
                return 0
        except OSError:
            pass
    notify_py = PROJECT_ROOT / "overlay-os" / "notify" / "pk-notify.py"
    sent = 0
    if notify_py.is_file():
        import subprocess

        for it in due[:5]:
            du = int(it["days_until"])
            when = "Aujourd'hui" if du == 0 else ("Demain" if du == 1 else f"Dans {du} jours")
            glyph, cat_lbl = CATEGORY_META.get(str(it.get("category", "event")), ("◈", "Événement"))
            subprocess.Popen(
                [
                    sys.executable,
                    str(notify_py),
                    "--send",
                    f"{glyph} {cat_lbl} — {when}",
                    f"{it['label_date']} · {it['text']}",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            sent += 1
    try:
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text(today_tag, encoding="utf-8")
    except OSError:
        pass
    return sent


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
        if keyname == "Escape" and hasattr(self, "stack") and self.stack.get_visible_child_name() == "editor":
            self._close_event_editor()
            return True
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
        self._build_event_editor_page()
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
        day_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.lbl_day_title = Gtk.Label(label="MÉMOS DU JOUR", xalign=0)
        self.lbl_day_title.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_day_title.set_max_width_chars(18)
        self.lbl_day_title.get_style_context().add_class("pk-section-title")
        day_hdr.pack_start(self.lbl_day_title, True, True, 0)

        self.btn_cal_new = Gtk.Button(label="+ Créer")
        self.btn_cal_new.get_style_context().add_class("pk-tag-active")
        self.btn_cal_new.set_tooltip_text("Créer un événement ou rappel (date, heure, répétition, catégorie, alerte)")
        self.btn_cal_new.connect("clicked", lambda *_: self.open_event_editor(default_important=False, return_tab="cal"))
        day_hdr.pack_end(self.btn_cal_new, False, False, 0)
        right.pack_start(day_hdr, False, False, 0)

        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.events_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        sc.add(self.events_box)
        right.pack_start(sc, True, True, 0)

        page.pack_start(right, True, True, 0)
        self.stack.add_named(page, "cal")
        self._mark_calendar_days()
        self._refresh_day_events()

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
        try:
            dt_d = datetime.strptime(dkey, "%Y-%m-%d")
            self.lbl_day_title.set_text(dt_d.strftime("%d/%m/%Y"))
        except ValueError:
            self.lbl_day_title.set_text(dkey)
        for ch in self.events_box.get_children():
            self.events_box.remove(ch)
        evs = self.store.get_day(dkey)
        if not evs:
            lbl = Gtk.Label(label="Aucun événement. Clique sur « + Créer ».", xalign=0)
            lbl.set_ellipsize(Pango.EllipsizeMode.END)
            lbl.set_max_width_chars(24)
            lbl.get_style_context().add_class("pk-muted")
            self.events_box.pack_start(lbl, False, False, 6)
        else:
            for idx, rec in enumerate(evs):
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                row.get_style_context().add_class("pk-row-file")
                gl, _clbl = CATEGORY_META.get(str(rec.get("category", "event")), ("◈", "Événement"))
                t_pre = f"{rec['time_str']} · " if rec.get("time_str") else ""
                cb = Gtk.CheckButton(label=f"{t_pre}{gl} {rec.get('text', '')}")
                cb.set_active(bool(rec.get("done", False)))
                cb.connect("toggled", lambda *_, dk=dkey, i=idx: (self.store.toggle_event(dk, i), self._refresh_day_events()))
                row.pack_start(cb, True, True, 0)
                if rec.get("repeat") in ("yearly", "monthly"):
                    bdg = Gtk.Label(label="↻ ANNUEL" if rec.get("repeat") == "yearly" else "↻ MENSUEL")
                    bdg.get_style_context().add_class("pk-badge-dir")
                    row.pack_start(bdg, False, False, 0)
                b_ed = Gtk.Button(label="✎")
                b_ed.get_style_context().add_class("pk-ghost")
                b_ed.set_tooltip_text("Modifier les paramètres")
                b_ed.connect(
                    "clicked",
                    lambda *_, r=rec, dk=dkey: self.open_event_editor(
                        edit_record={
                            "store_key": r["_store_key"],
                            "store_idx": r["_store_idx"],
                            "text": r.get("text", ""),
                            "date_key": dk,
                            "time_str": r.get("time_str", ""),
                            "notes": r.get("notes", ""),
                            "category": r.get("category", "event"),
                            "repeat": r.get("repeat", "none"),
                            "remind_days": int(r.get("remind_days", 1)),
                            "important": bool(r.get("important", False)),
                        },
                        return_tab="cal",
                    ),
                )
                row.pack_start(b_ed, False, False, 0)
                bx = Gtk.Button(label="×")
                bx.get_style_context().add_class("pk-ghost")
                bx.set_tooltip_text("Supprimer")
                bx.connect("clicked", lambda *_, dk=dkey, i=idx: (self.store.remove_event(dk, i), self._mark_calendar_days(), self._refresh_day_events(), self._refresh_important_events()))
                row.pack_end(bx, False, False, 0)
                self.events_box.pack_start(row, False, False, 0)
        self.events_box.show_all()

    # ── Onglet 2 : Dates importantes & Mémos annuels ─────────────────────
    def _build_important_page(self) -> None:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        sec.get_style_context().add_class("pk-settings-section")

        hdr_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        hdr = Gtk.Label(label="★ DATES IMPORTANTES", xalign=0)
        hdr.get_style_context().add_class("pk-section-title")
        hdr_row.pack_start(hdr, True, True, 0)
        self.lbl_imp_summary = Gtk.Label(label="", xalign=1)
        self.lbl_imp_summary.get_style_context().add_class("pk-muted")
        hdr_row.pack_start(self.lbl_imp_summary, False, False, 4)

        self.btn_imp_new = Gtk.Button(label="+ Créer")
        self.btn_imp_new.get_style_context().add_class("pk-tag-active")
        self.btn_imp_new.set_tooltip_text("Créer une date importante avec tous ses paramètres")
        self.btn_imp_new.connect("clicked", lambda *_: self.open_event_editor(default_important=True, return_tab="imp"))
        hdr_row.pack_end(self.btn_imp_new, False, False, 0)
        sec.pack_start(hdr_row, False, False, 0)

        self._imp_filter_cat = "all"
        self._imp_filter_btns: Dict[str, Gtk.Button] = {}
        flt_row = Gtk.FlowBox()
        flt_row.set_selection_mode(Gtk.SelectionMode.NONE)
        flt_row.set_max_children_per_line(6)
        flt_row.set_row_spacing(4)
        flt_row.set_column_spacing(4)
        for fid, flbl in (("all", "Tout"),) + tuple((cid, f"{gl} {lbl}") for cid, gl, lbl in IMPORTANT_CATEGORIES):
            bf = Gtk.Button(label=flbl)
            bf.get_style_context().add_class("pk-tag-active" if fid == "all" else "pk-tag")
            bf.set_can_focus(False)
            bf.connect("clicked", lambda *_, fc=fid: self._set_imp_filter(fc))
            flt_row.add(bf)
            self._imp_filter_btns[fid] = bf
        sec.pack_start(flt_row, False, False, 0)

        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.imp_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        sc.add(self.imp_box)
        sec.pack_start(sc, True, True, 0)

        page.pack_start(sec, True, True, 0)
        self.stack.add_named(page, "imp")
        self._refresh_important_events()
        check_and_notify_reminders(self.store)

    # ── Feuille unifiée « Paramètres d'événement » (style GNOME/Google Calendar) ──
    def _build_event_editor_page(self) -> None:
        self._ed_edit_target: Optional[Tuple[str, int]] = None
        self._ed_return_tab = "cal"
        self._ed_cat = "event"
        self._ed_repeat = "none"
        self._ed_remind_days = 1

        _tc = self.theme_engine.get_active_theme()["colors"]
        _ac = _tc.get("accent", "#f4f4f5")
        _sc = _tc.get("accent_secondary", "#71717a")

        sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        sec.get_style_context().add_class("pk-settings-section")

        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.lbl_ed_title = Gtk.Label(label="NOUVEL ÉVÉNEMENT", xalign=0)
        self.lbl_ed_title.get_style_context().add_class("pk-section-title")
        hdr.pack_start(self.lbl_ed_title, True, True, 0)
        btn_ed_cancel_top = Gtk.Button(label="← Retour")
        btn_ed_cancel_top.get_style_context().add_class("pk-tag")
        btn_ed_cancel_top.connect("clicked", lambda *_: self._close_event_editor())
        hdr.pack_end(btn_ed_cancel_top, False, False, 0)
        sec.pack_start(hdr, False, False, 0)

        self.entry_ed_title = Gtk.Entry()
        self.entry_ed_title.set_placeholder_text("Titre (ex : Anniversaire Léa, Rendez-vous, Loyer...)")
        self.entry_ed_title.get_style_context().add_class("pk-minimal-entry")
        self.entry_ed_title.connect("activate", lambda *_: self._save_event_editor())
        sec.pack_start(self.entry_ed_title, False, False, 0)

        dt_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        dt_row.pack_start(Gtk.Label(label="Date :", xalign=0), False, False, 0)
        self.entry_ed_date = Gtk.Entry()
        self.entry_ed_date.set_width_chars(12)
        self.entry_ed_date.set_placeholder_text("JJ/MM/AAAA")
        self.entry_ed_date.get_style_context().add_class("pk-minimal-entry")
        dt_row.pack_start(self.entry_ed_date, False, False, 0)

        dt_row.pack_start(Gtk.Label(label="Heure :", xalign=0), False, False, 4)
        self.entry_ed_time = Gtk.Entry()
        self.entry_ed_time.set_width_chars(7)
        self.entry_ed_time.set_placeholder_text("HH:MM")
        self.entry_ed_time.set_tooltip_text("Optionnel — laisser vide pour toute la journée")
        self.entry_ed_time.get_style_context().add_class("pk-minimal-entry")
        dt_row.pack_start(self.entry_ed_time, False, False, 0)
        sec.pack_start(dt_row, False, False, 0)

        # Répétition
        rep_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        rep_row.pack_start(Gtk.Label(label="Répétition :", xalign=0), False, False, 0)
        self._ed_repeat_btns: Dict[str, Gtk.Button] = {}
        for rid, rlbl in REPEAT_CHOICES:
            br = Gtk.Button(label=rlbl)
            br.set_can_focus(False)
            br.connect("clicked", lambda *_, rv=rid: self._set_ed_repeat(rv))
            rep_row.pack_start(br, False, False, 0)
            self._ed_repeat_btns[rid] = br
        sec.pack_start(rep_row, False, False, 0)

        # Catégorie
        cat_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        cat_wrap.pack_start(Gtk.Label(label="Type :", xalign=0), False, False, 0)
        cat_row = Gtk.FlowBox()
        cat_row.set_selection_mode(Gtk.SelectionMode.NONE)
        cat_row.set_max_children_per_line(5)
        cat_row.set_row_spacing(4)
        cat_row.set_column_spacing(4)
        self._ed_cat_btns: Dict[str, Gtk.Button] = {}
        for cid, gl, clbl in IMPORTANT_CATEGORIES:
            bc = Gtk.Button(label=f"{gl} {clbl}")
            bc.set_can_focus(False)
            bc.connect("clicked", lambda *_, cv=cid: self._set_ed_cat(cv))
            cat_row.add(bc)
            self._ed_cat_btns[cid] = bc
        cat_wrap.pack_start(cat_row, False, False, 0)
        sec.pack_start(cat_wrap, False, False, 0)

        # Rappel bureau
        rem_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        rem_wrap.pack_start(Gtk.Label(label="Alerte :", xalign=0), False, False, 0)
        rem_row = Gtk.FlowBox()
        rem_row.set_selection_mode(Gtk.SelectionMode.NONE)
        rem_row.set_max_children_per_line(5)
        rem_row.set_row_spacing(4)
        rem_row.set_column_spacing(4)
        self._ed_remind_btns: Dict[int, Gtk.Button] = {}
        for rv in REMIND_CHOICES:
            bm = Gtk.Button(label=REMIND_LABELS[rv])
            bm.set_can_focus(False)
            bm.connect("clicked", lambda *_, r_val=rv: self._set_ed_remind(r_val))
            rem_row.add(bm)
            self._ed_remind_btns[rv] = bm
        rem_wrap.pack_start(rem_row, False, False, 0)
        sec.pack_start(rem_wrap, False, False, 0)

        # Switch Importance
        imp_sw_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        imp_sw_row.pack_start(Gtk.Label(label="Afficher dans Dates importantes", xalign=0), True, True, 0)
        self.sw_ed_important = CyberSwitch(active=False, accent_hex=_ac, secondary_hex=_sc)
        imp_sw_row.pack_end(self.sw_ed_important, False, False, 0)
        sec.pack_start(imp_sw_row, False, False, 0)

        self.entry_ed_notes = Gtk.Entry()
        self.entry_ed_notes.set_placeholder_text("Notes ou lieu (optionnel)...")
        self.entry_ed_notes.get_style_context().add_class("pk-minimal-entry")
        sec.pack_start(self.entry_ed_notes, False, False, 0)

        self.lbl_ed_feedback = Gtk.Label(label="", xalign=0)
        self.lbl_ed_feedback.get_style_context().add_class("pk-muted")
        sec.pack_start(self.lbl_ed_feedback, False, False, 0)

        ftr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_ed_cancel = Gtk.Button(label="Annuler")
        btn_ed_cancel.get_style_context().add_class("pk-tag")
        btn_ed_cancel.connect("clicked", lambda *_: self._close_event_editor())
        ftr.pack_start(btn_ed_cancel, False, False, 0)

        self.btn_ed_save = Gtk.Button(label="Enregistrer")
        self.btn_ed_save.get_style_context().add_class("pk-tag-active")
        self.btn_ed_save.connect("clicked", lambda *_: self._save_event_editor())
        ftr.pack_end(self.btn_ed_save, False, False, 0)
        sec.pack_end(ftr, False, False, 0)

        self._set_ed_repeat("none")
        self._set_ed_cat("event")
        self._set_ed_remind(1)
        self.stack.add_named(sec, "editor")

    @staticmethod
    def _style_choice_group(btns: Dict[Any, Gtk.Button], active_key: Any) -> None:
        for k, b in btns.items():
            ctx = b.get_style_context()
            ctx.remove_class("pk-tag")
            ctx.remove_class("pk-tag-active")
            ctx.add_class("pk-tag-active" if k == active_key else "pk-tag")

    def _set_ed_repeat(self, rep: str) -> None:
        self._ed_repeat = rep if rep in ("none", "monthly", "yearly") else "none"
        self._style_choice_group(self._ed_repeat_btns, self._ed_repeat)
        if self._ed_repeat != "none" and hasattr(self, "sw_ed_important"):
            self.sw_ed_important.set_active(True)

    def _set_ed_cat(self, cat: str) -> None:
        self._ed_cat = cat if cat in CATEGORY_META else "event"
        self._style_choice_group(self._ed_cat_btns, self._ed_cat)

    def _set_ed_remind(self, rdays: int) -> None:
        self._ed_remind_days = rdays if rdays in REMIND_CHOICES else 1
        self._style_choice_group(self._ed_remind_btns, self._ed_remind_days)

    def open_event_editor(
        self,
        default_important: bool = False,
        return_tab: str = "cal",
        edit_record: Optional[Dict[str, Any]] = None,
    ) -> None:
        self._ed_return_tab = return_tab if return_tab in ("cal", "imp") else "cal"
        self.lbl_ed_feedback.set_text("")
        if edit_record is not None:
            self._ed_edit_target = (str(edit_record["store_key"]), int(edit_record["store_idx"]))
            self.lbl_ed_title.set_text("MODIFIER L'ÉVÉNEMENT")
            self.btn_ed_save.set_label("Mettre à jour")
            self.entry_ed_title.set_text(str(edit_record.get("text") or ""))
            raw_dk = str(edit_record.get("date_key") or edit_record.get("label_date") or "")
            if len(raw_dk) == 10 and raw_dk[4] == "-":
                p = raw_dk.split("-")
                self.entry_ed_date.set_text(f"{p[2]}/{p[1]}/{p[0]}")
            else:
                self.entry_ed_date.set_text(str(edit_record.get("label_date") or ""))
            self.entry_ed_time.set_text(str(edit_record.get("time_str") or ""))
            self.entry_ed_notes.set_text(str(edit_record.get("notes") or ""))
            self._set_ed_cat(str(edit_record.get("category") or "event"))
            self._set_ed_repeat(str(edit_record.get("repeat") or ("yearly" if edit_record.get("yearly") else "none")))
            self._set_ed_remind(int(edit_record.get("remind_days", 1)))
            self.sw_ed_important.set_active(bool(edit_record.get("important", True)))
        else:
            self._ed_edit_target = None
            self.lbl_ed_title.set_text("NOUVEL ÉVÉNEMENT")
            self.btn_ed_save.set_label("Enregistrer")
            self.entry_ed_title.set_text("")
            y, m0, d = self.calendar.get_date()
            self.entry_ed_date.set_text(f"{d:02d}/{m0 + 1:02d}/{y:04d}")
            self.entry_ed_time.set_text("")
            self.entry_ed_notes.set_text("")
            self._set_ed_cat("event")
            self._set_ed_repeat("yearly" if default_important else "none")
            self._set_ed_remind(1)
            self.sw_ed_important.set_active(bool(default_important))
        self.stack.show_all()
        self.stack.set_visible_child_name("editor")
        self.entry_ed_title.grab_focus()

    def _close_event_editor(self) -> None:
        self._ed_edit_target = None
        self.stack.set_visible_child_name(self._ed_return_tab)

    def _save_event_editor(self) -> None:
        txt = self.entry_ed_title.get_text().strip()
        if not txt:
            self.lbl_ed_feedback.set_text("Saisis un titre.")
            return
        dkey, derr = parse_important_date_input(self.entry_ed_date.get_text(), self._selected_date_key())
        if dkey is None:
            self.lbl_ed_feedback.set_text(derr)
            return
        t_str, terr = parse_time_input(self.entry_ed_time.get_text())
        if t_str is None:
            self.lbl_ed_feedback.set_text(terr)
            return
        notes = self.entry_ed_notes.get_text().strip()
        is_imp = bool(self.sw_ed_important.get_active()) or self._ed_repeat != "none"

        if self._ed_edit_target is not None:
            sk, si = self._ed_edit_target
            ok = self.store.update_important_event(
                sk,
                si,
                text=txt,
                category=self._ed_cat,
                repeat=self._ed_repeat,
                remind_days=self._ed_remind_days,
                date_key=dkey,
                important=is_imp,
                time_str=t_str,
                notes=notes,
            )
            if not ok:
                self.lbl_ed_feedback.set_text("Échec de mise à jour.")
                return
        else:
            self.store.add_event(
                dkey,
                txt,
                yearly=(self._ed_repeat == "yearly"),
                important=is_imp,
                category=self._ed_cat,
                remind_days=self._ed_remind_days,
                repeat=self._ed_repeat,
                time_str=t_str,
                notes=notes,
            )
        self._ed_edit_target = None
        self._mark_calendar_days()
        self._refresh_day_events()
        self._refresh_important_events()
        self.stack.set_visible_child_name(self._ed_return_tab)

    def _set_imp_filter(self, cat: str) -> None:
        self._imp_filter_cat = cat
        self._style_choice_group(self._imp_filter_btns, cat)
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
        all_items = self.store.list_important_events()
        soon_cnt = sum(1 for x in all_items if 0 <= int(x["days_until"]) <= 7)
        today_cnt = sum(1 for x in all_items if int(x["days_until"]) == 0)
        if hasattr(self, "lbl_imp_summary"):
            parts = [f"{len(all_items)} date{'s' if len(all_items) != 1 else ''}"]
            if soon_cnt:
                parts.append(f"{soon_cnt} sous 7j")
            if today_cnt:
                parts.append(f"{today_cnt} aujourd'hui")
            self.lbl_imp_summary.set_text(" · ".join(parts))

        flt = getattr(self, "_imp_filter_cat", "all")
        items = all_items if flt == "all" else [it for it in all_items if it.get("category") == flt]
        if not items:
            lbl = Gtk.Label(
                label="Aucune date importante dans cette catégorie." if flt != "all" else "Aucune date importante. Clique sur « + Créer ».",
                xalign=0,
            )
            lbl.get_style_context().add_class("pk-muted")
            self.imp_box.pack_start(lbl, False, False, 8)
        else:
            for it in items:
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                row.get_style_context().add_class("pk-row-dir")
                du = int(it["days_until"])
                cd = "AUJOURD'HUI" if du == 0 else ("DEMAIN" if du == 1 else (f"J-{du}" if du > 0 else f"J+{abs(du)}"))
                t_suf = f" {it['time_str']}" if it.get("time_str") else ""
                b_jump = Gtk.Button(label=f"{it['label_date']}{t_suf}  ·  {cd}")
                b_jump.get_style_context().add_class("pk-tag-active" if 0 <= du <= 1 else "pk-tag")
                yy, mm, dd = it["jump_ymd"]
                b_jump.connect("clicked", lambda *_, y=yy, m=mm, d=dd: self._jump_to_ymd(y, m, d))
                row.pack_start(b_jump, False, False, 0)

                gl, _clbl = CATEGORY_META.get(str(it.get("category", "event")), ("◈", "Événement"))
                lt = Gtk.Label(label=f"{gl} {it['text']}", xalign=0)
                lt.set_ellipsize(Pango.EllipsizeMode.END)
                if it.get("notes"):
                    lt.set_tooltip_text(str(it["notes"]))
                row.pack_start(lt, True, True, 0)

                rem_v = int(it.get("remind_days", 1))
                if rem_v >= 0:
                    bdg_rem = Gtk.Label(label=REMIND_LABELS.get(rem_v, f"J-{rem_v}"))
                    bdg_rem.get_style_context().add_class("pk-muted")
                    row.pack_start(bdg_rem, False, False, 0)

                if it.get("repeat") in ("yearly", "monthly"):
                    bdg = Gtk.Label(label="↻ ANNUEL" if it["repeat"] == "yearly" else "↻ MENSUEL")
                    bdg.get_style_context().add_class("pk-badge-dir")
                    row.pack_start(bdg, False, False, 0)

                b_ed = Gtk.Button(label="✎")
                b_ed.get_style_context().add_class("pk-ghost")
                b_ed.set_tooltip_text("Modifier les paramètres")
                b_ed.connect("clicked", lambda *_, item=it: self.open_event_editor(edit_record=item, return_tab="imp"))
                row.pack_start(b_ed, False, False, 0)

                sk, si = str(it["store_key"]), int(it["store_idx"])
                bx = Gtk.Button(label="×")
                bx.get_style_context().add_class("pk-ghost")
                bx.set_tooltip_text("Supprimer")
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
    parser.add_argument("--check-reminders", action="store_true", help="Vérifie les échéances proches et envoie les alertes bureau")
    args = parser.parse_args(argv)
    if args.self_test:
        return run_self_test()
    if args.check_reminders:
        sent = check_and_notify_reminders(force=True)
        print(f"REMINDERS={sent}")
        return 0
    win = ClockWindow(standalone=True)
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
