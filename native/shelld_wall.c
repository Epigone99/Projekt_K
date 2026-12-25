/*
 * Project_K — Module Fond d'Écran 0-Flicker de `pk-shelld` (`native/shelld_wall.c`).
 * - Surface Wayland `Layer.BACKGROUND` (`namespace = "pk-wallpaper"`).
 * - CACHE_CAP = 2 + `gdk_pixbuf_new_from_file_at_scale()` + éviction post-fondu (4 s) + `malloc_trim(0)`
 *   -> une seule surface RGB24 en RAM au repos.
 * - Socket `$XDG_RUNTIME_DIR/project_k/wall.sock` (0600) : `SET <path>`, `PING`, `HIDE`.
 */
#include "shelld.h"

#include <ctype.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <unistd.h>

#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif

#define WALL_CACHE_CAP 2
#define WALL_FADE_MS 100.0
#define WALL_EVICT_DELAY_MS 45000

enum WallFx {
    WALL_FX_NONE  = 0,
    WALL_FX_FADE  = 1,
    WALL_FX_OUTER = 2,
    WALL_FX_GROW  = 3,
    WALL_FX_WIPE  = 4
};

typedef struct {
    char path[512];
    time_t mtime;
    int width;
    int height;
    cairo_surface_t *surf;
    guint64 stamp;
} WallCacheEntry;

typedef struct {
    gint gen;
    char path[512];
    time_t mtime;
    int width;
    int height;
    int fx;
    double duration_ms;
    cairo_surface_t *surf;
} WallDecodeJob;

static WallCacheEntry g_cache[WALL_CACHE_CAP];
static guint64 g_stamp_seq = 1;
static volatile gint g_load_gen = 0;

static GtkWidget *g_win = NULL;
static GtkWidget *g_area = NULL;
static cairo_surface_t *g_prev_surf = NULL;
static cairo_surface_t *g_curr_surf = NULL;
static char g_curr_path[512] = {0};
static int g_solid_black = 0;
static gint64 g_fade_start_us = 0;
static int g_fx_type = WALL_FX_FADE;
static double g_fx_duration_ms = WALL_FADE_MS;
static guint g_fade_timer_id = 0;
static guint g_evict_timer_id = 0;
static int g_mon_w = 1440;
static int g_mon_h = 900;
static int g_last_ws_id = 0;

static int g_sock_fd = -1;
static guint g_sock_watch = 0;
static char g_sock_path[108] = {0};

static int parse_fx_name(const char *s) {
    if (!s || !*s) return -1;
    if (strcasecmp(s, "none") == 0)  return WALL_FX_NONE;
    if (strcasecmp(s, "fade") == 0)  return WALL_FX_FADE;
    if (strcasecmp(s, "outer") == 0) return WALL_FX_OUTER;
    if (strcasecmp(s, "grow") == 0)  return WALL_FX_GROW;
    if (strcasecmp(s, "wipe") == 0)  return WALL_FX_WIPE;
    return -1;
}

static int parse_set_fx_cmd(const char *raw, int *out_fx, double *out_ms, char *out_path, size_t out_cap) {
    if (!raw || !out_path || out_cap < 2) return 0;
    const char *p = raw;
    while (*p == ' ' || *p == '\t') p++;
    if (strncmp(p, "SET_FX", 6) != 0) return 0;
    p += 6;
    if (*p != ' ' && *p != '\t') return 0;
    while (*p == ' ' || *p == '\t') p++;

    char fx_buf[32];
    size_t fi = 0;
    while (*p && *p != ' ' && *p != '\t' && *p != '\r' && *p != '\n' && fi + 1 < sizeof(fx_buf)) {
        fx_buf[fi++] = *p++;
    }
    fx_buf[fi] = '\0';
    int fx = parse_fx_name(fx_buf);
    if (fx < 0) return 0;

    while (*p == ' ' || *p == '\t') p++;
    char *endptr = NULL;
    double ms = strtod(p, &endptr);
    if (endptr == p) return 0;
    p = endptr;
    if (ms < 0.0) ms = 0.0;
    if (ms > 3000.0) ms = 3000.0;

    while (*p == ' ' || *p == '\t') p++;
    const char *start = p;
    while (*p && *p != '\r' && *p != '\n') p++;
    size_t n = (size_t)(p - start);
    while (n > 0 && (start[n - 1] == ' ' || start[n - 1] == '\t')) n--;
    if (n == 0 || n >= out_cap) return 0;

    memcpy(out_path, start, n);
    out_path[n] = '\0';
    if (out_fx) *out_fx = fx;
    if (out_ms) *out_ms = ms;
    return 1;
}

