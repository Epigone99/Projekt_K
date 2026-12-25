/*
 * Project_K — Module Avatar Jarvis/Capri de `pk-shelld` (`native/shelld_avatar.c`).
 * - Fenêtre flottante 68×68 RGBA transparente (`PROJECT_K // AVATAR`).
 * - Socket `$XDG_RUNTIME_DIR/project_k/avatar.sock` (0600) : `hide` | `show` | `ping`.
 * - Restauration explicite de `cairo_region_t` lors du `show` (avatar toujours cliquable).
 */
#include "shelld.h"

#include <ctype.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <sys/un.h>
#include <unistd.h>

#define AVATAR_SIZE 68

static GtkWidget *g_win = NULL;
static GtkWidget *g_canvas = NULL;
static gboolean g_hovered = FALSE;
static gboolean g_masked = FALSE;
static gboolean g_boot_positioned = FALSE;
static gboolean g_drag_started = FALSE;
static gboolean g_has_press = FALSE;
static double g_press_x = 0.0, g_press_y = 0.0;
static guint g_save_timer_id = 0;
static guint g_boot_retry_id = 0;
static int g_boot_retries = 0;

static int g_ipc_fd = -1;
static guint g_ipc_watch = 0;
static char g_ipc_sock_path[108] = {0};

static void avatar_pos_path(char *out, size_t cap) {
    const char *env_p = getenv("PROJECT_K_AVATAR_POS_PATH");
    if (env_p && *env_p) {
        shelld_expand_home(env_p, out, cap);
        return;
    }
    const char *home = getenv("HOME");
    snprintf(out, cap, "%s/.config/project_k/avatar_pos.json", (home && *home) ? home : ".");
}

static void save_avatar_xy_preserving_state(int x, int y, int has_xy, int right, int bottom) {
    char p[512];
    avatar_pos_path(p, sizeof(p));
    char old_buf[2048] = {0};
    int have_old = (shelld_read_file_text(p, old_buf, sizeof(old_buf)) > 0);

    int cur_r = right, cur_b = bottom;
    int has_ag_x = 0, ag_x = 0, has_ag_y = 0, ag_y = 0;
    double fav_x = 0, fav_y = 0;
    int has_fav = 0;

    if (have_old) {
        if (!has_xy) {
            (void)shelld_json_get_int(old_buf, "right", &cur_r);
            (void)shelld_json_get_int(old_buf, "bottom", &cur_b);
        } else {
            int tmp = 0;
            if (shelld_json_get_int(old_buf, "right", &tmp)) cur_r = tmp;
            if (shelld_json_get_int(old_buf, "bottom", &tmp)) cur_b = tmp;
        }
        has_ag_x = shelld_json_get_int(old_buf, "agent_x", &ag_x);
        has_ag_y = shelld_json_get_int(old_buf, "agent_y", &ag_y);
        has_fav = shelld_json_get_int_pair(old_buf, "agent_for_avatar", &fav_x, &fav_y);
    }

    char out[1024];
    int pos = 0;
    pos += snprintf(out + pos, sizeof(out) - (size_t)pos, "{\n  \"right\": %d,\n  \"bottom\": %d", cur_r, cur_b);
    if (has_xy) {
        pos += snprintf(out + pos, sizeof(out) - (size_t)pos, ",\n  \"x\": %d,\n  \"y\": %d", x, y);
    }
    if (has_ag_x && has_ag_y) {
        pos += snprintf(out + pos, sizeof(out) - (size_t)pos, ",\n  \"agent_x\": %d,\n  \"agent_y\": %d", ag_x, ag_y);
    }
    if (has_fav) {
        pos += snprintf(out + pos, sizeof(out) - (size_t)pos, ",\n  \"agent_for_avatar\": [%d, %d]", (int)fav_x, (int)fav_y);
    }
    pos += snprintf(out + pos, sizeof(out) - (size_t)pos, "\n}\n");
    (void)shelld_write_file_atomic(p, out, (size_t)pos, 0644);
}

