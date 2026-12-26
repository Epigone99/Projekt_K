#!/usr/bin/env python3
"""
Project_K — Second Cerveau 3D Orbital & Neural (`overlay-os/spatial/pk-spatial3d.py`).
Inspiré de l'esthétique Neomas (`refs/`) harmonisée au brutalisme minimal monochrome + accent :
- Processus éphémère à la demande : **0 Mo RAM** quand fermé, **0 % CPU au repos** (rendu piloté
  strictement à la demande via `_ensure_tick()`, auto-arrêt dès stabilisation).
- Noyau cristallin central 3D, anneaux orbitaux gradués, méridiens, repère zénithal `2026`.
- 2 modes de vue avec morphing 3D fluide : `Planetary` (bouquets de clusters) ↔ `Neural` (sphère Fibonacci).
- Ingestion automatique des notes Markdown (`~/Project_K_Data/Notes/*.md`), du Kanban (`kanban.json`)
  et persistance dédiée (`~/.config/project_k/second_brain.json`).
- Dock IA contextuel façon Neo (4 actions rapides + champ libre relié à `ProjectKAIAgent` avec repli local).
"""

from __future__ import annotations

import argparse
from datetime import datetime
import io
import json
import math
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import threading
import time
import uuid
from typing import Any, Dict, List, Optional, Set, Tuple

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, Pango  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if not (PROJECT_ROOT / "app").is_dir():
    for cand in (Path.home() / "Project_k", Path.home() / "Home" / "PProjets" / "Project_k"):
        if (cand / "app").is_dir():
            PROJECT_ROOT = cand
            break
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.theme_engine import ThemeEngine, _hex_to_rgb  # noqa: E402

_IGNORE_TITLES = {
    "PROJECT_K // BAR",
    "PROJECT_K // WALLPAPER",
    "PROJECT_K // LOCK",
    "PROJECT_K // NOTIFY",
    "PROJECT_K // AVATAR",
    "PROJECT_K // SPATIAL 3D",
}

_TAG_RE = re.compile(r"(?:^|\s)#([A-Za-zÀ-ÿ0-9_-]{2,28})")
_WIKILINK_RE = re.compile(r"\[\[([^\]]+)\]\]")
_TASK_RE = re.compile(r"^\s*-\s*\[([ xX])\]\s*(.*)$")
_WORD_RE = re.compile(r"[A-Za-zÀ-ÿ0-9]{4,}")

_STOPWORDS = {
    "avec", "dans", "pour", "plus", "sans", "sous", "chez", "vers", "cette", "comme", "tout", "tous",
    "toute", "toutes", "être", "avoir", "faire", "fait", "aussi", "mais", "donc", "alors", "entre",
    "note", "notes", "mode", "page", "lien", "liens", "système", "system", "projet", "project",
    "this", "that", "with", "from", "your", "have", "will", "into", "over", "node", "nodes", "data",
    "test", "tests", "idée", "idées", "vous", "nous", "elles", "leur", "leurs", "sont", "était",
    "autre", "autres", "même", "encore", "très", "bien", "peut", "puis", "voir", "ici", "déjà",
}


# ── Helpers chemins dynamiques (isolation stricte de HOME) ────────────────


def second_brain_path() -> Path:
    env_p = os.environ.get("PROJECT_K_SECOND_BRAIN_PATH", "").strip()
    if env_p:
        return Path(os.path.expanduser(env_p))
    return Path.home() / ".config" / "project_k" / "second_brain.json"


def _notes_dir() -> Path:
    env_d = os.environ.get("PROJECT_K_NOTES_DIR", "").strip()
    if env_d:
        return Path(os.path.expanduser(env_d))
    return Path.home() / "Project_K_Data" / "Notes"


def _kanban_path() -> Path:
    env_p = os.environ.get("PROJECT_K_KANBAN_PATH", "").strip()
    if env_p:
        return Path(os.path.expanduser(env_p))
    return Path.home() / "Project_K_Data" / "kanban.json"


def _slug_id(text: str) -> str:
    clean = re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).strip("_")
    return clean[:32] or uuid.uuid4().hex[:8]


def _safe_md_filename(title: str) -> str:
    clean = re.sub(r"[^\w\s.-]+", "", (title or "").strip(), flags=re.UNICODE).strip()
    clean = re.sub(r"\s+", "_", clean)
    if not clean:
        clean = f"note_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    if not clean.lower().endswith(".md"):
        clean += ".md"
    return clean


# ── Helpers Hyprland & compatibilité historique ───────────────────────────


def _hypr_sock() -> Optional[Path]:
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "").strip()
    if not sig:
        return None
    xdg = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}").strip()
    for base in (Path(xdg) / "hypr" / sig, Path("/tmp/hypr") / sig):
        cand = base / ".socket.sock"
        if cand.exists():
            return cand
    return None


def _hypr_json(cmd: bytes) -> Any:
    sp = _hypr_sock()
    if sp is None:
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(0.15)
            s.connect(str(sp))
            s.sendall(cmd)
            chunks: List[bytes] = []
            while True:
                b = s.recv(4096)
                if not b:
                    break
                chunks.append(b)
        return json.loads(b"".join(chunks).decode("utf-8", errors="ignore") or "null")
    except Exception:
        return None


def _hypr_active_ws_id() -> int:
    data = _hypr_json(b"j/activeworkspace")
    if isinstance(data, dict):
        try:
            return int(data.get("id", 1) or 1)
        except Exception:
            pass
    return 1


def list_live_windows() -> List[Dict[str, Any]]:
    """Lit les fenêtres Hyprland actives avec géométrie `at`/`size` (ou démo en dry-run)."""
    if os.environ.get("PROJECT_K_DRY_RUN") != "1":
        raw = _hypr_json(b"j/clients")
        if isinstance(raw, list):
            out: List[Dict[str, Any]] = []
            for c in raw:
                if not isinstance(c, dict) or c.get("mapped") is False or c.get("hidden") is True:
                    continue
                t = str(c.get("title") or "").strip()
                if t in _IGNORE_TITLES:
                    continue
                ws = c.get("workspace") if isinstance(c.get("workspace"), dict) else {}
                at = c.get("at") if isinstance(c.get("at"), (list, tuple)) else [0, 0]
                sz = c.get("size") if isinstance(c.get("size"), (list, tuple)) else [0, 0]
                out.append(
                    {
                        "address": str(c.get("address") or ""),
                        "title": t or str(c.get("class") or "fenêtre"),
                        "class": str(c.get("class") or ""),
                        "ws_id": int(ws.get("id", 1) or 1),
                        "at": [int(at[0]), int(at[1])],
                        "size": [int(sz[0]), int(sz[1])],
                        "focus_hist": int(c.get("focusHistoryID", 99) if c.get("focusHistoryID") is not None else 99),
                    }
                )
            out.sort(key=lambda x: (x["focus_hist"], x["ws_id"], x["title"].lower()))
            return out
    return [
        {"address": "demo1", "title": "Terminal Kitty", "class": "kitty", "ws_id": 1, "at": [40, 60], "size": [700, 480], "focus_hist": 0},
        {"address": "demo2", "title": "Zen Browser", "class": "zen", "ws_id": 1, "at": [760, 60], "size": [640, 480], "focus_hist": 1},
        {"address": "demo3", "title": "Agent IA Core", "class": "pk-agent", "ws_id": 2, "at": [100, 100], "size": [520, 620], "focus_hist": 2},
        {"address": "demo4", "title": "Paramètres OS", "class": "pk-settings", "ws_id": 3, "at": [140, 80], "size": [860, 640], "focus_hist": 3},
        {"address": "demo5", "title": "Performances", "class": "pk-perf", "ws_id": 4, "at": [120, 90], "size": [820, 560], "focus_hist": 4},
    ]


def _pixbuf_to_cairo_surface(pb: GdkPixbuf.Pixbuf) -> cairo.ImageSurface:
    """Convertit un GdkPixbuf en cairo.ImageSurface ARGB32 (pur GTK/Cairo sans PIL)."""
    png_ok, buf = pb.save_to_bufferv("png", [], [])
    if not png_ok:
        raise RuntimeError("pixbuf png encode failed")
    return cairo.ImageSurface.create_from_png(io.BytesIO(buf))


def _load_wallpaper_info() -> Tuple[Optional[Path], Optional[cairo.ImageSurface]]:
    """Charge le chemin et la surface du fond d'écran actif (voile atmosphérique très subtil)."""
    candidates: List[Path] = []
    cfg_p = Path.home() / ".config" / "project_k" / "wallpaper.json"
    try:
        if cfg_p.is_file():
            wcfg = json.loads(cfg_p.read_text(encoding="utf-8"))
            if isinstance(wcfg, dict) and wcfg.get("mode") == "image" and wcfg.get("path"):
                candidates.append(Path(os.path.expanduser(str(wcfg["path"]))))
    except Exception:
        pass
    candidates.append(Path.home() / ".cache" / "project_k" / "wallpaper.png")
    for p in candidates:
        if p.is_file():
            try:
                pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(p), 960, 540, False)
                return p, _pixbuf_to_cairo_surface(pb)
            except Exception:
                continue
    return None, None


def _load_wallpaper_surface() -> Optional[cairo.ImageSurface]:
    return _load_wallpaper_info()[1]


