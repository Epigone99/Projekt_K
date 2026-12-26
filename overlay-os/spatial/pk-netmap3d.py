#!/usr/bin/env python3
"""
Project_K — Map Réseau 3D & Trafic Extérieur (`overlay-os/spatial/pk-netmap3d.py`).
Cartographie 3D en 3 zones clairement séparées :
- **ZONE MOI** : PC local, applications actives (`Antigravity (Mon IA)`, `Discord`,
  `LiMusic`, `Zen Browser`…) et téléphones/appareils tagués `★ C'est à moi`.
- **ZONE AUTRES (LAN / Wi-Fi)** : voisins réseau, téléphones (même derrière un
  répéteur Wi-Fi à MAC partagée), PCs, TV, imprimantes.
- **ZONE EXTÉRIEUR (INTERNET)** : FAI / ASN de sortie et serveurs distants réels.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
import errno
import json
import math
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from typing import Any, Dict, List, Optional, Set, Tuple

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if not (PROJECT_ROOT / "app").is_dir():
    for cand in (Path.home() / "Projekt_K", Path.home() / "Project_k"):
        if (cand / "app").is_dir():
            PROJECT_ROOT = cand
            break
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.theme_engine import ThemeEngine, _hex_to_rgb  # noqa: E402

NETMAP_TITLE = "PROJECT_K // NETMAP 3D"

# Préfixes IEEE OUI publics (aucune adresse MAC personnelle complète)
OUI_VENDORS: Dict[str, str] = {
    # Box / Opérateurs / Répéteurs Wi-Fi
    "D0:5A:00": "Sagemcom / Box",
    "E0:69:95": "Sagemcom",
    "9C:97:26": "Sagemcom",
    "B8:26:6C": "Sagemcom",
    "D4:9C:DD": "Bouygues / Décodeur TV",
    "14:0C:76": "Freebox SAS",
    "68:A3:78": "Freebox SAS",
    "F4:CA:E5": "Freebox SAS",
    "34:8A:AE": "Orange / Livebox",
    "5C:33:8E": "Orange / Livebox",
    "A0:1B:29": "SFR / Box",
    "04:95:E6": "Tenda / Répéteur Wi-Fi",
    "C8:3A:35": "Tenda",
    "B0:BE:76": "TP-Link",
    "CC:32:E5": "TP-Link",
    "50:C7:BF": "TP-Link",
    "C0:25:E9": "TP-Link",
    "98:DA:C4": "TP-Link",
    "18:E8:29": "Ubiquiti",
    "78:8A:20": "Ubiquiti",
    "B4:FB:E4": "Ubiquiti",
    "20:4E:7F": "Netgear",
    "A0:40:A0": "Netgear",
    # Cartes mères / PC / GPU
    "D4:5D:64": "ASUS",
    "04:D4:C4": "ASUS",
    "2C:FD:A1": "ASUS",
    "18:31:BF": "ASUS",
    "30:9C:23": "MSI",
    "D8:CB:8A": "MSI",
    "00:D8:61": "MSI",
    "B4:2E:99": "Gigabyte",
    "70:85:C2": "ASRock",
    "3C:52:82": "HP",
    "18:60:24": "HP",
    "00:14:22": "Dell",
    "F8:B1:56": "Dell",
    "28:D2:44": "Lenovo",
    "54:EE:75": "Lenovo",
    # Puces réseau / Wi-Fi
    "00:1B:21": "Intel",
    "3C:97:0E": "Intel",
    "A4:34:D9": "Intel",
    "DC:71:96": "Intel",
    "00:E0:4C": "Realtek",
    "54:EF:33": "Realtek",
    # Mobiles / IoT / Imprimantes / Consoles / NAS
    "00:17:F2": "Apple",
    "3C:15:C2": "Apple",
    "A4:83:E7": "Apple",
    "F0:18:98": "Apple",
    "24:F5:AA": "Samsung",
    "5C:3C:27": "Samsung",
    "88:32:9B": "Samsung",
    "B8:27:EB": "Raspberry Pi",
    "DC:A6:32": "Raspberry Pi",
    "E4:5F:01": "Raspberry Pi",
    "24:0A:C4": "Espressif IoT",
    "30:AE:A4": "Espressif IoT",
    "A4:CF:12": "Espressif IoT",
    "54:60:09": "Google",
    "F4:F5:D8": "Google",
    "64:16:66": "Google Nest",
    "64:09:80": "Xiaomi",
    "28:6C:07": "Xiaomi",
    "84:BA:3B": "Canon",
    "00:D9:D1": "Sony PlayStation",
    "70:9E:29": "Sony PlayStation",
    "98:B6:E9": "Nintendo",
    "00:11:32": "Synology NAS",
    "90:09:D0": "Synology NAS",
    "E4:5D:37": "Valve / Steam",
    "00:E0:FC": "Huawei",
    "94:65:2D": "OnePlus",
    "A8:23:FE": "LG",
    "00:17:88": "Philips Hue",
}

FRIENDLY_APP_NAMES: Dict[str, str] = {
    "language_server": "Antigravity (Mon IA)",
    "antigravity": "Antigravity (Mon IA)",
    "antigravity-ide": "Antigravity (Mon IA)",
    "discord": "Discord",
    "limusic-app": "LiMusic",
    "limusic": "LiMusic",
    "zen-bin": "Zen Browser",
    "zen": "Zen Browser",
    "firefox": "Firefox",
    "firefox-bin": "Firefox",
    "steam": "Steam",
    "steamwebhelper": "Steam",
    "spotify": "Spotify",
    "code": "VS Code",
}

_PHONE_KW = (
    "huawei", "honor", "redmi", "xiaomi", "iphone", "ipad", "galaxy",
    "pixel", "android", "oneplus", "oppo", "realme", "poco", "moto", "phone",
)
_REPEATER_KW = ("tenda", "repeater", "extender", "mesh", "deco", "orbi", "eero")
_TV_KW = ("bouygtel", "chromecast", "appletv", "shield", "roku", "firetv", "smarttv", "tv")
_PRINTER_KW = ("canon", "epson", "brother", "brw", "printer", "ipp", "laserjet", "officejet")

_PING_TIME_RE = re.compile(r"time[=<]\s*([0-9]+(?:\.[0-9]+)?)\s*ms", re.I)
_PING_AVG_RE = re.compile(r"=\s*[0-9.]+/([0-9.]+)/[0-9.]+/[0-9.]+\s*ms", re.I)
_SS_PROC_RE = re.compile(r'users:\(\("([^"]+)"')
_IPV4_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")


# ── Persistance "Mes appareils" ───────────────────────────────────────────


def owned_devices_path() -> Path:
    env_p = os.environ.get("PROJECT_K_NETMAP_OWNED_PATH", "").strip()
    if env_p:
        return Path(os.path.expanduser(env_p))
    return Path.home() / ".config" / "project_k" / "netmap_owned.json"


def load_owned_keys() -> Set[str]:
    p = owned_devices_path()
    if not p.is_file():
        return set()
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            return {str(x).strip().lower() for x in raw if str(x).strip()}
        if isinstance(raw, dict):
            vals = raw.get("owned") or []
            if isinstance(vals, list):
                return {str(x).strip().lower() for x in vals if str(x).strip()}
    except Exception:
        pass
    return set()


def save_owned_keys(keys: Set[str]) -> None:
    p = owned_devices_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        payload = {"owned": sorted(k for k in keys if k)}
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(p)
    except Exception:
        pass


# ── Classifieurs OUI, MAC privée, apps et serveurs distants ───────────────


def lookup_oui_vendor(mac: str) -> str:
    clean = re.sub(r"[^0-9A-Fa-f]", "", mac or "").upper()
    if len(clean) < 6:
        return "Constructeur inconnu"
    prefix = f"{clean[0:2]}:{clean[2:4]}:{clean[4:6]}"
    return OUI_VENDORS.get(prefix, "Constructeur inconnu")


def is_private_random_mac(mac: str) -> bool:
    """Détecte une MAC aléatoire privée (bit local IEEE 802 = 0x02)."""
    clean = re.sub(r"[^0-9A-Fa-f]", "", mac or "").upper()
    if len(clean) < 2:
        return False
    try:
        return (int(clean[0:2], 16) & 0x02) != 0
    except ValueError:
        return False


def normalize_app_name(proc_name: str) -> str:
    raw = (proc_name or "").strip()
    if not raw:
        return "App active"
    low = raw.lower()
    if low in FRIENDLY_APP_NAMES:
        return FRIENDLY_APP_NAMES[low]
    for key, label in FRIENDLY_APP_NAMES.items():
        if key in low:
            return label
    return raw[:24]


def classify_remote_server(ip: str, rdns: str, app_labels: List[str]) -> Tuple[str, str]:
    """Classe un serveur Internet externe en `(label, organisation)`."""
    addr = (ip or "").strip().lower()
    apps_blob = " ".join(app_labels or []).lower()

    if addr.startswith("162.159."):
        return ("Discord Edge", "Cloudflare / Discord")
    if addr.startswith(("2001:4860:", "142.250.", "172.217.", "216.58.")):
        if "antigravity" in apps_blob:
            return ("Google / Gemini", "Google Cloud")
        if "limusic" in apps_blob:
            return ("YouTube / Google", "Google LLC")
        return ("Google Cloud", "Google LLC")
    if addr.startswith(("140.82.", "185.199.")):
        return ("GitHub", "GitHub / Microsoft")
    if addr.startswith(("1.1.1.", "1.0.0.")) or re.match(r"^104\.(1[6-9]|2\d|3[01])\.", addr):
        return ("Cloudflare", "Cloudflare Inc.")
    if addr.startswith("151.101."):
        return ("Fastly CDN", "Fastly")
    if addr.startswith(("34.", "35.")):
        return ("Google Cloud", "Google LLC")
    if addr.startswith(("13.", "52.", "54.")):
        return ("Amazon AWS", "Amazon.com")
    if addr.startswith(("20.", "40.", "51.")):
        return ("Microsoft Azure", "Microsoft Corp.")
    if rdns:
        short = ".".join(rdns.strip(".").split(".")[-2:])
        return (short[:24], "Externe")
    return (f"Serveur {addr[:20]}", "Externe")


def classify_device_role(
    kind: str,
    vendor: str,
    hostname: str,
    services: List[str],
    mac: str = "",
) -> str:
    if kind == "host":
        return "PC LOCAL"
    if kind == "my_app":
        return "MON APP"
    if kind == "gateway":
        return "ROUTEUR / BOX"
    if kind == "repeater":
        return "RÉPÉTEUR WI-FI"
    if kind == "dns":
        return "DNS"
    if kind == "wan":
        return "FAI / INTERNET"
    if kind == "remote":
        return "SERVEUR EXTÉRIEUR"

    host_low = (hostname or "").lower()
    blob = " ".join([vendor, hostname] + list(services or [])).lower()
    if any(k in host_low for k in _REPEATER_KW):
        return "RÉPÉTEUR WI-FI"
    if any(k in host_low for k in _PHONE_KW) or is_private_random_mac(mac):
        return "MOBILE / TÉLÉPHONE"
    if re.match(r"^a\d{2}-", host_low):
        return "MOBILE / TÉLÉPHONE"
    if any(k in blob for k in _PRINTER_KW):
        return "IMPRIMANTE"
    if any(k in blob for k in _TV_KW):
        return "TV / DÉCODEUR"
    if any(k in blob for k in _REPEATER_KW):
        return "RÉPÉTEUR WI-FI"
    if any(k in blob for k in ("sagemcom", "freebox", "livebox", "ubiquiti", "netgear", "router")):
        return "ROUTEUR / BOX"
    if any(k in blob for k in ("synology", "qnap", "nas", "smb", "nfs")):
        return "NAS / SERVEUR"
    if any(k in blob for k in ("asus", "msi", "gigabyte", "asrock", "dell", "lenovo", "hp", "intel", "realtek", "valve")):
        return "PC / WORKSTATION"
    return "APPAREIL LAN"


def measure_ping_ms(host: str, count: int = 1, timeout_s: int = 1) -> Optional[float]:
    target = (host or "").strip()
    if not target or not shutil.which("ping"):
        return None
    try:
        proc = subprocess.run(
            ["ping", "-n", "-c", str(max(1, count)), "-W", str(max(1, timeout_s)), target],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=max(2, count * timeout_s + 2),
            env=dict(os.environ, LC_ALL="C", LANGUAGE="C"),
            check=False,
        )
        out = proc.stdout or ""
        m_avg = _PING_AVG_RE.search(out)
        if m_avg:
            return round(float(m_avg.group(1)), 2)
        m_one = _PING_TIME_RE.search(out)
        if m_one:
            return round(float(m_one.group(1)), 2)
    except Exception:
        return None
    return None


_LIVE_TCP_PORTS = (62078, 80, 443, 445, 22, 8008)


def probe_host_live_ms(ip: str) -> Optional[float]:
    """Vérifie si un hôte LAN répond réellement (ICMP puis sonde TCP SYN-ACK/RST)."""
    target = (ip or "").strip()
    if not target:
        return None
    rtt = measure_ping_ms(target, count=1, timeout_s=1)
    if rtt is not None:
        return rtt
    if not _IPV4_RE.match(target):
        return None
    for port in _LIVE_TCP_PORTS:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(0.18)
        t0 = time.monotonic()
        try:
            rc = sock.connect_ex((target, port))
            if rc in (0, errno.ECONNREFUSED):
                return round(max(0.2, (time.monotonic() - t0) * 1000.0), 2)
        except OSError:
            pass
        finally:
            try:
                sock.close()
            except Exception:
                pass
    return None


def _run_json(cmd: List[str], timeout: float = 1.5) -> Any:
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=timeout,
            check=False,
        )
        if proc.returncode != 0 or not (proc.stdout or "").strip():
            return None
        return json.loads(proc.stdout)
    except Exception:
        return None


def _resolve_hostname_short(ip: str) -> str:
    if not ip:
        return ""
    try:
        old_to = socket.getdefaulttimeout()
        socket.setdefaulttimeout(0.35)
        try:
            host, _, _ = socket.gethostbyaddr(ip)
            return host.removesuffix(".lan").removesuffix(".local").split(".")[0][:30]
        finally:
            socket.setdefaulttimeout(old_to)
    except Exception:
        return ""


def _read_resolv_nameservers() -> List[str]:
    ns: List[str] = []
    p = Path("/etc/resolv.conf")
    if not p.is_file():
        return ns
    try:
        for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if line.startswith("nameserver "):
                val = line.split()[1].strip()
                if val and val not in ns:
                    ns.append(val)
    except Exception:
        pass
    return ns[:4]


def _browse_avahi_services(timeout_s: float = 1.4) -> Dict[str, Tuple[str, List[str]]]:
    out: Dict[str, Tuple[str, List[str]]] = {}
    if not shutil.which("avahi-browse"):
        return out
    try:
        proc = subprocess.run(
            ["avahi-browse", "-artp"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=timeout_s,
            check=False,
        )
        for line in (proc.stdout or "").splitlines():
            if not line.startswith("="):
                continue
            parts = line.split(";")
            if len(parts) < 8:
                continue
            svc_type = parts[4].strip()
            hostname = parts[6].strip().replace(".local", "")
            ip = parts[7].strip()
            if not _IPV4_RE.match(ip):
                continue
            cur_host, cur_svcs = out.get(ip, (hostname, []))
            if not cur_host and hostname:
                cur_host = hostname
            if svc_type and svc_type not in cur_svcs:
                cur_svcs.append(svc_type)
            out[ip] = (cur_host, cur_svcs[:5])
    except Exception:
        pass
    return out


def _warm_subnet_neighbors(local_ip: str, prefix_len: int) -> None:
    """Réveille téléphones et IoT sur le Wi-Fi (SSDP + mDNS + sondes UDP /24)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(0.15)
            ssdp = (
                b"M-SEARCH * HTTP/1.1\r\n"
                b"HOST:239.255.255.250:1900\r\n"
                b'MAN:"ssdp:discover"\r\nMX:1\r\nST:ssdp:all\r\n\r\n'
            )
            s.sendto(ssdp, ("239.255.255.250", 1900))
            s.sendto(b"\x00\x00\x00\x00\x00\x01\x00\x00\x00\x00\x00\x00\x09_services\x07_dns-sd\x04_udp\x05local\x00\x00\x0c\x00\x01", ("224.0.0.251", 5353))
    except Exception:
        pass

    if not _IPV4_RE.match(local_ip or "") or prefix_len < 24:
        return
    base = ".".join(local_ip.split(".")[:3])
    targets = [f"{base}.{i}" for i in range(1, 255) if f"{base}.{i}" != local_ip]
    deadline = time.monotonic() + 2.0

    def _probe(ip: str) -> None:
        if time.monotonic() > deadline:
            return
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.settimeout(0.05)
                sock.sendto(b"\x00", (ip, 5353))
        except Exception:
            pass

    with ThreadPoolExecutor(max_workers=64) as ex:
        list(ex.map(_probe, targets))
    time.sleep(0.45)


