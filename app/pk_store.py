#!/usr/bin/env python3
"""
Project_K — Chercheur & Installateur Intelligent d'Applications assisté par IA (`app/pk_store.py`).
- L'utilisateur tape simplement le nom d'une application (même absente des dépôts standards).
- L'IA (Gemini connecté / Ollama local / repli web) + l'index local identifient l'app et TOUTES ses voies d'installation
  (pacman, AUR yay/paru, apt, dnf, Flatpak, Snap, site officiel).
- Compare les voies et met automatiquement en avant le chemin conseillé avec mises à jour automatiques (`AUTO-UPDATE ✓`),
  tout en laissant le choix des méthodes alternatives.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import threading
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.ai_agent import ProjectKAIAgent  # noqa: E402
from app.pk_viewer import BaseMinimalViewerWindow  # noqa: E402
from app.storage_engine import StorageEngine  # noqa: E402
from app.theme_engine import ThemeEngine  # noqa: E402

OLLAMA_DEFAULT_URL = "http://127.0.0.1:11434"

APP_KNOWLEDGE_CATALOG: List[Dict[str, Any]] = [
    {"id": "zen-browser", "name": "Zen Browser", "cat": "INTERNET", "desc": "Navigateur rapide minimaliste basé sur Firefox", "keywords": "navigateur web internet browser zen firefox", "pacman": "", "aur": "zen-browser-bin", "apt": "", "dnf": "", "flatpak": "app.zen_browser.zen", "official_url": "https://zen-browser.app/download/", "bin": "zen-browser"},
    {"id": "firefox", "name": "Firefox", "cat": "INTERNET", "desc": "Navigateur web open source Mozilla", "keywords": "navigateur web internet mozilla firefox", "pacman": "firefox", "apt": "firefox", "dnf": "firefox", "flatpak": "org.mozilla.firefox", "bin": "firefox"},
    {"id": "chromium", "name": "Chromium", "cat": "INTERNET", "desc": "Navigateur web rapide compatible Chrome", "keywords": "navigateur web chrome chromium", "pacman": "chromium", "apt": "chromium", "dnf": "chromium", "flatpak": "org.chromium.Chromium", "bin": "chromium"},
    {"id": "brave", "name": "Brave Browser", "cat": "INTERNET", "desc": "Navigateur orienté vie privée avec bloqueur intégré", "keywords": "navigateur web brave privacy adblock", "pacman": "", "aur": "brave-bin", "apt": "brave-browser", "dnf": "brave-browser", "flatpak": "com.brave.Browser", "official_url": "https://brave.com/linux/", "bin": "brave"},
    {"id": "discord", "name": "Discord", "cat": "COMMUNAUTÉ", "desc": "Chat vocal, vidéo et serveurs communautaires", "keywords": "chat vocal appel message discord gaming", "pacman": "discord", "apt": "discord", "dnf": "discord", "flatpak": "com.discordapp.Discord", "official_url": "https://discord.com/download", "bin": "discord"},
    {"id": "telegram-desktop", "name": "Telegram", "cat": "COMMUNAUTÉ", "desc": "Messagerie rapide chiffrée multi-appareils", "keywords": "messagerie chat telegram message", "pacman": "telegram-desktop", "apt": "telegram-desktop", "dnf": "telegram-desktop", "flatpak": "org.telegram.desktop", "bin": "telegram-desktop"},
    {"id": "signal-desktop", "name": "Signal", "cat": "COMMUNAUTÉ", "desc": "Messagerie ultra-sécurisée et chiffrée de bout en bout", "keywords": "messagerie privee securite signal", "pacman": "signal-desktop", "apt": "signal-desktop", "dnf": "", "flatpak": "org.signal.Signal", "bin": "signal-desktop"},
    {"id": "thunderbird", "name": "Thunderbird", "cat": "COMMUNAUTÉ", "desc": "Client email complet, agenda et flux RSS", "keywords": "mail email courriel thunderbird", "pacman": "thunderbird", "apt": "thunderbird", "dnf": "thunderbird", "flatpak": "org.mozilla.Thunderbird", "bin": "thunderbird"},
    {"id": "steam", "name": "Steam", "cat": "GAMING", "desc": "Plateforme de jeux PC Valve + Proton", "keywords": "jeux gaming steam proton valve jouer", "pacman": "steam", "apt": "steam", "dnf": "steam", "flatpak": "com.valvesoftware.Steam", "bin": "steam"},
    {"id": "lutris", "name": "Lutris", "cat": "GAMING", "desc": "Lanceur de jeux universel (Wine, GOG, Epic)", "keywords": "jeux gaming wine epic gog lutris", "pacman": "lutris", "apt": "lutris", "dnf": "lutris", "flatpak": "net.lutris.Lutris", "bin": "lutris"},
    {"id": "heroic", "name": "Heroic Games Launcher", "cat": "GAMING", "desc": "Lanceur open source Epic Games, GOG et Amazon", "keywords": "jeux gaming epic gog heroic fortnite", "pacman": "", "aur": "heroic-games-launcher-bin", "apt": "", "dnf": "", "flatpak": "com.heroicgameslauncher.hgl", "bin": "heroic"},
    {"id": "prismlauncher", "name": "Prism Launcher", "cat": "GAMING", "desc": "Lanceur Minecraft léger avec gestion de mods", "keywords": "minecraft jeu mods gaming prism", "pacman": "prismlauncher", "apt": "", "dnf": "prismlauncher", "flatpak": "org.prismlauncher.PrismLauncher", "bin": "prismlauncher"},
    {"id": "mangohud", "name": "MangoHud", "cat": "GAMING", "desc": "Overlay FPS, température GPU/CPU en jeu", "keywords": "fps overlay gaming perf mangohud", "pacman": "mangohud", "apt": "mangohud", "dnf": "mangohud", "flatpak": "org.freedesktop.Platform.VulkanLayer.MangoHud", "bin": "mangohud"},
    {"id": "vlc", "name": "VLC Media Player", "cat": "MÉDIA", "desc": "Lecteur vidéo/audio universel lisant tous les formats", "keywords": "video film lecteur media vlc mp4 mkv", "pacman": "vlc", "apt": "vlc", "dnf": "vlc", "flatpak": "org.videolan.VLC", "bin": "vlc"},
    {"id": "mpv", "name": "mpv", "cat": "MÉDIA", "desc": "Lecteur vidéo minimaliste accéléré matériel", "keywords": "video lecteur leger mpv youtube", "pacman": "mpv", "apt": "mpv", "dnf": "mpv", "flatpak": "io.mpv.Mpv", "bin": "mpv"},
    {"id": "obs-studio", "name": "OBS Studio", "cat": "MÉDIA", "desc": "Enregistrement écran, capture vidéo et streaming live", "keywords": "enregistrer ecran capture video stream twitch obs", "pacman": "obs-studio", "apt": "obs-studio", "dnf": "obs-studio", "flatpak": "com.obsproject.Studio", "bin": "obs"},
    {"id": "kdenlive", "name": "Kdenlive", "cat": "CRÉATION", "desc": "Montage vidéo avancé multipiste (équivalent Premiere)", "keywords": "montage video editer film premiere clip kdenlive", "pacman": "kdenlive", "apt": "kdenlive", "dnf": "kdenlive", "flatpak": "org.kde.kdenlive", "bin": "kdenlive"},
    {"id": "audacity", "name": "Audacity", "cat": "CRÉATION", "desc": "Éditeur et enregistreur audio multipiste", "keywords": "audio son montage musique micro audacity", "pacman": "audacity", "apt": "audacity", "dnf": "audacity", "flatpak": "org.audacityteam.Audacity", "bin": "audacity"},
    {"id": "gimp", "name": "GIMP", "cat": "CRÉATION", "desc": "Retouche photo et édition d'images avancée (équivalent Photoshop)", "keywords": "photo retouche image dessin photoshop gimp", "pacman": "gimp", "apt": "gimp", "dnf": "gimp", "flatpak": "org.gimp.GIMP", "bin": "gimp"},
    {"id": "krita", "name": "Krita", "cat": "CRÉATION", "desc": "Peinture numérique et illustration professionnelle", "keywords": "dessin peinture illustration tablette krita", "pacman": "krita", "apt": "krita", "dnf": "krita", "flatpak": "org.kde.krita", "bin": "krita"},
    {"id": "inkscape", "name": "Inkscape", "cat": "CRÉATION", "desc": "Dessin vectoriel SVG et création de logos", "keywords": "vecteur svg logo design illustrator inkscape", "pacman": "inkscape", "apt": "inkscape", "dnf": "inkscape", "flatpak": "org.inkscape.Inkscape", "bin": "inkscape"},
    {"id": "blender", "name": "Blender", "cat": "CRÉATION", "desc": "Modélisation 3D, animation, rendu GPU et VFX", "keywords": "3d animation modelisation rendu blender", "pacman": "blender", "apt": "blender", "dnf": "blender", "flatpak": "org.blender.Blender", "bin": "blender"},
    {"id": "spotify", "name": "Spotify", "cat": "MÉDIA", "desc": "Streaming musique et podcasts", "keywords": "musique streaming chanson spotify audio", "pacman": "", "aur": "spotify", "apt": "spotify-client", "dnf": "", "flatpak": "com.spotify.Client", "snap": "spotify", "official_url": "https://www.spotify.com/download/linux/", "bin": "spotify"},
    {"id": "limusic", "name": "LiMusic", "cat": "MÉDIA", "desc": "Client desktop moderne de streaming audio / YouTube Music", "keywords": "musique audio streaming youtube music limusic", "pacman": "", "aur": "limusic-bin", "apt": "", "dnf": "", "flatpak": "", "official_url": "https://github.com/SimoHypers/limusic/releases", "bin": "limusic"},
    {"id": "neovim", "name": "Neovim", "cat": "DEV", "desc": "Éditeur de code ultra-rapide terminal & LSP", "keywords": "code editeur vim neovim ide programmation", "pacman": "neovim", "apt": "neovim", "dnf": "neovim", "flatpak": "io.neovim.nvim", "bin": "nvim"},
    {"id": "code", "name": "VS Code", "cat": "DEV", "desc": "Éditeur de code extensible Visual Studio Code", "keywords": "code editeur ide programmation vscode microsoft", "pacman": "code", "aur": "visual-studio-code-bin", "apt": "code", "dnf": "code", "flatpak": "com.visualstudio.code", "snap": "code", "official_url": "https://code.visualstudio.com/download", "bin": "code"},
    {"id": "cursor", "name": "Cursor AI IDE", "cat": "DEV", "desc": "Éditeur de code avec assistant IA intégré", "keywords": "code editeur ide ia cursor programmation", "pacman": "", "aur": "cursor-bin", "apt": "", "dnf": "", "flatpak": "", "official_url": "https://www.cursor.com/downloads", "bin": "cursor"},
    {"id": "godot", "name": "Godot Engine", "cat": "DEV", "desc": "Moteur de création de jeux vidéo 2D / 3D open source", "keywords": "jeu moteur 3d 2d gamedev godot", "pacman": "godot", "apt": "godot3", "dnf": "godot", "flatpak": "org.godotengine.Godot", "bin": "godot"},
    {"id": "docker", "name": "Docker", "cat": "DEV", "desc": "Conteneurs logiciels et isolation d'environnements", "keywords": "conteneur devops docker server vm", "pacman": "docker", "apt": "docker.io", "dnf": "docker", "flatpak": "", "bin": "docker"},
    {"id": "git", "name": "Git", "cat": "DEV", "desc": "Gestionnaire de versions distribué", "keywords": "code version depot github git", "pacman": "git", "apt": "git", "dnf": "git", "flatpak": "", "bin": "git"},
    {"id": "btop", "name": "btop++", "cat": "DEV", "desc": "Moniteur système terminal fluide CPU/RAM/GPU/Réseau", "keywords": "moniteur systeme htop cpu ram terminal perf btop", "pacman": "btop", "apt": "btop", "dnf": "btop", "flatpak": "", "bin": "btop"},
    {"id": "fastfetch", "name": "Fastfetch", "cat": "DEV", "desc": "Affiche les infos système et matériel dans le terminal", "keywords": "systeme info neofetch terminal spec fastfetch", "pacman": "fastfetch", "apt": "fastfetch", "dnf": "fastfetch", "flatpak": "", "bin": "fastfetch"},
    {"id": "libreoffice-fresh", "name": "LibreOffice", "cat": "BUREAU", "desc": "Suite bureautique complète (Writer, Calc, Impress)", "keywords": "bureautique word excel powerpoint pdf document libreoffice", "pacman": "libreoffice-fresh", "apt": "libreoffice", "dnf": "libreoffice", "flatpak": "org.libreoffice.LibreOffice", "bin": "libreoffice"},
    {"id": "obsidian", "name": "Obsidian", "cat": "BUREAU", "desc": "Base de connaissances Markdown en graphe local", "keywords": "notes markdown wiki organisation obsidian", "pacman": "obsidian", "apt": "", "dnf": "", "flatpak": "md.obsidian.Obsidian", "bin": "obsidian"},
    {"id": "xournalpp", "name": "Xournal++", "cat": "BUREAU", "desc": "Prise de notes manuscrites et annotation de PDF", "keywords": "pdf annoter stylet notes dessin cours xournal", "pacman": "xournalpp", "apt": "xournalpp", "dnf": "xournalpp", "flatpak": "com.github.xournalpp.xournalpp", "bin": "xournalpp"},
    {"id": "keepassxc", "name": "KeePassXC", "cat": "SÉCURITÉ", "desc": "Coffre-fort de mots de passe local (.kdbx)", "keywords": "mot de passe coffre securite keepass", "pacman": "keepassxc", "apt": "keepassxc", "dnf": "keepassxc", "flatpak": "org.keepassxc.KeePassXC", "bin": "keepassxc"},
    {"id": "bitwarden", "name": "Bitwarden", "cat": "SÉCURITÉ", "desc": "Gestionnaire de mots de passe synchronisé", "keywords": "mot de passe coffre securite bitwarden", "pacman": "bitwarden", "apt": "", "dnf": "", "flatpak": "com.bitwarden.desktop", "bin": "bitwarden"},
    {"id": "wireshark", "name": "Wireshark", "cat": "RÉSEAU & SÉCU", "desc": "Analyseur de paquets réseau et protocoles", "keywords": "reseau paquet analyse tcp securite wireshark", "pacman": "wireshark-qt", "apt": "wireshark", "dnf": "wireshark", "flatpak": "org.wireshark.Wireshark", "bin": "wireshark"},
    {"id": "nmap", "name": "Nmap", "cat": "RÉSEAU & SÉCU", "desc": "Scanner réseau, ports et découverte d'hôtes", "keywords": "reseau scan ports ip audit securite nmap", "pacman": "nmap", "apt": "nmap", "dnf": "nmap", "flatpak": "", "bin": "nmap"},
    {"id": "qbittorrent", "name": "qBittorrent", "cat": "INTERNET", "desc": "Client BitTorrent léger open source sans pub", "keywords": "torrent telechargement p2p qbittorrent", "pacman": "qbittorrent", "apt": "qbittorrent", "dnf": "qbittorrent", "flatpak": "org.qbittorrent.qBittorrent", "bin": "qbittorrent"},
    {"id": "gparted", "name": "GParted", "cat": "SYSTÈME", "desc": "Éditeur graphique de partitions disques et clés USB", "keywords": "disque partition usb formater ext4 fat32 gparted", "pacman": "gparted", "apt": "gparted", "dnf": "gparted", "flatpak": "", "bin": "gparted"},
    {"id": "timeshift", "name": "Timeshift", "cat": "SYSTÈME", "desc": "Instantanés et restauration système (BTRFS / RSYNC)", "keywords": "sauvegarde backup restauration systeme timeshift", "pacman": "timeshift", "apt": "timeshift", "dnf": "timeshift", "flatpak": "", "bin": "timeshift"},
    {"id": "flameshot", "name": "Flameshot", "cat": "SYSTÈME", "desc": "Capture d'écran avec annotations instantanées", "keywords": "capture ecran screenshot annoter flameshot", "pacman": "flameshot", "apt": "flameshot", "dnf": "flameshot", "flatpak": "org.flameshot.Flameshot", "bin": "flameshot"},
    {"id": "ollama", "name": "Ollama (IA Locale)", "cat": "IA LOCALE", "desc": "Moteur d'IA 100% locale hors-ligne (Llama3, Qwen, Mistral)", "keywords": "ia llm local intelligence artificielle chatgpt ollama", "pacman": "ollama", "apt": "", "dnf": "", "flatpak": "", "bin": "ollama"},
    {"id": "wine", "name": "Wine", "cat": "GAMING", "desc": "Couche de compatibilité pour lancer des apps/jeux Windows", "keywords": "windows exe programme compatibilite wine", "pacman": "wine", "apt": "wine", "dnf": "wine", "flatpak": "", "bin": "wine"},
    {"id": "nmap-zen", "name": "FileZilla", "cat": "INTERNET", "desc": "Client FTP / SFTP / FTPS graphique", "keywords": "ftp sftp transfert serveur fichier filezilla", "pacman": "filezilla", "apt": "filezilla", "dnf": "filezilla", "flatpak": "org.filezillaproject.Filezilla", "bin": "filezilla"},
    {"id": "calibre", "name": "Calibre", "cat": "BUREAU", "desc": "Gestionnaire et liseuse de livres numériques (EPUB, PDF)", "keywords": "livre ebook epub kindle liseuse calibre", "pacman": "calibre", "apt": "calibre", "dnf": "calibre", "flatpak": "com.calibre_ebook.calibre", "bin": "calibre"},
    {"id": "strawberry", "name": "Strawberry", "cat": "MÉDIA", "desc": "Lecteur audio audiophile FLAC/MP3 pour grande collection", "keywords": "musique audio flac mp3 bibliotheque lecteur strawberry", "pacman": "strawberry", "apt": "strawberry", "dnf": "strawberry", "flatpak": "org.strawberrymusicplayer.strawberry", "bin": "strawberry"},
]

STORE_CATEGORIES = ["TOUT", "INTERNET", "COMMUNAUTÉ", "GAMING", "MÉDIA", "CRÉATION", "DEV", "BUREAU", "SÉCURITÉ", "RÉSEAU & SÉCU", "SYSTÈME", "IA LOCALE"]


def detect_package_backends() -> Dict[str, Any]:
    """Détecte les gestionnaires de paquets disponibles sur n'importe quelle distribution Linux."""
    has_pacman = bool(shutil.which("pacman"))
    has_yay = bool(shutil.which("yay"))
    has_paru = bool(shutil.which("paru"))
    has_apt = bool(shutil.which("apt-get") or shutil.which("apt"))
    has_dnf = bool(shutil.which("dnf"))
    has_flatpak = bool(shutil.which("flatpak"))
    has_snap = bool(shutil.which("snap"))

    primary: Optional[str] = None
    for cand, ok in (
        ("yay", has_yay),
        ("paru", has_paru),
        ("pacman", has_pacman),
        ("apt", has_apt),
        ("dnf", has_dnf),
        ("flatpak", has_flatpak),
        ("snap", has_snap),
    ):
        if ok:
            primary = cand
            break

    return {
        "pacman": has_pacman,
        "yay": has_yay,
        "paru": has_paru,
        "apt": has_apt,
        "dnf": has_dnf,
        "flatpak": has_flatpak,
        "snap": has_snap,
        "primary": primary,
    }


