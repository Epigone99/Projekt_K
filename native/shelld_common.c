/*
 * Project_K — Utilitaires communs de `pk-shelld` (`native/shelld_common.c`).
 * Thème, config barre, sockets UNIX, moniteurs GFileMonitor, socket2 Hyprland unique,
 * helpers JSON légers et libération mémoire glibc (`malloc_trim(0)`).
 */
#include "shelld.h"

#include <ctype.h>
#include <errno.h>
#include <fcntl.h>
#include <malloc.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <sys/un.h>
#include <unistd.h>

static PkTheme g_theme;
static int g_theme_ready = 0;
static PkBarCfg g_bar_cfg;
static int g_bar_cfg_ready = 0;

static char g_project_root[512] = {0};
static int g_hypr_ev_fd = -1;
static guint g_hypr_ev_watch = 0;
static guint g_hypr_reconnect_id = 0;
static char g_hypr_ev_buf[8192];
static size_t g_hypr_ev_len = 0;

static GFileMonitor *g_mon_theme = NULL;
static GFileMonitor *g_mon_colors = NULL;
static GFileMonitor *g_mon_settings = NULL;
static GFileMonitor *g_mon_bar = NULL;
static guint g_reload_debounce_id = 0;

void shelld_trim_memory(void) {
    (void)malloc_trim(0);
}

void shelld_runtime_dir(char *out, size_t cap) {
    if (!out || cap < 2) return;
    const char *xdg = getenv("XDG_RUNTIME_DIR");
    if (xdg && *xdg) {
        snprintf(out, cap, "%s/project_k", xdg);
    } else {
        snprintf(out, cap, "/tmp/project_k_%u", (unsigned int)getuid());
    }
    mkdir(out, 0700);
}

void shelld_ensure_parent_dir(const char *path) {
    if (!path || !*path) return;
    char tmp[512];
    snprintf(tmp, sizeof(tmp), "%s", path);
    char *slash = strrchr(tmp, '/');
    if (!slash || slash == tmp) return;
    *slash = '\0';
    for (char *p = tmp + 1; *p; p++) {
        if (*p == '/') {
            *p = '\0';
            mkdir(tmp, 0700);
            *p = '/';
        }
    }
    mkdir(tmp, 0700);
}

void shelld_expand_home(const char *src, char *out, size_t cap) {
    if (!out || cap < 1) return;
    out[0] = '\0';
    if (!src || !*src) return;
    if (src[0] == '~' && (src[1] == '/' || src[1] == '\0')) {
        const char *home = getenv("HOME");
        if (home && *home) {
            snprintf(out, cap, "%s%s", home, src + 1);
            return;
        }
    }
    snprintf(out, cap, "%s", src);
}

static int dir_has_app(const char *dir) {
    if (!dir || !*dir) return 0;
    char check[600];
    snprintf(check, sizeof(check), "%s/app/theme_engine.py", dir);
    return access(check, R_OK) == 0;
}

void shelld_resolve_project_root(char *out, size_t cap) {
    if (!out || cap < 2) return;
    if (!g_project_root[0]) {
        char exe_buf[512];
        ssize_t n = readlink("/proc/self/exe", exe_buf, sizeof(exe_buf) - 1);
        if (n > 0) {
            exe_buf[n] = '\0';
            /* Si symlink ~/.local/bin/pk-shelld, realpath() résout vers <root>/native/bin/pk-shelld */
            char real_buf[512];
            if (realpath(exe_buf, real_buf) != NULL) {
                snprintf(exe_buf, sizeof(exe_buf), "%s", real_buf);
            }
            for (int up = 0; up < 3; up++) {
                char *sl = strrchr(exe_buf, '/');
                if (!sl) break;
                *sl = '\0';
            }
            if (dir_has_app(exe_buf)) {
                snprintf(g_project_root, sizeof(g_project_root), "%s", exe_buf);
            }
        }
        if (!g_project_root[0]) {
            const char *home = getenv("HOME");
            if (home && *home) {
                static const char *rels[4] = {
                    "/Project_k",
                    "/Projekt_K",
                    "/Home/PProjets/Project_k",
                    "/.local/share/project_k"
                };
                for (int i = 0; i < 4; i++) {
                    char cand[512];
                    snprintf(cand, sizeof(cand), "%s%s", home, rels[i]);
                    if (dir_has_app(cand)) {
                        snprintf(g_project_root, sizeof(g_project_root), "%s", cand);
                        break;
                    }
                }
            }
        }
        if (!g_project_root[0]) {
            snprintf(g_project_root, sizeof(g_project_root), ".");
        }
    }
    snprintf(out, cap, "%s", g_project_root);
}

void shelld_resolve_pkctl(char *out, size_t cap) {
    char root[512];
    shelld_resolve_project_root(root, sizeof(root));
    const char *home = getenv("HOME");
    char cands[3][600];
    int n_cands = 0;
    snprintf(cands[n_cands++], sizeof(cands[0]), "%s/pkctl", root);
    if (home && *home) {
        snprintf(cands[n_cands++], sizeof(cands[0]), "%s/.local/bin/pkctl", home);
    }
    snprintf(cands[n_cands++], sizeof(cands[0]), "/usr/local/bin/pkctl");

    for (int i = 0; i < n_cands; i++) {
        if (access(cands[i], X_OK) == 0) {
            snprintf(out, cap, "%s", cands[i]);
            return;
        }
    }
    for (int i = 0; i < n_cands; i++) {
        if (access(cands[i], R_OK) == 0) {
            snprintf(out, cap, "%s", cands[i]);
            return;
        }
    }
    snprintf(out, cap, "pkctl");
}

