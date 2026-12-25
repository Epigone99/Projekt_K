/*
 * Project_K — Démon Natif C Unifié (`native/pk-shelld`)
 * Regroupe dans un unique processus GTK3/Cairo/LayerShell/GDBus :
 *   - Fond d'écran persistant 0-flicker (`wall.sock`, CACHE_CAP=2 + malloc_trim)
 *   - Overlay FX & HUD dimensionnel (`fx.sock`)
 *   - Avatar bureau Jarvis/Capri (`avatar.sock`)
 *   - Notifications D-Bus `org.freedesktop.Notifications` + bandeaux (`notify.sock`)
 *   - Barre supérieure 3 zones & icônes vectorielles Cairo (`PROJECT_K // BAR`)
 */
#ifndef PROJECT_K_SHELLD_H
#define PROJECT_K_SHELLD_H

#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif

#include <gtk/gtk.h>
#include <gio/gio.h>
#include <cairo.h>
#include <gdk-pixbuf/gdk-pixbuf.h>
#include <gtk-layer-shell.h>
#include <stddef.h>

typedef enum {
    PK_FX_STYLE_CYBER_SCAN = 0,
    PK_FX_STYLE_MINIMAL    = 1,
    PK_FX_STYLE_OFF        = 2
} PkFxStyle;

typedef struct {
    int bg_r, bg_g, bg_b;
    int panel_r, panel_g, panel_b;
    char fg[16];
    int fg_r, fg_g, fg_b;
    char muted[16];
    int muted_r, muted_g, muted_b;
    char accent[16];
    int ac_r, ac_g, ac_b;
    char sec[16];
    int sec_r, sec_g, sec_b;
    char danger[16];
    int dn_r, dn_g, dn_b;
    double opacity;
    int border_radius;
    int window_rounding;
    int rounded_mode; /* 1 = rounded, 0 = sharp */
} PkTheme;

typedef struct {
    char style[16];    /* "floating" | "solid" */
    char position[16]; /* "top" | "bottom" */
    int show_music_visualizer;
    PkFxStyle fx_style;
} PkBarCfg;

/* ── shelld_common.c ─────────────────────────────────────────────────── */
void shelld_trim_memory(void);
void shelld_runtime_dir(char *out, size_t cap);
void shelld_ensure_parent_dir(const char *path);
void shelld_resolve_project_root(char *out, size_t cap);
void shelld_resolve_pkctl(char *out, size_t cap);
const char *shelld_subcmd_relpath(const char *subcmd);
int  shelld_resolve_subcmd_script(const char *subcmd, char *out, size_t cap);
void shelld_spawn_pkctl(const char *subcmd);
void shelld_spawn_detached(char *const argv[]);
int  shelld_setup_unix_server(const char *env_override, const char *filename, char *out_path, size_t out_cap);
void shelld_get_monitor_size(int *out_w, int *out_h);

void shelld_theme_init_defaults(PkTheme *t);
int  shelld_parse_hex_rgb(const char *hex, int *r, int *g, int *b);
int  shelld_parse_theme_runtime(const char *txt, PkTheme *t);
int  shelld_parse_hypr_colors(const char *txt, PkTheme *t);
void shelld_theme_load(void);
const PkTheme *shelld_theme_get(void);

int  shelld_parse_bar_cfg_json(const char *txt, PkBarCfg *cfg);
void shelld_bar_cfg_load(void);
const PkBarCfg *shelld_bar_cfg_get(void);

int  shelld_hypr_sock_path(const char *sock_name, char *out, size_t cap);
int  shelld_hypr_query(const char *query, char *out, size_t cap);
int  shelld_hypr_dispatch(const char *cmd, const char *lua_fallback);

void shelld_reload_all(void);
void shelld_start_monitors(void);
void shelld_stop_common(void);

/* Utilitaires JSON légers (zéro dépendance externe) */
int  shelld_json_escape(const char *src, char *dst, size_t dst_cap);
int  shelld_json_get_string(const char *json, const char *key, char *out, size_t out_cap);
int  shelld_json_get_int(const char *json, const char *key, int *out);
int  shelld_json_get_longlong(const char *json, const char *key, long long *out);
int  shelld_json_get_bool(const char *json, const char *key, int *out);
int  shelld_json_get_double(const char *json, const char *key, double *out);
int  shelld_json_get_int_pair(const char *json, const char *key, double *a, double *b);
void shelld_expand_home(const char *src, char *out, size_t cap);
int  shelld_read_file_text(const char *path, char *buf, size_t cap);
int  shelld_write_file_atomic(const char *path, const char *data, size_t len, unsigned int mode);
int  shelld_common_self_test(void);

/* ── shelld_wall.c ───────────────────────────────────────────────────── */
int  shelld_wall_init(void);
int  shelld_wall_set_path(const char *path);
int  shelld_wall_set_path_fx(const char *path, int fx, double duration_ms);
int  shelld_wall_apply_workspace(int ws_id);
void shelld_wall_hide(void);
void shelld_wall_cleanup(void);
int  shelld_wall_self_test(void);

/* ── shelld_fx.c ─────────────────────────────────────────────────────── */
int  shelld_fx_init(void);
void shelld_fx_on_hypr_event(const char *line);
void shelld_fx_on_theme_changed(void);
void shelld_fx_cleanup(void);
int  shelld_fx_self_test(void);

/* ── shelld_avatar.c ─────────────────────────────────────────────────── */
int  shelld_avatar_init(void);
void shelld_avatar_set_masked(gboolean masked);
void shelld_avatar_on_theme_changed(void);
void shelld_avatar_cleanup(void);
int  shelld_avatar_self_test(void);

/* ── shelld_notify.c ─────────────────────────────────────────────────── */
int  shelld_notify_init(void);
void shelld_notify_on_theme_changed(void);
void shelld_notify_get_status(int *out_dnd, int *out_unread, int *out_active, int *out_history);
int  shelld_notify_toggle_dnd(void);
void shelld_notify_toggle_center(void);
void shelld_notify_on_workspace_changed(void);
void shelld_notify_cleanup(void);
int  shelld_notify_self_test(void);

/* ── shelld_bar.c ────────────────────────────────────────────────────── */
int  shelld_bar_init(void);
void shelld_bar_on_hypr_event(const char *line);
void shelld_bar_on_theme_changed(void);
void shelld_bar_on_cfg_changed(void);
void shelld_bar_on_notify_changed(void);
void shelld_bar_cleanup(void);
int  shelld_bar_self_test(void);

#endif /* PROJECT_K_SHELLD_H */
