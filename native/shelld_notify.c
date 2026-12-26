/*
 * Project_K — Module Notifications D-Bus + IPC + Bandeaux de `pk-shelld` (`native/shelld_notify.c`).
 * - `org.freedesktop.Notifications` via GDBus (`gio-2.0`, 0 dépendance extra).
 * - Socket `$XDG_RUNTIME_DIR/project_k/notify.sock` (0600 + `SO_PEERCRED`).
 * - Bandeau empilable `PROJECT_K // NOTIFY` masqué et libéré (`malloc_trim`) au repos.
 * - Centre de notifications lancé à la demande (`pk-notify.py --center-window`, 0 Mo au repos).
 */
#include "shelld.h"

#include <ctype.h>
#include <errno.h>
#include <math.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <sys/types.h>
#include <unistd.h>

#define NOTIFY_MAX_VISIBLE 4
#define NOTIFY_MAX_HISTORY 60
#define BANNER_WIDTH 368

typedef struct {
    int id;
    char app_name[96];
    char summary[256];
    char body[1024];
    char urgency[16]; /* "low" | "normal" | "critical" */
    int timeout_ms;
    double timestamp;
    int read_flag;
} NotifyItem;

typedef struct {
    int id;
    double duration_s;
    double elapsed_s;
    gint64 last_us;
    int paused;
    double item_ts;
    GtkWidget *progress_da;
    char urgency[16];
} BannerDeadline;

static NotifyItem g_history[NOTIFY_MAX_HISTORY];
static int g_history_len = 0;
static NotifyItem g_active[NOTIFY_MAX_VISIBLE];
static int g_active_len = 0;
static int g_next_id = 0;
static int g_dnd = 0;

static GtkWidget *g_win = NULL;
static GtkWidget *g_stack_box = NULL;
static GtkCssProvider *g_css = NULL;
static guint g_tick_id = 0;
static BannerDeadline g_deadlines[NOTIFY_MAX_VISIBLE];
static int g_deadlines_len = 0;

static guint g_dbus_owner_id = 0;
static guint g_dbus_reg_id = 0;
static GDBusConnection *g_dbus_conn = NULL;
static GDBusNodeInfo *g_dbus_node = NULL;

static int g_ipc_fd = -1;
static guint g_ipc_watch = 0;
static char g_ipc_sock_path[108] = {0};

static GPid g_center_pid = 0;

static const char *NOTIFY_XML =
    "<node>"
    "  <interface name=\"org.freedesktop.Notifications\">"
    "    <method name=\"GetCapabilities\">"
    "      <arg type=\"as\" name=\"capabilities\" direction=\"out\"/>"
    "    </method>"
    "    <method name=\"Notify\">"
    "      <arg type=\"s\" name=\"app_name\" direction=\"in\"/>"
    "      <arg type=\"u\" name=\"replaces_id\" direction=\"in\"/>"
    "      <arg type=\"s\" name=\"app_icon\" direction=\"in\"/>"
    "      <arg type=\"s\" name=\"summary\" direction=\"in\"/>"
    "      <arg type=\"s\" name=\"body\" direction=\"in\"/>"
    "      <arg type=\"as\" name=\"actions\" direction=\"in\"/>"
    "      <arg type=\"a{sv}\" name=\"hints\" direction=\"in\"/>"
    "      <arg type=\"i\" name=\"expire_timeout\" direction=\"in\"/>"
    "      <arg type=\"u\" name=\"id\" direction=\"out\"/>"
    "    </method>"
    "    <method name=\"CloseNotification\">"
    "      <arg type=\"u\" name=\"id\" direction=\"in\"/>"
    "    </method>"
    "    <method name=\"GetServerInformation\">"
    "      <arg type=\"s\" name=\"name\" direction=\"out\"/>"
    "      <arg type=\"s\" name=\"vendor\" direction=\"out\"/>"
    "      <arg type=\"s\" name=\"version\" direction=\"out\"/>"
    "      <arg type=\"s\" name=\"spec_version\" direction=\"out\"/>"
    "    </method>"
    "    <signal name=\"NotificationClosed\">"
    "      <arg type=\"u\" name=\"id\"/>"
    "      <arg type=\"u\" name=\"reason\"/>"
    "    </signal>"
    "    <signal name=\"ActionInvoked\">"
    "      <arg type=\"u\" name=\"id\"/>"
    "      <arg type=\"s\" name=\"action_key\"/>"
    "    </signal>"
    "  </interface>"
    "</node>";

static void normalize_urgency_str(const char *raw, char *out, size_t cap) {
    if (!raw || !*raw) { snprintf(out, cap, "normal"); return; }
    char low[32];
    size_t i = 0;
    while (raw[i] && i < sizeof(low) - 1) { low[i] = (char)tolower((unsigned char)raw[i]); i++; }
    low[i] = '\0';
    if (strcmp(low, "0") == 0 || strcmp(low, "low") == 0 || strcmp(low, "bas") == 0 || strcmp(low, "basse") == 0 || strcmp(low, "discret") == 0) {
        snprintf(out, cap, "low");
    } else if (strcmp(low, "2") == 0 || strcmp(low, "critical") == 0 || strcmp(low, "urgent") == 0 || strcmp(low, "critique") == 0 || strcmp(low, "high") == 0) {
        snprintf(out, cap, "critical");
    } else {
        snprintf(out, cap, "normal");
    }
}

static int default_timeout_for(const char *urg) {
    if (strcmp(urg, "low") == 0) return 3000;
    if (strcmp(urg, "critical") == 0) return 0;
    return 4500;
}

static void state_file_path(char *out, size_t cap) {
    const char *env_p = getenv("PROJECT_K_NOTIFY_STATE");
    if (env_p && *env_p) {
        shelld_expand_home(env_p, out, cap);
        return;
    }
    const char *home = getenv("HOME");
    snprintf(out, cap, "%s/.cache/project_k/notifications.json", (home && *home) ? home : ".");
}

static int append_item_json(GString *gs, const NotifyItem *it) {
    char app_e[256], sum_e[640], body_e[2560];
    if (!shelld_json_escape(it->app_name, app_e, sizeof(app_e))) return 0;
    if (!shelld_json_escape(it->summary, sum_e, sizeof(sum_e))) return 0;
    if (!shelld_json_escape(it->body, body_e, sizeof(body_e))) return 0;
    g_string_append_printf(
        gs,
        "{\"id\":%d,\"app_name\":\"%s\",\"summary\":\"%s\",\"body\":\"%s\","
        "\"urgency\":\"%s\",\"timeout_ms\":%d,\"timestamp\":%.3f,\"read\":%s,\"actions\":[]}",
        it->id, app_e, sum_e, body_e, it->urgency, it->timeout_ms, it->timestamp,
        it->read_flag ? "true" : "false"
    );
    return 1;
}

