#!/usr/bin/env python3
"""
Project_K — Détection Matérielle Unique & Contrôle Universel F-Keys (`overlay-os/scripts/pk-hw.py`).
Détecte dynamiquement au premier lancement (sans hardcoder de modèle PC) les périphériques :
  - Touchpads / Trackpads (`ASUP...`, `ELAN...`, `Synaptics...`, etc.)
  - Contrôleur de rétroéclairage (`/sys/class/backlight/*`)
  - Modèle DMI (`/sys/class/dmi/id/*`) et backend audio (`wpctl` / `pactl`)
Cache le profil dans `~/.config/project_k/hw_profile.json` pour un coût quasi nul ensuite.
"""

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

TOUCHPAD_RE = re.compile(r"\b(touchpad|trackpad|synaptics|elan|alps|bcm5974)\b", re.IGNORECASE)


def default_profile_path() -> Path:
    env_p = os.environ.get("PROJECT_K_HW_PROFILE", "").strip()
    if env_p:
        return Path(os.path.expanduser(env_p))
    return Path.home() / ".config" / "project_k" / "hw_profile.json"


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return ""


def hypr_slug(device_name: str) -> str:
    """Convertit un nom libinput/Hyprland vers le sélecteur `device[...]` attendu par Hyprland."""
    return "-".join((device_name or "").strip().lower().split())


def detect_hardware(
    sys_input_root: Optional[Path] = None,
    dmi_root: Optional[Path] = None,
    backlight_root: Optional[Path] = None,
    hypr_mice: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Détecte dynamiquement les contrôleurs matériels sur n'importe quel PC Linux."""
    dmi_dir = dmi_root or Path("/sys/class/dmi/id")
    vendor = _read_text(dmi_dir / "sys_vendor") or "Generic PC"
    product = _read_text(dmi_dir / "product_name") or "Unknown"

    touchpads: List[str] = []
    seen_slugs: set[str] = set()

    def _add_tp(name: str) -> None:
        clean = (name or "").strip()
        if not clean:
            return
        low = clean.lower()
        if "keyboard" in low or ("mouse" in low and "touchpad" not in low and "trackpad" not in low):
            return
        if TOUCHPAD_RE.search(low):
            sl = hypr_slug(clean)
            if sl and sl not in seen_slugs:
                seen_slugs.add(sl)
                touchpads.append(clean)

    if hypr_mice is not None:
        for m in hypr_mice:
            _add_tp(m)
    elif shutil.which("hyprctl") and os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        try:
            proc = subprocess.run(["hyprctl", "devices", "-j"], capture_output=True, text=True, timeout=0.8)
            if proc.returncode == 0 and proc.stdout:
                data = json.loads(proc.stdout)
                for dev in data.get("mice", []) or []:
                    _add_tp(str(dev.get("name", "")))
        except Exception:
            pass

    inp_dir = sys_input_root or Path("/sys/class/input")
    if inp_dir.is_dir():
        for name_file in sorted(inp_dir.glob("event*/device/name")):
            _add_tp(_read_text(name_file))

    bl_dir = backlight_root or Path("/sys/class/backlight")
    backlights: List[str] = []
    if bl_dir.is_dir():
        backlights = sorted(p.name for p in bl_dir.iterdir() if not p.name.startswith("."))

    return {
        "vendor": vendor,
        "product": product,
        "touchpads": touchpads,
        "touchpad_slugs": [hypr_slug(t) for t in touchpads],
        "touchpad_enabled": True,
        "backlights": backlights,
        "audio_backend": "wpctl" if shutil.which("wpctl") else ("pactl" if shutil.which("pactl") else "none"),
    }


def _save_profile(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def init_profile(force: bool = False, profile_path: Optional[Path] = None) -> Dict[str, Any]:
    path = profile_path or default_profile_path()
    if path.exists() and not force:
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(cached, dict) and ("touchpads" in cached or "vendor" in cached):
                return cached
        except Exception:
            pass
    prof = detect_hardware()
    _save_profile(path, prof)
    return prof


def _hypr_keyword_socket(keyword_arg: str) -> bool:
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "").strip()
    xdg = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}").strip()
    if not sig:
        return False
    sock_path = Path(xdg) / "hypr" / sig / ".socket.sock"
    if not sock_path.exists():
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(0.15)
            s.connect(str(sock_path))
            s.sendall(f"/keyword {keyword_arg}".encode("utf-8"))
            s.recv(1024)
        return True
    except Exception:
        return False


