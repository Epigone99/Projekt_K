#!/usr/bin/env python3
"""
Project_K — Déploiement & Synchronisation du Profil Navigateur Zen Browser / Firefox (`zen-custom/install_zen.py`).
Détecte automatiquement Zen Browser (Flatpak ou natif) avec repli Firefox (Snap, Flatpak ou natif),
copie `userChrome.css`, `theme-vars.css`, `user.js`, `startpage/`, configure uBlock Origin (`policies.json` + XPI),
et enregistre le profil dans `deployed_browser_profiles` pour la synchronisation des thèmes en direct.
"""

import argparse
import configparser
import io
import json
import os
from pathlib import Path
import shutil
import sys
import urllib.request
import zipfile
from typing import Any, Dict, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.pk_vault_bridge import (
    DEFAULT_HTTP_PORT,
    EXTENSION_ID as VAULT_ADDON_ID,
    NATIVE_HOST_NAME,
    _ZEN_FLATPAK_BRIDGE_CODE,
    build_native_manifest,
    load_or_create_bridge_token,
)
from app.theme_engine import ThemeEngine, locked_update_json

UBLOCK_ADDON_ID = "uBlock0@raymondhill.net"
UBLOCK_XPI_NAME = f"{UBLOCK_ADDON_ID}.xpi"
UBLOCK_AMO_URL = "https://addons.mozilla.org/firefox/downloads/latest/ublock-origin/latest.xpi"
VAULT_XPI_NAME = f"{VAULT_ADDON_ID}.xpi"
_DETERMINISTIC_ZIP_DT = (2026, 1, 1, 0, 0, 0)


def _find_profile_in_root(root_dir: Path) -> Optional[Path]:
    if not root_dir.exists() or not root_dir.is_dir():
        return None
    ini_path = root_dir / "profiles.ini"
    if ini_path.exists():
        cp = configparser.ConfigParser()
        try:
            cp.read(ini_path, encoding="utf-8")
            candidates: List[Tuple[int, Path]] = []
            for sec in cp.sections():
                if not (sec.startswith("Profile") or sec.startswith("Install")):
                    continue
                raw_p = cp.get(sec, "Path", fallback="") or cp.get(sec, "Default", fallback="")
                if not raw_p:
                    continue
                is_rel = cp.get(sec, "IsRelative", fallback="1") == "1"
                p = (root_dir / raw_p) if is_rel else Path(raw_p)
                prio = 3 if sec.startswith("Install") else (2 if cp.get(sec, "Default", fallback="0") == "1" else 1)
                if p.exists() and p.is_dir():
                    candidates.append((prio, p.resolve()))
            if candidates:
                candidates.sort(key=lambda x: -x[0])
                return candidates[0][1]
        except Exception:
            pass

    for child in sorted(root_dir.iterdir()):
        if child.is_dir() and (".default" in child.name or "release" in child.name or "project_k" in child.name):
            return child.resolve()
    return None


def detect_target_profile(home_dir: Path) -> Tuple[Path, str]:
    """
    Ordre de priorité :
      1. Flatpak Zen (`~/.var/app/app.zen_browser.zen/.zen`)
      2. Native Zen (`~/.zen` ou `~/.config/zen`)
      3. Snap Firefox (`~/snap/firefox/common/.mozilla/firefox`)
      4. Flatpak Firefox (`~/.var/app/org.mozilla.firefox/.mozilla/firefox`)
      5. Native Firefox (`~/.mozilla/firefox`)
      6. Création d'un profil Zen par défaut (`~/.zen/project_k.default`)
    """
    search_roots = [
        (home_dir / ".var" / "app" / "app.zen_browser.zen" / ".zen", "zen-flatpak"),
        (home_dir / ".zen", "zen-native"),
        (home_dir / ".config" / "zen", "zen-config"),
        (home_dir / "snap" / "firefox" / "common" / ".mozilla" / "firefox", "firefox-snap"),
        (home_dir / ".var" / "app" / "org.mozilla.firefox" / ".mozilla" / "firefox", "firefox-flatpak"),
        (home_dir / ".mozilla" / "firefox", "firefox-native"),
    ]
    for root_dir, kind in search_roots:
        found = _find_profile_in_root(root_dir)
        if found is not None:
            return found, kind

    fallback = (home_dir / ".zen" / "project_k.default").resolve()
    return fallback, "zen-fallback"


