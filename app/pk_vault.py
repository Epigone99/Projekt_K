#!/usr/bin/env python3
"""
Project_K // VAULT — gestionnaire de mots de passe minimaliste autonome (.pkv chiffré AES-256-GCM)
et compatible KeePass (.kdbx + fichier clé si keepassxc-cli est installé).
- Autonome sans KeePass : coffre natif .pkv chiffré (PBKDF2-HMAC-SHA256 + AES-256-GCM + clé optionnelle),
  TOTP 2FA natif (RFC 6238), dossiers hiérarchiques et pièces jointes chiffrées intégrées.
- Interface épurée Monochrome Wireframe (sans boîtes grises ni surcharge).
- Volet gauche rétractable : liste des dossiers/groupes (toggleable via bouton "dossiers" ou F2),
  laissant tout l'espace principal au tableau d'identifiants quand il est masqué.
- Fiche d'identifiant en fenêtre pop-up dédiée (double-clic ou clic droit) + générateur sur-mesure.
- Pont IPC local (0600) pour l'extension Firefox / Zen Browser (`app/vault-extension/`).
- Copie presse-papier automatique avec auto-clear (15s) et auto-verrouillage (120s).
"""

import base64
import csv
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import shutil
import string
import struct
import subprocess
import sys
import tempfile
import time
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.pk_vault_bridge import VaultIPCServer, install_native_messaging_manifest, package_extension_xpi  # noqa: E402
from app.pk_viewer import BaseMinimalViewerWindow  # noqa: E402
from app.theme_engine import ThemeEngine  # noqa: E402

CLIP_CLEAR_SECONDS = 15
AUTOLOCK_SECONDS = 120
CONFIG_PATH = Path(os.path.expanduser("~/.config/project_k/vault.json"))
DEFAULT_VAULT_PATH = Path(os.path.expanduser("~/Project_K_Data/vault.pkv"))
PKV_MAGIC = b"PKVAULT1"
PKV_DEFAULT_ITERATIONS = 310_000
SKIP_GROUPS = ("Recycle Bin", "Corbeille")


class VaultError(RuntimeError):
    pass


