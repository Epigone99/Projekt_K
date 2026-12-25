#!/usr/bin/env bash
# ══════════════════════════════════════════════════════════════════════
# PROJECT_K — BARRE DE PROGRESSION & ESTIMATION ETA (TTY / CHROOT)
# Dépendance zéro (Bash pur + ANSI) — utilisable dès le démarrage Live USB.
# ══════════════════════════════════════════════════════════════════════

PK_PROG_START="${PK_PROG_START:-0}"
PK_PROG_TOTAL_EST="${PK_PROG_TOTAL_EST:-300}"
PK_PROG_TITLE="${PK_PROG_TITLE:-PROJECT_K}"
PK_LOG_FILE="${PK_LOG_FILE:-/tmp/pk-install.log}"
PK_STATUS_FILE="${PK_STATUS_FILE:-}"
PK_PROG_IS_TTY=0
if [[ -t 1 ]]; then
    PK_PROG_IS_TTY=1
fi

pk_fmt_duration() {
    local s="${1:-0}"
    if (( s < 0 )); then s=0; fi
    if (( s >= 3600 )); then
        printf '%dh %02dm %02ds' $(( s / 3600 )) $(( (s % 3600) / 60 )) $(( s % 60 ))
    elif (( s >= 60 )); then
        printf '%dm %02ds' $(( s / 60 )) $(( s % 60 ))
    else
        printf '%ds' "$s"
    fi
}

pk_progress_init() {
    PK_PROG_TOTAL_EST="${1:-300}"
    PK_PROG_TITLE="${2:-PROJECT_K}"
    PK_LOG_FILE="${3:-/tmp/pk-install.log}"
    PK_PROG_START="$(date +%s)"
    export PK_PROG_START PK_PROG_TOTAL_EST PK_PROG_TITLE PK_LOG_FILE
    mkdir -p "$(dirname "$PK_LOG_FILE")" 2>/dev/null || true
    : > "$PK_LOG_FILE"
    if [[ -n "$PK_STATUS_FILE" ]]; then
        rm -f "$PK_STATUS_FILE" 2>/dev/null || true
    fi
    if (( PK_PROG_IS_TTY )); then
        printf '\033[2J\033[H'
    fi
}