static const char *next_top_object_end(const char *start) {
    int depth = 0, in_str = 0, esc = 0;
    for (const char *q = start; *q; q++) {
        if (in_str) {
            if (esc) esc = 0;
            else if (*q == '\\') esc = 1;
            else if (*q == '"') in_str = 0;
        } else {
            if (*q == '"') in_str = 1;
            else if (*q == '{') depth++;
            else if (*q == '}' && --depth == 0) return q;
        }
    }
    return NULL;
}

static int find_avatar_addr_from_json(const char *buf, char *addr_out, size_t addr_cap, int *out_x, int *out_y) {
    if (!addr_out || addr_cap < 2) return 0;
    addr_out[0] = '\0';
    if (!buf) return 0;
    const char *p = buf;
    while ((p = strchr(p, '{')) != NULL) {
        const char *end = next_top_object_end(p);
        if (!end) break;
        size_t len = (size_t)(end - p + 1);
        if (len < 4096) {
            char slice[4096];
            memcpy(slice, p, len);
            slice[len] = '\0';
            char title[128] = {0};
            if (shelld_json_get_string(slice, "title", title, sizeof(title)) &&
                strcmp(title, "PROJECT_K // AVATAR") == 0) {
                (void)shelld_json_get_string(slice, "address", addr_out, addr_cap);
                double ax = 0, ay = 0;
                if (out_x && out_y && shelld_json_get_int_pair(slice, "at", &ax, &ay)) {
                    *out_x = (int)ax;
                    *out_y = (int)ay;
                }
                return addr_out[0] != '\0';
            }
        }
        p = end + 1;
    }
    return 0;
}

static void find_avatar_addr(char *addr_out, size_t addr_cap, int *out_x, int *out_y) {
    if (addr_out && addr_cap > 0) addr_out[0] = '\0';
    static char buf[65536];
    if (!shelld_hypr_query("j/clients", buf, sizeof(buf))) return;
    (void)find_avatar_addr_from_json(buf, addr_out, addr_cap, out_x, out_y);
}

static int hypr_move_avatar(int x, int y) {
    char addr[64];
    find_avatar_addr(addr, sizeof(addr), NULL, NULL);
    char cmd1[256], cmd2[256];
    if (addr[0]) {
        snprintf(cmd1, sizeof(cmd1), "dispatch movewindowpixel exact %d %d,address:%s", x, y, addr);
        snprintf(cmd2, sizeof(cmd2),
                 "dispatch hl.dsp.window.move({ x = %d, y = %d, relative = false, window = \"address:%s\" })",
                 x, y, addr);
        if (shelld_hypr_dispatch(cmd1, cmd2)) return 1;
    }
    return 0;
}

static void focused_monitor_size(int *out_w, int *out_h) {
    int mw = 1440, mh = 900;
    shelld_get_monitor_size(&mw, &mh);
    char buf[8192];
    if (shelld_hypr_query("j/monitors", buf, sizeof(buf))) {
        int found_w = 0, found_h = 0, found_any = 0;
        const char *p = buf;
        while ((p = strchr(p, '{')) != NULL) {
            const char *end = next_top_object_end(p);
            if (!end) break;
            size_t len = (size_t)(end - p + 1);
            if (len < 4096) {
                char slice[4096];
                memcpy(slice, p, len);
                slice[len] = '\0';
                int w = 0, h = 0, foc = 0;
                if (shelld_json_get_int(slice, "width", &w) &&
                    shelld_json_get_int(slice, "height", &h) &&
                    w >= 320 && h >= 240) {
                    (void)shelld_json_get_bool(slice, "focused", &foc);
                    if (foc) {
                        mw = w; mh = h;
                        found_any = 1;
                        break;
                    }
                    if (!found_any) { found_w = w; found_h = h; found_any = 1; }
                }
            }
            p = end + 1;
        }
        if (found_any && found_w >= 320 && found_h >= 240 && (mw == 1440 && mh == 900)) {
            mw = found_w; mh = found_h;
        }
    }
    *out_w = (mw >= 320) ? mw : 1440;
    *out_h = (mh >= 240) ? mh : 900;
}

