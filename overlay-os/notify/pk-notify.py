#!/usr/bin/env python3
"""
Project_K — Bandeau de Notifications Dédié, Démon D-Bus & Centre d'Historique (`overlay-os/notify/pk-notify.py`).
- Interface GTK3 / Cairo sans bordure système, parfaitement synchronisée aux 5 thèmes Project_K (`ThemeEngine`).
- Remplace `mako` dans l'overlay Hyprland (avec GtkLayerShell sur Wayland et positionnement natif en repli).
- Expose :
  1. Un serveur UNIX socket propriétaire uniquement (`0600` + `SO_PEERCRED`) pour `pkctl notify`, `pk-bar.py` et les scripts.
  2. Le service D-Bus `org.freedesktop.Notifications` (`/org/freedesktop/Notifications`) via `Gio.DBusConnection`.
  3. Un bandeau flottant empilable (`PROJECT_K // NOTIFY`) avec barre de compte à rebours Cairo et pause au survol.
  4. Un centre de notifications (`PROJECT_K // NOTIFY CENTER`) avec historique persistant et mode Ne Pas Déranger (NPD).
"""

from __future__ import annotations

import argparse
import copy
import json
import os
from pathlib import Path
import select
import socket
import struct
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from ctypes import CDLL

# Précharger libgtk-layer-shell avant libwayland-client sur Wayland/Hyprland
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
gi.require_version("Gio", "2.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if not (PROJECT_ROOT / "app").is_dir():
    for cand in (Path.home() / "Project_k", Path.home() / "Home" / "PProjets" / "Project_k"):
        if (cand / "app").is_dir():
            PROJECT_ROOT = cand
            break
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.theme_engine import ThemeEngine, _hex_to_rgb  # noqa: E402

try:
    gi.require_version("GtkLayerShell", "0.1")
    from gi.repository import GtkLayerShell  # type: ignore
except (ValueError, ImportError):
    GtkLayerShell = None

URGENCY_DEFAULTS: Dict[str, int] = {
    "low": 3000,
    "normal": 4500,
    "critical": 0,
}

_FREEDESKTOP_INTROSPECTION_XML = """
<node>
  <interface name="org.freedesktop.Notifications">
    <method name="GetCapabilities">
      <arg type="as" name="capabilities" direction="out"/>
    </method>
    <method name="Notify">
      <arg type="s" name="app_name" direction="in"/>
      <arg type="u" name="replaces_id" direction="in"/>
      <arg type="s" name="app_icon" direction="in"/>
      <arg type="s" name="summary" direction="in"/>
      <arg type="s" name="body" direction="in"/>
      <arg type="as" name="actions" direction="in"/>
      <arg type="a{sv}" name="hints" direction="in"/>
      <arg type="i" name="expire_timeout" direction="in"/>
      <arg type="u" name="id" direction="out"/>
    </method>
    <method name="CloseNotification">
      <arg type="u" name="id" direction="in"/>
    </method>
    <method name="GetServerInformation">
      <arg type="s" name="name" direction="out"/>
      <arg type="s" name="vendor" direction="out"/>
      <arg type="s" name="version" direction="out"/>
      <arg type="s" name="spec_version" direction="out"/>
    </method>
    <signal name="NotificationClosed">
      <arg type="u" name="id"/>
      <arg type="u" name="reason"/>
    </signal>
    <signal name="ActionInvoked">
      <arg type="u" name="id"/>
      <arg type="s" name="action_key"/>
    </signal>
  </interface>
</node>
"""


def default_notify_socket_path() -> Path:
    env_override = os.environ.get("PROJECT_K_NOTIFY_SOCK", "").strip()
    if env_override:
        return Path(os.path.expanduser(env_override)).resolve()
    xdg = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if xdg:
        return Path(xdg) / "project_k" / "notify.sock"
    run_user = Path(f"/run/user/{os.getuid()}")
    if run_user.is_dir():
        return run_user / "project_k" / "notify.sock"
    return Path(f"/tmp/project_k_{os.getuid()}") / "notify.sock"


def default_notify_state_path() -> Path:
    env_override = os.environ.get("PROJECT_K_NOTIFY_STATE", "").strip()
    if env_override:
        return Path(os.path.expanduser(env_override)).resolve()
    return Path.home() / ".cache" / "project_k" / "notifications.json"


def normalize_urgency(raw: Any) -> str:
    if isinstance(raw, bool):
        return "normal"
    if isinstance(raw, int):
        if raw <= 0:
            return "low"
        if raw >= 2:
            return "critical"
        return "normal"
    txt = str(raw or "normal").strip().lower()
    if txt in ("0", "low", "bas", "basse", "discret"):
        return "low"
    if txt in ("2", "critical", "urgent", "critique", "high"):
        return "critical"
    return "normal"


class NotificationStore:
    """Stockage thread-safe et persistant des notifications actives et de l'historique."""

    def __init__(
        self,
        max_visible: int = 4,
        max_history: int = 60,
        state_path: Optional[Path] = None,
        persist: bool = True,
    ) -> None:
        self.max_visible = max(1, int(max_visible))
        self.max_history = max(1, int(max_history))
        self.persist = bool(persist)
        self.state_path: Optional[Path] = (
            (Path(state_path) if state_path is not None else default_notify_state_path())
            if self.persist
            else None
        )
        self._lock = threading.Lock()
        self._next_id: int = 0
        self._dnd: bool = False
        self._active: List[Dict[str, Any]] = []
        self._history: List[Dict[str, Any]] = []
        if self.persist:
            self._load()

    @property
    def dnd(self) -> bool:
        with self._lock:
            return self._dnd

    def _load(self) -> None:
        if not self.state_path or not self.state_path.is_file():
            return
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(raw, dict):
            return
        self._dnd = bool(raw.get("dnd", False))
        self._next_id = max(0, int(raw.get("next_id", 0) or 0))
        hist = raw.get("history")
        if isinstance(hist, list):
            cleaned: List[Dict[str, Any]] = []
            max_seen_id = self._next_id
            for entry in hist[: self.max_history]:
                if not isinstance(entry, dict):
                    continue
                nid = int(entry.get("id") or 0)
                if nid <= 0:
                    max_seen_id += 1
                    nid = max_seen_id
                else:
                    max_seen_id = max(max_seen_id, nid)
                cleaned.append(
                    {
                        "id": nid,
                        "app_name": str(entry.get("app_name") or "Project_K"),
                        "summary": str(entry.get("summary") or ""),
                        "body": str(entry.get("body") or ""),
                        "urgency": normalize_urgency(entry.get("urgency")),
                        "timeout_ms": int(entry.get("timeout_ms") if entry.get("timeout_ms") is not None else 4500),
                        "timestamp": float(entry.get("timestamp") or time.time()),
                        "read": bool(entry.get("read", False)),
                        "actions": list(entry.get("actions") or []),
                    }
                )
            self._next_id = max(self._next_id, max_seen_id)
            self._history = cleaned

    def _save_locked(self) -> None:
        if not self.persist or not self.state_path:
            return
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "next_id": self._next_id,
                "dnd": self._dnd,
                "history": self._history[: self.max_history],
            }
            tmp_path: Optional[Path] = None
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.state_path.parent,
                prefix=".tmp_notify_",
                suffix=".json",
                delete=False,
            ) as fh:
                tmp_path = Path(fh.name)
                json.dump(payload, fh, ensure_ascii=False, indent=2)
                fh.flush()
            try:
                tmp_path.chmod(0o600)
            except OSError:
                pass
            os.replace(tmp_path, self.state_path)
        except OSError:
            pass

    def push(
        self,
        summary: str,
        body: str = "",
        app_name: str = "Project_K",
        urgency: Any = "normal",
        timeout_ms: int = -1,
        replaces_id: int = 0,
        actions: Optional[List[str]] = None,
        transient: bool = False,
    ) -> Tuple[Dict[str, Any], bool]:
        urg = normalize_urgency(urgency)
        t_ms = int(timeout_ms)
        if t_ms < 0:
            t_ms = URGENCY_DEFAULTS[urg]
        clean_summary = str(summary or "").strip() or "Notification"
        clean_body = str(body or "").strip()
        clean_app = str(app_name or "").strip() or "Project_K"
        now = time.time()

        with self._lock:
            rep_id = int(replaces_id or 0)
            is_transient = bool(transient) or (rep_id >= 9000)
            if rep_id > 0:
                nid = rep_id
            else:
                self._next_id += 1
                nid = self._next_id

            record = {
                "id": nid,
                "app_name": clean_app,
                "summary": clean_summary,
                "body": clean_body,
                "urgency": urg,
                "timeout_ms": t_ms,
                "timestamp": now,
                "read": False,
                "actions": list(actions or []),
            }
            if not is_transient:
                self._history = [x for x in self._history if x["id"] != nid]
            self._active = [x for x in self._active if x["id"] != nid]

            if not is_transient:
                self._history.insert(0, copy.deepcopy(record))
                if len(self._history) > self.max_history:
                    self._history = self._history[: self.max_history]

            show_banner = (not self._dnd) or (urg == "critical")
            if show_banner:
                self._active.insert(0, copy.deepcopy(record))
                if len(self._active) > self.max_visible:
                    self._active = self._active[: self.max_visible]

            if not is_transient:
                self._save_locked()
            return copy.deepcopy(record), show_banner

    def dismiss(self, nid: int) -> bool:
        target = int(nid)
        with self._lock:
            before = len(self._active)
            self._active = [x for x in self._active if x["id"] != target]
            changed = len(self._active) != before
            for item in self._history:
                if item["id"] == target:
                    if not item.get("read"):
                        item["read"] = True
                        changed = True
            if changed:
                self._save_locked()
            return len(self._active) != before

    def dismiss_all(self) -> int:
        with self._lock:
            cnt = len(self._active)
            active_ids = {x["id"] for x in self._active}
            self._active = []
            for item in self._history:
                if item["id"] in active_ids:
                    item["read"] = True
            self._save_locked()
            return cnt

    def remove_from_history(self, nid: int) -> bool:
        target = int(nid)
        with self._lock:
            b_hist = len(self._history)
            self._active = [x for x in self._active if x["id"] != target]
            self._history = [x for x in self._history if x["id"] != target]
            changed = len(self._history) != b_hist
            if changed:
                self._save_locked()
            return changed

    def clear_history(self) -> None:
        with self._lock:
            self._active = []
            self._history = []
            self._save_locked()

    def mark_all_read(self) -> None:
        with self._lock:
            changed = False
            for item in self._history:
                if not item.get("read"):
                    item["read"] = True
                    changed = True
            if changed:
                self._save_locked()

    def set_dnd(self, enabled: bool) -> bool:
        with self._lock:
            self._dnd = bool(enabled)
            if self._dnd:
                # Garde uniquement les alertes critiques à l'écran quand NPD est activé
                self._active = [x for x in self._active if x.get("urgency") == "critical"]
            self._save_locked()
            return self._dnd

    def toggle_dnd(self) -> bool:
        with self._lock:
            new_val = not self._dnd
        return self.set_dnd(new_val)

    def active_items(self) -> List[Dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._active)

    def history_items(self) -> List[Dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._history)

    def status(self) -> Dict[str, Any]:
        with self._lock:
            unread = sum(1 for x in self._history if not x.get("read"))
            return {
                "ok": True,
                "dnd": self._dnd,
                "active_count": len(self._active),
                "unread_count": unread,
                "history_count": len(self._history),
            }

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            unread = sum(1 for x in self._history if not x.get("read"))
            return {
                "ok": True,
                "dnd": self._dnd,
                "active_count": len(self._active),
                "unread_count": unread,
                "history_count": len(self._history),
                "active": copy.deepcopy(self._active),
                "history": copy.deepcopy(self._history),
            }


