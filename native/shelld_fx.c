/*
 * Project_K — Module Overlay FX & HUD Dimensionnel de `pk-shelld` (`native/shelld_fx.c`).
 * - Masqué au repos (`gtk_widget_hide()` + `malloc_trim(0)`).
 * - Socket `$XDG_RUNTIME_DIR/project_k/fx.sock` (0600) : `HUD x y w h [label]` | `MIN x y w h`.
 * - Reçoit les événements Hyprland via `shelld_common.c` (zéro socket supplémentaire).
 */
#include "shelld.h"

#include <ctype.h>
#include <errno.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <unistd.h>

#define CYBER_ANIM_MS 220.0
#define MINIMAL_ANIM_MS 190.0
#define CLOSE_ANIM_MS 180.0
#define MINIMIZE_ANIM_MS 210.0
#define SNAP_HUD_MS 540.0
#define FX_RECT_CACHE_CAP 16

typedef struct {
    char addr[32];
    double x, y, w, h;
    guint64 stamp;
} FxRectEntry;

typedef enum {
    FX_NONE = 0,
    FX_WINDOW_OPEN = 1,
    FX_WINDOW_CLOSE = 2,
    FX_SNAP_HUD = 3,
    FX_MINIMIZE = 4
} FxMode;

static GtkWidget *g_win = NULL;
static GtkWidget *g_area = NULL;

static FxMode g_mode = FX_NONE;
static PkFxStyle g_active_style = PK_FX_STYLE_CYBER_SCAN;
static double g_anim_ms = CYBER_ANIM_MS;
static double g_rx = 200.0, g_ry = 140.0, g_rw = 640.0, g_rh = 420.0;
static double g_ac_r = 0.88, g_ac_g = 0.90, g_ac_b = 0.94;
static double g_rounding = 12.0;
static char g_hud_label[80] = {0};

static FxRectEntry g_rect_cache[FX_RECT_CACHE_CAP];
static guint64 g_rect_stamp = 1;
static char g_probe_addr[32] = {0};
static int g_probe_retries = 0;

static gint64 g_start_us = 0;
static guint g_timer_id = 0;
static guint g_open_delay_id = 0;

static int g_ipc_fd = -1;
static guint g_ipc_watch = 0;
static char g_ipc_sock_path[108] = {0};

static void sync_theme_colors(void) {
    const PkTheme *t = shelld_theme_get();
    g_ac_r = (double)t->ac_r / 255.0;
    g_ac_g = (double)t->ac_g / 255.0;
    g_ac_b = (double)t->ac_b / 255.0;
    g_rounding = (double)t->window_rounding;
}

static int is_ignored_overlay_json(const char *json) {
    if (!json) return 0;
    static const char *ignored[] = {
        "PROJECT_K // AVATAR",
        "PROJECT_K // BAR",
        "PROJECT_K // WALLPAPER",
        "PROJECT_K // LOCK",
        "PROJECT_K // NOTIFY",
        "PROJECT_K // SWITCH",
        "PROJECT_K // SPATIAL 3D",
        "PROJECT_K // NETMAP 3D",
        NULL
    };
    for (int i = 0; ignored[i] != NULL; i++) {
        if (strstr(json, ignored[i]) != NULL) return 1;
    }
    return 0;
}

static int parse_hypr_rect(const char *json, double *x, double *y, double *w, double *h) {
    if (!json || !x || !y || !w || !h) return 0;
    if (is_ignored_overlay_json(json)) return 0;
    double tx = 0, ty = 0, tw = 0, th = 0;
    if (!shelld_json_get_int_pair(json, "at", &tx, &ty)) return 0;
    if (!shelld_json_get_int_pair(json, "size", &tw, &th)) return 0;
    if (tw < 120.0 || th < 120.0) return 0;
    *x = tx; *y = ty; *w = tw; *h = th;
    return 1;
}

static void normalize_addr(const char *raw, char *out, size_t cap) {
    if (!out || cap < 4) return;
    out[0] = '\0';
    if (!raw || !*raw) return;
    while (*raw && isspace((unsigned char)*raw)) raw++;
    const char *src = raw;
    if (strncmp(src, "0x", 2) == 0 || strncmp(src, "0X", 2) == 0) src += 2;
    out[0] = '0'; out[1] = 'x';
    size_t n = 2;
    while (*src && *src != ',' && *src != '\n' && *src != '\r' && isxdigit((unsigned char)*src) && n + 1 < cap) {
        out[n++] = (char)tolower((unsigned char)*src++);
    }
    out[n] = '\0';
    if (n <= 2) out[0] = '\0';
}

