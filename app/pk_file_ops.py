#!/usr/bin/env python3
"""
Project_K — Opérations & Services pour Fichiers · K (`app/pk_file_ops.py`).
Regroupe sans dépendance UI :
  - Emplacements XDG standard (Dossier personnel, Bureau, Documents, Téléchargements, Images, Musique, Vidéos)
  - Détection & gestion des disques internes et clés USB (`lsblk` + sysfs + montage/démontage/éjection)
  - Inspection complète des propriétés (fichiers, dossiers récursifs, multi-sélection, permissions chmod, SHA-256)
  - Aperçus riches (images, texte/code, DOCX/ODT, PDF, archives, dossiers) + cache LRU de miniatures
  - Opérations par lot (copier/déplacer/coller, dupliquer, corbeille, suppression définitive, vider corbeille, zip/unzip)
  - Encodage/décodage Drag-and-Drop (`text/uri-list`)
"""

from collections import OrderedDict
from datetime import datetime
import grp
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import pwd
import re
import shutil
import stat
import subprocess
import threading
import urllib.parse
from typing import Any, Callable, Dict, List, Optional, Tuple

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".bmp", ".ico"}
ARCHIVE_EXTENSIONS = {".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".zst", ".7z", ".rar", ".deb"}
DOCUMENT_EXTENSIONS = {".docx", ".odt", ".rtf"}
PDF_EXTENSIONS = {".pdf"}
AUDIO_EXTENSIONS = {".mp3", ".wav", ".flac", ".ogg", ".m4a", ".opus", ".aac"}
VIDEO_EXTENSIONS = {".mp4", ".mkv", ".webm", ".avi", ".mov", ".m4v"}
CODE_EXTENSIONS = {
    ".py", ".pyw", ".js", ".mjs", ".ts", ".tsx", ".jsx", ".c", ".h", ".cpp", ".hpp",
    ".rs", ".go", ".java", ".kt", ".sh", ".bash", ".zsh", ".fish", ".lua", ".sql",
    ".html", ".htm", ".css", ".scss", ".json", ".toml", ".yaml", ".yml", ".xml", ".ini", ".conf",
}
SPREADSHEET_EXTENSIONS = {".csv", ".tsv", ".ods", ".xlsx"}
TEXT_EXTRA_MIMES = {
    "application/json",
    "application/javascript",
    "application/xml",
    "application/x-sh",
    "application/x-python-code",
    "application/toml",
    "application/yaml",
}

_SYSTEM_SKIP_MOUNTS = {"/boot", "/boot/efi", "/efi", "[SWAP]"}
_SKIP_INTERNAL_FSTYPES = {"", "swap", "linux_raid_member", "lvm2_member", "crypto_luks"}
_MIN_INTERNAL_PART_BYTES = 512 * 1024 * 1024

_XDG_DEFS: List[Tuple[str, str, str, Tuple[str, ...]]] = [
    ("XDG_DESKTOP_DIR", "Bureau", "user-desktop-symbolic", ("Bureau", "Desktop")),
    ("XDG_DOCUMENTS_DIR", "Documents", "folder-documents-symbolic", ("Documents",)),
    ("XDG_DOWNLOAD_DIR", "Téléchargements", "folder-download-symbolic", ("Téléchargements", "Downloads")),
    ("XDG_PICTURES_DIR", "Images", "folder-pictures-symbolic", ("Images", "Pictures")),
    ("XDG_MUSIC_DIR", "Musique", "folder-music-symbolic", ("Musique", "Music")),
    ("XDG_VIDEOS_DIR", "Vidéos", "folder-videos-symbolic", ("Vidéos", "Videos")),
]


def format_bytes_human(size: int) -> str:
    n = max(0, int(size or 0))
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        kb = n / 1024.0
        return f"{kb:.0f} KB" if kb >= 100 else f"{kb:.1f} KB"
    if n < 1024 * 1024 * 1024:
        mb = n / (1024.0 * 1024.0)
        return f"{mb:.0f} MB" if mb >= 100 else f"{mb:.1f} MB"
    if n < 1024 * 1024 * 1024 * 1024:
        gb = n / (1024.0 * 1024.0 * 1024.0)
        return f"{gb:.0f} GB" if gb >= 100 else f"{gb:.1f} GB"
    return f"{n / (1024.0 ** 4):.2f} TB"


def format_mtime_short(ts: float) -> str:
    if not ts or ts <= 0:
        return "—"
    try:
        dt = datetime.fromtimestamp(ts)
        now = datetime.now()
        if dt.date() == now.date():
            return dt.strftime("%H:%M")
        if dt.year == now.year:
            return dt.strftime("%d/%m %H:%M")
        return dt.strftime("%d/%m/%Y")
    except (OSError, OverflowError, ValueError):
        return "—"


def format_timestamp_full(ts: float) -> str:
    if not ts or ts <= 0:
        return "—"
    try:
        return datetime.fromtimestamp(ts).strftime("%d/%m/%Y %H:%M:%S")
    except (OSError, OverflowError, ValueError):
        return "—"


# ══════════════════════════════════════════════════════════════════════
# 1. EMPLACEMENTS XDG STANDARD
# ══════════════════════════════════════════════════════════════════════


def _parse_user_dirs_file(cfg_path: Path, home: Path) -> Dict[str, Path]:
    out: Dict[str, Path] = {}
    if not cfg_path.is_file():
        return out
    try:
        text = cfg_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return out
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        val = val.replace("$HOME", str(home)).replace("${HOME}", str(home))
        if not val:
            continue
        p = Path(os.path.expanduser(val))
        if not p.is_absolute():
            p = home / p
        try:
            resolved = p.resolve()
        except OSError:
            continue
        # Ignorer les entrées XDG pointant sur $HOME lui-même (désactivées sous Linux)
        if resolved == home.resolve():
            continue
        out[key] = resolved
    return out


def discover_standard_places(home: Optional[Path] = None) -> List[Dict[str, Any]]:
    home_p = (home or Path.home()).resolve()
    places: List[Dict[str, Any]] = [
        {
            "id": "xdg_home",
            "name": "Dossier personnel",
            "path": str(home_p),
            "icon": "user-home-symbolic",
        }
    ]
    seen = {str(home_p)}
    xdg_map = _parse_user_dirs_file(home_p / ".config" / "user-dirs.dirs", home_p)

    for key, label, icon, fallbacks in _XDG_DEFS:
        cand: Optional[Path] = xdg_map.get(key)
        if cand is None or not cand.is_dir():
            cand = None
            for fb in fallbacks:
                fp = home_p / fb
                if fp.is_dir():
                    try:
                        cand = fp.resolve()
                    except OSError:
                        cand = fp
                    break
        if cand is None or not cand.is_dir():
            continue
        c_str = str(cand)
        if c_str in seen:
            continue
        seen.add(c_str)
        places.append(
            {
                "id": key.lower(),
                "name": label,
                "path": c_str,
                "icon": icon,
            }
        )
    return places


# ══════════════════════════════════════════════════════════════════════
# 2. DISQUES INTERNES & CLÉS USB
# ══════════════════════════════════════════════════════════════════════


def get_volume_usage(mountpoint: str) -> Dict[str, Any]:
    mp = (mountpoint or "").strip()
    if not mp or not os.path.isdir(mp):
        return {"total_bytes": 0, "used_bytes": 0, "free_bytes": 0, "used_pct": 0.0, "summary": ""}
    try:
        st = os.statvfs(mp)
        total = int(st.f_blocks * st.f_frsize)
        avail = int(st.f_bavail * st.f_frsize)
        used = max(0, total - int(st.f_bfree * st.f_frsize))
        pct = (used / total * 100.0) if total > 0 else 0.0
        summary = f"{format_bytes_human(used)} / {format_bytes_human(total)}" if total > 0 else ""
        return {
            "total_bytes": total,
            "used_bytes": used,
            "free_bytes": avail,
            "used_pct": round(min(100.0, max(0.0, pct)), 1),
            "summary": summary,
        }
    except OSError:
        return {"total_bytes": 0, "used_bytes": 0, "free_bytes": 0, "used_pct": 0.0, "summary": ""}


def get_path_disk_free_summary(path: Path) -> str:
    target = path
    while not target.exists() and target.parent != target:
        target = target.parent
    try:
        du = shutil.disk_usage(str(target))
        return f"{format_bytes_human(du.free)} libres / {format_bytes_human(du.total)}"
    except OSError:
        return ""


def parse_explorer_lsblk(
    raw_json: str,
    usb_sysfs: Optional[List[Dict[str, Any]]] = None,
    sys_block_root: Path = Path("/sys/block"),
) -> List[Dict[str, Any]]:
    from app.pk_devices_manager import _find_usb_port_for_block

    usb_map = {u["port"]: u for u in (usb_sysfs or []) if isinstance(u, dict) and u.get("port")}
    try:
        data = json.loads(raw_json or "{}")
    except json.JSONDecodeError:
        return []
    blocks = data.get("blockdevices") if isinstance(data, dict) else None
    if not isinstance(blocks, list):
        return []

    usb_volumes: List[Dict[str, Any]] = []
    internal_volumes: List[Dict[str, Any]] = []

    for dev in blocks:
        if not isinstance(dev, dict) or dev.get("type") != "disk":
            continue
        name = str(dev.get("name") or "")
        disk_path = str(dev.get("path") or f"/dev/{name}")
        disk_size = int(dev.get("size") or 0)
        vendor = str(dev.get("vendor") or "").strip()
        model = str(dev.get("model") or "").strip()
        tran = str(dev.get("tran") or "").strip().lower()
        serial = str(dev.get("serial") or "").strip()
        rm = bool(dev.get("rm"))
        hotplug = bool(dev.get("hotplug"))
        children = [c for c in (dev.get("children") or []) if isinstance(c, dict)]
        is_removable = rm or hotplug or tran == "usb"

        if is_removable:
            usb_port = _find_usb_port_for_block(name, sys_block_root=sys_block_root)
            u_info = usb_map.get(usb_port)
            if not u_info and usb_sysfs:
                for cand in usb_sysfs:
                    if isinstance(cand, dict) and "storage" in (cand.get("kinds") or []):
                        u_info = cand
                        usb_port = str(cand.get("port") or usb_port)
                        break
            usb_speed = str((u_info or {}).get("speed") or "")
            disk_label = " · ".join(x for x in (vendor, model) if x) or name
            targets = [c for c in children if c.get("type") == "part"] or [dev]
            for part in targets:
                p_name = str(part.get("name") or name)
                p_path = str(part.get("path") or f"/dev/{p_name}")
                p_size = int(part.get("size") or disk_size)
                p_fstype = str(part.get("fstype") or "").strip()
                p_label = str(part.get("label") or "").strip()
                p_uuid = str(part.get("uuid") or "").strip()
                p_ro = bool(part.get("ro") or dev.get("ro"))
                p_mps = [str(m) for m in (part.get("mountpoints") or []) if m]
                mp = str(part.get("mountpoint") or (p_mps[0] if p_mps else "")).strip()
                mounted = bool(mp)
                usage = get_volume_usage(mp) if mounted else {"total_bytes": 0, "used_bytes": 0, "free_bytes": 0, "used_pct": 0.0, "summary": ""}
                disp = p_label or (disk_label if p_path == disk_path else f"{disk_label} ({p_name})")
                usb_volumes.append(
                    {
                        "id": f"usb:{p_path}",
                        "kind": "usb",
                        "ejectable": True,
                        "name": disp,
                        "label": p_label or p_name,
                        "disk_name": name,
                        "disk_path": disk_path,
                        "part_name": p_name,
                        "part_path": p_path,
                        "vendor": vendor,
                        "model": model,
                        "transport": (tran or "usb").upper(),
                        "fstype": p_fstype.upper() if p_fstype else "—",
                        "uuid": p_uuid,
                        "serial": serial,
                        "readonly": p_ro,
                        "mountpoint": mp,
                        "mounted": mounted,
                        "size_bytes": p_size,
                        "size_human": format_bytes_human(p_size),
                        "used_bytes": usage["used_bytes"],
                        "free_bytes": usage["free_bytes"],
                        "used_pct": usage["used_pct"],
                        "usage_summary": usage["summary"],
                        "usb_port": usb_port,
                        "usb_speed": usb_speed,
                    }
                )
        else:
            targets = [c for c in children if c.get("type") == "part"]
            for part in targets:
                p_name = str(part.get("name") or "")
                p_path = str(part.get("path") or f"/dev/{p_name}")
                p_size = int(part.get("size") or 0)
                p_fstype = str(part.get("fstype") or "").strip().lower()
                p_label = str(part.get("label") or "").strip()
                p_uuid = str(part.get("uuid") or "").strip()
                p_ro = bool(part.get("ro") or dev.get("ro"))
                p_mps = [str(m) for m in (part.get("mountpoints") or []) if m]
                mp = str(part.get("mountpoint") or (p_mps[0] if p_mps else "")).strip()
                mounted = bool(mp)

                if mp in _SYSTEM_SKIP_MOUNTS:
                    continue
                if not mounted:
                    if p_fstype in _SKIP_INTERNAL_FSTYPES or p_size < _MIN_INTERNAL_PART_BYTES:
                        continue

                usage = get_volume_usage(mp) if mounted else {"total_bytes": 0, "used_bytes": 0, "free_bytes": 0, "used_pct": 0.0, "summary": ""}
                if mp == "/":
                    disp = p_label or "Système"
                elif p_label:
                    disp = p_label
                elif mounted:
                    disp = Path(mp).name or model or p_name
                else:
                    disp = f"Volume {p_fstype.upper()} ({format_bytes_human(p_size)})"

                internal_volumes.append(
                    {
                        "id": f"disk:{p_path}",
                        "kind": "internal",
                        "ejectable": False,
                        "name": disp,
                        "label": p_label or disp,
                        "disk_name": name,
                        "disk_path": disk_path,
                        "part_name": p_name,
                        "part_path": p_path,
                        "vendor": vendor,
                        "model": model,
                        "transport": (tran or "SATA").upper(),
                        "fstype": p_fstype.upper() if p_fstype else "—",
                        "uuid": p_uuid,
                        "serial": serial,
                        "readonly": p_ro,
                        "mountpoint": mp,
                        "mounted": mounted,
                        "size_bytes": p_size,
                        "size_human": format_bytes_human(p_size),
                        "used_bytes": usage["used_bytes"],
                        "free_bytes": usage["free_bytes"],
                        "used_pct": usage["used_pct"],
                        "usage_summary": usage["summary"],
                        "usb_port": "",
                        "usb_speed": "",
                    }
                )

    usb_volumes.sort(key=lambda v: (0 if v["mounted"] else 1, v["name"].lower()))
    internal_volumes.sort(
        key=lambda v: (0 if v["mountpoint"] == "/" else (1 if v["mounted"] else 2), v["name"].lower())
    )
    return usb_volumes + internal_volumes


def _dry_run_volumes() -> List[Dict[str, Any]]:
    return [
        {
            "id": "usb:/dev/sdb1",
            "kind": "usb",
            "ejectable": True,
            "name": "PROJECT_K_USB",
            "label": "PROJECT_K_USB",
            "disk_name": "sdb",
            "disk_path": "/dev/sdb",
            "part_name": "sdb1",
            "part_path": "/dev/sdb1",
            "vendor": "SanDisk",
            "model": "Ultra USB 3.0",
            "transport": "USB",
            "fstype": "VFAT",
            "uuid": "ABCD-1234",
            "serial": "DEMO-USB-001",
            "readonly": False,
            "mountpoint": "/tmp",
            "mounted": True,
            "size_bytes": 62913511424,
            "size_human": "58.6 GB",
            "used_bytes": 15247133900,
            "free_bytes": 47666377524,
            "used_pct": 24.2,
            "usage_summary": "14.2 GB / 58.6 GB",
            "usb_port": "1-2",
            "usb_speed": "5 Gbps",
        },
        {
            "id": "usb:/dev/sdc1",
            "kind": "usb",
            "ejectable": True,
            "name": "CLÉ_SAUVEGARDE",
            "label": "CLÉ_SAUVEGARDE",
            "disk_name": "sdc",
            "disk_path": "/dev/sdc",
            "part_name": "sdc1",
            "part_path": "/dev/sdc1",
            "vendor": "Generic",
            "model": "Flash Disk",
            "transport": "USB",
            "fstype": "EXFAT",
            "uuid": "EFGH-5678",
            "serial": "DEMO-USB-002",
            "readonly": False,
            "mountpoint": "",
            "mounted": False,
            "size_bytes": 31457280000,
            "size_human": "29.3 GB",
            "used_bytes": 0,
            "free_bytes": 0,
            "used_pct": 0.0,
            "usage_summary": "",
            "usb_port": "2-1",
            "usb_speed": "480 Mbps",
        },
        {
            "id": "disk:/dev/nvme0n1p2",
            "kind": "internal",
            "ejectable": False,
            "name": "Système",
            "label": "PROJECT_K_ROOT",
            "disk_name": "nvme0n1",
            "disk_path": "/dev/nvme0n1",
            "part_name": "nvme0n1p2",
            "part_path": "/dev/nvme0n1p2",
            "vendor": "",
            "model": "NVMe SSD",
            "transport": "NVME",
            "fstype": "EXT4",
            "uuid": "00000000-0000-0000-0000-000000000001",
            "serial": "",
            "readonly": False,
            "mountpoint": "/",
            "mounted": True,
            "size_bytes": 418759311360,
            "size_human": "390.0 GB",
            "used_bytes": 20937965568,
            "free_bytes": 397821345792,
            "used_pct": 5.0,
            "usage_summary": "19.5 GB / 390.0 GB",
            "usb_port": "",
            "usb_speed": "",
        },
    ]


def list_explorer_volumes(dry_run: Optional[bool] = None) -> List[Dict[str, Any]]:
    is_dry = (os.environ.get("PROJECT_K_DRY_RUN") == "1") if dry_run is None else bool(dry_run)
    if is_dry:
        return _dry_run_volumes()
    if not shutil.which("lsblk"):
        return []
    from app.pk_devices_manager import _run_cmd, read_sysfs_usb_devices

    usb_sysfs = read_sysfs_usb_devices()
    rc, out, _err = _run_cmd(
        [
            "lsblk",
            "-J",
            "-b",
            "-o",
            "NAME,PATH,SIZE,TYPE,FSTYPE,LABEL,MODEL,VENDOR,TRAN,RM,RO,HOTPLUG,MOUNTPOINT,MOUNTPOINTS,UUID,SERIAL",
        ],
        timeout=4.0,
    )
    if rc != 0 or not out:
        return []
    return parse_explorer_lsblk(out, usb_sysfs=usb_sysfs)


def mount_volume(vol: Dict[str, Any], dry_run: bool = False) -> Tuple[bool, str, str]:
    from app.pk_devices_manager import _clean_part_mount_label, _run_cmd, mount_usb_partition

    ok, msg = mount_usb_partition(vol, dry_run=dry_run)
    if not ok:
        return (False, msg, "")
    if dry_run:
        lbl = _clean_part_mount_label(str(vol.get("label") or ""), str(vol.get("part_name") or ""))
        user = os.environ.get("USER") or "user"
        return (True, msg, f"/run/media/{user}/{lbl}")
    part = str(vol.get("part_path") or vol.get("disk_path") or "")
    mp = ""
    if part and shutil.which("lsblk"):
        rc, out, _ = _run_cmd(["lsblk", "-nr", "-o", "MOUNTPOINT", part], timeout=3.0)
        if rc == 0 and out:
            for line in out.splitlines():
                if line.strip():
                    mp = line.strip()
                    break
    return (True, msg, mp)


def unmount_volume(vol: Dict[str, Any], dry_run: bool = False) -> Tuple[bool, str]:
    from app.pk_devices_manager import unmount_usb_partition

    return unmount_usb_partition(vol, dry_run=dry_run)


def eject_volume(vol: Dict[str, Any], dry_run: bool = False) -> Tuple[bool, str]:
    from app.pk_devices_manager import eject_usb_disk

    return eject_usb_disk(vol, dry_run=dry_run)


# ══════════════════════════════════════════════════════════════════════
# 3. TYPES, ICÔNES & PROPRIÉTÉS COMPLÈTES
# ══════════════════════════════════════════════════════════════════════


def icon_name_for_path(name: str, is_dir: bool, is_symlink: bool = False) -> str:
    if is_dir:
        return "folder-symbolic"
    ext = Path(name).suffix.lower()
    if ext in IMAGE_EXTENSIONS:
        return "image-x-generic-symbolic"
    if ext in VIDEO_EXTENSIONS:
        return "video-x-generic-symbolic"
    if ext in AUDIO_EXTENSIONS:
        return "audio-x-generic-symbolic"
    if ext in ARCHIVE_EXTENSIONS:
        return "package-x-generic-symbolic"
    if ext in PDF_EXTENSIONS or ext in DOCUMENT_EXTENSIONS or ext in SPREADSHEET_EXTENSIONS:
        return "x-office-document-symbolic"
    if ext in CODE_EXTENSIONS:
        return "text-x-script-symbolic"
    if ext in (".desktop", ".appimage", ".bin", ".run"):
        return "application-x-executable-symbolic"
    if is_symlink:
        return "emblem-symbolic-link"
    return "text-x-generic-symbolic"


def describe_file_type(path: Path, is_dir: bool) -> Tuple[str, str]:
    if is_dir:
        return ("Dossier", "inode/directory")
    ext = path.suffix.lower()
    mime, _ = mimetypes.guess_type(str(path))
    if ext in IMAGE_EXTENSIONS:
        return (f"Image {ext[1:].upper()}", mime or "image/*")
    if ext in PDF_EXTENSIONS:
        return ("Document PDF", mime or "application/pdf")
    if ext == ".docx":
        return ("Document Word", mime or "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    if ext == ".odt":
        return ("Document ODT", mime or "application/vnd.oasis.opendocument.text")
    if ext == ".md":
        return ("Markdown", mime or "text/markdown")
    if ext in SPREADSHEET_EXTENSIONS:
        return (f"Tableur {ext[1:].upper()}", mime or "text/csv")
    if ext in ARCHIVE_EXTENSIONS:
        return (f"Archive {ext[1:].upper()}", mime or "application/octet-stream")
    if ext in VIDEO_EXTENSIONS:
        return (f"Vidéo {ext[1:].upper()}", mime or "video/*")
    if ext in AUDIO_EXTENSIONS:
        return (f"Audio {ext[1:].upper()}", mime or "audio/*")
    if ext == ".py":
        return ("Script Python", mime or "text/x-python")
    if ext in (".sh", ".bash", ".zsh", ".fish"):
        return ("Script Shell", mime or "application/x-sh")
    if ext in (".js", ".mjs", ".ts", ".tsx", ".jsx"):
        return (f"Code {ext[1:].upper()}", mime or "text/javascript")
    if ext in (".c", ".h", ".cpp", ".hpp", ".rs", ".go", ".lua"):
        return (f"Source {ext[1:].upper()}", mime or "text/plain")
    if ext == ".json":
        return ("JSON", mime or "application/json")
    if ext in (".yaml", ".yml", ".toml", ".ini", ".conf"):
        return (f"Config {ext[1:].upper()}", mime or "text/plain")
    if ext in (".txt", ".log"):
        return ("Texte", mime or "text/plain")
    if mime and (mime.startswith("text/") or mime in TEXT_EXTRA_MIMES):
        return (f"Texte ({ext[1:].upper()})" if ext else "Texte", mime)
    return (f"Fichier {ext[1:].upper()}" if ext else "Fichier binaire", mime or "application/octet-stream")


def _get_image_dimensions(path: Path) -> Optional[Tuple[int, int]]:
    if path.suffix.lower() not in IMAGE_EXTENSIONS:
        return None
    try:
        import gi

        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import GdkPixbuf

        fmt, w, h = GdkPixbuf.Pixbuf.get_file_info(str(path))
        if fmt is not None and w > 0 and h > 0:
            return (int(w), int(h))
    except Exception:
        pass
    return None


def inspect_path_properties(path: Path, storage_engine: Any = None) -> Dict[str, Any]:
    p = Path(os.path.expanduser(str(path)))
    is_symlink = p.is_symlink()
    symlink_target = ""
    if is_symlink:
        try:
            symlink_target = os.readlink(str(p))
        except OSError:
            symlink_target = ""

    stub_exists = False
    if storage_engine is not None:
        try:
            stub_exists = storage_engine._stub_path(p).exists()
        except Exception:
            stub_exists = False

    exists = p.exists() or stub_exists
    if not exists:
        return {
            "name": p.name or str(p),
            "path": str(p),
            "parent": str(p.parent),
            "exists": False,
            "is_dir": False,
            "is_symlink": is_symlink,
            "symlink_target": symlink_target,
            "type_label": "Introuvable",
            "mime": "—",
            "size_bytes": 0,
            "size_human": "—",
            "mtime": 0.0,
            "atime": 0.0,
            "ctime": 0.0,
            "mtime_full": "—",
            "atime_full": "—",
            "ctime_full": "—",
            "mode_int": 0,
            "perm_str": "—",
            "perm_octal": "—",
            "executable": False,
            "owner": "—",
            "group": "—",
            "cloud_mode": "cloud" if stub_exists else "local",
            "opener": "—",
            "image_dimensions": None,
        }

    is_dir = p.is_dir() if p.exists() else False
    target_for_stat = p if p.exists() else storage_engine._stub_path(p)
    st = target_for_stat.stat()
    size_bytes = 0 if is_dir else int(st.st_size)
    if stub_exists and not p.exists():
        try:
            meta = json.loads(storage_engine._stub_path(p).read_text(encoding="utf-8"))
            size_bytes = int(meta.get("size", 0))
        except Exception:
            pass

    type_label, mime = describe_file_type(p, is_dir)
    mode_int = int(stat.S_IMODE(st.st_mode))
    try:
        owner = pwd.getpwuid(st.st_uid).pw_name
    except KeyError:
        owner = str(st.st_uid)
    try:
        group = grp.getgrgid(st.st_gid).gr_name
    except KeyError:
        group = str(st.st_gid)

    cloud_mode = "local"
    opener = "—"
    if storage_engine is not None:
        try:
            if stub_exists and not p.exists():
                cloud_mode = "cloud"
            else:
                st_data = storage_engine._load_state()
                _, key = storage_engine._normalize_key(p)
                entry = (st_data.get("files") or {}).get(key) if isinstance(st_data, dict) else None
                if isinstance(entry, dict) and entry.get("mode"):
                    cloud_mode = str(entry["mode"])
        except Exception:
            pass
        if not is_dir:
            try:
                opener = str(storage_engine.get_opener_for_file(p))
            except Exception:
                pass

    return {
        "name": p.name or str(p),
        "path": str(p),
        "parent": str(p.parent),
        "exists": True,
        "is_dir": is_dir,
        "is_symlink": is_symlink,
        "symlink_target": symlink_target,
        "type_label": type_label,
        "mime": mime,
        "size_bytes": size_bytes,
        "size_human": format_bytes_human(size_bytes) if not is_dir else "Calcul…",
        "mtime": float(st.st_mtime),
        "atime": float(st.st_atime),
        "ctime": float(st.st_ctime),
        "mtime_full": format_timestamp_full(st.st_mtime),
        "atime_full": format_timestamp_full(st.st_atime),
        "ctime_full": format_timestamp_full(st.st_ctime),
        "mode_int": mode_int,
        "perm_str": stat.filemode(st.st_mode),
        "perm_octal": f"{mode_int:04o}",
        "executable": bool(mode_int & 0o111),
        "owner": owner,
        "group": group,
        "cloud_mode": cloud_mode,
        "opener": opener,
        "image_dimensions": _get_image_dimensions(p) if (not is_dir and p.exists()) else None,
    }


def compute_directory_stats(path: Path, max_entries: int = 50000) -> Dict[str, Any]:
    total_bytes = 0
    files_count = 0
    dirs_count = 0
    truncated = False
    visited = 0

    def _ignore_err(_err: OSError) -> None:
        return None

    try:
        for _root, dirnames, filenames in os.walk(str(path), onerror=_ignore_err, followlinks=False):
            dirs_count += len(dirnames)
            for fn in filenames:
                visited += 1
                files_count += 1
                try:
                    total_bytes += os.lstat(os.path.join(_root, fn)).st_size
                except OSError:
                    pass
                if visited >= max_entries:
                    truncated = True
                    break
            if truncated:
                break
    except OSError:
        pass
    return {
        "total_bytes": total_bytes,
        "size_human": format_bytes_human(total_bytes),
        "files_count": files_count,
        "dirs_count": dirs_count,
        "truncated": truncated,
    }


def compute_multi_stats(paths: List[Path], max_entries_per_dir: int = 10000) -> Dict[str, Any]:
    files_count = 0
    dirs_count = 0
    total_bytes = 0
    parents = set()
    for p in paths:
        parents.add(str(p.parent))
        try:
            if p.is_dir() and not p.is_symlink():
                dirs_count += 1
                ds = compute_directory_stats(p, max_entries=max_entries_per_dir)
                total_bytes += ds["total_bytes"]
            elif p.exists() or p.is_symlink():
                files_count += 1
                total_bytes += p.lstat().st_size
        except OSError:
            pass
    common_parent = next(iter(parents)) if len(parents) == 1 else f"{len(parents)} emplacements"
    return {
        "total_items": len(paths),
        "files_count": files_count,
        "dirs_count": dirs_count,
        "total_bytes": total_bytes,
        "size_human": format_bytes_human(total_bytes),
        "common_parent": common_parent,
    }


def compute_file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(262144)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def apply_path_permissions(path: Path, mode_int: int) -> Tuple[bool, str]:
    try:
        os.chmod(str(path), int(mode_int) & 0o7777)
        return (True, f"Permissions mises à jour ({int(mode_int) & 0o7777:04o})")
    except OSError as exc:
        return (False, f"Échec chmod : {exc}")


# ══════════════════════════════════════════════════════════════════════
# 4. APERÇUS RICHES & CACHE DE MINIATURES LRU
# ══════════════════════════════════════════════════════════════════════


class ThumbnailCache:
    """Cache LRU thread-safe pour les miniatures GdkPixbuf."""

    def __init__(self, max_items: int = 160) -> None:
        self._max_items = max(16, int(max_items))
        self._lock = threading.Lock()
        self._cache: "OrderedDict[Tuple[str, int, int, int], Any]" = OrderedDict()

    def get(self, path: str, mtime_ns: int, max_w: int, max_h: int) -> Any:
        key = (path, mtime_ns, max_w, max_h)
        with self._lock:
            val = self._cache.get(key)
            if val is not None:
                self._cache.move_to_end(key)
            return val

    def put(self, path: str, mtime_ns: int, max_w: int, max_h: int, pixbuf: Any) -> None:
        key = (path, mtime_ns, max_w, max_h)
        with self._lock:
            self._cache[key] = pixbuf
            self._cache.move_to_end(key)
            while len(self._cache) > self._max_items:
                self._cache.popitem(last=False)


def load_image_pixbuf(path: Path, max_w: int, max_h: int) -> Optional[Any]:
    try:
        import gi

        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import GdkPixbuf

        return GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), max(8, int(max_w)), max(8, int(max_h)), True)
    except Exception:
        return None