def generate_totp(secret_or_uri: str, for_time: Optional[float] = None) -> str:
    """Génère un code TOTP RFC 6238 en pur Python (secret Base32 ou URI otpauth://totp/...)."""
    raw = (secret_or_uri or "").strip()
    if not raw:
        raise VaultError("aucune clé TOTP définie pour cette entrée")

    digits = 6
    period = 30
    algo = "SHA1"
    secret = raw

    if raw.lower().startswith("otpauth://"):
        parsed = urllib.parse.urlparse(raw)
        qs = urllib.parse.parse_qs(parsed.query)
        secret = (qs.get("secret") or [""])[0].strip()
        if not secret:
            raise VaultError("URI otpauth invalide : paramètre 'secret' manquant")
        try:
            digits = int((qs.get("digits") or ["6"])[0])
            period = int((qs.get("period") or ["30"])[0])
        except ValueError as exc:
            raise VaultError(f"paramètres otpauth invalides : {exc}")
        algo = ((qs.get("algorithm") or ["SHA1"])[0] or "SHA1").upper()

    if digits < 4 or digits > 10:
        raise VaultError("nombre de chiffres TOTP invalide (4-10)")
    if period <= 0:
        raise VaultError("période TOTP invalide")

    clean = re.sub(r"[\s-]+", "", secret).upper()
    pad_len = (-len(clean)) % 8
    clean += "=" * pad_len
    try:
        key = base64.b32decode(clean, casefold=True)
    except Exception as exc:
        raise VaultError(f"clé secrète TOTP Base32 invalide : {exc}")

    digest_map = {
        "SHA1": hashlib.sha1,
        "SHA256": hashlib.sha256,
        "SHA512": hashlib.sha512,
    }
    digestmod = digest_map.get(algo)
    if digestmod is None:
        raise VaultError(f"algorithme TOTP non supporté : {algo}")

    now = time.time() if for_time is None else float(for_time)
    counter = int(now // period)
    mac = hmac.new(key, struct.pack(">Q", counter), digestmod).digest()
    offset = mac[-1] & 0x0F
    code_int = struct.unpack(">I", mac[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(code_int % (10 ** digits)).zfill(digits)


# ── Fonctions Utilitaires XML pour Opérations KDBX Rapides ────────────
def _find_xml_group(parent_group: ET.Element, path_parts: List[str]) -> Optional[ET.Element]:
    if not path_parts:
        return parent_group
    target = path_parts[0]
    for child in parent_group.findall("Group"):
        name_elem = child.find("Name")
        if name_elem is not None and (name_elem.text or "") == target:
            return _find_xml_group(child, path_parts[1:])
    return None


def _find_xml_group_parent(
    parent_group: ET.Element, path_parts: List[str]
) -> Tuple[Optional[ET.Element], Optional[ET.Element]]:
    if not path_parts:
        return None, None
    if len(path_parts) == 1:
        target = path_parts[0]
        for child in parent_group.findall("Group"):
            name_elem = child.find("Name")
            if name_elem is not None and (name_elem.text or "") == target:
                return parent_group, child
        return None, None
    target = path_parts[0]
    for child in parent_group.findall("Group"):
        name_elem = child.find("Name")
        if name_elem is not None and (name_elem.text or "") == target:
            return _find_xml_group_parent(child, path_parts[1:])
    return None, None


def _ensure_xml_group(root_group: ET.Element, path_parts: List[str]) -> ET.Element:
    cur = root_group
    for part in path_parts:
        found = None
        for child in cur.findall("Group"):
            name = child.find("Name")
            if name is not None and (name.text or "") == part:
                found = child
                break
        if found is None:
            new_g = ET.SubElement(cur, "Group")
            name_el = ET.SubElement(new_g, "Name")
            name_el.text = part
            uuid_el = ET.SubElement(new_g, "UUID")
            uuid_el.text = base64.b64encode(os.urandom(16)).decode("ascii")
            found = new_g
        cur = found
    return cur


# ── Backend Unifié : Natif Autonome (.pkv AES-256-GCM) + KeePass (.kdbx) ──
class KeePassBackend:
    """Backend unifié pour Project_K Vault.
    - Format natif `.pkv` : 100% autonome (PBKDF2-HMAC-SHA256 + AES-256-GCM), sans KeePass.
    - Format `.kdbx` : compatible via `keepassxc-cli` s'il est installé.
    """

    def __init__(self, db: Optional[Path], keyfile: Optional[Path]) -> None:
        self.db = db
        self.keyfile = keyfile
        self.binary = shutil.which("keepassxc-cli")
        self._pkv_iterations = PKV_DEFAULT_ITERATIONS

    def is_native_format(self) -> bool:
        """Retourne True si la base ciblée utilise le format autonome chiffré `.pkv`."""
        if not self.db:
            return False
        if self.db.exists():
            try:
                with open(self.db, "rb") as fh:
                    if fh.read(len(PKV_MAGIC)) == PKV_MAGIC:
                        return True
            except OSError:
                pass
            if self.db.suffix.lower() in (".kdbx", ".kdb"):
                return False
        return self.db.suffix.lower() not in (".kdbx", ".kdb")

    # ── Moteur Natif Chiffré .pkv (PBKDF2-HMAC-SHA256 + AES-256-GCM) ──
    def _pkv_key_material(self, password: str) -> bytes:
        pw_bytes = (password or "").encode("utf-8")
        if self.keyfile:
            if not self.keyfile.exists():
                raise VaultError(f"fichier clé introuvable : {self.keyfile}")
            kf_hash = hashlib.sha256(self.keyfile.read_bytes()).digest()
            return pw_bytes + b"\x00PKV_KF\x00" + kf_hash
        return pw_bytes

    def _pkv_derive_key(self, password: str, salt: bytes, iterations: int) -> bytes:
        kdf = PBKDF2HMAC(
            algorithm=hashes.SHA256(),
            length=32,
            salt=salt,
            iterations=iterations,
        )
        return kdf.derive(self._pkv_key_material(password))

    def _pkv_read_payload(self, password: str) -> Dict[str, Any]:
        if not self.db or not self.db.exists():
            raise VaultError(f"coffre introuvable : {self.db}")
        raw = self.db.read_bytes()
        header_len = len(PKV_MAGIC) + 16 + 12 + 4
        if len(raw) < header_len + 16 or raw[: len(PKV_MAGIC)] != PKV_MAGIC:
            raise VaultError("format de coffre .pkv invalide ou corrompu")
        salt = raw[8:24]
        nonce = raw[24:36]
        (iterations,) = struct.unpack(">I", raw[36:40])
        if iterations < 10_000 or iterations > 5_000_000:
            raise VaultError("paramètres de chiffrement .pkv invalides")
        header = raw[:header_len]
        ciphertext = raw[header_len:]
        key = self._pkv_derive_key(password, salt, iterations)
        try:
            plain = AESGCM(key).decrypt(nonce, ciphertext, header)
        except Exception:
            raise VaultError("mot de passe maître ou fichier clé invalide")
        try:
            data = json.loads(plain.decode("utf-8"))
        except Exception as exc:
            raise VaultError(f"données du coffre corrompues : {exc}")
        if not isinstance(data, dict):
            raise VaultError("structure du coffre .pkv invalide")
        data.setdefault("version", 1)
        if not isinstance(data.get("groups"), list):
            data["groups"] = []
        if not isinstance(data.get("entries"), list):
            data["entries"] = []
        return data

    def _pkv_write_payload(self, password: str, data: Dict[str, Any], iterations: Optional[int] = None) -> None:
        if not self.db:
            raise VaultError("aucun chemin de coffre défini")
        iters = int(iterations or self._pkv_iterations)
        self.db.parent.mkdir(parents=True, exist_ok=True)
        salt = os.urandom(16)
        nonce = os.urandom(12)
        header = PKV_MAGIC + salt + nonce + struct.pack(">I", iters)
        key = self._pkv_derive_key(password, salt, iters)
        plain = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ciphertext = AESGCM(key).encrypt(nonce, plain, header)
        blob = header + ciphertext
        tmp_path: Optional[Path] = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=self.db.parent,
                prefix=".tmp_pkv_",
                suffix=".pkv",
                delete=False,
            ) as fh:
                tmp_path = Path(fh.name)
                fh.write(blob)
                fh.flush()
                os.fsync(fh.fileno())
            try:
                tmp_path.chmod(0o600)
            except OSError:
                pass
            os.replace(tmp_path, self.db)
            tmp_path = None
        finally:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    @staticmethod
    def _pkv_normalize_group(group: str) -> str:
        return "/".join(p.strip() for p in (group or "").split("/") if p.strip())

    @classmethod
    def _pkv_add_group_hierarchy(cls, groups_set: Set[str], group_path: str) -> None:
        norm = cls._pkv_normalize_group(group_path)
        if not norm:
            return
        parts = norm.split("/")
        for i in range(1, len(parts) + 1):
            groups_set.add("/".join(parts[:i]))

    @classmethod
    def _pkv_find_entry_index(cls, entries: List[Dict[str, Any]], target: Dict[str, Any]) -> int:
        tid = (target.get("id") or "").strip()
        if tid:
            for idx, item in enumerate(entries):
                if (item.get("id") or "").strip() == tid:
                    return idx
        t_group = cls._pkv_normalize_group(target.get("group", ""))
        t_title = target.get("title", "")
        t_user = target.get("username", "")
        for idx, item in enumerate(entries):
            if (
                cls._pkv_normalize_group(item.get("group", "")) == t_group
                and (item.get("title") or "") == t_title
                and (item.get("username") or "") == t_user
            ):
                return idx
        for idx, item in enumerate(entries):
            if (
                cls._pkv_normalize_group(item.get("group", "")) == t_group
                and (item.get("title") or "") == t_title
            ):
                return idx
        return -1

    def create_vault(self, password: str, initial_groups: Optional[List[str]] = None) -> None:
        """Crée un nouveau coffre autonome chiffré `.pkv` sans aucune dépendance KeePass."""
        if not self.db:
            raise VaultError("aucun chemin de coffre défini")
        if not password:
            raise VaultError("un mot de passe maître est requis")
        if not self.is_native_format():
            raise VaultError("la création autonome est dédiée au format natif .pkv")
        raw_groups = initial_groups if initial_groups is not None else ["Web", "Travail", "Personnel"]
        gset: Set[str] = set()
        for g in raw_groups:
            self._pkv_add_group_hierarchy(gset, g)
        payload: Dict[str, Any] = {
            "version": 1,
            "groups": sorted(gset, key=str.lower),
            "entries": [],
        }
        self._pkv_write_payload(password, payload)

    def _run(self, sub: str, args: List[str], stdin_lines: List[str], timeout: int = 120) -> str:
        if not self.binary:
            raise VaultError(
                "keepassxc-cli requis pour ouvrir un fichier .kdbx. "
                "Crée un coffre autonome .pkv pour utiliser Vault sans KeePass."
            )
        cmd = [self.binary, sub, "-q"]
        if self.keyfile:
            cmd += ["-k", str(self.keyfile)]
        cmd += args
        proc = subprocess.run(
            cmd,
            input="\n".join(stdin_lines) + "\n",
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip().splitlines()
            msg = err[-1] if err else "mot de passe ou fichier clé invalide"
            raise VaultError(msg)
        return proc.stdout

    def export_entries(self, password: str) -> List[Dict[str, str]]:
        if self.is_native_format():
            entries, _groups = self.load_all(password)
            return entries
        out = self._run("export", ["-f", "csv", str(self.db)], [password])
        entries: List[Dict[str, str]] = []
        for row in csv.DictReader(io.StringIO(out)):
            full = (row.get("Group") or "").strip("/")
            group = "/".join(full.split("/")[1:])  # on retire le nom de la base racine
            if any(part in SKIP_GROUPS for part in group.split("/")):
                continue
            entries.append(
                {
                    "group": group,
                    "title": row.get("Title") or "",
                    "username": row.get("Username") or "",
                    "password": row.get("Password") or "",
                    "url": row.get("URL") or "",
                    "notes": row.get("Notes") or "",
                }
            )
        entries.sort(key=lambda e: (e["group"].lower(), e["title"].lower()))
        return entries

    @staticmethod
    def entry_path(e: Dict[str, str]) -> str:
        g = e["group"].strip("/")
        return f"{g}/{e['title']}" if g else e["title"]

    def list_groups(self, password: str) -> List[str]:
        if self.is_native_format():
            _entries, groups = self.load_all(password)
            return groups
        out = self._run("ls", ["-R", "-f", str(self.db)], [password])
        groups = [
            ln.strip().rstrip("/")
            for ln in out.splitlines()
            if ln.strip().endswith("/") and ln.strip() != "/"
        ]
        groups = [g for g in groups if not any(part in SKIP_GROUPS for part in g.split("/"))]
        return sorted(set(groups), key=str.lower)

    @staticmethod
    def parse_xml_vault(xml_out: str) -> Tuple[List[Dict[str, str]], List[str]]:
        """Extrait entrées + groupes d'un export XML KeePass (un seul déchiffrement au lieu de deux)."""
        tree = ET.fromstring(xml_out)
        root_group = tree.find("./Root/Group")
        if root_group is None:
            raise VaultError("structure KDBX invalide : groupe racine introuvable")
        entries: List[Dict[str, str]] = []
        groups: Set[str] = set()
        field_map = {
            "Title": "title",
            "UserName": "username",
            "Password": "password",
            "URL": "url",
            "Notes": "notes",
            "otp": "totp",
            "TOTP Seed": "totp",
        }

        def walk(grp: ET.Element, parts: List[str]) -> None:
            group_path = "/".join(parts)
            for ent in grp.findall("Entry"):
                rec = {"group": group_path, "title": "", "username": "", "password": "", "url": "", "notes": ""}
                for st in ent.findall("String"):
                    key = st.findtext("Key") or ""
                    dest = field_map.get(key)
                    if dest:
                        val = st.findtext("Value") or ""
                        if dest == "totp":
                            if val:
                                rec["totp"] = val
                        else:
                            rec[dest] = val
                entries.append(rec)
            for sub in grp.findall("Group"):
                name = sub.findtext("Name") or ""
                if name in SKIP_GROUPS:
                    continue
                sub_parts = parts + [name]
                groups.add("/".join(sub_parts))
                walk(sub, sub_parts)

        walk(root_group, [])
        entries.sort(key=lambda e: (e["group"].lower(), e["title"].lower()))
        return entries, sorted(groups, key=str.lower)

    def load_all(self, password: str) -> Tuple[List[Dict[str, str]], List[str]]:
        if self.is_native_format():
            data = self._pkv_read_payload(password)
            groups: Set[str] = set()
            for g in data.get("groups", []):
                if isinstance(g, str):
                    self._pkv_add_group_hierarchy(groups, g)
            entries: List[Dict[str, str]] = []
            for raw_e in data.get("entries", []):
                if not isinstance(raw_e, dict):
                    continue
                grp = self._pkv_normalize_group(str(raw_e.get("group") or ""))
                if grp:
                    self._pkv_add_group_hierarchy(groups, grp)
                entries.append(
                    {
                        "id": str(raw_e.get("id") or ""),
                        "group": grp,
                        "title": str(raw_e.get("title") or ""),
                        "username": str(raw_e.get("username") or ""),
                        "password": str(raw_e.get("password") or ""),
                        "url": str(raw_e.get("url") or ""),
                        "notes": str(raw_e.get("notes") or ""),
                        "totp": str(raw_e.get("totp") or ""),
                    }
                )
            entries.sort(key=lambda e: (e["group"].lower(), e["title"].lower()))
            return entries, sorted(groups, key=str.lower)

        # Voie rapide KDBX : un seul export XML (un seul calcul KDF). Les erreurs d'authentification
        # remontent immédiatement ; repli CSV + ls seulement si le XML est inexploitable.
        xml_out = self._run("export", ["-f", "xml", str(self.db)], [password])
        try:
            return self.parse_xml_vault(xml_out)
        except ET.ParseError:
            pass
        entries = self.export_entries(password)
        groups = set(self.list_groups(password))
        for e in entries:
            parts = e["group"].split("/") if e["group"] else []
            for i in range(1, len(parts) + 1):
                groups.add("/".join(parts[:i]))
        return entries, sorted(groups, key=str.lower)

    def mkgroup(self, password: str, path: str, known_groups: Optional[Set[str]] = None) -> None:
        if self.is_native_format():
            norm = self._pkv_normalize_group(path)
            if not norm:
                return
            data = self._pkv_read_payload(password)
            gset: Set[str] = set()
            for g in data.get("groups", []):
                if isinstance(g, str):
                    self._pkv_add_group_hierarchy(gset, g)
            self._pkv_add_group_hierarchy(gset, norm)
            data["groups"] = sorted(gset, key=str.lower)
            self._pkv_write_payload(password, data)
            if known_groups is not None:
                self._pkv_add_group_hierarchy(known_groups, norm)
            return

        cur = ""
        for part in [p for p in path.split("/") if p]:
            cur = f"{cur}/{part}" if cur else part
            if known_groups is not None and cur in known_groups:
                continue
            try:
                self._run("mkdir", [str(self.db), cur], [password])
                if known_groups is not None:
                    known_groups.add(cur)
            except VaultError:
                if known_groups is not None:
                    known_groups.add(cur)

    def _mutate_xml(self, password: str, transform_fn: Callable[[ET.Element], None]) -> None:
        """Modifie atomiquement la base KDBX via export XML + transformation DOM + ré-import sécurisé.
        Exécute la modification en ~0.1s au lieu de multiples sous-processus séquentiels.
        """
        if not self.binary:
            raise VaultError(
                "keepassxc-cli requis pour modifier un fichier .kdbx. "
                "Utilise le format natif .pkv pour fonctionner sans KeePass."
            )
        if not self.db or not self.db.exists():
            raise VaultError(f"base de données introuvable : {self.db}")

        xml_out = self._run("export", ["-f", "xml", str(self.db)], [password])
        try:
            tree = ET.fromstring(xml_out)
        except Exception as exc:
            raise VaultError(f"analyse XML impossible : {exc}")

        root_group = tree.find("./Root/Group")
        if root_group is None:
            raise VaultError("structure KDBX invalide : groupe racine introuvable")

        transform_fn(root_group)

        parent_dir = self.db.parent if self.db.parent.exists() else Path(tempfile.gettempdir())
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".xml", dir=parent_dir, delete=False) as f_xml:
            xml_tmp_path = Path(f_xml.name)
            f_xml.write(ET.tostring(tree, encoding="utf-8").decode("utf-8"))
        try:
            xml_tmp_path.chmod(0o600)
        except OSError:
            pass

        temp_kdbx = parent_dir / f".tmp_{secrets.token_hex(6)}.kdbx"
        import_cmd = [self.binary, "import", "-q", "--set-password"]
        if self.keyfile and self.keyfile.exists():
            import_cmd += ["--set-key-file", str(self.keyfile)]
        import_cmd += [str(xml_tmp_path), str(temp_kdbx)]

        try:
            proc = subprocess.run(
                import_cmd,
                input=f"{password}\n{password}\n",
                capture_output=True,
                text=True,
                timeout=60,
            )
            if proc.returncode != 0:
                err = (proc.stderr or proc.stdout or "").strip().splitlines()
                msg = err[-1] if err else "erreur lors du ré-import de la base"
                raise VaultError(msg)
            try:
                temp_kdbx.replace(self.db)
            except OSError:
                shutil.move(str(temp_kdbx), str(self.db))
        finally:
            if xml_tmp_path.exists():
                try:
                    xml_tmp_path.unlink()
                except OSError:
                    pass
            if temp_kdbx.exists():
                try:
                    temp_kdbx.unlink()
                except OSError:
                    pass

    def rmgroup(self, password: str, path: str) -> None:
        path = path.strip("/")
        if not path:
            raise VaultError("impossible de supprimer le dossier racine")
        if self.is_native_format():
            norm = self._pkv_normalize_group(path)
            pref = norm + "/"
            data = self._pkv_read_payload(password)
            data["groups"] = [
                g for g in data.get("groups", [])
                if self._pkv_normalize_group(str(g)) != norm
                and not self._pkv_normalize_group(str(g)).startswith(pref)
            ]
            data["entries"] = [
                e for e in data.get("entries", [])
                if self._pkv_normalize_group(str(e.get("group", ""))) != norm
                and not self._pkv_normalize_group(str(e.get("group", ""))).startswith(pref)
            ]
            self._pkv_write_payload(password, data)
            return

        parts = [p for p in path.split("/") if p]
        try:
            def transform(root_group: ET.Element) -> None:
                src_parent, src_elem = _find_xml_group_parent(root_group, parts)
                if src_elem is not None and src_parent is not None:
                    src_parent.remove(src_elem)

            self._mutate_xml(password, transform)
        except Exception:
            self._run("rmdir", [str(self.db), path], [password])

    def move(self, password: str, entry: Dict[str, str], new_group: str) -> None:
        if self.is_native_format():
            dest = self._pkv_normalize_group(new_group)
            data = self._pkv_read_payload(password)
            idx = self._pkv_find_entry_index(data["entries"], entry)
            if idx < 0:
                raise VaultError(f"entrée introuvable : {entry.get('title', '')}")
            data["entries"][idx]["group"] = dest
            if dest:
                gset: Set[str] = {self._pkv_normalize_group(str(g)) for g in data.get("groups", []) if g}
                self._pkv_add_group_hierarchy(gset, dest)
                data["groups"] = sorted(gset, key=str.lower)
            self._pkv_write_payload(password, data)
            return

        self._run("mv", [str(self.db), self.entry_path(entry), new_group or "/"], [password])

    def move_group(
        self,
        password: str,
        source_group: str,
        dest_group: str,
        current_entries: Optional[List[Dict[str, str]]] = None,
        current_groups: Optional[List[str]] = None,
    ) -> str:
        """Déplace un dossier/groupe (et toutes ses entrées et sous-dossiers) vers un nouveau parent."""
        source_group = source_group.strip("/")
        dest_group = dest_group.strip("/")
        if not source_group:
            raise VaultError("impossible de déplacer le dossier racine")
        if dest_group == source_group:
            return source_group
        if dest_group and (dest_group == source_group or dest_group.startswith(source_group + "/")):
            raise VaultError("impossible de déplacer un dossier dans lui-même ou dans l'un de ses sous-dossiers")

        base_name = source_group.split("/")[-1]
        new_group = f"{dest_group}/{base_name}" if dest_group else base_name
        if new_group == source_group:
            return source_group

        if self.is_native_format():
            data = self._pkv_read_payload(password)
            pref = source_group + "/"
            new_groups: Set[str] = set()
            for g in data.get("groups", []):
                ng = self._pkv_normalize_group(str(g))
                if ng == source_group:
                    self._pkv_add_group_hierarchy(new_groups, new_group)
                elif ng.startswith(pref):
                    rel = ng[len(pref):]
                    self._pkv_add_group_hierarchy(new_groups, f"{new_group}/{rel}")
                elif ng:
                    self._pkv_add_group_hierarchy(new_groups, ng)
            self._pkv_add_group_hierarchy(new_groups, new_group)
            for e in data.get("entries", []):
                eg = self._pkv_normalize_group(str(e.get("group", "")))
                if eg == source_group:
                    e["group"] = new_group
                elif eg.startswith(pref):
                    rel = eg[len(pref):]
                    e["group"] = f"{new_group}/{rel}"
            data["groups"] = sorted(new_groups, key=str.lower)
            self._pkv_write_payload(password, data)
            return new_group

        src_parts = [p for p in source_group.split("/") if p]
        dest_parts = [p for p in dest_group.split("/") if p]

        try:
            def transform(root_group: ET.Element) -> None:
                src_parent, src_elem = _find_xml_group_parent(root_group, src_parts)
                if src_elem is None or src_parent is None:
                    raise VaultError(f"dossier source introuvable : {source_group}")
                dest_elem = _ensure_xml_group(root_group, dest_parts) if dest_parts else root_group
                src_parent.remove(src_elem)
                dest_elem.append(src_elem)

            self._mutate_xml(password, transform)
            return new_group
        except Exception:
            return self._legacy_move_group(password, source_group, dest_group, current_entries, current_groups)

    def _legacy_move_group(
        self,
        password: str,
        source_group: str,
        dest_group: str,
        current_entries: Optional[List[Dict[str, str]]] = None,
        current_groups: Optional[List[str]] = None,
    ) -> str:
        """Déplace un dossier/groupe (et toutes ses entrées et sous-dossiers) vers un nouveau parent."""
        source_group = source_group.strip("/")
        dest_group = dest_group.strip("/")
        if not source_group:
            raise VaultError("impossible de déplacer le dossier racine")
        if dest_group == source_group:
            return source_group
        if dest_group and (dest_group == source_group or dest_group.startswith(source_group + "/")):
            raise VaultError("impossible de déplacer un dossier dans lui-même ou dans l'un de ses sous-dossiers")

        base_name = source_group.split("/")[-1]
        new_group = f"{dest_group}/{base_name}" if dest_group else base_name
        if new_group == source_group:
            return source_group

        if current_entries is not None and current_groups is not None:
            entries = current_entries
            known_groups = set(current_groups)
        else:
            entries, raw_groups = self.load_all(password)
            known_groups = set(raw_groups)

        self.mkgroup(password, new_group, known_groups=known_groups)
        sub_groups = [g for g in sorted(known_groups) if g.startswith(source_group + "/")]
        for sg in sub_groups:
            rel = sg[len(source_group) + 1:]
            self.mkgroup(password, f"{new_group}/{rel}", known_groups=known_groups)

        pref = source_group + "/"
        for e in entries:
            eg = e["group"].strip("/")
            if eg == source_group:
                self.move(password, e, new_group)
            elif eg.startswith(pref):
                rel = eg[len(pref):]
                self.move(password, e, f"{new_group}/{rel}")

        for sg in sorted(sub_groups, key=lambda s: -len(s)):
            try:
                self.rmgroup(password, sg)
            except Exception:
                pass
        try:
            self.rmgroup(password, source_group)
        except Exception:
            pass

        return new_group

    def _ensure_group(self, password: str, e: Dict[str, str]) -> None:
        if e["group"].strip("/"):
            self.mkgroup(password, e["group"].strip("/"))

    def totp(self, password: str, e: Dict[str, str]) -> str:
        if self.is_native_format():
            secret = (e.get("totp") or "").strip()
            if not secret:
                data = self._pkv_read_payload(password)
                idx = self._pkv_find_entry_index(data["entries"], e)
                if idx >= 0:
                    secret = str(data["entries"][idx].get("totp") or "").strip()
            return generate_totp(secret)
        return self._run("show", ["-t", str(self.db), self.entry_path(e)], [password]).strip()

    def add(self, password: str, e: Dict[str, str]) -> None:
        if self.is_native_format():
            data = self._pkv_read_payload(password)
            grp = self._pkv_normalize_group(e.get("group", ""))
            rec = {
                "id": (e.get("id") or secrets.token_hex(12)),
                "group": grp,
                "title": str(e.get("title") or ""),
                "username": str(e.get("username") or ""),
                "password": str(e.get("password") or ""),
                "url": str(e.get("url") or ""),
                "notes": str(e.get("notes") or ""),
                "totp": str(e.get("totp") or ""),
                "attachments": {},
            }
            data["entries"].append(rec)
            if grp:
                gset: Set[str] = {self._pkv_normalize_group(str(g)) for g in data.get("groups", []) if g}
                self._pkv_add_group_hierarchy(gset, grp)
                data["groups"] = sorted(gset, key=str.lower)
            self._pkv_write_payload(password, data)
            return

        self._ensure_group(password, e)
        args = ["-u", e["username"], "--url", e["url"], "--password-prompt", str(self.db), self.entry_path(e)]
        self._run("add", args, [password, e["password"]])

    def edit(self, password: str, old: Dict[str, str], new: Dict[str, str]) -> None:
        if self.is_native_format():
            data = self._pkv_read_payload(password)
            idx = self._pkv_find_entry_index(data["entries"], old)
            if idx < 0:
                raise VaultError(f"entrée introuvable : {old.get('title', '')}")
            cur = data["entries"][idx]
            grp = self._pkv_normalize_group(new.get("group", cur.get("group", "")))
            cur["group"] = grp
            cur["title"] = str(new.get("title") or "")
            cur["username"] = str(new.get("username") or "")
            cur["password"] = str(new.get("password") or "")
            cur["url"] = str(new.get("url") or "")
            cur["notes"] = str(new.get("notes") or "")
            if "totp" in new:
                cur["totp"] = str(new.get("totp") or "")
            if grp:
                gset: Set[str] = {self._pkv_normalize_group(str(g)) for g in data.get("groups", []) if g}
                self._pkv_add_group_hierarchy(gset, grp)
                data["groups"] = sorted(gset, key=str.lower)
            self._pkv_write_payload(password, data)
            return

        args = ["-u", new["username"], "--url", new["url"], "--password-prompt"]
        if new["title"] != old["title"]:
            args += ["-t", new["title"]]
        args += [str(self.db), self.entry_path(old)]
        self._run("edit", args, [password, new["password"]])

    def remove(self, password: str, e: Dict[str, str]) -> None:
        if self.is_native_format():
            data = self._pkv_read_payload(password)
            idx = self._pkv_find_entry_index(data["entries"], e)
            if idx < 0:
                raise VaultError(f"entrée introuvable : {e.get('title', '')}")
            data["entries"].pop(idx)
            self._pkv_write_payload(password, data)
            return

        self._run("rm", [str(self.db), self.entry_path(e)], [password])

    # --- Gestion des Fichiers Joints (Attachments) ---
    def list_attachments(self, password: str, e: Dict[str, str]) -> List[str]:
        if self.is_native_format():
            try:
                data = self._pkv_read_payload(password)
                idx = self._pkv_find_entry_index(data["entries"], e)
                if idx < 0:
                    return []
                att = data["entries"][idx].get("attachments") or {}
                if not isinstance(att, dict):
                    return []
                return sorted(str(k) for k in att.keys())
            except Exception:
                return []

        try:
            out = self._run("show", ["--show-attachments", str(self.db), self.entry_path(e)], [password])
            lines = out.splitlines()
            res = []
            capture = False
            for line in lines:
                if "Fichiers joints" in line or "Attachments" in line:
                    capture = True
                    continue
                if capture:
                    stripped = line.strip()
                    if not stripped:
                        continue
                    m = re.match(r"^(.+?)\s*\([0-9.]+\s*[kKMGTP]?B\)$", stripped)
                    if m:
                        res.append(m.group(1).strip())
                    else:
                        res.append(stripped)
            return res
        except Exception:
            return []

    def import_attachment(self, password: str, e: Dict[str, str], filepath: Path) -> None:
        if self.is_native_format():
            fp = Path(filepath)
            if not fp.is_file():
                raise VaultError(f"fichier introuvable : {fp}")
            data = self._pkv_read_payload(password)
            idx = self._pkv_find_entry_index(data["entries"], e)
            if idx < 0:
                raise VaultError(f"entrée introuvable : {e.get('title', '')}")
            att = data["entries"][idx].setdefault("attachments", {})
            if not isinstance(att, dict):
                att = {}
                data["entries"][idx]["attachments"] = att
            att[fp.name] = base64.b64encode(fp.read_bytes()).decode("ascii")
            self._pkv_write_payload(password, data)
            return

        self._run(
            "attachment-import",
            ["-f", str(self.db), self.entry_path(e), filepath.name, str(filepath)],
            [password],
        )

    def export_attachment(self, password: str, e: Dict[str, str], attach_name: str, dest_path: Path) -> None:
        if self.is_native_format():
            data = self._pkv_read_payload(password)
            idx = self._pkv_find_entry_index(data["entries"], e)
            if idx < 0:
                raise VaultError(f"entrée introuvable : {e.get('title', '')}")
            att = data["entries"][idx].get("attachments") or {}
            if attach_name not in att:
                raise VaultError(f"pièce jointe introuvable : {attach_name}")
            raw_bytes = base64.b64decode(att[attach_name].encode("ascii"))
            dest = Path(dest_path)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(raw_bytes)
            return

        self._run(
            "attachment-export",
            [str(self.db), self.entry_path(e), attach_name, str(dest_path)],
            [password],
        )

    def remove_attachment(self, password: str, e: Dict[str, str], attach_name: str) -> None:
        if self.is_native_format():
            data = self._pkv_read_payload(password)
            idx = self._pkv_find_entry_index(data["entries"], e)
            if idx < 0:
                raise VaultError(f"entrée introuvable : {e.get('title', '')}")
            att = data["entries"][idx].get("attachments") or {}
            if isinstance(att, dict):
                att.pop(attach_name, None)
            self._pkv_write_payload(password, data)
            return

        self._run(
            "attachment-rm",
            [str(self.db), self.entry_path(e), attach_name],
            [password],
        )

    def migrate_kdbx_to_pkv(
        self,
        src_password: str,
        dest_pkv: Path,
        dest_password: Optional[str] = None,
        dest_keyfile: Optional[Path] = None,
        include_attachments: bool = True,
        cached_entries: Optional[List[Dict[str, str]]] = None,
        cached_groups: Optional[List[str]] = None,
    ) -> Tuple[int, int, int]:
        """Migre une base KeePass (.kdbx) vers un coffre autonome chiffré (.pkv).
        Retourne (nb_entrées, nb_dossiers, nb_pièces_jointes).
        """
        if self.is_native_format():
            raise VaultError("la base active est déjà au format autonome .pkv")
        if not self.db or not self.db.exists():
            raise VaultError("aucune base .kdbx valide à migrer")
        dest = Path(os.path.expanduser(str(dest_pkv)))
        if dest.suffix.lower() != ".pkv":
            dest = dest.with_suffix(".pkv")

        if cached_entries is not None and cached_groups is not None:
            src_entries = [dict(e) for e in cached_entries]
            src_groups = list(cached_groups)
        else:
            src_entries, src_groups = self.load_all(src_password)

        gset: Set[str] = set()
        for g in src_groups:
            self._pkv_add_group_hierarchy(gset, g)

        migrated_entries: List[Dict[str, Any]] = []
        total_att = 0

        with tempfile.TemporaryDirectory(prefix="pk_kdbx_mig_") as tmp_dir:
            tmp_root = Path(tmp_dir)
            for idx, e in enumerate(src_entries):
                grp = self._pkv_normalize_group(e.get("group", ""))
                if grp:
                    self._pkv_add_group_hierarchy(gset, grp)
                att_map: Dict[str, str] = {}
                if include_attachments and self.binary:
                    att_names = self.list_attachments(src_password, e)
                    for a_idx, att_name in enumerate(att_names):
                        tmp_out = tmp_root / f"att_{idx}_{a_idx}"
                        try:
                            self.export_attachment(src_password, e, att_name, tmp_out)
                            if tmp_out.is_file():
                                att_map[att_name] = base64.b64encode(tmp_out.read_bytes()).decode("ascii")
                                total_att += 1
                        except Exception:
                            pass
                migrated_entries.append(
                    {
                        "id": secrets.token_hex(12),
                        "group": grp,
                        "title": str(e.get("title") or ""),
                        "username": str(e.get("username") or ""),
                        "password": str(e.get("password") or ""),
                        "url": str(e.get("url") or ""),
                        "notes": str(e.get("notes") or ""),
                        "totp": str(e.get("totp") or ""),
                        "attachments": att_map,
                    }
                )

        target_backend = KeePassBackend(dest, dest_keyfile)
        target_backend._pkv_iterations = self._pkv_iterations
        payload: Dict[str, Any] = {
            "version": 1,
            "groups": sorted(gset, key=str.lower),
            "entries": migrated_entries,
        }
        target_backend._pkv_write_payload(dest_password if dest_password is not None else src_password, payload)
        return len(migrated_entries), len(payload["groups"]), total_att


def _active_config_path() -> Path:
    env_cfg = os.environ.get("PROJECT_K_VAULT_CONFIG_PATH")
    if env_cfg:
        return Path(os.path.expanduser(env_cfg))
    return CONFIG_PATH


def detect_paths() -> Tuple[Optional[Path], Optional[Path]]:
    db: Optional[str] = None
    key: Optional[str] = None
    cfg_path = _active_config_path()
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        db, key = cfg.get("db"), cfg.get("keyfile")
    except Exception:
        pass
    if db == "None":
        db = None
    if key == "None":
        key = None
    if not db and DEFAULT_VAULT_PATH.exists():
        db = str(DEFAULT_VAULT_PATH)
    if not db and shutil.which("keepassxc-cli"):
        ini = Path(os.path.expanduser("~/.cache/keepassxc/keepassxc.ini"))
        try:
            raw = ini.read_text(encoding="utf-8", errors="replace")
            raw = re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), raw)
            raw = raw.replace("\\0", "").replace("\\n", "\n")
            m = re.search(r"LastDatabases=(\S+?\.kdbx)", raw)
            if m:
                db = m.group(1)
            seg = raw.split("LastKeyFiles=", 1)[-1] if "LastKeyFiles=" in raw else ""
            for cand in re.findall(r"(/[\w./ +-]+)", seg):
                if not cand.endswith(".kdbx") and not key:
                    key = cand
        except Exception:
            pass
    if db == "None":
        db = None
    if key == "None":
        key = None
    dbp = Path(os.path.expanduser(db)) if db else None
    kp = Path(os.path.expanduser(key)) if key else None
    return dbp, (kp if kp and kp.exists() else None)


def save_paths(db: Optional[Path], key: Optional[Path]) -> None:
    cfg_path = _active_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "db": str(db) if db and str(db) != "None" else None,
        "keyfile": str(key) if key and str(key) != "None" else None,
    }
    cfg_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    try:
        cfg_path.chmod(0o600)
    except OSError:
        pass


