#!/usr/bin/env python3
"""
Project_K — Utilitaires Système (Wi-Fi, Son, Partage de connexion, Bluetooth, Batterie).
Utilisé par le HUD Cyberpunk (`overlay-os/hud/pk-hud.py`) et la barre rétractable (`overlay-os/bar/pk-bar.py`).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
from typing import Any, Dict, List, Optional, Tuple


def _run_cmd(cmd: list[str], timeout: float = 3.0) -> Tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout or p.stderr or "").strip()
    except Exception as exc:
        return 1, str(exc)


# ── Batterie & CPU/RAM rapides ────────────────────────────────────────
def get_battery() -> Dict[str, Any]:
    base = Path("/sys/class/power_supply")
    if base.exists():
        for entry in sorted(base.iterdir()):
            cap = entry / "capacity"
            st = entry / "status"
            if cap.exists():
                try:
                    pct = int(cap.read_text(encoding="utf-8").strip())
                    status = st.read_text(encoding="utf-8").strip() if st.exists() else "AC"
                    return {"present": True, "percent": pct, "status": status, "label": f"{pct}%"}
                except Exception:
                    pass
    return {"present": False, "percent": 100, "status": "AC", "label": "AC"}


def get_ram_percent() -> int:
    try:
        info: Dict[str, int] = {}
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            for ln in f:
                parts = ln.split()
                if len(parts) >= 2:
                    info[parts[0].rstrip(":")] = int(parts[1])
        tot = max(1, info.get("MemTotal", 1))
        # Formule standard htop/free (exclut page-cache & buffers récupérables et Shmem tmpfs)
        free = info.get("MemFree", 0)
        buffers = info.get("Buffers", 0)
        cached = info.get("Cached", 0)
        srecl = info.get("SReclaimable", 0)
        used = max(0, tot - free - buffers - cached - srecl)
        return max(0, min(100, int(round((used / tot) * 100))))
    except OSError:
        return 0


# ── Son (wpctl -> pactl -> amixer) ────────────────────────────────────
_VOL_FALLBACK_PATH = Path.home() / ".config" / "project_k" / "volume_state.json"
_AUDIO_CFG_PATH = Path.home() / ".config" / "project_k" / "audio_settings.json"


def get_audio_settings(cfg_path: Optional[Path] = None) -> Dict[str, Any]:
    path = cfg_path or _AUDIO_CFG_PATH
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {
                "overamplification": bool(data.get("overamplification", False)),
                "balance": max(-1.0, min(1.0, float(data.get("balance", 0.0)))),
            }
    except Exception:
        pass
    return {"overamplification": False, "balance": 0.0}


def save_audio_settings(
    overamplification: Optional[bool] = None,
    balance: Optional[float] = None,
    cfg_path: Optional[Path] = None,
) -> Dict[str, Any]:
    path = cfg_path or _AUDIO_CFG_PATH
    cur = get_audio_settings(path)
    if overamplification is not None:
        cur["overamplification"] = bool(overamplification)
    if balance is not None:
        cur["balance"] = max(-1.0, min(1.0, round(float(balance), 2)))
    if cfg_path is None and os.environ.get("PROJECT_K_DRY_RUN") == "1":
        return cur
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(cur, indent=2), encoding="utf-8")
    except Exception:
        pass
    return cur


def _read_vol_fallback() -> Dict[str, Any]:
    try:
        data = json.loads(_VOL_FALLBACK_PATH.read_text(encoding="utf-8"))
        pct = max(0, min(150, int(data.get("percent", 70))))
        muted = bool(data.get("muted", False))
        return {"available": False, "percent": pct, "muted": muted, "label": "MUTE" if muted else f"{pct}%"}
    except Exception:
        return {"available": False, "percent": 70, "muted": False, "label": "70%"}


def _write_vol_fallback(pct: int, muted: bool) -> None:
    try:
        _VOL_FALLBACK_PATH.parent.mkdir(parents=True, exist_ok=True)
        _VOL_FALLBACK_PATH.write_text(json.dumps({"percent": pct, "muted": muted}), encoding="utf-8")
    except Exception:
        pass


def get_volume() -> Dict[str, Any]:
    if shutil.which("wpctl"):
        rc, out = _run_cmd(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"])
        if rc == 0:
            m = re.search(r"([0-9]+\.[0-9]+)", out)
            if m:
                pct = int(round(float(m.group(1)) * 100))
                muted = "[MUTED]" in out
                return {"available": True, "percent": pct, "muted": muted, "label": "MUTE" if muted else f"{pct}%"}
    if shutil.which("pactl"):
        rc, out = _run_cmd(["pactl", "get-sink-volume", "@DEFAULT_SINK@"])
        if rc == 0:
            m = re.search(r"(\d+)%", out)
            _, mout = _run_cmd(["pactl", "get-sink-mute", "@DEFAULT_SINK@"])
            muted = "yes" in mout.lower()
            if m:
                pct = int(m.group(1))
                return {"available": True, "percent": pct, "muted": muted, "label": "MUTE" if muted else f"{pct}%"}
    if shutil.which("amixer"):
        rc, out = _run_cmd(["amixer", "get", "Master"])
        if rc == 0:
            m = re.search(r"\[(\d+)%\]", out)
            muted = "[off]" in out
            if m:
                pct = int(m.group(1))
                return {"available": True, "percent": pct, "muted": muted, "label": "MUTE" if muted else f"{pct}%"}
    return _read_vol_fallback()


def set_volume(delta_or_pct: int, relative: bool = False, max_pct: Optional[int] = None) -> bool:
    cur = get_volume()
    if max_pct is None:
        max_pct = 150 if get_audio_settings().get("overamplification") else 100
    target = max(0, min(max_pct, (cur["percent"] + delta_or_pct) if relative else delta_or_pct))
    if os.environ.get("PROJECT_K_DRY_RUN") == "1":
        _write_vol_fallback(target, bool(cur.get("muted", False)))
        return True
    if shutil.which("wpctl"):
        limit_str = f"{max_pct / 100.0:.2f}"
        rc, _ = _run_cmd(["wpctl", "set-volume", "-l", limit_str, "@DEFAULT_AUDIO_SINK@", f"{target}%"])
        if rc == 0:
            return True
    if shutil.which("pactl"):
        rc, _ = _run_cmd(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{target}%"])
        if rc == 0:
            return True
    if shutil.which("amixer"):
        rc, _ = _run_cmd(["amixer", "set", "Master", f"{min(100, target)}%"])
        if rc == 0:
            return True
    _write_vol_fallback(target, bool(cur.get("muted", False)))
    return True


def toggle_mute() -> bool:
    if shutil.which("wpctl"):
        rc, _ = _run_cmd(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"])
        if rc == 0:
            return True
    if shutil.which("pactl"):
        rc, _ = _run_cmd(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "toggle"])
        if rc == 0:
            return True
    if shutil.which("amixer"):
        rc, _ = _run_cmd(["amixer", "set", "Master", "toggle"])
        if rc == 0:
            return True
    cur = _read_vol_fallback()
    _write_vol_fallback(int(cur["percent"]), not bool(cur["muted"]))
    return True


# ── Wi-Fi & Partage de connexion (nmcli) ──────────────────────────────
def get_wifi_state() -> Dict[str, Any]:
    if not shutil.which("nmcli"):
        net_base = Path("/sys/class/net")
        if net_base.exists():
            for iface in sorted(net_base.iterdir()):
                if iface.name == "lo":
                    continue
                try:
                    if (iface / "operstate").read_text(encoding="utf-8").strip() == "up":
                        return {"available": False, "enabled": True, "ssid": iface.name, "hotspot": False, "label": f"LAN ({iface.name})"}
                except OSError:
                    pass
        return {"available": False, "enabled": False, "ssid": "", "hotspot": False, "label": "N/A"}
    rc, rad = _run_cmd(["nmcli", "radio", "wifi"])
    enabled = rc == 0 and rad.strip().lower() == "enabled"
    ssid = ""
    hotspot = False
    if enabled:
        rc2, act = _run_cmd(["nmcli", "-t", "-f", "ACTIVE,SSID,MODE", "dev", "wifi"])
        if rc2 == 0:
            for ln in act.splitlines():
                parts = ln.split(":")
                if len(parts) >= 3 and parts[0] in ("yes", "oui"):
                    ssid = parts[1]
                    hotspot = parts[2].lower() == "ap"
                    break
        if not hotspot:
            _, cons = _run_cmd(["nmcli", "-t", "-f", "NAME,TYPE", "con", "show", "--active"])
            hotspot = "hotspot" in cons.lower()
    lbl = "HOTSPOT" if hotspot else (ssid or ("ON" if enabled else "OFF"))
    return {"available": True, "enabled": enabled, "ssid": ssid, "hotspot": hotspot, "label": lbl}


def toggle_wifi() -> Tuple[bool, str]:
    if not shutil.which("nmcli"):
        return False, "nmcli absent"
    st = get_wifi_state()
    target = "off" if st["enabled"] else "on"
    rc, out = _run_cmd(["nmcli", "radio", "wifi", target])
    return rc == 0, ("Wi-Fi " + target.upper()) if rc == 0 else out


def toggle_hotspot() -> Tuple[bool, str]:
    if not shutil.which("nmcli"):
        return False, "nmcli absent"
    st = get_wifi_state()
    if st["hotspot"]:
        rc, out = _run_cmd(["nmcli", "con", "down", "Hotspot"])
        return rc == 0, "Partage coupé" if rc == 0 else out
    rc_dev, devs = _run_cmd(["nmcli", "-t", "-f", "DEVICE,TYPE", "dev"])
    wifi_dev = ""
    if rc_dev == 0:
        for ln in devs.splitlines():
            d, _, t = ln.partition(":")
            if t == "wifi":
                wifi_dev = d
                break
    if not wifi_dev:
        return False, "aucune carte Wi-Fi"
    rc, out = _run_cmd(["nmcli", "dev", "wifi", "hotspot", "ifname", wifi_dev, "ssid", "Project_K_AP"], timeout=6.0)
    return rc == 0, "Hotspot actif" if rc == 0 else out


# ── Bluetooth (bluetoothctl) ──────────────────────────────────────────
def get_bluetooth_state() -> Dict[str, Any]:
    if not shutil.which("bluetoothctl"):
        return {"available": False, "powered": False, "label": "N/A"}
    rc, out = _run_cmd(["bluetoothctl", "show"])
    if rc != 0 or "No default controller" in out:
        return {"available": False, "powered": False, "label": "AUCUN"}
    powered = "Powered: yes" in out
    return {"available": True, "powered": powered, "label": "ON" if powered else "OFF"}


def toggle_bluetooth() -> Tuple[bool, str]:
    if not shutil.which("bluetoothctl"):
        return False, "bluetoothctl absent"
    st = get_bluetooth_state()
    if not st["available"]:
        return False, "aucun contrôleur BT"
    target = "off" if st["powered"] else "on"
    rc, out = _run_cmd(["bluetoothctl", "power", target])
    return rc == 0, ("Bluetooth " + target.upper()) if rc == 0 else out


def list_wifi_networks() -> list[Dict[str, Any]]:
    if not shutil.which("nmcli"):
        return []
    rc, out = _run_cmd(["nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY", "dev", "wifi", "list"], timeout=6.0)
    if rc != 0:
        return []
    nets: list[Dict[str, Any]] = []
    seen: set[str] = set()
    for ln in out.splitlines():
        parts = ln.split(":")
        if len(parts) < 4:
            continue
        in_use = parts[0].strip() == "*"
        ssid = parts[1].strip()
        if not ssid or ssid in seen:
            continue
        seen.add(ssid)
        try:
            sig = int(parts[2].strip())
        except ValueError:
            sig = 0
        sec = parts[3].strip() or "OPEN"
        nets.append({"active": in_use, "ssid": ssid, "signal": sig, "security": sec})
    nets.sort(key=lambda n: (not n["active"], -n["signal"], n["ssid"].lower()))
    return nets


def connect_wifi(ssid: str, password: str = "") -> Tuple[bool, str]:
    if not shutil.which("nmcli"):
        return False, "nmcli absent"
    cmd = ["nmcli", "dev", "wifi", "connect", ssid]
    if password:
        cmd += ["password", password]
    rc, out = _run_cmd(cmd, timeout=15.0)
    return rc == 0, (f"Connecté à {ssid}" if rc == 0 else (out or "échec connexion"))


def list_bluetooth_devices() -> list[Dict[str, Any]]:
    if not shutil.which("bluetoothctl"):
        return []
    rc, out = _run_cmd(["bluetoothctl", "devices"], timeout=4.0)
    if rc != 0:
        return []
    devs: list[Dict[str, Any]] = []
    for ln in out.splitlines():
        m = re.match(r"Device\s+([0-9A-Fa-f:]{17})\s+(.+)", ln.strip())
        if not m:
            continue
        mac, name = m.group(1), m.group(2).strip()
        _, info = _run_cmd(["bluetoothctl", "info", mac], timeout=2.0)
        devs.append(
            {
                "mac": mac,
                "name": name,
                "connected": "Connected: yes" in info,
                "paired": "Paired: yes" in info,
            }
        )
    return devs


def toggle_bluetooth_device(mac: str, currently_connected: bool) -> Tuple[bool, str]:
    if not shutil.which("bluetoothctl"):
        return False, "bluetoothctl absent"
    action = "disconnect" if currently_connected else "connect"
    rc, out = _run_cmd(["bluetoothctl", action, mac], timeout=8.0)
    return rc == 0, ("Déconnecté" if currently_connected else "Connecté") if rc == 0 else (out or "échec")


def _soft_brightness_path() -> Path:
    return Path.home() / ".cache" / "project_k" / "soft_brightness"


def get_brightness() -> Dict[str, Any]:
    base = Path("/sys/class/backlight")
    if base.exists():
        for dev in sorted(base.iterdir()):
            cur_p, max_p = dev / "brightness", dev / "max_brightness"
            if cur_p.exists() and max_p.exists():
                try:
                    cur = int(cur_p.read_text(encoding="utf-8").strip())
                    mx = max(1, int(max_p.read_text(encoding="utf-8").strip()))
                    return {"available": True, "percent": int(round(cur / mx * 100)), "backend": "hardware"}
                except Exception:
                    pass
    sbp = _soft_brightness_path()
    try:
        val = int(sbp.read_text(encoding="utf-8").strip())
        return {"available": True, "percent": max(20, min(100, val)), "backend": "software"}
    except Exception:
        pass
    return {"available": True, "percent": 100, "backend": "software"}


def set_brightness(delta_pct: int, absolute: bool = False) -> bool:
    if os.environ.get("PROJECT_K_DRY_RUN") == "1":
        cur = int(get_brightness().get("percent", 100))
        nxt = max(20, min(100, int(delta_pct) if absolute else cur + int(delta_pct)))
        sbp = _soft_brightness_path()
        sbp.parent.mkdir(parents=True, exist_ok=True)
        sbp.write_text(str(nxt), encoding="utf-8")
        return True
    if shutil.which("brightnessctl") and Path("/sys/class/backlight").exists() and any(Path("/sys/class/backlight").iterdir()):
        arg = f"{max(5, min(100, int(delta_pct)))}%" if absolute else (f"+{delta_pct}%" if delta_pct >= 0 else f"{abs(delta_pct)}%-")
        rc, _ = _run_cmd(["brightnessctl", "set", arg])
        if rc == 0:
            return True
    # Repli logiciel pour VM / écrans externes sans /sys/class/backlight
    cur = int(get_brightness().get("percent", 100))
    nxt = max(20, min(100, int(delta_pct) if absolute else cur + int(delta_pct)))
    sbp = _soft_brightness_path()
    try:
        sbp.parent.mkdir(parents=True, exist_ok=True)
        sbp.write_text(str(nxt), encoding="utf-8")
    except OSError:
        pass
    if shutil.which("hyprsunset"):
        subprocess.run(["pkill", "-x", "hyprsunset"], capture_output=True)
        if nxt < 100:
            subprocess.Popen(["hyprsunset", "-g", str(nxt)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    return True


_PORT_LABEL_FR: Dict[str, str] = {
    "Speakers": "Haut-parleurs",
    "Headphones": "Casque / Écouteurs",
    "Line Out": "Sortie ligne",
    "Line In": "Entrée ligne",
    "Internal Microphone": "Micro interne",
    "Headset Microphone": "Micro-casque",
    "Microphone": "Microphone",
    "HDMI / DisplayPort": "HDMI / DisplayPort",
}


def _parse_pactl_devices(text: str, default_name: str, skip_monitors: bool = False) -> List[Dict[str, Any]]:
    """Parse `pactl list sinks/sources` en exposant aussi chaque port (Haut-parleurs / Casque / Micro)."""
    blocks = re.split(r"(?m)^(?:Sink|Source)\s+#(\d+)\s*$", text or "")
    phys: List[Dict[str, Any]] = []
    monitors: List[Dict[str, Any]] = []
    i = 1
    while i + 1 < len(blocks):
        num_id = blocks[i].strip()
        body = blocks[i + 1]
        i += 2
        m_name = re.search(r"(?m)^\s*Name:\s*(.+)$", body)
        if not m_name:
            continue
        name = m_name.group(1).strip()
        m_desc = re.search(r"(?m)^\s*Description:\s*(.+)$", body)
        desc = m_desc.group(1).strip() if m_desc else name.replace("alsa_output.", "").replace("alsa_input.", "").replace(".", " ")
        m_ap = re.search(r"(?m)^\s*Active Port:\s*(.+)$", body)
        active_port = m_ap.group(1).strip() if m_ap else ""

        ports: List[Tuple[str, str, bool]] = []
        in_ports = False
        for ln in body.splitlines():
            stripped = ln.strip()
            if stripped == "Ports:":
                in_ports = True
                continue
            if in_ports:
                if not ln.startswith("\t\t") and not ln.startswith("                "):
                    break
                mp = re.match(r"^([^:\s]+):\s*(.+?)\s*\((.*)\)\s*$", stripped)
                if mp:
                    pid, pdesc, pmeta = mp.group(1).strip(), mp.group(2).strip(), mp.group(3).lower()
                    avail = "not available" not in pmeta
                    pdesc_fr = _PORT_LABEL_FR.get(pdesc, pdesc)
                    ports.append((pid, pdesc_fr, avail))

        is_mon = ".monitor" in name
        target = monitors if (skip_monitors and is_mon) else phys
        short_desc = desc.replace("Built-in Audio Analog Stereo", "Audio interne").strip() or desc

        if len(ports) >= 2:
            for pid, pdesc_fr, avail in ports:
                suf = "" if avail else " (débranché)"
                target.append(
                    {
                        "id": f"{name}::{pid}",
                        "device": name,
                        "port": pid,
                        "num_id": num_id,
                        "label": f"{pdesc_fr} — {short_desc}{suf}"[:56],
                        "available": avail,
                        "active": (name == default_name and pid == active_port),
                    }
                )
        else:
            port_id = ports[0][0] if ports else ""
            lbl = f"{ports[0][1]} — {short_desc}" if ports else short_desc
            target.append(
                {
                    "id": name,
                    "device": name,
                    "port": port_id,
                    "num_id": num_id,
                    "label": lbl[:56],
                    "available": ports[0][2] if ports else True,
                    "active": name == default_name,
                }
            )
    return phys if phys else monitors


def list_audio_sinks() -> List[Dict[str, Any]]:
    """Liste les périphériques et ports de sortie audio (Haut-parleurs, Casque, HDMI, Bluetooth)."""
    if shutil.which("pactl"):
        rc, default_out = _run_cmd(["pactl", "get-default-sink"])
        default_name = default_out.strip() if rc == 0 else ""
        rc_full, full_out = _run_cmd(["pactl", "list", "sinks"])
        if rc_full == 0 and full_out:
            parsed = _parse_pactl_devices(full_out, default_name, skip_monitors=False)
            if parsed:
                return parsed
        rc2, out = _run_cmd(["pactl", "list", "short", "sinks"])
        if rc2 == 0 and out:
            sinks: List[Dict[str, Any]] = []
            for line in out.splitlines():
                parts = line.split("\t")
                if len(parts) >= 2:
                    sid, name = parts[0].strip(), parts[1].strip()
                    sinks.append(
                        {
                            "id": name,
                            "device": name,
                            "port": "",
                            "num_id": sid,
                            "label": name.replace("alsa_output.", "").replace(".", " ")[:44],
                            "active": name == default_name,
                        }
                    )
            return sinks
    return []


def set_default_audio_sink(sink_id: str) -> Tuple[bool, str]:
    dev, port = (sink_id.split("::", 1) + [""])[:2]
    dev = dev.strip()
    port = port.strip()
    if shutil.which("pactl"):
        rc, out = _run_cmd(["pactl", "set-default-sink", dev])
        ok = rc == 0
        if port:
            rc_p, out_p = _run_cmd(["pactl", "set-sink-port", dev, port])
            ok = ok and (rc_p == 0)
            if rc_p != 0 and not out:
                out = out_p
        if ok:
            rc_si, si_out = _run_cmd(["pactl", "list", "short", "sink-inputs"])
            if rc_si == 0 and si_out:
                for line in si_out.splitlines():
                    sid = line.split("\t", 1)[0].strip()
                    if sid.isdigit():
                        _run_cmd(["pactl", "move-sink-input", sid, dev])
        return ok, ("Sortie audio activée" if ok else (out or "échec"))
    if shutil.which("wpctl"):
        rc, out = _run_cmd(["wpctl", "set-default", dev])
        return rc == 0, ("Sortie audio activée" if rc == 0 else (out or "échec"))
    return False, "pactl/wpctl absent"


def set_audio_balance(balance: float) -> bool:
    """Règle la balance gauche/droite (-1.0 = gauche, 0.0 = centre, +1.0 = droite)."""
    bal = max(-1.0, min(1.0, float(balance)))
    save_audio_settings(balance=bal)
    if os.environ.get("PROJECT_K_DRY_RUN") == "1":
        return True
    base = max(10, int(get_volume().get("percent", 70)))
    left_pct = int(round(base * (1.0 - max(0.0, bal))))
    right_pct = int(round(base * (1.0 + min(0.0, bal))))
    if shutil.which("pactl"):
        rc, _ = _run_cmd(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{left_pct}%", f"{right_pct}%"])
        if rc == 0:
            return True
    if shutil.which("amixer"):
        rc, _ = _run_cmd(["amixer", "set", "Master", f"{left_pct}%,{right_pct}%"])
        if rc == 0:
            return True
    return False


def test_audio_output() -> Tuple[bool, str]:
    """Joue un bref signal de test non-bloquant sur la sortie audio active."""
    if os.environ.get("PROJECT_K_DRY_RUN") == "1":
        return True, "Test audio simulé (dry-run)"
    sound_file = None
    for cand in (
        "/usr/share/sounds/freedesktop/stereo/bell.oga",
        "/usr/share/sounds/freedesktop/stereo/message.oga",
        "/usr/share/sounds/alsa/Front_Center.wav",
    ):
        if Path(cand).is_file():
            sound_file = cand
            break
    if sound_file and shutil.which("paplay"):
        subprocess.Popen(["paplay", sound_file], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True, "Signal test lancé (paplay)"
    if shutil.which("canberra-gtk-play"):
        subprocess.Popen(["canberra-gtk-play", "-i", "bell"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True, "Signal test lancé (canberra)"
    if shutil.which("speaker-test"):
        subprocess.Popen(["speaker-test", "-t", "sine", "-f", "440", "-l", "1"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True, "Signal test 440Hz lancé"
    if shutil.which("gst-launch-1.0"):
        subprocess.Popen(
            ["gst-launch-1.0", "audiotestsrc", "num-buffers=20", "freq=440", "!", "autoaudiosink"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True, "Signal test GStreamer lancé"
    return False, "Aucun utilitaire audio (paplay/speaker-test)"


def list_audio_sources() -> List[Dict[str, Any]]:
    """Liste les périphériques et ports d'entrée microphone (PulseAudio/PipeWire)."""
    if shutil.which("pactl"):
        rc, default_out = _run_cmd(["pactl", "get-default-source"])
        default_name = default_out.strip() if rc == 0 else ""
        rc_full, full_out = _run_cmd(["pactl", "list", "sources"])
        if rc_full == 0 and full_out:
            parsed = _parse_pactl_devices(full_out, default_name, skip_monitors=True)
            if parsed:
                return parsed
        rc2, out = _run_cmd(["pactl", "list", "short", "sources"])
        if rc2 == 0 and out:
            phys: List[Dict[str, Any]] = []
            monitors: List[Dict[str, Any]] = []
            for line in out.splitlines():
                parts = line.split("\t")
                if len(parts) >= 2:
                    sid, name = parts[0].strip(), parts[1].strip()
                    item = {
                        "id": name,
                        "device": name,
                        "port": "",
                        "num_id": sid,
                        "label": name.replace("alsa_input.", "").replace(".", " ")[:44],
                        "active": name == default_name,
                    }
                    if ".monitor" in name:
                        monitors.append(item)
                    else:
                        phys.append(item)
            return phys if phys else monitors
    return []


