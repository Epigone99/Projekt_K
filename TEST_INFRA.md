# Project_K — E2E Test Infrastructure & 4-Tier Specification

## Test Philosophy

Project_K is verified via an **independent, opaque-box, 4-tier End-to-End (E2E) test suite** located under `tests/e2e/` and derived strictly from `ORIGINAL_REQUEST.md` and `PROJECT.md` (`§ Feature Inventory`, `§ Interface Contracts`, `§ Acceptance Criteria`).

Core testing principles:
1. **Strict Host & Personal Cloud Isolation**: Every test executes inside an ephemeral `tempfile.TemporaryDirectory()` (`IsolatedProjectKEnv`) with `HOME`, `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_CACHE_HOME`, all `PROJECT_K_*` environment overrides, an isolated `RCLONE_CONFIG` (`type = alias`), `PROJECT_K_SKIP_FUSERMOUNT=1`, and `PROJECT_K_DRY_RUN=1` (unless a test explicitly validates live-reload hooks against a local stub binary in temp `PATH`). Real `~/GoogleDrive`, `gdrive:`, `~/.config`, `~/.local/bin/pkctl`, active Zen/Firefox profiles, and repository-tracked files (`config/`, `overlay-os/`, `zen-custom/`, `app/`, `pkctl`, `install.sh`) are snapshotted before and after every test by `HostPollutionGuard` and MUST remain 100% unmodified.
2. **Pure Python 3 Stdlib `unittest` + Verified Host Validators**: Built exclusively on Python 3 stdlib (`unittest`, `http.server`, `tempfile`, `subprocess`, `ast`, `py_compile`, `json`, `zipfile`, `configparser`) plus installed host validators (`tinycss2`, `html5lib`, `bs4`, `node`, `bash -n`, `rclone`, headless `Gtk.CssProvider` / `cairo.ImageSurface` / unmapped `Gtk.Window` + `Vte.Terminal`). Requires **zero** `pytest`, **zero** `xvfb-run`, **zero** blocking `Gtk.main()`, and **zero** network access.
3. **Zero Fake-Pass Integrity**:
   - No `@unittest.skip`, `@unittest.skipIf`, or `self.skipTest()` to hide unimplemented features.
   - No bare `except: pass` or exception swallowing.
   - No reimplementation of product logic inside test assertions.
   - No mocking away the System Under Test (`ThemeEngine`, `StorageEngine`, `ProjectKAIAgent`, `ProjectKWindow`, `pkctl`, `pk-hud.py`, `install_zen.py`, `install.sh`). Only external network/compositor boundaries (`LocalAIMockServer`, local `ssh`/`hyprctl`/`pkill`/`efibootmgr` temp `PATH` shims, `Gtk.main` non-blocking guard) are locally hosted.
   - Unimplemented `M1`–`M5` features MUST fail honestly when executed.

## Feature Inventory

All **31 authoritative features** (`F-R1-01` .. `F-R4-06`) from `PROJECT.md` are registered in `tests/e2e/registry.py` (`FEATURE_CATALOG`) and covered across Tiers 1–4:

| Feature ID | Component / Capability | Tier 1 (>=5) | Tier 2 (>=5) | Tier 3 (Pairwise) | Tier 4 (Scenarios) |
|---|---|---:|---:|---|---|
| `F-R1-01` | Hyprland zero-bar config (`overlay-os/hyprland.conf`) | 5 | 5 | `T3-10`, `T3-26`, `T3-31` | `S12` |
| `F-R1-02` | Hyprland dynamic theme colors (`hyprland-colors.conf`) | 5 | 5 | `T3-01` | `S02`, `S12` |
| `F-R1-03` | Password lockscreen (`overlay-os/lock/`) | 5 | 5 | `T3-03`, `T3-31` | `S02`, `S12` |
| `F-R1-04` | Kitty integration & theming (`overlay-os/kitty/kitty.conf`) | 5 | 5 | `T3-02`, `T3-31` | `S02`, `S12` |
| `F-R1-05` | Wofi integration & theming (`overlay-os/wofi/`) | 5 | 5 | `T3-02`, `T3-31` | `S02`, `S12` |
| `F-R1-06` | Ephemeral Cyberpunk HUD (`overlay-os/hud/pk-hud.py`) | 5 | 5 | `T3-04`, `T3-10`, `T3-11`, `T3-12` | `S10`, `S11`, `S16` |
| `F-R1-07` | Optional disableable LoL HUD action (`hud.lol_*`) | 5 | 5 | `T3-10`, `T3-11`, `T3-17` | `S11` |
| `F-R1-08` | Unified Theme Engine (`app/theme_engine.py`) | 5 | 5 | `T3-01`..`T3-04`, `T3-13`, `T3-16` | `S02`, `S10` |
| `F-R1-09` | Cross-component theme propagation | 5 | 5 | `T3-01`, `T3-03`..`T3-06` | `S02`, `S06`, `S10`, `S16` |
| `F-R2-01` | Browser theme sync (`zen-custom/theme-vars.css`) | 5 | 5 | `T3-05`, `T3-06`, `T3-32` | `S02`, `S03` |
| `F-R2-02` | Auto-hidden zero-bar `userChrome.css` | 5 | 5 | `T3-05`, `T3-09` | `S03`, `S04` |
| `F-R2-03` | Browser RAM/speed/privacy `user.js` | 5 | 5 | `T3-08` | `S03`, `S04` |
| `F-R2-04` | Automated uBlock Origin integration | 5 | 5 | `T3-08`, `T3-09` | `S03`, `S04` |
| `F-R2-05` | Dynamic Cyberpunk `startpage/index.html` + `startpage-data.js` | 5 | 5 | `T3-07`, `T3-32` | `S03`, `S16` |
| `F-R2-06` | Zen Browser profile setup & Firefox fallback (`install_zen.py`) | 5 | 5 | `T3-06`, `T3-08`, `T3-09`, `T3-27` | `S03`, `S04` |
| `F-R3-01` | Central App GTK3 + VTE + Cairo RGBA (`app/main.py`) | 5 | 5 | `T3-13`..`T3-15`, `T3-18` | `S06`, `S16` |
| `F-R3-02` | 1px resizable `hpaned`/`vpaned` | 5 | 5 | `T3-14`, `T3-15` | `S06`, `S15` |
| `F-R3-03` | Fullscreen `□` / `F11` toggle | 5 | 5 | `T3-15` | `S06` |
| `F-R3-04` | Dedicated Settings menu `⚙` | 5 | 5 | `T3-16`, `T3-17` | `S07`, `S08`, `S11` |
| `F-R3-05` | Pinned left column (folders & files) | 5 | 5 | `T3-07`, `T3-18`, `T3-21` | `S07`, `S15`, `S16` |
| `F-R3-06` | Persistent "Ouvrir avec ▸" & "Toujours ouvrir avec ▸" | 5 | 5 | `T3-18`, `T3-19` | `S07`, `S16` |
| `F-R3-07` | Hybrid Cloud storage (`app/storage_engine.py`) | 5 | 5 | `T3-07`, `T3-17`, `T3-20`..`T3-22`, `T3-28` | `S05`, `S13`, `S16` |
| `F-R3-08` | AI Agent (`app/ai_agent.py`) & configurable `network_targets` | 5 | 5 | `T3-11`, `T3-12`, `T3-16`, `T3-22`..`T3-24`, `T3-32` | `S08`, `S09`, `S10`, `S16` |
| `F-R3-09` | Master CLI `pkctl` | 5 | 5 | `T3-12`, `T3-13`, `T3-19`..`T3-23`, `T3-25`, `T3-29` | `S01`, `S02`, `S05`, `S08`, `S09`, `S15`, `S16` |
| `F-R3-10` | Config schema & atomic concurrency safety | 5 | 5 | `T3-14`, `T3-19`, `T3-20`, `T3-24`, `T3-28` | `S05`, `S07`, `S09`, `S13`, `S15` |
| `F-R4-01` | Idempotent CLI & `.desktop` entry install | 5 | 5 | `T3-25`, `T3-30` | `S01`, `S14` |
| `F-R4-02` | Modular & full installer flags | 5 | 5 | `T3-25`..`T3-27`, `T3-29` | `S01`, `S13`, `S14` |
| `F-R4-03` | Overlay & Zen deployment in `install.sh` | 5 | 5 | `T3-26`, `T3-27`, `T3-30` | `S01`, `S14` |
| `F-R4-04` | Multi-machine config & sync bootstrap | 5 | 5 | `T3-28` | `S13` |
| `F-R4-05` | Ubuntu 26.04 LTS dependency check | 5 | 5 | `T3-29` | `S01` |
| `F-R4-06` | Isolated `$HOME` end-to-end verification | 5 | 5 | `T3-30` | `S01`, `S14` |

## Test Architecture

### Layout Under `tests/e2e/`