def generate_custom_password(
    length: int = 20,
    use_upper: bool = True,
    use_lower: bool = True,
    use_digits: bool = True,
    use_special: bool = True,
    custom_chars: str = "",
) -> str:
    pool = ""
    if custom_chars:
        pool = custom_chars
    else:
        if use_upper:
            pool += string.ascii_uppercase
        if use_lower:
            pool += string.ascii_lowercase
        if use_digits:
            pool += string.digits
        if use_special:
            pool += "!@#$%^&*-_=+?"
    if not pool:
        pool = string.ascii_letters + string.digits

    length = max(4, min(128, length))
    return "".join(secrets.choice(pool) for _ in range(length))


# ── Explorateur de Fichiers Minimaliste Project_K ─────────────────────
class ProjectKFilePickerDialog(Gtk.Dialog):
    """Explorateur de fichiers minimaliste Monochrome Wireframe pour Project_K.
    Remplace les boîtes grises natives GTK par un sélecteur épuré, rapide et cohérent.
    """

    def __init__(
        self,
        parent_window: Optional[Gtk.Window] = None,
        title: str = "project_k // sélection de fichier",
        start_dir: Optional[Path] = None,
        file_patterns: Optional[List[str]] = None,
        filter_label: str = "fichiers compatibles",
    ) -> None:
        super().__init__(title=title, transient_for=parent_window, modal=True)
        self.set_decorated(False)
        self.set_default_size(760, 500)
        self.set_resizable(True)

        self.selected_path: Optional[Path] = None
        self.file_patterns = [p.lower() for p in (file_patterns or [])]
        self.filter_only_patterns = bool(self.file_patterns)
        self.filter_label = filter_label
        self._search_timeout_id: int = 0

        cur = Path(start_dir or Path.home()).expanduser().resolve()
        if not cur.is_dir():
            cur = cur.parent if cur.parent.is_dir() else Path.home()
        self.current_dir: Path = cur
        self.search_filter: str = ""

        box = self.get_content_area()
        box.set_spacing(10)
        box.set_border_width(14)
        box.get_style_context().add_class("pk-overlay-dialog")

        # ── 1. En-tête ──
        top_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        lbl_title = Gtk.Label(label=title, xalign=0)
        lbl_title.get_style_context().add_class("pk-accent")
        top_bar.pack_start(lbl_title, True, True, 0)

        btn_close = Gtk.Button(label="×")
        btn_close.get_style_context().add_class("pk-ghost")
        btn_close.set_can_focus(False)
        btn_close.connect("clicked", lambda *_: self.response(Gtk.ResponseType.CANCEL))
        top_bar.pack_start(btn_close, False, False, 0)
        box.pack_start(top_bar, False, False, 0)

        # ── 2. Barre d'adresse & recherche ──
        bar_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        lbl_prompt = Gtk.Label(label="❯")
        lbl_prompt.get_style_context().add_class("pk-accent")
        bar_row.pack_start(lbl_prompt, False, False, 0)

        self.entry_path = Gtk.Entry()
        self.entry_path.set_text(str(self.current_dir))
        self.entry_path.get_style_context().add_class("pk-minimal-entry")
        self.entry_path.set_tooltip_text("Chemin du dossier (Entrée pour valider)")
        self.entry_path.connect("activate", self._on_path_entered)
        bar_row.pack_start(self.entry_path, True, True, 0)

        self.entry_search = Gtk.Entry()
        self.entry_search.set_placeholder_text("filtrer...")
        self.entry_search.set_width_chars(16)
        self.entry_search.get_style_context().add_class("pk-minimal-entry")
        self.entry_search.connect("changed", self._on_search_changed)
        bar_row.pack_start(self.entry_search, False, False, 0)
        box.pack_start(bar_row, False, False, 2)

        # ── 3. Corps principal (Paned: Raccourcis / Fichiers) ──
        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        paned.set_position(160)
        paned.set_wide_handle(False)

        # Volet Raccourcis
        side_scroll = Gtk.ScrolledWindow()
        side_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        side_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        side_box.set_size_request(150, -1)

        lbl_side = Gtk.Label(label="emplacements", xalign=0)
        lbl_side.get_style_context().add_class("pk-muted")
        side_box.pack_start(lbl_side, False, False, 4)

        shortcuts = [
            ("Accueil (~)", Path.home()),
            ("Home (Dossier)", Path.home() / "Home"),
            ("Documents", Path.home() / "Documents"),
            ("Téléchargements", Path.home() / "Téléchargements"),
            ("Downloads", Path.home() / "Downloads"),
            ("Bureau", Path.home() / "Bureau"),
            ("Desktop", Path.home() / "Desktop"),
            ("Projet (Project_k)", PROJECT_ROOT),
            ("Système (/)", Path("/")),
        ]
        seen_paths: Set[Path] = set()
        for name, p in shortcuts:
            if p.exists() and p.is_dir() and p not in seen_paths:
                seen_paths.add(p)
                btn = Gtk.Button(label=f"📁 {name}")
                btn.get_style_context().add_class("pk-ghost")
                btn.set_can_focus(False)
                for c in btn.get_children():
                    if isinstance(c, Gtk.Label):
                        c.set_xalign(0.0)
                btn.connect("clicked", lambda *_, target=p: self.navigate_to(target))
                side_box.pack_start(btn, False, False, 1)

        side_scroll.add(side_box)
        paned.pack1(side_scroll, False, False)

        # Volet Liste des Fichiers
        files_scroll = Gtk.ScrolledWindow()
        files_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self.files_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        files_scroll.add(self.files_list_box)
        paned.pack2(files_scroll, True, True)

        box.pack_start(paned, True, True, 2)

        # ── 4. Barre d'action inférieure ──
        bottom_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.lbl_selected = Gtk.Label(label="sélection : aucun fichier", xalign=0)
        self.lbl_selected.set_ellipsize(Pango.EllipsizeMode.START)
        self.lbl_selected.set_max_width_chars(36)
        self.lbl_selected.get_style_context().add_class("pk-muted")
        bottom_bar.pack_start(self.lbl_selected, True, True, 0)

        if self.file_patterns:
            self.btn_toggle_filter = Gtk.Button(label=self.filter_label)
            self.btn_toggle_filter.get_style_context().add_class("pk-tag-active")
            self.btn_toggle_filter.connect("clicked", self._on_toggle_filter)
            bottom_bar.pack_start(self.btn_toggle_filter, False, False, 0)

        btn_cancel = Gtk.Button(label="Annuler")
        btn_cancel.get_style_context().add_class("pk-ghost")
        btn_cancel.connect("clicked", lambda *_: self.response(Gtk.ResponseType.CANCEL))
        bottom_bar.pack_start(btn_cancel, False, False, 0)

        self.btn_select = Gtk.Button(label="Sélectionner")
        self.btn_select.get_style_context().add_class("pk-tag-active")
        self.btn_select.set_sensitive(False)
        self.btn_select.connect("clicked", lambda *_: self.response(Gtk.ResponseType.ACCEPT))
        bottom_bar.pack_start(self.btn_select, False, False, 0)

        box.pack_start(bottom_bar, False, False, 0)

        self.connect("destroy", self._on_dialog_destroy)
        self.refresh_files()

    def _on_dialog_destroy(self, *_args: Any) -> None:
        if getattr(self, "_search_timeout_id", 0) != 0:
            GLib.source_remove(self._search_timeout_id)
            self._search_timeout_id = 0

    def navigate_to(self, new_dir: Path) -> None:
        new_dir = new_dir.resolve()
        if new_dir.is_dir():
            if getattr(self, "_search_timeout_id", 0) != 0:
                GLib.source_remove(self._search_timeout_id)
                self._search_timeout_id = 0
            self.current_dir = new_dir
            self.entry_path.set_text(str(self.current_dir))
            self.search_filter = ""
            self.entry_search.set_text("")
            self.refresh_files()

    def _on_path_entered(self, entry: Gtk.Entry) -> None:
        raw = entry.get_text().strip()
        p = Path(os.path.expanduser(raw)).resolve()
        if p.is_dir():
            self.navigate_to(p)
        elif p.is_file():
            self._select_file(p)
            self.response(Gtk.ResponseType.ACCEPT)

    def _on_search_changed(self, entry: Gtk.Entry) -> None:
        if getattr(self, "_search_timeout_id", 0) != 0:
            GLib.source_remove(self._search_timeout_id)
            self._search_timeout_id = 0

        def do_search() -> bool:
            self._search_timeout_id = 0
            self.search_filter = self.entry_search.get_text().strip().lower()
            self.refresh_files()
            return False

        self._search_timeout_id = GLib.timeout_add(100, do_search)

    def _on_toggle_filter(self, *_args: Any) -> None:
        self.filter_only_patterns = not self.filter_only_patterns
        ctx = self.btn_toggle_filter.get_style_context()
        if self.filter_only_patterns:
            ctx.add_class("pk-tag-active")
            ctx.remove_class("pk-tag")
            self.btn_toggle_filter.set_label(self.filter_label)
        else:
            ctx.remove_class("pk-tag-active")
            ctx.add_class("pk-tag")
            self.btn_toggle_filter.set_label("tous les fichiers (*)")
        self.refresh_files()

    def _select_file(self, path: Path) -> None:
        self.selected_path = path
        self.lbl_selected.set_text(f"sélection : {path.name}")
        self.lbl_selected.set_tooltip_text(str(path))
        self.lbl_selected.get_style_context().remove_class("pk-muted")
        self.lbl_selected.get_style_context().add_class("pk-accent")
        self.btn_select.set_sensitive(True)

    def _matches_pattern(self, p: Path) -> bool:
        if not self.file_patterns:
            return True
        ext = p.suffix.lower()
        name_lower = p.name.lower()
        for pat in self.file_patterns:
            pat_clean = pat.lstrip(".").lower()
            if ext == pat:
                return True
            if pat_clean in ("key", "keyx") and ("key" in name_lower or name_lower == "key"):
                return True
            if name_lower.endswith(pat) or name_lower == pat_clean:
                return True
        return False

    def refresh_files(self) -> None:
        for ch in self.files_list_box.get_children():
            self.files_list_box.remove(ch)

        if not self.search_filter and self.current_dir.parent != self.current_dir:
            btn_up = Gtk.Button(label="📁 .. (dossier parent)")
            btn_up.get_style_context().add_class("pk-ghost")
            for c in btn_up.get_children():
                if isinstance(c, Gtk.Label):
                    c.set_xalign(0.0)
            btn_up.connect("clicked", lambda *_: self.navigate_to(self.current_dir.parent))
            self.files_list_box.pack_start(btn_up, False, False, 1)

        dirs: List[Path] = []
        files: List[Tuple[Path, str]] = []  # (fichier, libellé d'affichage)

        if len(self.search_filter) >= 2:
            # Recherche rapide en profondeur (jusqu'à 2 sous-niveaux)
            seen_files: Set[Path] = set()
            try:
                for root, dirnames, filenames in os.walk(str(self.current_dir)):
                    rel = os.path.relpath(root, str(self.current_dir))
                    depth = 0 if rel == "." else len(rel.split(os.sep))
                    # Ne pas descendre dans les dossiers cachés
                    dirnames[:] = [d for d in dirnames if not d.startswith(".")]
                    if depth >= 2:
                        dirnames.clear()

                    for fn in filenames:
                        if fn.startswith("."):
                            continue
                        if self.search_filter in fn.lower():
                            fp = Path(root) / fn
                            if fp in seen_files:
                                continue
                            seen_files.add(fp)
                            if self.filter_only_patterns and self.file_patterns and not self._matches_pattern(fp):
                                continue
                            lbl = fn if rel == "." else f"{rel}/{fn}"
                            files.append((fp, lbl))

                    for dn in dirnames:
                        if self.search_filter in dn.lower():
                            dp = Path(root) / dn
                            if rel == ".":
                                dirs.append(dp)
            except OSError:
                pass
        else:
            try:
                entries = list(self.current_dir.iterdir())
            except PermissionError:
                lbl_err = Gtk.Label(label="permission refusée pour ce dossier", xalign=0)
                lbl_err.get_style_context().add_class("pk-tag-danger")
                self.files_list_box.pack_start(lbl_err, False, False, 6)
                self.files_list_box.show_all()
                return
            except OSError as exc:
                lbl_err = Gtk.Label(label=f"erreur : {exc}", xalign=0)
                lbl_err.get_style_context().add_class("pk-tag-danger")
                self.files_list_box.pack_start(lbl_err, False, False, 6)
                self.files_list_box.show_all()
                return

            for e in entries:
                name = e.name
                if name.startswith(".") and not self.search_filter:
                    continue
                if self.search_filter and self.search_filter not in name.lower():
                    continue
                if e.is_dir():
                    dirs.append(e)
                elif e.is_file():
                    if self.filter_only_patterns and self.file_patterns and not self._matches_pattern(e):
                        continue
                    files.append((e, e.name))

        dirs.sort(key=lambda p: p.name.lower())
        files.sort(key=lambda item: item[1].lower())

        for d in dirs:
            btn_dir = Gtk.Button(label=f"📁 {d.name}/")
            btn_dir.get_style_context().add_class("pk-ghost")
            for c in btn_dir.get_children():
                if isinstance(c, Gtk.Label):
                    c.set_xalign(0.0)
            btn_dir.connect("clicked", lambda *_, target=d: self.navigate_to(target))
            self.files_list_box.pack_start(btn_dir, False, False, 1)

        for f, disp_name in files:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            is_matching = self._matches_pattern(f)

            btn_file = Gtk.Button(label=f"  {disp_name}")
            btn_file.get_style_context().add_class("pk-ghost")
            if is_matching:
                btn_file.get_style_context().add_class("pk-accent")
            for c in btn_file.get_children():
                if isinstance(c, Gtk.Label):
                    c.set_xalign(0.0)

            def on_file_click(_btn: Gtk.Button, target=f) -> None:
                self._select_file(target)

            btn_file.connect("clicked", on_file_click)

            def on_file_press(_btn: Gtk.Button, event: Gdk.EventButton, target=f) -> bool:
                if event.type == Gdk.EventType._2BUTTON_PRESS:
                    self._select_file(target)
                    self.response(Gtk.ResponseType.ACCEPT)
                    return True
                return False

            btn_file.connect("button-press-event", on_file_press)
            row.pack_start(btn_file, True, True, 0)

            try:
                sz = f.stat().st_size
                sz_str = f"{sz} B" if sz < 1024 else (f"{sz/1024:.1f} KB" if sz < 1048576 else f"{sz/1048576:.1f} MB")
                lbl_size = Gtk.Label(label=sz_str, xalign=1)
                lbl_size.get_style_context().add_class("pk-muted")
                row.pack_end(lbl_size, False, False, 4)
            except OSError:
                pass

            self.files_list_box.pack_start(row, False, False, 1)

        if not dirs and not files:
            lbl_empty = Gtk.Label(label="aucun élément dans ce dossier", xalign=0)
            lbl_empty.get_style_context().add_class("pk-muted")
            self.files_list_box.pack_start(lbl_empty, False, False, 6)

        self.files_list_box.show_all()