def set_touchpad_enabled(
    enabled: Optional[bool],
    profile_path: Optional[Path] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    path = profile_path or default_profile_path()
    prof = init_profile(force=False, profile_path=path)
    cur = bool(prof.get("touchpad_enabled", True))
    target = (not cur) if enabled is None else bool(enabled)
    prof["touchpad_enabled"] = target
    _save_profile(path, prof)

    slugs = prof.get("touchpad_slugs") or [hypr_slug(t) for t in prof.get("touchpads", [])]
    val_str = "true" if target else "false"
    cmds_run: List[str] = []
    for slug in slugs:
        kw = f"device[{slug}]:enabled {val_str}"
        cmds_run.append(kw)
        if dry_run:
            continue
        if not _hypr_keyword_socket(kw) and shutil.which("hyprctl"):
            subprocess.run(["hyprctl", "keyword", f"device[{slug}]:enabled", val_str], capture_output=True, timeout=1.0)
    return {"enabled": target, "slugs": slugs, "commands": cmds_run}


def _hypr_sock_path() -> Optional[Path]:
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "").strip()
    if not sig:
        return None
    xdg = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}").strip()
    for base in (Path(xdg) / "hypr" / sig, Path("/tmp/hypr") / sig):
        cand = base / ".socket.sock"
        if cand.exists():
            return cand
    return None


def _hypr_query_json(cmd: bytes) -> Any:
    sp = _hypr_sock_path()
    if sp is None:
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(0.15)
            s.connect(str(sp))
            s.sendall(cmd)
            chunks: List[bytes] = []
            while True:
                part = s.recv(4096)
                if not part:
                    break
                chunks.append(part)
        return json.loads(b"".join(chunks).decode("utf-8", errors="ignore") or "null")
    except Exception:
        return None


def _hypr_dispatch_cmd(cmd: str) -> bool:
    sp = _hypr_sock_path()
    if sp is not None:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(0.15)
                s.connect(str(sp))
                s.sendall(cmd.encode("utf-8"))
                rep = s.recv(1024).decode("utf-8", errors="ignore").lower()
            if "error:" not in rep and "dispatch in lua" not in rep:
                return True
        except Exception:
            pass
    if shutil.which("hyprctl") and os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        parts = cmd.split(" ", 1)
        if parts[0] == "dispatch" and len(parts) == 2:
            rest = parts[1].strip()
            if rest.startswith("hl.dsp."):
                argv = ["hyprctl", "dispatch", rest]
            else:
                argv = ["hyprctl", "dispatch", *rest.split(" ", 1)]
            proc = subprocess.run(argv, capture_output=True, text=True, timeout=1.0)
            out_low = ((proc.stdout or "") + (proc.stderr or "")).lower()
            return proc.returncode == 0 and "error:" not in out_low and "dispatch in lua" not in out_low
    return False


