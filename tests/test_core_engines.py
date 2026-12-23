#!/usr/bin/env python3
"""
Tests unitaires et d'intégration isolés pour Project_K (Milestone M1) :
  - Config centrale & persistance atomique verrouillée
  - ThemeEngine (thèmes, fallback vide, opacité 0.15-1.0, 7 exports, profils, dry-run)
  - StorageEngine (Master Password, AES-GCM PKENC2, fail-closed, PKENC1 migration,
    Rclone alias isolé sans fuite en clair, rename/delete sync, openers, compartiments)
  - ProjectKAIAgent (Gemini/Ollama/OpenAI mockés, outils fichiers/OS, network_targets,
    file de confirmation persistante par ID et blocage strict des actions critiques)
"""

import hashlib
import hmac
import io
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from cryptography.exceptions import InvalidTag

from app.ai_agent import ProjectKAIAgent
from app.storage_engine import StorageEngine, VaultLockedError
from app.theme_engine import (
    ThemeEngine,
    atomic_read_json,
    atomic_update_json,
    atomic_write_json,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
REPO_SETTINGS_PATH = REPO_ROOT / "config" / "settings.json"
REPO_STATE_PATH = REPO_ROOT / "config" / "storage_state.json"
REPO_THEMES_DIR = REPO_ROOT / "config" / "themes"


class _FakeHTTPResponse:
    def __init__(self, payload: dict) -> None:
        self._data = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class _IsolatedProjectKTestCase(unittest.TestCase):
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

        self._env_patch = mock.patch.dict(
            os.environ,
            {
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
            },
            clear=False,
        )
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


class TestConfigAndIsolation(_IsolatedProjectKTestCase):
    def test_repo_configs_reconciled_and_secret_free(self) -> None:
        settings = json.loads(REPO_SETTINGS_PATH.read_text(encoding="utf-8"))
        self.assertEqual(settings["ai"]["api_key"], "")
        self.assertIn("files", settings["file_openers"])
        self.assertIn("rclone_bin", settings["cloud_backend"])
        self.assertIn("gdrive_mount_dir", settings["cloud_backend"])
        self.assertIn("remote_vault_dir", settings["cloud_backend"])
        self.assertIn("openai_base_url", settings["ai"])
        self.assertEqual(settings["network_targets"], [])
        self.assertIn("hud", settings)
        self.assertIn("lol_fastswitch_enabled", settings["hud"])
        self.assertIn("deployed_browser_profiles", settings)
        for comp in settings["compartments"]:
            self.assertIn("is_file", comp)

        state = json.loads(REPO_STATE_PATH.read_text(encoding="utf-8"))
        self.assertIn("pending_confirmations", state)

    def test_zero_arg_engines_respect_env_isolation(self) -> None:
        te = ThemeEngine()
        se = StorageEngine()
        ai = ProjectKAIAgent(te, se)

        self.assertEqual(te.config_path, self.config_path.resolve())
        self.assertEqual(te.export_root, self.export_root.resolve())
        self.assertTrue(te.dry_run)
        self.assertEqual(se.state_path, self.state_path.resolve())
        self.assertEqual(se.vault_dir, self.vault_dir.resolve())
        self.assertEqual(se.gdrive_dir, self.gdrive_dir.resolve())
        self.assertEqual(ai.confirmations_path, self.confirmations_path.resolve())

        te.set_active_theme("stealth-glass")
        te.set_opacity(0.66)
        se.set_or_unlock_master_password("secret-test-pass")
        self.assertTrue((self.export_root / "overlay-os" / "kitty" / "kitty.conf").exists())

    def test_atomic_read_merge_write_preserves_concurrent_keys(self) -> None:
        target = self.tmp_root / "concurrent.json"
        atomic_write_json(target, {"base": True, "counters": {}})

        errors = []

        def worker(idx: int) -> None:
            try:
                def _upd(data: dict) -> None:
                    data[f"k_{idx}"] = idx
                    data.setdefault("counters", {})[str(idx)] = idx * 2

                atomic_update_json(target, _upd, default_factory=dict)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(16)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errors, [])
        final = atomic_read_json(target, dict)
        self.assertTrue(final["base"])
        for i in range(16):
            self.assertEqual(final[f"k_{i}"], i)
            self.assertEqual(final["counters"][str(i)], i * 2)