static void rect_cache_put(const char *addr, double x, double y, double w, double h) {
    if (!addr || !*addr || w < 60.0 || h < 60.0) return;
    int free_idx = -1, lru_idx = 0;
    guint64 min_s = G_MAXUINT64;
    for (int i = 0; i < FX_RECT_CACHE_CAP; i++) {
        if (g_rect_cache[i].addr[0] && strcmp(g_rect_cache[i].addr, addr) == 0) {
            g_rect_cache[i].x = x; g_rect_cache[i].y = y; g_rect_cache[i].w = w; g_rect_cache[i].h = h;
            g_rect_cache[i].stamp = g_rect_stamp++;
            return;
        }
        if (!g_rect_cache[i].addr[0] && free_idx < 0) free_idx = i;
        if (g_rect_cache[i].stamp < min_s) { min_s = g_rect_cache[i].stamp; lru_idx = i; }
    }
    int slot = (free_idx >= 0) ? free_idx : lru_idx;
    snprintf(g_rect_cache[slot].addr, sizeof(g_rect_cache[slot].addr), "%s", addr);
    g_rect_cache[slot].x = x; g_rect_cache[slot].y = y; g_rect_cache[slot].w = w; g_rect_cache[slot].h = h;
    g_rect_cache[slot].stamp = g_rect_stamp++;
}

static int rect_cache_take(const char *addr, double *x, double *y, double *w, double *h, int erase) {
    if (!addr || !*addr) return 0;
    for (int i = 0; i < FX_RECT_CACHE_CAP; i++) {
        if (g_rect_cache[i].addr[0] && strcmp(g_rect_cache[i].addr, addr) == 0) {
            if (x) *x = g_rect_cache[i].x;
            if (y) *y = g_rect_cache[i].y;
            if (w) *w = g_rect_cache[i].w;
            if (h) *h = g_rect_cache[i].h;
            if (erase) g_rect_cache[i].addr[0] = '\0';
            return 1;
        }
    }
    return 0;
}

static int query_hypr_active_rect(double *x, double *y, double *w, double *h) {
    char buf[4096];
    if (!shelld_hypr_query("j/activewindow", buf, sizeof(buf))) return 0;
    if (parse_hypr_rect(buf, x, y, w, h)) {
        char raw_addr[40] = {0}, norm[32] = {0};
        if (shelld_json_get_string(buf, "address", raw_addr, sizeof(raw_addr))) {
            normalize_addr(raw_addr, norm, sizeof(norm));
            rect_cache_put(norm, *x, *y, *w, *h);
        }
        return 1;
    }
    return 0;
}

static int query_hypr_client_rect(const char *target_addr, double *x, double *y, double *w, double *h) {
    if (!target_addr || !*target_addr) return 0;
    static char cl_buf[65536];
    if (!shelld_hypr_query("j/clients", cl_buf, sizeof(cl_buf))) return 0;
    const char *p = cl_buf;
    while ((p = strchr(p, '{')) != NULL) {
        int depth = 0, in_s = 0, esc = 0;
        const char *end = NULL;
        for (const char *q = p; *q; q++) {
            if (in_s) {
                if (esc) esc = 0;
                else if (*q == '\\') esc = 1;
                else if (*q == '"') in_s = 0;
            } else {
                if (*q == '"') in_s = 1;
                else if (*q == '{') depth++;
                else if (*q == '}' && --depth == 0) { end = q; break; }
            }
        }
        if (!end) break;
        size_t len = (size_t)(end - p + 1);
        if (len < 4096) {
            char slice[4096];
            memcpy(slice, p, len);
            slice[len] = '\0';
            char raw_a[40] = {0}, norm_a[32] = {0};
            if (shelld_json_get_string(slice, "address", raw_a, sizeof(raw_a))) {
                normalize_addr(raw_a, norm_a, sizeof(norm_a));
                if (strcmp(norm_a, target_addr) == 0) {
                    int mapped = 0;
                    (void)shelld_json_get_bool(slice, "mapped", &mapped);
                    if (!mapped) return 0;
                    if (parse_hypr_rect(slice, x, y, w, h)) {
                        rect_cache_put(norm_a, *x, *y, *w, *h);
                        return 1;
                    }
                    return 0;
                }
            }
        }
        p = end + 1;
    }
    return 0;
}

