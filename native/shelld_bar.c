/*
 * Project_K — Module Barre Supérieure 3 Zones de `pk-shelld` (`native/shelld_bar.c`).
 * - Pilules flottantes / solides, horloge verrouillée géométriquement au centre (`set_center_widget`).
 * - 7 icônes vectorielles Cairo hairline exactes (RAM, Net, Vol + onde 7 barres, Bat, Notif, Menu, Power).
 * - Bureaux dynamiques + mini gestionnaire des fenêtres du bureau actif + `◈ 3D`.
 * - Repli strictement en vrai plein écran (`fullscreen & 2 != 0`) -> 4 px transparent + survol `INFERIOR` filtré.
 * - Zéro fork pour `/proc/meminfo`, `/sys/class/power_supply`, `wall.sock` et `notify.sock`.
 */
#include "shelld.h"

#include <ctype.h>
#include <dirent.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#define BAR_COLLAPSED_H 4
#define BAR_EXPANDED_H 40
#define MAX_WS_BTNS 24
#define MAX_TASKS 8

static const char *FR_DAYS[7] = {"DIM", "LUN", "MAR", "MER", "JEU", "VEN", "SAM"};
static const char *FR_MONTHS[12] = {"JAN", "FÉV", "MAR", "AVR", "MAI", "JUIN", "JUIL", "AOÛ", "SEP", "OCT", "NOV", "DÉC"};

typedef struct {
    char kind[16];
    double value;
    char mode[16]; /* "wifi" | "lan" | "off" */
    int muted;
    int charging;
    GtkWidget *da;
} BarIcon;

typedef struct {
    char address[64];
    char label[128];
    int minimized;
    int active;
} TaskItem;

typedef struct {
    int ram_pct;
    int vol_pct;
    int vol_muted;
    char net_mode[16];
    char net_label[64];
    int playing;
    char media_title[128];
    char media_player[64];
} TelemetryResult;

static GtkWidget *g_win = NULL;
static GtkWidget *g_root = NULL;
static GtkWidget *g_inner = NULL;
static GtkCssProvider *g_css = NULL;

static GtkWidget *g_ws_group = NULL;
static GtkWidget *g_ws_badge = NULL;
static GtkWidget *g_ws_btns[MAX_WS_BTNS];
static int g_ws_btn_ids[MAX_WS_BTNS];
static int g_ws_btn_count = 0;
static int g_ws_compact = 0;
static int g_active_ws = 1;
static int g_pop_ws[MAX_WS_BTNS];
static int g_pop_ws_len = 1;

static GtkWidget *g_tasks_box = NULL;
static TaskItem g_last_tasks[MAX_TASKS];
static int g_last_tasks_len = 0;

static GtkWidget *g_lbl_clock = NULL;
static GtkWidget *g_lbl_ram = NULL;
static GtkWidget *g_btn_ram = NULL;
static GtkWidget *g_btn_wifi = NULL;
static GtkWidget *g_lbl_vol = NULL;
static GtkWidget *g_btn_vol = NULL;
static GtkWidget *g_bat_box = NULL;
static GtkWidget *g_lbl_bat = NULL;
static GtkWidget *g_btn_notif = NULL;
static GtkWidget *g_notif_inner = NULL;
static GtkWidget *g_lbl_notif = NULL;

static GtkWidget *g_wave_da = NULL;
static int g_wave_playing = 0;
static double g_wave_phase = 0.0;
static double g_wave_bars[7] = {0.22, 0.22, 0.22, 0.22, 0.22, 0.22, 0.22};
static guint g_wave_anim_id = 0;
static char g_active_player[64] = {0};

static BarIcon g_ico_ram, g_ico_net, g_ico_vol, g_ico_bat, g_ico_notif, g_ico_menu, g_ico_power;

static gboolean g_expanded = TRUE;
static gboolean g_fullscreen = FALSE;
static guint g_collapse_timer = 0;
static guint g_task_sync_id = 0;
static guint g_tick_id = 0;
static int g_tick_idx = 0;
static volatile gint g_bg_busy = 0;
static int g_mon_w = 1440;
static char g_last_applied_pos[16] = "top";

static void format_clock_fr(char *out, size_t cap, const struct tm *lt_in) {
    struct tm lt_buf;
    const struct tm *lt = lt_in;
    if (!lt) {
        time_t now = time(NULL);
        localtime_r(&now, &lt_buf);
        lt = &lt_buf;
    }
    snprintf(out, cap, "◈  %s %02d %s  ·  %02d:%02d:%02d",
             FR_DAYS[lt->tm_wday % 7], lt->tm_mday, FR_MONTHS[lt->tm_mon % 12],
             lt->tm_hour, lt->tm_min, lt->tm_sec);
}

static int parse_hypr_ws_event(const char *line) {
    if (!line) return -1;
    const char *sep = strstr(line, ">>");
    if (!sep) return -1;
    size_t elen = (size_t)(sep - line);
    const char *pay = sep + 2;
    const char *ws_s = NULL;
    if ((elen == 9 && strncmp(line, "workspace", 9) == 0) ||
        (elen == 11 && strncmp(line, "workspacev2", 11) == 0)) {
        ws_s = pay;
    } else if ((elen == 10 && strncmp(line, "focusedmon", 10) == 0) ||
               (elen == 12 && strncmp(line, "focusedmonv2", 12) == 0)) {
        const char *c = strchr(pay, ',');
        if (c) ws_s = c + 1;
    } else {
        return -1;
    }
    if (!ws_s) return -1;
    int v = (int)strtol(ws_s, NULL, 10);
    return (v > 0) ? v : -1;
}

static int is_true_fullscreen_mode(int val) {
    return (val & 2) != 0;
}

static int read_ram_percent_c(void) {
    FILE *fp = fopen("/proc/meminfo", "r");
    if (!fp) return 0;
    long long tot = 0, memfree = 0, buffers = 0, cached = 0, srecl = 0;
    char line[128];
    while (fgets(line, sizeof(line), fp)) {
        if (strncmp(line, "MemTotal:", 9) == 0) sscanf(line + 9, "%lld", &tot);
        else if (strncmp(line, "MemFree:", 8) == 0) sscanf(line + 8, "%lld", &memfree);
        else if (strncmp(line, "Buffers:", 8) == 0) sscanf(line + 8, "%lld", &buffers);
        else if (strncmp(line, "Cached:", 7) == 0) sscanf(line + 7, "%lld", &cached);
        else if (strncmp(line, "SReclaimable:", 13) == 0) sscanf(line + 13, "%lld", &srecl);
    }
    fclose(fp);
    if (tot <= 0) return 0;
    long long used = tot - memfree - buffers - cached - srecl;
    if (used < 0) used = 0;
    int pct = (int)llround(((double)used / (double)tot) * 100.0);
    return CLAMP(pct, 0, 100);
}

static void read_battery_c(int *present, int *pct, char *status, size_t status_cap) {
    *present = 0;
    *pct = 100;
    snprintf(status, status_cap, "AC");
    DIR *d = opendir("/sys/class/power_supply");
    if (!d) return;
    struct dirent *ent;
    while ((ent = readdir(d)) != NULL) {
        if (ent->d_name[0] == '.') continue;
        char cap_p[300], st_p[300], buf[64];
        snprintf(cap_p, sizeof(cap_p), "/sys/class/power_supply/%s/capacity", ent->d_name);
        if (shelld_read_file_text(cap_p, buf, sizeof(buf)) > 0) {
            *present = 1;
            *pct = CLAMP((int)strtol(buf, NULL, 10), 0, 100);
            snprintf(st_p, sizeof(st_p), "/sys/class/power_supply/%s/status", ent->d_name);
            if (shelld_read_file_text(st_p, buf, sizeof(buf)) > 0) {
                size_t n = strlen(buf);
                while (n > 0 && isspace((unsigned char)buf[n - 1])) buf[--n] = '\0';
                snprintf(status, status_cap, "%s", buf);
            }
            break;
        }
    }
    closedir(d);
}

static void run_cmd_capture(const char *cmd, char *out, size_t cap) {
    out[0] = '\0';
    FILE *fp = popen(cmd, "r");
    if (!fp) return;
    size_t n = fread(out, 1, cap - 1, fp);
    out[n] = '\0';
    pclose(fp);
}

static void query_volume_c(int *pct, int *muted) {
    *pct = 70;
    *muted = 0;
    char out[256];
    run_cmd_capture("wpctl get-volume @DEFAULT_AUDIO_SINK@ 2>/dev/null", out, sizeof(out));
    if (strstr(out, "Volume:") != NULL) {
        const char *sp = strchr(out, ':');
        if (sp) {
            double v = g_ascii_strtod(sp + 1, NULL);
            *pct = CLAMP((int)llround(v * 100.0), 0, 150);
            *muted = (strstr(out, "[MUTED]") != NULL);
            return;
        }
    }
    run_cmd_capture("pactl get-sink-volume @DEFAULT_SINK@ 2>/dev/null", out, sizeof(out));
    const char *pc = strchr(out, '%');
    if (pc) {
        const char *st = pc;
        while (st > out && isdigit((unsigned char)*(st - 1))) st--;
        *pct = CLAMP((int)strtol(st, NULL, 10), 0, 150);
        run_cmd_capture("pactl get-sink-mute @DEFAULT_SINK@ 2>/dev/null", out, sizeof(out));
        *muted = (strstr(out, "yes") != NULL);
    }
}

static void query_net_c(char *mode, size_t mode_cap, char *lbl, size_t lbl_cap) {
    snprintf(mode, mode_cap, "off");
    snprintf(lbl, lbl_cap, "OFF");
    char out[256];
    run_cmd_capture("nmcli -t -f ACTIVE,SSID dev wifi 2>/dev/null | grep -E '^(yes|oui):' | head -n1", out, sizeof(out));
    if (out[0]) {
        const char *col = strchr(out, ':');
        if (col && *(col + 1)) {
            char tmp[64];
            snprintf(tmp, sizeof(tmp), "%.63s", col + 1);
            size_t n = strlen(tmp);
            while (n > 0 && isspace((unsigned char)tmp[n - 1])) tmp[--n] = '\0';
            if (tmp[0]) {
                snprintf(mode, mode_cap, "wifi");
                snprintf(lbl, lbl_cap, "%s", tmp);
                return;
            }
        }
    }
    DIR *d = opendir("/sys/class/net");
    if (d) {
        struct dirent *ent;
        while ((ent = readdir(d)) != NULL) {
            if (ent->d_name[0] == '.' || strcmp(ent->d_name, "lo") == 0) continue;
            char op_p[300], buf[32];
            snprintf(op_p, sizeof(op_p), "/sys/class/net/%s/operstate", ent->d_name);
            if (shelld_read_file_text(op_p, buf, sizeof(buf)) > 0 && strncmp(buf, "up", 2) == 0) {
                snprintf(mode, mode_cap, "lan");
                snprintf(lbl, lbl_cap, "LAN (%.56s)", ent->d_name);
                break;
            }
        }
        closedir(d);
    }
}

