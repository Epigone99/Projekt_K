#!/usr/bin/env python3
"""
Project_K — Gestionnaire de Fond d'Écran Minimaliste & Animé (`overlay-os/wallpaper/pk-wall.py`).
Modes supportés (persistés dans `~/.config/project_k/wallpaper.json`) :
  - `black`     : fond noir pur (#000000) [défaut]
  - `wireframe` : grille 1px discrète sur fond noir
  - `image`     : image personnalisée (PNG/JPG/WEBP) via swaybg
  - `animated`  : fond animé futuriste (particules/réseau wireframe sur fond noir) via GtkLayerShell Background
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import random
import re
import shutil
import socket
import subprocess
import sys
from typing import Any, Dict, List, Optional, Tuple

import cairo

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if not (PROJECT_ROOT / "app").is_dir():
    for cand in (Path.home() / "Project_k", Path.home() / "Home" / "PProjets" / "Project_k"):
        if (cand / "app").is_dir():
            PROJECT_ROOT = cand
            break
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.theme_engine import ThemeEngine, _hex_to_rgb  # noqa: E402

WALL_CFG_PATH = Path(os.path.expanduser("~/.config/project_k/wallpaper.json"))
GALLERY_DIRS: Tuple[Path, ...] = (
    Path.home() / ".local" / "share" / "backgrounds",
    Path.home() / ".config" / "project_k" / "wallpapers",
)
GALLERY_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".mp4", ".webm", ".mkv", ".gif"}
VIDEO_EXTS = {".mp4", ".webm", ".mkv", ".gif"}


def list_gallery_wallpapers(dirs: Optional[List[Path]] = None) -> List[Path]:
    """Liste les images/vidéos présentes dans les dossiers de galerie, triées par date récente."""
    scan_dirs = dirs if dirs is not None else list(GALLERY_DIRS)
    seen: set[str] = set()
    found: List[Tuple[float, Path]] = []
    for d in scan_dirs:
        try:
            dp = Path(os.path.expanduser(str(d)))
            if not dp.is_dir():
                continue
            for entry in dp.iterdir():
                candidates = [entry]
                if entry.is_dir():
                    try:
                        candidates = [sub for sub in entry.iterdir() if sub.is_file()]
                    except OSError:
                        candidates = []
                for cand in candidates:
                    if not cand.is_file():
                        continue
                    if cand.suffix.lower() not in GALLERY_EXTS:
                        continue
                    try:
                        key = str(cand.resolve())
                        mtime = cand.stat().st_mtime
                    except OSError:
                        continue
                    if key in seen:
                        continue
                    seen.add(key)
                    found.append((mtime, cand))
        except OSError:
            continue
    found.sort(key=lambda it: -it[0])
    return [p for _, p in found]


def import_wallpaper_to_gallery(src: Path, dest_dir: Optional[Path] = None) -> Path:
    """Copie un fond d'écran dans `~/.local/share/backgrounds/` (ou `dest_dir`) sans écrasement."""
    src_p = Path(os.path.expanduser(str(src)))
    if not src_p.is_file():
        raise FileNotFoundError(f"Fichier introuvable: {src_p}")
    target_dir = Path(os.path.expanduser(str(dest_dir))) if dest_dir is not None else GALLERY_DIRS[0]
    target_dir.mkdir(parents=True, exist_ok=True)
    dst = target_dir / src_p.name
    if dst.exists() and dst.resolve() != src_p.resolve():
        stem, suf = src_p.stem, src_p.suffix
        idx = 1
        while (target_dir / f"{stem}_{idx}{suf}").exists():
            idx += 1
        dst = target_dir / f"{stem}_{idx}{suf}"
    if not dst.exists() or dst.resolve() != src_p.resolve():
        shutil.copy2(src_p, dst)
    return dst


def remove_wallpaper_from_gallery(path: Path, allowed_dirs: Optional[List[Path]] = None) -> bool:
    """Supprime un fichier de la galerie uniquement s'il réside dans un dossier autorisé."""
    p = Path(os.path.expanduser(str(path)))
    if not p.is_file():
        return False
    roots = allowed_dirs if allowed_dirs is not None else list(GALLERY_DIRS)
    try:
        rp = p.resolve()
    except OSError:
        return False
    for rdir in roots:
        try:
            rr = Path(os.path.expanduser(str(rdir))).resolve()
            if rp.is_relative_to(rr):
                rp.unlink(missing_ok=True)
                return True
        except Exception:
            continue
    return False


def extract_dominant_accent(img_path: Path) -> str:
    """Extrait une couleur d'accent vive `#rrggbb` depuis une image via GdkPixbuf (repli `#38bdf8`)."""
    p = Path(os.path.expanduser(str(img_path)))
    if not p.is_file() or p.suffix.lower() in VIDEO_EXTS:
        return "#38bdf8"
    try:
        import colorsys
        import gi

        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import GdkPixbuf

        pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(p), 48, 48, False)
        pixels = pb.get_pixels()
        n_ch = pb.get_n_channels()
        rs = pb.get_rowstride()
        w, h = pb.get_width(), pb.get_height()
        buckets: Dict[int, List[Tuple[float, float, float]]] = {}
        for y in range(h):
            off = y * rs
            for x in range(w):
                idx = off + x * n_ch
                if n_ch >= 4 and pixels[idx + 3] < 180:
                    continue
                r, g, b = pixels[idx] / 255.0, pixels[idx + 1] / 255.0, pixels[idx + 2] / 255.0
                hue, lum, sat = colorsys.rgb_to_hls(r, g, b)
                if sat > 0.25 and 0.22 < lum < 0.85:
                    bin_h = int(hue * 18) % 18
                    buckets.setdefault(bin_h, []).append((r, g, b))
        if not buckets:
            return "#f4f4f5"
        best = max(buckets.values(), key=len)
        ar = sum(c[0] for c in best) / len(best)
        ag = sum(c[1] for c in best) / len(best)
        ab = sum(c[2] for c in best) / len(best)
        hh, ll, ss = colorsys.rgb_to_hls(ar, ag, ab)
        ll = max(0.52, min(0.72, ll))
        ss = max(0.55, min(0.95, ss))
        nr, ng, nb = colorsys.hls_to_rgb(hh, ll, ss)
        del pb
        try:
            from app.pk_mem import trim_process_memory

            trim_process_memory()
        except Exception:
            pass
        return f"#{int(round(nr * 255)):02x}{int(round(ng * 255)):02x}{int(round(nb * 255)):02x}"
    except Exception:
        return "#38bdf8"


