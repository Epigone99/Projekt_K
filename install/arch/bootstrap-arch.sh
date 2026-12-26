#!/usr/bin/env bash
# ══════════════════════════════════════════════════════════════════════
# PROJECT_K — BOOTSTRAP COMPLET ARCH LINUX (Hyprland + Zen + Discord + Antigravity 2.0)
# À exécuter uniquement sur une installation Arch Linux cible.
# Options : --mode normal|server   --with-steam
# ══════════════════════════════════════════════════════════════════════
set -euo pipefail

if ! command -v pacman >/dev/null 2>&1; then
    echo "Erreur : ce script est destiné à Arch Linux (pacman introuvable)." >&2
    exit 1
fi

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TARGET_USER="${SUDO_USER:-$USER}"
TARGET_HOME="$(eval echo "~$TARGET_USER")"
PK_MODE=""
WITH_STEAM=0

while (( $# > 0 )); do
    case "$1" in
        --mode)
            PK_MODE="${2:-normal}"
            shift 2
            ;;
        --with-steam)
            WITH_STEAM=1
            shift
            ;;
        normal|server|tty)
            PK_MODE="$1"
            shift
            ;;
        *)
            shift
            ;;
    esac
done

if [[ -z "$PK_MODE" ]]; then
    echo "╔══════════════════════════════════════════════════════════════════╗"
    echo "║         PROJECT_K ARCH // CHOIX DU MODE D'INSTALLATION           ║"
    echo "╠══════════════════════════════════════════════════════════════════╣"
    echo "║  [1] normal  — Hyprland + Zen + Discord + KeePass + Antigravity  ║"
    echo "║  [2] server  — TTY Only (Serveur console pure, sans GUI)         ║"
    echo "╚══════════════════════════════════════════════════════════════════╝"
    read -r -p "Mode [1/2] (défaut = 1) : " _m || true
    case "${_m:-1}" in
        2|3|server|tty) PK_MODE="server" ;;
        *) PK_MODE="normal" ;;
    esac
fi

_pk_mark() {
    if [[ -n "${PK_STATUS_FILE:-}" ]]; then
        printf 'PK_PCT:%s:%s\n' "$1" "$2" > "$PK_STATUS_FILE" 2>/dev/null || true
    fi
}

_is_chroot() {
    [[ "${PK_IN_CHROOT:-0}" == "1" || "${SYSTEMD_IN_CHROOT:-0}" == "1" || -d /run/archiso ]] && return 0
    [[ ! -d /run/systemd/system ]] && return 0
    systemd-detect-virt --chroot >/dev/null 2>&1 && return 0
    return 1
}

_pk_mark 40 "Activation dépôt [multilib]..."
echo "[1/7] Activation du dépôt [multilib]..."
if grep -qE '^\s*#\s*\[multilib\]' /etc/pacman.conf; then
    sudo sed -i '/^\s*#\s*\[multilib\]/,+1 s/^\s*#\s*//' /etc/pacman.conf
fi

_pk_mark 43 "Installation paquets Arch, AMD Radeon 610M & Discord..."
echo "[2/7] Mise à jour et installation des paquets Arch (Discord, KeePassXC, Wayland, AMD Radeon 610M, Electron)..."
ARCH_PKGS=(
    base-devel git curl rsync efibootmgr zstd dosfstools zsh
    hyprland hyprlock hypridle xdg-desktop-portal-hyprland xdg-desktop-portal-gtk
    kitty wofi mako grim slurp wl-clipboard cliphist fastfetch chafa
    pipewire wireplumber pipewire-pulse pipewire-alsa playerctl
    sof-firmware alsa-ucm-conf alsa-utils
    brightnessctl power-profiles-daemon networkmanager bluez bluez-utils
    keepassxc rclone greetd neovim ripgrep fd discord
    python python-gobject python-cairo python-pillow python-cryptography python-beautifulsoup4 python-pip
    webp-pixbuf-loader swaybg
    gtk3 gtk-layer-shell webkit2gtk-4.1 vte3
    polkit mesa vulkan-icd-loader vulkan-radeon
    nss nspr at-spi2-core libcups libdrm libxcomposite libxdamage libxrandr libxkbcommon alsa-lib libsecret gnome-keyring
    gstreamer gst-plugins-base gst-plugins-good gst-plugins-bad
    mpv ffmpeg gcc rust pkgconf ttf-jetbrains-mono ttf-dejavu
)
if ! sudo pacman -Syu --noconfirm --needed "${ARCH_PKGS[@]}"; then
    echo "[bootstrap] Nouvel essai pacman après resynchronisation des dépôts..."
    sudo pacman -Syyu --noconfirm --needed "${ARCH_PKGS[@]}"
