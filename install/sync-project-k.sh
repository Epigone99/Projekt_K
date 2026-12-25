#!/usr/bin/env bash
# ══════════════════════════════════════════════════════════════════════
# PROJECT_K — SYNCHRONISATION MULTI-PC (Git + build natif + hot-reload)
# ══════════════════════════════════════════════════════════════════════
# Usage :
#   ./install/sync-project-k.sh [--check | --dry-run | --self-test] [--force-build] [--no-pause]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

CHECK_ONLY=0
DRY_RUN=0
SELF_TEST=0
FORCE_BUILD=0
NO_PAUSE=0

RUNTIME_FILES=(
    "config/settings.json"
    "overlay-os/hud/hud-theme.css"
    "overlay-os/hyprland-colors.conf"
    "overlay-os/kitty/kitty.conf"
    "overlay-os/lock/hyprlock-colors.conf"
    "overlay-os/wofi/style.css"
    "zen-custom/startpage/startpage-data.js"
    "zen-custom/theme-vars.css"
)

log() { printf '[sync-pk] %s\n' "$*"; }
die() { printf '[sync-pk] ERREUR : %s\n' "$*" >&2; exit 1; }

while (( $# > 0 )); do
    case "$1" in
        --self-test) SELF_TEST=1; shift ;;
        --check) CHECK_ONLY=1; shift ;;
        --dry-run) DRY_RUN=1; shift ;;
        --force-build) FORCE_BUILD=1; shift ;;
        --no-pause) NO_PAUSE=1; shift ;;
        -h|--help)
            sed -n '2,6p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
            exit 0
            ;;
        *) die "Option inconnue : $1" ;;
    esac
done

if [[ "$SELF_TEST" == "1" ]]; then
    [[ -f "$REPO_ROOT/install.sh" ]] || die "install.sh manquant"
    [[ -f "$REPO_ROOT/native/build.sh" ]] || die "native/build.sh manquant"
    [[ -f "$REPO_ROOT/pkctl" ]] || die "pkctl manquant"
    echo "SYNC-PROJECT-K SELF-TEST OK"
    exit 0
fi

cd "$REPO_ROOT"
[[ -d "$REPO_ROOT/.git" ]] || die "Dépôt Git introuvable dans $REPO_ROOT"

BRANCH="$(git rev-parse --abbrev-ref HEAD 2>/dev/null || echo "main")"
if [[ "$BRANCH" == "HEAD" || -z "$BRANCH" ]]; then
    BRANCH="main"
fi
LOCAL_SHA="$(git rev-parse --short HEAD 2>/dev/null || echo "?")"

if [[ "$CHECK_ONLY" == "1" ]]; then
    if ! GIT_TERMINAL_PROMPT=0 timeout 10 git fetch --quiet origin "$BRANCH" 2>/dev/null; then
        echo "OFFLINE $BRANCH $LOCAL_SHA"
        exit 0
    fi
    REMOTE_SHA="$(git rev-parse --short "origin/$BRANCH" 2>/dev/null || echo "$LOCAL_SHA")"
    BEHIND="$(git rev-list --count "HEAD..origin/$BRANCH" 2>/dev/null || echo 0)"
    if [[ "$BEHIND" =~ ^[0-9]+$ ]] && (( BEHIND > 0 )); then
        echo "BEHIND $BEHIND $BRANCH $LOCAL_SHA $REMOTE_SHA"
        git log --oneline -n 5 "HEAD..origin/$BRANCH" 2>/dev/null || true
    else
        echo "UP_TO_DATE $BRANCH $LOCAL_SHA"
    fi
    exit 0
fi

if [[ "$DRY_RUN" == "1" ]]; then
    log "DRY-RUN sur $REPO_ROOT (branche: $BRANCH, commit: $LOCAL_SHA)"
    log "  [1/5] Sauvegarde config/settings.json + reset des ${#RUNTIME_FILES[@]} fichiers runtime de thème"
    log "  [2/5] git fetch origin $BRANCH && git pull --rebase origin $BRANCH"
    log "  [3/5] Build conditionnel ./native/build.sh (si native/ modifié ou --force-build=$FORCE_BUILD)"
    log "  [4/5] bash ./install.sh --module core --module app --module overlay + export thème"
    log "  [5/5] Hot-reload pk-shelld + hyprctl reload"
    exit 0
fi

SETTINGS_BAK=""
DID_STASH=0
cleanup() {
    local rc=$?
    if [[ -n "$SETTINGS_BAK" && -f "$SETTINGS_BAK" ]]; then
        if (( rc != 0 )); then
            cp -f "$SETTINGS_BAK" "$REPO_ROOT/config/settings.json" 2>/dev/null || true
        fi
        rm -f "$SETTINGS_BAK"
    fi
}
trap cleanup EXIT

