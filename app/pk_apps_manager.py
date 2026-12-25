#!/usr/bin/env python3
"""
Project_K — Gestionnaire exhaustif des applications installées (`app/pk_apps_manager.py`).
Inventorie pacman, AUR (yay/paru), Flatpak, Snap, AppImage, installations manuelles
(/opt, ~/.local/share, ~/.local/bin), raccourcis Steam, suite Project_K et entrées .desktop orphelines.
Permet la désinstallation sécurisée en mode :
  - `keep_data` : retire l'application en conservant réglages & données utilisateur
  - `purge`     : retire l'application ainsi que ses dossiers de cache et de configuration vérifiés
"""

from __future__ import annotations

import argparse
from collections import Counter
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
from typing import Any, Dict, List, Optional, Set, Tuple

CORE_PROTECTED_PACKAGES: Set[str] = {
    "base",
    "base-devel",
    "linux",
    "linux-firmware",
    "linux-headers",
    "amd-ucode",
    "intel-ucode",
    "systemd",
    "systemd-libs",
    "glibc",
    "gcc",
    "pacman",
    "yay-bin",
    "sudo",
    "bash",
    "zsh",
    "coreutils",
    "util-linux",
    "filesystem",
    "networkmanager",
    "hyprland",
    "hyprlock",
    "hypridle",
    "xdg-desktop-portal-hyprland",
    "xdg-desktop-portal-gtk",
    "kitty",
    "wofi",
    "greetd",
    "gtk3",
    "gtk-layer-shell",
    "python",
    "python-gobject",
    "python-cairo",
    "pipewire",
    "wireplumber",
    "pipewire-pulse",
    "mesa",
    "vulkan-radeon",
    "vulkan-icd-loader",
    "efibootmgr",
    "dosfstools",
    "git",
    "zstd",
    "rsync",
    "polkit",
}

FORBIDDEN_GENERIC_TOKENS: Set[str] = {
    "app",
    "bin",
    "lib",
    "usr",
    "var",
    "opt",
    "home",
    "data",
    "config",
    "cache",
    "local",
    "share",
    "system",
    "linux",
    "arch",
    "core",
    "base",
    "gtk",
    "qt",
    "xdg",
    "org",
    "com",
    "net",
    "project",
    "project_k",
    "projekt_k",
    "gemini",
    "ssh",
    "gnupg",
    "mozilla",
    "google",
    "desktop",
}

KNOWN_APP_USER_PATHS: Dict[str, Dict[str, List[str]]] = {
    "discord": {
        "cache": [
            ".cache/discord",
            ".config/discord/Cache",
            ".config/discord/Code Cache",
            ".config/discord/GPUCache",
            ".config/discord/GPUPersistentCache",
            ".config/discord/DawnGraphiteCache",
            ".config/discord/DawnWebGPUCache",
        ],
        "config_data": [".config/discord", ".config/Vencord"],
    },
    "zen-browser": {
        "cache": [".cache/zen", ".var/app/app.zen_browser.zen/cache"],
        "config_data": [".zen", ".config/zen", ".var/app/app.zen_browser.zen"],
    },
    "firefox": {
        "cache": [".cache/mozilla/firefox"],
        "config_data": [".mozilla/firefox", "snap/firefox/common/.mozilla/firefox"],
    },
    "keepassxc": {
        "cache": [".cache/keepassxc"],
        "config_data": [".config/keepassxc"],
    },
    "antigravity-desktop": {
        "cache": [".cache/Antigravity"],
        "config_data": [".config/Antigravity"],
    },
    "limusic-bin": {
        "cache": [".cache/com.limusic.desktop", ".cache/limusic"],
        "config_data": [".local/share/com.limusic.desktop", ".config/com.limusic.desktop"],
    },
    "godot": {
        "cache": [".cache/godot"],
        "config_data": [".config/godot", ".local/share/godot"],
    },
    "ankama-launcher": {
        "cache": [".cache/zaap", ".cache/Ankama"],
        "config_data": [".config/zaap", ".config/Ankama Launcher", ".config/Ankama"],
    },
    "freellmapi": {
        "cache": [".cache/FreeLLMAPI"],
        "config_data": [".config/FreeLLMAPI"],
    },
    "neovim": {
        "cache": [".cache/nvim"],
        "config_data": [".config/nvim", ".local/share/nvim", ".local/state/nvim"],
    },
    "mpv": {
        "cache": [".cache/mpv"],
        "config_data": [".config/mpv"],
    },
    "obs-studio": {
        "cache": [".cache/obs-studio", ".var/app/com.obsproject.Studio/cache"],
        "config_data": [".config/obs-studio", ".var/app/com.obsproject.Studio"],
    },
    "steam": {
        "cache": [".cache/steam", ".local/share/Steam/appcache"],
        "config_data": [".local/share/Steam", ".steam"],
    },
    "code": {
        "cache": [".config/Code/Cache", ".config/Code/CachedData", ".config/Code/Code Cache"],
        "config_data": [".config/Code", ".vscode"],
    },
    "chromium": {
        "cache": [".cache/chromium"],
        "config_data": [".config/chromium"],
    },
    "brave-bin": {
        "cache": [".cache/BraveSoftware"],
        "config_data": [".config/BraveSoftware"],
    },
    "obsidian": {
        "cache": [".config/obsidian/Cache", ".config/obsidian/Code Cache"],
        "config_data": [".config/obsidian"],
    },
    "vlc": {
        "cache": [".cache/vlc"],
        "config_data": [".config/vlc", ".local/share/vlc"],
    },
    "gimp": {
        "cache": [".cache/gimp"],
        "config_data": [".config/GIMP"],
    },
    "blender": {
        "cache": [".cache/blender"],
        "config_data": [".config/blender"],
    },
    "spotify": {
        "cache": [".cache/spotify"],
        "config_data": [".config/spotify"],
    },
    "kitty": {
        "cache": [".cache/kitty"],
        "config_data": [".config/kitty"],
    },
}

SOURCE_LABELS: Dict[str, str] = {
    "pacman": "PACMAN",
    "aur": "AUR",
    "flatpak": "FLATPAK",
    "snap": "SNAP",
    "appimage": "APPIMAGE",
    "manual": "MANUEL",
    "steam": "STEAM",
    "project_k": "PROJECT_K",
    "orphan": "ORPHELIN",
}

