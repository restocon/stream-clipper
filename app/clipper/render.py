"""Рендер одного клипа со всем оформлением.

Форматы:  horizontal (как в оригинале) · vertical (9:16, размытый фон) · facecam (камера сверху + игра снизу)
Оформление: удаление пауз, зум на пике, субтитры (классика / TikTok / КАПС), текст-хук в начале,
            водяной знак, надпись-концовка, фоновая музыка с автоприглушением под речь.
"""
import json
import os
import random
import re
import shutil
import tempfile

import numpy as np

from .utils import log, run, run_proc, ff_input, is_remote, probe_duration
from .meta import meta_args

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FONT_FILE = os.path.join(APP_DIR, "fonts", "DejaVuSans-Bold.ttf")
FONT_NAME = "DejaVu Sans"

DEFAULT_OPTS = {
    "format": "vertical",      # horizontal | vertical | facecam
    "subs_style": "off",       # off | classic | tiktok | caps
    "hook": "",                # текст в первые секунды
    "hook_secs": 3.0,
    "watermark": "",           # путь к PNG
    "wm_pos": "tr",            # tl | tr | bl | br
    "endcard": "",             # надпись в последние 2 секунды
    "zoom": False,             # плавный зум на пике момента
    "jumpcut": False,          # вырезать паузы
    "music": "",               # путь к музыке (файл или папка)
    "music_vol": 0.18,
    "crf": 22,
    "preset": "veryfast",
    # стиль
    "look": "none",            # none | warm | cool | cinema | vivid | retro | bw
    "radius": 0,               # скругление углов, px (в ролике 1080 по ширине)
    "gap": 0,                  # отступы вокруг/между частями, px
    "vignette": False,
    "grain": False,
    # монтаж
    "speed": 1.0,              # 0.5 … 2.0
    "rotate": "none",          # none | hflip | vflip | cw | ccw | 180
    # уникализация (случайные вариации): мелкие отличия кадра, почти незаметные глазу
    "tweak": None,             # {"zoom": 1.04, "cx": 0.5, "cy": 0.5, "bri": 0.02, "con": 1.03, "sat": 1.05, "hue": 3}
    "hook_style": "box",       # box | clean | accent | light
    "hook_pos": "top",         # top | upper | center
    "end_style": "accent",     # accent | bottom | clean
    "accent": "1b8d69",        # цвет плашки (hex без #)
}

# оформление надписей: всё спокойное и читаемое, отличается только подачей
TEXT_STYLES = {
    "box": "fontcolor=white:box=1:boxcolor=black@0.6:boxborderw={pad}",
    "clean": "fontcolor=white:borderw={bw}:bordercolor=black@0.85:shadowx=0:shadowy={sh}:shadowcolor=black@0.5",
    "accent": "fontcolor=white:box=1:boxcolor=0x{accent}@0.88:boxborderw={pad}",
    "light": "fontcolor=0x111111:box=1:boxcolor=white@0.92:boxborderw={pad}",
}