static void draw_round_rect(cairo_t *cr, double x, double y, double w, double h, double r) {
    if (r > w * 0.5) r = w * 0.5;
    if (r > h * 0.5) r = h * 0.5;
    cairo_new_sub_path(cr);
    cairo_arc(cr, x + w - r, y + r, r, -M_PI * 0.5, 0.0);
    cairo_arc(cr, x + w - r, y + h - r, r, 0.0, M_PI * 0.5);
    cairo_arc(cr, x + r, y + h - r, r, M_PI * 0.5, M_PI);
    cairo_arc(cr, x + r, y + r, r, M_PI, M_PI * 1.5);
    cairo_close_path(cr);
}

static void draw_corner_brackets(cairo_t *cr, double x, double y, double w, double h, double len, double lw) {
    if (len > w * 0.35) len = w * 0.35;
    if (len > h * 0.35) len = h * 0.35;
    cairo_set_line_width(cr, lw);
    cairo_set_line_cap(cr, CAIRO_LINE_CAP_SQUARE);
    cairo_move_to(cr, x, y + len); cairo_line_to(cr, x, y); cairo_line_to(cr, x + len, y);
    cairo_move_to(cr, x + w - len, y); cairo_line_to(cr, x + w, y); cairo_line_to(cr, x + w, y + len);
    cairo_move_to(cr, x + w, y + h - len); cairo_line_to(cr, x + w, y + h); cairo_line_to(cr, x + w - len, y + h);
    cairo_move_to(cr, x + len, y + h); cairo_line_to(cr, x, y + h); cairo_line_to(cr, x, y + h - len);
    cairo_stroke(cr);
}

static void draw_rounded_corners(cairo_t *cr, double x, double y, double w, double h, double r, double len, double lw) {
    if (r < 2.0) { draw_corner_brackets(cr, x, y, w, h, len, lw); return; }
    if (r > w * 0.25) r = w * 0.25;
    if (r > h * 0.25) r = h * 0.25;
    double seg = fmax(4.0, len - r);
    if (seg > w * 0.28) seg = w * 0.28;
    if (seg > h * 0.28) seg = h * 0.28;
    cairo_set_line_width(cr, lw);
    cairo_set_line_cap(cr, CAIRO_LINE_CAP_ROUND);
    cairo_new_path(cr);
    cairo_move_to(cr, x, y + r + seg); cairo_line_to(cr, x, y + r);
    cairo_arc(cr, x + r, y + r, r, M_PI, M_PI * 1.5); cairo_line_to(cr, x + r + seg, y);
    cairo_move_to(cr, x + w - r - seg, y); cairo_line_to(cr, x + w - r, y);
    cairo_arc(cr, x + w - r, y + r, r, -M_PI * 0.5, 0.0); cairo_line_to(cr, x + w, y + r + seg);
    cairo_move_to(cr, x + w, y + h - r - seg); cairo_line_to(cr, x + w, y + h - r);
    cairo_arc(cr, x + w - r, y + h - r, r, 0.0, M_PI * 0.5); cairo_line_to(cr, x + w - r - seg, y + h);
    cairo_move_to(cr, x + r + seg, y + h); cairo_line_to(cr, x + r, y + h);
    cairo_arc(cr, x + r, y + h - r, r, M_PI * 0.5, M_PI); cairo_line_to(cr, x, y + h - r - seg);
    cairo_stroke(cr);
}

