#!/usr/bin/env python3
"""Tier 1 (Feature Coverage) E2E tests for R1 (F-R1-01..09) and R2 (F-R2-01..06) — 75 tests."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest
import zipfile

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.theme_engine import ThemeEngine  # noqa: E402
from tests.e2e.helpers import (  # noqa: E402
    collect_dom_text,
    extract_css_vars,
    extract_var_refs,
    parse_hypr_blocks,
    parse_kitty_conf,
    run_startpage_in_node,
)
from tests.e2e.isolation import (  # noqa: E402
    HeadlessGtkHelper,
    IsolatedProjectKTestCase,
    StaticValidators,
)
from tests.e2e.registry import e2e_test  # noqa: E402


class TestTier1R1(IsolatedProjectKTestCase):
    """Tier 1 tests for R1: F-R1-01 .. F-R1-09 (45 tests)."""

    # --- F-R1-01: Hyprland zero-bar config ---
    @e2e_test(tier=1, features=["F-R1-01"])
    def test_t1_f_r1_01_01_zero_bar_compliance(self) -> None:
        conf = (REPO_ROOT / "overlay-os" / "hyprland.conf").read_text(encoding="utf-8")
        parsed = parse_hypr_blocks(conf)
        joined = "\n".join(parsed["execs"] + [b["raw"] for b in parsed["binds"]]).lower()
        for banned in ("waybar", "eww", "polybar", "ags", "hyprpanel", "yambar"):
            self.assertNotIn(banned, joined, f"Permanent bar {banned!r} found in hyprland.conf")

    @e2e_test(tier=1, features=["F-R1-01"])
    def test_t1_f_r1_01_02_hyprland_045_decoration_shadow_syntax(self) -> None:
        conf = (REPO_ROOT / "overlay-os" / "hyprland.conf").read_text(encoding="utf-8")
        parsed = parse_hypr_blocks(conf)
        self.assertIn("decoration.shadow", parsed["blocks"])
        keys = {k for _, k, _ in parsed["assignments"]}
        for deprecated in ("drop_shadow", "shadow_range", "shadow_render_power"):
            self.assertNotIn(deprecated, keys)

    @e2e_test(tier=1, features=["F-R1-01"])
    def test_t1_f_r1_01_03_path_portability(self) -> None:
        conf = (REPO_ROOT / "overlay-os" / "hyprland.conf").read_text(encoding="utf-8")
        parsed = parse_hypr_blocks(conf)
        active = "\n".join(parsed["active_lines"])
        self.assertNotIn("/home/faceless", active)
        self.assertNotIn("Home/PProjets", active)
        self.assertTrue(
            any("hyprland-colors.conf" in s for s in parsed["sources"]),
            f"Expected portable source for hyprland-colors.conf in {parsed['sources']}",
        )

    @e2e_test(tier=1, features=["F-R1-01"])
    def test_t1_f_r1_01_04_complete_bindings_and_core_sections(self) -> None:
        conf = (REPO_ROOT / "overlay-os" / "hyprland.conf").read_text(encoding="utf-8")
        parsed = parse_hypr_blocks(conf)
        self.assertIn("input", parsed["blocks"])
        self.assertIn("misc", parsed["blocks"])
        misc_map = {k: v for sc, k, v in parsed["assignments"] if sc == "misc"}
        self.assertEqual(misc_map.get("disable_hyprland_logo"), "true")
        self.assertEqual(misc_map.get("disable_splash_rendering"), "true")
        self.assertGreater(len(parsed["execs"]), 0)
        assignment_keys = [k for _, k, _ in parsed["assignments"]]
        self.assertTrue(
            any(k in ("windowrulev2", "layerrule") for k in assignment_keys),
            "Expected windowrulev2 or layerrule directives",
        )
        bindm_raw = "\n".join(b["raw"] for b in parsed["bindms"])
        self.assertIn("mouse:272", bindm_raw)
        self.assertIn("mouse:273", bindm_raw)
        binds_raw = "\n".join(b["raw"] for b in parsed["binds"])
        for ws in range(1, 6):
            self.assertRegex(binds_raw, rf"workspace,\s*{ws}\b")
            self.assertRegex(binds_raw, rf"movetoworkspace,\s*{ws}\b")

    @e2e_test(tier=1, features=["F-R1-01"])
    def test_t1_f_r1_01_05_hud_lockscreen_and_smart_browser_binds(self) -> None:
        conf = (REPO_ROOT / "overlay-os" / "hyprland.conf").read_text(encoding="utf-8")
        parsed = parse_hypr_blocks(conf)
        binds_raw = "\n".join(b["raw"] for b in parsed["binds"])
        self.assertIn("pk-hud.py", binds_raw)
        self.assertTrue(
            "lock.sh" in binds_raw or "hyprlock" in binds_raw,
            "Expected lockscreen bind targeting lock.sh or hyprlock",
        )
        self.assertIn("app.zen_browser.zen", binds_raw)
        self.assertIn("firefox", binds_raw)

    # --- F-R1-02: Hyprland dynamic theme colors ---
    @e2e_test(tier=1, features=["F-R1-02"])
    def test_t1_f_r1_02_01_default_monochrome_generation(self) -> None:
        te = ThemeEngine(
            config_path=self.env.config_path,
            themes_dir=self.env.themes_dir,
            export_root=self.env.export_root,
            dry_run=True,
        )
        te.export_system_configs()
        hypr_colors = self.env.export_root / "overlay-os" / "hyprland-colors.conf"
        self.assertTrue(hypr_colors.exists())
        text = hypr_colors.read_text(encoding="utf-8")
        parsed = parse_hypr_blocks(text)
        self.assertEqual(parsed["final_depth"], 0)
        self.assertIn("general", parsed["blocks"])
        self.assertIn("rgba(ffffffff)", text)
        self.assertIn("rgba(71717a66)", text)

    @e2e_test(tier=1, features=["F-R1-02"])
    def test_t1_f_r1_02_02_switch_to_stealth_glass(self) -> None:
        te = ThemeEngine(
            config_path=self.env.config_path,
            themes_dir=self.env.themes_dir,
            export_root=self.env.export_root,
            dry_run=True,
        )
        te.set_active_theme("stealth-glass")
        text = (self.env.export_root / "overlay-os" / "hyprland-colors.conf").read_text(
            encoding="utf-8"
        )
        self.assertIn("rgba(00f0ffee)", text)
        self.assertIn("rgba(38bdf844)", text)
        self.assertNotIn("rgba(ffffffff)", text)

    @e2e_test(tier=1, features=["F-R1-02"])
    def test_t1_f_r1_02_03_neon_hud_multistop_gradient_via_pkctl(self) -> None:
        proc = self.env.run_pkctl("--json", "theme", "set", "neon-hud")
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        data = json.loads(proc.stdout)
        self.assertEqual(data.get("theme", {}).get("id", data.get("active_theme")), "neon-hud")
        text = (self.env.export_root / "overlay-os" / "hyprland-colors.conf").read_text(
            encoding="utf-8"
        )
        self.assertIn("rgba(00f0ffff) rgba(ff007fff) 45deg", text)

    @e2e_test(tier=1, features=["F-R1-02"])
    def test_t1_f_r1_02_04_valid_hyprland_color_syntax_all_themes(self) -> None:
        te = ThemeEngine(
            config_path=self.env.config_path,
            themes_dir=self.env.themes_dir,
            export_root=self.env.export_root,
            dry_run=True,
        )
        for tid in ("monochrome-wireframe", "stealth-glass", "neon-hud"):
            te.set_active_theme(tid)
            text = (self.env.export_root / "overlay-os" / "hyprland-colors.conf").read_text(
                encoding="utf-8"
            )
            parsed = parse_hypr_blocks(text)
            col_vals = [v for _, k, v in parsed["assignments"] if k.startswith("col.")]
            self.assertGreaterEqual(len(col_vals), 2)
            for val in col_vals:
                self.assertNotIn("#", val)
                self.assertRegex(val, r"^(rgba\([0-9a-fA-F]{8}\)|rgb\([0-9a-fA-F]{6}\))")

    @e2e_test(tier=1, features=["F-R1-02"])
    def test_t1_f_r1_02_05_safe_live_hyprctl_reload_when_active(self) -> None:
        hypr_log = self.env.root / "hyprctl.log"
        self.env.create_executable_stub("hyprctl", log_file=hypr_log, exit_code=0)
        old_path = os.environ.get("PATH", "")
        old_sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
        old_dry = os.environ.get("PROJECT_K_DRY_RUN")
        try:
            os.environ["PATH"] = f"{self.env.bin_dir}:{old_path}"
            os.environ["HYPRLAND_INSTANCE_SIGNATURE"] = "e2e_sig"
            os.environ["PROJECT_K_DRY_RUN"] = "0"
            te = ThemeEngine(
                config_path=self.env.config_path,
                themes_dir=self.env.themes_dir,
                export_root=self.env.export_root,
                dry_run=False,
            )
            te.export_system_configs()
        finally:
            os.environ["PATH"] = old_path
            if old_sig is None:
                os.environ.pop("HYPRLAND_INSTANCE_SIGNATURE", None)
            else:
                os.environ["HYPRLAND_INSTANCE_SIGNATURE"] = old_sig
            if old_dry is None:
                os.environ.pop("PROJECT_K_DRY_RUN", None)
            else:
                os.environ["PROJECT_K_DRY_RUN"] = old_dry
        self.assertTrue(hypr_log.exists(), "Expected hyprctl reload stub to be invoked")
        self.assertIn("reload", hypr_log.read_text(encoding="utf-8"))

    # --- F-R1-03: Password lockscreen ---
    @e2e_test(tier=1, features=["F-R1-03"])
    def test_t1_f_r1_03_01_hyprlock_conf_structure(self) -> None:
        hyprlock_conf = REPO_ROOT / "overlay-os" / "lock" / "hyprlock.conf"
        self.assertTrue(hyprlock_conf.exists(), f"Missing {hyprlock_conf}")
        text = hyprlock_conf.read_text(encoding="utf-8")
        self.assertNotIn("/home/faceless", text)
        parsed = parse_hypr_blocks(text)
        self.assertEqual(parsed["final_depth"], 0)
        self.assertTrue(
            any("hyprlock-colors.conf" in s for s in parsed["sources"]),
            "hyprlock.conf must source hyprlock-colors.conf",
        )
        self.assertIn("background", parsed["blocks"])
        self.assertIn("input-field", parsed["blocks"])
        self.assertIn("label", parsed["blocks"])

    @e2e_test(tier=1, features=["F-R1-03"])
    def test_t1_f_r1_03_02_hyprlock_colors_exported_for_all_themes(self) -> None:
        te = ThemeEngine(
            config_path=self.env.config_path,
            themes_dir=self.env.themes_dir,
            export_root=self.env.export_root,
            dry_run=True,
        )
        seen = {}
        for tid in ("monochrome-wireframe", "stealth-glass", "neon-hud"):
            te.set_active_theme(tid)
            colors_file = self.env.export_root / "overlay-os" / "lock" / "hyprlock-colors.conf"
            self.assertTrue(colors_file.exists())
            content = colors_file.read_text(encoding="utf-8")
            self.assertRegex(content, r"rgb\([0-9,\s]+\)|rgba\([0-9,.\s]+\)")
            self.assertNotIn("rgba(#", content)
            seen[tid] = content
        self.assertEqual(len(set(seen.values())), 3)

    @e2e_test(tier=1, features=["F-R1-03"])
    def test_t1_f_r1_03_03_lock_sh_executable_syntax_and_hyprlock_stub(self) -> None:
        lock_sh = REPO_ROOT / "overlay-os" / "lock" / "lock.sh"
        self.assertTrue(lock_sh.exists(), f"Missing {lock_sh}")
        self.assertTrue(os.access(lock_sh, os.X_OK), "lock.sh must be executable")
        ok, err = StaticValidators.validate_bash_syntax(lock_sh)
        self.assertTrue(ok, err)

        hl_log = self.env.root / "hyprlock.log"
        self.env.create_executable_stub("hyprlock", log_file=hl_log, exit_code=0)
        env = self.env.subprocess_env({"PATH": f"{self.env.bin_dir}:/usr/bin:/bin"})
        proc = subprocess.run(
            [str(lock_sh)], env=env, capture_output=True, text=True, timeout=10
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertTrue(hl_log.exists(), "lock.sh did not invoke hyprlock")

    @e2e_test(tier=1, features=["F-R1-03"])
    def test_t1_f_r1_03_04_lock_sh_swaylock_fallback(self) -> None:
        lock_sh = REPO_ROOT / "overlay-os" / "lock" / "lock.sh"
        self.assertTrue(lock_sh.exists(), f"Missing {lock_sh}")
        sw_log = self.env.root / "swaylock.log"
        self.env.create_executable_stub("swaylock", log_file=sw_log, exit_code=0)
        # Ensure hyprlock is absent from PATH even if installed in /usr/bin
        import shutil as _sh
        for tool in ("dirname", "bash"):
            tp = _sh.which(tool)
            if tp and not (self.env.bin_dir / tool).exists():
                (self.env.bin_dir / tool).symlink_to(tp)
        env = self.env.subprocess_env({"PATH": str(self.env.bin_dir)})
        proc = subprocess.run(
            [str(lock_sh)], env=env, capture_output=True, text=True, timeout=10
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertTrue(sw_log.exists(), "lock.sh did not fall back to swaylock")

    @e2e_test(tier=1, features=["F-R1-03"])
    def test_t1_f_r1_03_05_opacity_sync_in_hyprlock_colors(self) -> None:
        te = ThemeEngine(
            config_path=self.env.config_path,
            themes_dir=self.env.themes_dir,
            export_root=self.env.export_root,
            dry_run=True,
        )
        te.set_opacity(0.35)
        low_lock = (
            self.env.export_root / "overlay-os" / "lock" / "hyprlock-colors.conf"
        ).read_text(encoding="utf-8")
        low_kitty = (
            self.env.export_root / "overlay-os" / "kitty" / "kitty.conf"
        ).read_text(encoding="utf-8")
        low_hypr = (
            self.env.export_root / "overlay-os" / "hyprland-colors.conf"
        ).read_text(encoding="utf-8")
        te.set_opacity(0.95)
        high_lock = (
            self.env.export_root / "overlay-os" / "lock" / "hyprlock-colors.conf"
        ).read_text(encoding="utf-8")
        high_kitty = (
            self.env.export_root / "overlay-os" / "kitty" / "kitty.conf"
        ).read_text(encoding="utf-8")
        high_hypr = (
            self.env.export_root / "overlay-os" / "hyprland-colors.conf"
        ).read_text(encoding="utf-8")
        # Sécurité : le fond de verrouillage reste 100 % opaque (pas de fuite de barre/RAM/bureaux).
        self.assertRegex(low_lock, r"\$pk_bg\s*=\s*rgb\(")
        self.assertRegex(low_lock, r"\$pk_panel\s*=\s*rgb\(")
        self.assertNotIn("0.35", low_lock)
        self.assertEqual(low_lock, high_lock)
        # L'opacité se synchronise toujours sur Kitty et Hyprland.
        self.assertIn("0.35", low_kitty)
        self.assertIn("0.95", high_kitty)
        self.assertIn("0.35", low_hypr)
        self.assertIn("0.95", high_hypr)

    # --- F-R1-04: Kitty integration & theming ---
    @e2e_test(tier=1, features=["F-R1-04"])
    def test_t1_f_r1_04_01_kitty_full_16_color_palette_monochrome(self) -> None:
        te = ThemeEngine(
            config_path=self.env.config_path,
            themes_dir=self.env.themes_dir,
            export_root=self.env.export_root,
            dry_run=True,
        )
        te.export_system_configs()
        cfg = parse_kitty_conf(
            (self.env.export_root / "overlay-os" / "kitty" / "kitty.conf").read_text(
                encoding="utf-8"
            )
        )
        for key in (
            "background",
            "foreground",
            "cursor",
            "selection_background",
            "selection_foreground",
            "background_opacity",
        ):
            self.assertIn(key, cfg)
        for idx in range(16):
            ckey = f"color{idx}"
            self.assertIn(ckey, cfg)
            self.assertRegex(cfg[ckey], r"^#[0-9a-fA-F]{6}$")

    @e2e_test(tier=1, features=["F-R1-04"])
    def test_t1_f_r1_04_02_distinct_palettes_stealth_and_neon(self) -> None:
        te = ThemeEngine(
            config_path=self.env.config_path,
            themes_dir=self.env.themes_dir,
            export_root=self.env.export_root,
            dry_run=True,
        )
        te.set_active_theme("stealth-glass")
        stealth = parse_kitty_conf(
            (self.env.export_root / "overlay-os" / "kitty" / "kitty.conf").read_text(
                encoding="utf-8"
            )
        )
        te.set_active_theme("neon-hud")
        neon = parse_kitty_conf(
            (self.env.export_root / "overlay-os" / "kitty" / "kitty.conf").read_text(
                encoding="utf-8"
            )
        )
        self.assertNotEqual(stealth["background"], neon["background"])
        self.assertEqual(stealth["cursor"].lower(), "#00f0ff")
        self.assertEqual(neon["cursor"].lower(), "#ff007f")

    @e2e_test(tier=1, features=["F-R1-04"])
    def test_t1_f_r1_04_03_background_opacity_matches_window_opacity(self) -> None:
        p1 = self.env.run_pkctl("opacity", "64")
        self.assertEqual(p1.returncode, 0, p1.stderr + p1.stdout)
        cfg1 = parse_kitty_conf(
            (self.env.export_root / "overlay-os" / "kitty" / "kitty.conf").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(cfg1["background_opacity"], "0.64")

        p2 = self.env.run_pkctl("opacity", "91")
        self.assertEqual(p2.returncode, 0, p2.stderr + p2.stdout)
        cfg2 = parse_kitty_conf(
            (self.env.export_root / "overlay-os" / "kitty" / "kitty.conf").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(cfg2["background_opacity"], "0.91")

    @e2e_test(tier=1, features=["F-R1-04"])
    def test_t1_f_r1_04_04_remote_control_and_syntax(self) -> None:
        te = ThemeEngine(
            config_path=self.env.config_path,
            themes_dir=self.env.themes_dir,
            export_root=self.env.export_root,
            dry_run=True,
        )
        te.export_system_configs()
        raw = (self.env.export_root / "overlay-os" / "kitty" / "kitty.conf").read_text(
            encoding="utf-8"
        )
        cfg = parse_kitty_conf(raw)
        self.assertEqual(cfg.get("allow_remote_control"), "yes")
        self.assertTrue(cfg.get("font_family"))
        non_comment = "\n".join(
            ln for ln in raw.splitlines() if ln.strip() and not ln.strip().startswith("#")
        )
        for tok in ("{", "}", ";"):
            self.assertNotIn(tok, non_comment)

    @e2e_test(tier=1, features=["F-R1-04"])
    def test_t1_f_r1_04_05_live_sigusr1_reload_when_not_dry_run(self) -> None:
        pkill_log = self.env.root / "pkill.log"
        self.env.create_executable_stub("pkill", log_file=pkill_log, exit_code=0)
        old_path = os.environ.get("PATH", "")
        old_dry = os.environ.get("PROJECT_K_DRY_RUN")
        try:
            os.environ["PATH"] = f"{self.env.bin_dir}:{old_path}"
            os.environ["PROJECT_K_DRY_RUN"] = "0"
            te = ThemeEngine(
                config_path=self.env.config_path,
                themes_dir=self.env.themes_dir,
                export_root=self.env.export_root,
                dry_run=False,
            )
            te.export_system_configs()
        finally:
            os.environ["PATH"] = old_path
            if old_dry is None:
                os.environ.pop("PROJECT_K_DRY_RUN", None)
            else:
                os.environ["PROJECT_K_DRY_RUN"] = old_dry
        self.assertTrue(pkill_log.exists(), "Expected pkill -USR1 kitty stub call")
        logged = pkill_log.read_text(encoding="utf-8")
        self.assertIn("-USR1", logged)
        self.assertIn("kitty", logged)

    # --- F-R1-05: Wofi integration & theming ---
    @e2e_test(tier=1, features=["F-R1-05"])
    def test_t1_f_r1_05_01_wofi_css_dual_parser_validation_all_themes(self) -> None:
        te = ThemeEngine(
            config_path=self.env.config_path,
            themes_dir=self.env.themes_dir,
            export_root=self.env.export_root,
            dry_run=True,
        )
        for tid in ("monochrome-wireframe", "stealth-glass", "neon-hud"):
            te.set_active_theme(tid)
            css = (self.env.export_root / "overlay-os" / "wofi" / "style.css").read_text(
                encoding="utf-8"
            )
            _, tiny_errs = StaticValidators.parse_css(css)
            self.assertEqual(tiny_errs, [], f"{tid}: {tiny_errs}")
            gtk_errs = HeadlessGtkHelper.validate_gtk_css(css)
            self.assertEqual(gtk_errs, [], f"{tid}: {gtk_errs}")

    @e2e_test(tier=1, features=["F-R1-05"])
    def test_t1_f_r1_05_02_wofi_full_container_transparency_rules(self) -> None:
        te = ThemeEngine(
            config_path=self.env.config_path,
            themes_dir=self.env.themes_dir,
            export_root=self.env.export_root,
            dry_run=True,
        )
        te.export_system_configs()
        css = (self.env.export_root / "overlay-os" / "wofi" / "style.css").read_text(
            encoding="utf-8"
        )
        for selector in ("window", "#outer-box", "#inner-box", "#scroll", "#text"):
            self.assertIn(selector, css)
        self.assertIn("transparent", css)

    @e2e_test(tier=1, features=["F-R1-05"])
    def test_t1_f_r1_05_03_wofi_theme_derived_rgb_highlights(self) -> None:
        te = ThemeEngine(
            config_path=self.env.config_path,
            themes_dir=self.env.themes_dir,
            export_root=self.env.export_root,
            dry_run=True,
        )
        te.set_active_theme("stealth-glass")
        stealth_css = (self.env.export_root / "overlay-os" / "wofi" / "style.css").read_text(
            encoding="utf-8"
        )
        self.assertIn("rgba(0, 240, 255", stealth_css)
        self.assertNotIn("rgba(255, 255, 255", stealth_css)

        te.set_active_theme("neon-hud")
        neon_css = (self.env.export_root / "overlay-os" / "wofi" / "style.css").read_text(
            encoding="utf-8"
        )
        self.assertIn("rgba(255, 0, 127", neon_css)

    @e2e_test(tier=1, features=["F-R1-05"])
    def test_t1_f_r1_05_04_wofi_config_structure(self) -> None:
        wofi_cfg = REPO_ROOT / "overlay-os" / "wofi" / "config"
        self.assertTrue(wofi_cfg.exists(), f"Missing {wofi_cfg}")
        text = wofi_cfg.read_text(encoding="utf-8")
        self.assertNotIn("/home/faceless", text)
        kv = {}
        for line in text.splitlines():
            s = line.strip()
            if s and not s.startswith("#") and "=" in s:
                k, v = s.split("=", 1)
                kv[k.strip()] = v.strip()
        self.assertIn("show", kv)
        self.assertEqual(kv.get("insensitive"), "true")

    @e2e_test(tier=1, features=["F-R1-05"])
    def test_t1_f_r1_05_05_wofi_geometry_sync(self) -> None:
        te = ThemeEngine(
            config_path=self.env.config_path,
            themes_dir=self.env.themes_dir,
            export_root=self.env.export_root,
            dry_run=True,
        )
        expected = {
            "monochrome-wireframe": "2px",
            "stealth-glass": "8px",
            "neon-hud": "0px",
        }
        for tid, rad in expected.items():
            te.set_active_theme(tid)
            css = (self.env.export_root / "overlay-os" / "wofi" / "style.css").read_text(
                encoding="utf-8"
            )
            self.assertIn(f"border-radius: {rad}", css)
            self.assertIn("1px solid", css)

    # --- F-R1-06: Ephemeral Cyberpunk HUD ---
    @e2e_test(tier=1, features=["F-R1-06"])
    def test_t1_f_r1_06_01_hud_executable_and_self_test_headless(self) -> None:
        hud = REPO_ROOT / "overlay-os" / "hud" / "pk-hud.py"
        self.assertTrue(hud.exists(), f"Missing {hud}")
        self.assertTrue(os.access(hud, os.X_OK), "pk-hud.py must be executable")
        first_line = hud.read_text(encoding="utf-8").splitlines()[0]
        self.assertIn("python3", first_line)
        proc = subprocess.run(
            [str(hud), "--self-test"],
            env=self.env.subprocess_env(clear_display=True),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)

    @e2e_test(tier=1, features=["F-R1-06"])
    def test_t1_f_r1_06_02_hud_telemetry_and_launcher_dump_json(self) -> None:
        hud = REPO_ROOT / "overlay-os" / "hud" / "pk-hud.py"
        self.assertTrue(hud.exists(), f"Missing {hud}")
        proc = subprocess.run(
            [sys.executable, str(hud), "--dry-run", "--dump-json"],
            env=self.env.subprocess_env(clear_display=True),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        data = json.loads(proc.stdout)
        for key in ("time", "battery", "wifi", "launcher", "ai", "theme", "lol"):
            self.assertIn(key, data, f"Missing HUD key {key!r}")
        self.assertTrue("sound" in data or "audio" in data)
        launcher_text = json.dumps(data["launcher"]).lower()
        for app_id in ("wofi", "kitty", "zen", "pkctl", "lock"):
            self.assertIn(app_id, launcher_text)

    @e2e_test(tier=1, features=["F-R1-06"])
    def test_t1_f_r1_06_03_hud_multi_backend_zen_launcher_resolution(self) -> None:
        hud = REPO_ROOT / "overlay-os" / "hud" / "pk-hud.py"
        self.assertTrue(hud.exists(), f"Missing {hud}")

        scenarios = [
            ("zen-browser", "zen-browser"),
            ("flatpak", "flatpak"),
            ("firefox", "firefox"),
        ]
        for binary_name, expected_token in scenarios:
            sub_bin = self.env.root / f"bin_{binary_name}"
            self.env.create_executable_stub(binary_name, target_dir=sub_bin)
            if binary_name == "flatpak":
                # Also allow flatpak info to succeed
                self.env.create_executable_stub(
                    "flatpak",
                    stdout_text="app.zen_browser.zen",
                    exit_code=0,
                    target_dir=sub_bin,
                )
            env = self.env.subprocess_env(
                {"PATH": f"{sub_bin}:/usr/bin:/bin"}, clear_display=True
            )
            proc = subprocess.run(
                [sys.executable, str(hud), "--dry-run", "--dump-json"],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            data = json.loads(proc.stdout)
            launcher_json = json.dumps(data["launcher"]).lower()
            self.assertIn(expected_token, launcher_json)

    @e2e_test(tier=1, features=["F-R1-06"])
    def test_t1_f_r1_06_04_hud_theme_css_sync_and_validation(self) -> None:
        te = ThemeEngine(
            config_path=self.env.config_path,
            themes_dir=self.env.themes_dir,
            export_root=self.env.export_root,
            dry_run=True,
        )
        for tid, marker in (
            ("monochrome-wireframe", "#ffffff"),
            ("stealth-glass", "#00f0ff"),
            ("neon-hud", "#ff007f"),
        ):
            te.set_active_theme(tid)
            hud_css = (self.env.export_root / "overlay-os" / "hud" / "hud-theme.css").read_text(
                encoding="utf-8"
            )
            _, tiny_errs = StaticValidators.parse_css(hud_css)
            self.assertEqual(tiny_errs, [], f"{tid}: {tiny_errs}")
            gtk_errs = HeadlessGtkHelper.validate_gtk_css(hud_css)
            self.assertEqual(gtk_errs, [], f"{tid}: {gtk_errs}")
            self.assertIn(marker, hud_css.lower())

    @e2e_test(tier=1, features=["F-R1-06"])
    def test_t1_f_r1_06_05_hud_ai_integration_dry_run(self) -> None:
        hud = REPO_ROOT / "overlay-os" / "hud" / "pk-hud.py"
        self.assertTrue(hud.exists(), f"Missing {hud}")
        settings = self.env.read_settings()
        settings["ai"]["provider"] = "ollama"
        settings["ai"]["model"] = "llama3.2"
        self.env.write_settings(settings)
        proc = subprocess.run(
            [sys.executable, str(hud), "--dry-run", "--dump-json"],
            env=self.env.subprocess_env(clear_display=True),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        data = json.loads(proc.stdout)
        self.assertEqual(data["ai"].get("provider"), "ollama")
        self.assertEqual(data["ai"].get("model"), "llama3.2")

    # --- F-R1-07: Optional disableable LoL HUD action ---
    @e2e_test(tier=1, features=["F-R1-07"])
    def test_t1_f_r1_07_01_config_schema_and_cli_toggle(self) -> None:
        for k, v in (
            ("hud.lol_fastswitch_enabled", "true"),
            ("hud.lol_mode", "efibootmgr"),
            ("hud.lol_windows_bootnum", "0004"),
        ):
            p = self.env.run_pkctl("config", "set", k, v)
            self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        te = ThemeEngine(
            config_path=self.env.config_path,
            themes_dir=self.env.themes_dir,
            export_root=self.env.export_root,
            dry_run=True,
        )
        te.set_active_theme("stealth-glass")
        settings = self.env.read_settings()
        self.assertIs(settings["hud"]["lol_fastswitch_enabled"], True)
        self.assertEqual(settings["hud"]["lol_mode"], "efibootmgr")
        self.assertEqual(settings["hud"]["lol_windows_bootnum"], "0004")

    @e2e_test(tier=1, features=["F-R1-07"])
    def test_t1_f_r1_07_02_enabled_efibootmgr_mode_in_hud_json(self) -> None:
        hud = REPO_ROOT / "overlay-os" / "hud" / "pk-hud.py"
        self.assertTrue(hud.exists(), f"Missing {hud}")
        settings = self.env.read_settings()
        settings["hud"].update(
            {
                "lol_fastswitch_enabled": True,
                "lol_mode": "efibootmgr",
                "lol_windows_bootnum": "0004",
            }
        )
        self.env.write_settings(settings)
        proc = subprocess.run(
            [sys.executable, str(hud), "--dry-run", "--dump-json"],
            env=self.env.subprocess_env(clear_display=True),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        lol = json.loads(proc.stdout)["lol"]
        self.assertIs(lol["enabled"], True)
        self.assertIs(lol["requires_confirmation"], True)
        self.assertEqual(lol["mode"], "efibootmgr")
        lol_str = json.dumps(lol)
        self.assertIn("efibootmgr", lol_str)
        self.assertIn("0004", lol_str)

    @e2e_test(tier=1, features=["F-R1-07"])
    def test_t1_f_r1_07_03_enabled_moonlight_mode_in_hud_json(self) -> None:
        hud = REPO_ROOT / "overlay-os" / "hud" / "pk-hud.py"
        self.assertTrue(hud.exists(), f"Missing {hud}")
        settings = self.env.read_settings()
        settings["hud"].update(
            {
                "lol_fastswitch_enabled": True,
                "lol_mode": "moonlight",
                "lol_moonlight_host": "192.168.1.50",
                "lol_moonlight_app": "League of Legends",
            }
        )
        self.env.write_settings(settings)
        proc = subprocess.run(
            [sys.executable, str(hud), "--dry-run", "--dump-json"],
            env=self.env.subprocess_env(clear_display=True),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        lol = json.loads(proc.stdout)["lol"]
        self.assertIs(lol["enabled"], True)
        self.assertEqual(lol["mode"], "moonlight")
        lol_str = json.dumps(lol)
        self.assertIn("192.168.1.50", lol_str)
        self.assertIn("moonlight", lol_str.lower())

    @e2e_test(tier=1, features=["F-R1-07"])
    def test_t1_f_r1_07_04_confirmed_lol_execution_against_stub(self) -> None:
        hud = REPO_ROOT / "overlay-os" / "hud" / "pk-hud.py"
        self.assertTrue(hud.exists(), f"Missing {hud}")
        efi_log = self.env.root / "efibootmgr.log"
        self.env.create_executable_stub("efibootmgr", log_file=efi_log, exit_code=0)
        settings = self.env.read_settings()
        settings["hud"].update(
            {
                "lol_fastswitch_enabled": True,
                "lol_mode": "efibootmgr",
                "lol_windows_bootnum": "0004",
            }
        )
        self.env.write_settings(settings)
        env = self.env.subprocess_env(
            {"PATH": f"{self.env.bin_dir}:/usr/bin:/bin", "PROJECT_K_DRY_RUN": "0"},
            clear_display=True,
        )
        proc = subprocess.run(
            [sys.executable, str(hud), "--trigger-lol", "--confirm-lol"],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertTrue(efi_log.exists(), "Confirmed LoL action did not invoke efibootmgr stub")
        logged = efi_log.read_text(encoding="utf-8")
        self.assertIn("--bootnext", logged)
        self.assertIn("0004", logged)

    @e2e_test(tier=1, features=["F-R1-07"])
    def test_t1_f_r1_07_05_hud_readme_documentation_complete(self) -> None:
        readme = REPO_ROOT / "overlay-os" / "hud" / "README.md"
        self.assertTrue(readme.exists(), f"Missing {readme}")
        text = readme.read_text(encoding="utf-8")
        self.assertIn("lol_fastswitch_enabled", text)
        self.assertIn("efibootmgr", text)
        self.assertIn("moonlight", text.lower())
        self.assertTrue("confirm" in text.lower())

    # --- F-R1-08: Unified Theme Engine ---
    @e2e_test(tier=1, features=["F-R1-08"])
    def test_t1_f_r1_08_01_builtin_themes_and_default_selection(self) -> None:
        te = ThemeEngine(
            config_path=self.env.config_path,
            themes_dir=self.env.themes_dir,
            export_root=self.env.export_root,
            dry_run=True,
        )
        ids = {t["id"] for t in te.list_themes()}
        self.assertEqual(
            ids,
            {"monochrome-wireframe", "stealth-glass", "neon-hud", "crimson-ember", "obsidian-slate", "cosmic-telemetry"},
        )
        self.assertEqual(te.get_active_theme()["id"], "monochrome-wireframe")

    @e2e_test(tier=1, features=["F-R1-08"])
    def test_t1_f_r1_08_02_env_var_and_kwarg_isolation(self) -> None:
        proc = self.env.run_pkctl("theme", "set", "neon-hud")
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertEqual(self.env.read_settings()["active_theme"], "neon-hud")
        self.assertTrue((self.env.export_root / "overlay-os" / "kitty" / "kitty.conf").exists())

    @e2e_test(tier=1, features=["F-R1-08"])
    def test_t1_f_r1_08_03_gtk_css_validity_and_theme_highlights(self) -> None:
        te = ThemeEngine(
            config_path=self.env.config_path,
            themes_dir=self.env.themes_dir,
            export_root=self.env.export_root,
            dry_run=True,
        )
        for tid in ("monochrome-wireframe", "stealth-glass", "neon-hud"):
            te.set_active_theme(tid)
            css = te.build_gtk_css()
            errs = HeadlessGtkHelper.validate_gtk_css(css)
            self.assertEqual(errs, [], f"{tid}: {errs}")
            if tid == "stealth-glass":
                self.assertIn("rgba(0, 240, 255", css)
                self.assertNotIn("rgba(255, 255, 255", css)
            elif tid == "neon-hud":
                self.assertIn("rgba(255, 0, 127", css)

    @e2e_test(tier=1, features=["F-R1-08"])
    def test_t1_f_r1_08_04_opacity_persistence_and_css_reflection(self) -> None:
        te1 = ThemeEngine(
            config_path=self.env.config_path,
            themes_dir=self.env.themes_dir,
            export_root=self.env.export_root,
            dry_run=True,
        )
        te1.set_opacity(0.55)
        te2 = ThemeEngine(
            config_path=self.env.config_path,
            themes_dir=self.env.themes_dir,
            export_root=self.env.export_root,
            dry_run=True,
        )
        self.assertAlmostEqual(te2.get_opacity(), 0.55, places=2)
        self.assertIn("0.55", te2.build_gtk_css())

    @e2e_test(tier=1, features=["F-R1-08"])
    def test_t1_f_r1_08_05_atomic_read_merge_write_preserves_other_keys(self) -> None:
        settings = self.env.read_settings()
        settings["hpaned_position"] = 222
        settings["network_targets"] = [{"id": "srv1", "host": "10.0.0.5", "port": 22}]
        self.env.write_settings(settings)

        te = ThemeEngine(
            config_path=self.env.config_path,
            themes_dir=self.env.themes_dir,
            export_root=self.env.export_root,
            dry_run=True,
        )
        te.set_active_theme("stealth-glass")
        after = self.env.read_settings()
        self.assertEqual(after["active_theme"], "stealth-glass")
        self.assertEqual(after["hpaned_position"], 222)
        self.assertEqual(after["network_targets"][0]["id"], "srv1")

    # --- F-R1-09: Cross-component theme propagation ---
    @e2e_test(tier=1, features=["F-R1-09"])
    def test_t1_f_r1_09_01_full_7_target_propagation_via_pkctl(self) -> None:
        proc = self.env.run_pkctl("--json", "theme", "set", "stealth-glass")
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        targets = [
            self.env.export_root / "overlay-os" / "kitty" / "kitty.conf",
            self.env.export_root / "overlay-os" / "wofi" / "style.css",
            self.env.export_root / "overlay-os" / "hyprland-colors.conf",
            self.env.export_root / "overlay-os" / "lock" / "hyprlock-colors.conf",
            self.env.export_root / "overlay-os" / "hud" / "hud-theme.css",
            self.env.export_root / "zen-custom" / "theme-vars.css",
            self.env.export_root / "zen-custom" / "startpage" / "startpage-data.js",
        ]
        for p in targets:
            self.assertTrue(p.exists(), f"Missing exported target {p}")
            self.assertGreater(p.stat().st_size, 0)
        self.assertIn("#00f0ff", (self.env.export_root / "zen-custom" / "theme-vars.css").read_text(encoding="utf-8").lower())

    @e2e_test(tier=1, features=["F-R1-09"])
    def test_t1_f_r1_09_02_sequential_theme_round_trip(self) -> None:
        for tid in ("monochrome-wireframe", "stealth-glass", "neon-hud", "monochrome-wireframe"):
            p = self.env.run_pkctl("theme", "set", tid)
            self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        vars_css = (self.env.export_root / "zen-custom" / "theme-vars.css").read_text(encoding="utf-8").lower()
        self.assertIn("#ffffff", vars_css)
        self.assertNotIn("#00f0ff", vars_css)
        self.assertNotIn("#ff007f", vars_css)

    @e2e_test(tier=1, features=["F-R1-09"])
    def test_t1_f_r1_09_03_deployed_browser_profiles_sync(self) -> None:
        p1 = self.env.root / "prof1"
        p2 = self.env.root / "prof2"
        (p1 / "chrome").mkdir(parents=True)
        (p2 / "chrome").mkdir(parents=True)
        settings = self.env.read_settings()
        settings["deployed_browser_profiles"] = [str(p1), str(p2)]
        self.env.write_settings(settings)

        proc = self.env.run_pkctl("theme", "set", "neon-hud")
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        for p in (p1, p2):
            tv = p / "chrome" / "theme-vars.css"
            sp = p / "chrome" / "startpage" / "startpage-data.js"
            self.assertTrue(tv.exists(), f"Missing synced theme-vars.css in {p}")
            self.assertTrue(sp.exists(), f"Missing synced startpage-data.js in {p}")
            self.assertIn("#ff007f", tv.read_text(encoding="utf-8").lower())
            self.assertIn("neon-hud", sp.read_text(encoding="utf-8"))

    @e2e_test(tier=1, features=["F-R1-09"])
    def test_t1_f_r1_09_04_cross_component_opacity_propagation(self) -> None:
        proc = self.env.run_pkctl("opacity", "62")
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        kitty_cfg = parse_kitty_conf(
            (self.env.export_root / "overlay-os" / "kitty" / "kitty.conf").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(kitty_cfg["background_opacity"], "0.62")
        wofi_css = (self.env.export_root / "overlay-os" / "wofi" / "style.css").read_text(
            encoding="utf-8"
        )
        hud_css = (self.env.export_root / "overlay-os" / "hud" / "hud-theme.css").read_text(
            encoding="utf-8"
        )
        zen_css = (self.env.export_root / "zen-custom" / "theme-vars.css").read_text(
            encoding="utf-8"
        )
        self.assertIn("0.62", wofi_css)
        self.assertIn("0.62", hud_css)
        self.assertIn("0.62", zen_css)

    @e2e_test(tier=1, features=["F-R1-09"])
    def test_t1_f_r1_09_05_external_settings_change_reflected_by_app_check(self) -> None:
        p = self.env.run_pkctl("theme", "set", "stealth-glass")
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        app_proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "app" / "main.py"), "--self-test"],
            env=self.env.subprocess_env(clear_display=True),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(app_proc.returncode, 0, app_proc.stderr + app_proc.stdout)
        self.assertEqual(self.env.read_settings()["active_theme"], "stealth-glass")


class TestTier1R2(IsolatedProjectKTestCase):
    """Tier 1 tests for R2: F-R2-01 .. F-R2-06 (30 tests)."""

    # --- F-R2-01: Browser theme sync ---
    @e2e_test(tier=1, features=["F-R2-01"])
    def test_t1_f_r2_01_01_required_css_custom_properties(self) -> None:
        te = ThemeEngine(
            config_path=self.env.config_path,
            themes_dir=self.env.themes_dir,
            export_root=self.env.export_root,
            dry_run=True,
        )
        te.export_system_configs()
        vars_map = extract_css_vars(self.env.export_root / "zen-custom" / "theme-vars.css")
        required = (
            "--pk-bg-rgba",
            "--pk-panel-rgba",
            "--pk-fg",
            "--pk-muted",
            "--pk-accent",
            "--pk-accent-secondary",
            "--pk-border",
            "--pk-danger",
            "--pk-radius",
        )
        for key in required:
            self.assertIn(key, vars_map)
            self.assertTrue(vars_map[key])

    @e2e_test(tier=1, features=["F-R2-01"])
    def test_t1_f_r2_01_02_theme_switching_updates_css_vars(self) -> None:
        te = ThemeEngine(
            config_path=self.env.config_path,
            themes_dir=self.env.themes_dir,
            export_root=self.env.export_root,
            dry_run=True,
        )
        expected = {
            "monochrome-wireframe": ("#ffffff", "2px"),
            "stealth-glass": ("#00f0ff", "8px"),
            "neon-hud": ("#ff007f", "0px"),
        }
        for tid, (accent, rad) in expected.items():
            te.set_active_theme(tid)
            vars_map = extract_css_vars(self.env.export_root / "zen-custom" / "theme-vars.css")
            self.assertEqual(vars_map["--pk-accent"].lower(), accent)
            self.assertEqual(vars_map["--pk-radius"], rad)

    @e2e_test(tier=1, features=["F-R2-01"])
    def test_t1_f_r2_01_03_opacity_updates_bg_and_panel_rgba(self) -> None:
        te = ThemeEngine(
            config_path=self.env.config_path,
            themes_dir=self.env.themes_dir,
            export_root=self.env.export_root,
            dry_run=True,
        )
        te.set_opacity(0.35)
        v_low = extract_css_vars(self.env.export_root / "zen-custom" / "theme-vars.css")
        te.set_opacity(0.92)
        v_high = extract_css_vars(self.env.export_root / "zen-custom" / "theme-vars.css")
        self.assertIn("0.35", v_low["--pk-bg-rgba"])
        self.assertIn("0.92", v_high["--pk-bg-rgba"])
        self.assertNotEqual(v_low["--pk-panel-rgba"], v_high["--pk-panel-rgba"])

    @e2e_test(tier=1, features=["F-R2-01"])
    def test_t1_f_r2_01_04_combined_theme_vars_and_userchrome_parse(self) -> None:
        te = ThemeEngine(
            config_path=self.env.config_path,
            themes_dir=self.env.themes_dir,
            export_root=self.env.export_root,
            dry_run=True,
        )
        te.export_system_configs()
        vars_map = extract_css_vars(self.env.export_root / "zen-custom" / "theme-vars.css")
        uc_text = (REPO_ROOT / "zen-custom" / "userChrome.css").read_text(encoding="utf-8")
        uc_no_import = re.sub(r"@import[^;]+;", "", uc_text)
        combined = (
            (self.env.export_root / "zen-custom" / "theme-vars.css").read_text(encoding="utf-8")
            + "\n"
            + uc_no_import
        )
        _, errors = StaticValidators.parse_css(combined)
        self.assertEqual(errors, [], f"Combined CSS errors: {errors}")
        for ref in extract_var_refs(uc_text):
            self.assertIn(ref, vars_map, f"Undefined CSS variable {ref} in userChrome.css")

    @e2e_test(tier=1, features=["F-R2-01"])
    def test_t1_f_r2_01_05_copy_sync_no_symlinks_in_registered_profiles(self) -> None:
        prof = self.env.root / "browser_prof"
        (prof / "chrome").mkdir(parents=True)
        settings = self.env.read_settings()
        settings["deployed_browser_profiles"] = [str(prof)]
        self.env.write_settings(settings)

        p = self.env.run_pkctl("theme", "set", "stealth-glass")
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        copied = prof / "chrome" / "theme-vars.css"
        self.assertTrue(copied.exists())
        self.assertFalse(copied.is_symlink())
        self.assertEqual(
            copied.read_text(encoding="utf-8"),
            (self.env.export_root / "zen-custom" / "theme-vars.css").read_text(encoding="utf-8"),
        )

    # --- F-R2-02: Auto-hidden zero-bar userChrome.css ---
    @e2e_test(tier=1, features=["F-R2-02"])
    def test_t1_f_r2_02_01_css_syntax_and_import_structure(self) -> None:
        uc_path = REPO_ROOT / "zen-custom" / "userChrome.css"
        nodes, errors = StaticValidators.parse_css(uc_path)
        self.assertEqual(errors, [], f"userChrome.css parse errors: {errors}")
        self.assertGreater(len(nodes), 0)
        first = nodes[0]
        self.assertEqual(getattr(first, "type", None), "at-rule")
        self.assertEqual(getattr(first, "lower_at_keyword", None), "import")
        self.assertIn("theme-vars.css", uc_path.read_text(encoding="utf-8").splitlines()[0] + "".join(str(first.prelude)))

    @e2e_test(tier=1, features=["F-R2-02"])
    def test_t1_f_r2_02_02_resting_zero_bar_auto_hide_rules(self) -> None:
        uc_text = (REPO_ROOT / "zen-custom" / "userChrome.css").read_text(encoding="utf-8")
        self.assertRegex(uc_text, r"#navigator-toolbox|#nav-bar|#TabsToolbar")
        self.assertRegex(
            uc_text,
            r"opacity:\s*0|max-height:\s*0|visibility:\s*collapse|margin-top:\s*-",
        )

    @e2e_test(tier=1, features=["F-R2-02"])
    def test_t1_f_r2_02_03_interactive_reveal_hover_and_focus_within(self) -> None:
        uc_text = (REPO_ROOT / "zen-custom" / "userChrome.css").read_text(encoding="utf-8")
        self.assertIn(":hover", uc_text)
        self.assertIn(":focus-within", uc_text)
        self.assertRegex(uc_text, r"#urlbar\[focused\]|\[breakout-extend\]")
        self.assertRegex(uc_text, r"opacity:\s*1")

    @e2e_test(tier=1, features=["F-R2-02"])
    def test_t1_f_r2_02_04_dual_zen_and_firefox_selectors(self) -> None:
        uc_text = (REPO_ROOT / "zen-custom" / "userChrome.css").read_text(encoding="utf-8")
        for ff_sel in ("#navigator-toolbox", "#TabsToolbar", "#nav-bar", "#urlbar"):
            self.assertIn(ff_sel, uc_text)
        self.assertRegex(uc_text, r"zen-compact|#zen-|:root\[zen-")

    @e2e_test(tier=1, features=["F-R2-02"])
    def test_t1_f_r2_02_05_theme_variable_synchronization(self) -> None:
        uc_text = (REPO_ROOT / "zen-custom" / "userChrome.css").read_text(encoding="utf-8")
        for tok in ("var(--pk-bg-rgba)", "var(--pk-border)", "var(--pk-accent)", "var(--pk-fg)"):
            self.assertIn(tok, uc_text)
        self.assertNotIn("rgba(0, 0, 0, 0.65)", uc_text)

    # --- F-R2-03: Browser RAM/speed/privacy user.js ---
    @e2e_test(tier=1, features=["F-R2-03"])
    def test_t1_f_r2_03_01_node_js_execution_and_pref_count(self) -> None:
        ok, prefs, _, err = StaticValidators.eval_user_js(REPO_ROOT / "zen-custom" / "user.js")
        self.assertTrue(ok, err)
        self.assertGreaterEqual(len(prefs), 15)

    @e2e_test(tier=1, features=["F-R2-03"])
    def test_t1_f_r2_03_02_stylesheet_and_transparency_prefs(self) -> None:
        ok, prefs, _, err = StaticValidators.eval_user_js(REPO_ROOT / "zen-custom" / "user.js")
        self.assertTrue(ok, err)
        self.assertIs(prefs.get("toolkit.legacyUserProfileCustomizations.stylesheets"), True)
        self.assertIs(prefs.get("widget.transparent-windows"), True)
        self.assertIs(prefs.get("browser.tabs.allow_transparent_browser"), True)

    @e2e_test(tier=1, features=["F-R2-03"])
    def test_t1_f_r2_03_03_ram_cache_and_hardware_accel_prefs(self) -> None:
        ok, prefs, _, err = StaticValidators.eval_user_js(REPO_ROOT / "zen-custom" / "user.js")
        self.assertTrue(ok, err)
        self.assertIsInstance(prefs.get("browser.cache.memory.capacity"), int)
        self.assertGreater(prefs["browser.cache.memory.capacity"], 0)
        viewers = prefs.get("browser.sessionhistory.max_total_viewers")
        self.assertIsInstance(viewers, int)
        self.assertGreaterEqual(viewers, 0)
        self.assertLessEqual(viewers, 4)
        self.assertIs(prefs.get("gfx.webrender.all"), True)
        self.assertIs(prefs.get("layers.acceleration.force-enabled"), True)

    @e2e_test(tier=1, features=["F-R2-03"])
    def test_t1_f_r2_03_04_privacy_telemetry_and_extension_auto_enable(self) -> None:
        ok, prefs, _, err = StaticValidators.eval_user_js(REPO_ROOT / "zen-custom" / "user.js")
        self.assertTrue(ok, err)
        self.assertIs(prefs.get("datareporting.healthreport.uploadEnabled"), False)
        self.assertIs(prefs.get("toolkit.telemetry.enabled"), False)
        self.assertEqual(prefs.get("extensions.autoDisableScopes"), 0)

    @e2e_test(tier=1, features=["F-R2-03"])
    def test_t1_f_r2_03_05_homepage_and_zen_compact_prefs(self) -> None:
        ok, prefs, _, err = StaticValidators.eval_user_js(REPO_ROOT / "zen-custom" / "user.js")
        self.assertTrue(ok, err)
        hp = prefs.get("browser.startup.homepage", "")
        self.assertIsInstance(hp, str)
        self.assertTrue(hp)
        self.assertNotIn("/home/faceless", hp)
        self.assertTrue(
            any(k.startswith("zen.") for k in prefs),
            "Expected Zen compact/theme prefs in user.js",
        )

    # --- F-R2-04: Automated uBlock Origin integration ---
    @e2e_test(tier=1, features=["F-R2-04"])
    def test_t1_f_r2_04_01_policies_json_mozilla_schema(self) -> None:
        inst = REPO_ROOT / "zen-custom" / "install_zen.py"
        self.assertTrue(inst.exists(), f"Missing {inst}")
        prof = self.env.root / "prof_ub1"
        prof.mkdir(parents=True)
        xpi = self.env.seed_ublock_xpi()
        proc = subprocess.run(
            [
                sys.executable,
                str(inst),
                "--profile-dir",
                str(prof),
                "--offline",
                "--ublock-xpi",
                str(xpi),
            ],
            env=self.env.subprocess_env(),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        candidates = [
            prof / "distribution" / "policies.json",
            prof / "policies.json",
        ]
        found = next((p for p in candidates if p.exists()), None)
        self.assertIsNotNone(found, "No policies.json deployed")
        assert found is not None
        pol = json.loads(found.read_text(encoding="utf-8"))["policies"]
        ext_settings = pol.get("ExtensionSettings", {})
        ext_install = pol.get("Extensions", {}).get("Install", [])
        self.assertTrue(
            "uBlock0@raymondhill.net" in ext_settings
            or any("uBlock0@raymondhill.net" in str(x) for x in ext_install)
        )

    @e2e_test(tier=1, features=["F-R2-04"])
    def test_t1_f_r2_04_02_offline_cached_xpi_deployment(self) -> None:
        inst = REPO_ROOT / "zen-custom" / "install_zen.py"
        self.assertTrue(inst.exists(), f"Missing {inst}")
        prof = self.env.root / "prof_ub2"
        prof.mkdir(parents=True)
        xpi = self.env.seed_ublock_xpi()
        proc = subprocess.run(
            [
                sys.executable,
                str(inst),
                "--profile-dir",
                str(prof),
                "--offline",
                "--ublock-xpi",
                str(xpi),
            ],
            env=self.env.subprocess_env(),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        deployed_xpi = prof / "extensions" / "uBlock0@raymondhill.net.xpi"
        self.assertTrue(deployed_xpi.exists())
        self.assertFalse(deployed_xpi.is_symlink())
        with zipfile.ZipFile(deployed_xpi, "r") as zf:
            self.assertIsNone(zf.testzip())

    @e2e_test(tier=1, features=["F-R2-04"])
    def test_t1_f_r2_04_03_profile_policies_placement_json_valid(self) -> None:
        inst = REPO_ROOT / "zen-custom" / "install_zen.py"
        self.assertTrue(inst.exists(), f"Missing {inst}")
        prof = self.env.root / "prof_ub3"
        prof.mkdir(parents=True)
        xpi = self.env.seed_ublock_xpi()
        proc = subprocess.run(
            [
                sys.executable,
                str(inst),
                "--profile-dir",
                str(prof),
                "--offline",
                "--ublock-xpi",
                str(xpi),
            ],
            env=self.env.subprocess_env(),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        pol_path = prof / "distribution" / "policies.json"
        if not pol_path.exists():
            pol_path = prof / "policies.json"
        self.assertTrue(pol_path.exists())
        data = json.loads(pol_path.read_text(encoding="utf-8"))
        self.assertIn("policies", data)
        self.assertIn("uBlock0@raymondhill.net", json.dumps(data))

    @e2e_test(tier=1, features=["F-R2-04"])
    def test_t1_f_r2_04_04_auto_enable_scope_in_deployed_user_js(self) -> None:
        inst = REPO_ROOT / "zen-custom" / "install_zen.py"
        self.assertTrue(inst.exists(), f"Missing {inst}")
        prof = self.env.root / "prof_ub4"
        prof.mkdir(parents=True)
        proc = subprocess.run(
            [sys.executable, str(inst), "--profile-dir", str(prof), "--offline"],
            env=self.env.subprocess_env(),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        ok, prefs, _, err = StaticValidators.eval_user_js(prof / "user.js")
        self.assertTrue(ok, err)
        self.assertEqual(prefs.get("extensions.autoDisableScopes"), 0)

    @e2e_test(tier=1, features=["F-R2-04"])
    def test_t1_f_r2_04_05_dry_run_non_mutating_ublock_check(self) -> None:
        inst = REPO_ROOT / "zen-custom" / "install_zen.py"
        self.assertTrue(inst.exists(), f"Missing {inst}")
        prof = self.env.root / "prof_ub5"
        prof.mkdir(parents=True)
        proc = subprocess.run(
            [sys.executable, str(inst), "--profile-dir", str(prof), "--dry-run"],
            env=self.env.subprocess_env(),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertFalse((prof / "extensions").exists())
        self.assertFalse((prof / "user.js").exists())

    # --- F-R2-05: Dynamic Cyberpunk startpage/index.html ---
    @e2e_test(tier=1, features=["F-R2-05"])
    def test_t1_f_r2_05_01_strict_html5_css_js_check(self) -> None:
        sp = REPO_ROOT / "zen-custom" / "startpage" / "index.html"
        res = run_startpage_in_node(sp)
        self.assertEqual(res["html_errors"], [], f"HTML5 errors: {res['html_errors']}")
        self.assertEqual(res["css_errors"], [], f"CSS errors: {res['css_errors']}")
        self.assertEqual(res["node_returncode"], 0, res["node_stderr"])
        self.assertIn("../theme-vars.css", res["stylesheet_hrefs"])
        self.assertIn("startpage-data.js", res["script_srcs"])

    @e2e_test(tier=1, features=["F-R2-05"])
    def test_t1_f_r2_05_02_startpage_data_js_generation(self) -> None:
        settings = self.env.read_settings()
        settings["ai"]["provider"] = "ollama"
        settings["compartments"] = [
            {"id": "c1", "name": "alpha", "path": str(self.env.compartments_root / "a"), "is_file": False, "default_mode": "local"},
            {"id": "c2", "name": "beta", "path": str(self.env.compartments_root / "b"), "is_file": False, "default_mode": "synced"},
            {"id": "c3", "name": "gamma", "path": str(self.env.compartments_root / "c"), "is_file": False, "default_mode": "cloud"},
        ]
        self.env.write_settings(settings)
        te = ThemeEngine(
            config_path=self.env.config_path,
            themes_dir=self.env.themes_dir,
            export_root=self.env.export_root,
            dry_run=True,
        )
        te.export_system_configs()
        sp_js = self.env.export_root / "zen-custom" / "startpage" / "startpage-data.js"
        self.assertTrue(sp_js.exists())
        res = run_startpage_in_node(REPO_ROOT / "zen-custom" / "startpage" / "index.html", sp_js)
        self.assertEqual(res["node_returncode"], 0, res["node_stderr"])
        pk = res["dom"].get("projectKData")
        self.assertIsInstance(pk, dict)
        for k in ("theme", "compartments", "ai", "hud"):
            self.assertIn(k, pk)
        self.assertEqual(pk["ai"]["provider"], "ollama")
        self.assertEqual(len(pk["compartments"]), 3)

    @e2e_test(tier=1, features=["F-R2-05"])
    def test_t1_f_r2_05_03_dynamic_compartment_rendering_in_node(self) -> None:
        settings = self.env.read_settings()
        settings["compartments"] = [
            {"id": "c1", "name": "alpha_dir", "path": str(self.env.compartments_root / "a"), "is_file": False, "default_mode": "local"},
            {"id": "c2", "name": "beta_dir", "path": str(self.env.compartments_root / "b"), "is_file": False, "default_mode": "synced"},
            {"id": "c3", "name": "gamma_dir", "path": str(self.env.compartments_root / "c"), "is_file": False, "default_mode": "cloud"},
        ]
        self.env.write_settings(settings)
        te = ThemeEngine(
            config_path=self.env.config_path,
            themes_dir=self.env.themes_dir,
            export_root=self.env.export_root,
            dry_run=True,
        )
        te.export_system_configs()
        sp_js = self.env.export_root / "zen-custom" / "startpage" / "startpage-data.js"
        res = run_startpage_in_node(REPO_ROOT / "zen-custom" / "startpage" / "index.html", sp_js)
        self.assertEqual(res["node_returncode"], 0, res["node_stderr"])
        rendered = "\n".join(
            collect_dom_text(el) for el in res["dom"].get("elements", {}).values()
        ).lower()
        for expected in ("alpha_dir", "beta_dir", "gamma_dir", "file://", "local", "synced", "cloud"):
            self.assertIn(expected, rendered)

    @e2e_test(tier=1, features=["F-R2-05"])
    def test_t1_f_r2_05_04_dynamic_theme_and_ai_ui_in_node(self) -> None:
        settings = self.env.read_settings()
        settings["ai"]["provider"] = "ollama"
        self.env.write_settings(settings)
        te = ThemeEngine(
            config_path=self.env.config_path,
            themes_dir=self.env.themes_dir,
            export_root=self.env.export_root,
            dry_run=True,
        )
        te.set_active_theme("neon-hud")
        sp_js = self.env.export_root / "zen-custom" / "startpage" / "startpage-data.js"
        res = run_startpage_in_node(REPO_ROOT / "zen-custom" / "startpage" / "index.html", sp_js)
        self.assertEqual(res["node_returncode"], 0, res["node_stderr"])
        rendered = "\n".join(
            collect_dom_text(el) for el in res["dom"].get("elements", {}).values()
        ).lower()
        self.assertIn("ollama", rendered)
        self.assertTrue("neon" in rendered or "néon" in rendered)

    @e2e_test(tier=1, features=["F-R2-05"])
    def test_t1_f_r2_05_05_zero_hardcoded_faceless_paths(self) -> None:
        text = (REPO_ROOT / "zen-custom" / "startpage" / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("/home/faceless", text)
        self.assertNotIn("Project_K_Data/projets", text)

    # --- F-R2-06: Zen Browser profile setup & Firefox fallback ---
    @e2e_test(tier=1, features=["F-R2-06"])
    def test_t1_f_r2_06_01_explicit_profile_dir_isolated_deployment(self) -> None:
        inst = REPO_ROOT / "zen-custom" / "install_zen.py"
        self.assertTrue(inst.exists(), f"Missing {inst}")
        prof = self.env.root / "explicit_prof"
        prof.mkdir(parents=True)
        proc = subprocess.run(
            [sys.executable, str(inst), "--profile-dir", str(prof), "--offline"],
            env=self.env.subprocess_env(),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        expected_files = [
            prof / "chrome" / "userChrome.css",
            prof / "chrome" / "theme-vars.css",
            prof / "user.js",
            prof / "chrome" / "startpage" / "index.html",
            prof / "chrome" / "startpage" / "startpage-data.js",
        ]
        # Allow either prof/startpage or prof/chrome/startpage as long as index.html + startpage-data.js exist
        for fp in (prof / "chrome" / "userChrome.css", prof / "chrome" / "theme-vars.css", prof / "user.js"):
            self.assertTrue(fp.exists(), f"Missing deployed {fp}")
            self.assertFalse(fp.is_symlink(), f"Deployed {fp} must be a regular copy, not symlink")
        sp_ok = (
            (prof / "startpage" / "index.html").exists()
            and (prof / "startpage" / "startpage-data.js").exists()
        ) or (
            (prof / "chrome" / "startpage" / "index.html").exists()
            and (prof / "chrome" / "startpage" / "startpage-data.js").exists()
        )
        self.assertTrue(sp_ok, "Missing deployed startpage/index.html & startpage-data.js")

    @e2e_test(tier=1, features=["F-R2-06"])
    def test_t1_f_r2_06_02_flatpak_zen_autodetect_priority(self) -> None:
        inst = REPO_ROOT / "zen-custom" / "install_zen.py"
        self.assertTrue(inst.exists(), f"Missing {inst}")
        zen_prof = self.env.create_synthetic_zen_profile("flatpak", "abc.default")
        ff_prof = self.env.create_synthetic_firefox_profile("snap", "xyz.default")
        proc = subprocess.run(
            [sys.executable, str(inst), "--home", str(self.env.home), "--offline"],
            env=self.env.subprocess_env(),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertTrue((zen_prof / "chrome" / "userChrome.css").exists())
        self.assertFalse((ff_prof / "chrome" / "userChrome.css").exists())

    @e2e_test(tier=1, features=["F-R2-06"])
    def test_t1_f_r2_06_03_firefox_snap_fallback_when_zen_absent(self) -> None:
        inst = REPO_ROOT / "zen-custom" / "install_zen.py"
        self.assertTrue(inst.exists(), f"Missing {inst}")
        ff_prof = self.env.create_synthetic_firefox_profile("snap", "xyz.default-release")
        proc = subprocess.run(
            [sys.executable, str(inst), "--home", str(self.env.home), "--offline"],
            env=self.env.subprocess_env(),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertTrue((ff_prof / "chrome" / "userChrome.css").exists())
        self.assertTrue((ff_prof / "user.js").exists())

    @e2e_test(tier=1, features=["F-R2-06"])
    def test_t1_f_r2_06_04_native_zen_and_native_firefox_detection(self) -> None:
        inst = REPO_ROOT / "zen-custom" / "install_zen.py"
        self.assertTrue(inst.exists(), f"Missing {inst}")
        # Case A: native ~/.zen
        zen_native = self.env.create_synthetic_zen_profile("native", "native.default")
        p1 = subprocess.run(
            [sys.executable, str(inst), "--home", str(self.env.home), "--offline"],
            env=self.env.subprocess_env(),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(p1.returncode, 0, p1.stderr + p1.stdout)
        self.assertTrue((zen_native / "chrome" / "userChrome.css").exists())

        # Case B: separate home with native ~/.mozilla/firefox
        home_b = self.env.root / "home_b"
        ff_base = home_b / ".mozilla" / "firefox"
        ff_prof = ff_base / "nat_ff.default"
        ff_prof.mkdir(parents=True)
        (ff_base / "profiles.ini").write_text(
            "[Profile0]\nName=default\nIsRelative=1\nPath=nat_ff.default\nDefault=1\n",
            encoding="utf-8",
        )
        p2 = subprocess.run(
            [sys.executable, str(inst), "--home", str(home_b), "--offline"],
            env=self.env.subprocess_env({"HOME": str(home_b)}),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(p2.returncode, 0, p2.stderr + p2.stdout)
        self.assertTrue((ff_prof / "chrome" / "userChrome.css").exists())

    @e2e_test(tier=1, features=["F-R2-06"])
    def test_t1_f_r2_06_05_dry_run_and_two_run_idempotency(self) -> None:
        inst = REPO_ROOT / "zen-custom" / "install_zen.py"
        self.assertTrue(inst.exists(), f"Missing {inst}")
        prof = self.env.root / "idem_prof"
        prof.mkdir(parents=True)
        dry = subprocess.run(
            [sys.executable, str(inst), "--profile-dir", str(prof), "--dry-run"],
            env=self.env.subprocess_env(),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(dry.returncode, 0, dry.stderr + dry.stdout)
        self.assertFalse((prof / "user.js").exists())

        r1 = subprocess.run(
            [sys.executable, str(inst), "--profile-dir", str(prof), "--offline"],
            env=self.env.subprocess_env(),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(r1.returncode, 0, r1.stderr + r1.stdout)
        snap1 = (prof / "user.js").read_text(encoding="utf-8")

        r2 = subprocess.run(
            [sys.executable, str(inst), "--profile-dir", str(prof), "--offline"],
            env=self.env.subprocess_env(),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(r2.returncode, 0, r2.stderr + r2.stdout)
        snap2 = (prof / "user.js").read_text(encoding="utf-8")
        self.assertEqual(snap1, snap2)
        profs = self.env.read_settings().get("deployed_browser_profiles", [])
        self.assertEqual(profs.count(str(prof.resolve())), 1)


if __name__ == "__main__":
    unittest.main()
