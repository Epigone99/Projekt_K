# Project_K — Thème Oh My Zsh synchronisé dynamiquement au thème actif de l'OS
# Palette lue depuis project_k-theme.zsh (rechargée automatiquement à chaque changement de mtime).

zmodload -F zsh/stat b:zstat 2>/dev/null || true
zmodload zsh/datetime 2>/dev/null || true
autoload -Uz add-zsh-hook
setopt PROMPT_SUBST

VIRTUAL_ENV_DISABLE_PROMPT=1

typeset -g _PK_ZSH_THEME_MTIME=""
typeset -g _PK_CMD_START=""
typeset -g _PK_CMD_DUR=""
typeset -g _PK_LAST_STATUS=0

_pk_find_theme_file() {
    local candidates=(
        "$HOME/.config/project_k/overlay-os/zsh/project_k-theme.zsh"
        "$HOME/Projekt_K/overlay-os/zsh/project_k-theme.zsh"
    )
    local p
    for p in "${candidates[@]}"; do
        if [[ -r "$p" ]]; then
            print -r -- "$p"
            return 0
        fi
    done
    return 1
}

_pk_venv_info() {
    if [[ -n "${VIRTUAL_ENV:-}" ]]; then
        print -r -- " %F{${_PK_C_SYNC:-#d4d4d8}}(${VIRTUAL_ENV:t})%f"
    fi
}

_pk_sync_zsh_theme() {
    local force="${1:-0}"
    local theme_file mtime=""
    theme_file="$(_pk_find_theme_file 2>/dev/null)" || theme_file=""

    if [[ -n "$theme_file" ]]; then
        if (( $+builtins[zstat] )); then
            mtime="$(zstat +mtime "$theme_file" 2>/dev/null || true)"
        fi
        if [[ "$force" == "1" || "$mtime" != "$_PK_ZSH_THEME_MTIME" || -z "$mtime" ]]; then
            source "$theme_file"
            _PK_ZSH_THEME_MTIME="$mtime"
        elif [[ "$force" != "1" ]]; then
            return 0
        fi
    elif [[ "$force" != "1" && -n "${_PK_C_ACC:-}" ]]; then
        return 0
    fi

    # Valeurs par défaut (Monochrome / Wireframe) si aucun fichier de thème n'existe encore
    : "${PK_ZSH_FG:=#f4f4f5}"
    : "${PK_ZSH_MUTED:=#a1a1aa}"
    : "${PK_ZSH_ACCENT:=#ffffff}"
    : "${PK_ZSH_ACCENT_SEC:=#71717a}"
    : "${PK_ZSH_SYNC:=#d4d4d8}"
    : "${PK_ZSH_DANGER:=#ef4444}"

    if [[ -n "${KITTY_WINDOW_ID:-}" || "${TERM:-}" == "xterm-kitty" ]]; then
        # Indices ANSI mappés par ThemeEngine : SIGUSR1 recolore même les prompts déjà affichés
        typeset -g _PK_C_ACC="5"
        typeset -g _PK_C_SEC="4"
        typeset -g _PK_C_FG="15"
        typeset -g _PK_C_MUT="7"
        typeset -g _PK_C_SYNC="6"
        typeset -g _PK_C_ERR="1"
    else
        # Couleurs 24-bit truecolor pour Terminal · K (VTE), IDE, SSH
        typeset -g _PK_C_ACC="$PK_ZSH_ACCENT"
        typeset -g _PK_C_SEC="$PK_ZSH_ACCENT_SEC"
        typeset -g _PK_C_FG="$PK_ZSH_FG"
        typeset -g _PK_C_MUT="$PK_ZSH_MUTED"
        typeset -g _PK_C_SYNC="$PK_ZSH_SYNC"
        typeset -g _PK_C_ERR="$PK_ZSH_DANGER"
    fi

    ZSH_THEME_GIT_PROMPT_PREFIX=" %F{${_PK_C_MUT}}git:(%f%F{${_PK_C_SEC}}"
    ZSH_THEME_GIT_PROMPT_SUFFIX="%F{${_PK_C_MUT}})%f"
    ZSH_THEME_GIT_PROMPT_DIRTY=" %F{${_PK_C_ERR}}✗%f"
    ZSH_THEME_GIT_PROMPT_CLEAN=""

    PROMPT="%(?.%F{${_PK_C_ACC}}➜.%F{${_PK_C_ERR}}➜)%f %B%F{${_PK_C_FG}}%(4~|…/%2~|%~)%f%b\$(_pk_venv_info)\$(git_prompt_info) "

    ZSH_AUTOSUGGEST_HIGHLIGHT_STYLE="fg=${PK_ZSH_MUTED}"
    if (( $+ZSH_HIGHLIGHT_STYLES )); then
        ZSH_HIGHLIGHT_STYLES[command]="fg=${PK_ZSH_ACCENT},bold"
        ZSH_HIGHLIGHT_STYLES[alias]="fg=${PK_ZSH_ACCENT},bold"
        ZSH_HIGHLIGHT_STYLES[builtin]="fg=${PK_ZSH_ACCENT},bold"
        ZSH_HIGHLIGHT_STYLES[function]="fg=${PK_ZSH_ACCENT_SEC},bold"
        ZSH_HIGHLIGHT_STYLES[unknown-token]="fg=${PK_ZSH_DANGER},bold"
        ZSH_HIGHLIGHT_STYLES[single-hyphen-option]="fg=${PK_ZSH_ACCENT_SEC}"
        ZSH_HIGHLIGHT_STYLES[double-hyphen-option]="fg=${PK_ZSH_ACCENT_SEC}"
        ZSH_HIGHLIGHT_STYLES[path]="fg=${PK_ZSH_FG},underline"
        ZSH_HIGHLIGHT_STYLES[single-quoted-argument]="fg=${PK_ZSH_SYNC}"
        ZSH_HIGHLIGHT_STYLES[double-quoted-argument]="fg=${PK_ZSH_SYNC}"
        ZSH_HIGHLIGHT_STYLES[comment]="fg=${PK_ZSH_MUTED}"
    fi
}

_pk_preexec() {
    _PK_CMD_START="${EPOCHSECONDS:-}"
}

_pk_precmd() {
    _PK_LAST_STATUS=$?
    _PK_CMD_DUR=""
    if [[ -n "$_PK_CMD_START" && -n "${EPOCHSECONDS:-}" ]]; then
        local elapsed=$(( EPOCHSECONDS - _PK_CMD_START ))
        if (( elapsed >= 2 )); then
            _PK_CMD_DUR="${elapsed}s"
        fi
    fi
    _PK_CMD_START=""

    _pk_sync_zsh_theme 0

    local rparts=()
    if (( _PK_LAST_STATUS != 0 )); then
        rparts+=("%F{${_PK_C_ERR}}✗ ${_PK_LAST_STATUS}%f")
    fi
    if [[ -n "$_PK_CMD_DUR" ]]; then
        rparts+=("%F{${_PK_C_SEC}}${_PK_CMD_DUR}%f")
    fi
    rparts+=("%F{${_PK_C_MUT}}%D{%H:%M}%f")
    RPROMPT="${(j: :)rparts}"
}

add-zsh-hook preexec _pk_preexec
add-zsh-hook precmd _pk_precmd

_pk_sync_zsh_theme 1