def detect_monitor_resolution() -> Tuple[int, int]:
    """Détecte la résolution exacte du moniteur actif (Hyprland socket/CLI, sinon xrandr, repli 1920x1080)."""
    monitors: Any = None
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "").strip()
    if sig:
        xdg = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}").strip()
        for base in (Path(xdg) / "hypr" / sig, Path("/tmp/hypr") / sig):
            spath = base / ".socket.sock"
            if spath.exists():
                try:
                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                        s.settimeout(0.15)
                        s.connect(str(spath))
                        s.sendall(b"j/monitors")
                        chunks: List[bytes] = []
                        while True:
                            part = s.recv(4096)
                            if not part:
                                break
                            chunks.append(part)
                    monitors = json.loads(b"".join(chunks).decode("utf-8", errors="ignore") or "[]")
                    break
                except Exception:
                    monitors = None

    if not monitors and (sig or os.environ.get("WAYLAND_DISPLAY")) and shutil.which("hyprctl"):
        try:
            proc = subprocess.run(["hyprctl", "monitors", "-j"], capture_output=True, text=True, timeout=0.6)
            if proc.returncode == 0 and proc.stdout:
                monitors = json.loads(proc.stdout)
        except Exception:
            monitors = None

    if isinstance(monitors, list) and monitors:
        picked = next((m for m in monitors if isinstance(m, dict) and m.get("focused")), monitors[0])
        if isinstance(picked, dict):
            try:
                mw = int(picked.get("width") or 0)
                mh = int(picked.get("height") or 0)
                if int(picked.get("transform") or 0) in (1, 3, 5, 7):
                    mw, mh = mh, mw
                if mw >= 640 and mh >= 480:
                    return max(640, min(7680, mw)), max(480, min(4320, mh))
            except (TypeError, ValueError):
                pass

    if shutil.which("xrandr") and os.environ.get("DISPLAY"):
        try:
            proc_x = subprocess.run(["xrandr", "--current"], capture_output=True, text=True, timeout=0.6)
            if proc_x.returncode == 0:
                m_x = re.search(r"\b(\d{3,4})x(\d{3,4})\b[^\n]*\*", proc_x.stdout)
                if m_x:
                    mw, mh = int(m_x.group(1)), int(m_x.group(2))
                    return max(640, min(7680, mw)), max(480, min(4320, mh))
        except Exception:
            pass

    return 1920, 1080


def load_wallpaper_config(cfg_path: Path = WALL_CFG_PATH) -> Dict[str, Any]:
    valid = ("black", "wireframe", "cosmic", "image", "animated", "animated_orbital", "animated_hype", "video")
    base: Dict[str, Any] = {
        "mode": "wireframe",
        "path": "",
        "auto_adapt": True,
        "libraries": {},
        "active_library": "",
        "per_workspace": False,
    }
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            if data.get("mode") in valid:
                base["mode"] = data["mode"]
            base["path"] = str(data.get("path") or "")
            base["auto_adapt"] = bool(data.get("auto_adapt", True))
            libs = data.get("libraries")
            if isinstance(libs, dict):
                clean_libs: Dict[str, List[str]] = {}
                for k, v in libs.items():
                    name = str(k).strip()
                    if name and isinstance(v, list):
                        clean_libs[name] = [str(p) for p in v if str(p).strip()]
                base["libraries"] = clean_libs
            base["active_library"] = str(data.get("active_library") or "").strip()
            base["per_workspace"] = bool(data.get("per_workspace", False))
    except Exception:
        pass
    return base


def save_wallpaper_config(
    mode: str,
    image_path: str = "",
    cfg_path: Path = WALL_CFG_PATH,
    auto_adapt: Optional[bool] = None,
    libraries: Optional[Dict[str, List[str]]] = None,
    active_library: Optional[str] = None,
    per_workspace: Optional[bool] = None,
) -> Dict[str, Any]:
    cur = load_wallpaper_config(cfg_path)
    out: Dict[str, Any] = {
        "mode": mode,
        "path": image_path,
        "auto_adapt": bool(cur.get("auto_adapt", True) if auto_adapt is None else auto_adapt),
        "libraries": dict(cur.get("libraries", {}) if libraries is None else libraries),
        "active_library": str(cur.get("active_library", "") if active_library is None else active_library).strip(),
        "per_workspace": bool(cur.get("per_workspace", False) if per_workspace is None else per_workspace),
    }
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    return out


def save_wallpaper_libraries(
    libraries: Dict[str, List[str]],
    active_library: str,
    per_workspace: bool,
    cfg_path: Path = WALL_CFG_PATH,
) -> Dict[str, Any]:
    cur = load_wallpaper_config(cfg_path)
    clean_libs: Dict[str, List[str]] = {}
    for k, v in (libraries or {}).items():
        name = str(k).strip()
        if not name:
            continue
        clean_libs[name] = [str(p) for p in (v or []) if str(p).strip()]
    act = str(active_library or "").strip()
    if act and act not in clean_libs:
        act = next(iter(clean_libs), "")
    return save_wallpaper_config(
        mode=str(cur.get("mode", "wireframe")),
        image_path=str(cur.get("path", "")),
        cfg_path=cfg_path,
        auto_adapt=bool(cur.get("auto_adapt", True)),
        libraries=clean_libs,
        active_library=act,
        per_workspace=bool(per_workspace),
    )


def _norm_wall_path(p: str | Path) -> str:
    raw = str(p or "").strip()
    if not raw:
        return ""
    try:
        return str(Path(os.path.expanduser(raw)).resolve())
    except OSError:
        return raw


def _next_folder_name(libs: Dict[str, List[str]], prefix: str = "Dossier") -> str:
    idx = 1
    while f"{prefix} {idx}" in libs:
        idx += 1
    return f"{prefix} {idx}"


def _strip_path_from_other_folders(
    libs: Dict[str, List[str]],
    targets: set[str],
    keep_folder: str = "",
) -> Tuple[Dict[str, List[str]], set[str]]:
    """Retire `targets` des autres dossiers et dissout ceux qui tombent sous 2 images."""
    out: Dict[str, List[str]] = {}
    dissolved: set[str] = set()
    for fname, paths in libs.items():
        if fname == keep_folder:
            out[fname] = list(paths)
            continue
        kept = [p for p in paths if _norm_wall_path(p) not in targets]
        if len(kept) < 2:
            dissolved.add(fname)
        else:
            out[fname] = kept
    return out, dissolved


def merge_wallpapers_into_folder(
    source_path: str,
    target_path: str,
    cfg_path: Path = WALL_CFG_PATH,
    folder_name: Optional[str] = None,
) -> Tuple[str, Dict[str, Any]]:
    """Crée un dossier en déposant `source_path` sur `target_path` (ordre `[target, source]`)."""
    cur = load_wallpaper_config(cfg_path)
    src = _norm_wall_path(source_path)
    dst = _norm_wall_path(target_path)
    if not src or not dst or src == dst:
        return "", cur
    libs = dict(cur.get("libraries") or {})
    libs, dissolved = _strip_path_from_other_folders(libs, {src, dst})
    name = (folder_name or "").strip() or _next_folder_name(libs)
    if name in libs and not folder_name:
        name = _next_folder_name(libs)
    libs[name] = [dst, src]
    act = str(cur.get("active_library") or "")
    per_ws = bool(cur.get("per_workspace", False))
    if act in dissolved:
        act = ""
        per_ws = False
    saved = save_wallpaper_libraries(libs, act, per_ws, cfg_path=cfg_path)
    return name, saved


