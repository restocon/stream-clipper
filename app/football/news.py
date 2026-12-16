"""Новостные ролики: агент собирает футбольные новости гео, выбирает самые горячие,
пишет сценарий строго по тексту статьи, озвучивает и собирает видео со скриншотом источника.

Без ключей тоже работает: без ключа Anthropic сценарий берётся из анонса статьи,
без ключа ElevenLabs ролик выходит без голоса (текст на экране + музыка).
"""
from __future__ import annotations

import datetime as dt
import email.utils
import html
import json
import math
import os
import random
import re
import shutil
import subprocess
import tempfile
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor

import numpy as np

try:
    import cv2
except ImportError:  # pragma: no cover
    cv2 = None

from .leagues import GEOS
from .fixtures import POPULARITY, _key
from . import zalip

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131 Safari/537.36"}
HOT = ["contrat", "acerto", "acerta", "fechado", "oficial", "anuncia", "demit", "demissão", "lesão", "lesion", "cirurgia",
       "bomba", "polêmica", "recorde", "convoca", "seleção", "proposta", "milhões", "venda", "renova", "saída", "deixa",
       "técnico", "treinador", "título", "campeão", "final", "craque", "estreia", "volta", "retorno", "neymar", "vini",
       "endrick", "ancelotti", "copa do mundo", "libertadores", "mundial", "rodrygo", "raphinha", "estêvão"]
OTHER_SPORT = ["nbb", "basquete", "vôlei", "volei", "futsal", "tênis", "fórmula 1", "ufc", "nba", "nfl", "superliga", "handebol"]
COLD = ["ao vivo", "veja os gols", "onde assistir", "escalação", "provável", "assista", "horário", "palpite", "odds",
        "aposta", "bet", "quiz", "podcast", "vídeo:", "fotos:", "ouça", "nbb", "basquete", "vôlei", "volei", "futsal",
        "tênis", "fórmula 1", "f1", "ufc", "nba", "nfl"]


def _get(url, timeout=20):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _strip_tags(x):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", x or "")).replace("\xa0", " ")).strip()


def fetch_feed(source, url):
    try:
        root = ET.fromstring(_get(url))
    except Exception:
        return []
    out = []
    for it in root.iter("item"):
        title = _strip_tags(it.findtext("title") or "")
        link = (it.findtext("link") or "").strip()
        desc = _strip_tags(it.findtext("description") or "")
        pub = it.findtext("pubDate") or ""
        try:
            when = email.utils.parsedate_to_datetime(pub).astimezone(dt.timezone.utc)
        except Exception:
            when = None
        img = None
        for el in it:
            if el.tag.endswith("content") or el.tag.endswith("thumbnail") or el.tag == "enclosure":
                img = el.attrib.get("url") or img
        if title and link:
            out.append({"title": title, "link": link, "summary": desc[:600], "when": when.isoformat() if when else None,
                        "source": source, "image": img})
    return out


def _tokens(t):
    t = _key(t)
    return {w for w in re.findall(r"[a-z0-9]+", t) if len(w) > 3}