static void render_window_fx(cairo_t *cr, double t, int opening) {
    double e = opening ? (1.0 - pow(1.0 - t, 3.0)) : (t * t);
    double alpha = opening
        ? (t < 0.14 ? (t / 0.14) : (1.0 - pow(fmax(0.0, (t - 0.24) / 0.76), 1.5)))
        : (1.0 - pow(t, 1.35));
    if (alpha <= 0.015) return;

    /* Synchronisé avec Hyprland `popin 94%` pour un alignement bord-à-bord sans décalage */
    double scale = opening ? (0.94 + 0.06 * e) : (1.0 - 0.06 * e);
    double bw = fmax(4.0, g_rw * scale);
    double bh = fmax(4.0, g_rh * scale);
    double bx = g_rx + (g_rw - bw) * 0.5;
    double by = g_ry + (g_rh - bh) * 0.5;
    double rr = fmax(0.0, g_rounding * scale);

    draw_round_rect(cr, bx + 0.5, by + 0.5, fmax(1.0, bw - 1.0), fmax(1.0, bh - 1.0), rr);
    cairo_set_line_width(cr, 3.2);
    cairo_set_source_rgba(cr, g_ac_r, g_ac_g, g_ac_b, alpha * 0.10);
    cairo_stroke_preserve(cr);
    cairo_set_line_width(cr, 1.15);
    cairo_set_source_rgba(cr, g_ac_r, g_ac_g, g_ac_b, alpha * (g_active_style == PK_FX_STYLE_MINIMAL ? 0.52 : 0.34));
    cairo_stroke(cr);

    if (g_active_style == PK_FX_STYLE_CYBER_SCAN) {
        cairo_save(cr);
        draw_round_rect(cr, g_rx, g_ry, g_rw, g_rh, g_rounding);
        cairo_clip(cr);

        double scan_pos = opening ? e : (1.0 - e);
        double sy = g_ry + scan_pos * g_rh;
        double band_h = fmin(72.0, fmax(36.0, g_rh * 0.20));
        cairo_pattern_t *pat = opening
            ? cairo_pattern_create_linear(0, sy - band_h, 0, sy + band_h * 0.25)
            : cairo_pattern_create_linear(0, sy - band_h * 0.25, 0, sy + band_h);
        cairo_pattern_add_color_stop_rgba(pat, 0.0, g_ac_r, g_ac_g, g_ac_b, 0.0);
        cairo_pattern_add_color_stop_rgba(pat, 0.55, g_ac_r, g_ac_g, g_ac_b, alpha * 0.11);
        cairo_pattern_add_color_stop_rgba(pat, 1.0, g_ac_r, g_ac_g, g_ac_b, 0.0);
        cairo_set_source(cr, pat);
        cairo_rectangle(cr, g_rx, opening ? (sy - band_h) : (sy - band_h * 0.25), g_rw, band_h * 1.25);
        cairo_fill(cr);
        cairo_pattern_destroy(pat);

        cairo_set_line_width(cr, 1.0);
        cairo_set_source_rgba(cr, g_ac_r, g_ac_g, g_ac_b, alpha * 0.36);
        cairo_move_to(cr, g_rx + g_rounding * 0.5, sy);
        cairo_line_to(cr, g_rx + g_rw - g_rounding * 0.5, sy);
        cairo_stroke(cr);
        cairo_restore(cr);
    }

    cairo_set_source_rgba(cr, g_ac_r, g_ac_g, g_ac_b, alpha * 0.78);
    draw_rounded_corners(cr, bx, by, bw, bh, rr, 22.0, 1.6);
}

static void render_minimize_fx(cairo_t *cr, double t) {
    double e = 1.0 - pow(1.0 - t, 3.0);
    double alpha = (1.0 - t) * (1.0 - t) * 0.58;
    if (alpha <= 0.015) return;

    double sw = fmax(80.0, g_rw * (1.0 - 0.28 * e));
    double sh = fmax(48.0, g_rh * (1.0 - 0.44 * e));
    double sx = g_rx + (g_rw - sw) * 0.5;
    double sy = g_ry + (g_rh - sh) + 56.0 * e;
    double rr = fmin(g_rounding, fmin(sw, sh) * 0.25);

    cairo_set_line_width(cr, 1.2);
    cairo_set_source_rgba(cr, g_ac_r, g_ac_g, g_ac_b, alpha * 0.65);
    draw_round_rect(cr, sx + 0.5, sy + 0.5, fmax(1.0, sw - 1.0), fmax(1.0, sh - 1.0), rr);
    cairo_stroke(cr);
    cairo_set_source_rgba(cr, g_ac_r, g_ac_g, g_ac_b, alpha);
    draw_rounded_corners(cr, sx, sy, sw, sh, rr, 16.0, 1.5);

    double cx = sx + sw * 0.5, cy = sy + sh - 6.0;
    cairo_set_line_cap(cr, CAIRO_LINE_CAP_ROUND);
    cairo_set_line_width(cr, 1.6);
    cairo_set_source_rgba(cr, g_ac_r, g_ac_g, g_ac_b, alpha * 0.85);
    cairo_move_to(cr, cx - 8.0, cy - 4.0);
    cairo_line_to(cr, cx, cy + 3.0);
    cairo_line_to(cr, cx + 8.0, cy - 4.0);
    cairo_stroke(cr);
}

