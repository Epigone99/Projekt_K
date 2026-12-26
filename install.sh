#!/usr/bin/env bash
# ══════════════════════════════════════════════════════════════════════
# PROJECT_K — INSTALLATEUR & SYNCHRONISEUR MULTI-MACHINES IDEMPOTENT
# ══════════════════════════════════════════════════════════════════════
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

MODE="full"
MODULES=()
TARGET_HOME="${HOME:-/tmp/project_k_home}"
TARGET_PREFIX=""
DRY_RUN="${PROJECT_K_DRY_RUN:-0}"
DO_CHECK=0
DO_SYNC=0
DO_INSTALL_DEPS=0
DO_INSTALL_SESSION=0

usage() {
    cat <<EOF
Usage: ./install.sh [OPTIONS]

Options:
  --full                        Déployer toutes les briques (core, app, overlay, zen, sync) [défaut]
  --module <nom>                Déployer un module spécifique (core | app | overlay | zen | sync)
  --home <chemin>               Répertoire HOME cible (pour déploiement ou test isolé)
  --prefix <chemin>             Préfixe binaire cible (défaut: <home>/.local)
  --dry-run                     Simuler toutes les opérations sans modifier aucun fichier
  --check                       Vérifier les dépendances Ubuntu 26.04 LTS et l'auto-test sans effet de bord
  --sync                        Synchroniser la configuration et le coffre Cloud (Rclone)
  --install-deps                Installer les dépendances système (apt)
  --install-session             Enregistrer Project_K dans /usr/share/wayland-sessions (GDM)
  -h, --help                    Afficher cette aide
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --full)
            MODE="full"
            shift
            ;;
        --module)
            if [[ $# -lt 2 ]]; then
                echo "Erreur: --module attend un argument (core|app|overlay|zen|sync)." >&2
                exit 2
            fi
            MODE="module"
            case "$2" in
                core|app|overlay|zen|sync)
                    MODULES+=("$2")
                    ;;
                *)
                    echo "Erreur: module inconnu '$2' (attendu: core|app|overlay|zen|sync)." >&2
                    exit 2
                    ;;
            esac
            shift 2
            ;;
        --home)
            if [[ $# -lt 2 ]]; then
                echo "Erreur: --home attend un chemin." >&2
                exit 2
            fi
            TARGET_HOME="$2"
            shift 2
            ;;
        --prefix)
            if [[ $# -lt 2 ]]; then
                echo "Erreur: --prefix attend un chemin." >&2
                exit 2
            fi
            TARGET_PREFIX="$2"
            shift 2
            ;;
        --dry-run)
            DRY_RUN=1
            shift
            ;;
        --check)
            DO_CHECK=1
            shift
            ;;
        --sync)
            DO_SYNC=1
            shift
            ;;
        --install-deps)
            DO_INSTALL_DEPS=1
            shift
            ;;
        --install-session)
            DO_INSTALL_SESSION=1
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "Option inconnue: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

if [[ -z "$TARGET_PREFIX" ]]; then
    TARGET_PREFIX="$TARGET_HOME/.local"
fi

if [[ "$MODE" == "full" ]]; then
    MODULES=("core" "app" "overlay" "zen")
    if [[ "$DO_SYNC" -eq 1 ]]; then
        MODULES+=("sync")
    fi
fi

log_info() {
    echo "[Project_K] $*"
}

check_dependencies() {
    log_info "Vérification des dépendances système Project_K..."
    python3 -c "
import gi
gi.require_version('Gtk', '3.0')
gi.require_version('Gdk', '3.0')
gi.require_version('Vte', '2.91')
from gi.repository import Gtk, Gdk, Vte
import cairo
import cryptography
print('[OK] Python3 + GTK3 + VTE 2.91 + Cairo + Cryptography disponibles.')
try:
    gi.require_version('Gst', '1.0')
    from gi.repository import Gst
    print('[OK] GStreamer 1.0 disponible (pk_media).')
except Exception:
    print('[INFO] GStreamer 1.0 optionnel absent (pk_media en mode sans lecture audio).')
"
    for tool in kitty wofi rclone hyprland zen-browser firefox; do
        if command -v "$tool" >/dev/null 2>&1 || [[ -x "$TARGET_HOME/.local/bin/$tool" ]] || [[ -x "$HOME/.local/bin/$tool" ]]; then
            echo "[OK] Outil détecté : $tool"
        else
            echo "[INFO] Outil optionnel absent : $tool"
        fi
    done
}

