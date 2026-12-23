#!/usr/bin/env python3
"""
Project_K — Navigation Universelle aux Flèches Clavier (`app/pk_keynav.py`).
Navigation spatiale 2D pure (0 % CPU au repos, zéro timer) activable sur toute fenêtre GTK3 :
- Préserve le comportement natif des zones de texte (`TextView`, `Vte.Terminal`, `WebKitWebView`),
  listes (`TreeView`, `IconView`), champs (`Entry` gauche/droite) et curseurs (`Scale`, `SegmentedSlider` gauche/droite).
- Permet de sortir vers le haut/bas depuis un `Entry` de recherche directement vers les résultats.
- Ignore les raccourcis modifiés (`Ctrl`, `Alt`, `Super`) et saute les boutons chrome (`−`, `□`, `×`).
"""

from __future__ import annotations

from typing import Callable, List, Optional, Tuple

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gtk  # noqa: E402

Rect = Tuple[float, float, float, float]

_ARROW_MAP = {
    "Up": "Up",
    "KP_Up": "Up",
    "Down": "Down",
    "KP_Down": "Down",
    "Left": "Left",
    "KP_Left": "Left",
    "Right": "Right",
    "KP_Right": "Right",
}

_CHROME_CLASSES = ("pk-win-btn", "pk-win-close")


def score_spatial_candidate(cur_rect: Rect, cand_rect: Rect, direction: str) -> Optional[float]:
    """Retourne un score (plus petit = meilleur) si `cand_rect` est dans le demi-plan `direction`."""
    cx1, cy1, cw1, ch1 = cur_rect
    cx2, cy2, cw2, ch2 = cand_rect
    mx1, my1 = cx1 + cw1 * 0.5, cy1 + ch1 * 0.5
    mx2, my2 = cx2 + cw2 * 0.5, cy2 + ch2 * 0.5
    dx = mx2 - mx1
    dy = my2 - my1

    if direction == "Down":
        if dy <= 2.0:
            return None
        primary = dy
        ortho = abs(dx)
        overlap = min(cx1 + cw1, cx2 + cw2) - max(cx1, cx2) > 0.0
    elif direction == "Up":
        if dy >= -2.0:
            return None
        primary = -dy
        ortho = abs(dx)
        overlap = min(cx1 + cw1, cx2 + cw2) - max(cx1, cx2) > 0.0
    elif direction == "Right":
        if dx <= 2.0:
            return None
        primary = dx
        ortho = abs(dy)
        overlap = min(cy1 + ch1, cy2 + ch2) - max(cy1, cy2) > 0.0
    elif direction == "Left":
        if dx >= -2.0:
            return None
        primary = -dx
        ortho = abs(dy)
        overlap = min(cy1 + ch1, cy2 + ch2) - max(cy1, cy2) > 0.0
    else:
        return None

    penalty = 0.55 if overlap else 2.6
    return primary + ortho * penalty