fi

_pk_mark 60 "Services système & droits sudo Agent IA..."
echo "[3/7] Activation des services système + droits sudo Agent IA Project_K..."
if _is_chroot; then
    sudo env SYSTEMD_IN_CHROOT=1 systemctl enable NetworkManager bluetooth power-profiles-daemon
else
    sudo systemctl enable --now NetworkManager bluetooth power-profiles-daemon
fi
echo "${TARGET_USER} ALL=(ALL) NOPASSWD: ALL" | sudo tee /etc/sudoers.d/99-project-k-ai >/dev/null
sudo chmod 440 /etc/sudoers.d/99-project-k-ai

_pk_mark 63 "Installation Zen Browser 1.28b + yay..."
echo "[4/7] Installation de Zen Browser (dernière version) + yay (AUR)..."
ZEN_BUNDLE=""
for cand in /var/tmp/pk_bundles/zen-latest.tar.xz /tmp/pk_bundles/zen-latest.tar.xz /run/archiso/bootmnt/Bundles/zen-latest.tar.xz; do
    if [[ -f "$cand" ]]; then
        ZEN_BUNDLE="$cand"
        break
    fi
done
if [[ ! -x /opt/zen-browser/zen ]]; then
    TMP_ZEN=""
    if [[ -z "$ZEN_BUNDLE" ]]; then
        TMP_ZEN="/tmp/zen-latest-dl.tar.xz"
        curl -fL --retry 3 https://github.com/zen-browser/desktop/releases/latest/download/zen.linux-x86_64.tar.xz -o "$TMP_ZEN" || true
        [[ -s "$TMP_ZEN" ]] && ZEN_BUNDLE="$TMP_ZEN"
    fi
    if [[ -n "$ZEN_BUNDLE" && -f "$ZEN_BUNDLE" ]]; then
        sudo mkdir -p /opt/zen-browser
        sudo tar -xJf "$ZEN_BUNDLE" -C /opt/zen-browser --strip-components=1
        [[ -n "$TMP_ZEN" ]] && rm -f "$TMP_ZEN"
    fi
fi

if [[ -x /opt/zen-browser/zen ]]; then
    sudo tee /usr/local/bin/zen-browser >/dev/null <<'ZEOF'
#!/usr/bin/env bash
export MOZ_ENABLE_WAYLAND=1
export MOZ_LEGACY_PROFILES=1
if [[ -d "$HOME/.zen/project_k.default" ]]; then
    exec /opt/zen-browser/zen --profile "$HOME/.zen/project_k.default" "$@"
fi
exec /opt/zen-browser/zen "$@"
ZEOF
    sudo chmod 755 /usr/local/bin/zen-browser

    ZEN_ICON="/opt/zen-browser/browser/chrome/icons/default/default128.png"
    [[ -f "$ZEN_ICON" ]] || ZEN_ICON="web-browser"
    sudo tee /usr/share/applications/zen-browser.desktop >/dev/null <<EOF
[Desktop Entry]
Name=Zen Browser
Comment=Navigateur Zen Browser (Project_K)
Exec=/usr/local/bin/zen-browser %u
Icon=${ZEN_ICON}
Terminal=false
Type=Application
StartupWMClass=zen
Categories=Network;WebBrowser;
MimeType=text/html;text/xml;application/xhtml+xml;x-scheme-handler/http;x-scheme-handler/https;
EOF
fi