def _parse_neighbors(neigh_raw: Any, default_iface: str) -> Tuple[List[Dict[str, Any]], Set[str]]:
    """
    Parse `ip -j neigh` SANS fusionner deux IPv4 partageant la MAC d'un répéteur Wi-Fi.
    Retourne `(neighbors, proxy_macs)`.
    """
    if not isinstance(neigh_raw, list):
        return [], set()

    ipv4_by_ip: Dict[str, Dict[str, Any]] = {}
    ipv6_entries: List[Dict[str, Any]] = []
    mac_counts: Dict[str, int] = {}

    for entry in neigh_raw:
        if not isinstance(entry, dict):
            continue
        states = [str(s).upper() for s in (entry.get("state") or [])]
        if any(s in ("FAILED", "INCOMPLETE") for s in states):
            continue
        dst = str(entry.get("dst") or "").strip()
        dev = str(entry.get("dev") or default_iface).strip()
        mac = str(entry.get("lladdr") or "").upper()
        if not dst or dst.startswith("127.") or dst == "::1":
            continue
        state_txt = states[0] if states else "UNKNOWN"
        if ":" in dst:
            ipv6_entries.append({"ipv6": dst, "mac": mac, "dev": dev, "state": state_txt})
        else:
            prev = ipv4_by_ip.get(dst)
            if prev is None:
                ipv4_by_ip[dst] = {"ip": dst, "ipv6": "", "mac": mac, "dev": dev, "state": state_txt}
            else:
                if mac and not prev["mac"]:
                    prev["mac"] = mac
                if state_txt == "REACHABLE":
                    prev["state"] = "REACHABLE"

    for rec in ipv4_by_ip.values():
        mac = rec["mac"]
        if mac:
            mac_counts[mac] = mac_counts.get(mac, 0) + 1

    proxy_macs = {mac for mac, cnt in mac_counts.items() if cnt >= 2}

    # Attache IPv6 uniquement si la MAC correspond à un seul appareil IPv4 (évite les collisions de répéteur)
    mac_to_unique_v4 = {
        rec["mac"]: rec for rec in ipv4_by_ip.values() if rec["mac"] and mac_counts.get(rec["mac"], 0) == 1
    }
    for v6 in ipv6_entries:
        target = mac_to_unique_v4.get(v6["mac"])
        if target is not None and not target["ipv6"]:
            target["ipv6"] = v6["ipv6"]

    return list(ipv4_by_ip.values()), proxy_macs


def _is_node_owned(ip: str, label: str, owned_keys: Set[str]) -> bool:
    if ip and ip.lower() in owned_keys:
        return True
    if label and label.lower() in owned_keys:
        return True
    return False


# ── Scanner Topologie + Réseau Extérieur ──────────────────────────────────


