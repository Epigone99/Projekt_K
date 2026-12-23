#!/usr/bin/env bash
# ══════════════════════════════════════════════════════════════════════
# PROJECT_K — BANC DE TEST OS SUR VM (QEMU/KVM + cloud-init, sans Vagrant)
# ══════════════════════════════════════════════════════════════════════
# Démarre une VM Ubuntu jetable (overlay qcow2 sur l'image cloud officielle), y installe les
# dépendances, copie le dépôt, exécute tests/vm/guest_checks.sh et rapatrie le rapport.
#
#   tests/vm/run_vm_tests.sh                       # Arch Linux (image cloud officielle), tout exécuter
#   tests/vm/run_vm_tests.sh --distro ubuntu       # ancienne base Ubuntu 26.04 (repli 24.04)
#   tests/vm/run_vm_tests.sh --release 24.04       # forcer une release
#   tests/vm/run_vm_tests.sh --stage vault_integration --stage gtk_smoke_wayland
#   tests/vm/run_vm_tests.sh --gui                 # fenêtre QEMU visible pour inspection manuelle
#   tests/vm/run_vm_tests.sh --keep                # garder le disque (relances rapides, sans cloud-init)
#   tests/vm/run_vm_tests.sh --shell               # laisser la VM ouverte et donner la commande ssh
#   tests/vm/run_vm_tests.sh --desktop             # fenêtre QEMU + install.sh --full + Hyprland auto
#   tests/vm/run_vm_tests.sh --dry-run             # n'afficher que ce qui serait fait
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
WORK="${PK_VM_WORK:-$HOME/.cache/project_k_vm}"
DISTRO="${PK_VM_DISTRO:-arch}"
RELEASE="${PK_VM_RELEASE:-}"
MEM="${PK_VM_MEM:-1280}"
MEM_EXPLICIT=0
CPUS="${PK_VM_CPUS:-2}"
DISK_GB="${PK_VM_DISK_GB:-20}"
SSH_PORT="${PK_VM_SSH_PORT:-2222}"
DISPLAY_BACKEND="${PK_VM_DISPLAY:-auto}"
VM_RES="${PK_VM_RES:-}"
GUI=0; KEEP=0; SHELL_AFTER=0; DESKTOP=0; DRY=0
STAGES=()

while [[ $# -gt 0 ]]; do
    case "$1" in
        --distro) DISTRO="$2"; shift 2 ;;
        --release) RELEASE="$2"; shift 2 ;;
        --mem) MEM="$2"; MEM_EXPLICIT=1; shift 2 ;;
        --cpus) CPUS="$2"; shift 2 ;;
        --port) SSH_PORT="$2"; shift 2 ;;
        --display) DISPLAY_BACKEND="$2"; shift 2 ;;
        --res) VM_RES="$2"; shift 2 ;;
        --stage) STAGES+=("--stage" "$2"); shift 2 ;;
        --gui) GUI=1; shift ;;
        --keep) KEEP=1; shift ;;
        --shell) SHELL_AFTER=1; KEEP=1; shift ;;
        --desktop) GUI=1; KEEP=1; SHELL_AFTER=1; DESKTOP=1; shift ;;
        --dry-run) DRY=1; shift ;;
        -h|--help) sed -n '2,16p' "${BASH_SOURCE[0]}"; exit 0 ;;
        *) echo "option inconnue: $1" >&2; exit 2 ;;
    esac
done

case "$DISTRO" in
    arch) VM_USER="arch"; : "${RELEASE:=latest}" ;;
    ubuntu) VM_USER="ubuntu"; : "${RELEASE:=26.04}" ;;
    *) echo "distro inconnue: $DISTRO (arch|ubuntu)" >&2; exit 2 ;;
esac

say() { printf '\033[1m[vm]\033[0m %s\n' "$*"; }
run() { if [[ "$DRY" == 1 ]]; then echo "DRY: $*"; else "$@"; fi; }