static int parse_set_cmd(const char *raw, char *out_path, size_t out_cap) {
    if (!raw || !out_path || out_cap < 2) return 0;
    const char *p = raw;
    while (*p && isspace((unsigned char)*p)) p++;
    if (strncmp(p, "SET ", 4) != 0) return 0;
    p += 4;
    while (*p && isspace((unsigned char)*p)) p++;
    size_t n = strlen(p);
    while (n > 0 && (p[n - 1] == '\n' || p[n - 1] == '\r' || isspace((unsigned char)p[n - 1]))) {
        n--;
    }
    if (n == 0 || n >= out_cap) return 0;
    memcpy(out_path, p, n);
    out_path[n] = '\0';
    return 1;
}

static void cache_evict_all(void) {
    for (int i = 0; i < WALL_CACHE_CAP; i++) {
        if (g_cache[i].surf) {
            cairo_surface_destroy(g_cache[i].surf);
            g_cache[i].surf = NULL;
        }
        g_cache[i].path[0] = '\0';
        g_cache[i].stamp = 0;
    }
}

static void cache_evict_except_current(void) {
    int freed = 0;
    for (int i = 0; i < WALL_CACHE_CAP; i++) {
        if (g_cache[i].surf && strcmp(g_cache[i].path, g_curr_path) != 0) {
            cairo_surface_destroy(g_cache[i].surf);
            g_cache[i].surf = NULL;
            g_cache[i].path[0] = '\0';
            g_cache[i].stamp = 0;
            freed = 1;
        }
    }
    if (freed) shelld_trim_memory();
}

static gboolean on_evict_timer(gpointer data) {
    (void)data;
    g_evict_timer_id = 0;
    cache_evict_except_current();
    return G_SOURCE_REMOVE;
}

static cairo_surface_t *pixbuf_to_surface(GdkPixbuf *pb, int target_w, int target_h) {
    if (!pb || target_w < 16 || target_h < 16) return NULL;
    int pw = gdk_pixbuf_get_width(pb);
    int ph = gdk_pixbuf_get_height(pb);
    if (pw <= 0 || ph <= 0) return NULL;

    cairo_surface_t *surf = cairo_image_surface_create(CAIRO_FORMAT_RGB24, target_w, target_h);
    cairo_t *cr = cairo_create(surf);
    cairo_set_source_rgb(cr, 0.03, 0.03, 0.04);
    cairo_paint(cr);

    double scale = fmax((double)target_w / (double)pw, (double)target_h / (double)ph);
    double dw = pw * scale;
    double dh = ph * scale;
    double ox = (target_w - dw) * 0.5;
    double oy = (target_h - dh) * 0.5;
    cairo_translate(cr, ox, oy);
    cairo_scale(cr, scale, scale);
    gdk_cairo_set_source_pixbuf(cr, pb, 0.0, 0.0);
    cairo_pattern_set_filter(cairo_get_source(cr), CAIRO_FILTER_GOOD);
    cairo_paint(cr);
    cairo_destroy(cr);
    return surf;
}

static GdkPixbuf *load_pixbuf_capped(const char *path, int target_w, int target_h) {
    int iw = 0, ih = 0;
    GError *err = NULL;
    if (gdk_pixbuf_get_file_info(path, &iw, &ih) != NULL && iw > 0 && ih > 0) {
        if (iw > target_w || ih > target_h) {
            double scale = fmax((double)target_w / (double)iw, (double)target_h / (double)ih);
            int sw = (int)llround((double)iw * scale);
            int sh = (int)llround((double)ih * scale);
            if (sw < target_w) sw = target_w;
            if (sh < target_h) sh = target_h;
            GdkPixbuf *pb_scaled = gdk_pixbuf_new_from_file_at_scale(path, sw, sh, TRUE, &err);
            if (pb_scaled) return pb_scaled;
            if (err) { g_error_free(err); err = NULL; }
        }
    }
    GdkPixbuf *pb = gdk_pixbuf_new_from_file(path, &err);
    if (!pb && err) g_error_free(err);
    return pb;
}

static gboolean on_fade_tick(gpointer data);