const char *shelld_subcmd_relpath(const char *subcmd) {
    if (!subcmd || !*subcmd) return NULL;
    if (strcmp(subcmd, "settings") == 0)   return "overlay-os/settings/pk-settings.py";
    if (strcmp(subcmd, "wallpicker") == 0) return "overlay-os/wallpaper/pk-wallpicker.py";
    if (strcmp(subcmd, "audio") == 0)     return "overlay-os/audio/pk-audio.py";
    if (strcmp(subcmd, "clock") == 0)     return "app/pk_clock.py";
    if (strcmp(subcmd, "perf") == 0)      return "app/pk_perf.py";
    if (strcmp(subcmd, "net") == 0)       return "overlay-os/net/pk-net.py";
    if (strcmp(subcmd, "power") == 0)     return "overlay-os/power/pk-power.py";
    if (strcmp(subcmd, "spatial3d") == 0) return "overlay-os/spatial/pk-spatial3d.py";
    if (strcmp(subcmd, "netmap3d") == 0)  return "overlay-os/spatial/pk-netmap3d.py";
    if (strcmp(subcmd, "app") == 0)       return "app/main.py";
    if (strcmp(subcmd, "store") == 0)     return "app/pk_store.py";
    if (strcmp(subcmd, "agent") == 0)     return "app/pk_agent.py";
    if (strcmp(subcmd, "vault") == 0)     return "app/pk_vault.py";
    return NULL;
}

int shelld_resolve_subcmd_script(const char *subcmd, char *out, size_t cap) {
    if (!out || cap < 2) return 0;
    out[0] = '\0';
    const char *rel = shelld_subcmd_relpath(subcmd);
    if (!rel) return 0;

    char root[512];
    char cand[640];
    shelld_resolve_project_root(root, sizeof(root));
    snprintf(cand, sizeof(cand), "%s/%s", root, rel);
    if (access(cand, R_OK) == 0) {
        snprintf(out, cap, "%s", cand);
        return 1;
    }

    const char *home = getenv("HOME");
    if (home && *home) {
        snprintf(cand, sizeof(cand), "%s/.config/project_k/%s", home, rel);
        if (access(cand, R_OK) == 0) {
            snprintf(out, cap, "%s", cand);
            return 1;
        }
    }
    return 0;
}

void shelld_spawn_pkctl(const char *subcmd) {
    if (!subcmd || !*subcmd) return;
    char pkctl[600];
    shelld_resolve_pkctl(pkctl, sizeof(pkctl));
    if (pkctl[0] == '/' && access(pkctl, X_OK) == 0) {
        char *argv[] = {pkctl, (char *)subcmd, NULL};
        shelld_spawn_detached(argv);
        return;
    }
    if (pkctl[0] == '/' && access(pkctl, R_OK) == 0) {
        char *argv[] = {"python3", pkctl, (char *)subcmd, NULL};
        shelld_spawn_detached(argv);
        return;
    }
    char script[640];
    if (shelld_resolve_subcmd_script(subcmd, script, sizeof(script))) {
        char *argv[] = {"python3", script, NULL};
        shelld_spawn_detached(argv);
        return;
    }
    char *argv[] = {"pkctl", (char *)subcmd, NULL};
    shelld_spawn_detached(argv);
}

void shelld_spawn_detached(char *const argv[]) {
    if (!argv || !argv[0]) return;
    if (getenv("PROJECT_K_DRY_RUN") && strcmp(getenv("PROJECT_K_DRY_RUN"), "1") == 0) return;
    GError *err = NULL;
    (void)g_spawn_async(
        NULL,
        (gchar **)argv,
        NULL,
        G_SPAWN_SEARCH_PATH | G_SPAWN_STDOUT_TO_DEV_NULL | G_SPAWN_STDERR_TO_DEV_NULL,
        NULL,
        NULL,
        NULL,
        &err
    );
    if (err) {
        fprintf(stderr, "[pk-shelld] spawn failed (%s): %s\n", argv[0], err->message ? err->message : "unknown");
        g_error_free(err);
    }
}

int shelld_setup_unix_server(const char *env_override, const char *filename, char *out_path, size_t out_cap) {
    if (!out_path || out_cap < 16) return -1;
    out_path[0] = '\0';
    const char *env_p = (env_override && *env_override) ? getenv(env_override) : NULL;
    if (env_p && *env_p) {
        int n = snprintf(out_path, out_cap, "%s", env_p);
        if (n <= 0 || (size_t)n >= out_cap) {
            out_path[0] = '\0';
            return -1;
        }
        shelld_ensure_parent_dir(out_path);
    } else {
        char rdir[96];
        shelld_runtime_dir(rdir, sizeof(rdir));
        int n = snprintf(out_path, out_cap, "%s/%s", rdir, filename);
        if (n <= 0 || (size_t)n >= out_cap) {
            out_path[0] = '\0';
            return -1;
        }
    }

    unlink(out_path);
    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) {
        out_path[0] = '\0';
        return -1;
    }

    struct sockaddr_un addr;
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    size_t slen = strlen(out_path);
    if (slen >= sizeof(addr.sun_path)) {
        close(fd);
        out_path[0] = '\0';
        return -1;
    }
    memcpy(addr.sun_path, out_path, slen + 1);
    if (bind(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
        close(fd);
        out_path[0] = '\0';
        return -1;
    }
    chmod(out_path, 0600);
    if (listen(fd, 16) != 0) {
        close(fd);
        unlink(out_path);
        out_path[0] = '\0';
        return -1;
    }
    fcntl(fd, F_SETFL, O_NONBLOCK);
    return fd;
}

