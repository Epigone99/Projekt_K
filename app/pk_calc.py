#!/usr/bin/env python3
"""
Project_K — Calculatrice Scientifique, Mode Programmeur & Convertisseur (`app/pk_calc.py`).
Évaluateur AST sécurisé (zéro `eval()`), conversions DEC/HEX/BIN/OCT, convertisseur d'unités
(données, longueur, masse, température, temps) et historique cliquable dans le style Wireframe 1px.
"""

from __future__ import annotations

import argparse
import ast
import math
import operator
from pathlib import Path
import sys
from typing import Any, Callable, Dict, List, Optional, Tuple

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gtk, Pango  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.pk_viewer import BaseMinimalViewerWindow  # noqa: E402
from app.theme_engine import ThemeEngine  # noqa: E402

_BIN_OPS: Dict[type, Callable[[Any, Any], Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
    ast.BitAnd: lambda a, b: int(a) & int(b),
    ast.BitOr: lambda a, b: int(a) | int(b),
    ast.BitXor: lambda a, b: int(a) ^ int(b),
    ast.LShift: lambda a, b: int(a) << int(b),
    ast.RShift: lambda a, b: int(a) >> int(b),
}

_UNARY_OPS: Dict[type, Callable[[Any], Any]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
    ast.Invert: lambda a: ~int(a),
}

_SAFE_FUNCS: Dict[str, Callable[..., Any]] = {
    "sqrt": math.sqrt,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "asin": math.asin,
    "acos": math.acos,
    "atan": math.atan,
    "deg": math.degrees,
    "rad": math.radians,
    "log": math.log,
    "ln": math.log,
    "log10": math.log10,
    "log2": math.log2,
    "exp": math.exp,
    "abs": abs,
    "round": round,
    "floor": math.floor,
    "ceil": math.ceil,
    "fact": lambda n: math.factorial(int(n)) if 0 <= int(n) <= 170 else (_ for _ in ()).throw(ValueError("borne fact(0..170)")),
    "pow": pow,
    "min": min,
    "max": max,
}


def safe_eval_expr(expr: str, ans: float = 0.0) -> float:
    raw = (expr or "").strip().replace(",", ".")
    if not raw:
        raise ValueError("expression vide")
    # Supporte `^` comme puissance (sauf si l'expression contient explicitement `0x`/`0b`)
    if "^" in raw and "0x" not in raw.lower() and "0b" not in raw.lower():
        raw = raw.replace("^", "**")
    tree = ast.parse(raw, mode="eval")
    consts: Dict[str, float] = {"pi": math.pi, "e": math.e, "tau": math.tau, "ans": float(ans)}

    def _eval(node: ast.AST) -> Any:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return node.value
        if isinstance(node, ast.Name):
            key = node.id.lower()
            if key in consts:
                return consts[key]
            raise ValueError(f"symbole inconnu: {node.id}")
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
            return _UNARY_OPS[type(node.op)](_eval(node.operand))
        if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
            left = _eval(node.left)
            right = _eval(node.right)
            if isinstance(node.op, ast.Pow) and abs(float(right)) > 1000:
                raise ValueError("exposant trop grand")
            return _BIN_OPS[type(node.op)](left, right)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            fname = node.func.id.lower()
            if fname not in _SAFE_FUNCS:
                raise ValueError(f"fonction inconnue: {node.func.id}")
            args = [_eval(a) for a in node.args]
            return _SAFE_FUNCS[fname](*args)
        raise ValueError("expression non supportée")

    res = float(_eval(tree))
    if not math.isfinite(res):
        raise ValueError("résultat non fini")
    return res


def format_number(val: float) -> str:
    if abs(val - round(val)) < 1e-12 and abs(val) < 1e15:
        return str(int(round(val)))
    return f"{val:.10g}"


UNIT_CATEGORIES: Dict[str, Dict[str, float]] = {
    "Données": {
        "B": 1.0,
        "KB": 1000.0,
        "MB": 1e6,
        "GB": 1e9,
        "TB": 1e12,
        "KiB": 1024.0,
        "MiB": 1024.0**2,
        "GiB": 1024.0**3,
        "TiB": 1024.0**4,
    },
    "Longueur": {
        "mm": 0.001,
        "cm": 0.01,
        "m": 1.0,
        "km": 1000.0,
        "in": 0.0254,
        "ft": 0.3048,
        "mi": 1609.344,
    },
    "Masse": {
        "mg": 1e-6,
        "g": 0.001,
        "kg": 1.0,
        "t": 1000.0,
        "oz": 0.028349523125,
        "lb": 0.45359237,
    },
    "Temps": {
        "ms": 0.001,
        "s": 1.0,
        "min": 60.0,
        "h": 3600.0,
        "j": 86400.0,
    },
    "Température": {
        "°C": 1.0,
        "°F": 1.0,
        "K": 1.0,
    },
}


def convert_unit(category: str, value: float, src: str, dst: str) -> float:
    if category == "Température":
        if src == "°C":
            c = value
        elif src == "°F":
            c = (value - 32.0) * 5.0 / 9.0
        elif src == "K":
            c = value - 273.15
        else:
            raise ValueError(f"unité inconnue: {src}")
        if dst == "°C":
            return c
        if dst == "°F":
            return c * 9.0 / 5.0 + 32.0
        if dst == "K":
            return c + 273.15
        raise ValueError(f"unité inconnue: {dst}")

    table = UNIT_CATEGORIES.get(category)
    if not table or src not in table or dst not in table:
        raise ValueError("conversion invalide")
    return value * table[src] / table[dst]


class CalcWindow(BaseMinimalViewerWindow):
    def __init__(self, theme_engine: Optional[ThemeEngine] = None, standalone: bool = True) -> None:
        super().__init__(
            Path("calc"),
            "calc",
            theme_engine=theme_engine,
            standalone=standalone,
            width=640,
            height=540,
        )
        self.lbl_title.set_text("Calculatrice")
        self.set_title("Calculatrice")
        self._last_ans: float = 0.0
        self._history: List[Tuple[str, str]] = []
        self._suppress_prog = False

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

    def _switch_tab(self, tab_id: str) -> None:
        self.stack.set_visible_child_name(tab_id)
        for tid, btn in self._tab_btns.items():
            ctx = btn.get_style_context()
            ctx.remove_class("pk-settings-tab")
            ctx.remove_class("pk-settings-tab-active")
            ctx.add_class("pk-settings-tab-active" if tid == tab_id else "pk-settings-tab")

    def _copy_text(self, txt: str) -> None:
        cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        if cb is not None:
            cb.set_text(txt, -1)
        self.lbl_footer.set_text(f"copié : {txt}")

    def _build_ui(self) -> None:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        root.set_border_width(10)
        self.body_box.pack_start(root, True, True, 0)

        # Barre d'onglets
        tabs = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        tabs.get_style_context().add_class("pk-settings-tabs")
        self._tab_btns: Dict[str, Gtk.Button] = {}
        for tid, lbl in [("calc", "Calculatrice"), ("prog", "Programmeur"), ("conv", "Convertisseur")]:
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

        self._build_calc_page()
        self._build_prog_page()
        self._build_conv_page()
        self._switch_tab("calc")

    def _build_calc_page(self) -> None:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)

        # Affichage expression + résultat live
        disp = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        disp.get_style_context().add_class("pk-settings-section")

        in_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.entry_expr = Gtk.Entry()
        self.entry_expr.set_width_chars(14)
        self.entry_expr.set_placeholder_text("ex: sqrt(144) + 2^8  |  sin(pi/2)  |  ans * 1.2")
        self.entry_expr.get_style_context().add_class("pk-minimal-entry")
        self.entry_expr.connect("changed", lambda *_: self._preview_expr())
        self.entry_expr.connect("activate", lambda *_: self.evaluate_current())
        in_row.pack_start(self.entry_expr, True, True, 0)

        btn_eq = Gtk.Button(label="=")
        btn_eq.get_style_context().add_class("pk-tag-active")
        btn_eq.connect("clicked", lambda *_: self.evaluate_current())
        in_row.pack_end(btn_eq, False, False, 0)
        disp.pack_start(in_row, False, False, 0)

        res_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.lbl_result = Gtk.Label(label="= 0", xalign=0)
        self.lbl_result.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_result.get_style_context().add_class("pk-accent")
        res_row.pack_start(self.lbl_result, True, True, 0)

        btn_copy = Gtk.Button(label="copier")
        btn_copy.get_style_context().add_class("pk-ghost")
        btn_copy.connect("clicked", lambda *_: self._copy_text(format_number(self._last_ans)))
        res_row.pack_end(btn_copy, False, False, 0)

        btn_clr = Gtk.Button(label="C")
        btn_clr.get_style_context().add_class("pk-ghost")
        btn_clr.connect("clicked", lambda *_: (self.entry_expr.set_text(""), self.lbl_result.set_text("= 0")))
        res_row.pack_end(btn_clr, False, False, 0)
        disp.pack_start(res_row, False, False, 0)
        page.pack_start(disp, False, False, 0)

        # Pavé rapide
        grid = Gtk.Grid()
        grid.set_row_spacing(4)
        grid.set_column_spacing(4)
        grid.set_column_homogeneous(True)
        keys = [
            ["(", ")", "sqrt(", "^", "C"],
            ["7", "8", "9", "/", "pi"],
            ["4", "5", "6", "*", "log10("],
            ["1", "2", "3", "-", "ans"],
            ["0", ".", "%", "+", "="],
        ]
        for r_idx, row_keys in enumerate(keys):
            for c_idx, tok in enumerate(row_keys):
                b = Gtk.Button(label=tok)
                b.get_style_context().add_class("pk-tag-active" if tok == "=" else "pk-tag")
                b.connect("clicked", self._on_keypad_click, tok)
                grid.attach(b, c_idx, r_idx, 1, 1)
        page.pack_start(grid, False, False, 0)

        # Historique
        lbl_h = Gtk.Label(label="HISTORIQUE (clic pour réutiliser)", xalign=0)
        lbl_h.get_style_context().add_class("pk-section-title")
        page.pack_start(lbl_h, False, False, 0)

        sc_h = Gtk.ScrolledWindow()
        sc_h.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.hist_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        sc_h.add(self.hist_box)
        page.pack_start(sc_h, True, True, 0)

        self.stack.add_named(page, "calc")

    def _on_keypad_click(self, _btn: Gtk.Button, tok: str) -> None:
        if tok == "C":
            self.entry_expr.set_text("")
            self.lbl_result.set_text("= 0")
            return
        if tok == "=":
            self.evaluate_current()
            return
        cur = self.entry_expr.get_text()
        self.entry_expr.set_text(cur + tok)
        self.entry_expr.set_position(-1)

    def _preview_expr(self) -> None:
        txt = self.entry_expr.get_text().strip()
        if not txt:
            self.lbl_result.set_text("= 0")
            return
        try:
            val = safe_eval_expr(txt, ans=self._last_ans)
            self.lbl_result.set_text(f"= {format_number(val)}")
        except Exception:
            self.lbl_result.set_text("= …")

    def evaluate_current(self) -> Optional[str]:
        txt = self.entry_expr.get_text().strip()
        if not txt:
            return None
        try:
            val = safe_eval_expr(txt, ans=self._last_ans)
            res_str = format_number(val)
            self._last_ans = val
            self.lbl_result.set_text(f"= {res_str}")
            self._history.insert(0, (txt, res_str))
            self._history = self._history[:30]
            self._rebuild_history()
            self.lbl_status.set_text(f"ans = {res_str}")
            return res_str
        except Exception as exc:
            self.lbl_result.set_text(f"erreur: {exc}")
            return None

    def _rebuild_history(self) -> None:
        for ch in self.hist_box.get_children():
            self.hist_box.remove(ch)
        for expr, res_str in self._history:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            row.get_style_context().add_class("pk-row-file")
            b = Gtk.Button(label=f"{expr}  =  {res_str}")
            b.set_relief(Gtk.ReliefStyle.NONE)
            for c in b.get_children():
                if isinstance(c, Gtk.Label):
                    c.set_xalign(0.0)
                    c.set_ellipsize(Pango.EllipsizeMode.END)
                    c.set_max_width_chars(1)
            b.get_style_context().add_class("pk-ghost")
            b.connect("clicked", lambda *_, e=expr: self.entry_expr.set_text(e))
            row.pack_start(b, True, True, 0)
            bc = Gtk.Button(label="copier")
            bc.get_style_context().add_class("pk-ghost")
            bc.connect("clicked", lambda *_, r=res_str: self._copy_text(r))
            row.pack_end(bc, False, False, 0)
            self.hist_box.pack_start(row, False, False, 0)
        self.hist_box.show_all()

    def _build_prog_page(self) -> None:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        sec.get_style_context().add_class("pk-settings-section")
        lbl = Gtk.Label(label="CONVERSION ENTIERS (DEC / HEX / BIN / OCT)", xalign=0)
        lbl.get_style_context().add_class("pk-section-title")
        sec.pack_start(lbl, False, False, 0)

        grid = Gtk.Grid()
        grid.set_row_spacing(8)
        grid.set_column_spacing(10)
        self._prog_entries: Dict[str, Gtk.Entry] = {}
        for row_i, (base_id, label_txt, ph) in enumerate(
            [
                ("dec", "DEC (base 10)", "255"),
                ("hex", "HEX (base 16)", "FF"),
                ("bin", "BIN (base 2)", "11111111"),
                ("oct", "OCT (base 8)", "377"),
            ]
        ):
            l = Gtk.Label(label=label_txt, xalign=0)
            l.get_style_context().add_class("pk-muted")
            e = Gtk.Entry()
            e.set_width_chars(12)
            e.set_hexpand(True)
            e.set_placeholder_text(ph)
            e.get_style_context().add_class("pk-minimal-entry")
            e.connect("changed", self._on_prog_changed, base_id)
            bc = Gtk.Button(label="copier")
            bc.get_style_context().add_class("pk-tag")
            bc.connect("clicked", lambda *_, ent=e: self._copy_text(ent.get_text()))
            grid.attach(l, 0, row_i, 1, 1)
            grid.attach(e, 1, row_i, 1, 1)
            grid.attach(bc, 2, row_i, 1, 1)
            self._prog_entries[base_id] = e
        sec.pack_start(grid, False, False, 0)

        self.lbl_prog_bits = Gtk.Label(label="bits: 0", xalign=0)
        self.lbl_prog_bits.get_style_context().add_class("pk-muted")
        sec.pack_start(self.lbl_prog_bits, False, False, 0)
        page.pack_start(sec, False, False, 0)
        self.stack.add_named(page, "prog")

    def _on_prog_changed(self, entry: Gtk.Entry, source_base: str) -> None:
        if self._suppress_prog:
            return
        raw = entry.get_text().strip().replace(" ", "").replace("_", "")
        if not raw:
            return
        base_map = {"dec": 10, "hex": 16, "bin": 2, "oct": 8}
        try:
            n = int(raw, base_map[source_base])
        except ValueError:
            self.lbl_prog_bits.set_text(f"saisie invalide ({source_base.upper()})")
            return
        self._suppress_prog = True
        try:
            vals = {
                "dec": str(n),
                "hex": f"{n:X}" if n >= 0 else f"-{abs(n):X}",
                "bin": f"{n:b}" if n >= 0 else f"-{abs(n):b}",
                "oct": f"{n:o}" if n >= 0 else f"-{abs(n):o}",
            }
            for bid, ent in self._prog_entries.items():
                if bid != source_base:
                    ent.set_text(vals[bid])
            self.lbl_prog_bits.set_text(f"bits: {n.bit_length()}  •  0x{abs(n):X}  •  octets: {max(1, (n.bit_length() + 7) // 8)}")
        finally:
            self._suppress_prog = False

    def _build_conv_page(self) -> None:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        sec.get_style_context().add_class("pk-settings-section")
        lbl = Gtk.Label(label="CONVERTISSEUR D'UNITÉS", xalign=0)
        lbl.get_style_context().add_class("pk-section-title")
        sec.pack_start(lbl, False, False, 0)

        self.conv_cat_combo = Gtk.ComboBoxText()
        for cat in UNIT_CATEGORIES:
            self.conv_cat_combo.append(cat, cat)
        self.conv_cat_combo.set_active(0)
        self.conv_cat_combo.connect("changed", lambda *_: self._populate_conv_units())
        sec.pack_start(self.conv_cat_combo, False, False, 0)

        grid = Gtk.Grid()
        grid.set_row_spacing(8)
        grid.set_column_spacing(8)

        self.entry_conv_in = Gtk.Entry()
        self.entry_conv_in.set_width_chars(10)
        self.entry_conv_in.set_hexpand(True)
        self.entry_conv_in.set_text("1")
        self.entry_conv_in.get_style_context().add_class("pk-minimal-entry")
        self.entry_conv_in.connect("changed", lambda *_: self._update_conversion())

        self.conv_src_combo = Gtk.ComboBoxText()
        self.conv_src_combo.connect("changed", lambda *_: self._update_conversion())

        btn_swap = Gtk.Button(label="⇄")
        btn_swap.get_style_context().add_class("pk-tag")
        btn_swap.connect("clicked", lambda *_: self._swap_conv_units())

        self.conv_dst_combo = Gtk.ComboBoxText()
        self.conv_dst_combo.connect("changed", lambda *_: self._update_conversion())

        grid.attach(self.entry_conv_in, 0, 0, 1, 1)
        grid.attach(self.conv_src_combo, 1, 0, 1, 1)
        grid.attach(btn_swap, 2, 0, 1, 1)
        grid.attach(self.conv_dst_combo, 3, 0, 1, 1)
        sec.pack_start(grid, False, False, 0)

        out_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.lbl_conv_out = Gtk.Label(label="= 1", xalign=0)
        self.lbl_conv_out.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_conv_out.get_style_context().add_class("pk-accent")
        out_row.pack_start(self.lbl_conv_out, True, True, 0)

        btn_copy_c = Gtk.Button(label="copier")
        btn_copy_c.get_style_context().add_class("pk-tag")
        btn_copy_c.connect("clicked", lambda *_: self._copy_text(self.lbl_conv_out.get_text().lstrip("= ").strip()))
        out_row.pack_end(btn_copy_c, False, False, 0)
        sec.pack_start(out_row, False, False, 0)

        page.pack_start(sec, False, False, 0)
        self.stack.add_named(page, "conv")
        self._populate_conv_units()

    def _populate_conv_units(self) -> None:
        cat = self.conv_cat_combo.get_active_id() or "Données"
        units = list(UNIT_CATEGORIES.get(cat, {}).keys())
        self.conv_src_combo.remove_all()
        self.conv_dst_combo.remove_all()
        for u in units:
            self.conv_src_combo.append(u, u)
            self.conv_dst_combo.append(u, u)
        if units:
            self.conv_src_combo.set_active(0)
            self.conv_dst_combo.set_active(min(1, len(units) - 1))
        self._update_conversion()

    def _swap_conv_units(self) -> None:
        s = self.conv_src_combo.get_active_id()
        d = self.conv_dst_combo.get_active_id()
        if s and d:
            self.conv_src_combo.set_active_id(d)
            self.conv_dst_combo.set_active_id(s)
            self._update_conversion()

    def _update_conversion(self) -> None:
        cat = self.conv_cat_combo.get_active_id() or ""
        s = self.conv_src_combo.get_active_id() or ""
        d = self.conv_dst_combo.get_active_id() or ""
        raw = self.entry_conv_in.get_text().strip().replace(",", ".")
        if not cat or not s or not d or not raw:
            return
        try:
            val = float(raw)
            out = convert_unit(cat, val, s, d)
            self.lbl_conv_out.set_text(f"= {format_number(out)} {d}")
        except Exception:
            self.lbl_conv_out.set_text("= —")


def run_self_test() -> int:
    assert abs(safe_eval_expr("sqrt(144) + 2^8") - 268.0) < 1e-9
    assert abs(safe_eval_expr("ans * 2", ans=21) - 42.0) < 1e-9
    assert abs(convert_unit("Température", 100.0, "°C", "°F") - 212.0) < 1e-9
    assert abs(convert_unit("Données", 1.0, "GiB", "MiB") - 1024.0) < 1e-9
    print("CALC SELF-TEST OK")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Project_K — Calculatrice & Convertisseur")
    parser.add_argument("--check", "--self-test", dest="self_test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return run_self_test()
    win = CalcWindow(standalone=True)
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
