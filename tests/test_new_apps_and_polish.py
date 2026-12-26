#!/usr/bin/env python3
"""
Tests isolés pour le polish de la suite `app/`, le pont Firefox/Zen de Vault,
et les 5 nouvelles applications Project_K (`pk_notes`, `pk_calc`, `pk_clock`, `pk_archive`, `pk_hub`).
"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gtk

from app.ai_agent import ProjectKAIAgent
from app.main import ProjectKWindow
from app.pk_agent import AgentWindow
from app.pk_archive import ArchiveWindow, create_archive, extract_archive, list_archive
from app.pk_calc import CalcWindow, convert_unit, safe_eval_expr
from app.pk_clock import CalendarStore, ClockWindow, format_duration
from app.pk_color import ColorWindow, contrast_ratio, generate_harmonies, parse_hex_color, rgb_to_hex
from app.pk_devtools import DevToolsWindow, compute_hashes, compute_unified_diff, decode_jwt_local, format_json_text, run_regex_test
from app.pk_hub import HubWindow, available_apps
from app.pk_kanban import KanbanStore, KanbanWindow
from app.pk_media import MediaWindow, fmt_mmss, scan_audio_files
from app.pk_nettools import NetToolsWindow, parse_port_list, resolve_dns
from app.pk_notes import NotesStore, NotesWindow, count_tasks, toggle_task_line
from app.pk_perf import PerfWindow
from app.pk_store import APP_KNOWLEDGE_CATALOG, StoreWindow, get_install_methods, pick_install_command, resolve_app_query
from app.pk_term import TerminalWindow
from app.pk_vault import VaultWindow
from app.pk_vault_bridge import (
    EXTENSION_ID,
    NATIVE_HOST_NAME,
    VaultIPCServer,
    handle_vault_rpc,
    install_native_messaging_manifest,
    read_native_message,
    send_ipc_request,
    write_native_message,
)
from app.theme_engine import ThemeEngine

GTK_AVAILABLE = Gtk.init_check([])[0]
REPO_SETTINGS = REPO_ROOT / "config" / "settings.json"
REPO_STATE = REPO_ROOT / "config" / "storage_state.json"


class _IsolatedAppSuiteCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="pk_suite_test_")
        self.troot = Path(self._tmp.name)
        self.cfg_dir = self.troot / "config"
        self.cfg_dir.mkdir(parents=True, exist_ok=True)
        shutil.copytree(REPO_ROOT / "config" / "themes", self.cfg_dir / "themes")

        self.ws_dir = self.troot / "compartments" / "ws"
        self.ws_dir.mkdir(parents=True, exist_ok=True)
        cfg = json.loads(REPO_SETTINGS.read_text(encoding="utf-8"))
        cfg["compartments_root"] = str(self.troot / "compartments")
        cfg["compartments"] = [
            {"id": "ws", "name": "ws", "path": str(self.ws_dir), "is_file": False, "default_mode": "local"}
        ]
        cfg["cloud_backend"]["gdrive_mount_dir"] = str(self.troot / "gdrive")
        cfg["cloud_backend"]["fallback_vault_dir"] = str(self.troot / "vault")
        self.cfg_path = self.cfg_dir / "settings.json"
        self.cfg_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        shutil.copy2(REPO_STATE, self.cfg_dir / "storage_state.json")

        self._repo_settings_before = REPO_SETTINGS.read_bytes()
        self._repo_state_before = REPO_STATE.read_bytes()

        self._env_patch = mock.patch.dict(
            os.environ,
            {
                "PROJECT_K_CONFIG_PATH": str(self.cfg_path),
                "PROJECT_K_STATE_PATH": str(self.cfg_dir / "storage_state.json"),
                "PROJECT_K_THEMES_DIR": str(self.cfg_dir / "themes"),
                "PROJECT_K_EXPORT_ROOT": str(self.troot / "exports"),
                "PROJECT_K_VAULT_DIR": str(self.troot / "vault"),
                "PROJECT_K_GDRIVE_DIR": str(self.troot / "gdrive"),
                "PROJECT_K_COMPARTMENTS_ROOT": str(self.troot / "compartments"),
                "PROJECT_K_NOTES_DIR": str(self.troot / "notes"),
                "PROJECT_K_CALENDAR_PATH": str(self.troot / "calendar.json"),
                "PROJECT_K_VAULT_SOCK": str(self.troot / "vault.sock"),
                "RCLONE_CONFIG": str(self.troot / "rclone_isolated.conf"),
                "PROJECT_K_SKIP_FUSERMOUNT": "1",
                "PROJECT_K_DRY_RUN": "1",
            },
            clear=False,
        )
        self._env_patch.start()

    def tearDown(self) -> None:
        self._env_patch.stop()
        self.assertEqual(REPO_SETTINGS.read_bytes(), self._repo_settings_before)
        self.assertEqual(REPO_STATE.read_bytes(), self._repo_state_before)
        self._tmp.cleanup()


class TestVaultFirefoxZenBridge(_IsolatedAppSuiteCase):
    def test_ipc_socket_permissions_lock_state_and_username_matching(self) -> None:
        sock_path = self.troot / "test_vault.sock"
        state = {"unlocked": False}
        entries = [
            {"group": "Web", "title": "GitHub", "username": "alice", "password": "pw_alice", "url": "https://github.com/login"},
            {"group": "Web", "title": "GitHub Pro", "username": "bob@corp.io", "password": "pw_bob", "url": "https://github.com"},
            {"group": "Web", "title": "GitLab", "username": "alice", "password": "pw_gl", "url": "https://gitlab.com"},
        ]
        srv = VaultIPCServer(
            is_unlocked_fn=lambda: state["unlocked"],
            get_entries_fn=lambda: entries,
            socket_path=sock_path,
        )
        self.assertTrue(srv.start())
        self.addCleanup(srv.stop)

        # Permissions 0600 (propriétaire uniquement)
        mode = stat.S_IMODE(sock_path.stat().st_mode)
        self.assertEqual(mode, 0o600)

        # Verrouillé -> refus propre
        st_locked = send_ipc_request({"action": "status"}, socket_path=sock_path)
        self.assertTrue(st_locked["ok"])
        self.assertFalse(st_locked["unlocked"])

        q_locked = send_ipc_request({"action": "query", "url": "https://github.com"}, socket_path=sock_path)
        self.assertFalse(q_locked["ok"])
        self.assertTrue(q_locked.get("locked"))

        # Déverrouillé -> query ne fuit PAS les mots de passe
        state["unlocked"] = True
        q = send_ipc_request({"action": "query", "url": "https://gist.github.com/login"}, socket_path=sock_path)
        self.assertTrue(q["ok"])
        self.assertEqual(len(q["credentials"]), 2)
        for c in q["credentials"]:
            self.assertNotIn("password", c)

        # lookup_by_username -> renvoie le mdp exact correspondant au username
        lk = send_ipc_request(
            {"action": "lookup_by_username", "url": "https://github.com/session", "username": "bob@corp.io"},
            socket_path=sock_path,
        )
        self.assertTrue(lk["ok"])
        self.assertTrue(lk["exact"])
        self.assertEqual(lk["credential"]["password"], "pw_bob")

        # lookup_by_username sans username quand plusieurs comptes -> liste sans mdp
        lk_multi = send_ipc_request(
            {"action": "lookup_by_username", "url": "https://github.com/session", "username": ""},
            socket_path=sock_path,
        )
        self.assertTrue(lk_multi["ok"])
        self.assertFalse(lk_multi["exact"])
        self.assertEqual(len(lk_multi["credentials"]), 2)

        # get_password par id
        cid = lk_multi["credentials"][0]["id"]
        gp = send_ipc_request({"action": "get_password", "id": cid, "url": "https://github.com"}, socket_path=sock_path)
        self.assertTrue(gp["ok"])
        self.assertIn(gp["password"], ("pw_alice", "pw_bob"))

    def test_native_messaging_framing_and_manifest_install(self) -> None:
        buf = io.BytesIO()
        write_native_message(buf, {"action": "status", "test": "éà"})
        buf.seek(0)
        decoded = read_native_message(buf)
        self.assertEqual(decoded, {"action": "status", "test": "éà"})

        # Dry-run n'écrit rien
        target_dir = self.troot / "nm_hosts"
        paths_dry = install_native_messaging_manifest(manifest_dirs=[target_dir], dry_run=True)
        self.assertEqual(len(paths_dry), 1)
        self.assertFalse(Path(paths_dry[0]).exists())

        # Install réel dans répertoire isolé
        paths = install_native_messaging_manifest(manifest_dirs=[target_dir], dry_run=False)
        manifest_file = Path(paths[0])
        self.assertTrue(manifest_file.exists())
        data = json.loads(manifest_file.read_text(encoding="utf-8"))
        self.assertEqual(data["name"], NATIVE_HOST_NAME)
        self.assertEqual(data["type"], "stdio")
        self.assertIn(EXTENSION_ID, data["allowed_extensions"])

        # Vérifier le manifeste de l'extension Firefox / Zen
        ext_manifest = json.loads((REPO_ROOT / "app" / "vault-extension" / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(ext_manifest["browser_specific_settings"]["gecko"]["id"], EXTENSION_ID)
        self.assertIn("nativeMessaging", ext_manifest["permissions"])


class TestCoreLogicNewApps(_IsolatedAppSuiteCase):
    def test_notes_store_and_tasks(self) -> None:
        st = NotesStore(self.troot / "notes_dir")
        p = st.create_note("Idées", "# Idées\n- [ ] Faire A\n- [x] Faire B\n")
        self.assertEqual(count_tasks(p.read_text(encoding="utf-8")), (1, 2))
        updated = toggle_task_line(p.read_text(encoding="utf-8"), 1)
        self.assertEqual(count_tasks(updated), (2, 2))
        st.save_note(p, updated)
        listed = st.list_notes("Faire A")
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["tasks_done"], 2)
        st.delete_note(p)
        self.assertEqual(st.list_notes(), [])

    def test_calc_safe_eval_and_units(self) -> None:
        self.assertAlmostEqual(safe_eval_expr("2^10 + sqrt(81)"), 1033.0)
        self.assertAlmostEqual(safe_eval_expr("ans / 2", ans=84.0), 42.0)
        self.assertAlmostEqual(convert_unit("Température", 0.0, "°C", "°F"), 32.0)
        self.assertAlmostEqual(convert_unit("Données", 2.0, "GiB", "MiB"), 2048.0)
        self.assertAlmostEqual(convert_unit("Longueur", 1.0, "km", "m"), 1000.0)
        # Blocage d'injection de code
        with self.assertRaises(ValueError):
            safe_eval_expr("__import__('os').system('id')")

    def test_clock_calendar_store(self) -> None:
        self.assertEqual(format_duration(90), "01:30")
        self.assertEqual(format_duration(65.5, show_centis=True), "01:05.50")
        st = CalendarStore(self.troot / "cal.json")
        st.add_event("2026-12-09", "Deploy Project_K")
        self.assertEqual(len(st.get_day("2026-12-09")), 1)
        st.toggle_event("2026-12-09", 0)
        self.assertTrue(st.get_day("2026-12-09")[0]["done"])
        st.remove_event("2026-12-09", 0)
        self.assertEqual(st.get_day("2026-12-09"), [])

    def test_archive_create_extract_and_zipslip_protection(self) -> None:
        src_dir = self.troot / "src_files"
        src_dir.mkdir()
        f1 = src_dir / "doc.txt"
        f1.write_text("contenu archive\n", encoding="utf-8")

        for ext in ("test.zip", "test.tar.gz"):
            arc = create_archive([f1], self.troot / ext)
            entries = list_archive(arc)
            self.assertEqual(len(entries), 1)
            out_dir = self.troot / f"out_{ext}"
            self.assertEqual(extract_archive(arc, out_dir), 1)
            self.assertEqual((out_dir / "doc.txt").read_text(encoding="utf-8"), "contenu archive\n")

        evil_zip = self.troot / "evil.zip"
        with zipfile.ZipFile(evil_zip, "w") as zf:
            zf.writestr("../../pwn.txt", "bad")
        with self.assertRaises(ValueError):
            extract_archive(evil_zip, self.troot / "safe_out")

    def test_hub_catalog(self) -> None:
        apps = available_apps()
        ids = {a["id"] for a in apps}
        self.assertTrue(
            {"files", "vault", "term", "perf", "notes", "kanban", "clock", "devtools", "nettools", "calc", "color", "media", "archive", "agent", "store"}.issubset(ids)
        )

    def test_ai_app_store_resolution_and_command_generation(self) -> None:
        self.assertGreaterEqual(len(APP_KNOWLEDGE_CATALOG), 40)
        res = resolve_app_query("montage video", use_network_ai=False)
        self.assertTrue(any(it["id"] == "kdenlive" for it in res["items"]))
        res_unknown = resolve_app_query("mon-paquet-inconnu", use_network_ai=False)
        self.assertEqual(res_unknown["items"][0]["id"], "mon-paquet-inconnu")

        fake_arch = {"pacman": True, "yay": True, "paru": False, "apt": False, "dnf": False, "flatpak": True, "snap": False, "primary": "yay"}
        cmd_arch = pick_install_command({"id": "kdenlive", "pacman": "kdenlive", "flatpak": "org.kde.kdenlive"}, fake_arch)
        self.assertIsNotNone(cmd_arch)
        self.assertIn("kdenlive", cmd_arch)
        cmd_fp = pick_install_command({"id": "kdenlive", "pacman": "kdenlive", "flatpak": "org.kde.kdenlive"}, fake_arch, prefer_flatpak=True)
        self.assertEqual(cmd_fp, ["flatpak", "install", "-y", "flathub", "org.kde.kdenlive"])

        fake_apt = {"pacman": False, "yay": False, "paru": False, "apt": True, "dnf": False, "flatpak": False, "snap": False, "primary": "apt"}
        cmd_apt = pick_install_command({"id": "kdenlive", "apt": "kdenlive"}, fake_apt)
        self.assertIsNotNone(cmd_apt)
        self.assertIn("apt-get", cmd_apt)

        # Classement multi-méthodes : doit conseiller automatiquement la voie AUTO-UPDATE
        zen_item = resolve_app_query("zen browser", use_network_ai=False)["items"][0]
        methods_arch = get_install_methods(zen_item, fake_arch)
        self.assertGreaterEqual(len(methods_arch), 3)  # aur + flatpak + official
        self.assertTrue(methods_arch[0]["recommended"])
        self.assertTrue(methods_arch[0]["auto_update"])
        self.assertFalse(methods_arch[-1]["auto_update"])
        self.assertEqual(methods_arch[-1]["id"], "official")

    def test_devtools_nettools_color_media_kanban_logic(self) -> None:
        # DevTools
        self.assertIn('"k": 1', format_json_text('{"z":2,"k":1}', sort_keys=True))
        self.assertEqual(len(compute_hashes(b"abc")["sha256"]), 64)
        self.assertEqual(len(run_regex_test(r"(\d+)", "a12 b34")), 2)
        self.assertIn("+new", compute_unified_diff("old\n", "new\n"))

        # NetTools
        self.assertEqual(parse_port_list("22,80,443,8080-8081"), [22, 80, 443, 8080, 8081])
        self.assertGreaterEqual(len(resolve_dns("localhost")["ips"]), 1)

        # Color Studio
        self.assertEqual(parse_hex_color("#0f8"), (0, 255, 136))
        self.assertEqual(rgb_to_hex(0, 240, 255), "#00f0ff")
        self.assertGreater(contrast_ratio((255, 255, 255), (0, 0, 0)), 20.9)
        self.assertEqual(len(generate_harmonies(255, 77, 26)), 8)

        # Media
        self.assertEqual(fmt_mmss(125), "02:05")
        mdir = self.troot / "music"
        mdir.mkdir()
        t1 = mdir / "song.flac"
        t1.write_bytes(b"")
        self.assertEqual(scan_audio_files(mdir), [t1.resolve()])

        # Kanban
        ks = KanbanStore(self.troot / "kanban.json")
        ks.create_board("Dev")
        c = ks.add_card("Build", col="todo", priority="HIGH", tag="pk")
        self.assertTrue(ks.move_card(c["id"], 1))
        self.assertEqual([x for x in ks.get_cards() if x["id"] == c["id"]][0]["col"], "doing")
        ks.cycle_priority(c["id"])
        ks.delete_card(c["id"])
        self.assertEqual(ks.get_cards(), [])


@unittest.skipUnless(GTK_AVAILABLE, "GTK display not available")
class TestGTKWindowsLayoutAndFullscreen(_IsolatedAppSuiteCase):
    def test_main_navigation_history_breadcrumbs_and_sort(self) -> None:
        d1 = self.ws_dir / "alpha"
        d2 = self.ws_dir / "beta"
        d1.mkdir()
        d2.mkdir()
        (self.ws_dir / "small.txt").write_text("a", encoding="utf-8")
        (self.ws_dir / "large.txt").write_text("x" * 2048, encoding="utf-8")

        win = ProjectKWindow(start_timers=False, spawn_shell=False, export_on_init=False)
        self.addCleanup(win.destroy)

        win.navigate_to(d1, sync_terminal=False)
        win.navigate_to(d2, sync_terminal=False)
        self.assertEqual(win.current_dir, d2.resolve())
        self.assertTrue(win.navigate_back())
        self.assertEqual(win.current_dir, d1.resolve())
        self.assertTrue(win.navigate_forward())
        self.assertEqual(win.current_dir, d2.resolve())

        win._cycle_sort_mode()
        self.assertEqual((win.sort_by, win.sort_desc), ("name", True))
        win._cycle_sort_mode()
        self.assertEqual((win.sort_by, win.sort_desc), ("size", True))

        # Vérifie que la barre plein écran s'active bien
        with mock.patch.object(win, "fullscreen"), mock.patch.object(win, "unfullscreen"):
            win.toggle_fullscreen(True)
            self.assertTrue(win.fs_topbar_event.get_visible())
            self.assertIs(win.topbar_content.get_parent(), win.fs_topbar_slot)
            win.toggle_fullscreen(False)
            self.assertFalse(win.fs_topbar_event.get_visible())
            self.assertIs(win.topbar_content.get_parent(), win.topbar)

    def test_all_apps_bounds_and_fullscreen_topbar_persistence(self) -> None:
        te = ThemeEngine(dry_run=True)
        windows = [
            ("notes", NotesWindow(notes_dir=self.troot / "n_ui", theme_engine=te, standalone=False), 900),
            ("calc", CalcWindow(theme_engine=te, standalone=False), 640),
            ("clock", ClockWindow(calendar_path=self.troot / "c_ui.json", theme_engine=te, standalone=False, start_timer=False), 700),
            ("archive", ArchiveWindow(theme_engine=te, standalone=False), 820),
            ("hub", HubWindow(theme_engine=te, standalone=False), 760),
            ("perf", PerfWindow(theme_engine=te, standalone=False, start_timer=False), 860),
            ("vault", VaultWindow(db=None, keyfile=None, theme_engine=te, standalone=False, enable_ipc=False), 880),
            ("media", MediaWindow(music_dir=self.troot, theme_engine=te, standalone=False, start_timer=False), 760),
            ("devtools", DevToolsWindow(theme_engine=te, standalone=False), 860),
            ("nettools", NetToolsWindow(theme_engine=te, standalone=False), 820),
            ("color", ColorWindow(swatches_path=self.troot / "sw.json", theme_engine=te, standalone=False), 720),
            ("kanban", KanbanWindow(kanban_path=self.troot / "kb.json", theme_engine=te, standalone=False), 940),
            ("store", StoreWindow(theme_engine=te, standalone=False), 820),
            ("agent", AgentWindow(theme_engine=te, standalone=False), 860),
        ]
        for name, win, default_w in windows:
            self.addCleanup(win.destroy)
            win.show_all()
            mw, _nw = win.get_preferred_width()
            self.assertLessEqual(
                mw,
                default_w,
                f"{name} minimum width ({mw}px) dépasse sa largeur par défaut ({default_w}px) !",
            )
            # Simule le passage en plein écran WM (Gdk.WindowState.FULLSCREEN)
            ev_fs = mock.MagicMock()
            ev_fs.new_window_state = Gdk.WindowState.FULLSCREEN
            win._on_window_state_event(win, ev_fs)
            self.assertTrue(win.fs_topbar_event.get_visible(), f"{name}: fs_topbar doit être visible en fullscreen")
            self.assertIs(win.topbar_content.get_parent(), win.fs_topbar_slot)

            ev_norm = mock.MagicMock()
            ev_norm.new_window_state = Gdk.WindowState(0)
            win._on_window_state_event(win, ev_norm)
            self.assertFalse(win.fs_topbar_event.get_visible())
            self.assertIs(win.topbar_content.get_parent(), win.topbar)

    def test_terminal_window_escape_does_not_close_and_has_tabs(self) -> None:
        te = ThemeEngine(dry_run=True)
        with mock.patch("gi.repository.Vte.Terminal.spawn_sync", return_value=(True, 11111)):
            win = TerminalWindow(theme_engine=te, standalone=False)
            self.addCleanup(win.destroy)
            ev_esc = mock.MagicMock()
            ev_esc.keyval = Gdk.KEY_Escape
            ev_esc.state = 0
            # Escape ne doit PAS être intercepté par _on_base_key_press dans un terminal
            self.assertFalse(win._on_base_key_press(win, ev_esc))
            win.new_tab()
            self.assertEqual(len(win._tabs), 2)
            self.assertTrue(win.tab_bar.get_visible())

    def test_terminal_default_start_dir_is_user_home(self) -> None:
        from app.pk_term import default_terminal_start_dir

        te = ThemeEngine(dry_run=True)
        fake_home = self.troot / "fake_home"
        (fake_home / "Home").mkdir(parents=True)
        custom_dir = self.troot / "custom_cwd"
        custom_dir.mkdir(parents=True)

        with mock.patch("app.pk_term.Path.home", return_value=fake_home), mock.patch(
            "gi.repository.Vte.Terminal.spawn_sync", return_value=(True, 11112)
        ):
            self.assertEqual(default_terminal_start_dir(), fake_home.resolve())
            win = TerminalWindow(theme_engine=te, standalone=False)
            self.addCleanup(win.destroy)
            self.assertEqual(win._start_dir, fake_home.resolve())
            win2 = TerminalWindow(theme_engine=te, standalone=False, start_dir=custom_dir)
            self.addCleanup(win2.destroy)
            self.assertEqual(win2._start_dir, custom_dir.resolve())

        lua_txt = (REPO_ROOT / "overlay-os" / "hyprland.lua").read_text(encoding="utf-8")
        self.assertIn("kitty --config", lua_txt)
        self.assertNotIn("$HOME/Home", lua_txt)

    def test_standalone_pkv_vault_without_keepass(self) -> None:
        from app.pk_vault import KeePassBackend, PKV_MAGIC, VaultError, generate_totp

        db_path = self.troot / "standalone.pkv"
        pw = "MasterPass#2026!"

        # Simule une machine SANS KeePassXC installé
        with mock.patch("app.pk_vault.shutil.which", return_value=None):
            b = KeePassBackend(db_path, None)
            b._pkv_iterations = 20_000
            self.assertIsNone(b.binary)
            self.assertTrue(b.is_native_format())

            # Création + permissions 0600 + en-tête magique
            b.create_vault(pw, initial_groups=["Web", "Travail/SSH"])
            self.assertTrue(db_path.exists())
            self.assertEqual(db_path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(db_path.read_bytes()[: len(PKV_MAGIC)], PKV_MAGIC)

            # Mauvais mot de passe refusé
            with self.assertRaises(VaultError):
                b.load_all("wrong-pass")

            # Chargement initial
            entries, groups = b.load_all(pw)
            self.assertEqual(entries, [])
            self.assertEqual(groups, ["Travail", "Travail/SSH", "Web"])

            # CRUD complet + notes + TOTP
            b.add(
                pw,
                {
                    "group": "Web",
                    "title": "GitHub",
                    "username": "alice",
                    "password": "gh-secret-1",
                    "url": "https://github.com/login",
                    "notes": "compte principal",
                    "totp": "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ",
                },
            )
            entries, _ = b.load_all(pw)
            self.assertEqual(len(entries), 1)
            gh = entries[0]
            self.assertEqual(gh["notes"], "compte principal")
            self.assertEqual(generate_totp("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ", for_time=59), "287082")
            self.assertEqual(
                generate_totp("otpauth://totp/Test:alice?secret=GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ&digits=8&period=30", for_time=59),
                "94287082",
            )
            self.assertEqual(len(b.totp(pw, gh)), 6)

            # Pièces jointes chiffrées natives
            att_src = self.troot / "recovery.txt"
            att_src.write_bytes(b"backup-codes-999")
            b.import_attachment(pw, gh, att_src)
            self.assertEqual(b.list_attachments(pw, gh), ["recovery.txt"])
            att_out = self.troot / "extracted.txt"
            b.export_attachment(pw, gh, "recovery.txt", att_out)
            self.assertEqual(att_out.read_bytes(), b"backup-codes-999")

            # Édition préserve les pièces jointes + met à jour mot de passe et notes
            b.edit(pw, gh, {**gh, "password": "gh-secret-2", "notes": "modifié"})
            entries, _ = b.load_all(pw)
            self.assertEqual(entries[0]["password"], "gh-secret-2")
            self.assertEqual(entries[0]["notes"], "modifié")
            self.assertEqual(b.list_attachments(pw, entries[0]), ["recovery.txt"])

            b.remove_attachment(pw, entries[0], "recovery.txt")
            self.assertEqual(b.list_attachments(pw, entries[0]), [])

            # Groupes : création, déplacement d'entrée, déplacement de groupe, suppression
            b.mkgroup(pw, "Perso/Banque")
            b.move(pw, entries[0], "Perso/Banque")
            entries, groups = b.load_all(pw)
            self.assertEqual(entries[0]["group"], "Perso/Banque")

            new_grp = b.move_group(pw, "Perso/Banque", "Travail")
            self.assertEqual(new_grp, "Travail/Banque")
            entries, groups = b.load_all(pw)
            self.assertEqual(entries[0]["group"], "Travail/Banque")
            self.assertIn("Travail/Banque", groups)

            # Intégration directe avec le pont IPC Firefox / Zen Browser (zéro KeePass!)
            sock = self.troot / "pkv_ipc.sock"
            srv = VaultIPCServer(
                is_unlocked_fn=lambda: True,
                get_entries_fn=lambda: entries,
                socket_path=sock,
            )
            srv.start()
            try:
                res = send_ipc_request(
                    {"action": "lookup_by_username", "url": "https://github.com/login", "username": "alice"},
                    socket_path=sock,
                )
                self.assertTrue(res["ok"])
                self.assertTrue(res["exact"])
                self.assertEqual(res["credential"]["password"], "gh-secret-2")
            finally:
                srv.stop()

            # Suppression d'entrée et de dossier
            b.remove(pw, entries[0])
            entries, _ = b.load_all(pw)
            self.assertEqual(entries, [])
            b.rmgroup(pw, "Travail")
            _, groups = b.load_all(pw)
            self.assertFalse(any(g.startswith("Travail") for g in groups))

            # Vérification fichier clé optionnel sur .pkv
            kf = self.troot / "my.key"
            kf.write_bytes(b"super-random-keyfile-bytes")
            db_kf = self.troot / "with_key.pkv"
            bk = KeePassBackend(db_kf, kf)
            bk._pkv_iterations = 20_000
            bk.create_vault(pw)
            self.assertEqual(bk.load_all(pw)[0], [])
            with self.assertRaises(VaultError):
                KeePassBackend(db_kf, None).load_all(pw)

            # Vérification UI Lock screen pour nouveau .pkv (sans KeePass)
            fresh_pkv = self.troot / "brand_new.pkv"
            win = VaultWindow(db=fresh_pkv, keyfile=None, theme_engine=ThemeEngine(dry_run=True), standalone=False, enable_ipc=False)
            self.addCleanup(win.destroy)
            self.assertIn("nouveau coffre", win.lbl_db.get_text())
            self.assertTrue(win.entry_master_confirm.get_visible())
            self.assertIn("créer", win.btn_unlock.get_label())
            # Le bouton de migration .kdbx -> .pkv doit être caché sur .pkv (verrouillé OU déverrouillé)
            self.assertFalse(win.btn_migrate_pkv.get_visible())
            win._unlock_ok(pw, [], ["Web"])
            self.assertFalse(win.btn_migrate_pkv.get_visible())

    def test_kdbx_to_pkv_migration_and_contextual_button_visibility(self) -> None:
        from app.pk_vault import KeePassBackend, VaultError

        fake_kdbx = self.troot / "legacy.kdbx"
        fake_kdbx.write_bytes(b"\x03\xd9\xa2\x9aFAKEKDBX")
        dest_pkv = self.troot / "migrated.pkv"

        win = VaultWindow(
            db=fake_kdbx,
            keyfile=None,
            theme_engine=ThemeEngine(dry_run=True),
            standalone=False,
            enable_ipc=False,
        )
        self.addCleanup(win.destroy)
        win.show_all()

        # Verrouillé sur .kdbx -> bouton migrer caché
        self.assertFalse(win.btn_migrate_pkv.get_visible())

        # Déverrouillé sur .kdbx -> bouton migrer VISIBLE
        sample_entries = [
            {
                "group": "Banque",
                "title": "Compte",
                "username": "user1",
                "password": "p1",
                "url": "https://bank.example",
                "notes": "note kdbx",
                "totp": "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ",
            }
        ]
        win._unlock_ok("OldMaster!", sample_entries, ["Banque"])
        self.assertTrue(win.btn_migrate_pkv.get_visible())

        # Migration réelle vers .pkv (avec fichier clé conservé + pièce jointe mockée côté kdbx)
        src_kf = self.troot / "existing_keepass.key"
        src_kf.write_bytes(b"keepass-keyfile-secret-bytes")
        win.backend.keyfile = src_kf
        win.backend._pkv_iterations = 20_000
        win.backend.binary = "/usr/bin/fake-keepassxc-cli"

        def _fake_export(_pw, _e, name, out_path):
            Path(out_path).write_bytes(b"secret-pdf-bytes")

        with mock.patch.object(win.backend, "list_attachments", return_value=["rib.pdf"]), \
             mock.patch.object(win.backend, "export_attachment", side_effect=_fake_export):
            n_e, n_g, n_a = win.backend.migrate_kdbx_to_pkv(
                src_password="OldMaster!",
                dest_pkv=dest_pkv,
                dest_password="NewMaster!",
                dest_keyfile=src_kf,
                cached_entries=sample_entries,
                cached_groups=["Banque"],
            )
        self.assertEqual((n_e, n_g, n_a), (1, 1, 1))

        # Ouverture du .pkv migré SANS keepassxc-cli (refusé sans clé, OK avec la même clé)
        with mock.patch("app.pk_vault.shutil.which", return_value=None):
            with self.assertRaises(VaultError):
                KeePassBackend(dest_pkv, None).load_all("NewMaster!")
            nb = KeePassBackend(dest_pkv, src_kf)
            entries, groups = nb.load_all("NewMaster!")
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["password"], "p1")
            self.assertEqual(entries[0]["notes"], "note kdbx")
            self.assertEqual(groups, ["Banque"])
            self.assertEqual(nb.list_attachments("NewMaster!", entries[0]), ["rib.pdf"])
            # Refus de migrer un coffre déjà en .pkv
            with self.assertRaises(VaultError):
                nb.migrate_kdbx_to_pkv("NewMaster!", self.troot / "again.pkv")

        # Bascule vers le .pkv -> bouton migrer DISPARAÎT
        win.backend.db = dest_pkv
        win._unlock_ok("NewMaster!", entries, groups)
        self.assertFalse(win.btn_migrate_pkv.get_visible())

        # Verrouillage -> toujours caché
        win.lock()
        self.assertFalse(win.btn_migrate_pkv.get_visible())

    def test_vault_authenticated_loopback_http_bridge_security(self) -> None:
        import urllib.error
        import urllib.request

        sock = self.troot / "http_test.sock"
        tok = "a" * 64
        entries = [
            {"group": "Web", "title": "Chess", "username": "gm_alice", "password": "e4_e5_secret", "url": "https://www.chess.com/login"}
        ]
        srv = VaultIPCServer(
            is_unlocked_fn=lambda: True,
            get_entries_fn=lambda: entries,
            socket_path=sock,
            http_port=0,
            http_token=tok,
        )
        self.assertTrue(srv.start())
        self.addCleanup(srv.stop)
        self.assertIsNotNone(srv.http_port)

        url = f"http://127.0.0.1:{srv.http_port}/rpc"
        body = json.dumps({"action": "lookup_by_username", "url": "https://www.chess.com/login", "username": "gm_alice"}).encode()

        # 1. Sans jeton -> 403
        with self.assertRaises(urllib.error.HTTPError) as ctx1:
            urllib.request.urlopen(urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}))
        self.assertEqual(ctx1.exception.code, 403)

        # 2. Avec Origin web -> 403
        with self.assertRaises(urllib.error.HTTPError) as ctx2:
            urllib.request.urlopen(
                urllib.request.Request(
                    url,
                    data=body,
                    headers={"Content-Type": "application/json", "X-PK-Vault-Token": tok, "Origin": "https://evil.example"},
                )
            )
        self.assertEqual(ctx2.exception.code, 403)

        # 3. Avec jeton 256-bit valide -> 200 + mot de passe exact
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json", "X-PK-Vault-Token": tok})
        with urllib.request.urlopen(req, timeout=2) as r:
            resp = json.loads(r.read().decode())
        self.assertTrue(resp["ok"])
        self.assertTrue(resp["exact"])
        self.assertEqual(resp["credential"]["password"], "e4_e5_secret")

    def test_top_bar_geometric_center_clock_and_wallpaper_render(self) -> None:
        import importlib.util

        bar_spec = importlib.util.spec_from_file_location(
            "pk_bar_test", str(REPO_ROOT / "overlay-os" / "bar" / "pk-bar.py")
        )
        assert bar_spec and bar_spec.loader
        bar_mod = importlib.util.module_from_spec(bar_spec)
        bar_spec.loader.exec_module(bar_mod)

        te = ThemeEngine(dry_run=True)
        bar = bar_mod.RetractableTopBar(te=te, standalone=False)
        self.addCleanup(bar.destroy)
        if getattr(bar, "_timer_id", 0):
            from gi.repository import GLib
            GLib.source_remove(bar._timer_id)
            bar._timer_id = 0
        self.assertIsNotNone(bar.inner.get_center_widget(), "L'horloge de la barre supérieure doit utiliser set_center_widget()")
        # Vérifier l'absence de raccourcis d'apps en haut à gauche (uniquement bureaux 1..5)
        all_labels: list[str] = []
        def _collect_labels(w: Gtk.Widget) -> None:
            if isinstance(w, Gtk.Button) and w.get_label():
                all_labels.append(w.get_label())
            if isinstance(w, Gtk.Container):
                for ch in w.get_children():
                    _collect_labels(ch)
        _collect_labels(bar.inner)
        for removed in ("◈ HUD", "❖ HUB", "FICHIERS", "ZEN", "VAULT"):
            self.assertNotIn(removed, all_labels)

        # Vérifier la fenêtre Paramètres Ubuntu-grade + aides écrans/son
        set_spec = importlib.util.spec_from_file_location(
            "pk_settings_test", str(REPO_ROOT / "overlay-os" / "settings" / "pk-settings.py")
        )
        assert set_spec and set_spec.loader
        set_mod = importlib.util.module_from_spec(set_spec)
        set_spec.loader.exec_module(set_mod)
        swin = set_mod.SettingsWindow(theme_engine=te, standalone=False, initial_page="sound")
        self.addCleanup(swin.destroy)
        swin.show_all()
        smw, _snw = swin.get_preferred_width()
        self.assertLessEqual(smw, 780)
        self.assertEqual(swin.stack.get_visible_child_name(), "sound")

        from app.pk_sysutils import apply_display_config, save_audio_settings, get_audio_settings
        ok_d, _msg_d = apply_display_config("mirror", "eDP-1", "HDMI-A-1", cfg_path=self.troot / "mons.json")
        self.assertTrue(ok_d)
        acfg = save_audio_settings(overamplification=True, balance=-0.3, cfg_path=self.troot / "aud.json")
        self.assertTrue(acfg["overamplification"])
        self.assertAlmostEqual(get_audio_settings(cfg_path=self.troot / "aud.json")["balance"], -0.3)

        wall_spec = importlib.util.spec_from_file_location(
            "pk_wall_test", str(REPO_ROOT / "overlay-os" / "wallpaper" / "pk-wall.py")
        )
        assert wall_spec and wall_spec.loader
        wall_mod = importlib.util.module_from_spec(wall_spec)
        wall_spec.loader.exec_module(wall_mod)
        out_png = self.troot / "wall_test.png"
        wall_mod.render_wallpaper(out_png, mode="wireframe", width=640, height=360)
        self.assertTrue(out_png.is_file() and out_png.stat().st_size > 200)

    def test_dedicated_notification_banner_ipc_and_center(self) -> None:
        import importlib.util
        import stat
        from app.pk_sysutils import get_dnd_state, toggle_dnd

        nspec = importlib.util.spec_from_file_location(
            "pk_notify_test", str(REPO_ROOT / "overlay-os" / "notify" / "pk-notify.py")
        )
        assert nspec and nspec.loader
        nmod = importlib.util.module_from_spec(nspec)
        nspec.loader.exec_module(nmod)

        state_file = self.troot / "notify_state.json"
        sock_file = self.troot / "notify_test.sock"

        store = nmod.NotificationStore(max_visible=3, max_history=20, state_path=state_file, persist=True)
        n1, show1 = store.push("Mise à jour", "Composants prêts", app_name="Store", urgency="normal", timeout_ms=4000)
        self.assertTrue(show1)
        self.assertEqual(n1["id"], 1)

        # Remplacement en place via replaces_id
        n1_upd, show1_upd = store.push("Mise à jour 100%", "Terminé", app_name="Store", replaces_id=1)
        self.assertTrue(show1_upd)
        self.assertEqual(n1_upd["id"], 1)
        self.assertEqual(len(store.history_items()), 1)

        # Plafond max_visible = 3 sur les bandeaux actifs (l'historique conserve tout)
        for i in range(4):
            store.push(f"Alerte {i}", f"Détail {i}", urgency="low")
        self.assertEqual(len(store.active_items()), 3)
        self.assertEqual(len(store.history_items()), 5)

        # Mode Ne Pas Déranger : normal/low masqués en bannière mais conservés dans l'historique, critical toujours visible
        store.dismiss_all()
        self.assertTrue(store.set_dnd(True))
        _, show_low = store.push("Info discrète", "Silencieuse", urgency="low")
        _, show_crit = store.push("Batterie 3%", "Branche le chargeur", urgency="critical")
        self.assertFalse(show_low)
        self.assertTrue(show_crit)
        self.assertEqual(len(store.active_items()), 1)
        self.assertEqual(store.active_items()[0]["urgency"], "critical")

        # Serveur IPC propriétaire-uniquement + intégration pk_sysutils.get_dnd_state / toggle_dnd
        srv = nmod.NotifyIPCServer(store, socket_path=sock_file)
        self.assertTrue(srv.start())
        self.addCleanup(srv.stop)
        self.assertEqual(stat.S_IMODE(sock_file.stat().st_mode), 0o600)

        with mock.patch.dict(os.environ, {"PROJECT_K_NOTIFY_SOCK": str(sock_file)}):
            self.assertTrue(get_dnd_state())
            self.assertFalse(toggle_dnd())
            self.assertFalse(get_dnd_state())

            res = nmod.send_notify_ipc(
                {"action": "notify", "summary": "USB Synced", "body": "0 diff", "app_name": "Project_K", "urgency": "normal"},
                socket_path=sock_file,
            )
            self.assertTrue(res["ok"])
            self.assertTrue(res["shown"])
            st = nmod.send_notify_ipc({"action": "status"}, socket_path=sock_file)
            self.assertGreaterEqual(st["history_count"], 8)

        # Persistance sur disque
        reloaded = nmod.NotificationStore(state_path=state_file, persist=True)
        self.assertFalse(reloaded.dnd)
        self.assertEqual(reloaded.status()["history_count"], st["history_count"])

        # Fenêtres GTK dédiées (bannière + centre) synchronisées à ThemeEngine
        te = ThemeEngine(dry_run=True)
        bwin = nmod.NotificationBannerWindow(store, theme_engine=te, exit_when_empty=False)
        self.addCleanup(bwin.destroy)
        cwin = nmod.NotificationCenterWindow(store, theme_engine=te, standalone=False)
        self.addCleanup(cwin.destroy)
        self.assertTrue(bwin.get_visible())
        cwin.refresh()
        self.assertIn("NOTIFICATIONS", cwin.lbl_title.get_text())
        store.dismiss_all()
        bwin.sync_from_store()
        self.assertFalse(bwin.get_visible())

    def test_cyberpunk_ai_agent_os_tools_and_window_switcher(self) -> None:
        import importlib.util
        import urllib.request
        from app.storage_engine import StorageEngine

        te = ThemeEngine(dry_run=True)
        se = StorageEngine(config_path=te.config_path)
        ag = ProjectKAIAgent(te, se)

        # 1. Écriture de fichier, copie/collage et presse-papier (mocké)
        note_p = self.troot / "comp" / "cyber_note.md"
        note_p.parent.mkdir(parents=True, exist_ok=True)
        wr = ag.execute_tool("write_file", {"path": str(note_p), "content": "edgerunner ok\n"})
        self.assertTrue(wr["ok"])
        self.assertEqual(note_p.read_text(encoding="utf-8"), "edgerunner ok\n")

        dest_dir = self.troot / "copie_dir"
        cp = ag.execute_tool("copy_file", {"src": str(note_p), "dest": str(dest_dir)})
        self.assertTrue(cp["ok"])
        self.assertTrue((dest_dir / "cyber_note.md").is_file())

        with mock.patch("app.ai_agent.subprocess.run", return_value=subprocess.CompletedProcess(["wl-copy"], 0)):
            with mock.patch("app.ai_agent.shutil.which", side_effect=lambda x: "/usr/bin/wl-copy" if x == "wl-copy" else None):
                with mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-1"}):
                    clip_res = ag.execute_tool("clipboard_copy", {"text": "netrunner"})
                    self.assertTrue(clip_res["ok"])

        # 2. Vérification clé Google AI Studio & process_chat avec [PK_ACTION] (Interactions API v1)
        fake_resp = mock.MagicMock()
        fake_resp.read.return_value = json.dumps({"displayName": "Gemini Helium"}).encode("utf-8")
        fake_resp.__enter__.return_value = fake_resp
        with mock.patch.object(urllib.request, "urlopen", return_value=fake_resp) as m_ver:
            ok_k, msg_k = ProjectKAIAgent.verify_gemini_key("AIza-fake-test-key", model="gemini-helium")
            self.assertTrue(ok_k)
            self.assertIn("Gemini Helium", msg_k)
            v_req = m_ver.call_args.args[0]
            self.assertNotIn("?key=", v_req.full_url)
            self.assertEqual(v_req.get_header("X-goog-api-key"), "AIza-fake-test-key")

        ag.set_provider("gemini", model="gemini-helium", api_key="AIza-fake-test-key")
        fake_chat_resp = mock.MagicMock()
        fake_chat_resp.read.return_value = json.dumps(
            {
                "id": "int_chat_1",
                "status": "completed",
                "steps": [
                    {
                        "type": "model_output",
                        "content": [
                            {
                                "type": "text",
                                "text": 'Fichier mis à jour.\n[PK_ACTION:{"tool":"write_file","params":{"path":"'
                                + str(note_p)
                                + '","content":"maj gemini\\n"}}]',
                            }
                        ],
                    }
                ],
            }
        ).encode("utf-8")
        fake_chat_resp.__enter__.return_value = fake_chat_resp
        with mock.patch.object(urllib.request, "urlopen", return_value=fake_chat_resp) as m_chat:
            chat_res = ag.process_chat("Mets à jour cyber_note.md", history=[{"role": "user", "text": "salut"}])
            self.assertTrue(chat_res["ok"])
            self.assertEqual(note_p.read_text(encoding="utf-8"), "maj gemini\n")
            c_req = m_chat.call_args.args[0]
            self.assertTrue(c_req.full_url.endswith("/v1/interactions"))
            self.assertEqual(c_req.get_header("X-goog-api-key"), "AIza-fake-test-key")
            c_body = json.loads(c_req.data.decode("utf-8"))
            self.assertEqual(c_body["model"], "gemini-helium")
            self.assertNotIn("temperature", c_body)
            self.assertNotIn("generationConfig", c_body)
            self.assertIsInstance(c_body["input"], list)
            self.assertEqual(c_body["input"][-1]["type"], "user_input")

        # 3. Sélecteur de fenêtres pk-switch (Super = bureau actuel, Super+Tab = tous bureaux)
        sw_spec = importlib.util.spec_from_file_location(
            "pk_switch_test", str(REPO_ROOT / "overlay-os" / "switcher" / "pk-switch.py")
        )
        assert sw_spec and sw_spec.loader
        sw_mod = importlib.util.module_from_spec(sw_spec)
        sw_spec.loader.exec_module(sw_mod)

        fake_clients = [
            {"address": "0x1", "title": "Terminal", "class": "kitty", "workspace": {"id": 1, "name": "1"}, "focusHistoryID": 0, "mapped": True},
            {"address": "0x2", "title": "Zen Browser", "class": "zen", "workspace": {"id": 3, "name": "3"}, "focusHistoryID": 1, "mapped": True},
            {"address": "0x3", "title": "Notes", "class": "pk_notes.py", "workspace": {"id": 1, "name": "1"}, "focusHistoryID": 2, "mapped": True},
        ]
        _, ws_only = sw_mod.collect_switch_clients(fake_clients, active_ws_id=1, scope="workspace")
        _, all_ws = sw_mod.collect_switch_clients(fake_clients, active_ws_id=1, scope="all")
        self.assertEqual([w["title"] for w in ws_only], ["Terminal", "Notes"])
        self.assertEqual([w["title"] for w in all_ws], ["Terminal", "Zen Browser", "Notes"])

        self.assertEqual(sw_mod.step_index(0, 3, 1), 1)
        self.assertEqual(sw_mod.step_index(0, 3, -1), 2)
        with tempfile.TemporaryDirectory() as tmp_sock_dir:
            import threading
            sock_path = Path(tmp_sock_dir) / "switch.sock"
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(str(sock_path))
            srv.listen(2)
            recvd: list[bytes] = []

            def _srv() -> None:
                conn, _ = srv.accept()
                with conn:
                    recvd.append(conn.recv(64))
                    conn.sendall(b"ok\n")

            t_srv = threading.Thread(target=_srv, daemon=True)
            t_srv.start()
            try:
                ok_ipc = sw_mod.send_switch_ipc("next", socket_path=sock_path)
                self.assertTrue(ok_ipc)
                t_srv.join(timeout=1.0)
                self.assertEqual(recvd, [b"next\n"])
            finally:
                srv.close()
        bar_spec = importlib.util.spec_from_file_location("pk_bar_test", REPO_ROOT / "overlay-os" / "bar" / "pk-bar.py")
        bar_mod = importlib.util.module_from_spec(bar_spec)
        bar_spec.loader.exec_module(bar_mod)
        self.assertEqual(bar_mod.parse_hypr_ws_event("workspacev2>>3,work"), 3)
        self.assertEqual(bar_mod.parse_hypr_ws_event("workspace>>2"), 2)
        self.assertIsNone(bar_mod.parse_hypr_ws_event("openwindow>>0x1,1,kitty,term"))
        with mock.patch.object(sw_mod, "_hypr_dispatch", return_value=True) as m_disp:
            ok_focus = sw_mod.focus_window_entry(all_ws[1], active_ws_id=1)
            self.assertTrue(ok_focus)
            dispatched = m_disp.call_args.args[0]
            self.assertIn("dispatch workspace 3", dispatched)
            self.assertIn("dispatch focuswindow address:0x2", dispatched)
            self.assertIn("dispatch alterzorder top,address:0x2", dispatched)

        self.assertEqual(sw_mod._to_hypr_lua_dispatch("dispatch workspace 3"), "dispatch hl.dsp.focus({ workspace = 3 })")
        self.assertEqual(
            sw_mod._to_hypr_lua_dispatch("dispatch focuswindow address:0x2"),
            'dispatch hl.dsp.focus({ window = "address:0x2" })',
        )
        self.assertEqual(
            sw_mod._to_hypr_lua_dispatch("dispatch alterzorder top,address:0x2"),
            'dispatch hl.dsp.window.alter_zorder({ mode = "top", window = "address:0x2" })',
        )
        self.assertEqual(sw_mod._to_hypr_lua_dispatch("dispatch bringactivetotop"), "dispatch hl.dsp.window.bring_to_top()")
        with tempfile.TemporaryDirectory() as tmp_hypr_dir:
            hypr_sock = Path(tmp_hypr_dir) / ".socket.sock"
            hsrv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            hsrv.bind(str(hypr_sock))
            hsrv.listen(5)
            seen_cmds: list[str] = []

            def _hsrv() -> None:
                for _ in range(3):
                    conn, _ = hsrv.accept()
                    with conn:
                        msg = conn.recv(4096).decode("utf-8", errors="ignore")
                        seen_cmds.append(msg)
                        if msg.startswith("[[BATCH]]") or "focuswindow" in msg:
                            conn.sendall(b"error: 3 dispatch in lua expects hl.dispatch\n")
                        else:
                            conn.sendall(b"ok\n")

            th = threading.Thread(target=_hsrv, daemon=True)
            th.start()
            try:
                with mock.patch.object(sw_mod, "_hypr_socket_path", return_value=hypr_sock):
                    ok_fb = sw_mod._hypr_dispatch(
                        ["dispatch focuswindow address:0x2", "dispatch bringactivetotop"]
                    )
                    self.assertTrue(ok_fb)
                th.join(timeout=1.0)
                self.assertTrue(any("hl.dsp.focus" in s for s in seen_cmds), seen_cmds)
                self.assertTrue(any("hl.dsp.window.bring_to_top()" in s for s in seen_cmds), seen_cmds)
            finally:
                hsrv.close()

        from app.pk_agent import AgentWindow

        ag_win = AgentWindow(theme_engine=te, storage_engine=se, ai_agent=ag, standalone=False)
        self.addCleanup(ag_win.destroy)
        self.assertEqual(ag_win.view_stack.get_visible_child_name(), "chat")
        ag_win.open_connect_dialog()
        self.assertEqual(ag_win.view_stack.get_visible_child_name(), "connect")
        ag_win._toggle_connect_view()
        self.assertEqual(ag_win.view_stack.get_visible_child_name(), "chat")

        # 4. Détection matérielle universelle unique (pk-hw.py) & provider compte Google (`agy`)
        hw_spec = importlib.util.spec_from_file_location("pk_hw_test", str(REPO_ROOT / "overlay-os" / "scripts" / "pk-hw.py"))
        assert hw_spec and hw_spec.loader
        hw_mod = importlib.util.module_from_spec(hw_spec)
        hw_spec.loader.exec_module(hw_mod)
        with tempfile.TemporaryDirectory() as hw_dir:
            hp = Path(hw_dir)
            tp_in = hp / "input" / "event6" / "device"
            tp_in.mkdir(parents=True)
            (tp_in / "name").write_text("ASUP1411:00 093A:200B Touchpad\n", encoding="utf-8")
            det = hw_mod.detect_hardware(sys_input_root=hp / "input", dmi_root=hp, hypr_mice=[])
            self.assertEqual(det["touchpad_slugs"], ["asup1411:00-093a:200b-touchpad"])
            prof_p = hp / "hw_profile.json"
            hw_mod._save_profile(prof_p, det)
            toggled = hw_mod.set_touchpad_enabled(None, profile_path=prof_p, dry_run=True)
            self.assertFalse(toggled["enabled"])

        ag.set_provider("agy", model="gemini-4-carbon-medium")
        with mock.patch.object(ag, "_query_agy_cli", return_value=(True, "ok google account [PK_ACTION:{\"tool\":\"get_status\",\"params\":{}}]")):
            agy_res = ag.process_chat("Donne mon statut OS", history=[])
            self.assertTrue(agy_res["ok"])
            self.assertIn("[get_status]", agy_res["reply"])

        # 5. Super+Tab hold lock & release-commit (pk-switch.py)
        self.assertIs(sw_mod.parse_hypr_bool("true\n"), True)
        self.assertIs(sw_mod.parse_hypr_bool("false"), False)
        self.assertIsNone(sw_mod.parse_hypr_bool("error: 3"))

        with tempfile.TemporaryDirectory() as tmp_rel:
            import threading
            rel_dir = Path(tmp_rel)
            ts_path = rel_dir / "switch.last_release_ts"
            sw_mod._record_release_ts(ts_path)
            self.assertTrue(sw_mod._recent_super_tab_release(0.5, ts_path))

            hypr_repl_sock = rel_dir / ".hypr.sock"
            hs = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            hs.bind(str(hypr_repl_sock))
            hs.listen(4)

            def _repl_srv() -> None:
                for val in (b"true", b"false"):
                    c_s, _ = hs.accept()
                    with c_s:
                        _ = c_s.recv(512)
                        c_s.sendall(val)

            t_r = threading.Thread(target=_repl_srv, daemon=True)
            t_r.start()
            try:
                self.assertIs(sw_mod.is_modifier_held("all", sock_path=hypr_repl_sock), True)
                self.assertIs(sw_mod.is_modifier_held("all", sock_path=hypr_repl_sock), False)
                t_r.join(timeout=1.0)
            finally:
                hs.close()

            sw_sock = rel_dir / "switch.sock"
            ss = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            ss.bind(str(sw_sock))
            ss.listen(2)
            cmds_seen: list[bytes] = []

            def _sw_accept() -> None:
                conn, _ = ss.accept()
                with conn:
                    cmds_seen.append(conn.recv(64))
                    conn.sendall(b"OK\n")

            tsw = threading.Thread(target=_sw_accept, daemon=True)
            tsw.start()
            try:
                with mock.patch.dict(os.environ, {"PROJECT_K_SWITCH_SOCK": str(sw_sock), "XDG_RUNTIME_DIR": str(rel_dir)}):
                    self.assertEqual(sw_mod.main(["--super-release"]), 0)
                    tsw.join(timeout=1.0)
                    self.assertEqual(cmds_seen, [b"super_release\n"])
                    # Sans overlay actif mais dans la fenêtre de grâce post-relâchement, ne rouvre pas la grille bureau
                    sw_sock.unlink(missing_ok=True)
                    (rel_dir / "project_k").mkdir(parents=True, exist_ok=True)
                    sw_mod._record_release_ts(rel_dir / "project_k" / "switch.last_release_ts")
                    with mock.patch.object(sw_mod, "launch_switcher_ui", return_value=99) as m_ui:
                        self.assertEqual(sw_mod.main(["--super-release"]), 0)
                        m_ui.assert_not_called()
            finally:
                ss.close()

        # 6. Agent IA : réponse hors-ligne propre, contrôle fenêtres (`ferme zen`), thème cosmic, et barre OAuth démasquée
        ag.set_provider("gemini", model="gemini-helium", api_key="")
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "", "GOOGLE_API_KEY": ""}, clear=False):
            offline = ag.process_chat("Explique brièvement", history=[])
            self.assertNotIn("Tu es l'Agent IA central", offline["reply"])

        fake_win_list = [
            {"address": "0xzen1", "title": "Zen Browser", "class": "zen", "initialClass": "zen", "ws_id": 1, "focus_hist": 0}
        ]
        with mock.patch("app.ai_agent._list_open_windows", return_value=fake_win_list), \
             mock.patch("app.ai_agent._hypr_dispatch_lua", return_value=True) as m_close:
            res_close = ag.process_chat("ferme zen", history=[])
            self.assertTrue(res_close["ok"])
            m_close.assert_called_once()
            self.assertIn("address:0xzen1", m_close.call_args.args[0][0])

        res_th = ag.process_chat("passe en thème cosmic", history=[])
        self.assertTrue(res_th["ok"])
        self.assertEqual(te.get_active_theme()["id"], "cosmic-telemetry")

        ag_win.open_connect_dialog()
        ag_win._agy_code_row.set_no_show_all(False)
        ag_win._agy_code_row.show_all()
        self.assertFalse(ag_win._agy_code_row.get_no_show_all())
        self.assertTrue(ag_win._agy_code_row.get_visible())

        # 7. Finder IA : découverte AUR/GitHub (LiMusic), récupération IA post-échec, et touche Entrée
        import app.pk_store as pk_store_mod

        fake_aur_json = {
            "results": [
                {"Name": "limusic-bin", "Description": "Native desktop YouTube Music client", "NumVotes": 42, "URL": "https://github.com/SimoHypers/limusic"}
            ]
        }
        fake_gh_search = {"items": [{"full_name": "SimoHypers/limusic", "name": "limusic", "stargazers_count": 2500, "html_url": "https://github.com/SimoHypers/limusic", "description": "YouTube Music client"}]}
        fake_gh_rel = {"assets": [{"name": "limusic-x86_64.AppImage", "browser_download_url": "https://example.org/limusic.AppImage"}]}

        def _fake_get_json(url: str, timeout: float = 4.0):
            if "aur.archlinux.org" in url:
                return fake_aur_json
            if "api.github.com/search" in url:
                return fake_gh_search
            if "releases/latest" in url:
                return fake_gh_rel
            return {}

        with mock.patch.object(pk_store_mod, "_http_get_json", side_effect=_fake_get_json):
            aur_hits = pk_store_mod._search_aur_rpc("limusic")
            gh_hits = pk_store_mod._search_github_releases("limusic")
            self.assertEqual(aur_hits[0]["aur"], "limusic-bin")
            self.assertEqual(gh_hits[0]["appimage_url"], "https://example.org/limusic.AppImage")
            merged_li = pk_store_mod._merge_app_items([], aur_hits + gh_hits)
            self.assertEqual(len(merged_li), 1)
            bk_no_yay = {"pacman": True, "yay": False, "paru": False, "apt": False, "dnf": False, "flatpak": True, "snap": False, "primary": "pacman"}
            li_methods = pk_store_mod.get_install_methods(merged_li[0], bk_no_yay)
            li_ids = [m["id"] for m in li_methods]
            self.assertIn("aur_makepkg", li_ids)
            self.assertIn("appimage", li_ids)

        rec_res = pk_store_mod.recover_install_methods_with_ai("steam", ["sudo", "pacman", "-S", "steam"], "target not found", {"pacman": True, "yay": False, "paru": False, "apt": False, "dnf": False, "flatpak": True, "snap": False, "primary": "pacman"}, use_network_ai=False)
        self.assertTrue(rec_res["recovered"])
        self.assertTrue(any(it.get("flatpak") == "com.valvesoftware.Steam" for it in rec_res["items"]))

        swin = pk_store_mod.StoreWindow(theme_engine=te, standalone=False)
        self.addCleanup(swin.destroy)
        swin.entry_q.set_text("blender")
        with mock.patch.object(swin, "_run_search") as m_search:
            ev_enter = mock.MagicMock()
            ev_enter.keyval = Gdk.KEY_Return
            ev_enter.state = 0
            self.assertTrue(swin._on_base_key_press(swin, ev_enter))
            m_search.assert_called_once_with("blender")

        with mock.patch.object(pk_store_mod.shutil, "which", return_value="/usr/bin/flatpak"), \
             mock.patch.object(pk_store_mod.subprocess, "run") as m_fp_run:
            m_fp_run.return_value = mock.MagicMock(returncode=0, stdout="flathub\n")
            pre_fp = swin._preflight_install_cmd(["flatpak", "install", "-y", "flathub", "com.valvesoftware.Steam"])
            self.assertEqual(
                pre_fp,
                ["flatpak", "install", "--user", "--noninteractive", "-y", "flathub", "com.valvesoftware.Steam"],
            )

        # 8. Fond d'écran Cosmic Telemetry + détection résolution exacte (anti-rognage)
        wall_spec = importlib.util.spec_from_file_location("pk_wall_cosmic", str(REPO_ROOT / "overlay-os" / "wallpaper" / "pk-wall.py"))
        assert wall_spec and wall_spec.loader
        wall_mod = importlib.util.module_from_spec(wall_spec)
        wall_spec.loader.exec_module(wall_mod)
        cosmic_png = self.troot / "cosmic_wall.png"
        wall_mod.render_wallpaper(cosmic_png, mode="cosmic", width=1440, height=900)
        self.assertTrue(cosmic_png.is_file() and cosmic_png.stat().st_size > 500)
        import struct
        png_hdr = cosmic_png.read_bytes()[:24]
        self.assertEqual(struct.unpack(">II", png_hdr[16:24]), (1440, 900))
        with mock.patch.dict(os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": "", "WAYLAND_DISPLAY": "wayland-1", "DISPLAY": ""}), \
             mock.patch.object(wall_mod.shutil, "which", return_value="/usr/bin/hyprctl"), \
             mock.patch.object(wall_mod.subprocess, "run", return_value=mock.MagicMock(returncode=0, stdout='[{"width":1440,"height":900,"focused":true,"transform":0}]')):
            self.assertEqual(wall_mod.detect_monitor_resolution(), (1440, 900))

        # 9. Modèles dynamiques IA, filtre agy, sélecteur HUD sans ComboBox, et module vocal
        with mock.patch.dict(os.environ, {"PROJECT_K_DRY_RUN": "0"}), \
             mock.patch.object(ag, "find_agy_bin", return_value="/usr/local/bin/agy"), \
             mock.patch("app.ai_agent.subprocess.run", return_value=mock.MagicMock(
                 returncode=0,
                 stdout="Fetching available models...\ngemini-4-carbon-medium\tGemini 4 Carbon (Medium)\nclaude-sonnet-5-5-medium\tClaude Sonnet 5.5 (Medium)\n",
                 stderr="",
             )):
            agy_models = ag.list_available_models("agy")
            self.assertEqual([m["id"] for m in agy_models], ["gemini-4-carbon-medium", "claude-sonnet-5-5-medium"])

        self.assertEqual([m["id"] for m in ag.list_available_models("gemini")][:2], ["gemini-helium", "gemini-4-neon"])
        self.assertEqual(ag._normalize_gemini_model("gemini-2.5-flash"), "gemini-helium")
        self.assertFalse(ag._is_valid_agy_model("gemini-helium"))
        with mock.patch.object(ag, "find_agy_bin", return_value="/usr/local/bin/agy"), \
             mock.patch("app.ai_agent.subprocess.run") as m_agy_sub:
            m_agy_sub.return_value = mock.MagicMock(returncode=0, stdout="OK_NO_INVALID_MODEL", stderr="")
            ok_q, txt_q = ag._query_agy_cli("salut", model="gemini-helium")
            self.assertTrue(ok_q and txt_q == "OK_NO_INVALID_MODEL")
            called_cmd = m_agy_sub.call_args.args[0]
            self.assertNotIn("--model", called_cmd)
            self.assertIn("--disable-slash-commands", called_cmd)

            m_agy_sub.reset_mock()
            m_agy_sub.side_effect = [
                mock.MagicMock(returncode=1, stdout="", stderr="error: invalid model selection"),
                mock.MagicMock(returncode=0, stdout="RETRY_OK", stderr=""),
            ]
            ok_r, txt_r = ag._query_agy_cli("salut", model="claude-sonnet-5-5-medium")
            self.assertTrue(ok_r and txt_r == "RETRY_OK")
            self.assertEqual(m_agy_sub.call_count, 2)

        self.assertFalse(hasattr(ag_win, "combo_quick_model"))
        self.assertIsNotNone(ag_win.btn_voice)
        ag_win.open_models_dialog("agy")
        self.assertEqual(ag_win.view_stack.get_visible_child_name(), "models")
        ag_win.select_model("agy", "claude-sonnet-5-5-medium")
        self.assertEqual(ag.get_ai_config()["provider"], "agy")
        self.assertEqual(ag.get_ai_config()["model"], "claude-sonnet-5-5-medium")
        self.assertEqual(ag_win.view_stack.get_visible_child_name(), "chat")

        # Vérifie que _launch_agy_login n'est pas bloqué si la ligne prompt OAuth n'a pas de \n final
        import threading
        import app.pk_agent as pk_agent_mod
        rfd, wfd = os.pipe()
        rfile = os.fdopen(rfd, "r", encoding="utf-8")
        os.write(wfd, b"  https://accounts.google.com/o/oauth2/auth?state=xyz\nPaste authorization code: ")
        fake_proc = mock.MagicMock()
        fake_proc.stdout = rfile
        fake_proc.stdin = mock.MagicMock()
        fake_proc.poll.return_value = None
        opened_urls: list[str] = []
        done_ev = threading.Event()
        ag_win.open_connect_dialog(0)
        with mock.patch.dict(os.environ, {"PROJECT_K_DRY_RUN": "0"}), \
             mock.patch.object(pk_agent_mod.ProjectKAIAgent, "find_agy_bin", return_value="/usr/local/bin/agy"), \
             mock.patch.object(pk_agent_mod.subprocess, "Popen", return_value=fake_proc), \
             mock.patch.object(pk_agent_mod, "open_browser_url", side_effect=lambda u: (opened_urls.append(u), done_ev.set(), True)[2]), \
             mock.patch.object(pk_agent_mod.GLib, "idle_add", side_effect=lambda fn, *a: (fn(*a), 0)[1]):
            ag_win._btn_g_login.clicked()
            self.assertTrue(done_ev.wait(timeout=1.5), "OAuth readline deadlocked before opening URL")
            self.assertEqual(opened_urls, ["https://accounts.google.com/o/oauth2/auth?state=xyz"])
        try:
            rfile.close()
        except Exception:
            pass
        try:
            os.close(wfd)
        except Exception:
            pass

        # Tests pk_voice.py (RMS, header WAV RIFF, TTS sanitize, cascade transcribe_audio)
        import io
        import wave
        import app.pk_voice as pk_voice_mod

        self.assertEqual(pk_voice_mod.compute_pcm16_rms(b"\x00\x00" * 50), 0.0)
        loud_pcm = struct.pack("<h", 16384) * 50
        self.assertGreater(pk_voice_mod.compute_pcm16_rms(loud_pcm), 0.4)
        buf_w = io.BytesIO()
        with wave.open(buf_w, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(loud_pcm)
        self.assertEqual(pk_voice_mod.strip_wav_header(buf_w.getvalue()), loud_pcm)
        cleaned_tts = pk_voice_mod.clean_text_for_tts("◈ Résultat **OK** https://example.org [PK_ACTION:{\"tool\":\"a\"}]")
        self.assertIn("Résultat", cleaned_tts)
        self.assertNotIn("https://", cleaned_tts)

        wav_tmp = self.troot / "sample_voice.wav"
        wav_tmp.write_bytes(buf_w.getvalue())
        with mock.patch.object(pk_voice_mod, "_transcribe_vosk", return_value="ferme zen"):
            ok_v, txt_v, eng_v = pk_voice_mod.transcribe_audio(wav_tmp, ai_agent=ag)
            self.assertTrue(ok_v)
            self.assertEqual((txt_v, eng_v), ("ferme zen", "vosk"))
        ag.set_provider("gemini", model="gemini-helium", api_key="AIza-fake")
        with mock.patch.object(pk_voice_mod, "_transcribe_vosk", return_value=None), \
             mock.patch.object(pk_voice_mod, "_transcribe_whisper", return_value=None), \
             mock.patch.object(pk_voice_mod, "_transcribe_gemini", return_value=(True, "ouvre perf")):
            ok_g, txt_g, eng_g = pk_voice_mod.transcribe_audio(wav_tmp, ai_agent=ag)
            self.assertTrue(ok_g)
            self.assertEqual((txt_g, eng_g), ("ouvre perf", "gemini"))

    def test_cyber_overhaul_widgets_themes_workspaces_power_voice_store(self) -> None:
        import importlib.util
        import json
        import os
        from unittest import mock

        # 1. CyberWidgets (CyberSwitch, SegmentedSlider, TacticalCalendar, SecondBrainCanvas)
        import app.pk_widgets as pkw

        sw = pkw.CyberSwitch(active=False)
        toggled_vals = []
        sw.connect_toggled(lambda _w, *_a: toggled_vals.append(sw.get_active()))
        sw.set_active(True)
        self.assertTrue(sw.get_active())
        self.assertEqual(toggled_vals, [True])

        sl = pkw.SegmentedSlider(min_val=0, max_val=100, step=5, value=25)
        changed_vals = []
        sl.connect_changed(lambda _w, *_a: changed_vals.append(sl.get_value()))
        sl.set_range(0, 150)
        sl.set_value(120, emit=True)
        self.assertEqual(sl.get_value(), 120.0)
        self.assertEqual(changed_vals, [120.0])

        cal = pkw.TacticalCalendar()
        cal.select_month(11, 2026)
        cal.select_day(19)
        cal.mark_day(25)
        self.assertEqual(cal.get_date(), (2026, 11, 19))
        cal.clear_marks()

        sb = pkw.SecondBrainCanvas()
        sb.set_theme_colors("#00f0ff", "#ff4b2b")
        sb.set_working(True, active_node="AGENT", status="TEST")
        sb.set_working(False)

        # 2. ThemeEngine : monochrome+accent, topbar fine, scrollbar furtive, hyprlock opaque
        from app.theme_engine import ThemeEngine

        exp_root = self.troot / "exp_overhaul"
        te = ThemeEngine(
            config_path=self.troot / "cfg_overhaul.json",
            themes_dir=REPO_ROOT / "themes",
            export_root=exp_root,
            dry_run=True,
        )
        te.set_accent_color("#ff4b2b", secondary="#00f0ff")
        self.assertEqual(te.get_accent_color().lower(), "#ff4b2b")
        css = te.build_gtk_css()
        self.assertIn("min-height: 24px;", css)
        self.assertIn("scrollbar", css)
        lock_conf = (exp_root / "overlay-os" / "lock" / "hyprlock-colors.conf").read_text(encoding="utf-8")
        self.assertRegex(lock_conf, r"\$pk_bg\s*=\s*rgb\(")
        self.assertRegex(lock_conf, r"\$pk_panel\s*=\s*rgb\(")
        kitty_conf = (exp_root / "overlay-os" / "kitty" / "kitty.conf").read_text(encoding="utf-8")
        self.assertIn("dynamic_background_opacity yes", kitty_conf)

        # 3. pk-bar : <=5 bureaux numérotés, >5 mode compact_dots
        bar_spec = importlib.util.spec_from_file_location(
            "pk_bar_test_mod", str(REPO_ROOT / "overlay-os" / "bar" / "pk-bar.py")
        )
        assert bar_spec and bar_spec.loader
        pk_bar_mod = importlib.util.module_from_spec(bar_spec)
        bar_spec.loader.exec_module(pk_bar_mod)
        mode_s, ids_s = pk_bar_mod.compute_workspace_strip_spec(2, [1, 2, 3])
        self.assertEqual(mode_s, "numbered")
        self.assertEqual(ids_s, [1, 2, 3])
        mode_d, ids_d = pk_bar_mod.compute_workspace_strip_spec(8, [1, 2, 3, 4, 5, 8])
        self.assertEqual(mode_d, "compact_dots")
        self.assertIn(8, ids_d)

        # 4. pk_sysutils : power profiles persistés, luminosité logicielle, keybindings isolés
        import app.pk_sysutils as pksu

        pp_file = self.troot / "power_profile.json"
        sb_file = self.troot / "soft_brightness"
        kb_file = self.troot / "keybindings.json"
        hb_dir = self.troot / "hypr_binds"
        with mock.patch.dict(
            os.environ,
            {
                "PROJECT_K_DRY_RUN": "1",
                "PROJECT_K_POWER_PROFILE_PATH": str(pp_file),
                "PROJECT_K_KEYBINDS_PATH": str(kb_file),
            },
            clear=False,
        ), mock.patch.object(pksu, "_soft_brightness_path", return_value=sb_file):
            ok_p, msg_p = pksu.set_power_profile("performance")
            self.assertTrue(ok_p)
            self.assertIn("Performance", msg_p)
            self.assertEqual(pksu.get_power_profile()["active"], "performance")

            real_path = pksu.Path

            def _fake_path(arg):
                if str(arg) == "/sys/class/backlight":
                    return self.troot / "no_backlight_here"
                return real_path(arg)

            with mock.patch.object(pksu, "Path", side_effect=_fake_path):
                self.assertTrue(pksu.set_brightness(60, absolute=True))
                self.assertEqual(pksu.get_brightness()["percent"], 60)
                self.assertTrue(pksu.set_brightness(-15, absolute=False))
                self.assertEqual(pksu.get_brightness()["percent"], 45)
                self.assertTrue(pksu.set_brightness(5, absolute=True))
                self.assertEqual(pksu.get_brightness()["percent"], 20)

            with mock.patch.object(pksu, "write_hypr_user_binds") as m_write:
                ok_k, _ = pksu.save_custom_keybindings({"terminal": "SUPER + Return"})
                self.assertTrue(ok_k)
                m_write.assert_called_once()
            loaded = {r["id"]: r["keys"] for r in pksu.load_custom_keybindings()}
            self.assertEqual(loaded["terminal"], "SUPER + Return")
            out_lua = pksu.write_hypr_user_binds({"terminal": "SUPER + Return"}, out_dir=hb_dir)
            self.assertTrue(out_lua.exists())
            self.assertTrue((hb_dir / "hyprland-user-binds.conf").exists())
            self.assertIn("Return", (hb_dir / "hyprland-user-binds.conf").read_text(encoding="utf-8"))

        # 5. ai_agent (Neon par défaut + Super Swarm éco), pk_store (Steam instantané), pk_voice (on_done)
        from app.ai_agent import ProjectKAIAgent
        from app.storage_engine import StorageEngine
        import app.pk_store as pks
        import app.pk_voice as pkv

        se = StorageEngine(config_path=te.config_path)
        ag = ProjectKAIAgent(te, se)
        ag.set_provider("agy")
        self.assertEqual(ag.get_ai_config()["model"], "gemini-4-neon-medium")
        sw_cfg = ag.set_super_swarm_mode(True, url="http://127.0.0.1:8765")
        self.assertTrue(sw_cfg.get("super_swarm_enabled"))
        self.assertEqual(sw_cfg.get("super_swarm_url"), "http://127.0.0.1:8765")

        res = pks.resolve_app_query("steam", use_network_ai=False)
        items = res.get("items", [])
        self.assertTrue(any(it.get("id") == "steam" for it in items))

        speaker = pkv.VoiceSpeaker()
        done_called = []
        with mock.patch.dict(os.environ, {"PROJECT_K_DRY_RUN": "1"}, clear=False):
            ok_sp = speaker.speak("Test dialogue", on_done=lambda: done_called.append(True))
        self.assertFalse(ok_sp)
        self.assertEqual(done_called, [True])

    def test_vm_review_refinements_wofi_gallery_voice_bar_avatar_limusic(self) -> None:
        import importlib.util
        import os
        from unittest import mock

        # 1. Wofi sans logos + bords arrondis
        wofi_cfg = (REPO_ROOT / "overlay-os" / "wofi" / "config").read_text(encoding="utf-8")
        self.assertIn("allow_images=false", wofi_cfg)
        exp_root = self.troot / "exp_review"
        te = ThemeEngine(
            config_path=self.troot / "cfg_review.json",
            themes_dir=REPO_ROOT / "themes",
            export_root=exp_root,
            dry_run=True,
        )
        te.set_opacity(0.60)
        wofi_css = (exp_root / "overlay-os" / "wofi" / "style.css").read_text(encoding="utf-8")
        self.assertIn("border-radius: 12px", wofi_css)
        gtk_css_p = exp_root / "overlay-os" / "gtk-3.0" / "gtk.css"
        self.assertTrue(gtk_css_p.is_file())
        hypr_c = (exp_root / "overlay-os" / "hyprland-colors.conf").read_text(encoding="utf-8")
        self.assertIn("active_opacity = 1.00", hypr_c)
        self.assertIn("inactive_opacity = 0.96", hypr_c)
        self.assertIn("pk_bg_opacity = 0.60", hypr_c)

        # 2. Galerie pk-wall.py + accent adaptatif
        wall_spec = importlib.util.spec_from_file_location(
            "pk_wall_rev_mod", str(REPO_ROOT / "overlay-os" / "wallpaper" / "pk-wall.py")
        )
        assert wall_spec and wall_spec.loader
        pk_wall = importlib.util.module_from_spec(wall_spec)
        wall_spec.loader.exec_module(pk_wall)

        gal_dir = self.troot / "wall_gal"
        src_img = self.troot / "sample_src.png"
        pk_wall.render_wallpaper(src_img, mode="cosmic", width=160, height=90)
        imported = pk_wall.import_wallpaper_to_gallery(src_img, dest_dir=gal_dir)
        self.assertTrue(imported.is_file())
        listed = pk_wall.list_gallery_wallpapers(dirs=[gal_dir])
        self.assertEqual([p.name for p in listed], ["sample_src.png"])
        acc = pk_wall.extract_dominant_accent(imported)
        self.assertRegex(acc, r"^#[0-9a-fA-F]{6}$")
        self.assertFalse(pk_wall.remove_wallpaper_from_gallery(src_img, allowed_dirs=[gal_dir]))
        self.assertTrue(pk_wall.remove_wallpaper_from_gallery(imported, allowed_dirs=[gal_dir]))
        self.assertFalse(imported.exists())

        # 3. Voix IA (presets + persistance)
        import app.pk_voice as pkv
        v_cfg = self.troot / "voice.json"
        self.assertGreaterEqual(len(pkv.VOICE_PRESETS), 6)
        saved_v = pkv.set_selected_voice("edge:fr-FR-DeniseNeural", cfg_path=v_cfg)
        self.assertEqual(saved_v, "edge:fr-FR-DeniseNeural")
        self.assertEqual(pkv.get_selected_voice(cfg_path=v_cfg), "edge:fr-FR-DeniseNeural")

        # 4. Barre flottante amovible
        bar_spec = importlib.util.spec_from_file_location(
            "pk_bar_rev_mod", str(REPO_ROOT / "overlay-os" / "bar" / "pk-bar.py")
        )
        assert bar_spec and bar_spec.loader
        pk_bar = importlib.util.module_from_spec(bar_spec)
        bar_spec.loader.exec_module(pk_bar)
        b_cfg_p = self.troot / "bar.json"
        with mock.patch.dict(os.environ, {"PROJECT_K_BAR_CFG_PATH": str(b_cfg_p)}, clear=False):
            self.assertEqual(pk_bar.load_bar_config()["style"], "floating")
            pk_bar.save_bar_config({"style": "solid", "position": "bottom", "show_music_visualizer": False})
            loaded_b = pk_bar.load_bar_config()
            self.assertEqual(loaded_b, {"style": "solid", "position": "bottom", "show_music_visualizer": False})

        # 5. Avatar IA déplaçable (persistance)
        av_spec = importlib.util.spec_from_file_location(
            "pk_avatar_rev_mod", str(REPO_ROOT / "overlay-os" / "avatar" / "pk-avatar.py")
        )
        assert av_spec and av_spec.loader
        pk_av = importlib.util.module_from_spec(av_spec)
        av_spec.loader.exec_module(pk_av)
        av_cfg_p = self.troot / "avatar_pos.json"
        with mock.patch.dict(os.environ, {"PROJECT_K_AVATAR_POS_PATH": str(av_cfg_p)}, clear=False):
            self.assertEqual(pk_av.load_avatar_pos(), (18, 18))
            pk_av.save_avatar_pos(120, 42)
            self.assertEqual(pk_av.load_avatar_pos(), (120, 42))

        # 6. Catalogue Store : LiMusic présent
        import app.pk_store as pks
        self.assertTrue(any(it.get("id") == "limusic" for it in pks.APP_KNOWLEDGE_CATALOG))

        # 7. Snap fenêtres Super+Flèches, Avatar Wayland rule, Salle 3D sans carrousel
        hw_spec = importlib.util.spec_from_file_location(
            "pk_hw_snap_mod", str(REPO_ROOT / "overlay-os" / "scripts" / "pk-hw.py")
        )
        assert hw_spec and hw_spec.loader
        pk_hw = importlib.util.module_from_spec(hw_spec)
        hw_spec.loader.exec_module(pk_hw)
        mon = {"x": 0, "y": 0, "width": 1440, "height": 900, "reserved": [0, 40, 0, 0]}
        free_win = {"at": [200, 140], "size": [700, 450]}
        lx, ly, lw, lh = pk_hw.compute_snap_geometry("snap-left", mon, free_win)
        self.assertEqual((lx, ly), (8, 48))
        self.assertGreater(lh, 800)
        rx, ry, rw, rh = pk_hw.compute_snap_geometry("snap-right", mon, free_win)
        self.assertGreater(rx, lw)
        self.assertEqual((ry, rw, rh), (ly, lw, lh))
        # Depuis gauche ou droite -> snap-up maximise TOUJOURS (façon Ubuntu GNOME)
        lmx, lmy, lmw, lmh = pk_hw.compute_snap_geometry("snap-up", mon, {"at": [lx, ly], "size": [lw, lh]})
        self.assertEqual((lmx, lmy), (8, 48))
        self.assertGreaterEqual(lmw, 1400)
        self.assertGreaterEqual(lmh, 800)
        rmx, rmy, rmw, rmh = pk_hw.compute_snap_geometry("snap-up", mon, {"at": [rx, ry], "size": [rw, rh]})
        self.assertEqual((rmx, rmy, rmw, rmh), (lmx, lmy, lmw, lmh))
        # Depuis gauche -> snap-down restaure centré
        ldx, ldy, ldw, ldh = pk_hw.compute_snap_geometry("snap-down", mon, {"at": [lx, ly], "size": [lw, lh]})
        self.assertGreater(ldw, lw)
        self.assertGreater(ldx, lx)
        # Depuis libre -> snap-up maximise ; depuis maximisé -> snap-down restaure centré
        mx, my, mw, mh = pk_hw.compute_snap_geometry("snap-up", mon, free_win)
        self.assertGreaterEqual(mw, 1400)
        rest_x, rest_y, rest_w, rest_h = pk_hw.compute_snap_geometry("snap-down", mon, {"at": [mx, my], "size": [mw, mh]})
        self.assertLess(rest_w, mw)
        self.assertGreater(rest_x, 0)
        # Envoi du HUD dimensions vers fx.sock
        import socket as _sock
        import threading as _thr
        fx_sock_p = self.troot / "fx.sock"
        received: list[bytes] = []
        srv = _sock.socket(_sock.AF_UNIX, _sock.SOCK_STREAM)
        srv.bind(str(fx_sock_p))
        srv.listen(1)
        srv.settimeout(1.5)
        def _accept_one() -> None:
            try:
                conn, _ = srv.accept()
                received.append(conn.recv(256))
                conn.close()
            finally:
                srv.close()
        t = _thr.Thread(target=_accept_one, daemon=True)
        t.start()
        with mock.patch.dict(os.environ, {"PROJECT_K_FX_SOCK_PATH": str(fx_sock_p)}, clear=False):
            self.assertTrue(pk_hw._notify_fx_hud(8, 48, 708, 844, "MOITIÉ GAUCHE"))
        t.join(timeout=1.5)
        self.assertEqual(received[0].decode("utf-8"), "HUD 8 48 708 844 MOITIÉ GAUCHE\n")

        # Envoi de l'animation légère de réduction (MIN) + minimize_active_window dry-run
        min_received: list[bytes] = []
        srv2 = _sock.socket(_sock.AF_UNIX, _sock.SOCK_STREAM)
        min_sock_p = self.troot / "fx_min.sock"
        srv2.bind(str(min_sock_p))
        srv2.listen(1)
        srv2.settimeout(1.5)
        def _accept_min() -> None:
            try:
                conn, _ = srv2.accept()
                min_received.append(conn.recv(256))
                conn.close()
            finally:
                srv2.close()
        t2 = _thr.Thread(target=_accept_min, daemon=True)
        t2.start()
        with mock.patch.dict(os.environ, {"PROJECT_K_FX_SOCK_PATH": str(min_sock_p)}, clear=False):
            self.assertTrue(pk_hw._notify_fx_minimize(100, 80, 640, 420))
        t2.join(timeout=1.5)
        self.assertEqual(min_received[0].decode("utf-8"), "MIN 100 80 640 420\n")
        self.assertEqual(pk_hw.minimize_active_window(dry_run=True)["action"], "minimize")

        lua_txt = (REPO_ROOT / "overlay-os" / "hyprland.lua").read_text(encoding="utf-8")
        self.assertIn("pk-avatar", lua_txt)
        self.assertIn("snap-left", lua_txt)
        self.assertIn("snap-right", lua_txt)
        self.assertIn("pk-hw.py minimize", lua_txt)
        sp_txt = (REPO_ROOT / "overlay-os" / "spatial" / "pk-spatial3d.py").read_text(encoding="utf-8")
        self.assertNotIn("carousel", sp_txt.lower())
        self.assertIn("SecondBrainStore", sp_txt)
        self.assertIn("compute_brain_layouts", sp_txt)
        self.assertIn("_draw_crystal_core", sp_txt)
        self.assertIn("_draw_orbital_rings", sp_txt)
        self.assertIn("_draw_synaptic_links", sp_txt)
        self.assertIn("_build_ai_dock", sp_txt)
        self.assertIn("get_zoom_tier", sp_txt)
        bar_txt = (REPO_ROOT / "overlay-os" / "bar" / "pk-bar.py").read_text(encoding="utf-8")
        self.assertIn("def _query_active_media", bar_txt)
        self.assertIn("self.art_img", bar_txt)
        self.assertIn("class BarVectorIcon", bar_txt)
        self.assertIn("set_center_widget(btn_clock)", bar_txt)
        self.assertIn("_trigger_workspace_wallpaper", bar_txt)

        # 8. Transparence intelligente (pas de 0.92 opaque ni rgb solide), auto_adapt, avatar.sock, pk-fx.c cyber_scan+HUD+MIN, scène 3D
        gtk_css = te.build_gtk_css()
        self.assertNotIn("0.92);\n            color:", gtk_css)
        self.assertIn("text-shadow:", gtk_css)
        self.assertNotIn("combobox button.combo, button.combo {\n            background-image: none;\n            background-color: rgb(", gtk_css)
        sw_txt = (REPO_ROOT / "overlay-os" / "switcher" / "pk-switch.py").read_text(encoding="utf-8")
        self.assertIn("set_app_paintable(True)", sw_txt)
        self.assertIn("OPERATOR_SOURCE", sw_txt)
        clk_txt = (REPO_ROOT / "app" / "pk_clock.py").read_text(encoding="utf-8")
        self.assertNotIn('("sw", "Chronomètre")', clk_txt)
        set_txt = (REPO_ROOT / "overlay-os" / "settings" / "pk-settings.py").read_text(encoding="utf-8")
        for tofu in ("📶", "🖥", "🖱", "🌙", "📡"):
            self.assertNotIn(tofu, set_txt)
        self.assertNotIn("BUREAU 3D SPATIAL", set_txt)
        self.assertIn("◆ Apparence", set_txt)
        self.assertIn("❖ Système & MÀJ", set_txt)
        self.assertIn("ARRIÈRE-PLAN & DOSSIERS PAR BUREAU", set_txt)
        self.assertNotIn('"+ Lib"', set_txt)

        self.assertTrue(pk_wall.load_wallpaper_config(self.troot / "missing_wall.json")["auto_adapt"])
        lib_cfg_p = self.troot / "wall_libs.json"
        saved_lib = pk_wall.save_wallpaper_libraries(
            {"Noir Manga": ["/tmp/a.png", "/tmp/b.png", "/tmp/c.png"]},
            "Noir Manga",
            True,
            cfg_path=lib_cfg_p,
        )
        self.assertTrue(saved_lib["per_workspace"])
        self.assertEqual(pk_wall.pick_workspace_wallpaper(1, saved_lib), Path("/tmp/a.png"))
        self.assertEqual(pk_wall.pick_workspace_wallpaper(2, saved_lib), Path("/tmp/b.png"))
        self.assertEqual(pk_wall.pick_workspace_wallpaper(3, saved_lib), Path("/tmp/c.png"))
        self.assertEqual(pk_wall.pick_workspace_wallpaper(4, saved_lib), Path("/tmp/a.png"))
        self.assertTrue(str(pk_av._avatar_sock_path()).endswith("avatar.sock"))
        sp_spec = importlib.util.spec_from_file_location(
            "pk_spatial_rev_mod", str(REPO_ROOT / "overlay-os" / "spatial" / "pk-spatial3d.py")
        )
        assert sp_spec and sp_spec.loader
        pk_sp = importlib.util.module_from_spec(sp_spec)
        sp_spec.loader.exec_module(pk_sp)
        self.assertEqual(pk_sp.classify_wallpaper_scene(Path("tokyo_cyber_city.jpg"), None), "cyber_city")
        self.assertEqual(pk_sp.classify_wallpaper_scene(Path("space_orbit.png"), None), "cosmic_void")
        self.assertEqual(pk_sp._capture_window_previews([]), {})
        self.assertEqual(pk_sp.build_room_quads([]), [])
        fx_txt = (REPO_ROOT / "native" / "pk-fx.c").read_text(encoding="utf-8")
        self.assertIn("fx.sock", fx_txt)
        self.assertIn("j/activewindow", fx_txt)
        self.assertIn("HUD ", fx_txt)
        self.assertIn("MIN ", fx_txt)
        self.assertIn("FX_MINIMIZE", fx_txt)
        self.assertIn("cyber_scan", fx_txt)
        self.assertNotIn("BATS[]", fx_txt)
        self.assertNotIn("Vampire", fx_txt)

    def test_top_bar_fullscreen_only_autohide_and_zero_filigrane(self) -> None:
        import importlib.util
        import cairo
        from gi.repository import GLib

        bar_spec = importlib.util.spec_from_file_location(
            "pk_bar_fs_test", str(REPO_ROOT / "overlay-os" / "bar" / "pk-bar.py")
        )
        assert bar_spec and bar_spec.loader
        bar_mod = importlib.util.module_from_spec(bar_spec)
        bar_spec.loader.exec_module(bar_mod)

        # Bitmask Hyprland : 0=normal, 1=maximisé (grand format), 2=plein écran, 3=les deux
        self.assertFalse(bar_mod.is_true_fullscreen_mode(0))
        self.assertFalse(bar_mod.is_true_fullscreen_mode(1))
        self.assertTrue(bar_mod.is_true_fullscreen_mode(2))
        self.assertTrue(bar_mod.is_true_fullscreen_mode(3))
        self.assertTrue(bar_mod.is_true_fullscreen_mode(True))
        self.assertFalse(bar_mod.is_true_fullscreen_mode(False))

        self.assertTrue(bar_mod.parse_hypr_fullscreen_event("fullscreen>>1"))
        self.assertFalse(bar_mod.parse_hypr_fullscreen_event("fullscreen>>0"))
        self.assertIsNone(bar_mod.parse_hypr_fullscreen_event("workspace>>2"))

        # Normalisation legacy "autohide" -> "top"
        bar_cfg_p = self.troot / "bar_legacy.json"
        bar_cfg_p.write_text('{"style":"floating","position":"autohide"}\n', encoding="utf-8")
        with mock.patch.dict(os.environ, {"PROJECT_K_BAR_CFG_PATH": str(bar_cfg_p)}):
            self.assertEqual(bar_mod.load_bar_config()["position"], "top")
            te = ThemeEngine(dry_run=True)
            bar = bar_mod.RetractableTopBar(te=te, standalone=False)
        self.addCleanup(bar.destroy)
        if getattr(bar, "_timer_id", 0):
            GLib.source_remove(bar._timer_id)
            bar._timer_id = 0

        # Hors plein écran : ne se replie JAMAIS
        self.assertEqual(bar.bar_pos, "top")
        self.assertFalse(bar._should_autohide())
        bar._collapse_now()
        self.assertTrue(bar.expanded)
        self.assertTrue(bar.inner.get_visible())

        # Entrée vrai plein écran : se replie immédiatement sans résidu visuel
        bar._set_fullscreen_state(True)
        self.assertTrue(bar._should_autohide())
        self.assertFalse(bar.expanded)
        self.assertFalse(bar.inner.get_visible())
        self.assertTrue(bar.root.get_style_context().has_class("pk-bar-collapsed"))

        # Vérification mathématique zéro filigrane : surface Cairo 100 % alpha=0 (octets 0x00)
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 200, 4)
        cr = cairo.Context(surf)
        cr.set_source_rgba(1.0, 0.2, 0.4, 0.9)
        cr.paint()
        ret_draw = bar._on_draw(bar, cr)
        self.assertTrue(ret_draw)
        surf.flush()
        self.assertEqual(bytes(surf.get_data()), b"\x00" * (200 * 4 * 4))

        # Survol bord d'écran : ré-affiche proprement
        bar._on_enter()
        self.assertTrue(bar.expanded)
        self.assertTrue(bar.inner.get_visible())
        self.assertFalse(bar.root.get_style_context().has_class("pk-bar-collapsed"))

        # Faux leave-notify INFERIOR ignoré
        ev_inf = mock.MagicMock()
        ev_inf.detail = Gdk.NotifyType.INFERIOR
        bar._on_leave(bar, ev_inf)
        self.assertEqual(bar._collapse_timer, 0)

        # Sortie plein écran : toujours déployé, ne se replie plus
        bar._set_fullscreen_state(False)
        self.assertFalse(bar._should_autohide())
        self.assertTrue(bar.expanded)
        self.assertTrue(bar.inner.get_visible())

        lua_txt = (REPO_ROOT / "overlay-os" / "hyprland.lua").read_text(encoding="utf-8")
        self.assertIn('hl.bind("F11", hl.dsp.window.fullscreen())', lua_txt)
        self.assertIn('hl.bind("ALT + F10", hl.dsp.window.fullscreen())', lua_txt)
        self.assertIn("pk-bar-layer", lua_txt)

    def test_settings_appearance_only_and_drag_drop_wallpaper_folders(self) -> None:
        import importlib.util

        wall_spec = importlib.util.spec_from_file_location(
            "pk_wall_dnd_test", str(REPO_ROOT / "overlay-os" / "wallpaper" / "pk-wall.py")
        )
        assert wall_spec and wall_spec.loader
        pk_wall = importlib.util.module_from_spec(wall_spec)
        wall_spec.loader.exec_module(pk_wall)

        cfg_p = self.troot / "wall_dnd.json"
        img1 = self.troot / "w1.png"
        img2 = self.troot / "w2.png"
        img3 = self.troot / "w3.png"
        for ip in (img1, img2, img3):
            ip.write_bytes(b"fake")

        # 1. Drop image 2 sur image 1 -> crée "Dossier 1" avec [img1, img2]
        fname, saved = pk_wall.merge_wallpapers_into_folder(str(img2), str(img1), cfg_path=cfg_p)
        self.assertEqual(fname, "Dossier 1")
        self.assertEqual(saved["libraries"]["Dossier 1"], [str(img1.resolve()), str(img2.resolve())])

        # 2. Activer le dossier -> rotation cyclique B1=img1, B2=img2, B3=img1, B4=img2
        applied = pk_wall.activate_wallpaper_folder("Dossier 1", ws_id=1, cfg_path=cfg_p, dry_run=True)
        self.assertEqual(applied, str(img1.resolve()))
        cfg_act = pk_wall.load_wallpaper_config(cfg_p)
        self.assertTrue(cfg_act["per_workspace"])
        self.assertEqual(cfg_act["active_library"], "Dossier 1")
        self.assertEqual(pk_wall.pick_workspace_wallpaper(1, cfg_act), img1.resolve())
        self.assertEqual(pk_wall.pick_workspace_wallpaper(2, cfg_act), img2.resolve())
        self.assertEqual(pk_wall.pick_workspace_wallpaper(3, cfg_act), img1.resolve())
        self.assertEqual(pk_wall.pick_workspace_wallpaper(4, cfg_act), img2.resolve())

        # 3. Drop image 3 sur "Dossier 1" -> [img1, img2, img3] et répétition sur B4
        saved3 = pk_wall.add_wallpaper_to_folder(str(img3), "Dossier 1", cfg_path=cfg_p)
        self.assertEqual(len(saved3["libraries"]["Dossier 1"]), 3)
        self.assertEqual(pk_wall.pick_workspace_wallpaper(3, saved3), img3.resolve())
        self.assertEqual(pk_wall.pick_workspace_wallpaper(4, saved3), img1.resolve())

        # 4. Réordonnancement, renommage, retrait & auto-dissolution
        saved_re = pk_wall.reorder_folder_wallpaper("Dossier 1", 0, 1, cfg_path=cfg_p)
        self.assertEqual(saved_re["libraries"]["Dossier 1"][0], str(img2.resolve()))
        new_n, saved_ren = pk_wall.rename_wallpaper_folder("Dossier 1", "Noir Manga", cfg_path=cfg_p)
        self.assertEqual(new_n, "Noir Manga")
        self.assertEqual(saved_ren["active_library"], "Noir Manga")

        saved_rm1 = pk_wall.remove_wallpaper_from_folder(str(img3), "Noir Manga", cfg_path=cfg_p)
        self.assertIn("Noir Manga", saved_rm1["libraries"])
        saved_rm2 = pk_wall.remove_wallpaper_from_folder(str(img2), "Noir Manga", cfg_path=cfg_p)
        self.assertNotIn("Noir Manga", saved_rm2["libraries"])
        self.assertFalse(saved_rm2["per_workspace"])

        # Dissolve explicite
        fn_d, _ = pk_wall.merge_wallpapers_into_folder(str(img2), str(img1), cfg_path=cfg_p)
        pk_wall.activate_wallpaper_folder(fn_d, ws_id=1, cfg_path=cfg_p, dry_run=True)
        saved_dis = pk_wall.dissolve_wallpaper_folder(fn_d, cfg_path=cfg_p)
        self.assertEqual(saved_dis["libraries"], {})
        self.assertFalse(saved_dis["per_workspace"])

        # 5. UI SettingsWindow : Apparence uniquement vs Système & MÀJ + handlers drag & drop
        set_spec = importlib.util.spec_from_file_location(
            "pk_settings_dnd_test", str(REPO_ROOT / "overlay-os" / "settings" / "pk-settings.py")
        )
        assert set_spec and set_spec.loader
        set_mod = importlib.util.module_from_spec(set_spec)
        set_spec.loader.exec_module(set_mod)

        def _collect_text(w: Gtk.Widget) -> list[str]:
            out: list[str] = []
            if isinstance(w, Gtk.Label):
                out.append(w.get_text())
            if isinstance(w, Gtk.Container):
                for ch in w.get_children():
                    out.extend(_collect_text(ch))
            return out

        ui_cfg_p = self.troot / "wall_ui.json"
        te = ThemeEngine(dry_run=True)
        with mock.patch.dict(os.environ, {"PROJECT_K_WALL_CFG_PATH": str(ui_cfg_p)}):
            swin = set_mod.SettingsWindow(theme_engine=te, standalone=False, initial_page="appearance")
            self.addCleanup(swin.destroy)
            self.assertIn("appearance", swin._nav_btns)
            self.assertIn("system", swin._nav_btns)
            self.assertEqual(swin._nav_btns["appearance"].get_label(), "◆ Apparence")
            self.assertEqual(swin._nav_btns["system"].get_label(), "❖ Système & MÀJ")

            app_texts = _collect_text(swin.stack.get_child_by_name("appearance"))
            sys_texts = _collect_text(swin.stack.get_child_by_name("system"))
            self.assertNotIn("MISES À JOUR & SYSTÈME", app_texts)
            self.assertIn("MISES À JOUR & SYSTÈME", sys_texts)

            with mock.patch.object(swin._wall_mod, "list_gallery_wallpapers", return_value=[img1, img2, img3]):
                swin._rebuild_wallpaper_gallery()
                self.assertEqual(len(swin.wall_flow.get_children()), 3)

                # Drop img2 sur img1 -> 1 tuile dossier + 1 vignette autonome (img3)
                self.assertTrue(swin._on_drop_image_on_image(str(img2), str(img1)))
                self.assertEqual(len(swin.wall_flow.get_children()), 2)
                self.assertTrue(swin.folder_drawer.get_visible())

                # Drop img3 sur le dossier -> 1 seule tuile dossier contenant les 3
                self.assertTrue(swin._on_drop_onto_folder(str(img3), "Dossier 1"))
                self.assertEqual(len(swin.wall_flow.get_children()), 1)

                # Activation dossier
                swin._activate_wall_folder("Dossier 1")
                self.assertTrue(pk_wall.load_wallpaper_config(ui_cfg_p)["per_workspace"])

                # Choisir une image seule désactive per_workspace
                swin._set_wallpaper("image", str(img1))
                self.assertFalse(pk_wall.load_wallpaper_config(ui_cfg_p)["per_workspace"])
                self.assertEqual(pk_wall.load_wallpaper_config(ui_cfg_p)["active_library"], "")

            # Vérifier que SettingsWindow utilise dry_run=False hors PROJECT_K_DRY_RUN=1 (sans toucher à l'hôte)
            fake_te_live = ThemeEngine(
                config_path=self.troot / "live_settings.json",
                themes_dir=self.troot / "no_themes",
                export_root=str(self.troot / "live_exp"),
                dry_run=False,
            )
            with mock.patch.dict(os.environ, {"PROJECT_K_DRY_RUN": "0", "PROJECT_K_WALL_CFG_PATH": str(ui_cfg_p)}):
                with mock.patch.object(set_mod, "ThemeEngine", return_value=fake_te_live) as m_te:
                    swin_live = set_mod.SettingsWindow(theme_engine=None, standalone=False, initial_page="appearance")
                    self.addCleanup(swin_live.destroy)
                    m_te.assert_called_once_with(dry_run=False)
                with (
                    mock.patch.object(swin_live._wall_mod, "activate_wallpaper_folder", return_value=str(img1)) as m_act,
                    mock.patch.object(swin_live._wall_mod, "extract_dominant_accent", return_value="#ffffff"),
                    mock.patch.object(swin_live, "_set_accent"),
                ):
                    swin_live._activate_wall_folder("Dossier 1")
                    m_act.assert_called_once_with("Dossier 1", ws_id=1, cfg_path=ui_cfg_p, dry_run=False)
            fake_te_dry = ThemeEngine(dry_run=True)
            with mock.patch.dict(os.environ, {"PROJECT_K_DRY_RUN": "1"}):
                with mock.patch.object(set_mod, "ThemeEngine", return_value=fake_te_dry) as m_te_dry:
                    swin_dry = set_mod.SettingsWindow(theme_engine=None, standalone=False, initial_page="appearance")
                    self.addCleanup(swin_dry.destroy)
                    m_te_dry.assert_called_once_with(dry_run=True)

    def test_lockscreen_blocks_all_actions_and_shortcuts(self) -> None:
        import importlib.util

        lock_sh_txt = (REPO_ROOT / "overlay-os" / "lock" / "lock.sh").read_text(encoding="utf-8")
        self.assertNotIn('!= "/usr/bin/hyprlock"', lock_sh_txt)
        self.assertIn("[p]k-switch", lock_sh_txt)
        self.assertIn("[p]k-hud", lock_sh_txt)
        self.assertIn("wofi", lock_sh_txt)

        hl_conf = (REPO_ROOT / "overlay-os" / "lock" / "hyprlock.conf").read_text(encoding="utf-8")
        for obsolete in ("disable_loading_bar", "grace", "no_fade_in"):
            self.assertNotIn(obsolete, hl_conf)

        lua_txt = (REPO_ROOT / "overlay-os" / "hyprland.lua").read_text(encoding="utf-8")
        self.assertIn('hl.define_submap("pk_locked"', lua_txt)
        self.assertIn("pk-lock-layer", lua_txt)
        self.assertIn("allow_session_lock_restore = true", lua_txt)
        self.assertNotIn("locked = true", lua_txt)

        # pk-lock.py : filtrage clavier & blocage delete-event
        lk_spec = importlib.util.spec_from_file_location(
            "pk_lock_test", str(REPO_ROOT / "overlay-os" / "lock" / "pk-lock.py")
        )
        assert lk_spec and lk_spec.loader
        pk_lock = importlib.util.module_from_spec(lk_spec)
        lk_spec.loader.exec_module(pk_lock)

        for k, st in (
            ("Tab", 0),
            ("Tab", int(Gdk.ModifierType.MOD1_MASK)),
            ("F4", int(Gdk.ModifierType.MOD1_MASK)),
            ("space", int(Gdk.ModifierType.CONTROL_MASK)),
            ("q", int(Gdk.ModifierType.CONTROL_MASK)),
            ("t", int(Gdk.ModifierType.SUPER_MASK)),
            ("Escape", 0),
            ("F1", 0),
            ("F11", 0),
            ("Print", 0),
            ("XF86AudioRaiseVolume", 0),
        ):
            self.assertFalse(pk_lock.is_key_allowed_while_locked(k, st), f"{k} (state={st}) doit être bloqué")
        for k in ("a", "A", "Return", "BackSpace", "Shift_L"):
            self.assertTrue(pk_lock.is_key_allowed_while_locked(k, 0), f"{k} doit rester autorisé")

        te = ThemeEngine(dry_run=True)
        lk_win = pk_lock.LockScreenWindow(te=te)
        self.addCleanup(lk_win.destroy)
        self.assertTrue(lk_win._on_delete_event())
        lk_win._unlocked = True
        self.assertFalse(lk_win._on_delete_event())

        # pk-switch.py & pk-hud.py : blocage immédiat quand screen.lock est actif
        lock_file = self.troot / "screen.lock"
        lock_file.write_text(f"{os.getpid()}\n", encoding="utf-8")
        sw_spec = importlib.util.spec_from_file_location(
            "pk_switch_lock_test", str(REPO_ROOT / "overlay-os" / "switcher" / "pk-switch.py")
        )
        assert sw_spec and sw_spec.loader
        pk_sw = importlib.util.module_from_spec(sw_spec)
        sw_spec.loader.exec_module(pk_sw)

        hud_spec = importlib.util.spec_from_file_location(
            "pk_hud_lock_test", str(REPO_ROOT / "overlay-os" / "hud" / "pk-hud.py")
        )
        assert hud_spec and hud_spec.loader
        pk_hud = importlib.util.module_from_spec(hud_spec)
        hud_spec.loader.exec_module(pk_hud)

        with mock.patch.dict(os.environ, {"PROJECT_K_LOCK_FILE": str(lock_file)}):
            self.assertTrue(pk_sw.is_session_locked())
            self.assertTrue(pk_hud.is_session_locked())
            with mock.patch.object(pk_sw, "launch_switcher_ui") as m_launch:
                self.assertEqual(pk_sw.main(["--workspace"]), 0)
                m_launch.assert_not_called()


    def test_wallpaper_fit_to_exact_monitor_resolution(self) -> None:
        import importlib.util
        from gi.repository import GdkPixbuf

        spec = importlib.util.spec_from_file_location(
            "pk_wall_fit_test", str(REPO_ROOT / "overlay-os" / "wallpaper" / "pk-wall.py")
        )
        assert spec and spec.loader
        pk_wall = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(pk_wall)

        src = self.troot / "hd_16x9.png"
        GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 2720, 1530).savev(str(src), "png", [], [])
        home = self.troot / "fit_home"
        home.mkdir(exist_ok=True)
        with mock.patch.dict(os.environ, {"HOME": str(home), "PROJECT_K_DRY_RUN": "0"}):
            # Écran 16:10 (VM 1440x900) et 16:9 (1920x1080) : taille exacte, cache réutilisé
            for tw, th in ((1440, 900), (1920, 1080)):
                out = pk_wall.fit_wallpaper_for_monitor(src, tw, th)
                self.assertNotEqual(out, src)
                pb = GdkPixbuf.Pixbuf.new_from_file(str(out))
                self.assertEqual((pb.get_width(), pb.get_height()), (tw, th))
                self.assertEqual(pk_wall.fit_wallpaper_for_monitor(src, tw, th), out)
            # Image déjà à la bonne taille : renvoyée telle quelle
            exact = self.troot / "exact.png"
            GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 1440, 900).savev(str(exact), "png", [], [])
            self.assertEqual(pk_wall.fit_wallpaper_for_monitor(exact, 1440, 900), exact)
        # DRY_RUN : aucun fichier généré
        with mock.patch.dict(os.environ, {"PROJECT_K_DRY_RUN": "1"}):
            self.assertEqual(pk_wall.fit_wallpaper_for_monitor(src, 1440, 900), src)

    def test_voice_neural_overhaul_streaming_cascade_and_agent_ui(self) -> None:
        import base64
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import json
        import os
        import threading
        import app.pk_voice as pkv
        from app.ai_agent import ProjectKAIAgent
        from app.pk_agent import AgentWindow
        from app.storage_engine import StorageEngine
        from app.theme_engine import ThemeEngine

        # 1. Normalisation prosodique française & découpage en phrases
        raw_txt = (
            "◈ **Project_K** [Documentation](https://example.org/doc) utilise 42% RAM "
            "et 262 Mo (sur 4 Go) à 21°C 🎙\n"
            "```python\nprint('x')\n```\n"
            "MÀJ prête ↔ système."
        )
        cleaned = pkv.clean_text_for_tts(raw_txt)
        self.assertIn("Project K", cleaned)
        self.assertIn("Documentation", cleaned)
        self.assertNotIn("https://", cleaned)
        self.assertIn("42 pour cent", cleaned)
        self.assertIn("262 mégaoctets", cleaned)
        self.assertIn("4 gigaoctets", cleaned)
        self.assertIn("21 degrés", cleaned)
        self.assertIn("mise à jour", cleaned)
        self.assertIn("vers", cleaned)
        self.assertIn("bloc de code", cleaned)
        self.assertNotIn("◈", cleaned)
        self.assertNotIn("🎙", cleaned)

        long_txt = (
            "Première phrase complète et claire pour tester la coupure propre. "
            "Deuxième phrase tout aussi complète avec des détails techniques importants. "
            "Troisième phrase finale qui dépasse largement la limite voulue."
        )
        trunc = pkv.clean_text_for_tts(long_txt, max_chars=120)
        self.assertLessEqual(len(trunc), 120)
        self.assertTrue(trunc.endswith("."))

        segs = pkv.split_tts_sentences(
            "OK. Voici une phrase suffisamment longue pour la synthèse. "
            "Et voici une troisième phrase naturelle et fluide.",
            max_chunk=90,
        )
        self.assertGreaterEqual(len(segs), 1)
        self.assertTrue(all(len(s) <= 90 for s in segs))

        # 2. Persistance & isolation dynamique HOME (anti-pollution hôte)
        v_cfg = self.troot / "voice_overhaul.json"
        st1 = pkv.set_voice_settings(
            voice_id="edge:fr-FR-VivienneMultilingualNeural",
            speed=1.90,
            auto_speak=True,
            cfg_path=v_cfg,
        )
        self.assertEqual(st1["speed"], 1.35)
        self.assertTrue(st1["auto_speak"])
        pkv.set_selected_voice("edge:fr-FR-RemyMultilingualNeural", cfg_path=v_cfg)
        st2 = pkv.get_voice_settings(cfg_path=v_cfg)
        self.assertEqual(st2["voice_id"], "edge:fr-FR-RemyMultilingualNeural")
        self.assertEqual(st2["speed"], 1.35)
        self.assertTrue(st2["auto_speak"])
        self.assertEqual(pkv.set_voice_settings(speed=0.20, cfg_path=v_cfg)["speed"], 0.80)

        fake_home = self.troot / "fake_voice_home"
        fake_home.mkdir(exist_ok=True)
        with mock.patch.dict(os.environ, {"HOME": str(fake_home), "PROJECT_K_VOICE_CFG_PATH": ""}, clear=False):
            resolved = pkv._voice_cfg_file()
            self.assertEqual(resolved, fake_home / ".config" / "project_k" / "voice.json")

        # 3. Détection players (repli gst-launch-1.0) & lecture sample_rate Piper
        fake_onnx_22 = self.troot / "fr_FR-siwis-medium.onnx"
        fake_onnx_22.write_bytes(b"onnx")
        fake_onnx_22.with_name(fake_onnx_22.name + ".json").write_text(
            json.dumps({"audio": {"sample_rate": 22050}}), encoding="utf-8"
        )
        self.assertEqual(pkv._read_piper_sample_rate(fake_onnx_22), 22050)
        fake_onnx_16 = self.troot / "fr_FR-low.onnx"
        fake_onnx_16.write_bytes(b"onnx")
        fake_onnx_16.with_name(fake_onnx_16.name + ".json").write_text(
            json.dumps({"audio": {"sample_rate": 16000}}), encoding="utf-8"
        )
        self.assertEqual(pkv._read_piper_sample_rate(fake_onnx_16), 16000)

        def _fake_which_gst(name: str):
            return "/usr/bin/gst-launch-1.0" if name == "gst-launch-1.0" else None

        with mock.patch.object(pkv.shutil, "which", side_effect=_fake_which_gst):
            p_mp3 = pkv._audio_player_for_mp3()
            self.assertIsNotNone(p_mp3)
            self.assertIn("gst-launch-1.0", p_mp3[0])

        # 4. Cascade & annulation VoiceSpeaker + Gemini Native TTS loopback mock
        speaker = pkv.VoiceSpeaker()
        done_ev = threading.Event()
        used_engines = []
        with mock.patch.dict(
            os.environ,
            {"PROJECT_K_DRY_RUN": "0", "PROJECT_K_VOICE_CFG_PATH": str(v_cfg)},
            clear=False,
        ), mock.patch.object(speaker, "_run_edge_stream", return_value=False), \
             mock.patch.object(speaker, "_run_gemini_tts", return_value=False), \
             mock.patch.object(speaker, "_run_kokoro_local", return_value=False), \
             mock.patch.object(speaker, "_run_piper_local", return_value=True):
            ok_sp = speaker.speak(
                "Test de cascade neuronale.",
                voice_id="edge:fr-FR-RemyMultilingualNeural",
                on_done=done_ev.set,
                on_engine=used_engines.append,
            )
            self.assertTrue(ok_sp)
            self.assertTrue(done_ev.wait(timeout=3.0))
        self.assertEqual(speaker.last_engine_used, "piper")
        self.assertEqual(used_engines, ["piper"])

        # Annulation par génération : un ancien gen_id ne peut pas enregistrer un process
        old_gen = speaker._speak_gen
        speaker.stop()
        fake_proc = mock.MagicMock()
        fake_proc.poll.return_value = None
        self.assertFalse(speaker._register_proc(old_gen, fake_proc))
        fake_proc.terminate.assert_called_once()

        # Gemini Native TTS & Transcribe 1 via serveur loopback HTTP (Interactions API v1beta)
        import io
        import wave

        captured_reqs = []
        captured_stt = []
        pcm_sample = b"\x01\x00\x02\x00" * 40
        wav_buf = io.BytesIO()
        with wave.open(wav_buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(24000)
            wf.writeframes(pcm_sample)
        b64_wav = base64.b64encode(wav_buf.getvalue()).decode("ascii")

        class _GeminiTTSHandler(BaseHTTPRequestHandler):
            def log_message(self, _fmt, *_args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0") or "0")
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                rec = {
                    "path": self.path,
                    "api_key": self.headers.get("x-goog-api-key"),
                    "body": body,
                }
                if body.get("model") == "gemini-transcribe-1":
                    captured_stt.append(rec)
                    resp = {
                        "id": "int_stt_1",
                        "status": "completed",
                        "steps": [{"type": "model_output", "content": [{"type": "text", "text": "ouvre perf"}]}],
                    }
                else:
                    captured_reqs.append(rec)
                    resp = {
                        "id": "int_tts_1",
                        "status": "completed",
                        "steps": [
                            {
                                "type": "model_output",
                                "content": [
                                    {
                                        "type": "audio",
                                        "mime_type": "audio/wav",
                                        "data": b64_wav,
                                    }
                                ],
                            }
                        ],
                    }
                raw = json.dumps(resp).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _GeminiTTSHandler)
        srv_th = threading.Thread(target=srv.serve_forever, daemon=True)
        srv_th.start()
        try:
            played_pcm = []
            stt_wav = self.troot / "stt_test.wav"
            stt_wav.write_bytes(wav_buf.getvalue())
            with mock.patch.dict(
                os.environ,
                {
                    "PROJECT_K_GEMINI_BASE_URL": f"http://127.0.0.1:{srv.server_address[1]}",
                    "GEMINI_API_KEY": "fake-key-test",
                },
                clear=False,
            ), mock.patch.object(pkv, "_audio_player_for_raw_pcm", return_value=["fake-player"]), \
                 mock.patch.object(
                     speaker,
                     "_play_raw_pcm",
                     side_effect=lambda _g, b, sample_rate=24000: (played_pcm.append((b, sample_rate)), True)[1],
                 ):
                ok_gem = speaker._run_gemini_tts(
                    speaker._speak_gen,
                    "Bonjour depuis Gemini Studio.",
                    pkv.get_voice_preset("gemini:Charon"),
                    None,
                )
                ok_stt, txt_stt = pkv._transcribe_gemini(stt_wav, "fake-key-test", lang="fr")
            self.assertTrue(ok_gem)
            self.assertEqual(len(captured_reqs), 1)
            self.assertEqual(captured_reqs[0]["path"], "/v1beta/interactions")
            self.assertEqual(captured_reqs[0]["api_key"], "fake-key-test")
            t_body = captured_reqs[0]["body"]
            self.assertEqual(t_body["model"], "gemini-3.8-flash-tts")
            self.assertEqual(t_body["response_format"], {"type": "audio"})
            self.assertEqual(t_body["generation_config"]["speech_config"][0]["voice"], "Charon")
            self.assertEqual(t_body["input"][0]["content"][0]["annotations"][0]["type"], "speech_metadata")
            self.assertEqual(played_pcm, [(pcm_sample, 24000)])

            self.assertTrue(ok_stt)
            self.assertEqual(txt_stt, "ouvre perf")
            self.assertEqual(len(captured_stt), 1)
            self.assertEqual(captured_stt[0]["path"], "/v1beta/interactions")
            self.assertEqual(captured_stt[0]["api_key"], "fake-key-test")
            s_body = captured_stt[0]["body"]
            self.assertEqual(s_body["model"], "gemini-transcribe-1")
            self.assertEqual(s_body["input"][0]["mime_type"], "audio/wav")
            self.assertEqual(s_body["generation_config"]["transcription_config"]["mode"], "smart")
        finally:
            srv.shutdown()
            srv.server_close()
            srv_th.join(timeout=2.0)

        # 5. UI AgentWindow (page voice intégrée, sans crash self.voice_speaker, vitesse persistée)
        exp_root = self.troot / "exp_voice_ui"
        te = ThemeEngine(
            config_path=self.troot / "cfg_voice_ui.json",
            themes_dir=REPO_ROOT / "themes",
            export_root=exp_root,
            dry_run=True,
        )
        se = StorageEngine(config_path=te.config_path)
        ag = ProjectKAIAgent(te, se)
        with mock.patch.dict(
            os.environ,
            {"PROJECT_K_DRY_RUN": "1", "PROJECT_K_VOICE_CFG_PATH": str(v_cfg)},
            clear=False,
        ):
            win = AgentWindow(theme_engine=te, storage_engine=se, ai_agent=ag, standalone=False)
            try:
                win._open_voice_picker()
                self.assertEqual(win.view_stack.get_visible_child_name(), "voice")
                with mock.patch.object(win._speaker, "preview_voice", return_value=False) as m_prev:
                    win._preview_voice_id("edge:fr-FR-VivienneMultilingualNeural")
                    m_prev.assert_called_once()
                    self.assertEqual(m_prev.call_args.args[0], "edge:fr-FR-VivienneMultilingualNeural")
                pkv.set_voice_settings(speed=1.00, cfg_path=v_cfg)
                new_spd = win._adjust_voice_speed(0.05)
                self.assertEqual(new_spd, 1.05)
                self.assertEqual(win._lbl_voice_speed.get_text(), "1.05×")
                self.assertEqual(pkv.get_voice_settings(cfg_path=v_cfg)["speed"], 1.05)
                win._open_voice_picker()
                self.assertEqual(win.view_stack.get_visible_child_name(), "chat")
            finally:
                win.destroy()

    def test_spatial3d_second_brain_graph_layouts_ai_and_zero_idle(self) -> None:
        import importlib.util
        import json
        import math
        import os

        spec = importlib.util.spec_from_file_location(
            "pk_sb3d_test", str(REPO_ROOT / "overlay-os" / "spatial" / "pk-spatial3d.py")
        )
        assert spec and spec.loader
        sb = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sb)

        # 1. Isolation dynamique HOME
        fake_home = self.troot / "sb_fake_home"
        fake_home.mkdir(exist_ok=True)
        with mock.patch.dict(os.environ, {"HOME": str(fake_home), "PROJECT_K_SECOND_BRAIN_PATH": ""}, clear=False):
            self.assertEqual(sb.second_brain_path(), fake_home / ".config" / "project_k" / "second_brain.json")

        # 2. Ingestion notes Markdown (#tags, [[wikilinks]], checklists) + Kanban lecture seule
        notes_d = self.troot / "sb_notes"
        notes_d.mkdir(exist_ok=True)
        (notes_d / "Hyprland_Wayland.md").write_text(
            "# Hyprland Wayland\n\nCompositeur Wayland rapide avec mémoire optimisée.\n#systeme\n- [x] Config Lua\n- [ ] Test USB\n[[Memoire_RAM]]\n",
            encoding="utf-8",
        )
        (notes_d / "Memoire_RAM.md").write_text(
            "# Memoire RAM\n\nOptimisation mémoire vive et zéro processeur repos.\n#systeme\n",
            encoding="utf-8",
        )
        (notes_d / "Agent_Vocal.md").write_text(
            "# Agent Vocal\n\nSynthèse vocale naturelle et mémoire optimisée pour l'assistant.\n#intelligence\n",
            encoding="utf-8",
        )
        kb_p = self.troot / "sb_kanban.json"
        kb_p.write_text(
            json.dumps(
                {
                    "active_board": "Main",
                    "boards": {
                        "Main": [
                            {"id": "c1", "title": "Valider mode orbital", "col": "doing", "tag": "systeme"},
                            {"id": "c2", "title": "Tâche finie", "col": "done", "tag": "systeme"},
                        ]
                    },
                }
            ),
            encoding="utf-8",
        )
        brain_p = self.troot / "second_brain.json"

        with mock.patch.dict(
            os.environ,
            {
                "PROJECT_K_DRY_RUN": "1",
                "PROJECT_K_SECOND_BRAIN_PATH": str(brain_p),
                "PROJECT_K_NOTES_DIR": str(notes_d),
                "PROJECT_K_KANBAN_PATH": str(kb_p),
            },
            clear=False,
        ):
            store = sb.SecondBrainStore()
            g = store.build_graph()
            self.assertFalse(g["use_starter"])
            self.assertGreaterEqual(len(g["nodes"]), 3)
            self.assertTrue(any(e["kind"] == "wikilink" for e in g["edges"]))
            self.assertTrue(any(o["text"] == "Valider mode orbital" for o in g["objectives"]))
            self.assertFalse(any(o["text"] == "Tâche finie" for o in g["objectives"]))

            missing = store.find_missing_links(limit=6)
            self.assertGreaterEqual(len(missing), 1)
            self.assertTrue(all("src" in m and "dst" in m and "reason" in m for m in missing))

            # Création nœud + arête + objectifs persistés
            new_nd = store.add_node("Noeud Persistant", "Systeme", content="Test persistance.", link_to_id=g["nodes"][0]["id"])
            self.assertTrue(brain_p.is_file())
            self.assertTrue(store.add_edge(new_nd["id"], g["nodes"][1]["id"]))
            self.assertFalse(store.add_edge(new_nd["id"], g["nodes"][1]["id"]))  # idempotent
            obj = store.add_objective("Relier les clusters", cluster_id="cl_systeme")
            self.assertTrue(store.toggle_objective(obj["id"]))

            # Géométries 3D Planetary & Neural + paliers de zoom
            g2 = store.build_graph()
            layouts = sb.compute_brain_layouts(g2)
            self.assertEqual(set(layouts["nodes"].keys()), {str(n["id"]) for n in g2["nodes"]})
            for rec in layouts["nodes"].values():
                for mode_k in ("planetary", "neural"):
                    self.assertTrue(all(math.isfinite(v) for v in rec[mode_k]))
            self.assertEqual(sb.get_zoom_tier(4.2), "NEAR")
            self.assertEqual(sb.get_zoom_tier(8.5), "MID")
            self.assertEqual(sb.get_zoom_tier(13.0), "FAR")

            # UI SpatialRoomWindow headless GTK + 0 % CPU au repos
            win = sb.SpatialRoomWindow(standalone=False, store=store)
            try:
                self.assertEqual(win.toggle_view_mode(), "neural")
                self.assertEqual(win.toggle_view_mode(), "planetary")
                self.assertTrue(win.toggle_all_links())
                win._toggle_panel(win._obj_box)
                self.assertTrue(win._obj_box.get_visible())
                target_id = str(g2["nodes"][0]["id"])
                win.select_item(target_id, open_dock=True)
                self.assertTrue(win._inspector_box.get_visible())
                self.assertTrue(win._ai_dock_body.get_visible())
                win._run_quick_action("missing_links")
                self.assertTrue(bool(win._insp_ai_lbl.get_text().strip()))

                # Vérifier l'arrêt automatique de la boucle au repos (locked=True + stabilisé)
                win.locked = True
                win._settle_now()
                self.assertFalse(win._tick())
                self.assertEqual(win._tick_id, 0)
            finally:
                win.destroy()

    def test_ui_polish_3d_perf_wofi_avatar_wall_and_steam_fix(self) -> None:
        import importlib.util
        import os
        import cairo

        # 1. Second Brain 3D performance optimization & Hyprland rules
        lua_txt = (REPO_ROOT / "overlay-os" / "hyprland.lua").read_text(encoding="utf-8")
        conf_txt = (REPO_ROOT / "overlay-os" / "hyprland.conf").read_text(encoding="utf-8")
        self.assertIn('name  = "pk-spatial3d"', lua_txt)
        self.assertIn("no_blur = true", lua_txt)
        self.assertIn('name  = "pk-agent-layer"', lua_txt)
        self.assertIn("noblur", conf_txt)
        self.assertIn("pk-agent", conf_txt)

        sb_spec = importlib.util.spec_from_file_location(
            "pk_sb3d_perf_test", str(REPO_ROOT / "overlay-os" / "spatial" / "pk-spatial3d.py")
        )
        assert sb_spec and sb_spec.loader
        sb = importlib.util.module_from_spec(sb_spec)
        sb_spec.loader.exec_module(sb)
        with mock.patch.dict(os.environ, {"PROJECT_K_DRY_RUN": "1"}, clear=False):
            win3d = sb.SpatialRoomWindow(standalone=False)
            try:
                self.assertTrue(win3d._glow_sprites)
                self.assertTrue(any(r.get("points") for r in win3d.layouts.get("rings", [])))
                surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 640, 360)
                cr = cairo.Context(surf)
                with mock.patch.object(win3d.canvas, "get_allocated_width", return_value=640), \
                     mock.patch.object(win3d.canvas, "get_allocated_height", return_value=360):
                    win3d._on_draw(win3d.canvas, cr)
                    bg1 = win3d._bg_cache
                    self.assertIsNotNone(bg1)
                    win3d._on_draw(win3d.canvas, cr)
                    self.assertIs(win3d._bg_cache, bg1)
                    self.assertTrue(win3d._text_ext_cache)
            finally:
                win3d.destroy()

        # 2. Compact Wofi config & CSS
        wofi_cfg = (REPO_ROOT / "overlay-os" / "wofi" / "config").read_text(encoding="utf-8")
        self.assertIn("width=420", wofi_cfg)
        self.assertIn("height=310", wofi_cfg)
        self.assertIn("lines=7", wofi_cfg)
        exp_root = self.troot / "exp_wofi_compact"
        te = ThemeEngine(
            config_path=self.troot / "cfg_wofi_compact.json",
            themes_dir=REPO_ROOT / "config" / "themes",
            export_root=exp_root,
            dry_run=True,
        )
        te.set_active_theme("monochrome-wireframe")
        wofi_css = (exp_root / "overlay-os" / "wofi" / "style.css").read_text(encoding="utf-8")
        self.assertIn("padding: 5px 10px;", wofi_css)
        self.assertIn("border-radius: 12px;", wofi_css)

        # 3. Avatar: zéro infobulle + ancrage dynamique du HUD Agent IA
        av_spec = importlib.util.spec_from_file_location(
            "pk_avatar_pos_test", str(REPO_ROOT / "overlay-os" / "avatar" / "pk-avatar.py")
        )
        assert av_spec and av_spec.loader
        av = importlib.util.module_from_spec(av_spec)
        av_spec.loader.exec_module(av)
        with mock.patch.dict(os.environ, {"PROJECT_K_DRY_RUN": "1"}, clear=False):
            av_win = av.CyberAvatarWindow(theme_engine=te, standalone=False)
            try:
                self.assertIsNone(av_win.get_tooltip_text())
            finally:
                av_win.destroy()

        from app.pk_agent import compute_hud_anchor_from_avatar

        br = compute_hud_anchor_from_avatar(1370, 837, mon_w=1440, mon_h=900)
        self.assertTrue(br["anchor_right"] and br["anchor_bottom"])
        bl = compute_hud_anchor_from_avatar(20, 837, mon_w=1440, mon_h=900)
        self.assertTrue(bl["anchor_left"] and bl["anchor_bottom"])
        tr = compute_hud_anchor_from_avatar(1370, 20, mon_w=1440, mon_h=900)
        self.assertTrue(tr["anchor_right"] and tr["anchor_top"])
        self.assertGreaterEqual(tr["margin_top"], 48)

        # 4. Wallpaper flicker guards (stale skip + flock + j/layers wait)
        w_spec = importlib.util.spec_from_file_location(
            "pk_wall_flicker_test", str(REPO_ROOT / "overlay-os" / "wallpaper" / "pk-wall.py")
        )
        assert w_spec and w_spec.loader
        wm = importlib.util.module_from_spec(w_spec)
        w_spec.loader.exec_module(wm)
        cache_d = self.troot / "wall_cache_flicker"
        cache_d.mkdir(exist_ok=True)
        (cache_d / "desired_ws_wall").write_text("3", encoding="utf-8")
        with mock.patch.dict(os.environ, {"PROJECT_K_CACHE_DIR": str(cache_d)}, clear=False):
            self.assertTrue(wm._is_ws_request_stale(2, force=False))
            self.assertFalse(wm._is_ws_request_stale(3, force=False))
            self.assertFalse(wm._is_ws_request_stale(2, force=True))
        wall_src = (REPO_ROOT / "overlay-os" / "wallpaper" / "pk-wall.py").read_text(encoding="utf-8")
        self.assertIn("flock", wall_src)
        self.assertIn("_wait_swaybg_mapped", wall_src)

        # 5. Steam Arch installer helpers ([multilib] + Vulkan provider per GPU/VM)
        from app.pk_store import _multilib_enabled, detect_steam_arch_deps

        self.assertFalse(_multilib_enabled("#[multilib]\n#Include = /etc/pacman.d/mirrorlist\n"))
        self.assertTrue(_multilib_enabled("[multilib]\nInclude = /etc/pacman.d/mirrorlist\n"))
        sw_deps = detect_steam_arch_deps(env={"LIBGL_ALWAYS_SOFTWARE": "1"}, drm_vendors=["0x1af4"])
        self.assertIn("vulkan-swrast", sw_deps)
        self.assertIn("lib32-vulkan-swrast", sw_deps)
        amd_deps = detect_steam_arch_deps(env={}, drm_vendors=["0x1002"])
        self.assertIn("vulkan-radeon", amd_deps)
        self.assertIn("lib32-vulkan-radeon", amd_deps)
        intel_deps = detect_steam_arch_deps(env={}, drm_vendors=["0x8086"])
        self.assertIn("vulkan-intel", intel_deps)
        self.assertIn("lib32-vulkan-intel", intel_deps)

    def test_arrow_keynav_rounded_windows_titles_and_second_brain_v2(self) -> None:
        import importlib.util
        import os

        # 1. Navigation spatiale universelle aux flèches
        from app.pk_keynav import pick_spatial_target
        from app.pk_widgets import CyberSwitch, SegmentedSlider

        grid_rects = [
            (0.0, 0.0, 100.0, 32.0),    # 0 top-left
            (120.0, 0.0, 100.0, 32.0),  # 1 top-right
            (0.0, 50.0, 100.0, 32.0),   # 2 bottom-left
            (120.0, 50.0, 100.0, 32.0), # 3 bottom-right
        ]
        self.assertEqual(pick_spatial_target(None, grid_rects, "Down"), 0)
        self.assertEqual(pick_spatial_target(None, grid_rects, "Up"), 3)
        self.assertEqual(pick_spatial_target(0, grid_rects, "Right"), 1)
        self.assertEqual(pick_spatial_target(0, grid_rects, "Down"), 2)
        self.assertEqual(pick_spatial_target(3, grid_rects, "Up"), 1)
        self.assertEqual(pick_spatial_target(3, grid_rects, "Left"), 2)
        self.assertEqual(pick_spatial_target(3, grid_rects, "Right"), 0)  # wrap-around

        sw = CyberSwitch(active=False)
        self.assertTrue(sw.get_can_focus())
        sl = SegmentedSlider(0, 100, 10, 40, interactive=True)
        self.assertTrue(sl.get_can_focus())
        ev_r = type("Ev", (), {"keyval": Gdk.KEY_Right})()
        ev_l = type("Ev", (), {"keyval": Gdk.KEY_Left})()
        self.assertTrue(sl._on_key(sl, ev_r))
        self.assertGreater(sl.get_value(), 40.0)
        val_after_r = sl.get_value()
        self.assertTrue(sl._on_key(sl, ev_l))
        self.assertLess(sl.get_value(), val_after_r)
        sw.destroy()
        sl.destroy()

        # 2. Mode fenêtres arrondies + CSS :focus propre
        exp_root = self.troot / "exp_round_mode"
        te = ThemeEngine(
            config_path=self.troot / "cfg_round_mode.json",
            themes_dir=REPO_ROOT / "config" / "themes",
            export_root=exp_root,
            dry_run=True,
        )
        te.set_active_theme("monochrome-wireframe")
        self.assertEqual(te.set_window_rounding_mode("rounded", reload=False), "rounded")
        hc_round = (exp_root / "overlay-os" / "hyprland-colors.conf").read_text(encoding="utf-8")
        lk_round = (exp_root / "overlay-os" / "lock" / "hyprlock-colors.conf").read_text(encoding="utf-8")
        self.assertIn("rounding = 12", hc_round)
        self.assertIn("$pk_rounding = 12", lk_round)
        css_round = te.build_gtk_css()
        self.assertIn("border-radius: 12px;", css_round)
        self.assertIn(":focus", css_round)

        self.assertEqual(te.set_window_rounding_mode("sharp", reload=False), "sharp")
        hc_sharp = (exp_root / "overlay-os" / "hyprland-colors.conf").read_text(encoding="utf-8")
        self.assertIn("rounding = 2", hc_sharp)
        te.set_active_theme("neon-hud")
        hc_neon_sharp = (exp_root / "overlay-os" / "hyprland-colors.conf").read_text(encoding="utf-8")
        self.assertIn("rounding = 0", hc_neon_sharp)
        te.set_active_theme("stealth-glass")
        self.assertNotIn("rgba(255, 255, 255,", te.build_gtk_css())

        # Boutons arrondi/angles nets exposés dans Paramètres + titre simplifié
        set_spec = importlib.util.spec_from_file_location(
            "pk_set_round_test", str(REPO_ROOT / "overlay-os" / "settings" / "pk-settings.py")
        )
        assert set_spec and set_spec.loader
        sm = importlib.util.module_from_spec(set_spec)
        set_spec.loader.exec_module(sm)
        with mock.patch.dict(os.environ, {"PROJECT_K_DRY_RUN": "1"}, clear=False):
            swin = sm.SettingsWindow(theme_engine=te, standalone=False)
            try:
                self.assertEqual(swin.lbl_title.get_text(), "Paramètres")
                self.assertTrue(hasattr(swin, "btn_round_soft"))
                self.assertTrue(hasattr(swin, "btn_round_sharp"))
                self.assertTrue(getattr(swin, "_pk_arrow_nav_installed", False))
            finally:
                swin.destroy()

        # 3. Second Cerveau v2 : branches équilibrées, zéro étoiles, lien/fusion/déplacement/suppression/menu clic droit
        sb_spec = importlib.util.spec_from_file_location(
            "pk_sb_v2_test", str(REPO_ROOT / "overlay-os" / "spatial" / "pk-spatial3d.py")
        )
        assert sb_spec and sb_spec.loader
        sb = importlib.util.module_from_spec(sb_spec)
        sb_spec.loader.exec_module(sb)
        sb_src = (REPO_ROOT / "overlay-os" / "spatial" / "pk-spatial3d.py").read_text(encoding="utf-8")
        self.assertNotIn("carousel", sb_src.lower())
        self.assertIn("_open_context_menu", sb_src)

        starter = sb._default_starter_data()
        cl_names = {c["name"] for c in starter["clusters"]}
        self.assertEqual(cl_names, {"Machine & Système", "Projets", "Connaissances & IA"})
        self.assertLessEqual(len(starter["nodes"]), 8)
        self.assertNotIn("Projet Alpha", cl_names)
        self.assertNotIn("Projet Beta", cl_names)
        self.assertEqual(sb.compute_brain_layouts(starter)["stars"], [])

        b_path = self.troot / "sb_v2.json"
        empty_notes = self.troot / "sb_v2_notes"
        empty_notes.mkdir(exist_ok=True)
        with mock.patch.dict(os.environ, {"PROJECT_K_DRY_RUN": "1", "PROJECT_K_SECOND_BRAIN_PATH": str(b_path)}, clear=False):
            st = sb.SecondBrainStore(brain_path=b_path, notes_dir=empty_notes, kanban_path=self.troot / "none_kb.json")
            new_cl = st.add_cluster("Projet Gamma")
            self.assertEqual(new_cl["name"], "Projet Gamma")
            n_a = st.add_node("Idée A", "Projet Gamma", content="Contenu A", create_markdown=False)
            n_b = st.add_node("Idée B", "Projet Gamma", content="Contenu B", create_markdown=False)
            n_c = st.add_node("Idée C", "Connaissances & IA", content="Contenu C", create_markdown=False)
            self.assertTrue(st.add_edge(n_a["id"], n_c["id"]))
            self.assertTrue(st.move_node_to_cluster(n_c["id"], new_cl["id"]))
            self.assertTrue(st.set_node_custom_pos(n_b["id"], (1.5, 2.0, -0.5)))
            lay = sb.compute_brain_layouts(st.build_graph())
            self.assertEqual(lay["nodes"][n_b["id"]]["planetary"], (1.5, 2.0, -0.5))
            st.reset_custom_positions()
            self.assertNotEqual(sb.compute_brain_layouts(st.build_graph())["nodes"][n_b["id"]]["planetary"], (1.5, 2.0, -0.5))

            merged = st.merge_nodes(n_a["id"], n_b["id"])
            self.assertIsNotNone(merged)
            self.assertIn("Contenu A", merged["content"])
            self.assertIn("Contenu B", merged["content"])
            g_after = st.build_graph()
            ids_after = {str(n["id"]) for n in g_after["nodes"]}
            self.assertNotIn(n_a["id"], ids_after)
            self.assertIn(n_b["id"], ids_after)
            self.assertTrue(any({e["src"], e["dst"]} == {n_b["id"], n_c["id"]} for e in g_after["edges"]))
            self.assertTrue(st.remove_edge(n_b["id"], n_c["id"]))
            self.assertTrue(st.delete_node(n_c["id"]))

            win3d = sb.SpatialRoomWindow(standalone=False, store=st)
            try:
                self.assertEqual(win3d._set_tool_mode("link"), "link")
                self.assertEqual(win3d._set_tool_mode("merge"), "merge")
                self.assertEqual(win3d._set_tool_mode("select"), "select")
                win3d.locked = True
                win3d._settle_now()
                self.assertEqual(win3d._tick_id, 0)
            finally:
                win3d.destroy()

    def test_notify_agent_avatar_brain_ai_animations_and_annual_clock(self) -> None:
        import importlib.util
        import json as _json
        import math
        import os

        # 1. Notifications : bouton "+ tester" retiré, CSS arrondi moderne synchronisé au thème
        n_spec = importlib.util.spec_from_file_location(
            "pk_notify_rework_t", str(REPO_ROOT / "overlay-os" / "notify" / "pk-notify.py")
        )
        assert n_spec and n_spec.loader
        nmod = importlib.util.module_from_spec(n_spec)
        n_spec.loader.exec_module(nmod)
        exp_n = self.troot / "exp_notify_rw"
        te = ThemeEngine(
            config_path=self.troot / "cfg_notify_rw.json",
            themes_dir=REPO_ROOT / "config" / "themes",
            export_root=exp_n,
            dry_run=True,
        )
        te.set_active_theme("monochrome-wireframe")
        te.set_window_rounding_mode("rounded", reload=False)
        css_n = nmod._build_notify_css(te)
        self.assertIn("border-radius: 12px;", css_n)
        self.assertIn("border-radius: 7px;", css_n)
        st_n = nmod.NotificationStore(state_path=self.troot / "n_rw.json", persist=False)
        cwin = nmod.NotificationCenterWindow(st_n, theme_engine=te, standalone=False)
        try:
            self.assertIn("NOTIFICATIONS", cwin.lbl_title.get_text())
            labels = []

            def _walk_lbls(w):
                if isinstance(w, Gtk.Button):
                    labels.append(w.get_label() or "")
                if isinstance(w, Gtk.Container):
                    for ch in w.get_children():
                        _walk_lbls(ch)

            _walk_lbls(cwin)
            self.assertFalse(any("tester" in lb.lower() for lb in labels))
        finally:
            cwin.destroy()

        # 2. Agent IA : fenêtre flottante déplaçable unique (zéro double bordure .pk-hud-shell)
        from app.pk_agent import AgentWindow, compute_agent_window_xy

        tx, ty = compute_agent_window_xy(1300, 820, mon_w=1440, mon_h=900, win_w=460, win_h=560)
        self.assertGreaterEqual(tx, 12)
        self.assertGreaterEqual(ty, 48)
        self.assertLessEqual(tx + 460, 1440)
        self.assertLessEqual(ty + 560, 900)
        with mock.patch.dict(os.environ, {"PROJECT_K_DRY_RUN": "1"}, clear=False):
            agw = AgentWindow(theme_engine=te, standalone=False)
            try:
                self.assertFalse(agw._hud_mode)
                nested_hud = []

                def _walk_cls(w):
                    if w.get_style_context().has_class("pk-hud-shell"):
                        nested_hud.append(w)
                    if isinstance(w, Gtk.Container):
                        for ch in w.get_children():
                            _walk_cls(ch)

                _walk_cls(agw.body_box)
                self.assertEqual(nested_hud, [])
            finally:
                agw.destroy()

        # 3. Avatar : masquage sans téléportation + ignoré par Super+Flèches
        av_spec = importlib.util.spec_from_file_location(
            "pk_av_mask_t", str(REPO_ROOT / "overlay-os" / "avatar" / "pk-avatar.py")
        )
        assert av_spec and av_spec.loader
        av = importlib.util.module_from_spec(av_spec)
        av_spec.loader.exec_module(av)
        with mock.patch.dict(os.environ, {"PROJECT_K_DRY_RUN": "1"}, clear=False):
            avw = av.CyberAvatarWindow(theme_engine=te, standalone=False)
            try:
                avw.set_masked(True)
                self.assertTrue(avw._masked)
                avw.set_masked(False)
                self.assertFalse(avw._masked)
            finally:
                avw.destroy()

        hw_spec = importlib.util.spec_from_file_location(
            "pk_hw_ign_t", str(REPO_ROOT / "overlay-os" / "scripts" / "pk-hw.py")
        )
        assert hw_spec and hw_spec.loader
        hw = importlib.util.module_from_spec(hw_spec)
        hw_spec.loader.exec_module(hw)
        self.assertTrue(hw.is_ignorable_overlay_window({"title": "PROJECT_K // AVATAR", "class": "pk-avatar.py"}))
        self.assertFalse(hw.is_ignorable_overlay_window({"title": "Terminal", "class": "kitty"}))

        # 4. Second Cerveau 3D : taille proportionnelle, sous-nœuds compacts, export IA & outils Agent
        sb_spec = importlib.util.spec_from_file_location(
            "pk_sb_ai_t", str(REPO_ROOT / "overlay-os" / "spatial" / "pk-spatial3d.py")
        )
        assert sb_spec and sb_spec.loader
        sb = importlib.util.module_from_spec(sb_spec)
        sb_spec.loader.exec_module(sb)
        self.assertGreater(
            sb.compute_node_visual_radius("node", 5, 6.0),
            sb.compute_node_visual_radius("node", 0, 6.0),
        )
        self.assertGreater(
            sb.compute_node_visual_radius("cluster", 6, 6.0),
            sb.compute_node_visual_radius("cluster", 1, 6.0),
        )
        bp = self.troot / "sb_ai_ctx.json"
        empty_n = self.troot / "sb_ai_notes"
        empty_n.mkdir(exist_ok=True)
        # Migration douce de l'ancien starter uniquement si 100% starter
        bp.write_text(
            _json.dumps({
                "clusters": [{"id": "cl_projet_alpha", "name": "Projet Alpha", "color_slot": 0}],
                "nodes": [{"id": "n_a", "title": "Arch", "cluster_id": "cl_projet_alpha", "source": "starter", "content": ""}],
                "edges": [],
                "objectives": [],
                "prefs": {},
            }),
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, {"PROJECT_K_DRY_RUN": "1", "PROJECT_K_SECOND_BRAIN_PATH": str(bp)}, clear=False):
            st_b = sb.SecondBrainStore(brain_path=bp, notes_dir=empty_n, kanban_path=self.troot / "no_kb.json")
            g_mig = st_b.build_graph()
            self.assertNotIn("cl_projet_alpha", {c["id"] for c in g_mig["clusters"]})
            parent = g_mig["nodes"][0]
            kid = st_b.add_node("Sous-fiche", "Machine & Système", content="Détail matériel", create_markdown=False, parent_id=parent["id"])
            g_sub = st_b.build_graph()
            lay = sb.compute_brain_layouts(g_sub)
            p_pos = lay["nodes"][parent["id"]]["planetary"]
            k_pos = lay["nodes"][kid["id"]]["planetary"]
            dist_pk = math.sqrt(sum((a - b) ** 2 for a, b in zip(p_pos, k_pos)))
            self.assertLess(dist_pk, 1.0)
            ctx_txt = st_b.export_ai_context()
            self.assertIn("Machine & Système", ctx_txt)
            self.assertIn("Sous-fiche", ctx_txt)

            from app.ai_agent import ProjectKAIAgent
            from app.storage_engine import StorageEngine

            se = StorageEngine(config_path=te.config_path)
            ag = ProjectKAIAgent(te, se)
            sys_ctx = ag._build_system_context()
            self.assertIn("BASE DE CONNAISSANCES", sys_ctx)
            self.assertIn("Sous-fiche", sys_ctx)
            up = ag.execute_tool("upsert_brain_node", {"title": "Préférence Audio", "cluster": "Machine & Système", "content": "Casque USB"})
            self.assertTrue(up["ok"])
            rd = ag.execute_tool("read_second_brain", {"query": "casque"})
            self.assertTrue(rd["ok"] and len(rd["nodes"]) == 1)

        # 5. Horloge : mémos annuels récurrents + onglet Importants (sans Chronomètre)
        from datetime import datetime as _dt

        cal_p = self.troot / "cal_annual.json"
        cst = CalendarStore(cal_p)
        cst.add_event("2026-07-14", "Fête annuelle", yearly=True, important=True)
        self.assertEqual(len(cst.get_day("2026-07-14")), 1)
        self.assertEqual(len(cst.get_day("2027-07-14")), 1)
        self.assertIn(14, cst.get_month_marked_days(2028, 7))
        cst.toggle_event("2026-07-14", 0)
        self.assertTrue(cst.get_day("2026-07-14")[0]["done"])
        self.assertFalse(cst.get_day("2027-07-14")[0]["done"])
        imps = cst.list_important_events(today=_dt(2026, 7, 10))
        self.assertEqual(len(imps), 1)
        self.assertEqual(imps[0]["days_until"], 4)
        with mock.patch.dict(os.environ, {"PROJECT_K_DRY_RUN": "1"}, clear=False):
            c_win = ClockWindow(calendar_path=cal_p, theme_engine=te, standalone=False, start_timer=False)
            try:
                self.assertIn("imp", c_win._tab_btns)
                self.assertEqual(c_win._tab_btns["imp"].get_label(), "Importants")
                self.assertNotIn("sw", c_win._tab_btns)
            finally:
                c_win.destroy()

        # 6. Barre supérieure : mini gestionnaire filtré sur le bureau actif
        bar_spec = importlib.util.spec_from_file_location(
            "pk_bar_tasks_t", str(REPO_ROOT / "overlay-os" / "bar" / "pk-bar.py")
        )
        assert bar_spec and bar_spec.loader
        bar_mod = importlib.util.module_from_spec(bar_spec)
        bar_spec.loader.exec_module(bar_mod)
        sample_clients = [
            {"address": "0x1", "title": "Kitty", "class": "kitty", "mapped": True, "workspace": {"id": 1, "name": "1"}},
            {"address": "0x2", "title": "Zen", "class": "zen", "mapped": True, "workspace": {"id": 2, "name": "2"}},
            {"address": "0x3", "title": "Notes", "class": "pk_notes", "mapped": True, "workspace": {"id": -99, "name": "special:minimized"}},
            {"address": "0x4", "title": "PROJECT_K // AVATAR", "class": "pk-avatar.py", "mapped": True, "workspace": {"id": 1, "name": "1"}},
        ]
        ws1 = bar_mod.filter_workspace_tasks(sample_clients, 1, {"0x3": 1}, active_addr="0x1")
        self.assertEqual([t["address"] for t in ws1], ["0x1", "0x3"])
        self.assertTrue(ws1[0]["active"] and ws1[1]["minimized"])
        ws2 = bar_mod.filter_workspace_tasks(sample_clients, 2, {"0x3": 1}, active_addr="0x2")
        self.assertEqual([t["address"] for t in ws2], ["0x2"])

        # 7. Wofi (flèche ▸ + transparence synchronisée) & noms .desktop simplifiés
        wofi_cfg = (REPO_ROOT / "overlay-os" / "wofi" / "config").read_text(encoding="utf-8")
        self.assertIn("prompt=▸", wofi_cfg)
        self.assertIn("pre_display_cmd=", wofi_cfg)
        te.set_opacity(0.30)
        wofi_css = (exp_n / "overlay-os" / "wofi" / "style.css").read_text(encoding="utf-8")
        self.assertIn("0.30", wofi_css)
        self.assertIn("0.26", wofi_css)  # 0.30 * 0.85 = 0.255 -> 0.26 (plus clampé à 0.55)
        inst_sh = (REPO_ROOT / "install.sh").read_text(encoding="utf-8")
        self.assertIn("Name=Fichiers · K", inst_sh)
        self.assertIn("Terminal · K", inst_sh)
        self.assertNotIn("Project_K Central Core", inst_sh)

        # 8. App Finder (journal à droite + barre de progression) & pin = false global
        from app.pk_store import StoreWindow, parse_install_progress

        self.assertAlmostEqual(parse_install_progress("(3/10) installing steam"), 0.3, places=2)
        self.assertAlmostEqual(parse_install_progress("downloading 75%"), 0.75, places=2)
        self.assertIsNone(parse_install_progress("simple log line"))
        with mock.patch.dict(os.environ, {"PROJECT_K_DRY_RUN": "1"}, clear=False):
            stw = StoreWindow(theme_engine=te, standalone=False)
            try:
                self.assertTrue(hasattr(stw, "log_panel"))
                self.assertTrue(hasattr(stw, "progress_bar"))
            finally:
                stw.destroy()
        lua_txt = (REPO_ROOT / "overlay-os" / "hyprland.lua").read_text(encoding="utf-8")
        self.assertIn("pin = false", lua_txt)

    def test_avatar_region_agent_settings_notify_icons_and_walld(self) -> None:
        import importlib.util
        import os
        from unittest import mock

        import cairo

        te = ThemeEngine(
            config_path=self.troot / "cfg_round2.json",
            themes_dir=REPO_ROOT / "themes",
            export_root=self.troot / "exp_round2",
            dry_run=True,
        )

        # 1. Avatar IA : région d'entrée restaurée explicitement après démasquage
        av_spec = importlib.util.spec_from_file_location(
            "pk_avatar_reg_t", str(REPO_ROOT / "overlay-os" / "avatar" / "pk-avatar.py")
        )
        assert av_spec and av_spec.loader
        av_mod = importlib.util.module_from_spec(av_spec)
        av_spec.loader.exec_module(av_mod)
        av_win = av_mod.CyberAvatarWindow(theme_engine=te, standalone=False)
        try:
            self.assertTrue(av_win._input_region_active)
            av_win.set_masked(True)
            self.assertFalse(av_win._input_region_active)
            av_win.set_masked(False)
            self.assertTrue(av_win._input_region_active)
        finally:
            av_win.destroy()

        # 2. Agent IA : page Paramètres dédiée, en-tête allégé & icônes Cairo (zéro emoji SMP tofu)
        from app.ai_agent import ProjectKAIAgent
        from app.pk_agent import AgentWindow, _AgentIcon
        from app.storage_engine import StorageEngine

        for src_p in (REPO_ROOT / "app" / "pk_agent.py", REPO_ROOT / "overlay-os" / "avatar" / "pk-avatar.py"):
            src_txt = src_p.read_text(encoding="utf-8")
            smp = [ch for ch in src_txt if ord(ch) >= 0x1F000]
            self.assertEqual(smp, [], f"SMP emoji tofu found in {src_p}: {smp}")

        se = StorageEngine(config_path=te.config_path)
        ag = ProjectKAIAgent(te, se)
        ag_win = AgentWindow(theme_engine=te, storage_engine=se, ai_agent=ag, standalone=False)
        try:
            self.assertTrue(hasattr(ag_win, "btn_settings"))
            self.assertIsNotNone(ag_win.view_stack.get_child_by_name("settings"))
            self.assertEqual(ag_win.view_stack.get_visible_child_name(), "chat")
            ag_win._toggle_settings_view()
            self.assertEqual(ag_win.view_stack.get_visible_child_name(), "settings")
            ag_win._toggle_settings_view()
            self.assertEqual(ag_win.view_stack.get_visible_child_name(), "chat")
            for attr in ("btn_model", "btn_connect", "btn_voice_set", "btn_tts", "sw_swarm", "btn_brain", "_btn_clear"):
                w = getattr(ag_win, attr)
                self.assertIsNotNone(w.get_parent(), f"{attr} should be attached inside settings page")
            self.assertIsInstance(ag_win._ico_voice, _AgentIcon)
            self.assertIsInstance(ag_win._ico_tts, _AgentIcon)
            self.assertIsInstance(ag_win._ico_clear, _AgentIcon)
            self.assertIsInstance(ag_win._ico_settings, _AgentIcon)
            self.assertIsInstance(ag_win._ico_send, _AgentIcon)
            self.assertEqual(ag_win._ico_voice.kind, "mic")
            self.assertEqual(ag_win._ico_settings.kind, "settings")
            self.assertEqual(ag_win._ico_send.kind, "send")
            self.assertGreaterEqual(ag_win._ico_settings._size, 17)
            self.assertGreaterEqual(ag_win._ico_voice._size, 17)
            init_tts = ag_win._tts_enabled
            ag_win._toggle_tts()
            self.assertEqual(ag_win._tts_enabled, not init_tts)
            self.assertEqual(ag_win._ico_tts.kind, "vol_on" if ag_win._tts_enabled else "vol_off")
            self.assertEqual(ag_win._lbl_tts.get_text(), "Actif" if ag_win._tts_enabled else "Coupé")
            ag_win._toggle_tts()
            self.assertEqual(ag_win._tts_enabled, init_tts)
            self.assertEqual(ag_win._ico_tts.kind, "vol_on" if init_tts else "vol_off")
            self.assertEqual(ag_win._lbl_tts.get_text(), "Actif" if init_tts else "Coupé")
            surf_a = cairo.ImageSurface(cairo.FORMAT_ARGB32, 24, 24)
            ctx_a = cairo.Context(surf_a)
            for kind in ("mic", "stop", "vol_on", "vol_off", "trash", "paste", "settings", "send"):
                ico_a = _AgentIcon(kind, size=18)
                ico_a._on_draw(ico_a, ctx_a)
        finally:
            ag_win.destroy()

        # 2b. Taille proportionnelle des boutons fenêtre, _SettingsGearIcon, et zéro emoji tofu global
        gtk_css = te.build_gtk_css()
        self.assertIn("min-width: 26px;", gtk_css)
        self.assertIn("font-size: 13.5px;", gtk_css)
        self.assertIn("min-height: 24px;", gtk_css)
        self.assertIn("class _SettingsGearIcon", (REPO_ROOT / "app" / "main.py").read_text(encoding="utf-8"))

        tofu_chars = set("\u26d3\u2728\U0001f399\U0001f4bb\U0001f4c1\U0001f4c2\U0001f4cb\U0001f4cc\U0001f507\U0001f50a\U0001f5d1\U0001f6e1")
        for root_dir in (REPO_ROOT / "app", REPO_ROOT / "overlay-os"):
            for fp in root_dir.rglob("*.py"):
                if fp.name == "pk_voice.py":
                    continue
                for idx_l, ln in enumerate(fp.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                    if ln.strip().startswith("#"):
                        continue
                    hits = [ch for ch in ln if ch in tofu_chars]
                    self.assertEqual(hits, [], f"Tofu glyph {hits} in {fp}:{idx_l}")

        # 2c. Audio : multi-ports (Haut-parleurs / Casque sur la même carte) + entrées micro (sans .monitor)
        import app.pk_sysutils as pksu

        sample_sinks = (
            "Sink #1\n"
            "\tName: alsa_output.pci-0000_00_1f.3.analog-stereo\n"
            "\tDescription: Built-in Audio Analog Stereo\n"
            "\tPorts:\n"
            "\t\tanalog-output-speaker: Speakers (type: Speaker, priority: 100, availability unknown)\n"
            "\t\tanalog-output-headphones: Headphones (type: Headphones, priority: 200, available)\n"
            "\tActive Port: analog-output-headphones\n"
        )
        parsed_s = pksu._parse_pactl_devices(sample_sinks, "alsa_output.pci-0000_00_1f.3.analog-stereo", skip_monitors=False)
        self.assertEqual(len(parsed_s), 2)
        self.assertTrue(any("Haut-parleurs" in d["label"] and not d["active"] for d in parsed_s))
        self.assertTrue(any("Casque / Écouteurs" in d["label"] and d["active"] for d in parsed_s))

        sample_sources = (
            "Source #1\n"
            "\tName: alsa_output.pci-0000_00_1f.3.analog-stereo.monitor\n"
            "\tDescription: Monitor of Built-in Audio\n"
            "Source #2\n"
            "\tName: alsa_input.pci-0000_00_1f.3.analog-stereo\n"
            "\tDescription: Built-in Audio Analog Stereo\n"
            "\tPorts:\n"
            "\t\tanalog-input-internal-mic: Internal Microphone (type: Mic, priority: 8900, available)\n"
            "\t\tanalog-input-headset-mic: Headset Microphone (type: Headset, priority: 8800, not available)\n"
            "\tActive Port: analog-input-internal-mic\n"
        )
        parsed_in = pksu._parse_pactl_devices(sample_sources, "alsa_input.pci-0000_00_1f.3.analog-stereo", skip_monitors=True)
        self.assertEqual(len(parsed_in), 2)
        self.assertTrue(all(".monitor" not in d["id"] for d in parsed_in))
        self.assertTrue(any("Micro interne" in d["label"] and d["active"] for d in parsed_in))
        self.assertTrue(any("débranché" in d["label"] and not d["active"] for d in parsed_in))

        aud_spec = importlib.util.spec_from_file_location("pk_audio_dev_t", str(REPO_ROOT / "overlay-os" / "audio" / "pk-audio.py"))
        assert aud_spec and aud_spec.loader
        aud_mod = importlib.util.module_from_spec(aud_spec)
        aud_spec.loader.exec_module(aud_mod)
        awin = aud_mod.AudioControlWindow(standalone=False)
        try:
            self.assertTrue(hasattr(awin, "sinks_box"))
            self.assertTrue(hasattr(awin, "sources_box"))
        finally:
            awin.destroy()

        # 2d. Dates importantes améliorées (éditeur unifié, heures, répétition mensuelle/annuelle, rappels)
        from datetime import datetime as _dt_imp
        from app.pk_clock import parse_important_date_input, parse_time_input

        d_ok, e_ok = parse_important_date_input("14/07", "2026-01-01", ref_year=2026)
        self.assertEqual((d_ok, e_ok), ("2026-07-14", ""))
        d_bad, e_bad = parse_important_date_input("32/13", "2026-01-01", ref_year=2026)
        self.assertIsNone(d_bad)
        self.assertIn("invalide", e_bad.lower())
        self.assertEqual(parse_time_input("14h30"), ("14:30", ""))
        self.assertEqual(parse_time_input(""), ("", ""))
        self.assertIsNone(parse_time_input("29:99")[0])
        cst2 = CalendarStore(self.troot / "cal_imp_v2.json")
        cst2.add_event("2026-12-25", "Anniv", yearly=True, important=True, category="birthday", remind_days=3, time_str="18:00")
        cst2.add_event("2027-02-01", "Loyer", important=True, category="bill", remind_days=7, repeat="monthly")
        self.assertIn(1, cst2.get_month_marked_days(2027, 5))
        due = cst2.upcoming_reminders(today=_dt_imp(2026, 12, 23))
        self.assertEqual([x["text"] for x in due], ["Anniv"])
        self.assertTrue(
            cst2.update_important_event("ANNUAL-12-25", 0, text="Anniv Léa", category="birthday", remind_days=7)
        )
        self.assertEqual(cst2.list_important_events(today=_dt_imp(2026, 12, 23))[0]["text"], "Anniv Léa")
        self.assertEqual(cst2.list_important_events(today=_dt_imp(2026, 12, 23))[0]["remind_days"], 7)
        with mock.patch.dict(os.environ, {"PROJECT_K_DRY_RUN": "1"}, clear=False):
            cw_ed = ClockWindow(calendar_path=self.troot / "cal_imp_v2.json", theme_engine=te, standalone=False, start_timer=False)
            try:
                self.assertTrue(hasattr(cw_ed, "btn_cal_new"))
                self.assertTrue(hasattr(cw_ed, "btn_imp_new"))
                cw_ed.open_event_editor(default_important=True, return_tab="imp")
                self.assertEqual(cw_ed.stack.get_visible_child_name(), "editor")
                cw_ed._close_event_editor()
                self.assertEqual(cw_ed.stack.get_visible_child_name(), "imp")
            finally:
                cw_ed.destroy()

        # 3. Notifications & barre : petits boutons icônes Cairo vectoriels (bell/bell_off/trash/close)
        n_spec = importlib.util.spec_from_file_location(
            "pk_notify_ico_t", str(REPO_ROOT / "overlay-os" / "notify" / "pk-notify.py")
        )
        assert n_spec and n_spec.loader
        n_mod = importlib.util.module_from_spec(n_spec)
        n_spec.loader.exec_module(n_mod)
        n_store = n_mod.NotificationStore(state_path=self.troot / "notif_ico.json", persist=False)
        cwin = n_mod.NotificationCenterWindow(n_store, theme_engine=te, standalone=False)
        try:
            self.assertIsInstance(cwin._ico_dnd, n_mod._NotifyIcon)
            self.assertGreaterEqual(cwin._ico_dnd.get_size_request()[0], 16)
            self.assertGreaterEqual(cwin._ico_clear.get_size_request()[0], 16)
            self.assertGreaterEqual(cwin._ico_close.get_size_request()[0], 16)
            self.assertIsNone(cwin.btn_dnd.get_label())
            self.assertIn("NOTIFICATIONS", cwin.lbl_title.get_text())
            self.assertEqual(cwin._ico_dnd.kind, "bell")
            n_store.set_dnd(True)
            cwin.refresh()
            self.assertEqual(cwin._ico_dnd.kind, "bell_off")
            surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 24, 24)
            ctx = cairo.Context(surf)
            for k in ("bell", "bell_off", "trash", "close"):
                n_mod._NotifyIcon(k, (244, 244, 245), size=17)._on_draw(cwin._ico_dnd, ctx)
        finally:
            cwin.destroy()

        bar_spec = importlib.util.spec_from_file_location(
            "pk_bar_ico_t", str(REPO_ROOT / "overlay-os" / "bar" / "pk-bar.py")
        )
        assert bar_spec and bar_spec.loader
        bar_mod = importlib.util.module_from_spec(bar_spec)
        bar_spec.loader.exec_module(bar_mod)
        ico_n = bar_mod.BarVectorIcon("notif", (0.0, 0.94, 1.0), (0.95, 0.95, 0.98))
        ico_n.set_state(value=3, muted=False)
        surf_b = cairo.ImageSurface(cairo.FORMAT_ARGB32, 24, 24)
        ico_n._on_draw(ico_n, cairo.Context(surf_b))
        ico_n.set_state(value=0, muted=True)
        ico_n._on_draw(ico_n, cairo.Context(surf_b))
        for bkind in ("menu", "power", "ram", "net", "vol", "bat"):
            bi = bar_mod.BarVectorIcon(bkind, (0.0, 0.94, 1.0), (0.95, 0.95, 0.98))
            if bkind in ("menu", "power"):
                self.assertEqual(bi.get_size_request(), (18, 18))
            bi._on_draw(bi, cairo.Context(surf_b))

        # 4. Fond d'écran 0-flicker : pk-walld + reload=False sur changement bureau + règles no_anim
        import inspect

        wall_p = REPO_ROOT / "overlay-os" / "wallpaper" / "pk-wall.py"
        wall_spec = importlib.util.spec_from_file_location("pk_wall_d_t", str(wall_p))
        assert wall_spec and wall_spec.loader
        wall_mod = importlib.util.module_from_spec(wall_spec)
        wall_spec.loader.exec_module(wall_mod)
        ws_src = inspect.getsource(wall_mod.apply_workspace_wallpaper)
        self.assertIn("reload=False", ws_src)
        self.assertNotIn("reload=True", ws_src)
        self.assertNotIn('pkill", "-f", "native/bin/pk-wall"', wall_p.read_text(encoding="utf-8"))
        with mock.patch.dict(os.environ, {"PROJECT_K_WALL_SOCK_PATH": str(self.troot / "wall.sock")}, clear=False):
            self.assertEqual(wall_mod._walld_sock_path(), self.troot / "wall.sock")
        self.assertTrue((REPO_ROOT / "native" / "pk-walld.c").is_file())
        lua_txt = (REPO_ROOT / "overlay-os" / "hyprland.lua").read_text(encoding="utf-8")
        conf_txt = (REPO_ROOT / "overlay-os" / "hyprland.conf").read_text(encoding="utf-8")
        self.assertIn("pk-wallpaper", lua_txt)
        self.assertIn("no_anim = true", lua_txt)
        self.assertIn("pk-wallpaper", conf_txt)
        self.assertIn("no_anim on", conf_txt)

    def test_no_deprecated_gemini_defaults(self) -> None:
        """Garde anti-régression : aucun défaut gemini-2.5-flash / gemini-2.0-flash / preview-tts dans le code."""
        targets = [
            *REPO_ROOT.joinpath("app").rglob("*.py"),
            *REPO_ROOT.joinpath("overlay-os").rglob("*.py"),
            REPO_ROOT / "config" / "settings.json",
            REPO_ROOT / "pkctl",
            REPO_ROOT / "zen-custom" / "startpage" / "index.html",
        ]
        legacy_tokens = ("gemini-2.5-flash", "gemini-2.0-flash", "gemini-2.5-flash-preview-tts")
        offenders = []
        for path in targets:
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            txt = path.read_text(encoding="utf-8", errors="ignore")
            in_dep_map = False
            for idx, line in enumerate(txt.splitlines(), 1):
                if path.name == "ai_agent.py":
                    if "DEPRECATED_GEMINI_MODEL_MAP" in line:
                        in_dep_map = True
                        continue
                    if in_dep_map:
                        if line.strip() == "}":
                            in_dep_map = False
                        continue
                if any(tok in line for tok in legacy_tokens):
                    offenders.append(f"{path.relative_to(REPO_ROOT)}:{idx}: {line.strip()}")
        self.assertEqual(offenders, [], f"Modèles Gemini obsolètes détectés :\n" + "\n".join(offenders))

    def test_ram_optimization_shelld_agent_exit_and_memory_trim(self) -> None:
        """Garde RAM : pk-shelld C unifié, pk-walld CACHE_CAP 2, agent non-résident, trim_process_memory."""
        import importlib.util
        import json
        import os
        from unittest import mock

        # 1. Helper mémoire Python
        from app.pk_mem import trim_process_memory

        self.assertIsInstance(trim_process_memory(), bool)

        # 2. ThemeEngine écrit theme-runtime.conf sans altérer les 7 clés de retour
        te = ThemeEngine(
            config_path=self.troot / "cfg_ram.json",
            themes_dir=REPO_ROOT / "config" / "themes",
            export_root=self.troot / "exp_ram",
            dry_run=True,
        )
        exported = te.export_system_configs()
        self.assertEqual(set(exported.keys()), {"kitty", "wofi", "hyprland", "hyprlock", "hud", "zen", "startpage"})
        rt_conf = self.troot / "exp_ram" / "overlay-os" / "theme-runtime.conf"
        self.assertTrue(rt_conf.is_file())
        rt_txt = rt_conf.read_text(encoding="utf-8")
        for key in ("bg_rgb =", "panel_rgb =", "accent =", "opacity =", "window_rounding =", "rounding_mode ="):
            self.assertIn(key, rt_txt)

        # 3. Démon C unifié pk-shelld + pk-walld optimisé
        for c_name in (
            "shelld.h",
            "shelld_common.c",
            "shelld_wall.c",
            "shelld_fx.c",
            "shelld_avatar.c",
            "shelld_notify.c",
            "shelld_bar.c",
            "pk-shelld.c",
        ):
            self.assertTrue((REPO_ROOT / "native" / c_name).is_file(), f"Missing native/{c_name}")

        walld_txt = (REPO_ROOT / "native" / "pk-walld.c").read_text(encoding="utf-8")
        self.assertIn("#define CACHE_CAP 2", walld_txt)
        self.assertIn("malloc_trim(0)", walld_txt)
        self.assertIn("HIDE", walld_txt)

        swall_txt = (REPO_ROOT / "native" / "shelld_wall.c").read_text(encoding="utf-8")
        self.assertIn("#define WALL_CACHE_CAP 2", swall_txt)
        self.assertIn("gdk_pixbuf_new_from_file_at_scale", swall_txt)
        self.assertIn("wall.sock", swall_txt)
        self.assertIn("HIDE", swall_txt)

        snotify_txt = (REPO_ROOT / "native" / "shelld_notify.c").read_text(encoding="utf-8")
        self.assertIn("org.freedesktop.Notifications", snotify_txt)
        self.assertIn("notify.sock", snotify_txt)
        self.assertIn("--center-window", snotify_txt)

        savatar_txt = (REPO_ROOT / "native" / "shelld_avatar.c").read_text(encoding="utf-8")
        self.assertIn("avatar.sock", savatar_txt)
        self.assertIn("cairo_region_create_rectangle", savatar_txt)

        sfx_txt = (REPO_ROOT / "native" / "shelld_fx.c").read_text(encoding="utf-8")
        self.assertIn("fx.sock", sfx_txt)

        build_txt = (REPO_ROOT / "native" / "build.sh").read_text(encoding="utf-8")
        self.assertIn("pk-shelld", build_txt)
        self.assertIn("gio-2.0", build_txt)

        # 4. Intégration OS : Hyprland, install.sh, pk-hw, pk-bar, pk-switch, pk-power
        self.assertIn("pk-shelld", (REPO_ROOT / "overlay-os" / "hyprland.lua").read_text(encoding="utf-8"))
        self.assertIn("pk-shelld", (REPO_ROOT / "overlay-os" / "hyprland.conf").read_text(encoding="utf-8"))
        self.assertIn("pk-shelld", (REPO_ROOT / "install.sh").read_text(encoding="utf-8"))
        self.assertIn("pk-shelld", (REPO_ROOT / "overlay-os" / "power" / "pk-power.py").read_text(encoding="utf-8"))

        hw_spec = importlib.util.spec_from_file_location("pk_hw_sh_t", str(REPO_ROOT / "overlay-os" / "scripts" / "pk-hw.py"))
        assert hw_spec and hw_spec.loader
        hw_mod = importlib.util.module_from_spec(hw_spec)
        hw_spec.loader.exec_module(hw_mod)
        self.assertTrue(hw_mod.is_ignorable_overlay_window({"title": "X", "class": "pk-shelld"}))

        bar_spec = importlib.util.spec_from_file_location("pk_bar_sh_t", str(REPO_ROOT / "overlay-os" / "bar" / "pk-bar.py"))
        assert bar_spec and bar_spec.loader
        bar_mod = importlib.util.module_from_spec(bar_spec)
        bar_spec.loader.exec_module(bar_mod)
        self.assertIn("pk-shelld", bar_mod._TASK_IGNORE_CLASSES)

        # 5. pk-notify.py : actions RPC remove_history & mark_all_read + --center-window
        n_spec = importlib.util.spec_from_file_location("pk_notify_rpc_t", str(REPO_ROOT / "overlay-os" / "notify" / "pk-notify.py"))
        assert n_spec and n_spec.loader
        n_mod = importlib.util.module_from_spec(n_spec)
        n_spec.loader.exec_module(n_mod)
        st = n_mod.NotificationStore(state_path=self.troot / "n_rpc.json", persist=False)
        rec, _ = st.push("Hello", "World", app_name="Test")
        self.assertEqual(n_mod.handle_notify_rpc({"action": "mark_all_read"}, st), {"ok": True})
        self.assertEqual(st.status()["unread_count"], 0)
        res_rm = n_mod.handle_notify_rpc({"action": "remove_history", "id": rec["id"]}, st)
        self.assertTrue(res_rm["ok"] and res_rm["removed"])
        self.assertEqual(st.status()["history_count"], 0)
        self.assertIn("--center-window", (REPO_ROOT / "overlay-os" / "notify" / "pk-notify.py").read_text(encoding="utf-8"))

        # 6. AgentWindow non-résident par défaut + sauvegarde/restauration de session
        sess_p = self.troot / "agent_session.json"
        from app.pk_agent import AgentWindow

        with mock.patch.dict(os.environ, {"PROJECT_K_DRY_RUN": "1", "PROJECT_K_AGENT_SESSION_PATH": str(sess_p)}, clear=False):
            ag1 = AgentWindow(theme_engine=te, standalone=False)
            ag1._ipc_srv = object()  # Simule serveur IPC actif
            self.assertFalse(ag1._keep_resident())
            ag1.history.append({"role": "user", "text": "bonjour"})
            ag1.history.append({"role": "assistant", "text": "salut"})
            # _on_delete_event doit retourner False (fermeture réelle -> libère la RAM) et sauver la session
            self.assertFalse(ag1._on_delete_event())
            ag1._ipc_srv = None
            ag1.destroy()
            self.assertTrue(sess_p.is_file())
            saved = json.loads(sess_p.read_text(encoding="utf-8"))
            self.assertEqual(len(saved["history"]), 2)

            ag2 = AgentWindow(theme_engine=te, standalone=False)
            try:
                self.assertEqual(len(ag2.history), 2)
                self.assertEqual(ag2.history[0]["text"], "bonjour")
                ag2._clear_chat()
                self.assertFalse(sess_p.exists())
            finally:
                ag2.destroy()

        # 7. Terminal scrollback réduit
        term_txt = (REPO_ROOT / "app" / "pk_term.py").read_text(encoding="utf-8")
        self.assertIn("set_scrollback_lines(3000)", term_txt)

        # 8. Live USB : liens symboliques Wallpapers + retrait gcc/pkgconf après build
        usb_txt = (REPO_ROOT / "install" / "usb" / "live-test.sh").read_text(encoding="utf-8")
        self.assertIn("pacman -Rdd --noconfirm gcc pkgconf", usb_txt)
        self.assertIn('ln -sfn "$_wf"', usb_txt)

    def test_ux_minimize_workspaces_fx_notify_lock_and_tarot_fetch(self) -> None:
        """Garde UX/Perf/Esthétique : minimize universel, WS sans fuite, FX aligné, notifs hairline, lock cyberpunk, tarot fetch."""
        import importlib.util
        import subprocess
        import cairo

        # 1. Hyprland Lua & conf : minimize natif, hide_special, unpin notify-center, slide rapide
        lua_txt = (REPO_ROOT / "overlay-os" / "hyprland.lua").read_text(encoding="utf-8")
        self.assertIn('hl.on("window.minimize"', lua_txt)
        self.assertIn('hl.on("window.pin"', lua_txt)
        self.assertIn("hide_special_on_workspace_change = true", lua_txt)
        self.assertIn('style = "slide"', lua_txt)
        self.assertNotIn('name  = "pk-notify-center",\n    match = { title = "^(PROJECT_K // NOTIFY CENTER)$" },\n    float = true, pin = true', lua_txt)

        conf_txt = (REPO_ROOT / "overlay-os" / "hyprland.conf").read_text(encoding="utf-8")
        self.assertIn("hide_special_on_workspace_change = true", conf_txt)
        self.assertIn("animation = workspaces,  1, 1.9, pkExpoOut, slide", conf_txt)

        # 2. pk-hw.py accepte --address en dry-run
        hw_spec = importlib.util.spec_from_file_location("pk_hw_addr_t", str(REPO_ROOT / "overlay-os" / "scripts" / "pk-hw.py"))
        assert hw_spec and hw_spec.loader
        hw_mod = importlib.util.module_from_spec(hw_spec)
        hw_spec.loader.exec_module(hw_mod)
        mres = hw_mod.minimize_active_window(dry_run=True, address="0x1234")
        self.assertTrue(mres.get("dry_run"))
        self.assertEqual(mres.get("address"), "0x1234")

        # 3. Zen Browser bouton réduire visible
        zen_css = (REPO_ROOT / "zen-custom" / "userChrome.css").read_text(encoding="utf-8")
        self.assertIn(".titlebar-buttonbox .titlebar-min", zen_css)
        self.assertIn("display: inline-flex !important;", zen_css)

        # 4. Décodage async fond d'écran + cache par adresse FX + fermeture tiroir notif sur WS
        swall_txt = (REPO_ROOT / "native" / "shelld_wall.c").read_text(encoding="utf-8")
        self.assertIn("#define WALL_CACHE_CAP 2", swall_txt)
        self.assertIn("g_thread_new", swall_txt)
        self.assertIn("WALL_EVICT_DELAY_MS", swall_txt)

        sfx_txt = (REPO_ROOT / "native" / "shelld_fx.c").read_text(encoding="utf-8")
        self.assertIn("FX_RECT_CACHE_CAP", sfx_txt)
        self.assertIn("0.94 + 0.06 * e", sfx_txt)
        self.assertIn("query_hypr_client_rect", sfx_txt)

        sbar_txt = (REPO_ROOT / "native" / "shelld_bar.c").read_text(encoding="utf-8")
        self.assertIn("shelld_notify_on_workspace_changed()", sbar_txt)
        self.assertIn("schedule_task_sync", sbar_txt)

        # 5. _NotifyIcon hairline dessine tous les kinds sans erreur
        n_spec = importlib.util.spec_from_file_location("pk_notify_ico_t", str(REPO_ROOT / "overlay-os" / "notify" / "pk-notify.py"))
        assert n_spec and n_spec.loader
        n_mod = importlib.util.module_from_spec(n_spec)
        n_spec.loader.exec_module(n_mod)
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 20, 20)
        ctx = cairo.Context(surf)
        for kind in ("bell", "bell_off", "trash", "close", "badge", "critical", "low"):
            ico = n_mod._NotifyIcon(kind, (244, 244, 245), size=16)
            ico._on_draw(ico, ctx)

        # 6. Hyprlock & pk-lock épurés sans textes périphériques de coins
        hl_txt = (REPO_ROOT / "overlay-os" / "lock" / "hyprlock.conf").read_text(encoding="utf-8")
        pkl_txt = (REPO_ROOT / "overlay-os" / "lock" / "pk-lock.py").read_text(encoding="utf-8")
        for token in ("lock_bg", "PASSPHRASE", "JetBrains Mono ExtraBold", "shape {"):
            self.assertIn(token, hl_txt)
        for removed in ("01 // PROJECT_K", "◈  LOCKED", "·  HYPRLAND", "ENTER UNLOCK"):
            self.assertNotIn(removed, hl_txt)
            self.assertNotIn(removed, pkl_txt)
        for obsolete in ("disable_loading_bar", "grace", "no_fade_in"):
            self.assertNotIn(obsolete, hl_txt)

        # 7. Fastfetch deck de tarot cyberpunk complet + syntaxe bash valide
        ff_dir = REPO_ROOT / "overlay-os" / "fastfetch"
        self.assertTrue((ff_dir / "config.jsonc").is_file())
        fetch_sh = ff_dir / "pk-fetch.sh"
        self.assertTrue(fetch_sh.is_file())
        rc = subprocess.run(["bash", "-n", str(fetch_sh)], capture_output=True, text=True).returncode
        self.assertEqual(rc, 0)
        cards = sorted((ff_dir / "tarot").glob("*.png"))
        self.assertGreaterEqual(len(cards), 22)
        from PIL import Image as _PILImage

        for cp in cards:
            with _PILImage.open(cp) as cim:
                self.assertEqual(cim.mode, "RGBA", f"{cp.name} doit être en RGBA transparent")
                self.assertEqual(cim.getpixel((0, 0))[3], 0, f"{cp.name} coin haut-gauche non transparent")
                self.assertEqual(cim.getpixel((cim.width - 1, 0))[3], 0, f"{cp.name} coin haut-droit non transparent")
                self.assertEqual(cim.getpixel((0, cim.height - 1))[3], 0, f"{cp.name} coin bas-gauche non transparent")
                self.assertEqual(cim.getpixel((cim.width - 1, cim.height - 1))[3], 0, f"{cp.name} coin bas-droit non transparent")
                self.assertEqual(cim.getpixel((cim.width // 2, cim.height // 2))[3], 255, f"{cp.name} centre doit rester opaque")
                ab = cim.getchannel("A").tobytes()
                semi_ratio = sum(1 for v in ab if 1 <= v <= 180) / float(len(ab))
                self.assertLess(semi_ratio, 0.06, f"{cp.name} halo semi-transparent trop large ({semi_ratio:.2%})")

        # 8. Lanceurs pk-shelld durcis + pkctl exécutable + build natif VM
        pkctl_path = REPO_ROOT / "pkctl"
        self.assertTrue(pkctl_path.is_file() and os.access(pkctl_path, os.X_OK))
        scommon_txt = (REPO_ROOT / "native" / "shelld_common.c").read_text(encoding="utf-8")
        self.assertIn("shelld_spawn_pkctl", scommon_txt)
        self.assertIn("shelld_resolve_subcmd_script", scommon_txt)
        for fallback in (
            "pk-settings.py",
            "pk-audio.py",
            "pk_clock.py",
            "pk_perf.py",
            "pk-net.py",
            "pk-power.py",
            "pk-spatial3d.py",
        ):
            self.assertIn(fallback, scommon_txt)
        self.assertIn("shelld_spawn_pkctl", (REPO_ROOT / "native" / "shelld_bar.c").read_text(encoding="utf-8"))
        self.assertIn("shelld_spawn_pkctl", (REPO_ROOT / "native" / "shelld_avatar.c").read_text(encoding="utf-8"))
        run_vm_sh = REPO_ROOT / "tests" / "vm" / "run_vm_tests.sh"
        self.assertEqual(subprocess.run(["bash", "-n", str(run_vm_sh)], capture_output=True, text=True).returncode, 0)
        self.assertIn("native/build.sh", run_vm_sh.read_text(encoding="utf-8"))

        # 9. Script clé Live USB UEFI FAT32
        make_usb_sh = REPO_ROOT / "install" / "usb" / "make-live-usb.sh"
        self.assertTrue(make_usb_sh.is_file() and os.access(make_usb_sh, os.X_OK))
        self.assertEqual(subprocess.run(["bash", "-n", str(make_usb_sh)], capture_output=True, text=True).returncode, 0)
        self.assertEqual(subprocess.run(["bash", str(make_usb_sh), "--self-test"], capture_output=True, text=True).returncode, 0)

        # 10. Optimisation fluidité Paramètres (ouverture instantanée, cache vignettes, debounce)
        set_txt = (REPO_ROOT / "overlay-os" / "settings" / "pk-settings.py").read_text(encoding="utf-8")
        self.assertIn("StackTransitionType.NONE", set_txt)
        self.assertNotIn("StackTransitionType.CROSSFADE", set_txt)
        for token in ("_sync_gallery_active_state", "_debounce", "wall_thumbs", "_load_thumbs_async"):
            self.assertIn(token, set_txt)
        top_100 = "\n".join(set_txt.splitlines()[:100])
        self.assertNotIn("ProjectKFilePickerDialog", top_100)
        viewer_txt = (REPO_ROOT / "app" / "pk_viewer.py").read_text(encoding="utf-8")
        self.assertIn("_css_provider_added", viewer_txt)

    def test_wallpicker_43pr_carousel_libraries_and_lockscreen_clean(self) -> None:
        import importlib.util
        import tempfile

        wp_py = REPO_ROOT / "overlay-os" / "wallpaper" / "pk-wallpicker.py"
        self.assertTrue(wp_py.is_file() and os.access(wp_py, os.X_OK))

        spec = importlib.util.spec_from_file_location("pk_wallpicker_t", str(wp_py))
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        # 1. Géométrie courbe en cloche (boucle infinie n=10)
        slices = mod.compute_slice_geometry(1440.0, 900.0, 10, 5.0, 5)
        self.assertGreaterEqual(len(slices), 9)
        center = min(slices, key=lambda s: abs((s["x"] + s["w"] * 0.5) - 720.0))
        left_s = min(slices, key=lambda s: s["x"])
        right_s = max(slices, key=lambda s: s["x"])
        self.assertTrue(center["active"])
        self.assertGreater(center["h"], left_s["h"])
        self.assertGreater(center["h"], right_s["h"])
        self.assertGreater(center["w"], left_s["w"])
        self.assertGreater(center["w"], right_s["w"])
        for i in range(len(slices) - 1):
            gap = slices[i + 1]["x"] - (slices[i]["x"] + slices[i]["w"])
            self.assertGreaterEqual(gap, 3.5)
            self.assertLessEqual(gap, 8.0)
        for s in slices:
            self.assertLessEqual(abs(s["parallax"]), s["w"] * 0.40)
        hit = mod.hit_test_slice(slices, center["x"] + center["w"] * 0.5, center["y"] + center["h"] * 0.5)
        self.assertIs(hit, center)
        self.assertIsNone(mod.hit_test_slice(slices, 2.0, 2.0))

        # 2. Catalogue bibliothèques, préférences & activation DRY_RUN
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            pf = td_p / "wallpicker.json"
            mod.save_picker_prefs({"transition": "outer", "duration_ms": 420, "last_category": "BIBLIOTHÈQUES"}, pf)
            prefs = mod.load_picker_prefs(pf)
            self.assertEqual(prefs["transition"], "outer")
            self.assertEqual(prefs["duration_ms"], 420)
            self.assertEqual(prefs["last_category"], "BIBLIOTHÈQUES")

            gal = td_p / "bg"
            gal.mkdir()
            p1, p2, p3 = gal / "one.png", gal / "two.png", gal / "three.png"
            for p in (p1, p2, p3):
                p.write_bytes(b"PNG")
            cfg = td_p / "wallpaper.json"
            mod.WALL_MOD.save_wallpaper_libraries({"Noir Manga": [str(p1), str(p2)]}, "", False, cfg_path=cfg)
            cat = mod.build_picker_catalog(cfg_path=cfg, gallery_dirs=[gal])
            ids = [c["id"] for c in cat["categories"]]
            self.assertEqual(ids, ["TOUS", "BIBLIOTHÈQUES"])
            self.assertEqual(len(cat["categories"][0]["items"]), 3)
            self.assertEqual(len(cat["categories"][1]["items"]), 1)
            self.assertGreaterEqual(mod.THUMB_W, 400)
            wp_src = wp_py.read_text(encoding="utf-8")
            self.assertIn("_run_apply_and_close", wp_src)
            self.assertIn("daemon=False", wp_src)
            self.assertIn("self.hide()", wp_src)

            res = mod.WALL_MOD.activate_wallpaper_folder("Noir Manga", ws_id=2, cfg_path=cfg, dry_run=True, transition="outer", duration_ms=450)
            self.assertEqual(res, str(p2))
            after = mod.WALL_MOD.load_wallpaper_config(cfg)
            self.assertTrue(after["per_workspace"])
            self.assertEqual(after["active_library"], "Noir Manga")

        # 2b. Auto-scroll DnD Paramètres
        s_spec = importlib.util.spec_from_file_location("pk_settings_t", str(REPO_ROOT / "overlay-os" / "settings" / "pk-settings.py"))
        assert s_spec and s_spec.loader
        s_mod = importlib.util.module_from_spec(s_spec)
        s_spec.loader.exec_module(s_mod)
        self.assertLess(s_mod.SettingsWindow.compute_drag_autoscroll_delta(10.0, 500.0), 0.0)
        self.assertEqual(s_mod.SettingsWindow.compute_drag_autoscroll_delta(250.0, 500.0), 0.0)
        self.assertGreater(s_mod.SettingsWindow.compute_drag_autoscroll_delta(490.0, 500.0), 0.0)

        # 2c. Notifications OSD éphémères (replaces_id=9001, transient=True -> 1 active, 0 historique, 0 non-lu)
        n_spec = importlib.util.spec_from_file_location("pk_notify_osd_t", str(REPO_ROOT / "overlay-os" / "notify" / "pk-notify.py"))
        assert n_spec and n_spec.loader
        n_mod = importlib.util.module_from_spec(n_spec)
        n_spec.loader.exec_module(n_mod)
        with tempfile.TemporaryDirectory() as td_n:
            store = n_mod.NotificationStore(state_path=Path(td_n) / "n.json")
            for pct in range(5):
                rec, shown = store.push(
                    summary="VOLUME",
                    body=f"{pct * 5}%",
                    app_name="Project_K HW",
                    timeout_ms=1400,
                    replaces_id=9001,
                    transient=True,
                )
                self.assertEqual(rec["id"], 9001)
                self.assertTrue(shown)
            snap = store.snapshot()
            self.assertEqual(snap["active_count"], 1)
            self.assertEqual(snap["history_count"], 0)
            self.assertEqual(snap["unread_count"], 0)

        # 3. Intégrations Hyprland, shelld_wall.c, shelld_notify.c, pk-hw.py, pk-wall.py, pkctl
        lua_txt = (REPO_ROOT / "overlay-os" / "hyprland.lua").read_text(encoding="utf-8")
        conf_txt = (REPO_ROOT / "overlay-os" / "hyprland.conf").read_text(encoding="utf-8")
        self.assertIn("pk-wallpicker", lua_txt)
        self.assertIn('mainMod .. " + W"', lua_txt)
        self.assertIn("pk-wallpicker", conf_txt)
        self.assertIn("$mainMod, W", conf_txt)
        swall_txt = (REPO_ROOT / "native" / "shelld_wall.c").read_text(encoding="utf-8")
        self.assertIn("parse_set_fx_cmd", swall_txt)
        self.assertIn("SET_FX", swall_txt)
        self.assertIn("on_area_size_allocate", swall_txt)
        self.assertIn("paint_surface_fit", swall_txt)
        self.assertIn("aw >= 640", swall_txt)
        snot_txt = (REPO_ROOT / "native" / "shelld_notify.c").read_text(encoding="utf-8")
        self.assertIn("is_transient", snot_txt)
        self.assertIn("replaces_id >= 9000", snot_txt)
        pkhw_txt = (REPO_ROOT / "overlay-os" / "scripts" / "pk-hw.py").read_text(encoding="utf-8")
        self.assertIn('"transient": True', pkhw_txt)
        pwall_txt = (REPO_ROOT / "overlay-os" / "wallpaper" / "pk-wall.py").read_text(encoding="utf-8")
        self.assertIn("SET_FX", pwall_txt)
        self.assertIn("detect_active_workspace", pwall_txt)

        # 3b. Script installation bare-metal sécurisé (remplace Ubuntu, préserve Windows/EFI)
        inst_pc_sh = REPO_ROOT / "install" / "usb" / "install-replace-ubuntu.sh"
        self.assertTrue(inst_pc_sh.is_file())
        self.assertEqual(subprocess.run(["bash", "-n", str(inst_pc_sh)], capture_output=True, text=True).returncode, 0)
        self.assertEqual(subprocess.run(["bash", str(inst_pc_sh), "--self-test"], capture_output=True, text=True).returncode, 0)
        make_usb_sh = REPO_ROOT / "install" / "usb" / "make-live-usb.sh"
        self.assertEqual(subprocess.run(["bash", "-n", str(make_usb_sh)], capture_output=True, text=True).returncode, 0)
        self.assertEqual(subprocess.run(["bash", str(make_usb_sh), "--self-test"], capture_output=True, text=True).returncode, 0)

        # 3c. Bundle Zen live + Antigravity 2.0 + Discord/KeePassXC + boot 1-clic + ETA
        sync_zen_py = REPO_ROOT / "zen-custom" / "sync_live_profile.py"
        self.assertTrue(sync_zen_py.is_file() and os.access(sync_zen_py, os.X_OK))
        sz = subprocess.run([sys.executable, str(sync_zen_py), "--self-test"], capture_output=True, text=True)
        self.assertEqual(sz.returncode, 0, sz.stderr + sz.stdout)
        self.assertIn("SYNC-LIVE-PROFILE SELF-TEST OK", sz.stdout)

        prog_sh = REPO_ROOT / "install" / "usb" / "pk-progress.sh"
        self.assertTrue(prog_sh.is_file() and os.access(prog_sh, os.X_OK))
        self.assertEqual(subprocess.run(["bash", "-n", str(prog_sh)], capture_output=True, text=True).returncode, 0)
        pg = subprocess.run(["bash", str(prog_sh), "--self-test"], capture_output=True, text=True)
        self.assertEqual(pg.returncode, 0, pg.stderr + pg.stdout)
        self.assertIn("PK-PROGRESS SELF-TEST OK", pg.stdout)

        boot_arch_sh = REPO_ROOT / "install" / "arch" / "bootstrap-arch.sh"
        self.assertEqual(subprocess.run(["bash", "-n", str(boot_arch_sh)], capture_output=True, text=True).returncode, 0)
        ba_txt = boot_arch_sh.read_text(encoding="utf-8")
        for tok in ("discord", "keepassxc", "antigravity-2.0.tar.zst", "zen-latest.tar.xz", "pk-start-hyprland", "nss", "libcups", "at-spi2-core", "vulkan-radeon", "polkit", "--verify-config", "PK_STATUS_FILE"):
            self.assertIn(tok, ba_txt)

        live_sh = REPO_ROOT / "install" / "usb" / "live-test.sh"
        self.assertEqual(subprocess.run(["bash", "-n", str(live_sh)], capture_output=True, text=True).returncode, 0)
        live_txt = live_sh.read_text(encoding="utf-8")
        for tok in ("pk-install-pc.desktop", "vulkan-radeon", "--ignore linux,linux-firmware", "pk-start-hyprland", "pk-progress.sh", "--verify-config", "/tmp/pk-hyprland.log"):
            self.assertIn(tok, live_txt)

        ipc_txt = inst_pc_sh.read_text(encoding="utf-8")
        for tok in ("NOPASSWD", "zen-user-profile.tar.zst", "RESTAURER_SAUVEGARDE.sh", "pk-progress.sh", "pk_run_step", "chpasswd"):
            self.assertIn(tok, ipc_txt)

        musb_txt = make_usb_sh.read_text(encoding="utf-8")
        for tok in ("00a-install-replace-ubuntu.conf", "INSTALLER_PROJECT_K_BOOT.sh", "/sys/class/net/wl*", "rfkill unblock wifi", "copytoram=n", "find_usb_installer"):
            self.assertIn(tok, musb_txt)

        # 4. Écran de verrouillage épuré (aucun texte de coin)
        for lock_f in ("hyprlock.conf", "pk-lock.py"):
            ltxt = (REPO_ROOT / "overlay-os" / "lock" / lock_f).read_text(encoding="utf-8")
            for removed in ("01 // PROJECT_K", "◈  LOCKED", "·  HYPRLAND", "ENTER UNLOCK"):
                self.assertNotIn(removed, ltxt)

        # 5. pkctl wallpicker --self-test
        env = dict(os.environ)
        env["PROJECT_K_DRY_RUN"] = "1"
        pr = subprocess.run([str(REPO_ROOT / "pkctl"), "wallpicker", "--self-test"], capture_output=True, text=True, env=env)
        self.assertEqual(pr.returncode, 0, pr.stderr + pr.stdout)
        self.assertIn("WALLPICKER SELF-TEST OK", pr.stdout)

    def test_settings_installed_apps_manager_and_uninstall_modes(self) -> None:
        import importlib.util
        from unittest import mock

        from app import pk_apps_manager as pam
        from app.theme_engine import ThemeEngine

        # 1. Parseur pacman -Qi et formatage taille
        self.assertEqual(pam.format_size_bytes(512), "512 o")
        self.assertEqual(pam.format_size_bytes(2048), "2,0 Ko")
        self.assertEqual(pam.format_size_bytes(10 * 1024 * 1024), "10,0 Mo")
        self.assertEqual(pam.format_size_bytes(3 * 1024**3), "3,00 Go")

        sample_qi = """Name            : discord
