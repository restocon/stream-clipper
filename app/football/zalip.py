"""Генератор «залипалок» — физические мини-матчи между командами, которые заканчиваются прогнозным счётом.

Форматы (FORMATS): арена, побег из колец, плинко, вращающийся шестиугольник.
Каждый ролик собирается из случайных вариантов оформления (тема, фон, хук, звук, длительность),
поэтому два ролика на один и тот же матч не похожи друг на друга.

Как достигается нужный счёт без «подкрутки»: физика честная, а режиссёр заранее планирует,
кто и примерно когда забивает, и для каждого отрезка перебирает случайные толчки, пока
физика сама не даст нужное событие. В ролик попадает только честно просчитанный вариант.
"""
from __future__ import annotations

import copy
import math
import os
import random
import shutil
import subprocess
import tempfile
import wave

import numpy as np

try:
    import cv2
except ImportError:  # pragma: no cover
    cv2 = None

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FONT_FILE = os.path.join(APP_DIR, "fonts", "DejaVuSans-Bold.ttf")
SR = 44100

FORMATS = {
    "arena": "Битва в арене — два шара, ворота по бокам",
    "rings": "Побег из колец — вращающиеся кольца, вылетел = гол",
    "plinko": "Плинко — шарики падают в лунки «GOL»",
    "hexagon": "Шестиугольник — мяч и вращающиеся ворота",
}

THEMES = [
    {"name": "estádio", "bg1": (18, 60, 22), "bg2": (6, 20, 8), "pattern": "stripes", "line": (90, 200, 110), "glow": (120, 255, 150)},
    {"name": "neon", "bg1": (60, 10, 50), "bg2": (12, 4, 20), "pattern": "grid", "line": (255, 80, 220), "glow": (255, 140, 255)},
    {"name": "oceano", "bg1": (80, 40, 10), "bg2": (25, 10, 2), "pattern": "dots", "line": (255, 190, 80), "glow": (255, 230, 150)},
    {"name": "noite", "bg1": (40, 30, 30), "bg2": (8, 6, 6), "pattern": "stars", "line": (230, 230, 230), "glow": (255, 255, 255)},
    {"name": "pôr do sol", "bg1": (40, 50, 140), "bg2": (20, 10, 40), "pattern": "rays", "line": (80, 180, 255), "glow": (120, 220, 255)},
    {"name": "grafite", "bg1": (45, 45, 48), "bg2": (12, 12, 14), "pattern": "hex", "line": (110, 200, 230), "glow": (160, 230, 255)},
]  # цвета в BGR (OpenCV)

TEXT = {
    "pt": {
        "hooks": ["{h} x {a}: quem vence?", "Simulamos {h} x {a}", "{h} x {a} — o resultado vai te surpreender",
                  "Qual é o seu palpite? {h} x {a}", "A física decide: {h} x {a}", "Quem leva essa? {h} x {a}"],
        "goal": "GOOOL", "of": "do", "final": "FIM DE JOGO", "sim": "Placar da simulação",
        "cta": ["Comenta seu palpite!", "Concorda? Comenta aí!", "Qual vai ser o placar real?", "Segue pra ver o resultado real"],
        "probs": "Chances: {h} {ph}% · Empate {pd}% · {a} {pa}%",
        "based": "Simulação baseada em estatística", "plinko_round": "Rodada {n}",
        "v_intro": ["Daqui a pouco tem {h} contra {a}. Vamos simular e ver o resultado!",
                    "{h} e {a} se enfrentam em breve. Será que a física acerta o placar?",
                    "Jogão chegando: {h} contra {a}. Bora ver quem vence na simulação!",
                    "Quem leva {h} contra {a}? Deixa a física decidir!",
                    "Tá chegando {h} contra {a}! Vamos ver o que a simulação diz."],
        "v_goal": ["Gol do {t}!", "Gooool do {t}!", "É gol do {t}!", "Golaço do {t}!", "{t} marca!"],
        "v_final": ["Fim de jogo! {h} {sh}, {a} {sa}. E aí, concorda? Comenta seu palpite!",
                    "Acabou! Placar da simulação: {h} {sh} a {sa} {a}. Qual é o seu palpite?",
                    "Apita o árbitro! {h} {sh}, {a} {sa}. Será que vai ser assim no jogo de verdade?"],
    },
}


def _hex2bgr(h):
    h = (h or "#888888").lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return (b, g, r)


def _lum(c):
    b, g, r = c
    return 0.299 * r + 0.587 * g + 0.114 * b


def _cdist(c1, c2):
    return sum((a - b) ** 2 for a, b in zip(c1, c2)) ** 0.5


def team_colors(m):
    """Основной и контурный цвет для каждой команды; если цвета похожи — берём запасной."""
    ha, hb = _hex2bgr(m.get("home_color")), _hex2bgr(m.get("home_color2"))
    aa, ab = _hex2bgr(m.get("away_color")), _hex2bgr(m.get("away_color2"))
    if _cdist(ha, aa) < 90:
        if _cdist(ha, ab) >= 90:
            aa, ab = ab, aa
        else:
            aa, ab = (40, 40, 220) if _lum(ha) > 128 or ha[2] < 150 else (220, 120, 30), (255, 255, 255)
    if _cdist(ha, hb) < 60:
        hb = (255, 255, 255) if _lum(ha) < 140 else (20, 20, 20)
    if _cdist(aa, ab) < 60:
        ab = (255, 255, 255) if _lum(aa) < 140 else (20, 20, 20)
    return (ha, hb), (aa, ab)


# ======================================================================
#                              ФИЗИКА
# ======================================================================
class Ball:
    __slots__ = ("x", "y", "vx", "vy", "r", "team", "alive", "home_x", "home_y")

    def __init__(self, x, y, vx, vy, r, team):
        self.x, self.y, self.vx, self.vy, self.r, self.team = x, y, vx, vy, r, team
        self.alive = True
        self.home_x, self.home_y = x, y


def _collide_balls(a, b, events):
    dx, dy = b.x - a.x, b.y - a.y
    d = math.hypot(dx, dy)
    mind = a.r + b.r
    if d <= 0 or d >= mind:
        return
    nx, ny = dx / d, dy / d
    overlap = mind - d
    a.x -= nx * overlap / 2
    a.y -= ny * overlap / 2
    b.x += nx * overlap / 2
    b.y += ny * overlap / 2
    rv = (b.vx - a.vx) * nx + (b.vy - a.vy) * ny
    if rv < 0:
        a.vx += rv * nx
        a.vy += rv * ny
        b.vx -= rv * nx
        b.vy -= rv * ny
        events.append(("hit", min(1.0, abs(rv) / 900)))


def _keep_speed(b, lo, hi):
    s = math.hypot(b.vx, b.vy)
    if s < 1e-6:
        a = random.random() * math.tau
        b.vx, b.vy = math.cos(a) * lo, math.sin(a) * lo
        return
    t = min(max(s, lo), hi)
    b.vx, b.vy = b.vx / s * t, b.vy / s * t