# ── Fenêtre Principale Ultra-Minimaliste ──────────────────────────────
class VaultWindow(BaseMinimalViewerWindow):
    def __init__(
        self,
        db: Optional[Path],
        keyfile: Optional[Path],
        theme_engine: Optional[ThemeEngine] = None,
        standalone: bool = False,
        enable_ipc: bool = True,
    ) -> None:
        actual_db = db or DEFAULT_VAULT_PATH
        super().__init__(actual_db, "vault", theme_engine=theme_engine, standalone=standalone, width=880, height=580)
        self.backend = KeePassBackend(db, keyfile)
        if not db:
            self.lbl_title.set_text("Coffre · aucune base")
            self.set_title("Coffre · aucune base")
        self.master: Optional[str] = None
        self.entries: List[Dict[str, str]] = []
        self.groups: List[str] = []
        self.sel_group: Optional[str] = None
        self.current: Optional[Dict[str, str]] = None
        self._building_tree = False
        self._clip_timer = 0
        self._lock_timer = 0
        self._ipc_server: Optional[VaultIPCServer] = None

        self._inject_custom_css()

        self.stack = Gtk.Stack()
        self.body_box.pack_start(self.stack, True, True, 0)
        self._build_lock_page()
        self._build_main_page()
        self._show_lock()

        # Contrôles supérieurs
        self.btn_toggle_folders = Gtk.Button(label="dossiers")
        self.btn_toggle_folders.get_style_context().add_class("pk-tag")
        self.btn_toggle_folders.set_tooltip_text("Afficher/Masquer le volet des dossiers (F2)")
        self.btn_toggle_folders.connect("clicked", lambda *_: self.toggle_folders_panel())
        self.controls_box.pack_start(self.btn_toggle_folders, False, False, 0)

        self.btn_pw_generator = Gtk.Button(label="générateur")
        self.btn_pw_generator.get_style_context().add_class("pk-tag")
        self.btn_pw_generator.set_tooltip_text("Générateur de mot de passe paramétrable (Ctrl+G)")
        self.btn_pw_generator.connect("clicked", lambda *_: self.open_password_generator_dialog())
        self.controls_box.pack_start(self.btn_pw_generator, False, False, 0)

        self.btn_db_settings = Gtk.Button(label="base / clé")
        self.btn_db_settings.get_style_context().add_class("pk-tag")
        self.btn_db_settings.set_tooltip_text("Afficher ou modifier la base de données et le fichier clé")
        self.btn_db_settings.connect("clicked", lambda *_: self._open_vault_settings_dialog())
        self.controls_box.pack_start(self.btn_db_settings, False, False, 0)

        self.btn_browser_bridge = Gtk.Button(label="ext: zen")
        self.btn_browser_bridge.get_style_context().add_class("pk-tag")
        self.btn_browser_bridge.set_tooltip_text("Connecter l'extension Firefox / Zen Browser à Vault")
        self.btn_browser_bridge.connect("clicked", lambda *_: self._open_browser_bridge_dialog())
        self.controls_box.pack_start(self.btn_browser_bridge, False, False, 0)

        self.btn_migrate_pkv = Gtk.Button(label="migrer → .pkv")
        self.btn_migrate_pkv.get_style_context().add_class("pk-tag-active")
        self.btn_migrate_pkv.set_tooltip_text("Migrer cette base KeePass (.kdbx) vers un coffre autonome .pkv")
        self.btn_migrate_pkv.set_no_show_all(True)
        self.btn_migrate_pkv.set_visible(False)
        self.btn_migrate_pkv.connect("clicked", lambda *_: self._open_migrate_to_pkv_dialog())
        self.controls_box.pack_start(self.btn_migrate_pkv, False, False, 0)

        self.btn_lock = Gtk.Button(label="verrouiller")
        self.btn_lock.get_style_context().add_class("pk-tag")
        self.btn_lock.connect("clicked", lambda *_: self.lock())
        self.controls_box.pack_start(self.btn_lock, False, False, 0)

        self._update_migrate_button_visibility()

        self.connect("key-press-event", self._on_activity)
        self.connect("motion-notify-event", self._on_activity)
        self.add_events(Gdk.EventMask.POINTER_MOTION_MASK)
        self.connect("destroy", self._on_vault_destroy)

        if enable_ipc:
            self._ipc_server = VaultIPCServer(
                is_unlocked_fn=lambda: self.master is not None,
                get_entries_fn=lambda: list(self.entries),
            )
            self._ipc_server.start()

    def _on_vault_destroy(self, *_args: Any) -> None:
        self._cancel_timers()
        if self._ipc_server is not None:
            self._ipc_server.stop()
            self._ipc_server = None

    def _open_browser_bridge_dialog(self) -> None:
        dlg = Gtk.Dialog(title="vault // extension firefox / zen", transient_for=self, flags=0)
        dlg.set_default_size(540, 260)
        box = dlg.get_content_area()
        box.set_border_width(14)
        box.set_spacing(10)

        ext_dir = PROJECT_ROOT / "app" / "vault-extension"
        sock_txt = str(self._ipc_server.socket_path) if self._ipc_server is not None else "désactivé"
        http_txt = (
            f"127.0.0.1:{self._ipc_server.http_port} (jeton 256-bit)"
            if (self._ipc_server is not None and self._ipc_server.http_port)
            else "désactivé"
        )
        state_txt = "déverrouillé (prêt)" if self.master is not None else "verrouillé"

        lbl_h = Gtk.Label(label="PONT EXTENSION FIREFOX / ZEN BROWSER", xalign=0)
        lbl_h.get_style_context().add_class("pk-accent")
        box.pack_start(lbl_h, False, False, 0)

        lbl_info = Gtk.Label(
            label=(
                f"État du coffre : {state_txt}\n"
                f"Pont loopback sécurisé : {http_txt}\n"
                f"Socket IPC local (0600) : {sock_txt}\n\n"
                "1) Clique ci-dessous pour préparer le pont + générer pk-vault-extension.xpi.\n"
                "2) Dans Zen / Firefox, ouvre about:debugging#/runtime/this-firefox → Charger un module\n"
                "   complémentaire temporaire → sélectionne ~/Téléchargements/pk-vault-extension.xpi."
            ),
            xalign=0,
        )
        lbl_info.set_line_wrap(True)
        lbl_info.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        lbl_info.get_style_context().add_class("pk-muted")
        box.pack_start(lbl_info, True, True, 0)

        lbl_res = Gtk.Label(label="", xalign=0)
        lbl_res.set_line_wrap(True)
        lbl_res.get_style_context().add_class("pk-accent")
        box.pack_start(lbl_res, False, False, 0)

        row_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_inst = Gtk.Button(label="installer le pont + générer .xpi")
        btn_inst.get_style_context().add_class("pk-tag-active")

        def _do_install(*_a: Any) -> None:
            try:
                paths = install_native_messaging_manifest()
                xpi = package_extension_xpi()
                lbl_res.set_text(f"OK : {xpi.name} généré + {len(paths)} manifeste(s) installé(s).")
            except Exception as exc:
                lbl_res.set_text(f"Erreur installation : {exc}")

        btn_inst.connect("clicked", _do_install)
        row_btns.pack_start(btn_inst, False, False, 0)

        btn_close = Gtk.Button(label="fermer")
        btn_close.get_style_context().add_class("pk-ghost")
        btn_close.connect("clicked", lambda *_: dlg.response(Gtk.ResponseType.CLOSE))
        row_btns.pack_end(btn_close, False, False, 0)
        box.pack_end(row_btns, False, False, 0)

        dlg.show_all()
        dlg.run()
        dlg.destroy()

    def _inject_custom_css(self) -> None:
        css = """
        treeview.pk-vault-tree {
            background-color: transparent;
            border: none;
            color: #f4f4f5;
        }
        treeview.pk-vault-tree:selected, treeview.pk-vault-tree:selected:focus {
            background-color: rgba(255, 255, 255, 0.12);
            color: #ffffff;
        }
        treeview.pk-vault-tree cell {
            padding: 5px 8px;
        }
        treeview.pk-vault-tree header button {
            background-image: none;
            background-color: rgba(255, 255, 255, 0.03);
            color: rgba(255, 255, 255, 0.65);
            border: none;
            border-bottom: 1px solid rgba(255, 255, 255, 0.14);
            border-right: 1px solid rgba(255, 255, 255, 0.04);
            padding: 5px 8px;
            font-size: 11px;
            font-weight: 600;
            text-shadow: none;
            box-shadow: none;
        }
        treeview.pk-vault-tree header button:hover {
            background-color: rgba(255, 255, 255, 0.08);
            color: #ffffff;
        }
        .pk-sidebar-header {
            font-size: 11px;
            font-weight: bold;
            letter-spacing: 0.5px;
            padding: 4px 6px;
            border-bottom: 1px solid rgba(255, 255, 255, 0.12);
        }
        .pk-detail-label {
            font-size: 11px;
            color: rgba(255, 255, 255, 0.55);
            min-width: 95px;
        }
        .pk-field-entry {
            background-color: rgba(255, 255, 255, 0.03);
            border: 1px solid rgba(255, 255, 255, 0.12);
            border-radius: 3px;
            padding: 4px 8px;
            min-height: 24px;
            font-family: inherit;
            color: #f4f4f5;
        }
        .pk-field-entry:focus {
            border: 1px solid rgba(255, 255, 255, 0.40);
            background-color: rgba(255, 255, 255, 0.06);
            outline: none;
            box-shadow: none;
        }
        .pk-overlay-dialog {
            background-color: #0d0e11;
            border: 1px solid rgba(255, 255, 255, 0.20);
            border-radius: 4px;
            padding: 16px;
            box-shadow: 0 16px 40px rgba(0, 0, 0, 0.70);
        }
        combobox button.combo {
            background-image: none;
            background-color: rgba(255, 255, 255, 0.03);
            border: 1px solid rgba(255, 255, 255, 0.12);
            border-radius: 3px;
            color: #f4f4f5;
            padding: 2px 6px;
            min-height: 24px;
            box-shadow: none;
        }
        combobox button.combo:hover {
            border-color: rgba(255, 255, 255, 0.35);
        }
        scale trough {
            background-color: rgba(255, 255, 255, 0.12);
            border-radius: 2px;
            min-height: 4px;
        }
        scale highlight {
            background-color: rgba(255, 255, 255, 0.55);
            border-radius: 2px;
        }
        scale slider {
            background-color: #ffffff;
            border: 1px solid #000000;
            border-radius: 50%;
            min-width: 14px;
            min-height: 14px;
            box-shadow: none;
        }
        checkbutton check {
            background-image: none;
            background-color: rgba(255, 255, 255, 0.04);
            border: 1px solid rgba(255, 255, 255, 0.22);
            border-radius: 3px;
            min-width: 14px;
            min-height: 14px;
        }
        checkbutton check:checked {
            background-color: rgba(255, 255, 255, 0.85);
            color: #000000;
            border-color: #ffffff;
        }
        button.pk-tag-danger {
            background-image: none;
            background-color: rgba(239, 68, 68, 0.12);
            color: #ef4444;
            border: 1px solid rgba(239, 68, 68, 0.50);
            border-radius: 4px;
            padding: 2px 8px;
            min-height: 22px;
            min-width: 0px;
            font-size: 11px;
            font-weight: bold;
            box-shadow: none;
            outline: none;
        }
        button.pk-tag-danger:hover {
            background-color: rgba(239, 68, 68, 0.25);
            border-color: #ef4444;
            color: #ffffff;
        }
        """
        provider = Gtk.CssProvider()
        provider.load_from_data(css.encode("utf-8"))
        screen = Gdk.Screen.get_default()
        if screen:
            Gtk.StyleContext.add_provider_for_screen(screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)

    # ── Page de Verrouillage & Configuration Base / Clé ───────────────
    def _build_lock_page(self) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_valign(Gtk.Align.CENTER)
        box.set_halign(Gtk.Align.CENTER)

        title = Gtk.Label(label="project_k // vault")
        title.get_style_context().add_class("pk-accent")
        box.pack_start(title, False, False, 2)

        self.lbl_format_badge = Gtk.Label(label="")
        self.lbl_format_badge.get_style_context().add_class("pk-muted")
        box.pack_start(self.lbl_format_badge, False, False, 0)

        # ── Sélecteur Base de Données (.pkv natif ou .kdbx KeePass) ──
        row_db = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        row_db.set_halign(Gtk.Align.CENTER)
        lbl_db_desc = Gtk.Label(label="base :", xalign=0)
        lbl_db_desc.get_style_context().add_class("pk-muted")
        row_db.pack_start(lbl_db_desc, False, False, 0)

        self.lbl_db = Gtk.Label(label="", xalign=0)
        self.lbl_db.set_max_width_chars(32)
        self.lbl_db.set_ellipsize(Pango.EllipsizeMode.START)
        row_db.pack_start(self.lbl_db, False, False, 0)

        btn_choose_db = Gtk.Button(label="changer la base")
        btn_choose_db.get_style_context().add_class("pk-tag")
        btn_choose_db.set_tooltip_text("Sélectionner un coffre natif (.pkv) ou une base KeePass (.kdbx)")
        btn_choose_db.connect("clicked", self._on_choose_db)
        row_db.pack_start(btn_choose_db, False, False, 0)

        btn_new_db = Gtk.Button(label="+ nouveau coffre")
        btn_new_db.get_style_context().add_class("pk-tag")
        btn_new_db.set_tooltip_text("Créer un nouveau coffre autonome chiffré .pkv (sans KeePass)")
        btn_new_db.connect("clicked", lambda *_: self._open_create_vault_dialog())
        row_db.pack_start(btn_new_db, False, False, 0)
        box.pack_start(row_db, False, False, 0)

        # ── Sélecteur Fichier Clé (.key) ──
        row_key = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        row_key.set_halign(Gtk.Align.CENTER)
        lbl_key_desc = Gtk.Label(label="clé :", xalign=0)
        lbl_key_desc.get_style_context().add_class("pk-muted")
        row_key.pack_start(lbl_key_desc, False, False, 0)

        self.lbl_key = Gtk.Label(label="", xalign=0)
        self.lbl_key.set_max_width_chars(32)
        self.lbl_key.set_ellipsize(Pango.EllipsizeMode.START)
        row_key.pack_start(self.lbl_key, False, False, 0)

        btn_choose_key = Gtk.Button(label="changer la clé")
        btn_choose_key.get_style_context().add_class("pk-tag")
        btn_choose_key.set_tooltip_text("Sélectionner un fichier clé d'authentification optionnel (.key)")
        btn_choose_key.connect("clicked", self._on_choose_key)
        row_key.pack_start(btn_choose_key, False, False, 0)

        self.btn_clear_key = Gtk.Button(label="retirer")
        self.btn_clear_key.get_style_context().add_class("pk-ghost")
        self.btn_clear_key.set_tooltip_text("Dissocier le fichier clé (mot de passe seul)")
        self.btn_clear_key.connect("clicked", self._on_clear_key)
        row_key.pack_start(self.btn_clear_key, False, False, 0)
        box.pack_start(row_key, False, False, 0)

        # ── Saisie Mot de passe maître (+ confirmation lors de la 1ère création .pkv) ──
        self.entry_master = Gtk.Entry()
        self.entry_master.set_visibility(False)
        self.entry_master.set_placeholder_text("mot de passe maître...")
        self.entry_master.set_width_chars(32)
        self.entry_master.get_style_context().add_class("pk-minimal-entry")
        self.entry_master.connect("activate", self._on_master_entry_activate)
        box.pack_start(self.entry_master, False, False, 4)

        self.entry_master_confirm = Gtk.Entry()
        self.entry_master_confirm.set_visibility(False)
        self.entry_master_confirm.set_placeholder_text("confirmer le mot de passe maître...")
        self.entry_master_confirm.set_width_chars(32)
        self.entry_master_confirm.get_style_context().add_class("pk-minimal-entry")
        self.entry_master_confirm.set_no_show_all(True)
        self.entry_master_confirm.connect("activate", self._on_unlock)
        box.pack_start(self.entry_master_confirm, False, False, 0)

        self.btn_unlock = Gtk.Button(label="déverrouiller")
        self.btn_unlock.get_style_context().add_class("pk-tag-active")
        self.btn_unlock.connect("clicked", lambda *_: self._on_unlock(self.entry_master))
        box.pack_start(self.btn_unlock, False, False, 0)

        self.lbl_lock_msg = Gtk.Label(label="")
        self.lbl_lock_msg.get_style_context().add_class("pk-muted")
        box.pack_start(self.lbl_lock_msg, False, False, 0)

        self.stack.add_named(box, "lock")
        self._update_lock_paths_display()

    def _is_pending_native_creation(self) -> bool:
        db = self.backend.db
        return bool(db and not db.exists() and self.backend.is_native_format())

    def _on_master_entry_activate(self, _entry: Gtk.Entry) -> None:
        if self._is_pending_native_creation() and self.entry_master_confirm.get_visible():
            if not self.entry_master_confirm.get_text():
                self.entry_master_confirm.grab_focus()
                return
        self._on_unlock(self.entry_master)

    def _update_lock_paths_display(self) -> None:
        db = self.backend.db
        pending_create = self._is_pending_native_creation()
        if db and db.exists():
            self.lbl_db.set_text(db.name)
            self.lbl_db.set_tooltip_text(str(db))
            self.lbl_db.get_style_context().remove_class("pk-tag-danger")
            self.lbl_db.get_style_context().add_class("pk-accent")
        elif pending_create and db:
            self.lbl_db.set_text(f"{db.name} (nouveau coffre)")
            self.lbl_db.set_tooltip_text(
                f"Nouveau coffre chiffré natif à créer : {db}\n"
                "Choisis un mot de passe maître ci-dessous pour le créer immédiatement (sans KeePass)."
            )
            self.lbl_db.get_style_context().remove_class("pk-tag-danger")
            self.lbl_db.get_style_context().add_class("pk-accent")
        elif db:
            self.lbl_db.set_text(f"{db.name} (introuvable)")
            self.lbl_db.set_tooltip_text(
                f"Chemin introuvable : {db}\n"
                "Clique sur 'changer la base' ou '+ nouveau coffre' pour créer un coffre autonome .pkv."
            )
            self.lbl_db.get_style_context().remove_class("pk-accent")
            self.lbl_db.get_style_context().add_class("pk-tag-danger")
        else:
            self.lbl_db.set_text("aucune base sélectionnée")
            self.lbl_db.set_tooltip_text(
                "Clique sur '+ nouveau coffre' pour créer un coffre autonome .pkv, ou 'changer la base'."
            )
            self.lbl_db.get_style_context().remove_class("pk-accent")
            self.lbl_db.get_style_context().add_class("pk-tag-danger")

        if db and self.backend.is_native_format():
            self.lbl_format_badge.set_text("mode autonome chiffré AES-256-GCM (.pkv) • sans KeePass")
        elif db:
            kp_state = "keepassxc-cli prêt" if self.backend.binary else "keepassxc-cli absent"
            self.lbl_format_badge.set_text(f"mode KeePass (.kdbx) • {kp_state}")
        else:
            self.lbl_format_badge.set_text("coffre autonome .pkv (sans KeePass) ou compatible .kdbx")

        if pending_create:
            self.entry_master_confirm.set_visible(True)
            self.btn_unlock.set_label("créer et ouvrir le coffre")
            self.entry_master.set_placeholder_text("choisir un mot de passe maître...")
        else:
            self.entry_master_confirm.set_visible(False)
            self.entry_master_confirm.set_text("")
            self.btn_unlock.set_label("déverrouiller")
            self.entry_master.set_placeholder_text("mot de passe maître...")

        key = self.backend.keyfile
        if key and key.exists():
            self.lbl_key.set_text(key.name)
            self.lbl_key.set_tooltip_text(str(key))
            self.lbl_key.get_style_context().remove_class("pk-tag-danger")
            self.lbl_key.get_style_context().add_class("pk-accent")
            self.btn_clear_key.set_visible(True)
        elif key:
            self.lbl_key.set_text(f"{key.name} (introuvable)")
            self.lbl_key.set_tooltip_text(f"Chemin clé introuvable : {key}")
            self.lbl_key.get_style_context().remove_class("pk-accent")
            self.lbl_key.get_style_context().add_class("pk-tag-danger")
            self.btn_clear_key.set_visible(True)
        else:
            self.lbl_key.set_text("aucune")
            self.lbl_key.set_tooltip_text("Aucun fichier clé associé.")
            self.lbl_key.get_style_context().remove_class("pk-tag-danger")
            self.lbl_key.get_style_context().add_class("pk-muted")
            self.btn_clear_key.set_visible(False)

    def _open_create_vault_dialog(self) -> None:
        """Crée un nouveau coffre autonome `.pkv` (AES-256-GCM, 0 dépendance KeePass) et le déverrouille."""
        dlg = Gtk.Dialog(title="Nouveau coffre autonome (.pkv)", transient_for=self, modal=True)
        dlg.set_decorated(False)
        dlg.set_default_size(500, 290)
        box = dlg.get_content_area()
        box.set_spacing(10)
        box.set_border_width(16)
        box.get_style_context().add_class("pk-overlay-dialog")

        lbl_head = Gtk.Label(label="créer un coffre autonome project_k (.pkv)", xalign=0)
        lbl_head.get_style_context().add_class("pk-accent")
        box.pack_start(lbl_head, False, False, 0)

        lbl_sub = Gtk.Label(
            label="Chiffrement local AES-256-GCM + PBKDF2-SHA256 (310k itérations). Aucun besoin de KeePass.",
            xalign=0,
        )
        lbl_sub.set_line_wrap(True)
        lbl_sub.get_style_context().add_class("pk-muted")
        box.pack_start(lbl_sub, False, False, 0)

        suggested = DEFAULT_VAULT_PATH
        idx = 2
        while suggested.exists():
            suggested = DEFAULT_VAULT_PATH.with_name(f"vault_{idx}.pkv")
            idx += 1

        grid = Gtk.Grid(column_spacing=8, row_spacing=8)
        lbl_p = Gtk.Label(label="fichier .pkv", xalign=0)
        lbl_p.get_style_context().add_class("pk-detail-label")
        grid.attach(lbl_p, 0, 0, 1, 1)

        entry_path = Gtk.Entry()
        entry_path.set_hexpand(True)
        entry_path.set_text(str(suggested))
        entry_path.get_style_context().add_class("pk-field-entry")
        grid.attach(entry_path, 1, 0, 1, 1)

        lbl_pw1 = Gtk.Label(label="mot de passe", xalign=0)
        lbl_pw1.get_style_context().add_class("pk-detail-label")
        grid.attach(lbl_pw1, 0, 1, 1, 1)

        entry_pw1 = Gtk.Entry()
        entry_pw1.set_visibility(False)
        entry_pw1.set_hexpand(True)
        entry_pw1.set_placeholder_text("mot de passe maître...")
        entry_pw1.get_style_context().add_class("pk-field-entry")
        grid.attach(entry_pw1, 1, 1, 1, 1)

        lbl_pw2 = Gtk.Label(label="confirmation", xalign=0)
        lbl_pw2.get_style_context().add_class("pk-detail-label")
        grid.attach(lbl_pw2, 0, 2, 1, 1)

        entry_pw2 = Gtk.Entry()
        entry_pw2.set_visibility(False)
        entry_pw2.set_hexpand(True)
        entry_pw2.set_placeholder_text("répéter le mot de passe...")
        entry_pw2.get_style_context().add_class("pk-field-entry")
        grid.attach(entry_pw2, 1, 2, 1, 1)
        box.pack_start(grid, False, False, 4)

        chk_gen_keyfile = Gtk.CheckButton(label="Générer aussi un fichier clé aléatoire (.key, 256 bits)")
        chk_gen_keyfile.set_active(False)
        box.pack_start(chk_gen_keyfile, False, False, 0)

        lbl_err = Gtk.Label(label="", xalign=0)
        lbl_err.get_style_context().add_class("pk-muted")
        box.pack_start(lbl_err, False, False, 0)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        actions.set_halign(Gtk.Align.END)

        btn_cancel = Gtk.Button(label="Annuler")
        btn_cancel.get_style_context().add_class("pk-ghost")
        btn_cancel.connect("clicked", lambda *_: dlg.response(Gtk.ResponseType.CANCEL))
        actions.pack_start(btn_cancel, False, False, 0)

        btn_create = Gtk.Button(label="Créer et ouvrir")
        btn_create.get_style_context().add_class("pk-tag-active")

        created_info: Dict[str, Any] = {}

        def _do_create(*_: Any) -> None:
            raw_path = entry_path.get_text().strip()
            pw1 = entry_pw1.get_text()
            pw2 = entry_pw2.get_text()
            if not raw_path:
                lbl_err.set_text("chemin du fichier .pkv requis")
                return
            dest = Path(os.path.expanduser(raw_path))
            if dest.suffix.lower() != ".pkv":
                dest = dest.with_suffix(".pkv")
            if dest.exists():
                lbl_err.set_text(f"le fichier existe déjà : {dest.name}")
                return
            if not pw1:
                lbl_err.set_text("choisis un mot de passe maître")
                entry_pw1.grab_focus()
                return
            if pw1 != pw2:
                lbl_err.set_text("les mots de passe ne correspondent pas")
                entry_pw2.grab_focus()
                return
            new_keyfile: Optional[Path] = None
            try:
                if chk_gen_keyfile.get_active():
                    new_keyfile = dest.with_suffix(".key")
                    if new_keyfile.exists():
                        lbl_err.set_text(f"le fichier clé existe déjà : {new_keyfile.name}")
                        return
                    new_keyfile.parent.mkdir(parents=True, exist_ok=True)
                    new_keyfile.write_bytes(secrets.token_bytes(32))
                    try:
                        new_keyfile.chmod(0o600)
                    except OSError:
                        pass
                new_backend = KeePassBackend(dest, new_keyfile)
                new_backend.create_vault(pw1)
                entries, groups = new_backend.load_all(pw1)
                created_info["db"] = dest
                created_info["keyfile"] = new_keyfile
                created_info["pw"] = pw1
                created_info["entries"] = entries
                created_info["groups"] = groups
                dlg.response(Gtk.ResponseType.OK)
            except Exception as exc:
                if new_keyfile and new_keyfile.exists():
                    try:
                        new_keyfile.unlink()
                    except OSError:
                        pass
                lbl_err.set_text(f"erreur : {exc}")

        btn_create.connect("clicked", _do_create)
        entry_pw2.connect("activate", _do_create)
        actions.pack_start(btn_create, False, False, 0)
        box.pack_end(actions, False, False, 0)

        dlg.show_all()
        entry_pw1.grab_focus()
        resp = dlg.run()
        dlg.destroy()

        if resp == Gtk.ResponseType.OK and "db" in created_info:
            new_db: Path = created_info["db"]
            new_kf: Optional[Path] = created_info.get("keyfile")
            self.backend.db = new_db
            self.backend.keyfile = new_kf
            self.file_path = new_db
            self.lbl_title.set_text(f"Coffre · {new_db.name}")
            self.set_title(f"Coffre · {new_db.name}")
            save_paths(new_db, new_kf)
            self._update_lock_paths_display()
            self._unlock_ok(created_info["pw"], created_info["entries"], created_info["groups"])
            kf_txt = f" + clé {new_kf.name}" if new_kf else ""
            self.lbl_notice.set_text(f"coffre autonome créé : {new_db.name}{kf_txt}")

    def _on_choose_db(self, *_args: Any) -> None:
        start_dir = (
            self.backend.db.parent
            if self.backend.db and self.backend.db.parent.exists()
            else Path.home()
        )
        dlg = ProjectKFilePickerDialog(
            parent_window=self,
            title="project_k // sélection de la base",
            start_dir=start_dir,
            file_patterns=[".pkv", ".kdbx", ".kdb"],
            filter_label="coffres vault (*.pkv, *.kdbx, *.kdb)",
        )
        dlg.show_all()
        resp = dlg.run()
        if resp == Gtk.ResponseType.ACCEPT and dlg.selected_path:
            new_db = dlg.selected_path
            self.backend.db = new_db
            self.file_path = new_db
            self.lbl_title.set_text(f"Coffre · {new_db.name}")
            self.set_title(f"Coffre · {new_db.name}")
            save_paths(self.backend.db, self.backend.keyfile)
            self._update_lock_paths_display()
            self.lbl_lock_msg.set_text(f"base définie : {new_db.name}")
        dlg.destroy()

    def _on_choose_key(self, *_args: Any) -> None:
        start_dir = (
            self.backend.keyfile.parent
            if self.backend.keyfile and self.backend.keyfile.parent.exists()
            else (self.backend.db.parent if self.backend.db and self.backend.db.parent.exists() else Path.home())
        )
        dlg = ProjectKFilePickerDialog(
            parent_window=self,
            title="project_k // sélection du fichier clé",
            start_dir=start_dir,
            file_patterns=[".key", ".keyx"],
            filter_label="fichiers clés (*.key, *.keyx)",
        )
        dlg.show_all()
        resp = dlg.run()
        if resp == Gtk.ResponseType.ACCEPT and dlg.selected_path:
            new_key = dlg.selected_path
            self.backend.keyfile = new_key
            save_paths(self.backend.db, self.backend.keyfile)
            self._update_lock_paths_display()
            self.lbl_lock_msg.set_text(f"clé définie : {new_key.name}")
        dlg.destroy()

    def _on_clear_key(self, *_args: Any) -> None:
        self.backend.keyfile = None
        save_paths(self.backend.db, None)
        self._update_lock_paths_display()
        self.lbl_lock_msg.set_text("clé retirée (mot de passe seul)")

    def _open_vault_settings_dialog(self) -> None:
        dlg = Gtk.Dialog(title="Configuration Base & Clé", transient_for=self, modal=True)
        dlg.set_decorated(False)
        dlg.set_default_size(520, 230)
        box = dlg.get_content_area()
        box.set_spacing(10)
        box.set_border_width(16)
        box.get_style_context().add_class("pk-overlay-dialog")

        lbl_head = Gtk.Label(label="configuration base de données & clé", xalign=0)
        lbl_head.get_style_context().add_class("pk-accent")
        box.pack_start(lbl_head, False, False, 0)

        fmt_txt = "Natif autonome .pkv (AES-256-GCM, sans KeePass)" if self.backend.is_native_format() else "KeePass .kdbx"
        lbl_db_info = Gtk.Label(label=f"Base active : {self.backend.db}\nFormat : {fmt_txt}", xalign=0)
        lbl_db_info.set_line_wrap(True)
        lbl_db_info.get_style_context().add_class("pk-muted")
        box.pack_start(lbl_db_info, False, False, 2)

        lbl_key_info = Gtk.Label(
            label=f"Fichier clé : {self.backend.keyfile if self.backend.keyfile else 'aucun'}",
            xalign=0,
        )
        lbl_key_info.set_line_wrap(True)
        lbl_key_info.get_style_context().add_class("pk-muted")
        box.pack_start(lbl_key_info, False, False, 2)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        actions.set_halign(Gtk.Align.END)

        if self._can_migrate_open_kdbx():
            btn_mig = Gtk.Button(label="Migrer .kdbx → .pkv")
            btn_mig.get_style_context().add_class("pk-tag-active")

            def on_mig(*_: Any) -> None:
                dlg.response(Gtk.ResponseType.OK)
                GLib.idle_add(self._open_migrate_to_pkv_dialog)

            btn_mig.connect("clicked", on_mig)
            actions.pack_start(btn_mig, False, False, 0)

        btn_new_pkv = Gtk.Button(label="+ Nouveau coffre (.pkv)")
        btn_new_pkv.get_style_context().add_class("pk-tag")

        def on_new_pkv(*_: Any) -> None:
            dlg.response(Gtk.ResponseType.OK)
            GLib.idle_add(self._open_create_vault_dialog)

        btn_new_pkv.connect("clicked", on_new_pkv)
        actions.pack_start(btn_new_pkv, False, False, 0)

        btn_ch_db = Gtk.Button(label="Changer de base")
        btn_ch_db.get_style_context().add_class("pk-tag")

        def on_change_db(*_: Any) -> None:
            dlg.response(Gtk.ResponseType.OK)
            GLib.idle_add(lambda: (self.lock(), self._on_choose_db()))

        btn_ch_db.connect("clicked", on_change_db)
        actions.pack_start(btn_ch_db, False, False, 0)

        btn_ch_key = Gtk.Button(label="Changer de clé")
        btn_ch_key.get_style_context().add_class("pk-tag")

        def on_change_key(*_: Any) -> None:
            dlg.response(Gtk.ResponseType.OK)
            GLib.idle_add(self._on_choose_key)

        btn_ch_key.connect("clicked", on_change_key)
        actions.pack_start(btn_ch_key, False, False, 0)

        btn_close = Gtk.Button(label="Fermer")
        btn_close.get_style_context().add_class("pk-ghost")
        btn_close.connect("clicked", lambda *_: dlg.response(Gtk.ResponseType.CLOSE))
        actions.pack_start(btn_close, False, False, 0)

        box.pack_start(actions, False, False, 4)
        dlg.show_all()
        dlg.run()
        dlg.destroy()

    def _can_migrate_open_kdbx(self) -> bool:
        """Retourne True UNIQUEMENT lorsqu'une base KeePass (.kdbx) est ouverte et déverrouillée."""
        return bool(
            self.master is not None
            and self.backend.db is not None
            and not self.backend.is_native_format()
        )

    def _update_migrate_button_visibility(self) -> None:
        if hasattr(self, "btn_migrate_pkv"):
            self.btn_migrate_pkv.set_visible(self._can_migrate_open_kdbx())

    def _open_migrate_to_pkv_dialog(self) -> None:
        """Assistant de migration d'une base .kdbx ouverte vers un coffre autonome .pkv."""
        if not self._can_migrate_open_kdbx():
            return
        assert self.backend.db is not None
        assert self.master is not None

        dlg = Gtk.Dialog(title="Migrer .kdbx → .pkv", transient_for=self, modal=True)
        dlg.set_decorated(False)
        dlg.set_default_size(530, 340)
        box = dlg.get_content_area()
        box.set_spacing(10)
        box.set_border_width(16)
        box.get_style_context().add_class("pk-overlay-dialog")

        lbl_head = Gtk.Label(label="migrer la base keepass (.kdbx) vers .pkv", xalign=0)
        lbl_head.get_style_context().add_class("pk-accent")
        box.pack_start(lbl_head, False, False, 0)

        lbl_sub = Gtk.Label(
            label=(
                f"Source : {self.backend.db.name} ({len(self.entries)} entrées, {len(self.groups)} dossiers)\n"
                "L'ancienne base .kdbx n'est pas supprimée. Le nouveau coffre .pkv fonctionne sans KeePass."
            ),
            xalign=0,
        )
        lbl_sub.set_line_wrap(True)
        lbl_sub.get_style_context().add_class("pk-muted")
        box.pack_start(lbl_sub, False, False, 0)

        suggested = self.backend.db.with_suffix(".pkv")
        if suggested.exists():
            suggested = DEFAULT_VAULT_PATH
            idx = 2
            while suggested.exists():
                suggested = DEFAULT_VAULT_PATH.with_name(f"vault_{idx}.pkv")
                idx += 1

        grid = Gtk.Grid(column_spacing=8, row_spacing=8)
        lbl_dest = Gtk.Label(label="coffre .pkv", xalign=0)
        lbl_dest.get_style_context().add_class("pk-detail-label")
        grid.attach(lbl_dest, 0, 0, 1, 1)

        entry_dest = Gtk.Entry()
        entry_dest.set_hexpand(True)
        entry_dest.set_text(str(suggested))
        entry_dest.get_style_context().add_class("pk-field-entry")
        grid.attach(entry_dest, 1, 0, 1, 1)
        box.pack_start(grid, False, False, 2)

        chk_same_pw = Gtk.CheckButton(label="Conserver le même mot de passe maître")
        chk_same_pw.set_active(True)
        box.pack_start(chk_same_pw, False, False, 0)

        pw_grid = Gtk.Grid(column_spacing=8, row_spacing=6)
        lbl_p1 = Gtk.Label(label="nouveau mdp", xalign=0)
        lbl_p1.get_style_context().add_class("pk-detail-label")
        pw_grid.attach(lbl_p1, 0, 0, 1, 1)
        entry_p1 = Gtk.Entry()
        entry_p1.set_visibility(False)
        entry_p1.set_hexpand(True)
        entry_p1.get_style_context().add_class("pk-field-entry")
        pw_grid.attach(entry_p1, 1, 0, 1, 1)

        lbl_p2 = Gtk.Label(label="confirmation", xalign=0)
        lbl_p2.get_style_context().add_class("pk-detail-label")
        pw_grid.attach(lbl_p2, 0, 1, 1, 1)
        entry_p2 = Gtk.Entry()
        entry_p2.set_visibility(False)
        entry_p2.set_hexpand(True)
        entry_p2.get_style_context().add_class("pk-field-entry")
        pw_grid.attach(entry_p2, 1, 1, 1, 1)
        pw_grid.set_no_show_all(True)
        pw_grid.set_visible(False)
        box.pack_start(pw_grid, False, False, 0)

        def _toggle_pw_fields(*_: Any) -> None:
            custom = not chk_same_pw.get_active()
            pw_grid.set_visible(custom)
            if custom:
                pw_grid.show_all()

        chk_same_pw.connect("toggled", _toggle_pw_fields)

        current_kf = self.backend.keyfile if (self.backend.keyfile and self.backend.keyfile.exists()) else None
        chk_keep_keyfile: Optional[Gtk.CheckButton] = None
        if current_kf is not None:
            chk_keep_keyfile = Gtk.CheckButton(
                label=f"Conserver le même fichier clé ({current_kf.name})"
            )
            chk_keep_keyfile.set_active(True)
            box.pack_start(chk_keep_keyfile, False, False, 0)

        chk_attachments = Gtk.CheckButton(label="Inclure les pièces jointes (recommandé)")
        chk_attachments.set_active(True)
        box.pack_start(chk_attachments, False, False, 0)

        chk_switch = Gtk.CheckButton(label="Basculer immédiatement sur le nouveau coffre .pkv")
        chk_switch.set_active(True)
        box.pack_start(chk_switch, False, False, 0)

        lbl_status = Gtk.Label(label="", xalign=0)
        lbl_status.set_line_wrap(True)
        lbl_status.get_style_context().add_class("pk-muted")
        box.pack_start(lbl_status, False, False, 0)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        actions.set_halign(Gtk.Align.END)

        btn_cancel = Gtk.Button(label="Annuler")
        btn_cancel.get_style_context().add_class("pk-ghost")
        btn_cancel.connect("clicked", lambda *_: dlg.response(Gtk.ResponseType.CANCEL))
        actions.pack_start(btn_cancel, False, False, 0)

        btn_go = Gtk.Button(label="Migrer vers .pkv")
        btn_go.get_style_context().add_class("pk-tag-active")
        actions.pack_start(btn_go, False, False, 0)
        box.pack_end(actions, False, False, 0)

        result_holder: Dict[str, Any] = {}

        def _start_migration(*_: Any) -> None:
            raw_dest = entry_dest.get_text().strip()
            if not raw_dest:
                lbl_status.set_text("chemin du fichier .pkv requis")
                return
            dest = Path(os.path.expanduser(raw_dest))
            if dest.suffix.lower() != ".pkv":
                dest = dest.with_suffix(".pkv")
            if dest.exists():
                lbl_status.set_text(f"le fichier existe déjà : {dest.name}")
                return
            if chk_same_pw.get_active():
                dest_pw = self.master or ""
            else:
                p1 = entry_p1.get_text()
                p2 = entry_p2.get_text()
                if not p1:
                    lbl_status.set_text("saisis un mot de passe maître")
                    entry_p1.grab_focus()
                    return
                if p1 != p2:
                    lbl_status.set_text("les mots de passe ne correspondent pas")
                    entry_p2.grab_focus()
                    return
                dest_pw = p1

            dest_kf = current_kf if (chk_keep_keyfile is not None and chk_keep_keyfile.get_active()) else None
            btn_go.set_sensitive(False)
            btn_cancel.set_sensitive(False)
            lbl_status.set_text("migration en cours...")
            src_pw = self.master or ""
            inc_att = chk_attachments.get_active()
            snap_entries = [dict(e) for e in self.entries]
            snap_groups = list(self.groups)

            def worker() -> None:
                try:
                    n_e, n_g, n_a = self.backend.migrate_kdbx_to_pkv(
                        src_password=src_pw,
                        dest_pkv=dest,
                        dest_password=dest_pw,
                        dest_keyfile=dest_kf,
                        include_attachments=inc_att,
                        cached_entries=snap_entries,
                        cached_groups=snap_groups,
                    )
                    new_backend = KeePassBackend(dest, dest_kf)
                    new_entries, new_groups = new_backend.load_all(dest_pw)
                    result_holder.update(
                        {
                            "dest": dest,
                            "dest_pw": dest_pw,
                            "dest_kf": dest_kf,
                            "entries": new_entries,
                            "groups": new_groups,
                            "counts": (n_e, n_g, n_a),
                            "switch": chk_switch.get_active(),
                        }
                    )
                    GLib.idle_add(lambda: dlg.response(Gtk.ResponseType.OK) or False)
                except Exception as exc:
                    err = str(exc)

                    def _fail() -> bool:
                        btn_go.set_sensitive(True)
                        btn_cancel.set_sensitive(True)
                        lbl_status.set_text(f"erreur migration : {err}")
                        return False

                    GLib.idle_add(_fail)

            import threading
            threading.Thread(target=worker, daemon=True).start()

        btn_go.connect("clicked", _start_migration)

        dlg.show_all()
        resp = dlg.run()
        dlg.destroy()

        if resp == Gtk.ResponseType.OK and "dest" in result_holder:
            dest: Path = result_holder["dest"]
            dest_kf: Optional[Path] = result_holder.get("dest_kf")
            n_e, n_g, n_a = result_holder["counts"]
            if result_holder["switch"]:
                self.backend.db = dest
                self.backend.keyfile = dest_kf
                self.file_path = dest
                self.lbl_title.set_text(f"Coffre · {dest.name}")
                self.set_title(f"Coffre · {dest.name}")
                save_paths(dest, dest_kf)
                self._unlock_ok(result_holder["dest_pw"], result_holder["entries"], result_holder["groups"])
            self.lbl_notice.set_text(
                f"migration réussie vers {dest.name} ({n_e} entrées, {n_g} dossiers, {n_a} pièces jointes)"
            )

    def _show_lock(self) -> None:
        self.stack.set_visible_child_name("lock")
        self.lbl_status.set_text("verrouillé")
        self.entry_master.set_text("")
        self.entry_master_confirm.set_text("")
        self._update_lock_paths_display()
        self._update_migrate_button_visibility()
        self.entry_master.grab_focus()

    def lock(self) -> None:
        self.master = None
        self.entries = []
        self.groups = []
        self.current = None
        self.group_store.clear()
        self.entry_store.clear()
        self._show_lock()
        self._cancel_timers()

    def _cancel_timers(self) -> None:
        if self._lock_timer:
            GLib.source_remove(self._lock_timer)
            self._lock_timer = 0

    def _on_activity(self, *_args: Any) -> bool:
        if self.master is not None:
            self._cancel_timers()
            self._lock_timer = GLib.timeout_add_seconds(AUTOLOCK_SECONDS, self._autolock)
        return False

    def _autolock(self) -> bool:
        self._lock_timer = 0
        self.lock()
        self.lbl_lock_msg.set_text("verrouillage automatique (inactivité)")
        return False

    def _on_unlock(self, _entry: Gtk.Entry) -> None:
        pw = self.entry_master.get_text()
        if not pw:
            self.lbl_lock_msg.set_text("saisis ton mot de passe maître")
            return

        if self._is_pending_native_creation():
            confirm = self.entry_master_confirm.get_text()
            if pw != confirm:
                self.lbl_lock_msg.set_text("les deux mots de passe ne correspondent pas")
                self.entry_master_confirm.grab_focus()
                return
            self.lbl_lock_msg.set_text("création du coffre chiffré .pkv...")
            self.entry_master.set_sensitive(False)
            self.entry_master_confirm.set_sensitive(False)

            def create_worker() -> None:
                try:
                    self.backend.create_vault(pw)
                    save_paths(self.backend.db, self.backend.keyfile)
                    entries, groups = self.backend.load_all(pw)
                    GLib.idle_add(self._unlock_ok, pw, entries, groups)
                except Exception as exc:
                    GLib.idle_add(self._unlock_fail, str(exc))

            import threading
            threading.Thread(target=create_worker, daemon=True).start()
            return

        if not self.backend.db or not self.backend.db.exists():
            self.lbl_lock_msg.set_text("base introuvable : clique sur '+ nouveau coffre' ou 'changer la base'")
            return
        self.lbl_lock_msg.set_text("déverrouillage en cours...")
        self.entry_master.set_sensitive(False)

        def worker() -> None:
            try:
                entries, groups = self.backend.load_all(pw)
                GLib.idle_add(self._unlock_ok, pw, entries, groups)
            except Exception as exc:
                GLib.idle_add(self._unlock_fail, str(exc))

        import threading
        threading.Thread(target=worker, daemon=True).start()

    def _unlock_ok(self, pw: str, entries: List[Dict[str, str]], groups: List[str]) -> bool:
        self.master = pw
        self.entries = entries
        self.groups = groups
        self.sel_group = None
        self.entry_master.set_sensitive(True)
        self.entry_master_confirm.set_sensitive(True)
        self.entry_master.set_text("")
        self.entry_master_confirm.set_text("")
        self.lbl_lock_msg.set_text("")
        self._update_lock_paths_display()
        self._update_migrate_button_visibility()
        self.lbl_status.set_text(f"{len(entries)} entrées")
        self.stack.set_visible_child_name("main")
        self._rebuild_groups_tree()
        self._refresh_entries_view()
        self.search.grab_focus()
        self._on_activity()
        return False

    def _unlock_fail(self, msg: str) -> bool:
        self.entry_master.set_sensitive(True)
        self.entry_master_confirm.set_sensitive(True)
        self.entry_master.grab_focus()
        self.lbl_lock_msg.set_text(f"erreur : {msg}")
        return False

    # ── Page Principale (Volet Dossiers Rétractable + Tableau Pleine Largeur) ───
    def _build_main_page(self) -> None:
        self.main_paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        self.main_paned.set_wide_handle(False)

        # ── Colonne 1 : Volet Dossiers (Rétractable) ──
        self.col_groups = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.col_groups.set_size_request(200, -1)

        hdr_groups = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        lbl_g = Gtk.Label(label="dossiers", xalign=0)
        lbl_g.get_style_context().add_class("pk-sidebar-header")
        lbl_g.get_style_context().add_class("pk-muted")
        hdr_groups.pack_start(lbl_g, True, True, 4)

        btn_new_group = Gtk.Button(label="+")
        btn_new_group.get_style_context().add_class("pk-ghost")
        btn_new_group.set_can_focus(False)
        btn_new_group.set_tooltip_text("Créer un dossier")
        btn_new_group.connect("clicked", lambda *_: self._prompt_new_group())
        hdr_groups.pack_start(btn_new_group, False, False, 0)

        btn_del_group = Gtk.Button(label="−")
        btn_del_group.get_style_context().add_class("pk-ghost")
        btn_del_group.set_can_focus(False)
        btn_del_group.set_tooltip_text("Supprimer le dossier sélectionné")
        btn_del_group.connect("clicked", lambda *_: self._delete_selected_group())
        hdr_groups.pack_start(btn_del_group, False, False, 0)
        self.col_groups.pack_start(hdr_groups, False, False, 2)

        self.group_store = Gtk.TreeStore(str, str, bool)  # Label, Path, IsAll
        self.group_view = Gtk.TreeView(model=self.group_store)
        self.group_view.get_style_context().add_class("pk-vault-tree")
        self.group_view.set_headers_visible(False)
        self.group_view.set_show_expanders(True)
        self.group_view.set_level_indentation(16)
        rend = Gtk.CellRendererText()
        col = Gtk.TreeViewColumn("Group", rend, text=0)
        self.group_view.append_column(col)
        self.group_view.get_selection().connect("changed", self._on_group_selection_changed)
        self.group_view.connect("button-press-event", self._on_group_tree_button_press)

        # Drag and Drop : déplacer les dossiers ou glisser des entrées dans les dossiers
        target_group = Gtk.TargetEntry.new("application/x-pk-vault-group", Gtk.TargetFlags.SAME_APP, 100)
        target_entry = Gtk.TargetEntry.new("application/x-pk-vault-entry", Gtk.TargetFlags.SAME_APP, 101)
        self.group_view.enable_model_drag_source(Gdk.ModifierType.BUTTON1_MASK, [target_group], Gdk.DragAction.MOVE)
        self.group_view.enable_model_drag_dest([target_group, target_entry], Gdk.DragAction.MOVE)
        self.group_view.connect("drag-begin", self._on_group_drag_begin)
        self.group_view.connect("drag-data-get", self._on_group_drag_data_get)
        self.group_view.connect("drag-motion", self._on_group_drag_motion)
        self.group_view.connect("drag-drop", self._on_group_drag_drop)
        self.group_view.connect("drag-data-received", self._on_group_drag_data_received)
        self.group_view.connect("drag-end", self._on_group_drag_end)

        sw_g = Gtk.ScrolledWindow()
        sw_g.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sw_g.add(self.group_view)
        self.col_groups.pack_start(sw_g, True, True, 0)
        self.main_paned.pack1(self.col_groups, False, False)

        # ── Colonne 2 : Tableau Pleine Largeur des Entrées ──
        col_entries = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)

        search_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        search_bar.set_border_width(4)
        self.search = Gtk.SearchEntry()
        self.search.set_placeholder_text("rechercher une entrée… (Ctrl+F)")
        self.search.get_style_context().add_class("pk-minimal-entry")
        self.search.connect("search-changed", lambda *_: self._refresh_entries_view())
        search_bar.pack_start(self.search, True, True, 2)

        btn_add_entry = Gtk.Button(label="+ nouvelle entrée")
        btn_add_entry.get_style_context().add_class("pk-tag-active")
        btn_add_entry.set_tooltip_text("Créer une nouvelle entrée (Ctrl+N)")
        btn_add_entry.connect("clicked", lambda *_: self.open_entry_dialog(is_new=True))
        search_bar.pack_start(btn_add_entry, False, False, 2)
        col_entries.pack_start(search_bar, False, False, 2)

        # Vue tabulaire (Titre, Utilisateur, URL, Dossier)
        # Store: 0: Titre, 1: Username, 2: URL, 3: Groupe, 4: Index dans self.entries
        self.entry_store = Gtk.ListStore(str, str, str, str, int)
        self.entry_view = Gtk.TreeView(model=self.entry_store)
        self.entry_view.get_style_context().add_class("pk-vault-tree")
        self.entry_view.set_headers_visible(True)

        cols_def = [
            ("Titre", 220, True),
            ("Identifiant / Utilisateur", 180, False),
            ("URL / Site Web", 240, True),
            ("Dossier", 140, False),
        ]
        for idx, (title, width, expand) in enumerate(cols_def):
            renderer = Gtk.CellRendererText()
            column = Gtk.TreeViewColumn(title, renderer, text=idx)
            column.set_resizable(True)
            column.set_min_width(80)
            column.set_fixed_width(width)
            if expand:
                column.set_expand(True)
            self.entry_view.append_column(column)

        self.entry_view.get_selection().connect("changed", self._on_entry_selected)
        self.entry_view.connect("row-activated", self._on_entry_row_activated)
        self.entry_view.connect("button-press-event", self._on_entry_tree_button_press)

        # Drag source sur le tableau des entrées pour les déplacer vers un dossier
        self.entry_view.enable_model_drag_source(Gdk.ModifierType.BUTTON1_MASK, [target_entry], Gdk.DragAction.MOVE)
        self.entry_view.connect("drag-begin", self._on_entry_drag_begin)
        self.entry_view.connect("drag-data-get", self._on_entry_drag_data_get)
        self.entry_view.connect("drag-end", self._on_entry_drag_end)

        sw_e = Gtk.ScrolledWindow()
        sw_e.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sw_e.add(self.entry_view)
        col_entries.pack_start(sw_e, True, True, 0)

        # Barre de notification discrète en bas
        self.lbl_notice = Gtk.Label(label="", xalign=0)
        self.lbl_notice.get_style_context().add_class("pk-muted")
        col_entries.pack_end(self.lbl_notice, False, False, 4)

        self.main_paned.pack2(col_entries, True, False)
        self.main_paned.set_position(200)
        self.stack.add_named(self.main_paned, "main")

    def toggle_folders_panel(self) -> None:
        """Affiche ou masque le volet des dossiers de gauche."""
        vis = not self.col_groups.get_visible()
        self.col_groups.set_visible(vis)
        self.btn_toggle_folders.set_label("dossiers")

    # ── Dialogue Pop-up : Fiche Entrée Dédiée (Consultation & Édition) ──
    def open_entry_dialog(self, entry: Optional[Dict[str, str]] = None, is_new: bool = False) -> None:
        if is_new or entry is None:
            current_data = {
                "title": "",
                "username": "",
                "password": "",
                "url": "",
                "group": self.sel_group or "",
                "notes": "",
            }
            target_entry = None
        else:
            current_data = dict(entry)
            target_entry = entry

        dlg = Gtk.Dialog(title="Fiche identifiant", transient_for=self, modal=True)
        dlg.set_decorated(False)
        dlg.set_default_size(540, 580)
        dlg.set_resizable(True)
        box = dlg.get_content_area()
        box.set_spacing(10)
        box.set_border_width(16)
        box.get_style_context().add_class("pk-overlay-dialog")

        # Barre d'en-tête de la pop-up
        top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        lbl_head = Gtk.Label(
            label="nouvelle entrée" if is_new else f"identifiant // {current_data.get('title', '')}",
            xalign=0,
        )
        lbl_head.get_style_context().add_class("pk-accent")
        top_row.pack_start(lbl_head, True, True, 0)

        btn_close = Gtk.Button(label="×")
        btn_close.get_style_context().add_class("pk-ghost")
        btn_close.set_can_focus(False)
        btn_close.connect("clicked", lambda *_: dlg.response(Gtk.ResponseType.CLOSE))
        top_row.pack_start(btn_close, False, False, 0)
        box.pack_start(top_row, False, False, 2)

        # Formulaire
        grid = Gtk.Grid(column_spacing=10, row_spacing=8)
        grid.set_hexpand(True)

        # 1. Dossier
        lbl_g = Gtk.Label(label="dossier", xalign=0)
        lbl_g.get_style_context().add_class("pk-muted")
        lbl_g.get_style_context().add_class("pk-detail-label")
        grid.attach(lbl_g, 0, 0, 1, 1)

        combo_group = Gtk.ComboBoxText()
        combo_group.set_hexpand(True)
        combo_group.append("", "(racine)")
        for g in self.groups:
            combo_group.append(g, g)
        cur_g = current_data.get("group", "")
        combo_group.set_active_id(cur_g if cur_g in self.groups else "")
        grid.attach(combo_group, 1, 0, 1, 1)

        # 2. Titre
        lbl_t = Gtk.Label(label="titre", xalign=0)
        lbl_t.get_style_context().add_class("pk-muted")
        lbl_t.get_style_context().add_class("pk-detail-label")
        grid.attach(lbl_t, 0, 1, 1, 1)

        entry_title = Gtk.Entry()
        entry_title.set_hexpand(True)
        entry_title.set_text(current_data.get("title", ""))
        entry_title.get_style_context().add_class("pk-field-entry")
        grid.attach(entry_title, 1, 1, 1, 1)

        # 3. Utilisateur
        lbl_u = Gtk.Label(label="identifiant", xalign=0)
        lbl_u.get_style_context().add_class("pk-muted")
        lbl_u.get_style_context().add_class("pk-detail-label")
        grid.attach(lbl_u, 0, 2, 1, 1)

        row_user = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        row_user.set_hexpand(True)
        entry_user = Gtk.Entry()
        entry_user.set_text(current_data.get("username", ""))
        entry_user.get_style_context().add_class("pk-field-entry")
        row_user.pack_start(entry_user, True, True, 0)

        btn_cp_user = Gtk.Button(label="copier")
        btn_cp_user.get_style_context().add_class("pk-tag")
        btn_cp_user.connect("clicked", lambda *_: self._copy_text(entry_user.get_text(), "identifiant"))
        row_user.pack_start(btn_cp_user, False, False, 0)
        grid.attach(row_user, 1, 2, 1, 1)

        # 4. Mot de passe
        lbl_p = Gtk.Label(label="mot de passe", xalign=0)
        lbl_p.get_style_context().add_class("pk-muted")
        lbl_p.get_style_context().add_class("pk-detail-label")
        grid.attach(lbl_p, 0, 3, 1, 1)

        row_pw = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        row_pw.set_hexpand(True)
        entry_password = Gtk.Entry()
        entry_password.set_text(current_data.get("password", ""))
        entry_password.set_visibility(False)
        entry_password.get_style_context().add_class("pk-field-entry")
        row_pw.pack_start(entry_password, True, True, 0)

        btn_reveal_pw = Gtk.Button(label="voir")
        btn_reveal_pw.set_can_focus(False)
        btn_reveal_pw.set_tooltip_text("Afficher/Masquer le mot de passe")
        btn_reveal_pw.get_style_context().add_class("pk-tag")

        def toggle_reveal(*_: Any) -> None:
            vis = not entry_password.get_visibility()
            entry_password.set_visibility(vis)
            btn_reveal_pw.set_label("masquer" if vis else "voir")

        btn_reveal_pw.connect("clicked", toggle_reveal)
        row_pw.pack_start(btn_reveal_pw, False, False, 0)

        btn_gen = Gtk.Button(label="générer")
        btn_gen.set_can_focus(False)
        btn_gen.set_tooltip_text("Générateur de mot de passe paramétrable")

        def update_btn_gen_style(*_: Any) -> None:
            has_pw = bool(entry_password.get_text().strip())
            ctx = btn_gen.get_style_context()
            if has_pw:
                ctx.remove_class("pk-tag")
                ctx.add_class("pk-tag-danger")
                btn_gen.set_tooltip_text("Remplacer le mot de passe existant (attention : écrasement)")
            else:
                ctx.remove_class("pk-tag-danger")
                ctx.add_class("pk-tag")
                btn_gen.set_tooltip_text("Générateur de mot de passe paramétrable")

        entry_password.connect("changed", update_btn_gen_style)
        update_btn_gen_style()

        def on_click_gen(*_: Any) -> None:
            if entry_password.get_text().strip():
                if not self._confirm_password_overwrite(dlg):
                    return
            self.open_password_generator_dialog(target_entry=entry_password, parent_win=dlg)

        btn_gen.connect("clicked", on_click_gen)
        row_pw.pack_start(btn_gen, False, False, 0)

        btn_cp_pw = Gtk.Button(label="copier")
        btn_cp_pw.get_style_context().add_class("pk-tag")
        btn_cp_pw.connect("clicked", lambda *_: self._copy_text(entry_password.get_text(), "mot de passe"))
        row_pw.pack_start(btn_cp_pw, False, False, 0)
        grid.attach(row_pw, 1, 3, 1, 1)

        # 5. URL
        lbl_url = Gtk.Label(label="url", xalign=0)
        lbl_url.get_style_context().add_class("pk-muted")
        lbl_url.get_style_context().add_class("pk-detail-label")
        grid.attach(lbl_url, 0, 4, 1, 1)

        row_url = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        row_url.set_hexpand(True)
        entry_url = Gtk.Entry()
        entry_url.set_text(current_data.get("url", ""))
        entry_url.get_style_context().add_class("pk-field-entry")
        entry_url.connect("button-press-event", self._on_url_entry_button_press)
        row_url.pack_start(entry_url, True, True, 0)

        btn_open_url = Gtk.Button(label="ouvrir ↗")
        btn_open_url.get_style_context().add_class("pk-tag")
        btn_open_url.set_tooltip_text("Ouvrir l'adresse dans le navigateur (ou double-clic)")
        btn_open_url.connect("clicked", lambda *_: self._open_url(entry_url.get_text()))
        row_url.pack_start(btn_open_url, False, False, 0)
        grid.attach(row_url, 1, 4, 1, 1)

        # 6. TOTP
        lbl_totp = Gtk.Label(label="totp 2fa", xalign=0)
        lbl_totp.get_style_context().add_class("pk-muted")
        lbl_totp.get_style_context().add_class("pk-detail-label")
        grid.attach(lbl_totp, 0, 5, 1, 1)

        row_totp = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        entry_totp_secret = Gtk.Entry()
        entry_totp_secret.set_text(current_data.get("totp", ""))
        entry_totp_secret.set_placeholder_text("clé Base32 ou otpauth:// (optionnel)")
        entry_totp_secret.get_style_context().add_class("pk-field-entry")
        row_totp.pack_start(entry_totp_secret, True, True, 0)

        lbl_totp_code = Gtk.Label(label="", xalign=0)
        lbl_totp_code.get_style_context().add_class("pk-accent")
        row_totp.pack_start(lbl_totp_code, False, False, 2)

        btn_cp_totp = Gtk.Button(label="générer & copier")
        btn_cp_totp.get_style_context().add_class("pk-tag")

        def fetch_totp(*_: Any) -> None:
            inline_secret = entry_totp_secret.get_text().strip()
            if inline_secret:
                try:
                    code = generate_totp(inline_secret)
                    lbl_totp_code.set_text(code)
                    self._copy_text(code, "code 2fa totp")
                except Exception as exc:
                    lbl_totp_code.set_text(f"err: {exc}")
                return
            if not target_entry or not self.master:
                lbl_totp_code.set_text("clé requise")
                return
            pw = self.master
            e = dict(target_entry)

            def worker() -> None:
                try:
                    code = self.backend.totp(pw, e)
                    GLib.idle_add(lambda: (lbl_totp_code.set_text(code), self._copy_text(code, "code 2fa totp"), False)[2])
                except Exception as exc:
                    GLib.idle_add(lambda: lbl_totp_code.set_text(f"erreur: {exc}") or False)

            import threading
            threading.Thread(target=worker, daemon=True).start()

        btn_cp_totp.connect("clicked", fetch_totp)
        row_totp.pack_start(btn_cp_totp, False, False, 0)
        grid.attach(row_totp, 1, 5, 1, 1)

        box.pack_start(grid, False, False, 4)

        # 7. Notes
        lbl_notes = Gtk.Label(label="notes", xalign=0)
        lbl_notes.get_style_context().add_class("pk-muted")
        box.pack_start(lbl_notes, False, False, 0)

        txt_notes = Gtk.TextView()
        txt_notes.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        txt_notes.get_buffer().set_text(current_data.get("notes", ""))
        sw_n = Gtk.ScrolledWindow()
        sw_n.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sw_n.set_size_request(-1, 75)
        sw_n.add(txt_notes)
        box.pack_start(sw_n, False, False, 0)

        # 8. Fichiers joints
        box_files = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        row_files_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        lbl_f = Gtk.Label(label="fichiers joints (chiffrés)", xalign=0)
        lbl_f.get_style_context().add_class("pk-muted")
        row_files_hdr.pack_start(lbl_f, True, True, 0)

        files_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)

        def reload_attachments() -> None:
            for ch in files_container.get_children():
                files_container.remove(ch)
            if not target_entry or not self.master:
                lbl = Gtk.Label(label="disponible après enregistrement", xalign=0)
                lbl.get_style_context().add_class("pk-muted")
                files_container.pack_start(lbl, False, False, 0)
                files_container.show_all()
                return

            e = dict(target_entry)
            pw = self.master

            def worker() -> None:
                files = self.backend.list_attachments(pw, e)

                def update_ui() -> bool:
                    for ch in files_container.get_children():
                        files_container.remove(ch)
                    if not files:
                        lbl = Gtk.Label(label="aucun fichier joint", xalign=0)
                        lbl.get_style_context().add_class("pk-muted")
                        files_container.pack_start(lbl, False, False, 2)
                    else:
                        for fname in files:
                            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
                            lbl_name = Gtk.Label(label=fname, xalign=0)
                            lbl_name.set_ellipsize(3)
                            row.pack_start(lbl_name, True, True, 2)

                            btn_exp = Gtk.Button(label="extraire")
                            btn_exp.get_style_context().add_class("pk-tag")
                            btn_exp.connect("clicked", lambda *_, f=fname: self._export_attachment(f, entry_override=e))
                            row.pack_start(btn_exp, False, False, 0)

                            btn_rm = Gtk.Button(label="×")
                            btn_rm.get_style_context().add_class("pk-ghost")
                            btn_rm.connect("clicked", lambda *_, f=fname: self._remove_attachment(f, on_done=reload_attachments, entry_override=e))
                            row.pack_start(btn_rm, False, False, 0)
                            files_container.pack_start(row, False, False, 1)
                    files_container.show_all()
                    return False

                GLib.idle_add(update_ui)

            import threading
            threading.Thread(target=worker, daemon=True).start()

        btn_add_file = Gtk.Button(label="+ joindre")
        btn_add_file.get_style_context().add_class("pk-tag")
        btn_add_file.connect("clicked", lambda *_: self._attach_file_to_entry(entry_override=target_entry, on_done=reload_attachments))
        row_files_hdr.pack_start(btn_add_file, False, False, 0)
        box_files.pack_start(row_files_hdr, False, False, 2)

        sw_f = Gtk.ScrolledWindow()
        sw_f.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sw_f.set_size_request(-1, 70)
        sw_f.add(files_container)
        box_files.pack_start(sw_f, True, True, 0)
        box.pack_start(box_files, True, True, 2)
        reload_attachments()

        # Boutons d'enregistrement et d'annulation
        bottom_actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        lbl_dialog_notice = Gtk.Label(label="", xalign=0)
        lbl_dialog_notice.get_style_context().add_class("pk-muted")
        bottom_actions.pack_start(lbl_dialog_notice, True, True, 0)

        btn_save = Gtk.Button(label="Enregistrer")
        btn_save.get_style_context().add_class("pk-tag-active")

        def save_and_close(*_: Any) -> None:
            title = entry_title.get_text().strip()
            if not title:
                lbl_dialog_notice.set_text("titre requis")
                entry_title.grab_focus()
                return

            buf = txt_notes.get_buffer()
            start, end = buf.get_bounds()
            notes = buf.get_text(start, end, True)

            new_data = {
                "title": title,
                "username": entry_user.get_text().strip(),
                "password": entry_password.get_text(),
                "url": entry_url.get_text().strip(),
                "group": combo_group.get_active_id() or "",
                "notes": notes,
                "totp": entry_totp_secret.get_text().strip(),
            }

            pw = self.master or ""
            lbl_dialog_notice.set_text("enregistrement...")

            def job() -> None:
                if is_new or target_entry is None:
                    self.backend.add(pw, new_data)
                else:
                    dest_group = new_data["group"]
                    self.backend.edit(pw, target_entry, {**new_data, "group": target_entry["group"]})
                    if dest_group != target_entry["group"]:
                        self.backend.mkgroup(pw, dest_group) if dest_group else None
                        self.backend.move(pw, {**target_entry, "title": new_data["title"]}, dest_group)

            def on_finished() -> None:
                dlg.response(Gtk.ResponseType.OK)

            self._execute_bg(job, "enregistré avec succès", select_title=title, extra_callback=on_finished)

        btn_save.connect("clicked", save_and_close)
        bottom_actions.pack_start(btn_save, False, False, 0)

        if not is_new and target_entry:
            btn_delete = Gtk.Button(label="Supprimer")
            btn_delete.get_style_context().add_class("pk-ghost")

            def delete_and_close(*_: Any) -> None:
                dlg.response(Gtk.ResponseType.CLOSE)
                self._delete_current_entry()

            btn_delete.connect("clicked", delete_and_close)
            bottom_actions.pack_start(btn_delete, False, False, 0)

        box.pack_start(bottom_actions, False, False, 4)

        dlg.show_all()
        entry_title.grab_focus()
        dlg.run()
        dlg.destroy()

    def _confirm_password_overwrite(self, parent_window: Gtk.Window) -> bool:
        """Demande confirmation avant de remplacer un mot de passe existant."""
        dlg = Gtk.Dialog(title="Remplacer le mot de passe ?", transient_for=parent_window, modal=True)
        dlg.set_decorated(False)
        dlg.set_default_size(380, 150)
        box = dlg.get_content_area()
        box.set_spacing(12)
        box.set_border_width(16)
        box.get_style_context().add_class("pk-overlay-dialog")

        lbl_head = Gtk.Label(label="remplacer le mot de passe", xalign=0)
        lbl_head.get_style_context().add_class("pk-accent")
        box.pack_start(lbl_head, False, False, 0)

        lbl_msg = Gtk.Label(
            label="Cette entrée possède déjà un mot de passe.\nVoulez-vous vraiment générer un nouveau mot de passe et remplacer l'actuel ?",
            xalign=0,
        )
        lbl_msg.set_line_wrap(True)
        lbl_msg.get_style_context().add_class("pk-muted")
        box.pack_start(lbl_msg, True, True, 4)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        actions.set_halign(Gtk.Align.END)

        btn_cancel = Gtk.Button(label="Conserver")
        btn_cancel.get_style_context().add_class("pk-ghost")
        btn_cancel.set_can_focus(False)
        btn_cancel.connect("clicked", lambda *_: dlg.response(Gtk.ResponseType.CANCEL))
        actions.pack_start(btn_cancel, False, False, 0)

        btn_replace = Gtk.Button(label="Remplacer")
        btn_replace.get_style_context().add_class("pk-tag-danger")
        btn_replace.set_can_focus(False)
        btn_replace.connect("clicked", lambda *_: dlg.response(Gtk.ResponseType.YES))
        actions.pack_start(btn_replace, False, False, 0)

        box.pack_start(actions, False, False, 0)

        dlg.show_all()
        resp = dlg.run()
        dlg.destroy()
        return resp == Gtk.ResponseType.YES

    # ── Dialogue Pop-up : Générateur de Mot de Passe ──────────────────
    def open_password_generator_dialog(
        self,
        target_entry: Optional[Gtk.Entry] = None,
        parent_win: Optional[Gtk.Window] = None,
    ) -> None:
        parent = parent_win or self
        dlg = Gtk.Dialog(title="Générateur de mot de passe", transient_for=parent, modal=True)
        dlg.set_decorated(False)
        dlg.set_default_size(460, 420)
        dlg.set_resizable(True)
        box = dlg.get_content_area()
        box.set_spacing(10)
        box.set_border_width(16)
        box.get_style_context().add_class("pk-overlay-dialog")

        top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        lbl_head = Gtk.Label(label="générateur de mot de passe", xalign=0)
        lbl_head.get_style_context().add_class("pk-accent")
        top_row.pack_start(lbl_head, True, True, 0)

        btn_top_close = Gtk.Button(label="×")
        btn_top_close.get_style_context().add_class("pk-ghost")
        btn_top_close.set_can_focus(False)
        btn_top_close.connect("clicked", lambda *_: dlg.response(Gtk.ResponseType.CLOSE))
        top_row.pack_start(btn_top_close, False, False, 0)
        box.pack_start(top_row, False, False, 2)

        # Aperçu du mot de passe généré
        entry_preview = Gtk.Entry()
        entry_preview.set_width_chars(32)
        entry_preview.get_style_context().add_class("pk-field-entry")
        box.pack_start(entry_preview, False, False, 4)

        # Curseur Longueur
        row_len = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        lbl_l = Gtk.Label(label="Longueur :", xalign=0)
        lbl_l.get_style_context().add_class("pk-muted")
        row_len.pack_start(lbl_l, False, False, 0)

        scale_len = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 6, 64, 1)
        scale_len.set_value(20)
        scale_len.set_hexpand(True)
        scale_len.set_digits(0)
        scale_len.set_value_pos(Gtk.PositionType.RIGHT)
        row_len.pack_start(scale_len, True, True, 0)
        box.pack_start(row_len, False, False, 2)

        # Checkboxes Caractères
        chk_upper = Gtk.CheckButton(label="Majuscules (A-Z)")
        chk_upper.set_active(True)
        box.pack_start(chk_upper, False, False, 0)

        chk_lower = Gtk.CheckButton(label="Minuscules (a-z)")
        chk_lower.set_active(True)
        box.pack_start(chk_lower, False, False, 0)

        chk_digits = Gtk.CheckButton(label="Chiffres (0-9)")
        chk_digits.set_active(True)
        box.pack_start(chk_digits, False, False, 0)

        chk_special = Gtk.CheckButton(label="Caractères spéciaux (!@#$%^&*...)")
        chk_special.set_active(True)
        box.pack_start(chk_special, False, False, 0)

        # Régénérer en direct
        def regenerate(*_args: Any) -> None:
            length = int(scale_len.get_value())
            pw = generate_custom_password(
                length=length,
                use_upper=chk_upper.get_active(),
                use_lower=chk_lower.get_active(),
                use_digits=chk_digits.get_active(),
                use_special=chk_special.get_active(),
            )
            entry_preview.set_text(pw)

        scale_len.connect("value-changed", regenerate)
        chk_upper.connect("toggled", regenerate)
        chk_lower.connect("toggled", regenerate)
        chk_digits.connect("toggled", regenerate)
        chk_special.connect("toggled", regenerate)
        regenerate()

        # Boutons d'action
        btn_regen = Gtk.Button(label="Nouveau mot de passe")
        btn_regen.get_style_context().add_class("pk-tag")
        btn_regen.connect("clicked", regenerate)
        box.pack_start(btn_regen, False, False, 4)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        has_existing_pw = bool(target_entry and target_entry.get_text().strip())
        if has_existing_pw:
            btn_apply = Gtk.Button(label="Remplacer le mot de passe")
            btn_apply.get_style_context().add_class("pk-tag-danger")
        else:
            btn_apply = Gtk.Button(label="Appliquer à la fiche" if target_entry else "Copier")
            btn_apply.get_style_context().add_class("pk-tag-active")

        def on_apply(*_: Any) -> None:
            pw = entry_preview.get_text()
            if target_entry:
                target_entry.set_text(pw)
            self._copy_text(pw, "mot de passe généré")
            dlg.response(Gtk.ResponseType.OK)

        btn_apply.connect("clicked", on_apply)
        actions.pack_start(btn_apply, True, True, 0)

        btn_close = Gtk.Button(label="Fermer")
        btn_close.get_style_context().add_class("pk-ghost")
        btn_close.set_can_focus(False)
        btn_close.connect("clicked", lambda *_: dlg.response(Gtk.ResponseType.CLOSE))
        actions.pack_start(btn_close, False, False, 0)
        box.pack_start(actions, False, False, 4)

        dlg.show_all()
        dlg.run()
        dlg.destroy()

    # ── Gestion de l'Arbre des Dossiers ───────────────────────────────
    def _group_count(self, path: str) -> int:
        pref = path + "/"
        return sum(1 for e in self.entries if e["group"] == path or e["group"].startswith(pref))

    def _rebuild_groups_tree(self) -> None:
        self._building_tree = True
        self.group_store.clear()

        all_iter = self.group_store.append(None, [f"tous ({len(self.entries)})", "", True])
        nodes: Dict[str, Gtk.TreeIter] = {}

        for g in self.groups:
            parts = g.split("/")
            if len(parts) > 1:
                parent = nodes.get("/".join(parts[:-1])) or all_iter
            else:
                parent = all_iter
            cnt = self._group_count(g)
            it = self.group_store.append(parent, [f"{parts[-1]} ({cnt})", g, False])
            nodes[g] = it

        self.group_view.set_show_expanders(True)
        self.group_view.set_level_indentation(16)
        self.group_view.expand_all()
        target = nodes.get(self.sel_group) if self.sel_group else all_iter
        self._building_tree = False

        if target:
            self.group_view.get_selection().select_iter(target)

    # ── Glisser-Déposer (Drag & Drop : clic maintenu et glissé) ───────
    def _on_group_drag_begin(self, tree: Gtk.TreeView, context: Gdk.DragContext) -> None:
        model, it = tree.get_selection().get_selected()
        if it and not model[it][2]:  # Interdit de déplacer le conteneur 'tous'
            self._dragged_group = model[it][1]
        else:
            self._dragged_group = None
        self._last_dest_path_str = None
        Gtk.drag_set_icon_default(context)

    def _on_group_drag_data_get(
        self,
        tree: Gtk.TreeView,
        context: Gdk.DragContext,
        selection: Gtk.SelectionData,
        info: int,
        time: int,
    ) -> None:
        if getattr(self, "_dragged_group", None):
            selection.set(selection.get_target(), 8, f"GROUP:{self._dragged_group}".encode("utf-8"))

    def _on_group_drag_motion(
        self, tree: Gtk.TreeView, context: Gdk.DragContext, x: int, y: int, time: int
    ) -> bool:
        pos = tree.get_dest_row_at_pos(x, y)
        path_str = str(pos[0]) if pos else None
        # N'invalider et redessiner la ligne de drop que si la cible a réellement changé
        if path_str != getattr(self, "_last_dest_path_str", None):
            self._last_dest_path_str = path_str
            if pos:
                tree.set_drag_dest_row(pos[0], Gtk.TreeViewDropPosition.INTO_OR_BEFORE)
            else:
                tree.set_drag_dest_row(None, Gtk.TreeViewDropPosition.BEFORE)
        Gdk.drag_status(context, Gdk.DragAction.MOVE, time)
        return True

    def _on_group_drag_drop(
        self, tree: Gtk.TreeView, context: Gdk.DragContext, x: int, y: int, time: int
    ) -> bool:
        target = tree.drag_dest_find_target(context, None)
        if target:
            tree.drag_get_data(context, target, time)
            return True
        return False

    def _on_group_drag_data_received(
        self,
        tree: Gtk.TreeView,
        context: Gdk.DragContext,
        x: int,
        y: int,
        selection: Gtk.SelectionData,
        info: int,
        time: int,
    ) -> None:
        data = bytes(selection.get_data() or b"").decode("utf-8", errors="replace")
        pos = tree.get_dest_row_at_pos(x, y)
        dest_is_all = True
        dest_group = ""

        if pos:
            path, _ = pos
            model = tree.get_model()
            dest_iter = model.get_iter(path)
            dest_is_all = bool(model[dest_iter][2])
            dest_group = "" if dest_is_all else model[dest_iter][1]

        success = False
        if data.startswith("GROUP:"):
            src_group = data[6:].strip("/")
            if src_group:
                if dest_group and (dest_group == src_group or dest_group.startswith(src_group + "/")):
                    self.lbl_notice.set_text("impossible de déplacer un dossier dans lui-même")
                elif src_group != dest_group:
                    base_name = src_group.split("/")[-1]
                    new_group = f"{dest_group}/{base_name}" if dest_group else base_name
                    if new_group != src_group:
                        dest_name = "tous" if dest_is_all else f"'{dest_group}'"

                        # ── MISE À JOUR OPTIMISTE IMMÉDIATE (0ms de latence visuelle) ──
                        old_entries = [dict(e) for e in self.entries]
                        old_groups = list(self.groups)
                        old_sel = self.sel_group

                        # Mettre à jour self.groups
                        updated_groups = set()
                        pref_src = src_group + "/"
                        for g in self.groups:
                            if g == src_group:
                                updated_groups.add(new_group)
                            elif g.startswith(pref_src):
                                rel = g[len(pref_src):]
                                updated_groups.add(f"{new_group}/{rel}")
                            else:
                                updated_groups.add(g)
                        updated_groups.add(new_group)
                        self.groups = sorted(updated_groups, key=str.lower)

                        # Mettre à jour self.entries
                        for e in self.entries:
                            eg = e["group"].strip("/")
                            if eg == src_group:
                                e["group"] = new_group
                            elif eg.startswith(pref_src):
                                rel = eg[len(pref_src):]
                                e["group"] = f"{new_group}/{rel}"

                        self.sel_group = new_group
                        self._rebuild_groups_tree()
                        self._refresh_entries_view()
                        self.lbl_notice.set_text(f"déplacement vers {dest_name}...")

                        # ── Synchronisation asynchrone keepassxc-cli sur disque ──
                        pw = self.master or ""
                        def sync_group_worker() -> None:
                            try:
                                self.backend.move_group(
                                    pw,
                                    src_group,
                                    dest_group,
                                    current_entries=old_entries,
                                    current_groups=old_groups,
                                )
                                GLib.idle_add(lambda: self.lbl_notice.set_text(f"dossier déplacé vers {dest_name}") or False)
                            except Exception as exc:
                                def do_rollback() -> bool:
                                    self.entries = old_entries
                                    self.groups = old_groups
                                    self.sel_group = old_sel
                                    self._rebuild_groups_tree()
                                    self._refresh_entries_view()
                                    self.lbl_notice.set_text(f"erreur : {exc}")
                                    return False
                                GLib.idle_add(do_rollback)

                        import threading
                        threading.Thread(target=sync_group_worker, daemon=True).start()
                        success = True
        elif data.startswith("ENTRY:"):
            try:
                idx = int(data[6:])
                if 0 <= idx < len(self.entries):
                    entry = self.entries[idx]
                    if entry["group"] != dest_group:
                        dest_name = "tous" if dest_is_all else f"'{dest_group}'"
                        old_group = entry["group"]

                        # ── Mise à jour optimiste de l'entrée ──
                        entry["group"] = dest_group
                        self._refresh_entries_view(select_title=entry["title"])
                        self.lbl_notice.set_text(f"déplacement de '{entry['title']}'...")

                        pw = self.master or ""
                        def sync_entry_worker() -> None:
                            try:
                                self.backend.move(pw, {**entry, "group": old_group}, dest_group)
                                GLib.idle_add(lambda: self.lbl_notice.set_text(f"entrée déplacée vers {dest_name}") or False)
                            except Exception as exc:
                                def do_rollback() -> bool:
                                    entry["group"] = old_group
                                    self._refresh_entries_view(select_title=entry["title"])
                                    self.lbl_notice.set_text(f"erreur : {exc}")
                                    return False
                                GLib.idle_add(do_rollback)

                        import threading
                        threading.Thread(target=sync_entry_worker, daemon=True).start()
                        success = True
            except Exception:
                pass

        context.finish(success, False, time)
        self._dragged_group = None
        self._dragged_entry_idx = None
        self._last_dest_path_str = None

    def _on_group_drag_end(self, tree: Gtk.TreeView, context: Gdk.DragContext) -> None:
        self._dragged_group = None
        self._last_dest_path_str = None
        tree.set_drag_dest_row(None, Gtk.TreeViewDropPosition.BEFORE)

    def _on_entry_drag_begin(self, tree: Gtk.TreeView, context: Gdk.DragContext) -> None:
        model, it = tree.get_selection().get_selected()
        if it:
            self._dragged_entry_idx = model[it][4]
        else:
            self._dragged_entry_idx = None
        Gtk.drag_set_icon_default(context)

    def _on_entry_drag_data_get(
        self,
        tree: Gtk.TreeView,
        context: Gdk.DragContext,
        selection: Gtk.SelectionData,
        info: int,
        time: int,
    ) -> None:
        if getattr(self, "_dragged_entry_idx", None) is not None:
            selection.set(selection.get_target(), 8, f"ENTRY:{self._dragged_entry_idx}".encode("utf-8"))

    def _on_entry_drag_end(self, tree: Gtk.TreeView, context: Gdk.DragContext) -> None:
        self._dragged_entry_idx = None

    def _on_group_selection_changed(self, sel: Gtk.TreeSelection) -> None:
        if self._building_tree:
            return
        model, it = sel.get_selected()
        if it is None:
            return
        self.sel_group = None if model[it][2] else model[it][1]
        self._refresh_entries_view()

    def _on_group_tree_button_press(self, tree: Gtk.TreeView, event: Gdk.EventButton) -> bool:
        if event.button == 3:  # Clic droit sur l'arbre des dossiers
            pos = tree.get_path_at_pos(int(event.x), int(event.y))
            if pos:
                tpath, _, _, _ = pos
                it = tree.get_model().get_iter(tpath)
                if it:
                    tree.get_selection().select_iter(it)
            self._show_group_context_menu(event)
            return True
        return False

    def _show_group_context_menu(self, event: Gdk.EventButton) -> None:
        menu = Gtk.Menu()

        item_new = Gtk.MenuItem(label="+ Nouveau dossier")
        item_new.connect("activate", lambda *_: self._prompt_new_group())
        menu.append(item_new)

        if self.sel_group:
            item_del = Gtk.MenuItem(label="− Supprimer le dossier")
            item_del.connect("activate", lambda *_: self._delete_selected_group())
            menu.append(item_del)

        menu.show_all()
        menu.popup(None, None, None, None, event.button, event.time)

    def _prompt_new_group(self) -> None:
        dlg = Gtk.Dialog(title="Nouveau dossier", transient_for=self, modal=True)
        dlg.set_decorated(False)
        box = dlg.get_content_area()
        box.set_spacing(10)
        box.set_border_width(14)
        box.get_style_context().add_class("pk-overlay-dialog")

        lbl = Gtk.Label(label="créer un sous-dossier")
        lbl.get_style_context().add_class("pk-accent")
        box.pack_start(lbl, False, False, 0)

        parent_txt = f"dossier parent : {self.sel_group}" if self.sel_group else "à la racine"
        lbl_p = Gtk.Label(label=parent_txt)
        lbl_p.get_style_context().add_class("pk-muted")
        box.pack_start(lbl_p, False, False, 0)

        entry = Gtk.Entry()
        entry.set_placeholder_text("nom du dossier...")
        entry.get_style_context().add_class("pk-field-entry")
        box.pack_start(entry, False, False, 0)

        btn_ok = dlg.add_button("Créer", Gtk.ResponseType.OK)
        btn_ok.get_style_context().add_class("pk-tag-active")
        btn_cancel = dlg.add_button("Annuler", Gtk.ResponseType.CANCEL)
        btn_cancel.get_style_context().add_class("pk-ghost")

        dlg.show_all()
        resp = dlg.run()
        name = entry.get_text().strip().strip("/")
        dlg.destroy()

        if resp == Gtk.ResponseType.OK and name:
            new_path = f"{self.sel_group}/{name}" if self.sel_group else name
            pw = self.master or ""
            self.sel_group = new_path
            self._execute_bg(lambda: self.backend.mkgroup(pw, new_path), "dossier créé")

    def _delete_selected_group(self) -> None:
        if not self.sel_group:
            self.lbl_notice.set_text("sélectionne un dossier à supprimer")
            return
        cnt = self._group_count(self.sel_group)
        dlg = Gtk.MessageDialog(
            transient_for=self,
            modal=True,
            message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.YES_NO,
            text=f"Supprimer le dossier « {self.sel_group} » ?",
        )
        dlg.format_secondary_text(f"Contient {cnt} entrée(s). Le dossier sera placé dans la corbeille.")
        resp = dlg.run()
        dlg.destroy()

        if resp == Gtk.ResponseType.YES:
            g = self.sel_group
            parent = "/".join(g.split("/")[:-1]) or None
            pw = self.master or ""

            # ── Mise à jour optimiste immédiate (0ms de latence) ──
            old_entries = [dict(e) for e in self.entries]
            old_groups = list(self.groups)
            old_sel = self.sel_group

            pref = g + "/"
            self.groups = [grp for grp in self.groups if grp != g and not grp.startswith(pref)]
            self.entries = [e for e in self.entries if e["group"] != g and not e["group"].startswith(pref)]
            self.sel_group = parent
            self._rebuild_groups_tree()
            self._refresh_entries_view()
            self.lbl_notice.set_text(f"suppression du dossier « {g} »...")

            def sync_del_worker() -> None:
                try:
                    self.backend.rmgroup(pw, g)
                    GLib.idle_add(lambda: self.lbl_notice.set_text(f"dossier « {g} » supprimé") or False)
                except Exception as exc:
                    def do_rollback() -> bool:
                        self.entries = old_entries
                        self.groups = old_groups
                        self.sel_group = old_sel
                        self._rebuild_groups_tree()
                        self._refresh_entries_view()
                        self.lbl_notice.set_text(f"erreur suppression : {exc}")
                        return False
                    GLib.idle_add(do_rollback)

            import threading
            threading.Thread(target=sync_del_worker, daemon=True).start()

    # ── Liste & Filtre des Entrées ────────────────────────────────────
    def _refresh_entries_view(self, select_title: Optional[str] = None) -> None:
        q = self.search.get_text().strip().lower()
        self.entry_store.clear()

        selected_iter = None
        for idx, e in enumerate(self.entries):
            hay = f"{e['group']} {e['title']} {e['username']} {e['url']}".lower()
            if q:
                if q not in hay:
                    continue
            elif self.sel_group is not None:
                pref = self.sel_group + "/"
                if e["group"] != self.sel_group and not e["group"].startswith(pref):
                    continue

            it = self.entry_store.append([
                e["title"],
                e["username"],
                e["url"],
                e["group"] or "(racine)",
                idx,
            ])
            if select_title and e["title"] == select_title:
                selected_iter = it

        if selected_iter:
            self.entry_view.get_selection().select_iter(selected_iter)
        else:
            first = self.entry_store.get_iter_first()
            if first:
                self.entry_view.get_selection().select_iter(first)
            else:
                self.current = None

    def _on_entry_selected(self, sel: Gtk.TreeSelection) -> None:
        model, it = sel.get_selected()
        if not it:
            return
        idx = model[it][4]
        if 0 <= idx < len(self.entries):
            self.current = self.entries[idx]

    def _on_entry_row_activated(self, tree: Gtk.TreeView, path: Gtk.TreePath, col: Gtk.TreeViewColumn) -> None:
        cols = tree.get_columns()
        # Double clic sur la colonne URL -> ouvre le site
        if len(cols) >= 3 and col == cols[2]:
            model = tree.get_model()
            it = model.get_iter(path)
            if it:
                url = model[it][2]
                self._open_url(url)
                return

        # Double clic sur une entrée (hors URL) -> ouvre la fiche détaillée d'identifiant en fenêtre pop-up
        if self.current:
            self.open_entry_dialog(entry=self.current, is_new=False)

    def _on_entry_tree_button_press(self, tree: Gtk.TreeView, event: Gdk.EventButton) -> bool:
        # Double clic gauche sur l'URL
        if event.button == 1 and event.type == Gdk.EventType._2BUTTON_PRESS:
            pos = tree.get_path_at_pos(int(event.x), int(event.y))
            if pos:
                tpath, tcol, _, _ = pos
                cols = tree.get_columns()
                if len(cols) >= 3 and tcol == cols[2]:
                    it = tree.get_model().get_iter(tpath)
                    if it:
                        url = tree.get_model()[it][2]
                        self._open_url(url)
                        return True

        # Clic droit (Menu Contextuel)
        if event.button == 3:
            pos = tree.get_path_at_pos(int(event.x), int(event.y))
            if pos:
                tpath, _, _, _ = pos
                it = tree.get_model().get_iter(tpath)
                if it:
                    tree.get_selection().select_iter(it)
            self._show_entry_context_menu(event)
            return True

        return False

    def _show_entry_context_menu(self, event: Gdk.EventButton) -> None:
        menu = Gtk.Menu()
        e = self.current

        if e:
            item_open_dialog = Gtk.MenuItem(label="Ouvrir la fiche d'identifiant (Double-clic)")
            item_open_dialog.connect("activate", lambda *_: self.open_entry_dialog(entry=e, is_new=False))
            menu.append(item_open_dialog)

            menu.append(Gtk.SeparatorMenuItem())

            item_cp_pw = Gtk.MenuItem(label="Copier le mot de passe (Ctrl+P)")
            item_cp_pw.connect("activate", lambda *_: self._copy_text(e.get("password", ""), "mot de passe"))
            menu.append(item_cp_pw)

            item_cp_user = Gtk.MenuItem(label="Copier l'identifiant (Ctrl+U)")
            item_cp_user.connect("activate", lambda *_: self._copy_text(e.get("username", ""), "identifiant"))
            menu.append(item_cp_user)

            if e.get("url"):
                item_open_url = Gtk.MenuItem(label="Ouvrir l'adresse dans le navigateur")
                item_open_url.connect("activate", lambda *_: self._open_url(e["url"]))
                menu.append(item_open_url)

                item_cp_url = Gtk.MenuItem(label="Copier l'URL")
                item_cp_url.connect("activate", lambda *_: self._copy_text(e["url"], "url"))
                menu.append(item_cp_url)

            item_totp = Gtk.MenuItem(label="Générer & copier TOTP")
            item_totp.connect("activate", lambda *_: self._fetch_and_copy_totp())
            menu.append(item_totp)

            menu.append(Gtk.SeparatorMenuItem())

            item_del = Gtk.MenuItem(label="Supprimer cette entrée")
            item_del.connect("activate", lambda *_: self._delete_current_entry())
            menu.append(item_del)

            menu.append(Gtk.SeparatorMenuItem())

        item_new = Gtk.MenuItem(label="+ Nouvelle entrée (Ctrl+N)")
        item_new.connect("activate", lambda *_: self.open_entry_dialog(is_new=True))
        menu.append(item_new)

        item_gen = Gtk.MenuItem(label="Générateur de mot de passe (Ctrl+G)")
        item_gen.connect("activate", lambda *_: self.open_password_generator_dialog())
        menu.append(item_gen)

        menu.show_all()
        menu.popup(None, None, None, None, event.button, event.time)

    def _on_url_entry_button_press(self, entry: Gtk.Entry, event: Gdk.EventButton) -> bool:
        if event.button == 1 and event.type == Gdk.EventType._2BUTTON_PRESS:
            self._open_url(entry.get_text())
            return True
        return False

    def _open_url(self, raw_url: str) -> None:
        url = raw_url.strip()
        if not url:
            self.lbl_notice.set_text("aucune url définie")
            return
        if not re.match(r"^[a-zA-Z]+://", url):
            url = "https://" + url
        self.lbl_notice.set_text(f"ouverture : {url}")
        subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _delete_current_entry(self) -> None:
        if not self.current:
            return
        dlg = Gtk.MessageDialog(
            transient_for=self,
            modal=True,
            message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.YES_NO,
            text=f"Supprimer « {self.current['title']} » ?",
        )
        dlg.format_secondary_text("L'entrée sera déplacée dans la corbeille de la base.")
        resp = dlg.run()
        dlg.destroy()

        if resp == Gtk.ResponseType.YES:
            e = dict(self.current)
            pw = self.master or ""
            self._execute_bg(lambda: self.backend.remove(pw, e), "entrée supprimée")

    # ── Gestion des Pièces Jointes ────────────────────────────────────
    def _attach_file_to_entry(
        self,
        entry_override: Optional[Dict[str, str]] = None,
        on_done: Optional[Any] = None,
    ) -> None:
        target = entry_override or self.current
        if not target:
            self.lbl_notice.set_text("enregistre d'abord l'entrée avant d'y joindre un fichier")
            return

        dlg = Gtk.FileChooserDialog(
            title="Joindre un fichier",
            transient_for=self,
            action=Gtk.FileChooserAction.OPEN,
        )
        dlg.add_button("Annuler", Gtk.ResponseType.CANCEL)
        dlg.add_button("Joindre", Gtk.ResponseType.OK)
        res = dlg.run()
        path = dlg.get_filename()
        dlg.destroy()

        if res == Gtk.ResponseType.OK and path:
            fp = Path(path)
            e = dict(target)
            pw = self.master or ""
            self.lbl_notice.set_text(f"importation de {fp.name}...")

            def job() -> None:
                self.backend.import_attachment(pw, e, fp)

            def runner() -> None:
                try:
                    job()
                    if on_done:
                        GLib.idle_add(on_done)
                    GLib.idle_add(lambda: self.lbl_notice.set_text(f"fichier {fp.name} joint au coffre") or False)
                except Exception as exc:
                    GLib.idle_add(lambda: self.lbl_notice.set_text(f"erreur pièce jointe : {exc}") or False)

            import threading
            threading.Thread(target=runner, daemon=True).start()

    def _export_attachment(self, fname: str, entry_override: Optional[Dict[str, str]] = None) -> None:
        target = entry_override or self.current
        if not target or not self.master:
            return
        dlg = Gtk.FileChooserDialog(
            title=f"Enregistrer {fname}",
            transient_for=self,
            action=Gtk.FileChooserAction.SAVE,
        )
        dlg.add_button("Annuler", Gtk.ResponseType.CANCEL)
        dlg.add_button("Enregistrer", Gtk.ResponseType.OK)
        dlg.set_current_name(fname)
        dlg.set_do_overwrite_confirmation(True)
        res = dlg.run()
        dest = dlg.get_filename()
        dlg.destroy()

        if res == Gtk.ResponseType.OK and dest:
            dest_p = Path(dest)
            e = dict(target)
            pw = self.master

            def worker() -> None:
                try:
                    self.backend.export_attachment(pw, e, fname, dest_p)
                    GLib.idle_add(lambda: self.lbl_notice.set_text(f"fichier extrait : {dest_p.name}") or False)
                except Exception as exc:
                    GLib.idle_add(lambda: self.lbl_notice.set_text(f"erreur extraction : {exc}") or False)

            import threading
            threading.Thread(target=worker, daemon=True).start()

    def _remove_attachment(
        self,
        fname: str,
        on_done: Optional[Any] = None,
        entry_override: Optional[Dict[str, str]] = None,
    ) -> None:
        target = entry_override or self.current
        if not target or not self.master:
            return
        e = dict(target)
        pw = self.master

        def worker() -> None:
            try:
                self.backend.remove_attachment(pw, e, fname)
                if on_done:
                    GLib.idle_add(on_done)
                GLib.idle_add(lambda: self.lbl_notice.set_text("fichier joint retiré") or False)
            except Exception as exc:
                GLib.idle_add(lambda: self.lbl_notice.set_text(f"erreur suppression fichier : {exc}") or False)

        import threading
        threading.Thread(target=worker, daemon=True).start()

    # ── Presse-Papier & TOTP ──────────────────────────────────────────
    def _copy_text(self, text: str, label: str) -> None:
        if not text:
            self.lbl_notice.set_text(f"{label} vide")
            return
        cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        cb.set_text(text, -1)
        cb.store()
        self.lbl_notice.set_text(f"{label} copié (effacé dans {CLIP_CLEAR_SECONDS}s)")
        if self._clip_timer:
            GLib.source_remove(self._clip_timer)
        self._clip_timer = GLib.timeout_add_seconds(CLIP_CLEAR_SECONDS, self._clear_clipboard, text)

    def _clear_clipboard(self, snapshot: str) -> bool:
        self._clip_timer = 0
        cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        if cb.wait_for_text() == snapshot:
            cb.clear()
            cb.set_text("", -1)
        self.lbl_notice.set_text("presse-papier purgé")
        return False

    def _fetch_and_copy_totp(self) -> None:
        if not self.current or not self.master:
            return
        e = dict(self.current)
        pw = self.master

        def worker() -> None:
            try:
                code = self.backend.totp(pw, e)
                GLib.idle_add(self._on_totp_fetched, code)
            except Exception as exc:
                GLib.idle_add(lambda: self.lbl_notice.set_text(f"totp : {exc}") or False)

        import threading
        threading.Thread(target=worker, daemon=True).start()

    def _on_totp_fetched(self, code: str) -> bool:
        self._copy_text(code, "code 2fa totp")
        return False

    # ── Exécution de Tâches en Arrière-Plan ────────────────────────────
    def _execute_bg(
        self,
        task_func: Any,
        ok_msg: str,
        select_title: Optional[str] = None,
        select_group: Optional[str] = None,
        extra_callback: Optional[Any] = None,
    ) -> None:
        pw = self.master or ""

        def worker() -> None:
            try:
                task_func()
                entries, groups = self.backend.load_all(pw)
                GLib.idle_add(self._after_bg_success, entries, groups, ok_msg, select_title, select_group, extra_callback)
            except Exception as exc:
                msg = f"erreur : {exc}"
                GLib.idle_add(lambda: self.lbl_notice.set_text(msg) or False)

        import threading
        threading.Thread(target=worker, daemon=True).start()

    def _after_bg_success(
        self,
        entries: List[Dict[str, str]],
        groups: List[str],
        msg: str,
        select_title: Optional[str],
        select_group: Optional[str] = None,
        extra_callback: Optional[Any] = None,
    ) -> bool:
        self.entries = entries
        self.groups = groups
        if select_group is not None:
            self.sel_group = select_group if select_group else None
        self.lbl_status.set_text(f"{len(entries)} entrées")
        self.lbl_notice.set_text(msg)
        self._rebuild_groups_tree()
        self._refresh_entries_view(select_title=select_title)
        if extra_callback:
            extra_callback()
        return False

    # ── Raccourcis Clavier ────────────────────────────────────────────
    def _on_base_key_press(self, widget: Gtk.Widget, event: Gdk.EventKey) -> bool:
        key = Gdk.keyval_name(event.keyval) or ""
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)

        if key == "F2":
            self.toggle_folders_panel()
            return True

        if key == "Escape":
            if self.master is not None and self.search.get_text():
                self.search.set_text("")
                return True
            self.close_viewer()
            return True

        if self.master is not None and ctrl:
            if key in ("f", "F"):
                self.search.grab_focus()
                return True
            if key in ("n", "N"):
                self.open_entry_dialog(is_new=True)
                return True
            if key in ("g", "G"):
                self.open_password_generator_dialog()
                return True
            if key in ("l", "L"):
                self.lock()
                return True
            if key in ("u", "U"):
                if self.current:
                    self._copy_text(self.current.get("username", ""), "identifiant")
                return True
            if key in ("p", "P"):
                if self.current:
                    self._copy_text(self.current.get("password", ""), "mot de passe")
                return True

        return super()._on_base_key_press(widget, event)

    def close_viewer(self) -> None:
        self.master = None
        self.entries = []
        if self._clip_timer:
            cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
            cb.clear()
        super().close_viewer()