class NetworkTopologyScanner:
    """Scanner réseau local + FAI/ASN + connexions externes, léger et asynchrone."""

    def __init__(self) -> None:
        self._last_netdev: Dict[str, Tuple[int, int, float]] = {}
        self._wan_cache: Tuple[float, Dict[str, Any]] = (0.0, {})
        self._ip_org_cache: Dict[str, Tuple[str, str]] = {}

    def read_throughput_kbps(self, iface: str) -> Tuple[float, float]:
        if not iface or not Path("/proc/net/dev").is_file():
            return 0.0, 0.0
        now = time.monotonic()
        try:
            for line in Path("/proc/net/dev").read_text(encoding="utf-8", errors="ignore").splitlines()[2:]:
                if ":" not in line:
                    continue
                name, rest = line.split(":", 1)
                if name.strip() != iface:
                    continue
                cols = rest.split()
                if len(cols) < 9:
                    break
                rx_b = int(cols[0])
                tx_b = int(cols[8])
                prev = self._last_netdev.get(iface)
                self._last_netdev[iface] = (rx_b, tx_b, now)
                if prev is None:
                    return 0.0, 0.0
                dt = max(0.05, now - prev[2])
                return (
                    round(max(0.0, (rx_b - prev[0]) / 1024.0 / dt), 1),
                    round(max(0.0, (tx_b - prev[1]) / 1024.0 / dt), 1),
                )
        except Exception:
            pass
        return 0.0, 0.0

    def _fetch_wan_meta(self) -> Dict[str, Any]:
        now = time.monotonic()
        if self._wan_cache[1] and (now - self._wan_cache[0]) < 300.0:
            return self._wan_cache[1]
        try:
            req = urllib.request.Request("https://ipwho.is/", headers={"User-Agent": "Project_K-NetMap3D/1.0"})
            with urllib.request.urlopen(req, timeout=1.8) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            if isinstance(data, dict) and data.get("success", True):
                conn = data.get("connection") or {}
                meta = {
                    "public_ip": str(data.get("ip") or ""),
                    "isp": str(conn.get("isp") or conn.get("org") or "FAI"),
                    "asn": f"AS{conn['asn']}" if conn.get("asn") else "",
                    "city": str(data.get("city") or ""),
                    "country_code": str(data.get("country_code") or ""),
                }
                self._wan_cache = (now, meta)
                return meta
        except Exception:
            pass
        return self._wan_cache[1] or {}

    def _fetch_ip_org(self, ip: str) -> Tuple[str, str]:
        if ip in self._ip_org_cache:
            return self._ip_org_cache[ip]
        if not _IPV4_RE.match(ip or ""):
            return ("", "")
        try:
            req = urllib.request.Request(f"https://ipwho.is/{ip}", headers={"User-Agent": "Project_K-NetMap3D/1.0"})
            with urllib.request.urlopen(req, timeout=1.2) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            if isinstance(data, dict) and data.get("success", True):
                conn = data.get("connection") or {}
                org = str(conn.get("org") or conn.get("isp") or "").strip()
                cc = str(data.get("country_code") or "").strip()
                res = (org[:28], cc)
                self._ip_org_cache[ip] = res
                return res
        except Exception:
            pass
        self._ip_org_cache[ip] = ("", "")
        return ("", "")

    def _synthetic_topology(self, owned_keys: Optional[Set[str]] = None) -> Dict[str, Any]:
        owned = owned_keys if owned_keys is not None else load_owned_keys()
        nodes: List[Dict[str, Any]] = [
            {
                "id": "host",
                "kind": "host",
                "owner": "me",
                "label": "project-k",
                "ip": "192.168.1.42",
                "ipv6": "fe80::1000",
                "mac": "00:1B:21:00:00:42",
                "vendor": "Intel",
                "role": "PC LOCAL",
                "state": "UP",
                "iface": "wlan0",
                "rtt_ms": 0.0,
                "services": ["WIFI"],
                "details": "Mon PC · Wi-Fi Démo · 82%",
            },
            {
                "id": "app_1",
                "kind": "my_app",
                "owner": "me",
                "label": "Antigravity (Mon IA)",
                "ip": "192.168.1.42",
                "ipv6": "",
                "mac": "",
                "vendor": "Application locale",
                "role": "MON APP",
                "state": "ESTAB",
                "iface": "wlan0",
                "rtt_ms": None,
                "services": ["443/tcp"],
                "details": "3 sockets établis",
            },
            {
                "id": "app_2",
                "kind": "my_app",
                "owner": "me",
                "label": "Discord",
                "ip": "192.168.1.42",
                "ipv6": "",
                "mac": "",
                "vendor": "Application locale",
                "role": "MON APP",
                "state": "ESTAB",
                "iface": "wlan0",
                "rtt_ms": None,
                "services": ["443/tcp", "443/udp"],
                "details": "2 sockets établis",
            },
            {
                "id": "app_3",
                "kind": "my_app",
                "owner": "me",
                "label": "LiMusic",
                "ip": "192.168.1.42",
                "ipv6": "",
                "mac": "",
                "vendor": "Application locale",
                "role": "MON APP",
                "state": "ESTAB",
                "iface": "wlan0",
                "rtt_ms": None,
                "services": ["443/tcp"],
                "details": "1 socket établi",
            },
            {
                "id": "gateway",
                "kind": "gateway",
                "owner": "infra",
                "label": "Box / Passerelle",
                "ip": "192.168.1.254",
                "ipv6": "fe80::254",
                "mac": "D0:5A:00:00:00:01",
                "vendor": "Sagemcom / Box",
                "role": "ROUTEUR / BOX",
                "state": "REACHABLE",
                "iface": "wlan0",
                "rtt_ms": 2.4,
                "services": ["DHCP", "DNS intégré"],
                "details": "Passerelle par défaut · DNS intégré",
            },
            {
                "id": "rep_1",
                "kind": "repeater",
                "owner": "infra",
                "label": "tenda-repeater",
                "ip": "192.168.1.66",
                "ipv6": "",
                "mac": "04:95:E6:00:00:01",
                "vendor": "Tenda / Répéteur Wi-Fi",
                "role": "RÉPÉTEUR WI-FI",
                "state": "REACHABLE",
                "iface": "wlan0",
                "rtt_ms": 3.1,
                "services": ["Mesh / Proxy ARP"],
                "details": "Relais Wi-Fi (MAC partagée)",
            },
            {
                "id": "lan_1",
                "kind": "lan",
                "owner": "me" if _is_node_owned("192.168.1.10", "workstation-lan", owned) else "other",
                "label": "workstation-lan",
                "ip": "192.168.1.10",
                "ipv6": "",
                "mac": "D4:5D:64:00:00:10",
                "vendor": "ASUS",
                "role": "PC / WORKSTATION",
                "state": "REACHABLE",
                "iface": "wlan0",
                "rtt_ms": 3.8,
                "services": ["ssh"],
                "details": "Voisin LAN actif",
            },
            {
                "id": "lan_2",
                "kind": "lan",
                "owner": "me" if _is_node_owned("192.168.1.68", "mon-telephone", owned) else "other",
                "label": "mon-telephone",
                "ip": "192.168.1.68",
                "ipv6": "",
                "mac": "E2:AD:91:00:00:68",
                "vendor": "Constructeur inconnu",
                "role": "MOBILE / TÉLÉPHONE",
                "state": "REACHABLE",
                "iface": "wlan0",
                "rtt_ms": 11.4,
                "services": [],
                "details": "Téléphone Wi-Fi (MAC privée)",
            },
            {
                "id": "lan_3",
                "kind": "lan",
                "owner": "me" if _is_node_owned("192.168.1.50", "nas-storage", owned) else "other",
                "label": "nas-storage",
                "ip": "192.168.1.50",
                "ipv6": "",
                "mac": "00:11:32:00:00:50",
                "vendor": "Synology NAS",
                "role": "NAS / SERVEUR",
                "state": "REACHABLE",
                "iface": "wlan0",
                "rtt_ms": 1.9,
                "services": ["smb", "https"],
                "details": "Stockage réseau local",
            },
            {
                "id": "lan_4",
                "kind": "lan",
                "owner": "me" if _is_node_owned("192.168.1.79", "autre-mobile", owned) else "other",
                "label": "autre-mobile",
                "ip": "192.168.1.79",
                "ipv6": "",
                "mac": "04:95:E6:00:00:01",
                "vendor": "Tenda / Répéteur Wi-Fi",
                "role": "MOBILE / TÉLÉPHONE",
                "state": "REACHABLE",
                "iface": "wlan0",
                "rtt_ms": 14.5,
                "online": True,
                "services": [],
                "details": "Via répéteur Wi-Fi",
            },
            {
                "id": "lan_5",
                "kind": "lan",
                "owner": "other",
                "label": "ancien-mobile",
                "ip": "192.168.1.91",
                "ipv6": "",
                "mac": "E2:AD:91:00:00:91",
                "vendor": "Constructeur inconnu",
                "role": "MOBILE / TÉLÉPHONE",
                "state": "STALE",
                "iface": "wlan0",
                "rtt_ms": None,
                "online": False,
                "services": [],
                "details": "Hors ligne / en veille",
            },
            {
                "id": "dns_1",
                "kind": "dns",
                "owner": "infra",
                "label": "DNS 1.1.1.1",
                "ip": "1.1.1.1",
                "ipv6": "",
                "mac": "",
                "vendor": "Cloudflare",
                "role": "DNS",
                "state": "ACTIVE",
                "iface": "wlan0",
                "rtt_ms": 9.8,
                "services": ["DNS"],
                "details": "Résolveur externe",
            },
            {
                "id": "wan",
                "kind": "wan",
                "owner": "external",
                "label": "FAI Demo · AS5410",
                "ip": "203.0.113.10",
                "ipv6": "",
                "mac": "",
                "vendor": "FAI Demo",
                "role": "FAI / INTERNET",
                "state": "ONLINE",
                "iface": "wlan0",
                "rtt_ms": 9.8,
                "services": ["WAN", "AS5410"],
                "details": "Sortie Internet publique (Démo)",
            },
            {
                "id": "rem_1",
                "kind": "remote",
                "owner": "external",
                "label": "Google / Gemini",
                "ip": "2001:4860:4846::",
                "ipv6": "",
                "mac": "",
                "vendor": "Google Cloud",
                "role": "SERVEUR EXTÉRIEUR",
                "state": "ONLINE",
                "iface": "wlan0",
                "rtt_ms": None,
                "services": ["443/tcp"],
                "details": "App : Antigravity (Mon IA)",
            },
            {
                "id": "rem_2",
                "kind": "remote",
                "owner": "external",
                "label": "Discord Edge",
                "ip": "162.159.133.234",
                "ipv6": "",
                "mac": "",
                "vendor": "Cloudflare / Discord",
                "role": "SERVEUR EXTÉRIEUR",
                "state": "ONLINE",
                "iface": "wlan0",
                "rtt_ms": None,
                "services": ["443/tcp", "443/udp"],
                "details": "App : Discord",
            },
            {
                "id": "rem_3",
                "kind": "remote",
                "owner": "external",
                "label": "GitHub",
                "ip": "140.82.121.4",
                "ipv6": "",
                "mac": "",
                "vendor": "GitHub / Microsoft",
                "role": "SERVEUR EXTÉRIEUR",
                "state": "ONLINE",
                "iface": "wlan0",
                "rtt_ms": None,
                "services": ["443/tcp"],
                "details": "Dépôt distant",
            },
        ]
        edges: List[Dict[str, Any]] = [
            {"src": "host", "dst": "gateway", "kind": "uplink", "rtt_ms": 2.4, "active": True},
            {"src": "host", "dst": "app_1", "kind": "my_app", "rtt_ms": None, "active": True},
            {"src": "host", "dst": "app_2", "kind": "my_app", "rtt_ms": None, "active": True},
            {"src": "host", "dst": "app_3", "kind": "my_app", "rtt_ms": None, "active": True},
            {"src": "gateway", "dst": "rep_1", "kind": "repeater", "rtt_ms": 3.1, "active": True},
            {"src": "gateway", "dst": "lan_1", "kind": "lan", "rtt_ms": 3.8, "active": True},
            {"src": "gateway", "dst": "lan_2", "kind": "lan", "rtt_ms": 11.4, "active": True},
            {"src": "gateway", "dst": "lan_3", "kind": "lan", "rtt_ms": 1.9, "active": True},
            {"src": "rep_1", "dst": "lan_4", "kind": "lan", "rtt_ms": 14.5, "active": True},
            {"src": "gateway", "dst": "lan_5", "kind": "lan", "rtt_ms": None, "active": False},
            {"src": "gateway", "dst": "dns_1", "kind": "dns", "rtt_ms": 9.8, "active": True},
            {"src": "gateway", "dst": "wan", "kind": "wan", "rtt_ms": 9.8, "active": True},
            {"src": "wan", "dst": "rem_1", "kind": "remote", "rtt_ms": None, "active": True},
            {"src": "wan", "dst": "rem_2", "kind": "remote", "rtt_ms": None, "active": True},
            {"src": "wan", "dst": "rem_3", "kind": "remote", "rtt_ms": None, "active": True},
            {"src": "app_1", "dst": "rem_1", "kind": "flow", "rtt_ms": None, "active": True},
            {"src": "app_2", "dst": "rem_2", "kind": "flow", "rtt_ms": None, "active": True},
            {"src": "app_3", "dst": "rem_1", "kind": "flow", "rtt_ms": None, "active": True},
        ]
        for nd in nodes:
            nd.setdefault("online", True)
        me_count = sum(1 for n in nodes if n["owner"] == "me")
        other_count = sum(1 for n in nodes if n["owner"] == "other")
        online_lan_count = sum(1 for n in nodes if n["kind"] == "lan" and n.get("online"))
        total_lan_count = sum(1 for n in nodes if n["kind"] == "lan")
        return {
            "scanned_at": datetime.now().strftime("%H:%M:%S"),
            "meta": {
                "iface": "wlan0",
                "cidr": "192.168.1.42/24",
                "local_ip": "192.168.1.42",
                "gateway": "192.168.1.254",
                "ssid": "Démo-LAN",
                "signal": 86,
                "rate": "866 Mbit/s",
                "freq": "5 GHz",
                "link_type": "wifi",
                "isp": "FAI Demo",
                "asn": "AS5410",
                "city": "",
                "device_count": 8,
                "me_count": me_count,
                "other_count": other_count,
                "external_count": 3,
                "online_lan_count": online_lan_count,
                "total_lan_count": total_lan_count,
                "wan_rtt_ms": 9.8,
                "synthetic": True,
            },
            "nodes": nodes,
            "edges": edges,
        }

    def scan(
        self,
        dry_run: bool = False,
        active_sweep: bool = False,
        owned_keys: Optional[Set[str]] = None,
    ) -> Dict[str, Any]:
        owned = owned_keys if owned_keys is not None else load_owned_keys()
        if dry_run or os.environ.get("PROJECT_K_DRY_RUN") == "1":
            return self._synthetic_topology(owned)

        routes = _run_json(["ip", "-j", "route", "show", "default"]) or []
        iface = ""
        gw_ip = ""
        prefsrc = ""
        if isinstance(routes, list) and routes:
            rt = routes[0]
            iface = str(rt.get("dev") or "")
            gw_ip = str(rt.get("gateway") or "")
            prefsrc = str(rt.get("prefsrc") or "")

        addrs = _run_json(["ip", "-j", "-4", "addr", "show", "up"]) or []
        local_ip = prefsrc
        prefix_len = 24
        if isinstance(addrs, list):
            for entry in addrs:
                if not isinstance(entry, dict):
                    continue
                ifname = str(entry.get("ifname") or "")
                if ifname == "lo":
                    continue
                if not iface:
                    iface = ifname
                if ifname != iface:
                    continue
                for ai in entry.get("addr_info") or []:
                    if ai.get("family") == "inet":
                        local_ip = str(ai.get("local") or local_ip)
                        prefix_len = int(ai.get("prefixlen") or 24)
                        break

        local_mac = ""
        links = _run_json(["ip", "-j", "link", "show", "up"]) or []
        if isinstance(links, list):
            for entry in links:
                if str(entry.get("ifname") or "") == iface:
                    local_mac = str(entry.get("address") or "").upper()
                    break

        ssid = ""
        signal = 0
        rate = ""
        freq = ""
        link_type = "ethernet" if iface.startswith(("en", "eth")) else ("wifi" if iface.startswith("wl") else "local")
        if link_type == "wifi" and shutil.which("nmcli"):
            try:
                nm_env = dict(os.environ, LC_ALL="C", LANGUAGE="C")
                proc = subprocess.run(
                    ["nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL,RATE,FREQ,SECURITY", "dev", "wifi", "list", "--rescan", "no"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    timeout=1.5,
                    env=nm_env,
                    check=False,
                )
                for line in (proc.stdout or "").splitlines():
                    if line.startswith(("yes:", "oui:")):
                        parts = line.split(":")
                        ssid = parts[1] if len(parts) > 1 else ""
                        signal = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
                        rate = parts[3] if len(parts) > 3 else ""
                        freq = parts[4] if len(parts) > 4 else ""
                        break
            except Exception:
                pass
        elif link_type == "ethernet" and iface:
            sp = Path(f"/sys/class/net/{iface}/speed")
            if sp.is_file():
                try:
                    spd = int(sp.read_text(encoding="utf-8").strip())
                    if spd > 0:
                        rate = f"{spd} Mbit/s"
                except Exception:
                    pass

        avahi_map: Dict[str, Tuple[str, List[str]]] = {}
        if active_sweep:
            if local_ip:
                _warm_subnet_neighbors(local_ip, prefix_len)
            avahi_map = _browse_avahi_services(timeout_s=1.4)

        neigh_raw = _run_json(["ip", "-j", "neigh", "show"]) or []
        neighbors, proxy_macs = _parse_neighbors(neigh_raw, iface)
        nameservers = _read_resolv_nameservers()
        gw_has_dns = bool(gw_ip and gw_ip in nameservers)
        ext_dns = [d for d in nameservers if d != gw_ip and _IPV4_RE.match(d)][:2]

        # Pings + sonde TCP live + rDNS + métadonnées WAN en parallèle
        lan_ipv4 = [str(n["ip"]) for n in neighbors if n["ip"] and n["ip"] != gw_ip and n["ip"] != local_ip][:48]
        wan_probe_ip = "1.1.1.1"
        infra_targets = [ip for ip in ([gw_ip, wan_probe_ip] + ext_dns) if ip]
        lan_set = set(lan_ipv4)
        ping_targets = [ip for ip in (infra_targets + lan_ipv4) if ip]
        seen_p: Set[str] = set()
        ping_targets = [ip for ip in ping_targets if not (ip in seen_p or seen_p.add(ip))]

        rtt_map: Dict[str, Optional[float]] = {}
        hostnames: Dict[str, str] = {}
        wan_meta: Dict[str, Any] = {}
        with ThreadPoolExecutor(max_workers=32) as ex:
            fut_wan = ex.submit(self._fetch_wan_meta)
            fut_ping = {
                ex.submit(probe_host_live_ms if ip in lan_set else measure_ping_ms, ip): ip
                for ip in ping_targets
            }
            fut_rdns = {ex.submit(_resolve_hostname_short, ip): ip for ip in lan_ipv4}
            for f in as_completed(fut_ping):
                ip = fut_ping[f]
                try:
                    rtt_map[ip] = f.result()
                except Exception:
                    rtt_map[ip] = None
            for f in as_completed(fut_rdns):
                ip = fut_rdns[f]
                try:
                    hostnames[ip] = f.result()
                except Exception:
                    hostnames[ip] = ""
            try:
                wan_meta = fut_wan.result(timeout=2.0) or {}
            except Exception:
                wan_meta = {}

        # ── Construction des nœuds ────────────────────────────────────────
        nodes: List[Dict[str, Any]] = []
        edges: List[Dict[str, Any]] = []

        local_hostname = socket.gethostname()[:28] or "project-k"
        nodes.append(
            {
                "id": "host",
                "kind": "host",
                "owner": "me",
                "label": local_hostname,
                "ip": local_ip or "127.0.0.1",
                "ipv6": "",
                "mac": local_mac,
                "vendor": lookup_oui_vendor(local_mac),
                "role": "PC LOCAL",
                "state": "UP",
                "iface": iface or "lo",
                "rtt_ms": 0.0,
                "online": True,
                "services": [link_type.upper()],
                "details": " · ".join(
                    p for p in ["Mon PC", ssid or link_type.upper(), f"{signal}%" if signal else "", rate, freq] if p
                ),
            }
        )

        # Passerelle / Box
        gw_mac, gw_ipv6, gw_state = "", "", "REACHABLE"
        for n in neighbors:
            if gw_ip and n["ip"] == gw_ip:
                gw_mac, gw_ipv6, gw_state = n["mac"], n["ipv6"], n["state"]
                break
        gw_rtt = rtt_map.get(gw_ip) if gw_ip else None
        if gw_ip:
            nodes.append(
                {
                    "id": "gateway",
                    "kind": "gateway",
                    "owner": "infra",
                    "label": "Passerelle / Box",
                    "ip": gw_ip,
                    "ipv6": gw_ipv6,
                    "mac": gw_mac,
                    "vendor": lookup_oui_vendor(gw_mac),
                    "role": "ROUTEUR / BOX",
                    "state": gw_state,
                    "iface": iface or "lo",
                    "rtt_ms": gw_rtt,
                    "online": (gw_rtt is not None or gw_state == "REACHABLE"),
                    "services": ["DHCP"] + (["DNS intégré"] if gw_has_dns else []),
                    "details": "Passerelle par défaut" + (" · DNS intégré" if gw_has_dns else ""),
                }
            )
            edges.append({"src": "host", "dst": "gateway", "kind": "uplink", "rtt_ms": gw_rtt, "active": True})

        # Identification des répéteurs Wi-Fi (MAC partagée par >= 2 IPv4)
        repeater_by_mac: Dict[str, str] = {}
        lan_items: List[Tuple[Dict[str, Any], str, List[str], str, str]] = []
        for n in neighbors:
            nip = str(n["ip"])
            if not nip or (gw_ip and nip == gw_ip) or (local_ip and nip == local_ip):
                continue
            av_host, av_svcs = avahi_map.get(nip, ("", []))
            hname = av_host or hostnames.get(nip, "")
            vendor = lookup_oui_vendor(n["mac"])
            role = classify_device_role("lan", vendor, hname, av_svcs, mac=n["mac"])
            lan_items.append((n, hname, av_svcs, vendor, role))

        rep_idx = 0
        for n, hname, av_svcs, vendor, role in lan_items:
            mac = n["mac"]
            if mac in proxy_macs and mac not in repeater_by_mac:
                hlow = hname.lower()
                if any(k in hlow for k in _REPEATER_KW) or (vendor != "Constructeur inconnu" and "répéteur" in vendor.lower()):
                    rep_idx += 1
                    rid = f"rep_{rep_idx}"
                    repeater_by_mac[mac] = rid

        # Second passage pour créer les nœuds répéteurs et LAN
        lan_count = 0
        rep_created: Set[str] = set()
        for n, hname, av_svcs, vendor, role in lan_items:
            nip = str(n["ip"])
            mac = n["mac"]
            nrtt = rtt_map.get(nip)
            is_online = nrtt is not None
            is_rep_node = False
            if mac in repeater_by_mac and repeater_by_mac[mac] not in rep_created:
                hlow = hname.lower()
                if any(k in hlow for k in _REPEATER_KW):
                    is_rep_node = True
            if is_rep_node:
                rid = repeater_by_mac[mac]
                rep_created.add(rid)
                nodes.append(
                    {
                        "id": rid,
                        "kind": "repeater",
                        "owner": "infra",
                        "label": (hname or vendor)[:26],
                        "ip": nip,
                        "ipv6": n["ipv6"],
                        "mac": mac,
                        "vendor": vendor,
                        "role": "RÉPÉTEUR WI-FI",
                        "state": n["state"],
                        "iface": n["dev"] or iface,
                        "rtt_ms": nrtt,
                        "online": is_online,
                        "services": av_svcs or ["Proxy ARP"],
                        "details": "Relais Wi-Fi (regroupe plusieurs appareils)",
                    }
                )
                edges.append({"src": "gateway" if gw_ip else "host", "dst": rid, "kind": "repeater", "rtt_ms": nrtt, "active": is_online})
                continue

            lan_count += 1
            nid = f"lan_{lan_count}"
            label = (hname or (vendor if vendor != "Constructeur inconnu" else f"Hôte {nip}"))[:26]
            owner = "me" if _is_node_owned(nip, label, owned) else "other"
            via_rep = mac in repeater_by_mac and repeater_by_mac[mac] in rep_created
            priv_note = " · MAC privée" if is_private_random_mac(mac) else ""
            rep_note = " · Via répéteur Wi-Fi" if via_rep else ""
            parent_id = repeater_by_mac[mac] if via_rep else ("gateway" if gw_ip else "host")
            nodes.append(
                {
                    "id": nid,
                    "kind": "lan",
                    "owner": owner,
                    "label": label,
                    "ip": nip,
                    "ipv6": n["ipv6"],
                    "mac": mac,
                    "vendor": vendor,
                    "role": role,
                    "state": n["state"],
                    "iface": n["dev"] or iface,
                    "rtt_ms": nrtt,
                    "online": is_online,
                    "services": av_svcs,
                    "details": f"Voisin sur {n['dev'] or iface} · {n['state']}{priv_note}{rep_note}",
                }
            )
            edges.append({"src": parent_id, "dst": nid, "kind": "lan", "rtt_ms": nrtt, "active": is_online})

        # DNS externes
        wan_parent = "gateway" if gw_ip else "host"
        for idx, dip in enumerate(ext_dns, 1):
            did = f"dns_{idx}"
            drtt = rtt_map.get(dip)
            nodes.append(
                {
                    "id": did,
                    "kind": "dns",
                    "owner": "infra",
                    "label": f"DNS {dip}",
                    "ip": dip,
                    "ipv6": "",
                    "mac": "",
                    "vendor": "Résolveur DNS",
                    "role": "DNS",
                    "state": "ACTIVE" if drtt is not None else "UNKNOWN",
                    "iface": iface or "lo",
                    "rtt_ms": drtt,
                    "online": drtt is not None,
                    "services": ["DNS"],
                    "details": "Configuré dans /etc/resolv.conf",
                }
            )
            edges.append({"src": wan_parent, "dst": did, "kind": "dns", "rtt_ms": drtt, "active": drtt is not None})

        # Nœud WAN / FAI
        wan_rtt = rtt_map.get(wan_probe_ip)
        isp = str(wan_meta.get("isp") or "Internet / WAN")
        asn = str(wan_meta.get("asn") or "")
        city = str(wan_meta.get("city") or "")
        cc = str(wan_meta.get("country_code") or "")
        pub_ip = str(wan_meta.get("public_ip") or wan_probe_ip)
        isp_short = isp.replace(" SA", "").replace(" SAS", "")
        if len(isp_short) > 20:
            isp_short = isp_short[:20].rsplit(" ", 1)[0]
        wan_label = f"{isp_short} · {asn}" if asn else isp_short
        wan_details = " · ".join(p for p in [isp, asn, city, cc] if p) or f"Sortie vers {wan_probe_ip}"
        nodes.append(
            {
                "id": "wan",
                "kind": "wan",
                "owner": "external",
                "label": wan_label,
                "ip": pub_ip,
                "ipv6": "",
                "mac": "",
                "vendor": isp,
                "role": "FAI / INTERNET",
                "state": "ONLINE" if wan_rtt is not None else "UNKNOWN",
                "iface": iface or "lo",
                "rtt_ms": wan_rtt,
                "online": wan_rtt is not None,
                "services": [p for p in ("WAN", asn) if p],
                "details": wan_details,
            }
        )
        edges.append({"src": wan_parent, "dst": "wan", "kind": "wan", "rtt_ms": wan_rtt, "active": wan_rtt is not None})

        # ── Mes Apps actives (MOI) ↔ Serveurs distants (EXTÉRIEUR) ─────────
        app_groups: Dict[str, Dict[str, Any]] = {}
        remote_groups: Dict[str, Dict[str, Any]] = {}
        app_to_remote: Set[Tuple[str, str]] = set()

        if shutil.which("ss"):
            try:
                proc = subprocess.run(
                    ["ss", "-tunp"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    timeout=1.2,
                    check=False,
                )
                for line in (proc.stdout or "").splitlines()[1:]:
                    cols = line.split()
                    if len(cols) < 6:
                        continue
                    proto = cols[0].lower()
                    if cols[1].upper() != "ESTAB":
                        continue
                    peer = cols[5]
                    if peer.startswith(("127.", "[::1]", "::1")):
                        continue
                    if ":" not in peer:
                        continue
                    peer_ip = peer.rsplit(":", 1)[0].strip("[]")
                    peer_port = peer.rsplit(":", 1)[1]
                    if gw_ip and peer_ip == gw_ip:
                        continue
                    m_proc = _SS_PROC_RE.search(line)
                    raw_pname = m_proc.group(1) if m_proc else "flux"
                    app_label = normalize_app_name(raw_pname)
                    ag = app_groups.setdefault(app_label, {"count": 0, "ports": set(), "ips": set()})
                    ag["count"] += 1
                    ag["ips"].add(peer_ip)
                    if peer_port:
                        ag["ports"].add(f"{peer_port}/{proto}")

                    rem_label, rem_org = classify_remote_server(peer_ip, "", [app_label])
                    rg = remote_groups.setdefault(
                        rem_label,
                        {"org": rem_org, "ip": peer_ip, "ports": set(), "apps": set(), "count": 0},
                    )
                    rg["count"] += 1
                    rg["apps"].add(app_label)
                    if peer_port:
                        rg["ports"].add(f"{peer_port}/{proto}")
                    app_to_remote.add((app_label, rem_label))
            except Exception:
                pass

        # Enrichit jusqu'à 3 serveurs distants inconnus avec ipwho.is/<ip>
        unknown_ips = [
            rg["ip"] for rg in remote_groups.values() if rg["org"] == "Externe" and _IPV4_RE.match(rg["ip"])
        ][:3]
        if unknown_ips:
            with ThreadPoolExecutor(max_workers=3) as ex:
                org_res = dict(zip(unknown_ips, ex.map(self._fetch_ip_org, unknown_ips)))
            for rem_label, rg in list(remote_groups.items()):
                org, cc_r = org_res.get(rg["ip"], ("", ""))
                if org:
                    rg["org"] = f"{org} ({cc_r})" if cc_r else org

        app_id_map: Dict[str, str] = {}
        for idx, (alabel, info) in enumerate(sorted(app_groups.items(), key=lambda kv: (-kv[1]["count"], kv[0]))[:8], 1):
            aid = f"app_{idx}"
            app_id_map[alabel] = aid
            cnt = int(info["count"])
            nodes.append(
                {
                    "id": aid,
                    "kind": "my_app",
                    "owner": "me",
                    "label": alabel,
                    "ip": local_ip or "127.0.0.1",
                    "ipv6": "",
                    "mac": "",
                    "vendor": "Application locale (Mon PC)",
                    "role": "MON APP",
                    "state": "ESTAB",
                    "iface": iface or "lo",
                    "rtt_ms": None,
                    "online": True,
                    "services": sorted(info["ports"])[:4],
                    "details": f"{cnt} socket{'s' if cnt > 1 else ''} actif{'s' if cnt > 1 else ''}",
                }
            )
            edges.append({"src": "host", "dst": aid, "kind": "my_app", "rtt_ms": None, "active": True})

        rem_id_map: Dict[str, str] = {}
        for idx, (rlabel, info) in enumerate(sorted(remote_groups.items(), key=lambda kv: (-kv[1]["count"], kv[0]))[:8], 1):
            rid = f"rem_{idx}"
            rem_id_map[rlabel] = rid
            apps_txt = ", ".join(sorted(info["apps"])[:3])
            nodes.append(
                {
                    "id": rid,
                    "kind": "remote",
                    "owner": "external",
                    "label": rlabel,
                    "ip": str(info["ip"]),
                    "ipv6": "",
                    "mac": "",
                    "vendor": str(info["org"]),
                    "role": "SERVEUR EXTÉRIEUR",
                    "state": "ONLINE",
                    "iface": iface or "lo",
                    "rtt_ms": None,
                    "online": True,
                    "services": sorted(info["ports"])[:4],
                    "details": f"{info['org']} · Via : {apps_txt}",
                }
            )
            edges.append({"src": "wan", "dst": rid, "kind": "remote", "rtt_ms": None, "active": True})

        for alabel, rlabel in app_to_remote:
            if alabel in app_id_map and rlabel in rem_id_map:
                edges.append({"src": app_id_map[alabel], "dst": rem_id_map[rlabel], "kind": "flow", "rtt_ms": None, "active": True})

        me_count = sum(1 for n in nodes if n["owner"] == "me")
        other_count = sum(1 for n in nodes if n["owner"] == "other")
        ext_count = sum(1 for n in nodes if n["kind"] == "remote")
        online_lan_count = sum(1 for n in nodes if n["kind"] == "lan" and n.get("online"))
        total_lan_count = sum(1 for n in nodes if n["kind"] == "lan")
        return {
            "scanned_at": datetime.now().strftime("%H:%M:%S"),
            "meta": {
                "iface": iface or "aucune",
                "cidr": f"{local_ip}/{prefix_len}" if local_ip else "—",
                "local_ip": local_ip or "—",
                "gateway": gw_ip or "—",
                "ssid": ssid,
                "signal": signal,
                "rate": rate,
                "freq": freq,
                "link_type": link_type,
                "isp": isp,
                "asn": asn,
                "city": city,
                "device_count": 1 + (1 if gw_ip else 0) + len(rep_created) + lan_count,
                "me_count": me_count,
                "other_count": other_count,
                "external_count": ext_count,
                "online_lan_count": online_lan_count,
                "total_lan_count": total_lan_count,
                "wan_rtt_ms": wan_rtt,
                "synthetic": False,
            },
            "nodes": nodes,
            "edges": edges,
        }


# ── Dispositions 3D : 3 Zones, Extérieur, Radar LAN ───────────────────────


def compute_network_layouts(
    graph: Dict[str, Any],
    visible_ids: Optional[Set[str]] = None,
) -> Dict[str, Dict[str, Tuple[float, float, float]]]:
    """
    Calcule les coordonnées 3D des 3 vues (`topology`, `external`, `radar`).
    Repère : `-Z` = premier plan, `+Z` = arrière-plan, `+Y` = haut.
    Tous les IDs de `graph["nodes"]` sont toujours présents dans chaque vue.
    """
    nodes = graph.get("nodes") or []
    topo: Dict[str, Tuple[float, float, float]] = {}
    ext: Dict[str, Tuple[float, float, float]] = {}
    radar: Dict[str, Tuple[float, float, float]] = {}

    def _vis(nd: Dict[str, Any]) -> bool:
        return True if visible_ids is None else (str(nd["id"]) in visible_ids)

    my_apps = [n for n in nodes if n.get("kind") == "my_app"]
    my_devs_vis = [n for n in nodes if n.get("kind") == "lan" and n.get("owner") == "me" and _vis(n)]
    my_devs_hid = [n for n in nodes if n.get("kind") == "lan" and n.get("owner") == "me" and not _vis(n)]
    other_all = [n for n in nodes if n.get("kind") == "lan" and n.get("owner") != "me"]
    other_sort_key = lambda n: (0 if n.get("role") == "MOBILE / TÉLÉPHONE" else 1, str(n.get("role") or ""), str(n.get("label") or ""))
    other_vis = sorted([n for n in other_all if _vis(n)], key=other_sort_key)
    other_hid = sorted([n for n in other_all if not _vis(n)], key=other_sort_key)
    repeaters = [n for n in nodes if n.get("kind") == "repeater"]
    dnss = [n for n in nodes if n.get("kind") == "dns"]
    remotes = [n for n in nodes if n.get("kind") == "remote"]

    host_pos = (-5.2, 0.15, -1.6)
    other_center = (5.4, 0.0, -0.6)

    for n in nodes:
        nid = str(n["id"])
        k = str(n.get("kind") or "")
        if k == "host":
            topo[nid] = host_pos
            ext[nid] = (0.0, -0.5, -4.2)
            radar[nid] = (0.0, 0.0, 0.0)
        elif k == "gateway":
            topo[nid] = (0.0, 0.25, -0.4)
            ext[nid] = (0.0, 0.3, -0.3)
            radar[nid] = (0.0, 0.1, 2.35)
        elif k == "wan":
            topo[nid] = (0.0, 2.35, 2.55)
            ext[nid] = (0.0, 1.6, 2.2)
            radar[nid] = (0.0, 0.2, 5.4)

    # Mes Apps : demi-arc propre à gauche de host (Zone MOI)
    n_app = max(1, len(my_apps))
    for i, n in enumerate(my_apps):
        nid = str(n["id"])
        t = 0.5 if n_app == 1 else (i / (n_app - 1))
        ang = math.pi * (0.55 + 0.90 * t)
        topo[nid] = (
            host_pos[0] + math.cos(ang) * 2.15,
            0.55 + (0.30 if i % 2 else 0.0),
            host_pos[2] + math.sin(ang) * 1.95,
        )
        t_x = 0.0 if n_app == 1 else (t - 0.5) * min(5.4, 1.65 * n_app)
        ext[nid] = (t_x, 0.05 + (0.20 if i % 2 else 0.0), -2.3)
        ang_r = math.tau * i / n_app - math.pi * 0.5
        radar[nid] = (math.cos(ang_r) * 1.55, 0.25, math.sin(ang_r) * 1.55)

    # Mes appareils tagués "★ C'est à moi" (arc avant-gauche devant host)
    n_md = max(1, len(my_devs_vis))
    for i, n in enumerate(my_devs_vis):
        nid = str(n["id"])
        t = 0.5 if n_md == 1 else (i / (n_md - 1))
        ang = math.pi * (-0.75 + 0.65 * t)
        topo[nid] = (
            host_pos[0] + math.cos(ang) * 2.25,
            -0.15 + (0.24 if i % 2 else 0.0),
            host_pos[2] + math.sin(ang) * 1.95,
        )
        ext[nid] = (-4.4, -0.25 + (i % 3) * 0.55, -2.1 + (i // 3) * 1.2)
        radar[nid] = (math.cos(ang) * 2.05, -0.1, math.sin(ang) * 2.05)

    for i, n in enumerate(my_devs_hid):
        nid = str(n["id"])
        ang = math.pi * (-0.9 + 0.8 * ((i + 0.5) / max(1, len(my_devs_hid))))
        topo[nid] = (host_pos[0] + math.cos(ang) * 3.1, -0.25, host_pos[2] + math.sin(ang) * 2.6)
        ext[nid] = (-5.5, -0.35 + i * 0.45, -1.6)
        radar[nid] = (math.cos(ang) * 2.8, -0.2, math.sin(ang) * 2.8)

    # Répéteurs Wi-Fi entre Box et Autres
    for i, n in enumerate(repeaters):
        nid = str(n["id"])
        topo[nid] = (2.45, 0.10 + i * 0.35, -0.3 + i * 1.1)
        ext[nid] = (3.4, 0.10 + i * 0.4, -0.3 + i * 0.9)
        radar[nid] = (2.25 + i * 0.5, 0.10, 1.3 + i * 0.8)

    # Autres appareils LAN en anneaux concentriques propres autour de (+5.4, 0.0, -0.6)
    ring_caps = (6, 10, 16, 24)
    ring_radii = (2.35, 3.95, 5.35, 6.75)

    def _place_other_ring(items: List[Dict[str, Any]], start_ring: int = 0) -> None:
        idx = 0
        ring = start_ring
        while idx < len(items):
            cap = ring_caps[min(ring, len(ring_caps) - 1)]
            rad = ring_radii[min(ring, len(ring_radii) - 1)]
            batch = items[idx : idx + cap]
            m = max(1, len(batch))
            for j, node in enumerate(batch):
                nid = str(node["id"])
                ang = (math.tau * j / m) - math.pi * 0.35 + ring * 0.28
                y_o = -0.10 if (j % 2 == 0) else 0.25
                topo[nid] = (
                    other_center[0] + math.cos(ang) * rad,
                    y_o,
                    other_center[2] + math.sin(ang) * rad * 0.88,
                )
                ext[nid] = (
                    6.4 + ring * 1.15,
                    -0.35 + (j % 4) * 0.55,
                    -2.2 + (j // 4) * 1.55 + ring * 0.4,
                )
                ang_r = (math.tau * (idx + j) / max(1, len(other_vis) + len(other_hid))) + 0.30
                r_rad = 3.6 + min(0.8, 0.35 * ring)
                radar[nid] = (math.cos(ang_r) * r_rad, 0.12 if j % 2 else -0.15, math.sin(ang_r) * r_rad)
            idx += cap
            ring += 1

    _place_other_ring(other_vis, start_ring=0)
    if other_hid:
        _place_other_ring(other_hid, start_ring=2)

    # Relais DNS sur la montée vers WAN
    for i, n in enumerate(dnss):
        nid = str(n["id"])
        topo[nid] = (-1.85 - i * 0.75, 1.35, 1.35)
        ext[nid] = (-2.1 - i * 0.65, 1.0, 1.05)
        ang_d = math.pi * 0.5 + (i + 1) * 0.45
        radar[nid] = (math.cos(ang_d) * 4.9, 0.25, math.sin(ang_d) * 4.9)

    # Serveurs Internet externes en grand arc panoramique derrière WAN (+Z)
    n_rm = max(1, len(remotes))
    for i, n in enumerate(remotes):
        nid = str(n["id"])
        t = 0.5 if n_rm == 1 else (i / (n_rm - 1))
        ang = math.pi * (0.14 + 0.72 * t)
        rx = math.cos(ang) * 5.2
        rz = 2.6 + math.sin(ang) * 2.6
        topo[nid] = (rx, 3.25 + (0.28 if i % 2 else 0.0), rz)
        ext[nid] = (rx, 2.6 + (0.28 if i % 2 else 0.0), 2.6 + math.sin(ang) * 2.6)
        ang_r = math.pi * (0.15 + 0.70 * t)
        radar[nid] = (math.cos(ang_r) * 6.8, 0.25, math.sin(ang_r) * 6.8)

    return {"topology": topo, "external": ext, "radar": radar}


def project_point_3d(
    pos: Tuple[float, float, float],
    focus: Tuple[float, float, float],
    yaw: float,
    pitch: float,
    distance: float,
    width: float,
    height: float,
) -> Optional[Tuple[float, float, float, float]]:
    dx = pos[0] - focus[0]
    dy = pos[1] - focus[1]
    dz = pos[2] - focus[2]

    cy, sy = math.cos(yaw), math.sin(yaw)
    cp, sp = math.cos(pitch), math.sin(pitch)

    x1 = dx * cy - dz * sy
    z1 = dx * sy + dz * cy
    y2 = dy * cp + z1 * sp
    z2 = -dy * sp + z1 * cp + distance

    if z2 <= 0.35:
        return None
    fov = min(width, height) * 0.88
    scale = fov / z2
    return (width * 0.5 + x1 * scale, height * 0.54 - y2 * scale, z2, scale)


def _cairo_round_rect(cr: cairo.Context, x: float, y: float, w: float, h: float, r: float) -> None:
    r = max(0.0, min(r, w * 0.5, h * 0.5))
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi * 0.5, 0.0)
    cr.arc(x + w - r, y + h - r, r, 0.0, math.pi * 0.5)
    cr.arc(x + r, y + h - r, r, math.pi * 0.5, math.pi)
    cr.arc(x + r, y + r, r, math.pi, math.pi * 1.5)
    cr.close_path()


# ── Fenêtre principale GTK3 + Cairo 3D ────────────────────────────────────


class NetMap3DWindow(Gtk.Window):
    def __init__(
        self,
        theme_engine: Optional[ThemeEngine] = None,
        standalone: bool = True,
        dry_run: bool = False,
    ) -> None:
        super().__init__(type=Gtk.WindowType.TOPLEVEL)
        self.set_title(NETMAP_TITLE)
        self.standalone = standalone
        self.dry_run = dry_run or (os.environ.get("PROJECT_K_DRY_RUN") == "1")
        self.te = theme_engine or ThemeEngine(dry_run=self.dry_run)
        self.scanner = NetworkTopologyScanner()
        self.owned_keys: Set[str] = load_owned_keys()

        self.graph: Dict[str, Any] = self.scanner.scan(
            dry_run=True if self.dry_run else False,
            active_sweep=False,
            owned_keys=self.owned_keys,
        )
        self._node_map: Dict[str, Dict[str, Any]] = {}
        self._rebuild_index()

        self.view_mode = "topology"
        self.only_online: bool = True
        self.show_my_apps = True
        self.show_others = True
        self.show_external = True
        self.auto_orbit = False
        self.scanning = False
        self.phase = 0.0

        self.layouts = compute_network_layouts(self.graph, visible_ids=self._visible_node_ids())
        self._prev_layout: Dict[str, Tuple[float, float, float]] = dict(self.layouts["topology"])
        self.mode_blend = 1.0

        self.yaw = 0.0
        self.yaw_target = 0.0
        self.pitch = 0.44
        self.pitch_target = 0.44
        self.distance = 14.6
        self.distance_target = 14.6
        self.focus = [0.0, 0.75, 0.35]
        self.focus_target = [0.0, 0.75, 0.35]

        self.selected_id: Optional[str] = None
        self.hover_id: Optional[str] = None
        self._keys_held: Set[str] = set()
        self._dragging = False
        self._drag_btn = 0
        self._drag_pan = False
        self._drag_last = (0.0, 0.0)
        self._drag_moved = 0.0
        self._hit_targets: List[Tuple[str, float, float, float, float]] = []
        self._throughput = (0.0, 0.0)
        self._destroyed = False
        self._tick_id = 0
        self._bw_id = 0
        self._css_provider = Gtk.CssProvider()

        self.set_decorated(False)
        self.fullscreen()
        self.set_app_paintable(True)
        self._apply_css()

        self.overlay = Gtk.Overlay()
        self.add(self.overlay)

        self.canvas = Gtk.DrawingArea()
        self.canvas.set_can_focus(True)
        self.canvas.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.BUTTON_RELEASE_MASK
            | Gdk.EventMask.POINTER_MOTION_MASK
            | Gdk.EventMask.SCROLL_MASK
            | Gdk.EventMask.SMOOTH_SCROLL_MASK
        )
        self.canvas.connect("draw", self._on_draw)
        self.canvas.connect("button-press-event", self._on_canvas_press)
        self.canvas.connect("button-release-event", self._on_canvas_release)
        self.canvas.connect("motion-notify-event", self._on_canvas_motion)
        self.canvas.connect("scroll-event", self._on_canvas_scroll)
        self.overlay.add(self.canvas)

        self.overlay.add_overlay(self._build_top_bar())
        self._inspector_box = self._build_inspector_panel()
        self._inspector_box.set_no_show_all(True)
        self._inspector_box.hide()
        self.overlay.add_overlay(self._inspector_box)
        self.overlay.add_overlay(self._build_bottom_legend())

        self.connect("key-press-event", self._on_key_press)
        self.connect("key-release-event", self._on_key_release)
        self.connect("focus-out-event", lambda *_: (self._keys_held.clear(), False)[1])
        self.connect("destroy", self._on_destroy)

        self._refresh_hud_text()
        if not self.dry_run:
            self._tick_id = GLib.timeout_add(40, self._on_tick)
            self._bw_id = GLib.timeout_add(1500, self._on_bw_tick)
            GLib.idle_add(lambda: (self.trigger_scan(active_sweep=True), False)[1])

    def _on_destroy(self, *_args: Any) -> None:
        self._destroyed = True
        if self._tick_id:
            GLib.source_remove(self._tick_id)
            self._tick_id = 0
        if self._bw_id:
            GLib.source_remove(self._bw_id)
            self._bw_id = 0
        scr = Gdk.Screen.get_default()
        if scr is not None:
            try:
                Gtk.StyleContext.remove_provider_for_screen(scr, self._css_provider)
            except Exception:
                pass
        if self.standalone:
            Gtk.main_quit()

    def _rebuild_index(self) -> None:
        self._node_map = {str(n["id"]): n for n in (self.graph.get("nodes") or [])}

    def _palette(self) -> Dict[str, Tuple[float, float, float]]:
        c = self.te.get_active_theme()["colors"]
        bg_r, bg_g, bg_b = c.get("bg_rgb", [8, 9, 12])
        ac = _hex_to_rgb(c.get("accent", "#ffffff"), (255, 255, 255))
        fg = _hex_to_rgb(c.get("fg", "#f4f4f5"), (244, 244, 245))
        mut = _hex_to_rgb(c.get("fg_muted", "#a1a1aa"), (161, 161, 170))
        return {
            "bg": (bg_r / 255.0, bg_g / 255.0, bg_b / 255.0),
            "accent": (ac[0] / 255.0, ac[1] / 255.0, ac[2] / 255.0),
            "fg": (fg[0] / 255.0, fg[1] / 255.0, fg[2] / 255.0),
            "muted": (mut[0] / 255.0, mut[1] / 255.0, mut[2] / 255.0),
            # Séparation nette par propriété
            "me": (ac[0] / 255.0, ac[1] / 255.0, ac[2] / 255.0),
            "other": (0.96, 0.62, 0.04),      # Ambre chaud #f59e0b
            "external": (0.22, 0.74, 0.97),   # Cyan cyber #38bdf8
            "infra": (0.83, 0.83, 0.86),      # Acier clair
        }

    def _node_color(self, nd: Dict[str, Any]) -> Tuple[float, float, float]:
        pal = self._palette()
        owner = str(nd.get("owner") or "other")
        if owner == "me":
            return pal["me"]
        if owner == "external":
            return pal["external"]
        if owner == "infra":
            return pal["infra"]
        return pal["other"]

    def _is_node_visible(self, nd: Dict[str, Any]) -> bool:
        k = str(nd.get("kind") or "")
        owner = str(nd.get("owner") or "")
        if k == "my_app" and not self.show_my_apps:
            return False
        if k == "lan" and owner == "other" and not self.show_others:
            return False
        if k in ("wan", "remote") and not self.show_external:
            return False
        if self.only_online:
            if k == "lan" and not bool(nd.get("online", True)):
                return False
            if k == "repeater" and not bool(nd.get("online", True)):
                rid = str(nd.get("id") or "")
                has_child = False
                for e in (self.graph.get("edges") or []):
                    if str(e.get("src")) == rid:
                        child = self._node_map.get(str(e.get("dst")))
                        if child and child.get("kind") == "lan" and bool(child.get("online", True)):
                            if str(child.get("owner") or "") != "other" or self.show_others:
                                has_child = True
                                break
                if not has_child:
                    return False
        return True

    def _visible_node_ids(self) -> Set[str]:
        return {nid for nid, nd in self._node_map.items() if self._is_node_visible(nd)}

    def _recompute_layouts(self, animate: bool = True) -> None:
        if animate:
            self._prev_layout = self._capture_current_positions()
            self.mode_blend = 0.0
        self.layouts = compute_network_layouts(self.graph, visible_ids=self._visible_node_ids())
        if not animate:
            self._prev_layout = dict(self.layouts[self.view_mode])
            self.mode_blend = 1.0

    def _apply_css(self) -> None:
        tc = self.te.get_active_theme()["colors"]
        ac = tc.get("accent", "#e5e7eb")
        bg_r, bg_g, bg_b = tc.get("bg_rgb", [8, 10, 14])
        css = f"""
        .nm-bar, .nm-panel, .nm-dock {{
            background-color: rgba({bg_r}, {bg_g}, {bg_b}, 0.92);
            border: 1px solid alpha({ac}, 0.30);
            border-radius: 10px;
            color: #f4f4f5;
            font-family: "JetBrains Mono", monospace;
        }}
        .nm-panel label {{ color: #f4f4f5; }}
        .nm-pill {{
            background-color: rgba({bg_r}, {bg_g}, {bg_b}, 0.72);
            border: 1px solid alpha({ac}, 0.24);
            border-radius: 7px;
            color: #e4e4e7;
            font-family: "JetBrains Mono", monospace;
            font-size: 10px;
            padding: 3px 8px;
            min-height: 24px;
            background-image: none;
            box-shadow: none;
        }}
        .nm-pill:hover {{ border-color: {ac}; color: #ffffff; }}
        .nm-pill-active {{
            background-color: alpha({ac}, 0.24);
            border: 1px solid {ac};
            border-radius: 7px;
            color: #ffffff;
            font-family: "JetBrains Mono", monospace;
            font-size: 10px;
            font-weight: bold;
            padding: 3px 8px;
            min-height: 24px;
            background-image: none;
            box-shadow: none;
        }}
        .nm-accent {{ color: {ac}; font-weight: bold; font-size: 10.5px; }}
        .nm-sec {{ color: #38bdf8; font-weight: bold; font-size: 10px; }}
        .nm-muted, .nm-panel label.nm-muted {{ color: #cbd5e1; font-size: 9.8px; }}
        .nm-title, .nm-panel label.nm-title {{ color: #f8fafc; font-weight: bold; font-size: 12.5px; }}
        .nm-val, .nm-panel label.nm-val {{ color: #f4f4f5; font-size: 10.2px; }}
        .nm-badge-me {{
            background-color: alpha({ac}, 0.22);
            border: 1px solid {ac};
            border-radius: 6px; padding: 2px 7px; color: {ac}; font-size: 9.5px; font-weight: bold;
        }}
        .nm-badge-other {{
            background-color: rgba(245, 158, 11, 0.20);
            border: 1px solid #f59e0b;
            border-radius: 6px; padding: 2px 7px; color: #fbbf24; font-size: 9.5px; font-weight: bold;
        }}
        .nm-badge-ext {{
            background-color: rgba(56, 189, 248, 0.18);
            border: 1px solid #38bdf8;
            border-radius: 6px; padding: 2px 7px; color: #7dd3fc; font-size: 9.5px; font-weight: bold;
        }}
        .nm-badge-infra {{
            background-color: rgba(212, 212, 216, 0.14);
            border: 1px solid #a1a1aa;
            border-radius: 6px; padding: 2px 7px; color: #e4e4e7; font-size: 9.5px; font-weight: bold;
        }}
        """
        self._css_provider.load_from_data(css.encode("utf-8"))
        scr = Gdk.Screen.get_default()
        if scr is not None:
            Gtk.StyleContext.add_provider_for_screen(scr, self._css_provider, Gtk.STYLE_PROVIDER_PRIORITY_USER)

    def _build_top_bar(self) -> Gtk.Widget:
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        bar.set_halign(Gtk.Align.FILL)
        bar.set_valign(Gtk.Align.START)
        bar.set_margin_top(10)
        bar.set_margin_start(14)
        bar.set_margin_end(14)
        bar.set_border_width(6)
        bar.get_style_context().add_class("nm-bar")

        lbl_brand = Gtk.Label(label="◉ NETMAP 3D")
        lbl_brand.get_style_context().add_class("nm-accent")
        bar.pack_start(lbl_brand, False, False, 4)

        self._lbl_telemetry = Gtk.Label(label="")
        self._lbl_telemetry.get_style_context().add_class("nm-muted")
        bar.pack_start(self._lbl_telemetry, False, False, 3)

        center = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self._btn_topo = Gtk.Button(label="3 Zones")
        self._btn_topo.set_can_focus(False)
        self._btn_topo.connect("clicked", lambda *_: self.set_view_mode("topology"))
        center.pack_start(self._btn_topo, False, False, 0)

        self._btn_ext = Gtk.Button(label="Extérieur")
        self._btn_ext.set_can_focus(False)
        self._btn_ext.connect("clicked", lambda *_: self.set_view_mode("external"))
        center.pack_start(self._btn_ext, False, False, 0)

        self._btn_radar = Gtk.Button(label="Radar")
        self._btn_radar.set_can_focus(False)
        self._btn_radar.connect("clicked", lambda *_: self.set_view_mode("radar"))
        center.pack_start(self._btn_radar, False, False, 0)

        sep1 = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
        sep1.set_margin_start(2)
        sep1.set_margin_end(2)
        center.pack_start(sep1, False, False, 0)

        self._btn_online = Gtk.Button(label="● En ligne")
        self._btn_online.set_can_focus(False)
        self._btn_online.connect("clicked", lambda *_: self.toggle_only_online())
        center.pack_start(self._btn_online, False, False, 0)

        sep2 = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
        sep2.set_margin_start(2)
        sep2.set_margin_end(2)
        center.pack_start(sep2, False, False, 0)

        for zone_key, zone_lbl in (("all", "Tout"), ("me", "Moi"), ("other", "Autres"), ("external", "Ext.")):
            zb = Gtk.Button(label=zone_lbl)
            zb.set_can_focus(False)
            zb.get_style_context().add_class("nm-pill")
            zb.connect("clicked", lambda _b, zk=zone_key: self.focus_zone(zk))
            center.pack_start(zb, False, False, 0)

        bar.set_center_widget(center)

        btn_close = Gtk.Button(label="×")
        btn_close.get_style_context().add_class("nm-pill")
        btn_close.set_can_focus(False)
        btn_close.connect("clicked", lambda *_: self.destroy())
        bar.pack_end(btn_close, False, False, 0)

        btn_min = Gtk.Button(label="−")
        btn_min.get_style_context().add_class("nm-pill")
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

        btn_brain = Gtk.Button(label="◈ Cerveau 3D")
        btn_brain.get_style_context().add_class("nm-pill")
        btn_brain.set_can_focus(False)
        btn_brain.connect("clicked", lambda *_: self._switch_to_brain())
        bar.pack_end(btn_brain, False, False, 0)

        self._btn_scan = Gtk.Button(label="↻ Scan")
        self._btn_scan.get_style_context().add_class("nm-pill")
        self._btn_scan.set_can_focus(False)
        self._btn_scan.connect("clicked", lambda *_: self.trigger_scan(active_sweep=True))
        bar.pack_end(self._btn_scan, False, False, 0)

        self._sync_mode_buttons()
        return bar

    def _build_inspector_panel(self) -> Gtk.Widget:
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        panel.set_size_request(300, -1)
        panel.set_halign(Gtk.Align.END)
        panel.set_valign(Gtk.Align.START)
        panel.set_margin_top(62)
        panel.set_margin_end(14)
        panel.set_border_width(12)
        panel.get_style_context().add_class("nm-panel")

        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._insp_title = Gtk.Label(label="—")
        self._insp_title.set_xalign(0.0)
        self._insp_title.set_line_wrap(True)
        self._insp_title.get_style_context().add_class("nm-title")
        hdr.pack_start(self._insp_title, True, True, 0)
        btn_x = Gtk.Button(label="×")
        btn_x.set_can_focus(False)
        btn_x.get_style_context().add_class("nm-pill")
        btn_x.connect("clicked", lambda *_: self._clear_selection())
        hdr.pack_end(btn_x, False, False, 0)
        panel.pack_start(hdr, False, False, 0)

        badges = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._insp_owner = Gtk.Label(label="MOI")
        badges.pack_start(self._insp_owner, False, False, 0)
        self._insp_role = Gtk.Label(label="")
        self._insp_role.get_style_context().add_class("nm-muted")
        badges.pack_start(self._insp_role, False, False, 0)
        panel.pack_start(badges, False, False, 0)

        grid = Gtk.Grid()
        grid.set_row_spacing(5)
        grid.set_column_spacing(10)
        self._insp_fields: Dict[str, Gtk.Label] = {}
        for r_i, (key, title) in enumerate([
            ("ip", "IPv4 / IP"),
            ("ipv6", "IPv6"),
            ("mac", "MAC"),
            ("vendor", "Origine / OUI"),
            ("rtt", "Latence"),
            ("state", "État"),
            ("iface", "Interface"),
            ("services", "Services"),
            ("details", "Détails"),
        ]):
            kl = Gtk.Label(label=title)
            kl.set_xalign(0.0)
            kl.get_style_context().add_class("nm-muted")
            vl = Gtk.Label(label="—")
            vl.set_xalign(0.0)
            vl.set_line_wrap(True)
            vl.set_max_width_chars(24)
            vl.set_selectable(True)
            vl.set_can_focus(False)
            vl.get_style_context().add_class("nm-val")
            grid.attach(kl, 0, r_i, 1, 1)
            grid.attach(vl, 1, r_i, 1, 1)
            self._insp_fields[key] = vl
        panel.pack_start(grid, False, False, 2)

        self._btn_own = Gtk.Button(label="★ C'est à moi")
        self._btn_own.set_can_focus(False)
        self._btn_own.get_style_context().add_class("nm-pill")
        self._btn_own.connect("clicked", lambda *_: self.toggle_selected_owned())
        panel.pack_start(self._btn_own, False, False, 0)

        self._insp_status = Gtk.Label(label="")
        self._insp_status.set_xalign(0.0)
        self._insp_status.set_line_wrap(True)
        self._insp_status.get_style_context().add_class("nm-sec")
        panel.pack_start(self._insp_status, False, False, 0)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        btn_ping = Gtk.Button(label="⚡ Ping")
        btn_ping.set_can_focus(False)
        btn_ping.get_style_context().add_class("nm-pill")
        btn_ping.connect("clicked", lambda *_: self._ping_selected())
        actions.pack_start(btn_ping, True, True, 0)

        btn_copy = Gtk.Button(label="⎘ Copier IP")
        btn_copy.set_can_focus(False)
        btn_copy.get_style_context().add_class("nm-pill")
        btn_copy.connect("clicked", lambda *_: self._copy_selected_ip())
        actions.pack_start(btn_copy, True, True, 0)

        btn_center = Gtk.Button(label="◎ Centrer")
        btn_center.set_can_focus(False)
        btn_center.get_style_context().add_class("nm-pill")
        btn_center.connect("clicked", lambda *_: self._focus_selected())
        actions.pack_start(btn_center, True, True, 0)
        panel.pack_start(actions, False, False, 2)
        return panel

    def _build_bottom_legend(self) -> Gtk.Widget:
        dock = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        dock.set_halign(Gtk.Align.CENTER)
        dock.set_valign(Gtk.Align.END)
        dock.set_margin_bottom(10)
        dock.set_border_width(5)
        dock.get_style_context().add_class("nm-dock")
        for txt in ("◆ MOI", "● AUTRES", "◈ EXTÉRIEUR"):
            lbl = Gtk.Label(label=txt)
            lbl.get_style_context().add_class("nm-muted")
            dock.pack_start(lbl, False, False, 2)

        sep1 = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
        dock.pack_start(sep1, False, False, 2)

        self._btn_apps = Gtk.Button(label="Mes Apps")
        self._btn_apps.set_can_focus(False)
        self._btn_apps.connect("clicked", lambda *_: self._toggle_layer("apps"))
        dock.pack_start(self._btn_apps, False, False, 0)

        self._btn_others = Gtk.Button(label="Autres LAN")
        self._btn_others.set_can_focus(False)
        self._btn_others.connect("clicked", lambda *_: self._toggle_layer("others"))
        dock.pack_start(self._btn_others, False, False, 0)

        self._btn_ext_layer = Gtk.Button(label="Internet")
        self._btn_ext_layer.set_can_focus(False)
        self._btn_ext_layer.connect("clicked", lambda *_: self._toggle_layer("external"))
        dock.pack_start(self._btn_ext_layer, False, False, 0)

        self._btn_orbit = Gtk.Button(label="Orbite")
        self._btn_orbit.set_can_focus(False)
        self._btn_orbit.connect("clicked", lambda *_: self.toggle_orbit())
        dock.pack_start(self._btn_orbit, False, False, 0)

        sep2 = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
        dock.pack_start(sep2, False, False, 2)

        hint = Gtk.Label(label="Glisser: Orbite · Shift/Droit: Déplacer · Molette/Pad: Zoom · ZQSD: Voler")
        hint.get_style_context().add_class("nm-muted")
        dock.pack_start(hint, False, False, 2)

        self._sync_mode_buttons()
        return dock

    def _sync_mode_buttons(self) -> None:
        if hasattr(self, "_btn_online"):
            self._btn_online.set_label("● En ligne" if self.only_online else "○ Tous")
        pairs = [
            (getattr(self, "_btn_topo", None), self.view_mode == "topology"),
            (getattr(self, "_btn_ext", None), self.view_mode == "external"),
            (getattr(self, "_btn_radar", None), self.view_mode == "radar"),
            (getattr(self, "_btn_online", None), self.only_online),
            (getattr(self, "_btn_apps", None), self.show_my_apps),
            (getattr(self, "_btn_others", None), self.show_others),
            (getattr(self, "_btn_ext_layer", None), self.show_external),
            (getattr(self, "_btn_orbit", None), self.auto_orbit),
        ]
        for btn, active in pairs:
            if btn is None:
                continue
            sc = btn.get_style_context()
            sc.remove_class("nm-pill")
            sc.remove_class("nm-pill-active")
            sc.add_class("nm-pill-active" if active else "nm-pill")

    def _refresh_hud_text(self) -> None:
        m = self.graph.get("meta") or {}
        online_lan = int(m.get("online_lan_count") or 0)
        total_lan = int(m.get("total_lan_count") or 0)
        if not total_lan:
            nodes = self.graph.get("nodes") or []
            total_lan = sum(1 for n in nodes if n.get("kind") == "lan")
            online_lan = sum(1 for n in nodes if n.get("kind") == "lan" and n.get("online", True))
        parts = [
            f"En ligne:{online_lan}/{total_lan}",
            f"MOI:{int(m.get('me_count') or 0)}",
            f"EXT:{int(m.get('external_count') or 0)}",
        ]
        if m.get("isp"):
            parts.append(str(m["isp"])[:16])
        if m.get("wan_rtt_ms") is not None:
            parts.append(f"{m['wan_rtt_ms']}ms")
        dl, ul = self._throughput
        parts.append(f"↓{dl:.0f} ↑{ul:.0f} KB/s")
        if self.scanning:
            parts.append("scan…")
        self._lbl_telemetry.set_text(" · ".join(parts))

    def _capture_current_positions(self) -> Dict[str, Tuple[float, float, float]]:
        return {nid: self._node_pos(nid) for nid in self._node_map}

    def set_view_mode(self, mode: str) -> None:
        self._prev_layout = self._capture_current_positions()
        self.mode_blend = 0.0
        if mode in ("topology", "external", "radar"):
            self.view_mode = mode
        else:
            self.view_mode = "topology"
        if self.view_mode == "radar":
            self.yaw_target = 0.0
            self.pitch_target = 0.92
            self.distance_target = 15.2
            self.focus_target = [0.0, 0.0, 1.4]
        elif self.view_mode == "external":
            self.yaw_target = 0.08
            self.pitch_target = 0.34
            self.distance_target = 14.0
            self.focus_target = [0.0, 0.95, 0.2]
        else:
            self.yaw_target = 0.0
            self.pitch_target = 0.44
            self.distance_target = 14.6
            self.focus_target = [0.0, 0.75, 0.35]
        self._sync_mode_buttons()
        self.canvas.queue_draw()

    def focus_zone(self, zone: str) -> None:
        self.auto_orbit = False
        if zone == "all":
            self.set_view_mode(self.view_mode)
            return
        if zone == "me":
            self.focus_target = [-5.2, 0.25, -1.6]
            self.distance_target = 8.2
            self.yaw_target = 0.12
            self.pitch_target = 0.38
        elif zone == "other":
            self.focus_target = [5.4, 0.15, -0.6]
            self.distance_target = 9.0
            self.yaw_target = -0.14
            self.pitch_target = 0.44
        elif zone == "external":
            self.focus_target = [0.0, 2.9, 3.6]
            self.distance_target = 9.4
            self.yaw_target = 0.0
            self.pitch_target = 0.32
        self._sync_mode_buttons()
        self.canvas.queue_draw()

    def toggle_only_online(self) -> None:
        self.only_online = not self.only_online
        if self.selected_id and self.selected_id in self._node_map:
            if not self._is_node_visible(self._node_map[self.selected_id]):
                self._clear_selection()
        self._recompute_layouts(animate=True)
        self._sync_mode_buttons()
        self._refresh_hud_text()
        self.canvas.queue_draw()

    def _toggle_layer(self, layer: str) -> None:
        if layer == "apps":
            self.show_my_apps = not self.show_my_apps
        elif layer == "others":
            self.show_others = not self.show_others
        elif layer == "external":
            self.show_external = not self.show_external
        if self.selected_id and self.selected_id in self._node_map:
            if not self._is_node_visible(self._node_map[self.selected_id]):
                self._clear_selection()
        self._recompute_layouts(animate=True)
        self._sync_mode_buttons()
        self.canvas.queue_draw()

    def toggle_orbit(self) -> None:
        self.auto_orbit = not self.auto_orbit
        self._sync_mode_buttons()

    def _switch_to_brain(self) -> None:
        pkctl = PROJECT_ROOT / "pkctl"
        try:
            if pkctl.is_file() and os.access(pkctl, os.X_OK):
                subprocess.Popen([str(pkctl), "spatial3d"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            else:
                subprocess.Popen([sys.executable, str(PROJECT_ROOT / "overlay-os" / "spatial" / "pk-spatial3d.py")], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        except Exception:
            pass
        self.destroy()

    def _clear_selection(self) -> None:
        self.selected_id = None
        self._inspector_box.hide()
        self.canvas.queue_draw()

    def select_node(self, node_id: str) -> None:
        nd = self._node_map.get(node_id)
        if not nd:
            return
        self.selected_id = node_id
        self._insp_title.set_text(str(nd.get("label") or node_id))
        owner = str(nd.get("owner") or "other")
        sc_o = self._insp_owner.get_style_context()
        for cls in ("nm-badge-me", "nm-badge-other", "nm-badge-ext", "nm-badge-infra"):
            sc_o.remove_class(cls)
        if owner == "me":
            self._insp_owner.set_text("MOI")
            sc_o.add_class("nm-badge-me")
        elif owner == "external":
            self._insp_owner.set_text("EXTÉRIEUR")
            sc_o.add_class("nm-badge-ext")
        elif owner == "infra":
            self._insp_owner.set_text("INFRA")
            sc_o.add_class("nm-badge-infra")
        else:
            self._insp_owner.set_text("AUTRE APPAREIL")
            sc_o.add_class("nm-badge-other")

        self._insp_role.set_text(str(nd.get("role") or ""))
        self._insp_fields["ip"].set_text(str(nd.get("ip") or "—"))
        self._insp_fields["ipv6"].set_text(str(nd.get("ipv6") or "—"))
        mac_str = str(nd.get("mac") or "—")
        if mac_str != "—" and is_private_random_mac(mac_str):
            mac_str = f"{mac_str} (privée)"
        self._insp_fields["mac"].set_text(mac_str)
        self._insp_fields["vendor"].set_text(str(nd.get("vendor") or "—"))
        rtt = nd.get("rtt_ms")
        self._insp_fields["rtt"].set_text(f"{rtt} ms" if rtt is not None else "—")
        raw_state = str(nd.get("state") or "—")
        if bool(nd.get("online", True)):
            self._insp_fields["state"].set_text(f"● En ligne ({raw_state})")
        else:
            self._insp_fields["state"].set_text(f"○ Hors ligne / veille ({raw_state})")
        self._insp_fields["iface"].set_text(str(nd.get("iface") or "—"))
        svcs = nd.get("services") or []
        self._insp_fields["services"].set_text(", ".join(str(s) for s in svcs) if svcs else "—")
        self._insp_fields["details"].set_text(str(nd.get("details") or "—"))
        self._insp_status.set_text("")

        is_lan = str(nd.get("kind") or "") == "lan"
        self._btn_own.set_visible(is_lan)
        if is_lan:
            self._btn_own.set_label("↺ Marquer Autre" if owner == "me" else "★ C'est à moi")

        self._inspector_box.set_no_show_all(False)
        self._inspector_box.show_all()
        if not is_lan:
            self._btn_own.hide()
        self.canvas.queue_draw()

    def toggle_selected_owned(self) -> None:
        if not self.selected_id or self.selected_id not in self._node_map:
            return
        nd = self._node_map[self.selected_id]
        if nd.get("kind") != "lan":
            return
        key = str(nd.get("ip") or nd.get("label") or "").strip().lower()
        lbl_key = str(nd.get("label") or "").strip().lower()
        self._prev_layout = self._capture_current_positions()
        self.mode_blend = 0.0
        if nd.get("owner") == "me":
            nd["owner"] = "other"
            self.owned_keys.discard(key)
            self.owned_keys.discard(lbl_key)
        else:
            nd["owner"] = "me"
            if key:
                self.owned_keys.add(key)
        save_owned_keys(self.owned_keys)
        self._recompute_layouts(animate=True)
        meta = self.graph.get("meta") or {}
        meta["me_count"] = sum(1 for n in self._node_map.values() if n.get("owner") == "me")
        meta["other_count"] = sum(1 for n in self._node_map.values() if n.get("owner") == "other")
        self._refresh_hud_text()
        self.select_node(self.selected_id)

    def _node_pos(self, nid: str) -> Tuple[float, float, float]:
        tgt = self.layouts[self.view_mode].get(nid, (0.0, 0.0, 0.0))
        if self.mode_blend >= 0.999 or nid not in self._prev_layout:
            return tgt
        prv = self._prev_layout[nid]
        b = self.mode_blend
        return (
            prv[0] + (tgt[0] - prv[0]) * b,
            prv[1] + (tgt[1] - prv[1]) * b,
            prv[2] + (tgt[2] - prv[2]) * b,
        )

    def _focus_selected(self) -> None:
        if not self.selected_id or self.selected_id not in self._node_map:
            return
        pos = self._node_pos(self.selected_id)
        self.focus_target = [pos[0], pos[1], pos[2]]
        self.distance_target = min(self.distance_target, 7.2)

    def _copy_selected_ip(self) -> None:
        if not self.selected_id or self.selected_id not in self._node_map:
            return
        ip = str(self._node_map[self.selected_id].get("ip") or "")
        if not ip or ip == "—":
            return
        copied = False
        if shutil.which("wl-copy"):
            try:
                subprocess.run(["wl-copy"], input=ip, text=True, timeout=1.0, check=False)
                copied = True
            except Exception:
                pass
        if not copied:
            Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(ip, -1)
        self._insp_status.set_text(f"IP copiée : {ip}")

    def _ping_selected(self) -> None:
        if not self.selected_id or self.selected_id not in self._node_map:
            return
        nid = self.selected_id
        ip = str(self._node_map[nid].get("ip") or "")
        if not ip or ip == "—":
            self._insp_status.set_text("Aucune adresse IP pingable.")
            return
        self._insp_status.set_text(f"Ping vers {ip}…")
        if self.dry_run:
            self._insp_status.set_text(f"Ping (démo) : {self._node_map[nid].get('rtt_ms') or 2.4} ms")
            return

        def _worker() -> None:
            ms = measure_ping_ms(ip, count=3, timeout_s=1)

            def _done() -> bool:
                if self._destroyed:
                    return False
                if nid in self._node_map and ms is not None:
                    self._node_map[nid]["rtt_ms"] = ms
                if self.selected_id == nid:
                    self._insp_fields["rtt"].set_text(f"{ms} ms" if ms is not None else "injoignable")
                    self._insp_status.set_text(f"Réponse moyenne : {ms} ms (3 paquets)" if ms is not None else "Aucune réponse ICMP.")
                self.canvas.queue_draw()
                return False

            GLib.idle_add(_done)

        threading.Thread(target=_worker, daemon=True).start()

    def trigger_scan(self, active_sweep: bool = True) -> None:
        if self.scanning:
            return
        self.scanning = True
        self._btn_scan.set_label("↻ Scan…")
        self._refresh_hud_text()
        if self.dry_run:
            self._prev_layout = self._capture_current_positions()
            self.graph = self.scanner.scan(dry_run=True, owned_keys=self.owned_keys)
            self._rebuild_index()
            self._recompute_layouts(animate=False)
            self.scanning = False
            self._btn_scan.set_label("↻ Scan")
            self._refresh_hud_text()
            self.canvas.queue_draw()
            return

        def _worker() -> None:
            g = self.scanner.scan(dry_run=False, active_sweep=active_sweep, owned_keys=set(self.owned_keys))

            def _done() -> bool:
                if self._destroyed:
                    return False
                self._prev_layout = self._capture_current_positions()
                self.graph = g
                self._rebuild_index()
                self._recompute_layouts(animate=True)
                self.scanning = False
                self._btn_scan.set_label("↻ Scan")
                if self.selected_id and self.selected_id in self._node_map and self._is_node_visible(self._node_map[self.selected_id]):
                    self.select_node(self.selected_id)
                elif self.selected_id:
                    self._clear_selection()
                self._refresh_hud_text()
                self.canvas.queue_draw()
                return False

            GLib.idle_add(_done)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_bw_tick(self) -> bool:
        if self._destroyed:
            return False
        iface = str((self.graph.get("meta") or {}).get("iface") or "")
        self._throughput = self.scanner.read_throughput_kbps(iface)
        self._refresh_hud_text()
        return True

    def _on_tick(self) -> bool:
        if self._destroyed:
            return False
        self.phase += 0.04
        if self._keys_held:
            self.auto_orbit = False
            cy, sy = math.cos(self.yaw), math.sin(self.yaw)
            spd = max(0.08, self.distance * 0.018)
            fwd_x, fwd_z = sy, cy
            rgt_x, rgt_z = cy, -sy
            if self._keys_held & {"z", "w", "up"}:
                self.focus_target[0] += fwd_x * spd
                self.focus_target[2] += fwd_z * spd
            if self._keys_held & {"s", "down"}:
                self.focus_target[0] -= fwd_x * spd
                self.focus_target[2] -= fwd_z * spd
            if self._keys_held & {"d", "right"}:
                self.focus_target[0] += rgt_x * spd
                self.focus_target[2] += rgt_z * spd
            if self._keys_held & {"q", "a", "left"}:
                self.focus_target[0] -= rgt_x * spd
                self.focus_target[2] -= rgt_z * spd
            if self._keys_held & {"e", "plus", "equal", "kp_add"}:
                self.distance_target = max(3.5, self.distance_target * 0.96)
            if self._keys_held & {"c", "minus", "kp_subtract"}:
                self.distance_target = min(28.0, self.distance_target * 1.04)
        if self.auto_orbit and not self._dragging:
            self.yaw_target += 0.0085
        self.yaw += (self.yaw_target - self.yaw) * 0.16
        self.pitch += (self.pitch_target - self.pitch) * 0.16
        self.distance += (self.distance_target - self.distance) * 0.16
        for i in range(3):
            self.focus[i] += (self.focus_target[i] - self.focus[i]) * 0.16
        if self.mode_blend < 1.0:
            self.mode_blend = min(1.0, self.mode_blend + 0.11)
        self.canvas.queue_draw()
        return True

    def _on_key_press(self, _w: Gtk.Widget, ev: Gdk.EventKey) -> bool:
        kn = Gdk.keyval_name(ev.keyval) or ""
        klow = kn.lower()
        if kn == "Escape":
            if self.selected_id is not None:
                self._clear_selection()
            else:
                self.destroy()
            return True
        if klow == "r":
            self.set_view_mode(self.view_mode)
            return True
        if klow == "o":
            self.toggle_only_online()
            return True
        if kn == "1":
            self.focus_zone("all")
            return True
        if kn == "2":
            self.focus_zone("me")
            return True
        if kn == "3":
            self.focus_zone("other")
            return True
        if kn == "4":
            self.focus_zone("external")
            return True
        if kn == "space":
            self.toggle_orbit()
            return True
        if kn == "Tab":
            order = ("topology", "external", "radar")
            nxt = order[(order.index(self.view_mode) + 1) % len(order)]
            self.set_view_mode(nxt)
            return True
        if kn == "F5":
            self.trigger_scan(active_sweep=True)
            return True
        if klow in {
            "z", "w", "s", "q", "a", "d", "up", "down", "left", "right",
            "e", "c", "plus", "equal", "minus", "kp_add", "kp_subtract",
        }:
            self._keys_held.add(klow)
            return True
        return False

    def _on_key_release(self, _w: Gtk.Widget, ev: Gdk.EventKey) -> bool:
        klow = (Gdk.keyval_name(ev.keyval) or "").lower()
        self._keys_held.discard(klow)
        return False

    def _pick_node(self, x: float, y: float) -> Optional[str]:
        best_id, best_d = None, 9999.0
        for nid, sx, sy, rad, _depth in self._hit_targets:
            d = math.hypot(x - sx, y - sy)
            if d <= max(16.0, rad + 8.0) and d < best_d:
                best_d, best_id = d, nid
        return best_id

    def _on_canvas_press(self, _w: Gtk.Widget, ev: Gdk.EventButton) -> bool:
        self.canvas.grab_focus()
        self._dragging = True
        self._drag_btn = int(ev.button)
        self._drag_pan = (int(ev.button) in (2, 3)) or (
            int(ev.button) == 1 and bool(ev.state & Gdk.ModifierType.SHIFT_MASK)
        )
        self._drag_last = (ev.x, ev.y)
        self._drag_moved = 0.0
        if ev.type == Gdk.EventType._2BUTTON_PRESS and ev.button == 1 and not self._drag_pan:
            hit = self._pick_node(ev.x, ev.y)
            if hit:
                self.select_node(hit)
                self._focus_selected()
        return True

    def _on_canvas_motion(self, _w: Gtk.Widget, ev: Gdk.EventMotion) -> bool:
        if self._dragging:
            dx = ev.x - self._drag_last[0]
            dy = ev.y - self._drag_last[1]
            self._drag_last = (ev.x, ev.y)
            self._drag_moved += abs(dx) + abs(dy)
            if self._drag_moved > 2.0:
                self.auto_orbit = False
            if not self._drag_pan:
                self.yaw_target += dx * 0.0065
                self.pitch_target = max(-0.25, min(1.38, self.pitch_target + dy * 0.0060))
            else:
                alloc = self.canvas.get_allocation()
                fov = max(240.0, min(float(alloc.width), float(alloc.height)) * 0.88)
                pan_scale = self.distance / fov
                cy, sy = math.cos(self.yaw), math.sin(self.yaw)
                cp, sp = math.cos(self.pitch), math.sin(self.pitch)
                self.focus_target[0] += (-dx * cy + dy * sy * sp) * pan_scale
                self.focus_target[1] += (dy * cp) * pan_scale
                self.focus_target[2] += (dx * sy + dy * cy * sp) * pan_scale
            self.canvas.queue_draw()
            return True
        prev = self.hover_id
        self.hover_id = self._pick_node(ev.x, ev.y)
        if self.hover_id != prev:
            self.canvas.queue_draw()
        return False

    def _on_canvas_release(self, _w: Gtk.Widget, ev: Gdk.EventButton) -> bool:
        was_click = (
            self._dragging
            and self._drag_moved < 6.0
            and int(ev.button) == 1
            and not self._drag_pan
        )
        self._dragging = False
        self._drag_pan = False
        if was_click:
            hit = self._pick_node(ev.x, ev.y)
            if hit:
                self.select_node(hit)
            else:
                self._clear_selection()
        return True

    def _on_canvas_scroll(self, _w: Gtk.Widget, ev: Gdk.EventScroll) -> bool:
        if ev.direction == Gdk.ScrollDirection.SMOOTH:
            ok, _sdx, sdy = ev.get_scroll_deltas()
            if ok and abs(sdy) > 1e-4:
                step = max(-3.0, min(3.0, float(sdy)))
                self.distance_target = max(3.5, min(28.0, self.distance_target * math.pow(1.12, step)))
        elif ev.direction == Gdk.ScrollDirection.UP:
            self.distance_target = max(3.5, self.distance_target * 0.88)
        elif ev.direction == Gdk.ScrollDirection.DOWN:
            self.distance_target = min(28.0, self.distance_target * 1.14)
        self.canvas.queue_draw()
        return True

    def _draw_node_shape(
        self,
        cr: cairo.Context,
        nd: Dict[str, Any],
        sx: float,
        sy: float,
        rad: float,
        col: Tuple[float, float, float],
        active: bool,
        selected: bool,
        hovered: bool,
        alpha_mul: float = 1.0,
    ) -> None:
        r, g, b = col
        am = max(0.12, min(1.0, alpha_mul))
        kind = str(nd.get("kind") or "lan")
        role = str(nd.get("role") or "")
        glow_r = rad * (3.0 if selected else 2.2)
        pat = cairo.RadialGradient(sx, sy, 1.0, sx, sy, glow_r)
        pat.add_color_stop_rgba(0.0, r, g, b, (0.42 if active else 0.18) * am)
        pat.add_color_stop_rgba(0.5, r, g, b, (0.12 if active else 0.05) * am)
        pat.add_color_stop_rgba(1.0, r, g, b, 0.0)
        cr.set_source(pat)
        cr.arc(sx, sy, glow_r, 0.0, math.tau)
        cr.fill()

        cr.set_line_width(1.85 if selected else 1.3)
        if kind == "gateway":
            for ring_s, af in ((1.05, 0.96), (0.62, 0.52)):
                cr.new_path()
                for k in range(6):
                    a = math.tau * k / 6.0 - math.pi * 0.5
                    px, py = sx + math.cos(a) * rad * ring_s, sy + math.sin(a) * rad * ring_s
                    cr.move_to(px, py) if k == 0 else cr.line_to(px, py)
                cr.close_path()
                if ring_s > 0.9:
                    cr.set_source_rgba(0.06, 0.07, 0.09, 0.90 * am)
                    cr.fill_preserve()
                cr.set_source_rgba(r, g, b, af * am)
                cr.stroke()
        elif kind == "repeater":
            cr.arc(sx, sy, rad * 0.85, 0.0, math.tau)
            cr.set_source_rgba(0.06, 0.07, 0.09, 0.85 * am)
            cr.fill_preserve()
            cr.set_source_rgba(r, g, b, 0.88 * am)
            cr.stroke()
            for dy_c in (-rad * 0.18, rad * 0.22):
                cr.move_to(sx - rad * 0.40, sy + dy_c + rad * 0.15)
                cr.line_to(sx, sy + dy_c - rad * 0.18)
                cr.line_to(sx + rad * 0.40, sy + dy_c + rad * 0.15)
                cr.stroke()
        elif kind == "host":
            for sc, ang_off, fa in ((1.10, 0.0, 0.96), (0.64, math.pi * 0.25, 0.45)):
                cr.new_path()
                for k in range(4):
                    a = math.tau * k / 4.0 + ang_off
                    px, py = sx + math.cos(a) * rad * sc, sy + math.sin(a) * rad * sc
                    cr.move_to(px, py) if k == 0 else cr.line_to(px, py)
                cr.close_path()
                if fa > 0.6:
                    cr.set_source_rgba(0.06, 0.07, 0.09, 0.94 * am)
                    cr.fill_preserve()
                cr.set_source_rgba(r, g, b, fa * am)
                cr.stroke()
        elif kind == "my_app":
            _cairo_round_rect(cr, sx - rad * 0.82, sy - rad * 0.62, rad * 1.64, rad * 1.24, rad * 0.34)
            cr.set_source_rgba(0.05, 0.06, 0.09, 0.92 * am)
            cr.fill_preserve()
            cr.set_source_rgba(r, g, b, 0.95 * am)
            cr.stroke()
            cr.arc(sx, sy, rad * 0.24, 0.0, math.tau)
            cr.set_source_rgba(r, g, b, 0.95 * am)
            cr.fill()
        elif kind == "wan":
            cr.new_path()
            cr.move_to(sx, sy - rad * 1.28)
            cr.line_to(sx + rad * 1.0, sy)
            cr.line_to(sx, sy + rad * 1.28)
            cr.line_to(sx - rad * 1.0, sy)
            cr.close_path()
            cr.set_source_rgba(r * 0.16, g * 0.22, b * 0.26, 0.90 * am)
            cr.fill_preserve()
            cr.set_source_rgba(r, g, b, 0.98 * am)
            cr.stroke()
            cr.arc(sx, sy, rad * 0.42, 0.0, math.tau)
            cr.stroke()
        elif kind == "remote":
            cr.arc(sx, sy, rad * 0.82, 0.0, math.tau)
            cr.set_source_rgba(0.04, 0.08, 0.12, 0.88 * am)
            cr.fill_preserve()
            cr.set_source_rgba(r, g, b, 0.92 * am)
            cr.stroke()
            cr.save()
            cr.translate(sx, sy)
            cr.scale(1.0, 0.42)
            cr.arc(0.0, 0.0, rad * 0.82, 0.0, math.tau)
            cr.stroke()
            cr.restore()
        elif kind == "dns":
            cr.new_path()
            for k in range(3):
                a = math.tau * k / 3.0 - math.pi * 0.5
                px, py = sx + math.cos(a) * rad, sy + math.sin(a) * rad
                cr.move_to(px, py) if k == 0 else cr.line_to(px, py)
            cr.close_path()
            cr.set_source_rgba(0.05, 0.06, 0.08, 0.90 * am)
            cr.fill_preserve()
            cr.set_source_rgba(r, g, b, 0.90 * am)
            cr.stroke()
        elif role == "MOBILE / TÉLÉPHONE":
            pw, ph = rad * 0.95, rad * 1.55
            _cairo_round_rect(cr, sx - pw * 0.5, sy - ph * 0.5, pw, ph, pw * 0.28)
            cr.set_source_rgba(0.06, 0.06, 0.08, 0.92 * am)
            cr.fill_preserve()
            cr.set_source_rgba(r, g, b, (0.95 if active else 0.52) * am)
            cr.stroke()
            cr.arc(sx, sy + ph * 0.30, max(1.2, pw * 0.12), 0.0, math.tau)
            cr.set_source_rgba(r, g, b, (0.90 if active else 0.45) * am)
            cr.fill()
        else:
            cr.arc(sx, sy, rad * 0.86, 0.0, math.tau)
            cr.set_source_rgba(0.05, 0.06, 0.08, 0.88 * am)
            cr.fill_preserve()
            cr.set_source_rgba(r, g, b, (0.92 if active else 0.50) * am)
            cr.stroke()
            cr.arc(sx, sy, rad * 0.32, 0.0, math.tau)
            cr.set_source_rgba(r, g, b, (0.86 if active else 0.42) * am)
            cr.fill()

        if selected or hovered:
            cr.set_dash([4.0, 3.0] if hovered and not selected else [])
            cr.arc(sx, sy, rad + (8.0 if selected else 5.0), 0.0, math.tau)
            cr.set_source_rgba(r, g, b, 0.95 if selected else 0.68)
            cr.set_line_width(1.45 if selected else 1.05)
            cr.stroke()
            cr.set_dash([])

    def _draw_zone_ring(
        self,
        cr: cairo.Context,
        proj_fn: Any,
        cx: float,
        cy: float,
        cz: float,
        radius: float,
        col: Tuple[float, float, float],
        title: str,
        label_y_off: float = 0.0,
    ) -> None:
        r, g, b = col
        cr.new_path()
        started = False
        for s in range(49):
            a = math.tau * s / 48.0
            p = proj_fn((cx + math.cos(a) * radius, cy, cz + math.sin(a) * radius))
            if p is None:
                started = False
                continue
            cr.move_to(p[0], p[1]) if not started else cr.line_to(p[0], p[1])
            started = True
        cr.close_path()
        cr.set_source_rgba(r, g, b, 0.04)
        cr.fill_preserve()
        cr.set_source_rgba(r, g, b, 0.25)
        cr.set_line_width(1.15)
        cr.set_dash([6.0, 5.0])
        cr.stroke()
        cr.set_dash([])
        if title:
            lp = proj_fn((cx, cy + label_y_off, cz - radius * 0.80))
            if lp is not None:
                cr.set_font_size(9.5)
                ext = cr.text_extents(title)
                cr.set_source_rgba(r, g, b, 0.84)
                cr.move_to(lp[0] - ext.width * 0.5, lp[1] + 13.0)
                cr.show_text(title)

    @staticmethod
    def _rect_overlaps(a: Tuple[float, float, float, float], b: Tuple[float, float, float, float]) -> bool:
        return not (a[2] <= b[0] or a[0] >= b[2] or a[3] <= b[1] or a[1] >= b[3])

    def _on_draw(self, widget: Gtk.Widget, cr: cairo.Context) -> bool:
        alloc = widget.get_allocation()
        w = max(1.0, float(alloc.width))
        h = max(1.0, float(alloc.height))
        pal = self._palette()
        br, bg, bb = pal["bg"]
        ar, ag, ab = pal["accent"]
        fgr, fgg, fgb = pal["fg"]
        mr, mg, mb = pal["muted"]

        pat_bg = cairo.RadialGradient(w * 0.5, h * 0.46, 25.0, w * 0.5, h * 0.5, max(w, h) * 0.82)
        pat_bg.add_color_stop_rgba(0.0, br * 1.45 + ar * 0.03, bg * 1.45 + ag * 0.03, bb * 1.45 + ab * 0.03, 1.0)
        pat_bg.add_color_stop_rgba(1.0, br * 0.48, bg * 0.48, bb * 0.48, 1.0)
        cr.set_source(pat_bg)
        cr.rectangle(0.0, 0.0, w, h)
        cr.fill()

        focus_t = (self.focus[0], self.focus[1], self.focus[2])

        def _proj(p: Tuple[float, float, float]) -> Optional[Tuple[float, float, float, float]]:
            return project_point_3d(p, focus_t, self.yaw, self.pitch, self.distance, w, h)

        cr.select_font_face("JetBrains Mono", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)

        # Sol minimaliste : deux axes très discrets (fini la grille bruyante 13×13)
        floor_y = -0.55 if self.view_mode != "radar" else -0.35
        cr.set_line_width(0.8)
        cr.set_source_rgba(ar, ag, ab, 0.07)
        p1, p2 = _proj((-9.0, floor_y, 0.0)), _proj((9.0, floor_y, 0.0))
        if p1 and p2:
            cr.move_to(p1[0], p1[1]); cr.line_to(p2[0], p2[1]); cr.stroke()
        p3, p4 = _proj((0.0, floor_y, -6.5)), _proj((0.0, floor_y, 6.5))
        if p3 and p4:
            cr.move_to(p3[0], p3[1]); cr.line_to(p4[0], p4[1]); cr.stroke()

        # Plateformes de zones 3D recalées sur la nouvelle géométrie
        if self.view_mode == "topology":
            self._draw_zone_ring(cr, _proj, -5.2, floor_y + 0.02, -1.6, 2.85, pal["me"], "MOI", 0.0)
            self._draw_zone_ring(cr, _proj, 5.4, floor_y + 0.02, -0.6, 3.25, pal["other"], "AUTRES (LAN / WI-FI)", 0.0)
            self._draw_zone_ring(cr, _proj, 0.0, 2.45, 3.6, 3.95, pal["external"], "EXTÉRIEUR (INTERNET)", 0.0)
        elif self.view_mode == "radar":
            for rr in (1.6, 2.4, 3.8, 5.4, 6.8):
                self._draw_zone_ring(cr, _proj, 0.0, floor_y + 0.02, 0.0, rr, pal["external"] if rr > 4.8 else pal["me"], "", 0.0)
            sw_a = self.phase * 0.85
            pc = _proj((0.0, floor_y + 0.04, 0.0))
            pe1 = _proj((math.cos(sw_a) * 6.8, floor_y + 0.04, math.sin(sw_a) * 6.8))
            pe2 = _proj((math.cos(sw_a - 0.30) * 6.8, floor_y + 0.04, math.sin(sw_a - 0.30) * 6.8))
            if pc and pe1 and pe2:
                cr.move_to(pc[0], pc[1]); cr.line_to(pe1[0], pe1[1]); cr.line_to(pe2[0], pe2[1]); cr.close_path()
                cr.set_source_rgba(ar, ag, ab, 0.07)
                cr.fill()
        else:
            self._draw_zone_ring(cr, _proj, 0.0, 1.95, 3.1, 4.1, pal["external"], "RÉSEAU EXTÉRIEUR (INTERNET)", 0.0)

        # Projection des nœuds visibles
        proj_map: Dict[str, Tuple[float, float, float, float]] = {}
        for nid, nd in self._node_map.items():
            if not self._is_node_visible(nd):
                continue
            pr = _proj(self._node_pos(nid))
            if pr is not None:
                proj_map[nid] = pr

        # Voisins directs de la sélection pour l'effet spotlight
        edges = list(self.graph.get("edges") or [])
        connected_ids: Optional[Set[str]] = None
        if self.selected_id and self.selected_id in proj_map:
            connected_ids = {self.selected_id}
            for e in edges:
                es, ed = str(e["src"]), str(e["dst"])
                if es in proj_map and ed in proj_map:
                    if es == self.selected_id:
                        connected_ids.add(ed)
                    elif ed == self.selected_id:
                        connected_ids.add(es)

        # Arêtes courbes de Bézier (anti-spaghetti `flow`)
        edges_draw = []
        for e in edges:
            es, ed = str(e["src"]), str(e["dst"])
            ps, pd = proj_map.get(es), proj_map.get(ed)
            if ps and pd:
                edges_draw.append(((ps[2] + pd[2]) * 0.5, e, ps, pd))
        edges_draw.sort(key=lambda item: item[0], reverse=True)

        for idx_e, (_dp, e, ps, pd) in enumerate(edges_draw):
            es, ed = str(e["src"]), str(e["dst"])
            ek = str(e.get("kind") or "lan")
            act = bool(e.get("active", True))
            is_sel = self.selected_id in (es, ed)
            is_hov = self.hover_id in (es, ed)
            if ek == "flow" and not (is_sel or is_hov or self.view_mode == "external"):
                continue

            if ek in ("wan", "remote", "flow"):
                er, eg, eb = pal["external"]
            elif ek == "my_app":
                er, eg, eb = pal["me"]
            elif ek in ("uplink", "repeater", "dns"):
                er, eg, eb = pal["infra"]
            else:
                er, eg, eb = pal["other"]

            if ek == "flow":
                alpha_l = 0.72 if (is_sel or is_hov) else 0.18
                cr.set_dash([4.0, 4.0])
            elif connected_ids is not None and not is_sel:
                alpha_l = 0.07
                cr.set_dash([] if act else [3.0, 4.0])
            else:
                alpha_l = 0.84 if (is_sel or is_hov) else (0.36 if act else 0.14)
                cr.set_dash([] if act else [3.0, 4.0])

            x0, y0 = ps[0], ps[1]
            x2, y2 = pd[0], pd[1]
            dist_2d = math.hypot(x2 - x0, y2 - y0)
            lift = min(38.0, dist_2d * 0.14)
            cx_q = (x0 + x2) * 0.5
            cy_q = (y0 + y2) * 0.5 - lift
            c1x = x0 + (2.0 / 3.0) * (cx_q - x0)
            c1y = y0 + (2.0 / 3.0) * (cy_q - y0)
            c2x = x2 + (2.0 / 3.0) * (cx_q - x2)
            c2y = y2 + (2.0 / 3.0) * (cy_q - y2)

            cr.set_source_rgba(er, eg, eb, alpha_l)
            cr.set_line_width(2.0 if (is_sel or is_hov) else (1.45 if ek in ("uplink", "wan") else 1.0))
            cr.move_to(x0, y0)
            cr.curve_to(c1x, c1y, c2x, c2y, x2, y2)
            cr.stroke()
            cr.set_dash([])

            show_dot = act and (is_sel or is_hov or (connected_ids is None and ek in ("uplink", "wan", "remote")))
            if show_dot:
                t_p = (self.phase * (0.45 if ek in ("uplink", "wan") else 0.30) + idx_e * 0.19) % 1.0
                mt = 1.0 - t_p
                px = mt * mt * x0 + 2.0 * mt * t_p * cx_q + t_p * t_p * x2
                py = mt * mt * y0 + 2.0 * mt * t_p * cy_q + t_p * t_p * y2
                cr.arc(px, py, 2.7 if (is_sel or is_hov) else 2.0, 0.0, math.tau)
                cr.set_source_rgba(min(1.0, er + 0.3), min(1.0, eg + 0.3), min(1.0, eb + 0.3), 0.94)
                cr.fill()

        # Passe 1 : formes des nœuds triés du plus loin au plus proche
        draw_nodes = [(pr[2], nid, self._node_map[nid], pr) for nid, pr in proj_map.items()]
        draw_nodes.sort(key=lambda item: item[0], reverse=True)

        self._hit_targets = []
        node_meta_for_labels = []
        for depth, nid, nd, (sx, sy, _dz, sc) in draw_nodes:
            kind = str(nd.get("kind") or "lan")
            base_r = 21.0 if kind in ("gateway", "wan") else (19.0 if kind == "host" else (12.5 if kind == "my_app" else 13.5))
            rad = max(7.5, min(28.0, base_r * (sc / 64.0)))
            active = bool(nd.get("online", True)) and str(nd.get("state") or "") not in ("UNKNOWN", "FAILED")
            col = self._node_color(nd)
            is_sel = nid == self.selected_id
            is_hov = nid == self.hover_id
            alpha_mul = 1.0 if (connected_ids is None or nid in connected_ids or is_hov) else 0.25

            self._draw_node_shape(cr, nd, sx, sy, rad, col, active, is_sel, is_hov, alpha_mul=alpha_mul)
            self._hit_targets.append((nid, sx, sy, rad, depth))
            node_meta_for_labels.append((depth, nid, nd, sx, sy, rad, col, active, is_sel, is_hov, alpha_mul))

        # Passe 2 : moteur anti-collision 2D des labels (zéro texte superposé)
        def _lbl_priority(item: Any) -> Tuple[int, float]:
            depth, nid, nd, _sx, _sy, _rad, _col, _act, is_sel, is_hov, _am = item
            kind = str(nd.get("kind") or "lan")
            if is_sel or is_hov:
                return (0, depth)
            if kind in ("host", "gateway", "wan"):
                return (1, depth)
            if kind in ("my_app", "remote") or nd.get("owner") == "me":
                return (2, depth)
            if kind in ("repeater", "dns"):
                return (3, depth)
            return (4, depth)

        node_meta_for_labels.sort(key=_lbl_priority)
        placed_rects: List[Tuple[float, float, float, float]] = [
            (0.0, 0.0, w, 60.0),
            (0.0, max(60.0, h - 54.0), w, h),
        ]

        for depth, nid, nd, sx, sy, rad, col, active, is_sel, is_hov, alpha_mul in node_meta_for_labels:
            kind = str(nd.get("kind") or "lan")
            prio = _lbl_priority((depth, nid, nd, sx, sy, rad, col, active, is_sel, is_hov, alpha_mul))[0]
            if connected_ids is not None and prio >= 3 and nid not in connected_ids:
                continue

            raw_lbl = str(nd.get("label") or nid)
            lbl_txt = raw_lbl if (is_sel or is_hov or len(raw_lbl) <= 18) else f"{raw_lbl[:17]}…"
            show_sub = bool(is_sel or is_hov or kind in ("host", "gateway", "wan") or self.distance < 10.5)
            sub_txt = ""
            if show_sub:
                rtt = nd.get("rtt_ms")
                if kind in ("host", "gateway", "wan", "dns", "lan"):
                    sub_txt = str(nd.get("ip") or "")
                elif kind == "remote":
                    sub_txt = str(nd.get("vendor") or "")
                if rtt is not None and kind not in ("host",):
                    sub_txt = f"{sub_txt} · {rtt}ms" if sub_txt else f"{rtt}ms"

            fsize = 9.8 if (is_sel or is_hov or kind in ("host", "gateway", "wan")) else 8.7
            cr.set_font_size(fsize)
            ext = cr.text_extents(lbl_txt)
            lw = ext.width + 10.0
            lh = fsize + 6.0

            sub_w = 0.0
            if sub_txt:
                cr.set_font_size(7.8)
                sub_w = cr.text_extents(sub_txt).width + 8.0
            box_w = max(lw, sub_w)
            box_h = lh + (11.0 if sub_txt else 0.0)

            pad = 4.0
            candidates = (
                (sx - box_w * 0.5, sy + rad + 5.0),           # dessous
                (sx - box_w * 0.5, sy - rad - box_h - 5.0),   # dessus
                (sx + rad + 7.0, sy - box_h * 0.5),           # droite
                (sx - rad - box_w - 7.0, sy - box_h * 0.5),   # gauche
            )
            chosen: Optional[Tuple[float, float, float, float]] = None
            chosen_with_sub = False
            for cx_l, cy_l in candidates:
                cx_c = max(8.0, min(w - 8.0 - box_w, cx_l))
                rect = (cx_c, cy_l, cx_c + box_w, cy_l + box_h)
                if not any(self._rect_overlaps((rect[0] - pad * 0.5, rect[1] - 1.5, rect[2] + pad * 0.5, rect[3] + 1.5), pr) for pr in placed_rects):
                    chosen = rect
                    chosen_with_sub = bool(sub_txt)
                    break
            if chosen is None and sub_txt:
                for cx_l, cy_l in candidates:
                    cx_c = max(8.0, min(w - 8.0 - lw, cx_l))
                    rect = (cx_c, cy_l, cx_c + lw, cy_l + lh)
                    if not any(self._rect_overlaps(rect, pr) for pr in placed_rects):
                        chosen = rect
                        chosen_with_sub = False
                        break
            if chosen is None:
                if prio >= 3:
                    continue
                cx_c = max(8.0, min(w - 8.0 - lw, sx - lw * 0.5))
                cy_c = sy + rad + 5.0
                chosen = (cx_c, cy_c, cx_c + lw, cy_c + lh)
                chosen_with_sub = False

            placed_rects.append(chosen)
            rx, ry, rw_x, rh_y = chosen
            rw = rw_x - rx
            rh = rh_y - ry

            _cairo_round_rect(cr, rx, ry, rw, rh, 4.5)
            cr.set_source_rgba(br * 0.60, bg * 0.60, bb * 0.60, 0.78 * max(0.35, alpha_mul))
            cr.fill()
            if is_sel or is_hov:
                cr.set_source_rgba(col[0], col[1], col[2], 0.65)
                cr.set_line_width(0.9)
                _cairo_round_rect(cr, rx, ry, rw, rh, 4.5)
                cr.stroke()

            cr.set_font_size(fsize)
            cr.set_source_rgba(fgr, fgg, fgb, (0.98 if (is_sel or is_hov or active) else 0.72) * max(0.35, alpha_mul))
            cr.move_to(rx + (rw - ext.width) * 0.5, ry + fsize + 1.5)
            cr.show_text(lbl_txt)

            if chosen_with_sub and sub_txt:
                cr.set_font_size(7.8)
                sext = cr.text_extents(sub_txt)
                cr.set_source_rgba(
                    col[0] if is_sel else mr,
                    col[1] if is_sel else mg,
                    col[2] if is_sel else mb,
                    0.86 * max(0.35, alpha_mul),
                )
                cr.move_to(rx + (rw - sext.width) * 0.5, ry + lh + 8.0)
                cr.show_text(sub_txt)

        if (self.graph.get("meta") or {}).get("synthetic"):
            cr.set_font_size(9.0)
            cr.set_source_rgba(mr, mg, mb, 0.70)
            cr.move_to(18.0, 68.0)
            cr.show_text("MODE DÉMO (DRY RUN)")

        return False


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Project_K — Map Réseau 3D & Trafic Extérieur")
    parser.add_argument("--self-test", "--check", dest="self_test", action="store_true")
    parser.add_argument("--dry-run", dest="dry_run", action="store_true")
    args = parser.parse_args(argv)

    if args.self_test:
        scanner = NetworkTopologyScanner()
        g = scanner.scan(dry_run=True)
        layouts = compute_network_layouts(g)
        ids = {str(n["id"]) for n in g["nodes"]}
        assert set(layouts["topology"].keys()) == ids
        assert set(layouts["external"].keys()) == ids
        assert set(layouts["radar"].keys()) == ids
        win = NetMap3DWindow(standalone=False, dry_run=True)
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = 0, 0, 960, 540
        win.set_default_size(960, 540)
        win.show_all()
        while Gtk.events_pending():
            Gtk.main_iteration()
        win.canvas.size_allocate(rect)
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 960, 540)
        win._on_draw(win.canvas, cairo.Context(surf))
        assert any(bytes(surf.get_data())), "NetMap3D rendered blank frame"
        win.destroy()
        print(f"NETMAP3D SELF-TEST OK ({len(g['nodes'])} nodes, {len(g['edges'])} edges)")
        return 0

    win = NetMap3DWindow(standalone=True, dry_run=args.dry_run)
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
