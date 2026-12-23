# Project: Project_K

## Architecture

Project_K is an ultra-lightweight, keyboard-driven Arch Linux & Ubuntu 26.04 LTS desktop overlay, custom Zen Browser environment, 13-application standalone GTK3/Cairo/VTE/GStreamer software suite (`app/`), native AES-256-GCM password vault with Firefox/Zen WebExtension bridge, and multi-machine / Live USB installer, unified under a synchronized 5-theme engine (`monochrome-wireframe` default, `stealth-glass`, `neon-hud`, `crimson-ember`, `obsidian-slate`).

### Component & Data Flow
1. **Configuration & Engines (`config/`, `app/theme_engine.py`, `app/storage_engine.py`, `app/ai_agent.py`)**:
   - `config/settings.json` is the central JSON configuration (with atomic read-merge-write persistence and environment/constructor path overrides for strict host isolation).
   - `ThemeEngine` loads `config/themes/*.json`, generates GTK3 CSS for `app/main.py` and `overlay-os/hud/pk-hud.py`, and exports theme artifacts to `overlay-os/` (`kitty/kitty.conf`, `wofi/style.css`, `hyprland-colors.conf`, `lock/hyprlock-colors.conf`, `hud/hud-theme.css`) and `zen-custom/` (`theme-vars.css`, `startpage/startpage-data.js`, plus syncing registered deployed browser profiles).
   - `StorageEngine` manages pinned compartments (`compartments`), per-file and per-extension openers (`file_openers`), `LOCAL` / `SYNC` / `CLOUD` file states (`config/storage_state.json`), `cryptography` AEAD Master Password encryption (`.pkvault`), and Rclone (`~/.local/bin/rclone`) remote sync.
   - `ProjectKAIAgent` routes prompts across `gemini` (default), `ollama`, and `openai` providers, executes Local/Cloud file tools, OS configuration tools, and configurable SSH/LAN `network_targets` tools, and enforces persistent ID-scoped confirmation before any critical action.
2. **Application Suite & Master CLI (`app/`, `pkctl`, `native/pkctl-fast.rs`)**:
   - `app/pk_hub.py` (`pkctl hub` / `Super+H`) provides the central launcher across all 13 standalone GTK3/Cairo applications:
     - `app/main.py` (`pkctl app`): Hybrid Local/Sync/Cloud file manager, embedded VTE terminal, history/breadcrumbs/sort, inline AI bar, Settings `⚙`.
     - `app/pk_vault.py` + `app/pk_vault_bridge.py` + `app/vault-extension/` (`pkctl vault`, `pkctl vault-bridge`): Standalone AES-256-GCM `.pkv` password & TOTP 2FA vault (with `.kdbx` KeePass migration/compatibility) and authenticated IPC/Native-Messaging bridge for Zen Browser & Firefox.
     - `app/pk_term.py` (`pkctl term`): Multi-tab VTE terminal synchronized with the active theme.
     - `app/pk_perf.py` (`pkctl perf`): Real-time CPU/RAM/Network/Disk telemetry & hierarchical process manager.
     - `app/pk_notes.py` (`pkctl notes`): Markdown notes & interactive task checklists.
     - `app/pk_kanban.py` (`pkctl kanban`): Multi-project 3-column Kanban board.
     - `app/pk_clock.py` (`pkctl clock` / `calendar`): Monthly agenda with per-day memos, Cairo Pomodoro, timers & stopwatch.
     - `app/pk_devtools.py` (`pkctl devtools`): JSON formatter, Base64/URL/Hex, local JWT decoder, SHA/MD5/UUID, Regex & unified Diff.
     - `app/pk_nettools.py` (`pkctl nettools`): Interfaces, listening ports, Cairo Ping chart, DNS resolver, TCP scanner & SSH targets.
     - `app/pk_calc.py` (`pkctl calc`): Scientific expression evaluator, Programmer mode (`DEC`/`HEX`/`BIN`/`OCT`) & unit converter.
     - `app/pk_color.py` (`pkctl color`): RGB/HEX picker, WCAG AA/AAA contrast checker, color harmonies & CSS/Hyprland export.
     - `app/pk_media.py` (`pkctl media` / `music`): Native GStreamer 1.0 audio player with Cairo waveform seekbar.
     - `app/pk_archive.py` (`pkctl archive`): ZipSlip-safe `.zip` / `.tar.gz` / `.tar.xz` inspector, extractor & creator.
   - `pkctl` (and `< 5 ms` native Rust dispatcher `native/bin/pkctl-fast`) exposes subcommands for every app, overlay tool, `status`, `diag`/`doctor`, `theme`, `opacity`, `mode`, `config`, `storage`, `ai`, and `--json`.
