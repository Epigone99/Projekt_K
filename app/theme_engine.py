#!/usr/bin/env python3
"""
Project_K — Moteur de Thèmes Unifié (Monochrome Wireframe par défaut, Stealth Glass, Néon HUD)
et utilitaires atomiques partagés de persistance JSON verrouillée.
Synchronise dynamiquement l'Application Centrale GTK, Kitty, Wofi, Hyprland, Hyprlock, HUD et Zen Browser.
"""

import copy
import fcntl
import json
import os
import shutil
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple, Union

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = PROJECT_ROOT / "config" / "settings.json"
THEMES_DIR = PROJECT_ROOT / "config" / "themes"

DEFAULT_FALLBACK_THEME: Dict[str, Any] = {
    "id": "monochrome-wireframe",
    "name": "Monochrome / Wireframe",
    "description": "Noir transparent et lignes blanches/acier ultra-sobres, esthétique terminal industriel pur.",
    "colors": {
        "bg_rgb": [8, 8, 10],
        "panel_rgb": [14, 14, 18],
        "fg": "#f4f4f5",
        "fg_muted": "#a1a1aa",
        "accent": "#ffffff",
        "accent_secondary": "#71717a",
        "border": "rgba(255, 255, 255, 0.38)",
        "border_subtle": "rgba(255, 255, 255, 0.16)",
        "mode_local": "#d4d4d8",
        "mode_cloud": "#a1a1aa",
        "mode_synced": "#ffffff",
        "danger": "#ef4444",
        "hypr_active_border": "rgba(ffffffff)",
        "hypr_inactive_border": "rgba(71717a66)",
    },
    "geometry": {
        "border_radius": 2,
        "border_width": 1,
        "font_family": "Monospace",
    },
}

ACCENT_PRESETS: List[Tuple[str, str, str, str]] = [
    ("cyan", "Orbital Cyan", "#38bdf8", "#ff4b2b"),
    ("vermillon", "Vermillon Nihei", "#ff4b2b", "#38bdf8"),
    ("mono", "Pure Monochrome", "#ffffff", "#71717a"),
    ("emerald", "Acid Emerald", "#22c55e", "#38bdf8"),
    ("violet", "Cyber Violet", "#a855f7", "#38bdf8"),
    ("amber", "Solar Amber", "#f59e0b", "#ff4b2b"),
]


def _normalize_hex_color(value: Optional[str]) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    s = raw.lstrip("#")
    if len(s) == 3 and all(ch in "0123456789abcdefABCDEF" for ch in s):
        s = "".join(ch * 2 for ch in s)
    if len(s) == 6 and all(ch in "0123456789abcdefABCDEF" for ch in s):
        return f"#{s.lower()}"
    return ""


def default_settings_dict() -> Dict[str, Any]:
    return {
        "active_theme": "monochrome-wireframe",
        "accent_color": "",
        "accent_secondary": "",
        "window_opacity": 0.84,
        "show_hidden_files": False,
        "file_view_mode": "list",
        "show_preview_pane": True,
        "show_terminal_panel": False,
        "hpaned_position": 210,
        "preview_pane_width": 272,
        "compartments_root": "~/Project_K_Data",
        "file_openers": {
            "default_text": "builtin",
            "default_other": "xdg-open",
            "extensions": {},
            "files": {},
        },
        "cloud_backend": {
            "type": "hybrid_rclone",
            "rclone_bin": "~/.local/bin/rclone",
            "rclone_remote": "gdrive",
            "gdrive_mount_dir": "~/GoogleDrive",
            "remote_vault_dir": "Project_K_Vault",
            "fallback_vault_dir": "~/.local/share/project_k/cloud_vault",
            "encryption_enabled": True,
            "server_host": "",
        },
        "ai": {
            "provider": "gemini",
            "model": "gemini-helium",
            "api_key": "",
            "ollama_url": "http://127.0.0.1:11434",
            "openai_base_url": "https://api.openai.com/v1",
            "super_swarm_enabled": False,
            "super_swarm_url": "http://127.0.0.1:8765",
            "require_confirmation_for_critical": True,
        },
        "network_targets": [],
        "hud": {
            "lol_fastswitch_enabled": False,
            "lol_mode": "efibootmgr",
            "lol_windows_bootnum": "0001",
            "lol_moonlight_host": "",
            "lol_moonlight_app": "Desktop",
        },
        "deployed_browser_profiles": [],
        "compartments": [],
        "hpaned_position": 175,
        "vpaned_position": 498,
    }


def _env_truthy(name: str) -> bool:
    val = os.environ.get(name, "").strip().lower()
    return val in {"1", "true", "yes", "on"}


def _resolve_default(
    default_factory: Union[Callable[[], Dict[str, Any]], Dict[str, Any], None]
) -> Dict[str, Any]:
    if default_factory is None:
        return {}
    if callable(default_factory):
        return copy.deepcopy(default_factory())
    return copy.deepcopy(default_factory)


@contextmanager
def _sidecar_lock(path: Path, exclusive: bool) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ".lock")
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _read_json_unlocked(
    path: Path,
    default_factory: Union[Callable[[], Dict[str, Any]], Dict[str, Any], None] = None,
) -> Dict[str, Any]:
    if path.exists():
        raw = path.read_text(encoding="utf-8").strip()
        if raw:
            data = json.loads(raw)
            if isinstance(data, dict):
                return data
    return _resolve_default(default_factory)


