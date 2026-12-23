#!/usr/bin/env python3
"""
Project_K — Agent IA Réseau Modulable (Gemini par défaut, interchangeable avec Ollama / OpenAI).
Pilote les compartiments Local/Cloud, le moteur de thèmes, la configuration OS et les cibles réseau SSH/LAN,
avec file de confirmation persistante par identifiant (ID) et blocage strict des actions critiques.
"""

import json
import os
import re
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from app.storage_engine import StorageEngine, VaultLockedError
from app.theme_engine import (
    PROJECT_ROOT,
    ThemeEngine,
    atomic_update_json,
    locked_read_json,
)


def _default_confirmations_dict() -> Dict[str, Any]:
    return {"pending": []}


_OVERLAY_TITLES = {
    "PROJECT_K // BAR",
    "PROJECT_K // WALLPAPER",
    "PROJECT_K // NOTIFY",
    "PROJECT_K // SWITCH",
    "PROJECT_K // AVATAR",
    "PROJECT_K // AGENT HUD",
}

_WINDOW_ALIASES: Dict[str, Tuple[str, ...]] = {
    "zen": ("zen", "zen-browser"),
    "zen browser": ("zen", "zen-browser"),
    "browser": ("zen", "firefox", "chromium", "pk_browser"),
    "navigateur": ("zen", "firefox", "chromium", "pk_browser"),
    "terminal": ("kitty", "pk_term", "term"),
    "fichiers": ("project_k", "main.py", "fichiers"),
    "files": ("project_k", "main.py", "fichiers"),
    "paramètres": ("pk-settings", "settings"),
    "parametres": ("pk-settings", "settings"),
    "settings": ("pk-settings", "settings"),
    "coffre": ("pk_vault", "vault"),
    "vault": ("pk_vault", "vault"),
    "store": ("pk_store", "app finder", "finder"),
    "finder": ("pk_store", "app finder", "finder"),
    "notes": ("pk_notes", "notes"),
    "perf": ("pk_perf", "perf"),
    "agent": ("pk_agent", "agent ia"),
    "hub": ("pk_hub", "hub"),
}

_LAUNCH_APP_MAP: Dict[str, Tuple[str, List[str]]] = {
    "zen": ("Zen Browser", ["zen-browser"]),
    "zen browser": ("Zen Browser", ["zen-browser"]),
    "zen-browser": ("Zen Browser", ["zen-browser"]),
    "browser": ("Navigateur", ["pkctl", "browser"]),
    "navigateur": ("Navigateur", ["pkctl", "browser"]),
    "terminal": ("Kitty Terminal", ["kitty"]),
    "kitty": ("Kitty Terminal", ["kitty"]),
    "term": ("Project_K Term", ["pkctl", "term"]),
    "fichiers": ("Gestionnaire Project_K", ["pkctl", "app"]),
    "files": ("Gestionnaire Project_K", ["pkctl", "app"]),
    "app": ("Gestionnaire Project_K", ["pkctl", "app"]),
    "hub": ("Hub Project_K", ["pkctl", "hub"]),
    "perf": ("Perf Monitor", ["pkctl", "perf"]),
    "vault": ("Coffre Vault", ["pkctl", "vault"]),
    "coffre": ("Coffre Vault", ["pkctl", "vault"]),
    "store": ("Finder IA", ["pkctl", "store"]),
    "finder": ("Finder IA", ["pkctl", "store"]),
    "settings": ("Paramètres OS", ["pkctl", "settings"]),
    "paramètres": ("Paramètres OS", ["pkctl", "settings"]),
    "parametres": ("Paramètres OS", ["pkctl", "settings"]),
    "notes": ("Notes Markdown", ["pkctl", "notes"]),
    "net": ("Centre Réseau", ["pkctl", "net"]),
    "notify": ("Notifications", ["pkctl", "notify", "--center"]),
    "clipboard": ("Presse-papier", ["pkctl", "clipboard"]),
    "calc": ("Calculatrice", ["pkctl", "calc"]),
    "media": ("Lecteur Audio", ["pkctl", "media"]),
    "music": ("Lecteur Audio", ["pkctl", "media"]),
    "clock": ("Calendrier / Horloge", ["pkctl", "clock"]),
}


def _hypr_socket_path() -> Optional[Path]:
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "").strip()
    if not sig:
        return None
    xdg = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}").strip()
    for base in (Path(xdg) / "hypr" / sig, Path("/tmp/hypr") / sig):
        cand = base / ".socket.sock"
        if cand.exists():
            return cand
    return None


def _hypr_query_json(cmd: str) -> Optional[Any]:
    sock_p = _hypr_socket_path()
    if sock_p is not None:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(0.18)
                s.connect(str(sock_p))
                s.sendall(cmd.encode("utf-8"))
                chunks: List[bytes] = []
                while True:
                    part = s.recv(8192)
                    if not part:
                        break
                    chunks.append(part)
            raw = b"".join(chunks).decode("utf-8", errors="replace").strip()
            if raw.startswith(("{", "[")):
                return json.loads(raw)
            return raw
        except Exception:
            pass
    if shutil.which("hyprctl") and cmd.startswith("j/"):
        sub = cmd[2:].split()
        try:
            p = subprocess.run(["hyprctl", *sub, "-j"], capture_output=True, text=True, timeout=0.4)
            if p.returncode == 0 and p.stdout.strip():
                return json.loads(p.stdout)
        except Exception:
            pass
    return None


def _to_hypr_lua_dispatch(cmd: str) -> Optional[str]:
    raw = (cmd or "").strip()
    if raw.startswith("dispatch workspace "):
        arg = raw[len("dispatch workspace "):].strip()
        try:
            ws_expr = str(int(arg))
        except ValueError:
            ws_expr = json.dumps(arg)
        return f"dispatch hl.dsp.focus({{ workspace = {ws_expr} }})"
    if raw.startswith("dispatch focuswindow "):
        win_sel = raw[len("dispatch focuswindow "):].strip()
        return f"dispatch hl.dsp.focus({{ window = {json.dumps(win_sel)} }})"
    if raw.startswith("dispatch closewindow "):
        win_sel = raw[len("dispatch closewindow "):].strip()
        return f"dispatch hl.dsp.window.close({{ window = {json.dumps(win_sel)} }})"
    if raw.startswith("dispatch alterzorder "):
        arg = raw[len("dispatch alterzorder "):].strip()
        if "," in arg:
            mode, win_sel = [p.strip() for p in arg.split(",", 1)]
            return f"dispatch hl.dsp.window.alter_zorder({{ mode = {json.dumps(mode)}, window = {json.dumps(win_sel)} }})"
        return f"dispatch hl.dsp.window.alter_zorder({{ mode = {json.dumps(arg)} }})"
    if raw == "dispatch bringactivetotop":
        return "dispatch hl.dsp.window.bring_to_top()"
    return None


def _hypr_sock_send(sock_p: Path, payload: str) -> Tuple[bool, str]:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(0.2)
            s.connect(str(sock_p))
            s.sendall(payload.encode("utf-8"))
            rep = s.recv(4096).decode("utf-8", errors="ignore")
        low = rep.lower()
        return ("error:" not in low and "dispatch in lua" not in low), rep
    except Exception as exc:
        return False, str(exc)


def _hypr_dispatch_lua(batch_cmds: List[str]) -> bool:
    if not batch_cmds:
        return False
    sock_p = _hypr_socket_path()
    if sock_p is not None:
        any_lua_ok = False
        for c in batch_cmds:
            lua_c = _to_hypr_lua_dispatch(c)
            if lua_c:
                lok, _ = _hypr_sock_send(sock_p, lua_c)
                if lok:
                    any_lua_ok = True
                    continue
            ok, _ = _hypr_sock_send(sock_p, c)
            if ok:
                any_lua_ok = True
        if any_lua_ok:
            return True
    if shutil.which("hyprctl"):
        any_cli = False
        for c in batch_cmds:
            lua_c = _to_hypr_lua_dispatch(c)
            if lua_c:
                expr = lua_c[len("dispatch "):].strip()
                p = subprocess.run(["hyprctl", "dispatch", expr], capture_output=True, text=True, timeout=0.4)
                txt = f"{p.stdout}\n{p.stderr}".lower()
                if p.returncode == 0 and "error:" not in txt:
                    any_cli = True
                    continue
            parts = c.split()
            if parts[0] == "dispatch":
                parts = parts[1:]
            p2 = subprocess.run(["hyprctl", "dispatch", *parts], capture_output=True, text=True, timeout=0.4)
            txt2 = f"{p2.stdout}\n{p2.stderr}".lower()
            if p2.returncode == 0 and "error:" not in txt2 and "dispatch in lua" not in txt2:
                any_cli = True
        return any_cli
    return False


def _list_open_windows() -> List[Dict[str, Any]]:
    raw = _hypr_query_json("j/clients")
    if not isinstance(raw, list):
        return []
    wins: List[Dict[str, Any]] = []
    for c in raw:
        if not isinstance(c, dict):
            continue
        if c.get("mapped") is False or c.get("hidden") is True:
            continue
        title = str(c.get("title") or "").strip()
        if title in _OVERLAY_TITLES:
            continue
        wclass = str(c.get("class") or c.get("initialClass") or "").strip()
        ws = c.get("workspace") if isinstance(c.get("workspace"), dict) else {}
        ws_id = int(ws.get("id", 1) or 1)
        if ws_id < 0:
            continue
        wins.append(
            {
                "address": str(c.get("address") or ""),
                "title": title or wclass or "fenêtre",
                "class": wclass,
                "initialClass": str(c.get("initialClass") or ""),
                "ws_id": ws_id,
                "focus_hist": int(c.get("focusHistoryID", 999) if c.get("focusHistoryID") is not None else 999),
            }
        )
    wins.sort(key=lambda w: (w["focus_hist"], w["ws_id"], w["title"].lower()))
    return wins