def build_file_preview_data(
    path: Path,
    max_text_bytes: int = 65536,
    max_lines: int = 80,
) -> Dict[str, Any]:
    p = Path(os.path.expanduser(str(path)))
    if not p.exists():
        return {"kind": "missing", "summary": "Élément introuvable (ou fichier cloud uniquement)."}

    if p.is_dir():
        try:
            entries = sorted(p.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))
            n_dirs = sum(1 for e in entries if e.is_dir())
            n_files = len(entries) - n_dirs
            lines = [f"{'▸ ' if e.is_dir() else '  '}{e.name}{'/' if e.is_dir() else ''}" for e in entries[:18]]
            if len(entries) > 18:
                lines.append(f"… (+{len(entries) - 18} éléments)")
            return {
                "kind": "directory",
                "dirs_count": n_dirs,
                "files_count": n_files,
                "text": "\n".join(lines) if lines else "(dossier vide)",
                "summary": f"{n_dirs} dossier(s), {n_files} fichier(s)",
            }
        except PermissionError:
            return {"kind": "directory", "dirs_count": 0, "files_count": 0, "text": "Permission refusée.", "summary": "Accès refusé"}

    ext = p.suffix.lower()
    if ext in IMAGE_EXTENSIONS:
        dims = _get_image_dimensions(p)
        dim_txt = f"{dims[0]} × {dims[1]} px" if dims else "Image"
        return {"kind": "image", "dimensions": dims, "summary": dim_txt, "path": str(p)}

    if ext in PDF_EXTENSIONS:
        from app.pk_viewer import extract_pdf_page_text, get_pdf_page_count, render_pdf_page_ppm

        pages = get_pdf_page_count(p)
        ppm = render_pdf_page_ppm(p, 1, dpi=72) if shutil.which("pdftoppm") else None
        txt = extract_pdf_page_text(p, 1) if shutil.which("pdftotext") else ""
        if len(txt) > 3000:
            txt = txt[:3000] + "\n…"
        header_info = ""
        try:
            head = p.read_bytes()[:16].decode("ascii", errors="ignore").strip()
            if head.startswith("%PDF-"):
                header_info = head
        except OSError:
            pass
        return {
            "kind": "pdf",
            "pages": pages,
            "ppm": ppm,
            "text": txt,
            "summary": f"PDF · {pages} page(s)" if pages > 0 else (header_info or "Document PDF"),
        }

    if ext in DOCUMENT_EXTENSIONS:
        from app.pk_viewer import read_docx_text, read_odt_text

        try:
            raw = read_docx_text(p) if ext == ".docx" else (read_odt_text(p) if ext == ".odt" else "")
        except Exception:
            raw = ""
        lines = raw.splitlines()[:max_lines]
        snippet = "\n".join(lines)[:4000]
        return {
            "kind": "text",
            "text": snippet or "(document vide ou aperçu non disponible)",
            "summary": f"Document {ext[1:].upper()}",
        }

    if ext in ARCHIVE_EXTENSIONS:
        from app.pk_archive import list_archive

        try:
            members = list_archive(p)
            lines = [f"  {m.get('name', '')}  ({format_bytes_human(int(m.get('size', 0)))})" for m in members[:40]]
            if len(members) > 40:
                lines.append(f"… (+{len(members) - 40} entrées)")
            return {
                "kind": "archive",
                "entries_count": len(members),
                "text": "\n".join(lines) if lines else "(archive vide)",
                "summary": f"Archive · {len(members)} entrée(s)",
            }
        except Exception as exc:
            return {"kind": "archive", "entries_count": 0, "text": f"Aperçu indisponible : {exc}", "summary": "Archive"}

    if ext in AUDIO_EXTENSIONS:
        return {"kind": "audio", "summary": f"Fichier audio {ext[1:].upper()}"}
    if ext in VIDEO_EXTENSIONS:
        return {"kind": "video", "summary": f"Fichier vidéo {ext[1:].upper()}"}

    # Détection texte / code générique
    try:
        with open(p, "rb") as fh:
            sample = fh.read(max_text_bytes)
    except OSError as exc:
        return {"kind": "binary", "summary": f"Lecture impossible : {exc}"}

    if b"\x00" in sample[:4096]:
        return {"kind": "binary", "summary": "Fichier binaire (pas d'aperçu texte)"}

    try:
        decoded = sample.decode("utf-8")
    except UnicodeDecodeError:
        decoded = sample.decode("latin-1", errors="replace")
    all_lines = decoded.splitlines()
    snippet = "\n".join(all_lines[:max_lines])
    truncated = len(all_lines) > max_lines or len(sample) >= max_text_bytes
    if truncated:
        snippet += "\n…"
    return {
        "kind": "text",
        "text": snippet or "(fichier vide)",
        "summary": f"{len(all_lines)}{'+' if len(sample) >= max_text_bytes else ''} ligne(s)",
    }