static void store_save(void) {
    if (getenv("PROJECT_K_DRY_RUN") && strcmp(getenv("PROJECT_K_DRY_RUN"), "1") == 0 &&
        !getenv("PROJECT_K_NOTIFY_STATE")) {
        return;
    }
    GString *gs = g_string_new(NULL);
    g_string_append_printf(gs, "{\n  \"next_id\": %d,\n  \"dnd\": %s,\n  \"history\": [",
                           g_next_id, g_dnd ? "true" : "false");
    for (int i = 0; i < g_history_len; i++) {
        if (i > 0) g_string_append_c(gs, ',');
        g_string_append(gs, "\n    ");
        append_item_json(gs, &g_history[i]);
    }
    g_string_append(gs, g_history_len > 0 ? "\n  ]\n}\n" : "]\n}\n");
    char p[512];
    state_file_path(p, sizeof(p));
    (void)shelld_write_file_atomic(p, gs->str, gs->len, 0600);
    g_string_free(gs, TRUE);
}

static const char *skip_ws(const char *p) {
    while (p && *p && isspace((unsigned char)*p)) p++;
    return p;
}

static const char *find_object_end(const char *start) {
    int depth = 0, in_str = 0, esc = 0;
    for (const char *p = start; *p; p++) {
        if (in_str) {
            if (esc) esc = 0;
            else if (*p == '\\') esc = 1;
            else if (*p == '"') in_str = 0;
        } else {
            if (*p == '"') in_str = 1;
            else if (*p == '{') depth++;
            else if (*p == '}') {
                depth--;
                if (depth == 0) return p;
            }
        }
    }
    return NULL;
}

static void store_load(void) {
    g_history_len = 0;
    g_active_len = 0;
    char p[512];
    state_file_path(p, sizeof(p));
    gchar *contents = NULL;
    gsize len = 0;
    if (!g_file_get_contents(p, &contents, &len, NULL) || !contents) return;

    (void)shelld_json_get_int(contents, "next_id", &g_next_id);
    if (g_next_id < 0) g_next_id = 0;
    (void)shelld_json_get_bool(contents, "dnd", &g_dnd);

    const char *hp = strstr(contents, "\"history\"");
    if (hp) {
        const char *arr = strchr(hp, '[');
        if (arr) {
            const char *cur = skip_ws(arr + 1);
            while (cur && *cur && *cur != ']' && g_history_len < NOTIFY_MAX_HISTORY) {
                if (*cur == '{') {
                    const char *end = find_object_end(cur);
                    if (!end) break;
                    size_t olen = (size_t)(end - cur + 1);
                    char *slice = g_strndup(cur, olen);
                    NotifyItem *it = &g_history[g_history_len];
                    memset(it, 0, sizeof(*it));
                    (void)shelld_json_get_int(slice, "id", &it->id);
                    if (it->id <= 0) it->id = ++g_next_id;
                    else if (it->id > g_next_id) g_next_id = it->id;
                    if (!shelld_json_get_string(slice, "app_name", it->app_name, sizeof(it->app_name)) || !it->app_name[0]) {
                        snprintf(it->app_name, sizeof(it->app_name), "Project_K");
                    }
                    (void)shelld_json_get_string(slice, "summary", it->summary, sizeof(it->summary));
                    (void)shelld_json_get_string(slice, "body", it->body, sizeof(it->body));
                    char ur[32] = "normal";
                    (void)shelld_json_get_string(slice, "urgency", ur, sizeof(ur));
                    normalize_urgency_str(ur, it->urgency, sizeof(it->urgency));
                    it->timeout_ms = 4500;
                    (void)shelld_json_get_int(slice, "timeout_ms", &it->timeout_ms);
                    it->timestamp = (double)time(NULL);
                    (void)shelld_json_get_double(slice, "timestamp", &it->timestamp);
                    (void)shelld_json_get_bool(slice, "read", &it->read_flag);
                    g_free(slice);
                    g_history_len++;
                    cur = end + 1;
                } else {
                    cur++;
                }
                cur = skip_ws(cur);
                if (cur && *cur == ',') cur = skip_ws(cur + 1);
            }
        }
    }
    g_free(contents);
}

static int store_unread_count(void) {
    int u = 0;
    for (int i = 0; i < g_history_len; i++) {
        if (!g_history[i].read_flag) u++;
    }
    return u;
}

static void remove_from_array(NotifyItem *arr, int *len, int nid) {
    for (int i = 0; i < *len; i++) {
        if (arr[i].id == nid) {
            for (int j = i; j < *len - 1; j++) arr[j] = arr[j + 1];
            (*len)--;
            i--;
        }
    }
}

static int store_push(const char *summary, const char *body, const char *app_name,
                      const char *urgency_raw, int timeout_ms, int replaces_id,
                      int transient, int *out_shown) {
    char urg[16];
    normalize_urgency_str(urgency_raw, urg, sizeof(urg));
    int t_ms = (timeout_ms < 0) ? default_timeout_for(urg) : timeout_ms;
    int is_transient = (transient != 0) || (replaces_id >= 9000);
    int nid = (replaces_id > 0) ? replaces_id : ++g_next_id;

    if (!is_transient) {
        remove_from_array(g_history, &g_history_len, nid);
    }
    remove_from_array(g_active, &g_active_len, nid);

    NotifyItem rec;
    memset(&rec, 0, sizeof(rec));
    rec.id = nid;
    snprintf(rec.app_name, sizeof(rec.app_name), "%s", (app_name && *app_name) ? app_name : "Project_K");
    snprintf(rec.summary, sizeof(rec.summary), "%s", (summary && *summary) ? summary : "Notification");
    snprintf(rec.body, sizeof(rec.body), "%s", body ? body : "");
    snprintf(rec.urgency, sizeof(rec.urgency), "%s", urg);
    rec.timeout_ms = t_ms;
    rec.timestamp = (double)g_get_real_time() / 1000000.0;
    rec.read_flag = 0;

    if (!is_transient) {
        int ins_h = MIN(g_history_len, NOTIFY_MAX_HISTORY - 1);
        for (int i = ins_h; i > 0; i--) g_history[i] = g_history[i - 1];
        g_history[0] = rec;
        if (g_history_len < NOTIFY_MAX_HISTORY) g_history_len++;
    }

    int show_banner = (!g_dnd) || (strcmp(urg, "critical") == 0);
    if (show_banner) {
        int ins_a = MIN(g_active_len, NOTIFY_MAX_VISIBLE - 1);
        for (int i = ins_a; i > 0; i--) g_active[i] = g_active[i - 1];
        g_active[0] = rec;
        if (g_active_len < NOTIFY_MAX_VISIBLE) g_active_len++;
    }
    if (!is_transient) {
        store_save();
    }
    if (out_shown) *out_shown = show_banner;
    return nid;
}

static int store_dismiss(int nid) {
    int before = g_active_len;
    remove_from_array(g_active, &g_active_len, nid);
    int changed = (g_active_len != before);
    for (int i = 0; i < g_history_len; i++) {
        if (g_history[i].id == nid && !g_history[i].read_flag) {
            g_history[i].read_flag = 1;
            changed = 1;
        }
    }
    if (changed) store_save();
    return g_active_len != before;
}