def _ollama_models(base_url: str = OLLAMA_DEFAULT_URL, timeout: float = 0.6) -> List[str]:
    try:
        req = urllib.request.Request(f"{base_url.rstrip('/')}/api/tags")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8", errors="replace"))
        return [str(m.get("name", "")) for m in data.get("models", []) if m.get("name")]
    except Exception:
        return []


def _parse_ai_app_suggestions(raw_text: str) -> List[Dict[str, Any]]:
    """Extrait une liste d'apps depuis du JSON ou des lignes `Nom | paquet | description`."""
    results: List[Dict[str, Any]] = []
    txt = (raw_text or "").strip()
    if not txt:
        return results

    # 1. JSON array ou object
    m_arr = re.search(r"\[.*\]", txt, re.DOTALL)
    if m_arr:
        try:
            arr = json.loads(m_arr.group(0))
            if isinstance(arr, list):
                for item in arr[:6]:
                    if not isinstance(item, dict):
                        continue
                    pkg = str(item.get("package") or item.get("pkg") or item.get("name") or "").strip().lower()
                    pkg = re.sub(r"[^a-z0-9_.+-]", "", pkg)
                    if not pkg:
                        continue
                    results.append(
                        {
                            "id": pkg,
                            "name": str(item.get("name") or pkg).strip(),
                            "cat": "IA",
                            "desc": str(item.get("description") or item.get("desc") or "Application identifiée par l'IA").strip()[:140],
                            "pacman": str(item.get("pacman") or "").strip(),
                            "aur": str(item.get("aur") or "").strip(),
                            "apt": str(item.get("apt") or "").strip(),
                            "dnf": str(item.get("dnf") or "").strip(),
                            "flatpak": str(item.get("flatpak") or "").strip(),
                            "snap": str(item.get("snap") or "").strip(),
                            "official_url": str(item.get("official_url") or item.get("url") or "").strip(),
                            "ai_recommendation": str(item.get("recommended_reason") or "").strip(),
                            "bin": str(item.get("bin") or pkg).strip(),
                            "source": "ai",
                        }
                    )
                if results:
                    return results
        except Exception:
            pass

    # 2. Repli ligne par ligne `Nom | paquet | description`
    for line in txt.splitlines():
        if "|" in line:
            parts = [p.strip(" -*`\t") for p in line.split("|")]
            if len(parts) >= 2:
                pkg = re.sub(r"[^a-z0-9_.+-]", "", parts[1].lower())
                if pkg:
                    results.append(
                        {
                            "id": pkg,
                            "name": parts[0] or pkg,
                            "cat": "IA",
                            "desc": (parts[2] if len(parts) > 2 else "Recommandé par l'IA")[:120],
                            "pacman": pkg,
                            "apt": pkg,
                            "dnf": pkg,
                            "flatpak": "",
                            "bin": pkg,
                            "source": "ai",
                        }
                    )
    return results[:6]