static void query_media_c(int *playing, char *title, size_t t_cap, char *player, size_t p_cap) {
    *playing = 0;
    title[0] = '\0';
    player[0] = '\0';
    if (!shelld_bar_cfg_get()->show_music_visualizer) return;
    char out[1024];
    run_cmd_capture(
        "playerctl -a metadata --format '{{playerName}}||{{status}}||{{artist}}||{{title}}' 2>/dev/null",
        out, sizeof(out)
    );
    char *line = out;
    while (line && *line) {
        char *nl = strchr(line, '\n');
        if (nl) *nl = '\0';
        char *p1 = strstr(line, "||");
        char *p2 = p1 ? strstr(p1 + 2, "||") : NULL;
        char *p3 = p2 ? strstr(p2 + 2, "||") : NULL;
        if (p1 && p2 && p3) {
            *p1 = '\0'; *p2 = '\0'; *p3 = '\0';
            if (strcmp(p1 + 2, "Playing") == 0) {
                *playing = 1;
                snprintf(player, p_cap, "%s", line);
                const char *art_s = p2 + 2;
                const char *ttl = p3 + 2;
                if (*art_s && *ttl) snprintf(title, t_cap, "%s · %s", art_s, ttl);
                else snprintf(title, t_cap, "%s", *ttl ? ttl : (*art_s ? art_s : line));
                return;
            }
        }
        line = nl ? (nl + 1) : NULL;
    }
}

/* ── Dessin vectoriel Cairo des 7 icônes hairline ────────────────────── */
static gboolean on_bar_icon_draw(GtkWidget *w_obj, cairo_t *cr, gpointer data) {
    BarIcon *ic = (BarIcon *)data;
    const PkTheme *t = shelld_theme_get();
    double ar = t->ac_r / 255.0, ag = t->ac_g / 255.0, ab = t->ac_b / 255.0;
    double fr = t->fg_r / 255.0, fg = t->fg_g / 255.0, fb = t->fg_b / 255.0;
    double w = fmax(12.0, (double)gtk_widget_get_allocated_width(w_obj));
    double h = fmax(10.0, (double)gtk_widget_get_allocated_height(w_obj));
    double cx = w * 0.5, cy = h * 0.5;
    int hovered = (gtk_style_context_get_state(gtk_widget_get_style_context(w_obj)) & GTK_STATE_FLAG_PRELIGHT) != 0;

    cairo_set_line_cap(cr, CAIRO_LINE_CAP_ROUND);
    cairo_set_line_join(cr, CAIRO_LINE_JOIN_ROUND);

    if (strcmp(ic->kind, "menu") == 0) {
        cairo_set_source_rgba(cr, hovered ? ar : fr, hovered ? ag : fg, hovered ? ab : fb, hovered ? 0.96 : 0.82);
        cairo_set_line_width(cr, 1.08);
        cairo_set_line_cap(cr, CAIRO_LINE_CAP_BUTT);
        double dys[3] = {-3.3, 0.0, 3.3};
        for (int i = 0; i < 3; i++) {
            double y = round(cy + dys[i]) + 0.5;
            cairo_move_to(cr, cx - 5.0, y);
            cairo_line_to(cr, cx + 5.0, y);
        }
        cairo_stroke(cr);
        return FALSE;
    }
    if (strcmp(ic->kind, "power") == 0) {
        if (hovered) cairo_set_source_rgba(cr, 0.94, 0.27, 0.27, 0.96);
        else cairo_set_source_rgba(cr, fr, fg, fb, 0.82);
        cairo_set_line_width(cr, 1.1);
        cairo_new_sub_path(cr);
        cairo_arc(cr, cx, cy + 0.5, 4.3, -0.28 * M_PI, 1.28 * M_PI);
        cairo_stroke(cr);
        cairo_move_to(cr, cx, cy - 5.1);
        cairo_line_to(cr, cx, cy - 0.6);
        cairo_stroke(cr);
        return FALSE;
    }
    if (strcmp(ic->kind, "notif") == 0) {
        if (ic->muted) cairo_set_source_rgba(cr, fr, fg, fb, 0.42);
        else if (ic->value > 0 || hovered) cairo_set_source_rgba(cr, ar, ag, ab, 0.95);
        else cairo_set_source_rgba(cr, fr, fg, fb, 0.82);
        cairo_set_line_width(cr, 1.05);
        cairo_arc(cr, cx, cy - 1.1, 3.2, M_PI, 0.0);
        cairo_line_to(cr, cx + 4.3, cy + 2.5);
        cairo_line_to(cr, cx - 4.3, cy + 2.5);
        cairo_close_path(cr);
        cairo_stroke(cr);
        cairo_arc(cr, cx, cy + 3.6, 1.0, 0.0, M_PI);
        cairo_stroke(cr);
        if (ic->muted) {
            cairo_set_source_rgba(cr, fr, fg, fb, 0.62);
            cairo_move_to(cr, cx - 4.4, cy - 4.0);
            cairo_line_to(cr, cx + 4.4, cy + 4.2);
            cairo_stroke(cr);
        } else if (ic->value > 0) {
            cairo_set_source_rgba(cr, ar, ag, ab, 1.0);
            cairo_arc(cr, cx + 3.8, cy - 3.4, 1.65, 0.0, 2.0 * M_PI);
            cairo_fill(cr);
        }
        return FALSE;
    }
    if (strcmp(ic->kind, "ram") == 0) {
        double bw = 11.0, bh = 6.4;
        double bx = round(cx - bw * 0.5) + 0.5, by = round(cy - bh * 0.5) + 0.5;
        cairo_set_source_rgba(cr, fr, fg, fb, 0.44);
        cairo_set_line_width(cr, 0.95);
        for (int i = 0; i < 3; i++) {
            double px = round(bx + 2.2 + i * 3.1) + 0.5;
            cairo_move_to(cr, px, by - 1.8); cairo_line_to(cr, px, by);
            cairo_move_to(cr, px, by + bh); cairo_line_to(cr, px, by + bh + 1.8);
        }
        cairo_stroke(cr);
        cairo_set_source_rgba(cr, fr, fg, fb, 0.80);
        cairo_set_line_width(cr, 1.0);
        cairo_rectangle(cr, bx, by, bw, bh);
        cairo_stroke(cr);
        double fw = fmax(1.0, (bw - 3.0) * (CLAMP(ic->value, 0.0, 100.0) / 100.0));
        cairo_set_source_rgba(cr, ar, ag, ab, 0.88);
        cairo_rectangle(cr, bx + 1.5, by + 1.5, fw, bh - 3.0);
        cairo_fill(cr);
        return FALSE;
    }
    if (strcmp(ic->kind, "net") == 0) {
        if (strcmp(ic->mode, "off") == 0) {
            cairo_set_source_rgba(cr, fr, fg, fb, 0.36);
            cairo_set_line_width(cr, 1.05);
            cairo_move_to(cr, cx - 4.2, cy - 3.5); cairo_line_to(cr, cx + 4.2, cy + 3.5);
            cairo_move_to(cr, cx + 4.2, cy - 3.5); cairo_line_to(cr, cx - 4.2, cy + 3.5);
            cairo_stroke(cr);
            return FALSE;
        }
        cairo_set_source_rgba(cr, hovered ? ar : fr, hovered ? ag : fg, hovered ? ab : fb, hovered ? 0.94 : 0.84);
        if (strcmp(ic->mode, "wifi") == 0) {
            cairo_set_line_width(cr, 1.08);
            double wy = cy + 4.0;
            double rads[3] = {3.0, 5.6, 8.2};
            for (int i = 0; i < 3; i++) {
                cairo_new_sub_path(cr);
                cairo_arc(cr, cx, wy, rads[i], -M_PI * 0.78, -M_PI * 0.22);
            }
            cairo_stroke(cr);
            cairo_arc(cr, cx, wy - 0.5, 1.05, 0.0, 2.0 * M_PI);
            cairo_fill(cr);
            return FALSE;
        }
        cairo_set_line_width(cr, 1.0);
        cairo_rectangle(cr, round(cx - 4.5) + 0.5, round(cy - 4.0) + 0.5, 9.0, 5.8);
        cairo_stroke(cr);
        double dxs[3] = {-2.0, 0.0, 2.0};
        for (int i = 0; i < 3; i++) {
            double px = round(cx + dxs[i]) + 0.5;
            cairo_move_to(cr, px, cy - 2.2); cairo_line_to(cr, px, cy - 0.4);
        }
        cairo_move_to(cr, cx, cy + 1.8); cairo_line_to(cr, cx, cy + 4.5);
        cairo_move_to(cr, cx - 3.8, round(cy + 4.5) + 0.5); cairo_line_to(cr, cx + 3.8, round(cy + 4.5) + 0.5);
        cairo_stroke(cr);
        return FALSE;
    }
    if (strcmp(ic->kind, "vol") == 0) {
        if (ic->muted) cairo_set_source_rgba(cr, 0.94, 0.28, 0.28, 0.88);
        else cairo_set_source_rgba(cr, fr, fg, fb, 0.86);
        cairo_set_line_width(cr, 1.05);
        cairo_new_path(cr);
        cairo_move_to(cr, cx - 5.2, cy - 1.9);
        cairo_line_to(cr, cx - 3.1, cy - 1.9);
        cairo_line_to(cr, cx - 0.6, cy - 4.2);
        cairo_line_to(cr, cx - 0.6, cy + 4.2);
        cairo_line_to(cr, cx - 3.1, cy + 1.9);
        cairo_line_to(cr, cx - 5.2, cy + 1.9);
        cairo_close_path(cr);
        cairo_stroke(cr);
        if (ic->muted) {
            cairo_move_to(cr, cx + 1.5, cy - 2.0); cairo_line_to(cr, cx + 5.1, cy + 2.0);
            cairo_move_to(cr, cx + 5.1, cy - 2.0); cairo_line_to(cr, cx + 1.5, cy + 2.0);
            cairo_stroke(cr);
        } else {
            cairo_set_source_rgba(cr, ar, ag, ab, 0.86);
            cairo_set_line_width(cr, 1.0);
            if (ic->value > 0) { cairo_new_sub_path(cr); cairo_arc(cr, cx - 0.4, cy, 2.8, -0.72, 0.72); }
            if (ic->value >= 45) { cairo_new_sub_path(cr); cairo_arc(cr, cx - 0.4, cy, 5.0, -0.68, 0.68); }
            cairo_stroke(cr);
        }
        return FALSE;
    }

    /* Batterie */
    double bw = 13.0, bh = 7.0;
    double bx = round(cx - bw * 0.5 - 0.8) + 0.5, by = round(cy - bh * 0.5) + 0.5;
    cairo_set_source_rgba(cr, fr, fg, fb, 0.82);
    cairo_set_line_width(cr, 1.0);
    cairo_rectangle(cr, bx, by, bw, bh);
    cairo_stroke(cr);
    cairo_rectangle(cr, bx + bw + 0.8, cy - 1.6, 1.3, 3.2);
    cairo_fill(cr);
    double pct = CLAMP(ic->value, 0.0, 100.0) / 100.0;
    if (!ic->charging && ic->value <= 20) cairo_set_source_rgba(cr, 0.94, 0.27, 0.27, 0.92);
    else cairo_set_source_rgba(cr, ar, ag, ab, ic->charging ? 0.86 : 0.72);
    cairo_rectangle(cr, bx + 1.5, by + 1.5, fmax(1.2, (bw - 3.0) * pct), bh - 3.0);
    cairo_fill(cr);
    if (ic->charging) {
        cairo_set_source_rgba(cr, 0.06, 0.07, 0.09, 0.92);
        double ex = bx + bw * 0.5;
        cairo_new_path(cr);
        cairo_move_to(cr, ex + 0.9, by + 0.8);
        cairo_line_to(cr, ex - 1.4, cy + 0.2);
        cairo_line_to(cr, ex + 0.1, cy + 0.2);
        cairo_line_to(cr, ex - 0.9, by + bh - 0.8);
        cairo_line_to(cr, ex + 1.5, cy - 0.2);
        cairo_line_to(cr, ex - 0.1, cy - 0.2);
        cairo_close_path(cr);
        cairo_fill(cr);
    }
    return FALSE;
}