def set_default_audio_source(source_id: str) -> Tuple[bool, str]:
    dev, port = (source_id.split("::", 1) + [""])[:2]
    dev = dev.strip()
    port = port.strip()
    if shutil.which("pactl"):
        rc, out = _run_cmd(["pactl", "set-default-source", dev])
        ok = rc == 0
        if port:
            rc_p, out_p = _run_cmd(["pactl", "set-source-port", dev, port])
            ok = ok and (rc_p == 0)
            if rc_p != 0 and not out:
                out = out_p
        if ok:
            rc_so, so_out = _run_cmd(["pactl", "list", "short", "source-outputs"])
            if rc_so == 0 and so_out:
                for line in so_out.splitlines():
                    sid = line.split("\t", 1)[0].strip()
                    if sid.isdigit():
                        _run_cmd(["pactl", "move-source-output", sid, dev])
        return ok, ("Micro activé" if ok else (out or "échec"))
    if shutil.which("wpctl"):
        rc, out = _run_cmd(["wpctl", "set-default", dev])
        return rc == 0, ("Micro activé" if rc == 0 else (out or "échec"))
    return False, "pactl/wpctl absent"


def get_mic_volume() -> Dict[str, Any]:
    if shutil.which("wpctl"):
        rc, out = _run_cmd(["wpctl", "get-volume", "@DEFAULT_AUDIO_SOURCE@"])
        if rc == 0:
            m = re.search(r"([0-9]+\.[0-9]+)", out)
            if m:
                pct = int(round(float(m.group(1)) * 100))
                muted = "[MUTED]" in out
                return {"available": True, "percent": pct, "muted": muted, "label": "MUTE" if muted else f"{pct}%"}
    if shutil.which("pactl"):
        rc, out = _run_cmd(["pactl", "get-source-volume", "@DEFAULT_SOURCE@"])
        if rc == 0:
            m = re.search(r"(\d+)%", out)
            _, mout = _run_cmd(["pactl", "get-source-mute", "@DEFAULT_SOURCE@"])
            muted = "yes" in mout.lower()
            if m:
                pct = int(m.group(1))
                return {"available": True, "percent": pct, "muted": muted, "label": "MUTE" if muted else f"{pct}%"}
    return {"available": False, "percent": 80, "muted": False, "label": "80%"}


