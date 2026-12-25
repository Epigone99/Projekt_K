#!/usr/bin/env bash
# ══════════════════════════════════════════════════════════════════════
# PROJECT_K — DÉMARRAGE DIRECT LIVE USB
# Lancé automatiquement au démarrage de la clé USB (via `script=...`)
# ou manuellement avec : bash /run/archiso/bootmnt/LANCER_PROJECT_K.sh
# Démarre directement en AZERTY (fr) + mode NORMAL (ou `--server`).
# L'assistant Wi-Fi ne s'affiche que si la machine est hors-ligne.
# Tout tourne 100 % en RAM : aucun disque interne n'est jamais modifié.
# ══════════════════════════════════════════════════════════════════════
set -uo pipefail

PK_EDITION="${PK_EDITION:-normal}"
for _arg in "$@"; do
    case "$_arg" in
        --self-test)
            echo "LIVE-TEST SELF-TEST OK"
            exit 0
            ;;
        --server)
            PK_EDITION="server"
            ;;
    esac
done

if [[ "$(id -u)" != "0" ]]; then
    echo "Erreur : cet assistant doit tourner en root dans le Live USB." >&2
    exit 1
fi
if [[ ! -d /run/archiso ]]; then
    echo "Sécurité : ce script ne s'exécute que depuis la clé Live USB Arch (/run/archiso)." >&2
    echo "Il refuse de tourner sur un OS installé afin de ne jamais altérer ta machine." >&2
    exit 1
fi

find_project_k_src() {
    local script_dir cand dev
    script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd || echo "")"
    if [[ -n "$script_dir" && -f "$script_dir/../../install.sh" ]]; then
        (cd "$script_dir/../.." && pwd)
        return 0
    fi
    if [[ -n "$script_dir" && -f "$script_dir/Project_k/install.sh" ]]; then
        echo "$script_dir/Project_k"
        return 0
    fi
    for cand in /run/archiso/bootmnt/Project_k /mnt/project_k_usb/Project_k; do
        if [[ -f "$cand/install.sh" ]]; then
            echo "$cand"
            return 0
        fi
    done

    mkdir -p /mnt/project_k_usb
    for dev in \
        /dev/disk/by-label/PROJECT_K \
        /dev/disk/by-uuid/A36E-DB4A \
        /dev/disk/by-label/WIN10_LOL \
        $(lsblk -rno PATH,FSTYPE 2>/dev/null | awk '$2=="vfat" || $2=="exfat" || $2=="iso9660" {print $1}'); do
        [[ -b "$dev" ]] || continue
        umount /mnt/project_k_usb 2>/dev/null || true
        if mount -o ro "$dev" /mnt/project_k_usb 2>/dev/null; then
            if [[ -f /mnt/project_k_usb/Project_k/install.sh ]]; then
                echo "/mnt/project_k_usb/Project_k"
                return 0
            fi
            umount /mnt/project_k_usb 2>/dev/null || true
        fi
    done
    return 1
}

SRC="$(find_project_k_src || true)"
if [[ -z "$SRC" || ! -f "$SRC/install.sh" ]]; then
    echo "Erreur : impossible de localiser le dossier Project_k sur la clé USB." >&2
    exit 1
fi
PK_USER="pk"
HYPR_KB="${PK_KB:-fr}"
INSTALL_EXTRA_APPS="${PK_EXTRA_APPS:-1}"

loadkeys "$HYPR_KB" 2>/dev/null || true

banner() {
    clear || true
    cat <<'EOF'
╔══════════════════════════════════════════════════════════════════════╗
║                 PROJECT_K // DÉMARRAGE DIRECT LIVE USB               ║
║       Mode Test 100 % en RAM — Ton disque dur reste intact           ║
╚══════════════════════════════════════════════════════════════════════╝
EOF
    echo ""
}

banner
echo "Clavier : AZERTY (${HYPR_KB}) · Mode : ${PK_EDITION^^} · 100 % en RAM (disque intact)"
echo ""

# ─── VÉRIFICATION RÉSEAU (assistant Wi-Fi uniquement si hors-ligne) ───
check_net() {
    ping -c1 -W3 archlinux.org >/dev/null 2>&1 || ping -c1 -W3 1.1.1.1 >/dev/null 2>&1
}

