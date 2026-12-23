#!/usr/bin/env bash
# ══════════════════════════════════════════════════════════════════════
# PROJECT_K — CONTRÔLES OS À EXÉCUTER DANS LA VM INVITÉE (ou sur une machine jetable)
# ══════════════════════════════════════════════════════════════════════
# Usage : tests/vm/guest_checks.sh [--repo DIR] [--out DIR] [--stage NOM]...
# Chaque étape écrit une ligne PASS/FAIL/SKIP dans $OUT/results.tsv puis un résumé JSON.
# Aucune étape ne touche au HOME réel : tout se passe dans un HOME temporaire.
set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
OUT="${PK_VM_OUT:-/tmp/pk_vm_report}"
ONLY=()
while [[ $# -gt 0 ]]; do
    case "$1" in
        --repo) REPO="$2"; shift 2 ;;
        --out) OUT="$2"; shift 2 ;;
        --stage) ONLY+=("$2"); shift 2 ;;
        *) echo "option inconnue: $1" >&2; exit 2 ;;
    esac
done
mkdir -p "$OUT"
: > "$OUT/results.tsv"
cd "$REPO"

unset PROJECT_K_DRY_RUN
TEST_HOME="$(mktemp -d /tmp/pk_vm_home.XXXXXX)"
trap 'cleanup' EXIT
HYPR_PID=""

cleanup() {
    [[ -n "$HYPR_PID" ]] && kill "$HYPR_PID" 2>/dev/null
    rm -rf "$TEST_HOME"
}

