#!/usr/bin/env python3
"""
Tests unitaires & headless GTK3 pour Fichiers · K v2 (`app/pk_file_ops.py` + `app/main.py`) :
  1. Emplacements XDG standard (`user-dirs.dirs` + fallbacks FR/EN)
  2. Détection disques internes & clés USB (`parse_explorer_lsblk`) + évacuation avant éjection
  3. Multi-sélection (`clic`, `Ctrl+clic`, `Shift+clic`, `Ctrl+A`, `Échap`, rétrocompat `selected_item_path`)
  4. 3 modes de vue (`list`, `grid`, `compact`) + persistance + tri par colonne (`name`/`type`/`size`/`mtime`)
  5. Opérations par lot (`Ctrl+C`/`Ctrl+X`/`Ctrl+V`, collisions, self-into-self, `Ctrl+Z` undo, `Ctrl+D`, corbeille, zip/unzip)
  6. Aperçus riches (image PNG, texte/code, DOCX, archive `.zip`, dossier) + bascule volet `F9`
  7. Propriétés (`inspect_path_properties`, `compute_directory_stats`, `compute_multi_stats`, `chmod`, `SHA-256`)
  8. Drag-and-drop `text/uri-list` (encodage/décodage + drop dossier / corbeille / USB)
  9. Terminal intégré repliable (`F4`) conservant `vte_term` dans un `Gtk.Box` + synchro `cd`
"""

import json
import os
import shutil
import stat
import sys
import tempfile
import time
import unittest
import warnings
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, Gtk

from app.main import ProjectKWindow
from app.pk_file_ops import (
    ThumbnailCache,
    apply_path_permissions,
    batch_compress_items,
    batch_duplicate_items,
    batch_paste_items,
    batch_permanent_delete,
    batch_trash_items,
    build_file_preview_data,
    compute_directory_stats,
    compute_file_sha256,
    compute_multi_stats,
    discover_standard_places,
    empty_trash_dir,
    encode_uri_list_drag,
    extract_archive_to_folder,
    format_bytes_human,
    inspect_path_properties,
    load_image_pixbuf,
    parse_explorer_lsblk,
    parse_uri_list_drop,
    unique_destination_path,
)
from app.pk_viewer import write_docx_text
from app.storage_engine import StorageEngine
from app.theme_engine import ThemeEngine

REPO_SETTINGS_PATH = REPO_ROOT / "config" / "settings.json"
REPO_STATE_PATH = REPO_ROOT / "config" / "storage_state.json"
REPO_THEMES_DIR = REPO_ROOT / "config" / "themes"
GTK_AVAILABLE = Gtk.init_check([])[0]