static int store_dismiss_all(void) {
    int cnt = g_active_len;
    for (int i = 0; i < g_active_len; i++) {
        for (int j = 0; j < g_history_len; j++) {
            if (g_history[j].id == g_active[i].id) g_history[j].read_flag = 1;
        }
    }
    g_active_len = 0;
    store_save();
    return cnt;
}

static int store_remove_history(int nid) {
    int before = g_history_len;
    remove_from_array(g_active, &g_active_len, nid);
    remove_from_array(g_history, &g_history_len, nid);
    if (g_history_len != before) {
        store_save();
        return 1;
    }
    return 0;
}

static void store_clear_history(void) {
    g_active_len = 0;
    g_history_len = 0;
    store_save();
}

static void store_mark_all_read(void) {
    int changed = 0;
    for (int i = 0; i < g_history_len; i++) {
        if (!g_history[i].read_flag) { g_history[i].read_flag = 1; changed = 1; }
    }
    if (changed) store_save();
}

static int store_set_dnd(int enabled) {
    g_dnd = enabled ? 1 : 0;
    if (g_dnd) {
        int keep = 0;
        for (int i = 0; i < g_active_len; i++) {
            if (strcmp(g_active[i].urgency, "critical") == 0) g_active[keep++] = g_active[i];
        }
        g_active_len = keep;
    }
    store_save();
    return g_dnd;
}

static void emit_dbus_closed(int nid, guint32 reason) {
    if (!g_dbus_conn || !g_dbus_reg_id) return;
    (void)g_dbus_connection_emit_signal(
        g_dbus_conn, NULL, "/org/freedesktop/Notifications", "org.freedesktop.Notifications",
        "NotificationClosed", g_variant_new("(uu)", (guint32)nid, reason), NULL
    );
}

/* ── CSS & Rendu des bandeaux ────────────────────────────────────────── */
static void apply_notify_css(void) {
    if (!g_css) return;
    const PkTheme *t = shelld_theme_get();
    int card_rad = t->rounded_mode ? 10 : MAX(2, t->border_radius);
    int pill_rad = t->rounded_mode ? 7 : MAX(2, t->border_radius);
    double card_op = fmax(0.60, fmin(0.86, t->opacity + 0.14));

    char css[2400];
    snprintf(css, sizeof(css),
        "window.pk-notify-win, window.pk-notify-win decoration { background-color: transparent; background-image: none; border: none; margin: 0px; box-shadow: none; }\n"
        ".pk-notify-stack { background-color: transparent; }\n"
        ".pk-notify-card { background-color: rgba(%d, %d, %d, %.2f); border: 1px solid rgba(%d, %d, %d, 0.14); border-left: 3px solid %s; border-radius: %dpx; padding: 10px 12px 9px 12px; color: %s; font-family: \"JetBrains Mono\", \"Fira Code\", monospace; }\n"
        ".pk-notify-card-low { border-color: rgba(%d, %d, %d, 0.10); border-left: 3px solid %s; }\n"
        ".pk-notify-card-critical { border-color: rgba(%d, %d, %d, 0.42); border-left: 3px solid %s; }\n"
        ".pk-notify-app { font-size: 9.5px; font-weight: bold; letter-spacing: 0.9px; color: %s; }\n"
        ".pk-notify-app-critical { color: %s; }\n"
        ".pk-notify-time { font-size: 9.5px; color: %s; }\n"
        ".pk-notify-summary { font-size: 12px; font-weight: bold; color: %s; }\n"
        ".pk-notify-body { font-size: 11px; color: %s; }\n"
        "button.pk-notify-close { background-image: none; background-color: transparent; color: %s; border: none; border-radius: %dpx; padding: 2px; min-height: 26px; min-width: 26px; font-size: 14px; box-shadow: none; text-shadow: none; }\n"
        "button.pk-notify-close:hover { color: #f8fafc; background-color: rgba(239, 68, 68, 0.78); }\n",
        t->panel_r, t->panel_g, t->panel_b, card_op,
        t->ac_r, t->ac_g, t->ac_b, t->accent, card_rad, t->fg,
        t->ac_r, t->ac_g, t->ac_b, t->muted,
        t->dn_r, t->dn_g, t->dn_b, t->danger,
        t->accent, t->danger, t->muted, t->fg, t->muted,
        t->muted, pill_rad
    );
    gtk_css_provider_load_from_data(g_css, css, -1, NULL);
}

static void sync_banners_ui(void);

static void stop_tick_timer(void) {
    if (g_tick_id) { g_source_remove(g_tick_id); g_tick_id = 0; }
}

static gboolean on_banner_tick(gpointer data) {
    (void)data;
    gint64 now = g_get_monotonic_time();
    int expired[NOTIFY_MAX_VISIBLE];
    int exp_n = 0;
    for (int i = 0; i < g_deadlines_len; i++) {
        BannerDeadline *d = &g_deadlines[i];
        if (d->duration_s <= 0.0) continue;
        if (d->paused) { d->last_us = now; continue; }
        d->elapsed_s += fmax(0.0, (double)(now - d->last_us) / 1000000.0);
        d->last_us = now;
        if (d->elapsed_s >= d->duration_s) {
            if (exp_n < NOTIFY_MAX_VISIBLE) expired[exp_n++] = d->id;
        } else if (d->progress_da) {
            gtk_widget_queue_draw(d->progress_da);
        }
    }
    if (exp_n > 0) {
        for (int i = 0; i < exp_n; i++) {
            (void)store_dismiss(expired[i]);
            emit_dbus_closed(expired[i], 1);
        }
        sync_banners_ui();
        shelld_bar_on_notify_changed();
        return (g_tick_id != 0) ? G_SOURCE_CONTINUE : G_SOURCE_REMOVE;
    }
    if (g_deadlines_len == 0) {
        g_tick_id = 0;
        return G_SOURCE_REMOVE;
    }
    return G_SOURCE_CONTINUE;
}

static gboolean on_progress_draw(GtkWidget *da, cairo_t *cr, gpointer data) {
    int nid = GPOINTER_TO_INT(data);
    BannerDeadline *meta = NULL;
    for (int i = 0; i < g_deadlines_len; i++) {
        if (g_deadlines[i].id == nid) { meta = &g_deadlines[i]; break; }
    }
    if (!meta || meta->duration_s <= 0.0) return FALSE;
    double w = (double)gtk_widget_get_allocated_width(da);
    double h = (double)gtk_widget_get_allocated_height(da);
    double frac = fmax(0.0, fmin(1.0, 1.0 - (meta->elapsed_s / meta->duration_s)));
    const PkTheme *t = shelld_theme_get();
    double r = t->ac_r / 255.0, g = t->ac_g / 255.0, b = t->ac_b / 255.0;
    if (strcmp(meta->urgency, "critical") == 0) { r = t->dn_r / 255.0; g = t->dn_g / 255.0; b = t->dn_b / 255.0; }
    else if (strcmp(meta->urgency, "low") == 0) { r = t->muted_r / 255.0; g = t->muted_g / 255.0; b = t->muted_b / 255.0; }
    cairo_set_line_cap(cr, CAIRO_LINE_CAP_ROUND);
    cairo_set_line_width(cr, fmax(2.0, h));
    double cy = h * 0.5, pad = fmax(1.0, h * 0.5), span = fmax(0.0, w - pad * 2.0);
    cairo_set_source_rgba(cr, r, g, b, 0.14);
    cairo_move_to(cr, pad, cy); cairo_line_to(cr, pad + span, cy); cairo_stroke(cr);
    if (frac > 0.005 && span > 1.0) {
        cairo_set_source_rgba(cr, r, g, b, 0.90);
        cairo_move_to(cr, pad, cy); cairo_line_to(cr, pad + span * frac, cy); cairo_stroke(cr);
    }
    return FALSE;
}

