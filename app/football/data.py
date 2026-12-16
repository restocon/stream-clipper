"""История матчей: загрузка, обновление, сопоставление названий команд.

Источник по умолчанию — football-data.co.uk (результаты всех туров + закрывающие коэффициенты).
В программе лежит копия (seed/BRA.csv), а кнопка «Обновить базу» скачивает свежую в data/football/.
Каждый гео описан в LEAGUES: позже сюда добавляются Испания, Мексика, Аргентина и т. д.
"""
from __future__ import annotations

import csv
import datetime as dt
import difflib
import io
import json
import math
import os
import urllib.request
from dataclasses import dataclass

HERE = os.path.dirname(os.path.abspath(__file__))
from .leagues import FD, LEAGUES  # noqa: E402


@dataclass
class Match:
    date: dt.date
    season: int
    home: str
    away: str
    hg: int
    ag: int
    odds: tuple | None  # (П1, Х, П2) закрывающие коэффициенты или None


def _num(x):
    try:
        v = float(x)
        return v if math.isfinite(v) and v > 1.0 else None
    except (TypeError, ValueError):
        return None


def _mmz_season(code: str) -> int:
    """'2627' -> 2026 (сезон 2026/27 считаем 2026)."""
    return 2000 + int(code[:2])


def parse_csv(text: str, season: int | None = None) -> list[Match]:
    """Понимает оба формата football-data: «new» (Home/Away/HG/AG) и европейский (HomeTeam/FTHG)."""
    text = text.lstrip("\ufeff")
    out = []
    for r in csv.DictReader(io.StringIO(text)):
        home = (r.get("Home") or r.get("HomeTeam") or "").strip()
        away = (r.get("Away") or r.get("AwayTeam") or "").strip()
        if not home or not away:
            continue
        try:
            ds = r["Date"].strip()
            d = dt.datetime.strptime(ds, "%d/%m/%Y" if len(ds) > 8 else "%d/%m/%y").date()
            hg = int(float(r.get("HG") if r.get("HG") not in (None, "") else r["FTHG"]))
            ag = int(float(r.get("AG") if r.get("AG") not in (None, "") else r["FTAG"]))
        except (KeyError, ValueError, TypeError):
            continue
        odds = None
        for h, x, a in (("PSCH", "PSCD", "PSCA"), ("B365CH", "B365CD", "B365CA"), ("AvgCH", "AvgCD", "AvgCA"),
                        ("PSH", "PSD", "PSA"), ("B365H", "B365D", "B365A"), ("AvgH", "AvgD", "AvgA")):
            o = (_num(r.get(h)), _num(r.get(x)), _num(r.get(a)))
            if all(o):
                odds = o
                break
        if r.get("Season"):
            ssn = int(str(r["Season"]).strip()[:4])
        else:
            ssn = season if season is not None else (d.year if d.month >= 7 else d.year - 1)
        out.append(Match(d, ssn, home, away, hg, ag, odds))
    out.sort(key=lambda m: m.date)
    return out


def _cache_path(data_dir: str, lid: str) -> str:
    return os.path.join(data_dir, "football", f"{lid}.csv")


