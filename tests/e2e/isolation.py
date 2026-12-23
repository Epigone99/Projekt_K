#!/usr/bin/env python3
"""Strict host/cloud isolation harness, mock servers, and headless validators for Project_K E2E."""

from contextlib import contextmanager
import hashlib
import html5lib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple
import unittest
import zipfile

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("Vte", "2.91")
from gi.repository import Gdk, GLib, Gtk, Vte  # noqa: E402
import tinycss2  # noqa: E402


# Anchor real host and repository paths at module import time BEFORE any test alters HOME.
REPO_ROOT: Path = Path(__file__).resolve().parents[2]
REAL_HOME: Path = Path(os.environ.get("HOME") or Path.home()).resolve()
REAL_RCLONE_BIN: Optional[str] = shutil.which("rclone") or (
    str(REAL_HOME / ".local" / "bin" / "rclone")
    if (REAL_HOME / ".local" / "bin" / "rclone").exists()
    else None
)

SENSITIVE_ENV_VARS_TO_CLEAR = (
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "OPENAI_API_KEY",
    "HYPRLAND_INSTANCE_SIGNATURE",
)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _snapshot_tree(root: Path, ignore_pycache: bool = True) -> Dict[str, Any]:
    if not root.exists() and not root.is_symlink():
        return {"exists": False}
    if root.is_symlink():
        return {
            "exists": True,
            "type": "symlink",
            "target": os.readlink(root),
        }
    if root.is_file():
        st = root.lstat()
        return {
            "exists": True,
            "type": "file",
            "size": st.st_size,
            "mode": stat.S_IMODE(st.st_mode),
            "sha256": _sha256_file(root),
        }
    entries: Dict[str, Any] = {}
    for cur_root, dirnames, filenames in os.walk(root, followlinks=False):
        if ignore_pycache:
            dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
        else:
            dirnames.sort()
        filenames = sorted(filenames)
        rel_dir = Path(cur_root).relative_to(root)
        for d in dirnames:
            dp = Path(cur_root) / d
            rel = str(rel_dir / d) if str(rel_dir) != "." else d
            if dp.is_symlink():
                entries[rel] = {"type": "symlink", "target": os.readlink(dp)}
            else:
                entries[rel] = {"type": "dir"}
        for fn in filenames:
            if ignore_pycache and fn.endswith(".pyc"):
                continue
            fp = Path(cur_root) / fn
            rel = str(rel_dir / fn) if str(rel_dir) != "." else fn
            if fp.is_symlink():
                entries[rel] = {"type": "symlink", "target": os.readlink(fp)}
            else:
                st = fp.lstat()
                entries[rel] = {
                    "type": "file",
                    "size": st.st_size,
                    "mode": stat.S_IMODE(st.st_mode),
                    "sha256": _sha256_file(fp),
                }
    return {"exists": True, "type": "dir", "entries": entries}


def _snapshot_shallow(path: Path) -> Dict[str, Any]:
    if not path.exists() and not path.is_symlink():
        return {"exists": False}
    if path.is_symlink():
        return {"exists": True, "type": "symlink", "target": os.readlink(path)}
    if path.is_file():
        st = path.lstat()
        return {
            "exists": True,
            "type": "file",
            "size": st.st_size,
            "mtime_ns": st.st_mtime_ns,
            "sha256": _sha256_file(path),
        }
    st = path.lstat()
    try:
        children = sorted(p.name for p in path.iterdir())
    except OSError:
        children = []
    return {
        "exists": True,
        "type": "dir",
        "mtime_ns": st.st_mtime_ns,
        "children": children,
    }