static void on_dismiss_one_btn(GtkButton *b, gpointer data) {
    (void)b;
    int nid = GPOINTER_TO_INT(data);
    if (store_dismiss(nid)) emit_dbus_closed(nid, 2);
    sync_banners_ui();
    shelld_bar_on_notify_changed();
}

static gboolean on_card_press(GtkWidget *w, GdkEventButton *ev, gpointer data) {
    (void)w;
    int nid = GPOINTER_TO_INT(data);
    if (ev->button == 3) {
        (void)store_dismiss_all();
    } else {
        if (store_dismiss(nid)) emit_dbus_closed(nid, 2);
    }
    sync_banners_ui();
    shelld_bar_on_notify_changed();
    return TRUE;
}

static gboolean on_card_enter(GtkWidget *w, GdkEventCrossing *ev, gpointer data) {
    (void)w; (void)ev;
    int nid = GPOINTER_TO_INT(data);
    for (int i = 0; i < g_deadlines_len; i++) {
        if (g_deadlines[i].id == nid) g_deadlines[i].paused = 1;
    }
    return FALSE;
}

static gboolean on_card_leave(GtkWidget *w, GdkEventCrossing *ev, gpointer data) {
    (void)w; (void)ev;
    int nid = GPOINTER_TO_INT(data);
    for (int i = 0; i < g_deadlines_len; i++) {
        if (g_deadlines[i].id == nid) {
            g_deadlines[i].paused = 0;
            g_deadlines[i].last_us = g_get_monotonic_time();
        }
    }
    return FALSE;
}

static gboolean on_notify_glyph_draw(GtkWidget *w_obj, cairo_t *cr, gpointer data) {
    int mode = GPOINTER_TO_INT(data); /* 0 = normal, 1 = critical, 2 = low, 3 = close */
    const PkTheme *t = shelld_theme_get();
    double w = fmax(10.0, (double)gtk_widget_get_allocated_width(w_obj));
    double h = fmax(10.0, (double)gtk_widget_get_allocated_height(w_obj));
    double cx = w * 0.5, cy = h * 0.5;
    cairo_set_line_cap(cr, CAIRO_LINE_CAP_ROUND);
    cairo_set_line_join(cr, CAIRO_LINE_JOIN_ROUND);
    if (mode == 3) {
        int hov = (gtk_style_context_get_state(gtk_widget_get_style_context(w_obj)) & GTK_STATE_FLAG_PRELIGHT) != 0;
        if (hov) cairo_set_source_rgba(cr, 0.97, 0.98, 0.99, 0.96);
        else cairo_set_source_rgba(cr, t->muted_r / 255.0, t->muted_g / 255.0, t->muted_b / 255.0, 0.88);
        cairo_set_line_width(cr, 1.15);
        double d = 3.2;
        cairo_move_to(cr, cx - d, cy - d); cairo_line_to(cr, cx + d, cy + d);
        cairo_move_to(cr, cx + d, cy - d); cairo_line_to(cr, cx - d, cy + d);
        cairo_stroke(cr);
        return FALSE;
    }
    if (mode == 1) {
        cairo_set_source_rgba(cr, t->dn_r / 255.0, t->dn_g / 255.0, t->dn_b / 255.0, 0.96);
        cairo_set_line_width(cr, 1.15);
        cairo_move_to(cr, cx, cy - 4.2);
        cairo_line_to(cr, cx + 4.3, cy + 3.4);
        cairo_line_to(cr, cx - 4.3, cy + 3.4);
        cairo_close_path(cr);
        cairo_stroke(cr);
        cairo_move_to(cr, cx, cy - 1.4); cairo_line_to(cr, cx, cy + 1.0); cairo_stroke(cr);
        cairo_arc(cr, cx, cy + 2.3, 0.55, 0.0, 2.0 * M_PI); cairo_fill(cr);
    } else if (mode == 2) {
        cairo_set_source_rgba(cr, t->muted_r / 255.0, t->muted_g / 255.0, t->muted_b / 255.0, 0.85);
        cairo_set_line_width(cr, 1.1);
        cairo_arc(cr, cx, cy, 2.8, 0.0, 2.0 * M_PI);
        cairo_stroke(cr);
    } else {
        cairo_set_source_rgba(cr, t->ac_r / 255.0, t->ac_g / 255.0, t->ac_b / 255.0, 0.94);
        cairo_set_line_width(cr, 1.1);
        cairo_move_to(cr, cx, cy - 4.0);
        cairo_line_to(cr, cx + 4.0, cy);
        cairo_line_to(cr, cx, cy + 4.0);
        cairo_line_to(cr, cx - 4.0, cy);
        cairo_close_path(cr);
        cairo_stroke(cr);
        cairo_arc(cr, cx, cy, 1.05, 0.0, 2.0 * M_PI);
        cairo_fill(cr);
    }
    return FALSE;
}