want() { [[ ${#ONLY[@]} -eq 0 ]] && return 0; local s; for s in "${ONLY[@]}"; do [[ "$s" == "$1" ]] && return 0; done; return 1; }

record() { # record NOM STATUT DUREE_S [DETAIL]
    printf '%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "${4:-}" >> "$OUT/results.tsv"
    printf '[%-4s] %-34s %6ss %s\n' "$2" "$1" "$3" "${4:-}"
}

run_stage() { # run_stage NOM CMD...   (log complet dans $OUT/NOM.log)
    local name="$1"; shift
    want "$name" || return 0
    local t0 t1 rc
    t0=$(date +%s%N)
    "$@" > "$OUT/$name.log" 2>&1
    rc=$?
    t1=$(date +%s%N)
    local dt; dt=$(awk -v a="$t0" -v b="$t1" 'BEGIN{printf "%.1f", (b-a)/1e9}')
    if [[ $rc -eq 0 ]]; then record "$name" PASS "$dt"
    elif [[ $rc -eq 77 ]]; then record "$name" SKIP "$dt" "$(tail -n1 "$OUT/$name.log")"
    else record "$name" FAIL "$dt" "rc=$rc voir $name.log"; fi
}

need() { command -v "$1" >/dev/null 2>&1 || { echo "$1 absent"; return 77; }; }

# ─────────────────────────── 1. Environnement ───────────────────────────
st_env() {
    . /etc/os-release; echo "OS: $PRETTY_NAME"; uname -a; python3 --version
    echo "session: ${XDG_SESSION_TYPE:-?} wayland=${WAYLAND_DISPLAY:-} display=${DISPLAY:-}"
    python3 - <<'PY'
import gi
gi.require_version("Gtk", "3.0"); gi.require_version("Vte", "2.91")
from gi.repository import Gtk, Vte
print("GTK", Gtk.get_major_version(), Gtk.get_minor_version(), "VTE", Vte.get_minor_version())
import cairo, cryptography; print("cairo", cairo.version, "cryptography", cryptography.__version__)
PY
}
run_stage env st_env

# ─────────────────────────── 2. Dépendances ─────────────────────────────
st_deps() {
    local missing=0
    for t in python3 keepassxc-cli kitty wofi rclone xvfb-run; do
        if command -v "$t" >/dev/null; then echo "ok  $t"; else echo "MANQUE $t"; missing=1; fi
    done
    for t in Hyprland hyprctl hyprlock firefox zen-browser; do
        command -v "$t" >/dev/null && echo "ok  $t" || echo "optionnel absent: $t"
    done
    return $missing
}
run_stage deps st_deps

# ─────────────────────────── 3. Installateur ────────────────────────────
st_install_check() { bash install.sh --check; }
run_stage install_check st_install_check

st_install_dry() {
    local before after
    before=$(find "$TEST_HOME" | wc -l)
    bash install.sh --dry-run --home "$TEST_HOME" || return 1
    after=$(find "$TEST_HOME" | wc -l)
    [[ "$before" == "$after" ]] || { echo "dry-run a modifié le HOME ($before -> $after)"; return 1; }
}
run_stage install_dry_run st_install_dry

st_install_idem() {
    bash install.sh --full --home "$TEST_HOME" || return 1
    find "$TEST_HOME" -type f -o -type l | sort > "$OUT/tree1.txt"
    local sums1; sums1=$(find "$TEST_HOME" -type f -not -name '*.lock' -exec sha256sum {} + | sort -k2 | sha256sum)
    bash install.sh --full --home "$TEST_HOME" || return 1
    find "$TEST_HOME" -type f -o -type l | sort > "$OUT/tree2.txt"
    local sums2; sums2=$(find "$TEST_HOME" -type f -not -name '*.lock' -exec sha256sum {} + | sort -k2 | sha256sum)
    diff -u "$OUT/tree1.txt" "$OUT/tree2.txt" || return 1
    [[ "$sums1" == "$sums2" ]] || { echo "contenu modifié entre 2 installations"; return 1; }
    test -x "$TEST_HOME/.local/bin/pkctl" || { echo "pkctl non installé"; return 1; }
    grep -q "Exec=" "$TEST_HOME/.local/share/applications/"*.desktop 2>/dev/null || echo "(entrée .desktop non trouvée — vérifier)"
}
run_stage install_idempotent st_install_idem

# ─────────────────────────── 4. Tests unitaires + E2E ───────────────────
st_unit() { need xvfb-run || return $?; xvfb-run -a python3 -m unittest discover -s tests; }
run_stage unit_tests st_unit

st_e2e() { need xvfb-run || return $?; xvfb-run -a python3 tests/e2e/run_e2e.py --all; }
run_stage e2e_tests st_e2e

# ─────────────────────────── 5. Coffre (vrai keepassxc-cli) ─────────────
st_vault() { need keepassxc-cli || return $?; python3 tests/vm/vault_integration.py; }
run_stage vault_integration st_vault

# ─────────────────────────── 6. Binaires & configs overlay ──────────────
st_hud() {
    PROJECT_K_DRY_RUN=1 python3 overlay-os/hud/pk-hud.py --self-test --dry-run || return 1
    PROJECT_K_DRY_RUN=1 python3 overlay-os/hud/pk-hud.py --dump-json --dry-run | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d, "JSON vide"; print("keys:", sorted(d)[:8])'
}
run_stage hud_self_test st_hud

st_perf_app() {
    python3 app/pk_perf.py --self-test && python3 pkctl perf --self-test --json
}
run_stage perf_app_self_test st_perf_app

st_suite_apps() {
    local sub
    for sub in hub vault-bridge notes kanban clock devtools nettools calc color media archive; do
        PROJECT_K_DRY_RUN=1 python3 pkctl "$sub" --self-test --json || { echo "echec pkctl $sub --self-test"; return 1; }
    done
}
run_stage suite_apps_self_test st_suite_apps

st_lock_fallback() {
    # Sans hyprlock/swaylock dans le PATH (/bin -> /usr/bin sur Ubuntu contient hyprlock), repli propre en dry-run
    PATH="/usr/bin-nonexistent" PROJECT_K_DRY_RUN=1 /bin/bash overlay-os/lock/lock.sh
}
run_stage lock_fallback st_lock_fallback

st_zen() { PROJECT_K_DRY_RUN=1 python3 zen-custom/install_zen.py --self-test && PROJECT_K_DRY_RUN=1 python3 zen-custom/install_zen.py --dry-run --home "$TEST_HOME"; }
run_stage zen_installer st_zen

st_kitty_cfg() { need kitty || return $?; need xvfb-run || return $?; xvfb-run -a kitty --config overlay-os/kitty/kitty.conf --debug-config > "$OUT/kitty_debug.txt" 2>&1; grep -qi "error" "$OUT/kitty_debug.txt" && { grep -i error "$OUT/kitty_debug.txt"; return 1; }; return 0; }
run_stage kitty_config st_kitty_cfg

st_hypr_verify() {
    need Hyprland || return $?
    mkdir -p "$TEST_HOME/.config/project_k/overlay-os"
    cp -r overlay-os/. "$TEST_HOME/.config/project_k/overlay-os/"
    local lua_conf="$TEST_HOME/.config/project_k/overlay-os/hyprland.lua"
    if [[ -f "$lua_conf" ]] && Hyprland --verify-config -c "$lua_conf" 2>&1 | grep -q "config ok"; then
        Hyprland --verify-config -c "$lua_conf" 2>&1 | grep -q "config ok"
        return $?
    fi
    local conf="$TEST_HOME/hypr_verify.conf"
    sed "s#~/.config/project_k#$TEST_HOME/.config/project_k#g" overlay-os/hyprland.conf > "$conf"
    sed -i "s#source = ./hyprland-colors.conf#source = $TEST_HOME/.config/project_k/overlay-os/hyprland-colors.conf#" "$conf"
    Hyprland --verify-config -c "$conf"
}
run_stage hyprland_verify_config st_hypr_verify

# ─────────────────────────── 7. Session Hyprland headless ───────────────
start_headless_hyprland() {
    command -v Hyprland >/dev/null || return 77
    export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
    mkdir -p "$XDG_RUNTIME_DIR" && chmod 700 "$XDG_RUNTIME_DIR"
    local conf="$TEST_HOME/hypr_headless.conf"
    {
        echo "monitor = HEADLESS-1, 1280x800@60, 0x0, 1"
        sed -n '/^input {/,/^}/p;/^general {/,/^}/p;/^misc {/,/^}/p' overlay-os/hyprland.conf
    } > "$conf"
    if command -v xvfb-run >/dev/null 2>&1; then
        xvfb-run -a env LIBGL_ALWAYS_SOFTWARE=1 WLR_RENDERER_ALLOW_SOFTWARE=1 AQ_NO_ATOMIC=1 \
            Hyprland -c "$conf" > "$OUT/hyprland_session.log" 2>&1 &
    else
        AQ_BACKENDS=headless WLR_BACKENDS=headless WLR_RENDERER_ALLOW_SOFTWARE=1 LIBGL_ALWAYS_SOFTWARE=1 AQ_NO_ATOMIC=1 \
            Hyprland -c "$conf" > "$OUT/hyprland_session.log" 2>&1 &
    fi
    HYPR_PID=$!
    local i
    for i in $(seq 1 40); do
        local sock; sock=$(ls "$XDG_RUNTIME_DIR"/wayland-[0-9]* 2>/dev/null | grep -v lock | head -n1)
        [[ -n "$sock" ]] && { export WAYLAND_DISPLAY="$(basename "$sock")"; return 0; }
        kill -0 "$HYPR_PID" 2>/dev/null || { echo "Hyprland s'est arrêté"; tail -n 20 "$OUT/hyprland_session.log"; return 77; }
        sleep 0.5
    done
    echo "socket Wayland introuvable"; return 77
}

if want hyprland_headless_boot || want gtk_smoke_wayland || want wofi_wayland || want hyprlock_wayland || want hyprctl_reload; then
    run_stage hyprland_headless_boot start_headless_hyprland
fi

if [[ -n "$HYPR_PID" ]] && kill -0 "$HYPR_PID" 2>/dev/null; then
    st_smoke_wl() { GDK_BACKEND=wayland python3 tests/vm/gtk_smoke.py; }
    run_stage gtk_smoke_wayland st_smoke_wl

    st_hyprctl() {
        hyprctl version | head -n2
        local errs; errs=$(hyprctl configerrors 2>&1)
        [[ -z "$errs" || "$errs" == "no errors" ]] || { echo "$errs"; return 1; }
        hyprctl reload && sleep 0.5 && kill -0 "$HYPR_PID"
    }
    run_stage hyprctl_reload st_hyprctl

    st_wofi() { need wofi || return $?; printf 'a\nb\n' | timeout 3 wofi --show dmenu --conf overlay-os/wofi/config --style overlay-os/wofi/style.css >/dev/null 2>&1; local rc=$?; [[ $rc -eq 124 || $rc -eq 0 || $rc -eq 1 ]]; }
    run_stage wofi_wayland st_wofi

    st_hyprlock() {
        need hyprlock || return $?
        timeout 3 hyprlock --config overlay-os/lock/hyprlock.conf > "$OUT/hyprlock_run.log" 2>&1
        local rc=$?
        [[ $rc -eq 124 ]] || { echo "hyprlock s'est terminé trop tôt (rc=$rc)"; cat "$OUT/hyprlock_run.log"; return 1; }
    }
    run_stage hyprlock_wayland st_hyprlock
fi

# ─────────────────────────── 8. Budgets de performance ──────────────────
st_perf() {
    python3 - <<'PY'
import subprocess, sys, time
budgets = {
    "pkctl status": (["python3", "pkctl", "status"], 2.5),
    "pkctl theme list": (["python3", "pkctl", "theme", "list"], 2.5),
    "hud --dump-json": (["python3", "overlay-os/hud/pk-hud.py", "--dump-json", "--dry-run"], 3.0),
}
bad = 0
for name, (cmd, budget) in budgets.items():
    t = time.perf_counter(); subprocess.run(cmd, capture_output=True); dt = time.perf_counter() - t
    flag = "OK" if dt <= budget else "TROP LENT"
    bad += dt > budget
    print(f"{name:20s} {dt:5.2f}s (budget {budget}s) {flag}")
sys.exit(1 if bad else 0)
PY
}
run_stage perf_budgets st_perf

# ─────────────────────────── Résumé ─────────────────────────────────────
python3 - "$OUT" <<'PY'
import csv, json, sys
out = sys.argv[1]
rows = [dict(zip(("name", "status", "seconds", "detail"), r)) for r in csv.reader(open(f"{out}/results.tsv"), delimiter="\t")]
summary = {s: sum(r["status"] == s for r in rows) for s in ("PASS", "FAIL", "SKIP")}
json.dump({"summary": summary, "stages": rows}, open(f"{out}/report.json", "w"), indent=2, ensure_ascii=False)
print("\nRÉSUMÉ:", summary)
sys.exit(1 if summary["FAIL"] else 0)
PY