_PROTECTED_SNAPS: Set[str] = {"bare", "core", "core18", "core20", "core22", "core24", "snapd", "gnome-42-2204", "gtk-common-themes"}
_SAFE_PKG_RE = re.compile(r"^[a-zA-Z0-9@._+-]+$")
_SIZE_TOKEN_RE = re.compile(r"([0-9]+(?:[.,][0-9]+)?)\s*(B|o|KiB|KB|Ko|MiB|MB|Mo|GiB|GB|Go|TiB|TB|To)\b", re.IGNORECASE)
_PATH_REF_RE = re.compile(r'(?:"([^"]+)"|\'([^\']+)\'|((?:\$HOME|~|/opt|/usr/local|/home/[^ \t\n"\']+)/[^\s"\'`;|&]+))')


def format_size_bytes(n: int) -> str:
    """Formate une taille en octets de façon compacte en français."""
    val = max(0, int(n))
    if val < 1024:
        return f"{val} o"
    if val < 1024 * 1024:
        s = f"{val / 1024.0:.1f}".replace(".", ",")
        return f"{s} Ko"
    if val < 1024 * 1024 * 1024:
        s = f"{val / (1024.0 * 1024.0):.1f}".replace(".", ",")
        return f"{s} Mo"
    s = f"{val / (1024.0 * 1024.0 * 1024.0):.2f}".replace(".", ",")
    return f"{s} Go"


def _parse_pacman_size(raw: str) -> int:
    m = _SIZE_TOKEN_RE.search(raw or "")
    if not m:
        return 0
    num = float(m.group(1).replace(",", "."))
    unit = m.group(2).lower()
    mult = {
        "b": 1,
        "o": 1,
        "kib": 1024,
        "kb": 1000,
        "ko": 1024,
        "mib": 1024**2,
        "mb": 1000**2,
        "mo": 1024**2,
        "gib": 1024**3,
        "gb": 1000**3,
        "go": 1024**3,
        "tib": 1024**4,
        "tb": 1000**4,
        "to": 1024**4,
    }.get(unit, 1)
    return int(round(num * mult))


def parse_pacman_qi_output(raw: str) -> List[Dict[str, Any]]:
    """Parse la sortie de `LC_ALL=C pacman -Qi` / `-Qei` en dictionnaires structurés."""
    pkgs: List[Dict[str, Any]] = []
    current: Dict[str, str] = {}
    last_key = ""

    def _flush() -> None:
        nonlocal current
        if not current.get("Name"):
            current = {}
            return
        req_raw = current.get("Required By", "None").strip()
        required_by = [] if req_raw in ("", "None", "--") else [t for t in req_raw.split() if t]
        reason = current.get("Install Reason", "").strip()
        explicit = "explicit" in reason.lower()
        pkgs.append(
            {
                "name": current["Name"].strip(),
                "version": current.get("Version", "").strip(),
                "description": current.get("Description", "").strip(),
                "size_bytes": _parse_pacman_size(current.get("Installed Size", "0 B")),
                "install_reason": reason or ("Explicitly installed" if explicit else "Installed as a dependency"),
                "explicit": explicit,
                "required_by": required_by,
            }
        )
        current = {}

    for line in (raw or "").splitlines():
        if not line.strip():
            _flush()
            last_key = ""
            continue
        if ":" in line and not line.startswith(" "):
            k, v = line.split(":", 1)
            key = k.strip()
            current[key] = v.strip()
            last_key = key
        elif last_key:
            current[last_key] = (current.get(last_key, "") + " " + line.strip()).strip()
    _flush()
    return pkgs


def _parse_desktop_file(path: Path) -> Optional[Dict[str, Any]]:
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    in_main = False
    data: Dict[str, str] = {}
    for raw_ln in text.splitlines():
        ln = raw_ln.strip()
        if not ln or ln.startswith("#"):
            continue
        if ln.startswith("[") and ln.endswith("]"):
            if in_main:
                break
            in_main = (ln == "[Desktop Entry]")
            continue
        if not in_main or "=" not in ln:
            continue
        k, v = ln.split("=", 1)
        key = k.strip()
        if key not in data:
            data[key] = v.strip()
    if data.get("Type", "Application") != "Application":
        return None
    if data.get("Hidden", "").lower() == "true":
        return None
    exec_line = data.get("Exec", "").strip()
    if not exec_line:
        return None
    name = data.get("Name[fr]") or data.get("Name") or path.stem
    return {
        "path": path,
        "name": name.strip(),
        "comment": (data.get("Comment[fr]") or data.get("Comment") or "").strip(),
        "exec": exec_line,
        "try_exec": data.get("TryExec", "").strip(),
        "icon": data.get("Icon", "").strip(),
        "wm_class": data.get("StartupWMClass", "").strip(),
        "no_display": data.get("NoDisplay", "").lower() == "true",
        "categories": data.get("Categories", "").strip(),
    }


def _expand_home_vars(token: str, home: Path) -> str:
    s = token.strip()
    s = s.replace("${HOME}", str(home)).replace("$HOME", str(home))
    if s == "~":
        return str(home)
    if s.startswith("~/"):
        return str(home / s[2:])
    return s


def _inspect_wrapper_target(wrapper_path: Path, home: Path) -> Optional[Path]:
    try:
        if not wrapper_path.is_file() or wrapper_path.stat().st_size > 4096:
            return None
        with wrapper_path.open("rb") as f:
            head = f.read(4096)
        if b"\x00" in head:
            return None
        txt = head.decode("utf-8", errors="ignore")
    except OSError:
        return None
    if not txt.startswith("#!"):
        return None
    for m in _PATH_REF_RE.finditer(txt):
        raw = m.group(1) or m.group(2) or m.group(3) or ""
        if not raw or raw in ("/bin/sh", "/bin/bash", "/usr/bin/env"):
            continue
        if not (raw.startswith("$HOME/") or raw.startswith("${HOME}/") or raw.startswith("~/") or raw.startswith("/opt/") or raw.startswith(str(home) + "/")):
            continue
        expanded = _expand_home_vars(raw, home)
        cand = Path(expanded)
        if cand.suffix.lower() == ".appimage" or "/.local/share/" in expanded or expanded.startswith("/opt/"):
            return cand
    return None


