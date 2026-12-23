#!/usr/bin/env python3
"""
Project_K — Module Vocal Natif (`app/pk_voice.py`).
Capture micro basse latence (pw-record / parecord / arecord / ffmpeg),
détection de silence (VAD RMS pur Python), transcription multi-moteurs
(Vosk FR hors-ligne, Whisper local, Gemini audio, OpenAI/Super_Swarm, ou CLI `agy`),
et synthèse vocale neuronale streaming hybride :
  1. Edge-TTS MultilingualNeural (streaming direct, 0 Mo modèle en RAM)
  2. Gemini Native TTS / OpenAI compatible `/v1/audio/speech` (API Studio)
  3. Kokoro-82M ONNX / Piper VITS ONNX (hors-ligne neuronal, 0 % CPU au repos)
  4. eSpeak-NG / spd-say (secours ultime uniquement)
"""

from __future__ import annotations

import array
import base64
from concurrent.futures import ThreadPoolExecutor
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
import wave
import zipfile
from typing import Any, Callable, Dict, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

SAMPLE_RATE = 16000
CHANNELS = 1
SAMPLE_WIDTH = 2
CHUNK_BYTES = 1280  # ~40 ms @ 16 kHz mono s16le

VOSK_FR_MODEL_URL = "https://alphacephei.com/vosk/models/vosk-model-small-fr-0.22.zip"

VOICE_CFG_PATH = Path.home() / ".config" / "project_k" / "voice.json"
DEFAULT_VOICE_ID = "edge:fr-FR-RemyMultilingualNeural"
DEFAULT_VOICE_SPEED = 1.04
DEFAULT_GEMINI_STT_MODEL = "gemini-transcribe-1"
DEFAULT_GEMINI_TTS_MODELS: Tuple[str, ...] = ("gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts")

VOICE_PRESETS: List[Dict[str, str]] = [
    {
        "id": "edge:fr-FR-RemyMultilingualNeural",
        "label": "Rémy (Neural HD · Naturel)",
        "engine": "edge",
        "voice": "fr-FR-RemyMultilingualNeural",
        "tier": "NEURAL HD",
        "pitch": "+0Hz",
        "desc": "Voix masculine moderne, conversationnelle et fluide FR/EN (streaming, sans clé)",
    },
    {
        "id": "edge:fr-FR-VivienneMultilingualNeural",
        "label": "Vivienne (Neural HD · Expressive)",
        "engine": "edge",
        "voice": "fr-FR-VivienneMultilingualNeural",
        "tier": "NEURAL HD",
        "pitch": "+0Hz",
        "desc": "Voix féminine chaleureuse et expressive FR/EN (streaming, sans clé)",
    },
    {
        "id": "edge:fr-FR-DeniseNeural",
        "label": "Denise (Neural HD · Claire)",
        "engine": "edge",
        "voice": "fr-FR-DeniseNeural",
        "tier": "NEURAL HD",
        "pitch": "+0Hz",
        "desc": "Voix féminine posée, claire et équilibrée (streaming, sans clé)",
    },
    {
        "id": "edge:fr-FR-HenriNeural",
        "label": "Henri (Neural HD · Jarvis)",
        "engine": "edge",
        "voice": "fr-FR-HenriNeural",
        "tier": "NEURAL HD",
        "pitch": "-2Hz",
        "desc": "Voix masculine posée et profonde style Jarvis (streaming, sans clé)",
    },
    {
        "id": "gemini:Charon",
        "label": "Charon (Gemini Studio · Posée)",
        "engine": "gemini",
        "voice": "Charon",
        "tier": "STUDIO API",
        "style": "Parle en français naturel, d'une voix masculine calme, posée, chaleureuse et humaine, sans intonation robotique",
        "desc": "Synthèse studio Gemini Native TTS (nécessite clé API Gemini)",
    },
    {
        "id": "gemini:Aoede",
        "label": "Aoede (Gemini Studio · Douce)",
        "engine": "gemini",
        "voice": "Aoede",
        "tier": "STUDIO API",
        "style": "Parle en français naturel, d'une voix féminine fluide, douce, naturelle et détendue",
        "desc": "Synthèse studio Gemini Native TTS (nécessite clé API Gemini)",
    },
    {
        "id": "gemini:Kore",
        "label": "Kore (Gemini Studio · Claire)",
        "engine": "gemini",
        "voice": "Kore",
        "tier": "STUDIO API",
        "style": "Parle en français naturel, d'une voix féminine claire, assurée et expressive",
        "desc": "Synthèse studio Gemini Native TTS (nécessite clé API Gemini)",
    },
    {
        "id": "openai:nova",
        "label": "Nova (OpenAI / Local API)",
        "engine": "openai",
        "voice": "nova",
        "tier": "STUDIO API",
        "desc": "Endpoint /v1/audio/speech (gpt-4o-mini-tts / Kokoro-FastAPI / Speaches)",
    },
    {
        "id": "kokoro:ff_siwis",
        "label": "Siwis (Kokoro 82M · Local HD)",
        "engine": "kokoro",
        "voice": "ff_siwis",
        "tier": "OFFLINE HD",
        "desc": "Voix féminine hors-ligne StyleTTS2 ONNX (si modèle Kokoro installé)",
    },
    {
        "id": "piper:fr_FR-siwis-medium",
        "label": "Siwis (Piper Local · Douce)",
        "engine": "piper",
        "voice": "fr_FR-siwis-medium",
        "tier": "OFFLINE",
        "length_scale": "1.03",
        "desc": "Voix féminine locale hors-ligne rapide (~63 Mo, VITS ONNX)",
    },
    {
        "id": "piper:fr_FR-upmc-medium",
        "label": "UPMC (Piper Local · Neutre)",
        "engine": "piper",
        "voice": "fr_FR-upmc-medium",
        "tier": "OFFLINE",
        "length_scale": "1.04",
        "desc": "Voix locale hors-ligne nette et posée (~63 Mo, VITS ONNX)",
    },
    {
        "id": "piper:fr_FR-tom-medium",
        "label": "Tom (Piper Local · Grave)",
        "engine": "piper",
        "voice": "fr_FR-tom-medium",
        "tier": "OFFLINE",
        "length_scale": "1.05",
        "desc": "Voix masculine locale hors-ligne (~63 Mo, VITS ONNX)",
    },
    {
        "id": "espeak:fr+f3",
        "label": "eSpeak (Secours hors-ligne)",
        "engine": "espeak",
        "voice": "fr+f3",
        "tier": "SECOURS",
        "desc": "Synthèse locale légère de secours ultime (robotique)",
    },
]

PIPER_VOICE_URLS: Dict[str, Tuple[str, str]] = {
    "fr_FR-siwis-medium": (
        "https://huggingface.co/rhasspy/piper-voices/resolve/main/fr/fr_FR/siwis/medium/fr_FR-siwis-medium.onnx",
        "https://huggingface.co/rhasspy/piper-voices/resolve/main/fr/fr_FR/siwis/medium/fr_FR-siwis-medium.onnx.json",
    ),
    "fr_FR-upmc-medium": (
        "https://huggingface.co/rhasspy/piper-voices/resolve/main/fr/fr_FR/upmc/medium/fr_FR-upmc-medium.onnx",
        "https://huggingface.co/rhasspy/piper-voices/resolve/main/fr/fr_FR/upmc/medium/fr_FR-upmc-medium.onnx.json",
    ),
    "fr_FR-tom-medium": (
        "https://huggingface.co/rhasspy/piper-voices/resolve/main/fr/fr_FR/tom/medium/fr_FR-tom-medium.onnx",
        "https://huggingface.co/rhasspy/piper-voices/resolve/main/fr/fr_FR/tom/medium/fr_FR-tom-medium.onnx.json",
    ),
}

_EDGE_STREAM_PY = (
    "import asyncio, sys\n"
    "import edge_tts\n"
    "async def _go():\n"
    "    text = sys.stdin.read()\n"
    "    if not text.strip():\n"
    "        return\n"
    "    comm = edge_tts.Communicate(text, sys.argv[1], rate=sys.argv[2], pitch=sys.argv[3])\n"
    "    out = sys.stdout.buffer\n"
    "    async for chunk in comm.stream():\n"
    "        if chunk.get('type') == 'audio' and chunk.get('data'):\n"
    "            try:\n"
    "                out.write(chunk['data'])\n"
    "                out.flush()\n"
    "            except BrokenPipeError:\n"
    "                return\n"
    "asyncio.run(_go())\n"
)

_KOKORO_STREAM_PY = (
    "import sys\n"
    "import numpy as np\n"
    "from kokoro_onnx import Kokoro\n"
    "text = sys.stdin.read()\n"
    "if not text.strip():\n"
    "    sys.exit(0)\n"
    "kokoro = Kokoro(sys.argv[1], sys.argv[2])\n"
    "samples, _sr = kokoro.create(text, voice=sys.argv[3], speed=float(sys.argv[4]), lang='fr-fr')\n"
    "pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype('<i2').tobytes()\n"
    "try:\n"
    "    sys.stdout.buffer.write(pcm)\n"
    "    sys.stdout.buffer.flush()\n"
    "except BrokenPipeError:\n"
    "    pass\n"
)


# ── Répertoires dynamiques isolés (jamais figés à l'import) ────────────────


def _voice_cfg_file(cfg_path: Optional[Path] = None) -> Path:
    if cfg_path is not None:
        return Path(os.path.expanduser(str(cfg_path)))
    env_p = os.environ.get("PROJECT_K_VOICE_CFG_PATH", "").strip()
    if env_p:
        return Path(os.path.expanduser(env_p))
    return Path.home() / ".config" / "project_k" / "voice.json"


def voice_venv_dir() -> Path:
    env_dir = os.environ.get("PROJECT_K_VOICE_VENV_DIR", "").strip()
    if env_dir:
        return Path(os.path.expanduser(env_dir)).resolve()
    return Path.home() / ".local" / "share" / "project_k" / "voice-venv"


def voice_libs_dir() -> Path:
    env_dir = os.environ.get("PROJECT_K_VOICE_LIBS_DIR", "").strip()
    if env_dir:
        return Path(os.path.expanduser(env_dir)).resolve()
    return Path.home() / ".local" / "share" / "project_k" / "voice-libs"


def piper_models_dir() -> Path:
    env_dir = os.environ.get("PROJECT_K_PIPER_DIR", "").strip()
    if env_dir:
        return Path(os.path.expanduser(env_dir)).resolve()
    return Path.home() / ".local" / "share" / "project_k" / "piper"