def add_wallpaper_to_folder(
    source_path: str,
    folder_name: str,
    cfg_path: Path = WALL_CFG_PATH,
) -> Dict[str, Any]:
    """Ajoute `source_path` à la fin d'un dossier existant (le retire des autres dossiers)."""
    cur = load_wallpaper_config(cfg_path)
    src = _norm_wall_path(source_path)
    fname = (folder_name or "").strip()
    libs = dict(cur.get("libraries") or {})
    if not src or fname not in libs:
        return cur
    libs, dissolved = _strip_path_from_other_folders(libs, {src}, keep_folder=fname)
    lst = list(libs.get(fname) or [])
    if all(_norm_wall_path(p) != src for p in lst):
        lst.append(src)
    libs[fname] = lst
    act = str(cur.get("active_library") or "")
    per_ws = bool(cur.get("per_workspace", False))
    if act in dissolved:
        act = ""
        per_ws = False
    return save_wallpaper_libraries(libs, act, per_ws, cfg_path=cfg_path)


def remove_wallpaper_from_folder(
    image_path: str,
    folder_name: str,
    cfg_path: Path = WALL_CFG_PATH,
) -> Dict[str, Any]:
    """Retire une image d'un dossier et dissout le dossier s'il reste moins de 2 images."""
    cur = load_wallpaper_config(cfg_path)
    target = _norm_wall_path(image_path)
    fname = (folder_name or "").strip()
    libs = dict(cur.get("libraries") or {})
    if not target or fname not in libs:
        return cur
    kept = [p for p in (libs.get(fname) or []) if _norm_wall_path(p) != target]
    act = str(cur.get("active_library") or "")
    per_ws = bool(cur.get("per_workspace", False))
    if len(kept) < 2:
        libs.pop(fname, None)
        if act == fname:
            act = ""
            per_ws = False
    else:
        libs[fname] = kept
    return save_wallpaper_libraries(libs, act, per_ws, cfg_path=cfg_path)


def reorder_folder_wallpaper(
    folder_name: str,
    index: int,
    delta: int,
    cfg_path: Path = WALL_CFG_PATH,
) -> Dict[str, Any]:
    """Déplace une image dans l'ordre du dossier (`delta = -1` ou `+1`)."""
    cur = load_wallpaper_config(cfg_path)
    fname = (folder_name or "").strip()
    libs = dict(cur.get("libraries") or {})
    if fname not in libs:
        return cur
    lst = list(libs[fname])
    j = index + delta
    if 0 <= index < len(lst) and 0 <= j < len(lst):
        lst[index], lst[j] = lst[j], lst[index]
        libs[fname] = lst
        return save_wallpaper_libraries(
            libs,
            str(cur.get("active_library") or ""),
            bool(cur.get("per_workspace", False)),
            cfg_path=cfg_path,
        )
    return cur


def rename_wallpaper_folder(
    old_name: str,
    new_name: str,
    cfg_path: Path = WALL_CFG_PATH,
) -> Tuple[str, Dict[str, Any]]:
    """Renomme un dossier en conservant l'ordre des dossiers et des images."""
    cur = load_wallpaper_config(cfg_path)
    old_n = (old_name or "").strip()
    new_n = (new_name or "").strip()
    libs = dict(cur.get("libraries") or {})
    if not old_n or old_n not in libs or not new_n:
        return old_n, cur
    if new_n == old_n or new_n in libs:
        return old_n, cur
    renamed: Dict[str, List[str]] = {}
    for k, v in libs.items():
        renamed[new_n if k == old_n else k] = list(v)
    act = str(cur.get("active_library") or "")
    if act == old_n:
        act = new_n
    saved = save_wallpaper_libraries(
        renamed,
        act,
        bool(cur.get("per_workspace", False)),
        cfg_path=cfg_path,
    )
    return new_n, saved


def dissolve_wallpaper_folder(
    folder_name: str,
    cfg_path: Path = WALL_CFG_PATH,
) -> Dict[str, Any]:
    """Dégroupe un dossier sans supprimer les fichiers images du disque."""
    cur = load_wallpaper_config(cfg_path)
    fname = (folder_name or "").strip()
    libs = dict(cur.get("libraries") or {})
    if fname not in libs:
        return cur
    libs.pop(fname, None)
    act = str(cur.get("active_library") or "")
    per_ws = bool(cur.get("per_workspace", False))
    if act == fname:
        act = ""
        per_ws = False
    return save_wallpaper_libraries(libs, act, per_ws, cfg_path=cfg_path)


def detect_active_workspace() -> int:
    """Détecte l'ID du bureau actif via le socket UNIX Hyprland (repli 1 ; 1 en DRY_RUN)."""
    if os.environ.get("PROJECT_K_DRY_RUN") == "1":
        return 1
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "").strip()
    if sig:
        xdg = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}").strip()
        for base in (Path(xdg) / "hypr" / sig, Path("/tmp/hypr") / sig):
            spath = base / ".socket.sock"
            if spath.exists():
                try:
                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                        s.settimeout(0.15)
                        s.connect(str(spath))
                        s.sendall(b"j/activeworkspace")
                        chunks: List[bytes] = []
                        while True:
                            part = s.recv(4096)
                            if not part:
                                break
                            chunks.append(part)
                    data = json.loads(b"".join(chunks).decode("utf-8", errors="ignore") or "{}")
                    ws_id = int(data.get("id") or 1)
                    if ws_id > 0:
                        return ws_id
                except Exception:
                    pass
    return 1


def activate_wallpaper_folder(
    folder_name: str,
    ws_id: int = 1,
    cfg_path: Path = WALL_CFG_PATH,
    dry_run: bool = False,
    transition: str = "",
    duration_ms: int = 0,
) -> Optional[str]:
    """Active un dossier comme fond d'écran multi-bureaux (B1, B2… puis répétition)."""
    cur = load_wallpaper_config(cfg_path)
    fname = (folder_name or "").strip()
    libs = dict(cur.get("libraries") or {})
    if fname not in libs or not libs[fname]:
        return None
    save_wallpaper_libraries(libs, fname, True, cfg_path=cfg_path)
    return apply_workspace_wallpaper(
        ws_id,
        cfg_path=cfg_path,
        dry_run=dry_run,
        force=True,
        transition=transition,
        duration_ms=duration_ms,
    )