static gboolean persist_hypr_pos_cb(gpointer data) {
    (void)data;
    g_save_timer_id = 0;
    char addr[64];
    int ax = -1, ay = -1;
    find_avatar_addr(addr, sizeof(addr), &ax, &ay);
    if (addr[0] && ax >= 0 && ay >= 0) {
        save_avatar_xy_preserving_state(ax, ay, 1, 18, 18);
    }
    return G_SOURCE_REMOVE;
}

static gboolean restore_initial_pos_cb(gpointer data) {
    (void)data;
    g_boot_retry_id = 0;
    if (!getenv("HYPRLAND_INSTANCE_SIGNATURE")) {
        g_boot_positioned = TRUE;
        if (g_canvas) gtk_widget_queue_draw(g_canvas);
        return G_SOURCE_REMOVE;
    }
    int mw = 1440, mh = 900;
    focused_monitor_size(&mw, &mh);
    char p[512], buf[2048];
    avatar_pos_path(p, sizeof(p));
    int tx = -1, ty = -1;
    int mr = 18, mb = 18;
    if (shelld_read_file_text(p, buf, sizeof(buf)) > 0) {
        (void)shelld_json_get_int(buf, "right", &mr);
        (void)shelld_json_get_int(buf, "bottom", &mb);
        int x = 0, y = 0;
        if (shelld_json_get_int(buf, "x", &x) && shelld_json_get_int(buf, "y", &y)) {
            tx = CLAMP(x, 0, MAX(0, mw - AVATAR_SIZE));
            ty = CLAMP(y, 0, MAX(0, mh - AVATAR_SIZE));
        }
    }
    if (tx < 0 || ty < 0) {
        mr = CLAMP(mr, 0, 3840);
        mb = CLAMP(mb, 0, 2160);
        tx = MAX(0, mw - AVATAR_SIZE - mr);
        ty = MAX(0, mh - AVATAR_SIZE - mb);
    }
    int moved = hypr_move_avatar(tx, ty);
    if (!moved && g_boot_retries < 6) {
        g_boot_retries++;
        g_boot_retry_id = g_timeout_add(60, restore_initial_pos_cb, NULL);
        return G_SOURCE_REMOVE;
    }
    g_boot_positioned = TRUE;
    if (g_canvas) gtk_widget_queue_draw(g_canvas);
    return G_SOURCE_REMOVE;
}

static void reset_avatar_position(void) {
    char p[512];
    avatar_pos_path(p, sizeof(p));
    const char *def = "{\n  \"right\": 18,\n  \"bottom\": 18\n}\n";
    (void)shelld_write_file_atomic(p, def, strlen(def), 0644);
    if (getenv("HYPRLAND_INSTANCE_SIGNATURE")) {
        int mw = 1440, mh = 900;
        focused_monitor_size(&mw, &mh);
        hypr_move_avatar(MAX(0, mw - AVATAR_SIZE - 18), MAX(0, mh - AVATAR_SIZE - 18));
    }
}

