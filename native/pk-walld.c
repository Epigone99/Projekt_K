/*
 * Project_K — Démon Fond d'Écran Persistant 0-Flicker (`native/pk-walld.c`)
 * - Une seule surface Wayland `Layer.BACKGROUND` persistante (`namespace = "pk-wallpaper"`).
 * - Écoute `$XDG_RUNTIME_DIR/project_k/wall.sock` (chmod 0600) : `SET <chemin>\n` | `PING\n`.
 * - Cache LRU de 8 surfaces Cairo pré-décodées en RAM (`chemin` + `mtime`).
 * - Fondu enchaîné doux 130 ms (ease-out cubique) puis arrêt du timer -> 0.0 % CPU au repos.
 */
#include <gtk/gtk.h>
#include <gdk-pixbuf/gdk-pixbuf.h>
#include <gtk-layer-shell.h>
#include <cairo.h>
#include <ctype.h>
#include <errno.h>
#include <fcntl.h>
#include <malloc.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <sys/un.h>
#include <unistd.h>

#define CACHE_CAP 2
#define FADE_MS 130.0

typedef struct {
    char path[512];
    time_t mtime;
    int width;
    int height;
    cairo_surface_t *surf;
    guint64 stamp;
} WallCacheEntry;

static WallCacheEntry g_cache[CACHE_CAP];
static guint64 g_stamp_seq = 1;

static GtkWidget *g_win = NULL;
static GtkWidget *g_area = NULL;
static cairo_surface_t *g_prev_surf = NULL;
static cairo_surface_t *g_curr_surf = NULL;
static char g_curr_path[512] = {0};
static gint64 g_fade_start_us = 0;
static guint g_fade_timer_id = 0;
static int g_mon_w = 1440;
static int g_mon_h = 900;

static int g_sock_fd = -1;
static char g_sock_path[108] = {0};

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
    for (int i = 0; i < CACHE_CAP; i++) {
        if (g_cache[i].surf) {
            cairo_surface_destroy(g_cache[i].surf);
            g_cache[i].surf = NULL;
        }
        g_cache[i].path[0] = '\0';
        g_cache[i].stamp = 0;
    }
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

static cairo_surface_t *load_cached_surface(const char *path, int target_w, int target_h) {
    struct stat st;
    if (stat(path, &st) != 0 || !S_ISREG(st.st_mode)) return NULL;

    int free_idx = -1;
    int lru_idx = 0;
    guint64 min_stamp = G_MAXUINT64;

    for (int i = 0; i < CACHE_CAP; i++) {
        if (g_cache[i].surf &&
            strcmp(g_cache[i].path, path) == 0 &&
            g_cache[i].mtime == st.st_mtime &&
            g_cache[i].width == target_w &&
            g_cache[i].height == target_h) {
            g_cache[i].stamp = g_stamp_seq++;
            return g_cache[i].surf;
        }
        if (!g_cache[i].surf && free_idx < 0) free_idx = i;
        if (g_cache[i].stamp < min_stamp) {
            min_stamp = g_cache[i].stamp;
            lru_idx = i;
        }
    }

    int iw = 0, ih = 0;
    GError *err = NULL;
    GdkPixbuf *pb = NULL;
    if (gdk_pixbuf_get_file_info(path, &iw, &ih) != NULL && iw > 0 && ih > 0 && (iw > target_w || ih > target_h)) {
        double scale = fmax((double)target_w / (double)iw, (double)target_h / (double)ih);
        int sw = (int)llround((double)iw * scale);
        int sh = (int)llround((double)ih * scale);
        if (sw < target_w) sw = target_w;
        if (sh < target_h) sh = target_h;
        pb = gdk_pixbuf_new_from_file_at_scale(path, sw, sh, TRUE, &err);
        if (!pb && err) { g_error_free(err); err = NULL; }
    }
    if (!pb) {
        pb = gdk_pixbuf_new_from_file(path, &err);
    }
    if (!pb) {
        if (err) g_error_free(err);
        return NULL;
    }
    cairo_surface_t *surf = pixbuf_to_surface(pb, target_w, target_h);
    g_object_unref(pb);
    (void)malloc_trim(0);
    if (!surf) return NULL;

    int slot = (free_idx >= 0) ? free_idx : lru_idx;
    if (g_cache[slot].surf) cairo_surface_destroy(g_cache[slot].surf);
    snprintf(g_cache[slot].path, sizeof(g_cache[slot].path), "%s", path);
    g_cache[slot].mtime = st.st_mtime;
    g_cache[slot].width = target_w;
    g_cache[slot].height = target_h;
    g_cache[slot].surf = surf;
    g_cache[slot].stamp = g_stamp_seq++;
    return surf;
}

