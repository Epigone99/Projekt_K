#!/usr/bin/env python3
"""
Project_K — Lecteur Audio & Musique Minimaliste (`app/pk_media.py`).
Moteur natif GStreamer (`playbin`) avec barre de progression / égaliseur vectoriel Cairo,
file de lecture, recherche instantanée, lecture aléatoire, répétition et contrôle du volume.
"""

from __future__ import annotations

import argparse
import math
import os
from pathlib import Path
import random
import sys
import tempfile
from typing import Any, Dict, List, Optional, Tuple

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

GST_AVAILABLE = False
Gst: Any = None
try:
    gi.require_version("Gst", "1.0")
    from gi.repository import Gst as _Gst  # noqa: E402

    _Gst.init(None)
    Gst = _Gst
    GST_AVAILABLE = True
except Exception:
    pass

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.pk_viewer import BaseMinimalViewerWindow  # noqa: E402
from app.theme_engine import ThemeEngine, _hex_to_rgb  # noqa: E402

AUDIO_EXTS = {".mp3", ".flac", ".ogg", ".opus", ".wav", ".m4a", ".aac", ".wma", ".webm"}


def default_music_dir() -> Path:
    env_d = os.environ.get("PROJECT_K_MUSIC_DIR", "").strip()
    if env_d:
        return Path(os.path.expanduser(env_d)).resolve()
    for cand in (Path.home() / "Musique", Path.home() / "Music", Path.home()):
        if cand.exists() and cand.is_dir():
            return cand.resolve()
    return Path.home().resolve()


def scan_audio_files(root: Path, limit: int = 500) -> List[Path]:
    found: List[Path] = []
    if not root.exists():
        return found
    if root.is_file() and root.suffix.lower() in AUDIO_EXTS:
        return [root.resolve()]
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        for fn in sorted(filenames):
            p = Path(dirpath) / fn
            if p.suffix.lower() in AUDIO_EXTS:
                found.append(p.resolve())
                if len(found) >= limit:
                    return found
    return found


def fmt_mmss(seconds: float) -> str:
    s = max(0, int(seconds))
    m, sec = divmod(s, 60)
    h, m = divmod(m, 60)
    if h > 0:
        return f"{h:d}:{m:02d}:{sec:02d}"
    return f"{m:02d}:{sec:02d}"


