#!/usr/bin/env bash
# Project_K — Verrouillage d'écran étanche (ext-session-lock-v1 : hyprlock -> swaylock -> pk-lock -> loginctl)
set -euo pipefail

_SRC_DIR="${BASH_SOURCE[0]%/*}"
[[ "$_SRC_DIR" == "${BASH_SOURCE[0]}" ]] && _SRC_DIR="."
SCRIPT_DIR="$(cd "$_SRC_DIR" && pwd)"
HYPRLOCK_CONF="$SCRIPT_DIR/hyprlock.conf"
PK_LOCK="$SCRIPT_DIR/pk-lock.py"

if [[ "${PROJECT_K_DRY_RUN:-0}" != "1" ]]; then
    if command -v pgrep >/dev/null 2>&1; then
        if pgrep -x hyprlock >/dev/null 2>&1 || pgrep -f '[p]k-lock\.py' >/dev/null 2>&1; then
            exit 0
        fi
    fi
    if command -v pkill >/dev/null 2>&1; then
        pkill -f '[p]k-switch\.py' >/dev/null 2>&1 || true
        pkill -x wofi >/dev/null 2>&1 || true
        pkill -f '[p]k-hud\.py' >/dev/null 2>&1 || true
    fi
fi

if command -v hyprlock >/dev/null 2>&1; then
    if [[ "${PROJECT_K_DRY_RUN:-0}" == "1" ]]; then
        exec hyprlock --config "$HYPRLOCK_CONF"
    fi
    if hyprlock --config "$HYPRLOCK_CONF" --immediate-render; then
        exit 0
    fi
    if [[ -f "$PK_LOCK" ]]; then
        exec python3 "$PK_LOCK"
    fi
    exit 1
elif command -v swaylock >/dev/null 2>&1; then
    exec swaylock -f -c 08080a
elif [[ "${PROJECT_K_DRY_RUN:-0}" == "1" ]]; then
    echo "DRY-RUN: lockscreen ($HYPRLOCK_CONF)"
    exit 0
elif [[ -f "$PK_LOCK" ]]; then
    exec python3 "$PK_LOCK"
elif command -v loginctl >/dev/null 2>&1; then
    exec loginctl lock-session
else
    echo "Aucun outil de verrouillage trouvé (hyprlock/swaylock/pk-lock/loginctl)." >&2
    exit 1
fi