if [[ "$DO_INSTALL_DEPS" -eq 1 ]]; then
    if command -v pacman >/dev/null 2>&1; then
        DEPS_CMD="sudo pacman -S --needed python-gobject python-cairo python-cryptography gtk3 gtk-layer-shell webkit2gtk-4.1 vte3 gstreamer gst-plugins-base gst-plugins-good gst-plugins-bad kitty wofi fastfetch chafa rclone hyprland"
        DEPS_LABEL="Arch Linux"
    else
        DEPS_CMD="sudo apt-get install -y python3-gi python3-gi-cairo python3-cryptography gir1.2-gtk-3.0 gir1.2-vte-2.91 gir1.2-gstreamer-1.0 gstreamer1.0-plugins-base gstreamer1.0-plugins-good kitty wofi rclone hyprland"
        DEPS_LABEL="Ubuntu/Debian"
    fi
    if [[ "$DRY_RUN" == "1" ]]; then
        log_info "DRY-RUN install-deps ($DEPS_LABEL): $DEPS_CMD"
    else
        log_info "Commande dépendances $DEPS_LABEL : $DEPS_CMD"
    fi
fi

if [[ "$DO_CHECK" -eq 1 ]]; then
    check_dependencies
    PROJECT_K_DRY_RUN=1 python3 "$PROJECT_ROOT/app/main.py" --self-test
    PROJECT_K_DRY_RUN=1 python3 "$PROJECT_ROOT/app/pk_hub.py" --self-test
    PROJECT_K_DRY_RUN=1 python3 "$PROJECT_ROOT/app/pk_vault_bridge.py" --self-test
    PROJECT_K_DRY_RUN=1 python3 "$PROJECT_ROOT/overlay-os/hud/pk-hud.py" --self-test
    PROJECT_K_DRY_RUN=1 python3 "$PROJECT_ROOT/zen-custom/install_zen.py" --self-test
    log_info "Vérification complète (--check) réussie sans modification système."
    exit 0
fi

# En mode --dry-run, aucune écriture disque ne doit avoir lieu
if [[ "$DRY_RUN" == "1" ]]; then
    log_info "DRY-RUN: HOME=$TARGET_HOME PREFIX=$TARGET_PREFIX MODULES=${MODULES[*]}"
    PROJECT_K_DRY_RUN=1 python3 "$PROJECT_ROOT/app/main.py" --self-test
    exit 0
fi

chmod +x "$PROJECT_ROOT/pkctl" \
         "$PROJECT_ROOT/app/main.py" \
         "$PROJECT_ROOT"/app/pk_*.py \
         "$PROJECT_ROOT/overlay-os/hud/pk-hud.py" \
         "$PROJECT_ROOT/overlay-os/lock/lock.sh" \
         "$PROJECT_ROOT/zen-custom/install_zen.py" 2>/dev/null || true

CFG_DIR="$TARGET_HOME/.config/project_k"
STATE_FILE="$CFG_DIR/storage_state.json"
SETTINGS_FILE="$CFG_DIR/settings.json"
EXPORT_DIR="$CFG_DIR"

export PROJECT_K_CONFIG_PATH="${PROJECT_K_CONFIG_PATH:-$SETTINGS_FILE}"
export PROJECT_K_STATE_PATH="${PROJECT_K_STATE_PATH:-$STATE_FILE}"
export PROJECT_K_EXPORT_ROOT="${PROJECT_K_EXPORT_ROOT:-$EXPORT_DIR}"
export PROJECT_K_VAULT_DIR="${PROJECT_K_VAULT_DIR:-$TARGET_HOME/.local/share/project_k/cloud_vault}"
export PROJECT_K_GDRIVE_DIR="${PROJECT_K_GDRIVE_DIR:-$TARGET_HOME/GoogleDrive}"
export PROJECT_K_COMPARTMENTS_ROOT="${PROJECT_K_COMPARTMENTS_ROOT:-$TARGET_HOME/Project_K_Data}"
export PROJECT_K_SKIP_FUSERMOUNT=1

