# Tests OS sur VM — Project_K

Banc de test **QEMU/KVM + cloud-init** (aucun Vagrant requis) : VM Ubuntu jetable, dépôt copié par SSH,
contrôles exécutés dans l'invité, rapport JSON rapatrié sur l'hôte.

## Prérequis hôte (une fois)

```bash
sudo apt install qemu-system-x86 qemu-utils cloud-image-utils openssh-client curl gettext-base   # hôte Ubuntu/Debian (Arch : pacman -S qemu-full cdrtools openssh curl gettext)
sudo usermod -aG kvm "$USER"   # puis se reconnecter (accélération KVM ; /dev/kvm existe déjà ici)
```

## Lancer

```bash
tests/vm/run_vm_tests.sh                                   # Ubuntu 26.04 (repli auto 24.04), tout
tests/vm/run_vm_tests.sh --release 24.04
tests/vm/run_vm_tests.sh --stage vault_integration --stage gtk_smoke_wayland
tests/vm/run_vm_tests.sh --keep      # garde le disque : relances sans réinstaller les paquets
tests/vm/run_vm_tests.sh --shell     # laisse la VM ouverte (commande ssh affichée)
tests/vm/run_vm_tests.sh --gui       # fenêtre QEMU pour inspecter à la main
tests/vm/run_vm_tests.sh --dry-run   # affiche seulement ce qui serait exécuté
```

Rapport : `tests/vm/reports/<date>_<release>/report.json` + un `.log` par étape (ignoré par git).
Les mêmes contrôles tournent aussi **sans VM** : `tests/vm/guest_checks.sh [--stage NOM]…`
(HOME temporaire, aucune écriture dans le vrai `~/.config`).

## Étapes (`guest_checks.sh`)

| Étape | Vérifie |
|-------|---------|
| `env` | OS, noyau, GTK/VTE/cairo/cryptography |
| `deps` | `keepassxc-cli`, `kitty`, `wofi`, `rclone`, `xvfb-run` (+ Hyprland/hyprlock optionnels) |
| `install_check` / `install_dry_run` | `install.sh --check` ; `--dry-run` ne modifie pas le HOME |
| `install_idempotent` | `--full` deux fois : arborescence **et** contenu identiques, `pkctl` installé |
| `unit_tests` | les 143 tests unitaires sous Xvfb |
| `e2e_tests` | suite E2E 4 niveaux (`run_e2e.py --all`) |
| `vault_integration` | **vrai `keepassxc-cli`** : `load_all` XML ≡ CSV+ls, `move_group`, `rmgroup`, mauvais mot de passe, base+clé déplacées |
| `hud_self_test` / `lock_fallback` / `zen_installer` / `kitty_config` | HUD, repli `lock.sh`, `install_zen.py`, config Kitty valide |
| `hyprland_verify_config` | `Hyprland --verify-config` sur `overlay-os/hyprland.conf` |
| `hyprland_headless_boot` | session Hyprland headless (backend `headless`, rendu logiciel) |
| `gtk_smoke_wayland` | Vault + explorateur modal + frappes rapides sous **vrai Wayland** (régression du crash de surface) |
| `hyprctl_reload` | `hyprctl configerrors` vide + `reload` sans crash |
| `wofi_wayland` / `hyprlock_wayland` | Wofi et Hyprlock restent vivants sous Wayland (3 s) |
| `perf_budgets` | `pkctl status`, `theme list`, `hud --dump-json` sous budget |

Statuts : `PASS`, `FAIL`, `SKIP` (outil absent, ex. Hyprland indisponible sur la release). Code de sortie ≠ 0 si au moins un `FAIL`.

## Ce qui n'est pas couvert (volontairement)

- Rendu GPU réel (la VM utilise du rendu logiciel) et animations/flou Hyprland : à vérifier à l'œil avec `--gui` ou `--shell`.
- Rclone/Google Drive réel (isolé par alias dans les tests ; aucun identifiant n'entre dans la VM).
- Zen Browser (non packagé apt) : seul l'installateur est testé, avec repli Firefox.
- Session de login complète (greetd/SDDM) et verrouillage réel via `Super+L`.

## Dépannage

- `console-<release>.log` dans `~/.cache/project_k_vm/` = sortie série de la VM.
- cloud-init : `ssh … 'sudo tail -n 80 /var/log/cloud-init-output.log'` (avec `--shell`).
- Hyprland absent de la release : les étapes qui en dépendent sont `SKIP` ; essayer `--release 26.04` ou installer manuellement depuis `--shell`.
- Port SSH occupé : `--port 2230`.