def set_mic_volume(pct: int) -> bool:
    target = max(0, min(150, int(pct)))
    if os.environ.get("PROJECT_K_DRY_RUN") == "1":
        return True
    if shutil.which("wpctl"):
        rc, _ = _run_cmd(["wpctl", "set-volume", "-l", "1.50", "@DEFAULT_AUDIO_SOURCE@", f"{target}%"])
        if rc == 0:
            return True
    if shutil.which("pactl"):
        rc, _ = _run_cmd(["pactl", "set-source-volume", "@DEFAULT_SOURCE@", f"{target}%"])
        if rc == 0:
            return True
    return False


def toggle_mic_mute() -> bool:
    if os.environ.get("PROJECT_K_DRY_RUN") == "1":
        return True
    if shutil.which("wpctl"):
        rc, _ = _run_cmd(["wpctl", "set-mute", "@DEFAULT_AUDIO_SOURCE@", "toggle"])
        if rc == 0:
            return True
    if shutil.which("pactl"):
        rc, _ = _run_cmd(["pactl", "set-source-mute", "@DEFAULT_SOURCE@", "toggle"])
        if rc == 0:
            return True
    return False


def list_audio_streams() -> List[Dict[str, Any]]:
    """Liste les flux audio d'applications actives (`pactl list sink-inputs`)."""
    if not shutil.which("pactl"):
        return []
    rc, out = _run_cmd(["pactl", "list", "sink-inputs"], timeout=3.0)
    if rc != 0 or not out:
        return []
    streams: List[Dict[str, Any]] = []
    cur_id: Optional[str] = None
    cur_vol = 100
    cur_name = ""
    for line in out.splitlines():
        m_id = re.match(r"Sink Input #(\d+)", line.strip())
        if m_id:
            if cur_id is not None:
                streams.append({"id": cur_id, "name": cur_name or f"Flux #{cur_id}", "volume": cur_vol})
            cur_id = m_id.group(1)
            cur_vol = 100
            cur_name = ""
        elif "Volume:" in line:
            mv = re.search(r"(\d+)%", line)
            if mv:
                cur_vol = int(mv.group(1))
        elif "application.name =" in line:
            mn = re.search(r'application\.name\s*=\s*"([^"]+)"', line)
            if mn:
                cur_name = mn.group(1)
    if cur_id is not None:
        streams.append({"id": cur_id, "name": cur_name or f"Flux #{cur_id}", "volume": cur_vol})
    return streams