static GtkWidget *init_bar_icon(BarIcon *ic, const char *kind) {
    memset(ic, 0, sizeof(*ic));
    snprintf(ic->kind, sizeof(ic->kind), "%s", kind);
    snprintf(ic->mode, sizeof(ic->mode), "lan");
    int w = (strcmp(kind, "bat") == 0) ? 22 : ((strcmp(kind, "ram") == 0 || strcmp(kind, "vol") == 0) ? 20 : 18);
    ic->da = gtk_drawing_area_new();
    gtk_widget_set_size_request(ic->da, w, 18);
    gtk_widget_set_halign(ic->da, GTK_ALIGN_CENTER);
    gtk_widget_set_valign(ic->da, GTK_ALIGN_CENTER);
    g_signal_connect(ic->da, "draw", G_CALLBACK(on_bar_icon_draw), ic);
    return ic->da;
}

static gboolean on_wave_tick(gpointer data) {
    (void)data;
    if (!g_wave_playing) { g_wave_anim_id = 0; return G_SOURCE_REMOVE; }
    g_wave_phase += 0.28;
    for (int i = 0; i < 7; i++) {
        double env = 1.0 - fabs((double)i - 3.0) / 4.2;
        double v = 0.22 + 0.76 * env * (0.5 + 0.5 * sin(g_wave_phase * (1.15 + i * 0.31) + i * 0.95));
        g_wave_bars[i] = CLAMP(v, 0.14, 1.0);
    }
    if (g_wave_da) gtk_widget_queue_draw(g_wave_da);
    return G_SOURCE_CONTINUE;
}

static gboolean on_wave_draw(GtkWidget *w_obj, cairo_t *cr, gpointer data) {
    (void)data;
    const PkTheme *t = shelld_theme_get();
    double w = fmax(1.0, (double)gtk_widget_get_allocated_width(w_obj));
    double h = fmax(1.0, (double)gtk_widget_get_allocated_height(w_obj));
    double gap = 1.6, bw = fmax(2.0, (w - gap * 6.0) / 7.0);
    cairo_set_source_rgba(cr, t->ac_r / 255.0, t->ac_g / 255.0, t->ac_b / 255.0, 0.94);
    for (int i = 0; i < 7; i++) {
        double bh = fmax(2.0, g_wave_bars[i] * (h - 2.0));
        cairo_rectangle(cr, i * (bw + gap), (h - bh) * 0.5, bw, bh);
    }
    cairo_fill(cr);
    return FALSE;
}

/* ── CSS & Dessin de fond ────────────────────────────────────────────── */
static int normal_exclusive_zone(void) {
    return BAR_EXPANDED_H + (strcmp(shelld_bar_cfg_get()->style, "floating") == 0 ? 4 : 0);
}

static void apply_bar_css(void) {
    if (!g_css) return;
    const PkTheme *t = shelld_theme_get();
    const PkBarCfg *bc = shelld_bar_cfg_get();
    int floating = (strcmp(bc->style, "floating") == 0);
    int rad = floating ? 10 : MAX(3, t->border_radius);
    const char *pad_v = floating ? "5px" : "3px";

    char css[6144];
    snprintf(css, sizeof(css),
        "window.pk-bar-win { background-color: transparent; background-image: none; border: none; box-shadow: none; }\n"
        ".pk-bar-root { background-color: transparent; background-image: none; font-family: \"JetBrains Mono\", \"Fira Code\", \"Monospace\", monospace; font-size: 11px; padding: %s 10px; }\n"
        ".pk-bar-root.pk-bar-collapsed { padding: 0px; min-height: 0px; }\n"
        ".pk-ws-group, .pk-pill-group { background-color: rgba(%d, %d, %d, 0.72); border: 1px solid rgba(%d, %d, %d, 0.24); border-radius: %dpx; padding: 1px 4px; }\n"
        "button.pk-ws-btn { background-image: none; background-color: transparent; color: %s; border: none; border-radius: %dpx; padding: 2px 8px; min-height: 20px; min-width: 22px; font-size: 11px; font-weight: 600; box-shadow: none; }\n"
        "button.pk-ws-btn:hover { background-color: rgba(%d, %d, %d, 0.14); color: %s; }\n"
        "button.pk-ws-active, button.pk-ws-active:hover { background-color: %s; color: rgb(%d, %d, %d); font-weight: bold; }\n"
        "button.pk-bar-clock-btn { background-image: none; background-color: rgba(%d, %d, %d, 0.85); border: 1px solid rgba(%d, %d, %d, 0.36); border-radius: %dpx; padding: 2px 14px; min-height: 24px; box-shadow: none; }\n"
        "button.pk-bar-clock-btn:hover { background-color: rgba(%d, %d, %d, 0.14); border-color: %s; }\n"
        ".pk-bar-clock { font-size: 11.5px; font-weight: bold; color: %s; letter-spacing: 0.9px; }\n"
        ".pk-bar-pill { font-size: 10.5px; font-weight: 600; color: %s; background-color: rgba(%d, %d, %d, 0.72); border: 1px solid rgba(%d, %d, %d, 0.22); border-radius: %dpx; padding: 2px 7px; min-height: 24px; }\n"
        "button.pk-bar-pill-btn { background-image: none; background-color: rgba(%d, %d, %d, 0.72); color: %s; border: 1px solid rgba(%d, %d, %d, 0.22); border-radius: %dpx; padding: 2px 8px; min-height: 24px; font-size: 10.5px; font-weight: 600; box-shadow: none; }\n"
        "button.pk-bar-icon-btn, button.pk-bar-pwr-btn { background-image: none; background-color: rgba(%d, %d, %d, 0.72); color: %s; border: 1px solid rgba(%d, %d, %d, 0.22); border-radius: %dpx; padding: 2px 4px; min-width: 26px; min-height: 24px; box-shadow: none; }\n"
        "button.pk-bar-pill-btn:hover, button.pk-bar-icon-btn:hover { background-color: rgba(%d, %d, %d, 0.14); border-color: %s; color: %s; }\n"
        "button.pk-bar-pwr-btn:hover { background-color: rgba(239, 68, 68, 0.22); border-color: %s; color: %s; }\n"
        "button.pk-task-btn { background-image: none; background-color: rgba(%d, %d, %d, 0.62); color: %s; border: 1px solid rgba(%d, %d, %d, 0.16); border-radius: %dpx; padding: 2px 8px; min-height: 22px; font-size: 10px; font-weight: 600; box-shadow: none; }\n"
        "button.pk-task-btn:hover { background-color: rgba(%d, %d, %d, 0.12); border-color: rgba(%d, %d, %d, 0.34); color: %s; }\n"
        "button.pk-task-active { background-color: rgba(%d, %d, %d, 0.18); border-color: %s; color: %s; font-weight: bold; }\n"
        "button.pk-task-minimized { background-color: rgba(%d, %d, %d, 0.38); border-color: rgba(%d, %d, %d, 0.10); color: %s; font-style: italic; }\n"
        "button.pk-bar-notif-unread { border-color: %s; background-color: rgba(%d, %d, %d, 0.16); color: %s; }\n"
        "button.pk-bar-notif-dnd { border-color: rgba(%d, %d, %d, 0.16); color: %s; }\n"
        "menu.pk-bar-menu { background-image: none; background-color: rgba(%d, %d, %d, 0.96); border: 1px solid rgba(%d, %d, %d, 0.34); border-radius: %dpx; padding: 4px; color: %s; font-family: \"JetBrains Mono\", monospace; font-size: 11px; }\n"
        "menu.pk-bar-menu menuitem { background-image: none; background-color: transparent; color: %s; border-radius: %dpx; padding: 5px 10px; }\n"
        "menu.pk-bar-menu menuitem:hover { background-color: rgba(%d, %d, %d, 0.22); color: %s; }\n",
        pad_v,
        t->panel_r, t->panel_g, t->panel_b, t->ac_r, t->ac_g, t->ac_b, rad,
        t->muted, MAX(2, rad - 1),
        t->ac_r, t->ac_g, t->ac_b, t->fg,
        t->accent, t->bg_r, t->bg_g, t->bg_b,
        t->panel_r, t->panel_g, t->panel_b, t->ac_r, t->ac_g, t->ac_b, rad + 2,
        t->ac_r, t->ac_g, t->ac_b, t->accent,
        t->fg,
        t->fg, t->panel_r, t->panel_g, t->panel_b, t->ac_r, t->ac_g, t->ac_b, rad,
        t->panel_r, t->panel_g, t->panel_b, t->fg, t->ac_r, t->ac_g, t->ac_b, rad,
        t->panel_r, t->panel_g, t->panel_b, t->fg, t->ac_r, t->ac_g, t->ac_b, rad,
        t->ac_r, t->ac_g, t->ac_b, t->accent, t->accent,
        t->danger, t->danger,
        t->panel_r, t->panel_g, t->panel_b, t->muted, t->ac_r, t->ac_g, t->ac_b, rad,
        t->ac_r, t->ac_g, t->ac_b, t->ac_r, t->ac_g, t->ac_b, t->fg,
        t->ac_r, t->ac_g, t->ac_b, t->accent, t->fg,
        t->panel_r, t->panel_g, t->panel_b, t->ac_r, t->ac_g, t->ac_b, t->muted,
        t->accent, t->ac_r, t->ac_g, t->ac_b, t->accent,
        t->ac_r, t->ac_g, t->ac_b, t->muted,
        t->panel_r, t->panel_g, t->panel_b, t->ac_r, t->ac_g, t->ac_b, rad + 2, t->fg,
        t->fg, MAX(2, rad - 1),
        t->ac_r, t->ac_g, t->ac_b, t->accent
    );
    gtk_css_provider_load_from_data(g_css, css, -1, NULL);
}