3. **OS Overlay (`overlay-os/`)**:
   - Hyprland Lua (`hyprland.lua` for Hyprland >= 0.55 on Arch) & hyprlang (`hyprland.conf`) configurations, top status/workspace bar (`overlay-os/bar/pk-bar.py` with Hub, clickable Agenda clock & Perf RAM badge), `kitty`, `wofi`, password-protected lockscreen (`overlay-os/lock/`), Settings/Welcome overlays (`normal` & `server` modes), Neovim (`overlay-os/nvim/`), and standalone GTK3/Cairo HUD (`overlay-os/hud/pk-hud.py`) exposing telemetry, system toggles, full 13-app launcher, inline AI prompt, and optional disableable LoL action with confirmation.
4. **Custom Browser (`zen-custom/`)**:
   - Auto-hidden zero-bar `userChrome.css`, performance/privacy/homepage `user.js`, theme-synced `theme-vars.css`, dynamic Cyberpunk `startpage/index.html` + `startpage-data.js`, synced user Zen profile (`zen-custom/user-profile/`), automated uBlock Origin + `pk-vault@project-k.local.xpi` + Native Messaging host provisioning via `zen-custom/install_zen.py`.
5. **Installers & Live USB (`install.sh`, `install/arch/bootstrap-arch.sh`, `install/usb/live-test.sh`)**:
   - Idempotent deployment (`--full`, `--module`, `--home`, `--prefix`, `--dry-run`, `--check`, `--sync`, `--install-deps`) deploying `.desktop` launchers for the full 13-app suite, overlay configs, Zen profile + Vault extension, Arch Linux bootstrap, and interactive RAM-only Arch Live USB wizard.

## Feature Inventory