def set_stream_volume(stream_id: str, pct: int) -> Tuple[bool, str]:
    target = max(0, min(150, int(pct)))
    if not shutil.which("pactl"):
        return False, "pactl absent"
    rc, out = _run_cmd(["pactl", "set-sink-input-volume", str(stream_id), f"{target}%"])
    return rc == 0, (f"Flux #{stream_id} -> {target}%" if rc == 0 else out)


# ── Écrans Multi-Moniteurs, Cloner / Étendre & Partage d'écran ────────
_MONITORS_CFG_PATH = Path.home() / ".config" / "project_k" / "monitors.json"


def list_monitors() -> List[Dict[str, Any]]:
    """Liste les écrans connectés (Hyprland JSON -> xrandr -> DRM sysfs)."""
    if shutil.which("hyprctl") and os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        rc, out = _run_cmd(["hyprctl", "monitors", "-j"], timeout=2.5)
        if rc == 0 and out:
            try:
                raw = json.loads(out)
                mons: List[Dict[str, Any]] = []
                for m in raw:
                    mons.append(
                        {
                            "name": str(m.get("name", "HDMI-A-1")),
                            "description": str(m.get("description", "")),
                            "width": int(m.get("width", 1920)),
                            "height": int(m.get("height", 1080)),
                            "refresh": round(float(m.get("refreshRate", 60.0)), 2),
                            "scale": float(m.get("scale", 1.0)),
                            "transform": int(m.get("transform", 0)),
                            "focused": bool(m.get("focused", False)),
                        }
                    )
                if mons:
                    return mons
            except Exception:
                pass
    if shutil.which("xrandr"):
        rc, out = _run_cmd(["xrandr", "--query"], timeout=2.5)
        if rc == 0 and out:
            mons = []
            for line in out.splitlines():
                mx = re.match(r"^([A-Za-z0-9-]+)\s+connected(?:\s+(primary))?\s*(\d+)x(\d+)", line)
                if mx:
                    mons.append(
                        {
                            "name": mx.group(1),
                            "description": mx.group(1),
                            "width": int(mx.group(3)),
                            "height": int(mx.group(4)),
                            "refresh": 60.0,
                            "scale": 1.0,
                            "transform": 0,
                            "focused": bool(mx.group(2)),
                        }
                    )
            if mons:
                return mons
    drm = Path("/sys/class/drm")
    if drm.exists():
        mons = []
        for entry in sorted(drm.glob("card*-*")):
            st = entry / "status"
            try:
                if st.is_file() and st.read_text(encoding="utf-8").strip() == "connected":
                    name = entry.name.split("-", 1)[1] if "-" in entry.name else entry.name
                    mons.append(
                        {
                            "name": name,
                            "description": name,
                            "width": 1920,
                            "height": 1080,
                            "refresh": 60.0,
                            "scale": 1.0,
                            "transform": 0,
                            "focused": len(mons) == 0,
                        }
                    )
            except OSError:
                pass
        if mons:
            return mons
    return [
        {
            "name": "eDP-1",
            "description": "Écran intégré (virtuel)",
            "width": 1920,
            "height": 1080,
            "refresh": 60.0,
            "scale": 1.0,
            "transform": 0,
            "focused": True,
        }
    ]