def _pacman_pkg_exists(pkg: str) -> bool:
    clean = (pkg or "").strip()
    if not clean or not shutil.which("pacman") or os.environ.get("PROJECT_K_DRY_RUN") == "1":
        return False
    try:
        return subprocess.run(["pacman", "-Si", clean], capture_output=True, text=True, timeout=2.0).returncode == 0
    except Exception:
        return False


def _http_get_json(url: str, timeout: float = 4.0) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": "Project_K/1.0", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", errors="replace"))


def _http_post_json(url: str, body: Dict[str, Any], timeout: float = 4.0) -> Any:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"User-Agent": "Project_K/1.0", "Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", errors="replace"))


def _search_aur_rpc(query: str, timeout: float = 4.0) -> List[Dict[str, Any]]:
    q = re.sub(r"\s+", " ", (query or "").strip())
    if not q or len(q) < 2:
        return []
    q_low = q.lower()
    url = f"https://aur.archlinux.org/rpc/v5/search/{urllib.parse.quote(q)}"
    try:
        data = _http_get_json(url, timeout=timeout)
    except Exception:
        return []
    raw_results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(raw_results, list):
        return []

    def _aur_rank(r: Dict[str, Any]) -> tuple[int, int, str]:
        name = str(r.get("Name") or "").lower()
        exact = 0 if name in (q_low, f"{q_low}-bin", q_low.replace(" ", "-"), f"{q_low.replace(' ', '-')}-bin") else (
            1 if name.startswith(q_low.replace(" ", "")) else 2
        )
        votes = int(r.get("NumVotes") or 0)
        return (exact, -votes, name)

    sorted_res = sorted([r for r in raw_results if isinstance(r, dict) and r.get("Name")], key=_aur_rank)
    out: List[Dict[str, Any]] = []
    for r in sorted_res[:4]:
        pkg_name = str(r["Name"]).strip()
        base_bin = re.sub(r"(-bin|-git|-appimage)$", "", pkg_name)
        out.append(
            {
                "id": pkg_name,
                "name": pkg_name,
                "cat": "AUR",
                "desc": str(r.get("Description") or "Paquet communautaire AUR")[:140],
                "pacman": "",
                "aur": pkg_name,
                "apt": "",
                "dnf": "",
                "flatpak": "",
                "official_url": str(r.get("URL") or f"https://aur.archlinux.org/packages/{pkg_name}"),
                "bin": base_bin,
                "source": "aur_rpc",
            }
        )
    return out


def _search_flathub_api(query: str, timeout: float = 4.0) -> List[Dict[str, Any]]:
    q = (query or "").strip()
    if not q or len(q) < 2:
        return []
    try:
        data = _http_post_json("https://flathub.org/api/v2/search", {"query": q, "hits_per_page": 4}, timeout=timeout)
    except Exception:
        return []
    hits = data.get("hits") if isinstance(data, dict) else None
    if not isinstance(hits, list):
        return []
    out: List[Dict[str, Any]] = []
    for h in hits[:4]:
        if not isinstance(h, dict):
            continue
        app_id = str(h.get("app_id") or "").strip()
        if not app_id:
            continue
        name = str(h.get("name") or app_id).strip()
        slug = re.sub(r"[^a-z0-9_.+-]", "", name.lower().replace(" ", "-")) or app_id.lower()
        out.append(
            {
                "id": slug,
                "name": name,
                "cat": "FLATHUB",
                "desc": str(h.get("summary") or "Application sandboxée sur Flathub")[:140],
                "pacman": "",
                "aur": "",
                "apt": "",
                "dnf": "",
                "flatpak": app_id,
                "official_url": f"https://flathub.org/apps/{app_id}",
                "bin": slug,
                "source": "flathub",
            }
        )
    return out


def _search_github_releases(query: str, timeout: float = 4.5) -> List[Dict[str, Any]]:
    q = (query or "").strip()
    if not q or len(q) < 2:
        return []
    q_url = f"https://api.github.com/search/repositories?q={urllib.parse.quote(q)}+in:name&sort=stars&per_page=3"
    try:
        data = _http_get_json(q_url, timeout=timeout)
    except Exception:
        return []
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return []
    q_low = q.lower().replace(" ", "")
    out: List[Dict[str, Any]] = []
    for repo in items[:2]:
        if not isinstance(repo, dict):
            continue
        full_name = str(repo.get("full_name") or "").strip()
        r_name = str(repo.get("name") or "").strip()
        if not full_name or not r_name:
            continue
        if q_low not in r_name.lower().replace("-", "").replace("_", "") and int(repo.get("stargazers_count") or 0) < 20:
            continue
        appimage_url = ""
        try:
            rel = _http_get_json(f"https://api.github.com/repos/{full_name}/releases/latest", timeout=3.0)
            assets = rel.get("assets") if isinstance(rel, dict) else None
            if isinstance(assets, list):
                for ast in assets:
                    aname = str(ast.get("name") or "")
                    alow = aname.lower()
                    if alow.endswith(".appimage") and not any(bad in alow for bad in ("arm64", "aarch64")):
                        appimage_url = str(ast.get("browser_download_url") or "")
                        break
        except Exception:
            pass
        slug = re.sub(r"[^a-z0-9_.+-]", "", r_name.lower())
        out.append(
            {
                "id": slug,
                "name": r_name,
                "cat": "GITHUB RELEASES",
                "desc": str(repo.get("description") or f"Dépôt officiel GitHub {full_name}")[:140],
                "pacman": "",
                "aur": "",
                "apt": "",
                "dnf": "",
                "flatpak": "",
                "appimage_url": appimage_url,
                "official_url": str(repo.get("html_url") or f"https://github.com/{full_name}"),
                "bin": slug,
                "source": "github",
            }
        )
    return out


