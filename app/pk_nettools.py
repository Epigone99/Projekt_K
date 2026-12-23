#!/usr/bin/env python3
"""
Project_K — Boîte à Outils Réseau & Diagnostics (`app/pk_nettools.py`).
  - Interfaces locales, passerelle, DNS et ports en écoute (`ss -tuln`)
  - Ping temps réel avec courbe de latence vectorielle Cairo (min/moy/max)
  - Résolution DNS & testeur de ports TCP non-bloquant
  - Accès direct aux cibles SSH / LAN configurées dans `config/settings.json`
"""

from __future__ import annotations

import argparse
from collections import deque
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import threading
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

_PING_MS_RE = re.compile(r"time[=<]([0-9.]+)\s*ms", re.IGNORECASE)


def read_dns_servers() -> List[str]:
    servers: List[str] = []
    try:
        for line in Path("/etc/resolv.conf").read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if line.startswith("nameserver "):
                parts = line.split()
                if len(parts) >= 2:
                    servers.append(parts[1])
    except OSError:
        pass
    return servers


def get_local_interfaces() -> str:
    if shutil.which("ip"):
        try:
            p = subprocess.run(["ip", "-brief", "addr"], capture_output=True, text=True, timeout=3)
            if p.returncode == 0 and p.stdout.strip():
                return p.stdout.strip()
        except Exception:
            pass
    try:
        return f"hostname: {socket.gethostname()}"
    except Exception:
        return "(indisponible)"


def get_listening_ports() -> str:
    if shutil.which("ss"):
        try:
            p = subprocess.run(["ss", "-tuln"], capture_output=True, text=True, timeout=3)
            if p.returncode == 0 and p.stdout.strip():
                return p.stdout.strip()
        except Exception:
            pass
    return "(commande `ss` indisponible)"


def parse_port_list(raw: str) -> List[int]:
    ports: List[int] = []
    for tok in re.split(r"[\s,;]+", (raw or "").strip()):
        if not tok:
            continue
        if "-" in tok:
            a, b = tok.split("-", 1)
            try:
                lo, hi = int(a), int(b)
                if 1 <= lo <= hi <= 65535 and hi - lo <= 100:
                    ports.extend(range(lo, hi + 1))
            except ValueError:
                continue
        else:
            try:
                p = int(tok)
                if 1 <= p <= 65535:
                    ports.append(p)
            except ValueError:
                continue
    return sorted(set(ports))[:128]


def probe_tcp_port(host: str, port: int, timeout: float = 0.6) -> Tuple[bool, float]:
    t0 = time.monotonic()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, (time.monotonic() - t0) * 1000.0
    except OSError:
        return False, 0.0


def resolve_dns(host: str) -> Dict[str, Any]:
    h = (host or "").strip()
    if not h:
        raise ValueError("hôte vide")
    ips: List[str] = []
    for info in socket.getaddrinfo(h, None):
        addr = str(info[4][0])
        if addr not in ips:
            ips.append(addr)
    ptr = ""
    if ips:
        try:
            ptr = socket.gethostbyaddr(ips[0])[0]
        except Exception:
            ptr = ""
    return {"host": h, "ips": ips, "ptr": ptr}


class _LatencyGraph(Gtk.DrawingArea):
    def __init__(self) -> None:
        super().__init__()
        self.set_size_request(240, 110)
        self._samples: Deque[Optional[float]] = deque(maxlen=40)
        self._accent: Tuple[float, float, float] = (1.0, 1.0, 1.0)
        self._danger: Tuple[float, float, float] = (0.94, 0.27, 0.27)
        self._muted: Tuple[float, float, float] = (0.6, 0.6, 0.65)
        self.connect("draw", self._on_draw)

    def set_colors(self, accent: Tuple[float, float, float], danger: Tuple[float, float, float], muted: Tuple[float, float, float]) -> None:
        self._accent, self._danger, self._muted = accent, danger, muted
        self.queue_draw()

    def push(self, ms: Optional[float]) -> None:
        self._samples.append(ms)
        self.queue_draw()

    def clear(self) -> None:
        self._samples.clear()
        self.queue_draw()

    def _on_draw(self, _w: Gtk.Widget, cr: cairo.Context) -> bool:
        w = float(self.get_allocated_width())
        h = float(self.get_allocated_height())
        cr.set_line_width(1.0)
        cr.set_source_rgba(*self._muted, 0.18)
        for frac in (0.25, 0.5, 0.75):
            y = h * frac
            cr.move_to(0, y)
            cr.line_to(w, y)
            cr.stroke()

        vals = [v for v in self._samples if v is not None]
        if not self._samples:
            return False
        vmax = max(vals) * 1.2 if vals else 100.0
        vmax = max(10.0, vmax)
        n = len(self._samples)
        step = w / float(max(1, self._samples.maxlen - 1))

        cr.set_line_width(2.0)
        prev_ok = False
        for i, v in enumerate(self._samples):
            x = i * step
            if v is None:
                prev_ok = False
                cr.set_source_rgba(*self._danger, 0.85)
                cr.arc(x, h - 6.0, 3.0, 0, 6.283)
                cr.fill()
                continue
            y = max(6.0, h - 6.0 - (v / vmax) * (h - 14.0))
            cr.set_source_rgba(*self._accent, 0.95)
            if not prev_ok:
                cr.move_to(x, y)
                prev_ok = True
            else:
                cr.line_to(x, y)
                cr.stroke()
                cr.move_to(x, y)
        return False