| # | Feature | Description | Milestone | Source |
|---|---------|-------------|-----------|--------|
| F-R1-01 | Hyprland zero-bar config | Complete `overlay-os/hyprland.conf` (>=0.45 `shadow {}`, portable paths, `input`, `misc`, `exec-once`, window/layer rules, `bindm`, WS 1-5 + move 1-5, lock bind, non-conflicting HUD `Super`/`F1` bind, smart Zen/Flatpak/Firefox launch) | M3 | survey_1, R1 |
| F-R1-02 | Hyprland dynamic theme colors | `overlay-os/hyprland-colors.conf` generated by `ThemeEngine` + safe `hyprctl reload` when active | M1, M3 | survey_1, R1 |
| F-R1-03 | Password lockscreen | `overlay-os/lock/hyprlock.conf`, `hyprlock-colors.conf`, `lock.sh` fallback, 1px wireframe theme sync | M3 | survey_1, R1 |
| F-R1-04 | Kitty integration & theming | `overlay-os/kitty/kitty.conf` with 16-color palette, remote-control/live `SIGUSR1` reload | M1, M3 | survey_1, R1 |
| F-R1-05 | Wofi integration & theming | `overlay-os/wofi/style.css` + `overlay-os/wofi/config` with full container transparency & theme highlights | M1, M3 | survey_1, R1 |
| F-R1-06 | Ephemeral Cyberpunk HUD | Executable `overlay-os/hud/pk-hud.py` (`chmod +x`), transparent overlay, time/battery/Wi-Fi/sound, launcher (`wofi`/`lymusic`/`kitty`/`zen`/`pkctl`/`lock`), inline AI prompt, `--dry-run`/`--dump-json`/`--self-test` | M3 | survey_1, R1 |
| F-R1-07 | Optional disableable LoL HUD action | Documented config toggle (`hud.lol_*` in `settings.json`) + explicit confirmation dialog/gate before `efibootmgr --bootnext` or Moonlight stream | M1, M3 | survey_1, R1 |
| F-R1-08 | Unified Theme Engine | `monochrome-wireframe` (default), `stealth-glass`, `neon-hud` with empty-themes fallback, theme-derived RGB highlights, path isolation | M1 | survey_1, R1 |
| F-R1-09 | Cross-component theme propagation | Live sync across `app/main.py` (settings mtime watch), `overlay-os/`, and `zen-custom/` (including registered browser profiles) | M1, M2 | survey_1, R1 |
| F-R2-01 | Browser theme sync | Full CSS tokens in `zen-custom/theme-vars.css` + profile sync when theme switches | M1, M4 | survey_2, R2 |
| F-R2-02 | Auto-hidden zero-bar `userChrome.css` | Real auto-hide rules (`:hover`, `:focus-within`, Zen compact + Firefox fallback selectors) with theme transparency | M4 | survey_2, R2 |
| F-R2-03 | Browser RAM/speed/privacy `user.js` | Memory/cache/telemetry prefs, transparency, `browser.startup.homepage`, Zen compact prefs, `extensions.autoDisableScopes=0` | M4 | survey_2, R2 |
| F-R2-04 | Automated uBlock Origin integration | `uBlock0@raymondhill.net` via `policies.json` + local/cached/optional-download XPI into `<profile>/extensions/`, offline-testable | M4 | survey_2, R2 |
| F-R2-05 | Dynamic Cyberpunk `startpage/index.html` | Reads `../theme-vars.css` and `startpage-data.js` (compartments, storage mode, active theme, interactive AI UI); zero hardcoded `/home/faceless` paths | M1, M4 | survey_2, R2 |
| F-R2-06 | Zen Browser profile setup & Firefox fallback | `zen-custom/install_zen.py` detecting native/Flatpak Zen (`app.zen_browser.zen`) with Firefox fallback (native/Snap/Flatpak), copy-sync for sandbox compatibility, `--profile-dir`/`--home`/`--dry-run` | M4 | survey_2, R2 |
| F-R3-01 | Central App GTK3 + VTE + Cairo RGBA | Frameless transparent window, embedded `Vte.Terminal` (no extra ScrolledWindow), bidirectional cwd sync | M2 | survey_3, R3 |
| F-R3-02 | 1px resizable `hpaned`/`vpaned` | Persisted divider positions with atomic read-merge-write (no lost-update race) | M2 | survey_3, R3 |
| F-R3-03 | Fullscreen `□` / `F11` | Button, `F11`, and topbar double-click fullscreen toggle | M2 | survey_3, R3 |
| F-R3-04 | Dedicated Settings menu `⚙` | Scrollable/wrapping Settings overlay covering theme, opacity, pins, dynamic AI provider/model/URLs, network targets, HUD/LoL toggles, Master Password, Rclone | M2 | survey_3, R3 |
| F-R3-05 | Pinned left column (folders/files) | Right-click editable & persistent pins, accurate missing-path handling, file-vs-dir validation | M1, M2 | survey_3, R3 |
| F-R3-06 | Persistent "Ouvrir avec ▸" & "Toujours ouvrir avec ▸" | Per-file AND per-extension opener persistence, accurate binary/text labeling, `shlex.split` multi-arg execution | M1, M2 | survey_3, R3 |
| F-R3-07 | Hybrid Cloud storage (`storage_engine.py`) | `LOCAL`/`SYNC`/`CLOUD` via Rclone (`~/.local/bin/rclone`, `gdrive:`, `~/GoogleDrive`), `cryptography` AEAD Master Password encryption (fail-closed), no plaintext mirror leaks, exit-code checks, rename/delete sync, full test isolation | M1 | survey_3, R3 |
| F-R3-08 | AI Agent (`ai_agent.py`) & network targets | Gemini default + Ollama + OpenAI providers, Local/Cloud file tools, OS config tools, configurable SSH/LAN `network_targets` tools, mandatory persistent ID-scoped confirmation | M1, M2 | survey_3, R3 |
| F-R3-09 | Master CLI `pkctl` | `app`, `status`, `diag`/`doctor`, `theme`, `opacity`, `mode`, `config`, `storage`, `ai`, `--json`, proper exit codes | M2 | survey_3, R3 |
| F-R3-10 | Config schema & concurrency safety | Reconciled `config/settings.json` & `config/storage_state.json`, atomic read-merge-write helpers | M1 | survey_3, R3 |
| F-R4-01 | Idempotent CLI & desktop entry install | `~/.local/bin/pkctl` symlink + quoted `.desktop` entry | M5 | survey_2, R4 |
| F-R4-02 | Modular & full installer flags | `--full`, `--module <core\|app\|overlay\|zen\|sync>`, `--home`, `--prefix`, `--dry-run`, `--check`, `--sync`, `--install-deps`, `--help` | M5 | survey_2, R4 |
| F-R4-03 | Overlay & Zen deployment in `install.sh` | Idempotent deployment of `overlay-os/` configs (portable `~/.config/` paths) and `zen-custom/` via `install_zen.py` | M5 | survey_2, R4 |
| F-R4-04 | Multi-machine config & sync bootstrap | Portable template bootstrap & non-destructive config sync workflow | M5 | survey_2, R4 |
| F-R4-05 | Ubuntu 26.04 LTS dependency check | Non-mutating check of GTK3/VTE/Cairo, Python packages, `kitty`, `wofi`, `rclone`, `hyprland`/`zen`/`firefox` | M5 | survey_2, R4 |
| F-R4-06 | Isolated `$HOME` end-to-end verification | Non-mutating `--check` test path + idempotent 2-run verification in temp `$HOME` | M5 | survey_2, R4 |