class HostPollutionGuard:
    """Snapshots real host $HOME targets and repo tracked files to detect any pollution."""

    @classmethod
    def default_host_targets(cls) -> Dict[str, Path]:
        return {
            "host:.config/rclone/rclone.conf": REAL_HOME / ".config" / "rclone" / "rclone.conf",
            "host:.config/hypr": REAL_HOME / ".config" / "hypr",
            "host:.config/kitty": REAL_HOME / ".config" / "kitty",
            "host:.config/wofi": REAL_HOME / ".config" / "wofi",
            "host:.config/project_k": REAL_HOME / ".config" / "project_k",
            "host:GoogleDrive": REAL_HOME / "GoogleDrive",
            "host:Project_K_Data": REAL_HOME / "Project_K_Data",
            "host:.local/share/project_k": REAL_HOME / ".local" / "share" / "project_k",
            "host:.local/bin/pkctl": REAL_HOME / ".local" / "bin" / "pkctl",
            "host:.local/share/applications/project-k.desktop": (
                REAL_HOME / ".local" / "share" / "applications" / "project-k.desktop"
            ),
            "host:.var/app/app.zen_browser.zen/.zen": (
                REAL_HOME / ".var" / "app" / "app.zen_browser.zen" / ".zen"
            ),
            "host:.config/zen": REAL_HOME / ".config" / "zen",
            "host:snap/firefox": REAL_HOME / "snap" / "firefox",
            "host:.mozilla/firefox": REAL_HOME / ".mozilla" / "firefox",
        }

    @classmethod
    def default_repo_targets(cls) -> Dict[str, Path]:
        return {
            "repo:config": REPO_ROOT / "config",
            "repo:overlay-os": REPO_ROOT / "overlay-os",
            "repo:zen-custom": REPO_ROOT / "zen-custom",
            "repo:app": REPO_ROOT / "app",
            "repo:pkctl": REPO_ROOT / "pkctl",
            "repo:install.sh": REPO_ROOT / "install.sh",
        }

    @classmethod
    def snapshot(cls, extra_paths: Optional[Dict[str, Path]] = None) -> Dict[str, Any]:
        snap: Dict[str, Any] = {}
        for key, path in cls.default_host_targets().items():
            if key in {"host:.local/share/project_k"}:
                snap[key] = _snapshot_tree(path)
            else:
                snap[key] = _snapshot_shallow(path)
        for key, path in cls.default_repo_targets().items():
            snap[key] = _snapshot_tree(path, ignore_pycache=True)
        if extra_paths:
            for key, path in extra_paths.items():
                snap[key] = _snapshot_tree(path, ignore_pycache=True)
        return snap

    @classmethod
    def diff_snapshots(cls, before: Dict[str, Any], after: Dict[str, Any]) -> List[str]:
        diffs: List[str] = []
        all_keys = sorted(set(before.keys()) | set(after.keys()))
        for key in all_keys:
            b = before.get(key)
            a = after.get(key)
            if b != a:
                diffs.append(f"{key} changed:\n  before={b}\n  after={a}")
        return diffs

    @classmethod
    def assert_no_host_pollution(
        cls,
        before: Dict[str, Any],
        after: Optional[Dict[str, Any]] = None,
        context: str = "",
        extra_paths: Optional[Dict[str, Path]] = None,
    ) -> None:
        current = after if after is not None else cls.snapshot(extra_paths=extra_paths)
        diffs = cls.diff_snapshots(before, current)
        if diffs:
            header = f"Host/repo pollution detected"
            if context:
                header += f" ({context})"
            raise AssertionError(header + ":\n" + "\n".join(diffs))


