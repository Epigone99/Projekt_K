#!/usr/bin/env python3
"""
Tests unitaires et d'intégration isolés pour Project_K (Milestone M2) :
  - app/main.py (ProjectKWindow headless, VTE parent/CWD sync, atomic settings,
    plein écran, panneau Paramètres ⚙ scrollable/FlowBox/AI/targets/HUD,
    épinglés, Ouvrir avec/Toujours ouvrir avec per-file & per-ext & binaire,
    confirmation IA par ID, watch mtime externe, --check & --self-test)
  - pkctl (toutes sous-commandes, --json global, codes de sortie, isolation)
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("Vte", "2.91")
from gi.repository import Gdk, GLib, Gtk

from app.ai_agent import ProjectKAIAgent
from app.main import ProjectKWindow, _parse_int
from app.storage_engine import StorageEngine
from app.theme_engine import ThemeEngine, atomic_update_json

REPO_SETTINGS_PATH = REPO_ROOT / "config" / "settings.json"
REPO_STATE_PATH = REPO_ROOT / "config" / "storage_state.json"
REPO_THEMES_DIR = REPO_ROOT / "config" / "themes"
PKCTL_PATH = REPO_ROOT / "pkctl"
MAIN_PY_PATH = REPO_ROOT / "app" / "main.py"

GTK_AVAILABLE = Gtk.init_check([])[0]


class _IsolatedM2TestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_root = Path(self._tmp.name)

        self.cfg_dir = self.tmp_root / "config"
        self.cfg_dir.mkdir(parents=True, exist_ok=True)
        self.themes_dir = self.cfg_dir / "themes"
        shutil.copytree(REPO_THEMES_DIR, self.themes_dir)

        self.config_path = self.cfg_dir / "settings.json"
        self.state_path = self.cfg_dir / "storage_state.json"
        self.confirmations_path = self.cfg_dir / "ai_confirmations.json"
        self.export_root = self.tmp_root / "exports"
        self.vault_dir = self.tmp_root / "vault"
        self.gdrive_dir = self.tmp_root / "gdrive_mount"
        self.compartments_root = self.tmp_root / "compartments"
        self.trash_dir = self.tmp_root / "trash"
        self.fake_remote_dir = self.tmp_root / "fake_remote"
        self.fake_remote_dir.mkdir(parents=True, exist_ok=True)
        self.rclone_conf = self.tmp_root / "rclone.conf"
        self.rclone_conf.write_text(
            f"[testgdrive]\ntype = alias\nremote = {self.fake_remote_dir}\n",
            encoding="utf-8",
        )
        self.browser_profile = self.tmp_root / "browser_profile"
        self.browser_profile.mkdir(parents=True, exist_ok=True)

        self.compartments_root.mkdir(parents=True, exist_ok=True)
        self.ws_dir = self.compartments_root / "workspace"
        self.ws_dir.mkdir(parents=True, exist_ok=True)

        settings_data = json.loads(REPO_SETTINGS_PATH.read_text(encoding="utf-8"))
        settings_data["compartments_root"] = str(self.compartments_root)
        settings_data["cloud_backend"]["rclone_remote"] = "testgdrive"
        settings_data["file_openers"]["default_text"] = "builtin"
        settings_data["file_openers"]["extensions"] = {}
        settings_data["cloud_backend"]["gdrive_mount_dir"] = str(self.gdrive_dir)
        settings_data["cloud_backend"]["fallback_vault_dir"] = str(self.vault_dir)
        settings_data["deployed_browser_profiles"] = [str(self.browser_profile)]
        settings_data["compartments"] = [
            {
                "id": "workspace",
                "name": "workspace",
                "path": str(self.ws_dir),
                "is_file": False,
                "default_mode": "local",
                "description": "Test workspace",
            }
        ]
        self.config_path.write_text(
            json.dumps(settings_data, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        shutil.copy2(REPO_STATE_PATH, self.state_path)

        self._repo_settings_before = REPO_SETTINGS_PATH.read_bytes()
        self._repo_state_before = REPO_STATE_PATH.read_bytes()

        self.isolated_env = {
            "PROJECT_K_CONFIG_PATH": str(self.config_path),
            "PROJECT_K_STATE_PATH": str(self.state_path),
            "PROJECT_K_THEMES_DIR": str(self.themes_dir),
            "PROJECT_K_EXPORT_ROOT": str(self.export_root),
            "PROJECT_K_VAULT_DIR": str(self.vault_dir),
            "PROJECT_K_GDRIVE_DIR": str(self.gdrive_dir),
            "PROJECT_K_COMPARTMENTS_ROOT": str(self.compartments_root),
            "PROJECT_K_TRASH_DIR": str(self.trash_dir),
            "PROJECT_K_CONFIRMATIONS_PATH": str(self.confirmations_path),
            "RCLONE_CONFIG": str(self.rclone_conf),
            "PROJECT_K_SKIP_FUSERMOUNT": "1",
            "PROJECT_K_DRY_RUN": "1",
        }
        self._env_patch = mock.patch.dict(os.environ, self.isolated_env, clear=False)
        self._env_patch.start()

    def tearDown(self) -> None:
        self._env_patch.stop()
        self.assertEqual(
            REPO_SETTINGS_PATH.read_bytes(),
            self._repo_settings_before,
            "Repo config/settings.json must never be mutated by tests!",
        )
        self.assertEqual(
            REPO_STATE_PATH.read_bytes(),
            self._repo_state_before,
            "Repo config/storage_state.json must never be mutated by tests!",
        )
        self._tmp.cleanup()


@unittest.skipUnless(GTK_AVAILABLE, "GTK display not available for headless widget tests")
class TestAppMainWindow(_IsolatedM2TestCase):
    def _make_win(self, **kwargs) -> ProjectKWindow:
        win = ProjectKWindow(start_timers=False, spawn_shell=False, **kwargs)
        self.addCleanup(win.destroy)
        return win

    def test_zero_arg_init_compatible_and_cleans_up_timers(self) -> None:
        with mock.patch("gi.repository.Vte.Terminal.spawn_sync", return_value=(True, 99999)) as m_spawn, \
             mock.patch("app.main.GLib.timeout_add", return_value=777) as m_timeout, \
             mock.patch("app.main.GLib.source_remove") as m_remove:
            win = ProjectKWindow()
            try:
                m_spawn.assert_called_once()
                m_timeout.assert_called_once()
                self.assertEqual(win.shell_pid, 99999)
                self.assertEqual(win._poll_timer_id, 777)
            finally:
                win.destroy()
            m_remove.assert_any_call(777)

    def test_vte_not_wrapped_in_scrolled_window_and_cwd_sync(self) -> None:
        win = self._make_win()
        parent = win.vte_term.get_parent()
        self.assertIsInstance(parent, Gtk.Box)
        self.assertNotIsInstance(parent, Gtk.ScrolledWindow)

        subdir = self.ws_dir / "sub dir"
        subdir.mkdir(parents=True, exist_ok=True)
        with mock.patch.object(win.vte_term, "feed_child") as m_feed:
            win.navigate_to(subdir)
            m_feed.assert_called_once()
            sent = m_feed.call_args[0][0].decode("utf-8")
            self.assertIn("cd ", sent)
            self.assertIn(str(subdir), sent)

        # Simulate shell changing directory externally and verify polling continues to settings watch
        other_dir = self.ws_dir / "other"
        other_dir.mkdir(parents=True, exist_ok=True)
        win._suppress_term_sync_until = 0.0
        with mock.patch.object(win, "_get_shell_foreground_cwd", return_value=other_dir), \
             mock.patch.object(win, "_reload_external_settings") as m_reload:
            win._last_settings_mtime_ns = -1
            res = win._poll_terminal_and_fs()
            self.assertTrue(res)
            self.assertEqual(win.current_dir, other_dir.resolve())
            self.assertIn("other", win.lbl_path.get_text())
            m_reload.assert_called_once()

        # child-exited clears shell_pid
        win.shell_pid = 12345
        win._on_vte_child_exited(win.vte_term, 0)
        self.assertIsNone(win.shell_pid)

    def test_paned_and_show_hidden_atomic_no_lost_update_and_null_tolerance(self) -> None:
        # Null paned positions in settings.json should not crash init
        atomic_update_json(
            self.config_path,
            lambda d: d.update({"hpaned_position": None, "vpaned_position": None}),
        )
        win = self._make_win()
        self.assertGreater(win.hpaned.get_position(), 0)
        self.assertGreater(win.vpaned.get_position(), 0)

        # External mutation happens before paned/hidden save
        atomic_update_json(
            self.config_path,
            lambda d: d["ai"].__setitem__("provider", "openai"),
        )
        win.hpaned.set_position(210)
        win.vpaned.set_position(390)
        win._persist_paned_positions()
        win._toggle_hidden_files()

        persisted = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertEqual(persisted["ai"]["provider"], "openai")
        self.assertEqual(persisted["hpaned_position"], 210)
        self.assertEqual(persisted["vpaned_position"], 390)
        self.assertTrue(persisted["show_hidden_files"])

    def test_fullscreen_button_f11_double_click_and_window_state_sync(self) -> None:
        win = self._make_win()
        with mock.patch.object(win, "fullscreen") as m_fs, \
             mock.patch.object(win, "unfullscreen") as m_unfs:
            win.btn_fullscreen.clicked()
            m_fs.assert_called_once()
            self.assertTrue(win._is_fullscreen)
            self.assertEqual(win.btn_fullscreen.get_label(), "❐")

            win.btn_fullscreen.clicked()
            m_unfs.assert_called_once()
            self.assertFalse(win._is_fullscreen)
            self.assertEqual(win.btn_fullscreen.get_label(), "□")

            # F11 key press
            ev_f11 = mock.MagicMock()
            ev_f11.keyval = Gdk.KEY_F11
            ev_f11.state = 0
            self.assertTrue(win._on_key_press(win, ev_f11))
            self.assertTrue(win._is_fullscreen)

            # Topbar double-click toggles back off
            ev_dbl = mock.MagicMock()
            ev_dbl.button = 1
            ev_dbl.type = Gdk.EventType._2BUTTON_PRESS
            self.assertTrue(win._on_header_drag(win, ev_dbl))
            self.assertFalse(win._is_fullscreen)

            # Single-click while headless/unrealized does not call begin_move_drag
            ev_single = mock.MagicMock()
            ev_single.button = 1
            ev_single.type = Gdk.EventType.BUTTON_PRESS
            with mock.patch.object(win, "begin_move_drag") as m_drag:
                self.assertFalse(win._on_header_drag(win, ev_single))
                m_drag.assert_not_called()

            # WM window-state-event keeps state & label synchronized
            self.assertIs(win.topbar_content.get_parent(), win.topbar)
            self.assertIs(win.win_controls_box.get_parent(), win.topbar)
            self.assertIs(win.btn_close.get_parent(), win.win_controls_box)

            ev_state = mock.MagicMock()
            ev_state.new_window_state = Gdk.WindowState.FULLSCREEN
            win._on_window_state_event(win, ev_state)
            self.assertTrue(win._is_fullscreen)
            self.assertEqual(win.btn_fullscreen.get_label(), "❐")
            self.assertIs(win.topbar_content.get_parent(), win.fs_topbar_slot)
            self.assertIs(win.win_controls_box.get_parent(), win.fs_topbar_slot)

            ev_unfs = mock.MagicMock()
            ev_unfs.new_window_state = Gdk.WindowState(0)
            win._on_window_state_event(win, ev_unfs)
            self.assertIs(win.topbar_content.get_parent(), win.topbar)
            self.assertIs(win.win_controls_box.get_parent(), win.topbar)

            # Hovering/clicking over btn_close never triggers move drag
            win.show_all()
            while Gtk.events_pending():
                Gtk.main_iteration()
            pos_close = win.btn_close.translate_coordinates(win, 0, 0)
            self.assertIsNotNone(pos_close)
            ev_over_close = mock.MagicMock()
            ev_over_close.button = 1
            ev_over_close.type = Gdk.EventType.BUTTON_PRESS
            ev_over_close.x = pos_close[0] + 4
            ev_over_close.y = pos_close[1] + 4
            with mock.patch.object(win, "begin_move_drag") as m_drag_close:
                self.assertFalse(win._on_header_drag(win, ev_over_close))
                m_drag_close.assert_not_called()

    def test_settings_overlay_scroll_flowbox_dynamic_ai_targets_and_hud(self) -> None:
        win = self._make_win()
        self.assertIsInstance(win.settings_scroll, Gtk.ScrolledWindow)
        self.assertIsInstance(win.settings_pins_box, Gtk.FlowBox)
        self.assertEqual(int(win.opacity_scale.get_adjustment().get_lower()), 15)
        self.assertEqual(int(win.opacity_scale.get_adjustment().get_upper()), 100)

        # Provider switching updates lbl_api_key dynamically
        self.assertEqual(win.lbl_api_key.get_text(), "Clé API Gemini")
        win.provider_combo.set_active_id("ollama")
        self.assertEqual(win.lbl_api_key.get_text(), "Clé API Ollama (optionnel)")
        win.provider_combo.set_active_id("openai")
        self.assertEqual(win.lbl_api_key.get_text(), "Clé API OpenAI")

        # Saving custom model + URLs + API key does NOT clobber custom model
        win.entry_ai_model.set_text("gpt-4o-custom")
        win.entry_ollama_url.set_text("http://127.0.0.1:11435")
        win.entry_openai_base_url.set_text("https://custom-openai.local/v1")
        win._on_save_ai_settings()
        win.entry_api_key.set_text("sk-test-123")
        win._on_save_api_key(win.entry_api_key)

        ai_cfg = win.ai_agent.get_ai_config()
        self.assertEqual(ai_cfg["provider"], "openai")
        self.assertEqual(ai_cfg["model"], "gpt-4o-custom")
        self.assertEqual(ai_cfg["api_key"], "sk-test-123")
        self.assertEqual(ai_cfg["ollama_url"], "http://127.0.0.1:11435")
        self.assertEqual(ai_cfg["openai_base_url"], "https://custom-openai.local/v1")

        # Toggle critical confirmation
        win.btn_ai_confirm_critical.clicked()
        self.assertFalse(win.ai_agent.get_ai_config()["require_confirmation_for_critical"])

        # Add & remove network_targets
        win.entry_target_id.set_text("nas")
        win.entry_target_host.set_text("10.0.0.42")
        win.entry_target_user.set_text("admin")
        win.entry_target_port.set_text("2222")
        win._on_add_network_target()
        targets = win.ai_agent.get_network_targets()
        self.assertEqual(len(targets), 1)
        self.assertEqual(targets[0]["id"], "nas")
        self.assertEqual(targets[0]["port"], 2222)

        win._on_remove_network_target_clicked(None, "nas")
        self.assertEqual(win.ai_agent.get_network_targets(), [])

        # HUD LoL fast-switch controls + startpage-data.js export
        win.btn_lol_enabled.clicked()
        win.lol_mode_combo.set_active_id("moonlight")
        win.entry_lol_bootnum.set_text("0003")
        win.entry_lol_moonlight_host.set_text("gaming-pc.lan")
        win.entry_lol_moonlight_app.set_text("League")
        win._save_hud_settings()

        settings = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertTrue(settings["hud"]["lol_fastswitch_enabled"])
        self.assertEqual(settings["hud"]["lol_mode"], "moonlight")
        self.assertEqual(settings["hud"]["lol_windows_bootnum"], "0003")
        self.assertEqual(settings["hud"]["lol_moonlight_host"], "gaming-pc.lan")

        startpage_js = (self.export_root / "zen-custom" / "startpage" / "startpage-data.js").read_text(encoding="utf-8")
        self.assertIn("gaming-pc.lan", startpage_js)
        self.assertIn("gpt-4o-custom", startpage_js)
        self.assertNotIn("sk-test-123", startpage_js)

        # GDrive connect button uses storage_engine.gdrive_dir
        win._on_connect_gdrive_clicked(win.btn_connect_gdrive)
        self.assertEqual(win.current_dir, self.gdrive_dir.resolve())

    def test_pinned_items_create_fallback_fix_missing_feedback_and_cloud_mode(self) -> None:
        win = self._make_win()
        before_count = len(win.storage_engine.get_compartments())

        # Nonexistent path must NOT fall back to pinning current_dir
        win.entry_new_comp.set_text("nonexistent_xyz_path")
        win._on_create_compartment(win.entry_new_comp)
        self.assertEqual(len(win.storage_engine.get_compartments()), before_count)
        self.assertIn("introuvable", win.lbl_status.get_text())

        # Missing pinned folder click gives status feedback
        win._on_compartment_selected(
            None,
            {"id": "ghost", "name": "ghost", "path": str(self.tmp_root / "missing_dir"), "is_file": False},
        )
        self.assertIn("dossier introuvable", win.lbl_status.get_text())

        # Cloud pinned file passes actual mode ("cloud") and editor preserves "synced"/"cloud"
        win.storage_engine.set_master_password("pw-test-m2")
        secret_file = self.ws_dir / "secret_pin.txt"
        secret_file.write_text("hello cloud", encoding="utf-8")
        win.storage_engine.set_item_mode(secret_file, "cloud")
        self.assertFalse(secret_file.exists())
        self.assertTrue(win.storage_engine._stub_path(secret_file).exists())

        comp = win.storage_engine.add_compartment("secret", "secret", path=str(secret_file), is_file=True)
        with mock.patch.object(win, "_open_file_with_configured_app") as m_open:
            win._on_compartment_selected(None, comp)
            m_open.assert_called_once()
            passed_item = m_open.call_args[0][0]
            self.assertEqual(passed_item["mode"], "cloud")

        # Built-in editor closing WITHOUT saving cleans up temporary pulled plaintext
        with mock.patch("app.main.Gtk.Dialog.run", return_value=Gtk.ResponseType.CLOSE):
            win._open_text_editor(passed_item)
        self.assertFalse(secret_file.exists())
        self.assertTrue(win.storage_engine._stub_path(secret_file).exists())

        # Built-in editor saving a synced file preserves synced mode
        synced_file = self.ws_dir / "synced_note.txt"
        synced_file.write_text("v1", encoding="utf-8")
        win.storage_engine.set_item_mode(synced_file, "synced")
        with mock.patch("app.main.Gtk.Dialog.run", return_value=Gtk.ResponseType.OK), \
             mock.patch("app.main.Gtk.TextBuffer.get_text", return_value="v2 edited"):
            win._open_text_editor({"name": "synced_note.txt", "abs_path": str(synced_file), "is_dir": False, "mode": "synced"})
        self.assertEqual(win.storage_engine.read_file_content(synced_file), "v2 edited")
        self.assertEqual(win._get_item_mode(synced_file), "synced")

    def test_open_with_per_file_per_ext_binary_detection_and_multiarg_cmd(self) -> None:
        win = self._make_win()

        md_file = self.ws_dir / "doc.md"
        md_file.write_text("# title", encoding="utf-8")
        bin_file = self.ws_dir / "raw_blob"
        bin_file.write_bytes(b"\x00\x01\x02\x03ELF_BIN")

        self.assertFalse(win.storage_engine.is_text_file(bin_file))

        bin_item = {"name": "raw_blob", "abs_path": str(bin_file), "is_dir": False, "mode": "local"}
        menu = win._build_context_menu(bin_item)
        labels = [mi.get_label() for mi in menu.get_children() if isinstance(mi, Gtk.MenuItem) and mi.get_label()]
        self.assertIn("toujours ouvrir ce fichier avec ▸", labels)
        self.assertIn("toujours ouvrir les fichiers binaires/autres avec ▸", labels)
        self.assertNotIn("toujours ouvrir les fichiers texte avec ▸", labels)

        # Updating extensionless binary default updates default_other, NOT default_text
        with mock.patch.object(win, "_open_file_with_configured_app"):
            win._set_default_opener_and_open(bin_item, "", "mpv", is_text=False)
        cfg = win.storage_engine.get_file_openers_config()
        self.assertEqual(cfg["default_text"], "builtin")
        self.assertEqual(cfg["default_other"], "mpv")

        # Per-file and per-extension persistence + reset
        md_item = {"name": "doc.md", "abs_path": str(md_file), "is_dir": False, "mode": "local"}
        with mock.patch.object(win, "_open_file_with_configured_app"):
            win._set_default_opener_and_open(md_item, ".md", "term:nvim", is_text=True)
            self.assertEqual(win.storage_engine.get_opener_for_file(md_file), "term:nvim")
            win._set_file_opener_and_open(md_item, "code --wait %f")
            self.assertEqual(win.storage_engine.get_opener_for_file(md_file), "code --wait %f")

        # Multi-arg Popen execution
        with mock.patch("app.storage_engine.subprocess.Popen") as m_popen:
            win._open_file_with_configured_app(md_item)
            m_popen.assert_called_once()
            self.assertEqual(m_popen.call_args[0][0], ["code", "--wait", str(md_file.resolve())])

        win._reset_file_opener(md_item)
        self.assertEqual(win.storage_engine.get_opener_for_file(md_file), "term:nvim")
        win._reset_extension_opener(".md")
        self.assertEqual(win.storage_engine.get_opener_for_file(md_file), "builtin")

        # Launch error shows status notice instead of crashing
        with mock.patch.object(win.storage_engine, "launch_with_opener", side_effect=FileNotFoundError("no_such_bin")):
            win._open_file_with_configured_app(md_item, force_opener="no_such_bin")
        self.assertIn("erreur ouverture", win.lbl_status.get_text())

    def test_ai_panel_id_scoped_confirm_and_cancel(self) -> None:
        win = self._make_win()

        win.omnibar.set_text("exec echo ui_cancel_test")
        win._on_omnibar_activate(win.omnibar)
        aid = win._pending_ai_action_id
        self.assertIsNotNone(aid)
        self.assertTrue(win.btn_confirm.get_visible())
        self.assertTrue(win.btn_cancel_ai.get_visible())
        self.assertIn(aid, win.btn_confirm.get_label())

        win.btn_cancel_ai.clicked()
        self.assertIsNone(win._pending_ai_action_id)
        self.assertEqual(win.ai_agent.list_pending_confirmations(), [])
        self.assertFalse(win.btn_confirm.get_visible())
        self.assertFalse(win.btn_cancel_ai.get_visible())

        win.omnibar.set_text("exec echo ui_exec_ok")
        win._on_omnibar_activate(win.omnibar)
        aid2 = win._pending_ai_action_id
        self.assertIsNotNone(aid2)
        win.btn_confirm.clicked()
        self.assertIn("ui_exec_ok", win.lbl_ai_reply.get_text())
        self.assertEqual(win.ai_agent.list_pending_confirmations(), [])
        self.assertFalse(win.btn_confirm.get_visible())

    def test_external_settings_mtime_watch_reloads_theme_and_opacity(self) -> None:
        win = self._make_win()
        win._record_own_settings_mtime()

        time.sleep(0.02)
        ext_te = ThemeEngine(dry_run=True)
        ext_te.set_active_theme("neon-hud")
        ext_te.set_opacity(0.62)
        mtime_after_ext = self.config_path.stat().st_mtime_ns

        win._poll_terminal_and_fs()
        self.assertEqual(int(round(win.opacity_scale.get_value())), 62)
        self.assertEqual(win._last_settings_mtime_ns, mtime_after_ext)
        self.assertEqual(self.config_path.stat().st_mtime_ns, mtime_after_ext)

    def test_cli_check_and_self_test_isolated(self) -> None:
        env = os.environ.copy()
        proc_chk = subprocess.run(
            [sys.executable, str(MAIN_PY_PATH), "--check"],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc_chk.returncode, 0, proc_chk.stderr)
        self.assertIn("CHECK OK:", proc_chk.stdout)

        # --self-test with NO PROJECT_K_* overrides must still auto-isolate and leave repo untouched
        clean_env = {k: v for k, v in env.items() if not k.startswith("PROJECT_K_")}
        clean_env["PROJECT_K_DRY_RUN"] = "1"
        proc_st = subprocess.run(
            [sys.executable, str(MAIN_PY_PATH), "--self-test"],
            env=clean_env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc_st.returncode, 0, proc_st.stderr)
        self.assertIn("SELF-TEST OK:", proc_st.stdout)

    def test_cloud_builtin_editor_via_open_flow_preserves_stub_and_no_plaintext_leak(self) -> None:
        win = self._make_win()
        win.storage_engine.set_master_password("pw-cloud-flow")
        secret_file = self.ws_dir / "cloud_flow.txt"
        secret_file.write_text("top secret cloud content", encoding="utf-8")
        win.storage_engine.set_item_mode(secret_file, "cloud")
        stub_path = win.storage_engine._stub_path(secret_file)
        self.assertFalse(secret_file.exists())
        self.assertTrue(stub_path.exists())

        item = {
            "name": "cloud_flow.txt",
            "abs_path": str(secret_file),
            "is_dir": False,
            "mode": "cloud",
        }

        # Branch A: local .pkvault exists -> unmocked _open_file_with_configured_app + CLOSE
        with mock.patch("app.main.Gtk.Dialog.run", return_value=Gtk.ResponseType.CLOSE):
            win._open_file_with_configured_app(item)
        self.assertFalse(secret_file.exists())
        self.assertTrue(stub_path.exists())

        # Branch B: local .pkvault absent (remote-only .pkcloud pull) -> CLOSE restores stub & removes plaintext
        _, rel_key = win.storage_engine._normalize_key(secret_file)
        vtarget = win.storage_engine._vault_target(rel_key, ensure_parent=False)
        self.assertTrue(vtarget.exists())
        vtarget.unlink()
        self.assertFalse(vtarget.exists())

        with mock.patch("app.main.Gtk.Dialog.run", return_value=Gtk.ResponseType.CLOSE):
            win._open_file_with_configured_app(item)
        self.assertFalse(secret_file.exists())
        self.assertTrue(stub_path.exists())

        # Branch C: remote-only .pkcloud pull + OK save preserves "cloud" mode and updates content
        if vtarget.exists():
            vtarget.unlink()
        with mock.patch("app.main.Gtk.Dialog.run", return_value=Gtk.ResponseType.OK), \
             mock.patch("app.main.Gtk.TextBuffer.get_text", return_value="updated cloud content"):
            win._open_file_with_configured_app(item)
        self.assertFalse(secret_file.exists())
        self.assertTrue(stub_path.exists())
        self.assertEqual(win._get_item_mode(secret_file), "cloud")
        self.assertEqual(win.storage_engine.read_file_content(secret_file), "updated cloud content")

    def test_network_target_rejects_invalid_tcp_ports_and_accepts_bounds(self) -> None:
        win = self._make_win()
        for bad_port in ("abc", "0", "-5", "70000"):
            win.entry_target_id.set_text(f"t_{bad_port}")
            win.entry_target_host.set_text("10.0.0.9")
            win.entry_target_port.set_text(bad_port)
            win._on_add_network_target()
            self.assertIn("port invalide", win.lbl_status.get_text())
            self.assertEqual(win.ai_agent.get_network_targets(), [])

        for ok_port in ("1", "65535"):
            win.entry_target_id.set_text(f"ok_{ok_port}")
            win.entry_target_host.set_text("10.0.0.9")
            win.entry_target_port.set_text(ok_port)
            win._on_add_network_target()
        saved_ports = {t["id"]: t["port"] for t in win.ai_agent.get_network_targets()}
        self.assertEqual(saved_ports, {"ok_1": 1, "ok_65535": 65535})

    def test_corrupted_paned_positions_and_cached_bg_rgba_draw(self) -> None:
        atomic_update_json(
            self.config_path,
            lambda d: d.update(
                {
                    "hpaned_position": "corrupt",
                    "vpaned_position": "bad",
                    "network_targets": [{"id": "badport_host", "host": "10.0.0.5", "port": "not_a_port"}],
                }
            ),
        )
        win = self._make_win()
        self.assertEqual(win.hpaned.get_position(), 175)
        self.assertEqual(win.vpaned.get_position(), 498)
        self.assertEqual(_parse_int(-50, 175, min_val=40, max_val=4000), 175)
        self.assertEqual(_parse_int(True, 498, min_val=40, max_val=4000), 498)
        self.assertEqual(_parse_int(999999, 175, min_val=40, max_val=4000), 4000)
        self.assertEqual(_parse_int(10, 498, min_val=40, max_val=4000), 40)
        self.assertEqual(_parse_int(float("nan"), 22, min_val=1, max_val=65535), 22)

        # _on_window_draw reads cached _cached_bg_rgba without hitting ThemeEngine
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 16, 16)
        cr = cairo.Context(surf)
        with mock.patch.object(win.theme_engine, "get_active_theme", side_effect=AssertionError("no disk read on draw")), \
             mock.patch.object(win.theme_engine, "get_opacity", side_effect=AssertionError("no disk read on draw")):
            self.assertFalse(win._on_window_draw(win, cr))

        win._on_theme_clicked(None, "neon-hud")
        win.theme_engine.set_opacity(0.55)
        win._apply_theme_css()
        self.assertAlmostEqual(win._cached_bg_rgba[3], 0.55, places=2)


class TestPkctlCLI(_IsolatedM2TestCase):
    def _run_pkctl(self, *args: str, stdin_text: str | None = None) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        return subprocess.run(
            [sys.executable, str(PKCTL_PATH), *args],
            env=env,
            input=stdin_text,
            capture_output=True,
            text=True,
            timeout=20,
        )

    def test_app_check_status_and_diag_json(self) -> None:
        p_app = self._run_pkctl("app", "--check", "--json")
        self.assertEqual(p_app.returncode, 0, p_app.stderr)
        self.assertTrue(json.loads(p_app.stdout)["ok"])

        # --json works both before and after subcommand
        p_st1 = self._run_pkctl("--json", "status")
        p_st2 = self._run_pkctl("status", "--json")
        self.assertEqual(p_st1.returncode, 0, p_st1.stderr)
        self.assertEqual(p_st2.returncode, 0, p_st2.stderr)
        d1 = json.loads(p_st1.stdout)
        d2 = json.loads(p_st2.stdout)
        self.assertTrue(d1["ok"])
        self.assertEqual(d1["theme"]["id"], d2["theme"]["id"])

        for subcmd in ("diag", "doctor"):
            p_diag = self._run_pkctl(subcmd, "--json")
            self.assertEqual(p_diag.returncode, 0, p_diag.stderr)
            diag_data = json.loads(p_diag.stdout)
            self.assertTrue(diag_data["ok"])
            self.assertTrue(diag_data["checks"]["config_valid"])

    def test_theme_opacity_and_config_commands(self) -> None:
        p_list = self._run_pkctl("theme", "list", "--json")
        self.assertEqual(p_list.returncode, 0)
        self.assertGreaterEqual(len(json.loads(p_list.stdout)["themes"]), 3)

        p_set = self._run_pkctl("theme", "set", "stealth-glass", "--json")
        self.assertEqual(p_set.returncode, 0)
        self.assertEqual(json.loads(p_set.stdout)["active_theme"], "stealth-glass")

        p_bad_theme = self._run_pkctl("theme", "set", "does-not-exist")
        self.assertNotEqual(p_bad_theme.returncode, 0)

        p_op = self._run_pkctl("opacity", "0.65", "--json")
        self.assertEqual(p_op.returncode, 0)
        self.assertAlmostEqual(json.loads(p_op.stdout)["window_opacity"], 0.65, places=2)

        for bad_op in ("0.05", "1.5", "nan", "abc"):
            p_bad = self._run_pkctl("opacity", bad_op)
            self.assertNotEqual(p_bad.returncode, 0)

        p_cfg_show = self._run_pkctl("config", "show", "--json")
        self.assertEqual(p_cfg_show.returncode, 0)
        self.assertEqual(json.loads(p_cfg_show.stdout)["settings"]["active_theme"], "stealth-glass")

        p_cfg_get = self._run_pkctl("config", "get", "ai.provider", "--json")
        self.assertEqual(p_cfg_get.returncode, 0)
        self.assertEqual(json.loads(p_cfg_get.stdout)["value"], "gemini")

        p_cfg_set_bool = self._run_pkctl("config", "set", "hud.lol_fastswitch_enabled", "true", "--json")
        self.assertEqual(p_cfg_set_bool.returncode, 0)
        self.assertIs(json.loads(p_cfg_set_bool.stdout)["value"], True)

        p_cfg_set_str = self._run_pkctl("config", "set", "hud.lol_windows_bootnum", "0002", "--json")
        self.assertEqual(p_cfg_set_str.returncode, 0)
        self.assertEqual(json.loads(p_cfg_set_str.stdout)["value"], "0002")

        p_cfg_miss = self._run_pkctl("config", "get", "missing.key")
        self.assertNotEqual(p_cfg_miss.returncode, 0)

    def test_mode_and_storage_subcommands(self) -> None:
        # Set master password & unlock
        p_pw = self._run_pkctl("storage", "passwd", "--password", "cli-secret", "--json")
        self.assertEqual(p_pw.returncode, 0, p_pw.stderr)
        self.assertTrue(json.loads(p_pw.stdout)["has_master_password"])

        p_un = self._run_pkctl("storage", "unlock", "--password-stdin", "--json", stdin_text="cli-secret\n")
        self.assertEqual(p_un.returncode, 0, p_un.stderr)
        self.assertTrue(json.loads(p_un.stdout)["unlocked"])

        p_un_bad = self._run_pkctl("storage", "unlock", "--password", "wrong")
        self.assertNotEqual(p_un_bad.returncode, 0)

        # Create a test file (mode requires unlocked vault for cloud/synced? Wait: each pkctl call is a new process,
        # so in isolated CLI runs without daemon cache, let's verify mode local/synced/cloud error or success)
        # Wait: StorageEngine only holds master_key in memory! If has_master_password is True, a fresh pkctl process
        # will raise VaultLockedError for synced/cloud until unlocked in-process!
        # Let's test mode BEFORE setting master password OR test both VaultLockedError (exit != 0) and fresh unlocked flow:
        sample = self.ws_dir / "cli_note.txt"
        sample.write_text("cli data", encoding="utf-8")

        # When vault has master password and fresh pkctl process isn't unlocked, mode cloud fails cleanly (exit != 0)
        p_locked = self._run_pkctl("mode", "cloud", str(sample), "--json")
        self.assertNotEqual(p_locked.returncode, 0)

        # mode local succeeds with exit 0; bogus/missing fail with non-zero
        p_local = self._run_pkctl("mode", "local", str(sample), "--json")
        self.assertEqual(p_local.returncode, 0, p_local.stderr)
        self.assertEqual(json.loads(p_local.stdout)["mode"], "local")

        # Exercise cmd_mode for synced -> cloud -> local via pkctl.main with an unlocked StorageEngine
        import importlib.machinery
        import importlib.util
        import io
        from contextlib import redirect_stdout

        loader = importlib.machinery.SourceFileLoader("pkctl_mod", str(PKCTL_PATH))
        spec = importlib.util.spec_from_loader("pkctl_mod", loader)
        assert spec is not None
        pkctl_mod = importlib.util.module_from_spec(spec)
        loader.exec_module(pkctl_mod)

        unlocked_se = StorageEngine()
        ok_unlock, msg_unlock = unlocked_se.unlock("cli-secret")
        self.assertTrue(ok_unlock, msg_unlock)
        with mock.patch.object(pkctl_mod, "StorageEngine", return_value=unlocked_se):
            for target_m in ("synced", "cloud", "local"):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = pkctl_mod.main(["mode", target_m, str(sample), "--json"])
                self.assertEqual(rc, 0, buf.getvalue())
                self.assertEqual(json.loads(buf.getvalue())["mode"], target_m)

        p_bad_mode = self._run_pkctl("mode", "bogus", str(sample))
        self.assertNotEqual(p_bad_mode.returncode, 0)
        p_miss = self._run_pkctl("mode", "local", str(self.ws_dir / "missing.txt"))
        self.assertNotEqual(p_miss.returncode, 0)

        # storage sync with isolated rclone alias
        p_sync = self._run_pkctl("storage", "sync", "--json")
        self.assertEqual(p_sync.returncode, 0, p_sync.stderr)
        self.assertTrue(json.loads(p_sync.stdout)["ok"])

        # storage pins (including mid-position --json)
        pin_dir = self.ws_dir / "pinned_cli"
        pin_dir.mkdir()
        p_add = self._run_pkctl("storage", "pins", "add", "clipin", str(pin_dir), "--dir", "--json")
        self.assertEqual(p_add.returncode, 0, p_add.stderr)
        pid = json.loads(p_add.stdout)["compartment"]["id"]

        p_plist = self._run_pkctl("storage", "--json", "pins", "list")
        self.assertEqual(p_plist.returncode, 0, p_plist.stderr)
        self.assertTrue(any(c["id"] == pid for c in json.loads(p_plist.stdout)["compartments"]))

        p_pmv = self._run_pkctl("storage", "pins", "move", pid, "up", "--json")
        self.assertEqual(p_pmv.returncode, 0)

        p_prem = self._run_pkctl("storage", "pins", "remove", pid, "--json")
        self.assertEqual(p_prem.returncode, 0)

        p_prem_miss = self._run_pkctl("storage", "pins", "remove", "no_such_pin")
        self.assertNotEqual(p_prem_miss.returncode, 0)

        # storage open-with
        p_ow_ext = self._run_pkctl("storage", "open-with", "set-ext", ".py", "code", "--json")
        self.assertEqual(p_ow_ext.returncode, 0)
        p_ow_file = self._run_pkctl("storage", "open-with", "set-file", str(sample), "term:nvim", "--json")
        self.assertEqual(p_ow_file.returncode, 0)
        p_ow_show = self._run_pkctl("storage", "open-with", "show", str(sample), "--json")
        self.assertEqual(json.loads(p_ow_show.stdout)["opener"], "term:nvim")
        p_ow_cf = self._run_pkctl("storage", "open-with", "clear-file", str(sample), "--json")
        self.assertEqual(p_ow_cf.returncode, 0)
        p_ow_ce = self._run_pkctl("storage", "open-with", "clear-ext", ".py", "--json")
        self.assertEqual(p_ow_ce.returncode, 0)
        p_ow_dt = self._run_pkctl("storage", "open-with", "set-default-text", "builtin", "--json")
        self.assertEqual(p_ow_dt.returncode, 0)

    def test_ai_subcommands(self) -> None:
        p_prov = self._run_pkctl("ai", "provider", "ollama", "--model", "llama3.2", "--json")
        self.assertEqual(p_prov.returncode, 0, p_prov.stderr)
        self.assertEqual(json.loads(p_prov.stdout)["ai"]["model"], "llama3.2")

        # Updating only api-key without --model preserves llama3.2
        p_prov2 = self._run_pkctl("ai", "provider", "--api-key", "k123", "--json")
        self.assertEqual(p_prov2.returncode, 0)
        ai_out = json.loads(p_prov2.stdout)["ai"]
        self.assertEqual(ai_out["model"], "llama3.2")
        self.assertTrue(ai_out["has_api_key"])

        p_bad_prov = self._run_pkctl("ai", "provider", "unknown_llm")
        self.assertNotEqual(p_bad_prov.returncode, 0)

        # hosts add/list/ping/remove
        p_hadd = self._run_pkctl("ai", "hosts", "add", "srv1", "127.0.0.1", "--port", "65432", "--user", "ops", "--json")
        self.assertEqual(p_hadd.returncode, 0)
        p_hlist = self._run_pkctl("ai", "hosts", "list", "--json")
        self.assertEqual(len(json.loads(p_hlist.stdout)["targets"]), 1)
        p_hping = self._run_pkctl("ai", "hosts", "ping", "srv1", "--json")
        self.assertNotEqual(p_hping.returncode, 0)  # closed port -> exit 1
        p_hrem = self._run_pkctl("ai", "hosts", "remove", "srv1", "--json")
        self.assertEqual(p_hrem.returncode, 0)
        p_hrem_miss = self._run_pkctl("ai", "hosts", "remove", "srv1")
        self.assertNotEqual(p_hrem_miss.returncode, 0)

        # prompt -> pending -> cancel -> prompt -> confirm
        p_pr = self._run_pkctl("ai", "prompt", "exec", "echo", "cli_cancel", "--json")
        self.assertEqual(p_pr.returncode, 0)
        act_id = json.loads(p_pr.stdout)["pending_confirmation"]["id"]

        p_pend = self._run_pkctl("ai", "pending", "--json")
        self.assertEqual(p_pend.returncode, 0)
        self.assertTrue(any(it["id"] == act_id for it in json.loads(p_pend.stdout)["pending"]))

        p_canc = self._run_pkctl("ai", "cancel", act_id, "--json")
        self.assertEqual(p_canc.returncode, 0)
        self.assertTrue(json.loads(p_canc.stdout)["ok"])

        p_pr2 = self._run_pkctl("ai", "prompt", "exec", "echo", "cli_ok", "--json")
        act_id2 = json.loads(p_pr2.stdout)["pending_confirmation"]["id"]
        p_conf = self._run_pkctl("ai", "confirm", act_id2, "--json")
        self.assertEqual(p_conf.returncode, 0)
        conf_data = json.loads(p_conf.stdout)
        self.assertTrue(conf_data["ok"])
        self.assertIn("cli_ok", conf_data["reply"])

        p_bad_conf = self._run_pkctl("ai", "confirm", "act-doesnotexist")
        self.assertNotEqual(p_bad_conf.returncode, 0)

    def test_ai_hosts_invalid_ports_rejected_with_nonzero_exit(self) -> None:
        for bad_port in ("0", "-5", "70000"):
            p_human = self._run_pkctl("ai", "hosts", "add", "srv_bad", "127.0.0.1", "--port", bad_port)
            self.assertNotEqual(p_human.returncode, 0)
            p_json = self._run_pkctl("ai", "hosts", "add", "srv_bad", "127.0.0.1", "--port", bad_port, "--json")
            self.assertNotEqual(p_json.returncode, 0)
            self.assertFalse(json.loads(p_json.stdout)["ok"])

        p_list = self._run_pkctl("ai", "hosts", "list", "--json")
        self.assertEqual(p_list.returncode, 0)
        self.assertEqual(json.loads(p_list.stdout)["targets"], [])

        p_ok = self._run_pkctl("ai", "hosts", "add", "srv_ok", "127.0.0.1", "--port", "2222", "--json")
        self.assertEqual(p_ok.returncode, 0)
        for bad_port in ("0", "70000"):
            p_ping = self._run_pkctl("ai", "hosts", "ping", "srv_ok", "--port", bad_port, "--json")
            self.assertNotEqual(p_ping.returncode, 0)
            self.assertFalse(json.loads(p_ping.stdout)["ok"])

    def test_diag_is_strictly_non_mutating_on_uninitialized_paths(self) -> None:
        fresh = self.tmp_root / "uninit_diag"
        fresh.mkdir()
        diag_env = os.environ.copy()
        diag_env.update(
            {
                "PROJECT_K_CONFIG_PATH": str(fresh / "cfg" / "settings.json"),
                "PROJECT_K_STATE_PATH": str(fresh / "cfg" / "storage_state.json"),
                "PROJECT_K_VAULT_DIR": str(fresh / "vault"),
                "PROJECT_K_GDRIVE_DIR": str(fresh / "gdrive"),
                "PROJECT_K_COMPARTMENTS_ROOT": str(fresh / "compartments"),
                "PROJECT_K_CONFIRMATIONS_PATH": str(fresh / "cfg" / "ai_confirmations.json"),
            }
        )
        for subcmd in ("diag", "doctor"):
            proc = subprocess.run(
                [sys.executable, str(PKCTL_PATH), subcmd, "--json"],
                env=diag_env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertTrue(payload["ok"])
            self.assertIn("storage_backend", payload["checks"])
            self.assertIn("ai_config", payload["checks"])
            self.assertFalse((fresh / "cfg").exists())
            self.assertFalse((fresh / "vault").exists())
            self.assertFalse((fresh / "gdrive").exists())
            self.assertFalse((fresh / "compartments").exists())


@unittest.skipUnless(GTK_AVAILABLE, "GTK display required for vault UI dialog tests")
class KeePassVaultDialogTestCase(unittest.TestCase):
    """Vérifie la confirmation et la coloration rouge du générateur de mot de passe."""

    def setUp(self) -> None:
        from app.pk_vault import VaultWindow
        self.win = VaultWindow(db=Path("/tmp/dummy.kdbx"), keyfile=None)

    def _find_buttons(self, widget: Gtk.Widget) -> list:
        res = []
        if isinstance(widget, Gtk.Button):
            res.append(widget)
        if isinstance(widget, Gtk.Container):
            for ch in widget.get_children():
                res.extend(self._find_buttons(ch))
        return res

    def test_custom_password_generator(self) -> None:
        from app.pk_vault import generate_custom_password
        pw = generate_custom_password(32, True, True, True, True)
        self.assertEqual(len(pw), 32)
        pw_digits = generate_custom_password(12, False, False, True, False)
        self.assertTrue(pw_digits.isdigit())

    def test_confirm_dialog_responses(self) -> None:
        with mock.patch.object(Gtk.Dialog, "run", return_value=Gtk.ResponseType.YES):
            self.assertTrue(self.win._confirm_password_overwrite(self.win))
        with mock.patch.object(Gtk.Dialog, "run", return_value=Gtk.ResponseType.CANCEL):
            self.assertFalse(self.win._confirm_password_overwrite(self.win))

    def test_entry_dialog_dynamic_red_button_and_confirmation(self) -> None:
        existing = {
            "title": "Compte Test",
            "username": "user",
            "password": "Password123!",
            "url": "https://example.com",
            "group": "",
            "notes": "",
        }

        # 1. Entrée existante avec mot de passe : bouton rouge pk-tag-danger
        captured = {}
        with mock.patch.object(Gtk.Dialog, "run", autospec=True) as mock_run:
            def fake_run(dlg):
                btns = self._find_buttons(dlg)
                gen_btn = [b for b in btns if b.get_label() == "générer"][0]
                captured["danger"] = gen_btn.get_style_context().has_class("pk-tag-danger")
                captured["tag"] = gen_btn.get_style_context().has_class("pk-tag")
                return Gtk.ResponseType.CLOSE
            mock_run.side_effect = fake_run
            self.win.open_entry_dialog(entry=existing, is_new=False)

        self.assertTrue(captured["danger"])
        self.assertFalse(captured["tag"])

        # 2. Nouvelle entrée : neutre au départ, devient rouge lors de la saisie
        captured_new = {}
        with mock.patch.object(Gtk.Dialog, "run", autospec=True) as mock_run:
            def fake_run_new(dlg):
                btns = self._find_buttons(dlg)
                gen_btn = [b for b in btns if b.get_label() == "générer"][0]
                captured_new["init_danger"] = gen_btn.get_style_context().has_class("pk-tag-danger")
                captured_new["init_tag"] = gen_btn.get_style_context().has_class("pk-tag")

                def find_entries(w):
                    res = []
                    if isinstance(w, Gtk.Entry):
                        res.append(w)
                    if isinstance(w, Gtk.Container):
                        for c in w.get_children():
                            res.extend(find_entries(c))
                    return res
                pw_entry = [e for e in find_entries(dlg) if not e.get_visibility()][0]
                pw_entry.set_text("typed_pw")
                captured_new["typed_danger"] = gen_btn.get_style_context().has_class("pk-tag-danger")

                pw_entry.set_text("")
                captured_new["cleared_danger"] = gen_btn.get_style_context().has_class("pk-tag-danger")
                captured_new["cleared_tag"] = gen_btn.get_style_context().has_class("pk-tag")
                return Gtk.ResponseType.CLOSE
            mock_run.side_effect = fake_run_new
            self.win.open_entry_dialog(is_new=True)

        self.assertFalse(captured_new["init_danger"])
        self.assertTrue(captured_new["init_tag"])
        self.assertTrue(captured_new["typed_danger"])
        self.assertFalse(captured_new["cleared_danger"])
        self.assertTrue(captured_new["cleared_tag"])

        # 3. Confirmation obligatoire avant d'écraser
        with mock.patch.object(Gtk.Dialog, "run", autospec=True) as mock_run, \
             mock.patch.object(self.win, "_confirm_password_overwrite", return_value=False) as mock_confirm, \
             mock.patch.object(self.win, "open_password_generator_dialog") as mock_open_gen:
            def fake_run_cancel(dlg):
                gen_btn = [b for b in self._find_buttons(dlg) if b.get_label() == "générer"][0]
                gen_btn.clicked()
                return Gtk.ResponseType.CLOSE
            mock_run.side_effect = fake_run_cancel
            self.win.open_entry_dialog(entry=existing, is_new=False)
            self.assertTrue(mock_confirm.called)
            self.assertFalse(mock_open_gen.called)

        with mock.patch.object(Gtk.Dialog, "run", autospec=True) as mock_run, \
             mock.patch.object(self.win, "_confirm_password_overwrite", return_value=True) as mock_confirm, \
             mock.patch.object(self.win, "open_password_generator_dialog") as mock_open_gen:
            def fake_run_ok(dlg):
                gen_btn = [b for b in self._find_buttons(dlg) if b.get_label() == "générer"][0]
                gen_btn.clicked()
                return Gtk.ResponseType.CLOSE
            mock_run.side_effect = fake_run_ok
            self.win.open_entry_dialog(entry=existing, is_new=False)
            self.assertTrue(mock_confirm.called)
            self.assertTrue(mock_open_gen.called)

    def test_password_generator_dialog_apply_button_styling(self) -> None:
        target = Gtk.Entry()
        target.set_text("already_has_password")

        captured = []
        with mock.patch.object(Gtk.Dialog, "run", autospec=True) as mock_run:
            def fake_run(dlg):
                captured.extend(self._find_buttons(dlg))
                return Gtk.ResponseType.OK
            mock_run.side_effect = fake_run
            self.win.open_password_generator_dialog(target_entry=target)

        btn_replace = [b for b in captured if b.get_label() == "Remplacer le mot de passe"]
        self.assertEqual(len(btn_replace), 1)
        self.assertTrue(btn_replace[0].get_style_context().has_class("pk-tag-danger"))

        captured.clear()
        target.set_text("")
        with mock.patch.object(Gtk.Dialog, "run", autospec=True) as mock_run:
            def fake_run2(dlg):
                captured.extend(self._find_buttons(dlg))
                return Gtk.ResponseType.OK
            mock_run.side_effect = fake_run2
            self.win.open_password_generator_dialog(target_entry=target)

        btn_apply = [b for b in captured if b.get_label() == "Appliquer à la fiche"]
        self.assertEqual(len(btn_apply), 1)
        self.assertTrue(btn_apply[0].get_style_context().has_class("pk-tag-active"))

    def test_lock_screen_database_and_key_selectors(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            mock_cfg = Path(tmpdir) / "vault_mock.json"
            with mock.patch("app.pk_vault.CONFIG_PATH", mock_cfg):
                # 1. Base inexistante -> message introuvable & alerte pk-tag-danger
                self.win.backend.db = Path("/tmp/nonexistent_vault.kdbx")
                self.win._update_lock_paths_display()
                self.assertIn("introuvable", self.win.lbl_db.get_text())
                self.assertTrue(self.win.lbl_db.get_style_context().has_class("pk-tag-danger"))

                # 2. Base existante -> nom & pk-accent
                real_file = Path(__file__)
                self.win.backend.db = real_file
                self.win._update_lock_paths_display()
                self.assertEqual(self.win.lbl_db.get_text(), real_file.name)
                self.assertTrue(self.win.lbl_db.get_style_context().has_class("pk-accent"))

                # 3. Clé : association puis retrait
                self.win.backend.keyfile = real_file
                self.win._update_lock_paths_display()
                self.assertEqual(self.win.lbl_key.get_text(), real_file.name)
                self.assertTrue(self.win.btn_clear_key.get_visible())

                self.win._on_clear_key()
                self.assertIsNone(self.win.backend.keyfile)
                self.assertEqual(self.win.lbl_key.get_text(), "aucune")
                self.assertFalse(self.win.btn_clear_key.get_visible())

                # 4. Dialogue de configuration des chemins
                with mock.patch.object(Gtk.Dialog, "run", return_value=Gtk.ResponseType.CLOSE):
                    self.win._open_vault_settings_dialog()

    def test_parse_xml_vault_single_pass_entries_and_groups(self) -> None:
        from app.pk_vault import KeePassBackend, VaultError

        def ent(title, user, pw, url="", notes=""):
            return (
                "<Entry><UUID>x</UUID>"
                f"<String><Key>Title</Key><Value>{title}</Value></String>"
                f"<String><Key>UserName</Key><Value>{user}</Value></String>"
                f"<String><Key>Password</Key><Value ProtectInMemory=\"True\">{pw}</Value></String>"
                f"<String><Key>URL</Key><Value>{url}</Value></String>"
                f"<String><Key>Notes</Key><Value>{notes}</Value></String>"
                "<History><Entry><String><Key>Title</Key><Value>OLD</Value></String></Entry></History></Entry>"
            )

        xml = (
            "<KeePassFile><Root><Group><Name>DB</Name>"
            + ent("rootentry", "u0", "p0")
            + "<Group><Name>Work</Name>" + ent("b", "u2", "p2", "https://b.io") + ent("A", "u1", "p1")
            + "<Group><Name>Deep</Name></Group></Group>"
            + "<Group><Name>Recycle Bin</Name>" + ent("trashed", "u", "p") + "</Group>"
            + "</Group></Root></KeePassFile>"
        )
        entries, groups = KeePassBackend.parse_xml_vault(xml)
        self.assertEqual(groups, ["Work", "Work/Deep"])
        self.assertEqual([(e["group"], e["title"]) for e in entries],
                         [("", "rootentry"), ("Work", "A"), ("Work", "b")])
        self.assertEqual(entries[2]["url"], "https://b.io")
        self.assertEqual(entries[1]["password"], "p1")
        self.assertNotIn("OLD", [e["title"] for e in entries])
        with self.assertRaises(VaultError):
            KeePassBackend.parse_xml_vault("<KeePassFile></KeePassFile>")

    def test_theme_engine_cache_detects_external_change(self) -> None:
        import time as _t
        from app.theme_engine import ThemeEngine
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = Path(tmpdir) / "settings.json"
            cfg.write_text(json.dumps({"window_opacity": 0.5}), encoding="utf-8")
            old = _t.time() - 5
            os.utime(cfg, (old, old))
            te = ThemeEngine(config_path=cfg, themes_dir=Path(tmpdir) / "none", export_root=tmpdir, dry_run=True)
            self.assertAlmostEqual(te.get_opacity(), 0.5)
            self.assertAlmostEqual(te.get_opacity(), 0.5)  # cache hit
            te.settings["window_opacity"] = 0.99  # mutation locale ne doit pas polluer le cache
            self.assertAlmostEqual(te.get_opacity(), 0.5)
            cfg.write_text(json.dumps({"window_opacity": 0.7}), encoding="utf-8")
            self.assertAlmostEqual(te.get_opacity(), 0.7)

    def test_xml_group_tree_helpers(self) -> None:
        import xml.etree.ElementTree as ET
        from app.pk_vault import _find_xml_group, _find_xml_group_parent, _ensure_xml_group

        xml_data = "<KeePassFile><Root><Group><Name>Root</Name><Group><Name>Work</Name><Group><Name>Servers</Name></Group></Group></Group></Root></KeePassFile>"
        tree = ET.fromstring(xml_data)
        rg = tree.find("./Root/Group")

        # Recherche parent & enfant
        p, c = _find_xml_group_parent(rg, ["Work", "Servers"])
        self.assertIsNotNone(p)
        self.assertIsNotNone(c)
        self.assertEqual(p.find("Name").text, "Work")
        self.assertEqual(c.find("Name").text, "Servers")

        # Déplacement dans un nouveau dossier créé à la volée
        dest = _ensure_xml_group(rg, ["Personal", "Cloud"])
        p.remove(c)
        dest.append(c)

        # Vérification nouvelle arborescence
        p2, c2 = _find_xml_group_parent(rg, ["Personal", "Cloud", "Servers"])
        self.assertIsNotNone(p2)
        self.assertIsNotNone(c2)
        self.assertEqual(c2.find("Name").text, "Servers")

    def test_project_k_custom_file_picker_dialog(self) -> None:
        from app.pk_vault import ProjectKFilePickerDialog

        with tempfile.TemporaryDirectory() as tmpdir:
            td = Path(tmpdir)
            k1 = td / "auth_key.key"
            k1.write_bytes(b"sample_key")
            db1 = td / "database.kdbx"
            db1.write_bytes(b"sample_db")

            picker = ProjectKFilePickerDialog(
                title="project_k // sélection du fichier clé",
                start_dir=td,
                file_patterns=[".key", ".keyx"],
            )
            self.assertEqual(picker.current_dir, td.resolve())
            self.assertTrue(picker.filter_only_patterns)

            # Sélection directe de fichier
            picker._select_file(k1)
            self.assertEqual(picker.selected_path, k1)
            self.assertTrue(picker.btn_select.get_sensitive())

            # Bascule de filtre
            picker._on_toggle_filter()
            self.assertFalse(picker.filter_only_patterns)
            picker._on_toggle_filter()
            self.assertTrue(picker.filter_only_patterns)

            # Intégration VaultWindow._on_choose_key & _on_choose_db
            def fake_run_key(self):
                self.selected_path = k1
                return Gtk.ResponseType.ACCEPT

            def fake_run_db(self):
                self.selected_path = db1
                return Gtk.ResponseType.ACCEPT

            mock_cfg = td / "vault_isolated.json"
            with mock.patch("app.pk_vault.CONFIG_PATH", mock_cfg), \
                 mock.patch.object(ProjectKFilePickerDialog, "run", side_effect=fake_run_key, autospec=True):
                self.win._on_choose_key()
                self.assertEqual(self.win.backend.keyfile, k1)
                self.assertEqual(self.win.lbl_key.get_text(), k1.name)

            with mock.patch("app.pk_vault.CONFIG_PATH", mock_cfg), \
                 mock.patch.object(ProjectKFilePickerDialog, "run", side_effect=fake_run_db, autospec=True):
                self.win._on_choose_db()
                self.assertEqual(self.win.backend.db, db1)
                self.assertEqual(self.win.lbl_db.get_text(), db1.name)

            # Test recherche en profondeur et fichiers clés sans extension
            k_raw = td / "key"
            k_raw.write_bytes(b"raw_key_content")
            sub = td / "nested"
            sub.mkdir()
            sub_key = sub / "deep_key.key"
            sub_key.write_bytes(b"deep_key")

            self.assertTrue(picker._matches_pattern(k_raw))
            picker.search_filter = "deep_key"
            picker.refresh_files()
            box_labels = []
            for ch in picker.files_list_box.get_children():
                if isinstance(ch, Gtk.Box):
                    for sub_w in ch.get_children():
                        if isinstance(sub_w, Gtk.Button):
                            box_labels.append(sub_w.get_label().strip())
            self.assertTrue(any("deep_key.key" in lbl for lbl in box_labels))

            # Test initialisation VaultWindow avec db=None
            from app.pk_vault import VaultWindow, detect_paths, save_paths
            win_empty = VaultWindow(None, None)
            self.assertIsNone(win_empty.backend.db)
            self.assertIn("aucune base", win_empty.lbl_title.get_text())
            win_empty.destroy()

            # Test save_paths & detect_paths avec chemins personnalisés
            mock_cfg = td / "vault_isolated.json"
            with mock.patch("app.pk_vault.CONFIG_PATH", mock_cfg):
                custom_db = td / "custom_test.kdbx"
                custom_key = td / "custom_test.key"
                custom_key.write_bytes(b"key")
                save_paths(custom_db, custom_key)
                d_res, k_res = detect_paths()
                self.assertEqual(d_res, custom_db)
                self.assertEqual(k_res, custom_key)


@unittest.skipUnless(GTK_AVAILABLE, "GTK display required for perf monitor tests")
class PerfMonitorTestCase(unittest.TestCase):
    """Vérifie la télémétrie /proc et la fenêtre minimaliste PerfWindow."""

    def test_telemetry_and_perf_window(self) -> None:
        from app.pk_perf import PerfWindow, SystemTelemetry, _fmt_rate, _fmt_uptime, inspect_process_metadata

        self.assertEqual(_fmt_rate(512), "  512 B/s")
        self.assertIn("KB/s", _fmt_rate(2048))
        self.assertIn("MB/s", _fmt_rate(2 * 1024 * 1024))
        self.assertEqual(_fmt_uptime(3665), "1h01m")

        tel = SystemTelemetry(history_len=10)
        s1 = tel.sample(sort_by="ram")
        s2 = tel.sample(sort_by="cpu", query="python")
        self.assertGreater(s1["mem"]["total_gb"], 0)
        for mk in ("cached_gb", "committed_gb", "buffers_gb", "slab_gb"):
            self.assertIn(mk, s1["mem"])
        for hk in ("cpu_model", "logical_cores", "physical_cores"):
            self.assertIn(hk, s1["hardware"])
            self.assertTrue(bool(s1["hardware"][hk]))
        self.assertEqual(len(tel.cpu_history), 10)
        self.assertTrue(all("python" in p["name"].lower() or str(p["pid"]) == "python" for p in s2["processes"]))

        win = PerfWindow(standalone=False, start_timer=False)
        self.addCleanup(win.destroy)
        self.assertIs(win.topbar_content.get_parent(), win.topbar)
        self.assertIs(win.win_controls_box.get_parent(), win.topbar)
        self.assertFalse(hasattr(win, "entry_filter"))
        self.assertFalse(hasattr(win, "btn_kill"))
        win.set_sort("cpu")
        self.assertEqual(win.sort_by, "cpu")
        self.assertTrue(win.sort_desc)
        win._on_col_header_clicked("cpu")
        self.assertFalse(win.sort_desc)
        win._on_col_header_clicked("cpu")
        self.assertTrue(win.sort_desc)
        meta = inspect_process_metadata(os.getpid())
        self.assertEqual(meta["pid"], os.getpid())
        menu = win._build_proc_context_menu(os.getpid(), "python")
        labels = [item.get_label() for item in menu.get_children() if hasattr(item, "get_label") and item.get_label()]
        self.assertTrue(any("emplacement" in lbl.lower() for lbl in labels), labels)
        self.assertTrue(any("terminer" in lbl.lower() for lbl in labels), labels)
        win.toggle_pause()
        self.assertTrue(win.paused)
        win.toggle_pause()
        self.assertFalse(win.paused)
        win._cycle_rate()
        self.assertEqual(win.interval_ms, 2000)

        # Tabs CPU & Mémoire (cliquables + garde largeur min <= 860px)
        win.show_all()
        while Gtk.events_pending():
            Gtk.main_iteration()
        for tab_name in ("cpu", "ram", "overview"):
            win.show_tab(tab_name)
            while Gtk.events_pending():
                Gtk.main_iteration()
            self.assertEqual(win.view_stack.get_visible_child_name(), tab_name)
            mw, _ = win.get_preferred_width()
            self.assertLessEqual(mw, 860)

        # Échap depuis l'onglet CPU revient à la vue globale sans fermer la fenêtre
        win.show_tab("cpu")
        ev_esc = mock.MagicMock()
        ev_esc.keyval = Gdk.KEY_Escape
        ev_esc.state = 0
        self.assertTrue(win._on_base_key_press(win, ev_esc))
        self.assertEqual(win.active_tab, "overview")

        # Préservation du scroll vertical sur rafraîchissement des processus
        vadj = win.proc_scroll.get_vadjustment()
        if vadj.get_upper() > vadj.get_page_size():
            vadj.set_value(max(1.0, vadj.get_upper() - vadj.get_page_size()))
            win._tick()
            while Gtk.events_pending():
                Gtk.main_iteration()
            self.assertGreater(vadj.get_value(), 0.0)

    def test_pkctl_perf_self_test(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(PKCTL_PATH), "perf", "--self-test", "--json"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["mode"], "self-test")

    def test_os_modules_browser_sysutils_bar_net_wall_lock(self) -> None:
        import importlib.util
        from app.pk_browser import load_bookmarks, resolve_omnibox_target, save_bookmarks
        from app.pk_sysutils import get_battery, get_brightness, get_ram_percent, get_wifi_state

        # 1. Navigateur : omnibox + favoris isolés
        self.assertEqual(resolve_omnibox_target("example.org"), "https://example.org")
        self.assertIn("duckduckgo.com/?q=hyprland+wayland", resolve_omnibox_target("hyprland wayland"))
        with tempfile.TemporaryDirectory() as td:
            bm_cfg = Path(td) / "browser.json"
            save_bookmarks([{"title": "DDG", "url": "https://duckduckgo.com"}], bm_cfg)
            self.assertEqual(len(load_bookmarks(bm_cfg)), 1)

        # 2. Sysutils
        self.assertGreaterEqual(get_ram_percent(), 0)
        self.assertIn("percent", get_battery())
        self.assertIn("available", get_brightness())
        self.assertIn("label", get_wifi_state())

        # 3. Wallpaper Cairo self-test
        with tempfile.TemporaryDirectory() as td:
            spec_w = importlib.util.spec_from_file_location("pk_wall", str(REPO_ROOT / "overlay-os" / "wallpaper" / "pk-wall.py"))
            mw = importlib.util.module_from_spec(spec_w)
            spec_w.loader.exec_module(mw)
            out_png = mw.render_wallpaper(Path(td) / "wall.png", width=640, height=360)
            self.assertTrue(out_png.exists() and out_png.stat().st_size > 100)

        # 4. Barre rétractable
        spec_b = importlib.util.spec_from_file_location("pk_bar", str(REPO_ROOT / "overlay-os" / "bar" / "pk-bar.py"))
        mb = importlib.util.module_from_spec(spec_b)
        spec_b.loader.exec_module(mb)
        bar = mb.RetractableTopBar(standalone=False)
        self.assertTrue(bar.root.get_visible())
        self.assertTrue(bar.inner.get_visible())
        bar._expand_now()
        self.assertTrue(bar.inner.get_visible())
        bar._collapse_now()
        self.assertTrue(bar.inner.get_visible())
        bar.destroy()

        # 4b. Curseur minimaliste XCursor
        with tempfile.TemporaryDirectory() as td:
            spec_c = importlib.util.spec_from_file_location("pk_cursor", str(REPO_ROOT / "overlay-os" / "cursor" / "pk-cursor.py"))
            mc = importlib.util.module_from_spec(spec_c)
            spec_c.loader.exec_module(mc)
            cdir = mc.generate_cursor_theme(Path(td) / "Project_K_Cursor")
            self.assertEqual((cdir / "cursors" / "left_ptr").read_bytes()[:4], b"Xcur")

        # 4c. Persistance géométrie fenêtre (pas de plein écran au démarrage)
        with tempfile.TemporaryDirectory() as td:
            from app.pk_viewer import BaseMinimalViewerWindow, load_window_geometry
            from app.theme_engine import ThemeEngine
            te_g = ThemeEngine(config_path=Path(td) / "settings.json", themes_dir=Path(td) / "none", export_root=td, dry_run=True)
            v1 = BaseMinimalViewerWindow(Path("test.txt"), "perf", theme_engine=te_g, width=700, height=450)
            v1.resize(777, 511)
            v1.destroy()
            saved_g = load_window_geometry(te_g, "viewer_perf")
            self.assertIsNotNone(saved_g)
            self.assertEqual((saved_g["w"], saved_g["h"]), (777, 511))
            v2 = BaseMinimalViewerWindow(Path("test.txt"), "perf", theme_engine=te_g, width=700, height=450)
            self.assertEqual(v2.get_default_size(), (777, 511))
            self.assertFalse(v2._is_fullscreen)
            v2.destroy()

        # 5. CLI self-tests (browser, vault, net, power, welcome, settings)
        for subcmd in ("browser", "vault", "net", "power", "welcome", "settings"):
            proc = subprocess.run(
                [sys.executable, str(PKCTL_PATH), subcmd, "--self-test", "--json"],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(json.loads(proc.stdout)["ok"])


if __name__ == "__main__":
    unittest.main()