def _search_online_package_sources(query: str, backends: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Recherche multi-sources en parallèle (AUR RPC, Flathub, GitHub Releases)."""
    if os.environ.get("PROJECT_K_DRY_RUN") == "1":
        return []
    merged: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        f_aur = pool.submit(_search_aur_rpc, query)
        f_fh = pool.submit(_search_flathub_api, query)
        f_gh = pool.submit(_search_github_releases, query)
        for fut in (f_aur, f_fh, f_gh):
            try:
                res = fut.result(timeout=5.0)
                if res:
                    merged.extend(res)
            except Exception:
                pass
    return merged


def _query_ai_for_packages(
    query: str,
    backends: Dict[str, Any],
    use_network_ai: bool = True,
    recovery_context: str = "",
) -> tuple[str, List[Dict[str, Any]]]:
    if not use_network_ai or os.environ.get("PROJECT_K_DRY_RUN") == "1":
        return "local-engine", []

    os_hint = backends.get("primary") or "linux"
    extra_ctx = f"\nÉchec précédent constaté : {recovery_context}\nPropose les véritables noms de paquets alternatifs (AUR, Flatpak, GitHub)." if recovery_context else ""
    prompt = (
        f"L'utilisateur veut trouver et installer l'application : '{query}'.\n"
        f"Gestionnaire principal sur cette machine : {os_hint}.{extra_ctx}\n"
        "Identifie l'application exacte et TOUTES ses méthodes d'installation Linux (laisser vide si inexistant sur ce dépôt ; ne mets PAS un nom inventé dans pacman s'il est uniquement dans AUR ou Flatpak).\n"
        "Réponds UNIQUEMENT par un tableau JSON de 1 à 3 applications maximum au format exact :\n"
        '[{"name":"Nom exact","package":"nom-paquet","pacman":"paquet-arch-officiel-ou-vide","aur":"paquet-aur-ou-vide",'
        '"apt":"paquet-apt-ou-vide","dnf":"paquet-dnf-ou-vide","flatpak":"id.flathub.ou.vide","snap":"snap-ou-vide",'
        '"official_url":"https://site-officiel","recommended_reason":"Pourquoi privilégier une méthode auto-update","description":"Courte description en français"}]'
    )

    def _sanitize_ai_items(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        if backends.get("pacman") and shutil.which("pacman"):
            for it in items:
                pac = str(it.get("pacman") or "").strip()
                if pac and not _pacman_pkg_exists(pac):
                    if not it.get("aur"):
                        it["aur"] = pac
                    it["pacman"] = ""
        return items

    # Tier 1 : IA locale Ollama
    models = _ollama_models()
    if models:
        model = models[0]
        try:
            body = json.dumps({"model": model, "prompt": prompt, "stream": False}).encode("utf-8")
            req = urllib.request.Request(
                f"{OLLAMA_DEFAULT_URL}/api/generate",
                data=body,
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=10.0) as r:
                ans = json.loads(r.read().decode("utf-8", errors="replace")).get("response", "")
            parsed = _parse_ai_app_suggestions(ans)
            if parsed:
                return f"ollama:{model}", _sanitize_ai_items(parsed)
        except Exception:
            pass

    # Tier 2 : IA Cloud Project_K configurée (`agy` Google, Gemini API Key, Super_Swarm local)
    try:
        te = ThemeEngine(dry_run=True)
        se = StorageEngine(config_path=te.config_path)
        ag = ProjectKAIAgent(te, se)
        cfg = ag.get_ai_config()
        prov = str(cfg.get("provider") or "").lower()
        burl = str(cfg.get("openai_base_url") or "")
        ready = (
            bool(cfg.get("api_key"))
            or (prov == "agy" and ProjectKAIAgent.check_agy_status(timeout=1.5)[0])
            or (prov == "openai" and ("127.0.0.1" in burl or "localhost" in burl))
        )
        if ready:
            res = ag.process_prompt(prompt)
            parsed = _parse_ai_app_suggestions(str(res.get("reply", "")))
            if parsed:
                return f"cloud:{prov or 'ai'}", _sanitize_ai_items(parsed)
    except Exception:
        pass

    # Tier 3 : Repli IA universel sans clé (Pollinations)
    try:
        encoded = urllib.parse.quote(prompt)
        req = urllib.request.Request(
            f"https://text.pollinations.ai/{encoded}",
            headers={"User-Agent": "Project_K/1.0"},
        )
        with urllib.request.urlopen(req, timeout=5.0) as r:
            ans = r.read().decode("utf-8", errors="replace")
        parsed = _parse_ai_app_suggestions(ans)
        if parsed:
            return "cloud:pollinations", _sanitize_ai_items(parsed)
    except Exception:
        pass

    return "local-engine", []


def _search_native_packages(query: str, backends: Dict[str, Any], limit: int = 8) -> List[Dict[str, Any]]:
    q_clean = re.sub(r"[^a-zA-Z0-9_.+-]", " ", query).strip()
    if not q_clean:
        return []
    first_tok = q_clean.split()[0]
    found: List[Dict[str, Any]] = []
    primary = backends.get("primary")

    try:
        if primary in ("yay", "paru", "pacman"):
            tool = "pacman" if primary == "pacman" else primary
            p = subprocess.run([tool, "-Ss", first_tok], capture_output=True, text=True, timeout=4.0)
            lines = p.stdout.splitlines()
            i = 0
            while i < len(lines) and len(found) < limit:
                ln = lines[i]
                if not ln.startswith(" ") and "/" in ln:
                    repo_pkg = ln.split()[0]
                    pkg = repo_pkg.split("/", 1)[1]
                    desc = lines[i + 1].strip() if i + 1 < len(lines) else ""
                    found.append(
                        {
                            "id": pkg,
                            "name": pkg,
                            "cat": "DÉPÔT ARCH",
                            "desc": desc[:120] or f"Paquet Arch ({repo_pkg})",
                            "pacman": pkg if repo_pkg.startswith(("core/", "extra/", "multilib/")) else "",
                            "aur": pkg,
                            "apt": pkg,
                            "dnf": pkg,
                            "flatpak": "",
                            "bin": pkg,
                            "source": tool,
                        }
                    )
                    i += 2
                else:
                    i += 1
        elif primary == "apt" and shutil.which("apt-cache"):
            p = subprocess.run(["apt-cache", "search", first_tok], capture_output=True, text=True, timeout=4.0)
            for ln in p.stdout.splitlines()[:limit]:
                if " - " in ln:
                    pkg, desc = ln.split(" - ", 1)
                    pkg = pkg.strip()
                    found.append(
                        {
                            "id": pkg,
                            "name": pkg,
                            "cat": "DÉPÔT APT",
                            "desc": desc.strip()[:120],
                            "pacman": pkg,
                            "apt": pkg,
                            "dnf": pkg,
                            "flatpak": "",
                            "bin": pkg,
                            "source": "apt",
                        }
                    )
    except Exception:
        pass
    return found


def _norm_stem(raw_id: str) -> str:
    return re.sub(r"(-bin|-git|-appimage)$", "", (raw_id or "").strip().lower())


def _merge_app_items(base_list: List[Dict[str, Any]], extra_items: List[Dict[str, Any]], prepend: bool = False) -> List[Dict[str, Any]]:
    """Fusionne des résultats multi-sources en enrichissant les entrées partageant le même stem."""
    for raw_it in extra_items:
        it = dict(raw_it)
        iid = str(it.get("id") or "").lower()
        istem = _norm_stem(iid)
        match: Optional[Dict[str, Any]] = None
        for existing in base_list:
            eid = str(existing.get("id") or "").lower()
            if (iid and eid == iid) or (istem and _norm_stem(eid) == istem):
                match = existing
                break
        if match is not None:
            for k in ("pacman", "aur", "apt", "dnf", "flatpak", "snap", "appimage_url", "official_url", "ai_recommendation"):
                if not match.get(k) and it.get(k):
                    match[k] = it[k]
            if it.get("desc") and (len(str(it["desc"])) > len(str(match.get("desc", "")))) and match.get("source") == "direct":
                match["desc"] = it["desc"]
            continue
        if prepend:
            base_list.insert(0, it)
        else:
            base_list.append(it)
    return base_list


def resolve_app_query(
    query: str,
    use_network_ai: bool = True,
    backends: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Résout une requête utilisateur en liste d'apps installables sur cet OS."""
    bk = backends or detect_package_backends()
    q = (query or "").strip()
    q_low = q.lower()
    q_compact = q_low.replace(" ", "")
    tokens = [t for t in re.split(r"\s+", q_low) if len(t) >= 2]

    scored: List[tuple[int, Dict[str, Any]]] = []
    for item in APP_KNOWLEDGE_CATALOG:
        hay = f"{item['id']} {item['name']} {item['cat']} {item['desc']} {item.get('keywords', '')}".lower()
        if not q_low:
            scored.append((1, dict(item)))
            continue
        score = 0
        id_l = item["id"].lower()
        name_l = item["name"].lower()
        if q_low == id_l or q_low == name_l or q_compact == id_l.replace("-", "") or q_compact == name_l.replace(" ", ""):
            score += 100
        elif q_low in name_l or q_low in id_l or (len(q_compact) >= 3 and q_compact in name_l.replace(" ", "")):
            score += 60
        for tok in tokens:
            if tok in name_l or tok in id_l:
                score += 30
            elif tok in hay:
                score += 12
        if score > 0:
            scored.append((score, dict(item)))

    scored.sort(key=lambda x: (-x[0], x[1]["name"].lower()))
    merged: List[Dict[str, Any]] = [item for _, item in scored]

    ai_source = "catalog"
    if q_low:
        ai_src, ai_items = _query_ai_for_packages(q, bk, use_network_ai=use_network_ai)
        ai_source = ai_src
        _merge_app_items(merged, ai_items, prepend=True)

        # Sources en ligne réelles en parallèle (AUR RPC, Flathub, GitHub Releases)
        if use_network_ai and os.environ.get("PROJECT_K_DRY_RUN") != "1":
            online_items = _search_online_package_sources(q, bk)
            if not online_items and " " in q:
                online_items = _search_online_package_sources(q.replace(" ", ""), bk)
            _merge_app_items(merged, online_items, prepend=False)
            if ai_source == "local-engine" and online_items:
                ai_source = "online:aur/flathub/github"

        # Compléter par recherche native système si peu de résultats
        if len(merged) < 6 and os.environ.get("PROJECT_K_DRY_RUN") != "1":
            _merge_app_items(merged, _search_native_packages(q, bk, limit=6), prepend=False)

        # Fallback paquet direct si aucun match du tout (sans inventer un paquet pacman inexistant)
        if not merged:
            direct_pkg = re.sub(r"[^a-z0-9_.+-]", "", q_low.replace(" ", "-"))
            if direct_pkg:
                has_pac = _pacman_pkg_exists(direct_pkg) if use_network_ai else False
                merged.append(
                    {
                        "id": direct_pkg,
                        "name": q.strip(),
                        "cat": "PAQUET DIRECT",
                        "desc": f"Installer directement le paquet « {direct_pkg} » via {bk.get('primary') or 'paquet système'}",
                        "pacman": direct_pkg if has_pac else "",
                        "aur": direct_pkg,
                        "apt": direct_pkg,
                        "dnf": direct_pkg,
                        "flatpak": "",
                        "bin": direct_pkg,
                        "source": "direct",
                    }
                )

    return {"ai_source": ai_source, "backends": bk, "items": merged}


def recover_install_methods_with_ai(
    query: str,
    failed_cmd: List[str],
    error_output: str,
    backends: Dict[str, Any],
    use_network_ai: bool = True,
) -> Dict[str, Any]:
    """Relance l'IA + sources réelles après un échec d'installation pour trouver une voie fonctionnelle."""
    clean_q = (query or "").strip()
    err_tail = (error_output or "").strip()[-400:]
    ctx = f"commande=`{' '.join(failed_cmd)}`, sortie=`{err_tail}`"
    ai_src, ai_items = _query_ai_for_packages(
        clean_q,
        backends,
        use_network_ai=use_network_ai,
        recovery_context=ctx,
    )
    merged: List[Dict[str, Any]] = []
    _merge_app_items(merged, ai_items, prepend=False)

    if use_network_ai and os.environ.get("PROJECT_K_DRY_RUN") != "1":
        online_items = _search_online_package_sources(clean_q, backends)
        if not online_items and " " in clean_q:
            online_items = _search_online_package_sources(clean_q.replace(" ", ""), backends)
        _merge_app_items(merged, online_items, prepend=False)
        if ai_src == "local-engine" and online_items:
            ai_src = "recovery:aur/flathub/github"

    # Si l'app existe dans le catalogue sans le paquet défaillant, l'ajouter aussi (ex: Steam Flatpak)
    failed_str = " ".join(failed_cmd)
    for cat_it in APP_KNOWLEDGE_CATALOG:
        if clean_q.lower() in (cat_it["id"].lower(), cat_it["name"].lower()):
            alt = dict(cat_it)
            if "pacman" in failed_str and alt.get("pacman"):
                alt["pacman"] = ""
            _merge_app_items(merged, [alt], prepend=False)

    return {"ai_source": ai_src, "backends": backends, "items": merged, "recovered": True}


def _multilib_enabled(pacman_conf_text: str) -> bool:
    """Retourne True si une section `[multilib]` non commentée est active dans pacman.conf."""
    for ln in (pacman_conf_text or "").splitlines():
        if re.match(r"^\s*\[multilib\]\s*(#.*)?$", ln):
            return True
    return False


def _read_drm_vendors() -> List[str]:
    vendors: List[str] = []
    drm_root = Path("/sys/class/drm")
    if not drm_root.is_dir():
        return vendors
    try:
        for entry in sorted(drm_root.iterdir()):
            if not re.match(r"^card\d+$", entry.name):
                continue
            vp = entry / "device" / "vendor"
            if vp.is_file():
                vendors.append(vp.read_text(encoding="utf-8", errors="ignore").strip().lower())
    except OSError:
        pass
    return vendors


def detect_steam_arch_deps(
    env: Optional[Dict[str, str]] = None,
    drm_vendors: Optional[List[str]] = None,
) -> List[str]:
    """Dépendances Arch concrètes pour Steam (évite le choix interactif/cassé de fournisseur Vulkan)."""
    cur_env = env if env is not None else os.environ
    vendors = [v.strip().lower() for v in (drm_vendors if drm_vendors is not None else _read_drm_vendors()) if v]
    deps = ["ttf-liberation", "lib32-mesa", "vulkan-icd-loader", "lib32-vulkan-icd-loader"]
    virt_vendors = {"0x1af4", "0x1234", "0x15ad", "0x80ee"}

    if (
        cur_env.get("LIBGL_ALWAYS_SOFTWARE") == "1"
        or cur_env.get("WLR_RENDERER_ALLOW_SOFTWARE") == "1"
        or any(v in virt_vendors for v in vendors)
    ):
        deps.extend(["vulkan-swrast", "lib32-vulkan-swrast"])
    elif "0x1002" in vendors:
        deps.extend(["vulkan-radeon", "lib32-vulkan-radeon"])
    elif "0x8086" in vendors:
        deps.extend(["vulkan-intel", "lib32-vulkan-intel"])
    elif "0x10de" in vendors:
        if shutil.which("nvidia-smi"):
            deps.append("lib32-nvidia-utils")
        else:
            deps.extend(["vulkan-swrast", "lib32-vulkan-swrast"])
    else:
        deps.extend(["vulkan-swrast", "lib32-vulkan-swrast"])
    return deps


def _enable_multilib_cmd() -> List[str]:
    py_script = (
        "from pathlib import Path; import re; "
        "p = Path('/etc/pacman.conf'); "
        "lines = p.read_text(encoding='utf-8').splitlines(); "
        "out = []; in_ml = False; changed = False; "
        "\nfor ln in lines:\n"
        "    if re.match(r'^\\s*#\\s*\\[multilib\\]\\s*$', ln):\n"
        "        out.append('[multilib]'); in_ml = True; changed = True; continue\n"
        "    if in_ml and re.match(r'^\\s*#\\s*Include\\s*=', ln):\n"
        "        out.append(re.sub(r'^\\s*#\\s*', '', ln)); in_ml = False; changed = True; continue\n"
        "    if re.match(r'^\\s*\\[', ln):\n"
        "        in_ml = False\n"
        "    out.append(ln)\n"
        "if changed:\n"
        "    p.write_text('\\n'.join(out) + '\\n', encoding='utf-8')\n"
    )
    return _wrap_priv_cmd(["bash", "-c", f"python3 -c {shlex.quote(py_script)} && pacman -Sy --noconfirm"])


def _wrap_priv_cmd(cmd: List[str]) -> List[str]:
    if os.geteuid() == 0:
        return cmd
    try:
        if subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode == 0:
            return ["sudo", "-n", *cmd]
    except Exception:
        pass
    if shutil.which("pkexec") and (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return ["pkexec", *cmd]
    return ["sudo", *cmd]


def get_install_methods(
    item: Dict[str, Any],
    backends: Dict[str, Any],
    prefer_flatpak: bool = False,
) -> List[Dict[str, Any]]:
    """Construit et classe TOUTES les voies d'installation d'une application selon les auto-updates."""
    methods: List[Dict[str, Any]] = []
    pkg_pac = str(item.get("pacman") or "").strip()
    pkg_aur = str(item.get("aur") or "").strip()
    pkg_apt = str(item.get("apt") or "").strip()
    pkg_dnf = str(item.get("dnf") or "").strip()
    pkg_fp = str(item.get("flatpak") or "").strip()
    pkg_snap = str(item.get("snap") or (item.get("id") if item.get("source") == "direct" else "") or "").strip()
    appimage_url = str(item.get("appimage_url") or "").strip()
    official_url = str(item.get("official_url") or "").strip()

    if pkg_pac and backends.get("pacman"):
        methods.append(
            {
                "id": "pacman",
                "label": "Dépôt Officiel Arch (pacman)",
                "pkg": pkg_pac,
                "cmd": _wrap_priv_cmd(["pacman", "-S", "--noconfirm", "--needed", pkg_pac]),
                "auto_update": True,
                "update_badge": "AUTO-UPDATE ✓ (système)",
                "tier": 1,
                "available": True,
                "reason": "Dépôt officiel Arch vérifié : mises à jour automatiques avec le système (`pacman -Syu`).",
            }
        )

    if pkg_apt and backends.get("apt"):
        methods.append(
            {
                "id": "apt",
                "label": "Dépôt Officiel Debian/Ubuntu (apt)",
                "pkg": pkg_apt,
                "cmd": _wrap_priv_cmd(["apt-get", "install", "-y", pkg_apt]),
                "auto_update": True,
                "update_badge": "AUTO-UPDATE ✓ (système)",
                "tier": 1,
                "available": True,
                "reason": "Dépôt officiel système : mises à jour automatiques gérées avec `apt`.",
            }
        )

    if pkg_dnf and backends.get("dnf"):
        methods.append(
            {
                "id": "dnf",
                "label": "Dépôt Officiel Fedora (dnf)",
                "pkg": pkg_dnf,
                "cmd": _wrap_priv_cmd(["dnf", "install", "-y", pkg_dnf]),
                "auto_update": True,
                "update_badge": "AUTO-UPDATE ✓ (système)",
                "tier": 1,
                "available": True,
                "reason": "Dépôt officiel Fedora : mises à jour automatiques via `dnf`.",
            }
        )

    if pkg_aur and (backends.get("yay") or backends.get("paru")):
        aur_helper = "yay" if backends.get("yay") else "paru"
        methods.append(
            {
                "id": "aur",
                "label": f"AUR ({aur_helper})",
                "pkg": pkg_aur,
                "cmd": [aur_helper, "-S", "--noconfirm", "--needed", pkg_aur],
                "auto_update": True,
                "update_badge": f"AUTO-UPDATE ✓ ({aur_helper})",
                "tier": 2,
                "available": True,
                "reason": f"Paquet maintenu sur AUR : mis à jour automatiquement via `{aur_helper} -Syu`.",
            }
        )
    elif pkg_aur and backends.get("pacman"):
        safe_aur = re.sub(r"[^a-zA-Z0-9_.+-]", "", pkg_aur)
        if safe_aur:
            aur_script = (
                f"set -e; "
                f"for dep in git base-devel; do pacman -Qq $dep >/dev/null 2>&1 || sudo -n pacman -S --noconfirm --needed $dep; done; "
                f"tmpd=$(mktemp -d /tmp/pk_aur_{safe_aur}.XXXXXX); trap 'rm -rf \"$tmpd\"' EXIT; "
                f"git clone --depth 1 https://aur.archlinux.org/{safe_aur}.git \"$tmpd/pkg\" && cd \"$tmpd/pkg\" && makepkg -si --noconfirm"
            )
            methods.append(
                {
                    "id": "aur_makepkg",
                    "label": "AUR (makepkg)",
                    "pkg": safe_aur,
                    "cmd": ["bash", "-c", aur_script],
                    "auto_update": True,
                    "update_badge": "AUR / MAKEPKG ✓",
                    "tier": 2,
                    "available": True,
                    "reason": f"Compilation & installation directe du paquet AUR `{safe_aur}` via `makepkg`.",
                }
            )

    if pkg_fp and backends.get("flatpak"):
        methods.append(
            {
                "id": "flatpak",
                "label": "Flatpak (Flathub sandbox)",
                "pkg": pkg_fp,
                "cmd": ["flatpak", "install", "-y", "flathub", pkg_fp],
                "auto_update": True,
                "update_badge": "AUTO-UPDATE ✓ (Flathub)",
                "tier": 1 if prefer_flatpak else 2,
                "available": True,
                "reason": "Sandboxing universel + mises à jour automatiques directes depuis Flathub.",
            }
        )

    if pkg_snap and backends.get("snap"):
        methods.append(
            {
                "id": "snap",
                "label": "Snap Store (snapd)",
                "pkg": pkg_snap,
                "cmd": _wrap_priv_cmd(["snap", "install", pkg_snap]),
                "auto_update": True,
                "update_badge": "AUTO-UPDATE ✓ (en arrière-plan)",
                "tier": 3,
                "available": True,
                "reason": "Mises à jour automatiques silencieuses en arrière-plan via snapd.",
            }
        )

    if appimage_url:
        safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", str(item.get("id") or "app")).lower() or "app"
        disp_name = str(item.get("name") or safe_id).replace('"', "").replace("\n", " ")
        ai_script = (
            "set -e; mkdir -p ~/.local/bin ~/.local/share/applications; "
            f"out=~/.local/bin/{safe_id}.AppImage; "
            f"curl -fL --retry 3 {shlex.quote(appimage_url)} -o \"$out\" && chmod +x \"$out\"; "
            f"printf '[Desktop Entry]\\nType=Application\\nName={disp_name}\\nExec=%s\\nCategories=AudioVideo;Utility;\\n' \"$out\" > ~/.local/share/applications/{safe_id}.desktop; "
            "echo \"Installé dans $out\""
        )
        methods.append(
            {
                "id": "appimage",
                "label": "AppImage (GitHub Release)",
                "pkg": safe_id,
                "cmd": ["bash", "-c", ai_script],
                "auto_update": False,
                "update_badge": "PORTABLE / GITHUB",
                "tier": 3,
                "available": True,
                "reason": f"Télécharge l'AppImage officielle depuis GitHub et crée un raccourci dans ~/.local/bin/{safe_id}.AppImage.",
            }
        )

    # Alternative manuelle / site officiel (toujours signalée comme MÀJ manuelle si aucun dépôt auto-update)
    if official_url:
        methods.append(
            {
                "id": "official",
                "label": "Téléchargement officiel (AppImage / Archive)",
                "pkg": official_url,
                "cmd": None,
                "url": official_url,
                "auto_update": False,
                "update_badge": "MÀJ MANUELLE",
                "tier": 4,
                "available": True,
                "reason": "Installation directe depuis le site de l'éditeur (pas d'auto-update système unifié).",
            }
        )
    elif not methods:
        q_web = urllib.parse.quote(str(item.get("name") or item.get("id") or ""))
        methods.append(
            {
                "id": "official",
                "label": "Recherche / Téléchargement éditeur officiel",
                "pkg": str(item.get("id") or ""),
                "cmd": None,
                "url": f"https://flathub.org/apps/search?q={q_web}",
                "auto_update": False,
                "update_badge": "MÀJ MANUELLE / WEB",
                "tier": 5,
                "available": True,
                "reason": "Aucun dépôt auto-update natif trouvé sur ce système ; installation manuelle conseillée en secours.",
            }
        )

    methods.sort(key=lambda m: (0 if m["auto_update"] else 1, m["tier"]))
    if methods:
        best = methods[0]
        best["recommended"] = True
        if best["auto_update"]:
            best["reason"] = f"★ CONSEILLÉ (auto-update) : {best['reason']}"
        else:
            best["reason"] = f"★ OPTION DISPONIBLE : {best['reason']}"
        for alt in methods[1:]:
            alt["recommended"] = False
    return methods


def pick_install_command(item: Dict[str, Any], backends: Dict[str, Any], prefer_flatpak: bool = False) -> Optional[List[str]]:
    """Construit la commande d'installation recommandée adaptée à l'OS courant."""
    if prefer_flatpak and backends.get("flatpak") and item.get("flatpak"):
        return ["flatpak", "install", "-y", "flathub", str(item["flatpak"])]

    if backends.get("pacman"):
        pkg = item.get("pacman") or ""
        if pkg:
            return _wrap_priv_cmd(["pacman", "-S", "--noconfirm", "--needed", str(pkg)])
        aur = item.get("aur") or ""
        if aur and backends.get("yay"):
            return ["yay", "-S", "--noconfirm", "--needed", str(aur)]
        if aur and backends.get("paru"):
            return ["paru", "-S", "--noconfirm", "--needed", str(aur)]

    if backends.get("apt") and item.get("apt"):
        return _wrap_priv_cmd(["apt-get", "install", "-y", str(item["apt"])])
    if backends.get("dnf") and item.get("dnf"):
        return _wrap_priv_cmd(["dnf", "install", "-y", str(item["dnf"])])
    if backends.get("flatpak") and item.get("flatpak"):
        return ["flatpak", "install", "-y", "flathub", str(item["flatpak"])]
    if backends.get("snap") and item.get("id"):
        return _wrap_priv_cmd(["snap", "install", str(item["id"])])
    return None


def is_app_installed(item: Dict[str, Any]) -> bool:
    b = str(item.get("bin") or item.get("id") or "").strip()
    if b and shutil.which(b):
        return True
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", str(item.get("id") or "")).lower()
    if safe_id and (Path.home() / ".local" / "bin" / f"{safe_id}.AppImage").is_file():
        return True
    fp_id = str(item.get("flatpak") or "").strip()
    if fp_id and shutil.which("flatpak"):
        if subprocess.run(["flatpak", "info", fp_id], capture_output=True).returncode == 0:
            return True
    return False


def parse_install_progress(line: str) -> Optional[float]:
    """Extrait une progression [0.0..1.0] depuis la sortie pacman/flatpak/apt."""
    txt = str(line or "").strip()
    if not txt:
        return None
    m_frac = re.search(r"\((\d+)\s*/\s*(\d+)\)", txt)
    if m_frac:
        cur, tot = int(m_frac.group(1)), int(m_frac.group(2))
        if tot > 0 and 0 <= cur <= tot:
            return max(0.0, min(1.0, cur / float(tot)))
    m_pct = re.search(r"\b(\d{1,3})\s*%", txt)
    if m_pct:
        pct = int(m_pct.group(1))
        if 0 <= pct <= 100:
            return pct / 100.0
    return None


class StoreWindow(BaseMinimalViewerWindow):
    def __init__(self, theme_engine: Optional[ThemeEngine] = None, standalone: bool = True) -> None:
        super().__init__(
            Path("store"),
            "store",
            theme_engine=theme_engine,
            standalone=standalone,
            width=820,
            height=580,
        )
        self.lbl_title.set_text("Applications")
        self.set_title("Applications")
        self.backends = detect_package_backends()
        self._busy = False
        self._search_seq = 0
        self._build_ui()
        self.connect("map-event", lambda *_: (GLib.idle_add(lambda: (self.entry_q.grab_focus(), False)[1]), False)[1])
        self._render_empty_landing()

    def _on_base_key_press(self, _widget: Gtk.Widget, event: Gdk.EventKey) -> bool:
        keyname = Gdk.keyval_name(event.keyval) or ""
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        if keyname == "F11":
            self.toggle_fullscreen()
            return True
        if keyname in ("Return", "KP_Enter"):
            foc = self.get_focus()
            if not isinstance(foc, Gtk.Button) and self.entry_q.get_text().strip():
                self._run_search(self.entry_q.get_text())
                return True
        if keyname == "Escape" or (ctrl and keyname in ("q", "Q")):
            self.close_viewer()
            return True
        return False

    def _build_ui(self) -> None:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        root.set_border_width(12)
        self.body_box.pack_start(root, True, True, 0)

        # Barre supérieure IA + Recherche par nom d'application
        top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.entry_q = Gtk.Entry()
        self.entry_q.set_width_chars(12)
        self.entry_q.set_placeholder_text("Tape le nom d'une application (ex: zen browser, discord, cursor, spotify, blender)...")
        self.entry_q.get_style_context().add_class("pk-minimal-entry")
        self.entry_q.connect("activate", lambda *_: self._run_search(self.entry_q.get_text()))
        top_row.pack_start(self.entry_q, True, True, 0)

        btn_ask = Gtk.Button(label="◈ Trouver & Analyser")
        btn_ask.get_style_context().add_class("pk-tag-active")
        btn_ask.connect("clicked", lambda *_: self._run_search(self.entry_q.get_text()))
        top_row.pack_start(btn_ask, False, False, 0)

        self.chk_flatpak = Gtk.CheckButton(label="Privilégier Flatpak")
        self.chk_flatpak.set_sensitive(bool(self.backends.get("flatpak")))
        self.chk_flatpak.connect("toggled", lambda *_: self._run_search(self.entry_q.get_text()) if self.entry_q.get_text().strip() else None)
        top_row.pack_start(self.chk_flatpak, False, False, 2)
        root.pack_start(top_row, False, False, 0)

        # Bandeau statut IA & gestionnaires détectés
        ai_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        avail = [k for k in ("pacman", "yay", "paru", "apt", "dnf", "flatpak", "snap") if self.backends.get(k)]
        self.lbl_ai_info = Gtk.Label(
            label=f"Voies sur cet OS : {', '.join(avail) or 'web'} | Analyse IA prête",
            xalign=0,
        )
        self.lbl_ai_info.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_ai_info.get_style_context().add_class("pk-muted")
        ai_bar.pack_start(self.lbl_ai_info, True, True, 0)

        self.btn_ollama = Gtk.Button(label="⚡ IA Locale (Ollama)")
        self.btn_ollama.get_style_context().add_class("pk-tag")
        self.btn_ollama.connect("clicked", lambda *_: self._setup_local_ollama())
        ai_bar.pack_end(self.btn_ollama, False, False, 0)
        root.pack_start(ai_bar, False, False, 0)

        # Corps principal horizontal : résultats à gauche, journal + progression à droite
        body_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.results_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        sc.add(self.results_box)
        body_row.pack_start(sc, True, True, 0)

        # Panneau latéral droit : barre de progression simple + journal d'activité
        self.log_panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.log_panel.get_style_context().add_class("pk-settings-section")
        self.log_panel.set_size_request(248, -1)

        log_hdr = Gtk.Label(label="ACTIVITÉ", xalign=0)
        log_hdr.get_style_context().add_class("pk-section-title")
        self.log_panel.pack_start(log_hdr, False, False, 0)

        self.progress_bar = Gtk.ProgressBar()
        self.progress_bar.set_fraction(0.0)
        self.progress_bar.set_show_text(True)
        self.progress_bar.set_text("prêt")
        self.log_panel.pack_start(self.progress_bar, False, False, 0)

        self.log_buf = Gtk.TextBuffer()
        self.log_view = Gtk.TextView(buffer=self.log_buf)
        self.log_view.set_editable(False)
        self.log_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        log_sc = Gtk.ScrolledWindow()
        log_sc.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        log_sc.add(self.log_view)
        self.log_panel.pack_start(log_sc, True, True, 0)

        body_row.pack_end(self.log_panel, False, False, 0)
        root.pack_start(body_row, True, True, 0)

        self._refresh_ai_banner_async()

    def _refresh_ai_banner_async(self) -> None:
        avail = [k for k in ("pacman", "yay", "paru", "apt", "dnf", "flatpak", "snap") if self.backends.get(k)]
        avail_txt = ", ".join(avail) or "web"
        if os.environ.get("PROJECT_K_DRY_RUN") == "1":
            self.lbl_ai_info.set_text(f"Voies : {avail_txt} | IA prête")
            return

        def _w() -> None:
            models = _ollama_models(timeout=0.4)
            txt = (
                f"Voies : {avail_txt} | IA Locale ACTIVE : Ollama ({models[0]})"
                if models
                else f"Voies : {avail_txt} | IA : Gemini / Cloud / Local"
            )
            GLib.idle_add(lambda: (self.lbl_ai_info.set_text(txt), False)[1])

        threading.Thread(target=_w, daemon=True).start()

    def _set_progress(self, fraction: Optional[float], text: str = "") -> None:
        def _u() -> bool:
            if not hasattr(self, "progress_bar"):
                return False
            if fraction is None:
                self.progress_bar.pulse()
            else:
                self.progress_bar.set_fraction(max(0.0, min(1.0, float(fraction))))
            if text:
                self.progress_bar.set_text(text)
            return False

        GLib.idle_add(_u)

    def _append_log(self, msg: str) -> None:
        def _u() -> bool:
            end = self.log_buf.get_end_iter()
            self.log_buf.insert(end, msg.rstrip() + "\n")
            mark = self.log_buf.get_insert()
            self.log_buf.place_cursor(self.log_buf.get_end_iter())
            self.log_view.scroll_mark_onscreen(mark)
            return False

        GLib.idle_add(_u)

    def _render_empty_landing(self) -> None:
        for ch in self.results_box.get_children():
            self.results_box.remove(ch)

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        card.get_style_context().add_class("pk-settings-section")
        card.set_margin_top(24)

        lbl_t = Gtk.Label(label="◈ CHERCHEUR & CONSEILLER D'INSTALLATION IA", xalign=0)
        lbl_t.get_style_context().add_class("pk-accent")
        card.pack_start(lbl_t, False, False, 0)

        lbl_desc = Gtk.Label(
            label=(
                "Tape simplement le nom de l'application que tu cherches ci-dessus.\n"
                "L'IA identifie l'application, compare TOUTES les méthodes disponibles sur ta machine "
                "(dépôt officiel, AUR, Flatpak, Snap, site officiel) et te conseille celle qui garde "
                "l'application à jour automatiquement."
            ),
            xalign=0,
        )
        lbl_desc.set_line_wrap(True)
        lbl_desc.get_style_context().add_class("pk-muted")
        card.pack_start(lbl_desc, False, False, 0)

        ex_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        lbl_ex = Gtk.Label(label="Exemples :", xalign=0)
        lbl_ex.get_style_context().add_class("pk-muted")
        ex_row.pack_start(lbl_ex, False, False, 0)

        for ex in ("zen browser", "discord", "obsidian", "vscode", "blender"):
            b = Gtk.Button(label=ex)
            b.get_style_context().add_class("pk-tag")
            b.connect("clicked", lambda *_, q=ex: (self.entry_q.set_text(q), self._run_search(q)))
            ex_row.pack_start(b, False, False, 0)
        card.pack_start(ex_row, False, False, 4)

        self.results_box.pack_start(card, False, False, 0)
        self.lbl_status.set_text("prêt")
        self.results_box.show_all()

    def _run_search(self, q: str) -> None:
        clean_q = q.strip()
        if not clean_q:
            self._render_empty_landing()
            return

        self._search_seq += 1
        seq = self._search_seq

        # 1. Rendu INSTANTANÉ du catalogue local (ex: Steam, Discord, Zen...) sans jamais bloquer l'utilisateur
        instant_res = resolve_app_query(clean_q, use_network_ai=False, backends=self.backends)
        if instant_res.get("items"):
            self._render_results(instant_res)
            self.lbl_status.set_text(f"{len(instant_res['items'])} résultat(s) immédiats • enrichissement IA...")
        else:
            self.lbl_status.set_text("analyse IA & multi-dépôts...")
            for ch in self.results_box.get_children():
                self.results_box.remove(ch)
            loading_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            loading_card.get_style_context().add_class("pk-settings-section")
            lbl_wait = Gtk.Label(
                label=f"◈ Recherche & analyse IA pour « {clean_q} » (pacman, AUR, Flathub, GitHub)...",
                xalign=0,
            )
            lbl_wait.set_line_wrap(True)
            lbl_wait.get_style_context().add_class("pk-accent")
            loading_card.pack_start(lbl_wait, False, False, 4)
            self.results_box.pack_start(loading_card, False, False, 0)
            self.results_box.show_all()

        def _bg() -> None:
            res = resolve_app_query(clean_q, use_network_ai=True, backends=self.backends)

            def _apply() -> bool:
                if seq == self._search_seq:
                    if res.get("items"):
                        self._render_results(res)
                    elif not instant_res.get("items"):
                        self._render_results(res)
                return False

            GLib.idle_add(_apply)

        threading.Thread(target=_bg, daemon=True).start()

    def _render_results(self, res: Dict[str, Any]) -> None:
        for ch in self.results_box.get_children():
            self.results_box.remove(ch)

        items = res.get("items", [])
        ai_src = res.get("ai_source", "local")
        self.lbl_status.set_text(f"{len(items)} résultat(s) • moteur {ai_src}")

        prefer_fp = bool(self.chk_flatpak.get_active())
        for item in items[:8]:
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            card.get_style_context().add_class("pk-settings-section")

            # En-tête de l'app identifiée
            hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            lbl_n = Gtk.Label(label=f"{item['name']}   [{item.get('cat', 'APP')}]", xalign=0)
            lbl_n.get_style_context().add_class("pk-accent")
            hdr.pack_start(lbl_n, True, True, 0)

            installed = is_app_installed(item) if os.environ.get("PROJECT_K_DRY_RUN") != "1" else False
            if installed:
                b_run = Gtk.Button(label="✓ Installée • ▶ Lancer")
                b_run.get_style_context().add_class("pk-tag-active")
                bin_name = str(item.get("bin") or item["id"])
                safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", str(item.get("id") or "")).lower()
                appimg = Path.home() / ".local" / "bin" / f"{safe_id}.AppImage"
                launch_target = bin_name if shutil.which(bin_name) else (str(appimg) if appimg.is_file() else bin_name)
                b_run.connect("clicked", lambda *_, bn=launch_target: subprocess.Popen([bn], start_new_session=True))
                hdr.pack_end(b_run, False, False, 0)
            card.pack_start(hdr, False, False, 0)

            lbl_d = Gtk.Label(label=item.get("desc", ""), xalign=0)
            lbl_d.set_line_wrap(True)
            lbl_d.get_style_context().add_class("pk-muted")
            card.pack_start(lbl_d, False, False, 0)

            if item.get("ai_recommendation"):
                lbl_ai_adv = Gtk.Label(label=f"Conseil IA : {item['ai_recommendation']}", xalign=0)
                lbl_ai_adv.set_line_wrap(True)
                lbl_ai_adv.get_style_context().add_class("pk-accent")
                card.pack_start(lbl_ai_adv, False, False, 0)

            # Liste comparée des méthodes d'installation (Auto-Update d'abord)
            methods = get_install_methods(item, self.backends, prefer_flatpak=prefer_fp)
            for m in methods:
                mrow = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                mrow.get_style_context().add_class("pk-row-dir")

                minfo = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
                tag_txt = "★ CONSEILLÉ" if m.get("recommended") else "ALTERNATIVE"
                lbl_m = Gtk.Label(
                    label=f"{tag_txt} • {m['label']}  [{m['update_badge']}]",
                    xalign=0,
                )
                lbl_m.get_style_context().add_class("pk-accent" if m.get("recommended") else "pk-muted")
                minfo.pack_start(lbl_m, False, False, 0)

                cmd = m.get("cmd")
                detail_txt = f"{m['reason']}\n$ {' '.join(cmd)}" if cmd else f"{m['reason']}\n{m.get('url', '')}"
                lbl_sub = Gtk.Label(label=detail_txt, xalign=0)
                lbl_sub.set_line_wrap(True)
                lbl_sub.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
                lbl_sub.get_style_context().add_class("pk-muted")
                minfo.pack_start(lbl_sub, False, False, 0)
                mrow.pack_start(minfo, True, True, 4)

                if cmd:
                    b_go = Gtk.Button(label="⬇ Installer" if not installed else "↻ Réinstaller")
                    b_go.get_style_context().add_class("pk-tag-active" if m.get("recommended") else "pk-tag")
                    b_go.set_sensitive(not self._busy)
                    b_go.set_tooltip_text(" ".join(cmd))
                    b_go.connect("clicked", lambda *_, it=item, c=cmd: self._install_item(it, c))
                    mrow.pack_end(b_go, False, False, 0)
                elif m.get("url"):
                    b_url = Gtk.Button(label="↗ Ouvrir le site")
                    b_url.get_style_context().add_class("pk-tag")
                    b_url.connect("clicked", lambda *_, u=m["url"]: subprocess.Popen(["xdg-open", u], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
                    mrow.pack_end(b_url, False, False, 0)

                card.pack_start(mrow, False, False, 0)

            self.results_box.pack_start(card, False, False, 0)

        self.results_box.show_all()

    def _preflight_install_cmd(
        self,
        run_cmd: List[str],
        exec_fn: Optional[Callable[[List[str]], int]] = None,
    ) -> List[str]:
        """Prépare Arch [multilib] / synchro (-Sy) / dépendances Steam ou Flatpak --user sans ambiguïté."""
        out_cmd = list(run_cmd)

        def _run_preflight(pcmd: List[str], timeout_s: int = 180) -> int:
            if exec_fn is not None:
                return exec_fn(pcmd)
            return subprocess.run(pcmd, capture_output=True, text=True, timeout=timeout_s).returncode

        if "pacman" in out_cmd and shutil.which("pacman"):
            pkg = out_cmd[-1]
            is_target = bool(pkg and not pkg.startswith("-"))
            if is_target and (pkg == "steam" or not _pacman_pkg_exists(pkg)):
                conf_txt = ""
                try:
                    conf_txt = Path("/etc/pacman.conf").read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    pass
                if conf_txt and not _multilib_enabled(conf_txt):
                    self._append_log("◈ Activation automatique du dépôt [multilib] + mise à jour des bases pacman (-Sy)...")
                    _run_preflight(_enable_multilib_cmd())
                elif not _pacman_pkg_exists(pkg):
                    self._append_log("◈ Synchronisation des dépôts pacman (-Sy)...")
                    _run_preflight(_wrap_priv_cmd(["pacman", "-Sy", "--noconfirm"]))

            if is_target and pkg == "steam":
                steam_deps = detect_steam_arch_deps()
                self._append_log(f"◈ Préparation des bibliothèques Steam/Vulkan : {', '.join(steam_deps)}")
                new_cmd: List[str] = []
                for tok in out_cmd[:-1]:
                    new_cmd.append(tok)
                for dep in steam_deps:
                    if dep not in new_cmd and dep != "steam":
                        new_cmd.append(dep)
                new_cmd.append("steam")
                out_cmd = new_cmd

        if len(out_cmd) >= 4 and out_cmd[0] == "flatpak" and out_cmd[1] == "install" and shutil.which("flatpak"):
            user_rems = subprocess.run(["flatpak", "remotes", "--user", "--columns=name"], capture_output=True, text=True, timeout=4)
            sys_rems = subprocess.run(["flatpak", "remotes", "--system", "--columns=name"], capture_output=True, text=True, timeout=4)
            has_user_fh = "flathub" in (user_rems.stdout or "").lower().splitlines()
            has_sys_fh = "flathub" in (sys_rems.stdout or "").lower().splitlines()

            if not has_user_fh:
                user_repo = Path.home() / ".local" / "share" / "flatpak" / "repo"
                if user_repo.is_dir() and not (user_repo / "objects").is_dir():
                    shutil.rmtree(user_repo, ignore_errors=True)
                self._append_log("◈ Configuration automatique du dépôt Flathub (--user)...")
                r_usr = subprocess.run(
                    ["flatpak", "remote-add", "--user", "--if-not-exists", "flathub", "https://dl.flathub.org/repo/flathub.flatpakrepo"],
                    capture_output=True,
                    text=True,
                    timeout=20,
                )
                has_user_fh = r_usr.returncode == 0
                if not has_user_fh and not has_sys_fh:
                    r_sys = subprocess.run(
                        _wrap_priv_cmd(["flatpak", "remote-add", "--system", "--if-not-exists", "flathub", "https://dl.flathub.org/repo/flathub.flatpakrepo"]),
                        capture_output=True,
                        text=True,
                        timeout=20,
                    )
                    has_sys_fh = r_sys.returncode == 0

            tail = [a for a in out_cmd[2:] if a not in ("--user", "--system", "--noninteractive")]
            if has_user_fh or not has_sys_fh:
                # Évite l'invite interactive "Remote flathub found in multiple installations: 1) system 2) user" et polkit
                out_cmd = ["flatpak", "install", "--user", "--noninteractive", *tail]
            else:
                out_cmd = ["flatpak", "install", "--system", "--noninteractive", *tail]
        return out_cmd

    def _install_item(self, item: Dict[str, Any], cmd: List[str]) -> None:
        if self._busy:
            return
        self._busy = True
        orig_query = self.entry_q.get_text().strip() or str(item.get("name") or item.get("id") or "")
        self.lbl_status.set_text(f"installation {item['name']}...")
        self._set_progress(0.05, "préparation...")
        self._append_log(f"$ {' '.join(cmd)}")

        def _exec_stream(c: List[str], out_lines: List[str]) -> int:
            proc = subprocess.Popen(
                c,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            # Valide automatiquement les sélections par défaut éventuelles
            if proc.stdin is not None:
                try:
                    proc.stdin.write("\n\n\n\n")
                    proc.stdin.flush()
                    proc.stdin.close()
                except Exception:
                    pass
            assert proc.stdout is not None
            for line in proc.stdout:
                clean_ln = line.rstrip()
                out_lines.append(clean_ln)
                self._append_log(clean_ln)
                prog = parse_install_progress(clean_ln)
                if prog is not None:
                    self._set_progress(prog, f"{int(round(prog * 100))}%")
            return proc.wait()

        def _bg() -> None:
            recovered: Optional[Dict[str, Any]] = None
            rc = 1
            log_lines: List[str] = []
            try:
                eff_cmd = self._preflight_install_cmd(cmd, exec_fn=lambda pc: _exec_stream(pc, log_lines))
                if eff_cmd != cmd:
                    self._append_log(f"$ {' '.join(eff_cmd)}")
                rc = _exec_stream(eff_cmd, log_lines)
                joined = "\n".join(log_lines).lower()
                is_arch_cmd = ("pacman" in eff_cmd) or any("makepkg" in str(a) for a in eff_cmd)
                if rc != 0 and is_arch_cmd and shutil.which("pacman") and any(
                    tok in joined for tok in ("pgp signature", "unknown trust", "invalid or corrupted package")
                ):
                    self._append_log("◈ Réparation du trousseau Arch (`archlinux-keyring`) puis nouvelle tentative...")
                    if _exec_stream(_wrap_priv_cmd(["pacman", "-Sy", "--noconfirm", "archlinux-keyring"]), log_lines) == 0:
                        rc = _exec_stream(eff_cmd, log_lines)
                        joined = "\n".join(log_lines).lower()

                if rc != 0 and is_arch_cmd and shutil.which("pacman") and any(
                    tok in joined
                    for tok in (
                        "breaks dependency",
                        "could not satisfy dependencies",
                        "failed retrieving file",
                        "target not found",
                        "404",
                    )
                ):
                    self._append_log("◈ Mise à jour système Arch (`pacman -Syu`) puis nouvelle tentative...")
                    if _exec_stream(_wrap_priv_cmd(["pacman", "-Syu", "--noconfirm"]), log_lines) == 0:
                        rc = _exec_stream(eff_cmd, log_lines)

                if rc == 0:
                    msg = f"✓ {item['name']} installé !"
                else:
                    err_hint = next(
                        (ln.strip() for ln in reversed(log_lines) if ln.strip() and ("error" in ln.lower() or "erreur" in ln.lower() or "failed" in ln.lower() or "introuvable" in ln.lower())),
                        next((ln.strip() for ln in reversed(log_lines) if ln.strip()), ""),
                    )
                    msg = f"Erreur ({rc}) : {err_hint[:56]}" if err_hint else f"Erreur (code {rc})"
                if rc != 0 and orig_query:
                    self._append_log(f"⚠ Échec (code {rc}) — relance automatique IA & dépôts (AUR, Flathub, GitHub)...")
                    recovered = recover_install_methods_with_ai(
                        orig_query,
                        eff_cmd,
                        "\n".join(log_lines[-20:]),
                        self.backends,
                        use_network_ai=True,
                    )
            except Exception as exc:
                msg = f"Erreur : {exc}"

            def _done() -> bool:
                self._busy = False
                if rc == 0:
                    self._set_progress(1.0, "terminé")
                    self.lbl_status.set_text(msg)
                    self._run_search(self.entry_q.get_text())
                elif recovered and recovered.get("items"):
                    self._set_progress(0.0, "alternative prête")
                    self._render_results(recovered)
                    self.lbl_status.set_text(msg if "Erreur (" in msg else "⚠ Alternatives trouvées par l'IA & dépôts")
                else:
                    self._set_progress(0.0, "échec")
                    self.lbl_status.set_text(msg)
                return False

            GLib.idle_add(_done)

        threading.Thread(target=_bg, daemon=True).start()

    def _setup_local_ollama(self) -> None:
        if self._busy:
            return
        cmd = [
            "bash",
            "-c",
            (
                "if ! command -v ollama >/dev/null 2>&1; then "
                "if command -v pacman >/dev/null 2>&1; then sudo pacman -S --noconfirm --needed ollama; "
                "else curl -fsSL https://ollama.com/install.sh | sh; fi; fi; "
                "pgrep -x ollama >/dev/null 2>&1 || (nohup ollama serve >/tmp/ollama.log 2>&1 & sleep 2); "
                "ollama pull qwen2.5:1.5b"
            ),
        ]
        self._install_item({"name": "IA Locale Ollama + Qwen2.5 1.5B"}, cmd)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Project_K — Store d'applications IA universel")
    parser.add_argument("--check", "--self-test", dest="self_test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        os.environ["PROJECT_K_DRY_RUN"] = "1"
        res = resolve_app_query("montage video", use_network_ai=False)
        assert any(it["id"] == "kdenlive" for it in res["items"]), res
        zen_res = resolve_app_query("zen browser", use_network_ai=False)
        methods = get_install_methods(zen_res["items"][0], {"pacman": True, "yay": True, "paru": False, "apt": False, "dnf": False, "flatpak": True, "snap": False})
        assert any(m["recommended"] and m["auto_update"] for m in methods), methods
        print(f"STORE SELF-TEST OK ({len(APP_KNOWLEDGE_CATALOG)} apps)")
        return 0
    win = StoreWindow(standalone=True)
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