## Milestones

| # | Name | Scope | Dependencies | Status |
|---|------|-------|--------------|--------|
| M1 | Core Engines & Central Config (`config/`, `theme_engine.py`, `storage_engine.py`, `ai_agent.py`) | Reconcile `config/settings.json` & `storage_state.json`; atomic read-merge-write; path/env isolation; `ThemeEngine` exports (incl. lock, HUD, `startpage-data.js`, profile sync, safe reloads); `StorageEngine` AEAD encryption & Rclone sync fixes + per-file openers; `ProjectKAIAgent` OpenAI + SSH/LAN `network_targets` + persistent ID confirmations; `tests/test_core_engines.py` | none | DONE |
| M2 | Central App (`app/main.py`) & Master CLI (`pkctl`) | Fix `app/main.py` settings race, pins/openers bugs, Settings `⚙` scroll/wrap/AI/network/HUD UI, external theme watch, non-mutating `--check`/`--self-test`; expand `pkctl` (`diag`, `config`, `storage`, `ai`, `--json`, exit codes); `tests/test_app_and_pkctl.py` | M1 | IN_PROGRESS |
| M3 | OS Overlay, HUD & Lockscreen (`overlay-os/`) | Modernize `hyprland.conf` (>=0.45, portable, zero-bar, binds, rules); complete `kitty.conf` & `wofi/` (`style.css`, `config`); create `overlay-os/lock/` (`hyprlock.conf`, `hyprlock-colors.conf`, `lock.sh`); create executable `overlay-os/hud/pk-hud.py` (telemetry, launcher, AI, optional disableable LoL with confirmation, `--dry-run`/`--self-test`); `tests/test_overlay_os.py` | M1 | PLANNED |
| M4 | Custom Zen Browser (`zen-custom/`) | Real zero-bar auto-hide `userChrome.css`; expanded `user.js`; dynamic `startpage/index.html` + `startpage-data.js`; automated uBlock Origin provisioning; `zen-custom/install_zen.py` (Zen native/Flatpak + Firefox fallback + `--profile-dir`/`--dry-run`); `tests/test_zen_custom.py` | M1 | PLANNED |
| M5 | Multi-Machine Installer (`install.sh`) | Consolidate `install.sh` (`--full`, `--module`, `--home`, `--prefix`, `--dry-run`, `--check`, `--sync`, `--install-deps`), deploy all 4 bricks idempotently without host mutation; `tests/test_install_sh.py` | M1, M2, M3, M4 | PLANNED |
| E2E | E2E Testing Track | Design & implement independent opaque-box 4-tier E2E suite under `tests/e2e/` + `TEST_INFRA.md` + `TEST_READY.md` strictly isolated from host & personal cloud | none (parallel with M1–M5) | PLANNED |
| M6 | Final Milestone (E2E Pass & Tier 5 Hardening) | Phase 1: run Tiers 1→2→3→4 sequentially until 100% pass; Phase 2: white-box Tier 5 Challenger adversarial coverage hardening loop | M5, E2E (`TEST_READY.md`) | PLANNED |

