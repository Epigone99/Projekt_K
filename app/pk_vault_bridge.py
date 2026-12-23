#!/usr/bin/env python3
"""
Project_K — Pont Native Messaging Firefox / Zen Browser pour Vault (`app/pk_vault_bridge.py`).

Architecture :
  1. `VaultIPCServer` (tournant dans `app/pk_vault.py`) écoute sur une socket UNIX locale
     propriétaire uniquement (`chmod 0600`, vérification `SO_PEERCRED` UID).
  2. Ce script sert aussi d'hôte Native Messaging Firefox / Zen (`stdio` JSON préfixé 4 octets LE)
     qui relaie les requêtes de l'extension (`app/vault-extension/`) vers `pk_vault.py`.
  3. Match sécurisé par domaine/URL et par nom d'utilisateur (`username`) :
     - `query` renvoie la liste des comptes correspondants (sans mots de passe).
     - `get_password` renvoie le mot de passe d'une entrée précise pour l'URL courante.
     - `lookup_by_username` renvoie le mot de passe correspondant exactement à `(url, username)`.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import select
import shutil
import socket
import struct
import sys
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple
import urllib.parse
import zipfile

EXTENSION_ID = "pk-vault@project-k.local"
NATIVE_HOST_NAME = "project_k_vault"
DEFAULT_HTTP_PORT = 47391


def default_bridge_token_path() -> Path:
    env_override = os.environ.get("PROJECT_K_VAULT_TOKEN_PATH", "").strip()
    if env_override:
        return Path(os.path.expanduser(env_override)).resolve()
    return Path.home() / ".config" / "project_k" / "vault_bridge_token"


def load_or_create_bridge_token(token_path: Optional[Path] = None) -> str:
    tpath = Path(token_path) if token_path is not None else default_bridge_token_path()
    try:
        if tpath.is_file():
            existing = tpath.read_text(encoding="utf-8").strip()
            if len(existing) >= 32:
                return existing
    except OSError:
        pass
    token = secrets.token_hex(32)
    tpath.parent.mkdir(parents=True, exist_ok=True)
    tpath.write_text(token + "\n", encoding="utf-8")
    try:
        os.chmod(tpath, 0o600)
    except OSError:
        pass
    return token


def default_socket_path() -> Path:
    env_override = os.environ.get("PROJECT_K_VAULT_SOCK", "").strip()
    if env_override:
        return Path(os.path.expanduser(env_override)).resolve()
    xdg = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if xdg:
        return Path(xdg) / "project_k" / "vault.sock"
    run_user = Path(f"/run/user/{os.getuid()}")
    if run_user.is_dir():
        return run_user / "project_k" / "vault.sock"
    return Path(f"/tmp/project_k_{os.getuid()}") / "vault.sock"


def extract_host(raw_url: str) -> str:
    text = (raw_url or "").strip()
    if not text:
        return ""
    if "://" not in text:
        text = "https://" + text
    try:
        parsed = urllib.parse.urlparse(text)
        host = (parsed.hostname or "").lower().strip(".")
    except Exception:
        return ""
    if host.startswith("www."):
        host = host[4:]
    return host


def _base_domain(host: str) -> str:
    parts = [p for p in host.split(".") if p]
    if len(parts) >= 2:
        return ".".join(parts[-2:])
    return host


def entry_stable_id(entry: Dict[str, str]) -> str:
    key = "\x1f".join(
        [
            str(entry.get("group", "")),
            str(entry.get("title", "")),
            str(entry.get("username", "")),
            str(entry.get("url", "")),
        ]
    )
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def _host_match_score(site_host: str, entry: Dict[str, str]) -> int:
    if not site_host:
        return 0
    entry_host = extract_host(entry.get("url", ""))
    site_base = _base_domain(site_host)

    if entry_host:
        if entry_host == site_host:
            return 100
        if site_host.endswith("." + entry_host) or entry_host.endswith("." + site_host):
            return 85
        if _base_domain(entry_host) == site_base and "." in site_base:
            return 70
        return 0

    # Repli : correspondance sur le titre si aucune URL n'est renseignée dans l'entrée
    title_low = (entry.get("title") or "").strip().lower()
    stem = site_base.split(".")[0] if site_base else ""
    if title_low and stem and (title_low == site_host or title_low == site_base or title_low == stem):
        return 50
    return 0


def match_entries_for_request(
    entries: List[Dict[str, str]],
    url: str,
    username: str = "",
) -> List[Tuple[int, Dict[str, str]]]:
    """Retourne les entrées correspondant au site (et filtrées/triées par username si fourni)."""
    site_host = extract_host(url)
    user_q = (username or "").strip().lower()
    scored: List[Tuple[int, Dict[str, str]]] = []

    for ent in entries:
        h_score = _host_match_score(site_host, ent)
        if site_host and h_score <= 0:
            continue
        ent_user = (ent.get("username") or "").strip().lower()
        u_bonus = 0
        if user_q:
            if ent_user == user_q:
                u_bonus = 60
            elif ent_user.startswith(user_q):
                u_bonus = 35
            elif user_q in ent_user:
                u_bonus = 20
            else:
                # Si l'utilisateur a saisi un username précis, on garde quand même les autres comptes
                # du même site mais avec un score plus faible (pour pouvoir choisir dans la liste).
                u_bonus = 0
        total = h_score + u_bonus
        if total > 0:
            scored.append((total, ent))

    scored.sort(key=lambda pair: (-pair[0], (pair[1].get("username") or "").lower(), (pair[1].get("title") or "").lower()))
    return scored


def handle_vault_rpc(
    req: Dict[str, Any],
    *,
    is_unlocked_fn: Callable[[], bool],
    get_entries_fn: Callable[[], List[Dict[str, str]]],
) -> Dict[str, Any]:
    """Traite une requête RPC provenant du pont Firefox / Zen."""
    action = str(req.get("action") or "status").strip().lower()

    if action in ("ping", "status"):
        unlocked = bool(is_unlocked_fn())
        entries = get_entries_fn() if unlocked else []
        return {
            "ok": True,
            "unlocked": unlocked,
            "entries_count": len(entries),
            "version": 1,
        }

    if not is_unlocked_fn():
        return {
            "ok": False,
            "locked": True,
            "error": "Coffre-fort verrouillé : déverrouillez Project_K Vault.",
        }

    entries = get_entries_fn()
    url = str(req.get("url") or "").strip()
    username = str(req.get("username") or "").strip()

    if action == "query":
        matches = match_entries_for_request(entries, url=url, username=username)
        out = []
        for score, ent in matches[:30]:
            out.append(
                {
                    "id": entry_stable_id(ent),
                    "title": ent.get("title", ""),
                    "username": ent.get("username", ""),
                    "url": ent.get("url", ""),
                    "group": ent.get("group", ""),
                    "score": score,
                    "exact_username": bool(username and (ent.get("username") or "").strip().lower() == username.lower()),
                }
            )
        return {"ok": True, "host": extract_host(url), "credentials": out}

    if action == "get_password":
        target_id = str(req.get("id") or "").strip()
        if not target_id:
            return {"ok": False, "error": "id requis"}
        matches = match_entries_for_request(entries, url=url, username="") if url else [(1, e) for e in entries]
        for _score, ent in matches:
            if entry_stable_id(ent) == target_id:
                return {
                    "ok": True,
                    "id": target_id,
                    "title": ent.get("title", ""),
                    "username": ent.get("username", ""),
                    "password": ent.get("password", ""),
                    "url": ent.get("url", ""),
                }
        return {"ok": False, "error": "entrée introuvable pour ce domaine"}

    if action == "lookup_by_username":
        matches = match_entries_for_request(entries, url=url, username=username)
        if not matches:
            return {"ok": False, "error": "aucun identifiant trouvé pour ce site"}
        if username:
            exact = [ent for _sc, ent in matches if (ent.get("username") or "").strip().lower() == username.lower()]
            if len(exact) == 1:
                ent = exact[0]
                return {
                    "ok": True,
                    "exact": True,
                    "credential": {
                        "id": entry_stable_id(ent),
                        "title": ent.get("title", ""),
                        "username": ent.get("username", ""),
                        "password": ent.get("password", ""),
                        "url": ent.get("url", ""),
                    },
                }
        if len(matches) == 1 and not username:
            ent = matches[0][1]
            return {
                "ok": True,
                "exact": True,
                "credential": {
                    "id": entry_stable_id(ent),
                    "title": ent.get("title", ""),
                    "username": ent.get("username", ""),
                    "password": ent.get("password", ""),
                    "url": ent.get("url", ""),
                },
            }
        # Plusieurs comptes possibles -> renvoyer les choix par username (sans exposer tous les mdp)
        return {
            "ok": True,
            "exact": False,
            "credentials": [
                {
                    "id": entry_stable_id(ent),
                    "title": ent.get("title", ""),
                    "username": ent.get("username", ""),
                    "url": ent.get("url", ""),
                    "group": ent.get("group", ""),
                }
                for _sc, ent in matches[:20]
            ],
        }

    return {"ok": False, "error": f"action inconnue: {action}"}


def zen_flatpak_dir() -> Optional[Path]:
    """Retourne le dossier `.zen` persistant de Zen Browser Flatpak s'il existe sur la machine."""
    cand = Path.home() / ".var" / "app" / "app.zen_browser.zen" / ".zen"
    return cand if cand.is_dir() else None