static void sync_banners_ui(void) {
    if (!g_win || !g_stack_box) return;
    BannerDeadline prev[NOTIFY_MAX_VISIBLE];
    int prev_len = g_deadlines_len;
    memcpy(prev, g_deadlines, sizeof(prev));
    g_deadlines_len = 0;

    GList *children = gtk_container_get_children(GTK_CONTAINER(g_stack_box));
    for (GList *l = children; l; l = l->next) gtk_container_remove(GTK_CONTAINER(g_stack_box), GTK_WIDGET(l->data));
    g_list_free(children);

    if (g_active_len == 0) {
        stop_tick_timer();
        gtk_widget_hide(g_win);
        shelld_trim_memory();
        return;
    }

    gint64 now_us = g_get_monotonic_time();
    int has_timed = 0;
    for (int i = 0; i < g_active_len; i++) {
        const NotifyItem *it = &g_active[i];
        BannerDeadline *d = &g_deadlines[g_deadlines_len++];
        memset(d, 0, sizeof(*d));
        d->id = it->id;
        d->duration_s = (it->timeout_ms > 0) ? ((double)it->timeout_ms / 1000.0) : 0.0;
        d->last_us = now_us;
        d->item_ts = it->timestamp;
        snprintf(d->urgency, sizeof(d->urgency), "%s", it->urgency);
        for (int p = 0; p < prev_len; p++) {
            if (prev[p].id == it->id && fabs(prev[p].item_ts - it->timestamp) < 0.001) {
                d->elapsed_s = prev[p].elapsed_s;
                d->paused = prev[p].paused;
                break;
            }
        }
        if (d->duration_s > 0.0) has_timed = 1;

        GtkWidget *eb = gtk_event_box_new();
        gtk_widget_add_events(eb, GDK_BUTTON_PRESS_MASK | GDK_ENTER_NOTIFY_MASK | GDK_LEAVE_NOTIFY_MASK);
        GtkWidget *card = gtk_box_new(GTK_ORIENTATION_VERTICAL, 4);
        gtk_widget_set_size_request(card, BANNER_WIDTH, -1);
        GtkStyleContext *ctx = gtk_widget_get_style_context(card);
        gtk_style_context_add_class(ctx, "pk-notify-card");
        if (strcmp(it->urgency, "critical") == 0) gtk_style_context_add_class(ctx, "pk-notify-card-critical");
        else if (strcmp(it->urgency, "low") == 0) gtk_style_context_add_class(ctx, "pk-notify-card-low");

        GtkWidget *hdr = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 6);
        int gmode = (strcmp(it->urgency, "critical") == 0) ? 1 : ((strcmp(it->urgency, "low") == 0) ? 2 : 0);
        GtkWidget *glyph_da = gtk_drawing_area_new();
        gtk_widget_set_size_request(glyph_da, 12, 12);
        gtk_widget_set_halign(glyph_da, GTK_ALIGN_CENTER);
        gtk_widget_set_valign(glyph_da, GTK_ALIGN_CENTER);
        g_signal_connect(glyph_da, "draw", G_CALLBACK(on_notify_glyph_draw), GINT_TO_POINTER(gmode));
        gtk_box_pack_start(GTK_BOX(hdr), glyph_da, FALSE, FALSE, 0);

        char app_up[120];
        size_t k = 0;
        for (; it->app_name[k] && k < sizeof(app_up) - 5; k++) app_up[k] = (char)toupper((unsigned char)it->app_name[k]);
        app_up[k] = '\0';
        GtkWidget *lbl_app = gtk_label_new(app_up);
        gtk_label_set_xalign(GTK_LABEL(lbl_app), 0.0f);
        gtk_label_set_ellipsize(GTK_LABEL(lbl_app), PANGO_ELLIPSIZE_END);
        gtk_style_context_add_class(gtk_widget_get_style_context(lbl_app), "pk-notify-app");
        if (strcmp(it->urgency, "critical") == 0) gtk_style_context_add_class(gtk_widget_get_style_context(lbl_app), "pk-notify-app-critical");
        gtk_box_pack_start(GTK_BOX(hdr), lbl_app, TRUE, TRUE, 0);

        time_t tt = (time_t)it->timestamp;
        struct tm *lt = localtime(&tt);
        char ts_buf[16];
        snprintf(ts_buf, sizeof(ts_buf), "%02d:%02d", lt ? lt->tm_hour : 0, lt ? lt->tm_min : 0);
        GtkWidget *lbl_t = gtk_label_new(ts_buf);
        gtk_style_context_add_class(gtk_widget_get_style_context(lbl_t), "pk-notify-time");
        gtk_box_pack_start(GTK_BOX(hdr), lbl_t, FALSE, FALSE, 0);

        GtkWidget *bx = gtk_button_new();
        GtkWidget *x_da = gtk_drawing_area_new();
        gtk_widget_set_size_request(x_da, 12, 12);
        gtk_widget_set_halign(x_da, GTK_ALIGN_CENTER);
        gtk_widget_set_valign(x_da, GTK_ALIGN_CENTER);
        g_signal_connect(x_da, "draw", G_CALLBACK(on_notify_glyph_draw), GINT_TO_POINTER(3));
        gtk_container_add(GTK_CONTAINER(bx), x_da);
        gtk_widget_set_can_focus(bx, FALSE);
        gtk_style_context_add_class(gtk_widget_get_style_context(bx), "pk-notify-close");
        g_signal_connect(bx, "clicked", G_CALLBACK(on_dismiss_one_btn), GINT_TO_POINTER(it->id));
        gtk_box_pack_start(GTK_BOX(hdr), bx, FALSE, FALSE, 0);
        gtk_box_pack_start(GTK_BOX(card), hdr, FALSE, FALSE, 0);

        GtkWidget *ls = gtk_label_new(it->summary);
        gtk_label_set_xalign(GTK_LABEL(ls), 0.0f);
        gtk_label_set_line_wrap(GTK_LABEL(ls), TRUE);
        gtk_label_set_line_wrap_mode(GTK_LABEL(ls), PANGO_WRAP_WORD_CHAR);
        gtk_label_set_max_width_chars(GTK_LABEL(ls), 38);
        gtk_style_context_add_class(gtk_widget_get_style_context(ls), "pk-notify-summary");
        gtk_box_pack_start(GTK_BOX(card), ls, FALSE, FALSE, 0);

        if (it->body[0]) {
            GtkWidget *lb = gtk_label_new(it->body);
            gtk_label_set_xalign(GTK_LABEL(lb), 0.0f);
            gtk_label_set_line_wrap(GTK_LABEL(lb), TRUE);
            gtk_label_set_line_wrap_mode(GTK_LABEL(lb), PANGO_WRAP_WORD_CHAR);
            gtk_label_set_max_width_chars(GTK_LABEL(lb), 44);
            gtk_style_context_add_class(gtk_widget_get_style_context(lb), "pk-notify-body");
            gtk_box_pack_start(GTK_BOX(card), lb, FALSE, FALSE, 0);
        }

        if (d->duration_s > 0.0) {
            GtkWidget *da = gtk_drawing_area_new();
            gtk_widget_set_size_request(da, -1, 3);
            g_signal_connect(da, "draw", G_CALLBACK(on_progress_draw), GINT_TO_POINTER(it->id));
            gtk_box_pack_start(GTK_BOX(card), da, FALSE, FALSE, 3);
            d->progress_da = da;
        }

        g_signal_connect(eb, "button-press-event", G_CALLBACK(on_card_press), GINT_TO_POINTER(it->id));
        g_signal_connect(eb, "enter-notify-event", G_CALLBACK(on_card_enter), GINT_TO_POINTER(it->id));
        g_signal_connect(eb, "leave-notify-event", G_CALLBACK(on_card_leave), GINT_TO_POINTER(it->id));
        gtk_container_add(GTK_CONTAINER(eb), card);
        gtk_box_pack_start(GTK_BOX(g_stack_box), eb, FALSE, FALSE, 0);
    }

    gtk_widget_show_all(g_win);
    gtk_window_resize(GTK_WINDOW(g_win), BANNER_WIDTH, 10);
    if (has_timed && !g_tick_id) g_tick_id = g_timeout_add(90, on_banner_tick, NULL);
    else if (!has_timed) stop_tick_timer();
}

static gboolean on_win_draw(GtkWidget *w, cairo_t *cr, gpointer data) {
    (void)w; (void)data;
    cairo_save(cr);
    cairo_set_operator(cr, CAIRO_OPERATOR_SOURCE);
    cairo_set_source_rgba(cr, 0, 0, 0, 0);
    cairo_paint(cr);
    cairo_restore(cr);
    return FALSE;
}

