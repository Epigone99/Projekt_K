#!/usr/bin/env python3
"""
Project_K — Gestionnaire exhaustif des périphériques & clés USB (`app/pk_devices_manager.py`).
Détecte sans dépendance obligatoire à `udisksctl` ni `lsusb` :
  - Clés USB & stockages amovibles (`lsblk` + `/sys/bus/usb/devices`) : Monter, Ouvrir, Démonter, Éjecter en sécurité
  - Disques internes (NVMe/SATA, lecture seule protégée)
  - Entrées (`hyprctl devices -j` : claviers, souris, pavé tactile dédupliqués + gestion d'économie USB)
  - Audio (`pactl` : sorties & micros, sans `.monitor` : Par défaut, Muet/Activer, réglages Son)
  - Caméras (`/sys/class/video4linux` : Tester flux mpv, Couper/Réactiver matériellement via sysfs `authorized`)
  - Écrans (`hyprctl monitors -j`), Réseau (`nmcli`), Bluetooth (`bluetoothctl` + sysfs), Alimentation (`/sys/class/power_supply`)
  - Autres périphériques USB génériques (économie d'énergie `power/control`, réinitialisation douce)
"""

from __future__ import annotations

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Set, Tuple

CATEGORY_LABELS: Dict[str, str] = {
    "usb_storage": "CLÉ USB",
    "disk": "DISQUE",
    "input": "ENTRÉE",
    "audio": "AUDIO",
    "camera": "CAMÉRA",
    "display": "ÉCRAN",
    "network": "RÉSEAU",
    "bluetooth": "BLUETOOTH",
    "power": "ALIMENTATION",
    "usb": "USB",
}

ACTION_LABELS: Dict[str, str] = {
    "mount": "Monter",
    "open": "Ouvrir",
    "unmount": "Démonter",
    "eject": "Éjecter",
    "toggle_usb_power": "Éco USB",
    "toggle_usb_authorized": "Couper / Activer",
    "reset_usb_device": "Réinitialiser",
    "test_camera": "Tester",
    "set_audio_default": "Par défaut",
    "toggle_audio_mute": "Muet",
    "toggle_net_dev": "Basculer",
    "toggle_bt_device": "Basculer",
    "open_mouse_settings": "Souris",
    "open_keyboard_settings": "Clavier",
    "open_sound_settings": "Son",
    "open_displays_settings": "Écrans",
    "open_network_settings": "Réseau",
    "open_bt_settings": "Bluetooth",
    "open_power_settings": "Énergie",
}

_SAFE_USB_PORT_RE = re.compile(r"^[0-9]+-[0-9]+(?:\.[0-9]+)*$")
_SAFE_BLOCK_DEV_RE = re.compile(r"^/dev/(?:sd[a-z]+[0-9]*|mmcblk[0-9]+(?:p[0-9]+)?)$")
_SAFE_VIDEO_DEV_RE = re.compile(r"^/dev/video[0-9]+$")
_SAFE_MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}$")
_SAFE_IFACE_RE = re.compile(r"^[a-zA-Z0-9_.:-]+$")
_FORBIDDEN_MOUNTPOINTS: Set[str] = {"/", "/boot", "/boot/efi", "/home", "/usr", "/var", "/etc"}
_USB_CLASS_MAP: Dict[str, str] = {
    "01": "audio",
    "03": "hid",
    "08": "storage",
    "0e": "camera",
    "e0": "bluetooth",
}


def format_bytes(n: int) -> str:
    """Formate une taille en octets en français compact."""
    val = max(0, int(n))
    if val < 1024:
        return f"{val} o"
    if val < 1024**2:
        return f"{val / 1024.0:.1f}".replace(".", ",") + " Ko"
    if val < 1024**3:
        return f"{val / (1024.0**2):.1f}".replace(".", ",") + " Mo"
    return f"{val / (1024.0**3):.1f}".replace(".", ",") + " Go"