def zen_flatpak_socket_path() -> Optional[Path]:
    zdir = zen_flatpak_dir()
    return (zdir / "project_k_vault.sock") if zdir is not None else None


class VaultIPCServer:
    """Serveur de socket UNIX propriétaire-uniquement embarqué dans `pk_vault.py`.
    Écoute sur la socket principale (`$XDG_RUNTIME_DIR/project_k/vault.sock`) et,
    si Zen Browser Flatpak est présent, sur `~/.var/app/app.zen_browser.zen/.zen/project_k_vault.sock`
    (montée nativement en `$HOME/.zen/project_k_vault.sock` dans le sandbox Zen sans affaiblir le sandbox).
    """

    def __init__(
        self,
        is_unlocked_fn: Callable[[], bool],
        get_entries_fn: Callable[[], List[Dict[str, str]]],
        socket_path: Optional[Path] = None,
        extra_socket_paths: Optional[List[Path]] = None,
        http_port: Optional[int] = -1,
        http_token: Optional[str] = None,
    ) -> None:
        self.is_unlocked_fn = is_unlocked_fn
        self.get_entries_fn = get_entries_fn
        self.socket_path = Path(socket_path) if socket_path is not None else default_socket_path()
        if extra_socket_paths is not None:
            self.extra_socket_paths = [Path(p) for p in extra_socket_paths]
        elif socket_path is None:
            zsock = zen_flatpak_socket_path()
            self.extra_socket_paths = [zsock] if zsock is not None else []
        else:
            self.extra_socket_paths = []

        # En mode production (socket_path=None), active aussi le pont HTTP loopback authentifié
        # sur 127.0.0.1:47391 pour compatibilité immédiate Zen Flatpak / Firefox Snap.
        if http_port == -1:
            self._requested_http_port: Optional[int] = DEFAULT_HTTP_PORT if socket_path is None else None
        else:
            self._requested_http_port = http_port
        self.http_port: Optional[int] = None
        self.http_token: Optional[str] = http_token
        self._http_server: Optional[ThreadingHTTPServer] = None
        self._http_thread: Optional[threading.Thread] = None

        self._socks: List[Tuple[Path, socket.socket]] = []
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()

    def _bind_one(self, spath: Path) -> Optional[socket.socket]:
        try:
            spath.parent.mkdir(parents=True, exist_ok=True)
            if spath.parent.name == "project_k":
                try:
                    os.chmod(spath.parent, 0o700)
                except OSError:
                    pass
            if spath.exists():
                spath.unlink()
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(str(spath))
            os.chmod(spath, 0o600)
            srv.listen(8)
            srv.setblocking(False)
            return srv
        except Exception:
            return None

    def start(self) -> bool:
        try:
            primary = self._bind_one(self.socket_path)
            if primary is None:
                self.stop()
                return False
            self._socks = [(self.socket_path, primary)]
            for extra in self.extra_socket_paths:
                if extra == self.socket_path:
                    continue
                sock = self._bind_one(extra)
                if sock is not None:
                    self._socks.append((extra, sock))
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._serve_loop, name="pk-vault-ipc", daemon=True)
            self._thread.start()
            if self._requested_http_port is not None:
                self._start_http_bridge(self._requested_http_port)
            return True
        except Exception:
            self.stop()
            return False

    def _start_http_bridge(self, port: int) -> None:
        token = self.http_token or load_or_create_bridge_token()
        self.http_token = token
        parent = self

        class _VaultHTTPHandler(BaseHTTPRequestHandler):
            def log_message(self, _fmt: str, *_args: Any) -> None:
                return

            def _send_json(self, code: int, payload: Dict[str, Any]) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:  # noqa: N802
                if self.path != "/rpc":
                    self._send_json(404, {"ok": False, "error": "not found"})
                    return
                origin = (self.headers.get("Origin") or "").strip().lower()
                if origin.startswith("http://") or origin.startswith("https://"):
                    self._send_json(403, {"ok": False, "error": "web origin forbidden"})
                    return
                got_token = (self.headers.get("X-PK-Vault-Token") or "").strip()
                if not got_token or not hmac.compare_digest(got_token, token):
                    self._send_json(403, {"ok": False, "error": "invalid bridge token"})
                    return
                try:
                    length = int(self.headers.get("Content-Length") or "0")
                except ValueError:
                    length = 0
                if length <= 0 or length > 65536:
                    self._send_json(400, {"ok": False, "error": "invalid payload size"})
                    return
                try:
                    raw = self.rfile.read(length).decode("utf-8", errors="replace")
                    req = json.loads(raw)
                    if not isinstance(req, dict):
                        self._send_json(400, {"ok": False, "error": "requête JSON invalide"})
                        return
                    resp = handle_vault_rpc(
                        req,
                        is_unlocked_fn=parent.is_unlocked_fn,
                        get_entries_fn=parent.get_entries_fn,
                    )
                    self._send_json(200, resp)
                except Exception as exc:
                    self._send_json(500, {"ok": False, "error": str(exc)})

        class _ReusableHTTPServer(ThreadingHTTPServer):
            allow_reuse_address = True
            daemon_threads = True

        try:
            srv = _ReusableHTTPServer(("127.0.0.1", port), _VaultHTTPHandler)
            self._http_server = srv
            self.http_port = int(srv.server_address[1])
            self._http_thread = threading.Thread(
                target=srv.serve_forever,
                kwargs={"poll_interval": 0.3},
                name="pk-vault-http-bridge",
                daemon=True,
            )
            self._http_thread.start()
        except OSError:
            self._http_server = None
            self.http_port = None

    def _peer_uid_ok(self, conn: socket.socket) -> bool:
        try:
            creds = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
            _pid, uid, _gid = struct.unpack("3i", creds)
            return uid == os.getuid()
        except Exception:
            return True

    def _handle_client(self, conn: socket.socket) -> None:
        with conn:
            conn.settimeout(2.0)
            if not self._peer_uid_ok(conn):
                return
            data = b""
            while len(data) < 65536:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                data += chunk
                if b"\n" in chunk:
                    break
            raw = data.split(b"\n", 1)[0].decode("utf-8", errors="replace").strip()
            if not raw:
                return
            try:
                req = json.loads(raw)
                if not isinstance(req, dict):
                    resp = {"ok": False, "error": "requête JSON invalide"}
                else:
                    resp = handle_vault_rpc(
                        req,
                        is_unlocked_fn=self.is_unlocked_fn,
                        get_entries_fn=self.get_entries_fn,
                    )
            except Exception as exc:
                resp = {"ok": False, "error": str(exc)}
            conn.sendall((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))

    def _serve_loop(self) -> None:
        while not self._stop_event.is_set():
            raw_socks = [s for _p, s in self._socks]
            if not raw_socks:
                break
            try:
                ready, _, _ = select.select(raw_socks, [], [], 0.4)
            except (OSError, ValueError):
                break
            for srv in ready:
                try:
                    conn, _ = srv.accept()
                except OSError:
                    continue
                try:
                    self._handle_client(conn)
                except Exception:
                    continue

    def stop(self) -> None:
        self._stop_event.set()
        if self._http_server is not None:
            try:
                self._http_server.shutdown()
                self._http_server.server_close()
            except Exception:
                pass
            self._http_server = None
            self.http_port = None
        if self._http_thread is not None and self._http_thread.is_alive():
            self._http_thread.join(timeout=1.0)
        self._http_thread = None
        bound = list(self._socks)
        self._socks = []
        for _spath, sock in bound:
            try:
                sock.close()
            except Exception:
                pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None
        for spath, _sock in bound:
            try:
                if spath.exists():
                    spath.unlink()
            except OSError:
                pass