static gboolean on_bar_draw(GtkWidget *w_obj, cairo_t *cr, gpointer data) {
    (void)data;
    const PkTheme *t = shelld_theme_get();
    double w = (double)gtk_widget_get_allocated_width(w_obj);
    double h = (double)gtk_widget_get_allocated_height(w_obj);
    cairo_save(cr);
    cairo_set_operator(cr, CAIRO_OPERATOR_SOURCE);
    if (g_expanded && strcmp(shelld_bar_cfg_get()->style, "solid") == 0) {
        cairo_set_source_rgba(cr, t->bg_r / 255.0, t->bg_g / 255.0, t->bg_b / 255.0, 0.88);
        cairo_paint(cr);
        cairo_set_operator(cr, CAIRO_OPERATOR_OVER);
        cairo_set_source_rgba(cr, t->ac_r / 255.0, t->ac_g / 255.0, t->ac_b / 255.0, 0.30);
        cairo_set_line_width(cr, 1.0);
        double yl = (strcmp(shelld_bar_cfg_get()->position, "bottom") == 0) ? 0.5 : (h - 0.5);
        cairo_move_to(cr, 0.0, yl); cairo_line_to(cr, w, yl); cairo_stroke(cr);
    } else {
        cairo_set_source_rgba(cr, 0.0, 0.0, 0.0, 0.0);
        cairo_paint(cr);
        if (!g_expanded) { cairo_restore(cr); return TRUE; }
    }
    cairo_restore(cr);
    return FALSE;
}

/* ── Repli auto en vrai plein écran (`fullscreen & 2 != 0`) ──────────── */
static void expand_now(void) {
    if (g_collapse_timer) { g_source_remove(g_collapse_timer); g_collapse_timer = 0; }
    if (g_expanded) return;
    g_expanded = TRUE;
    gtk_style_context_remove_class(gtk_widget_get_style_context(g_root), "pk-bar-collapsed");
    gtk_widget_set_size_request(g_root, -1, -1);
    gtk_widget_show_all(g_inner);
    gtk_widget_set_size_request(g_win, -1, BAR_EXPANDED_H);
    gtk_window_resize(GTK_WINDOW(g_win), MAX(1, gtk_widget_get_allocated_width(g_win)), BAR_EXPANDED_H);
    gtk_widget_queue_draw(g_win);
}

static void collapse_now(void) {
    if (!g_fullscreen) { expand_now(); return; }
    if (g_collapse_timer) { g_source_remove(g_collapse_timer); g_collapse_timer = 0; }
    g_expanded = FALSE;
    gtk_widget_hide(g_inner);
    gtk_style_context_add_class(gtk_widget_get_style_context(g_root), "pk-bar-collapsed");
    gtk_widget_set_size_request(g_root, -1, 1);
    gtk_widget_set_size_request(g_win, -1, BAR_COLLAPSED_H);
    gtk_window_resize(GTK_WINDOW(g_win), MAX(1, gtk_widget_get_allocated_width(g_win)), BAR_COLLAPSED_H);
    gtk_widget_queue_draw(g_win);
}

static void set_fullscreen_state(gboolean fs) {
    if (fs == g_fullscreen) {
        if (!fs && !g_expanded) expand_now();
        return;
    }
    g_fullscreen = fs;
    if (fs) {
        gtk_layer_set_layer(GTK_WINDOW(g_win), GTK_LAYER_SHELL_LAYER_OVERLAY);
        gtk_layer_set_exclusive_zone(GTK_WINDOW(g_win), 0);
        collapse_now();
    } else {
        gtk_layer_set_layer(GTK_WINDOW(g_win), GTK_LAYER_SHELL_LAYER_TOP);
        gtk_layer_set_exclusive_zone(GTK_WINDOW(g_win), normal_exclusive_zone());
        expand_now();
    }
}

static void sync_fullscreen_state(void) {
    if (!getenv("HYPRLAND_INSTANCE_SIGNATURE")) return;
    char ws_buf[2048];
    if (!shelld_hypr_query("j/activeworkspace", ws_buf, sizeof(ws_buf))) return;
    int has_fs = 0;
    if (!shelld_json_get_bool(ws_buf, "hasfullscreen", &has_fs) || !has_fs) {
        set_fullscreen_state(FALSE);
        return;
    }
    char win_buf[2048];
    if (shelld_hypr_query("j/activewindow", win_buf, sizeof(win_buf))) {
        int fsm = 0;
        if (shelld_json_get_int(win_buf, "fullscreen", &fsm) && is_true_fullscreen_mode(fsm)) {
            set_fullscreen_state(TRUE);
            return;
        }
    }
    set_fullscreen_state(FALSE);
}

static gboolean on_enter(GtkWidget *w, GdkEventCrossing *ev, gpointer data) {
    (void)w; (void)ev; (void)data;
    expand_now();
    return FALSE;
}

static gboolean on_leave_timeout(gpointer data) {
    (void)data;
    g_collapse_timer = 0;
    if (g_fullscreen) collapse_now();
    return G_SOURCE_REMOVE;
}

static gboolean on_leave(GtkWidget *w, GdkEventCrossing *ev, gpointer data) {
    (void)w; (void)data;
    if (ev && ev->detail == GDK_NOTIFY_INFERIOR) return FALSE;
    if (g_fullscreen) {
        if (g_collapse_timer) g_source_remove(g_collapse_timer);
        g_collapse_timer = g_timeout_add(450, on_leave_timeout, NULL);
    }
    return FALSE;
}

/* ── Bureaux & Mini-Taskbar du bureau actif ──────────────────────────── */
static int int_cmp(const void *a, const void *b) {
    return (*(const int *)a) - (*(const int *)b);
}

static void switch_ws(int ws) {
    char cmd[64], lcmd[96];
    snprintf(cmd, sizeof(cmd), "dispatch workspace %d", ws);
    snprintf(lcmd, sizeof(lcmd), "dispatch hl.dsp.focus({ workspace = %d })", ws);
    (void)shelld_hypr_dispatch(cmd, lcmd);
}

static void move_win_to_ws(int ws) {
    char cmd[64], lcmd[112];
    snprintf(cmd, sizeof(cmd), "dispatch movetoworkspace %d", ws);
    snprintf(lcmd, sizeof(lcmd), "dispatch hl.dsp.window.move({ workspace = %d })", ws);
    (void)shelld_hypr_dispatch(cmd, lcmd);
}

static void on_ws_clicked(GtkButton *b, gpointer data) {
    (void)b;
    switch_ws(GPOINTER_TO_INT(data));
}

static gboolean on_ws_press(GtkWidget *w, GdkEventButton *ev, gpointer data) {
    (void)w;
    if (ev->button == 3) {
        move_win_to_ws(GPOINTER_TO_INT(data));
        return TRUE;
    }
    return FALSE;
}

static void rebuild_ws_strip(int active_ws, const int *pop_ids, int pop_n) {
    int ids[MAX_WS_BTNS];
    int n = 0;
    ids[n++] = 1;
    if (active_ws > 1) ids[n++] = active_ws;
    for (int i = 0; i < pop_n && n < MAX_WS_BTNS; i++) {
        int id = pop_ids[i];
        if (id <= 0) continue;
        int dup = 0;
        for (int j = 0; j < n; j++) if (ids[j] == id) { dup = 1; break; }
        if (!dup) ids[n++] = id;
    }
    qsort(ids, (size_t)n, sizeof(int), int_cmp);
    int max_ws = ids[n - 1];
    int compact = (max_ws > 5 || n > 5);

    int same = (compact == g_ws_compact && n == g_ws_btn_count);
    if (same) {
        for (int i = 0; i < n; i++) if (ids[i] != g_ws_btn_ids[i]) { same = 0; break; }
    }
    if (same) {
        if (compact) {
            char bt[16];
            snprintf(bt, sizeof(bt), "WS %02d", active_ws);
            gtk_label_set_text(GTK_LABEL(g_ws_badge), bt);
        }
        for (int i = 0; i < g_ws_btn_count; i++) {
            GtkStyleContext *ctx = gtk_widget_get_style_context(g_ws_btns[i]);
            if (compact) gtk_button_set_label(GTK_BUTTON(g_ws_btns[i]), g_ws_btn_ids[i] == active_ws ? "●" : "▪");
            if (g_ws_btn_ids[i] == active_ws) gtk_style_context_add_class(ctx, "pk-ws-active");
            else gtk_style_context_remove_class(ctx, "pk-ws-active");
        }
        return;
    }

    g_ws_compact = compact;
    g_ws_btn_count = n;
    GList *children = gtk_container_get_children(GTK_CONTAINER(g_ws_group));
    for (GList *l = children; l; l = l->next) {
        g_object_ref(l->data);
        gtk_container_remove(GTK_CONTAINER(g_ws_group), GTK_WIDGET(l->data));
        if (GTK_WIDGET(l->data) != g_ws_badge) g_object_unref(l->data);
    }
    g_list_free(children);

    if (compact) {
        char bt[16];
        snprintf(bt, sizeof(bt), "WS %02d", active_ws);
        gtk_label_set_text(GTK_LABEL(g_ws_badge), bt);
        gtk_box_pack_start(GTK_BOX(g_ws_group), g_ws_badge, FALSE, FALSE, 0);
    }
    for (int i = 0; i < n; i++) {
        g_ws_btn_ids[i] = ids[i];
        char lbl[16];
        if (compact) snprintf(lbl, sizeof(lbl), "%s", ids[i] == active_ws ? "●" : "▪");
        else snprintf(lbl, sizeof(lbl), "%d", ids[i]);
        GtkWidget *bw = gtk_button_new_with_label(lbl);
        gtk_widget_set_can_focus(bw, FALSE);
        GtkStyleContext *ctx = gtk_widget_get_style_context(bw);
        gtk_style_context_add_class(ctx, "pk-ws-btn");
        if (ids[i] == active_ws) gtk_style_context_add_class(ctx, "pk-ws-active");
        gtk_widget_set_valign(bw, GTK_ALIGN_CENTER);
        g_signal_connect(bw, "clicked", G_CALLBACK(on_ws_clicked), GINT_TO_POINTER(ids[i]));
        g_signal_connect(bw, "button-press-event", G_CALLBACK(on_ws_press), GINT_TO_POINTER(ids[i]));
        g_ws_btns[i] = bw;
        gtk_box_pack_start(GTK_BOX(g_ws_group), bw, FALSE, FALSE, 0);
    }
    gtk_widget_show_all(g_ws_group);
}