static cairo_surface_t *lookup_cached_surface(const char *path, int target_w, int target_h, time_t *out_mtime) {
    struct stat st;
    if (stat(path, &st) != 0 || !S_ISREG(st.st_mode)) return NULL;
    if (out_mtime) *out_mtime = st.st_mtime;
    for (int i = 0; i < WALL_CACHE_CAP; i++) {
        if (g_cache[i].surf &&
            strcmp(g_cache[i].path, path) == 0 &&
            g_cache[i].mtime == st.st_mtime &&
            g_cache[i].width == target_w &&
            g_cache[i].height == target_h) {
            g_cache[i].stamp = g_stamp_seq++;
            return g_cache[i].surf;
        }
    }
    return NULL;
}

static void cache_insert_surface(const char *path, time_t mtime, int target_w, int target_h, cairo_surface_t *surf) {
    if (!path || !surf) return;
    int free_idx = -1;
    int lru_idx = 0;
    guint64 min_stamp = G_MAXUINT64;
    for (int i = 0; i < WALL_CACHE_CAP; i++) {
        if (g_cache[i].surf &&
            strcmp(g_cache[i].path, path) == 0 &&
            g_cache[i].mtime == mtime &&
            g_cache[i].width == target_w &&
            g_cache[i].height == target_h) {
            g_cache[i].stamp = g_stamp_seq++;
            return;
        }
        if (!g_cache[i].surf && free_idx < 0) free_idx = i;
        if (g_cache[i].stamp < min_stamp) {
            min_stamp = g_cache[i].stamp;
            lru_idx = i;
        }
    }
    int slot = (free_idx >= 0) ? free_idx : lru_idx;
    if (g_cache[slot].surf) cairo_surface_destroy(g_cache[slot].surf);
    snprintf(g_cache[slot].path, sizeof(g_cache[slot].path), "%s", path);
    g_cache[slot].mtime = mtime;
    g_cache[slot].width = target_w;
    g_cache[slot].height = target_h;
    g_cache[slot].surf = cairo_surface_reference(surf);
    g_cache[slot].stamp = g_stamp_seq++;
}

static void apply_ready_surface(const char *path, cairo_surface_t *next, int fx, double duration_ms) {
    if (!next || !path) return;
    if (g_prev_surf) {
        cairo_surface_destroy(g_prev_surf);
        g_prev_surf = NULL;
    }
    if (g_curr_surf) {
        g_prev_surf = cairo_surface_reference(g_curr_surf);
        cairo_surface_destroy(g_curr_surf);
        g_curr_surf = NULL;
    }
    g_curr_surf = cairo_surface_reference(next);
    snprintf(g_curr_path, sizeof(g_curr_path), "%s", path);

    if (fx < WALL_FX_NONE || fx > WALL_FX_WIPE) fx = WALL_FX_FADE;
    double dur = (duration_ms < 0.0) ? 0.0 : (duration_ms > 3000.0 ? 3000.0 : duration_ms);
    if (fx == WALL_FX_NONE || dur <= 0.0) {
        if (g_fade_timer_id) { g_source_remove(g_fade_timer_id); g_fade_timer_id = 0; }
        g_fade_start_us = 0;
        g_fx_type = WALL_FX_NONE;
        g_fx_duration_ms = 0.0;
        if (g_prev_surf) { cairo_surface_destroy(g_prev_surf); g_prev_surf = NULL; }
        if (g_win && !gtk_widget_get_visible(g_win)) gtk_widget_show_all(g_win);
        if (g_evict_timer_id) g_source_remove(g_evict_timer_id);
        g_evict_timer_id = g_timeout_add(WALL_EVICT_DELAY_MS, on_evict_timer, NULL);
        if (g_area) gtk_widget_queue_draw(g_area);
        return;
    }

    g_fx_type = fx;
    g_fx_duration_ms = dur;
    if (g_win && !gtk_widget_get_visible(g_win)) gtk_widget_show_all(g_win);
    if (g_prev_surf) {
        g_fade_start_us = g_get_monotonic_time();
        if (g_fade_timer_id == 0) {
            g_fade_timer_id = g_timeout_add(16, on_fade_tick, NULL);
        }
    } else {
        g_fade_start_us = 0;
        if (g_evict_timer_id) g_source_remove(g_evict_timer_id);
        g_evict_timer_id = g_timeout_add(WALL_EVICT_DELAY_MS, on_evict_timer, NULL);
    }
    if (g_area) gtk_widget_queue_draw(g_area);
}