static void render_snap_hud(cairo_t *cr, double elapsed_ms) {
    double t = fmin(1.0, elapsed_ms / SNAP_HUD_MS);
    double alpha;
    if (elapsed_ms < 55.0) alpha = elapsed_ms / 55.0;
    else if (elapsed_ms < 330.0) alpha = 1.0;
    else {
        double ft = fmin(1.0, (elapsed_ms - 330.0) / (SNAP_HUD_MS - 330.0));
        alpha = 1.0 - ft * ft;
    }
    if (alpha <= 0.015) return;

    cairo_set_line_width(cr, 1.0);
    cairo_set_source_rgba(cr, g_ac_r, g_ac_g, g_ac_b, alpha * 0.24);
    draw_round_rect(cr, g_rx + 0.5, g_ry + 0.5, fmax(1.0, g_rw - 1.0), fmax(1.0, g_rh - 1.0), g_rounding);
    cairo_stroke(cr);
    cairo_set_source_rgba(cr, g_ac_r, g_ac_g, g_ac_b, alpha * 0.62);
    draw_rounded_corners(cr, g_rx + 1.0, g_ry + 1.0, fmax(1.0, g_rw - 2.0), fmax(1.0, g_rh - 2.0), g_rounding, 20.0, 1.5);

    char dim_txt[64];
    snprintf(dim_txt, sizeof(dim_txt), "%d × %d px", (int)llround(g_rw), (int)llround(g_rh));
    cairo_select_font_face(cr, "Monospace", CAIRO_FONT_SLANT_NORMAL, CAIRO_FONT_WEIGHT_BOLD);
    cairo_set_font_size(cr, 17.0);
    cairo_text_extents_t ext_main;
    cairo_text_extents(cr, dim_txt, &ext_main);

    int has_sub = (g_hud_label[0] != '\0');
    cairo_text_extents_t ext_sub;
    memset(&ext_sub, 0, sizeof(ext_sub));
    if (has_sub) {
        cairo_set_font_size(cr, 10.0);
        cairo_text_extents(cr, g_hud_label, &ext_sub);
    }

    double content_w = fmax(ext_main.width, has_sub ? ext_sub.width : 0.0);
    double pill_w = fmax(168.0, content_w + 38.0);
    double pill_h = has_sub ? 62.0 : 46.0;
    double cx = g_rx + g_rw * 0.5, cy = g_ry + g_rh * 0.5;
    double px = cx - pill_w * 0.5, py = cy - pill_h * 0.5;

    draw_round_rect(cr, px, py, pill_w, pill_h, 10.0);
    cairo_set_source_rgba(cr, 10.0 / 255.0, 12.0 / 255.0, 16.0 / 255.0, alpha * 0.84);
    cairo_fill_preserve(cr);
    cairo_set_line_width(cr, 1.0);
    cairo_set_source_rgba(cr, g_ac_r, g_ac_g, g_ac_b, alpha * 0.34);
    cairo_stroke(cr);

    cairo_set_font_size(cr, 17.0);
    cairo_set_source_rgba(cr, 229.0 / 255.0, 231.0 / 255.0, 235.0 / 255.0, alpha * 0.96);
    cairo_move_to(cr, cx - (ext_main.width * 0.5 + ext_main.x_bearing), has_sub ? (py + 25.0) : (py + 29.0));
    cairo_show_text(cr, dim_txt);
    if (has_sub) {
        cairo_set_font_size(cr, 10.0);
        cairo_set_source_rgba(cr, g_ac_r, g_ac_g, g_ac_b, alpha * 0.78);
        cairo_move_to(cr, cx - (ext_sub.width * 0.5 + ext_sub.x_bearing), py + 42.0);
        cairo_show_text(cr, g_hud_label);
    }

    double bar_w = pill_w - 30.0, bx = px + 15.0, by = py + pill_h - 8.0;
    cairo_set_line_cap(cr, CAIRO_LINE_CAP_ROUND);
    cairo_set_line_width(cr, 2.5);
    cairo_set_source_rgba(cr, 1.0, 1.0, 1.0, alpha * 0.14);
    cairo_move_to(cr, bx, by); cairo_line_to(cr, bx + bar_w, by); cairo_stroke(cr);
    double rem_w = bar_w * fmax(0.0, 1.0 - t);
    if (rem_w > 1.0) {
        cairo_set_source_rgba(cr, g_ac_r, g_ac_g, g_ac_b, alpha * 0.65);
        cairo_move_to(cr, bx, by); cairo_line_to(cr, bx + rem_w, by); cairo_stroke(cr);
    }
}

