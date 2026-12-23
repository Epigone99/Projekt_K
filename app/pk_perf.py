#!/usr/bin/env python3
"""
Project_K — Moniteur de Performances Système Minimaliste & Futuriste (`app/pk_perf.py`).
Télémétrie temps réel (CPU, cœurs, RAM, Swap, température, réseau, disque, top processus)
en lecture directe `/proc` et `/sys`, avec graphiques vectoriels Cairo Wireframe.
"""

from __future__ import annotations

import argparse
from collections import deque
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time
from typing import Any, Deque, Dict, List, Optional, Tuple

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.pk_viewer import BaseMinimalViewerWindow  # noqa: E402
from app.theme_engine import ThemeEngine, _hex_to_rgb  # noqa: E402


def _fmt_rate(bps: float) -> str:
    if bps < 1024:
        return f"{bps:5.0f} B/s"
    if bps < 1024 * 1024:
        return f"{bps / 1024:5.1f} KB/s"
    return f"{bps / (1024 * 1024):5.2f} MB/s"


def _fmt_uptime(seconds: float) -> str:
    s = max(0, int(seconds))
    days, rem = divmod(s, 86400)
    hours, rem = divmod(rem, 3600)
    mins, _ = divmod(rem, 60)
    if days > 0:
        return f"{days}j {hours}h{mins:02d}m"
    if hours > 0:
        return f"{hours}h{mins:02d}m"
    return f"{mins}m"


def _fmt_size_spec(raw: str) -> str:
    val = raw.strip()
    if not val:
        return "—"
    if val.endswith("K") and val[:-1].isdigit():
        kb = int(val[:-1])
        if kb >= 1024 and kb % 1024 == 0:
            return f"{kb // 1024} MiB"
        if kb >= 1024:
            return f"{kb / 1024:.1f} MiB"
        return f"{kb} KiB"
    return val


def inspect_process_metadata(pid: int) -> Dict[str, Any]:
    """Lit en lecture directe /proc les métadonnées (exécutable, dossier, cmdline, état) d'un PID."""
    pdir = Path(f"/proc/{int(pid)}")
    exe = ""
    cwd = ""
    cmdline = ""
    state = "—"

    try:
        exe = os.readlink(pdir / "exe")
    except OSError:
        exe = ""
    try:
        cwd = os.readlink(pdir / "cwd")
    except OSError:
        cwd = ""
    try:
        raw_cmd = (pdir / "cmdline").read_bytes()
        parts = [seg.decode("utf-8", errors="replace") for seg in raw_cmd.split(b"\x00") if seg]
        cmdline = " ".join(parts).strip()
    except OSError:
        cmdline = ""
    try:
        for ln in (pdir / "status").read_text(encoding="utf-8", errors="replace").splitlines():
            if ln.startswith("State:"):
                state = ln.split(":", 1)[1].strip()
                break
    except OSError:
        pass

    clean_exe = exe[:-10].strip() if exe.endswith(" (deleted)") else exe
    location_dir = ""
    if clean_exe:
        parent = Path(clean_exe).parent
        if parent.exists():
            location_dir = str(parent)
    if not location_dir and cwd and Path(cwd).exists():
        location_dir = cwd

    return {
        "pid": int(pid),
        "exe": exe,
        "cwd": cwd,
        "location_dir": location_dir,
        "cmdline": cmdline,
        "state": state,
    }