class TestThemeEngine(_IsolatedProjectKTestCase):
    def test_discover_three_themes_and_empty_dir_fallback(self) -> None:
        te = ThemeEngine()
        ids = {t["id"] for t in te.list_themes()}
        self.assertEqual(
            ids,
            {"monochrome-wireframe", "stealth-glass", "neon-hud", "crimson-ember", "obsidian-slate", "cosmic-telemetry"},
        )

        empty_themes = self.tmp_root / "empty_themes"
        empty_themes.mkdir()
        te_empty = ThemeEngine(
            config_path=self.config_path,
            themes_dir=empty_themes,
            export_root=self.export_root,
            dry_run=True,
        )
        active = te_empty.get_active_theme()
        self.assertEqual(active["id"], "monochrome-wireframe")
        listed = te_empty.list_themes()
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["id"], "monochrome-wireframe")

    def test_opacity_clamping_015_to_100(self) -> None:
        te = ThemeEngine()
        te.set_opacity(0.05)
        self.assertEqual(te.get_opacity(), 0.15)
        te.set_opacity(1.5)
        self.assertEqual(te.get_opacity(), 1.0)
        te.set_opacity(0.22)
        self.assertEqual(te.get_opacity(), 0.22)

    def test_all_7_exports_theme_derived_rgb_and_profile_sync(self) -> None:
        te = ThemeEngine()
        # Inject fake API key transiently in isolated config to assert startpage strips it
        te.update_settings(
            updater=lambda d: d["ai"].__setitem__("api_key", "SUPER_SECRET_KEY_TEST")
        )

        for tid, expected_rgb in [
            ("monochrome-wireframe", "255, 255, 255"),
            ("stealth-glass", "0, 240, 255"),
            ("neon-hud", "255, 0, 127"),
        ]:
            te.set_active_theme(tid)
            css = te.build_gtk_css()
            if tid != "monochrome-wireframe":
                self.assertNotIn("rgba(255, 255, 255,", css)
            self.assertIn(f"rgba({expected_rgb},", css)

        # Verify all 7 export targets on neon-hud
        exported = te.export_system_configs()
        expected_keys = {"kitty", "wofi", "hyprland", "hyprlock", "hud", "zen", "startpage"}
        self.assertEqual(set(exported.keys()), expected_keys)
        for p_str in exported.values():
            self.assertTrue(Path(p_str).exists(), f"Missing exported file: {p_str}")

        kitty_txt = Path(exported["kitty"]).read_text(encoding="utf-8")
        for idx in range(16):
            self.assertIn(f"color{idx}", kitty_txt)
        self.assertIn("allow_remote_control   socket-only", kitty_txt)
        self.assertIn("listen_on              unix:/tmp/project_k_kitty", kitty_txt)

        wofi_txt = Path(exported["wofi"]).read_text(encoding="utf-8")
        for sel in ("window", "#outer-box", "#inner-box", "#scroll", "#input", "#entry", "#entry:selected", "#text", "#text:selected"):
            self.assertIn(sel, wofi_txt)
        self.assertNotIn("rgba(255, 255, 255,", wofi_txt)
        self.assertNotIn("rgba(0, 0, 0, 0.45)", wofi_txt)

        zen_txt = Path(exported["zen"]).read_text(encoding="utf-8")
        for var in (
            "--pk-bg-rgba",
            "--pk-panel-rgba",
            "--pk-fg",
            "--pk-muted",
            "--pk-accent",
            "--pk-accent-secondary",
            "--pk-border",
            "--pk-danger",
            "--pk-radius",
        ):
            self.assertIn(var, zen_txt)

        sp_txt = Path(exported["startpage"]).read_text(encoding="utf-8")
        self.assertIn("window.PROJECT_K_DATA =", sp_txt)
        self.assertNotIn("SUPER_SECRET_KEY_TEST", sp_txt)
        self.assertIn('"has_api_key": true', sp_txt)

        # Profile sync check
        prof_vars = self.browser_profile / "chrome" / "theme-vars.css"
        prof_sp = self.browser_profile / "chrome" / "startpage" / "startpage-data.js"
        self.assertTrue(prof_vars.exists())
        self.assertTrue(prof_sp.exists())
        self.assertEqual(prof_vars.read_text(encoding="utf-8"), zen_txt)
        self.assertEqual(prof_sp.read_text(encoding="utf-8"), sp_txt)

    def test_dry_run_gates_live_reloads(self) -> None:
        with mock.patch.dict(os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": "sig123"}):
            with mock.patch("app.theme_engine.subprocess.run") as m_run, mock.patch(
                "app.theme_engine.shutil.which", return_value="/usr/bin/fake"
            ):
                te_dry = ThemeEngine(dry_run=True)
                te_dry.export_system_configs()
                m_run.assert_not_called()

                te_live = ThemeEngine(dry_run=False)
                te_live.export_system_configs()
                cmds = [call.args[0] for call in m_run.call_args_list]
                self.assertIn(["hyprctl", "reload"], cmds)
                self.assertIn(["pkill", "-USR1", "-x", "kitty"], cmds)

    def test_null_tolerance_in_settings_accessors(self) -> None:
        te = ThemeEngine()
        te.update_settings(
            patch={
                "window_opacity": None,
                "ai": None,
                "compartments": None,
                "hud": None,
                "deployed_browser_profiles": None,
            }
        )
        self.assertEqual(te.get_opacity(), 0.84)
        exported = te.export_system_configs()
        self.assertIn("startpage", exported)
        self.assertTrue(Path(exported["startpage"]).exists())


class TestStorageEngine(_IsolatedProjectKTestCase):
    def test_master_password_lifecycle_and_rotation(self) -> None:
        se = StorageEngine()
        self.assertFalse(se.has_master_password())
        self.assertFalse(se.is_unlocked())

        ok, _ = se.set_master_password("")
        self.assertFalse(ok)

        ok, _ = se.set_master_password("alpha-pass-1")
        self.assertTrue(ok)
        self.assertTrue(se.has_master_password())
        self.assertTrue(se.is_unlocked())

        # Create encrypted file in vault
        secret_file = self.ws_dir / "note.txt"
        secret_file.write_text("top-secret-content", encoding="utf-8")
        se.set_item_mode(secret_file, "synced")

        se.lock()
        self.assertFalse(se.is_unlocked())

        ok, _ = se.unlock("wrong-pass")
        self.assertFalse(ok)
        self.assertFalse(se.is_unlocked())

        ok, _ = se.unlock("alpha-pass-1")
        self.assertTrue(ok)
        self.assertTrue(se.is_unlocked())

        # Rotate password and verify vault file remains readable with new key
        ok, _ = se.set_master_password("beta-pass-2", old_password="alpha-pass-1")
        self.assertTrue(ok)
        se.lock()
        ok, _ = se.unlock("beta-pass-2")
        self.assertTrue(ok)
        _, key = se._normalize_key(secret_file)
        vtarget = se._vault_target(key, ensure_parent=False)
        self.assertEqual(se.decrypt_blob(vtarget.read_bytes()), b"top-secret-content")

    def test_aead_pkenc2_and_fail_closed(self) -> None:
        se = StorageEngine()
        # Fail closed when uninitialized (no static fallback key!)
        with self.assertRaises(VaultLockedError):
            se.encrypt_blob(b"hello")

        se.set_or_unlock_master_password("strong-pass")
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertGreaterEqual(state["master_kdf_iterations"], 200_000)

        enc = se.encrypt_blob(b"confidential-payload")
        self.assertTrue(enc.startswith(b"PKENC2:"))
        self.assertEqual(se.decrypt_blob(enc), b"confidential-payload")

        # Tamper detection via AES-GCM tag
        tampered = enc[:-1] + bytes([enc[-1] ^ 0xFF])
        with self.assertRaises(InvalidTag):
            se.decrypt_blob(tampered)

        # Lock -> must fail closed for both encrypt & decrypt
        se.lock()
        with self.assertRaises(VaultLockedError):
            se.encrypt_blob(b"nope")
        with self.assertRaises(VaultLockedError):
            se.decrypt_blob(enc)

    def test_legacy_pkenc1_migration(self) -> None:
        se = StorageEngine()
        # Craft legacy PKENC1 payload with default legacy key (pre-password state)
        legacy_key = hashlib.sha256(b"PROJECT_K_DEFAULT_KEY").digest()
        nonce = os.urandom(16)
        plain = b"legacy-vault-bytes"
        ct = se._legacy_xor_cipher(plain, nonce, legacy_key)
        pkenc1 = b"PKENC1:" + nonce + ct
        self.assertEqual(se.decrypt_blob(pkenc1), plain)

        # Once Master Password is set and locked, even PKENC1 must fail closed!
        se.set_master_password("vault-pw")
        se.lock()
        with self.assertRaises(VaultLockedError):
            se.decrypt_blob(pkenc1)

    def test_compartments_file_vs_dir_collision_and_reorder(self) -> None:
        se = StorageEngine()
        pinned_file = self.ws_dir / "pinned_readme.md"
        pinned_file.write_text("# Hello\n", encoding="utf-8")

        c1 = se.add_compartment("notes", "Notes File", path=str(pinned_file))
        self.assertTrue(c1["is_file"])
        self.assertTrue(pinned_file.is_file())

        # Collision on id with a different path must NOT overwrite c1
        other_dir = self.ws_dir / "other_notes"
        c2 = se.add_compartment("notes", "Notes Dir", path=str(other_dir), is_file=False)
        self.assertNotEqual(c2["id"], c1["id"])
        self.assertFalse(c2["is_file"])

        # Missing pinned file still preserves is_file=True
        missing_file = self.ws_dir / "ghost_note.txt"
        c3 = se.add_compartment("ghost", "Ghost", path=str(missing_file), is_file=True)
        self.assertFalse(missing_file.exists())
        self.assertTrue(c3["is_file"])
        fetched = [c for c in se.get_compartments() if c["id"] == c3["id"]][0]
        self.assertTrue(fetched["is_file"])
        self.assertFalse(fetched["exists"])

        # Reorder
        se.move_compartment(c3["id"], -1)
        ids = [c["id"] for c in se.get_compartments()]
        self.assertEqual(ids.index(c3["id"]), len(ids) - 2)

    def test_openers_per_file_per_ext_and_shlex_split(self) -> None:
        se = StorageEngine()
        f_md = self.ws_dir / "doc.md"
        f_md.write_text("# Title\n", encoding="utf-8")
        f_special = self.ws_dir / "special.md"
        f_special.write_text("# Special\n", encoding="utf-8")
        f_pdf_stub = self.ws_dir / "manual.pdf.pkcloud"
        f_pdf_stub.write_text(json.dumps({"size": 42}), encoding="utf-8")

        self.assertFalse(se.is_text_file(self.ws_dir / "manual.pdf"))

        se.set_extension_opener(".md", "term:nvim")
        se.set_file_opener(f_special, "code --wait %f")

        self.assertEqual(se.get_opener_for_file(f_md), "term:nvim")
        self.assertEqual(se.get_opener_for_file(f_special), "code --wait %f")

        with mock.patch("app.storage_engine.subprocess.Popen") as m_popen:
            se.launch_with_opener(f_special, "code --wait %f")
            m_popen.assert_called_once()
            args, kwargs = m_popen.call_args
            self.assertEqual(args[0], ["code", "--wait", str(f_special.resolve())])
            self.assertNotIn("shell", kwargs)

            m_popen.reset_mock()
            se.launch_with_opener(f_md, "mpv --no-video")
            args, kwargs = m_popen.call_args
            self.assertEqual(args[0], ["mpv", "--no-video", str(f_md.resolve())])

    def test_hybrid_modes_with_isolated_rclone_alias_and_zero_plaintext_leak(self) -> None:
        se = StorageEngine()
        if not se._rclone_available():
            self.skipTest("rclone binary not installed")

        self.assertEqual(se.list_rclone_remotes(), ["testgdrive"])
        se.set_master_password("cloud-test-pw")

        target = self.ws_dir / "secret_plan.txt"
        target.write_text("project_k_secret_data", encoding="utf-8")

        # 1. LOCAL -> SYNCED
        res_sync = se.set_item_mode(target, "synced")
        self.assertEqual(res_sync["mode"], "synced")
        self.assertTrue(target.exists())
        _, key = se._normalize_key(target)
        remote_vault_obj = self.fake_remote_dir / "Project_K_Vault" / f"{key}.pkvault"
        self.assertTrue(remote_vault_obj.exists())
        self.assertTrue(remote_vault_obj.read_bytes().startswith(b"PKENC2:"))

        # 2. SYNCED -> CLOUD (must remove local plaintext, create .pkcloud stub, ZERO plaintext mirror!)
        res_cloud = se.set_item_mode(target, "cloud")
        self.assertEqual(res_cloud["mode"], "cloud")
        self.assertFalse(target.exists())
        stub = se._stub_path(target)
        self.assertTrue(stub.exists())
        self.assertFalse((self.gdrive_dir / "Project_K" / target.name).exists())
        self.assertFalse((self.fake_remote_dir / "Project_K" / target.name).exists())

        # Remove local vault copy to prove pull fetches from remote alias!
        local_v = se._vault_target(key, ensure_parent=False)
        local_v.unlink()
        self.assertEqual(se.read_file_content(target), "project_k_secret_data")
        # Clean pulled temp local copy to test CLOUD -> LOCAL transition from stub
        if target.exists():
            target.unlink()
        if local_v.exists():
            local_v.unlink()

        # 3. CLOUD -> LOCAL (restores plaintext, deletes stub, local vault & remote vault)
        res_local = se.set_item_mode(target, "local")
        self.assertEqual(res_local["mode"], "local")
        self.assertTrue(target.exists())
        self.assertEqual(target.read_text(encoding="utf-8"), "project_k_secret_data")
        self.assertFalse(stub.exists())
        self.assertFalse(local_v.exists())
        self.assertFalse(remote_vault_obj.exists())

    def test_rename_delete_sync_and_rclone_nonzero_exit(self) -> None:
        se = StorageEngine()
        if not se._rclone_available():
            self.skipTest("rclone binary not installed")
        se.set_master_password("sync-pw")

        f1 = self.ws_dir / "alpha.txt"
        f1.write_text("payload-alpha", encoding="utf-8")
        se.set_item_mode(f1, "cloud")
        _, old_key = se._normalize_key(f1)

        renamed = se.rename_item(f1, "beta.txt")
        _, new_key = se._normalize_key(renamed)
        self.assertFalse(se._stub_path(f1).exists())
        self.assertTrue(se._stub_path(renamed).exists())
        self.assertFalse((self.fake_remote_dir / "Project_K_Vault" / f"{old_key}.pkvault").exists())
        self.assertTrue((self.fake_remote_dir / "Project_K_Vault" / f"{new_key}.pkvault").exists())
        st = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertNotIn(old_key, st["files"])
        self.assertIn(new_key, st["files"])

        # Delete -> trash in isolated dir + purge vault & remote & state
        trash_dest = se.delete_item(renamed)
        self.assertTrue(str(trash_dest).startswith(str(self.trash_dir.resolve())))
        self.assertTrue(trash_dest.exists())
        self.assertFalse(se._stub_path(renamed).exists())
        self.assertFalse((self.fake_remote_dir / "Project_K_Vault" / f"{new_key}.pkvault").exists())
        st_after = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertNotIn(new_key, st_after["files"])

        # Rclone failure during push must NOT unlink local file or commit cloud state
        f2 = self.ws_dir / "fail_test.txt"
        f2.write_text("keep-me-safe", encoding="utf-8")
        with mock.patch.object(
            se, "_run_rclone", side_effect=RuntimeError("rclone copyto failed (rc=1)")
        ):
            with self.assertRaises(RuntimeError):
                se.set_item_mode(f2, "cloud")
        self.assertTrue(f2.exists())
        st_fail = json.loads(self.state_path.read_text(encoding="utf-8"))
        _, f2_key = se._normalize_key(f2)
        self.assertNotIn(f2_key, st_fail["files"])

    def test_sync_all_with_remote_bidirectional(self) -> None:
        se = StorageEngine()
        if not se._rclone_available():
            self.skipTest("rclone binary not installed")
        se.set_master_password("sync-all-pw")

        # Local readable file in gdrive_dir + remote file in fake_remote
        local_gd = self.gdrive_dir / "doc_local.txt"
        local_gd.write_text("local-gd", encoding="utf-8")
        remote_gd = self.fake_remote_dir / "doc_remote.txt"
        remote_gd.write_text("remote-gd", encoding="utf-8")

        ok, msg = se.sync_all_with_remote()
        self.assertTrue(ok, msg)
        self.assertTrue((self.gdrive_dir / "doc_remote.txt").exists())
        self.assertTrue((self.fake_remote_dir / "doc_local.txt").exists())
        self.assertTrue((self.fake_remote_dir / "Project_K_Vault").is_dir())
        st = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertIsNotNone(st["last_sync"])

    def test_is_remote_connected_never_falls_back_to_other_remote(self) -> None:
        alt_conf = self.tmp_root / "alt_rclone.conf"
        alt_conf.write_text(
            f"[other_remote]\ntype = alias\nremote = {self.fake_remote_dir}\n",
            encoding="utf-8",
        )
        se = StorageEngine(rclone_config=alt_conf)
        connected, remote = se.is_remote_connected()
        self.assertFalse(connected)
        self.assertEqual(remote, "testgdrive")

    def test_cloud_and_synced_fail_closed_when_disconnected_or_no_rclone(self) -> None:
        se = StorageEngine()
        se.set_master_password("fail-closed-pw")

        f_local = self.ws_dir / "keep_local.txt"
        f_local.write_text("precious-plaintext", encoding="utf-8")
        _, key = se._normalize_key(f_local)

        # Case A: empty rclone.conf (remote disconnected)
        empty_conf = self.tmp_root / "empty_rclone.conf"
        empty_conf.write_text("", encoding="utf-8")
        se_disc = StorageEngine(rclone_config=empty_conf)
        se_disc.unlock("fail-closed-pw")
        for target_mode in ("cloud", "synced"):
            with self.assertRaises(RuntimeError):
                se_disc.set_item_mode(f_local, target_mode)
            self.assertTrue(f_local.exists())
            self.assertEqual(f_local.read_text(encoding="utf-8"), "precious-plaintext")
            self.assertFalse(se_disc._stub_path(f_local).exists())
            st = json.loads(self.state_path.read_text(encoding="utf-8"))
            self.assertNotIn(key, st["files"])

        # Case B: rclone binary missing
        with mock.patch.object(se, "_rclone_bin", return_value=None):
            for target_mode in ("cloud", "synced"):
                with self.assertRaises(RuntimeError):
                    se.set_item_mode(f_local, target_mode)
                self.assertTrue(f_local.exists())
                self.assertFalse(se._stub_path(f_local).exists())
                st = json.loads(self.state_path.read_text(encoding="utf-8"))
                self.assertNotIn(key, st["files"])

        # Case C: direct _push_to_cloud_vault with remove_local=True & trigger_remote_sync=False
        with self.assertRaises(RuntimeError):
            se._push_to_cloud_vault(f_local, key, remove_local=True, trigger_remote_sync=False)
        self.assertTrue(f_local.exists())

    def test_ensure_local_for_open_pulls_from_stub_when_local_vault_absent(self) -> None:
        se = StorageEngine()
        if not se._rclone_available():
            self.skipTest("rclone binary not installed")
        se.set_master_password("open-stub-pw")

        target = self.ws_dir / "remote_only.txt"
        target.write_text("multi-machine-secret", encoding="utf-8")
        se.set_item_mode(target, "cloud")
        _, key = se._normalize_key(target)
        local_v = se._vault_target(key, ensure_parent=False)
        local_v.unlink()
        self.assertFalse(target.exists())
        self.assertTrue(se._stub_path(target).exists())
        self.assertFalse(local_v.exists())

        pulled = se.ensure_local_for_open(target)
        self.assertEqual(pulled, target.resolve())
        self.assertTrue(pulled.exists())
        self.assertEqual(pulled.read_text(encoding="utf-8"), "multi-machine-secret")

    def test_set_file_opener_relative_path_consistency_and_clear(self) -> None:
        se = StorageEngine()
        rel_file = self.ws_dir / "rel_test.txt"
        rel_file.write_text("hello", encoding="utf-8")

        se.set_extension_opener(".txt", "term:vim")
        se.set_file_opener("workspace/rel_test.txt", "term:nvim")
        self.assertEqual(se.get_opener_for_file("workspace/rel_test.txt"), "term:nvim")
        self.assertEqual(se.get_opener_for_file(rel_file), "term:nvim")

        se.set_file_opener("workspace/rel_test.txt", "")
        self.assertEqual(se.get_opener_for_file("workspace/rel_test.txt"), "term:vim")

    def test_set_item_mode_nonexistent_path_raises_file_not_found(self) -> None:
        se = StorageEngine()
        ghost = self.ws_dir / "does_not_exist.txt"
        _, key = se._normalize_key(ghost)
        for mode in ("local", "cloud", "synced"):
            with self.assertRaises(FileNotFoundError):
                se.set_item_mode(ghost, mode)
            st = json.loads(self.state_path.read_text(encoding="utf-8"))
            self.assertNotIn(key, st["files"])

    def test_directory_pkcloud_restoration_fails_closed_when_disconnected(self) -> None:
        se = StorageEngine()
        if not se._rclone_available():
            self.skipTest("rclone binary not installed")
        se.set_master_password("dir-fail-closed-pw")

        cloud_folder = self.ws_dir / "cloud_folder"
        cloud_folder.mkdir(parents=True, exist_ok=True)
        inner = cloud_folder / "secret_in_dir.txt"
        inner.write_text("dir-secret-payload", encoding="utf-8")

        se.set_item_mode(inner, "cloud")
        _, dir_key = se._normalize_key(cloud_folder)
        _, inner_key = se._normalize_key(inner)
        stub = se._stub_path(inner)
        self.assertTrue(stub.exists())
        self.assertFalse(inner.exists())

        # Remove local vault copy so restoration requires remote
        local_v = se._vault_target(inner_key, ensure_parent=False)
        if local_v.exists():
            local_v.unlink()

        # Disconnect remote and attempt set_item_mode(cloud_folder, "local")
        empty_conf = self.tmp_root / "dir_empty_rclone.conf"
        empty_conf.write_text("", encoding="utf-8")
        se_disc = StorageEngine(rclone_config=empty_conf)
        se_disc.unlock("dir-fail-closed-pw")

        with self.assertRaises(RuntimeError):
            se_disc.set_item_mode(cloud_folder, "local")
        self.assertTrue(stub.exists())
        self.assertFalse(inner.exists())
        st_after_fail = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertNotEqual(st_after_fail["files"].get(dir_key, {}).get("mode"), "local")

        # Reconnect -> directory restoration succeeds cleanly
        se_conn = StorageEngine()
        se_conn.unlock("dir-fail-closed-pw")
        res = se_conn.set_item_mode(cloud_folder, "local")
        self.assertEqual(res["mode"], "local")
        self.assertTrue(inner.exists())
        self.assertEqual(inner.read_text(encoding="utf-8"), "dir-secret-payload")
        self.assertFalse(stub.exists())
        st_ok = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(st_ok["files"].get(dir_key, {}).get("mode"), "local")

    def test_set_item_mode_literal_pkcloud_path_normalized(self) -> None:
        se = StorageEngine()
        if not se._rclone_available():
            self.skipTest("rclone binary not installed")
        se.set_master_password("stub-norm-pw")

        target = self.ws_dir / "multi_machine.txt"
        target.write_text("multi-machine-data", encoding="utf-8")
        se.set_item_mode(target, "cloud")
        _, logical_key = se._normalize_key(target)
        stub = se._stub_path(target)
        self.assertTrue(stub.exists())

        local_v = se._vault_target(logical_key, ensure_parent=False)
        if local_v.exists():
            local_v.unlink()

        # Disconnected: passing stub path raises RuntimeError and never creates *.pkcloud key
        empty_conf = self.tmp_root / "stub_empty_rclone.conf"
        empty_conf.write_text("", encoding="utf-8")
        se_disc = StorageEngine(rclone_config=empty_conf)
        se_disc.unlock("stub-norm-pw")
        with self.assertRaises(RuntimeError):
            se_disc.set_item_mode(stub, "local")
        self.assertTrue(stub.exists())
        st_disc = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertFalse(any(k.endswith(".pkcloud") for k in st_disc["files"]))
        self.assertEqual(st_disc["files"][logical_key]["mode"], "cloud")

        # Connected: passing stub path restores logical item cleanly
        res = se.set_item_mode(stub, "local")
        self.assertEqual(res["rel_path"], logical_key)
        self.assertEqual(res["mode"], "local")
        self.assertTrue(target.exists())
        self.assertEqual(target.read_text(encoding="utf-8"), "multi-machine-data")
        self.assertFalse(stub.exists())
        st_conn = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertFalse(any(k.endswith(".pkcloud") for k in st_conn["files"]))
        self.assertEqual(st_conn["files"][logical_key]["mode"], "local")

    def test_whitespace_opener_clears_file_and_extension_opener(self) -> None:
        se = StorageEngine()
        ws_file = self.ws_dir / "ws_clear.txt"
        ws_file.write_text("hello", encoding="utf-8")

        se.set_extension_opener(".txt", "term:vim")
        se.set_file_opener(ws_file, "term:nvim")
        self.assertEqual(se.get_opener_for_file(ws_file), "term:nvim")

        se.set_file_opener(ws_file, "   ")
        self.assertEqual(se.get_opener_for_file(ws_file), "term:vim")

        se.set_extension_opener(".txt", "  \t ")
        self.assertEqual(se.get_opener_for_file(ws_file), "builtin")

    def test_compartment_operations_tolerate_null_compartments(self) -> None:
        atomic_update_json(
            self.config_path,
            lambda d: d.__setitem__("compartments", None),
            default_factory=dict,
        )
        se = StorageEngine()
        self.assertEqual(se.get_compartments(), [])
        se.remove_compartment("missing")
        se.move_compartment("missing", -1)
        self.assertIsNone(se.update_compartment("missing", new_name="updated"))

        added = se.add_compartment("new_pin", "New Pin", path=str(self.ws_dir / "new_pin_dir"))
        self.assertEqual(added["id"], "new_pin")
        self.assertEqual(len(se.get_compartments()), 1)


class TestProjectKAIAgent(_IsolatedProjectKTestCase):
    def test_provider_switching_and_mocked_http_providers(self) -> None:
        te = ThemeEngine()
        se = StorageEngine()
        ai = ProjectKAIAgent(te, se)

        # OpenAI without key on api.openai.com -> offline fallback without HTTP
        ai.set_provider("openai", model="gpt-4o-mini", api_key="")
        with mock.patch("urllib.request.urlopen") as m_open:
            res = ai.process_prompt("Bonjour")
            m_open.assert_not_called()
            self.assertIn("OPENAI_API_KEY", res["reply"])

        # OpenAI with key -> mocked HTTP POST to /chat/completions
        ai.set_provider("openai", model="gpt-4o-mini", api_key="sk-test-123")
        with mock.patch(
            "urllib.request.urlopen",
            return_value=_FakeHTTPResponse(
                {"choices": [{"message": {"content": "Réponse OpenAI OK"}}]}
            ),
        ) as m_open:
            res = ai.process_prompt("Explique le statut")
            req = m_open.call_args.args[0]
            self.assertTrue(req.full_url.endswith("/chat/completions"))
            self.assertEqual(req.get_header("Authorization"), "Bearer sk-test-123")
            self.assertEqual(res["reply"], "Réponse OpenAI OK")

        # Gemini mocked (Interactions API v1)
        ai.set_provider("gemini", api_key="gem-key-1")
        with mock.patch(
            "urllib.request.urlopen",
            return_value=_FakeHTTPResponse(
                {
                    "id": "int_1",
                    "status": "completed",
                    "steps": [{"type": "model_output", "content": [{"type": "text", "text": "Réponse Gemini OK"}]}],
                }
            ),
        ) as m_gem:
            res = ai.process_prompt("Bonjour Gemini")
            g_req = m_gem.call_args.args[0]
            self.assertTrue(g_req.full_url.endswith("/v1/interactions"))
            self.assertEqual(g_req.get_header("X-goog-api-key"), "gem-key-1")
            self.assertEqual(g_req.get_header("Api-revision"), "2026-05-20")
            g_body = json.loads(g_req.data.decode("utf-8"))
            self.assertEqual(g_body["model"], "gemini-helium")
            self.assertEqual(res["reply"], "Réponse Gemini OK")

        # Ollama mocked
        ai.set_provider("ollama", model="llama3.2", ollama_url="http://127.0.0.1:11434")
        with mock.patch(
            "urllib.request.urlopen",
            return_value=_FakeHTTPResponse({"response": "Réponse Ollama OK"}),
        ):
            res = ai.process_prompt("Bonjour Ollama")
            self.assertEqual(res["reply"], "Réponse Ollama OK")

    def test_file_tools_nested_search_and_os_tools(self) -> None:
        te = ThemeEngine()
        se = StorageEngine()
        se.set_master_password("agent-pw")
        ai = ProjectKAIAgent(te, se)

        nested_dir = self.ws_dir / "deep" / "sub"
        nested_dir.mkdir(parents=True, exist_ok=True)
        nested_file = nested_dir / "nested_roadmap.md"
        nested_file.write_text("# Nested Roadmap\n", encoding="utf-8")

        search_res = ai.execute_tool("search_files", {"query": "nested_roadmap"})
        self.assertTrue(search_res["ok"])
        self.assertEqual(len(search_res["items"]), 1)

        # Toggle via natural language on nested file
        mode_res = ai.process_prompt("mets nested_roadmap.md en synced")
        self.assertIn("SYNCHRONISÉ", mode_res["reply"])

        # OS tools
        theme_res = ai.process_prompt("passe en thème stealth-glass")
        self.assertEqual(te.get_active_theme()["id"], "stealth-glass")
        self.assertTrue(theme_res["needs_ui_refresh"])

        op_res = ai.process_prompt("transparence 20%")
        self.assertEqual(te.get_opacity(), 0.2)
        self.assertTrue(op_res["needs_ui_refresh"])

        cfg_res = ai.execute_tool(
            "set_config", {"key": "hud.lol_fastswitch_enabled", "value": True}
        )
        self.assertTrue(cfg_res["ok"])
        self.assertTrue(te.load_settings()["hud"]["lol_fastswitch_enabled"])

    def test_network_targets_and_ssh_restriction(self) -> None:
        te = ThemeEngine()
        se = StorageEngine()
        ai = ProjectKAIAgent(te, se)

        ai.add_network_target(
            target_id="homelab",
            name="Homelab",
            host="192.168.1.50",
            user="admin",
            port=2222,
        )

        # Unconfigured target rejected immediately
        blocked = ai.process_prompt("ssh unknown.host uname -a")
        self.assertTrue(blocked.get("action_blocked"))
        self.assertEqual(blocked.get("reason"), "unconfigured_target")
        self.assertEqual(ai.pending_confirmations, [])

        unconf_ping = ai.check_target_connectivity("unknown.host")
        self.assertFalse(unconf_ping["ok"])
        self.assertEqual(unconf_ping["error"], "unconfigured_target")

        # Configured connectivity check (mocked socket)
        fake_sock = mock.MagicMock()
        with mock.patch("socket.create_connection", return_value=fake_sock) as m_conn:
            ping_res = ai.check_target_connectivity("homelab")
            self.assertTrue(ping_res["ok"])
            m_conn.assert_called_once_with(("192.168.1.50", 2222), timeout=2.0)

        # Configured SSH exec -> queued behind confirmation, runs with shell=False after confirm
        queued = ai.process_prompt("ssh homelab uptime")
        req_id = queued["pending_confirmation"]["id"]
        with mock.patch(
            "app.ai_agent.subprocess.run",
            return_value=subprocess.CompletedProcess(
                args=["ssh"], returncode=0, stdout="up 3 days", stderr=""
            ),
        ) as m_sub:
            exec_res = ai.process_prompt(f"confirm {req_id}")
            self.assertTrue(exec_res["ok"])
            self.assertIn("up 3 days", exec_res["reply"])
            args, kwargs = m_sub.call_args
            self.assertIsInstance(args[0], list)
            self.assertEqual(args[0][0], "ssh")
            self.assertIn("admin@192.168.1.50", args[0])
            self.assertIn("uptime", args[0])
            self.assertFalse(kwargs.get("shell", True))

        # SSH quoting preservation + "--" delimiter before destination
        queued_q = ai.process_prompt('ssh homelab echo "a  b"')
        self.assertEqual(queued_q["pending_confirmation"]["payload"]["command"], 'echo "a  b"')
        req_q = queued_q["pending_confirmation"]["id"]
        with mock.patch(
            "app.ai_agent.subprocess.run",
            return_value=subprocess.CompletedProcess(
                args=["ssh"], returncode=0, stdout="a  b", stderr=""
            ),
        ) as m_sub_q:
            exec_q = ai.process_prompt(f"confirm {req_q}")
            self.assertTrue(exec_q["ok"])
            argv_q = m_sub_q.call_args.args[0]
            dash_idx = argv_q.index("--")
            self.assertEqual(argv_q[dash_idx + 1], "admin@192.168.1.50")
            self.assertEqual(argv_q[dash_idx + 2], 'echo "a  b"')

        # set_storage_mode returns structured storage_error when remote disconnected
        empty_conf = self.tmp_root / "agent_empty_rclone.conf"
        empty_conf.write_text("", encoding="utf-8")
        se_disc = StorageEngine(rclone_config=empty_conf)
        se_disc.set_master_password("agent-disc-pw")
        ai_disc = ProjectKAIAgent(te, se_disc)
        f_disc = self.ws_dir / "disc_file.txt"
        f_disc.write_text("keep-safe", encoding="utf-8")
        err_res = ai_disc.execute_tool("set_storage_mode", {"path": str(f_disc), "mode": "cloud"})
        self.assertFalse(err_res["ok"])
        self.assertEqual(err_res["error"], "storage_error")
        self.assertTrue(f_disc.exists())

    def test_persistent_id_scoped_confirmations_and_unbypassable_blocking(self) -> None:
        te = ThemeEngine()
        se = StorageEngine()
        # Deliberately set require_confirmation_for_critical=False to verify unbypassable blocking
        te.update_settings(
            updater=lambda d: d["ai"].__setitem__("require_confirmation_for_critical", False)
        )
        ai1 = ProjectKAIAgent(te, se)

        target_file = self.ws_dir / "important.txt"
        target_file.write_text("keep-me", encoding="utf-8")

        q1 = ai1.process_prompt("exec echo hello_one")
        q2 = ai1.process_prompt("delete important.txt")
        q3 = ai1.process_prompt("efibootmgr --bootnext 0001")

        id1 = q1["pending_confirmation"]["id"]
        id2 = q2["pending_confirmation"]["id"]
        id3 = q3["pending_confirmation"]["id"]

        # Reload fresh instance from disk (cross-process persistence)
        ai2 = ProjectKAIAgent(ThemeEngine(), StorageEngine())
        self.assertEqual(len(ai2.pending_confirmations), 3)

        # Bare confirmation words & wrong IDs MUST NOT execute anything
        with mock.patch("app.ai_agent.subprocess.run") as m_sub:
            for bad in ("ok", "oui", "yes", "confirm", "confirmer", "confirm act-00000000"):
                r = ai2.process_prompt(bad)
                m_sub.assert_not_called()
                self.assertTrue(target_file.exists())
                self.assertEqual(len(ai2.pending_confirmations), 3, f"Failed on {bad}: {r}")

        # Cancel id1 and id3 without execution
        c1 = ai2.process_prompt(f"cancel {id1}")
        self.assertTrue(c1["ok"])
        c3 = ai2.process_prompt(f"annuler {id3}")
        self.assertTrue(c3["ok"])
        self.assertEqual([p["id"] for p in ai2.pending_confirmations], [id2])

        # Confirm id2 -> deletes target_file to isolated trash
        res2 = ai2.process_prompt(f"confirm {id2}")
        self.assertTrue(res2["ok"])
        self.assertFalse(target_file.exists())
        self.assertEqual(ai2.pending_confirmations, [])

    def test_agent_null_tolerance_for_ai_hud_network_targets_and_compartments(self) -> None:
        te = ThemeEngine()
        te.update_settings(
            patch={
                "ai": None,
                "hud": None,
                "network_targets": None,
                "compartments": None,
            }
        )
        se = StorageEngine()
        ai = ProjectKAIAgent(te, se)

        prompt_res = ai.process_prompt("bonjour")
        self.assertIn("reply", prompt_res)

        status_res = ai.execute_tool("get_status")
        self.assertTrue(status_res["ok"])
        self.assertEqual(status_res["hud"], {})
        self.assertEqual(status_res["network_targets"], [])

        self.assertFalse(ai.remove_network_target("n1"))
        added_target = ai.add_network_target("n1", "Node 1", "10.0.0.1")
        self.assertEqual(added_target["id"], "n1")
        self.assertEqual(len(ai.get_network_targets()), 1)

        cfg = ai.set_provider("openai", model="gpt-4o-mini")
        self.assertEqual(cfg["provider"], "openai")
        self.assertEqual(ai.get_ai_config()["model"], "gpt-4o-mini")


if __name__ == "__main__":
    unittest.main()