class NetToolsWindow(BaseMinimalViewerWindow):
    def __init__(self, theme_engine: Optional[ThemeEngine] = None, standalone: bool = True) -> None:
        super().__init__(
            Path("nettools"),
            "nettools",
            theme_engine=theme_engine,
            standalone=standalone,
            width=820,
            height=580,
        )
        self.lbl_title.set_text("Outils Réseau")
        self.set_title("Outils Réseau")
        self._ping_stop = threading.Event()
        self._ping_thread: Optional[threading.Thread] = None
        self._ping_stats: List[Optional[float]] = []

        self._build_ui()
        self._sync_graph_colors()
        self._refresh_local_info()
        self._refresh_ssh_targets()
        self.connect("destroy", lambda *_: self._stop_ping())

    def _on_base_key_press(self, _widget: Gtk.Widget, event: Gdk.EventKey) -> bool:
        keyname = Gdk.keyval_name(event.keyval) or ""
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        if keyname == "F11":
            self.toggle_fullscreen()
            return True
        if ctrl and keyname in ("q", "Q"):
            self.close_viewer()
            return True
        return False

    def _sync_graph_colors(self) -> None:
        c = self.theme_engine.get_active_theme()["colors"]
        accent = tuple(v / 255.0 for v in _hex_to_rgb(c.get("accent", "#ffffff")))
        danger = tuple(v / 255.0 for v in _hex_to_rgb(c.get("danger", "#ef4444")))
        muted = tuple(v / 255.0 for v in _hex_to_rgb(c.get("fg_muted", "#a1a1aa")))
        self.lat_graph.set_colors(accent, danger, muted)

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
        for tid, lbl in [
            ("local", "Interfaces & Ports"),
            ("ping", "Ping & Latence"),
            ("scan", "DNS & Ports TCP"),
            ("ssh", "Cibles SSH"),
        ]:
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

        self._build_local_page()
        self._build_ping_page()
        self._build_scan_page()
        self._build_ssh_page()
        self._switch_tab("local")

    def _make_ro_view(self) -> Tuple[Gtk.ScrolledWindow, Gtk.TextView]:
        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sc.get_style_context().add_class("pk-settings-section")
        tv = Gtk.TextView()
        tv.set_editable(False)
        tv.set_wrap_mode(Gtk.WrapMode.NONE)
        tv.set_left_margin(6)
        tv.set_top_margin(6)
        sc.add(tv)
        return sc, tv

    def _build_local_page(self) -> None:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.lbl_dns = Gtk.Label(label="DNS : —", xalign=0)
        self.lbl_dns.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_dns.get_style_context().add_class("pk-muted")
        bar.pack_start(self.lbl_dns, True, True, 0)
        btn_ref = Gtk.Button(label="rafraîchir")
        btn_ref.get_style_context().add_class("pk-tag")
        btn_ref.connect("clicked", lambda *_: self._refresh_local_info())
        bar.pack_end(btn_ref, False, False, 0)
        page.pack_start(bar, False, False, 0)

        lbl_if = Gtk.Label(label="INTERFACES RÉSEAU", xalign=0)
        lbl_if.get_style_context().add_class("pk-section-title")
        page.pack_start(lbl_if, False, False, 0)
        sc1, self.tv_ifaces = self._make_ro_view()
        sc1.set_size_request(-1, 130)
        page.pack_start(sc1, False, False, 0)

        lbl_pt = Gtk.Label(label="PORTS EN ÉCOUTE (TCP / UDP)", xalign=0)
        lbl_pt.get_style_context().add_class("pk-section-title")
        page.pack_start(lbl_pt, False, False, 0)
        sc2, self.tv_ports = self._make_ro_view()
        page.pack_start(sc2, True, True, 0)
        self.stack.add_named(page, "local")

    def _refresh_local_info(self) -> None:
        dns = read_dns_servers()
        self.lbl_dns.set_text("DNS : " + (", ".join(dns) if dns else "(non détecté)"))
        self.tv_ifaces.get_buffer().set_text(get_local_interfaces())
        self.tv_ports.get_buffer().set_text(get_listening_ports())

    def _build_ping_page(self) -> None:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.entry_ping_host = Gtk.Entry()
        self.entry_ping_host.set_width_chars(14)
        self.entry_ping_host.set_text("1.1.1.1")
        self.entry_ping_host.set_placeholder_text("hôte ou IP (ex: 1.1.1.1, github.com)")
        self.entry_ping_host.get_style_context().add_class("pk-minimal-entry")
        self.entry_ping_host.connect("activate", lambda *_: self._toggle_ping())
        bar.pack_start(self.entry_ping_host, True, True, 0)

        self.btn_ping = Gtk.Button(label="ping")
        self.btn_ping.get_style_context().add_class("pk-tag-active")
        self.btn_ping.connect("clicked", lambda *_: self._toggle_ping())
        bar.pack_end(self.btn_ping, False, False, 0)
        page.pack_start(bar, False, False, 0)

        self.lbl_ping_stats = Gtk.Label(label="Prêt", xalign=0)
        self.lbl_ping_stats.get_style_context().add_class("pk-accent")
        page.pack_start(self.lbl_ping_stats, False, False, 0)

        gwrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        gwrap.get_style_context().add_class("pk-settings-section")
        self.lat_graph = _LatencyGraph()
        gwrap.pack_start(self.lat_graph, True, True, 0)
        page.pack_start(gwrap, False, False, 0)

        sc, self.tv_ping_log = self._make_ro_view()
        page.pack_start(sc, True, True, 0)
        self.stack.add_named(page, "ping")

    def _stop_ping(self) -> None:
        self._ping_stop.set()
        self.btn_ping.set_label("ping")

    def _toggle_ping(self) -> None:
        if self._ping_thread is not None and self._ping_thread.is_alive():
            self._stop_ping()
            return
        host = self.entry_ping_host.get_text().strip()
        if not host:
            return
        self._ping_stop.clear()
        self._ping_stats.clear()
        self.lat_graph.clear()
        self.tv_ping_log.get_buffer().set_text("")
        self.btn_ping.set_label("arrêter")

        def worker() -> None:
            for seq in range(1, 31):
                if self._ping_stop.is_set():
                    break
                ms: Optional[float] = None
                line_txt = ""
                try:
                    p = subprocess.run(["ping", "-c", "1", "-W", "1", host], capture_output=True, text=True, timeout=2.5)
                    m = _PING_MS_RE.search(p.stdout)
                    if p.returncode == 0 and m:
                        ms = float(m.group(1))
                        line_txt = f"#{seq:02d}  {host}  →  {ms:.2f} ms"
                    else:
                        line_txt = f"#{seq:02d}  {host}  →  timeout / perte"
                except Exception as exc:
                    line_txt = f"#{seq:02d}  erreur : {exc}"

                def _ui(val: Optional[float] = ms, txt: str = line_txt) -> bool:
                    self._ping_stats.append(val)
                    self.lat_graph.push(val)
                    buf = self.tv_ping_log.get_buffer()
                    buf.insert(buf.get_end_iter(), txt + "\n")
                    ok_vals = [x for x in self._ping_stats if x is not None]
                    loss = int(round((1 - len(ok_vals) / max(1, len(self._ping_stats))) * 100))
                    if ok_vals:
                        self.lbl_ping_stats.set_text(
                            f"min {min(ok_vals):.1f} ms  •  moy {sum(ok_vals)/len(ok_vals):.1f} ms  •  max {max(ok_vals):.1f} ms  •  perte {loss}%"
                        )
                    else:
                        self.lbl_ping_stats.set_text(f"aucune réponse  •  perte {loss}%")
                    return False

                GLib.idle_add(_ui)
                if self._ping_stop.wait(0.8):
                    break
            GLib.idle_add(lambda: (self.btn_ping.set_label("ping"), False)[1])

        self._ping_thread = threading.Thread(target=worker, daemon=True)
        self._ping_thread.start()

    def _build_scan_page(self) -> None:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        grid = Gtk.Grid()
        grid.set_row_spacing(6)
        grid.set_column_spacing(8)

        self.entry_scan_host = Gtk.Entry()
        self.entry_scan_host.set_width_chars(12)
        self.entry_scan_host.set_hexpand(True)
        self.entry_scan_host.set_text("127.0.0.1")
        self.entry_scan_host.set_placeholder_text("hôte / IP")
        self.entry_scan_host.get_style_context().add_class("pk-minimal-entry")

        self.entry_scan_ports = Gtk.Entry()
        self.entry_scan_ports.set_width_chars(16)
        self.entry_scan_ports.set_hexpand(True)
        self.entry_scan_ports.set_text("22, 80, 443, 3000, 5432, 8000, 8080")
        self.entry_scan_ports.set_placeholder_text("ports (ex: 22, 80, 443, 8000-8010)")
        self.entry_scan_ports.get_style_context().add_class("pk-minimal-entry")

        self.btn_scan = Gtk.Button(label="analyser")
        self.btn_scan.get_style_context().add_class("pk-tag-active")
        self.btn_scan.connect("clicked", lambda *_: self._run_dns_and_scan())

        grid.attach(self.entry_scan_host, 0, 0, 1, 1)
        grid.attach(self.entry_scan_ports, 1, 0, 1, 1)
        grid.attach(self.btn_scan, 2, 0, 1, 1)
        page.pack_start(grid, False, False, 0)

        sc, self.tv_scan_out = self._make_ro_view()
        page.pack_start(sc, True, True, 0)
        self.stack.add_named(page, "scan")

    def _run_dns_and_scan(self) -> None:
        host = self.entry_scan_host.get_text().strip()
        ports = parse_port_list(self.entry_scan_ports.get_text())
        if not host:
            return
        self.btn_scan.set_sensitive(False)
        self.tv_scan_out.get_buffer().set_text(f"Analyse de {host} ({len(ports)} port(s))...\n")

        def worker() -> None:
            lines: List[str] = []
            try:
                dns = resolve_dns(host)
                lines.append(f"DNS {host} → {', '.join(dns['ips']) or '(aucune IP)'}")
                if dns["ptr"]:
                    lines.append(f"PTR → {dns['ptr']}")
            except Exception as exc:
                lines.append(f"DNS erreur : {exc}")
            lines.append("")
            open_count = 0
            for port in ports:
                is_open, ms = probe_tcp_port(host, port, timeout=0.45)
                if is_open:
                    open_count += 1
                    lines.append(f"  [OUVERT]  TCP/{port:<5d}  ({ms:.1f} ms)")
            if open_count == 0:
                lines.append("  Aucun port TCP ouvert parmi la liste testée.")

            def _done() -> bool:
                self.tv_scan_out.get_buffer().set_text("\n".join(lines))
                self.btn_scan.set_sensitive(True)
                return False

            GLib.idle_add(_done)

        threading.Thread(target=worker, daemon=True).start()

    def _build_ssh_page(self) -> None:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        lbl = Gtk.Label(label="CIBLES SSH / LAN CONFIGURÉES (settings.json)", xalign=0)
        lbl.get_style_context().add_class("pk-section-title")
        page.pack_start(lbl, False, False, 0)

        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.ssh_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        sc.add(self.ssh_box)
        page.pack_start(sc, True, True, 0)
        self.stack.add_named(page, "ssh")

    def _refresh_ssh_targets(self) -> None:
        for ch in self.ssh_box.get_children():
            self.ssh_box.remove(ch)
        settings = self.theme_engine.load_settings()
        targets = settings.get("network_targets") if isinstance(settings, dict) else []
        if not isinstance(targets, list) or not targets:
            lbl = Gtk.Label(
                label="Aucune cible SSH configurée.\nAjoute tes serveurs LAN dans Paramètres (⚙) → Réseau & HUD du gestionnaire de fichiers.",
                xalign=0,
            )
            lbl.set_line_wrap(True)
            lbl.get_style_context().add_class("pk-muted")
            self.ssh_box.pack_start(lbl, False, False, 8)
        else:
            for t in targets:
                if not isinstance(t, dict):
                    continue
                tid = str(t.get("id", "host"))
                host = str(t.get("host", ""))
                user = str(t.get("user", ""))
                port = int(t.get("port", 22) or 22)
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                row.get_style_context().add_class("pk-row-dir")
                lbl = Gtk.Label(label=f"{tid}  —  {user + '@' if user else ''}{host}:{port}", xalign=0)
                lbl.set_ellipsize(Pango.EllipsizeMode.END)
                lbl.get_style_context().add_class("pk-accent")
                row.pack_start(lbl, True, True, 0)
                bp = Gtk.Button(label="ping")
                bp.get_style_context().add_class("pk-tag")
                bp.connect("clicked", lambda *_, h=host: (self.entry_ping_host.set_text(h), self._switch_tab("ping"), self._toggle_ping()))
                row.pack_end(bp, False, False, 0)
                self.ssh_box.pack_start(row, False, False, 0)
        self.ssh_box.show_all()


def run_self_test() -> int:
    assert parse_port_list("22, 80, 443, 8000-8002") == [22, 80, 443, 8000, 8001, 8002]
    dns = resolve_dns("localhost")
    assert len(dns["ips"]) >= 1
    print(f"NETTOOLS SELF-TEST OK (dns={len(read_dns_servers())})")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Project_K — Boîte à Outils Réseau")
    parser.add_argument("--check", "--self-test", dest="self_test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return run_self_test()
    win = NetToolsWindow(standalone=True)
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