def handle_notify_rpc(
    req: Dict[str, Any],
    store: NotificationStore,
    on_event: Optional[Callable[[str, Any, Any], None]] = None,
) -> Dict[str, Any]:
    action = str(req.get("action") or "status").strip().lower()

    if action in ("status", "ping"):
        return store.status()

    if action == "notify":
        raw_to = req.get("timeout_ms") if req.get("timeout_ms") is not None else req.get("timeout")
        record, show_banner = store.push(
            summary=str(req.get("summary") or "Notification"),
            body=str(req.get("body") or ""),
            app_name=str(req.get("app_name") or req.get("app") or "Project_K"),
            urgency=req.get("urgency", "normal"),
            timeout_ms=int(raw_to if raw_to is not None else -1),
            replaces_id=int(req.get("replaces_id") or 0),
            actions=list(req.get("actions") or []),
            transient=bool(req.get("transient", False)),
        )
        if on_event is not None:
            on_event("notify", record, show_banner)
        return {"ok": True, "id": record["id"], "shown": show_banner, "dnd": store.dnd}

    if action == "history":
        return store.snapshot()

    if action == "dismiss":
        try:
            nid = int(req.get("id") or 0)
        except (TypeError, ValueError):
            return {"ok": False, "error": "id invalide"}
        closed = store.dismiss(nid)
        if on_event is not None:
            on_event("dismiss", nid, None)
        return {"ok": True, "closed": closed}

    if action == "dismiss_all":
        cnt = store.dismiss_all()
        if on_event is not None:
            on_event("refresh", None, None)
        return {"ok": True, "dismissed": cnt}

    if action == "clear_history":
        store.clear_history()
        if on_event is not None:
            on_event("refresh", None, None)
        return {"ok": True}

    if action == "remove_history":
        try:
            nid = int(req.get("id") or 0)
        except (TypeError, ValueError):
            return {"ok": False, "error": "id invalide"}
        removed = store.remove_from_history(nid)
        if on_event is not None:
            on_event("refresh", nid, None)
        return {"ok": True, "removed": removed}

    if action == "mark_all_read":
        store.mark_all_read()
        if on_event is not None:
            on_event("refresh", None, None)
        return {"ok": True}

    if action == "get_dnd":
        return {"ok": True, "dnd": store.dnd}

    if action == "set_dnd":
        dnd = store.set_dnd(bool(req.get("enabled", False)))
        if on_event is not None:
            on_event("dnd", dnd, None)
        return {"ok": True, "dnd": dnd}

    if action == "toggle_dnd":
        dnd = store.toggle_dnd()
        if on_event is not None:
            on_event("dnd", dnd, None)
        return {"ok": True, "dnd": dnd}

    if action in ("toggle_center", "show_center", "hide_center"):
        if on_event is not None:
            on_event(action, None, None)
        return {"ok": True}

    return {"ok": False, "error": f"action inconnue: {action}"}


class NotifyIPCServer:
    """Serveur de socket UNIX propriétaire uniquement (`0600` + `SO_PEERCRED`) pour les notifications."""

    def __init__(
        self,
        store: NotificationStore,
        on_event: Optional[Callable[[str, Any, Any], None]] = None,
        socket_path: Optional[Path] = None,
    ) -> None:
        self.store = store
        self.on_event = on_event
        self.socket_path = Path(socket_path) if socket_path is not None else default_notify_socket_path()
        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()

    def start(self) -> bool:
        try:
            self.socket_path.parent.mkdir(parents=True, exist_ok=True)
            if self.socket_path.parent.name == "project_k":
                try:
                    os.chmod(self.socket_path.parent, 0o700)
                except OSError:
                    pass
            if self.socket_path.exists():
                self.socket_path.unlink()
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(str(self.socket_path))
            os.chmod(self.socket_path, 0o600)
            srv.listen(16)
            srv.setblocking(False)
            self._sock = srv
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._serve_loop, name="pk-notify-ipc", daemon=True)
            self._thread.start()
            return True
        except Exception:
            self.stop()
            return False

    def _peer_uid_ok(self, conn: socket.socket) -> bool:
        try:
            creds = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
            _pid, uid, _gid = struct.unpack("3i", creds)
            return uid == os.getuid()
        except Exception:
            return True

    def _handle_client(self, conn: socket.socket) -> None:
        with conn:
            conn.settimeout(2.0)
            if not self._peer_uid_ok(conn):
                return
            data = b""
            while len(data) < 65536:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                data += chunk
                if b"\n" in chunk:
                    break
            raw = data.split(b"\n", 1)[0].decode("utf-8", errors="replace").strip()
            if not raw:
                return
            try:
                req = json.loads(raw)
                if not isinstance(req, dict):
                    resp = {"ok": False, "error": "requête JSON invalide"}
                else:
                    resp = handle_notify_rpc(req, self.store, on_event=self.on_event)
            except Exception as exc:
                resp = {"ok": False, "error": str(exc)}
            conn.sendall((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))

    def _serve_loop(self) -> None:
        while not self._stop_event.is_set() and self._sock is not None:
            try:
                ready, _, _ = select.select([self._sock], [], [], 0.35)
            except (OSError, ValueError):
                break
            for srv in ready:
                try:
                    conn, _ = srv.accept()
                except OSError:
                    continue
                try:
                    self._handle_client(conn)
                except Exception:
                    continue

    def stop(self) -> None:
        self._stop_event.set()
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None
        try:
            if self.socket_path.exists():
                self.socket_path.unlink()
        except OSError:
            pass