static int focus_or_launch_agent(const char *action) {
    const char *act = (action && strcmp(action, "voice") == 0) ? "voice" : "toggle";
    if (getenv("PROJECT_K_DRY_RUN") && strcmp(getenv("PROJECT_K_DRY_RUN"), "1") == 0) return 1;

    char rdir[96], sp[128];
    shelld_runtime_dir(rdir, sizeof(rdir));
    snprintf(sp, sizeof(sp), "%s/agent.sock", rdir);
    if (access(sp, F_OK) == 0 && strlen(sp) < sizeof(((struct sockaddr_un *)0)->sun_path)) {
        int fd = socket(AF_UNIX, SOCK_STREAM, 0);
        if (fd >= 0) {
            struct timeval tv = {0, 150000};
            setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
            setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));
            struct sockaddr_un addr;
            memset(&addr, 0, sizeof(addr));
            addr.sun_family = AF_UNIX;
            snprintf(addr.sun_path, sizeof(addr.sun_path), "%s", sp);
            if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) == 0) {
                char msg[16];
                int mn = snprintf(msg, sizeof(msg), "%s\n", act);
                (void)!write(fd, msg, (size_t)mn);
                char rep[64];
                (void)!read(fd, rep, sizeof(rep));
                close(fd);
                return 1;
            }
            close(fd);
        }
    }

    char root[512], agent_py[600];
    shelld_resolve_project_root(root, sizeof(root));
    snprintf(agent_py, sizeof(agent_py), "%s/app/pk_agent.py", root);
    if (access(agent_py, R_OK) == 0) {
        char *flag = (strcmp(act, "voice") == 0) ? "--voice" : "--toggle";
        char *argv[] = {"python3", agent_py, flag, NULL};
        shelld_spawn_detached(argv);
        return 1;
    }
    return 0;
}

void shelld_avatar_set_masked(gboolean masked) {
    g_masked = masked ? TRUE : FALSE;
    if (g_masked) {
        g_hovered = FALSE;
        g_has_press = FALSE;
        g_drag_started = FALSE;
    }
    if (g_win) {
        cairo_region_t *reg = NULL;
        if (g_masked) {
            reg = cairo_region_create();
        } else {
            int w = MAX(AVATAR_SIZE, gtk_widget_get_allocated_width(g_win));
            int h = MAX(AVATAR_SIZE, gtk_widget_get_allocated_height(g_win));
            cairo_rectangle_int_t rc = {0, 0, w, h};
            reg = cairo_region_create_rectangle(&rc);
        }
        gtk_widget_input_shape_combine_region(g_win, reg);
        GdkWindow *gw = gtk_widget_get_window(g_win);
        if (gw) gdk_window_input_shape_combine_region(gw, reg, 0, 0);
        cairo_region_destroy(reg);
    }
    if (g_canvas) gtk_widget_queue_draw(g_canvas);
}

void shelld_avatar_on_theme_changed(void) {
    if (g_canvas) gtk_widget_queue_draw(g_canvas);
}

