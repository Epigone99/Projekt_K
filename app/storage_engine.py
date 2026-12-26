#!/usr/bin/env python3
"""
Project_K — Moteur de Fichiers, Épinglés & Associations d'Applications + Stockage Hybride.
Supporte :
  - Navigation complète dans tout le système de fichiers Linux
  - Gestion complète des éléments épinglés à gauche (dossiers OU fichiers : ajouter, renommer, changer cible, monter/descendre, retirer)
  - Choix et mémorisation de l'application d'ouverture par fichier / extension / type (éditeur intégré, nvim terminal, VS Code, mpv, evince, xdg-open, commande custom)
  - Modes Local / Cloud seul / Synchronisé avec chiffrement AEAD (AES-GCM) Master Password + pont Rclone
"""

import base64
import hashlib
import hmac
import json
import mimetypes
import os
import shlex
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.theme_engine import (
    PROJECT_ROOT,
    _env_truthy,
    atomic_update_json,
    atomic_write_json,
    default_settings_dict,
    locked_read_json,
)

CONFIG_PATH = PROJECT_ROOT / "config" / "settings.json"
STATE_PATH = PROJECT_ROOT / "config" / "storage_state.json"


class VaultLockedError(PermissionError):
    """Levée lorsqu'une opération chiffrée est tentée sur un coffre verrouillé."""


def _default_state_dict() -> Dict[str, Any]:
    return {
        "files": {},
        "master_salt": None,
        "master_verifier": None,
        "master_kdf_iterations": 210_000,
        "last_sync": None,
        "pending_confirmations": [],
    }


