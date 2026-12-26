#!/usr/bin/env python3
"""
Project_K — Service D-Bus léger à la demande `org.freedesktop.FileManager1`.
Permet à Zen Browser, Firefox et `xdg-desktop-portal-gtk` d'ouvrir
« Afficher dans le dossier / Show in folder » directement dans `Fichiers · K`
en sélectionnant le fichier cible. Se ferme automatiquement après 45 s
d'inactivité (zéro RAM au repos) et se réactive à la demande via D-Bus.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys
import urllib.parse
from typing import Callable, List, Optional

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if not (PROJECT_ROOT / "app" / "main.py").is_file():
    for cand in (Path.home() / "Projekt_K", Path.home() / "Project_k"):
        if (cand / "app" / "main.py").is_file():
            PROJECT_ROOT = cand
            break

BUS_NAME = "org.freedesktop.FileManager1"
OBJECT_PATH = "/org/freedesktop/FileManager1"
IDLE_TIMEOUT_SEC = 45

FILEMANAGER1_XML = """
<node>
  <interface name="org.freedesktop.FileManager1">
    <method name="ShowFolders">
      <arg type="as" name="URIs" direction="in"/>
      <arg type="s" name="StartupId" direction="in"/>
    </method>
    <method name="ShowItems">
      <arg type="as" name="URIs" direction="in"/>
      <arg type="s" name="StartupId" direction="in"/>
    </method>
    <method name="ShowItemProperties">
      <arg type="as" name="URIs" direction="in"/>
      <arg type="s" name="StartupId" direction="in"/>
    </method>
  </interface>
</node>
"""


def decode_uri(uri: str) -> str:
    text = str(uri or "").strip()
    if not text:
        return ""
    if text.lower().startswith("file://"):
        parsed = urllib.parse.urlparse(text)
        return urllib.parse.unquote(parsed.path or "")
    return os.path.expanduser(text)


def _default_launch(target_path: str) -> None:
    pkctl = PROJECT_ROOT / "pkctl"
    if pkctl.is_file() and os.access(pkctl, os.X_OK):
        cmd = [str(pkctl), "app", target_path]
    else:
        cmd = [sys.executable, str(PROJECT_ROOT / "app" / "main.py"), target_path]
    subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


class FileManager1Handler:
    """Gestionnaire des méthodes `org.freedesktop.FileManager1`."""

    def __init__(self, launcher: Optional[Callable[[str], None]] = None, max_windows: int = 3) -> None:
        self._launcher = launcher or _default_launch
        self._max_windows = max(1, int(max_windows))

    def handle_method(self, method_name: str, uris: List[str], startup_id: str = "") -> List[str]:
        _ = startup_id
        decoded = [decode_uri(u) for u in (uris or [])]
        decoded = [d for d in decoded if d]
        if not decoded:
            decoded = [str(Path.home())]

        targets: List[str] = []
        seen = set()
        for raw in decoded:
            p = Path(raw)
            if method_name == "ShowFolders":
                target = str(p if p.is_dir() else (p.parent if str(p.parent) else Path.home()))
            else:
                target = str(p)
            if target not in seen:
                seen.add(target)
                targets.append(target)
            if len(targets) >= self._max_windows:
                break

        for t in targets:
            self._launcher(t)
        return targets


def _run_self_test() -> int:
    node_info = Gio.DBusNodeInfo.new_for_xml(FILEMANAGER1_XML)
    iface = node_info.lookup_interface(BUS_NAME)
    assert iface is not None, "Interface org.freedesktop.FileManager1 introuvable"
    methods = {m.name for m in iface.methods}
    assert {"ShowFolders", "ShowItems", "ShowItemProperties"} <= methods

    launched: List[str] = []
    handler = FileManager1Handler(launcher=launched.append)
    assert decode_uri("file:///tmp/mon%20dossier/%C3%A9t%C3%A9.png") == "/tmp/mon dossier/été.png"

    res_items = handler.handle_method("ShowItems", ["file:///tmp/mon%20image%20%C3%A9.png"])
    assert res_items == ["/tmp/mon image é.png"]
    res_folders = handler.handle_method("ShowFolders", ["file:///tmp/does_not_exist_12345/pic.png"])
    assert res_folders == ["/tmp/does_not_exist_12345"]
    assert launched == ["/tmp/mon image é.png", "/tmp/does_not_exist_12345"]

    print("PK-FILEMANAGER-DBUS SELF-TEST OK")
    return 0


def run_daemon() -> int:
    node_info = Gio.DBusNodeInfo.new_for_xml(FILEMANAGER1_XML)
    iface_info = node_info.lookup_interface(BUS_NAME)
    handler = FileManager1Handler()
    loop = GLib.MainLoop()
    state = {"idle_id": 0, "reg_id": 0}

    def _on_idle_timeout() -> bool:
        state["idle_id"] = 0
        loop.quit()
        return False

    def _reset_idle_timer() -> None:
        if state["idle_id"]:
            GLib.source_remove(state["idle_id"])
            state["idle_id"] = 0
        state["idle_id"] = GLib.timeout_add_seconds(IDLE_TIMEOUT_SEC, _on_idle_timeout)

    def _on_method_call(
        _conn: Gio.DBusConnection,
        _sender: str,
        _object_path: str,
        _interface_name: str,
        method_name: str,
        parameters: GLib.Variant,
        invocation: Gio.DBusMethodInvocation,
    ) -> None:
        _reset_idle_timer()
        if method_name in ("ShowFolders", "ShowItems", "ShowItemProperties"):
            try:
                uris, startup_id = parameters.unpack()
                handler.handle_method(method_name, list(uris), str(startup_id or ""))
                invocation.return_value(None)
            except Exception as exc:
                invocation.return_dbus_error(f"{BUS_NAME}.Error.Failed", str(exc))
            return
        invocation.return_dbus_error(f"{BUS_NAME}.Error.UnknownMethod", method_name)

    def _on_bus_acquired(conn: Gio.DBusConnection, _name: str) -> None:
        state["reg_id"] = conn.register_object(
            OBJECT_PATH,
            iface_info,
            _on_method_call,
            None,
            None,
        )
        _reset_idle_timer()

    def _on_name_lost(_conn: Optional[Gio.DBusConnection], _name: str) -> None:
        if loop.is_running():
            loop.quit()

    owner_id = Gio.bus_own_name(
        Gio.BusType.SESSION,
        BUS_NAME,
        Gio.BusNameOwnerFlags.NONE,
        _on_bus_acquired,
        None,
        _on_name_lost,
    )
    try:
        loop.run()
    finally:
        if state["idle_id"]:
            GLib.source_remove(state["idle_id"])
            state["idle_id"] = 0
        Gio.bus_unown_name(owner_id)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Service D-Bus org.freedesktop.FileManager1 pour Project_K")
    parser.add_argument("--self-test", action="store_true", help="Test isolé sans acquérir le bus")
    args = parser.parse_args()
    if args.self_test:
        return _run_self_test()
    return run_daemon()


if __name__ == "__main__":
    raise SystemExit(main())