def _resolve_exec_target(exec_line: str, home: Optional[Path] = None) -> Tuple[str, Optional[Path]]:
    """Extrait la commande exécutée et son chemin cible (suit les petits wrappers shell locaux)."""
    h = (home or Path.home()).resolve()
    try:
        tokens = shlex.split(exec_line)
    except ValueError:
        tokens = exec_line.split()
    if not tokens:
        return ("", None)
    idx = 0
    while idx < len(tokens) and (tokens[idx] == "env" or ("=" in tokens[idx] and not tokens[idx].startswith("/"))):
        idx += 1
    if idx >= len(tokens):
        return ("", None)
    cmd = _expand_home_vars(tokens[idx], h)
    # Gère `steam steam://rungameid/...`
    if cmd == "steam" and any("steam://rungameid/" in t for t in tokens[idx + 1 :]):
        return ("steam", None)
    if cmd.startswith("/"):
        p = Path(cmd)
        target = p.resolve() if p.exists() else p
    else:
        found = shutil.which(cmd)
        if found:
            p = Path(found)
            target = p.resolve() if p.exists() else p
        else:
            return (cmd, None)

    local_bin = (h / ".local" / "bin").resolve()
    usr_local_bin = Path("/usr/local/bin")
    if target.exists() and (
        target == local_bin
        or target.is_relative_to(local_bin)
        or target.is_relative_to(usr_local_bin)
    ):
        inner = _inspect_wrapper_target(target, h)
        if inner is not None:
            return (cmd, inner)
    return (cmd, target)


def _fast_path_size(path: Path, max_files: int = 1500) -> int:
    try:
        if path.is_symlink():
            return 0
        if path.is_file():
            return int(path.stat().st_size)
        if not path.is_dir():
            return 0
    except OSError:
        return 0
    total = 0
    seen = 0
    stack: List[Path] = [path]
    while stack and seen < max_files:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for ent in it:
                    if seen >= max_files:
                        break
                    try:
                        if ent.is_symlink():
                            continue
                        if ent.is_file(follow_symlinks=False):
                            total += int(ent.stat(follow_symlinks=False).st_size)
                            seen += 1
                        elif ent.is_dir(follow_symlinks=False):
                            stack.append(Path(ent.path))
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def _is_safe_user_purge_path(path: Path, home: Path) -> bool:
    """Vérifie strictement qu'un chemin utilisateur est sûr à purger."""
    try:
        h = home.resolve()
        p = path.resolve()
    except OSError:
        return False
    if p == h or not p.is_relative_to(h):
        return False
    rel = p.relative_to(h)
    parts = rel.parts
    if not parts:
        return False
    first = parts[0]
    first_low = first.lower()
    if first_low in (".ssh", ".gnupg", ".gemini", "projekt_k", "project_k", "home", "documents", "images", "bureau", "téléchargements", "vidéos", "musique"):
        return False
    if first_low in (".config", ".cache", ".local", ".var"):
        if first_low == ".local":
            if len(parts) < 3 or parts[1].lower() not in ("share", "state"):
                return False
            sub = parts[2].lower()
            if sub in FORBIDDEN_GENERIC_TOKENS or sub in ("applications", "icons", "fonts", "project_k", "backgrounds"):
                return False
            return True
        if first_low == ".var":
            return len(parts) >= 3 and parts[1].lower() == "app" and parts[2].lower() not in FORBIDDEN_GENERIC_TOKENS
        # .config / .cache : profondeur >= 2 (ex. ~/.config/discord)
        if len(parts) < 2:
            return False
        if parts[1].lower() in FORBIDDEN_GENERIC_TOKENS:
            return False
        return True
    # Autres dossiers dédiés explicitement connus (ex. .zen, .vscode, .steam, .mozilla/firefox)
    if len(parts) == 1 and first_low in (".zen", ".vscode", ".steam"):
        return True
    if first_low == ".mozilla" and len(parts) >= 2 and parts[1].lower() == "firefox":
        return True
    if first_low == "snap" and len(parts) >= 2 and parts[1].lower() not in _PROTECTED_SNAPS:
        return True
    return False


def _is_safe_install_removal_path(path: Path, home: Path) -> bool:
    """Vérifie strictement qu'un chemin d'installation manuelle/AppImage peut être supprimé."""
    try:
        h = home.resolve()
        p = path.resolve()
    except OSError:
        return False
    if p == h or p == Path("/"):
        return False
    # Chemins dans $HOME
    if p.is_relative_to(h):
        parts = p.relative_to(h).parts
        if not parts:
            return False
        if parts[0] == "Applications" and len(parts) == 2 and p.name.lower().endswith(".appimage"):
            return True
        if parts[0] == ".local" and len(parts) == 3 and parts[1] == "bin":
            return parts[2] not in ("pkctl", "pk-shelld", "pkctl-fast")
        if parts[0] == ".local" and len(parts) >= 3 and parts[1] == "share":
            if parts[2] == "applications" and len(parts) == 4 and p.name.endswith(".desktop"):
                return not p.name.startswith("project-k")
            if parts[2] not in ("applications", "icons", "fonts", "backgrounds", "project_k", "Trash", "flatpak"):
                return True
        return False
    # Chemins système /opt/<subdir> ou /usr/share/applications/<file>.desktop
    opt_root = Path("/opt")
    if p.is_relative_to(opt_root) and len(p.relative_to(opt_root).parts) == 1:
        return True
    sys_apps = Path("/usr/share/applications")
    if p.is_relative_to(sys_apps) and len(p.relative_to(sys_apps).parts) == 1 and p.name.endswith(".desktop"):
        return True
    return False


def _run_cmd(cmd: List[str], timeout: float = 10.0) -> Tuple[int, str, str]:
    env = dict(os.environ)
    env["LC_ALL"] = "C"
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
        return (proc.returncode, proc.stdout or "", proc.stderr or "")
    except Exception as exc:
        return (1, "", str(exc))


def _derive_install_root(target: Path, home: Path) -> Path:
    """Remonte au dossier racine logique d'une installation manuelle (/opt/<app> ou ~/.local/share/<app>)."""
    t = target
    for base in (Path("/opt"), home / ".local" / "share"):
        try:
            if t.is_relative_to(base):
                parts = t.relative_to(base).parts
                if parts:
                    return base / parts[0]
        except Exception:
            pass
    return t


