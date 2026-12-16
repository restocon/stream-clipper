"""Расписание матчей (ESPN, без ключа) и выбор самых интересных для роликов."""
from __future__ import annotations

import datetime as dt
import json
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from .data import _plain
from .leagues import GEOS, LEAGUES

ESPN = "https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/scoreboard?dates={d}"


def _get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 ContentFarm", "Accept-Encoding": "identity"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _dec_from_american(x):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    if x == 0:
        return None
    return round(1 + (x / 100 if x > 0 else 100 / -x), 3)


def _hex(c, default):
    c = (c or "").strip().lstrip("#")
    return "#" + c.lower() if len(c) == 6 else default


def _parse_event(e, lid):
    c = (e.get("competitions") or [{}])[0]
    teams = {x.get("homeAway"): x for x in c.get("competitors", [])}
    if "home" not in teams or "away" not in teams:
        return None
    out = {"id": e.get("id"), "league": lid, "league_name": LEAGUES[lid]["short"],
           "date": e.get("date"), "status": ((e.get("status") or {}).get("type") or {}).get("state", "pre"),
           "venue": ((c.get("venue") or {}).get("fullName") or "")}
    for side in ("home", "away"):
        t = teams[side].get("team") or {}
        out[side] = t.get("shortDisplayName") or t.get("displayName") or t.get("name") or "?"
        out[side + "_full"] = t.get("displayName") or out[side]
        out[side + "_abbr"] = (t.get("abbreviation") or out[side][:3]).upper()
        out[side + "_color"] = _hex(t.get("color"), "#2a6fdb" if side == "home" else "#d93a3a")
        out[side + "_color2"] = _hex(t.get("alternateColor"), "#ffffff")
        sc = teams[side].get("score")
        if isinstance(sc, dict):
            sc = sc.get("displayValue") or sc.get("value")
        try:
            out[side + "_score"] = int(float(sc)) if out["status"] == "post" and sc not in (None, "") else None
        except (TypeError, ValueError):
            out[side + "_score"] = None
    odds = None
    for o in c.get("odds") or []:
        if not isinstance(o, dict):
            continue
        h = _dec_from_american((o.get("homeTeamOdds") or {}).get("moneyLine"))
        a = _dec_from_american((o.get("awayTeamOdds") or {}).get("moneyLine"))
        d = _dec_from_american((o.get("drawOdds") or {}).get("moneyLine"))
        if h and a and d:
            odds = [h, d, a]
            break
    out["odds"] = odds
    return out


def fetch_fixtures(leagues, days=7, start: dt.date | None = None, include_played=False):
    """Матчи выбранных лиг на ближайшие days дней (по одному запросу на лигу и день, параллельно)."""
    start = start or dt.date.today()
    jobs = [(lid, start + dt.timedelta(days=i)) for lid in leagues for i in range(days)]

    def one(job):
        lid, d = job
        try:
            js = _get_json(ESPN.format(slug=LEAGUES[lid]["espn"], d=d.strftime("%Y%m%d")))
        except Exception:
            return []
        return [x for x in (_parse_event(e, lid) for e in js.get("events", [])) if x]

    seen, out = set(), []
    with ThreadPoolExecutor(8) as ex:
        for lst in ex.map(one, jobs):
            for m in lst:
                if m["id"] in seen:
                    continue
                if not include_played and m["status"] != "pre":
                    continue
                seen.add(m["id"])
                out.append(m)
    out.sort(key=lambda m: m["date"] or "")
    return out


# ---------- интересность матча ----------
# Популярность клубов у аудитории гео (≈ размер торсиды / интерес). Остальные — 1.
POPULARITY = {
    "BR": {
        "flamengo": 10, "corinthians": 9, "sao paulo": 7, "palmeiras": 7, "vasco": 6, "vasco da gama": 6,
        "gremio": 5, "cruzeiro": 5, "atletico mg": 5, "atletico mineiro": 5, "internacional": 5, "santos": 4,
        "botafogo": 4, "fluminense": 4, "bahia": 4, "sport": 3, "sport recife": 3, "fortaleza": 3, "ceara": 3,
        "athletico pr": 3, "athletico paranaense": 3, "coritiba": 2, "vitoria": 2, "bragantino": 2, "rb bragantino": 2,
        "real madrid": 6, "barcelona": 6, "manchester city": 4, "man city": 4, "liverpool": 4, "manchester united": 4,
        "man united": 4, "arsenal": 3, "chelsea": 3, "paris saint germain": 4, "psg": 4, "juventus": 3, "inter": 3,
        "internazionale": 3, "milan": 3, "atletico madrid": 3, "benfica": 2, "porto": 2, "sporting": 2, "bayern munich": 3,
    },
}
DERBIES = [
    ("flamengo", "fluminense"), ("flamengo", "vasco"), ("flamengo", "botafogo"), ("fluminense", "vasco"),
    ("botafogo", "vasco"), ("botafogo", "fluminense"), ("corinthians", "palmeiras"), ("corinthians", "sao paulo"),
    ("palmeiras", "sao paulo"), ("santos", "corinthians"), ("santos", "palmeiras"), ("santos", "sao paulo"),
    ("gremio", "internacional"), ("cruzeiro", "atletico mg"), ("bahia", "vitoria"), ("athletico pr", "coritiba"),
    ("fortaleza", "ceara"), ("real madrid", "barcelona"), ("real madrid", "atletico madrid"), ("inter", "milan"),
    ("manchester city", "manchester united"), ("arsenal", "tottenham"), ("liverpool", "everton"),
    ("benfica", "porto"), ("benfica", "sporting"), ("porto", "sporting"),
]


def _key(name):
    k = _plain(name)
    for a, b in (("atletico mineiro", "atletico mg"), ("athletico paranaense", "athletico pr"),
                 ("vasco da gama", "vasco"), ("internazionale", "inter"), ("ac milan", "milan")):
        k = k.replace(a, b)
    return k


def popularity(geo, name):
    tbl = POPULARITY.get(geo, {})
    k = _key(name)
    if k in tbl:
        return tbl[k]
    for kk, v in tbl.items():
        if k.startswith(kk + " ") or kk.startswith(k + " "):
            return v
    return 1


def is_derby(h, a):
    kh, ka = _key(h), _key(a)
    for x, y in DERBIES:
        if {x, y} == {kh, ka} or ({kh, ka} >= {x, y}):
            return True
        if (kh.startswith(x) and ka.startswith(y)) or (kh.startswith(y) and ka.startswith(x)):
            return True
    return False


def interest(geo, m, probs=None):
    """Чем выше, тем лучше матч для ролика: популярные клубы, дерби, важный турнир, интрига."""
    ph, pa = popularity(geo, m["home_full"]), popularity(geo, m["away_full"])
    s = (ph + pa) * LEAGUES[m["league"]].get("weight", 0.5)
    reasons = []
    if max(ph, pa) >= 6:
        reasons.append("топ-клуб")
    if is_derby(m["home_full"], m["away_full"]):
        s += 8
        reasons.append("дерби")
    if probs:
        bal = 1 - abs(probs["home"] - probs["away"])
        s += 3 * bal
        if bal > 0.8:
            reasons.append("равные соперники")
    if LEAGUES[m["league"]].get("weight", 0) >= 1.1:
        reasons.append(LEAGUES[m["league"]]["short"])
    return round(s, 2), reasons


def geo_leagues(geo, scope="all"):
    g = GEOS[geo]
    if scope == "local":
        return list(g["local"])
    if scope == "world":
        return list(g["world"])
    return list(g["local"]) + list(g["world"])