# ══════════════════════════════════════════════════════════════════════
# 5. OPÉRATIONS PAR LOT, ARCHIVES & DRAG-AND-DROP
# ══════════════════════════════════════════════════════════════════════


def unique_destination_path(dest_dir: Path, name: str) -> Path:
    dest = dest_dir / name
    if not dest.exists() and not dest.is_symlink():
        return dest
    p = Path(name)
    # Gérer les extensions composées comme .tar.gz
    if p.name.endswith((".tar.gz", ".tar.xz", ".tar.bz2", ".tar.zst")):
        base = p.name[: p.name.find(".tar.")]
        ext = p.name[p.name.find(".tar.") :]
    elif p.suffix and not p.name.startswith("."):
        base = p.stem
        ext = p.suffix
    else:
        base = p.name
        ext = ""
    cand = dest_dir / f"{base} (copie){ext}"
    if not cand.exists() and not cand.is_symlink():
        return cand
    idx = 2
    while True:
        cand = dest_dir / f"{base} (copie {idx}){ext}"
        if not cand.exists() and not cand.is_symlink():
            return cand
        idx += 1


def batch_paste_items(
    sources: List[Path],
    dest_dir: Path,
    is_cut: bool = False,
    storage_engine: Any = None,
) -> Dict[str, Any]:
    dst = Path(os.path.expanduser(str(dest_dir))).resolve()
    dst.mkdir(parents=True, exist_ok=True)
    ok_paths: List[Path] = []
    moved_pairs: List[Tuple[Path, Path]] = []
    errors: List[str] = []

    for raw_src in sources:
        src = Path(os.path.expanduser(str(raw_src)))
        if not src.exists() and not src.is_symlink():
            errors.append(f"Introuvable : {src.name}")
            continue
        try:
            src_resolved = src.resolve()
            if src.is_dir() and not src.is_symlink() and (dst == src_resolved or dst.is_relative_to(src_resolved)):
                errors.append(f"Impossible de {'déplacer' if is_cut else 'copier'} « {src.name} » dans lui-même.")
                continue
            if is_cut and src.parent.resolve() == dst:
                ok_paths.append(src)
                continue
            target = unique_destination_path(dst, src.name)
            if is_cut:
                shutil.move(str(src), str(target))
                moved_pairs.append((src, target))
            else:
                if src.is_dir() and not src.is_symlink():
                    shutil.copytree(str(src), str(target), symlinks=True)
                else:
                    shutil.copy2(str(src), str(target), follow_symlinks=False)
            ok_paths.append(target)
        except Exception as exc:
            errors.append(f"{src.name} : {exc}")

    return {"ok_paths": ok_paths, "moved_pairs": moved_pairs, "errors": errors}


