/*
 * Project_K — Fond d'écran animé natif C + GTK3 + Cairo (`native/pk-wall.c`)
 * Zéro overhead Python/PyGObject dans la boucle de rendu (compilé automatiquement
 * quand libgtk-3-dev est présent sur la VM ou l'OS cible).
 */
#include <gtk/gtk.h>
#include <cairo.h>
#include <math.h>
#include <stdlib.h>

#define N_NODES 26

typedef struct {
    double x, y, vx, vy;
} Node;

static Node nodes[N_NODES];
static GtkWidget *drawing_area = NULL;

static void init_nodes(int w, int h) {
    srand(42);
    for (int i = 0; i < N_NODES; i++) {
        nodes[i].x = (double)(rand() % (w > 0 ? w : 1920));
        nodes[i].y = (double)(rand() % (h > 0 ? h : 1080));
        nodes[i].vx = (((double)(rand() % 100) / 100.0) - 0.5) * 0.7;
        nodes[i].vy = (((double)(rand() % 100) / 100.0) - 0.5) * 0.7;
    }
}

static gboolean on_draw(GtkWidget *widget, cairo_t *cr, gpointer data) {
    (void)data;
    int w = gtk_widget_get_allocated_width(widget);
    int h = gtk_widget_get_allocated_height(widget);

    cairo_set_source_rgb(cr, 0.0, 0.0, 0.0);
    cairo_paint(cr);

    cairo_set_line_width(cr, 0.8);
    for (int i = 0; i < N_NODES; i++) {
        for (int j = i + 1; j < N_NODES; j++) {
            double dx = nodes[i].x - nodes[j].x;
            double dy = nodes[i].y - nodes[j].y;
            double d2 = dx * dx + dy * dy;
            if (d2 < 160.0 * 160.0) {
                double alpha = 0.22 * (1.0 - sqrt(d2) / 160.0);
                cairo_set_source_rgba(cr, 1.0, 1.0, 1.0, alpha);
                cairo_move_to(cr, nodes[i].x, nodes[i].y);
                cairo_line_to(cr, nodes[j].x, nodes[j].y);
                cairo_stroke(cr);
            }
        }
    }

    cairo_set_source_rgba(cr, 1.0, 1.0, 1.0, 0.45);
    for (int i = 0; i < N_NODES; i++) {
        cairo_arc(cr, nodes[i].x, nodes[i].y, 1.5, 0, 2.0 * M_PI);
        cairo_fill(cr);
    }
    return FALSE;
}

static gboolean on_tick(gpointer data) {
    (void)data;
    if (!drawing_area) return G_SOURCE_CONTINUE;
    int w = gtk_widget_get_allocated_width(drawing_area);
    int h = gtk_widget_get_allocated_height(drawing_area);
    if (w <= 0) w = 1920;
    if (h <= 0) h = 1080;
    for (int i = 0; i < N_NODES; i++) {
        nodes[i].x += nodes[i].vx;
        nodes[i].y += nodes[i].vy;
        if (nodes[i].x < 0 || nodes[i].x > w) nodes[i].vx = -nodes[i].vx;
        if (nodes[i].y < 0 || nodes[i].y > h) nodes[i].vy = -nodes[i].vy;
    }
    gtk_widget_queue_draw(drawing_area);
    return G_SOURCE_CONTINUE;
}

int main(int argc, char **argv) {
    gtk_init(&argc, &argv);
    GtkWidget *win = gtk_window_new(GTK_WINDOW_TOPLEVEL);
    gtk_window_set_title(GTK_WINDOW(win), "PROJECT_K // WALLPAPER");
    gtk_window_set_decorated(GTK_WINDOW(win), FALSE);
    gtk_window_fullscreen(GTK_WINDOW(win));

    drawing_area = gtk_drawing_area_new();
    gtk_container_add(GTK_CONTAINER(win), drawing_area);
    init_nodes(1920, 1080);

    g_signal_connect(drawing_area, "draw", G_CALLBACK(on_draw), NULL);
    g_signal_connect(win, "destroy", G_CALLBACK(gtk_main_quit), NULL);
    g_timeout_add(66, on_tick, NULL);

    gtk_widget_show_all(win);
    gtk_main();
    return 0;
}