## Interface Contracts

### 1. Isolation & Environment Variables (`app/` & `pkctl` & `install.sh`)
All core engines (`ThemeEngine`, `StorageEngine`, `ProjectKAIAgent`), `pkctl`, `pk-hud.py`, and `install_zen.py` MUST honor both explicit constructor kwargs AND the following environment overrides so tests & isolated runs never touch host `$HOME`, `~/GoogleDrive`, `gdrive:`, or repo files:
- `PROJECT_K_CONFIG_PATH`: overrides `config/settings.json` path
- `PROJECT_K_STATE_PATH`: overrides `config/storage_state.json` path
- `PROJECT_K_THEMES_DIR`: overrides `config/themes/` directory
- `PROJECT_K_EXPORT_ROOT`: overrides target root for `ThemeEngine.export_system_configs()` (defaults to `PROJECT_ROOT`)
- `PROJECT_K_VAULT_DIR`: overrides `~/.local/share/project_k/cloud_vault`
- `PROJECT_K_GDRIVE_DIR`: overrides `~/GoogleDrive`
- `PROJECT_K_COMPARTMENTS_ROOT`: overrides default `~/Project_K_Data`
- `RCLONE_CONFIG`: standard Rclone config path override (used with temp `type = alias` remote in tests)
- `PROJECT_K_SKIP_FUSERMOUNT=1` (or `enable_mount_cleanup=False`): skips `fusermount -uz` on `gdrive_dir`
- `PROJECT_K_DRY_RUN=1`: disables live `hyprctl reload`, `pkill -USR1 kitty`, and host mount/process side effects

### 2. Central Config Schema (`config/settings.json`)
Atomic read-merge-write helper shared by `ThemeEngine`, `StorageEngine`, `ProjectKAIAgent`, and `ProjectKWindow` (reloading latest JSON under a file lock before updating owned keys):
- `active_theme`: `"monochrome-wireframe"` | `"stealth-glass"` | `"neon-hud"`
- `window_opacity`: `float` (`0.15`–`1.0`, default `0.78`)
- `compartments_root`: `str` (supports `~` expansion)
- `compartments`: list of `{"id": str, "name": str, "path": str, "is_file": bool}`
- `file_openers`: `{"default_text": str, "extensions": {ext: cmd}, "files": {abs_or_rel_path: cmd}}`
- `cloud_backend`: `{"rclone_bin": str, "rclone_remote": str, "gdrive_mount_dir": str, "remote_vault_dir": str}`
- `ai`: `{"provider": "gemini"|"ollama"|"openai", "api_key": str, "model": str, "ollama_url": str, "openai_base_url": str, "require_confirmation_for_critical": bool}`
- `network_targets`: `[{"id": str, "name": str, "host": str, "user": str, "port": int, "ssh_key": str, "tags": [str]}]`
- `hud`: `{"lol_fastswitch_enabled": bool, "lol_mode": "efibootmgr"|"moonlight", "lol_windows_bootnum": str, "lol_moonlight_host": str, "lol_moonlight_app": str}`
- `deployed_browser_profiles`: `[str]` (optional registered profile dirs synced by `ThemeEngine.export_system_configs()`)
- `hpaned_position`: `int`, `vpaned_position`: `int`, `show_hidden_files`: `bool`

### 3. `ThemeEngine` Export Targets (`app/theme_engine.py`)
`ThemeEngine.export_system_configs()` writes under `export_root` (plus any existing dirs in `deployed_browser_profiles` for `theme-vars.css` & `startpage-data.js`):
- `overlay-os/kitty/kitty.conf`
- `overlay-os/wofi/style.css`
- `overlay-os/hyprland-colors.conf`
- `overlay-os/lock/hyprlock-colors.conf`
- `overlay-os/hud/hud-theme.css`
- `zen-custom/theme-vars.css` (CSS vars: `--pk-bg-rgba`, `--pk-panel-rgba`, `--pk-fg`, `--pk-muted`, `--pk-accent`, `--pk-accent-secondary`, `--pk-border`, `--pk-danger`, `--pk-radius`)
- `zen-custom/startpage/startpage-data.js` (`window.PROJECT_K_DATA = { theme, compartments, ai, hud };`)