def _dry_run_sample_apps() -> List[Dict[str, Any]]:
    return [
        {
            "id": "pacman:discord",
            "name": "Discord",
            "pkg_name": "discord",
            "version": "1:1.0.177-1",
            "description": "All-in-one voice and text chat for gamers",
            "source": "pacman",
            "install_detail": "Dépôt Arch (pacman) · explicitement installé",
            "size_bytes": 292_000_000,
            "size_human": format_size_bytes(292_000_000),
            "is_gui": True,
            "protected": False,
            "explicit": True,
            "required_by": [],
            "desktop_files": ["/usr/share/applications/discord.desktop"],
            "install_paths": [],
        },
        {
            "id": "aur:limusic-bin",
            "name": "LiMusic",
            "pkg_name": "limusic-bin",
            "version": "1.6.0-1",
            "description": "Client streaming audio moderne",
            "source": "aur",
            "install_detail": "Paquet AUR (yay) · explicitement installé",
            "size_bytes": 84_000_000,
            "size_human": format_size_bytes(84_000_000),
            "is_gui": True,
            "protected": False,
            "explicit": True,
            "required_by": [],
            "desktop_files": ["/usr/share/applications/limusic.desktop"],
            "install_paths": [],
        },
        {
            "id": "flatpak:com.obsproject.Studio",
            "name": "OBS Studio",
            "pkg_name": "com.obsproject.Studio",
            "version": "31.0.0",
            "description": "Enregistrement et streaming vidéo",
            "source": "flatpak",
            "install_detail": "Flatpak (flathub)",
            "size_bytes": 410_000_000,
            "size_human": format_size_bytes(410_000_000),
            "is_gui": True,
            "protected": False,
            "explicit": True,
            "required_by": [],
            "desktop_files": [],
            "install_paths": [],
        },
        {
            "id": "appimage:FreeLLMAPI.AppImage",
            "name": "FreeLLMAPI",
            "pkg_name": "freellmapi",
            "version": "AppImage",
            "description": "Routeur LLM local multi-fournisseurs",
            "source": "appimage",
            "install_detail": "AppImage · ~/Applications/FreeLLMAPI.AppImage",
            "size_bytes": 133_346_259,
            "size_human": format_size_bytes(133_346_259),
            "is_gui": True,
            "protected": False,
            "explicit": True,
            "required_by": [],
            "desktop_files": [],
            "install_paths": [str(Path.home() / "Applications" / "FreeLLMAPI.AppImage")],
        },
        {
            "id": "manual:/opt/zen-browser",
            "name": "Zen Browser",
            "pkg_name": "zen-browser",
            "version": "manuel",
            "description": "Navigateur rapide minimaliste basé sur Firefox",
            "source": "manual",
            "install_detail": "Installation manuelle · /opt/zen-browser",
            "size_bytes": 240_000_000,
            "size_human": format_size_bytes(240_000_000),
            "is_gui": True,
            "protected": False,
            "explicit": True,
            "required_by": [],
            "desktop_files": ["/usr/share/applications/zen-browser.desktop"],
            "install_paths": ["/opt/zen-browser"],
        },
        {
            "id": "project_k:project-k-vault.desktop",
            "name": "Project_K Vault",
            "pkg_name": "project-k-vault",
            "version": "intégré",
            "description": "Coffre-fort intégré à la suite Project_K",
            "source": "project_k",
            "install_detail": "Application intégrée Suite Project_K",
            "size_bytes": 0,
            "size_human": "intégré",
            "is_gui": True,
            "protected": True,
            "explicit": True,
            "required_by": [],
            "desktop_files": [],
            "install_paths": [],
        },
        {
            "id": "pacman:hyprland",
            "name": "hyprland",
            "pkg_name": "hyprland",
            "version": "0.57.2-5",
            "description": "Dynamic tiling Wayland compositor",
            "source": "pacman",
            "install_detail": "Dépôt Arch (pacman) · explicitement installé",
            "size_bytes": 68_000_000,
            "size_human": format_size_bytes(68_000_000),
            "is_gui": False,
            "protected": True,
            "explicit": True,
            "required_by": [],
            "desktop_files": [],
            "install_paths": [],
        },
        {
            "id": "orphan:old-app.desktop",
            "name": "Old App",
            "pkg_name": "old-app",
            "version": "orphelin",
            "description": "Raccourci vers un binaire absent",
            "source": "orphan",
            "install_detail": "Raccourci .desktop orphelin (old-app.desktop)",
            "size_bytes": 0,
            "size_human": "0 o",
            "is_gui": True,
            "protected": False,
            "explicit": True,
            "required_by": [],
            "desktop_files": [],
            "install_paths": [],
        },
    ]


