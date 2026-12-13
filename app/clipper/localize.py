"""Локализация видео: тот же голос на другом языке под нужную страну (ElevenLabs Dubbing v2).

Шаги: достаём звук из видео → создаём проект дубляжа → добавляем язык страны (например pt-BR или es-AR)
→ ждём готовности → скачиваем озвучку (FLAC) и субтитры на новом языке (WebVTT) → ставим озвучку в видео.
Голос диктора ElevenLabs клонирует сам, фоновая музыка и звуки сохраняются."""
import json
import mimetypes
import os
import re
import time
import urllib.error
import urllib.request
import uuid

from .utils import log, run_proc, check_cancel

API = "https://api.elevenlabs.io"

# страна → (диалект для озвучки, язык хуков и концовок)
COUNTRIES = {
    "BR": ("Бразилия", "pt-BR", "pt"),
    "PT": ("Португалия", "pt-PT", "pt"),
    "AR": ("Аргентина", "es-AR", "es"),
    "MX": ("Мексика", "es-MX", "es"),
    "CL": ("Чили", "es-CL", "es"),
    "ES": ("Испания", "es-ES", "es"),
    "CO": ("Колумбия", "es", "es"),
    "PE": ("Перу", "es", "es"),
    "LATAM": ("Другие страны Латинской Америки", "es", "es"),
    "US": ("США / Англия (английский)", "en", "en"),
    "DE": ("Германия", "de", None),
    "FR": ("Франция", "fr", None),
    "IT": ("Италия", "it", None),
    "PL": ("Польша", "pl", None),
    "TR": ("Турция", "tr", None),
    "UA": ("Украина", "uk", None),
    "KZ": ("Казахстан", "kk", None),
    "ID": ("Индонезия", "id", None),
    "VN": ("Вьетнам", "vi", None),
    "IN": ("Индия (хинди)", "hi", None),
    "RU": ("СНГ (русский)", "ru", "ru"),
}


class DubError(Exception):
    pass


def _req(method, path, key, body=None, headers=None, timeout=120):
    h = {"xi-api-key": key, "Accept": "application/json"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(API + path, data=body, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        txt = e.read().decode("utf-8", "replace")[:400]
        if e.code == 401 and "missing_permissions" in txt:
            m = re.search(r"permission (\w+)", txt)
            need = {"text_to_speech": "Text to Speech", "dubbing_write": "Dubbing (Write)", "voices_read": "Voices (Read)",
                    "user_read": "User"}.get(m.group(1) if m else "", m.group(1) if m else "")
            raise DubError(f"У ключа ElevenLabs нет доступа «{need}». Открой elevenlabs.io → Developers → API Keys → "
                           f"⋯ → Edit и включи его, либо создай ключ без ограничений")
        if e.code == 401:
            raise DubError("ElevenLabs не принял ключ API — проверь его в поле «Ключ ElevenLabs»")
        if e.code == 402 or "quota" in txt.lower() or "credits" in txt.lower():
            raise DubError("На аккаунте ElevenLabs не хватает кредитов на дубляж")
        if e.code == 403 and "plan" in txt.lower():
            raise DubError("Тариф ElevenLabs не даёт доступ к дубляжу через API")
        raise DubError(f"ElevenLabs ответил ошибкой {e.code}: {txt}")
    except urllib.error.URLError as e:
        raise DubError(f"Нет связи с ElevenLabs: {e.reason}")
    return json.loads(raw.decode("utf-8") or "{}") if raw else {}


def _multipart(fields, file_field, file_path):
    boundary = "----cf" + uuid.uuid4().hex
    parts = []
    for k, v in fields.items():
        if v is None:
            continue
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode("utf-8"))
    ctype = mimetypes.guess_type(file_path)[0] or "application/octet-stream"
    with open(file_path, "rb") as fh:
        data = fh.read()
    parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; '
                  f'filename="{os.path.basename(file_path)}"\r\nContent-Type: {ctype}\r\n\r\n').encode("utf-8") + data + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _download(url, out_path, timeout=600):
    with urllib.request.urlopen(url, timeout=timeout) as r, open(out_path, "wb") as fh:
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            fh.write(chunk)
    return out_path


def extract_audio(video, out_path):
    run_proc(["ffmpeg", "-v", "error", "-y", "-i", video, "-vn", "-ac", "2", "-ar", "44100",
              "-c:a", "aac", "-b:a", "192k", out_path], timeout=900)
    return out_path


