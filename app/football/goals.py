"""Модель голов (Пуассон + поправка Dixon-Coles на низкие счета).

У каждой команды — сила атаки и обороны, плюс домашнее поле. Свежие матчи весят больше
(половинный вес через half_life дней), поэтому учитывается текущая форма.
Подбор параметров — итеративный (без scipy), занимает доли секунды.
"""
from __future__ import annotations

import math

import numpy as np

MAXG = 9  # счета 0..8


def _pois(lam: float) -> np.ndarray:
    k = np.arange(MAXG)
    return np.exp(-lam + k * math.log(max(lam, 1e-9)) - np.array([math.lgamma(i + 1) for i in k]))


class GoalsModel:
    def __init__(self, half_life=300.0, window=1300, prior=10.0):
        self.half_life, self.window, self.prior = half_life, window, prior
        self.idx: dict[str, int] = {}
        self.att = self.dfn = None
        self.mu, self.home, self.rho = 0.0, 0.3, -0.05

    def fit(self, matches, as_of):
        ms = [m for m in matches if m.date < as_of and (as_of - m.date).days <= self.window]
        teams = sorted({m.home for m in ms} | {m.away for m in ms})
        self.idx = {t: i for i, t in enumerate(teams)}
        n = len(teams)
        if n < 4:
            raise RuntimeError("Слишком мало матчей для модели")
        hi = np.array([self.idx[m.home] for m in ms])
        ai = np.array([self.idx[m.away] for m in ms])
        hg = np.array([m.hg for m in ms], float)
        ag = np.array([m.ag for m in ms], float)
        w = np.array([0.5 ** ((as_of - m.date).days / self.half_life) for m in ms])

        att = np.ones(n)   # множители (exp параметров)
        dfn = np.ones(n)
        base_h = (w * hg).sum() / w.sum()
        base_a = (w * ag).sum() / w.sum()
        home = base_h / max(base_a, 1e-6)
        mu = base_a
        P = self.prior  # «виртуальные» средние матчи: тянут к среднему команды с малым числом игр
        for _ in range(60):
            # атака: забитые / ожидаемые
            exp_h = mu * home * dfn[ai]
            exp_a = mu * dfn[hi]
            num = np.bincount(hi, w * hg, n) + np.bincount(ai, w * ag, n)
            den = np.bincount(hi, w * exp_h, n) + np.bincount(ai, w * exp_a, n)
            att = (num + P) / (den + P)
            # оборона: пропущенные / ожидаемые
            exp_h = mu * home * att[hi]
            exp_a = mu * att[ai]
            num = np.bincount(ai, w * hg, n) + np.bincount(hi, w * ag, n)
            den = np.bincount(ai, w * exp_h, n) + np.bincount(hi, w * exp_a, n)
            dfn = (num + P) / (den + P)
            # нормировка и общий уровень
            ga, gd = np.exp(np.log(att).mean()), np.exp(np.log(dfn).mean())
            att, dfn = att / ga, dfn / gd
            lh = att[hi] * dfn[ai]
            la = att[ai] * dfn[hi]
            home = (w * hg).sum() / max((w * mu * lh).sum(), 1e-9)
            mu = ((w * hg).sum() + (w * ag).sum()) / max((w * (home * lh + la)).sum(), 1e-9)
        self.att, self.dfn, self.mu, self.home = att, dfn, mu, home

        lh = mu * home * att[hi] * dfn[ai]
        la = mu * att[ai] * dfn[hi]
        best, best_ll = 0.0, -1e18
        for rho in np.linspace(-0.2, 0.1, 31):
            tau = np.ones_like(lh)
            tau = np.where((hg == 0) & (ag == 0), 1 - lh * la * rho, tau)
            tau = np.where((hg == 0) & (ag == 1), 1 + lh * rho, tau)
            tau = np.where((hg == 1) & (ag == 0), 1 + la * rho, tau)
            tau = np.where((hg == 1) & (ag == 1), 1 - rho, tau)
            ll = (w * np.log(np.clip(tau, 1e-9, None))).sum()
            if ll > best_ll:
                best, best_ll = rho, ll
        self.rho = float(best)
        return self

    def known(self, team: str) -> bool:
        return team in self.idx

    def _s(self, team, weak=False):
        if team in self.idx:
            i = self.idx[team]
            return self.att[i], self.dfn[i]
        if weak:
            return 0.62, 1.45  # маленький клуб (чемпионат штата): заметно слабее Série A
        return 0.86, 1.12  # новичок лиги (поднялся из Série B): чуть слабее среднего

    def xg(self, home: str, away: str, weak_unknown=False):
        ah, dh = self._s(home, weak_unknown)
        aa, da = self._s(away, weak_unknown)
        return float(self.mu * self.home * ah * da), float(self.mu * aa * dh)

    def matrix(self, home: str, away: str, weak_unknown=False) -> np.ndarray:
        lh, la = self.xg(home, away, weak_unknown)
        m = np.outer(_pois(lh), _pois(la))
        r = self.rho
        m[0, 0] *= 1 - lh * la * r
        m[0, 1] *= 1 + lh * r
        m[1, 0] *= 1 + la * r
        m[1, 1] *= 1 - r
        return m / m.sum()


def probs_1x2(m: np.ndarray):
    return float(np.tril(m, -1).sum()), float(np.trace(m)), float(np.triu(m, 1).sum())


def reweight(m: np.ndarray, target) -> np.ndarray:
    """Подгоняет матрицу счетов под итоговые П1/Х/П2, сохраняя распределение внутри каждого исхода."""
    cur = probs_1x2(m)
    n = m.shape[0]
    masks = (np.tril(np.ones((n, n), bool), -1), np.eye(n, dtype=bool), np.triu(np.ones((n, n), bool), 1))
    out = m.copy()
    for mask, c, t in zip(masks, cur, target):
        if c > 0:
            out[mask] *= t / c
    return out / out.sum()