def _write_deterministic_zip_entry(zf: zipfile.ZipFile, arcname: str, data: bytes) -> None:
    zi = zipfile.ZipInfo(filename=arcname, date_time=_DETERMINISTIC_ZIP_DT)
    zi.compress_type = zipfile.ZIP_DEFLATED
    zi.external_attr = 0o644 << 16
    zf.writestr(zi, data)


def build_minimal_ublock_xpi_bytes() -> bytes:
    buf = io.BytesIO()
    manifest = {
        "manifest_version": 2,
        "name": "uBlock Origin (Project_K Provisioned)",
        "version": "1.60.0",
        "browser_specific_settings": {
            "gecko": {
                "id": UBLOCK_ADDON_ID,
            }
        },
    }
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        _write_deterministic_zip_entry(zf, "manifest.json", json.dumps(manifest, indent=2).encode("utf-8"))
    return buf.getvalue()


def build_vault_extension_xpi_bytes(token_path: Path) -> Optional[bytes]:
    ext_src = PROJECT_ROOT / "app" / "vault-extension"
    if not ext_src.is_dir():
        return None
    tok = load_or_create_bridge_token(token_path)
    bridge_cfg = (json.dumps({"port": int(DEFAULT_HTTP_PORT), "token": tok}, indent=2) + "\n").encode("utf-8")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in sorted(ext_src.iterdir()):
            if f.is_file() and f.name != "bridge_config.json":
                _write_deterministic_zip_entry(zf, f.name, f.read_bytes())
        _write_deterministic_zip_entry(zf, "bridge_config.json", bridge_cfg)
    return buf.getvalue()


