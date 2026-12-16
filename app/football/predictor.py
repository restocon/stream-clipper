"""Агент-аналитик: прогноз матча из трёх источников.

1. Elo — общая сила команды по всем матчам (транзитивно: «кого и как обыгрывала»).
2. Модель голов — атака/оборона, домашнее поле, свежая форма -> вероятность каждого счёта.
3. Линия букмекеров (если есть) — в ней уже учтены травмы, составы и мотивация.

Итог: П1/Х/П2, ожидаемые голы, самый вероятный счёт (в рамках самого вероятного исхода,
поэтому аутсайдер «не выигрывает 5:0»), уверенность и факты для текста ролика на языке гео.
"""
from __future__ import annotations

import datetime as dt
import threading

import numpy as np

from .data import TeamNames, display, load_matches
from .leagues import LEAGUES, model_league
from .elo import Elo
from .goals import GoalsModel, probs_1x2, reweight

# Веса смешивания подобраны бэктестом на Série A (см. backtest.py и BACKTEST.md).
W_ELO, W_GOALS = 0.50, 0.50     # без коэффициентов
W_MARKET = 0.90                 # доля линии букмекеров, когда коэффициенты известны (рынок точнее)


def implied(odds):
    if not odds or any((o is None or o <= 1.0) for o in odds):
        return None
    inv = [1.0 / o for o in odds]
    s = sum(inv)
    return tuple(i / s for i in inv)


def blend(pe, pg, pm=None):
    p = [W_ELO * a + W_GOALS * b for a, b in zip(pe, pg)]
    if pm:
        p = [W_MARKET * m + (1 - W_MARKET) * x for m, x in zip(pm, p)]
    s = sum(p)
    return tuple(x / s for x in p)


def pick_score(mat: np.ndarray, probs):
    """Самый вероятный счёт внутри самого вероятного исхода."""
    outcome = int(np.argmax(probs))  # 0 хозяева, 1 ничья, 2 гости
    n = mat.shape[0]
    best, bp = (1, 0), -1.0
    for i in range(n):
        for j in range(n):
            ok = (i > j) if outcome == 0 else (i == j) if outcome == 1 else (i < j)
            if ok and mat[i, j] > bp:
                best, bp = (i, j), float(mat[i, j])
    return best, bp, outcome


def _res(m, team):
    """Результат матча m для team: 'W' / 'D' / 'L' и (забито, пропущено)."""
    if m.home == team:
        f, a = m.hg, m.ag
    else:
        f, a = m.ag, m.hg
    return ("W" if f > a else "D" if f == a else "L"), f, a


def _pt_vit(n):
    return "vitória" if n == 1 else "vitórias"


def _pt_der(n):
    return "derrota" if n == 1 else "derrotas"