if ! command -v yay >/dev/null 2>&1; then
    (
        TMP_YAY="$(mktemp -d)"
        trap 'rm -rf "$TMP_YAY"' EXIT
        GIT_TERMINAL_PROMPT=0 timeout 180 git clone https://aur.archlinux.org/yay-bin.git "$TMP_YAY/yay-bin" &&
            (cd "$TMP_YAY/yay-bin" && timeout 180 makepkg -si --noconfirm)
    ) || true
fi
if [[ ! -x /opt/zen-browser/zen ]] && ! command -v zen-browser >/dev/null 2>&1 && command -v yay >/dev/null 2>&1; then
    yay -S --noconfirm --needed zen-browser-bin || true
fi

_pk_mark 69 "Installation d'Antigravity 2.0..."
echo "[5/7] Installation d'Antigravity 2.0 (si présent dans les bundles)..."
AGY_BUNDLE=""
for cand in /var/tmp/pk_bundles/antigravity-2.0.tar.zst /tmp/pk_bundles/antigravity-2.0.tar.zst /run/archiso/bootmnt/Bundles/antigravity-2.0.tar.zst; do
    if [[ -f "$cand" ]]; then
        AGY_BUNDLE="$cand"
        break
    fi
done
if [[ -n "$AGY_BUNDLE" ]]; then
    mkdir -p "${TARGET_HOME}/.local/bin" "${TARGET_HOME}/.local/share/applications"
    tar --zstd --touch -C "${TARGET_HOME}" -xf "$AGY_BUNDLE"
    cat > "${TARGET_HOME}/.local/bin/antigravity-desktop" <<'AGYEOF'
#!/usr/bin/env bash
exec "$HOME/.local/share/antigravity-desktop/antigravity" --no-sandbox --ozone-platform-hint=auto "$@"
AGYEOF
    chmod 755 "${TARGET_HOME}/.local/bin/antigravity-desktop"
    ln -sfn "${TARGET_HOME}/.local/bin/antigravity-desktop" "${TARGET_HOME}/.local/bin/antigravity"
    for bin_p in "${TARGET_HOME}/.local/bin/agy" "${TARGET_HOME}/.local/bin/agy-free"; do
        [[ -f "$bin_p" ]] && chmod 755 "$bin_p" || true
    done
    cat > "${TARGET_HOME}/.local/share/applications/antigravity-desktop.desktop" <<EOF
[Desktop Entry]
Name=Antigravity 2.0
Comment=Google Antigravity Desktop Hub & Agent Orchestrator
GenericName=AI Agent Platform
Exec=${TARGET_HOME}/.local/bin/antigravity-desktop --no-sandbox --ozone-platform-hint=auto %U
Icon=${TARGET_HOME}/.local/share/antigravity-desktop/antigravity.png
Type=Application
StartupNotify=true
StartupWMClass=antigravity
Categories=Development;Utility;
Keywords=antigravity;agents;gemini;ai;hub;
MimeType=x-scheme-handler/antigravity;
EOF
    chmod 755 "${TARGET_HOME}/.local/share/applications/antigravity-desktop.desktop"
    sudo chown -R "${TARGET_USER}:${TARGET_USER}" "${TARGET_HOME}/.local" "${TARGET_HOME}/.gemini" "${TARGET_HOME}/.config/Antigravity" 2>/dev/null || true
    echo "  -> Antigravity 2.0 installé dans ${TARGET_HOME}/.local/share/antigravity-desktop"
else
    echo "  -> Bundle Antigravity 2.0 absent (ignoré)."
fi

_pk_mark 74 "Compilation moteurs natifs C / Rust..."
echo "[6/7] Compilation des binaires natifs C / Rust (pk-sysinfo, pk-wall, pk-fx, pk-walld, pkctl-fast)..."
bash "$REPO_ROOT/native/build.sh"

