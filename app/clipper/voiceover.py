"""Дешёвая локализация: в ElevenLabs уходит только текст, а не видео.

Шаги: речь из ролика распознаём у себя (Whisper) → делим на фразы → переводим (Google бесплатно или Claude,
если есть ключ) → каждую фразу озвучиваем готовым голосом ElevenLabs (0,5–1 кредит за символ) → ставим фразы
на их места по времени → голос стримера убираем нейросетью на компьютере, фон игры и музыка остаются.
Субтитры на новом языке строим по точным таймингам озвучки."""
import base64
import json
import math
import os
import re
import urllib.error
import urllib.parse
import urllib.request

import numpy as np

from .localize import API, DubError, _req
from .utils import log, run_proc, check_cancel

SR = 44100

# Готовые голоса ElevenLabs — доступны на любом тарифе, говорят на всех языках.
VOICES = [
    ("nPczCjzI2devNBz1zQrb", "Brian", "мужской, глубокий"),
    ("TX3LPaxmHKxFdv7VOQHJ", "Liam", "мужской, молодой, энергичный"),
    ("IKne3meq5aSn9XLyUdCD", "Charlie", "мужской, бодрый"),
    ("cjVigY5qzO86Huf0OWal", "Eric", "мужской, дружелюбный"),
    ("iP95p4xoKVk53GoZ742B", "Chris", "мужской, простой"),
    ("pNInz6obpgDQGcFmaJgB", "Adam", "мужской, низкий"),
    ("onwK4e9ZLuTAKqWW03F9", "Daniel", "мужской, спокойный"),
    ("JBFqnCBsd6RMkjVDRZzb", "George", "мужской, тёплый"),
    ("cgSgspJ2msm6clMCkdW9", "Jessica", "женский, энергичный"),
    ("FGY2WhTYpPnrIDTdsKH5", "Laura", "женский, яркий"),
    ("EXAVITQu4vr4xnSDxMaL", "Sarah", "женский, мягкий"),
    ("XrExE9yKIg1WjnnlVkGX", "Matilda", "женский, дружелюбный"),
    ("pFZP5JQG7iQjIQuC4Bku", "Lily", "женский, тёплый"),
]
# качество → (модель, кредитов за символ)
MODELS = {"eco": ("eleven_flash_v2_5", 0.5), "hq": ("eleven_multilingual_v2", 1.0)}
LANG_NAMES = {"pt": "португальский", "es": "испанский", "en": "английский", "de": "немецкий", "fr": "французский",
              "it": "итальянский", "pl": "польский", "tr": "турецкий", "uk": "украинский", "kk": "казахский",
              "id": "индонезийский", "vi": "вьетнамский", "hi": "хинди", "ru": "русский"}
MAX_SPEEDUP = 1.3       # насколько можно ускорить фразу, чтобы она влезла в своё место


def base_lang(target):
    return (target or "en").split("-")[0].lower()


# ---------------------------------------------------------------- фразы
def phrases(words, max_len=10.0, gap=0.6):
    """Слова → фразы [{start, end, text}]: режем по паузам, по концу предложения и по длине."""
    out, cur = [], []
    for w in words or []:
        t = (w.get("word") or "").strip()
        if not t:
            continue
        if cur:
            prev = cur[-1]
            dur = prev["end"] - cur[0]["start"]
            if (w["start"] - prev["end"] > gap or dur > max_len or
                    (prev["word"].strip().endswith((".", "!", "?", "…")) and dur > 1.2)):
                out.append(cur)
                cur = []
        cur.append(w)
    if cur:
        out.append(cur)
    res = []
    for g in out:
        text = " ".join(x["word"].strip() for x in g).strip()
        if re.search(r"\w", text):
            res.append({"start": float(g[0]["start"]), "end": float(g[-1]["end"]), "text": text})
    return res