def _write_json_unlocked(path: Path, data: Any, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Optional[str] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = tmp.name
            json.dump(data, tmp, indent=2, ensure_ascii=False)
            tmp.write("\n")
            tmp.flush()
            os.fsync(tmp.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


def locked_read_json(
    path: Union[str, Path],
    default_factory: Union[Callable[[], Dict[str, Any]], Dict[str, Any], None] = None,
) -> Dict[str, Any]:
    p = Path(path)
    if not p.exists():
        return _resolve_default(default_factory)
    with _sidecar_lock(p, exclusive=False):
        return _read_json_unlocked(p, default_factory)


atomic_read_json = locked_read_json


def atomic_write_json(
    path: Union[str, Path], data: Any, mode: int = 0o644
) -> None:
    p = Path(path)
    with _sidecar_lock(p, exclusive=True):
        _write_json_unlocked(p, data, mode=mode)


def atomic_update_json(
    path: Union[str, Path],
    updater: Callable[[Dict[str, Any]], Optional[Dict[str, Any]]],
    default_factory: Union[Callable[[], Dict[str, Any]], Dict[str, Any], None] = None,
    mode: int = 0o644,
) -> Dict[str, Any]:
    p = Path(path)
    with _sidecar_lock(p, exclusive=True):
        current = _read_json_unlocked(p, default_factory)
        working = copy.deepcopy(current)
        updated = updater(working)
        result = updated if updated is not None else working
        _write_json_unlocked(p, result, mode=mode)
        return copy.deepcopy(result)


locked_update_json = atomic_update_json


def _hex_to_rgb(
    color: str, fallback: Tuple[int, int, int] = (255, 255, 255)
) -> Tuple[int, int, int]:
    if not isinstance(color, str):
        return fallback
    s = color.strip().lstrip("#")
    if len(s) == 3:
        s = "".join(ch * 2 for ch in s)
    if len(s) != 6:
        return fallback
    try:
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    except ValueError:
        return fallback


def ensure_valid_gtk_dark_settings(
    settings_ini_path: Path,
    theme_dirs: Optional[Tuple[Path, ...]] = None,
) -> bool:
    """Corrige `Adwaita-dark` manquant vers `Adwaita` et garantit le mode sombre GTK3."""
    if theme_dirs is None:
        theme_dirs = (
            Path("/usr/share/themes"),
            Path.home() / ".themes",
            Path.home() / ".local" / "share" / "themes",
        )
    orig = settings_ini_path.read_text(encoding="utf-8") if settings_ini_path.is_file() else "[Settings]\n"
    lines = orig.splitlines()
    new_lines: List[str] = []
    has_settings_hdr = False
    has_prefer_dark = False
    in_settings = False

    def _theme_exists(name: str) -> bool:
        return any((d / name).is_dir() for d in theme_dirs)

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if in_settings and not has_prefer_dark:
                new_lines.append("gtk-application-prefer-dark-theme=1")
                has_prefer_dark = True
            in_settings = stripped == "[Settings]"
            if in_settings:
                has_settings_hdr = True
            new_lines.append(line)
            continue

        if in_settings and "=" in line and not stripped.startswith(("#", ";")):
            key, val = line.split("=", 1)
            k_clean = key.strip()
            v_clean = val.strip()
            if k_clean == "gtk-theme-name":
                if v_clean.lower() == "adwaita-dark" and not _theme_exists(v_clean):
                    new_lines.append("gtk-theme-name=Adwaita")
                    continue
            elif k_clean == "gtk-application-prefer-dark-theme":
                has_prefer_dark = True
                if v_clean.lower() in ("0", "false", "no"):
                    new_lines.append("gtk-application-prefer-dark-theme=1")
                    continue
        new_lines.append(line)

    if not has_settings_hdr:
        new_lines.insert(0, "[Settings]")
        if not has_prefer_dark:
            new_lines.append("gtk-application-prefer-dark-theme=1")
    elif not has_prefer_dark:
        new_lines.append("gtk-application-prefer-dark-theme=1")

    updated = "\n".join(new_lines) + "\n"
    if updated == orig and settings_ini_path.is_file():
        return False
    settings_ini_path.parent.mkdir(parents=True, exist_ok=True)
    settings_ini_path.write_text(updated, encoding="utf-8")
    return True


class ThemeEngine:
    def __init__(
        self,
        config_path: Optional[Union[str, Path]] = None,
        themes_dir: Optional[Union[str, Path]] = None,
        export_root: Optional[Union[str, Path]] = None,
        dry_run: Optional[bool] = None,
    ) -> None:
        cfg_val = config_path or os.environ.get("PROJECT_K_CONFIG_PATH") or CONFIG_PATH
        thm_val = themes_dir or os.environ.get("PROJECT_K_THEMES_DIR") or THEMES_DIR
        exp_val = export_root or os.environ.get("PROJECT_K_EXPORT_ROOT") or PROJECT_ROOT

        self.config_path = Path(os.path.expanduser(str(cfg_val))).resolve()
        self.themes_dir = Path(os.path.expanduser(str(thm_val))).resolve()
        self.export_root = Path(os.path.expanduser(str(exp_val))).resolve()
        self.dry_run = bool(dry_run) if dry_run is not None else _env_truthy("PROJECT_K_DRY_RUN")
        self.last_synced_profiles: List[str] = []
        # Caches invalidés par signature de fichier (inode, mtime_ns, taille).
        self._settings_cache: Optional[Tuple[Tuple[int, int, int], Dict[str, Any]]] = None
        self._themes_cache: Optional[Tuple[Tuple[Tuple[str, int, int], ...], Dict[str, Dict[str, Any]]]] = None

        self.settings = self.load_settings()
        self.themes = self.discover_themes()

    # Fenêtre pendant laquelle une signature est jugée « trop récente » pour être fiable
    # (granularité mtime des systèmes de fichiers) : on relit alors le disque.
    _CACHE_SETTLE_NS = 150_000_000
    _settings_cache: Optional[Tuple[Tuple[int, int, int], Dict[str, Any]]] = None
    _themes_cache: Optional[Tuple[Tuple[Tuple[str, int, int], ...], Dict[str, Dict[str, Any]]]] = None

    @staticmethod
    def _file_sig(p: Path) -> Optional[Tuple[int, int, int]]:
        try:
            st = p.stat()
        except OSError:
            return None
        return (st.st_ino, st.st_mtime_ns, st.st_size)

    def load_settings(self) -> Dict[str, Any]:
        sig = self._file_sig(self.config_path)
        cached = self._settings_cache
        if sig is not None and cached is not None and cached[0] == sig:
            self.settings = copy.deepcopy(cached[1])
            return self.settings
        self.settings = locked_read_json(self.config_path, default_settings_dict)
        if sig is not None and time.time_ns() - sig[1] > self._CACHE_SETTLE_NS:
            self._settings_cache = (sig, copy.deepcopy(self.settings))
        else:
            self._settings_cache = None
        return self.settings

    def save_settings(self) -> None:
        atomic_write_json(self.config_path, self.settings)

    def update_settings(
        self,
        patch: Optional[Dict[str, Any]] = None,
        updater: Optional[Callable[[Dict[str, Any]], Optional[Dict[str, Any]]]] = None,
    ) -> Dict[str, Any]:
        def _apply(data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
            if patch:
                for k, v in patch.items():
                    data[k] = copy.deepcopy(v)
            if updater is not None:
                res = updater(data)
                if res is not None:
                    return res
            return data

        self.settings = atomic_update_json(
            self.config_path,
            _apply,
            default_factory=default_settings_dict,
        )
        return self.settings

    def discover_themes(self) -> Dict[str, Dict[str, Any]]:
        if not self.themes_dir.exists():
            self._themes_cache = None
            return {}
        try:
            paths = sorted(self.themes_dir.glob("*.json"))
            sig_list = []
            for p in paths:
                st = p.stat()
                sig_list.append((p.name, st.st_mtime_ns, st.st_size))
            sig = tuple(sig_list)
        except OSError:
            paths, sig = sorted(self.themes_dir.glob("*.json")), None
        cached = self._themes_cache
        if sig is not None and cached is not None and cached[0] == sig:
            return copy.deepcopy(cached[1])
        themes: Dict[str, Dict[str, Any]] = {}
        for p in paths:
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, dict) and "colors" in data:
                    tid = data.get("id", p.stem)
                    themes[tid] = data
            except Exception:
                continue
        newest = max((s[1] for s in sig), default=0) if sig else 0
        if sig is not None and time.time_ns() - newest > self._CACHE_SETTLE_NS:
            self._themes_cache = (sig, copy.deepcopy(themes))
        else:
            self._themes_cache = None
        return themes

    def list_themes(self) -> List[Dict[str, Any]]:
        self.themes = self.discover_themes()
        if not self.themes:
            return [copy.deepcopy(DEFAULT_FALLBACK_THEME)]
        return list(self.themes.values())

    def get_active_theme(self) -> Dict[str, Any]:
        self.settings = self.load_settings()
        self.themes = self.discover_themes()
        tid = self.settings.get("active_theme", "monochrome-wireframe")
        if tid in self.themes:
            base = copy.deepcopy(self.themes[tid])
        elif "monochrome-wireframe" in self.themes:
            base = copy.deepcopy(self.themes["monochrome-wireframe"])
        elif self.themes:
            base = copy.deepcopy(next(iter(self.themes.values())))
        else:
            base = copy.deepcopy(DEFAULT_FALLBACK_THEME)

        accent_override = _normalize_hex_color(self.settings.get("accent_color"))
        sec_override = _normalize_hex_color(self.settings.get("accent_secondary"))
        if accent_override:
            c = base.setdefault("colors", {})
            ar, ag, ab = _hex_to_rgb(accent_override, (255, 255, 255))
            c["accent"] = accent_override
            c["border"] = f"rgba({ar}, {ag}, {ab}, 0.42)"
            c["mode_synced"] = accent_override
            if sec_override:
                sr, sg, sb = _hex_to_rgb(sec_override, (113, 113, 122))
                c["accent_secondary"] = sec_override
                c["hypr_active_border"] = f"rgba({ar:02x}{ag:02x}{ab:02x}ee) rgba({sr:02x}{sg:02x}{sb:02x}cc) 45deg"
            else:
                c["hypr_active_border"] = f"rgba({ar:02x}{ag:02x}{ab:02x}ee)"
        elif sec_override:
            base.setdefault("colors", {})["accent_secondary"] = sec_override
        return base

    def get_accent_color(self) -> str:
        self.settings = self.load_settings()
        ov = _normalize_hex_color(self.settings.get("accent_color"))
        if ov:
            return ov
        return str(self.get_active_theme()["colors"].get("accent", "#ffffff"))

    def set_accent_color(
        self,
        hex_color: str,
        secondary: Optional[str] = None,
        reload: bool = True,
    ) -> Dict[str, Any]:
        norm = _normalize_hex_color(hex_color)
        patch: Dict[str, Any] = {"accent_color": norm}
        if secondary is not None:
            patch["accent_secondary"] = _normalize_hex_color(secondary)
        self.update_settings(patch)
        self.export_system_configs(reload=reload)
        return self.get_active_theme()

    def get_opacity(self) -> float:
        self.settings = self.load_settings()
        raw_val = self.settings.get("window_opacity")
        raw = float(0.84 if raw_val is None else raw_val)
        return max(0.15, min(1.0, raw))

    def set_opacity(self, opacity: float) -> None:
        clamped = max(0.15, min(1.0, round(float(opacity), 2)))
        self.update_settings({"window_opacity": clamped})
        self.export_system_configs()

    def get_window_rounding_mode(self) -> str:
        raw = str(self.settings.get("window_rounding_mode", "rounded")).strip().lower()
        return "sharp" if raw == "sharp" else "rounded"

    def get_effective_window_rounding(self, theme: Optional[Dict[str, Any]] = None) -> int:
        th = theme if theme is not None else self.get_active_theme()
        radius = int(th.get("geometry", {}).get("border_radius", 2))
        if self.get_window_rounding_mode() == "rounded":
            return max(12, radius + 4)
        return radius

    def set_window_rounding_mode(self, mode: str, reload: bool = True) -> str:
        norm = "sharp" if str(mode).strip().lower() == "sharp" else "rounded"
        self.update_settings({"window_rounding_mode": norm})
        self.export_system_configs(reload=reload)
        return norm

    def set_active_theme(self, theme_id: str) -> Dict[str, Any]:
        self.themes = self.discover_themes()
        if not self.themes and theme_id == DEFAULT_FALLBACK_THEME["id"]:
            selected = copy.deepcopy(DEFAULT_FALLBACK_THEME)
        elif theme_id in self.themes:
            selected = self.themes[theme_id]
        else:
            avail = list(self.themes.keys()) or [DEFAULT_FALLBACK_THEME["id"]]
            raise ValueError(f"Thème inconnu: {theme_id}. Disponibles: {avail}")

        self.update_settings({"active_theme": theme_id})
        self.export_system_configs()
        return selected

    def build_gtk_css(self) -> str:
        theme = self.get_active_theme()
        opacity = self.get_opacity()
        c = theme["colors"]
        g = theme.get("geometry", {})
        r, gr, b = c["bg_rgb"]
        pr, pgr, pb = c["panel_rgb"]
        ar, ag, ab = _hex_to_rgb(c.get("accent", "#ffffff"), (255, 255, 255))
        fr, fg_c, fb = _hex_to_rgb(c.get("fg", "#f4f4f5"), (244, 244, 245))
        radius = int(g.get("border_radius", 0))
        round_mode = self.get_window_rounding_mode()
        if round_mode == "rounded":
            win_rad = max(12, radius + 4)
            card_rad = 10
            pill_rad = 7
        else:
            win_rad = radius
            card_rad = max(2, radius)
            pill_rad = max(2, radius)
        accent_fg = "#090a0e" if (ar * 0.299 + ag * 0.587 + ab * 0.114) > 170 else "#f8fafc"
        elev_a = max(0.32, min(0.84, opacity * 0.72 + 0.16))
        top_a = min(0.96, opacity + 0.08)

        return f"""
        window, .pk-root, .pk-frame, label, entry, button, treeview, textview {{
            font-family: "JetBrains Mono", "Fira Code", "Ubuntu Sans Mono", "Noto Sans Mono", "Liberation Mono", monospace;
        }}
        window, .pk-root {{
            background-color: rgba({r}, {gr}, {b}, {opacity:.2f});
            color: {c['fg']};
            font-size: 11.5px;
            letter-spacing: 0.15px;
        }}
        viewport, scrolledwindow, scrolledwindow junction,
        scrolledwindow undershoot, scrolledwindow overshoot {{
            background-image: none;
            background-color: transparent;
            border: none;
            box-shadow: none;
        }}
        frame > border, expander > title {{
            background-image: none;
            background-color: transparent;
            border-color: rgba({ar}, {ag}, {ab}, 0.16);
            color: {c['fg']};
        }}
        list, list row, list row:hover, list row:selected,
        flowbox, flowboxchild, flowboxchild:hover, flowboxchild:selected {{
            background-image: none;
            background-color: transparent;
            border: none;
            box-shadow: none;
            outline: none;
        }}
        list row:hover {{
            background-color: rgba({ar}, {ag}, {ab}, 0.06);
        }}
        list row:selected {{
            background-color: rgba({ar}, {ag}, {ab}, 0.16);
        }}
        notebook, notebook > stack, notebook > stack:not(:only-child) {{
            background-image: none;
            background-color: rgba({pr}, {pgr}, {pb}, {max(0.28, opacity * 0.56):.2f});
            color: {c['fg']};
            border: none;
            box-shadow: none;
        }}
        notebook > header {{
            background-image: none;
            background-color: rgba({pr}, {pgr}, {pb}, {max(0.36, opacity * 0.68):.2f});
            border: none;
            border-bottom: 1px solid rgba({ar}, {ag}, {ab}, 0.16);
            box-shadow: none;
            padding: 2px 4px 0px 4px;
        }}
        notebook > header > tabs, notebook > header > tabs > arrow {{
            background-image: none;
            background-color: transparent;
            border: none;
            color: {c['fg_muted']};
        }}
        notebook > header > tabs > tab {{
            background-image: none;
            background-color: transparent;
            color: {c['fg_muted']};
            border: 1px solid transparent;
            border-bottom: none;
            border-radius: {pill_rad}px {pill_rad}px 0px 0px;
            padding: 5px 12px;
            margin: 0px 2px;
            box-shadow: none;
            text-shadow: none;
        }}
        notebook > header > tabs > tab:hover {{
            background-color: rgba({ar}, {ag}, {ab}, 0.08);
            color: {c['fg']};
        }}
        notebook > header > tabs > tab:checked {{
            background-color: rgba({ar}, {ag}, {ab}, 0.14);
            border-color: rgba({ar}, {ag}, {ab}, 0.30);
            border-bottom: 2px solid {c['accent']};
            color: {c['accent']};
            font-weight: bold;
        }}
        button {{
            background-image: none;
            background-color: rgba({ar}, {ag}, {ab}, 0.07);
            color: {c['fg']};
            border: 1px solid rgba({ar}, {ag}, {ab}, 0.16);
            border-radius: {pill_rad}px;
            box-shadow: none;
            text-shadow: none;
        }}
        button:hover {{
            background-color: rgba({ar}, {ag}, {ab}, 0.14);
            border-color: rgba({ar}, {ag}, {ab}, 0.32);
            color: {c['accent']};
        }}
        button:disabled {{
            background-color: rgba({pr}, {pgr}, {pb}, 0.30);
            color: rgba({fr}, {fg_c}, {fb}, 0.38);
            border-color: rgba({ar}, {ag}, {ab}, 0.08);
        }}
        entry, searchentry, spinbutton {{
            background-image: none;
            background-color: rgba(0, 0, 0, 0.28);
            color: {c['fg']};
            border: 1px solid rgba({ar}, {ag}, {ab}, 0.16);
            border-radius: {pill_rad}px;
            padding: 4px 8px;
            box-shadow: none;
            caret-color: {c['accent']};
        }}
        entry:focus, searchentry:focus, spinbutton:focus {{
            border-color: rgba({ar}, {ag}, {ab}, 0.52);
            background-color: rgba(0, 0, 0, 0.36);
            outline: none;
            box-shadow: none;
        }}
        entry:disabled, searchentry:disabled, spinbutton:disabled {{
            background-color: rgba(0, 0, 0, 0.16);
            color: rgba({fr}, {fg_c}, {fb}, 0.45);
        }}
        calendar, calendar.view, calendar.header {{
            background-image: none;
            background-color: rgba({pr}, {pgr}, {pb}, {max(0.42, opacity * 0.78):.2f});
            color: {c['fg']};
            border: 1px solid rgba({ar}, {ag}, {ab}, 0.16);
            border-radius: {pill_rad}px;
        }}
        calendar.button {{
            background-image: none;
            background-color: transparent;
            color: {c['accent']};
            border: none;
        }}
        calendar:selected {{
            background-color: {c['accent']};
            color: {accent_fg};
            border-radius: 4px;
        }}
        infobar, infobar > box {{
            background-image: none;
            background-color: rgba({pr}, {pgr}, {pb}, 0.85);
            color: {c['fg']};
            border: 1px solid rgba({ar}, {ag}, {ab}, 0.22);
        }}
        label selection, entry selection, textview text selection {{
            background-color: rgba({ar}, {ag}, {ab}, 0.28);
            color: {c['fg']};
        }}
        window.csd {{
            background-color: transparent;
            box-shadow: none;
        }}
        window.csd decoration, window.background > decoration {{
            margin: 0px;
            padding: 0px;
            border: none;
            border-radius: {win_rad}px;
            box-shadow: none;
            background-color: transparent;
            background-image: none;
        }}
        .pk-frame {{
            background-color: rgba({r}, {gr}, {b}, {opacity:.2f});
            border: 1px solid rgba({ar}, {ag}, {ab}, 0.18);
            border-radius: {win_rad}px;
            padding: 2px;
        }}
        label, treeview.view, entry {{
            text-shadow: 0px 1px 2px rgba(0, 0, 0, 0.55);
        }}
        window.csd .pk-frame {{
            border-top: none;
            border-top-left-radius: 0px;
            border-top-right-radius: 0px;
        }}
        window.csd.fullscreen .pk-frame {{
            border: none;
            border-radius: 0px;
            padding: 0px;
        }}
        headerbar, .titlebar, .pk-topbar {{
            background-image: none;
            background-color: rgba({pr}, {pgr}, {pb}, {top_a:.2f});
            color: {c['fg']};
            border-top: 1px solid rgba({ar}, {ag}, {ab}, 0.16);
            border-left: 1px solid rgba({ar}, {ag}, {ab}, 0.16);
            border-right: 1px solid rgba({ar}, {ag}, {ab}, 0.16);
            border-bottom: 1px solid rgba({ar}, {ag}, {ab}, 0.09);
            border-radius: {win_rad}px {win_rad}px 0px 0px;
            box-shadow: none;
            padding: 2px 10px;
            min-height: 28px;
        }}
        headerbar > box, headerbar .title {{
            margin: 0px;
            padding: 0px;
        }}
        button.pk-win-btn, button.pk-win-close {{
            background-image: none;
            background-color: transparent;
            color: {c['fg_muted']};
            border: none;
            border-radius: {pill_rad}px;
            box-shadow: none;
            text-shadow: none;
            padding: 0px;
            min-width: 26px;
            min-height: 24px;
            font-size: 13.5px;
        }}
        button.pk-win-btn:hover {{
            color: {c['accent']};
            background-color: rgba({ar}, {ag}, {ab}, 0.12);
        }}
        button.pk-win-btn-active {{
            background-image: none;
            background-color: rgba({ar}, {ag}, {ab}, 0.16);
            color: {c['accent']};
            border: 1px solid rgba({ar}, {ag}, {ab}, 0.28);
            border-radius: {pill_rad}px;
            box-shadow: none;
            text-shadow: none;
            padding: 0px;
            min-width: 26px;
            min-height: 24px;
            font-size: 13.5px;
        }}
        button.pk-win-btn-active:hover {{
            background-color: rgba({ar}, {ag}, {ab}, 0.24);
            border-color: rgba({ar}, {ag}, {ab}, 0.42);
        }}
        button.pk-win-close:hover {{
            color: #f8fafc;
            background-color: rgba(239, 68, 68, 0.85);
        }}
        treeview, treeview.view {{
            background-color: transparent;
            color: {c['fg']};
        }}
        treeview.view:selected {{
            background-color: rgba({ar}, {ag}, {ab}, 0.18);
            color: {c['accent']};
        }}
        treeview.view header button {{
            background-image: none;
            background-color: rgba({pr}, {pgr}, {pb}, {max(0.30, opacity * 0.56):.2f});
            color: {c['fg_muted']};
            border: none;
            border-bottom: 1px solid rgba({ar}, {ag}, {ab}, 0.14);
            padding: 5px 8px;
            font-size: 10px;
            font-weight: bold;
            letter-spacing: 0.6px;
            box-shadow: none;
        }}
        .pk-fs-topbar {{
            border-top: none;
            border-left: none;
            border-right: none;
            border-radius: 0px;
        }}
        combobox, combobox box, combobox button.combo box, combobox cellview, button.combo cellview {{
            background-image: none;
            background-color: transparent;
            border: none;
            box-shadow: none;
            padding: 0px;
            margin: 0px;
            min-height: 0px;
        }}
        combobox button.combo, button.combo {{
            background-image: none;
            background-color: rgba({pr}, {pgr}, {pb}, {max(0.42, min(0.80, opacity + 0.08)):.2f});
            color: {c['fg']};
            border: 1px solid rgba({ar}, {ag}, {ab}, 0.14);
            border-radius: {pill_rad}px;
            box-shadow: none;
            text-shadow: 0px 1px 2px rgba(0, 0, 0, 0.60);
            min-height: 24px;
            padding: 2px 10px;
        }}
        combobox button.combo:hover, button.combo:hover, combobox button.combo:checked {{
            background-image: none;
            background-color: rgba({ar}, {ag}, {ab}, 0.12);
            border-color: rgba({ar}, {ag}, {ab}, 0.34);
            color: {c['accent']};
        }}
        window.popup, window.popup decoration, menu, .menu, .context-menu, popover, popover.background {{
            background-image: none;
            background-color: rgba({pr}, {pgr}, {pb}, {max(0.84, min(0.96, opacity + 0.24)):.2f});
            color: {c['fg']};
            border: 1px solid rgba({ar}, {ag}, {ab}, 0.18);
            border-radius: {card_rad}px;
            box-shadow: none;
        }}
        dialog, messagedialog {{
            background-color: rgba({r}, {gr}, {b}, {max(0.86, min(0.96, opacity + 0.12)):.2f});
            color: {c['fg']};
            border: 1px solid rgba({ar}, {ag}, {ab}, 0.18);
            border-radius: {card_rad}px;
        }}
        dialog .dialog-action-area button, messagedialog .dialog-action-area button {{
            background-image: none;
            background-color: rgba({ar}, {ag}, {ab}, 0.08);
            color: {c['fg']};
            border: 1px solid rgba({ar}, {ag}, {ab}, 0.16);
            border-radius: {pill_rad}px;
            padding: 4px 12px;
            min-height: 24px;
            box-shadow: none;
            text-shadow: none;
        }}
        dialog .dialog-action-area button:hover, messagedialog .dialog-action-area button:hover {{
            background-color: rgba({ar}, {ag}, {ab}, 0.16);
            border-color: rgba({ar}, {ag}, {ab}, 0.36);
            color: {c['accent']};
        }}
        tooltip, tooltip.background {{
            background-image: none;
            background-color: rgba({pr}, {pgr}, {pb}, 0.94);
            color: {c['fg']};
            border: 1px solid rgba({ar}, {ag}, {ab}, 0.18);
            border-radius: {pill_rad}px;
            padding: 4px 8px;
            box-shadow: none;
        }}
        menuitem, .menuitem, modelbutton {{
            background-image: none;
            background-color: transparent;
            color: {c['fg']};
            border-radius: {max(4, pill_rad - 1)}px;
            padding: 5px 10px;
            margin: 1px 2px;
        }}
        menuitem:hover, .menuitem:hover, modelbutton:hover {{
            background-image: none;
            background-color: rgba({ar}, {ag}, {ab}, 0.14);
            color: {c['accent']};
        }}
        menuitem label, menuitem cellview, combobox cellview, button.combo cellview {{
            color: inherit;
            background-color: transparent;
        }}
        combobox arrow, button.combo arrow, spinbutton button, spinbutton button image {{
            background-image: none;
            background-color: transparent;
            color: {c['accent']};
            border: none;
            box-shadow: none;
            min-width: 14px;
            min-height: 14px;
        }}
        scale trough {{
            background-image: none;
            background-color: rgba({ar}, {ag}, {ab}, 0.12);
            border: none;
            border-radius: 99px;
            min-height: 4px;
            min-width: 4px;
            box-shadow: none;
        }}
        scale highlight {{
            background-image: none;
            background-color: {c['accent']};
            border: none;
            border-radius: 99px;
            box-shadow: none;
        }}
        scale slider {{
            background-image: none;
            background-color: {c['accent']};
            border: 1px solid {c['accent']};
            border-radius: 50%;
            min-width: 12px;
            min-height: 12px;
            margin: -4px;
            box-shadow: none;
        }}
        scale value, scale marks, scale indicator {{
            color: {c['fg_muted']};
            background-color: transparent;
            border: none;
            min-width: 0px;
            min-height: 0px;
        }}
        switch {{
            background-image: none;
            background-color: rgba({pr}, {pgr}, {pb}, {max(0.50, min(0.84, opacity + 0.10)):.2f});
            border: 1px solid rgba({ar}, {ag}, {ab}, 0.16);
            border-radius: 99px;
            min-width: 46px;
            min-height: 22px;
            box-shadow: none;
            color: {c['fg_muted']};
            font-size: 9px;
            font-weight: bold;
        }}
        switch:checked {{
            background-color: rgba({ar}, {ag}, {ab}, 0.24);
            border-color: {c['accent']};
            color: {c['accent']};
        }}
        check, radio, switch slider {{
            background-image: none;
            background-color: rgba({pr}, {pgr}, {pb}, {max(0.50, min(0.84, opacity + 0.10)):.2f});
            border: 1px solid rgba({ar}, {ag}, {ab}, 0.24);
            border-radius: 4px;
            box-shadow: none;
            color: {c['accent']};
            -gtk-icon-source: none;
        }}
        radio, switch slider {{
            border-radius: 99px;
        }}
        switch slider {{
            min-width: 16px;
            min-height: 16px;
            margin: 2px;
            background-color: {c['fg_muted']};
            border: none;
        }}
        switch:checked slider {{
            background-color: {c['accent']};
        }}
        check:checked, radio:checked {{
            background-color: {c['accent']};
            color: rgb({r}, {gr}, {b});
        }}
        menu check, menu radio, menuitem check, menuitem radio, menu arrow, menuitem arrow,
        .menu check, .menu radio, window.popup check, window.popup radio {{
            background-image: none;
            background-color: transparent;
            border: none;
            box-shadow: none;
            outline: none;
            min-width: 0px;
            min-height: 0px;
            margin: 0px;
            padding: 0px;
            -gtk-icon-source: none;
            color: transparent;
        }}
        menu separator, menuitem separator {{
            background-color: rgba({ar}, {ag}, {ab}, 0.10);
            min-height: 1px;
            border: none;
        }}
        menu, menu menuitem, window.popup menu {{
            padding: 3px;
            border-radius: {card_rad}px;
        }}
        combobox window.popup, combobox window.popup menu, combobox menu {{
            background-image: none;
            background-color: rgba({pr}, {pgr}, {pb}, {max(0.84, min(0.96, opacity + 0.24)):.2f});
            border: 1px solid rgba({ar}, {ag}, {ab}, 0.24);
        }}
        combobox menu menuitem, combobox menu menuitem cellview {{
            background-image: none;
            background-color: transparent;
            border: none;
            box-shadow: none;
            color: {c['fg']};
        }}
        combobox menu menuitem:hover {{
            background-color: rgba({ar}, {ag}, {ab}, 0.16);
        }}
        scrollbar, scrollbar trough {{
            background-image: none;
            background-color: transparent;
            border: none;
            min-width: 4px;
            min-height: 4px;
        }}
        scrollbar slider {{
            background-image: none;
            background-color: rgba({ar}, {ag}, {ab}, 0.24);
            border-radius: 99px;
            min-width: 4px;
            min-height: 22px;
            border: none;
        }}
        scrollbar slider:hover, scrollbar slider:active {{
            background-color: rgba({ar}, {ag}, {ab}, 0.65);
        }}
        scrollbar button, scrollbar undershoot, scrollbar overshoot {{
            background-image: none;
            background-color: transparent;
            border: none;
            min-width: 0px;
            min-height: 0px;
        }}
        flowboxchild, list row {{
            background-image: none;
            background-color: transparent;
            border: none;
            outline: none;
        }}
        .pk-sidebar {{
            background-color: rgba({pr}, {pgr}, {pb}, {max(0.18, opacity * 0.34):.2f});
            padding: 6px 6px;
        }}
        .pk-sidebar button.pk-ghost, .pk-sidebar button.pk-ghost-active {{
            padding: 4px 6px;
        }}
        .pk-content {{
            background-color: transparent;
            padding: 0px;
        }}
        .pk-term-wrap {{
            background-color: rgba({r}, {gr}, {b}, {max(0.35, opacity * 0.72):.2f});
            border-top: 1px solid rgba({ar}, {ag}, {ab}, 0.10);
            padding: 6px 10px;
        }}
        paned > separator {{
            background-image: none;
            background-color: rgba({ar}, {ag}, {ab}, 0.08);
            min-width: 1px;
            min-height: 1px;
            border: none;
            margin: 0px;
            padding: 0px;
        }}
        paned > separator:hover,
        paned > separator:active {{
            background-color: rgba({ar}, {ag}, {ab}, 0.45);
        }}
        .pk-settings-backdrop {{
            background-color: rgba(0, 0, 0, 0.58);
        }}
        .pk-settings-card {{
            background-color: rgba({pr}, {pgr}, {pb}, {elev_a:.2f});
            border: 1px solid rgba({ar}, {ag}, {ab}, 0.13);
            border-radius: {card_rad}px;
            padding: 14px 16px;
        }}
        .pk-card, .pk-panel {{
            background-color: rgba({pr}, {pgr}, {pb}, {elev_a:.2f});
            border: 1px solid rgba({ar}, {ag}, {ab}, 0.11);
            border-radius: {card_rad}px;
        }}
        .pk-settings-tabs {{
            border-bottom: 1px solid rgba({ar}, {ag}, {ab}, 0.09);
            padding-bottom: 6px;
        }}
        button.pk-settings-tab {{
            background-image: none;
            background-color: transparent;
            color: {c['fg_muted']};
            border: none;
            border-radius: {pill_rad}px;
            padding: 4px 11px;
            min-height: 24px;
            min-width: 0px;
            font-size: 11px;
            box-shadow: none;
            text-shadow: none;
        }}
        button.pk-settings-tab:hover {{
            color: {c['fg']};
            background-color: rgba({ar}, {ag}, {ab}, 0.08);
        }}
        button.pk-settings-tab-active {{
            background-image: none;
            background-color: {c['accent']};
            color: {accent_fg};
            border: none;
            border-radius: {pill_rad}px;
            padding: 4px 11px;
            min-height: 24px;
            min-width: 0px;
            font-size: 11px;
            font-weight: bold;
            box-shadow: none;
            text-shadow: none;
        }}
        .pk-settings-section {{
            background-color: rgba({pr}, {pgr}, {pb}, {elev_a:.2f});
            border: 1px solid rgba({ar}, {ag}, {ab}, 0.10);
            border-radius: {card_rad}px;
            padding: 12px 14px;
        }}
        .pk-section-title {{
            color: rgba({fr}, {fg_c}, {fb}, 0.62);
            font-size: 9.5px;
            font-weight: bold;
            letter-spacing: 1.25px;
        }}
        .pk-sidebar-header {{
            color: rgba({fr}, {fg_c}, {fb}, 0.48);
            font-size: 9px;
            font-weight: bold;
            letter-spacing: 0.9px;
            padding: 6px 6px 3px 6px;
        }}
        .pk-sidebar-sep {{
            background-color: rgba({ar}, {ag}, {ab}, 0.08);
            min-height: 1px;
            margin: 5px 6px;
        }}
        .pk-list-section {{
            color: rgba({fr}, {fg_c}, {fb}, 0.48);
            font-size: 9.5px;
            font-weight: bold;
            letter-spacing: 1.15px;
            padding: 8px 8px 3px 8px;
        }}
        .pk-muted {{
            color: rgba({fr}, {fg_c}, {fb}, 0.62);
            text-shadow: 0px 1px 2px rgba(0, 0, 0, 0.50);
        }}
        .pk-accent {{
            color: {c['accent']};
            font-weight: bold;
        }}
        .pk-row {{
            background-color: transparent;
            border: none;
            border-radius: {pill_rad}px;
            padding: 3px 8px;
            margin: 1px 0px;
            min-height: 0px;
        }}
        .pk-row:hover {{
            background-color: rgba({ar}, {ag}, {ab}, 0.08);
        }}
        .pk-row-dir {{
            background-color: rgba({ar}, {ag}, {ab}, 0.035);
            border: none;
            border-radius: {pill_rad}px;
            padding: 4px 6px;
            margin: 1px 0px;
            min-height: 0px;
        }}
        .pk-row-dir:hover {{
            background-color: rgba({ar}, {ag}, {ab}, 0.11);
        }}
        .pk-row-file {{
            background-color: transparent;
            border: none;
            border-radius: {pill_rad}px;
            padding: 4px 6px;
            margin: 1px 0px;
            min-height: 0px;
        }}
        .pk-row-file:hover {{
            background-color: rgba({ar}, {ag}, {ab}, 0.07);
        }}
        .pk-row-parent {{
            background-color: transparent;
            border: none;
            border-radius: {pill_rad}px;
            padding: 3px 8px;
            margin: 1px 0px;
            min-height: 0px;
        }}
        .pk-row-parent:hover {{
            background-color: rgba({ar}, {ag}, {ab}, 0.07);
        }}
        .pk-row-selected {{
            background-color: rgba({ar}, {ag}, {ab}, 0.15);
            box-shadow: inset 2px 0px 0px {c['accent']};
        }}
        button.pk-item-dir, button.pk-item-file {{
            background-image: none;
            background-color: transparent;
            border: none;
            box-shadow: none;
            text-shadow: none;
            padding: 2px 4px;
            min-height: 0px;
            min-width: 0px;
            border-radius: {pill_rad}px;
        }}
        button.pk-item-dir {{
            color: {c['accent']};
            font-weight: bold;
        }}
        button.pk-item-dir:hover {{
            color: {c['accent']};
            background-color: transparent;
        }}
        button.pk-item-file {{
            color: {c['fg']};
            font-weight: normal;
        }}
        button.pk-item-file:hover {{
            color: {c['accent']};
            background-color: transparent;
        }}
        .pk-icon-dir {{
            color: {c['accent']};
        }}
        .pk-icon-file {{
            color: rgba({fr}, {fg_c}, {fb}, 0.55);
        }}
        .pk-badge-dir {{
            color: rgba({fr}, {fg_c}, {fb}, 0.62);
            background-color: rgba({ar}, {ag}, {ab}, 0.08);
            border: none;
            border-radius: {pill_rad}px;
            padding: 1px 7px;
            font-size: 9px;
            font-weight: bold;
            letter-spacing: 0.6px;
        }}
        .pk-size-col {{
            color: rgba({fr}, {fg_c}, {fb}, 0.52);
            font-size: 10.5px;
        }}
        button, button:focus, button:hover, button:active {{
            outline: none;
            outline-width: 0px;
            outline-color: transparent;
            -gtk-outline-radius: 0px;
        }}
        button.pk-tag:focus, button.pk-ghost:focus, button.pk-settings-tab:focus,
        button.pk-item-dir:focus, button.pk-item-file:focus,
        combobox button.combo:focus, check:focus, radio:focus, switch:focus {{
            border-color: {c['accent']};
            box-shadow: inset 0px 0px 0px 1px {c['accent']};
            background-color: rgba({ar}, {ag}, {ab}, 0.14);
        }}
        button.pk-tag-active:focus, button.pk-settings-tab-active:focus, button.pk-tag-danger:focus {{
            box-shadow: 0px 0px 0px 2px rgba({ar}, {ag}, {ab}, 0.45);
        }}
        button.pk-ghost {{
            background-image: none;
            background-color: transparent;
            color: {c['fg_muted']};
            border: none;
            box-shadow: none;
            text-shadow: none;
            padding: 4px 8px;
            min-height: 22px;
            min-width: 0px;
            border-radius: {pill_rad}px;
        }}
        button.pk-ghost:hover {{
            color: {c['fg']};
            background-color: rgba({ar}, {ag}, {ab}, 0.08);
        }}
        button.pk-ghost-active {{
            background-image: none;
            background-color: rgba({ar}, {ag}, {ab}, 0.13);
            color: {c['accent']};
            border: none;
            border-radius: {pill_rad}px;
            box-shadow: inset 2px 0px 0px {c['accent']};
            text-shadow: none;
            padding: 4px 8px;
            min-height: 22px;
            min-width: 0px;
            font-weight: bold;
        }}
        button.pk-tag {{
            background-image: none;
            background-color: rgba({ar}, {ag}, {ab}, 0.06);
            color: rgba({fr}, {fg_c}, {fb}, 0.88);
            border: 1px solid rgba({ar}, {ag}, {ab}, 0.14);
            border-radius: {pill_rad}px;
            padding: 3px 10px;
            min-height: 24px;
            min-width: 0px;
            font-size: 11px;
            text-shadow: none;
            box-shadow: none;
        }}
        button.pk-tag:hover {{
            color: {c['accent']};
            border-color: rgba({ar}, {ag}, {ab}, 0.30);
            background-color: rgba({ar}, {ag}, {ab}, 0.12);
        }}
        button.pk-tag-active {{
            background-image: none;
            background-color: {c['accent']};
            color: {accent_fg};
            border: 1px solid {c['accent']};
            border-radius: {pill_rad}px;
            padding: 3px 10px;
            min-height: 24px;
            min-width: 0px;
            font-size: 11px;
            font-weight: bold;
            text-shadow: none;
            box-shadow: none;
        }}
        button.pk-tag-active:hover {{
            background-color: rgba({ar}, {ag}, {ab}, 0.86);
        }}
        button.pk-tag-danger {{
            background-image: none;
            background-color: rgba(239, 68, 68, 0.12);
            color: #ef4444;
            border: 1px solid rgba(239, 68, 68, 0.32);
            border-radius: {pill_rad}px;
            padding: 3px 10px;
            min-height: 24px;
            min-width: 0px;
            font-size: 11px;
            font-weight: bold;
            text-shadow: none;
            box-shadow: none;
        }}
        button.pk-tag-danger:hover {{
            background-color: rgba(239, 68, 68, 0.82);
            border-color: #ef4444;
            color: #f8fafc;
        }}
        entry.pk-minimal-entry, searchentry.pk-minimal-entry {{
            background-image: none;
            background-color: rgba(0, 0, 0, 0.28);
            color: {c['fg']};
            border: 1px solid rgba({ar}, {ag}, {ab}, 0.14);
            border-radius: {pill_rad}px;
            padding: 5px 10px;
            min-height: 24px;
            box-shadow: none;
            caret-color: {c['accent']};
            font-size: 11.5px;
        }}
        entry.pk-minimal-entry:focus, searchentry.pk-minimal-entry:focus {{
            border: 1px solid rgba({ar}, {ag}, {ab}, 0.52);
            background-color: rgba(0, 0, 0, 0.36);
            outline: none;
            box-shadow: none;
        }}
        searchentry.pk-minimal-entry image {{
            color: {c['fg_muted']};
        }}
        textview, textview text, textview border {{
            background-color: transparent;
            color: {c['fg']};
            font-family: inherit;
        }}
        progressbar trough {{
            background-color: rgba({ar}, {ag}, {ab}, 0.12);
            border: none;
            border-radius: 99px;
            min-height: 8px;
        }}
        progressbar progress {{
            background-image: none;
            background-color: {c['accent']};
            border: none;
            border-radius: 99px;
            min-height: 8px;
        }}
        progressbar text {{
            color: {c['fg_muted']};
            font-size: 9.5px;
            font-weight: bold;
        }}
        .pk-toolbar {{
            padding: 5px 10px;
            border-bottom: 1px solid rgba({ar}, {ag}, {ab}, 0.08);
        }}
        .pk-omnibar-row {{
            padding: 5px 10px;
            border-bottom: 1px solid rgba({ar}, {ag}, {ab}, 0.07);
        }}
        .pk-segmented {{
            background-color: rgba({pr}, {pgr}, {pb}, 0.36);
            border: 1px solid rgba({ar}, {ag}, {ab}, 0.14);
            border-radius: {pill_rad}px;
            padding: 1px;
        }}
        button.pk-seg-btn {{
            background-image: none;
            background-color: transparent;
            color: {c['fg_muted']};
            border: none;
            border-radius: {max(3, pill_rad - 2)}px;
            padding: 2px 7px;
            min-width: 24px;
            min-height: 22px;
            box-shadow: none;
            text-shadow: none;
        }}
        button.pk-seg-btn:hover {{
            color: {c['fg']};
            background-color: rgba({ar}, {ag}, {ab}, 0.08);
        }}
        button.pk-seg-btn-active {{
            background-image: none;
            background-color: rgba({ar}, {ag}, {ab}, 0.20);
            color: {c['accent']};
            border: none;
            border-radius: {max(3, pill_rad - 2)}px;
            padding: 2px 7px;
            min-width: 24px;
            min-height: 22px;
            font-weight: bold;
            box-shadow: none;
            text-shadow: none;
        }}
        .pk-action-bar {{
            background-color: rgba({pr}, {pgr}, {pb}, {min(0.92, elev_a + 0.06):.2f});
            border: 1px solid rgba({ar}, {ag}, {ab}, 0.16);
            border-radius: {card_rad}px;
            padding: 4px 8px;
            margin: 5px 10px 2px 10px;
        }}
        .pk-action-bar flowboxchild {{
            padding: 0px;
            margin: 0px;
        }}
        .pk-trash-banner {{
            background-color: rgba(239, 68, 68, 0.12);
            border: 1px solid rgba(239, 68, 68, 0.34);
            border-radius: {card_rad}px;
            padding: 6px 10px;
            margin: 5px 10px 2px 10px;
        }}
        .pk-status-bar {{
            background-color: rgba({pr}, {pgr}, {pb}, {max(0.24, opacity * 0.44):.2f});
            border-top: 1px solid rgba({ar}, {ag}, {ab}, 0.08);
            padding: 2px 8px;
            min-height: 22px;
        }}
        .pk-col-header {{
            border-bottom: 1px solid rgba({ar}, {ag}, {ab}, 0.10);
            padding: 4px 16px;
            margin-bottom: 0px;
        }}
        .pk-files-list {{
            padding: 4px 10px 8px 10px;
        }}
        button.pk-col-hdr-btn {{
            background-image: none;
            background-color: transparent;
            border: none;
            box-shadow: none;
            text-shadow: none;
            color: rgba({fr}, {fg_c}, {fb}, 0.56);
            font-size: 9.5px;
            font-weight: bold;
            letter-spacing: 0.9px;
            padding: 2px 0px;
            min-height: 20px;
            min-width: 0px;
        }}
        button.pk-col-hdr-btn:hover {{
            color: {c['accent']};
        }}
        .pk-row-compact {{
            background-color: transparent;
            border: none;
            border-radius: {max(3, pill_rad - 2)}px;
            padding: 1px 6px;
            margin: 0px;
            min-height: 22px;
        }}
        .pk-row-compact:hover {{
            background-color: rgba({ar}, {ag}, {ab}, 0.08);
        }}
        .pk-row-compact.pk-row-selected {{
            background-color: rgba({ar}, {ag}, {ab}, 0.17);
            box-shadow: inset 2px 0px 0px {c['accent']};
        }}
        .pk-grid-card {{
            background-color: rgba({pr}, {pgr}, {pb}, {max(0.18, opacity * 0.28):.2f});
            border: 1px solid rgba({ar}, {ag}, {ab}, 0.09);
            border-radius: {card_rad}px;
            padding: 8px 6px;
        }}
        .pk-grid-card:hover {{
            background-color: rgba({ar}, {ag}, {ab}, 0.10);
            border-color: rgba({ar}, {ag}, {ab}, 0.24);
        }}
        .pk-grid-card.pk-row-selected {{
            background-color: rgba({ar}, {ag}, {ab}, 0.18);
            border-color: {c['accent']};
            box-shadow: inset 0px 0px 0px 1px {c['accent']};
        }}
        .pk-grid-label {{
            color: {c['fg']};
            font-size: 11px;
        }}
        .pk-grid-sub {{
            color: rgba({fr}, {fg_c}, {fb}, 0.52);
            font-size: 9.5px;
        }}
        .pk-preview-pane {{
            background-color: rgba({pr}, {pgr}, {pb}, {max(0.22, opacity * 0.36):.2f});
            padding: 10px 12px;
        }}
        .pk-preview-card {{
            background-color: rgba(0, 0, 0, 0.24);
            border: 1px solid rgba({ar}, {ag}, {ab}, 0.10);
            border-radius: {card_rad}px;
            padding: 8px;
        }}
        .pk-preview-text {{
            background-color: rgba(0, 0, 0, 0.22);
            color: {c['fg']};
            font-family: monospace;
            font-size: 10px;
        }}
        .pk-prop-key {{
            color: rgba({fr}, {fg_c}, {fb}, 0.54);
            font-size: 9.5px;
            font-weight: bold;
        }}
        .pk-prop-val {{
            color: {c['fg']};
            font-size: 10px;
            letter-spacing: 0px;
        }}
        .pk-drive-row {{
            background-color: transparent;
            border: none;
            border-radius: {pill_rad}px;
            padding: 3px 4px;
            margin: 1px 0px;
        }}
        .pk-drive-row:hover {{
            background-color: rgba({ar}, {ag}, {ab}, 0.08);
        }}
        .pk-drive-meta {{
            color: rgba({fr}, {fg_c}, {fb}, 0.52);
            font-size: 9px;
        }}
        progressbar.pk-drive-bar,
        progressbar.pk-drive-bar trough,
        progressbar.pk-drive-bar progress {{
            min-width: 24px;
        }}
        .pk-drive-bar trough {{
            min-height: 3px;
            background-color: rgba({ar}, {ag}, {ab}, 0.16);
            border-radius: 99px;
        }}
        .pk-drive-bar progress {{
            min-height: 3px;
            background-color: {c['accent']};
            border-radius: 99px;
        }}
        button.pk-eject-btn {{
            background-image: none;
            background-color: transparent;
            border: none;
            box-shadow: none;
            color: rgba({fr}, {fg_c}, {fb}, 0.60);
            padding: 2px 5px;
            min-height: 20px;
            min-width: 22px;
            border-radius: {pill_rad}px;
        }}
        button.pk-eject-btn:hover {{
            background-color: rgba(239, 68, 68, 0.22);
            color: #f87171;
        }}
        .pk-drop-hover {{
            border: 1px dashed {c['accent']};
            background-color: rgba({ar}, {ag}, {ab}, 0.16);
        }}
        .pk-mode-badge {{
            color: {c['accent']};
            background-color: rgba({ar}, {ag}, {ab}, 0.12);
            border: none;
            border-radius: {pill_rad}px;
            padding: 1px 6px;
            font-size: 8.5px;
            font-weight: bold;
            letter-spacing: 0.5px;
        }}
        .pk-props-dialog {{
            background-color: rgba({r}, {gr}, {b}, {max(0.86, opacity):.2f});
            color: {c['fg']};
            border: 1px solid rgba({ar}, {ag}, {ab}, 0.22);
            border-radius: {card_rad}px;
        }}
        .pk-props-content {{
            padding: 12px 14px;
        }}
        button.pk-sel-check {{
            background-image: none;
            background-color: transparent;
            border: none;
            box-shadow: none;
            color: rgba({fr}, {fg_c}, {fb}, 0.45);
            padding: 0px 3px;
            min-width: 20px;
            min-height: 20px;
            font-size: 12px;
        }}
        button.pk-sel-check:hover {{
            color: {c['accent']};
        }}
        button.pk-sel-check-active {{
            color: {c['accent']};
        }}
        """

    def reload_live_components(self) -> None:
        if self.dry_run:
            return
        if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") and shutil.which("hyprctl"):
            try:
                subprocess.run(
                    ["hyprctl", "reload"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=3,
                    check=False,
                )
                # Garder la surface compositeur opaque (1.00 / 0.96) pour que le TEXTE reste 100 % net :
                # seule l'alpha de fond CSS/Kitty/Wofi contrôle la transparence vitrée.
                subprocess.run(
                    [
                        "hyprctl",
                        "--batch",
                        "keyword decoration:active_opacity 1.00; "
                        "keyword decoration:inactive_opacity 0.96; "
                        "keyword decoration:blur:enabled 1; "
                        "keyword decoration:blur:size 6; "
                        "keyword decoration:blur:passes 2; "
                        f"keyword decoration:rounding {self.get_effective_window_rounding()}",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=3,
                    check=False,
                )
            except Exception:
                pass
        if shutil.which("pkill"):
            try:
                subprocess.run(
                    ["pkill", "-USR1", "-x", "kitty"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=2,
                    check=False,
                )
            except Exception:
                pass

    def export_system_configs(self, reload: bool = True) -> Dict[str, str]:
        """Synchronise Kitty, Wofi, Hyprland, Hyprlock, HUD et Zen Browser avec le thème actif."""
        theme = self.get_active_theme()
        opacity = self.get_opacity()
        c = theme["colors"]
        g = theme.get("geometry", {})
        r, gr, b = c["bg_rgb"]
        pr, pgr, pb = c["panel_rgb"]
        ar, ag, ab = _hex_to_rgb(c.get("accent", "#ffffff"), (255, 255, 255))
        sr, sg, sb = _hex_to_rgb(c.get("accent_secondary", "#71717a"), (113, 113, 122))
        radius = int(g.get("border_radius", 2))
        border_w = int(g.get("border_width", 1))
        font_family = str(g.get("font_family", "Monospace"))
        hex_bg = f"#{r:02x}{gr:02x}{b:02x}"
        hex_panel = f"#{pr:02x}{pgr:02x}{pb:02x}"

        # 1. Kitty Theme Config (16-color ANSI palette + socket remote control)
        login_shell = ""
        try:
            import pwd

            pw_shell = pwd.getpwuid(os.getuid()).pw_shell
            if pw_shell and Path(pw_shell).is_file():
                login_shell = pw_shell
        except Exception:
            login_shell = ""
        shell_line = f"shell                  {login_shell}\n" if login_shell else ""
        kitty_dir = self.export_root / "overlay-os" / "kitty"
        kitty_dir.mkdir(parents=True, exist_ok=True)
        kitty_conf = kitty_dir / "kitty.conf"
        kitty_content = f"""# Project_K — Généré automatiquement ({theme['name']})
{shell_line}font_family            {font_family.lower()}
font_size              11.0
dynamic_background_opacity yes
background_opacity     {opacity:.2f}
background             {hex_bg}
foreground             {c['fg']}
cursor                 {c['accent']}
cursor_text_color      {hex_bg}
selection_background   {c['accent']}
selection_foreground   {hex_bg}
url_color              {c['accent_secondary']}
active_border_color    {c['accent']}
inactive_border_color  {c['accent_secondary']}
allow_remote_control   socket-only
allow_remote_control   yes
listen_on              unix:/tmp/project_k_kitty
window_padding_width   10
remember_window_size   no
initial_window_width   104c
initial_window_height  30c
hide_window_decorations no
wayland_titlebar_color {hex_panel}
confirm_os_window_close 0
enable_audio_bell      no

# 16-color ANSI palette
color0  {hex_bg}
color1  {c['danger']}
color2  {c['mode_local']}
color3  {c['mode_cloud']}
color4  {c['accent_secondary']}
color5  {c['accent']}
color6  {c['mode_synced']}
color7  {c['fg_muted']}
color8  {hex_panel}
color9  {c['danger']}
color10 {c['mode_synced']}
color11 {c['accent']}
color12 {c['accent_secondary']}
color13 {c['accent']}
color14 {c['mode_cloud']}
color15 {c['fg']}
"""
        kitty_conf.write_text(kitty_content, encoding="utf-8")

        # 1b. Palette dynamique Zsh / Oh My Zsh (hors dict de retour)
        zsh_dir = self.export_root / "overlay-os" / "zsh"
        zsh_dir.mkdir(parents=True, exist_ok=True)
        zsh_vars_path = zsh_dir / "project_k-theme.zsh"
        theme_id_safe = str(theme.get("id", "monochrome-wireframe")).replace('"', "")
        theme_name_safe = str(theme.get("name", "Project_K")).replace('"', "")
        zsh_vars_content = f"""# Project_K — Palette Zsh / Oh My Zsh synchronisée ({theme_name_safe})
PK_THEME_ID="{theme_id_safe}"
PK_THEME_NAME="{theme_name_safe}"
PK_ZSH_BG="{hex_bg}"
PK_ZSH_PANEL="{hex_panel}"
PK_ZSH_FG="{c['fg']}"
PK_ZSH_MUTED="{c['fg_muted']}"
PK_ZSH_ACCENT="{c['accent']}"
PK_ZSH_ACCENT_SEC="{c['accent_secondary']}"
PK_ZSH_OK="{c['mode_local']}"
PK_ZSH_SYNC="{c['mode_synced']}"
PK_ZSH_CLOUD="{c['mode_cloud']}"
PK_ZSH_DANGER="{c['danger']}"
"""
        zsh_vars_path.write_text(zsh_vars_content, encoding="utf-8")

        # 2. Wofi CSS Config (compact, arrondi moderne, transparence synchronisée au slider OS)
        wofi_dir = self.export_root / "overlay-os" / "wofi"
        wofi_dir.mkdir(parents=True, exist_ok=True)
        wofi_css = wofi_dir / "style.css"
        input_alpha = max(0.18, min(0.92, opacity * 0.85))
        win_rad = max(12, radius + 6)
        inp_rad = max(8, radius + 4)
        entry_rad = max(7, radius + 3)
        sel_text_color = "#08080a" if (ar * 0.299 + ag * 0.587 + ab * 0.114) > 180 else c["fg"]
        wofi_content = f"""/* Project_K — Wofi Compact, Arrondi & Transparent ({theme['name']}) */
window {{
    margin: 0px;
    border: {border_w}px solid rgba({ar}, {ag}, {ab}, {max(0.16, min(0.38, opacity * 0.45)):.2f});
    border-radius: {win_rad}px;
    background-color: rgba({r}, {gr}, {b}, {opacity:.2f});
    font-family: {font_family.lower()};
    font-size: 12px;
    color: {c['fg']};
    box-shadow: none;
}}
#outer-box {{
    margin: 10px 11px;
    border: none;
    background-color: transparent;
}}
#inner-box {{
    margin: 0px;
    border: none;
    background-color: transparent;
}}
#scroll {{
    margin: 0px;
    border: none;
    background-color: transparent;
}}
#scroll scrollbar {{
    background-color: transparent;
    border: none;
}}
#scroll scrollbar slider {{
    min-width: 3px;
    border-radius: {radius}px;
    background-color: rgba({ar}, {ag}, {ab}, 0.35);
    border: none;
}}
#input {{
    margin: 0px 0px 7px 0px;
    padding: 7px 11px;
    border: {border_w}px solid rgba({ar}, {ag}, {ab}, 0.22);
    border-radius: {inp_rad}px;
    color: {c['fg']};
    background-image: none;
    background-color: rgba({pr}, {pgr}, {pb}, {input_alpha:.2f});
    box-shadow: none;
}}
#input:focus {{
    border: {border_w}px solid rgba({ar}, {ag}, {ab}, 0.52);
    background-image: none;
    background-color: rgba({pr}, {pgr}, {pb}, {min(0.95, input_alpha + 0.12):.2f});
    box-shadow: none;
    outline: none;
}}
#input image {{
    color: {c['fg_muted']};
    margin-right: 6px;
}}
#entry {{
    padding: 5px 10px;
    margin: 1px 0px;
    border: {border_w}px solid transparent;
    border-radius: {entry_rad}px;
    background-color: transparent;
    box-shadow: none;
    outline: none;
}}
#entry:selected {{
    background-image: none;
    background-color: rgba({ar}, {ag}, {ab}, 0.90);
    border: {border_w}px solid rgba({ar}, {ag}, {ab}, 0.95);
    border-radius: {entry_rad}px;
    color: {sel_text_color};
    box-shadow: none;
    outline: none;
}}
#img {{
    margin-right: 8px;
    border-radius: {radius}px;
    background-color: transparent;
}}
#text {{
    margin: 0px 4px;
    background-color: transparent;
    color: {c['fg']};
}}
#entry:selected #text,
#text:selected {{
    background-color: transparent;
    color: {sel_text_color};
    font-weight: bold;
}}
"""
        wofi_css.write_text(wofi_content, encoding="utf-8")

        # 3. Hyprland Theme Colors (surface compositeur OPAQUE 1.00/0.96 pour garder le texte 100 % net !)
        eff_rounding = self.get_effective_window_rounding(theme)
        hypr_dir = self.export_root / "overlay-os"
        hypr_dir.mkdir(parents=True, exist_ok=True)
        hypr_colors = hypr_dir / "hyprland-colors.conf"
        hypr_content = f"""# Project_K — Hyprland Colors ({theme['name']})
# pk_bg_opacity = {opacity:.2f}
general {{
    col.active_border = {c['hypr_active_border']}
    col.inactive_border = {c['hypr_inactive_border']}
    border_size = {border_w}
}}
decoration {{
    rounding = {eff_rounding}
    active_opacity = 1.00
    inactive_opacity = 0.96
}}
"""
        hypr_colors.write_text(hypr_content, encoding="utf-8")

        # Miroir live vers ~/.config uniquement hors dry-run et hors export_root temporaire (tests isolés)
        if not self.dry_run and not os.environ.get("PROJECT_K_EXPORT_ROOT"):
            home_cfg = Path.home() / ".config"
            mirrors = (
                (kitty_conf, kitty_content, home_cfg / "project_k" / "overlay-os" / "kitty" / "kitty.conf"),
                (kitty_conf, kitty_content, home_cfg / "kitty" / "kitty.conf"),
                (hypr_colors, hypr_content, home_cfg / "project_k" / "overlay-os" / "hyprland-colors.conf"),
                (hypr_colors, hypr_content, home_cfg / "hypr" / "hyprland-colors.conf"),
                (wofi_css, wofi_content, home_cfg / "project_k" / "overlay-os" / "wofi" / "style.css"),
                (wofi_css, wofi_content, home_cfg / "wofi" / "style.css"),
            )
            for src_p, content_str, dst_p in mirrors:
                try:
                    if not dst_p.parent.is_dir():
                        continue
                    if dst_p.resolve() == src_p.resolve():
                        continue
                    dst_p.write_text(content_str, encoding="utf-8")
                except OSError:
                    pass
            try:
                pk_overlay_dst = home_cfg / "project_k" / "overlay-os"
                zsh_live_dst = pk_overlay_dst / "zsh" / "project_k-theme.zsh"
                if pk_overlay_dst.is_dir() and zsh_live_dst.resolve() != zsh_vars_path.resolve():
                    zsh_live_dst.parent.mkdir(parents=True, exist_ok=True)
                    zsh_live_dst.write_text(zsh_vars_content, encoding="utf-8")
            except OSError:
                pass
            try:
                omz_theme_src = PROJECT_ROOT / "overlay-os" / "zsh" / "project_k.zsh-theme"
                omz_theme_dst = Path.home() / ".oh-my-zsh" / "custom" / "themes" / "project_k.zsh-theme"
                if omz_theme_src.is_file() and omz_theme_dst.parent.is_dir():
                    omz_theme_dst.write_text(omz_theme_src.read_text(encoding="utf-8"), encoding="utf-8")
            except OSError:
                pass

        # 3b. GTK3 global CSS pour dialogues natifs / filechooser (sans altérer les clés retournées)
        gtk_dir = self.export_root / "overlay-os" / "gtk-3.0"
        gtk_dir.mkdir(parents=True, exist_ok=True)
        gtk_css_path = gtk_dir / "gtk.css"
        gtk_css_content = f"""/* Project_K — GTK3 Dialogs & FileChooser ({theme['name']}) */
dialog,
dialog.background,
messagedialog,
messagedialog.background,
filechooser,
filechooser > box,
filechooserwidget {{
    background-color: rgba({r}, {gr}, {b}, {min(0.95, opacity + 0.08):.2f});
    color: {c['fg']};
    border-color: rgba({ar}, {ag}, {ab}, 0.36);
}}
filechooser .view,
filechooser stack,
filechooser stack.view,
filechooser box.view,
filechooser #pathbarbox,
filechooser #pathbarbox.view,
dialog .view,
dialog stack.view {{
    background-image: none;
    background-color: rgba({r}, {gr}, {b}, {min(0.96, opacity + 0.14):.2f});
    color: {c['fg']};
}}
filechooser scrolledwindow,
filechooser viewport,
filechooser paned,
filechooser placessidebar viewport {{
    background-image: none;
    background-color: transparent;
    color: {c['fg']};
}}
filechooser actionbar,
filechooser actionbar.background,
filechooser actionbar > revealer > box,
dialog actionbar,
dialog actionbar.background {{
    background-image: none;
    background-color: rgba({pr}, {pgr}, {pb}, 0.94);
    color: {c['fg']};
    border-top: 1px solid rgba({ar}, {ag}, {ab}, 0.20);
}}
filechooser searchbar,
filechooser searchbar > revealer > box,
filechooser infobar,
dialog infobar {{
    background-image: none;
    background-color: rgba({pr}, {pgr}, {pb}, 0.94);
    color: {c['fg']};
    border-color: rgba({ar}, {ag}, {ab}, 0.20);
}}
dialog notebook,
dialog notebook > stack,
dialog notebook > stack:not(:only-child) {{
    background-image: none;
    background-color: rgba({pr}, {pgr}, {pb}, 0.88);
    color: {c['fg']};
    border: none;
}}
dialog notebook > header {{
    background-image: none;
    background-color: rgba({pr}, {pgr}, {pb}, 0.94);
    border-bottom: 1px solid rgba({ar}, {ag}, {ab}, 0.20);
}}
dialog notebook > header > tabs > tab {{
    background-image: none;
    background-color: transparent;
    color: {c['fg_muted']};
    border: none;
    padding: 5px 10px;
}}
dialog notebook > header > tabs > tab:checked {{
    color: {c['accent']};
    border-bottom: 2px solid {c['accent']};
}}
dialog list, dialog list row {{
    background-image: none;
    background-color: transparent;
    color: {c['fg']};
    border: none;
}}
dialog entry, dialog searchentry, dialog spinbutton,
filechooser entry, filechooser searchentry {{
    background-image: none;
    background-color: rgba(0, 0, 0, 0.34);
    color: {c['fg']};
    border: 1px solid rgba({ar}, {ag}, {ab}, 0.22);
    border-radius: {max(3, radius)}px;
    box-shadow: none;
}}
dialog textview, dialog textview text {{
    background-color: transparent;
    color: {c['fg']};
}}
dialog menu, dialog popover, dialog popover.background,
filechooser menu, filechooser popover, filechooser popover.background {{
    background-image: none;
    background-color: rgba({pr}, {pgr}, {pb}, 0.95);
    color: {c['fg']};
    border: 1px solid rgba({ar}, {ag}, {ab}, 0.24);
}}
dialog menuitem, dialog menuitem:hover,
filechooser menuitem, filechooser menuitem:hover {{
    background-image: none;
    color: {c['fg']};
}}
dialog menuitem:hover,
filechooser menuitem:hover {{
    background-color: rgba({ar}, {ag}, {ab}, 0.16);
    color: {c['accent']};
}}
dialog calendar, dialog calendar.view, dialog calendar.header {{
    background-image: none;
    background-color: rgba({pr}, {pgr}, {pb}, 0.92);
    color: {c['fg']};
}}
dialog button,
filechooser button,
filechooser pathbar button,
filechooser combobox button,
dialog combobox button {{
    background-image: none;
    background-color: rgba({ar}, {ag}, {ab}, 0.08);
    color: {c['fg']};
    border: 1px solid rgba({ar}, {ag}, {ab}, 0.20);
    border-radius: {max(3, radius)}px;
    box-shadow: none;
}}
dialog button:hover,
filechooser button:hover,
filechooser pathbar button:checked,
filechooser combobox button:hover {{
    background-color: rgba({ar}, {ag}, {ab}, 0.18);
    border-color: rgba({ar}, {ag}, {ab}, 0.45);
    color: {c['accent']};
}}
dialog checkbutton check,
filechooser checkbutton check,
dialog radiobutton radio,
filechooser radiobutton radio {{
    background-image: none;
    background-color: rgba(0, 0, 0, 0.40);
    border: 1px solid rgba({ar}, {ag}, {ab}, 0.35);
    color: {c['accent']};
}}
dialog checkbutton check:checked,
filechooser checkbutton check:checked,
dialog radiobutton radio:checked,
filechooser radiobutton radio:checked {{
    background-color: rgba({ar}, {ag}, {ab}, 0.28);
    border-color: {c['accent']};
}}
filechooser headerbar,
dialog headerbar {{
    background-image: none;
    background-color: rgba({pr}, {pgr}, {pb}, 0.94);
    color: {c['fg']};
    border-bottom: 1px solid rgba({ar}, {ag}, {ab}, 0.35);
    min-height: 30px;
    padding: 2px 8px;
}}
filechooser .sidebar,
filechooser placessidebar,
filechooser placessidebar list {{
    background-color: rgba({pr}, {pgr}, {pb}, 0.80);
    color: {c['fg']};
    border-right: 1px solid rgba({ar}, {ag}, {ab}, 0.18);
}}
filechooser treeview,
filechooser treeview.view,
filechooser treeview.view:backdrop,
filechooser list {{
    background-color: transparent;
    color: {c['fg']};
}}
filechooser treeview.view header button,
filechooser treeview header button {{
    background-image: none;
    background-color: rgba({pr}, {pgr}, {pb}, 0.92);
    color: {c['fg_muted']};
    border: none;
    border-bottom: 1px solid rgba({ar}, {ag}, {ab}, 0.20);
    border-right: 1px solid rgba({ar}, {ag}, {ab}, 0.12);
    box-shadow: none;
}}
filechooser treeview:selected,
filechooser list row:selected,
filechooser placessidebar row:selected {{
    background-color: rgba({ar}, {ag}, {ab}, 0.24);
    color: {c['accent']};
}}
filechooser button.suggested-action,
dialog button.suggested-action {{
    background-image: none;
    background-color: rgba({ar}, {ag}, {ab}, 0.28);
    border: 1px solid {c['accent']};
    color: {c['fg']};
    border-radius: {max(3, radius)}px;
}}
dialog scrollbar slider,
filechooser scrollbar slider {{
    min-width: 3px;
    min-height: 3px;
    border-radius: 2px;
    background-color: rgba({ar}, {ag}, {ab}, 0.34);
}}
"""
        gtk_css_path.write_text(gtk_css_content, encoding="utf-8")
        if not self.dry_run and not os.environ.get("PROJECT_K_EXPORT_ROOT"):
            home_cfg = Path.home() / ".config"
            for dst_p in (
                home_cfg / "gtk-3.0" / "gtk.css",
                home_cfg / "project_k" / "overlay-os" / "gtk-3.0" / "gtk.css",
            ):
                try:
                    if not dst_p.parent.is_dir():
                        continue
                    if dst_p.resolve() == gtk_css_path.resolve():
                        continue
                    dst_p.write_text(gtk_css_content, encoding="utf-8")
                except OSError:
                    pass
            try:
                ensure_valid_gtk_dark_settings(home_cfg / "gtk-3.0" / "settings.ini")
            except OSError:
                pass

        # 4. Hyprlock Theme Colors
        lock_dir = self.export_root / "overlay-os" / "lock"
        lock_dir.mkdir(parents=True, exist_ok=True)
        hyprlock_colors = lock_dir / "hyprlock-colors.conf"
        fr, fgr, fb = _hex_to_rgb(c.get("fg", "#f4f4f5"), (244, 244, 245))
        mr, mgr, mb = _hex_to_rgb(c.get("fg_muted", "#a1a1aa"), (161, 161, 170))
        dr, dg, db = _hex_to_rgb(c.get("danger", "#ef4444"), (239, 68, 68))
        hyprlock_content = f"""# Project_K — Hyprlock Colors ({theme['name']})
$pk_bg = rgb({r}, {gr}, {b})
$pk_bg_veil = rgba({r}, {gr}, {b}, 0.80)
$pk_panel = rgb({pr}, {pgr}, {pb})
$pk_card_bg = rgba({pr}, {pgr}, {pb}, 0.74)
$pk_card_border = rgba({ar}, {ag}, {ab}, 0.44)
$pk_hairline = rgba({ar}, {ag}, {ab}, 0.22)
$pk_input_bg = rgba({r}, {gr}, {b}, 0.86)
$pk_fg = rgb({fr}, {fgr}, {fb})
$pk_muted = rgb({mr}, {mgr}, {mb})
$pk_accent = rgb({ar}, {ag}, {ab})
$pk_min_color = rgba({ar}, {ag}, {ab}, 0.86)
$pk_accent_secondary = rgb({sr}, {sg}, {sb})
$pk_input_glass = rgba({r}, {gr}, {b}, 0.46)
$pk_corner = rgba({ar}, {ag}, {ab}, 0.34)
$pk_border = rgba({ar}, {ag}, {ab}, 0.55)
$pk_danger = rgb({dr}, {dg}, {db})
$pk_font = {font_family}
$pk_rounding = {eff_rounding}
"""
        hyprlock_colors.write_text(hyprlock_content, encoding="utf-8")

        # 5. Ephemeral HUD GTK CSS
        hud_dir = self.export_root / "overlay-os" / "hud"
        hud_dir.mkdir(parents=True, exist_ok=True)
        hud_css = hud_dir / "hud-theme.css"
        hud_content = f"""/* Project_K — HUD Ephemere ({theme['name']}) */
.pk-hud-root {{
    background-color: rgba({r}, {gr}, {b}, {max(0.44, min(0.84, opacity)):.2f});
    color: {c['fg']};
    border: {border_w}px solid {c['accent']};
    border-radius: {eff_rounding}px;
    font-family: {font_family.lower()};
}}
.pk-hud-card {{
    background-color: rgba({pr}, {pgr}, {pb}, {max(0.48, min(0.88, opacity + 0.06)):.2f});
    border: {border_w}px solid {c['border_subtle']};
    border-radius: {eff_rounding}px;
    padding: 8px 10px;
}}
.pk-hud-title {{
    color: {c['accent']};
    font-weight: bold;
}}
.pk-hud-muted {{
    color: {c['fg_muted']};
}}
.pk-hud-accent {{
    color: {c['accent']};
}}
.pk-hud-danger {{
    color: {c['danger']};
}}
button.pk-hud-btn {{
    background-image: none;
    background-color: rgba({pr}, {pgr}, {pb}, 0.65);
    color: {c['fg']};
    border: {border_w}px solid {c['border_subtle']};
    border-radius: {radius}px;
    padding: 4px 8px;
}}
button.pk-hud-btn:hover {{
    background-color: rgba({ar}, {ag}, {ab}, 0.14);
    border-color: {c['accent']};
    color: {c['accent']};
}}
entry.pk-hud-entry {{
    background-image: none;
    background-color: rgba({r}, {gr}, {b}, 0.72);
    color: {c['fg']};
    border: {border_w}px solid {c['border']};
    border-radius: {radius}px;
    padding: 4px 8px;
    caret-color: {c['accent']};
}}
entry.pk-hud-entry:focus {{
    border-color: {c['accent']};
}}
"""
        hud_css.write_text(hud_content, encoding="utf-8")

        # 6. Zen Browser CSS variables (all 9 --pk-* tokens)
        zen_dir = self.export_root / "zen-custom"
        zen_dir.mkdir(parents=True, exist_ok=True)
        zen_vars = zen_dir / "theme-vars.css"
        zen_content = f"""/* Project_K — Zen Browser Theme Sync ({theme['name']}) */
:root {{
    --pk-bg-rgba: rgba({r}, {gr}, {b}, {opacity:.2f});
    --pk-panel-rgba: rgba({pr}, {pgr}, {pb}, {min(0.96, opacity + 0.06):.2f});
    --pk-fg: {c['fg']};
    --pk-muted: {c['fg_muted']};
    --pk-accent: {c['accent']};
    --pk-accent-secondary: {c['accent_secondary']};
    --pk-border: {c['border']};
    --pk-danger: {c['danger']};
    --pk-radius: {radius}px;
}}
"""
        zen_vars.write_text(zen_content, encoding="utf-8")

        # 7. Zen Startpage dynamic data JS (sanitized: api_key omitted)
        startpage_dir = zen_dir / "startpage"
        startpage_dir.mkdir(parents=True, exist_ok=True)
        startpage_js = startpage_dir / "startpage-data.js"
        ai_cfg = dict(self.settings.get("ai") or {})
        sanitized_ai = {
            "provider": ai_cfg.get("provider", "gemini"),
            "model": ai_cfg.get("model", "gemini-helium"),
            "ollama_url": ai_cfg.get("ollama_url", "http://127.0.0.1:11434"),
            "openai_base_url": ai_cfg.get("openai_base_url", "https://api.openai.com/v1"),
            "require_confirmation_for_critical": bool(
                ai_cfg.get("require_confirmation_for_critical", True)
            ),
            "has_api_key": bool(ai_cfg.get("api_key")),
        }
        exported_compartments = []
        for comp in (self.settings.get("compartments") or []):
            raw_path = str(comp.get("path", ""))
            expanded = os.path.expanduser(raw_path) if raw_path else ""
            exported_compartments.append(
                {
                    "id": comp.get("id", ""),
                    "name": comp.get("name", ""),
                    "path": expanded,
                    "is_file": bool(comp.get("is_file", False)),
                    "default_mode": comp.get("default_mode", "local"),
                    "description": comp.get("description", ""),
                }
            )
        startpage_payload = {
            "theme": {
                "id": theme.get("id", "monochrome-wireframe"),
                "name": theme.get("name", "Monochrome / Wireframe"),
                "description": theme.get("description", ""),
                "opacity": opacity,
                "colors": c,
                "geometry": g,
            },
            "compartments": exported_compartments,
            "ai": sanitized_ai,
            "hud": copy.deepcopy(
                self.settings.get("hud") or default_settings_dict()["hud"]
            ),
        }
        startpage_content = (
            "// Project_K — Données dynamiques Startpage (généré automatiquement)\n"
            f"window.PROJECT_K_DATA = {json.dumps(startpage_payload, indent=2, ensure_ascii=False)};\n"
        )
        startpage_js.write_text(startpage_content, encoding="utf-8")

        # Sync theme-vars.css & startpage-data.js into registered browser profiles
        self.last_synced_profiles = []
        for raw_prof in (self.settings.get("deployed_browser_profiles") or []):
            if not raw_prof:
                continue
            prof_dir = Path(os.path.expanduser(str(raw_prof))).resolve()
            if prof_dir.exists() and prof_dir.is_dir():
                chrome_dir = prof_dir / "chrome"
                chrome_dir.mkdir(parents=True, exist_ok=True)
                (chrome_dir / "theme-vars.css").write_text(zen_content, encoding="utf-8")
                prof_startpage = chrome_dir / "startpage"
                prof_startpage.mkdir(parents=True, exist_ok=True)
                (prof_startpage / "startpage-data.js").write_text(
                    startpage_content, encoding="utf-8"
                )
                self.last_synced_profiles.append(str(prof_dir))

        # 5b. Fichier plat minimal pour le démon C unifié `pk-shelld` (clé hors dict de retour)
        round_mode = self.get_window_rounding_mode()
        eff_round = self.get_effective_window_rounding(theme)
        runtime_conf = self.export_root / "overlay-os" / "theme-runtime.conf"
        runtime_conf.parent.mkdir(parents=True, exist_ok=True)
        runtime_content = (
            f"bg_rgb = {r},{gr},{b}\n"
            f"panel_rgb = {pr},{pgr},{pb}\n"
            f"fg = {c['fg']}\n"
            f"fg_muted = {c['fg_muted']}\n"
            f"accent = {c['accent']}\n"
            f"accent_secondary = {c['accent_secondary']}\n"
            f"danger = {c['danger']}\n"
            f"opacity = {opacity:.2f}\n"
            f"border_radius = {radius}\n"
            f"window_rounding = {eff_round}\n"
            f"rounding_mode = {round_mode}\n"
        )
        runtime_conf.write_text(runtime_content, encoding="utf-8")

        if reload:
            self.reload_live_components()

        return {
            "kitty": str(kitty_conf),
            "wofi": str(wofi_css),
            "hyprland": str(hypr_colors),
            "hyprlock": str(hyprlock_colors),
            "hud": str(hud_css),
            "zen": str(zen_vars),
            "startpage": str(startpage_js),
        }