_pk_mark 80 "Déploiement Project_K & profil Zen live..."
echo "[7/7] Déploiement Project_K (mode=${PK_MODE}, steam=${WITH_STEAM})..."
bash "$REPO_ROOT/install.sh" --full --home "$TARGET_HOME"

mkdir -p "${TARGET_HOME}/.config/project_k"
if [[ "$PK_MODE" == "server" ]]; then
    cat > "${TARGET_HOME}/.config/project_k/edition.json" <<'EOF'
{"edition": "server", "tty_only": true, "steam": false}
EOF
elif [[ "$WITH_STEAM" == "1" ]]; then
    sudo pacman -S --noconfirm --needed steam gamemode mangohud lib32-mesa vulkan-icd-loader lib32-vulkan-icd-loader || true
    cat > "${TARGET_HOME}/.config/project_k/edition.json" <<'EOF'
{"edition": "normal", "tty_only": false, "steam": true}
EOF
else
    cat > "${TARGET_HOME}/.config/project_k/edition.json" <<'EOF'
{"edition": "normal", "tty_only": false, "steam": false}
EOF
fi
chown -R "${TARGET_USER}:${TARGET_USER}" "${TARGET_HOME}/.config/project_k" || true

# PATH utilisateur (~/.local/bin) + Prompt Zsh épuré
for _rc in "${TARGET_HOME}/.bashrc" "${TARGET_HOME}/.zshrc"; do
    [[ -f "$_rc" ]] || touch "$_rc"
    if ! grep -q 'HOME/.local/bin' "$_rc"; then
        cat >> "$_rc" <<'PATHPK'

export PATH="$HOME/.local/bin:$PATH"
PATHPK
    fi
    chown "${TARGET_USER}:${TARGET_USER}" "$_rc" || true
done

if [[ -f "${TARGET_HOME}/.zshrc" ]]; then
    sed -i 's/^ZSH_THEME=.*/ZSH_THEME="robbyrussell"/' "${TARGET_HOME}/.zshrc" || true
    if ! grep -q 'ZSH_THEME_GIT_PROMPT_DIRTY' "${TARGET_HOME}/.zshrc"; then
        cat >> "${TARGET_HOME}/.zshrc" <<'ZSHPK'

# Project_K — Prompt Ubuntu épuré
ZSH_THEME_GIT_PROMPT_PREFIX="%F{242}git:(%F{248}"
ZSH_THEME_GIT_PROMPT_SUFFIX="%F{242})%f "
ZSH_THEME_GIT_PROMPT_DIRTY="%F{red}✗%f"
ZSH_THEME_GIT_PROMPT_CLEAN=""
PROMPT='%F{red}➜  %c $(git_prompt_info)%f'
ZSHPK
    fi
    chown "${TARGET_USER}:${TARGET_USER}" "${TARGET_HOME}/.zshrc" || true
fi

for _rc in "${TARGET_HOME}/.bashrc" "${TARGET_HOME}/.zshrc"; do
    [[ -f "$_rc" ]] || continue
    if ! grep -q 'PK_FETCH_SHLVL' "$_rc"; then
        cat >> "$_rc" <<'PKFETCH'

# Project_K — Tarot Fastfetch
if [[ $- == *i* && "${PK_NO_FETCH:-0}" != "1" && "${PK_FETCH_SHLVL:-0}" != "$SHLVL" && -x "$HOME/.config/project_k/overlay-os/fastfetch/pk-fetch.sh" ]]; then
    PK_FETCH_SHLVL="$SHLVL"
    "$HOME/.config/project_k/overlay-os/fastfetch/pk-fetch.sh"
fi
PKFETCH
        chown "${TARGET_USER}:${TARGET_USER}" "$_rc" || true
    fi
done

if [[ "$PK_MODE" != "server" ]]; then
    sudo tee /usr/local/bin/pk-start-hyprland >/dev/null <<'HYPREOF'
#!/usr/bin/env bash
export PATH="$HOME/.local/bin:$PATH"
export XDG_SESSION_TYPE=wayland
export XDG_CURRENT_DESKTOP=Hyprland
export MOZ_ENABLE_WAYLAND=1