# ─── Prérequis hôte ────────────────────────────────────────────────────
missing=()
for t in qemu-system-x86_64 qemu-img ssh ssh-keygen curl envsubst; do command -v "$t" >/dev/null || missing+=("$t"); done
SEED_TOOL=""
if command -v cloud-localds >/dev/null; then SEED_TOOL=cloud-localds
elif command -v genisoimage >/dev/null; then SEED_TOOL=genisoimage
elif command -v xorriso >/dev/null; then SEED_TOOL=xorriso
else missing+=("cloud-image-utils|genisoimage"); fi
if [[ ${#missing[@]} -gt 0 ]]; then
    echo "Prérequis manquants : ${missing[*]}" >&2
    echo "Installer :  sudo apt install qemu-system-x86 qemu-utils cloud-image-utils openssh-client curl gettext-base" >&2
    [[ "$DRY" == 1 ]] || exit 3
fi
ACCEL="tcg"; CPU_MODEL="max"
if [[ -r /dev/kvm && -w /dev/kvm ]]; then ACCEL="kvm"; CPU_MODEL="host"
else echo "AVERTISSEMENT: /dev/kvm inaccessible (groupe 'kvm' ?) — émulation logicielle, très lente." >&2; fi

mkdir -p "$WORK"
BASE_IMG="$WORK/$DISTRO-$RELEASE-base.img"
DISK="$WORK/disk-$DISTRO-$RELEASE.qcow2"
SEED="$WORK/seed-$DISTRO-$RELEASE.iso"
KEY="$WORK/id_ed25519"
OUT="$REPO/tests/vm/reports/$(date +%Y%m%d_%H%M%S)_$RELEASE"
SSH_OPTS=(-i "$KEY" -p "$SSH_PORT" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=5)
QEMU_PID=""

cleanup() {
    if [[ -n "$QEMU_PID" && "$SHELL_AFTER" != 1 ]] && kill -0 "$QEMU_PID" 2>/dev/null; then
        ssh "${SSH_OPTS[@]}" ${VM_USER}@127.0.0.1 'sudo poweroff' >/dev/null 2>&1 || true
        for _ in $(seq 1 20); do kill -0 "$QEMU_PID" 2>/dev/null || break; sleep 1; done
        kill "$QEMU_PID" 2>/dev/null || true
    fi
    [[ "$KEEP" == 1 ]] || rm -f "$DISK" "$SEED"
}
trap cleanup EXIT

# ─── Image de base ─────────────────────────────────────────────────────
download_base() {
    local url
    if [[ "$DISTRO" == "arch" ]]; then
        url="https://geo.mirror.pkgbuild.com/images/latest/Arch-Linux-x86_64-cloudimg.qcow2"
    else
        url="https://cloud-images.ubuntu.com/releases/$RELEASE/release/ubuntu-$RELEASE-server-cloudimg-amd64.img"
    fi
    say "Téléchargement $url"
    curl -fL --retry 3 -o "$BASE_IMG.part" "$url" && mv "$BASE_IMG.part" "$BASE_IMG"
}
if [[ ! -f "$BASE_IMG" ]]; then
    if ! run download_base; then
        if [[ "$DISTRO" == "ubuntu" && "$RELEASE" != "24.04" ]]; then
            echo "Image $RELEASE indisponible, repli sur 24.04 (noble)." >&2
            RELEASE="24.04"; BASE_IMG="$WORK/$DISTRO-$RELEASE-base.img"; DISK="$WORK/disk-$DISTRO-$RELEASE.qcow2"; SEED="$WORK/seed-$DISTRO-$RELEASE.iso"
            [[ -f "$BASE_IMG" ]] || run download_base
        else
            exit 4
        fi
    fi
fi

# ─── Clé SSH + cloud-init ──────────────────────────────────────────────
[[ -f "$KEY" ]] || run ssh-keygen -q -t ed25519 -N '' -f "$KEY"
make_seed() {
    local d="$WORK/seed-src"; mkdir -p "$d"
    local tpl="$REPO/tests/vm/cloud-init/user-data-$DISTRO.tpl"
    [[ -f "$tpl" ]] || tpl="$REPO/tests/vm/cloud-init/user-data.tpl"
    PUBKEY="$(cat "$KEY.pub")" envsubst '$PUBKEY' < "$tpl" > "$d/user-data"
    printf 'instance-id: pk-%s\nlocal-hostname: pk-vm\n' "$(date +%s)" > "$d/meta-data"
    case "$SEED_TOOL" in
        cloud-localds) cloud-localds "$SEED" "$d/user-data" "$d/meta-data" ;;
        genisoimage) genisoimage -quiet -output "$SEED" -volid cidata -joliet -rock "$d/user-data" "$d/meta-data" ;;
        xorriso) xorriso -as mkisofs -quiet -o "$SEED" -V cidata -J -r "$d/user-data" "$d/meta-data" ;;
    esac
}