static void draw_avatar_orb(cairo_t *cr, double w, double h, gboolean hovered) {
    const PkTheme *t = shelld_theme_get();
    double ar = t->ac_r / 255.0, ag = t->ac_g / 255.0, ab = t->ac_b / 255.0;
    double sr = t->sec_r / 255.0, sg = t->sec_g / 255.0, sb = t->sec_b / 255.0;
    double br = t->bg_r / 255.0, bg = t->bg_g / 255.0, bb = t->bg_b / 255.0;
    double cx = w * 0.5, cy = h * 0.5;
    double R = fmin(w, h) * 0.43;

    cairo_pattern_t *glow = cairo_pattern_create_radial(cx, cy, R * 0.15, cx, cy, R * 1.15);
    cairo_pattern_add_color_stop_rgba(glow, 0.0, ar, ag, ab, hovered ? 0.24 : 0.12);
    cairo_pattern_add_color_stop_rgba(glow, 0.75, ar, ag, ab, hovered ? 0.08 : 0.02);
    cairo_pattern_add_color_stop_rgba(glow, 1.0, 0.0, 0.0, 0.0, 0.0);
    cairo_set_source(cr, glow);
    cairo_arc(cr, cx, cy, R * 1.15, 0.0, 2.0 * M_PI);
    cairo_fill(cr);
    cairo_pattern_destroy(glow);

    cairo_arc(cr, cx, cy, R, 0.0, 2.0 * M_PI);
    cairo_set_source_rgba(cr, br, bg, bb, hovered ? 0.90 : 0.80);
    cairo_fill_preserve(cr);
    cairo_set_source_rgba(cr, ar, ag, ab, hovered ? 0.72 : 0.34);
    cairo_set_line_width(cr, hovered ? 1.25 : 0.95);
    cairo_stroke(cr);

    cairo_set_line_cap(cr, CAIRO_LINE_CAP_ROUND);
    cairo_set_source_rgba(cr, ar, ag, ab, hovered ? 0.95 : 0.65);
    cairo_set_line_width(cr, hovered ? 1.9 : 1.5);
    cairo_arc(cr, cx, cy, R * 0.79, -M_PI * 0.78, M_PI * 0.18);
    cairo_stroke(cr);
    cairo_set_source_rgba(cr, sr, sg, sb, hovered ? 0.92 : 0.70);
    cairo_set_line_width(cr, 1.5);
    cairo_arc(cr, cx, cy, R * 0.79, M_PI * 0.42, M_PI * 0.95);
    cairo_stroke(cr);

    cairo_set_source_rgba(cr, ar, ag, ab, hovered ? 0.46 : 0.28);
    cairo_set_line_width(cr, 0.9);
    for (int i = 0; i < 4; i++) {
        double rad = i * M_PI * 0.5;
        cairo_move_to(cr, cx + R * 0.56 * cos(rad), cy + R * 0.56 * sin(rad));
        cairo_line_to(cr, cx + R * 0.66 * cos(rad), cy + R * 0.66 * sin(rad));
    }
    cairo_stroke(cr);

    double d_out = R * (hovered ? 0.44 : 0.39);
    cairo_new_path(cr);
    cairo_move_to(cr, cx, cy - d_out);
    cairo_line_to(cr, cx + d_out, cy);
    cairo_line_to(cr, cx, cy + d_out);
    cairo_line_to(cr, cx - d_out, cy);
    cairo_close_path(cr);
    cairo_set_source_rgba(cr, ar, ag, ab, hovered ? 0.18 : 0.10);
    cairo_fill_preserve(cr);
    cairo_set_source_rgba(cr, ar, ag, ab, hovered ? 0.98 : 0.86);
    cairo_set_line_width(cr, hovered ? 1.5 : 1.2);
    cairo_stroke(cr);

    cairo_arc(cr, cx, cy, R * 0.14, 0.0, 2.0 * M_PI);
    cairo_set_source_rgba(cr, ar, ag, ab, 1.0);
    cairo_fill(cr);
    cairo_arc(cr, cx + R * 0.56, cy - R * 0.56, 2.1, 0.0, 2.0 * M_PI);
    cairo_set_source_rgba(cr, sr, sg, sb, 0.95);
    cairo_fill(cr);
}

static gboolean on_draw(GtkWidget *da, cairo_t *cr, gpointer data) {
    (void)data;
    cairo_set_operator(cr, CAIRO_OPERATOR_SOURCE);
    cairo_set_source_rgba(cr, 0, 0, 0, 0);
    cairo_paint(cr);
    if (g_masked || !g_boot_positioned) return FALSE;
    cairo_set_operator(cr, CAIRO_OPERATOR_OVER);
    double w = (double)MAX(AVATAR_SIZE, gtk_widget_get_allocated_width(da));
    double h = (double)MAX(AVATAR_SIZE, gtk_widget_get_allocated_height(da));
    draw_avatar_orb(cr, w, h, g_hovered);
    return FALSE;
}

static gboolean on_enter(GtkWidget *w, GdkEventCrossing *ev, gpointer data) {
    (void)w; (void)ev; (void)data;
    g_hovered = TRUE;
    if (g_canvas) gtk_widget_queue_draw(g_canvas);
    return FALSE;
}

static gboolean on_leave(GtkWidget *w, GdkEventCrossing *ev, gpointer data) {
    (void)w; (void)ev; (void)data;
    g_hovered = FALSE;
    if (g_canvas) gtk_widget_queue_draw(g_canvas);
    return FALSE;
}