_pk_last_log_line() {
    [[ -f "$PK_LOG_FILE" ]] || return 0
    local line
    line="$(tail -n 20 "$PK_LOG_FILE" 2>/dev/null | tr '\r' '\n' | sed 's/\x1b\[[0-9;]*[a-zA-Z]//g' | awk 'NF>0 {last=$0} END {print last}' || true)"
    if (( ${#line} > 72 )); then
        line="${line:0:69}..."
    fi
    printf '%s' "$line"
}

pk_progress_draw() {
    local pct="${1:-0}"
    local step_idx="${2:-1}"
    local step_total="${3:-1}"
    local label="${4:-En cours...}"
    local detail="${5:-}"

    if (( pct < 0 )); then pct=0; fi
    if (( pct > 100 )); then pct=100; fi

    local now elapsed cal_rem obs_rem rem fin_clock
    now="$(date +%s)"
    elapsed=$(( now - PK_PROG_START ))
    if (( elapsed < 0 )); then elapsed=0; fi

    if (( pct >= 100 )); then
        rem=0
    else
        cal_rem=$(( (100 - pct) * PK_PROG_TOTAL_EST / 100 ))
        if (( pct >= 5 && elapsed >= 3 )); then
            obs_rem=$(( elapsed * (100 - pct) / pct ))
            # Mélange lissé : 50% calibrage matériel + 50% vitesse réelle observée
            rem=$(( (cal_rem + obs_rem) / 2 ))
        else
            rem=$cal_rem
        fi
        if (( rem < 1 )); then rem=1; fi
    fi

    if (( rem == 0 )); then
        fin_clock="$(date +%H:%M 2>/dev/null || echo '--:--')"
    else
        fin_clock="$(date -d "+${rem} seconds" +%H:%M 2>/dev/null || date +%H:%M 2>/dev/null || echo '--:--')"
    fi

    local bar_w=24 filled empty bar i
    filled=$(( pct * bar_w / 100 ))
    empty=$(( bar_w - filled ))
    bar=""
    for (( i = 0; i < filled; i++ )); do bar+="█"; done
    for (( i = 0; i < empty; i++ )); do bar+="░"; done

    if [[ -z "$detail" ]]; then
        detail="$(_pk_last_log_line)"
    fi
    if (( ${#detail} > 72 )); then
        detail="${detail:0:69}..."
    fi
    if (( ${#label} > 54 )); then
        label="${label:0:51}..."
    fi

    local e_str r_str
    e_str="$(pk_fmt_duration "$elapsed")"
    r_str="$(pk_fmt_duration "$rem")"

    if (( PK_PROG_IS_TTY )); then
        local c_cyan=$'\033[36m' c_green=$'\033[32m' c_dim=$'\033[90m' c_rst=$'\033[0m' c_bold=$'\033[1m'
        printf '\033[H'
        printf '%s╔══════════════════════════════════════════════════════════════════════════╗%s\n' "$c_cyan" "$c_rst"
        printf '%s║%s  %s%-70s%s  %s║%s\n' "$c_cyan" "$c_rst" "$c_bold" "$PK_PROG_TITLE" "$c_rst" "$c_cyan" "$c_rst"
        printf '%s╠══════════════════════════════════════════════════════════════════════════╣%s\n' "$c_cyan" "$c_rst"
        printf '%s║%s  Étape %d/%d : %-58s  %s║%s\n' "$c_cyan" "$c_rst" "$step_idx" "$step_total" "$label" "$c_cyan" "$c_rst"
        printf '%s║%s  %s[%s]%s %3d%%%-39s  %s║%s\n' "$c_cyan" "$c_rst" "$c_green" "$bar" "$c_rst" "$pct" "" "$c_cyan" "$c_rst"
        printf '%s║%s  Écoulé : %-10s │ Restant estimé : ~%-10s │ Fin : ~%-10s  %s║%s\n' "$c_cyan" "$c_rst" "$e_str" "$r_str" "$fin_clock" "$c_cyan" "$c_rst"
        printf '%s║%s  %s%-70s%s  %s║%s\n' "$c_cyan" "$c_rst" "$c_dim" "${detail:-Initialisation...}" "$c_rst" "$c_cyan" "$c_rst"
        printf '%s╚══════════════════════════════════════════════════════════════════════════╝%s\n' "$c_cyan" "$c_rst"
        printf '\033[J'
    else
        printf '[progress] [%s] %3d%% | %d/%d %s | écoulé=%s restant=~%s fin=~%s | %s\n' \
            "$bar" "$pct" "$step_idx" "$step_total" "$label" "$e_str" "$r_str" "$fin_clock" "${detail:-...}"
    fi
}

pk_run_step() {
    local start_pct="$1" end_pct="$2" est_secs="$3" step_idx="$4" step_total="$5" label="$6"
    shift 6
    if [[ "${1:-}" == "--" ]]; then
        shift
    fi
    if (( est_secs < 1 )); then est_secs=1; fi

    printf '\n=== [%d/%d] %s ===\n' "$step_idx" "$step_total" "$label" >> "$PK_LOG_FILE"
    local step_start cmd_pid rc=0
    step_start="$(date +%s)"

    # Lancer la commande en arrière-plan (sans polluer l'affichage TTY)
    "$@" >> "$PK_LOG_FILE" 2>&1 &
    cmd_pid=$!

    local cur_pct cur_label span max_pct dt st_line st_pct st_lbl
    span=$(( end_pct - start_pct ))
    max_pct=$(( end_pct - 1 ))
    if (( max_pct < start_pct )); then max_pct=$start_pct; fi
    cur_label="$label"
    cur_pct="$start_pct"

    pk_progress_draw "$cur_pct" "$step_idx" "$step_total" "$cur_label"

    while kill -0 "$cmd_pid" 2>/dev/null; do
        sleep 1
        kill -0 "$cmd_pid" 2>/dev/null || break
        dt=$(( $(date +%s) - step_start ))
        cur_pct=$(( start_pct + (dt * span / est_secs) ))
        if (( cur_pct > max_pct )); then cur_pct=$max_pct; fi

        # Prise en compte facultative des jalons exacts (ex. bootstrap-arch.sh)
        if [[ -n "$PK_STATUS_FILE" && -f "$PK_STATUS_FILE" ]]; then
            st_line="$(tail -n 1 "$PK_STATUS_FILE" 2>/dev/null || true)"
            if [[ "$st_line" =~ ^PK_PCT:([0-9]+):(.*)$ ]]; then
                st_pct="${BASH_REMATCH[1]}"
                st_lbl="${BASH_REMATCH[2]}"
                if (( st_pct >= start_pct && st_pct <= max_pct && st_pct > cur_pct )); then
                    cur_pct=$st_pct
                fi
                if [[ -n "$st_lbl" ]]; then
                    cur_label="$st_lbl"
                fi
            fi
        fi
        pk_progress_draw "$cur_pct" "$step_idx" "$step_total" "$cur_label"
    done

    wait "$cmd_pid" || rc=$?
    if (( rc == 0 )); then
        pk_progress_draw "$end_pct" "$step_idx" "$step_total" "$label" "OK"
        return 0
    else
        echo ""
        echo "╔══════════════════════════════════════════════════════════════════════════╗"
        printf "║  ERREUR à l'étape %d/%d : %-48s ║\n" "$step_idx" "$step_total" "${label:0:48}"
        printf "║  Code de sortie : %-54d ║\n" "$rc"
        echo "╠══════════════════════════════════════════════════════════════════════════╣"
        echo "  Dernières lignes du journal ($PK_LOG_FILE) :"
        tail -n 30 "$PK_LOG_FILE" 2>/dev/null | sed 's/^/    /' || true
        echo "╚══════════════════════════════════════════════════════════════════════════╝"
        return "$rc"
    fi
}

if [[ "${1:-}" == "--self-test" ]]; then
    set -euo pipefail
    [[ "$(pk_fmt_duration 45)" == "45s" ]]
    [[ "$(pk_fmt_duration 125)" == "2m 05s" ]]
    [[ "$(pk_fmt_duration 3665)" == "1h 01m 05s" ]]
    _tmp_dir="$(mktemp -d /tmp/pk_prog_st_XXXXXX)"
    trap 'rm -rf "$_tmp_dir"' EXIT
    PK_PROG_IS_TTY=0
    PK_STATUS_FILE="$_tmp_dir/status"
    pk_progress_init 60 "SELF-TEST" "$_tmp_dir/test.log"
    pk_progress_draw 50 1 2 "Test draw" "detail" | grep -q '50%'
    pk_run_step 0 60 2 1 2 "Étape OK" -- bash -c 'echo "hello ok"; sleep 0.1' >/dev/null
    if pk_run_step 60 100 1 2 2 "Étape FAIL" -- bash -c 'echo "boom error"; exit 7' >/dev/null 2>&1; then
        echo "FAIL: expected non-zero rc" >&2
        exit 1
    fi
    grep -q "boom error" "$_tmp_dir/test.log"
    echo "PK-PROGRESS SELF-TEST OK"
    exit 0
fi