static gboolean on_draw(GtkWidget *widget, cairo_t *cr, gpointer data) {
    (void)widget; (void)data;
    cairo_set_operator(cr, CAIRO_OPERATOR_SOURCE);
    cairo_set_source_rgba(cr, 0, 0, 0, 0);
    cairo_paint(cr);
    if (g_start_us <= 0 || g_mode == FX_NONE) return FALSE;
    double elapsed_ms = (double)(g_get_monotonic_time() - g_start_us) / 1000.0;
    double t = fmin(1.0, elapsed_ms / g_anim_ms);
    cairo_set_operator(cr, CAIRO_OPERATOR_OVER);
    if (g_mode == FX_SNAP_HUD) render_snap_hud(cr, elapsed_ms);
    else if (g_mode == FX_MINIMIZE) render_minimize_fx(cr, t);
    else if (g_mode == FX_WINDOW_OPEN) render_window_fx(cr, t, 1);
    else if (g_mode == FX_WINDOW_CLOSE) render_window_fx(cr, t, 0);
    return FALSE;
}

static gboolean on_anim_tick(gpointer data) {
    (void)data;
    double elapsed_ms = (double)(g_get_monotonic_time() - g_start_us) / 1000.0;
    if (elapsed_ms >= g_anim_ms + 24.0) {
        g_timer_id = 0;
        g_start_us = 0;
        g_mode = FX_NONE;
        if (g_win) gtk_widget_hide(g_win);
        shelld_trim_memory();
        return G_SOURCE_REMOVE;
    }
    if (g_area) gtk_widget_queue_draw(g_area);
    return G_SOURCE_CONTINUE;
}

static void show_overlay(void) {
    if (!g_win || !g_area) return;
    g_start_us = g_get_monotonic_time();
    gtk_widget_show_all(g_win);
    if (gtk_widget_get_window(g_win)) {
        cairo_region_t *empty = cairo_region_create();
        gdk_window_input_shape_combine_region(gtk_widget_get_window(g_win), empty, 0, 0);
        cairo_region_destroy(empty);
    }
    gtk_widget_queue_draw(g_area);
    if (g_timer_id == 0) g_timer_id = g_timeout_add(16, on_anim_tick, NULL);
}

static void start_window_fx_rect(int opening, double rx, double ry, double rw, double rh) {
    if (!g_win || !g_area || rw < 60.0 || rh < 60.0) return;
    PkFxStyle st = shelld_bar_cfg_get()->fx_style;
    if (st == PK_FX_STYLE_OFF) return;
    sync_theme_colors();
    g_active_style = st;
    g_mode = opening ? FX_WINDOW_OPEN : FX_WINDOW_CLOSE;
    g_anim_ms = opening ? ((st == PK_FX_STYLE_MINIMAL) ? MINIMAL_ANIM_MS : CYBER_ANIM_MS) : CLOSE_ANIM_MS;
    g_rx = rx; g_ry = ry; g_rw = rw; g_rh = rh;
    g_hud_label[0] = '\0';
    show_overlay();
}

static void trigger_minimize_fx(double x, double y, double w, double h) {
    if (!g_win || !g_area || w < 60.0 || h < 60.0) return;
    sync_theme_colors();
    g_mode = FX_MINIMIZE;
    g_anim_ms = MINIMIZE_ANIM_MS;
    g_rx = x; g_ry = y; g_rw = w; g_rh = h;
    g_hud_label[0] = '\0';
    show_overlay();
}

static void trigger_snap_hud(double x, double y, double w, double h, const char *label) {
    if (!g_win || !g_area || w < 60.0 || h < 60.0) return;
    sync_theme_colors();
    g_mode = FX_SNAP_HUD;
    g_anim_ms = SNAP_HUD_MS;
    g_rx = x; g_ry = y; g_rw = w; g_rh = h;
    snprintf(g_hud_label, sizeof(g_hud_label), "%s", (label && *label) ? label : "");
    show_overlay();
}