def open_vault_window(
    db: Optional[Path] = None,
    keyfile: Optional[Path] = None,
    theme_engine: Optional[ThemeEngine] = None,
    standalone: bool = False,
) -> Optional[VaultWindow]:
    d, k = detect_paths()
    explicit = db is not None
    db = db or d
    keyfile = keyfile if keyfile is not None else k
    if db is None:
        db = DEFAULT_VAULT_PATH
    if not explicit and db.exists():
        save_paths(db, keyfile)
    win = VaultWindow(db, keyfile, theme_engine=theme_engine, standalone=standalone)
    win.show_all()
    return win


def _self_test_native_vault() -> None:
    with tempfile.TemporaryDirectory(prefix="pk_vault_selftest_") as td:
        db = Path(td) / "test.pkv"
        b = KeePassBackend(db, None)
        b._pkv_iterations = 20_000  # rapide pour self-test
        b.create_vault("Master#42")
        b.add(
            "Master#42",
            {
                "group": "Web",
                "title": "Example",
                "username": "alice",
                "password": "s3cret!",
                "url": "https://example.com",
                "notes": "ok",
                "totp": "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ",
            },
        )
        entries, groups = b.load_all("Master#42")
        assert len(entries) == 1 and entries[0]["password"] == "s3cret!"
        assert "Web" in groups
        assert generate_totp("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ", for_time=59) == "287082"


def main() -> int:
    args = sys.argv[1:]
    if "-h" in args or "--help" in args:
        print(
            "Usage: pk_vault.py [FICHIER.pkv | FICHIER.kdbx] [-k FICHIER.key] [--self-test]\n"
            "Coffre de mots de passe autonome Project_K (.pkv AES-256-GCM sans KeePass, + compat .kdbx)."
        )
        return 0
    if "--check" in args or "--self-test" in args:
        _self_test_native_vault()
        print("VAULT SELF-TEST OK")
        return 0
    key: Optional[Path] = None
    db: Optional[Path] = None
    i = 0
    while i < len(args):
        if args[i] in ("-k", "--key") and i + 1 < len(args):
            key = Path(os.path.expanduser(args[i + 1]))
            i += 2
            continue
        db = Path(os.path.expanduser(args[i]))
        i += 1
    win = open_vault_window(db, key, standalone=True)
    if win is None:
        return 1
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
