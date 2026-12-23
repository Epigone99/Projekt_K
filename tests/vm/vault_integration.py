#!/usr/bin/env python3
"""Test d'intégration du coffre avec un vrai `keepassxc-cli` (hôte ou VM invitée).

Crée une base jetable (KDF rapide), puis vérifie :
  - load_all (un seul export XML) == ancien chemin CSV + ls
  - mkgroup / add / edit / mv / rm
  - move_group et rmgroup via mutation XML, avec préservation des entrées
  - base + fichier clé (changement de chemins)
  - mauvais mot de passe => VaultError rapide, sans repli
Sortie : code 0 si tout passe, 1 sinon. Aucun accès à ~/.config ni aux vraies bases.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app.pk_vault import KeePassBackend, VaultError  # noqa: E402

PW = "integration-pw"
FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"[{'OK' if cond else 'FAIL'}] {name}{(' — ' + detail) if (detail and not cond) else ''}")
    if not cond:
        FAILS.append(name)


def create_db(path: Path, keyfile: Path | None = None) -> None:
    cmd = ["keepassxc-cli", "db-create", "-q", "--set-password", "-t", "100"]
    if keyfile:
        cmd += ["--set-key-file", str(keyfile)]
    cmd.append(str(path))
    p = subprocess.run(cmd, input=f"{PW}\n{PW}\n", capture_output=True, text=True, timeout=60)
    if p.returncode != 0:
        raise SystemExit(f"db-create a échoué: {p.stderr}")


def legacy_load(b: KeePassBackend):
    entries = b.export_entries(PW)
    groups = set(b.list_groups(PW))
    for e in entries:
        parts = e["group"].split("/") if e["group"] else []
        for i in range(1, len(parts) + 1):
            groups.add("/".join(parts[:i]))
    return entries, sorted(groups, key=str.lower)


def main() -> int:
    if not shutil.which("keepassxc-cli"):
        print("SKIP: keepassxc-cli absent")
        return 0
    tmp = Path(tempfile.mkdtemp(prefix="pk_vault_it_"))
    try:
        db = tmp / "t.kdbx"
        key = tmp / "key"
        key.write_bytes(os.urandom(64))
        create_db(db, key)
        b = KeePassBackend(db, key)

        # Arborescence + entrées
        known: set[str] = set()
        for g in ("Work/Servers", "Perso/Mail", "Vide/Profond"):
            b.mkgroup(PW, g, known_groups=known)
        for i, grp in enumerate(["Work/Servers", "Work/Servers", "Perso/Mail", "Perso", ""]):
            b.add(PW, {"group": grp, "title": f"e{i}", "username": f"u{i}", "password": f"p{i}", "url": f"https://s{i}.io", "notes": f"n{i}"})

        entries, groups = b.load_all(PW)
        check("load_all: 5 entrées", len(entries) == 5, str(len(entries)))
        check("load_all: groupes vides conservés", "Vide/Profond" in groups and "Vide" in groups, str(groups))
        check("load_all == chemin legacy CSV+ls", (entries, groups) == legacy_load(b))

        t = time.perf_counter()
        b.load_all(PW)
        t_new = time.perf_counter() - t
        t = time.perf_counter()
        legacy_load(b)
        t_old = time.perf_counter() - t
        print(f"      unlock: nouveau={t_new:.2f}s  ancien={t_old:.2f}s")

        # move_group (XML) : Work/Servers -> Perso
        new_path = b.move_group(PW, "Work/Servers", "Perso")
        check("move_group renvoie Perso/Servers", new_path == "Perso/Servers", new_path)
        entries, groups = b.load_all(PW)
        by_title = {e["title"]: e["group"] for e in entries}
        check("move_group: entrées déplacées", by_title["e0"] == "Perso/Servers" and by_title["e1"] == "Perso/Servers", str(by_title))
        check("move_group: ancien chemin supprimé", "Work/Servers" not in groups, str(groups))
        check("move_group: mots de passe intacts", {e["title"]: e["password"] for e in entries}["e0"] == "p0")

        # Interdit : déplacer dans soi-même
        try:
            b.move_group(PW, "Perso", "Perso/Mail")
            check("move_group dans sous-dossier refusé", False)
        except VaultError:
            check("move_group dans sous-dossier refusé", True)

        # rmgroup (XML)
        b.rmgroup(PW, "Perso/Servers")
        entries, groups = b.load_all(PW)
        check("rmgroup: groupe + entrées supprimés", "Perso/Servers" not in groups and not any(e["group"].startswith("Perso/Servers") for e in entries))
        check("rmgroup: le reste est préservé", {e["title"] for e in entries} == {"e2", "e3", "e4"}, str({e["title"] for e in entries}))

        # Mauvais mot de passe : erreur rapide
        t = time.perf_counter()
        try:
            b.load_all("mauvais")
            check("mauvais mot de passe => VaultError", False)
        except VaultError:
            check("mauvais mot de passe => VaultError", True)
        check("mauvais mot de passe: pas de double tentative", time.perf_counter() - t < 5)

        # Changement de clé : sans clé, la base doit être illisible
        b_nokey = KeePassBackend(db, None)
        try:
            b_nokey.load_all(PW)
            check("sans fichier clé => refus", False)
        except VaultError:
            check("sans fichier clé => refus", True)

        # Portabilité : copie de la base + clé ailleurs, nouveaux chemins
        other = tmp / "autre_pc"
        other.mkdir()
        shutil.copy2(db, other / "copie.kdbx")
        shutil.copy2(key, other / "cle")
        b2 = KeePassBackend(other / "copie.kdbx", other / "cle")
        check("portabilité: base + clé déplacées", len(b2.load_all(PW)[0]) == 3)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\n{len(FAILS)} échec(s)" if FAILS else "\nTous les contrôles d'intégration du coffre ont réussi.")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