def send_notify_ipc(
    req: Dict[str, Any],
    socket_path: Optional[Path] = None,
    timeout: float = 1.0,
) -> Dict[str, Any]:
    spath = Path(socket_path) if socket_path is not None else default_notify_socket_path()
    if not spath.exists():
        return {"ok": False, "offline": True, "error": "Démon Project_K Notify non actif."}
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as cli:
            cli.settimeout(timeout)
            cli.connect(str(spath))
            cli.sendall((json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8"))
            buf = b""
            while len(buf) < 262144:
                chunk = cli.recv(4096)
                if not chunk:
                    break
                buf += chunk
                if b"\n" in chunk:
                    break
            raw = buf.split(b"\n", 1)[0].decode("utf-8", errors="replace").strip()
            if not raw:
                return {"ok": False, "error": "réponse vide"}
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {"ok": False, "error": "réponse invalide"}
    except (ConnectionRefusedError, FileNotFoundError):
        return {"ok": False, "offline": True, "error": "Démon Project_K Notify non actif."}
    except Exception as exc:
        return {"ok": False, "offline": True, "error": str(exc)}


class FreedesktopNotificationBridge:
    """Enregistre `org.freedesktop.Notifications` sur le bus de session via Gio."""

    def __init__(
        self,
        store: NotificationStore,
        on_event: Optional[Callable[[str, Any, Any], None]] = None,
    ) -> None:
        self.store = store
        self.on_event = on_event
        self._node_info = Gio.DBusNodeInfo.new_for_xml(_FREEDESKTOP_INTROSPECTION_XML)
        self._owner_id: int = 0
        self._reg_id: int = 0
        self._conn: Optional[Gio.DBusConnection] = None

    def start(self) -> None:
        try:
            self._owner_id = Gio.bus_own_name(
                Gio.BusType.SESSION,
                "org.freedesktop.Notifications",
                Gio.BusNameOwnerFlags.NONE,
                self._on_bus_acquired,
                self._on_name_acquired,
                self._on_name_lost,
            )
        except Exception:
            self._owner_id = 0

    def _on_bus_acquired(self, conn: Gio.DBusConnection, _name: str) -> None:
        self._conn = conn
        try:
            iface = self._node_info.interfaces[0]
            self._reg_id = conn.register_object(
                "/org/freedesktop/Notifications",
                iface,
                self._on_method_call,
                None,
                None,
            )
        except Exception:
            self._reg_id = 0

    def _on_name_acquired(self, _conn: Gio.DBusConnection, _name: str) -> None:
        return

    def _on_name_lost(self, _conn: Optional[Gio.DBusConnection], _name: str) -> None:
        # Sous un hôte GNOME/KDE existant, un autre démon détient déjà le nom :
        # la socket UNIX locale reste pleinement opérationnelle sans erreur bloquante.
        return

    def _on_method_call(
        self,
        _conn: Gio.DBusConnection,
        _sender: str,
        _object_path: str,
        _interface_name: str,
        method_name: str,
        parameters: GLib.Variant,
        invocation: Gio.DBusMethodInvocation,
    ) -> None:
        if method_name == "GetCapabilities":
            invocation.return_value(GLib.Variant("(as)", (["body", "body-markup", "persistence", "actions"],)))
            return

        if method_name == "GetServerInformation":
            invocation.return_value(GLib.Variant("(ssss)", ("Project_K Notify", "Project_K", "1.0", "1.2")))
            return

        if method_name == "Notify":
            try:
                app_name, replaces_id, _icon, summary, body, actions, hints, expire_timeout = parameters.unpack()
            except Exception:
                invocation.return_value(GLib.Variant("(u)", (0,)))
                return
            urg = "normal"
            is_transient = False
            rep_id = int(replaces_id or 0)
            if isinstance(hints, dict):
                if "urgency" in hints:
                    urg = normalize_urgency(hints.get("urgency"))
                if hints.get("transient"):
                    is_transient = True
                sync_key = hints.get("x-canonical-private-synchronous")
                if sync_key:
                    h = 5381
                    for ch in str(sync_key):
                        h = ((h << 5) + h + ord(ch)) & 0xFFFFFFFF
                    rep_id = 9100 + (h % 800)
                    is_transient = True
            record, show_banner = self.store.push(
                summary=str(summary or ""),
                body=str(body or ""),
                app_name=str(app_name or "Système"),
                urgency=urg,
                timeout_ms=int(expire_timeout) if expire_timeout is not None else -1,
                replaces_id=rep_id,
                actions=list(actions or []),
                transient=is_transient,
            )
            if self.on_event is not None:
                self.on_event("notify", record, show_banner)
            invocation.return_value(GLib.Variant("(u)", (int(record["id"]),)))
            return

        if method_name == "CloseNotification":
            try:
                (nid,) = parameters.unpack()
                nid = int(nid)
            except Exception:
                nid = 0
            if nid > 0:
                closed = self.store.dismiss(nid)
                if self.on_event is not None:
                    self.on_event("dismiss", nid, None)
                if closed:
                    self.emit_closed(nid, reason=3)
            invocation.return_value(None)
            return

        invocation.return_value(None)

    def emit_closed(self, nid: int, reason: int = 2) -> None:
        if self._conn is None or self._reg_id == 0:
            return
        try:
            self._conn.emit_signal(
                None,
                "/org/freedesktop/Notifications",
                "org.freedesktop.Notifications",
                "NotificationClosed",
                GLib.Variant("(uu)", (int(nid), int(reason))),
            )
        except Exception:
            pass

    def stop(self) -> None:
        if self._conn is not None and self._reg_id:
            try:
                self._conn.unregister_object(self._reg_id)
            except Exception:
                pass
            self._reg_id = 0
        if self._owner_id:
            try:
                Gio.bus_unown_name(self._owner_id)
            except Exception:
                pass
            self._owner_id = 0


def _setup_transparent_overlay_window(win: Gtk.Window) -> Optional[Gdk.Screen]:
    win.set_decorated(False)
    win.set_keep_above(True)
    win.set_skip_taskbar_hint(True)
    win.set_skip_pager_hint(True)
    win.set_app_paintable(True)
    screen = win.get_screen()
    if screen is not None:
        vis = screen.get_rgba_visual()
        if vis is not None and screen.is_composited():
            win.set_visual(vis)
    return screen


def _compute_top_right_position(width: int, top_margin: int = 44, right_margin: int = 14) -> Tuple[int, int]:
    disp = Gdk.Display.get_default()
    if disp is not None:
        mon = disp.get_primary_monitor() or disp.get_monitor(0)
        if mon is not None:
            rect = mon.get_workarea() if hasattr(mon, "get_workarea") else mon.get_geometry()
            x = max(rect.x + 8, rect.x + rect.width - width - right_margin)
            y = rect.y + top_margin
            return int(x), int(y)
    return 1100, top_margin


def _build_notify_css(te: ThemeEngine) -> str:
    try:
        te.settings = te.load_settings()
    except Exception:
        pass
    theme = te.get_active_theme()
    c = theme["colors"]
    g = theme.get("geometry", {})
    pr, pg, pb = c.get("panel_rgb", [14, 14, 18])
    br, bg_c, bb = c.get("bg_rgb", [8, 8, 10])
    ar, ag, ab = _hex_to_rgb(c.get("accent", "#ffffff"), (255, 255, 255))
    dr, dg, db = _hex_to_rgb(c.get("danger", "#ef4444"), (239, 68, 68))
    fg = c.get("fg", "#f4f4f5")
    muted = c.get("fg_muted", "#a1a1aa")
    accent = c.get("accent", "#ffffff")
    danger = c.get("danger", "#ef4444")
    rad = max(2, int(g.get("border_radius", 3)))
    round_mode = te.get_window_rounding_mode() if hasattr(te, "get_window_rounding_mode") else "rounded"
    win_rad = te.get_effective_window_rounding(theme) if hasattr(te, "get_effective_window_rounding") else max(12, rad + 4)
    card_rad = 10 if round_mode == "rounded" else max(2, rad)
    pill_rad = 7 if round_mode == "rounded" else max(2, rad)
    accent_fg = "#090a0e" if (ar * 0.299 + ag * 0.587 + ab * 0.114) > 170 else "#f8fafc"
    op = te.get_opacity()
    card_op = max(0.60, min(0.86, op + 0.14))
    shell_op = max(0.58, min(0.86, op + 0.12))

    return f"""
    window.pk-notify-win, window.pk-notify-win decoration {{
        background-color: transparent;
        background-image: none;
        border: none;
        margin: 0px;
        box-shadow: none;
    }}
    .pk-notify-stack {{
        background-color: transparent;
    }}
    .pk-notify-card {{
        background-color: rgba({pr}, {pg}, {pb}, {card_op:.2f});
        border: 1px solid rgba({ar}, {ag}, {ab}, 0.14);
        border-left: 3px solid {accent};
        border-radius: {card_rad}px;
        padding: 10px 12px 9px 12px;
        color: {fg};
        font-family: "JetBrains Mono", "Fira Code", monospace;
    }}
    .pk-notify-card-low {{
        border-color: rgba({ar}, {ag}, {ab}, 0.10);
        border-left: 3px solid {muted};
    }}
    .pk-notify-card-critical {{
        border-color: rgba({dr}, {dg}, {db}, 0.42);
        border-left: 3px solid {danger};
    }}
    .pk-notify-app {{
        font-size: 9.5px;
        font-weight: bold;
        letter-spacing: 0.9px;
        color: {accent};
    }}
    .pk-notify-app-critical {{
        color: {danger};
    }}
    .pk-notify-time {{
        font-size: 9.5px;
        color: {muted};
    }}
    .pk-notify-summary {{
        font-size: 12px;
        font-weight: bold;
        color: {fg};
    }}
    .pk-notify-body {{
        font-size: 11px;
        color: {muted};
    }}
    button.pk-notify-close {{
        background-image: none;
        background-color: transparent;
        color: {muted};
        border: none;
        border-radius: {pill_rad}px;
        padding: 2px;
        min-height: 26px;
        min-width: 26px;
        font-size: 14px;
        box-shadow: none;
        text-shadow: none;
    }}
    button.pk-notify-close:hover {{
        color: #f8fafc;
        background-color: rgba(239, 68, 68, 0.78);
    }}
    button.pk-notify-close:focus {{
        box-shadow: inset 0px 0px 0px 1px {accent};
        color: {accent};
    }}
    .pk-notify-center-shell {{
        background-color: rgba({br}, {bg_c}, {bb}, {shell_op:.2f});
        border: 1px solid rgba({ar}, {ag}, {ab}, 0.16);
        border-radius: {win_rad}px;
        padding: 14px;
        color: {fg};
        font-family: "JetBrains Mono", "Fira Code", monospace;
    }}
    .pk-notify-center-title {{
        font-size: 11.5px;
        font-weight: bold;
        letter-spacing: 0.8px;
        color: {accent};
    }}
    button.pk-notify-pill {{
        background-image: none;
        background-color: rgba({ar}, {ag}, {ab}, 0.07);
        color: {fg};
        border: 1px solid rgba({ar}, {ag}, {ab}, 0.15);
        border-radius: {pill_rad}px;
        padding: 4px 11px;
        min-height: 24px;
        font-size: 10.5px;
        font-weight: bold;
        box-shadow: none;
        text-shadow: none;
    }}
    button.pk-notify-icon-btn {{
        background-image: none;
        background-color: rgba({ar}, {ag}, {ab}, 0.07);
        color: {fg};
        border: 1px solid rgba({ar}, {ag}, {ab}, 0.15);
        border-radius: {pill_rad}px;
        padding: 2px;
        min-width: 28px;
        min-height: 28px;
        box-shadow: none;
        text-shadow: none;
    }}
    button.pk-notify-pill:hover, button.pk-notify-icon-btn:hover {{
        border-color: rgba({ar}, {ag}, {ab}, 0.34);
        background-color: rgba({ar}, {ag}, {ab}, 0.14);
        color: {accent};
    }}
    button.pk-notify-pill:focus, button.pk-notify-icon-btn:focus {{
        border-color: {accent};
        box-shadow: inset 0px 0px 0px 1px {accent};
        background-color: rgba({ar}, {ag}, {ab}, 0.16);
    }}
    button.pk-notify-dnd-active {{
        background-color: {accent};
        color: {accent_fg};
        border-color: {accent};
    }}
    button.pk-notify-dnd-active:hover {{
        background-color: rgba({ar}, {ag}, {ab}, 0.86);
        color: {accent_fg};
        border-color: {accent};
    }}
    """


class _NotifyIcon(Gtk.DrawingArea):
    """Icône vectorielle Cairo hairline (1.1 px) : bell, bell_off, trash, close, badge, critical, low."""

    def __init__(self, kind: str, color_rgb: Tuple[int, int, int] = (244, 244, 245), size: int = 14) -> None:
        super().__init__()
        self.kind = kind
        self._color = color_rgb
        self.set_size_request(size, size)
        self.set_halign(Gtk.Align.CENTER)
        self.set_valign(Gtk.Align.CENTER)
        self.connect("draw", self._on_draw)

    def set_state(self, kind: Optional[str] = None, color_rgb: Optional[Tuple[int, int, int]] = None) -> None:
        if kind is not None:
            self.kind = kind
        if color_rgb is not None:
            self._color = color_rgb
        self.queue_draw()

    def _on_draw(self, w_obj: Gtk.Widget, cr: cairo.Context) -> bool:
        import math as _math

        w = max(10.0, float(w_obj.get_allocated_width()))
        h = max(10.0, float(w_obj.get_allocated_height()))
        cx, cy = w * 0.5, h * 0.5
        s = min(w, h) / 14.0
        r, g, b = self._color[0] / 255.0, self._color[1] / 255.0, self._color[2] / 255.0
        cr.save()
        cr.translate(cx, cy)
        cr.set_source_rgba(r, g, b, 0.94)
        cr.set_line_width(1.1)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)

        if self.kind in ("bell", "bell_off"):
            # Cloche hairline fine alignée sur la barre supérieure
            cr.move_to(-3.1 * s, -0.7 * s)
            cr.arc(0.0, -0.7 * s, 3.1 * s, _math.pi, 0.0)
            cr.line_to(3.7 * s, 2.3 * s)
            cr.line_to(4.6 * s, 3.2 * s)
            cr.line_to(-4.6 * s, 3.2 * s)
            cr.line_to(-3.7 * s, 2.3 * s)
            cr.close_path()
            cr.stroke()
            cr.arc(0.0, 3.9 * s, 1.0 * s, 0.0, _math.pi)
            cr.stroke()
            cr.move_to(0.0, -4.6 * s)
            cr.line_to(0.0, -3.8 * s)
            cr.stroke()
            if self.kind == "bell_off":
                cr.set_line_width(1.15)
                cr.move_to(-4.8 * s, -4.8 * s)
                cr.line_to(4.8 * s, 4.8 * s)
                cr.stroke()
        elif self.kind == "trash":
            cr.move_to(-4.6 * s, -3.0 * s)
            cr.line_to(4.6 * s, -3.0 * s)
            cr.stroke()
            cr.move_to(-1.7 * s, -3.0 * s)
            cr.line_to(-1.4 * s, -4.6 * s)
            cr.line_to(1.4 * s, -4.6 * s)
            cr.line_to(1.7 * s, -3.0 * s)
            cr.stroke()
            cr.move_to(-3.4 * s, -3.0 * s)
            cr.line_to(-2.8 * s, 4.6 * s)
            cr.line_to(2.8 * s, 4.6 * s)
            cr.line_to(3.4 * s, -3.0 * s)
            cr.stroke()
            cr.set_line_width(0.95)
            cr.move_to(-1.1 * s, -0.8 * s)
            cr.line_to(-1.0 * s, 2.8 * s)
            cr.move_to(1.1 * s, -0.8 * s)
            cr.line_to(1.0 * s, 2.8 * s)
            cr.stroke()
        elif self.kind == "critical":
            cr.set_line_width(1.15)
            cr.move_to(0.0, -4.4 * s)
            cr.line_to(4.5 * s, 3.6 * s)
            cr.line_to(-4.5 * s, 3.6 * s)
            cr.close_path()
            cr.stroke()
            cr.move_to(0.0, -1.5 * s)
            cr.line_to(0.0, 1.0 * s)
            cr.stroke()
            cr.arc(0.0, 2.35 * s, 0.55 * s, 0.0, 2.0 * _math.pi)
            cr.fill()
        elif self.kind == "low":
            cr.arc(0.0, 0.0, 2.7 * s, 0.0, 2.0 * _math.pi)
            cr.stroke()
        elif self.kind == "badge":
            cr.move_to(0.0, -4.0 * s)
            cr.line_to(4.0 * s, 0.0)
            cr.line_to(0.0, 4.0 * s)
            cr.line_to(-4.0 * s, 0.0)
            cr.close_path()
            cr.stroke()
            cr.arc(0.0, 0.0, 1.05 * s, 0.0, 2.0 * _math.pi)
            cr.fill()
        else:
            cr.set_line_width(1.15)
            d = 3.4 * s
            cr.move_to(-d, -d)
            cr.line_to(d, d)
            cr.move_to(d, -d)
            cr.line_to(-d, d)
            cr.stroke()
        cr.restore()
        return False


class NotificationBannerWindow(Gtk.Window):
    """Bandeau flottant empilable Project_K synchronisé au thème avec barre de progression Cairo."""

    BANNER_WIDTH = 368

    def __init__(
        self,
        store: NotificationStore,
        theme_engine: Optional[ThemeEngine] = None,
        on_closed_cb: Optional[Callable[[int, int], None]] = None,
        exit_when_empty: bool = False,
    ) -> None:
        super().__init__(title="PROJECT_K // NOTIFY")
        self.store = store
        self.te = theme_engine or ThemeEngine(dry_run=True)
        self.on_closed_cb = on_closed_cb
        self.exit_when_empty = bool(exit_when_empty)
        self._css_provider = Gtk.CssProvider()
        self._cfg_mtime_ns: int = self._read_cfg_mtime()
        self._deadlines: Dict[int, Dict[str, Any]] = {}
        self._progress_bars: Dict[int, Gtk.DrawingArea] = {}
        self._tick_id: int = 0

        self.get_style_context().add_class("pk-notify-win")
        screen = _setup_transparent_overlay_window(self)
        self.set_accept_focus(False)
        self.set_resizable(False)
        self.set_default_size(self.BANNER_WIDTH, 10)

        if screen is not None:
            Gtk.StyleContext.add_provider_for_screen(
                screen, self._css_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 4
            )

        if GtkLayerShell is not None:
            GtkLayerShell.init_for_window(self)
            GtkLayerShell.set_layer(self, GtkLayerShell.Layer.OVERLAY)
            GtkLayerShell.set_namespace(self, "pk-notify")
            GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.TOP, True)
            GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.RIGHT, True)
            GtkLayerShell.set_margin(self, GtkLayerShell.Edge.TOP, 44)
            GtkLayerShell.set_margin(self, GtkLayerShell.Edge.RIGHT, 14)
            GtkLayerShell.set_exclusive_zone(self, 0)
            GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.NONE)
        else:
            self.set_type_hint(Gdk.WindowTypeHint.NOTIFICATION)

        self.stack_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.stack_box.get_style_context().add_class("pk-notify-stack")
        self.stack_box.set_size_request(self.BANNER_WIDTH, -1)
        self.add(self.stack_box)

        self.connect("draw", self._on_window_draw)
        self.connect("destroy", self._on_destroy)
        self._apply_css()
        self.sync_from_store()

    def _read_cfg_mtime(self) -> int:
        try:
            return self.te.config_path.stat().st_mtime_ns
        except OSError:
            return 0

    def _apply_css(self) -> None:
        self._css_provider.load_from_data(_build_notify_css(self.te).encode("utf-8"))

    def _check_theme_watch(self) -> None:
        cur = self._read_cfg_mtime()
        if cur and cur != self._cfg_mtime_ns:
            self._cfg_mtime_ns = cur
            self._apply_css()
            self.queue_draw()

    def _on_window_draw(self, _widget: Gtk.Widget, cr: cairo.Context) -> bool:
        cr.save()
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        cr.restore()
        return False

    def _on_destroy(self, *_args: Any) -> None:
        self._stop_tick_timer()
        if self.exit_when_empty and Gtk.main_level() > 0:
            Gtk.main_quit()

    def _stop_tick_timer(self) -> None:
        if self._tick_id:
            GLib.source_remove(self._tick_id)
            self._tick_id = 0

    def _ensure_tick_timer(self) -> None:
        has_timed = any(meta["duration_s"] > 0 for meta in self._deadlines.values())
        if has_timed and not self._tick_id:
            self._tick_id = GLib.timeout_add(90, self._on_tick)
        elif not has_timed:
            self._stop_tick_timer()

    def _on_tick(self) -> bool:
        self._check_theme_watch()
        now = time.monotonic()
        expired: List[int] = []
        for nid, meta in list(self._deadlines.items()):
            dur = meta["duration_s"]
            if dur <= 0:
                continue
            if meta["paused"]:
                meta["last_ts"] = now
                continue
            meta["elapsed_s"] += max(0.0, now - meta["last_ts"])
            meta["last_ts"] = now
            if meta["elapsed_s"] >= dur:
                expired.append(nid)
            else:
                da = self._progress_bars.get(nid)
                if da is not None:
                    da.queue_draw()

        if expired:
            for nid in expired:
                self.store.dismiss(nid)
                if self.on_closed_cb is not None:
                    self.on_closed_cb(nid, 1)
            self.sync_from_store()
            return bool(self._tick_id)

        if not self._deadlines:
            self._tick_id = 0
            return False
        return True

    def _draw_progress(self, da: Gtk.DrawingArea, cr: cairo.Context, nid: int, urgency: str) -> bool:
        meta = self._deadlines.get(nid)
        w = float(da.get_allocated_width())
        h = float(da.get_allocated_height())
        if not meta or meta["duration_s"] <= 0:
            return False
        frac = max(0.0, min(1.0, 1.0 - (meta["elapsed_s"] / meta["duration_s"])))
        theme = self.te.get_active_theme()
        c = theme["colors"]
        if urgency == "critical":
            cr_r, cr_g, cr_b = _hex_to_rgb(c.get("danger", "#ef4444"), (239, 68, 68))
        elif urgency == "low":
            cr_r, cr_g, cr_b = _hex_to_rgb(c.get("fg_muted", "#a1a1aa"), (161, 161, 170))
        else:
            cr_r, cr_g, cr_b = _hex_to_rgb(c.get("accent", "#ffffff"), (255, 255, 255))

        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_line_width(max(2.0, h))
        cy = h * 0.5
        pad = max(1.0, h * 0.5)
        span = max(0.0, w - pad * 2.0)
        cr.set_source_rgba(cr_r / 255.0, cr_g / 255.0, cr_b / 255.0, 0.14)
        cr.move_to(pad, cy)
        cr.line_to(pad + span, cy)
        cr.stroke()
        if frac > 0.005 and span > 1.0:
            cr.set_source_rgba(cr_r / 255.0, cr_g / 255.0, cr_b / 255.0, 0.90)
            cr.move_to(pad, cy)
            cr.line_to(pad + span * frac, cy)
            cr.stroke()
        return False

    def sync_from_store(self) -> None:
        self._check_theme_watch()
        items = self.store.active_items()
        active_ids = {int(x["id"]) for x in items}

        # Nettoie les anciennes échéances et met à jour les nouvelles
        for stale_id in [k for k in self._deadlines if k not in active_ids]:
            self._deadlines.pop(stale_id, None)

        now = time.monotonic()
        for item in items:
            nid = int(item["id"])
            t_ms = int(item.get("timeout_ms") or 0)
            dur = (t_ms / 1000.0) if t_ms > 0 else 0.0
            ts_item = float(item.get("timestamp") or 0.0)
            prev = self._deadlines.get(nid)
            if prev is None or prev.get("item_ts") != ts_item:
                self._deadlines[nid] = {
                    "duration_s": dur,
                    "elapsed_s": 0.0,
                    "last_ts": now,
                    "paused": False,
                    "item_ts": ts_item,
                }

        for child in self.stack_box.get_children():
            self.stack_box.remove(child)
        self._progress_bars.clear()

        if not items:
            self._stop_tick_timer()
            self.hide()
            if self.exit_when_empty and Gtk.main_level() > 0:
                GLib.idle_add(lambda: (Gtk.main_quit(), False)[1])
            return

        for item in items:
            card = self._build_card(item)
            self.stack_box.pack_start(card, False, False, 0)

        self.stack_box.show_all()
        self.resize(self.BANNER_WIDTH, 10)
        if GtkLayerShell is None:
            x, y = _compute_top_right_position(self.BANNER_WIDTH, top_margin=44, right_margin=14)
            self.move(x, y)
        self.show_all()
        self._ensure_tick_timer()

    def _build_card(self, item: Dict[str, Any]) -> Gtk.Widget:
        nid = int(item["id"])
        urg = normalize_urgency(item.get("urgency"))
        app_name = str(item.get("app_name") or "Project_K").upper()
        summary = str(item.get("summary") or "")
        body = str(item.get("body") or "")
        ts_str = time.strftime("%H:%M", time.localtime(float(item.get("timestamp") or time.time())))

        eb = Gtk.EventBox()
        eb.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.ENTER_NOTIFY_MASK
            | Gdk.EventMask.LEAVE_NOTIFY_MASK
        )
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        card.set_size_request(self.BANNER_WIDTH, -1)
        ctx = card.get_style_context()
        ctx.add_class("pk-notify-card")
        if urg == "critical":
            ctx.add_class("pk-notify-card-critical")
        elif urg == "low":
            ctx.add_class("pk-notify-card-low")

        # En-tête : app + heure + ×
        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        lbl_app = Gtk.Label(label=f"◈ {app_name}", xalign=0)
        lbl_app.set_ellipsize(Pango.EllipsizeMode.END)
        lbl_app.get_style_context().add_class("pk-notify-app")
        if urg == "critical":
            lbl_app.get_style_context().add_class("pk-notify-app-critical")
        hdr.pack_start(lbl_app, True, True, 0)

        lbl_t = Gtk.Label(label=ts_str, xalign=1)
        lbl_t.get_style_context().add_class("pk-notify-time")
        hdr.pack_start(lbl_t, False, False, 0)

        btn_x = Gtk.Button(label="×")
        btn_x.get_style_context().add_class("pk-notify-close")
        btn_x.set_can_focus(False)
        btn_x.connect("clicked", lambda *_: self._dismiss_one(nid))
        hdr.pack_start(btn_x, False, False, 0)
        card.pack_start(hdr, False, False, 0)

        lbl_sum = Gtk.Label(label=summary, xalign=0)
        lbl_sum.set_line_wrap(True)
        lbl_sum.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        lbl_sum.set_max_width_chars(38)
        lbl_sum.get_style_context().add_class("pk-notify-summary")
        card.pack_start(lbl_sum, False, False, 0)

        if body:
            lbl_body = Gtk.Label(label=body, xalign=0)
            lbl_body.set_line_wrap(True)
            lbl_body.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
            lbl_body.set_max_width_chars(44)
            lbl_body.get_style_context().add_class("pk-notify-body")
            card.pack_start(lbl_body, False, False, 0)

        meta = self._deadlines.get(nid)
        if meta and meta["duration_s"] > 0:
            da = Gtk.DrawingArea()
            da.set_size_request(-1, 3)
            da.connect("draw", lambda w, cr, i=nid, u=urg: self._draw_progress(w, cr, i, u))
            card.pack_start(da, False, False, 3)
            self._progress_bars[nid] = da

        def _on_press(_w: Gtk.Widget, ev: Gdk.EventButton) -> bool:
            if getattr(ev, "button", 1) == 3:
                self.store.dismiss_all()
                self.sync_from_store()
            else:
                self._dismiss_one(nid)
            return True

        def _on_enter(_w: Gtk.Widget, _ev: Any) -> bool:
            m = self._deadlines.get(nid)
            if m:
                m["paused"] = True
            return False

        def _on_leave(_w: Gtk.Widget, _ev: Any) -> bool:
            m = self._deadlines.get(nid)
            if m:
                m["paused"] = False
                m["last_ts"] = time.monotonic()
            return False

        eb.connect("button-press-event", _on_press)
        eb.connect("enter-notify-event", _on_enter)
        eb.connect("leave-notify-event", _on_leave)
        eb.add(card)
        return eb

    def _dismiss_one(self, nid: int) -> None:
        closed = self.store.dismiss(nid)
        if closed and self.on_closed_cb is not None:
            self.on_closed_cb(nid, 2)
        self.sync_from_store()