class IsolatedProjectKEnv:
    """Ephemeral isolated filesystem and environment context for Project_K E2E tests."""

    def __init__(
        self,
        seed_export_templates: bool = True,
        copy_themes: bool = True,
        seed_compartments: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        self.seed_export_templates = seed_export_templates
        self.copy_themes = copy_themes
        self.seed_compartments = seed_compartments
        self._tmpdir: Optional[tempfile.TemporaryDirectory[str]] = None
        self._prev_env: Dict[str, Optional[str]] = {}
        self.root: Path = Path()
        self.home: Path = Path()
        self.xdg_config_home: Path = Path()
        self.xdg_data_home: Path = Path()
        self.xdg_cache_home: Path = Path()
        self.config_dir: Path = Path()
        self.config_path: Path = Path()
        self.state_path: Path = Path()
        self.themes_dir: Path = Path()
        self.export_root: Path = Path()
        self.vault_dir: Path = Path()
        self.gdrive_dir: Path = Path()
        self.compartments_root: Path = Path()
        self.rclone_remote_root: Path = Path()
        self.rclone_remote_dir: Path = Path()
        self.rclone_conf: Path = Path()
        self.bin_dir: Path = Path()
        self.env_vars: Dict[str, str] = {}

    def __enter__(self) -> "IsolatedProjectKEnv":
        self._tmpdir = tempfile.TemporaryDirectory(prefix="pk_e2e_")
        self.root = Path(self._tmpdir.name).resolve()
        self.home = self.root / "home"
        self.xdg_config_home = self.home / ".config"
        self.xdg_data_home = self.home / ".local" / "share"
        self.xdg_cache_home = self.home / ".cache"
        self.config_dir = self.root / "config"
        self.config_path = self.config_dir / "settings.json"
        self.state_path = self.config_dir / "storage_state.json"
        self.themes_dir = self.config_dir / "themes"
        self.export_root = self.root / "export_root"
        self.vault_dir = self.root / "vault"
        self.gdrive_dir = self.root / "gdrive"
        self.compartments_root = self.root / "compartments"
        self.rclone_remote_root = self.root / "rclone_remote_root"
        self.rclone_remote_dir = self.rclone_remote_root / "gdrive"
        self.rclone_conf = self.root / "rclone.conf"
        self.bin_dir = self.root / "bin"

        for d in (
            self.home,
            self.xdg_config_home / "rclone",
            self.home / ".local" / "bin",
            self.xdg_data_home,
            self.xdg_cache_home,
            self.config_dir,
            self.themes_dir,
            self.export_root,
            self.vault_dir,
            self.gdrive_dir,
            self.compartments_root,
            self.rclone_remote_dir,
            self.bin_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)

        # Symlink host rclone into isolated HOME/.local/bin/rclone if available
        rclone_bin_for_settings = "~/.local/bin/rclone"
        if REAL_RCLONE_BIN and Path(REAL_RCLONE_BIN).exists():
            iso_rclone = self.home / ".local" / "bin" / "rclone"
            if not iso_rclone.exists():
                os.symlink(REAL_RCLONE_BIN, iso_rclone)
            rclone_bin_for_settings = str(iso_rclone)

        rclone_conf_text = (
            "[gdrive]\n"
            "type = alias\n"
            f"remote = {self.rclone_remote_dir}\n"
        )
        self.rclone_conf.write_text(rclone_conf_text, encoding="utf-8")
        (self.xdg_config_home / "rclone" / "rclone.conf").write_text(
            rclone_conf_text, encoding="utf-8"
        )

        if self.copy_themes:
            repo_themes = REPO_ROOT / "config" / "themes"
            if repo_themes.exists():
                for tf in repo_themes.glob("*.json"):
                    shutil.copy2(tf, self.themes_dir / tf.name)

        if self.seed_export_templates:
            repo_sp = REPO_ROOT / "zen-custom" / "startpage"
            exp_sp = self.export_root / "zen-custom" / "startpage"
            exp_sp.mkdir(parents=True, exist_ok=True)
            if (repo_sp / "index.html").exists():
                shutil.copy2(repo_sp / "index.html", exp_sp / "index.html")

        default_compartments = (
            self.seed_compartments
            if self.seed_compartments is not None
            else [
                {
                    "id": "workspace",
                    "name": "workspace",
                    "path": str(self.compartments_root),
                    "is_file": False,
                    "default_mode": "local",
                    "description": "Isolated E2E workspace",
                }
            ]
        )

        initial_settings = {
            "active_theme": "monochrome-wireframe",
            "window_opacity": 0.84,
            "show_hidden_files": False,
            "compartments_root": str(self.compartments_root),
            "file_openers": {
                "default_text": "builtin",
                "default_other": "xdg-open",
                "extensions": {},
                "files": {},
            },
            "cloud_backend": {
                "type": "hybrid_rclone",
                "rclone_bin": rclone_bin_for_settings,
                "rclone_remote": "gdrive",
                "gdrive_mount_dir": str(self.gdrive_dir),
                "remote_vault_dir": "Project_K_Vault",
                "fallback_vault_dir": str(self.vault_dir),
                "encryption_enabled": True,
                "server_host": "",
            },
            "ai": {
                "provider": "gemini",
                "model": "gemini-helium",
                "api_key": "",
                "ollama_url": "http://127.0.0.1:11434",
                "openai_base_url": "https://api.openai.com/v1",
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
            "compartments": default_compartments,
            "hpaned_position": 175,
            "vpaned_position": 420,
        }
        self.write_settings(initial_settings)

        initial_state = {
            "files": {},
            "master_salt": None,
            "master_verifier": None,
            "last_sync": None,
            "pending_confirmations": {},
        }
        self.write_state(initial_state)

        self.env_vars = {
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.xdg_config_home),
            "XDG_DATA_HOME": str(self.xdg_data_home),
            "XDG_CACHE_HOME": str(self.xdg_cache_home),
            "PROJECT_K_CONFIG_PATH": str(self.config_path),
            "PROJECT_K_STATE_PATH": str(self.state_path),
            "PROJECT_K_THEMES_DIR": str(self.themes_dir),
            "PROJECT_K_EXPORT_ROOT": str(self.export_root),
            "PROJECT_K_VAULT_DIR": str(self.vault_dir),
            "PROJECT_K_GDRIVE_DIR": str(self.gdrive_dir),
            "PROJECT_K_COMPARTMENTS_ROOT": str(self.compartments_root),
            "RCLONE_CONFIG": str(self.rclone_conf),
            "PROJECT_K_SKIP_FUSERMOUNT": "1",
            "PROJECT_K_DRY_RUN": "1",
        }

        keys_to_track = list(self.env_vars.keys()) + list(SENSITIVE_ENV_VARS_TO_CLEAR)
        for key in keys_to_track:
            self._prev_env[key] = os.environ.get(key)
        for key in SENSITIVE_ENV_VARS_TO_CLEAR:
            os.environ.pop(key, None)
        for key, val in self.env_vars.items():
            os.environ[key] = val

        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        for key, prev in self._prev_env.items():
            if prev is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = prev
        self._prev_env.clear()
        if self._tmpdir is not None:
            # Restore permissions inside tmpdir in case a test tested chmod 0555
            for cur_root, dirnames, filenames in os.walk(self.root, topdown=False):
                for fn in filenames:
                    fp = Path(cur_root) / fn
                    if not fp.is_symlink():
                        try:
                            os.chmod(fp, 0o644)
                        except OSError:
                            pass
                for d in dirnames:
                    dp = Path(cur_root) / d
                    if not dp.is_symlink():
                        try:
                            os.chmod(dp, 0o755)
                        except OSError:
                            pass
            self._tmpdir.cleanup()
            self._tmpdir = None

    def subprocess_env(
        self,
        extra: Optional[Dict[str, Optional[str]]] = None,
        clear_display: bool = False,
    ) -> Dict[str, str]:
        env = os.environ.copy()
        for key in SENSITIVE_ENV_VARS_TO_CLEAR:
            env.pop(key, None)
        env.update(self.env_vars)
        if clear_display:
            env.pop("DISPLAY", None)
            env.pop("WAYLAND_DISPLAY", None)
        if extra:
            for k, v in extra.items():
                if v is None:
                    env.pop(k, None)
                else:
                    env[k] = v
        return env

    def run_pkctl(
        self,
        *args: str,
        timeout: int = 15,
        env_extra: Optional[Dict[str, Optional[str]]] = None,
        pkctl_path: Optional[Path] = None,
    ) -> subprocess.CompletedProcess:
        cmd = [str(pkctl_path or (REPO_ROOT / "pkctl")), *args]
        return subprocess.run(
            cmd,
            cwd=str(REPO_ROOT),
            env=self.subprocess_env(env_extra),
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    def run_install(
        self,
        *args: str,
        timeout: int = 30,
        env_extra: Optional[Dict[str, Optional[str]]] = None,
        cwd: Optional[Path] = None,
    ) -> subprocess.CompletedProcess:
        cmd = ["bash", str(REPO_ROOT / "install.sh"), *args]
        return subprocess.run(
            cmd,
            cwd=str(cwd or REPO_ROOT),
            env=self.subprocess_env(env_extra),
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    def create_executable_stub(
        self,
        name: str,
        log_file: Optional[Path] = None,
        exit_code: int = 0,
        stdout_text: str = "",
        stderr_text: str = "",
        extra_body: str = "",
        target_dir: Optional[Path] = None,
    ) -> Path:
        out_dir = target_dir or self.bin_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        stub = out_dir / name
        log_line = ""
        if log_file is not None:
            log_line = (
                f"printf '%s\\n' \"$*\" >> {json.dumps(str(log_file))}\n"
            )
        out_line = (
            f"printf '%s\\n' {json.dumps(stdout_text)}\n" if stdout_text else ""
        )
        err_line = (
            f"printf '%s\\n' {json.dumps(stderr_text)} >&2\n" if stderr_text else ""
        )
        body = (
            "#!/usr/bin/env bash\n"
            f"{log_line}"
            f"{out_line}"
            f"{err_line}"
            f"{extra_body}\n"
            f"exit {int(exit_code)}\n"
        )
        stub.write_text(body, encoding="utf-8")
        os.chmod(stub, 0o755)
        return stub

    def create_synthetic_zen_profile(
        self, kind: str = "flatpak", name: str = "e2e-zen.default"
    ) -> Path:
        if kind == "flatpak":
            base = self.home / ".var" / "app" / "app.zen_browser.zen" / ".zen"
        elif kind == "native":
            base = self.home / ".zen"
        else:
            raise ValueError(f"Unknown zen profile kind: {kind}")
        base.mkdir(parents=True, exist_ok=True)
        prof_dir = base / name
        prof_dir.mkdir(parents=True, exist_ok=True)
        ini = (
            "[General]\nStartWithLastProfile=1\n\n"
            "[Profile0]\n"
            "Name=default\n"
            "IsRelative=1\n"
            f"Path={name}\n"
            "Default=1\n"
        )
        (base / "profiles.ini").write_text(ini, encoding="utf-8")
        return prof_dir

    def create_synthetic_firefox_profile(
        self, kind: str = "native", name: str = "e2e-ff.default-release"
    ) -> Path:
        if kind == "native":
            base = self.home / ".mozilla" / "firefox"
        elif kind == "snap":
            base = self.home / "snap" / "firefox" / "common" / ".mozilla" / "firefox"
        elif kind == "flatpak":
            base = (
                self.home
                / ".var"
                / "app"
                / "org.mozilla.firefox"
                / ".mozilla"
                / "firefox"
            )
        else:
            raise ValueError(f"Unknown firefox profile kind: {kind}")
        base.mkdir(parents=True, exist_ok=True)
        prof_dir = base / name
        prof_dir.mkdir(parents=True, exist_ok=True)
        ini = (
            "[General]\nStartWithLastProfile=1\n\n"
            "[Profile0]\n"
            "Name=default-release\n"
            "IsRelative=1\n"
            f"Path={name}\n"
            "Default=1\n"
        )
        (base / "profiles.ini").write_text(ini, encoding="utf-8")
        return prof_dir

    def seed_ublock_xpi(self, dest_dir: Optional[Path] = None) -> Path:
        target_dir = dest_dir or (self.xdg_cache_home / "project_k")
        target_dir.mkdir(parents=True, exist_ok=True)
        xpi_path = target_dir / "uBlock0@raymondhill.net.xpi"
        manifest = {
            "manifest_version": 2,
            "name": "uBlock Origin",
            "version": "1.60.0",
            "browser_specific_settings": {
                "gecko": {"id": "uBlock0@raymondhill.net"}
            },
        }
        with zipfile.ZipFile(xpi_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("manifest.json", json.dumps(manifest, indent=2))
        return xpi_path

    def read_settings(self) -> Dict[str, Any]:
        return json.loads(self.config_path.read_text(encoding="utf-8"))

    def write_settings(self, data: Dict[str, Any]) -> None:
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        self.config_path.write_text(
            json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8"
        )

    def read_state(self) -> Dict[str, Any]:
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def write_state(self, data: Dict[str, Any]) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(
            json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8"
        )


class IsolatedProjectKTestCase(unittest.TestCase):
    """Base TestCase enforcing per-test temp isolation and HostPollutionGuard."""

    env: IsolatedProjectKEnv

    def setUp(self) -> None:
        super().setUp()
        self._pollution_before = HostPollutionGuard.snapshot()
        self.env = IsolatedProjectKEnv()
        self.env.__enter__()
        self.addCleanup(self._cleanup_env_and_assert_host)

    def _cleanup_env_and_assert_host(self) -> None:
        self.env.__exit__(None, None, None)
        HostPollutionGuard.assert_no_host_pollution(
            self._pollution_before, context=self.id()
        )


class LocalAIMockServer:
    """Loopback HTTP mock server supporting Ollama, OpenAI, and Gemini endpoints."""

    def __init__(self, reply: str = "MOCK_AI_REPLY") -> None:
        self.reply: str = reply
        self.status_code: int = 200
        self.delay_seconds: float = 0.0
        self.recorded_requests: List[Dict[str, Any]] = []
        self._lock = threading.Lock()
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    def set_reply(self, text: str) -> None:
        with self._lock:
            self.reply = text

    def set_status(self, code: int) -> None:
        with self._lock:
            self.status_code = int(code)

    def set_delay(self, seconds: float) -> None:
        with self._lock:
            self.delay_seconds = float(seconds)

    def __enter__(self) -> "LocalAIMockServer":
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _handle_req(self, method: str) -> None:
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw_body = self.rfile.read(length) if length > 0 else b""
                json_body: Any = None
                if raw_body:
                    try:
                        json_body = json.loads(raw_body.decode("utf-8"))
                    except ValueError:
                        json_body = raw_body.decode("utf-8", errors="replace")

                with outer._lock:
                    outer.recorded_requests.append(
                        {
                            "method": method,
                            "path": self.path,
                            "headers": {k.lower(): v for k, v in self.headers.items()},
                            "json_body": json_body,
                        }
                    )
                    reply = outer.reply
                    status = outer.status_code
                    delay = outer.delay_seconds

                if delay > 0:
                    time.sleep(delay)

                if status >= 400:
                    payload = {"error": {"message": f"Mock HTTP {status}", "code": status}}
                elif self.path.startswith("/api/tags"):
                    payload = {"models": [{"name": "llama3.2"}]}
                elif self.path.startswith("/api/generate"):
                    model = (json_body or {}).get("model", "llama3.2") if isinstance(json_body, dict) else "llama3.2"
                    payload = {"model": model, "response": reply, "done": True}
                elif self.path.startswith("/api/chat"):
                    model = (json_body or {}).get("model", "llama3.2") if isinstance(json_body, dict) else "llama3.2"
                    payload = {
                        "model": model,
                        "message": {"role": "assistant", "content": reply},
                        "done": True,
                    }
                elif "/v1/chat/completions" in self.path:
                    payload = {
                        "id": "chatcmpl-e2e",
                        "object": "chat.completion",
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": reply},
                                "finish_reason": "stop",
                            }
                        ],
                    }
                elif "/interactions" in self.path:
                    payload = {
                        "id": "int_e2e",
                        "status": "completed",
                        "steps": [
                            {
                                "type": "model_output",
                                "content": [{"type": "text", "text": reply}],
                            }
                        ],
                    }
                elif ":generateContent" in self.path or "/v1beta/" in self.path:
                    payload = {
                        "candidates": [
                            {
                                "content": {
                                    "parts": [{"text": reply}],
                                    "role": "model",
                                },
                                "finishReason": "STOP",
                            }
                        ]
                    }
                else:
                    payload = {"reply": reply, "ok": True}

                body_bytes = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body_bytes)))
                self.end_headers()
                self.wfile.write(body_bytes)

            def do_GET(self) -> None:
                self._handle_req("GET")

            def do_POST(self) -> None:
                self._handle_req("POST")

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None

    @property
    def port(self) -> int:
        if self._server is None:
            raise RuntimeError("LocalAIMockServer is not running")
        return int(self._server.server_address[1])

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def openai_base_url(self) -> str:
        return f"{self.base_url}/v1"


