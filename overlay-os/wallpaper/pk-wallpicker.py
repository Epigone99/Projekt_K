#!/usr/bin/env python3
"""
Project_K — Sélecteur Interactif de Fonds d'Écran & Thèmes (`overlay-os/wallpaper/pk-wallpicker.py`).
Carrousel horizontal de lamelles verticales en courbe de cloche (style 43PR),
intégrant nativement les bibliothèques multi-bureaux (`wallpaper.json`) et les thèmes Project_K.
Processus éphémère singleton (0 Mo RAM / 0 % CPU au repos) piloté via `Super+W`.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import queue
import shutil
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if not (PROJECT_ROOT / "app").is_dir():
    for cand in (Path.home() / "Project_k", Path.home() / "Home" / "PProjets" / "Project_k"):
        if (cand / "app").is_dir():
            PROJECT_ROOT = cand
            break
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.theme_engine import ThemeEngine, _hex_to_rgb  # noqa: E402


def _load_wall_mod() -> Any:
    wall_py = Path(__file__).resolve().parent / "pk-wall.py"
    spec = importlib.util.spec_from_file_location("pk_wall_picker_mod", str(wall_py))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


WALL_MOD = _load_wall_mod()

PREFS_PATH = Path(os.path.expanduser("~/.config/project_k/wallpicker.json"))
THUMB_DIR = Path(os.path.expanduser("~/.cache/project_k/wall_picker_thumbs"))
VALID_TRANSITIONS: Tuple[Tuple[str, str], ...] = (
    ("outer", "Cercle"),
    ("wipe", "Balayage"),
    ("grow", "Expansion"),
    ("fade", "Fondu"),
    ("none", "Aucun"),
)
TRANSITION_IDS = tuple(k for k, _ in VALID_TRANSITIONS)
GENERATIVE_MODES: Tuple[Tuple[str, str, str, str, str], ...] = (
    ("wireframe", "Grille", "Grille technique 0 % CPU", "#e4e4e7", "#71717a"),
    ("cosmic", "Cosmic", "Citadelle monolithique", "#38bdf8", "#ff4b2b"),
    ("black", "Noir pur", "Fond noir 0 % GPU", "#a1a1aa", "#27272a"),
    ("animated", "Constellation", "Particules animées", "#38bdf8", "#a855f7"),
    ("animated_orbital", "Orbital", "Orbite lumineuse", "#22d3ee", "#ff4b2b"),
    ("animated_hype", "HYPE", "Grille radar perspective", "#ff4b2b", "#38bdf8"),
)
VIDEO_EXTS = getattr(WALL_MOD, "VIDEO_EXTS", {".mp4", ".webm", ".mkv", ".gif"})
THUMB_W = 260
THUMB_H = 480


def _runtime_base_dir() -> Path:
    xdg = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    base = (Path(xdg) / "project_k") if xdg else Path(f"/tmp/project_k_{os.getuid()}")
    base.mkdir(parents=True, exist_ok=True)
    return base


def _picker_socket_path() -> Path:
    env_p = os.environ.get("PROJECT_K_WALLPICKER_SOCK", "").strip()
    if env_p:
        return Path(os.path.expanduser(env_p))
    return _runtime_base_dir() / "wallpicker.sock"


def send_picker_ipc(action: str, socket_path: Optional[Path] = None, timeout: float = 0.15) -> bool:
    sp = Path(socket_path) if socket_path is not None else _picker_socket_path()
    if not sp.exists():
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as cli:
            cli.settimeout(timeout)
            cli.connect(str(sp))
            cli.sendall((action.strip() + "\n").encode("utf-8"))
            cli.recv(64)
        return True
    except OSError:
        return False


def load_picker_prefs(path: Path = PREFS_PATH) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "transition": "outer",
        "duration_ms": 450,
        "last_category": "TOUS",
    }
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            tr = str(raw.get("transition") or "outer").strip().lower()
            if tr in TRANSITION_IDS:
                out["transition"] = tr
            try:
                dur = int(raw.get("duration_ms", 450))
                out["duration_ms"] = max(0, min(3000, dur))
            except (TypeError, ValueError):
                pass
            cat = str(raw.get("last_category") or "TOUS").strip()
            if cat:
                out["last_category"] = cat
    except Exception:
        pass
    return out


def save_picker_prefs(prefs: Dict[str, Any], path: Path = PREFS_PATH) -> Dict[str, Any]:
    cur = load_picker_prefs(path)
    tr = str(prefs.get("transition", cur["transition"]) or "outer").strip().lower()
    if tr not in TRANSITION_IDS:
        tr = "outer"
    try:
        dur = max(0, min(3000, int(prefs.get("duration_ms", cur["duration_ms"]))))
    except (TypeError, ValueError):
        dur = 450
    cat = str(prefs.get("last_category", cur["last_category"]) or "TOUS").strip() or "TOUS"
    clean = {"transition": tr, "duration_ms": dur, "last_category": cat}
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(clean, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)
    return clean


def _short_stem(p: str | Path) -> str:
    name = Path(p).stem
    for prefix in ("2026-", "2025-", "2024-"):
        if name.startswith(prefix) and len(name) > 20 and name[19:20] == "-":
            name = name[20:]
            break
    name = name.replace("_", " ").strip()
    if len(name) > 38:
        name = name[:35].rstrip() + "…"
    return name or Path(p).name


def build_picker_catalog(
    cfg_path: Optional[Path] = None,
    gallery_dirs: Optional[List[Path]] = None,
    themes: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Construit le catalogue unifié (TOUS, BIBLIOTHÈQUES, onglet par bibliothèque, THÈMES)."""
    cp = Path(cfg_path) if cfg_path is not None else WALL_MOD.WALL_CFG_PATH
    wcfg = WALL_MOD.load_wallpaper_config(cp)
    libs_raw = wcfg.get("libraries") if isinstance(wcfg.get("libraries"), dict) else {}
    active_lib = str(wcfg.get("active_library") or "").strip()
    per_ws = bool(wcfg.get("per_workspace", False))
    active_mode = str(wcfg.get("mode") or "wireframe")
    active_path_norm = WALL_MOD._norm_wall_path(wcfg.get("path") or "") if active_mode in ("image", "video") else ""

    clean_libs: List[Tuple[str, List[str]]] = []
    for fname, fpaths in libs_raw.items():
        name = str(fname).strip()
        paths = [str(Path(os.path.expanduser(str(p)))) for p in (fpaths or []) if str(p).strip()]
        if name and paths:
            clean_libs.append((name, paths))

    gallery = WALL_MOD.list_gallery_wallpapers(gallery_dirs) if gallery_dirs is not None else WALL_MOD.list_gallery_wallpapers()

    seen_all: set[str] = set()
    all_items: List[Dict[str, Any]] = []
    for gp in gallery:
        norm = WALL_MOD._norm_wall_path(gp)
        if not norm or norm in seen_all:
            continue
        seen_all.add(norm)
        is_vid = gp.suffix.lower() in VIDEO_EXTS
        all_items.append({
            "kind": "video" if is_vid else "image",
            "path": str(gp),
            "label": _short_stem(gp),
            "badge": "VID" if is_vid else "",
            "active": (not per_ws) and (norm == active_path_norm),
            "library": "",
        })
    for lname, lpaths in clean_libs:
        for lp in lpaths:
            norm = WALL_MOD._norm_wall_path(lp)
            if not norm or norm in seen_all:
                continue
            pobj = Path(lp)
            if os.environ.get("PROJECT_K_DRY_RUN") != "1" and not pobj.is_file():
                continue
            seen_all.add(norm)
            is_vid = pobj.suffix.lower() in VIDEO_EXTS
            all_items.append({
                "kind": "video" if is_vid else "image",
                "path": str(pobj),
                "label": _short_stem(pobj),
                "badge": "VID" if is_vid else "",
                "active": (not per_ws) and (norm == active_path_norm),
                "library": lname,
            })

    categories: List[Dict[str, Any]] = [
        {"id": "TOUS", "label": "TOUS", "library_name": "", "is_active_lib": False, "items": all_items}
    ]

    if clean_libs:
        lib_cards: List[Dict[str, Any]] = []
        for lname, lpaths in clean_libs:
            is_act = per_ws and (active_lib == lname)
            lib_cards.append({
                "kind": "library",
                "library": lname,
                "paths": list(lpaths),
                "path": lpaths[0],
                "label": f"{lname} · ROTATION B1→B{len(lpaths)}",
                "short_label": lname,
                "badge": f"B1→B{len(lpaths)}",
                "active": is_act,
            })
        categories.append({
            "id": "BIBLIOTHÈQUES",
            "label": "BIBLIOTHÈQUES",
            "library_name": "",
            "is_active_lib": False,
            "items": lib_cards,
        })
        for lname, lpaths in clean_libs:
            is_act_lib = per_ws and (active_lib == lname)
            l_items: List[Dict[str, Any]] = []
            for idx_b, lp in enumerate(lpaths, start=1):
                pobj = Path(lp)
                norm = WALL_MOD._norm_wall_path(pobj)
                is_vid = pobj.suffix.lower() in VIDEO_EXTS
                l_items.append({
                    "kind": "video" if is_vid else "image",
                    "path": str(pobj),
                    "label": f"B{idx_b} · {_short_stem(pobj)}",
                    "badge": f"B{idx_b}",
                    "active": (not per_ws and norm == active_path_norm) or (is_act_lib and norm == active_path_norm),
                    "library": lname,
                })
            categories.append({
                "id": lname.upper(),
                "label": lname.upper(),
                "library_name": lname,
                "is_active_lib": is_act_lib,
                "items": l_items,
            })

    te = ThemeEngine(dry_run=True)
    theme_list = themes if themes is not None else te.list_themes()
    active_theme_id = te.get_active_theme().get("id", "monochrome-wireframe")
    theme_items: List[Dict[str, Any]] = []
    for t in theme_list:
        tid = str(t.get("id") or "")
        col = t.get("colors") or {}
        theme_items.append({
            "kind": "theme",
            "theme_id": tid,
            "label": str(t.get("name") or tid),
            "short_label": str(t.get("name") or tid).split("/")[0].strip(),
            "bg_rgb": tuple(col.get("bg_rgb", [8, 8, 10])),
            "fg_hex": str(col.get("fg", "#f4f4f5")),
            "accent_hex": str(col.get("accent", "#ffffff")),
            "sec_hex": str(col.get("accent_secondary", "#71717a")),
            "badge": "THÈME",
            "active": tid == active_theme_id,
        })
    for mode_id, mode_lbl, _desc, m_acc, m_sec in GENERATIVE_MODES:
        theme_items.append({
            "kind": "mode",
            "mode_id": mode_id,
            "label": f"{mode_lbl} · {_desc}",
            "short_label": mode_lbl,
            "bg_rgb": (6, 8, 12) if mode_id != "black" else (0, 0, 0),
            "fg_hex": "#f4f4f5",
            "accent_hex": m_acc,
            "sec_hex": m_sec,
            "badge": "FOND",
            "active": (not per_ws) and (active_mode == mode_id),
        })

    categories.append({
        "id": "THÈMES",
        "label": "THÈMES",
        "library_name": "",
        "is_active_lib": False,
        "items": theme_items,
    })

    return {
        "config": wcfg,
        "active_library": active_lib,
        "per_workspace": per_ws,
        "auto_adapt": bool(wcfg.get("auto_adapt", True)),
        "categories": categories,
    }