deploy_core() {
    log_info "Déploiement du module 'core' dans $CFG_DIR..."
    mkdir -p "$CFG_DIR/themes" "$TARGET_PREFIX/bin"
    cp -f "$PROJECT_ROOT"/config/themes/*.json "$CFG_DIR/themes/"

    if [[ ! -f "$SETTINGS_FILE" ]]; then
        python3 - "$PROJECT_ROOT/config/settings.json" "$SETTINGS_FILE" "$TARGET_HOME" <<'PY'
import json, sys
from pathlib import Path

src_path, dst_path, target_home = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
data = json.loads(src_path.read_text(encoding="utf-8"))
data["compartments_root"] = f"{target_home}/Project_K_Data"
data["deployed_browser_profiles"] = []
for c in data.get("compartments", []):
    p = str(c.get("path", ""))
    if p.startswith("/home/"):
        parts = p.split("/", 3)
        rel = parts[3] if len(parts) > 3 else ""
        c["path"] = f"{target_home}/{rel}".rstrip("/")
dst_path.parent.mkdir(parents=True, exist_ok=True)
dst_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
PY
    fi

    PROJECT_K_DRY_RUN=1 python3 -c "
import sys
sys.path.insert(0, '$PROJECT_ROOT')
from app.theme_engine import ThemeEngine
te = ThemeEngine(config_path='$SETTINGS_FILE', themes_dir='$CFG_DIR/themes', export_root='$EXPORT_DIR', dry_run=True)
te.export_system_configs()
"
    ln -sf "$PROJECT_ROOT/pkctl" "$TARGET_PREFIX/bin/pkctl"
}

deploy_app() {
    log_info "Déploiement du module 'app' (.desktop de toute la suite Project_K & lanceurs)..."
    mkdir -p "$TARGET_HOME/.local/share/applications" "$TARGET_PREFIX/bin"
    ln -sf "$PROJECT_ROOT/pkctl" "$TARGET_PREFIX/bin/pkctl"
    if [[ -x "$PROJECT_ROOT/native/bin/pkctl-fast" ]]; then
        ln -sf "$PROJECT_ROOT/native/bin/pkctl-fast" "$TARGET_PREFIX/bin/pkctl-fast"
    fi
    if [[ -x "$PROJECT_ROOT/native/bin/pk-shelld" ]]; then
        ln -sf "$PROJECT_ROOT/native/bin/pk-shelld" "$TARGET_PREFIX/bin/pk-shelld"
    fi

    cat > "$TARGET_HOME/.local/share/applications/project-k.desktop" <<EOF
[Desktop Entry]
Name=Fichiers · K
Comment=Explorateur de fichiers hybride Local/Cloud + Terminal Intégré + Agent IA
Exec="$PROJECT_ROOT/pkctl" app %U
Icon=system-file-manager
Terminal=false
Type=Application
MimeType=inode/directory;
Categories=System;FileTools;Utility;
EOF

    mkdir -p "$TARGET_HOME/.local/share/dbus-1/services" "$TARGET_HOME/.config"
    if [[ -f "$PROJECT_ROOT/overlay-os/scripts/pk-filemanager-dbus.py" ]]; then
        chmod +x "$PROJECT_ROOT/overlay-os/scripts/pk-filemanager-dbus.py"
    fi
    cat > "$TARGET_HOME/.local/share/dbus-1/services/org.freedesktop.FileManager1.service" <<EOF
[D-BUS Service]
Name=org.freedesktop.FileManager1
Exec=/usr/bin/python3 "$PROJECT_ROOT/overlay-os/scripts/pk-filemanager-dbus.py"
EOF

    if command -v update-desktop-database >/dev/null 2>&1; then
        update-desktop-database "$TARGET_HOME/.local/share/applications" >/dev/null 2>&1 || true
    fi
    if command -v xdg-mime >/dev/null 2>&1; then
        XDG_CONFIG_HOME="$TARGET_HOME/.config" XDG_DATA_HOME="$TARGET_HOME/.local/share" \
            xdg-mime default project-k.desktop inode/directory >/dev/null 2>&1 || true
    fi
    python3 - "$TARGET_HOME/.config/mimeapps.list" <<'PYEOF'
import sys
from pathlib import Path
p = Path(sys.argv[1])
orig = p.read_text(encoding="utf-8") if p.is_file() else ""
lines = orig.splitlines()
out = []
in_def = False
seen_hdr = False
set_done = False
for line in lines:
    s = line.strip()
    if s.startswith("[") and s.endswith("]"):
        if in_def and not set_done:
            out.append("inode/directory=project-k.desktop")
            set_done = True
        in_def = (s == "[Default Applications]")
        if in_def:
            seen_hdr = True
        out.append(line)
        continue
    if in_def and s.startswith("inode/directory="):
        if not set_done:
            out.append("inode/directory=project-k.desktop")
            set_done = True
        continue
    out.append(line)
if not seen_hdr:
    if out and out[-1].strip():
        out.append("")
    out.append("[Default Applications]")
    out.append("inode/directory=project-k.desktop")
elif not set_done:
    out.append("inode/directory=project-k.desktop")
updated = "\n".join(out) + "\n"
if updated != orig:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(updated, encoding="utf-8")
PYEOF

    local _entry _file _name _comment _sub _icon _cats
    for _entry in \
        "project-k-hub|Hub · K|Lanceur central de la suite d'applications Project_K|hub|view-grid-symbolic|Utility;System;" \
        "project-k-vault|Coffre · K|Coffre-fort autonome AES-256 (.pkv / .kdbx) + Pont Zen/Firefox|vault|dialog-password|Utility;Security;" \
        "project-k-term|Terminal · K|Terminal VTE multi-onglets synchronisé au thème|term|utilities-terminal|System;TerminalEmulator;" \
        "project-k-perf|Performances · K|Télémétrie CPU/RAM/Réseau/Disque & processus|perf|utilities-system-monitor|System;Monitor;" \
        "project-k-notes|Notes · K|Bloc-notes Markdown & checklists interactives|notes|accessories-text-editor|Utility;TextEditor;" \
        "project-k-kanban|Kanban · K|Tableau Kanban multi-projets à 3 colonnes|kanban|view-list-symbolic|Office;ProjectManagement;" \
        "project-k-clock|Horloge · K|Calendrier mensuel, dates importantes & Pomodoro|clock|x-office-calendar|Office;Calendar;Clock;" \
        "project-k-devtools|DevTools · K|JSON, Base64, JWT local, SHA/UUID, Regex & Diff|devtools|applications-engineering|Development;Utility;" \
        "project-k-nettools|Réseau · K|Interfaces, ports, Ping Cairo, DNS, scanner TCP & SSH|nettools|network-wired|Network;System;" \
        "project-k-calc|Calculatrice · K|Calculatrice scientifique, programmeur & unités|calc|accessories-calculator|Utility;Calculator;" \
        "project-k-color|Couleurs · K|Sélecteur RGB/HEX, contraste WCAG & harmonies|color|applications-graphics|Graphics;Utility;" \
        "project-k-media|Audio · K|Lecteur musique GStreamer natif avec barre d'onde Cairo|media|audio-x-generic|AudioVideo;Audio;Player;" \
        "project-k-archive|Archives · K|Inspection, extraction sécurisée & création .zip/.tar.gz/.tar.xz|archive|package-x-generic|Utility;Archiving;" \
        "project-k-agent|Agent IA · K|Assistant IA minimaliste (Google AI Studio / Ollama / OS)|agent|utilities-terminal|System;Utility;" \
        "project-k-store|Store IA · K|Recherche d'application par nom & installation rapide|store|system-software-install|System;PackageManager;"
    do
        IFS='|' read -r _file _name _comment _sub _icon _cats <<< "$_entry"
        cat > "$TARGET_HOME/.local/share/applications/${_file}.desktop" <<EOF
[Desktop Entry]
Name=${_name}
Comment=${_comment}
Exec="$PROJECT_ROOT/pkctl" ${_sub}
Icon=${_icon}
Terminal=false
Type=Application
Categories=${_cats}
EOF
    done
}

deploy_overlay() {
    log_info "Déploiement du module 'overlay' (Hyprland, Kitty, Wofi, HUD, Bar, Lockscreen)..."
    mkdir -p "$CFG_DIR/overlay-os/hud" \
             "$CFG_DIR/overlay-os/bar" \
             "$CFG_DIR/overlay-os/net" \
             "$CFG_DIR/overlay-os/audio" \
             "$CFG_DIR/overlay-os/spatial" \
             "$CFG_DIR/overlay-os/mako" \
             "$CFG_DIR/overlay-os/notify" \
             "$CFG_DIR/overlay-os/switcher" \
             "$CFG_DIR/overlay-os/avatar" \
             "$CFG_DIR/overlay-os/scripts" \
             "$CFG_DIR/overlay-os/wallpaper" \
             "$CFG_DIR/overlay-os/power" \
             "$CFG_DIR/overlay-os/welcome" \
             "$CFG_DIR/overlay-os/settings" \
             "$CFG_DIR/overlay-os/cursor" \
             "$CFG_DIR/overlay-os/clipboard" \
             "$CFG_DIR/overlay-os/lock" \
             "$CFG_DIR/overlay-os/kitty" \
             "$CFG_DIR/overlay-os/wofi" \
             "$TARGET_HOME/.config/hypr" \
             "$TARGET_HOME/.config/kitty" \
             "$TARGET_HOME/.config/wofi"

    local hypr_src="$PROJECT_ROOT/overlay-os/hyprland.conf"
    if [[ -f "$PROJECT_ROOT/overlay-os/hyprland.lua" ]] && command -v Hyprland >/dev/null 2>&1 \
        && XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/tmp}" Hyprland --verify-config -c "$PROJECT_ROOT/overlay-os/hyprland.lua" 2>&1 | grep -q "config ok"; then
        hypr_src="$PROJECT_ROOT/overlay-os/hyprland.lua"
    fi
    cp -f "$hypr_src" "$CFG_DIR/overlay-os/hyprland.conf"
    [[ -f "$PROJECT_ROOT/overlay-os/hyprland.lua" ]] && cp -f "$PROJECT_ROOT/overlay-os/hyprland.lua" "$CFG_DIR/overlay-os/hyprland.lua"
    cp -f "$PROJECT_ROOT/overlay-os/wofi/config" "$CFG_DIR/overlay-os/wofi/config"
    cp -f "$PROJECT_ROOT/overlay-os/lock/hyprlock.conf" "$CFG_DIR/overlay-os/lock/hyprlock.conf"
    [[ -f "$PROJECT_ROOT/overlay-os/lock/hypridle.conf" ]] && cp -f "$PROJECT_ROOT/overlay-os/lock/hypridle.conf" "$CFG_DIR/overlay-os/lock/hypridle.conf"
    cp -f "$PROJECT_ROOT/overlay-os/lock/lock.sh" "$CFG_DIR/overlay-os/lock/lock.sh"
    ln -sf "$PROJECT_ROOT/overlay-os/lock/pk-lock.py" "$CFG_DIR/overlay-os/lock/pk-lock.py"
    ln -sf "$PROJECT_ROOT/overlay-os/hud/pk-hud.py" "$CFG_DIR/overlay-os/hud/pk-hud.py"
    [[ -f "$PROJECT_ROOT/overlay-os/clipboard/pk-clip.py" ]] && ln -sf "$PROJECT_ROOT/overlay-os/clipboard/pk-clip.py" "$CFG_DIR/overlay-os/clipboard/pk-clip.py"
    cp -f "$PROJECT_ROOT/overlay-os/mako/config" "$CFG_DIR/overlay-os/mako/config"
    [[ -f "$PROJECT_ROOT/overlay-os/notify/pk-notify.py" ]] && ln -sf "$PROJECT_ROOT/overlay-os/notify/pk-notify.py" "$CFG_DIR/overlay-os/notify/pk-notify.py"
    [[ -f "$PROJECT_ROOT/overlay-os/switcher/pk-switch.py" ]] && ln -sf "$PROJECT_ROOT/overlay-os/switcher/pk-switch.py" "$CFG_DIR/overlay-os/switcher/pk-switch.py"
    [[ -f "$PROJECT_ROOT/overlay-os/avatar/pk-avatar.py" ]] && ln -sf "$PROJECT_ROOT/overlay-os/avatar/pk-avatar.py" "$CFG_DIR/overlay-os/avatar/pk-avatar.py"
    [[ -f "$PROJECT_ROOT/overlay-os/scripts/pk-hw.py" ]] && ln -sf "$PROJECT_ROOT/overlay-os/scripts/pk-hw.py" "$CFG_DIR/overlay-os/scripts/pk-hw.py"
    ln -sf "$PROJECT_ROOT/overlay-os/bar/pk-bar.py" "$CFG_DIR/overlay-os/bar/pk-bar.py"
    ln -sf "$PROJECT_ROOT/overlay-os/net/pk-net.py" "$CFG_DIR/overlay-os/net/pk-net.py"
    [[ -f "$PROJECT_ROOT/overlay-os/audio/pk-audio.py" ]] && ln -sf "$PROJECT_ROOT/overlay-os/audio/pk-audio.py" "$CFG_DIR/overlay-os/audio/pk-audio.py"
    [[ -f "$PROJECT_ROOT/overlay-os/spatial/pk-spatial3d.py" ]] && ln -sf "$PROJECT_ROOT/overlay-os/spatial/pk-spatial3d.py" "$CFG_DIR/overlay-os/spatial/pk-spatial3d.py"
    ln -sf "$PROJECT_ROOT/overlay-os/wallpaper/pk-wall.py" "$CFG_DIR/overlay-os/wallpaper/pk-wall.py"
    [[ -f "$PROJECT_ROOT/overlay-os/wallpaper/pk-wallpicker.py" ]] && ln -sf "$PROJECT_ROOT/overlay-os/wallpaper/pk-wallpicker.py" "$CFG_DIR/overlay-os/wallpaper/pk-wallpicker.py"
    ln -sf "$PROJECT_ROOT/overlay-os/power/pk-power.py" "$CFG_DIR/overlay-os/power/pk-power.py"
    ln -sf "$PROJECT_ROOT/overlay-os/welcome/pk-welcome.py" "$CFG_DIR/overlay-os/welcome/pk-welcome.py"
    [[ -f "$PROJECT_ROOT/overlay-os/welcome/pk-firstboot-tty.sh" ]] && ln -sf "$PROJECT_ROOT/overlay-os/welcome/pk-firstboot-tty.sh" "$CFG_DIR/overlay-os/welcome/pk-firstboot-tty.sh"
    ln -sf "$PROJECT_ROOT/overlay-os/settings/pk-settings.py" "$CFG_DIR/overlay-os/settings/pk-settings.py"
    ln -sf "$PROJECT_ROOT/overlay-os/cursor/pk-cursor.py" "$CFG_DIR/overlay-os/cursor/pk-cursor.py"
    cp -f "$PROJECT_ROOT/overlay-os/hud/README.md" "$CFG_DIR/overlay-os/hud/README.md"
    chmod +x "$CFG_DIR/overlay-os/lock/lock.sh" "$PROJECT_ROOT/overlay-os/lock/pk-lock.py" "$PROJECT_ROOT/overlay-os/hud/pk-hud.py" "$PROJECT_ROOT/overlay-os/bar/pk-bar.py" "$PROJECT_ROOT/overlay-os/notify/pk-notify.py" "$PROJECT_ROOT/overlay-os/switcher/pk-switch.py" "$PROJECT_ROOT/overlay-os/avatar/pk-avatar.py" "$PROJECT_ROOT/overlay-os/scripts/pk-hw.py" "$PROJECT_ROOT/overlay-os/audio/pk-audio.py" "$PROJECT_ROOT/overlay-os/spatial/pk-spatial3d.py" "$PROJECT_ROOT/overlay-os/wallpaper/pk-wallpicker.py" "$PROJECT_ROOT/overlay-os/wallpaper/pk-wall.py" "$PROJECT_ROOT/overlay-os/cursor/pk-cursor.py" "$PROJECT_ROOT/overlay-os/welcome/pk-welcome.py" "$PROJECT_ROOT/overlay-os/welcome/pk-firstboot-tty.sh" "$PROJECT_ROOT/overlay-os/clipboard/pk-clip.py" "$PROJECT_ROOT/overlay-os/net/pk-net.py" "$PROJECT_ROOT/overlay-os/power/pk-power.py" "$PROJECT_ROOT/overlay-os/settings/pk-settings.py" 2>/dev/null || true

    # Aligner le prompt Zsh cible sur le style épuré Ubuntu si Oh-My-Zsh utilise encore agnoster
    if [[ -f "$TARGET_HOME/.zshrc" ]] && grep -q 'ZSH_THEME="agnoster"' "$TARGET_HOME/.zshrc"; then
        sed -i 's/^ZSH_THEME=.*/ZSH_THEME="robbyrussell"/' "$TARGET_HOME/.zshrc"
        if ! grep -q 'ZSH_THEME_GIT_PROMPT_DIRTY' "$TARGET_HOME/.zshrc"; then
            cat >> "$TARGET_HOME/.zshrc" <<'ZSHPK'

# Project_K — Prompt Ubuntu épuré
ZSH_THEME_GIT_PROMPT_PREFIX="%F{242}git:(%F{248}"
ZSH_THEME_GIT_PROMPT_SUFFIX="%F{242})%f "
ZSH_THEME_GIT_PROMPT_DIRTY="%F{red}✗%f"
ZSH_THEME_GIT_PROMPT_CLEAN=""
PROMPT='%F{red}➜  %c $(git_prompt_info)%f'
ZSHPK
        fi
    fi

    if [[ -f "$EXPORT_DIR/overlay-os/hyprland-colors.conf" ]]; then
        mkdir -p "$TARGET_HOME/.config/hypr" "$CFG_DIR/overlay-os"
        _hypr_src="$EXPORT_DIR/overlay-os/hyprland-colors.conf"
        _hypr_dst1="$TARGET_HOME/.config/hypr/hyprland-colors.conf"
        _hypr_dst2="$CFG_DIR/overlay-os/hyprland-colors.conf"
        [[ "$(readlink -f "$_hypr_src" 2>/dev/null || echo "$_hypr_src")" != "$(readlink -f "$_hypr_dst1" 2>/dev/null || echo "$_hypr_dst1")" ]] && ln -sf "$_hypr_src" "$_hypr_dst1"
        [[ "$(readlink -f "$_hypr_src" 2>/dev/null || echo "$_hypr_src")" != "$(readlink -f "$_hypr_dst2" 2>/dev/null || echo "$_hypr_dst2")" ]] && ln -sf "$_hypr_src" "$_hypr_dst2"
    fi
    if [[ -f "$EXPORT_DIR/overlay-os/theme-runtime.conf" ]]; then
        _rt_src="$EXPORT_DIR/overlay-os/theme-runtime.conf"
        _rt_dst="$CFG_DIR/overlay-os/theme-runtime.conf"
        [[ "$(readlink -f "$_rt_src" 2>/dev/null || echo "$_rt_src")" != "$(readlink -f "$_rt_dst" 2>/dev/null || echo "$_rt_dst")" ]] && ln -sf "$_rt_src" "$_rt_dst"
    fi
    cp -f "$hypr_src" "$TARGET_HOME/.config/hypr/hyprland.conf"
    [[ -f "$PROJECT_ROOT/overlay-os/hyprland.lua" ]] && cp -f "$PROJECT_ROOT/overlay-os/hyprland.lua" "$TARGET_HOME/.config/hypr/hyprland.lua"
    if [[ -f "$EXPORT_DIR/overlay-os/lock/hyprlock-colors.conf" ]]; then
        cp -f "$EXPORT_DIR/overlay-os/lock/hyprlock-colors.conf" "$TARGET_HOME/.config/hypr/hyprlock-colors.conf"
    fi
    cp -f "$PROJECT_ROOT/overlay-os/lock/hyprlock.conf" "$TARGET_HOME/.config/hypr/hyprlock.conf"
    if [[ -f "$EXPORT_DIR/overlay-os/kitty/kitty.conf" ]]; then
        cp -f "$EXPORT_DIR/overlay-os/kitty/kitty.conf" "$TARGET_HOME/.config/kitty/kitty.conf"
    fi
    if [[ -f "$EXPORT_DIR/overlay-os/wofi/style.css" ]]; then
        cp -f "$EXPORT_DIR/overlay-os/wofi/style.css" "$TARGET_HOME/.config/wofi/style.css"
    fi
    cp -f "$PROJECT_ROOT/overlay-os/wofi/config" "$TARGET_HOME/.config/wofi/config"
    mkdir -p "$TARGET_HOME/.config/gtk-3.0" "$TARGET_HOME/.config/gtk-4.0"
    cat > "$TARGET_HOME/.config/gtk-3.0/settings.ini" <<'EOF'
[Settings]
gtk-application-prefer-dark-theme=1
gtk-decoration-layout=:minimize,maximize,close
EOF
    cp -f "$TARGET_HOME/.config/gtk-3.0/settings.ini" "$TARGET_HOME/.config/gtk-4.0/settings.ini"
    if [[ -d "$TARGET_HOME/.var/app/app.zen_browser.zen" ]]; then
        mkdir -p "$TARGET_HOME/.var/app/app.zen_browser.zen/config/gtk-3.0" "$TARGET_HOME/.var/app/app.zen_browser.zen/config/gtk-4.0"
        cp -f "$TARGET_HOME/.config/gtk-3.0/settings.ini" "$TARGET_HOME/.var/app/app.zen_browser.zen/config/gtk-3.0/settings.ini"
        cp -f "$TARGET_HOME/.config/gtk-3.0/settings.ini" "$TARGET_HOME/.var/app/app.zen_browser.zen/config/gtk-4.0/settings.ini"
    fi
    if [[ -d "$PROJECT_ROOT/overlay-os/fastfetch" ]]; then
        mkdir -p "$CFG_DIR/overlay-os/fastfetch"
        cp -rf "$PROJECT_ROOT/overlay-os/fastfetch/." "$CFG_DIR/overlay-os/fastfetch/"
        chmod +x "$CFG_DIR/overlay-os/fastfetch/pk-fetch.sh" 2>/dev/null || true
    fi
    if [[ "${DRY_RUN:-0}" != "1" ]]; then
        for _rc in "$TARGET_HOME/.bashrc" "$TARGET_HOME/.zshrc"; do
            [[ -f "$_rc" ]] || continue
            if ! grep -q 'PK_FETCH_SHLVL' "$_rc"; then
                cat >> "$_rc" <<'PKFETCH'

# Project_K — Tarot Fastfetch
if [[ $- == *i* && "${PK_FETCH_SHLVL:-0}" != "$SHLVL" && -x "$HOME/.config/project_k/overlay-os/fastfetch/pk-fetch.sh" ]]; then
    PK_FETCH_SHLVL="$SHLVL"
    "$HOME/.config/project_k/overlay-os/fastfetch/pk-fetch.sh"
fi
PKFETCH
            fi
        done
    fi
    if [[ -f "$EXPORT_DIR/overlay-os/gtk-3.0/gtk.css" ]]; then
        cp -f "$EXPORT_DIR/overlay-os/gtk-3.0/gtk.css" "$TARGET_HOME/.config/gtk-3.0/gtk.css"
    fi
    if [[ -d "$PROJECT_ROOT/overlay-os/nvim" ]]; then
        mkdir -p "$TARGET_HOME/.config/nvim"
        cp -rf "$PROJECT_ROOT/overlay-os/nvim/." "$TARGET_HOME/.config/nvim/"
    fi
}