def _read_text_quiet(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return ""


def _run_cmd(cmd: List[str], timeout: float = 8.0, input_text: Optional[str] = None) -> Tuple[int, str, str]:
    env = dict(os.environ)
    env["LC_ALL"] = "C"
    try:
        proc = subprocess.run(
            cmd,
            input=input_text,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
        return (proc.returncode, proc.stdout or "", proc.stderr or "")
    except Exception as exc:
        return (1, "", str(exc))


def _format_usb_speed(raw_speed: str) -> str:
    s = (raw_speed or "").strip()
    if not s:
        return ""
    try:
        val = float(s)
        if val >= 1000.0:
            return f"{val / 1000.0:g} Gbps"
        return f"{val:g} Mbps"
    except ValueError:
        return f"{s} Mbps"


def read_sysfs_usb_devices(sysfs_root: Path = Path("/sys/bus/usb/devices")) -> List[Dict[str, Any]]:
    """Lit les périphériques USB physiques depuis sysfs (sans dépendre de `lsusb`)."""
    out: List[Dict[str, Any]] = []
    if not sysfs_root.is_dir():
        return out
    try:
        entries = sorted(sysfs_root.iterdir(), key=lambda p: p.name)
    except OSError:
        return out
    for d in entries:
        port = d.name
        if not _SAFE_USB_PORT_RE.match(port):
            continue
        dev_cls = _read_text_quiet(d / "bDeviceClass").lower()
        if dev_cls == "09":
            continue
        vid = _read_text_quiet(d / "idVendor").lower()
        pid = _read_text_quiet(d / "idProduct").lower()
        if not vid and not pid:
            continue
        manufacturer = _read_text_quiet(d / "manufacturer")
        product = _read_text_quiet(d / "product")
        speed_raw = _read_text_quiet(d / "speed")
        power_ctrl = _read_text_quiet(d / "power" / "control") or "on"
        auth_raw = _read_text_quiet(d / "authorized")
        authorized = (auth_raw != "0") if auth_raw else True

        if_classes: Set[str] = set()
        try:
            for sub in d.iterdir():
                if sub.name.startswith(port + ":") and sub.is_dir():
                    ic = _read_text_quiet(sub / "bInterfaceClass").lower()
                    if ic:
                        if_classes.add(ic)
        except OSError:
            pass
        if dev_cls and dev_cls not in ("00", "ef"):
            if_classes.add(dev_cls)
        kinds = sorted({_USB_CLASS_MAP[c] for c in if_classes if c in _USB_CLASS_MAP})
        label = " · ".join(x for x in (manufacturer, product) if x) or f"USB {vid}:{pid}"
        out.append(
            {
                "port": port,
                "vid": vid,
                "pid": pid,
                "vid_pid": f"{vid}:{pid}" if vid and pid else "",
                "manufacturer": manufacturer,
                "product": product,
                "name": label,
                "device_class": dev_cls,
                "if_classes": sorted(if_classes),
                "kinds": kinds,
                "speed": _format_usb_speed(speed_raw),
                "power_control": power_ctrl,
                "authorized": authorized,
            }
        )
    return out


def _find_usb_port_for_block(disk_name: str, sys_block_root: Path = Path("/sys/block")) -> str:
    bp = sys_block_root / disk_name
    try:
        resolved = str(bp.resolve())
    except OSError:
        return ""
    matches = re.findall(r"/([0-9]+-[0-9]+(?:\.[0-9]+)*)/", resolved)
    return matches[-1] if matches else ""


def _statvfs_usage(mountpoint: str) -> str:
    if not mountpoint:
        return ""
    try:
        st = os.statvfs(mountpoint)
        total = st.f_blocks * st.f_frsize
        free = st.f_bavail * st.f_frsize
        used = max(0, total - free)
        if total <= 0:
            return ""
        return f"{format_bytes(used)} / {format_bytes(total)}"
    except OSError:
        return ""


def _clean_part_mount_label(label: str, name: str) -> str:
    raw = (label or name or "USB").strip()
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "_", raw).strip("._-")
    return cleaned or "USB"


def parse_lsblk_devices(
    raw_json: str,
    usb_sysfs: Optional[List[Dict[str, Any]]] = None,
    sys_block_root: Path = Path("/sys/block"),
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Sépare la sortie `lsblk -J -b` en (`usb_storage`, `internal_disks`)."""
    usb_map = {u["port"]: u for u in (usb_sysfs or [])}
    try:
        data = json.loads(raw_json or "{}")
    except json.JSONDecodeError:
        return ([], [])
    blocks = data.get("blockdevices") if isinstance(data, dict) else None
    if not isinstance(blocks, list):
        return ([], [])

    usb_storage: List[Dict[str, Any]] = []
    internal_disks: List[Dict[str, Any]] = []

    for dev in blocks:
        if dev.get("type") != "disk":
            continue
        name = str(dev.get("name") or "")
        path = str(dev.get("path") or f"/dev/{name}")
        size_b = int(dev.get("size") or 0)
        vendor = str(dev.get("vendor") or "").strip()
        model = str(dev.get("model") or "").strip()
        tran = str(dev.get("tran") or "").strip().lower()
        rm = bool(dev.get("rm"))
        hotplug = bool(dev.get("hotplug"))
        children = dev.get("children") or []
        is_removable = rm or hotplug or tran == "usb"

        if is_removable:
            usb_port = _find_usb_port_for_block(name, sys_block_root=sys_block_root)
            u_info = usb_map.get(usb_port)
            usb_speed = u_info["speed"] if u_info else ""
            if not u_info and usb_sysfs:
                for cand in usb_sysfs:
                    if "storage" in cand.get("kinds", []):
                        u_info = cand
                        usb_port = cand["port"]
                        usb_speed = cand["speed"]
                        break
            disk_label = " · ".join(x for x in (vendor, model) if x) or name
            targets = [c for c in children if c.get("type") == "part"] or [dev]
            for part in targets:
                p_name = str(part.get("name") or name)
                p_path = str(part.get("path") or f"/dev/{p_name}")
                p_size = int(part.get("size") or size_b)
                p_fstype = str(part.get("fstype") or "").strip()
                p_label = str(part.get("label") or "").strip()
                p_mps = [str(m) for m in (part.get("mountpoints") or []) if m]
                mp = str(part.get("mountpoint") or (p_mps[0] if p_mps else "")).strip()
                usage = _statvfs_usage(mp) if mp else ""
                mounted = bool(mp)
                disp = p_label or (disk_label if p_path == path else f"{disk_label} ({p_name})")
                det_parts = [p_path]
                if p_fstype:
                    det_parts.append(p_fstype.upper())
                det_parts.append(usage if usage else format_bytes(p_size))
                if mp:
                    det_parts.append(mp)
                elif usb_speed:
                    det_parts.append(f"USB {usb_speed}")
                if usb_port:
                    det_parts.append(f"port {usb_port}")
                actions = ["open", "unmount", "eject"] if mounted else ["mount", "eject"]
                usb_storage.append(
                    {
                        "id": f"usb_storage:{p_path}",
                        "category": "usb_storage",
                        "name": disp,
                        "status": "MONTÉE" if mounted else "NON MONTÉE",
                        "status_tone": "ok" if mounted else "warn",
                        "detail": " · ".join(det_parts),
                        "disk_path": path,
                        "disk_name": name,
                        "part_path": p_path,
                        "part_name": p_name,
                        "label": p_label or p_name,
                        "fstype": p_fstype,
                        "size_bytes": p_size,
                        "size_human": format_bytes(p_size),
                        "mountpoint": mp,
                        "usb_port": usb_port,
                        "usb_speed": usb_speed,
                        "protected": False,
                        "actions": actions,
                    }
                )
        else:
            p_summaries: List[str] = []
            for ch in children:
                cp = str(ch.get("name") or "")
                cm = str(ch.get("mountpoint") or "")
                cf = str(ch.get("fstype") or "")
                if cm:
                    p_summaries.append(f"{cp} {cm}")
                elif cf:
                    p_summaries.append(f"{cp} {cf}")
            det = " · ".join(
                x
                for x in (
                    path,
                    tran.upper() if tran else "",
                    format_bytes(size_b),
                    ", ".join(p_summaries[:4]),
                )
                if x
            )
            internal_disks.append(
                {
                    "id": f"disk:{path}",
                    "category": "disk",
                    "name": model or vendor or name,
                    "status": "INTERNE",
                    "status_tone": "neutral",
                    "detail": det,
                    "disk_path": path,
                    "size_bytes": size_b,
                    "size_human": format_bytes(size_b),
                    "protected": True,
                    "actions": [],
                }
            )
    return (usb_storage, internal_disks)


def _normalize_hid_base(name: str) -> str:
    s = (name or "").strip().lower()
    s = re.sub(r"-(?:keyboard|mouse|touchpad|system-control|consumer-control|wireless|pointer)(?:-[0-9]+)?$", "", s)
    s = re.sub(r"-[0-9]+$", "", s)
    return s.strip("- ")


def _match_usb_for_name(name: str, usb_sysfs: List[Dict[str, Any]], kind_hint: str = "") -> Optional[Dict[str, Any]]:
    toks = [t for t in re.split(r"[^a-z0-9]+", (name or "").lower()) if len(t) >= 3]
    best: Optional[Dict[str, Any]] = None
    best_score = 0
    for u in usb_sysfs:
        hay = f"{u.get('manufacturer', '')} {u.get('product', '')}".lower()
        name_hits = sum(1 for t in toks if t in hay)
        if name_hits < 1:
            continue
        score = name_hits * 2 + (1 if (kind_hint and kind_hint in u.get("kinds", [])) else 0)
        if score > best_score:
            best_score = score
            best = u
    return best


def _collect_input_devices(usb_sysfs: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], Set[str]]:
    items: List[Dict[str, Any]] = []
    claimed_ports: Set[str] = set()
    if not shutil.which("hyprctl"):
        return (items, claimed_ports)
    rc, out, _ = _run_cmd(["hyprctl", "devices", "-j"], timeout=3.0)
    if rc != 0 or not out:
        return (items, claimed_ports)
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        return (items, claimed_ports)

    seen_bases: Dict[str, Dict[str, Any]] = {}
    for raw_k in data.get("keyboards") or []:
        rname = str(raw_k.get("name") or "")
        low = rname.lower()
        if any(skip in low for skip in ("power-button", "sleep-button", "lid-switch", "video-bus", "virtual", "wmi-hotkeys")):
            continue
        base = _normalize_hid_base(rname)
        if not base or base in seen_bases:
            if base in seen_bases and raw_k.get("main"):
                seen_bases[base]["is_main"] = True
            continue
        keymap = str(raw_k.get("active_keymap") or raw_k.get("layout") or "").strip()
        seen_bases[base] = {
            "kind": "keyboard",
            "raw": rname,
            "is_main": bool(raw_k.get("main")),
            "keymap": keymap,
        }

    for raw_m in data.get("mice") or []:
        rname = str(raw_m.get("name") or "")
        low = rname.lower()
        if any(skip in low for skip in ("virtual", "ydotool")):
            continue
        is_touchpad = "touchpad" in low
        base = _normalize_hid_base(rname)
        if not base:
            continue
        if base in seen_bases:
            # Touchpad l'emporte toujours ; souris réelle sans clavier principal l'emporte aussi
            if is_touchpad:
                seen_bases[base]["kind"] = "touchpad"
                seen_bases[base]["raw"] = rname
            elif not seen_bases[base]["is_main"] and not low.endswith("-mouse"):
                seen_bases[base]["kind"] = "mouse"
                seen_bases[base]["raw"] = rname
            continue
        seen_bases[base] = {
            "kind": "touchpad" if is_touchpad else "mouse",
            "raw": rname,
            "is_main": False,
            "keymap": "",
        }

    for base, info in seen_bases.items():
        kind = info["kind"]
        u = None if (kind == "touchpad" or base.startswith("at-translated-")) else _match_usb_for_name(base, usb_sysfs, kind_hint="hid")
        if u is not None:
            claimed_ports.add(u["port"])
        if kind == "touchpad":
            disp = "Pavé tactile intégré"
            st = "PAVÉ"
            nav = "open_mouse_settings"
        elif base.startswith("at-translated-"):
            disp = "Clavier intégré"
            st = f"CLAVIER ({info['keymap']})" if info["keymap"] else "CLAVIER"
            nav = "open_keyboard_settings"
        elif kind == "keyboard":
            disp = u["name"] if u else base.replace("-", " ").title()
            st = f"CLAVIER ({info['keymap']})" if info["keymap"] else "CLAVIER"
            nav = "open_keyboard_settings"
        else:
            disp = u["name"] if u else base.replace("-", " ").title()
            st = "SOURIS"
            nav = "open_mouse_settings"
        det_parts = [info["raw"]]
        if u is not None:
            det_parts.append(f"USB {u['vid_pid']}" if u["vid_pid"] else f"port {u['port']}")
            if u["speed"]:
                det_parts.append(u["speed"])
            det_parts.append(f"éco: {u['power_control']}")
        actions = [nav]
        if u is not None:
            actions.append("toggle_usb_power")
        items.append(
            {
                "id": f"input:{base}",
                "category": "input",
                "name": disp,
                "status": st,
                "status_tone": "ok",
                "detail": " · ".join(det_parts),
                "usb_port": u["port"] if u else "",
                "power_control": u["power_control"] if u else "",
                "hid_protected": True,
                "protected": False,
                "actions": actions,
            }
        )
    return (items, claimed_ports)


def _parse_pactl_blocks(raw: str, direction: str, default_name: str) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    cur: Dict[str, str] = {}

    def _flush() -> None:
        nonlocal cur
        name = cur.get("Name", "").strip()
        if not name or (direction == "source" and name.endswith(".monitor")):
            cur = {}
            return
        desc = cur.get("Description", "").strip() or name
        state = cur.get("State", "").strip().upper()
        muted = cur.get("Mute", "no").strip().lower() == "yes"
        is_def = (name == default_name)
        st = "MUET" if muted else ("ACTIF" if state == "RUNNING" else "PRÊT")
        if is_def and not muted:
            st = "DÉFAUT"
        dir_lbl = "Sortie audio" if direction == "sink" else "Entrée micro"
        actions = [] if is_def else ["set_audio_default"]
        actions += ["toggle_audio_mute", "open_sound_settings"]
        out.append(
            {
                "id": f"audio:{direction}:{name}",
                "category": "audio",
                "name": desc,
                "status": st,
                "status_tone": "warn" if muted else ("ok" if is_def else "neutral"),
                "detail": f"{dir_lbl} · {name}",
                "audio_direction": direction,
                "audio_name": name,
                "muted": muted,
                "is_default": is_def,
                "protected": False,
                "actions": actions,
            }
        )
        cur = {}

    for line in (raw or "").splitlines():
        if line.startswith("Sink #") or line.startswith("Source #"):
            _flush()
            continue
        stripped = line.strip()
        if not stripped or line.startswith("\t\t"):
            continue
        if line.startswith("\t") and ":" in stripped:
            k, v = stripped.split(":", 1)
            cur[k.strip()] = v.strip()
    _flush()
    return out


def _collect_audio_devices() -> List[Dict[str, Any]]:
    if not shutil.which("pactl"):
        return []
    _rc_ds, def_sink, _ = _run_cmd(["pactl", "get-default-sink"], timeout=2.5)
    _rc_di, def_src, _ = _run_cmd(["pactl", "get-default-source"], timeout=2.5)
    rc_s, raw_sinks, _ = _run_cmd(["pactl", "list", "sinks"], timeout=3.0)
    rc_i, raw_srcs, _ = _run_cmd(["pactl", "list", "sources"], timeout=3.0)
    items: List[Dict[str, Any]] = []
    if rc_s == 0:
        items.extend(_parse_pactl_blocks(raw_sinks, "sink", def_sink.strip()))
    if rc_i == 0:
        items.extend(_parse_pactl_blocks(raw_srcs, "source", def_src.strip()))
    return items


def _collect_cameras(usb_sysfs: List[Dict[str, Any]], v4l_root: Path = Path("/sys/class/video4linux")) -> Tuple[List[Dict[str, Any]], Set[str]]:
    items: List[Dict[str, Any]] = []
    claimed_ports: Set[str] = set()
    if not v4l_root.is_dir():
        return (items, claimed_ports)
    seen_cards: Set[str] = set()
    try:
        nodes = sorted(v4l_root.glob("video*"), key=lambda p: p.name)
    except OSError:
        return (items, claimed_ports)
    for node in nodes:
        card = _read_text_quiet(node / "name") or node.name
        if card in seen_cards:
            continue
        seen_cards.add(card)
        dev_path = f"/dev/{node.name}"
        u = _match_usb_for_name(card, usb_sysfs, kind_hint="camera")
        if u is None:
            u = next((c for c in usb_sysfs if "camera" in c.get("kinds", [])), None)
        if u is not None:
            claimed_ports.add(u["port"])
        authorized = u["authorized"] if u is not None else True
        in_use = False
        if shutil.which("fuser") and Path(dev_path).exists():
            rc_fu, out_fu, _ = _run_cmd(["fuser", dev_path], timeout=1.5)
            in_use = (rc_fu == 0 and bool(out_fu.strip()))
        st = "COUPÉE" if not authorized else ("EN COURS" if in_use else "ACTIVE")
        det_parts = [dev_path]
        if u is not None:
            det_parts.append(f"port {u['port']}")
            if u["speed"]:
                det_parts.append(u["speed"])
        actions = ["test_camera"]
        if u is not None:
            actions.append("toggle_usb_authorized")
        items.append(
            {
                "id": f"camera:{dev_path}",
                "category": "camera",
                "name": card.split(":", 1)[0].strip() or card,
                "status": st,
                "status_tone": "warn" if not authorized else "ok",
                "detail": " · ".join(det_parts),
                "video_dev": dev_path,
                "usb_port": u["port"] if u else "",
                "authorized": authorized,
                "hid_protected": False,
                "protected": False,
                "actions": actions,
            }
        )
    return (items, claimed_ports)


def _collect_displays() -> List[Dict[str, Any]]:
    if not shutil.which("hyprctl"):
        return []
    rc, out, _ = _run_cmd(["hyprctl", "monitors", "-j"], timeout=3.0)
    if rc != 0 or not out:
        return []
    try:
        mons = json.loads(out)
    except json.JSONDecodeError:
        return []
    items: List[Dict[str, Any]] = []
    for m in mons if isinstance(mons, list) else []:
        cname = str(m.get("name") or "?")
        desc = str(m.get("description") or "").strip() or cname
        w = int(m.get("width") or 0)
        h = int(m.get("height") or 0)
        rr = float(m.get("refreshRate") or 0.0)
        sc = float(m.get("scale") or 1.0)
        items.append(
            {
                "id": f"display:{cname}",
                "category": "display",
                "name": desc,
                "status": f"{w}x{h}@{rr:.0f}Hz" if w and h else "ACTIF",
                "status_tone": "ok",
                "detail": f"{cname} · échelle {sc:g}x",
                "protected": False,
                "actions": ["open_displays_settings"],
            }
        )
    return items


def _collect_network_and_bt(usb_sysfs: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], Set[str]]:
    items: List[Dict[str, Any]] = []
    claimed_ports: Set[str] = set()
    if shutil.which("nmcli"):
        rc, out, _ = _run_cmd(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "dev"], timeout=3.0)
        if rc == 0:
            for ln in out.splitlines():
                parts = ln.split(":", 3)
                if len(parts) < 3:
                    continue
                dev, dtype, state = parts[0].strip(), parts[1].strip(), parts[2].strip()
                conn = parts[3].strip() if len(parts) > 3 else ""
                if dtype == "loopback" or not dev:
                    continue
                is_conn = state.startswith("connected")
                items.append(
                    {
                        "id": f"network:{dev}",
                        "category": "network",
                        "name": conn if (is_conn and conn) else f"{dtype.upper()} · {dev}",
                        "status": "CONNECTÉ" if is_conn else "DÉCONNECTÉ",
                        "status_tone": "ok" if is_conn else "neutral",
                        "detail": f"Interface {dev} ({dtype}) · {state}",
                        "net_dev": dev,
                        "connected": is_conn,
                        "protected": False,
                        "actions": ["toggle_net_dev", "open_network_settings"],
                    }
                )
    bt_usb = next((u for u in usb_sysfs if "bluetooth" in u.get("kinds", []) or "bluetooth" in u.get("name", "").lower()), None)
    if bt_usb is not None:
        claimed_ports.add(bt_usb["port"])
        items.append(
            {
                "id": f"bluetooth:adapter:{bt_usb['port']}",
                "category": "bluetooth",
                "name": bt_usb["name"],
                "status": "ACTIF" if bt_usb["authorized"] else "COUPÉ",
                "status_tone": "ok" if bt_usb["authorized"] else "warn",
                "detail": f"Adaptateur Bluetooth · USB {bt_usb['vid_pid']} · port {bt_usb['port']}",
                "usb_port": bt_usb["port"],
                "protected": False,
                "actions": ["open_bt_settings"],
            }
        )
    if shutil.which("bluetoothctl"):
        rc_b, out_b, _ = _run_cmd(["bluetoothctl", "devices"], timeout=2.5)
        if rc_b == 0:
            for ln in out_b.splitlines():
                m = re.match(r"^Device\s+([0-9A-Fa-f:]{17})\s+(.+)$", ln.strip())
                if not m:
                    continue
                mac, bname = m.group(1), m.group(2).strip()
                rc_i, info_b, _ = _run_cmd(["bluetoothctl", "info", mac], timeout=2.0)
                is_conn = (rc_i == 0 and "Connected: yes" in info_b)
                items.append(
                    {
                        "id": f"bluetooth:{mac}",
                        "category": "bluetooth",
                        "name": bname,
                        "status": "CONNECTÉ" if is_conn else "APPAIRÉ",
                        "status_tone": "ok" if is_conn else "neutral",
                        "detail": f"Bluetooth · {mac}",
                        "bt_mac": mac,
                        "connected": is_conn,
                        "protected": False,
                        "actions": ["toggle_bt_device", "open_bt_settings"],
                    }
                )
    return (items, claimed_ports)


def _collect_power(ps_root: Path = Path("/sys/class/power_supply")) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    if not ps_root.is_dir():
        return items
    try:
        entries = sorted(ps_root.iterdir(), key=lambda p: p.name)
    except OSError:
        return items
    for d in entries:
        ptype = _read_text_quiet(d / "type").lower()
        if ptype == "battery":
            cap = _read_text_quiet(d / "capacity")
            st = _read_text_quiet(d / "status") or "Inconnu"
            pct = f"{cap}%" if cap else "—"
            items.append(
                {
                    "id": f"power:{d.name}",
                    "category": "power",
                    "name": f"Batterie ({d.name})",
                    "status": pct,
                    "status_tone": "ok" if (cap.isdigit() and int(cap) > 25) else "warn",
                    "detail": f"État : {st}",
                    "protected": False,
                    "actions": ["open_power_settings"],
                }
            )
        elif ptype == "mains":
            online = _read_text_quiet(d / "online") == "1"
            items.append(
                {
                    "id": f"power:{d.name}",
                    "category": "power",
                    "name": f"Secteur ({d.name})",
                    "status": "BRANCHÉ" if online else "DÉBRANCHÉ",
                    "status_tone": "ok" if online else "neutral",
                    "detail": "Alimentation AC",
                    "protected": False,
                    "actions": ["open_power_settings"],
                }
            )
    return items


def _dry_run_sample_devices() -> List[Dict[str, Any]]:
    return [
        {
            "id": "usb_storage:/dev/sda1",
            "category": "usb_storage",
            "name": "PROJECT_K",
            "status": "MONTÉE",
            "status_tone": "ok",
            "detail": "/dev/sda1 · VFAT · 1,2 Go / 58,6 Go · /run/media/user/PROJECT_K · port 3-3",
            "disk_path": "/dev/sda",
            "disk_name": "sda",
            "part_path": "/dev/sda1",
            "part_name": "sda1",
            "label": "PROJECT_K",
            "fstype": "vfat",
            "size_bytes": 62_912_462_848,
            "size_human": "58,6 Go",
            "mountpoint": "/run/media/user/PROJECT_K",
            "usb_port": "3-3",
            "usb_speed": "480 Mbps",
            "protected": False,
            "actions": ["open", "unmount", "eject"],
        },
        {
            "id": "usb_storage:/dev/sdb1",
            "category": "usb_storage",
            "name": "BACKUP_EXT",
            "status": "NON MONTÉE",
            "status_tone": "warn",
            "detail": "/dev/sdb1 · EXFAT · 32,0 Go · USB 5 Gbps · port 4-1",
            "disk_path": "/dev/sdb",
            "disk_name": "sdb",
            "part_path": "/dev/sdb1",
            "part_name": "sdb1",
            "label": "BACKUP_EXT",
            "fstype": "exfat",
            "size_bytes": 34_359_738_368,
            "size_human": "32,0 Go",
            "mountpoint": "",
            "usb_port": "4-1",
            "usb_speed": "5 Gbps",
            "protected": False,
            "actions": ["mount", "eject"],
        },
        {
            "id": "camera:/dev/video0",
            "category": "camera",
            "name": "USB2.0 HD UVC WebCam",
            "status": "ACTIVE",
            "status_tone": "ok",
            "detail": "/dev/video0 · port 5-1 · 480 Mbps",
            "video_dev": "/dev/video0",
            "usb_port": "5-1",
            "authorized": True,
            "hid_protected": False,
            "protected": False,
            "actions": ["test_camera", "toggle_usb_authorized"],
        },
        {
            "id": "audio:sink:alsa_output.test",
            "category": "audio",
            "name": "Casque / Haut-parleurs",
            "status": "DÉFAUT",
            "status_tone": "ok",
            "detail": "Sortie audio · alsa_output.test",
            "audio_direction": "sink",
            "audio_name": "alsa_output.test",
            "muted": False,
            "is_default": True,
            "protected": False,
            "actions": ["toggle_audio_mute", "open_sound_settings"],
        },
        {
            "id": "input:nuphy-node-75-lp-iso",
            "category": "input",
            "name": "NuPhy · Node 75 LP ISO",
            "status": "CLAVIER (French)",
            "status_tone": "ok",
            "detail": "nuphy-node-75-lp-iso · USB 19f5:3245 · éco: on",
            "usb_port": "3-2",
            "power_control": "on",
            "hid_protected": True,
            "protected": False,
            "actions": ["open_keyboard_settings", "toggle_usb_power"],
        },
        {
            "id": "usb:4-2",
            "category": "usb",
            "name": "Arduino Uno",
            "status": "BRANCHÉ",
            "status_tone": "ok",
            "detail": "USB 2341:0043 · port 4-2 · 12 Mbps · éco: on",
            "usb_port": "4-2",
            "power_control": "on",
            "authorized": True,
            "hid_protected": False,
            "protected": False,
            "actions": ["toggle_usb_power", "reset_usb_device"],
        },
        {
            "id": "network:wlp2s0",
            "category": "network",
            "name": "Wi-Fi Principal",
            "status": "CONNECTÉ",
            "status_tone": "ok",
            "detail": "Interface wlp2s0 (wifi) · connected",
            "net_dev": "wlp2s0",
            "connected": True,
            "protected": False,
            "actions": ["toggle_net_dev", "open_network_settings"],
        },
        {
            "id": "bluetooth:AA:BB:CC:DD:EE:FF",
            "category": "bluetooth",
            "name": "Écouteurs BT",
            "status": "APPAIRÉ",
            "status_tone": "neutral",
            "detail": "Bluetooth · AA:BB:CC:DD:EE:FF",
            "bt_mac": "AA:BB:CC:DD:EE:FF",
            "connected": False,
            "protected": False,
            "actions": ["toggle_bt_device", "open_bt_settings"],
        },
        {
            "id": "display:eDP-1",
            "category": "display",
            "name": "Écran intégré",
            "status": "1920x1080@60Hz",
            "status_tone": "ok",
            "detail": "eDP-1 · échelle 1x",
            "protected": False,
            "actions": ["open_displays_settings"],
        },
        {
            "id": "disk:/dev/nvme0n1",
            "category": "disk",
            "name": "SAMSUNG NVMe",
            "status": "INTERNE",
            "status_tone": "neutral",
            "detail": "/dev/nvme0n1 · NVME · 476,9 Go",
            "disk_path": "/dev/nvme0n1",
            "size_bytes": 512_110_190_592,
            "size_human": "476,9 Go",
            "protected": True,
            "actions": [],
        },
        {
            "id": "power:BAT0",
            "category": "power",
            "name": "Batterie (BAT0)",
            "status": "85%",
            "status_tone": "ok",
            "detail": "État : Charging",
            "protected": False,
            "actions": ["open_power_settings"],
        },
    ]


_CAT_SORT_ORDER: Dict[str, int] = {
    "usb_storage": 0,
    "camera": 1,
    "audio": 2,
    "input": 3,
    "usb": 4,
    "network": 5,
    "bluetooth": 6,
    "display": 7,
    "disk": 8,
    "power": 9,
}


def list_all_devices(dry_run: Optional[bool] = None) -> List[Dict[str, Any]]:
    """Inventorie tous les périphériques connectés et leurs actions contextuelles."""
    is_dry = (os.environ.get("PROJECT_K_DRY_RUN") == "1") if dry_run is None else bool(dry_run)
    if is_dry:
        return _dry_run_sample_devices()

    usb_sysfs = read_sysfs_usb_devices()
    claimed_ports: Set[str] = set()
    all_items: List[Dict[str, Any]] = []

    if shutil.which("lsblk"):
        rc_l, out_l, _ = _run_cmd(
            ["lsblk", "-J", "-b", "-o", "NAME,PATH,SIZE,TYPE,FSTYPE,LABEL,MODEL,VENDOR,TRAN,RM,RO,HOTPLUG,MOUNTPOINT,MOUNTPOINTS,UUID,SERIAL"],
            timeout=4.0,
        )
        if rc_l == 0 and out_l:
            usb_st, int_disks = parse_lsblk_devices(out_l, usb_sysfs=usb_sysfs)
            for s in usb_st:
                if s.get("usb_port"):
                    claimed_ports.add(s["usb_port"])
            all_items.extend(usb_st)
            all_items.extend(int_disks)

    cam_items, cam_ports = _collect_cameras(usb_sysfs)
    claimed_ports.update(cam_ports)
    all_items.extend(cam_items)

    all_items.extend(_collect_audio_devices())

    inp_items, inp_ports = _collect_input_devices(usb_sysfs)
    claimed_ports.update(inp_ports)
    all_items.extend(inp_items)

    nb_items, nb_ports = _collect_network_and_bt(usb_sysfs)
    claimed_ports.update(nb_ports)
    all_items.extend(nb_items)

    all_items.extend(_collect_displays())
    all_items.extend(_collect_power())

    # Périphériques USB non classés ailleurs (Arduino, dock, smartphone, imprimante, DAC...)
    for u in usb_sysfs:
        if u["port"] in claimed_ports:
            continue
        det = " · ".join(
            x
            for x in (
                f"USB {u['vid_pid']}" if u["vid_pid"] else "",
                f"port {u['port']}",
                u["speed"],
                f"éco: {u['power_control']}",
            )
            if x
        )
        all_items.append(
            {
                "id": f"usb:{u['port']}",
                "category": "usb",
                "name": u["name"],
                "status": "BRANCHÉ" if u["authorized"] else "DÉSACTIVÉ",
                "status_tone": "ok" if u["authorized"] else "warn",
                "detail": det,
                "usb_port": u["port"],
                "power_control": u["power_control"],
                "authorized": u["authorized"],
                "hid_protected": "hid" in u.get("kinds", []),
                "protected": False,
                "actions": ["toggle_usb_power", "reset_usb_device"],
            }
        )

    all_items.sort(key=lambda d: (_CAT_SORT_ORDER.get(d["category"], 99), d["name"].lower()))
    return all_items


def _verify_removable_block_target(dev_path: str) -> Tuple[bool, str, Optional[str]]:
    """Vérifie strictement qu'un périphérique bloc est amovible/USB et non système/BitLocker."""
    if not _SAFE_BLOCK_DEV_RE.match(dev_path or ""):
        return (False, f"Cible non amovible ou invalide refusée : {dev_path}", None)
    if not shutil.which("lsblk"):
        return (False, "Outil lsblk indisponible.", None)
    rc, out, err = _run_cmd(
        ["lsblk", "-J", "-o", "NAME,PATH,TYPE,FSTYPE,RM,HOTPLUG,TRAN,MOUNTPOINT,MOUNTPOINTS,PKNAME"],
        timeout=4.0,
    )
    if rc != 0 or not out:
        return (False, f"Lecture lsblk impossible : {err.strip()}", None)
    try:
        blocks = json.loads(out).get("blockdevices", [])
    except json.JSONDecodeError:
        return (False, "Sortie lsblk invalide.", None)

    target_node: Optional[Dict[str, Any]] = None
    parent_disk: Optional[Dict[str, Any]] = None
    for d in blocks:
        if d.get("path") == dev_path:
            target_node = d
            parent_disk = d
            break
        for c in d.get("children") or []:
            if c.get("path") == dev_path:
                target_node = c
                parent_disk = d
                break
    if target_node is None or parent_disk is None:
        return (False, f"Périphérique introuvable : {dev_path}", None)
    fstype = str(target_node.get("fstype") or "").lower()
    if fstype == "bitlocker":
        return (False, "Partition BitLocker protégée : opération refusée.", None)
    tran = str(parent_disk.get("tran") or "").lower()
    rm = bool(parent_disk.get("rm") or target_node.get("rm"))
    hotplug = bool(parent_disk.get("hotplug") or target_node.get("hotplug"))
    if not (rm or hotplug or tran == "usb"):
        return (False, f"Disque interne protégé ({dev_path}) : opération refusée.", None)

    def _check_mps(node: Dict[str, Any]) -> Optional[str]:
        mps = [str(m) for m in (node.get("mountpoints") or []) if m]
        if node.get("mountpoint"):
            mps.append(str(node["mountpoint"]))
        for m in mps:
            if m in _FORBIDDEN_MOUNTPOINTS:
                return m
        return None

    bad_mp = _check_mps(target_node) or _check_mps(parent_disk)
    if bad_mp:
        return (False, f"Point de montage système protégé ({bad_mp}).", None)
    return (True, "", str(parent_disk.get("path") or ""))


def _is_usb_port_hid(port: str, sysfs_root: Path = Path("/sys/bus/usb/devices")) -> bool:
    d = sysfs_root / port
    if not d.is_dir():
        return False
    try:
        for sub in d.iterdir():
            if sub.name.startswith(port + ":") and sub.is_dir():
                if _read_text_quiet(sub / "bInterfaceClass").lower() == "03":
                    return True
    except OSError:
        pass
    return False


def mount_usb_partition(entry: Dict[str, Any], dry_run: bool = False) -> Tuple[bool, str]:
    part = str(entry.get("part_path") or entry.get("disk_path") or "")
    label = _clean_part_mount_label(str(entry.get("label") or ""), str(entry.get("part_name") or ""))
    fstype = str(entry.get("fstype") or "").lower()
    user = os.environ.get("USER") or "user"
    mp = f"/run/media/{user}/{label}"
    if dry_run:
        if not _SAFE_BLOCK_DEV_RE.match(part):
            return (False, f"DRY-RUN refusé : {part}")
        return (True, f"DRY-RUN : montage {part} -> {mp}")
    ok, err, _parent = _verify_removable_block_target(part)
    if not ok:
        return (False, err)
    if shutil.which("udisksctl"):
        rc, out, e = _run_cmd(["udisksctl", "mount", "-b", part], timeout=15.0)
        if rc == 0:
            return (True, out.strip() or f"{label} montée.")
        return (False, f"Échec montage : {e.strip()[:140]}")
    rc_mk, _o, e_mk = _run_cmd(["sudo", "-n", "mkdir", "-p", mp], timeout=5.0)
    if rc_mk != 0:
        return (False, f"Impossible de créer {mp} : {e_mk.strip()[:120]}")
    cmd = ["sudo", "-n", "mount"]
    if fstype in ("vfat", "fat", "fat32", "exfat", "ntfs", "ntfs3"):
        uid = os.getuid()
        gid = os.getgid()
        opts = f"uid={uid},gid={gid},utf8=1,flush" if fstype.startswith(("vfat", "fat")) else f"uid={uid},gid={gid}"
        cmd += ["-o", opts]
    cmd += [part, mp]
    rc_m, _o, e_m = _run_cmd(cmd, timeout=15.0)
    if rc_m != 0:
        _run_cmd(["sudo", "-n", "rmdir", mp], timeout=3.0)
        return (False, f"Échec montage {part} : {e_m.strip()[:140]}")
    return (True, f"{entry.get('name', label)} montée sur {mp}")


def unmount_usb_partition(entry: Dict[str, Any], dry_run: bool = False) -> Tuple[bool, str]:
    part = str(entry.get("part_path") or entry.get("disk_path") or "")
    mp = str(entry.get("mountpoint") or "")
    if dry_run:
        if not _SAFE_BLOCK_DEV_RE.match(part):
            return (False, f"DRY-RUN refusé : {part}")
        return (True, f"DRY-RUN : sync + démontage {mp or part}")
    ok, err, _parent = _verify_removable_block_target(part)
    if not ok:
        return (False, err)
    if mp in _FORBIDDEN_MOUNTPOINTS:
        return (False, f"Point de montage système interdit : {mp}")
    _run_cmd(["sync"], timeout=20.0)
    if shutil.which("udisksctl"):
        rc, out, e = _run_cmd(["udisksctl", "unmount", "-b", part], timeout=15.0)
        if rc == 0:
            return (True, out.strip() or f"{entry.get('name', part)} démontée.")
        low = e.lower()
        if "busy" in low or "target is busy" in low:
            return (False, "Périphérique occupé : ferme les fichiers ouverts sur la clé.")
        return (False, f"Échec démontage : {e.strip()[:140]}")
    target = mp if mp else part
    rc_u, _o, e_u = _run_cmd(["sudo", "-n", "umount", target], timeout=15.0)
    if rc_u != 0:
        low = e_u.lower()
        if "busy" in low or "target is busy" in low:
            return (False, "Périphérique occupé : ferme les fichiers ouverts sur la clé.")
        return (False, f"Échec démontage : {e_u.strip()[:140]}")
    user_media = f"/run/media/{os.environ.get('USER', '')}/"
    if mp and mp.startswith(user_media):
        _run_cmd(["sudo", "-n", "rmdir", mp], timeout=3.0)
    return (True, f"{entry.get('name', part)} démontée en toute sécurité.")


def eject_usb_disk(entry: Dict[str, Any], dry_run: bool = False) -> Tuple[bool, str]:
    disk = str(entry.get("disk_path") or entry.get("part_path") or "")
    disk_name = Path(disk).name
    label = str(entry.get("name") or disk)
    if dry_run:
        if not _SAFE_BLOCK_DEV_RE.match(disk):
            return (False, f"DRY-RUN refusé : {disk}")
        return (True, f"DRY-RUN : sync + démontage partitions + éjection sécurisée {disk}")
    ok, err, parent = _verify_removable_block_target(disk)
    if not ok:
        return (False, err)
    if parent:
        disk = parent
        disk_name = Path(disk).name
    _run_cmd(["sync"], timeout=25.0)

    # Démonter toutes les partitions montées du disque amovible
    rc_l, out_l, _ = _run_cmd(["lsblk", "-J", "-o", "PATH,MOUNTPOINT,MOUNTPOINTS", disk], timeout=4.0)
    if rc_l == 0 and out_l:
        try:
            nodes = json.loads(out_l).get("blockdevices", [])
            to_umount: List[Tuple[str, str]] = []
            for d in nodes:
                for ch in d.get("children") or []:
                    mp = str(ch.get("mountpoint") or "")
                    if not mp:
                        mps = [str(m) for m in (ch.get("mountpoints") or []) if m]
                        mp = mps[0] if mps else ""
                    if mp:
                        to_umount.append((str(ch.get("path") or ""), mp))
            for p_path, mp in to_umount:
                ok_u, msg_u = unmount_usb_partition({"part_path": p_path, "mountpoint": mp, "name": label}, dry_run=False)
                if not ok_u:
                    return (False, f"Éjection annulée ({p_path}) : {msg_u}")
        except json.JSONDecodeError:
            pass

    if shutil.which("udisksctl"):
        rc_p, _o, e_p = _run_cmd(["udisksctl", "power-off", "-b", disk], timeout=15.0)
        if rc_p == 0:
            return (True, f"{label} éjectée en toute sécurité — tu peux la retirer.")
        return (False, f"Échec éjection : {e_p.strip()[:140]}")

    if shutil.which("eject"):
        _run_cmd(["sudo", "-n", "eject", disk], timeout=10.0)
    del_path = f"/sys/block/{disk_name}/device/delete"
    if Path(del_path).exists():
        rc_d, _o, e_d = _run_cmd(["sudo", "-n", "tee", del_path], timeout=5.0, input_text="1\n")
        if rc_d != 0:
            return (False, f"Échec détachement noyau : {e_d.strip()[:120]}")
    return (True, f"{label} éjectée en toute sécurité — tu peux la retirer.")


def open_mountpoint(mountpoint: str, dry_run: bool = False) -> Tuple[bool, str]:
    mp = (mountpoint or "").strip()
    if not mp:
        return (False, "Clé non montée.")
    if dry_run:
        return (True, f"DRY-RUN : ouvrir {mp}")
    if not Path(mp).is_dir():
        return (False, f"Dossier introuvable : {mp}")
    if shutil.which("xdg-open"):
        try:
            subprocess.Popen(["xdg-open", mp], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            return (True, f"Ouverture de {mp}")
        except OSError:
            pass
    if shutil.which("kitty"):
        try:
            subprocess.Popen(["kitty", "--directory", mp], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            return (True, f"Ouverture dans Kitty : {mp}")
        except OSError as exc:
            return (False, str(exc))
    return (False, "Aucun explorateur ni terminal disponible.")


def toggle_usb_power_control(port: str, target_mode: str, dry_run: bool = False) -> Tuple[bool, str]:
    if not _SAFE_USB_PORT_RE.match(port or "") or target_mode not in ("on", "auto"):
        return (False, f"Port ou mode USB invalide ({port}, {target_mode}).")
    if dry_run:
        return (True, f"DRY-RUN : /sys/bus/usb/devices/{port}/power/control -> {target_mode}")
    ctrl_p = f"/sys/bus/usb/devices/{port}/power/control"
    if not Path(ctrl_p).exists():
        return (False, f"Port USB {port} absent.")
    rc, _o, err = _run_cmd(["sudo", "-n", "tee", ctrl_p], timeout=5.0, input_text=target_mode + "\n")
    if rc != 0:
        return (False, f"Échec réglage énergie USB : {err.strip()[:120]}")
    lbl = "toujours actif (on)" if target_mode == "on" else "économie auto (auto)"
    return (True, f"Port {port} : {lbl}")


def toggle_usb_authorized(port: str, enable: bool, allow_disconnect: bool = True, dry_run: bool = False) -> Tuple[bool, str]:
    if not _SAFE_USB_PORT_RE.match(port or ""):
        return (False, f"Port USB invalide : {port}")
    if not enable and not allow_disconnect:
        return (False, "Déconnexion désactivée pour ce périphérique.")
    if not enable and _is_usb_port_hid(port):
        return (False, "Sécurité : coupure bloquée sur clavier/souris HID.")
    val = "1" if enable else "0"
    if dry_run:
        return (True, f"DRY-RUN : /sys/bus/usb/devices/{port}/authorized -> {val}")
    auth_p = f"/sys/bus/usb/devices/{port}/authorized"
    if not Path(auth_p).exists():
        return (False, f"Port USB {port} absent.")
    rc, _o, err = _run_cmd(["sudo", "-n", "tee", auth_p], timeout=5.0, input_text=val + "\n")
    if rc != 0:
        return (False, f"Échec bascule port {port} : {err.strip()[:120]}")
    return (True, f"Port USB {port} {'réactivé' if enable else 'coupé matériellement'}.")


def reset_usb_device(port: str, dry_run: bool = False) -> Tuple[bool, str]:
    if not _SAFE_USB_PORT_RE.match(port or ""):
        return (False, f"Port USB invalide : {port}")
    if _is_usb_port_hid(port):
        return (False, "Sécurité : réinitialisation bloquée sur clavier/souris HID.")
    if dry_run:
        return (True, f"DRY-RUN : réinitialisation douce du port USB {port}")
    ok_off, msg_off = toggle_usb_authorized(port, False, allow_disconnect=True, dry_run=False)
    if not ok_off:
        return (False, msg_off)
    time.sleep(0.3)
    return toggle_usb_authorized(port, True, allow_disconnect=True, dry_run=False)


def test_camera(video_dev: str, dry_run: bool = False) -> Tuple[bool, str]:
    if not _SAFE_VIDEO_DEV_RE.match(video_dev or ""):
        return (False, f"Périphérique vidéo invalide : {video_dev}")
    if dry_run:
        return (True, f"DRY-RUN : aperçu caméra {video_dev}")
    if not shutil.which("mpv"):
        return (False, "mpv absent pour l'aperçu caméra.")
    try:
        subprocess.Popen(
            ["mpv", "--title=Project_K · Caméra", "--profile=low-latency", "--untimed", f"av://v4l2:{video_dev}"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return (True, f"Aperçu caméra lancé ({video_dev}).")
    except OSError as exc:
        return (False, str(exc))


def set_audio_default(direction: str, name: str, dry_run: bool = False) -> Tuple[bool, str]:
    if direction not in ("sink", "source") or not name:
        return (False, "Périphérique audio invalide.")
    sub = "set-default-sink" if direction == "sink" else "set-default-source"
    if dry_run:
        return (True, f"DRY-RUN : pactl {sub} {name}")
    rc, _o, err = _run_cmd(["pactl", sub, name], timeout=4.0)
    return (rc == 0, f"{name} défini par défaut." if rc == 0 else err.strip()[:120])


def toggle_audio_mute(direction: str, name: str, dry_run: bool = False) -> Tuple[bool, str]:
    if direction not in ("sink", "source") or not name:
        return (False, "Périphérique audio invalide.")
    sub = "set-sink-mute" if direction == "sink" else "set-source-mute"
    if dry_run:
        return (True, f"DRY-RUN : pactl {sub} {name} toggle")
    rc, _o, err = _run_cmd(["pactl", sub, name, "toggle"], timeout=4.0)
    return (rc == 0, "Muet basculé." if rc == 0 else err.strip()[:120])


def toggle_network_device(dev: str, connected: bool, dry_run: bool = False) -> Tuple[bool, str]:
    if not _SAFE_IFACE_RE.match(dev or ""):
        return (False, f"Interface réseau invalide : {dev}")
    op = "disconnect" if connected else "connect"
    if dry_run:
        return (True, f"DRY-RUN : nmcli dev {op} {dev}")
    rc, _o, err = _run_cmd(["nmcli", "dev", op, dev], timeout=10.0)
    return (rc == 0, f"Interface {dev} {'déconnectée' if connected else 'connectée'}." if rc == 0 else err.strip()[:120])


def toggle_bt_device(mac: str, connected: bool, dry_run: bool = False) -> Tuple[bool, str]:
    if not _SAFE_MAC_RE.match(mac or ""):
        return (False, f"Adresse Bluetooth invalide : {mac}")
    op = "disconnect" if connected else "connect"
    if dry_run:
        return (True, f"DRY-RUN : bluetoothctl {op} {mac}")
    rc, _o, err = _run_cmd(["bluetoothctl", op, mac], timeout=10.0)
    return (rc == 0, f"Bluetooth {mac} {'déconnecté' if connected else 'connecté'}." if rc == 0 else err.strip()[:120])


def run_device_action(entry: Dict[str, Any], action: str, dry_run: bool = False) -> Tuple[bool, str]:
    """Dispatch unifié des actions contextuelles sur un périphérique."""
    if action == "mount":
        return mount_usb_partition(entry, dry_run=dry_run)
    if action == "unmount":
        return unmount_usb_partition(entry, dry_run=dry_run)
    if action == "eject":
        return eject_usb_disk(entry, dry_run=dry_run)
    if action == "open":
        return open_mountpoint(str(entry.get("mountpoint") or ""), dry_run=dry_run)
    if action == "toggle_usb_power":
        cur = str(entry.get("power_control") or "on")
        nxt = "auto" if cur == "on" else "on"
        return toggle_usb_power_control(str(entry.get("usb_port") or ""), nxt, dry_run=dry_run)
    if action == "toggle_usb_authorized":
        if entry.get("hid_protected"):
            return (False, "Sécurité : coupure bloquée sur clavier/souris HID.")
        cur_auth = bool(entry.get("authorized", True))
        return toggle_usb_authorized(str(entry.get("usb_port") or ""), not cur_auth, allow_disconnect=True, dry_run=dry_run)
    if action == "reset_usb_device":
        if entry.get("hid_protected"):
            return (False, "Sécurité : réinitialisation bloquée sur clavier/souris HID.")
        return reset_usb_device(str(entry.get("usb_port") or ""), dry_run=dry_run)
    if action == "test_camera":
        return test_camera(str(entry.get("video_dev") or ""), dry_run=dry_run)
    if action == "set_audio_default":
        return set_audio_default(str(entry.get("audio_direction") or ""), str(entry.get("audio_name") or ""), dry_run=dry_run)
    if action == "toggle_audio_mute":
        return toggle_audio_mute(str(entry.get("audio_direction") or ""), str(entry.get("audio_name") or ""), dry_run=dry_run)
    if action == "toggle_net_dev":
        return toggle_network_device(str(entry.get("net_dev") or ""), bool(entry.get("connected")), dry_run=dry_run)
    if action == "toggle_bt_device":
        return toggle_bt_device(str(entry.get("bt_mac") or ""), bool(entry.get("connected")), dry_run=dry_run)
    return (False, f"Action non reconnue : {action}")


def _run_self_test() -> int:
    assert format_bytes(512) == "512 o"
    assert format_bytes(2048) == "2,0 Ko"
    assert format_bytes(5 * 1024**3) == "5,0 Go"
    devs = list_all_devices(dry_run=True)
    cats = Counter(d["category"] for d in devs)
    assert cats["usb_storage"] >= 2 and cats["camera"] >= 1 and cats["disk"] >= 1
    assert not mount_usb_partition({"part_path": "/dev/nvme0n1p2"}, dry_run=True)[0]
    assert not eject_usb_disk({"disk_path": "/dev/nvme0n1"}, dry_run=True)[0]
    assert not toggle_usb_authorized("../etc", False, dry_run=True)[0]
    usb_mounted = next(d for d in devs if d["category"] == "usb_storage" and d["mountpoint"])
    assert run_device_action(usb_mounted, "eject", dry_run=True)[0]
    assert run_device_action(usb_mounted, "unmount", dry_run=True)[0]
    assert run_device_action(usb_mounted, "open", dry_run=True)[0]
    print("DEVICES-MANAGER SELF-TEST OK")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Project_K — Gestionnaire des périphériques & clés USB")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return _run_self_test()
    devs = list_all_devices()
    cats = Counter(d["category"] for d in devs)
    print(f"Périphériques détectés : {len(devs)} — {dict(cats)}")
    for d in devs:
        print(f"  [{CATEGORY_LABELS.get(d['category'], d['category'])}] {d['name']} ({d['status']}) | actions={d['actions']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