def send_ipc_request(req: Dict[str, Any], socket_path: Optional[Path] = None, timeout: float = 2.0) -> Dict[str, Any]:
    spath = Path(socket_path) if socket_path is not None else default_socket_path()
    if not spath.exists():
        return {"ok": False, "offline": True, "error": "Project_K Vault n'est pas lancé."}
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as cli:
            cli.settimeout(timeout)
            cli.connect(str(spath))
            cli.sendall((json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8"))
            buf = b""
            while len(buf) < 262144:
                chunk = cli.recv(4096)
                if not chunk:
                    break
                buf += chunk
                if b"\n" in chunk:
                    break
            raw = buf.split(b"\n", 1)[0].decode("utf-8", errors="replace").strip()
            if not raw:
                return {"ok": False, "error": "réponse vide de Vault"}
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {"ok": False, "error": "réponse invalide"}
    except ConnectionRefusedError:
        return {"ok": False, "offline": True, "error": "Project_K Vault n'est pas lancé."}
    except Exception as exc:
        return {"ok": False, "offline": True, "error": f"Vault inaccessible: {exc}"}


def read_native_message(stream: Any) -> Optional[Dict[str, Any]]:
    raw_len = stream.read(4)
    if not raw_len or len(raw_len) < 4:
        return None
    msg_len = struct.unpack("<I", raw_len)[0]
    if msg_len == 0 or msg_len > 1024 * 1024:
        return None
    payload = stream.read(msg_len)
    if not payload or len(payload) < msg_len:
        return None
    data = json.loads(payload.decode("utf-8"))
    return data if isinstance(data, dict) else None


def write_native_message(stream: Any, payload: Dict[str, Any]) -> None:
    encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    stream.write(struct.pack("<I", len(encoded)))
    stream.write(encoded)
    stream.flush()


def run_native_messaging_host(socket_path: Optional[Path] = None) -> int:
    in_stream = sys.stdin.buffer
    out_stream = sys.stdout.buffer
    while True:
        msg = read_native_message(in_stream)
        if msg is None:
            break
        resp = send_ipc_request(msg, socket_path=socket_path)
        write_native_message(out_stream, resp)
    return 0


def build_native_manifest(host_script: Optional[Path] = None) -> Dict[str, Any]:
    script = (host_script or Path(__file__).resolve()).resolve()
    return {
        "name": NATIVE_HOST_NAME,
        "description": "Project_K Vault Native Messaging Bridge for Firefox & Zen Browser",
        "path": str(script),
        "type": "stdio",
        "allowed_extensions": [EXTENSION_ID],
    }


_ZEN_FLATPAK_BRIDGE_CODE = """#!/usr/bin/env python3
import json
from pathlib import Path
import socket
import struct
import sys

SOCK = Path(__file__).resolve().parent.parent / "project_k_vault.sock"

def read_msg():
    raw_len = sys.stdin.buffer.read(4)
    if not raw_len or len(raw_len) < 4:
        return None
    n = struct.unpack("<I", raw_len)[0]
    if n <= 0 or n > 1024 * 1024:
        return None
    payload = sys.stdin.buffer.read(n)
    if not payload or len(payload) < n:
        return None
    return json.loads(payload.decode("utf-8"))

def write_msg(obj):
    enc = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    sys.stdout.buffer.write(struct.pack("<I", len(enc)))
    sys.stdout.buffer.write(enc)
    sys.stdout.buffer.flush()

def forward(req):
    if not SOCK.exists():
        return {"ok": False, "offline": True, "error": "Project_K Vault n'est pas lancé."}
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as cli:
            cli.settimeout(2.0)
            cli.connect(str(SOCK))
            cli.sendall((json.dumps(req, ensure_ascii=False) + "\\n").encode("utf-8"))
            buf = b""
            while len(buf) < 262144:
                chunk = cli.recv(4096)
                if not chunk:
                    break
                buf += chunk
                if b"\\n" in chunk:
                    break
            raw = buf.split(b"\\n", 1)[0].decode("utf-8", errors="replace").strip()
            return json.loads(raw) if raw else {"ok": False, "error": "réponse vide"}
    except ConnectionRefusedError:
        return {"ok": False, "offline": True, "error": "Project_K Vault n'est pas lancé."}
    except Exception as exc:
        return {"ok": False, "offline": True, "error": f"Vault inaccessible: {exc}"}

while True:
    m = read_msg()
    if m is None:
        break
    write_msg(forward(m))
"""


def install_native_messaging_manifest(
    manifest_dirs: Optional[List[Path]] = None,
    dry_run: bool = False,
) -> List[str]:
    host_script = Path(__file__).resolve()
    if not dry_run:
        try:
            os.chmod(host_script, 0o755)
        except OSError:
            pass
    manifest = build_native_manifest(host_script)
    written: List[str] = []

    if manifest_dirs is not None:
        targets = [Path(os.path.expanduser(str(d))).resolve() for d in manifest_dirs]
        for d in targets:
            dest = d / f"{NATIVE_HOST_NAME}.json"
            written.append(str(dest))
            if not dry_run:
                d.mkdir(parents=True, exist_ok=True)
                dest.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return written

    home = Path.home()
    # 1. Firefox natif (+ portail WebExtensions)
    ff_dir = home / ".mozilla" / "native-messaging-hosts"
    ff_dest = ff_dir / f"{NATIVE_HOST_NAME}.json"
    written.append(str(ff_dest))
    if not dry_run:
        ff_dir.mkdir(parents=True, exist_ok=True)
        ff_dest.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    # 2. Zen Browser natif (~/.zen) s'il existe
    native_zen = home / ".zen"
    if native_zen.is_dir():
        z_dir = native_zen / "native-messaging-hosts"
        z_dest = z_dir / f"{NATIVE_HOST_NAME}.json"
        written.append(str(z_dest))
        if not dry_run:
            z_dir.mkdir(parents=True, exist_ok=True)
            z_dest.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    # 3. Zen Browser Flatpak (~/.var/app/app.zen_browser.zen/.zen/native-messaging-hosts)
    #    Dans le sandbox Flatpak, persistent=.zen est monté sur $HOME/.zen : on y dépose
    #    un petit pont stdlib autonome qui parle sur la socket UNIX 0600 partagée dans .zen.
    fp_zen = zen_flatpak_dir()
    if fp_zen is not None:
        nm_dir = fp_zen / "native-messaging-hosts"
        bridge_host_path = nm_dir / "pk_vault_zen_bridge.py"
        bridge_sandbox_path = home / ".zen" / "native-messaging-hosts" / "pk_vault_zen_bridge.py"
        fp_manifest = build_native_manifest(bridge_sandbox_path)
        fp_manifest["path"] = str(bridge_sandbox_path)
        fp_dest = nm_dir / f"{NATIVE_HOST_NAME}.json"
        written.append(str(fp_dest))
        if not dry_run:
            nm_dir.mkdir(parents=True, exist_ok=True)
            bridge_host_path.write_text(_ZEN_FLATPAK_BRIDGE_CODE, encoding="utf-8")
            try:
                os.chmod(bridge_host_path, 0o755)
            except OSError:
                pass
            fp_dest.write_text(json.dumps(fp_manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    return written


def package_extension_xpi(
    dest_dir: Optional[Path] = None,
    port: int = DEFAULT_HTTP_PORT,
    token: Optional[str] = None,
) -> Path:
    """Package `app/vault-extension/` en `.xpi` local appairé avec le jeton 256-bit (sans jamais écrire le jeton dans le dépôt)."""
    ext_src = Path(__file__).resolve().parent / "vault-extension"
    if not ext_src.is_dir():
        raise FileNotFoundError(f"dossier extension introuvable : {ext_src}")
    out_dir = Path(os.path.expanduser(str(dest_dir))) if dest_dir else (Path.home() / "Téléchargements")
    if not out_dir.exists():
        out_dir = Path.home() / "Downloads"
    out_dir.mkdir(parents=True, exist_ok=True)
    tok = token or load_or_create_bridge_token()
    bridge_cfg = json.dumps({"port": int(port), "token": tok}, indent=2) + "\n"

    xpi_path = out_dir / "pk-vault-extension.xpi"
    with zipfile.ZipFile(xpi_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for f in sorted(ext_src.iterdir()):
            if f.is_file() and f.name != "bridge_config.json":
                zf.write(f, arcname=f.name)
        zf.writestr("bridge_config.json", bridge_cfg)
    try:
        os.chmod(xpi_path, 0o600)
    except OSError:
        pass
    return xpi_path


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Project_K Vault — Pont Firefox / Zen Browser")
    parser.add_argument("--install-manifest", action="store_true", help="Installer le manifeste Native Messaging Firefox/Zen")
    parser.add_argument("--package-xpi", action="store_true", help="Générer le paquet .xpi local appairé pour Zen/Firefox")
    parser.add_argument("--out-dir", type=str, default=None, help="Répertoire de sortie pour --package-xpi")
    parser.add_argument("--manifest-dir", type=str, default=None, help="Répertoire cible personnalisé du manifeste")
    parser.add_argument("--dry-run", action="store_true", help="Ne rien écrire sur le disque")
    parser.add_argument("--ping", action="store_true", help="Tester la connexion au coffre-fort actif")
    parser.add_argument("--self-test", "--check", dest="self_test", action="store_true")
    args, _unknown = parser.parse_known_args(argv)

    if args.self_test:
        sample = [
            {"group": "Web", "title": "GitHub", "username": "alice", "password": "secret", "url": "https://github.com/login"},
            {"group": "Web", "title": "GitHub Work", "username": "alice@corp.io", "password": "secret2", "url": "https://github.com"},
        ]
        res = handle_vault_rpc(
            {"action": "lookup_by_username", "url": "https://github.com/session", "username": "alice"},
            is_unlocked_fn=lambda: True,
            get_entries_fn=lambda: sample,
        )
        assert res.get("ok") and res.get("exact") and res["credential"]["password"] == "secret"
        print("VAULT BRIDGE SELF-TEST OK")
        return 0

    if args.install_manifest:
        dirs = [Path(args.manifest_dir)] if args.manifest_dir else None
        paths = install_native_messaging_manifest(manifest_dirs=dirs, dry_run=args.dry_run)
        print(json.dumps({"ok": True, "dry_run": args.dry_run, "manifests": paths}, indent=2))
        return 0

    if args.package_xpi:
        xpi = package_extension_xpi(dest_dir=Path(args.out_dir) if args.out_dir else None)
        print(json.dumps({"ok": True, "xpi": str(xpi)}, indent=2))
        return 0

    if args.ping:
        print(json.dumps(send_ipc_request({"action": "status"}), indent=2, ensure_ascii=False))
        return 0

    return run_native_messaging_host()


if __name__ == "__main__":
    raise SystemExit(main())