def batch_trash_items(paths: List[Path], storage_engine: Any) -> Dict[str, Any]:
    trashed_pairs: List[Tuple[Path, Path]] = []
    errors: List[str] = []
    for raw_p in paths:
        p = Path(os.path.expanduser(str(raw_p)))
        try:
            dest = storage_engine.delete_item(p)
            trashed_pairs.append((p, Path(dest)))
        except Exception as exc:
            errors.append(f"{p.name} : {exc}")
    return {"trashed_pairs": trashed_pairs, "errors": errors}


def batch_permanent_delete(paths: List[Path]) -> Dict[str, Any]:
    deleted: List[Path] = []
    errors: List[str] = []
    for raw_p in paths:
        p = Path(os.path.expanduser(str(raw_p)))
        try:
            if p.is_symlink() or p.is_file():
                p.unlink()
            elif p.is_dir():
                shutil.rmtree(str(p))
            else:
                raise FileNotFoundError(f"Introuvable : {p}")
            deleted.append(p)
        except Exception as exc:
            errors.append(f"{p.name} : {exc}")
    return {"deleted": deleted, "errors": errors}


def empty_trash_dir(trash_dir: Path) -> Tuple[int, List[str]]:
    resolved = trash_dir.resolve()
    home = Path.home().resolve()
    if resolved in (Path("/"), home) or len(resolved.parts) < 3:
        return (0, [f"Refus de vider un dossier système dangereux : {resolved}"])
    if not resolved.is_dir():
        return (0, [])
    count = 0
    errors: List[str] = []
    for entry in list(resolved.iterdir()):
        try:
            if entry.is_symlink() or entry.is_file():
                entry.unlink()
            elif entry.is_dir():
                shutil.rmtree(str(entry))
            count += 1
        except Exception as exc:
            errors.append(f"{entry.name} : {exc}")
    return (count, errors)


