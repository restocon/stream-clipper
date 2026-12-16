"""Озвучка роликов раздела «Футбол» (ElevenLabs) с кэшем на диске: одинаковые фразы
(«Gol do Flamengo!») не тратят кредиты повторно."""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys

import numpy as np

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

DEFAULT_VOICE = "TX3LPaxmHKxFdv7VOQHJ"  # Liam — энергичный, хорошо звучит как диктор
SR = 44100


class NoVoiceKey(ValueError):
    pass


def voice_cfg(settings: dict, data_dir: str | None = None, required=True):
    key = (settings.get("eleven_key") or "").strip()
    if not key:
        if required:
            raise NoVoiceKey("Нет ключа ElevenLabs — без него не будет голоса. Вставь ключ в блоке «Голос» "
                             "(elevenlabs.io → Developers → API Keys) или сними галочку «С голосом».")
        return None
    return {"key": key, "voice": settings.get("news_voice") or settings.get("eleven_voice") or DEFAULT_VOICE,
            "quality": settings.get("foot_voice_quality") or "eco",
            "cache": os.path.join(data_dir, "football", "tts_cache") if data_dir else None}


def _decode(mp3_bytes, speed=1.0):
    af = ["-af", f"atempo={speed:.3f}"] if abs(speed - 1) > 0.01 else []
    p = subprocess.run(["ffmpeg", "-v", "error", "-i", "pipe:0", *af, "-ac", "1", "-ar", str(SR), "-f", "f32le", "pipe:1"],
                       input=mp3_bytes, capture_output=True,
                       **({"creationflags": 0x08000000} if os.name == "nt" else {}))
    if p.returncode != 0:
        raise RuntimeError("не удалось декодировать озвучку")
    return np.frombuffer(p.stdout, np.float32).copy()


def say(text: str, cfg: dict, lang: str = "pt", with_words=False):
    """Фраза -> (моно float32 44.1 кГц, слова с таймингами). Кэширует mp3 и тайминги."""
    import json
    from clipper import voiceover as vo
    h = hashlib.sha1(f"{cfg['voice']}|{cfg['quality']}|{lang}|{text}".encode("utf-8")).hexdigest()[:20]
    mp3 = words = None
    if cfg.get("cache"):
        os.makedirs(cfg["cache"], exist_ok=True)
        pm, pj = os.path.join(cfg["cache"], h + ".mp3"), os.path.join(cfg["cache"], h + ".json")
        if os.path.isfile(pm) and os.path.isfile(pj):
            with open(pm, "rb") as f:
                mp3 = f.read()
            with open(pj, encoding="utf-8") as f:
                words = json.load(f)
    if mp3 is None:
        mp3, words = vo.tts(text, cfg["voice"], cfg["quality"], lang, cfg["key"])
        if cfg.get("cache"):
            with open(pm, "wb") as f:
                f.write(mp3)
            with open(pj, "w", encoding="utf-8") as f:
                json.dump(words, f)
    return _decode(mp3), words


def mix_in(track: np.ndarray, clip: np.ndarray, t: float, gain=1.0):
    i = int(t * SR)
    if i >= len(track):
        return track
    j = min(len(track), i + len(clip))
    track[i:j] += clip[: j - i] * gain
    return track