def _slice_dims(dist_norm: float, center_w: float, center_h: float) -> Tuple[float, float, float]:
    d = max(0.0, min(1.0, dist_norm))
    curve = d ** 1.55
    h_scale = max(0.42, 1.0 - 0.54 * curve)
    w_scale = max(0.52, 1.0 - 0.44 * curve)
    fade = 1.0
    if d > 0.78:
        t = max(0.0, min(1.0, (d - 0.78) / 0.22))
        fade = 1.0 - (t * t * (3.0 - 2.0 * t)) * 0.85
    return center_w * w_scale, center_h * h_scale, fade


def compute_slice_geometry(
    screen_w: float,
    screen_h: float,
    item_count: int,
    scroll_pos: float,
    active_idx: int,
) -> List[Dict[str, Any]]:
    """
    Calcule la géométrie exacte bord-à-bord en courbe de cloche (capture 43PR).
    - Boucle infinie circulaire lorsque `item_count >= 5`.
    - Disposition centrée non dupliquée lorsque `item_count < 5`.
    """
    n = int(item_count)
    if n <= 0 or screen_w <= 0 or screen_h <= 0:
        return []

    cx = screen_w * 0.5
    cy = screen_h * 0.48
    half_w = max(1.0, cx)
    center_h = max(120.0, screen_h * 0.52)
    center_w = max(84.0, min(148.0, screen_w * 0.088))
    gap = float(max(4, round(screen_w * 0.004)))
    active_norm = int(active_idx) % n

    def _pack(slot: int, idx: int, x: float, sw: float, sh: float, alpha: float, active: bool) -> Dict[str, Any]:
        scx = x + sw * 0.5
        dn = (scx - cx) / half_w
        parallax = max(-1.0, min(1.0, dn)) * 0.35 * sw
        return {
            "slot": slot,
            "idx": idx,
            "x": float(x),
            "y": float(cy - sh * 0.5),
            "w": float(sw),
            "h": float(sh),
            "scale": float(sw / max(1.0, center_w)),
            "alpha": float(max(0.0, min(1.0, alpha))),
            "parallax": float(parallax),
            "active": bool(active),
        }

    if n < 5:
        focus = max(0.0, min(float(n - 1), float(scroll_pos)))
        widths: List[float] = []
        heights: List[float] = []
        alphas: List[float] = []
        for i in range(n):
            d_est = min(1.0, abs(i - focus) * (center_w * 1.15) / half_w)
            sw, sh, fa = _slice_dims(d_est, center_w, center_h)
            # Pour les petits groupes (bibliothèques 2-4 images), lamelles plus larges et élégantes
            sw = max(sw, min(180.0, screen_w * 0.13) * (1.0 - 0.18 * min(1.0, abs(i - focus) * 0.45)))
            widths.append(sw)
            heights.append(sh)
            alphas.append(fa)
        total_w = sum(widths) + gap * max(0, n - 1)
        cur_x = cx - total_w * 0.5
        out_small: List[Dict[str, Any]] = []
        for i in range(n):
            out_small.append(_pack(i, i, cur_x, widths[i], heights[i], alphas[i], i == active_norm))
            cur_x += widths[i] + gap
        return out_small

    # Boucle infinie circulaire bord-à-bord symétrique depuis le slot central
    base_slot = int(math.floor(scroll_pos + 0.5))
    frac = float(scroll_pos) - float(base_slot)
    center_idx = base_slot % n

    # Position du centre de la tuile `base_slot` (glisse en continu selon frac)
    c_x0 = cx - frac * (center_w + gap)
    c_d = abs(c_x0 - cx) / half_w
    cw0, ch0, ca0 = _slice_dims(c_d, center_w, center_h)
    slices: List[Dict[str, Any]] = [
        _pack(base_slot, center_idx, c_x0 - cw0 * 0.5, cw0, ch0, ca0, center_idx == active_norm)
    ]

    # Extension vers la droite (cumul bord-à-bord + gap constant)
    right_edge = c_x0 + cw0 * 0.5 + gap
    for off in range(1, 14):
        if right_edge > screen_w + 18.0:
            break
        est_cx = right_edge + center_w * 0.42
        sw, sh, fa = _slice_dims(abs(est_cx - cx) / half_w, center_w, center_h)
        # Une passe de raffinement sur le vrai centre de la lamelle
        sw, sh, fa = _slice_dims(abs((right_edge + sw * 0.5) - cx) / half_w, center_w, center_h)
        slot_id = base_slot + off
        idx = slot_id % n
        slices.append(_pack(slot_id, idx, right_edge, sw, sh, fa, idx == active_norm))
        right_edge += sw + gap

    # Extension vers la gauche (cumul bord-à-bord + gap constant)
    left_edge = c_x0 - cw0 * 0.5 - gap
    for off in range(1, 14):
        if left_edge < -18.0:
            break
        est_cx = left_edge - center_w * 0.42
        sw, sh, fa = _slice_dims(abs(est_cx - cx) / half_w, center_w, center_h)
        sw, sh, fa = _slice_dims(abs((left_edge - sw * 0.5) - cx) / half_w, center_w, center_h)
        x_left = left_edge - sw
        slot_id = base_slot - off
        idx = slot_id % n
        slices.append(_pack(slot_id, idx, x_left, sw, sh, fa, idx == active_norm))
        left_edge = x_left - gap

    slices.sort(key=lambda s: s["x"])
    return slices