static int is_ignored_task_client(const char *title, const char *cls) {
    static const char *bad_titles[] = {
        "PROJECT_K // BAR", "PROJECT_K // WALLPAPER", "PROJECT_K // LOCK",
        "PROJECT_K // NOTIFY", "PROJECT_K // SWITCH", "PROJECT_K // AVATAR", NULL
    };
    static const char *bad_classes[] = {
        "pk-bar.py", "pk-wall.py", "pk-notify.py", "pk-switch.py", "pk-avatar.py", "pk-shelld", "wofi", NULL
    };
    for (int i = 0; bad_titles[i]; i++) if (strcmp(title, bad_titles[i]) == 0) return 1;
    for (int i = 0; bad_classes[i]; i++) if (strcasecmp(cls, bad_classes[i]) == 0) return 1;
    return 0;
}

static gboolean on_coalesced_task_sync(gpointer data);

static void schedule_task_sync(guint delay_ms) {
    if (g_task_sync_id) g_source_remove(g_task_sync_id);
    g_task_sync_id = g_timeout_add(delay_ms, on_coalesced_task_sync, NULL);
}

static gboolean on_task_btn_press(GtkWidget *w, GdkEventButton *ev, gpointer data) {
    (void)w;
    if (!ev || ev->button != 3) return FALSE;
    int idx = GPOINTER_TO_INT(data);
    if (idx < 0 || idx >= g_last_tasks_len) return FALSE;
    const TaskItem *t = &g_last_tasks[idx];
    char root[512], hw[600];
    shelld_resolve_project_root(root, sizeof(root));
    snprintf(hw, sizeof(hw), "%s/overlay-os/scripts/pk-hw.py", root);
    if (access(hw, R_OK) != 0) {
        const char *home = getenv("HOME");
        if (home && *home) snprintf(hw, sizeof(hw), "%s/.config/project_k/overlay-os/scripts/pk-hw.py", home);
    }
    char *argv[] = {"python3", hw, "minimize", "--address", (char *)t->address, NULL};
    shelld_spawn_detached(argv);
    schedule_task_sync(120);
    return TRUE;
}

static void on_task_btn_clicked(GtkButton *b, gpointer data) {
    (void)b;
    int idx = GPOINTER_TO_INT(data);
    if (idx < 0 || idx >= g_last_tasks_len) return;
    const TaskItem *t = &g_last_tasks[idx];
    if (t->active) {
        char root[512], hw[600];
        shelld_resolve_project_root(root, sizeof(root));
        snprintf(hw, sizeof(hw), "%s/overlay-os/scripts/pk-hw.py", root);
        if (access(hw, R_OK) != 0) {
            const char *home = getenv("HOME");
            if (home && *home) snprintf(hw, sizeof(hw), "%s/.config/project_k/overlay-os/scripts/pk-hw.py", home);
        }
        char *argv[] = {"python3", hw, "minimize", "--address", (char *)t->address, NULL};
        shelld_spawn_detached(argv);
        schedule_task_sync(120);
        return;
    }
    char c1[192], c2[224];
    if (t->minimized) {
        snprintf(c1, sizeof(c1), "dispatch movetoworkspace %d,address:%s", g_active_ws, t->address);
        snprintf(c2, sizeof(c2), "dispatch hl.dsp.window.move({ workspace = %d, window = \"address:%s\" })", g_active_ws, t->address);
        (void)shelld_hypr_dispatch(c1, c2);
    }
    snprintf(c1, sizeof(c1), "dispatch focuswindow address:%s", t->address);
    snprintf(c2, sizeof(c2), "dispatch hl.dsp.focus({ window = \"address:%s\" })", t->address);
    (void)shelld_hypr_dispatch(c1, c2);
    snprintf(c1, sizeof(c1), "dispatch alterzorder top,address:%s", t->address);
    snprintf(c2, sizeof(c2), "dispatch hl.dsp.window.alter_zorder({ mode = \"top\", window = \"address:%s\" })", t->address);
    (void)shelld_hypr_dispatch(c1, c2);
    schedule_task_sync(120);
}

static void refresh_tasks(void) {
    if (!g_tasks_box || !getenv("HYPRLAND_INSTANCE_SIGNATURE")) return;
    char ws_buf[1024], act_buf[2048];
    static char cl_buf[65536];
    if (shelld_hypr_query("j/activeworkspace", ws_buf, sizeof(ws_buf))) {
        int wid = g_active_ws;
        if (shelld_json_get_int(ws_buf, "id", &wid) && wid > 0) g_active_ws = wid;
    }
    char act_addr[64] = {0};
    if (shelld_hypr_query("j/activewindow", act_buf, sizeof(act_buf))) {
        (void)shelld_json_get_string(act_buf, "address", act_addr, sizeof(act_addr));
    }
    if (!shelld_hypr_query("j/clients", cl_buf, sizeof(cl_buf))) return;

    char min_map_buf[2048] = {0};
    const char *home = getenv("HOME");
    if (home && *home) {
        char mp[512];
        snprintf(mp, sizeof(mp), "%s/.cache/project_k/minimized_ws.json", home);
        (void)shelld_read_file_text(mp, min_map_buf, sizeof(min_map_buf));
    }

    TaskItem found[MAX_TASKS];
    int f_len = 0;
    const char *p = cl_buf;
    while ((p = strchr(p, '{')) != NULL && f_len < MAX_TASKS) {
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
            int mapped = 1;
            (void)shelld_json_get_bool(slice, "mapped", &mapped);
            if (mapped) {
                char title[128] = "", cls[96] = "", addr[64] = "";
                (void)shelld_json_get_string(slice, "title", title, sizeof(title));
                (void)shelld_json_get_string(slice, "class", cls, sizeof(cls));
                (void)shelld_json_get_string(slice, "address", addr, sizeof(addr));
                if (!is_ignored_task_client(title, cls)) {
                    const char *ws_p = strstr(slice, "\"workspace\"");
                    int ws_id = 0;
                    char ws_name[64] = "";
                    if (ws_p) {
                        (void)shelld_json_get_int(ws_p, "id", &ws_id);
                        (void)shelld_json_get_string(ws_p, "name", ws_name, sizeof(ws_name));
                    }
                    int is_min = (strcmp(ws_name, "special:minimized") == 0);
                    int include = 0;
                    if (is_min) {
                        int orig_ws = g_active_ws;
                        if (min_map_buf[0] && addr[0]) (void)shelld_json_get_int(min_map_buf, addr, &orig_ws);
                        include = (orig_ws == g_active_ws);
                    } else {
                        include = (ws_id == g_active_ws);
                    }
                    if (include) {
                        TaskItem *it = &found[f_len++];
                        snprintf(it->address, sizeof(it->address), "%s", addr);
                        snprintf(it->label, sizeof(it->label), "%s", title[0] ? title : (cls[0] ? cls : "App"));
                        it->minimized = is_min;
                        it->active = (!is_min && act_addr[0] && strcmp(addr, act_addr) == 0);
                    }
                }
            }
        }
        p = end + 1;
    }

    int same = (f_len == g_last_tasks_len);
    if (same) {
        for (int i = 0; i < f_len; i++) {
            if (strcmp(found[i].address, g_last_tasks[i].address) != 0 ||
                strcmp(found[i].label, g_last_tasks[i].label) != 0 ||
                found[i].minimized != g_last_tasks[i].minimized ||
                found[i].active != g_last_tasks[i].active) { same = 0; break; }
        }
    }
    if (same) return;

    memcpy(g_last_tasks, found, sizeof(found));
    g_last_tasks_len = f_len;

    GList *children = gtk_container_get_children(GTK_CONTAINER(g_tasks_box));
    for (GList *l = children; l; l = l->next) gtk_container_remove(GTK_CONTAINER(g_tasks_box), GTK_WIDGET(l->data));
    g_list_free(children);

    for (int i = 0; i < f_len; i++) {
        char disp_lbl[80];
        const char *pref = g_last_tasks[i].minimized ? "⌄ " : (g_last_tasks[i].active ? "▸ " : "");
        char short_t[40];
        snprintf(short_t, sizeof(short_t), "%.13s%s", g_last_tasks[i].label, strlen(g_last_tasks[i].label) > 13 ? "…" : "");
        snprintf(disp_lbl, sizeof(disp_lbl), "%s%s", pref, short_t);
        GtkWidget *b = gtk_button_new_with_label(disp_lbl);
        gtk_widget_set_can_focus(b, FALSE);
        GtkStyleContext *ctx = gtk_widget_get_style_context(b);
        gtk_style_context_add_class(ctx, "pk-task-btn");
        if (g_last_tasks[i].active) {
            gtk_style_context_add_class(ctx, "pk-task-active");
            gtk_widget_set_tooltip_text(b, "Clic : réduire  ·  Clic droit : réduire");
        } else if (g_last_tasks[i].minimized) {
            gtk_style_context_add_class(ctx, "pk-task-minimized");
            gtk_widget_set_tooltip_text(b, "Clic : restaurer");
        } else {
            gtk_widget_set_tooltip_text(b, "Clic : afficher  ·  Clic droit : réduire");
        }
        g_signal_connect(b, "button-press-event", G_CALLBACK(on_task_btn_press), GINT_TO_POINTER(i));
        g_signal_connect(b, "clicked", G_CALLBACK(on_task_btn_clicked), GINT_TO_POINTER(i));
        gtk_box_pack_start(GTK_BOX(g_tasks_box), b, FALSE, FALSE, 0);
    }
    gtk_widget_show_all(g_tasks_box);
}

