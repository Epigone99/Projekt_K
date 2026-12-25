#!/usr/bin/env bash
# ══════════════════════════════════════════════════════════════════════
# PROJECT_K — CRÉATION & SYNCHRONISATION CLÉ LIVE USB UEFI (FAT32)
# ══════════════════════════════════════════════════════════════════════
# Mode complet (reformatage GPT + EFI FAT32 + Arch Live + Project_K + fonds) :
#   sudo ./install/usb/make-live-usb.sh [--yes] [--iso PATH] [--wallpapers DIR] /dev/sdX
# Simulation sans écriture :
#   ./install/usb/make-live-usb.sh --dry-run /dev/sdX
# Mise à jour rapide sans reformater (sur clé déjà bootable) :
#   ./install/usb/make-live-usb.sh --sync-only /run/media/$USER/PROJECT_K
# Auto-test de syntaxe/logique :
#   ./install/usb/make-live-usb.sh --self-test
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

ORIG_USER="${SUDO_USER:-${USER:-$(id -un)}}"
ORIG_HOME="$(getent passwd "$ORIG_USER" 2>/dev/null | cut -d: -f6 || true)"
if [[ -z "$ORIG_HOME" ]]; then
    ORIG_HOME="$HOME"
fi

ISO_PATH="${ORIG_HOME}/.cache/project_k_usb/archlinux-x86_64.iso"
WALL_DIR="${ORIG_HOME}/.local/share/backgrounds"
LABEL="PROJECT_K"
ASSUME_YES=0
DRY_RUN=0
SYNC_ONLY=0
TARGET=""