void shelld_get_monitor_size(int *out_w, int *out_h) {
    int mw = 1440, mh = 900;
    GdkDisplay *disp = gdk_display_get_default();
    if (disp) {
        GdkMonitor *mon = gdk_display_get_primary_monitor(disp);
        if (!mon) mon = gdk_display_get_monitor(disp, 0);
        if (mon) {
            GdkRectangle g;
            gdk_monitor_get_geometry(mon, &g);
            if (g.width >= 320 && g.height >= 240) {
                mw = g.width;
                mh = g.height;
            }
        }
    }
    if (out_w) *out_w = mw;
    if (out_h) *out_h = mh;
}

int shelld_read_file_text(const char *path, char *buf, size_t cap) {
    if (!path || !buf || cap < 2) return -1;
    FILE *fp = fopen(path, "r");
    if (!fp) return -1;
    size_t n = fread(buf, 1, cap - 1, fp);
    fclose(fp);
    buf[n] = '\0';
    return (int)n;
}

int shelld_write_file_atomic(const char *path, const char *data, size_t len, unsigned int mode) {
    if (!path || !data) return 0;
    shelld_ensure_parent_dir(path);
    char tmp[600];
    snprintf(tmp, sizeof(tmp), "%s.tmp.%ld", path, (long)getpid());
    int fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC, mode);
    if (fd < 0) return 0;
    size_t off = 0;
    while (off < len) {
        ssize_t w = write(fd, data + off, len - off);
        if (w <= 0) {
            if (errno == EINTR) continue;
            close(fd);
            unlink(tmp);
            return 0;
        }
        off += (size_t)w;
    }
    (void)chmod(tmp, mode);
    close(fd);
    if (rename(tmp, path) != 0) {
        unlink(tmp);
        return 0;
    }
    return 1;
}

