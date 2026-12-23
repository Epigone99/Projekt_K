/*
 * Project_K — Point d'entrée unique de `pk-shelld` (`native/pk-shelld.c`).
 * Un seul processus GTK3/Cairo/LayerShell/GDBus au repos (zéro processus Python résident).
 */
#include "shelld.h"

#include <errno.h>
#include <fcntl.h>
#include <glib-unix.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <unistd.h>

static int g_lock_fd = -1;

static int acquire_single_instance_lock(void) {
    char rdir[96], lpath[128];
    shelld_runtime_dir(rdir, sizeof(rdir));
    snprintf(lpath, sizeof(lpath), "%s/shelld.lock", rdir);
    int fd = open(lpath, O_CREAT | O_RDWR, 0600);
    if (fd < 0) return -1;
    if (flock(fd, LOCK_EX | LOCK_NB) != 0) {
        close(fd);
        return -1;
    }
    char pid_s[32];
    int pn = snprintf(pid_s, sizeof(pid_s), "%ld\n", (long)getpid());
    (void)!ftruncate(fd, 0);
    (void)!write(fd, pid_s, (size_t)pn);
    return fd;
}

static gboolean on_sig_term(gpointer data) {
    (void)data;
    if (gtk_main_level() > 0) gtk_main_quit();
    return G_SOURCE_REMOVE;
}

static gboolean on_sig_usr1(gpointer data) {
    (void)data;
    shelld_reload_all();
    return G_SOURCE_CONTINUE;
}

static int run_self_tests(void) {
    int rc;
    if ((rc = shelld_common_self_test()) != 0) { fprintf(stderr, "common self-test failed: %d\n", rc); return 10 + rc; }
    if ((rc = shelld_wall_self_test()) != 0)   { fprintf(stderr, "wall self-test failed: %d\n", rc); return 20 + rc; }
    if ((rc = shelld_fx_self_test()) != 0)     { fprintf(stderr, "fx self-test failed: %d\n", rc); return 30 + rc; }
    if ((rc = shelld_avatar_self_test()) != 0) { fprintf(stderr, "avatar self-test failed: %d\n", rc); return 40 + rc; }
    if ((rc = shelld_notify_self_test()) != 0) { fprintf(stderr, "notify self-test failed: %d\n", rc); return 50 + rc; }
    if ((rc = shelld_bar_self_test()) != 0)    { fprintf(stderr, "bar self-test failed: %d\n", rc); return 60 + rc; }
    printf("PK-SHELLD SELF-TEST OK\n");
    return 0;
}

int main(int argc, char **argv) {
    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--self-test") == 0 || strcmp(argv[i], "--check") == 0) {
            return run_self_tests();
        }
    }

    g_lock_fd = acquire_single_instance_lock();
    if (g_lock_fd < 0) {
        return 0; /* Une instance pk-shelld tourne déjà */
    }

    gtk_init(&argc, &argv);
    shelld_theme_load();
    shelld_bar_cfg_load();

    (void)shelld_wall_init();
    (void)shelld_notify_init();
    (void)shelld_bar_init();
    (void)shelld_avatar_init();
    (void)shelld_fx_init();
    shelld_start_monitors();

    g_unix_signal_add(SIGTERM, on_sig_term, NULL);
    g_unix_signal_add(SIGINT, on_sig_term, NULL);
    g_unix_signal_add(SIGUSR1, on_sig_usr1, NULL);

    shelld_trim_memory();
    gtk_main();

    shelld_stop_common();
    shelld_fx_cleanup();
    shelld_avatar_cleanup();
    shelld_bar_cleanup();
    shelld_notify_cleanup();
    shelld_wall_cleanup();

    if (g_lock_fd >= 0) { close(g_lock_fd); g_lock_fd = -1; }
    return 0;
}