FRESH=0
if [[ ! -f "$DISK" ]]; then
    FRESH=1
    run qemu-img create -q -f qcow2 -F qcow2 -b "$BASE_IMG" "$DISK" "${DISK_GB}G"
    run make_seed
fi

# ─── Démarrage ─────────────────────────────────────────────────────────
DISPLAY_ARGS=(-vga virtio -display none)
QEMU_ENV=()
if [[ "$GUI" == 1 ]]; then
    if [[ "$DESKTOP" == 1 && "$MEM_EXPLICIT" == 0 && -r /proc/meminfo ]]; then
        AVAIL_MB=$(awk '/^MemAvailable:/ {printf "%d", $2/1024}' /proc/meminfo)
        if [[ "$AVAIL_MB" -ge 6200 ]]; then MEM=4096
        elif [[ "$AVAIL_MB" -ge 5120 ]]; then MEM=3072
        elif [[ "$AVAIL_MB" -ge 4096 ]]; then MEM=2048; fi
    fi
    has_sdl=0; has_gtk=0
    qemu-system-x86_64 -display help 2>/dev/null | grep -qw sdl && has_sdl=1 || true
    qemu-system-x86_64 -display help 2>/dev/null | grep -qw gtk && has_gtk=1 || true
    use_sdl=0
    case "$DISPLAY_BACKEND" in
        sdl) use_sdl=1 ;;
        gtk) use_sdl=0 ;;
        auto)
            if [[ -n "${WAYLAND_DISPLAY:-}" && "$has_sdl" -eq 1 ]]; then
                use_sdl=1
            fi
            ;;
        *) echo "backend --display inconnu: $DISPLAY_BACKEND (auto|sdl|gtk)" >&2; exit 2 ;;
    esac

    AUDIO_HELP=$(qemu-system-x86_64 -audiodev help 2>/dev/null || true)
    AUDIO_DRV="${PK_VM_AUDIO_DEV:-auto}"
    if [[ "$AUDIO_DRV" == "auto" ]]; then
        RUNTIME_SOCK_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
        if echo "$AUDIO_HELP" | grep -qw pipewire && [[ -S "$RUNTIME_SOCK_DIR/pipewire-0" ]]; then
            AUDIO_DRV="pipewire"
        elif echo "$AUDIO_HELP" | grep -qw pa && [[ -S "$RUNTIME_SOCK_DIR/pulse/native" ]]; then
            AUDIO_DRV="pa"
        elif echo "$AUDIO_HELP" | grep -qw sdl && [[ "$has_sdl" -eq 1 ]]; then
            AUDIO_DRV="sdl"
        else
            AUDIO_DRV="none"
        fi
    fi
    AUDIO_ARGS=(-audiodev "$AUDIO_DRV,id=snd0" -device ich9-intel-hda -device hda-duplex,audiodev=snd0)

    if [[ "$use_sdl" -eq 1 && "$has_sdl" -eq 1 ]]; then
        # SDL natif Wayland + zwp_keyboard_shortcuts_inhibit : autorise le grab de Super/Super+Tab sous GNOME Wayland
        if [[ -z "$VM_RES" && "$DESKTOP" == 1 ]] && command -v xrandr >/dev/null 2>&1; then
            HOST_H=$(xrandr --current 2>/dev/null | awk '/\*/ {split($1,a,"x"); print a[2]; exit}' || true)
            if [[ -n "$HOST_H" && "$HOST_H" -le 1080 ]]; then
                VM_RES="1440x900"
            fi
        fi
        : "${VM_RES:=1920x1080}"
        VX="${VM_RES%x*}"; VY="${VM_RES#*x}"
        if [[ -n "${WAYLAND_DISPLAY:-}" ]]; then
            QEMU_ENV=(env SDL_VIDEODRIVER=wayland SDL_GRAB_KEYBOARD=1 SDL_ALLOW_ALT_TAB_WHILE_GRABBED=0)
        else
            QEMU_ENV=(env SDL_VIDEODRIVER=x11 SDL_GRAB_KEYBOARD=1 SDL_ALLOW_ALT_TAB_WHILE_GRABBED=0)
        fi
        DISPLAY_ARGS=(-device "virtio-vga,xres=$VX,yres=$VY" -display sdl,window-close=on "${AUDIO_ARGS[@]}")
    elif [[ "$has_gtk" -eq 1 ]]; then
        : "${VM_RES:=1920x1080}"
        VX="${VM_RES%x*}"; VY="${VM_RES#*x}"
        QEMU_ENV=(env GDK_BACKEND=x11)
        DISPLAY_ARGS=(-device "virtio-vga,xres=$VX,yres=$VY" -display gtk,zoom-to-fit=on "${AUDIO_ARGS[@]}")
    elif [[ "$has_sdl" -eq 1 ]]; then
        : "${VM_RES:=1920x1080}"
        VX="${VM_RES%x*}"; VY="${VM_RES#*x}"
        QEMU_ENV=(env SDL_VIDEODRIVER=x11 SDL_GRAB_KEYBOARD=1 SDL_ALLOW_ALT_TAB_WHILE_GRABBED=0)
        DISPLAY_ARGS=(-device "virtio-vga,xres=$VX,yres=$VY" -display sdl,window-close=on "${AUDIO_ARGS[@]}")
    else
        echo "Backend d'affichage GTK/SDL absent de QEMU. Installer :  sudo apt install qemu-system-gui" >&2
        [[ "$DRY" == 1 ]] || exit 3
    fi