static gboolean on_wall_decoded_idle(gpointer data) {
    WallDecodeJob *job = (WallDecodeJob *)data;
    if (!job) return G_SOURCE_REMOVE;
    gint cur_gen = g_atomic_int_get(&g_load_gen);
    if (job->surf) {
        if (job->gen == cur_gen && !g_solid_black) {
            cache_insert_surface(job->path, job->mtime, job->width, job->height, job->surf);
            apply_ready_surface(job->path, job->surf, job->fx, job->duration_ms);
        }
        cairo_surface_destroy(job->surf);
    }
    g_free(job);
    shelld_trim_memory();
    return G_SOURCE_REMOVE;
}

static gpointer wall_decode_thread(gpointer data) {
    WallDecodeJob *job = (WallDecodeJob *)data;
    if (!job) return NULL;
    gint cur_gen = g_atomic_int_get(&g_load_gen);
    if (job->gen != cur_gen) {
        g_free(job);
        return NULL;
    }
    GdkPixbuf *pb = load_pixbuf_capped(job->path, job->width, job->height);
    if (pb) {
        job->surf = pixbuf_to_surface(pb, job->width, job->height);
        g_object_unref(pb);
    }
    g_idle_add(on_wall_decoded_idle, job);
    return NULL;
}

static gboolean on_fade_tick(gpointer data) {
    (void)data;
    double elapsed_ms = (double)(g_get_monotonic_time() - g_fade_start_us) / 1000.0;
    if (g_fx_duration_ms <= 0.0 || elapsed_ms >= g_fx_duration_ms) {
        g_fade_timer_id = 0;
        g_fade_start_us = 0;
        if (g_prev_surf) {
            cairo_surface_destroy(g_prev_surf);
            g_prev_surf = NULL;
        }
        if (g_evict_timer_id) g_source_remove(g_evict_timer_id);
        g_evict_timer_id = g_timeout_add(WALL_EVICT_DELAY_MS, on_evict_timer, NULL);
        if (g_area) gtk_widget_queue_draw(g_area);
        shelld_trim_memory();
        return G_SOURCE_REMOVE;
    }
    if (g_area) gtk_widget_queue_draw(g_area);
    return G_SOURCE_CONTINUE;
}

int shelld_wall_set_path_fx(const char *path, int fx, double duration_ms) {
    if (!path || !*path) return 0;
    g_solid_black = 0;
    if (g_win && !gtk_widget_get_visible(g_win)) gtk_widget_show_all(g_win);
    if (g_curr_surf && strcmp(g_curr_path, path) == 0) return 1;

    int tw = g_mon_w;
    int th = g_mon_h;
    if (g_area) {
        int aw = gtk_widget_get_allocated_width(g_area);
        int ah = gtk_widget_get_allocated_height(g_area);
        if (aw >= 640 && ah >= 480) { tw = aw; th = ah; g_mon_w = aw; g_mon_h = ah; }
    }

    time_t mt = 0;
    cairo_surface_t *cached = lookup_cached_surface(path, tw, th, &mt);
    if (cached) {
        g_atomic_int_inc(&g_load_gen);
        apply_ready_surface(path, cached, fx, duration_ms);
        return 1;
    }
    if (access(path, R_OK) != 0) return 0;

    gint gen = g_atomic_int_add(&g_load_gen, 1) + 1;
    WallDecodeJob *job = g_new0(WallDecodeJob, 1);
    job->gen = gen;
    snprintf(job->path, sizeof(job->path), "%s", path);
    job->mtime = mt;
    job->width = tw;
    job->height = th;
    job->fx = fx;
    job->duration_ms = duration_ms;
    GThread *th_dec = g_thread_new("pk-wall-dec", wall_decode_thread, job);
    if (th_dec) {
        g_thread_unref(th_dec);
        return 1;
    }
    GdkPixbuf *pb = load_pixbuf_capped(path, tw, th);
    if (!pb) { g_free(job); return 0; }
    cairo_surface_t *surf = pixbuf_to_surface(pb, tw, th);
    g_object_unref(pb);
    g_free(job);
    if (!surf) return 0;
    cache_insert_surface(path, mt, tw, th, surf);
    apply_ready_surface(path, surf, fx, duration_ms);
    cairo_surface_destroy(surf);
    shelld_trim_memory();
    return 1;
}

int shelld_wall_set_path(const char *path) {
    return shelld_wall_set_path_fx(path, WALL_FX_FADE, WALL_FADE_MS);
}

