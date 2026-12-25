#!/usr/bin/env bash
# ══════════════════════════════════════════════════════════════════════
# PROJECT_K — INSTALLATEUR BARE-METAL (remplace Ubuntu, préserve Windows & EFI)
# À exécuter UNIQUEMENT depuis la clé Live USB PROJECT_K démarrée en UEFI.
# ══════════════════════════════════════════════════════════════════════
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

DRY_RUN=0
SELF_TEST=0
RESTORE_BACKUP=1
ASSUME_YES=0
ROOT_PART=""
EFI_PART=""
TARGET_USER="projectk"
HOSTNAME_VAL="project-k"

log() { printf '[install] %s\n' "$*"; }
die() { printf '[install] ERREUR : %s\n' "$*" >&2; exit 1; }

is_forbidden_partition() {
    local fstype="${1:-}"
    local size_mib="${2:-0}"
    local parttype="${3:-}"
    local mnt="${4:-}"

    local ft_low pt_low
    ft_low="$(printf '%s' "$fstype" | tr '[:upper:]' '[:lower:]')"
    pt_low="$(printf '%s' "$parttype" | tr '[:upper:]' '[:lower:]')"

    # Ne jamais formater la racine courante, EFI, MSR (<64 MiB), Windows/NTFS/BitLocker, ni la clé USB
    if [[ "$mnt" == "/" || "$mnt" == "/boot" || "$mnt" == "/boot/efi" || "$mnt" == "/run/archiso/bootmnt" ]]; then
        return 0
    fi
    case "$ft_low" in
        vfat|fat|fat16|fat32|ntfs|bitlocker|exfat|crypto_luks|'')
            # Autoriser ext4/btrfs/xfs/f2fs uniquement
            if [[ "$ft_low" == "vfat" || "$ft_low" == "fat" || "$ft_low" == "fat16" || "$ft_low" == "fat32" || "$ft_low" == "ntfs" || "$ft_low" == "bitlocker" || "$ft_low" == "exfat" ]]; then
                return 0
            fi
            ;;
    esac
    if [[ "$pt_low" == "c12a7328-f81f-11d2-ba4b-00a0c93ec93b" || "$pt_low" == "e3c9e316-0b5c-4db8-817d-f92df00215ae" || "$pt_low" == "ebd0a0a2-b9e5-4433-87c0-68b6b72699c7" ]]; then
        return 0
    fi
    if [[ "$size_mib" =~ ^[0-9]+$ ]] && (( size_mib > 0 && size_mib < 4096 )); then
        return 0
    fi
    return 1
}

is_allowed_root_target() {
    local fstype="${1:-}"
    local size_mib="${2:-0}"
    local parttype="${3:-}"
    local mnt="${4:-}"
    local label="${5:-}"

    if is_forbidden_partition "$fstype" "$size_mib" "$parttype" "$mnt"; then
        return 1
    fi
    if [[ "$label" == "PROJECT_K" ]]; then
        return 1
    fi
    local ft_low
    ft_low="$(printf '%s' "$fstype" | tr '[:upper:]' '[:lower:]')"
    case "$ft_low" in
        ext4|btrfs|xfs|f2fs) return 0 ;;
        *) return 1 ;;
    esac
}

run_self_test() {
    # Windows BitLocker interdit
    if is_allowed_root_target "BitLocker" 87961 "" "" ""; then
        die "self-test: BitLocker ne doit jamais être autorisé"
    fi
    # NTFS Windows interdit
    if is_allowed_root_target "ntfs" 120000 "ebd0a0a2-b9e5-4433-87c0-68b6b72699c7" "" ""; then
        die "self-test: NTFS ne doit jamais être autorisé"
    fi
    # Partition EFI interdite
    if is_allowed_root_target "vfat" 1024 "c12a7328-f81f-11d2-ba4b-00a0c93ec93b" "" "EFI"; then
        die "self-test: EFI ne doit jamais être autorisé"
    fi
    # Partition MSR 16 MiB interdite
    if is_allowed_root_target "" 16 "e3c9e316-0b5c-4db8-817d-f92df00215ae" "" ""; then
        die "self-test: MSR 16 MiB ne doit jamais être autorisé"
    fi
    # Racine courante montée interdite
    if is_allowed_root_target "ext4" 399360 "" "/" ""; then
        die "self-test: / montée ne doit jamais être autorisée"
    fi
    # Clé Live USB PROJECT_K interdite
    if is_allowed_root_target "ext4" 60000 "" "" "PROJECT_K"; then
        die "self-test: clé PROJECT_K ne doit jamais être autorisée"
    fi
    # Partition ext4 Ubuntu démontée de 390 Go autorisée
    if ! is_allowed_root_target "ext4" 399360 "0fc63daf-8483-4772-8e79-3d69d8477de4" "" ""; then
        die "self-test: ext4 Ubuntu démontée devrait être autorisée"
    fi
    log "INSTALL-REPLACE-UBUNTU SELF-TEST OK"
    exit 0
}