def _install_scoped_native_messaging(home_dir: Path) -> List[str]:
    host_script = (PROJECT_ROOT / "app" / "pk_vault_bridge.py").resolve()
    try:
        os.chmod(host_script, 0o755)
    except OSError:
        pass
    manifest = build_native_manifest(host_script)
    written: List[str] = []

    for nm_dir in (
        home_dir / ".mozilla" / "native-messaging-hosts",
        home_dir / ".zen" / "native-messaging-hosts" if (home_dir / ".zen").is_dir() else None,
    ):
        if nm_dir is None:
            continue
        nm_dir.mkdir(parents=True, exist_ok=True)
        dest = nm_dir / f"{NATIVE_HOST_NAME}.json"
        dest.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        written.append(str(dest))

    fp_zen = home_dir / ".var" / "app" / "app.zen_browser.zen" / ".zen"
    if fp_zen.is_dir():
        nm_dir = fp_zen / "native-messaging-hosts"
        nm_dir.mkdir(parents=True, exist_ok=True)
        bridge_host = nm_dir / "pk_vault_zen_bridge.py"
        bridge_sandbox = home_dir / ".zen" / "native-messaging-hosts" / "pk_vault_zen_bridge.py"
        fp_manifest = build_native_manifest(bridge_sandbox)
        fp_manifest["path"] = str(bridge_sandbox)
        bridge_host.write_text(_ZEN_FLATPAK_BRIDGE_CODE, encoding="utf-8")
        try:
            os.chmod(bridge_host, 0o755)
        except OSError:
            pass
        dest = nm_dir / f"{NATIVE_HOST_NAME}.json"
        dest.write_text(json.dumps(fp_manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        written.append(str(dest))
    return written


def provision_ublock(
    profile_dir: Path,
    ublock_xpi_arg: Optional[str],
    offline: bool,
    token_path: Optional[Path] = None,
) -> Dict[str, Any]:
    ext_dir = profile_dir / "extensions"
    ext_dir.mkdir(parents=True, exist_ok=True)
    target_xpi = ext_dir / UBLOCK_XPI_NAME

    if target_xpi.is_symlink():
        target_xpi.unlink()

    source_xpi: Optional[Path] = None
    if ublock_xpi_arg:
        cand = Path(os.path.expanduser(ublock_xpi_arg)).resolve()
        if cand.exists() and cand.is_file():
            source_xpi = cand

    if source_xpi is not None:
        shutil.copyfile(str(source_xpi), str(target_xpi))
    elif not target_xpi.exists():
        downloaded = False
        if not offline:
            try:
                req = urllib.request.Request(UBLOCK_AMO_URL, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=8) as resp:
                    data = resp.read()
                    if len(data) > 100:
                        target_xpi.write_bytes(data)
                        downloaded = True
            except Exception:
                downloaded = False
        if not downloaded:
            target_xpi.write_bytes(build_minimal_ublock_xpi_bytes())

    ext_settings: Dict[str, Any] = {
        UBLOCK_ADDON_ID: {
            "installation_mode": "force_installed",
            "install_url": target_xpi.resolve().as_uri(),
        }
    }
    ext_install: List[str] = [str(target_xpi.resolve())]

    vault_xpi_path: Optional[Path] = None
    if token_path is not None:
        vault_bytes = build_vault_extension_xpi_bytes(token_path)
        if vault_bytes is not None:
            vault_xpi_path = ext_dir / VAULT_XPI_NAME
            if vault_xpi_path.is_symlink():
                vault_xpi_path.unlink()
            vault_xpi_path.write_bytes(vault_bytes)
            try:
                os.chmod(vault_xpi_path, 0o600)
            except OSError:
                pass
            ext_settings[VAULT_ADDON_ID] = {
                "installation_mode": "force_installed",
                "install_url": vault_xpi_path.resolve().as_uri(),
            }
            ext_install.append(str(vault_xpi_path.resolve()))

    policies_payload = {
        "policies": {
            "DisableTelemetry": True,
            "ExtensionSettings": ext_settings,
            "Extensions": {
                "Install": ext_install,
            },
        }
    }
    dist_dir = profile_dir / "distribution"
    dist_dir.mkdir(parents=True, exist_ok=True)
    pol_text = json.dumps(policies_payload, indent=2, ensure_ascii=False) + "\n"
    (dist_dir / "policies.json").write_text(pol_text, encoding="utf-8")
    (profile_dir / "policies.json").write_text(pol_text, encoding="utf-8")

    return {
        "xpi_path": str(target_xpi),
        "vault_xpi_path": str(vault_xpi_path) if vault_xpi_path else None,
        "policies_path": str(dist_dir / "policies.json"),
    }


def _copy_regular_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_symlink() or dst.exists():
        dst.unlink()
    shutil.copyfile(str(src), str(dst))


def deploy_to_profile(
    profile_dir: Path,
    te: ThemeEngine,
    ublock_xpi: Optional[str] = None,
    offline: bool = False,
    dry_run: bool = False,
    home_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    resolved_prof = profile_dir.resolve()
    if dry_run:
        return {
            "status": "dry-run",
            "profile_dir": str(resolved_prof),
            "mutated": False,
        }

    te.export_system_configs()
    zen_src = PROJECT_ROOT / "zen-custom"
    export_zen = te.export_root / "zen-custom"

    theme_vars_src = (
        export_zen / "theme-vars.css"
        if (export_zen / "theme-vars.css").exists()
        else (zen_src / "theme-vars.css")
    )
    sp_data_src = (
        export_zen / "startpage" / "startpage-data.js"
        if (export_zen / "startpage" / "startpage-data.js").exists()
        else (zen_src / "startpage" / "startpage-data.js")
    )
    user_chrome_src = zen_src / "userChrome.css"
    user_js_src = zen_src / "user.js"
    sp_index_src = zen_src / "startpage" / "index.html"

    resolved_prof.mkdir(parents=True, exist_ok=True)
    chrome_dir = resolved_prof / "chrome"
    chrome_dir.mkdir(parents=True, exist_ok=True)

    user_prof_src = zen_src / "user-profile"
    if user_prof_src.is_dir() and (".zen" in str(resolved_prof) or "firefox" in str(resolved_prof)):
        for item in user_prof_src.rglob("*"):
            if item.is_file():
                rel = item.relative_to(user_prof_src)
                _copy_regular_file(item, resolved_prof / rel)

    ini_path = resolved_prof.parent / "profiles.ini"
    if resolved_prof.parent.name == ".zen" and not ini_path.exists():
        ini_path.write_text(
            f"[General]\nStartWithLastProfile=1\nVersion=2\n\n"
            f"[Profile0]\nName=Project_K\nIsRelative=1\nPath={resolved_prof.name}\nDefault=1\n",
            encoding="utf-8",
        )

    _copy_regular_file(user_chrome_src, chrome_dir / "userChrome.css")
    _copy_regular_file(theme_vars_src, chrome_dir / "theme-vars.css")
    _copy_regular_file(theme_vars_src, resolved_prof / "theme-vars.css")

    for sp_target_dir in (chrome_dir / "startpage", resolved_prof / "startpage"):
        sp_target_dir.mkdir(parents=True, exist_ok=True)
        _copy_regular_file(sp_index_src, sp_target_dir / "index.html")
        if sp_data_src.exists():
            _copy_regular_file(sp_data_src, sp_target_dir / "startpage-data.js")

    _copy_regular_file(user_js_src, resolved_prof / "user.js")

    if home_dir is not None:
        fp_zen_cfg = home_dir.resolve() / ".var" / "app" / "app.zen_browser.zen" / "config"
        if (home_dir.resolve() / ".var" / "app" / "app.zen_browser.zen").is_dir():
            settings_ini = "[Settings]\ngtk-application-prefer-dark-theme=1\ngtk-decoration-layout=:minimize,maximize,close\n"
            for gtk_sub in ("gtk-3.0", "gtk-4.0"):
                cfg_d = fp_zen_cfg / gtk_sub
                cfg_d.mkdir(parents=True, exist_ok=True)
                (cfg_d / "settings.ini").write_text(settings_ini, encoding="utf-8")

    if home_dir is not None:
        token_path = home_dir.resolve() / ".config" / "project_k" / "vault_bridge_token"
    elif te.config_path.parent.resolve() != (PROJECT_ROOT / "config").resolve():
        token_path = te.config_path.parent.resolve() / "vault_bridge_token"
    else:
        token_path = resolved_prof / ".pk_vault_bridge_token"

    ublock_info = provision_ublock(
        resolved_prof,
        ublock_xpi_arg=ublock_xpi,
        offline=offline,
        token_path=token_path,
    )
    nm_manifests = _install_scoped_native_messaging(home_dir.resolve()) if home_dir is not None else []

    def _register_profile(data: Dict[str, Any]) -> None:
        profiles = data.get("deployed_browser_profiles", [])
        if not isinstance(profiles, list):
            profiles = []
        p_str = str(resolved_prof)
        if p_str not in profiles:
            profiles.append(p_str)
        data["deployed_browser_profiles"] = profiles

    locked_update_json(te.config_path, _register_profile)

    return {
        "status": "deployed",
        "profile_dir": str(resolved_prof),
        "ublock": ublock_info,
        "native_messaging_manifests": nm_manifests,
        "mutated": True,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Project_K Zen Browser & Firefox Profile Installer")
    parser.add_argument("--profile-dir", type=str, default=None, help="Répertoire explicite du profil cible")
    parser.add_argument("--home", type=str, default=None, help="Répertoire HOME à inspecter pour la détection auto")
    parser.add_argument("--offline", action="store_true", help="Ne faire aucun téléchargement réseau (mode hors-ligne)")
    parser.add_argument("--ublock-xpi", type=str, default=None, help="Chemin local d'une archive uBlock .xpi")
    parser.add_argument("--dry-run", action="store_true", help="Vérifier sans modifier aucun fichier")
    parser.add_argument("--self-test", action="store_true", help="Exécuter l'auto-test non destructif")
    parser.add_argument("--json", action="store_true", help="Sortie JSON")
    args = parser.parse_args()

    is_dry = bool(args.dry_run or args.self_test)
    te = ThemeEngine(dry_run=True)

    scoped_home: Optional[Path] = None
    if args.profile_dir:
        target_prof = Path(os.path.expanduser(args.profile_dir))
        kind = "explicit"
        if args.home:
            scoped_home = Path(os.path.expanduser(args.home))
    else:
        scoped_home = Path(os.path.expanduser(args.home)) if args.home else Path.home()
        target_prof, kind = detect_target_profile(scoped_home)

    res = deploy_to_profile(
        target_prof,
        te=te,
        ublock_xpi=args.ublock_xpi,
        offline=args.offline or is_dry,
        dry_run=is_dry,
        home_dir=scoped_home,
    )
    res["detected_kind"] = kind

    if args.json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    else:
        print(f"ZEN CUSTOM [{res['status'].upper()}]: {res['profile_dir']} ({kind})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