/* ── Hex & Thème ─────────────────────────────────────────────────────── */
static int hex_digit(int c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

int shelld_parse_hex_rgb(const char *hex, int *r, int *g, int *b) {
    if (!hex || !r || !g || !b) return 0;
    const char *p = hex;
    while (*p && isspace((unsigned char)*p)) p++;
    if (*p == '#') p++;
    if (strlen(p) >= 6) {
        int v[6];
        for (int i = 0; i < 6; i++) {
            v[i] = hex_digit((unsigned char)p[i]);
            if (v[i] < 0) return 0;
        }
        *r = (v[0] << 4) | v[1];
        *g = (v[2] << 4) | v[3];
        *b = (v[4] << 4) | v[5];
        return 1;
    }
    return 0;
}

void shelld_theme_init_defaults(PkTheme *t) {
    memset(t, 0, sizeof(*t));
    t->bg_r = 8; t->bg_g = 8; t->bg_b = 10;
    t->panel_r = 14; t->panel_g = 14; t->panel_b = 18;
    snprintf(t->fg, sizeof(t->fg), "#f4f4f5");
    t->fg_r = 244; t->fg_g = 244; t->fg_b = 245;
    snprintf(t->muted, sizeof(t->muted), "#a1a1aa");
    t->muted_r = 161; t->muted_g = 161; t->muted_b = 170;
    snprintf(t->accent, sizeof(t->accent), "#ffffff");
    t->ac_r = 255; t->ac_g = 255; t->ac_b = 255;
    snprintf(t->sec, sizeof(t->sec), "#71717a");
    t->sec_r = 113; t->sec_g = 113; t->sec_b = 122;
    snprintf(t->danger, sizeof(t->danger), "#ef4444");
    t->dn_r = 239; t->dn_g = 68; t->dn_b = 68;
    t->opacity = 0.84;
    t->border_radius = 2;
    t->window_rounding = 12;
    t->rounded_mode = 1;
}

static void trim_inplace(char *s) {
    size_t n = strlen(s);
    while (n > 0 && isspace((unsigned char)s[n - 1])) s[--n] = '\0';
    char *p = s;
    while (*p && isspace((unsigned char)*p)) p++;
    if (p != s) memmove(s, p, strlen(p) + 1);
}

static void parse_rgb_triplet(const char *val, int *r, int *g, int *b) {
    int tr = 0, tg = 0, tb = 0;
    if (sscanf(val, "%d , %d , %d", &tr, &tg, &tb) == 3) {
        if (tr >= 0 && tr <= 255 && tg >= 0 && tg <= 255 && tb >= 0 && tb <= 255) {
            *r = tr; *g = tg; *b = tb;
        }
    }
}

int shelld_parse_theme_runtime(const char *txt, PkTheme *t) {
    if (!txt || !t) return 0;
    int got = 0;
    const char *p = txt;
    char line[256];
    while (*p) {
        const char *nl = strchr(p, '\n');
        size_t len = nl ? (size_t)(nl - p) : strlen(p);
        if (len >= sizeof(line)) len = sizeof(line) - 1;
        memcpy(line, p, len);
        line[len] = '\0';
        p = nl ? (nl + 1) : (p + len);

        char *eq = strchr(line, '=');
        if (!eq) continue;
        *eq = '\0';
        char *key = line;
        char *val = eq + 1;
        trim_inplace(key);
        trim_inplace(val);
        if (!*key || !*val) continue;

        if (strcmp(key, "bg_rgb") == 0) {
            parse_rgb_triplet(val, &t->bg_r, &t->bg_g, &t->bg_b);
            got = 1;
        } else if (strcmp(key, "panel_rgb") == 0) {
            parse_rgb_triplet(val, &t->panel_r, &t->panel_g, &t->panel_b);
        } else if (strcmp(key, "fg") == 0 && shelld_parse_hex_rgb(val, &t->fg_r, &t->fg_g, &t->fg_b)) {
            snprintf(t->fg, sizeof(t->fg), "%s", val);
        } else if (strcmp(key, "fg_muted") == 0 && shelld_parse_hex_rgb(val, &t->muted_r, &t->muted_g, &t->muted_b)) {
            snprintf(t->muted, sizeof(t->muted), "%s", val);
        } else if (strcmp(key, "accent") == 0 && shelld_parse_hex_rgb(val, &t->ac_r, &t->ac_g, &t->ac_b)) {
            snprintf(t->accent, sizeof(t->accent), "%s", val);
            got = 1;
        } else if (strcmp(key, "accent_secondary") == 0 && shelld_parse_hex_rgb(val, &t->sec_r, &t->sec_g, &t->sec_b)) {
            snprintf(t->sec, sizeof(t->sec), "%s", val);
        } else if (strcmp(key, "danger") == 0 && shelld_parse_hex_rgb(val, &t->dn_r, &t->dn_g, &t->dn_b)) {
            snprintf(t->danger, sizeof(t->danger), "%s", val);
        } else if (strcmp(key, "opacity") == 0) {
            double op = g_ascii_strtod(val, NULL);
            if (op >= 0.15 && op <= 1.0) t->opacity = op;
        } else if (strcmp(key, "border_radius") == 0) {
            int br = (int)strtol(val, NULL, 10);
            if (br >= 0 && br <= 32) t->border_radius = br;
        } else if (strcmp(key, "window_rounding") == 0) {
            int wr = (int)strtol(val, NULL, 10);
            if (wr >= 0 && wr <= 32) t->window_rounding = wr;
        } else if (strcmp(key, "rounding_mode") == 0) {
            t->rounded_mode = (strcmp(val, "sharp") == 0) ? 0 : 1;
        }
    }
    return got;
}

int shelld_parse_hypr_colors(const char *txt, PkTheme *t) {
    if (!txt || !t) return 0;
    int got = 0;
    const char *k = strstr(txt, "col.active_border");
    if (k) {
        const char *q = strstr(k, "rgba(");
        if (q) q += 5;
        else {
            q = strstr(k, "rgb(");
            if (q) q += 4;
        }
        if (q) {
            if (*q == '#') q++;
            int r = 0, g = 0, b = 0;
            if (shelld_parse_hex_rgb(q, &r, &g, &b)) {
                t->ac_r = r; t->ac_g = g; t->ac_b = b;
                snprintf(t->accent, sizeof(t->accent), "#%02x%02x%02x", r, g, b);
                got = 1;
            }
        }
    }
    const char *rp = strstr(txt, "rounding");
    if (rp) {
        const char *eq = strchr(rp, '=');
        if (eq) {
            int rv = (int)strtol(eq + 1, NULL, 10);
            if (rv >= 0 && rv <= 32) {
                t->window_rounding = rv;
                t->rounded_mode = (rv >= 8) ? 1 : 0;
            }
        }
    }
    return got;
}

static int find_newest_file(const char *const rels[], int count, char *out, size_t cap) {
    const char *home = getenv("HOME");
    if (!home || !*home) return 0;
    time_t best = -1;
    out[0] = '\0';
    for (int i = 0; i < count; i++) {
        char cand[512];
        int n = snprintf(cand, sizeof(cand), "%s%s", home, rels[i]);
        if (n <= 0 || (size_t)n >= sizeof(cand)) continue;
        struct stat st;
        if (stat(cand, &st) == 0 && S_ISREG(st.st_mode)) {
            if (best < 0 || st.st_mtime >= best) {
                best = st.st_mtime;
                snprintf(out, cap, "%s", cand);
            }
        }
    }
    return out[0] != '\0';
}

void shelld_theme_load(void) {
    shelld_theme_init_defaults(&g_theme);
    g_theme_ready = 1;

    static const char *rt_rels[3] = {
        "/.config/project_k/overlay-os/theme-runtime.conf",
        "/Project_k/overlay-os/theme-runtime.conf",
        "/Projekt_K/overlay-os/theme-runtime.conf"
    };
    char path[512];
    char buf[4096];
    if (find_newest_file(rt_rels, 3, path, sizeof(path)) && shelld_read_file_text(path, buf, sizeof(buf)) > 0) {
        if (shelld_parse_theme_runtime(buf, &g_theme)) return;
    }

    static const char *hc_rels[3] = {
        "/.config/project_k/overlay-os/hyprland-colors.conf",
        "/.config/hypr/hyprland-colors.conf",
        "/Project_k/overlay-os/hyprland-colors.conf"
    };
    if (find_newest_file(hc_rels, 3, path, sizeof(path)) && shelld_read_file_text(path, buf, sizeof(buf)) > 0) {
        (void)shelld_parse_hypr_colors(buf, &g_theme);
    }
}

const PkTheme *shelld_theme_get(void) {
    if (!g_theme_ready) shelld_theme_load();
    return &g_theme;
}

/* ── Config Barre & FX (`bar.json`) ──────────────────────────────────── */
int shelld_parse_bar_cfg_json(const char *txt, PkBarCfg *cfg) {
    if (!txt || !cfg) return 0;
    char tmp[64];
    if (shelld_json_get_string(txt, "style", tmp, sizeof(tmp))) {
        if (strcmp(tmp, "solid") == 0) {
            snprintf(cfg->style, sizeof(cfg->style), "solid");
        } else if (strcmp(tmp, "floating") == 0) {
            snprintf(cfg->style, sizeof(cfg->style), "floating");
        }
    }
    if (shelld_json_get_string(txt, "position", tmp, sizeof(tmp))) {
        if (strcmp(tmp, "bottom") == 0) {
            snprintf(cfg->position, sizeof(cfg->position), "bottom");
        } else {
            snprintf(cfg->position, sizeof(cfg->position), "top");
        }
    }
    int bval = 1;
    if (shelld_json_get_bool(txt, "show_music_visualizer", &bval)) {
        cfg->show_music_visualizer = bval;
    }
    if (shelld_json_get_string(txt, "fx_style", tmp, sizeof(tmp))) {
        if (strcmp(tmp, "minimal_frame") == 0) cfg->fx_style = PK_FX_STYLE_MINIMAL;
        else if (strcmp(tmp, "off") == 0) cfg->fx_style = PK_FX_STYLE_OFF;
        else cfg->fx_style = PK_FX_STYLE_CYBER_SCAN;
    } else if (shelld_json_get_bool(txt, "ascii_fx_enabled", &bval) && !bval) {
        cfg->fx_style = PK_FX_STYLE_OFF;
    }
    return 1;
}

void shelld_bar_cfg_load(void) {
    snprintf(g_bar_cfg.style, sizeof(g_bar_cfg.style), "floating");
    snprintf(g_bar_cfg.position, sizeof(g_bar_cfg.position), "top");
    g_bar_cfg.show_music_visualizer = 1;
    g_bar_cfg.fx_style = PK_FX_STYLE_CYBER_SCAN;
    g_bar_cfg_ready = 1;

    char path[512];
    const char *env_p = getenv("PROJECT_K_BAR_CFG_PATH");
    if (env_p && *env_p) {
        shelld_expand_home(env_p, path, sizeof(path));
    } else {
        const char *home = getenv("HOME");
        if (!home || !*home) return;
        snprintf(path, sizeof(path), "%s/.config/project_k/bar.json", home);
    }
    char buf[4096];
    if (shelld_read_file_text(path, buf, sizeof(buf)) > 0) {
        (void)shelld_parse_bar_cfg_json(buf, &g_bar_cfg);
    }
}

const PkBarCfg *shelld_bar_cfg_get(void) {
    if (!g_bar_cfg_ready) shelld_bar_cfg_load();
    return &g_bar_cfg;
}

/* ── Hyprland IPC ────────────────────────────────────────────────────── */
int shelld_hypr_sock_path(const char *sock_name, char *out, size_t cap) {
    if (!sock_name || !out || cap < 16) return 0;
    const char *sig = getenv("HYPRLAND_INSTANCE_SIGNATURE");
    if (!sig || !*sig) return 0;
    const char *xdg = getenv("XDG_RUNTIME_DIR");
    char cand[256];
    if (xdg && *xdg) {
        int n = snprintf(cand, sizeof(cand), "%s/hypr/%s/%s", xdg, sig, sock_name);
        if (n > 0 && (size_t)n < cap && access(cand, F_OK) == 0) {
            memcpy(out, cand, (size_t)n + 1);
            return 1;
        }
    }
    {
        int n = snprintf(cand, sizeof(cand), "/tmp/hypr/%s/%s", sig, sock_name);
        if (n > 0 && (size_t)n < cap && access(cand, F_OK) == 0) {
            memcpy(out, cand, (size_t)n + 1);
            return 1;
        }
    }
    return 0;
}

static int hypr_send_recv(const char *payload, char *out, size_t cap) {
    char sp[108];
    if (!shelld_hypr_sock_path(".socket.sock", sp, sizeof(sp))) return -1;
    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) return -1;
    struct timeval tv = {0, 80000};
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));
    struct sockaddr_un addr;
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    snprintf(addr.sun_path, sizeof(addr.sun_path), "%s", sp);
    if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
        close(fd);
        return -1;
    }
    size_t plen = strlen(payload);
    if (write(fd, payload, plen) < 0) {
        close(fd);
        return -1;
    }
    size_t total = 0;
    if (out && cap > 1) {
        ssize_t n;
        while (total < cap - 1 && (n = read(fd, out + total, cap - 1 - total)) > 0) {
            total += (size_t)n;
        }
        out[total] = '\0';
    }
    close(fd);
    return (int)total;
}