def kokoro_models_dir() -> Path:
    env_dir = os.environ.get("PROJECT_K_KOKORO_DIR", "").strip()
    if env_dir:
        return Path(os.path.expanduser(env_dir)).resolve()
    return Path.home() / ".local" / "share" / "project_k" / "kokoro"


def vosk_model_dir() -> Path:
    env_dir = os.environ.get("PROJECT_K_VOSK_DIR", "").strip()
    if env_dir:
        return Path(os.path.expanduser(env_dir)).resolve()
    return Path.home() / ".local" / "share" / "project_k" / "vosk-model-fr"


def _is_valid_vosk_dir(p: Path) -> bool:
    return p.is_dir() and ((p / "conf").is_dir() or (p / "am").is_dir())


def find_vosk_model() -> Optional[Path]:
    """Recherche un modèle Vosk installé localement."""
    candidates: List[Path] = [vosk_model_dir()]
    for base in (
        Path.home() / ".local" / "share" / "vosk",
        Path("/usr/share/vosk"),
        Path("/usr/local/share/vosk"),
    ):
        candidates.append(base)
        if base.is_dir():
            for child in sorted(base.iterdir()):
                if child.is_dir() and ("fr" in child.name.lower() or _is_valid_vosk_dir(child)):
                    candidates.append(child)
    for c in candidates:
        if _is_valid_vosk_dir(c):
            return c
    return None


def _vosk_module_available() -> bool:
    try:
        __import__("vosk")
        return True
    except Exception:
        return False


def _faster_whisper_available() -> bool:
    try:
        __import__("faster_whisper")
        return True
    except Exception:
        return False


def detect_recorder() -> Optional[Tuple[str, List[str]]]:
    """Détecte l'outil de capture audio PCM16 mono 16 kHz vers stdout (`parecord` prioritaire pour VM/PipeWire)."""
    candidates: List[Tuple[str, List[str]]] = [
        ("parecord", ["parecord", f"--rate={SAMPLE_RATE}", f"--channels={CHANNELS}", "--format=s16le", "--raw"]),
        ("pw-record", ["pw-record", "--rate", str(SAMPLE_RATE), "--channels", str(CHANNELS), "--format", "s16", "-"]),
        ("arecord", ["arecord", "-q", "-f", "S16_LE", "-r", str(SAMPLE_RATE), "-c", str(CHANNELS), "-t", "raw"]),
        ("ffmpeg", ["ffmpeg", "-loglevel", "error", "-f", "pulse", "-i", "default", "-ar", str(SAMPLE_RATE), "-ac", str(CHANNELS), "-f", "s16le", "pipe:1"]),
    ]
    for name, cmd in candidates:
        if shutil.which(name):
            return name, cmd
    return None


# ── Presets vocaux & persistance ──────────────────────────────────────────


def _clamp_speed(speed: Any) -> float:
    try:
        val = float(speed)
    except Exception:
        return DEFAULT_VOICE_SPEED
    return round(max(0.80, min(1.35, val)), 2)


def get_voice_preset(voice_id: str) -> Dict[str, str]:
    vid = (voice_id or "").strip()
    for p in VOICE_PRESETS:
        if p["id"] == vid:
            return dict(p)
    return dict(VOICE_PRESETS[0])


def get_voice_settings(cfg_path: Optional[Path] = None) -> Dict[str, Any]:
    fp = _voice_cfg_file(cfg_path)
    out: Dict[str, Any] = {
        "voice_id": DEFAULT_VOICE_ID,
        "speed": DEFAULT_VOICE_SPEED,
        "auto_speak": False,
    }
    try:
        if fp.is_file():
            data = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                cand = str(data.get("voice_id", "")).strip()
                if any(p["id"] == cand for p in VOICE_PRESETS):
                    out["voice_id"] = cand
                if "speed" in data:
                    out["speed"] = _clamp_speed(data.get("speed"))
                if "auto_speak" in data:
                    out["auto_speak"] = bool(data.get("auto_speak"))
    except Exception:
        pass
    return out