static gboolean on_fade_tick(gpointer data) {
    (void)data;
    double elapsed_ms = (double)(g_get_monotonic_time() - g_fade_start_us) / 1000.0;
    if (elapsed_ms >= FADE_MS) {
        g_fade_timer_id = 0;
        g_fade_start_us = 0;
        if (g_prev_surf) {
            cairo_surface_destroy(g_prev_surf);
            g_prev_surf = NULL;
        }
        if (g_area) gtk_widget_queue_draw(g_area);
        (void)malloc_trim(0);
        return G_SOURCE_REMOVE;
    }
    if (g_area) gtk_widget_queue_draw(g_area);
    return G_SOURCE_CONTINUE;
}

static void apply_wallpaper_path(const char *path) {
    if (!path || !*path) return;
    if (g_curr_surf && strcmp(g_curr_path, path) == 0) return;

    int tw = g_mon_w;
    int th = g_mon_h;
    if (g_area) {
        int aw = gtk_widget_get_allocated_width(g_area);
        int ah = gtk_widget_get_allocated_height(g_area);
        if (aw >= 64 && ah >= 64) {
            tw = aw;
            th = ah;
        }
    }

    cairo_surface_t *next = load_cached_surface(path, tw, th);
    if (!next) return;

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

    if (g_prev_surf) {
        g_fade_start_us = g_get_monotonic_time();
        if (g_fade_timer_id == 0) {
            g_fade_timer_id = g_timeout_add(16, on_fade_tick, NULL);
        }
    } else {
        g_fade_start_us = 0;
    }
    if (g_area) gtk_widget_queue_draw(g_area);
}

static gboolean on_draw(GtkWidget *widget, cairo_t *cr, gpointer data) {
    (void)data;
    int w = gtk_widget_get_allocated_width(widget);
    int h = gtk_widget_get_allocated_height(widget);
    if (w <= 0 || h <= 0) return FALSE;

    if (!g_curr_surf) {
        cairo_set_source_rgb(cr, 0.03, 0.03, 0.04);
        cairo_paint(cr);
        return FALSE;
    }

    double alpha = 1.0;
    if (g_prev_surf && g_fade_start_us > 0) {
        double elapsed_ms = (double)(g_get_monotonic_time() - g_fade_start_us) / 1000.0;
        double t = fmax(0.0, fmin(1.0, elapsed_ms / FADE_MS));
        alpha = 1.0 - pow(1.0 - t, 3.0);
        cairo_set_operator(cr, CAIRO_OPERATOR_SOURCE);
        cairo_set_source_surface(cr, g_prev_surf, 0.0, 0.0);
        cairo_paint(cr);
        cairo_set_operator(cr, CAIRO_OPERATOR_OVER);
        cairo_set_source_surface(cr, g_curr_surf, 0.0, 0.0);
        cairo_paint_with_alpha(cr, alpha);
    } else {
        cairo_set_operator(cr, CAIRO_OPERATOR_SOURCE);
        cairo_set_source_surface(cr, g_curr_surf, 0.0, 0.0);
        cairo_paint(cr);
    }
    return FALSE;
}