class TestFileOpsCore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="pk_fops_test_")
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_discover_standard_places_xdg_and_fallback(self) -> None:
        fake_home = self.root / "home"
        cfg_d = fake_home / ".config"
        cfg_d.mkdir(parents=True)
        (fake_home / "BureauCustom").mkdir()
        (fake_home / "Téléchargements").mkdir()
        (fake_home / "Pictures").mkdir()
        (cfg_d / "user-dirs.dirs").write_text(
            'XDG_DESKTOP_DIR="$HOME/BureauCustom"\n'
            'XDG_DOCUMENTS_DIR="$HOME"\n'  # désactivé -> ignoré
            'XDG_DOWNLOAD_DIR="$HOME/Téléchargements"\n',
            encoding="utf-8",
        )
        places = discover_standard_places(fake_home)
        names = [p["name"] for p in places]
        self.assertEqual(names[0], "Dossier personnel")
        self.assertIn("Bureau", names)
        self.assertIn("Téléchargements", names)
        self.assertIn("Images", names)
        self.assertNotIn("Documents", names)
        by_name = {p["name"]: p["path"] for p in places}
        self.assertEqual(by_name["Bureau"], str((fake_home / "BureauCustom").resolve()))

    def test_parse_explorer_lsblk_usb_and_internal(self) -> None:
        sample = {
            "blockdevices": [
                {
                    "name": "sda",
                    "path": "/dev/sda",
                    "size": 62914560000,
                    "type": "disk",
                    "tran": "usb",
                    "rm": True,
                    "hotplug": True,
                    "vendor": "VendorCo",
                    "model": "Flash",
                    "serial": "SN123",
                    "children": [
                        {
                            "name": "sda1",
                            "path": "/dev/sda1",
                            "size": 62913511424,
                            "type": "part",
                            "fstype": "vfat",
                            "label": "USB",
                            "uuid": "1B16-BC34",
                            "mountpoint": None,
                            "mountpoints": [],
                            "ro": False,
                        }
                    ],
                },
                {
                    "name": "sdb",
                    "path": "/dev/sdb",
                    "size": 32000000000,
                    "type": "disk",
                    "tran": "usb",
                    "rm": True,
                    "hotplug": True,
                    "vendor": "SanDisk",
                    "model": "Ultra",
                    "children": [
                        {
                            "name": "sdb1",
                            "path": "/dev/sdb1",
                            "size": 31999000000,
                            "type": "part",
                            "fstype": "exfat",
                            "label": "WORK_USB",
                            "uuid": "99AA-BBCC",
                            "mountpoint": "/tmp",
                            "mountpoints": ["/tmp"],
                            "ro": False,
                        }
                    ],
                },
                {
                    "name": "nvme0n1",
                    "path": "/dev/nvme0n1",
                    "size": 512110190592,
                    "type": "disk",
                    "tran": "nvme",
                    "rm": False,
                    "hotplug": False,
                    "model": "SAMSUNG",
                    "children": [
                        {"name": "nvme0n1p1", "path": "/dev/nvme0n1p1", "size": 1127219200, "type": "part", "fstype": "vfat", "mountpoint": "/boot"},
                        {"name": "nvme0n1p2", "path": "/dev/nvme0n1p2", "size": 418759311360, "type": "part", "fstype": "ext4", "label": "PROJECT_K_ROOT", "uuid": "root-uuid", "mountpoint": "/"},
                        {"name": "nvme0n1p3", "path": "/dev/nvme0n1p3", "size": 16777216, "type": "part", "fstype": None, "mountpoint": None},
                        {"name": "nvme0n1p4", "path": "/dev/nvme0n1p4", "size": 92205481984, "type": "part", "fstype": "ntfs", "uuid": "win-uuid", "mountpoint": None},
                    ],
                },
            ]
        }
        usb_sysfs = [{"port": "1-3", "speed": "5 Gbps", "kinds": ["storage"], "name": "USB Flash"}]
        vols = parse_explorer_lsblk(json.dumps(sample), usb_sysfs=usb_sysfs, sys_block_root=self.root / "no_sys")
        ids = [v["id"] for v in vols]
        # USB montée en premier, puis USB non montée, puis / interne, puis partition NTFS >= 512 Mo (/boot et MSR ignorés)
        self.assertEqual(ids, ["usb:/dev/sdb1", "usb:/dev/sda1", "disk:/dev/nvme0n1p2", "disk:/dev/nvme0n1p4"])
        sda1 = next(v for v in vols if v["id"] == "usb:/dev/sda1")
        self.assertEqual(sda1["fstype"], "VFAT")
        self.assertEqual(sda1["uuid"], "1B16-BC34")
        self.assertEqual(sda1["usb_speed"], "5 Gbps")
        self.assertTrue(sda1["ejectable"])
        root_v = next(v for v in vols if v["id"] == "disk:/dev/nvme0n1p2")
        self.assertFalse(root_v["ejectable"])
        self.assertEqual(root_v["name"], "PROJECT_K_ROOT")

    def test_batch_ops_collision_self_guard_zip_extract_and_trash_safety(self) -> None:
        src = self.root / "src"
        dst = self.root / "dst"
        src.mkdir()
        dst.mkdir()
        f1 = src / "note.txt"
        f1.write_text("hello", encoding="utf-8")
        sub = src / "sub"
        sub.mkdir()
        (sub / "inner.md").write_text("# inner", encoding="utf-8")

        # Collision auto-renommage
        (dst / "note.txt").write_text("existing", encoding="utf-8")
        u = unique_destination_path(dst, "note.txt")
        self.assertEqual(u.name, "note (copie).txt")

        res_cp = batch_paste_items([f1, sub], dst, is_cut=False)
        self.assertEqual(res_cp["errors"], [])
        self.assertTrue((dst / "note (copie).txt").is_file())
        self.assertTrue((dst / "sub" / "inner.md").is_file())

        # Garde dossier dans lui-même
        res_self = batch_paste_items([sub], sub / "nested", is_cut=True)
        self.assertEqual(len(res_self["errors"]), 1)

        # Duplicate + Compress + Extract
        res_dup = batch_duplicate_items([f1])
        self.assertEqual(len(res_dup["created"]), 1)
        arc = batch_compress_items([f1, sub], dst, archive_name="bundle")
        self.assertTrue(arc.is_file() and arc.suffix == ".zip")
        out_dir, count = extract_archive_to_folder(arc)
        self.assertTrue(out_dir.is_dir() and count >= 2)

        # Permanent delete & empty trash safety
        res_del = batch_permanent_delete([arc, out_dir])
        self.assertEqual(res_del["errors"], [])
        self.assertFalse(arc.exists())
        bad_cnt, bad_errs = empty_trash_dir(Path("/"))
        self.assertEqual(bad_cnt, 0)
        self.assertTrue(bool(bad_errs))
        tr = self.root / "trash_box" / "files"
        tr.mkdir(parents=True)
        (tr / "old.txt").write_text("x", encoding="utf-8")
        ok_cnt, ok_errs = empty_trash_dir(tr)
        self.assertEqual(ok_errs, [])
        self.assertEqual(ok_cnt, 1)

    def test_properties_permissions_sha256_and_previews(self) -> None:
        d = self.root / "folder"
        d.mkdir()
        txt = d / "hello.py"
        txt.write_text("print('ok')\nline2\n", encoding="utf-8")
        docx_p = d / "rapport.docx"
        write_docx_text(docx_p, "Bonjour Projet K")
        png_p = d / "pic.png"
        pb = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, 64, 48)
        pb.fill(0x224466FF)
        pb.savev(str(png_p), "png", [], [])
        arc_p = batch_compress_items([txt], d, archive_name="pack.zip")

        meta = inspect_path_properties(txt)
        self.assertEqual(meta["type_label"], "Script Python")
        self.assertEqual(len(compute_file_sha256(txt)), 64)
        ok_pm, _ = apply_path_permissions(txt, meta["mode_int"] | 0o100)
        self.assertTrue(ok_pm)
        self.assertTrue(bool(stat.S_IMODE(txt.stat().st_mode) & 0o100))

        ds = compute_directory_stats(d)
        self.assertGreaterEqual(ds["files_count"], 4)
        ms = compute_multi_stats([txt, png_p])
        self.assertEqual(ms["files_count"], 2)

        # Previews
        self.assertEqual(build_file_preview_data(d)["kind"], "directory")
        self.assertEqual(build_file_preview_data(txt)["kind"], "text")
        self.assertIn("print('ok')", build_file_preview_data(txt)["text"])
        self.assertIn("Bonjour Projet K", build_file_preview_data(docx_p)["text"])
        self.assertEqual(build_file_preview_data(arc_p)["kind"], "archive")
        img_prev = build_file_preview_data(png_p)
        self.assertEqual(img_prev["kind"], "image")
        self.assertEqual(img_prev["dimensions"], (64, 48))
        loaded_pb = load_image_pixbuf(png_p, 32, 24)
        self.assertIsNotNone(loaded_pb)

        # ThumbnailCache LRU
        tc = ThumbnailCache(max_items=20)
        tc.put(str(png_p), 123, 32, 24, loaded_pb)
        self.assertIs(tc.get(str(png_p), 123, 32, 24), loaded_pb)

        # DnD URI round-trip
        encoded = encode_uri_list_drag([txt, png_p])
        parsed = parse_uri_list_drop(encoded.decode("utf-8"))
        self.assertEqual(parsed, [txt.resolve(), png_p.resolve()])
        self.assertIn("GB", format_bytes_human(2 * 1024 ** 3))