log "[1/5] Préservation de la configuration locale de ce PC..."
if [[ -f "$REPO_ROOT/config/settings.json" ]]; then
    SETTINGS_BAK="$(mktemp /tmp/pk_settings_bak_XXXXXX.json)"
    cp -f "$REPO_ROOT/config/settings.json" "$SETTINGS_BAK"
fi

for rf in "${RUNTIME_FILES[@]}"; do
    if git ls-files --error-unmatch "$rf" >/dev/null 2>&1; then
        git checkout -- "$rf" 2>/dev/null || true
    fi
done

if [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
    log "  -> Modifications locales hors runtime mises de côté (git stash)."
    if git stash push -m "pk-sync-autostash" >/dev/null; then
        DID_STASH=1
    fi
fi

log "[2/5] Récupération des mises à jour depuis GitHub (origin/$BRANCH)..."
OLD_HEAD="$(git rev-parse HEAD)"
git fetch origin "$BRANCH"
git pull --rebase origin "$BRANCH"
NEW_HEAD="$(git rev-parse HEAD)"

if [[ "$DID_STASH" == "1" ]]; then
    if ! git stash pop >/dev/null 2>&1; then
        log "ATTENTION : conflit lors du git stash pop — tes modifs sont conservées dans 'git stash list'."
    fi
fi

if [[ -n "$SETTINGS_BAK" && -f "$SETTINGS_BAK" ]]; then
    cp -f "$SETTINGS_BAK" "$REPO_ROOT/config/settings.json"
    rm -f "$SETTINGS_BAK"
    SETTINGS_BAK=""
fi

if [[ "$OLD_HEAD" != "$NEW_HEAD" ]]; then
    log "Nouveaux commits appliqués :"
    git log --oneline "$OLD_HEAD..$NEW_HEAD" | sed 's/^/  • /'
else
    log "Déjà à jour ($(git rev-parse --short "$NEW_HEAD"))."
fi

log "[3/5] Vérification des binaires natifs (C / Rust)..."
REBUILT_NATIVE=0
NEED_BUILD=0
if [[ "$FORCE_BUILD" == "1" || ! -x "$REPO_ROOT/native/bin/pk-shelld" ]]; then
    NEED_BUILD=1
elif [[ "$OLD_HEAD" != "$NEW_HEAD" ]] && git diff --name-only "$OLD_HEAD..$NEW_HEAD" | grep -q '^native/'; then
    NEED_BUILD=1
fi
if [[ "$NEED_BUILD" == "1" ]]; then
    bash "$REPO_ROOT/native/build.sh"
    REBUILT_NATIVE=1
else
    log "  -> Aucun changement natif détecté, compilation ignorée."
fi

log "[4/5] Mise à jour des liens, lanceurs .desktop et du thème actif..."
bash "$REPO_ROOT/install.sh" --module core --module app --module overlay
python3 - <<PY
import sys
sys.path.insert(0, "$REPO_ROOT")
from app.theme_engine import ThemeEngine
te = ThemeEngine(dry_run=False)
te.export_system_configs()
PY

log "[5/5] Rechargement à chaud de la session live..."
if [[ -n "${WAYLAND_DISPLAY:-}" ]]; then
    if [[ "$REBUILT_NATIVE" == "1" && -x "$HOME/.local/bin/pk-shelld" ]]; then
        pkill -x pk-shelld 2>/dev/null || true
        sleep 0.2
        nohup "$HOME/.local/bin/pk-shelld" >/tmp/pk-shelld.log 2>&1 &
        disown || true
        log "  -> pk-shelld recompilé et relancé à chaud."
    elif pgrep -x pk-shelld >/dev/null 2>&1; then
        pkill -USR1 -x pk-shelld 2>/dev/null || true
        log "  -> Signal SIGUSR1 envoyé à pk-shelld."
    fi
    if command -v hyprctl >/dev/null 2>&1; then
        hyprctl reload >/dev/null 2>&1 || true
        log "  -> Configuration Hyprland rechargée."
    fi
else
    log "  -> Hors session Wayland, aucun rechargement graphique nécessaire."
fi

log "Project_K synchronisé ($(git rev-parse --short HEAD))."
if [[ "$NO_PAUSE" != "1" && -t 0 ]]; then
    read -r -p "Synchronisation terminée — appuie sur Entrée pour fermer... " _
fi