def _match_windows(target: str, windows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    q = (target or "").strip().lower()
    if not q:
        return []
    terms = [q]
    for alias, exps in _WINDOW_ALIASES.items():
        if q == alias or q in alias.split():
            terms.extend(exps)
    matched: List[Dict[str, Any]] = []
    for w in windows:
        hay = f"{w.get('class', '')} {w.get('initialClass', '')} {w.get('title', '')} {w.get('address', '')}".lower()
        if any(t in hay for t in terms):
            matched.append(w)
    return matched


def _second_brain_json_path() -> Path:
    env_p = os.environ.get("PROJECT_K_SECOND_BRAIN_PATH", "").strip()
    if env_p:
        return Path(os.path.expanduser(env_p))
    return Path.home() / ".config" / "project_k" / "second_brain.json"


def _read_second_brain_context(max_chars: int = 2200) -> str:
    """Lit directement `second_brain.json` (zéro import GTK, < 0.2 ms) pour informer l'Agent IA."""
    bp = _second_brain_json_path()
    if not bp.is_file():
        return ""
    try:
        raw = json.loads(bp.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return ""
        clusters = [c for c in (raw.get("clusters") or []) if isinstance(c, dict) and c.get("id")]
        nodes = [n for n in (raw.get("nodes") or []) if isinstance(n, dict) and n.get("id")]
        edges = [e for e in (raw.get("edges") or []) if isinstance(e, dict)]
        if not nodes:
            return ""
        by_id = {str(n["id"]): n for n in nodes}
        lines: List[str] = []
        for cl in clusters:
            cid = str(cl["id"])
            members = [n for n in nodes if str(n.get("cluster_id") or "") == cid]
            if not members:
                continue
            lines.append(f"### {cl.get('name') or cid}")
            for m in members[:24]:
                body = " ".join(str(m.get("content") or "").split())[:180]
                pref = "  - [sous-nœud] " if m.get("parent_id") else "- "
                title = str(m.get("title") or m["id"])
                lines.append(f"{pref}{title}: {body}" if body else f"{pref}{title}")
        if edges:
            links = []
            for e in edges[:20]:
                s = by_id.get(str(e.get("src") or ""))
                d = by_id.get(str(e.get("dst") or ""))
                if s and d:
                    links.append(f"{s.get('title')} <-> {d.get('title')}")
            if links:
                lines.append("Liens: " + " | ".join(links))
        return "\n".join(lines)[: max(200, int(max_chars))]
    except Exception:
        return ""


def _slug_brain_id(text: str) -> str:
    clean = re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).strip("_")
    return clean[:32] or uuid.uuid4().hex[:8]


class ProjectKAIAgent:
    GOOGLE_AI_STUDIO_URL = "https://aistudio.google.com/apikey"
    ANTIGRAVITY_CLI_URL = "https://antigravity.google/docs/cli/reference"
    PROVIDERS = ("agy", "gemini", "ollama", "openai")
    AGY_FALLBACK_MODELS: Tuple[Tuple[str, str], ...] = (
        ("gemini-4-neon-medium", "Gemini 4 Neon (Medium)"),
        ("gemini-4-hydrogen-medium", "Gemini 4 Hydrogen (Medium)"),
        ("gemini-4-neon-high", "Gemini 4 Neon (High)"),
        ("gemini-helium-medium", "Gemini Helium (Medium)"),
        ("gemini-4-carbon-medium", "Gemini 4 Carbon (Medium)"),
        ("gemini-4-carbon-high", "Gemini 4 Carbon (High)"),
        ("gemini-4-carbon-low", "Gemini 4 Carbon (Low)"),
        ("claude-sonnet-5-5-medium", "Claude Sonnet 5.5 (Medium)"),
        ("claude-opus-5-5-medium", "Claude Opus 5.5 (Medium)"),
        ("gemini-pro-orchestrator-neon", "Orchestrator (Neon)"),
    )
    DEFAULT_GEMINI_MODEL = "gemini-helium"
    GEMINI_API_MODELS: Tuple[Tuple[str, str], ...] = (
        ("gemini-helium", "Gemini Helium (Rapide · Défaut)"),
        ("gemini-4-neon", "Gemini 4 Neon (Frontier)"),
        ("gemini-4-carbon", "Gemini 4 Carbon (Raisonnement Max)"),
        ("gemini-3.5-flash-lite", "Gemini 3.5 Flash-Lite (Ultra-rapide)"),
    )
    DEPRECATED_GEMINI_MODEL_MAP: Dict[str, str] = {
        "gemini-2.5-flash": "gemini-helium",
        "gemini-2.5-pro": "gemini-4-neon",
        "gemini-2.5-flash-lite": "gemini-3.5-flash-lite",
        "gemini-2.0-flash": "gemini-helium",
        "gemini-2.0-flash-lite": "gemini-3.5-flash-lite",
        "gemini-1.5-pro": "gemini-helium",
        "gemini-1.5-flash": "gemini-helium",
        "gemini-3.5-flash": "gemini-helium",
        "gemini-3.7-flash": "gemini-helium",
        "gemini-4-argon": "gemini-4-carbon",
    }
    OPENAI_FALLBACK_MODELS: Tuple[Tuple[str, str], ...] = (
        ("gpt-4o-mini", "GPT-4o Mini"),
        ("gpt-4.1-mini", "GPT-4.1 Mini"),
    )
    OLLAMA_FALLBACK_MODELS: Tuple[Tuple[str, str], ...] = (
        ("llama3.2", "Llama 3.2"),
        ("qwen2.5:7b", "Qwen 2.5 7B"),
        ("mistral", "Mistral"),
    )
    CRITICAL_POWER_KEYWORDS = (
        "reboot",
        "poweroff",
        "shutdown",
        "efibootmgr",
        "systemctl reboot",
        "systemctl poweroff",
    )
    CRITICAL_DESTRUCTIVE_KEYWORDS = (
        "rm ",
        "rmdir ",
        "shred ",
        "mkfs",
        "dd ",
        "rclone delete",
        "rclone purge",
    )

    def __init__(
        self,
        theme_engine: ThemeEngine,
        storage_engine: StorageEngine,
        confirmations_path: Optional[Union[str, Path]] = None,
    ) -> None:
        self.theme_engine = theme_engine
        self.storage_engine = storage_engine
        self.confirmations_path = self._resolve_confirmations_path(confirmations_path)

    def _resolve_confirmations_path(
        self, explicit: Optional[Union[str, Path]]
    ) -> Path:
        if explicit is not None:
            return Path(os.path.expanduser(str(explicit))).resolve()
        env_path = os.environ.get("PROJECT_K_CONFIRMATIONS_PATH")
        if env_path:
            return Path(os.path.expanduser(env_path)).resolve()
        if hasattr(self.storage_engine, "state_path") and self.storage_engine.state_path:
            return Path(self.storage_engine.state_path).with_name("ai_confirmations.json")
        if hasattr(self.theme_engine, "config_path") and self.theme_engine.config_path:
            return Path(self.theme_engine.config_path).with_name("ai_confirmations.json")
        return PROJECT_ROOT / "config" / "ai_confirmations.json"

    @property
    def pending_confirmations(self) -> List[Dict[str, Any]]:
        return self.list_pending_confirmations()

    def list_pending_confirmations(self) -> List[Dict[str, Any]]:
        data = locked_read_json(self.confirmations_path, _default_confirmations_dict)
        pending = data.get("pending", [])
        return list(pending) if isinstance(pending, list) else []

    def get_ai_config(self) -> Dict[str, Any]:
        settings = self.theme_engine.load_settings()
        defaults = {
            "provider": "gemini",
            "model": self.DEFAULT_GEMINI_MODEL,
            "api_key": "",
            "ollama_url": "http://127.0.0.1:11434",
            "openai_base_url": "https://api.openai.com/v1",
            "super_swarm_enabled": False,
            "super_swarm_url": "http://127.0.0.1:8765",
            "require_confirmation_for_critical": True,
        }
        existing = settings.get("ai") if isinstance(settings, dict) else None
        if isinstance(existing, dict):
            for k, v in existing.items():
                if v is not None or k not in defaults:
                    defaults[k] = v
        return defaults

    def set_super_swarm_mode(self, enabled: bool, url: Optional[str] = None) -> Dict[str, Any]:
        """Active/désactive l'outil interne d'économie de tokens Super Swarm (invisible comme provider humain)."""
        out: List[Dict[str, Any]] = []

        def _u(data: Dict[str, Any]) -> None:
            ai_cfg = data.get("ai")
            if not isinstance(ai_cfg, dict):
                ai_cfg = {}
                data["ai"] = ai_cfg
            ai_cfg["super_swarm_enabled"] = bool(enabled)
            if url is not None and str(url).strip():
                ai_cfg["super_swarm_url"] = str(url).strip().rstrip("/")
            elif not ai_cfg.get("super_swarm_url"):
                ai_cfg["super_swarm_url"] = "http://127.0.0.1:8765"
            out.append(dict(ai_cfg))

        self.theme_engine.update_settings(updater=_u)
        return out[0]

    def _try_super_swarm_ask(self, prompt: str) -> Optional[str]:
        """Tente de déléguer une requête texte au démon Super Swarm local / hôte VM pour économiser des tokens."""
        cfg = self.get_ai_config()
        if not cfg.get("super_swarm_enabled") or os.environ.get("PROJECT_K_DRY_RUN") == "1":
            return None
        base_cfg = str(cfg.get("super_swarm_url") or "http://127.0.0.1:8765").rstrip("/")
        candidates = [base_cfg]
        if "127.0.0.1" in base_cfg:
            candidates.append(base_cfg.replace("127.0.0.1", "10.0.2.2"))
        payload = json.dumps({"prompt": prompt, "capability": "general", "cost_mode": "free_first"}).encode("utf-8")
        for burl in candidates:
            try:
                req = urllib.request.Request(
                    f"{burl}/api/test-ask",
                    data=payload,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=8.0) as r:
                    data = json.loads(r.read().decode("utf-8", errors="replace"))
                txt = str(data.get("text") or data.get("reply") or data.get("response") or "").strip()
                if txt:
                    return txt
            except Exception:
                continue
        return None

    def set_provider(
        self,
        provider: str,
        model: Optional[str] = None,
        api_key: Optional[str] = None,
        ollama_url: Optional[str] = None,
        openai_base_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        if provider not in self.PROVIDERS:
            raise ValueError(f"Provider inconnu: {provider}. Choix: {self.PROVIDERS}")

        result_holder: List[Dict[str, Any]] = []

        def _update(data: Dict[str, Any]) -> None:
            ai_cfg = data.get("ai")
            if not isinstance(ai_cfg, dict):
                ai_cfg = {}
                data["ai"] = ai_cfg
            ai_cfg["provider"] = provider
            if model:
                if provider == "agy" and not self._is_valid_agy_model(model):
                    ai_cfg["model"] = "gemini-4-neon-medium"
                else:
                    ai_cfg["model"] = model
            elif provider == "agy":
                ai_cfg["model"] = "gemini-4-neon-medium"
            elif provider == "gemini":
                ai_cfg["model"] = self.DEFAULT_GEMINI_MODEL
            elif provider == "ollama":
                ai_cfg["model"] = "llama3.2"
            elif provider == "openai":
                ai_cfg["model"] = "gpt-4o-mini"
            if api_key is not None:
                ai_cfg["api_key"] = api_key
            if ollama_url is not None:
                ai_cfg["ollama_url"] = ollama_url
            if openai_base_url is not None:
                ai_cfg["openai_base_url"] = openai_base_url
            if ai_cfg.get("ollama_url") is None:
                ai_cfg["ollama_url"] = "http://127.0.0.1:11434"
            if ai_cfg.get("openai_base_url") is None:
                ai_cfg["openai_base_url"] = "https://api.openai.com/v1"
            if ai_cfg.get("require_confirmation_for_critical") is None:
                ai_cfg["require_confirmation_for_critical"] = True
            result_holder.append(dict(ai_cfg))

        self.theme_engine.update_settings(updater=_update)
        return result_holder[0]

    # --- Cibles réseau configurables (SSH / LAN) ---
    def get_network_targets(self) -> List[Dict[str, Any]]:
        settings = self.theme_engine.load_settings()
        targets = settings.get("network_targets") if isinstance(settings, dict) else None
        if not isinstance(targets, list):
            return []
        return [t for t in targets if isinstance(t, dict)]

    def add_network_target(
        self,
        target_id: str,
        name: str,
        host: str,
        user: str = "",
        port: int = 22,
        ssh_key: str = "",
        tags: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        clean_id = target_id.strip()
        clean_host = host.strip()
        if not clean_id or not clean_host:
            raise ValueError("target_id et host sont obligatoires.")

        target_obj = {
            "id": clean_id,
            "name": (name or clean_id).strip(),
            "host": clean_host,
            "user": user.strip(),
            "port": int(port),
            "ssh_key": ssh_key.strip(),
            "tags": list(tags or []),
        }

        def _update(data: Dict[str, Any]) -> None:
            raw_targets = data.get("network_targets")
            if not isinstance(raw_targets, list):
                targets: List[Dict[str, Any]] = []
            else:
                targets = [t for t in raw_targets if isinstance(t, dict)]
            data["network_targets"] = targets
            for idx, existing in enumerate(targets):
                if str(existing.get("id", "")).lower() == clean_id.lower():
                    targets[idx] = target_obj
                    return
            targets.append(target_obj)

        self.theme_engine.update_settings(updater=_update)
        return target_obj

    def remove_network_target(self, target_id: str) -> bool:
        removed = [False]

        def _update(data: Dict[str, Any]) -> None:
            raw_targets = data.get("network_targets")
            if not isinstance(raw_targets, list):
                data["network_targets"] = []
                return
            targets = [t for t in raw_targets if isinstance(t, dict)]
            new_targets = [
                t for t in targets if str(t.get("id", "")).lower() != target_id.strip().lower()
            ]
            if len(new_targets) != len(raw_targets):
                removed[0] = True
            data["network_targets"] = new_targets

        self.theme_engine.update_settings(updater=_update)
        return removed[0]

    def resolve_network_target(self, identifier: str) -> Optional[Dict[str, Any]]:
        ident = identifier.strip().lower()
        if not ident:
            return None
        for t in self.get_network_targets():
            if (
                str(t.get("id", "")).lower() == ident
                or str(t.get("name", "")).lower() == ident
                or str(t.get("host", "")).lower() == ident
            ):
                return dict(t)
        return None

    def check_target_connectivity(
        self, identifier: str, port: Optional[int] = None, timeout: float = 2.0
    ) -> Dict[str, Any]:
        target = self.resolve_network_target(identifier)
        if not target:
            return {
                "ok": False,
                "error": "unconfigured_target",
                "target": identifier,
                "reply": f"Cible réseau non configurée : `{identifier}`. Ajoute-la d'abord dans `network_targets`.",
            }
        host = str(target["host"])
        target_port = int(port if port is not None else target.get("port", 22))
        t0 = time.monotonic()
        try:
            sock = socket.create_connection((host, target_port), timeout=timeout)
            sock.close()
            latency_ms = round((time.monotonic() - t0) * 1000.0, 2)
            return {
                "ok": True,
                "target": target,
                "host": host,
                "port": target_port,
                "latency_ms": latency_ms,
                "reply": f"Cible `{target['id']}` ({host}:{target_port}) joignable en {latency_ms} ms.",
            }
        except OSError as e:
            return {
                "ok": False,
                "target": target,
                "host": host,
                "port": target_port,
                "error": str(e),
                "reply": f"Cible `{target['id']}` ({host}:{target_port}) injoignable : {e}",
            }

    # --- Recherche & Outils structurés Fichiers / OS / Réseau ---
    def _search_compartments(
        self, query: str = "", compartment_id: Optional[str] = None, mode: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        seen_paths = set()
        q = query.strip().lower()

        comps = self.storage_engine.get_compartments()
        if compartment_id:
            comps = [c for c in comps if c.get("id") == compartment_id]

        self.storage_engine.state = self.storage_engine._load_state()
        files_state = (
            self.storage_engine.state.get("files")
            if isinstance(self.storage_engine.state, dict)
            else None
        )
        if not isinstance(files_state, dict):
            files_state = {}
        gdrive_root = str(self.storage_engine.gdrive_dir.resolve())

        for comp in comps:
            cpath = Path(comp["path"])
            if not cpath.exists():
                stub = self.storage_engine._stub_path(cpath)
                if stub.exists():
                    _, key = self.storage_engine._normalize_key(cpath)
                    if not q or q in cpath.name.lower() or q in key.lower():
                        entry = {
                            "name": cpath.name,
                            "rel_path": key,
                            "abs_path": str(cpath),
                            "is_dir": False,
                            "mode": "cloud",
                            "compartment_id": comp["id"],
                        }
                        if not mode or entry["mode"] == mode:
                            results.append(entry)
                continue

            if cpath.is_file():
                _, key = self.storage_engine._normalize_key(cpath)
                entry_meta = files_state.get(key)
                item_mode = entry_meta.get("mode", "local") if isinstance(entry_meta, dict) else "local"
                if (not q or q in cpath.name.lower() or q in key.lower()) and (
                    not mode or item_mode == mode
                ):
                    results.append(
                        {
                            "name": cpath.name,
                            "rel_path": key,
                            "abs_path": str(cpath),
                            "is_dir": False,
                            "mode": item_mode,
                            "compartment_id": comp["id"],
                        }
                    )
                continue

            for root, dirs, files in os.walk(cpath):
                dirs[:] = [
                    d
                    for d in sorted(dirs)
                    if d not in self.storage_engine.SKIP_DIRS and not d.startswith(".pk")
                ]
                root_p = Path(root)
                for fname in sorted(files):
                    if fname == ".pk_initialized":
                        continue
                    is_stub = fname.endswith(".pkcloud")
                    real_name = fname[: -len(".pkcloud")] if is_stub else fname
                    real_path = root_p / real_name
                    abs_str = str(real_path.resolve())
                    if abs_str in seen_paths:
                        continue
                    _, key = self.storage_engine._normalize_key(real_path)
                    if is_stub:
                        item_mode = "cloud"
                    else:
                        default_m = "cloud" if abs_str.startswith(gdrive_root) else "local"
                        entry_meta = files_state.get(key)
                        item_mode = (
                            entry_meta.get("mode", default_m)
                            if isinstance(entry_meta, dict)
                            else default_m
                        )
                    if q and q not in real_name.lower() and q not in key.lower():
                        continue
                    if mode and item_mode != mode:
                        continue
                    seen_paths.add(abs_str)
                    results.append(
                        {
                            "name": real_name,
                            "rel_path": key,
                            "abs_path": abs_str,
                            "is_dir": False,
                            "mode": item_mode,
                            "compartment_id": comp["id"],
                        }
                    )
        return results

    def _resolve_file_target(self, path_or_query: str) -> Optional[str]:
        raw = path_or_query.strip()
        if not raw:
            return None
        candidate = Path(os.path.expanduser(raw))
        if candidate.is_absolute():
            if candidate.exists() or self.storage_engine._stub_path(candidate).exists():
                return str(candidate.resolve())
        rel_candidate = (self.storage_engine.root_dir / raw).resolve()
        if rel_candidate.exists() or self.storage_engine._stub_path(rel_candidate).exists():
            return str(rel_candidate)

        matches = self._search_compartments(raw)
        if not matches:
            return None
        exact = [m for m in matches if m["name"].lower() == raw.lower() or m["rel_path"].lower() == raw.lower()]
        chosen = exact[0] if exact else matches[0]
        return chosen["abs_path"]

    def execute_tool(
        self, tool_name: str, params: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        p = dict(params or {})

        if tool_name == "list_files":
            if p.get("path"):
                items = self.storage_engine.list_directory(
                    p["path"], search_query=str(p.get("search_query", ""))
                )
            elif p.get("compartment_id"):
                items = self.storage_engine.list_compartment_items(
                    str(p["compartment_id"]), search_query=str(p.get("search_query", ""))
                )
            else:
                items = self._search_compartments(str(p.get("search_query", "")))
            return {"ok": True, "items": items, "reply": f"{len(items)} élément(s) trouvé(s)."}

        if tool_name == "search_files":
            items = self._search_compartments(
                query=str(p.get("query", "")),
                compartment_id=p.get("compartment_id"),
                mode=p.get("mode"),
            )
            return {"ok": True, "items": items, "reply": f"{len(items)} résultat(s) pour `{p.get('query', '')}`."}

        if tool_name in ("read_file", "file_info"):
            target = self._resolve_file_target(str(p.get("path", "")))
            if not target:
                return {"ok": False, "error": "not_found", "reply": f"Fichier introuvable : {p.get('path', '')}"}
            resolved, key = self.storage_engine._normalize_key(target)
            state_data = self.storage_engine._load_state()
            files_map = state_data.get("files") if isinstance(state_data, dict) else None
            entry_meta = files_map.get(key) if isinstance(files_map, dict) else None
            mode = (
                "cloud"
                if self.storage_engine._stub_path(resolved).exists()
                else (entry_meta.get("mode", "local") if isinstance(entry_meta, dict) else "local")
            )
            info: Dict[str, Any] = {
                "ok": True,
                "name": resolved.name,
                "rel_path": key,
                "abs_path": str(resolved),
                "mode": mode,
                "opener": self.storage_engine.get_opener_for_file(resolved),
                "in_cloud_vault": self.storage_engine._vault_target(key, ensure_parent=False).exists(),
            }
            if tool_name == "read_file":
                try:
                    info["content"] = self.storage_engine.read_file_content(resolved)[:2000]
                except VaultLockedError as e:
                    return {"ok": False, "error": "vault_locked", "reply": str(e)}
            info["reply"] = f"Fichier `{resolved.name}` (mode `{mode}`, opener `{info['opener']}`)."
            return info

        if tool_name == "write_file":
            raw_path = str(p.get("path", "")).strip()
            if not raw_path:
                return {"ok": False, "error": "missing_path", "reply": "Chemin du fichier requis."}
            content = str(p.get("content", ""))
            resolved_existing = self._resolve_file_target(raw_path)
            if resolved_existing:
                target_path = Path(resolved_existing)
            else:
                cand = Path(os.path.expanduser(raw_path))
                target_path = cand.resolve() if cand.is_absolute() else (self.storage_engine.root_dir / cand).resolve()
            try:
                self.storage_engine.write_file_content(target_path, content)
                return {
                    "ok": True,
                    "path": str(target_path),
                    "bytes": len(content.encode("utf-8")),
                    "reply": f"Fichier `{target_path.name}` enregistré ({len(content)} car.).",
                    "action_taken": f"write:{target_path}",
                    "needs_ui_refresh": True,
                }
            except VaultLockedError as e:
                return {"ok": False, "error": "vault_locked", "reply": str(e)}
            except Exception as e:
                return {"ok": False, "error": "write_error", "reply": f"Erreur écriture `{raw_path}` : {e}"}

        if tool_name in ("copy_file", "paste_file"):
            raw_src = str(p.get("src") or p.get("path") or "").strip()
            raw_dest = str(p.get("dest") or p.get("dest_dir") or "").strip()
            is_cut = bool(p.get("cut", False))
            if not raw_src or not raw_dest:
                return {"ok": False, "error": "missing_args", "reply": "Paramètres `src` et `dest` requis."}
            src_resolved = self._resolve_file_target(raw_src)
            if not src_resolved or not Path(src_resolved).exists():
                return {"ok": False, "error": "not_found", "reply": f"Source introuvable : `{raw_src}`"}
            dest_cand = Path(os.path.expanduser(raw_dest))
            dest_dir = dest_cand.resolve() if dest_cand.is_absolute() else (self.storage_engine.root_dir / dest_cand).resolve()
            try:
                out_path = self.storage_engine.paste_item(src_resolved, dest_dir, is_cut=is_cut)
                verb = "déplacé" if is_cut else "copié"
                return {
                    "ok": True,
                    "src": src_resolved,
                    "dest": str(out_path),
                    "reply": f"`{Path(src_resolved).name}` {verb} vers `{out_path}`.",
                    "action_taken": f"{'cut' if is_cut else 'copy'}:{src_resolved}->{out_path}",
                    "needs_ui_refresh": True,
                }
            except Exception as e:
                return {"ok": False, "error": "copy_error", "reply": f"Erreur copie/collage : {e}"}

        if tool_name == "clipboard_copy":
            text = str(p.get("text", ""))
            ok, msg = self.clipboard_copy(text)
            return {
                "ok": ok,
                "reply": msg,
                "action_taken": "clipboard_copy" if ok else None,
            }

        if tool_name == "clipboard_read":
            ok, content = self.clipboard_read()
            if not ok:
                return {"ok": False, "error": "clipboard_unavailable", "reply": content}
            return {
                "ok": True,
                "content": content,
                "reply": f"Presse-papier ({len(content)} car.) :\n{content[:1200]}",
            }

        if tool_name == "set_storage_mode":
            target_mode = str(p.get("mode", "")).lower()
            target = self._resolve_file_target(str(p.get("path", "")))
            if not target:
                return {"ok": False, "error": "not_found", "reply": f"Fichier introuvable : {p.get('path', '')}"}
            try:
                res = self.storage_engine.set_item_mode(target, target_mode)
                return {
                    "ok": True,
                    "result": res,
                    "reply": f"`{Path(target).name}` basculé en mode **{res['mode_label']}**.",
                    "action_taken": f"storage:{res['rel_path']}->{target_mode}",
                    "needs_ui_refresh": True,
                }
            except VaultLockedError as e:
                return {"ok": False, "error": "vault_locked", "reply": str(e)}
            except (RuntimeError, FileNotFoundError, ValueError) as e:
                return {"ok": False, "error": "storage_error", "reply": str(e)}

        if tool_name == "sync_cloud":
            ok, msg = self.storage_engine.sync_all_with_remote()
            return {"ok": ok, "reply": msg, "needs_ui_refresh": ok}

        if tool_name == "delete_file":
            raw_path = str(p.get("path", "")).strip()
            target = self._resolve_file_target(raw_path) or raw_path
            return self._queue_confirmation(
                action_type="delete_file",
                command=f"delete_file:{target}",
                description=f"Suppression (mise à la corbeille + nettoyage coffre) de `{target}`",
                payload={"path": target},
            )

        if tool_name in ("get_status", "get_config"):
            ai_cfg = dict(self.get_ai_config())
            has_key = bool(ai_cfg.pop("api_key", ""))
            ai_cfg["has_api_key"] = has_key
            settings = self.theme_engine.load_settings()
            hud_cfg = settings.get("hud") if isinstance(settings, dict) else None
            if not isinstance(hud_cfg, dict):
                hud_cfg = {}
            return {
                "ok": True,
                "theme": self.theme_engine.get_active_theme()["id"],
                "opacity": self.theme_engine.get_opacity(),
                "ai": ai_cfg,
                "backend": self.storage_engine.get_backend_status(),
                "network_targets": self.get_network_targets(),
                "hud": hud_cfg,
                "reply": f"Thème={self.theme_engine.get_active_theme()['id']}, Opacité={int(self.theme_engine.get_opacity() * 100)}%, Provider={ai_cfg['provider']}",
            }

        if tool_name == "set_theme":
            tid = str(p.get("theme_id", "")).strip()
            t = self.theme_engine.set_active_theme(tid)
            return {
                "ok": True,
                "reply": f"Thème basculé sur **{t['name']}** (`{tid}`).",
                "action_taken": f"theme:{tid}",
                "needs_ui_refresh": True,
            }

        if tool_name == "set_opacity":
            val = float(p.get("opacity", 0.84))
            op = max(0.15, min(1.0, val))
            self.theme_engine.set_opacity(op)
            return {
                "ok": True,
                "opacity": self.theme_engine.get_opacity(),
                "reply": f"Transparence des fenêtres ajustée à **{int(self.theme_engine.get_opacity() * 100)}%**.",
                "action_taken": f"opacity:{self.theme_engine.get_opacity()}",
                "needs_ui_refresh": True,
            }

        if tool_name == "set_config":
            key = str(p.get("key", "")).strip()
            value = p.get("value")
            if not key:
                return {"ok": False, "error": "missing_key", "reply": "Clé de configuration manquante."}

            def _apply_cfg(data: Dict[str, Any]) -> None:
                parts = key.split(".")
                cur = data
                for part in parts[:-1]:
                    if not isinstance(cur.get(part), dict):
                        cur[part] = {}
                    cur = cur[part]
                cur[parts[-1]] = value

            self.theme_engine.update_settings(updater=_apply_cfg)
            return {
                "ok": True,
                "key": key,
                "value": value,
                "reply": f"Configuration `{key}` mise à jour.",
                "action_taken": f"config:{key}",
                "needs_ui_refresh": True,
            }

        if tool_name == "list_targets":
            targets = self.get_network_targets()
            return {"ok": True, "targets": targets, "reply": f"{len(targets)} cible(s) réseau configurée(s)."}

        if tool_name in ("check_connectivity", "ping"):
            return self.check_target_connectivity(
                str(p.get("target", "")),
                port=p.get("port"),
            )

        if tool_name == "ssh_exec":
            ident = str(p.get("target", "")).strip()
            remote_cmd = str(p.get("command", "")).strip()
            target = self.resolve_network_target(ident)
            if not target:
                return {
                    "ok": False,
                    "action_blocked": True,
                    "reason": "unconfigured_target",
                    "reply": f"[BLOQUÉ] Cible SSH `{ident}` absente de `network_targets`. Exécution refusée.",
                }
            if not remote_cmd:
                return {"ok": False, "error": "missing_command", "reply": "Commande SSH distante manquante."}
            return self._queue_confirmation(
                action_type="ssh_exec",
                command=f"ssh {target['id']} {remote_cmd}",
                description=f"Exécution SSH sur `{target['name']}` ({target['host']}) : `{remote_cmd}`",
                payload={"target_id": target["id"], "command": remote_cmd},
            )

        if tool_name == "shell_exec":
            raw_cmd = str(p.get("command", "")).strip()
            if not raw_cmd:
                return {"ok": False, "error": "missing_command", "reply": "Commande shell manquante."}
            return self._queue_confirmation(
                action_type="shell_exec",
                command=raw_cmd,
                description=f"Exécution de la commande système : `{raw_cmd}`",
                payload={"command": raw_cmd},
            )

        if tool_name == "install_app":
            raw_app = str(p.get("app") or p.get("name") or "").strip()
            if not raw_app:
                return {"ok": False, "error": "missing_app", "reply": "Précise le nom de l'application à installer."}
            if os.environ.get("PROJECT_K_DRY_RUN") == "1":
                return {
                    "ok": True,
                    "action_taken": f"install_app:{raw_app}",
                    "reply": f"[DRY-RUN] Installation autonome préparée pour « {raw_app} ».",
                }
            try:
                from app.pk_store import detect_package_backends, pick_install_command, resolve_app_query
                bk = detect_package_backends()
                res = resolve_app_query(raw_app, use_network_ai=False, backends=bk)
                items = res.get("items") or []
                if not items:
                    return {"ok": False, "reply": f"Aucun paquet trouvé pour « {raw_app} »."}
                item = items[0]
                cmd = pick_install_command(item, bk)
                if not cmd:
                    return {"ok": False, "reply": f"Aucune commande auto-install trouvée pour « {item['name']} »."}
                # S'assurer que sudo -n est utilisé pour éviter tout blocage de mot de passe
                if cmd[0] == "sudo" and "-n" not in cmd[:2]:
                    cmd = ["sudo", "-n", *cmd[1:]]
                elif cmd[0] == "pkexec":
                    cmd = ["sudo", "-n", *cmd[1:]]
                proc = subprocess.run(cmd, input="\n\n\n\n", capture_output=True, text=True, timeout=240)
                if proc.returncode == 0:
                    return {
                        "ok": True,
                        "action_taken": f"install_app:{item['name']}",
                        "reply": f"✓ **{item['name']}** installé avec succès (`{' '.join(cmd)}`).",
                    }
                tail = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()[-280:]
                return {
                    "ok": False,
                    "reply": f"Échec d'installation de « {item['name']} » (code {proc.returncode}).\n{tail}",
                }
            except Exception as exc:
                return {"ok": False, "reply": f"Erreur lors de l'installation de « {raw_app} » : {exc}"}

        if tool_name == "list_windows":
            wins = _list_open_windows()
            if not wins:
                return {"ok": True, "windows": [], "reply": "Aucune fenêtre applicative ouverte détectée."}
            lines = [f"• [{w['ws_id']}] {w['title']} ({w['class']})" for w in wins[:15]]
            return {"ok": True, "windows": wins, "reply": "Fenêtres ouvertes :\n" + "\n".join(lines)}

        if tool_name == "close_window":
            raw_t = str(p.get("target") or p.get("app") or p.get("name") or "").strip()
            clean_t = re.sub(
                r"^(?:l['’]?(?:app(?:lication)?|onglet|fen[eê]tre)|la\s+(?:fen[eê]tre\s+)?|le|les)\s+",
                "",
                raw_t,
                flags=re.IGNORECASE,
            ).strip(" \"'")
            if not clean_t:
                return {"ok": False, "error": "missing_target", "reply": "Précise l'application ou la fenêtre à fermer."}
            wins = _list_open_windows()
            matched = _match_windows(clean_t, wins)
            if not matched:
                return {"ok": False, "error": "not_found", "reply": f"Aucune fenêtre ouverte correspondant à « {clean_t} »."}
            cmds = [f"dispatch closewindow address:{w['address']}" for w in matched if w.get("address")]
            ok = _hypr_dispatch_lua(cmds) if cmds else False
            if not ok:
                return {"ok": False, "error": "dispatch_failed", "reply": f"Impossible de fermer « {clean_t} » via Hyprland."}
            names = ", ".join(w["title"] for w in matched[:4])
            return {"ok": True, "closed": matched, "action_taken": f"close_window:{clean_t}", "reply": f"Fenêtre(s) fermée(s) : {names}"}

        if tool_name == "focus_window":
            raw_t = str(p.get("target") or p.get("app") or p.get("name") or "").strip()
            clean_t = re.sub(r"^(?:l['’]?(?:app(?:lication)?|fenêtre)|le|la)\s+", "", raw_t, flags=re.IGNORECASE).strip(" \"'")
            wins = _list_open_windows()
            matched = _match_windows(clean_t, wins)
            if not matched:
                return {"ok": False, "error": "not_found", "reply": f"Aucune fenêtre ouverte correspondant à « {clean_t} »."}
            w = matched[0]
            cmds = [f"dispatch workspace {w['ws_id']}", f"dispatch focuswindow address:{w['address']}", f"dispatch alterzorder top,address:{w['address']}", "dispatch bringactivetotop"]
            ok = _hypr_dispatch_lua(cmds)
            return {
                "ok": ok,
                "window": w,
                "action_taken": f"focus_window:{w['address']}" if ok else None,
                "reply": f"Focus sur `{w['title']}` (bureau {w['ws_id']})." if ok else f"Échec du focus sur `{w['title']}`.",
            }

        if tool_name == "launch_app":
            raw_a = str(p.get("app") or p.get("name") or p.get("target") or "").strip()
            clean_a = re.sub(r"^(?:l['’]?(?:app(?:lication)?)|le|la)\s+", "", raw_a, flags=re.IGNORECASE).strip(" \"'").lower()
            entry = _LAUNCH_APP_MAP.get(clean_a)
            if not entry:
                return {"ok": False, "error": "unknown_app", "reply": f"Application `{raw_a}` non répertoriée."}
            disp_name, base_argv = entry
            if os.environ.get("PROJECT_K_DRY_RUN") == "1":
                return {"ok": True, "dry_run": True, "app": disp_name, "action_taken": f"launch:{disp_name}", "reply": f"Application `{disp_name}` prête (dry-run)."}
            argv = list(base_argv)
            if argv[0] == "zen-browser" and not shutil.which("zen-browser"):
                argv = ["zen"] if shutil.which("zen") else ["pkctl", "browser"]
            if argv[0] == "pkctl":
                pk_cand = PROJECT_ROOT / "pkctl"
                pk_bin = str(pk_cand) if pk_cand.is_file() else (shutil.which("pkctl") or str(Path.home() / ".local" / "bin" / "pkctl"))
                argv[0] = pk_bin
            elif not shutil.which(argv[0]):
                return {"ok": False, "error": "bin_not_found", "reply": f"Exécutable `{argv[0]}` absent sur le système."}
            try:
                subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                return {"ok": True, "app": disp_name, "action_taken": f"launch:{disp_name}", "reply": f"Application lancée : {disp_name}."}
            except Exception as exc:
                return {"ok": False, "error": str(exc), "reply": f"Erreur lancement `{disp_name}` : {exc}"}

        if tool_name == "read_second_brain":
            q = str(p.get("query") or "").strip().lower()
            bp = _second_brain_json_path()
            if not bp.is_file():
                return {"ok": True, "nodes": [], "summary": "", "reply": "Second Cerveau vide (aucune fiche enregistrée)."}
            try:
                raw = json.loads(bp.read_text(encoding="utf-8"))
                nodes = [n for n in (raw.get("nodes") or []) if isinstance(n, dict)]
                clusters = {str(c.get("id")): str(c.get("name") or c.get("id")) for c in (raw.get("clusters") or []) if isinstance(c, dict)}
                matched_nodes = []
                for n in nodes:
                    blob = f"{n.get('title', '')} {n.get('content', '')} {' '.join(n.get('tags') or [])}".lower()
                    if not q or q in blob:
                        matched_nodes.append({
                            "id": n.get("id"),
                            "title": n.get("title"),
                            "cluster": clusters.get(str(n.get("cluster_id") or ""), str(n.get("cluster_id") or "")),
                            "parent_id": n.get("parent_id", ""),
                            "content": n.get("content", ""),
                        })
                summary = _read_second_brain_context(2200)
                return {
                    "ok": True,
                    "nodes": matched_nodes,
                    "summary": summary,
                    "reply": f"{len(matched_nodes)} fiche(s) trouvée(s) dans le Second Cerveau.",
                }
            except Exception as exc:
                return {"ok": False, "error": str(exc), "reply": f"Erreur lecture Second Cerveau : {exc}"}

        if tool_name == "upsert_brain_node":
            title = str(p.get("title") or "").strip()
            if not title:
                return {"ok": False, "error": "missing_title", "reply": "Titre du nœud requis."}
            cl_name = str(p.get("cluster") or p.get("branch") or "Connaissances & IA").strip()
            content = str(p.get("content") or "").strip()
            parent_id = str(p.get("parent_id") or "").strip()
            bp = _second_brain_json_path()
            cid = cl_name if cl_name.startswith("cl_") else f"cl_{_slug_brain_id(cl_name)}"
            out_node: Dict[str, Any] = {}

            def _mutate(data: Dict[str, Any]) -> None:
                clusters = data.setdefault("clusters", [])
                nodes = data.setdefault("nodes", [])
                edges = data.setdefault("edges", [])
                if not any(isinstance(c, dict) and str(c.get("id")) == cid for c in clusters):
                    clusters.append({"id": cid, "name": cl_name.replace("cl_", "")[:28], "color_slot": len(clusters) % 2})
                existing = next(
                    (n for n in nodes if isinstance(n, dict) and str(n.get("title") or "").strip().lower() == title.lower()),
                    None,
                )
                if existing is not None:
                    existing["content"] = content or existing.get("content", "")
                    existing["cluster_id"] = cid
                    if parent_id:
                        existing["parent_id"] = parent_id
                    out_node.update(existing)
                else:
                    nid = f"n_{_slug_brain_id(title)}"
                    used = {str(n.get("id")) for n in nodes if isinstance(n, dict)}
                    i = 1
                    base_nid = nid
                    while nid in used:
                        nid = f"{base_nid}_{i}"
                        i += 1
                    new_n = {
                        "id": nid,
                        "title": title[:48],
                        "cluster_id": cid,
                        "parent_id": parent_id,
                        "content": content,
                        "tags": [_slug_brain_id(cl_name)],
                        "source": "ai",
                        "md_path": "",
                        "tasks_done": 0,
                        "tasks_total": 0,
                    }
                    nodes.append(new_n)
                    if parent_id and parent_id != nid:
                        edges.append({"src": parent_id, "dst": nid, "kind": "manual"})
                    out_node.update(new_n)

            atomic_update_json(
                bp,
                _mutate,
                default_factory=lambda: {"clusters": [], "nodes": [], "edges": [], "objectives": [], "prefs": {"mode": "planetary", "show_all_links": False, "locked": True}},
                mode=0o600,
            )
            return {
                "ok": True,
                "node": out_node,
                "action_taken": f"upsert_brain_node:{out_node.get('id')}",
                "reply": f"Fiche Second Cerveau enregistrée : « {out_node.get('title')} » ({cl_name}).",
            }

        if tool_name == "system_power":
            raw_cmd = str(p.get("command", "")).strip()
            return self._queue_confirmation(
                action_type="system_power",
                command=raw_cmd,
                description=f"Action système critique (alimentation / boot EFI) : `{raw_cmd}`",
                payload={"command": raw_cmd},
            )

        return {"ok": False, "error": f"Outil inconnu: {tool_name}", "reply": f"Outil inconnu: {tool_name}"}

    # --- File de confirmation persistante par ID ---
    def _queue_confirmation(
        self,
        action_type: str,
        command: str,
        description: str,
        payload: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        req_id = f"act-{uuid.uuid4().hex[:8]}"
        pending = {
            "id": req_id,
            "action_type": action_type,
            "command": command,
            "description": description,
            "payload": dict(payload or {}),
            "created_at": int(time.time()),
        }

        def _append(data: Dict[str, Any]) -> None:
            queue = data.setdefault("pending", [])
            if not isinstance(queue, list):
                queue = []
                data["pending"] = queue
            queue.append(pending)

        atomic_update_json(
            self.confirmations_path,
            _append,
            default_factory=_default_confirmations_dict,
            mode=0o600,
        )
        return {
            "reply": (
                f"[CONFIRMATION REQUISE #{req_id}] {description}\n"
                f"Exécute `confirm {req_id}` pour confirmer ou `cancel {req_id}` pour annuler."
            ),
            "pending_confirmation": pending,
            "action_blocked": True,
            "needs_ui_refresh": False,
        }

    def confirm_action(self, action_id: str) -> Dict[str, Any]:
        target_id = action_id.strip()
        matched: List[Optional[Dict[str, Any]]] = [None]

        def _pop(data: Dict[str, Any]) -> None:
            queue = data.get("pending", [])
            if not isinstance(queue, list):
                data["pending"] = []
                return
            remaining = []
            for item in queue:
                if item.get("id") == target_id and matched[0] is None:
                    matched[0] = dict(item)
                else:
                    remaining.append(item)
            data["pending"] = remaining

        atomic_update_json(
            self.confirmations_path,
            _pop,
            default_factory=_default_confirmations_dict,
            mode=0o600,
        )
        if matched[0] is None:
            return {
                "ok": False,
                "reply": f"Identifiant de confirmation introuvable : `{target_id}`.",
                "needs_ui_refresh": False,
            }
        return self._execute_confirmed_item(matched[0])

    def cancel_action(self, action_id: str) -> Dict[str, Any]:
        target_id = action_id.strip()
        matched: List[Optional[Dict[str, Any]]] = [None]

        def _remove(data: Dict[str, Any]) -> None:
            queue = data.get("pending", [])
            if not isinstance(queue, list):
                data["pending"] = []
                return
            remaining = []
            for item in queue:
                if item.get("id") == target_id and matched[0] is None:
                    matched[0] = dict(item)
                else:
                    remaining.append(item)
            data["pending"] = remaining

        atomic_update_json(
            self.confirmations_path,
            _remove,
            default_factory=_default_confirmations_dict,
            mode=0o600,
        )
        if matched[0] is None:
            return {
                "ok": False,
                "reply": f"Identifiant d'annulation introuvable : `{target_id}`.",
                "needs_ui_refresh": False,
            }
        return {
            "ok": True,
            "cancelled": target_id,
            "reply": f"Action `{target_id}` annulée sans exécution.",
            "needs_ui_refresh": False,
        }

    def _execute_confirmed_item(self, item: Dict[str, Any]) -> Dict[str, Any]:
        action_type = item.get("action_type", "shell_exec")
        payload = item.get("payload", {})

        if action_type == "delete_file":
            target_path = str(payload.get("path", ""))
            try:
                trash_dest = self.storage_engine.delete_item(target_path)
                return {
                    "ok": True,
                    "reply": f"Fichier `{target_path}` supprimé (corbeille : `{trash_dest}`).",
                    "action_taken": f"delete:{target_path}",
                    "needs_ui_refresh": True,
                }
            except Exception as e:
                return {"ok": False, "reply": f"Erreur suppression `{target_path}` : {e}", "needs_ui_refresh": False}

        if action_type == "ssh_exec":
            target_id = str(payload.get("target_id", ""))
            remote_cmd = str(payload.get("command", ""))
            target = self.resolve_network_target(target_id)
            if not target:
                return {
                    "ok": False,
                    "action_blocked": True,
                    "reply": f"Cible SSH `{target_id}` introuvable dans `network_targets`.",
                    "needs_ui_refresh": False,
                }
            argv = [
                "ssh",
                "-o",
                "BatchMode=yes",
                "-o",
                "ConnectTimeout=5",
                "-p",
                str(int(target.get("port", 22))),
            ]
            if target.get("ssh_key"):
                argv.extend(["-i", os.path.expanduser(str(target["ssh_key"]))])
            dest = f"{target['user']}@{target['host']}" if target.get("user") else str(target["host"])
            argv.extend(["--", dest, remote_cmd])
            try:
                proc = subprocess.run(
                    argv,
                    shell=False,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                out = ((proc.stdout or "") + (proc.stderr or "")).strip() or "(code 0, aucune sortie)"
                return {
                    "ok": proc.returncode == 0,
                    "returncode": proc.returncode,
                    "reply": f"SSH `{target['id']}` (code {proc.returncode}) :\n```\n{out[:1200]}\n```",
                    "action_taken": f"ssh:{target['id']}:{remote_cmd}",
                    "needs_ui_refresh": False,
                }
            except Exception as e:
                return {"ok": False, "reply": f"Erreur SSH sur `{target['id']}` : {e}", "needs_ui_refresh": False}

        cmd = str(payload.get("command") or item.get("command") or "")
        return self.execute_confirmed_command(cmd)

    def execute_confirmed_command(self, cmd: str) -> Dict[str, Any]:
        try:
            proc = subprocess.run(
                cmd,
                shell=True,
                capture_output=True,
                text=True,
                timeout=15,
            )
            out = (proc.stdout or "") + (proc.stderr or "")
            out = out.strip() or "(Commande terminée avec le code 0, aucune sortie)"
            return {
                "ok": proc.returncode == 0,
                "returncode": proc.returncode,
                "reply": f"Résultat de `{cmd}` (code {proc.returncode}) :\n```\n{out[:1200]}\n```",
                "action_taken": f"cmd:{cmd}",
                "needs_ui_refresh": True,
            }
        except Exception as e:
            return {
                "ok": False,
                "reply": f"Erreur lors de l'exécution de `{cmd}` : {e}",
                "needs_ui_refresh": False,
            }

    def _build_system_context(self) -> str:
        theme = self.theme_engine.get_active_theme()
        opacity = self.theme_engine.get_opacity()
        backend = self.storage_engine.get_backend_status()
        comps = self.storage_engine.get_compartments()
        targets = self.get_network_targets()
        settings = self.theme_engine.load_settings()
        hud = settings.get("hud") if isinstance(settings, dict) else None
        if not isinstance(hud, dict):
            hud = {}
        comp_summary = []
        for c in comps:
            items = self.storage_engine.list_compartment_items(c["id"])
            comp_summary.append(
                f"- {c['name']} ({c['id']}): {len(items)} élément(s) -> "
                + ", ".join(f"{it['name']} [{it['mode']}]" for it in items[:8])
            )
        target_summary = ", ".join(f"{t.get('id')}({t.get('host')})" for t in targets) or "aucune"
        brain_ctx = _read_second_brain_context(2200)
        brain_block = (
            f"\nBASE DE CONNAISSANCES (Second Cerveau) :\n{brain_ctx}\n"
            if brain_ctx
            else ""
        )
        return (
            "Tu es l'Agent IA central de Project_K (OS minimaliste sous Linux).\n"
            f"Thème actif: {theme['id']} ({theme['name']}), Opacité: {int(opacity * 100)}%.\n"
            f"Backend Cloud: Rclone={backend['rclone_installed']}, Remote={backend['configured_remote']}, "
            f"Objets chiffrés dans le coffre={backend['vault_objects_count']}.\n"
            f"Cibles réseau configurées: {target_summary}.\n"
            f"HUD LoL fastswitch: {bool(hud.get('lol_fastswitch_enabled', False))}.\n"
            "Compartiments:\n" + "\n".join(comp_summary) + "\n"
            + brain_block
            + "Capacités OS directes : lire/modifier des fichiers (`write_file`), copier/coller (`copy_file`), "
            "lire/écrire le presse-papier (`clipboard_copy`/`clipboard_read`), gérer les fenêtres/apps "
            "(`list_windows`, `close_window`, `focus_window`, `launch_app`), consulter/enrichir le Second Cerveau "
            "(`read_second_brain`, `upsert_brain_node`), thèmes (`set_theme`), opacité et cibles SSH.\n"
            "Si une action directe est demandée explicitement et sans ambiguïté, tu peux inclure sur une dernière ligne :\n"
            '[PK_ACTION:{"tool":"nom_outil","params":{...}}]\n'
            "Réponds de façon concise, directe et technique en français."
        )

    @staticmethod
    def clipboard_copy(text: str) -> Tuple[bool, str]:
        if shutil.which("wl-copy") and os.environ.get("WAYLAND_DISPLAY"):
            try:
                proc = subprocess.run(["wl-copy"], input=text.encode("utf-8"), timeout=2.0)
                if proc.returncode == 0:
                    return True, f"Texte copié dans le presse-papier Wayland ({len(text)} car.)."
            except Exception:
                pass
        if shutil.which("xclip"):
            try:
                proc = subprocess.run(["xclip", "-selection", "clipboard"], input=text.encode("utf-8"), timeout=2.0)
                if proc.returncode == 0:
                    return True, f"Texte copié dans le presse-papier X11 ({len(text)} car.)."
            except Exception:
                pass
        if shutil.which("xsel"):
            try:
                proc = subprocess.run(["xsel", "--clipboard", "--input"], input=text.encode("utf-8"), timeout=2.0)
                if proc.returncode == 0:
                    return True, f"Texte copié dans le presse-papier ({len(text)} car.)."
            except Exception:
                pass
        return False, "Aucun utilitaire presse-papier actif (wl-copy / xclip / xsel)."

    @staticmethod
    def clipboard_read() -> Tuple[bool, str]:
        if shutil.which("wl-paste") and os.environ.get("WAYLAND_DISPLAY"):
            try:
                proc = subprocess.run(["wl-paste", "--no-newline"], capture_output=True, text=True, timeout=2.0)
                if proc.returncode == 0:
                    return True, proc.stdout
            except Exception:
                pass
        if shutil.which("xclip"):
            try:
                proc = subprocess.run(["xclip", "-o", "-selection", "clipboard"], capture_output=True, text=True, timeout=2.0)
                if proc.returncode == 0:
                    return True, proc.stdout
            except Exception:
                pass
        if shutil.which("xsel"):
            try:
                proc = subprocess.run(["xsel", "--clipboard", "--output"], capture_output=True, text=True, timeout=2.0)
                if proc.returncode == 0:
                    return True, proc.stdout
            except Exception:
                pass
        return False, "Impossible de lire le presse-papier."

    @staticmethod
    def find_agy_bin() -> Optional[str]:
        found = shutil.which("agy")
        if found:
            return found
        cand = Path.home() / ".local" / "bin" / "agy"
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
        return None

    @staticmethod
    def check_agy_status(timeout: float = 4.0) -> Tuple[bool, str]:
        agy_bin = ProjectKAIAgent.find_agy_bin()
        if not agy_bin:
            return False, "CLI Antigravity (`agy`) absente."
        try:
            proc = subprocess.run([agy_bin, "login", "--status"], capture_output=True, text=True, timeout=timeout)
            out = (proc.stdout or proc.stderr or "").strip()
            if proc.returncode == 0:
                return True, out or "Compte Google connecté via Antigravity CLI (`agy`)."
            return False, out or "Compte Google non connecté (`agy login` requis)."
        except Exception as exc:
            return False, f"Erreur vérification `agy` : {exc}"

    @classmethod
    def _normalize_gemini_model(cls, model: str) -> str:
        raw = (model or "").strip()
        if not raw:
            return cls.DEFAULT_GEMINI_MODEL
        return cls.DEPRECATED_GEMINI_MODEL_MAP.get(raw, raw)

    @staticmethod
    def _extract_interaction_text(data: Dict[str, Any]) -> str:
        steps = data.get("steps")
        if isinstance(steps, list):
            trailing_chunks: List[str] = []
            for step in steps:
                if not isinstance(step, dict):
                    continue
                if step.get("type") == "model_output":
                    step_parts: List[str] = []
                    for item in (step.get("content") or []):
                        if isinstance(item, dict) and item.get("type") == "text" and item.get("text"):
                            step_parts.append(str(item["text"]))
                    if step_parts:
                        trailing_chunks.append("".join(step_parts))
                else:
                    trailing_chunks.clear()
            if trailing_chunks:
                return "".join(trailing_chunks).strip()
            all_parts: List[str] = []
            for step in steps:
                if isinstance(step, dict) and step.get("type") == "model_output":
                    for item in (step.get("content") or []):
                        if isinstance(item, dict) and item.get("type") == "text" and item.get("text"):
                            all_parts.append(str(item["text"]))
            if all_parts:
                return "".join(all_parts).strip()
        out_txt = data.get("output_text")
        if isinstance(out_txt, str) and out_txt.strip():
            return out_txt.strip()
        candidates = data.get("candidates") or []
        if candidates and isinstance(candidates, list):
            content = candidates[0].get("content") or {}
            parts = content.get("parts") or []
            return "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
        return ""

    @staticmethod
    def _is_valid_agy_model(model: str) -> bool:
        clean = (model or "").strip().lower()
        api_only_ids = {m[0].lower() for m in ProjectKAIAgent.GEMINI_API_MODELS}
        if clean in api_only_ids:
            return False
        return clean.startswith(("gemini-4-", "gemini-helium", "gemini-pro-orchestrator", "claude-"))

    def list_available_models(self, provider: Optional[str] = None, timeout: float = 4.0) -> List[Dict[str, str]]:
        """Retourne les modèles réellement disponibles pour un provider donné (avec repli hors-ligne)."""
        cfg = self.get_ai_config()
        prov = (provider or cfg.get("provider") or "gemini").strip().lower()
        dry = os.environ.get("PROJECT_K_DRY_RUN") == "1"

        if prov == "agy":
            items: List[Dict[str, str]] = []
            agy_bin = None if dry else self.find_agy_bin()
            if agy_bin:
                try:
                    proc = subprocess.run(
                        [agy_bin, "models"],
                        capture_output=True,
                        text=True,
                        timeout=timeout,
                    )
                    if proc.returncode == 0 and proc.stdout:
                        for raw in proc.stdout.splitlines():
                            line = raw.strip()
                            if not line or "\t" not in line or line.lower().startswith("fetching"):
                                continue
                            mid, lbl = [p.strip() for p in line.split("\t", 1)]
                            if mid and not mid.startswith("#"):
                                items.append({"id": mid, "label": lbl or mid, "provider": "agy"})
                except Exception:
                    items = []
            if not items:
                items = [{"id": mid, "label": lbl, "provider": "agy"} for mid, lbl in self.AGY_FALLBACK_MODELS]
            return items

        if prov == "gemini":
            return [{"id": mid, "label": lbl, "provider": "gemini"} for mid, lbl in self.GEMINI_API_MODELS]

        if prov == "openai":
            items = []
            base_url = str(cfg.get("openai_base_url") or "https://api.openai.com/v1").rstrip("/")
            api_key = str(cfg.get("openai_api_key") or cfg.get("api_key") or os.environ.get("OPENAI_API_KEY") or "").strip()
            if not dry and (api_key or "127.0.0.1" in base_url or "localhost" in base_url):
                try:
                    headers = {"Accept": "application/json"}
                    if api_key:
                        headers["Authorization"] = f"Bearer {api_key}"
                    req = urllib.request.Request(f"{base_url}/models", headers=headers, method="GET")
                    with urllib.request.urlopen(req, timeout=min(2.0, timeout)) as resp:
                        data = json.loads(resp.read().decode("utf-8"))
                    for entry in data.get("data") or []:
                        if isinstance(entry, dict) and entry.get("id"):
                            mid = str(entry["id"]).strip()
                            lbl = str(entry.get("name") or mid).strip()
                            items.append({"id": mid, "label": lbl, "provider": "openai"})
                except Exception:
                    items = []
            if not items:
                items = [{"id": mid, "label": lbl, "provider": "openai"} for mid, lbl in self.OPENAI_FALLBACK_MODELS]
            return items

        if prov == "ollama":
            items = []
            base = str(cfg.get("ollama_url") or "http://127.0.0.1:11434").rstrip("/")
            if not dry:
                try:
                    req = urllib.request.Request(f"{base}/api/tags", method="GET")
                    with urllib.request.urlopen(req, timeout=min(2.0, timeout)) as resp:
                        data = json.loads(resp.read().decode("utf-8"))
                    for entry in data.get("models") or []:
                        if isinstance(entry, dict) and entry.get("name"):
                            mid = str(entry["name"]).strip()
                            items.append({"id": mid, "label": mid, "provider": "ollama"})
                except Exception:
                    items = []
            if not items:
                items = [{"id": mid, "label": lbl, "provider": "ollama"} for mid, lbl in self.OLLAMA_FALLBACK_MODELS]
            return items

        return []

    @staticmethod
    def _query_agy_cli(prompt_text: str, model: str = "", timeout: float = 45.0) -> Tuple[bool, str]:
        agy_bin = ProjectKAIAgent.find_agy_bin()
        if not agy_bin:
            return False, "CLI `agy` introuvable."
        base_flags = [
            agy_bin,
            "--output-format",
            "text",
            "--print-timeout",
            f"{int(timeout)}s",
            "--disable-slash-commands",
        ]
        prompt_args = [f"--print={prompt_text}"] if prompt_text.startswith("-") else ["-p", prompt_text]
        used_model = bool(model and ProjectKAIAgent._is_valid_agy_model(model))
        cmd = [*base_flags, *(["--model", model] if used_model else []), *prompt_args]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 5.0)
            txt = (proc.stdout or "").strip()
            if proc.returncode == 0 and txt:
                return True, txt
            raw_err = (proc.stderr or txt or f"code {proc.returncode}").strip()
            if used_model and "invalid model selection" in raw_err.lower():
                proc_fb = subprocess.run([*base_flags, *prompt_args], capture_output=True, text=True, timeout=timeout + 5.0)
                fb_txt = (proc_fb.stdout or "").strip()
                if proc_fb.returncode == 0 and fb_txt:
                    return True, fb_txt
                raw_err = (proc_fb.stderr or fb_txt or f"code {proc_fb.returncode}").strip()
            first_lines = [ln.strip() for ln in raw_err.splitlines() if ln.strip()]
            short_err = " | ".join(first_lines[:2]) if first_lines else f"code {proc.returncode}"
            return False, short_err[:220]
        except Exception as exc:
            return False, str(exc)[:220]

    @staticmethod
    def verify_gemini_key(api_key: str, model: str = "gemini-helium", timeout: float = 6.0) -> Tuple[bool, str]:
        key = (api_key or "").strip()
        if not key:
            return False, "Clé API vide."
        mdl = ProjectKAIAgent._normalize_gemini_model(model)
        base_url = os.environ.get("PROJECT_K_GEMINI_BASE_URL", "https://generativelanguage.googleapis.com").rstrip("/")
        url = f"{base_url}/v1beta/models/{mdl}"
        try:
            req = urllib.request.Request(url, headers={"x-goog-api-key": key}, method="GET")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            name = data.get("displayName") or data.get("name") or mdl
            return True, f"Connecté à Google AI Studio ({name})."
        except urllib.error.HTTPError as e:
            if e.code in (400, 401, 403):
                return False, f"Clé API refusée par Google AI ({e.code})."
            return False, f"Erreur HTTP Google AI ({e.code})."
        except Exception as e:
            return False, f"Erreur réseau Google AI : {e}"

    def _is_power_cmd(self, raw_cmd: str) -> bool:
        low = raw_cmd.lower()
        return any(kw in low for kw in self.CRITICAL_POWER_KEYWORDS)

    def process_prompt(self, prompt: str) -> Dict[str, Any]:
        """
        Analyse d'abord les confirmations/annulations par ID, les actions critiques bloquées,
        les commandes directes OS / Thèmes / Fichiers / Réseau, puis interroge le LLM actif.
        """
        text = prompt.strip()
        lower = text.lower()

        # 0. Gestion stricte des confirmations / annulations par ID
        m_confirm = re.match(r"^(?:confirm|confirmer)\s+([a-zA-Z0-9_-]+)$", lower)
        if m_confirm:
            return self.confirm_action(m_confirm.group(1))

        m_cancel = re.match(r"^(?:cancel|annuler)\s+([a-zA-Z0-9_-]+)$", lower)
        if m_cancel:
            return self.cancel_action(m_cancel.group(1))

        if lower in ("confirm", "confirmer", "cancel", "annuler", "ok", "oui", "yes"):
            pending = self.list_pending_confirmations()
            if pending:
                ids = ", ".join(str(it["id"]) for it in pending)
                return {
                    "reply": (
                        f"Confirmation explicite par identifiant requise. "
                        f"Actions en attente : {ids}. Utilise `confirm <id>` ou `cancel <id>`."
                    ),
                    "action_blocked": True,
                    "needs_ui_refresh": False,
                }
            if lower in ("confirm", "confirmer", "cancel", "annuler"):
                return {
                    "reply": "Aucune action en attente. Syntaxe : `confirm <id>` ou `cancel <id>`.",
                    "needs_ui_refresh": False,
                }

        # 1. Actions réseau SSH (restreintes aux cibles configurées + confirmation obligatoire)
        if lower.startswith("ssh "):
            rest = text[4:].strip()
            split_parts = rest.split(None, 1)
            if len(split_parts) < 2 or not split_parts[1].strip():
                return {
                    "ok": False,
                    "action_blocked": True,
                    "reply": "Usage SSH : `ssh <id_cible_ou_host> <commande>`",
                }
            target_ident = split_parts[0].strip("\"'")
            remote_cmd = split_parts[1].strip()
            return self.execute_tool("ssh_exec", {"target": target_ident, "command": remote_cmd})

        # 2. Commandes système explicites (blocage inconditionnel même si require_confirmation_for_critical=False)
        if lower.startswith(("exec ", "exécute ", "execute ", "run ", "cmd ")):
            raw_cmd = text.split(" ", 1)[1].strip()
            if self._is_power_cmd(raw_cmd):
                return self.execute_tool("system_power", {"command": raw_cmd})
            return self.execute_tool("shell_exec", {"command": raw_cmd})

        if self._is_power_cmd(lower):
            return self.execute_tool("system_power", {"command": text})

        # 3. Suppression explicite (toujours bloquée derrière confirmation par ID)
        m_del = re.match(r"^(?:delete|supprime|supprimer|rm)\s+(.+)$", text, flags=re.IGNORECASE)
        if m_del:
            target_arg = m_del.group(1).strip().strip("'\"")
            return self.execute_tool("delete_file", {"path": target_arg})

        # 4. Vérification connectivité cible réseau
        m_ping = re.match(r"^(?:ping|check|test)\s+([a-zA-Z0-9._:-]+)$", lower)
        if m_ping:
            return self.check_target_connectivity(m_ping.group(1))

        # 4b. Contrôle direct des fenêtres & applications OS (zéro latence LLM)
        if re.match(r"^(?:fenêtres|fenetres|windows|liste\s+(?:les\s+)?fenêtres|quelles\s+fenêtres)\??$", lower):
            return self.execute_tool("list_windows")

        m_close = re.match(
            r"^(?:ferme|fermer|quitte|quitter|close)\s+(?:l['’]?(?:app(?:lication)?|onglet|fen[eê]tre)\s+|la\s+(?:fen[eê]tre\s+)?|le\s+)?(.+)$",
            text,
            flags=re.IGNORECASE,
        )
        if m_close:
            tgt = m_close.group(1).strip().strip("'\"")
            if tgt and not self._is_power_cmd(tgt):
                return self.execute_tool("close_window", {"target": tgt})

        m_open = re.match(
            r"^(?:ouvre|ouvrir|lance|lancer|open|launch)\s+(?:l['’]?(?:app(?:lication)?)\s+|le\s+|la\s+)?(.+)$",
            text,
            flags=re.IGNORECASE,
        )
        if m_open:
            app_tgt = m_open.group(1).strip().strip("'\"").lower()
            if app_tgt in _LAUNCH_APP_MAP:
                return self.execute_tool("launch_app", {"app": app_tgt})

        m_focus = re.match(
            r"^(?:focus|affiche|montre|bascule\s+sur)\s+(?:la\s+fenêtre\s+|l['’]?(?:app(?:lication)?)\s+)?(.+)$",
            text,
            flags=re.IGNORECASE,
        )
        if m_focus:
            ftgt = m_focus.group(1).strip().strip("'\"")
            wins = _list_open_windows()
            if wins and _match_windows(ftgt, wins):
                return self.execute_tool("focus_window", {"target": ftgt})

        # 5. Commandes de changement de thème
        for tid, aliases in [
            ("cosmic-telemetry", ["cosmic", "cosmique", "space", "espace", "telemetry", "télémétrie"]),
            ("monochrome-wireframe", ["monochrome", "wireframe", "mono"]),
            ("stealth-glass", ["stealth", "glass", "cyan"]),
            ("neon-hud", ["neon", "néon", "hud", "futuriste"]),
        ]:
            if any(k in lower for k in ["thème", "theme", "style", "passe en", "mets le"]) and any(
                a in lower for a in aliases
            ):
                return self.execute_tool("set_theme", {"theme_id": tid})

        # 6. Changement d'opacité / transparence (0.15..1.0 ou 15%..100%)
        if any(k in lower for k in ["opacité", "opacite", "transparence", "opacity"]):
            m_float = re.search(r"\b(0?\.\d+|1(?:\.0+)?)\b", lower)
            m_pct = re.search(r"\b(\d{1,3})\s*%?", lower)
            op_val: Optional[float] = None
            if m_float and "%" not in lower:
                op_val = float(m_float.group(1))
            elif m_pct:
                num = int(m_pct.group(1))
                op_val = num / 100.0 if num > 1 else float(num)
            if op_val is not None:
                return self.execute_tool("set_opacity", {"opacity": op_val})

        # 7. Bascule de mode de stockage d'un fichier (recherche récursive incluse)
        if any(k in lower for k in ["cloud", "local", "sync", "synchronis"]):
            target_mode = None
            if "cloud" in lower:
                target_mode = "cloud"
            elif "sync" in lower:
                target_mode = "synced"
            elif "local" in lower:
                target_mode = "local"

            if target_mode:
                all_items = self._search_compartments("")
                # Préférence aux noms les plus longs/spécifiques
                all_items.sort(key=lambda it: len(it["name"]), reverse=True)
                for item in all_items:
                    if item["name"].lower() in lower or item["rel_path"].lower() in lower:
                        return self.execute_tool(
                            "set_storage_mode",
                            {"path": item["abs_path"], "mode": target_mode},
                        )

        m_inst = re.match(
            r"^(?:installe|installer|install|ajoute)\s+(?:l['’]?(?:app(?:lication)?|logiciel|paquet)\s+)?([a-zA-Z0-9_.+ -]{2,40})$",
            text,
            flags=re.IGNORECASE,
        )
        if m_inst:
            pkg_tgt = m_inst.group(1).strip().strip("'\"")
            if pkg_tgt and not self._is_power_cmd(pkg_tgt):
                return self.execute_tool("install_app", {"app": pkg_tgt})

        # 8. Appel au LLM configuré (avec délégation optionnelle Super Swarm pour économiser les tokens)
        return self._query_llm(text)

    def _query_llm(self, user_prompt: str) -> Dict[str, Any]:
        cfg = self.get_ai_config()
        if cfg.get("super_swarm_enabled"):
            sw_reply = self._try_super_swarm_ask(user_prompt)
            if sw_reply:
                return {"reply": f"{sw_reply}\n[via Super Swarm éco]", "needs_ui_refresh": False, "via_swarm": True}
        provider = cfg.get("provider", "gemini")
        model = cfg.get("model", self.DEFAULT_GEMINI_MODEL)
        sys_ctx = self._build_system_context()

        if provider == "agy":
            full_prompt = f"{sys_ctx}\n\nUtilisateur: {user_prompt}"
            ok_agy, reply_or_err = self._query_agy_cli(full_prompt, model=model)
            if ok_agy:
                return {"reply": reply_or_err, "needs_ui_refresh": False}
            return {
                "reply": (
                    f"[Compte Google (`agy`) non actif : {reply_or_err}]\n"
                    "Clique sur ⚡ compte → Ouvrir connexion Google (`agy login`), ou active la clé Gemini / Ollama."
                ),
                "needs_ui_refresh": False,
            }

        elif provider == "gemini":
            api_key = cfg.get("api_key") or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
            mdl = self._normalize_gemini_model(model)
            if not api_key:
                return {
                    "reply": (
                        f"[Mode Local Actif • {provider.upper()} ({mdl}) non connecté]\n"
                        "Commandes directes dispo : « ferme zen », « ouvre perf », « fenêtres », « thème cosmic/neon/mono », « copie ... », « exec ... ».\n"
                        "Renseigne `GEMINI_API_KEY`, ou connecte Google (`agy login`) / Super_Swarm via ⚡ compte."
                    ),
                    "needs_ui_refresh": False,
                }
            base_url = os.environ.get("PROJECT_K_GEMINI_BASE_URL", "https://generativelanguage.googleapis.com").rstrip("/")
            url = f"{base_url}/v1/interactions"
            payload = {
                "model": mdl,
                "system_instruction": sys_ctx,
                "input": user_prompt,
                "store": False,
            }
            try:
                req = urllib.request.Request(
                    url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "x-goog-api-key": api_key,
                        "Api-Revision": "2026-05-20",
                    },
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=15) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    ans = self._extract_interaction_text(data)
                    if ans:
                        return {"reply": ans, "needs_ui_refresh": False}
                    return {"reply": "Réponse Gemini vide.", "needs_ui_refresh": False}
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, json.JSONDecodeError, ValueError) as e:
                return {"reply": f"Erreur API Gemini : {e}", "needs_ui_refresh": False}

        elif provider == "ollama":
            base = str(cfg.get("ollama_url", "http://127.0.0.1:11434")).rstrip("/")
            url = f"{base}/api/generate"
            payload = {
                "model": model,
                "prompt": f"{sys_ctx}\n\nUtilisateur: {user_prompt}\nAssistant:",
                "stream": False,
            }
            try:
                req = urllib.request.Request(
                    url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=20) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    return {"reply": str(data.get("response", "")).strip(), "needs_ui_refresh": False}
            except Exception as e:
                return {"reply": f"Ollama local non joignable sur {base} ({e}).", "needs_ui_refresh": False}

        elif provider == "openai":
            base_url = str(cfg.get("openai_base_url") or "https://api.openai.com/v1").rstrip("/")
            api_key = cfg.get("openai_api_key") or cfg.get("api_key") or os.environ.get("OPENAI_API_KEY") or ""
            if not api_key and base_url.startswith("https://api.openai.com"):
                return {
                    "reply": (
                        f"[Mode Local Actif • {provider.upper()} ({model}) non connecté]\n"
                        "Commandes directes dispo : « ferme zen », « ouvre perf », « fenêtres », « thème cosmic/neon/mono », « copie ... », « exec ... ».\n"
                        "Renseigne `OPENAI_API_KEY`, ou connecte Google (`agy login`) / Super_Swarm via ⚡ compte."
                    ),
                    "needs_ui_refresh": False,
                }
            url = f"{base_url}/chat/completions"
            headers = {"Content-Type": "application/json"}
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"
            payload = {
                "model": model,
                "messages": [
                    {"role": "system", "content": sys_ctx},
                    {"role": "user", "content": user_prompt},
                ],
            }
            try:
                req = urllib.request.Request(
                    url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers=headers,
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=20) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    choices = data.get("choices") or []
                    if choices:
                        msg = choices[0].get("message") or {}
                        content = msg.get("content", "")
                        return {"reply": str(content).strip(), "needs_ui_refresh": False}
                    return {"reply": "Réponse OpenAI vide.", "needs_ui_refresh": False}
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, json.JSONDecodeError, ValueError, KeyError, IndexError) as e:
                return {"reply": f"Erreur API OpenAI : {e}", "needs_ui_refresh": False}

        return {
            "reply": f"Provider `{provider}` inconnu.",
            "needs_ui_refresh": False,
        }

    def process_chat(
        self,
        prompt: str,
        history: Optional[List[Dict[str, str]]] = None,
    ) -> Dict[str, Any]:
        """Conversation fluide multi-tours avec exécution optionnelle `[PK_ACTION:{...}]`."""
        text = prompt.strip()
        if not text:
            return {"reply": "", "needs_ui_refresh": False}

        # 1. Routage rapide local sans latence LLM pour confirmations & commandes OS directes
        low = text.lower()
        if (
            re.match(r"^(?:confirm|confirmer|cancel|annuler)\b", low)
            or low in ("ok", "oui", "yes")
            or re.match(r"^(?:fenêtres|fenetres|windows|liste\s+(?:les\s+)?fenêtres|quelles\s+fenêtres)\??$", low)
            or re.match(r"^(?:ferme|fermer|quitte|quitter|close)\s+", low)
            or re.match(r"^(?:ouvre|ouvrir|lance|lancer|open|launch)\s+(?:l['’]?(?:app(?:lication)?)\s+|le\s+|la\s+)?(?:" + "|".join(re.escape(k) for k in _LAUNCH_APP_MAP) + r")$", low)
            or re.match(r"^(?:focus|affiche|montre|bascule\s+sur)\s+", low)
            or low.startswith(("ssh ", "exec ", "exécute ", "execute ", "run ", "cmd ", "delete ", "supprime ", "supprimer ", "rm ", "ping ", "check "))
            or any(k in low for k in ("thème", "theme", "opacité", "opacite", "transparence", "opacity"))
        ):
            return self.process_prompt(text)

        # Raccourcis directs presse-papier / écriture locale rapide
        if low.startswith(("copie ", "copy ")):
            to_copy = text.split(" ", 1)[1].strip()
            return self.execute_tool("clipboard_copy", {"text": to_copy})
        if low in ("presse-papier", "clipboard", "colle", "paste"):
            return self.execute_tool("clipboard_read", {})

        cfg = self.get_ai_config()
        provider = cfg.get("provider", "gemini")
        model = cfg.get("model", self.DEFAULT_GEMINI_MODEL)
        sys_ctx = self._build_system_context()
        turns = list(history or [])[-12:]

        raw_reply = ""
        if provider == "agy":
            hist_lines: List[str] = []
            for m in turns:
                role = "Assistant" if m.get("role") in ("assistant", "model") else "Utilisateur"
                msg_txt = str(m.get("text") or m.get("content") or "").strip()
                if msg_txt:
                    hist_lines.append(f"{role}: {msg_txt}")
            hist_block = ("\nHistorique récent:\n" + "\n".join(hist_lines)) if hist_lines else ""
            full_prompt = f"{sys_ctx}{hist_block}\n\nUtilisateur: {text}"
            ok_agy, reply_or_err = self._query_agy_cli(full_prompt, model=model)
            if ok_agy:
                raw_reply = reply_or_err
            else:
                return {
                    "reply": (
                        f"[Compte Google (`agy`) non actif : {reply_or_err}]\n"
                        "Clique sur ⚡ compte → Ouvrir connexion Google (`agy login`), ou bascule sur Super_Swarm."
                    ),
                    "needs_ui_refresh": False,
                }

        elif provider == "gemini":
            api_key = cfg.get("api_key") or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
            if not api_key:
                return self._query_llm(text)
            mdl = self._normalize_gemini_model(model)
            if turns:
                input_steps: List[Dict[str, Any]] = []
                for m in turns:
                    step_type = "model_output" if m.get("role") in ("assistant", "model") else "user_input"
                    msg_txt = str(m.get("text") or m.get("content") or "").strip()
                    if msg_txt:
                        input_steps.append({"type": step_type, "content": [{"type": "text", "text": msg_txt}]})
                input_steps.append({"type": "user_input", "content": [{"type": "text", "text": text}]})
                req_input: Any = input_steps
            else:
                req_input = text
            base_url = os.environ.get("PROJECT_K_GEMINI_BASE_URL", "https://generativelanguage.googleapis.com").rstrip("/")
            url = f"{base_url}/v1/interactions"
            payload = {
                "model": mdl,
                "system_instruction": sys_ctx,
                "input": req_input,
                "store": False,
            }
            try:
                req = urllib.request.Request(
                    url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "x-goog-api-key": api_key,
                        "Api-Revision": "2026-05-20",
                    },
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=18) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                raw_reply = self._extract_interaction_text(data)
            except Exception as e:
                return {"reply": f"Erreur API Gemini : {e}", "needs_ui_refresh": False}
        elif provider == "openai":
            base_url = str(cfg.get("openai_base_url") or "https://api.openai.com/v1").rstrip("/")
            api_key = cfg.get("openai_api_key") or cfg.get("api_key") or os.environ.get("OPENAI_API_KEY") or ""
            if not api_key and base_url.startswith("https://api.openai.com"):
                return self._query_llm(text)
            messages: List[Dict[str, str]] = [{"role": "system", "content": sys_ctx}]
            for m in turns:
                role = "assistant" if m.get("role") in ("assistant", "model") else "user"
                msg_txt = str(m.get("text") or m.get("content") or "").strip()
                if msg_txt:
                    messages.append({"role": role, "content": msg_txt})
            messages.append({"role": "user", "content": text})
            headers = {"Content-Type": "application/json"}
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"
            try:
                req = urllib.request.Request(
                    f"{base_url}/chat/completions",
                    data=json.dumps({"model": model, "messages": messages}).encode("utf-8"),
                    headers=headers,
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=20) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                choices = data.get("choices") or []
                if choices:
                    raw_reply = str((choices[0].get("message") or {}).get("content", "")).strip()
            except Exception as e:
                return {"reply": f"Erreur API OpenAI : {e}", "needs_ui_refresh": False}
        else:
            # Ollama / repli
            return self._query_llm(text)

        if not raw_reply:
            return {"reply": "Réponse vide du modèle.", "needs_ui_refresh": False}

        # Extraction sécurisée d'une éventuelle directive [PK_ACTION:{...}]
        action_match = re.search(r"\[PK_ACTION:(\{.*?\})\]", raw_reply, re.DOTALL)
        if not action_match:
            return {"reply": raw_reply, "needs_ui_refresh": False}

        clean_text = (raw_reply[: action_match.start()] + raw_reply[action_match.end() :]).strip()
        try:
            act_obj = json.loads(action_match.group(1))
            tool = str(act_obj.get("tool") or "").strip()
            params = act_obj.get("params") if isinstance(act_obj.get("params"), dict) else {}
            tool_res = self.execute_tool(tool, params)
            combined = f"{clean_text}\n\n[{tool}] {tool_res.get('reply', '')}".strip()
            out = dict(tool_res)
            out["reply"] = combined
            return out
        except Exception:
            return {"reply": clean_text or raw_reply, "needs_ui_refresh": False}