/* ── Centre de notifications éphémère à la demande ───────────────────── */
static void on_center_exited(GPid pid, gint status, gpointer data) {
    (void)status; (void)data;
    if (pid == g_center_pid) g_center_pid = 0;
    g_spawn_close_pid(pid);
}

static void close_center_window(void) {
    if (g_center_pid > 0) {
        (void)kill((pid_t)g_center_pid, SIGTERM);
    }
}

static void open_center_window(void) {
    if (g_center_pid > 0) return;
    if (getenv("PROJECT_K_DRY_RUN") && strcmp(getenv("PROJECT_K_DRY_RUN"), "1") == 0) return;
    store_mark_all_read();
    shelld_bar_on_notify_changed();
    char root[512], notify_py[600];
    shelld_resolve_project_root(root, sizeof(root));
    snprintf(notify_py, sizeof(notify_py), "%s/overlay-os/notify/pk-notify.py", root);
    if (access(notify_py, R_OK) != 0) return;
    char *argv[] = {"python3", notify_py, "--center-window", NULL};
    GPid pid = 0;
    GError *err = NULL;
    if (g_spawn_async(NULL, argv, NULL, G_SPAWN_SEARCH_PATH | G_SPAWN_DO_NOT_REAP_CHILD, NULL, NULL, &pid, &err)) {
        g_center_pid = pid;
        g_child_watch_add(pid, on_center_exited, NULL);
    } else if (err) {
        g_error_free(err);
    }
}

void shelld_notify_toggle_center(void) {
    if (g_center_pid > 0) close_center_window();
    else open_center_window();
}

void shelld_notify_on_workspace_changed(void) {
    if (g_center_pid > 0) close_center_window();
}

/* ── API publique / Bar ──────────────────────────────────────────────── */
void shelld_notify_get_status(int *out_dnd, int *out_unread, int *out_active, int *out_history) {
    if (out_dnd) *out_dnd = g_dnd;
    if (out_unread) *out_unread = store_unread_count();
    if (out_active) *out_active = g_active_len;
    if (out_history) *out_history = g_history_len;
}

int shelld_notify_toggle_dnd(void) {
    int nv = store_set_dnd(!g_dnd);
    sync_banners_ui();
    shelld_bar_on_notify_changed();
    return nv;
}

void shelld_notify_on_theme_changed(void) {
    apply_notify_css();
    if (g_win && gtk_widget_get_visible(g_win)) gtk_widget_queue_draw(g_win);
}

/* ── Serveur IPC JSON (`notify.sock`) ────────────────────────────────── */
static GString *build_snapshot_json(void) {
    GString *gs = g_string_new(NULL);
    g_string_append_printf(
        gs,
        "{\"ok\":true,\"dnd\":%s,\"active_count\":%d,\"unread_count\":%d,\"history_count\":%d,\"active\":[",
        g_dnd ? "true" : "false", g_active_len, store_unread_count(), g_history_len
    );
    for (int i = 0; i < g_active_len; i++) {
        if (i > 0) g_string_append_c(gs, ',');
        append_item_json(gs, &g_active[i]);
    }
    g_string_append(gs, "],\"history\":[");
    for (int i = 0; i < g_history_len; i++) {
        if (i > 0) g_string_append_c(gs, ',');
        append_item_json(gs, &g_history[i]);
    }
    g_string_append(gs, "]}\n");
    return gs;
}

static GString *handle_rpc_line(const char *req) {
    char action[64] = "status";
    (void)shelld_json_get_string(req, "action", action, sizeof(action));
    for (char *p = action; *p; p++) *p = (char)tolower((unsigned char)*p);

    GString *resp = g_string_new(NULL);
    if (strcmp(action, "status") == 0 || strcmp(action, "ping") == 0) {
        g_string_append_printf(
            resp,
            "{\"ok\":true,\"dnd\":%s,\"active_count\":%d,\"unread_count\":%d,\"history_count\":%d}\n",
            g_dnd ? "true" : "false", g_active_len, store_unread_count(), g_history_len
        );
        return resp;
    }
    if (strcmp(action, "notify") == 0) {
        char sum[256] = "Notification", body[1024] = "", app[96] = "Project_K", urg[32] = "normal";
        int t_ms = -1, rep_id = 0, transient = 0, shown = 0;
        (void)shelld_json_get_string(req, "summary", sum, sizeof(sum));
        (void)shelld_json_get_string(req, "body", body, sizeof(body));
        if (!shelld_json_get_string(req, "app_name", app, sizeof(app))) {
            (void)shelld_json_get_string(req, "app", app, sizeof(app));
        }
        if (!shelld_json_get_string(req, "urgency", urg, sizeof(urg))) {
            int ui = 1;
            if (shelld_json_get_int(req, "urgency", &ui)) snprintf(urg, sizeof(urg), "%d", ui);
        }
        if (!shelld_json_get_int(req, "timeout_ms", &t_ms)) {
            (void)shelld_json_get_int(req, "timeout", &t_ms);
        }
        (void)shelld_json_get_int(req, "replaces_id", &rep_id);
        (void)shelld_json_get_bool(req, "transient", &transient);
        int nid = store_push(sum, body, app, urg, t_ms, rep_id, transient, &shown);
        sync_banners_ui();
        shelld_bar_on_notify_changed();
        g_string_append_printf(resp, "{\"ok\":true,\"id\":%d,\"shown\":%s,\"dnd\":%s}\n",
                               nid, shown ? "true" : "false", g_dnd ? "true" : "false");
        return resp;
    }
    if (strcmp(action, "history") == 0) {
        g_string_free(resp, TRUE);
        return build_snapshot_json();
    }
    if (strcmp(action, "dismiss") == 0) {
        int nid = 0;
        (void)shelld_json_get_int(req, "id", &nid);
        int closed = store_dismiss(nid);
        if (closed) emit_dbus_closed(nid, 2);
        sync_banners_ui();
        shelld_bar_on_notify_changed();
        g_string_append_printf(resp, "{\"ok\":true,\"closed\":%s}\n", closed ? "true" : "false");
        return resp;
    }
    if (strcmp(action, "dismiss_all") == 0) {
        int cnt = store_dismiss_all();
        sync_banners_ui();
        shelld_bar_on_notify_changed();
        g_string_append_printf(resp, "{\"ok\":true,\"dismissed\":%d}\n", cnt);
        return resp;
    }
    if (strcmp(action, "remove_history") == 0) {
        int nid = 0;
        (void)shelld_json_get_int(req, "id", &nid);
        int rm = store_remove_history(nid);
        sync_banners_ui();
        shelld_bar_on_notify_changed();
        g_string_append_printf(resp, "{\"ok\":true,\"removed\":%s}\n", rm ? "true" : "false");
        return resp;
    }
    if (strcmp(action, "clear_history") == 0) {
        store_clear_history();
        sync_banners_ui();
        shelld_bar_on_notify_changed();
        g_string_append(resp, "{\"ok\":true}\n");
        return resp;
    }
    if (strcmp(action, "mark_all_read") == 0) {
        store_mark_all_read();
        shelld_bar_on_notify_changed();
        g_string_append(resp, "{\"ok\":true}\n");
        return resp;
    }
    if (strcmp(action, "get_dnd") == 0) {
        g_string_append_printf(resp, "{\"ok\":true,\"dnd\":%s}\n", g_dnd ? "true" : "false");
        return resp;
    }
    if (strcmp(action, "set_dnd") == 0) {
        int en = 0;
        (void)shelld_json_get_bool(req, "enabled", &en);
        int d = store_set_dnd(en);
        sync_banners_ui();
        shelld_bar_on_notify_changed();
        g_string_append_printf(resp, "{\"ok\":true,\"dnd\":%s}\n", d ? "true" : "false");
        return resp;
    }
    if (strcmp(action, "toggle_dnd") == 0) {
        int d = shelld_notify_toggle_dnd();
        g_string_append_printf(resp, "{\"ok\":true,\"dnd\":%s}\n", d ? "true" : "false");
        return resp;
    }
    if (strcmp(action, "toggle_center") == 0) {
        shelld_notify_toggle_center();
        g_string_append(resp, "{\"ok\":true}\n");
        return resp;
    }
    if (strcmp(action, "show_center") == 0) {
        open_center_window();
        g_string_append(resp, "{\"ok\":true}\n");
        return resp;
    }
    if (strcmp(action, "hide_center") == 0) {
        close_center_window();
        g_string_append(resp, "{\"ok\":true}\n");
        return resp;
    }
    g_string_append_printf(resp, "{\"ok\":false,\"error\":\"action inconnue: %s\"}\n", action);
    return resp;
}