def list_installed_apps(
    include_deps: bool = False,
    home_dir: Optional[Path] = None,
    app_dirs: Optional[List[Path]] = None,
    opt_dir: Optional[Path] = None,
    dry_run: Optional[bool] = None,
) -> List[Dict[str, Any]]:
    """Inventorie exhaustivement les applications installées et leur méthode d'installation."""
    is_dry = (os.environ.get("PROJECT_K_DRY_RUN") == "1") if dry_run is None else bool(dry_run)
    if is_dry:
        return _dry_run_sample_apps()

    home = (home_dir or Path.home()).resolve()
    scan_app_dirs = app_dirs if app_dirs is not None else [Path("/usr/share/applications"), home / ".local" / "share" / "applications"]
    _ = opt_dir  # réservé pour extensions/tests futurs

    results: List[Dict[str, Any]] = []
    seen_targets: Set[str] = set()
    owned_desktops: Dict[str, str] = {}
    desktop_by_pkg: Dict[str, List[Dict[str, Any]]] = {}

    # 1. Lecture des .desktop système & utilisateur
    all_desktop_entries: List[Dict[str, Any]] = []
    for adir in scan_app_dirs:
        if not adir.is_dir():
            continue
        try:
            for fp in sorted(adir.glob("*.desktop")):
                parsed = _parse_desktop_file(fp)
                if parsed is not None:
                    all_desktop_entries.append(parsed)
        except OSError:
            continue

    sys_desktop_paths = [str(d["path"]) for d in all_desktop_entries if str(d["path"]).startswith("/usr/share/applications/")]

    # 2. Pacman & AUR (en une seule passe ultra-rapide)
    if shutil.which("pacman"):
        if sys_desktop_paths:
            _rc, qo_out, _err = _run_cmd(["pacman", "-Qo"] + sys_desktop_paths, timeout=8.0)
            for ln in qo_out.splitlines():
                m = re.match(r"^(.+?)\s+is owned by\s+(\S+)\s+\S+", ln.strip())
                if m:
                    dp, pkg = m.group(1).strip(), m.group(2).strip()
                    owned_desktops[dp] = pkg

        for d in all_desktop_entries:
            owner = owned_desktops.get(str(d["path"]))
            if owner:
                desktop_by_pkg.setdefault(owner, []).append(d)

        _rc_m, qm_out, _ = _run_cmd(["pacman", "-Qm"], timeout=5.0)
        foreign_pkgs = {ln.split()[0].strip() for ln in qm_out.splitlines() if ln.strip()}

        qi_flag = "-Qi" if include_deps else "-Qei"
        rc_i, qi_out, _ = _run_cmd(["pacman", qi_flag], timeout=10.0)
        if rc_i == 0 and qi_out:
            for pkg in parse_pacman_qi_output(qi_out):
                pname = pkg["name"]
                is_aur = pname in foreign_pkgs
                src = "aur" if is_aur else "pacman"
                d_list = desktop_by_pkg.get(pname, [])
                visible_d = [x for x in d_list if not x["no_display"]] or d_list
                disp_name = visible_d[0]["name"] if visible_d else pname
                reason_fr = "explicitement installé" if pkg["explicit"] else "dépendance"
                detail = (
                    f"Paquet AUR (yay) · {reason_fr}"
                    if is_aur
                    else f"Dépôt Arch (pacman) · {reason_fr}"
                )
                sz = int(pkg["size_bytes"])
                results.append(
                    {
                        "id": f"{src}:{pname}",
                        "name": disp_name,
                        "pkg_name": pname,
                        "version": pkg["version"],
                        "description": pkg["description"],
                        "source": src,
                        "install_detail": detail,
                        "size_bytes": sz,
                        "size_human": format_size_bytes(sz),
                        "is_gui": bool(d_list),
                        "protected": pname in CORE_PROTECTED_PACKAGES,
                        "explicit": pkg["explicit"],
                        "required_by": pkg["required_by"],
                        "desktop_files": [str(x["path"]) for x in d_list],
                        "install_paths": [],
                    }
                )

    # 3. Flatpak
    if shutil.which("flatpak"):
        rc_f, fp_out, _ = _run_cmd(["flatpak", "list", "--app", "--columns=application,name,version,size,origin"], timeout=8.0)
        if rc_f == 0:
            for ln in fp_out.splitlines():
                parts = ln.split("\t")
                if len(parts) < 2:
                    continue
                app_id = parts[0].strip()
                fname = parts[1].strip() or app_id
                fver = parts[2].strip() if len(parts) > 2 else ""
                fsz = _parse_pacman_size(parts[3]) if len(parts) > 3 else 0
                forigin = parts[4].strip() if len(parts) > 4 else "flatpak"
                results.append(
                    {
                        "id": f"flatpak:{app_id}",
                        "name": fname,
                        "pkg_name": app_id,
                        "version": fver or "flatpak",
                        "description": f"Application Flatpak ({app_id})",
                        "source": "flatpak",
                        "install_detail": f"Flatpak ({forigin or 'remote'})",
                        "size_bytes": fsz,
                        "size_human": format_size_bytes(fsz) if fsz > 0 else "—",
                        "is_gui": True,
                        "protected": False,
                        "explicit": True,
                        "required_by": [],
                        "desktop_files": [],
                        "install_paths": [],
                    }
                )

    # 4. Snap
    if shutil.which("snap"):
        rc_s, sn_out, _ = _run_cmd(["snap", "list"], timeout=8.0)
        if rc_s == 0:
            for ln in sn_out.splitlines()[1:]:
                cols = ln.split()
                if len(cols) < 2:
                    continue
                sname, sver = cols[0].strip(), cols[1].strip()
                results.append(
                    {
                        "id": f"snap:{sname}",
                        "name": sname,
                        "pkg_name": sname,
                        "version": sver,
                        "description": f"Paquet Snap ({sname})",
                        "source": "snap",
                        "install_detail": "Snap (snapd)",
                        "size_bytes": 0,
                        "size_human": "—",
                        "is_gui": sname not in _PROTECTED_SNAPS,
                        "protected": sname in _PROTECTED_SNAPS,
                        "explicit": True,
                        "required_by": [],
                        "desktop_files": [],
                        "install_paths": [],
                    }
                )

    # 5. Entrées .desktop non possédées par pacman (Project_K, Steam, AppImage, manuelles, orphelines)
    usr_bin_checks: List[Tuple[Dict[str, Any], str, Path]] = []
    appimage_by_target: Dict[str, Dict[str, Any]] = {}
    for d in all_desktop_entries:
        dp = Path(d["path"])
        if str(dp) in owned_desktops:
            continue
        if dp.name.startswith("userapp-"):
            continue
        # Ignorer les mime-handlers cachés sans valeur utilisateur
        if d["no_display"] and not dp.name.startswith("project-k"):
            continue

        cmd, target = _resolve_exec_target(d["exec"], home=home)
        if dp.name.startswith("project-k"):
            results.append(
                {
                    "id": f"project_k:{dp.name}",
                    "name": d["name"],
                    "pkg_name": dp.stem,
                    "version": "intégré",
                    "description": d["comment"] or "Composant de la suite Project_K",
                    "source": "project_k",
                    "install_detail": "Application intégrée Suite Project_K",
                    "size_bytes": 0,
                    "size_human": "intégré",
                    "is_gui": True,
                    "protected": True,
                    "explicit": True,
                    "required_by": [],
                    "desktop_files": [str(dp)],
                    "install_paths": [],
                }
            )
            continue

        if cmd == "steam":
            results.append(
                {
                    "id": f"steam:{dp.name}",
                    "name": d["name"],
                    "pkg_name": dp.stem,
                    "version": "Steam",
                    "description": d["comment"] or "Jeu lancé via Steam",
                    "source": "steam",
                    "install_detail": f"Jeu Steam (raccourci {dp.name})",
                    "size_bytes": 0,
                    "size_human": "—",
                    "is_gui": True,
                    "protected": False,
                    "explicit": True,
                    "required_by": [],
                    "desktop_files": [str(dp)],
                    "install_paths": [],
                }
            )
            continue

        if target is not None and target.exists() and str(target).startswith("/usr/bin/"):
            usr_bin_checks.append((d, cmd, target))
            continue

        wrapper_path: Optional[Path] = None
        if cmd:
            raw_cmd_p = Path(_expand_home_vars(cmd, home))
            if raw_cmd_p.exists() and target is not None and raw_cmd_p.resolve() != target.resolve():
                wrapper_path = raw_cmd_p

        if target is not None and target.exists():
            t_str = str(target)
            seen_targets.add(t_str)
            install_paths: List[str] = []
            if target.suffix.lower() == ".appimage":
                if t_str in appimage_by_target:
                    existing = appimage_by_target[t_str]
                    if str(dp) not in existing["desktop_files"]:
                        existing["desktop_files"].append(str(dp))
                    if wrapper_path is not None and str(wrapper_path) not in existing["install_paths"]:
                        existing["install_paths"].append(str(wrapper_path))
                    continue
                sz = _fast_path_size(target)
                install_paths.append(str(target))
                if wrapper_path is not None:
                    install_paths.append(str(wrapper_path))
                pretty_t = str(target).replace(str(home), "~")
                entry_ai = {
                    "id": f"appimage:{target.name}",
                    "name": d["name"],
                    "pkg_name": dp.stem,
                    "version": "AppImage",
                    "description": d["comment"] or target.name,
                    "source": "appimage",
                    "install_detail": f"AppImage · {pretty_t}",
                    "size_bytes": sz,
                    "size_human": format_size_bytes(sz),
                    "is_gui": True,
                    "protected": False,
                    "explicit": True,
                    "required_by": [],
                    "desktop_files": [str(dp)],
                    "install_paths": install_paths,
                }
                appimage_by_target[t_str] = entry_ai
                results.append(entry_ai)
            else:
                root_dir = _derive_install_root(target, home)
                seen_targets.add(str(root_dir))
                sz = _fast_path_size(root_dir)
                install_paths.append(str(root_dir))
                if wrapper_path is not None and str(wrapper_path) not in install_paths:
                    install_paths.append(str(wrapper_path))
                pretty_root = str(root_dir).replace(str(home), "~")
                results.append(
                    {
                        "id": f"manual:{root_dir}",
                        "name": d["name"],
                        "pkg_name": dp.stem,
                        "version": "manuel",
                        "description": d["comment"] or f"Installé dans {pretty_root}",
                        "source": "manual",
                        "install_detail": f"Installation manuelle · {pretty_root}",
                        "size_bytes": sz,
                        "size_human": format_size_bytes(sz),
                        "is_gui": True,
                        "protected": False,
                        "explicit": True,
                        "required_by": [],
                        "desktop_files": [str(dp)],
                        "install_paths": install_paths,
                    }
                )
        else:
            results.append(
                {
                    "id": f"orphan:{dp.name}",
                    "name": d["name"],
                    "pkg_name": dp.stem,
                    "version": "orphelin",
                    "description": d["comment"] or f"Cible introuvable ({cmd or 'inconnue'})",
                    "source": "orphan",
                    "install_detail": f"Raccourci .desktop orphelin ({dp.name})",
                    "size_bytes": 0,
                    "size_human": "0 o",
                    "is_gui": True,
                    "protected": False,
                    "explicit": True,
                    "required_by": [],
                    "desktop_files": [str(dp)],
                    "install_paths": [],
                }
            )

    # 5b. Vérifier en une passe si des .desktop locaux pointent vers un binaire pacman/AUR (/usr/bin/*)
    if usr_bin_checks:
        owned_bins: Dict[str, str] = {}
        if shutil.which("pacman"):
            bin_paths = [str(t) for _d, _c, t in usr_bin_checks]
            _rc_b, qo_b, _ = _run_cmd(["pacman", "-Qo"] + bin_paths, timeout=5.0)
            for ln in qo_b.splitlines():
                m = re.match(r"^(.+?)\s+is owned by\s+(\S+)\s+\S+", ln.strip())
                if m:
                    owned_bins[m.group(1).strip()] = m.group(2).strip()
        existing_pkg_names = {r["pkg_name"] for r in results if r["source"] in ("pacman", "aur")}
        for d, _cmd, target in usr_bin_checks:
            owner_pkg = owned_bins.get(str(target))
            if owner_pkg and owner_pkg in existing_pkg_names:
                continue
            dp = Path(d["path"])
            sz = _fast_path_size(target)
            results.append(
                {
                    "id": f"manual:{target}",
                    "name": d["name"],
                    "pkg_name": dp.stem,
                    "version": "manuel",
                    "description": d["comment"] or str(target),
                    "source": "manual",
                    "install_detail": f"Installation manuelle · {target}",
                    "size_bytes": sz,
                    "size_human": format_size_bytes(sz),
                    "is_gui": True,
                    "protected": False,
                    "explicit": True,
                    "required_by": [],
                    "desktop_files": [str(dp)],
                    "install_paths": [str(target)],
                }
            )

    # 6. AppImages autonomes dans ~/Applications/
    apps_home = home / "Applications"
    if apps_home.is_dir():
        try:
            for fp in sorted(apps_home.iterdir()):
                if not fp.is_file() or not fp.name.lower().endswith(".appimage"):
                    continue
                if str(fp.resolve()) in seen_targets or str(fp) in seen_targets:
                    continue
                sz = _fast_path_size(fp)
                clean_stem = fp.stem.replace("-", " ").replace("_", " ").strip()
                results.append(
                    {
                        "id": f"appimage:{fp.name}",
                        "name": clean_stem or fp.stem,
                        "pkg_name": fp.stem.lower(),
                        "version": "AppImage",
                        "description": fp.name,
                        "source": "appimage",
                        "install_detail": f"AppImage · ~/Applications/{fp.name}",
                        "size_bytes": sz,
                        "size_human": format_size_bytes(sz),
                        "is_gui": True,
                        "protected": False,
                        "explicit": True,
                        "required_by": [],
                        "desktop_files": [],
                        "install_paths": [str(fp)],
                    }
                )
        except OSError:
            pass

    results.sort(
        key=lambda a: (
            0 if a["is_gui"] else 1,
            1 if a["source"] == "project_k" else 0,
            1 if a["source"] == "orphan" else 0,
            1 if a["protected"] else 0,
            a["name"].lower(),
        )
    )
    return results


