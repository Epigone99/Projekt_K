#!/usr/bin/env bash
# ══════════════════════════════════════════════════════════════════════
# PROJECT_K — SÉLECTEUR DE MODE AU PREMIER LANCEMENT (NORMAL / SERVEUR TTY)
# S'exécute sur tty1 au premier démarrage (ou via `--select`) avant de lancer Hyprland.
# ══════════════════════════════════════════════════════════════════════
set -euo pipefail

CFG_DIR="${HOME}/.config/project_k"
EDITION_FILE="${CFG_DIR}/edition.json"
FORCE_SELECT=0
[[ "${1:-}" == "--select" ]] && FORCE_SELECT=1

if [[ "${1:-}" == "--self-test" ]]; then
    echo "FIRSTBOOT TTY SELF-TEST OK"
    exit 0
fi

mkdir -p "$CFG_DIR"

if [[ ! -f "$EDITION_FILE" || "$FORCE_SELECT" == "1" ]]; then
    clear || true
    cat <<'BANNER'
╔══════════════════════════════════════════════════════════════════════╗
║             PROJECT_K // SÉLECTION DU MODE D'UTILISATION             ║
╠══════════════════════════════════════════════════════════════════════╣
║                                                                      ║
║  [1] NORMAL   — Bureau Hyprland + Zen Browser + Discord + Steam      ║
║  [2] SERVEUR  — TTY Only (Console pure, pkctl CLI, 0 interface GUI)  ║
║                                                                      ║
╚══════════════════════════════════════════════════════════════════════╝
BANNER
    printf "\nChoisis ton mode [1/2] (défaut = 1) : "
    choice="1"
    if [[ -t 0 ]]; then
        read -r input_choice || true
        [[ -n "${input_choice:-}" ]] && choice="$input_choice"
    fi

    case "$choice" in
        2|3|server|serveur|tty|TTY)
            cat > "$EDITION_FILE" <<'EOF'
{
  "edition": "server",
  "tty_only": true,
  "steam": false
}
EOF
            ;;
        *)
            cat > "$EDITION_FILE" <<'EOF'
{
  "edition": "normal",
  "tty_only": false,
  "steam": true
}
EOF
            ;;
    esac
fi

# Si le mode SERVEUR (TTY Only) est actif, rester dans le TTY sans lancer Hyprland
if grep -q '"tty_only":[[:space:]]*true' "$EDITION_FILE" 2>/dev/null; then
    echo ""
    echo "══════════════════════════════════════════════════════════════════════"
    echo " PROJECT_K // MODE SERVEUR (TTY ONLY) ACTIF"
    echo " - État système     : pkctl status"
    echo " - Changer de mode  : ~/.config/project_k/overlay-os/welcome/pk-firstboot-tty.sh --select"
    echo "══════════════════════════════════════════════════════════════════════"
    exit 42
fi

exit 0
