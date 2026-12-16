"""Рейтинг силы команд (Elo) с домашним полем и разницей мячей.

Победа над сильным соперником даёт много очков, над слабым — мало. Так логика
«A обыграл C, а B проиграл C» учитывается сразу по всем матчам всех команд.
"""
from __future__ import annotations

import math


def _sig(z: float) -> float:
    return 1.0 / (1.0 + math.exp(-z))


class Elo:
    def __init__(self, k=22.0, home_adv=65.0, newcomer=1430.0, season_regress=0.25):
        self.k, self.home_adv, self.newcomer, self.season_regress = k, home_adv, newcomer, season_regress
        self.ratings: dict[str, float] = {}
        self._season = None
        # порядковая логит-модель «разница рейтингов -> П1/Х/П2» (пересчитывается calibrate)
        self.b, self.c1, self.c2 = 1.75, -0.62, 0.55

    def get(self, team: str) -> float:
        return self.ratings.get(team, self.newcomer)

    def x(self, home: str, away: str) -> float:
        return (self.get(home) + self.home_adv - self.get(away)) / 400.0

    def update(self, home, away, hg, ag, season=None):
        if season is not None and season != self._season:
            if self._season is not None and self.ratings:
                mean = sum(self.ratings.values()) / len(self.ratings)
                self.ratings = {t: r + self.season_regress * (mean - r) for t, r in self.ratings.items()}
            self._season = season
        exp = 1.0 / (1.0 + 10 ** (-self.x(home, away)))
        res = 1.0 if hg > ag else 0.5 if hg == ag else 0.0
        margin = abs(hg - ag)
        mult = 1.0 if margin <= 1 else math.log(margin + 1) * 1.4
        d = self.k * mult * (res - exp)
        self.ratings[home] = self.get(home) + d
        self.ratings[away] = self.get(away) - d

    def probs(self, home: str, away: str):
        x = self.x(home, away)
        pa = _sig(self.c1 - self.b * x)
        pad = _sig(self.c2 - self.b * x)
        return 1.0 - pad, pad - pa, pa

    def calibrate(self, xs, ys):
        """xs — x() до матча, ys — 0 гости / 1 ничья / 2 хозяева. Подбор сеткой (без scipy)."""
        import numpy as np
        xs, ys = np.asarray(xs, float), np.asarray(ys)
        if len(xs) < 300:
            return

        def nll(b, c1, c2):
            pa = 1 / (1 + np.exp(-(c1 - b * xs)))
            pad = 1 / (1 + np.exp(-(c2 - b * xs)))
            pr = np.where(ys == 0, pa, np.where(ys == 1, pad - pa, 1 - pad))
            return -np.log(np.clip(pr, 1e-9, None)).sum()

        best = (self.b, self.c1, self.c2)
        cur = nll(*best)
        for step in (0.2, 0.05, 0.01):
            improved = True
            while improved:
                improved = False
                for i in range(3):
                    for s in (-step, step):
                        p = list(best)
                        p[i] += s
                        if p[2] <= p[1] + 0.05:
                            continue
                        v = nll(*p)
                        if v < cur:
                            best, cur, improved = tuple(p), v, True
        self.b, self.c1, self.c2 = best