def fit_wallpaper_for_monitor(src: Path, width: Optional[int] = None, height: Optional[int] = None) -> Path:
    """Pré-met à l'échelle une image à la résolution exacte de l'écran (remplissage + recadrage centré, filtre HYPER).

    Évite le sous-échantillonnage grossier de swaybg (aliasing sur les traits fins). Résultat mis en cache
    dans `~/.cache/project_k/wall_fit/`. Repli : renvoie `src` si impossible ou en mode DRY_RUN.
    """
    try:
        src = Path(os.path.expanduser(str(src)))
        if os.environ.get("PROJECT_K_DRY_RUN") == "1" or not src.is_file() or src.suffix.lower() in VIDEO_EXTS:
            return src
        tw, th = (int(width), int(height)) if (width and height) else detect_monitor_resolution()
        st = src.stat()
        key = hashlib.sha1(f"{src.resolve()}|{st.st_mtime_ns}|{st.st_size}|{tw}x{th}".encode("utf-8")).hexdigest()[:20]
        out_dir = Path.home() / ".cache" / "project_k" / "wall_fit"
        out = out_dir / f"{key}_{tw}x{th}.png"
        if out.is_file() and out.stat().st_size > 0:
            return out
        import gi

        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import GdkPixbuf

        pb = GdkPixbuf.Pixbuf.new_from_file(str(src))
        sw, sh = pb.get_width(), pb.get_height()
        if (sw, sh) == (tw, th):
            return src
        scale = max(tw / sw, th / sh)
        nw, nh = max(tw, int(round(sw * scale))), max(th, int(round(sh * scale)))
        scaled = pb.scale_simple(nw, nh, GdkPixbuf.InterpType.HYPER)
        x0, y0 = (nw - tw) // 2, (nh - th) // 2
        cropped = scaled.new_subpixbuf(x0, y0, tw, th)
        out_dir.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(".tmp.png")
        cropped.savev(str(tmp), "png", [], [])
        tmp.replace(out)
        # Purge simple : garder au plus 24 fonds ajustés récents
        files = sorted(out_dir.glob("*.png"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in files[24:]:
            old.unlink(missing_ok=True)
        del cropped, scaled, pb
        try:
            from app.pk_mem import trim_process_memory

            trim_process_memory()
        except Exception:
            pass
        return out
    except Exception:
        return Path(os.path.expanduser(str(src)))


def pick_workspace_wallpaper(ws_id: int, cfg: Optional[Dict[str, Any]] = None) -> Optional[Path]:
    """Sélectionne le fond associé au bureau `ws_id` dans la bibliothèque active."""
    data = cfg if cfg is not None else load_wallpaper_config()
    if not data.get("per_workspace"):
        return None
    act = str(data.get("active_library") or "").strip()
    libs = data.get("libraries") if isinstance(data.get("libraries"), dict) else {}
    raw_list = libs.get(act) if act else None
    if not isinstance(raw_list, list) or not raw_list:
        return None
    expanded = [Path(os.path.expanduser(str(p))) for p in raw_list if str(p).strip()]
    if os.environ.get("PROJECT_K_DRY_RUN") == "1":
        valid = expanded
    else:
        valid = [p for p in expanded if p.is_file()]
        if not valid:
            valid = expanded
    if not valid:
        return None
    return valid[(max(1, int(ws_id)) - 1) % len(valid)]


def _wall_cache_dir() -> Path:
    env_c = os.environ.get("PROJECT_K_CACHE_DIR", "").strip()
    if env_c:
        return Path(os.path.expanduser(env_c))
    return Path.home() / ".cache" / "project_k"


def _desired_ws_file() -> Path:
    return _wall_cache_dir() / "desired_ws_wall"


def _is_ws_request_stale(ws_id: int, force: bool = False) -> bool:
    """Retourne True si un autre bureau plus récent a été demandé entre-temps."""
    if force:
        return False
    dp = _desired_ws_file()
    try:
        if dp.is_file():
            raw = dp.read_text(encoding="utf-8").strip()
            if raw.isdigit() and int(raw) != int(ws_id):
                return True
    except OSError:
        pass
    return False


def _walld_bin() -> Path:
    return Path(__file__).resolve().parents[2] / "native" / "bin" / "pk-walld"


def _walld_sock_path() -> Path:
    env_p = os.environ.get("PROJECT_K_WALL_SOCK_PATH", "").strip()
    if env_p:
        return Path(os.path.expanduser(env_p))
    xdg = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    base = Path(xdg) if xdg else Path(f"/tmp/project_k_{os.getuid()}")
    return base / "project_k" / "wall.sock"


VALID_TRANSITIONS = ("none", "fade", "outer", "grow", "wipe")


def _send_walld_set(
    image_path: Path,
    sock_path: Optional[Path] = None,
    timeout: float = 0.25,
    transition: str = "",
    duration_ms: int = 0,
) -> bool:
    import socket as _socket

    sp = sock_path or _walld_sock_path()
    if not sp.exists():
        return False
    fx = (transition or "").strip().lower()
    if fx in VALID_TRANSITIONS:
        dur = max(0, min(3000, int(duration_ms or (0 if fx == "none" else 450))))
        cmds = [f"SET_FX {fx} {dur} {image_path}\n", f"SET {image_path}\n"]
    else:
        cmds = [f"SET {image_path}\n"]
    for payload in cmds:
        try:
            with _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM) as s:
                s.settimeout(timeout)
                s.connect(str(sp))
                s.sendall(payload.encode("utf-8"))
                rep = s.recv(64).decode("utf-8", errors="ignore").strip().upper()
            if rep == "OK":
                return True
        except OSError:
            return False
    return False


def _send_walld_hide(sock_path: Optional[Path] = None, timeout: float = 0.25) -> bool:
    import socket as _socket

    sp = sock_path or _walld_sock_path()
    if not sp.exists():
        return False
    try:
        with _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(str(sp))
            s.sendall(b"HIDE\n")
            rep = s.recv(64).decode("utf-8", errors="ignore").strip().upper()
        return rep == "OK"
    except OSError:
        return False


def _ensure_walld_and_set(
    image_path: Path,
    detach_kw: Dict[str, Any],
    transition: str = "",
    duration_ms: int = 0,
) -> bool:
    """Envoie `SET_FX`/`SET` au démon persistant `pk-walld` (0-flicker, cache RAM) ou le lance si compilé."""
    import time as _time

    if _send_walld_set(image_path, transition=transition, duration_ms=duration_ms):
        return True
    wbin = _walld_bin()
    if not wbin.is_file() or not os.access(wbin, os.X_OK):
        return False
    try:
        subprocess.Popen([str(wbin), str(image_path)], **detach_kw)
    except OSError:
        return False
    sp = _walld_sock_path()
    deadline = _time.monotonic() + 0.8
    while _time.monotonic() < deadline:
        if sp.exists() and _send_walld_set(image_path, transition=transition, duration_ms=duration_ms):
            return True
        _time.sleep(0.03)
    return sp.exists()


def _wait_swaybg_mapped(new_pid: int, timeout: float = 0.8) -> bool:
    """Attend que la surface Wayland du nouveau `swaybg` soit mappée dans Hyprland (`j/layers`)."""
    import socket as _socket
    import time as _time

    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "").strip()
    xdg = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}").strip()
    sock = Path(xdg) / "hypr" / sig / ".socket.sock" if sig else None
    if sock is None or not sock.exists():
        _time.sleep(0.18)
        return True

    deadline = _time.monotonic() + max(0.05, float(timeout))
    while _time.monotonic() < deadline:
        try:
            with _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM) as s:
                s.settimeout(0.12)
                s.connect(str(sock))
                s.sendall(b"j/layers")
                chunks: List[bytes] = []
                while True:
                    part = s.recv(4096)
                    if not part:
                        break
                    chunks.append(part)
            data = json.loads(b"".join(chunks).decode("utf-8", errors="ignore") or "{}")
            if isinstance(data, dict):
                for mon in data.values():
                    levels = mon.get("levels", {}) if isinstance(mon, dict) else {}
                    if not isinstance(levels, dict):
                        continue
                    for entries in levels.values():
                        if not isinstance(entries, list):
                            continue
                        for entry in entries:
                            if isinstance(entry, dict) and int(entry.get("pid") or -1) == int(new_pid):
                                return True
        except Exception:
            break
        _time.sleep(0.025)
    return False