while (( $# > 0 )); do
    case "$1" in
        --self-test) SELF_TEST=1; shift ;;
        --dry-run) DRY_RUN=1; shift ;;
        --no-backup) RESTORE_BACKUP=0; shift ;;
        --yes|-y) ASSUME_YES=1; shift ;;
        --root) ROOT_PART="${2:-}"; shift 2 ;;
        --efi) EFI_PART="${2:-}"; shift 2 ;;
        --user) TARGET_USER="${2:-projectk}"; shift 2 ;;
        --hostname) HOSTNAME_VAL="${2:-project-k}"; shift 2 ;;
        -h|--help)
            cat <<'EOF'
Usage: install-replace-ubuntu.sh [--dry-run] [--self-test] [--no-backup] [--yes] [--root /dev/nvme0n1p2] [--efi /dev/nvme0n1p1] [--user projectk] [--hostname project-k]
Remplace uniquement la partition Linux ext4 existante (Ubuntu) par Arch Linux + Project_K
(Discord, KeePassXC, Zen Browser à jour + profil, Antigravity 2.0, restauration Backup_Ubuntu),
tout en préservant intégralement la partition EFI et Windows (BitLocker/NTFS).
EOF
            exit 0
            ;;
        *) die "Option inconnue : $1" ;;
    esac
done

if (( SELF_TEST )); then
    run_self_test
fi

# Auto-détection douce des partitions (sans rien toucher)
detect_efi() {
    local dev fstype parttype label mnt
    while IFS= read -r dev; do
        [[ -b "$dev" ]] || continue
        fstype="$(lsblk -ndo FSTYPE "$dev" 2>/dev/null | head -n 1 | tr '[:upper:]' '[:lower:]' || true)"
        parttype="$(lsblk -ndo PARTTYPE "$dev" 2>/dev/null | head -n 1 | tr '[:upper:]' '[:lower:]' || true)"
        label="$(lsblk -ndo LABEL "$dev" 2>/dev/null | head -n 1 || true)"
        mnt="$(lsblk -ndo MOUNTPOINT "$dev" 2>/dev/null | head -n 1 || true)"
        if [[ "$fstype" == "vfat" && "$parttype" == "c12a7328-f81f-11d2-ba4b-00a0c93ec93b" && "$label" != "PROJECT_K" && "$mnt" != "/run/archiso/bootmnt" ]]; then
            echo "$dev"
            return 0
        fi
    done < <(lsblk -rpno PATH,TYPE 2>/dev/null | awk '$2=="part"{print $1}')
    return 1
}

detect_ubuntu_root() {
    local dev fstype label mnt bytes size_mib
    while IFS= read -r dev; do
        [[ -b "$dev" ]] || continue
        fstype="$(lsblk -ndo FSTYPE "$dev" 2>/dev/null | head -n 1 | tr '[:upper:]' '[:lower:]' || true)"
        label="$(lsblk -ndo LABEL "$dev" 2>/dev/null | head -n 1 || true)"
        mnt="$(lsblk -ndo MOUNTPOINT "$dev" 2>/dev/null | head -n 1 || true)"
        bytes="$(lsblk -bndo SIZE "$dev" 2>/dev/null | head -n 1 || echo 0)"
        [[ "$bytes" =~ ^[0-9]+$ ]] || bytes=0
        size_mib=$(( bytes / 1048576 ))
        if [[ "$fstype" == "ext4" && "$label" != "PROJECT_K" && "$mnt" != "/run/archiso/bootmnt" && "$mnt" != "/" && "$size_mib" -ge 4096 ]]; then
            echo "$dev"
            return 0
        fi
    done < <(lsblk -rpno PATH,TYPE 2>/dev/null | awk '$2=="part"{print $1}')
    return 1
}