def _ang_in_gap(ang, center, half):
    d = (ang - center + math.pi) % math.tau - math.pi
    return abs(d) <= half


class Sim:
    """База: состояние + шаг. Подклассы реализуют step() и frame() (снимок для отрисовки)."""
    W, H = 1080, 1920
    CX, CY = 540, 1030
    fps = 30

    def __init__(self, rng, goals_target, **kw):
        self.rng = rng
        self.t = 0.0
        self.goals_on = True
        self.setup(goals_target, **kw)

    def kick(self):
        """Случайный толчок для поиска нужного сценария."""
        for b in self.balls:
            if b.alive:
                a = self.rng.uniform(-0.5, 0.5)
                ca, sa = math.cos(a), math.sin(a)
                b.vx, b.vy = b.vx * ca - b.vy * sa, b.vx * sa + b.vy * ca
                k = self.rng.uniform(0.85, 1.15)
                b.vx *= k
                b.vy *= k

    def respawn(self, b):
        b.x, b.y = b.home_x + self.rng.uniform(-20, 20), b.home_y + self.rng.uniform(-20, 20)
        a = self.rng.uniform(0, math.tau)
        s = self.rng.uniform(*self.spawn_speed)
        b.vx, b.vy = math.cos(a) * s, math.sin(a) * s

    def frame(self):
        return {"balls": [(b.x, b.y, b.team, b.alive) for b in self.balls]}


class ArenaSim(Sim):
    """Круглая арена, ворота слева (команды 0) и справа (команды 1). Шар в чужих воротах = гол."""

    def setup(self, total, **kw):
        self.R = 430
        self.gap = math.radians(max(10, 12.5 - 0.4 * total))
        self.balls = [Ball(self.CX - 150, self.CY, 0, 0, 58, 0), Ball(self.CX + 150, self.CY, 0, 0, 58, 1)]
        self.spawn_speed = (650, 850)
        for b in self.balls:
            self.respawn(b)
        self.flash = None

    def step(self, dt):
        ev = []
        for b in self.balls:
            b.x += b.vx * dt
            b.y += b.vy * dt
        _collide_balls(self.balls[0], self.balls[1], ev)
        for b in self.balls:
            dx, dy = b.x - self.CX, b.y - self.CY
            d = math.hypot(dx, dy)
            ang = math.atan2(dy, dx)
            fit = self.gap - 0.55 * math.asin(min(1, b.r / self.R))  # шар должен «пролезть» в ворота
            in_left = _ang_in_gap(ang, math.pi, fit)
            in_right = _ang_in_gap(ang, 0.0, fit)
            if d + b.r > self.R:
                if self.goals_on and (in_left or in_right) and d > self.R + b.r * 0.3:
                    scorer = 1 if in_left else 0  # левые ворота защищает команда 0
                    ev.append(("goal", scorer))
                    self.flash = (0 if in_left else 1, self.t)
                    self.respawn(b)
                    continue
                if (in_left or in_right) and self.goals_on:
                    continue  # летит в ворота
                nx, ny = dx / d, dy / d
                vn = b.vx * nx + b.vy * ny
                if vn > 0:
                    b.vx -= 2 * vn * nx
                    b.vy -= 2 * vn * ny
                    ev.append(("wall", min(1.0, vn / 900)))
                b.x, b.y = self.CX + nx * (self.R - b.r), self.CY + ny * (self.R - b.r)
            _keep_speed(b, 600, 1100)
        self.t += dt
        return ev

    def frame(self):
        f = super().frame()
        f["flash"] = self.flash
        f["gap_deg"] = math.degrees(self.gap)
        return f


class RingsSim(Sim):
    """Вращающиеся кольца с прорезями, гравитация. Шар вылетел за все кольца = гол его команды."""

    def setup(self, total, **kw):
        n = self.rng.choice([2, 3])
        self.rings = []
        radii = [230, 330, 430] if n == 3 else [280, 420]
        for i, R in enumerate(radii):
            self.rings.append({"R": R, "a": self.rng.uniform(0, math.tau),
                               "w": self.rng.choice([-1, 1]) * self.rng.uniform(0.7, 1.5) * (1 + 0.2 * i),
                               "gap": math.radians(self.rng.uniform(34, 44))})
        self.g = 1500
        self.balls = [Ball(self.CX - 45, self.CY - 60, 0, 0, 40, 0), Ball(self.CX + 45, self.CY - 60, 0, 0, 40, 1)]
        self.spawn_speed = (350, 600)
        for b in self.balls:
            self.respawn(b)
        self.escaped = []

    def step(self, dt):
        ev = []
        for r in self.rings:
            r["a"] = (r["a"] + r["w"] * dt) % math.tau
        for b in self.balls:
            b.vy += self.g * dt
            b.x += b.vx * dt
            b.y += b.vy * dt
        _collide_balls(self.balls[0], self.balls[1], ev)
        outer = self.rings[-1]["R"]
        for b in self.balls:
            dx, dy = b.x - self.CX, b.y - self.CY
            d = math.hypot(dx, dy) or 1e-6
            ang = math.atan2(dy, dx)
            if d > outer + b.r + 6:
                if self.goals_on:
                    ev.append(("goal", b.team))
                    self.escaped.append((b.team, self.t))
                self.respawn(b)
                continue
            for r in self.rings:
                if abs(d - r["R"]) < b.r:
                    half = r["gap"] / 2 - math.asin(min(1, b.r / r["R"])) * 0.6
                    if _ang_in_gap(ang, r["a"], max(0.02, half)):
                        continue
                    nx, ny = dx / d, dy / d
                    vn = b.vx * nx + b.vy * ny
                    side = 1 if d < r["R"] else -1  # 1 — шар внутри кольца
                    if vn * side > 0:
                        b.vx -= 2 * vn * nx
                        b.vy -= 2 * vn * ny
                        ev.append(("wall", min(1.0, abs(vn) / 1200)))
                    target = r["R"] - side * b.r
                    b.x, b.y = self.CX + nx * target, self.CY + ny * target
                    # удар добавляет энергии, чтобы шары не «засыпали»
                    s = math.hypot(b.vx, b.vy)
                    if s < 700:
                        b.vx, b.vy = b.vx / max(s, 1) * 700, b.vy / max(s, 1) * 700
            _keep_speed(b, 0, 1600)
        self.t += dt
        return ev

    def respawn(self, b):
        b.x, b.y = self.CX + (-45 if b.team == 0 else 45), self.CY - 40
        a = self.rng.uniform(-math.pi * 0.9, -math.pi * 0.1)
        s = self.rng.uniform(*self.spawn_speed)
        b.vx, b.vy = math.cos(a) * s, math.sin(a) * s

    def frame(self):
        f = super().frame()
        f["rings"] = [(r["R"], r["a"], r["gap"]) for r in self.rings]
        return f