def apply_workspace_wallpaper(
    ws_id: int,
    cfg_path: Path = WALL_CFG_PATH,
    dry_run: bool = False,
    force: bool = False,
    transition: str = "",
    duration_ms: int = 0,
) -> Optional[str]:
    """Bascule vers le fond du bureau `ws_id` sans flash ni scintillement (verrou flock + contrôle d'obsolescence + j/layers)."""
    cfg = load_wallpaper_config(cfg_path)
    target = pick_workspace_wallpaper(ws_id, cfg)
    if target is None:
        return None
    target_str = str(target)
    if dry_run or os.environ.get("PROJECT_K_DRY_RUN") == "1":
        return target_str
    if not target.is_file():
        return None

    import fcntl as _fcntl
    import time as _time

    cache_dir = _wall_cache_dir()
    cache_dir.mkdir(parents=True, exist_ok=True)
    lock_file = cache_dir / "ws_wall.lock"
    last_file = cache_dir / "last_ws_wall"
    pid_file = cache_dir / "swaybg.pid"

    with open(lock_file, "a+", encoding="utf-8") as lf:
        _fcntl.flock(lf.fileno(), _fcntl.LOCK_EX)
        if _is_ws_request_stale(ws_id, force=force):
            return None
        if not force:
            try:
                if last_file.is_file() and last_file.read_text(encoding="utf-8").strip() == target_str:
                    return target_str
            except OSError:
                pass

        detach_kw = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "start_new_session": True,
        }
        fitted = fit_wallpaper_for_monitor(target)
        if _is_ws_request_stale(ws_id, force=force):
            return None

        used_walld = _ensure_walld_and_set(fitted, detach_kw, transition=transition, duration_ms=duration_ms)
        if used_walld:
            subprocess.run(["pkill", "-x", "swaybg"], capture_output=True)
            if force:
                subprocess.run(["pkill", "-x", "mpvpaper"], capture_output=True)
                subprocess.run(["pkill", "-f", "pk-wall.py --animated"], capture_output=True)
                subprocess.run(["pkill", "-f", "pk-wall.py --video"], capture_output=True)
                subprocess.run(["pkill", "-x", "pk-wall"], capture_output=True)
        elif shutil.which("swaybg"):
            old_pids: List[str] = []
            try:
                if pid_file.is_file():
                    prev = pid_file.read_text(encoding="utf-8").strip()
                    if prev.isdigit():
                        old_pids.append(prev)
            except OSError:
                pass
            try:
                pg = subprocess.run(["pgrep", "-x", "swaybg"], capture_output=True, text=True, timeout=0.5)
                if pg.returncode == 0:
                    for p in pg.stdout.splitlines():
                        ps = p.strip()
                        if ps.isdigit() and ps not in old_pids:
                            old_pids.append(ps)
            except Exception:
                pass

            proc = subprocess.Popen(["swaybg", "-i", str(fitted), "-m", "fill"], **detach_kw)
            new_pid = int(proc.pid)
            _wait_swaybg_mapped(new_pid, timeout=0.8)
            _time.sleep(0.03)
            for pid in old_pids:
                if pid.isdigit() and int(pid) != new_pid:
                    subprocess.run(["kill", pid], capture_output=True)
            try:
                tmp_pid = cache_dir / "swaybg.pid.tmp"
                tmp_pid.write_text(str(new_pid), encoding="utf-8")
                os.replace(tmp_pid, pid_file)
            except OSError:
                pass
            if force:
                subprocess.run(["pkill", "-x", "mpvpaper"], capture_output=True)
                subprocess.run(["pkill", "-f", "pk-wall.py --animated"], capture_output=True)
                subprocess.run(["pkill", "-f", "pk-wall.py --video"], capture_output=True)
                subprocess.run(["pkill", "-x", "pk-wall"], capture_output=True)

        try:
            tmp_last = cache_dir / "last_ws_wall.tmp"
            tmp_last.write_text(target_str, encoding="utf-8")
            os.replace(tmp_last, last_file)
        except OSError:
            pass

    save_wallpaper_config(mode="image", image_path=target_str, cfg_path=cfg_path)
    if cfg.get("auto_adapt", True):
        try:
            acc_hex = extract_dominant_accent(target)
            cur_acc = str(ThemeEngine(dry_run=True).get_active_theme()["colors"].get("accent", ""))
            if acc_hex.lower() != cur_acc.lower():
                ThemeEngine(dry_run=False).set_accent_color(acc_hex, reload=False)
        except Exception:
            pass
    return target_str