class NotificationCenterWindow(Gtk.Window):
    """Tiroir / Centre d'historique des notifications Project_K avec mode NPD."""

    CENTER_W = 384
    CENTER_H = 480

    def __init__(
        self,
        store: NotificationStore,
        theme_engine: Optional[ThemeEngine] = None,
        on_test_notify: Optional[Callable[[], None]] = None,
        standalone: bool = True,
    ) -> None:
        super().__init__(title="PROJECT_K // NOTIFY CENTER")
        self.store = store
        self.te = theme_engine or ThemeEngine(dry_run=True)
        self.on_test_notify = on_test_notify
        self.standalone = bool(standalone)
        self._css_provider = Gtk.CssProvider()

        self.get_style_context().add_class("pk-notify-win")
        screen = _setup_transparent_overlay_window(self)
        self.set_default_size(self.CENTER_W, self.CENTER_H)
        self.set_size_request(340, 320)

        if screen is not None:
            Gtk.StyleContext.add_provider_for_screen(
                screen, self._css_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 4
            )

        if GtkLayerShell is not None:
            GtkLayerShell.init_for_window(self)
            GtkLayerShell.set_layer(self, GtkLayerShell.Layer.OVERLAY)
            GtkLayerShell.set_namespace(self, "pk-notify-center")
            GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.TOP, True)
            GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.RIGHT, True)
            GtkLayerShell.set_margin(self, GtkLayerShell.Edge.TOP, 44)
            GtkLayerShell.set_margin(self, GtkLayerShell.Edge.RIGHT, 14)
            GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.ON_DEMAND)

        shell = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        shell.get_style_context().add_class("pk-notify-center-shell")
        self.add(shell)

        # Header épuré : titre + 3 petits boutons icônes vectoriels
        tc_init = self.te.get_active_theme()["colors"]
        fg_rgb_init = _hex_to_rgb(tc_init.get("fg", "#f4f4f5"), (244, 244, 245))
        mut_rgb_init = _hex_to_rgb(tc_init.get("fg_muted", "#a1a1aa"), (161, 161, 170))

        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.lbl_title = Gtk.Label(label="◈ NOTIFICATIONS (0)", xalign=0)
        self.lbl_title.get_style_context().add_class("pk-notify-center-title")
        hdr.pack_start(self.lbl_title, True, True, 0)

        self._ico_dnd = _NotifyIcon("bell", fg_rgb_init, size=17)
        self.btn_dnd = Gtk.Button()
        self.btn_dnd.add(self._ico_dnd)
        self.btn_dnd.get_style_context().add_class("pk-notify-icon-btn")
        self.btn_dnd.set_tooltip_text("Ne pas déranger : OFF")
        self.btn_dnd.connect("clicked", self._on_toggle_dnd)
        hdr.pack_start(self.btn_dnd, False, False, 0)

        self._ico_clear = _NotifyIcon("trash", fg_rgb_init, size=17)
        btn_clear = Gtk.Button()
        btn_clear.add(self._ico_clear)
        btn_clear.get_style_context().add_class("pk-notify-icon-btn")
        btn_clear.set_tooltip_text("Tout effacer")
        btn_clear.connect("clicked", self._on_clear_all)
        hdr.pack_start(btn_clear, False, False, 0)

        self._ico_close = _NotifyIcon("close", mut_rgb_init, size=16)
        btn_close = Gtk.Button()
        btn_close.add(self._ico_close)
        btn_close.get_style_context().add_class("pk-notify-close")
        btn_close.set_can_focus(False)
        btn_close.set_tooltip_text("Fermer (Échap)")
        btn_close.connect("clicked", lambda *_: self.close_center())
        hdr.pack_start(btn_close, False, False, 0)
        shell.pack_start(hdr, False, False, 0)

        # Liste scrollable
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        sw.add(self.list_box)
        shell.pack_start(sw, True, True, 0)

        # Pied de tiroir minimaliste (sans bouton tester)
        ftr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.lbl_state = Gtk.Label(label="historique local", xalign=0)
        self.lbl_state.get_style_context().add_class("pk-notify-time")
        ftr.pack_start(self.lbl_state, True, True, 0)
        shell.pack_start(ftr, False, False, 0)

        self.connect("draw", self._on_window_draw)
        self.connect("key-press-event", self._on_key_press)
        from app.pk_keynav import install_arrow_navigation

        install_arrow_navigation(self)
        if standalone:
            self.connect("destroy", lambda *_: Gtk.main_quit() if Gtk.main_level() > 0 else None)

        self._apply_css()
        self.refresh()

    def _apply_css(self) -> None:
        self._css_provider.load_from_data(_build_notify_css(self.te).encode("utf-8"))

    def _on_window_draw(self, _widget: Gtk.Widget, cr: cairo.Context) -> bool:
        cr.save()
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        cr.restore()
        return False

    def _on_key_press(self, _w: Gtk.Widget, ev: Gdk.EventKey) -> bool:
        if Gdk.keyval_name(ev.keyval) == "Escape":
            self.close_center()
            return True
        return False

    def open_center(self) -> None:
        self._apply_css()
        self.store.mark_all_read()
        self.refresh()
        if GtkLayerShell is None:
            x, y = _compute_top_right_position(self.CENTER_W, top_margin=44, right_margin=14)
            self.move(x, y)
        self.show_all()
        self.present()

    def close_center(self) -> None:
        if self.standalone:
            self.destroy()
        else:
            self.hide()

    def toggle_center(self) -> None:
        if self.get_visible():
            self.close_center()
        else:
            self.open_center()

    def _on_toggle_dnd(self, *_args: Any) -> None:
        self.store.toggle_dnd()
        self.refresh()

    def _on_clear_all(self, *_args: Any) -> None:
        self.store.clear_history()
        self.refresh()

    def _on_test_click(self, *_args: Any) -> None:
        if self.on_test_notify is not None:
            self.on_test_notify()
        else:
            self.store.push(
                summary="Test Project_K Notify",
                body="Bandeau dédié synchronisé au thème actif.",
                app_name="PROJECT_K",
                urgency="normal",
            )
        self.refresh()

    def refresh(self) -> None:
        self._apply_css()
        items = self.store.history_items()
        dnd = self.store.dnd
        tc = self.te.get_active_theme()["colors"]
        ar, ag, ab = _hex_to_rgb(tc.get("accent", "#ffffff"), (255, 255, 255))
        fg_rgb = _hex_to_rgb(tc.get("fg", "#f4f4f5"), (244, 244, 245))
        mut_rgb = _hex_to_rgb(tc.get("fg_muted", "#a1a1aa"), (161, 161, 170))
        acc_fg_rgb = (9, 10, 14) if (ar * 0.299 + ag * 0.587 + ab * 0.114) > 170 else (248, 250, 252)

        self.lbl_title.set_text(f"◈ NOTIFICATIONS ({len(items)})")
        dnd_ctx = self.btn_dnd.get_style_context()
        if hasattr(self, "_ico_clear"):
            self._ico_clear.set_state(color_rgb=fg_rgb)
        if hasattr(self, "_ico_close"):
            self._ico_close.set_state(color_rgb=mut_rgb)
        if dnd:
            dnd_ctx.add_class("pk-notify-dnd-active")
            self._ico_dnd.set_state(kind="bell_off", color_rgb=acc_fg_rgb)
            self.btn_dnd.set_tooltip_text("Ne pas déranger : ON (sauf critiques)")
            self.lbl_state.set_text("ne pas déranger actif (sauf critiques)")
        else:
            dnd_ctx.remove_class("pk-notify-dnd-active")
            self._ico_dnd.set_state(kind="bell", color_rgb=fg_rgb)
            self.btn_dnd.set_tooltip_text("Ne pas déranger : OFF")
            self.lbl_state.set_text("bannières actives")

        for ch in self.list_box.get_children():
            self.list_box.remove(ch)

        if not items:
            lbl_e = Gtk.Label(label="Aucune notification enregistrée.", xalign=0.5)
            lbl_e.get_style_context().add_class("pk-notify-body")
            lbl_e.set_margin_top(48)
            self.list_box.pack_start(lbl_e, False, False, 0)
        else:
            for item in items:
                nid = int(item["id"])
                urg = normalize_urgency(item.get("urgency"))
                row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
                rctx = row.get_style_context()
                rctx.add_class("pk-notify-card")
                if urg == "critical":
                    rctx.add_class("pk-notify-card-critical")
                elif urg == "low":
                    rctx.add_class("pk-notify-card-low")

                rh = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                d_rgb = _hex_to_rgb(tc.get("danger", "#ef4444"), (239, 68, 68))
                badge_kind = "critical" if urg == "critical" else ("low" if urg == "low" else "badge")
                badge_col = d_rgb if urg == "critical" else (mut_rgb if urg == "low" else (ar, ag, ab))
                rh.pack_start(_NotifyIcon(badge_kind, badge_col, size=13), False, False, 0)

                app_lbl = Gtk.Label(label=str(item.get("app_name") or "PROJECT_K").upper(), xalign=0)
                app_lbl.set_ellipsize(Pango.EllipsizeMode.END)
                app_lbl.get_style_context().add_class("pk-notify-app")
                if urg == "critical":
                    app_lbl.get_style_context().add_class("pk-notify-app-critical")
                rh.pack_start(app_lbl, True, True, 0)

                ts = time.strftime("%H:%M", time.localtime(float(item.get("timestamp") or time.time())))
                tlbl = Gtk.Label(label=ts, xalign=1)
                tlbl.get_style_context().add_class("pk-notify-time")
                rh.pack_start(tlbl, False, False, 0)

                brm = Gtk.Button()
                brm.add(_NotifyIcon("close", mut_rgb, size=13))
                brm.set_can_focus(False)
                brm.get_style_context().add_class("pk-notify-close")
                brm.connect("clicked", lambda *_, i=nid: (self.store.remove_from_history(i), self.refresh()))
                rh.pack_start(brm, False, False, 0)
                row.pack_start(rh, False, False, 0)

                slbl = Gtk.Label(label=str(item.get("summary") or ""), xalign=0)
                slbl.set_line_wrap(True)
                slbl.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
                slbl.get_style_context().add_class("pk-notify-summary")
                row.pack_start(slbl, False, False, 0)

                btxt = str(item.get("body") or "").strip()
                if btxt:
                    blbl = Gtk.Label(label=btxt, xalign=0)
                    blbl.set_line_wrap(True)
                    blbl.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
                    blbl.get_style_context().add_class("pk-notify-body")
                    row.pack_start(blbl, False, False, 0)

                self.list_box.pack_start(row, False, False, 0)

        self.list_box.show_all()


