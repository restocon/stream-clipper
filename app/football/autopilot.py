"""Автопилот: один запуск = все ролики на день для выбранной страны.

1. Находит ближайшие матчи (сначала лиги страны, если их нет — топ-лиги мира).
2. Для каждого считает прогноз и «интересность», выбирает лучшие.
3. Делает залипалки (разные форматы, не повторяет вчерашние).
4. Собирает горячие новости и делает новостные ролики (сколько — зависит от количества новостей).
5. Складывает всё в папку дня + файл с готовыми подписями для публикации.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import random
import re

from . import fixtures as FX
from . import news as NW
from . import results as RS
from . import zalip as ZL
from .leagues import GEOS, LEAGUES
from .predictor import get_predictor

WD_PT = ["Seg", "Ter", "Qua", "Qui", "Sex", "Sáb", "Dom"]


def local_when(iso, geo):
    try:
        t = dt.datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except Exception:
        return ""
    t = t + dt.timedelta(hours=GEOS[geo].get("utc_offset", 0))
    hm = f"{t.hour}h" + (f"{t.minute:02d}" if t.minute else "")
    return f"{WD_PT[t.weekday()]} {t.day:02d}/{t.month:02d} · {hm}"


def safe(x, n=40):
    x = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", str(x)).strip(" .")
    return re.sub(r"\s+", " ", x)[:n].strip(" .") or "video"


def analyze_fixtures(geo, data_dir, days=3, scope="auto", log=print):
    """Ближайшие матчи + прогноз + интересность, отсортированные по интересности."""
    leagues = FX.geo_leagues(geo, "local")
    fx = FX.fetch_fixtures(leagues, days) if scope in ("auto", "local") else []
    note = ""
    if scope == "world" or (scope == "auto" and not fx):
        if scope == "auto":
            note = "В лигах страны ближайших матчей нет (межсезонье) — взял топ-лиги мира."
        fx = FX.fetch_fixtures(FX.geo_leagues(geo, "world"), days)
    elif scope == "all":
        fx = FX.fetch_fixtures(FX.geo_leagues(geo, "all"), days)
    out = []
    for m in fx:
        lg = LEAGUES[m["league"]]
        try:
            pr = get_predictor(m["league"], data_dir)
            res = pr.predict(m["home_full"], m["away_full"], m.get("odds"), newcomer=lg.get("small"))
        except Exception as e:
            log(f"Прогноз не получился для {m['home']} x {m['away']}: {e}")
            continue
        sc, why = FX.interest(geo, m, res["probs"])
        out.append(dict(m, when=local_when(m["date"], geo), probs=res["probs"], score=res["score"],
                        score_home=res["score_home"], score_away=res["score_away"], confidence=res["confidence"],
                        interest=sc, why=why, facts=res["facts"]["items"], warnings=res["warnings"], xg=res["xg"]))
    out.sort(key=lambda x: -x["interest"])
    return out, note


def pick_matches(analyzed, n=1, max_per_day=2):
    """Лучшие матчи без повторов команд, не больше max_per_day в один день."""
    chosen, used, per_day = [], set(), {}
    for m in analyzed:
        day = (m["date"] or "")[:10]
        if m["home"] in used or m["away"] in used or per_day.get(day, 0) >= max_per_day:
            continue
        chosen.append(m)
        used |= {m["home"], m["away"]}
        per_day[day] = per_day.get(day, 0) + 1
        if len(chosen) >= n:
            break
    return chosen


def _history(data_dir):
    p = os.path.join(data_dir, "football", "history.json")
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f), p
    except Exception:
        return {"formats": [], "news": []}, p


def zalip_caption(m, res, lang="pt"):
    h, a = m["home"], m["away"]
    tag = re.sub(r"[^A-Za-z0-9]", "", h.title()) + "x" + re.sub(r"[^A-Za-z0-9]", "", a.title())
    lg = re.sub(r"[^A-Za-z0-9]", "", LEAGUES[m["league"]]["short"])
    title = f"{h} x {a}: simulamos o jogo 🔮"
    desc = (f"Nossa simulação deu {h} {m['score_home']} x {m['score_away']} {a}. "
            f"Chances: {h} {round(m['probs']['home'] * 100)}% · empate {round(m['probs']['draw'] * 100)}% · "
            f"{a} {round(m['probs']['away'] * 100)}%. Qual é o seu palpite? Comenta aí 👇")
    tags = ["futebol", lg.lower(), tag.lower(), "simulacao", "palpite", "fyp"]
    return {"title": title, "description": desc, "hashtags": tags}


def run(geo, out_root, data_dir, settings, opts=None, log=print, progress=lambda *_: None):
    opts = opts or {}
    g = GEOS[geo]
    if not g.get("active"):
        raise ValueError(f"{g['name']}: страна пока не включена")
    days = int(opts.get("days", 2))
    n_pred = int(opts.get("predictions", 1))
    variants = int(opts.get("variants", 1))
    news_lo, news_hi = int(opts.get("news_min", 1)), int(opts.get("news_max", 4))
    do_news = opts.get("news", True)
    do_pred = opts.get("zalip", True)
    quality = opts.get("quality", "std")
    today = dt.date.today().isoformat()
    out_dir = os.path.join(out_root, "Футбол", g["name"], today)
    os.makedirs(out_dir, exist_ok=True)
    hist, hist_path = _history(data_dir)
    from . import voice as VC
    vcfg = VC.voice_cfg(settings, data_dir, required=settings.get("foot_voice", True))
    report = {"geo": geo, "date": today, "folder": out_dir, "predictions": [], "news": [], "notes": []}
    rng = random.Random()

    # 0) проверяем прошлые прогнозы и делаем ролики «ACERTAMOS» для сбывшихся
    if opts.get("proofs", True):
        progress("Проверяю прошлые прогнозы…", 0.01)
        RS.check(data_dir, log)
        items = RS.load(data_dir)
        todo = [i for i in items if i["status"] in ("exact", "outcome") and not i.get("proof")]
        report["proofs"] = []
        for it in todo[:3]:
            path = os.path.join(out_dir, f"Подтверждение - {safe(it['home'], 20)} x {safe(it['away'], 20)}.mp4")
            log(f"Прогноз сбылся: {it['home']} x {it['away']} — делаю ролик-подтверждение")
            r = RS.make_proof_video(it, items, path, dict(settings, quality=quality), data_dir,
                                    progress=lambda msg, p=None: progress(msg, 0.01 + 0.04 * (p or 0)))
            it["proof"] = path
            RS.save(data_dir, items)
            report["proofs"].append(r)
        report["record"] = RS.stats(RS.load(data_dir))

    if do_pred:
        progress("Ищу ближайшие матчи…", 0.05)
        analyzed, note = analyze_fixtures(geo, data_dir, days, opts.get("scope", "auto"), log)
        if note:
            report["notes"].append(note)
        chosen = pick_matches(analyzed, n_pred)
        report["candidates"] = [{k: m[k] for k in ("home", "away", "league_name", "when", "interest", "why", "score", "probs")}
                                for m in analyzed[:12]]
        if not chosen:
            report["notes"].append("Матчей на ближайшие дни не найдено — залипалки не сделаны.")
        recent = hist.get("formats", [])[-6:]
        fmts_all = list(ZL.FORMATS)
        jobs = []
        for m in chosen:
            for v in range(variants):
                pool = [f for f in fmts_all if f not in recent[-3:] and f not in [j[1] for j in jobs]] or fmts_all
                f = opts.get("format") if opts.get("format") not in (None, "", "random") else rng.choice(pool)
                jobs.append((m, f))
        for i, (m, f) in enumerate(jobs):
            base = 0.05 + 0.5 * i / max(1, len(jobs))
            span = 0.5 / max(1, len(jobs))
            name = f"Прогноз {i + 1:02d} - {safe(m['home'], 20)} x {safe(m['away'], 20)} - {f}.mp4"
            path = os.path.join(out_dir, name)
            log(f"Залипалка: {m['home']} x {m['away']} → {m['score']} ({ZL.FORMATS[f].split(' — ')[0]})")
            r = ZL.make_video(m, (m["score_home"], m["score_away"]), path, fmt=f, lang=g["lang"], quality=quality,
                              theme=(len(hist.get("formats", [])) * 5 + i) % len(ZL.THEMES), voice=vcfg,
                              progress=lambda msg, p=None, b=base, s=span: progress(f"{m['home']} x {m['away']}: {msg}", b + s * (p or 0)))
            cap = zalip_caption(m, r, g["lang"])
            RS.record(data_dir, m, path, geo)
            report["predictions"].append(dict(r, match=f"{m['home']} x {m['away']}", league=m["league_name"], when=m["when"],
                                              probs=m["probs"], why=m["why"], caption=cap))
            hist.setdefault("formats", []).append(f)

    if do_news:
        progress("Собираю новости…", 0.56)
        ranked = NW.collect(geo)
        done = set(hist.get("news", [])[-200:])
        ranked = [r for r in ranked if r["link"] not in done]
        n = NW.how_many(ranked, news_lo, news_hi)
        report["news_candidates"] = [{k: r[k] for k in ("title", "source", "score", "sources")} for r in ranked[:12]]
        for i, it in enumerate(ranked[:n]):
            base = 0.58 + 0.4 * i / max(1, n)
            span = 0.4 / max(1, n)
            path = os.path.join(out_dir, f"Новость {i + 1:02d} - {safe(it['title'], 50)}.mp4")
            log(f"Новость: {it['title']} ({it['source']})")
            try:
                r = NW.make_news_video(it, path, geo, dict(settings, quality=quality, _data_dir=data_dir),
                                       progress=lambda msg, p=None, b=base, s=span: progress(msg, b + s * (p or 0)))
            except Exception as e:
                if "ElevenLabs" in str(e):
                    raise
                log(f"Новость пропущена: {e}")
                report["notes"].append(f"Новость пропущена: {it['title'][:60]} — {e}")
                continue
            report["news"].append(r)
            hist.setdefault("news", []).append(it["link"])

    # подписи для публикации
    lines = []
    for r in report.get("proofs", []) + report["predictions"]:
        c = r["caption"]
        lines += [f"=== {os.path.basename(r['file'])}", c["title"], c["description"], " ".join("#" + h for h in c["hashtags"]), ""]
    for r in report["news"]:
        lines += [f"=== {os.path.basename(r['file'])}", r.get("title") or "", r.get("description") or "",
                  " ".join("#" + h for h in (r.get("hashtags") or [])), f"Fonte: {r['source']} — {r['link']}", ""]
    with open(os.path.join(out_dir, "Публикация.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    with open(os.path.join(out_dir, "report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2, default=str)
    hist["formats"] = hist.get("formats", [])[-50:]
    hist["news"] = hist.get("news", [])[-300:]
    os.makedirs(os.path.dirname(hist_path), exist_ok=True)
    with open(hist_path, "w", encoding="utf-8") as f:
        json.dump(hist, f, ensure_ascii=False)
    progress("Готово", 1.0)
    return report