def get_display_config(cfg_path: Optional[Path] = None) -> Dict[str, Any]:
    path = cfg_path or _MONITORS_CFG_PATH
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {
        "layout_mode": "extend-right",
        "primary": "",
        "secondary": "",
        "resolution": "preferred",
        "scale": 1.0,
        "transform": 0,
    }


def apply_display_config(
    layout_mode: str,
    primary: str,
    secondary: str = "",
    resolution: str = "preferred",
    scale: float = 1.0,
    transform: int = 0,
    cfg_path: Optional[Path] = None,
) -> Tuple[bool, str]:
    """Configure multi-écrans Hyprland/xrandr (extend-right/left/above, mirror, primary-only, secondary-only)."""
    valid_modes = ("extend-right", "extend-left", "extend-above", "mirror", "primary-only", "secondary-only")
    if layout_mode not in valid_modes:
        return False, f"disposition invalide : {layout_mode}"

    res_val = (resolution or "preferred").strip()
    sc_val = max(0.5, min(3.0, round(float(scale), 2)))
    tr_val = int(transform) % 8
    payload = {
        "layout_mode": layout_mode,
        "primary": primary,
        "secondary": secondary,
        "resolution": res_val,
        "scale": sc_val,
        "transform": tr_val,
    }
    path = cfg_path or _MONITORS_CFG_PATH
    if cfg_path is not None or os.environ.get("PROJECT_K_DRY_RUN") != "1":
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except Exception:
            pass

    if os.environ.get("PROJECT_K_DRY_RUN") == "1":
        return True, f"DRY-RUN écrans : {layout_mode} ({primary})"

    if shutil.which("hyprctl") and os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        rules: List[str] = []
        if layout_mode == "secondary-only" and secondary:
            rules.append(f"{primary},disable")
            rules.append(f"{secondary},{res_val},0x0,{sc_val},transform,{tr_val}")
        elif layout_mode == "primary-only":
            rules.append(f"{primary},{res_val},0x0,{sc_val},transform,{tr_val}")
            if secondary:
                rules.append(f"{secondary},disable")
        elif layout_mode == "mirror" and secondary:
            rules.append(f"{primary},{res_val},0x0,{sc_val},transform,{tr_val}")
            rules.append(f"{secondary},{res_val},auto,{sc_val},mirror,{primary}")
        elif secondary:
            pos_map = {"extend-right": "auto-right", "extend-left": "auto-left", "extend-above": "auto-up"}
            pos = pos_map.get(layout_mode, "auto-right")
            rules.append(f"{primary},{res_val},0x0,{sc_val},transform,{tr_val}")
            rules.append(f"{secondary},{res_val},{pos},{sc_val}")
        else:
            rules.append(f"{primary},{res_val},0x0,{sc_val},transform,{tr_val}")

        ok_all = True
        for rule in rules:
            rc, _ = _run_cmd(["hyprctl", "keyword", "monitor", rule])
            if rc != 0:
                ok_all = False
        return ok_all, f"Écrans appliqués : {layout_mode}"

    if shutil.which("xrandr") and os.environ.get("DISPLAY"):
        cmd = ["xrandr", "--output", primary, "--auto", "--primary"]
        if secondary:
            if layout_mode == "mirror":
                cmd += ["--output", secondary, "--auto", "--same-as", primary]
            elif layout_mode == "extend-left":
                cmd += ["--output", secondary, "--auto", "--left-of", primary]
            elif layout_mode == "extend-above":
                cmd += ["--output", secondary, "--auto", "--above", primary]
            elif layout_mode == "primary-only":
                cmd += ["--output", secondary, "--off"]
            elif layout_mode == "secondary-only":
                cmd = ["xrandr", "--output", primary, "--off", "--output", secondary, "--auto", "--primary"]
            else:
                cmd += ["--output", secondary, "--auto", "--right-of", primary]
        rc, out = _run_cmd(cmd, timeout=4.0)
        return rc == 0, (f"Écrans xrandr : {layout_mode}" if rc == 0 else out)

    return True, f"Config écrans enregistrée ({layout_mode})"