static gboolean on_delayed_open_fx(gpointer data) {
    (void)data;
    g_open_delay_id = 0;
    double rx = 0, ry = 0, rw = 0, rh = 0;
    if (query_hypr_client_rect(g_probe_addr, &rx, &ry, &rw, &rh)) {
        start_window_fx_rect(1, rx, ry, rw, rh);
        return G_SOURCE_REMOVE;
    }
    if (++g_probe_retries <= 3) {
        g_open_delay_id = g_timeout_add(25, on_delayed_open_fx, NULL);
    }
    return G_SOURCE_REMOVE;
}

void shelld_fx_on_hypr_event(const char *line) {
    if (!line) return;
    if (strncmp(line, "openwindow>>", 12) == 0) {
        if (!strstr(line, "PROJECT_K //") && !strstr(line, ",wofi,") && !strstr(line, ",pk-shelld,")) {
            char norm[32] = {0};
            normalize_addr(line + 12, norm, sizeof(norm));
            if (norm[0]) {
                snprintf(g_probe_addr, sizeof(g_probe_addr), "%s", norm);
                g_probe_retries = 0;
                if (g_open_delay_id) g_source_remove(g_open_delay_id);
                g_open_delay_id = g_timeout_add(45, on_delayed_open_fx, NULL);
            }
        }
    } else if (strncmp(line, "closewindow>>", 13) == 0) {
        if (g_mode != FX_SNAP_HUD && g_mode != FX_MINIMIZE) {
            char norm[32] = {0};
            normalize_addr(line + 13, norm, sizeof(norm));
            double rx = 0, ry = 0, rw = 0, rh = 0;
            if (rect_cache_take(norm, &rx, &ry, &rw, &rh, 1)) {
                start_window_fx_rect(0, rx, ry, rw, rh);
            }
        }
    } else if (strncmp(line, "activewindowv2>>", 16) == 0 || strncmp(line, "movewindow>>", 12) == 0) {
        double ax = 0, ay = 0, aw = 0, ah = 0;
        (void)query_hypr_active_rect(&ax, &ay, &aw, &ah);
    }
}

void shelld_fx_on_theme_changed(void) {
    sync_theme_colors();
}

