"""Журнал прогнозов и проверка после матча.

Каждый выпущенный прогноз записывается в data/football/predictions.json (матч, дата прогноза, счёт, вероятности,
файл ролика). После матча агент берёт реальный счёт из ESPN и ставит статус:
  exact   — угадан точный счёт;
  outcome — угадан исход (победитель или ничья);
  miss    — не угадали;
  void    — матч перенесён/отменён.
Для сбывшихся прогнозов делается ролик-подтверждение. Общая статистика считается честно — по всем прогнозам.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import random
import shutil
import tempfile
import threading

import numpy as np

try:
    import cv2
except ImportError:  # pragma: no cover
    cv2 = None

from . import zalip as ZL
from .fixtures import ESPN, _get_json, _parse_event
from .leagues import GEOS, LEAGUES

_lock = threading.Lock()


def _path(data_dir):
    return os.path.join(data_dir, "football", "predictions.json")


def load(data_dir):
    try:
        with open(_path(data_dir), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


def save(data_dir, items):
    p = _path(data_dir)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=1)
    os.replace(p + ".tmp", p)


def record(data_dir, m, video_file, geo="BR"):
    """Записать выпущенный прогноз. Один матч — одна запись (варианты роликов добавляются к ней)."""
    with _lock:
        items = load(data_dir)
        key = m.get("id") or f"{m['home']}|{m['away']}|{(m.get('date') or '')[:10]}"
        for it in items:
            if it["key"] == key:
                if video_file and video_file not in it["videos"]:
                    it["videos"].append(video_file)
                save(data_dir, items)
                return it
        it = {"key": key, "event_id": m.get("id"), "league": m.get("league"), "geo": geo,
              "home": m["home"], "away": m["away"], "home_abbr": m.get("home_abbr"), "away_abbr": m.get("away_abbr"),
              "home_color": m.get("home_color"), "home_color2": m.get("home_color2"),
              "away_color": m.get("away_color"), "away_color2": m.get("away_color2"),
              "match_date": m.get("date"), "when": m.get("when"),
              "made_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
              "pred": [int(m["score_home"]), int(m["score_away"])], "probs": m.get("probs"),
              "videos": [video_file] if video_file else [], "status": "pending" if m.get("id") else "manual",
              "real": None, "proof": None}
        items.append(it)
        save(data_dir, items)
        return it


def _outcome(h, a):
    return 0 if h > a else 1 if h == a else 2


def check(data_dir, log=print):
    """Проверяет все прогнозы, у которых матч уже должен был закончиться. Возвращает список обновлённых."""
    items = load(data_dir)
    now = dt.datetime.now(dt.timezone.utc)
    changed = []
    for it in items:
        if it["status"] != "pending" or not it.get("event_id") or not it.get("match_date"):
            continue
        try:
            start = dt.datetime.fromisoformat(it["match_date"].replace("Z", "+00:00"))
        except Exception:
            continue
        if now < start + dt.timedelta(hours=2):
            continue
        slug = LEAGUES.get(it["league"], {}).get("espn")
        if not slug:
            continue
        found = None
        for d in (start.date(), start.date() - dt.timedelta(days=1), start.date() + dt.timedelta(days=1)):
            try:
                js = _get_json(ESPN.format(slug=slug, d=d.strftime("%Y%m%d")))
            except Exception:
                continue
            for e in js.get("events", []):
                if str(e.get("id")) == str(it["event_id"]):
                    found = e
                    break
            if found:
                break
        if not found:
            if now > start + dt.timedelta(days=5):
                it["status"] = "void"
                changed.append(it)
            continue
        st = ((found.get("status") or {}).get("type") or {})
        if st.get("state") != "post":
            if st.get("name", "").upper() in ("STATUS_POSTPONED", "STATUS_CANCELED", "STATUS_ABANDONED"):
                it["status"] = "void"
                changed.append(it)
            continue
        m = _parse_event(found, it["league"])
        if m is None or m.get("home_score") is None:
            continue
        rh, ra = m["home_score"], m["away_score"]
        ph, pa = it["pred"]
        it["real"] = [rh, ra]
        it["checked_at"] = now.strftime("%Y-%m-%d %H:%M")
        if (rh, ra) == (ph, pa):
            it["status"] = "exact"
        elif _outcome(rh, ra) == _outcome(ph, pa):
            it["status"] = "outcome"
        else:
            it["status"] = "miss"
        log(f"Проверка: {it['home']} x {it['away']} — прогноз {ph}:{pa}, факт {rh}:{ra} → {it['status']}")
        changed.append(it)
    if changed:
        save(data_dir, items)
    return changed


def stats(items):
    done = [i for i in items if i["status"] in ("exact", "outcome", "miss")]
    hits = [i for i in done if i["status"] in ("exact", "outcome")]
    return {"total": len(done), "hits": len(hits), "exact": sum(i["status"] == "exact" for i in done),
            "pending": sum(i["status"] == "pending" for i in items),
            "rate": round(len(hits) / len(done), 3) if done else None}


# ======================================================================
#                      Ролик-подтверждение «ACERTAMOS»
# ======================================================================
PT = {
    "remember": "Lembra da nossa previsão?",
    "made": "Previsão feita em {d}",
    "pred": "NOSSA PREVISÃO",
    "real": "RESULTADO REAL",
    "exact": "ACERTAMOS EM CHEIO!",
    "outcome": "ACERTAMOS O VENCEDOR!" ,
    "outcome_draw": "ACERTAMOS O EMPATE!",
    "record": "Nosso histórico: {h} acertos em {t} previsões",
    "cta": "Segue pra ver a próxima previsão!",
    "v_intro": ["Lembra da nossa simulação de {h} contra {a}, feita no dia {d}?",
                "No dia {d}, a gente simulou {h} contra {a}. Bora conferir?",
                "Olha só a previsão que a gente fez no dia {d} para {h} contra {a}."],
    "v_pred": "A previsão era {h} {ph}, {a} {pa}.",
    "v_real": "E o resultado real? {h} {rh}, {a} {ra}!",
    "v_exact": ["Placar exato! Acertamos em cheio!", "Na mosca! Placar certinho!"],
    "v_outcome": ["Acertamos o vencedor!", "O vencedor foi o mesmo que a gente previu!"],
    "v_outcome_draw": ["Acertamos o empate!"],
    "v_record": "No total, {h} de {t} previsões certas. Segue pra não perder a próxima!",
}


def _last_frames(video, seconds=3.5, fps=30):
    """Последние секунды исходной залипалки (финальная заставка с прогнозом) — кадры BGR."""
    if not video or not os.path.isfile(video):
        return []
    cap = cv2.VideoCapture(video)
    n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    start = max(0, n - int(seconds * fps))
    cap.set(cv2.CAP_PROP_POS_FRAMES, start)
    out = []
    while True:
        ok, fr = cap.read()
        if not ok:
            break
        out.append(cv2.resize(fr, (540, 960), interpolation=cv2.INTER_AREA))
    cap.release()
    return out


def make_proof_video(it, all_items, out_path, settings=None, data_dir=None, progress=None, seed=None):
    settings = settings or {}
    prog = progress or (lambda *_: None)
    rng = random.Random(seed)
    geo = it.get("geo") or "BR"
    lang = GEOS[geo]["lang"]
    T = PT
    h, a = it["home"], it["away"]
    ph, pa = it["pred"]
    rh, ra = it["real"]
    st = stats(all_items)
    made = it["made_at"][:10]
    d_txt = f"{made[8:10]}/{made[5:7]}"
    kind = "exact" if it["status"] == "exact" else ("outcome_draw" if rh == ra else "outcome")
    colors = ZL.team_colors(it)
    theme = rng.choice(ZL.THEMES)

    # голос
    narr = []
    from . import voice as VC
    cfg = VC.voice_cfg(settings, data_dir, required=settings.get("foot_voice", True))
    t_cursor = 0.4
    beats = {}
    if cfg:
        prog("Озвучка…", 0.05)
        for name, text in (("intro", rng.choice(T["v_intro"]).format(h=h, a=a, d=d_txt)),
                           ("pred", T["v_pred"].format(h=h, a=a, ph=ph, pa=pa)),
                           ("real", T["v_real"].format(h=h, a=a, rh=rh, ra=ra)),
                           ("verdict", rng.choice(T["v_" + kind])),
                           ("record", T["v_record"].format(h=st["hits"], t=st["total"]))):
            clip, _ = VC.say(text, cfg, lang)
            beats[name] = t_cursor
            narr.append((t_cursor, clip))
            t_cursor += len(clip) / VC.SR + (0.5 if name in ("real",) else 0.25)
    else:
        for name, dur in (("intro", 3.0), ("pred", 2.6), ("real", 3.0), ("verdict", 2.2), ("record", 3.4)):
            beats[name] = t_cursor
            t_cursor += dur
    total = t_cursor + 1.6

    # ---- текст
    ts, es = ZL._ts, ZL._esc
    (ca, _), (cb, _) = colors
    L = ["[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\nWrapStyle: 0\n",
         "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
         "Style: Top,DejaVu Sans,60,&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,1,0,0,0,100,100,0,0,1,6,3,8,60,60,110,1",
         "Style: Date,DejaVu Sans,40,&H00101010,&H00FFFFFF,&H0000D7FF,&H0000D7FF,1,0,0,0,100,100,1,0,3,14,0,5,10,10,10,1",
         "Style: Lab,DejaVu Sans,38,&H00E0E0E0,&H00FFFFFF,&H00000000,&H96000000,1,0,0,0,100,100,3,0,1,4,2,5,10,10,10,1",
         "Style: Sc,DejaVu Sans,74,&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,1,0,0,0,100,100,0,0,1,6,3,5,10,10,10,1",
         "Style: Stamp,DejaVu Sans,72,&H0050E050,&H00FFFFFF,&H00000000,&H96000000,1,0,0,0,100,100,2,-6,1,8,4,5,10,10,10,1",
         "Style: Rec,DejaVu Sans,46,&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,1,0,0,0,100,100,0,0,1,5,2,5,60,60,10,1",
         "\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]

    def ev(t0, t1, style, txt, layer=0):
        L.append(f"Dialogue: {layer},{ts(t0)},{ts(t1)},{style},,0,0,0,,{txt}")

    ev(0, total, "Top", f"{{\\fad(200,0)}}{es(T['remember'])}")
    ev(0.2, beats["real"], "Date", f"{{\\pos(540,300)\\fad(200,0)}}{es(T['made'].format(d=d_txt + '/' + made[:4]))}")
    yp, yr = 1230, 1460
    t_pred, t_real = beats["pred"], beats["real"]
    ev(t_pred, total, "Lab", f"{{\\pos(540,{yp - 70})\\fad(200,0)}}{T['pred']}", 2)
    ev(t_pred, total, "Sc", f"{{\\pos(540,{yp})\\fad(200,0)}}{es(h)} {ph} x {pa} {es(a)}", 2)
    ev(t_real, total, "Lab", f"{{\\pos(540,{yr - 70})\\fad(200,0)}}{T['real']}", 2)
    ev(t_real + 0.6, total, "Sc", f"{{\\pos(540,{yr})\\fad(150,0)\\t(0,200,\\fscx125\\fscy125)\\t(200,420,\\fscx100\\fscy100)}}{es(h)} {rh} x {ra} {es(a)}", 2)
    ev(beats["verdict"], total, "Stamp", f"{{\\pos(540,1000)\\fad(80,0)\\t(0,160,\\fscx140\\fscy140)\\t(160,380,\\fscx100\\fscy100)}}{T[kind]} ✓", 4)
    ev(beats["record"], total, "Rec", f"{{\\pos(540,1640)\\fad(200,0)}}{es(T['record'].format(h=st['hits'], t=st['total']).replace(' 1 acertos', ' 1 acerto').replace(' 1 previsões', ' 1 previsão'))}", 3)
    ev(total - 1.6, total, "Rec", f"{{\\pos(540,1760)\\fad(200,0)}}{es(T['cta'])}", 3)

    tmp = tempfile.mkdtemp(prefix="proof_")
    try:
        os.makedirs(os.path.join(tmp, "fonts"), exist_ok=True)
        if os.path.isfile(ZL.FONT_FILE):
            shutil.copy(ZL.FONT_FILE, os.path.join(tmp, "fonts", "font.ttf"))
        with open(os.path.join(tmp, "over.ass"), "w", encoding="utf-8") as f:
            f.write("\n".join(L) + "\n")
        # звук: музыка + «ура» на вердикте + голос
        audio = ZL.synth_audio([], total, rng, [beats["verdict"]], total + 20, True) * (0.5 if narr else 1.0)
        for t0, clip in narr:
            i = int(t0 * ZL.SR)
            j = min(len(audio), i + len(clip))
            if i < j:
                audio[i:j] += clip[: j - i]
        audio = audio / (np.max(np.abs(audio)) or 1) * 0.9
        ZL.write_wav(os.path.join(tmp, "a.wav"), audio)

        prog("Беру кадры исходного прогноза…", 0.15)
        orig = []
        for v in it.get("videos") or []:
            orig = _last_frames(v)
            if orig:
                break
        bg = ZL.make_bg(theme, rng)
        fps = 30
        p = ZL._ffmpeg_writer(out_path, tmp, fps, "a.wav", 1080, 1920, settings.get("quality", "std"))
        n = int(total * fps)
        mask = None
        try:
            for i in range(n):
                t = i / fps
                img = bg.copy()
                # «телефон» с финалом исходного ролика (до момента вердикта), потом он уменьшается
                if orig:
                    k = min(len(orig) - 1, int((t % (len(orig) / fps)) * fps)) if t < t_real else len(orig) - 1
                    fr = orig[k]
                    scale = 0.95 if t < t_pred else max(0.55, 0.95 - (t - t_pred) * 0.5)
                    w, hh = int(540 * scale), int(960 * scale)
                    small = cv2.resize(fr, (w, hh), interpolation=cv2.INTER_AREA)
                    if t > beats["verdict"]:
                        small = cv2.addWeighted(small, 0.55, np.zeros_like(small), 0.45, 0)
                    x, y = (1080 - w) // 2, 360 if t < t_pred else int(360 - (1 - scale / 0.95) * 120)
                    cv2.rectangle(img, (x - 14, y - 14), (x + w + 14, y + hh + 14), (20, 20, 20), -1, cv2.LINE_AA)
                    cv2.rectangle(img, (x - 14, y - 14), (x + w + 14, y + hh + 14), theme["line"], 4, cv2.LINE_AA)
                    img[y:y + hh, x:x + w] = small
                # плашки под счётами
                for yy, t0 in ((1230, t_pred), (1460, t_real)):
                    if t >= t0:
                        a_ = min(1.0, (t - t0) / 0.3)
                        ov = img.copy()
                        cv2.rectangle(ov, (90, yy - 120), (990, yy + 60), (15, 15, 15), -1)
                        img = cv2.addWeighted(ov, 0.6 * a_, img, 1 - 0.6 * a_, 0)
                if t >= beats["verdict"]:
                    a_ = min(1.0, (t - beats["verdict"]) / 0.25)
                    cv2.rectangle(img, (90, 1340), (990, 1520), (60, 200, 60), int(2 + 6 * a_), cv2.LINE_AA)
                p.stdin.write(img.tobytes())
                if i % 30 == 0:
                    prog(f"Рендер подтверждения: {int(100 * i / n)}%", 0.2 + 0.78 * i / n)
            p.stdin.close()
            err = p.stderr.read()
            p.wait()
        except BaseException:
            p.kill()
            p.wait()
            raise
        if p.returncode != 0:
            raise RuntimeError("ffmpeg: " + err.decode("utf-8", "replace")[-400:])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    cap = {"title": f"Previsão confirmada ✅ {h} x {a}",
           "description": (f"No dia {d_txt} nossa simulação deu {h} {ph} x {pa} {a}. Resultado real: {h} {rh} x {ra} {a}. "
                           f"Já são {st['hits']} acertos em {st['total']} previsões. Segue pra próxima!"),
           "hashtags": ["futebol", "previsao", "acertamos", "palpite", "simulacao", "fyp"]}
    return {"file": out_path, "match": f"{h} x {a}", "score": f"{rh}-{ra}", "status": it["status"],
            "duration": round(total, 1), "voice": bool(narr), "caption": cap}