static void on_menu_voice(GtkMenuItem *it, gpointer data) { (void)it; (void)data; (void)focus_or_launch_agent("voice"); }
static void on_menu_open(GtkMenuItem *it, gpointer data) { (void)it; (void)data; (void)focus_or_launch_agent("toggle"); }
static void on_menu_3d(GtkMenuItem *it, gpointer data) {
    (void)it; (void)data;
    shelld_spawn_pkctl("spatial3d");
}
static void on_menu_netmap3d(GtkMenuItem *it, gpointer data) {
    (void)it; (void)data;
    shelld_spawn_pkctl("netmap3d");
}
static void on_menu_reset(GtkMenuItem *it, gpointer data) { (void)it; (void)data; reset_avatar_position(); }
static void on_menu_hide(GtkMenuItem *it, gpointer data) { (void)it; (void)data; shelld_avatar_set_masked(TRUE); }

static gboolean on_press(GtkWidget *w, GdkEventButton *ev, gpointer data) {
    (void)w; (void)data;
    if (g_masked) return FALSE;
    if (ev->button == 1) {
        g_has_press = TRUE;
        g_press_x = ev->x;
        g_press_y = ev->y;
        g_drag_started = FALSE;
        return TRUE;
    }
    if (ev->button == 2) {
        persist_hypr_pos_cb(NULL);
        shelld_avatar_set_masked(TRUE);
        (void)focus_or_launch_agent("voice");
        return TRUE;
    }
    if (ev->button == 3) {
        GtkWidget *menu = gtk_menu_new();
        GtkWidget *m1 = gtk_menu_item_new_with_label("◎ Commande vocale");
        GtkWidget *m2 = gtk_menu_item_new_with_label("⚡ Ouvrir Agent IA");
        GtkWidget *m3 = gtk_menu_item_new_with_label("◈ Second Cerveau 3D");
        GtkWidget *m3b = gtk_menu_item_new_with_label("◉ Map Réseau 3D");
        GtkWidget *m4 = gtk_menu_item_new_with_label("↺ Réinitialiser la position");
        GtkWidget *m5 = gtk_menu_item_new_with_label("× Masquer l'avatar");
        g_signal_connect(m1, "activate", G_CALLBACK(on_menu_voice), NULL);
        g_signal_connect(m2, "activate", G_CALLBACK(on_menu_open), NULL);
        g_signal_connect(m3, "activate", G_CALLBACK(on_menu_3d), NULL);
        g_signal_connect(m3b, "activate", G_CALLBACK(on_menu_netmap3d), NULL);
        g_signal_connect(m4, "activate", G_CALLBACK(on_menu_reset), NULL);
        g_signal_connect(m5, "activate", G_CALLBACK(on_menu_hide), NULL);
        gtk_menu_shell_append(GTK_MENU_SHELL(menu), m1);
        gtk_menu_shell_append(GTK_MENU_SHELL(menu), m2);
        gtk_menu_shell_append(GTK_MENU_SHELL(menu), m3);
        gtk_menu_shell_append(GTK_MENU_SHELL(menu), m3b);
        gtk_menu_shell_append(GTK_MENU_SHELL(menu), m4);
        gtk_menu_shell_append(GTK_MENU_SHELL(menu), m5);
        gtk_widget_show_all(menu);
        gtk_menu_popup_at_pointer(GTK_MENU(menu), (const GdkEvent *)ev);
        return TRUE;
    }
    return FALSE;
}

static gboolean on_motion(GtkWidget *w, GdkEventMotion *ev, gpointer data) {
    (void)w; (void)data;
    if (g_masked || !g_has_press || g_drag_started) return FALSE;
    if (!(ev->state & GDK_BUTTON1_MASK)) return FALSE;
    if (hypot(ev->x - g_press_x, ev->y - g_press_y) > 6.0) {
        g_drag_started = TRUE;
        g_has_press = FALSE;
        gtk_window_begin_move_drag(GTK_WINDOW(g_win), 1, (int)ev->x_root, (int)ev->y_root, ev->time);
        if (g_save_timer_id) g_source_remove(g_save_timer_id);
        g_save_timer_id = g_timeout_add(600, persist_hypr_pos_cb, NULL);
        return TRUE;
    }
    return FALSE;
}