[[ -n "$EFI_PART" ]] || EFI_PART="$(detect_efi || true)"
[[ -n "$ROOT_PART" ]] || ROOT_PART="$(detect_ubuntu_root || true)"

if (( DRY_RUN )); then
    log "MODE DRY-RUN (aucune écriture ni formatage)."
    log "Partition EFI détectée (PRÉSERVÉE, jamais formatée) : ${EFI_PART:-<non détectée>}"
    log "Partition Linux cible (remplacée par Project_K)     : ${ROOT_PART:-<non détectée>}"
    log "Utilisateur cible                                   : ${TARGET_USER}"
    log "Nom d'hôte cible                                    : ${HOSTNAME_VAL}"
    log "Partitions Windows/BitLocker/MSR                    : STRICTEMENT PRÉSERVÉES"
    exit 0
fi

[[ "$TARGET_USER" =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || die "Nom d'utilisateur invalide : $TARGET_USER"
[[ "$HOSTNAME_VAL" =~ ^[a-zA-Z0-9][a-zA-Z0-9-]{0,62}$ ]] || die "Nom d'hôte invalide : $HOSTNAME_VAL"

# Garde-fous d'exécution réelle (Live Arch UEFI uniquement)
[[ -d /sys/firmware/efi ]] || die "Démarrage UEFI requis (/sys/firmware/efi absent)."
[[ "$EUID" -eq 0 ]] || die "Exécute ce script en root (depuis le Live Arch UEFI)."
command -v pacstrap >/dev/null 2>&1 || die "pacstrap introuvable : exécute ce script depuis la clé Live USB PROJECT_K, jamais depuis Ubuntu."
[[ -n "$EFI_PART" && -b "$EFI_PART" ]] || die "Partition EFI introuvable (--efi /dev/...)."
[[ -n "$ROOT_PART" && -b "$ROOT_PART" ]] || die "Partition Linux cible introuvable (--root /dev/...)."

# Nettoyage éventuel d'un montage /mnt résiduel d'une tentative précédente
if mountpoint -q /mnt 2>/dev/null; then
    umount -R /mnt 2>/dev/null || umount -lR /mnt 2>/dev/null || true
fi

_inst_cleanup() {
    [[ "${BASHPID:-$$}" == "$$" ]] || return 0
    if mountpoint -q /mnt 2>/dev/null; then
        sync
        umount -R /mnt 2>/dev/null || umount -lR /mnt 2>/dev/null || true
    fi
}
trap _inst_cleanup EXIT

ROOT_FSTYPE="$(lsblk -ndo FSTYPE "$ROOT_PART" 2>/dev/null | head -n 1 || true)"
ROOT_BYTES="$(lsblk -bndo SIZE "$ROOT_PART" 2>/dev/null | head -n 1 || echo 0)"
ROOT_MIB="$(( ROOT_BYTES / 1048576 ))"
ROOT_PARTTYPE="$(lsblk -ndo PARTTYPE "$ROOT_PART" 2>/dev/null | head -n 1 || true)"
ROOT_MNT="$(lsblk -ndo MOUNTPOINT "$ROOT_PART" 2>/dev/null | head -n 1 || true)"
ROOT_LABEL="$(lsblk -ndo LABEL "$ROOT_PART" 2>/dev/null | head -n 1 || true)"

if ! is_allowed_root_target "$ROOT_FSTYPE" "$ROOT_MIB" "$ROOT_PARTTYPE" "$ROOT_MNT" "$ROOT_LABEL"; then
    die "REFUS DE SÉCURITÉ : $ROOT_PART (fstype=${ROOT_FSTYPE:-?}, ${ROOT_MIB} MiB, mnt=${ROOT_MNT:-none}, label=${ROOT_LABEL:-none}) ne peut pas être formatée."
fi

if [[ -f "$SCRIPT_DIR/pk-progress.sh" ]]; then
    # shellcheck source=/dev/null
    source "$SCRIPT_DIR/pk-progress.sh"
fi

log "═══ PLAN D'INSTALLATION PROJECT_K ═══"
log "  [REMPLACÉE]  $ROOT_PART (${ROOT_FSTYPE}, $(( ROOT_MIB / 1024 )) Go) -> formatée ext4 (PROJECT_K_ROOT)"
log "  [PRÉSERVÉE]  $EFI_PART (EFI vfat) -> montée sur /mnt/boot SANS formatage (Windows Boot Manager conservé)"
log "  [PRÉSERVÉES] Toutes les autres partitions (Windows BitLocker / MSR / clé USB PROJECT_K)"
log "  Utilisateur : $TARGET_USER | Hôte : $HOSTNAME_VAL"
log "  Applications: Project_K + Discord + KeePassXC + Zen Browser (profil à jour) + Antigravity 2.0"
log "  Restauration: $( (( RESTORE_BACKUP )) && echo 'Backup_Ubuntu/ activée (--keep-newer-files)' || echo 'désactivée (--no-backup)' )"
echo ""
if (( ! ASSUME_YES )); then
    read -r -p "Tape exactement 'INSTALLER PROJECT_K' pour confirmer : " CONFIRM
    [[ "$CONFIRM" == "INSTALLER PROJECT_K" ]] || die "Annulé par l'utilisateur."
fi

# Saisie anticipée du mot de passe (avant la barre de progression) pour une installation 100 % autonome
USER_PASS=""
if [[ -t 0 && -z "${PK_TARGET_PASSWORD:-}" ]]; then
    while true; do
        read -rs -p "Choisis le mot de passe pour '${TARGET_USER}' : " USER_PASS
        echo ""
        read -rs -p "Confirme le mot de passe pour '${TARGET_USER}' : " USER_PASS2
        echo ""
        if [[ -z "$USER_PASS" ]]; then
            echo "Le mot de passe ne peut pas être vide."
        elif [[ "$USER_PASS" != "$USER_PASS2" ]]; then
            echo "Les mots de passe ne correspondent pas, réessaie."
        else
            unset USER_PASS2
            break
        fi
    done
elif [[ -n "${PK_TARGET_PASSWORD:-}" ]]; then
    USER_PASS="$PK_TARGET_PASSWORD"
    unset PK_TARGET_PASSWORD
fi

# Vérification réseau basique
if ! (curl -fsI --max-time 5 https://archlinux.org >/dev/null 2>&1 || ping -c 1 -W 3 archlinux.org >/dev/null 2>&1 || ping -c 1 -W 3 1.1.1.1 >/dev/null 2>&1); then
    die "Connexion Internet requise (configure Wi-Fi avec iwctl ou branche Ethernet)."
fi

# Détection microcode CPU
UCODE_PKG=""
if grep -qi "authenticamd" /proc/cpuinfo; then
    UCODE_PKG="amd-ucode"
elif grep -qi "genuineintel" /proc/cpuinfo; then
    UCODE_PKG="intel-ucode"
fi

USB_ROOT="$(dirname "$REPO_ROOT")"
USB_WALLS="${USB_ROOT}/Wallpapers"
USB_BUNDLES="${USB_ROOT}/Bundles"
USB_BACKUP="${USB_ROOT}/Backup_Ubuntu"

_inst_step_1_fs() {
    if mountpoint -q /mnt 2>/dev/null; then
        umount -R /mnt 2>/dev/null || umount -lR /mnt 2>/dev/null || true
    fi
    local cur_mnt
    cur_mnt="$(lsblk -ndo MOUNTPOINT "$ROOT_PART" 2>/dev/null | head -n 1 || true)"
    if [[ -n "$cur_mnt" && "$cur_mnt" != "/" && "$cur_mnt" != "/run/archiso/bootmnt" ]]; then
        umount -R "$ROOT_PART" 2>/dev/null || true
    fi
    mkfs.ext4 -F -L PROJECT_K_ROOT "$ROOT_PART"
    mount "$ROOT_PART" /mnt
    mkdir -p /mnt/boot
    mount "$EFI_PART" /mnt/boot
    # Nettoyage ciblé des anciens artefacts Arch sur l'ESP (Windows/Ubuntu/EFI intacts)
    rm -f /mnt/boot/vmlinuz-linux \
          /mnt/boot/initramfs-linux.img \
          /mnt/boot/initramfs-linux-fallback.img \
          /mnt/boot/amd-ucode.img \
          /mnt/boot/intel-ucode.img \
          /mnt/boot/loader/entries/project-k.conf
}

_inst_step_2_pacstrap() {
    timedatectl set-ntp true 2>/dev/null || true
    for _ in $(seq 1 30); do
        if [[ "$(systemctl show -p SubState --value pacman-init.service 2>/dev/null || echo dead)" != "start" ]]; then
            break
        fi
        sleep 2
    done
    if ! pacman-key --list-keys >/dev/null 2>&1; then
        pacman-key --init || true
        pacman-key --populate archlinux || true
    fi
    pacman -Sy --noconfirm --needed archlinux-keyring || true

    local pac_pkgs=(base linux linux-firmware networkmanager sudo git vim base-devel efibootmgr zstd dosfstools)
    [[ -n "$UCODE_PKG" ]] && pac_pkgs+=("$UCODE_PKG")
    if ! pacstrap -K /mnt "${pac_pkgs[@]}"; then
        echo "[install] Nouvel essai pacstrap après resynchronisation..."
        pacman -Syy --noconfirm --needed archlinux-keyring || true
        pacstrap -K /mnt "${pac_pkgs[@]}" || return 1
    fi
    [[ -x /mnt/bin/bash && -f /mnt/boot/vmlinuz-linux ]] || { echo "ERREUR : pacstrap incomplet (bash ou vmlinuz-linux absent)." >&2; return 1; }
}

_inst_step_3_system() {
    genfstab -U /mnt >> /mnt/etc/fstab
    arch-chroot /mnt /bin/bash -euo pipefail -c "
ln -sf /usr/share/zoneinfo/Europe/Paris /etc/localtime
hwclock --systohc || true
if [[ ! -f /etc/pacman.d/gnupg/pubring.gpg ]] || [[ \"\$(stat -c %s /etc/pacman.d/gnupg/pubring.gpg 2>/dev/null || echo 0)\" -lt 50000 ]]; then
    pacman-key --init
    pacman-key --populate archlinux
fi
sed -i 's/^#fr_FR.UTF-8 UTF-8/fr_FR.UTF-8 UTF-8/' /etc/locale.gen
sed -i 's/^#en_US.UTF-8 UTF-8/en_US.UTF-8 UTF-8/' /etc/locale.gen
locale-gen
echo 'LANG=fr_FR.UTF-8' > /etc/locale.conf
echo 'KEYMAP=fr' > /etc/vconsole.conf
echo '${HOSTNAME_VAL}' > /etc/hostname
cat > /etc/hosts <<'HOSTS'
127.0.0.1   localhost
::1         localhost
127.0.1.1   ${HOSTNAME_VAL}.localdomain ${HOSTNAME_VAL}
HOSTS
SYSTEMD_IN_CHROOT=1 systemctl enable NetworkManager
useradd -m -G wheel,video,audio,input -s /bin/bash '${TARGET_USER}'
echo '${TARGET_USER} ALL=(ALL) NOPASSWD: ALL' > /etc/sudoers.d/10-wheel
chmod 440 /etc/sudoers.d/10-wheel
bootctl --path=/boot --no-variables install
"
    # Enregistrement natif de l'entrée UEFI hors chroot (efivars rw sur l'hôte live)
    bootctl --esp-path=/mnt/boot install || true
    local efi_disk efi_partnum efi_partuuid sd_boot_num cur_order new_order
    efi_disk="/dev/$(lsblk -ndo PKNAME "$EFI_PART" | head -n 1)"
    efi_partnum="$(cat "/sys/class/block/$(basename "$EFI_PART")/partition" 2>/dev/null || echo 1)"
    efi_partuuid="$(lsblk -ndo PARTUUID "$EFI_PART" | head -n 1 | tr '[:upper:]' '[:lower:]')"
    sd_boot_num="$(efibootmgr -v 2>/dev/null | awk -v pu="$efi_partuuid" '
        tolower($0) ~ /systemd-bootx64\.efi/ && (pu == "" || tolower($0) ~ pu) {
            if (match($1, /Boot([0-9A-Fa-f]{4})/, m)) { print m[1]; exit }
        }' || true)"
    if [[ -z "$sd_boot_num" && -b "$efi_disk" ]]; then
        efibootmgr --create --disk "$efi_disk" --part "$efi_partnum" \
            --label "Project_K (Arch Linux)" \
            --loader '\EFI\systemd\systemd-bootx64.efi' || true
        sd_boot_num="$(efibootmgr -v 2>/dev/null | awk -v pu="$efi_partuuid" '
            tolower($0) ~ /systemd-bootx64\.efi/ && (pu == "" || tolower($0) ~ pu) {
                if (match($1, /Boot([0-9A-Fa-f]{4})/, m)) { print m[1]; exit }
            }' || true)"
    fi
    if [[ -n "$sd_boot_num" ]]; then
        cur_order="$(efibootmgr 2>/dev/null | awk -F': ' '/^BootOrder:/ {print $2; exit}' || true)"
        if [[ -n "$cur_order" ]]; then
            # Placer sd_boot_num en tête sans dupliquer ni supprimer Windows Boot Manager
            new_order="$(echo "$cur_order" | tr ',' '\n' | awk -v id="$sd_boot_num" 'BEGIN{print id} toupper($0)!=toupper(id) && NF>0 {print $0}' | paste -sd, -)"
            efibootmgr -o "$new_order" || true
        fi
    fi

    local root_uuid
    root_uuid="$(blkid -s UUID -o value "$ROOT_PART")"
    mkdir -p /mnt/boot/loader/entries
    cat > /mnt/boot/loader/loader.conf <<'LOADER'
default  project-k.conf
timeout  4
console-mode max
editor   no
LOADER
    {
        printf 'title   Project_K (Arch Linux + Hyprland)\n'
        printf 'linux   /vmlinuz-linux\n'
        if [[ -n "$UCODE_PKG" ]]; then
            printf 'initrd  /%s.img\n' "$UCODE_PKG"
        fi
        printf 'initrd  /initramfs-linux.img\n'
        printf 'options root=UUID=%s rw quiet\n' "$root_uuid"
    } > /mnt/boot/loader/entries/project-k.conf

    local req
    for req in \
        /mnt/boot/vmlinuz-linux \
        /mnt/boot/initramfs-linux.img \
        /mnt/boot/EFI/systemd/systemd-bootx64.efi \
        /mnt/boot/loader/loader.conf \
        /mnt/boot/loader/entries/project-k.conf; do
        [[ -f "$req" ]] || { echo "ERREUR : fichier de démarrage manquant : $req" >&2; return 1; }
    done
    if [[ -n "$UCODE_PKG" && ! -f "/mnt/boot/${UCODE_PKG}.img" ]]; then
        echo "ERREUR : microcode manquant : /mnt/boot/${UCODE_PKG}.img" >&2
        return 1
    fi
}

_inst_step_4_copy() {
    mkdir -p "/mnt/home/${TARGET_USER}/Projekt_K" "/mnt/home/${TARGET_USER}/.local/share/backgrounds" "/mnt/var/tmp/pk_bundles"
    rsync -rt --no-owner --no-group "$REPO_ROOT/" "/mnt/home/${TARGET_USER}/Projekt_K/" || return 1
    find "/mnt/home/${TARGET_USER}/Projekt_K" -type f \( -name '*.sh' -o -name '*.py' -o -name 'pkctl' \) -exec chmod 755 {} +
    if [[ -d "$USB_WALLS" ]]; then
        cp -rn "$USB_WALLS"/. "/mnt/home/${TARGET_USER}/.local/share/backgrounds/" || true
    fi
    if [[ -d "$USB_BUNDLES" ]]; then
        for bfile in zen-latest.tar.xz zen-user-profile.tar.zst antigravity-2.0.tar.zst; do
            if [[ -f "${USB_BUNDLES}/${bfile}" ]]; then
                cp -f "${USB_BUNDLES}/${bfile}" "/mnt/var/tmp/pk_bundles/${bfile}"
            fi
        done
        if [[ -f /mnt/var/tmp/pk_bundles/zen-user-profile.tar.zst ]]; then
            mkdir -p "/mnt/home/${TARGET_USER}/Projekt_K/zen-custom/user-profile"
            tar --zstd -C "/mnt/home/${TARGET_USER}/Projekt_K/zen-custom/user-profile" -xf /mnt/var/tmp/pk_bundles/zen-user-profile.tar.zst
        fi
    fi
    chmod -R a+rX /mnt/var/tmp/pk_bundles
    arch-chroot /mnt chown -R "${TARGET_USER}:${TARGET_USER}" "/home/${TARGET_USER}" || return 1
    if [[ ! -d "/mnt/home/${TARGET_USER}/Projekt_K/.git" ]]; then
        arch-chroot /mnt su - "$TARGET_USER" -c "git -C ~/Projekt_K init -b main && git -C ~/Projekt_K remote add origin git@github.com:Epigone99/Projekt_K.git" || true
    fi
}

_inst_step_5_bootstrap() {
    arch-chroot /mnt su - "$TARGET_USER" -c "cd ~/Projekt_K && PK_IN_CHROOT=1 PK_STATUS_FILE=/var/tmp/pk-bootstrap.status bash install/arch/bootstrap-arch.sh --mode normal"
}

_inst_step_6_restore() {
    rm -rf /mnt/var/tmp/pk_bundles /mnt/tmp/pk_bundles "/mnt/home/${TARGET_USER}/Projekt_K/zen-custom/user-profile" 2>/dev/null || true
    if (( RESTORE_BACKUP )) && [[ -f "${USB_BACKUP}/RESTAURER_SAUVEGARDE.sh" ]]; then
        bash "${USB_BACKUP}/RESTAURER_SAUVEGARDE.sh" --target "/mnt/home/${TARGET_USER}" || echo "AVERTISSEMENT : restauration Backup_Ubuntu incomplète."
    fi
}

_inst_step_7_finalize() {
    for bin_p in "/mnt/home/${TARGET_USER}/.local/bin/antigravity-desktop" "/mnt/home/${TARGET_USER}/.local/bin/agy" "/mnt/home/${TARGET_USER}/.local/bin/agy-free"; do
        [[ -f "$bin_p" ]] && chmod 755 "$bin_p" || true
    done
    arch-chroot /mnt chown -R "${TARGET_USER}:${TARGET_USER}" "/home/${TARGET_USER}" || true
    rm -f /mnt/var/tmp/pk-bootstrap.status /mnt/tmp/pk-bootstrap.status 2>/dev/null || true
    sync
    if umount -R /mnt 2>/dev/null || umount -lR /mnt 2>/dev/null; then
        trap - EXIT
    fi
}

PK_STATUS_FILE="/mnt/var/tmp/pk-bootstrap.status"
export PK_STATUS_FILE
if declare -F pk_progress_init >/dev/null 2>&1; then
    pk_progress_init 450 "PROJECT_K // INSTALLATION BARE-METAL (UBUNTU -> ARCH)" /tmp/pk-install.log
    pk_run_step  0  5   5 1 7 "Formatage ext4 (nvme0n1p2) & montage EFI (préservée)" -- _inst_step_1_fs || die "Échec étape 1 (voir /tmp/pk-install.log)"
    pk_run_step  5 24  75 2 7 "Installation du socle Arch Linux (pacstrap)" -- _inst_step_2_pacstrap || die "Échec étape 2 (voir /tmp/pk-install.log)"
    pk_run_step 24 30  20 3 7 "Configuration système, AZERTY & bootloader systemd-boot" -- _inst_step_3_system || die "Échec étape 3 (voir /tmp/pk-install.log)"
    # Application sécurisée du mot de passe (jamais journalisé dans /tmp/pk-install.log)
    if [[ -n "$USER_PASS" ]]; then
        printf '%s:%s\n' "$TARGET_USER" "$USER_PASS" | arch-chroot /mnt chpasswd
        unset USER_PASS
    fi
    pk_run_step 30 38  35 4 7 "Copie Projekt_K, fonds HD & bundles Zen / Antigravity" -- _inst_step_4_copy || die "Échec étape 4 (voir /tmp/pk-install.log)"
    pk_run_step 38 84 185 5 7 "Hyprland, Radeon 610M, Discord, KeePassXC, Zen & Agy" -- _inst_step_5_bootstrap || die "Échec étape 5 (voir /tmp/pk-install.log)"
    pk_run_step 84 97 120 6 7 "Restauration automatique Backup_Ubuntu (6,2 Go)" -- _inst_step_6_restore || true
    pk_run_step 97 100 10 7 7 "Permissions finales, sync disque & démontage propre" -- _inst_step_7_finalize || true
else
    _inst_step_1_fs
    _inst_step_2_pacstrap
    _inst_step_3_system
    if [[ -n "$USER_PASS" ]]; then
        printf '%s:%s\n' "$TARGET_USER" "$USER_PASS" | arch-chroot /mnt chpasswd
        unset USER_PASS
    fi
    _inst_step_4_copy
    _inst_step_5_bootstrap
    _inst_step_6_restore
    _inst_step_7_finalize
fi

echo ""
log "Installation terminée ! Windows Boot Manager et l'ESP $EFI_PART ont été préservés."
log "  -> Inclus : Arch Linux + Hyprland + AMD Radeon 610M + Project_K + Discord + KeePassXC + Zen Browser (profil à jour) + Antigravity 2.0."
if [[ -t 0 ]]; then
    read -r -p "Retire la clé USB et appuie sur Entrée pour redémarrer (ou Ctrl+C pour rester en live)… " _r || true
    reboot
fi