int shelld_hypr_query(const char *query, char *out, size_t cap) {
    return hypr_send_recv(query, out, cap) > 0;
}

static int hypr_reply_ok(const char *rep) {
    if (!rep) return 0;
    char low[256];
    size_t i = 0;
    while (rep[i] && i < sizeof(low) - 1) {
        low[i] = (char)tolower((unsigned char)rep[i]);
        i++;
    }
    low[i] = '\0';
    return (strstr(low, "error:") == NULL && strstr(low, "dispatch in lua") == NULL);
}

int shelld_hypr_dispatch(const char *cmd, const char *lua_fallback) {
    char rep[512];
    if (cmd && *cmd && hypr_send_recv(cmd, rep, sizeof(rep)) >= 0 && hypr_reply_ok(rep)) {
        return 1;
    }
    if (lua_fallback && *lua_fallback && hypr_send_recv(lua_fallback, rep, sizeof(rep)) >= 0 && hypr_reply_ok(rep)) {
        return 1;
    }
    return 0;
}

/* ── JSON Helpers légers ─────────────────────────────────────────────── */
int shelld_json_escape(const char *src, char *dst, size_t dst_cap) {
    if (!dst || dst_cap < 2) return 0;
    size_t j = 0;
    if (!src) {
        dst[0] = '\0';
        return 1;
    }
    for (size_t i = 0; src[i] != '\0'; i++) {
        unsigned char ch = (unsigned char)src[i];
        const char *esc = NULL;
        char ubuf[8];
        if (ch == '"') esc = "\\\"";
        else if (ch == '\\') esc = "\\\\";
        else if (ch == '\n') esc = "\\n";
        else if (ch == '\r') esc = "\\r";
        else if (ch == '\t') esc = "\\t";
        else if (ch < 0x20) {
            snprintf(ubuf, sizeof(ubuf), "\\u%04x", ch);
            esc = ubuf;
        }
        if (esc) {
            size_t el = strlen(esc);
            if (j + el >= dst_cap) return 0;
            memcpy(dst + j, esc, el);
            j += el;
        } else {
            if (j + 1 >= dst_cap) return 0;
            dst[j++] = (char)ch;
        }
    }
    dst[j] = '\0';
    return 1;
}