static void query_workspaces_and_rebuild(void) {
    char ws_buf[1024], all_buf[4096];
    if (shelld_hypr_query("j/activeworkspace", ws_buf, sizeof(ws_buf))) {
        int wid = g_active_ws;
        if (shelld_json_get_int(ws_buf, "id", &wid) && wid > 0) g_active_ws = wid;
    }
    int n = 0;
    if (shelld_hypr_query("j/workspaces", all_buf, sizeof(all_buf))) {
        const char *p = all_buf;
        while ((p = strstr(p, "\"id\"")) != NULL && n < MAX_WS_BTNS) {
            const char *col = strchr(p, ':');
            if (col) {
                int id = (int)strtol(col + 1, NULL, 10);
                if (id > 0) g_pop_ws[n++] = id;
            }
            p += 4;
        }
    }
    if (n > 0) g_pop_ws_len = n;
    rebuild_ws_strip(g_active_ws, g_pop_ws, g_pop_ws_len);
}

static gboolean on_coalesced_task_sync(gpointer data) {
    (void)data;
    g_task_sync_id = 0;
    sync_fullscreen_state();
    refresh_tasks();
    return G_SOURCE_REMOVE;
}

void shelld_bar_on_hypr_event(const char *line) {
    if (!line || !g_win) return;
    int ws = parse_hypr_ws_event(line);
    if (ws > 0) {
        g_active_ws = ws;
        int found = 0;
        for (int i = 0; i < g_pop_ws_len; i++) if (g_pop_ws[i] == ws) { found = 1; break; }
        if (!found && g_pop_ws_len < MAX_WS_BTNS) g_pop_ws[g_pop_ws_len++] = ws;
        rebuild_ws_strip(g_active_ws, g_pop_ws, g_pop_ws_len);
        (void)shelld_wall_apply_workspace(ws);
        shelld_notify_on_workspace_changed();
        schedule_task_sync(35);
    } else if (strncmp(line, "fullscreen>>", 12) == 0 ||
               strncmp(line, "closewindow>>", 13) == 0 ||
               strncmp(line, "activewindow>>", 14) == 0 ||
               strncmp(line, "activewindowv2>>", 16) == 0) {
        schedule_task_sync(25);
    } else if (strncmp(line, "openwindow>>", 12) == 0 ||
               strncmp(line, "movewindow>>", 12) == 0 ||
               strncmp(line, "windowtitle>>", 13) == 0) {
        schedule_task_sync(35);
    }
}

void shelld_bar_on_notify_changed(void) {
    if (!g_btn_notif || !g_lbl_notif || !g_notif_inner) return;
    int dnd = 0, unread = 0, active = 0, hist = 0;
    shelld_notify_get_status(&dnd, &unread, &active, &hist);
    (void)active; (void)hist;
    GtkStyleContext *ctx = gtk_widget_get_style_context(g_btn_notif);
    if (dnd) {
        g_ico_notif.value = 0; g_ico_notif.muted = 1;
        gtk_widget_hide(g_lbl_notif);
        gtk_box_set_spacing(GTK_BOX(g_notif_inner), 0);
        gtk_widget_set_tooltip_text(g_btn_notif, "Ne pas déranger ACTIF — Clic : Centre | Clic droit : Désactiver");
        gtk_style_context_add_class(ctx, "pk-bar-notif-dnd");
        gtk_style_context_remove_class(ctx, "pk-bar-notif-unread");
    } else if (unread > 0) {
        g_ico_notif.value = (double)unread; g_ico_notif.muted = 0;
        char nb[16];
        snprintf(nb, sizeof(nb), "%d", unread);
        gtk_label_set_text(GTK_LABEL(g_lbl_notif), nb);
        gtk_widget_show(g_lbl_notif);
        gtk_box_set_spacing(GTK_BOX(g_notif_inner), 4);
        gtk_style_context_add_class(ctx, "pk-bar-notif-unread");
        gtk_style_context_remove_class(ctx, "pk-bar-notif-dnd");
    } else {
        g_ico_notif.value = 0; g_ico_notif.muted = 0;
        gtk_widget_hide(g_lbl_notif);
        gtk_box_set_spacing(GTK_BOX(g_notif_inner), 0);
        gtk_widget_set_tooltip_text(g_btn_notif, "Clic gauche : Centre de notifications (Super+Shift+N) | Clic droit : Ne pas déranger");
        gtk_style_context_remove_class(ctx, "pk-bar-notif-unread");
        gtk_style_context_remove_class(ctx, "pk-bar-notif-dnd");
    }
    if (g_ico_notif.da) gtk_widget_queue_draw(g_ico_notif.da);
}

static gboolean apply_telemetry_idle(gpointer data) {
    TelemetryResult *res = (TelemetryResult *)data;
    snprintf(g_ico_net.mode, sizeof(g_ico_net.mode), "%s", res->net_mode);
    if (g_ico_net.da) gtk_widget_queue_draw(g_ico_net.da);
    if (g_btn_wifi) {
        char tip[128];
        snprintf(tip, sizeof(tip), "Réseau : %s — Wi-Fi / Bluetooth (Super+N)", res->net_label);
        gtk_widget_set_tooltip_text(g_btn_wifi, tip);
    }
    g_ico_vol.value = (double)res->vol_pct;
    g_ico_vol.muted = res->vol_muted;
    if (g_ico_vol.da) gtk_widget_queue_draw(g_ico_vol.da);
    if (g_lbl_vol) {
        char vb[24];
        if (res->vol_muted) snprintf(vb, sizeof(vb), "MUET");
        else snprintf(vb, sizeof(vb), "%d%%", res->vol_pct);
        gtk_label_set_text(GTK_LABEL(g_lbl_vol), vb);
    }
    g_wave_playing = res->playing;
    snprintf(g_active_player, sizeof(g_active_player), "%s", res->media_player);
    if (g_wave_da) {
        if (res->playing) {
            gtk_widget_show(g_wave_da);
            if (!g_wave_anim_id) g_wave_anim_id = g_timeout_add(48, on_wave_tick, NULL);
        } else {
            gtk_widget_hide(g_wave_da);
            if (g_wave_anim_id) { g_source_remove(g_wave_anim_id); g_wave_anim_id = 0; }
        }
    }
    if (g_btn_vol) {
        if (res->playing && res->media_title[0]) {
            char tip[192];
            snprintf(tip, sizeof(tip), "♪ %s — Clic : Audio | Clic droit : Muet | Molette : Volume", res->media_title);
            gtk_widget_set_tooltip_text(g_btn_vol, tip);
        } else {
            gtk_widget_set_tooltip_text(g_btn_vol, "Clic gauche : Panneau Audio | Clic droit : Muet | Molette : Volume +/-");
        }
    }
    g_free(res);
    g_atomic_int_set(&g_bg_busy, 0);
    return G_SOURCE_REMOVE;
}

static gpointer telemetry_worker(gpointer data) {
    (void)data;
    TelemetryResult *res = g_new0(TelemetryResult, 1);
    query_volume_c(&res->vol_pct, &res->vol_muted);
    query_net_c(res->net_mode, sizeof(res->net_mode), res->net_label, sizeof(res->net_label));
    query_media_c(&res->playing, res->media_title, sizeof(res->media_title), res->media_player, sizeof(res->media_player));
    g_idle_add(apply_telemetry_idle, res);
    return NULL;
}

static void refresh_bar(int force_full) {
    char clk[64];
    format_clock_fr(clk, sizeof(clk), NULL);
    if (g_lbl_clock) gtk_label_set_text(GTK_LABEL(g_lbl_clock), clk);

    if (force_full || (g_tick_idx % 2 == 0)) {
        query_workspaces_and_rebuild();
        shelld_bar_on_notify_changed();
    }
    if (force_full || (g_tick_idx % 3 == 0)) {
        int ram = read_ram_percent_c();
        char rb[16];
        snprintf(rb, sizeof(rb), "%d%%", ram);
        gtk_label_set_text(GTK_LABEL(g_lbl_ram), rb);
        g_ico_ram.value = (double)ram;
        if (g_ico_ram.da) gtk_widget_queue_draw(g_ico_ram.da);

        int b_pres = 0, b_pct = 100;
        char b_st[32];
        read_battery_c(&b_pres, &b_pct, b_st, sizeof(b_st));
        int b_chg = (!b_pres) || strcasecmp(b_st, "charging") == 0 || strcasecmp(b_st, "full") == 0 ||
                    strcasecmp(b_st, "ac") == 0 || strcasecmp(b_st, "not charging") == 0;
        g_ico_bat.value = (double)b_pct;
        g_ico_bat.charging = b_chg;
        if (g_ico_bat.da) gtk_widget_queue_draw(g_ico_bat.da);
        if (b_pres && strcasecmp(b_st, "discharging") == 0) {
            char bb[16];
            snprintf(bb, sizeof(bb), "%d%%", b_pct);
            gtk_label_set_text(GTK_LABEL(g_lbl_bat), bb);
            gtk_widget_show(g_lbl_bat);
        } else {
            gtk_widget_hide(g_lbl_bat);
        }
    }
    if ((force_full || (g_tick_idx % 4 == 0)) && g_atomic_int_compare_and_exchange(&g_bg_busy, 0, 1)) {
        GThread *th = g_thread_new("pk-bar-stat", telemetry_worker, NULL);
        if (th) g_thread_unref(th);
        else g_atomic_int_set(&g_bg_busy, 0);
    }
}