# ---------------------------------------------------------------- перевод
def _google(text, src, tl):
    q = urllib.parse.urlencode({"client": "gtx", "sl": src or "auto", "tl": tl, "dt": "t", "q": text})
    req = urllib.request.Request("https://translate.googleapis.com/translate_a/single?" + q,
                                 headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.loads(r.read().decode("utf-8"))
    return "".join(part[0] for part in (data[0] or []) if part and part[0]).strip()


def _claude(texts, src, target, country, key, model):
    import anthropic
    client = anthropic.Anthropic(api_key=key)
    lang = LANG_NAMES.get(base_lang(target), target)
    prompt = (f"Переведи реплики стримера на {lang} язык так, как говорят в стране «{country}» ({target}). "
              "Живая разговорная речь, сленг стримеров и геймеров этой страны, без дословности. "
              "Каждая реплика будет озвучена поверх видео в то же время, поэтому перевод должен быть не длиннее "
              "оригинала — лучше чуть короче. Сохрани количество и порядок реплик.\n"
              f"Ответь ТОЛЬКО JSON-массивом из {len(texts)} строк.\n\n" + json.dumps(texts, ensure_ascii=False))
    resp = client.messages.create(model=model, max_tokens=4000, messages=[{"role": "user", "content": prompt}])
    text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
    m = re.search(r"\[.*\]", text, re.S)
    arr = json.loads(m.group(0)) if m else []
    if len(arr) != len(texts) or not all(isinstance(x, str) for x in arr):
        raise ValueError("Claude вернул не то количество реплик")
    return [x.strip() for x in arr]


DEEPL_TARGET = {"pt-BR": "PT-BR", "pt-PT": "PT-PT", "en": "EN-US", "es-AR": "ES-419", "es-MX": "ES-419",
                "es-CL": "ES-419", "es-ES": "ES"}


def _deepl(texts, src, target, key):
    """DeepL API (Free — ключ оканчивается на :fx, 500 000 символов в месяц бесплатно)."""
    host = "https://api-free.deepl.com" if key.strip().endswith(":fx") else "https://api.deepl.com"
    tl = DEEPL_TARGET.get(target) or base_lang(target).upper()
    out = []
    for i in range(0, len(texts), 40):
        body = {"text": texts[i:i + 40], "target_lang": tl, "formality": "prefer_less",
                "context": "Живая речь стримера во время игры, разговорный стиль."}
        if src:
            body["source_lang"] = base_lang(src).upper()
        req = urllib.request.Request(host + "/v2/translate", data=json.dumps(body).encode("utf-8"), method="POST",
                                     headers={"Authorization": "DeepL-Auth-Key " + key.strip(),
                                              "Content-Type": "application/json", "User-Agent": "ContentFarm"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                data = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            msg = {403: "DeepL не принял ключ — проверь его", 456: "в DeepL закончились бесплатные символы на этот месяц",
                   400: "DeepL не поддерживает этот язык"}.get(e.code, f"ошибка DeepL {e.code}")
            raise RuntimeError(msg)
        out += [t.get("text", "").strip() for t in data.get("translations") or []]
    if len(out) != len(texts):
        raise RuntimeError("DeepL вернул не все фразы")
    return out


def translate(texts, src, target, country, ai_key=None, ai_model=None, engine="auto", deepl_key=None):
    """engine: auto (DeepL → Claude → Google, что есть) | deepl | claude | google."""
    if engine in ("auto", "deepl") and deepl_key:
        try:
            out = _deepl(texts, src, target, deepl_key)
            log("Перевод: DeepL")
            return out
        except Exception as e:
            log(f"DeepL не перевёл ({str(e)[:90]}) — пробую дальше")
    if engine in ("auto", "claude") and ai_key:
        try:
            out = _claude(texts, src, target, country, ai_key, ai_model)
            log("Перевод: Claude")
            return out
        except Exception as e:
            log(f"Claude не перевёл ({str(e)[:80]}) — перевожу через Google")
    tl = target if target in ("pt-PT",) else base_lang(target)
    out = []
    for t in texts:
        check_cancel()
        try:
            out.append(_google(t, src, tl) or t)
        except Exception as e:
            raise DubError(f"Не получилось перевести текст (Google Translate): {str(e)[:120]}")
    log("Перевод: Google Translate")
    return out


# ---------------------------------------------------------------- ElevenLabs
def credits_left(key):
    try:
        s = _req("GET", "/v1/user/subscription", key, timeout=30)
        return int(s.get("character_limit", 0)) - int(s.get("character_count", 0))
    except Exception:
        return None


def list_voices(key):
    """Голоса аккаунта (готовые + свои). Если не вышло — встроенный список."""
    base = [{"id": v, "name": n, "desc": d} for v, n, d in VOICES]
    if not key:
        return base
    try:
        data = _req("GET", "/v1/voices", key, timeout=30)
    except Exception:
        return base
    seen, out = set(), []
    for v in data.get("voices") or []:
        lab = v.get("labels") or {}
        desc = ", ".join(x for x in (lab.get("gender"), lab.get("age"), lab.get("descriptive") or lab.get("description"),
                                     lab.get("accent")) if x)
        if v.get("category") not in ("premade", None):
            desc = (desc + ", " if desc else "") + "твой голос"
        out.append({"id": v["voice_id"], "name": v.get("name") or v["voice_id"], "desc": desc})
        seen.add(v["voice_id"])
    return out + [b for b in base if b["id"] not in seen] if out else base


def tts(text, voice, quality, target, key):
    """Озвучка одной фразы → (mp3 bytes, слова [{word, start, end}] в секундах от начала фразы)."""
    model = MODELS.get(quality, MODELS["eco"])[0]
    body = {"text": text, "model_id": model,
            "voice_settings": {"stability": 0.45, "similarity_boost": 0.8, "style": 0.25, "use_speaker_boost": True}}
    if model == "eleven_flash_v2_5":
        body["language_code"] = base_lang(target)
    data = _req("POST", f"/v1/text-to-speech/{voice}/with-timestamps?output_format=mp3_44100_128", key,
                json.dumps(body).encode("utf-8"), {"Content-Type": "application/json"}, timeout=180)
    audio = base64.b64decode(data.get("audio_base64") or "")
    if not audio:
        raise DubError("ElevenLabs вернул пустую озвучку")
    al = data.get("alignment") or data.get("normalized_alignment") or {}
    chars, st, en = al.get("characters") or [], al.get("character_start_times_seconds") or [], \
        al.get("character_end_times_seconds") or []
    words, cur, a, b = [], "", None, None
    for ch, s, e in zip(chars, st, en):
        if ch.isspace():
            if cur:
                words.append({"word": " " + cur, "start": a, "end": b})
            cur, a = "", None
            continue
        if a is None:
            a = s
        cur += ch
        b = e
    if cur:
        words.append({"word": " " + cur, "start": a, "end": b})
    return audio, words


def _decode(mp3_path, speed=1.0):
    af = []
    s = speed
    while s > 2.0:
        af.append("atempo=2.0")
        s /= 2.0
    if abs(s - 1.0) > 0.005:
        af.append(f"atempo={s:.4f}")
    cmd = ["ffmpeg", "-v", "error", "-i", mp3_path]
    if af:
        cmd += ["-af", ",".join(af)]
    cmd += ["-ac", "2", "-ar", str(SR), "-f", "f32le", "-"]
    raw = run_proc(cmd, timeout=120)
    return np.frombuffer(raw, dtype=np.float32).reshape(-1, 2).T


def _duration(video):
    out = run_proc(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", video], timeout=60)
    try:
        return float(out.decode().strip())
    except ValueError:
        return 0.0


# ---------------------------------------------------------------- главное
def voiceover(video, words, target, country, key, work, models_dir, voice=None, quality="eco",
              src_lang=None, ai_key=None, ai_model=None, keep_bg=True, on_progress=None,
              engine="auto", deepl_key=None):
    """Возвращает (путь к WAV с новой озвучкой поверх фона, слова на новом языке со временем ролика)."""
    os.makedirs(work, exist_ok=True)
    prog = on_progress or (lambda p: None)
    ph = phrases(words)
    if not ph:
        raise DubError("В видео не нашлась речь — нечего переводить")
    log(f"Речь разбита на фразы: {len(ph)}. Перевожу на «{country}»…")
    texts = translate([p["text"] for p in ph], src_lang, target, country, ai_key, ai_model, engine, deepl_key)
    prog(0.1)
    chars = sum(len(t) for t in texts)
    rate = MODELS.get(quality, MODELS["eco"])[1]
    cost = math.ceil(chars * rate)
    left = credits_left(key)
    log(f"Текст для озвучки: {chars} символов ≈ {cost} кредитов ElevenLabs"
        + (f" (на аккаунте {left})" if left is not None else ""))
    if left is not None and left < cost:
        raise DubError(f"На аккаунте ElevenLabs не хватает кредитов: нужно примерно {cost}, осталось {left}")

    dur = _duration(video) or (ph[-1]["end"] + 2)
    n = int(math.ceil(dur * SR))
    if keep_bg:
        from .separate import background
        log("Убираю голос стримера, оставляю фон (нейросеть на компьютере)…")
        bg_path = background(video, os.path.join(work, "bg.wav"), models_dir, lambda p: prog(0.1 + 0.45 * p))
        bg = _decode(bg_path)
    else:
        bg = np.zeros((2, n), np.float32)
    track = np.zeros((2, max(n, bg.shape[1])), np.float32)
    voice = voice or VOICES[0][0]
    out_words, cur_end = [], 0.0
    for i, (p, text) in enumerate(zip(ph, texts)):
        check_cancel()
        log(f"Озвучиваю фразу {i + 1} из {len(ph)}…")
        mp3, ws = tts(text, voice, quality, target, key)
        mp3_path = os.path.join(work, f"ph{i:03d}.mp3")
        with open(mp3_path, "wb") as fh:
            fh.write(mp3)
        raw_len = _decode(mp3_path).shape[1] / SR
        start = max(p["start"], cur_end + 0.05)
        nxt = ph[i + 1]["start"] if i + 1 < len(ph) else dur
        avail = max(0.3, nxt - start)
        speed = 1.0
        if raw_len > avail:
            speed = min(MAX_SPEEDUP if i + 1 < len(ph) else 1.6, raw_len / avail)
        a = _decode(mp3_path, speed) if speed > 1.005 else _decode(mp3_path)
        s0 = int(start * SR)
        if s0 + a.shape[1] > track.shape[1]:
            track = np.concatenate([track, np.zeros((2, s0 + a.shape[1] - track.shape[1]), np.float32)], axis=1)
        track[:, s0:s0 + a.shape[1]] += a
        cur_end = start + a.shape[1] / SR
        for w in ws:
            out_words.append({"word": w["word"], "start": round(start + w["start"] / speed, 3),
                              "end": round(start + w["end"] / speed, 3)})
        prog(0.55 + 0.4 * (i + 1) / len(ph))
    if bg.shape[1] < track.shape[1]:
        bg = np.concatenate([bg, np.zeros((2, track.shape[1] - bg.shape[1]), np.float32)], axis=1)
    mix = bg[:, :track.shape[1]] + track
    peak = float(np.abs(mix).max() or 1.0)
    if peak > 0.98:
        mix *= 0.98 / peak
    out = os.path.join(work, f"voice_{base_lang(target)}.wav")
    import wave
    with wave.open(out, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes((mix.T * 32767).astype("<i2").tobytes())
    log(f"Озвучка готова: {len(ph)} фраз, голос и фон сведены")
    return out, out_words
