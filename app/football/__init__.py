"""Футбольная аналитика для контент-фермы: рейтинги команд, модель голов, прогноз счёта.

Только numpy и стандартная библиотека — без новых зависимостей в сборке.
Основной вход: football.predictor.Predictor.
"""
from .predictor import Predictor, get_predictor  # noqa: F401
