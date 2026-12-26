#!/usr/bin/env python3
"""Tests d'intégration isolés pour l'installateur multi-machines `install.sh` (R4)."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
INSTALL_SH = REPO_ROOT / "install.sh"


class TestInstallSh(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="pk_install_test_")
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.prefix = self.home / ".local"
        self.home.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _run_install(self, *args: str, dry_run_env: str = "0") -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        for k in list(env.keys()):
            if k.startswith("PROJECT_K_"):
                env.pop(k, None)
        env["HOME"] = str(self.home)
        env["PROJECT_K_DRY_RUN"] = dry_run_env
        return subprocess.run(
            ["bash", str(INSTALL_SH), *args],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def test_bash_syntax_and_help(self) -> None:
        chk = subprocess.run(["bash", "-n", str(INSTALL_SH)], capture_output=True, text=True)
        self.assertEqual(chk.returncode, 0, chk.stderr)
        hlp = self._run_install("--help")
        self.assertEqual(hlp.returncode, 0, hlp.stderr)
        self.assertIn("--full", hlp.stdout)
        self.assertIn("--module", hlp.stdout)

    def test_check_and_dry_run_do_not_mutate_target_home(self) -> None:
        p_chk = self._run_install("--home", str(self.home), "--check")
        self.assertEqual(p_chk.returncode, 0, p_chk.stderr + p_chk.stdout)
        self.assertFalse((self.home / ".config" / "project_k").exists())

        p_dry = self._run_install("--home", str(self.home), "--dry-run")
        self.assertEqual(p_dry.returncode, 0, p_dry.stderr + p_dry.stdout)
        self.assertFalse((self.home / ".config" / "project_k").exists())

    def test_full_install_in_isolated_home_and_idempotency(self) -> None:
        r1 = self._run_install("--full", "--home", str(self.home), "--prefix", str(self.prefix))
        self.assertEqual(r1.returncode, 0, r1.stderr + r1.stdout)

        cfg_file = self.home / ".config" / "project_k" / "settings.json"
        desktop_file = self.home / ".local" / "share" / "applications" / "project-k.desktop"
        hub_desktop = self.home / ".local" / "share" / "applications" / "project-k-hub.desktop"
        vault_desktop = self.home / ".local" / "share" / "applications" / "project-k-vault.desktop"
        agent_desktop = self.home / ".local" / "share" / "applications" / "project-k-agent.desktop"
        bin_link = self.prefix / "bin" / "pkctl"
        hypr_conf = self.home / ".config" / "hypr" / "hyprland.conf"
        kitty_conf = self.home / ".config" / "kitty" / "kitty.conf"
        wofi_css = self.home / ".config" / "wofi" / "style.css"
        notify_bin = self.home / ".config" / "project_k" / "overlay-os" / "notify" / "pk-notify.py"
        switch_bin = self.home / ".config" / "project_k" / "overlay-os" / "switcher" / "pk-switch.py"
        nm_manifest = self.home / ".mozilla" / "native-messaging-hosts" / "project_k_vault.json"

        for p in (cfg_file, desktop_file, hub_desktop, vault_desktop, agent_desktop, bin_link, hypr_conf, kitty_conf, wofi_css, notify_bin, switch_bin, nm_manifest):
            self.assertTrue(p.exists(), f"Missing deployed artifact {p}")

        cfg1 = json.loads(cfg_file.read_text(encoding="utf-8"))
        self.assertEqual(len(cfg1.get("deployed_browser_profiles", [])), 1)
        prof_dir = Path(cfg1["deployed_browser_profiles"][0])
        self.assertTrue((prof_dir / "extensions" / "pk-vault@project-k.local.xpi").is_file())
        pol = json.loads((prof_dir / "distribution" / "policies.json").read_text(encoding="utf-8"))["policies"]
        self.assertIn("pk-vault@project-k.local", pol["ExtensionSettings"])
        xpi_bytes_1 = (prof_dir / "extensions" / "pk-vault@project-k.local.xpi").read_bytes()

        desktop_txt = desktop_file.read_text(encoding="utf-8")
        self.assertIn("MimeType=inode/directory;", desktop_txt)
        self.assertIn("app %U", desktop_txt)

        fm_service = self.home / ".local" / "share" / "dbus-1" / "services" / "org.freedesktop.FileManager1.service"
        self.assertTrue(fm_service.is_file(), f"Missing FileManager1 D-Bus service: {fm_service}")
        self.assertIn("pk-filemanager-dbus.py", fm_service.read_text(encoding="utf-8"))

        mimeapps = self.home / ".config" / "mimeapps.list"
        self.assertTrue(mimeapps.is_file(), f"Missing mimeapps.list: {mimeapps}")
        self.assertIn("inode/directory=project-k.desktop", mimeapps.read_text(encoding="utf-8"))

        # Second run must be strictly idempotent (including deterministic XPI bytes)
        r2 = self._run_install("--full", "--home", str(self.home), "--prefix", str(self.prefix))
        self.assertEqual(r2.returncode, 0, r2.stderr + r2.stdout)
        cfg2 = json.loads(cfg_file.read_text(encoding="utf-8"))
        self.assertEqual(cfg1["deployed_browser_profiles"], cfg2["deployed_browser_profiles"])
        xpi_bytes_2 = (prof_dir / "extensions" / "pk-vault@project-k.local.xpi").read_bytes()
        self.assertEqual(xpi_bytes_1, xpi_bytes_2)


if __name__ == "__main__":
    unittest.main()
