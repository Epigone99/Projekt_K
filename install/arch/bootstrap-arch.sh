#!/usr/bin/env bash
# ══════════════════════════════════════════════════════════════════════
# PROJECT_K — BOOTSTRAP COMPLET ARCH LINUX (Hyprland + Zen + Steam-ready)
# À exécuter uniquement sur une installation Arch Linux cible.
# ══════════════════════════════════════════════════════════════════════
set -euo pipefail

if ! command -v pacman >/dev/null 2>&1; then
    echo "Erreur : ce script est destiné à Arch Linux (pacman introuvable)." >&2
    exit 1
fi

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TARGET_USER="${SUDO_USER:-$USER}"
TARGET_HOME="$(eval echo "~$TARGET_USER")"
PK_MODE="${1:-}"
if [[ "$PK_MODE" == "--mode" ]]; then
    PK_MODE="${2:-}"
fi

if [[ -z "$PK_MODE" ]]; then
    echo "╔══════════════════════════════════════════════════════════════════╗"
    echo "║         PROJECT_K ARCH // CHOIX DU MODE D'INSTALLATION           ║"
    echo "╠══════════════════════════════════════════════════════════════════╣"
    echo "║  [1] normal  — Bureau Hyprland + Zen + Discord + Steam + Outils  ║"
    echo "║  [2] server  — TTY Only (Serveur console pure, sans GUI)         ║"
    echo "╚══════════════════════════════════════════════════════════════════╝"
    read -r -p "Mode [1/2] (défaut = 1) : " _m || true
    case "${_m:-1}" in
        2|3|server|tty) PK_MODE="server" ;;
        *) PK_MODE="normal" ;;
    esac
fi

echo "[1/6] Activation du dépôt [multilib] (Steam / 32-bit)..."
if grep -qE '^\s*#\s*\[multilib\]' /etc/pacman.conf; then
    sudo sed -i '/^\s*#\s*\[multilib\]/,+1 s/^\s*#\s*//' /etc/pacman.conf
fi

echo "[2/6] Mise à jour et installation des paquets Arch..."
sudo pacman -Syu --noconfirm --needed \
    base-devel git curl rsync efibootmgr \
    hyprland hyprlock hypridle xdg-desktop-portal-hyprland xdg-desktop-portal-gtk \
    kitty wofi mako grim slurp wl-clipboard cliphist fastfetch chafa \
    pipewire wireplumber pipewire-pulse pipewire-alsa playerctl \
    brightnessctl power-profiles-daemon networkmanager bluez bluez-utils \
    keepassxc rclone greetd neovim ripgrep fd discord \
    python python-gobject python-cairo python-pillow python-cryptography python-beautifulsoup4 python-pip \
    webp-pixbuf-loader swaybg \
    gtk3 gtk-layer-shell webkit2gtk-4.1 vte3 \
    gstreamer gst-plugins-base gst-plugins-good gst-plugins-bad \
    mpv ffmpeg gcc rust pkgconf ttf-jetbrains-mono ttf-dejavu

echo "[3/6] Activation des services système + droits sudo Agent IA Project_K..."
if [[ -d /run/systemd/system ]]; then
    sudo systemctl enable --now NetworkManager bluetooth power-profiles-daemon
else
    sudo systemctl enable NetworkManager bluetooth power-profiles-daemon
fi
echo "${TARGET_USER} ALL=(ALL) NOPASSWD: ALL" | sudo tee /etc/sudoers.d/99-project-k-ai >/dev/null
sudo chmod 440 /etc/sudoers.d/99-project-k-ai

echo "[4/6] Installation de yay (AUR) + Zen Browser..."
if ! command -v yay >/dev/null 2>&1; then
    TMP_YAY="$(mktemp -d)"
    git clone https://aur.archlinux.org/yay-bin.git "$TMP_YAY/yay-bin"
    (cd "$TMP_YAY/yay-bin" && makepkg -si --noconfirm)
    rm -rf "$TMP_YAY"
fi
if ! command -v zen-browser >/dev/null 2>&1; then
    yay -S --noconfirm --needed zen-browser-bin || true
fi

echo "[5/6] Compilation des binaires natifs C / Rust (pk-sysinfo, pk-wall, pk-fx, pk-walld, pkctl-fast)..."
bash "$REPO_ROOT/native/build.sh"

echo "[6/6] Déploiement Project_K (mode=${PK_MODE})..."
bash "$REPO_ROOT/install.sh" --full --home "$TARGET_HOME"

mkdir -p "${TARGET_HOME}/.config/project_k"
if [[ "$PK_MODE" == "server" ]]; then
    cat > "${TARGET_HOME}/.config/project_k/edition.json" <<'EOF'
{"edition": "server", "tty_only": true, "steam": false}
EOF
else
    sudo pacman -S --noconfirm --needed steam gamemode mangohud lib32-mesa vulkan-icd-loader lib32-vulkan-icd-loader || true
    cat > "${TARGET_HOME}/.config/project_k/edition.json" <<'EOF'
{"edition": "normal", "tty_only": false, "steam": true}
EOF
fi
chown -R "${TARGET_USER}:${TARGET_USER}" "${TARGET_HOME}/.config/project_k" || true

# Prompt Zsh épuré aligné sur Ubuntu (robbyrussell + indicateur git minimal)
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
if [[ $- == *i* && "${PK_FETCH_SHLVL:-0}" != "$SHLVL" && -x "$HOME/.config/project_k/overlay-os/fastfetch/pk-fetch.sh" ]]; then
    PK_FETCH_SHLVL="$SHLVL"
    "$HOME/.config/project_k/overlay-os/fastfetch/pk-fetch.sh"
fi
PKFETCH
        chown "${TARGET_USER}:${TARGET_USER}" "$_rc" || true
    fi
done

if [[ "$PK_MODE" != "server" ]]; then
    sudo mkdir -p /etc/greetd
    sudo tee /etc/greetd/config.toml >/dev/null <<EOF
[terminal]
vt = 1

[default_session]
command = "start-hyprland -- -c ${TARGET_HOME}/.config/project_k/overlay-os/hyprland.lua"
user = "${TARGET_USER}"
EOF
    sudo systemctl enable greetd
fi

echo ""
echo "Arch Linux + Project_K prêt !"
echo "  - Installer Steam en 1 commande : sudo pacman -S steam"
echo "  - Mettre à jour tout le système : yay"
echo "  - Redémarrer pour entrer directement sous Hyprland + Project_K."
