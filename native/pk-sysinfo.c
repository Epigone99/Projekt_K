/*
 * Project_K — Collecteur Télémétrie Système Natif C (`native/pk-sysinfo.c`)
 * Lit /proc/meminfo, /proc/loadavg, /proc/uptime et /sys/class/power_supply en < 2 ms.
 */
#define _POSIX_C_SOURCE 200809L
#include <dirent.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static long read_meminfo_kb(const char *key) {
    FILE *f = fopen("/proc/meminfo", "r");
    if (!f) return -1;
    char line[256];
    size_t klen = strlen(key);
    long val = -1;
    while (fgets(line, sizeof(line), f)) {
        if (strncmp(line, key, klen) == 0 && line[klen] == ':') {
            val = strtol(line + klen + 1, NULL, 10);
            break;
        }
    }
    fclose(f);
    return val;
}

static int read_first_line(const char *path, char *buf, size_t sz) {
    FILE *f = fopen(path, "r");
    if (!f) return 0;
    if (!fgets(buf, (int)sz, f)) {
        fclose(f);
        return 0;
    }
    fclose(f);
    size_t n = strlen(buf);
    while (n > 0 && (buf[n - 1] == '\n' || buf[n - 1] == '\r')) {
        buf[--n] = '\0';
    }
    return 1;
}

int main(void) {
    long mem_total = read_meminfo_kb("MemTotal");
    long mem_avail = read_meminfo_kb("MemAvailable");
    int ram_pct = 0;
    if (mem_total > 0 && mem_avail >= 0) {
        ram_pct = (int)(((mem_total - mem_avail) * 100) / mem_total);
    }

    double load1 = 0.0, load5 = 0.0, load15 = 0.0;
    FILE *fl = fopen("/proc/loadavg", "r");
    if (fl) {
        if (fscanf(fl, "%lf %lf %lf", &load1, &load5, &load15) != 3) {
            load1 = load5 = load15 = 0.0;
        }
        fclose(fl);
    }

    double uptime_s = 0.0;
    FILE *fu = fopen("/proc/uptime", "r");
    if (fu) {
        if (fscanf(fu, "%lf", &uptime_s) != 1) uptime_s = 0.0;
        fclose(fu);
    }

    int bat_pct = -1;
    char bat_status[64] = "AC";
    DIR *d = opendir("/sys/class/power_supply");
    if (d) {
        struct dirent *ent;
        while ((ent = readdir(d)) != NULL) {
            if (strncmp(ent->d_name, "BAT", 3) == 0) {
                char p[512], buf[64];
                snprintf(p, sizeof(p), "/sys/class/power_supply/%s/capacity", ent->d_name);
                if (read_first_line(p, buf, sizeof(buf))) {
                    bat_pct = atoi(buf);
                }
                snprintf(p, sizeof(p), "/sys/class/power_supply/%s/status", ent->d_name);
                read_first_line(p, bat_status, sizeof(bat_status));
                break;
            }
        }
        closedir(d);
    }

    printf(
        "{\"ram_percent\":%d,\"mem_total_mb\":%ld,\"mem_used_mb\":%ld,"
        "\"load1\":%.2f,\"load5\":%.2f,\"uptime_s\":%.0f,"
        "\"battery_percent\":%d,\"battery_status\":\"%s\"}\n",
        ram_pct,
        mem_total > 0 ? mem_total / 1024 : 0,
        (mem_total > 0 && mem_avail >= 0) ? (mem_total - mem_avail) / 1024 : 0,
        load1,
        load5,
        uptime_s,
        bat_pct,
        bat_status
    );
    return 0;
}