def classify_wallpaper_scene(
    img_path: Optional[Path] = None,
    wall_surf: Optional[cairo.ImageSurface] = None,
) -> str:
    """Classe rapidement le fond actif en ambiance 3D (`cyber_city`, `monochrome_noir`, `cosmic_void`)."""
    name = (img_path.name if img_path is not None else "").lower()
    if any(k in name for k in ("city", "ville", "cyber", "neon", "street", "tokyo", "night", "rain")):
        return "cyber_city"
    if any(k in name for k in ("cosmic", "space", "star", "galaxy", "nebula", "orbit")):
        return "cosmic_void"
    if wall_surf is not None:
        try:
            sw, sh = wall_surf.get_width(), wall_surf.get_height()
            stride = wall_surf.get_stride()
            data = wall_surf.get_data()
            sat_sum = 0.0
            lum_sum = 0.0
            cnt = 0
            step_x = max(1, sw // 18)
            step_y = max(1, sh // 12)
            for y in range(0, sh, step_y):
                row = y * stride
                for x in range(0, sw, step_x):
                    idx = row + x * 4
                    b, g, r = data[idx] / 255.0, data[idx + 1] / 255.0, data[idx + 2] / 255.0
                    mx, mn = max(r, g, b), min(r, g, b)
                    lum = (mx + mn) * 0.5
                    sat = 0.0 if mx == mn else (mx - mn) / max(1e-4, 1.0 - abs(2.0 * lum - 1.0))
                    sat_sum += sat
                    lum_sum += lum
                    cnt += 1
            if cnt > 0:
                if (sat_sum / cnt) > 0.24:
                    return "cyber_city"
                if (lum_sum / cnt) < 0.14:
                    return "cosmic_void"
        except Exception:
            pass
    return "monochrome_noir"


def _win_thumbs_dir() -> Path:
    d = Path.home() / ".cache" / "project_k" / "win_thumbs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _capture_window_previews(windows: List[Dict[str, Any]]) -> Dict[str, cairo.ImageSurface]:
    """Conservé pour rétro-compatibilité API ; retourne vide en dry-run ou sans fenêtres."""
    previews: Dict[str, cairo.ImageSurface] = {}
    if not windows or os.environ.get("PROJECT_K_DRY_RUN") == "1" or not os.environ.get("WAYLAND_DISPLAY"):
        return previews
    return previews


def focus_hypr_window(address: str) -> None:
    if not address or address.startswith("demo"):
        return
    sp = _hypr_sock()
    if sp is not None:
        for cmd in (
            f"dispatch focuswindow address:{address}",
            f'dispatch hl.dsp.focus({{ window = "address:{address}" }})',
        ):
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                    s.settimeout(0.12)
                    s.connect(str(sp))
                    s.sendall(cmd.encode("utf-8"))
                    rep = s.recv(1024).decode("utf-8", errors="ignore").lower()
                if "error:" not in rep and "dispatch in lua" not in rep:
                    return
            except Exception:
                pass


def build_room_quads(windows: List[Dict[str, Any]], radius: float = 4.6) -> List[Dict[str, Any]]:
    """Place la fenêtre active droit devant `(0, 0, -radius)` et les autres en arc 360°."""
    if not windows:
        return []
    n = len(windows)
    quads: List[Dict[str, Any]] = []
    for i, w in enumerate(windows):
        angle = 0.0 if i == 0 else (i / n) * math.tau
        cx = math.sin(angle) * radius
        cz = -math.cos(angle) * radius
        cy = 0.12 + (0.20 if (i % 2 == 1 and n > 3) else 0.0)
        nx, nz = -math.sin(angle), math.cos(angle)
        quads.append({**w, "pos": (cx, cy, cz), "w": 2.45, "h": 1.54, "normal": (nx, 0.0, nz), "angle": angle})
    return quads


def project_point(
    pt: Tuple[float, float, float],
    cam_pos: Tuple[float, float, float],
    yaw: float,
    pitch: float,
    screen_w: float,
    screen_h: float,
    fov_deg: float = 68.0,
    near: float = 0.25,
) -> Optional[Tuple[float, float, float]]:
    """Projette un point 3D monde vers `(sx, sy, depth)` ou `None` si derrière la caméra."""
    dx, dy, dz = pt[0] - cam_pos[0], pt[1] - cam_pos[1], pt[2] - cam_pos[2]
    cyaw, syaw = math.cos(yaw), math.sin(yaw)
    cp, sp = math.cos(pitch), math.sin(pitch)
    rx = dx * cyaw + dz * syaw
    rz_raw = -dx * syaw + dz * cyaw
    depth = -rz_raw * cp + dy * sp
    if depth < near:
        return None
    ry = dy * cp + rz_raw * sp
    focal = (screen_h * 0.5) / math.tan(math.radians(fov_deg * 0.5))
    return (screen_w * 0.5 + rx * (focal / depth), screen_h * 0.5 - ry * (focal / depth), depth)


def project_quad(
    quad: Dict[str, Any],
    cam_pos: Tuple[float, float, float],
    yaw: float,
    pitch: float,
    screen_w: float,
    screen_h: float,
) -> Optional[Tuple[List[Tuple[float, float]], float]]:
    cx, cy, cz = quad["pos"]
    nx, _ny, nz = quad["normal"]
    mag = math.hypot(nx, nz) or 1.0
    nx, nz = nx / mag, nz / mag
    tx, tz = -nz, nx
    hw, hh = quad["w"] * 0.5, quad["h"] * 0.5
    corners = [
        (cx - tx * hw, cy + hh, cz - tz * hw),
        (cx + tx * hw, cy + hh, cz + tz * hw),
        (cx + tx * hw, cy - hh, cz + tz * hw),
        (cx - tx * hw, cy - hh, cz - tz * hw),
    ]
    pts: List[Tuple[float, float]] = []
    depths: List[float] = []
    for c in corners:
        pr = project_point(c, cam_pos, yaw, pitch, screen_w, screen_h)
        if pr is None:
            return None
        pts.append((pr[0], pr[1]))
        depths.append(pr[2])
    return pts, sum(depths) / len(depths)


def point_in_poly(mx: float, my: float, pts: List[Tuple[float, float]]) -> bool:
    inside = False
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        if ((y1 > my) != (y2 > my)) and (mx < (x2 - x1) * (my - y1) / ((y2 - y1) + 1e-9) + x1):
            inside = not inside
    return inside


# ── Géométrie Orbitale & Neuronale 3D ─────────────────────────────────────


def get_zoom_tier(distance: float) -> str:
    """Retourne le palier sémantique (`NEAR` / `MID` / `FAR`) selon la distance caméra."""
    d = float(distance)
    if d < 6.0:
        return "NEAR"
    if d <= 11.5:
        return "MID"
    return "FAR"


def orbit_camera_pos(
    focus: Tuple[float, float, float],
    yaw: float,
    pitch: float,
    distance: float,
) -> Tuple[float, float, float]:
    """Calcule la position caméra orbitant autour de `focus` compatible avec `project_point`."""
    cp = math.cos(pitch)
    return (
        focus[0] - math.sin(yaw) * cp * distance,
        focus[1] - math.sin(pitch) * distance,
        focus[2] + math.cos(yaw) * cp * distance,
    )


def _rot_xz(x: float, y: float, z: float, tx: float, tz: float) -> Tuple[float, float, float]:
    """Applique une inclinaison X puis Z sur un point 3D (utilisé au pré-calcul des anneaux)."""
    cx, sx = math.cos(tx), math.sin(tx)
    y1 = y * cx - z * sx
    z1 = y * sx + z * cx
    cz, sz = math.cos(tz), math.sin(tz)
    return x * cz - y1 * sz, x * sz + y1 * cz, z1


def _build_glow_sprite(r: float, g: float, b: float, size: int = 48) -> cairo.ImageSurface:
    """Pré-calcule un sprite halo radial ARGB32 (évite les RadialGradient par frame)."""
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
    cr = cairo.Context(surf)
    half = size * 0.5
    grad = cairo.RadialGradient(half, half, 0.5, half, half, half)
    grad.add_color_stop_rgba(0.0, 1.0, 1.0, 1.0, 0.48)
    grad.add_color_stop_rgba(0.28, r, g, b, 0.36)
    grad.add_color_stop_rgba(0.65, r, g, b, 0.10)
    grad.add_color_stop_rgba(1.0, r, g, b, 0.0)
    cr.set_source(grad)
    cr.rectangle(0, 0, size, size)
    cr.fill()
    return surf


def _fibonacci_sphere_dir(index: int, total: int) -> Tuple[float, float, float]:
    n = max(1, total)
    golden = math.pi * (3.0 - math.sqrt(5.0))
    y = 1.0 - (index / max(1.0, float(n - 1))) * 2.0 if n > 1 else 0.0
    radius = math.sqrt(max(0.0, 1.0 - y * y))
    theta = golden * index
    return math.cos(theta) * radius, y, math.sin(theta) * radius


def compute_node_visual_radius(kind: str, sub_count: int, depth: float) -> float:
    """Calcule le rayon d'affichage d'un nœud : plus il a de sous-nœuds / liens, plus il est gros."""
    sc = max(0, int(sub_count))
    dp = max(1.5, float(depth))
    if kind == "cluster":
        return max(7.5, min(26.0, (54.0 + min(120.0, sc * 15.0)) / dp))
    return max(4.2, min(20.0, (34.0 + min(96.0, sc * 13.0)) / dp))


def _cairo_round_rect(cr: cairo.Context, x: float, y: float, w: float, h: float, r: float) -> None:
    rr = max(0.0, min(r, w * 0.5, h * 0.5))
    cr.new_sub_path()
    cr.arc(x + w - rr, y + rr, rr, -math.pi * 0.5, 0.0)
    cr.arc(x + w - rr, y + h - rr, rr, 0.0, math.pi * 0.5)
    cr.arc(x + rr, y + h - rr, rr, math.pi * 0.5, math.pi)
    cr.arc(x + rr, y + rr, rr, math.pi, math.pi * 1.5)
    cr.close_path()


def compute_brain_layouts(graph: Dict[str, Any]) -> Dict[str, Any]:
    """
    Calcule les coordonnées 3D `planetary` (grappes compactes autour de chaque hub + micro-orbites
    pour les sous-nœuds `parent_id`) et `neural` (lobes serrés autour des pôles).
    """
    clusters = list(graph.get("clusters") or [])
    nodes = list(graph.get("nodes") or [])

    cluster_pos: Dict[str, Dict[str, Tuple[float, float, float]]] = {}
    node_pos: Dict[str, Dict[str, Tuple[float, float, float]]] = {}

    n_cl = max(1, len(clusters))
    ring_radii = (3.3, 4.5) if n_cl <= 6 else (3.1, 4.4, 5.6)
    cluster_angles: Dict[str, float] = {}

    # 1. Placement équilibré des hubs de branches
    for i, cl in enumerate(clusters):
        cid = str(cl["id"])
        ring_idx = i % len(ring_radii)
        r_plan = ring_radii[ring_idx]
        ang = (i / n_cl) * math.tau + ring_idx * 0.35
        tilt = 0.14 if ring_idx == 0 else (-0.18 if ring_idx == 1 else 0.12)
        px = math.cos(ang) * r_plan
        pz = math.sin(ang) * r_plan
        py = math.sin(ang + ring_idx * 1.1) * r_plan * tilt * 0.55
        cluster_angles[cid] = ang

        dir_x, dir_y, dir_z = _fibonacci_sphere_dir(i, n_cl)
        r_neur = 2.5 + (i % 2) * 0.75
        cluster_pos[cid] = {
            "planetary": (px, py, pz),
            "neural": (dir_x * r_neur, dir_y * r_neur * 0.85, dir_z * r_neur),
        }

    # 2. Groupement hiérarchique par branche puis par parent_id
    by_cl: Dict[str, List[Dict[str, Any]]] = {}
    children_of: Dict[str, List[Dict[str, Any]]] = {}
    all_nids = {str(nd["id"]) for nd in nodes}
    for nd in nodes:
        pid = str(nd.get("parent_id") or "").strip()
        if pid and pid in all_nids and pid != str(nd["id"]):
            children_of.setdefault(pid, []).append(nd)
        else:
            by_cl.setdefault(str(nd.get("cluster_id") or "cl_connaissances"), []).append(nd)

    def _apply_custom(nd_obj: Dict[str, Any], p_xyz: Tuple[float, float, float]) -> Tuple[float, float, float]:
        cpos = nd_obj.get("custom_pos")
        if isinstance(cpos, (list, tuple)) and len(cpos) == 3:
            try:
                return float(cpos[0]), float(cpos[1]), float(cpos[2])
            except (TypeError, ValueError):
                pass
        return p_xyz

    # Placement des nœuds directs en grappe compacte et lisible autour de leur hub
    for cl_i, cl in enumerate(clusters):
        cid = str(cl["id"])
        c_members = by_cl.get(cid, [])
        m_count = max(1, len(c_members))
        hub_p = cluster_pos[cid]["planetary"]
        hub_n = cluster_pos[cid]["neural"]
        base_ang = cluster_angles.get(cid, 0.0)
        ux, uz = math.cos(base_ang), math.sin(base_ang)
        tx, tz = -uz, ux

        for j, nd in enumerate(c_members):
            nid = str(nd["id"])
            spread = ((j / max(1, m_count - 1)) - 0.5) * 1.16 if m_count > 1 else 0.0
            out_dist = 0.68 + (j % 3) * 0.14
            layer_lift = (0.28 if (j % 2 == 0) else -0.26) + (j % 3 - 1) * 0.10
            p_xyz = _apply_custom(
                nd,
                (
                    hub_p[0] + ux * out_dist + tx * spread,
                    hub_p[1] + layer_lift,
                    hub_p[2] + uz * out_dist + tz * spread,
                ),
            )
            ldx, ldy, ldz = _fibonacci_sphere_dir(j + cl_i * 2, m_count + 1)
            lobe_r = 0.60 + (j % 3) * 0.15
            node_pos[nid] = {
                "planetary": p_xyz,
                "neural": (hub_n[0] + ldx * lobe_r, hub_n[1] + ldy * lobe_r, hub_n[2] + ldz * lobe_r),
            }

    # Placement récursif des sous-nœuds en micro-orbite serrée (0.52..0.72) autour de leur parent
    pending = [nid for nid in children_of if nid in node_pos]
    visited_sub: Set[str] = set()
    while pending:
        pid = pending.pop(0)
        if pid in visited_sub:
            continue
        visited_sub.add(pid)
        kids = children_of.get(pid, [])
        p_plan = node_pos[pid]["planetary"]
        p_neur = node_pos[pid]["neural"]
        k_count = max(1, len(kids))
        for k_i, k_nd in enumerate(kids):
            knid = str(k_nd["id"])
            kang = (k_i / k_count) * math.tau + 0.45
            krad = 0.52 + (k_i % 2) * 0.20
            ky = 0.18 if (k_i % 2 == 0) else -0.18
            k_plan = _apply_custom(k_nd, (p_plan[0] + math.cos(kang) * krad, p_plan[1] + ky, p_plan[2] + math.sin(kang) * krad))
            k_neur = (p_neur[0] + math.cos(kang) * 0.50, p_neur[1] + ky * 0.85, p_neur[2] + math.sin(kang) * 0.50)
            node_pos[knid] = {"planetary": k_plan, "neural": k_neur}
            if knid in children_of:
                pending.append(knid)

    # Filet de sécurité si un parent_id formait un cycle ou manquait
    for nd in nodes:
        nid = str(nd["id"])
        if nid not in node_pos:
            cid = str(nd.get("cluster_id") or "")
            hp = cluster_pos.get(cid, {"planetary": (2.2, 0.0, 0.0), "neural": (2.0, 0.0, 0.0)})
            node_pos[nid] = {
                "planetary": _apply_custom(nd, (hp["planetary"][0] + 0.65, hp["planetary"][1] + 0.2, hp["planetary"][2])),
                "neural": (hp["neural"][0] + 0.55, hp["neural"][1] + 0.15, hp["neural"][2]),
            }

    # 3. Anneaux orbitaux sobres alignés sur les 2–3 orbites
    rings: List[Dict[str, Any]] = [
        {"radius": 3.3, "tilt_x": 0.06, "tilt_z": -0.04, "kind": "orbit"},
        {"radius": 4.5, "tilt_x": -0.08, "tilt_z": 0.05, "kind": "orbit"},
        {"radius": 5.0, "tilt_x": 1.15, "tilt_z": 0.25, "kind": "meridian"},
    ]
    for ri, ring in enumerate(rings):
        rad = float(ring["radius"])
        tx = float(ring["tilt_x"])
        tz = float(ring["tilt_z"])
        is_mer = ring["kind"] == "meridian"
        segs = 40 if is_mer else 48
        pts: List[Tuple[float, float, float]] = []
        for s in range(segs + 1):
            ang = (s / segs) * math.tau
            pts.append(_rot_xz(math.cos(ang) * rad, 0.0, math.sin(ang) * rad, tx, tz))
        ring["points"] = pts
        ticks: List[Tuple[Tuple[float, float, float], Tuple[float, float, float]]] = []
        if not is_mer and ri == 1:
            for deg in range(0, 360, 15):
                ang = math.radians(deg)
                ca, sa = math.cos(ang), math.sin(ang)
                r_in = rad - 0.12
                r_out = rad + (0.16 if deg % 45 == 0 else 0.08)
                ticks.append((
                    _rot_xz(ca * r_in, 0.0, sa * r_in, tx, tz),
                    _rot_xz(ca * r_out, 0.0, sa * r_out, tx, tz),
                ))
        ring["ticks"] = ticks

    stars: List[Tuple[float, float, float, float]] = []

    return {
        "clusters": cluster_pos,
        "nodes": node_pos,
        "rings": rings,
        "stars": stars,
    }


# ── Moteur de Graphe & Persistance (SecondBrainStore) ─────────────────────


def _extract_keywords(text: str) -> Set[str]:
    words = {w.lower() for w in _WORD_RE.findall(text or "")}
    return {w for w in words if w not in _STOPWORDS and not w.isdigit()}


def _default_starter_data() -> Dict[str, Any]:
    """Base de données IA épurée (3 pôles, 6 fiches utiles) — zéro bruit décoratif."""
    clusters = [
        {"id": "cl_machine", "name": "Machine & Système", "color_slot": 0},
        {"id": "cl_projets", "name": "Projets", "color_slot": 1},
        {"id": "cl_connaissances", "name": "Connaissances & IA", "color_slot": 0},
    ]
    raw_nodes = [
        ("n_machine_spec", "cl_machine", "Configuration PC", "OS Arch/Hyprland Project_K, environnement matériel/logiciel, priorité RAM/CPU 0 % au repos."),
        ("n_machine_rules", "cl_machine", "Règles Système", "Langue FR, esthétique verre obsidienne monochrome, règles strictes d'utilisation du PC."),
        ("n_proj_main", "cl_projets", "Projet Principal", "Objectif, architecture et dossiers du projet actif de l'utilisateur."),
        ("n_proj_tasks", "cl_projets", "Priorités Actives", "Tâches en cours et prochaines étapes pour guider l'IA."),
        ("n_ia_context", "cl_connaissances", "Profil Utilisateur", "Préférences, habitudes de travail et informations durables pour l'Agent IA."),
        ("n_ia_memoire", "cl_connaissances", "Mémoire & Notes", "Faits techniques, procédures et références partagées avec l'IA."),
    ]
    nodes = [
        {
            "id": nid,
            "title": title,
            "cluster_id": cid,
            "parent_id": "",
            "content": content,
            "tags": [cid.replace("cl_", "")],
            "source": "starter",
            "md_path": "",
            "tasks_done": 0,
            "tasks_total": 0,
        }
        for nid, cid, title, content in raw_nodes
    ]
    edges = [
        {"src": "n_machine_spec", "dst": "n_machine_rules", "kind": "semantic"},
        {"src": "n_proj_main", "dst": "n_proj_tasks", "kind": "semantic"},
        {"src": "n_ia_context", "dst": "n_ia_memoire", "kind": "semantic"},
    ]
    objectives = [
        {"id": "obj_1", "text": "Compléter le profil et la config PC pour l'IA", "done": False, "cluster_id": "cl_machine", "source": "starter"},
        {"id": "obj_2", "text": "Décrire ton projet principal et ses priorités", "done": False, "cluster_id": "cl_projets", "source": "starter"},
    ]
    return {
        "clusters": clusters,
        "nodes": nodes,
        "edges": edges,
        "objectives": objectives,
        "prefs": {"mode": "planetary", "show_all_links": False, "locked": True},
    }


class SecondBrainStore:
    """Ingère les notes Markdown et le Kanban en lecture seule, et persiste le graphe utilisateur."""

    def __init__(
        self,
        brain_path: Optional[Path] = None,
        notes_dir: Optional[Path] = None,
        kanban_path: Optional[Path] = None,
    ) -> None:
        self._explicit_brain_path = brain_path
        self._explicit_notes_dir = notes_dir
        self._explicit_kanban_path = kanban_path
        self._state: Dict[str, Any] = self._load_state()

    @property
    def brain_path(self) -> Path:
        return Path(self._explicit_brain_path) if self._explicit_brain_path is not None else second_brain_path()

    @property
    def notes_dir(self) -> Path:
        return Path(self._explicit_notes_dir) if self._explicit_notes_dir is not None else _notes_dir()

    @property
    def kanban_path(self) -> Path:
        return Path(self._explicit_kanban_path) if self._explicit_kanban_path is not None else _kanban_path()

    def _can_write_brain(self) -> bool:
        if os.environ.get("PROJECT_K_DRY_RUN") != "1":
            return True
        return bool(self._explicit_brain_path is not None or os.environ.get("PROJECT_K_SECOND_BRAIN_PATH", "").strip())

    def _can_write_notes(self) -> bool:
        if os.environ.get("PROJECT_K_DRY_RUN") != "1":
            return True
        return bool(self._explicit_notes_dir is not None or os.environ.get("PROJECT_K_NOTES_DIR", "").strip())

    def _maybe_migrate_legacy_starter(self, raw: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Remplace l'ancien starter Projet Alpha/Beta uniquement si l'utilisateur n'a rien créé ni modifié."""
        clusters = list(raw.get("clusters") or [])
        nodes = list(raw.get("nodes") or [])
        if not clusters or not nodes:
            return None
        has_legacy = any(isinstance(c, dict) and str(c.get("id")) == "cl_projet_alpha" for c in clusters)
        all_starter = all(isinstance(n, dict) and str(n.get("source") or "") == "starter" for n in nodes)
        if has_legacy and all_starter:
            fresh = _default_starter_data()
            if isinstance(raw.get("prefs"), dict):
                fresh["prefs"].update(raw["prefs"])
            return fresh
        return None

    def _load_state(self) -> Dict[str, Any]:
        bp = self.brain_path
        if bp.is_file():
            try:
                raw = json.loads(bp.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    migrated = self._maybe_migrate_legacy_starter(raw)
                    if migrated is not None:
                        self._state = migrated
                        self._persist_state()
                        return migrated
                    return {
                        "clusters": list(raw.get("clusters") or []),
                        "nodes": list(raw.get("nodes") or []),
                        "edges": list(raw.get("edges") or []),
                        "objectives": list(raw.get("objectives") or []),
                        "prefs": dict(raw.get("prefs") or {}),
                    }
            except Exception:
                pass
        return {"clusters": [], "nodes": [], "edges": [], "objectives": [], "prefs": {}}

    def _persist_state(self) -> None:
        if not self._can_write_brain():
            return
        bp = self.brain_path
        try:
            bp.parent.mkdir(parents=True, exist_ok=True)
            tmp = bp.with_name(f".{bp.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(self._state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            tmp.replace(bp)
        except OSError:
            pass

    def _read_markdown_notes(self) -> List[Dict[str, Any]]:
        ndir = self.notes_dir
        if not ndir.is_dir():
            return []
        notes: List[Dict[str, Any]] = []
        for p in sorted(ndir.glob("*.md"), key=lambda x: x.stat().st_mtime, reverse=True):
            try:
                content = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            title = p.stem.replace("_", " ").strip() or p.name
            for ln in content.splitlines():
                st = ln.strip()
                if st:
                    title = re.sub(r"^#{1,6}\s*", "", st).strip() or title
                    break
            tags: List[str] = []
            for ln in content.splitlines():
                if ln.lstrip().startswith("#"):
                    continue
                for m in _TAG_RE.finditer(ln):
                    tg = m.group(1).strip()
                    if tg and tg.lower() not in {t.lower() for t in tags}:
                        tags.append(tg)
            wikilinks: List[str] = []
            for m in _WIKILINK_RE.finditer(content):
                raw_target = m.group(1).split("|", 1)[0].strip()
                if raw_target:
                    wikilinks.append(raw_target)
            t_done = 0
            t_total = 0
            for ln in content.splitlines():
                tm = _TASK_RE.match(ln)
                if tm:
                    t_total += 1
                    if tm.group(1).lower() == "x":
                        t_done += 1
            notes.append(
                {
                    "id": f"md_{_slug_id(p.stem)}",
                    "title": title[:48],
                    "stem": p.stem,
                    "content": content,
                    "tags": tags,
                    "wikilinks": wikilinks,
                    "md_path": str(p),
                    "tasks_done": t_done,
                    "tasks_total": t_total,
                    "source": "markdown",
                }
            )
        return notes

    def _read_kanban_objectives(self) -> List[Dict[str, Any]]:
        kp = self.kanban_path
        if not kp.is_file():
            return []
        try:
            raw = json.loads(kp.read_text(encoding="utf-8"))
        except Exception:
            return []
        if not isinstance(raw, dict):
            return []
        boards = raw.get("boards") if isinstance(raw.get("boards"), dict) else {}
        active_b = str(raw.get("active_board") or "")
        cards = boards.get(active_b) if active_b in boards else next(iter(boards.values()), [])
        if not isinstance(cards, list):
            return []
        out: List[Dict[str, Any]] = []
        for c in cards:
            if not isinstance(c, dict):
                continue
            col = str(c.get("col") or "todo").lower()
            if col not in ("doing", "todo"):
                continue
            title = str(c.get("title") or "").strip()
            if not title:
                continue
            cid = f"cl_{_slug_id(str(c.get('tag') or 'projets'))}"
            out.append(
                {
                    "id": f"kb_{c.get('id') or _slug_id(title)}",
                    "text": title,
                    "done": False,
                    "cluster_id": cid,
                    "source": "kanban",
                }
            )
            if len(out) >= 6:
                break
        return out

    def build_graph(self) -> Dict[str, Any]:
        """Assemble le graphe complet (notes Markdown + état persistant + objectifs Kanban)."""
        md_notes = self._read_markdown_notes()
        has_persisted = bool(self._state.get("nodes") or self._state.get("clusters"))
        use_starter = (not has_persisted) and len(md_notes) < 2

        clusters_map: Dict[str, Dict[str, Any]] = {}
        nodes_map: Dict[str, Dict[str, Any]] = {}
        edge_set: Set[Tuple[str, str]] = set()
        edges: List[Dict[str, str]] = []

        def _ensure_cluster(name_or_id: str, display_name: Optional[str] = None, slot: Optional[int] = None) -> str:
            raw_name = (display_name or name_or_id or "Notes").strip()
            cid = name_or_id if name_or_id.startswith("cl_") else f"cl_{_slug_id(raw_name)}"
            if cid not in clusters_map:
                clusters_map[cid] = {
                    "id": cid,
                    "name": raw_name[:28],
                    "color_slot": slot if slot is not None else (len(clusters_map) % 2),
                }
            return cid

        def _push_edge(src: str, dst: str, kind: str) -> None:
            if not src or not dst or src == dst:
                return
            key = (src, dst) if src < dst else (dst, src)
            if key in edge_set:
                return
            edge_set.add(key)
            edges.append({"src": src, "dst": dst, "kind": kind})

        prefs = {"mode": "planetary", "show_all_links": False, "locked": True}
        prefs.update({k: v for k, v in (self._state.get("prefs") or {}).items() if k in prefs})

        if use_starter:
            starter = _default_starter_data()
            for cl in starter["clusters"]:
                _ensure_cluster(cl["id"], cl["name"], cl.get("color_slot"))
            for nd in starter["nodes"]:
                nodes_map[nd["id"]] = dict(nd)
            for ed in starter["edges"]:
                _push_edge(ed["src"], ed["dst"], ed.get("kind", "semantic"))
            objectives = list(starter["objectives"])
            prefs = {**starter["prefs"], **{k: v for k, v in (self._state.get("prefs") or {}).items() if k in prefs}}
        else:
            for cl in self._state.get("clusters") or []:
                if isinstance(cl, dict) and cl.get("id"):
                    _ensure_cluster(str(cl["id"]), str(cl.get("name") or cl["id"]), cl.get("color_slot"))
            for nd in self._state.get("nodes") or []:
                if isinstance(nd, dict) and nd.get("id"):
                    cid = _ensure_cluster(str(nd.get("cluster_id") or "cl_notes"), str(nd.get("cluster_id") or "Notes").replace("cl_", "").title())
                    nodes_map[str(nd["id"])] = {
                        "id": str(nd["id"]),
                        "title": str(nd.get("title") or nd["id"]),
                        "cluster_id": cid,
                        "parent_id": str(nd.get("parent_id") or ""),
                        "content": str(nd.get("content") or ""),
                        "tags": list(nd.get("tags") or []),
                        "source": str(nd.get("source") or "manual"),
                        "md_path": str(nd.get("md_path") or ""),
                        "tasks_done": int(nd.get("tasks_done") or 0),
                        "tasks_total": int(nd.get("tasks_total") or 0),
                        **({"custom_pos": list(nd["custom_pos"])} if isinstance(nd.get("custom_pos"), (list, tuple)) and len(nd["custom_pos"]) == 3 else {}),
                    }
            for ed in self._state.get("edges") or []:
                if isinstance(ed, dict):
                    _push_edge(str(ed.get("src") or ""), str(ed.get("dst") or ""), str(ed.get("kind") or "manual"))
            objectives = [dict(o) for o in (self._state.get("objectives") or []) if isinstance(o, dict)]

        # Fusion des notes Markdown réelles
        title_index: Dict[str, str] = {}
        for nid, nd in nodes_map.items():
            title_index[nid.lower()] = nid
            title_index[nd["title"].lower()] = nid
            if nd.get("md_path"):
                title_index[Path(nd["md_path"]).stem.lower()] = nid

        for mn in md_notes:
            cid = _ensure_cluster(mn["tags"][0] if mn["tags"] else "Notes", (mn["tags"][0].capitalize() if mn["tags"] else "Notes"))
            nid = mn["id"]
            if nid in nodes_map:
                # Préserver contenu si édité sinon rafraîchir depuis Markdown
                existing = nodes_map[nid]
                existing["content"] = mn["content"]
                existing["title"] = mn["title"]
                existing["md_path"] = mn["md_path"]
                existing["tags"] = mn["tags"] or existing.get("tags", [])
                existing["tasks_done"] = mn["tasks_done"]
                existing["tasks_total"] = mn["tasks_total"]
            else:
                nodes_map[nid] = {
                    "id": nid,
                    "title": mn["title"],
                    "cluster_id": cid,
                    "content": mn["content"],
                    "tags": mn["tags"],
                    "source": "markdown",
                    "md_path": mn["md_path"],
                    "tasks_done": mn["tasks_done"],
                    "tasks_total": mn["tasks_total"],
                }
            title_index[nid.lower()] = nid
            title_index[mn["title"].lower()] = nid
            title_index[mn["stem"].lower()] = nid

        # Résolution des [[wikilinks]]
        for mn in md_notes:
            src_id = mn["id"]
            for wl in mn.get("wikilinks") or []:
                key = wl.strip().lower()
                dst_id = title_index.get(key) or title_index.get(f"md_{_slug_id(wl)}")
                if dst_id:
                    _push_edge(src_id, dst_id, "wikilink")

        # Filtrage des arêtes valides (uniquement entre nœuds existants ou clusters)
        valid_ids = set(nodes_map.keys()) | set(clusters_map.keys())
        edges = [e for e in edges if e["src"] in valid_ids and e["dst"] in valid_ids]

        # Fusion des objectifs Kanban (lecture seule)
        kb_objs = self._read_kanban_objectives()
        seen_obj_texts = {str(o.get("text") or "").strip().lower() for o in objectives}
        if self._state.get("objectives"):
            # Si l'utilisateur a déjà persisté des objectifs, conserver leur état coché
            objectives = [dict(o) for o in self._state["objectives"] if isinstance(o, dict)]
            seen_obj_texts = {str(o.get("text") or "").strip().lower() for o in objectives}
        for ko in kb_objs:
            if ko["text"].lower() not in seen_obj_texts:
                objectives.append(ko)
                seen_obj_texts.add(ko["text"].lower())

        graph: Dict[str, Any] = {
            "clusters": list(clusters_map.values()),
            "nodes": list(nodes_map.values()),
            "edges": edges,
            "objectives": objectives,
            "prefs": prefs,
            "use_starter": use_starter,
        }

        # Comptage rapide des liens manquants par cluster
        missing_all = self._compute_missing_links(graph, target_id=None, limit=64)
        missing_by_cluster: Dict[str, int] = {str(cl["id"]): 0 for cl in graph["clusters"]}
        node_cl_map = {str(n["id"]): str(n["cluster_id"]) for n in graph["nodes"]}
        for ml in missing_all:
            c1 = node_cl_map.get(ml["src"])
            c2 = node_cl_map.get(ml["dst"])
            if c1 in missing_by_cluster:
                missing_by_cluster[c1] += 1
            if c2 in missing_by_cluster and c2 != c1:
                missing_by_cluster[c2] += 1
        graph["missing_by_cluster"] = missing_by_cluster
        graph["total_missing"] = len(missing_all)
        return graph

    @staticmethod
    def _compute_missing_links(
        graph: Dict[str, Any],
        target_id: Optional[str] = None,
        limit: int = 8,
    ) -> List[Dict[str, Any]]:
        nodes = list(graph.get("nodes") or [])
        if len(nodes) < 2:
            return []
        existing: Set[Tuple[str, str]] = set()
        degree: Dict[str, int] = {str(n["id"]): 0 for n in nodes}
        for e in graph.get("edges") or []:
            s, d = str(e["src"]), str(e["dst"])
            existing.add((s, d) if s < d else (d, s))
            if s in degree:
                degree[s] += 1
            if d in degree:
                degree[d] += 1

        kw_map: Dict[str, Set[str]] = {}
        node_by_id: Dict[str, Dict[str, Any]] = {}
        for n in nodes:
            nid = str(n["id"])
            node_by_id[nid] = n
            text = f"{n.get('title', '')} {n.get('content', '')} {' '.join(n.get('tags') or [])}"
            kw_map[nid] = _extract_keywords(text)

        is_cluster_target = bool(target_id and any(str(c["id"]) == target_id for c in (graph.get("clusters") or [])))
        allowed_src: Optional[Set[str]] = None
        if target_id:
            if is_cluster_target:
                allowed_src = {str(n["id"]) for n in nodes if str(n.get("cluster_id")) == target_id}
            elif target_id in node_by_id:
                allowed_src = {target_id}

        cands: List[Dict[str, Any]] = []
        n_len = len(nodes)
        for i in range(n_len):
            a = str(nodes[i]["id"])
            for j in range(i + 1, n_len):
                b = str(nodes[j]["id"])
                if (a, b) in existing:
                    continue
                if allowed_src is not None and a not in allowed_src and b not in allowed_src:
                    continue
                shared = sorted(kw_map[a] & kw_map[b])
                same_cl = nodes[i].get("cluster_id") == nodes[j].get("cluster_id")
                score = float(len(shared)) * 2.0 + (0.6 if same_cl else 0.0)
                if not shared and (degree[a] == 0 or degree[b] == 0) and same_cl:
                    score = 0.9
                    reason = "Même cluster · nœud à relier"
                elif shared:
                    reason = f"Mots communs : {', '.join(shared[:3])}"
                else:
                    continue
                cands.append(
                    {
                        "src": a,
                        "dst": b,
                        "src_title": str(node_by_id[a]["title"]),
                        "dst_title": str(node_by_id[b]["title"]),
                        "reason": reason,
                        "score": round(score, 2),
                    }
                )
        cands.sort(key=lambda x: (-x["score"], x["src_title"].lower()))
        return cands[: max(1, int(limit))]

    def find_missing_links(self, target_id: Optional[str] = None, limit: int = 8) -> List[Dict[str, Any]]:
        return self._compute_missing_links(self.build_graph(), target_id=target_id, limit=limit)

    def suggest_nodes_local(self, cluster_id: Optional[str] = None) -> List[Dict[str, str]]:
        graph = self.build_graph()
        clusters = {str(c["id"]): str(c["name"]) for c in graph["clusters"]}
        if cluster_id and cluster_id in clusters:
            cl_name = clusters[cluster_id]
            cid = cluster_id
        elif graph["clusters"]:
            cid = str(graph["clusters"][0]["id"])
            cl_name = str(graph["clusters"][0]["name"])
        else:
            cid = "cl_notes"
            cl_name = "Notes"

        existing_titles = {str(n["title"]).lower() for n in graph["nodes"]}
        templates = [
            (f"Synthèse {cl_name}", f"Vue d'ensemble et principes clés du domaine {cl_name}."),
            (f"Questions {cl_name}", f"Points ouverts et hypothèses à tester pour {cl_name}."),
            (f"Checklist {cl_name}", f"- [ ] Auditer les notes liées\n- [ ] Prioriser la prochaine action {cl_name}."),
            (f"Références {cl_name}", f"Ressources, idées et retours d'expérience autour de {cl_name}."),
        ]
        out: List[Dict[str, str]] = []
        for title, body in templates:
            if title.lower() in existing_titles:
                title = f"{title} +"
            out.append({"title": title, "cluster_id": cid, "cluster_name": cl_name, "content": body})
        return out

    def _materialize_if_starter(self) -> None:
        if not self._state.get("nodes") and not self._state.get("clusters"):
            g = self.build_graph()
            if g.get("use_starter"):
                self._state["clusters"] = list(g["clusters"])
                self._state["nodes"] = list(g["nodes"])
                self._state["edges"] = list(g["edges"])
                self._state["objectives"] = list(g["objectives"])
                self._state["prefs"] = dict(g["prefs"])

    def add_node(
        self,
        title: str,
        cluster_name: str,
        content: str = "",
        link_to_id: Optional[str] = None,
        create_markdown: bool = True,
        parent_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        clean_title = (title or "").strip()
        if not clean_title:
            raise ValueError("titre vide")
        clean_cl = (cluster_name or "Notes").strip()
        self._materialize_if_starter()

        cid = clean_cl if clean_cl.startswith("cl_") else f"cl_{_slug_id(clean_cl)}"
        if not any(str(c.get("id")) == cid for c in self._state["clusters"]):
            self._state["clusters"].append(
                {"id": cid, "name": clean_cl.replace("cl_", "")[:28], "color_slot": len(self._state["clusters"]) % 2}
            )

        base_id = f"n_{_slug_id(clean_title)}"
        nid = base_id
        existing_ids = {str(n.get("id")) for n in self._state["nodes"]}
        idx = 1
        while nid in existing_ids:
            nid = f"{base_id}_{idx}"
            idx += 1

        md_path_str = ""
        body = content.strip() or f"# {clean_title}\n\n#{_slug_id(clean_cl)}\n"
        if create_markdown and self._can_write_notes():
            ndir = self.notes_dir
            try:
                ndir.mkdir(parents=True, exist_ok=True)
                dest = ndir / _safe_md_filename(clean_title)
                i_f = 1
                while dest.exists():
                    dest = ndir / f"{Path(_safe_md_filename(clean_title)).stem}_{i_f}.md"
                    i_f += 1
                dest.write_text(body + ("\n" if not body.endswith("\n") else ""), encoding="utf-8")
                md_path_str = str(dest)
                nid = f"md_{_slug_id(dest.stem)}"
            except OSError:
                md_path_str = ""

        clean_parent = (parent_id or "").strip()
        if clean_parent and not any(str(n.get("id")) == clean_parent for n in self._state["nodes"]):
            clean_parent = ""

        node = {
            "id": nid,
            "title": clean_title[:48],
            "cluster_id": cid,
            "parent_id": clean_parent,
            "content": body,
            "tags": [_slug_id(clean_cl)],
            "source": "markdown" if md_path_str else "manual",
            "md_path": md_path_str,
            "tasks_done": 0,
            "tasks_total": 0,
        }
        self._state["nodes"].append(node)
        eff_link = link_to_id or (clean_parent if clean_parent else None)
        if eff_link and eff_link != nid:
            self._add_edge_no_save(eff_link, nid, kind="manual")
        self._persist_state()
        return node

    def export_ai_context(self, max_chars: int = 2600) -> str:
        """Exporte un résumé Markdown compact du Second Cerveau pour l'Agent IA."""
        g = self.build_graph()
        clusters = list(g.get("clusters") or [])
        nodes = list(g.get("nodes") or [])
        edges = list(g.get("edges") or [])
        by_id = {str(n["id"]): n for n in nodes}
        lines: List[str] = []
        for cl in clusters:
            cid = str(cl["id"])
            members = [n for n in nodes if str(n.get("cluster_id")) == cid]
            if not members:
                continue
            lines.append(f"## {cl['name']}")
            for m in members:
                body = " ".join(str(m.get("content") or "").split())[:180]
                prefix = "  - [sous-nœud] " if m.get("parent_id") else "- "
                lines.append(f"{prefix}**{m['title']}** : {body}" if body else f"{prefix}**{m['title']}**")
        if edges:
            link_parts = []
            for e in edges[:24]:
                s = by_id.get(str(e.get("src") or ""))
                d = by_id.get(str(e.get("dst") or ""))
                if s and d:
                    link_parts.append(f"{s['title']} ↔ {d['title']}")
            if link_parts:
                lines.append("Liens : " + " | ".join(link_parts))
        txt = "\n".join(lines).strip()
        return txt[: max(200, int(max_chars))]

    def _add_edge_no_save(self, src_id: str, dst_id: str, kind: str = "manual") -> bool:
        if not src_id or not dst_id or src_id == dst_id:
            return False
        key = (src_id, dst_id) if src_id < dst_id else (dst_id, src_id)
        for e in self._state["edges"]:
            es, ed = str(e.get("src")), str(e.get("dst"))
            if ((es, ed) if es < ed else (ed, es)) == key:
                return False
        self._state["edges"].append({"src": src_id, "dst": dst_id, "kind": kind})
        return True

    def add_edge(self, src_id: str, dst_id: str, kind: str = "manual") -> bool:
        self._materialize_if_starter()
        added = self._add_edge_no_save(src_id, dst_id, kind=kind)
        if added:
            self._persist_state()
        return added

    def remove_edge(self, src_id: str, dst_id: str) -> bool:
        self._materialize_if_starter()
        key = (src_id, dst_id) if src_id < dst_id else (dst_id, src_id)
        before = len(self._state["edges"])
        self._state["edges"] = [
            e
            for e in self._state["edges"]
            if ((str(e.get("src")), str(e.get("dst"))) if str(e.get("src")) < str(e.get("dst")) else (str(e.get("dst")), str(e.get("src")))) != key
        ]
        changed = len(self._state["edges"]) != before
        if changed:
            self._persist_state()
        return changed

    def add_cluster(self, name: str) -> Dict[str, Any]:
        clean = (name or "").strip()
        if not clean:
            raise ValueError("nom de branche vide")
        self._materialize_if_starter()
        cid = clean if clean.startswith("cl_") else f"cl_{_slug_id(clean)}"
        for cl in self._state["clusters"]:
            if str(cl.get("id")) == cid:
                return cl
        rec = {
            "id": cid,
            "name": clean.replace("cl_", "")[:28],
            "color_slot": len(self._state["clusters"]) % 2,
        }
        self._state["clusters"].append(rec)
        self._persist_state()
        return rec

    def move_node_to_cluster(self, node_id: str, target_cluster_id: str) -> bool:
        self._materialize_if_starter()
        if not any(str(c.get("id")) == target_cluster_id for c in self._state["clusters"]):
            return False
        for nd in self._state["nodes"]:
            if str(nd.get("id")) == node_id:
                nd["cluster_id"] = target_cluster_id
                nd.pop("custom_pos", None)
                self._persist_state()
                return True
        return False

    def set_node_custom_pos(self, node_id: str, pos: Tuple[float, float, float]) -> bool:
        self._materialize_if_starter()
        for nd in self._state["nodes"]:
            if str(nd.get("id")) == node_id:
                nd["custom_pos"] = [round(float(pos[0]), 3), round(float(pos[1]), 3), round(float(pos[2]), 3)]
                self._persist_state()
                return True
        return False

    def reset_custom_positions(self) -> None:
        self._materialize_if_starter()
        changed = False
        for nd in self._state["nodes"]:
            if "custom_pos" in nd:
                nd.pop("custom_pos", None)
                changed = True
        if changed:
            self._persist_state()

    def delete_node(self, node_id: str) -> bool:
        self._materialize_if_starter()
        before = len(self._state["nodes"])
        self._state["nodes"] = [n for n in self._state["nodes"] if str(n.get("id")) != node_id]
        if len(self._state["nodes"]) == before:
            return False
        self._state["edges"] = [
            e for e in self._state["edges"] if str(e.get("src")) != node_id and str(e.get("dst")) != node_id
        ]
        self._persist_state()
        return True

    def merge_nodes(
        self,
        source_id: str,
        target_id: str,
        merged_title: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Fusionne `source_id` dans `target_id` (contenu, tags, tâches, arêtes dédupliquées)."""
        if not source_id or not target_id or source_id == target_id:
            return None
        self._materialize_if_starter()
        src = next((n for n in self._state["nodes"] if str(n.get("id")) == source_id), None)
        dst = next((n for n in self._state["nodes"] if str(n.get("id")) == target_id), None)
        if src is None or dst is None:
            return None

        src_title = str(src.get("title") or source_id).strip()
        src_body = str(src.get("content") or "").strip()
        dst_body = str(dst.get("content") or "").strip()
        if src_body:
            dst["content"] = f"{dst_body}\n\n## {src_title}\n{src_body}".strip() if dst_body else f"## {src_title}\n{src_body}"
        if merged_title and merged_title.strip():
            dst["title"] = merged_title.strip()[:48]

        tags: List[str] = []
        for t in list(dst.get("tags") or []) + list(src.get("tags") or []):
            ts = str(t).strip()
            if ts and ts.lower() not in {x.lower() for x in tags}:
                tags.append(ts)
        dst["tags"] = tags
        dst["tasks_done"] = int(dst.get("tasks_done") or 0) + int(src.get("tasks_done") or 0)
        dst["tasks_total"] = int(dst.get("tasks_total") or 0) + int(src.get("tasks_total") or 0)

        # Transfert dédupliqué des arêtes sans boucle réflexive
        old_edges = list(self._state["edges"])
        self._state["edges"] = []
        for e in old_edges:
            es, ed = str(e.get("src") or ""), str(e.get("dst") or "")
            if es == source_id:
                es = target_id
            if ed == source_id:
                ed = target_id
            if es and ed and es != ed:
                self._add_edge_no_save(es, ed, kind=str(e.get("kind") or "manual"))

        self._state["nodes"] = [n for n in self._state["nodes"] if str(n.get("id")) != source_id]
        md_p = str(dst.get("md_path") or "").strip()
        if md_p and self._can_write_notes():
            try:
                Path(md_p).write_text(str(dst["content"]), encoding="utf-8")
            except OSError:
                pass
        self._persist_state()
        return dst

    def update_node_content(self, node_id: str, content: str) -> bool:
        self._materialize_if_starter()
        for nd in self._state["nodes"]:
            if str(nd.get("id")) == node_id:
                nd["content"] = content
                md_p = str(nd.get("md_path") or "").strip()
                if md_p and self._can_write_notes():
                    try:
                        Path(md_p).write_text(content, encoding="utf-8")
                    except OSError:
                        pass
                self._persist_state()
                return True
        return False

    def toggle_objective(self, obj_id: str) -> bool:
        self._materialize_if_starter()
        for o in self._state["objectives"]:
            if str(o.get("id")) == obj_id:
                o["done"] = not bool(o.get("done"))
                self._persist_state()
                return bool(o["done"])
        return False

    def add_objective(self, text: str, cluster_id: str = "") -> Dict[str, Any]:
        clean = (text or "").strip()
        if not clean:
            raise ValueError("objectif vide")
        self._materialize_if_starter()
        obj = {
            "id": f"obj_{uuid.uuid4().hex[:6]}",
            "text": clean[:80],
            "done": False,
            "cluster_id": cluster_id,
            "source": "manual",
        }
        self._state["objectives"].insert(0, obj)
        self._persist_state()
        return obj

    def save_prefs(self, **kwargs: Any) -> None:
        if not self._can_write_brain():
            return
        prefs = self._state.setdefault("prefs", {})
        for k, v in kwargs.items():
            if k in ("mode", "show_all_links", "locked"):
                prefs[k] = v
        self._persist_state()


# ── Fenêtre Second Cerveau 3D Orbital & Neural ────────────────────────────


class SpatialRoomWindow(Gtk.Window):
    """Interface plein écran Second Cerveau 3D (Noyau cristallin, Planetary/Neural, Dock IA)."""

    def __init__(self, standalone: bool = True, store: Optional[SecondBrainStore] = None) -> None:
        super().__init__(title="PROJECT_K // SPATIAL 3D")
        self.standalone = standalone
        self.te = ThemeEngine(dry_run=True)
        self.store = store or SecondBrainStore()
        self.graph: Dict[str, Any] = self.store.build_graph()
        self.layouts: Dict[str, Any] = compute_brain_layouts(self.graph)
        self._wall_path, self._wall_surf = _load_wallpaper_info()
        self.scene_type = classify_wallpaper_scene(self._wall_path, self._wall_surf)

        prefs = self.graph.get("prefs") or {}
        self.view_mode: str = "neural" if str(prefs.get("mode") or "") == "neural" else "planetary"
        self.mode_blend: float = 1.0 if self.view_mode == "neural" else 0.0
        self.mode_target: float = self.mode_blend
        self.show_all_links: bool = bool(prefs.get("show_all_links", False))
        self.locked: bool = bool(prefs.get("locked", True))

        # Caméra orbitale fluide autour du focus
        self.yaw = 0.28
        self.yaw_target = 0.42
        self.pitch = 0.34
        self.pitch_target = 0.30
        self.distance = 10.6
        self.distance_target = 9.4
        self.focus = [0.0, 0.2, 0.0]
        self.focus_target = [0.0, 0.2, 0.0]
        self.core_phase = 0.0
        self._settle_deadline = time.monotonic() + 0.85

        self.selected_id: Optional[str] = None
        self.hover_id: Optional[str] = None
        self._tool_mode: str = "select"
        self._tool_source_id: Optional[str] = None
        self._dragging = False
        self._drag_btn = 0
        self._drag_origin: Tuple[float, float] = (0.0, 0.0)
        self._drag_last: Tuple[float, float] = (0.0, 0.0)
        self._drag_moved = 0.0
        self._drag_node_id: Optional[str] = None
        self._drag_drop_target: Optional[str] = None
        self._drag_cursor: Tuple[float, float] = (0.0, 0.0)
        self._drag_node_start_pos: Tuple[float, float, float] = (0.0, 0.0, 0.0)
        self._keys: Set[str] = set()
        self._hit_targets: List[Tuple[str, float, float, float, float]] = []
        self._tick_id = 0
        self._tick_interval_ms = 20
        self._last_draw_ms = 0.0
        self._last_zoom_tier = ""
        self._bg_cache: Optional[cairo.ImageSurface] = None
        self._bg_cache_size: Tuple[int, int] = (0, 0)
        self._palette = self._compute_palette()
        self._glow_sprites: Dict[str, cairo.ImageSurface] = self._build_glow_sprites()
        self._year_spaced: str = " ".join(str(datetime.now().year))
        self._text_ext_cache: Dict[Tuple[float, str], Tuple[float, float]] = {}
        self._cluster_subtitles: Dict[str, str] = {}
        self._ai_busy = False
        self._last_ai_reply = ""
        self._ai_agent: Any = None
        self._node_map: Dict[str, Dict[str, Any]] = {}
        self._cluster_map: Dict[str, Dict[str, Any]] = {}
        self._adj_map: Dict[str, Set[str]] = {}
        self._cluster_counts: Dict[str, int] = {}
        self._sub_counts: Dict[str, int] = {}
        self._pending_parent_id: Optional[str] = None
        self._rebuild_indices()

        self.set_decorated(False)
        self.fullscreen()
        self.set_app_paintable(True)
        self._css_provider = Gtk.CssProvider()
        self._apply_hud_css()

        self.overlay = Gtk.Overlay()
        self.add(self.overlay)

        # Base : Canvas Cairo 3D (reçoit les events souris sans gêner les widgets HUD)
        self.canvas = Gtk.DrawingArea()
        self.canvas.set_can_focus(True)
        self.canvas.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.BUTTON_RELEASE_MASK
            | Gdk.EventMask.POINTER_MOTION_MASK
            | Gdk.EventMask.SCROLL_MASK
        )
        self.canvas.connect("draw", self._on_draw)
        self.canvas.connect("button-press-event", self._on_canvas_press)
        self.canvas.connect("button-release-event", self._on_canvas_release)
        self.canvas.connect("motion-notify-event", self._on_canvas_motion)
        self.canvas.connect("scroll-event", self._on_canvas_scroll)
        self.overlay.add(self.canvas)

        # HUD 1 : Barre supérieure minimaliste
        self.overlay.add_overlay(self._build_top_bar())
        self.overlay.add_overlay(self._build_objectives_panel())
        self.overlay.add_overlay(self._build_create_panel())

        # HUD 2 : Dock IA inférieur style Neo
        self.overlay.add_overlay(self._build_ai_dock())

        # HUD 3 : Tiroir inspecteur verre à droite (caché par défaut)
        self.overlay.add_overlay(self._build_inspector_drawer())

        self.connect("key-press-event", self._on_key_down)
        self.connect("key-release-event", self._on_key_up)
        self.connect("destroy", self._on_destroy)

        self._refresh_hud_badges()
        self._ensure_tick()
        try:
            from app.pk_mem import trim_process_memory

            trim_process_memory()
        except Exception:
            pass

    def _compute_palette(self) -> Tuple[Tuple[float, float, float], Tuple[float, float, float], Tuple[float, float, float]]:
        tc = self.te.get_active_theme()["colors"]
        bg_rgb = tuple(v / 255.0 for v in tc.get("bg_rgb", (7, 9, 13)))
        ac_rgb = tuple(v / 255.0 for v in _hex_to_rgb(tc.get("accent", "#e5e7eb")))
        sec_rgb = tuple(v / 255.0 for v in _hex_to_rgb(tc.get("accent_secondary", tc.get("accent", "#a1a1aa"))))
        return bg_rgb, ac_rgb, sec_rgb  # type: ignore[return-value]

    def _build_glow_sprites(self) -> Dict[str, cairo.ImageSurface]:
        _bg, (ar, ag, ab), (sr, sg, sb) = self._palette
        return {
            "accent": _build_glow_sprite(ar, ag, ab, size=48),
            "secondary": _build_glow_sprite(sr, sg, sb, size=48),
            "core": _build_glow_sprite(ar, ag, ab, size=96),
            "core_busy": _build_glow_sprite(sr, sg, sb, size=96),
        }

    def _rebuild_indices(self) -> None:
        self._cluster_map = {str(c["id"]): c for c in self.graph.get("clusters") or []}
        self._node_map = {str(n["id"]): n for n in self.graph.get("nodes") or []}
        adj: Dict[str, Set[str]] = {k: set() for k in set(self._node_map.keys()) | set(self._cluster_map.keys())}
        for e in self.graph.get("edges") or []:
            s, d = str(e["src"]), str(e["dst"])
            if s in adj and d in adj:
                adj[s].add(d)
                adj[d].add(s)
        self._adj_map = adj
        counts: Dict[str, int] = {cid: 0 for cid in self._cluster_map}
        child_counts: Dict[str, int] = {nid: 0 for nid in self._node_map}
        for nd in self._node_map.values():
            cid = str(nd.get("cluster_id") or "")
            if cid in counts:
                counts[cid] += 1
            pid = str(nd.get("parent_id") or "").strip()
            if pid and pid in child_counts and pid != str(nd["id"]):
                child_counts[pid] += 1
        self._cluster_counts = counts
        self._sub_counts = {
            nid: child_counts.get(nid, 0) + len(self._adj_map.get(nid, ()))
            for nid in self._node_map
        }
        miss_by_cl = self.graph.get("missing_by_cluster") or {}
        self._cluster_subtitles = {
            cid: (
                f"{counts[cid]} fiches · {int(miss_by_cl.get(cid, 0))} à relier"
                if int(miss_by_cl.get(cid, 0)) > 0
                else f"{counts[cid]} fiches"
            )
            for cid in self._cluster_map
        }

    def _reload_graph(self) -> None:
        self.graph = self.store.build_graph()
        self.layouts = compute_brain_layouts(self.graph)
        self._rebuild_indices()
        self._refresh_hud_badges()
        self._refresh_objectives_list()
        if hasattr(self, "_create_branch_box"):
            self._refresh_create_branch_chips()
        if self.selected_id and (self.selected_id in self._node_map or self.selected_id in self._cluster_map):
            self._populate_inspector(self.selected_id)
        self.canvas.queue_draw()

    def _apply_hud_css(self) -> None:
        tc = self.te.get_active_theme()["colors"]
        ac = tc.get("accent", "#e5e7eb")
        sc = tc.get("accent_secondary", ac)
        bg_r, bg_g, bg_b = tc.get("bg_rgb", [8, 10, 14])
        css = f"""
        .sb-bar, .sb-panel, .sb-dock {{
            background-color: rgba({bg_r}, {bg_g}, {bg_b}, 0.94);
            border: 1px solid alpha({ac}, 0.30);
            border-radius: 10px;
            color: #f4f4f5;
            font-family: "JetBrains Mono", monospace;
        }}
        .sb-panel label {{
            color: #f4f4f5;
        }}
        .sb-pill {{
            background-color: rgba({bg_r}, {bg_g}, {bg_b}, 0.72);
            border: 1px solid alpha({ac}, 0.24);
            border-radius: 7px;
            color: #e4e4e7;
            font-family: "JetBrains Mono", monospace;
            font-size: 10.5px;
            padding: 3px 9px;
            min-height: 24px;
            background-image: none;
        }}
        .sb-pill:hover {{
            border-color: {ac};
            color: #ffffff;
        }}
        .sb-pill-active {{
            background-color: alpha({ac}, 0.24);
            border: 1px solid {ac};
            border-radius: 7px;
            color: #ffffff;
            font-family: "JetBrains Mono", monospace;
            font-size: 10.5px;
            font-weight: bold;
            padding: 3px 9px;
            min-height: 22px;
            background-image: none;
        }}
        .sb-crystal-btn {{
            background-color: rgba({bg_r}, {bg_g}, {bg_b}, 0.86);
            border: 1px solid alpha({sc}, 0.78);
            border-radius: 999px;
            color: {ac};
            font-family: "JetBrains Mono", monospace;
            font-size: 15px;
            font-weight: bold;
            min-width: 38px;
            min-height: 38px;
            padding: 0px;
            background-image: none;
        }}
        .sb-crystal-btn:hover {{
            border-color: {ac};
            background-color: alpha({ac}, 0.22);
        }}
        .sb-entry, .sb-textview, .sb-textview text, .sb-textview:disabled text {{
            background-image: none;
            background-color: rgba(8, 10, 14, 0.96);
            color: #f8fafc;
            caret-color: {ac};
            border: 1px solid alpha({ac}, 0.34);
            border-radius: 6px;
            box-shadow: none;
            font-family: "JetBrains Mono", monospace;
            font-size: 11.5px;
            padding: 5px 8px;
        }}
        menu, .menu {{
            background-image: none;
            background-color: rgba({bg_r}, {bg_g}, {bg_b}, 0.96);
            border: 1px solid alpha({ac}, 0.34);
            border-radius: 8px;
            padding: 4px;
            color: #f8fafc;
        }}
        menuitem {{
            background-image: none;
            background-color: transparent;
            color: #f8fafc;
            border-radius: 5px;
            padding: 5px 10px;
        }}
        menuitem:hover {{
            background-color: alpha({ac}, 0.20);
            color: {ac};
        }}
        .sb-entry selection, .sb-textview text selection {{
            background-color: {ac};
            color: #090a0e;
        }}
        .sb-accent {{ color: {ac}; font-weight: bold; font-size: 10.5px; }}
        .sb-muted, .sb-panel label.sb-muted {{ color: #cbd5e1; font-size: 10.5px; }}
        .sb-title, .sb-panel label.sb-title {{ color: #f8fafc; font-weight: bold; font-size: 12px; }}
        """
        self._css_provider.load_from_data(css.encode("utf-8"))
        scr = Gdk.Screen.get_default()
        if scr is not None:
            Gtk.StyleContext.add_provider_for_screen(scr, self._css_provider, Gtk.STYLE_PROVIDER_PRIORITY_USER)

    def _build_top_bar(self) -> Gtk.Widget:
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        bar.set_halign(Gtk.Align.FILL)
        bar.set_valign(Gtk.Align.START)
        bar.set_margin_top(10)
        bar.set_margin_start(14)
        bar.set_margin_end(14)
        bar.set_border_width(6)
        bar.get_style_context().add_class("sb-bar")

        lbl_brand = Gtk.Label(label="◈ CERVEAU 3D")
        lbl_brand.get_style_context().add_class("sb-accent")
        bar.pack_start(lbl_brand, False, False, 4)

        self._lbl_zoom = Gtk.Label(label="ZOOM MID")
        self._lbl_zoom.get_style_context().add_class("sb-muted")
        bar.pack_start(self._lbl_zoom, False, False, 4)

        self._lbl_stats = Gtk.Label(label="")
        self._lbl_stats.get_style_context().add_class("sb-muted")
        bar.pack_start(self._lbl_stats, False, False, 4)

        # Centre : Objectifs du jour
        self._btn_objectives = Gtk.Button(label="◎ 0 objectifs DU JOUR")
        self._btn_objectives.get_style_context().add_class("sb-pill")
        self._btn_objectives.set_can_focus(False)
        self._btn_objectives.connect("clicked", lambda *_: self._toggle_panel(self._obj_box))
        bar.set_center_widget(self._btn_objectives)

        # Droite : actions
        btn_close = Gtk.Button(label="×")
        btn_close.get_style_context().add_class("sb-pill")
        btn_close.set_can_focus(False)
        btn_close.set_tooltip_text("Quitter le Second Cerveau (Échap)")
        btn_close.connect("clicked", lambda *_: self.destroy())
        bar.pack_end(btn_close, False, False, 0)

        btn_min = Gtk.Button(label="−")
        btn_min.get_style_context().add_class("sb-pill")
        btn_min.set_can_focus(False)
        btn_min.set_tooltip_text("Réduire")
        def _do_min(_b: Gtk.Button) -> None:
            if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") and os.environ.get("PROJECT_K_DRY_RUN") != "1":
                for hw_py in (
                    PROJECT_ROOT / "overlay-os" / "scripts" / "pk-hw.py",
                    Path.home() / ".config" / "project_k" / "overlay-os" / "scripts" / "pk-hw.py",
                ):
                    if hw_py.is_file():
                        subprocess.Popen([sys.executable, str(hw_py), "minimize"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        return
            self.iconify()
        btn_min.connect("clicked", _do_min)
        bar.pack_end(btn_min, False, False, 0)

        btn_netmap = Gtk.Button(label="◉ Réseau 3D")
        btn_netmap.get_style_context().add_class("sb-pill")
        btn_netmap.set_can_focus(False)
        btn_netmap.set_tooltip_text("Basculer vers la Map Réseau 3D")
        def _open_netmap(_b: Gtk.Button) -> None:
            pkctl_p = PROJECT_ROOT / "pkctl"
            try:
                if pkctl_p.is_file() and os.access(pkctl_p, os.X_OK):
                    subprocess.Popen([str(pkctl_p), "netmap3d"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                else:
                    subprocess.Popen([sys.executable, str(PROJECT_ROOT / "overlay-os" / "spatial" / "pk-netmap3d.py")], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            except Exception:
                pass
            self.destroy()
        btn_netmap.connect("clicked", _open_netmap)
        bar.pack_end(btn_netmap, False, False, 0)

        self._btn_lock = Gtk.Button(label="Verrouiller" if self.locked else "Orbite")
        self._btn_lock.get_style_context().add_class("sb-pill-active" if self.locked else "sb-pill")
        self._btn_lock.set_can_focus(False)
        self._btn_lock.set_tooltip_text("Figer l'orbite automatique (0 % CPU au repos)")
        self._btn_lock.connect("clicked", lambda *_: self.toggle_lock())
        bar.pack_end(self._btn_lock, False, False, 0)

        self._btn_new_node = Gtk.Button(label="+ Nœud")
        self._btn_new_node.get_style_context().add_class("sb-pill")
        self._btn_new_node.set_can_focus(False)
        self._btn_new_node.connect("clicked", lambda *_: self._toggle_panel(self._create_box))
        bar.pack_end(self._btn_new_node, False, False, 0)

        self._btn_merge_mode = Gtk.Button(label="⊕ Fusionner")
        self._btn_merge_mode.get_style_context().add_class("sb-pill")
        self._btn_merge_mode.set_can_focus(False)
        self._btn_merge_mode.set_tooltip_text("Mode Fusion (M) : glisser ou cliquer un nœud sur un autre pour les fusionner")
        self._btn_merge_mode.connect("clicked", lambda *_: self._set_tool_mode("select" if self._tool_mode == "merge" else "merge"))
        bar.pack_end(self._btn_merge_mode, False, False, 0)

        self._btn_link_mode = Gtk.Button(label="⇄ Lier")
        self._btn_link_mode.get_style_context().add_class("sb-pill")
        self._btn_link_mode.set_can_focus(False)
        self._btn_link_mode.set_tooltip_text("Mode Lien (L) : glisser ou cliquer deux nœuds pour les relier")
        self._btn_link_mode.connect("clicked", lambda *_: self._set_tool_mode("select" if self._tool_mode == "link" else "link"))
        bar.pack_end(self._btn_link_mode, False, False, 0)

        self._btn_all_links = Gtk.Button(label="Tous les liens")
        self._btn_all_links.get_style_context().add_class("sb-pill-active" if self.show_all_links else "sb-pill")
        self._btn_all_links.set_can_focus(False)
        self._btn_all_links.connect("clicked", lambda *_: self.toggle_all_links())
        bar.pack_end(self._btn_all_links, False, False, 0)

        self._btn_mode = Gtk.Button(label="Planetary" if self.view_mode == "planetary" else "Neural")
        self._btn_mode.get_style_context().add_class("sb-pill-active")
        self._btn_mode.set_can_focus(False)
        self._btn_mode.set_tooltip_text("Basculer vue Planetary ↔ Neural")
        self._btn_mode.connect("clicked", lambda *_: self.toggle_view_mode())
        bar.pack_end(self._btn_mode, False, False, 0)
        return bar

    def _build_objectives_panel(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_halign(Gtk.Align.CENTER)
        box.set_valign(Gtk.Align.START)
        box.set_margin_top(54)
        box.set_size_request(360, -1)
        box.set_border_width(10)
        box.get_style_context().add_class("sb-panel")

        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        lbl = Gtk.Label(label="OBJECTIFS DU JOUR", xalign=0)
        lbl.get_style_context().add_class("sb-accent")
        hdr.pack_start(lbl, True, True, 0)
        b_x = Gtk.Button(label="×")
        b_x.get_style_context().add_class("sb-pill")
        b_x.set_can_focus(False)
        b_x.connect("clicked", lambda *_: box.hide())
        hdr.pack_end(b_x, False, False, 0)
        box.pack_start(hdr, False, False, 0)

        self._obj_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.pack_start(self._obj_list_box, False, False, 0)

        add_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self._entry_obj = Gtk.Entry()
        self._entry_obj.set_placeholder_text("Nouvel objectif...")
        self._entry_obj.get_style_context().add_class("sb-entry")
        self._entry_obj.connect("activate", lambda *_: self._submit_new_objective())
        add_row.pack_start(self._entry_obj, True, True, 0)
        b_add = Gtk.Button(label="+")
        b_add.get_style_context().add_class("sb-pill-active")
        b_add.connect("clicked", lambda *_: self._submit_new_objective())
        add_row.pack_end(b_add, False, False, 0)
        box.pack_start(add_row, False, False, 2)

        self._obj_box = box
        self._refresh_objectives_list()
        box.set_no_show_all(True)
        box.hide()
        return box

    def _build_create_panel(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_halign(Gtk.Align.END)
        box.set_valign(Gtk.Align.START)
        box.set_margin_top(54)
        box.set_margin_end(14)
        box.set_size_request(310, -1)
        box.set_border_width(10)
        box.get_style_context().add_class("sb-panel")

        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        lbl = Gtk.Label(label="+ CRÉER UN NŒUD", xalign=0)
        lbl.get_style_context().add_class("sb-accent")
        hdr.pack_start(lbl, True, True, 0)
        b_x = Gtk.Button(label="×")
        b_x.get_style_context().add_class("sb-pill")
        b_x.set_can_focus(False)
        b_x.connect("clicked", lambda *_: box.hide())
        hdr.pack_end(b_x, False, False, 0)
        box.pack_start(hdr, False, False, 0)

        self._entry_node_title = Gtk.Entry()
        self._entry_node_title.set_placeholder_text("Titre du concept / note...")
        self._entry_node_title.get_style_context().add_class("sb-entry")
        box.pack_start(self._entry_node_title, False, False, 0)

        self._entry_node_cluster = Gtk.Entry()
        self._entry_node_cluster.set_placeholder_text("Branche / projet (ex: Projet Alpha, Idées...)")
        self._entry_node_cluster.get_style_context().add_class("sb-entry")
        self._entry_node_cluster.connect("activate", lambda *_: self._submit_new_node())
        box.pack_start(self._entry_node_cluster, False, False, 0)

        self._create_branch_box = Gtk.FlowBox()
        self._create_branch_box.set_selection_mode(Gtk.SelectionMode.NONE)
        self._create_branch_box.set_max_children_per_line(3)
        self._create_branch_box.set_row_spacing(3)
        self._create_branch_box.set_column_spacing(3)
        box.pack_start(self._create_branch_box, False, False, 0)

        create_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        b_save = Gtk.Button(label="Créer le nœud")
        b_save.get_style_context().add_class("sb-pill-active")
        b_save.connect("clicked", lambda *_: self._submit_new_node())
        create_btns.pack_start(b_save, True, True, 0)

        b_branch = Gtk.Button(label="+ Branche")
        b_branch.get_style_context().add_class("sb-pill")
        b_branch.set_tooltip_text("Créer une nouvelle branche / projet depuis le champ ci-dessus")
        b_branch.connect("clicked", lambda *_: self._submit_new_cluster())
        create_btns.pack_end(b_branch, False, False, 0)
        box.pack_start(create_btns, False, False, 0)

        self._create_box = box
        self._refresh_create_branch_chips()
        box.set_no_show_all(True)
        box.hide()
        return box

    def _build_ai_dock(self) -> Gtk.Widget:
        """Dock IA inférieur inspiré de Neo : bouton cristal + 4 actions rapides + champ libre."""
        wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        wrap.set_halign(Gtk.Align.CENTER)
        wrap.set_valign(Gtk.Align.END)
        wrap.set_margin_bottom(14)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        body.set_border_width(8)
        body.set_size_request(560, -1)
        body.get_style_context().add_class("sb-dock")

        quick_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        for act_id, act_lbl in (
            ("analyze", "Analyser"),
            ("missing_links", "Liens manquants"),
            ("suggest_nodes", "Suggérer des nœuds"),
            ("analyze_cluster", "Analyser le cluster"),
        ):
            bq = Gtk.Button(label=act_lbl)
            bq.get_style_context().add_class("sb-pill")
            bq.set_can_focus(False)
            bq.connect("clicked", lambda *_a, aid=act_id: self._run_quick_action(aid))
            quick_row.pack_start(bq, True, True, 0)
        body.pack_start(quick_row, False, False, 0)

        in_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._entry_ai = Gtk.Entry()
        self._entry_ai.set_placeholder_text("Interroge Project_K sur ce nœud...")
        self._entry_ai.get_style_context().add_class("sb-entry")
        self._entry_ai.connect("activate", lambda *_: self._submit_ai_prompt())
        in_row.pack_start(self._entry_ai, True, True, 0)

        btn_send = Gtk.Button(label="ENVOYER")
        btn_send.get_style_context().add_class("sb-pill-active")
        btn_send.connect("clicked", lambda *_: self._submit_ai_prompt())
        in_row.pack_end(btn_send, False, False, 0)
        body.pack_start(in_row, False, False, 0)

        body.set_no_show_all(True)
        body.hide()
        self._ai_dock_body = body

        btn_orb = Gtk.Button(label="◈")
        btn_orb.set_halign(Gtk.Align.CENTER)
        btn_orb.set_can_focus(False)
        btn_orb.set_tooltip_text("Ouvrir / replier le Dock IA Project_K")
        btn_orb.get_style_context().add_class("sb-crystal-btn")
        btn_orb.connect("clicked", lambda *_: self._toggle_panel(self._ai_dock_body))

        wrap.pack_start(body, False, False, 0)
        wrap.pack_start(btn_orb, False, False, 0)
        return wrap

    def _build_inspector_drawer(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_halign(Gtk.Align.END)
        box.set_valign(Gtk.Align.CENTER)
        box.set_margin_end(16)
        box.set_size_request(360, 500)
        box.set_border_width(10)
        box.get_style_context().add_class("sb-panel")

        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._insp_title = Gtk.Label(label="NŒUD", xalign=0)
        self._insp_title.set_ellipsize(Pango.EllipsizeMode.END)
        self._insp_title.get_style_context().add_class("sb-title")
        hdr.pack_start(self._insp_title, True, True, 0)
        b_close = Gtk.Button(label="×")
        b_close.get_style_context().add_class("sb-pill")
        b_close.set_can_focus(False)
        b_close.connect("clicked", lambda *_: self._close_inspector())
        hdr.pack_end(b_close, False, False, 0)
        box.pack_start(hdr, False, False, 0)

        self._insp_meta = Gtk.Label(label="", xalign=0)
        self._insp_meta.get_style_context().add_class("sb-muted")
        box.pack_start(self._insp_meta, False, False, 0)

        # Réorganisation directe : barre d'actions + changement de branche
        self._insp_tool_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        b_lnk = Gtk.Button(label="⇄ Lier")
        b_lnk.get_style_context().add_class("sb-pill")
        b_lnk.set_can_focus(False)
        b_lnk.connect("clicked", lambda *_: self._start_tool_from_selected("link"))
        self._insp_tool_row.pack_start(b_lnk, True, True, 0)

        b_mrg = Gtk.Button(label="⊕ Fusionner")
        b_mrg.get_style_context().add_class("sb-pill")
        b_mrg.set_can_focus(False)
        b_mrg.connect("clicked", lambda *_: self._start_tool_from_selected("merge"))
        self._insp_tool_row.pack_start(b_mrg, True, True, 0)

        b_rst = Gtk.Button(label="↺ Pos")
        b_rst.get_style_context().add_class("sb-pill")
        b_rst.set_can_focus(False)
        b_rst.set_tooltip_text("Réinitialiser les positions déplacées manuellement")
        b_rst.connect("clicked", lambda *_: (self.store.reset_custom_positions(), self._reload_graph()))
        self._insp_tool_row.pack_start(b_rst, False, False, 0)

        b_del = Gtk.Button(label="×")
        b_del.get_style_context().add_class("sb-pill")
        b_del.set_can_focus(False)
        b_del.set_tooltip_text("Supprimer ce nœud")
        b_del.connect("clicked", lambda *_: self._delete_selected_node())
        self._insp_tool_row.pack_end(b_del, False, False, 0)
        box.pack_start(self._insp_tool_row, False, False, 0)

        self._insp_branch_box = Gtk.FlowBox()
        self._insp_branch_box.set_selection_mode(Gtk.SelectionMode.NONE)
        self._insp_branch_box.set_max_children_per_line(3)
        self._insp_branch_box.set_row_spacing(3)
        self._insp_branch_box.set_column_spacing(3)
        box.pack_start(self._insp_branch_box, False, False, 0)

        # Connexions cliquables
        lbl_conn = Gtk.Label(label="CONNEXIONS", xalign=0)
        lbl_conn.get_style_context().add_class("sb-accent")
        box.pack_start(lbl_conn, False, False, 0)
        sc_conn = Gtk.ScrolledWindow()
        sc_conn.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sc_conn.set_size_request(-1, 86)
        self._insp_links_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        sc_conn.add(self._insp_links_box)
        box.pack_start(sc_conn, False, False, 0)

        # Contenu / Note éditable
        lbl_note = Gtk.Label(label="CONTENU / NOTE", xalign=0)
        lbl_note.get_style_context().add_class("sb-accent")
        box.pack_start(lbl_note, False, False, 0)
        sc_txt = Gtk.ScrolledWindow()
        sc_txt.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sc_txt.set_size_request(-1, 130)
        self._insp_text = Gtk.TextView()
        self._insp_text.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self._insp_text.set_left_margin(6)
        self._insp_text.set_right_margin(6)
        self._insp_text.set_top_margin(6)
        self._insp_text.set_bottom_margin(6)
        self._insp_text.get_style_context().add_class("sb-textview")
        sc_txt.add(self._insp_text)
        box.pack_start(sc_txt, False, False, 0)

        note_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        self._btn_save_note = Gtk.Button(label="Enregistrer")
        self._btn_save_note.get_style_context().add_class("sb-pill-active")
        self._btn_save_note.set_can_focus(False)
        self._btn_save_note.connect("clicked", lambda *_: self._save_inspector_note())
        note_btns.pack_start(self._btn_save_note, True, True, 0)
        btn_open_notes = Gtk.Button(label="Ouvrir Notes")
        btn_open_notes.get_style_context().add_class("sb-pill")
        btn_open_notes.set_can_focus(False)
        btn_open_notes.connect("clicked", lambda *_: subprocess.Popen([str(PROJECT_ROOT / "pkctl"), "notes"]))
        note_btns.pack_start(btn_open_notes, False, False, 0)
        box.pack_start(note_btns, False, False, 0)

        # Résultat IA / Actions rapides
        lbl_ai = Gtk.Label(label="ANALYSE IA & ACTIONS", xalign=0)
        lbl_ai.get_style_context().add_class("sb-accent")
        box.pack_start(lbl_ai, False, False, 0)
        sc_ai = Gtk.ScrolledWindow()
        sc_ai.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._insp_ai_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self._insp_ai_lbl = Gtk.Label(label="Sélectionne un nœud ou lance une action IA.", xalign=0)
        self._insp_ai_lbl.set_line_wrap(True)
        self._insp_ai_lbl.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self._insp_ai_lbl.set_max_width_chars(36)
        self._insp_ai_lbl.get_style_context().add_class("sb-muted")
        self._insp_ai_box.pack_start(self._insp_ai_lbl, False, False, 0)
        self._insp_actions_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        self._insp_ai_box.pack_start(self._insp_actions_box, False, False, 0)
        sc_ai.add(self._insp_ai_box)
        box.pack_start(sc_ai, True, True, 0)

        self._inspector_box = box
        box.set_no_show_all(True)
        box.hide()
        return box

    def _toggle_panel(self, widget: Gtk.Widget) -> None:
        if widget.get_visible():
            widget.hide()
        else:
            widget.set_no_show_all(False)
            widget.show_all()

    def _close_inspector(self) -> None:
        self._inspector_box.hide()
        self.selected_id = None
        self.focus_target = [0.0, 0.2, 0.0]
        self._ensure_tick()

    def _refresh_hud_badges(self) -> None:
        n_nodes = len(self.graph.get("nodes") or [])
        n_miss = int(self.graph.get("total_missing") or 0)
        objs = self.graph.get("objectives") or []
        open_objs = sum(1 for o in objs if not o.get("done"))
        self._lbl_zoom.set_text(f"ZOOM {get_zoom_tier(self.distance_target)}")
        self._lbl_stats.set_text(f"{n_nodes} nœuds · {n_miss} à relier")
        self._btn_objectives.set_label(f"◎ {open_objs} objectifs DU JOUR")
        self._btn_mode.set_label("Planetary" if self.view_mode == "planetary" else "Neural")
        for btn, active in ((self._btn_all_links, self.show_all_links), (self._btn_lock, self.locked)):
            ctx = btn.get_style_context()
            ctx.remove_class("sb-pill")
            ctx.remove_class("sb-pill-active")
            ctx.add_class("sb-pill-active" if active else "sb-pill")
        self._btn_lock.set_label("Verrouiller" if self.locked else "Orbite")
        if hasattr(self, "_btn_link_mode"):
            for btn, active in (
                (self._btn_link_mode, self._tool_mode == "link"),
                (self._btn_merge_mode, self._tool_mode == "merge"),
            ):
                ctx = btn.get_style_context()
                ctx.remove_class("sb-pill")
                ctx.remove_class("sb-pill-active")
                ctx.add_class("sb-pill-active" if active else "sb-pill")

    def _set_tool_mode(self, mode: str, source_id: Optional[str] = None) -> str:
        norm = mode if mode in ("select", "link", "merge") else "select"
        self._tool_mode = norm
        self._tool_source_id = source_id if norm != "select" else None
        self._refresh_hud_badges()
        if norm == "link":
            msg = "Mode LIEN : clique ou glisse un nœud vers un autre."
            if source_id and source_id in self._node_map:
                msg = f"LIEN depuis « {self._node_map[source_id]['title']} » — clique la cible."
            self._insp_ai_lbl.set_text(msg)
        elif norm == "merge":
            msg = "Mode FUSION : clique ou glisse un nœud sur la cible."
            if source_id and source_id in self._node_map:
                msg = f"FUSION de « {self._node_map[source_id]['title']} » — clique la cible."
            self._insp_ai_lbl.set_text(msg)
        self.canvas.queue_draw()
        return self._tool_mode

    def _start_tool_from_selected(self, mode: str) -> None:
        if self.selected_id in self._node_map:
            self._set_tool_mode(mode, source_id=self.selected_id)
        else:
            self._set_tool_mode(mode, source_id=None)

    def _delete_selected_node(self) -> None:
        if self.selected_id in self._node_map:
            nid = self.selected_id
            self.store.delete_node(nid)
            self._close_inspector()
            self._reload_graph()

    def _refresh_create_branch_chips(self) -> None:
        for ch in self._create_branch_box.get_children():
            self._create_branch_box.remove(ch)
        for cl in self.graph.get("clusters") or []:
            cname = str(cl.get("name") or "")
            bc = Gtk.Button(label=cname[:14])
            bc.get_style_context().add_class("sb-pill")
            bc.set_can_focus(False)
            bc.connect("clicked", lambda *_a, n=cname: self._entry_node_cluster.set_text(n))
            self._create_branch_box.add(bc)
        self._create_branch_box.show_all()

    def _submit_new_cluster(self) -> None:
        name = self._entry_node_cluster.get_text().strip() or self._entry_node_title.get_text().strip()
        if not name:
            return
        cl = self.store.add_cluster(name)
        self._entry_node_cluster.set_text("")
        self._entry_node_title.set_text("")
        self._create_box.hide()
        self._reload_graph()
        self.select_item(str(cl["id"]), open_dock=False)

    def _refresh_objectives_list(self) -> None:
        for ch in self._obj_list_box.get_children():
            self._obj_list_box.remove(ch)
        for obj in self.graph.get("objectives") or []:
            oid = str(obj.get("id") or "")
            cb = Gtk.CheckButton(label=str(obj.get("text") or ""))
            cb.set_active(bool(obj.get("done")))
            cb.connect("toggled", lambda *_a, x=oid: (self.store.toggle_objective(x), self._reload_graph()))
            self._obj_list_box.pack_start(cb, False, False, 0)
        self._obj_list_box.show_all()

    def _submit_new_objective(self) -> None:
        txt = self._entry_obj.get_text().strip()
        if not txt:
            return
        cl_id = ""
        if self.selected_id in self._cluster_map:
            cl_id = str(self.selected_id)
        elif self.selected_id in self._node_map:
            cl_id = str(self._node_map[self.selected_id].get("cluster_id") or "")
        self.store.add_objective(txt, cluster_id=cl_id)
        self._entry_obj.set_text("")
        self._reload_graph()

    def _submit_new_node(self) -> None:
        title = self._entry_node_title.get_text().strip()
        if not title:
            return
        cl_name = self._entry_node_cluster.get_text().strip()
        if not cl_name:
            if self.selected_id in self._cluster_map:
                cl_name = str(self._cluster_map[self.selected_id]["name"])
            elif self.selected_id in self._node_map:
                cid = str(self._node_map[self.selected_id].get("cluster_id") or "")
                cl_name = str((self._cluster_map.get(cid) or {}).get("name") or "Notes")
            else:
                cl_name = "Notes"
        link_to = self.selected_id if self.selected_id in self._node_map else None
        parent_id = self._pending_parent_id if (self._pending_parent_id and self._pending_parent_id in self._node_map) else None
        self._pending_parent_id = None
        nd = self.store.add_node(title, cl_name, link_to_id=link_to, parent_id=parent_id)
        self._entry_node_title.set_text("")
        self._entry_node_cluster.set_text("")
        self._create_box.hide()
        self._reload_graph()
        self.select_item(str(nd["id"]), open_dock=True)

    # ── Actions publiques (utilisées par HUD & tests) ─────────────────────

    def toggle_view_mode(self) -> str:
        self.view_mode = "neural" if self.view_mode == "planetary" else "planetary"
        self.mode_target = 1.0 if self.view_mode == "neural" else 0.0
        self.store.save_prefs(mode=self.view_mode)
        self._refresh_hud_badges()
        self._ensure_tick()
        return self.view_mode

    def toggle_all_links(self) -> bool:
        self.show_all_links = not self.show_all_links
        self.store.save_prefs(show_all_links=self.show_all_links)
        self._refresh_hud_badges()
        self.canvas.queue_draw()
        return self.show_all_links

    def toggle_lock(self) -> bool:
        self.locked = not self.locked
        self.store.save_prefs(locked=self.locked)
        self._refresh_hud_badges()
        if not self.locked:
            self._ensure_tick()
        return self.locked

    def _item_pos_3d(self, item_id: str) -> Tuple[float, float, float]:
        rec = self.layouts["clusters"].get(item_id) or self.layouts["nodes"].get(item_id)
        if not rec:
            return (0.0, 0.0, 0.0)
        p = rec["planetary"]
        n = rec["neural"]
        t = self.mode_blend
        return (
            p[0] + (n[0] - p[0]) * t,
            p[1] + (n[1] - p[1]) * t,
            p[2] + (n[2] - p[2]) * t,
        )

    def select_item(self, item_id: Optional[str], open_dock: bool = True) -> None:
        self.selected_id = item_id
        if not item_id:
            self._close_inspector()
            return
        pos = self._item_pos_3d(item_id)
        self.focus_target = [pos[0], pos[1], pos[2]]
        if self.distance_target > 8.6:
            self.distance_target = 7.4 if item_id in self._cluster_map else 5.6
        self._populate_inspector(item_id)
        self._inspector_box.set_no_show_all(False)
        self._inspector_box.show_all()
        if open_dock:
            self._ai_dock_body.set_no_show_all(False)
            self._ai_dock_body.show_all()
        self._refresh_hud_badges()
        self._ensure_tick()

    def _populate_inspector(self, item_id: str) -> None:
        for ch in self._insp_links_box.get_children():
            self._insp_links_box.remove(ch)
        for ch in self._insp_actions_box.get_children():
            self._insp_actions_box.remove(ch)
        for ch in self._insp_branch_box.get_children():
            self._insp_branch_box.remove(ch)

        if item_id in self._cluster_map:
            cl = self._cluster_map[item_id]
            members = [n for n in self.graph["nodes"] if str(n.get("cluster_id")) == item_id]
            n_miss = int((self.graph.get("missing_by_cluster") or {}).get(item_id, 0))
            self._insp_title.set_text(str(cl["name"]))
            self._insp_meta.set_text(f"Branche · {len(members)} notes · {n_miss} à relier")
            self._insp_tool_row.hide()
            self._insp_branch_box.hide()
            self._insp_text.set_editable(False)
            self._btn_save_note.set_sensitive(False)
            self._insp_text.get_buffer().set_text(
                "\n".join(f"• {m['title']}" for m in members[:16]) or "Branche vide."
            )
            for m in members[:12]:
                mid = str(m["id"])
                bm = Gtk.Button(label=f"→ {m['title'][:28]}")
                for lc in bm.get_children():
                    if isinstance(lc, Gtk.Label):
                        lc.set_xalign(0.0)
                bm.get_style_context().add_class("sb-pill")
                bm.set_can_focus(False)
                bm.connect("clicked", lambda *_a, x=mid: self.select_item(x, open_dock=False))
                self._insp_links_box.pack_start(bm, False, False, 0)
        elif item_id in self._node_map:
            nd = self._node_map[item_id]
            cid = str(nd.get("cluster_id") or "")
            cl_name = str((self._cluster_map.get(cid) or {}).get("name") or cid)
            neighbors = sorted(self._adj_map.get(item_id, set()))
            self._insp_title.set_text(str(nd["title"]))
            self._insp_meta.set_text(f"{cl_name} · {len(neighbors)} connexions")
            self._insp_tool_row.show_all()
            for cl in self.graph.get("clusters") or []:
                bcid = str(cl["id"])
                bname = str(cl["name"])
                bc = Gtk.Button(label=bname[:14])
                bc.get_style_context().add_class("sb-pill-active" if bcid == cid else "sb-pill")
                bc.set_can_focus(False)
                bc.connect(
                    "clicked",
                    lambda *_a, nid=item_id, tc=bcid, tn=bname: (
                        self.store.move_node_to_cluster(nid, tc),
                        self._reload_graph(),
                        self._insp_ai_lbl.set_text(f"Déplacé vers « {tn} »."),
                    ),
                )
                self._insp_branch_box.add(bc)
            self._insp_branch_box.show_all()
            self._insp_text.set_editable(True)
            self._btn_save_note.set_sensitive(True)
            self._insp_text.get_buffer().set_text(str(nd.get("content") or ""))
            for nb_id in neighbors[:12]:
                nb = self._node_map.get(nb_id)
                if not nb:
                    continue
                lrow = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=3)
                bn = Gtk.Button(label=f"→ {nb['title'][:24]}")
                for lc in bn.get_children():
                    if isinstance(lc, Gtk.Label):
                        lc.set_xalign(0.0)
                bn.get_style_context().add_class("sb-pill")
                bn.set_can_focus(False)
                bn.connect("clicked", lambda *_a, x=nb_id: self.select_item(x, open_dock=False))
                lrow.pack_start(bn, True, True, 0)
                bx = Gtk.Button(label="×")
                bx.get_style_context().add_class("sb-pill")
                bx.set_can_focus(False)
                bx.set_tooltip_text("Supprimer ce lien")
                bx.connect(
                    "clicked",
                    lambda *_a, s=item_id, d=nb_id: (self.store.remove_edge(s, d), self._reload_graph()),
                )
                lrow.pack_end(bx, False, False, 0)
                self._insp_links_box.pack_start(lrow, False, False, 0)
            if not neighbors:
                lbl_none = Gtk.Label(label="Aucune connexion — glisse un nœud ou clique « Lier ».", xalign=0)
                lbl_none.get_style_context().add_class("sb-muted")
                self._insp_links_box.pack_start(lbl_none, False, False, 0)
        self._insp_links_box.show_all()

    def _save_inspector_note(self) -> None:
        if not self.selected_id or self.selected_id not in self._node_map:
            return
        buf = self._insp_text.get_buffer()
        txt = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), True)
        self.store.update_node_content(self.selected_id, txt)
        self._insp_ai_lbl.set_text("Note enregistrée.")
        self._reload_graph()

    def _set_ai_result(self, text: str, actions: Optional[List[Tuple[str, Any]]] = None) -> None:
        self._last_ai_reply = text
        self._insp_ai_lbl.set_text(text)
        for ch in self._insp_actions_box.get_children():
            self._insp_actions_box.remove(ch)
        for lbl, cb in actions or []:
            ba = Gtk.Button(label=lbl)
            for lc in ba.get_children():
                if isinstance(lc, Gtk.Label):
                    lc.set_xalign(0.0)
            ba.get_style_context().add_class("sb-pill-active")
            ba.set_can_focus(False)
            ba.connect("clicked", lambda *_a, fn=cb: fn())
            self._insp_actions_box.pack_start(ba, False, False, 0)
        if text.strip() and not actions:
            def _save_reply() -> None:
                title = f"IA - {datetime.now().strftime('%H%M%S')}"
                cl_n = "Connaissances"
                link_id = None
                if self.selected_id in self._node_map:
                    cid = str(self._node_map[self.selected_id].get("cluster_id") or "")
                    cl_n = str((self._cluster_map.get(cid) or {}).get("name") or cl_n)
                    link_id = self.selected_id
                elif self.selected_id in self._cluster_map:
                    cl_n = str(self._cluster_map[self.selected_id]["name"])
                self.store.add_node(title, cl_n, content=text, link_to_id=link_id)
                self._reload_graph()
                self._insp_ai_lbl.set_text("Réponse sauvegardée en note.")

            bs = Gtk.Button(label="+ Sauver en note")
            bs.get_style_context().add_class("sb-pill")
            bs.set_can_focus(False)
            bs.connect("clicked", lambda *_: _save_reply())
            self._insp_actions_box.pack_start(bs, False, False, 0)
        self._inspector_box.set_no_show_all(False)
        self._inspector_box.show_all()

    def _run_quick_action(self, action_id: str) -> None:
        if action_id == "missing_links":
            missing = self.store.find_missing_links(target_id=self.selected_id, limit=6)
            if not missing:
                self._set_ai_result("Aucun lien manquant détecté sur cette sélection.")
                return
            acts: List[Tuple[str, Any]] = []
            for m in missing:
                s_id, d_id = m["src"], m["dst"]
                lbl = f"+ Relier {m['src_title'][:13]} ↔ {m['dst_title'][:13]}"
                acts.append((lbl, lambda a=s_id, b=d_id: (self.store.add_edge(a, b), self._reload_graph(), self._run_quick_action("missing_links"))))
            summary = "\n".join(f"• {m['src_title']} ↔ {m['dst_title']} ({m['reason']})" for m in missing[:4])
            self._set_ai_result(f"{len(missing)} liens suggérés :\n{summary}", actions=acts)
            return

        if action_id == "suggest_nodes":
            cid = None
            if self.selected_id in self._cluster_map:
                cid = self.selected_id
            elif self.selected_id in self._node_map:
                cid = str(self._node_map[self.selected_id].get("cluster_id") or "")
            suggs = self.store.suggest_nodes_local(cluster_id=cid)
            acts = []
            for sg in suggs:
                t, cn, body = sg["title"], sg["cluster_name"], sg["content"]
                lnk = self.selected_id if self.selected_id in self._node_map else None
                acts.append((f"+ Créer {t[:24]}", lambda ti=t, c=cn, bd=body, lk=lnk: (self.store.add_node(ti, c, content=bd, link_to_id=lk), self._reload_graph())))
            self._set_ai_result("Idées de nouveaux nœuds (clic pour ajouter) :", actions=acts)
            return

        if action_id == "analyze_cluster":
            cid = None
            if self.selected_id in self._cluster_map:
                cid = self.selected_id
            elif self.selected_id in self._node_map:
                cid = str(self._node_map[self.selected_id].get("cluster_id") or "")
            elif self.graph["clusters"]:
                cid = str(self.graph["clusters"][0]["id"])
            if not cid or cid not in self._cluster_map:
                self._set_ai_result("Aucun cluster actif.")
                return
            cl = self._cluster_map[cid]
            members = [n for n in self.graph["nodes"] if str(n.get("cluster_id")) == cid]
            miss_n = int((self.graph.get("missing_by_cluster") or {}).get(cid, 0))
            isolated = [m["title"] for m in members if not self._adj_map.get(str(m["id"]))]
            msg = (
                f"Cluster « {cl['name']} » : {len(members)} nœuds, {miss_n} liens potentiels manquants.\n"
                f"Nœuds isolés : {', '.join(isolated[:4]) if isolated else 'aucun'}."
            )
            self._set_ai_result(msg)
            return

        # "analyze" : analyse locale immédiate + enrichissement IA si configuré et hors dry-run
        if self.selected_id in self._node_map:
            nd = self._node_map[self.selected_id]
            nbs = [self._node_map[k]["title"] for k in sorted(self._adj_map.get(self.selected_id, set())) if k in self._node_map]
            local_txt = f"« {nd['title']} » ({len(nbs)} connexions).\n{str(nd.get('content') or '')[:180]}"
            self._set_ai_result(local_txt)
            if os.environ.get("PROJECT_K_DRY_RUN") != "1":
                self._dispatch_ai_query(f"Analyse brièvement ce concept de mon second cerveau et propose 2 connexions utiles : {nd['title']} — {str(nd.get('content') or '')[:400]}")
        else:
            self._set_ai_result(
                f"Graphe global : {len(self.graph['clusters'])} clusters, {len(self.graph['nodes'])} nœuds, {len(self.graph['edges'])} liens, {self.graph['total_missing']} à relier."
            )

    def _submit_ai_prompt(self) -> None:
        q = self._entry_ai.get_text().strip()
        if not q:
            return
        self._entry_ai.set_text("")
        if os.environ.get("PROJECT_K_DRY_RUN") == "1":
            self._set_ai_result(f"[Analyse locale] Question reçue : « {q} » ({len(self.graph['nodes'])} nœuds indexés).")
            return
        self._dispatch_ai_query(q)

    def _dispatch_ai_query(self, prompt: str) -> None:
        if self._ai_busy:
            return
        self._ai_busy = True
        self._insp_ai_lbl.set_text("Réflexion IA en cours...")
        self._inspector_box.set_no_show_all(False)
        self._inspector_box.show_all()
        self._ensure_tick()

        ctx_label = ""
        if self.selected_id in self._node_map:
            nd = self._node_map[self.selected_id]
            ctx_label = f"Contexte nœud « {nd['title']} » : {str(nd.get('content') or '')[:350]}\n"
        elif self.selected_id in self._cluster_map:
            ctx_label = f"Contexte cluster « {self._cluster_map[self.selected_id]['name']} ».\n"
        full_prompt = f"{ctx_label}{prompt}"

        def _bg() -> None:
            reply_txt = ""
            try:
                if self._ai_agent is None:
                    from app.ai_agent import ProjectKAIAgent
                    from app.storage_engine import StorageEngine

                    se = StorageEngine(config_path=self.te.config_path)
                    self._ai_agent = ProjectKAIAgent(self.te, se)
                res = self._ai_agent.process_chat(full_prompt, history=[])
                reply_txt = str(res.get("reply") or "").strip()
            except Exception as exc:
                reply_txt = f"IA hors-ligne ({str(exc)[:80]}). Utilise les actions locales."

            def _apply() -> bool:
                self._ai_busy = False
                self._set_ai_result(reply_txt[:600] or "Aucune réponse.")
                return False

            GLib.idle_add(_apply)

        threading.Thread(target=_bg, daemon=True).start()

    # ── Boucle d'animation à la demande (0 % CPU au repos) ────────────────

    def _ensure_tick(self) -> None:
        if not self._tick_id:
            interval = max(20, min(55, int(self._last_draw_ms * 1.4))) if self._last_draw_ms > 16.0 else 20
            self._tick_interval_ms = interval
            self._tick_id = GLib.timeout_add(interval, self._tick)

    def _settle_now(self) -> None:
        """Stabilise immédiatement la caméra et coupe le timer (utile pour tests/repos)."""
        self.yaw = self.yaw_target
        self.pitch = self.pitch_target
        self.distance = self.distance_target
        self.focus = list(self.focus_target)
        self.mode_blend = self.mode_target
        self._settle_deadline = 0.0
        self._keys.clear()
        self._ai_busy = False
        if self._tick_id:
            try:
                GLib.source_remove(self._tick_id)
            except Exception:
                pass
            self._tick_id = 0

    def _tick(self) -> bool:
        dirty = False
        if self._keys:
            spd_ang = 0.048
            if any(k in self._keys for k in ("a", "q", "Left")):
                self.yaw_target -= spd_ang
            if any(k in self._keys for k in ("d", "Right")):
                self.yaw_target += spd_ang
            if any(k in self._keys for k in ("w", "z", "Up")):
                self.distance_target = max(3.2, self.distance_target - 0.28)
            if any(k in self._keys for k in ("s", "Down")):
                self.distance_target = min(16.5, self.distance_target + 0.28)
            dirty = True

        if not self.locked:
            self.yaw_target += 0.0045
            self.core_phase += 0.032
            dirty = True
        elif self._ai_busy:
            self.core_phase += 0.08
            dirty = True
        elif time.monotonic() < self._settle_deadline:
            self.core_phase += 0.04
            dirty = True

        lerp = 0.30 if self._dragging else 0.22
        for attr, t_attr in (("yaw", "yaw_target"), ("pitch", "pitch_target"), ("distance", "distance_target"), ("mode_blend", "mode_target")):
            cur = getattr(self, attr)
            tgt = getattr(self, t_attr)
            diff = tgt - cur
            if abs(diff) > 1e-3:
                setattr(self, attr, cur + diff * lerp)
                dirty = True
            else:
                setattr(self, attr, tgt)

        for i in (0, 1, 2):
            diff = self.focus_target[i] - self.focus[i]
            if abs(diff) > 1e-3:
                self.focus[i] += diff * lerp
                dirty = True
            else:
                self.focus[i] = self.focus_target[i]

        if dirty:
            tier = get_zoom_tier(self.distance)
            if tier != self._last_zoom_tier:
                self._last_zoom_tier = tier
                self._lbl_zoom.set_text(f"ZOOM {tier}")
            self.canvas.queue_draw()
            desired_ms = max(20, min(55, int(self._last_draw_ms * 1.4))) if self._last_draw_ms > 16.0 else 20
            if abs(desired_ms - self._tick_interval_ms) >= 6:
                self._tick_interval_ms = desired_ms
                self._tick_id = GLib.timeout_add(desired_ms, self._tick)
                return False
            return True

        self._tick_id = 0
        return False

    # ── Entrées souris & clavier ──────────────────────────────────────────

    def _hit_test(self, mx: float, my: float, exclude_id: Optional[str] = None) -> Optional[str]:
        best_id = None
        best_dist = 9999.0
        for item_id, sx, sy, rad, _depth in self._hit_targets:
            if exclude_id and item_id == exclude_id:
                continue
            d = math.hypot(mx - sx, my - sy)
            if d <= max(14.0, rad) and d < best_dist:
                best_dist = d
                best_id = item_id
        return best_id

    def _open_context_menu(self, ev: Gdk.EventButton, hit_id: Optional[str]) -> None:
        menu = Gtk.Menu()

        def _add_item(label: str, cb: Any) -> None:
            mi = Gtk.MenuItem(label=label)
            mi.connect("activate", lambda *_: cb())
            menu.append(mi)

        if hit_id and hit_id in self._node_map:
            nd = self._node_map[hit_id]
            ntitle = str(nd.get("title") or hit_id)
            cl_name_cur = str((self._cluster_map.get(str(nd.get("cluster_id") or "")) or {}).get("name") or "")
            _add_item(
                "+ Nouveau sous-nœud",
                lambda: (
                    setattr(self, "_pending_parent_id", hit_id),
                    self._entry_node_cluster.set_text(cl_name_cur),
                    self._create_box.set_no_show_all(False),
                    self._create_box.show_all(),
                    self._entry_node_title.grab_focus(),
                ),
            )
            _add_item(f"✎ Modifier « {ntitle[:22]} »", lambda: (self.select_item(hit_id, open_dock=True), self._insp_text.grab_focus()))
            _add_item("⇄ Lier à un autre nœud", lambda: (self.select_item(hit_id, open_dock=False), self._set_tool_mode("link", source_id=hit_id)))
            _add_item("⊕ Fusionner avec un nœud", lambda: (self.select_item(hit_id, open_dock=False), self._set_tool_mode("merge", source_id=hit_id)))

            move_root = Gtk.MenuItem(label="↳ Déplacer vers branche")
            sub = Gtk.Menu()
            for cl in self.graph.get("clusters") or []:
                bcid, bname = str(cl["id"]), str(cl["name"])
                if bcid == str(nd.get("cluster_id")):
                    continue
                smi = Gtk.MenuItem(label=bname)
                smi.connect(
                    "activate",
                    lambda *_a, nid=hit_id, tc=bcid, tn=bname: (
                        self.store.move_node_to_cluster(nid, tc),
                        self._reload_graph(),
                        self.select_item(nid, open_dock=False),
                        self._insp_ai_lbl.set_text(f"Déplacé vers « {tn} »."),
                    ),
                )
                sub.append(smi)
            move_root.set_submenu(sub)
            menu.append(move_root)
            menu.append(Gtk.SeparatorMenuItem())
            _add_item(
                "× Supprimer ce nœud",
                lambda: (
                    self.store.delete_node(hit_id),
                    self._close_inspector() if self.selected_id == hit_id else None,
                    self._reload_graph(),
                ),
            )
        elif hit_id and hit_id in self._cluster_map:
            cl = self._cluster_map[hit_id]
            cname = str(cl.get("name") or hit_id)
            _add_item(
                f"+ Nouveau nœud dans « {cname[:20]} »",
                lambda: (
                    self._entry_node_cluster.set_text(cname),
                    self._create_box.set_no_show_all(False),
                    self._create_box.show_all(),
                    self._entry_node_title.grab_focus(),
                ),
            )
            _add_item("◎ Analyser cette branche", lambda: (self.select_item(hit_id, open_dock=False), self._run_quick_action("analyze_cluster")))
            _add_item("✎ Inspecter la branche", lambda: self.select_item(hit_id, open_dock=False))
        else:
            _add_item(
                "+ Nouveau nœud ici",
                lambda: (
                    self._create_box.set_no_show_all(False),
                    self._create_box.show_all(),
                    self._entry_node_title.grab_focus(),
                ),
            )
            _add_item(
                "+ Nouvelle branche / projet",
                lambda: (
                    self._create_box.set_no_show_all(False),
                    self._create_box.show_all(),
                    self._entry_node_cluster.grab_focus(),
                ),
            )
            menu.append(Gtk.SeparatorMenuItem())
            _add_item("↺ Réinitialiser les positions", lambda: (self.store.reset_custom_positions(), self._reload_graph()))
            _add_item(
                "↺ Recentrer la caméra",
                lambda: (
                    setattr(self, "yaw_target", 0.42),
                    setattr(self, "pitch_target", 0.30),
                    setattr(self, "distance_target", 9.4),
                    setattr(self, "focus_target", [0.0, 0.2, 0.0]),
                    self._ensure_tick(),
                ),
            )

        menu.show_all()
        menu.popup_at_pointer(ev)

    def _handle_pair_action(self, src_id: str, dst_id: str, mode: str) -> None:
        if not src_id or not dst_id or src_id == dst_id:
            return
        if src_id not in self._node_map or dst_id not in self._node_map:
            return
        s_title = str(self._node_map[src_id]["title"])
        d_title = str(self._node_map[dst_id]["title"])
        if mode == "merge":
            merged = self.store.merge_nodes(src_id, dst_id)
            if merged is not None:
                self._set_tool_mode("select")
                self._reload_graph()
                self.select_item(dst_id, open_dock=False)
                self._insp_ai_lbl.set_text(f"Fusionné « {s_title} » dans « {d_title} ».")
            return
        if mode == "link":
            if dst_id in self._adj_map.get(src_id, set()):
                self.store.remove_edge(src_id, dst_id)
                msg = f"Lien retiré : « {s_title} » × « {d_title} »."
            else:
                self.store.add_edge(src_id, dst_id, kind="manual")
                msg = f"Relié : « {s_title} » ↔ « {d_title} »."
            self._set_tool_mode("select")
            self._reload_graph()
            self.select_item(dst_id, open_dock=False)
            self._insp_ai_lbl.set_text(msg)
            return

        # Mode select (drag & drop node -> node) : proposer Fusionner ou Relier en 1 clic
        self.select_item(dst_id, open_dock=False)
        self._set_ai_result(
            f"« {s_title} » déposé sur « {d_title} » :",
            actions=[
                (f"⊕ Fusionner dans « {d_title[:16]} »", lambda a=src_id, b=dst_id: self._handle_pair_action(a, b, "merge")),
                (f"⇄ Relier à « {d_title[:16]} »", lambda a=src_id, b=dst_id: self._handle_pair_action(a, b, "link")),
            ],
        )

    def _on_canvas_press(self, _w: Any, ev: Gdk.EventButton) -> bool:
        self.canvas.grab_focus()
        mx, my = float(ev.x), float(ev.y)
        if ev.type == Gdk.EventType.DOUBLE_BUTTON_PRESS:
            hit = self._hit_test(mx, my)
            if hit:
                self.select_item(hit, open_dock=True)
                if hit in self._node_map:
                    self._insp_text.grab_focus()
            return True
        if ev.button in (1, 2, 3):
            self._dragging = True
            self._drag_btn = int(ev.button)
            self._drag_origin = (mx, my)
            self._drag_last = (mx, my)
            self._drag_cursor = (mx, my)
            self._drag_moved = 0.0
            self._drag_drop_target = None
            hit = self._hit_test(mx, my) if ev.button == 1 else None
            if hit and hit in self._node_map:
                self._drag_node_id = hit
                self._drag_node_start_pos = self._item_pos_3d(hit)
            else:
                self._drag_node_id = None
            return True
        return False

    def _on_canvas_release(self, _w: Any, ev: Gdk.EventButton) -> bool:
        if not self._dragging:
            return False
        mx, my = float(ev.x), float(ev.y)
        btn = self._drag_btn
        moved = self._drag_moved
        drag_node = self._drag_node_id
        drop_target = self._drag_drop_target
        self._dragging = False
        self._drag_node_id = None
        self._drag_drop_target = None

        if btn == 3 and moved < 6.0:
            self._open_context_menu(ev, self._hit_test(mx, my))
            return True

        if btn == 1 and moved < 6.0:
            hit = self._hit_test(mx, my)
            if self._tool_mode in ("link", "merge"):
                if hit and hit in self._node_map:
                    if self._tool_source_id is None:
                        self._set_tool_mode(self._tool_mode, source_id=hit)
                    elif self._tool_source_id != hit:
                        self._handle_pair_action(self._tool_source_id, hit, self._tool_mode)
                elif not hit:
                    self._set_tool_mode("select")
                return True
            if hit:
                self.select_item(hit, open_dock=True)
            else:
                self._close_inspector()
            return True

        if btn == 1 and drag_node and moved >= 6.0:
            if drop_target and drop_target in self._cluster_map:
                cname = str(self._cluster_map[drop_target]["name"])
                self.store.move_node_to_cluster(drag_node, drop_target)
                self._reload_graph()
                self.select_item(drag_node, open_dock=False)
                self._insp_ai_lbl.set_text(f"Déplacé vers « {cname} ».")
            elif drop_target and drop_target in self._node_map and drop_target != drag_node:
                self._handle_pair_action(drag_node, drop_target, self._tool_mode)
            else:
                # Repositionnement libre 3D relatif à la caméra
                dx_tot = mx - self._drag_origin[0]
                dy_tot = my - self._drag_origin[1]
                h_alloc = max(200.0, float(self.canvas.get_allocated_height() or 720))
                focal = (h_alloc * 0.5) / math.tan(math.radians(34.0))
                scale = max(0.004, self.distance / max(120.0, focal))
                cyaw, syaw = math.cos(self.yaw), math.sin(self.yaw)
                cp, sp = math.cos(self.pitch), math.sin(self.pitch)
                sx0, sy0, sz0 = self._drag_node_start_pos
                nx = sx0 + (cyaw * dx_tot + syaw * sp * dy_tot) * scale
                ny = sy0 + (-cp * dy_tot) * scale
                nz = sz0 + (syaw * dx_tot - cyaw * sp * dy_tot) * scale
                self.store.set_node_custom_pos(drag_node, (nx, ny, nz))
                self._reload_graph()
            self.canvas.queue_draw()
            return True
        return True

    def _on_canvas_motion(self, _w: Any, ev: Gdk.EventMotion) -> bool:
        mx, my = float(ev.x), float(ev.y)
        if not self._dragging:
            new_hover = self._hit_test(mx, my)
            if new_hover != self.hover_id:
                self.hover_id = new_hover
                self.canvas.queue_draw()
            return False
        dx = mx - self._drag_last[0]
        dy = my - self._drag_last[1]
        self._drag_last = (mx, my)
        self._drag_cursor = (mx, my)
        self._drag_moved += abs(dx) + abs(dy)
        if self._drag_btn == 1 and self._drag_node_id and self._drag_moved >= 6.0:
            self._drag_drop_target = self._hit_test(mx, my, exclude_id=self._drag_node_id)
            self.canvas.queue_draw()
            return True
        shift_held = bool(ev.state & Gdk.ModifierType.SHIFT_MASK)
        if self._drag_btn == 3 or shift_held or self._drag_btn == 2:
            pan_scale = self.distance * 0.0022
            rx, rz = math.cos(self.yaw), math.sin(self.yaw)
            self.focus_target[0] -= rx * dx * pan_scale
            self.focus_target[2] -= rz * dx * pan_scale
            self.focus_target[1] += dy * pan_scale
        else:
            self.yaw_target += dx * 0.0068
            self.pitch_target = max(-1.15, min(1.22, self.pitch_target + dy * 0.0058))
        self._ensure_tick()
        return True

    def _on_canvas_scroll(self, _w: Any, ev: Gdk.EventScroll) -> bool:
        if ev.direction == Gdk.ScrollDirection.SMOOTH:
            delta = float(ev.delta_y) * 0.9
        elif ev.direction in (Gdk.ScrollDirection.DOWN, Gdk.ScrollDirection.RIGHT):
            delta = 0.85
        else:
            delta = -0.85
        self.distance_target = max(3.2, min(16.5, self.distance_target + delta))
        self._refresh_hud_badges()
        self._ensure_tick()
        return True

    def _text_widget_focused(self) -> bool:
        fw = self.get_focus()
        return isinstance(fw, (Gtk.Entry, Gtk.TextView))

    def _on_key_down(self, _w: Any, ev: Gdk.EventKey) -> bool:
        kn = Gdk.keyval_name(ev.keyval) or ""
        if kn == "Escape":
            if self._tool_mode != "select":
                self._set_tool_mode("select")
                return True
            if self._create_box.get_visible():
                self._create_box.hide()
                return True
            if self._obj_box.get_visible():
                self._obj_box.hide()
                return True
            if self._inspector_box.get_visible():
                self._close_inspector()
                return True
            if self._ai_dock_body.get_visible():
                self._ai_dock_body.hide()
                return True
            self.destroy()
            return True
        if self._text_widget_focused():
            return False
        if kn in ("l", "L"):
            self._set_tool_mode("select" if self._tool_mode == "link" else "link")
            return True
        if kn in ("m", "M"):
            self._set_tool_mode("select" if self._tool_mode == "merge" else "merge")
            return True
        if kn in ("Tab", "ISO_Left_Tab"):
            order = list(self._cluster_map.keys()) + list(self._node_map.keys())
            if order:
                step = -1 if kn == "ISO_Left_Tab" else 1
                cur = order.index(self.selected_id) if self.selected_id in order else (-1 if step > 0 else 0)
                self.select_item(order[(cur + step) % len(order)], open_dock=False)
                return True
        if kn in ("r", "R", "Home"):
            self.yaw_target = 0.42
            self.pitch_target = 0.30
            self.distance_target = 9.4
            self.focus_target = [0.0, 0.2, 0.0]
            self._ensure_tick()
            return True
        if kn.lower() in ("w", "a", "s", "d", "q", "z") or kn in ("Up", "Down", "Left", "Right"):
            self._keys.add(kn.lower() if len(kn) == 1 else kn)
            self._ensure_tick()
            return True
        return False

    def _on_key_up(self, _w: Any, ev: Gdk.EventKey) -> bool:
        kn = Gdk.keyval_name(ev.keyval) or ""
        self._keys.discard(kn.lower() if len(kn) == 1 else kn)
        return False

    def _on_destroy(self, *_args: Any) -> None:
        if self._tick_id:
            try:
                GLib.source_remove(self._tick_id)
            except Exception:
                pass
            self._tick_id = 0
        self._wall_surf = None
        self._bg_cache = None
        self._glow_sprites.clear()
        if self.standalone:
            Gtk.main_quit()

    # ── Rendu Cairo 3D optimisé (zéro RadialGradient / zéro trigo redondante) ─

    @staticmethod
    def _rot_xz(x: float, y: float, z: float, tx: float, tz: float) -> Tuple[float, float, float]:
        return _rot_xz(x, y, z, tx, tz)

    def _ensure_bg_cache(self, w: int, h: int) -> cairo.ImageSurface:
        if self._bg_cache is not None and self._bg_cache_size == (w, h):
            return self._bg_cache
        (bg_r, bg_g, bg_b), (ar, ag, ab), _sec = self._palette
        surf = cairo.ImageSurface(cairo.FORMAT_RGB24, w, h)
        bcr = cairo.Context(surf)
        bcr.set_source_rgb(bg_r * 0.55, bg_g * 0.55, bg_b * 0.55)
        bcr.paint()
        if self._wall_surf is not None:
            bcr.save()
            pat = cairo.SurfacePattern(self._wall_surf)
            pat.set_filter(cairo.FILTER_BILINEAR)
            sw = max(1.0, float(self._wall_surf.get_width()))
            sh = max(1.0, float(self._wall_surf.get_height()))
            sc = max(w / sw, h / sh)
            mat = cairo.Matrix(xx=sc, yy=sc, x0=(w - sw * sc) * 0.5, y0=(h - sh * sc) * 0.5)
            mat.invert()
            pat.set_matrix(mat)
            bcr.set_source(pat)
            bcr.paint_with_alpha(0.055)
            bcr.restore()
        vig = cairo.RadialGradient(w * 0.5, h * 0.5, h * 0.08, w * 0.5, h * 0.5, max(w, h) * 0.65)
        vig.add_color_stop_rgba(0.0, ar, ag, ab, 0.07)
        vig.add_color_stop_rgba(0.45, bg_r * 0.35, bg_g * 0.35, bg_b * 0.35, 0.30)
        vig.add_color_stop_rgba(1.0, 0.01, 0.012, 0.018, 0.88)
        bcr.set_source(vig)
        bcr.paint()
        self._bg_cache = surf
        self._bg_cache_size = (w, h)
        return surf

    def _measure_text(self, cr: cairo.Context, font_size: float, text: str) -> Tuple[float, float]:
        key = (font_size, text)
        cached = self._text_ext_cache.get(key)
        if cached is not None:
            return cached
        cr.set_font_size(font_size)
        ext = cr.text_extents(text)
        val = (float(ext.width), float(ext.x_bearing))
        if len(self._text_ext_cache) < 512:
            self._text_ext_cache[key] = val
        return val

    @staticmethod
    def _blit_glow(cr: cairo.Context, sprite: cairo.ImageSurface, cx: float, cy: float, radius: float, alpha: float = 1.0) -> None:
        if radius < 1.0 or alpha <= 0.01:
            return
        sz = float(sprite.get_width())
        sc = (radius * 2.0) / sz
        cr.save()
        cr.translate(cx - radius, cy - radius)
        cr.scale(sc, sc)
        pat = cairo.SurfacePattern(sprite)
        pat.set_filter(cairo.FILTER_FAST)
        cr.set_source(pat)
        cr.paint_with_alpha(alpha)
        cr.restore()

    def _draw_orbital_rings(
        self,
        cr: cairo.Context,
        cam: Tuple[float, float, float],
        w: float,
        h: float,
        ar: float,
        ag: float,
        ab: float,
        sr: float,
        sg: float,
        sb: float,
        proj_fn: Optional[Any] = None,
    ) -> None:
        proj = proj_fn if proj_fn is not None else (lambda x, y, z: project_point((x, y, z), cam, self.yaw, self.pitch, w, h))
        alpha_scale = 1.0 - self.mode_blend * 0.45
        cr.set_antialias(cairo.ANTIALIAS_FAST)

        # Orbites & méridiens pré-calculés, batchés par type
        orbits = []
        meridians = []
        ticks_all = []
        for ri, ring in enumerate(self.layouts["rings"]):
            pts = ring.get("points") or ()
            if ring["kind"] == "meridian":
                meridians.append(pts)
            else:
                orbits.append((ri, pts))
                if ring.get("ticks"):
                    ticks_all.extend(ring["ticks"])

        if meridians:
            cr.new_path()
            for pts in meridians:
                started = False
                for rx, ry, rz in pts:
                    p = proj(rx, ry, rz)
                    if p is None:
                        started = False
                        continue
                    if not started:
                        cr.move_to(p[0], p[1])
                        started = True
                    else:
                        cr.line_to(p[0], p[1])
            cr.set_source_rgba(sr, sg, sb, 0.14 * max(0.35, alpha_scale))
            cr.set_line_width(0.8)
            cr.stroke()

        if orbits:
            cr.new_path()
            for _ri, pts in orbits:
                started = False
                for rx, ry, rz in pts:
                    p = proj(rx, ry, rz)
                    if p is None:
                        started = False
                        continue
                    if not started:
                        cr.move_to(p[0], p[1])
                        started = True
                    else:
                        cr.line_to(p[0], p[1])
            cr.set_source_rgba(ar, ag, ab, 0.21 * max(0.35, alpha_scale))
            cr.set_line_width(0.9)
            cr.stroke()

        if ticks_all:
            cr.new_path()
            for (x1, y1, z1), (x2, y2, z2) in ticks_all:
                p1 = proj(x1, y1, z1)
                p2 = proj(x2, y2, z2)
                if p1 and p2:
                    cr.move_to(p1[0], p1[1])
                    cr.line_to(p2[0], p2[1])
            cr.set_source_rgba(ar, ag, ab, 0.30 * alpha_scale)
            cr.set_line_width(0.9)
            cr.stroke()

        cr.set_antialias(cairo.ANTIALIAS_DEFAULT)

        # Repère zénithal année courante (ex: 2026)
        p_zen = proj(0.0, 5.55, 0.0)
        if p_zen:
            tw, _xb = self._measure_text(cr, 11.0, self._year_spaced)
            cr.set_font_size(11.0)
            cr.set_source_rgba(ar, ag, ab, 0.62)
            cr.move_to(p_zen[0] - tw * 0.5, p_zen[1])
            cr.show_text(self._year_spaced)

    def _draw_crystal_core(
        self,
        cr: cairo.Context,
        cam: Tuple[float, float, float],
        w: float,
        h: float,
        ar: float,
        ag: float,
        ab: float,
        sr: float,
        sg: float,
        sb: float,
        proj_fn: Optional[Any] = None,
    ) -> None:
        """Polyèdre cristallin central 3D translucide + halo sprite pré-calculé."""
        proj = proj_fn if proj_fn is not None else (lambda x, y, z: project_point((x, y, z), cam, self.yaw, self.pitch, w, h))
        p_ctr = proj(0.0, 0.0, 0.0)
        if p_ctr is None:
            return
        cx, cy, depth = p_ctr
        pulse = 1.0 + (math.sin(self.core_phase * 2.4) * 0.14 if self._ai_busy else 0.0)
        glow_r = max(18.0, min(220.0, (220.0 / depth) * pulse))
        cr_r, cr_g, cr_b = (sr, sg, sb) if self._ai_busy else (ar, ag, ab)

        sprite = self._glow_sprites.get("core_busy" if self._ai_busy else "core")
        if sprite is not None:
            self._blit_glow(cr, sprite, cx, cy, glow_r, 0.88 if self._ai_busy else 0.68)

        # Octaèdre 3D tournant doucement
        rot = self.core_phase * 0.65
        s = 0.72 * pulse
        verts_raw = (
            (0.0, s * 1.15, 0.0),
            (0.0, -s * 1.15, 0.0),
            (s, 0.0, 0.0),
            (-s, 0.0, 0.0),
            (0.0, 0.0, s),
            (0.0, 0.0, -s),
        )
        cr_cos, cr_sin = math.cos(rot), math.sin(rot)
        pts_2d = [proj(vx * cr_cos - vz * cr_sin, vy, vx * cr_sin + vz * cr_cos) for vx, vy, vz in verts_raw]

        faces = (
            (0, 2, 4), (0, 4, 3), (0, 3, 5), (0, 5, 2),
            (1, 4, 2), (1, 3, 4), (1, 5, 3), (1, 2, 5),
        )
        # Batch des faces translucides + arêtes en 2 passes
        cr.new_path()
        for a, b, c in faces:
            pa, pb, pc = pts_2d[a], pts_2d[b], pts_2d[c]
            if pa and pb and pc:
                cr.move_to(pa[0], pa[1])
                cr.line_to(pb[0], pb[1])
                cr.line_to(pc[0], pc[1])
                cr.close_path()
        cr.set_source_rgba(cr_r, cr_g, cr_b, 0.14)
        cr.fill_preserve()
        cr.set_source_rgba(0.95, 0.97, 1.0, 0.38)
        cr.set_line_width(1.0)
        cr.stroke()

    def _draw_synaptic_links(
        self,
        cr: cairo.Context,
        cam: Tuple[float, float, float],
        w: float,
        h: float,
        proj_cache: Dict[str, Tuple[float, float, float]],
        ar: float,
        ag: float,
        ab: float,
        sr: float,
        sg: float,
        sb: float,
    ) -> None:
        del cam, w, h
        origin_p = proj_cache.get("__core__")
        sel = self.selected_id
        sel_neighbors = self._adj_map.get(sel, set()) if sel else set()
        if sel and sel in self._cluster_map:
            sel_neighbors = {str(n["id"]) for n in self.graph["nodes"] if str(n.get("cluster_id")) == sel}
        cr.set_antialias(cairo.ANTIALIAS_FAST)

        # 1. Liens noyau -> hubs de clusters (batchés en 2 passes : inactifs / actifs)
        if origin_p:
            ox, oy = origin_p[0], origin_p[1]
            inact_core: List[Tuple[float, float]] = []
            act_core: List[Tuple[float, float]] = []
            sel_cl = self._node_map[sel].get("cluster_id") if sel in self._node_map else sel
            for cid in self._cluster_map:
                cp = proj_cache.get(cid)
                if not cp:
                    continue
                if cid == sel_cl:
                    act_core.append((cp[0], cp[1]))
                else:
                    inact_core.append((cp[0], cp[1]))
            if inact_core:
                cr.new_path()
                for tx, ty in inact_core:
                    cr.move_to(ox, oy)
                    cr.line_to(tx, ty)
                cr.set_source_rgba(ar, ag, ab, 0.18)
                cr.set_line_width(0.75)
                cr.stroke()
            if act_core:
                cr.new_path()
                for tx, ty in act_core:
                    cr.move_to(ox, oy)
                    cr.line_to(tx, ty)
                cr.set_source_rgba(0.96, 0.98, 1.0, 0.50)
                cr.set_line_width(1.35)
                cr.stroke()

        # 2. Gerbes synaptiques (batchées : droites pendant rotation rapide, Bézier au repos)
        curve_lift = 18.0 * (1.0 - self.mode_blend * 0.5)
        fast_drag = self._dragging
        inact_fils: List[Tuple[float, float, float, float]] = []
        act_fils: List[Tuple[float, float, float, float]] = []
        for nd in self.graph["nodes"]:
            nid = str(nd["id"])
            cid = str(nd.get("cluster_id") or "")
            pid = str(nd.get("parent_id") or "").strip()
            p_n = proj_cache.get(nid)
            anchor_id = pid if (pid and pid in proj_cache and pid != nid) else cid
            p_c = proj_cache.get(anchor_id)
            if not p_n or not p_c:
                continue
            item = (p_c[0], p_c[1], p_n[0], p_n[1])
            if sel in (nid, cid, pid) or (nid in sel_neighbors):
                act_fils.append(item)
            else:
                inact_fils.append(item)

        if inact_fils:
            cr.new_path()
            for x0, y0, x1, y1 in inact_fils:
                cr.move_to(x0, y0)
                if fast_drag:
                    cr.line_to(x1, y1)
                else:
                    mx = (x0 + x1) * 0.5
                    cr.curve_to(mx, y0 - curve_lift * 0.15, mx, y1, x1, y1)
            cr.set_source_rgba(ar, ag, ab, 0.24 if self.show_all_links else 0.16)
            cr.set_line_width(0.68)
            cr.stroke()

        if act_fils:
            cr.new_path()
            for x0, y0, x1, y1 in act_fils:
                cr.move_to(x0, y0)
                if fast_drag:
                    cr.line_to(x1, y1)
                else:
                    mx = (x0 + x1) * 0.5
                    cr.curve_to(mx, y0 - curve_lift * 0.15, mx, y1, x1, y1)
            cr.set_source_rgba(sr, sg, sb, 0.64)
            cr.set_line_width(1.15)
            cr.stroke()

        # 3. Liens sémantiques / wikilinks / manuels (batchés + capés à 260)
        bg_edges: List[Tuple[float, float, float, float]] = []
        sec_edges: List[Tuple[float, float, float, float]] = []
        dir_edges: List[Tuple[float, float, float, float]] = []
        shown = 0
        for e in self.graph.get("edges") or []:
            if shown >= 260:
                break
            s, d = str(e["src"]), str(e["dst"])
            is_direct = sel is not None and (s == sel or d == sel)
            is_sec = sel is not None and (s in sel_neighbors or d in sel_neighbors)
            if not self.show_all_links and not is_direct and not is_sec:
                continue
            ps = proj_cache.get(s)
            pd = proj_cache.get(d)
            if not ps or not pd:
                continue
            seg = (ps[0], ps[1], pd[0], pd[1])
            if is_direct:
                dir_edges.append(seg)
            elif is_sec:
                sec_edges.append(seg)
            else:
                bg_edges.append(seg)
            shown += 1

        if bg_edges:
            cr.new_path()
            for x0, y0, x1, y1 in bg_edges:
                cr.move_to(x0, y0)
                cr.line_to(x1, y1)
            cr.set_source_rgba(ar, ag, ab, 0.14)
            cr.set_line_width(0.60)
            cr.stroke()
        if sec_edges:
            cr.new_path()
            for x0, y0, x1, y1 in sec_edges:
                cr.move_to(x0, y0)
                cr.line_to(x1, y1)
            cr.set_source_rgba(ar, ag, ab, 0.34)
            cr.set_line_width(0.95)
            cr.stroke()
        for x0, y0, x1, y1 in dir_edges:
            grad = cairo.LinearGradient(x0, y0, x1, y1)
            grad.add_color_stop_rgba(0.0, 0.98, 0.99, 1.0, 0.92)
            grad.add_color_stop_rgba(0.55, sr, sg, sb, 0.85)
            grad.add_color_stop_rgba(1.0, ar, ag, ab, 0.80)
            cr.set_source(grad)
            cr.set_line_width(1.7)
            cr.move_to(x0, y0)
            cr.line_to(x1, y1)
            cr.stroke()

        cr.set_antialias(cairo.ANTIALIAS_DEFAULT)

    def _on_draw(self, w_obj: Gtk.Widget, cr: cairo.Context) -> bool:
        t_draw0 = time.perf_counter()
        w_i = max(1, int(w_obj.get_allocated_width()))
        h_i = max(1, int(w_obj.get_allocated_height()))
        w, h = float(w_i), float(h_i)
        _bg_rgb, (ar, ag, ab), (sr, sg, sb) = self._palette

        # 1. Blit instantané du fond pré-calculé (obsidienne + voile fond + vignette radiale)
        bg_surf = self._ensure_bg_cache(w_i, h_i)
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_surface(bg_surf, 0.0, 0.0)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)

        # Pré-calcul trigonométrique caméra unique pour toute la frame
        yaw = self.yaw
        pitch = self.pitch
        dist = self.distance
        cyaw, syaw = math.cos(yaw), math.sin(yaw)
        cp, sp = math.cos(pitch), math.sin(pitch)
        cam_x = self.focus[0] - syaw * cp * dist
        cam_y = self.focus[1] - sp * dist
        cam_z = self.focus[2] + cyaw * cp * dist
        cam = (cam_x, cam_y, cam_z)
        focal = (h * 0.5) / math.tan(math.radians(34.0))
        hw, hh = w * 0.5, h * 0.5

        def _proj(x: float, y: float, z: float) -> Optional[Tuple[float, float, float]]:
            dx = x - cam_x
            dy = y - cam_y
            dz = z - cam_z
            rx = dx * cyaw + dz * syaw
            rz_raw = -dx * syaw + dz * cyaw
            depth = -rz_raw * cp + dy * sp
            if depth < 0.25:
                return None
            inv = focal / depth
            ry = dy * cp + rz_raw * sp
            return (hw + rx * inv, hh - ry * inv, depth)

        # 2. Fond sobre sans ciel étoilé
        cr.select_font_face("JetBrains Mono", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)

        # 3. Anneaux orbitaux gradués & méridiens (pré-calculés)
        self._draw_orbital_rings(cr, cam, w, h, ar, ag, ab, sr, sg, sb, proj_fn=_proj)

        # 4. Projection de tous les hubs & nœuds
        proj_cache: Dict[str, Tuple[float, float, float]] = {}
        p_core = _proj(0.0, 0.0, 0.0)
        if p_core:
            proj_cache["__core__"] = p_core
        t_morph = self.mode_blend
        cl_layouts = self.layouts["clusters"]
        nd_layouts = self.layouts["nodes"]
        for cid in self._cluster_map:
            rec = cl_layouts.get(cid)
            if rec:
                pp, pn = rec["planetary"], rec["neural"]
                pc = _proj(pp[0] + (pn[0] - pp[0]) * t_morph, pp[1] + (pn[1] - pp[1]) * t_morph, pp[2] + (pn[2] - pp[2]) * t_morph)
                if pc:
                    proj_cache[cid] = pc
        for nid in self._node_map:
            rec = nd_layouts.get(nid)
            if rec:
                pp, pn = rec["planetary"], rec["neural"]
                pnd = _proj(pp[0] + (pn[0] - pp[0]) * t_morph, pp[1] + (pn[1] - pp[1]) * t_morph, pp[2] + (pn[2] - pp[2]) * t_morph)
                if pnd:
                    proj_cache[nid] = pnd

        # 5. Liens synaptiques courbes & faisceaux sélectionnés
        self._draw_synaptic_links(cr, cam, w, h, proj_cache, ar, ag, ab, sr, sg, sb)

        # 6. Noyau cristallin central
        self._draw_crystal_core(cr, cam, w, h, ar, ag, ab, sr, sg, sb, proj_fn=_proj)

        # 7. Rendu trié en profondeur des sphères 3D (rayon proportionnel aux sous-nœuds / liens)
        draw_items: List[Tuple[float, str, str, float, float, float]] = []
        for cid in self._cluster_map:
            pc = proj_cache.get(cid)
            if pc:
                c_rad = compute_node_visual_radius("cluster", self._cluster_counts.get(cid, 0), pc[2])
                draw_items.append((pc[2], "cluster", cid, pc[0], pc[1], c_rad))
        for nid in self._node_map:
            pn = proj_cache.get(nid)
            if pn:
                n_rad = compute_node_visual_radius("node", self._sub_counts.get(nid, 0), pn[2])
                draw_items.append((pn[2], "node", nid, pn[0], pn[1], n_rad))
        draw_items.sort(key=lambda x: -x[0])

        hit_targets: List[Tuple[str, float, float, float, float]] = []
        tier = get_zoom_tier(dist)
        labels_to_draw: List[Tuple[str, str, str, float, float, float, bool]] = []
        sel = self.selected_id
        sel_nbs = self._adj_map.get(sel, set()) if sel else set()
        sp_acc = self._glow_sprites.get("accent")
        sp_sec = self._glow_sprites.get("secondary")

        for dp, kind, item_id, sx, sy, rad in draw_items:
            if sx < -80 or sx > w + 80 or sy < -80 or sy > h + 80:
                continue
            hit_targets.append((item_id, sx, sy, rad + 6.0, dp))
            is_sel = item_id == sel
            is_hov = item_id == self.hover_id
            is_rel = is_sel or item_id in sel_nbs
            use_sec = (
                (kind == "cluster" and int((self._cluster_map[item_id]).get("color_slot") or 0) == 1)
                or (kind == "node" and int((self._cluster_map.get(str(self._node_map[item_id].get("cluster_id"))) or {}).get("color_slot") or 0) == 1)
            )
            is_sec_tone = use_sec or is_sel
            cr_r, cr_g, cr_b = (sr, sg, sb) if is_sec_tone else (ar, ag, ab)
            alpha_fade = max(0.32, min(1.0, 11.5 / max(3.5, dp)))

            sprite = sp_sec if is_sec_tone else sp_acc
            if sprite is not None:
                hr = rad * (2.6 if (is_sel or is_hov or kind == "cluster") else 1.85)
                self._blit_glow(cr, sprite, sx, sy, hr, (0.92 if is_sel else 0.72) * alpha_fade)

            cr.set_source_rgba(0.98, 0.99, 1.0, 0.96 if (is_sel or is_hov or kind == "cluster") else 0.80 * alpha_fade)
            cr.arc(sx, sy, rad * (0.68 if kind == "node" else 0.78), 0.0, math.tau)
            cr.fill_preserve()
            cr.set_source_rgba(cr_r, cr_g, cr_b, 0.95 * alpha_fade)
            cr.set_line_width(1.6 if is_sel else 1.0)
            cr.stroke()

            if is_sel or is_hov:
                cr.set_source_rgba(0.98, 0.99, 1.0, 0.82 if is_sel else 0.45)
                cr.set_line_width(1.2)
                cr.arc(sx, sy, rad + 5.0, 0.0, math.tau)
                cr.stroke()

            if kind == "cluster":
                cl = self._cluster_map[item_id]
                labels_to_draw.append((kind, str(cl["name"]), self._cluster_subtitles.get(item_id, ""), sx, sy, rad, is_sel or is_hov))
            elif tier == "NEAR" or is_rel or is_hov:
                nd = self._node_map[item_id]
                labels_to_draw.append((kind, str(nd["title"])[:26], "", sx, sy, rad, is_sel or is_hov))

        self._hit_targets = list(reversed(hit_targets))

        # 8. Cartes-labels verre avec rejet simple de chevauchement AABB & cache text_extents
        placed: List[Tuple[float, float, float, float]] = []
        labels_to_draw.sort(key=lambda x: (0 if x[6] else (1 if x[0] == "cluster" else 2)))
        for kind, title, sub, sx, sy, rad, prio in labels_to_draw:
            f_t = 10.0 if kind == "cluster" else 8.8
            tw, xbt = self._measure_text(cr, f_t, title)
            sw, xbs = self._measure_text(cr, 8.0, sub) if sub else (0.0, 0.0)
            box_w = max(tw, sw) + 16.0
            box_h = 30.0 if sub else 18.0
            bx = max(12.0, min(w - box_w - 12.0, sx - box_w * 0.5))
            by = sy - rad - box_h - 8.0
            if by < 56.0:
                by = sy + rad + 8.0
            rect = (bx - 2.0, by - 2.0, bx + box_w + 2.0, by + box_h + 2.0)
            if not prio and any(not (rect[2] < r[0] or rect[0] > r[2] or rect[3] < r[1] or rect[1] > r[3]) for r in placed):
                continue
            placed.append(rect)

            _cairo_round_rect(cr, bx, by, box_w, box_h, 8.0)
            cr.set_source_rgba(0.03, 0.04, 0.06, 0.84 if kind == "cluster" or prio else 0.72)
            cr.fill_preserve()
            cr.set_source_rgba(sr if prio else ar, sg if prio else ag, sb if prio else ab, 0.78 if prio else 0.22)
            cr.set_line_width(1.1 if prio else 0.8)
            cr.stroke()

            cr.set_font_size(f_t)
            cr.set_source_rgba(0.96, 0.97, 0.99, 0.96 if (kind == "cluster" or prio) else 0.86)
            cr.move_to(bx + (box_w - tw) * 0.5 - xbt, by + 12.5)
            cr.show_text(title)
            if sub:
                cr.set_font_size(8.0)
                cr.set_source_rgba(0.72, 0.76, 0.82, 0.86)
                cr.move_to(bx + (box_w - sw) * 0.5 - xbs, by + 24.0)
                cr.show_text(sub)

        # 9. Indicateur de glisser-déposer (déplacement / lien / fusion)
        if self._drag_node_id and self._drag_moved >= 6.0 and self._drag_node_id in proj_cache:
            ps_drag = proj_cache[self._drag_node_id]
            cx_m, cy_m = self._drag_cursor
            cr.set_source_rgba(sr if self._tool_mode == "merge" else ar, sg if self._tool_mode == "merge" else ag, sb if self._tool_mode == "merge" else ab, 0.88)
            cr.set_line_width(1.8)
            cr.set_dash([5.0, 4.0])
            cr.move_to(ps_drag[0], ps_drag[1])
            cr.line_to(cx_m, cy_m)
            cr.stroke()
            cr.set_dash([])
            hint_txt = "✥ Poser ici"
            tgt_id = self._drag_drop_target
            if tgt_id and tgt_id in self._cluster_map:
                hint_txt = f"↳ Déplacer dans « {self._cluster_map[tgt_id]['name']} »"
            elif tgt_id and tgt_id in self._node_map:
                tn = self._node_map[tgt_id]["title"]
                if self._tool_mode == "merge":
                    hint_txt = f"⊕ Fusionner avec « {tn} »"
                elif self._tool_mode == "link":
                    hint_txt = f"⇄ Relier à « {tn} »"
                else:
                    hint_txt = f"⇄ Relier / ⊕ Fusionner « {tn} »"
            if tgt_id and tgt_id in proj_cache:
                pt = proj_cache[tgt_id]
                cr.arc(pt[0], pt[1], 18.0, 0.0, math.tau)
                cr.set_line_width(1.6)
                cr.stroke()
            hw_t, xb_t = self._measure_text(cr, 9.5, hint_txt)
            hx = max(12.0, min(w - hw_t - 24.0, cx_m + 14.0))
            hy = max(56.0, min(h - 44.0, cy_m - 12.0))
            _cairo_round_rect(cr, hx, hy, hw_t + 16.0, 22.0, 7.0)
            cr.set_source_rgba(0.03, 0.04, 0.06, 0.88)
            cr.fill_preserve()
            cr.set_source_rgba(ar, ag, ab, 0.72)
            cr.set_line_width(1.0)
            cr.stroke()
            cr.set_font_size(9.5)
            cr.set_source_rgba(0.97, 0.98, 0.99, 0.96)
            cr.move_to(hx + 8.0 - xb_t, hy + 14.5)
            cr.show_text(hint_txt)

        self._last_draw_ms = (time.perf_counter() - t_draw0) * 1000.0
        return False


SecondBrainWindow = SpatialRoomWindow


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Project_K — Second Cerveau 3D Orbital & Neural")
    parser.add_argument("--self-test", "--check", dest="self_test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        store = SecondBrainStore()
        g = store.build_graph()
        layouts = compute_brain_layouts(g)
        assert len(g["clusters"]) >= 1 and len(g["nodes"]) >= 1
        assert len(layouts["nodes"]) == len(g["nodes"])
        assert get_zoom_tier(4.5) == "NEAR" and get_zoom_tier(9.0) == "MID" and get_zoom_tier(14.0) == "FAR"
        _ = store.find_missing_links(limit=3)
        quads = build_room_quads(list_live_windows())
        assert len(quads) >= 1
        proj = project_quad(quads[0], (0.0, 0.0, 0.0), 0.0, 0.0, 1280.0, 720.0)
        assert proj is not None and len(proj[0]) == 4
        assert point_in_poly(640.0, 360.0, proj[0])
        print(f"SPATIAL3D SELF-TEST OK ({len(g['clusters'])} clusters, {len(g['nodes'])} nodes, {len(quads)} quads)")
        return 0
    win = SpatialRoomWindow(standalone=True)
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
