#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="$ROOT/native/bin"
mkdir -p "$OUT"

if command -v gcc >/dev/null 2>&1; then
    gcc -O3 -Wall -Wextra -o "$OUT/pk-sysinfo" "$ROOT/native/pk-sysinfo.c"
    echo "[build] pk-sysinfo (C -O3) -> $OUT/pk-sysinfo"

    if command -v pkg-config >/dev/null 2>&1 && pkg-config --exists gtk+-3.0 cairo; then
        gcc -O3 -Wall -Wextra -o "$OUT/pk-wall" "$ROOT/native/pk-wall.c" \
            $(pkg-config --cflags --libs gtk+-3.0 cairo) -lm
        echo "[build] pk-wall (C + GTK3 -O3) -> $OUT/pk-wall"
    else
        echo "[skip] pk-wall (libgtk-3-dev absent sur cet hôte — repli Python actif)"
    fi

    if command -v pkg-config >/dev/null 2>&1 && pkg-config --exists gtk+-3.0 cairo gtk-layer-shell-0; then
        gcc -O3 -Wall -Wextra -o "$OUT/pk-fx" "$ROOT/native/pk-fx.c" \
            $(pkg-config --cflags --libs gtk+-3.0 cairo gtk-layer-shell-0) -lm
        echo "[build] pk-fx (C + GTK3 LayerShell -O3) -> $OUT/pk-fx"

        if pkg-config --exists gdk-pixbuf-2.0; then
            gcc -O3 -Wall -Wextra -o "$OUT/pk-walld" "$ROOT/native/pk-walld.c" \
                $(pkg-config --cflags --libs gtk+-3.0 cairo gdk-pixbuf-2.0 gtk-layer-shell-0) -lm
            echo "[build] pk-walld (C + GTK3 LayerShell -O3) -> $OUT/pk-walld"

            if pkg-config --exists gio-2.0; then
                gcc -O3 -Wall -Wextra -o "$OUT/pk-shelld" \
                    "$ROOT/native/shelld_common.c" \
                    "$ROOT/native/shelld_wall.c" \
                    "$ROOT/native/shelld_fx.c" \
                    "$ROOT/native/shelld_avatar.c" \
                    "$ROOT/native/shelld_notify.c" \
                    "$ROOT/native/shelld_bar.c" \
                    "$ROOT/native/pk-shelld.c" \
                    $(pkg-config --cflags --libs gtk+-3.0 cairo gdk-pixbuf-2.0 gtk-layer-shell-0 gio-2.0) -lm
                echo "[build] pk-shelld (C unifié GTK3 LayerShell + GDBus -O3) -> $OUT/pk-shelld"
            else
                echo "[skip] pk-shelld (gio-2.0 absent)"
            fi
        else
            echo "[skip] pk-walld (gdk-pixbuf-2.0 absent)"
        fi
    else
        echo "[skip] pk-fx (gtk-layer-shell-0 absent sur cet hôte)"
    fi
fi

if command -v rustc >/dev/null 2>&1; then
    rustc -O -o "$OUT/pkctl-fast" "$ROOT/native/pkctl-fast.rs"
    echo "[build] pkctl-fast (Rust -O) -> $OUT/pkctl-fast"
fi