def _normalize_match_tokens(entry: Dict[str, Any]) -> Set[str]:
    tokens: Set[str] = set()
    for raw in (entry.get("pkg_name", ""), entry.get("name", "")):
        low = str(raw).strip().lower()
        if not low:
            continue
        tokens.add(low)
        stripped = re.sub(r"(-bin|-git|-desktop|-app|-appimage)$", "", low)
        if stripped:
            tokens.add(stripped)
        compact = re.sub(r"[^a-z0-9]", "", stripped)
        if compact:
            tokens.add(compact)
    return {t for t in tokens if len(t) >= 3 and t not in FORBIDDEN_GENERIC_TOKENS}


def find_app_user_paths(entry: Dict[str, Any], home_dir: Optional[Path] = None) -> Dict[str, List[Dict[str, Any]]]:
    """Détecte de façon sûre les dossiers de cache et de configuration/données d'une application."""
    home = (home_dir or Path.home()).resolve()
    cache_paths: List[Path] = []
    data_paths: List[Path] = []
    seen: Set[str] = set()

    def _add(bucket: List[Path], cand: Path) -> None:
        if not cand.exists():
            return
        if not _is_safe_user_purge_path(cand, home):
            return
        key = str(cand.resolve())
        if key in seen:
            return
        seen.add(key)
        bucket.append(cand)

    # 1. Table dédiée
    keys_to_try = [
        str(entry.get("pkg_name", "")).strip().lower(),
        str(entry.get("name", "")).strip().lower().replace(" ", "-"),
    ]
    if str(entry.get("pkg_name", "")).endswith("-bin"):
        keys_to_try.append(str(entry["pkg_name"]).lower())
    for k in keys_to_try:
        spec = KNOWN_APP_USER_PATHS.get(k)
        if not spec:
            continue
        for rel in spec.get("cache", []):
            _add(cache_paths, home / rel)
        for rel in spec.get("config_data", []):
            _add(data_paths, home / rel)

    # 2. Flatpak sandbox spécifique
    if entry.get("source") == "flatpak":
        app_id = str(entry.get("pkg_name", "")).strip()
        if app_id:
            _add(cache_paths, home / ".var" / "app" / app_id / "cache")
            _add(data_paths, home / ".var" / "app" / app_id)

    # 3. Correspondance exacte insensible à la casse (zéro faux positif générique)
    tokens = _normalize_match_tokens(entry)
    if tokens and entry.get("source") not in ("orphan", "steam", "project_k"):
        for base, bucket in (
            (home / ".cache", cache_paths),
            (home / ".config", data_paths),
            (home / ".local" / "share", data_paths),
            (home / ".local" / "state", data_paths),
        ):
            if not base.is_dir():
                continue
            try:
                for child in base.iterdir():
                    cname = child.name.lower()
                    if cname in FORBIDDEN_GENERIC_TOKENS:
                        continue
                    c_compact = re.sub(r"[^a-z0-9]", "", cname)
                    if cname in tokens or (len(c_compact) >= 3 and c_compact in tokens):
                        _add(bucket, child)
            except OSError:
                continue

    def _pack(paths: List[Path]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for p in paths:
            sz = _fast_path_size(p)
            out.append({"path": str(p), "size_bytes": sz, "size_human": format_size_bytes(sz)})
        return out

    return {"cache": _pack(cache_paths), "config_data": _pack(data_paths)}


def _remove_path_safe(path: Path, home: Path) -> Tuple[bool, str]:
    try:
        p = path.resolve()
    except OSError as exc:
        return (False, str(exc))
    if not p.exists() and not path.is_symlink():
        return (True, "")
    if p.is_relative_to(home.resolve()):
        try:
            if p.is_dir() and not path.is_symlink():
                shutil.rmtree(p)
            else:
                path.unlink(missing_ok=True)
            return (True, "")
        except OSError as exc:
            return (False, str(exc))
    # Chemin système validé (/opt/<subdir> ou /usr/share/applications/<file>.desktop)
    rm_cmd = ["sudo", "-n", "rm", "-rf", str(p)]
    rc, _out, err = _run_cmd(rm_cmd, timeout=15.0)
    if rc != 0 and shutil.which("pkexec"):
        rc, _out, err = _run_cmd(["pkexec", "rm", "-rf", str(p)], timeout=30.0)
    return (rc == 0, err.strip())


def uninstall_app(
    entry: Dict[str, Any],
    mode: str = "keep_data",
    dry_run: bool = False,
    home_dir: Optional[Path] = None,
) -> Tuple[bool, str]:
    """Désinstalle une application en mode `keep_data` ou `purge` (avec suppression du cache/config)."""
    if mode not in ("keep_data", "purge"):
        return (False, f"Mode inconnu : {mode}")
    if entry.get("protected"):
        return (False, "Composant système protégé : désinstallation bloquée pour préserver l'OS.")

    home = (home_dir or Path.home()).resolve()
    src = str(entry.get("source", "")).strip()
    pkg = str(entry.get("pkg_name", "")).strip()
    name = str(entry.get("name", pkg)).strip()

    user_paths = find_app_user_paths(entry, home_dir=home) if (mode == "purge" and src not in ("orphan", "steam")) else {"cache": [], "config_data": []}
    purge_targets = [Path(x["path"]) for x in (user_paths["cache"] + user_paths["config_data"])]

    planned_cmds: List[str] = []
    rm_paths: List[Path] = []

    if src in ("pacman", "aur"):
        if not _SAFE_PKG_RE.match(pkg):
            return (False, f"Nom de paquet invalide : {pkg!r}")
        cmd = ["sudo", "-n", "pacman", "-Rns", "--noconfirm", pkg]
        planned_cmds.append(" ".join(cmd))
        if not dry_run:
            rc, _out, err = _run_cmd(cmd, timeout=120.0)
            if rc != 0 and shutil.which("pkexec"):
                rc, _out, err = _run_cmd(["pkexec", "pacman", "-Rns", "--noconfirm", pkg], timeout=120.0)
            if rc != 0:
                return (False, f"Échec pacman -Rns {pkg} : {err.strip()[:160] or 'code ' + str(rc)}")

    elif src == "flatpak":
        if not _SAFE_PKG_RE.match(pkg):
            return (False, f"ID Flatpak invalide : {pkg!r}")
        cmd = ["flatpak", "uninstall", "-y"] + (["--delete-data"] if mode == "purge" else []) + [pkg]
        planned_cmds.append(" ".join(cmd))
        if not dry_run:
            rc, _out, err = _run_cmd(cmd, timeout=120.0)
            if rc != 0:
                return (False, f"Échec flatpak uninstall {pkg} : {err.strip()[:160] or 'code ' + str(rc)}")

    elif src == "snap":
        if not _SAFE_PKG_RE.match(pkg):
            return (False, f"Nom Snap invalide : {pkg!r}")
        cmd = ["sudo", "-n", "snap", "remove"] + (["--purge"] if mode == "purge" else []) + [pkg]
        planned_cmds.append(" ".join(cmd))
        if not dry_run:
            rc, _out, err = _run_cmd(cmd, timeout=120.0)
            if rc != 0:
                return (False, f"Échec snap remove {pkg} : {err.strip()[:160] or 'code ' + str(rc)}")

    elif src in ("appimage", "manual"):
        for raw_p in list(entry.get("install_paths", [])) + list(entry.get("desktop_files", [])):
            p = Path(raw_p)
            if _is_safe_install_removal_path(p, home):
                rm_paths.append(p)
        if not rm_paths:
            return (False, f"Aucun fichier sûr à supprimer pour {name}.")
        for p in rm_paths:
            planned_cmds.append(f"rm -rf {p}")
            if not dry_run:
                ok_r, err_r = _remove_path_safe(p, home)
                if not ok_r:
                    return (False, f"Échec suppression {p} : {err_r[:140]}")

    elif src in ("orphan", "steam"):
        for raw_p in entry.get("desktop_files", []):
            p = Path(raw_p)
            try:
                rp = p.resolve()
                local_apps = (home / ".local" / "share" / "applications").resolve()
                if rp.is_relative_to(local_apps) and rp.name.endswith(".desktop") and not rp.name.startswith("project-k"):
                    rm_paths.append(p)
            except OSError:
                continue
        if not rm_paths:
            return (False, f"Aucun raccourci utilisateur sûr trouvé pour {name}.")
        for p in rm_paths:
            planned_cmds.append(f"rm {p}")
            if not dry_run:
                ok_r, err_r = _remove_path_safe(p, home)
                if not ok_r:
                    return (False, f"Échec suppression raccourci {p} : {err_r[:140]}")
    else:
        return (False, f"Source non prise en charge : {src}")

    purged_count = 0
    if mode == "purge":
        for p in purge_targets:
            if not _is_safe_user_purge_path(p, home):
                continue
            planned_cmds.append(f"purge {p}")
            if not dry_run:
                ok_p, _ = _remove_path_safe(p, home)
                if ok_p:
                    purged_count += 1

    if dry_run:
        return (True, f"DRY-RUN ({mode}) : " + " ; ".join(planned_cmds))

    if mode == "purge":
        return (True, f"{name} désinstallée et purgée ({purged_count} dossier(s) cache/config supprimé(s)).")
    return (True, f"{name} désinstallée (réglages et cache conservés).")


def _run_self_test() -> int:
    assert format_size_bytes(512) == "512 o"
    assert format_size_bytes(2048) == "2,0 Ko"
    assert format_size_bytes(5 * 1024 * 1024) == "5,0 Mo"
    assert format_size_bytes(2 * 1024**3) == "2,00 Go"

    sample_qi = """Name            : discord
Version         : 1:1.0.177-1
Description     : Voice and text chat
Installed Size  : 278.40 MiB
Required By     : None
Install Reason  : Explicitly installed

Name            : alsa-lib
Version         : 1.2.16.1-1
Description     : ALSA library
Installed Size  : 1796.42 KiB
Required By     : mpv ffmpeg
Install Reason  : Installed as a dependency for another package
"""
    parsed = parse_pacman_qi_output(sample_qi)
    assert len(parsed) == 2
    assert parsed[0]["name"] == "discord" and parsed[0]["explicit"] is True and parsed[0]["required_by"] == []
    assert parsed[1]["name"] == "alsa-lib" and parsed[1]["explicit"] is False and parsed[1]["required_by"] == ["mpv", "ffmpeg"]

    apps = list_installed_apps(dry_run=True)
    counts = Counter(a["source"] for a in apps)
    assert counts["pacman"] >= 1 and counts["aur"] >= 1 and counts["flatpak"] >= 1 and counts["appimage"] >= 1
    protected = [a for a in apps if a["protected"]]
    assert protected
    ok_p, _ = uninstall_app(protected[0], mode="purge", dry_run=True)
    assert ok_p is False

    h = Path("/tmp/pk_apps_selftest_home")
    assert not _is_safe_user_purge_path(h / ".ssh", h)
    assert not _is_safe_user_purge_path(h / ".gemini", h)
    assert not _is_safe_user_purge_path(h / ".config", h)
    assert not _is_safe_user_purge_path(h, h)
    assert _is_safe_user_purge_path(h / ".config" / "discord", h)
    assert _is_safe_user_purge_path(h / ".cache" / "discord", h)
    print("APPS-MANAGER SELF-TEST OK")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Project_K — Gestionnaire des applications installées")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--include-deps", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return _run_self_test()
    apps = list_installed_apps(include_deps=args.include_deps)
    counts = Counter(a["source"] for a in apps)
    print(f"Applications détectées : {len(apps)} — {dict(counts)}")
    for a in apps[:25]:
        print(f"  [{SOURCE_LABELS.get(a['source'], a['source'])}] {a['name']} ({a['version']}) — {a['size_human']} — {a['install_detail']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