static const char *find_json_key_val(const char *json, const char *key) {
    if (!json || !key || !*key) return NULL;
    char pat[128];
    snprintf(pat, sizeof(pat), "\"%s\"", key);
    const char *p = json;
    while ((p = strstr(p, pat)) != NULL) {
        const char *after = p + strlen(pat);
        while (*after && isspace((unsigned char)*after)) after++;
        if (*after == ':') {
            after++;
            while (*after && isspace((unsigned char)*after)) after++;
            return after;
        }
        p = after;
    }
    return NULL;
}

int shelld_json_get_string(const char *json, const char *key, char *out, size_t out_cap) {
    if (!out || out_cap < 1) return 0;
    out[0] = '\0';
    const char *p = find_json_key_val(json, key);
    if (!p || *p != '"') return 0;
    p++;
    size_t j = 0;
    while (*p && *p != '"') {
        char ch = *p++;
        if (ch == '\\' && *p) {
            char e = *p++;
            if (e == '"') ch = '"';
            else if (e == '\\') ch = '\\';
            else if (e == '/') ch = '/';
            else if (e == 'n') ch = '\n';
            else if (e == 'r') ch = '\r';
            else if (e == 't') ch = '\t';
            else if (e == 'u' && strlen(p) >= 4) {
                char hb[5] = {p[0], p[1], p[2], p[3], '\0'};
                unsigned long cp = strtoul(hb, NULL, 16);
                p += 4;
                if (cp < 0x80 && j + 1 < out_cap) out[j++] = (char)cp;
                else if (cp < 0x800 && j + 2 < out_cap) {
                    out[j++] = (char)(0xC0 | (cp >> 6));
                    out[j++] = (char)(0x80 | (cp & 0x3F));
                } else if (cp >= 0x800 && j + 3 < out_cap) {
                    out[j++] = (char)(0xE0 | (cp >> 12));
                    out[j++] = (char)(0x80 | ((cp >> 6) & 0x3F));
                    out[j++] = (char)(0x80 | (cp & 0x3F));
                }
                continue;
            } else {
                ch = e;
            }
        }
        if (j + 1 < out_cap) out[j++] = ch;
    }
    out[j] = '\0';
    return 1;
}

int shelld_json_get_int(const char *json, const char *key, int *out) {
    const char *p = find_json_key_val(json, key);
    if (!p || !out) return 0;
    if (*p == '"') p++;
    char *endp = NULL;
    long v = strtol(p, &endp, 10);
    if (endp == p) return 0;
    *out = (int)v;
    return 1;
}

int shelld_json_get_longlong(const char *json, const char *key, long long *out) {
    const char *p = find_json_key_val(json, key);
    if (!p || !out) return 0;
    char *endp = NULL;
    long long v = strtoll(p, &endp, 10);
    if (endp == p) return 0;
    *out = v;
    return 1;
}

int shelld_json_get_bool(const char *json, const char *key, int *out) {
    const char *p = find_json_key_val(json, key);
    if (!p || !out) return 0;
    if (strncmp(p, "true", 4) == 0) { *out = 1; return 1; }
    if (strncmp(p, "false", 5) == 0) { *out = 0; return 1; }
    if (*p == '1') { *out = 1; return 1; }
    if (*p == '0') { *out = 0; return 1; }
    return 0;
}

int shelld_json_get_double(const char *json, const char *key, double *out) {
    const char *p = find_json_key_val(json, key);
    if (!p || !out) return 0;
    char *endp = NULL;
    double v = g_ascii_strtod(p, &endp);
    if (endp == p) return 0;
    *out = v;
    return 1;
}