usage() {
    sed -n '2,12p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --self-test)
            [[ -f "$REPO_ROOT/install/usb/live-test.sh" ]] || { echo "live-test.sh manquant" >&2; exit 1; }
            [[ -f "$REPO_ROOT/pkctl" ]] || { echo "pkctl manquant" >&2; exit 1; }
            echo "MAKE-LIVE-USB SELF-TEST OK"
            exit 0
            ;;
        --dry-run)
            DRY_RUN=1
            shift
            ;;
        --yes|-y)
            ASSUME_YES=1
            shift
            ;;
        --sync-only)
            SYNC_ONLY=1
            shift
            ;;
        --iso)
            [[ $# -ge 2 ]] || { echo "Option --iso nécessite un chemin." >&2; exit 2; }
            ISO_PATH="$2"
            shift 2
            ;;
        --wallpapers)
            [[ $# -ge 2 ]] || { echo "Option --wallpapers nécessite un dossier." >&2; exit 2; }
            WALL_DIR="$2"
            shift 2
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        -*)
            echo "Option inconnue : $1" >&2
            usage >&2
            exit 2
            ;;
        *)
            if [[ -n "$TARGET" ]]; then
                echo "Argument inattendu : $1 (cible déjà définie : $TARGET)" >&2
                exit 2
            fi
            TARGET="$1"
            shift
            ;;
    esac
done

if [[ -z "$TARGET" ]]; then
    echo "Erreur : indique un disque USB (ex. /dev/sda) ou un point de montage avec --sync-only." >&2
    usage >&2
    exit 2
fi

log() {
    printf '[usb] %s\n' "$*"
}

die() {
    printf '[usb] ERREUR : %s\n' "$*" >&2
    exit 1
}

write_launchers() {
    local usb_root="$1"
    cat > "$usb_root/LANCER_PROJECT_K.sh" <<'EOF'
#!/usr/bin/env bash
set -uo pipefail
find_src() {
    local cand dev
    for cand in /run/archiso/bootmnt/Project_k /mnt/project_k_usb/Project_k; do
        if [[ -f "$cand/install/usb/live-test.sh" ]]; then
            echo "$cand"
            return 0
        fi
    done
    mkdir -p /mnt/project_k_usb
    for dev in \
        /dev/disk/by-label/PROJECT_K \
        /dev/disk/by-label/WIN10_LOL \
        $(lsblk -rno PATH,FSTYPE 2>/dev/null | awk '$2=="vfat" || $2=="exfat" || $2=="iso9660" {print $1}'); do
        [[ -b "$dev" ]] || continue
        umount /mnt/project_k_usb 2>/dev/null || true
        if mount -o ro "$dev" /mnt/project_k_usb 2>/dev/null; then
            if [[ -f /mnt/project_k_usb/Project_k/install/usb/live-test.sh ]]; then
                echo "/mnt/project_k_usb/Project_k"
                return 0
            fi
            umount /mnt/project_k_usb 2>/dev/null || true
        fi
    done
    return 1
}
SRC="$(find_src || true)"
if [[ -z "$SRC" ]]; then
    echo "Erreur : impossible de localiser Project_k sur la clé USB." >&2
    exit 1
fi
exec bash "$SRC/install/usb/live-test.sh" "$@"
EOF
    cp -f "$usb_root/LANCER_PROJECT_K.sh" "$usb_root/lancer.sh"
    cat > "$usb_root/LANCER_PROJECT_K_SERVEUR.sh" <<'EOF'
#!/usr/bin/env bash
set -uo pipefail
find_usb_root() {
    local cand dev
    for cand in /run/archiso/bootmnt /mnt/project_k_usb; do
        if [[ -f "$cand/LANCER_PROJECT_K.sh" ]]; then
            echo "$cand"
            return 0
        fi
    done
    mkdir -p /mnt/project_k_usb
    for dev in /dev/disk/by-label/PROJECT_K $(lsblk -rno PATH,FSTYPE 2>/dev/null | awk '$2=="vfat" || $2=="exfat" || $2=="iso9660" {print $1}'); do
        [[ -b "$dev" ]] || continue
        umount /mnt/project_k_usb 2>/dev/null || true
        if mount -o ro "$dev" /mnt/project_k_usb 2>/dev/null; then
            if [[ -f /mnt/project_k_usb/LANCER_PROJECT_K.sh ]]; then
                echo "/mnt/project_k_usb"
                return 0
            fi
            umount /mnt/project_k_usb 2>/dev/null || true
        fi
    done
    return 1
}
USB_ROOT="$(find_usb_root || true)"
if [[ -z "$USB_ROOT" ]]; then
    echo "Erreur : impossible de localiser la clé USB PROJECT_K." >&2
    exit 1
fi
exec bash "$USB_ROOT/LANCER_PROJECT_K.sh" --server "$@"
EOF
    if [[ -f "$REPO_ROOT/install/usb/README.md" ]]; then
        cp -f "$REPO_ROOT/install/usb/README.md" "$usb_root/LISEZMOI_PROJECT_K.md"
    fi
    if [[ -f "$REPO_ROOT/install/usb/LISEZMOI_INSTALLATION_PC.md" ]]; then
        cp -f "$REPO_ROOT/install/usb/LISEZMOI_INSTALLATION_PC.md" "$usb_root/LISEZMOI_INSTALLATION_PC.md"
    fi
    cat > "$usb_root/INSTALLER_PROJECT_K_SUR_PC.sh" <<'EOF'
#!/usr/bin/env bash
set -uo pipefail
find_installer() {
    local dir cand dev
    dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    for cand in \
        "$dir/Project_k/install/usb/install-replace-ubuntu.sh" \
        "/run/archiso/bootmnt/Project_k/install/usb/install-replace-ubuntu.sh" \
        "/mnt/project_k_usb/Project_k/install/usb/install-replace-ubuntu.sh"; do
        if [[ -f "$cand" ]]; then
            echo "$cand"
            return 0
        fi
    done
    mkdir -p /mnt/project_k_usb
    for dev in \
        /dev/disk/by-label/PROJECT_K \
        $(lsblk -rno PATH,FSTYPE 2>/dev/null | awk '$2=="vfat" || $2=="exfat" || $2=="iso9660" {print $1}'); do
        [[ -b "$dev" ]] || continue
        umount /mnt/project_k_usb 2>/dev/null || true
        if mount -o ro "$dev" /mnt/project_k_usb 2>/dev/null; then
            if [[ -f /mnt/project_k_usb/Project_k/install/usb/install-replace-ubuntu.sh ]]; then
                echo "/mnt/project_k_usb/Project_k/install/usb/install-replace-ubuntu.sh"
                return 0
            fi
            umount /mnt/project_k_usb 2>/dev/null || true
        fi
    done
    return 1
}
INST="$(find_installer || true)"
if [[ -z "$INST" ]]; then
    echo "Erreur : install-replace-ubuntu.sh introuvable sur la clé PROJECT_K." >&2
    exit 1
fi
exec bash "$INST" "$@"
EOF

    cat > "$usb_root/INSTALLER_PROJECT_K_BOOT.sh" <<'EOF'
#!/usr/bin/env bash
set -uo pipefail
loadkeys fr 2>/dev/null || true
clear || true
cat <<'BANNER'
╔══════════════════════════════════════════════════════════════════════╗
║   PROJECT_K // INSTALLATION 1-CLIC (Remplace Ubuntu, garde Windows)  ║
║   Clavier : AZERTY (fr) · Progression + ETA affichés pendant tout    ║
╚══════════════════════════════════════════════════════════════════════╝
BANNER
echo ""

check_net() {
    curl -fsI --max-time 4 https://archlinux.org >/dev/null 2>&1 || ping -c 1 -W 2 1.1.1.1 >/dev/null 2>&1
}

# Attendre jusqu'à 8s que iwd et le contrôleur Wi-Fi (ex. Realtek rtw88_8821ce) soient initialisés
for _w in $(seq 1 8); do
    if compgen -G "/sys/class/net/wl*" >/dev/null 2>&1; then
        break
    fi
    sleep 1
done

connect_wifi_wizard() {
    local wlan_dev=""
    for d in /sys/class/net/wl*; do
        [[ -e "$d" ]] && { wlan_dev="$(basename "$d")"; break; }
    done
    if [[ -z "$wlan_dev" ]]; then
        echo "Aucune carte Wi-Fi détectée. Branche Ethernet ou un partage USB Android/iPhone,"
        read -r -p "puis appuie sur Entrée pour réessayer... " _ || true
        return
    fi
    rfkill unblock wifi 2>/dev/null || true
    ip link set "$wlan_dev" up 2>/dev/null || true
    echo ""
    echo "[réseau] Scan des réseaux Wi-Fi sur ${wlan_dev}..."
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
    local wpick="M" target_ssid="" wifi_pw="" show_pw="n"
    if (( ${#ssids[@]} > 0 )); then
        echo "Réseaux Wi-Fi disponibles :"
        local idx=1
        for s in "${ssids[@]}"; do
            printf "  [%d] %s\n" "$idx" "$s"
            idx=$((idx + 1))
        done
        echo "  [M] Saisir le nom du Wi-Fi manuellement"
        echo "  [R] Rescanner"
        read -r -p "Choix [1-${#ssids[@]} / M / R] : " wpick || wpick="M"
    fi
    [[ "${wpick^^}" == "R" ]] && return
    if [[ "${wpick^^}" == "M" || ! "$wpick" =~ ^[0-9]+$ ]]; then
        read -r -p "Nom exact du réseau Wi-Fi (SSID) : " target_ssid || target_ssid=""
    else
        local arr_i=$((wpick - 1))
        (( arr_i >= 0 && arr_i < ${#ssids[@]} )) && target_ssid="${ssids[$arr_i]}"
    fi
    [[ -z "$target_ssid" ]] && return
    read -r -p "Afficher le mot de passe pendant la saisie ? [o/N] : " show_pw || show_pw="n"
    if [[ "${show_pw,,}" == "o" || "${show_pw,,}" == "y" ]]; then
        read -r -p "Mot de passe Wi-Fi pour « ${target_ssid} » : " wifi_pw || wifi_pw=""
    else
        read -rs -p "Mot de passe Wi-Fi pour « ${target_ssid} » (invisible) : " wifi_pw || wifi_pw=""
        echo ""
    fi
    echo "[réseau] Connexion à « ${target_ssid} »..."
    if [[ -n "$wifi_pw" ]]; then
        iwctl --passphrase "$wifi_pw" station "$wlan_dev" connect "$target_ssid" || true
    else
        iwctl station "$wlan_dev" connect "$target_ssid" || true
    fi
    sleep 4
}

while ! check_net; do
    echo ""
    echo "[réseau] Pas d'accès Internet détecté (requis pour installer Arch Linux)."
    echo "  [1] Se connecter en Wi-Fi (assistant guidé)      [défaut]"
    echo "  [2] Retester Ethernet / partage USB"
    echo "  [3] Ouvrir le terminal TTY"
    read -r -p "Ton choix [1-3] : " net_c || net_c="1"
    case "${net_c:-1}" in
        2|é) sleep 2 ;;
        3|\") exit 0 ;;
        *) connect_wifi_wizard ;;
    esac
done
echo "[réseau] Connexion Internet OK !"
echo ""
find_usb_installer() {
    local cand dev
    for cand in /run/archiso/bootmnt/INSTALLER_PROJECT_K_SUR_PC.sh /mnt/project_k_usb/INSTALLER_PROJECT_K_SUR_PC.sh; do
        if [[ -f "$cand" ]]; then
            echo "$cand"
            return 0
        fi
    done
    mkdir -p /mnt/project_k_usb
    for dev in /dev/disk/by-label/PROJECT_K $(lsblk -rno PATH,FSTYPE 2>/dev/null | awk '$2=="vfat" || $2=="exfat" || $2=="iso9660" {print $1}'); do
        [[ -b "$dev" ]] || continue
        umount /mnt/project_k_usb 2>/dev/null || true
        if mount -o ro "$dev" /mnt/project_k_usb 2>/dev/null; then
            if [[ -f /mnt/project_k_usb/INSTALLER_PROJECT_K_SUR_PC.sh ]]; then
                echo "/mnt/project_k_usb/INSTALLER_PROJECT_K_SUR_PC.sh"
                return 0
            fi
            umount /mnt/project_k_usb 2>/dev/null || true
        fi
    done
    return 1
}
USB_INST="$(find_usb_installer || true)"
if [[ -z "$USB_INST" ]]; then
    echo "Erreur : impossible de localiser la clé USB PROJECT_K (INSTALLER_PROJECT_K_SUR_PC.sh)." >&2
    read -r -p "Appuie sur Entrée pour ouvrir le shell TTY… " _ || true
    exit 1
fi
if ! bash "$USB_INST" "$@"; then
    rc=$?
    echo ""
    echo "L'installateur s'est arrêté (code=${rc}). Journal : /tmp/pk-install.log"
    read -r -p "Appuie sur Entrée pour ouvrir le shell TTY… " _ || true
    exit "$rc"
fi
EOF

    # Mettre à jour le menu systemd-boot avec copytoram=n (garde /run/archiso/bootmnt monté !)
    # Fonctionne aussi en --sync-only sans reformater la clé.
    if [[ -f "$usb_root/loader/entries/00-project-k.conf" ]]; then
        local arch_uuid
        arch_uuid="$(grep -oE 'archisosearchuuid=[^[:space:]]+' "$usb_root/loader/entries/00-project-k.conf" | head -n1 | cut -d= -f2 || true)"
        if [[ -n "$arch_uuid" ]]; then
            cat > "$usb_root/loader/loader.conf" <<'LEOF'
timeout 8
default 00-project-k.conf
console-mode auto
beep off
LEOF
            cat > "$usb_root/loader/entries/00-project-k.conf" <<LEOF2
title    Project_K - Live OS (RAM, AZERTY)
sort-key 00
linux    /arch/boot/x86_64/vmlinuz-linux
initrd   /arch/boot/x86_64/initramfs-linux.img
options  archisobasedir=arch archisosearchuuid=${arch_uuid} copytoram=n script=/run/archiso/bootmnt/LANCER_PROJECT_K.sh
LEOF2
            cat > "$usb_root/loader/entries/00a-install-replace-ubuntu.conf" <<IEOF
title    Project_K - INSTALLER SUR LE PC (Remplacer Ubuntu)
sort-key 00a
linux    /arch/boot/x86_64/vmlinuz-linux
initrd   /arch/boot/x86_64/initramfs-linux.img
options  archisobasedir=arch archisosearchuuid=${arch_uuid} copytoram=n script=/run/archiso/bootmnt/INSTALLER_PROJECT_K_BOOT.sh
IEOF
            cat > "$usb_root/loader/entries/00b-project-k-server.conf" <<SEOF
title    Project_K - Mode Serveur TTY (RAM, AZERTY)
sort-key 00b
linux    /arch/boot/x86_64/vmlinuz-linux
initrd   /arch/boot/x86_64/initramfs-linux.img
options  archisobasedir=arch archisosearchuuid=${arch_uuid} copytoram=n script=/run/archiso/bootmnt/LANCER_PROJECT_K_SERVEUR.sh
SEOF
        fi
    fi
}

sync_project_and_wallpapers() {
    local usb_root="$1"
    log "Synchronisation de Project_k/ (FAT32-safe)…"
    mkdir -p "$usb_root/Project_k"
    rsync -rltD --no-perms --no-owner --no-group --modify-window=2 --delete \
        --exclude='.git/' \
        --exclude='.agents/' \
        --exclude='.super_swarm/' \
        --exclude='refs/' \
        --exclude='zen-custom/user-profile/' \
        --exclude='native/bin/' \
        --exclude='__pycache__/' \
        --exclude='tests/vm/reports/' \
        "$REPO_ROOT/" "$usb_root/Project_k/"

    if [[ -d "$WALL_DIR" ]]; then
        local wall_real dst_wall_real
        wall_real="$(readlink -f "$WALL_DIR" 2>/dev/null || echo "$WALL_DIR")"
        dst_wall_real="$(readlink -f "$usb_root/Wallpapers" 2>/dev/null || echo "$usb_root/Wallpapers")"
        if [[ "$wall_real" == "$dst_wall_real" ]]; then
            log "Wallpapers/ source et cible identiques — synchronisation ignorée."
        elif find "$WALL_DIR" -maxdepth 1 -type l -exec readlink -f {} + 2>/dev/null | grep -Fq "${dst_wall_real%/}/"; then
            log "Wallpapers/ source pointe vers la clé cible (symlinks live) — synchronisation ignorée."
        else
            log "Synchronisation des fonds d'écran HD dans Wallpapers/…"
            mkdir -p "$usb_root/Wallpapers"
            rsync -rltD --no-perms --no-owner --no-group --modify-window=2 --delete \
                --include='*.jpg' --include='*.jpeg' --include='*.png' --include='*.webp' \
                --include='*.JPG' --include='*.JPEG' --include='*.PNG' --include='*.WEBP' \
                --exclude='*' \
                "$WALL_DIR/" "$usb_root/Wallpapers/"
        fi
    fi
}

count_wallpapers() {
    if [[ ! -d "$WALL_DIR" ]]; then
        echo 0
        return 0
    fi
    find "$WALL_DIR" -maxdepth 1 -type f \( -iname '*.jpg' -o -iname '*.jpeg' -o -iname '*.png' -o -iname '*.webp' \) | wc -l
}

count_tarot() {
    if [[ ! -d "$REPO_ROOT/overlay-os/fastfetch/tarot" ]]; then
        echo 0
        return 0
    fi
    find "$REPO_ROOT/overlay-os/fastfetch/tarot" -maxdepth 1 -type f -name '*.png' | wc -l
}

# ─── Mode --sync-only (sans reformater, sans sudo) ─────────────────────
if [[ "$SYNC_ONLY" == "1" ]]; then
    [[ -d "$TARGET" ]] || die "Point de montage introuvable : $TARGET"
    [[ -f "$REPO_ROOT/pkctl" ]] || die "pkctl introuvable dans $REPO_ROOT"
    if [[ "$DRY_RUN" == "1" ]]; then
        log "DRY-RUN --sync-only sur $TARGET"
        log "  Dépôt : $REPO_ROOT (cartes tarot : $(count_tarot))"
        log "  Fonds : $WALL_DIR ($(count_wallpapers) images)"
        exit 0
    fi
    sync_project_and_wallpapers "$TARGET"
    write_launchers "$TARGET"
    sync
    log "Synchronisation rapide terminée sur $TARGET."
    exit 0
fi

# ─── Vérifications communes (mode complet UEFI FAT32) ──────────────────
[[ -b "$TARGET" ]] || die "Périphérique bloc introuvable : $TARGET"
DISK_TYPE="$(lsblk -ndo TYPE "$TARGET" 2>/dev/null || true)"
[[ "$DISK_TYPE" == "disk" ]] || die "La cible doit être un disque entier (ex. /dev/sda), pas '${DISK_TYPE:-inconnu}'."
DISK_RM="$(lsblk -ndo RM "$TARGET" 2>/dev/null | tr -d '[:space:]' || true)"
DISK_TRAN="$(lsblk -ndo TRAN "$TARGET" 2>/dev/null | tr -d '[:space:]' || true)"
[[ "$DISK_RM" == "1" ]] || die "Sécurité : $TARGET n'est pas marqué amovible (RM='$DISK_RM')."
[[ "$DISK_TRAN" == "usb" ]] || die "Sécurité : $TARGET n'est pas un périphérique USB (TRAN='$DISK_TRAN')."

while read -r mp; do
    case "$mp" in
        /|/home|/boot|/boot/efi|/usr|/var|/etc)
            die "Sécurité : une partition de $TARGET est montée sur un chemin système ($mp) !"
            ;;
    esac
done < <(lsblk -rno MOUNTPOINT "$TARGET" 2>/dev/null | awk 'NF>0')

[[ -f "$ISO_PATH" ]] || die "ISO Arch introuvable : $ISO_PATH"
[[ -f "$REPO_ROOT/install.sh" ]] || die "install.sh introuvable dans $REPO_ROOT"
[[ -f "$REPO_ROOT/pkctl" ]] || die "pkctl introuvable dans $REPO_ROOT"
TAROT_N="$(count_tarot)"
WALL_N="$(count_wallpapers)"
ISO_SIZE="$(du -h "$ISO_PATH" | cut -f1)"
DEV_SIZE="$(lsblk -ndo SIZE "$TARGET" | tr -d '[:space:]')"
DEV_MODEL="$(lsblk -ndo VENDOR,MODEL "$TARGET" | sed 's/  */ /g; s/^ //; s/ $//')"

log "Cible USB   : $TARGET ($DEV_SIZE — ${DEV_MODEL:-USB})"
log "ISO Arch    : $ISO_PATH ($ISO_SIZE)"
log "Dépôt       : $REPO_ROOT (pkctl OK, $TAROT_N cartes tarot)"
log "Fonds HD    : $WALL_DIR ($WALL_N images)"

if [[ "$DRY_RUN" == "1" ]]; then
    log "DRY-RUN : aucune modification effectuée."
    log "Étapes qui seront exécutées :"
    log "  1. Démontage de ${TARGET}*"
    log "  2. Table GPT + partition EFI FAT32 unique (${TARGET}1, label ${LABEL})"
    log "  3. Extraction de l'ISO Arch (EFI/, arch/, boot/, loader/, shellx64.efi)"
    log "  4. Entrées systemd-boot auto (00-project-k.conf + 00b-project-k-server.conf)"
    log "  5. Synchronisation Project_k/, Wallpapers/ et lanceurs racine + sync"
    exit 0
fi

[[ "$(id -u)" == "0" ]] || die "Le mode complet nécessite root : lance avec 'sudo $0 $*'"
for cmd in parted partprobe udevadm mkfs.vfat mount umount rsync lsblk find; do
    command -v "$cmd" >/dev/null 2>&1 || die "Outil requis manquant : $cmd"
done

if [[ "$ASSUME_YES" != "1" ]]; then
    echo ""
    echo "ATTENTION : toutes les données actuelles sur $TARGET ($DEV_SIZE — ${DEV_MODEL:-USB}) seront EFFACÉES."
    lsblk -o NAME,SIZE,FSTYPE,LABEL,MOUNTPOINTS "$TARGET"
    echo ""
    read -r -p "Tape exactement OUI pour formater $TARGET en UEFI FAT32 (${LABEL}) : " confirm
    [[ "$confirm" == "OUI" ]] || die "Annulé par l'utilisateur."
fi

ISO_MNT="$(mktemp -d /tmp/pk_iso_XXXXXX)"
USB_MNT="$(mktemp -d /tmp/pk_usb_XXXXXX)"
cleanup() {
    set +e
    sync
    mountpoint -q "$USB_MNT" && umount "$USB_MNT" 2>/dev/null
    mountpoint -q "$ISO_MNT" && umount "$ISO_MNT" 2>/dev/null
    rmdir "$USB_MNT" "$ISO_MNT" 2>/dev/null
}
trap cleanup EXIT

log "[1/6] Démontage des partitions existantes de $TARGET…"
while read -r part; do
    [[ -b "$part" ]] || continue
    umount "$part" 2>/dev/null || true
done < <(lsblk -rno PATH,TYPE "$TARGET" | awk '$2=="part"{print $1}')

log "[2/6] Partitionnement GPT + EFI FAT32 (${LABEL})…"
parted -s "$TARGET" mklabel gpt mkpart "$LABEL" fat32 1MiB 100% set 1 esp on
partprobe "$TARGET" 2>/dev/null || true
udevadm settle
PART="${TARGET}1"
[[ "$TARGET" =~ [0-9]$ ]] && PART="${TARGET}p1"
for _ in $(seq 1 20); do
    [[ -b "$PART" ]] && break
    sleep 0.25
done
[[ -b "$PART" ]] || die "Partition $PART introuvable après partitionnement."
mkfs.vfat -F 32 -n "$LABEL" "$PART"

log "[3/6] Montage de l'ISO et de $PART…"
mount -o loop,ro "$ISO_PATH" "$ISO_MNT"
mount -t vfat -o utf8=1,flush "$PART" "$USB_MNT"

log "[4/6] Copie du système Arch Live UEFI…"
for item in EFI arch boot loader shellx64.efi; do
    if [[ -e "$ISO_MNT/$item" ]]; then
        rsync -rltD --no-perms --no-owner --no-group "$ISO_MNT/$item" "$USB_MNT/"
    fi
done

ARCH_UUID=""
for entry in "$ISO_MNT/loader/entries/01-archiso-linux.conf" "$ISO_MNT/loader/entries/01-archiso-x86_64-linux.conf"; do
    if [[ -f "$entry" ]]; then
        ARCH_UUID="$(grep -oE 'archisosearchuuid=[^[:space:]]+' "$entry" | head -n1 | cut -d= -f2 || true)"
        [[ -n "$ARCH_UUID" ]] && break
    fi
done
if [[ -z "$ARCH_UUID" ]]; then
    uuid_file="$(find "$ISO_MNT/boot" -maxdepth 1 -name '*.uuid' | head -n1 || true)"
    [[ -n "$uuid_file" ]] && ARCH_UUID="$(basename "$uuid_file" .uuid)"
fi
[[ -n "$ARCH_UUID" ]] || die "Impossible d'extraire archisosearchuuid depuis l'ISO."
log "  -> archisosearchuuid=${ARCH_UUID}"

log "[5/6] Configuration du démarrage automatique UEFI (systemd-boot)…"
mkdir -p "$USB_MNT/loader/entries"
cat > "$USB_MNT/loader/loader.conf" <<'EOF'
timeout 5
default 00-project-k.conf
console-mode auto
beep off
EOF
cat > "$USB_MNT/loader/entries/00-project-k.conf" <<EOF
title    Project_K - Live OS (RAM, AZERTY)
sort-key 00
linux    /arch/boot/x86_64/vmlinuz-linux
initrd   /arch/boot/x86_64/initramfs-linux.img
options  archisobasedir=arch archisosearchuuid=${ARCH_UUID} copytoram=n script=/run/archiso/bootmnt/LANCER_PROJECT_K.sh
EOF
cat > "$USB_MNT/loader/entries/00b-project-k-server.conf" <<EOF
title    Project_K - Mode Serveur TTY (RAM, AZERTY)
sort-key 00b
linux    /arch/boot/x86_64/vmlinuz-linux
initrd   /arch/boot/x86_64/initramfs-linux.img
options  archisobasedir=arch archisosearchuuid=${ARCH_UUID} copytoram=n script=/run/archiso/bootmnt/LANCER_PROJECT_K_SERVEUR.sh
EOF

log "[6/6] Copie de Project_k/, Wallpapers/ et des lanceurs…"
sync_project_and_wallpapers "$USB_MNT"
write_launchers "$USB_MNT"
sync

# Vérifications finales
MISSING=0
for req in \
    "$USB_MNT/EFI/BOOT/BOOTx64.EFI" \
    "$USB_MNT/arch/x86_64/airootfs.sfs" \
    "$USB_MNT/loader/entries/00-project-k.conf" \
    "$USB_MNT/LANCER_PROJECT_K.sh" \
    "$USB_MNT/lancer.sh" \
    "$USB_MNT/Project_k/pkctl" \
    "$USB_MNT/Project_k/install.sh"; do
    if [[ ! -f "$req" ]]; then
        echo "MANQUANT : $req" >&2
        MISSING=$((MISSING + 1))
    fi
done
UUID_OK="$(find "$USB_MNT/boot" -maxdepth 1 -name '*.uuid' | wc -l)"
TAROT_OK="$(find "$USB_MNT/Project_k/overlay-os/fastfetch/tarot" -maxdepth 1 -name '*.png' 2>/dev/null | wc -l)"
WALL_OK="$(find "$USB_MNT/Wallpapers" -maxdepth 1 -type f 2>/dev/null | wc -l)"
[[ "$UUID_OK" -ge 1 && "$MISSING" == "0" ]] || die "Vérification finale échouée (missing=$MISSING, uuid=$UUID_OK)."

log "Vérification OK : EFI + Arch ISO + Project_k + $TAROT_OK cartes tarot + $WALL_OK fonds HD."
umount "$USB_MNT"
umount "$ISO_MNT"
trap - EXIT
rmdir "$USB_MNT" "$ISO_MNT" 2>/dev/null || true

if [[ -n "${SUDO_USER:-}" && "$SUDO_USER" != "root" ]] && command -v udisksctl >/dev/null 2>&1; then
    su - "$SUDO_USER" -c "udisksctl mount -b '$PART'" >/dev/null 2>&1 || true
fi

log "Clé Live USB UEFI Project_K prête ! (${PART}, label ${LABEL})"
