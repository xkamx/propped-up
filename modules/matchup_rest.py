"""
modules/matchup_rest.py
Module 3 of Scanner V2.5: Stat-Specific NBA/NHL Matchups, Rest/B2B/Altitude, & NHL Goalie Gate
- Stat-specific NBA opponent defense ranks (PTS, REB, AST, 3PM, Opp FG%, & Opp Own FG%)
- NHL team Shots For / Shots Against per game via official api.nhle.com REST stats API
- Unified hyphen-safe & accent-safe normalization (fixes KAT/SGA/Montréal matching)
Zero API keys and zero extra pip dependencies. Persists caches inside SCANNER_CACHE_DIR.
"""

from __future__ import annotations

import json
import os
import re
import time
import unicodedata
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, List, Optional, Set
from zoneinfo import ZoneInfo

import requests

CACHE_DIR = Path(os.getenv("SCANNER_CACHE_DIR", "cache"))
MATCHUP_CACHE_PATH = CACHE_DIR / "matchup_rest_cache.json"

STATS_SCHEMA_VERSION = 2
STANDINGS_TTL_SECONDS = 12 * 3600   # Refresh NBA/NHL team stat ranks every 12h
SCHEDULE_TTL_SECONDS = 12 * 3600    # Refresh schedule/rest windows every 12h
GOALIE_TTL_SECONDS = 15 * 60        # Refresh NHL goalie confirmations every 15m
REQUEST_PAUSE_SECONDS = 0.30