class HexSim(Sim):
    """Вращающийся шестиугольник, в двух противоположных гранях — ворота команд. Один мяч."""

    def setup(self, total, **kw):
        self.R = 440
        self.a = self.rng.uniform(0, math.tau)
        self.w = self.rng.choice([-1, 1]) * self.rng.uniform(0.5, 0.9)
        self.gapfrac = max(0.34, 0.44 - 0.015 * total)
        self.g = 1300
        self.balls = [Ball(self.CX, self.CY - 100, 0, 0, 44, -1)]
        self.spawn_speed = (500, 800)
        self.respawn(self.balls[0])
        self.flash = None

    def verts(self):
        return [(self.CX + self.R * math.cos(self.a + i * math.pi / 3),
                 self.CY + self.R * math.sin(self.a + i * math.pi / 3)) for i in range(6)]

    def segments(self):
        v = self.verts()
        segs = []
        for i in range(6):
            p, q = v[i], v[(i + 1) % 6]
            goal = 0 if i == 0 else 1 if i == 3 else None  # грань 0 — ворота команды 0, грань 3 — команды 1
            if goal is None or not self.goals_on:
                segs.append((p, q, None))
            else:
                f = (1 - self.gapfrac) / 2
                m1 = (p[0] + (q[0] - p[0]) * f, p[1] + (q[1] - p[1]) * f)
                m2 = (p[0] + (q[0] - p[0]) * (1 - f), p[1] + (q[1] - p[1]) * (1 - f))
                segs += [(p, m1, None), (m2, q, None)]
        return segs

    def step(self, dt):
        ev = []
        self.a = (self.a + self.w * dt) % math.tau
        b = self.balls[0]
        b.vy += self.g * dt
        b.x += b.vx * dt
        b.y += b.vy * dt
        d = math.hypot(b.x - self.CX, b.y - self.CY)
        if d > self.R + b.r + 10:
            if self.goals_on:
                ang = math.atan2(b.y - self.CY, b.x - self.CX) - self.a
                ang %= math.tau
                edge = int(ang // (math.pi / 3)) % 6
                defender = 0 if edge in (0, 5, 1) else 1
                ev.append(("goal", 1 - defender))
                self.flash = (defender, self.t)
            self.respawn(b)
            self.t += dt
            return ev
        for p, q, _ in self.segments():
            ex, ey = q[0] - p[0], q[1] - p[1]
            L2 = ex * ex + ey * ey
            u = max(0, min(1, ((b.x - p[0]) * ex + (b.y - p[1]) * ey) / L2))
            cx, cy = p[0] + ex * u, p[1] + ey * u
            dx, dy = b.x - cx, b.y - cy
            dist = math.hypot(dx, dy)
            if dist < b.r and dist > 1e-6:
                nx, ny = dx / dist, dy / dist
                # скорость стенки от вращения
                wx, wy = -self.w * (cy - self.CY), self.w * (cx - self.CX)
                rvx, rvy = b.vx - wx, b.vy - wy
                vn = rvx * nx + rvy * ny
                if vn < 0:
                    rvx -= 2 * vn * nx
                    rvy -= 2 * vn * ny
                    b.vx, b.vy = rvx + wx, rvy + wy
                    ev.append(("wall", min(1.0, abs(vn) / 1200)))
                b.x, b.y = cx + nx * b.r, cy + ny * b.r
        s = math.hypot(b.vx, b.vy)
        if s < 650 and b.vy > -50:
            b.vx, b.vy = b.vx / max(s, 1) * 650, b.vy / max(s, 1) * 650
        _keep_speed(b, 0, 1700)
        self.t += dt
        return ev

    def respawn(self, b):
        b.x, b.y = self.CX + self.rng.uniform(-30, 30), self.CY - 120
        a = self.rng.uniform(-math.pi, 0)
        s = self.rng.uniform(*self.spawn_speed)
        b.vx, b.vy = math.cos(a) * s, math.sin(a) * s

    def frame(self):
        return {"balls": [(b.x, b.y, -1, True) for b in self.balls], "hex": (self.a, self.gapfrac, self.goals_on),
                "flash": self.flash}


SIMS = {"arena": ArenaSim, "rings": RingsSim, "hexagon": HexSim}


# ======================================================================
#                        РЕЖИССЁР: нужный счёт
# ======================================================================
def plan_goals(gh, ga, rng, t0, t_end):
    """Порядок и примерные моменты голов: интрига (смена лидера, поздний решающий гол)."""
    seq_best, best = None, -1
    for _ in range(40):
        seq = [0] * gh + [1] * ga
        rng.shuffle(seq)
        s = h = a = 0
        lead = None
        for x in seq:
            h, a = h + (x == 0), a + (x == 1)
            cur = 0 if h > a else 1 if a > h else None
            if cur is not None and lead is not None and cur != lead:
                s += 2
            if cur is None:
                s += 1
            lead = cur if cur is not None else lead
        if seq and ((seq[-1] == 0) == (gh > ga)) and gh != ga:
            s += 1
        if s > best:
            best, seq_best = s, seq
    n = len(seq_best)
    times = []
    for i in range(n):
        base = t0 + (t_end - t0) * (i + 0.6) / (n + 0.25)
        times.append(base + rng.uniform(-1.5, 1.5))
    return list(zip(seq_best, times))


def _run(trial, dt, sub, until, stop_on_goal):
    tf, te, got = [], [], None
    while trial.t < until:
        for _ in range(sub):
            for e in trial.step(dt / sub):
                te.append((trial.t, e))
                if e[0] == "goal" and got is None:
                    got = e[1]
            if got is not None and stop_on_goal:
                break
        tf.append(trial.frame())
        if got is not None and stop_on_goal:
            break
    return tf, te, got


def direct(sim, plan, t_whistle_min, fps, max_tries=90, log=None, rng=None):
    """Прогоняет физику отрезками до каждого запланированного гола. Возвращает (кадры, события, свисток)."""
    rng = rng or random.Random()
    dt, sub = 1.0 / fps, 3
    frames, events = [], []
    last_goal = 0.0
    for k, (team, tg) in enumerate(plan):
        ok = False
        for attempt in range(max_tries):
            trial = copy.deepcopy(sim)
            trial.rng = random.Random(rng.random())
            if attempt:
                trial.kick()
            relaxed = attempt >= max_tries // 2
            tf, te, got = _run(trial, dt, sub, tg + (14 if relaxed else 5), True)
            t_ok = trial.t >= max(3.5, last_goal + 1.6) and (relaxed or trial.t >= tg - 6)
            if got == team and t_ok:
                sim, ok = trial, True
                frames += tf
                events += te
                last_goal = trial.t
                break
        if not ok:
            raise RuntimeError("не удалось подобрать сценарий")
        if log:
            log(k + 1, len(plan))
    # после последнего гола — без голов до финального свистка (длинный период режем на куски)
    t_wh = max(t_whistle_min, sim.t + 3.0)
    while sim.t < t_wh - 1e-6:
        seg_end = min(t_wh, sim.t + 4.0)
        for attempt in range(max_tries * 2):
            trial = copy.deepcopy(sim)
            trial.rng = random.Random(rng.random())
            if attempt:
                trial.kick()
            tf, te, got = _run(trial, dt, sub, seg_end, True)
            if got is None and seg_end < t_wh - 1e-6:
                look = copy.deepcopy(trial)  # заглядываем вперёд: следующий кусок не должен быть «обречён»
                _, _, g2 = _run(look, dt, sub, look.t + 1.5, True)
                if g2 is not None:
                    continue
            if got is None:
                sim = trial
                frames += tf
                events += te
                break
        else:
            raise RuntimeError("не удалось подобрать спокойную концовку")
    sim.goals_on = False
    tf, te, _ = _run(sim, dt, sub, sim.t + 4.5, False)
    frames += tf
    events += te
    return frames, events, t_wh


def direct_zero_segments(sim, t_until, fps, max_tries=120):
    """Для 0:0 — длинные отрезки без голов."""
    return direct(sim, [], t_until, fps, max_tries)


# ---------------------------- плинко ----------------------------
class Plinko:
    W, H = 1080, 1920

    def __init__(self, rng):
        self.rng = rng
        self.rows = 11
        self.top, self.bottom = 680, 1420
        self.pegs = []
        sp = 82
        for i in range(self.rows):
            y = self.top + i * (self.bottom - self.top) / (self.rows - 1)
            n = 9 + (i % 2)
            x0 = 540 - (n - 1) * sp / 2
            for j in range(n):
                self.pegs.append((x0 + j * sp, y))
        self.bins_n = 9
        self.bin_w = 940 / self.bins_n
        self.bin_x0 = 70
        layout = rng.choice(["XGXXGXXGX", "XXGXGXGXX", "GXXXGXXXG"])
        self.bins = [c == "G" for c in layout]
        self.r = 22
        self.g = 1700

    def drop(self, x0, vx0, want_goal):
        """Один шарик от x0 до лунки. Возвращает (траектория [(t,x,y)], гол?, удары)."""
        x, y, vx, vy = x0, 580.0, vx0, 0.0
        dt = 1 / 240
        path, hits, t = [], [], 0.0
        while y < 1560 and t < 6:
            vy += self.g * dt
            x += vx * dt
            y += vy * dt
            t += dt
            for px, py in self.pegs:
                dx, dy = x - px, y - py
                d2 = dx * dx + dy * dy
                if d2 < (self.r + 9) ** 2:
                    d = math.sqrt(d2) or 1e-6
                    nx, ny = dx / d, dy / d
                    vn = vx * nx + vy * ny
                    if vn < 0:
                        vx -= 1.55 * vn * nx
                        vy -= 1.55 * vn * ny
                        vx *= 0.92
                        vy *= 0.75
                        hits.append((t, min(1.0, abs(vn) / 800)))
                    x, y = px + nx * (self.r + 9), py + ny * (self.r + 9)
            if x < 70 + self.r:
                x, vx = 70 + self.r, abs(vx) * 0.6
            if x > 1010 - self.r:
                x, vx = 1010 - self.r, -abs(vx) * 0.6
            if int(t * 240) % 8 == 0:
                path.append((t, x, y))
        bi = int((x - self.bin_x0) // self.bin_w)
        bi = max(0, min(self.bins_n - 1, bi))
        return path, self.bins[bi], hits, bi


# ======================================================================
#                              ОТРИСОВКА
# ======================================================================
def make_bg(theme, rng):
    W, H = 1080, 1920
    y = np.linspace(0, 1, H, dtype=np.float32)[:, None, None]
    c1 = np.array(theme["bg1"], np.float32)
    c2 = np.array(theme["bg2"], np.float32)
    img = (c1 * (1 - y) + c2 * y)
    img = np.repeat(img, W, axis=1).astype(np.uint8)
    ln = tuple(int(c * 0.35) for c in theme["line"])
    p = theme["pattern"]
    if p == "stripes":
        for i in range(0, H, 160):
            if (i // 160) % 2:
                cv2.rectangle(img, (0, i), (W, i + 160), tuple(min(255, int(c * 1.12) + 4) for c in theme["bg1"]), -1)
        img = cv2.GaussianBlur(img, (0, 0), 6)
    elif p == "grid":
        for x in range(0, W, 90):
            cv2.line(img, (x, 0), (x, H), ln, 1, cv2.LINE_AA)
        for yy in range(0, H, 90):
            cv2.line(img, (0, yy), (W, yy), ln, 1, cv2.LINE_AA)
    elif p == "dots":
        for yy in range(30, H, 70):
            for x in range(30 + (yy // 70 % 2) * 35, W, 70):
                cv2.circle(img, (x, yy), 3, ln, -1, cv2.LINE_AA)
    elif p == "stars":
        for _ in range(260):
            cv2.circle(img, (rng.randrange(W), rng.randrange(H)), rng.choice([1, 1, 2]), (200, 200, 200), -1, cv2.LINE_AA)
    elif p == "rays":
        for k in range(24):
            a = k * math.tau / 24
            cv2.line(img, (540, 1030), (int(540 + 2200 * math.cos(a)), int(1030 + 2200 * math.sin(a))), ln, 18, cv2.LINE_AA)
        img = cv2.GaussianBlur(img, (0, 0), 10)
    elif p == "hex":
        s = 60
        for yy in range(0, H + s, int(s * 1.5)):
            for x in range(0, W + s, int(s * 1.732)):
                xo = x + (int(s * 0.866) if (yy // int(s * 1.5)) % 2 else 0)
                pts = np.array([(xo + s * 0.9 * math.cos(math.pi / 6 + i * math.pi / 3),
                                 yy + s * 0.9 * math.sin(math.pi / 6 + i * math.pi / 3)) for i in range(6)], np.int32)
                cv2.polylines(img, [pts], True, ln, 1, cv2.LINE_AA)
    # затемнение под текстом сверху и снизу
    shade = np.ones((H, 1, 1), np.float32)
    shade[:420] *= np.linspace(0.55, 1, 420, dtype=np.float32)[:, None, None]
    shade[1560:] *= np.linspace(1, 0.55, H - 1560, dtype=np.float32)[:, None, None]
    return (img.astype(np.float32) * shade).astype(np.uint8)


def draw_ball(img, x, y, r, col, col2, label=None, soccer=False):
    x, y = int(round(x)), int(round(y))
    if soccer:
        cv2.circle(img, (x, y), r, (245, 245, 245), -1, cv2.LINE_AA)
        cv2.circle(img, (x, y), r, (30, 30, 30), 3, cv2.LINE_AA)
        cv2.circle(img, (x, y), int(r * 0.32), (25, 25, 25), -1, cv2.LINE_AA)
        for k in range(5):
            a = k * math.tau / 5 - math.pi / 2
            cv2.circle(img, (int(x + r * 0.78 * math.cos(a)), int(y + r * 0.78 * math.sin(a))), int(r * 0.2), (25, 25, 25), -1, cv2.LINE_AA)
        return
    cv2.circle(img, (x + 4, y + 6), r, (0, 0, 0), -1, cv2.LINE_AA)
    cv2.circle(img, (x, y), r, col, -1, cv2.LINE_AA)
    cv2.circle(img, (x, y), r, col2, max(4, r // 9), cv2.LINE_AA)
    cv2.circle(img, (x - r // 3, y - r // 3), max(3, r // 5), tuple(min(255, c + 70) for c in col), -1, cv2.LINE_AA)
    if label:
        fs = r / 46.0 if len(label) <= 3 else r / 58.0
        tc = (255, 255, 255) if _lum(col) < 150 else (15, 15, 15)
        (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_DUPLEX, fs, 2)
        cv2.putText(img, label, (x - tw // 2, y + th // 2), cv2.FONT_HERSHEY_DUPLEX, fs, tc, 2 if r < 50 else 3, cv2.LINE_AA)


def glow_circle(img, center, R, color, thick):
    cv2.circle(img, center, R, tuple(int(c * 0.35) for c in color), thick + 14, cv2.LINE_AA)
    cv2.circle(img, center, R, color, thick, cv2.LINE_AA)


# ======================================================================
#                               ЗВУК
# ======================================================================
def synth_audio(events, duration, rng, goals, whistle_t, music=True):
    n = int(duration * SR) + SR
    out = np.zeros(n, np.float32)
    base = rng.choice([440, 523, 587, 659, 698])
    scale = [1, 9 / 8, 5 / 4, 4 / 3, 3 / 2, 5 / 3, 15 / 8, 2]

    def put(t, sig, gain=1.0):
        i = int(t * SR)
        if i >= n:
            return
        j = min(n, i + len(sig))
        out[i:j] += sig[: j - i] * gain

    tt = np.arange(int(0.12 * SR)) / SR
    env = np.exp(-tt * 38)
    last = -1
    k = 0
    for t, e in events:
        if e[0] in ("wall", "hit", "peg"):
            if t - last < 0.045:
                continue
            last = t
            f = base * scale[k % len(scale)] * (1 if e[0] != "hit" else 0.75)
            k += 1
            sig = (np.sin(tt * f * math.tau) + 0.3 * np.sin(tt * f * 2 * math.tau)) * env
            put(t, sig, 0.10 + 0.22 * e[1])
    # гол: «трибуны» (шум с огибающей) + аккорд
    tg = np.arange(int(1.6 * SR)) / SR
    crowd_env = np.minimum(1, tg * 6) * np.exp(-tg * 1.6)
    for t in goals:
        noise = np.convolve(np.random.default_rng(int(t * 1000)).standard_normal(len(tg)), np.ones(30) / 30, "same")
        put(t, noise * crowd_env * 0.9)
        chord = sum(np.sin(tg * base * r * math.tau) for r in (1, 5 / 4, 3 / 2, 2)) * np.exp(-tg * 2.2) * 0.12
        put(t, chord)
    # свисток
    tw = np.arange(int(0.9 * SR)) / SR
    wh = np.sin(tw * 2900 * math.tau + 6 * np.sin(tw * 40 * math.tau)) * np.minimum(1, tw * 30) * np.exp(-np.maximum(0, tw - 0.6) * 12) * 0.25
    put(whistle_t, wh)
    put(whistle_t + 0.35, wh)
    if music:
        bpm = rng.choice([96, 104, 112, 120])
        beat = 60 / bpm
        tk = np.arange(int(0.25 * SR)) / SR
        kick = np.sin(tk * (55 + 90 * np.exp(-tk * 30)) * math.tau) * np.exp(-tk * 14) * 0.35
        hat = np.random.default_rng(7).standard_normal(int(0.05 * SR)) * np.exp(-np.arange(int(0.05 * SR)) / SR * 90) * 0.05
        bass_f = base / 4
        tb = np.arange(int(beat * 2 * SR)) / SR
        prog = [1, 4 / 3, 5 / 3, 3 / 2]
        t = 0.0
        i = 0
        while t < duration:
            put(t, kick)
            put(t + beat / 2, hat)
            if i % 2 == 0:
                fb = bass_f * prog[(i // 8) % 4]
                put(t, np.sin(tb * fb * math.tau) * np.exp(-tb * 1.5) * 0.12)
            t += beat
            i += 1
    peak = np.max(np.abs(out)) or 1
    out = out / peak * 0.85
    return out


def write_wav(path, mono):
    st = np.repeat(mono[:, None], 2, axis=1)
    data = (np.clip(st, -1, 1) * 32767).astype("<i2").tobytes()
    with wave.open(path, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(data)


# ======================================================================
#                           ТЕКСТ (ASS)
# ======================================================================
def _ass_col(bgr, alpha=0):
    b, g, r = bgr
    return f"&H{alpha:02X}{b:02X}{g:02X}{r:02X}"


def _ts(t):
    t = max(0, t)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def _esc(s):
    return str(s).replace("{", "(").replace("}", ")").replace("\n", "\\N")


def build_ass(info, goals_tl, t_whistle, t_end, colors, rng, lang="pt"):
    T = TEXT[lang]
    (ca, ca2), (cb, cb2) = colors
    h, a = info["home"], info["away"]
    hook = rng.choice(T["hooks"]).format(h=h, a=a)
    cta = rng.choice(T["cta"])
    L = []
    L.append("[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\nWrapStyle: 0\n")
    L.append("[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
             "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
             "MarginL, MarginR, MarginV, Encoding")
    L.append("Style: Hook,DejaVu Sans,64,&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,1,0,0,0,100,100,0,0,1,6,3,8,60,60,120,1")
    L.append("Style: Small,DejaVu Sans,34,&H00E0E0E0,&H00FFFFFF,&H00000000,&H96000000,1,0,0,0,100,100,1,0,1,3,2,8,40,40,60,1")
    L.append("Style: Team,DejaVu Sans,46,&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,1,0,0,0,100,100,0,0,1,5,2,5,10,10,10,1")
    L.append("Style: Score,DejaVu Sans,92,&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,1,0,0,0,100,100,2,0,1,7,3,5,10,10,10,1")
    L.append("Style: Big,DejaVu Sans,120,&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,1,0,0,0,100,100,2,0,1,9,4,5,10,10,10,1")
    L.append("Style: Mid,DejaVu Sans,52,&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,1,0,0,0,100,100,0,0,1,5,2,5,40,40,10,1")
    L.append("\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text")

    def ev(t0, t1, style, text, layer=0):
        L.append(f"Dialogue: {layer},{_ts(t0)},{_ts(t1)},{style},,0,0,0,,{text}")

    sub = f"{info.get('league', '')}{' · ' + info['when'] if info.get('when') else ''}"
    ev(0, t_end, "Small", _esc(sub))
    ev(0, t_end, "Hook", "{\\fad(250,0)\\t(0,220,\\fscx108\\fscy108)\\t(220,420,\\fscx100\\fscy100)}" + _esc(hook))
    # табло
    y = 470
    for x, nm, col in ((250, h, ca), (830, a, cb)):
        fs = 46 if len(nm) <= 11 else 38 if len(nm) <= 14 else 32
        ev(0, t_end, "Team", f"{{\\pos({x},{y})\\fs{fs}\\c&HFFFFFF&\\3c{_ass_col(col)}\\bord7}}" + _esc(nm.upper()[:18]))
    sh = sa = 0
    marks = [0.0] + [t for t, _ in goals_tl] + [t_end]
    scores = [(0, 0)]
    for t, team in goals_tl:
        sh, sa = sh + (team == 0), sa + (team == 1)
        scores.append((sh, sa))
    for i in range(len(scores)):
        t0, t1 = marks[i], marks[i + 1]
        pop = "{\\t(0,150,\\fscx135\\fscy135)\\t(150,380,\\fscx100\\fscy100)}" if i else ""
        ev(t0, t1, "Score", f"{{\\pos(540,{y})}}{pop}{scores[i][0]} : {scores[i][1]}")
    # голы
    for t, team in goals_tl:
        name = h if team == 0 else a
        col = ca if team == 0 else cb
        ev(t, t + 1.4, "Big", f"{{\\pos(540,1030)\\fad(60,250)\\c{_ass_col(col)}\\3c&H000000&\\t(0,180,\\fscx130\\fscy130)\\t(180,400,\\fscx100\\fscy100)}}{T['goal']}!", 2)
        ev(t + 0.15, t + 1.4, "Mid", f"{{\\pos(540,1150)\\fad(60,250)}}{T['of'] if lang == 'pt' else ''} {_esc(name)}", 2)
    # финал
    ev(t_whistle, t_end, "Big", f"{{\\pos(540,880)\\fad(200,0)\\t(0,250,\\fscx115\\fscy115)\\t(250,450,\\fscx100\\fscy100)}}{T['final']}", 3)
    ev(t_whistle + 0.4, t_end, "Mid", f"{{\\pos(540,1010)\\fad(200,0)}}{T['sim']}: {_esc(h)} {sh} x {sa} {_esc(a)}", 3)
    p = info.get("probs")
    if p:
        txt = T["probs"].format(h=h, a=a, ph=round(p["home"] * 100), pd=round(p["draw"] * 100), pa=round(p["away"] * 100))
        ev(t_whistle + 0.9, t_end, "Small", f"{{\\pos(540,1090)\\an5\\fad(200,0)}}{_esc(txt)}", 3)
    ev(1.0, t_end, "Small", f"{{\\an2\\pos(540,1800)}}{_esc(T['based'])}")
    ev(t_whistle + 1.2, t_end, "Mid", f"{{\\an2\\pos(540,1740)\\fad(200,0)}}{_esc(cta)}", 3)
    return "\n".join(L) + "\n", hook, cta


# ======================================================================
#                         СБОРКА РОЛИКА
# ======================================================================
def _ffmpeg_writer(path, tmp, fps, audio, w, h, quality):
    crf = "21" if quality == "hq" else "24"
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{w}x{h}", "-r", str(fps),
           "-i", "-", "-i", audio, "-vf", "subtitles=over.ass:fontsdir=fonts" + ("" if w == 1080 else f",scale={w}:{h}"),
           "-c:v", "libx264", "-preset", "veryfast", "-crf", crf, "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
           "-shortest", "-movflags", "+faststart", path]
    try:
        from clipper.utils import popen
    except Exception:
        popen = subprocess.Popen
    return popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE, cwd=tmp)


def make_video(match: dict, score: tuple, out_path: str, fmt: str = "random", seed: int | None = None,
               lang: str = "pt", music: bool = True, quality: str = "std", progress=None, duration: float | None = None,
               theme: int | None = None, voice: dict | None = None):
    """match: home, away (+ _abbr, _color, _color2, league, when, probs). score: (голы хозяев, голы гостей).
    Возвращает словарь с описанием получившегося варианта."""
    if cv2 is None:
        raise RuntimeError("Нет OpenCV")
    rng = random.Random(seed if seed is not None else random.randrange(1 << 30))
    if fmt in ("random", "", None):
        fmt = rng.choice(list(FORMATS))
    if fmt not in FORMATS:
        raise ValueError(f"Неизвестный формат: {fmt}")
    gh, ga = int(score[0]), int(score[1])
    if gh + ga > 9:
        raise ValueError("Слишком крупный счёт для залипалки")
    theme = THEMES[theme % len(THEMES)] if theme is not None else rng.choice(THEMES)
    colors = team_colors(match)
    fps = 30
    D = duration or rng.uniform(38, 50)
    prog = progress or (lambda *_: None)

    events, goals_tl = [], []
    if fmt == "plinko":
        frames, events, goals_tl, t_wh, plk = _plinko_timeline(rng, gh, ga, fps)
    else:
        prog("Подбираю сценарий матча…", 0.02)
        for attempt in range(8):
            try:
                sim = SIMS[fmt](rng, gh + ga)
                plan = plan_goals(gh, ga, rng, 4.0, D - 7) if gh + ga else []
                frames, evs, t_wh = direct(sim, plan, D - 4.5 if gh + ga == 0 else D - 6, fps, rng=rng)
                break
            except RuntimeError:
                if attempt == 7:
                    raise
        for t, e in evs:
            if e[0] == "goal":
                goals_tl.append((t, e[1]))
            events.append((t, e))
        plk = None
    t_end = len(frames) / fps
    got = (sum(1 for _, x in goals_tl if x == 0), sum(1 for _, x in goals_tl if x == 1))
    if got != (gh, ga):
        raise RuntimeError(f"сценарий дал {got} вместо {(gh, ga)}")

    # ---- диктор: подводка, голы, итог ----
    narration = []
    if voice:
        from . import voice as VC
        T = TEXT[lang]
        h, a = match["home"], match["away"]
        prog("Озвучка диктора…", 0.04)
        intro, _ = VC.say(rng.choice(T["v_intro"]).format(h=h, a=a), voice, lang)
        narration.append((0.35, intro))
        busy = 0.35 + len(intro) / SR
        cache = {}
        for tg, team in goals_tl:
            line = rng.choice(T["v_goal"]).format(t=h if team == 0 else a)
            if line not in cache:
                cache[line] = VC.say(line, voice, lang)[0]
            clip = cache[line]
            t0 = max(tg + 0.05, busy + 0.1)
            if t0 - tg > 1.6:
                continue  # гол сразу после подводки — пропускаем, чтобы голос не опаздывал
            narration.append((t0, clip))
            busy = t0 + len(clip) / SR
        fin, _ = VC.say(rng.choice(T["v_final"]).format(h=h, a=a, sh=gh, sa=ga), voice, lang)
        t_fin = max(t_wh + 0.25, busy + 0.1)
        narration.append((t_fin, fin))
        need = t_fin + len(fin) / SR + 0.8
        if need > t_end:  # продлеваем финальную заставку под фразу
            extra = int((need - t_end) * fps) + 1
            frames = list(frames) + [frames[-1]] * extra
            t_end = len(frames) / fps

    tmp = tempfile.mkdtemp(prefix="zalip_")
    try:
        os.makedirs(os.path.join(tmp, "fonts"), exist_ok=True)
        if os.path.isfile(FONT_FILE):
            shutil.copy(FONT_FILE, os.path.join(tmp, "fonts", "font.ttf"))
        info = {"home": match["home"], "away": match["away"], "league": match.get("league_name") or match.get("league", ""),
                "when": match.get("when", ""), "probs": match.get("probs")}
        ass, hook, cta = build_ass(info, goals_tl, t_wh, t_end, colors, rng, lang)
        with open(os.path.join(tmp, "over.ass"), "w", encoding="utf-8") as f:
            f.write(ass)
        audio = synth_audio(events, t_end, rng, [t for t, _ in goals_tl], t_wh, music)
        if narration:
            audio = audio * 0.5
            for t0, clip in narration:
                i = int(t0 * SR)
                j = min(len(audio), i + len(clip))
                if i < j:
                    audio[i:j] += clip[: j - i] * 1.0
            audio = audio / (np.max(np.abs(audio)) or 1) * 0.9
        write_wav(os.path.join(tmp, "a.wav"), audio)

        bg = make_bg(theme, rng)
        W, H = (1080, 1920)
        p = _ffmpeg_writer(out_path, tmp, fps, "a.wav", W, H, quality)
        labels = (match.get("home_abbr") or match["home"][:3].upper(), match.get("away_abbr") or match["away"][:3].upper())
        trails = {}
        try:
            for i, fr in enumerate(frames):
                img = bg.copy()
                t = i / fps
                _draw_frame(img, fmt, fr, t, theme, colors, labels, trails, t_wh, plk)
                if t > t_wh:
                    k = min(1.0, (t - t_wh) / 0.5) * 0.55
                    img[600:1500] = (img[600:1500] * (1 - k)).astype(np.uint8)
                p.stdin.write(img.tobytes())
                if i % 30 == 0:
                    prog(f"Рендер: {int(100 * i / len(frames))}%", 0.1 + 0.85 * i / len(frames))
            p.stdin.close()
            err = p.stderr.read()
            p.wait()
        except BrokenPipeError:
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
    return {"file": out_path, "format": fmt, "format_name": FORMATS[fmt], "theme": theme["name"], "hook": hook,
            "voice": bool(narration),
            "cta": cta, "duration": round(t_end, 1), "score": f"{gh}-{ga}", "goals_at": [round(t, 1) for t, _ in goals_tl]}


def _draw_frame(img, fmt, fr, t, theme, colors, labels, trails, t_wh, plk):
    (ca, ca2), (cb, cb2) = colors
    line, glow = theme["line"], theme["glow"]
    CX, CY = 540, 1030
    if fmt == "arena":
        R = 430
        glow_circle(img, (CX, CY), R + 8, line, 6)
        gap_deg = fr.get("gap_deg", 14)
        for center_deg, col, side in ((180, ca, 0), (0, cb, 1)):
            fl = fr.get("flash")
            hot = fl and fl[0] == side and t - fl[1] < 0.6
            cv2.ellipse(img, (CX, CY), (R + 8, R + 8), 0, center_deg - gap_deg, center_deg + gap_deg,
                        theme["bg2"], 26, cv2.LINE_AA)
            cv2.ellipse(img, (CX, CY), (R + 34, R + 34), 0, center_deg - gap_deg, center_deg + gap_deg,
                        (255, 255, 255) if hot else col, 10, cv2.LINE_AA)
            for s in (-1, 1):
                a = math.radians(center_deg + s * gap_deg)
                cv2.line(img, (int(CX + (R - 10) * math.cos(a)), int(CY + (R - 10) * math.sin(a))),
                         (int(CX + (R + 40) * math.cos(a)), int(CY + (R + 40) * math.sin(a))), (240, 240, 240), 8, cv2.LINE_AA)
        cv2.line(img, (CX, CY - R + 30), (CX, CY + R - 30), tuple(int(c * 0.4) for c in line), 3, cv2.LINE_AA)
        cv2.circle(img, (CX, CY), 90, tuple(int(c * 0.4) for c in line), 3, cv2.LINE_AA)
        _balls(img, fr, colors, labels, trails, 58)
    elif fmt == "rings":
        for R, a, gap in fr["rings"]:
            a0 = math.degrees(a + gap / 2)
            a1 = math.degrees(a - gap / 2 + math.tau)
            cv2.ellipse(img, (CX, CY), (int(R), int(R)), 0, a0, a1, tuple(int(c * 0.35) for c in glow), 20, cv2.LINE_AA)
            cv2.ellipse(img, (CX, CY), (int(R), int(R)), 0, a0, a1, line, 8, cv2.LINE_AA)
        _balls(img, fr, colors, labels, trails, 40)
    elif fmt == "hexagon":
        a, gf, on = fr["hex"]
        R = 440
        v = [(CX + R * math.cos(a + i * math.pi / 3), CY + R * math.sin(a + i * math.pi / 3)) for i in range(7)]
        for i in range(6):
            p, q = v[i], v[i + 1]
            if i in (0, 3) and on:
                f = (1 - gf) / 2
                m1 = (p[0] + (q[0] - p[0]) * f, p[1] + (q[1] - p[1]) * f)
                m2 = (p[0] + (q[0] - p[0]) * (1 - f), p[1] + (q[1] - p[1]) * (1 - f))
                col = ca if i == 0 else cb
                fl = fr.get("flash")
                hot = fl and fl[0] == (0 if i == 0 else 1) and t - fl[1] < 0.6
                for s, e in ((p, m1), (m2, q)):
                    cv2.line(img, tuple(map(int, s)), tuple(map(int, e)), line, 10, cv2.LINE_AA)
                # сетка ворот
                nx, ny = (m1[0] + m2[0]) / 2 - CX, (m1[1] + m2[1]) / 2 - CY
                nl = math.hypot(nx, ny)
                nx, ny = nx / nl * 50, ny / nl * 50
                poly = np.array([m1, m2, (m2[0] + nx, m2[1] + ny), (m1[0] + nx, m1[1] + ny)], np.int32)
                cv2.polylines(img, [poly], False, (255, 255, 255) if hot else col, 7, cv2.LINE_AA)
            else:
                cv2.line(img, tuple(map(int, p)), tuple(map(int, q)), line, 10, cv2.LINE_AA)
        # подписи ворот
        for i, col, lab in ((0, ca, labels[0]), (3, cb, labels[1])):
            mx = (v[i][0] + v[i + 1][0]) / 2
            my = (v[i][1] + v[i + 1][1]) / 2
            dx, dy = mx - CX, my - CY
            dl = math.hypot(dx, dy)
            px, py = int(mx + dx / dl * 95), int(my + dy / dl * 95)
            cv2.circle(img, (px, py), 42, col, -1, cv2.LINE_AA)
            cv2.circle(img, (px, py), 42, (255, 255, 255), 4, cv2.LINE_AA)
            (tw, th), _ = cv2.getTextSize(lab, cv2.FONT_HERSHEY_DUPLEX, 0.9, 2)
            tc = (255, 255, 255) if _lum(col) < 150 else (15, 15, 15)
            cv2.putText(img, lab, (px - tw // 2, py + th // 2), cv2.FONT_HERSHEY_DUPLEX, 0.9, tc, 2, cv2.LINE_AA)
        x, y, _, _ = fr["balls"][0]
        tr = trails.setdefault("s", [])
        tr.append((x, y))
        del tr[:-10]
        for k, (tx, ty) in enumerate(tr[:-1]):
            cv2.circle(img, (int(tx), int(ty)), int(8 + k * 2.5), tuple(int(c * 0.25 * (k + 1) / 10) + 20 for c in glow), -1, cv2.LINE_AA)
        draw_ball(img, x, y, 44, None, None, soccer=True)
    elif fmt == "plinko":
        _draw_plinko(img, plk, t, theme, colors, labels)


def _balls(img, fr, colors, labels, trails, r):
    for idx, (x, y, team, alive) in enumerate(fr["balls"]):
        col, col2 = colors[team]
        tr = trails.setdefault(idx, [])
        if tr and math.hypot(tr[-1][0] - x, tr[-1][1] - y) > 200:
            tr.clear()  # респаун — без «хвоста» через всю арену
        tr.append((x, y))
        del tr[:-12]
        for k, (tx, ty) in enumerate(tr[:-1]):
            f = (k + 1) / len(tr)
            cv2.circle(img, (int(tx), int(ty)), max(2, int(r * 0.55 * f)), tuple(int(c * 0.55 * f) for c in col), -1, cv2.LINE_AA)
        draw_ball(img, x, y, r, col, col2, labels[team])


# ---------------------------- плинко: план и отрисовка ----------------------------
def _plinko_timeline(rng, gh, ga, fps):
    pl = Plinko(rng)
    rounds = max(5, gh, ga)
    # какие броски каждой команды будут голами: распределяем с интригой (решающие ближе к концу)
    def pick(n_goals):
        idx = list(range(rounds))
        rng.shuffle(idx)
        s = set(idx[:n_goals])
        return [i in s for i in range(rounds)]
    seq_h, seq_a = pick(gh), pick(ga)
    start, step = 3.0, 3.9
    drops = []
    events = []
    goals_tl = []
    for r in range(rounds):
        for team, want in ((0, seq_h[r]), (1, seq_a[r])):
            t0 = start + (r * 2 + team) * step / 2 * 1.0
            for attempt in range(400):
                x0 = 540 + rng.uniform(-60, 60)
                vx0 = rng.uniform(-40, 40)
                path, goal, hits, bi = pl.drop(x0, vx0, want)
                if goal == want:
                    break
            else:
                raise RuntimeError("плинко: не нашёл траекторию")
            t_land = t0 + path[-1][0]
            drops.append({"team": team, "t0": t0, "path": path, "goal": goal, "bin": bi, "round": r + 1})
            for th, inten in hits:
                events.append((t0 + th, ("peg", inten)))
            if goal:
                goals_tl.append((t_land, team))
    goals_tl.sort()
    t_wh = max(d["t0"] + d["path"][-1][0] for d in drops) + 1.0
    n_frames = int((t_wh + 4.5) * fps)
    events.sort(key=lambda e: e[0])
    pl.drops = drops
    return [None] * n_frames, events, goals_tl, t_wh, pl


def _draw_plinko(img, pl, t, theme, colors, labels):
    line, glow = theme["line"], theme["glow"]
    for px, py in pl.pegs:
        cv2.circle(img, (int(px), int(py)), 9, glow, -1, cv2.LINE_AA)
    y0 = 1450
    for i in range(pl.bins_n):
        x = pl.bin_x0 + i * pl.bin_w
        cv2.line(img, (int(x), y0), (int(x), 1600), line, 5, cv2.LINE_AA)
        if pl.bins[i]:
            cv2.rectangle(img, (int(x + 6), 1545), (int(x + pl.bin_w - 6), 1600), (40, 160, 40), -1)
            cv2.putText(img, "GOL", (int(x + pl.bin_w / 2 - 30), 1585), cv2.FONT_HERSHEY_DUPLEX, 0.85, (255, 255, 255), 2, cv2.LINE_AA)
        else:
            cv2.putText(img, "X", (int(x + pl.bin_w / 2 - 12), 1585), cv2.FONT_HERSHEY_DUPLEX, 0.9, (120, 120, 200), 2, cv2.LINE_AA)
    cv2.line(img, (int(pl.bin_x0 + pl.bins_n * pl.bin_w), y0), (int(pl.bin_x0 + pl.bins_n * pl.bin_w), 1600), line, 5, cv2.LINE_AA)
    cv2.line(img, (60, 1600), (1020, 1600), line, 5, cv2.LINE_AA)
    # стрелка-индикатор, чья очередь
    cur = None
    for d in pl.drops:
        if d["t0"] - 0.8 <= t < d["t0"] + d["path"][-1][0]:
            cur = d
    if cur:
        col, col2 = colors[cur["team"]]
        cv2.circle(img, (540, 560), 14, col, -1, cv2.LINE_AA)
        cv2.circle(img, (540, 560), 14, (255, 255, 255), 2, cv2.LINE_AA)
    landed = {}
    for d in pl.drops:
        col, col2 = colors[d["team"]]
        lt = t - d["t0"]
        if lt < 0:
            continue
        path = d["path"]
        if lt >= path[-1][0]:
            k = landed.get(d["bin"], 0)
            landed[d["bin"]] = k + 1
            x = pl.bin_x0 + d["bin"] * pl.bin_w + pl.bin_w / 2 + (k % 2) * 14 - 7
            y = 1525 - k * 30
            draw_ball(img, x, y, 22, col, col2, None)
            continue
        # интерполяция по траектории
        j = 0
        while j + 1 < len(path) and path[j + 1][0] < lt:
            j += 1
        if j + 1 < len(path):
            ta, xa, ya = path[j]
            tb, xb, yb = path[j + 1]
            f = (lt - ta) / max(1e-6, tb - ta)
            x, y = xa + (xb - xa) * f, ya + (yb - ya) * f
        else:
            _, x, y = path[-1]
        draw_ball(img, x, y, 26, col, col2, labels[d["team"]][:3])