def restart_screenshare_portal() -> Tuple[bool, str]:
    """Redémarre les portails PipeWire/Wayland pour le partage d'écran (Discord, OBS, Zen)."""
    if os.environ.get("PROJECT_K_DRY_RUN") == "1":
        return True, "Portail partage d'écran réinitialisé (dry-run)"
    if shutil.which("systemctl"):
        _run_cmd(
            [
                "systemctl",
                "--user",
                "restart",
                "pipewire",
                "wireplumber",
                "xdg-desktop-portal-hyprland",
                "xdg-desktop-portal",
            ],
            timeout=6.0,
        )
        return True, "Portail partage d'écran Wayland/PipeWire prêt"
    return False, "systemctl indisponible"


# ── Souris, Pavé tactile & Délai de veille ────────────────────────────
_INPUT_CFG_PATH = Path.home() / ".config" / "project_k" / "input_settings.json"


def get_input_settings(cfg_path: Optional[Path] = None) -> Dict[str, Any]:
    path = cfg_path or _INPUT_CFG_PATH
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {
                "sensitivity": max(-1.0, min(1.0, float(data.get("sensitivity", 0.0)))),
                "accel_profile": str(data.get("accel_profile", "adaptive") or "adaptive"),
                "left_handed": bool(data.get("left_handed", False)),
                "natural_scroll": bool(data.get("natural_scroll", True)),
                "tap_to_click": bool(data.get("tap_to_click", True)),
            }
    except Exception:
        pass
    return {
        "sensitivity": 0.0,
        "accel_profile": "adaptive",
        "left_handed": False,
        "natural_scroll": True,
        "tap_to_click": True,
    }


def apply_input_settings(
    sensitivity: float,
    accel_profile: str,
    left_handed: bool,
    natural_scroll: bool,
    tap_to_click: bool,
    cfg_path: Optional[Path] = None,
) -> Tuple[bool, str]:
    sens = max(-1.0, min(1.0, round(float(sensitivity), 2)))
    prof = "flat" if accel_profile == "flat" else "adaptive"
    payload = {
        "sensitivity": sens,
        "accel_profile": prof,
        "left_handed": bool(left_handed),
        "natural_scroll": bool(natural_scroll),
        "tap_to_click": bool(tap_to_click),
    }
    path = cfg_path or _INPUT_CFG_PATH
    if cfg_path is not None or os.environ.get("PROJECT_K_DRY_RUN") != "1":
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except Exception:
            pass
    if os.environ.get("PROJECT_K_DRY_RUN") == "1":
        return True, f"DRY-RUN souris/pavé tactile (sens={sens})"
    if shutil.which("hyprctl") and os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        for kw, val in (
            ("input:sensitivity", str(sens)),
            ("input:accel_profile", prof),
            ("input:left_handed", "true" if left_handed else "false"),
            ("input:touchpad:natural_scroll", "true" if natural_scroll else "false"),
            ("input:touchpad:tap-to-click", "true" if tap_to_click else "false"),
        ):
            _run_cmd(["hyprctl", "keyword", kw, val])
    return True, f"Souris & pavé tactile appliqués (sens={sens:+.2f})"


def get_idle_timeout(conf_path: Optional[Path] = None) -> int:
    path = conf_path or (Path.home() / ".config" / "project_k" / "overlay-os" / "lock" / "hypridle.conf")
    try:
        txt = path.read_text(encoding="utf-8")
        if "# disabled" in txt.lower():
            return 0
        m = re.search(r"timeout\s*=\s*(\d+)", txt)
        if m:
            return max(1, int(round(int(m.group(1)) / 60)))
    except OSError:
        pass
    return 5


