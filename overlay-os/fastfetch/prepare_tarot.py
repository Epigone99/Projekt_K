#!/usr/bin/env python3
"""
Project_K — Préparation du deck complet de 22 cartes de Tarot Cyberpunk pour Fastfetch.
Recadre automatiquement la carte verticale (contour néon net + numéro + titre)
hors du fond noir des images HD 16:9, supprime totalement le halo flou extérieur
et le fond noir autour des lettres (PNG RGBA net, zéro bavure externe, zéro trou
dans l'illustration), puis sauvegarde dans `overlay-os/fastfetch/tarot/`.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys
from typing import List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFilter

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_OUT = Path(__file__).resolve().parent / "tarot"
TAROT_RE = re.compile(
    r"(fool|magician|priest|empress|emperor|ierophant|hierophant|lovers|chariot|"
    r"justice|hermit|fortune|strengh|strength|pendu|hanged|mort|death|"
    r"temp[eé]rence|temperance|devil|tower|stars?|moon|sun|jugement|judgement|"
    r"world|tarot)",
    re.IGNORECASE,
)
NUMBERED_CARD_RE = re.compile(r"^\d+_[A-Za-zÀ-ÿ]+")

CANONICAL_NAMES = (
    ("fool", "00_fool.png"),
    ("magician", "01_magician.png"),
    ("priest", "02_high_priestess.png"),
    ("empress", "03_empress.png"),
    ("emperor", "04_emperor.png"),
    ("hierophant", "05_hierophant.png"),
    ("ierophant", "05_hierophant.png"),
    ("lovers", "06_lovers.png"),
    ("chariot", "07_chariot.png"),
    ("justice", "08_justice.png"),
    ("hermit", "09_hermit.png"),
    ("fortune", "10_wheel_of_fortune.png"),
    ("strength", "11_strength.png"),
    ("strengh", "11_strength.png"),
    ("pendu", "12_hanged_man.png"),
    ("hanged", "12_hanged_man.png"),
    ("mort", "13_death.png"),
    ("death", "13_death.png"),
    ("tempérence", "14_temperance.png"),
    ("temperance", "14_temperance.png"),
    ("devil", "15_devil.png"),
    ("tower", "16_tower.png"),
    ("star", "17_star.png"),
    ("moon", "18_moon.png"),
    ("sun", "19_sun.png"),
    ("jugement", "20_jugement.png"),
    ("judgement", "20_jugement.png"),
    ("world", "21_world.png"),
)

BARRIER_T = 74
TITLE_LOW_T = 74
TITLE_HIGH_T = 120
EDGE_LOW_T = 50


def _canonical_filename(src: Path) -> str:
    low = src.stem.lower()
    for key, out_name in CANONICAL_NAMES:
        if key in low:
            return out_name
    slug = re.sub(r"[^a-z0-9_]+", "_", low).strip("_")
    return f"{slug or 'card'}.png"


def _detect_nonblack_bbox(img: Image.Image, threshold: int = 70, margin: int = 8) -> Optional[Tuple[int, int, int, int]]:
    rgb = img.convert("RGB")
    w, h = rgb.size
    px = rgb.load()
    min_x, min_y = w, h
    max_x, max_y = -1, -1
    for y in range(0, h, 2):
        for x in range(0, w, 2):
            r, g, b = px[x, y]
            if r > threshold or g > threshold or b > threshold:
                if x < min_x:
                    min_x = x
                if x > max_x:
                    max_x = x
                if y < min_y:
                    min_y = y
                if y > max_y:
                    max_y = y
    if max_x <= min_x or max_y <= min_y:
        return None
    left = max(0, min_x - margin)
    top = max(0, min_y - margin)
    right = min(w, max_x + margin + 1)
    bottom = min(h, max_y + margin + 1)
    return (left, top, right, bottom)


def _find_frame_bottom_y(barrier_data: bytes, w: int, h: int) -> int:
    """Repère la ligne basse continue du cadre néon (juste au-dessus du numéro et du titre)."""
    y_start = int(h * 0.72)
    y_end = int(h * 0.94)
    min_lit = int(w * 0.50)
    best_y = int(h * 0.87)
    for y in range(y_start, y_end):
        off = y * w
        lit = barrier_data.count(255, off, off + w)
        if lit >= min_lit:
            best_y = y
    return min(h - 1, best_y + 2)


def _remove_black_background(rgb_img: Image.Image) -> Image.Image:
    """Retire nettement le halo externe et le fond noir du titre en gardant le cadre et l'art intacts."""
    pad = 4
    cw, ch = rgb_img.size
    w, h = cw + pad * 2, ch + pad * 2
    padded = Image.new("RGB", (w, h), (0, 0, 0))
    padded.paste(rgb_img, (pad, pad))

    raw_bytes = padded.tobytes()
    total = w * h
    max_buf = bytearray(total)
    raw_bar = bytearray(total)
    for i in range(total):
        j = i * 3
        rv = raw_bytes[j]
        gv = raw_bytes[j + 1]
        bv = raw_bytes[j + 2]
        m = rv if rv >= gv else gv
        if bv > m:
            m = bv
        max_buf[i] = m
        if m >= BARRIER_T:
            raw_bar[i] = 255

    closed_bar = Image.frombytes("L", (w, h), bytes(raw_bar)).filter(ImageFilter.MaxFilter(3))
    frame_bottom_y = _find_frame_bottom_y(closed_bar.tobytes(), w, h)

    # Flood-fill extérieur 4-connexe depuis (0, 0) sur la barrière fermée
    ImageDraw.floodfill(closed_bar, (0, 0), 128, thresh=0)
    ext_bytes = closed_bar.tobytes()

    out_rgba = bytearray(total * 4)
    title_span = float(TITLE_HIGH_T - TITLE_LOW_T)
    edge_span = float(BARRIER_T - EDGE_LOW_T)

    for y in range(h):
        row_off = y * w
        is_title_band = y > frame_bottom_y
        has_up = y > 0
        has_down = y < h - 1
        for x in range(w):
            i = row_off + x
            j = i * 3
            k = i * 4
            rv = raw_bytes[j]
            gv = raw_bytes[j + 1]
            bv = raw_bytes[j + 2]
            m = max_buf[i]

            if is_title_band:
                if m <= TITLE_LOW_T:
                    continue
                if m >= TITLE_HIGH_T:
                    out_rgba[k] = rv
                    out_rgba[k + 1] = gv
                    out_rgba[k + 2] = bv
                    out_rgba[k + 3] = 255
                else:
                    a = int(round(255.0 * ((m - TITLE_LOW_T) / title_span)))
                    out_rgba[k] = rv
                    out_rgba[k + 1] = gv
                    out_rgba[k + 2] = bv
                    out_rgba[k + 3] = a
            elif ext_bytes[i] == 128:
                continue
            elif raw_bar[i] == 0 and (
                (x > 0 and ext_bytes[i - 1] == 128)
                or (x < w - 1 and ext_bytes[i + 1] == 128)
                or (has_up and ext_bytes[i - w] == 128)
                or (has_down and ext_bytes[i + w] == 128)
            ):
                if m <= EDGE_LOW_T:
                    continue
                a = int(round(255.0 * ((m - EDGE_LOW_T) / edge_span)))
                if a > 255:
                    a = 255
                out_rgba[k] = rv
                out_rgba[k + 1] = gv
                out_rgba[k + 2] = bv
                out_rgba[k + 3] = a
            else:
                out_rgba[k] = rv
                out_rgba[k + 1] = gv
                out_rgba[k + 2] = bv
                out_rgba[k + 3] = 255

    res = Image.frombytes("RGBA", (w, h), bytes(out_rgba))
    res = res.crop((pad, pad, pad + cw, pad + ch))
    alpha_mask = res.getchannel("A").point(lambda v: 255 if v > 16 else 0)
    bbox = alpha_mask.getbbox()
    if bbox:
        l, t, r, b = bbox
        m_px = 6
        res = res.crop((max(0, l - m_px), max(0, t - m_px), min(res.width, r + m_px), min(res.height, b + m_px)))
    return res