if [[ -z "${XDG_RUNTIME_DIR:-}" || ! -d "${XDG_RUNTIME_DIR:-}" ]]; then
    if [[ -d "/run/user/$(id -u)" ]]; then
        export XDG_RUNTIME_DIR="/run/user/$(id -u)"
    else
        export XDG_RUNTIME_DIR="/tmp/pk-xdg-$(id -u)"
        mkdir -p "$XDG_RUNTIME_DIR"
        chmod 700 "$XDG_RUNTIME_DIR"
    fi
fi

LUA_CFG="$HOME/.config/project_k/overlay-os/hyprland.lua"
CONF_CFG="$HOME/.config/project_k/overlay-os/hyprland.conf"
LOG_FILE="/tmp/pk-hyprland.log"

pick_cfg() {
    if [[ -f "$LUA_CFG" ]] && command -v Hyprland >/dev/null 2>&1; then
        if XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/tmp}" Hyprland --verify-config -c "$LUA_CFG" 2>&1 | grep -qi "config ok"; then
            echo "$LUA_CFG"
            return 0
        fi
    fi
    if [[ -f "$CONF_CFG" ]]; then
        echo "$CONF_CFG"
        return 0
    fi
    echo "$LUA_CFG"
}

run_hl() {
    local cfg="$1"
    local t0 dt rc=0
    t0="$(date +%s)"
    if command -v start-hyprland >/dev/null 2>&1; then
        start-hyprland -- -c "$cfg" 2>&1 | tee "$LOG_FILE" || rc=${PIPESTATUS[0]}
    elif command -v Hyprland >/dev/null 2>&1; then
        Hyprland -c "$cfg" 2>&1 | tee "$LOG_FILE" || rc=${PIPESTATUS[0]}
    else
        echo "ERREUR : Hyprland introuvable." | tee "$LOG_FILE"
        rc=127
    fi
    dt=$(( $(date +%s) - t0 ))
    if (( rc == 0 && dt >= 5 )); then
        return 0
    fi
    echo ""
    echo "╔══════════════════════════════════════════════════════════════════╗"
    echo "║  Hyprland s'est arrêté (code=${rc}, durée=${dt}s) — Diagnostic   ║"
    echo "╚══════════════════════════════════════════════════════════════════╝"
    tail -n 25 "$LOG_FILE" 2>/dev/null || true
    echo ""
    echo "  [1] Relancer avec hyprland.conf"
    echo "  [2] Relancer avec hyprland.lua"
    echo "  [3] Ouvrir le shell TTY"
    read -r -p "Choix [1-3] : " _hc || _hc="3"
    case "${_hc:-3}" in
        1) run_hl "$CONF_CFG" ;;
        2) run_hl "$LUA_CFG" ;;
        *) return "$rc" ;;
    esac
}

run_hl "$(pick_cfg)"
HYPREOF
    sudo chmod 755 /usr/local/bin/pk-start-hyprland

    sudo mkdir -p /etc/greetd
    sudo tee /etc/greetd/config.toml >/dev/null <<EOF
[terminal]
vt = 1

[initial_session]
command = "/usr/local/bin/pk-start-hyprland"
user = "${TARGET_USER}"

[default_session]
command = "agreety --cmd /usr/local/bin/pk-start-hyprland"
user = "greeter"
EOF
    if _is_chroot; then
        sudo env SYSTEMD_IN_CHROOT=1 systemctl enable greetd
    else
        sudo systemctl enable greetd
    fi
fi
_pk_mark 83 "Configuration Hyprland & greetd terminée"

echo ""
echo "Arch Linux + Project_K prêt !"
echo "  - Apps incluses : Zen Browser (profil à jour), Discord, KeePassXC, Antigravity 2.0."
echo "  - Installer Steam en option : sudo pacman -S steam"
echo "  - Mettre à jour tout le système : yay"
echo "  - Redémarrer pour entrer directement sous Hyprland + Project_K."