class HeadlessGtkHelper:
    """Non-blocking GTK3/Cairo/VTE verification helpers without xvfb-run or Gtk.main()."""

    @staticmethod
    @contextmanager
    def without_blocking_mainloop() -> Iterator[None]:
        orig_main = Gtk.main
        orig_quit = Gtk.main_quit
        Gtk.main = lambda: None  # type: ignore[assignment]
        Gtk.main_quit = lambda *a, **kw: None  # type: ignore[assignment]
        try:
            yield
        finally:
            Gtk.main = orig_main  # type: ignore[assignment]
            Gtk.main_quit = orig_quit  # type: ignore[assignment]

    @staticmethod
    def pump_events(max_iters: int = 50) -> int:
        ctx = GLib.MainContext.default()
        count = 0
        while count < max_iters and ctx.pending():
            ctx.iteration(False)
            count += 1
        return count

    @classmethod
    @contextmanager
    def headless_window(
        cls,
        factory: Callable[..., Gtk.Window],
        *args: Any,
        patch_vte_spawn: bool = False,
        max_iters: int = 50,
        **kwargs: Any,
    ) -> Iterator[Gtk.Window]:
        orig_spawn = Vte.Terminal.spawn_sync
        if patch_vte_spawn:
            def _fake_spawn(self_term: Any, *s_args: Any, **s_kwargs: Any) -> Tuple[bool, int]:
                return True, 0

            Vte.Terminal.spawn_sync = _fake_spawn  # type: ignore[method-assign]
        win: Optional[Gtk.Window] = None
        try:
            with cls.without_blocking_mainloop():
                win = factory(*args, **kwargs)
                cls.pump_events(max_iters=max_iters)
                yield win
        finally:
            if patch_vte_spawn:
                Vte.Terminal.spawn_sync = orig_spawn  # type: ignore[method-assign]
            if win is not None:
                try:
                    win.destroy()
                except Exception:
                    pass
                cls.pump_events(max_iters=max_iters)

    @staticmethod
    def render_to_cairo_surface(
        draw_fn: Callable[[cairo.Context], Any],
        width: int = 320,
        height: int = 200,
    ) -> cairo.ImageSurface:
        surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, height)
        cr = cairo.Context(surface)
        draw_fn(cr)
        surface.flush()
        return surface

    @staticmethod
    def validate_gtk_css(css_text: str) -> List[str]:
        errors: List[str] = []
        provider = Gtk.CssProvider()

        def _on_error(_prov: Gtk.CssProvider, section: Any, err: Any) -> None:
            errors.append(str(err))

        handler_id = provider.connect("parsing-error", _on_error)
        try:
            try:
                provider.load_from_data(css_text.encode("utf-8"))
            except GLib.Error as exc:
                errors.append(str(exc))
        finally:
            provider.disconnect(handler_id)
        return errors

    @staticmethod
    def iter_widgets(root: Gtk.Widget) -> List[Gtk.Widget]:
        found: List[Gtk.Widget] = []
        stack: List[Gtk.Widget] = [root]
        while stack:
            w = stack.pop(0)
            found.append(w)
            if isinstance(w, Gtk.Container):
                try:
                    stack.extend(w.get_children())
                except Exception:
                    pass
        return found


