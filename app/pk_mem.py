#!/usr/bin/env python3
"""
Project_K — Utilitaires Mémoire Légers (`app/pk_mem.py`).
Libère la mémoire Python et les pages glibc inutilisées après des opérations lourdes
(décodage d'images, miniatures, chargement du graphe 3D, nettoyage d'historique).
"""

from __future__ import annotations

import ctypes
import gc

_LIBC = None
_LIBC_PROBED = False


def trim_process_memory() -> bool:
    """Force un passage `gc.collect()` puis `malloc_trim(0)` glibc si disponible.

    Retourne True si `malloc_trim(0)` a été appelé avec succès, False sinon.
    """
    global _LIBC, _LIBC_PROBED
    try:
        gc.collect()
    except Exception:
        pass
    if not _LIBC_PROBED:
        _LIBC_PROBED = True
        try:
            lib = ctypes.CDLL("libc.so.6")
            trim_fn = getattr(lib, "malloc_trim", None)
            if trim_fn is not None:
                trim_fn.argtypes = [ctypes.c_size_t]
                trim_fn.restype = ctypes.c_int
                _LIBC = trim_fn
        except Exception:
            _LIBC = None
    if _LIBC is not None:
        try:
            _LIBC(0)
            return True
        except Exception:
            return False
    return False
