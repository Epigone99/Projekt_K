#!/usr/bin/env bash
# Project_K — Fastfetch aléatoire avec le deck de cartes de Tarot Cyberpunk
set -euo pipefail

if [[ "${PK_NO_FETCH:-0}" == "1" || "${PK_EMBEDDED_TERM:-0}" == "1" ]]; then
    exit 0
fi

if ! command -v fastfetch >/dev/null 2>&1; then
    exit 0
fi

_SRC_DIR="${BASH_SOURCE[0]%/*}"
[[ "$_SRC_DIR" == "${BASH_SOURCE[0]}" ]] && _SRC_DIR="."
SCRIPT_DIR="$(cd "$_SRC_DIR" && pwd)"
CFG="$SCRIPT_DIR/config.jsonc"
[[ ! -f "$CFG" && -f "$HOME/.config/project_k/overlay-os/fastfetch/config.jsonc" ]] && CFG="$HOME/.config/project_k/overlay-os/fastfetch/config.jsonc"

cards=()
_add_cards_from() {
    local d="$1"
    [[ -d "$d" ]] || return 0
    local f
    for f in "$d"/*.png "$d"/*.jpg "$d"/*.jpeg "$d"/*.webp; do
        if [[ -f "$f" ]]; then
            cards+=("$f")
        fi
    done
    return 0
}

# Priorité aux cartes personnalisées de l'utilisateur, puis au deck intégré
_add_cards_from "$HOME/Images/tarot"
_add_cards_from "$HOME/Images/Tarot"
if (( ${#cards[@]} == 0 )); then
    _add_cards_from "$HOME/.config/project_k/overlay-os/fastfetch/tarot"
fi
if (( ${#cards[@]} == 0 )); then
    _add_cards_from "$SCRIPT_DIR/tarot"
fi

if (( ${#cards[@]} == 0 )); then
    exec fastfetch --config "$CFG"
fi

idx=$(( RANDOM % ${#cards[@]} ))
card="${cards[$idx]}"

if [[ -n "${KITTY_WINDOW_ID:-}" || "${TERM:-}" == "xterm-kitty" ]]; then
    exec fastfetch --config "$CFG" \
        --logo-type kitty-direct \
        --logo "$card" \
        --logo-width 21 \
        --logo-height 21 \
        --logo-padding-left 1 \
        --logo-padding-right 3
elif command -v chafa >/dev/null 2>&1; then
    tmp_logo="$(mktemp /tmp/pk_tarot.XXXXXX)"
    trap 'rm -f "$tmp_logo"' EXIT
    chafa --size=22x20 --symbols=block+half+border --animate=off "$card" > "$tmp_logo" 2>/dev/null || true
    if [[ -s "$tmp_logo" ]]; then
        fastfetch --config "$CFG" \
            --logo-type file-raw \
            --logo "$tmp_logo" \
            --logo-padding-left 1 \
            --logo-padding-right 3
    else
        fastfetch --config "$CFG"
    fi
else
    exec fastfetch --config "$CFG"
fi
