#!/usr/bin/env python3
"""
Project_K — Préparation du deck de cartes de Tarot Cyberpunk pour Fastfetch.
Recadre automatiquement la carte verticale (contour néon + numéro + titre)
hors du fond noir des images HD 16:9, supprime proprement le fond noir extérieur
et l'intérieur des lettres (PNG RGBA transparent, zéro trou dans l'illustration,
halo néon dé-prémultiplié sans frange noire), puis sauvegarde dans
`overlay-os/fastfetch/tarot/`.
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
TAROT_RE = re.compile(r"(emperor|empress|chariot|jugement|judgement|tarot)", re.IGNORECASE)

CANONICAL_NAMES = (
    ("empress", "03_empress.png"),
    ("emperor", "04_emperor.png"),
    ("chariot", "07_chariot.png"),
    ("jugement", "20_jugement.png"),
    ("judgement", "20_jugement.png"),
)


def _canonical_filename(src: Path) -> str:
    low = src.stem.lower()
    for key, out_name in CANONICAL_NAMES:
        if key in low:
            return out_name
    slug = re.sub(r"[^a-z0-9_]+", "_", low).strip("_")
    return f"{slug or 'card'}.png"


def _detect_nonblack_bbox(img: Image.Image, threshold: int = 20, margin: int = 6) -> Optional[Tuple[int, int, int, int]]:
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
    min_lit = int(w * 0.58)
    best_y = int(h * 0.87)
    for y in range(y_start, y_end):
        off = y * w
        lit = barrier_data.count(255, off, off + w)
        if lit >= min_lit:
            best_y = y
    return best_y


def _remove_black_background(rgb_img: Image.Image) -> Image.Image:
    """Retire le fond noir extérieur + la bande titre en préservant 100 % l'intérieur du cadre."""
    pad = 2
    cw, ch = rgb_img.size
    w, h = cw + pad * 2, ch + pad * 2
    padded = Image.new("RGB", (w, h), (0, 0, 0))
    padded.paste(rgb_img, (pad, pad))

    # Canal max(R,G,B) pour bâtir la barrière néon et calculer l'alpha doux
    r_ch, g_ch, b_ch = padded.split()
    raw_bytes = padded.tobytes()

    # Masque barrière binaire (pixels >= 55) dilaté de 1 px pour fermer toute micro-fissure
    max_img = Image.new("L", (w, h))
    max_buf = bytearray(w * h)
    bar_buf = bytearray(w * h)
    for i in range(w * h):
        j = i * 3
        rv = raw_bytes[j]
        gv = raw_bytes[j + 1]
        bv = raw_bytes[j + 2]
        m = rv if rv >= gv else gv
        if bv > m:
            m = bv
        max_buf[i] = m
        if m >= 55:
            bar_buf[i] = 255
    del r_ch, g_ch, b_ch
    max_img.frombytes(bytes(max_buf))
    barrier = Image.frombytes("L", (w, h), bytes(bar_buf)).filter(ImageFilter.MaxFilter(3))

    frame_bottom_y = _find_frame_bottom_y(barrier.tobytes(), w, h)

    # Flood-fill extérieur 4-connexe depuis (0, 0) sur la barrière fermée
    ImageDraw.floodfill(barrier, (0, 0), 128, thresh=0)
    ext_bytes = barrier.tobytes()

    # Table d'alpha + dé-prémultiplication RGB pour les pixels extérieurs et la zone titre
    out_rgba = bytearray(w * h * 4)
    low_t = 14
    high_t = 88
    span = float(high_t - low_t)
    alpha_lut = [0] * 256
    for mv in range(256):
        if mv <= low_t:
            alpha_lut[mv] = 0
        elif mv >= high_t:
            alpha_lut[mv] = 255
        else:
            alpha_lut[mv] = int(round(255.0 * (((mv - low_t) / span) ** 0.85)))

    for y in range(h):
        row_off = y * w
        is_title_band = y > frame_bottom_y
        for x in range(w):
            i = row_off + x
            j = i * 3
            k = i * 4
            rv = raw_bytes[j]
            gv = raw_bytes[j + 1]
            bv = raw_bytes[j + 2]
            if is_title_band or ext_bytes[i] == 128:
                m = max_buf[i]
                a = alpha_lut[m]
                if a == 0:
                    out_rgba[k] = 0
                    out_rgba[k + 1] = 0
                    out_rgba[k + 2] = 0
                    out_rgba[k + 3] = 0
                elif a == 255:
                    out_rgba[k] = rv
                    out_rgba[k + 1] = gv
                    out_rgba[k + 2] = bv
                    out_rgba[k + 3] = 255
                else:
                    scale = 255.0 / float(a)
                    nr = int(round(rv * scale))
                    ng = int(round(gv * scale))
                    nb = int(round(bv * scale))
                    out_rgba[k] = 255 if nr > 255 else nr
                    out_rgba[k + 1] = 255 if ng > 255 else ng
                    out_rgba[k + 2] = 255 if nb > 255 else nb
                    out_rgba[k + 3] = a
            else:
                out_rgba[k] = rv
                out_rgba[k + 1] = gv
                out_rgba[k + 2] = bv
                out_rgba[k + 3] = 255

    res = Image.frombytes("RGBA", (w, h), bytes(out_rgba))
    # Retirer le padding temporaire de 2 px puis recadrer au plus juste sur alpha > 8
    res = res.crop((pad, pad, pad + cw, pad + ch))
    alpha_mask = res.getchannel("A").point(lambda v: 255 if v > 8 else 0)
    bbox = alpha_mask.getbbox()
    if bbox:
        l, t, r, b = bbox
        m_px = 2
        res = res.crop((max(0, l - m_px), max(0, t - m_px), min(res.width, r + m_px), min(res.height, b + m_px)))
    return res


def prepare_deck(src_dirs: List[Path], out_dir: Path, target_height: int = 560) -> List[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    found: List[Path] = []
    seen_names: set[str] = set()
    for sdir in src_dirs:
        if not sdir.is_dir():
            continue
        for p in sorted(sdir.iterdir()):
            if not p.is_file():
                continue
            if p.suffix.lower() not in (".jpg", ".jpeg", ".png", ".webp"):
                continue
            if sdir.name.lower() == "tarot" or TAROT_RE.search(p.name):
                cname = _canonical_filename(p)
                if cname not in seen_names:
                    seen_names.add(cname)
                    found.append(p)

    written: List[Path] = []
    for src in found:
        cname = _canonical_filename(src)
        with Image.open(src) as im:
            rgb = im.convert("RGB")
            bbox = _detect_nonblack_bbox(rgb, threshold=20, margin=6)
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
    parser = argparse.ArgumentParser(description="Recadre et détoure (RGBA transparent) le deck de tarot cyberpunk pour Fastfetch.")
    parser.add_argument("sources", nargs="*", help="Dossiers sources (défaut: ~/Images/tarot et ~/Images)")
    parser.add_argument("--out", type=str, default=str(DEFAULT_OUT), help="Dossier de sortie PNG")
    parser.add_argument("--height", type=int, default=560, help="Hauteur cible en pixels")
    args = parser.parse_args(argv)

    src_dirs = [Path(s).expanduser() for s in args.sources] if args.sources else [
        Path.home() / "Images" / "tarot",
        Path.home() / "Images",
    ]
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