def compute_snap_geometry(
    action: str,
    mon: Dict[str, Any],
    win: Dict[str, Any],
    gap: int = 8,
) -> tuple[int, int, int, int]:
    """Calcule `(x, y, w, h)` façon Ubuntu : moitiés gauche/droite, plein écran, coins 1/4."""
    mx = int(mon.get("x", 0) or 0)
    my = int(mon.get("y", 0) or 0)
    mw = max(320, int(mon.get("width", 1440) or 1440))
    mh = max(240, int(mon.get("height", 900) or 900))
    res = mon.get("reserved") if isinstance(mon.get("reserved"), (list, tuple)) else [0, 40, 0, 0]
    rl = int(res[0] if len(res) > 0 else 0)
    rt = int(res[1] if len(res) > 1 else 0)
    rr = int(res[2] if len(res) > 2 else 0)
    rb = int(res[3] if len(res) > 3 else 0)

    ux = mx + rl + gap
    uy = my + rt + gap
    uw = max(300, mw - rl - rr - gap * 2)
    uh = max(200, mh - rt - rb - gap * 2)
    half_w = max(200, (uw - gap) // 2)
    half_h = max(140, (uh - gap) // 2)

    wat = win.get("at") if isinstance(win.get("at"), (list, tuple)) else [ux, uy]
    wsz = win.get("size") if isinstance(win.get("size"), (list, tuple)) else [uw // 2, uh // 2]
    wx, wy = int(wat[0]), int(wat[1])
    ww, wh = int(wsz[0]), int(wsz[1])

    tol = 36
    is_half_w = abs(ww - half_w) <= tol + 24
    near_left = is_half_w and abs(wx - ux) <= tol
    near_right = is_half_w and abs(wx - (ux + half_w + gap)) <= tol
    is_max = (ww >= uw - tol) and (wh >= uh - tol)

    if action == "snap-left":
        return (ux, uy, half_w, uh)
    if action == "snap-right":
        return (ux + half_w + gap, uy, half_w, uh)
    if action == "snap-up":
        # Toujours maximiser sous la barre, même depuis une moitié gauche/droite (façon Ubuntu GNOME).
        return (ux, uy, uw, uh)
    if action == "snap-down":
        if is_max or near_left or near_right:
            rw = min(1040, max(420, uw - 40))
            rh = min(660, max(320, uh - 40))
            return (ux + (uw - rw) // 2, uy + (uh - rh) // 2, rw, rh)
        rw = min(960, max(420, uw - 60))
        rh = min(600, max(320, uh - 60))
        return (ux + (uw - rw) // 2, uy + (uh - rh) // 2, rw, rh)
    return (wx, wy, ww, wh)


_SNAP_LABELS = {
    "snap-left": "MOITIÉ GAUCHE",
    "snap-right": "MOITIÉ DROITE",
    "snap-up": "PLEIN ÉCRAN",
    "snap-down": "FENÊTRE CENTRÉE",
}


def _fx_sock_path() -> Path:
    env_p = os.environ.get("PROJECT_K_FX_SOCK_PATH", "").strip()
    if env_p:
        return Path(os.path.expanduser(env_p))
    xdg = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    base = Path(xdg) if xdg else Path(f"/tmp/project_k_{os.getuid()}")
    return base / "project_k" / "fx.sock"


def _send_fx_line(line: str) -> bool:
    sock_p = _fx_sock_path()
    if not sock_p.exists():
        return False
    payload = (line.rstrip("\r\n") + "\n").encode("utf-8")
    sock: Optional[socket.socket] = None
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(0.06)
        sock.connect(str(sock_p))
        sock.sendall(payload)
        return True
    except OSError:
        return False
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


def _notify_fx_hud(x: int, y: int, w: int, h: int, label: str = "") -> bool:
    """Envoie la géométrie cible à `pk-fx` pour afficher le HUD dimensionnel centré (0 Mo de RAM en plus)."""
    clean_lbl = " ".join((label or "").replace("\r", " ").replace("\n", " ").split())
    return _send_fx_line(f"HUD {int(x)} {int(y)} {int(w)} {int(h)} {clean_lbl}")


def _notify_fx_minimize(x: int, y: int, w: int, h: int) -> bool:
    """Déclenche l'animation légère de réduction (`MIN`) dans `pk-fx`."""
    return _send_fx_line(f"MIN {int(x)} {int(y)} {int(w)} {int(h)}")


_NON_WINDOW_TITLES = {
    "PROJECT_K // AVATAR",
    "PROJECT_K // BAR",
    "PROJECT_K // WALLPAPER",
    "PROJECT_K // LOCK",
    "PROJECT_K // NOTIFY",
    "PROJECT_K // SWITCH",
}

_NON_WINDOW_CLASSES = {
    "pk-avatar.py",
    "pk-bar.py",
    "pk-wall.py",
    "pk-notify.py",
    "pk-switch.py",
    "pk-shelld",
}


def is_ignorable_overlay_window(win: Dict[str, Any]) -> bool:
    """Retourne True pour les overlays/widgets bureau (bulle IA, barre, fond, verrou) qui ne sont pas des fenêtres."""
    if not isinstance(win, dict):
        return False
    title = str(win.get("title") or "").strip()
    cls = str(win.get("class") or "").strip().lower()
    if title in _NON_WINDOW_TITLES:
        return True
    if cls in _NON_WINDOW_CLASSES:
        return True
    return False


def _minimized_map_path() -> Path:
    env_p = os.environ.get("PROJECT_K_MINIMIZED_MAP", "").strip()
    if env_p:
        return Path(os.path.expanduser(env_p))
    return Path.home() / ".cache" / "project_k" / "minimized_ws.json"


def _record_minimized_origin(address: str, ws_id: int) -> None:
    if not address:
        return
    fp = _minimized_map_path()
    try:
        data = json.loads(fp.read_text(encoding="utf-8")) if fp.is_file() else {}
        if not isinstance(data, dict):
            data = {}
    except Exception:
        data = {}
    data[str(address)] = max(1, int(ws_id))
    try:
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass


def _read_minimized_origin(address: str) -> int:
    if not address:
        return 1
    fp = _minimized_map_path()
    try:
        data = json.loads(fp.read_text(encoding="utf-8")) if fp.is_file() else {}
        if isinstance(data, dict):
            val = data.get(str(address))
            if isinstance(val, int) and val >= 1:
                return val
    except Exception:
        pass
    return 1


def record_minimized_event(
    address: str,
    ws_id: int = 1,
    geom: Optional[str] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Enregistre le bureau d'origine et déclenche l'animation `pk-fx` après un `window.minimize` Lua natif."""
    addr = (address or "").strip()
    if addr and not addr.startswith("0x"):
        addr = f"0x{addr}"
    ws = max(1, int(ws_id or 1))
    parsed_geom: Optional[List[int]] = None
    if geom:
        try:
            parts = [int(float(p.strip())) for p in str(geom).split(",")]
            if len(parts) == 4:
                parsed_geom = parts
        except ValueError:
            parsed_geom = None
    if not dry_run:
        if addr:
            _record_minimized_origin(addr, ws)
        if parsed_geom is not None:
            _notify_fx_minimize(*parsed_geom)
    return {
        "action": "record-minimized",
        "address": addr,
        "ws": ws,
        "geometry": parsed_geom,
        "dry_run": bool(dry_run),
    }


def minimize_active_window(dry_run: bool = False, address: Optional[str] = None) -> Dict[str, Any]:
    """Réduit proprement la fenêtre active (ou ciblée via `address`) vers `special:minimized` avec animation légère."""
    if dry_run:
        return {"action": "minimize", "address": address or "", "geometry": [200, 150, 800, 500], "dry_run": True}
    target_addr = (address or "").strip()
    if target_addr and not target_addr.startswith("0x"):
        target_addr = f"0x{target_addr}"

    win: Dict[str, Any] = {}
    if target_addr:
        clients = _hypr_query_json(b"j/clients") or []
        if isinstance(clients, list):
            for c in clients:
                if isinstance(c, dict) and str(c.get("address") or "").strip().lower() == target_addr.lower():
                    win = c
                    break
        if not win:
            return {"action": "minimize", "ok": False, "reason": "window_not_found", "address": target_addr}
    else:
        raw_win = _hypr_query_json(b"j/activewindow") or {}
        if isinstance(raw_win, dict):
            win = raw_win

    if not win or not win.get("address"):
        return {"action": "minimize", "ok": False, "reason": "no_active_window"}
    if is_ignorable_overlay_window(win):
        return {"action": "minimize", "ok": False, "reason": "ignored_overlay_window"}
    addr = str(win.get("address") or "")
    ws_obj = win.get("workspace") if isinstance(win.get("workspace"), dict) else {}
    ws_name = str(ws_obj.get("name") or "")
    # Toggle restore si la fenêtre ciblée est déjà réduite
    if ws_name == "special:minimized":
        orig_ws = _read_minimized_origin(addr)
        ok = _hypr_dispatch_cmd(
            f'dispatch hl.dsp.window.move({{ workspace = {orig_ws}, window = "address:{addr}" }})'
        )
        if not ok:
            ok = _hypr_dispatch_cmd(f"dispatch movetoworkspace {orig_ws},address:{addr}")
        return {"action": "restore", "ok": bool(ok), "address": addr, "workspace": orig_ws}

    orig_ws = int(ws_obj.get("id", 1) or 1)
    if orig_ws >= 1:
        _record_minimized_origin(addr, orig_ws)
    at = win.get("at") if isinstance(win.get("at"), (list, tuple)) else [200, 150]
    sz = win.get("size") if isinstance(win.get("size"), (list, tuple)) else [800, 500]
    x, y, w, h = int(at[0]), int(at[1]), int(sz[0]), int(sz[1])
    _notify_fx_minimize(x, y, w, h)
    if target_addr:
        ok = _hypr_dispatch_cmd(
            f'dispatch hl.dsp.window.move({{ workspace = "special:minimized", silent = true, window = "address:{addr}" }})'
        )
        if not ok:
            ok = _hypr_dispatch_cmd(f"dispatch movetoworkspacesilent special:minimized,address:{addr}")
    else:
        ok = _hypr_dispatch_cmd('dispatch hl.dsp.window.move({ workspace = "special:minimized", silent = true })')
        if not ok:
            ok = _hypr_dispatch_cmd("dispatch movetoworkspacesilent special:minimized")
    return {"action": "minimize", "ok": bool(ok), "address": addr, "geometry": [x, y, w, h]}


def restore_minimized(dry_run: bool = False) -> Dict[str, Any]:
    """Affiche ou masque l'espace des fenêtres réduites (`special:minimized`)."""
    if dry_run:
        return {"action": "restore-minimized", "dry_run": True}
    ok = _hypr_dispatch_cmd("dispatch togglespecialworkspace minimized")
    if not ok:
        ok = _hypr_dispatch_cmd('dispatch hl.dsp.workspace.toggle_special({ name = "minimized" })')
    return {"action": "restore-minimized", "ok": bool(ok)}


def snap_active_window(action: str, dry_run: bool = False) -> Dict[str, Any]:
    """Colle la fenêtre active dans la moitié/plein écran/centré via Hyprland (classic ou Lua)."""
    zone_label = _SNAP_LABELS.get(action, "")
    if dry_run:
        mon = {"x": 0, "y": 0, "width": 1440, "height": 900, "reserved": [0, 40, 0, 0]}
        win = {"at": [200, 150], "size": [800, 500], "floating": True}
        x, y, w, h = compute_snap_geometry(action, mon, win)
        return {"action": action, "geometry": [x, y, w, h], "label": zone_label, "dry_run": True}

    win = _hypr_query_json(b"j/activewindow") or {}
    if not isinstance(win, dict) or not win.get("address"):
        return {"action": action, "ok": False, "reason": "no_active_window"}
    if is_ignorable_overlay_window(win):
        return {"action": action, "ok": False, "reason": "ignored_overlay_window"}
    mons = _hypr_query_json(b"j/monitors") or []
    mon = None
    w_mon_id = win.get("monitor")
    if isinstance(mons, list) and mons:
        mon = next((m for m in mons if isinstance(m, dict) and m.get("id") == w_mon_id), None)
        if mon is None:
            mon = next((m for m in mons if isinstance(m, dict) and m.get("focused")), mons[0])
    mon = mon or {"x": 0, "y": 0, "width": 1440, "height": 900, "reserved": [0, 40, 0, 0]}

    x, y, w, h = compute_snap_geometry(action, mon, win)
    if win.get("fullscreen"):
        if not _hypr_dispatch_cmd("dispatch fullscreen 0"):
            _hypr_dispatch_cmd("dispatch hl.dsp.window.fullscreen({ mode = \"normal\" })")
    if not win.get("floating", True):
        if not _hypr_dispatch_cmd("dispatch togglefloating"):
            _hypr_dispatch_cmd("dispatch hl.dsp.window.toggle_floating()")

    ok_r = _hypr_dispatch_cmd(f"dispatch resizeactive exact {w} {h}")
    if not ok_r:
        ok_r = _hypr_dispatch_cmd(f"dispatch hl.dsp.window.resize({{ x = {w}, y = {h}, relative = false }})")
    ok_m = _hypr_dispatch_cmd(f"dispatch moveactive exact {x} {y}")
    if not ok_m:
        ok_m = _hypr_dispatch_cmd(f"dispatch hl.dsp.window.move({{ x = {x}, y = {y}, relative = false }})")
    _notify_fx_hud(x, y, w, h, zone_label)
    return {"action": action, "ok": bool(ok_r and ok_m), "geometry": [x, y, w, h], "label": zone_label}


def _notify_osd(title: str, body: str) -> None:
    if os.environ.get("PROJECT_K_DRY_RUN") == "1":
        return
    try:
        from app.pk_sysutils import _pk_notify_rpc
        _pk_notify_rpc(
            {
                "action": "notify",
                "summary": title,
                "body": body,
                "app_name": "Project_K HW",
                "timeout_ms": 1400,
                "replaces_id": 9001,
                "transient": True,
            }
        )
    except Exception:
        pass


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Project_K — Initialisation Matérielle & Touches Fn Universelles")
    parser.add_argument(
        "action",
        nargs="?",
        default="init",
        choices=[
            "init",
            "touchpad-toggle",
            "touchpad-on",
            "touchpad-off",
            "vol-up",
            "vol-down",
            "vol-mute",
            "mic-mute",
            "bri-up",
            "bri-down",
            "snap-left",
            "snap-right",
            "snap-up",
            "snap-down",
            "minimize",
            "record-minimized",
            "restore-minimized",
            "status",
        ],
    )
    parser.add_argument("--init", action="store_true", help="Initialiser le profil matériel une seule fois si absent")
    parser.add_argument("--refresh", action="store_true", help="Forcer une nouvelle détection matérielle")
    parser.add_argument("--address", type=str, default=None, help="Adresse Hyprland explicite (ex: 0x...) pour minimize")
    parser.add_argument("--ws", type=int, default=1, help="Bureau d'origine pour record-minimized")
    parser.add_argument("--geom", type=str, default=None, help="Géométrie x,y,w,h pour l'animation de record-minimized")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--self-test", "--check", dest="self_test", action="store_true")
    args = parser.parse_args(argv)

    if args.self_test:
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td)
            inp = tp / "input" / "event6" / "device"
            inp.mkdir(parents=True)
            (inp / "name").write_text("ASUP1411:00 093A:200B Touchpad\n", encoding="utf-8")
            inp2 = tp / "input" / "event5" / "device"
            inp2.mkdir(parents=True)
            (inp2 / "name").write_text("VirtualPS/2 VMware VMMouse\n", encoding="utf-8")
            dmi = tp / "dmi"
            dmi.mkdir()
            (dmi / "sys_vendor").write_text("ASUSTeK COMPUTER INC.\n", encoding="utf-8")
            (dmi / "product_name").write_text("Vivobook Go\n", encoding="utf-8")
            det = detect_hardware(sys_input_root=tp / "input", dmi_root=dmi, hypr_mice=[])
            assert det["touchpad_slugs"] == ["asup1411:00-093a:200b-touchpad"], det
            prof_p = tp / "hw.json"
            _save_profile(prof_p, det)
            res = set_touchpad_enabled(False, profile_path=prof_p, dry_run=True)
            assert res["enabled"] is False
            assert res["commands"] == ["device[asup1411:00-093a:200b-touchpad]:enabled false"]
        print("HW SELF-TEST OK")
        return 0

    dry = args.dry_run or os.environ.get("PROJECT_K_DRY_RUN") == "1"
    if args.init or args.refresh or args.action == "init":
        prof = init_profile(force=args.refresh)
        if args.action == "status":
            print(json.dumps(prof, indent=2, ensure_ascii=False))
        return 0
    if args.action == "status":
        print(json.dumps(init_profile(force=False), indent=2, ensure_ascii=False))
        return 0
    if args.action == "touchpad-toggle":
        res = set_touchpad_enabled(None, dry_run=dry)
        print(json.dumps(res, ensure_ascii=False))
        return 0
    if args.action == "touchpad-on":
        res = set_touchpad_enabled(True, dry_run=dry)
        print(json.dumps(res, ensure_ascii=False))
        return 0
    if args.action == "touchpad-off":
        res = set_touchpad_enabled(False, dry_run=dry)
        print(json.dumps(res, ensure_ascii=False))
        return 0
    from app.pk_sysutils import get_brightness, get_volume, set_brightness, set_volume, toggle_mute
    if args.action == "vol-up":
        if not dry:
            set_volume(5, relative=True)
        lbl = get_volume().get("label", "?")
        _notify_osd("VOLUME", str(lbl))
        print(json.dumps({"action": "vol-up", "label": lbl}, ensure_ascii=False))
        return 0
    if args.action == "vol-down":
        if not dry:
            set_volume(-5, relative=True)
        lbl = get_volume().get("label", "?")
        _notify_osd("VOLUME", str(lbl))
        print(json.dumps({"action": "vol-down", "label": lbl}, ensure_ascii=False))
        return 0
    if args.action == "vol-mute":
        if not dry:
            toggle_mute()
        lbl = get_volume().get("label", "?")
        _notify_osd("AUDIO", str(lbl))
        print(json.dumps({"action": "vol-mute", "label": lbl}, ensure_ascii=False))
        return 0
    if args.action == "mic-mute":
        if not dry:
            if shutil.which("wpctl"):
                subprocess.run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SOURCE@", "toggle"], capture_output=True)
            elif shutil.which("pactl"):
                subprocess.run(["pactl", "set-source-mute", "@DEFAULT_SOURCE@", "toggle"], capture_output=True)
        _notify_osd("MICRO", "Basculé")
        print(json.dumps({"action": "mic-mute"}, ensure_ascii=False))
        return 0
    if args.action == "bri-up":
        if not dry:
            set_brightness(10)
        pct = get_brightness().get("percent", 100)
        _notify_osd("LUMINOSITÉ", f"{pct}%")
        print(json.dumps({"action": "bri-up", "percent": pct}, ensure_ascii=False))
        return 0
    if args.action == "bri-down":
        if not dry:
            set_brightness(-10)
        pct = get_brightness().get("percent", 100)
        _notify_osd("LUMINOSITÉ", f"{pct}%")
        print(json.dumps({"action": "bri-down", "percent": pct}, ensure_ascii=False))
        return 0
    if args.action in ("snap-left", "snap-right", "snap-up", "snap-down"):
        res = snap_active_window(args.action, dry_run=dry)
        print(json.dumps(res, ensure_ascii=False))
        return 0
    if args.action == "minimize":
        res = minimize_active_window(dry_run=dry, address=args.address)
        print(json.dumps(res, ensure_ascii=False))
        return 0
    if args.action == "record-minimized":
        res = record_minimized_event(args.address or "", ws_id=args.ws, geom=args.geom, dry_run=dry)
        print(json.dumps(res, ensure_ascii=False))
        return 0
    if args.action == "restore-minimized":
        res = restore_minimized(dry_run=dry)
        print(json.dumps(res, ensure_ascii=False))
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