def _download(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 ContentFarm"})
    with urllib.request.urlopen(req, timeout=40) as r:
        return r.read().decode("utf-8-sig", "replace")


def _season_codes(n=4, today=None):
    today = today or dt.date.today()
    y = today.year if today.month >= 7 else today.year - 1
    return [f"{(y - i) % 100:02d}{(y - i + 1) % 100:02d}" for i in range(n)][::-1]


def update_matches(lid: str, data_dir: str) -> int:
    """Скачивает свежую историю лиги в data/football/<лига>.csv. Возвращает число матчей."""
    lg = LEAGUES[lid]
    kind, code = lg["history"]
    if kind == "new":
        text = _download(f"{FD}new/{code}.csv")
        ms = parse_csv(text)
        body = text
    else:
        ms, parts = [], []
        for sc in _season_codes():
            try:
                t = _download(f"{FD}mmz4281/{sc}/{code}.csv")
            except Exception:
                continue
            got = parse_csv(t, _mmz_season(sc))
            ms += got
            # пишем в единый формат «new», чтобы потом читать одной функцией
            parts += [f"{m.date:%d/%m/%Y},{m.season},{m.home},{m.away},{m.hg},{m.ag},"
                      f"{m.odds[0] if m.odds else ''},{m.odds[1] if m.odds else ''},{m.odds[2] if m.odds else ''}"
                      for m in got]
        body = "Date,Season,Home,Away,HG,AG,AvgCH,AvgCD,AvgCA\n" + "\n".join(parts) + "\n"
    if len(ms) < 100:
        raise RuntimeError("Источник вернул слишком мало матчей — база не обновлена")
    p = _cache_path(data_dir, lid)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        f.write(body)
    os.replace(p + ".tmp", p)
    return len(ms)


def load_matches(lid: str = "bra1", data_dir: str | None = None, max_age_days: int | None = None):
    """История лиги: скачанная база, иначе встроенная копия, иначе скачать сейчас.
    max_age_days — если база старше, пробуем обновить (без интернета работаем на старой)."""
    if lid in ("BR",):
        lid = "bra1"
    lg = LEAGUES[lid]
    p = _cache_path(data_dir, lid) if data_dir else None
    if p and max_age_days is not None:
        old = (not os.path.isfile(p)) or (dt.datetime.now().timestamp() - os.path.getmtime(p) > max_age_days * 86400)
        if old:
            try:
                update_matches(lid, data_dir)
            except Exception:
                pass
    if p and os.path.isfile(p):
        with open(p, encoding="utf-8-sig") as f:
            ms = parse_csv(f.read())
        if ms:
            return ms, "обновлённая база"
    if lg.get("seed") and os.path.isfile(lg["seed"]):
        with open(lg["seed"], encoding="utf-8-sig") as f:
            return parse_csv(f.read()), "встроенная база"
    if data_dir:
        update_matches(lid, data_dir)
        return load_matches(lid, data_dir)
    raise RuntimeError(f"Нет базы матчей для {lg['name']}")


# Как писать название в ролике (база хранит технические имена).
DISPLAY = {
    "Flamengo RJ": "Flamengo", "Botafogo RJ": "Botafogo", "Atletico-MG": "Atlético-MG", "Sao Paulo": "São Paulo",
    "Gremio": "Grêmio", "Vitoria": "Vitória", "Chapecoense-SC": "Chapecoense", "Sport Recife": "Sport",
    "Cuiaba": "Cuiabá", "Goias": "Goiás", "Ceara": "Ceará", "America MG": "América-MG", "Atletico GO": "Atlético-GO",
    "Avai": "Avaí", "Criciuma": "Criciúma", "Parana": "Paraná",
}


def display(team: str) -> str:
    return DISPLAY.get(team, team)


def _plain(x: str) -> str:
    import unicodedata
    x = unicodedata.normalize("NFKD", x).encode("ascii", "ignore").decode().lower()
    for w in (" fc", "fc ", " cf", "cf ", " sc", " ac", "ac ", " afc", " cd", "cd ", " ec", " fbpa", " sad"):
        x = x.replace(w, " ")
    return " ".join(x.replace("-", " ").replace(".", " ").replace("'", "").split())


class TeamNames:
    """Сопоставляет названия из ESPN/новостей с названиями в базе («Flamengo» -> «Flamengo RJ»).
    Свои соответствия можно дописать в data/football/aliases.json."""

    BUILTIN = {
        # Бразилия
        "Flamengo": "Flamengo RJ", "Botafogo": "Botafogo RJ", "Athletico Paranaense": "Athletico-PR",
        "Athletico-PR": "Athletico-PR", "Atletico Mineiro": "Atletico-MG", "Atlético Mineiro": "Atletico-MG",
        "Atlético-MG": "Atletico-MG", "São Paulo": "Sao Paulo", "Grêmio": "Gremio", "Vitória": "Vitoria",
        "RB Bragantino": "Bragantino", "Red Bull Bragantino": "Bragantino", "Vasco da Gama": "Vasco",
        "Chapecoense": "Chapecoense-SC", "Cuiabá": "Cuiaba", "Goiás": "Goias", "Ceará": "Ceara",
        "América-MG": "America MG", "Sport": "Sport Recife", "Atlético-GO": "Atletico GO", "Juventude": "Juventude",
        # Англия
        "Manchester United": "Man United", "Manchester City": "Man City", "Tottenham Hotspur": "Tottenham",
        "Wolverhampton Wanderers": "Wolves", "Nottingham Forest": "Nott'm Forest", "Brighton & Hove Albion": "Brighton",
        "Newcastle United": "Newcastle", "West Ham United": "West Ham", "Leeds United": "Leeds", "Hull City": "Hull",
        "AFC Bournemouth": "Bournemouth", "Leicester City": "Leicester", "Ipswich Town": "Ipswich",
        "Sheffield United": "Sheffield United", "Luton Town": "Luton", "Coventry City": "Coventry",
        # Испания
        "Atlético Madrid": "Ath Madrid", "Atletico Madrid": "Ath Madrid", "Athletic Club": "Ath Bilbao",
        "Real Sociedad": "Sociedad", "Celta Vigo": "Celta", "Rayo Vallecano": "Vallecano", "Espanyol": "Espanol",
        "Real Betis": "Betis", "Alavés": "Alaves", "Deportivo Alavés": "Alaves", "Real Oviedo": "Oviedo",
        "Real Valladolid": "Valladolid", "Racing Santander": "Santander", "Deportivo La Coruña": "La Coruna",
        # Италия / Португалия / Германия / Франция
        "Internazionale": "Inter", "AC Milan": "Milan", "AS Roma": "Roma", "Hellas Verona": "Verona",
        "Sporting CP": "Sp Lisbon", "SC Braga": "Sp Braga", "Vitória de Guimarães": "Guimaraes",
        "Bayern Munich": "Bayern Munich", "Borussia Dortmund": "Dortmund", "Bayer Leverkusen": "Leverkusen",
        "Borussia Mönchengladbach": "M'gladbach", "Eintracht Frankfurt": "Ein Frankfurt",
        "Paris Saint-Germain": "Paris SG", "Olympique de Marseille": "Marseille", "Olympique Lyonnais": "Lyon",
        "AS Monaco": "Monaco", "Stade Rennais": "Rennes",
    }

    def __init__(self, known, data_dir: str | None = None):
        self.known = sorted(set(known))
        self.aliases = dict(self.BUILTIN)
        if data_dir:
            p = os.path.join(data_dir, "football", "aliases.json")
            if os.path.isfile(p):
                try:
                    with open(p, encoding="utf-8") as f:
                        self.aliases.update(json.load(f))
                except Exception:
                    pass
        self._plain = {}
        for k in self.known:
            self._plain.setdefault(_plain(k), k)

    def resolve(self, name: str) -> str:
        name = (name or "").strip()
        if name in self.known:
            return name
        if self.aliases.get(name) in self.known:
            return self.aliases[name]
        pn = _plain(name)
        if pn in self._plain:
            return self._plain[pn]
        for k, v in self.aliases.items():
            if _plain(k) == pn and v in self.known:
                return v
        starts = [k for p, k in self._plain.items() if p.startswith(pn + " ") or pn.startswith(p + " ")]
        if len(starts) == 1:
            return starts[0]
        m = difflib.get_close_matches(pn, list(self._plain), n=1, cutoff=0.8)
        if m:
            return self._plain[m[0]]
        raise KeyError(name)