- `tests/e2e/__init__.py` — Package marker.
- `tests/e2e/registry.py` — Authoritative 31-feature `FEATURE_CATALOG`, `@e2e_test(tier, features, scenario_id=None)` decorator, and `collect_e2e_tests(suite)`.
- `tests/e2e/isolation.py` — `REPO_ROOT`, `REAL_HOME`, `REAL_RCLONE_BIN`, `HostPollutionGuard`, `IsolatedProjectKEnv`, `IsolatedProjectKTestCase`, `LocalAIMockServer`, `HeadlessGtkHelper`, `StaticValidators`.
- `tests/e2e/run_e2e.py` — CLI runner supporting `--tier <1|2|3|4|all>`, `--all`, `--feature <ID>`, `--list`, `--count`, `--verify-infra`, `--json`, `--failfast`, `-v`.
- `tests/e2e/test_infra_selfcheck.py` — Harness and isolation self-tests executed by `--verify-infra`.
- `tests/e2e/test_tier1_r1_r2.py` — 75 Tier 1 tests for `F-R1-01`..`F-R1-09` & `F-R2-01`..`F-R2-06`.
- `tests/e2e/test_tier1_r3_r4.py` — 80 Tier 1 tests for `F-R3-01`..`F-R3-10` & `F-R4-01`..`F-R4-06`.
- `tests/e2e/test_tier2_r1_r2.py` — 75 Tier 2 boundary/corner-case tests for `F-R1-01`..`F-R1-09` & `F-R2-01`..`F-R2-06`.
- `tests/e2e/test_tier2_r3_r4.py` — 80 Tier 2 boundary/corner-case tests for `F-R3-01`..`F-R3-10` & `F-R4-01`..`F-R4-06`.
- `tests/e2e/test_tier3_combinations.py` — 32 Tier 3 pairwise combination tests (`T3-01`..`T3-32`).
- `tests/e2e/test_tier4_scenarios.py` — 16 Tier 4 real-world end-to-end scenarios (`S01`..`S16`).

### Isolation Environment Variables

| Variable | Isolated Value |
|---|---|
| `HOME` | `<tmp_root>/home` |
| `XDG_CONFIG_HOME` | `<tmp_root>/home/.config` |
| `XDG_DATA_HOME` | `<tmp_root>/home/.local/share` |
| `XDG_CACHE_HOME` | `<tmp_root>/home/.cache` |
| `PROJECT_K_CONFIG_PATH` | `<tmp_root>/config/settings.json` |
| `PROJECT_K_STATE_PATH` | `<tmp_root>/config/storage_state.json` |
| `PROJECT_K_THEMES_DIR` | `<tmp_root>/config/themes` |
| `PROJECT_K_EXPORT_ROOT` | `<tmp_root>/export_root` |
| `PROJECT_K_VAULT_DIR` | `<tmp_root>/vault` |
| `PROJECT_K_GDRIVE_DIR` | `<tmp_root>/gdrive` |
| `PROJECT_K_COMPARTMENTS_ROOT` | `<tmp_root>/compartments` |
| `RCLONE_CONFIG` | `<tmp_root>/rclone.conf` (`[gdrive]` `type = alias`) |
| `PROJECT_K_SKIP_FUSERMOUNT` | `"1"` |
| `PROJECT_K_DRY_RUN` | `"1"` |

Host secrets and compositor variables (`GEMINI_API_KEY`, `GOOGLE_API_KEY`, `OPENAI_API_KEY`, `HYPRLAND_INSTANCE_SIGNATURE`) are cleared on environment entry.

### Runner CLI Commands

```bash
python3 tests/e2e/run_e2e.py --verify-infra --json
python3 tests/e2e/run_e2e.py --list --json
python3 tests/e2e/run_e2e.py --count
python3 tests/e2e/run_e2e.py --tier 1 --json
python3 tests/e2e/run_e2e.py --tier 2 --json
python3 tests/e2e/run_e2e.py --tier 3 --json
python3 tests/e2e/run_e2e.py --tier 4 --json
python3 tests/e2e/run_e2e.py --all --json
python3 tests/e2e/run_e2e.py --tier 1 --feature F-R1-08 --json
```

## Real-World Application Scenarios (Tier 4)

All 16 multi-step user workflows in `tests/e2e/test_tier4_scenarios.py` span all 31 features:

- `S01` (`F-R4-01`, `F-R4-02`, `F-R4-03`, `F-R4-05`, `F-R4-06`, `F-R3-09`): Fresh workstation `--check` preflight, double idempotent `--full` install in isolated `$HOME`, and installed `pkctl diag --json` & `status --json`.
- `S02` (`F-R1-08`, `F-R1-09`, `F-R1-02`, `F-R1-03`, `F-R1-04`, `F-R1-05`, `F-R2-01`, `F-R3-09`): Live theme & opacity cycle (`monochrome-wireframe` -> `stealth-glass` -> `neon-hud`) across all 4 bricks + registered browser profile.
- `S03` (`F-R2-06`, `F-R2-02`, `F-R2-03`, `F-R2-04`, `F-R2-05`, `F-R2-01`): Zen Browser Flatpak deployment (copy-sync, auto-hide `userChrome.css`, optimized `user.js`, automated uBlock Origin, dynamic `startpage/index.html` + `startpage-data.js`).
- `S04` (`F-R2-06`, `F-R2-02`, `F-R2-03`, `F-R2-04`, `F-R4-03`): Firefox fallback deployment when Zen is absent, including smart Hyprland browser launch fallback.
- `S05` (`F-R3-07`, `F-R3-09`, `F-R3-10`): Complete hybrid vault lifecycle (Master Password init, fail-closed when locked, `local` -> `synced` -> `cloud` AEAD `PKENC2:` encryption + isolated Rclone `type = alias` sync, zero plaintext leak, unlock & restore to `local`).
- `S06` (`F-R3-01`, `F-R3-02`, `F-R3-03`, `F-R1-09`): Headless Central App (`ProjectKWindow`) Cairo RGBA + VTE lifecycle, divider persistence, fullscreen toggle (`□`/`F11`), and external theme reload.
- `S07` (`F-R3-05`, `F-R3-06`, `F-R3-04`, `F-R3-10`): Editable left-column pins (dirs & files) + persistent `"Ouvrir avec ▸"` / `"Toujours ouvrir avec ▸"` per-file and per-extension associations across restarts.
- `S08` (`F-R3-08`, `F-R3-04`, `F-R3-09`): Multi-provider AI routing (`gemini`, `ollama`, `openai`) verified via `LocalAIMockServer` + Settings/CLI persistence.
- `S09` (`F-R3-08`, `F-R3-09`, `F-R3-10`): AI critical command & configurable `network_targets` (SSH/LAN) workflow with persistent ID-scoped `pending_confirmations` (`cancel` vs `confirm` across CLI invocations).
- `S10` (`F-R1-06`, `F-R1-08`, `F-R1-09`, `F-R3-08`): Ephemeral Cyberpunk HUD (`pk-hud.py` executable, `--dump-json` telemetry, launcher entries, theme sync, inline AI prompt).
- `S11` (`F-R1-07`, `F-R1-06`, `F-R3-04`): Optional disableable LoL fast-switch action (disabled by default/toggle, enabled via config, blocked until explicit confirmation, dry-run/stub safe).
- `S12` (`F-R1-01`, `F-R1-02`, `F-R1-03`, `F-R1-04`, `F-R1-05`): Full Hyprland zero-bar overlay & password lockscreen deployment and structural/syntax verification (`hyprland.conf >=0.45`, `hyprlock.conf`, `lock.sh`, `kitty.conf`, `wofi`).
- `S13` (`F-R4-04`, `F-R4-02`, `F-R3-10`, `F-R3-07`): Multi-machine config sync bootstrap (`--sync`) preserving user settings & encrypted vault interoperability across machines.
- `S14` (`F-R4-02`, `F-R4-01`, `F-R4-03`, `F-R4-06`): Modular install (`--module core|overlay|zen`), `--dry-run` non-mutation check, and self-healing `--full` repair after deleted deployment artifact.
- `S15` (`F-R3-10`, `F-R3-02`, `F-R3-05`, `F-R3-09`): Concurrent multi-writer stress on `settings.json` & `storage_state.json` (ThemeEngine + StorageEngine + AI + paned positions) verifying zero lost updates.
- `S16` (`F-R1-06`, `F-R1-09`, `F-R2-05`, `F-R3-01`, `F-R3-05`, `F-R3-06`, `F-R3-07`, `F-R3-08`, `F-R3-09`): Integrated daily-driver workflow spanning all 4 bricks end-to-end with zero host/cloud pollution.

## Coverage Thresholds

The E2E suite enforces the following minimum quantitative and quality gates via `run_e2e.py --list` and `run_e2e.py --verify-infra`:

- **Total Features Covered**: `31 / 31` (`F-R1-01` .. `F-R4-06`)
- **Tier 1 (Feature Coverage)**: `>= 155` tests (`>= 5` tests per feature across all 31 features)
- **Tier 2 (Boundary & Corner Cases)**: `>= 155` tests (`>= 5` tests per feature across all 31 features)
- **Tier 3 (Pairwise Cross-Feature Combinations)**: `>= 31` tests (`32` implemented, `>= 1` per feature across all 31 features)
- **Tier 4 (Real-World Application Scenarios)**: `>= 16` scenarios (`16` implemented, `>= 1` per feature across all 31 features)
- **Pass Criteria**: Exit code `0` requires `failures == 0`, `errors == 0`, `skipped == 0`, `total > 0`, and `host_pollution_clean == True`.