class StorageEngine:
    MODES = ("local", "cloud", "synced")
    MODE_LABELS = {
        "local": "◈ LOCAL PC",
        "cloud": "☁ CLOUD SEUL",
        "synced": "⇄ SYNCHRONISÉ",
    }

    KNOWN_OPENERS = [
        ("kitty:nvim", "nvim (nouvelle fenêtre Kitty)"),
        ("kitty:vim", "vim (nouvelle fenêtre Kitty)"),
        ("kitty:nano", "nano (nouvelle fenêtre Kitty)"),
        ("pk-vault", "Project_K Vault (coffre autonome .pkv / .kdbx)"),
        ("pk-view", "Project_K Viewer minimaliste (PDF / DOCX / Image / Table / Code)"),
        ("code", "VS Code (code)"),
        ("builtin", "éditeur rapide intégré Project_K"),
        ("term:nvim", "nvim (dans le terminal intégré)"),
        ("term:vim", "vim (dans le terminal intégré)"),
        ("term:nano", "nano (dans le terminal intégré)"),
        ("gnome-text-editor", "Éditeur de texte GNOME"),
        ("evince", "Evince (PDF)"),
        ("mpv", "MPV (Média)"),
        ("vlc", "VLC (Média)"),
        ("firefox", "Firefox"),
        ("xdg-open", "Défaut système (xdg-open)"),
    ]

    ENC_PREFIX_V2 = b"PKENC2:"
    ENC_PREFIX_V1 = b"PKENC1:"
    PBKDF2_ITERATIONS = 210_000
    LEGACY_PBKDF2_ITERATIONS = 120_000
    SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "target", "build", ".cache"}

    def __init__(
        self,
        config_path: Optional[Union[str, Path]] = None,
        state_path: Optional[Union[str, Path]] = None,
        vault_dir: Optional[Union[str, Path]] = None,
        gdrive_dir: Optional[Union[str, Path]] = None,
        compartments_root: Optional[Union[str, Path]] = None,
        rclone_config: Optional[Union[str, Path]] = None,
        trash_dir: Optional[Union[str, Path]] = None,
        enable_mount_cleanup: Optional[bool] = None,
        dry_run: Optional[bool] = None,
    ) -> None:
        cfg_val = config_path or os.environ.get("PROJECT_K_CONFIG_PATH") or CONFIG_PATH
        st_val = state_path or os.environ.get("PROJECT_K_STATE_PATH") or STATE_PATH
        self.config_path = Path(os.path.expanduser(str(cfg_val))).resolve()
        self.state_path = Path(os.path.expanduser(str(st_val))).resolve()

        self.settings = self._load_settings()
        cloud_cfg = self.settings.get("cloud_backend")
        if not isinstance(cloud_cfg, dict):
            cloud_cfg = {}

        root_val = (
            compartments_root
            or os.environ.get("PROJECT_K_COMPARTMENTS_ROOT")
            or self.settings.get("compartments_root")
            or "~/Project_K_Data"
        )
        vault_val = (
            vault_dir
            or os.environ.get("PROJECT_K_VAULT_DIR")
            or cloud_cfg.get("fallback_vault_dir")
            or "~/.local/share/project_k/cloud_vault"
        )
        gdrive_val = (
            gdrive_dir
            or os.environ.get("PROJECT_K_GDRIVE_DIR")
            or cloud_cfg.get("gdrive_mount_dir")
            or "~/GoogleDrive"
        )

        self.root_dir = Path(os.path.expanduser(str(root_val))).resolve()
        self.vault_dir = Path(os.path.expanduser(str(vault_val))).resolve()
        self.gdrive_dir = Path(os.path.expanduser(str(gdrive_val))).resolve()
        self._rclone_config_override: Optional[Path] = (
            Path(os.path.expanduser(str(rclone_config))).resolve() if rclone_config else None
        )

        self.dry_run = bool(dry_run) if dry_run is not None else _env_truthy("PROJECT_K_DRY_RUN")
        if enable_mount_cleanup is not None:
            self.enable_mount_cleanup = bool(enable_mount_cleanup)
        else:
            self.enable_mount_cleanup = (
                not _env_truthy("PROJECT_K_SKIP_FUSERMOUNT") and not self.dry_run
            )

        isolated = any(
            x is not None
            for x in (config_path, state_path, vault_dir, gdrive_dir, compartments_root, rclone_config)
        ) or any(
            bool(os.environ.get(k))
            for k in (
                "PROJECT_K_CONFIG_PATH",
                "PROJECT_K_STATE_PATH",
                "PROJECT_K_VAULT_DIR",
                "PROJECT_K_GDRIVE_DIR",
                "PROJECT_K_COMPARTMENTS_ROOT",
                "RCLONE_CONFIG",
            )
        )
        self.isolated = isolated
        if trash_dir is not None:
            trash_val: Union[str, Path] = trash_dir
        elif os.environ.get("PROJECT_K_TRASH_DIR"):
            trash_val = os.environ["PROJECT_K_TRASH_DIR"]
        elif isolated:
            trash_val = self.vault_dir.parent / ".trash"
        else:
            trash_val = "~/.local/share/Trash/files"
        self.trash_dir = Path(os.path.expanduser(str(trash_val))).resolve()

        self.state = self._load_state()
        self.master_key: Optional[bytes] = None
        self.ensure_structure()

    def get_machine_name(self) -> str:
        """Retourne l'identifiant unique de cette machine pour organiser le Cloud par PC."""
        cloud_cfg = self.settings.get("cloud_backend")
        raw = cloud_cfg.get("machine_name") if isinstance(cloud_cfg, dict) else None
        name = str(raw or "").strip().strip("/")
        if not name:
            import socket

            name = socket.gethostname().strip() or "PC_Default"
        return "".join(ch if (ch.isalnum() or ch in ("-", "_", ".")) else "_" for ch in name)

    def _ensure_auto_key_if_no_password(self) -> None:
        """Déverrouille automatiquement avec la clé machine par défaut si aucun Master Password n'a été défini."""
        if not self.is_unlocked() and not self.has_master_password():
            self.master_key = hashlib.sha256(b"PROJECT_K_DEFAULT_KEY").digest()

    def _load_settings(self) -> Dict[str, Any]:
        return locked_read_json(self.config_path, default_settings_dict)

    def _save_settings(self) -> None:
        atomic_write_json(self.config_path, self.settings)

    def _update_settings(
        self, updater: Callable[[Dict[str, Any]], Optional[Dict[str, Any]]]
    ) -> Dict[str, Any]:
        self.settings = atomic_update_json(
            self.config_path,
            updater,
            default_factory=default_settings_dict,
        )
        return self.settings

    def _load_state(self) -> Dict[str, Any]:
        return locked_read_json(self.state_path, _default_state_dict)

    def _save_state(self) -> None:
        atomic_write_json(self.state_path, self.state, mode=0o600)

    def _update_state(
        self, updater: Callable[[Dict[str, Any]], Optional[Dict[str, Any]]]
    ) -> Dict[str, Any]:
        self.state = atomic_update_json(
            self.state_path,
            updater,
            default_factory=_default_state_dict,
            mode=0o600,
        )
        return self.state

    # --- Master Password & Chiffrement AEAD ---
    def has_master_password(self) -> bool:
        self.state = self._load_state()
        return bool(self.state.get("master_salt") and self.state.get("master_verifier"))

    def is_unlocked(self) -> bool:
        return self.master_key is not None

    def lock(self) -> None:
        self.master_key = None

    def _derive_key(self, password: str, salt: bytes, iterations: int) -> bytes:
        return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations, dklen=32)

    def set_master_password(
        self, password: str, old_password: Optional[str] = None
    ) -> Tuple[bool, str]:
        if not password:
            return False, "Le Master Password ne peut pas être vide."

        self.state = self._load_state()
        had_password = bool(self.state.get("master_salt") and self.state.get("master_verifier"))
        if had_password:
            if old_password is not None:
                old_salt = base64.b64decode(self.state["master_salt"])
                old_iters = int(
                    self.state.get("master_kdf_iterations") or self.LEGACY_PBKDF2_ITERATIONS
                )
                old_key = self._derive_key(old_password, old_salt, old_iters)
                old_verifier = hmac.new(old_key, b"PROJECT_K_VERIFIER", hashlib.sha256).hexdigest()
                if not hmac.compare_digest(old_verifier, self.state["master_verifier"]):
                    return False, "Ancien Master Password incorrect."
                self.master_key = old_key
            elif not self.is_unlocked():
                return (
                    False,
                    "Coffre verrouillé : déverrouillez d'abord ou fournissez l'ancien mot de passe.",
                )

        new_salt = os.urandom(16)
        new_key = self._derive_key(password, new_salt, self.PBKDF2_ITERATIONS)
        new_verifier = hmac.new(new_key, b"PROJECT_K_VERIFIER", hashlib.sha256).hexdigest()

        if not had_password and self.master_key is None:
            self.master_key = hashlib.sha256(b"PROJECT_K_DEFAULT_KEY").digest()

        # Re-chiffre les objets existants dans le coffre local si déverrouillé
        if self.master_key is not None and self.vault_dir.exists():
            reencrypted: List[Tuple[Path, bytes]] = []
            for vp in self.vault_dir.rglob("*.pkvault"):
                if vp.is_file():
                    plaintext = self.decrypt_blob(vp.read_bytes())
                    nonce = os.urandom(12)
                    ct = AESGCM(new_key).encrypt(nonce, plaintext, b"PKENC2")
                    reencrypted.append((vp, self.ENC_PREFIX_V2 + nonce + ct))
            for vp, new_payload in reencrypted:
                vp.write_bytes(new_payload)

        salt_b64 = base64.b64encode(new_salt).decode("ascii")

        def _commit_pw(st: Dict[str, Any]) -> None:
            st["master_salt"] = salt_b64
            st["master_verifier"] = new_verifier
            st["master_kdf_iterations"] = self.PBKDF2_ITERATIONS

        self._update_state(_commit_pw)
        self.master_key = new_key
        msg = (
            "Master Password mis à jour et coffre re-chiffré."
            if had_password
            else "Master Password initialisé et coffre déverrouillé."
        )
        return True, msg

    def unlock(self, password: str) -> Tuple[bool, str]:
        if not password:
            return False, "Le Master Password ne peut pas être vide."
        self.state = self._load_state()
        if not (self.state.get("master_salt") and self.state.get("master_verifier")):
            return False, "Aucun Master Password configuré."
        salt = base64.b64decode(self.state["master_salt"])
        iters = int(self.state.get("master_kdf_iterations") or self.LEGACY_PBKDF2_ITERATIONS)
        key = self._derive_key(password, salt, iters)
        verifier = hmac.new(key, b"PROJECT_K_VERIFIER", hashlib.sha256).hexdigest()
        if hmac.compare_digest(verifier, self.state["master_verifier"]):
            self.master_key = key
            return True, "Coffre chiffré déverrouillé."
        return False, "Master Password incorrect."

    def set_or_unlock_master_password(self, password: str) -> Tuple[bool, str]:
        if not password:
            return False, "Le Master Password ne peut pas être vide."
        if not self.has_master_password():
            return self.set_master_password(password)
        return self.unlock(password)

    def _legacy_xor_cipher(self, data: bytes, nonce: bytes, key: bytes) -> bytes:
        chunks: List[bytes] = []
        block_idx = 0
        for offset in range(0, len(data), 32):
            chunk = data[offset : offset + 32]
            clen = len(chunk)
            keystream = hmac.new(
                key, nonce + block_idx.to_bytes(8, "big"), hashlib.sha256
            ).digest()[:clen]
            xored = (int.from_bytes(chunk, "big") ^ int.from_bytes(keystream, "big")).to_bytes(
                clen, "big"
            )
            chunks.append(xored)
            block_idx += 1
        return b"".join(chunks)

    def encrypt_blob(self, plaintext: bytes) -> bytes:
        if not self.is_unlocked():
            raise VaultLockedError(
                "Coffre verrouillé : déverrouillez ou configurez le Master Password avant de chiffrer."
            )
        assert self.master_key is not None
        nonce = os.urandom(12)
        ciphertext = AESGCM(self.master_key).encrypt(nonce, plaintext, b"PKENC2")
        return self.ENC_PREFIX_V2 + nonce + ciphertext

    def decrypt_blob(self, payload: bytes) -> bytes:
        if self.has_master_password() and not self.is_unlocked():
            raise VaultLockedError(
                "Coffre verrouillé : Master Password requis pour déchiffrer."
            )

        if payload.startswith(self.ENC_PREFIX_V2):
            if not self.is_unlocked():
                raise VaultLockedError("Coffre verrouillé : clé maître absente.")
            assert self.master_key is not None
            body = payload[len(self.ENC_PREFIX_V2) :]
            if len(body) < 12 + 16:
                raise ValueError("Données PKENC2 corrompues ou tronquées.")
            nonce = body[:12]
            ciphertext = body[12:]
            return AESGCM(self.master_key).decrypt(nonce, ciphertext, b"PKENC2")

        if payload.startswith(self.ENC_PREFIX_V1):
            body = payload[len(self.ENC_PREFIX_V1) :]
            if len(body) < 16:
                raise ValueError("Données PKENC1 tronquées.")
            nonce = body[:16]
            ciphertext = body[16:]
            key = (
                self.master_key
                if self.master_key is not None
                else hashlib.sha256(b"PROJECT_K_DEFAULT_KEY").digest()
            )
            return self._legacy_xor_cipher(ciphertext, nonce, key)

        raise ValueError("Format de coffre inconnu (en-tête PKENC2/PKENC1 attendu).")

    # --- Épinglés à Gauche (Dossiers OU Fichiers) ---
    def ensure_structure(self) -> None:
        self.root_dir.mkdir(parents=True, exist_ok=True)
        self.vault_dir.mkdir(parents=True, exist_ok=True)
        (self.root_dir / "coffre").mkdir(parents=True, exist_ok=True)
        self.ensure_gdrive_mounted()
        if not self.isolated and not self.dry_run:
            self._ensure_machine_cloud_hierarchy()

    def _ensure_machine_cloud_hierarchy(self) -> None:
        """Organise ~/GoogleDrive/<MachineName>/<SousDossiers> pour chaque PC."""
        try:
            machine = self.get_machine_name()
            machine_dir = self.gdrive_dir / machine
            machine_dir.mkdir(parents=True, exist_ok=True)

            # Crée l'arborescence des dossiers épinglés locaux sous ~/GoogleDrive/<MachineName>/
            home_resolved = Path.home().resolve()
            gdrive_resolved = self.gdrive_dir.resolve()
            raw_comps = self.settings.get("compartments")
            comps = raw_comps if isinstance(raw_comps, list) else []
            for comp in comps:
                if not isinstance(comp, dict) or comp.get("is_file"):
                    continue
                raw_path = comp.get("path")
                if not raw_path:
                    continue
                cpath = Path(os.path.expanduser(str(raw_path))).resolve()
                if str(cpath).startswith(str(gdrive_resolved)):
                    continue
                try:
                    rel_home = cpath.relative_to(home_resolved)
                    if str(rel_home) not in ("", "."):
                        (machine_dir / rel_home).mkdir(parents=True, exist_ok=True)
                except ValueError:
                    pass
        except Exception:
            pass

    def ensure_gdrive_mounted(self) -> bool:
        """Prépare le dossier GoogleDrive sans montage FUSE bloquant."""
        gdrive_dir = self.gdrive_dir
        if not self.enable_mount_cleanup:
            gdrive_dir.mkdir(parents=True, exist_ok=True)
            return True
        try:
            if os.path.ismount(str(gdrive_dir)):
                subprocess.run(
                    ["fusermount", "-uz", str(gdrive_dir)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            gdrive_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            subprocess.run(
                ["fusermount", "-uz", str(gdrive_dir)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            gdrive_dir.mkdir(parents=True, exist_ok=True)
        return True

    @property
    def compartments(self) -> List[Dict[str, Any]]:
        return self.get_compartments()

    def get_compartments(self) -> List[Dict[str, Any]]:
        self.settings = self._load_settings()
        result = []
        raw_comps = self.settings.get("compartments")
        comps = raw_comps if isinstance(raw_comps, list) else []
        for comp in comps:
            if not isinstance(comp, dict):
                continue
            raw_path = comp.get("path")
            if raw_path:
                cpath = Path(os.path.expanduser(raw_path)).resolve()
            else:
                cpath = (self.root_dir / comp["id"]).resolve()
            item = dict(comp)
            item["path"] = str(cpath)
            stub_exists = self._stub_path(cpath).exists()
            exists = cpath.exists() or stub_exists
            if cpath.exists():
                is_file = cpath.is_file()
            elif stub_exists:
                is_file = True
            else:
                is_file = bool(comp.get("is_file", False))
            item["is_file"] = is_file
            item["exists"] = exists
            result.append(item)
        return result

    def get_compartment_path(self, comp_id: str) -> Path:
        for c in self.get_compartments():
            if c["id"] == comp_id:
                return Path(c["path"])
        return Path.home()

    def is_pinned(self, target_path: Union[str, Path]) -> Optional[str]:
        if not target_path:
            return None
        resolved = str(Path(os.path.expanduser(str(target_path))).resolve())
        for c in self.get_compartments():
            if c["path"] == resolved:
                return c["id"]
        return None

    def add_compartment(
        self,
        comp_id: str,
        name: str,
        path: Optional[str] = None,
        default_mode: str = "local",
        is_file: Optional[bool] = None,
    ) -> Dict[str, Any]:
        base_id = "".join(ch for ch in comp_id.lower().replace(" ", "_") if ch.isalnum() or ch == "_")
        if not base_id:
            base_id = f"pin_{int(time.time())}"

        target_path = (
            Path(os.path.expanduser(path)).resolve() if path else (self.root_dir / base_id).resolve()
        )
        if target_path.exists():
            detected_is_file = target_path.is_file()
        elif self._stub_path(target_path).exists():
            detected_is_file = True
        elif is_file is not None:
            detected_is_file = bool(is_file)
        elif path and not str(path).endswith(("/", os.sep)) and bool(target_path.suffix):
            detected_is_file = True
        else:
            detected_is_file = False

        if not detected_is_file and not target_path.exists() and not self._stub_path(target_path).exists():
            target_path.mkdir(parents=True, exist_ok=True)

        result_holder: List[Dict[str, Any]] = []

        def _apply(data: Dict[str, Any]) -> None:
            comps = data.get("compartments")
            if not isinstance(comps, list):
                comps = []
                data["compartments"] = comps
            for existing in comps:
                if not isinstance(existing, dict):
                    continue
                ex_raw = existing.get("path", "")
                ex_path = Path(os.path.expanduser(ex_raw)).resolve() if ex_raw else None
                if ex_path == target_path:
                    existing["name"] = name.lower()
                    existing["path"] = str(target_path)
                    existing["is_file"] = detected_is_file
                    result_holder.append(dict(existing))
                    return

            existing_ids = {c.get("id") for c in comps}
            clean_id = base_id
            idx = 2
            while clean_id in existing_ids:
                clean_id = f"{base_id}_{idx}"
                idx += 1

            new_comp = {
                "id": clean_id,
                "name": name.lower(),
                "path": str(target_path),
                "is_file": detected_is_file,
                "default_mode": default_mode if default_mode in self.MODES else "local",
                "description": f"Épinglé ({target_path})",
            }
            comps.append(new_comp)
            result_holder.append(dict(new_comp))

        self._update_settings(_apply)
        return result_holder[0]

    def update_compartment(
        self, comp_id: str, new_name: Optional[str] = None, new_path: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        result_holder: List[Optional[Dict[str, Any]]] = [None]

        def _apply(data: Dict[str, Any]) -> None:
            comps = data.get("compartments")
            if not isinstance(comps, list):
                data["compartments"] = []
                return
            for c in comps:
                if not isinstance(c, dict):
                    continue
                if c.get("id") == comp_id:
                    if new_name:
                        c["name"] = new_name.strip().lower()
                    if new_path:
                        resolved = Path(os.path.expanduser(new_path.strip())).resolve()
                        c["path"] = str(resolved)
                        if resolved.exists():
                            c["is_file"] = resolved.is_file()
                        elif self._stub_path(resolved).exists():
                            c["is_file"] = True
                    result_holder[0] = dict(c)
                    return

        self._update_settings(_apply)
        return result_holder[0]

    def move_compartment(self, comp_id: str, delta: int) -> None:
        """Déplace un élément épinglé vers le haut (delta=-1) ou vers le bas (delta=+1)."""
        def _apply(data: Dict[str, Any]) -> None:
            comps = data.get("compartments")
            if not isinstance(comps, list):
                data["compartments"] = []
                return
            idx = next((i for i, c in enumerate(comps) if isinstance(c, dict) and c.get("id") == comp_id), None)
            if idx is None:
                return
            new_idx = max(0, min(len(comps) - 1, idx + delta))
            if new_idx != idx:
                comps[idx], comps[new_idx] = comps[new_idx], comps[idx]
                data["compartments"] = comps

        self._update_settings(_apply)

    def remove_compartment(self, comp_id: str) -> None:
        def _apply(data: Dict[str, Any]) -> None:
            comps = data.get("compartments")
            if not isinstance(comps, list):
                data["compartments"] = []
                return
            data["compartments"] = [
                c for c in comps if isinstance(c, dict) and c.get("id") != comp_id
            ]

        self._update_settings(_apply)

    # --- Applications d'Ouverture ("Ouvrir avec..." & Associations par Extension / Fichier) ---
    def get_available_openers(self) -> List[Tuple[str, str]]:
        """Retourne les applications disponibles sur la machine."""
        result: List[Tuple[str, str]] = []
        for oid, label in self.KNOWN_OPENERS:
            if oid in ("builtin", "pk-view", "pk-vault"):
                result.append((oid, label))
            elif oid.startswith("term:"):
                bin_name = oid.split(":", 1)[1]
                if shutil.which(bin_name):
                    result.append((oid, label))
            elif oid.startswith("kitty:"):
                bin_name = oid.split(":", 1)[1]
                if shutil.which("kitty") and shutil.which(bin_name):
                    result.append((oid, label))
            else:
                if shutil.which(oid):
                    result.append((oid, label))
        return result

    @property
    def file_openers(self) -> Dict[str, Any]:
        return self.get_file_openers_config()

    def get_file_openers_config(self) -> Dict[str, Any]:
        self.settings = self._load_settings()
        cfg = self.settings.get("file_openers")
        if not isinstance(cfg, dict):
            cfg = {}
            self.settings["file_openers"] = cfg
        cfg.setdefault("default_text", "builtin")
        cfg.setdefault("default_other", "xdg-open")
        if not isinstance(cfg.get("extensions"), dict):
            cfg["extensions"] = {}
        if not isinstance(cfg.get("files"), dict):
            cfg["files"] = {}
        return cfg

    def get_default_text_opener(self) -> str:
        return self.get_file_openers_config().get("default_text", "builtin")

    def set_default_text_opener(self, opener_id: str) -> None:
        def _apply(data: Dict[str, Any]) -> None:
            cfg = data.get("file_openers")
            if not isinstance(cfg, dict):
                cfg = {"default_text": "builtin", "default_other": "xdg-open", "extensions": {}, "files": {}}
                data["file_openers"] = cfg
            cfg["default_text"] = opener_id.strip()

        self._update_settings(_apply)

    def set_extension_opener(self, ext: str, opener_id: str) -> None:
        clean_ext = ext.lower().strip()
        if not clean_ext.startswith("."):
            clean_ext = "." + clean_ext
        clean_opener = (opener_id or "").strip()

        def _apply(data: Dict[str, Any]) -> None:
            cfg = data.get("file_openers")
            if not isinstance(cfg, dict):
                cfg = {"default_text": "builtin", "default_other": "xdg-open", "extensions": {}, "files": {}}
                data["file_openers"] = cfg
            exts = cfg.get("extensions")
            if not isinstance(exts, dict):
                exts = {}
                cfg["extensions"] = exts
            if not clean_opener:
                exts.pop(clean_ext, None)
            else:
                exts[clean_ext] = clean_opener

        self._update_settings(_apply)

    def set_file_opener(self, item_path: Union[str, Path], opener_id: str) -> None:
        resolved_path, key = self._normalize_key(item_path)
        resolved = str(resolved_path)
        clean_opener = (opener_id or "").strip()

        def _apply(data: Dict[str, Any]) -> None:
            cfg = data.get("file_openers")
            if not isinstance(cfg, dict):
                cfg = {"default_text": "builtin", "default_other": "xdg-open", "extensions": {}, "files": {}}
                data["file_openers"] = cfg
            files_map = cfg.get("files")
            if not isinstance(files_map, dict):
                files_map = {}
                cfg["files"] = files_map
            if not clean_opener:
                for cand in (resolved, key, str(item_path)):
                    files_map.pop(cand, None)
            else:
                files_map[resolved] = clean_opener

        self._update_settings(_apply)

    def get_opener_for_file(self, item_path: Union[str, Path]) -> str:
        p = Path(os.path.expanduser(str(item_path)))
        resolved, key = self._normalize_key(p)
        cfg = self.get_file_openers_config()
        files_map = cfg.get("files", {})
        for candidate in (str(resolved), key, str(p), str(item_path)):
            if candidate in files_map:
                return files_map[candidate]

        ext = resolved.suffix.lower()
        ext_map = cfg.get("extensions", {})
        if ext and ext in ext_map:
            return ext_map[ext]
        if ext == ".pkv":
            return "pk-vault"
        if self.is_text_file(resolved):
            return cfg.get("default_text", "builtin")
        return cfg.get("default_other", "xdg-open")

    def ensure_local_for_open(self, item_path: Union[str, Path]) -> Path:
        p, key = self._normalize_key(item_path)
        if not p.exists() and (
            self._vault_target(key, ensure_parent=False).exists()
            or self._stub_path(p).exists()
        ):
            self._pull_from_cloud_vault(p, key, remove_cloud=False)
        return p

    def launch_with_opener(self, item_path: Union[str, Path], opener_id: str) -> Optional[str]:
        """
        Lance l'ouverture externe d'un fichier.
        Si opener_id commence par 'term:', retourne la commande shell à envoyer au terminal intégré VTE.
        Si opener_id == 'builtin', retourne 'BUILTIN'.
        Sinon lance le processus en arrière-plan (sans shell=True) et retourne None.
        """
        p = self.ensure_local_for_open(item_path)
        quoted = shlex.quote(str(p))

        if opener_id == "builtin":
            return "BUILTIN"

        if opener_id == "pk-vault":
            subprocess.Popen(
                [sys.executable, str(PROJECT_ROOT / "app" / "pk_vault.py"), str(p)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return None

        if opener_id == "pk-view":
            subprocess.Popen(
                [sys.executable, str(PROJECT_ROOT / "app" / "pk_viewer.py"), str(p)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return None

        if opener_id.startswith("term:"):
            cmd_bin = opener_id.split(":", 1)[1].strip()
            return f"{cmd_bin} {quoted}\n"

        if opener_id.startswith("kitty:"):
            cmd_bin = opener_id.split(":", 1)[1].strip()
            cmd_parts = shlex.split(cmd_bin)
            export_root = os.environ.get("PROJECT_K_EXPORT_ROOT")
            base_root = Path(os.path.expanduser(export_root)).resolve() if export_root else PROJECT_ROOT
            kitty_conf = base_root / "overlay-os" / "kitty" / "kitty.conf"
            if not kitty_conf.exists():
                kitty_conf = PROJECT_ROOT / "overlay-os" / "kitty" / "kitty.conf"
            subprocess.Popen(
                [
                    "kitty",
                    "--config",
                    str(kitty_conf),
                    "--directory",
                    str(p.parent),
                    *cmd_parts,
                    str(p),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return None

        if "%f" in opener_id:
            tokens = [tok.replace("%f", str(p)) for tok in shlex.split(opener_id)]
            if not tokens:
                raise ValueError("Commande d'ouverture vide.")
            subprocess.Popen(tokens, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return None

        cmd_parts = shlex.split(opener_id)
        if not cmd_parts:
            raise ValueError("Commande d'ouverture vide.")
        subprocess.Popen([*cmd_parts, str(p)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return None

    # --- Normalisation des clés d'état par chemin (hiérarchie par machine <MachineName>/<SousDossiers>) ---
    def _normalize_key(self, path_or_rel: Union[str, Path]) -> Tuple[Path, str]:
        p = Path(os.path.expanduser(str(path_or_rel)))
        if not p.is_absolute():
            p = (self.root_dir / p).resolve()
        else:
            p = p.resolve()

        if self.isolated:
            try:
                rel = str(p.relative_to(self.root_dir))
            except ValueError:
                rel = str(p).lstrip("/")
            if rel in ("", "."):
                rel = p.name or "root"
            return p, rel

        machine = self.get_machine_name()
        gdrive_resolved = self.gdrive_dir.resolve()
        home_resolved = Path.home().resolve()

        # 1. Si le chemin pointe dans ~/GoogleDrive/<Machine>/...
        try:
            rel_gd = p.relative_to(gdrive_resolved)
            if str(rel_gd) not in ("", "."):
                parts = rel_gd.parts
                if len(parts) >= 2 and parts[0] == machine:
                    local_equiv = home_resolved.joinpath(*parts[1:])
                    if (
                        local_equiv.exists()
                        or self._stub_path(local_equiv).exists()
                        or (len(parts) >= 3 and local_equiv.parent.exists())
                    ):
                        return local_equiv, str(rel_gd)
                return p, str(rel_gd)
        except ValueError:
            pass

        # 2. Si le chemin est dans le dossier personnel ~/... -> <Machine>/<chemin_relatif_home>
        try:
            rel_home = p.relative_to(home_resolved)
            if str(rel_home) not in ("", "."):
                return p, f"{machine}/{rel_home}"
        except ValueError:
            pass

        # 3. Fallback hors Home
        rel = f"{machine}/{str(p).lstrip('/')}"
        return p, rel

    def _gdrive_mirror_path(self, key: str) -> Path:
        return (self.gdrive_dir / key).resolve()

    def _vault_target(self, key: str, ensure_parent: bool = True) -> Path:
        target = self.vault_dir / f"{key}.pkvault"
        if ensure_parent:
            target.parent.mkdir(parents=True, exist_ok=True)
        return target

    def _stub_path(self, local_path: Path) -> Path:
        return local_path.with_name(local_path.name + ".pkcloud")

    def _get_rclone_config(self) -> Optional[Path]:
        if self._rclone_config_override is not None:
            return self._rclone_config_override
        env_cfg = os.environ.get("RCLONE_CONFIG")
        if env_cfg:
            return Path(os.path.expanduser(env_cfg)).resolve()
        default_cfg = Path.home() / ".config" / "rclone" / "rclone.conf"
        if default_cfg.exists():
            return default_cfg
        return None

    def _rclone_bin(self) -> Optional[str]:
        cloud_cfg = self.settings.get("cloud_backend")
        cfg_bin = cloud_cfg.get("rclone_bin") if isinstance(cloud_cfg, dict) else None
        if cfg_bin:
            expanded = os.path.expanduser(str(cfg_bin))
            if os.path.isfile(expanded) and os.access(expanded, os.X_OK):
                return expanded
            found_cfg = shutil.which(expanded)
            if found_cfg:
                return found_cfg
        found = shutil.which("rclone")
        if found:
            return found
        local_bin = Path.home() / ".local" / "bin" / "rclone"
        if local_bin.exists():
            return str(local_bin)
        return None

    def _rclone_available(self) -> bool:
        return self._rclone_bin() is not None

    def _remote_vault_dir(self) -> str:
        cloud_cfg = self.settings.get("cloud_backend")
        raw_val = cloud_cfg.get("remote_vault_dir") if isinstance(cloud_cfg, dict) else None
        raw = str(raw_val or "Project_K_Vault").strip("/")
        return raw or "Project_K_Vault"

    def _rclone_env(self) -> Dict[str, str]:
        env = os.environ.copy()
        cfg = self._get_rclone_config()
        if cfg is not None:
            env["RCLONE_CONFIG"] = str(cfg)
        return env

    def _run_rclone(
        self, args: List[str], timeout: int = 240, check: bool = True
    ) -> subprocess.CompletedProcess[str]:
        rbin = self._rclone_bin()
        if not rbin:
            raise RuntimeError("rclone introuvable sur le système.")
        cmd = [rbin]
        cfg = self._get_rclone_config()
        if cfg is not None:
            cmd.extend(["--config", str(cfg)])
        cmd.extend(args)
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=self._rclone_env(),
        )
        if check and proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(f"rclone {' '.join(args[:2])} failed (rc={proc.returncode}): {err}")
        return proc

    def _remote_exists(self, remote: str, remote_rel: str, is_dir: bool = False) -> bool:
        proc = self._run_rclone(
            ["lsf", f"{remote}:{remote_rel}", "--max-depth", "1"],
            timeout=120,
            check=False,
        )
        if proc.returncode != 0:
            return False
        if is_dir:
            return True
        return bool(proc.stdout.strip())

    def list_rclone_remotes(self) -> List[str]:
        conf_path = self._get_rclone_config()
        if conf_path and conf_path.exists():
            try:
                remotes: List[str] = []
                for line in conf_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                    s = line.strip()
                    if s.startswith("[") and s.endswith("]"):
                        remotes.append(s[1:-1].strip())
                return remotes
            except Exception:
                pass
        return []

    def is_remote_connected(self) -> Tuple[bool, str]:
        remotes = self.list_rclone_remotes()
        cloud_cfg = self.settings.get("cloud_backend")
        if not isinstance(cloud_cfg, dict):
            cloud_cfg = {}
        configured = str(cloud_cfg.get("rclone_remote") or "gdrive").strip() or "gdrive"
        if configured in remotes:
            return True, configured
        return False, configured

    def get_backend_status(self) -> Dict[str, Any]:
        has_rclone = self._rclone_available()
        connected, remote = self.is_remote_connected()
        vault_files = list(self.vault_dir.rglob("*.pkvault")) if self.vault_dir.exists() else []
        rclone_cfg = self._get_rclone_config()
        return {
            "rclone_installed": has_rclone,
            "remote_connected": connected,
            "configured_remote": remote,
            "all_remotes": self.list_rclone_remotes(),
            "vault_dir": str(self.vault_dir),
            "gdrive_dir": str(self.gdrive_dir),
            "rclone_config": str(rclone_cfg) if rclone_cfg else None,
            "vault_objects_count": len(vault_files),
            "unlocked": self.is_unlocked(),
            "has_master_password": self.has_master_password(),
        }

    def sync_all_with_remote(self) -> Tuple[bool, str]:
        if not self._rclone_available():
            return False, "rclone non trouvé."
        connected, remote = self.is_remote_connected()
        if not connected:
            return (
                False,
                "Aucun compte Google Drive/Cloud connecté (clique sur 'connecter gdrive' dans ⚙).",
            )
        rvault = self._remote_vault_dir()
        try:
            self.vault_dir.mkdir(parents=True, exist_ok=True)
            self.gdrive_dir.mkdir(parents=True, exist_ok=True)
            # 0. Assure que le répertoire du coffre distant existe
            self._run_rclone(["mkdir", f"{remote}:{rvault}"], timeout=240, check=True)
            # 1. Synchronise le dossier lisible GoogleDrive <-> Remote (hors coffre chiffré)
            self._run_rclone(
                [
                    "copy",
                    f"{remote}:",
                    str(self.gdrive_dir),
                    "--exclude",
                    f"{rvault}/**",
                    "--transfers",
                    "4",
                ],
                timeout=240,
                check=True,
            )
            self._run_rclone(
                [
                    "copy",
                    str(self.gdrive_dir),
                    f"{remote}:",
                    "--exclude",
                    f"{rvault}/**",
                    "--transfers",
                    "4",
                ],
                timeout=240,
                check=True,
            )
            # 2. Synchronise le coffre chiffré local <-> remote:Project_K_Vault (bidirectionnel)
            self._run_rclone(
                ["copy", str(self.vault_dir), f"{remote}:{rvault}", "--transfers", "4"],
                timeout=240,
                check=True,
            )
            self._run_rclone(
                ["copy", f"{remote}:{rvault}", str(self.vault_dir), "--transfers", "4"],
                timeout=240,
                check=True,
            )

            def _mark_sync(st: Dict[str, Any]) -> None:
                st["last_sync"] = int(time.time())

            self._update_state(_mark_sync)
            return True, f"Synchronisé avec {remote} ({self.gdrive_dir})"
        except Exception as e:
            return False, f"Erreur sync rclone: {e}"

    def _is_cloud_tracked(
        self,
        local_path: Path,
        key: str,
        is_dir: bool = False,
        reload_state: bool = True,
    ) -> bool:
        """Retourne True uniquement si des indices locaux montrent un suivi cloud/coffre (< 0.05 ms, zéro réseau)."""
        if self._stub_path(local_path).exists():
            return True
        if self._vault_target(key, ensure_parent=False).exists():
            return True
        if is_dir and (self.vault_dir / key).is_dir():
            return True
        try:
            gd_str = str(self.gdrive_dir.resolve())
            lp_str = str(local_path.resolve())
            if lp_str == gd_str or lp_str.startswith(gd_str + "/"):
                return True
        except OSError:
            pass
        st = self._load_state() if reload_state else self.state
        if reload_state:
            self.state = st
        files_map = st.get("files") if isinstance(st, dict) else None
        if isinstance(files_map, dict):
            meta = files_map.get(key)
            if isinstance(meta, dict) and meta.get("mode") in ("cloud", "synced"):
                return True
            if is_dir:
                prefix = key + "/"
                for k, v in files_map.items():
                    if k.startswith(prefix) and isinstance(v, dict) and v.get("mode") in ("cloud", "synced"):
                        return True
        return False

    # --- Navigation Réelle dans n'importe quel Dossier ---
    def list_directory(
        self, dir_path: Union[str, Path], search_query: str = "", show_hidden: Optional[bool] = None
    ) -> List[Dict[str, Any]]:
        dpath = Path(os.path.expanduser(str(dir_path))).resolve()
        if not dpath.exists() or not dpath.is_dir():
            return []

        if show_hidden is None:
            show_hidden = bool(self.settings.get("show_hidden_files", False))

        self.state = self._load_state()
        files_map = self.state.get("files") if isinstance(self.state, dict) else None
        gdrive_resolved = self.gdrive_dir.resolve()
        home_resolved = Path.home().resolve()
        dpath_str = str(dpath)
        gdrive_str = str(gdrive_resolved)
        in_gdrive = dpath_str == gdrive_str or dpath_str.startswith(gdrive_str + "/")
        q_low = search_query.lower() if search_query else ""

        if self.isolated:
            try:
                rel_d = str(dpath.relative_to(self.root_dir))
            except ValueError:
                rel_d = dpath_str.lstrip("/")
            dir_key_prefix = "" if rel_d in ("", ".") else rel_d
        elif not in_gdrive:
            machine = self.get_machine_name()
            try:
                rel_h = str(dpath.relative_to(home_resolved))
                dir_key_prefix = machine if rel_h in ("", ".") else f"{machine}/{rel_h}"
            except ValueError:
                dir_key_prefix = f"{machine}/{dpath_str.lstrip('/')}"
        else:
            dir_key_prefix = ""

        vault_sub = (self.vault_dir / dir_key_prefix) if dir_key_prefix else self.vault_dir
        vault_sub_exists = (not in_gdrive) and vault_sub.exists()

        items: Dict[str, Dict[str, Any]] = {}
        try:
            with os.scandir(str(dpath)) as it:
                entries = list(it)
        except PermissionError:
            return []

        for entry in entries:
            name = entry.name
            if name in (".pk_initialized",):
                continue
            is_stub = name.endswith(".pkcloud")
            if not show_hidden and name.startswith(".") and not is_stub:
                continue

            if is_stub:
                real_name = name[: -len(".pkcloud")]
                if q_low and q_low not in real_name.lower():
                    continue
                real_path = dpath / real_name
                _, key = self._normalize_key(real_path)
                try:
                    meta = json.loads(Path(entry.path).read_text(encoding="utf-8"))
                    size = int(meta.get("size", 0))
                except Exception:
                    size = 0
                try:
                    mtime = entry.stat(follow_symlinks=False).st_mtime
                except OSError:
                    mtime = 0.0
                mode = "cloud"
                is_dir = False
                in_cloud_vault = self._vault_target(key, ensure_parent=False).exists()
            else:
                real_name = name
                if q_low and q_low not in real_name.lower():
                    continue
                real_path = dpath / real_name
                is_sym = entry.is_symlink()
                try:
                    is_dir = entry.is_dir()
                except OSError:
                    is_dir = False
                try:
                    st = entry.stat()
                    size = 0 if is_dir else st.st_size
                    mtime = st.st_mtime
                except OSError:
                    size = 0
                    mtime = 0.0
                if in_gdrive or is_sym:
                    _, key = self._normalize_key(real_path)
                else:
                    key = f"{dir_key_prefix}/{real_name}" if dir_key_prefix else real_name
                default_entry_mode = "cloud" if in_gdrive else "local"
                entry_meta = files_map.get(key) if isinstance(files_map, dict) else None
                mode = (
                    entry_meta.get("mode", default_entry_mode)
                    if isinstance(entry_meta, dict)
                    else default_entry_mode
                )
                in_cloud_vault = (
                    self._vault_target(key, ensure_parent=False).exists()
                    if (in_gdrive or vault_sub_exists)
                    else False
                )

            items[real_name] = {
                "name": real_name,
                "rel_path": key,
                "abs_path": str(real_path),
                "is_dir": is_dir,
                "size": size,
                "mtime": mtime,
                "mode": mode,
                "mode_label": self.MODE_LABELS.get(mode, mode),
                "in_cloud_vault": in_cloud_vault,
            }

        return sorted(items.values(), key=lambda x: (not x["is_dir"], x["name"].lower()))

    def list_compartment_items(self, compartment_id: str, search_query: str = "") -> List[Dict[str, Any]]:
        cpath = self.get_compartment_path(compartment_id)
        if cpath.is_file():
            return self.list_directory(cpath.parent, search_query=cpath.name)
        return self.list_directory(cpath, search_query=search_query)

    # --- Opérations Fichiers ---
    def create_folder(self, parent_dir: Union[str, Path], folder_name: str) -> Path:
        target = (Path(os.path.expanduser(str(parent_dir))) / folder_name).resolve()
        target.mkdir(parents=True, exist_ok=True)
        return target

    def create_file_in_dir(
        self, parent_dir: Union[str, Path], filename: str, content: str = "", mode: str = "local"
    ) -> Dict[str, Any]:
        target = (Path(os.path.expanduser(str(parent_dir))) / filename).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        local_path, key = self._normalize_key(target)
        if mode == "local" and not self._is_cloud_tracked(local_path, key, is_dir=False):
            return {
                "rel_path": key,
                "abs_path": str(local_path),
                "mode": "local",
                "mode_label": self.MODE_LABELS["local"],
            }
        return self.set_item_mode(local_path, mode)

    def create_file(
        self, compartment_id: str, filename: str, content: str = "", mode: Optional[str] = None
    ) -> Dict[str, Any]:
        cdir = self.get_compartment_path(compartment_id)
        if cdir.is_file():
            cdir = cdir.parent
        raw_comps = self.settings.get("compartments")
        comps_list = raw_comps if isinstance(raw_comps, list) else []
        comp_cfg = next(
            (c for c in comps_list if isinstance(c, dict) and c.get("id") == compartment_id),
            {},
        )
        chosen_mode = mode or comp_cfg.get("default_mode", "local")
        return self.create_file_in_dir(cdir, filename, content, mode=chosen_mode)

    def rename_item(self, item_path: Union[str, Path], new_name: str) -> Path:
        old_path, old_key = self._normalize_key(item_path)
        old_stub = self._stub_path(old_path)
        target = old_path.with_name(new_name)
        _, new_key = self._normalize_key(target)

        was_dir = old_path.is_dir()
        self.state = self._load_state()
        was_cloud_tracked = self._is_cloud_tracked(old_path, old_key, is_dir=was_dir, reload_state=False)
        files_map_old = self.state.get("files") if isinstance(self.state, dict) else None
        state_has_key = False
        if isinstance(files_map_old, dict):
            prefix_old = old_key + "/"
            state_has_key = old_key in files_map_old or any(
                k.startswith(prefix_old) for k in files_map_old
            )

        if old_stub.exists() and not old_path.exists():
            new_stub = self._stub_path(target)
            old_stub.rename(new_stub)
            try:
                meta = json.loads(new_stub.read_text(encoding="utf-8"))
                meta["original_name"] = target.name
                meta["rel_path"] = new_key
                new_stub.write_text(json.dumps(meta, indent=2), encoding="utf-8")
            except Exception:
                pass
        elif old_path.exists():
            old_path.rename(target)
            if old_stub.exists():
                new_stub = self._stub_path(target)
                old_stub.rename(new_stub)
        else:
            raise FileNotFoundError(f"Introuvable: {old_path}")

        # Synchronise le coffre local
        old_vfile = self._vault_target(old_key, ensure_parent=False)
        old_vdir = self.vault_dir / old_key
        if old_vfile.exists():
            new_vfile = self._vault_target(new_key, ensure_parent=True)
            old_vfile.rename(new_vfile)
        if was_dir and old_vdir.exists():
            new_vdir = self.vault_dir / new_key
            new_vdir.parent.mkdir(parents=True, exist_ok=True)
            old_vdir.rename(new_vdir)

        # Synchronise le coffre distant uniquement si l'élément est suivi par le cloud
        if was_cloud_tracked and self._rclone_available():
            connected, remote = self.is_remote_connected()
            if connected and remote:
                rvault = self._remote_vault_dir()
                if self._remote_exists(remote, f"{rvault}/{old_key}.pkvault", is_dir=False):
                    self._run_rclone(
                        [
                            "moveto",
                            f"{remote}:{rvault}/{old_key}.pkvault",
                            f"{remote}:{rvault}/{new_key}.pkvault",
                        ],
                        check=True,
                    )
                if was_dir and self._remote_exists(remote, f"{rvault}/{old_key}", is_dir=True):
                    self._run_rclone(
                        [
                            "moveto",
                            f"{remote}:{rvault}/{old_key}",
                            f"{remote}:{rvault}/{new_key}",
                        ],
                        check=True,
                    )

        # Met à jour storage_state.json atomiquement uniquement si référencé
        if state_has_key:
            def _remap(st: Dict[str, Any]) -> None:
                files = st.get("files")
                if not isinstance(files, dict):
                    files = {}
                updated: Dict[str, Any] = {}
                prefix = old_key + "/"
                for k, v in files.items():
                    if k == old_key:
                        updated[new_key] = v
                    elif k.startswith(prefix):
                        updated[new_key + "/" + k[len(prefix) :]] = v
                    else:
                        updated[k] = v
                st["files"] = updated

            self._update_state(_remap)
        return target

    def delete_item(self, item_path: Union[str, Path]) -> Path:
        p, key = self._normalize_key(item_path)
        stub = self._stub_path(p)
        self.trash_dir.mkdir(parents=True, exist_ok=True)
        actual = stub if (stub.exists() and not p.exists()) else p
        if not actual.exists():
            raise FileNotFoundError(f"Introuvable: {p}")

        was_dir = actual.is_dir()
        self.state = self._load_state()
        was_cloud_tracked = self._is_cloud_tracked(p, key, is_dir=was_dir, reload_state=False)
        files_map_old = self.state.get("files") if isinstance(self.state, dict) else None
        state_has_key = False
        if isinstance(files_map_old, dict):
            prefix_old = key + "/"
            state_has_key = key in files_map_old or any(
                k.startswith(prefix_old) for k in files_map_old
            )

        dest = self.trash_dir / f"{actual.name}.{int(time.time())}"
        shutil.move(str(actual), str(dest))
        if stub.exists() and stub != actual:
            stub.unlink(missing_ok=True)

        # Nettoie coffre local
        vfile = self._vault_target(key, ensure_parent=False)
        if vfile.exists():
            vfile.unlink(missing_ok=True)
        vdir = self.vault_dir / key
        if vdir.exists() and vdir.is_dir():
            shutil.rmtree(vdir, ignore_errors=True)

        # Nettoie coffre distant uniquement si l'élément est suivi par le cloud
        if was_cloud_tracked and self._rclone_available():
            connected, remote = self.is_remote_connected()
            if connected and remote:
                rvault = self._remote_vault_dir()
                if self._remote_exists(remote, f"{rvault}/{key}.pkvault", is_dir=False):
                    self._run_rclone(
                        ["deletefile", f"{remote}:{rvault}/{key}.pkvault"],
                        check=True,
                    )
                if was_dir and self._remote_exists(remote, f"{rvault}/{key}", is_dir=True):
                    self._run_rclone(
                        ["purge", f"{remote}:{rvault}/{key}"],
                        check=True,
                    )

        # Nettoie storage_state.json atomiquement uniquement si référencé
        if state_has_key:
            def _purge_state(st: Dict[str, Any]) -> None:
                files = st.get("files")
                if not isinstance(files, dict):
                    st["files"] = {}
                    return
                prefix = key + "/"
                st["files"] = {
                    k: v for k, v in files.items() if k != key and not k.startswith(prefix)
                }

            self._update_state(_purge_state)
        return dest

    def paste_item(self, src_path: Union[str, Path], dest_dir: Union[str, Path], is_cut: bool = False) -> Path:
        src = Path(os.path.expanduser(str(src_path)))
        dst_folder = Path(os.path.expanduser(str(dest_dir)))
        dst_folder.mkdir(parents=True, exist_ok=True)
        target = dst_folder / src.name
        if target.resolve() == src.resolve():
            target = dst_folder / f"copie_{src.name}"

        if is_cut:
            shutil.move(str(src), str(target))
        else:
            if src.is_dir():
                shutil.copytree(str(src), str(target), dirs_exist_ok=True)
            else:
                shutil.copy2(str(src), str(target))
        return target

    def is_text_file(self, item_path: Union[str, Path]) -> bool:
        p, _ = self._normalize_key(item_path)
        mime, _ = mimetypes.guess_type(str(p))
        text_mimes = (
            "application/json",
            "application/javascript",
            "application/xml",
            "application/x-sh",
        )
        if self._stub_path(p).exists() and not p.exists():
            if mime:
                return mime.startswith("text/") or mime in text_mimes
            return True
        if not p.exists() or p.is_dir():
            return False
        if mime and (mime.startswith("text/") or mime in text_mimes):
            return True
        try:
            if p.stat().st_size > 2 * 1024 * 1024:
                return False
            sample = p.read_bytes()[:2048]
            return b"\x00" not in sample
        except Exception:
            return False

    def open_with_system(self, item_path: Union[str, Path]) -> None:
        self.launch_with_opener(item_path, "xdg-open")

    # --- Bascule Cloud / Local / Synced ---
    def _push_to_cloud_vault(
        self,
        local_path: Path,
        key: str,
        remove_local: bool = False,
        trigger_remote_sync: bool = True,
    ) -> None:
        if remove_local and not trigger_remote_sync:
            raise RuntimeError(
                "Suppression locale refusée : la synchronisation distante (trigger_remote_sync) est requise."
            )

        self._ensure_auto_key_if_no_password()

        remote = ""
        if trigger_remote_sync:
            if not self._rclone_available():
                raise RuntimeError(
                    "rclone introuvable : impossible de basculer en mode cloud/synced sans backend distant."
                )
            connected, remote = self.is_remote_connected()
            if not connected or not remote:
                raise RuntimeError(
                    f"Remote rclone '{remote}' non connecté : impossible de basculer en mode cloud/synced."
                )

        rvault = self._remote_vault_dir()
        if local_path.is_dir():
            staged_files: List[Tuple[Path, str, int]] = []
            for root, dirs, files in os.walk(local_path):
                dirs[:] = [d for d in dirs if d not in self.SKIP_DIRS and not d.startswith(".pk")]
                root_p = Path(root)
                for fname in files:
                    if fname.startswith(".pk") or fname.endswith(".pkcloud"):
                        continue
                    child = root_p / fname
                    _, ckey = self._normalize_key(child)
                    raw_size = child.stat().st_size
                    self._push_to_cloud_vault(
                        child, ckey, remove_local=False, trigger_remote_sync=False
                    )
                    staged_files.append((child, ckey, raw_size))

            if trigger_remote_sync:
                vault_sub = self.vault_dir / key
                if vault_sub.exists():
                    self._run_rclone(
                        ["copy", str(vault_sub), f"{remote}:{rvault}/{key}", "--transfers", "4"],
                        timeout=240,
                        check=True,
                    )
                if not self.isolated and not self.dry_run:
                    mirror_dir = self._gdrive_mirror_path(key)
                    mirror_dir.mkdir(parents=True, exist_ok=True)
                    self._run_rclone(
                        ["copy", str(local_path), f"{remote}:{key}", "--exclude", "*.pkcloud", "--transfers", "4"],
                        timeout=240,
                        check=False,
                    )
                if remove_local:
                    gdrive_resolved = self.gdrive_dir.resolve()
                    for child, ckey, raw_size in staged_files:
                        stub = self._stub_path(child)
                        stub_meta = {
                            "original_name": child.name,
                            "rel_path": ckey,
                            "size": raw_size,
                            "cloud_timestamp": int(time.time()),
                        }
                        stub_json = json.dumps(stub_meta, indent=2)
                        stub.write_text(stub_json, encoding="utf-8")
                        child.unlink()
                        if not self.isolated and not self.dry_run:
                            mchild = self._gdrive_mirror_path(ckey)
                            if mchild != child.resolve():
                                mchild.parent.mkdir(parents=True, exist_ok=True)
                                if mchild.exists():
                                    mchild.unlink(missing_ok=True)
                                self._stub_path(mchild).write_text(stub_json, encoding="utf-8")
                        if not str(child.resolve()).startswith(str(gdrive_resolved)):
                            stale_mirror = gdrive_resolved / "Project_K" / child.name
                            if stale_mirror.exists() and stale_mirror.is_file():
                                stale_mirror.unlink(missing_ok=True)
                elif not self.isolated and not self.dry_run:
                    for child, ckey, _ in staged_files:
                        mchild = self._gdrive_mirror_path(ckey)
                        if mchild != child.resolve() and child.exists():
                            mchild.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(str(child), str(mchild))
                            self._stub_path(mchild).unlink(missing_ok=True)
            return

        if local_path.exists() and local_path.is_file():
            raw = local_path.read_bytes()
            encrypted = self.encrypt_blob(raw)
            vtarget = self._vault_target(key, ensure_parent=True)
            vtarget.write_bytes(encrypted)

            if trigger_remote_sync:
                self._run_rclone(
                    ["copyto", str(vtarget), f"{remote}:{rvault}/{key}.pkvault"],
                    timeout=240,
                    check=True,
                )
                if not self.isolated and not self.dry_run:
                    self._run_rclone(
                        ["copyto", str(local_path), f"{remote}:{key}"],
                        timeout=240,
                        check=False,
                    )

            if remove_local:
                stub = self._stub_path(local_path)
                stub_meta = {
                    "original_name": local_path.name,
                    "rel_path": key,
                    "size": len(raw),
                    "cloud_timestamp": int(time.time()),
                }
                stub_json = json.dumps(stub_meta, indent=2)
                stub.write_text(stub_json, encoding="utf-8")
                local_path.unlink()
                if not self.isolated and not self.dry_run:
                    mfile = self._gdrive_mirror_path(key)
                    if mfile != local_path.resolve():
                        mfile.parent.mkdir(parents=True, exist_ok=True)
                        if mfile.exists():
                            mfile.unlink(missing_ok=True)
                        self._stub_path(mfile).write_text(stub_json, encoding="utf-8")
                # Supprime tout éventuel reliquat en clair dans gdrive_dir/Project_K
                gdrive_resolved = self.gdrive_dir.resolve()
                if not str(local_path.resolve()).startswith(str(gdrive_resolved)):
                    stale_mirror = gdrive_resolved / "Project_K" / local_path.name
                    if stale_mirror.exists() and stale_mirror.is_file():
                        stale_mirror.unlink(missing_ok=True)
            elif not self.isolated and not self.dry_run and trigger_remote_sync:
                mfile = self._gdrive_mirror_path(key)
                if mfile != local_path.resolve():
                    mfile.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(str(local_path), str(mfile))
                    self._stub_path(mfile).unlink(missing_ok=True)

    def _pull_from_cloud_vault(
        self, local_path: Path, key: str, remove_cloud: bool = False
    ) -> Optional[Path]:
        self._ensure_auto_key_if_no_password()
        rvault = self._remote_vault_dir()
        vault_sub = self.vault_dir / key
        if local_path.is_dir() or vault_sub.is_dir():
            failed_children: List[str] = []
            if local_path.exists():
                for child in list(local_path.rglob("*.pkcloud")):
                    real_child = child.with_name(child.name[: -len(".pkcloud")])
                    _, ckey = self._normalize_key(real_child)
                    restored = self._pull_from_cloud_vault(
                        real_child, ckey, remove_cloud=remove_cloud
                    )
                    if restored is None or not real_child.exists() or child.exists():
                        failed_children.append(str(child))
            if vault_sub.exists():
                for vp in list(vault_sub.rglob("*.pkvault")):
                    rel_sub = vp.relative_to(vault_sub)
                    real_child = local_path / rel_sub.with_name(rel_sub.name[: -len(".pkvault")])
                    _, ckey = self._normalize_key(real_child)
                    restored = self._pull_from_cloud_vault(
                        real_child, ckey, remove_cloud=remove_cloud
                    )
                    if restored is None or not real_child.exists():
                        failed_children.append(str(real_child))
            if failed_children:
                raise RuntimeError(
                    "Impossible de restaurer tous les fichiers Cloud du dossier : "
                    + ", ".join(failed_children)
                )
            if remove_cloud:
                if vault_sub.exists():
                    shutil.rmtree(vault_sub, ignore_errors=True)
                if self._rclone_available():
                    connected, remote = self.is_remote_connected()
                    if connected and remote and self._remote_exists(
                        remote, f"{rvault}/{key}", is_dir=True
                    ):
                        self._run_rclone(["purge", f"{remote}:{rvault}/{key}"], check=True)
                    if not self.isolated and not self.dry_run and connected and remote:
                        if self._remote_exists(remote, key, is_dir=True):
                            self._run_rclone(["purge", f"{remote}:{key}"], check=False)
            return local_path

        stub = self._stub_path(local_path)
        vtarget = self._vault_target(key, ensure_parent=False)
        if not vtarget.exists() and self._rclone_available():
            connected, remote = self.is_remote_connected()
            if connected and remote:
                if stub.exists():
                    vtarget.parent.mkdir(parents=True, exist_ok=True)
                    self._run_rclone(
                        ["copyto", f"{remote}:{rvault}/{key}.pkvault", str(vtarget)],
                        timeout=240,
                        check=True,
                    )
                elif self._remote_exists(remote, f"{rvault}/{key}.pkvault", is_dir=False):
                    vtarget.parent.mkdir(parents=True, exist_ok=True)
                    self._run_rclone(
                        ["copyto", f"{remote}:{rvault}/{key}.pkvault", str(vtarget)],
                        timeout=240,
                        check=True,
                    )

        if vtarget.exists():
            encrypted = vtarget.read_bytes()
            raw = self.decrypt_blob(encrypted)
            local_path.parent.mkdir(parents=True, exist_ok=True)
            local_path.write_bytes(raw)
            if stub.exists():
                stub.unlink()
            if not self.isolated and not self.dry_run:
                mfile = self._gdrive_mirror_path(key)
                if mfile != local_path.resolve():
                    if remove_cloud:
                        mfile.unlink(missing_ok=True)
                        self._stub_path(mfile).unlink(missing_ok=True)
                    else:
                        mfile.parent.mkdir(parents=True, exist_ok=True)
                        mfile.write_bytes(raw)
                        self._stub_path(mfile).unlink(missing_ok=True)
            if remove_cloud:
                vtarget.unlink(missing_ok=True)
                if self._rclone_available():
                    connected, remote = self.is_remote_connected()
                    if connected and remote:
                        if self._remote_exists(remote, f"{rvault}/{key}.pkvault", is_dir=False):
                            self._run_rclone(
                                ["deletefile", f"{remote}:{rvault}/{key}.pkvault"],
                                timeout=240,
                                check=True,
                            )
                        if not self.isolated and not self.dry_run and self._remote_exists(
                            remote, key, is_dir=False
                        ):
                            self._run_rclone(
                                ["deletefile", f"{remote}:{key}"],
                                timeout=240,
                                check=False,
                            )
                gdrive_resolved = self.gdrive_dir.resolve()
                if not str(local_path.resolve()).startswith(str(gdrive_resolved)):
                    stale_mirror = gdrive_resolved / "Project_K" / local_path.name
                    if stale_mirror.exists() and stale_mirror.is_file():
                        stale_mirror.unlink(missing_ok=True)
            return local_path

        if remove_cloud and self._rclone_available():
            connected, remote = self.is_remote_connected()
            if connected and remote and self._remote_exists(
                remote, f"{rvault}/{key}.pkvault", is_dir=False
            ):
                self._run_rclone(
                    ["deletefile", f"{remote}:{rvault}/{key}.pkvault"],
                    timeout=240,
                    check=True,
                )

        return local_path if local_path.exists() else None

    def set_item_mode(self, path_or_rel: Union[str, Path], new_mode: str) -> Dict[str, Any]:
        if new_mode not in self.MODES:
            raise ValueError(f"Mode invalide: {new_mode}. Attendu: {self.MODES}")

        self._ensure_auto_key_if_no_password()

        local_path, key = self._normalize_key(path_or_rel)
        if local_path.name.endswith(".pkcloud") and len(local_path.name) > len(".pkcloud"):
            local_path = local_path.with_name(local_path.name[: -len(".pkcloud")])
            local_path, key = self._normalize_key(local_path)
        stub = self._stub_path(local_path)
        vfile = self._vault_target(key, ensure_parent=False)
        vdir = self.vault_dir / key

        has_local_or_vault = (
            local_path.exists()
            or stub.exists()
            or vfile.exists()
            or vdir.is_dir()
        )
        if not has_local_or_vault:
            has_remote = False
            if self._rclone_available():
                connected, remote = self.is_remote_connected()
                if connected and remote:
                    rvault = self._remote_vault_dir()
                    has_remote = (
                        self._remote_exists(remote, f"{rvault}/{key}.pkvault", is_dir=False)
                        or self._remote_exists(remote, f"{rvault}/{key}", is_dir=True)
                    )
            if not has_remote:
                raise FileNotFoundError(
                    f"Élément introuvable (ni local, ni stub .pkcloud, ni coffre .pkvault): {local_path}"
                )

        # 1. Exécute le transfert Local <-> Cloud AVANT de valider l'état
        if new_mode == "local":
            if not (local_path.exists() and not self._is_cloud_tracked(local_path, key, is_dir=local_path.is_dir())):
                self._pull_from_cloud_vault(local_path, key, remove_cloud=True)
            if not local_path.exists():
                raise RuntimeError(
                    f"Impossible de restaurer '{local_path.name}' en local depuis le coffre Cloud."
                )
            if local_path.is_dir():
                remaining_stubs = list(local_path.rglob("*.pkcloud"))
                if remaining_stubs:
                    raise RuntimeError(
                        f"Impossible de restaurer tous les fichiers Cloud de '{local_path.name}' en local."
                    )
        elif new_mode == "cloud":
            if not local_path.exists():
                self._pull_from_cloud_vault(local_path, key, remove_cloud=False)
            if not local_path.exists():
                raise RuntimeError(
                    f"Impossible de récupérer '{local_path.name}' pour basculer en mode cloud."
                )
            self._push_to_cloud_vault(
                local_path, key, remove_local=True
            )
        elif new_mode == "synced":
            if not local_path.exists() or local_path.is_dir():
                self._pull_from_cloud_vault(local_path, key, remove_cloud=False)
            if not local_path.exists():
                raise RuntimeError(
                    f"Impossible de récupérer '{local_path.name}' pour basculer en mode synced."
                )
            self._push_to_cloud_vault(local_path, key, remove_local=False)

        # 2. Enregistre l'état atomiquement uniquement après réussite
        now_ts = int(time.time())
        is_dir_item = local_path.is_dir()

        def _commit_mode(st: Dict[str, Any]) -> None:
            files = st.get("files")
            if not isinstance(files, dict):
                files = {}
                st["files"] = files
            files[key] = {
                "mode": new_mode,
                "updated_at": now_ts,
            }
            if is_dir_item:
                prefix = key + "/"
                for k in list(files.keys()):
                    if k.startswith(prefix):
                        files[k] = {"mode": new_mode, "updated_at": now_ts}
            st["last_sync"] = now_ts

        self._update_state(_commit_mode)

        return {
            "rel_path": key,
            "abs_path": str(local_path),
            "mode": new_mode,
            "mode_label": self.MODE_LABELS[new_mode],
        }

    def set_file_mode(self, path_or_rel: Union[str, Path], new_mode: str) -> Dict[str, Any]:
        return self.set_item_mode(path_or_rel, new_mode)

    def cycle_item_mode(self, path_or_rel: Union[str, Path]) -> Dict[str, Any]:
        local_path, key = self._normalize_key(path_or_rel)
        if local_path.name.endswith(".pkcloud") and len(local_path.name) > len(".pkcloud"):
            local_path = local_path.with_name(local_path.name[: -len(".pkcloud")])
            local_path, key = self._normalize_key(local_path)
        self.state = self._load_state()
        files_map = self.state.get("files") if isinstance(self.state, dict) else None
        entry_meta = files_map.get(key) if isinstance(files_map, dict) else None
        current = entry_meta.get("mode", "local") if isinstance(entry_meta, dict) else "local"
        if self._stub_path(local_path).exists():
            current = "cloud"
        order = ["local", "synced", "cloud"]
        next_mode = order[(order.index(current) + 1) % len(order)] if current in order else "synced"
        return self.set_item_mode(local_path, next_mode)

    def read_file_content(self, path_or_rel: Union[str, Path]) -> str:
        self._ensure_auto_key_if_no_password()
        local_path, key = self._normalize_key(path_or_rel)
        if local_path.exists() and local_path.is_file():
            return local_path.read_text(encoding="utf-8", errors="replace")
        vtarget = self._vault_target(key, ensure_parent=False)
        if vtarget.exists():
            raw = self.decrypt_blob(vtarget.read_bytes())
            return raw.decode("utf-8", errors="replace")
        if self._stub_path(local_path).exists():
            pulled = self._pull_from_cloud_vault(local_path, key, remove_cloud=False)
            if pulled and pulled.exists():
                return pulled.read_text(encoding="utf-8", errors="replace")
        raise FileNotFoundError(f"Fichier introuvable: {local_path}")

    def write_file_content(self, path_or_rel: Union[str, Path], content: str) -> None:
        local_path, key = self._normalize_key(path_or_rel)
        self.state = self._load_state()
        files_map = self.state.get("files") if isinstance(self.state, dict) else None
        entry_meta = files_map.get(key) if isinstance(files_map, dict) else None
        mode = entry_meta.get("mode", "local") if isinstance(entry_meta, dict) else "local"
        if self._stub_path(local_path).exists():
            mode = "cloud"
        local_path.parent.mkdir(parents=True, exist_ok=True)
        local_path.write_text(content, encoding="utf-8")
        self.set_item_mode(local_path, mode)