class _WaveformSeekBar(Gtk.DrawingArea):
    """Barre de progression wireframe interactive avec barres d'ambiance Cairo."""

    def __init__(self, on_seek: Any) -> None:
        super().__init__()
        self.set_size_request(200, 44)
        self._on_seek = on_seek
        self._fraction: float = 0.0
        self._playing: bool = False
        self._phase: float = 0.0
        self._accent: Tuple[float, float, float] = (1.0, 1.0, 1.0)
        self._muted: Tuple[float, float, float] = (0.6, 0.6, 0.65)
        self.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
        self.connect("draw", self._on_draw)
        self.connect("button-press-event", self._on_click)

    def set_theme_colors(self, accent: Tuple[float, float, float], muted: Tuple[float, float, float]) -> None:
        self._accent = accent
        self._muted = muted
        self.queue_draw()

    def set_state(self, fraction: float, playing: bool) -> None:
        self._fraction = max(0.0, min(1.0, fraction))
        self._playing = playing
        if playing:
            self._phase += 0.35
        self.queue_draw()

    def _on_click(self, _w: Gtk.Widget, ev: Gdk.EventButton) -> bool:
        w = max(1.0, float(self.get_allocated_width()))
        frac = max(0.0, min(1.0, float(ev.x) / w))
        self._fraction = frac
        self.queue_draw()
        if callable(self._on_seek):
            self._on_seek(frac)
        return True

    def _on_draw(self, _w: Gtk.Widget, cr: cairo.Context) -> bool:
        w = float(self.get_allocated_width())
        h = float(self.get_allocated_height())
        bars = max(16, min(72, int(w // 8)))
        step = w / float(bars)
        cy = h / 2.0

        for i in range(bars):
            pos = (i + 0.5) / float(bars)
            amp = 0.25 + 0.65 * abs(math.sin(i * 0.45 + (self._phase if self._playing else 0.0)))
            if not self._playing:
                amp = 0.20 + 0.35 * abs(math.sin(i * 0.62))
            bh = max(4.0, (h - 10.0) * amp)
            x = i * step + 2.0
            bw = max(2.0, step - 4.0)
            if pos <= self._fraction:
                cr.set_source_rgba(*self._accent, 0.92)
            else:
                cr.set_source_rgba(*self._muted, 0.28)
            cr.rectangle(x, cy - bh / 2.0, bw, bh)
            cr.fill()
        return False


class MediaWindow(BaseMinimalViewerWindow):
    def __init__(
        self,
        music_dir: Optional[Path] = None,
        theme_engine: Optional[ThemeEngine] = None,
        standalone: bool = True,
        start_timer: bool = True,
    ) -> None:
        self.music_dir = (music_dir or default_music_dir()).resolve()
        super().__init__(
            self.music_dir,
            "media",
            theme_engine=theme_engine,
            standalone=standalone,
            width=760,
            height=540,
        )
        self.lbl_title.set_text("Média")
        self.set_title("Média")

        self._tracks: List[Path] = []
        self._filtered_tracks: List[Path] = []
        self._cur_idx: int = -1
        self._playing: bool = False
        self._shuffle: bool = False
        self._repeat: bool = False
        self._duration: float = 0.0
        self._position: float = 0.0
        self._timer_id: int = 0
        self._playbin: Any = None

        if GST_AVAILABLE:
            self._playbin = Gst.ElementFactory.make("playbin", "pk_player")
            if self._playbin is not None:
                self._playbin.set_property("volume", 0.8)
                bus = self._playbin.get_bus()
                if bus is not None:
                    bus.add_signal_watch()
                    bus.connect("message::eos", self._on_eos)
                    bus.connect("message::error", self._on_gst_error)

        self._build_controls()
        self._build_ui()
        self._sync_viz_theme()
        self.load_folder(self.music_dir)

        self.connect("key-press-event", self._on_media_key)
        self.connect("destroy", self._on_media_destroy)
        if start_timer:
            self._timer_id = GLib.timeout_add(250, self._poll_playback)

    def _on_base_key_press(self, _widget: Gtk.Widget, event: Gdk.EventKey) -> bool:
        keyname = Gdk.keyval_name(event.keyval) or ""
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        if keyname == "F11":
            self.toggle_fullscreen()
            return True
        if ctrl and keyname in ("q", "Q"):
            self.close_viewer()
            return True
        return False

    def _sync_viz_theme(self) -> None:
        c = self.theme_engine.get_active_theme()["colors"]
        accent = tuple(v / 255.0 for v in _hex_to_rgb(c.get("accent", "#ffffff")))
        muted = tuple(v / 255.0 for v in _hex_to_rgb(c.get("fg_muted", "#a1a1aa")))
        self.seekbar.set_theme_colors(accent, muted)

    def _build_controls(self) -> None:
        btn_dir = Gtk.Button(label="+ dossier")
        btn_dir.get_style_context().add_class("pk-tag")
        btn_dir.set_tooltip_text("Choisir un dossier de musique")
        btn_dir.connect("clicked", lambda *_: self._choose_folder())
        self.controls_box.pack_start(btn_dir, False, False, 0)

    def _build_ui(self) -> None:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        root.set_border_width(10)
        self.body_box.pack_start(root, True, True, 0)

        # Panneau lecture en cours
        now_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        now_card.get_style_context().add_class("pk-settings-section")

        top_info = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.lbl_track = Gtk.Label(label="Aucune piste en cours", xalign=0)
        self.lbl_track.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_track.get_style_context().add_class("pk-accent")
        top_info.pack_start(self.lbl_track, True, True, 0)

        self.lbl_time = Gtk.Label(label="00:00 / 00:00", xalign=1)
        self.lbl_time.get_style_context().add_class("pk-muted")
        top_info.pack_end(self.lbl_time, False, False, 0)
        now_card.pack_start(top_info, False, False, 0)

        self.seekbar = _WaveformSeekBar(on_seek=self._seek_fraction)
        now_card.pack_start(self.seekbar, False, False, 0)

        # Contrôles transport & volume
        ctrl_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)

        btn_prev = Gtk.Button(label="⏮")
        btn_prev.get_style_context().add_class("pk-tag")
        btn_prev.connect("clicked", lambda *_: self.prev_track())
        ctrl_row.pack_start(btn_prev, False, False, 0)

        self.btn_play = Gtk.Button(label="▶ lecture")
        self.btn_play.get_style_context().add_class("pk-tag-active")
        self.btn_play.connect("clicked", lambda *_: self.toggle_play())
        ctrl_row.pack_start(self.btn_play, False, False, 0)

        btn_next = Gtk.Button(label="⏭")
        btn_next.get_style_context().add_class("pk-tag")
        btn_next.connect("clicked", lambda *_: self.next_track())
        ctrl_row.pack_start(btn_next, False, False, 0)

        self.btn_shuffle = Gtk.Button(label="aléatoire")
        self.btn_shuffle.get_style_context().add_class("pk-tag")
        self.btn_shuffle.connect("clicked", lambda *_: self._toggle_shuffle())
        ctrl_row.pack_start(self.btn_shuffle, False, False, 0)

        self.btn_repeat = Gtk.Button(label="boucle")
        self.btn_repeat.get_style_context().add_class("pk-tag")
        self.btn_repeat.connect("clicked", lambda *_: self._toggle_repeat())
        ctrl_row.pack_start(self.btn_repeat, False, False, 0)

        self.vol_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 2)
        self.vol_scale.set_draw_value(False)
        self.vol_scale.set_size_request(110, -1)
        self.vol_scale.set_value(80)
        self.vol_scale.set_tooltip_text("Volume")
        self.vol_scale.connect("value-changed", self._on_volume_changed)
        ctrl_row.pack_end(self.vol_scale, False, False, 0)

        lbl_vol = Gtk.Label(label="vol")
        lbl_vol.get_style_context().add_class("pk-muted")
        ctrl_row.pack_end(lbl_vol, False, False, 2)

        now_card.pack_start(ctrl_row, False, False, 0)
        root.pack_start(now_card, False, False, 0)

        # Recherche & liste des pistes
        self.entry_search = Gtk.Entry()
        self.entry_search.set_width_chars(12)
        self.entry_search.set_placeholder_text("filtrer les pistes audio...")
        self.entry_search.get_style_context().add_class("pk-minimal-entry")
        self.entry_search.connect("changed", lambda *_: self._render_tracks())
        root.pack_start(self.entry_search, False, False, 0)

        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.tracks_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        sc.add(self.tracks_box)
        root.pack_start(sc, True, True, 0)

    def load_folder(self, folder: Path) -> None:
        self.music_dir = folder.resolve()
        self._tracks = scan_audio_files(self.music_dir)
        self._render_tracks()
        self.lbl_status.set_text(f"{len(self._tracks)} piste(s)")
        self.lbl_footer.set_text(
            f"{self.music_dir}  •  GStreamer {'OK' if GST_AVAILABLE else 'indisponible'}"
        )

    def _render_tracks(self) -> None:
        for ch in self.tracks_box.get_children():
            self.tracks_box.remove(ch)
        q = self.entry_search.get_text().strip().lower()
        self._filtered_tracks = [p for p in self._tracks if not q or q in p.name.lower() or q in p.parent.name.lower()]
        if not self._filtered_tracks:
            lbl = Gtk.Label(
                label=f"Aucun fichier audio trouvé dans {self.music_dir}.\nClique sur « + dossier » pour choisir ta bibliothèque.",
                xalign=0,
            )
            lbl.set_line_wrap(True)
            lbl.get_style_context().add_class("pk-muted")
            self.tracks_box.pack_start(lbl, False, False, 8)
        else:
            cur_path = self._tracks[self._cur_idx] if 0 <= self._cur_idx < len(self._tracks) else None
            for p in self._filtered_tracks[:250]:
                is_cur = p == cur_path
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                row.get_style_context().add_class("pk-row-dir" if is_cur else "pk-row-file")
                btn = Gtk.Button(label=f"{'▶ ' if is_cur else '♪ '}{p.stem}")
                btn.set_relief(Gtk.ReliefStyle.NONE)
                for c in btn.get_children():
                    if isinstance(c, Gtk.Label):
                        c.set_xalign(0.0)
                        c.set_ellipsize(Pango.EllipsizeMode.END)
                        c.set_max_width_chars(1)
                btn.get_style_context().add_class("pk-item-dir" if is_cur else "pk-item-file")
                btn.set_tooltip_text(str(p))
                btn.connect("clicked", lambda *_, target=p: self.play_path(target))
                row.pack_start(btn, True, True, 0)

                ext_lbl = Gtk.Label(label=p.suffix.lstrip(".").upper())
                ext_lbl.get_style_context().add_class("pk-muted")
                row.pack_end(ext_lbl, False, False, 4)
                self.tracks_box.pack_start(row, False, False, 0)
        self.tracks_box.show_all()

    def play_path(self, path: Path) -> None:
        if path in self._tracks:
            self._cur_idx = self._tracks.index(path)
        self.lbl_track.set_text(path.stem)
        self._position = 0.0
        self._duration = 0.0
        if self._playbin is not None:
            self._playbin.set_state(Gst.State.NULL)
            self._playbin.set_property("uri", path.as_uri())
            self._playbin.set_state(Gst.State.PLAYING)
            self._playing = True
            self.btn_play.set_label("⏸ pause")
        self._render_tracks()

    def toggle_play(self) -> None:
        if self._cur_idx < 0 and self._tracks:
            self.play_path(self._tracks[0])
            return
        if self._playbin is None:
            return
        if self._playing:
            self._playbin.set_state(Gst.State.PAUSED)
            self._playing = False
            self.btn_play.set_label("▶ lecture")
        else:
            self._playbin.set_state(Gst.State.PLAYING)
            self._playing = True
            self.btn_play.set_label("⏸ pause")

    def next_track(self) -> None:
        if not self._tracks:
            return
        if self._shuffle and len(self._tracks) > 1:
            nxt = random.randrange(len(self._tracks))
        else:
            nxt = (self._cur_idx + 1) % len(self._tracks)
        self.play_path(self._tracks[nxt])

    def prev_track(self) -> None:
        if not self._tracks:
            return
        prv = (self._cur_idx - 1) % len(self._tracks)
        self.play_path(self._tracks[prv])

    def _toggle_shuffle(self) -> None:
        self._shuffle = not self._shuffle
        ctx = self.btn_shuffle.get_style_context()
        ctx.remove_class("pk-tag")
        ctx.remove_class("pk-tag-active")
        ctx.add_class("pk-tag-active" if self._shuffle else "pk-tag")

    def _toggle_repeat(self) -> None:
        self._repeat = not self._repeat
        ctx = self.btn_repeat.get_style_context()
        ctx.remove_class("pk-tag")
        ctx.remove_class("pk-tag-active")
        ctx.add_class("pk-tag-active" if self._repeat else "pk-tag")

    def _on_volume_changed(self, scale: Gtk.Scale) -> None:
        if self._playbin is not None:
            self._playbin.set_property("volume", float(scale.get_value()) / 100.0)

    def _seek_fraction(self, frac: float) -> None:
        if self._playbin is not None and self._duration > 0:
            ns = int(frac * self._duration * Gst.SECOND)
            self._playbin.seek_simple(Gst.Format.TIME, Gst.SeekFlags.FLUSH | Gst.SeekFlags.KEY_UNIT, ns)

    def _poll_playback(self) -> bool:
        if self._playbin is not None and self._playing:
            ok_p, pos = self._playbin.query_position(Gst.Format.TIME)
            ok_d, dur = self._playbin.query_duration(Gst.Format.TIME)
            if ok_d and dur > 0:
                self._duration = float(dur) / float(Gst.SECOND)
            if ok_p and pos >= 0:
                self._position = float(pos) / float(Gst.SECOND)
            frac = (self._position / self._duration) if self._duration > 0 else 0.0
            self.lbl_time.set_text(f"{fmt_mmss(self._position)} / {fmt_mmss(self._duration)}")
            self.seekbar.set_state(frac, True)
        return True

    def _on_eos(self, *_args: Any) -> None:
        if self._repeat and 0 <= self._cur_idx < len(self._tracks):
            self.play_path(self._tracks[self._cur_idx])
        else:
            self.next_track()

    def _on_gst_error(self, _bus: Any, msg: Any) -> None:
        err, _dbg = msg.parse_error()
        self.lbl_footer.set_text(f"erreur audio : {err}")
        self._playing = False
        self.btn_play.set_label("▶ lecture")

    def _choose_folder(self) -> None:
        dlg = Gtk.FileChooserDialog(title="Dossier musique", parent=self, action=Gtk.FileChooserAction.SELECT_FOLDER)
        dlg.set_current_folder(str(self.music_dir))
        dlg.add_buttons("annuler", Gtk.ResponseType.CANCEL, "ouvrir", Gtk.ResponseType.OK)
        if dlg.run() == Gtk.ResponseType.OK:
            fn = dlg.get_filename()
            if fn:
                self.load_folder(Path(fn))
        dlg.destroy()

    def _on_media_key(self, _w: Gtk.Widget, ev: Gdk.EventKey) -> bool:
        if isinstance(self.get_focus(), Gtk.Entry):
            return False
        kn = Gdk.keyval_name(ev.keyval) or ""
        if kn == "space":
            self.toggle_play()
            return True
        if kn == "Right":
            self.next_track()
            return True
        if kn == "Left":
            self.prev_track()
            return True
        return False

    def _on_media_destroy(self, *_args: Any) -> None:
        if self._timer_id:
            GLib.source_remove(self._timer_id)
            self._timer_id = 0
        if self._playbin is not None:
            try:
                self._playbin.set_state(Gst.State.NULL)
            except Exception:
                pass


def run_self_test() -> int:
    assert fmt_mmss(125) == "02:05"
    assert fmt_mmss(3665) == "1:01:05"
    with tempfile.TemporaryDirectory(prefix="pk_media_st_") as td:
        p = Path(td) / "track.mp3"
        p.write_bytes(b"")
        found = scan_audio_files(Path(td))
        assert found == [p.resolve()]
    print(f"MEDIA SELF-TEST OK (gst={GST_AVAILABLE})")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Project_K — Lecteur Audio Minimaliste")
    parser.add_argument("path", nargs="?", default=None, help="Dossier ou fichier audio")
    parser.add_argument("--check", "--self-test", dest="self_test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return run_self_test()
    target = Path(os.path.expanduser(args.path)) if args.path else None
    win = MediaWindow(music_dir=target, standalone=True)
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
