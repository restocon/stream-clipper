"""Бэктест: модель «вслепую» прогнозирует прошедшие сезоны неделя за неделей
(учится только на матчах ДО даты прогноза) и сравнивается с реальными результатами и с букмекерами.

Запуск из папки app:  python -m football.backtest 2023 2026
"""
from __future__ import annotations

import datetime as dt
import math
import sys

import numpy as np

from . import predictor as P
from .data import load_matches
from .elo import Elo
from .goals import GoalsModel, probs_1x2, reweight


def run(geo="BR", seasons=(2023, 2026), data_dir=None, weights=None):
    matches, _ = load_matches(geo, data_dir)
    test = [m for m in matches if seasons[0] <= m.season <= seasons[1]]
    if not test:
        raise ValueError("Нет матчей в выбранных сезонах")
    elo = Elo()
    cal_x, cal_y = [], []
    pre = [m for m in matches if m.date < test[0].date]
    for m in pre:
        if m.season >= 2015:
            cal_x.append(elo.x(m.home, m.away))
            cal_y.append(2 if m.hg > m.ag else 1 if m.hg == m.ag else 0)
        elo.update(m.home, m.away, m.hg, m.ag, m.season)
    elo.calibrate(cal_x, cal_y)

    rows = []
    i = 0
    while i < len(test):
        week_start = test[i].date
        week_end = week_start + dt.timedelta(days=7)
        batch = []
        while i < len(test) and test[i].date < week_end:
            batch.append(test[i])
            i += 1
        gm = GoalsModel().fit(matches, week_start)
        for m in batch:
            pe = elo.probs(m.home, m.away)
            mat = gm.matrix(m.home, m.away)
            pg = probs_1x2(mat)
            pm = P.implied(m.odds)
            rows.append((m, pe, pg, pm, mat))
        for m in batch:  # рейтинги обновляем только после того, как матчи недели «сыграны»
            elo.update(m.home, m.away, m.hg, m.ag, m.season)
    return rows


def evaluate(rows, w_elo=None, w_market=None, use_market=True):
    saved = (P.W_ELO, P.W_GOALS, P.W_MARKET)
    try:
        if w_elo is not None:
            P.W_ELO, P.W_GOALS = w_elo, 1 - w_elo
        if w_market is not None:
            P.W_MARKET = w_market
        return _evaluate(rows, use_market)
    finally:
        P.W_ELO, P.W_GOALS, P.W_MARKET = saved


def _evaluate(rows, use_market):
    n = hit = exact = ll = brier = absurd = 0
    fav_hit = fav_n = 0
    for m, pe, pg, pm, mat in rows:
        p = P.blend(pe, pg, pm if use_market else None)
        y = 0 if m.hg > m.ag else 1 if m.hg == m.ag else 2
        mm = reweight(mat, p)
        (sh, sa), _, outcome = P.pick_score(mm, p)
        n += 1
        hit += outcome == y
        exact += (sh, sa) == (m.hg, m.ag)
        ll += -math.log(max(p[y], 1e-9))
        brier += sum((p[k] - (k == y)) ** 2 for k in range(3))
        if pm and pm[outcome] < 0.25:
            absurd += 1  # выбрали победителем явного аутсайдера по линии
        if max(p) >= 0.60:
            fav_n += 1
            fav_hit += outcome == y
    return {"matches": n, "outcome_acc": hit / n, "exact_acc": exact / n, "logloss": ll / n,
            "brier": brier / n, "outsider_picks": absurd, "confident_n": fav_n,
            "confident_acc": fav_hit / fav_n if fav_n else None}


def evaluate_market(rows):
    n = hit = 0
    ll = 0.0
    for m, pe, pg, pm, mat in rows:
        if not pm:
            continue
        y = 0 if m.hg > m.ag else 1 if m.hg == m.ag else 2
        n += 1
        hit += int(np.argmax(pm)) == y
        ll += -math.log(pm[y])
    return {"matches": n, "outcome_acc": hit / n, "logloss": ll / n}


def baseline(rows):
    """Тупая стратегия «всегда хозяева 1:0» — нижняя планка."""
    n = len(rows)
    hit = sum(m.hg > m.ag for m, *_ in rows)
    exact = sum((m.hg, m.ag) == (1, 0) for m, *_ in rows)
    return {"outcome_acc": hit / n, "exact_acc": exact / n}


if __name__ == "__main__":
    a = int(sys.argv[1]) if len(sys.argv) > 1 else 2023
    b = int(sys.argv[2]) if len(sys.argv) > 2 else 2026
    rows = run(seasons=(a, b))
    print("модель без коэфф.:", evaluate(rows, use_market=False))
    print("модель + линия:   ", evaluate(rows, use_market=True))
    print("только линия:     ", evaluate_market(rows))
    print("всегда П1 1:0:    ", baseline(rows))