def prepare_deck(src_dirs: List[Path], out_dir: Path, target_height: int = 560) -> List[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    found: List[Path] = []
    seen_names: set[str] = set()
    for sdir in src_dirs:
        if not sdir.is_dir():
            continue
        is_tarot_dir = "tarot" in sdir.name.lower()
        for p in sorted(sdir.iterdir()):
            if not p.is_file():
                continue
            if p.suffix.lower() not in (".jpg", ".jpeg", ".png", ".webp"):
                continue
            if is_tarot_dir or TAROT_RE.search(p.name) or NUMBERED_CARD_RE.match(p.stem):
                cname = _canonical_filename(p)
                if cname not in seen_names:
                    seen_names.add(cname)
                    found.append(p)

    written: List[Path] = []
    for src in found:
        cname = _canonical_filename(src)
        with Image.open(src) as im:
            rgb = im.convert("RGB")
            bbox = _detect_nonblack_bbox(rgb, threshold=70, margin=8)
            cropped = rgb.crop(bbox) if bbox else rgb
            rgba = _remove_black_background(cropped)
            rw, rh = rgba.size
            if rh > target_height:
                nw = max(1, int(round(rw * (target_height / float(rh)))))
                rgba = rgba.resize((nw, target_height), Image.Resampling.LANCZOS)
            dest = out_dir / cname
            rgba.save(dest, format="PNG", optimize=True)
            written.append(dest)
    return written


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Recadre et détoure nettement (RGBA sans halo) les 22 cartes de tarot cyberpunk pour Fastfetch."
    )
    parser.add_argument(
        "sources",
        nargs="*",
        help="Dossiers sources (défaut: ~/.Documents/Images/Tarot_Cyberpunk, ~/Images/Tarot_Cyberpunk, ~/Images/tarot, ~/Images)",
    )
    parser.add_argument("--out", type=str, default=str(DEFAULT_OUT), help="Dossier de sortie PNG")
    parser.add_argument("--height", type=int, default=560, help="Hauteur cible en pixels")
    args = parser.parse_args(argv)

    src_dirs = (
        [Path(s).expanduser() for s in args.sources]
        if args.sources
        else [
            Path.home() / ".Documents" / "Images" / "Tarot_Cyberpunk",
            Path.home() / "Images" / "Tarot_Cyberpunk",
            Path.home() / "Images" / "tarot",
            Path.home() / "Images",
        ]
    )
    out_dir = Path(args.out).expanduser()
    written = prepare_deck(src_dirs, out_dir, target_height=max(200, args.height))
    for w in written:
        size_kb = w.stat().st_size / 1024.0
        with Image.open(w) as im:
            print(f"OK  {w.name}  ({im.mode}, {im.width}x{im.height}, {size_kb:.1f} Ko)")
    if not written:
        print("Aucune carte de tarot trouvée.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