int shelld_json_get_int_pair(const char *json, const char *key, double *a, double *b) {
    const char *p = find_json_key_val(json, key);
    if (!p || *p != '[' || !a || !b) return 0;
    p++;
    char *e1 = NULL;
    long v1 = strtol(p, &e1, 10);
    if (e1 == p) return 0;
    p = e1;
    while (*p && (isspace((unsigned char)*p) || *p == ',')) p++;
    char *e2 = NULL;
    long v2 = strtol(p, &e2, 10);
    if (e2 == p) return 0;
    *a = (double)v1;
    *b = (double)v2;
    return 1;
}

/* ── Reload, Moniteurs & Socket2 Hyprland unique ─────────────────────── */
void shelld_reload_all(void) {
    shelld_theme_load();
    shelld_bar_cfg_load();
    shelld_bar_on_theme_changed();
    shelld_bar_on_cfg_changed();
    shelld_fx_on_theme_changed();
    shelld_avatar_on_theme_changed();
    shelld_notify_on_theme_changed();
}

static gboolean on_reload_debounce(gpointer data) {
    (void)data;
    g_reload_debounce_id = 0;
    shelld_reload_all();
    return G_SOURCE_REMOVE;
}

static void on_file_changed(GFileMonitor *mon, GFile *f, GFile *other, GFileMonitorEvent ev, gpointer data) {
    (void)mon; (void)f; (void)other; (void)data;
    if (ev == G_FILE_MONITOR_EVENT_CHANGED ||
        ev == G_FILE_MONITOR_EVENT_CHANGES_DONE_HINT ||
        ev == G_FILE_MONITOR_EVENT_CREATED ||
        ev == G_FILE_MONITOR_EVENT_MOVED_IN) {
        if (g_reload_debounce_id) g_source_remove(g_reload_debounce_id);
        g_reload_debounce_id = g_timeout_add(60, on_reload_debounce, NULL);
    }
}

static GFileMonitor *watch_path(const char *path) {
    if (!path || !*path) return NULL;
    GFile *gf = g_file_new_for_path(path);
    GError *err = NULL;
    GFileMonitor *m = g_file_monitor_file(gf, G_FILE_MONITOR_NONE, NULL, &err);
    g_object_unref(gf);
    if (err) {
        g_error_free(err);
        return NULL;
    }
    if (m) g_signal_connect(m, "changed", G_CALLBACK(on_file_changed), NULL);
    return m;
}

static gboolean try_connect_hypr_ev(gpointer data);

static void close_hypr_ev(void) {
    if (g_hypr_ev_watch) {
        g_source_remove(g_hypr_ev_watch);
        g_hypr_ev_watch = 0;
    }
    if (g_hypr_ev_fd >= 0) {
        close(g_hypr_ev_fd);
        g_hypr_ev_fd = -1;
    }
    g_hypr_ev_len = 0;
}

static gboolean on_hypr_ev_io(GIOChannel *src, GIOCondition cond, gpointer data) {
    (void)src; (void)data;
    if (cond & (G_IO_HUP | G_IO_ERR)) {
        close_hypr_ev();
        if (!g_hypr_reconnect_id) g_hypr_reconnect_id = g_timeout_add_seconds(2, try_connect_hypr_ev, NULL);
        return G_SOURCE_REMOVE;
    }
    char tmp[1024];
    ssize_t n = read(g_hypr_ev_fd, tmp, sizeof(tmp));
    if (n == 0) {
        close_hypr_ev();
        if (!g_hypr_reconnect_id) g_hypr_reconnect_id = g_timeout_add_seconds(2, try_connect_hypr_ev, NULL);
        return G_SOURCE_REMOVE;
    }
    if (n < 0) {
        if (errno == EAGAIN || errno == EWOULDBLOCK) return G_SOURCE_CONTINUE;
        close_hypr_ev();
        return G_SOURCE_REMOVE;
    }
    if (g_hypr_ev_len + (size_t)n >= sizeof(g_hypr_ev_buf) - 1) g_hypr_ev_len = 0;
    memcpy(g_hypr_ev_buf + g_hypr_ev_len, tmp, (size_t)n);
    g_hypr_ev_len += (size_t)n;
    g_hypr_ev_buf[g_hypr_ev_len] = '\0';

    char *line = g_hypr_ev_buf;
    char *nl;
    while ((nl = strchr(line, '\n')) != NULL) {
        *nl = '\0';
        shelld_bar_on_hypr_event(line);
        shelld_fx_on_hypr_event(line);
        line = nl + 1;
    }
    size_t rem = strlen(line);
    if (rem > 0 && line != g_hypr_ev_buf) memmove(g_hypr_ev_buf, line, rem);
    g_hypr_ev_len = rem;
    return G_SOURCE_CONTINUE;
}

static gboolean try_connect_hypr_ev(gpointer data) {
    (void)data;
    if (g_hypr_ev_fd >= 0) {
        g_hypr_reconnect_id = 0;
        return G_SOURCE_REMOVE;
    }
    char sp[108];
    if (!shelld_hypr_sock_path(".socket2.sock", sp, sizeof(sp))) return G_SOURCE_CONTINUE;
    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) return G_SOURCE_CONTINUE;
    struct sockaddr_un addr;
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    snprintf(addr.sun_path, sizeof(addr.sun_path), "%s", sp);
    if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
        close(fd);
        return G_SOURCE_CONTINUE;
    }
    fcntl(fd, F_SETFL, O_NONBLOCK);
    g_hypr_ev_fd = fd;
    g_hypr_ev_len = 0;
    GIOChannel *ch = g_io_channel_unix_new(fd);
    g_hypr_ev_watch = g_io_add_watch(ch, G_IO_IN | G_IO_HUP | G_IO_ERR, on_hypr_ev_io, NULL);
    g_io_channel_unref(ch);
    g_hypr_reconnect_id = 0;
    return G_SOURCE_REMOVE;
}

