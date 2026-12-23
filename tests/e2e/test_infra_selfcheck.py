#!/usr/bin/env python3
"""Self-verification tests for the Project_K E2E isolation harness, validators, and mock servers."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import urllib.request
import zipfile

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests.e2e.isolation import (  # noqa: E402
    REAL_HOME,
    REAL_RCLONE_BIN,
    HeadlessGtkHelper,
    HostPollutionGuard,
    IsolatedProjectKEnv,
    IsolatedProjectKTestCase,
    LocalAIMockServer,
    StaticValidators,
)
from tests.e2e.registry import FEATURE_CATALOG, e2e_test  # noqa: E402


class TestInfraSelfCheck(IsolatedProjectKTestCase):
    """Validates isolation guarantees, host pollution guard, rclone alias, mock AI, GTK, and validators."""

    def test_isolated_env_overrides_and_sensitive_vars_cleared(self) -> None:
        self.assertNotEqual(Path(os.environ["HOME"]).resolve(), REAL_HOME)
        self.assertEqual(Path(os.environ["HOME"]).resolve(), self.env.home.resolve())
        self.assertEqual(os.environ["PROJECT_K_CONFIG_PATH"], str(self.env.config_path))
        self.assertEqual(os.environ["PROJECT_K_STATE_PATH"], str(self.env.state_path))
        self.assertEqual(os.environ["PROJECT_K_THEMES_DIR"], str(self.env.themes_dir))
        self.assertEqual(os.environ["PROJECT_K_EXPORT_ROOT"], str(self.env.export_root))
        self.assertEqual(os.environ["PROJECT_K_VAULT_DIR"], str(self.env.vault_dir))
        self.assertEqual(os.environ["PROJECT_K_GDRIVE_DIR"], str(self.env.gdrive_dir))
        self.assertEqual(
            os.environ["PROJECT_K_COMPARTMENTS_ROOT"], str(self.env.compartments_root)
        )
        self.assertEqual(os.environ["RCLONE_CONFIG"], str(self.env.rclone_conf))
        self.assertEqual(os.environ["PROJECT_K_SKIP_FUSERMOUNT"], "1")
        self.assertEqual(os.environ["PROJECT_K_DRY_RUN"], "1")
        for var in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY", "HYPRLAND_INSTANCE_SIGNATURE"):
            self.assertNotIn(var, os.environ)

    def test_host_pollution_guard_detects_simulated_canary_mutation(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pk_canary_") as td:
            canary_dir = Path(td)
            canary_file = canary_dir / "sentinel.txt"
            canary_file.write_text("clean", encoding="utf-8")
            snap = HostPollutionGuard.snapshot(extra_paths={"canary": canary_dir})
            HostPollutionGuard.assert_no_host_pollution(
                snap, context="clean", extra_paths={"canary": canary_dir}
            )
            canary_file.write_text("polluted!", encoding="utf-8")
            with self.assertRaises(AssertionError):
                HostPollutionGuard.assert_no_host_pollution(
                    snap, context="mutated", extra_paths={"canary": canary_dir}
                )

    def test_rclone_alias_isolation(self) -> None:
        self.assertIsNotNone(REAL_RCLONE_BIN, "rclone binary must be present on host")
        iso_rclone = self.env.home / ".local" / "bin" / "rclone"
        self.assertTrue(iso_rclone.exists())
        proc = subprocess.run(
            [str(iso_rclone), "listremotes"],
            env=self.env.subprocess_env(),
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip().splitlines(), ["gdrive:"])

        sample = self.env.root / "sample.txt"
        sample.write_text("isolated-rclone-test", encoding="utf-8")
        up = subprocess.run(
            [str(iso_rclone), "copyto", str(sample), "gdrive:probe/sample.txt"],
            env=self.env.subprocess_env(),
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(up.returncode, 0, up.stderr)
        self.assertTrue((self.env.rclone_remote_dir / "probe" / "sample.txt").exists())

    def test_local_ai_mock_server_all_providers(self) -> None:
        with LocalAIMockServer(reply="PONG_E2E") as srv:
            # Ollama /api/chat
            req = urllib.request.Request(
                f"{srv.base_url}/api/chat",
                data=json.dumps({"model": "llama3.2", "messages": []}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                body = json.loads(resp.read().decode())
            self.assertEqual(body["message"]["content"], "PONG_E2E")

            # OpenAI /v1/chat/completions
            req2 = urllib.request.Request(
                f"{srv.openai_base_url}/chat/completions",
                data=json.dumps({"model": "gpt-4o-mini", "messages": []}).encode(),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": "Bearer sk-e2e",
                },
                method="POST",
            )
            with urllib.request.urlopen(req2, timeout=5) as resp2:
                body2 = json.loads(resp2.read().decode())
            self.assertEqual(body2["choices"][0]["message"]["content"], "PONG_E2E")

            # Gemini Interactions API /v1/interactions
            req3 = urllib.request.Request(
                f"{srv.base_url}/v1/interactions",
                data=json.dumps({"model": "gemini-helium", "input": "ping"}).encode(),
                headers={"Content-Type": "application/json", "x-goog-api-key": "fake"},
                method="POST",
            )
            with urllib.request.urlopen(req3, timeout=5) as resp3:
                body3 = json.loads(resp3.read().decode())
            self.assertEqual(
                body3["steps"][0]["content"][0]["text"], "PONG_E2E"
            )
            self.assertEqual(len(srv.recorded_requests), 3)

    def test_headless_gtk_cairo_and_static_validators(self) -> None:
        self.assertEqual(
            HeadlessGtkHelper.validate_gtk_css("window { background-color: rgba(0,0,0,0.8); }"),
            [],
        )
        self.assertNotEqual(
            HeadlessGtkHelper.validate_gtk_css("window { color: ;;; }"),
            [],
        )

        surf = HeadlessGtkHelper.render_to_cairo_surface(
            lambda cr: (cr.set_source_rgba(0, 1, 1, 0.5), cr.paint()), 32, 24
        )
        self.assertEqual(surf.get_width(), 32)
        self.assertEqual(surf.get_height(), 24)

        _, css_errs = StaticValidators.parse_css(":root { --pk-accent: #00f0ff; }")
        self.assertEqual(css_errs, [])
        _, html_errs = StaticValidators.parse_html("<!DOCTYPE html><html><head><title>x</title></head><body></body></html>")
        self.assertEqual(html_errs, [])
        js_ok, js_err = StaticValidators.validate_js_syntax("const x = 1 + 2;")
        self.assertTrue(js_ok, js_err)

    def test_synthetic_profiles_and_ublock_xpi_seed(self) -> None:
        zen_prof = self.env.create_synthetic_zen_profile("flatpak")
        ff_prof = self.env.create_synthetic_firefox_profile("snap")
        xpi = self.env.seed_ublock_xpi()
        self.assertTrue((zen_prof.parent / "profiles.ini").exists())
        self.assertTrue((ff_prof.parent / "profiles.ini").exists())
        with zipfile.ZipFile(xpi, "r") as zf:
            self.assertIsNone(zf.testzip())
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            self.assertEqual(manifest["browser_specific_settings"]["gecko"]["id"], "uBlock0@raymondhill.net")

    def test_feature_catalog_has_all_31_features(self) -> None:
        self.assertEqual(len(FEATURE_CATALOG), 31)
        @e2e_test(tier=1, features=["F-R1-08"])
        def _dummy() -> None:
            return None
        self.assertEqual(_dummy._e2e_tier, 1)  # type: ignore[attr-defined]


if __name__ == "__main__":
    unittest.main()