def hit_test_slice(slices: List[Dict[str, Any]], mx: float, my: float) -> Optional[Dict[str, Any]]:
    for s in reversed(slices):
        if s["x"] <= mx <= s["x"] + s["w"] and s["y"] <= my <= s["y"] + s["h"]:
            return s
    return None


def _draw_rounded_rect(cr: Any, x: float, y: float, w: float, h: float, r: float) -> None:
    if r <= 0.2:
        cr.rectangle(x, y, w, h)
        return
    rad = min(r, w * 0.5, h * 0.5)
    cr.new_sub_path()
    cr.arc(x + w - rad, y + rad, rad, -math.pi * 0.5, 0.0)
    cr.arc(x + w - rad, y + h - rad, rad, 0.0, math.pi * 0.5)
    cr.arc(x + rad, y + h - rad, rad, math.pi * 0.5, math.pi)
    cr.arc(x + rad, y + rad, rad, math.pi, math.pi * 1.5)
    cr.close_path()


def _paint_cover_surface(cr: Any, surf: Any, x: float, y: float, w: float, h: float, parallax: float = 0.0) -> None:
    sw = max(1.0, float(surf.get_width()))
    sh = max(1.0, float(surf.get_height()))
    # Légère marge horizontale pour absorber le parallax sans jamais montrer de bord vide
    extra_w = w * 0.42 if abs(parallax) > 0.1 else 0.0
    scale = max((w + extra_w) / sw, h / sh)
    dw, dh = sw * scale, sh * scale
    ox = x + (w - dw) * 0.5 - parallax * 0.45
    # Clamper ox pour ne jamais découvrir les bords gauche/droite
    min_ox = x + w - dw
    max_ox = x
    if min_ox <= max_ox:
        ox = max(min_ox, min(max_ox, ox))
    oy = y + (h - dh) * 0.5
    cr.save()
    cr.translate(ox, oy)
    cr.scale(scale, scale)
    cr.set_source_surface(surf, 0.0, 0.0)
    cr.get_source().set_filter(1)  # CAIRO_FILTER_GOOD
    cr.paint()
    cr.restore()


def draw_library_mosaic_cairo(
    cr: Any,
    x: float,
    y: float,
    w: float,
    h: float,
    surfaces: List[Any],
    short_label: str,
    badge: str,
    is_active: bool,
    accent_rgb: Tuple[float, float, float],
    radius: float = 0.0,
) -> None:
    cr.save()
    _draw_rounded_rect(cr, x, y, w, h, radius)
    cr.clip()

    cr.set_source_rgb(0.05, 0.05, 0.07)
    cr.paint()

    count = max(1, min(3, len(surfaces)))
    gap = 2.0
    band_h = max(1.0, (h - gap * (count - 1)) / float(count))
    cy = y
    for i in range(count):
        bh = band_h if i < count - 1 else (y + h - cy)
        cr.save()
        cr.rectangle(x, cy, w, bh)
        cr.clip()
        surf = surfaces[i] if i < len(surfaces) else None
        if surf is not None:
            _paint_cover_surface(cr, surf, x, cy, w, bh, 0.0)
        else:
            shade = 0.09 + 0.03 * i
            cr.set_source_rgb(shade, shade + 0.01, shade + 0.03)
            cr.paint()
        cr.restore()
        cy += bh + gap

    # Dégradé sombre discret en bas pour lisibilité du nom de la bibliothèque
    cr.rectangle(x, y + h * 0.66, w, h * 0.34)
    cr.set_source_rgba(0.03, 0.03, 0.05, 0.72)
    cr.fill()

    if badge:
        cr.select_font_face("JetBrains Mono", 0, 1)
        cr.set_font_size(max(8.5, min(10.0, w * 0.082)))
        ext_b = cr.text_extents(badge)
        px = x + 6.0
        py = y + 6.0
        cr.set_source_rgba(0.02, 0.02, 0.04, 0.76)
        cr.rectangle(px, py, ext_b.width + 10.0, 16.0)
        cr.fill()
        cr.set_source_rgba(accent_rgb[0], accent_rgb[1], accent_rgb[2], 0.96)
        cr.move_to(px + 5.0, py + 11.5)
        cr.show_text(badge)

    if short_label:
        cr.select_font_face("JetBrains Mono", 0, 1)
        cr.set_font_size(max(9.0, min(11.5, w * 0.095)))
        lbl = short_label.upper()
        if len(lbl) > 14:
            lbl = lbl[:13] + "…"
        ext = cr.text_extents(lbl)
        cr.set_source_rgba(0.96, 0.96, 0.98, 0.95)
        cr.move_to(x + (w - ext.width) * 0.5 - ext.x_bearing, y + h - 11.0)
        cr.show_text(lbl)

    if is_active:
        cr.set_source_rgba(accent_rgb[0], accent_rgb[1], accent_rgb[2], 0.92)
        cr.rectangle(x, y + h - 2.5, w, 2.5)
        cr.fill()

    cr.restore()


def draw_theme_card_cairo(
    cr: Any,
    x: float,
    y: float,
    w: float,
    h: float,
    bg_rgb: Tuple[int, int, int],
    fg_hex: str,
    accent_hex: str,
    sec_hex: str,
    name: str,
    badge: str,
    is_active: bool,
    radius: float = 0.0,
) -> None:
    import cairo as _cairo

    br, bg_c, bb = bg_rgb[0] / 255.0, bg_rgb[1] / 255.0, bg_rgb[2] / 255.0
    ar, ag, ab = [c / 255.0 for c in _hex_to_rgb(accent_hex, (56, 189, 248))]
    sr, sg, sb = [c / 255.0 for c in _hex_to_rgb(sec_hex, (113, 113, 122))]
    fr, fg_c, fb = [c / 255.0 for c in _hex_to_rgb(fg_hex, (244, 244, 245))]

    cr.save()
    _draw_rounded_rect(cr, x, y, w, h, radius)
    cr.clip()

    grad = _cairo.LinearGradient(x, y, x, y + h)
    grad.add_color_stop_rgb(0.0, max(0.0, br * 0.7), max(0.0, bg_c * 0.7), max(0.0, bb * 0.7))
    grad.add_color_stop_rgb(0.55, br, bg_c, bb)
    grad.add_color_stop_rgb(1.0, min(1.0, br + ar * 0.22), min(1.0, bg_c + ag * 0.22), min(1.0, bb + ab * 0.22))
    cr.set_source(grad)
    cr.paint()

    # Grille technique très discrète
    cr.set_source_rgba(ar, ag, ab, 0.12)
    cr.set_line_width(1.0)
    step = max(14.0, w * 0.26)
    gx = x + step
    while gx < x + w:
        cr.move_to(gx, y)
        cr.line_to(gx, y + h)
        gx += step
    gy = y + step
    while gy < y + h:
        cr.move_to(x, gy)
        cr.line_to(x + w, gy)
        gy += step
    cr.stroke()

    # Halo d'accent orbital
    halo = _cairo.RadialGradient(x + w * 0.5, y + h * 0.36, 4.0, x + w * 0.5, y + h * 0.36, max(w, h) * 0.55)
    halo.add_color_stop_rgba(0.0, ar, ag, ab, 0.38)
    halo.add_color_stop_rgba(1.0, ar, ag, ab, 0.0)
    cr.set_source(halo)
    cr.paint()

    # Lignes barres de palette éditoriales
    bar_w = max(24.0, w * 0.58)
    bx = x + (w - bar_w) * 0.5
    by = y + h * 0.34
    for idx_c, (cr_c, cg_c, cb_c, bh_c) in enumerate(((ar, ag, ab, 6.0), (sr, sg, sb, 4.0), (fr, fg_c, fb, 2.5))):
        cr.set_source_rgba(cr_c, cg_c, cb_c, 0.92 if idx_c == 0 else 0.78)
        cr.rectangle(bx, by + idx_c * 14.0, bar_w * (1.0 - idx_c * 0.16), bh_c)
        cr.fill()

    if badge:
        cr.select_font_face("JetBrains Mono", 0, 1)
        cr.set_font_size(max(8.0, min(9.5, w * 0.075)))
        cr.set_source_rgba(ar, ag, ab, 0.85)
        cr.move_to(x + 8.0, y + 18.0)
        cr.show_text(badge)

    if name:
        cr.select_font_face("JetBrains Mono", 0, 1)
        cr.set_font_size(max(9.0, min(11.5, w * 0.095)))
        lbl = name.upper()
        if len(lbl) > 13:
            lbl = lbl[:12] + "…"
        ext = cr.text_extents(lbl)
        cr.set_source_rgba(fr, fg_c, fb, 0.95)
        cr.move_to(x + (w - ext.width) * 0.5 - ext.x_bearing, y + h - 18.0)
        cr.show_text(lbl)

    if is_active:
        cr.set_source_rgba(ar, ag, ab, 0.95)
        cr.rectangle(x, y + h - 3.0, w, 3.0)
        cr.fill()

    cr.restore()