void shelld_start_monitors(void) {
    const char *home = getenv("HOME");
    if (home && *home) {
        char p[512];
        snprintf(p, sizeof(p), "%s/.config/project_k/overlay-os/theme-runtime.conf", home);
        g_mon_theme = watch_path(p);
        snprintf(p, sizeof(p), "%s/.config/project_k/overlay-os/hyprland-colors.conf", home);
        g_mon_colors = watch_path(p);
        snprintf(p, sizeof(p), "%s/.config/project_k/settings.json", home);
        g_mon_settings = watch_path(p);
        snprintf(p, sizeof(p), "%s/.config/project_k/bar.json", home);
        g_mon_bar = watch_path(p);
    }
    if (getenv("HYPRLAND_INSTANCE_SIGNATURE")) {
        if (try_connect_hypr_ev(NULL) == G_SOURCE_CONTINUE) {
            g_hypr_reconnect_id = g_timeout_add_seconds(2, try_connect_hypr_ev, NULL);
        }
    }
}

void shelld_stop_common(void) {
    if (g_reload_debounce_id) { g_source_remove(g_reload_debounce_id); g_reload_debounce_id = 0; }
    if (g_hypr_reconnect_id) { g_source_remove(g_hypr_reconnect_id); g_hypr_reconnect_id = 0; }
    close_hypr_ev();
    if (g_mon_theme) { g_file_monitor_cancel(g_mon_theme); g_object_unref(g_mon_theme); g_mon_theme = NULL; }
    if (g_mon_colors) { g_file_monitor_cancel(g_mon_colors); g_object_unref(g_mon_colors); g_mon_colors = NULL; }
    if (g_mon_settings) { g_file_monitor_cancel(g_mon_settings); g_object_unref(g_mon_settings); g_mon_settings = NULL; }
    if (g_mon_bar) { g_file_monitor_cancel(g_mon_bar); g_object_unref(g_mon_bar); g_mon_bar = NULL; }
}

int shelld_common_self_test(void) {
    PkTheme t;
    shelld_theme_init_defaults(&t);
    if (!shelld_parse_theme_runtime(
            "bg_rgb = 10,12,16\naccent = #38bdf8\nopacity = 0.78\nwindow_rounding = 12\nrounding_mode = rounded\n",
            &t)) return 1;
    if (t.bg_r != 10 || t.ac_r != 0x38 || t.ac_g != 0xbd || t.ac_b != 0xf8 || t.window_rounding != 12) return 2;
    PkBarCfg cfg;
    snprintf(cfg.style, sizeof(cfg.style), "floating");
    snprintf(cfg.position, sizeof(cfg.position), "top");
    cfg.show_music_visualizer = 1;
    cfg.fx_style = PK_FX_STYLE_CYBER_SCAN;
    shelld_parse_bar_cfg_json("{\"style\":\"solid\",\"position\":\"bottom\",\"fx_style\":\"minimal_frame\"}", &cfg);
    if (strcmp(cfg.style, "solid") != 0 || strcmp(cfg.position, "bottom") != 0 || cfg.fx_style != PK_FX_STYLE_MINIMAL) return 3;
    char s[64];
    if (!shelld_json_get_string("{\"action\":\"notify\",\"summary\":\"Bonjour \\\"K\\\"\"}", "summary", s, sizeof(s))) return 4;
    if (strcmp(s, "Bonjour \"K\"") != 0) return 5;
    char esc[64];
    if (!shelld_json_escape("a\"b\nc", esc, sizeof(esc)) || strcmp(esc, "a\\\"b\\nc") != 0) return 6;
    const char *p_set = shelld_subcmd_relpath("settings");
    const char *p_aud = shelld_subcmd_relpath("audio");
    const char *p_clk = shelld_subcmd_relpath("clock");
    const char *p_prf = shelld_subcmd_relpath("perf");
    const char *p_net = shelld_subcmd_relpath("net");
    const char *p_pwr = shelld_subcmd_relpath("power");
    const char *p_s3d = shelld_subcmd_relpath("spatial3d");
    const char *p_nm3 = shelld_subcmd_relpath("netmap3d");
    if (!p_set || strcmp(p_set, "overlay-os/settings/pk-settings.py") != 0 ||
        !p_aud || strcmp(p_aud, "overlay-os/audio/pk-audio.py") != 0 ||
        !p_clk || strcmp(p_clk, "app/pk_clock.py") != 0 ||
        !p_prf || strcmp(p_prf, "app/pk_perf.py") != 0 ||
        !p_net || strcmp(p_net, "overlay-os/net/pk-net.py") != 0 ||
        !p_pwr || strcmp(p_pwr, "overlay-os/power/pk-power.py") != 0 ||
        !p_s3d || strcmp(p_s3d, "overlay-os/spatial/pk-spatial3d.py") != 0 ||
        !p_nm3 || strcmp(p_nm3, "overlay-os/spatial/pk-netmap3d.py") != 0 ||
        shelld_subcmd_relpath("inexistant") != NULL) return 7;
    return 0;
}