static gboolean on_ipc_accept(GIOChannel *src, GIOCondition cond, gpointer data) {
    (void)src; (void)data;
    if (cond & (G_IO_HUP | G_IO_ERR)) return G_SOURCE_REMOVE;
    for (;;) {
        int cfd = accept(g_ipc_fd, NULL, NULL);
        if (cfd < 0) break;
        struct timeval tv = {0, 40000};
        setsockopt(cfd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
        char buf[256];
        ssize_t n = read(cfd, buf, sizeof(buf) - 1);
        close(cfd);
        if (n <= 0) continue;
        buf[n] = '\0';
        if (strncmp(buf, "HUD ", 4) == 0) {
            double hx = 0, hy = 0, hw = 0, hh = 0;
            char lbl[64] = {0};
            if (sscanf(buf + 4, "%lf %lf %lf %lf %63[^\r\n]", &hx, &hy, &hw, &hh, lbl) >= 4 && hw >= 60.0 && hh >= 60.0) {
                char *lp = lbl;
                while (*lp && isspace((unsigned char)*lp)) lp++;
                trigger_snap_hud(hx, hy, hw, hh, lp);
            }
        } else if (strncmp(buf, "MIN ", 4) == 0) {
            double mx = 0, my = 0, mw = 0, mh = 0;
            if (sscanf(buf + 4, "%lf %lf %lf %lf", &mx, &my, &mw, &mh) == 4 && mw >= 60.0 && mh >= 60.0) {
                trigger_minimize_fx(mx, my, mw, mh);
            }
        }
    }
    return G_SOURCE_CONTINUE;
}

int shelld_fx_init(void) {
    sync_theme_colors();
    g_win = gtk_window_new(GTK_WINDOW_TOPLEVEL);
    gtk_window_set_title(GTK_WINDOW(g_win), "PROJECT_K // FX");
    gtk_window_set_decorated(GTK_WINDOW(g_win), FALSE);
    gtk_window_set_accept_focus(GTK_WINDOW(g_win), FALSE);
    gtk_widget_set_app_paintable(g_win, TRUE);

    GdkScreen *scr = gtk_widget_get_screen(g_win);
    if (scr && gdk_screen_is_composited(scr)) {
        GdkVisual *vis = gdk_screen_get_rgba_visual(scr);
        if (vis) gtk_widget_set_visual(g_win, vis);
    }

    gtk_layer_init_for_window(GTK_WINDOW(g_win));
    gtk_layer_set_namespace(GTK_WINDOW(g_win), "pk-fx");
    gtk_layer_set_layer(GTK_WINDOW(g_win), GTK_LAYER_SHELL_LAYER_OVERLAY);
    gtk_layer_set_keyboard_mode(GTK_WINDOW(g_win), GTK_LAYER_SHELL_KEYBOARD_MODE_NONE);
    gtk_layer_set_exclusive_zone(GTK_WINDOW(g_win), -1);
    gtk_layer_set_anchor(GTK_WINDOW(g_win), GTK_LAYER_SHELL_EDGE_TOP, TRUE);
    gtk_layer_set_anchor(GTK_WINDOW(g_win), GTK_LAYER_SHELL_EDGE_BOTTOM, TRUE);
    gtk_layer_set_anchor(GTK_WINDOW(g_win), GTK_LAYER_SHELL_EDGE_LEFT, TRUE);
    gtk_layer_set_anchor(GTK_WINDOW(g_win), GTK_LAYER_SHELL_EDGE_RIGHT, TRUE);

    g_area = gtk_drawing_area_new();
    gtk_container_add(GTK_CONTAINER(g_win), g_area);
    g_signal_connect(g_area, "draw", G_CALLBACK(on_draw), NULL);

    double ax = 0, ay = 0, aw = 0, ah = 0;
    (void)query_hypr_active_rect(&ax, &ay, &aw, &ah);

    g_ipc_fd = shelld_setup_unix_server("PROJECT_K_FX_SOCK_PATH", "fx.sock", g_ipc_sock_path, sizeof(g_ipc_sock_path));
    if (g_ipc_fd >= 0) {
        GIOChannel *ich = g_io_channel_unix_new(g_ipc_fd);
        g_ipc_watch = g_io_add_watch(ich, G_IO_IN | G_IO_HUP | G_IO_ERR, on_ipc_accept, NULL);
        g_io_channel_unref(ich);
    }
    return 0;
}

void shelld_fx_cleanup(void) {
    if (g_timer_id) { g_source_remove(g_timer_id); g_timer_id = 0; }
    if (g_open_delay_id) { g_source_remove(g_open_delay_id); g_open_delay_id = 0; }
    if (g_ipc_watch) { g_source_remove(g_ipc_watch); g_ipc_watch = 0; }
    if (g_ipc_fd >= 0) { close(g_ipc_fd); g_ipc_fd = -1; }
    if (g_ipc_sock_path[0]) { unlink(g_ipc_sock_path); g_ipc_sock_path[0] = '\0'; }
    if (g_win) { gtk_widget_destroy(g_win); g_win = NULL; g_area = NULL; }
}

int shelld_fx_self_test(void) {
    double x = 0, y = 0, w = 0, h = 0;
    if (!parse_hypr_rect("{\"at\": [12, 48], \"size\": [708, 844]}", &x, &y, &w, &h)) return 1;
    if (parse_hypr_rect("{\"title\": \"PROJECT_K // AVATAR\", \"at\": [12, 48], \"size\": [200, 200]}", &x, &y, &w, &h)) return 2;
    cairo_surface_t *surf = cairo_image_surface_create(CAIRO_FORMAT_ARGB32, 900, 900);
    cairo_t *cr = cairo_create(surf);
    g_rx = x; g_ry = y; g_rw = w; g_rh = h;
    g_active_style = PK_FX_STYLE_CYBER_SCAN;
    render_window_fx(cr, 0.45, 1);
    render_minimize_fx(cr, 0.4);
    snprintf(g_hud_label, sizeof(g_hud_label), "MOITIÉ GAUCHE");
    render_snap_hud(cr, 200.0);
    cairo_status_t st = cairo_status(cr);
    cairo_destroy(cr);
    cairo_surface_destroy(surf);
    return (st == CAIRO_STATUS_SUCCESS) ? 0 : 3;
}