void shelld_wall_hide(void) {
    g_atomic_int_inc(&g_load_gen);
    if (g_fade_timer_id) { g_source_remove(g_fade_timer_id); g_fade_timer_id = 0; }
    if (g_evict_timer_id) { g_source_remove(g_evict_timer_id); g_evict_timer_id = 0; }
    g_fade_start_us = 0;
    if (g_prev_surf) { cairo_surface_destroy(g_prev_surf); g_prev_surf = NULL; }
    if (g_curr_surf) { cairo_surface_destroy(g_curr_surf); g_curr_surf = NULL; }
    g_curr_path[0] = '\0';
    cache_evict_all();
    if (g_win) gtk_widget_hide(g_win);
    shelld_trim_memory();
}

static int pick_library_wallpaper(const char *json, int ws_id, char *out, size_t out_cap) {
    int per_ws = 0;
    if (!shelld_json_get_bool(json, "per_workspace", &per_ws) || !per_ws) return 0;
    char active_lib[128];
    if (!shelld_json_get_string(json, "active_library", active_lib, sizeof(active_lib)) || !active_lib[0]) return 0;

    const char *libs = strstr(json, "\"libraries\"");
    if (!libs) return 0;
    char keypat[160];
    snprintf(keypat, sizeof(keypat), "\"%s\"", active_lib);
    const char *lp = strstr(libs, keypat);
    if (!lp) return 0;
    const char *arr = strchr(lp + strlen(keypat), '[');
    if (!arr) return 0;
    const char *end = strchr(arr, ']');
    if (!end) return 0;

    /* Compter et collecter jusqu'à 32 chemins dans la bibliothèque active */
    char items[32][512];
    int count = 0;
    const char *p = arr + 1;
    while (p < end && count < 32) {
        while (p < end && *p != '"') p++;
        if (p >= end) break;
        p++;
        size_t j = 0;
        while (p < end && *p != '"') {
            char ch = *p++;
            if (ch == '\\' && p < end) ch = *p++;
            if (j + 1 < sizeof(items[0])) items[count][j++] = ch;
        }
        items[count][j] = '\0';
        if (p < end) p++;
        if (items[count][0]) {
            char expanded[512];
            shelld_expand_home(items[count], expanded, sizeof(expanded));
            snprintf(items[count], sizeof(items[0]), "%s", expanded);
            count++;
        }
    }
    if (count <= 0) return 0;
    int idx = ((ws_id > 0 ? ws_id : 1) - 1) % count;
    snprintf(out, out_cap, "%s", items[idx]);
    return access(out, R_OK) == 0;
}

int shelld_wall_apply_workspace(int ws_id) {
    if (ws_id <= 0 || ws_id == g_last_ws_id) return 0;
    const char *home = getenv("HOME");
    if (!home || !*home) return 0;
    char cfg_p[512];
    snprintf(cfg_p, sizeof(cfg_p), "%s/.config/project_k/wallpaper.json", home);
    char buf[8192];
    if (shelld_read_file_text(cfg_p, buf, sizeof(buf)) <= 0) return 0;

    char target[512];
    if (!pick_library_wallpaper(buf, ws_id, target, sizeof(target))) return 0;
    g_last_ws_id = ws_id;

    char num_s[16];
    snprintf(num_s, sizeof(num_s), "%d", ws_id);
    char dp[512];
    snprintf(dp, sizeof(dp), "%s/.cache/project_k/desired_ws_wall", home);
    (void)shelld_write_file_atomic(dp, num_s, strlen(num_s), 0644);
    char lp[512];
    snprintf(lp, sizeof(lp), "%s/.cache/project_k/last_ws_wall", home);
    (void)shelld_write_file_atomic(lp, target, strlen(target), 0644);

    return shelld_wall_set_path(target);
}

