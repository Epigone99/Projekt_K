#!/usr/bin/env bash
# Pousse hyprland.lua dans la VM de test et lance la vérification de config Hyprland.
set -euo pipefail
K=~/.cache/project_k_vm/id_ed25519
SSHO=(-o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR)
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
scp -i "$K" -P 2222 "${SSHO[@]}" -q overlay-os/hyprland.lua overlay-os/hyprland-colors.conf arch@127.0.0.1:/tmp/hltest/
ssh -i "$K" -p 2222 "${SSHO[@]}" arch@127.0.0.1 'Hyprland --verify-config -c /tmp/hltest/hyprland.lua 2>&1 | sed -n "/Config parsing result/,\$p"'