static gboolean on_bar_tick(gpointer data) {
    (void)data;
    g_tick_idx++;
    if (g_tick_idx % 2 == 0) sync_fullscreen_state();
    if (g_expanded) refresh_bar(0);
    return G_SOURCE_CONTINUE;
}

static void spawn_pkctl_cmd(const char *subcmd) {
    shelld_spawn_pkctl(subcmd);
}

static GtkWidget *g_menu_3d = NULL;
static void on_menu_3d_brain(GtkMenuItem *it, gpointer d) { (void)it; (void)d; spawn_pkctl_cmd("spatial3d"); }
static void on_menu_3d_netmap(GtkMenuItem *it, gpointer d) { (void)it; (void)d; spawn_pkctl_cmd("netmap3d"); }
static void on_click_3d(GtkButton *b, gpointer d) {
    (void)d;
    if (!g_menu_3d) {
        g_menu_3d = gtk_menu_new();
        gtk_style_context_add_class(gtk_widget_get_style_context(g_menu_3d), "pk-bar-menu");
        GtkWidget *mi_brain = gtk_menu_item_new_with_label("◈ Cerveau Virtuel 3D");
        GtkWidget *mi_net = gtk_menu_item_new_with_label("◉ Map Réseau 3D");
        g_signal_connect(mi_brain, "activate", G_CALLBACK(on_menu_3d_brain), NULL);
        g_signal_connect(mi_net, "activate", G_CALLBACK(on_menu_3d_netmap), NULL);
        gtk_menu_shell_append(GTK_MENU_SHELL(g_menu_3d), mi_brain);
        gtk_menu_shell_append(GTK_MENU_SHELL(g_menu_3d), mi_net);
        gtk_menu_attach_to_widget(GTK_MENU(g_menu_3d), GTK_WIDGET(b), NULL);
        gtk_widget_show_all(g_menu_3d);
    }
    int is_bot = (strcmp(shelld_bar_cfg_get()->position, "bottom") == 0);
    gtk_menu_popup_at_widget(
        GTK_MENU(g_menu_3d),
        GTK_WIDGET(b),
        is_bot ? GDK_GRAVITY_NORTH_WEST : GDK_GRAVITY_SOUTH_WEST,
        is_bot ? GDK_GRAVITY_SOUTH_WEST : GDK_GRAVITY_NORTH_WEST,
        NULL
    );
}
static void on_click_clock(GtkButton *b, gpointer d) { (void)b; (void)d; spawn_pkctl_cmd("clock"); }
static void on_click_ram(GtkButton *b, gpointer d) { (void)b; (void)d; spawn_pkctl_cmd("perf"); }
static void on_click_net(GtkButton *b, gpointer d) { (void)b; (void)d; spawn_pkctl_cmd("net"); }
static void on_click_vol(GtkButton *b, gpointer d) { (void)b; (void)d; spawn_pkctl_cmd("audio"); }
static void on_click_settings(GtkButton *b, gpointer d) { (void)b; (void)d; spawn_pkctl_cmd("settings"); }
static void on_click_power(GtkButton *b, gpointer d) { (void)b; (void)d; spawn_pkctl_cmd("power"); }
static void on_click_notif(GtkButton *b, gpointer d) { (void)b; (void)d; shelld_notify_toggle_center(); }

static gboolean on_vol_press(GtkWidget *w, GdkEventButton *ev, gpointer d) {
    (void)w; (void)d;
    if (ev->button == 2 || ev->button == 3) {
        char *argv[] = {"wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle", NULL};
        shelld_spawn_detached(argv);
        refresh_bar(1);
        return TRUE;
    }
    return FALSE;
}

static gboolean on_notif_press(GtkWidget *w, GdkEventButton *ev, gpointer d) {
    (void)w; (void)d;
    if (ev->button == 3) {
        (void)shelld_notify_toggle_dnd();
        return TRUE;
    }
    return FALSE;
}

