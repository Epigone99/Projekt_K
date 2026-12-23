#!/usr/bin/env python3
"""
Project_K — Boîte à Outils Développeur & Crypto (`app/pk_devtools.py`).
5 onglets hors-ligne dans l'esthétique Wireframe 1px :
  - JSON (formater, minifier, trier, valider)
  - Encodage & Inspecteur JWT (Base64, URL, Hex, décodage JWT local)
  - Hash & Générateur (SHA-256/512, MD5, BLAKE2b sur texte ou fichier, UUID v4, tokens)
  - Testeur Regex temps réel (correspondances & groupes)
  - Comparateur Diff unifié
"""

from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
import difflib
import hashlib
import json
from pathlib import Path
import re
import secrets
import sys
import urllib.parse
import uuid
from typing import Any, Dict, List, Optional, Tuple

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gtk, Pango  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.pk_viewer import BaseMinimalViewerWindow  # noqa: E402
from app.theme_engine import ThemeEngine  # noqa: E402


def format_json_text(raw: str, minify: bool = False, sort_keys: bool = False) -> str:
    obj = json.loads(raw)
    if minify:
        return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=sort_keys)
    return json.dumps(obj, indent=2, ensure_ascii=False, sort_keys=sort_keys)


def decode_jwt_local(token: str) -> Dict[str, Any]:
    parts = (token or "").strip().split(".")
    if len(parts) < 2:
        raise ValueError("JWT invalide (format header.payload.signature attendu)")

    def _b64json(seg: str) -> Any:
        pad = "=" * (-len(seg) % 4)
        raw = base64.urlsafe_b64decode(seg + pad)
        return json.loads(raw.decode("utf-8"))

    header = _b64json(parts[0])
    payload = _b64json(parts[1])
    exp_info = ""
    if isinstance(payload, dict) and isinstance(payload.get("exp"), (int, float)):
        exp_dt = datetime.fromtimestamp(float(payload["exp"]), tz=timezone.utc)
        now = datetime.now(tz=timezone.utc)
        exp_info = f"{exp_dt.isoformat()} ({'EXPIRÉ' if exp_dt < now else 'VALIDE'})"
    return {
        "header": header,
        "payload": payload,
        "has_signature": len(parts) >= 3 and bool(parts[2]),
        "exp_status": exp_info,
    }


def compute_hashes(data: bytes) -> Dict[str, str]:
    return {
        "md5": hashlib.md5(data).hexdigest(),
        "sha256": hashlib.sha256(data).hexdigest(),
        "sha512": hashlib.sha512(data).hexdigest(),
        "blake2b": hashlib.blake2b(data, digest_size=32).hexdigest(),
    }


def run_regex_test(pattern: str, text: str, ignore_case: bool = False, multiline: bool = False) -> List[Dict[str, Any]]:
    flags = 0
    if ignore_case:
        flags |= re.IGNORECASE
    if multiline:
        flags |= re.MULTILINE
    rx = re.compile(pattern, flags)
    matches: List[Dict[str, Any]] = []
    for m in rx.finditer(text):
        matches.append({"span": m.span(), "match": m.group(0), "groups": list(m.groups())})
        if len(matches) >= 100:
            break
    return matches


def compute_unified_diff(text_a: str, text_b: str) -> str:
    lines = list(
        difflib.unified_diff(
            text_a.splitlines(keepends=True),
            text_b.splitlines(keepends=True),
            fromfile="texte_A",
            tofile="texte_B",
            n=3,
        )
    )
    return "".join(lines) if lines else "(aucune différence)"


