#!/usr/bin/env python3
"""
Project_K — Sélecteur & Aperçu de Fenêtres Ultra-Léger (`overlay-os/switcher/pk-switch.py`).
- Fonctionne sans démon permanent (0 Mo RAM au repos) : processus éphémère déclenché à la demande.
- Lit directement le socket UNIX Hyprland (< 0.2 ms) sans boucle de forks.
- Modes :
  * `--workspace` : affiche uniquement les fenêtres ouvertes dans le bureau actuel (appui touche Super).
  * `--all`       : affiche et permet de sauter vers n'importe quelle fenêtre à travers tous les bureaux (Super+Tab).
  * `--cycle-all` : bascule instantanée pur-socket (sans GTK) vers la fenêtre précédente/suivante tous bureaux confondus.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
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


def _hypr_socket_path() -> Optional[Path]:
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "").strip()
    if not sig:
        return None
    xdg = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}").strip()
    for base in (Path(xdg) / "hypr" / sig, Path("/tmp/hypr") / sig):
        cand = base / ".socket.sock"
        if cand.exists():
            return cand
    return None


def _runtime_base_dir() -> Path:
    xdg = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    base = (Path(xdg) / "project_k") if xdg else Path(f"/tmp/project_k_{os.getuid()}")
    base.mkdir(parents=True, exist_ok=True)
    return base


def _pid_file_path() -> Path:
    return _runtime_base_dir() / "switch.pid"


def _switch_socket_path() -> Path:
    env_sock = os.environ.get("PROJECT_K_SWITCH_SOCK", "").strip()
    if env_sock:
        return Path(os.path.expanduser(env_sock)).resolve()
    return _runtime_base_dir() / "switch.sock"


def _lock_file_path() -> Path:
    return _runtime_base_dir() / "switch.lock"


def _last_release_ts_path() -> Path:
    return _runtime_base_dir() / "switch.last_release_ts"


def _record_release_ts(path: Optional[Path] = None) -> None:
    p = path or _last_release_ts_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"{time.time():.6f}", encoding="utf-8")
    except OSError:
        pass


def _recent_super_tab_release(window_sec: float = 0.45, path: Optional[Path] = None) -> bool:
    p = path or _last_release_ts_path()
    try:
        ts = float(p.read_text(encoding="utf-8").strip())
    except Exception:
        return False
    delta = time.time() - ts
    return 0.0 <= delta <= float(window_sec)


def parse_hypr_bool(raw: str) -> Optional[bool]:
    val = (raw or "").strip().lower()
    if val == "true":
        return True
    if val == "false":
        return False
    return None


def is_modifier_held(scope: str = "all", sock_path: Optional[Path] = None) -> Optional[bool]:
    """Vérifie via Hyprland Lua `repl` si Super (ou Alt) est encore maintenue."""
    sock_p = sock_path if sock_path is not None else _hypr_socket_path()
    if sock_p is None:
        return None
    if scope == "all":
        expr = 'repl return (hl.is_key_down("Super_L") or hl.is_key_down("Super_R"))'
    else:
        expr = 'repl return (hl.is_key_down("Alt_L") or hl.is_key_down("Alt_R"))'
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(0.08)
            s.connect(str(sock_p))
            s.sendall(expr.encode("utf-8"))
            rep = s.recv(256).decode("utf-8", errors="ignore")
        return parse_hypr_bool(rep)
    except OSError:
        return None


def step_index(current: int, count: int, delta: int) -> int:
    """Calcule l'index sélectionné suivant avec rebouclage circulaire."""
    if count <= 0:
        return 0
    return (int(current) + int(delta)) % int(count)


def send_switch_ipc(action: str, socket_path: Optional[Path] = None, timeout: float = 0.12) -> bool:
    """Envoie une action (next / prev / commit / super_release / close) à l'overlay sélecteur déjà ouvert."""
    spath = Path(socket_path) if socket_path is not None else _switch_socket_path()
    if not spath.exists():
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as cli:
            cli.settimeout(timeout)
            cli.connect(str(spath))
            cli.sendall((action.strip() + "\n").encode("utf-8"))
            cli.recv(256)
        return True
    except OSError:
        return False