static gboolean on_bar_scroll(GtkWidget *w, GdkEventScroll *ev, gpointer d) {
    (void)w; (void)d;
    if (ev->direction == GDK_SCROLL_UP) {
        char *argv[] = {"wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", "5%+", NULL};
        shelld_spawn_detached(argv);
    } else if (ev->direction == GDK_SCROLL_DOWN) {
        char *argv[] = {"wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "5%-", NULL};
        shelld_spawn_detached(argv);
    }
    return TRUE;
}

void shelld_bar_on_theme_changed(void) {
    apply_bar_css();
    BarIcon *icos[7] = {&g_ico_ram, &g_ico_net, &g_ico_vol, &g_ico_bat, &g_ico_notif, &g_ico_menu, &g_ico_power};
    for (int i = 0; i < 7; i++) if (icos[i]->da) gtk_widget_queue_draw(icos[i]->da);
    if (g_wave_da) gtk_widget_queue_draw(g_wave_da);
    if (g_win) gtk_widget_queue_draw(g_win);
}

void shelld_bar_on_cfg_changed(void) {
    if (!g_win) return;
    const PkBarCfg *bc = shelld_bar_cfg_get();
    if (strcmp(g_last_applied_pos, bc->position) != 0) {
        int is_bot = (strcmp(bc->position, "bottom") == 0);
        gtk_layer_set_anchor(GTK_WINDOW(g_win), GTK_LAYER_SHELL_EDGE_TOP, !is_bot);
        gtk_layer_set_anchor(GTK_WINDOW(g_win), GTK_LAYER_SHELL_EDGE_BOTTOM, is_bot);
        snprintf(g_last_applied_pos, sizeof(g_last_applied_pos), "%s", bc->position);
    }
    if (!g_fullscreen) gtk_layer_set_exclusive_zone(GTK_WINDOW(g_win), normal_exclusive_zone());
    apply_bar_css();
    gtk_widget_queue_draw(g_win);
}

int shelld_bar_init(void) {
    int mh = 900;
    shelld_get_monitor_size(&g_mon_w, &mh);
    const PkBarCfg *bc = shelld_bar_cfg_get();
    snprintf(g_last_applied_pos, sizeof(g_last_applied_pos), "%s", bc->position);

    g_css = gtk_css_provider_new();
    g_win = gtk_window_new(GTK_WINDOW_TOPLEVEL);
    gtk_window_set_title(GTK_WINDOW(g_win), "PROJECT_K // BAR");
    gtk_window_set_decorated(GTK_WINDOW(g_win), FALSE);
    gtk_window_set_keep_above(GTK_WINDOW(g_win), TRUE);
    gtk_window_set_accept_focus(GTK_WINDOW(g_win), FALSE);
    gtk_window_set_skip_taskbar_hint(GTK_WINDOW(g_win), TRUE);
    gtk_window_set_skip_pager_hint(GTK_WINDOW(g_win), TRUE);
    gtk_widget_set_app_paintable(g_win, TRUE);
    gtk_style_context_add_class(gtk_widget_get_style_context(g_win), "pk-bar-win");

    GdkScreen *scr = gtk_widget_get_screen(g_win);
    if (scr) {
        if (gdk_screen_is_composited(scr)) {
            GdkVisual *vis = gdk_screen_get_rgba_visual(scr);
            if (vis) gtk_widget_set_visual(g_win, vis);
        }
        gtk_style_context_add_provider_for_screen(
            scr, GTK_STYLE_PROVIDER(g_css), GTK_STYLE_PROVIDER_PRIORITY_APPLICATION + 3
        );
    }

    gtk_layer_init_for_window(GTK_WINDOW(g_win));
    gtk_layer_set_namespace(GTK_WINDOW(g_win), "pk-bar");
    gtk_layer_set_layer(GTK_WINDOW(g_win), GTK_LAYER_SHELL_LAYER_TOP);
    int is_bot = (strcmp(bc->position, "bottom") == 0);
    gtk_layer_set_anchor(GTK_WINDOW(g_win), is_bot ? GTK_LAYER_SHELL_EDGE_BOTTOM : GTK_LAYER_SHELL_EDGE_TOP, TRUE);
    gtk_layer_set_anchor(GTK_WINDOW(g_win), GTK_LAYER_SHELL_EDGE_LEFT, TRUE);
    gtk_layer_set_anchor(GTK_WINDOW(g_win), GTK_LAYER_SHELL_EDGE_RIGHT, TRUE);
    gtk_layer_set_exclusive_zone(GTK_WINDOW(g_win), normal_exclusive_zone());

    apply_bar_css();

    g_root = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 0);
    gtk_style_context_add_class(gtk_widget_get_style_context(g_root), "pk-bar-root");
    gtk_container_add(GTK_CONTAINER(g_win), g_root);

    g_inner = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 6);
    gtk_widget_set_valign(g_inner, GTK_ALIGN_CENTER);
    gtk_box_pack_start(GTK_BOX(g_root), g_inner, TRUE, TRUE, 0);

    /* Gauche */
    GtkWidget *left = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 6);
    gtk_widget_set_valign(left, GTK_ALIGN_CENTER);
    g_ws_group = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 2);
    gtk_style_context_add_class(gtk_widget_get_style_context(g_ws_group), "pk-ws-group");
    gtk_widget_set_valign(g_ws_group, GTK_ALIGN_CENTER);
    g_ws_badge = g_object_ref_sink(gtk_label_new(""));
    gtk_widget_set_margin_start(g_ws_badge, 4);
    gtk_widget_set_margin_end(g_ws_badge, 4);
    g_pop_ws[0] = 1;
    rebuild_ws_strip(1, g_pop_ws, 1);
    gtk_box_pack_start(GTK_BOX(left), g_ws_group, FALSE, FALSE, 0);

    GtkWidget *btn_3d = gtk_button_new_with_label("◈ 3D");
    gtk_widget_set_can_focus(btn_3d, FALSE);
    gtk_style_context_add_class(gtk_widget_get_style_context(btn_3d), "pk-bar-pill-btn");
    gtk_widget_set_valign(btn_3d, GTK_ALIGN_CENTER);
    gtk_widget_set_tooltip_text(btn_3d, "Mode 3D : Cerveau Virtuel · Map Réseau 3D");
    g_signal_connect(btn_3d, "clicked", G_CALLBACK(on_click_3d), NULL);
    gtk_box_pack_start(GTK_BOX(left), btn_3d, FALSE, FALSE, 0);

    g_tasks_box = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 4);
    gtk_widget_set_valign(g_tasks_box, GTK_ALIGN_CENTER);
    gtk_box_pack_start(GTK_BOX(left), g_tasks_box, FALSE, FALSE, 4);
    gtk_box_pack_start(GTK_BOX(g_inner), left, FALSE, FALSE, 0);

    /* Centre géométrique exact */
    char clk[64];
    format_clock_fr(clk, sizeof(clk), NULL);
    g_lbl_clock = gtk_label_new(clk);
    gtk_style_context_add_class(gtk_widget_get_style_context(g_lbl_clock), "pk-bar-clock");
    GtkWidget *btn_clock = gtk_button_new();
    gtk_widget_set_can_focus(btn_clock, FALSE);
    gtk_style_context_add_class(gtk_widget_get_style_context(btn_clock), "pk-bar-clock-btn");
    gtk_widget_set_valign(btn_clock, GTK_ALIGN_CENTER);
    gtk_widget_set_tooltip_text(btn_clock, "Ouvrir Calendrier & Pomodoro");
    gtk_container_add(GTK_CONTAINER(btn_clock), g_lbl_clock);
    g_signal_connect(btn_clock, "clicked", G_CALLBACK(on_click_clock), NULL);
    gtk_box_set_center_widget(GTK_BOX(g_inner), btn_clock);

    /* Droite */
    GtkWidget *right = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 5);
    gtk_widget_set_valign(right, GTK_ALIGN_CENTER);

    GtkWidget *ram_in = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 4);
    gtk_box_pack_start(GTK_BOX(ram_in), init_bar_icon(&g_ico_ram, "ram"), FALSE, FALSE, 0);
    g_lbl_ram = gtk_label_new("0%");
    gtk_box_pack_start(GTK_BOX(ram_in), g_lbl_ram, FALSE, FALSE, 0);
    g_btn_ram = gtk_button_new();
    gtk_widget_set_can_focus(g_btn_ram, FALSE);
    gtk_style_context_add_class(gtk_widget_get_style_context(g_btn_ram), "pk-bar-pill-btn");
    gtk_widget_set_valign(g_btn_ram, GTK_ALIGN_CENTER);
    gtk_container_add(GTK_CONTAINER(g_btn_ram), ram_in);
    g_signal_connect(g_btn_ram, "clicked", G_CALLBACK(on_click_ram), NULL);
    gtk_box_pack_start(GTK_BOX(right), g_btn_ram, FALSE, FALSE, 0);

    g_btn_wifi = gtk_button_new();
    gtk_widget_set_can_focus(g_btn_wifi, FALSE);
    gtk_style_context_add_class(gtk_widget_get_style_context(g_btn_wifi), "pk-bar-icon-btn");
    gtk_widget_set_valign(g_btn_wifi, GTK_ALIGN_CENTER);
    gtk_container_add(GTK_CONTAINER(g_btn_wifi), init_bar_icon(&g_ico_net, "net"));
    g_signal_connect(g_btn_wifi, "clicked", G_CALLBACK(on_click_net), NULL);
    gtk_box_pack_start(GTK_BOX(right), g_btn_wifi, FALSE, FALSE, 0);

    GtkWidget *vol_in = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 4);
    gtk_box_pack_start(GTK_BOX(vol_in), init_bar_icon(&g_ico_vol, "vol"), FALSE, FALSE, 0);
    g_lbl_vol = gtk_label_new("70%");
    gtk_box_pack_start(GTK_BOX(vol_in), g_lbl_vol, FALSE, FALSE, 0);
    g_wave_da = gtk_drawing_area_new();
    gtk_widget_set_size_request(g_wave_da, 28, 14);
    gtk_widget_set_no_show_all(g_wave_da, TRUE);
    g_signal_connect(g_wave_da, "draw", G_CALLBACK(on_wave_draw), NULL);
    gtk_box_pack_start(GTK_BOX(vol_in), g_wave_da, FALSE, FALSE, 0);
    g_btn_vol = gtk_button_new();
    gtk_widget_set_can_focus(g_btn_vol, FALSE);
    gtk_style_context_add_class(gtk_widget_get_style_context(g_btn_vol), "pk-bar-pill-btn");
    gtk_widget_set_valign(g_btn_vol, GTK_ALIGN_CENTER);
    gtk_container_add(GTK_CONTAINER(g_btn_vol), vol_in);
    g_signal_connect(g_btn_vol, "clicked", G_CALLBACK(on_click_vol), NULL);
    g_signal_connect(g_btn_vol, "button-press-event", G_CALLBACK(on_vol_press), NULL);
    gtk_box_pack_start(GTK_BOX(right), g_btn_vol, FALSE, FALSE, 0);

    g_bat_box = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 4);
    gtk_style_context_add_class(gtk_widget_get_style_context(g_bat_box), "pk-bar-pill");
    gtk_widget_set_valign(g_bat_box, GTK_ALIGN_CENTER);
    gtk_box_pack_start(GTK_BOX(g_bat_box), init_bar_icon(&g_ico_bat, "bat"), FALSE, FALSE, 0);
    g_lbl_bat = gtk_label_new("");
    gtk_widget_set_no_show_all(g_lbl_bat, TRUE);
    gtk_box_pack_start(GTK_BOX(g_bat_box), g_lbl_bat, FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(right), g_bat_box, FALSE, FALSE, 0);

    g_notif_inner = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 0);
    gtk_widget_set_halign(g_notif_inner, GTK_ALIGN_CENTER);
    gtk_box_pack_start(GTK_BOX(g_notif_inner), init_bar_icon(&g_ico_notif, "notif"), FALSE, FALSE, 0);
    g_lbl_notif = gtk_label_new("");
    gtk_widget_set_no_show_all(g_lbl_notif, TRUE);
    gtk_box_pack_start(GTK_BOX(g_notif_inner), g_lbl_notif, FALSE, FALSE, 0);
    g_btn_notif = gtk_button_new();
    gtk_widget_set_can_focus(g_btn_notif, FALSE);
    gtk_style_context_add_class(gtk_widget_get_style_context(g_btn_notif), "pk-bar-icon-btn");
    gtk_widget_set_valign(g_btn_notif, GTK_ALIGN_CENTER);
    gtk_container_add(GTK_CONTAINER(g_btn_notif), g_notif_inner);
    g_signal_connect(g_btn_notif, "clicked", G_CALLBACK(on_click_notif), NULL);
    g_signal_connect(g_btn_notif, "button-press-event", G_CALLBACK(on_notif_press), NULL);
    gtk_box_pack_start(GTK_BOX(right), g_btn_notif, FALSE, FALSE, 0);

    GtkWidget *btn_set = gtk_button_new();
    gtk_widget_set_can_focus(btn_set, FALSE);
    gtk_container_add(GTK_CONTAINER(btn_set), init_bar_icon(&g_ico_menu, "menu"));
    gtk_style_context_add_class(gtk_widget_get_style_context(btn_set), "pk-bar-icon-btn");
    gtk_widget_set_valign(btn_set, GTK_ALIGN_CENTER);
    gtk_widget_set_tooltip_text(btn_set, "Paramètres OS (Super+S)");
    g_signal_connect(btn_set, "clicked", G_CALLBACK(on_click_settings), NULL);
    gtk_box_pack_start(GTK_BOX(right), btn_set, FALSE, FALSE, 0);

    GtkWidget *btn_pwr = gtk_button_new();
    gtk_widget_set_can_focus(btn_pwr, FALSE);
    gtk_container_add(GTK_CONTAINER(btn_pwr), init_bar_icon(&g_ico_power, "power"));
    gtk_style_context_add_class(gtk_widget_get_style_context(btn_pwr), "pk-bar-pwr-btn");
    gtk_widget_set_valign(btn_pwr, GTK_ALIGN_CENTER);
    gtk_widget_set_tooltip_text(btn_pwr, "Alimentation (Veille / Redémarrer / Éteindre)");
    g_signal_connect(btn_pwr, "clicked", G_CALLBACK(on_click_power), NULL);
    gtk_box_pack_start(GTK_BOX(right), btn_pwr, FALSE, FALSE, 0);

    gtk_box_pack_end(GTK_BOX(g_inner), right, FALSE, FALSE, 0);

    gtk_widget_add_events(g_win, GDK_ENTER_NOTIFY_MASK | GDK_LEAVE_NOTIFY_MASK | GDK_SCROLL_MASK);
    g_signal_connect(g_win, "draw", G_CALLBACK(on_bar_draw), NULL);
    g_signal_connect(g_win, "enter-notify-event", G_CALLBACK(on_enter), NULL);
    g_signal_connect(g_win, "leave-notify-event", G_CALLBACK(on_leave), NULL);
    g_signal_connect(g_win, "scroll-event", G_CALLBACK(on_bar_scroll), NULL);

    gtk_window_set_default_size(GTK_WINDOW(g_win), g_mon_w, BAR_EXPANDED_H);
    gtk_widget_show_all(g_win);

    sync_fullscreen_state();
    refresh_bar(1);
    refresh_tasks();
    g_tick_id = g_timeout_add_seconds(1, on_bar_tick, NULL);
    return 0;
}

void shelld_bar_cleanup(void) {
    if (g_tick_id) { g_source_remove(g_tick_id); g_tick_id = 0; }
    if (g_wave_anim_id) { g_source_remove(g_wave_anim_id); g_wave_anim_id = 0; }
    if (g_collapse_timer) { g_source_remove(g_collapse_timer); g_collapse_timer = 0; }
    if (g_task_sync_id) { g_source_remove(g_task_sync_id); g_task_sync_id = 0; }
    if (g_ws_badge) { g_object_unref(g_ws_badge); g_ws_badge = NULL; }
    if (g_win) { gtk_widget_destroy(g_win); g_win = NULL; }
    if (g_css) { g_object_unref(g_css); g_css = NULL; }
}

int shelld_bar_self_test(void) {
    char clk[64];
    format_clock_fr(clk, sizeof(clk), NULL);
    if (!strstr(clk, "·")) return 1;
    if (parse_hypr_ws_event("workspace>>3") != 3) return 2;
    if (parse_hypr_ws_event("workspacev2>>5,5") != 5) return 3;
    if (is_true_fullscreen_mode(1) != 0 || is_true_fullscreen_mode(2) != 1 || is_true_fullscreen_mode(3) != 1) return 4;
    if (read_ram_percent_c() < 0) return 5;
    if (!is_ignored_task_client("PROJECT_K // AVATAR", "pk-shelld")) return 6;
    if (is_ignored_task_client("Terminal", "kitty")) return 7;
    return 0;
}