def set_voice_settings(
    voice_id: Optional[str] = None,
    speed: Optional[float] = None,
    auto_speak: Optional[bool] = None,
    cfg_path: Optional[Path] = None,
) -> Dict[str, Any]:
    current = get_voice_settings(cfg_path=cfg_path)
    if voice_id is not None:
        current["voice_id"] = get_voice_preset(voice_id)["id"]
    if speed is not None:
        current["speed"] = _clamp_speed(speed)
    if auto_speak is not None:
        current["auto_speak"] = bool(auto_speak)
    fp = _voice_cfg_file(cfg_path)
    try:
        fp.parent.mkdir(parents=True, exist_ok=True)
        tmp = fp.with_name(f".{fp.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(current, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(fp)
    except OSError:
        pass
    return current


def get_selected_voice(cfg_path: Optional[Path] = None) -> str:
    return str(get_voice_settings(cfg_path=cfg_path)["voice_id"])


def set_selected_voice(voice_id: str, cfg_path: Optional[Path] = None) -> str:
    return str(set_voice_settings(voice_id=voice_id, cfg_path=cfg_path)["voice_id"])


# ── Helpers runtime, env isolé & lecteurs audio streaming ─────────────────


def _env_with_libs(libs_dir: Path) -> Dict[str, str]:
    env = os.environ.copy()
    prev = env.get("PYTHONPATH", "").strip()
    env["PYTHONPATH"] = f"{libs_dir}{os.pathsep}{prev}" if prev else str(libs_dir)
    return env


def _venv_has_package(pkg_name: str) -> bool:
    vdir = voice_venv_dir()
    lib_dir = vdir / "lib"
    if not lib_dir.is_dir():
        return False
    for py_sub in lib_dir.glob("python*"):
        sp = py_sub / "site-packages"
        if (sp / pkg_name).is_dir() or (sp / f"{pkg_name}.py").is_file():
            return True
    return False


def _extract_ai_credentials(ai_agent: Optional[Any] = None) -> Dict[str, str]:
    cfg: Dict[str, Any] = {}
    if ai_agent is not None:
        try:
            cfg = ai_agent.get_ai_config() or {}
        except Exception:
            cfg = {}
    gem_key = str(
        cfg.get("api_key")
        or os.environ.get("GEMINI_API_KEY")
        or os.environ.get("GOOGLE_API_KEY")
        or ""
    ).strip()
    oai_key = str(
        cfg.get("openai_api_key")
        or cfg.get("api_key")
        or os.environ.get("OPENAI_API_KEY")
        or ""
    ).strip()
    oai_url = str(cfg.get("openai_base_url") or os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1").strip()
    return {
        "provider": str(cfg.get("provider") or "").lower(),
        "gemini_key": gem_key,
        "openai_key": oai_key,
        "openai_url": oai_url,
    }


def _has_openai_tts_backend(ai_agent: Optional[Any] = None) -> bool:
    creds = _extract_ai_credentials(ai_agent)
    url = creds["openai_url"]
    if creds["openai_key"] and (creds["provider"] == "openai" or bool(os.environ.get("OPENAI_API_KEY"))):
        return True
    if "127.0.0.1" in url or "localhost" in url:
        return True
    return False


def _audio_player_for_mp3() -> Optional[List[str]]:
    mpv = shutil.which("mpv")
    if mpv:
        return [
            mpv,
            "--no-video",
            "--really-quiet",
            "--no-terminal",
            "--no-cache",
            "--demuxer-max-bytes=4096",
            "-",
        ]
    ffplay = shutil.which("ffplay")
    if ffplay:
        return [ffplay, "-nodisp", "-autoexit", "-loglevel", "quiet", "-i", "pipe:0"]
    gst = shutil.which("gst-launch-1.0")
    if gst:
        return [
            gst,
            "-q",
            "fdsrc",
            "!",
            "decodebin",
            "!",
            "audioconvert",
            "!",
            "audioresample",
            "!",
            "autoaudiosink",
        ]
    return None


def _pipewire_socket_exists() -> bool:
    xdg = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if xdg and (Path(xdg) / "pipewire-0").exists():
        return True
    try:
        return (Path(f"/run/user/{os.getuid()}") / "pipewire-0").exists()
    except Exception:
        return False


def _audio_player_for_raw_pcm(sample_rate: int = 22050) -> Optional[List[str]]:
    rate = str(int(sample_rate))
    pw_play = shutil.which("pw-play")
    if pw_play and _pipewire_socket_exists():
        return [pw_play, "--raw", "--rate", rate, "--channels", "1", "--format", "s16", "-"]
    mpv = shutil.which("mpv")
    if mpv:
        return [
            mpv,
            "--no-video",
            "--really-quiet",
            "--no-terminal",
            "--no-cache",
            "--demuxer=rawaudio",
            f"--demuxer-rawaudio-rate={rate}",
            "--demuxer-rawaudio-channels=1",
            "--demuxer-rawaudio-format=s16le",
            "-",
        ]
    paplay = shutil.which("paplay")
    if paplay:
        return [paplay, "--raw", f"--rate={rate}", "--channels=1", "--format=s16le"]
    aplay = shutil.which("aplay")
    if aplay:
        return [aplay, "-q", "-r", rate, "-c", "1", "-f", "S16_LE", "-t", "raw", "-"]
    ffplay = shutil.which("ffplay")
    if ffplay:
        return [ffplay, "-nodisp", "-autoexit", "-loglevel", "quiet", "-f", "s16le", "-ar", rate, "-ac", "1", "-i", "pipe:0"]
    return None


def _edge_tts_runtime() -> Tuple[Optional[str], Optional[List[str]], Optional[Dict[str, str]]]:
    try:
        __import__("edge_tts")
        return "inproc", None, None
    except Exception:
        pass
    venv_py = voice_venv_dir() / "bin" / "python"
    if venv_py.is_file() and _venv_has_package("edge_tts"):
        return "py_stream", [str(venv_py)], None
    libs_dir = voice_libs_dir()
    if (libs_dir / "edge_tts").is_dir():
        return "py_stream", [sys.executable], _env_with_libs(libs_dir)
    venv_cli = voice_venv_dir() / "bin" / "edge-tts"
    if venv_cli.is_file():
        return "cli", [str(venv_cli)], None
    exe = shutil.which("edge-tts")
    if exe:
        return "cli", [exe], None
    return None, None, None


def _edge_tts_cmd() -> Optional[List[str]]:
    mode, cmd, _env = _edge_tts_runtime()
    if mode == "inproc":
        return [sys.executable, "-m", "edge_tts"]
    if mode == "py_stream" and cmd:
        return [*cmd, "-m", "edge_tts"]
    if mode == "cli" and cmd:
        return list(cmd)
    return None


def _piper_runtime() -> Tuple[Optional[List[str]], Optional[Dict[str, str]]]:
    venv_piper = voice_venv_dir() / "bin" / "piper"
    if venv_piper.is_file():
        return [str(venv_piper)], None
    for exe_name in ("piper", "piper-tts"):
        exe = shutil.which(exe_name)
        if exe:
            return [exe], None
    venv_py = voice_venv_dir() / "bin" / "python"
    if venv_py.is_file() and _venv_has_package("piper"):
        return [str(venv_py), "-m", "piper"], None
    libs_dir = voice_libs_dir()
    if (libs_dir / "piper").is_dir():
        return [sys.executable, "-m", "piper"], _env_with_libs(libs_dir)
    try:
        __import__("piper")
        return [sys.executable, "-m", "piper"], None
    except Exception:
        return None, None


def _read_piper_sample_rate(onnx_path: Path) -> int:
    cfg_path = onnx_path.with_name(onnx_path.name + ".json")
    try:
        if cfg_path.is_file():
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            sr = int((data.get("audio") or {}).get("sample_rate") or 22050)
            if 8000 <= sr <= 48000:
                return sr
    except Exception:
        pass
    return 22050


def _find_piper_model(voice_name: str) -> Optional[Path]:
    bases = (
        piper_models_dir(),
        Path.home() / ".local" / "share" / "piper",
        Path("/usr/share/piper"),
    )
    for b in bases:
        cand = b / f"{voice_name}.onnx"
        if cand.is_file():
            return cand
    preferred_order = ("fr_FR-siwis-medium.onnx", "fr_FR-upmc-medium.onnx", "fr_FR-tom-medium.onnx")
    for b in bases:
        if not b.is_dir():
            continue
        for pref in preferred_order:
            cand = b / pref
            if cand.is_file():
                return cand
        any_onnx = next(iter(sorted(b.glob("*.onnx"))), None)
        if any_onnx is not None:
            return any_onnx
    return None


def _list_installed_piper_voices() -> List[str]:
    found: List[str] = []
    seen = set()
    for b in (piper_models_dir(), Path.home() / ".local" / "share" / "piper", Path("/usr/share/piper")):
        if not b.is_dir():
            continue
        for p in sorted(b.glob("*.onnx")):
            stem = p.stem
            if stem not in seen:
                seen.add(stem)
                found.append(stem)
    return found


def _find_kokoro_files() -> Optional[Tuple[Path, Path]]:
    for b in (kokoro_models_dir(), Path.home() / ".local" / "share" / "kokoro", Path("/usr/share/kokoro")):
        if not b.is_dir():
            continue
        onnx = next(iter(sorted(b.glob("kokoro-v1*.onnx"))), None) or next(iter(sorted(b.glob("*.onnx"))), None)
        voices = next(iter(sorted(b.glob("voices-v1*.bin"))), None) or next(iter(sorted(b.glob("*.bin"))), None)
        if onnx is not None and voices is not None:
            return onnx, voices
    return None


def _kokoro_runtime() -> Tuple[Optional[List[str]], Optional[Dict[str, str]]]:
    try:
        __import__("kokoro_onnx")
        return [sys.executable], None
    except Exception:
        pass
    venv_py = voice_venv_dir() / "bin" / "python"
    if venv_py.is_file() and _venv_has_package("kokoro_onnx"):
        return [str(venv_py)], None
    libs_dir = voice_libs_dir()
    if (libs_dir / "kokoro_onnx").is_dir():
        return [sys.executable], _env_with_libs(libs_dir)
    return None, None


def detect_tts(ai_agent: Optional[Any] = None) -> Optional[str]:
    """Détecte le meilleur moteur de synthèse vocale disponible."""
    edge_mode, _, _ = _edge_tts_runtime()
    if edge_mode is not None and _audio_player_for_mp3() is not None:
        return "edge-tts"
    creds = _extract_ai_credentials(ai_agent)
    if creds["gemini_key"] and _audio_player_for_raw_pcm(24000) is not None:
        return "gemini-tts"
    if _has_openai_tts_backend(ai_agent) and _audio_player_for_mp3() is not None:
        return "openai-tts"
    if _find_kokoro_files() is not None and _kokoro_runtime()[0] is not None and _audio_player_for_raw_pcm(24000) is not None:
        return "kokoro-onnx"
    if _piper_runtime()[0] is not None and _find_piper_model("fr_FR-siwis-medium") is not None and _audio_player_for_raw_pcm(22050) is not None:
        return "piper"
    for name in ("espeak-ng", "spd-say"):
        if shutil.which(name):
            return name
    return None


def get_tts_status(ai_agent: Optional[Any] = None) -> Dict[str, Any]:
    settings = get_voice_settings()
    avail: List[str] = []
    has_mp3 = _audio_player_for_mp3() is not None
    has_pcm = _audio_player_for_raw_pcm(22050) is not None
    if _edge_tts_runtime()[0] is not None and has_mp3:
        avail.append("edge-tts")
    if _extract_ai_credentials(ai_agent)["gemini_key"] and has_pcm:
        avail.append("gemini-tts")
    if _has_openai_tts_backend(ai_agent) and has_mp3:
        avail.append("openai-tts")
    if _find_kokoro_files() is not None and _kokoro_runtime()[0] is not None and has_pcm:
        avail.append("kokoro-onnx")
    if _piper_runtime()[0] is not None and _list_installed_piper_voices() and has_pcm:
        avail.append("piper")
    for name in ("espeak-ng", "spd-say"):
        if shutil.which(name):
            avail.append(name)
    return {
        "selected_voice": settings["voice_id"],
        "speed": settings["speed"],
        "auto_speak": settings["auto_speak"],
        "primary_engine": avail[0] if avail else "none",
        "available_engines": avail,
        "installed_piper_voices": _list_installed_piper_voices(),
        "has_player_mp3": has_mp3,
        "has_player_pcm": has_pcm,
    }


# ── Normalisation audio / VAD ─────────────────────────────────────────────


def strip_wav_header(raw_bytes: bytes) -> bytes:
    """Retire un éventuel en-tête RIFF/WAVE en tête du flux PCM (ex. `pw-record ... -`)."""
    if len(raw_bytes) < 12 or raw_bytes[:4] != b"RIFF" or raw_bytes[8:12] != b"WAVE":
        return raw_bytes
    pos = 12
    n = len(raw_bytes)
    while pos + 8 <= n:
        chunk_id = raw_bytes[pos : pos + 4]
        chunk_sz = struct.unpack("<I", raw_bytes[pos + 4 : pos + 8])[0]
        pos += 8
        if chunk_id == b"data":
            return raw_bytes[pos:]
        pos += chunk_sz + (chunk_sz % 2)
    return raw_bytes[min(44, n) :]


def compute_pcm16_rms(chunk: bytes) -> float:
    """Calcule le niveau RMS normalisé (0.0..1.0) sur un tampon PCM16 signé little-endian."""
    n_bytes = len(chunk) - (len(chunk) % 2)
    if n_bytes < 2:
        return 0.0
    samples = array.array("h")
    samples.frombytes(chunk[:n_bytes])
    if sys.byteorder != "little":
        samples.byteswap()
    acc = 0.0
    for s in samples:
        acc += float(s) * float(s)
    mean_sq = acc / len(samples)
    return min(1.0, math.sqrt(mean_sq) / 32768.0)


def detect_stt_backends(ai_agent: Optional[Any] = None) -> List[str]:
    """Retourne les moteurs de transcription disponibles par ordre de priorité."""
    out: List[str] = []
    if _vosk_module_available() and find_vosk_model() is not None:
        out.append("vosk")
    if _faster_whisper_available() or shutil.which("whisper") or shutil.which("whisper-cli"):
        out.append("whisper")

    if ai_agent is not None:
        try:
            cfg = ai_agent.get_ai_config()
            prov = str(cfg.get("provider") or "").lower()
            gem_key = str(cfg.get("api_key") or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()
            oai_key = str(cfg.get("openai_api_key") or cfg.get("api_key") or os.environ.get("OPENAI_API_KEY") or "").strip()
            oai_url = str(cfg.get("openai_base_url") or "")
            if gem_key:
                out.append("gemini")
            if prov == "openai" and (oai_key or "127.0.0.1" in oai_url or "localhost" in oai_url):
                out.append("openai")
            if prov == "agy" or (hasattr(ai_agent, "find_agy_bin") and ai_agent.find_agy_bin()):
                out.append("agy")
        except Exception:
            pass
    elif os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"):
        out.append("gemini")
    return out


# ── Installateurs isolés (Vosk, Edge-TTS, Piper FR) ───────────────────────


def _download_atomic(url: str, dest: Path, timeout: int = 120) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.part")
    req = urllib.request.Request(url, headers={"User-Agent": "ProjectK/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp, open(tmp, "wb") as out_f:
            shutil.copyfileobj(resp, out_f)
        if not tmp.is_file() or tmp.stat().st_size == 0:
            raise ValueError(f"Téléchargement vide : {url}")
        tmp.replace(dest)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _pip_install_isolated(
    packages: List[str],
    progress_cb: Optional[Callable[[str], None]] = None,
) -> Tuple[bool, str]:
    """Installe des paquets Python en isolation totale (sans toucher au Python système)."""
    pkgs = [p.strip() for p in packages if p.strip()]
    if not pkgs:
        return True, "Aucun paquet à installer."

    vdir = voice_venv_dir()
    venv_pip = vdir / "bin" / "pip"
    venv_py = vdir / "bin" / "python"

    def _run_cmd(cmd: List[str], label: str) -> Tuple[bool, str]:
        if progress_cb:
            progress_cb(label)
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        if proc.returncode == 0:
            return True, (proc.stdout or "").strip()[-240:] or "OK"
        err = (proc.stderr or proc.stdout or "").strip()
        return False, err[-320:] or f"Code sortie {proc.returncode}"

    try:
        # 1. venv existant avec pip
        if venv_pip.is_file():
            return _run_cmd(
                [str(venv_pip), "install", "--quiet", "--upgrade", *pkgs],
                f"Installation de {', '.join(pkgs)} dans voice-venv...",
            )

        # 2. uv (ultra rapide)
        uv_bin = shutil.which("uv")
        if uv_bin:
            if not venv_py.is_file():
                ok_v, msg_v = _run_cmd([uv_bin, "venv", str(vdir)], "Création de voice-venv (uv)...")
                if not ok_v:
                    return False, msg_v
            return _run_cmd(
                [uv_bin, "pip", "install", "--python", str(venv_py), "--upgrade", *pkgs],
                f"Installation de {', '.join(pkgs)} (uv)...",
            )

        # 3. python3 -m venv standard (fonctionne sur Ubuntu/Debian avec ensurepip)
        if not vdir.exists():
            venv_try = subprocess.run([sys.executable, "-m", "venv", str(vdir)], capture_output=True, text=True, timeout=60)
            if venv_try.returncode == 0 and venv_pip.is_file():
                return _run_cmd(
                    [str(venv_pip), "install", "--quiet", "--upgrade", *pkgs],
                    f"Installation de {', '.join(pkgs)} dans voice-venv...",
                )
            if vdir.exists() and not venv_pip.is_file():
                shutil.rmtree(vdir, ignore_errors=True)

        # 4. pip3/pip système avec --target voice-libs (Arch sans ensurepip, compatible PEP 668)
        pip_bin = shutil.which("pip3") or shutil.which("pip")
        if pip_bin:
            libs = voice_libs_dir()
            libs.mkdir(parents=True, exist_ok=True)
            return _run_cmd(
                [pip_bin, "install", "--quiet", "--upgrade", "--target", str(libs), *pkgs],
                f"Installation isolée de {', '.join(pkgs)} dans voice-libs...",
            )

        # 5. Repli universel : venv --without-pip + bootstrap get-pip.py
        if progress_cb:
            progress_cb("Initialisation de voice-venv (bootstrap pip)...")
        mk = subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(vdir)], capture_output=True, text=True, timeout=60)
        if mk.returncode != 0 or not venv_py.is_file():
            return False, (mk.stderr or mk.stdout or "Impossible de créer voice-venv").strip()[-240:]
        tmp_getpip: Optional[Path] = None
        try:
            with tempfile.NamedTemporaryFile(prefix="pk_getpip_", suffix=".py", delete=False) as tf:
                tmp_getpip = Path(tf.name)
            _download_atomic("https://bootstrap.pypa.io/get-pip.py", tmp_getpip, timeout=60)
            ok_b, msg_b = _run_cmd([str(venv_py), str(tmp_getpip), "--quiet"], "Amorçage de pip dans voice-venv...")
            if not ok_b:
                return False, msg_b
        finally:
            if tmp_getpip is not None:
                tmp_getpip.unlink(missing_ok=True)
        return _run_cmd(
            [str(venv_pip), "install", "--quiet", "--upgrade", *pkgs],
            f"Installation de {', '.join(pkgs)} dans voice-venv...",
        )
    except Exception as exc:
        return False, f"Échec installation isolée : {exc}"


def install_edge_tts_venv(progress_cb: Optional[Callable[[str], None]] = None) -> Tuple[bool, str]:
    """Installe `edge-tts>=7.3.0` en isolation totale (correctif Sec-MS-GEC v2 inclus)."""
    ok, msg = _pip_install_isolated(["edge-tts>=7.3.0"], progress_cb=progress_cb)
    if ok:
        return True, "Voix neuronales Edge-TTS HD installées (streaming prêt)."
    return False, f"Échec installation Edge-TTS : {msg}"


def install_piper_fr_voice(
    voice_name: str = "fr_FR-siwis-medium",
    progress_cb: Optional[Callable[[str], None]] = None,
) -> Tuple[bool, str]:
    """Installe Piper hors-ligne (si absent) et télécharge un modèle vocal français ONNX."""
    if voice_name not in PIPER_VOICE_URLS:
        voice_name = "fr_FR-siwis-medium"
    onnx_url, json_url = PIPER_VOICE_URLS[voice_name]

    if _piper_runtime()[0] is None:
        ok_p, msg_p = _pip_install_isolated(["piper-tts"], progress_cb=progress_cb)
        if not ok_p:
            return False, f"Échec installation piper-tts : {msg_p}"

    dest_dir = piper_models_dir()
    onnx_dest = dest_dir / f"{voice_name}.onnx"
    json_dest = dest_dir / f"{voice_name}.onnx.json"
    try:
        if not onnx_dest.is_file() or onnx_dest.stat().st_size < 1024:
            if progress_cb:
                progress_cb(f"Téléchargement du modèle Piper {voice_name} (~63 Mo)...")
            _download_atomic(onnx_url, onnx_dest, timeout=180)
        if not json_dest.is_file() or json_dest.stat().st_size < 16:
            _download_atomic(json_url, json_dest, timeout=60)
        return True, f"Voix locale Piper {voice_name} prête dans {dest_dir}."
    except Exception as exc:
        return False, f"Échec téléchargement modèle Piper {voice_name} : {exc}"


def install_neural_voice_stack(
    include_offline_piper: bool = True,
    piper_voice: str = "fr_FR-siwis-medium",
    progress_cb: Optional[Callable[[str], None]] = None,
) -> Tuple[bool, str]:
    """Installe la pile vocale hybride recommandée (Edge-TTS HD + Piper FR hors-ligne optionnel)."""
    ok_e, msg_e = install_edge_tts_venv(progress_cb=progress_cb)
    if not include_offline_piper:
        return ok_e, msg_e
    ok_p, msg_p = install_piper_fr_voice(voice_name=piper_voice, progress_cb=progress_cb)
    return (ok_e or ok_p), f"{msg_e} | {msg_p}"


def install_vosk_fr_model(progress_cb: Optional[Callable[[str], None]] = None) -> Tuple[bool, str]:
    """Télécharge et installe le modèle français léger Vosk (~41 Mo) de manière sûre."""
    dest = vosk_model_dir()
    if _is_valid_vosk_dir(dest):
        return True, f"Modèle Vosk FR déjà présent : {dest}"

    tmp_zip: Optional[Path] = None
    tmp_extract: Optional[Path] = None
    try:
        if progress_cb:
            progress_cb("Téléchargement du modèle vocal français Vosk (~41 Mo)...")
        with tempfile.NamedTemporaryFile(prefix="pk_vosk_fr_", suffix=".zip", delete=False) as tf:
            tmp_zip = Path(tf.name)
        req = urllib.request.Request(VOSK_FR_MODEL_URL, headers={"User-Agent": "ProjectK/1.0"})
        with urllib.request.urlopen(req, timeout=90) as resp, open(tmp_zip, "wb") as out_f:
            shutil.copyfileobj(resp, out_f)

        tmp_extract = Path(tempfile.mkdtemp(prefix="pk_vosk_ext_"))
        extract_root = tmp_extract.resolve()
        with zipfile.ZipFile(tmp_zip, "r") as zf:
            for member in zf.infolist():
                target = (extract_root / member.filename).resolve()
                if not target.is_relative_to(extract_root):
                    raise ValueError(f"Chemin zip invalide : {member.filename}")
                if member.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(member, "r") as src, open(target, "wb") as dst:
                        shutil.copyfileobj(src, dst)

        src_dir = extract_root
        if not _is_valid_vosk_dir(src_dir):
            subs = [d for d in extract_root.iterdir() if d.is_dir() and _is_valid_vosk_dir(d)]
            if subs:
                src_dir = subs[0]
        if not _is_valid_vosk_dir(src_dir):
            return False, "Archive Vosk invalide : dossiers conf/am introuvables."

        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            shutil.rmtree(dest, ignore_errors=True)
        shutil.move(str(src_dir), str(dest))
        return True, f"Modèle Vosk FR installé dans {dest}."
    except Exception as exc:
        return False, f"Échec installation modèle Vosk : {exc}"
    finally:
        if tmp_zip is not None:
            tmp_zip.unlink(missing_ok=True)
        if tmp_extract is not None and tmp_extract.exists():
            shutil.rmtree(tmp_extract, ignore_errors=True)


# ── Enregistrement micro & STT ────────────────────────────────────────────


class VoiceRecorder:
    """Enregistreur audio non bloquant avec VAD RMS et arrêt automatique sur silence."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen[bytes]] = None
        self._thread: Optional[threading.Thread] = None
        self._frames: bytearray = bytearray()
        self._active = False
        self._first_chunk = True
        self._rec_name = ""

    @property
    def is_recording(self) -> bool:
        with self._lock:
            return self._active

    def start(
        self,
        on_level: Optional[Callable[[float], None]] = None,
        on_auto_stop: Optional[Callable[[], None]] = None,
        max_seconds: float = 15.0,
        silence_seconds: float = 1.6,
        speech_threshold: float = 0.006,
    ) -> Tuple[bool, str]:
        with self._lock:
            if self._active:
                return True, f"Enregistrement déjà actif ({self._rec_name})."
            if os.environ.get("PROJECT_K_DRY_RUN") != "1":
                if shutil.which("pactl"):
                    subprocess.run(["pactl", "set-source-mute", "@DEFAULT_SOURCE@", "0"], capture_output=True)
                elif shutil.which("wpctl"):
                    subprocess.run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SOURCE@", "0"], capture_output=True)
            rec = detect_recorder()
            if rec is None:
                return False, "Aucun enregistreur audio trouvé (`pw-record`, `parecord`, `arecord` ou `ffmpeg`)."
            rec_name, cmd = rec
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                )
            except Exception as exc:
                return False, f"Impossible de lancer `{rec_name}` : {exc}"

            self._proc = proc
            self._frames = bytearray()
            self._active = True
            self._first_chunk = True
            self._rec_name = rec_name

        def _reader() -> None:
            t_start = time.monotonic()
            speech_seen = False
            last_voice = t_start
            trigger_auto = False
            stdout = proc.stdout
            if stdout is None:
                return
            try:
                while True:
                    with self._lock:
                        if not self._active:
                            break
                    raw = stdout.read(CHUNK_BYTES)
                    if not raw:
                        break
                    with self._lock:
                        if self._first_chunk:
                            self._first_chunk = False
                            pcm = strip_wav_header(raw)
                        else:
                            pcm = raw
                        if pcm:
                            self._frames.extend(pcm)
                    rms = compute_pcm16_rms(pcm)
                    if on_level is not None:
                        try:
                            on_level(rms)
                        except Exception:
                            pass
                    now = time.monotonic()
                    if rms >= speech_threshold:
                        speech_seen = True
                        last_voice = now
                    if (now - t_start) >= max_seconds:
                        trigger_auto = True
                        break
                    if speech_seen and (now - last_voice) >= silence_seconds:
                        trigger_auto = True
                        break
            finally:
                if trigger_auto and on_auto_stop is not None:
                    try:
                        on_auto_stop()
                    except Exception:
                        pass

        self._thread = threading.Thread(target=_reader, daemon=True)
        self._thread.start()
        return True, f"Écoute active ({rec_name})..."

    def stop(self) -> Optional[Path]:
        """Stoppe la capture et écrit le WAV 16 kHz mono temporaire (None si trop court)."""
        with self._lock:
            self._active = False
            proc = self._proc
            self._proc = None
            th = self._thread
            self._thread = None

        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=0.5)
                except Exception:
                    pass
        if proc is not None and proc.stdout is not None:
            try:
                proc.stdout.close()
            except Exception:
                pass
        if th is not None and th is not threading.current_thread() and th.is_alive():
            th.join(timeout=0.8)

        with self._lock:
            pcm_bytes = bytes(self._frames)
            self._frames.clear()

        # Moins de 0,15 s à 16 kHz mono 16-bit (4800 octets) -> bruit/clic annulé
        if len(pcm_bytes) < 4800:
            return None

        aligned = len(pcm_bytes) - (len(pcm_bytes) % SAMPLE_WIDTH)
        pcm_bytes = pcm_bytes[:aligned]
        with tempfile.NamedTemporaryFile(prefix="pk_voice_", suffix=".wav", delete=False) as tf:
            out_wav = Path(tf.name)
        with wave.open(str(out_wav), "wb") as wf:
            wf.setnchannels(CHANNELS)
            wf.setsampwidth(SAMPLE_WIDTH)
            wf.setframerate(SAMPLE_RATE)
            wf.writeframes(pcm_bytes)
        return out_wav


def _transcribe_vosk(wav_path: Path) -> Optional[str]:
    model_dir = find_vosk_model()
    if model_dir is None or not _vosk_module_available():
        return None
    import vosk  # type: ignore

    if hasattr(vosk, "SetLogLevel"):
        vosk.SetLogLevel(-1)
    model = vosk.Model(str(model_dir))
    with wave.open(str(wav_path), "rb") as wf:
        rec = vosk.KaldiRecognizer(model, wf.getframerate())
        parts: List[str] = []
        while True:
            data = wf.readframes(4000)
            if not data:
                break
            if rec.AcceptWaveform(data):
                res = json.loads(rec.Result() or "{}")
                t = str(res.get("text") or "").strip()
                if t:
                    parts.append(t)
        fin = json.loads(rec.FinalResult() or "{}")
        t_fin = str(fin.get("text") or "").strip()
        if t_fin:
            parts.append(t_fin)
    txt = " ".join(parts).strip()
    return txt or None


def _transcribe_whisper(wav_path: Path, lang: str = "fr") -> Optional[str]:
    if _faster_whisper_available():
        from faster_whisper import WhisperModel  # type: ignore

        model = WhisperModel("tiny", device="cpu", compute_type="int8")
        segs, _ = model.transcribe(str(wav_path), language=lang)
        txt = " ".join(s.text.strip() for s in segs if getattr(s, "text", "").strip()).strip()
        return txt or None

    wh_bin = shutil.which("whisper") or shutil.which("whisper-cli")
    if wh_bin:
        out_dir = Path(tempfile.mkdtemp(prefix="pk_wh_"))
        try:
            proc = subprocess.run(
                [wh_bin, str(wav_path), "--language", lang, "--output_format", "txt", "--output_dir", str(out_dir)],
                capture_output=True,
                text=True,
                timeout=35,
            )
            if proc.returncode == 0:
                txt_file = out_dir / f"{wav_path.stem}.txt"
                if txt_file.is_file():
                    return txt_file.read_text(encoding="utf-8", errors="ignore").strip() or None
        except Exception:
            pass
        finally:
            shutil.rmtree(out_dir, ignore_errors=True)
    return None


def _extract_gemini_interaction_text(data: Dict[str, Any]) -> str:
    steps = data.get("steps")
    if isinstance(steps, list):
        parts: List[str] = []
        for step in steps:
            if isinstance(step, dict) and step.get("type") == "model_output":
                for item in (step.get("content") or []):
                    if isinstance(item, dict) and item.get("type") == "text" and item.get("text"):
                        parts.append(str(item["text"]))
        if parts:
            return " ".join(p.strip() for p in parts if p.strip()).strip()
    out_txt = data.get("output_text")
    if isinstance(out_txt, str) and out_txt.strip():
        return out_txt.strip()
    cands = data.get("candidates") or []
    parts_c = (cands[0].get("content") or {}).get("parts") or [] if cands else []
    return "".join(p.get("text", "") for p in parts_c if isinstance(p, dict)).strip()


def _transcribe_gemini(
    wav_path: Path,
    api_key: str,
    model: str = DEFAULT_GEMINI_STT_MODEL,
    lang: str = "fr",
) -> Tuple[bool, str]:
    b64_audio = base64.b64encode(wav_path.read_bytes()).decode("ascii")
    env_model = os.environ.get("PROJECT_K_GEMINI_STT_MODEL", "").strip()
    raw_m = (model or "").strip()
    if env_model:
        mdl = env_model
    elif raw_m and "transcribe" in raw_m:
        mdl = raw_m
    else:
        mdl = DEFAULT_GEMINI_STT_MODEL
    base_url = os.environ.get("PROJECT_K_GEMINI_BASE_URL", "https://generativelanguage.googleapis.com").rstrip("/")
    url = f"{base_url}/v1beta/interactions"
    lang_map = {"fr": "fr-FR", "en": "en-US", "es": "es-ES", "de": "de-DE"}
    raw_lang = (lang or "").strip()
    bcp47 = lang_map.get(raw_lang.lower(), raw_lang if "-" in raw_lang else "")
    t_cfg: Dict[str, Any] = {"mode": "smart"}
    if bcp47:
        t_cfg["language_codes"] = [bcp47]
    payload = {
        "model": mdl,
        "input": [{"type": "audio", "mime_type": "audio/wav", "data": b64_audio}],
        "generation_config": {"transcription_config": t_cfg},
        "store": False,
    }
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
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    txt = _extract_gemini_interaction_text(data)
    if not txt or txt.strip().upper() == "[SILENCE]":
        return False, "Aucune parole détectée."
    return True, txt


def _transcribe_openai_multipart(wav_path: Path, base_url: str, api_key: str = "", lang: str = "fr") -> Tuple[bool, str]:
    boundary = f"----pkvoice{uuid.uuid4().hex}"
    body = io.BytesIO()
    for k, v in (("model", "whisper-1"), ("language", lang)):
        body.write(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode("utf-8"))
    body.write(
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{wav_path.name}\"\r\n"
        "Content-Type: audio/wav\r\n\r\n".encode("utf-8")
    )
    body.write(wav_path.read_bytes())
    body.write(f"\r\n--{boundary}--\r\n".encode("utf-8"))

    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    url = f"{base_url.rstrip('/')}/audio/transcriptions"
    req = urllib.request.Request(url, data=body.getvalue(), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=25) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    txt = str(data.get("text") or "").strip()
    return (bool(txt), txt or "Aucune parole détectée.")


def _transcribe_agy(wav_path: Path, agy_bin: str) -> Tuple[bool, str]:
    prompt = (
        f"Écoute le fichier audio {wav_path} avec ton outil de lecture et réponds UNIQUEMENT "
        "par la transcription exacte de ce qui est dit (en français), sans guillemets ni explication. "
        "Si silence/inaudible, réponds [SILENCE]."
    )
    proc = subprocess.run(
        [
            agy_bin,
            "--output-format",
            "text",
            "--print-timeout",
            "25s",
            "--disable-slash-commands",
            "--model",
            "gemini-4-neon-medium",
            "-p",
            prompt,
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    txt = (proc.stdout or "").strip()
    if proc.returncode != 0 or not txt or txt.strip().upper() == "[SILENCE]":
        err = (proc.stderr or txt or "").strip()
        if "SILENCE" in err.upper() or not err:
            return False, "Aucune parole détectée."
        return False, err[:180]
    return True, txt


def transcribe_audio(wav_path: Path, ai_agent: Optional[Any] = None, lang: str = "fr") -> Tuple[bool, str, str]:
    """Transcrit un fichier WAV via Vosk local, Whisper local, Gemini API, OpenAI/Swarm ou `agy`."""
    if not wav_path.is_file() or wav_path.stat().st_size < 100:
        return False, "Fichier audio vide ou introuvable.", "none"

    try:
        v_txt = _transcribe_vosk(wav_path)
        if v_txt:
            return True, v_txt, "vosk"
    except Exception:
        pass

    try:
        w_txt = _transcribe_whisper(wav_path, lang=lang)
        if w_txt:
            return True, w_txt, "whisper"
    except Exception:
        pass

    cfg: Dict[str, Any] = {}
    if ai_agent is not None:
        try:
            cfg = ai_agent.get_ai_config()
        except Exception:
            cfg = {}

    prov = str(cfg.get("provider") or "gemini").lower()
    gem_key = str(cfg.get("api_key") or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()
    oai_key = str(cfg.get("openai_api_key") or cfg.get("api_key") or os.environ.get("OPENAI_API_KEY") or "").strip()
    oai_url = str(cfg.get("openai_base_url") or "https://api.openai.com/v1").strip()

    if prov == "gemini" and gem_key:
        try:
            ok, msg = _transcribe_gemini(wav_path, gem_key, lang=lang)
            return ok, msg, "gemini"
        except Exception as exc:
            return False, f"Erreur STT Gemini : {exc}", "gemini"

    if prov == "openai" and (oai_key or "127.0.0.1" in oai_url or "localhost" in oai_url):
        try:
            ok, msg = _transcribe_openai_multipart(wav_path, oai_url, oai_key, lang=lang)
            return ok, msg, "openai"
        except Exception as exc:
            return False, f"Erreur STT OpenAI/Swarm : {exc}", "openai"

    agy_bin = ai_agent.find_agy_bin() if (ai_agent is not None and hasattr(ai_agent, "find_agy_bin")) else shutil.which("agy")
    if prov == "agy" and agy_bin:
        try:
            ok, msg = _transcribe_agy(wav_path, agy_bin)
            return ok, msg, "agy"
        except Exception as exc:
            return False, f"Erreur STT `agy` : {exc}", "agy"

    if gem_key:
        try:
            ok, msg = _transcribe_gemini(wav_path, gem_key, lang=lang)
            return ok, msg, "gemini"
        except Exception:
            pass

    if agy_bin and os.environ.get("PROJECT_K_DRY_RUN") != "1":
        try:
            proc_st = subprocess.run([agy_bin, "login", "--status"], capture_output=True, text=True, timeout=2.5)
            if proc_st.returncode == 0:
                ok, msg = _transcribe_agy(wav_path, agy_bin)
                return ok, msg, "agy"
        except Exception:
            pass

    return (
        False,
        "Aucun moteur vocal disponible (installe python-vosk + modèle FR, ou connecte Google agy / clé Gemini).",
        "none",
    )


# ── Normalisation prosodique française & segmentation ─────────────────────


def clean_text_for_tts(text: str, max_chars: int = 900) -> str:
    """Nettoie markdown, URLs, symboles HUD et adapte les unités/abréviations à l'oral français."""
    s = str(text or "")
    s = re.sub(r"```.*?```", " Voici le bloc de code affiché à l'écran. ", s, flags=re.DOTALL)
    s = re.sub(r"\[PK_ACTION:\{.*?\}\]", " ", s, flags=re.DOTALL)
    s = re.sub(r"\[([^\]]+)\]\((?:https?|file)://[^)]+\)", r"\1", s)
    s = re.sub(r"https?://\S+", " ", s)
    s = re.sub(r"\bwww\.\S+", " ", s)
    s = re.sub(r"`([^`]+)`", r"\1", s)

    # Préserver les pauses de lignes et de puces
    lines: List[str] = []
    for raw_line in s.splitlines():
        ln = re.sub(r"^\s*(?:[-*•▪▸►]+|\#{1,6})\s+", "", raw_line).strip()
        if not ln:
            continue
        lines.append(ln)
    if lines:
        rebuilt: List[str] = []
        for idx, ln in enumerate(lines):
            if idx < len(lines) - 1 and ln[-1] not in ".!?;:…":
                rebuilt.append(ln + ".")
            else:
                rebuilt.append(ln)
        s = " ".join(rebuilt)
    else:
        s = ""

    # Expansions prosodiques naturelles en français
    s = re.sub(r"\bProject_[Kk]\b", "Project K", s)
    s = re.sub(r"(\d+)\s*%", r"\1 pour cent", s)
    s = re.sub(r"(\d+)\s*°C\b", r"\1 degrés", s)
    s = re.sub(r"(\d+)\s*Go\b", r"\1 gigaoctets", s)
    s = re.sub(r"(\d+)\s*Mo\b", r"\1 mégaoctets", s)
    s = re.sub(r"(\d+)\s*Ko\b", r"\1 kilooctets", s)
    s = re.sub(r"\bMÀJ\b", "mise à jour", s)
    s = s.replace("↔", " vers ")
    s = re.sub(r"→|->", ", ", s)
    s = re.sub(r"\s+&\s+", " et ", s)
    s = re.sub(r"(?<=[A-Za-zÀ-ÿ0-9])_(?=[A-Za-zÀ-ÿ0-9])", " ", s)

    # Retrait des glyphes HUD et emojis
    s = re.sub(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]+", " ", s)
    s = re.sub(r"[◈◆⚡✓×❯#*_`~>\[\]|╔╗╚╝═║─│•▪▸►🎙🔊🔇◎♪↵]+", " ", s)
    s = re.sub(r"\(\s*\)", " ", s)
    s = re.sub(r"\s+([,.;:!?])", r"\1", s)
    s = re.sub(r"([.!?…]){2,}", r"\1", s)
    s = re.sub(r"[,;]{2,}", ",", s)
    s = re.sub(r"\s+", " ", s).strip()

    if max_chars > 0 and len(s) > max_chars:
        window = s[:max_chars]
        # Cherche la dernière fin de phrase
        m_end = max((window.rfind(ch) for ch in (". ", "! ", "? ", "… ", "; ")), default=-1)
        if m_end >= int(max_chars * 0.45):
            s = window[: m_end + 1].strip()
        else:
            last_end = max((window.rfind(ch) for ch in (".", "!", "?", "…", ";")), default=-1)
            if last_end >= int(max_chars * 0.45):
                s = window[: last_end + 1].strip()
            else:
                sp = window.rfind(" ")
                s = (window[:sp] if sp > 0 else window).strip()
    return s


def split_tts_sentences(text: str, max_chunk: int = 240) -> List[str]:
    """Découpe un texte en segments naturels pour streaming/préchargement sans coupure abrupte."""
    src = re.sub(r"\s+", " ", str(text or "")).strip()
    if not src:
        return []
    raw_parts = [p.strip() for p in re.split(r"(?<=[.!?…])\s+", src) if p.strip()]
    # Découper les phrases trop longues sur ponctuation secondaire ou espace
    sized: List[str] = []
    for part in raw_parts:
        if len(part) <= max_chunk:
            sized.append(part)
            continue
        sub_parts = [sp.strip() for sp in re.split(r"(?<=[,;:])\s+", part) if sp.strip()]
        buf = ""
        for sp in sub_parts:
            if not buf:
                if len(sp) <= max_chunk:
                    buf = sp
                else:
                    words = sp.split()
                    cur = ""
                    for w in words:
                        cand = f"{cur} {w}".strip()
                        if len(cand) <= max_chunk or not cur:
                            cur = cand
                        else:
                            sized.append(cur)
                            cur = w
                    if cur:
                        buf = cur
            elif len(buf) + 1 + len(sp) <= max_chunk:
                buf = f"{buf} {sp}"
            else:
                sized.append(buf)
                buf = sp
        if buf:
            sized.append(buf)

    # Fusionner les micro-segments (< 35 caractères) avec la phrase suivante
    merged: List[str] = []
    i = 0
    while i < len(sized):
        cur = sized[i]
        while len(cur) < 35 and i + 1 < len(sized) and len(cur) + 1 + len(sized[i + 1]) <= max_chunk:
            i += 1
            cur = f"{cur} {sized[i]}"
        merged.append(cur)
        i += 1
    return merged


# ── Synthèse vocale multi-moteurs streaming & annulable ───────────────────


class VoiceSpeaker:
    """Synthèse vocale asynchrone streaming hybride (Edge HD / Gemini / OpenAI / Kokoro / Piper / eSpeak)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._procs: List[subprocess.Popen[Any]] = []
        self._speak_gen: int = 0
        self._speaking: bool = False
        self.last_engine_used: str = ""

    @property
    def is_speaking(self) -> bool:
        with self._lock:
            return self._speaking

    def _is_cancelled(self, gen_id: int) -> bool:
        with self._lock:
            return gen_id != self._speak_gen

    @staticmethod
    def _kill_proc(proc: subprocess.Popen[Any]) -> None:
        if proc.poll() is not None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=0.5)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=0.4)
            except Exception:
                pass

    def _register_proc(self, gen_id: int, proc: subprocess.Popen[Any]) -> bool:
        with self._lock:
            if gen_id != self._speak_gen:
                cancelled = True
            else:
                self._procs.append(proc)
                cancelled = False
        if cancelled:
            self._kill_proc(proc)
            return False
        return True

    def _unregister_proc(self, proc: subprocess.Popen[Any]) -> None:
        with self._lock:
            self._procs = [p for p in self._procs if p is not proc]

    def stop(self) -> None:
        with self._lock:
            self._speak_gen += 1
            self._speaking = False
            procs = list(self._procs)
            self._procs.clear()
        for proc in procs:
            self._kill_proc(proc)

    def _stream_bytes_to_player(
        self,
        gen_id: int,
        player_cmd: List[str],
        first_chunk: bytes,
        chunk_iter: Any,
        timeout_wait: float = 25.0,
    ) -> bool:
        if not first_chunk or self._is_cancelled(gen_id):
            return False
        proc_p = subprocess.Popen(
            player_cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if not self._register_proc(gen_id, proc_p):
            return False
        try:
            assert proc_p.stdin is not None
            proc_p.stdin.write(first_chunk)
            proc_p.stdin.flush()
            for chunk in chunk_iter:
                if self._is_cancelled(gen_id):
                    break
                if chunk:
                    proc_p.stdin.write(chunk)
                    proc_p.stdin.flush()
        except (BrokenPipeError, OSError):
            pass
        finally:
            if proc_p.stdin is not None:
                try:
                    proc_p.stdin.close()
                except Exception:
                    pass
            try:
                if not self._is_cancelled(gen_id):
                    proc_p.wait(timeout=timeout_wait)
            except Exception:
                self._kill_proc(proc_p)
            self._unregister_proc(proc_p)
        return not self._is_cancelled(gen_id)

    def _play_raw_pcm(self, gen_id: int, pcm_bytes: bytes, sample_rate: int = 24000) -> bool:
        player_cmd = _audio_player_for_raw_pcm(sample_rate)
        if not player_cmd or not pcm_bytes or self._is_cancelled(gen_id):
            return False
        return self._stream_bytes_to_player(gen_id, player_cmd, pcm_bytes, ())

    def _run_edge_stream(
        self,
        gen_id: int,
        spoken: str,
        preset: Dict[str, str],
        speed: float,
    ) -> bool:
        mode, cmd, env = _edge_tts_runtime()
        player_cmd = _audio_player_for_mp3()
        if mode is None or player_cmd is None or self._is_cancelled(gen_id):
            return False

        vname = preset["voice"] if preset["engine"] == "edge" else "fr-FR-RemyMultilingualNeural"
        rate_str = f"{int(round((speed - 1.0) * 100)):+d}%"
        pitch_str = preset.get("pitch", "+0Hz")

        if mode == "inproc":
            import asyncio
            import edge_tts  # type: ignore

            player_holder: List[subprocess.Popen[Any]] = []
            got_audio = False

            async def _stream_inproc() -> None:
                nonlocal got_audio
                comm = edge_tts.Communicate(spoken, vname, rate=rate_str, pitch=pitch_str)
                async for chunk in comm.stream():
                    if self._is_cancelled(gen_id):
                        break
                    if chunk.get("type") != "audio":
                        continue
                    data = chunk.get("data") or b""
                    if not data:
                        continue
                    if not player_holder:
                        proc_p = subprocess.Popen(
                            player_cmd,
                            stdin=subprocess.PIPE,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                        )
                        if not self._register_proc(gen_id, proc_p):
                            break
                        player_holder.append(proc_p)
                    got_audio = True
                    p_in = player_holder[0].stdin
                    if p_in is None:
                        break
                    try:
                        p_in.write(data)
                        p_in.flush()
                    except (BrokenPipeError, OSError):
                        break

            try:
                asyncio.run(_stream_inproc())
            except Exception:
                return False
            finally:
                if player_holder:
                    proc_p = player_holder[0]
                    if proc_p.stdin is not None:
                        try:
                            proc_p.stdin.close()
                        except Exception:
                            pass
                    try:
                        if not self._is_cancelled(gen_id):
                            proc_p.wait(timeout=25)
                    except Exception:
                        self._kill_proc(proc_p)
                    self._unregister_proc(proc_p)
            return got_audio

        if mode == "py_stream" and cmd:
            gen_proc = subprocess.Popen(
                [*cmd, "-c", _EDGE_STREAM_PY, vname, rate_str, pitch_str],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=env,
            )
            if not self._register_proc(gen_id, gen_proc):
                return False
            try:
                assert gen_proc.stdin is not None and gen_proc.stdout is not None
                try:
                    gen_proc.stdin.write(spoken.encode("utf-8"))
                    gen_proc.stdin.close()
                except (BrokenPipeError, OSError):
                    pass

                first = bytearray()
                while len(first) < 64 and not self._is_cancelled(gen_id):
                    part = gen_proc.stdout.read(4096)
                    if not part:
                        break
                    first.extend(part)
                if len(first) < 64 or self._is_cancelled(gen_id):
                    return False

                def _iter_edge() -> Any:
                    assert gen_proc.stdout is not None
                    while not self._is_cancelled(gen_id):
                        blk = gen_proc.stdout.read(4096)
                        if not blk:
                            break
                        yield blk

                ok = self._stream_bytes_to_player(gen_id, player_cmd, bytes(first), _iter_edge())
                return ok
            except Exception:
                return False
            finally:
                try:
                    gen_proc.wait(timeout=3.0)
                except Exception:
                    self._kill_proc(gen_proc)
                if gen_proc.stdout is not None:
                    try:
                        gen_proc.stdout.close()
                    except Exception:
                        pass
                self._unregister_proc(gen_proc)

        if mode == "cli" and cmd:
            out_mp3 = Path(tempfile.gettempdir()) / f"pk_edge_{os.getpid()}_{uuid.uuid4().hex[:6]}.mp3"
            try:
                gen = subprocess.Popen(
                    [*cmd, "--voice", vname, f"--rate={rate_str}", f"--pitch={pitch_str}", "--text", spoken, "--write-media", str(out_mp3)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    env=env,
                )
                if not self._register_proc(gen_id, gen):
                    return False
                try:
                    gen.wait(timeout=15.0)
                finally:
                    self._unregister_proc(gen)
                if gen.returncode != 0 or self._is_cancelled(gen_id) or not out_mp3.is_file() or out_mp3.stat().st_size < 128:
                    return False
                with open(out_mp3, "rb") as f:
                    first_b = f.read(4096)
                    if not first_b:
                        return False

                    def _iter_file() -> Any:
                        while not self._is_cancelled(gen_id):
                            blk = f.read(4096)
                            if not blk:
                                break
                            yield blk

                    return self._stream_bytes_to_player(gen_id, player_cmd, first_b, _iter_file())
            except Exception:
                return False
            finally:
                out_mp3.unlink(missing_ok=True)
        return False

    def _gemini_fetch_pcm(
        self,
        chunk_text: str,
        api_key: str,
        voice_name: str,
        style_prompt: str,
    ) -> Optional[Tuple[bytes, int]]:
        env_model = os.environ.get("PROJECT_K_GEMINI_TTS_MODEL", "").strip()
        models = (env_model,) if env_model else DEFAULT_GEMINI_TTS_MODELS
        base_url = os.environ.get("PROJECT_K_GEMINI_BASE_URL", "https://generativelanguage.googleapis.com").rstrip("/")
        text_item: Dict[str, Any] = {"type": "text", "text": chunk_text}
        clean_style = (style_prompt or "").strip().rstrip(" :")
        if clean_style:
            text_item["annotations"] = [{"type": "speech_metadata", "style": clean_style}]
        for mdl in models:
            url = f"{base_url}/v1beta/interactions"
            payload = {
                "model": mdl,
                "input": [{"type": "user_input", "content": [text_item]}],
                "response_format": {"type": "audio"},
                "generation_config": {"speech_config": [{"voice": voice_name}]},
                "store": False,
            }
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
            try:
                with urllib.request.urlopen(req, timeout=18) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                b64 = ""
                mime = ""
                steps = data.get("steps")
                if isinstance(steps, list):
                    for step in reversed(steps):
                        if not isinstance(step, dict) or step.get("type") != "model_output":
                            continue
                        for item in reversed(step.get("content") or []):
                            if isinstance(item, dict) and item.get("type") == "audio" and item.get("data"):
                                b64 = str(item.get("data") or "")
                                mime = str(item.get("mime_type") or item.get("mimeType") or "")
                                break
                        if b64:
                            break
                if not b64:
                    cands = data.get("candidates") or []
                    parts = (cands[0].get("content") or {}).get("parts") or [] if cands else []
                    for p in parts:
                        if not isinstance(p, dict):
                            continue
                        inl = p.get("inlineData") or p.get("inline_data") or {}
                        cand_b64 = inl.get("data") or ""
                        if cand_b64:
                            b64 = str(cand_b64)
                            mime = str(inl.get("mimeType") or inl.get("mime_type") or "")
                            break
                if not b64:
                    continue
                raw = base64.b64decode(b64)
                rate = 24000
                if raw[:4] == b"RIFF" and b"WAVE" in raw[:16]:
                    try:
                        with wave.open(io.BytesIO(raw), "rb") as wf:
                            sr = int(wf.getframerate())
                            if 8000 <= sr <= 48000:
                                rate = sr
                            pcm = wf.readframes(wf.getnframes())
                        return pcm, rate
                    except Exception:
                        raw = strip_wav_header(raw)
                m_rate = re.search(r"rate=(\d+)", mime)
                if m_rate:
                    try:
                        parsed_r = int(m_rate.group(1))
                        if 8000 <= parsed_r <= 48000:
                            rate = parsed_r
                    except ValueError:
                        pass
                return raw, rate
            except Exception:
                continue
        return None

    def _run_gemini_tts(
        self,
        gen_id: int,
        spoken: str,
        preset: Dict[str, str],
        ai_agent: Optional[Any],
    ) -> bool:
        api_key = _extract_ai_credentials(ai_agent)["gemini_key"]
        if not api_key or _audio_player_for_raw_pcm(24000) is None or self._is_cancelled(gen_id):
            return False
        chunks = split_tts_sentences(spoken, max_chunk=240)
        if not chunks:
            return False
        vname = preset["voice"] if preset["engine"] == "gemini" else "Charon"
        style_p = preset.get("style", "Parle en français naturel, posé et chaleureux :")
        played_any = False
        with ThreadPoolExecutor(max_workers=1) as pool:
            next_fut = pool.submit(self._gemini_fetch_pcm, chunks[0], api_key, vname, style_p)
            for idx in range(len(chunks)):
                if self._is_cancelled(gen_id):
                    break
                try:
                    item = next_fut.result(timeout=20)
                except Exception:
                    item = None
                if idx + 1 < len(chunks) and not self._is_cancelled(gen_id):
                    next_fut = pool.submit(self._gemini_fetch_pcm, chunks[idx + 1], api_key, vname, style_p)
                if item is None:
                    if not played_any:
                        return False
                    continue
                pcm, rate = item
                if not pcm:
                    continue
                if self._play_raw_pcm(gen_id, pcm, sample_rate=rate):
                    played_any = True
        return played_any

    def _run_openai_tts(
        self,
        gen_id: int,
        spoken: str,
        preset: Dict[str, str],
        speed: float,
        ai_agent: Optional[Any],
    ) -> bool:
        if not _has_openai_tts_backend(ai_agent):
            return False
        player_cmd = _audio_player_for_mp3()
        if player_cmd is None or self._is_cancelled(gen_id):
            return False
        creds = _extract_ai_credentials(ai_agent)
        base_url = creds["openai_url"].rstrip("/")
        api_key = creds["openai_key"]
        vname = preset["voice"] if preset["engine"] == "openai" else "nova"
        url = f"{base_url}/audio/speech"

        for model_name in ("gpt-4o-mini-tts", "tts-1"):
            if self._is_cancelled(gen_id):
                return False
            payload = {
                "model": model_name,
                "voice": vname,
                "input": spoken,
                "speed": speed,
                "response_format": "mp3",
            }
            headers = {"Content-Type": "application/json"}
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"
            req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    first = bytearray()
                    while len(first) < 64 and not self._is_cancelled(gen_id):
                        part = resp.read(4096)
                        if not part:
                            break
                        first.extend(part)
                    if len(first) < 64 or self._is_cancelled(gen_id):
                        continue

                    def _iter_http() -> Any:
                        while not self._is_cancelled(gen_id):
                            blk = resp.read(4096)
                            if not blk:
                                break
                            yield blk

                    return self._stream_bytes_to_player(gen_id, player_cmd, bytes(first), _iter_http())
            except urllib.error.HTTPError as exc:
                if exc.code in (400, 404) and model_name == "gpt-4o-mini-tts":
                    continue
                return False
            except Exception:
                return False
        return False

    def _run_kokoro_local(
        self,
        gen_id: int,
        spoken: str,
        preset: Dict[str, str],
        speed: float,
    ) -> bool:
        files = _find_kokoro_files()
        cmd, env = _kokoro_runtime()
        player_cmd = _audio_player_for_raw_pcm(24000)
        if files is None or cmd is None or player_cmd is None or self._is_cancelled(gen_id):
            return False
        onnx_p, voices_p = files
        vname = preset["voice"] if preset["engine"] == "kokoro" else "ff_siwis"
        gen_proc = subprocess.Popen(
            [*cmd, "-c", _KOKORO_STREAM_PY, str(onnx_p), str(voices_p), vname, f"{speed:.2f}"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
        )
        if not self._register_proc(gen_id, gen_proc):
            return False
        try:
            assert gen_proc.stdin is not None and gen_proc.stdout is not None
            try:
                gen_proc.stdin.write(spoken.encode("utf-8"))
                gen_proc.stdin.close()
            except (BrokenPipeError, OSError):
                pass
            first = bytearray()
            while len(first) < 64 and not self._is_cancelled(gen_id):
                part = gen_proc.stdout.read(4096)
                if not part:
                    break
                first.extend(part)
            if len(first) < 64 or self._is_cancelled(gen_id):
                return False

            def _iter_k() -> Any:
                assert gen_proc.stdout is not None
                while not self._is_cancelled(gen_id):
                    blk = gen_proc.stdout.read(4096)
                    if not blk:
                        break
                    yield blk

            return self._stream_bytes_to_player(gen_id, player_cmd, bytes(first), _iter_k())
        except Exception:
            return False
        finally:
            try:
                gen_proc.wait(timeout=3.0)
            except Exception:
                self._kill_proc(gen_proc)
            if gen_proc.stdout is not None:
                try:
                    gen_proc.stdout.close()
                except Exception:
                    pass
            self._unregister_proc(gen_proc)

    def _run_piper_local(
        self,
        gen_id: int,
        spoken: str,
        preset: Dict[str, str],
        speed: float,
    ) -> bool:
        piper_cmd, env = _piper_runtime()
        if piper_cmd is None or self._is_cancelled(gen_id):
            return False
        vname = preset["voice"] if preset["engine"] == "piper" else "fr_FR-siwis-medium"
        onnx_p = _find_piper_model(vname)
        if onnx_p is None:
            return False
        sample_rate = _read_piper_sample_rate(onnx_p)
        player_cmd = _audio_player_for_raw_pcm(sample_rate)
        if player_cmd is None:
            return False

        base_ls = float(preset.get("length_scale", "1.03") or "1.03")
        length_scale = max(0.70, min(1.35, base_ls / max(0.5, speed)))
        cmd_variants = [
            [*piper_cmd, "--model", str(onnx_p), "--length-scale", f"{length_scale:.3f}", "--sentence-silence", "0.25", "--output-raw"],
            [*piper_cmd, "--model", str(onnx_p), "--output-raw"],
        ]

        for full_cmd in cmd_variants:
            if self._is_cancelled(gen_id):
                return False
            gen_proc = subprocess.Popen(
                full_cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=env,
            )
            if not self._register_proc(gen_id, gen_proc):
                return False
            try:
                assert gen_proc.stdin is not None and gen_proc.stdout is not None
                try:
                    gen_proc.stdin.write(spoken.encode("utf-8"))
                    gen_proc.stdin.close()
                except (BrokenPipeError, OSError):
                    pass
                first = bytearray()
                while len(first) < 64 and not self._is_cancelled(gen_id):
                    part = gen_proc.stdout.read(4096)
                    if not part:
                        break
                    first.extend(part)
                if len(first) < 64:
                    continue

                def _iter_piper() -> Any:
                    assert gen_proc.stdout is not None
                    while not self._is_cancelled(gen_id):
                        blk = gen_proc.stdout.read(4096)
                        if not blk:
                            break
                        yield blk

                return self._stream_bytes_to_player(gen_id, player_cmd, bytes(first), _iter_piper())
            except Exception:
                continue
            finally:
                try:
                    gen_proc.wait(timeout=3.0)
                except Exception:
                    self._kill_proc(gen_proc)
                if gen_proc.stdout is not None:
                    try:
                        gen_proc.stdout.close()
                    except Exception:
                        pass
                self._unregister_proc(gen_proc)
        return False

    def _run_espeak_fallback(
        self,
        gen_id: int,
        spoken: str,
        preset: Dict[str, str],
        lang: str,
        speed: float,
    ) -> bool:
        if self._is_cancelled(gen_id):
            return False
        cmd: Optional[List[str]] = None
        if shutil.which("espeak-ng"):
            es_v = preset["voice"] if preset["engine"] == "espeak" else "fr+f3"
            rate_wpm = str(int(max(110, min(260, round(158 * speed)))))
            cmd = ["espeak-ng", "-v", es_v, "-p", "44", "-s", rate_wpm, spoken]
        elif shutil.which("spd-say"):
            cmd = ["spd-say", "-l", lang, "-w", spoken]
        if not cmd:
            return False
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if not self._register_proc(gen_id, proc):
            return False
        try:
            proc.wait(timeout=20)
            return not self._is_cancelled(gen_id)
        except Exception:
            self._kill_proc(proc)
            return False
        finally:
            self._unregister_proc(proc)

    @staticmethod
    def _cascade_order(engine: str) -> List[str]:
        orders: Dict[str, List[str]] = {
            "edge": ["edge", "gemini", "kokoro", "piper", "espeak"],
            "gemini": ["gemini", "edge", "kokoro", "piper", "espeak"],
            "openai": ["openai", "edge", "kokoro", "piper", "espeak"],
            "kokoro": ["kokoro", "piper", "edge", "espeak"],
            "piper": ["piper", "kokoro", "edge", "espeak"],
            "espeak": ["espeak"],
        }
        return list(orders.get(engine, orders["edge"]))

    def preview_voice(
        self,
        voice_id: str,
        ai_agent: Optional[Any] = None,
        on_done: Optional[Callable[[], None]] = None,
        on_engine: Optional[Callable[[str], None]] = None,
    ) -> bool:
        preset = get_voice_preset(voice_id)
        short_name = preset["label"].split(" ")[0]
        sample = f"Bonjour, je suis {short_name}. Le système Project K est prêt et à votre écoute."
        return self.speak(
            sample,
            lang="fr",
            on_done=on_done,
            voice_id=preset["id"],
            ai_agent=ai_agent,
            on_engine=on_engine,
        )

    def speak(
        self,
        text: str,
        lang: str = "fr",
        on_done: Optional[Callable[[], None]] = None,
        voice_id: Optional[str] = None,
        ai_agent: Optional[Any] = None,
        speed: Optional[float] = None,
        on_engine: Optional[Callable[[str], None]] = None,
    ) -> bool:
        spoken = clean_text_for_tts(text)
        if not spoken or os.environ.get("PROJECT_K_DRY_RUN") == "1":
            if on_done is not None:
                on_done()
            return False

        settings = get_voice_settings()
        preset = get_voice_preset(voice_id or str(settings["voice_id"]))
        spd = _clamp_speed(speed if speed is not None else settings["speed"])

        self.stop()
        with self._lock:
            gen_id = self._speak_gen
            self._speaking = True
            self.last_engine_used = ""

        def _notify_engine(eng: str) -> None:
            with self._lock:
                if gen_id != self._speak_gen:
                    return
                self.last_engine_used = eng
            if on_engine is not None:
                try:
                    on_engine(eng)
                except Exception:
                    pass

        def _run() -> None:
            try:
                for eng in self._cascade_order(preset["engine"]):
                    if self._is_cancelled(gen_id):
                        return
                    ok = False
                    if eng == "edge":
                        ok = self._run_edge_stream(gen_id, spoken, preset, spd)
                    elif eng == "gemini":
                        ok = self._run_gemini_tts(gen_id, spoken, preset, ai_agent)
                    elif eng == "openai":
                        ok = self._run_openai_tts(gen_id, spoken, preset, spd, ai_agent)
                    elif eng == "kokoro":
                        ok = self._run_kokoro_local(gen_id, spoken, preset, spd)
                    elif eng == "piper":
                        ok = self._run_piper_local(gen_id, spoken, preset, spd)
                    elif eng == "espeak":
                        ok = self._run_espeak_fallback(gen_id, spoken, preset, lang, spd)
                    if ok:
                        _notify_engine(eng)
                        return
            except Exception:
                pass
            finally:
                with self._lock:
                    if gen_id == self._speak_gen:
                        self._speaking = False
                        procs_left = list(self._procs)
                        self._procs.clear()
                    else:
                        procs_left = []
                for p in procs_left:
                    self._kill_proc(p)
                if on_done is not None:
                    try:
                        on_done()
                    except Exception:
                        pass

        threading.Thread(target=_run, daemon=True).start()
        return True


def _run_self_test() -> int:
    silence = b"\x00\x00" * 100
    assert compute_pcm16_rms(silence) == 0.0
    loud = struct.pack("<h", 16384) * 100
    assert 0.45 <= compute_pcm16_rms(loud) <= 0.55

    pcm_payload = struct.pack("<hh", 100, -100) * 10
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(pcm_payload)
    stripped = strip_wav_header(buf.getvalue())
    assert stripped == pcm_payload, (len(stripped), len(pcm_payload))

    cleaned = clean_text_for_tts(
        "◈ **Project_K** [Doc](https://example.com) à 42% (262 Mo) [PK_ACTION:{\"tool\":\"get_status\"}] OK"
    )
    assert "Project K" in cleaned and "Doc" in cleaned and "42 pour cent" in cleaned and "262 mégaoctets" in cleaned
    assert "PK_ACTION" not in cleaned and "http" not in cleaned

    segs = split_tts_sentences("OK. Voici une phrase complète de test. Et encore une troisième phrase.")
    assert len(segs) >= 1
    assert get_voice_preset(DEFAULT_VOICE_ID)["engine"] == "edge"
    _ = detect_recorder()
    _ = detect_tts()
    print("VOICE SELF-TEST OK")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Project_K — Module Vocal (STT / TTS Neuronal)")
    parser.add_argument("--self-test", "--check", dest="self_test", action="store_true")
    parser.add_argument("--install-vosk-fr", action="store_true", help="Installer le modèle Vosk français hors-ligne")
    parser.add_argument("--install-neural", action="store_true", help="Installer Edge-TTS HD (+ Piper FR optionnel)")
    parser.add_argument("--install-piper-fr", nargs="?", const="fr_FR-siwis-medium", help="Installer Piper et un modèle FR ONNX")
    parser.add_argument("--voice", default=None, help="ID de voix (ex: edge:fr-FR-RemyMultilingualNeural)")
    parser.add_argument("--status", action="store_true", help="Afficher le diagnostic détaillé STT/TTS")
    parser.add_argument("--speak", default=None, help="Lire une phrase à voix haute avec la cascade neuronale")
    args = parser.parse_args(argv)

    if args.self_test:
        return _run_self_test()
    if args.install_vosk_fr:
        ok, msg = install_vosk_fr_model(progress_cb=print)
        print(msg)
        return 0 if ok else 1
    if args.install_neural:
        ok, msg = install_neural_voice_stack(include_offline_piper=True, progress_cb=print)
        print(msg)
        return 0 if ok else 1
    if args.install_piper_fr:
        ok, msg = install_piper_fr_voice(voice_name=str(args.install_piper_fr), progress_cb=print)
        print(msg)
        return 0 if ok else 1
    if args.voice:
        saved = set_selected_voice(args.voice)
        print(f"Voix active : {saved}")
        if args.speak is None and not args.status:
            return 0
    if args.speak is not None:
        done = threading.Event()
        sp = VoiceSpeaker()
        used: List[str] = []
        started = sp.speak(args.speak, voice_id=args.voice, on_done=done.set, on_engine=used.append)
        if started:
            done.wait(timeout=35)
        print(json.dumps({"spoken": started, "engine": used[0] if used else sp.last_engine_used}, ensure_ascii=False))
        return 0 if started else 1
    if args.status:
        payload = get_tts_status()
        payload["recorder"] = (detect_recorder() or ("none", []))[0]
        payload["vosk_dir"] = str(find_vosk_model() or "")
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0
    print(json.dumps({"recorder": (detect_recorder() or ("none", []))[0], "tts": detect_tts(), "vosk_dir": str(find_vosk_model() or "")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