fi

QEMU_CMD=(qemu-system-x86_64 -machine "q35,accel=$ACCEL" -cpu "$CPU_MODEL" -smp "$CPUS" -m "$MEM"
    -drive "file=$DISK,if=virtio,format=qcow2"
    -netdev "user,id=n0,hostfwd=tcp:127.0.0.1:$SSH_PORT-:22" -device virtio-net-pci,netdev=n0
    -device virtio-rng-pci -device virtio-balloon-pci "${DISPLAY_ARGS[@]}" -serial "file:$WORK/console-$DISTRO-$RELEASE.log")
[[ -f "$SEED" ]] && QEMU_CMD+=(-drive "file=$SEED,if=virtio,format=raw,readonly=on")

if [[ "$DRY" != 1 && -r /proc/meminfo ]]; then
    AVAIL_MB=$(awk '/^MemAvailable:/ {printf "%d", $2/1024}' /proc/meminfo)
    if [[ -n "$AVAIL_MB" && "$AVAIL_MB" -lt $((MEM + 2048)) ]]; then
        echo "RAM disponible insuffisante sur l'hôte (${AVAIL_MB} Mo dispo pour une VM de ${MEM} Mo + 2048 Mo marge)." >&2
        echo "Ferme des onglets/apps ou baisse la RAM VM avec :  --mem 1024" >&2
        exit 6
    fi
fi

say "Démarrage QEMU ($ACCEL, ${CPUS} vCPU, ${MEM} Mo)"
if [[ "$DRY" == 1 ]]; then echo "DRY: ${QEMU_ENV[*]:-} ${QEMU_CMD[*]}"; echo "DRY: scp/tar du dépôt, guest_checks.sh ${STAGES[*]:-}"; exit 0; fi
"${QEMU_ENV[@]}" "${QEMU_CMD[@]}" &
QEMU_PID=$!

wait_ssh() {
    local limit="$1" i
    for i in $(seq 1 "$limit"); do
        kill -0 "$QEMU_PID" 2>/dev/null || { echo "QEMU s'est arrêté (voir $WORK/console-$DISTRO-$RELEASE.log)" >&2; return 1; }
        ssh "${SSH_OPTS[@]}" ${VM_USER}@127.0.0.1 true 2>/dev/null && return 0
        sleep 3
    done
    return 1
}
say "Attente SSH…"
wait_ssh 100 || { echo "SSH injoignable" >&2; exit 5; }
if [[ "$FRESH" == 1 ]]; then
    say "Attente fin de cloud-init (installation des paquets, plusieurs minutes)…"
    ssh "${SSH_OPTS[@]}" ${VM_USER}@127.0.0.1 'cloud-init status --wait' || { echo "cloud-init en erreur — voir /var/log/cloud-init-output.log" >&2; }
fi