### 4. `StorageEngine` Encryption & Modes (`app/storage_engine.py`)
- Modes: `"local"`, `"synced"`, `"cloud"`.
- Encryption: PBKDF2-HMAC-SHA256 (`>=200000` iterations) key derivation + `cryptography` AEAD (`AESGCM` or `Fernet`) with `"PKENC2:"` header (retaining read-only legacy `"PKENC1:"` migration if needed). When `has_master_password()` is true and engine is locked, `encrypt_blob`/`decrypt_blob` MUST fail closed (raise error, never fall back to static key).
- `cloud` mode MUST NOT leave plaintext copies in `gdrive_mount_dir/Project_K/` or `remote:Project_K/`.

### 5. `ProjectKAIAgent` Tools & Confirmation (`app/ai_agent.py`)
- Providers: `"gemini"`, `"ollama"`, `"openai"`.
- Tools: Local/Cloud file operations (list, search, read/info, set mode), OS config (`theme`, `opacity`, `config`), Network targets (`list_targets`, `ping`/`ssh_exec` against configured `network_targets` only).
- Critical actions (OS shell exec, SSH remote exec, reboot/`efibootmgr`, file deletion/destructive storage ops) MUST NOT execute without explicit confirmation via persistent ID-scoped confirmation (`pending_confirmations` stored in state JSON or companion file, confirmed via `confirm <id>` / UI button, cancelled via `cancel <id>`).

### 6. CLI `pkctl` (`pkctl`)
- Commands: `app`, `status`, `diag` (`doctor`), `theme [list|set <id>]`, `opacity <0.15..1.0>`, `mode <local|synced|cloud> <path>`, `config [show|get <key>|set <key> <val>]`, `storage [sync|unlock|passwd|pins|open-with]`, `ai [prompt <text>|provider <name>|hosts|confirm <id>|cancel <id>]`.
- Global option `--json` for structured machine-readable output and non-zero exit codes on invalid arguments or failures.

## Code Layout & Write Ownership

```text
Project_k/
├── PROJECT.md                    # Orchestrator architecture & milestone index
├── TEST_INFRA.md                 # E2E Track infra spec (owned by E2E_ORCH)
├── TEST_READY.md                 # E2E Track completion signal (owned by E2E_ORCH)
├── install.sh                    # M5: Multi-machine idempotent installer & sync
├── pkctl                         # M2: Master CLI
├── config/                       # M1: settings.json, storage_state.json, themes/*.json
├── app/
│   ├── __init__.py
│   ├── theme_engine.py           # M1: Theme loading, GTK CSS, cross-component exports
│   ├── storage_engine.py         # M1: Hybrid Rclone storage, AEAD vault, pins, openers
│   ├── ai_agent.py               # M1: Multi-provider AI, network targets, confirmation gate
│   └── main.py                   # M2: GTK3 + Cairo + VTE central application
├── overlay-os/                   # M3: Hyprland, Kitty, Wofi, Lockscreen, Ephemeral HUD
│   ├── hyprland.conf
│   ├── hyprland-colors.conf
│   ├── kitty/kitty.conf
│   ├── wofi/{style.css,config}
│   ├── lock/{hyprlock.conf,hyprlock-colors.conf,lock.sh}
│   └── hud/{pk-hud.py,hud-theme.css,README.md}
├── zen-custom/                   # M4: Zen/Firefox custom browser & profile installer
│   ├── theme-vars.css
│   ├── userChrome.css
│   ├── user.js
│   ├── install_zen.py
│   └── startpage/{index.html,startpage-data.js}
└── tests/
    ├── test_core_engines.py      # M1 unit/integration tests
    ├── test_app_and_pkctl.py     # M2 unit/integration tests
    ├── test_overlay_os.py        # M3 unit/structural tests
    ├── test_zen_custom.py        # M4 isolated profile tests
    ├── test_install_sh.py        # M5 isolated installer tests
    └── e2e/                      # E2E_ORCH opaque-box 4-tier + Tier 5 tests
```