class RemoteNotifyStore:
    """Proxy IPC léger vers `notify.sock` (pour `--center-window` lancé à la demande par `pk-shelld`)."""

    def __init__(self, fallback: NotificationStore, socket_path: Optional[Path] = None) -> None:
        self._fallback = fallback
        self._sock = socket_path

    def _ipc(self, req: Dict[str, Any]) -> Dict[str, Any]:
        return send_notify_ipc(req, socket_path=self._sock, timeout=0.6)

    @property
    def dnd(self) -> bool:
        res = self._ipc({"action": "get_dnd"})
        if res.get("ok"):
            return bool(res.get("dnd", False))
        return self._fallback.dnd

    def history_items(self) -> List[Dict[str, Any]]:
        res = self._ipc({"action": "history"})
        if res.get("ok") and isinstance(res.get("history"), list):
            return list(res["history"])
        return self._fallback.history_items()

    def active_items(self) -> List[Dict[str, Any]]:
        res = self._ipc({"action": "history"})
        if res.get("ok") and isinstance(res.get("active"), list):
            return list(res["active"])
        return self._fallback.active_items()

    def toggle_dnd(self) -> bool:
        res = self._ipc({"action": "toggle_dnd"})
        if res.get("ok"):
            return bool(res.get("dnd", False))
        return self._fallback.toggle_dnd()

    def clear_history(self) -> None:
        res = self._ipc({"action": "clear_history"})
        if res.get("offline"):
            self._fallback.clear_history()

    def remove_from_history(self, nid: int) -> bool:
        res = self._ipc({"action": "remove_history", "id": int(nid)})
        if res.get("ok"):
            return bool(res.get("removed", False))
        return self._fallback.remove_from_history(nid)

    def mark_all_read(self) -> None:
        res = self._ipc({"action": "mark_all_read"})
        if res.get("offline"):
            self._fallback.mark_all_read()

    def push(self, *args: Any, **kwargs: Any) -> Any:
        return self._fallback.push(*args, **kwargs)