static gboolean on_sock_accept(GIOChannel *src, GIOCondition cond, gpointer data) {
    (void)src;
    (void)data;
    if (cond & (G_IO_HUP | G_IO_ERR)) return G_SOURCE_REMOVE;
    for (;;) {
        int cfd = accept(g_sock_fd, NULL, NULL);
        if (cfd < 0) break;
        struct timeval tv;
        tv.tv_sec = 0;
        tv.tv_usec = 80000;
        setsockopt(cfd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
        char buf[640];
        ssize_t n = read(cfd, buf, sizeof(buf) - 1);
        if (n > 0) {
            buf[n] = '\0';
            if (strncmp(buf, "PING", 4) == 0) {
                (void)!write(cfd, "PONG\n", 5);
            } else if (strncmp(buf, "HIDE", 4) == 0) {
                if (g_fade_timer_id) { g_source_remove(g_fade_timer_id); g_fade_timer_id = 0; }
                if (g_prev_surf) { cairo_surface_destroy(g_prev_surf); g_prev_surf = NULL; }
                if (g_curr_surf) { cairo_surface_destroy(g_curr_surf); g_curr_surf = NULL; }
                g_curr_path[0] = '\0';
                cache_evict_all();
                if (g_win) gtk_widget_hide(g_win);
                (void)malloc_trim(0);
                (void)!write(cfd, "OK\n", 3);
            } else {
                char path_buf[512];
                if (parse_set_cmd(buf, path_buf, sizeof(path_buf))) {
                    apply_wallpaper_path(path_buf);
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

static int setup_socket(void) {
    const char *env_p = getenv("PROJECT_K_WALL_SOCK_PATH");
    char dir[96] = {0};
    if (env_p && *env_p) {
        if ((size_t)snprintf(g_sock_path, sizeof(g_sock_path), "%s", env_p) >= sizeof(g_sock_path)) return -1;
        const char *slash = strrchr(g_sock_path, '/');
        if (slash && slash > g_sock_path) {
            size_t dl = (size_t)(slash - g_sock_path);
            if (dl < sizeof(dir)) {
                memcpy(dir, g_sock_path, dl);
                dir[dl] = '\0';
                mkdir(dir, 0700);
            }
        }
    } else {
        const char *xdg = getenv("XDG_RUNTIME_DIR");
        if (xdg && *xdg) {
            snprintf(dir, sizeof(dir), "%s/project_k", xdg);
        } else {
            snprintf(dir, sizeof(dir), "/tmp/project_k_%u", (unsigned int)getuid());
        }
        mkdir(dir, 0700);
        if ((size_t)snprintf(g_sock_path, sizeof(g_sock_path), "%s/wall.sock", dir) >= sizeof(g_sock_path)) return -1;
    }

    unlink(g_sock_path);
    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) return -1;

    struct sockaddr_un addr;
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    size_t sl = strlen(g_sock_path);
    if (sl >= sizeof(addr.sun_path)) {
        close(fd);
        return -1;
    }
    memcpy(addr.sun_path, g_sock_path, sl + 1);
    if (bind(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
        close(fd);
        return -1;
    }
    chmod(g_sock_path, 0600);
    if (listen(fd, 8) != 0) {
        close(fd);
        unlink(g_sock_path);
        return -1;
    }
    fcntl(fd, F_SETFL, O_NONBLOCK);
    return fd;
}

static int run_self_test(void) {
    char out[512];
    if (!parse_set_cmd("SET /tmp/demo.png\n", out, sizeof(out))) return 1;
    if (strcmp(out, "/tmp/demo.png") != 0) return 2;
    if (parse_set_cmd("PING\n", out, sizeof(out))) return 3;
    if (parse_set_cmd("SET   \n", out, sizeof(out))) return 4;
    printf("PK-WALLD SELF-TEST OK\n");
    return 0;
}

static void on_destroy(GtkWidget *w, gpointer data) {
    (void)w;
    (void)data;
    if (g_fade_timer_id) {
        g_source_remove(g_fade_timer_id);
        g_fade_timer_id = 0;
    }
    if (g_prev_surf) cairo_surface_destroy(g_prev_surf);
    if (g_curr_surf) cairo_surface_destroy(g_curr_surf);
    cache_evict_all();
    if (g_sock_fd >= 0) close(g_sock_fd);
    if (g_sock_path[0]) unlink(g_sock_path);
    gtk_main_quit();
}

int main(int argc, char **argv) {
    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--self-test") == 0 || strcmp(argv[i], "--check") == 0) {
            return run_self_test();
        }
    }

    gtk_init(&argc, &argv);
    GdkDisplay *disp = gdk_display_get_default();
    if (disp) {
        GdkMonitor *mon = gdk_display_get_primary_monitor(disp);
        if (!mon) mon = gdk_display_get_monitor(disp, 0);
        if (mon) {
            GdkRectangle g;
            gdk_monitor_get_geometry(mon, &g);
            if (g.width >= 320 && g.height >= 240) {
                g_mon_w = g.width;
                g_mon_h = g.height;
            }
        }
    }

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
    g_signal_connect(g_win, "destroy", G_CALLBACK(on_destroy), NULL);

    g_sock_fd = setup_socket();
    if (g_sock_fd >= 0) {
        GIOChannel *ch = g_io_channel_unix_new(g_sock_fd);
        g_io_add_watch(ch, G_IO_IN | G_IO_HUP | G_IO_ERR, on_sock_accept, NULL);
        g_io_channel_unref(ch);
    }

    if (argc >= 2 && argv[1][0] != '-') {
        apply_wallpaper_path(argv[1]);
    }

    gtk_widget_show_all(g_win);
    gtk_main();
    return 0;
}