static void load_initial_wallpaper(void) {
    const char *home = getenv("HOME");
    if (!home || !*home) return;
    char cfg_p[512];
    snprintf(cfg_p, sizeof(cfg_p), "%s/.config/project_k/wallpaper.json", home);
    char buf[8192];
    char mode[64] = "wireframe";
    char path[512] = {0};

    if (shelld_read_file_text(cfg_p, buf, sizeof(buf)) > 0) {
        char target[512];
        if (pick_library_wallpaper(buf, 1, target, sizeof(target))) {
            g_last_ws_id = 1;
            (void)shelld_wall_set_path(target);
            return;
        }
        (void)shelld_json_get_string(buf, "mode", mode, sizeof(mode));
        (void)shelld_json_get_string(buf, "path", path, sizeof(path));
    }

    if (strcmp(mode, "black") == 0) {
        g_solid_black = 1;
        if (g_area) gtk_widget_queue_draw(g_area);
        return;
    }

    if (strncmp(mode, "animated", 8) == 0 || strcmp(mode, "video") == 0) {
        shelld_wall_hide();
        char root[512], wall_py[600];
        shelld_resolve_project_root(root, sizeof(root));
        snprintf(wall_py, sizeof(wall_py), "%s/overlay-os/wallpaper/pk-wall.py", root);
        if (access(wall_py, R_OK) == 0) {
            char *argv[] = {"python3", wall_py, "--apply", NULL};
            shelld_spawn_detached(argv);
        }
        return;
    }

    if (strcmp(mode, "image") == 0 && path[0]) {
        char expanded[512];
        shelld_expand_home(path, expanded, sizeof(expanded));
        if (access(expanded, R_OK) == 0) {
            (void)shelld_wall_set_path(expanded);
            return;
        }
    }

    char fallback_png[512];
    snprintf(fallback_png, sizeof(fallback_png), "%s/.cache/project_k/wallpaper.png", home);
    if (access(fallback_png, R_OK) == 0) {
        (void)shelld_wall_set_path(fallback_png);
    } else {
        g_solid_black = 1;
        char root[512], wall_py[600];
        shelld_resolve_project_root(root, sizeof(root));
        snprintf(wall_py, sizeof(wall_py), "%s/overlay-os/wallpaper/pk-wall.py", root);
        if (access(wall_py, R_OK) == 0) {
            char *argv[] = {"python3", wall_py, "--apply", NULL};
            shelld_spawn_detached(argv);
        }
    }
}

static void paint_surface_fit(cairo_t *cr, cairo_surface_t *surf, int w, int h, double alpha) {
    if (!cr || !surf || w <= 0 || h <= 0) return;
    int sw = cairo_image_surface_get_width(surf);
    int sh = cairo_image_surface_get_height(surf);
    cairo_save(cr);
    if (sw > 0 && sh > 0 && (sw != w || sh != h)) {
        double sc = fmax((double)w / (double)sw, (double)h / (double)sh);
        double dw = sw * sc;
        double dh = sh * sc;
        cairo_translate(cr, ((double)w - dw) * 0.5, ((double)h - dh) * 0.5);
        cairo_scale(cr, sc, sc);
    }
    cairo_set_source_surface(cr, surf, 0.0, 0.0);
    if (sw != w || sh != h) {
        cairo_pattern_set_filter(cairo_get_source(cr), CAIRO_FILTER_GOOD);
    }
    if (alpha >= 0.999) cairo_paint(cr);
    else cairo_paint_with_alpha(cr, alpha);
    cairo_restore(cr);
}

static void on_area_size_allocate(GtkWidget *w, GtkAllocation *alloc, gpointer data) {
    (void)w; (void)data;
    if (!alloc || alloc->width < 640 || alloc->height < 480) return;
    int size_changed = (alloc->width != g_mon_w || alloc->height != g_mon_h);
    g_mon_w = alloc->width;
    g_mon_h = alloc->height;
    if (g_curr_surf && g_curr_path[0]) {
        int sw = cairo_image_surface_get_width(g_curr_surf);
        int sh = cairo_image_surface_get_height(g_curr_surf);
        if (size_changed || sw != g_mon_w || sh != g_mon_h) {
            char cur_copy[512];
            snprintf(cur_copy, sizeof(cur_copy), "%s", g_curr_path);
            g_curr_path[0] = '\0';
            (void)shelld_wall_set_path_fx(cur_copy, WALL_FX_NONE, 0.0);
        }
    }
}