def dub(video, target, key, work, source_lang=None, cloning_strength=7, on_progress=None, poll=6.0, max_wait=3600):
    """Озвучивает видео на языке target (BCP-47). Возвращает (путь к FLAC, путь к VTT или None)."""
    os.makedirs(work, exist_ok=True)
    stem = os.path.join(work, f"dub_{int(time.time())}")
    audio = extract_audio(video, stem + ".m4a")
    log(f"Отправляю звук в ElevenLabs ({os.path.getsize(audio) // 1024} КБ)…")
    fields = {"model_id": "dubbing_v2", "reference": "Content Farm: " + os.path.basename(video)[:200]}
    if source_lang:
        fields["source_language"] = source_lang
    body, ctype = _multipart(fields, "file", audio)
    proj = _req("POST", "/v1/dubbing/project", key, body, {"Content-Type": ctype}, timeout=900)
    pid = proj.get("project_id")
    if not pid:
        raise DubError("ElevenLabs не создал проект дубляжа")
    t0 = time.time()
    log("Распознаю речь и разделяю голос и фон…")
    while True:
        check_cancel()
        p = _req("GET", f"/v1/dubbing/project/{pid}", key)
        st = p.get("status")
        if st == "ready":
            break
        if st == "failed":
            raise DubError("ElevenLabs не смог обработать видео: " + str((p.get("error") or {}).get("message") or p.get("error")))
        if time.time() - t0 > max_wait:
            raise DubError("ElevenLabs слишком долго готовит проект — попробуй позже")
        if on_progress:
            on_progress(min(0.35, (time.time() - t0) / 240 * 0.35))
        time.sleep(poll)
    for w in p.get("warnings") or []:
        log(f"ElevenLabs: {w.get('code') or w}")
    log(f"Озвучиваю тем же голосом: {target}…")
    lt = _req("POST", f"/v1/dubbing/project/{pid}/language", key,
              json.dumps({"target_language": target,
                          "voice_settings": {"cloning_strength": int(max(0, min(10, cloning_strength)))}}).encode(),
              {"Content-Type": "application/json"})
    lid = lt.get("language_id")
    if not lid:
        raise DubError("ElevenLabs не принял язык " + target)
    t1 = time.time()
    while True:
        check_cancel()
        lt = _req("GET", f"/v1/dubbing/project/{pid}/language/{lid}", key)
        st = lt.get("status")
        if st in ("completed", "stale") and (lt.get("outputs") or {}).get("lossless_audio"):
            break
        if st == "failed":
            raise DubError("Озвучка не получилась: " + str((lt.get("error") or {}).get("message") or lt.get("error")))
        if time.time() - t1 > max_wait:
            raise DubError("Озвучка идёт слишком долго — попробуй позже")
        if on_progress:
            on_progress(0.35 + min(0.55, (time.time() - t1) / 300 * 0.55))
        time.sleep(poll)
    outs = lt["outputs"]
    flac = _download(outs["lossless_audio"], stem + "_dub.flac")
    vtt = None
    if outs.get("subtitles"):
        try:
            vtt = _download(outs["subtitles"], stem + ".vtt")
        except Exception as e:
            log(f"Субтитры не скачались ({str(e)[:80]}) — продолжаю без них")
    try:
        os.remove(audio)
    except OSError:
        pass
    return flac, vtt


def mux(video, dub_audio, out_path):
    """Видео без изменений + новая дорожка озвучки (длина — по видео)."""
    run_proc(["ffmpeg", "-v", "error", "-y", "-i", video, "-i", dub_audio, "-map", "0:v:0", "-map", "1:a:0",
              "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-af", "apad", "-shortest",
              "-movflags", "+faststart", out_path], timeout=900)
    return out_path


def _ts(s):
    s = s.strip().replace(",", ".")
    parts = s.split(":")
    v = 0.0
    for p in parts:
        v = v * 60 + float(p)
    return v


def vtt_words(vtt_path):
    """WebVTT → слова со временем (для наших субтитров): время реплики делим между словами по длине."""
    if not vtt_path or not os.path.isfile(vtt_path):
        return []
    text = open(vtt_path, encoding="utf-8", errors="replace").read().replace("\r", "")
    words = []
    for block in re.split(r"\n\s*\n", text):
        m = re.search(r"([\d:.,]+)\s*-->\s*([\d:.,]+)", block)
        if not m:
            continue
        a, b = _ts(m.group(1)), _ts(m.group(2))
        lines = [ln for ln in block.split("\n")[block.split("\n").index(next(ln for ln in block.split("\n") if "-->" in ln)) + 1:]]
        cue = re.sub(r"<[^>]+>", "", " ".join(lines)).strip()
        toks = cue.split()
        if not toks or b <= a:
            continue
        total = sum(len(t) + 1 for t in toks)
        t = a
        for tok in toks:
            d = (b - a) * (len(tok) + 1) / total
            words.append({"word": " " + tok, "start": round(t, 3), "end": round(t + d, 3)})
            t += d
    return words