def collect(geo="BR", hours=30, limit=40):
    g = GEOS[geo]
    feeds = g.get("news") or []
    with ThreadPoolExecutor(6) as ex:
        items = [x for lst in ex.map(lambda f: fetch_feed(*f), feeds) for x in lst]
    now = dt.datetime.now(dt.timezone.utc)
    fresh = []
    for it in items:
        if it["when"]:
            age = (now - dt.datetime.fromisoformat(it["when"])).total_seconds() / 3600
            if age > hours:
                continue
            it["age_h"] = round(age, 1)
        else:
            it["age_h"] = hours / 2
        fresh.append(it)
    # группируем одну и ту же новость из разных источников
    clusters = []
    for it in fresh:
        tk = _tokens(it["title"])
        for c in clusters:
            if len(tk & c["tk"]) >= max(2, int(0.45 * min(len(tk), len(c["tk"])))):
                c["items"].append(it)
                c["tk"] |= tk
                break
        else:
            clusters.append({"tk": tk, "items": [it]})
    pop = POPULARITY.get(geo, {})
    ranked = []
    for c in clusters:
        main = max(c["items"], key=lambda x: len(x["summary"]))
        text = _key(main["title"] + " " + main["summary"])
        s = 2.0 * (len({x["source"] for x in c["items"]}) - 1)
        s += sum(1.2 for w in HOT if w in text)
        s -= sum(6 for w in COLD if re.search(r"\b" + re.escape(w) + r"\b", text))
        if any(re.search(r"\b" + re.escape(_key(w)) + r"\b", text) for w in OTHER_SPORT):
            s -= 20
        ttl = _key(main["title"])
        clubs = [k for k in pop if re.search(r"\b" + re.escape(k) + r"\b", ttl) and not (k == "internacional" and "futebol internacional" in ttl)
                 and not (k == "vitoria" and not re.search(r"(?<!^)\bVitória\b", main["title"][1:]))]
        s += sum(pop[k] for k in clubs[:3]) * 0.8
        more = [k for k in pop if k not in clubs and re.search(r"\b" + re.escape(k) + r"\b", _key(main["summary"]))]
        s += sum(pop[k] for k in more[:2]) * 0.2
        s += max(0, 3 - main["age_h"] / 6)
        ranked.append(dict(main, score=round(s, 2), sources=sorted({x["source"] for x in c["items"]}),
                           clubs=clubs[:3], also=[x["link"] for x in c["items"] if x is not main][:3]))
    ranked.sort(key=lambda x: -x["score"])
    return ranked[:limit]


def how_many(ranked, lo=1, hi=5, threshold=6.0):
    """Сколько новостных роликов делать сегодня: столько, сколько новостей выше порога «горячести»."""
    hot = sum(1 for r in ranked if r["score"] >= threshold)
    return max(lo, min(hi, hot))