@unittest.skipUnless(GTK_AVAILABLE, "GTK display required")
class TestFileExplorerV2Window(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="pk_exp_ui_")
        self.troot = Path(self._tmp.name)
        cfg_d = self.troot / "config"
        cfg_d.mkdir(parents=True)
        shutil.copytree(REPO_THEMES_DIR, cfg_d / "themes")
        self.ws_dir = self.troot / "ws"
        self.ws_dir.mkdir()
        self.dst_dir = self.troot / "dst"
        self.dst_dir.mkdir()
        self.trash_dir = self.troot / "trash"
        self.cfg_path = cfg_d / "settings.json"
        self.state_path = cfg_d / "storage_state.json"
        base = json.loads(REPO_SETTINGS_PATH.read_text(encoding="utf-8"))
        base["compartments_root"] = str(self.ws_dir)
        base["compartments"] = [
            {"id": "ws", "name": "workspace", "path": str(self.ws_dir), "is_file": False, "default_mode": "local"}
        ]
        self.cfg_path.write_text(json.dumps(base, indent=2), encoding="utf-8")
        shutil.copy2(REPO_STATE_PATH, self.state_path)
        self._env = mock.patch.dict(
            os.environ,
            {
                "PROJECT_K_CONFIG_PATH": str(self.cfg_path),
                "PROJECT_K_STATE_PATH": str(self.state_path),
                "PROJECT_K_THEMES_DIR": str(cfg_d / "themes"),
                "PROJECT_K_EXPORT_ROOT": str(self.troot / "exports"),
                "PROJECT_K_VAULT_DIR": str(self.troot / "vault"),
                "PROJECT_K_GDRIVE_DIR": str(self.troot / "gdrive"),
                "PROJECT_K_COMPARTMENTS_ROOT": str(self.ws_dir),
                "PROJECT_K_TRASH_DIR": str(self.trash_dir),
                "PROJECT_K_CONFIRMATIONS_PATH": str(cfg_d / "ai_conf.json"),
                "PROJECT_K_DRY_RUN": "1",
            },
            clear=False,
        )
        self._env.start()

        self.fa = self.ws_dir / "alpha.txt"
        self.fb = self.ws_dir / "beta.txt"
        self.fc = self.ws_dir / "gamma.txt"
        self.fa.write_text("alpha", encoding="utf-8")
        self.fb.write_text("beta content", encoding="utf-8")
        self.fc.write_text("gamma content longer", encoding="utf-8")
        self.win = ProjectKWindow(start_timers=False, spawn_shell=False, export_on_init=False)
        self.addCleanup(self.win.destroy)

    def tearDown(self) -> None:
        self._env.stop()
        self._tmp.cleanup()

    def test_multi_selection_views_sort_and_undo(self) -> None:
        # Sélection simple / Ctrl toggle / Shift range / Ctrl+A / Clear
        self.win._select_single_path(self.fa)
        self.assertEqual(self.win.selected_item_path, self.fa)
        self.assertTrue(self.win._row_widgets[str(self.fa)].get_style_context().has_class("pk-row-selected"))

        self.win._toggle_select_path(self.fc)
        self.assertEqual(len(self.win.selected_paths), 2)
        self.win._select_single_path(self.fa)
        self.win._range_select_to(self.fc)
        self.assertEqual(len(self.win.selected_paths), 3)
        self.win._toggle_select_path(self.fb)
        self.assertEqual(len(self.win.selected_paths), 2)

        self.win.select_all_items()
        self.assertEqual(len(self.win.selected_paths), len(self.win._ordered_item_paths))
        self.assertGreaterEqual(len(self.win.selected_paths), 3)

        # Menu contextuel multi-sélection
        menu = self.win._build_context_menu(None)
        lbls = [m.get_label() for m in menu.get_children() if isinstance(m, Gtk.MenuItem) and m.get_label()]
        self.assertTrue(any("déplacer vers" in l for l in lbls))
        self.assertTrue(any("compresser en .zip" in l for l in lbls))

        # 3 modes de vue + persistance + pk-row-selected dans chaque mode
        for vm in ("grid", "compact", "list"):
            self.win.set_view_mode(vm)
            self.assertEqual(self.win.view_mode, vm)
            self.assertTrue(self.win._row_widgets[str(self.fa)].get_style_context().has_class("pk-row-selected"))
        persisted = json.loads(self.cfg_path.read_text(encoding="utf-8"))
        self.assertEqual(persisted["file_view_mode"], "list")

        # Tri par colonne
        self.win.set_sort("size")
        self.assertEqual((self.win.sort_by, self.win.sort_desc), ("size", True))
        self.win.set_sort("size")
        self.assertEqual((self.win.sort_by, self.win.sort_desc), ("size", False))
        self.win.set_sort("type")
        self.assertEqual(self.win.sort_by, "type")

        # Couper / Coller par lot + Annuler (Ctrl+Z)
        self.win._set_clipboard_multi([self.fa, self.fb], is_cut=True)
        self.win.navigate_to(self.dst_dir, sync_terminal=False)
        self.win._paste_clipboard_here()
        self.assertTrue((self.dst_dir / "alpha.txt").is_file())
        self.assertTrue((self.dst_dir / "beta.txt").is_file())
        self.assertFalse(self.fa.exists())
        self.assertTrue(self.win.undo_last_action())
        self.assertTrue(self.fa.is_file())
        self.assertTrue(self.fb.is_file())

        # Corbeille par lot + Undo
        self.win._delete_paths([self.fa, self.fb])
        self.assertFalse(self.fa.exists())
        self.assertTrue(self.win.undo_last_action())
        self.assertTrue(self.fa.is_file())
        self.assertTrue(self.fb.is_file())

    def test_preview_terminal_toggle_and_usb_safe_eject(self) -> None:
        # Volet aperçu F9
        self.assertTrue(self.win.show_preview_pane)
        self.win.toggle_preview_pane(force=False)
        self.assertFalse(self.win.preview_wrap.get_visible())
        self.win.toggle_preview_pane(force=True)
        self.assertTrue(self.win.preview_wrap.get_visible())

        # Terminal intégré F4 (parent Gtk.Box préservé)
        self.assertFalse(self.win.term_wrap.get_visible())
        self.assertIsInstance(self.win.vte_term.get_parent(), Gtk.Box)
        self.win.toggle_terminal(force=True)
        self.assertTrue(self.win.term_wrap.get_visible())
        self.win.toggle_terminal(force=False)
        self.assertFalse(self.win.term_wrap.get_visible())

        # Volumes dry_run chargés dans la barre latérale
        self.assertGreaterEqual(len(self.win._volumes), 2)
        usb_vol = next(v for v in self.win._volumes if v["kind"] == "usb" and v["mounted"])

        # Évacuation du dossier courant avant éjection de la clé USB
        fake_mp = self.troot / "usb_mp"
        fake_mp.mkdir()
        usb_test = dict(usb_vol, mountpoint=str(fake_mp))
        self.win.navigate_to(fake_mp, sync_terminal=False)
        with mock.patch("app.main.eject_volume", return_value=(True, "éjectée OK")) as m_ej, \
             mock.patch("app.main.GLib.idle_add", side_effect=lambda fn: fn()):
            self.win._action_volume_eject(usb_test)
            self.assertEqual(self.win.current_dir, Path.home().resolve())
            m_ej.assert_called_once()

    def test_window_layout_no_clipping_column_alignment_and_splits(self) -> None:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            self._run_window_layout_assertions()

    def _run_window_layout_assertions(self) -> None:
        win = self.win
        # Forcer l'ancien état critique : hpaned=175 et vpaned=728 + volumes USB/interne actifs
        win._suppress_paned_save = True
        try:
            win.hpaned.set_position(175)
            win.vpaned.set_position(728)
        finally:
            win._suppress_paned_save = False
        win._rebuild_drives_sidebar()
        win.refresh_all(refresh_volumes=False)

        off = Gtk.OffscreenWindow()
        self.addCleanup(off.destroy)
        ov = win.overlay
        win.remove(ov)
        tb = win.topbar
        win.set_titlebar(None)
        shell = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        shell.get_style_context().add_class("pk-root")
        shell.pack_start(tb, False, False, 0)
        shell.pack_start(ov, True, True, 0)
        off.add(shell)

        def _pump(max_iter: int = 100) -> None:
            n = 0
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                while Gtk.events_pending() and n < max_iter:
                    Gtk.main_iteration_do(False)
                    n += 1

        def _assert_no_negative_alloc(w: Gtk.Widget, path: str = "") -> None:
            if not w.get_visible():
                return
            a = w.get_allocation()
            cur = f"{path}/{type(w).__name__}"
            if a.width > 1 and a.height > 1:
                self.assertGreaterEqual(a.x, 0, f"Clipping horizontal négatif sur {cur}: {a.x},{a.y} {a.width}x{a.height}")
                self.assertGreaterEqual(a.y, 0, f"Clipping vertical négatif sur {cur}: {a.x},{a.y} {a.width}x{a.height}")
            if isinstance(w, Gtk.Container):
                for ch in w.get_children():
                    _assert_no_negative_alloc(ch, cur)

        off.set_size_request(948, 1020)
        off.show_all()
        if not win.show_preview_pane:
            win.preview_wrap.hide()
        if not win.show_terminal_panel:
            win.term_wrap.hide()
        win.selection_bar.hide()
        win.trash_banner.hide()
        win.ai_bar.hide()
        win.fs_topbar_event.hide()
        win.settings_overlay.hide()

        preview_widths = {}
        for W, H in ((948, 1020), (1120, 700), (1920, 1080)):
            off.set_size_request(W, H)
            off.resize(W, H)
            off.check_resize()
            _pump()
            win._on_window_size_allocate(win, off.get_allocation())
            off.check_resize()
            _pump()
            _assert_no_negative_alloc(off)

            # Alignement exact des colonnes TYPE / TAILLE / MODIFIÉ avec la première ligne de fichier
            def _win_x(w_obj: Gtk.Widget) -> int:
                coords = w_obj.translate_coordinates(off, 0, 0)
                return int(coords[0]) if coords is not None else int(w_obj.get_allocation().x)

            hdr_children = win.col_header_box.get_children()
            hdr_map = {
                ch.get_label().split()[0]: _win_x(ch)
                for ch in hdr_children
                if isinstance(ch, Gtk.Button)
            }
            file_row = win._row_widgets[str(self.fa)]
            row_children = file_row.get_children()
            # lead_box, lbl_name, [badge?], lbl_type, lbl_sz, lbl_mt
            row_type_x, row_sz_x, row_mt_x = [_win_x(c) for c in row_children[-3:]]
            self.assertLessEqual(abs(hdr_map["TYPE"] - row_type_x), 4, f"{W}x{H}: TYPE {hdr_map['TYPE']} vs {row_type_x}")
            self.assertLessEqual(abs(hdr_map["TAILLE"] - row_sz_x), 4, f"{W}x{H}: TAILLE {hdr_map['TAILLE']} vs {row_sz_x}")
            self.assertLessEqual(abs(hdr_map["MODIFIÉ"] - row_mt_x), 4, f"{W}x{H}: MODIFIÉ {hdr_map['MODIFIÉ']} vs {row_mt_x}")

            pw = win.preview_wrap.get_allocation().width
            self.assertGreaterEqual(pw, 185, f"preview_wrap trop étroit en {W}x{H}: {pw}")
            self.assertLessEqual(pw, 340, f"preview_wrap trop large en {W}x{H}: {pw}")
            preview_widths[W] = pw

            # Poignée de redimensionnement strictement à droite du texte d'espace disque libre
            self.assertGreater(
                win.resize_event.get_allocation().x,
                win.lbl_disk_free.get_allocation().x,
                f"Poignée ◢ mal placée en {W}x{H}",
            )

        self.assertGreaterEqual(preview_widths[1120], 240)
        self.assertGreaterEqual(preview_widths[1920], 240)
        self.assertGreaterEqual(preview_widths[1920], preview_widths[948])

        # Barre d'actions de sélection responsive en 948x1020
        off.set_size_request(948, 1020)
        off.resize(948, 1020)
        off.check_resize()
        win._select_single_path(self.fa)
        off.check_resize()
        _pump()
        win._on_window_size_allocate(win, off.get_allocation())
        off.check_resize()
        _pump()
        self.assertTrue(win.selection_bar.get_visible())
        self.assertGreaterEqual(win.lbl_sel_summary.get_allocated_width(), 60)
        content_min_w = win.hpaned.get_child2().get_preferred_width()[0]
        self.assertLessEqual(content_min_w, 600, f"content_box min_width trop grand: {content_min_w}")
        _assert_no_negative_alloc(off)

        # Mode grille : col_header_box reste masqué même après show_all()
        win.set_view_mode("grid", persist=False)
        off.show_all()
        _pump(20)
        self.assertFalse(win.col_header_box.get_visible())

        # Terminal F4 visible >= 120px malgré vpaned_position = 728 en 1120x700
        win.set_view_mode("list", persist=False)
        win.clear_selection()
        win._suppress_paned_save = True
        try:
            win.vpaned.set_position(728)
        finally:
            win._suppress_paned_save = False
        off.set_size_request(1120, 700)
        off.resize(1120, 700)
        off.check_resize()
        win.toggle_terminal(force=True, persist=False)
        off.check_resize()
        _pump()
        win._on_window_size_allocate(win, off.get_allocation())
        off.check_resize()
        _pump()
        self.assertGreaterEqual(win.term_wrap.get_allocation().height, 120)

    def test_local_file_ops_never_call_rclone_and_large_dir_fast(self) -> None:
        win = self.win
        se = win.storage_engine
        fake_remote = self.troot / "fake_remote"
        fake_remote.mkdir()
        cloud_cfg = se.settings.get("cloud_backend") if isinstance(se.settings.get("cloud_backend"), dict) else {}
        remote_name = str(cloud_cfg.get("rclone_remote") or "gdrive")
        fake_conf = self.troot / "rclone.conf"
        fake_conf.write_text(f"[{remote_name}]\ntype = alias\nremote = {fake_remote}\n", encoding="utf-8")
        prev_override = se._rclone_config_override
        se._rclone_config_override = fake_conf
        self.addCleanup(setattr, se, "_rclone_config_override", prev_override)

        t0 = time.perf_counter()
        with mock.patch.object(StorageEngine, "_run_rclone", side_effect=AssertionError("rclone forbidden for local ops")), \
             mock.patch.object(StorageEngine, "_rclone_available", return_value=True):
            connected, _ = se.is_remote_connected()
            self.assertTrue(connected)
            res = se.create_file_in_dir(self.ws_dir, "local_fast.txt", "hello", mode="local")
            f_local = Path(res["abs_path"])
            d_local = se.create_folder(self.ws_dir, "local_dir")
            se.write_file_content(f_local, "updated hello")
            f_renamed = se.rename_item(f_local, "local_fast_2.txt")
            d_renamed = se.rename_item(d_local, "local_dir_2")
            se.delete_item(f_renamed)
            se.delete_item(d_renamed)
        ops_ms = (time.perf_counter() - t0) * 1000.0
        self.assertLess(ops_ms, 250.0, f"Opérations locales trop lentes: {ops_ms:.1f} ms")

        big_dir = self.troot / "big_250"
        big_dir.mkdir()
        for idx in range(250):
            (big_dir / f"item_{idx:03d}.txt").write_text("x", encoding="utf-8")

        t1 = time.perf_counter()
        win.navigate_to(big_dir, sync_terminal=False)
        nav_ms = (time.perf_counter() - t1) * 1000.0
        self.assertLess(nav_ms, 350.0, f"Navigation 250 fichiers trop lente: {nav_ms:.1f} ms")
        self.assertEqual(len(win._ordered_item_paths), 250)
        self.assertGreater(len(win.files_box.get_children()), 0)


if __name__ == "__main__":
    unittest.main()