class DevToolsWindow(BaseMinimalViewerWindow):
    def __init__(self, theme_engine: Optional[ThemeEngine] = None, standalone: bool = True) -> None:
        super().__init__(
            Path("devtools"),
            "devtools",
            theme_engine=theme_engine,
            standalone=standalone,
            width=860,
            height=600,
        )
        self.lbl_title.set_text("DevTools")
        self.set_title("DevTools")
        self._build_ui()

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

    def _copy_text(self, txt: str) -> None:
        cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        if cb is not None:
            cb.set_text(txt, -1)
        self.lbl_footer.set_text("copié dans le presse-papiers")

    @staticmethod
    def _get_tv(tv: Gtk.TextView) -> str:
        buf = tv.get_buffer()
        s, e = buf.get_bounds()
        return buf.get_text(s, e, True)

    @staticmethod
    def _set_tv(tv: Gtk.TextView, txt: str) -> None:
        tv.get_buffer().set_text(txt)

    def _make_textview(self, editable: bool = True) -> Tuple[Gtk.ScrolledWindow, Gtk.TextView]:
        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sc.get_style_context().add_class("pk-settings-section")
        tv = Gtk.TextView()
        tv.set_editable(editable)
        tv.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        tv.set_left_margin(6)
        tv.set_right_margin(6)
        tv.set_top_margin(6)
        sc.add(tv)
        return sc, tv

    def _switch_tab(self, tab_id: str) -> None:
        self.stack.set_visible_child_name(tab_id)
        for tid, btn in self._tab_btns.items():
            ctx = btn.get_style_context()
            ctx.remove_class("pk-settings-tab")
            ctx.remove_class("pk-settings-tab-active")
            ctx.add_class("pk-settings-tab-active" if tid == tab_id else "pk-settings-tab")

    def _build_ui(self) -> None:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        root.set_border_width(10)
        self.body_box.pack_start(root, True, True, 0)

        tabs = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        tabs.get_style_context().add_class("pk-settings-tabs")
        self._tab_btns: Dict[str, Gtk.Button] = {}
        for tid, lbl in [
            ("json", "JSON"),
            ("enc", "Encodage / JWT"),
            ("hash", "Hash & UUID"),
            ("regex", "Regex"),
            ("diff", "Diff"),
        ]:
            b = Gtk.Button(label=lbl)
            b.get_style_context().add_class("pk-settings-tab")
            b.connect("clicked", lambda *_, page=tid: self._switch_tab(page))
            tabs.pack_start(b, False, False, 0)
            self._tab_btns[tid] = b
        root.pack_start(tabs, False, False, 0)

        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_transition_duration(100)
        root.pack_start(self.stack, True, True, 0)

        self._build_json_page()
        self._build_enc_page()
        self._build_hash_page()
        self._build_regex_page()
        self._build_diff_page()
        self._switch_tab("json")

    # ── 1. JSON ────────────────────────────────────────────────────────────
    def _build_json_page(self) -> None:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        for lbl, fn in [
            ("formater", lambda: self._run_json(False, False)),
            ("trier clés", lambda: self._run_json(False, True)),
            ("minifier", lambda: self._run_json(True, False)),
            ("copier", lambda: self._copy_text(self._get_tv(self.tv_json))),
        ]:
            b = Gtk.Button(label=lbl)
            b.get_style_context().add_class("pk-tag-active" if lbl == "formater" else "pk-tag")
            b.connect("clicked", lambda *_, cb=fn: cb())
            bar.pack_start(b, False, False, 0)
        self.lbl_json_status = Gtk.Label(label="", xalign=1)
        self.lbl_json_status.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_json_status.get_style_context().add_class("pk-muted")
        bar.pack_end(self.lbl_json_status, True, True, 0)
        page.pack_start(bar, False, False, 0)

        sc, self.tv_json = self._make_textview(True)
        self._set_tv(self.tv_json, '{"project": "Project_K", "theme": "monochrome-wireframe", "ok": true}')
        page.pack_start(sc, True, True, 0)
        self.stack.add_named(page, "json")

    def _run_json(self, minify: bool, sort_keys: bool) -> None:
        try:
            out = format_json_text(self._get_tv(self.tv_json), minify=minify, sort_keys=sort_keys)
            self._set_tv(self.tv_json, out)
            self.lbl_json_status.set_text(f"JSON valide ({len(out)} car.)")
        except Exception as exc:
            self.lbl_json_status.set_text(f"erreur JSON : {exc}")

    # ── 2. Encodage & JWT ──────────────────────────────────────────────────
    def _build_enc_page(self) -> None:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        for lbl, op in [
            ("B64 →", "b64e"),
            ("← B64", "b64d"),
            ("URL →", "urle"),
            ("← URL", "urld"),
            ("HEX →", "hexe"),
            ("← HEX", "hexd"),
            ("Décoder JWT", "jwt"),
        ]:
            b = Gtk.Button(label=lbl)
            b.get_style_context().add_class("pk-tag-active" if op == "jwt" else "pk-tag")
            b.connect("clicked", lambda *_, code=op: self._run_enc(code))
            bar.pack_start(b, False, False, 0)
        page.pack_start(bar, False, False, 0)

        paned = Gtk.Paned(orientation=Gtk.Orientation.VERTICAL)
        paned.set_position(190)
        sc_in, self.tv_enc_in = self._make_textview(True)
        sc_out, self.tv_enc_out = self._make_textview(False)
        paned.pack1(sc_in, True, True)
        paned.pack2(sc_out, True, True)
        page.pack_start(paned, True, True, 0)

        foot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_cp = Gtk.Button(label="copier résultat")
        btn_cp.get_style_context().add_class("pk-tag")
        btn_cp.connect("clicked", lambda *_: self._copy_text(self._get_tv(self.tv_enc_out)))
        foot.pack_end(btn_cp, False, False, 0)
        page.pack_start(foot, False, False, 0)
        self.stack.add_named(page, "enc")

    def _run_enc(self, op: str) -> None:
        raw = self._get_tv(self.tv_enc_in)
        try:
            if op == "b64e":
                res = base64.b64encode(raw.encode("utf-8")).decode("ascii")
            elif op == "b64d":
                s = raw.strip()
                res = base64.b64decode(s + "=" * (-len(s) % 4)).decode("utf-8", errors="replace")
            elif op == "urle":
                res = urllib.parse.quote(raw, safe="")
            elif op == "urld":
                res = urllib.parse.unquote(raw)
            elif op == "hexe":
                res = raw.encode("utf-8").hex()
            elif op == "hexd":
                res = bytes.fromhex(raw.strip().replace(" ", "")).decode("utf-8", errors="replace")
            elif op == "jwt":
                info = decode_jwt_local(raw)
                res = json.dumps(info, indent=2, ensure_ascii=False)
            else:
                res = raw
            self._set_tv(self.tv_enc_out, res)
        except Exception as exc:
            self._set_tv(self.tv_enc_out, f"erreur : {exc}")

    # ── 3. Hash & UUID ─────────────────────────────────────────────────────
    def _build_hash_page(self) -> None:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        in_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.entry_hash_in = Gtk.Entry()
        self.entry_hash_in.set_width_chars(12)
        self.entry_hash_in.set_placeholder_text("texte à hacher en temps réel...")
        self.entry_hash_in.get_style_context().add_class("pk-minimal-entry")
        self.entry_hash_in.connect("changed", lambda *_: self._update_text_hashes())
        in_row.pack_start(self.entry_hash_in, True, True, 0)

        btn_file = Gtk.Button(label="hacher fichier...")
        btn_file.get_style_context().add_class("pk-tag")
        btn_file.connect("clicked", lambda *_: self._hash_file_dialog())
        in_row.pack_end(btn_file, False, False, 0)
        page.pack_start(in_row, False, False, 0)

        sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        sec.get_style_context().add_class("pk-settings-section")
        grid = Gtk.Grid()
        grid.set_row_spacing(6)
        grid.set_column_spacing(8)
        self._hash_entries: Dict[str, Gtk.Entry] = {}
        for i, algo in enumerate(("sha256", "blake2b", "sha512", "md5")):
            l = Gtk.Label(label=algo.upper(), xalign=0)
            l.get_style_context().add_class("pk-muted")
            e = Gtk.Entry()
            e.set_editable(False)
            e.set_width_chars(14)
            e.set_hexpand(True)
            e.get_style_context().add_class("pk-minimal-entry")
            b = Gtk.Button(label="copier")
            b.get_style_context().add_class("pk-tag")
            b.connect("clicked", lambda *_, ent=e: self._copy_text(ent.get_text()))
            grid.attach(l, 0, i, 1, 1)
            grid.attach(e, 1, i, 1, 1)
            grid.attach(b, 2, i, 1, 1)
            self._hash_entries[algo] = e
        sec.pack_start(grid, False, False, 0)
        page.pack_start(sec, False, False, 0)

        sec_gen = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        sec_gen.get_style_context().add_class("pk-settings-section")
        lbl_g = Gtk.Label(label="GÉNÉRATEUR UUID & TOKENS CRYPTO", xalign=0)
        lbl_g.get_style_context().add_class("pk-section-title")
        sec_gen.pack_start(lbl_g, False, False, 0)

        gen_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.entry_gen_out = Gtk.Entry()
        self.entry_gen_out.set_editable(False)
        self.entry_gen_out.set_width_chars(14)
        self.entry_gen_out.get_style_context().add_class("pk-minimal-entry")
        gen_row.pack_start(self.entry_gen_out, True, True, 0)

        for lbl, fn in [
            ("UUID v4", lambda: str(uuid.uuid4())),
            ("Token 32B", lambda: secrets.token_urlsafe(32)),
            ("Hex 64", lambda: secrets.token_hex(32)),
        ]:
            b = Gtk.Button(label=lbl)
            b.get_style_context().add_class("pk-tag")
            b.connect("clicked", lambda *_, f=fn: self.entry_gen_out.set_text(f()))
            gen_row.pack_start(b, False, False, 0)

        bc = Gtk.Button(label="copier")
        bc.get_style_context().add_class("pk-tag-active")
        bc.connect("clicked", lambda *_: self._copy_text(self.entry_gen_out.get_text()))
        gen_row.pack_end(bc, False, False, 0)
        sec_gen.pack_start(gen_row, False, False, 0)
        page.pack_start(sec_gen, False, False, 0)

        self.entry_gen_out.set_text(str(uuid.uuid4()))
        self._update_text_hashes()
        self.stack.add_named(page, "hash")

    def _update_text_hashes(self) -> None:
        res = compute_hashes(self.entry_hash_in.get_text().encode("utf-8"))
        for k, v in res.items():
            self._hash_entries[k].set_text(v)

    def _hash_file_dialog(self) -> None:
        dlg = Gtk.FileChooserDialog(title="Fichier à hacher", parent=self, action=Gtk.FileChooserAction.OPEN)
        dlg.add_buttons("annuler", Gtk.ResponseType.CANCEL, "hacher", Gtk.ResponseType.OK)
        if dlg.run() == Gtk.ResponseType.OK:
            fn = dlg.get_filename()
            if fn:
                try:
                    data = Path(fn).read_bytes()
                    for k, v in compute_hashes(data).items():
                        self._hash_entries[k].set_text(v)
                    self.lbl_footer.set_text(f"hash calculé : {Path(fn).name} ({len(data)} octets)")
                except Exception as exc:
                    self.lbl_footer.set_text(f"erreur lecture : {exc}")
        dlg.destroy()

    # ── 4. Regex ───────────────────────────────────────────────────────────
    def _build_regex_page(self) -> None:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.entry_regex = Gtk.Entry()
        self.entry_regex.set_width_chars(12)
        self.entry_regex.set_placeholder_text("motif regex (ex: ([a-z]+)@([a-z.]+))")
        self.entry_regex.get_style_context().add_class("pk-minimal-entry")
        self.entry_regex.connect("changed", lambda *_: self._update_regex())
        bar.pack_start(self.entry_regex, True, True, 0)

        self.chk_rx_i = Gtk.CheckButton(label="i")
        self.chk_rx_i.connect("toggled", lambda *_: self._update_regex())
        bar.pack_start(self.chk_rx_i, False, False, 0)

        self.chk_rx_m = Gtk.CheckButton(label="m")
        self.chk_rx_m.connect("toggled", lambda *_: self._update_regex())
        bar.pack_start(self.chk_rx_m, False, False, 0)
        page.pack_start(bar, False, False, 0)

        paned = Gtk.Paned(orientation=Gtk.Orientation.VERTICAL)
        paned.set_position(200)
        sc_t, self.tv_rx_text = self._make_textview(True)
        self.tv_rx_text.get_buffer().connect("changed", lambda *_: self._update_regex())
        sc_o, self.tv_rx_out = self._make_textview(False)
        paned.pack1(sc_t, True, True)
        paned.pack2(sc_o, True, True)
        page.pack_start(paned, True, True, 0)
        self.stack.add_named(page, "regex")

    def _update_regex(self) -> None:
        pat = self.entry_regex.get_text()
        txt = self._get_tv(self.tv_rx_text)
        if not pat:
            self._set_tv(self.tv_rx_out, "")
            return
        try:
            ms = run_regex_test(pat, txt, self.chk_rx_i.get_active(), self.chk_rx_m.get_active())
            lines = [f"{len(ms)} correspondance(s) :"]
            for idx, m in enumerate(ms, 1):
                g_str = f"  groupes={m['groups']}" if m["groups"] else ""
                lines.append(f"  #{idx} [{m['span'][0]}:{m['span'][1]}] {m['match']!r}{g_str}")
            self._set_tv(self.tv_rx_out, "\n".join(lines))
        except re.error as exc:
            self._set_tv(self.tv_rx_out, f"regex invalide : {exc}")

    # ── 5. Diff ────────────────────────────────────────────────────────────
    def _build_diff_page(self) -> None:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        top_split = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        top_split.set_position(400)
        sc_a, self.tv_diff_a = self._make_textview(True)
        sc_b, self.tv_diff_b = self._make_textview(True)
        top_split.pack1(sc_a, True, True)
        top_split.pack2(sc_b, True, True)

        btn_cmp = Gtk.Button(label="comparer A ⇄ B")
        btn_cmp.get_style_context().add_class("pk-tag-active")
        btn_cmp.connect(
            "clicked",
            lambda *_: self._set_tv(
                self.tv_diff_out, compute_unified_diff(self._get_tv(self.tv_diff_a), self._get_tv(self.tv_diff_b))
            ),
        )

        sc_out, self.tv_diff_out = self._make_textview(False)

        vsplit = Gtk.Paned(orientation=Gtk.Orientation.VERTICAL)
        vsplit.set_position(210)
        vsplit.pack1(top_split, True, True)

        bot = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        bot.pack_start(btn_cmp, False, False, 0)
        bot.pack_start(sc_out, True, True, 0)
        vsplit.pack2(bot, True, True)
        page.pack_start(vsplit, True, True, 0)
        self.stack.add_named(page, "diff")


def run_self_test() -> int:
    assert '"a": 1' in format_json_text('{"b":2,"a":1}', sort_keys=True)
    h = compute_hashes(b"project_k")
    assert len(h["sha256"]) == 64
    # JWT minimal test
    hdr = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').decode().rstrip("=")
    pay = base64.urlsafe_b64encode(b'{"sub":"alice"}').decode().rstrip("=")
    dec = decode_jwt_local(f"{hdr}.{pay}.sig")
    assert dec["payload"]["sub"] == "alice"
    assert len(run_regex_test(r"(\w+)@(\w+)", "a@b c@d")) == 2
    assert "-old" in compute_unified_diff("old\n", "new\n")
    print("DEVTOOLS SELF-TEST OK")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Project_K — Boîte à Outils Dev & Crypto")
    parser.add_argument("--check", "--self-test", dest="self_test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return run_self_test()
    win = DevToolsWindow(standalone=True)
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