def render_wallpaper(out_path: Path, mode: str = "wireframe", width: int = 1920, height: int = 1080) -> Path:
    te = ThemeEngine(dry_run=True)
    theme = te.get_active_theme()
    c = theme["colors"]
    br, bg_c, bb = c.get("bg_rgb", [5, 7, 10])
    ar, ag, ab = _hex_to_rgb(c.get("accent", "#38bdf8"))
    sr, sg, sb = _hex_to_rgb(c.get("accent_secondary", "#ff4b2b"), (255, 75, 43))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, height)
    cr = cairo.Context(surf)

    if mode == "black":
        cr.set_source_rgb(0.0, 0.0, 0.0)
        cr.paint()
    else:
        w, h = float(width), float(height)
        cx, horizon_y = w * 0.5, h * 0.72

        # 1. Ciel obsidienne cosmique + lueur d'horizon atmosphérique (grandeur & espace négatif)
        sky = cairo.LinearGradient(0.0, 0.0, 0.0, h)
        sky.add_color_stop_rgb(0.0, max(2, br // 3) / 255.0, max(3, bg_c // 3) / 255.0, max(5, bb // 3) / 255.0)
        sky.add_color_stop_rgb(0.68, br / 255.0, bg_c / 255.0, bb / 255.0)
        sky.add_color_stop_rgb(0.75, min(255, br + ar // 11) / 255.0, min(255, bg_c + ag // 11) / 255.0, min(255, bb + ab // 11) / 255.0)
        sky.add_color_stop_rgb(1.0, max(2, br // 2) / 255.0, max(2, bg_c // 2) / 255.0, max(4, bb // 2) / 255.0)
        cr.set_source(sky)
        cr.paint()

        # 2. Champ stellaire minimaliste haute résolution
        rng = random.Random(42)
        for _ in range(110):
            sx = rng.random() * w
            sy = rng.random() * (horizon_y * 0.92)
            sal = 0.08 + rng.random() * 0.35
            srad = 0.65 if rng.random() > 0.14 else 1.25
            cr.set_source_rgba(ar / 255.0, ag / 255.0, ab / 255.0, sal)
            cr.arc(sx, sy, srad, 0.0, math.tau)
            cr.fill()

        # 3. Méga-anneau orbital céleste + graduations télémétriques
        px_orb, py_orb, r_orb = w * 0.72, h * 0.24, min(w, h) * 0.42
        halo = cairo.RadialGradient(px_orb, py_orb, r_orb * 0.2, px_orb, py_orb, r_orb * 1.4)
        halo.add_color_stop_rgba(0.0, ar / 255.0, ag / 255.0, ab / 255.0, 0.075 if mode == "cosmic" else 0.045)
        halo.add_color_stop_rgba(1.0, 0.0, 0.0, 0.0, 0.0)
        cr.set_source(halo)
        cr.paint()

        cr.set_line_width(1.0)
        cr.set_source_rgba(ar / 255.0, ag / 255.0, ab / 255.0, 0.14)
        cr.arc(px_orb, py_orb, r_orb, math.pi * 0.78, math.pi * 1.88)
        cr.stroke()
        cr.set_source_rgba(ar / 255.0, ag / 255.0, ab / 255.0, 0.08)
        cr.arc(px_orb, py_orb, r_orb * 1.07, math.pi * 0.90, math.pi * 1.72)
        cr.stroke()
        for deg in range(160, 320, 6):
            rad_a = math.radians(deg)
            tx0 = px_orb + (r_orb * 0.985) * math.cos(rad_a)
            ty0 = py_orb + (r_orb * 0.985) * math.sin(rad_a)
            tx1 = px_orb + (r_orb * (1.03 if deg % 24 == 0 else 1.015)) * math.cos(rad_a)
            ty1 = py_orb + (r_orb * (1.03 if deg % 24 == 0 else 1.015)) * math.sin(rad_a)
            cr.set_source_rgba(ar / 255.0, ag / 255.0, ab / 255.0, 0.22 if deg % 24 == 0 else 0.10)
            cr.move_to(tx0, ty0)
            cr.line_to(tx1, ty1)
            cr.stroke()

        # 4. Citadelle monolithique lointaine sur la ligne d'horizon (effet d'échelle & grandeur)
        cit_x = w * 0.30
        cr.set_source_rgba(max(2, br - 2) / 255.0, max(3, bg_c - 2) / 255.0, max(4, bb - 2) / 255.0, 0.92)
        poly = [
            (0.0, horizon_y),
            (cit_x - w * 0.14, horizon_y - h * 0.02),
            (cit_x - w * 0.11, horizon_y - h * 0.09),
            (cit_x - w * 0.075, horizon_y - h * 0.09),
            (cit_x - w * 0.055, horizon_y - h * 0.21),
            (cit_x - w * 0.035, horizon_y - h * 0.37),
            (cit_x - w * 0.022, horizon_y - h * 0.43),
            (cit_x - w * 0.014, horizon_y - h * 0.33),
            (cit_x + w * 0.010, horizon_y - h * 0.28),
            (cit_x + w * 0.026, horizon_y - h * 0.36),
            (cit_x + w * 0.040, horizon_y - h * 0.24),
            (cit_x + w * 0.068, horizon_y - h * 0.12),
            (cit_x + w * 0.11, horizon_y - h * 0.03),
            (w * 0.80, horizon_y - h * 0.015),
            (w * 0.83, horizon_y - h * 0.07),
            (w * 0.85, horizon_y - h * 0.02),
            (w, horizon_y),
            (w, h),
            (0.0, h),
        ]
        cr.move_to(*poly[0])
        for px, py in poly[1:]:
            cr.line_to(px, py)
        cr.close_path()
        cr.fill()

        # Ligne d'horizon & contours vectoriels du monolithe
        cr.set_source_rgba(ar / 255.0, ag / 255.0, ab / 255.0, 0.20)
        cr.set_line_width(1.0)
        cr.move_to(0.0, horizon_y)
        cr.line_to(w, horizon_y)
        cr.stroke()

        # Balise vermillon infinitésimale au sommet du monolithe + réticule d'échelle
        bx, by = cit_x - w * 0.022, horizon_y - h * 0.43
        cr.set_source_rgba(sr / 255.0, sg / 255.0, sb / 255.0, 0.78)
        cr.arc(bx, by - 4.0, 2.2, 0.0, math.tau)
        cr.fill()
        cr.set_source_rgba(sr / 255.0, sg / 255.0, sb / 255.0, 0.22)
        cr.arc(bx, by - 4.0, 10.0, 0.0, math.tau)
        cr.stroke()

        # 5. Grille perspective fuyante du sol (profondeur spatiale sans bruit)
        cr.set_source_rgba(ar / 255.0, ag / 255.0, ab / 255.0, 0.045)
        for ray in range(-8, 9):
            x_bot = cx + ray * (w * 0.14)
            cr.move_to(cx + ray * 18.0, horizon_y)
            cr.line_to(x_bot, h)
        for step_i in range(1, 6):
            frac = (step_i / 5.0) ** 1.85
            gy = horizon_y + frac * (h - horizon_y)
            cr.move_to(0.0, gy)
            cr.line_to(w, gy)
        cr.stroke()

        # 6. Télémétrie minimale aux coins (hommage Vector Steering / HYPE, marges adaptées à tout ratio dont 16:10 + évite pk-avatar)
        pad_x = max(44.0, w * 0.032)
        pad_y = max(28.0, h * 0.032)
        pad_right = max(110.0, w * 0.075)
        font_sz = max(9.0, min(11.0, w / 165.0))
        cr.select_font_face("JetBrains Mono", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
        cr.set_font_size(font_sz)
        cr.set_source_rgba(ar / 255.0, ag / 255.0, ab / 255.0, 0.28)
        cr.move_to(pad_x, h - pad_y)
        cr.show_text("SEC-04 // ORBITAL HORIZON   ·   SCALE 1:10^5")

        brand = "◈  PROJECT_K // OS"
        ext = cr.text_extents(brand)
        cr.set_source_rgba(ar / 255.0, ag / 255.0, ab / 255.0, 0.26)
        cr.move_to(max(pad_x, w - ext.width - pad_right), h - pad_y)
        cr.show_text(brand)

    surf.write_to_png(str(out_path))
    del cr, surf
    try:
        from app.pk_mem import trim_process_memory

        trim_process_memory()
    except Exception:
        pass
    return out_path


def run_animated_wallpaper(style: str = "constellation") -> int:
    from ctypes import CDLL

    for _ls_lib in ("libgtk-layer-shell.so", "libgtk-layer-shell.so.0"):
        try:
            CDLL(_ls_lib)
            break
        except OSError:
            pass

    import gi

    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    from gi.repository import Gdk, GLib, Gtk

    try:
        gi.require_version("GtkLayerShell", "0.1")
        from gi.repository import GtkLayerShell  # type: ignore
    except (ValueError, ImportError):
        GtkLayerShell = None

    te = ThemeEngine(dry_run=True)
    tc = te.get_active_theme()["colors"]
    ar, ag, ab = _hex_to_rgb(tc.get("accent", "#38bdf8"))
    sr, sg, sb = _hex_to_rgb(tc.get("accent_secondary", "#ff4b2b"), (255, 75, 43))

    win = Gtk.Window(title="PROJECT_K // WALLPAPER")
    win.set_decorated(False)
    win.set_accept_focus(False)
    win.set_skip_taskbar_hint(True)
    win.set_skip_pager_hint(True)
    if GtkLayerShell is not None:
        GtkLayerShell.init_for_window(win)
        GtkLayerShell.set_layer(win, GtkLayerShell.Layer.BACKGROUND)
        for edge in (GtkLayerShell.Edge.TOP, GtkLayerShell.Edge.BOTTOM, GtkLayerShell.Edge.LEFT, GtkLayerShell.Edge.RIGHT):
            GtkLayerShell.set_anchor(win, edge, True)
        GtkLayerShell.set_exclusive_zone(win, -1)
    else:
        win.fullscreen()

    rng = random.Random(42)
    nodes: List[List[float]] = [
        [rng.random(), rng.random(), (rng.random() - 0.5) * 0.0025, (rng.random() - 0.5) * 0.0025]
        for _ in range(28)
    ]
    phase = {"t": 0.0}

    canvas = Gtk.DrawingArea()
    win.add(canvas)

    def on_draw(widget: Gtk.Widget, cr: cairo.Context) -> bool:
        w = max(1.0, float(widget.get_allocated_width()))
        h = max(1.0, float(widget.get_allocated_height()))
        t = phase["t"]
        cr.set_source_rgb(0.015, 0.02, 0.03)
        cr.paint()

        if style == "orbital":
            cx, cy = w * 0.5, h * 0.52
            for oi, (rx_f, ry_f, spd, col) in enumerate((
                (0.18, 0.09, 0.25, (ar, ag, ab)),
                (0.28, 0.14, -0.17, (ar, ag, ab)),
                (0.39, 0.19, 0.11, (sr, sg, sb)),
            )):
                rx, ry = w * rx_f, h * ry_f
                cr.save()
                cr.translate(cx, cy)
                cr.scale(1.0, ry / max(1.0, rx))
                cr.set_source_rgba(col[0] / 255.0, col[1] / 255.0, col[2] / 255.0, 0.18)
                cr.set_line_width(1.0)
                cr.arc(0.0, 0.0, rx, 0.0, math.tau)
                cr.stroke()
                cr.restore()
                for k in range(3 + oi):
                    ang = t * spd + k * (math.tau / (3 + oi))
                    px, py = cx + math.cos(ang) * rx, cy + math.sin(ang) * ry
                    cr.set_source_rgba(col[0] / 255.0, col[1] / 255.0, col[2] / 255.0, 0.72)
                    cr.arc(px, py, 3.0, 0.0, math.tau)
                    cr.fill()
                    cr.set_source_rgba(col[0] / 255.0, col[1] / 255.0, col[2] / 255.0, 0.16)
                    cr.move_to(cx, cy)
                    cr.line_to(px, py)
                    cr.stroke()
            cr.set_source_rgba(ar / 255.0, ag / 255.0, ab / 255.0, 0.45)
            cr.arc(cx, cy, 8.0 + math.sin(t * 1.4) * 2.0, 0.0, math.tau)
            cr.stroke()
            return False

        if style == "hype":
            horizon = h * 0.56
            cx = w * 0.5
            # Grille perspective vectorielle animée façon HYPE
            cr.set_line_width(1.0)
            cr.set_source_rgba(ar / 255.0, ag / 255.0, ab / 255.0, 0.18)
            for i in range(-10, 11):
                cr.move_to(cx + i * 24.0, horizon)
                cr.line_to(cx + i * 190.0, h)
            cr.stroke()
            for row in range(12):
                prog = ((row / 12.0) + (t * 0.09) % (1.0 / 12.0))
                ry = horizon + (prog * prog) * (h - horizon)
                cr.set_source_rgba(ar / 255.0, ag / 255.0, ab / 255.0, 0.08 + 0.25 * prog)
                cr.move_to(0.0, ry)
                cr.line_to(w, ry)
                cr.stroke()
            # Scan radar discret + balises vermillon
            ang = t * 0.35
            cr.set_source_rgba(sr / 255.0, sg / 255.0, sb / 255.0, 0.30)
            cr.arc(cx, horizon * 0.55, min(w, h) * 0.18, ang, ang + 0.45)
            cr.stroke()
            cr.set_source_rgba(ar / 255.0, ag / 255.0, ab / 255.0, 0.18)
            cr.move_to(0.0, horizon)
            cr.line_to(w, horizon)
            cr.stroke()
            return False

        # Connexions wireframe entre nœuds proches (constellation)
        cr.set_line_width(1.0)
        for i in range(len(nodes)):
            x1, y1 = nodes[i][0] * w, nodes[i][1] * h
            cr.set_source_rgba(ar / 255.0, ag / 255.0, ab / 255.0, 0.36)
            cr.arc(x1, y1, 1.9, 0, math.tau)
            cr.fill()
            for j in range(i + 1, len(nodes)):
                x2, y2 = nodes[j][0] * w, nodes[j][1] * h
                d = math.hypot(x2 - x1, y2 - y1)
                if d < 180.0:
                    alpha = (1.0 - d / 180.0) * 0.18
                    cr.set_source_rgba(ar / 255.0, ag / 255.0, ab / 255.0, alpha)
                    cr.move_to(x1, y1)
                    cr.line_to(x2, y2)
                    cr.stroke()
        return False

    def tick() -> bool:
        phase["t"] += 0.066
        for n in nodes:
            n[0] = (n[0] + n[2]) % 1.0
            n[1] = (n[1] + n[3]) % 1.0
        canvas.queue_draw()
        return True

    canvas.connect("draw", on_draw)
    GLib.timeout_add(66, tick)
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    Gtk.main()
    return 0


def run_video_wallpaper(video_path: str) -> int:
    """Lit une vidéo / GIF animé en boucle muette derrière les fenêtres (GStreamer + GtkLayerShell)."""
    vp = Path(os.path.expanduser(video_path)).resolve()
    if not vp.is_file():
        return run_animated_wallpaper("orbital")
    try:
        from ctypes import CDLL
        for _ls_lib in ("libgtk-layer-shell.so", "libgtk-layer-shell.so.0"):
            try:
                CDLL(_ls_lib)
                break
            except OSError:
                pass
        import gi
        gi.require_version("Gtk", "3.0")
        gi.require_version("Gst", "1.0")
        from gi.repository import Gst, Gtk
        try:
            gi.require_version("GtkLayerShell", "0.1")
            from gi.repository import GtkLayerShell  # type: ignore
        except (ValueError, ImportError):
            GtkLayerShell = None

        Gst.init(None)
        win = Gtk.Window(title="PROJECT_K // WALLPAPER")
        win.set_decorated(False)
        win.set_accept_focus(False)
        win.set_skip_taskbar_hint(True)
        win.set_skip_pager_hint(True)
        if GtkLayerShell is not None:
            GtkLayerShell.init_for_window(win)
            GtkLayerShell.set_layer(win, GtkLayerShell.Layer.BACKGROUND)
            for edge in (GtkLayerShell.Edge.TOP, GtkLayerShell.Edge.BOTTOM, GtkLayerShell.Edge.LEFT, GtkLayerShell.Edge.RIGHT):
                GtkLayerShell.set_anchor(win, edge, True)
            GtkLayerShell.set_exclusive_zone(win, -1)
        else:
            win.fullscreen()

        playbin = Gst.ElementFactory.make("playbin", "pk-wall-vid")
        gtksink = Gst.ElementFactory.make("gtksink", "pk-wall-sink")
        if playbin is None or gtksink is None:
            return run_animated_wallpaper("orbital")
        playbin.set_property("uri", vp.as_uri())
        playbin.set_property("volume", 0.0)
        playbin.set_property("mute", True)
        playbin.set_property("video-sink", gtksink)
        vid_widget = gtksink.get_property("widget")
        win.add(vid_widget)

        bus = playbin.get_bus()
        bus.add_signal_watch()

        def _on_bus(_bus: Any, msg: Any) -> None:
            if msg.type == Gst.MessageType.EOS:
                playbin.seek_simple(Gst.Format.TIME, Gst.SeekFlags.FLUSH | Gst.SeekFlags.KEY_UNIT, 0)
            elif msg.type == Gst.MessageType.ERROR:
                Gtk.main_quit()

        bus.connect("message", _on_bus)
        win.connect("destroy", lambda *_: (playbin.set_state(Gst.State.NULL), Gtk.main_quit()))
        playbin.set_state(Gst.State.PLAYING)
        win.show_all()
        Gtk.main()
        return 0
    except Exception:
        return run_animated_wallpaper("orbital")


def apply_wallpaper(
    mode: Optional[str] = None,
    image_path: Optional[str] = None,
    width: Optional[int] = None,
    height: Optional[int] = None,
    transition: str = "",
    duration_ms: int = 0,
) -> None:
    cfg = load_wallpaper_config()
    if mode is None and image_path is None and cfg.get("per_workspace") and pick_workspace_wallpaper(1, cfg) is not None:
        apply_workspace_wallpaper(1, force=True, transition=transition, duration_ms=duration_ms)
        return
    try:
        (Path.home() / ".cache" / "project_k" / "last_ws_wall").unlink(missing_ok=True)
    except OSError:
        pass
    m = mode or cfg["mode"]
    p = image_path if image_path is not None else cfg["path"]

    # Nettoyer anciens processus fond d'écran
    subprocess.run(["pkill", "-x", "swaybg"], capture_output=True)
    subprocess.run(["pkill", "-x", "mpvpaper"], capture_output=True)
    subprocess.run(["pkill", "-f", "pk-wall.py --animated"], capture_output=True)
    subprocess.run(["pkill", "-f", "pk-wall.py --video"], capture_output=True)
    subprocess.run(["pkill", "-x", "pk-wall"], capture_output=True)

    detach_kw = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "start_new_session": True,
    }
    if m in ("animated", "animated_orbital", "animated_hype"):
        _send_walld_hide()
        subprocess.run(["pkill", "-x", "pk-walld"], capture_output=True)
        style = "orbital" if m == "animated_orbital" else ("hype" if m == "animated_hype" else "constellation")
        if style == "constellation":
            native_wall = Path(__file__).resolve().parents[2] / "native" / "bin" / "pk-wall"
            if native_wall.exists():
                subprocess.Popen([str(native_wall)], **detach_kw)
                return
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--animated", "--anim-style", style], **detach_kw)
        return

    if m == "video" and p:
        _send_walld_hide()
        subprocess.run(["pkill", "-x", "pk-walld"], capture_output=True)
        target_v = Path(os.path.expanduser(p))
        if target_v.is_file():
            if shutil.which("mpvpaper"):
                subprocess.Popen(["mpvpaper", "-o", "no-audio --loop-file=inf", "*", str(target_v)], **detach_kw)
            else:
                subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--video", str(target_v)], **detach_kw)
            return

    target = Path(os.path.expanduser(p)) if (m == "image" and p) else None
    if target is None or not target.exists():
        w, h = (int(width), int(height)) if (width and height) else detect_monitor_resolution()
        out = Path.home() / ".cache" / "project_k" / "wallpaper.png"
        render_wallpaper(out, mode=(m if m in ("wireframe", "cosmic") else "black"), width=w, height=h)
        target = out

    wall_applied_via_walld = False
    if m == "image" and p and target is not None and target.exists():
        fitted = fit_wallpaper_for_monitor(target, width, height)
        if _ensure_walld_and_set(fitted, detach_kw, transition=transition, duration_ms=duration_ms):
            subprocess.run(["pkill", "-x", "swaybg"], capture_output=True)
            wall_applied_via_walld = True
    elif target is not None and target.exists():
        if _ensure_walld_and_set(target, detach_kw, transition=transition, duration_ms=duration_ms):
            subprocess.run(["pkill", "-x", "swaybg"], capture_output=True)
            wall_applied_via_walld = True

    if not wall_applied_via_walld and shutil.which("swaybg"):
        sway_target = fit_wallpaper_for_monitor(target, width, height) if (m == "image" and p) else target
        subprocess.Popen(["swaybg", "-i", str(sway_target), "-m", "fill"], **detach_kw)

    if m == "image" and p and target is not None and target.exists() and cfg.get("auto_adapt", True) and os.environ.get("PROJECT_K_DRY_RUN") != "1":
        try:
            acc_hex = extract_dominant_accent(target)
            ThemeEngine(dry_run=False).set_accent_color(acc_hex, reload=True)
        except Exception:
            pass


def main() -> int:
    parser = argparse.ArgumentParser(description="Project_K — Fond d'écran minimaliste, animé & vidéo")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--apply", action="store_true", help="Applique le fond d'écran configuré")
    parser.add_argument("--animated", action="store_true", help="Lance le fond d'écran animé")
    parser.add_argument("--anim-style", choices=["constellation", "orbital", "hype"], default="constellation")
    parser.add_argument("--video", type=str, default=None, help="Chemin d'une vidéo/GIF en fond d'écran")
    parser.add_argument("--mode", choices=["black", "wireframe", "cosmic", "image", "animated", "animated_orbital", "animated_hype", "video"], default=None)
    parser.add_argument("--image", type=str, default=None)
    parser.add_argument("--workspace", type=int, default=None, help="Applique le fond associé à ce bureau")
    args = parser.parse_args()

    if args.self_test:
        out = Path.home() / ".cache" / "project_k" / "wallpaper_test.png"
        render_wallpaper(out, mode="black")
        assert out.exists() and out.stat().st_size > 500
        out.unlink(missing_ok=True)
        print("WALLPAPER SELF-TEST OK")
        return 0
    if args.workspace is not None:
        apply_workspace_wallpaper(args.workspace, dry_run=(os.environ.get("PROJECT_K_DRY_RUN") == "1"))
        return 0
    if args.video:
        return run_video_wallpaper(args.video)
    if args.animated:
        return run_animated_wallpaper(args.anim_style)
    if args.mode is not None:
        save_wallpaper_config(args.mode, args.image or "")
    if args.apply or args.mode is not None:
        apply_wallpaper(args.mode, args.image)
    return 0


if __name__ == "__main__":
    sys.exit(main())
