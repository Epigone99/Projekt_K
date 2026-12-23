#!/usr/bin/env bash
# Project_K — Configure le Fast-Switch `efibootmgr --bootnext` vers la partition Windows LoL.
# N'altère rien tant qu'il n'est pas exécuté explicitement sur le système cible en dual-boot.
set -euo pipefail

if ! command -v efibootmgr >/dev/null 2>&1; then
    echo "Erreur : efibootmgr introuvable (installer efibootmgr sur l'OS cible)." >&2
    exit 1
fi

WIN_BOOT_ID="$(efibootmgr | awk '/Windows Boot Manager/{gsub(/Boot|\*/,"",$1); print $1; exit}')"
if [[ -z "${WIN_BOOT_ID}" ]]; then
    echo "Entrée EFI 'Windows Boot Manager' introuvable." >&2
    efibootmgr
    exit 1
fi

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
CMD="pkexec efibootmgr --bootnext ${WIN_BOOT_ID} && systemctl reboot"

echo "Entrée Windows EFI détectée : Boot${WIN_BOOT_ID}"
echo "Configuration de pkctl HUD LoL -> ${CMD}"
python3 "${ROOT_DIR}/pkctl" config set hud.lol_fastswitch_enabled true
python3 "${ROOT_DIR}/pkctl" config set hud.lol_mode bootnext
python3 "${ROOT_DIR}/pkctl" config set hud.lol_command "${CMD}"
echo "Terminé : un clic sur [ LoL ] dans le HUD basculera sur Windows au prochain redémarrage uniquement."