static gboolean on_draw(GtkWidget *widget, cairo_t *cr, gpointer data) {
    (void)data;
    int w = gtk_widget_get_allocated_width(widget);
    int h = gtk_widget_get_allocated_height(widget);
    if (w <= 0 || h <= 0) return FALSE;

    if (g_solid_black || !g_curr_surf) {
        cairo_set_operator(cr, CAIRO_OPERATOR_SOURCE);
        cairo_set_source_rgb(cr, 0.0, 0.0, 0.0);
        cairo_paint(cr);
        return FALSE;
    }

    if (g_prev_surf && g_fade_start_us > 0 && g_fx_duration_ms > 0.0 && g_fx_type != WALL_FX_NONE) {
        double elapsed_ms = (double)(g_get_monotonic_time() - g_fade_start_us) / 1000.0;
        double t = fmax(0.0, fmin(1.0, elapsed_ms / g_fx_duration_ms));
        double e = 1.0 - pow(1.0 - t, 3.0);
        double dw = (double)w;
        double dh = (double)h;

        cairo_set_operator(cr, CAIRO_OPERATOR_SOURCE);
        paint_surface_fit(cr, g_prev_surf, w, h, 1.0);
        cairo_set_operator(cr, CAIRO_OPERATOR_OVER);

        if (g_fx_type == WALL_FX_OUTER) {
            double max_r = hypot(dw * 0.5, dh * 0.5);
            double r = e * max_r;
            cairo_save(cr);
            cairo_arc(cr, dw * 0.5, dh * 0.5, r, 0.0, 2.0 * M_PI);
            cairo_clip(cr);
            paint_surface_fit(cr, g_curr_surf, w, h, 1.0);
            cairo_restore(cr);
            if (t > 0.0 && t < 1.0) {
                cairo_set_source_rgba(cr, 1.0, 1.0, 1.0, 0.35 * (1.0 - e));
                cairo_set_line_width(cr, 1.0);
                cairo_arc(cr, dw * 0.5, dh * 0.5, r, 0.0, 2.0 * M_PI);
                cairo_stroke(cr);
            }
        } else if (g_fx_type == WALL_FX_GROW) {
            double sc = 1.06 - 0.06 * e;
            double cx = dw * 0.5;
            double cy = dh * 0.5;
            cairo_save(cr);
            cairo_translate(cr, cx, cy);
            cairo_scale(cr, sc, sc);
            cairo_translate(cr, -cx, -cy);
            paint_surface_fit(cr, g_curr_surf, w, h, e);
            cairo_restore(cr);
        } else if (g_fx_type == WALL_FX_WIPE) {
            double slant = dh * 0.22;
            double edge_x = e * (dw + slant);
            cairo_save(cr);
            cairo_move_to(cr, -slant, 0.0);
            cairo_line_to(cr, edge_x, 0.0);
            cairo_line_to(cr, edge_x - slant, dh);
            cairo_line_to(cr, -slant, dh);
            cairo_close_path(cr);
            cairo_clip(cr);
            paint_surface_fit(cr, g_curr_surf, w, h, 1.0);
            cairo_restore(cr);
            if (t > 0.0 && t < 1.0) {
                cairo_set_source_rgba(cr, 1.0, 1.0, 1.0, 0.35 * (1.0 - e));
                cairo_set_line_width(cr, 1.0);
                cairo_move_to(cr, edge_x, 0.0);
                cairo_line_to(cr, edge_x - slant, dh);
                cairo_stroke(cr);
            }
        } else {
            paint_surface_fit(cr, g_curr_surf, w, h, e);
        }
    } else {
        cairo_set_operator(cr, CAIRO_OPERATOR_SOURCE);
        paint_surface_fit(cr, g_curr_surf, w, h, 1.0);
    }
    return FALSE;
}