def _thumb_cache_file(src_path: Path) -> Optional[Path]:
    try:
        st = src_path.stat()
        key = hashlib.sha1(f"{src_path.resolve()}|{st.st_mtime_ns}|{st.st_size}|{THUMB_W}x{THUMB_H}".encode("utf-8")).hexdigest()[:24]
        return THUMB_DIR / f"{key}.jpg"
    except OSError:
        return None


def _ensure_portrait_thumb(src_path: Path) -> Optional[Path]:
    if os.environ.get("PROJECT_K_DRY_RUN") == "1" or not src_path.is_file():
        return None
    cache_p = _thumb_cache_file(src_path)
    if cache_p is None:
        return None
    if cache_p.is_file() and cache_p.stat().st_size > 100:
        return cache_p
    THUMB_DIR.mkdir(parents=True, exist_ok=True)
    tmp = cache_p.with_suffix(".tmp.jpg")
    is_vid = src_path.suffix.lower() in VIDEO_EXTS
    if is_vid:
        if not shutil.which("ffmpeg"):
            return None
        tmp_png = cache_p.with_suffix(".frame.png")
        try:
            proc = subprocess.run(
                ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(src_path), "-frames:v", "1", str(tmp_png)],
                timeout=3.0,
                capture_output=True,
            )
            if proc.returncode != 0 or not tmp_png.is_file():
                tmp_png.unlink(missing_ok=True)
                return None
            src_img = tmp_png
        except Exception:
            tmp_png.unlink(missing_ok=True)
            return None
    else:
        src_img = src_path
        tmp_png = None

    try:
        import gi

        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import GdkPixbuf

        pb = GdkPixbuf.Pixbuf.new_from_file(str(src_img))
        sw, sh = pb.get_width(), pb.get_height()
        if sw <= 0 or sh <= 0:
            return None
        scale = max(THUMB_W / float(sw), THUMB_H / float(sh))
        nw, nh = max(THUMB_W, int(round(sw * scale))), max(THUMB_H, int(round(sh * scale)))
        scaled = pb.scale_simple(nw, nh, GdkPixbuf.InterpType.BILINEAR)
        x0, y0 = (nw - THUMB_W) // 2, (nh - THUMB_H) // 2
        cropped = scaled.new_subpixbuf(x0, y0, THUMB_W, THUMB_H)
        cropped.savev(str(tmp), "jpeg", ["quality"], ["85"])
        os.replace(tmp, cache_p)
        return cache_p
    except Exception:
        tmp.unlink(missing_ok=True)
        return None
    finally:
        if tmp_png is not None:
            tmp_png.unlink(missing_ok=True)