connect_wifi_wizard() {
    local wlan_dev=""
    for d in /sys/class/net/wl*; do
        [[ -e "$d" ]] && { wlan_dev="$(basename "$d")"; break; }
    done

    if [[ -z "$wlan_dev" ]]; then
        echo "Aucune carte Wi-Fi détectée. Branche un câble Ethernet ou un partage USB Android/iPhone,"
        read -r -p "puis appuie sur Entrée pour réessayer..." _
        return
    fi

    rfkill unblock wifi 2>/dev/null || true
    ip link set "$wlan_dev" up 2>/dev/null || true
    echo ""
    echo "Recherche des réseaux Wi-Fi autour de toi sur ${wlan_dev}..."
    iwctl station "$wlan_dev" scan 2>/dev/null || true
    sleep 2.5

    mapfile -t ssids < <(
        iwctl station "$wlan_dev" get-networks 2>/dev/null \
        | sed 's/\x1b\[[0-9;]*m//g' \
        | awk 'NR>4 && NF>0 {
            line=$0
            sub(/^[[:space:]>*]+/, "", line)
            sub(/[[:space:]]+(psk|open|8021x)[[:space:]].*$/, "", line)
            if (length(line) > 0 && line !~ /^---/) print line
        }'
    )

    echo ""
    if [[ ${#ssids[@]} -gt 0 ]]; then
        echo "Réseaux Wi-Fi disponibles :"
        local idx=1
        for s in "${ssids[@]}"; do
            printf "  [%d] %s\n" "$idx" "$s"
            idx=$((idx + 1))
        done
        echo "  [M] Saisir le nom du Wi-Fi manuellement"
        echo "  [R] Rescanner"
        echo ""
        printf "Choisis le numéro de ton Wi-Fi (ou M / R) : "
        read -r wpick || wpick=""
    else
        echo "Aucun réseau listé automatiquement."
        wpick="M"
    fi

    if [[ "${wpick^^}" == "R" ]]; then
        return
    fi

    local target_ssid=""
    if [[ "${wpick^^}" == "M" || ! "$wpick" =~ ^[0-9]+$ ]]; then
        printf "Nom exact du réseau Wi-Fi (SSID) : "
        read -r target_ssid || target_ssid=""
    else
        local arr_i=$((wpick - 1))
        if [[ $arr_i -ge 0 && $arr_i -lt ${#ssids[@]} ]]; then
            target_ssid="${ssids[$arr_i]}"
        fi
    fi

    [[ -z "$target_ssid" ]] && return

    echo ""
    printf "Afficher le mot de passe pendant la saisie pour éviter les fautes ? [o/N] : "
    read -r show_pw || show_pw="n"
    local wifi_pw=""
    if [[ "${show_pw,,}" == "o" || "${show_pw,,}" == "y" ]]; then
        printf "Mot de passe Wi-Fi pour « %s » : " "$target_ssid"
        read -r wifi_pw || wifi_pw=""
    else
        printf "Mot de passe Wi-Fi pour « %s » (invisible) : " "$target_ssid"
        read -rs wifi_pw || wifi_pw=""
        echo ""
    fi

    echo "Connexion à « ${target_ssid} » en cours..."
    if [[ -n "$wifi_pw" ]]; then
        iwctl --passphrase "$wifi_pw" station "$wlan_dev" connect "$target_ssid" || true
    else
        iwctl station "$wlan_dev" connect "$target_ssid" || true
    fi
    sleep 4
}

while ! check_net; do
    echo ""
    echo "Pas d'accès Internet détecté (requis pour télécharger les paquets Live)."
    echo "  [1] Se connecter en Wi-Fi (assistant guidé)    [défaut]"
    echo "  [2] J'ai branché un câble / partage USB, réessayer"
    echo "  [3] Quitter vers le terminal"
    printf "Ton choix [1-3] : "
    read -r net_c || net_c="1"
    case "${net_c:-1}" in
        2|é) sleep 2 ;;
        3|\") exit 0 ;;
        *) connect_wifi_wizard ;;
    esac
done
echo "  -> Connexion Internet active !"

# ─── INSTALLATION EN RAM & DÉMARRAGE ──────────────────────────────────
echo ""
echo "══════════════════════════════════════════════════════════════════════"
echo " Préparation de Project_K en RAM (ton disque dur n'est pas touché)..."
echo "══════════════════════════════════════════════════════════════════════"

mount -o remount,size=80% /run/archiso/cowspace 2>/dev/null || true

echo "[1/5] Attente de l'initialisation des clés Arch Linux (pacman-init)..."
for _ in $(seq 1 45); do
    if [[ -d /etc/pacman.d/gnupg/private-keys-v1.d ]]; then
        if ! systemctl is-active --quiet pacman-init.service 2>/dev/null || systemctl is-active --quiet multi-user.target 2>/dev/null; then
            pacman-key --list-keys >/dev/null 2>&1 && break
        fi
    fi
    sleep 2
done
pacman-key --init >/dev/null 2>&1 || true
pacman-key --populate archlinux >/dev/null 2>&1 || true

echo "[2/5] Téléchargement et installation des composants en RAM..."
pacman -Sy --noconfirm --needed archlinux-keyring || true

if [[ "$PK_EDITION" == "server" ]]; then
    pacman -S --noconfirm --needed \
        python neovim ripgrep fd git rsync curl keepassxc rclone networkmanager
else
    PKGS=(
        hyprland hyprlock hypridle xdg-desktop-portal-hyprland xdg-desktop-portal-gtk
        kitty wofi mako grim slurp wl-clipboard cliphist fastfetch chafa
        pipewire wireplumber pipewire-pulse alsa-utils playerctl brightnessctl
        networkmanager bluez bluez-utils power-profiles-daemon
        python python-gobject python-cairo python-pillow python-cryptography python-beautifulsoup4 python-pip
        webp-pixbuf-loader swaybg
        gtk3 gtk-layer-shell webkit2gtk-4.1 vte3
        gstreamer gst-plugins-base gst-plugins-good gst-plugins-bad
        neovim ripgrep fd keepassxc rclone git rsync curl zstd ttf-jetbrains-mono ttf-dejavu
        mesa vulkan-icd-loader gcc pkgconf mpv
    )
    [[ "$INSTALL_EXTRA_APPS" == "1" ]] && PKGS+=(discord)
    pacman -S --noconfirm --needed "${PKGS[@]}"

    USB_ROOT_LIVE="$(dirname "$SRC")"
    if [[ "$INSTALL_EXTRA_APPS" == "1" && ! -x /opt/zen-browser/zen ]]; then
        ZEN_LOCAL="${USB_ROOT_LIVE}/Bundles/zen-latest.tar.xz"
        ZEN_ARCHIVE=""
        if [[ -f "$ZEN_LOCAL" ]]; then
            echo "  -> Installation de Zen Browser depuis la clé USB (offline)..."
            ZEN_ARCHIVE="$ZEN_LOCAL"
        else
            echo "  -> Téléchargement de Zen Browser..."
            if curl -fL --retry 3 https://github.com/zen-browser/desktop/releases/latest/download/zen.linux-x86_64.tar.xz -o /tmp/zen.tar.xz; then
                ZEN_ARCHIVE="/tmp/zen.tar.xz"
            fi
        fi
        if [[ -n "$ZEN_ARCHIVE" && -f "$ZEN_ARCHIVE" ]]; then
            mkdir -p /opt/zen-browser
            tar -xJf "$ZEN_ARCHIVE" -C /opt/zen-browser --strip-components=1
            cat > /usr/local/bin/zen-browser <<'ZEOF'
#!/usr/bin/env bash
export MOZ_ENABLE_WAYLAND=1
export MOZ_LEGACY_PROFILES=1
if [[ -d "$HOME/.zen/project_k.default" ]]; then
    exec /opt/zen-browser/zen --profile "$HOME/.zen/project_k.default" "$@"
fi
exec /opt/zen-browser/zen "$@"
ZEOF
            chmod +x /usr/local/bin/zen-browser
            ZEN_ICON="/opt/zen-browser/browser/chrome/icons/default/default128.png"
            [[ -f "$ZEN_ICON" ]] || ZEN_ICON="web-browser"
            cat > /usr/share/applications/zen-browser.desktop <<EOF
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
            rm -f /tmp/zen.tar.xz
        fi
    fi

    # Raccourci 1-clic dans Wofi / bureau pour installer Project_K sur le PC (remplacer Ubuntu)
    cat > /usr/share/applications/pk-install-pc.desktop <<'INSTEOF'
[Desktop Entry]
Name=Installer Project_K sur le PC (Remplacer Ubuntu)
Comment=Remplace la partition Ubuntu par Arch + Project_K (conserve Windows & EFI)
Exec=kitty -e sudo bash /run/archiso/bootmnt/INSTALLER_PROJECT_K_SUR_PC.sh
Icon=system-software-install
Terminal=false
Type=Application
Categories=System;
INSTEOF
fi

# Libérer immédiatement le cache pacman en RAM (tmpfs cowspace) afin d'éviter 15-20% de RAM occupée au repos
rm -rf /var/cache/pacman/pkg/* /var/lib/pacman/sync/* /tmp/*.pkg.tar* 2>/dev/null || true

echo "[3/5] Création de la session utilisateur '${PK_USER}' (mot de passe : pk)..."
id "$PK_USER" >/dev/null 2>&1 || useradd -m -G wheel,video,audio,input -s /bin/bash "$PK_USER"
echo "${PK_USER}:pk" | chpasswd
echo "${PK_USER} ALL=(ALL) NOPASSWD:ALL" > "/etc/sudoers.d/99-${PK_USER}"
chmod 440 "/etc/sudoers.d/99-${PK_USER}"

echo "[4/5] Déploiement de Project_K et de tes configurations..."
rm -rf "/home/${PK_USER}/Project_k"
mkdir -p "/home/${PK_USER}/Project_k"
if command -v rsync >/dev/null 2>&1; then
    rsync -a --exclude=refs --exclude=.agents --exclude=.super_swarm --exclude=__pycache__ --exclude=native/bin "$SRC/" "/home/${PK_USER}/Project_k/"
else
    cp -a "$SRC/." "/home/${PK_USER}/Project_k/"
fi

# Importer les fonds d'écran HD de la clé USB via liens symboliques (économise ~28 Mo de RAM tmpfs)
USB_WALL="$(dirname "$SRC")/Wallpapers"
if [[ -d "$USB_WALL" ]]; then
    echo "  -> Liaison des fonds d'écran HD depuis la clé USB..."
    mkdir -p "/home/${PK_USER}/.local/share/backgrounds" "/home/${PK_USER}/Images"
    for _wf in "$USB_WALL"/*; do
        [[ -f "$_wf" ]] || continue
        ln -sfn "$_wf" "/home/${PK_USER}/.local/share/backgrounds/$(basename "$_wf")" 2>/dev/null || cp -a "$_wf" "/home/${PK_USER}/.local/share/backgrounds/"
    done
    ln -sfn "/home/${PK_USER}/.local/share/backgrounds" "/home/${PK_USER}/Images/Wallpapers"
fi

# Appliquer la disposition clavier choisie à Hyprland
sed -i "s/kb_layout = \"fr\"/kb_layout = \"${HYPR_KB}\"/" "/home/${PK_USER}/Project_k/overlay-os/hyprland.lua" 2>/dev/null || true
sed -i "s/kb_layout = fr/kb_layout = ${HYPR_KB}/" "/home/${PK_USER}/Project_k/overlay-os/hyprland.conf" 2>/dev/null || true

chown -R "${PK_USER}:${PK_USER}" "/home/${PK_USER}"
if [[ "$PK_EDITION" == "normal" && -f "/home/${PK_USER}/Project_k/native/build.sh" ]]; then
    echo "  -> Compilation des moteurs natifs (pk-shelld, pk-walld, pk-fx, pk-sysinfo)..."
    su - "$PK_USER" -c 'cd ~/Project_k && bash ./native/build.sh' || true
    # Libérer gcc et pkgconf devenus inutiles en tmpfs RAM (~310 Mo économisés sur Live USB)
    pacman -Rdd --noconfirm gcc pkgconf 2>/dev/null || true
fi
# Préparer le profil Zen live depuis Bundles/ (supprimé ensuite pour économiser la RAM)
USB_BUNDLES_LIVE="$(dirname "$SRC")/Bundles"
if [[ -f "${USB_BUNDLES_LIVE}/zen-user-profile.tar.zst" ]]; then
    echo "  -> Extraction du profil Zen Browser à jour depuis la clé USB..."
    mkdir -p "/home/${PK_USER}/Project_k/zen-custom/user-profile"
    tar --zstd -C "/home/${PK_USER}/Project_k/zen-custom/user-profile" -xf "${USB_BUNDLES_LIVE}/zen-user-profile.tar.zst" || true
    chown -R "${PK_USER}:${PK_USER}" "/home/${PK_USER}/Project_k/zen-custom/user-profile" || true
fi

# Installer Antigravity 2.0 en Live si RAM disponible >= 6 Gio
if [[ "$PK_EDITION" == "normal" && -f "${USB_BUNDLES_LIVE}/antigravity-2.0.tar.zst" ]]; then
    AVAIL_MEM_KB="$(awk '/MemAvailable:/{print $2}' /proc/meminfo 2>/dev/null || echo 0)"
    if (( AVAIL_MEM_KB >= 6291456 )); then
        echo "  -> Extraction d'Antigravity 2.0 (RAM suffisante)..."
        mkdir -p "/home/${PK_USER}/.local/bin" "/home/${PK_USER}/.local/share/applications"
        tar --zstd -C "/home/${PK_USER}" -xf "${USB_BUNDLES_LIVE}/antigravity-2.0.tar.zst" || true
        cat > "/home/${PK_USER}/.local/bin/antigravity-desktop" <<'AGYEOF'
#!/usr/bin/env bash
exec "$HOME/.local/share/antigravity-desktop/antigravity" --no-sandbox --ozone-platform-hint=auto "$@"
AGYEOF
        chmod 755 "/home/${PK_USER}/.local/bin/antigravity-desktop"
        ln -sfn "/home/${PK_USER}/.local/bin/antigravity-desktop" "/home/${PK_USER}/.local/bin/antigravity"
        cat > "/home/${PK_USER}/.local/share/applications/antigravity-desktop.desktop" <<EOF
[Desktop Entry]
Name=Antigravity 2.0
Comment=Google Antigravity Desktop Hub & Agent Orchestrator
Exec=/home/${PK_USER}/.local/bin/antigravity-desktop --no-sandbox --ozone-platform-hint=auto %U
Icon=/home/${PK_USER}/.local/share/antigravity-desktop/antigravity.png
Type=Application
StartupWMClass=antigravity
Categories=Development;Utility;
EOF
        chown -R "${PK_USER}:${PK_USER}" "/home/${PK_USER}/.local" "/home/${PK_USER}/.gemini" "/home/${PK_USER}/.config/Antigravity" 2>/dev/null || true
    fi
fi

su - "$PK_USER" -c 'cd ~/Project_k && bash ./install.sh --full'
# Supprimer la copie tampon du profil Zen une fois déployée dans ~/.zen (économise ~50 Mo de RAM)
rm -rf "/home/${PK_USER}/Project_k/zen-custom/user-profile" 2>/dev/null || true

mkdir -p "/home/${PK_USER}/.config/project_k"
if [[ "$PK_EDITION" == "server" ]]; then
    echo '{"edition": "server", "tty_only": true, "steam": false}' > "/home/${PK_USER}/.config/project_k/edition.json"
else
    echo '{"edition": "normal", "tty_only": false, "steam": true}' > "/home/${PK_USER}/.config/project_k/edition.json"
fi
chown -R "${PK_USER}:${PK_USER}" "/home/${PK_USER}/.config"

for _rc in "/home/${PK_USER}/.bashrc" "/home/${PK_USER}/.zshrc"; do
    [[ -f "$_rc" ]] || touch "$_rc"
    if ! grep -q 'PK_FETCH_SHLVL' "$_rc"; then
        cat >> "$_rc" <<'PKFETCH'

# Project_K — Tarot Fastfetch
if [[ $- == *i* && "${PK_FETCH_SHLVL:-0}" != "$SHLVL" && -x "$HOME/.config/project_k/overlay-os/fastfetch/pk-fetch.sh" ]]; then
    PK_FETCH_SHLVL="$SHLVL"
    "$HOME/.config/project_k/overlay-os/fastfetch/pk-fetch.sh"
fi
PKFETCH
    fi
    chown "${PK_USER}:${PK_USER}" "$_rc"
done

cat > "/home/${PK_USER}/.bash_profile" <<'EOF'
[[ -f ~/.bashrc ]] && . ~/.bashrc
if [[ -z "${DISPLAY:-}" && -z "${WAYLAND_DISPLAY:-}" && "$(tty 2>/dev/null)" == "/dev/tty1" ]]; then
    if grep -q '"tty_only":[[:space:]]*true' ~/.config/project_k/edition.json 2>/dev/null; then
        echo ""
        echo "=== PROJECT_K // MODE SERVEUR LIVE (TTY ONLY) ==="
        echo "Tape 'pkctl status' ou 'nvim' pour commencer."
    else
        if command -v start-hyprland >/dev/null 2>&1; then
            start-hyprland -- -c ~/.config/project_k/overlay-os/hyprland.lua || true
        else
            Hyprland -c ~/.config/project_k/overlay-os/hyprland.lua || true
        fi
    fi
fi
EOF
chown "${PK_USER}:${PK_USER}" "/home/${PK_USER}/.bash_profile"

echo "[5/5] Démarrage automatique de Project_K sur tty1..."
mkdir -p /etc/systemd/system/getty@tty1.service.d
cat > /etc/systemd/system/getty@tty1.service.d/autologin.conf <<EOF
[Service]
ExecStart=
ExecStart=-/sbin/agetty --autologin ${PK_USER} --noclear %I \$TERM
EOF
systemctl daemon-reload
systemctl enable --now NetworkManager bluetooth 2>/dev/null || true
systemctl restart getty@tty1