def set_idle_timeout(minutes: int, conf_path: Optional[Path] = None) -> Tuple[bool, str]:
    mins = max(0, int(minutes))
    path = conf_path or (Path.home() / ".config" / "project_k" / "overlay-os" / "lock" / "hypridle.conf")
    if os.environ.get("PROJECT_K_DRY_RUN") == "1":
        return True, ("Veille auto désactivée (dry-run)" if mins == 0 else f"Veille auto : {mins} min (dry-run)")
    path.parent.mkdir(parents=True, exist_ok=True)
    if mins == 0:
        content = "# Project_K — Hypridle (# disabled)\ngeneral {\n    lock_cmd = ~/.config/project_k/overlay-os/lock/lock.sh\n}\n"
        path.write_text(content, encoding="utf-8")
        subprocess.run(["pkill", "-x", "hypridle"], capture_output=True)
        return True, "Mise en veille / verrouillage auto : Jamais"
    lock_s = mins * 60
    dpms_s = lock_s * 2
    content = (
        "# Project_K — Configuration Hypridle\n"
        "general {\n"
        "    lock_cmd = ~/.config/project_k/overlay-os/lock/lock.sh\n"
        "    before_sleep_cmd = ~/.config/project_k/overlay-os/lock/lock.sh\n"
        "    after_sleep_cmd = hyprctl dispatch dpms on\n"
        "}\n\n"
        f"listener {{\n    timeout = {lock_s}\n    on-timeout = ~/.config/project_k/overlay-os/lock/lock.sh\n}}\n\n"
        f"listener {{\n    timeout = {dpms_s}\n    on-timeout = hyprctl dispatch dpms off\n    on-resume = hyprctl dispatch dpms on\n}}\n"
    )
    path.write_text(content, encoding="utf-8")
    subprocess.run(["pkill", "-x", "hypridle"], capture_output=True)
    if shutil.which("hypridle"):
        subprocess.Popen(["hypridle", "-c", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True, f"Verrouillage & veille : {mins} min"


def get_media_status() -> Dict[str, Any]:
    """État lecture média MPRIS via playerctl."""
    if not shutil.which("playerctl"):
        return {"available": False, "status": "Stopped", "title": ""}
    rc, status = _run_cmd(["playerctl", "status"])
    if rc != 0:
        return {"available": True, "status": "Stopped", "title": ""}
    _, title = _run_cmd(["playerctl", "metadata", "--format", "{{artist}} — {{title}}"])
    clean_title = title.strip(" —")
    return {"available": True, "status": status.strip(), "title": clean_title[:48]}


def media_control(action: str) -> bool:
    if action not in ("play-pause", "next", "previous", "stop"):
        return False
    if not shutil.which("playerctl"):
        return False
    rc, _ = _run_cmd(["playerctl", action])
    return rc == 0


def _pk_notify_rpc(payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Interroge rapidement le démon Project_K Notify sur sa socket UNIX (< 80 ms, sans fork)."""
    candidates: List[Path] = []
    env_sock = os.environ.get("PROJECT_K_NOTIFY_SOCK", "").strip()
    if env_sock:
        candidates.append(Path(os.path.expanduser(env_sock)).resolve())
    else:
        xdg = os.environ.get("XDG_RUNTIME_DIR", "").strip()
        if xdg:
            candidates.append(Path(xdg) / "project_k" / "notify.sock")
        candidates.append(Path(f"/run/user/{os.getuid()}") / "project_k" / "notify.sock")
        candidates.append(Path(f"/tmp/project_k_{os.getuid()}") / "notify.sock")

    for spath in candidates:
        if not spath.exists():
            continue
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as cli:
                cli.settimeout(0.08)
                cli.connect(str(spath))
                cli.sendall((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
                buf = b""
                while len(buf) < 65536:
                    chunk = cli.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                    if b"\n" in chunk:
                        break
                raw = buf.split(b"\n", 1)[0].decode("utf-8", errors="replace").strip()
                if raw:
                    parsed = json.loads(raw)
                    if isinstance(parsed, dict) and parsed.get("ok"):
                        return parsed
        except Exception:
            continue
    return None


def get_dnd_state() -> bool:
    """Retourne True si Project_K Notify (ou mako en repli) est en mode Ne Pas Déranger."""
    resp = _pk_notify_rpc({"action": "get_dnd"})
    if resp is not None:
        return bool(resp.get("dnd", False))
    if not shutil.which("makoctl"):
        return False
    rc, out = _run_cmd(["makoctl", "mode"])
    return rc == 0 and "do-not-disturb" in out.splitlines()


def toggle_dnd() -> bool:
    resp = _pk_notify_rpc({"action": "toggle_dnd"})
    if resp is not None:
        return bool(resp.get("dnd", False))
    if not shutil.which("makoctl"):
        return False
    active = get_dnd_state()
    flag = "-r" if active else "-a"
    _run_cmd(["makoctl", "mode", flag, "do-not-disturb"])
    return not active


POWER_PROFILE_PATH = Path.home() / ".config" / "project_k" / "power_profile.json"


def _power_profile_path() -> Path:
    env_p = os.environ.get("PROJECT_K_POWER_PROFILE_PATH", "").strip()
    if env_p:
        return Path(os.path.expanduser(env_p))
    return POWER_PROFILE_PATH


def get_power_profile() -> Dict[str, Any]:
    profiles = ["power-saver", "balanced", "performance"]
    pp = _power_profile_path()
    saved = ""
    try:
        if pp.exists():
            data = json.loads(pp.read_text(encoding="utf-8"))
            cand = str(data.get("active", "")).strip()
            if cand in profiles:
                saved = cand
    except Exception:
        pass
    hw_active = ""
    if not saved and shutil.which("powerprofilesctl") and os.environ.get("PROJECT_K_DRY_RUN") != "1":
        rc, out = _run_cmd(["powerprofilesctl", "get"])
        if rc == 0 and out.strip() in profiles:
            hw_active = out.strip()
    active = saved or hw_active or "balanced"
    return {
        "available": True,
        "active": active,
        "profiles": profiles,
        "has_daemon": bool(shutil.which("powerprofilesctl")),
    }


def set_power_profile(profile: str) -> Tuple[bool, str]:
    if profile not in ("power-saver", "balanced", "performance"):
        return False, "profil invalide"

    pp = _power_profile_path()
    try:
        pp.parent.mkdir(parents=True, exist_ok=True)
        pp.write_text(json.dumps({"active": profile}, indent=2), encoding="utf-8")
    except OSError as exc:
        return False, str(exc)

    if os.environ.get("PROJECT_K_DRY_RUN") == "1":
        labels = {
            "power-saver": "Éco (veille 2m, effets coupés, CPU bridé)",
            "balanced": "Équilibré (bureau normal, veille 10m)",
            "performance": "Performance MAX (effets & démons fond coupés)",
        }
        return True, f"Profil : {labels[profile]}"

    if shutil.which("powerprofilesctl"):
        _run_cmd(["powerprofilesctl", "set", profile])

    if shutil.which("cpupower"):
        gov = "powersave" if profile == "power-saver" else ("performance" if profile == "performance" else "schedutil")
        _run_cmd(["sudo", "-n", "cpupower", "frequency-set", "-g", gov])

    if profile == "power-saver":
        set_idle_timeout(2)
        if shutil.which("hyprctl") and os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
            _run_cmd(["hyprctl", "--batch", "keyword animations:enabled 0; keyword decoration:blur:enabled 0; keyword decoration:shadow:enabled 0"])
        wall_py = Path(__file__).resolve().parent.parent / "overlay-os" / "wallpaper" / "pk-wall.py"
        if wall_py.exists():
            subprocess.Popen([sys.executable, str(wall_py), "--mode", "black"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True, "ÉCO actif : veille 2 min, animations/blur coupés, fond noir 0 % GPU"

    if profile == "performance":
        set_idle_timeout(0)
        if shutil.which("hyprctl") and os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
            _run_cmd([
                "hyprctl",
                "--batch",
                "keyword animations:enabled 0; keyword decoration:blur:enabled 0; keyword decoration:shadow:enabled 0; keyword general:gaps_in 0; keyword general:gaps_out 0; keyword decoration:rounding 0",
            ])
        for pat in ("pk-wall.py --animated", "pk-wall.py --video", "pk-avatar.py", "pk-fx", "mpvpaper", "udiskie", "cliphist"):
            subprocess.run(["pkill", "-f", pat], capture_output=True)
        subprocess.run(["pkill", "-x", "hypridle"], capture_output=True)
        wall_py = Path(__file__).resolve().parent.parent / "overlay-os" / "wallpaper" / "pk-wall.py"
        if wall_py.exists():
            subprocess.Popen([sys.executable, str(wall_py), "--mode", "black"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True, "FULL PERF actif : zéro processus de fond, effets coupés, 100 % ressources aux apps actives"

    # balanced
    set_idle_timeout(10)
    if shutil.which("hyprctl") and os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        _run_cmd(["hyprctl", "reload"])
    wall_py = Path(__file__).resolve().parent.parent / "overlay-os" / "wallpaper" / "pk-wall.py"
    if wall_py.exists():
        subprocess.Popen([sys.executable, str(wall_py), "--apply"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    av_py = Path(__file__).resolve().parent.parent / "overlay-os" / "avatar" / "pk-avatar.py"
    if av_py.exists() and subprocess.run(["pgrep", "-f", "pk-avatar.py"], capture_output=True).returncode != 0:
        subprocess.Popen([sys.executable, str(av_py)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True, "ÉQUILIBRÉ actif : animations, veille 10 min et bureau rétablis"


DEFAULT_KEYBINDINGS: List[Dict[str, str]] = [
    {"id": "terminal", "label": "Terminal Kitty", "keys": "SUPER + T", "cmd": "sh -c 'd=\"$HOME/Home\"; [ -d \"$d\" ] || d=\"$HOME\"; exec kitty --config \"$HOME/.config/project_k/overlay-os/kitty/kitty.conf\" --directory \"$d\"'"},
    {"id": "launcher", "label": "Lanceur Wofi", "keys": "CTRL + space", "cmd": "wofi --conf ~/.config/project_k/overlay-os/wofi/config --style ~/.config/project_k/overlay-os/wofi/style.css"},
    {"id": "hub", "label": "Hub d'Applications", "keys": "SUPER + H", "cmd": "~/.local/bin/pkctl hub"},
    {"id": "agent", "label": "Agent IA Cyberpunk", "keys": "SUPER + G", "cmd": "~/.local/bin/pkctl agent"},
    {"id": "agent_voice", "label": "Agent IA (Dialogue vocal)", "keys": "SUPER + SHIFT + G", "cmd": "~/.local/bin/pkctl agent --voice"},
    {"id": "store", "label": "Finder IA d'Apps", "keys": "SUPER + I", "cmd": "~/.local/bin/pkctl store"},
    {"id": "settings", "label": "Paramètres OS", "keys": "SUPER + S", "cmd": "~/.local/bin/pkctl settings"},
    {"id": "net", "label": "Réseau & Bluetooth", "keys": "SUPER + N", "cmd": "~/.local/bin/pkctl net"},
    {"id": "audio", "label": "Panneau Audio", "keys": "SUPER + U", "cmd": "~/.local/bin/pkctl audio"},
    {"id": "displays", "label": "Écrans (Cloner / Étendre)", "keys": "SUPER + P", "cmd": "python3 ~/.config/project_k/overlay-os/settings/pk-settings.py --page displays"},
    {"id": "perf", "label": "Télémétrie Performances", "keys": "SUPER + SHIFT + P", "cmd": "~/.local/bin/pkctl perf"},
    {"id": "clipboard", "label": "Presse-papier", "keys": "SUPER + V", "cmd": "~/.config/project_k/overlay-os/clipboard/pk-clip.py"},
    {"id": "lock", "label": "Verrouiller la session", "keys": "SUPER + L", "cmd": "~/.config/project_k/overlay-os/lock/lock.sh"},
    {"id": "spatial3d", "label": "Second Cerveau 3D", "keys": "SUPER + SHIFT + 3", "cmd": "~/.local/bin/pkctl spatial3d"},
]


def _keybindings_path() -> Path:
    env_p = os.environ.get("PROJECT_K_KEYBINDS_PATH", "").strip()
    if env_p:
        return Path(os.path.expanduser(env_p))
    return Path.home() / ".config" / "project_k" / "keybindings.json"


def load_custom_keybindings() -> List[Dict[str, str]]:
    kp = _keybindings_path()
    overrides: Dict[str, str] = {}
    try:
        if kp.exists():
            data = json.loads(kp.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                overrides = {str(k): str(v).strip() for k, v in data.items() if str(v).strip()}
    except Exception:
        pass
    out: List[Dict[str, str]] = []
    for item in DEFAULT_KEYBINDINGS:
        rec = dict(item)
        if rec["id"] in overrides:
            rec["keys"] = overrides[rec["id"]]
        out.append(rec)
    return out


def save_custom_keybindings(mapping: Dict[str, str]) -> Tuple[bool, str]:
    kp = _keybindings_path()
    clean = {str(k): str(v).strip() for k, v in mapping.items() if str(v).strip()}
    try:
        kp.parent.mkdir(parents=True, exist_ok=True)
        kp.write_text(json.dumps(clean, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except OSError as exc:
        return False, str(exc)
    write_hypr_user_binds(clean)
    return True, "Raccourcis enregistrés & synchronisés"


def write_hypr_user_binds(overrides: Optional[Dict[str, str]] = None, out_dir: Optional[Path] = None) -> Path:
    target_dir = out_dir or (Path.home() / ".config" / "project_k" / "overlay-os")
    target_dir.mkdir(parents=True, exist_ok=True)
    conf_p = target_dir / "hyprland-user-binds.conf"
    lua_p = target_dir / "hyprland-user-binds.lua"
    entries = load_custom_keybindings() if overrides is None else [
        {**item, "keys": overrides.get(item["id"], item["keys"])} for item in DEFAULT_KEYBINDINGS
    ]
    conf_lines = ["# Project_K — Raccourcis personnalisés utilisateur (généré)"]
    lua_lines = ["-- Project_K — Raccourcis personnalisés utilisateur (généré)"]
    for rec in entries:
        keys = str(rec.get("keys") or "").strip()
        cmd = str(rec.get("cmd") or "").strip()
        if not keys or not cmd:
            continue
        parts = [p.strip() for p in keys.split("+") if p.strip()]
        if not parts:
            continue
        mods = " ".join(parts[:-1])
        key = parts[-1]
        conf_lines.append(f"bind = {mods}, {key}, exec, {cmd}")
        lua_key = " + ".join(parts)
        safe_cmd = cmd.replace("\\", "\\\\").replace('"', '\\"')
        lua_lines.append(f'hl.bind("{lua_key}", hl.dsp.exec_cmd("{safe_cmd}"))')
    conf_p.write_text("\n".join(conf_lines) + "\n", encoding="utf-8")
    lua_p.write_text("\n".join(lua_lines) + "\n", encoding="utf-8")
    if os.environ.get("PROJECT_K_DRY_RUN") != "1" and os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") and shutil.which("hyprctl"):
        _run_cmd(["hyprctl", "reload"])
    return conf_p


def scan_bluetooth(seconds: int = 3) -> bool:
    if not shutil.which("bluetoothctl"):
        return False
    rc, _ = _run_cmd(["bluetoothctl", "--timeout", str(max(1, seconds)), "scan", "on"], timeout=float(seconds + 2))
    return rc == 0


EDITION_PATH = Path.home() / ".config" / "project_k" / "edition.json"
VALID_EDITIONS = ("normal", "server")


def get_system_edition() -> Dict[str, Any]:
    import json

    try:
        if EDITION_PATH.exists():
            data = json.loads(EDITION_PATH.read_text(encoding="utf-8"))
            ed = str(data.get("edition", "normal")).lower()
            if ed == "gamer":
                ed = "normal"
            if ed in VALID_EDITIONS:
                return {
                    "edition": ed,
                    "tty_only": bool(data.get("tty_only", ed == "server")),
                    "steam": ed == "normal",
                    "configured": True,
                }
    except Exception:
        pass
    return {"edition": "normal", "tty_only": False, "steam": True, "configured": False}


def set_system_edition(edition: str, install_extras: bool = False) -> Tuple[bool, str]:
    import json

    ed = edition.strip().lower()
    if ed == "gamer":
        ed = "normal"
    if ed not in VALID_EDITIONS:
        return False, f"mode invalide : {edition}"
    payload = {
        "edition": ed,
        "tty_only": ed == "server",
        "steam": ed == "normal",
    }
    try:
        EDITION_PATH.parent.mkdir(parents=True, exist_ok=True)
        EDITION_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    except Exception as exc:
        return False, str(exc)

    return True, f"Mode activé : {ed.upper()}"