def run_daemon() -> int:
    te = ThemeEngine(dry_run=True)
    store = NotificationStore()
    dbus_bridge: Optional[FreedesktopNotificationBridge] = None

    def _on_dbus_closed(nid: int, reason: int) -> None:
        if dbus_bridge is not None:
            dbus_bridge.emit_closed(nid, reason)

    banners = NotificationBannerWindow(store, theme_engine=te, on_closed_cb=_on_dbus_closed, exit_when_empty=False)
    center = NotificationCenterWindow(store, theme_engine=te, standalone=False)

    def _dispatch_event(kind: str, _arg1: Any, _arg2: Any) -> None:
        def _ui_sync() -> bool:
            banners.sync_from_store()
            if center.get_visible() or kind in ("refresh", "dnd"):
                center.refresh()
            if kind == "toggle_center":
                center.toggle_center()
            elif kind == "show_center":
                center.open_center()
            elif kind == "hide_center":
                center.close_center()
            return False

        GLib.idle_add(_ui_sync)

    center.on_test_notify = lambda: (
        store.push(
            summary="Project_K // Notifications",
            body="Bandeau dédié actif et synchronisé au thème.",
            app_name="PROJECT_K",
            urgency="normal",
        ),
        banners.sync_from_store(),
    )

    ipc = NotifyIPCServer(store, on_event=_dispatch_event)
    ipc.start()
    dbus_bridge = FreedesktopNotificationBridge(store, on_event=_dispatch_event)
    dbus_bridge.start()

    try:
        Gtk.main()
    finally:
        dbus_bridge.stop()
        ipc.stop()
        banners.destroy()
        center.destroy()
    return 0


