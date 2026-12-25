#!/usr/bin/env python3
"""
Project_K — Map Réseau 3D Interactive (`overlay-os/spatial/pk-netmap3d.py`).
Cartographie 3D temps réel du réseau local (hôte, passerelle/box, voisins LAN,
relais DNS, passerelle WAN et connexions actives) harmonisée à l'esthétique
monochrome + accent du thème actif Project_K (`ThemeEngine`).
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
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

# Prefixes IEEE OUI publics (aucune adresse MAC personnelle complète)
OUI_VENDORS: Dict[str, str] = {
    # Sagemcom / Bouygues / Freebox / Orange
    "D0:5A:00": "Sagemcom / Box",
    "E0:69:95": "Sagemcom",
    "9C:97:26": "Sagemcom",
    "B8:26:6C": "Sagemcom",
    "14:0C:76": "Freebox SAS",
    "68:A3:78": "Freebox SAS",
    "F4:CA:E5": "Freebox SAS",
    "34:8A:AE": "Orange / Livebox",
    "5C:33:8E": "Orange / Livebox",
    "A0:1B:29": "SFR / Box",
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
    # Routeurs / Switchs / AP
    "50:C7:BF": "TP-Link",
    "C0:25:E9": "TP-Link",
    "98:DA:C4": "TP-Link",
    "18:E8:29": "Ubiquiti",
    "78:8A:20": "Ubiquiti",
    "B4:FB:E4": "Ubiquiti",
    "20:4E:7F": "Netgear",
    "A0:40:A0": "Netgear",
    # Mobile / IoT / Consoles / NAS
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

_PING_TIME_RE = re.compile(r"time[=<]\s*([0-9]+(?:\.[0-9]+)?)\s*ms", re.I)
_PING_AVG_RE = re.compile(r"=\s*[0-9.]+/([0-9.]+)/[0-9.]+/[0-9.]+\s*ms", re.I)
_SS_PROC_RE = re.compile(r'users:\(\("([^"]+)"')
_IPV4_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")


def lookup_oui_vendor(mac: str) -> str:
    """Résout le constructeur à partir du préfixe OUI (XX:XX:XX)."""
    clean = re.sub(r"[^0-9A-Fa-f]", "", mac or "").upper()
    if len(clean) < 6:
        return "Constructeur inconnu"
    prefix = f"{clean[0:2]}:{clean[2:4]}:{clean[4:6]}"
    return OUI_VENDORS.get(prefix, "Constructeur inconnu")


def classify_device_role(kind: str, vendor: str, hostname: str, services: List[str]) -> str:
    """Attribue un rôle lisible à chaque nœud réseau."""
    if kind == "host":
        return "PC LOCAL"
    if kind == "gateway":
        return "ROUTEUR / BOX"
    if kind == "dns":
        return "DNS"
    if kind == "wan":
        return "INTERNET / WAN"
    if kind == "connection":
        return "CONNEXION ACTIVE"

    blob = " ".join([vendor, hostname] + list(services or [])).lower()
    if any(k in blob for k in ("sagemcom", "freebox", "livebox", "ubiquiti", "netgear", "router", "box")):
        return "ROUTEUR / BOX"
    if any(k in blob for k in ("synology", "qnap", "nas", "server", "smb", "nfs", "ssh")):
        return "NAS / SERVEUR"
    if any(k in blob for k in ("printer", "ipp", "epson", "canon", "brother")):
        return "IMPRIMANTE"
    if any(k in blob for k in ("apple", "iphone", "ipad", "samsung", "xiaomi", "oneplus", "pixel", "android")):
        return "MOBILE / TABLETTE"
    if any(k in blob for k in ("googlecast", "chromecast", "spotify", "airplay", "sony", "nintendo", "lg", "tv")):
        return "MEDIA / CAST"
    if any(k in blob for k in ("asus", "msi", "gigabyte", "asrock", "dell", "lenovo", "hp", "intel", "realtek", "valve")):
        return "PC / WORKSTATION"
    return "APPAREIL LAN"


def measure_ping_ms(host: str, count: int = 1, timeout_s: int = 1) -> Optional[float]:
    """Exécute un ping court et retourne la latence moyenne en ms (ou None)."""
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
        socket.setdefaulttimeout(0.25)
        try:
            host, _, _ = socket.gethostbyaddr(ip)
            return host.split(".")[0][:28]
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


def _browse_avahi_services(timeout_s: float = 1.5) -> Dict[str, Tuple[str, List[str]]]:
    """Enrichit noms mDNS et services si avahi-browse est disponible."""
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
    """Envoie des sondes UDP non bloquantes courtes pour peupler la table ARP/neigh du /24."""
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
                sock.sendto(b"", (ip, 9))
        except Exception:
            pass

    with ThreadPoolExecutor(max_workers=48) as ex:
        futs = [ex.submit(_probe, ip) for ip in targets]
        for f in futs:
            if time.monotonic() > deadline:
                break
            try:
                f.result(timeout=0.1)
            except Exception:
                pass


class NetworkTopologyScanner:
    """Scanner réseau léger basé sur ip/nmcli/ss/ping + /proc/net/dev."""

    def __init__(self) -> None:
        self._last_netdev: Dict[str, Tuple[int, int, float]] = {}

    def read_throughput_kbps(self, iface: str) -> Tuple[float, float]:
        """Lit /proc/net/dev et retourne (download_KB_s, upload_KB_s) sans fork."""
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

    def _synthetic_topology(self) -> Dict[str, Any]:
        nodes: List[Dict[str, Any]] = [
            {
                "id": "host",
                "kind": "host",
                "label": "project-k",
                "ip": "192.168.1.42",
                "ipv6": "fe80::1000",
                "mac": "AA:BB:CC:11:22:33",
                "vendor": "Intel",
                "role": "PC LOCAL",
                "state": "UP",
                "iface": "wlan0",
                "rtt_ms": 0.1,
                "services": ["Hyprland", "Project_K"],
                "details": "Wi-Fi Démo · 86% · 866 Mbit/s",
            },
            {
                "id": "gateway",
                "kind": "gateway",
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
                "id": "dns_1",
                "kind": "dns",
                "label": "DNS 1.1.1.1",
                "ip": "1.1.1.1",
                "ipv6": "",
                "mac": "",
                "vendor": "Cloudflare",
                "role": "DNS",
                "state": "ACTIVE",
                "iface": "wlan0",
                "rtt_ms": 11.2,
                "services": ["DNS"],
                "details": "Résolveur externe",
            },
            {
                "id": "wan",
                "kind": "wan",
                "label": "Internet / WAN",
                "ip": "1.1.1.1",
                "ipv6": "",
                "mac": "",
                "vendor": "Externe",
                "role": "INTERNET / WAN",
                "state": "ONLINE",
                "iface": "wlan0",
                "rtt_ms": 11.2,
                "services": ["WAN"],
                "details": "Sortie fibre / Internet",
            },
            {
                "id": "lan_1",
                "kind": "lan",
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
                "label": "node-desktop",
                "ip": "192.168.1.24",
                "ipv6": "",
                "mac": "30:9C:23:00:00:24",
                "vendor": "MSI",
                "role": "PC / WORKSTATION",
                "state": "STALE",
                "iface": "wlan0",
                "rtt_ms": 5.1,
                "services": [],
                "details": "Cache ARP récent",
            },
            {
                "id": "lan_3",
                "kind": "lan",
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
                "label": "mobile-peer",
                "ip": "192.168.1.68",
                "ipv6": "",
                "mac": "A4:83:E7:00:00:68",
                "vendor": "Apple",
                "role": "MOBILE / TABLETTE",
                "state": "REACHABLE",
                "iface": "wlan0",
                "rtt_ms": 14.5,
                "services": ["airplay"],
                "details": "Appareil mobile Wi-Fi",
            },
            {
                "id": "conn_1",
                "kind": "connection",
                "label": "Discord",
                "ip": "162.159.133.234",
                "ipv6": "",
                "mac": "",
                "vendor": "Flux TCP/UDP",
                "role": "CONNEXION ACTIVE",
                "state": "ESTAB",
                "iface": "wlan0",
                "rtt_ms": 18.0,
                "services": ["443/tcp"],
                "details": "2 sockets établis",
            },
            {
                "id": "conn_2",
                "kind": "connection",
                "label": "GitHub",
                "ip": "140.82.121.4",
                "ipv6": "",
                "mac": "",
                "vendor": "Flux TCP",
                "role": "CONNEXION ACTIVE",
                "state": "ESTAB",
                "iface": "wlan0",
                "rtt_ms": 22.4,
                "services": ["443/tcp", "22/tcp"],
                "details": "1 socket établi",
            },
        ]
        edges: List[Dict[str, Any]] = [
            {"src": "host", "dst": "gateway", "kind": "uplink", "rtt_ms": 2.4, "active": True},
            {"src": "gateway", "dst": "wan", "kind": "wan", "rtt_ms": 11.2, "active": True},
            {"src": "gateway", "dst": "dns_1", "kind": "dns", "rtt_ms": 11.2, "active": True},
            {"src": "gateway", "dst": "lan_1", "kind": "lan", "rtt_ms": 3.8, "active": True},
            {"src": "gateway", "dst": "lan_2", "kind": "lan", "rtt_ms": 5.1, "active": False},
            {"src": "gateway", "dst": "lan_3", "kind": "lan", "rtt_ms": 1.9, "active": True},
            {"src": "gateway", "dst": "lan_4", "kind": "lan", "rtt_ms": 14.5, "active": True},
            {"src": "wan", "dst": "conn_1", "kind": "connection", "rtt_ms": 18.0, "active": True},
            {"src": "wan", "dst": "conn_2", "kind": "connection", "rtt_ms": 22.4, "active": True},
        ]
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
                "device_count": 6,
                "connection_count": 2,
                "wan_rtt_ms": 11.2,
                "synthetic": True,
            },
            "nodes": nodes,
            "edges": edges,
        }

    def scan(self, dry_run: bool = False, active_sweep: bool = False) -> Dict[str, Any]:
        """Scanne la topologie réseau actuelle (repli synthétique en mode dry_run)."""
        if dry_run or os.environ.get("PROJECT_K_DRY_RUN") == "1":
            return self._synthetic_topology()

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
        by_mac: Dict[str, Dict[str, Any]] = {}
        unkeyed: List[Dict[str, Any]] = []
        if isinstance(neigh_raw, list):
            for entry in neigh_raw:
                if not isinstance(entry, dict):
                    continue
                states = [str(s).upper() for s in (entry.get("state") or [])]
                if any(s in ("FAILED", "INCOMPLETE") for s in states):
                    continue
                dst = str(entry.get("dst") or "").strip()
                dev = str(entry.get("dev") or iface).strip()
                mac = str(entry.get("lladdr") or "").upper()
                if not dst or dst.startswith("127.") or dst == "::1":
                    continue
                is_v6 = ":" in dst
                state_txt = states[0] if states else "UNKNOWN"
                if mac:
                    rec = by_mac.setdefault(
                        mac,
                        {"ip": "", "ipv6": "", "mac": mac, "dev": dev, "state": state_txt},
                    )
                    if is_v6:
                        if not rec["ipv6"]:
                            rec["ipv6"] = dst
                    else:
                        rec["ip"] = dst
                        rec["state"] = state_txt
                    if dev:
                        rec["dev"] = dev
                else:
                    unkeyed.append({"ip": "" if is_v6 else dst, "ipv6": dst if is_v6 else "", "mac": "", "dev": dev, "state": state_txt})

        neighbors = list(by_mac.values()) + unkeyed
        nameservers = _read_resolv_nameservers()
        gw_has_dns = bool(gw_ip and gw_ip in nameservers)
        ext_dns = [d for d in nameservers if d != gw_ip and _IPV4_RE.match(d)][:2]

        # Pings parallèles courts
        ping_targets: List[str] = []
        if gw_ip:
            ping_targets.append(gw_ip)
        wan_ip = "1.1.1.1"
        ping_targets.append(wan_ip)
        for d in ext_dns:
            if d not in ping_targets:
                ping_targets.append(d)
        lan_ipv4_for_ping = [
            str(n["ip"])
            for n in neighbors
            if n["ip"] and n["ip"] != gw_ip and n["ip"] != local_ip
        ][:16]
        ping_targets.extend([ip for ip in lan_ipv4_for_ping if ip not in ping_targets])

        rtt_map: Dict[str, Optional[float]] = {}
        hostnames: Dict[str, str] = {}
        if ping_targets:
            with ThreadPoolExecutor(max_workers=16) as ex:
                fut_ping = {ex.submit(measure_ping_ms, ip, 1, 1): ip for ip in ping_targets}
                fut_rdns = {ex.submit(_resolve_hostname_short, ip): ip for ip in lan_ipv4_for_ping}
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

        # Construction des nœuds & arêtes
        local_hostname = socket.gethostname()[:28] or "project-k"
        nodes: List[Dict[str, Any]] = [
            {
                "id": "host",
                "kind": "host",
                "label": local_hostname,
                "ip": local_ip or "127.0.0.1",
                "ipv6": "",
                "mac": local_mac,
                "vendor": lookup_oui_vendor(local_mac),
                "role": "PC LOCAL",
                "state": "UP",
                "iface": iface or "lo",
                "rtt_ms": 0.0,
                "services": [link_type.upper()],
                "details": " · ".join(
                    p for p in [ssid or link_type.upper(), f"{signal}%" if signal else "", rate, freq] if p
                ),
            }
        ]
        edges: List[Dict[str, Any]] = []

        gw_mac = ""
        gw_ipv6 = ""
        gw_state = "REACHABLE"
        for n in neighbors:
            if gw_ip and n["ip"] == gw_ip:
                gw_mac = n["mac"]
                gw_ipv6 = n["ipv6"]
                gw_state = n["state"]
                break

        gw_vendor = lookup_oui_vendor(gw_mac)
        gw_svcs = ["DHCP"] + (["DNS intégré"] if gw_has_dns else [])
        gw_rtt = rtt_map.get(gw_ip) if gw_ip else None
        if gw_ip:
            nodes.append(
                {
                    "id": "gateway",
                    "kind": "gateway",
                    "label": "Passerelle / Box",
                    "ip": gw_ip,
                    "ipv6": gw_ipv6,
                    "mac": gw_mac,
                    "vendor": gw_vendor,
                    "role": "ROUTEUR / BOX",
                    "state": gw_state,
                    "iface": iface or "lo",
                    "rtt_ms": gw_rtt,
                    "services": gw_svcs,
                    "details": "Passerelle par défaut" + (" · DNS intégré" if gw_has_dns else ""),
                }
            )
            edges.append({"src": "host", "dst": "gateway", "kind": "uplink", "rtt_ms": gw_rtt, "active": True})

        wan_rtt = rtt_map.get(wan_ip)
        wan_parent = "gateway" if gw_ip else "host"
        nodes.append(
            {
                "id": "wan",
                "kind": "wan",
                "label": "Internet / WAN",
                "ip": wan_ip,
                "ipv6": "",
                "mac": "",
                "vendor": "WAN Externe",
                "role": "INTERNET / WAN",
                "state": "ONLINE" if wan_rtt is not None else "UNKNOWN",
                "iface": iface or "lo",
                "rtt_ms": wan_rtt,
                "services": ["WAN"],
                "details": f"Sonde {wan_ip}",
            }
        )
        edges.append({"src": wan_parent, "dst": "wan", "kind": "wan", "rtt_ms": wan_rtt, "active": wan_rtt is not None})

        for idx, dip in enumerate(ext_dns, 1):
            did = f"dns_{idx}"
            drtt = rtt_map.get(dip)
            nodes.append(
                {
                    "id": did,
                    "kind": "dns",
                    "label": f"DNS {dip}",
                    "ip": dip,
                    "ipv6": "",
                    "mac": "",
                    "vendor": "Résolveur DNS",
                    "role": "DNS",
                    "state": "ACTIVE" if drtt is not None else "UNKNOWN",
                    "iface": iface or "lo",
                    "rtt_ms": drtt,
                    "services": ["DNS"],
                    "details": "Configuré dans /etc/resolv.conf",
                }
            )
            edges.append({"src": wan_parent, "dst": did, "kind": "dns", "rtt_ms": drtt, "active": drtt is not None})

        # Voisins LAN (hors passerelle et hôte local)
        lan_count = 0
        for n in neighbors:
            nip = n["ip"]
            if gw_ip and nip == gw_ip:
                continue
            if local_ip and nip == local_ip:
                continue
            if not nip and not n["ipv6"]:
                continue
            lan_count += 1
            nid = f"lan_{lan_count}"
            av_host, av_svcs = avahi_map.get(nip, ("", []))
            hname = av_host or hostnames.get(nip, "")
            vendor = lookup_oui_vendor(n["mac"])
            role = classify_device_role("lan", vendor, hname, av_svcs)
            label = hname or (vendor if vendor != "Constructeur inconnu" else f"Hôte {nip or n['ipv6'][:10]}")
            nrtt = rtt_map.get(nip) if nip else None
            is_act = nrtt is not None or n["state"] in ("REACHABLE", "DELAY", "PROBE")
            nodes.append(
                {
                    "id": nid,
                    "kind": "lan",
                    "label": label[:26],
                    "ip": nip or n["ipv6"],
                    "ipv6": n["ipv6"] if nip else "",
                    "mac": n["mac"],
                    "vendor": vendor,
                    "role": role,
                    "state": n["state"],
                    "iface": n["dev"] or iface,
                    "rtt_ms": nrtt,
                    "services": av_svcs,
                    "details": f"Voisin sur {n['dev'] or iface} · état {n['state']}",
                }
            )
            edges.append(
                {
                    "src": "gateway" if gw_ip else "host",
                    "dst": nid,
                    "kind": "lan",
                    "rtt_ms": nrtt,
                    "active": is_act,
                }
            )

        # Connexions actives externes groupées par processus (`ss -tunp`)
        conn_groups: Dict[str, Dict[str, Any]] = {}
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
                    state = cols[1].upper()
                    if state != "ESTAB":
                        continue
                    peer = cols[5]
                    if peer.startswith(("127.", "[::1]", "::1")):
                        continue
                    peer_ip = peer.rsplit(":", 1)[0].strip("[]")
                    peer_port = peer.rsplit(":", 1)[1] if ":" in peer else ""
                    if gw_ip and peer_ip == gw_ip:
                        continue
                    m_proc = _SS_PROC_RE.search(line)
                    pname = m_proc.group(1) if m_proc else (peer_ip or "flux")
                    grp = conn_groups.setdefault(
                        pname,
                        {"count": 0, "ip": peer_ip, "ports": set()},
                    )
                    grp["count"] += 1
                    if peer_port:
                        grp["ports"].add(f"{peer_port}/{proto}")
            except Exception:
                pass

        top_conns = sorted(conn_groups.items(), key=lambda kv: (-kv[1]["count"], kv[0]))[:8]
        for idx, (pname, info) in enumerate(top_conns, 1):
            cid = f"conn_{idx}"
            ports_l = sorted(info["ports"])[:4]
            cnt = int(info["count"])
            nodes.append(
                {
                    "id": cid,
                    "kind": "connection",
                    "label": pname[:22],
                    "ip": str(info["ip"]),
                    "ipv6": "",
                    "mac": "",
                    "vendor": "Flux actif",
                    "role": "CONNEXION ACTIVE",
                    "state": "ESTAB",
                    "iface": iface or "lo",
                    "rtt_ms": None,
                    "services": ports_l,
                    "details": f"{cnt} socket{'s' if cnt > 1 else ''} établi{'s' if cnt > 1 else ''}",
                }
            )
            edges.append({"src": "wan", "dst": cid, "kind": "connection", "rtt_ms": None, "active": True})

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
                "device_count": 1 + (1 if gw_ip else 0) + lan_count,
                "connection_count": len(top_conns),
                "wan_rtt_ms": wan_rtt,
                "synthetic": False,
            },
            "nodes": nodes,
            "edges": edges,
        }


# ── Géométrie & projection 3D ─────────────────────────────────────────────


def compute_network_layouts(graph: Dict[str, Any]) -> Dict[str, Dict[str, Tuple[float, float, float]]]:
    """Calcule les deux dispositions 3D : `topology` (hiérarchique) et `radar` (concentrique)."""
    nodes = graph.get("nodes") or []
    topo: Dict[str, Tuple[float, float, float]] = {}
    radar: Dict[str, Tuple[float, float, float]] = {}

    lans = [n for n in nodes if n.get("kind") == "lan"]
    dnss = [n for n in nodes if n.get("kind") == "dns"]
    conns = [n for n in nodes if n.get("kind") == "connection"]

    for n in nodes:
        nid = str(n["id"])
        kind = str(n.get("kind") or "")
        if kind == "gateway":
            topo[nid] = (0.0, 0.25, 0.0)
            radar[nid] = (0.0, 0.20, -1.65)
        elif kind == "host":
            topo[nid] = (0.0, -0.55, 2.55)
            radar[nid] = (0.0, 0.0, 0.0)
        elif kind == "wan":
            topo[nid] = (0.0, 3.05, -0.65)
            radar[nid] = (0.0, 0.55, -4.40)

    n_lan = max(1, len(lans))
    for i, n in enumerate(lans):
        nid = str(n["id"])
        ang = (math.tau * i / n_lan) + 0.52
        # Évite de coller un voisin LAN exactement devant l'hôte local en vue topologique
        if abs(math.sin(ang) - 1.0) < 0.08:
            ang += 0.35
        r_t = 3.25 + (0.65 if i % 2 == 1 else 0.0)
        y_t = -0.55 if i % 2 == 0 else 0.42
        topo[nid] = (math.cos(ang) * r_t, y_t, math.sin(ang) * r_t)

        rtt = n.get("rtt_ms")
        rtt_bias = min(1.0, max(0.0, (float(rtt) if isinstance(rtt, (int, float)) else 12.0) / 30.0))
        r_r = 2.75 + rtt_bias * 1.05
        ang_r = math.tau * i / n_lan + 0.3
        radar[nid] = (math.cos(ang_r) * r_r, 0.12 if i % 2 == 0 else -0.18, math.sin(ang_r) * r_r)

    for i, n in enumerate(dnss):
        nid = str(n["id"])
        ang = math.pi * (0.28 + 0.44 * ((i + 0.5) / max(1, len(dnss))))
        topo[nid] = (math.cos(ang) * 1.75, 1.95, -math.sin(ang) * 1.65)
        ang_r = -math.pi * 0.5 + (i + 1) * 0.55
        radar[nid] = (math.cos(ang_r) * 4.35, 0.42, math.sin(ang_r) * 4.35)

    n_conn = max(1, len(conns))
    for i, n in enumerate(conns):
        nid = str(n["id"])
        span = min(2.35, 0.55 * n_conn + 0.45)
        t = 0.5 if n_conn == 1 else (i / (n_conn - 1))
        ang = -math.pi * 0.5 + (t - 0.5) * span
        r_c = 4.65 + (0.45 if i % 2 else 0.0)
        y_c = 2.25 + (0.72 if i % 2 else 0.0)
        topo[nid] = (math.cos(ang) * r_c, y_c, math.sin(ang) * r_c - 0.5)
        ang_r = math.tau * i / n_conn - math.pi * 0.5
        radar[nid] = (math.cos(ang_r) * 5.35, 0.16, math.sin(ang_r) * 5.35)

    return {"topology": topo, "radar": radar}


def project_point_3d(
    pos: Tuple[float, float, float],
    focus: Tuple[float, float, float],
    yaw: float,
    pitch: float,
    distance: float,
    width: float,
    height: float,
) -> Optional[Tuple[float, float, float, float]]:
    """Projection perspective 3D → `(sx, sy, depth, scale)`."""
    dx = pos[0] - focus[0]
    dy = pos[1] - focus[1]
    dz = pos[2] - focus[2]

    cy, sy = math.cos(yaw), math.sin(yaw)
    cp, sp = math.cos(pitch), math.sin(pitch)

    x1 = dx * cy - dz * sy
    z1 = dx * sy + dz * cy
    y2 = dy * cp - z1 * sp
    z2 = dy * sp + z1 * cp + distance

    if z2 <= 0.35:
        return None
    fov = min(width, height) * 0.92
    scale = fov / z2
    return (width * 0.5 + x1 * scale, height * 0.52 - y2 * scale, z2, scale)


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

        self.graph: Dict[str, Any] = self.scanner.scan(dry_run=True) if self.dry_run else self.scanner.scan(dry_run=False, active_sweep=False)
        self.layouts = compute_network_layouts(self.graph)
        self._node_map: Dict[str, Dict[str, Any]] = {}
        self._rebuild_index()

        self.view_mode = "topology"
        self.mode_blend = 0.0
        self.mode_target = 0.0
        self.show_connections = True
        self.auto_orbit = False
        self.scanning = False
        self.phase = 0.0

        self.yaw = 0.48
        self.yaw_target = 0.48
        self.pitch = 0.42
        self.pitch_target = 0.42
        self.distance = 10.6
        self.distance_target = 9.8
        self.focus = [0.0, 0.55, 0.15]
        self.focus_target = [0.0, 0.55, 0.15]

        self.selected_id: Optional[str] = None
        self.hover_id: Optional[str] = None
        self._dragging = False
        self._drag_btn = 0
        self._drag_origin = (0.0, 0.0)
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
        self.connect("destroy", self._on_destroy)

        self._refresh_hud_text()
        if not self.dry_run:
            self._tick_id = GLib.timeout_add(40, self._on_tick)
            self._bw_id = GLib.timeout_add(1500, self._on_bw_tick)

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
        p_r, p_g, p_b = c.get("panel_rgb", [18, 20, 26])
        ac = _hex_to_rgb(c.get("accent", "#ffffff"), (255, 255, 255))
        sc = _hex_to_rgb(c.get("accent_secondary", "#38bdf8"), (56, 189, 248))
        fg = _hex_to_rgb(c.get("fg", "#f4f4f5"), (244, 244, 245))
        mut = _hex_to_rgb(c.get("fg_muted", "#a1a1aa"), (161, 161, 170))
        ok = _hex_to_rgb(c.get("mode_local", "#94a3b8"), (148, 163, 184))
        dg = _hex_to_rgb(c.get("danger", "#ef4444"), (239, 68, 68))
        return {
            "bg": (bg_r / 255.0, bg_g / 255.0, bg_b / 255.0),
            "panel": (p_r / 255.0, p_g / 255.0, p_b / 255.0),
            "accent": (ac[0] / 255.0, ac[1] / 255.0, ac[2] / 255.0),
            "sec": (sc[0] / 255.0, sc[1] / 255.0, sc[2] / 255.0),
            "fg": (fg[0] / 255.0, fg[1] / 255.0, fg[2] / 255.0),
            "muted": (mut[0] / 255.0, mut[1] / 255.0, mut[2] / 255.0),
            "ok": (ok[0] / 255.0, ok[1] / 255.0, ok[2] / 255.0),
            "danger": (dg[0] / 255.0, dg[1] / 255.0, dg[2] / 255.0),
        }

    def _node_color(self, kind: str, active: bool = True) -> Tuple[float, float, float]:
        pal = self._palette()
        if kind == "host":
            return pal["fg"]
        if kind == "gateway":
            return pal["accent"]
        if kind == "wan":
            return pal["sec"]
        if kind == "dns":
            return (
                min(1.0, pal["accent"][0] * 0.6 + pal["sec"][0] * 0.4),
                min(1.0, pal["accent"][1] * 0.6 + pal["sec"][1] * 0.4),
                min(1.0, pal["accent"][2] * 0.6 + pal["sec"][2] * 0.4),
            )
        if kind == "connection":
            return pal["sec"]
        return pal["ok"] if active else pal["muted"]

    def _apply_css(self) -> None:
        tc = self.te.get_active_theme()["colors"]
        ac = tc.get("accent", "#e5e7eb")
        sc = tc.get("accent_secondary", ac)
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
            font-size: 10.5px;
            padding: 3px 9px;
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
            font-size: 10.5px;
            font-weight: bold;
            padding: 3px 9px;
            min-height: 24px;
            background-image: none;
            box-shadow: none;
        }}
        .nm-accent {{ color: {ac}; font-weight: bold; font-size: 10.5px; }}
        .nm-sec {{ color: {sc}; font-weight: bold; font-size: 10px; }}
        .nm-muted, .nm-panel label.nm-muted {{ color: #cbd5e1; font-size: 10px; }}
        .nm-title, .nm-panel label.nm-title {{ color: #f8fafc; font-weight: bold; font-size: 12.5px; }}
        .nm-val, .nm-panel label.nm-val {{ color: #f4f4f5; font-size: 10.5px; }}
        .nm-badge {{
            background-color: alpha({ac}, 0.16);
            border: 1px solid alpha({ac}, 0.36);
            border-radius: 6px;
            padding: 2px 7px;
            color: {ac};
            font-size: 9.5px;
            font-weight: bold;
        }}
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
        bar.get_style_context().add_class("nm-bar")

        lbl_brand = Gtk.Label(label="◉ MAP RÉSEAU 3D")
        lbl_brand.get_style_context().add_class("nm-accent")
        bar.pack_start(lbl_brand, False, False, 4)

        self._lbl_telemetry = Gtk.Label(label="")
        self._lbl_telemetry.get_style_context().add_class("nm-muted")
        bar.pack_start(self._lbl_telemetry, False, False, 4)

        center = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self._btn_topo = Gtk.Button(label="Topologie")
        self._btn_topo.set_can_focus(False)
        self._btn_topo.connect("clicked", lambda *_: self.set_view_mode("topology"))
        center.pack_start(self._btn_topo, False, False, 0)

        self._btn_radar = Gtk.Button(label="Radar")
        self._btn_radar.set_can_focus(False)
        self._btn_radar.connect("clicked", lambda *_: self.set_view_mode("radar"))
        center.pack_start(self._btn_radar, False, False, 0)

        self._btn_conns = Gtk.Button(label="Connexions")
        self._btn_conns.set_can_focus(False)
        self._btn_conns.connect("clicked", lambda *_: self.toggle_connections())
        center.pack_start(self._btn_conns, False, False, 0)

        self._btn_orbit = Gtk.Button(label="Orbite")
        self._btn_orbit.set_can_focus(False)
        self._btn_orbit.connect("clicked", lambda *_: self.toggle_orbit())
        center.pack_start(self._btn_orbit, False, False, 0)
        bar.set_center_widget(center)

        btn_close = Gtk.Button(label="×")
        btn_close.get_style_context().add_class("nm-pill")
        btn_close.set_can_focus(False)
        btn_close.set_tooltip_text("Quitter la Map Réseau 3D (Échap)")
        btn_close.connect("clicked", lambda *_: self.destroy())
        bar.pack_end(btn_close, False, False, 0)

        btn_brain = Gtk.Button(label="◈ Cerveau 3D")
        btn_brain.get_style_context().add_class("nm-pill")
        btn_brain.set_can_focus(False)
        btn_brain.set_tooltip_text("Basculer vers le Second Cerveau 3D")
        btn_brain.connect("clicked", lambda *_: self._switch_to_brain())
        bar.pack_end(btn_brain, False, False, 0)

        self._btn_scan = Gtk.Button(label="↻ Scanner")
        self._btn_scan.get_style_context().add_class("nm-pill")
        self._btn_scan.set_can_focus(False)
        self._btn_scan.set_tooltip_text("Scanner le sous-réseau local (F5)")
        self._btn_scan.connect("clicked", lambda *_: self.trigger_scan(active_sweep=True))
        bar.pack_end(self._btn_scan, False, False, 0)

        self._sync_mode_buttons()
        return bar

    def _build_inspector_panel(self) -> Gtk.Widget:
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        panel.set_size_request(290, -1)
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

        self._insp_role = Gtk.Label(label="")
        self._insp_role.set_halign(Gtk.Align.START)
        self._insp_role.get_style_context().add_class("nm-badge")
        panel.pack_start(self._insp_role, False, False, 0)

        self._insp_grid = Gtk.Grid()
        self._insp_grid.set_row_spacing(5)
        self._insp_grid.set_column_spacing(10)
        self._insp_fields: Dict[str, Gtk.Label] = {}
        rows = [
            ("ip", "IPv4"),
            ("ipv6", "IPv6"),
            ("mac", "MAC"),
            ("vendor", "Constructeur"),
            ("rtt", "Latence"),
            ("state", "État"),
            ("iface", "Interface"),
            ("services", "Services"),
            ("details", "Détails"),
        ]
        for r_i, (key, title) in enumerate(rows):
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
            self._insp_grid.attach(kl, 0, r_i, 1, 1)
            self._insp_grid.attach(vl, 1, r_i, 1, 1)
            self._insp_fields[key] = vl
        panel.pack_start(self._insp_grid, False, False, 2)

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
        dock = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        dock.set_halign(Gtk.Align.CENTER)
        dock.set_valign(Gtk.Align.END)
        dock.set_margin_bottom(12)
        dock.set_border_width(6)
        dock.get_style_context().add_class("nm-dock")

        for txt in (
            "◆ PC local",
            "⬡ Passerelle",
            "● LAN",
            "▲ DNS",
            "◈ WAN",
            "○ Flux actifs",
            "·  Glisser: Orbite · Molette: Zoom · Clic: Détails · R: Reset · Tab: Vue · F5: Scanner",
        ):
            lbl = Gtk.Label(label=txt)
            lbl.get_style_context().add_class("nm-muted")
            dock.pack_start(lbl, False, False, 2)
        return dock

    def _sync_mode_buttons(self) -> None:
        for btn, active in (
            (self._btn_topo, self.view_mode == "topology"),
            (self._btn_radar, self.view_mode == "radar"),
            (self._btn_conns, self.show_connections),
            (self._btn_orbit, self.auto_orbit),
        ):
            sc = btn.get_style_context()
            sc.remove_class("nm-pill")
            sc.remove_class("nm-pill-active")
            sc.add_class("nm-pill-active" if active else "nm-pill")

    def _refresh_hud_text(self) -> None:
        m = self.graph.get("meta") or {}
        parts = [str(m.get("iface") or "—")]
        if m.get("ssid"):
            parts.append(str(m["ssid"]))
        parts.append(str(m.get("cidr") or "—"))
        parts.append(f"{int(m.get('device_count') or 0)} appareils")
        if m.get("wan_rtt_ms") is not None:
            parts.append(f"WAN {m['wan_rtt_ms']} ms")
        dl, ul = self._throughput
        parts.append(f"↓ {dl:.0f} · ↑ {ul:.0f} KB/s")
        if self.scanning:
            parts.append("scan…")
        elif self.graph.get("scanned_at"):
            parts.append(f"màj {self.graph['scanned_at']}")
        self._lbl_telemetry.set_text("  ·  ".join(parts))

    def set_view_mode(self, mode: str) -> None:
        self.view_mode = "radar" if mode == "radar" else "topology"
        self.mode_target = 1.0 if self.view_mode == "radar" else 0.0
        if self.view_mode == "radar":
            self.pitch_target = 0.72
            self.distance_target = 10.8
            self.focus_target = [0.0, 0.0, -0.3]
        else:
            self.pitch_target = 0.42
            self.distance_target = 9.8
            self.focus_target = [0.0, 0.55, 0.15]
        self._sync_mode_buttons()
        self.canvas.queue_draw()

    def toggle_connections(self) -> None:
        self.show_connections = not self.show_connections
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
        self._insp_role.set_text(str(nd.get("role") or "APPAREIL"))
        self._insp_fields["ip"].set_text(str(nd.get("ip") or "—"))
        self._insp_fields["ipv6"].set_text(str(nd.get("ipv6") or "—"))
        self._insp_fields["mac"].set_text(str(nd.get("mac") or "—"))
        self._insp_fields["vendor"].set_text(str(nd.get("vendor") or "—"))
        rtt = nd.get("rtt_ms")
        self._insp_fields["rtt"].set_text(f"{rtt} ms" if rtt is not None else "—")
        self._insp_fields["state"].set_text(str(nd.get("state") or "—"))
        self._insp_fields["iface"].set_text(str(nd.get("iface") or "—"))
        svcs = nd.get("services") or []
        self._insp_fields["services"].set_text(", ".join(str(s) for s in svcs) if svcs else "—")
        self._insp_fields["details"].set_text(str(nd.get("details") or "—"))
        self._insp_status.set_text("")
        self._inspector_box.set_no_show_all(False)
        self._inspector_box.show_all()
        self.canvas.queue_draw()

    def _node_pos(self, nid: str) -> Tuple[float, float, float]:
        t_p = self.layouts["topology"].get(nid, (0.0, 0.0, 0.0))
        r_p = self.layouts["radar"].get(nid, t_p)
        b = self.mode_blend
        return (
            t_p[0] + (r_p[0] - t_p[0]) * b,
            t_p[1] + (r_p[1] - t_p[1]) * b,
            t_p[2] + (r_p[2] - t_p[2]) * b,
        )

    def _focus_selected(self) -> None:
        if not self.selected_id or self.selected_id not in self._node_map:
            return
        pos = self._node_pos(self.selected_id)
        self.focus_target = [pos[0], pos[1], pos[2]]
        self.distance_target = min(self.distance_target, 6.8)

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
            cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
            cb.set_text(ip, -1)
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
                    self._insp_status.set_text(
                        f"Réponse moyenne : {ms} ms (3 paquets)" if ms is not None else "Aucune réponse ICMP."
                    )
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
            self.graph = self.scanner.scan(dry_run=True)
            self.layouts = compute_network_layouts(self.graph)
            self._rebuild_index()
            self.scanning = False
            self._btn_scan.set_label("↻ Scanner")
            self._refresh_hud_text()
            self.canvas.queue_draw()
            return

        def _worker() -> None:
            g = self.scanner.scan(dry_run=False, active_sweep=active_sweep)

            def _done() -> bool:
                if self._destroyed:
                    return False
                self.graph = g
                self.layouts = compute_network_layouts(g)
                self._rebuild_index()
                self.scanning = False
                self._btn_scan.set_label("↻ Scanner")
                if self.selected_id and self.selected_id in self._node_map:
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
        if self.auto_orbit and not self._dragging:
            self.yaw_target += 0.0085
        self.yaw += (self.yaw_target - self.yaw) * 0.16
        self.pitch += (self.pitch_target - self.pitch) * 0.16
        self.distance += (self.distance_target - self.distance) * 0.16
        for i in range(3):
            self.focus[i] += (self.focus_target[i] - self.focus[i]) * 0.16
        self.mode_blend += (self.mode_target - self.mode_blend) * 0.14
        self.canvas.queue_draw()
        return True

    def _on_key_press(self, _w: Gtk.Widget, ev: Gdk.EventKey) -> bool:
        kn = Gdk.keyval_name(ev.keyval) or ""
        if kn == "Escape":
            if self.selected_id is not None:
                self._clear_selection()
            else:
                self.destroy()
            return True
        if kn in ("r", "R"):
            self.set_view_mode(self.view_mode)
            self.yaw_target = 0.48
            return True
        if kn == "space":
            self.toggle_orbit()
            return True
        if kn == "Tab":
            self.set_view_mode("radar" if self.view_mode == "topology" else "topology")
            return True
        if kn == "F5":
            self.trigger_scan(active_sweep=True)
            return True
        return False

    def _pick_node(self, x: float, y: float) -> Optional[str]:
        best_id: Optional[str] = None
        best_d = 9999.0
        for nid, sx, sy, rad, _depth in self._hit_targets:
            d = math.hypot(x - sx, y - sy)
            if d <= max(16.0, rad + 8.0) and d < best_d:
                best_d = d
                best_id = nid
        return best_id

    def _on_canvas_press(self, _w: Gtk.Widget, ev: Gdk.EventButton) -> bool:
        self.canvas.grab_focus()
        self._dragging = True
        self._drag_btn = int(ev.button)
        self._drag_origin = (ev.x, ev.y)
        self._drag_last = (ev.x, ev.y)
        self._drag_moved = 0.0
        if ev.type == Gdk.EventType._2BUTTON_PRESS and ev.button == 1:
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
            if self._drag_btn == 1:
                self.yaw_target += dx * 0.008
                self.pitch_target = max(-0.55, min(1.38, self.pitch_target + dy * 0.007))
            elif self._drag_btn in (2, 3):
                scale = max(0.004, self.distance * 0.0016)
                cy, sy = math.cos(self.yaw), math.sin(self.yaw)
                self.focus_target[0] -= (dx * cy) * scale
                self.focus_target[2] += (dx * sy) * scale
                self.focus_target[1] += dy * scale
            self.canvas.queue_draw()
            return True
        prev = self.hover_id
        self.hover_id = self._pick_node(ev.x, ev.y)
        if self.hover_id != prev:
            self.canvas.queue_draw()
        return False

    def _on_canvas_release(self, _w: Gtk.Widget, ev: Gdk.EventButton) -> bool:
        was_click = self._dragging and self._drag_moved < 6.0 and int(ev.button) == 1
        self._dragging = False
        if was_click:
            hit = self._pick_node(ev.x, ev.y)
            if hit:
                self.select_node(hit)
            else:
                self._clear_selection()
        return True

    def _on_canvas_scroll(self, _w: Gtk.Widget, ev: Gdk.EventScroll) -> bool:
        if ev.direction == Gdk.ScrollDirection.UP:
            self.distance_target = max(3.2, self.distance_target - 0.85)
        elif ev.direction == Gdk.ScrollDirection.DOWN:
            self.distance_target = min(20.0, self.distance_target + 0.85)
        self.canvas.queue_draw()
        return True

    def _draw_node_shape(
        self,
        cr: cairo.Context,
        kind: str,
        sx: float,
        sy: float,
        rad: float,
        col: Tuple[float, float, float],
        active: bool,
        selected: bool,
        hovered: bool,
    ) -> None:
        r, g, b = col
        # Halo radial doux
        glow_r = rad * (2.9 if selected else 2.2)
        pat = cairo.RadialGradient(sx, sy, 1.0, sx, sy, glow_r)
        pat.add_color_stop_rgba(0.0, r, g, b, 0.42 if active else 0.20)
        pat.add_color_stop_rgba(0.45, r, g, b, 0.14 if active else 0.06)
        pat.add_color_stop_rgba(1.0, r, g, b, 0.0)
        cr.set_source(pat)
        cr.arc(sx, sy, glow_r, 0.0, math.tau)
        cr.fill()

        cr.set_line_width(1.8 if selected else 1.25)
        if kind == "gateway":
            # Hexagone 3D (box / routeur)
            for ring_s, alpha_f in ((1.0, 0.94), (0.62, 0.50)):
                cr.new_path()
                for k in range(6):
                    a = math.tau * k / 6.0 - math.pi * 0.5
                    px, py = sx + math.cos(a) * rad * ring_s, sy + math.sin(a) * rad * ring_s
                    if k == 0:
                        cr.move_to(px, py)
                    else:
                        cr.line_to(px, py)
                cr.close_path()
                if ring_s == 1.0:
                    cr.set_source_rgba(r * 0.25, g * 0.25, b * 0.25, 0.88)
                    cr.fill_preserve()
                cr.set_source_rgba(r, g, b, alpha_f)
                cr.stroke()
        elif kind == "host":
            # Double losange / octaèdre local
            for sc, ang_off, fill_a in ((1.05, 0.0, 0.90), (0.62, math.pi * 0.25, 0.35)):
                cr.new_path()
                for k in range(4):
                    a = math.tau * k / 4.0 + ang_off
                    px, py = sx + math.cos(a) * rad * sc, sy + math.sin(a) * rad * sc
                    if k == 0:
                        cr.move_to(px, py)
                    else:
                        cr.line_to(px, py)
                cr.close_path()
                if fill_a > 0.5:
                    cr.set_source_rgba(0.06, 0.07, 0.09, 0.92)
                    cr.fill_preserve()
                cr.set_source_rgba(r, g, b, fill_a)
                cr.stroke()
        elif kind == "wan":
            # Balise zénithale WAN
            cr.new_path()
            cr.move_to(sx, sy - rad * 1.25)
            cr.line_to(sx + rad * 0.95, sy)
            cr.line_to(sx, sy + rad * 1.25)
            cr.line_to(sx - rad * 0.95, sy)
            cr.close_path()
            cr.set_source_rgba(r * 0.22, g * 0.22, b * 0.22, 0.86)
            cr.fill_preserve()
            cr.set_source_rgba(r, g, b, 0.96)
            cr.stroke()
            cr.arc(sx, sy, rad * 0.32, 0.0, math.tau)
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.90)
            cr.fill()
        elif kind == "dns":
            # Relais triangulaire DNS
            cr.new_path()
            for k in range(3):
                a = math.tau * k / 3.0 - math.pi * 0.5
                px, py = sx + math.cos(a) * rad, sy + math.sin(a) * rad
                if k == 0:
                    cr.move_to(px, py)
                else:
                    cr.line_to(px, py)
            cr.close_path()
            cr.set_source_rgba(0.05, 0.06, 0.08, 0.90)
            cr.fill_preserve()
            cr.set_source_rgba(r, g, b, 0.92)
            cr.stroke()
        elif kind == "connection":
            # Satellite orbital creux
            cr.arc(sx, sy, rad * 0.72, 0.0, math.tau)
            cr.set_source_rgba(0.05, 0.06, 0.08, 0.80)
            cr.fill_preserve()
            cr.set_source_rgba(r, g, b, 0.88)
            cr.stroke()
            cr.arc(sx, sy, rad * 0.28, 0.0, math.tau)
            cr.set_source_rgba(r, g, b, 0.95)
            cr.fill()
        else:
            # Sphère facettée LAN
            cr.arc(sx, sy, rad * 0.88, 0.0, math.tau)
            cr.set_source_rgba(0.05, 0.06, 0.08, 0.88)
            cr.fill_preserve()
            cr.set_source_rgba(r, g, b, 0.92 if active else 0.50)
            cr.stroke()
            cr.arc(sx, sy, rad * 0.36, 0.0, math.tau)
            cr.set_source_rgba(r, g, b, 0.85 if active else 0.45)
            cr.fill()

        if selected or hovered:
            cr.set_dash([4.0, 3.0] if hovered and not selected else [])
            cr.arc(sx, sy, rad + (7.5 if selected else 5.0), 0.0, math.tau)
            cr.set_source_rgba(r, g, b, 0.95 if selected else 0.65)
            cr.set_line_width(1.4 if selected else 1.0)
            cr.stroke()
            cr.set_dash([])

    def _on_draw(self, widget: Gtk.Widget, cr: cairo.Context) -> bool:
        alloc = widget.get_allocation()
        w = max(1.0, float(alloc.width))
        h = max(1.0, float(alloc.height))
        pal = self._palette()
        ar, ag, ab = pal["accent"]
        sr, sg, sb = pal["sec"]
        br, bg, bb = pal["bg"]
        fgr, fgg, fgb = pal["fg"]
        mr, mg, mb = pal["muted"]

        # Fond obsidienne profond + vignette radiale subtile
        pat_bg = cairo.RadialGradient(w * 0.5, h * 0.48, 20.0, w * 0.5, h * 0.5, max(w, h) * 0.78)
        pat_bg.add_color_stop_rgba(0.0, br * 1.45 + ar * 0.04, bg * 1.45 + ag * 0.04, bb * 1.45 + ab * 0.04, 1.0)
        pat_bg.add_color_stop_rgba(1.0, br * 0.55, bg * 0.55, bb * 0.55, 1.0)
        cr.set_source(pat_bg)
        cr.rectangle(0.0, 0.0, w, h)
        cr.fill()

        focus_t = (self.focus[0], self.focus[1], self.focus[2])

        def _proj(p: Tuple[float, float, float]) -> Optional[Tuple[float, float, float, float]]:
            return project_point_3d(p, focus_t, self.yaw, self.pitch, self.distance, w, h)

        # Grille architecturale + anneaux concentriques
        floor_y = -0.95 if self.mode_blend < 0.5 else -0.25
        cr.set_line_width(0.75)
        for g_i in range(-5, 6):
            p1 = _proj((float(g_i), floor_y, -5.0))
            p2 = _proj((float(g_i), floor_y, 5.0))
            if p1 and p2:
                cr.set_source_rgba(ar, ag, ab, 0.055 if g_i != 0 else 0.11)
                cr.move_to(p1[0], p1[1])
                cr.line_to(p2[0], p2[1])
                cr.stroke()
            p3 = _proj((-5.0, floor_y, float(g_i)))
            p4 = _proj((5.0, floor_y, float(g_i)))
            if p3 and p4:
                cr.set_source_rgba(ar, ag, ab, 0.055 if g_i != 0 else 0.11)
                cr.move_to(p3[0], p3[1])
                cr.line_to(p4[0], p4[1])
                cr.stroke()

        for ring_r in (1.65, 3.25, 4.40, 5.35):
            cr.new_path()
            started = False
            for s in range(65):
                a = math.tau * s / 64.0
                rp = _proj((math.cos(a) * ring_r, floor_y + 0.04, math.sin(a) * ring_r))
                if rp is None:
                    started = False
                    continue
                if not started:
                    cr.move_to(rp[0], rp[1])
                    started = True
                else:
                    cr.line_to(rp[0], rp[1])
            cr.set_source_rgba(ar, ag, ab, 0.12 if ring_r < 4.0 else 0.07)
            cr.set_line_width(0.9)
            cr.stroke()

        # Faisceau de balayage radar en mode Radar
        if self.mode_blend > 0.2:
            sw_a = self.phase * 0.9
            p_c = _proj((0.0, floor_y + 0.05, 0.0))
            p_e1 = _proj((math.cos(sw_a) * 5.4, floor_y + 0.05, math.sin(sw_a) * 5.4))
            p_e2 = _proj((math.cos(sw_a - 0.35) * 5.4, floor_y + 0.05, math.sin(sw_a - 0.35) * 5.4))
            if p_c and p_e1 and p_e2:
                cr.move_to(p_c[0], p_c[1])
                cr.line_to(p_e1[0], p_e1[1])
                cr.line_to(p_e2[0], p_e2[1])
                cr.close_path()
                cr.set_source_rgba(ar, ag, ab, 0.09 * self.mode_blend)
                cr.fill()

        # Projection des nœuds visibles
        proj_map: Dict[str, Tuple[float, float, float, float]] = {}
        for nid, nd in self._node_map.items():
            if nd.get("kind") == "connection" and not self.show_connections:
                continue
            pr = _proj(self._node_pos(nid))
            if pr is not None:
                proj_map[nid] = pr

        # Arêtes + paquets lumineux animés
        edges = list(self.graph.get("edges") or [])
        edges_draw: List[Tuple[float, Dict[str, Any], Tuple[float, float, float, float], Tuple[float, float, float, float]]] = []
        for e in edges:
            if e.get("kind") == "connection" and not self.show_connections:
                continue
            ps = proj_map.get(str(e["src"]))
            pd = proj_map.get(str(e["dst"]))
            if ps and pd:
                edges_draw.append(((ps[2] + pd[2]) * 0.5, e, ps, pd))
        edges_draw.sort(key=lambda item: item[0], reverse=True)

        for idx_e, (_dp, e, ps, pd) in enumerate(edges_draw):
            ek = str(e.get("kind") or "lan")
            act = bool(e.get("active", True))
            is_sel = self.selected_id in (str(e["src"]), str(e["dst"]))
            er, eg, eb = self._node_color("wan" if ek in ("wan", "connection") else ("gateway" if ek == "uplink" else ek), act)
            alpha_l = 0.72 if is_sel else (0.38 if act else 0.16)
            cr.set_source_rgba(er, eg, eb, alpha_l)
            cr.set_line_width(1.9 if is_sel else (1.3 if ek == "uplink" else 1.0))
            if not act:
                cr.set_dash([3.0, 4.0])
            cr.move_to(ps[0], ps[1])
            cr.line_to(pd[0], pd[1])
            cr.stroke()
            cr.set_dash([])

            # Impulsions lumineuses de données sur les liens actifs
            if act:
                t_p = (self.phase * (0.42 if ek == "uplink" else 0.28) + idx_e * 0.23) % 1.0
                px = ps[0] + (pd[0] - ps[0]) * t_p
                py = ps[1] + (pd[1] - ps[1]) * t_p
                cr.arc(px, py, 2.7 if is_sel else 2.0, 0.0, math.tau)
                cr.set_source_rgba(min(1.0, er + 0.35), min(1.0, eg + 0.35), min(1.0, eb + 0.35), 0.90)
                cr.fill()

        # Nœuds triés par profondeur (painter's algorithm)
        draw_nodes: List[Tuple[float, str, Dict[str, Any], Tuple[float, float, float, float]]] = []
        for nid, pr in proj_map.items():
            draw_nodes.append((pr[2], nid, self._node_map[nid], pr))
        draw_nodes.sort(key=lambda item: item[0], reverse=True)

        self._hit_targets = []
        cr.select_font_face("JetBrains Mono", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
        for depth, nid, nd, (sx, sy, _dz, sc) in draw_nodes:
            kind = str(nd.get("kind") or "lan")
            base_r = 22.0 if kind == "gateway" else (19.0 if kind == "host" else (18.0 if kind == "wan" else (13.0 if kind == "connection" else 14.5)))
            rad = max(8.0, min(30.0, base_r * (sc / 72.0)))
            active = str(nd.get("state") or "") not in ("UNKNOWN", "STALE", "FAILED")
            col = self._node_color(kind, active)
            is_sel = nid == self.selected_id
            is_hov = nid == self.hover_id

            self._draw_node_shape(cr, kind, sx, sy, rad, col, active, is_sel, is_hov)
            self._hit_targets.append((nid, sx, sy, rad, depth))

            # Étiquette compacte anti-encombrement
            lbl_txt = str(nd.get("label") or nid)
            rtt = nd.get("rtt_ms")
            sub_txt = str(nd.get("ip") or "")
            if rtt is not None and kind not in ("host",):
                sub_txt = f"{sub_txt} · {rtt}ms" if sub_txt else f"{rtt}ms"
            cr.set_font_size(10.0 if is_sel or kind in ("host", "gateway", "wan") else 9.0)
            ext = cr.text_extents(lbl_txt)
            lx = sx - ext.width * 0.5
            ly = sy + rad + 13.0

            if is_sel or is_hov or kind in ("host", "gateway", "wan"):
                _cairo_round_rect(cr, lx - 5.0, ly - 10.0, ext.width + 10.0, 14.0, 4.0)
                cr.set_source_rgba(br * 0.7, bg * 0.7, bb * 0.7, 0.78)
                cr.fill()
            cr.set_source_rgba(fgr, fgg, fgb, 0.96 if (is_sel or is_hov or active) else 0.72)
            cr.move_to(lx, ly)
            cr.show_text(lbl_txt)

            if sub_txt and (is_sel or is_hov or kind in ("host", "gateway", "wan") or depth < 12.5):
                cr.set_font_size(8.2)
                sext = cr.text_extents(sub_txt)
                cr.set_source_rgba(sr if is_sel else mr, sg if is_sel else mg, sb if is_sel else mb, 0.86)
                cr.move_to(sx - sext.width * 0.5, ly + 11.0)
                cr.show_text(sub_txt)

        # Petit indicateur discret en haut à gauche si dry_run/synthétique
        if (self.graph.get("meta") or {}).get("synthetic"):
            cr.set_font_size(9.0)
            cr.set_source_rgba(mr, mg, mb, 0.72)
            cr.move_to(18.0, 62.0)
            cr.show_text("MODE DÉMO (DRY RUN)")

        return False


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Project_K — Map Réseau 3D Interactive")
    parser.add_argument("--self-test", "--check", dest="self_test", action="store_true")
    parser.add_argument("--dry-run", dest="dry_run", action="store_true")
    args = parser.parse_args(argv)

    if args.self_test:
        scanner = NetworkTopologyScanner()
        g = scanner.scan(dry_run=True)
        layouts = compute_network_layouts(g)
        assert len(g["nodes"]) >= 6 and len(g["edges"]) >= 5
        assert set(layouts["topology"].keys()) == {str(n["id"]) for n in g["nodes"]}
        assert set(layouts["radar"].keys()) == {str(n["id"]) for n in g["nodes"]}
        p = project_point_3d((0.0, 0.25, 0.0), (0.0, 0.5, 0.0), 0.4, 0.4, 9.8, 1280.0, 720.0)
        assert p is not None
        win = NetMap3DWindow(standalone=False, dry_run=True)
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 960, 540)
        cr = cairo.Context(surf)
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = 0, 0, 960, 540
        win.set_default_size(960, 540)
        win.show_all()
        while Gtk.events_pending():
            Gtk.main_iteration()
        win.canvas.size_allocate(rect)
        win._on_draw(win.canvas, cr)
        raw = bytes(surf.get_data())
        assert any(raw), "NetMap3D rendered blank frame"
        win.destroy()
        print(f"NETMAP3D SELF-TEST OK ({len(g['nodes'])} nodes, {len(g['edges'])} edges)")
        return 0

    win = NetMap3DWindow(standalone=True, dry_run=args.dry_run)
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