static gboolean on_sock_accept(GIOChannel *src, GIOCondition cond, gpointer data) {
    (void)src; (void)data;
    if (cond & (G_IO_HUP | G_IO_ERR)) return G_SOURCE_REMOVE;
    for (;;) {
        int cfd = accept(g_sock_fd, NULL, NULL);
        if (cfd < 0) break;
        struct timeval tv = {0, 80000};
        setsockopt(cfd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
        char buf[640];
        ssize_t n = read(cfd, buf, sizeof(buf) - 1);
        if (n > 0) {
            buf[n] = '\0';
            if (strncmp(buf, "PING", 4) == 0) {
                (void)!write(cfd, "PONG\n", 5);
            } else if (strncmp(buf, "HIDE", 4) == 0) {
                shelld_wall_hide();
                (void)!write(cfd, "OK\n", 3);
            } else if (strncmp(buf, "SET_FX", 6) == 0 && (buf[6] == ' ' || buf[6] == '\t')) {
                char path_buf[512];
                int fx = WALL_FX_FADE;
                double ms = WALL_FADE_MS;
                if (parse_set_fx_cmd(buf, &fx, &ms, path_buf, sizeof(path_buf)) &&
                    shelld_wall_set_path_fx(path_buf, fx, ms)) {
                    (void)!write(cfd, "OK\n", 3);
                } else {
                    (void)!write(cfd, "ERR\n", 4);
                }
            } else {
                char path_buf[512];
                if (parse_set_cmd(buf, path_buf, sizeof(path_buf)) && shelld_wall_set_path(path_buf)) {
                    (void)!write(cfd, "OK\n", 3);
                } else {
                    (void)!write(cfd, "ERR\n", 4);
                }
            }
        }
        close(cfd);
    }
    return G_SOURCE_CONTINUE;
}

int shelld_wall_init(void) {
    shelld_get_monitor_size(&g_mon_w, &g_mon_h);

    g_win = gtk_window_new(GTK_WINDOW_TOPLEVEL);
    gtk_window_set_title(GTK_WINDOW(g_win), "PROJECT_K // WALLPAPER");
    gtk_window_set_decorated(GTK_WINDOW(g_win), FALSE);
    gtk_window_set_accept_focus(GTK_WINDOW(g_win), FALSE);

    gtk_layer_init_for_window(GTK_WINDOW(g_win));
    gtk_layer_set_layer(GTK_WINDOW(g_win), GTK_LAYER_SHELL_LAYER_BACKGROUND);
    gtk_layer_set_namespace(GTK_WINDOW(g_win), "pk-wallpaper");
    gtk_layer_set_anchor(GTK_WINDOW(g_win), GTK_LAYER_SHELL_EDGE_TOP, TRUE);
    gtk_layer_set_anchor(GTK_WINDOW(g_win), GTK_LAYER_SHELL_EDGE_BOTTOM, TRUE);
    gtk_layer_set_anchor(GTK_WINDOW(g_win), GTK_LAYER_SHELL_EDGE_LEFT, TRUE);
    gtk_layer_set_anchor(GTK_WINDOW(g_win), GTK_LAYER_SHELL_EDGE_RIGHT, TRUE);
    gtk_layer_set_exclusive_zone(GTK_WINDOW(g_win), -1);
    gtk_layer_set_keyboard_mode(GTK_WINDOW(g_win), GTK_LAYER_SHELL_KEYBOARD_MODE_NONE);

    g_area = gtk_drawing_area_new();
    gtk_container_add(GTK_CONTAINER(g_win), g_area);
    g_signal_connect(g_area, "draw", G_CALLBACK(on_draw), NULL);
    g_signal_connect(g_area, "size-allocate", G_CALLBACK(on_area_size_allocate), NULL);

    g_sock_fd = shelld_setup_unix_server("PROJECT_K_WALL_SOCK_PATH", "wall.sock", g_sock_path, sizeof(g_sock_path));
    if (g_sock_fd >= 0) {
        GIOChannel *ch = g_io_channel_unix_new(g_sock_fd);
        g_sock_watch = g_io_add_watch(ch, G_IO_IN | G_IO_HUP | G_IO_ERR, on_sock_accept, NULL);
        g_io_channel_unref(ch);
    }

    gtk_widget_show_all(g_win);
    load_initial_wallpaper();
    return 0;
}

void shelld_wall_cleanup(void) {
    if (g_fade_timer_id) { g_source_remove(g_fade_timer_id); g_fade_timer_id = 0; }
    if (g_evict_timer_id) { g_source_remove(g_evict_timer_id); g_evict_timer_id = 0; }
    if (g_sock_watch) { g_source_remove(g_sock_watch); g_sock_watch = 0; }
    if (g_sock_fd >= 0) { close(g_sock_fd); g_sock_fd = -1; }
    if (g_sock_path[0]) { unlink(g_sock_path); g_sock_path[0] = '\0'; }
    if (g_prev_surf) { cairo_surface_destroy(g_prev_surf); g_prev_surf = NULL; }
    if (g_curr_surf) { cairo_surface_destroy(g_curr_surf); g_curr_surf = NULL; }
    cache_evict_all();
    if (g_win) { gtk_widget_destroy(g_win); g_win = NULL; g_area = NULL; }
}

int shelld_wall_self_test(void) {
    char out[512];
    int fx = -1;
    double ms = -1.0;
    if (!parse_set_cmd("SET /tmp/demo.png\n", out, sizeof(out))) return 1;
    if (strcmp(out, "/tmp/demo.png") != 0) return 2;
    if (parse_set_cmd("HIDE\n", out, sizeof(out))) return 3;
    if (WALL_CACHE_CAP != 2) return 4;
    if (!parse_set_fx_cmd("SET_FX outer 450 /tmp/with space/wall.png\n", &fx, &ms, out, sizeof(out))) return 5;
    if (fx != WALL_FX_OUTER) return 6;
    if (fabs(ms - 450.0) > 0.01) return 7;
    if (strcmp(out, "/tmp/with space/wall.png") != 0) return 8;
    if (parse_set_fx_cmd("SET_FX wipe 200   \n", &fx, &ms, out, sizeof(out))) return 9;
    return 0;
}
