#!/usr/bin/env python3
"""
Project_K — Préparation du deck de cartes de Tarot Cyberpunk pour Fastfetch.
Recadre automatiquement la carte verticale (contour néon + numéro + titre)
hors du fond noir des images HD 16:9, puis sauvegarde des PNG optimisés (~70-110 Ko)
dans `overlay-os/fastfetch/tarot/`.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys
from typing import List, Optional, Tuple

from PIL import Image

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


def _detect_nonblack_bbox(img: Image.Image, threshold: int = 20, margin: int = 18) -> Optional[Tuple[int, int, int, int]]:
    rgb = img.convert("RGB")
    w, h = rgb.size
    px = rgb.load()
    # Balayage rapide sur la grille (pas 2 px) pour isoler la carte lumineuse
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
            bbox = _detect_nonblack_bbox(rgb, threshold=20, margin=18)
            cropped = rgb.crop(bbox) if bbox else rgb
            cw, ch = cropped.size
            if ch > target_height:
                nw = max(1, int(round(cw * (target_height / float(ch)))))
                cropped = cropped.resize((nw, target_height), Image.Resampling.LANCZOS)
            dest = out_dir / cname
            cropped.save(dest, format="PNG", optimize=True)
            written.append(dest)
    return written


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Recadre le deck de tarot cyberpunk pour Fastfetch.")
    parser.add_argument("sources", nargs="*", help="Dossiers sources (défaut: ~/Images et ~/Images/tarot)")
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
            print(f"OK  {w.name}  ({im.width}x{im.height}, {size_kb:.1f} Ko)")
    if not written:
        print("Aucune carte de tarot trouvée.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