Version         : 1:1.0.177-1
Description     : Voice and text chat
Installed Size  : 278.40 MiB
Required By     : None
Install Reason  : Explicitly installed

Name            : limusic-bin
Version         : 1.6.0-1
Description     : Music client
Installed Size  : 130.60 MiB
Required By     : some-other
Install Reason  : Installed as a dependency for another package
"""
        parsed_qi = pam.parse_pacman_qi_output(sample_qi)
        self.assertEqual(len(parsed_qi), 2)
        self.assertTrue(parsed_qi[0]["explicit"])
        self.assertEqual(parsed_qi[0]["required_by"], [])
        self.assertFalse(parsed_qi[1]["explicit"])
        self.assertEqual(parsed_qi[1]["required_by"], ["some-other"])

        # 2. Découverte exhaustive mockée multi-sources (pacman, aur, flatpak, appimage, manual, steam, project_k, orphan)
        fake_home = self.troot / "fake_apps_home"
        fake_apps_dir = fake_home / ".local" / "share" / "applications"
        fake_apps_dir.mkdir(parents=True)
        (fake_home / "Applications").mkdir(parents=True)
        ai_path = fake_home / "Applications" / "FreeLLMAPI.AppImage"
        ai_path.write_bytes(b"APPIMG" * 100)
        man_dir = fake_home / ".local" / "share" / "cooltool"
        man_dir.mkdir(parents=True)
        man_bin = man_dir / "cooltool"
        man_bin.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
        man_bin.chmod(0o755)
        (fake_apps_dir / "cooltool.desktop").write_text(
            f"[Desktop Entry]\nType=Application\nName=CoolTool\nExec={man_bin}\n", encoding="utf-8"
        )
        (fake_apps_dir / "steamgame.desktop").write_text(
            "[Desktop Entry]\nType=Application\nName=Elin\nExec=steam steam://rungameid/2135150\n", encoding="utf-8"
        )
        (fake_apps_dir / "project-k-vault.desktop").write_text(
            "[Desktop Entry]\nType=Application\nName=Coffre · K\nExec=pkctl vault\n", encoding="utf-8"
        )
        (fake_apps_dir / "ghost.desktop").write_text(
            "[Desktop Entry]\nType=Application\nName=GhostApp\nExec=/nonexistent/ghost-bin\n", encoding="utf-8"
        )

        def _fake_which(name: str) -> str | None:
            return {"pacman": "/usr/bin/pacman", "flatpak": "/usr/bin/flatpak"}.get(name)

        def _fake_run_cmd(cmd: list[str], timeout: float = 10.0) -> tuple[int, str, str]:
            if cmd[:2] == ["pacman", "-Qm"]:
                return (0, "limusic-bin 1.6.0-1\n", "")
            if cmd[:2] == ["pacman", "-Qei"]:
                return (0, sample_qi, "")
            if cmd[:2] == ["pacman", "-Qo"]:
                return (0, "", "")
            if cmd[:2] == ["flatpak", "list"]:
                return (0, "com.obsproject.Studio\tOBS Studio\t31.0.0\t410 MB\tflathub\n", "")
            return (1, "", "")

        with (
            mock.patch.object(pam.shutil, "which", side_effect=_fake_which),
            mock.patch.object(pam, "_run_cmd", side_effect=_fake_run_cmd),
        ):
            found = pam.list_installed_apps(
                include_deps=False,
                home_dir=fake_home,
                app_dirs=[fake_apps_dir],
                dry_run=False,
            )
        srcs = {a["source"] for a in found}
        for exp in ("pacman", "aur", "flatpak", "appimage", "manual", "steam", "project_k", "orphan"):
            self.assertIn(exp, srcs, f"Missing source {exp} in {srcs}")

        # 3. Sécurité find_app_user_paths (jamais .ssh, .gemini, .config, ~, ~/Projekt_K)
        (fake_home / ".ssh").mkdir(exist_ok=True)
        (fake_home / ".gemini").mkdir(exist_ok=True)
        (fake_home / "Projekt_K").mkdir(exist_ok=True)
        (fake_home / ".config" / "discord" / "Cache").mkdir(parents=True, exist_ok=True)
        (fake_home / ".cache" / "discord").mkdir(parents=True, exist_ok=True)
        (fake_home / ".cache" / "discord" / "blob").write_bytes(b"X" * 2048)
        disc_entry = next(a for a in found if a["pkg_name"] == "discord")
        upaths = pam.find_app_user_paths(disc_entry, home_dir=fake_home)
        all_p = [x["path"] for x in (upaths["cache"] + upaths["config_data"])]
        self.assertTrue(any(p.endswith(".cache/discord") for p in all_p))
        self.assertTrue(any(p.endswith(".config/discord") for p in all_p))
        for forbidden in (".ssh", ".gemini", "Projekt_K"):
            self.assertFalse(any(p.endswith(forbidden) for p in all_p))
        self.assertFalse(pam._is_safe_user_purge_path(fake_home, fake_home))
        self.assertFalse(pam._is_safe_user_purge_path(fake_home / ".config", fake_home))
        self.assertFalse(pam._is_safe_user_purge_path(fake_home / ".ssh", fake_home))
        self.assertFalse(pam._is_safe_user_purge_path(fake_home / ".gemini", fake_home))
        self.assertFalse(pam._is_safe_user_purge_path(fake_home / "Projekt_K", fake_home))

        # 4. uninstall_app dry-run (keep_data vs purge) & blocage protected
        ok_k, msg_k = pam.uninstall_app(disc_entry, mode="keep_data", dry_run=True, home_dir=fake_home)
        self.assertTrue(ok_k)
        self.assertIn("pacman -Rns", msg_k)
        self.assertNotIn("purge ", msg_k)

        ok_pu, msg_pu = pam.uninstall_app(disc_entry, mode="purge", dry_run=True, home_dir=fake_home)
        self.assertTrue(ok_pu)
        self.assertIn("purge ", msg_pu)

        fp_entry = next(a for a in found if a["source"] == "flatpak")
        ok_fp, msg_fp = pam.uninstall_app(fp_entry, mode="purge", dry_run=True, home_dir=fake_home)
        self.assertTrue(ok_fp)
        self.assertIn("--delete-data", msg_fp)

        pk_entry = next(a for a in found if a["source"] == "project_k")
        ok_prot, _msg_prot = pam.uninstall_app(pk_entry, mode="purge", dry_run=True, home_dir=fake_home)
        self.assertFalse(ok_prot)

        orphan_entry = next(a for a in found if a["source"] == "orphan")
        ok_or, msg_or = pam.uninstall_app(orphan_entry, mode="keep_data", dry_run=True, home_dir=fake_home)
        self.assertTrue(ok_or)
        self.assertIn("ghost.desktop", msg_or)

        # 5. UI SettingsWindow onglet "apps" : largeur <= 780, filtres/recherche, zéro glyphe tofu/SMP
        set_path = REPO_ROOT / "overlay-os" / "settings" / "pk-settings.py"
        set_spec = importlib.util.spec_from_file_location("pk_settings_apps_test", str(set_path))
        assert set_spec and set_spec.loader
        set_mod = importlib.util.module_from_spec(set_spec)
        set_spec.loader.exec_module(set_mod)
        self.assertIn("apps", set_mod.VALID_PAGES)

        te = ThemeEngine(dry_run=True)
        with mock.patch.dict(os.environ, {"PROJECT_K_DRY_RUN": "1"}):
            swin = set_mod.SettingsWindow(theme_engine=te, standalone=False, initial_page="apps")
            self.addCleanup(swin.destroy)
            swin.show_all()
            smw, _snw = swin.get_preferred_width()
            self.assertLessEqual(smw, 780, f"Settings width {smw} > 780 with apps page")
            self.assertEqual(swin.stack.get_visible_child_name(), "apps")
            self.assertIn("apps", swin._nav_btns)
            self.assertNotIsInstance(swin.apps_list_box, Gtk.ListBox)
            self.assertIn("pk-minimal-entry", swin.entry_apps_search.get_style_context().list_classes())
            app_bg = swin.apps_list_box.get_children()[0].get_style_context().get_background_color(Gtk.StateFlags.NORMAL)
            self.assertTrue(app_bg.alpha == 0.0 or (app_bg.red + app_bg.green + app_bg.blue) / 3.0 < 0.30)
            swin._set_apps_filter("aur")
            self.assertTrue(all(a["source"] == "aur" for a in swin._filtered_apps()))
            swin._set_apps_filter("all")
            swin.entry_apps_search.set_text("discord")
            self.assertEqual([a["pkg_name"] for a in swin._filtered_apps()], ["discord"])

        tofu_chars = set("\u26d3\u2728\U0001f399\U0001f4bb\U0001f4c1\U0001f4c2\U0001f4cb\U0001f4cc\U0001f507\U0001f50a\U0001f5d1\U0001f6e1📶🖥🖱🌙📡")
        for fp in (REPO_ROOT / "app" / "pk_apps_manager.py", set_path):
            txt = fp.read_text(encoding="utf-8")
            smp = [ch for ch in txt if ord(ch) > 0xFFFF or ch in tofu_chars]
            self.assertEqual(smp, [], f"Forbidden/SMP glyph in {fp}: {smp}")

    def test_settings_devices_manager_and_contextual_actions(self) -> None:
        import importlib.util
        import json
        from unittest import mock

        from app import pk_devices_manager as pdm
        from app.theme_engine import ThemeEngine

        # 1. sysfs USB factice (ignore hubs racine et classe 09)
        fake_sys = self.troot / "sys_usb"
        (fake_sys / "usb1").mkdir(parents=True)
        (fake_sys / "usb1" / "bDeviceClass").write_text("09\n", encoding="utf-8")
        hub = fake_sys / "1-2"
        hub.mkdir()
        (hub / "bDeviceClass").write_text("09\n", encoding="utf-8")
        (hub / "idVendor").write_text("1234\n", encoding="utf-8")
        (hub / "idProduct").write_text("5678\n", encoding="utf-8")
        cam = fake_sys / "5-1"
        (cam / "5-1:1.0").mkdir(parents=True)
        (cam / "manufacturer").write_text("ShineTech\n", encoding="utf-8")
        (cam / "product").write_text("HD WebCam\n", encoding="utf-8")
        (cam / "idVendor").write_text("3277\n", encoding="utf-8")
        (cam / "idProduct").write_text("0055\n", encoding="utf-8")
        (cam / "bDeviceClass").write_text("ef\n", encoding="utf-8")
        (cam / "speed").write_text("480\n", encoding="utf-8")
        (cam / "authorized").write_text("1\n", encoding="utf-8")
        (cam / "power").mkdir()
        (cam / "power" / "control").write_text("auto\n", encoding="utf-8")
        (cam / "5-1:1.0" / "bInterfaceClass").write_text("0e\n", encoding="utf-8")
        hid = fake_sys / "3-2"
        (hid / "3-2:1.0").mkdir(parents=True)
        (hid / "manufacturer").write_text("NuPhy\n", encoding="utf-8")
        (hid / "product").write_text("Node 75\n", encoding="utf-8")
        (hid / "idVendor").write_text("19f5\n", encoding="utf-8")
        (hid / "idProduct").write_text("1034\n", encoding="utf-8")
        (hid / "bDeviceClass").write_text("00\n", encoding="utf-8")
        (hid / "3-2:1.0" / "bInterfaceClass").write_text("03\n", encoding="utf-8")

        usb_devs = pdm.read_sysfs_usb_devices(sysfs_root=fake_sys)
        self.assertEqual([u["port"] for u in usb_devs], ["3-2", "5-1"])
        self.assertIn("hid", usb_devs[0]["kinds"])
        self.assertIn("camera", usb_devs[1]["kinds"])
        self.assertEqual(usb_devs[1]["speed"], "480 Mbps")
        self.assertEqual(usb_devs[1]["power_control"], "auto")

        # 2. parse_lsblk_devices (clé USB amovible vs NVMe interne protégé)
        sample_lsblk = json.dumps(
            {
                "blockdevices": [
                    {
                        "name": "sda",
                        "path": "/dev/sda",
                        "size": 62914560000,
                        "type": "disk",
                        "tran": "usb",
                        "rm": True,
                        "hotplug": True,
                        "vendor": "VendorCo",
                        "model": "Flash",
                        "children": [
                            {
                                "name": "sda1",
                                "path": "/dev/sda1",
                                "size": 62912462848,
                                "type": "part",
                                "fstype": "vfat",
                                "label": "PROJECT_K",
                                "rm": True,
                                "hotplug": True,
                                "mountpoint": None,
                                "mountpoints": [],
                            },
                            {
                                "name": "sda2",
                                "path": "/dev/sda2",
                                "size": 1000000000,
                                "type": "part",
                                "fstype": "ext4",
                                "label": "DATA",
                                "rm": True,
                                "hotplug": True,
                                "mountpoint": "/run/media/test/DATA",
                                "mountpoints": ["/run/media/test/DATA"],
                            },
                        ],
                    },
                    {
                        "name": "nvme0n1",
                        "path": "/dev/nvme0n1",
                        "size": 512110190592,
                        "type": "disk",
                        "tran": "nvme",
                        "rm": False,
                        "hotplug": False,
                        "model": "SAMSUNG NVMe",
                        "children": [
                            {"name": "nvme0n1p2", "path": "/dev/nvme0n1p2", "type": "part", "fstype": "ext4", "mountpoint": "/"}
                        ],
                    },
                ]
            }
        )
        usb_st, int_disks = pdm.parse_lsblk_devices(sample_lsblk, usb_sysfs=usb_devs)
        self.assertEqual(len(usb_st), 2)
        self.assertEqual(usb_st[0]["actions"], ["mount", "eject"])
        self.assertEqual(usb_st[1]["actions"], ["open", "unmount", "eject"])
        self.assertEqual(len(int_disks), 1)
        self.assertTrue(int_disks[0]["protected"])
        self.assertEqual(int_disks[0]["actions"], [])

        # 3. Sécurité stricte (refus NVMe, BitLocker, /, ports invalides, HID)
        self.assertFalse(pdm.mount_usb_partition({"part_path": "/dev/nvme0n1p2"}, dry_run=True)[0])
        self.assertFalse(pdm.unmount_usb_partition({"part_path": "/dev/nvme0n1p2"}, dry_run=True)[0])
        self.assertFalse(pdm.eject_usb_disk({"disk_path": "/dev/nvme0n1"}, dry_run=True)[0])
        self.assertFalse(pdm.toggle_usb_authorized("../etc", False, dry_run=True)[0])
        self.assertTrue(pdm._is_usb_port_hid("3-2", sysfs_root=fake_sys))
        self.assertFalse(pdm._is_usb_port_hid("5-1", sysfs_root=fake_sys))
        with mock.patch.object(pdm, "_is_usb_port_hid", return_value=True):
            self.assertFalse(pdm.toggle_usb_authorized("3-2", False, dry_run=False)[0])
            self.assertFalse(pdm.reset_usb_device("3-2", dry_run=False)[0])

        # 4. Actions contextuelles dry-run
        sample_devs = pdm.list_all_devices(dry_run=True)
        for cat, act in (
            ("usb_storage", "eject"),
            ("usb_storage", "open"),
            ("camera", "test_camera"),
            ("camera", "toggle_usb_authorized"),
            ("audio", "toggle_audio_mute"),
            ("input", "toggle_usb_power"),
            ("usb", "reset_usb_device"),
            ("network", "toggle_net_dev"),
            ("bluetooth", "toggle_bt_device"),
        ):
            ent = next(d for d in sample_devs if d["category"] == cat and act in d["actions"])
            ok, msg = pdm.run_device_action(ent, act, dry_run=True)
            self.assertTrue(ok, f"Action {act} on {cat} failed: {msg}")
        self.assertTrue(pdm.run_device_action(usb_st[0], "mount", dry_run=True)[0])
        self.assertTrue(pdm.run_device_action(usb_st[1], "unmount", dry_run=True)[0])
        self.assertTrue(pdm.set_audio_default("sink", "alsa_output.test", dry_run=True)[0])

        # 5. UI SettingsWindow onglet "devices" : largeur <= 780, filtres, navigation, zéro tofu/SMP
        set_path = REPO_ROOT / "overlay-os" / "settings" / "pk-settings.py"
        set_spec = importlib.util.spec_from_file_location("pk_settings_dev_test", str(set_path))
        assert set_spec and set_spec.loader
        set_mod = importlib.util.module_from_spec(set_spec)
        set_spec.loader.exec_module(set_mod)
        self.assertIn("devices", set_mod.VALID_PAGES)

        te = ThemeEngine(dry_run=True)
        with mock.patch.dict(os.environ, {"PROJECT_K_DRY_RUN": "1"}):
            swin = set_mod.SettingsWindow(theme_engine=te, standalone=False, initial_page="devices")
            self.addCleanup(swin.destroy)
            swin.show_all()
            smw, _snw = swin.get_preferred_width()
            self.assertLessEqual(smw, 780, f"Settings width {smw} > 780 with devices page")
            self.assertEqual(swin.stack.get_visible_child_name(), "devices")
            self.assertNotIsInstance(swin.devices_list_box, Gtk.ListBox)
            self.assertIn("pk-minimal-entry", swin.entry_dev_search.get_style_context().list_classes())
            dev_bg = swin.devices_list_box.get_children()[0].get_style_context().get_background_color(Gtk.StateFlags.NORMAL)
            self.assertTrue(dev_bg.alpha == 0.0 or (dev_bg.red + dev_bg.green + dev_bg.blue) / 3.0 < 0.30)
            swin._set_devices_filter("usb_storage")
            self.assertTrue(all(d["category"] == "usb_storage" for d in swin._filtered_devices()))
            swin._set_devices_filter("all")
            swin.entry_dev_search.set_text("PROJECT_K")
            self.assertEqual([d["name"] for d in swin._filtered_devices()], ["PROJECT_K"])
            swin._on_device_action_clicked({"name": "Audio"}, "open_sound_settings")
            self.assertEqual(swin.stack.get_visible_child_name(), "sound")

        tofu_chars = set("\u26d3\u2728\U0001f399\U0001f4bb\U0001f4c1\U0001f4c2\U0001f4cb\U0001f4cc\U0001f507\U0001f50a\U0001f5d1\U0001f6e1📶🖥🖱🌙📡")
        for fp in (REPO_ROOT / "app" / "pk_devices_manager.py", set_path):
            txt = fp.read_text(encoding="utf-8")
            smp = [ch for ch in txt if ord(ch) > 0xFFFF or ch in tofu_chars]
            self.assertEqual(smp, [], f"Forbidden/SMP glyph in {fp}: {smp}")

    def test_project_k_git_sync_script_and_settings_button(self) -> None:
        import importlib.util
        import shutil
        from unittest import mock

        from app.theme_engine import ThemeEngine

        sync_sh = REPO_ROOT / "install" / "sync-project-k.sh"
        self.assertTrue(sync_sh.is_file() and os.access(sync_sh, os.X_OK))
        self.assertEqual(subprocess.run(["bash", "-n", str(sync_sh)], capture_output=True, text=True).returncode, 0)
        st = subprocess.run(["bash", str(sync_sh), "--self-test"], capture_output=True, text=True)
        self.assertEqual(st.returncode, 0, st.stderr + st.stdout)
        self.assertIn("SYNC-PROJECT-K SELF-TEST OK", st.stdout)

        dr = subprocess.run(["bash", str(sync_sh), "--dry-run"], capture_output=True, text=True)
        self.assertEqual(dr.returncode, 0, dr.stderr + dr.stdout)
        self.assertIn("DRY-RUN", dr.stdout)

        # Remote Git nu isolé + clone local (zéro touche au dépôt réel / hôte)
        bare = self.troot / "origin.git"
        work_a = self.troot / "work_a"
        work_b = self.troot / "work_b"
        subprocess.run(["git", "init", "--bare", "-b", "main", str(bare)], check=True, capture_output=True)
        subprocess.run(["git", "clone", str(bare), str(work_a)], check=True, capture_output=True)
        for cfg_k, cfg_v in (("user.name", "TestBot"), ("user.email", "test@example.invalid")):
            subprocess.run(["git", "-C", str(work_a), "config", cfg_k, cfg_v], check=True)
        (work_a / "install").mkdir(parents=True, exist_ok=True)
        (work_a / "native").mkdir(parents=True, exist_ok=True)
        shutil.copy2(sync_sh, work_a / "install" / "sync-project-k.sh")
        (work_a / "install.sh").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
        (work_a / "native" / "build.sh").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
        (work_a / "pkctl").write_text("#!/usr/bin/env python3\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(work_a), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(work_a), "commit", "-m", "init"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(work_a), "push", "-u", "origin", "main"], check=True, capture_output=True)

        subprocess.run(["git", "clone", str(bare), str(work_b)], check=True, capture_output=True)
        chk1 = subprocess.run(["bash", str(work_b / "install" / "sync-project-k.sh"), "--check"], capture_output=True, text=True)
        self.assertEqual(chk1.returncode, 0, chk1.stderr + chk1.stdout)
        self.assertTrue(chk1.stdout.startswith("UP_TO_DATE main "), chk1.stdout)

        (work_a / "feature.txt").write_text("hello multi-pc\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(work_a), "add", "feature.txt"], check=True)
        subprocess.run(["git", "-C", str(work_a), "commit", "-m", "feat: multi-pc update"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(work_a), "push", "origin", "main"], check=True, capture_output=True)

        chk2 = subprocess.run(["bash", str(work_b / "install" / "sync-project-k.sh"), "--check"], capture_output=True, text=True)
        self.assertEqual(chk2.returncode, 0, chk2.stderr + chk2.stdout)
        self.assertTrue(chk2.stdout.startswith("BEHIND 1 main "), chk2.stdout)

        # pkctl sync-os --self-test
        env = dict(os.environ)
        env["PROJECT_K_DRY_RUN"] = "1"
        pr = subprocess.run([str(REPO_ROOT / "pkctl"), "sync-os", "--self-test"], capture_output=True, text=True, env=env)
        self.assertEqual(pr.returncode, 0, pr.stderr + pr.stdout)
        self.assertIn("SYNC-PROJECT-K SELF-TEST OK", pr.stdout)

        # UI SettingsWindow onglet "system"
        set_path = REPO_ROOT / "overlay-os" / "settings" / "pk-settings.py"
        set_spec = importlib.util.spec_from_file_location("pk_settings_sync_test", str(set_path))
        assert set_spec and set_spec.loader
        set_mod = importlib.util.module_from_spec(set_spec)
        set_spec.loader.exec_module(set_mod)

        te = ThemeEngine(dry_run=True)
        with mock.patch.dict(os.environ, {"PROJECT_K_DRY_RUN": "1"}):
            swin = set_mod.SettingsWindow(theme_engine=te, standalone=False, initial_page="system")
            self.addCleanup(swin.destroy)
            swin.show_all()
            smw, _snw = swin.get_preferred_width()
            self.assertLessEqual(smw, 780, f"Settings width {smw} > 780 with sync card")
            self.assertTrue(hasattr(swin, "lbl_pk_sync_status"))
            self.assertTrue(hasattr(swin, "btn_pk_sync"))
            self.assertTrue(hasattr(swin, "btn_pk_sync_check"))
            swin._check_pk_git_updates_async()
            self.assertIn("À jour avec GitHub", swin.lbl_pk_sync_status.get_text())

        tofu_chars = set("\u26d3\u2728\U0001f399\U0001f4bb\U0001f4c1\U0001f4c2\U0001f4cb\U0001f4cc\U0001f507\U0001f50a\U0001f5d1\U0001f6e1📶🖥🖱🌙📡")
        for fp in (sync_sh, set_path):
            txt = fp.read_text(encoding="utf-8")
            smp = [ch for ch in txt if ord(ch) > 0xFFFF or ch in tofu_chars]
            self.assertEqual(smp, [], f"Forbidden/SMP glyph in {fp}: {smp}")

    def test_agent_window_no_auto_blue_text_selection_on_open(self) -> None:
        from unittest import mock

        from app.pk_agent import AgentWindow
        from app.theme_engine import ThemeEngine

        te = ThemeEngine(dry_run=True)
        with mock.patch.dict(os.environ, {"PROJECT_K_DRY_RUN": "1"}):
            win = AgentWindow(theme_engine=te, standalone=False)
            self.addCleanup(win.destroy)
            win._add_bubble("AGENT", "Bonjour, comment puis-je t'aider ?")
            win._add_bubble("USER", "Ouvre les paramètres")
            win.entry_prompt.set_text("texte test")
            win.show_all()
            win._focus_prompt_clean()
            while Gtk.events_pending():
                Gtk.main_iteration()

            bubble_labels: list[Gtk.Label] = []

            def _collect(w: Gtk.Widget) -> None:
                if isinstance(w, Gtk.Label) and w.get_selectable():
                    bubble_labels.append(w)
                elif isinstance(w, Gtk.Container):
                    for ch in w.get_children():
                        _collect(ch)

            _collect(win.chat_box)
            self.assertGreaterEqual(len(bubble_labels), 2)
            for lbl in bubble_labels:
                self.assertTrue(lbl.get_selectable())
                self.assertFalse(lbl.get_can_focus())
                self.assertFalse(lbl.get_selection_bounds()[0], f"Label auto-selected: {lbl.get_text()!r}")
            self.assertEqual(win.entry_prompt.get_selection_bounds(), ())
            self.assertIs(win.get_focus(), win.entry_prompt)

    def test_global_dark_gtk_css_no_white_boxes_across_apps(self) -> None:
        from unittest import mock

        from app.pk_agent import AgentWindow
        from app.theme_engine import ThemeEngine

        te = ThemeEngine(dry_run=True)
        css = te.build_gtk_css()
        for selector in ("notebook > stack", "notebook > header", "list, list row", "entry, searchentry, spinbutton", "calendar, calendar.view"):
            self.assertIn(selector, css, f"Missing dark CSS selector: {selector}")

        prov = Gtk.CssProvider()
        prov.load_from_data(css.encode("utf-8"))
        scr = Gdk.Screen.get_default()
        if scr is not None:
            Gtk.StyleContext.add_provider_for_screen(scr, prov, Gtk.STYLE_PROVIDER_PRIORITY_USER)

        w_chk = Gtk.Window()
        b_chk = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        w_chk.add(b_chk)
        for name, widget in (
            ("ListBox", Gtk.ListBox()),
            ("Entry", Gtk.Entry()),
            ("SearchEntry", Gtk.SearchEntry()),
            ("SpinButton", Gtk.SpinButton()),
        ):
            b_chk.pack_start(widget, False, False, 0)
            w_chk.show_all()
            bg = widget.get_style_context().get_background_color(Gtk.StateFlags.NORMAL)
            lum = (bg.red + bg.green + bg.blue) / 3.0
            self.assertTrue(bg.alpha == 0.0 or lum < 0.25, f"{name} still white: rgba=({bg.red},{bg.green},{bg.blue},{bg.alpha})")
        w_chk.destroy()

        with mock.patch.dict(os.environ, {"PROJECT_K_DRY_RUN": "1"}):
            aw = AgentWindow(theme_engine=te, standalone=False)
            self.addCleanup(aw.destroy)
            ch = aw.view_stack.get_child_by_name("connect")
            off = Gtk.OffscreenWindow()
            off.set_default_size(460, 400)
            off.get_style_context().add_class("pk-root")
            aw.view_stack.remove(ch)
            off.add(ch)
            off.show_all()
            for _ in range(4):
                while Gtk.events_pending():
                    Gtk.main_iteration()
            pb = off.get_pixbuf()
            self.assertIsNotNone(pb)
            pw, ph, rs, nch = pb.get_width(), pb.get_height(), pb.get_rowstride(), pb.get_n_channels()
            px = pb.get_pixels()
            pure_w = lgray = tot = 0
            for y in range(0, ph, max(1, ph // 50)):
                for x in range(0, pw, max(1, pw // 50)):
                    i = y * rs + x * nch
                    r, g, b = px[i], px[i + 1], px[i + 2]
                    tot += 1
                    if r >= 250 and g >= 250 and b >= 250:
                        pure_w += 1
                    elif 200 <= r < 240 and 200 <= g < 240 and 200 <= b < 240:
                        lgray += 1
            off.remove(ch)
            aw.view_stack.add_named(ch, "connect")
            off.destroy()
            self.assertLess(pure_w / tot, 0.02)
            self.assertLess(lgray / tot, 0.04)

    def test_gtk3_export_does_not_clobber_wofi_selection_and_style(self) -> None:
        import re

        exp_root = self.troot / "exp_wofi_gtk"
        te = ThemeEngine(
            config_path=self.troot / "wofi_cfg.json",
            themes_dir=REPO_ROOT / "themes",
            export_root=exp_root,
            dry_run=True,
        )
        te.export_system_configs()
        gtk_css = (exp_root / "overlay-os" / "gtk-3.0" / "gtk.css").read_text(encoding="utf-8")
        wofi_css = (exp_root / "overlay-os" / "wofi" / "style.css").read_text(encoding="utf-8")

        gtk_no_comments = re.sub(r"/\*.*?\*/", "", gtk_css, flags=re.S)
        for match in re.finditer(r"([^{}]+)\{", gtk_no_comments):
            sel_group = match.group(1).strip()
            if not sel_group:
                continue
            for sel in sel_group.split(","):
                s = sel.strip()
                self.assertTrue(
                    s.startswith(("dialog", "messagedialog", "filechooser")),
                    f"Unscoped selector in exported gtk-3.0/gtk.css would leak into Wofi: {s!r}",
                )

        for needle in ("#input:focus", "#entry:selected", "background-image: none;", "#entry:selected #text"):
            self.assertIn(needle, wofi_css, f"Missing Wofi CSS rule: {needle}")

        scr = Gdk.Screen.get_default()
        self.assertIsNotNone(scr)
        prov_user = Gtk.CssProvider()
        prov_user.load_from_data(gtk_css.encode("utf-8"))
        prov_app = Gtk.CssProvider()
        prov_app.load_from_data(wofi_css.encode("utf-8"))
        Gtk.StyleContext.add_provider_for_screen(scr, prov_user, Gtk.STYLE_PROVIDER_PRIORITY_USER)
        Gtk.StyleContext.add_provider_for_screen(scr, prov_app, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        w = None
        try:
            w = Gtk.Window()
            outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            outer.set_name("outer-box")
            inp = Gtk.Entry()
            inp.set_name("input")
            fb = Gtk.FlowBox()
            fb.set_name("inner-box")
            child = Gtk.FlowBoxChild()
            child.set_name("entry")
            lbl = Gtk.Label(label="Terminal")
            lbl.set_name("text")
            child.add(lbl)
            fb.add(child)
            outer.pack_start(inp, False, False, 0)
            outer.pack_start(fb, True, True, 0)
            w.add(outer)
            w.show_all()
            fb.select_child(child)
            while Gtk.events_pending():
                Gtk.main_iteration()

            bg = child.get_style_context().get_background_color(Gtk.StateFlags.SELECTED)
            self.assertGreaterEqual(bg.alpha, 0.80, f"Wofi #entry:selected background clobbered: {bg}")
            fg = lbl.get_style_context().get_color(Gtk.StateFlags.SELECTED)
            bg_lum = bg.red * 0.299 + bg.green * 0.587 + bg.blue * 0.114
            fg_lum = fg.red * 0.299 + fg.green * 0.587 + fg.blue * 0.114
            self.assertGreaterEqual(
                abs(bg_lum - fg_lum),
                0.45,
                f"Low contrast on Wofi selected label: bg={bg}, fg={fg}",
            )
            inp_rad = inp.get_style_context().get_property("border-radius", Gtk.StateFlags.NORMAL)
            self.assertGreaterEqual(inp_rad, 8, f"Wofi #input border-radius clobbered: {inp_rad}")
        finally:
            if w is not None:
                w.destroy()
            Gtk.StyleContext.remove_provider_for_screen(scr, prov_app)
            Gtk.StyleContext.remove_provider_for_screen(scr, prov_user)

    def test_gtk3_filechooser_no_white_boxes_and_dark_settings_guard(self) -> None:
        from app.theme_engine import ensure_valid_gtk_dark_settings

        exp_root = self.troot / "exp_fc_gtk"
        te = ThemeEngine(
            config_path=self.troot / "fc_cfg.json",
            themes_dir=REPO_ROOT / "config" / "themes",
            export_root=exp_root,
            dry_run=True,
        )
        te.export_system_configs()
        gtk_css = (exp_root / "overlay-os" / "gtk-3.0" / "gtk.css").read_text(encoding="utf-8")

        scr = Gdk.Screen.get_default()
        self.assertIsNotNone(scr)
        gtk_settings = Gtk.Settings.get_default()
        self.assertIsNotNone(gtk_settings)
        orig_theme = gtk_settings.get_property("gtk-theme-name")
        orig_prefer_dark = gtk_settings.get_property("gtk-application-prefer-dark-theme")

        prov = Gtk.CssProvider()
        prov.load_from_data(gtk_css.encode("utf-8"))
        Gtk.StyleContext.add_provider_for_screen(scr, prov, Gtk.STYLE_PROVIDER_PRIORITY_USER)
        try:
            for theme_name in ("Adwaita", "Adwaita-dark"):
                gtk_settings.set_property("gtk-theme-name", theme_name)
                gtk_settings.set_property("gtk-application-prefer-dark-theme", True)
                dlg = Gtk.FileChooserDialog(title="Save Image", action=Gtk.FileChooserAction.SAVE)
                dlg.add_buttons("_Cancel", Gtk.ResponseType.CANCEL, "_Save", Gtk.ResponseType.ACCEPT)
                try:
                    bright = []

                    def _walk(w: Gtk.Widget) -> None:
                        sc = w.get_style_context()
                        bg = sc.get_background_color(Gtk.StateFlags.NORMAL)
                        if bg.alpha > 0.12 and (bg.red + bg.green + bg.blue) / 3.0 > 0.45:
                            path = sc.get_path().to_string().split()[-1]
                            bright.append(f"{w.__class__.__name__} ({path}) bg=({bg.red:.2f},{bg.green:.2f},{bg.blue:.2f},{bg.alpha:.2f})")
                        if isinstance(w, Gtk.Container):
                            for ch in w.get_children():
                                _walk(ch)

                    _walk(dlg)
                    self.assertEqual(
                        bright,
                        [],
                        f"Bright/white widgets remained in FileChooserDialog with {theme_name}: {bright}",
                    )
                finally:
                    dlg.destroy()
        finally:
            gtk_settings.set_property("gtk-theme-name", orig_theme)
            gtk_settings.set_property("gtk-application-prefer-dark-theme", orig_prefer_dark)
            Gtk.StyleContext.remove_provider_for_screen(scr, prov)

        ini_path = self.troot / "gtk3_settings.ini"
        ini_path.write_text(
            "[Settings]\ngtk-theme-name=Adwaita-dark\ngtk-decoration-layout=:minimize,maximize,close\n",
            encoding="utf-8",
        )
        empty_themes = self.troot / "empty_themes"
        empty_themes.mkdir()
        self.assertTrue(ensure_valid_gtk_dark_settings(ini_path, theme_dirs=(empty_themes,)))
        updated = ini_path.read_text(encoding="utf-8")
        self.assertIn("gtk-theme-name=Adwaita\n", updated)
        self.assertIn("gtk-application-prefer-dark-theme=1\n", updated)
        self.assertIn("gtk-decoration-layout=:minimize,maximize,close\n", updated)
        self.assertFalse(ensure_valid_gtk_dark_settings(ini_path, theme_dirs=(empty_themes,)))

    def test_zsh_theme_export_and_oh_my_zsh_theme_sync(self) -> None:
        import shutil
        import subprocess

        exp_root = self.troot / "exp_zsh"
        te = ThemeEngine(
            config_path=self.troot / "zsh_cfg.json",
            themes_dir=REPO_ROOT / "config" / "themes",
            export_root=exp_root,
            dry_run=True,
        )
        expected_keys = {"kitty", "wofi", "hyprland", "hyprlock", "hud", "zen", "startpage"}

        te.set_active_theme("monochrome-wireframe")
        exported_mono = te.export_system_configs()
        self.assertEqual(set(exported_mono.keys()), expected_keys)
        zsh_vars = exp_root / "overlay-os" / "zsh" / "project_k-theme.zsh"
        self.assertTrue(zsh_vars.is_file())
        self.assertIn('PK_THEME_ID="monochrome-wireframe"', zsh_vars.read_text(encoding="utf-8"))

        te.set_active_theme("neon-hud")
        exported_neon = te.export_system_configs()
        self.assertEqual(set(exported_neon.keys()), expected_keys)
        neon_txt = zsh_vars.read_text(encoding="utf-8")
        self.assertIn('PK_THEME_ID="neon-hud"', neon_txt)
        self.assertIn('PK_ZSH_ACCENT="#ff007f"', neon_txt)
        self.assertIn('PK_ZSH_ACCENT_SEC="#00f0ff"', neon_txt)

        theme_file = REPO_ROOT / "overlay-os" / "zsh" / "project_k.zsh-theme"
        self.assertTrue(theme_file.is_file())
        if shutil.which("zsh"):
            subprocess.run(["zsh", "-n", str(theme_file)], check=True)

    def test_zen_compact_mode_no_protruding_toolbox_border(self) -> None:
        import re

        exp_root = self.troot / "exp_zen_compact"
        te = ThemeEngine(
            config_path=self.troot / "zen_cfg.json",
            themes_dir=REPO_ROOT / "config" / "themes",
            export_root=exp_root,
            dry_run=True,
        )
        te.export_system_configs()
        vars_txt = (exp_root / "zen-custom" / "theme-vars.css").read_text(encoding="utf-8")
        defined_vars = set(re.findall(r"(--[a-zA-Z0-9_-]+)\s*:", vars_txt))

        uc_txt = (REPO_ROOT / "zen-custom" / "userChrome.css").read_text(encoding="utf-8")
        self.assertEqual(uc_txt.splitlines()[0].strip(), '@import url("theme-vars.css");')
        self.assertEqual(uc_txt.count("{"), uc_txt.count("}"))

        for ref in set(re.findall(r"var\(\s*(--[a-zA-Z0-9_-]+)", uc_txt)):
            self.assertIn(ref, defined_vars, f"Undefined CSS var in userChrome.css: {ref}")

        for needle in (
            ':root[zen-compact-mode="true"] #navigator-toolbox {',
            "background-color: transparent !important;",
            "border: none !important;",
            "overflow: visible !important;",
            "visibility: inherit !important;",
            ':root[zen-compact-mode="true"] #zen-sidebar-splitter',
            ':root[zen-compact-mode="true"] #navigator-toolbox .zen-toolbar-background',
            "background-color: var(--pk-panel-rgba) !important;",
            "outline: none !important;",
            "#PersonalToolbar:not([customizing])",
            "opacity: 0;",
            "max-height: 0;",
            ".titlebar-buttonbox .titlebar-min",
            "display: inline-flex !important;",
        ):
            self.assertIn(needle, uc_txt, f"Missing Zen CSS guard: {needle}")
        self.assertNotIn("rgba(0, 0, 0, 0.65)", uc_txt)

    def test_netmap3d_topology_layouts_render_and_3d_mode_chooser(self) -> None:
        import cairo
        import importlib.util

        nm_path = REPO_ROOT / "overlay-os" / "spatial" / "pk-netmap3d.py"
        self.assertTrue(nm_path.is_file())
        spec = importlib.util.spec_from_file_location("pk_netmap3d_t", str(nm_path))
        assert spec and spec.loader
        nm = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(nm)

        self.assertEqual(nm.lookup_oui_vendor("d4:5d:64:00:00:01"), "ASUS")
        self.assertEqual(nm.lookup_oui_vendor("04:95:e6:00:00:01"), "Tenda / Répéteur Wi-Fi")
        self.assertEqual(nm.lookup_oui_vendor("02:00:00:00:00:01"), "Constructeur inconnu")
        self.assertTrue(nm.is_private_random_mac("e2:ad:91:00:00:01"))
        self.assertFalse(nm.is_private_random_mac("d4:5d:64:00:00:01"))
        self.assertEqual(nm.normalize_app_name("language_server"), "Antigravity (Mon IA)")
        self.assertEqual(nm.classify_remote_server("162.159.133.234", "", ["Discord"])[0], "Discord Edge")

        # Deux IPv4 distinctes derrière la même MAC de répéteur Wi-Fi ne doivent JAMAIS être fusionnées
        neigh_mock = [
            {"dst": "192.168.1.43", "dev": "wlp2s0", "lladdr": "04:95:e6:00:00:01", "state": ["REACHABLE"]},
            {"dst": "192.168.1.121", "dev": "wlp2s0", "lladdr": "04:95:e6:00:00:01", "state": ["REACHABLE"]},
        ]
        parsed, proxy_macs = nm._parse_neighbors(neigh_mock, "wlp2s0")
        self.assertEqual({r["ip"] for r in parsed}, {"192.168.1.43", "192.168.1.121"})
        self.assertIn("04:95:E6:00:00:01", proxy_macs)

        owned_path = self.troot / "netmap_owned.json"
        with mock.patch.dict(os.environ, {"PROJECT_K_NETMAP_OWNED_PATH": str(owned_path)}):
            g = nm.NetworkTopologyScanner().scan(dry_run=True, owned_keys=set())
            by_id = {str(n["id"]): n for n in g["nodes"]}
            self.assertEqual(by_id["host"]["owner"], "me")
            self.assertEqual(by_id["app_1"]["owner"], "me")
            self.assertEqual(by_id["lan_2"]["owner"], "other")
            self.assertEqual(by_id["lan_5"]["owner"], "other")
            self.assertFalse(by_id["lan_5"]["online"])
            self.assertTrue(by_id["lan_2"]["online"])
            self.assertEqual(g["meta"]["online_lan_count"], 4)
            self.assertEqual(g["meta"]["total_lan_count"], 5)
            self.assertEqual(by_id["wan"]["owner"], "external")
            self.assertEqual(by_id["rem_1"]["owner"], "external")

            kinds = {str(n.get("kind")) for n in g["nodes"]}
            for expected_k in ("host", "my_app", "gateway", "repeater", "wan", "lan", "remote"):
                self.assertIn(expected_k, kinds, f"Missing node kind: {expected_k}")
            node_ids = set(by_id.keys())
            for e in g["edges"]:
                self.assertIn(str(e["src"]), node_ids)
                self.assertIn(str(e["dst"]), node_ids)

            layouts = nm.compute_network_layouts(g)
            self.assertEqual(set(layouts["topology"].keys()), node_ids)
            self.assertEqual(set(layouts["external"].keys()), node_ids)
            self.assertEqual(set(layouts["radar"].keys()), node_ids)
            # Repère 3D : +Z (arrière-plan) doit être plus loin (z2 >) et plus haut à l'écran (sy <) que -Z (premier plan) à pitch > 0
            proj_front = nm.project_point_3d((0.0, 0.0, -3.0), (0.0, 0.0, 0.0), 0.0, 0.44, 14.0, 960.0, 540.0)
            proj_back = nm.project_point_3d((0.0, 0.0, 3.0), (0.0, 0.0, 0.0), 0.0, 0.44, 14.0, 960.0, 540.0)
            assert proj_front is not None and proj_back is not None
            self.assertGreater(proj_back[2], proj_front[2])
            self.assertLess(proj_back[1], proj_front[1])

            te = ThemeEngine(dry_run=True)
            win = nm.NetMap3DWindow(theme_engine=te, standalone=False, dry_run=True)
            self.addCleanup(win.destroy)
            rect = Gdk.Rectangle()
            rect.x, rect.y, rect.width, rect.height = 0, 0, 960, 540
            win.set_default_size(960, 540)
            win.show_all()
            while Gtk.events_pending():
                Gtk.main_iteration()
            win.canvas.size_allocate(rect)

            # Mode "En ligne uniquement" actif par défaut : lan_5 masqué
            self.assertTrue(win.only_online)
            self.assertFalse(win._is_node_visible(win._node_map["lan_5"]))
            self.assertTrue(win._is_node_visible(win._node_map["lan_2"]))
            win.toggle_only_online()
            self.assertFalse(win.only_online)
            self.assertTrue(win._is_node_visible(win._node_map["lan_5"]))
            surf_all = cairo.ImageSurface(cairo.FORMAT_ARGB32, 960, 540)
            win._on_draw(win.canvas, cairo.Context(surf_all))
            self.assertTrue(any(bytes(surf_all.get_data())), "NetMap3D rendered empty frame (all)")
            win.toggle_only_online()
            self.assertTrue(win.only_online)
            self.assertFalse(win._is_node_visible(win._node_map["lan_5"]))

            # Focus caméra 1-clic par zone
            win.focus_zone("me")
            self.assertEqual(win.focus_target, [-5.2, 0.25, -1.6])
            self.assertEqual(win.distance_target, 8.2)
            win.focus_zone("other")
            self.assertEqual(win.focus_target, [5.4, 0.15, -0.6])
            self.assertEqual(win.distance_target, 9.0)
            win.focus_zone("external")
            self.assertEqual(win.focus_target, [0.0, 2.9, 3.6])
            self.assertEqual(win.distance_target, 9.4)
            win.focus_zone("all")
            self.assertEqual(win.distance_target, 14.6)

            # Zoom tactile smooth scroll
            ev_smooth = mock.Mock()
            ev_smooth.direction = Gdk.ScrollDirection.SMOOTH
            ev_smooth.get_scroll_deltas.return_value = (True, 0.0, -1.0)
            dist_before = win.distance_target
            win._on_canvas_scroll(win.canvas, ev_smooth)
            self.assertLess(win.distance_target, dist_before)

            # Rendu dans les 3 vues + spotlight / Bézier flow sur sélection app_1
            for mode in ("topology", "external", "radar"):
                win.set_view_mode(mode)
                win.select_node("app_1" if mode == "topology" else "gateway")
                surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 960, 540)
                win._on_draw(win.canvas, cairo.Context(surf))
                self.assertTrue(any(bytes(surf.get_data())), f"NetMap3D rendered empty frame ({mode})")

            win.set_view_mode("topology")
            win.select_node("gateway")
            self.assertTrue(win._inspector_box.get_visible())
            self.assertEqual(win._insp_fields["vendor"].get_text(), "Sagemcom / Box")

            win.select_node("lan_2")
            self.assertEqual(win._node_map["lan_2"]["owner"], "other")
            win.toggle_selected_owned()
            self.assertEqual(win._node_map["lan_2"]["owner"], "me")
            self.assertTrue(owned_path.is_file())
            self.assertIn("192.168.1.68", nm.load_owned_keys())

            win.set_view_mode("external")
            self.assertEqual(win.view_mode, "external")
            win.set_view_mode("radar")
            self.assertEqual(win.view_mode, "radar")

        # Vérifie le câblage du sélecteur `◈ 3D` (Cerveau Virtuel + Map Réseau 3D)
        scommon = (REPO_ROOT / "native" / "shelld_common.c").read_text(encoding="utf-8")
        sbar = (REPO_ROOT / "native" / "shelld_bar.c").read_text(encoding="utf-8")
        savatar = (REPO_ROOT / "native" / "shelld_avatar.c").read_text(encoding="utf-8")
        sfx = (REPO_ROOT / "native" / "shelld_fx.c").read_text(encoding="utf-8")
        pbar = (REPO_ROOT / "overlay-os" / "bar" / "pk-bar.py").read_text(encoding="utf-8")
        pspatial = (REPO_ROOT / "overlay-os" / "spatial" / "pk-spatial3d.py").read_text(encoding="utf-8")
        pkctl_txt = (REPO_ROOT / "pkctl").read_text(encoding="utf-8")
        lua_txt = (REPO_ROOT / "overlay-os" / "hyprland.lua").read_text(encoding="utf-8")

        self.assertIn("pk-netmap3d.py", scommon)
        self.assertIn("on_menu_3d_brain", sbar)
        self.assertIn("on_menu_3d_netmap", sbar)
        self.assertIn("Map Réseau 3D", sbar)
        self.assertIn("Map Réseau 3D", savatar)
        self.assertIn("PROJECT_K // NETMAP 3D", sfx)
        self.assertIn("netmap3d", pbar)
        self.assertIn("netmap3d", pspatial)
        self.assertIn('"netmap3d": cmd_netmap3d', pkctl_txt)
        self.assertIn('name  = "pk-netmap3d"', lua_txt)

    def test_files_app_open_folder_select_file_and_dbus_filemanager1(self) -> None:
        import importlib.util
        import urllib.parse
        from gi.repository import Gio
        from app.main import ProjectKWindow, resolve_target_path_arg
        from app.storage_engine import StorageEngine

        folder = self.troot / "Téléchargements test"
        folder.mkdir()
        sample_file = folder / "mon image été.png"
        sample_file.write_bytes(b"PNG")
        missing_in_folder = folder / "absent.png"
        file_uri = "file://" + urllib.parse.quote(str(sample_file))

        self.assertEqual(resolve_target_path_arg(str(folder)), (folder.resolve(), None))
        self.assertEqual(resolve_target_path_arg(str(sample_file)), (folder.resolve(), sample_file.resolve()))
        self.assertEqual(resolve_target_path_arg(file_uri), (folder.resolve(), sample_file.resolve()))
        self.assertEqual(resolve_target_path_arg(str(missing_in_folder)), (folder.resolve(), None))
        self.assertEqual(resolve_target_path_arg(""), (None, None))

        cfg_path = self.troot / "files_cfg.json"
        te = ThemeEngine(
            config_path=cfg_path,
            themes_dir=REPO_ROOT / "config" / "themes",
            export_root=self.troot / "files_exp",
            dry_run=True,
        )
        se = StorageEngine(
            config_path=cfg_path,
            state_path=self.troot / "files_state.json",
            dry_run=True,
            enable_mount_cleanup=False,
        )
        win = ProjectKWindow(
            theme_engine=te,
            storage_engine=se,
            start_timers=False,
            spawn_shell=False,
            export_on_init=False,
            initial_path=file_uri,
        )
        self.addCleanup(win.destroy)
        self.assertEqual(win.current_dir, folder.resolve())
        self.assertEqual(win.selected_item_path, sample_file.resolve())
        row_w = win._row_widgets.get(str(sample_file.resolve()))
        self.assertIsNotNone(row_w)
        self.assertTrue(row_w.get_style_context().has_class("pk-row-selected"))

        dbus_script = REPO_ROOT / "overlay-os" / "scripts" / "pk-filemanager-dbus.py"
        self.assertTrue(dbus_script.is_file())
        spec = importlib.util.spec_from_file_location("pk_fm_dbus_t", str(dbus_script))
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        node_info = Gio.DBusNodeInfo.new_for_xml(mod.FILEMANAGER1_XML)
        iface = node_info.lookup_interface("org.freedesktop.FileManager1")
        self.assertIsNotNone(iface)
        self.assertTrue({"ShowFolders", "ShowItems", "ShowItemProperties"} <= {m.name for m in iface.methods})

        launched = []
        handler = mod.FileManager1Handler(launcher=launched.append)
        self.assertEqual(handler.handle_method("ShowItems", [file_uri]), [str(sample_file)])
        self.assertEqual(handler.handle_method("ShowFolders", [file_uri]), [str(folder)])
        self.assertEqual(launched, [str(sample_file), str(folder)])

        # Le terminal VTE intégré de Fichiers · K ne doit pas déclencher la carte de tarot Fastfetch
        with mock.patch.dict(os.environ, {"KITTY_WINDOW_ID": "42"}):
            for sh in ("/usr/bin/zsh", "/bin/bash", "/usr/bin/fish"):
                _argv, envv = win._prepare_vte_shell_spawn(sh)
                self.assertIn("PK_NO_FETCH=1", envv, f"Missing PK_NO_FETCH=1 for {sh}")
                self.assertIn("PK_EMBEDDED_TERM=1", envv, f"Missing PK_EMBEDDED_TERM=1 for {sh}")
                self.assertFalse(any(e.startswith("KITTY_WINDOW_ID=") for e in envv), f"KITTY_WINDOW_ID leaked for {sh}")

        import subprocess

        fetch_script = REPO_ROOT / "overlay-os" / "fastfetch" / "pk-fetch.sh"
        res_fetch = subprocess.run(
            [str(fetch_script)],
            env={**os.environ, "PK_NO_FETCH": "1"},
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        self.assertEqual(res_fetch.returncode, 0)
        self.assertEqual(res_fetch.stdout, "")

    def test_universal_minimize_safe_lua_hw_switch_bar_and_3d_apps(self) -> None:
        import importlib.util

        # 1. pk-hw.py: record_minimized_event (isolé) et minimize_active_window dry_run
        hw_spec = importlib.util.spec_from_file_location("pk_hw_min_t", str(REPO_ROOT / "overlay-os" / "scripts" / "pk-hw.py"))
        assert hw_spec and hw_spec.loader
        hw_mod = importlib.util.module_from_spec(hw_spec)
        hw_spec.loader.exec_module(hw_mod)

        min_map = self.troot / "minimized_ws.json"
        with mock.patch.dict(os.environ, {"PROJECT_K_MINIMIZED_MAP": str(min_map)}):
            with mock.patch.object(hw_mod, "_notify_fx_minimize") as fx_mock:
                rec = hw_mod.record_minimized_event("0xabc123", ws_id=3, geom="10,20,640,480", dry_run=False)
                self.assertEqual(rec["address"], "0xabc123")
                self.assertEqual(rec["ws"], 3)
                self.assertEqual(rec["geometry"], [10, 20, 640, 480])
                fx_mock.assert_called_once_with(10, 20, 640, 480)
            self.assertEqual(json.loads(min_map.read_text(encoding="utf-8")), {"0xabc123": 3})
            self.assertEqual(hw_mod._read_minimized_origin("0xabc123"), 3)
            self.assertTrue(hw_mod.minimize_active_window(dry_run=True)["dry_run"])

        # 2. pk-switch.py: traduction Lua de movetoworkspacesilent
        sw_spec = importlib.util.spec_from_file_location("pk_sw_min_t", str(REPO_ROOT / "overlay-os" / "switcher" / "pk-switch.py"))
        assert sw_spec and sw_spec.loader
        sw_mod = importlib.util.module_from_spec(sw_spec)
        sw_spec.loader.exec_module(sw_mod)

        self.assertEqual(
            sw_mod._to_hypr_lua_dispatch("dispatch movetoworkspacesilent 2,address:0x1234"),
            'dispatch hl.dsp.window.move({ workspace = 2, silent = true, window = "address:0x1234" })',
        )

        # 3. hyprland.lua: réduction Lua pure sans plugin binaire
        lua_txt = (REPO_ROOT / "overlay-os" / "hyprland.lua").read_text(encoding="utf-8")
        for needle in ("pk_minimize_window", "mouse:274", "ALT + F9", "SHIFT + down"):
            self.assertIn(needle, lua_txt)
        self.assertNotIn("hl.plugin.load", lua_txt)
        self.assertNotIn("pk-hypr-minimize", lua_txt)
        self.assertFalse((REPO_ROOT / "native" / "pk-hypr-minimize.cpp").exists())
        self.assertFalse((REPO_ROOT / "native" / "bin" / "pk-hypr-minimize.so").exists())

        # 4. native/shelld_bar.c: MAX_TASKS 8 + clic droit réduire/restaurer
        bar_c = (REPO_ROOT / "native" / "shelld_bar.c").read_text(encoding="utf-8")
        self.assertIn("#define MAX_TASKS 8", bar_c)
        self.assertIn("on_task_btn_press", bar_c)

        # 5. Bouton − présent dans les 2 apps 3D
        sp_txt = (REPO_ROOT / "overlay-os" / "spatial" / "pk-spatial3d.py").read_text(encoding="utf-8")
        nm_txt = (REPO_ROOT / "overlay-os" / "spatial" / "pk-netmap3d.py").read_text(encoding="utf-8")
        self.assertIn('btn_min = Gtk.Button(label="−")', sp_txt)
        self.assertIn('btn_min = Gtk.Button(label="−")', nm_txt)


if __name__ == "__main__":
    unittest.main()