static gboolean on_release(GtkWidget *w, GdkEventButton *ev, gpointer data) {
    (void)w; (void)data;
    if (g_masked || ev->button != 1) return FALSE;
    gboolean was_drag = g_drag_started;
    g_has_press = FALSE;
    g_drag_started = FALSE;
    if (was_drag) {
        if (g_save_timer_id) g_source_remove(g_save_timer_id);
        g_save_timer_id = g_timeout_add(250, persist_hypr_pos_cb, NULL);
        return TRUE;
    }
    persist_hypr_pos_cb(NULL);
    shelld_avatar_set_masked(TRUE);
    (void)focus_or_launch_agent("toggle");
    return TRUE;
}

static gboolean on_map_ev(GtkWidget *w, GdkEventAny *ev, gpointer data) {
    (void)w; (void)ev; (void)data;
    if (!g_boot_positioned && getenv("HYPRLAND_INSTANCE_SIGNATURE")) {
        restore_initial_pos_cb(NULL);
        g_timeout_add(40, restore_initial_pos_cb, NULL);
    }
    return FALSE;
}

static gboolean on_avatar_ipc(GIOChannel *src, GIOCondition cond, gpointer data) {
    (void)src; (void)data;
    if (cond & (G_IO_HUP | G_IO_ERR)) return G_SOURCE_REMOVE;
    for (;;) {
        int cfd = accept(g_ipc_fd, NULL, NULL);
        if (cfd < 0) break;
        struct timeval tv = {0, 100000};
        setsockopt(cfd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
        char buf[64];
        ssize_t n = read(cfd, buf, sizeof(buf) - 1);
        if (n > 0) {
            buf[n] = '\0';
            while (n > 0 && isspace((unsigned char)buf[n - 1])) buf[--n] = '\0';
            if (strcasecmp(buf, "hide") == 0) shelld_avatar_set_masked(TRUE);
            else if (strcasecmp(buf, "show") == 0) shelld_avatar_set_masked(FALSE);
            (void)!write(cfd, "OK\n", 3);
        }
        close(cfd);
    }
    return G_SOURCE_CONTINUE;
}

int shelld_avatar_init(void) {
    g_boot_positioned = !getenv("HYPRLAND_INSTANCE_SIGNATURE");

    g_win = gtk_window_new(GTK_WINDOW_TOPLEVEL);
    gtk_window_set_title(GTK_WINDOW(g_win), "PROJECT_K // AVATAR");
    gtk_window_set_decorated(GTK_WINDOW(g_win), FALSE);
    gtk_window_set_resizable(GTK_WINDOW(g_win), FALSE);
    gtk_window_set_skip_taskbar_hint(GTK_WINDOW(g_win), TRUE);
    gtk_window_set_skip_pager_hint(GTK_WINDOW(g_win), TRUE);
    gtk_window_set_keep_above(GTK_WINDOW(g_win), TRUE);
    gtk_window_set_accept_focus(GTK_WINDOW(g_win), FALSE);
    gtk_window_set_default_size(GTK_WINDOW(g_win), AVATAR_SIZE, AVATAR_SIZE);
    gtk_widget_set_size_request(g_win, AVATAR_SIZE, AVATAR_SIZE);
    gtk_widget_set_app_paintable(g_win, TRUE);

    GdkScreen *scr = gtk_widget_get_screen(g_win);
    if (scr && gdk_screen_is_composited(scr)) {
        GdkVisual *vis = gdk_screen_get_rgba_visual(scr);
        if (vis) gtk_widget_set_visual(g_win, vis);
    }

    g_canvas = gtk_drawing_area_new();
    gtk_widget_set_size_request(g_canvas, AVATAR_SIZE, AVATAR_SIZE);
    gtk_widget_add_events(g_canvas,
                          GDK_BUTTON_PRESS_MASK | GDK_BUTTON_RELEASE_MASK |
                          GDK_POINTER_MOTION_MASK | GDK_ENTER_NOTIFY_MASK | GDK_LEAVE_NOTIFY_MASK);
    g_signal_connect(g_canvas, "draw", G_CALLBACK(on_draw), NULL);
    g_signal_connect(g_canvas, "enter-notify-event", G_CALLBACK(on_enter), NULL);
    g_signal_connect(g_canvas, "leave-notify-event", G_CALLBACK(on_leave), NULL);
    g_signal_connect(g_canvas, "button-press-event", G_CALLBACK(on_press), NULL);
    g_signal_connect(g_canvas, "motion-notify-event", G_CALLBACK(on_motion), NULL);
    g_signal_connect(g_canvas, "button-release-event", G_CALLBACK(on_release), NULL);
    gtk_container_add(GTK_CONTAINER(g_win), g_canvas);
    g_signal_connect(g_win, "map-event", G_CALLBACK(on_map_ev), NULL);

    g_ipc_fd = shelld_setup_unix_server("PROJECT_K_AVATAR_SOCK_PATH", "avatar.sock", g_ipc_sock_path, sizeof(g_ipc_sock_path));
    if (g_ipc_fd >= 0) {
        GIOChannel *ch = g_io_channel_unix_new(g_ipc_fd);
        g_ipc_watch = g_io_add_watch(ch, G_IO_IN | G_IO_HUP | G_IO_ERR, on_avatar_ipc, NULL);
        g_io_channel_unref(ch);
    }

    gtk_widget_show_all(g_win);
    if (!g_boot_positioned) {
        g_boot_retries = 0;
        g_boot_retry_id = g_timeout_add(60, restore_initial_pos_cb, NULL);
    }
    return 0;
}

void shelld_avatar_cleanup(void) {
    if (g_boot_retry_id) { g_source_remove(g_boot_retry_id); g_boot_retry_id = 0; }
    if (g_save_timer_id) { g_source_remove(g_save_timer_id); g_save_timer_id = 0; }
    if (g_ipc_watch) { g_source_remove(g_ipc_watch); g_ipc_watch = 0; }
    if (g_ipc_fd >= 0) { close(g_ipc_fd); g_ipc_fd = -1; }
    if (g_ipc_sock_path[0]) { unlink(g_ipc_sock_path); g_ipc_sock_path[0] = '\0'; }
    if (g_win) { gtk_widget_destroy(g_win); g_win = NULL; g_canvas = NULL; }
}

int shelld_avatar_self_test(void) {
    const char *sample_clients =
        "[{\"address\":\"0xdeadbeef\",\"at\":[10,20],\"workspace\":{\"id\":1,\"name\":\"1\"},\"title\":\"Terminal\"},"
        "{\"address\":\"0x55d8a501ecc0\",\"at\":[1370,824],\"size\":[68,68],"
        "\"workspace\":{\"address\":\"1\",\"id\":1,\"type\":\"normal\",\"name\":\"1\"},"
        "\"class\":\"pk-shelld\",\"title\":\"PROJECT_K // AVATAR\"}]";
    char addr[64];
    int ax = -1, ay = -1;
    if (!find_avatar_addr_from_json(sample_clients, addr, sizeof(addr), &ax, &ay)) return 2;
    if (strcmp(addr, "0x55d8a501ecc0") != 0 || ax != 1370 || ay != 824) return 3;

    cairo_surface_t *surf = cairo_image_surface_create(CAIRO_FORMAT_ARGB32, AVATAR_SIZE, AVATAR_SIZE);
    cairo_t *cr = cairo_create(surf);
    draw_avatar_orb(cr, AVATAR_SIZE, AVATAR_SIZE, FALSE);
    draw_avatar_orb(cr, AVATAR_SIZE, AVATAR_SIZE, TRUE);
    cairo_status_t st = cairo_status(cr);
    cairo_destroy(cr);
    cairo_surface_destroy(surf);
    return (st == CAIRO_STATUS_SUCCESS) ? 0 : 1;
}