static int peer_uid_ok(int cfd) {
    struct ucred cred;
    socklen_t len = sizeof(cred);
    if (getsockopt(cfd, SOL_SOCKET, SO_PEERCRED, &cred, &len) == 0) {
        return cred.uid == getuid();
    }
    return 1;
}

static gboolean on_ipc_accept(GIOChannel *src, GIOCondition cond, gpointer data) {
    (void)src; (void)data;
    if (cond & (G_IO_HUP | G_IO_ERR)) return G_SOURCE_REMOVE;
    for (;;) {
        int cfd = accept(g_ipc_fd, NULL, NULL);
        if (cfd < 0) break;
        if (!peer_uid_ok(cfd)) { close(cfd); continue; }
        struct timeval tv = {0, 200000};
        setsockopt(cfd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
        char buf[4096];
        ssize_t total = 0, n;
        while (total < (ssize_t)sizeof(buf) - 1 && (n = read(cfd, buf + total, (size_t)((ssize_t)sizeof(buf) - 1 - total))) > 0) {
            total += n;
            if (memchr(buf, '\n', (size_t)total)) break;
        }
        if (total > 0) {
            buf[total] = '\0';
            char *nl = strchr(buf, '\n');
            if (nl) *nl = '\0';
            GString *resp = handle_rpc_line(buf);
            (void)!write(cfd, resp->str, resp->len);
            g_string_free(resp, TRUE);
        }
        close(cfd);
    }
    return G_SOURCE_CONTINUE;
}

/* ── GDBus `org.freedesktop.Notifications` ───────────────────────────── */
static void on_dbus_method(GDBusConnection *conn, const gchar *sender, const gchar *obj_path,
                           const gchar *iface, const gchar *method, GVariant *params,
                           GDBusMethodInvocation *inv, gpointer data) {
    (void)conn; (void)sender; (void)obj_path; (void)iface; (void)data;
    if (strcmp(method, "GetCapabilities") == 0) {
        GVariantBuilder b;
        g_variant_builder_init(&b, G_VARIANT_TYPE("as"));
        g_variant_builder_add(&b, "s", "body");
        g_variant_builder_add(&b, "s", "body-markup");
        g_variant_builder_add(&b, "s", "persistence");
        g_variant_builder_add(&b, "s", "actions");
        g_dbus_method_invocation_return_value(inv, g_variant_new("(as)", &b));
        return;
    }
    if (strcmp(method, "GetServerInformation") == 0) {
        g_dbus_method_invocation_return_value(
            inv, g_variant_new("(ssss)", "Project_K Notify", "Project_K", "1.0", "1.2")
        );
        return;
    }
    if (strcmp(method, "Notify") == 0) {
        const gchar *app = NULL, *icon = NULL, *sum = NULL, *body = NULL;
        guint32 rep_id = 0;
        gint32 exp_ms = -1;
        GVariant *actions = NULL, *hints = NULL;
        g_variant_get(params, "(&su&s&s&s@as@a{sv}i)", &app, &rep_id, &icon, &sum, &body, &actions, &hints, &exp_ms);
        const char *urg_str = "normal";
        int transient = 0;
        if (hints) {
            GVariant *uv = g_variant_lookup_value(hints, "urgency", G_VARIANT_TYPE_BYTE);
            if (uv) {
                guchar ub = g_variant_get_byte(uv);
                if (ub == 0) urg_str = "low";
                else if (ub >= 2) urg_str = "critical";
                g_variant_unref(uv);
            }
            GVariant *tv = g_variant_lookup_value(hints, "transient", G_VARIANT_TYPE_BOOLEAN);
            if (tv) {
                transient = g_variant_get_boolean(tv) ? 1 : 0;
                g_variant_unref(tv);
            }
            GVariant *sv = g_variant_lookup_value(hints, "x-canonical-private-synchronous", G_VARIANT_TYPE_STRING);
            if (sv) {
                const gchar *skey = g_variant_get_string(sv, NULL);
                if (skey && *skey) {
                    guint32 h = 5381;
                    for (const gchar *q = skey; *q; q++) h = ((h << 5) + h) + (guint32)(unsigned char)(*q);
                    rep_id = (guint32)(9100 + (h % 800));
                    transient = 1;
                }
                g_variant_unref(sv);
            }
            g_variant_unref(hints);
        }
        if (actions) g_variant_unref(actions);
        int shown = 0;
        int nid = store_push(sum, body, app, urg_str, (int)exp_ms, (int)rep_id, transient, &shown);
        sync_banners_ui();
        shelld_bar_on_notify_changed();
        g_dbus_method_invocation_return_value(inv, g_variant_new("(u)", (guint32)nid));
        return;
    }
    if (strcmp(method, "CloseNotification") == 0) {
        guint32 nid = 0;
        g_variant_get(params, "(u)", &nid);
        if (nid > 0 && store_dismiss((int)nid)) {
            emit_dbus_closed((int)nid, 3);
            sync_banners_ui();
            shelld_bar_on_notify_changed();
        }
        g_dbus_method_invocation_return_value(inv, NULL);
        return;
    }
    g_dbus_method_invocation_return_value(inv, NULL);
}

static const GDBusInterfaceVTable g_dbus_vtable = {on_dbus_method, NULL, NULL, {0}};

static void on_bus_acquired(GDBusConnection *conn, const gchar *name, gpointer data) {
    (void)name; (void)data;
    g_dbus_conn = conn;
    if (!g_dbus_node || !g_dbus_node->interfaces || !g_dbus_node->interfaces[0]) return;
    GError *err = NULL;
    g_dbus_reg_id = g_dbus_connection_register_object(
        conn, "/org/freedesktop/Notifications", g_dbus_node->interfaces[0],
        &g_dbus_vtable, NULL, NULL, &err
    );
    if (err) { g_error_free(err); g_dbus_reg_id = 0; }
}

int shelld_notify_init(void) {
    store_load();
    g_css = gtk_css_provider_new();

    g_win = gtk_window_new(GTK_WINDOW_TOPLEVEL);
    gtk_window_set_title(GTK_WINDOW(g_win), "PROJECT_K // NOTIFY");
    gtk_window_set_decorated(GTK_WINDOW(g_win), FALSE);
    gtk_window_set_keep_above(GTK_WINDOW(g_win), TRUE);
    gtk_window_set_skip_taskbar_hint(GTK_WINDOW(g_win), TRUE);
    gtk_window_set_skip_pager_hint(GTK_WINDOW(g_win), TRUE);
    gtk_window_set_accept_focus(GTK_WINDOW(g_win), FALSE);
    gtk_window_set_resizable(GTK_WINDOW(g_win), FALSE);
    gtk_window_set_default_size(GTK_WINDOW(g_win), BANNER_WIDTH, 10);
    gtk_widget_set_app_paintable(g_win, TRUE);
    gtk_style_context_add_class(gtk_widget_get_style_context(g_win), "pk-notify-win");

    GdkScreen *scr = gtk_widget_get_screen(g_win);
    if (scr) {
        if (gdk_screen_is_composited(scr)) {
            GdkVisual *vis = gdk_screen_get_rgba_visual(scr);
            if (vis) gtk_widget_set_visual(g_win, vis);
        }
        gtk_style_context_add_provider_for_screen(
            scr, GTK_STYLE_PROVIDER(g_css), GTK_STYLE_PROVIDER_PRIORITY_APPLICATION + 4
        );
    }

    gtk_layer_init_for_window(GTK_WINDOW(g_win));
    gtk_layer_set_layer(GTK_WINDOW(g_win), GTK_LAYER_SHELL_LAYER_OVERLAY);
    gtk_layer_set_namespace(GTK_WINDOW(g_win), "pk-notify");
    gtk_layer_set_anchor(GTK_WINDOW(g_win), GTK_LAYER_SHELL_EDGE_TOP, TRUE);
    gtk_layer_set_anchor(GTK_WINDOW(g_win), GTK_LAYER_SHELL_EDGE_RIGHT, TRUE);
    gtk_layer_set_margin(GTK_WINDOW(g_win), GTK_LAYER_SHELL_EDGE_TOP, 44);
    gtk_layer_set_margin(GTK_WINDOW(g_win), GTK_LAYER_SHELL_EDGE_RIGHT, 14);
    gtk_layer_set_exclusive_zone(GTK_WINDOW(g_win), 0);
    gtk_layer_set_keyboard_mode(GTK_WINDOW(g_win), GTK_LAYER_SHELL_KEYBOARD_MODE_NONE);

    g_stack_box = gtk_box_new(GTK_ORIENTATION_VERTICAL, 8);
    gtk_style_context_add_class(gtk_widget_get_style_context(g_stack_box), "pk-notify-stack");
    gtk_widget_set_size_request(g_stack_box, BANNER_WIDTH, -1);
    gtk_container_add(GTK_CONTAINER(g_win), g_stack_box);
    g_signal_connect(g_win, "draw", G_CALLBACK(on_win_draw), NULL);

    apply_notify_css();

    g_ipc_fd = shelld_setup_unix_server("PROJECT_K_NOTIFY_SOCK", "notify.sock", g_ipc_sock_path, sizeof(g_ipc_sock_path));
    if (g_ipc_fd >= 0) {
        GIOChannel *ch = g_io_channel_unix_new(g_ipc_fd);
        g_ipc_watch = g_io_add_watch(ch, G_IO_IN | G_IO_HUP | G_IO_ERR, on_ipc_accept, NULL);
        g_io_channel_unref(ch);
    }

    if (!getenv("PROJECT_K_DRY_RUN") || strcmp(getenv("PROJECT_K_DRY_RUN"), "1") != 0) {
        g_dbus_node = g_dbus_node_info_new_for_xml(NOTIFY_XML, NULL);
        g_dbus_owner_id = g_bus_own_name(
            G_BUS_TYPE_SESSION,
            "org.freedesktop.Notifications",
            G_BUS_NAME_OWNER_FLAGS_ALLOW_REPLACEMENT | G_BUS_NAME_OWNER_FLAGS_REPLACE,
            on_bus_acquired, NULL, NULL, NULL, NULL
        );
    }
    return 0;
}

void shelld_notify_cleanup(void) {
    stop_tick_timer();
    close_center_window();
    if (g_dbus_conn && g_dbus_reg_id) {
        g_dbus_connection_unregister_object(g_dbus_conn, g_dbus_reg_id);
        g_dbus_reg_id = 0;
    }
    if (g_dbus_owner_id) {
        g_bus_unown_name(g_dbus_owner_id);
        g_dbus_owner_id = 0;
    }
    if (g_dbus_node) { g_dbus_node_info_unref(g_dbus_node); g_dbus_node = NULL; }
    if (g_ipc_watch) { g_source_remove(g_ipc_watch); g_ipc_watch = 0; }
    if (g_ipc_fd >= 0) { close(g_ipc_fd); g_ipc_fd = -1; }
    if (g_ipc_sock_path[0]) { unlink(g_ipc_sock_path); g_ipc_sock_path[0] = '\0'; }
    if (g_win) { gtk_widget_destroy(g_win); g_win = NULL; g_stack_box = NULL; }
    if (g_css) { g_object_unref(g_css); g_css = NULL; }
}

int shelld_notify_self_test(void) {
    g_history_len = 0; g_active_len = 0; g_next_id = 0; g_dnd = 0;
    int shown = 0;
    setenv("PROJECT_K_DRY_RUN", "1", 1);
    int id = store_push("Test", "Body", "App", "normal", 4000, 0, 0, &shown);
    if (id != 1 || !shown || g_history_len != 1 || store_unread_count() != 1) return 1;
    GString *r = handle_rpc_line("{\"action\":\"status\"}");
    int ok = (strstr(r->str, "\"unread_count\":1") != NULL);
    g_string_free(r, TRUE);
    if (!ok) return 2;
    for (int k = 0; k < 5; k++) {
        int oid = store_push("VOLUME", "10%", "Project_K HW", "normal", 1400, 9001, 1, &shown);
        if (oid != 9001) return 4;
    }
    if (g_active_len != 2 || g_history_len != 1 || store_unread_count() != 1) return 5;
    store_clear_history();
    for (int k = 0; k < 5; k++) {
        (void)store_push("VOLUME", "20%", "Project_K HW", "normal", 1400, 9001, 1, &shown);
    }
    if (g_active_len != 1 || g_history_len != 0 || store_unread_count() != 0) return 6;
    store_clear_history();
    (void)store_set_dnd(1);
    (void)store_push("Muted", "x", "App", "normal", 1000, 0, 0, &shown);
    if (shown) return 3;
    store_clear_history();
    return 0;
}
