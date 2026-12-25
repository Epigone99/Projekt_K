#!/usr/bin/env python3
"""
Project_K — Terminal Minimaliste avec Barre de Titre Style GNOME (`app/pk_term.py`).
Basé sur Vte.Terminal + BaseMinimalViewerWindow (HeaderBar native avec −, □, ×,
déplacement à la souris, redimensionnement 8 bords, onglets multiples et thème synchronisé).
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
from typing import Any, List, Optional

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

VTE_AVAILABLE = False
Vte: Any = None
try:
    gi.require_version("Vte", "2.91")
    from gi.repository import Vte as _Vte  # noqa: E402

    Vte = _Vte
    VTE_AVAILABLE = True
except (ValueError, ImportError):
    pass

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.pk_viewer import BaseMinimalViewerWindow  # noqa: E402
from app.theme_engine import ThemeEngine, _hex_to_rgb  # noqa: E402


def default_terminal_start_dir() -> Path:
    home_sub = Path.home() / "Home"
    if home_sub.is_dir():
        return home_sub.resolve()
    return Path.home().resolve()


class TerminalWindow(BaseMinimalViewerWindow):
    def __init__(
        self,
        theme_engine: Optional[ThemeEngine] = None,
        standalone: bool = True,
        start_dir: Optional[Path] = None,
    ) -> None:
        super().__init__(
            Path("terminal"),
            "terminal",
            theme_engine=theme_engine,
            standalone=standalone,
            width=860,
            height=540,
        )
        self.lbl_title.set_text("Terminal")
        self.set_title("Terminal")
        self._start_dir = start_dir.resolve() if start_dir is not None else default_terminal_start_dir()
        self._tabs: List[Any] = []
        self._font_scale: float = 1.0

        btn_clear = Gtk.Button(label="clear")
        btn_clear.get_style_context().add_class("pk-ghost")
        btn_clear.set_can_focus(False)
        btn_clear.set_tooltip_text("Effacer le terminal actif (Ctrl+Shift+K)")
        btn_clear.connect("clicked", lambda *_: self.clear_current_tab())
        self.controls_box.pack_start(btn_clear, False, False, 0)

        btn_new = Gtk.Button(label="+ onglet")
        btn_new.get_style_context().add_class("pk-tag")
        btn_new.set_can_focus(False)
        btn_new.set_tooltip_text("Nouvel onglet terminal (Ctrl+Shift+T)")
        btn_new.connect("clicked", lambda *_: self.new_tab())
        self.controls_box.pack_start(btn_new, False, False, 0)

        # Barre d'onglets discrète (visible dès 2 onglets)
        self.tab_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.tab_bar.set_margin_bottom(4)
        self.tab_bar.set_no_show_all(True)
        self.tab_bar.hide()
        self.body_box.pack_start(self.tab_bar, False, False, 0)

        self.notebook = Gtk.Notebook()
        self.notebook.set_show_tabs(False)
        self.notebook.set_show_border(False)
        self.body_box.pack_start(self.notebook, True, True, 0)

        self.connect("key-press-event", self._on_term_key)
        self.new_tab(cwd=self._start_dir)

    def _on_base_key_press(self, _widget: Gtk.Widget, event: Gdk.EventKey) -> bool:
        # Ne pas intercepter Escape / Ctrl+W / Ctrl+Q dans un terminal (ex: nvim, tmux, bash)
        keyname = Gdk.keyval_name(event.keyval) or ""
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        shift = bool(event.state & Gdk.ModifierType.SHIFT_MASK)
        if keyname == "F11":
            self.toggle_fullscreen()
            return True
        if ctrl and shift and keyname in ("q", "Q"):
            self.close_viewer()
            return True
        return False

    def new_tab(self, cwd: Optional[Path] = None) -> None:
        if not VTE_AVAILABLE:
            lbl = Gtk.Label(label="VTE 2.91 indisponible.")
            self.notebook.append_page(lbl, None)
            self.notebook.show_all()
            return

        term = Vte.Terminal()
        term.set_size(40, 12)
        term.set_scrollback_lines(3000)
        term.set_audible_bell(False)
        term.set_font(Pango.FontDescription("Monospace 10"))
        term.set_font_scale(self._font_scale)

        theme = self.theme_engine.get_active_theme()
        c = theme["colors"]
        r, g, b = c["bg_rgb"]
        fr, fg_c, fb = _hex_to_rgb(c.get("fg", "#f4f4f5"), (244, 244, 245))
        op = self.theme_engine.get_opacity()
        bg_rgba = Gdk.RGBA(r / 255.0, g / 255.0, b / 255.0, op)
        fg_rgba = Gdk.RGBA(fr / 255.0, fg_c / 255.0, fb / 255.0, 1.0)
        term.set_color_background(bg_rgba)
        term.set_color_foreground(fg_rgba)

        shell = os.environ.get("SHELL", "/bin/bash")
        try:
            import pwd
            pw_shell = pwd.getpwuid(os.getuid()).pw_shell
            if pw_shell and Path(pw_shell).exists():
                shell = pw_shell
        except Exception:
            pass
        if not Path(shell).exists():
            shell = "/bin/sh"
        env_map = os.environ.copy()
        env_map["SHELL"] = shell
        env_map["TERM"] = "xterm-256color"
        env_map["COLORTERM"] = "truecolor"
        target_cwd = str((cwd or self._start_dir).resolve())
        try:
            term.spawn_sync(
                Vte.PtyFlags.DEFAULT,
                target_cwd,
                [shell],
                [f"{k}={v}" for k, v in env_map.items()],
                GLib.SpawnFlags.DEFAULT,
                None,
                None,
            )
        except Exception:
            pass

        term.connect("child-exited", lambda t, *_: self._on_child_exit(t))
        term.connect("window-title-changed", lambda *_: self._rebuild_tab_bar())
        idx = self.notebook.append_page(term, None)
        self._tabs.append(term)
        self.notebook.show_all()
        self.notebook.set_current_page(idx)
        self._rebuild_tab_bar()
        self._update_title()
        term.grab_focus()

    def clear_current_tab(self) -> None:
        cur = self.notebook.get_current_page()
        if 0 <= cur < len(self._tabs) and VTE_AVAILABLE:
            self._tabs[cur].reset(True, True)
            self._tabs[cur].feed_child(b"\x0c")

    def _adjust_font_scale(self, delta: Optional[float]) -> None:
        self._font_scale = 1.0 if delta is None else max(0.6, min(2.2, round(self._font_scale + delta, 2)))
        for t in self._tabs:
            if VTE_AVAILABLE:
                t.set_font_scale(self._font_scale)
        self.lbl_footer.set_text(f"zoom {int(round(self._font_scale * 100))}%  •  Ctrl+Shift+T onglet  •  Ctrl+Shift+W fermer")

    def _switch_tab(self, idx: int) -> None:
        if 0 <= idx < len(self._tabs):
            self.notebook.set_current_page(idx)
            self._rebuild_tab_bar()
            self._update_title()
            self._tabs[idx].grab_focus()

    def _rebuild_tab_bar(self) -> None:
        for ch in self.tab_bar.get_children():
            self.tab_bar.remove(ch)
        if len(self._tabs) <= 1:
            self.tab_bar.hide()
            return
        cur = self.notebook.get_current_page()
        for i, term in enumerate(self._tabs):
            raw_title = (term.get_window_title() if VTE_AVAILABLE else None) or f"shell {i + 1}"
            short_title = raw_title.split(":")[-1].strip() or f"shell {i + 1}"
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
            btn = Gtk.Button(label=f"{i + 1}: {short_title[:22]}")
            btn.set_can_focus(False)
            btn.get_style_context().add_class("pk-tag-active" if i == cur else "pk-tag")
            btn.connect("clicked", lambda *_, page=i: self._switch_tab(page))
            row.pack_start(btn, False, False, 0)
            bx = Gtk.Button(label="×")
            bx.set_can_focus(False)
            bx.get_style_context().add_class("pk-ghost")
            bx.connect("clicked", lambda *_, t=term: self._on_child_exit(t))
            row.pack_start(bx, False, False, 0)
            self.tab_bar.pack_start(row, False, False, 0)
        self.tab_bar.show()
        self.tab_bar.show_all()

    def _on_child_exit(self, term: Any) -> None:
        if len(self._tabs) <= 1:
            self.close_viewer()
            return
        if term in self._tabs:
            idx = self._tabs.index(term)
            self._tabs.pop(idx)
            self.notebook.remove_page(idx)
            self._rebuild_tab_bar()
            self._update_title()

    def _update_title(self) -> None:
        n = len(self._tabs)
        cur = self.notebook.get_current_page() + 1
        self.lbl_title.set_text(f"Terminal ({cur}/{n})" if n > 1 else "Terminal")
        self.lbl_footer.set_text(
            f"zoom {int(round(self._font_scale * 100))}%  •  Ctrl+Shift+T onglet  •  Ctrl+Shift+W fermer  •  Ctrl+Shift+K clear"
        )

    def _on_term_key(self, _w: Gtk.Widget, ev: Gdk.EventKey) -> bool:
        ctrl = bool(ev.state & Gdk.ModifierType.CONTROL_MASK)
        shift = bool(ev.state & Gdk.ModifierType.SHIFT_MASK)
        kv = ev.keyval
        if ctrl and shift and kv in (Gdk.KEY_t, Gdk.KEY_T):
            self.new_tab()
            return True
        if ctrl and shift and kv in (Gdk.KEY_w, Gdk.KEY_W):
            cur = self.notebook.get_current_page()
            if 0 <= cur < len(self._tabs):
                self._on_child_exit(self._tabs[cur])
            return True
        if ctrl and shift and kv in (Gdk.KEY_k, Gdk.KEY_K):
            self.clear_current_tab()
            return True
        if ctrl and shift and kv in (Gdk.KEY_c, Gdk.KEY_C):
            cur = self.notebook.get_current_page()
            if 0 <= cur < len(self._tabs) and VTE_AVAILABLE:
                self._tabs[cur].copy_clipboard_format(Vte.Format.TEXT)
            return True
        if ctrl and shift and kv in (Gdk.KEY_v, Gdk.KEY_V):
            cur = self.notebook.get_current_page()
            if 0 <= cur < len(self._tabs) and VTE_AVAILABLE:
                self._tabs[cur].paste_clipboard()
            return True
        if ctrl and kv in (Gdk.KEY_plus, Gdk.KEY_equal, Gdk.KEY_KP_Add):
            self._adjust_font_scale(0.1)
            return True
        if ctrl and kv in (Gdk.KEY_minus, Gdk.KEY_KP_Subtract):
            self._adjust_font_scale(-0.1)
            return True
        if ctrl and kv in (Gdk.KEY_0, Gdk.KEY_KP_0):
            self._adjust_font_scale(None)
            return True
        if ctrl and kv == Gdk.KEY_Tab:
            if len(self._tabs) > 1:
                nxt = (self.notebook.get_current_page() + 1) % len(self._tabs)
                self._switch_tab(nxt)
            return True
        return False


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Project_K — Terminal Minimaliste")
    parser.add_argument("--self-test", "--check", dest="self_test", action="store_true")
    parser.add_argument("--cwd", type=str, default=None, help="Dossier de démarrage")
    args = parser.parse_args(argv)
    if args.self_test:
        print(f"TERMINAL SELF-TEST OK (vte={VTE_AVAILABLE})")
        return 0
    start_dir = Path(os.path.expanduser(args.cwd)) if args.cwd else None
    win = TerminalWindow(standalone=True, start_dir=start_dir)
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