def pick_spatial_target(
    current_idx: Optional[int],
    rects: List[Rect],
    direction: str,
) -> Optional[int]:
    """Choisit le prochain index focalisable dans `direction` (repli circulaire en ordre de lecture)."""
    n = len(rects)
    if n == 0:
        return None
    if direction not in ("Up", "Down", "Left", "Right"):
        return None

    order = sorted(range(n), key=lambda i: (int(rects[i][1] // 16.0), rects[i][0], i))
    if current_idx is None or not (0 <= current_idx < n):
        return order[0] if direction in ("Down", "Right") else order[-1]
    if n == 1:
        return 0

    cur_rect = rects[current_idx]
    best_idx: Optional[int] = None
    best_score: Optional[float] = None
    for idx, cand_rect in enumerate(rects):
        if idx == current_idx:
            continue
        sc = score_spatial_candidate(cur_rect, cand_rect, direction)
        if sc is not None and (best_score is None or sc < best_score):
            best_score = sc
            best_idx = idx

    if best_idx is not None:
        return best_idx

    pos = order.index(current_idx)
    step = 1 if direction in ("Down", "Right") else -1
    return order[(pos + step) % n]


def _is_text_or_native_arrow_widget(w: Optional[Gtk.Widget], direction: str) -> bool:
    if w is None:
        return False
    cls_name = w.__class__.__name__
    if isinstance(w, (Gtk.TextView, Gtk.TreeView, Gtk.IconView)):
        return True
    if any(tok in cls_name for tok in ("VteTerminal", "WebKitWebView", "Terminal")):
        return True
    if direction in ("Left", "Right"):
        if isinstance(w, (Gtk.Entry, Gtk.SpinButton, Gtk.Scale)):
            return True
        if cls_name == "SegmentedSlider":
            return True
    return False


def _is_chrome_button(w: Gtk.Widget) -> bool:
    ctx = w.get_style_context()
    return any(ctx.has_class(c) for c in _CHROME_CLASSES)


def _is_navigable_leaf(w: Gtk.Widget) -> bool:
    if not w.get_can_focus() or not w.is_visible() or not w.get_sensitive():
        return False
    if isinstance(w, Gtk.Button):
        return not _is_chrome_button(w)
    if isinstance(
        w,
        (
            Gtk.Entry,
            Gtk.ComboBox,
            Gtk.CheckButton,
            Gtk.RadioButton,
            Gtk.Scale,
            Gtk.Switch,
            Gtk.SpinButton,
        ),
    ):
        return True
    if isinstance(w, Gtk.DrawingArea) and w.__class__.__name__ in ("CyberSwitch", "SegmentedSlider"):
        return True
    return False


def collect_navigable_widgets(root: Gtk.Widget) -> List[Gtk.Widget]:
    """Parcourt uniquement les enfants visibles/actifs (page courante de Stack/Notebook)."""
    out: List[Gtk.Widget] = []
    seen: set[int] = set()

    def _walk(node: Optional[Gtk.Widget]) -> None:
        if node is None or not node.get_visible() or not node.get_sensitive():
            return
        nid = id(node)
        if nid in seen:
            return
        seen.add(nid)

        if _is_navigable_leaf(node):
            out.append(node)
            return

        if isinstance(node, Gtk.Stack):
            vis = node.get_visible_child()
            if vis is not None:
                _walk(vis)
            return

        if isinstance(node, Gtk.Notebook):
            pg_idx = node.get_current_page()
            if pg_idx >= 0:
                _walk(node.get_nth_page(pg_idx))
            return

        if isinstance(node, Gtk.Container):
            for ch in node.get_children():
                _walk(ch)

    _walk(root)
    return out


def _widget_rect_in_window(win: Gtk.Window, w: Gtk.Widget) -> Optional[Rect]:
    alloc = w.get_allocation()
    if alloc.width <= 0 or alloc.height <= 0:
        return None
    coords = w.translate_coordinates(win, 0, 0)
    if coords is None:
        return None
    x, y = coords
    return (float(x), float(y), float(alloc.width), float(alloc.height))


def _scroll_widget_into_view(win: Gtk.Window, target: Gtk.Widget) -> None:
    parent = target.get_parent()
    while parent is not None and parent is not win:
        if isinstance(parent, Gtk.ScrolledWindow):
            vadj = parent.get_vadjustment()
            if vadj is not None:
                coords = target.translate_coordinates(parent, 0, 0)
                if coords is not None:
                    _, ty = coords
                    th = float(target.get_allocation().height or 24)
                    page = float(vadj.get_page_size())
                    val = float(vadj.get_value())
                    upper = float(vadj.get_upper())
                    if ty < 0:
                        vadj.set_value(max(0.0, val + ty - 12.0))
                    elif page > 0 and ty + th > page:
                        vadj.set_value(min(max(0.0, upper - page), val + (ty + th - page) + 12.0))
        parent = parent.get_parent()


def install_arrow_navigation(
    win: Gtk.Window,
    on_focus_changed: Optional[Callable[[Gtk.Widget], None]] = None,
) -> int:
    """Installe la navigation spatiale par flèches sur `win` via `connect_after`."""
    if getattr(win, "_pk_arrow_nav_installed", False):
        return 0

    def _on_key(_w: Gtk.Widget, event: Gdk.EventKey) -> bool:
        keyname = Gdk.keyval_name(event.keyval) or ""
        direction = _ARROW_MAP.get(keyname)
        if direction is None:
            return False

        # Préserver tous les raccourcis modifiés (Ctrl / Alt / Super)
        mod_mask = (
            Gdk.ModifierType.CONTROL_MASK
            | Gdk.ModifierType.MOD1_MASK
            | Gdk.ModifierType.SUPER_MASK
        )
        if event.state & mod_mask:
            return False

        cur_focus = win.get_focus()
        if _is_text_or_native_arrow_widget(cur_focus, direction):
            return False

        widgets = collect_navigable_widgets(win)
        if not widgets:
            return False

        # Si la fenêtre n'est pas réalisée (tests headless), ordre linéaire simple
        if not win.get_realized():
            cur_idx = widgets.index(cur_focus) if cur_focus in widgets else None
            if cur_idx is None:
                next_idx = 0 if direction in ("Down", "Right") else len(widgets) - 1
            else:
                step = 1 if direction in ("Down", "Right") else -1
                next_idx = (cur_idx + step) % len(widgets)
            target = widgets[next_idx]
            target.grab_focus()
            if on_focus_changed is not None:
                on_focus_changed(target)
            return True

        valid_widgets: List[Gtk.Widget] = []
        rects: List[Rect] = []
        for cand in widgets:
            rc = _widget_rect_in_window(win, cand)
            if rc is not None:
                valid_widgets.append(cand)
                rects.append(rc)

        if not valid_widgets:
            return False

        cur_idx = valid_widgets.index(cur_focus) if cur_focus in valid_widgets else None
        nxt = pick_spatial_target(cur_idx, rects, direction)
        if nxt is None:
            return False
        target = valid_widgets[nxt]
        target.grab_focus()
        _scroll_widget_into_view(win, target)
        if on_focus_changed is not None:
            on_focus_changed(target)
        return True

    hid = win.connect_after("key-press-event", _on_key)
    win._pk_arrow_nav_installed = True  # type: ignore[attr-defined]
    return int(hid)