def run_gui(initial_category: str = "") -> int:
    from ctypes import CDLL

    for _ls_lib in ("libgtk-layer-shell.so", "libgtk-layer-shell.so.0"):
        try:
            CDLL(_ls_lib)
            break
        except OSError:
            pass

    import cairo
    import gi

    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    from gi.repository import Gdk, GdkPixbuf, GLib, Gtk

    try:
        gi.require_version("GtkLayerShell", "0.1")
        from gi.repository import GtkLayerShell  # type: ignore
    except (ValueError, ImportError):
        GtkLayerShell = None

    class WallPickerWindow(Gtk.Window):
        def __init__(self, init_cat: str) -> None:
            super().__init__(title="PROJECT_K // WALLPICKER")
            self.te = ThemeEngine(dry_run=True)
            t = self.te.get_active_theme()
            c = t["colors"]
            self.accent_rgb = tuple(x / 255.0 for x in _hex_to_rgb(c.get("accent", "#38bdf8")))
            self.sec_rgb = tuple(x / 255.0 for x in _hex_to_rgb(c.get("accent_secondary", "#ff4b2b")))
            self.card_radius = 3.0 if self.te.get_window_rounding_mode() == "rounded" else 0.0

            self.prefs = load_picker_prefs()
            self.catalog = build_picker_catalog()
            self.categories: List[Dict[str, Any]] = self.catalog["categories"]
            self.auto_adapt = bool(self.catalog["auto_adapt"])

            target_cat = (init_cat or self.prefs.get("last_category") or "TOUS").strip().upper()
            self.cat_idx = 0
            for idx_c, cat in enumerate(self.categories):
                if cat["id"].upper() == target_cat or cat["label"].upper() == target_cat:
                    self.cat_idx = idx_c
                    break

            self.scroll_pos = 0.0
            self.target_pos = 0.0
            self.active_idx = 0
            self.hovered_slot: Optional[int] = None
            self.last_slices: List[Dict[str, Any]] = []
            self.cat_hitboxes: List[Tuple[float, float, float, float, int]] = []
            self.rot_btn_box: Optional[Tuple[float, float, float, float]] = None
            self.gear_btn_box: Optional[Tuple[float, float, float, float]] = None
            self.menu_hitboxes: List[Tuple[float, float, float, float, str]] = []
            self.menu_open = False
            self.status_msg = ""
            self.status_until = 0.0

            self.intro = 0.0
            self.cat_fade = 1.0
            self._open_us = time.monotonic()
            self._last_tick = time.monotonic()
            self._anim_timer_id = 0

            self._surf_cache: Dict[str, Any] = {}
            self._pending_paths: set[str] = set()
            self._decode_q: "queue.Queue[Optional[str]]" = queue.Queue()
            self._stop_worker = False
            self._sock_fd: Optional[socket.socket] = None
            self._sock_watch_id = 0
            self._sock_path = _picker_socket_path()

            self._reset_selection_for_category()

            self.set_decorated(False)
            self.set_app_paintable(True)
            scr = self.get_screen()
            if scr is not None:
                vis = scr.get_rgba_visual()
                if vis is not None:
                    self.set_visual(vis)

            if GtkLayerShell is not None:
                GtkLayerShell.init_for_window(self)
                GtkLayerShell.set_layer(self, GtkLayerShell.Layer.OVERLAY)
                GtkLayerShell.set_namespace(self, "pk-wallpicker")
                GtkLayerShell.set_exclusive_zone(self, -1)
                for edge in (
                    GtkLayerShell.Edge.TOP,
                    GtkLayerShell.Edge.BOTTOM,
                    GtkLayerShell.Edge.LEFT,
                    GtkLayerShell.Edge.RIGHT,
                ):
                    GtkLayerShell.set_anchor(self, edge, True)
                    GtkLayerShell.set_margin(self, edge, 0)
                GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.EXCLUSIVE)
            else:
                self.fullscreen()

            self.area = Gtk.DrawingArea()
            self.area.set_can_focus(True)
            self.area.add_events(
                Gdk.EventMask.POINTER_MOTION_MASK
                | Gdk.EventMask.BUTTON_PRESS_MASK
                | Gdk.EventMask.SCROLL_MASK
                | Gdk.EventMask.SMOOTH_SCROLL_MASK
                | Gdk.EventMask.KEY_PRESS_MASK
            )
            self.area.connect("draw", self._on_draw)
            self.area.connect("motion-notify-event", self._on_motion)
            self.area.connect("button-press-event", self._on_button)
            self.area.connect("scroll-event", self._on_scroll)
            self.add(self.area)

            self.connect("key-press-event", self._on_key)
            self.connect("destroy", self._on_destroy)

            self._start_ipc_server()
            self._worker = threading.Thread(target=self._thumb_worker, daemon=True)
            self._worker.start()
            self._enqueue_priority_thumbs()
            self._ensure_anim_running()

        def _current_cat(self) -> Dict[str, Any]:
            return self.categories[self.cat_idx]

        def _current_items(self) -> List[Dict[str, Any]]:
            return self._current_cat()["items"]

        def _reset_selection_for_category(self) -> None:
            items = self._current_items()
            if not items:
                self.active_idx = 0
                self.scroll_pos = 0.0
                self.target_pos = 0.0
                return
            start_idx = len(items) // 2 if len(items) >= 5 else 0
            for i, it in enumerate(items):
                if it.get("active"):
                    start_idx = i
                    break
            self.active_idx = start_idx
            self.scroll_pos = float(start_idx)
            self.target_pos = float(start_idx)
            self.hovered_slot = None

        def _start_ipc_server(self) -> None:
            try:
                self._sock_path.parent.mkdir(parents=True, exist_ok=True)
                self._sock_path.unlink(missing_ok=True)
                srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                srv.bind(str(self._sock_path))
                os.chmod(self._sock_path, 0o600)
                srv.listen(4)
                srv.setblocking(False)
                self._sock_fd = srv
                self._sock_watch_id = GLib.io_add_watch(srv.fileno(), GLib.IO_IN, self._on_ipc_accept)
            except OSError:
                self._sock_fd = None

        def _on_ipc_accept(self, _fd: int, _cond: Any) -> bool:
            if self._sock_fd is None:
                return False
            try:
                cli, _ = self._sock_fd.accept()
                cli.settimeout(0.1)
                cmd = cli.recv(128).decode("utf-8", errors="ignore").strip().upper()
                cli.sendall(b"OK\n")
                cli.close()
                if cmd in ("CLOSE", "TOGGLE", "QUIT"):
                    self.destroy()
            except OSError:
                pass
            return True

        def _thumb_worker(self) -> None:
            while not self._stop_worker:
                try:
                    raw = self._decode_q.get(timeout=0.25)
                except queue.Empty:
                    continue
                if raw is None:
                    break
                p = Path(raw)
                tp = _ensure_portrait_thumb(p)
                surf = None
                if tp is not None and tp.is_file():
                    try:
                        pb = GdkPixbuf.Pixbuf.new_from_file(str(tp))
                        pw, ph = pb.get_width(), pb.get_height()
                        surf = cairo.ImageSurface(cairo.FORMAT_RGB24, pw, ph)
                        ctx = cairo.Context(surf)
                        Gdk.cairo_set_source_pixbuf(ctx, pb, 0.0, 0.0)
                        ctx.paint()
                        del pb
                    except Exception:
                        surf = None
                GLib.idle_add(self._on_thumb_ready, raw, surf)

        def _on_thumb_ready(self, raw: str, surf: Any) -> bool:
            self._pending_paths.discard(raw)
            if self._surf_cache and len(self._surf_cache) > 64:
                self._surf_cache.clear()
            if surf is not None:
                self._surf_cache[raw] = surf
                self.area.queue_draw()
            return False

        def _enqueue_priority_thumbs(self) -> None:
            items = self._current_items()
            if not items:
                return
            n = len(items)
            order = sorted(
                range(n),
                key=lambda i: min(abs(i - self.active_idx), n - abs(i - self.active_idx)),
            )
            queued = 0
            for idx in order:
                it = items[idx]
                paths: List[str] = []
                if it["kind"] == "library":
                    paths = list(it.get("paths") or [])[:3]
                elif it["kind"] in ("image", "video"):
                    paths = [it["path"]]
                for rp in paths:
                    if rp in self._surf_cache or rp in self._pending_paths:
                        continue
                    self._pending_paths.add(rp)
                    self._decode_q.put(rp)
                    queued += 1
                    if queued >= 28:
                        return

        def _ensure_anim_running(self) -> None:
            if self._anim_timer_id == 0:
                self._last_tick = time.monotonic()
                self._anim_timer_id = GLib.timeout_add(16, self._on_tick)

        def _on_tick(self) -> bool:
            now = time.monotonic()
            dt = max(0.001, min(0.05, now - self._last_tick))
            self._last_tick = now

            intro_t = min(1.0, (now - self._open_us) / 0.22)
            self.intro = 1.0 - (1.0 - intro_t) ** 3

            if self.cat_fade < 1.0:
                self.cat_fade = min(1.0, self.cat_fade + dt * 8.0)

            diff = self.target_pos - self.scroll_pos
            if abs(diff) > 0.002:
                self.scroll_pos += diff * (1.0 - math.exp(-15.0 * dt))
            else:
                self.scroll_pos = self.target_pos

            self.area.queue_draw()
            busy = (
                intro_t < 1.0
                or self.cat_fade < 1.0
                or abs(self.target_pos - self.scroll_pos) > 0.002
                or (self.status_msg and now < self.status_until)
            )
            if not busy:
                self._anim_timer_id = 0
                return False
            return True

        def _flash_status(self, msg: str, sec: float = 1.6) -> None:
            self.status_msg = msg
            self.status_until = time.monotonic() + sec
            self._ensure_anim_running()

        def _step(self, delta: int) -> None:
            items = self._current_items()
            n = len(items)
            if n <= 0:
                return
            if n >= 5:
                self.target_pos += float(delta)
                self.active_idx = int(round(self.target_pos)) % n
            else:
                self.active_idx = max(0, min(n - 1, self.active_idx + delta))
                self.target_pos = float(self.active_idx)
            self._enqueue_priority_thumbs()
            self._ensure_anim_running()

        def _switch_category(self, new_idx: int) -> None:
            n = len(self.categories)
            if n <= 1:
                return
            nxt = new_idx % n
            if nxt == self.cat_idx:
                return
            self.cat_idx = nxt
            self.prefs["last_category"] = self._current_cat()["id"]
            save_picker_prefs(self.prefs)
            self.cat_fade = 0.0
            self._reset_selection_for_category()
            self._enqueue_priority_thumbs()
            self._ensure_anim_running()

        def _activate_library_rotation(self, lib_name: str, close_after: bool = True) -> None:
            tr = self.prefs.get("transition", "outer")
            dur = int(self.prefs.get("duration_ms", 450))
            ws_id = WALL_MOD.detect_active_workspace()

            def _job() -> None:
                WALL_MOD.activate_wallpaper_folder(
                    lib_name,
                    ws_id=ws_id,
                    dry_run=(os.environ.get("PROJECT_K_DRY_RUN") == "1"),
                    transition=tr,
                    duration_ms=dur,
                )

            threading.Thread(target=_job, daemon=True).start()
            if close_after:
                self.destroy()
            else:
                self._flash_status(f"Rotation active : {lib_name}")

        def _apply_item(self, item: Dict[str, Any], close_after: bool = True) -> None:
            kind = item.get("kind")
            tr = self.prefs.get("transition", "outer")
            dur = int(self.prefs.get("duration_ms", 450))

            if kind == "library":
                self._activate_library_rotation(item["library"], close_after=close_after)
                return

            def _job() -> None:
                if os.environ.get("PROJECT_K_DRY_RUN") == "1":
                    return
                if kind == "theme":
                    ThemeEngine(dry_run=False).set_theme(item["theme_id"], reload=True)
                elif kind == "mode":
                    WALL_MOD.save_wallpaper_config(item["mode_id"], "", per_workspace=False)
                    WALL_MOD.apply_wallpaper(item["mode_id"], "", transition=tr, duration_ms=dur)
                elif kind == "video":
                    WALL_MOD.save_wallpaper_config("video", item["path"], per_workspace=False)
                    WALL_MOD.apply_wallpaper("video", item["path"])
                elif kind == "image":
                    WALL_MOD.save_wallpaper_config("image", item["path"], per_workspace=False)
                    WALL_MOD.apply_wallpaper("image", item["path"], transition=tr, duration_ms=dur)

            threading.Thread(target=_job, daemon=True).start()
            if close_after:
                self.destroy()
            else:
                self._flash_status(f"Aperçu : {item.get('short_label') or item.get('label')}")

        def _on_key(self, _w: Any, ev: Any) -> bool:
            kn = Gdk.keyval_name(ev.keyval) or ""
            shift = bool(ev.state & Gdk.ModifierType.SHIFT_MASK)
            if kn in ("Escape", "w", "W"):
                if self.menu_open:
                    self.menu_open = False
                    self.area.queue_draw()
                else:
                    self.destroy()
                return True
            if kn in ("Left", "h", "H"):
                self._step(-1)
                return True
            if kn in ("Right", "d", "D", "l", "L"):
                self._step(1)
                return True
            if kn in ("a", "A"):
                lib_n = self._current_cat().get("library_name") or ""
                if lib_n:
                    self._activate_library_rotation(lib_n, close_after=True)
                else:
                    self._step(-1)
                return True
            if kn in ("Up", "q", "Q", "ISO_Left_Tab"):
                self._switch_category(self.cat_idx - 1)
                return True
            if kn in ("Down", "e", "E", "Tab"):
                self._switch_category(self.cat_idx + 1)
                return True
            if kn in ("m", "M"):
                self.menu_open = not self.menu_open
                self.area.queue_draw()
                return True
            if kn in ("p", "P"):
                items = self._current_items()
                if items:
                    self._apply_item(items[self.active_idx % len(items)], close_after=False)
                return True
            if kn in ("Return", "KP_Enter", "space"):
                items = self._current_items()
                if items:
                    self._apply_item(items[self.active_idx % len(items)], close_after=(not shift))
                return True
            return False

        def _on_scroll(self, _w: Any, ev: Any) -> bool:
            dy = 0.0
            if ev.direction == Gdk.ScrollDirection.UP or ev.direction == Gdk.ScrollDirection.LEFT:
                dy = -1.0
            elif ev.direction == Gdk.ScrollDirection.DOWN or ev.direction == Gdk.ScrollDirection.RIGHT:
                dy = 1.0
            elif ev.direction == Gdk.ScrollDirection.SMOOTH:
                _ok, dx, sdy = ev.get_scroll_deltas()
                dy = sdy if abs(sdy) >= abs(dx) else dx
            if abs(dy) < 0.05:
                return False
            step_dir = 1 if dy > 0 else -1
            h = max(1.0, float(self.area.get_allocated_height()))
            if ev.y >= h - 76.0:
                self._switch_category(self.cat_idx + step_dir)
            else:
                self._step(step_dir)
            return True

        def _on_motion(self, _w: Any, ev: Any) -> bool:
            if self.menu_open:
                return False
            hit = hit_test_slice(self.last_slices, ev.x, ev.y)
            if hit is not None:
                slot = int(hit["slot"])
                idx = int(hit["idx"])
                if slot != self.hovered_slot or idx != self.active_idx:
                    self.hovered_slot = slot
                    self.active_idx = idx
                    self.area.queue_draw()
            elif self.hovered_slot is not None:
                self.hovered_slot = None
                self.area.queue_draw()
            return False

        def _on_button(self, _w: Any, ev: Any) -> bool:
            if ev.button == 3:
                self.menu_open = not self.menu_open
                self.area.queue_draw()
                return True
            if ev.button != 1:
                return False

            if self.menu_open:
                for bx, by, bw, bh, action in self.menu_hitboxes:
                    if bx <= ev.x <= bx + bw and by <= ev.y <= by + bh:
                        self._handle_menu_action(action)
                        return True
                self.menu_open = False
                self.area.queue_draw()
                return True

            if self.gear_btn_box:
                gx, gy, gw, gh = self.gear_btn_box
                if gx <= ev.x <= gx + gw and gy <= ev.y <= gy + gh:
                    self.menu_open = True
                    self.area.queue_draw()
                    return True

            if self.rot_btn_box:
                rx, ry, rw, rh = self.rot_btn_box
                if rx <= ev.x <= rx + rw and ry <= ev.y <= ry + rh:
                    lib_n = self._current_cat().get("library_name") or ""
                    if lib_n:
                        self._activate_library_rotation(lib_n, close_after=True)
                    return True

            for cx0, cy0, cw0, ch0, ci in self.cat_hitboxes:
                if cx0 <= ev.x <= cx0 + cw0 and cy0 <= ev.y <= cy0 + ch0:
                    self._switch_category(ci)
                    return True

            hit = hit_test_slice(self.last_slices, ev.x, ev.y)
            if hit is not None:
                items = self._current_items()
                if items:
                    self._apply_item(items[int(hit["idx"]) % len(items)], close_after=True)
                return True

            self.destroy()
            return True

        def _handle_menu_action(self, action: str) -> None:
            if action.startswith("fx:"):
                tr = action[3:]
                self.prefs["transition"] = tr
                save_picker_prefs(self.prefs)
                self._flash_status(f"Transition : {dict(VALID_TRANSITIONS).get(tr, tr)}")
            elif action == "toggle_auto_adapt":
                self.auto_adapt = not self.auto_adapt
                wcfg = WALL_MOD.load_wallpaper_config()
                WALL_MOD.save_wallpaper_config(
                    wcfg["mode"],
                    wcfg["path"],
                    auto_adapt=self.auto_adapt,
                )
                self._flash_status("Auto-accent activé" if self.auto_adapt else "Auto-accent désactivé")
            elif action == "open_settings":
                if os.environ.get("PROJECT_K_DRY_RUN") != "1":
                    sp = PROJECT_ROOT / "overlay-os" / "settings" / "pk-settings.py"
                    subprocess.Popen(
                        [sys.executable, str(sp), "--page", "appearance"],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
                self.destroy()
                return
            self.area.queue_draw()

        def _on_draw(self, widget: Gtk.Widget, cr: Any) -> bool:
            w = max(1.0, float(widget.get_allocated_width()))
            h = max(1.0, float(widget.get_allocated_height()))
            ar, ag, ab = self.accent_rgb

            # Fond transparent pur avec voile très léger pour détacher les lamelles
            cr.set_operator(cairo.OPERATOR_SOURCE)
            cr.set_source_rgba(0.0, 0.0, 0.0, 0.0)
            cr.paint()
            cr.set_operator(cairo.OPERATOR_OVER)
            cr.set_source_rgba(0.015, 0.02, 0.032, 0.24 * self.intro)
            cr.rectangle(0.0, 0.0, w, h)
            cr.fill()

            cat = self._current_cat()
            items = cat["items"]
            slices = compute_slice_geometry(w, h, len(items), self.scroll_pos, self.active_idx)
            self.last_slices = slices

            intro_scale = 0.94 + 0.06 * self.intro
            intro_rise = (1.0 - self.intro) * 20.0
            global_alpha = self.intro * self.cat_fade

            cr.save()
            cr.translate(w * 0.5, h * 0.48 + intro_rise)
            cr.scale(intro_scale, intro_scale)
            cr.translate(-w * 0.5, -h * 0.48)

            # Dessiner d'abord les lamelles inactives puis la lamelle active par-dessus
            ordered = sorted(slices, key=lambda s: (1 if s["active"] else 0))
            for sl in ordered:
                it = items[sl["idx"] % len(items)]
                sx, sy, sw, sh = sl["x"], sl["y"], sl["w"], sl["h"]
                is_act = bool(sl["active"])
                alpha = max(0.0, min(1.0, sl["alpha"] * global_alpha * (1.0 if is_act else 0.86)))
                if alpha <= 0.01:
                    continue

                # Ombre portée creuse subtile (3 anneaux)
                for ring_i in range(1, 4):
                    cr.set_source_rgba(0.0, 0.0, 0.0, 0.14 * (1.0 - ring_i / 4.2) * alpha)
                    cr.set_line_width(1.2)
                    _draw_rounded_rect(cr, sx - ring_i * 1.6, sy - ring_i * 1.6, sw + ring_i * 3.2, sh + ring_i * 3.2, self.card_radius)
                    cr.stroke()

                cr.push_group()
                kind = it["kind"]
                if kind == "library":
                    surfs = [self._surf_cache.get(p) for p in (it.get("paths") or [])[:3]]
                    draw_library_mosaic_cairo(
                        cr, sx, sy, sw, sh, surfs,
                        it.get("short_label", ""), it.get("badge", ""),
                        bool(it.get("active")), self.accent_rgb, radius=self.card_radius,
                    )
                elif kind in ("theme", "mode"):
                    draw_theme_card_cairo(
                        cr, sx, sy, sw, sh,
                        it["bg_rgb"], it["fg_hex"], it["accent_hex"], it["sec_hex"],
                        it.get("short_label", it.get("label", "")), it.get("badge", ""),
                        bool(it.get("active")), radius=self.card_radius,
                    )
                else:
                    cr.save()
                    _draw_rounded_rect(cr, sx, sy, sw, sh, self.card_radius)
                    cr.clip()
                    surf = self._surf_cache.get(it["path"])
                    if surf is not None:
                        _paint_cover_surface(cr, surf, sx, sy, sw, sh, sl["parallax"])
                    else:
                        grad = cairo.LinearGradient(sx, sy, sx, sy + sh)
                        grad.add_color_stop_rgb(0.0, 0.07, 0.08, 0.11)
                        grad.add_color_stop_rgb(1.0, 0.03, 0.04, 0.06)
                        cr.set_source(grad)
                        cr.paint()
                        if kind == "video":
                            cr.select_font_face("JetBrains Mono", 0, 1)
                            cr.set_font_size(11.0)
                            cr.set_source_rgba(ar, ag, ab, 0.85)
                            cr.move_to(sx + 8.0, sy + sh * 0.5)
                            cr.show_text("▶ VID")
                    if it.get("badge"):
                        cr.select_font_face("JetBrains Mono", 0, 1)
                        cr.set_font_size(max(8.0, min(9.5, sw * 0.085)))
                        btxt = it["badge"]
                        eb = cr.text_extents(btxt)
                        cr.set_source_rgba(0.02, 0.02, 0.04, 0.72)
                        cr.rectangle(sx + 5.0, sy + 5.0, eb.width + 8.0, 15.0)
                        cr.fill()
                        cr.set_source_rgba(ar, ag, ab, 0.95)
                        cr.move_to(sx + 9.0, sy + 16.0)
                        cr.show_text(btxt)
                    cr.restore()

                # Bordure fine lumineuse sur la lamelle active
                if is_act:
                    cr.set_source_rgba(1.0, 1.0, 1.0, 0.88)
                    cr.set_line_width(1.5)
                    _draw_rounded_rect(cr, sx + 0.75, sy + 0.75, sw - 1.5, sh - 1.5, self.card_radius)
                    cr.stroke()
                elif it.get("active"):
                    cr.set_source_rgba(ar, ag, ab, 0.65)
                    cr.set_line_width(1.2)
                    _draw_rounded_rect(cr, sx + 0.6, sy + 0.6, sw - 1.2, sh - 1.2, self.card_radius)
                    cr.stroke()

                cr.pop_group_to_source()
                cr.paint_with_alpha(alpha)

            if not items:
                cr.select_font_face("JetBrains Mono", 0, 0)
                cr.set_font_size(14.0)
                msg = "Aucun fond dans cette galerie"
                ext = cr.text_extents(msg)
                cr.set_source_rgba(0.92, 0.92, 0.95, 0.75 * global_alpha)
                cr.move_to((w - ext.width) * 0.5, h * 0.5)
                cr.show_text(msg)

            cr.restore()

            # Nom de l'élément actif + pilule rotation bibliothèque au-dessus de la barre basse
            self.rot_btn_box = None
            title_y = h - 84.0
            if items:
                cur_item = items[self.active_idx % len(items)]
                display_txt = (self.status_msg if (self.status_msg and time.monotonic() < self.status_until) else cur_item.get("label", ""))
                display_txt = str(display_txt).upper()
                cr.select_font_face("JetBrains Mono", 0, 0)
                cr.set_font_size(10.5)
                ext = cr.text_extents(display_txt)
                tx = (w - ext.width) * 0.5 - ext.x_bearing
                cr.set_source_rgba(0.94, 0.95, 0.97, 0.88 * self.intro)
                cr.move_to(tx, title_y)
                cr.show_text(display_txt)

                lib_name = cat.get("library_name") or ""
                if lib_name:
                    pill_lbl = "◈ ROTATION ACTIVE" if cat.get("is_active_lib") else f"◈ ACTIVER ROTATION B1→B{len(items)}"
                    cr.set_font_size(9.5)
                    ep = cr.text_extents(pill_lbl)
                    pw_p = ep.width + 20.0
                    ph_p = 22.0
                    px_p = (w - pw_p) * 0.5
                    py_p = title_y - 34.0
                    cr.set_source_rgba(0.05, 0.06, 0.09, 0.78 * self.intro)
                    _draw_rounded_rect(cr, px_p, py_p, pw_p, ph_p, 11.0)
                    cr.fill()
                    cr.set_source_rgba(ar, ag, ab, (0.95 if cat.get("is_active_lib") else 0.58) * self.intro)
                    cr.set_line_width(1.0)
                    _draw_rounded_rect(cr, px_p, py_p, pw_p, ph_p, 11.0)
                    cr.stroke()
                    cr.set_source_rgba(0.96, 0.97, 0.99, 0.94 * self.intro)
                    cr.move_to(px_p + 10.0, py_p + 14.5)
                    cr.show_text(pill_lbl)
                    self.rot_btn_box = (px_p, py_p, pw_p, ph_p)

            # Barre de catégories typographique minimaliste en bas
            self.cat_hitboxes = []
            bar_y = h - 46.0
            cr.select_font_face("JetBrains Mono", 0, 1)
            cr.set_font_size(11.0)
            gap_c = 28.0
            metrics: List[Tuple[str, float, bool]] = []
            total_cw = 0.0
            for ci, cdict in enumerate(self.categories):
                clbl = ("◈ " if cdict.get("is_active_lib") else "") + str(cdict["label"])
                cext = cr.text_extents(clbl)
                metrics.append((clbl, cext.width, ci == self.cat_idx))
                total_cw += cext.width
            total_cw += gap_c * max(0, len(metrics) - 1)
            cx_cur = (w - total_cw) * 0.5
            for ci, (clbl, cw_m, is_sel) in enumerate(metrics):
                cr.set_source_rgba(1.0, 1.0, 1.0, (0.98 if is_sel else 0.52) * self.intro)
                cr.move_to(cx_cur, bar_y)
                cr.show_text(clbl)
                if is_sel:
                    cr.set_source_rgba(ar, ag, ab, 0.95 * self.intro)
                    cr.rectangle(cx_cur, bar_y + 7.0, cw_m, 2.0)
                    cr.fill()
                self.cat_hitboxes.append((cx_cur - 10.0, bar_y - 16.0, cw_m + 20.0, 28.0, ci))
                cx_cur += cw_m + gap_c

            # Micro-bouton options en bas à droite (icône engrenage vectorielle Cairo)
            gx, gy, gw, gh = w - 44.0, bar_y - 16.0, 26.0, 24.0
            self.gear_btn_box = (gx, gy, gw, gh)
            cr.set_source_rgba(0.06, 0.07, 0.10, 0.55 * self.intro)
            _draw_rounded_rect(cr, gx, gy, gw, gh, 6.0)
            cr.fill()
            gcx, gcy = gx + gw * 0.5, gy + gh * 0.5
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.80 * self.intro)
            cr.set_line_width(1.3)
            cr.arc(gcx, gcy, 3.2, 0.0, math.tau)
            cr.stroke()
            for ti in range(6):
                ang = ti * (math.tau / 6.0)
                cr.move_to(gcx + math.cos(ang) * 4.4, gcy + math.sin(ang) * 4.4)
                cr.line_to(gcx + math.cos(ang) * 6.5, gcy + math.sin(ang) * 6.5)
            cr.stroke()

            # Mini-menu options flottant (clic droit / M / ⚙)
            self.menu_hitboxes = []
            if self.menu_open:
                mw, mh = 210.0, 224.0
                mx_p = max(16.0, w - mw - 20.0)
                my_p = max(16.0, bar_y - mh - 24.0)
                cr.set_source_rgba(0.04, 0.05, 0.08, 0.92)
                _draw_rounded_rect(cr, mx_p, my_p, mw, mh, 6.0)
                cr.fill()
                cr.set_source_rgba(ar, ag, ab, 0.45)
                cr.set_line_width(1.0)
                _draw_rounded_rect(cr, mx_p, my_p, mw, mh, 6.0)
                cr.stroke()

                ry = my_p + 12.0
                cr.set_font_size(9.5)
                cr.set_source_rgba(0.7, 0.74, 0.8, 0.85)
                cr.move_to(mx_p + 12.0, ry + 8.0)
                cr.show_text("TRANSITION")
                ry += 18.0
                cur_tr = self.prefs.get("transition", "outer")
                for tid, tlbl in VALID_TRANSITIONS:
                    active_t = tid == cur_tr
                    if active_t:
                        cr.set_source_rgba(ar, ag, ab, 0.18)
                        _draw_rounded_rect(cr, mx_p + 8.0, ry, mw - 16.0, 22.0, 4.0)
                        cr.fill()
                    cr.set_source_rgba(1.0, 1.0, 1.0, 0.95 if active_t else 0.70)
                    cr.set_font_size(10.5)
                    cr.move_to(mx_p + 14.0, ry + 15.0)
                    cr.show_text(("● " if active_t else "  ") + tlbl)
                    self.menu_hitboxes.append((mx_p + 8.0, ry, mw - 16.0, 22.0, f"fx:{tid}"))
                    ry += 24.0

                ry += 6.0
                cr.set_source_rgba(1.0, 1.0, 1.0, 0.12)
                cr.rectangle(mx_p + 10.0, ry, mw - 20.0, 1.0)
                cr.fill()
                ry += 8.0

                aa_lbl = ("✓ " if self.auto_adapt else "  ") + "Auto-accent"
                cr.set_source_rgba(ar if self.auto_adapt else 1.0, ag if self.auto_adapt else 1.0, ab if self.auto_adapt else 1.0, 0.92)
                cr.move_to(mx_p + 14.0, ry + 15.0)
                cr.show_text(aa_lbl)
                self.menu_hitboxes.append((mx_p + 8.0, ry, mw - 16.0, 24.0, "toggle_auto_adapt"))
                ry += 26.0

                cr.set_source_rgba(0.92, 0.94, 0.98, 0.86)
                cr.move_to(mx_p + 14.0, ry + 15.0)
                cr.show_text("↗ Ouvrir Paramètres")
                self.menu_hitboxes.append((mx_p + 8.0, ry, mw - 16.0, 24.0, "open_settings"))

            return False

        def _on_destroy(self, *_args: Any) -> None:
            self._stop_worker = True
            self._decode_q.put(None)
            if self._anim_timer_id:
                GLib.source_remove(self._anim_timer_id)
                self._anim_timer_id = 0
            if self._sock_watch_id:
                GLib.source_remove(self._sock_watch_id)
                self._sock_watch_id = 0
            if self._sock_fd is not None:
                try:
                    self._sock_fd.close()
                except OSError:
                    pass
                self._sock_fd = None
            try:
                self._sock_path.unlink(missing_ok=True)
            except OSError:
                pass
            if Gtk.main_level() > 0:
                Gtk.main_quit()

    win = WallPickerWindow(initial_category)
    win.show_all()
    win.present()
    win.area.grab_focus()
    Gtk.main()
    return 0