def _text_style(name, fs, accent):
    tpl = TEXT_STYLES.get(name) or TEXT_STYLES["box"]
    acc = re.sub(r"[^0-9a-fA-F]", "", str(accent or "1b8d69"))[:6] or "1b8d69"
    return tpl.format(pad=fs // 3, bw=max(2, fs // 14), sh=max(2, fs // 16), accent=acc)


def audio_filter(au):
    """Уникализация звука: сдвиг тона без изменения длины и лёгкая эквализация.
    Площадки сверяют ролики и по «отпечатку» звука, поэтому одной смены скорости мало."""
    if not isinstance(au, dict):
        return ""
    out = ""
    p = min(1.06, max(0.94, float(au.get("pitch") or 1.0)))
    if abs(p - 1.0) > 0.002:
        out += f",asetrate={48000 * p:.0f},aresample=48000,atempo={1 / p:.5f}"
    for fq, g in (au.get("eq") or [])[:3]:
        fq, g = int(min(12000, max(60, fq))), max(-6.0, min(6.0, float(g)))
        out += f",equalizer=f={fq}:t=q:w=1.2:g={g:.1f}"
    hp = int(au.get("highpass") or 0)
    if hp > 0:
        out += f",highpass=f={min(150, hp)}"
    return out


def tweak_filter(t):
    """Лёгкий кроп с приближением и сдвиг цвета — делают каждую вариацию уникальной для площадок."""
    if not isinstance(t, dict):
        return ""
    parts = []
    z = min(1.25, max(1.0, float(t.get("zoom") or 1.0)))
    if z > 1.001:
        cx = min(1.0, max(0.0, float(t.get("cx", 0.5))))
        cy = min(1.0, max(0.0, float(t.get("cy", 0.5))))
        parts.append(f"crop=trunc(iw/{z:.4f}/2)*2:trunc(ih/{z:.4f}/2)*2:"
                     f"(iw-ow)*{cx:.3f}:(ih-oh)*{cy:.3f}")
    rot = max(-3.0, min(3.0, float(t.get("rot") or 0)))
    if abs(rot) > 0.05:
        # лёгкий наклон кадра; края обрезаем, чтобы не было чёрных углов
        a = f"({rot:.3f}*PI/180)"
        k = f"(cos(abs{a})+sin(abs{a})*max(iw/ih\\,ih/iw))"
        parts.append(f"rotate={a}:c=black,crop=trunc(iw/{k}/2)*2:trunc(ih/{k}/2)*2")
    bri = max(-0.15, min(0.15, float(t.get("bri") or 0)))
    con = max(0.8, min(1.25, float(t.get("con") or 1)))
    sat = max(0.7, min(1.4, float(t.get("sat") or 1)))
    if abs(bri) > 1e-3 or abs(con - 1) > 1e-3 or abs(sat - 1) > 1e-3:
        parts.append(f"eq=brightness={bri:.3f}:contrast={con:.3f}:saturation={sat:.3f}")
    hue = max(-20.0, min(20.0, float(t.get("hue") or 0)))
    if abs(hue) > 0.05:
        parts.append(f"hue=h={hue:.2f}")
    return ",".join(parts)

ROTATIONS = {"hflip": "hflip", "vflip": "vflip", "cw": "transpose=1", "ccw": "transpose=2", "180": "hflip,vflip"}


def atempo_chain(speed):
    """atempo работает в пределах 0.5–2, поэтому большие изменения разбиваем на несколько шагов."""
    parts, sp = [], float(speed)
    while sp > 2.0:
        parts.append("atempo=2.0"); sp /= 2.0
    while sp < 0.5:
        parts.append("atempo=0.5"); sp /= 0.5
    parts.append(f"atempo={sp:.4f}")
    return ",".join(parts)

LOOKS = {
    "warm": "colorbalance=rs=.07:gs=.02:bs=-.07:rm=.05:bm=-.05,eq=saturation=1.1",
    "cool": "colorbalance=rs=-.06:bs=.07:bm=.05,eq=saturation=1.05",
    "cinema": "colorbalance=rs=-.05:gs=-.02:bs=.07:rh=.07:gh=.02:bh=-.06,eq=contrast=1.08:saturation=1.08",
    "vivid": "eq=saturation=1.32:contrast=1.07",
    "retro": "curves=preset=vintage,eq=saturation=0.9",
    "bw": "hue=s=0,eq=contrast=1.12",
}


def write_round_mask(w, h, r, path):
    """Маска со скруглёнными углами (PGM: белое — видно, чёрное — прозрачно), со сглаживанием краёв."""
    r = max(0, min(int(r), w // 2, h // 2))
    a = np.full((h, w), 255.0, dtype=np.float32)
    if r > 0:
        yy, xx = np.mgrid[0:r, 0:r].astype(np.float32)
        d = np.sqrt((r - xx - 0.5) ** 2 + (r - yy - 0.5) ** 2)
        corner = np.clip(r - d + 0.5, 0, 1) * 255
        a[:r, :r] = corner
        a[:r, w - r:] = corner[:, ::-1]
        a[h - r:, :r] = corner[::-1, :]
        a[h - r:, w - r:] = corner[::-1, ::-1]
    with open(path, "wb") as fh:
        fh.write(f"P5 {w} {h} 255\n".encode())
        fh.write(a.astype(np.uint8).tobytes())
    return path


def _even(x):
    return max(2, int(round(x / 2)) * 2)


# ---------------------------------------------------------------- паузы
def find_keep_segments(media, start, dur, min_silence=0.6, pad=0.15):
    """Ищет паузы (тишину) и возвращает куски, которые нужно оставить: [(a, b), ...] в секундах клипа."""
    src = media.get("audio_src") or media["src"]
    hdr = media.get("audio_headers") if media.get("audio_src") else media.get("headers")
    try:
        raw = run_proc(["ffmpeg", "-v", "error", *ff_input(src, start, hdr, dur), "-t", f"{dur:.2f}",
                        "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"], timeout=max(120.0, dur * 5))
    except Exception as e:
        log(f"Не удалось проверить паузы ({str(e)[:80]})")
        return [(0.0, dur)]
    x = np.frombuffer(raw, dtype=np.float32)
    hop = 800  # 50 мс
    n = len(x) // hop
    if n < 20:
        return [(0.0, dur)]
    rms = np.sqrt((x[: n * hop].reshape(n, hop) ** 2).mean(axis=1) + 1e-10)
    db = 20 * np.log10(rms)
    thr = max(-50.0, np.percentile(db, 85) - 20.0)
    silent = db < thr
    keep, removed = [], 0.0
    t = 0.0
    i = 0
    while i < n:
        if silent[i]:
            j = i
            while j < n and silent[j]:
                j += 1
            a, b = i * 0.05, j * 0.05
            if b - a >= min_silence:
                cut_a, cut_b = a + pad, b - pad
                if cut_a > t:
                    keep.append((t, cut_a))
                removed += cut_b - cut_a
                t = cut_b
            i = j
        else:
            i += 1
    if t < dur:
        keep.append((t, dur))
    keep = [(a, b) for a, b in keep if b - a > 0.08]
    if removed < 0.5 or not keep:
        return [(0.0, dur)]
    return keep


def make_mapper(keep):
    """Функция: время в исходном клипе -> время после вырезания пауз (или None, если попало в вырез)."""
    def f(t):
        acc = 0.0
        for a, b in keep:
            if t < a:
                return None
            if t <= b:
                return acc + (t - a)
            acc += b - a
        return None
    return f


# ---------------------------------------------------------------- субтитры
def group_lines(words, max_chars):
    lines, cur = [], []
    for w in words:
        cur.append(w)
        text = "".join(x["word"] for x in cur).strip()
        if w.get("br") or len(text) >= max_chars or w["word"].strip().endswith((".", "!", "?")):
            lines.append(cur)
            cur = []
    if cur:
        lines.append(cur)
    return lines


def apply_line_edits(words, lines_text, max_chars):
    """Пользователь поправил текст субтитров (по строкам): сохраняем тайминги строк, слова раскладываем равномерно."""
    groups = group_lines(words, max_chars)
    out = []
    for i, g in enumerate(groups):
        text = lines_text[i].strip() if i < len(lines_text) else "".join(x["word"] for x in g).strip()
        toks = text.split()
        if not toks:
            continue
        a, b = g[0]["start"], g[-1]["end"]
        step = (b - a) / len(toks)
        for k, tok in enumerate(toks):
            out.append({"start": a + k * step, "end": a + (k + 1) * step, "word": " " + tok,
                        "br": k == len(toks) - 1})  # конец строки, как её написал пользователь
    return out


def _ass_time(t):
    t = max(0.0, t)
    h = int(t // 3600)
    m = int(t % 3600 // 60)
    s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _ass_escape(s):
    return s.replace("\\", "/").replace("{", "(").replace("}", ")").replace("\n", " ")


def line_chars(fmt):
    return 40 if fmt == "horizontal" else 20


def _ass_col(rgb, alpha="00"):
    """'FFE500' (RGB) → '&H0000E5FF' (ASS: AABBGGRR)."""
    rgb = (str(rgb or "FFFFFF").lstrip("#") + "FFFFFF")[:6]
    return f"&H{alpha}{rgb[4:6]}{rgb[2:4]}{rgb[0:2]}".upper()


def build_ass(words, style, out_w, out_h, fmt, top_h=None, subs_y=None, look=None):
    """words — уже в секундах готового клипа. subs_y — где стоять строке (доля высоты, центр), если задано.
    look — внешний вид для уникализации: {"color", "hl", "outline", "box", "size", "chars", "upper", "shadow"}."""
    if not words or style == "off":
        return None
    look = look if isinstance(look, dict) else {}
    caps = style in ("caps", "tiktok") if look.get("upper") is None else bool(look["upper"])
    if fmt == "horizontal" or (fmt == "original" and out_w > out_h):
        fs = int(out_h * (0.056 if style == "classic" else 0.064))
    else:
        fs = int(out_w * (0.064 if style == "classic" else 0.074))
    fs = int(fs * max(0.7, min(1.4, float(look.get("size") or 1.0))))
    if subs_y is not None:
        margin = max(10, int(out_h * (1 - float(subs_y)) - fs * 0.6))
    elif fmt == "vertical":
        margin = int(out_h * 0.26)
    elif fmt == "facecam" and top_h:
        margin = int(out_h - top_h - fs * 0.55)
    else:
        margin = int(out_h * 0.07)
    prim = _ass_col(look.get("color") or "FFFFFF")
    box = bool(look.get("box"))
    outc = _ass_col(look.get("outline") or "000000", "30" if box else "00")
    bstyle = 3 if box else 1
    outw = max(6, fs // 6) if box else max(3, int(fs / 14 * float(look.get("ow") or 1.0)))
    shadow = int(look["shadow"]) if look.get("shadow") is not None else (2 if style == "classic" else 0)
    hl = _ass_col(look.get("hl") or "FFE500")
    head = (
        "[Script Info]\nScriptType: v4.00+\n"
        f"PlayResX: {out_w}\nPlayResY: {out_h}\nWrapStyle: 0\nScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Main,{FONT_NAME},{fs},{prim},{prim},{outc},&H64000000,1,0,0,0,100,100,0,0,{bstyle},"
        f"{outw},{shadow},2,60,60,{margin},1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    ev = []
    chars = int(look.get("chars") or 0) or (line_chars(fmt) if style == "classic" else 16)
    for g in group_lines(words, chars):
        toks = [_ass_escape(w["word"].strip()) for w in g]
        if caps:
            toks = [t.upper() for t in toks]
        a, b = g[0]["start"], max(g[-1]["end"], g[0]["start"] + 0.3)
        if style != "tiktok":
            ev.append(f"Dialogue: 0,{_ass_time(a)},{_ass_time(b)},Main,,0,0,0,,{' '.join(toks)}")
            continue
        for k, w in enumerate(g):
            wa = w["start"]
            wb = g[k + 1]["start"] if k + 1 < len(g) else b
            if wb - wa < 0.05:
                continue
            parts = [("{\\c&H" + hl[4:] + "&\\fscx112\\fscy112}" + t + r"{\r}") if j == k else t for j, t in enumerate(toks)]
            ev.append(f"Dialogue: 0,{_ass_time(wa)},{_ass_time(wb)},Main,,0,0,0,,{' '.join(parts)}")
    return head + "\n".join(ev) + "\n"


def _wrap(text, n):
    words, lines, cur = text.split(), [], ""
    for w in words:
        if cur and len(cur) + 1 + len(w) > n:
            lines.append(cur)
            cur = w
        else:
            cur = (cur + " " + w).strip()
    if cur:
        lines.append(cur)
    return "\n".join(lines[:4])


def _pick_music(path):
    if not path:
        return None
    if os.path.isdir(path):
        files = [os.path.join(path, f) for f in os.listdir(path)
                 if f.lower().endswith((".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac", ".opus"))]
        return random.choice(files) if files else None
    return path if os.path.isfile(path) else None


# ---------------------------------------------------------------- главный рендер
def output_size(fmt, src_w, src_h):
    if fmt in ("vertical", "facecam"):
        return 1080, 1920
    if fmt == "original":  # как у исходника (не больше 1080 по короткой стороне)
        w, h = src_w or 1920, src_h or 1080
        k = min(1.0, 1080 / min(w, h))
        return _even(w * k), _even(h * k)
    h = min(1080, _even(src_h or 1080))
    return _even((src_w or 1920) * h / (src_h or 1080)), h


IMG_EXT = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif")


def _probe_insert(path):
    """Размер, длительность и наличие звука у вставки."""
    out = run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height:format=duration",
               "-of", "json", path], capture_output=True, check=False).stdout.decode("utf-8", "replace")
    try:
        j = json.loads(out)
    except Exception:
        return None
    v = next((x for x in j.get("streams", []) if x.get("codec_type") == "video"), None)
    if not v:
        return None
    try:
        d = float(j.get("format", {}).get("duration") or 0)
    except ValueError:
        d = 0.0
    return {"w": int(v["width"]), "h": int(v["height"]), "dur": d,
            "audio": any(x.get("codec_type") == "audio" for x in j.get("streams", []))}


CHROMA_SIM = {"soft": 0.22, "normal": 0.30, "strong": 0.38}


def chroma_color(path, at=0.0, crop=None):
    """Цвет фона хромакея: берём пиксели по краям кадра вставки (там почти всегда фон) и считаем медиану.
    Если края не похожи на зелёный/синий экран — считаем, что фон зелёный."""
    import numpy as np
    vf = "scale=96:96:flags=area,format=rgb24"
    if crop:
        vf = f"crop=iw*{crop[0]:.4f}:ih*{crop[1]:.4f}:iw*{crop[2]:.4f}:ih*{crop[3]:.4f}," + vf
    try:
        raw = run(["ffmpeg", "-v", "error", "-ss", f"{max(0.0, at):.3f}", "-i", path, "-frames:v", "1", "-vf", vf,
                   "-f", "rawvideo", "-"], capture_output=True, check=False, timeout=60).stdout
        a = np.frombuffer(raw, dtype=np.uint8)[:96 * 96 * 3].reshape(96, 96, 3).astype(int)
    except Exception:
        return "0x00FF00"
    edge = np.concatenate([a[:6].reshape(-1, 3), a[-6:].reshape(-1, 3), a[:, :6].reshape(-1, 3), a[:, -6:].reshape(-1, 3)])
    r, g, b = (int(x) for x in np.median(edge, axis=0))
    if g > max(r, b) + 25 or b > max(r, g) + 25:
        return f"0x{r:02X}{g:02X}{b:02X}"
    return "0x00FF00"


def chroma_filter(it, path, tin, crop):
    """Фильтр «Убрать хромакей»: фон становится прозрачным, зелёная кайма по краям объекта убирается."""
    ck = it.get("chroma")
    if not ck:
        return ""
    if not isinstance(ck, dict):
        ck = {}
    color = ck.get("color") or "auto"
    if color == "auto":
        color = chroma_color(path, tin + 0.2, crop)
    elif color == "green":
        color = "0x00FF00"
    elif color == "blue":
        color = "0x0047BB"
    sim = CHROMA_SIM.get(ck.get("strength") or "normal", 0.28)
    try:
        rgb = int(str(color).replace("#", "").replace("0x", ""), 16)
        spill = "blue" if (rgb & 0xFF) > ((rgb >> 8) & 0xFF) else "green"
    except ValueError:
        spill = "green"
    # colorkey сравнивает цвета в RGB: серое, белое и кожа не становятся прозрачными, в отличие от chromakey
    return f"format=rgba,colorkey=color={color}:similarity={sim:.2f}:blend=0.08,format=gbrap,despill=type={spill}:mix=0.5:expand=0,"


def _insert_overlay(k, it, last, out_w, out_h, total, inputs, f, tmp):
    """Видео/картинка поверх ролика с заданной секунды. Возвращает (новая метка, метка звука, (t0,t1,громк.))."""
    path = (it or {}).get("path") or ""
    if not os.path.isfile(path):
        log(f"Вставка {k + 1}: файл не найден — пропускаю")
        return None
    info = _probe_insert(path)
    if not info:
        log(f"Вставка {k + 1}: не получилось прочитать файл — пропускаю")
        return None
    is_img = path.lower().endswith(IMG_EXT)
    tin = 0.0 if is_img else max(0.0, float(it.get("tin") or 0))
    tout = float(it.get("tout") or 0)
    if not is_img and info["dur"] > 0:
        if tout <= tin or tout > info["dur"]:
            tout = info["dur"]
        info["dur"] = max(0.3, tout - tin)
    cr = it.get("crop") or {}
    cl, ct = min(0.45, max(0.0, float(cr.get("l") or 0))), min(0.45, max(0.0, float(cr.get("t") or 0)))
    crr, cb = min(0.45, max(0.0, float(cr.get("r") or 0))), min(0.45, max(0.0, float(cr.get("b") or 0)))
    cw, chh = 1 - cl - crr, 1 - ct - cb
    info["w"], info["h"] = max(16, int(info["w"] * cw)), max(16, int(info["h"] * chh))
    at = max(0.0, float(it.get("at") or 0))
    if at >= total - 0.1:
        log(f"Вставка {k + 1}: секунда {at:.1f} позже конца ролика — пропускаю")
        return None
    d = float(it.get("dur") or 0)
    if d <= 0:
        d = 3.0 if is_img or info["dur"] <= 0 else info["dur"]
    d = max(0.3, min(d, total - at))
    width = min(1.0, max(0.15, float(it.get("width") or 0.86)))
    iw = _even(out_w * width)
    ih = _even(iw * info["h"] / max(1, info["w"]))
    if ih > out_h * 0.95:
        ih = _even(out_h * 0.95)
        iw = _even(ih * info["w"] / max(1, info["h"]))
    yc = min(0.95, max(0.05, float(it.get("y") if it.get("y") is not None else 0.5)))
    anim = it.get("anim") or "pop"
    idx = len(inputs)
    inputs.append(["-loop", "1", "-t", f"{d:.3f}", "-i", path] if is_img else ["-ss", f"{tin:.3f}", "-t", f"{d:.3f}", "-i", path])
    crop = f"crop=trunc(iw*{cw:.4f}/2)*2:trunc(ih*{chh:.4f}/2)*2:trunc(iw*{cl:.4f}):trunc(ih*{ct:.4f})," if (cw < 0.999 or chh < 0.999) else ""
    ck = chroma_filter(it, path, tin, (cw, chh, cl, ct) if (cw < 0.999 or chh < 0.999) else None)
    if ck:
        log(f"Вставка {k + 1}: убираю хромакей")
    ch = (f"[{idx}:v]{crop}fps=30,trim=0:{d:.3f},setpts=PTS-STARTPTS,{ck}scale={iw}:{ih}:force_original_aspect_ratio=increase,"
          f"crop={iw}:{ih},setsar=1,format=yuva420p")
    r = int(it.get("radius") if it.get("radius") is not None else max(8, iw // 28))
    if ck:
        r = 0  # фон уже прозрачный — скругление углов не нужно (и стёрло бы прозрачность)
    if r > 0:
        mk = os.path.join(tmp, f"ins{k}.pgm")
        write_round_mask(iw, ih, min(r, iw // 2, ih // 2), mk)
        midx = len(inputs)
        inputs.append(["-loop", "1", "-i", mk])
        f.append(ch + f"[ib{k}]")
        f.append(f"[{midx}:v]format=gray,scale={iw}:{ih}[im{k}];[ib{k}][im{k}]alphamerge=shortest=1[ir{k}]")
        ch = f"[ir{k}]null"
    fd = min(0.25, d / 4)
    if anim in ("fade", "pop"):
        ch += f",fade=t=in:st=0:d={fd:.2f}:alpha=1,fade=t=out:st={d - fd:.2f}:d={fd:.2f}:alpha=1"
    if anim == "pop":
        z = f"min(1,0.82+0.18*t/{fd:.2f})"
        ch += f",scale=w='trunc({iw}*{z}/2)*2':h='trunc({ih}*{z}/2)*2':eval=frame"
    ch += f",setpts=PTS+{at:.3f}/TB[iv{k}]"
    f.append(ch)
    y = f"{yc * out_h:.1f}-h/2"
    f.append(f"[{last}][iv{k}]overlay=x=(W-w)/2:y={y}:eof_action=pass:enable='between(t,{at:.3f},{at + d:.3f})'[io{k}]")
    mode = it.get("audio") or "main"
    alabel, span = None, None
    if info["audio"] and not is_img and mode in ("insert", "mix"):
        ms = int(at * 1000)
        f.append(f"[{idx}:a]atrim=0:{d:.3f},asetpts=PTS-STARTPTS,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
                 f"afade=t=in:d=0.08,afade=t=out:st={max(0, d - 0.15):.2f}:d=0.15,adelay={ms}|{ms}[ia{k}]")
        alabel = f"ia{k}"
        span = (at, at + d, 0.0 if mode == "insert" else 0.35)
    log(f"Вставка {k + 1}: с {at:.1f} с, {d:.1f} с, ширина {int(width * 100)}%")
    return f"io{k}", alabel, span


def render_clip(media, start, end, out_path, opts=None, words=None, peak=None, facecam=None):
    """media: {"src", "headers", "audio_src", "audio_headers", "width", "height"}
    words — слова с абсолютным временем (как в исходном видео); peak — время пика в исходном видео.
    facecam — {"rect": (x, y, w, h) в пикселях исходника} для формата facecam.
    Возвращает {"duration": итоговая длительность, "keep": куски, "words": слова в времени клипа, "peak": t}."""
    from .cutter import _pick_encoder, _venc, _encoder

    o = dict(DEFAULT_OPTS)
    o.update({k: v for k, v in (opts or {}).items() if v is not None})
    fmt = o["format"]
    if fmt == "facecam" and not (facecam and facecam.get("rect")):
        fmt = "vertical"
    dur = float(end - start)
    src_w, src_h = media.get("width") or 1920, media.get("height") or 1080
    rot = o.get("rotate") or "none"
    if rot not in ROTATIONS:
        rot = "none"
    raw_w, raw_h = src_w, src_h          # размеры до поворота (для закрытия старых субтитров)
    if rot in ("cw", "ccw"):
        src_w, src_h = src_h, src_w
        if fmt == "facecam":
            fmt = "vertical"             # после поворота рамка камеры уже не там
    speed = min(2.0, max(0.5, float(o.get("speed") or 1.0)))
    out_w, out_h = output_size(fmt, src_w, src_h)

    keep = find_keep_segments(media, start, dur) if o["jumpcut"] else [(0.0, dur)]
    mapper = make_mapper(keep)
    total = sum(b - a for a, b in keep)
    if len(keep) > 1:
        log(f"Вырезаю паузы: −{dur - total:.1f} с")

    # слова и пик — во времени готового клипа
    rel_words = []
    for w in words or []:
        t0 = mapper(w["start"] - start)
        t1 = mapper(min(w["end"], end) - start)
        if t0 is None:
            continue
        rel_words.append({"start": t0, "end": t1 if t1 is not None else t0 + 0.25, "word": w["word"]})
    tpeak = mapper(peak - start) if peak is not None else None
    if abs(speed - 1.0) > 1e-3:
        for w in rel_words:
            w["start"] /= speed
            w["end"] /= speed
        if tpeak is not None:
            tpeak /= speed
        total = total / speed

    tmp = tempfile.mkdtemp(prefix="sc_")
    try:
        os.makedirs(os.path.join(tmp, "fonts"), exist_ok=True)
        if os.path.isfile(FONT_FILE):
            shutil.copy(FONT_FILE, os.path.join(tmp, "fonts", "font.ttf"))

        inputs = [ff_input(media["src"], start, media.get("headers"), dur)]
        a_idx = 0
        if media.get("audio_src"):
            inputs.append(ff_input(media["audio_src"], start, media.get("audio_headers") or media.get("headers"), dur))
            a_idx = 1
        elif not is_remote(media["src"]):
            pi = _probe_insert(media["src"])
            if pi and not pi["audio"]:          # у видео нет звука — подкладываем тишину
                a_idx = len(inputs)
                inputs.append(["-f", "lavfi", "-t", f"{dur:.3f}", "-i", "anullsrc=r=48000:cl=stereo"])
        music = _pick_music(o["music"])
        m_idx = None
        if music:
            try:
                mlen = probe_duration(music)
            except Exception:
                mlen = 0
            off = random.uniform(0, max(0.0, mlen - total - 1)) if mlen > total + 2 else 0.0
            m_idx = len(inputs)
            inputs.append(["-stream_loop", "-1", "-ss", f"{off:.2f}", "-i", music])
        wm = o["watermark"] if o["watermark"] and os.path.isfile(o["watermark"]) else None
        w_idx = None
        if wm:
            w_idx = len(inputs)
            inputs.append(["-i", wm])

        f = []
        sel = ""
        if len(keep) > 1:
            sel = "+".join(f"between(t,{a:.3f},{b:.3f})" for a, b in keep)
        v = f"[0:v]trim=0:{dur:.3f},setpts=PTS-STARTPTS,fps=30"
        if sel:
            v += f",select='{sel}',setpts=N/30/TB"
        cover = o.get("cover")
        if cover and cover.get("mode", "off") != "off":
            by = _even(max(0.0, min(1.0, float(cover["y0"]))) * raw_h)
            bh = _even(max(0.02, min(1.0, float(cover["y1"])) - float(cover["y0"])) * raw_h)
            bh = min(bh, raw_h - by)
            f.append(v + "[raw]")
            if cover["mode"] == "plate":   # полупрозрачная тёмная плашка
                f.append(f"[raw]drawbox=x=0:y={by}:w=iw:h={bh}:color=black@0.9:t=fill[cov]")
            elif cover["mode"] == "fill":  # заполнить фоном вокруг
                f.append(f"[raw]delogo=x=1:y={max(1, by)}:w={raw_w - 2}:h={min(bh, raw_h - max(1, by) - 1)}[cov]")
            else:                          # сильное размытие
                lr = max(2, min(28, bh // 4 - 1))
                cr = max(1, min(lr, bh // 8 - 1))
                f.append(f"[raw]split=2[cv0][cv1];[cv1]crop=iw:{bh}:0:{by},"
                         f"boxblur=luma_radius={lr}:luma_power=4:chroma_radius={cr}:chroma_power=4[cvb];[cv0][cvb]overlay=0:{by}[cov]")
            v = "[cov]null"
        if rot != "none":
            v += "," + ROTATIONS[rot]
        tw = tweak_filter(o.get("tweak"))
        if tw:
            v += "," + tw
        if abs(speed - 1.0) > 1e-3:
            v += f",setpts=PTS/{speed:.4f},fps=30"
        if LOOKS.get(o.get("look")):
            v += "," + LOOKS[o["look"]]
        f.append(v + "[src]")

        radius, gap = int(o.get("radius") or 0), int(o.get("gap") or 0)
        styled = radius > 0 or gap > 0
        if styled and gap == 0:
            gap = 24  # скруглённым углам нужен хоть небольшой отступ, иначе их не видно
        mask_n = [0]

        def rounded(label_in, w, h, label_out):
            """Скругляет углы части [label_in] размером w×h → [label_out] с прозрачностью."""
            k = mask_n[0]
            mask_n[0] += 1
            write_round_mask(w, h, radius, os.path.join(tmp, f"m{k}.pgm"))
            idx = len(inputs)
            inputs.append(["-loop", "1", "-i", f"m{k}.pgm"])
            f.append(f"[{idx}:v]format=gray,scale={w}:{h}[mk{k}];"
                     f"[{label_in}]format=yuva420p[pa{k}];[pa{k}][mk{k}]alphamerge[{label_out}]")

        def blur_bg(label_in, label_out):
            bw, bh = (480, 270) if out_w > out_h else (270, 480)
            f.append(f"[{label_in}]scale={bw}:{bh}:force_original_aspect_ratio=increase,crop={bw}:{bh},boxblur=10:2,"
                     f"eq=brightness=-0.08,scale={out_w}:{out_h},setsar=1[{label_out}]")

        top_h = None
        if fmt == "vertical" and styled:
            fw = 1080 - 2 * gap
            fh = _even(fw * src_h / src_w)
            f.append("[src]split=2[a][b]")
            blur_bg("a", "bg")
            f.append(f"[b]scale={fw}:{fh},setsar=1[fg0]")
            rounded("fg0", fw, fh, "fg")
            f.append("[bg][fg]overlay=(W-w)/2:(H-h)/2[lay]")
        elif fmt == "vertical":
            f.append("[src]split=2[a][b];"
                     "[a]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,boxblur=8:1,scale=1080:1920[bg];"
                     "[b]scale=1080:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2[lay]")
        elif fmt == "facecam":
            from .facecam import top_height
            x, y, w, h = [int(round(v)) for v in facecam["rect"]]
            x, y = max(0, min(x, src_w - 2)), max(0, min(y, src_h - 2))
            w, h = _even(min(w, src_w - x)), _even(min(h, src_h - y))
            top_h = int(facecam.get("top_h") or top_height(w, h)) // 2 * 2
            bot_h = 1920 - top_h
            gx = facecam.get("game_cx", 0.5)
            s = max(1080 / src_w, bot_h / src_h)
            sw, sh = max(1080, _even(src_w * s)), max(bot_h, _even(src_h * s))
            cx = int(min(max(0, gx * sw - 540), sw - 1080))
            masks = list(facecam.get("masks") or [])
            if facecam.get("mask") and not masks:
                masks = [(x, y, w, h)]
            gsrc, cur = "", "b"
            for k, (mx, my, mw, mh) in enumerate(masks):
                # кусок вебки попал в игровую часть — размываем, чтобы лицо не дублировалось
                mx, my = int(max(0, mx)), int(max(0, my))
                mw, mh = _even(min(mw, src_w - mx)), _even(min(mh, src_h - my))
                gsrc += (f"[{cur}]split=2[m{k}a][m{k}b];[m{k}b]crop={mw}:{mh}:{mx}:{my},boxblur=25:3[m{k}c];"
                         f"[m{k}a][m{k}c]overlay={mx}:{my}[m{k}];")
                cur = f"m{k}"
            gsrc += f"[{cur}]"
            if not styled:
                f.append(f"[src]split=2[a][b];"
                         f"[a]crop={w}:{h}:{x}:{y},scale=1080:{top_h}:force_original_aspect_ratio=increase,crop=1080:{top_h},setsar=1[top];"
                         f"{gsrc}scale={sw}:{sh},crop=1080:{bot_h}:{cx}:{(sh - bot_h) // 2},setsar=1[bot];"
                         f"[top][bot]vstack=inputs=2[lay]")
            else:
                iw = 1080 - 2 * gap
                th = _even(top_h - gap * 1.5)
                bh = _even(bot_h - gap * 1.5)
                s2 = max(iw / src_w, bh / src_h)
                sw2, sh2 = max(iw, _even(src_w * s2)), max(bh, _even(src_h * s2))
                cx2 = int(min(max(0, gx * sw2 - iw / 2), sw2 - iw))
                f.append("[src]split=3[a][b][c]")
                blur_bg("c", "bg")
                f.append(f"[a]crop={w}:{h}:{x}:{y},scale={iw}:{th}:force_original_aspect_ratio=increase,crop={iw}:{th},setsar=1[t0]")
                f.append(f"{gsrc}scale={sw2}:{sh2},crop={iw}:{bh}:{cx2}:{(sh2 - bh) // 2},setsar=1[b0]")
                rounded("t0", iw, th, "t1")
                rounded("b0", iw, bh, "b1")
                f.append(f"[bg][t1]overlay={gap}:{gap}[l1];[l1][b1]overlay={gap}:{top_h + gap // 2}[lay]")
        elif styled:
            iw = out_w - 2 * gap
            ih = _even(iw * out_h / out_w)  # пропорции кадра сохраняем
            f.append("[src]split=2[a][b]")
            blur_bg("a", "bg")
            f.append(f"[b]scale={iw}:{ih},setsar=1[fg0]")
            rounded("fg0", iw, ih, "fg")
            f.append("[bg][fg]overlay=(W-w)/2:(H-h)/2[lay]")
        else:
            f.append(f"[src]scale={out_w}:{out_h},setsar=1[lay]")
        last = "lay"
        if o.get("vignette"):
            f.append(f"[{last}]vignette=angle=PI/5[vg]")
            last = "vg"
        if o.get("grain"):
            f.append(f"[{last}]noise=alls=7:allf=t+u[gr]")
            last = "gr"

        if o["zoom"] and tpeak is not None:
            z = f"(1+0.13*exp(-pow((t-{tpeak:.2f})/0.9,2)))"
            f.append(f"[{last}]scale=w='trunc(iw*{z}/2)*2':h='trunc(ih*{z}/2)*2':eval=frame,crop={out_w}:{out_h}[zm]")
            last = "zm"

        intro = o.get("intro") or "none"
        if intro == "fade":        # из чёрного
            f.append(f"[{last}]fade=t=in:st=0:d=0.45[it]")
            last = "it"
        elif intro == "flash":     # вспышка
            f.append(f"[{last}]fade=t=in:st=0:d=0.3:color=white[it]")
            last = "it"
        elif intro == "zoom":      # начинается приближенным и плавно отъезжает
            z = "(1+0.12*pow(max(0\\,1-t/0.7)\\,2))"
            f.append(f"[{last}]scale=w='trunc(iw*{z}/2)*2':h='trunc(ih*{z}/2)*2':eval=frame,crop={out_w}:{out_h}[it]")
            last = "it"
        if wm:
            pos = {"tl": "30:30", "tr": "W-w-30:30", "bl": "30:H-h-30", "br": "W-w-30:H-h-30"}.get(o["wm_pos"], "W-w-30:30")
            f.append(f"[{w_idx}:v]scale={int(out_w * 0.17)}:-1,format=rgba,colorchannelmixer=aa=0.85[wm];"
                     f"[{last}][wm]overlay={pos}[wmo]")
            last = "wmo"

        ass = build_ass(rel_words, o["subs_style"], out_w, out_h, fmt, top_h, o.get("subs_y"), o.get("sub_look"))
        if ass:
            with open(os.path.join(tmp, "subs.ass"), "w", encoding="utf-8") as fh:
                fh.write(ass)
            f.append(f"[{last}]subtitles=subs.ass:fontsdir=fonts[sb]")
            last = "sb"

        # вставки — поверх субтитров, чтобы текст не налезал на рекламу
        ins_audio = []          # (метка звука вставки) для микса в конце
        main_vol = []           # (t0, t1, громкость основного звука)
        for k, it in enumerate(o.get("inserts") or []):
            res = _insert_overlay(k, it, last, out_w, out_h, total, inputs, f, tmp)
            if res:
                last, alabel, span = res
                if alabel:
                    ins_audio.append(alabel)
                if span:
                    main_vol.append(span)


        horiz = fmt == "horizontal" or (fmt == "original" and out_w > out_h * 1.05)
        fs_hook = int(out_w * (0.072 if not horiz else 0.036))
        wrap_n = 18 if not horiz else 34
        if o["hook"].strip():
            with open(os.path.join(tmp, "hook.txt"), "w", encoding="utf-8") as fh:
                fh.write(_wrap(o["hook"].strip(), wrap_n))
            hs = min(float(o["hook_secs"]), max(1.0, total - 0.5))
            pos = o.get("hook_pos") or "top"
            if fmt == "vertical":
                yb = {"top": "h*0.16", "upper": "h*0.24", "center": "h*0.38"}.get(pos, "h*0.16")
            else:
                yb = {"top": "h*0.07", "upper": "h*0.14", "center": "h*0.36"}.get(pos, "h*0.07")
            # мягкое появление: текст чуть всплывает и проявляется, в конце плавно гаснет
            y = f"{yb}+{fs_hook // 3}*max(0,1-t/0.35)"
            st = _text_style(o.get("hook_style"), fs_hook, o.get("accent"))
            f.append(f"[{last}]drawtext=fontfile=fonts/font.ttf:textfile=hook.txt:{st}:fontsize={fs_hook}:"
                     f"line_spacing={fs_hook // 5}:text_align=C:x=(w-text_w)/2:y='{y}':enable='lt(t,{hs:.2f})':"
                     f"alpha='min(min(1,t/0.3),if(lt(t,{hs - 0.4:.2f}),1,({hs:.2f}-t)/0.4))'[hk]")
            last = "hk"
        if o["endcard"].strip():
            with open(os.path.join(tmp, "end.txt"), "w", encoding="utf-8") as fh:
                fh.write(_wrap(o["endcard"].strip(), wrap_n))
            t0 = max(0.0, total - 2.2)
            es = o.get("end_style") or "accent"
            if es == "bottom":
                st, ey = _text_style("box", fs_hook, None), "h*0.74" if fmt == "vertical" else "h*0.78"
            elif es == "clean":
                st, ey = _text_style("clean", fs_hook, None), "(h-text_h)/2"
            else:
                st, ey = _text_style("accent", fs_hook, o.get("accent")), "(h-text_h)/2"
            f.append(f"[{last}]drawtext=fontfile=fonts/font.ttf:textfile=end.txt:{st}:fontsize={fs_hook}:"
                     f"line_spacing={fs_hook // 5}:text_align=C:x=(w-text_w)/2:y={ey}:enable='gte(t,{t0:.2f})':"
                     f"alpha='min(1,(t-{t0:.2f})/0.3)'[ec]")
            last = "ec"

        a = f"[{a_idx}:a]atrim=0:{dur:.3f},asetpts=PTS-STARTPTS"
        if sel:
            a += f",aselect='{sel}',asetpts=N/SR/TB"
        if abs(speed - 1.0) > 1e-3:
            a += "," + atempo_chain(speed)
        a += ",aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"
        a += audio_filter(o.get("audio"))
        a += ",loudnorm=I=-14:TP=-1.5:LRA=11"
        for t0, t1, vol in main_vol:
            a += f",volume=enable='between(t,{t0:.3f},{t1:.3f})':volume={vol:.2f}"
        if m_idx is not None:
            f.append(a + ",asplit=2[sp1][sp2]")
            f.append(f"[{m_idx}:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,volume={float(o['music_vol']):.2f}[mu];"
                     "[mu][sp2]sidechaincompress=threshold=0.03:ratio=9:attack=20:release=400[duck];"
                     "[sp1][duck]amix=inputs=2:duration=first:normalize=0[aout]")
        else:
            f.append(a + "[aout]")
        if ins_audio:
            f.append("[aout]anull[amain];[amain]" + "".join(f"[{x}]" for x in ins_audio) +
                     f"amix=inputs={len(ins_audio) + 1}:duration=first:normalize=0[aout2]")
            aout_label = "aout2"
        else:
            aout_label = "aout"

        cmd = ["ffmpeg", "-v", "error", "-y"]
        for i in inputs:
            cmd += i
        cmd += ["-filter_complex", ";".join(f), "-map", f"[{last}]", "-map", f"[{aout_label}]", "-t", f"{total:.3f}",
                "VENC", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", *meta_args(), "-movflags", "+faststart",
                os.path.abspath(out_path)]

        def go(name):
            i = cmd.index("VENC")
            run_proc(cmd[:i] + _venc(name, int(o["crf"]), o["preset"]) + cmd[i + 1:],
                     timeout=max(240.0, dur * 14), cwd=tmp)

        enc = _pick_encoder()
        try:
            go(enc)
        except RuntimeError:
            if enc != "nvenc":
                raise
            log("Видеокарта не справилась с кодированием — перехожу на процессор")
            _encoder["name"] = "x264"
            go("x264")
        from .meta import finalize
        finalize(out_path)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return {"duration": total, "keep": keep, "words": rel_words, "peak": tpeak, "format": fmt}


# ---------------------------------------------------------------- обложка
def make_thumbnail(video_path, out_jpg, hint=None):
    """Выбирает самый выразительный кадр (резкость × насыщенность) около пика и сохраняет JPG."""
    try:
        d = probe_duration(video_path)
    except Exception:
        return None
    a = max(0.0, (hint if hint is not None else d / 2) - 3)
    b = min(d, a + 6)
    w, h = 192, 0
    try:
        raw = run_proc(["ffmpeg", "-v", "error", "-ss", f"{a:.2f}", "-i", video_path, "-t", f"{b - a:.2f}",
                        "-vf", "fps=3,scale=192:-2,format=rgb24", "-f", "rawvideo", "-"], timeout=120)
        probe = run_proc(["ffmpeg", "-v", "error", "-i", video_path, "-frames:v", "1",
                          "-vf", "scale=192:-2,format=rgb24", "-f", "rawvideo", "-"], timeout=60)
        h = len(probe) // (w * 3)
        fr = np.frombuffer(raw, dtype=np.uint8)
        n = fr.size // (w * h * 3)
        best_t, best = (a + b) / 2, -1
        for i in range(n):
            img = fr[i * w * h * 3:(i + 1) * w * h * 3].reshape(h, w, 3).astype(np.float32)
            g = img.mean(axis=2)
            lap = np.abs(4 * g[1:-1, 1:-1] - g[:-2, 1:-1] - g[2:, 1:-1] - g[1:-1, :-2] - g[1:-1, 2:]).var()
            sat = (img.max(axis=2) - img.min(axis=2)).mean()
            bright = g.mean()
            score = lap * (1 + sat / 60) * (0.3 if bright < 25 or bright > 235 else 1)
            if score > best:
                best, best_t = score, a + i / 3
        run_proc(["ffmpeg", "-v", "error", "-y", "-ss", f"{best_t:.2f}", "-i", video_path, "-frames:v", "1",
                  "-q:v", "3", out_jpg], timeout=60)
        return out_jpg
    except Exception as e:
        log(f"Обложка не получилась ({str(e)[:80]})")
        return None