# ----------------------------- статья -----------------------------
def read_article(url):
    raw = _get(url, timeout=25).decode("utf-8", "replace")

    def meta(prop):
        m = re.search(r'<meta[^>]+(?:property|name)=["\']' + re.escape(prop) + r'["\'][^>]*content=["\']([^"\']+)', raw, re.I) \
            or re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]*(?:property|name)=["\']' + re.escape(prop), raw, re.I)
        return html.unescape(m.group(1)) if m else ""

    body = re.sub(r"<(script|style|noscript|aside|nav|footer|header)[^>]*>.*?</\1>", " ", raw, flags=re.S | re.I)
    paras = [re.sub(r"\s+", " ", _strip_tags(p)) for p in re.findall(r"<p(?:\s[^>]*)?>(.*?)</p>", body, re.S | re.I)]
    junk = (r"cookie|assine|assinante|newsletter|publicidade|©|informação para trazer|novidades para você|cadastr|e-mail|"
            r"termos de uso|privacidade|receba |clique aqui|siga o |baixe o app|whatsapp|telegram|leia também|leia mais")
    paras = [p for p in paras if len(p) > 60 and not re.search(junk, p, re.I)]
    return {"title": meta("og:title"), "description": meta("og:description"), "image": meta("og:image"),
            "site": meta("og:site_name"), "text": "\n".join(paras)[:5000]}


def find_browser():
    cands = []
    for env in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
        base = os.environ.get(env)
        if base:
            cands.append(os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"))
            cands.append(os.path.join(base, "Google", "Chrome", "Application", "chrome.exe"))
    for n in ("chromium", "chromium-browser", "google-chrome", "microsoft-edge"):
        p = shutil.which(n)
        if p:
            cands.append(p)
    for c in cands:
        if os.path.isfile(c):
            return c
    return None


def screenshot(url, out_png, w=1080, h=1500):
    """Скриншот страницы новости через Edge/Chrome без окна. True, если получилось."""
    br = find_browser()
    if br:
        prof = tempfile.mkdtemp(prefix="shot_")
        try:
            cmd = [br, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--mute-audio", "--no-first-run",
                   "--no-default-browser-check", f"--user-data-dir={prof}", f"--window-size={w},{h}",
                   "--virtual-time-budget=9000", "--force-device-scale-factor=1", f"--screenshot={out_png}", url]
            kw = {"creationflags": 0x08000000} if os.name == "nt" else {}
            subprocess.run(cmd, timeout=60, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)
        except Exception:
            pass
        finally:
            shutil.rmtree(prof, ignore_errors=True)
        if os.path.isfile(out_png) and os.path.getsize(out_png) > 20000:
            return True
    try:  # запасной вариант для разработки (Linux)
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            b = p.chromium.launch()
            pg = b.new_page(viewport={"width": w, "height": h}, user_agent=UA["User-Agent"])
            pg.goto(url, timeout=40000, wait_until="load")
            pg.mouse.wheel(0, 1500)
            pg.wait_for_timeout(1500)
            pg.mouse.wheel(0, -1500)
            pg.wait_for_timeout(1500)
            pg.screenshot(path=out_png)
            b.close()
        return os.path.isfile(out_png)
    except Exception:
        return False


# ----------------------------- сценарий -----------------------------
SCRIPT_PROMPT = """Você é roteirista de um canal de notícias de futebol no TikTok/Reels/Shorts ({lang_name}).
Escreva um roteiro curto sobre a notícia abaixo. Use APENAS fatos que estão no texto — não invente nada,
não acrescente números, datas ou nomes que não aparecem. Cite a fonte de forma natural ("segundo o {source}").

Responda SOMENTE com JSON:
{{"hook": "frase de abertura que prende em 2 segundos (até 60 caracteres)",
 "script": "texto para narração, 60 a 95 palavras, tom de conversa, frases curtas, termina com uma pergunta para o público",
 "facts": ["3 ou 4 fatos curtos para aparecer na tela (até 42 caracteres cada)"],
 "title": "título do post (até 80 caracteres)",
 "description": "descrição do post (1-2 frases)",
 "hashtags": ["5 a 8 hashtags sem #"]}}

Fonte: {source}
Título: {title}
Resumo: {summary}
Texto:
{text}
"""


def write_script(item, art, geo="BR", api_key=None, model="claude-sonnet-5-5"):
    g = GEOS[geo]
    title = art.get("title") or item["title"]
    summary = art.get("description") or item.get("summary") or ""
    text = art.get("text") or ""
    if api_key:
        try:
            import anthropic
            client = anthropic.Anthropic(api_key=api_key)
            msg = client.messages.create(model=model, max_tokens=1200, messages=[{"role": "user", "content": SCRIPT_PROMPT.format(
                lang_name=g.get("lang_name", g["lang"]), source=item["source"], title=title, summary=summary, text=text[:4000])}])
            raw = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
            m = re.search(r"\{.*\}", raw, re.S)
            js = json.loads(m.group(0))
            js["facts"] = [f for f in js.get("facts", []) if f][:4]
            js["by"] = "ai"
            return js
        except Exception as e:  # без ИИ — запасной вариант ниже
            print("Сценарий ИИ не получился:", e)
    sents = re.split(r"(?<=[.!?])\s+", (summary + " " + text).strip())
    words, script = 0, []
    for s_ in sents:
        if not s_:
            continue
        script.append(s_)
        words += len(s_.split())
        if words > 70:
            break
    facts = []
    for s_ in sents[1:8]:
        s_ = s_.strip()
        if 25 <= len(s_) <= 160 and not s_.lower().startswith(("publicado", "atualizado", "foto", "por ")) \
                and not re.search(r"informação|novidades|cadastr|e-mail|clique|siga", s_, re.I):
            facts.append(s_ if len(s_) <= 64 else s_[:62].rsplit(" ", 1)[0].rstrip(",;:") + "…")
    facts = facts[:3]
    hook = title if len(title) <= 90 else title[:88].rsplit(" ", 1)[0] + "…"
    return {"hook": hook, "script": f"Segundo o {item['source']}: " + " ".join(script) + " O que você acha?",
            "facts": facts, "title": title[:90], "description": summary[:200], "hashtags": ["futebol", "noticias", "brasileirao"],
            "by": "template"}


# ----------------------------- видео -----------------------------
def _fit(img, w, h):
    ih, iw = img.shape[:2]
    s = max(w / iw, h / ih)
    r = cv2.resize(img, (int(iw * s + 1), int(ih * s + 1)), interpolation=cv2.INTER_AREA)
    y0, x0 = (r.shape[0] - h) // 2, (r.shape[1] - w) // 2
    return r[y0:y0 + h, x0:x0 + w]


def _round_card(img, radius=28):
    h, w = img.shape[:2]
    mask = np.zeros((h, w), np.uint8)
    cv2.rectangle(mask, (radius, 0), (w - radius, h), 255, -1)
    cv2.rectangle(mask, (0, radius), (w, h - radius), 255, -1)
    for cx, cy in ((radius, radius), (w - radius, radius), (radius, h - radius), (w - radius, h - radius)):
        cv2.circle(mask, (cx, cy), radius, 255, -1, cv2.LINE_AA)
    return mask


def _paste(dst, src, mask, x, y):
    h, w = src.shape[:2]
    H, W = dst.shape[:2]
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(W, x + w), min(H, y + h)
    if x1 <= x0 or y1 <= y0:
        return
    s = src[y0 - y:y1 - y, x0 - x:x1 - x]
    m = mask[y0 - y:y1 - y, x0 - x:x1 - x].astype(np.float32)[..., None] / 255
    d = dst[y0:y1, x0:x1]
    dst[y0:y1, x0:x1] = (d * (1 - m) + s * m).astype(np.uint8)


def _caption_events(words, offset=0.0, per=3):
    out, cur = [], []
    for w in words:
        cur.append(w)
        if len(cur) >= per or w["word"].strip()[-1:] in ".,!?":
            out.append((cur[0]["start"] + offset, cur[-1]["end"] + offset, " ".join(x["word"].strip() for x in cur)))
            cur = []
    if cur:
        out.append((cur[0]["start"] + offset, cur[-1]["end"] + offset, " ".join(x["word"].strip() for x in cur)))
    for i in range(len(out) - 1):  # без «дыр» между кусками
        out[i] = (out[i][0], max(out[i][1], out[i + 1][0]), out[i][2])
    return out


def _est_words(text, total):
    ws = text.split()
    n = len(ws) or 1
    step = total / n
    return [{"word": " " + w, "start": i * step, "end": (i + 1) * step} for i, w in enumerate(ws)]


def make_news_video(item, out_path, geo="BR", settings=None, progress=None, seed=None, tmp_keep=None):
    settings = settings or {}
    prog = progress or (lambda *_: None)
    rng = random.Random(seed)
    tmp = tempfile.mkdtemp(prefix="news_")
    try:
        prog("Читаю статью…", 0.05)
        try:
            art = read_article(item["link"])
        except Exception:
            art = {"title": item["title"], "description": item.get("summary", ""), "image": item.get("image"), "text": ""}
        prog("Скриншот источника…", 0.12)
        shot = os.path.join(tmp, "shot.png")
        has_shot = screenshot(item["link"], shot)
        photo = None
        img_url = art.get("image") or item.get("image")
        if img_url and settings.get("news_photo", True):
            try:
                pth = os.path.join(tmp, "photo.jpg")
                with open(pth, "wb") as f:
                    f.write(_get(img_url))
                photo = cv2.imread(pth)
            except Exception:
                photo = None
        prog("Пишу сценарий…", 0.2)
        sc = write_script(item, art, geo, (settings.get("api_key") or "").strip() or None)
        lang = GEOS[geo]["lang"]

        # озвучка
        voice_path, words, vdur = None, [], 0.0
        key = (settings.get("eleven_key") or "").strip()
        if key:
            prog("Озвучка…", 0.3)
            try:
                import sys
                sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
                from clipper import voiceover as vo
                voice = settings.get("news_voice") or settings.get("eleven_voice") or vo.VOICES[0][0]
                audio, words = vo.tts(sc["script"], voice, settings.get("news_quality", "eco"), lang, key)
                voice_path = os.path.join(tmp, "voice.mp3")
                with open(voice_path, "wb") as f:
                    f.write(audio)
                vdur = words[-1]["end"] if words else 0
            except Exception as e:
                print("Озвучка не получилась:", e)
                voice_path = None
        lead = 1.2
        if not voice_path:
            vdur = max(14.0, min(30.0, len(sc["script"].split()) / 2.6))
            words = _est_words(sc["script"], vdur)
        total = lead + vdur + 2.2

        # картинки
        W, H = 1080, 1920
        shot_img = cv2.imread(shot) if has_shot else None
        base = shot_img if shot_img is not None else photo
        if base is None:
            base = np.full((1200, 1080, 3), (60, 40, 30), np.uint8)
        bg = _fit(base, W, H)
        bg = cv2.GaussianBlur(bg, (0, 0), 28)
        bg = (bg.astype(np.float32) * 0.35).astype(np.uint8)
        theme = rng.choice(zalip.THEMES)
        tint = np.full_like(bg, theme["bg1"])
        bg = cv2.addWeighted(bg, 0.8, tint, 0.2, 0)

        cards = []
        cw = 960
        if shot_img is not None:
            sh = shot_img[: int(shot_img.shape[1] * 1.05)]  # верх страницы: заголовок и фото
            s = cw / sh.shape[1]
            sh = cv2.resize(sh, (cw, int(sh.shape[0] * s)), interpolation=cv2.INTER_AREA)
            sh = sh[:1050]
            cards.append(("shot", sh))
        if photo is not None:
            ph = _fit(photo, cw, int(cw * 0.66))
            cards.append(("photo", ph))
        if not cards:
            cards.append(("none", np.full((700, cw, 3), (40, 30, 25), np.uint8)))

        # ASS: плашка «NOTÍCIA», источник, хук, факты, субтитры, концовка
        L = ["[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\nWrapStyle: 0\n",
             "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
             "Style: Tag,DejaVu Sans,40,&H00FFFFFF,&H00FFFFFF,&H002020D8,&H002020D8,1,0,0,0,100,100,2,0,3,14,0,7,60,60,70,1",
             "Style: Src,DejaVu Sans,34,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,1,0,0,0,100,100,0,0,1,3,1,9,60,60,80,1",
             "Style: Hook,DejaVu Sans,62,&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,1,0,0,0,100,100,0,0,1,6,3,8,60,60,170,1",
             "Style: Fact,DejaVu Sans,48,&H00101010,&H00FFFFFF,&H0000D7FF,&H0000D7FF,1,0,0,0,100,100,0,0,3,18,0,5,70,70,10,1",
             "Style: Cap,DejaVu Sans,68,&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,1,0,0,0,100,100,0,0,1,7,3,2,60,60,250,1",
             "Style: End,DejaVu Sans,56,&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,1,0,0,0,100,100,0,0,1,6,3,5,60,60,10,1",
             "\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
        ts = zalip._ts
        es = zalip._esc
        L.append(f"Dialogue: 0,{ts(0)},{ts(total)},Tag,,0,0,0,,NOTÍCIA")
        L.append(f"Dialogue: 0,{ts(0)},{ts(total)},Src,,0,0,0,,Fonte: {es(item['source'])}")
        L.append(f"Dialogue: 0,{ts(0)},{ts(total)},Hook,,0,0,0,,{{\\fad(200,0)}}{es(sc['hook'])}")
        facts = sc.get("facts") or []
        if facts:
            span = vdur * 0.75
            t0 = lead + vdur * 0.2
            per = span / len(facts)
            for i, f in enumerate(facts):
                a, b = t0 + i * per, t0 + (i + 1) * per - 0.15
                L.append(f"Dialogue: 2,{ts(a)},{ts(b)},Fact,,0,0,0,,{{\\pos(540,1270)\\fad(150,150)\\t(0,180,\\fscx106\\fscy106)\\t(180,360,\\fscx100\\fscy100)}}{es(f)}")
        for a, b, txt in _caption_events(words, lead):
            L.append(f"Dialogue: 1,{ts(a)},{ts(b)},Cap,,0,0,0,,{es(txt)}")
        cta = {"pt": "Segue pra mais notícias do futebol!"}.get(lang, "")
        L.append(f"Dialogue: 3,{ts(total - 2.2)},{ts(total)},End,,0,0,0,,{{\\pos(540,1500)\\fad(200,0)}}{es(cta)}")
        os.makedirs(os.path.join(tmp, "fonts"), exist_ok=True)
        if os.path.isfile(zalip.FONT_FILE):
            shutil.copy(zalip.FONT_FILE, os.path.join(tmp, "fonts", "font.ttf"))
        with open(os.path.join(tmp, "over.ass"), "w", encoding="utf-8") as f:
            f.write("\n".join(L) + "\n")

        # звук: голос + тихая музыкальная подложка
        bed = zalip.synth_audio([], total, rng, [], total + 10, True) * 0.18
        mix = bed
        if voice_path:
            raw = subprocess.run(["ffmpeg", "-v", "error", "-i", voice_path, "-ac", "1", "-ar", str(zalip.SR), "-f", "f32le", "-"],
                                 capture_output=True, **({"creationflags": 0x08000000} if os.name == "nt" else {})).stdout
            v = np.frombuffer(raw, np.float32)
            i0 = int(lead * zalip.SR)
            mix = np.zeros(max(len(bed), i0 + len(v)), np.float32)
            mix[:len(bed)] += bed
            mix[i0:i0 + len(v)] += v * 0.95
        mix = mix[: int(total * zalip.SR)]
        mix = mix / (np.max(np.abs(mix)) or 1) * 0.9
        zalip.write_wav(os.path.join(tmp, "a.wav"), mix)

        prog("Собираю видео…", 0.4)
        fps = 30
        p = zalip._ffmpeg_writer(out_path, tmp, fps, "a.wav", W, H, settings.get("quality", "std"))
        n = int(total * fps)
        seg = [(cards[i % len(cards)]) for i in range(max(2, len(cards)))]
        seg_len = total / len(seg)
        masks = {}
        try:
            for i in range(n):
                t = i / fps
                img = bg.copy()
                k = min(len(seg) - 1, int(t / seg_len))
                kind, card = seg[k]
                lt = (t - k * seg_len) / seg_len
                z = 1.0 + 0.07 * lt
                ch, cw2 = card.shape[:2]
                view = card[:860]
                vz = cv2.resize(view, (int(view.shape[1] * z), int(view.shape[0] * z)), interpolation=cv2.INTER_LINEAR)
                vz = vz[: min(vz.shape[0], 900)]
                key_m = (vz.shape[1], vz.shape[0])
                if key_m not in masks:
                    masks[key_m] = _round_card(vz)
                x = (W - vz.shape[1]) // 2
                y = 420 + (760 - vz.shape[0]) // 2 if vz.shape[0] < 760 else 400
                cv2.rectangle(img, (x + 10, y + 14), (x + vz.shape[1] + 10, y + vz.shape[0] + 14), (0, 0, 0), -1)
                _paste(img, vz, masks[key_m], x, y)
                # переход между карточками — короткая вспышка
                if k > 0 and (t - k * seg_len) < 0.18:
                    a = 1 - (t - k * seg_len) / 0.18
                    img = cv2.addWeighted(img, 1 - 0.5 * a, np.full_like(img, 255), 0.5 * a, 0)
                # полоса прогресса
                cv2.rectangle(img, (0, H - 12), (int(W * t / total), H), theme["glow"], -1)
                p.stdin.write(img.tobytes())
                if i % 30 == 0:
                    prog(f"Рендер новости: {int(100 * i / n)}%", 0.4 + 0.58 * i / n)
            p.stdin.close()
            err = p.stderr.read()
            p.wait()
        except BrokenPipeError:
            err = p.stderr.read()
            p.wait()
        except BaseException:
            p.kill()
            p.wait()
            raise
        if p.returncode != 0:
            raise RuntimeError("ffmpeg: " + err.decode("utf-8", "replace")[-400:])
        if tmp_keep:
            shutil.copy(shot, tmp_keep) if has_shot else None
        return {"file": out_path, "title": sc.get("title"), "description": sc.get("description"), "hashtags": sc.get("hashtags"),
                "hook": sc.get("hook"), "script": sc.get("script"), "facts": facts, "source": item["source"],
                "link": item["link"], "screenshot": bool(has_shot), "voice": bool(voice_path), "script_by": sc.get("by"),
                "duration": round(total, 1)}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