ET_TZ = ZoneInfo("America/New_York")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json,text/html;q=0.9,*/*;q=0.8",
}

ALTITUDE_TEAMS = {"DEN", "UTA"}

NBA_TEAM_ALIASES: Dict[str, str] = {
    "ATL": "ATL", "ATLANTA": "ATL", "ATLANTA HAWKS": "ATL", "HAWKS": "ATL",
    "BOS": "BOS", "BOSTON": "BOS", "BOSTON CELTICS": "BOS", "CELTICS": "BOS",
    "BKN": "BKN", "BRK": "BKN", "BROOKLYN": "BKN", "BROOKLYN NETS": "BKN", "NETS": "BKN",
    "CHA": "CHA", "CHO": "CHA", "CHARLOTTE": "CHA", "CHARLOTTE HORNETS": "CHA", "HORNETS": "CHA",
    "CHI": "CHI", "CHICAGO": "CHI", "CHICAGO BULLS": "CHI", "BULLS": "CHI",
    "CLE": "CLE", "CLEVELAND": "CLE", "CLEVELAND CAVALIERS": "CLE", "CAVALIERS": "CLE",
    "DAL": "DAL", "DALLAS": "DAL", "DALLAS MAVERICKS": "DAL", "MAVERICKS": "DAL",
    "DEN": "DEN", "DENVER": "DEN", "DENVER NUGGETS": "DEN", "NUGGETS": "DEN",
    "DET": "DET", "DETROIT": "DET", "DETROIT PISTONS": "DET", "PISTONS": "DET",
    "GS": "GSW", "GSW": "GSW", "GOLDEN STATE": "GSW", "GOLDEN STATE WARRIORS": "GSW", "WARRIORS": "GSW",
    "HOU": "HOU", "HOUSTON": "HOU", "HOUSTON ROCKETS": "HOU", "ROCKETS": "HOU",
    "IND": "IND", "INDIANA": "IND", "INDIANA PACERS": "IND", "PACERS": "IND",
    "LAC": "LAC", "LA CLIPPERS": "LAC", "LOS ANGELES CLIPPERS": "LAC", "CLIPPERS": "LAC",
    "LAL": "LAL", "LA LAKERS": "LAL", "LOS ANGELES LAKERS": "LAL", "LAKERS": "LAL",
    "MEM": "MEM", "MEMPHIS": "MEM", "MEMPHIS GRIZZLIES": "MEM", "GRIZZLIES": "MEM",
    "MIA": "MIA", "MIAMI": "MIA", "MIAMI HEAT": "MIA", "HEAT": "MIA",
    "MIL": "MIL", "MILWAUKEE": "MIL", "MILWAUKEE BUCKS": "MIL", "BUCKS": "MIL",
    "MIN": "MIN", "MINNESOTA": "MIN", "MINNESOTA TIMBERWOLVES": "MIN", "TIMBERWOLVES": "MIN",
    "NO": "NOP", "NOP": "NOP", "NEW ORLEANS": "NOP", "NEW ORLEANS PELICANS": "NOP", "PELICANS": "NOP",
    "NY": "NYK", "NYK": "NYK", "NEW YORK": "NYK", "NEW YORK KNICKS": "NYK", "KNICKS": "NYK",
    "OKC": "OKC", "OKLAHOMA CITY": "OKC", "OKLAHOMA CITY THUNDER": "OKC", "THUNDER": "OKC",
    "ORL": "ORL", "ORLANDO": "ORL", "ORLANDO MAGIC": "ORL", "MAGIC": "ORL",
    "PHI": "PHI", "PHILADELPHIA": "PHI", "PHILADELPHIA 76ERS": "PHI", "76ERS": "PHI",
    "PHX": "PHX", "PHO": "PHX", "PHOENIX": "PHX", "PHOENIX SUNS": "PHX", "SUNS": "PHX",
    "POR": "POR", "PORTLAND": "POR", "PORTLAND TRAIL BLAZERS": "POR", "TRAIL BLAZERS": "POR",
    "SAC": "SAC", "SACRAMENTO": "SAC", "SACRAMENTO KINGS": "SAC", "KINGS": "SAC",
    "SA": "SAS", "SAS": "SAS", "SAN ANTONIO": "SAS", "SAN ANTONIO SPURS": "SAS", "SPURS": "SAS",
    "TOR": "TOR", "TORONTO": "TOR", "TORONTO RAPTORS": "TOR", "RAPTORS": "TOR",
    "UTA": "UTA", "UTAH": "UTA", "UTAH JAZZ": "UTA", "JAZZ": "UTA",
    "WAS": "WAS", "WSH": "WAS", "WASHINGTON": "WAS", "WASHINGTON WIZARDS": "WAS", "WIZARDS": "WAS",
}

NHL_TEAM_ALIASES: Dict[str, str] = {
    "ANA": "ANA", "ANAHEIM": "ANA", "ANAHEIM DUCKS": "ANA", "DUCKS": "ANA",
    "BOS": "BOS", "BOSTON": "BOS", "BOSTON BRUINS": "BOS", "BRUINS": "BOS",
    "BUF": "BUF", "BUFFALO": "BUF", "BUFFALO SABRES": "BUF", "SABRES": "BUF",
    "CGY": "CGY", "CALGARY": "CGY", "CALGARY FLAMES": "CGY", "FLAMES": "CGY",
    "CAR": "CAR", "CAROLINA": "CAR", "CAROLINA HURRICANES": "CAR", "HURRICANES": "CAR",
    "CHI": "CHI", "CHICAGO": "CHI", "CHICAGO BLACKHAWKS": "CHI", "BLACKHAWKS": "CHI",
    "COL": "COL", "COLORADO": "COL", "COLORADO AVALANCHE": "COL", "AVALANCHE": "COL",
    "CBJ": "CBJ", "COLUMBUS": "CBJ", "COLUMBUS BLUE JACKETS": "CBJ", "BLUE JACKETS": "CBJ",
    "DAL": "DAL", "DALLAS": "DAL", "DALLAS STARS": "DAL", "STARS": "DAL",
    "DET": "DET", "DETROIT": "DET", "DETROIT RED WINGS": "DET", "RED WINGS": "DET",
    "EDM": "EDM", "EDMONTON": "EDM", "EDMONTON OILERS": "EDM", "OILERS": "EDM",
    "FLA": "FLA", "FLORIDA": "FLA", "FLORIDA PANTHERS": "FLA", "PANTHERS": "FLA",
    "LA": "LAK", "LAK": "LAK", "LOS ANGELES": "LAK", "LOS ANGELES KINGS": "LAK", "KINGS": "LAK",
    "MIN": "MIN", "MINNESOTA": "MIN", "MINNESOTA WILD": "MIN", "WILD": "MIN",
    "MTL": "MTL", "MONTREAL": "MTL", "MONTREAL CANADIENS": "MTL", "CANADIENS": "MTL",
    "NSH": "NSH", "NASHVILLE": "NSH", "NASHVILLE PREDATORS": "NSH", "PREDATORS": "NSH",
    "NJ": "NJD", "NJD": "NJD", "NEW JERSEY": "NJD", "NEW JERSEY DEVILS": "NJD", "DEVILS": "NJD",
    "NYI": "NYI", "NEW YORK ISLANDERS": "NYI", "ISLANDERS": "NYI",
    "NYR": "NYR", "NEW YORK RANGERS": "NYR", "RANGERS": "NYR",
    "OTT": "OTT", "OTTAWA": "OTT", "OTTAWA SENATORS": "OTT", "SENATORS": "OTT",
    "PHI": "PHI", "PHILADELPHIA": "PHI", "PHILADELPHIA FLYERS": "PHI", "FLYERS": "PHI",
    "PIT": "PIT", "PITTSBURGH": "PIT", "PITTSBURGH PENGUINS": "PIT", "PENGUINS": "PIT",
    "SJ": "SJS", "SJS": "SJS", "SAN JOSE": "SJS", "SAN JOSE SHARKS": "SJS", "SHARKS": "SJS",
    "SEA": "SEA", "SEATTLE": "SEA", "SEATTLE KRAKEN": "SEA", "KRAKEN": "SEA",
    "STL": "STL", "ST LOUIS": "STL", "ST LOUIS BLUES": "STL", "BLUES": "STL",
    "TB": "TBL", "TBL": "TBL", "TAMPA BAY": "TBL", "TAMPA BAY LIGHTNING": "TBL", "LIGHTNING": "TBL",
    "TOR": "TOR", "TORONTO": "TOR", "TORONTO MAPLE LEAFS": "TOR", "MAPLE LEAFS": "TOR",
    "UTA": "UTA", "UTAH": "UTA", "UTAH HOCKEY CLUB": "UTA", "UTAH MAMMOTH": "UTA", "MAMMOTH": "UTA",
    "VAN": "VAN", "VANCOUVER": "VAN", "VANCOUVER CANUCKS": "VAN", "CANUCKS": "VAN",
    "VGK": "VGK", "VEGAS": "VGK", "VEGAS GOLDEN KNIGHTS": "VGK", "GOLDEN KNIGHTS": "VGK",
    "WSH": "WSH", "WAS": "WSH", "WASHINGTON": "WSH", "WASHINGTON CAPITALS": "WSH", "CAPITALS": "WSH",
    "WPG": "WPG", "WINNIPEG": "WPG", "WINNIPEG JETS": "WPG", "JETS": "WPG",
}

NBA_MARKET_TO_STAT: Dict[str, str] = {
    "points": "PTS", "pts": "PTS", "player_points": "PTS",
    "rebounds": "REB", "reb": "REB", "player_rebounds": "REB",
    "assists": "AST", "ast": "AST", "player_assists": "AST",
    "threes": "3PM", "3pm": "3PM", "3pt": "3PM", "player_threes": "3PM",
    "pra": "PRA", "pts+reb+ast": "PRA", "p+r+a": "PRA", "player_points_rebounds_assists": "PRA",
    "p+r": "P+R", "pts+reb": "P+R", "player_points_rebounds": "P+R",
    "p+a": "P+A", "pts+ast": "P+A", "player_points_assists": "P+A",
    "r+a": "R+A", "reb+ast": "R+A", "player_rebounds_assists": "R+A",
}

GOALIE_MARKETS = {
    "saves", "goalie_saves", "player_total_saves",
    "goals_against", "goalie_goals_against",
}
SOG_MARKETS = {
    "sog", "shots", "shots_on_goal", "player_shots_on_goal",
}


def _strip_accents(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in nfkd if not unicodedata.combining(c))


def normalize_name(name: str) -> str:
    """Unified hyphen-safe normalization identical to scanner.py & injury_vacuum.py."""
    if not name:
        return ""
    s = _strip_accents(name).lower().replace(".", "").replace("'", "").replace("-", " ")
    s = re.sub(r"[^a-z0-9\s]", "", s)
    tokens = [t for t in s.split() if t]
    suffixes = {"jr", "sr", "ii", "iii", "iv", "v"}
    while len(tokens) > 2 and tokens[-1] in suffixes:
        tokens.pop()
    return " ".join(tokens)


def _lookup_nba_team_exact(team_raw: str) -> str:
    if not team_raw:
        return ""
    key = re.sub(r"[^A-Z0-9\s]", "", _strip_accents(str(team_raw)).upper()).strip()
    key = re.sub(r"\s+", " ", key)
    return NBA_TEAM_ALIASES.get(key, "")


def normalize_nba_team(team_raw: str) -> str:
    exact = _lookup_nba_team_exact(team_raw)
    if exact:
        return exact
    if not team_raw:
        return ""
    key = re.sub(r"[^A-Z0-9\s]", "", _strip_accents(str(team_raw)).upper()).strip()
    return key[:3]


def normalize_nhl_team(team_raw: str) -> str:
    if not team_raw:
        return ""
    key = re.sub(r"[^A-Z0-9\s]", "", _strip_accents(str(team_raw)).upper()).strip()
    key = re.sub(r"\s+", " ", key)
    return NHL