def _self_test() -> int:
    import tempfile

    # 1. Géométrie courbe en cloche (boucle infinie n=12)
    slices = compute_slice_geometry(1440.0, 900.0, 12, 6.0, 6)
    assert len(slices) >= 9, f"Expected >=9 slices, got {len(slices)}"
    center = min(slices, key=lambda s: abs((s["x"] + s["w"] * 0.5) - 720.0))
    left_edge = min(slices, key=lambda s: s["x"])
    right_edge = max(slices, key=lambda s: s["x"])
    assert center["active"] is True
    assert center["h"] > left_edge["h"] and center["h"] > right_edge["h"]
    assert center["w"] > left_edge["w"] and center["w"] > right_edge["w"]
    for i in range(len(slices) - 1):
        gap = slices[i + 1]["x"] - (slices[i]["x"] + slices[i]["w"])
        assert gap >= 3.5 and gap <= 8.0, f"Unexpected slice gap: {gap}"
    for s in slices:
        assert s["w"] > 0 and s["h"] > 0 and math.isfinite(s["x"]) and math.isfinite(s["parallax"])
    assert hit_test_slice(slices, center["x"] + center["w"] * 0.5, center["y"] + center["h"] * 0.5) is center
    assert hit_test_slice(slices, 5.0, 5.0) is None

    # 2. Petit ensemble (n=3, non dupliqué)
    s_small = compute_slice_geometry(1440.0, 900.0, 3, 1.0, 1)
    assert len(s_small) == 3

    # 3. Préférences + catalogue bibliothèques
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        pfile = td_p / "wallpicker.json"
        save_picker_prefs({"transition": "wipe", "duration_ms": 500, "last_category": "THÈMES"}, pfile)
        loaded = load_picker_prefs(pfile)
        assert loaded["transition"] == "wipe" and loaded["duration_ms"] == 500 and loaded["last_category"] == "THÈMES"

        gal = td_p / "bg"
        gal.mkdir()
        img1 = gal / "a.png"
        img2 = gal / "b.png"
        img1.write_bytes(b"PNG")
        img2.write_bytes(b"PNG")
        cfg = td_p / "wallpaper.json"
        WALL_MOD.save_wallpaper_libraries({"Noir Manga": [str(img1), str(img2)]}, "Noir Manga", True, cfg_path=cfg)
        cat = build_picker_catalog(cfg_path=cfg, gallery_dirs=[gal])
        ids = [c["id"] for c in cat["categories"]]
        assert "TOUS" in ids and "BIBLIOTHÈQUES" in ids and "NOIR MANGA" in ids and "THÈMES" in ids
        assert len(cat["categories"][0]["items"]) == 2

    print("WALLPICKER SELF-TEST OK")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Project_K — Sélecteur interactif de thèmes & fonds (style 43PR)")
    parser.add_argument("--self-test", action="store_true", help="Exécute l'auto-test sans interface graphique")
    parser.add_argument("--category", type=str, default="", help="Catégorie initiale (TOUS, BIBLIOTHÈQUES, THÈMES ou nom de bibliothèque)")
    args = parser.parse_args(argv)

    if args.self_test:
        return _self_test()

    # Singleton toggle : un second Super+W referme instantanément le carrousel
    if send_picker_ipc("CLOSE"):
        return 0

    return run_gui(args.category)


if __name__ == "__main__":
    sys.exit(main())