class StaticValidators:
    """Host-verified static/syntax validators (tinycss2, html5lib, node, bash -n)."""

    @staticmethod
    def _read_input(text_or_path: Any) -> str:
        if isinstance(text_or_path, Path):
            return text_or_path.read_text(encoding="utf-8")
        return str(text_or_path)

    @classmethod
    def parse_css(cls, text_or_path: Any) -> Tuple[List[Any], List[str]]:
        css = cls._read_input(text_or_path)
        nodes = tinycss2.parse_stylesheet(css, skip_comments=True, skip_whitespace=True)
        errors = [
            f"line {n.source_line}:{n.source_column} {n.message}"
            for n in nodes
            if getattr(n, "type", None) == "error"
        ]
        return nodes, errors

    @classmethod
    def parse_html(cls, text_or_path: Any) -> Tuple[Any, List[str]]:
        html = cls._read_input(text_or_path)
        parser = html5lib.HTMLParser(strict=True)
        errors: List[str] = []
        doc = None
        try:
            doc = parser.parse(html)
        except Exception as exc:
            errors.append(str(exc))
        return doc, errors

    @staticmethod
    def validate_js_syntax(js_text: str, prelude: str = "") -> Tuple[bool, str]:
        combined = f"{prelude}\n{js_text}" if prelude else js_text
        script = f"""
const vm = require('vm');
const code = {json.dumps(combined)};
new vm.Script(code, {{ filename: 'e2e_check.js' }});
"""
        proc = subprocess.run(
            ["node", "-e", script],
            capture_output=True,
            text=True,
            timeout=10,
        )
        return proc.returncode == 0, (proc.stderr or proc.stdout).strip()

    @staticmethod
    def eval_user_js(path: Path) -> Tuple[bool, Dict[str, Any], List[Tuple[str, Any]], str]:
        js_code = path.read_text(encoding="utf-8")
        runner = f"""
const vm = require('vm');
const prefs = {{}};
const calls = [];
function user_pref(k, v) {{
    prefs[k] = v;
    calls.push([k, v, v === null ? 'null' : typeof v]);
}}
vm.runInNewContext({json.dumps(js_code)}, {{ user_pref }});
console.log(JSON.stringify({{ prefs, calls }}));
"""
        proc = subprocess.run(
            ["node", "-e", runner],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode != 0:
            return False, {}, [], (proc.stderr or proc.stdout).strip()
        data = json.loads(proc.stdout)
        return True, data["prefs"], data["calls"], ""

    @staticmethod
    def validate_bash_syntax(path: Path) -> Tuple[bool, str]:
        proc = subprocess.run(
            ["bash", "-n", str(path)],
            capture_output=True,
            text=True,
            timeout=10,
        )
        return proc.returncode == 0, (proc.stderr or proc.stdout).strip()
