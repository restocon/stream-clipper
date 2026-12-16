"""Страны (гео) и лиги.

Гео — это аудитория канала: язык роликов, источники новостей, какие лиги показывать.
Лига — источник истории матчей (для модели) и расписания (ESPN).
Чтобы добавить страну: новая запись в GEOS (и при необходимости лиги в LEAGUES).
"""
import os

HERE = os.path.dirname(os.path.abspath(__file__))
FD = "https://www.football-data.co.uk/"

# history: ("new", файл) — одна таблица на все сезоны; ("mmz", код) — по файлу на сезон (Европа)
LEAGUES = {
    "bra1": {"name": "Brasileirão Série A", "short": "Brasileirão", "espn": "bra.1", "history": ("new", "BRA"),
             "seed": os.path.join(HERE, "seed", "BRA.csv"), "weight": 1.0},
    "bra_cup": {"name": "Copa do Brasil", "short": "Copa do Brasil", "espn": "bra.copa_do_brazil", "use": "bra1", "weight": 1.1},
    "libertadores": {"name": "Copa Libertadores", "short": "Libertadores", "espn": "conmebol.libertadores", "use": "bra1", "weight": 1.3},
    "paulista": {"name": "Paulistão", "short": "Paulistão", "espn": "bra.camp.paulista", "use": "bra1", "weight": 0.8, "small": 1250},
    "carioca": {"name": "Carioca", "short": "Carioca", "espn": "bra.camp.carioca", "use": "bra1", "weight": 0.8, "small": 1250},
    "mineiro": {"name": "Mineiro", "short": "Mineiro", "espn": "bra.camp.mineiro", "use": "bra1", "weight": 0.6, "small": 1250},
    "gaucho": {"name": "Gauchão", "short": "Gauchão", "espn": "bra.camp.gaucho", "use": "bra1", "weight": 0.6, "small": 1250},
    "epl": {"name": "Premier League", "short": "Premier League", "espn": "eng.1", "history": ("mmz", "E0"), "weight": 0.9},
    "laliga": {"name": "La Liga", "short": "La Liga", "espn": "esp.1", "history": ("mmz", "SP1"), "weight": 0.85},
    "seriea": {"name": "Serie A (Itália)", "short": "Serie A", "espn": "ita.1", "history": ("mmz", "I1"), "weight": 0.6},
    "bundes": {"name": "Bundesliga", "short": "Bundesliga", "espn": "ger.1", "history": ("mmz", "D1"), "weight": 0.5},
    "ligue1": {"name": "Ligue 1", "short": "Ligue 1", "espn": "fra.1", "history": ("mmz", "F1"), "weight": 0.5},
    "portugal": {"name": "Liga Portugal", "short": "Liga Portugal", "espn": "por.1", "history": ("mmz", "P1"), "weight": 0.5},
    "argentina": {"name": "Liga Profesional (Argentina)", "short": "Liga Argentina", "espn": "arg.1", "history": ("new", "ARG"), "weight": 0.7},
    "mexico": {"name": "Liga MX", "short": "Liga MX", "espn": "mex.1", "history": ("new", "MEX"), "weight": 0.7},
}

GEOS = {
    "BR": {"name": "Бразилия", "flag": "🇧🇷", "lang": "pt", "lang_name": "português do Brasil", "active": True,
           "local": ["bra1", "bra_cup", "libertadores", "paulista", "carioca", "mineiro", "gaucho"],
           "world": ["epl", "laliga", "seriea", "portugal"],
           "news": [("ge.globo", "https://ge.globo.com/rss/ge/futebol/"),
                    ("ge.globo — internacional", "https://ge.globo.com/rss/ge/futebol/futebol-internacional/"),
                    ("UOL Esporte", "https://rss.uol.com.br/feed/esporte.xml"),
                    ("ESPN Brasil", "https://www.espn.com.br/espn/rss/futebol/noticia"),
                    ("Gazeta Esportiva", "https://www.gazetaesportiva.com/feed/")],
           "tz": "America/Sao_Paulo", "utc_offset": -3},
    "ES": {"name": "Испания", "flag": "🇪🇸", "lang": "es", "active": False, "local": ["laliga"], "world": ["epl"]},
    "PT": {"name": "Португалия", "flag": "🇵🇹", "lang": "pt", "active": False, "local": ["portugal"], "world": ["laliga"]},
    "FR": {"name": "Франция", "flag": "🇫🇷", "lang": "fr", "active": False, "local": ["ligue1"], "world": ["epl"]},
    "MX": {"name": "Мексика", "flag": "🇲🇽", "lang": "es", "active": False, "local": ["mexico"], "world": ["laliga"]},
    "AR": {"name": "Аргентина", "flag": "🇦🇷", "lang": "es", "active": False, "local": ["argentina"], "world": ["laliga"]},
    "CO": {"name": "Колумбия", "flag": "🇨🇴", "lang": "es", "active": False, "local": [], "world": ["laliga"]},
}


def model_league(lid):
    """Какая лига даёт историю для модели (кубки и чемпионаты штатов считаются по Série A)."""
    lg = LEAGUES[lid]
    return lg.get("use", lid)