def _is_lock_held(lock_path: Optional[Path] = None) -> bool:
    lpath = lock_path or _lock_file_path()
    if not lpath.exists():
        return False
    fd = -1
    try:
        fd = os.open(str(lpath), os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    except BlockingIOError:
        return True
    except OSError:
        return False
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass


def _wait_and_send_ipc(
    action: str,
    max_wait: float = 0.45,
    socket_path: Optional[Path] = None,
    lock_path: Optional[Path] = None,
) -> bool:
    if send_switch_ipc(action, socket_path=socket_path):
        return True
    deadline = time.monotonic() + max(0.0, float(max_wait))
    while time.monotonic() < deadline and _is_lock_held(lock_path=lock_path):
        time.sleep(0.02)
        if send_switch_ipc(action, socket_path=socket_path):
            return True
    return False


def _hypr_query(cmd: str) -> Optional[Any]:
    sock_p = _hypr_socket_path()
    if sock_p is not None:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(0.15)
                s.connect(str(sock_p))
                s.sendall(cmd.encode("utf-8"))
                chunks: List[bytes] = []
                while True:
                    part = s.recv(8192)
                    if not part:
                        break
                    chunks.append(part)
            raw = b"".join(chunks).decode("utf-8", errors="replace").strip()
            if raw.startswith("{") or raw.startswith("["):
                return json.loads(raw)
            return raw
        except Exception:
            pass
    if shutil.which("hyprctl") and cmd.startswith("j/"):
        sub = cmd[2:].split()
        try:
            p = subprocess.run(["hyprctl", *sub, "-j"], capture_output=True, text=True, timeout=0.4)
            if p.returncode == 0 and p.stdout.strip():
                return json.loads(p.stdout)
        except Exception:
            pass
    return None


def _to_hypr_lua_dispatch(cmd: str) -> Optional[str]:
    """Convertit une commande Hyprlang `dispatch ...` en expression Lua Hyprland >= 0.55."""
    raw = (cmd or "").strip()
    if raw.startswith("dispatch workspace "):
        arg = raw[len("dispatch workspace "):].strip()
        try:
            ws_expr = str(int(arg))
        except ValueError:
            ws_expr = json.dumps(arg)
        return f"dispatch hl.dsp.focus({{ workspace = {ws_expr} }})"
    if raw.startswith("dispatch movetoworkspacesilent "):
        arg = raw[len("dispatch movetoworkspacesilent "):].strip()
        win_part = ""
        if "," in arg:
            ws_raw, win_sel = [p.strip() for p in arg.split(",", 1)]
            win_part = f", window = {json.dumps(win_sel)}"
        else:
            ws_raw = arg
        try:
            ws_expr = str(int(ws_raw))
        except ValueError:
            ws_expr = json.dumps(ws_raw)
        return f"dispatch hl.dsp.window.move({{ workspace = {ws_expr}, silent = true{win_part} }})"
    if raw.startswith("dispatch movetoworkspace "):
        arg = raw[len("dispatch movetoworkspace "):].strip()
        try:
            ws_expr = str(int(arg))
        except ValueError:
            ws_expr = json.dumps(arg)
        return f"dispatch hl.dsp.window.move({{ workspace = {ws_expr} }})"
    if raw.startswith("dispatch focuswindow "):
        win_sel = raw[len("dispatch focuswindow "):].strip()
        return f"dispatch hl.dsp.focus({{ window = {json.dumps(win_sel)} }})"
    if raw.startswith("dispatch alterzorder "):
        arg = raw[len("dispatch alterzorder "):].strip()
        if "," in arg:
            mode, win_sel = [p.strip() for p in arg.split(",", 1)]
            return f"dispatch hl.dsp.window.alter_zorder({{ mode = {json.dumps(mode)}, window = {json.dumps(win_sel)} }})"
        return f"dispatch hl.dsp.window.alter_zorder({{ mode = {json.dumps(arg)} }})"
    if raw == "dispatch bringactivetotop":
        return "dispatch hl.dsp.window.bring_to_top()"
    return None


def _hypr_sock_send(sock_p: Path, payload: str) -> Tuple[bool, str]:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(0.2)
            s.connect(str(sock_p))
            s.sendall(payload.encode("utf-8"))
            rep = s.recv(4096).decode("utf-8", errors="ignore")
        low = rep.lower()
        return ("error:" not in low and "dispatch in lua" not in low), rep
    except Exception as exc:
        return False, str(exc)


def _hypr_dispatch(batch_cmds: List[str]) -> bool:
    if not batch_cmds:
        return False
    sock_p = _hypr_socket_path()
    if sock_p is not None:
        payload = "[[BATCH]]" + " ; ".join(batch_cmds) if len(batch_cmds) > 1 else batch_cmds[0]
        ok, _rep = _hypr_sock_send(sock_p, payload)
        if ok:
            return True
        any_lua_ok = False
        for c in batch_cmds:
            lua_c = _to_hypr_lua_dispatch(c)
            if lua_c:
                lok, _lrep = _hypr_sock_send(sock_p, lua_c)
                if lok:
                    any_lua_ok = True
        if any_lua_ok:
            return True
    if shutil.which("hyprctl"):
        any_cli_ok = False
        for c in batch_cmds:
            parts = c.split()
            if parts[0] == "dispatch":
                parts = parts[1:]
            p = subprocess.run(["hyprctl", "dispatch", *parts], capture_output=True, text=True, timeout=0.4)
            txt = f"{p.stdout}\n{p.stderr}".lower()
            if p.returncode == 0 and "error:" not in txt and "dispatch in lua" not in txt:
                any_cli_ok = True
                continue
            lua_c = _to_hypr_lua_dispatch(c)
            if lua_c:
                expr = lua_c[len("dispatch "):].strip()
                p2 = subprocess.run(["hyprctl", "dispatch", expr], capture_output=True, text=True, timeout=0.4)
                txt2 = f"{p2.stdout}\n{p2.stderr}".lower()
                if p2.returncode == 0 and "error:" not in txt2:
                    any_cli_ok = True
        return any_cli_ok
    return False


def collect_switch_clients(
    clients: Optional[List[Dict[str, Any]]] = None,
    active_ws_id: Optional[int] = None,
    scope: str = "workspace",
) -> Tuple[int, List[Dict[str, Any]]]:
    """Filtre et trie les fenêtres Hyprland par ordre MRU (`focusHistoryID`)."""
    if clients is None:
        raw_clients = _hypr_query("j/clients")
        clients = raw_clients if isinstance(raw_clients, list) else []
    if active_ws_id is None:
        raw_ws = _hypr_query("j/activeworkspace")
        if isinstance(raw_ws, dict):
            active_ws_id = int(raw_ws.get("id", 1))
        else:
            active_ws_id = 1

    items: List[Dict[str, Any]] = []
    for c in clients:
        if not isinstance(c, dict):
            continue
        if c.get("mapped") is False or c.get("hidden") is True:
            continue
        title = str(c.get("title") or "").strip()
        wclass = str(c.get("class") or c.get("initialClass") or "app").strip()
        if title in ("PROJECT_K // BAR", "PROJECT_K // WALLPAPER", "PROJECT_K // NOTIFY", "PROJECT_K // SWITCH", "PROJECT_K // AVATAR", "PROJECT_K // AGENT HUD") or wclass.lower() == "pk-shelld":
            continue
        ws_obj = c.get("workspace") if isinstance(c.get("workspace"), dict) else {}
        ws_id = int(ws_obj.get("id", active_ws_id) or active_ws_id)
        if ws_id < 0:
            # Exclut les workspaces spéciaux cachés sauf si demandé explicitement
            continue
        if scope == "workspace" and ws_id != active_ws_id:
            continue
        items.append(
            {
                "address": str(c.get("address") or ""),
                "title": title or wclass,
                "class": wclass,
                "ws_id": ws_id,
                "ws_name": str(ws_obj.get("name") or ws_id),
                "floating": bool(c.get("floating", False)),
                "focus_hist": int(c.get("focusHistoryID", 999) if c.get("focusHistoryID") is not None else 999),
            }
        )

    items.sort(key=lambda x: (x["focus_hist"], x["ws_id"], x["title"].lower()))
    return active_ws_id, items


def focus_window_entry(entry: Dict[str, Any], active_ws_id: Optional[int] = None) -> bool:
    addr = str(entry.get("address") or "").strip()
    if not addr:
        return False
    ws_id = int(entry.get("ws_id") or 0)
    ws_name = str(entry.get("ws_name") or "")
    cmds: List[str] = []
    if ws_id < 0 or ws_name == "special:minimized":
        target_ws = active_ws_id if (active_ws_id and active_ws_id > 0) else 1
        cmds.append(f"dispatch movetoworkspacesilent {target_ws},address:{addr}")
    elif ws_id > 0 and (active_ws_id is None or ws_id != active_ws_id):
        cmds.append(f"dispatch workspace {ws_id}")
    cmds.append(f"dispatch focuswindow address:{addr}")
    cmds.append(f"dispatch alterzorder top,address:{addr}")
    cmds.append("dispatch bringactivetotop")
    return _hypr_dispatch(cmds)


def cycle_scoped_window(scope: str = "all", reverse: bool = False) -> bool:
    """Bascule directe pur-socket (zéro GUI) vers l'autre fenêtre du bureau ou globale."""
    active_ws_id, items = collect_switch_clients(scope=scope)
    if len(items) <= 1:
        if items:
            return focus_window_entry(items[0], active_ws_id=active_ws_id)
        return False
    target = items[-1] if reverse else items[1]
    return focus_window_entry(target, active_ws_id=active_ws_id)


def cycle_global_window(reverse: bool = False) -> bool:
    return cycle_scoped_window(scope="all", reverse=reverse)


def _toggle_existing_instance() -> bool:
    if send_switch_ipc("close"):
        return True
    pfile = _pid_file_path()
    if not pfile.is_file():
        return False
    try:
        old_pid = int(pfile.read_text(encoding="utf-8").strip())
    except Exception:
        pfile.unlink(missing_ok=True)
        return False
    if old_pid <= 0 or old_pid == os.getpid():
        return False
    try:
        os.kill(old_pid, signal.SIGTERM)
        pfile.unlink(missing_ok=True)
        return True
    except OSError:
        pfile.unlink(missing_ok=True)
        return False


def _app_glyph_and_label(wclass: str, title: str) -> Tuple[str, str]:
    low = f"{wclass} {title}".lower()
    mapping = (
        (("kitty", "term", "alacritty", "wezterm", "zsh", "bash"), ">_"),
        (("zen", "firefox", "chrom", "brave", "browser"), "◎"),
        (("vault", "keepass"), "◈"),
        (("perf", "htop", "btop"), "~"),
        (("agent", "gemini", "ollama"), "⚡"),
        (("store", "app finder"), "#"),
        (("notes", "kanban"), "≡"),
        (("settings", "param"), "::"),
        (("media", "spotify", "mpv"), "♪"),
        (("archive",), "[]"),
        (("project_k", "gestionnaire", "files"), "//"),
    )
    for kws, glyph in mapping:
        if any(k in low for k in kws):
            return glyph, (wclass or title)[:16]
    clean = (wclass or title or "APP").strip()
    return clean[:2].upper(), clean[:16]


def launch_switcher_ui(
    scope: str = "workspace",
    reverse: bool = False,
    te: Optional[Any] = None,
    release_confirm: bool = False,
) -> int:
    lpath = _lock_file_path()
    lpath.parent.mkdir(parents=True, exist_ok=True)
    lock_fd = -1
    try:
        lock_fd = os.open(str(lpath), os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        if lock_fd >= 0:
            try:
                os.close(lock_fd)
            except OSError:
                pass
        if release_confirm:
            _wait_and_send_ipc("prev" if reverse else "next", max_wait=0.45)
        return 0
    except OSError:
        if lock_fd >= 0:
            try:
                os.close(lock_fd)
            except OSError:
                pass
        lock_fd = -1

    try:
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
        from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402
        from app.theme_engine import ThemeEngine, _hex_to_rgb  # noqa: E402

        try:
            gi.require_version("GtkLayerShell", "0.1")
            from gi.repository import GtkLayerShell  # type: ignore
        except (ValueError, ImportError):
            GtkLayerShell = None

        active_ws, all_items = collect_switch_clients(scope=scope)
        if not all_items:
            return 0

        init_idx = (len(all_items) - 1) if reverse else min(1, len(all_items) - 1)
        if release_confirm:
            held_now = is_modifier_held(scope)
            if held_now is False:
                _record_release_ts()
                focus_window_entry(all_items[init_idx], active_ws_id=active_ws)
                return 0

        pfile = _pid_file_path()
        spath = _switch_socket_path()
        pfile.write_text(str(os.getpid()), encoding="utf-8")

        te = te or ThemeEngine(dry_run=True)
        theme = te.get_active_theme()
        c = theme["colors"]
        g = theme.get("geometry", {})
        pr, pg, pb = c.get("panel_rgb", [14, 14, 18])
        br, bg_c, bb = c.get("bg_rgb", [8, 8, 10])
        ar, ag, ab = _hex_to_rgb(c.get("accent", "#ffffff"), (255, 255, 255))
        fg = c.get("fg", "#f4f4f5")
        muted = c.get("fg_muted", "#a1a1aa")
        accent = c.get("accent", "#ffffff")
        rad = max(2, int(g.get("border_radius", 2)) + 2)
        dock_op = max(0.32, min(0.72, te.get_opacity() * 0.82))
        tile_bg_op = max(0.26, min(0.56, dock_op * 0.82))
        prev_bg_op = max(0.32, min(0.66, dock_op * 0.90))

        win = Gtk.Window(title="PROJECT_K // SWITCH")
        win.set_decorated(False)
        win.set_resizable(False)
        win.set_position(Gtk.WindowPosition.CENTER)
        win.set_keep_above(True)
        win.set_skip_taskbar_hint(True)
        win.set_skip_pager_hint(True)
        win.set_app_paintable(True)

        def _clear_bg(_w: Gtk.Widget, cr: cairo.Context) -> bool:
            cr.set_operator(cairo.OPERATOR_SOURCE)
            cr.set_source_rgba(0.0, 0.0, 0.0, 0.0)
            cr.paint()
            return False

        win.connect("draw", _clear_bg)

        if GtkLayerShell is not None:
            GtkLayerShell.init_for_window(win)
            GtkLayerShell.set_layer(win, GtkLayerShell.Layer.OVERLAY)
            GtkLayerShell.set_namespace(win, "pk-switch")
            GtkLayerShell.set_keyboard_mode(win, GtkLayerShell.KeyboardMode.EXCLUSIVE)

        screen = win.get_screen()
        if screen is not None:
            vis = screen.get_rgba_visual()
            if vis is not None and screen.is_composited():
                win.set_visual(vis)
            prov = Gtk.CssProvider()
            css = f"""
            window.pk-sw-win, window.pk-sw-win decoration {{
                background-color: transparent;
                border: none;
                margin: 0px;
                box-shadow: none;
            }}
            .pk-sw-dock {{
                background-color: rgba({br}, {bg_c}, {bb}, {dock_op:.2f});
                border: 1px solid rgba({ar}, {ag}, {ab}, 0.56);
                border-radius: 12px;
                padding: 12px 16px;
                color: {fg};
                font-family: "JetBrains Mono", "Fira Code", monospace;
            }}
            .pk-sw-hdr {{
                font-size: 11px;
                font-weight: bold;
                letter-spacing: 0.9px;
                color: {accent};
            }}
            .pk-sw-sub {{
                font-size: 10px;
                color: {muted};
            }}
            .pk-sw-focus-title {{
                font-size: 12px;
                font-weight: 600;
                color: {fg};
                padding-top: 2px;
            }}
            button.pk-sw-tile {{
                background-image: none;
                background-color: rgba({pr}, {pg}, {pb}, {tile_bg_op:.2f});
                color: {fg};
                border: 1px solid rgba({ar}, {ag}, {ab}, 0.16);
                border-radius: {max(2, rad - 1)}px;
                padding: 8px;
                box-shadow: none;
            }}
            button.pk-sw-tile:hover {{
                background-color: rgba({ar}, {ag}, {ab}, 0.10);
                border-color: rgba({ar}, {ag}, {ab}, 0.55);
            }}
            button.pk-sw-tile-sel, button.pk-sw-tile-sel:hover {{
                background-color: rgba({ar}, {ag}, {ab}, 0.18);
                border: 1px solid {accent};
                box-shadow: inset 0 0 0 1px {accent};
                color: {fg};
            }}
            """
            prov.load_from_data(css.encode("utf-8"))
            Gtk.StyleContext.add_provider_for_screen(screen, prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 5)

        win.get_style_context().add_class("pk-sw-win")

        dock = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        dock.get_style_context().add_class("pk-sw-dock")
        win.add(dock)

        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        scope_txt = f"BUREAU {active_ws}" if scope == "workspace" else "TOUS LES BUREAUX"
        lbl_hdr = Gtk.Label(label=f"◈ {scope_txt} ({len(all_items)})", xalign=0)
        lbl_hdr.get_style_context().add_class("pk-sw-hdr")
        hdr.pack_start(lbl_hdr, True, True, 0)

        hint_txt = "Super+Tab · Relâcher" if release_confirm else "Tab : choisir · Entrée : ouvrir"
        lbl_hint = Gtk.Label(label=hint_txt, xalign=1)
        lbl_hint.get_style_context().add_class("pk-sw-sub")
        hdr.pack_end(lbl_hint, False, False, 0)
        dock.pack_start(hdr, False, False, 0)

        grid = Gtk.FlowBox()
        grid.set_homogeneous(True)
        grid.set_row_spacing(10)
        grid.set_column_spacing(10)
        grid.set_min_children_per_line(min(len(all_items), 6))
        grid.set_max_children_per_line(6)
        grid.set_selection_mode(Gtk.SelectionMode.NONE)
        dock.pack_start(grid, False, False, 0)

        lbl_selected = Gtk.Label(label="", xalign=0.5)
        lbl_selected.set_ellipsize(Pango.EllipsizeMode.END)
        lbl_selected.set_max_width_chars(38)
        lbl_selected.get_style_context().add_class("pk-sw-focus-title")
        dock.pack_start(lbl_selected, False, False, 0)

        state: Dict[str, Any] = {
            "idx": init_idx,
            "buttons": [],
            "previews": [],
            "done": False,
            "chosen_item": None,
            "srv": None,
            "srv_watch": 0,
            "poll_id": 0,
        }

        def _close_overlay(chosen: Optional[Dict[str, Any]] = None) -> None:
            if state["done"]:
                return
            state["done"] = True
            state["chosen_item"] = chosen
            if release_confirm:
                _record_release_ts()
            if state["poll_id"]:
                try:
                    GLib.source_remove(state["poll_id"])
                except Exception:
                    pass
                state["poll_id"] = 0
            win.hide()
            win.destroy()

        def _activate_entry(item: Dict[str, Any]) -> None:
            _close_overlay(chosen=item)

        def _make_tile_preview(item: Dict[str, Any], card_idx: int) -> Gtk.DrawingArea:
            da = Gtk.DrawingArea()
            da.set_size_request(142, 66)
            glyph, short_cls = _app_glyph_and_label(str(item["class"]), str(item["title"]))
            ws_tag = f"WS {item['ws_id']}"
            is_active = item.get("focus_hist") == 0

            def _on_draw(widget: Gtk.Widget, cr: cairo.Context) -> bool:
                w = float(widget.get_allocated_width())
                h = float(widget.get_allocated_height())
                sel_card = card_idx == state["idx"]

                # Mini fenêtre stylisée wireframe translucide
                cr.set_source_rgba(br / 255.0, bg_c / 255.0, bb / 255.0, prev_bg_op)
                cr.rectangle(0.0, 0.0, w, h)
                cr.fill()

                # Mini barre de titre
                cr.set_source_rgba(ar / 255.0, ag / 255.0, ab / 255.0, 0.22 if sel_card else 0.09)
                cr.rectangle(0.0, 0.0, w, 16.0)
                cr.fill()

                cr.set_source_rgba(ar / 255.0, ag / 255.0, ab / 255.0, 0.80 if sel_card else 0.28)
                cr.set_line_width(1.0)
                cr.rectangle(0.5, 0.5, w - 1.0, h - 1.0)
                cr.stroke()

                # Pastille active ou index
                cr.select_font_face("JetBrains Mono", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
                cr.set_font_size(9.0)
                cr.set_source_rgba(ar / 255.0, ag / 255.0, ab / 255.0, 0.95 if (sel_card or is_active) else 0.55)
                cr.move_to(6.0, 11.5)
                cr.show_text(f"[{card_idx + 1}]" if card_idx < 9 else "◈")

                ext_ws = cr.text_extents(ws_tag)
                cr.move_to(w - ext_ws.width - 6.0, 11.5)
                cr.show_text(ws_tag)

                # Glyphe central de l'application
                cr.set_font_size(22.0)
                ext_g = cr.text_extents(glyph)
                cr.set_source_rgba(ar / 255.0, ag / 255.0, ab / 255.0, 0.98 if sel_card else 0.78)
                cr.move_to((w - ext_g.width) / 2.0 - ext_g.x_bearing, 16.0 + (h - 20.0 + ext_g.height) / 2.0 - 2.0)
                cr.show_text(glyph)

                if is_active:
                    cr.arc(w - 9.0, h - 9.0, 3.0, 0.0, 6.28318)
                    cr.fill()
                return False

            da.connect("draw", _on_draw)
            return da

        def _sync_selection() -> None:
            idx = max(0, min(state["idx"], len(all_items) - 1))
            state["idx"] = idx
            for i, btn in enumerate(state["buttons"]):
                bctx = btn.get_style_context()
                if i == idx:
                    bctx.add_class("pk-sw-tile-sel")
                else:
                    bctx.remove_class("pk-sw-tile-sel")
            for da in state["previews"]:
                da.queue_draw()
            cur = all_items[idx]
            lbl_selected.set_text(f"{cur['title']}   ·   {cur['class']}   [Bureau {cur['ws_id']}]")

        for i, it in enumerate(all_items):
            btn = Gtk.Button()
            btn.set_size_request(158, 114)
            btn.set_can_focus(False)
            btn.get_style_context().add_class("pk-sw-tile")

            vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
            preview = _make_tile_preview(it, i)
            vbox.pack_start(preview, False, False, 0)

            t_lbl = Gtk.Label(label=it["title"], xalign=0.5)
            t_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            t_lbl.set_max_width_chars(18)
            vbox.pack_start(t_lbl, False, False, 0)

            _, short_cls = _app_glyph_and_label(str(it["class"]), str(it["title"]))
            c_lbl = Gtk.Label(label=short_cls, xalign=0.5)
            c_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            c_lbl.set_max_width_chars(18)
            c_lbl.get_style_context().add_class("pk-sw-sub")
            vbox.pack_start(c_lbl, False, False, 0)

            btn.add(vbox)
            btn.connect("clicked", lambda *_, target=it: _activate_entry(target))
            grid.add(btn)
            state["buttons"].append(btn)
            state["previews"].append(preview)

        def _step(delta: int) -> None:
            state["idx"] = step_index(state["idx"], len(all_items), delta)
            _sync_selection()

        def _on_key_press(_w: Gtk.Widget, ev: Gdk.EventKey) -> bool:
            k = Gdk.keyval_name(ev.keyval) or ""
            n = len(all_items)
            if k == "Escape":
                _close_overlay(chosen=None)
                return True
            if k in ("Tab", "ISO_Left_Tab", "Right", "Left", "Down", "Up"):
                rev = k in ("ISO_Left_Tab", "Left", "Up") or bool(ev.state & Gdk.ModifierType.SHIFT_MASK)
                cols = min(n, 6)
                step = (-cols if k == "Up" else (cols if k == "Down" else (-1 if rev else 1)))
                _step(step)
                return True
            if k in ("Return", "KP_Enter", "space"):
                _activate_entry(all_items[state["idx"]])
                return True
            if k in ("1", "2", "3", "4", "5", "6", "7", "8", "9"):
                idx = int(k) - 1
                if 0 <= idx < n:
                    _activate_entry(all_items[idx])
                    return True
            return False

        def _on_key_release(_w: Gtk.Widget, ev: Gdk.EventKey) -> bool:
            if not release_confirm:
                return False
            k = Gdk.keyval_name(ev.keyval) or ""
            if scope == "all" and k in ("Super_L", "Super_R"):
                _activate_entry(all_items[state["idx"]])
                return True
            if scope == "workspace" and k in ("Alt_L", "Alt_R"):
                _activate_entry(all_items[state["idx"]])
                return True
            return False

        def _start_ipc_server() -> None:
            spath.parent.mkdir(parents=True, exist_ok=True)
            spath.unlink(missing_ok=True)
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(str(spath))
            os.chmod(spath, 0o600)
            srv.listen(8)
            srv.setblocking(False)
            state["srv"] = srv

            def _on_accept(_fd: int, _cond: Any) -> bool:
                try:
                    conn, _ = srv.accept()
                except BlockingIOError:
                    return True
                except OSError:
                    return False
                try:
                    conn.settimeout(0.1)
                    cmd = conn.recv(128).decode("utf-8", errors="ignore").strip().lower()
                    conn.sendall(b"OK\n")
                    if cmd == "next":
                        _step(1)
                    elif cmd == "prev":
                        _step(-1)
                    elif cmd == "commit":
                        _activate_entry(all_items[state["idx"]])
                    elif cmd == "super_release":
                        if release_confirm:
                            _activate_entry(all_items[state["idx"]])
                        else:
                            _close_overlay(chosen=None)
                    elif cmd == "close":
                        _close_overlay(chosen=None)
                except OSError:
                    pass
                finally:
                    try:
                        conn.close()
                    except OSError:
                        pass
                return True

            state["srv_watch"] = GLib.io_add_watch(srv.fileno(), GLib.IO_IN, _on_accept)

        def _poll_modifier() -> bool:
            if state["done"]:
                return False
            if is_modifier_held(scope) is False:
                _activate_entry(all_items[state["idx"]])
                return False
            return True

        win.connect("key-press-event", _on_key_press)
        win.connect("key-release-event", _on_key_release)
        if GtkLayerShell is None:
            win.connect("focus-out-event", lambda *_: (_close_overlay(chosen=None), False)[1])

        def _on_destroy(*_a: Any) -> None:
            if state["poll_id"]:
                try:
                    GLib.source_remove(state["poll_id"])
                except Exception:
                    pass
                state["poll_id"] = 0
            if state["srv_watch"]:
                try:
                    GLib.source_remove(state["srv_watch"])
                except Exception:
                    pass
                state["srv_watch"] = 0
            if state["srv"] is not None:
                try:
                    state["srv"].close()
                except OSError:
                    pass
                state["srv"] = None
            spath.unlink(missing_ok=True)
            pfile.unlink(missing_ok=True)
            if Gtk.main_level() > 0:
                Gtk.main_quit()

        win.connect("destroy", _on_destroy)
        _start_ipc_server()
        _sync_selection()
        win.show_all()
        if release_confirm:
            state["poll_id"] = GLib.timeout_add(25, _poll_modifier)
        Gtk.main()

        try:
            disp = Gdk.Display.get_default()
            if disp is not None:
                disp.flush()
                disp.sync()
        except Exception:
            pass
        if state["chosen_item"] is not None:
            focus_window_entry(state["chosen_item"], active_ws_id=active_ws)
        return 0
    finally:
        if lock_fd >= 0:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                os.close(lock_fd)
            except OSError:
                pass


def is_session_locked() -> bool:
    """Retourne True si l'écran est verrouillé (`screen.lock`, `hyprlock`, `swaylock`, `pk-lock.py`)."""
    env_lock = os.environ.get("PROJECT_K_LOCK_FILE", "").strip()
    lf = Path(os.path.expanduser(env_lock)) if env_lock else (_runtime_base_dir() / "screen.lock")
    if lf.is_file():
        try:
            pid = int(lf.read_text(encoding="utf-8").strip().splitlines()[0])
            if pid > 0:
                os.kill(pid, 0)
                return True
        except (ValueError, IndexError, OSError):
            try:
                lf.unlink(missing_ok=True)
            except OSError:
                pass
    if os.environ.get("PROJECT_K_DRY_RUN") == "1":
        return False
    if shutil.which("pgrep"):
        for cmd in (["pgrep", "-x", "hyprlock"], ["pgrep", "-x", "swaylock"], ["pgrep", "-f", "[p]k-lock\\.py"]):
            try:
                if subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=0.3).returncode == 0:
                    return True
            except Exception:
                continue
    return False


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Project_K — Aperçu & Bascule de Fenêtres Léger")
    parser.add_argument("--workspace", action="store_true", help="Fenêtres ouvertes du bureau actuel (touche Super)")
    parser.add_argument("--all", action="store_true", help="Fenêtres ouvertes tous bureaux confondus (Super+Tab)")
    parser.add_argument("--cycle-all", action="store_true", help="Bascule directe pur-socket à travers tous les bureaux")
    parser.add_argument("--cycle-workspace", action="store_true", help="Bascule directe pur-socket sur le bureau actuel")
    parser.add_argument("--step", action="store_true", help="Déplace dynamiquement la sélection si l'overlay est déjà ouvert")
    parser.add_argument("--commit", action="store_true", help="Valide et focalise la fenêtre sélectionnée")
    parser.add_argument("--super-release", action="store_true", help="Valide Super+Tab au relâchement de Super ou bascule l'aperçu bureau")
    parser.add_argument("--release-confirm", action="store_true", help="Valide la fenêtre choisie au relâchement de Super/Alt")
    parser.add_argument("--reverse", action="store_true", help="Direction inverse (Shift+Tab)")
    parser.add_argument("--toggle", action="store_true", help="Ferme l'overlay s'il est déjà ouvert")
    parser.add_argument("--self-test", "--check", dest="self_test", action="store_true")
    args = parser.parse_args(argv)

    if args.self_test:
        sample = [
            {"address": "0x1", "title": "Terminal", "class": "kitty", "workspace": {"id": 1, "name": "1"}, "focusHistoryID": 0, "mapped": True},
            {"address": "0x2", "title": "Zen Browser", "class": "zen", "workspace": {"id": 2, "name": "2"}, "focusHistoryID": 1, "mapped": True},
            {"address": "0x3", "title": "Notes", "class": "pk_notes.py", "workspace": {"id": 1, "name": "1"}, "focusHistoryID": 2, "mapped": True},
            {"address": "0x4", "title": "PROJECT_K // BAR", "class": "bar", "workspace": {"id": 1, "name": "1"}, "focusHistoryID": 3, "mapped": True},
        ]
        ws, ws_items = collect_switch_clients(sample, active_ws_id=1, scope="workspace")
        assert ws == 1 and [x["title"] for x in ws_items] == ["Terminal", "Notes"], ws_items
        _, all_items = collect_switch_clients(sample, active_ws_id=1, scope="all")
        assert [x["title"] for x in all_items] == ["Terminal", "Zen Browser", "Notes"], all_items
        assert step_index(1, 3, 1) == 2 and step_index(0, 3, -1) == 2
        assert parse_hypr_bool("true") is True and parse_hypr_bool("false") is False and parse_hypr_bool("error: 3") is None
        print("PK-SWITCH SELF-TEST OK")
        return 0

    if is_session_locked():
        return 0

    if args.cycle_all:
        return 0 if cycle_scoped_window(scope="all", reverse=args.reverse) else 1

    if args.cycle_workspace:
        return 0 if cycle_scoped_window(scope="workspace", reverse=args.reverse) else 1

    if args.commit:
        return 0 if _wait_and_send_ipc("commit", max_wait=0.25) else 0

    if args.super_release:
        if _wait_and_send_ipc("super_release", max_wait=0.25):
            return 0
        if _recent_super_tab_release(0.45):
            return 0
        return launch_switcher_ui(scope="workspace", reverse=False, release_confirm=False)

    if args.step and _wait_and_send_ipc("prev" if args.reverse else "next", max_wait=0.45):
        return 0

    if args.toggle and _toggle_existing_instance():
        return 0

    scope = "all" if args.all else "workspace"
    return launch_switcher_ui(scope=scope, reverse=args.reverse, release_confirm=args.release_confirm)


if __name__ == "__main__":
    raise SystemExit(main())