class Predictor:
    def __init__(self, league="bra1", data_dir=None, as_of: dt.date | None = None, matches=None):
        if league == "BR":
            league = "bra1"
        self.league = model_league(league)
        self.league_name = LEAGUES[self.league]["name"]
        if matches is None:
            matches, self.source = load_matches(self.league, data_dir, max_age_days=2 if data_dir else None)
        else:
            self.source = "передано"
        self.as_of = as_of or (matches[-1].date + dt.timedelta(days=1))
        self.matches = [m for m in matches if m.date < self.as_of]
        self.names = TeamNames({m.home for m in self.matches} | {m.away for m in self.matches}, data_dir)

        self.elo = Elo()
        xs, ys = [], []
        for m in self.matches:
            if m.season >= 2015:
                xs.append(self.elo.x(m.home, m.away))
                ys.append(2 if m.hg > m.ag else 1 if m.hg == m.ag else 0)
            self.elo.update(m.home, m.away, m.hg, m.ag, m.season)
        self.elo.calibrate(xs, ys)
        self.goals = GoalsModel().fit(self.matches, self.as_of)
        self.built_at = dt.datetime.now()
        last = self.matches[-1]
        self.season = last.season
        self.current_teams = sorted({m.home for m in self.matches if m.season == last.season} |
                                    {m.away for m in self.matches if m.season == last.season})

    # ---------- публичное ----------
    def teams(self):
        return self.current_teams

    def table(self):
        cur = self.current_teams
        rows = sorted(((t, round(self.elo.get(t))) for t in cur), key=lambda r: -r[1])
        return [{"team": t, "elo": r, "rank": i + 1} for i, (t, r) in enumerate(rows)]

    def predict(self, home: str, away: str, odds=None, newcomer: float | None = None) -> dict:
        """newcomer — рейтинг для команд, которых нет в базе (в чемпионатах штатов это слабые клубы)."""
        warnings = []
        h, a = self._resolve(home, warnings), self._resolve(away, warnings)
        if h == a:
            raise ValueError("Выбери две разные команды")
        for t in (h, a):
            if not self.goals.known(t):
                warnings.append(f"{t}: мало свежих матчей в базе — прогноз по ней менее точный")
        saved_nc = self.elo.newcomer
        if newcomer is not None:
            self.elo.newcomer = newcomer
        try:
            pe = self.elo.probs(h, a)
        finally:
            self.elo.newcomer = saved_nc
        weak = newcomer is not None and newcomer < 1350
        mat = self.goals.matrix(h, a, weak_unknown=weak)
        pg = probs_1x2(mat)
        pm = implied(odds) if odds else None
        p = blend(pe, pg, pm)
        mat = reweight(mat, p)
        (sh, sa), sp, outcome = pick_score(mat, p)
        lh, la = self.goals.xg(h, a, weak)

        top = sorted(((float(mat[i, j]), i, j) for i in range(mat.shape[0]) for j in range(mat.shape[1])), reverse=True)[:6]
        conf = max(p)
        label = "высокая" if conf >= 0.60 else "средняя" if conf >= 0.45 else "низкая"
        facts = self.facts(h, a)
        return {
            "home": h, "away": a, "home_name": display(h), "away_name": display(a),
            "probs": {"home": round(p[0], 3), "draw": round(p[1], 3), "away": round(p[2], 3)},
            "parts": {"elo": [round(x, 3) for x in pe], "goals": [round(x, 3) for x in pg],
                      "market": [round(x, 3) for x in pm] if pm else None},
            "xg": {"home": round(lh, 2), "away": round(la, 2)},
            "score": f"{sh}-{sa}", "score_home": sh, "score_away": sa, "score_prob": round(sp, 3),
            "outcome": ["home", "draw", "away"][outcome],
            "confidence": label,
            "top_scores": [{"score": f"{i}-{j}", "prob": round(pr, 3)} for pr, i, j in top],
            "elo": {"home": round(self.elo.get(h)), "away": round(self.elo.get(a))},
            "facts": facts,
            "warnings": warnings,
            "data_until": str(self.matches[-1].date),
            "source": self.source,
        }

    # ---------- факты для ролика ----------
    def _resolve(self, name, warnings):
        try:
            return self.names.resolve(name)
        except KeyError:
            warnings.append(f"«{name}» нет в базе: считаю как новичка лиги")
            return name.strip()

    def _games(self, team, n=None, venue=None, days=None):
        out = []
        for m in reversed(self.matches):
            if days is not None and (self.as_of - m.date).days > days:
                break
            if venue == "home" and m.home != team:
                continue
            if venue == "away" and m.away != team:
                continue
            if team in (m.home, m.away):
                out.append(m)
                if n and len(out) >= n:
                    break
        return out

    def facts(self, h, a) -> dict:
        items = []
        H, A = display(h), display(a)

        def form(team):
            g = list(reversed(self._games(team, 5)))  # слева старые, справа свежие
            return [_res(m, team)[0] for m in g]

        for team in (h, a):
            r = form(team)
            if r:
                w = r.count("W")
                ru = "".join({"W": "В", "D": "Н", "L": "П"}[x] for x in r)
                pt_s = "".join({"W": "V", "D": "E", "L": "D"}[x] for x in r)
                items.append({"ru": f"{display(team)}: форма {ru} — побед: {w} из {len(r)}",
                              "pt": f"{display(team)}: {w} {_pt_vit(w)} nos últimos {len(r)} jogos ({pt_s})", "kind": "form"})

        hh = self._games(h, 8, "home", days=400)
        if hh:
            w = sum(_res(m, h)[0] == "W" for m in hh)
            items.append({"ru": f"{H} дома: побед {w} из {len(hh)} последних",
                          "pt": f"{H} venceu {w} dos últimos {len(hh)} jogos em casa", "kind": "home"})
        aa = self._games(a, 8, "away", days=400)
        if aa:
            w = sum(_res(m, a)[0] == "W" for m in aa)
            nl = sum(_res(m, a)[0] == "L" for m in aa)
            items.append({"ru": f"{A} в гостях: побед {w}, поражений {nl} из {len(aa)} последних",
                          "pt": f"{A} fora de casa: {w} {_pt_vit(w)} e {nl} {_pt_der(nl)} nos últimos {len(aa)}", "kind": "away"})

        h2h = [m for m in reversed(self.matches) if {m.home, m.away} == {h, a}][:5]
        if h2h:
            wh = sum(_res(m, h)[0] == "W" for m in h2h)
            wa = sum(_res(m, a)[0] == "W" for m in h2h)
            d = len(h2h) - wh - wa
            items.append({"ru": f"Личные встречи (последние {len(h2h)}): {H} {wh} — ничьи {d} — {A} {wa}",
                          "pt": f"Últimos {len(h2h)} confrontos: {H} {wh} x {wa} {A} ({d} {'empate' if d == 1 else 'empates'})", "kind": "h2h"})

        # общие соперники за последний год: «A обыграл C, B проиграл C»
        def ppg_vs(team, opps):
            pts, n = 0, 0
            for m in self._games(team, days=365):
                o = m.away if m.home == team else m.home
                if o in opps:
                    r = _res(m, team)[0]
                    pts += 3 if r == "W" else 1 if r == "D" else 0
                    n += 1
            return pts, n

        oh = {(m.away if m.home == h else m.home) for m in self._games(h, days=365)}
        oa = {(m.away if m.home == a else m.home) for m in self._games(a, days=365)}
        common = (oh & oa) - {h, a}
        if len(common) >= 3:
            ph, nh = ppg_vs(h, common)
            pa_, na = ppg_vs(a, common)
            if nh and na:
                items.append({"ru": f"Против {len(common)} общих соперников за год: {H} {ph/nh:.1f} очка за матч, {A} {pa_/na:.1f}",
                              "pt": f"Contra os mesmos {len(common)} adversários no último ano: {H} {ph/nh:.1f} pts/jogo, {A} {pa_/na:.1f}",
                              "kind": "common"})

        tbl = {r["team"]: r["rank"] for r in self.table()}
        if h in tbl and a in tbl:
            items.append({"ru": f"Рейтинг силы: {H} — {tbl[h]}-е место, {A} — {tbl[a]}-е из {len(tbl)}",
                          "pt": f"Ranking de força: {H} é o {tbl[h]}º e {A} o {tbl[a]}º de {len(tbl)}", "kind": "rank"})
        return {"items": items}


_cache: dict = {}
_lock = threading.Lock()


def get_predictor(league="bra1", data_dir=None, refresh=False) -> Predictor:
    league = model_league("bra1" if league == "BR" else league)
    with _lock:
        p = _cache.get(league)
        # раз в сутки пересобираем (подтянутся свежие результаты)
        if refresh or p is None or (dt.datetime.now() - p.built_at).total_seconds() > 86400:
            p = _cache[league] = Predictor(league, data_dir)
        return p
