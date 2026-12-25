#!/usr/bin/env python3
"""
Project_K — Synchronisation à chaud du profil Zen Browser actif (`zen-custom/sync_live_profile.py`).
Capture de façon sûre (sans fermer Zen) les bases SQLite en mode WAL (`PRAGMA wal_checkpoint(TRUNCATE)`
+ `sqlite3.Connection.backup`), les onglets/workspaces actifs, les favoris, les extensions + données
d'extensions (`storage/default/moz-extension*`), les thèmes, les cookies et les identifiants chiffrés,
tout en excluant les verrous et fichiers liés à l'hôte (`.parentlock`, `lock`, `compatibility.ini`, etc.).
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from typing import Any, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

SQLITE_DBS = (
    "places.sqlite",
    "favicons.sqlite",
    "cookies.sqlite",
    "permissions.sqlite",
    "content-prefs.sqlite",
    "storage.sqlite",
    "storage-sync-v2.sqlite",
    "webappsstore.sqlite",
    "protections.sqlite",
    "formhistory.sqlite",
    "bounce-tracking-protection.sqlite",
    "chat-store.sqlite",
    "logins.db",
)

SENSITIVE_0600_FILES = {
    "cookies.sqlite",
    "logins.db",
    "places.sqlite",
    "key4.db",
    "cert9.db",
    "logins.json",
    "logins-backup.json",
    "prefs.js",
}

DIRECT_FILES = (
    "key4.db",
    "cert9.db",
    "pkcs11.txt",
    "logins.json",
    "logins-backup.json",
    "cert_override.txt",
    "zen-sessions.jsonlz4",
    "zen-live-folders.jsonlz4",
    "zen-integrations.jsonlz4",
    "zen-themes.json",
    "zen-urlbar-commands.json",
    "containers.json",
    "customKeys.json",
    "handlers.json",
    "search.json.mozlz4",
    "sessionCheckpoints.json",
    "xulstore.json",
    "prefs.js",
    "extension-preferences.json",
    "extension-settings.json",
)

DIRECT_DIRS = (
    "bookmarkbackups",
    "browser-extension-data",
    "extension-store",
    "extension-store-menus",
    "extension-store-userscripts",
)

EXCLUDED_NAMES = {
    ".parentlock",
    "lock",
    "compatibility.ini",
    "addonStartup.json.lz4",
    "extensions.json",
    "crashes",
    "datareporting",
    "minidumps",
}


def _safe_copy_file(src: Path, dst: Path, mode: Optional[int] = None) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_symlink() or dst.exists():
        dst.unlink()
    shutil.copy2(str(src), str(dst))
    if mode is not None:
        try:
            os.chmod(dst, mode)
        except OSError:
            pass


def _copy_tree_filtered(src_dir: Path, dst_dir: Path) -> int:
    count = 0
    if not src_dir.is_dir():
        return 0
    for item in src_dir.rglob("*"):
        rel = item.relative_to(src_dir)
        if any(part in EXCLUDED_NAMES or part.lower().startswith("cache") for part in rel.parts):
            continue
        if item.is_symlink():
            continue
        if item.is_file():
            _safe_copy_file(item, dst_dir / rel)
            count += 1
    return count


def _snapshot_sqlite_db(src_db: Path, dst_db: Path, mode: Optional[int] = None) -> bool:
    if not src_db.is_file():
        return False
    dst_db.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="pk_zen_sql_") as td:
        tmp_dir = Path(td)
        tmp_db = tmp_dir / src_db.name
        shutil.copy2(str(src_db), str(tmp_db))
        for suf in ("-wal", "-shm"):
            sidecar = Path(str(src_db) + suf)
            if sidecar.is_file():
                shutil.copy2(str(sidecar), str(tmp_dir / (src_db.name + suf)))

        tmp_out = tmp_dir / f"{src_db.name}.clean"
        src_conn: Optional[sqlite3.Connection] = None
        dst_conn: Optional[sqlite3.Connection] = None
        try:
            src_conn = sqlite3.connect(str(tmp_db), timeout=5.0)
            try:
                src_conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            except sqlite3.Error:
                pass
            dst_conn = sqlite3.connect(str(tmp_out), timeout=5.0)
            src_conn.backup(dst_conn)
            dst_conn.commit()
        finally:
            if dst_conn is not None:
                dst_conn.close()
            if src_conn is not None:
                src_conn.close()

        if dst_db.is_symlink() or dst_db.exists():
            dst_db.unlink()
        shutil.copy2(str(tmp_out), str(dst_db))
        if mode is not None:
            try:
                os.chmod(dst_db, mode)
            except OSError:
                pass
    return True


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def snapshot_zen_profile(src_dir: Path, dst_dir: Path) -> Dict[str, Any]:
    src = src_dir.resolve()
    dst = dst_dir.resolve()
    if not src.is_dir():
        raise FileNotFoundError(f"Profil Zen source introuvable : {src}")
    if src == dst:
        raise ValueError("Les répertoires source et destination doivent être distincts.")

    with tempfile.TemporaryDirectory(prefix="pk_zen_stage_") as stage_td:
        stage = Path(stage_td) / "profile"
        stage.mkdir(parents=True, exist_ok=True)
        files_count = 0
        sqlite_ok: List[str] = []

        # 1. Bases SQLite (WAL checkpoint + backup atomique)
        for db_name in SQLITE_DBS:
            src_db = src / db_name
            if not src_db.is_file():
                continue
            mode = 0o600 if db_name in SENSITIVE_0600_FILES else None
            if _snapshot_sqlite_db(src_db, stage / db_name, mode=mode):
                sqlite_ok.append(db_name)
                files_count += 1

        # 2. Crypto, logins, workspaces, thèmes, prefs & métadonnées extensions
        for rel_name in DIRECT_FILES:
            src_f = src / rel_name
            if src_f.is_file() and not src_f.is_symlink():
                mode = 0o600 if rel_name in SENSITIVE_0600_FILES else None
                _safe_copy_file(src_f, stage / rel_name, mode=mode)
                files_count += 1

        # 3. Dossiers directs (favoris, données extensions)
        for rel_d in DIRECT_DIRS:
            files_count += _copy_tree_filtered(src / rel_d, stage / rel_d)

        # 4. Thèmes Zen (`chrome/zen-themes/` + `chrome/zen-themes.css`)
        src_chrome = src / "chrome"
        if (src_chrome / "zen-themes.css").is_file():
            _safe_copy_file(src_chrome / "zen-themes.css", stage / "chrome" / "zen-themes.css")
            files_count += 1
        if (src_chrome / "zen-themes").is_dir():
            files_count += _copy_tree_filtered(src_chrome / "zen-themes", stage / "chrome" / "zen-themes")

        # 5. Sauvegardes Zen récentes (2 derniers fichiers seulement pour rester compact)
        zsb_src = src / "zen-sessions-backup"
        for zf in ("clean.jsonlz4", "recovery.baklz4"):
            cand = zsb_src / zf
            if cand.is_file():
                _safe_copy_file(cand, stage / "zen-sessions-backup" / zf)
                files_count += 1

        # 6. Onglets actifs (`sessionstore-backups/` + promotion vers `sessionstore.jsonlz4`)
        ssb_src = src / "sessionstore-backups"
        for sf in ("recovery.jsonlz4", "recovery.baklz4", "previous.jsonlz4"):
            cand = ssb_src / sf
            if cand.is_file():
                _safe_copy_file(cand, stage / "sessionstore-backups" / sf)
                files_count += 1

        live_ss = src / "sessionstore.jsonlz4"
        rec_ss = ssb_src / "recovery.jsonlz4"
        if rec_ss.is_file() and (not live_ss.is_file() or rec_ss.stat().st_mtime >= live_ss.stat().st_mtime):
            _safe_copy_file(rec_ss, stage / "sessionstore.jsonlz4")
            files_count += 1
        elif live_ss.is_file():
            _safe_copy_file(live_ss, stage / "sessionstore.jsonlz4")
            files_count += 1

        # 7. Extensions `.xpi`
        ext_src = src / "extensions"
        if ext_src.is_dir():
            for xpi in sorted(ext_src.glob("*.xpi")):
                if xpi.is_file() and not xpi.is_symlink():
                    _safe_copy_file(xpi, stage / "extensions" / xpi.name)
                    files_count += 1

        # 8. Données locales d'extensions (`storage/default/moz-extension*`, hors caches sites web)
        st_def = src / "storage" / "default"
        if st_def.is_dir():
            for entry in sorted(st_def.iterdir()):
                if entry.is_dir() and entry.name.startswith("moz-extension"):
                    files_count += _copy_tree_filtered(entry, stage / "storage" / "default" / entry.name)

        # 9. Vérification stricte qu'aucun fichier verrou / hôte n'est présent
        for bad in EXCLUDED_NAMES:
            bad_p = stage / bad
            if bad_p.is_dir():
                shutil.rmtree(bad_p, ignore_errors=True)
            elif bad_p.exists() or bad_p.is_symlink():
                bad_p.unlink()

        meta = {
            "source_name": src.name,
            "synced_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "files_count": files_count,
            "sqlite_checkpointed": sqlite_ok,
        }
        (stage / "sync_meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

        # Remplacement propre de dst
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(str(stage), str(dst), symlinks=False)

    return meta


def pack_archive_zst(src_dir: Path, archive_path: Path) -> Dict[str, Any]:
    archive = archive_path.resolve()
    archive.parent.mkdir(parents=True, exist_ok=True)
    tmp_arch = archive.with_suffix(archive.suffix + ".tmp")
    if tmp_arch.exists():
        tmp_arch.unlink()

    tar_proc = subprocess.Popen(
        ["tar", "-C", str(src_dir), "-cf", "-", "."],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert tar_proc.stdout is not None
    zstd_proc = subprocess.Popen(
        ["zstd", "-T0", "-3", "-q", "-f", "-o", str(tmp_arch)],
        stdin=tar_proc.stdout,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    tar_proc.stdout.close()
    _, zstd_err = zstd_proc.communicate()
    _, tar_err = tar_proc.communicate()
    if tar_proc.returncode != 0 or zstd_proc.returncode != 0:
        if tmp_arch.exists():
            tmp_arch.unlink()
        raise RuntimeError(
            f"Échec compression archive Zen (tar={tar_proc.returncode}, zstd={zstd_proc.returncode}): "
            f"{tar_err.decode(errors='replace')} {zstd_err.decode(errors='replace')}"
        )

    tmp_arch.replace(archive)
    digest = _sha256_file(archive)
    sha_file = archive.with_name(archive.name + ".sha256")
    sha_file.write_text(f"{digest}  {archive.name}\n", encoding="utf-8")
    return {
        "archive": str(archive),
        "size_bytes": archive.stat().st_size,
        "sha256": digest,
        "sha256_file": str(sha_file),
    }


def _self_test() -> int:
    with tempfile.TemporaryDirectory(prefix="pk_zen_sync_selftest_") as td:
        root = Path(td)
        src = root / "live_profile"
        dst = root / "snapshot"
        (src / "sessionstore-backups").mkdir(parents=True)
        (src / "chrome" / "zen-themes" / "demo").mkdir(parents=True)
        (src / "extensions").mkdir(parents=True)
        (src / "storage" / "default" / "moz-extension+++abc").mkdir(parents=True)
        (src / "storage" / "default" / "https+++example.com").mkdir(parents=True)

        # Base SQLite en mode WAL avec donnée encore dans -wal
        db_p = src / "places.sqlite"
        conn = sqlite3.connect(str(db_p))
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("CREATE TABLE moz_bookmarks (id INTEGER PRIMARY KEY, title TEXT);")
        conn.execute("INSERT INTO moz_bookmarks (id, title) VALUES (1, 'Project_K');")
        conn.commit()
        # Ne pas checkpointer ici pour tester le checkpoint à chaud

        (src / "key4.db").write_bytes(b"KEY4")
        (src / "prefs.js").write_text('user_pref("test.ok", true);\n', encoding="utf-8")
        (src / "zen-sessions.jsonlz4").write_bytes(b"ZEN_SESS")
        (src / "sessionstore-backups" / "recovery.jsonlz4").write_bytes(b"TABS_LIVE")
        (src / "chrome" / "zen-themes.css").write_text("/* css */", encoding="utf-8")
        (src / "chrome" / "zen-themes" / "demo" / "a.css").write_text("/* mod */", encoding="utf-8")
        (src / "extensions" / "uBlock0@raymondhill.net.xpi").write_bytes(b"XPI")
        (src / "storage" / "default" / "moz-extension+++abc" / "data.bin").write_bytes(b"EXT")
        (src / "storage" / "default" / "https+++example.com" / "cache.bin").write_bytes(b"SKIP")
        # Fichiers runtime interdits
        (src / ".parentlock").write_text("", encoding="utf-8")
        (src / "compatibility.ini").write_text("old", encoding="utf-8")
        (src / "extensions.json").write_text("{}", encoding="utf-8")
        os.symlink("127.0.1.1:+2", str(src / "lock"))

        try:
            meta = snapshot_zen_profile(src, dst)
        finally:
            conn.close()

        assert meta["files_count"] >= 8, meta
        assert "places.sqlite" in meta["sqlite_checkpointed"]
        # Vérifier que la ligne WAL est bien présente dans la copie
        chk = sqlite3.connect(str(dst / "places.sqlite"))
        try:
            row = chk.execute("SELECT title FROM moz_bookmarks WHERE id=1").fetchone()
        finally:
            chk.close()
        assert row == ("Project_K",), row
        assert (dst / "sessionstore.jsonlz4").read_bytes() == b"TABS_LIVE"
        assert (dst / "storage" / "default" / "moz-extension+++abc" / "data.bin").is_file()
        assert not (dst / "storage" / "default" / "https+++example.com").exists()
        for bad in (".parentlock", "lock", "compatibility.ini", "extensions.json"):
            assert not (dst / bad).exists() and not (dst / bad).is_symlink(), bad
        assert (dst / "sync_meta.json").is_file()

    print("SYNC-LIVE-PROFILE SELF-TEST OK")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Project_K — Snapshot à chaud du profil Zen Browser actif")
    parser.add_argument("--src", type=str, default=None, help="Répertoire du profil Zen source (auto-détecté si omis)")
    parser.add_argument(
        "--dst",
        type=str,
        default=str(PROJECT_ROOT / "zen-custom" / "user-profile"),
        help="Répertoire destination (défaut : zen-custom/user-profile)",
    )
    parser.add_argument("--archive", type=str, default=None, help="Créer aussi une archive .tar.zst (+ .sha256)")
    parser.add_argument("--self-test", action="store_true", help="Exécuter l'auto-test isolé")
    args = parser.parse_args()

    if args.self_test:
        return _self_test()

    if args.src:
        src_dir = Path(os.path.expanduser(args.src))
        kind = "explicit"
    else:
        from importlib import import_module
        install_zen = import_module("zen-custom.install_zen")
        src_dir, kind = install_zen.detect_target_profile(Path.home())

    dst_dir = Path(os.path.expanduser(args.dst))
    meta = snapshot_zen_profile(src_dir, dst_dir)
    result: Dict[str, Any] = {"status": "ok", "kind": kind, "src": str(src_dir), "dst": str(dst_dir), **meta}
    if args.archive:
        arch_info = pack_archive_zst(dst_dir, Path(os.path.expanduser(args.archive)))
        result["archive"] = arch_info
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