class SystemTelemetry:
    """Collecteur léger sans sous-processus : lit directement `/proc` et `/sys`."""

    def __init__(self, history_len: int = 60) -> None:
        self.history_len = history_len
        self.page_size_kb = max(1, os.sysconf("SC_PAGE_SIZE") // 1024)
        self.clk_tck = max(1, os.sysconf("SC_CLK_TCK"))
        self.cpu_count = max(1, os.cpu_count() or 1)

        self._prev_cpu: Dict[str, Tuple[int, int]] = {}
        self._prev_net: Optional[Tuple[int, int, float]] = None
        self._prev_proc_ticks: Dict[int, int] = {}
        self._prev_kernel: Optional[Tuple[int, int, float]] = None
        self.last_proc_count: int = 0
        self.last_thread_count: int = 0

        self.cpu_history: Deque[float] = deque([0.0] * history_len, maxlen=history_len)
        self.ram_history: Deque[float] = deque([0.0] * history_len, maxlen=history_len)
        self.swap_history: Deque[float] = deque([0.0] * history_len, maxlen=history_len)
        self.net_rx_history: Deque[float] = deque([0.0] * history_len, maxlen=history_len)
        self.hardware: Dict[str, Any] = self._read_hardware_info()

    @staticmethod
    def _read_proc_stat_bundle() -> Tuple[Dict[str, Tuple[int, int]], int, int]:
        cpus: Dict[str, Tuple[int, int]] = {}
        ctxt = 0
        intr = 0
        try:
            with open("/proc/stat", "r", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("cpu"):
                        parts = line.split()
                        if len(parts) < 5:
                            continue
                        vals = [int(x) for x in parts[1:9]]
                        idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
                        total = sum(vals)
                        cpus[parts[0]] = (total, idle)
                    elif line.startswith("ctxt "):
                        ctxt = int(line.split()[1])
                    elif line.startswith("intr "):
                        intr = int(line.split()[1])
        except (OSError, ValueError, IndexError):
            pass
        return cpus, ctxt, intr

    @classmethod
    def _read_cpu_stat(cls) -> Dict[str, Tuple[int, int]]:
        cpus, _, _ = cls._read_proc_stat_bundle()
        return cpus

    @staticmethod
    def _read_meminfo() -> Dict[str, float]:
        info: Dict[str, int] = {}
        try:
            with open("/proc/meminfo", "r", encoding="utf-8") as f:
                for line in f:
                    parts = line.split()
                    if len(parts) >= 2:
                        info[parts[0].rstrip(":")] = int(parts[1])
        except (OSError, ValueError):
            pass
        total_kb = max(1, info.get("MemTotal", 1))
        free_kb = info.get("MemFree", 0)
        avail_kb = info.get("MemAvailable", free_kb)
        used_kb = max(0, total_kb - avail_kb)
        cached_kb = info.get("Cached", 0) + info.get("SReclaimable", 0)
        buffers_kb = info.get("Buffers", 0)
        shared_kb = info.get("Shmem", 0)
        active_kb = info.get("Active", 0)
        inactive_kb = info.get("Inactive", 0)
        committed_kb = info.get("Committed_AS", 0)
        commit_limit_kb = info.get("CommitLimit", 0)
        slab_kb = info.get("Slab", 0)
        dirty_kb = info.get("Dirty", 0)
        page_tables_kb = info.get("PageTables", 0)
        swap_total_kb = info.get("SwapTotal", 0)
        swap_free_kb = info.get("SwapFree", 0)
        swap_used_kb = max(0, swap_total_kb - swap_free_kb)
        mib = 1024.0 * 1024.0
        return {
            "total_kb": float(total_kb),
            "used_gb": used_kb / mib,
            "total_gb": total_kb / mib,
            "avail_gb": avail_kb / mib,
            "free_gb": free_kb / mib,
            "cached_gb": cached_kb / mib,
            "buffers_gb": buffers_kb / mib,
            "shared_gb": shared_kb / mib,
            "active_gb": active_kb / mib,
            "inactive_gb": inactive_kb / mib,
            "committed_gb": committed_kb / mib,
            "commit_limit_gb": commit_limit_kb / mib,
            "slab_gb": slab_kb / mib,
            "dirty_mb": dirty_kb / 1024.0,
            "page_tables_mb": page_tables_kb / 1024.0,
            "ram_pct": min(100.0, (used_kb / total_kb) * 100.0),
            "swap_used_gb": swap_used_kb / mib,
            "swap_total_gb": swap_total_kb / mib,
            "swap_pct": min(100.0, (swap_used_kb / swap_total_kb) * 100.0) if swap_total_kb > 0 else 0.0,
        }

    def _read_hardware_info(self) -> Dict[str, Any]:
        cpu_model = ""
        cpu_vendor = "—"
        flags_set: set[str] = set()
        physical_ids: set[str] = set()
        core_pairs: set[Tuple[str, str]] = set()
        cur_phys = "0"
        cpu_cores_hint = 0
        cache_hint = ""

        try:
            with open("/proc/cpuinfo", "r", encoding="utf-8") as f:
                for line in f:
                    if ":" not in line:
                        continue
                    k, v = [p.strip() for p in line.split(":", 1)]
                    low_k = k.lower()
                    if low_k in ("model name", "hardware", "cpu model") and not cpu_model:
                        cpu_model = " ".join(v.split())
                    elif low_k == "vendor_id" and cpu_vendor == "—":
                        cpu_vendor = v or "—"
                    elif low_k in ("flags", "features") and not flags_set:
                        flags_set.update(v.lower().split())
                    elif low_k == "physical id":
                        cur_phys = v
                        physical_ids.add(v)
                    elif low_k == "core id":
                        core_pairs.add((cur_phys, v))
                    elif low_k == "cpu cores" and not cpu_cores_hint:
                        try:
                            cpu_cores_hint = int(v)
                        except ValueError:
                            pass
                    elif low_k == "cache size" and not cache_hint:
                        cache_hint = v
        except OSError:
            pass

        arch = os.uname().machine
        if not cpu_model:
            cpu_model = f"Processeur {arch}"
        sockets = max(1, len(physical_ids)) if physical_ids else 1
        physical_cores = len(core_pairs) if core_pairs else (cpu_cores_hint * sockets if cpu_cores_hint else self.cpu_count)

        if "hypervisor" in flags_set:
            virt = "Machine virtuelle (hypervisor)"
        elif "vmx" in flags_set:
            virt = "Intel VT-x active"
        elif "svm" in flags_set:
            virt = "AMD-V active"
        else:
            virt = "Désactivée / N/A"

        base_freq_ghz: Optional[float] = None
        max_freq_ghz: Optional[float] = None
        governor = "—"
        freq_dir = Path("/sys/devices/system/cpu/cpu0/cpufreq")
        for fname, target in (("base_frequency", "base"), ("cpuinfo_max_freq", "max"), ("scaling_max_freq", "max")):
            fp = freq_dir / fname
            try:
                if fp.exists():
                    val = int(fp.read_text(encoding="utf-8").strip()) / 1_000_000.0
                    if target == "base" and base_freq_ghz is None:
                        base_freq_ghz = val
                    elif target == "max" and max_freq_ghz is None:
                        max_freq_ghz = val
            except (OSError, ValueError):
                pass
        try:
            gp = freq_dir / "scaling_governor"
            if gp.exists():
                governor = gp.read_text(encoding="utf-8").strip() or "—"
        except OSError:
            pass

        caches: Dict[str, List[str]] = {"1": [], "2": [], "3": []}
        cbase = Path("/sys/devices/system/cpu/cpu0/cache")
        if cbase.exists():
            for idx_dir in sorted(cbase.glob("index*")):
                try:
                    lvl = (idx_dir / "level").read_text(encoding="utf-8").strip()
                    ctype = (idx_dir / "type").read_text(encoding="utf-8").strip()
                    csize = _fmt_size_spec((idx_dir / "size").read_text(encoding="utf-8").strip())
                    if lvl in caches:
                        tag = f"{csize} ({ctype[:1]})" if lvl == "1" else csize
                        if tag not in caches[lvl]:
                            caches[lvl].append(tag)
                except OSError:
                    continue

        swap_devices: List[str] = []
        try:
            with open("/proc/swaps", "r", encoding="utf-8") as fs:
                lines = fs.read().splitlines()[1:]
                for ln in lines:
                    parts = ln.split()
                    if len(parts) >= 3:
                        dev = Path(parts[0]).name
                        sz_gb = int(parts[2]) / (1024 * 1024)
                        swap_devices.append(f"{dev} ({sz_gb:.1f} GiB)")
        except (OSError, ValueError):
            pass

        return {
            "cpu_model": cpu_model,
            "cpu_vendor": cpu_vendor,
            "cpu_arch": arch,
            "sockets": sockets,
            "physical_cores": max(1, physical_cores),
            "logical_cores": self.cpu_count,
            "base_freq_ghz": base_freq_ghz,
            "max_freq_ghz": max_freq_ghz,
            "governor": governor,
            "virtualization": virt,
            "cache_l1": " + ".join(caches["1"]) if caches["1"] else "—",
            "cache_l2": " / ".join(caches["2"]) if caches["2"] else "—",
            "cache_l3": " / ".join(caches["3"]) if caches["3"] else (cache_hint or "—"),
            "swap_devices": ", ".join(swap_devices) if swap_devices else "Aucun",
        }

    @staticmethod
    def _read_cpu_freq_ghz() -> Optional[float]:
        p = Path("/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq")
        try:
            if p.exists():
                return int(p.read_text(encoding="utf-8").strip()) / 1_000_000.0
        except (OSError, ValueError):
            pass
        try:
            with open("/proc/cpuinfo", "r", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("cpu MHz"):
                        return float(line.split(":", 1)[1].strip()) / 1000.0
        except (OSError, ValueError):
            pass
        return None

    @staticmethod
    def _read_temp_c() -> Optional[float]:
        best: Optional[float] = None
        base = Path("/sys/class/thermal")
        if not base.exists():
            return None
        for zone in base.glob("thermal_zone*/temp"):
            try:
                val = int(zone.read_text(encoding="utf-8").strip())
                c = val / 1000.0 if val > 1000 else float(val)
                if 5.0 <= c <= 125.0 and (best is None or c > best):
                    best = c
            except (OSError, ValueError):
                continue
        return best

    @staticmethod
    def _read_net_bytes() -> Tuple[int, int]:
        rx = tx = 0
        try:
            with open("/proc/net/dev", "r", encoding="utf-8") as f:
                for line in f:
                    if ":" not in line:
                        continue
                    iface, data = line.split(":", 1)
                    if iface.strip() == "lo":
                        continue
                    cols = data.split()
                    if len(cols) >= 9:
                        rx += int(cols[0])
                        tx += int(cols[8])
        except OSError:
            pass
        return rx, tx

    @staticmethod
    def _read_disk_root() -> Dict[str, float]:
        try:
            st = os.statvfs("/")
            total = st.f_blocks * st.f_frsize
            avail = st.f_bavail * st.f_frsize
            used = max(0, total - avail)
            pct = (used / total * 100.0) if total > 0 else 0.0
            return {
                "used_gb": used / (1024**3),
                "total_gb": total / (1024**3),
                "pct": pct,
            }
        except OSError:
            return {"used_gb": 0.0, "total_gb": 0.0, "pct": 0.0}

    @staticmethod
    def _read_loads_and_uptime() -> Tuple[str, str, str, str]:
        l1 = l5 = l15 = "0.00"
        uptime_str = "0m"
        try:
            parts = Path("/proc/loadavg").read_text(encoding="utf-8").split()
            if len(parts) >= 3:
                l1, l5, l15 = parts[0], parts[1], parts[2]
            elif parts:
                l1 = parts[0]
        except Exception:
            pass
        try:
            up = float(Path("/proc/uptime").read_text(encoding="utf-8").split()[0])
            uptime_str = _fmt_uptime(up)
        except Exception:
            pass
        return l1, l5, l15, uptime_str

    @classmethod
    def _read_load_and_uptime(cls) -> Tuple[str, str]:
        l1, _l5, _l15, uptime_str = cls._read_loads_and_uptime()
        return l1, uptime_str

    def _read_processes(
        self, total_cpu_delta: int, mem_total_kb: float, sort_by: str, query: str, limit: int = 40
    ) -> List[Dict[str, Any]]:
        procs: List[Dict[str, Any]] = []
        new_ticks: Dict[int, int] = {}
        total_procs = 0
        total_threads = 0
        q = query.strip().lower()
        cpu_denom = max(1, total_cpu_delta)

        try:
            proc_entries = os.scandir("/proc")
        except OSError:
            self.last_proc_count = 0
            self.last_thread_count = 0
            return procs

        with proc_entries as it:
            for entry in it:
                if not entry.name.isdigit():
                    continue
                pid = int(entry.name)
                try:
                    with open(f"/proc/{pid}/stat", "r", encoding="utf-8") as fs:
                        stat_raw = fs.read()
                    rparen = stat_raw.rfind(")")
                    if rparen == -1:
                        continue
                    lparen = stat_raw.find("(")
                    name = stat_raw[lparen + 1 : rparen]
                    rest = stat_raw[rparen + 2 :].split()
                    if len(rest) < 22:
                        continue
                    utime = int(rest[11])
                    stime = int(rest[12])
                    num_threads = max(1, int(rest[17]))
                    rss_pages = int(rest[21])
                    total_procs += 1
                    total_threads += num_threads
                    proc_ticks = utime + stime
                    new_ticks[pid] = proc_ticks

                    if q and q not in name.lower() and q != entry.name:
                        continue

                    rss_kb = rss_pages * self.page_size_kb
                    rss_mb = rss_kb / 1024.0
                    ram_pct = (rss_kb / mem_total_kb) * 100.0
                    prev_t = self._prev_proc_ticks.get(pid)
                    if prev_t is not None and total_cpu_delta > 0:
                        cpu_pct = min(100.0 * self.cpu_count, max(0.0, ((proc_ticks - prev_t) / cpu_denom) * 100.0 * self.cpu_count))
                    else:
                        cpu_pct = 0.0

                    procs.append(
                        {
                            "pid": pid,
                            "name": name,
                            "rss_mb": rss_mb,
                            "ram_pct": ram_pct,
                            "cpu_pct": cpu_pct,
                        }
                    )
                except (OSError, ValueError, IndexError):
                    continue

        self.last_proc_count = total_procs
        self.last_thread_count = total_threads
        self._prev_proc_ticks = new_ticks
        if sort_by == "cpu":
            procs.sort(key=lambda p: (p["cpu_pct"], p["rss_mb"]), reverse=True)
        else:
            procs.sort(key=lambda p: (p["rss_mb"], p["cpu_pct"]), reverse=True)
        return procs[:limit]

    def sample(self, sort_by: str = "ram", query: str = "") -> Dict[str, Any]:
        now = time.monotonic()
        cur_cpu, cur_ctxt, cur_intr = self._read_proc_stat_bundle()
        total_cpu_pct = 0.0
        total_delta = 0
        core_pcts: List[float] = []

        if "cpu" in cur_cpu and "cpu" in self._prev_cpu:
            t1, i1 = self._prev_cpu["cpu"]
            t2, i2 = cur_cpu["cpu"]
            total_delta = max(0, t2 - t1)
            idle_delta = max(0, i2 - i1)
            if total_delta > 0:
                total_cpu_pct = max(0.0, min(100.0, (1.0 - idle_delta / total_delta) * 100.0))

        for k in sorted(cur_cpu.keys()):
            if k == "cpu":
                continue
            if k in self._prev_cpu:
                t1, i1 = self._prev_cpu[k]
                t2, i2 = cur_cpu[k]
                dt = max(0, t2 - t1)
                di = max(0, i2 - i1)
                core_pcts.append(max(0.0, min(100.0, (1.0 - di / dt) * 100.0)) if dt > 0 else 0.0)
            else:
                core_pcts.append(0.0)
        self._prev_cpu = cur_cpu

        ctxt_per_sec = intr_per_sec = 0.0
        if self._prev_kernel is not None:
            pctxt, pintr, kt = self._prev_kernel
            kdt = max(0.05, now - kt)
            ctxt_per_sec = max(0.0, (cur_ctxt - pctxt) / kdt)
            intr_per_sec = max(0.0, (cur_intr - pintr) / kdt)
        self._prev_kernel = (cur_ctxt, cur_intr, now)

        mem = self._read_meminfo()
        rx_b, tx_b = self._read_net_bytes()
        rx_rate = tx_rate = 0.0
        if self._prev_net is not None:
            prx, ptx, pt = self._prev_net
            dt = max(0.05, now - pt)
            rx_rate = max(0.0, (rx_b - prx) / dt)
            tx_rate = max(0.0, (tx_b - ptx) / dt)
        self._prev_net = (rx_b, tx_b, now)

        self.cpu_history.append(total_cpu_pct)
        self.ram_history.append(mem["ram_pct"])
        self.swap_history.append(mem["swap_pct"])
        self.net_rx_history.append(rx_rate)

        load_1m, load_5m, load_15m, uptime_str = self._read_loads_and_uptime()
        procs = self._read_processes(total_delta, mem["total_kb"], sort_by=sort_by, query=query)

        return {
            "cpu_pct": total_cpu_pct,
            "core_pcts": core_pcts,
            "cpu_freq_ghz": self._read_cpu_freq_ghz(),
            "temp_c": self._read_temp_c(),
            "load_1m": load_1m,
            "load_5m": load_5m,
            "load_15m": load_15m,
            "uptime": uptime_str,
            "procs_total": self.last_proc_count,
            "threads_total": self.last_thread_count,
            "ctxt_per_sec": ctxt_per_sec,
            "intr_per_sec": intr_per_sec,
            "hardware": self.hardware,
            "mem": mem,
            "disk": self._read_disk_root(),
            "rx_rate": rx_rate,
            "tx_rate": tx_rate,
            "processes": procs,
        }


def _cairo_rounded_rect(cr: cairo.Context, x: float, y: float, w: float, h: float, r: float) -> None:
    rad = max(0.0, min(r, w * 0.5, h * 0.5))
    cr.new_sub_path()
    cr.arc(x + w - rad, y + rad, rad, -1.5707963, 0.0)
    cr.arc(x + w - rad, y + h - rad, rad, 0.0, 1.5707963)
    cr.arc(x + rad, y + h - rad, rad, 1.5707963, 3.1415926)
    cr.arc(x + rad, y + rad, rad, 3.1415926, 4.7123889)
    cr.close_path()


class _SparklineCanvas(Gtk.DrawingArea):
    """Graphique vectoriel Cairo arrondi à dégradé vertical (0 % CPU au repos)."""

    def __init__(self, height: int = 84) -> None:
        super().__init__()
        self.set_size_request(-1, height)
        self._series: List[float] = []
        self._secondary: Optional[List[float]] = None
        self._max_val: float = 100.0
        self._accent: Tuple[float, float, float] = (1.0, 1.0, 1.0)
        self._danger: Tuple[float, float, float] = (1.0, 0.3, 0.38)
        self._muted: Tuple[float, float, float] = (0.55, 0.55, 0.6)
        self.connect("draw", self._on_draw)

    def set_theme_colors(
        self,
        accent: Tuple[float, float, float],
        danger: Tuple[float, float, float],
        muted: Tuple[float, float, float],
    ) -> None:
        self._accent = accent
        self._danger = danger
        self._muted = muted
        self.queue_draw()

    def update_data(
        self,
        primary: Deque[float],
        secondary: Optional[Deque[float]] = None,
        max_val: float = 100.0,
    ) -> None:
        self._series = list(primary)
        self._secondary = list(secondary) if secondary is not None else None
        self._max_val = max(1.0, max_val)
        self.queue_draw()

    def _draw_curve(
        self,
        cr: cairo.Context,
        data: List[float],
        w: float,
        h: float,
        rgb: Tuple[float, float, float],
        fill_alpha: float,
    ) -> None:
        n = len(data)
        if n < 2:
            return
        pts: List[Tuple[float, float]] = []
        for idx, val in enumerate(data):
            x = (idx / (n - 1)) * (w - 4) + 2
            norm = max(0.0, min(1.0, val / self._max_val))
            y = h - 4 - norm * (h - 10)
            pts.append((x, y))

        if fill_alpha > 0:
            cr.move_to(pts[0][0], h)
            for x, y in pts:
                cr.line_to(x, y)
            cr.line_to(pts[-1][0], h)
            cr.close_path()
            grad = cairo.LinearGradient(0.0, 0.0, 0.0, h)
            grad.add_color_stop_rgba(0.0, rgb[0], rgb[1], rgb[2], min(0.42, fill_alpha * 1.4))
            grad.add_color_stop_rgba(1.0, rgb[0], rgb[1], rgb[2], 0.0)
            cr.set_source(grad)
            cr.fill()

        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.move_to(*pts[0])
        for x, y in pts[1:]:
            cr.line_to(x, y)
        cr.set_source_rgba(rgb[0], rgb[1], rgb[2], 0.94)
        cr.set_line_width(1.6)
        cr.stroke()

        # Halo discret + point lumineux sur la valeur la plus récente
        lx, ly = pts[-1]
        cr.arc(lx, ly, 5.2, 0, 6.28318)
        cr.set_source_rgba(rgb[0], rgb[1], rgb[2], 0.22)
        cr.fill()
        cr.arc(lx, ly, 2.4, 0, 6.28318)
        cr.set_source_rgba(rgb[0], rgb[1], rgb[2], 1.0)
        cr.fill()

    def _on_draw(self, widget: Gtk.Widget, cr: cairo.Context) -> bool:
        w = float(widget.get_allocated_width())
        h = float(widget.get_allocated_height())
        if w < 10 or h < 10:
            return False

        cr.save()
        _cairo_rounded_rect(cr, 0.5, 0.5, w - 1.0, h - 1.0, 6.0)
        cr.set_source_rgba(0.0, 0.0, 0.0, 0.22)
        cr.fill_preserve()
        cr.clip()

        cr.set_source_rgba(self._muted[0], self._muted[1], self._muted[2], 0.11)
        cr.set_line_width(1.0)
        cr.set_dash([2.0, 5.0])
        for frac in (0.25, 0.5, 0.75):
            gy = round(h * frac) + 0.5
            cr.move_to(1, gy)
            cr.line_to(w - 1, gy)
            cr.stroke()
        cr.set_dash([])

        if self._secondary is not None:
            self._draw_curve(cr, self._secondary, w, h, self._danger, 0.09)
        self._draw_curve(cr, self._series, w, h, self._accent, 0.18)
        cr.restore()

        _cairo_rounded_rect(cr, 0.5, 0.5, w - 1.0, h - 1.0, 6.0)
        cr.set_source_rgba(self._muted[0], self._muted[1], self._muted[2], 0.12)
        cr.set_line_width(1.0)
        cr.stroke()
        return False


class _CoreMatrixCanvas(Gtk.DrawingArea):
    """Matrice arrondie des cœurs CPU (0 % CPU au repos)."""

    def __init__(self, height: int = 22, show_labels: bool = False) -> None:
        super().__init__()
        self.set_size_request(-1, height)
        self._cores: List[float] = []
        self._show_labels = show_labels
        self._accent: Tuple[float, float, float] = (1.0, 1.0, 1.0)
        self._danger: Tuple[float, float, float] = (1.0, 0.3, 0.38)
        self._muted: Tuple[float, float, float] = (0.55, 0.55, 0.6)
        self.connect("draw", self._on_draw)

    def set_theme_colors(
        self,
        accent: Tuple[float, float, float],
        danger: Tuple[float, float, float],
        muted: Tuple[float, float, float],
    ) -> None:
        self._accent = accent
        self._danger = danger
        self._muted = muted
        self.queue_draw()

    def update_cores(self, cores: List[float]) -> None:
        self._cores = cores
        self.queue_draw()

    def _on_draw(self, widget: Gtk.Widget, cr: cairo.Context) -> bool:
        n = len(self._cores)
        if n == 0:
            return False
        w = float(widget.get_allocated_width())
        h = float(widget.get_allocated_height())
        gap = 5.0
        cell_w = max(8.0, (w - gap * (n - 1)) / n)
        if self._show_labels:
            cr.select_font_face("JetBrains Mono", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
            cr.set_font_size(9.0)
        for i, val in enumerate(self._cores):
            x = i * (cell_w + gap)
            cr.save()
            _cairo_rounded_rect(cr, x, 0.5, cell_w, h - 1.0, 3.0)
            cr.set_source_rgba(self._muted[0], self._muted[1], self._muted[2], 0.08)
            cr.fill_preserve()
            cr.clip()

            frac = max(0.0, min(1.0, val / 100.0))
            fill_h = max(2.0, (h - 2.0) * frac)
            col = self._danger if val >= 85.0 else self._accent
            cr.set_source_rgba(col[0], col[1], col[2], 0.80)
            _cairo_rounded_rect(cr, x + 0.5, h - 0.5 - fill_h, max(2.0, cell_w - 1.0), fill_h, 2.5)
            cr.fill()
            cr.restore()

            if self._show_labels and cell_w >= 26.0 and h >= 32.0:
                cr.set_source_rgba(0.95, 0.96, 0.98, 0.92)
                cr.move_to(x + 5.0, 12.5)
                cr.show_text(f"C{i}")
                cr.move_to(x + 5.0, h - 5.5)
                cr.show_text(f"{val:.0f}%")
        return False


class _MemoryCompositionBar(Gtk.DrawingArea):
    """Barre vectorielle Cairo arrondie de répartition RAM (Apps / Cache+Buffers / Slab / Libre)."""

    def __init__(self, height: int = 24) -> None:
        super().__init__()
        self.set_size_request(-1, height)
        self._mem: Dict[str, float] = {}
        self._accent: Tuple[float, float, float] = (1.0, 1.0, 1.0)
        self._danger: Tuple[float, float, float] = (1.0, 0.3, 0.38)
        self._muted: Tuple[float, float, float] = (0.55, 0.55, 0.6)
        self.connect("draw", self._on_draw)

    def set_theme_colors(
        self,
        accent: Tuple[float, float, float],
        danger: Tuple[float, float, float],
        muted: Tuple[float, float, float],
    ) -> None:
        self._accent = accent
        self._danger = danger
        self._muted = muted
        self.queue_draw()

    def update_mem(self, mem: Dict[str, float]) -> None:
        self._mem = dict(mem)
        self.queue_draw()

    def _on_draw(self, widget: Gtk.Widget, cr: cairo.Context) -> bool:
        w = float(widget.get_allocated_width())
        h = float(widget.get_allocated_height())
        if w < 20 or h < 8:
            return False
        total = max(0.01, float(self._mem.get("total_gb", 1.0)))
        used = max(0.0, float(self._mem.get("used_gb", 0.0)))
        slab = min(used, max(0.0, float(self._mem.get("slab_gb", 0.0))))
        apps = max(0.0, used - slab)
        cache_buf = max(0.0, float(self._mem.get("cached_gb", 0.0)) + float(self._mem.get("buffers_gb", 0.0)))
        free = max(0.0, float(self._mem.get("free_gb", max(0.0, total - used))))

        norm = max(total, apps + slab + cache_buf + free, 0.01)
        inner_w = max(1.0, w - 2.0)
        inner_h = max(1.0, h - 2.0)
        segs = [
            (apps, self._accent, 0.84),
            (slab, self._danger, 0.72),
            (cache_buf, self._muted, 0.44),
            (free, self._muted, 0.09),
        ]
        cr.save()
        _cairo_rounded_rect(cr, 0.5, 0.5, w - 1.0, h - 1.0, 5.0)
        cr.clip()
        cx = 1.0
        for val, col, alpha in segs:
            sw = (val / norm) * inner_w
            if sw >= 1.0:
                cr.set_source_rgba(col[0], col[1], col[2], alpha)
                cr.rectangle(cx, 1.0, sw, inner_h)
                cr.fill()
                cx += sw
        cr.restore()

        _cairo_rounded_rect(cr, 0.5, 0.5, w - 1.0, h - 1.0, 5.0)
        cr.set_source_rgba(self._muted[0], self._muted[1], self._muted[2], 0.16)
        cr.set_line_width(1.0)
        cr.stroke()
        return False


class PerfWindow(BaseMinimalViewerWindow):
    """Fenêtre minimaliste et futuriste de monitoring PC Project_K."""

    def __init__(
        self,
        theme_engine: Optional[ThemeEngine] = None,
        standalone: bool = False,
        start_timer: bool = True,
    ) -> None:
        super().__init__(
            Path("/proc"),
            "perf",
            theme_engine=theme_engine,
            standalone=standalone,
            width=860,
            height=600,
        )
        self.lbl_title.set_text("Performances")
        self.set_title("Performances")

        self.telemetry = SystemTelemetry(history_len=60)
        self.sort_by: str = "ram"
        self.sort_desc: bool = True
        self.filter_query: str = ""
        self.paused: bool = False
        self.interval_ms: int = 1000
        self.active_tab: str = "overview"
        self._last_snap: Optional[Dict[str, Any]] = None
        self._updating_procs: bool = False
        self._scroll_gen: int = 0
        self._timer_id: int = 0
        self._last_settings_mtime: int = self._read_settings_mtime()

        self._inject_perf_css()
        self._build_controls()
        self._build_dashboard()
        self._sync_theme_to_canvases()

        self.connect("destroy", self._on_perf_destroy)
        self.connect("key-press-event", self._on_perf_key)

        self._tick()
        if start_timer:
            self._schedule_timer()

    def _read_settings_mtime(self) -> int:
        try:
            return self.theme_engine.config_path.stat().st_mtime_ns
        except OSError:
            return 0

    def _inject_perf_css(self) -> None:
        theme = self.theme_engine.get_active_theme()
        c = theme["colors"]
        ar, ag, ab = _hex_to_rgb(c.get("accent", "#ffffff"), (255, 255, 255))
        pr, pgr, pb = c.get("panel_rgb", [14, 14, 18])
        op = self.theme_engine.get_opacity()
        card_alpha = max(0.32, min(0.76, op * 0.68 + 0.14))
        hdr_alpha = max(0.28, op * 0.56)
        css = f"""
        .pk-perf-card {{
            border: 1px solid rgba({ar}, {ag}, {ab}, 0.13);
            background-color: rgba({pr}, {pgr}, {pb}, {card_alpha:.2f});
            border-radius: 10px;
            padding: 11px 14px;
        }}
        .pk-perf-card-clickable:hover {{
            border-color: rgba({ar}, {ag}, {ab}, 0.36);
            background-color: rgba({ar}, {ag}, {ab}, 0.09);
        }}
        .pk-perf-metric {{
            font-size: 16px;
            font-weight: bold;
            letter-spacing: 0.6px;
        }}
        .pk-perf-metric-lg {{
            font-size: 20px;
            font-weight: bold;
            letter-spacing: 0.8px;
        }}
        .pk-perf-sub {{
            font-size: 11px;
        }}
        .pk-perf-key {{
            font-size: 11px;
        }}
        .pk-perf-val {{
            font-size: 12px;
            font-weight: 600;
        }}
        treeview.pk-perf-tree {{
            background-color: transparent;
            border: none;
            color: {c.get('fg', '#f4f4f5')};
        }}
        treeview.pk-perf-tree:selected, treeview.pk-perf-tree:selected:focus {{
            background-color: rgba({ar}, {ag}, {ab}, 0.20);
            color: {c.get('accent', '#f4f4f5')};
        }}
        treeview.pk-perf-tree header button {{
            background-image: none;
            background-color: rgba({pr}, {pgr}, {pb}, {hdr_alpha:.2f});
            color: {c.get('fg_muted', '#a1a1aa')};
            border: none;
            border-bottom: 1px solid rgba({ar}, {ag}, {ab}, 0.16);
            padding: 5px 8px;
            font-size: 10.5px;
            font-weight: 600;
        }}
        """
        prov = getattr(self, "_perf_css_provider", None)
        if prov is None:
            prov = Gtk.CssProvider()
            self._perf_css_provider = prov
            scr = Gdk.Screen.get_default()
            if scr is not None:
                Gtk.StyleContext.add_provider_for_screen(scr, prov, Gtk.STYLE_PROVIDER_PRIORITY_USER + 2)
        prov.load_from_data(css.encode("utf-8"))

    def _sync_theme_to_canvases(self) -> None:
        self._inject_perf_css()
        theme = self.theme_engine.get_active_theme()
        c = theme["colors"]
        accent = tuple(v / 255.0 for v in _hex_to_rgb(c.get("accent", "#ffffff")))
        danger = tuple(v / 255.0 for v in _hex_to_rgb(c.get("danger", "#ff5566")))
        muted = tuple(v / 255.0 for v in _hex_to_rgb(c.get("fg_muted", c.get("muted", "#888892"))))
        for w in (
            self.cpu_graph,
            self.ram_graph,
            self.core_matrix,
            self.cpu_detail_graph,
            self.cpu_detail_cores,
            self.ram_detail_graph,
            self.ram_comp_bar,
        ):
            w.set_theme_colors(accent, danger, muted)

    def _build_controls(self) -> None:
        self.btn_pause = Gtk.Button(label="pause")
        self.btn_pause.get_style_context().add_class("pk-tag")
        self.btn_pause.set_tooltip_text("Mettre en pause / Reprendre (Espace)")
        self.btn_pause.connect("clicked", lambda *_: self.toggle_pause())
        self.controls_box.pack_start(self.btn_pause, False, False, 0)

        self.btn_rate = Gtk.Button(label="1s")
        self.btn_rate.get_style_context().add_class("pk-tag")
        self.btn_rate.set_tooltip_text("Fréquence d'échantillonnage (1s / 2s / 5s)")
        self.btn_rate.connect("clicked", lambda *_: self._cycle_rate())
        self.controls_box.pack_start(self.btn_rate, False, False, 0)

    def _make_card_clickable(self, card: Gtk.Widget, tab_name: str, tooltip: str) -> Gtk.EventBox:
        ev = Gtk.EventBox()
        ev.set_visible_window(False)
        ev.set_tooltip_text(tooltip)
        ev.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
        ev.add(card)
        ev.connect(
            "realize",
            lambda w: w.get_window().set_cursor(Gdk.Cursor.new_from_name(w.get_display(), "pointer"))
            if w.get_window()
            else None,
        )
        ev.connect("button-press-event", lambda _w, e: (self.show_tab(tab_name), True)[1] if getattr(e, "button", 0) == 1 else False)
        return ev

    @staticmethod
    def _create_kv_card(title: str, fields: List[Tuple[str, str]]) -> Tuple[Gtk.Box, Dict[str, Gtk.Label]]:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.get_style_context().add_class("pk-perf-card")
        hdr = Gtk.Label(label=title, xalign=0)
        hdr.get_style_context().add_class("pk-perf-sub")
        hdr.get_style_context().add_class("pk-muted")
        card.pack_start(hdr, False, False, 0)

        grid = Gtk.Grid()
        grid.set_column_spacing(10)
        grid.set_row_spacing(4)
        refs: Dict[str, Gtk.Label] = {}
        for r_idx, (key, caption) in enumerate(fields):
            lk = Gtk.Label(label=caption, xalign=0)
            lk.get_style_context().add_class("pk-perf-key")
            lk.get_style_context().add_class("pk-muted")
            grid.attach(lk, 0, r_idx, 1, 1)

            lv = Gtk.Label(label="—", xalign=1)
            lv.set_hexpand(True)
            lv.set_ellipsize(Pango.EllipsizeMode.END)
            lv.get_style_context().add_class("pk-perf-val")
            lv.get_style_context().add_class("pk-accent")
            grid.attach(lv, 1, r_idx, 1, 1)
            refs[key] = lv

        card.pack_start(grid, False, False, 0)
        return card, refs

    def _build_dashboard(self) -> None:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        root.set_border_width(12)
        self.body_box.pack_start(root, True, True, 0)

        # ── 0. Barre d'onglets (Vue globale / CPU / Mémoire) ────────────
        nav_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.btn_tab_overview = Gtk.Button(label="vue globale")
        self.btn_tab_cpu = Gtk.Button(label="cpu")
        self.btn_tab_ram = Gtk.Button(label="mémoire")
        self._tab_buttons = {
            "overview": self.btn_tab_overview,
            "cpu": self.btn_tab_cpu,
            "ram": self.btn_tab_ram,
        }
        for tname, btn in self._tab_buttons.items():
            btn.get_style_context().add_class("pk-tag-active" if tname == "overview" else "pk-tag")
            btn.connect("clicked", lambda *_, target=tname: self.show_tab(target))
            nav_row.pack_start(btn, False, False, 0)

        hw = self.telemetry.hardware
        self.lbl_tab_hw = Gtk.Label(
            label=f"{hw.get('cpu_model', 'CPU')}  ·  {hw.get('logical_cores', 1)} threads",
            xalign=1,
        )
        self.lbl_tab_hw.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_tab_hw.get_style_context().add_class("pk-perf-sub")
        self.lbl_tab_hw.get_style_context().add_class("pk-muted")
        nav_row.pack_end(self.lbl_tab_hw, True, True, 4)
        root.pack_start(nav_row, False, False, 0)

        self.view_stack = Gtk.Stack()
        self.view_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.view_stack.set_transition_duration(90)
        root.pack_start(self.view_stack, True, True, 0)

        # ════════════════════════════════════════════════════════════════
        # ONGLET 1 : VUE GLOBALE
        # ════════════════════════════════════════════════════════════════
        ov_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)

        # ── 1. Rangée supérieure : Cartes cliquables CPU & RAM ──────────
        cards_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        cards_row.set_homogeneous(True)
        ov_box.pack_start(cards_row, False, False, 0)

        # Carte CPU (cliquable -> onglet CPU détaillé)
        cpu_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        cpu_card.get_style_context().add_class("pk-perf-card")
        cpu_card.get_style_context().add_class("pk-perf-card-clickable")
        cpu_head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.lbl_cpu_val = Gtk.Label(label="CPU  0.0%", xalign=0)
        self.lbl_cpu_val.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_cpu_val.get_style_context().add_class("pk-perf-metric")
        self.lbl_cpu_val.get_style_context().add_class("pk-accent")
        cpu_head.pack_start(self.lbl_cpu_val, True, True, 0)

        self.lbl_cpu_meta = Gtk.Label(label="— GHz  |  —°C  ↗", xalign=1)
        self.lbl_cpu_meta.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_cpu_meta.get_style_context().add_class("pk-perf-sub")
        self.lbl_cpu_meta.get_style_context().add_class("pk-muted")
        cpu_head.pack_end(self.lbl_cpu_meta, False, False, 0)
        cpu_card.pack_start(cpu_head, False, False, 0)

        self.cpu_graph = _SparklineCanvas(height=78)
        cpu_card.pack_start(self.cpu_graph, False, False, 0)

        self.core_matrix = _CoreMatrixCanvas()
        cpu_card.pack_start(self.core_matrix, False, False, 0)
        self.cpu_card_ev = self._make_card_clickable(
            cpu_card, "cpu", "Cliquer pour afficher l'onglet détaillé Processeur (modèle, cœurs, caches)"
        )
        cards_row.pack_start(self.cpu_card_ev, True, True, 0)

        # Carte RAM & Swap (cliquable -> onglet Mémoire détaillé)
        ram_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        ram_card.get_style_context().add_class("pk-perf-card")
        ram_card.get_style_context().add_class("pk-perf-card-clickable")
        ram_head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.lbl_ram_val = Gtk.Label(label="RAM  0.0 / 0.0 GiB", xalign=0)
        self.lbl_ram_val.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_ram_val.get_style_context().add_class("pk-perf-metric")
        self.lbl_ram_val.get_style_context().add_class("pk-accent")
        ram_head.pack_start(self.lbl_ram_val, True, True, 0)

        self.lbl_swap_meta = Gtk.Label(label="SWAP 0.0 / 0.0 GiB  ↗", xalign=1)
        self.lbl_swap_meta.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_swap_meta.get_style_context().add_class("pk-perf-sub")
        self.lbl_swap_meta.get_style_context().add_class("pk-muted")
        ram_head.pack_end(self.lbl_swap_meta, False, False, 0)
        ram_card.pack_start(ram_head, False, False, 0)

        self.ram_graph = _SparklineCanvas(height=78)
        ram_card.pack_start(self.ram_graph, False, False, 0)

        self.lbl_ram_avail = Gtk.Label(label="disponible : — GiB", xalign=0)
        self.lbl_ram_avail.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_ram_avail.get_style_context().add_class("pk-perf-sub")
        self.lbl_ram_avail.get_style_context().add_class("pk-muted")
        ram_card.pack_start(self.lbl_ram_avail, False, False, 2)
        self.ram_card_ev = self._make_card_clickable(
            ram_card, "ram", "Cliquer pour afficher l'onglet détaillé Mémoire (cache, validée, slab, swap)"
        )
        cards_row.pack_start(self.ram_card_ev, True, True, 0)

        # ── 2. Bandeau Réseau / Disque / Uptime ─────────────────────────
        strip = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        strip.get_style_context().add_class("pk-perf-card")
        self.lbl_net = Gtk.Label(label="NET  ↓ 0 B/s  ↑ 0 B/s", xalign=0)
        self.lbl_net.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_net.get_style_context().add_class("pk-accent")
        strip.pack_start(self.lbl_net, True, True, 0)

        self.lbl_disk = Gtk.Label(label="DISK /  0 / 0 GiB", xalign=0.5)
        self.lbl_disk.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_disk.get_style_context().add_class("pk-muted")
        strip.pack_start(self.lbl_disk, True, True, 0)

        self.lbl_uptime = Gtk.Label(label="LOAD 0.00  |  UP 0m", xalign=1)
        self.lbl_uptime.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_uptime.get_style_context().add_class("pk-muted")
        strip.pack_end(self.lbl_uptime, False, False, 0)
        ov_box.pack_start(strip, False, False, 0)

        # ── 3. Tableau des processus (en-têtes triables + clic droit, sans barre de recherche) ──
        self.proc_store = Gtk.TreeStore(int, str, str, str, str)
        self.proc_tree = Gtk.TreeView(model=self.proc_store)
        self.proc_tree.get_style_context().add_class("pk-perf-tree")
        self.proc_tree.set_enable_search(False)
        self._expanded_groups: set[str] = set()
        self.proc_tree.connect("row-expanded", self._on_row_expanded)
        self.proc_tree.connect("row-collapsed", self._on_row_collapsed)
        self.proc_tree.connect("button-press-event", self._on_proc_button_press)

        self._proc_cols: Dict[str, Tuple[Gtk.TreeViewColumn, str]] = {}
        cols = [
            ("pid", "PID", 0, 72, 1.0),
            ("name", "PROCESSUS", 1, 260, 0.0),
            ("ram", "RAM (Mo)", 2, 110, 1.0),
            ("ram_pct", "RAM %", 3, 85, 1.0),
            ("cpu", "CPU %", 4, 85, 1.0),
        ]
        for sort_key, title, idx, min_w, xalign in cols:
            r = Gtk.CellRendererText(xalign=xalign)
            r.set_property("ellipsize", Pango.EllipsizeMode.END)
            if idx == 4:
                r.set_property("xpad", 12)
            col = Gtk.TreeViewColumn(title, r, text=idx)
            col.set_min_width(min_w)
            col.set_expand(idx == 1)
            col.set_clickable(True)
            col.connect("clicked", lambda _c, k=sort_key: self._on_col_header_clicked(k))
            self.proc_tree.append_column(col)
            self._proc_cols[sort_key] = (col, title)
            if idx == 1:
                self.proc_tree.set_expander_column(col)
        self._refresh_sort_headers()

        self.proc_scroll = Gtk.ScrolledWindow()
        self.proc_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self.proc_scroll.set_overlay_scrolling(False)
        self.proc_scroll.get_style_context().add_class("pk-perf-card")
        self.proc_scroll.add_events(Gdk.EventMask.SCROLL_MASK)
        self.proc_scroll.connect("scroll-event", self._on_proc_user_scroll)
        self.proc_scroll.add(self.proc_tree)
        ov_box.pack_start(self.proc_scroll, True, True, 0)
        self.view_stack.add_named(ov_box, "overview")

        # ════════════════════════════════════════════════════════════════
        # ONGLET 2 : PROCESSEUR DÉTAILLÉ (style Gestionnaire des tâches)
        # ════════════════════════════════════════════════════════════════
        self.view_stack.add_named(self._build_cpu_detail_tab(), "cpu")

        # ════════════════════════════════════════════════════════════════
        # ONGLET 3 : MÉMOIRE DÉTAILLÉE
        # ════════════════════════════════════════════════════════════════
        self.view_stack.add_named(self._build_ram_detail_tab(), "ram")
        self.view_stack.set_visible_child_name("overview")

    def _build_cpu_detail_tab(self) -> Gtk.Widget:
        hw = self.telemetry.hardware
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)

        hdr_card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        hdr_card.get_style_context().add_class("pk-perf-card")

        title_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.lbl_cpu_det_model = Gtk.Label(label=f"CPU // {hw['cpu_model']}", xalign=0)
        self.lbl_cpu_det_model.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_cpu_det_model.get_style_context().add_class("pk-perf-metric")
        self.lbl_cpu_det_model.get_style_context().add_class("pk-accent")
        title_col.pack_start(self.lbl_cpu_det_model, False, False, 0)

        lbl_sub = Gtk.Label(
            label=(
                f"{hw['cpu_arch']}  ·  {hw['physical_cores']} cœurs physiques / "
                f"{hw['logical_cores']} processeurs logiques  ·  {hw['virtualization']}"
            ),
            xalign=0,
        )
        lbl_sub.set_ellipsize(Pango.EllipsizeMode.END)
        lbl_sub.get_style_context().add_class("pk-perf-sub")
        lbl_sub.get_style_context().add_class("pk-muted")
        title_col.pack_start(lbl_sub, False, False, 0)
        hdr_card.pack_start(title_col, True, True, 0)

        right_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.lbl_cpu_det_pct = Gtk.Label(label="0.0%", xalign=1)
        self.lbl_cpu_det_pct.get_style_context().add_class("pk-perf-metric-lg")
        self.lbl_cpu_det_pct.get_style_context().add_class("pk-accent")
        right_col.pack_start(self.lbl_cpu_det_pct, False, False, 0)
        self.lbl_cpu_det_meta = Gtk.Label(label="— GHz  |  —°C", xalign=1)
        self.lbl_cpu_det_meta.get_style_context().add_class("pk-perf-sub")
        self.lbl_cpu_det_meta.get_style_context().add_class("pk-muted")
        right_col.pack_start(self.lbl_cpu_det_meta, False, False, 0)
        hdr_card.pack_end(right_col, False, False, 0)
        box.pack_start(hdr_card, False, False, 0)

        graph_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        graph_card.get_style_context().add_class("pk-perf-card")
        self.cpu_detail_graph = _SparklineCanvas(height=168)
        graph_card.pack_start(self.cpu_detail_graph, True, True, 0)
        self.cpu_detail_cores = _CoreMatrixCanvas(height=54, show_labels=True)
        graph_card.pack_start(self.cpu_detail_cores, False, False, 0)
        box.pack_start(graph_card, True, True, 0)

        spec_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        spec_row.set_homogeneous(True)
        live_card, self._cpu_live_labels = self._create_kv_card(
            "ACTIVITÉ TEMPS RÉEL",
            [
                ("util", "Utilisation globale"),
                ("freq", "Vitesse actuelle"),
                ("temp", "Température"),
                ("procs", "Processus / Threads"),
                ("load", "Charge (1m / 5m / 15m)"),
                ("rates", "Context switches / IRQ"),
                ("uptime", "Temps de fonctionnement"),
            ],
        )
        hw_card, self._cpu_hw_labels = self._create_kv_card(
            "CARACTÉRISTIQUES PROCESSEUR",
            [
                ("model", "Modèle"),
                ("vendor", "Constructeur / Arch"),
                ("cores", "Sockets / Cœurs / Threads"),
                ("freqs", "Vitesse base / max"),
                ("caches", "Caches L1 / L2 / L3"),
                ("virt", "Virtualisation"),
                ("gov", "Gouverneur fréquence"),
            ],
        )
        spec_row.pack_start(live_card, True, True, 0)
        spec_row.pack_start(hw_card, True, True, 0)
        box.pack_start(spec_row, False, False, 0)

        base_f = f"{hw['base_freq_ghz']:.2f} GHz" if hw.get("base_freq_ghz") else "—"
        max_f = f"{hw['max_freq_ghz']:.2f} GHz" if hw.get("max_freq_ghz") else "—"
        self._cpu_hw_labels["model"].set_text(str(hw["cpu_model"]))
        self._cpu_hw_labels["vendor"].set_text(f"{hw['cpu_vendor']} · {hw['cpu_arch']}")
        self._cpu_hw_labels["cores"].set_text(f"{hw['sockets']} · {hw['physical_cores']}C / {hw['logical_cores']}T")
        self._cpu_hw_labels["freqs"].set_text(f"{base_f} / {max_f}")
        self._cpu_hw_labels["caches"].set_text(f"{hw['cache_l1']} · {hw['cache_l2']} · {hw['cache_l3']}")
        self._cpu_hw_labels["virt"].set_text(str(hw["virtualization"]))
        self._cpu_hw_labels["gov"].set_text(str(hw["governor"]))
        return box

    def _build_ram_detail_tab(self) -> Gtk.Widget:
        hw = self.telemetry.hardware
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)

        hdr_card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        hdr_card.get_style_context().add_class("pk-perf-card")

        title_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.lbl_ram_det_title = Gtk.Label(label="MÉMOIRE // 0.0 GiB", xalign=0)
        self.lbl_ram_det_title.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_ram_det_title.get_style_context().add_class("pk-perf-metric")
        self.lbl_ram_det_title.get_style_context().add_class("pk-accent")
        title_col.pack_start(self.lbl_ram_det_title, False, False, 0)

        self.lbl_ram_det_sub = Gtk.Label(label="En cours d'utilisation · Disponible · Swap", xalign=0)
        self.lbl_ram_det_sub.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_ram_det_sub.get_style_context().add_class("pk-perf-sub")
        self.lbl_ram_det_sub.get_style_context().add_class("pk-muted")
        title_col.pack_start(self.lbl_ram_det_sub, False, False, 0)
        hdr_card.pack_start(title_col, True, True, 0)

        right_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.lbl_ram_det_pct = Gtk.Label(label="0%", xalign=1)
        self.lbl_ram_det_pct.get_style_context().add_class("pk-perf-metric-lg")
        self.lbl_ram_det_pct.get_style_context().add_class("pk-accent")
        right_col.pack_start(self.lbl_ram_det_pct, False, False, 0)
        self.lbl_ram_det_swap = Gtk.Label(label="SWAP 0.0 / 0.0 GiB", xalign=1)
        self.lbl_ram_det_swap.get_style_context().add_class("pk-perf-sub")
        self.lbl_ram_det_swap.get_style_context().add_class("pk-muted")
        right_col.pack_start(self.lbl_ram_det_swap, False, False, 0)
        hdr_card.pack_end(right_col, False, False, 0)
        box.pack_start(hdr_card, False, False, 0)

        graph_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        graph_card.get_style_context().add_class("pk-perf-card")
        self.ram_detail_graph = _SparklineCanvas(height=168)
        graph_card.pack_start(self.ram_detail_graph, True, True, 0)
        self.ram_comp_bar = _MemoryCompositionBar(height=28)
        graph_card.pack_start(self.ram_comp_bar, False, False, 0)
        self.lbl_ram_legend = Gtk.Label(
            label="Composition : Applications (accent) · Noyau Slab (danger) · Cache & Buffers · Libre",
            xalign=0,
        )
        self.lbl_ram_legend.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_ram_legend.get_style_context().add_class("pk-perf-sub")
        self.lbl_ram_legend.get_style_context().add_class("pk-muted")
        graph_card.pack_start(self.lbl_ram_legend, False, False, 0)
        box.pack_start(graph_card, True, True, 0)

        spec_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        spec_row.set_homogeneous(True)
        use_card, self._ram_use_labels = self._create_kv_card(
            "RÉPARTITION MÉMOIRE",
            [
                ("used", "Utilisée (hors cache)"),
                ("avail", "Disponible réelle"),
                ("committed", "Validée / Limite"),
                ("cached", "Mise en cache (page + reclaim)"),
                ("buffers", "Tampons E/S (Buffers)"),
                ("shared", "Mémoire partagée (Shmem)"),
            ],
        )
        kern_card, self._ram_kern_labels = self._create_kv_card(
            "NOYAU & MÉMOIRE VIRTUELLE",
            [
                ("total", "Capacité physique totale"),
                ("free", "Libre brute (MemFree)"),
                ("act_inact", "Active / Inactive"),
                ("slab", "Noyau (Slab)"),
                ("tables", "PageTables / Dirty"),
                ("swap_dev", "Périphériques Swap"),
            ],
        )
        spec_row.pack_start(use_card, True, True, 0)
        spec_row.pack_start(kern_card, True, True, 0)
        box.pack_start(spec_row, False, False, 0)
        self._ram_kern_labels["swap_dev"].set_text(str(hw.get("swap_devices", "Aucun")))
        return box

    def show_tab(self, name: str) -> None:
        if name not in self._tab_buttons:
            return
        self.active_tab = name
        for tname, btn in self._tab_buttons.items():
            ctx = btn.get_style_context()
            active = tname == name
            ctx.remove_class("pk-tag-active" if not active else "pk-tag")
            ctx.add_class("pk-tag-active" if active else "pk-tag")
        self.view_stack.set_visible_child_name(name)
        if self._last_snap is not None:
            self._apply_snapshot_to_active_tab(self._last_snap)

    def _on_proc_user_scroll(self, *_args: Any) -> bool:
        self._scroll_gen += 1
        return False

    def _on_row_expanded(self, _tv: Gtk.TreeView, it: Gtk.TreeIter, _path: Gtk.TreePath) -> None:
        if self._updating_procs:
            return
        gkey = str(self.proc_store[it][1]).split(" (")[0].replace("▸ ", "").replace("📁 ", "").strip()
        if gkey:
            self._expanded_groups.add(gkey)

    def _on_row_collapsed(self, _tv: Gtk.TreeView, it: Gtk.TreeIter, _path: Gtk.TreePath) -> None:
        if self._updating_procs:
            return
        gkey = str(self.proc_store[it][1]).split(" (")[0].replace("▸ ", "").replace("📁 ", "").strip()
        self._expanded_groups.discard(gkey)

    @staticmethod
    def _group_name_for_proc(raw_name: str) -> str:
        low = raw_name.strip().lower()
        if any(k in low for k in ("discord", "vesktop", "crashpad")):
            return "discord"
        if any(k in low for k in ("zen", "isolated web", "webextensions", "web content", "rdd process", "socket process", "privileged cont")):
            return "zen-browser"
        if any(k in low for k in ("steam", "pressure-vessel", "reaper")):
            return "steam"
        if any(k in low for k in ("webkit",)):
            return "webkit"
        if any(k in low for k in ("code", "antigravity", "electron")):
            return low.split("-")[0].split()[0]
        return raw_name.strip() or "process"

    def _schedule_timer(self) -> None:
        if self._timer_id:
            GLib.source_remove(self._timer_id)
        self._timer_id = GLib.timeout_add(self.interval_ms, self._on_timer)

    def _on_perf_destroy(self, *_args: Any) -> None:
        if self._timer_id:
            GLib.source_remove(self._timer_id)
            self._timer_id = 0

    def on_theme_changed(self) -> None:
        self._sync_theme_to_canvases()

    def _on_timer(self) -> bool:
        cur_mtime = self._read_settings_mtime()
        if cur_mtime and cur_mtime != self._last_settings_mtime:
            self._last_settings_mtime = cur_mtime
            self._apply_css()
            self._sync_theme_to_canvases()
            self.queue_draw()
        if not self.paused:
            self._tick()
        return True

    def _refresh_sort_headers(self) -> None:
        cols = getattr(self, "_proc_cols", None)
        if not cols:
            return
        arrow = "▾" if self.sort_desc else "▴"
        for key, (col, base_title) in cols.items():
            col.set_title(f"{base_title} {arrow}" if key == self.sort_by else base_title)

    def _on_col_header_clicked(self, key: str) -> None:
        if self.sort_by == key:
            self.sort_desc = not self.sort_desc
        else:
            self.sort_by = key
            self.sort_desc = key not in ("name", "pid")
        self._refresh_sort_headers()
        self._tick()

    def set_sort(self, mode: str, descending: Optional[bool] = None) -> None:
        self.sort_by = mode
        if descending is not None:
            self.sort_desc = bool(descending)
        else:
            self.sort_desc = mode not in ("name", "pid")
        self._refresh_sort_headers()
        self._tick()

    def toggle_pause(self) -> None:
        self.paused = not self.paused
        self.btn_pause.set_label("reprendre" if self.paused else "pause")
        self.lbl_status.set_text("en pause" if self.paused else f"live {self.interval_ms // 1000}s")

    def _cycle_rate(self) -> None:
        order = [1000, 2000, 5000]
        idx = (order.index(self.interval_ms) + 1) % len(order) if self.interval_ms in order else 0
        self.interval_ms = order[idx]
        self.btn_rate.set_label(f"{self.interval_ms // 1000}s")
        self._schedule_timer()
        if not self.paused:
            self.lbl_status.set_text(f"live {self.interval_ms // 1000}s")

    def _on_base_key_press(self, widget: Gtk.Widget, event: Gdk.EventKey) -> bool:
        keyname = Gdk.keyval_name(event.keyval) or ""
        if keyname == "Escape" and self.active_tab != "overview":
            self.show_tab("overview")
            return True
        return super()._on_base_key_press(widget, event)

    def _on_perf_key(self, _w: Gtk.Widget, event: Gdk.EventKey) -> bool:
        if isinstance(self.get_focus(), Gtk.Entry):
            return False
        kv = event.keyval
        if kv == Gdk.KEY_space:
            self.toggle_pause()
            return True
        if kv in (Gdk.KEY_1, Gdk.KEY_KP_1):
            self.show_tab("overview")
            return True
        if kv in (Gdk.KEY_2, Gdk.KEY_KP_2):
            self.show_tab("cpu")
            return True
        if kv in (Gdk.KEY_3, Gdk.KEY_KP_3):
            self.show_tab("ram")
            return True
        if kv in (Gdk.KEY_r, Gdk.KEY_R):
            self._tick()
            return True
        if kv in (Gdk.KEY_c, Gdk.KEY_C):
            self.set_sort("cpu", descending=True)
            return True
        if kv in (Gdk.KEY_m, Gdk.KEY_M):
            self.set_sort("ram", descending=True)
            return True
        return False

    def _open_process_location(self, loc_dir: str) -> None:
        if not loc_dir or not Path(loc_dir).exists():
            self.lbl_footer.set_text("emplacement introuvable")
            return
        pkctl_path = PROJECT_ROOT / "pkctl"
        try:
            if pkctl_path.is_file():
                subprocess.Popen(
                    [sys.executable if not os.access(pkctl_path, os.X_OK) else str(pkctl_path), "app", loc_dir],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            elif shutil.which("xdg-open"):
                subprocess.Popen(
                    ["xdg-open", loc_dir],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            self.lbl_footer.set_text(f"dossier ouvert : {loc_dir}")
        except Exception as exc:
            self.lbl_footer.set_text(f"erreur ouverture : {exc}")

    def _show_process_details_dialog(self, pid: int, name: str, meta: Dict[str, Any]) -> None:
        dlg = Gtk.Dialog(title=f"Processus {pid}", transient_for=self, modal=True)
        dlg.set_decorated(False)
        dlg.set_default_size(560, -1)
        box = dlg.get_content_area()
        box.set_spacing(8)
        box.set_border_width(14)
        box.get_style_context().add_class("pk-overlay-dialog")

        hdr = Gtk.Label(label=f"PROCESSUS // {name} (PID {pid})", xalign=0)
        hdr.set_ellipsize(Pango.EllipsizeMode.END)
        hdr.get_style_context().add_class("pk-accent")
        box.pack_start(hdr, False, False, 0)

        rows = [
            ("État", meta.get("state") or "—"),
            ("Exécutable", meta.get("exe") or "— (accès restreint ou noyau)"),
            ("Dossier", meta.get("location_dir") or "—"),
            ("Répertoire actif", meta.get("cwd") or "—"),
            ("Commande", meta.get("cmdline") or "— (thread noyau ou vide)"),
        ]
        for cap, val in rows:
            line = Gtk.Label(label=f"{cap} : {val}", xalign=0)
            line.set_line_wrap(True)
            line.set_selectable(True)
            line.set_max_width_chars(76)
            line.get_style_context().add_class("pk-muted")
            box.pack_start(line, False, False, 0)

        row_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row_btns.set_halign(Gtk.Align.END)
        if meta.get("location_dir"):
            b_dir = Gtk.Button(label="ouvrir le dossier")
            b_dir.get_style_context().add_class("pk-tag")
            b_dir.connect("clicked", lambda *_: (self._open_process_location(str(meta["location_dir"])), dlg.destroy()))
            row_btns.pack_start(b_dir, False, False, 0)
        if meta.get("exe") or meta.get("cmdline"):
            b_cp = Gtk.Button(label="copier le chemin")
            b_cp.get_style_context().add_class("pk-tag")
            cp_txt = str(meta.get("exe") or meta.get("cmdline"))
            b_cp.connect(
                "clicked",
                lambda *_: (
                    Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(cp_txt, -1),
                    self.lbl_footer.set_text(f"copié : {cp_txt}"),
                ),
            )
            row_btns.pack_start(b_cp, False, False, 0)
        b_ok = Gtk.Button(label="fermer")
        b_ok.get_style_context().add_class("pk-tag-active")
        b_ok.connect("clicked", lambda *_: dlg.response(Gtk.ResponseType.CLOSE))
        row_btns.pack_start(b_ok, False, False, 0)
        box.pack_start(row_btns, False, False, 4)

        dlg.show_all()
        dlg.run()
        dlg.destroy()

    def _signal_pid(self, pid: int, name: str, sig: int, sig_label: str) -> None:
        try:
            os.kill(pid, sig)
            self.lbl_footer.set_text(f"{sig_label} envoyé à {name} ({pid})")
            GLib.timeout_add(200, lambda: (self._tick(), False)[1])
        except OSError as exc:
            self.lbl_footer.set_text(f"erreur {sig_label} {pid} : {exc}")

    def _kill_pid(self, pid: int, name: str, sig: int = signal.SIGTERM) -> None:
        sig_label = "SIGKILL" if sig == signal.SIGKILL else "SIGTERM"
        act_label = "Forcer l'arrêt" if sig == signal.SIGKILL else "Terminer"
        dlg = Gtk.Dialog(title="Confirmation", transient_for=self, modal=True)
        dlg.set_decorated(False)
        box = dlg.get_content_area()
        box.set_spacing(10)
        box.set_border_width(14)
        box.get_style_context().add_class("pk-overlay-dialog")
        lbl = Gtk.Label(label=f"{act_label} le processus « {name} » (PID {pid}) ?", xalign=0)
        lbl.get_style_context().add_class("pk-accent")
        box.pack_start(lbl, False, False, 0)
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row.set_halign(Gtk.Align.END)
        b_no = Gtk.Button(label="Annuler")
        b_no.get_style_context().add_class("pk-ghost")
        b_no.connect("clicked", lambda *_: dlg.response(Gtk.ResponseType.CANCEL))
        b_ok = Gtk.Button(label=f"{act_label} ({sig_label})")
        b_ok.get_style_context().add_class("pk-tag-danger")
        b_ok.connect("clicked", lambda *_: dlg.response(Gtk.ResponseType.YES))
        row.pack_start(b_no, False, False, 0)
        row.pack_start(b_ok, False, False, 0)
        box.pack_start(row, False, False, 0)
        dlg.show_all()
        resp = dlg.run()
        dlg.destroy()
        if resp == Gtk.ResponseType.YES:
            self._signal_pid(pid, name, sig, sig_label)

    def _kill_selected(self) -> None:
        model, it = self.proc_tree.get_selection().get_selected()
        if not it:
            return
        self._kill_pid(int(model[it][0]), str(model[it][1]), signal.SIGTERM)

    def _build_proc_context_menu(self, pid: int, name: str) -> Gtk.Menu:
        meta = inspect_process_metadata(pid)
        menu = Gtk.Menu()

        mi_open = Gtk.MenuItem(label="📂 Ouvrir l'emplacement du fichier")
        mi_open.set_sensitive(bool(meta.get("location_dir")))
        mi_open.connect("activate", lambda *_: self._open_process_location(str(meta.get("location_dir") or "")))
        menu.append(mi_open)

        mi_det = Gtk.MenuItem(label="ℹ Détails & ligne de commande")
        mi_det.connect("activate", lambda *_: self._show_process_details_dialog(pid, name, meta))
        menu.append(mi_det)

        mi_copy = Gtk.MenuItem(label=f"📋 Copier le PID ({pid})")
        mi_copy.connect(
            "activate",
            lambda *_: (
                Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(str(pid), -1),
                self.lbl_footer.set_text(f"PID copié : {pid}"),
            ),
        )
        menu.append(mi_copy)

        menu.append(Gtk.SeparatorMenuItem())

        is_stopped = "stopped" in str(meta.get("state", "")).lower() or str(meta.get("state", "")).startswith("T")
        if is_stopped:
            mi_sig = Gtk.MenuItem(label="▶ Reprendre (SIGCONT)")
            mi_sig.connect("activate", lambda *_: self._signal_pid(pid, name, signal.SIGCONT, "SIGCONT"))
        else:
            mi_sig = Gtk.MenuItem(label="⏸ Suspendre (SIGSTOP)")
            mi_sig.connect("activate", lambda *_: self._signal_pid(pid, name, signal.SIGSTOP, "SIGSTOP"))
        menu.append(mi_sig)

        mi_term = Gtk.MenuItem(label="✕ Terminer le processus (SIGTERM)")
        mi_term.connect("activate", lambda *_: self._kill_pid(pid, name, signal.SIGTERM))
        menu.append(mi_term)

        mi_kill = Gtk.MenuItem(label="⚠ Forcer l'arrêt (SIGKILL)")
        mi_kill.connect("activate", lambda *_: self._kill_pid(pid, name, signal.SIGKILL))
        menu.append(mi_kill)

        menu.show_all()
        return menu

    def _on_proc_button_press(self, tree: Gtk.TreeView, event: Gdk.EventButton) -> bool:
        if getattr(event, "button", 0) != 3:
            return False
        hit = tree.get_path_at_pos(int(event.x), int(event.y))
        if not hit:
            return False
        path = hit[0]
        sel = tree.get_selection()
        sel.select_path(path)
        it = self.proc_store.get_iter(path)
        if it is None:
            return False
        pid = int(self.proc_store[it][0])
        name = str(self.proc_store[it][1])
        menu = self._build_proc_context_menu(pid, name)
        self._active_proc_menu = menu
        menu.popup_at_pointer(event)
        return True

    def _sync_tree_children(self, parent_it: Gtk.TreeIter, rows: List[List[Any]]) -> List[Tuple[int, Gtk.TreeIter]]:
        out: List[Tuple[int, Gtk.TreeIter]] = []
        for idx, values in enumerate(rows):
            child_it = self.proc_store.iter_nth_child(parent_it, idx)
            if child_it is None:
                child_it = self.proc_store.append(parent_it, values)
            else:
                self.proc_store[child_it] = values
            out.append((int(values[0]), child_it))
        while True:
            extra = self.proc_store.iter_nth_child(parent_it, len(rows))
            if extra is None:
                break
            self.proc_store.remove(extra)
        return out

    def _update_process_tree(self, snap: Dict[str, Any]) -> None:
        vadj = self.proc_scroll.get_vadjustment()
        hadj = self.proc_scroll.get_hadjustment()
        saved_v = float(vadj.get_value()) if vadj is not None else 0.0
        saved_h = float(hadj.get_value()) if hadj is not None else 0.0
        prev_upper = float(vadj.get_upper()) if vadj is not None else 0.0
        prev_page = float(vadj.get_page_size()) if vadj is not None else 0.0
        prev_max = max(0.0, prev_upper - prev_page)
        was_at_bottom = prev_max > 0.0 and saved_v >= (prev_max - 4.0)

        sel = self.proc_tree.get_selection()
        model, it = sel.get_selected()
        selected_pid = int(model[it][0]) if it is not None else None

        grouped: Dict[str, List[Dict[str, Any]]] = {}
        for p in snap["processes"]:
            gname = self._group_name_for_proc(str(p["name"]))
            grouped.setdefault(gname, []).append(p)

        group_records = []
        for gname, plist in grouped.items():
            tot_rss = sum(float(x["rss_mb"]) for x in plist)
            tot_ram_pct = sum(float(x["ram_pct"]) for x in plist)
            tot_cpu_pct = sum(float(x["cpu_pct"]) for x in plist)
            lead_pid = int(plist[0]["pid"])
            group_records.append((gname, lead_pid, plist, tot_rss, tot_ram_pct, tot_cpu_pct))

        if self.sort_by == "cpu":
            group_records.sort(key=lambda r: (r[5], r[3]), reverse=self.sort_desc)
            child_sort_key = lambda x: (float(x["cpu_pct"]), float(x["rss_mb"]))
        elif self.sort_by == "pid":
            group_records.sort(key=lambda r: r[1], reverse=self.sort_desc)
            child_sort_key = lambda x: int(x["pid"])
        elif self.sort_by == "name":
            group_records.sort(key=lambda r: r[0].lower(), reverse=self.sort_desc)
            child_sort_key = lambda x: str(x["name"]).lower()
        else:
            group_records.sort(key=lambda r: (r[3], r[5]), reverse=self.sort_desc)
            child_sort_key = lambda x: (float(x["rss_mb"]), float(x["cpu_pct"]))
        for _gname, _lpid, plist, *_ in group_records:
            if len(plist) > 1:
                plist.sort(key=child_sort_key, reverse=self.sort_desc)

        restore_iter: Optional[Gtk.TreeIter] = None
        expand_targets: List[Tuple[Gtk.TreePath, bool]] = []
        self._updating_procs = True
        try:
            for idx, (gname, lead_pid, plist, tot_rss, tot_ram_pct, tot_cpu_pct) in enumerate(group_records):
                row_it = self.proc_store.iter_nth_child(None, idx)
                if len(plist) > 1:
                    row_vals = [
                        lead_pid,
                        f"▸ {gname} ({len(plist)} proc)",
                        f"{tot_rss:.1f}",
                        f"{tot_ram_pct:.1f}%",
                        f"{tot_cpu_pct:.1f}%",
                    ]
                else:
                    p0 = plist[0]
                    row_vals = [
                        int(p0["pid"]),
                        str(p0["name"]),
                        f"{p0['rss_mb']:.1f}",
                        f"{p0['ram_pct']:.1f}%",
                        f"{p0['cpu_pct']:.1f}%",
                    ]

                if row_it is None:
                    row_it = self.proc_store.append(None, row_vals)
                else:
                    self.proc_store[row_it] = row_vals

                if selected_pid is not None and row_vals[0] == selected_pid and restore_iter is None:
                    restore_iter = row_it

                if len(plist) > 1:
                    child_rows = [
                        [
                            int(p["pid"]),
                            f"└─ {p['name']}",
                            f"{p['rss_mb']:.1f}",
                            f"{p['ram_pct']:.1f}%",
                            f"{p['cpu_pct']:.1f}%",
                        ]
                        for p in plist
                    ]
                    synced = self._sync_tree_children(row_it, child_rows)
                    for cpid, cit in synced:
                        if selected_pid is not None and cpid == selected_pid:
                            restore_iter = cit
                    path = self.proc_store.get_path(row_it)
                    if path is not None:
                        expand_targets.append((path, gname in self._expanded_groups))
                else:
                    self._sync_tree_children(row_it, [])

            while True:
                extra_top = self.proc_store.iter_nth_child(None, len(group_records))
                if extra_top is None:
                    break
                self.proc_store.remove(extra_top)

            for path, should_expand in expand_targets:
                is_exp = self.proc_tree.row_expanded(path)
                if should_expand and not is_exp:
                    self.proc_tree.expand_row(path, False)
                elif not should_expand and is_exp:
                    self.proc_tree.collapse_row(path)

            if restore_iter is not None:
                sel.select_iter(restore_iter)
        finally:
            self._updating_procs = False

        if vadj is not None:
            def _apply_scroll_pos() -> None:
                new_max = max(0.0, float(vadj.get_upper()) - float(vadj.get_page_size()))
                if new_max <= 0.0:
                    return
                target_v = new_max if was_at_bottom else min(saved_v, new_max)
                vadj.set_value(target_v)
                if hadj is not None:
                    hadj.set_value(saved_h)

            _apply_scroll_pos()
            self._scroll_gen += 1
            expected_gen = self._scroll_gen

            def _post_layout_restore() -> bool:
                if self._scroll_gen == expected_gen and self.get_realized():
                    _apply_scroll_pos()
                return False

            GLib.idle_add(_post_layout_restore)

    def _update_overview_tab(self, snap: Dict[str, Any]) -> None:
        cpu = snap["cpu_pct"]
        freq = snap["cpu_freq_ghz"]
        temp = snap["temp_c"]
        mem = snap["mem"]
        disk = snap["disk"]

        self.lbl_cpu_val.set_text(f"CPU  {cpu:4.1f}%")
        freq_s = f"{freq:.2f} GHz" if freq is not None else "— GHz"
        temp_s = f"{temp:.0f}°C" if temp is not None else "—°C"
        self.lbl_cpu_meta.set_text(f"{freq_s}  |  {temp_s}  ↗")
        self.cpu_graph.update_data(self.telemetry.cpu_history)
        self.core_matrix.update_cores(snap["core_pcts"])

        self.lbl_ram_val.set_text(f"RAM  {mem['used_gb']:.1f} / {mem['total_gb']:.1f} GiB ({mem['ram_pct']:.0f}%)")
        if mem["swap_total_gb"] > 0:
            self.lbl_swap_meta.set_text(f"SWAP {mem['swap_used_gb']:.1f} / {mem['swap_total_gb']:.1f} GiB  ↗")
        else:
            self.lbl_swap_meta.set_text("SWAP inactif  ↗")
        self.lbl_ram_avail.set_text(f"disponible : {mem['avail_gb']:.1f} GiB")
        self.ram_graph.update_data(self.telemetry.ram_history, self.telemetry.swap_history)

        self.lbl_net.set_text(f"NET  ↓ {_fmt_rate(snap['rx_rate'])}  ↑ {_fmt_rate(snap['tx_rate'])}")
        self.lbl_disk.set_text(f"DISK /  {disk['used_gb']:.1f} / {disk['total_gb']:.1f} GiB ({disk['pct']:.0f}%)")
        self.lbl_uptime.set_text(f"LOAD {snap['load_1m']}  |  UP {snap['uptime']}")
        self._update_process_tree(snap)

    def _update_cpu_detail_tab(self, snap: Dict[str, Any]) -> None:
        cpu = snap["cpu_pct"]
        freq = snap["cpu_freq_ghz"]
        temp = snap["temp_c"]
        freq_s = f"{freq:.2f} GHz" if freq is not None else "— GHz"
        temp_s = f"{temp:.0f}°C" if temp is not None else "—°C"

        self.lbl_cpu_det_pct.set_text(f"{cpu:4.1f}%")
        self.lbl_cpu_det_meta.set_text(f"{freq_s}  |  {temp_s}")
        self.cpu_detail_graph.update_data(self.telemetry.cpu_history)
        self.cpu_detail_cores.update_cores(snap["core_pcts"])

        self._cpu_live_labels["util"].set_text(f"{cpu:.1f}%")
        self._cpu_live_labels["freq"].set_text(freq_s)
        self._cpu_live_labels["temp"].set_text(temp_s)
        self._cpu_live_labels["procs"].set_text(f"{snap['procs_total']} proc / {snap['threads_total']} threads")
        self._cpu_live_labels["load"].set_text(f"{snap['load_1m']} / {snap['load_5m']} / {snap['load_15m']}")
        self._cpu_live_labels["rates"].set_text(
            f"{int(snap['ctxt_per_sec'])} ctxt/s · {int(snap['intr_per_sec'])} irq/s"
        )
        self._cpu_live_labels["uptime"].set_text(str(snap["uptime"]))

    def _update_ram_detail_tab(self, snap: Dict[str, Any]) -> None:
        mem = snap["mem"]
        self.lbl_ram_det_title.set_text(f"MÉMOIRE // {mem['total_gb']:.1f} GiB")
        self.lbl_ram_det_sub.set_text(
            f"Utilisée : {mem['used_gb']:.2f} GiB  ·  Disponible : {mem['avail_gb']:.2f} GiB  ·  "
            f"Cache : {mem['cached_gb']:.2f} GiB"
        )
        self.lbl_ram_det_pct.set_text(f"{mem['ram_pct']:.0f}%")
        if mem["swap_total_gb"] > 0:
            self.lbl_ram_det_swap.set_text(
                f"SWAP {mem['swap_used_gb']:.1f} / {mem['swap_total_gb']:.1f} GiB ({mem['swap_pct']:.0f}%)"
            )
        else:
            self.lbl_ram_det_swap.set_text("SWAP inactif")

        self.ram_detail_graph.update_data(self.telemetry.ram_history, self.telemetry.swap_history)
        self.ram_comp_bar.update_mem(mem)

        self._ram_use_labels["used"].set_text(f"{mem['used_gb']:.2f} GiB ({mem['ram_pct']:.1f}%)")
        self._ram_use_labels["avail"].set_text(f"{mem['avail_gb']:.2f} GiB")
        self._ram_use_labels["committed"].set_text(f"{mem['committed_gb']:.2f} / {mem['commit_limit_gb']:.2f} GiB")
        self._ram_use_labels["cached"].set_text(f"{mem['cached_gb']:.2f} GiB")
        self._ram_use_labels["buffers"].set_text(f"{mem['buffers_gb'] * 1024.0:.0f} MiB")
        self._ram_use_labels["shared"].set_text(f"{mem['shared_gb'] * 1024.0:.0f} MiB")

        self._ram_kern_labels["total"].set_text(f"{mem['total_gb']:.2f} GiB")
        self._ram_kern_labels["free"].set_text(f"{mem['free_gb']:.2f} GiB")
        self._ram_kern_labels["act_inact"].set_text(f"{mem['active_gb']:.2f} / {mem['inactive_gb']:.2f} GiB")
        self._ram_kern_labels["slab"].set_text(f"{mem['slab_gb'] * 1024.0:.0f} MiB")
        self._ram_kern_labels["tables"].set_text(f"{mem['page_tables_mb']:.1f} MiB / {mem['dirty_mb']:.1f} MiB")

    def _apply_snapshot_to_active_tab(self, snap: Dict[str, Any]) -> None:
        if self.active_tab == "cpu":
            self._update_cpu_detail_tab(snap)
        elif self.active_tab == "ram":
            self._update_ram_detail_tab(snap)
        else:
            self._update_overview_tab(snap)

    def _tick(self) -> None:
        snap = self.telemetry.sample(sort_by=self.sort_by, query=self.filter_query)
        self._last_snap = snap
        self._apply_snapshot_to_active_tab(snap)
        if not self.paused:
            self.lbl_status.set_text(f"live {self.interval_ms // 1000}s")


def run_self_test() -> int:
    tel = SystemTelemetry()
    s1 = tel.sample(sort_by="ram")
    s2 = tel.sample(sort_by="cpu")
    assert s1["mem"]["total_gb"] > 0
    assert s1["mem"]["cached_gb"] >= 0
    assert s1["hardware"]["cpu_model"]
    assert len(s2["core_pcts"]) >= 1
    assert isinstance(s1["processes"], list)
    print(
        f"SELF-TEST OK: cpu={s2['cpu_pct']:.1f}% ram={s2['mem']['ram_pct']:.1f}% "
        f"cores={len(s2['core_pcts'])} procs={len(s2['processes'])}"
    )
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Project_K — Moniteur de performances système")
    parser.add_argument("--check", "--self-test", dest="self_test", action="store_true", help="Auto-test sans interface GTK")
    args = parser.parse_args(argv)
    if args.self_test:
        return run_self_test()

    win = PerfWindow(standalone=True)
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