def _run_self_test() -> None:
    with tempfile.TemporaryDirectory(prefix="pk_notify_selftest_") as td:
        troot = Path(td)
        state = troot / "notifications.json"
        sock = troot / "notify.sock"
        store = NotificationStore(state_path=state, persist=True)
        item1, shown1 = store.push("Batterie faible", "15% restants", app_name="Batterie", urgency="normal")
        assert shown1 and item1["id"] == 1
        assert store.set_dnd(True) is True
        _, shown2 = store.push("Discret", "Ne doit pas afficher en NPD", urgency="low")
        _, shown3 = store.push("Surchauffe CPU", "Température critique", urgency="critical")
        assert shown2 is False and shown3 is True

        srv = NotifyIPCServer(store, socket_path=sock)
        assert srv.start()
        try:
            assert (sock.stat().st_mode & 0o777) == 0o600
            st = send_notify_ipc({"action": "status"}, socket_path=sock)
            assert st["ok"] and st["dnd"] is True and st["history_count"] == 3
            res = send_notify_ipc(
                {"action": "notify", "summary": "Test IPC", "body": "OK", "urgency": "normal"},
                socket_path=sock,
            )
            assert res["ok"] and res["shown"] is False
        finally:
            srv.stop()

        store_reloaded = NotificationStore(state_path=state, persist=True)
        assert store_reloaded.dnd is True
        assert store_reloaded.status()["history_count"] == 4


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Project_K — Bandeau de Notifications Dédié")
    parser.add_argument("--daemon", action="store_true", help="Lancer le démon persistant (D-Bus + Socket IPC)")
    parser.add_argument("--send", nargs="+", metavar="TEXTE", help="Envoyer une notification (résumé [corps])")
    parser.add_argument("--app", type=str, default="Project_K", help="Nom de l'application")
    parser.add_argument("--urgency", type=str, default="normal", help="Urgence : low, normal, critical")
    parser.add_argument("--timeout", type=int, default=-1, help="Durée d'affichage en ms (-1 = auto)")
    parser.add_argument("--replaces-id", type=int, default=0, help="ID de notification à remplacer")
    parser.add_argument("--center", action="store_true", help="Ouvrir/fermer le centre de notifications")
    parser.add_argument("--center-window", dest="center_window", action="store_true", help="Ouvrir le tiroir éphémère connecté à notify.sock")
    parser.add_argument("--history", action="store_true", help="Afficher l'historique des notifications")
    parser.add_argument("--status", action="store_true", help="Afficher le statut du système de notifications")
    parser.add_argument("--dnd", nargs="?", const="toggle", choices=["on", "off", "toggle"], help="Mode Ne Pas Déranger")
    parser.add_argument("--dismiss-all", action="store_true", help="Fermer les bandeaux actifs")
    parser.add_argument("--clear", action="store_true", help="Vider tout l'historique")
    parser.add_argument("--json", action="store_true", help="Sortie JSON")
    parser.add_argument("--self-test", "--check", dest="self_test", action="store_true")
    args = parser.parse_args(argv)

    if args.self_test:
        _run_self_test()
        print("PK-NOTIFY SELF-TEST OK")
        return 0

    if args.daemon:
        return run_daemon()

    if args.send:
        summary = args.send[0]
        body = " ".join(args.send[1:]) if len(args.send) > 1 else ""
        res = send_notify_ipc(
            {
                "action": "notify",
                "summary": summary,
                "body": body,
                "app_name": args.app,
                "urgency": args.urgency,
                "timeout_ms": args.timeout,
                "replaces_id": args.replaces_id,
            }
        )
        if not res.get("offline"):
            if args.json:
                print(json.dumps(res, indent=2, ensure_ascii=False))
            return 0 if res.get("ok") else 1

        # Démon hors ligne -> enregistre en historique ET affiche un bandeau autonome éphémère
        store = NotificationStore()
        one_shot_timeout = args.timeout if args.timeout > 0 else (5500 if normalize_urgency(args.urgency) == "critical" else URGENCY_DEFAULTS[normalize_urgency(args.urgency)])
        record, show_banner = store.push(
            summary=summary,
            body=body,
            app_name=args.app,
            urgency=args.urgency,
            timeout_ms=one_shot_timeout,
            replaces_id=args.replaces_id,
        )
        if show_banner:
            win = NotificationBannerWindow(store, theme_engine=ThemeEngine(dry_run=True), exit_when_empty=True)
            if store.active_items():
                Gtk.main()
            else:
                win.destroy()
        if args.json:
            print(json.dumps({"ok": True, "id": record["id"], "shown": show_banner, "standalone": True}, indent=2, ensure_ascii=False))
        return 0

    if args.dnd is not None:
        if args.dnd == "toggle":
            res = send_notify_ipc({"action": "toggle_dnd"})
            if res.get("offline"):
                st = NotificationStore()
                res = {"ok": True, "dnd": st.toggle_dnd()}
        else:
            enabled = args.dnd == "on"
            res = send_notify_ipc({"action": "set_dnd", "enabled": enabled})
            if res.get("offline"):
                st = NotificationStore()
                res = {"ok": True, "dnd": st.set_dnd(enabled)}
        print(json.dumps(res, indent=2, ensure_ascii=False) if args.json else f"NPD: {'ON' if res.get('dnd') else 'OFF'}")
        return 0

    if args.dismiss_all:
        res = send_notify_ipc({"action": "dismiss_all"})
        if args.json:
            print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.clear:
        res = send_notify_ipc({"action": "clear_history"})
        if res.get("offline"):
            NotificationStore().clear_history()
            res = {"ok": True}
        if args.json:
            print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.history:
        res = send_notify_ipc({"action": "history"})
        if res.get("offline"):
            res = NotificationStore().snapshot()
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.status:
        res = send_notify_ipc({"action": "status"})
        if res.get("offline"):
            st = NotificationStore().status()
            st["daemon"] = False
            res = st
        else:
            res["daemon"] = True
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.center_window:
        local_store = NotificationStore()
        probe = send_notify_ipc({"action": "status"}, timeout=0.25)
        store_obj: Any = RemoteNotifyStore(local_store) if probe.get("ok") else local_store
        store_obj.mark_all_read()
        win = NotificationCenterWindow(store_obj, theme_engine=ThemeEngine(dry_run=True), standalone=True)
        win.open_center()
        Gtk.main()
        return 0

    if args.center:
        res = send_notify_ipc({"action": "toggle_center"})
        if not res.get("offline"):
            return 0
        store = NotificationStore()
        store.mark_all_read()
        win = NotificationCenterWindow(store, theme_engine=ThemeEngine(dry_run=True), standalone=True)
        win.open_center()
        Gtk.main()
        return 0

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
