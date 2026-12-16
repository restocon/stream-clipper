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

# Гео -> лига. url: свежая база; seed: копия внутри программы.
LEAGUES = {
    "BR": {"name": "Бразилия — Série A", "url": "https://www.football-data.co.uk/new/BRA.csv",
           "seed": os.path.join(HERE, "seed", "BRA.csv"), "lang": "pt"},
}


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


def parse_csv(text: str) -> list[Match]:
    text = text.lstrip("﻿")
    out = []
    for r in csv.DictReader(io.StringIO(text)):
        try:
            d = dt.datetime.strptime(r["Date"].strip(), "%d/%m/%Y").date()
            hg, ag = int(float(r["HG"])), int(float(r["AG"]))
        except (KeyError, ValueError, TypeError):
            continue
        odds = None
        for h, x, a in (("PSCH", "PSCD", "PSCA"), ("B365CH", "B365CD", "B365CA"), ("AvgCH", "AvgCD", "AvgCA")):
            o = (_num(r.get(h)), _num(r.get(x)), _num(r.get(a)))
            if all(o):
                odds = o
                break
        season = int(float(r.get("Season") or d.year))
        out.append(Match(d, season, r["Home"].strip(), r["Away"].strip(), hg, ag, odds))
    out.sort(key=lambda m: m.date)
    return out


def _cache_path(data_dir: str, geo: str) -> str:
    return os.path.join(data_dir, "football", f"{geo}.csv")


def load_matches(geo: str = "BR", data_dir: str | None = None) -> tuple[list[Match], str]:
    """Свежая скачанная база, если есть, иначе копия из программы. Возвращает (матчи, источник)."""
    lg = LEAGUES[geo]
    if data_dir:
        p = _cache_path(data_dir, geo)
        if os.path.isfile(p):
            with open(p, encoding="utf-8-sig") as f:
                ms = parse_csv(f.read())
            if ms:
                return ms, "обновлённая база"
    with open(lg["seed"], encoding="utf-8-sig") as f:
        return parse_csv(f.read()), "встроенная база"


def update_matches(geo: str, data_dir: str) -> int:
    """Скачивает свежую историю. Возвращает число матчей."""
    lg = LEAGUES[geo]
    req = urllib.request.Request(lg["url"], headers={"User-Agent": "Mozilla/5.0 ContentFarm"})
    with urllib.request.urlopen(req, timeout=40) as r:
        text = r.read().decode("utf-8-sig", "replace")
    ms = parse_csv(text)
    if len(ms) < 100:
        raise RuntimeError("Источник вернул слишком мало матчей — база не обновлена")
    p = _cache_path(data_dir, geo)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, p)
    return len(ms)


# Как писать название в ролике (база хранит технические имена).
DISPLAY = {
    "Flamengo RJ": "Flamengo", "Botafogo RJ": "Botafogo", "Atletico-MG": "Atlético-MG", "Sao Paulo": "São Paulo",
    "Gremio": "Grêmio", "Vitoria": "Vitória", "Chapecoense-SC": "Chapecoense", "Sport Recife": "Sport",
    "Cuiaba": "Cuiabá", "Goias": "Goiás", "Ceara": "Ceará", "America MG": "América-MG", "Atletico GO": "Atlético-GO",
    "Avai": "Avaí", "Criciuma": "Criciúma", "Parana": "Paraná",
}


def display(team: str) -> str:
    return DISPLAY.get(team, team)


class TeamNames:
    """Сопоставляет названия из API/новостей с названиями в базе («Flamengo» -> «Flamengo RJ»).
    Свои соответствия можно дописать в data/football/aliases.json."""

    BUILTIN = {
        "Flamengo": "Flamengo RJ", "Botafogo": "Botafogo RJ", "Athletico Paranaense": "Athletico-PR",
        "Athletico": "Athletico-PR", "Atletico Mineiro": "Atletico-MG", "Atlético Mineiro": "Atletico-MG",
        "Atlético-MG": "Atletico-MG", "São Paulo": "Sao Paulo", "Grêmio": "Gremio", "Vitória": "Vitoria",
        "RB Bragantino": "Bragantino", "Red Bull Bragantino": "Bragantino", "Vasco da Gama": "Vasco",
        "Chapecoense": "Chapecoense-SC", "Cuiabá": "Cuiaba", "Goiás": "Goias", "Ceará": "Ceara",
        "América-MG": "America MG", "Paysandu": "Paysandu",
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

    def resolve(self, name: str) -> str:
        name = (name or "").strip()
        if name in self.known:
            return name
        if self.aliases.get(name) in self.known:
            return self.aliases[name]
        low = {k.lower(): k for k in self.known}
        if name.lower() in low:
            return low[name.lower()]
        starts = [k for k in self.known if k.lower().startswith(name.lower() + " ") or k.lower().startswith(name.lower() + "-")]
        if len(starts) == 1:
            return starts[0]
        m = difflib.get_close_matches(name, self.known, n=1, cutoff=0.75)
        if m:
            return m[0]
        raise KeyError(name)