deploy_zen() {
    log_info "Déploiement du module 'zen' (Profil Zen Browser / Firefox)..."
    python3 "$PROJECT_ROOT/zen-custom/install_zen.py" --home "$TARGET_HOME" --offline
}

deploy_sync() {
    log_info "Exécution du module 'sync' (Initialisation des compartiments & Cloud Vault)..."
    python3 -c "
import sys
sys.path.insert(0, '$PROJECT_ROOT')
from app.storage_engine import StorageEngine
se = StorageEngine(config_path='$SETTINGS_FILE', state_path='$STATE_FILE')
bstat = se.get_backend_status()
print('[Project_K] Stockage initialisé:', bstat['vault_dir'])
"
}

# Toujours initialiser la base core si absente
if [[ ! -f "$SETTINGS_FILE" ]]; then
    deploy_core
fi

for mod in "${MODULES[@]}"; do
    case "$mod" in
        core) deploy_core ;;
        app) deploy_app ;;
        overlay) deploy_overlay ;;
        zen) deploy_zen ;;
        sync) deploy_sync ;;
    esac
done

if [[ "$DO_SYNC" -eq 1 && " ${MODULES[*]} " != *" sync "* ]]; then
    deploy_sync
fi

if [[ "$DO_INSTALL_SESSION" -eq 1 && -f "$PROJECT_ROOT/overlay-os/wayland-sessions/project-k.desktop" ]]; then
    log_info "Installation session GDM (/usr/share/wayland-sessions/project-k.desktop)..."
    sudo install -Dm644 "$PROJECT_ROOT/overlay-os/wayland-sessions/project-k.desktop" /usr/share/wayland-sessions/project-k.desktop
fi

log_info "Installation terminée avec succès (HOME=$TARGET_HOME)."