# ─── Copie du dépôt + exécution ────────────────────────────────────────
say "Copie du dépôt"
tar -C "$REPO" --exclude='.git' --exclude='.agents' --exclude='.super_swarm' --exclude='native/bin' --exclude='__pycache__' --exclude='tests/vm/reports' --exclude='refs' -czf - . \
    | ssh "${SSH_OPTS[@]}" ${VM_USER}@127.0.0.1 'rm -rf ~/Project_k && mkdir -p ~/Project_k && tar -xzf - -C ~/Project_k'

if [[ "$DESKTOP" == 1 ]]; then
    say "Installation Project_K (--full) et lancement automatique de Hyprland sur tty1…"
    ssh "${SSH_OPTS[@]}" ${VM_USER}@127.0.0.1 '
        cd ~/Project_k
        [[ -f ./native/build.sh ]] && bash ./native/build.sh || true
        ./install.sh --full
        sync
        cat > ~/.bash_profile <<'\''EOF'\''
[[ -f ~/.bashrc ]] && . ~/.bashrc
if [[ -z "${DISPLAY:-}" && -z "${WAYLAND_DISPLAY:-}" && "$(tty 2>/dev/null)" == "/dev/tty1" ]]; then
    if [[ -x ~/.config/project_k/overlay-os/welcome/pk-firstboot-tty.sh ]]; then
        ~/.config/project_k/overlay-os/welcome/pk-firstboot-tty.sh
        FB_RC=$?
    else
        FB_RC=0
    fi
    if [[ "$FB_RC" != "42" ]]; then
        HYPR_CFG=~/.config/project_k/overlay-os/hyprland.conf
        if [[ -f ~/.config/project_k/overlay-os/hyprland.lua ]] && Hyprland --verify-config -c ~/.config/project_k/overlay-os/hyprland.lua 2>&1 | grep -q "config ok"; then
            HYPR_CFG=~/.config/project_k/overlay-os/hyprland.lua
        fi
        if command -v start-hyprland >/dev/null 2>&1; then
            start-hyprland -- -c "$HYPR_CFG" || true
        else
            Hyprland -c "$HYPR_CFG" || true
        fi
        echo ""
        printf "Session Project_K fermée. Appuyez sur Entrée pour relancer Hyprland (ou Ctrl+C pour rester en console)..."
        read -r _
    fi
fi
EOF
        grep -v "\.bashrc" ~/.bash_profile > ~/.zprofile
        pkill -u "$USER" -x start-hyprland 2>/dev/null || true
        pkill -u "$USER" -x Hyprland 2>/dev/null || true
        pkill -u "$USER" -x pk-shelld 2>/dev/null || true
        pkill -u "$USER" -f "/[p]k-bar\.py|/[p]k-notify\.py|/[p]k-wall\.py|/[p]k-welcome\.py" 2>/dev/null || true
        sync
        sudo systemctl restart getty@tty1
    '
    say "Hyprland démarré dans la fenêtre QEMU (Ctrl+Alt+G pour capturer le clavier/souris — accepter l'inhibition des raccourcis GNOME pour Super/Super+Tab — Ctrl+Alt+F plein écran, F1 HUD)."
    wait "$QEMU_PID" || true
    exit 0
fi

if [[ "$SHELL_AFTER" == 1 ]]; then
    say "VM prête. Connexion :  ssh ${SSH_OPTS[*]} ${VM_USER}@127.0.0.1   (dépôt dans ~/Project_k)"
    say "Lancer les contrôles :  ssh … 'cd ~/Project_k && tests/vm/guest_checks.sh'"
    wait "$QEMU_PID" || true
    exit 0
fi

say "Exécution des contrôles invités"
mkdir -p "$OUT"
set +e
ssh "${SSH_OPTS[@]}" ${VM_USER}@127.0.0.1 "cd ~/Project_k && PK_VM_OUT=/tmp/pk_vm_report bash tests/vm/guest_checks.sh ${STAGES[*]:-}" | tee "$OUT/console.txt"
RC=${PIPESTATUS[0]}
set -e
ssh "${SSH_OPTS[@]}" ${VM_USER}@127.0.0.1 'tar -C /tmp/pk_vm_report -czf - .' | tar -xzf - -C "$OUT" || true
say "Rapport : $OUT/report.json  (logs par étape dans $OUT/*.log)"
exit "$RC"