def batch_duplicate_items(paths: List[Path]) -> Dict[str, Any]:
    created: List[Path] = []
    errors: List[str] = []
    for raw_p in paths:
        src = Path(os.path.expanduser(str(raw_p)))
        if not src.exists() and not src.is_symlink():
            errors.append(f"Introuvable : {src.name}")
            continue
        try:
            target = unique_destination_path(src.parent, src.name)
            if src.is_dir() and not src.is_symlink():
                shutil.copytree(str(src), str(target), symlinks=True)
            else:
                shutil.copy2(str(src), str(target), follow_symlinks=False)
            created.append(target)
        except Exception as exc:
            errors.append(f"{src.name} : {exc}")
    return {"created": created, "errors": errors}


def batch_compress_items(paths: List[Path], dest_dir: Path, archive_name: Optional[str] = None) -> Path:
    from app.pk_archive import create_archive

    clean_sources = [Path(os.path.expanduser(str(p))) for p in paths if Path(os.path.expanduser(str(p))).exists()]
    if not clean_sources:
        raise ValueError("Aucun fichier valide à compresser.")
    if archive_name:
        raw_name = archive_name.strip()
        if not raw_name.lower().endswith(".zip"):
            raw_name += ".zip"
    elif len(clean_sources) == 1:
        raw_name = f"{clean_sources[0].stem or clean_sources[0].name}.zip"
    else:
        raw_name = f"{dest_dir.name or 'archive'}.zip"
    target = unique_destination_path(dest_dir.resolve(), raw_name)
    return create_archive(clean_sources, target)


def extract_archive_to_folder(archive_path: Path, dest_dir: Optional[Path] = None) -> Tuple[Path, int]:
    from app.pk_archive import extract_archive

    arc = Path(os.path.expanduser(str(archive_path))).resolve()
    if dest_dir is None:
        stem = arc.name
        for suf in (".tar.gz", ".tar.xz", ".tar.bz2", ".tar.zst", ".tgz", ".zip", ".tar"):
            if stem.lower().endswith(suf):
                stem = stem[: -len(suf)]
                break
        target_dir = unique_destination_path(arc.parent, stem or "extraction")
    else:
        target_dir = Path(os.path.expanduser(str(dest_dir))).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    count = extract_archive(arc, target_dir)
    return (target_dir, count)


def parse_uri_list_drop(raw_text: str) -> List[Path]:
    paths: List[Path] = []
    for line in (raw_text or "").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.lower().startswith("file://"):
            parsed = urllib.parse.urlparse(s)
            local = urllib.parse.unquote(parsed.path or "")
            if local:
                paths.append(Path(local))
        elif s.startswith("/"):
            paths.append(Path(s))
    return paths


def encode_uri_list_drag(paths: List[Path]) -> bytes:
    lines = []
    for p in paths:
        try:
            abs_p = str(p.resolve())
        except OSError:
            abs_p = str(p)
        lines.append("file://" + urllib.parse.quote(abs_p))
    return ("\r\n".join(lines) + "\r\n").encode("utf-8")
