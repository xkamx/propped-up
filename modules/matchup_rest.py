"""
modules/matchup_rest.py
Module 3 of Scanner V2: NBA Rest/B2B/Altitude, Pace/Defense Matchup, & NHL Goalie Gate
Uses free, zero-key public endpoints (ESPN, api-web.nhle.com, DailyFaceoff) with
built-in standard-library parsing (no extra pip dependencies). Persists inside SCANNER_CACHE_DIR.
"""

from __future__ import annotations

import json
import os
import re
import time
import unicodedata
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Set
from zoneinfo import ZoneInfo

import requests

CACHE_DIR = Path(os.getenv("SCANNER_CACHE_DIR", "cache"))
MATCHUP_CACHE_PATH = CACHE_DIR / "matchup_rest_cache.json"

STANDINGS_TTL_SECONDS = 12 * 3600   # Refresh NBA team scoring/defense ranks every 12h
SCHEDULE_TTL_SECONDS = 12 * 3600    # Refresh schedule/rest windows every 12h
GOALIE_TTL_SECONDS = 15 * 60        # Refresh NHL goalie confirmations every 15m
REQUEST_PAUSE_SECONDS = 0.35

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
    "PHX": "PHX", "PHOENIX": "PHX", "PHOENIX SUNS": "PHX", "SUNS": "PHX",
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

GOALIE_MARKETS = {
    "saves", "goalie_saves", "player_total_saves",
    "goals_against", "goalie_goals_against",
}
SCORING_NBA_MARKETS = {
    "points", "pts", "player_points",
    "assists", "ast", "player_assists",
    "threes", "3pm", "3pt", "player_threes",
    "pra", "pts+reb+ast", "p+r+a", "player_points_rebounds_assists",
    "p+a", "pts+ast", "player_points_assists",
    "p+r", "pts+reb", "player_points_rebounds",
}


def normalize_name(name: str) -> str:
    nfkd = unicodedata.normalize("NFKD", name or "")
    ascii_str = "".join(c for c in nfkd if not unicodedata.combining(c))
    cleaned = re.sub(r"[^a-z0-9\s]", "", ascii_str.lower()).strip()
    cleaned = re.sub(r"\b(jr|sr|ii|iii|iv)\b", "", cleaned).strip()
    return re.sub(r"\s+", " ", cleaned)


def normalize_nba_team(team_raw: str) -> str:
    if not team_raw:
        return ""
    key = re.sub(r"[^A-Z0-9\s]", "", str(team_raw).upper()).strip()
    return NBA_TEAM_ALIASES.get(key, key[:3])


def normalize_nhl_team(team_raw: str) -> str:
    if not team_raw:
        return ""
    key = re.sub(r"[^A-Z0-9\s]", "", str(team_raw).upper()).strip()
    return NHL_TEAM_ALIASES.get(key, key[:3])


def _parse_date(game_date: Optional[str]) -> date:
    if game_date:
        try:
            return date.fromisoformat(str(game_date)[:10])
        except ValueError:
            pass
    return datetime.now(ET_TZ).date()


def _parse_float(val: Any) -> float:
    try:
        return float(str(val).strip())
    except (ValueError, TypeError):
        return 0.0


def _load_json(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def _save_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


class MatchupRestEngine:
    """Evaluates NBA rest/altitude/defense and NHL rest/confirmed-goalie gates."""

    def __init__(self, session: Optional[requests.Session] = None) -> None:
        self.session = session or requests.Session()
        self.session.headers.update(HEADERS)
        self.cache: Dict[str, Any] = _load_json(MATCHUP_CACHE_PATH)
        self._dirty = False

    def save_caches(self) -> None:
        if self._dirty:
            _save_json(MATCHUP_CACHE_PATH, self.cache)
            self._dirty = False

    def _get_json(self, url: str, params: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        try:
            time.sleep(REQUEST_PAUSE_SECONDS)
            resp = self.session.get(url, params=params, timeout=12)
            if resp.status_code != 200:
                return None
            return resp.json()
        except (requests.RequestException, ValueError):
            return None

    def _get_text(self, url: str) -> Optional[str]:
        try:
            time.sleep(REQUEST_PAUSE_SECONDS)
            resp = self.session.get(url, timeout=12)
            if resp.status_code != 200:
                return None
            return resp.text
        except requests.RequestException:
            return None

    # ------------------------------------------------------------------
    # 1. NBA Schedule & Rest (B2B / 3-in-4 via ESPN Scoreboard)
    # ------------------------------------------------------------------
    def _nba_teams_playing_on(self, target_day: date) -> Set[str]:
        day_iso = target_day.isoformat()
        sched_bucket = self.cache.setdefault("nba_dates", {})
        now = time.time()

        cached = sched_bucket.get(day_iso)
        # Past dates are immutable; refresh today/future every 12h
        is_past = target_day < datetime.now(ET_TZ).date()
        if cached and (is_past or (now - cached.get("ts", 0) < SCHEDULE_TTL_SECONDS)):
            return set(cached.get("teams", []))

        data = self._get_json(
            "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard",
            params={"dates": target_day.strftime("%Y%m%d")},
        )
        if not data:
            return set(cached.get("teams", [])) if cached else set()

        teams: Set[str] = set()
        for ev in data.get("events", []):
            for comp in ev.get("competitions", []):
                for c in comp.get("competitors", []):
                    abbr = normalize_nba_team(c.get("team", {}).get("abbreviation", ""))
                    if abbr:
                        teams.add(abbr)

        sched_bucket[day_iso] = {"ts": now, "teams": sorted(teams)}
        # Trim old dates (>10 days old) so cache stays tiny
        cutoff = (datetime.now(ET_TZ).date() - timedelta(days=10)).isoformat()
        for k in list(sched_bucket.keys()):
            if k < cutoff:
                del sched_bucket[k]
        self._dirty = True
        return teams

    def _get_nba_rest_flags(self, team_abbr: str, gdate: date) -> Dict[str, Any]:
        d1 = self._nba_teams_playing_on(gdate - timedelta(days=1))
        d2 = self._nba_teams_playing_on(gdate - timedelta(days=2))
        d3 = self._nba_teams_playing_on(gdate - timedelta(days=3))

        played_yday = team_abbr in d1
        prior_3_count = int(team_abbr in d1) + int(team_abbr in d2) + int(team_abbr in d3)
        is_3in4 = prior_3_count >= 2

        if played_yday:
            days_rest = 0
        elif team_abbr in d2:
            days_rest = 1
        elif team_abbr in d3:
            days_rest = 2
        else:
            days_rest = 3  # 3+ days rest

        return {
            "days_rest": days_rest,
            "is_b2b": played_yday,
            "is_3in4": is_3in4,
        }

    # ------------------------------------------------------------------
    # 2. NBA Team Scoring & Defense Ranks (ESPN Standings, 12h cache)
    # ------------------------------------------------------------------
    def _ensure_nba_team_ranks(self) -> Dict[str, Dict[str, Any]]:
        now = time.time()
        bucket = self.cache.get("nba_ranks", {})
        if bucket.get("teams") and (now - bucket.get("ts", 0) < STANDINGS_TTL_SECONDS):
            return bucket["teams"]

        data = self._get_json("https://site.api.espn.com/apis/v2/sports/basketball/nba/standings")
        if not data:
            return bucket.get("teams", {})

        raw_teams: Dict[str, Dict[str, float]] = {}

        def _extract_entries(node: Any) -> None:
            if isinstance(node, dict):
                if "standings" in node and isinstance(node["standings"], dict):
                    for entry in node["standings"].get("entries", []):
                        t_abbr = normalize_nba_team(entry.get("team", {}).get("abbreviation", ""))
                        if not t_abbr:
                            continue
                        stats_map = {
                            s.get("name", ""): _parse_float(s.get("value"))
                            for s in entry.get("stats", [])
                            if s.get("name")
                        }
                        ppg = stats_map.get("avgPointsFor", 0.0)
                        opp_ppg = stats_map.get("avgPointsAgainst", 0.0)
                        if ppg > 0 and opp_ppg > 0:
                            raw_teams[t_abbr] = {
                                "ppg": round(ppg, 1),
                                "opp_ppg": round(opp_ppg, 1),
                                "total_env": round(ppg + opp_ppg, 1),
                            }
                for v in node.values():
                    _extract_entries(v)
            elif isinstance(node, list):
                for item in node:
                    _extract_entries(item)

        _extract_entries(data)
        if not raw_teams:
            return bucket.get("teams", {})

        # Rank 1 = stingiest defense (lowest opp_ppg), 30 = leakiest
        def_order = sorted(raw_teams.keys(), key=lambda t: raw_teams[t]["opp_ppg"])
        # Rank 1 = highest-scoring game environment (highest ppg + opp_ppg)
        pace_order = sorted(raw_teams.keys(), key=lambda t: raw_teams[t]["total_env"], reverse=True)

        ranked: Dict[str, Dict[str, Any]] = {}
        for t, vals in raw_teams.items():
            ranked[t] = {
                **vals,
                "def_rank": def_order.index(t) + 1,
                "env_rank": pace_order.index(t) + 1,
            }

        self.cache["nba_ranks"] = {"ts": now, "teams": ranked}
        self._dirty = True
        return ranked

    # ------------------------------------------------------------------
    # 3. NHL Schedule/Rest & Starting Goalies
    # ------------------------------------------------------------------
    def _ensure_nhl_schedule(self, gdate: date) -> Dict[str, Any]:
        start_day = gdate - timedelta(days=3)
        week_key = start_day.isoformat()
        now = time.time()

        nhl_bucket = self.cache.get("nhl_schedule", {})
        if nhl_bucket.get("key") == week_key and (now - nhl_bucket.get("ts", 0) < SCHEDULE_TTL_SECONDS):
            return nhl_bucket

        data = self._get_json(f"https://api-web.nhle.com/v1/schedule/{week_key}")
        if not data:
            return nhl_bucket

        dates_map: Dict[str, List[str]] = {}
        games_today: Dict[str, int] = {}
        target_iso = gdate.isoformat()

        for day_block in data.get("gameWeek", []):
            d_iso = day_block.get("date", "")
            teams_on_day: Set[str] = set()
            for g in day_block.get("games", []):
                away = normalize_nhl_team(g.get("awayTeam", {}).get("abbrev", ""))
                home = normalize_nhl_team(g.get("homeTeam", {}).get("abbrev", ""))
                if away:
                    teams_on_day.add(away)
                if home:
                    teams_on_day.add(home)
                if d_iso == target_iso and g.get("id"):
                    gid = int(g["id"])
                    if away:
                        games_today[away] = gid
                    if home:
                        games_today[home] = gid
            if d_iso:
                dates_map[d_iso] = sorted(teams_on_day)

        result = {"key": week_key, "ts": now, "dates": dates_map, "games_today": games_today}
        self.cache["nhl_schedule"] = result
        self._dirty = True
        return result

    def _get_nhl_rest_flags(self, team_abbr: str, gdate: date, sched: Dict[str, Any]) -> Dict[str, Any]:
        dates_map = sched.get("dates", {})
        d1 = set(dates_map.get((gdate - timedelta(days=1)).isoformat(), []))
        d2 = set(dates_map.get((gdate - timedelta(days=2)).isoformat(), []))
        d3 = set(dates_map.get((gdate - timedelta(days=3)).isoformat(), []))

        played_yday = team_abbr in d1
        prior_3 = int(team_abbr in d1) + int(team_abbr in d2) + int(team_abbr in d3)
        return {
            "days_rest": 0 if played_yday else (1 if team_abbr in d2 else (2 if team_abbr in d3 else 3)),
            "is_b2b": played_yday,
            "is_3in4": prior_3 >= 2,
        }

    def _fetch_dailyfaceoff_goalies(self) -> Dict[str, Dict[str, str]]:
        """
        Return map of team_abbr -> {'name': ..., 'norm': ..., 'status': 'CONFIRMED'|'LIKELY'|'UNCONFIRMED'}.
        Uses DailyFaceoff's embedded __NEXT_DATA__ JSON (cached 15 minutes).
        """
        now = time.time()
        bucket = self.cache.get("nhl_goalies", {})
        if bucket.get("teams") and (now - bucket.get("ts", 0) < GOALIE_TTL_SECONDS):
            return bucket["teams"]

        html = self._get_text("https://www.dailyfaceoff.com/starting-goalies")
        if not html:
            return bucket.get("teams", {})

        match = re.search(
            r'<script[^>]+id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',
            html,
            flags=re.DOTALL | re.IGNORECASE,
        )
        if not match:
            return bucket.get("teams", {})

        try:
            payload = json.loads(match.group(1))
        except json.JSONDecodeError:
            return bucket.get("teams", {})

        goalies: Dict[str, Dict[str, str]] = {}

        def _norm_status(raw: str) -> str:
            s = (raw or "").strip().lower()
            if "confirm" in s:
                return "CONFIRMED"
            if any(k in s for k in ("likely", "expected", "project", "probable")):
                return "LIKELY"
            return "UNCONFIRMED"

        def _walk(node: Any) -> None:
            if isinstance(node, dict):
                # DailyFaceoff matchup objects carry homeGoalieName / awayGoalieName
                if "homeGoalieName" in node or "awayGoalieName" in node:
                    for side_prefix in ("home", "away"):
                        g_name = node.get(f"{side_prefix}GoalieName") or ""
                        t_raw = (
                            node.get(f"{side_prefix}TeamSlug")
                            or node.get(f"{side_prefix}TeamName")
                            or node.get(f"{side_prefix}TeamAbbreviation")
                            or ""
                        )
                        status_raw = (
                            node.get(f"{side_prefix}NewsStrengthName")
                            or node.get(f"{side_prefix}GoalieStatus")
                            or ""
                        )
                        t_abbr = normalize_nhl_team(str(t_raw).replace("-", " "))
                        if t_abbr and g_name:
                            goalies[t_abbr] = {
                                "name": str(g_name).strip(),
                                "norm": normalize_name(str(g_name)),
                                "status": _norm_status(str(status_raw)),
                            }
                for v in node.values():
                    _walk(v)
            elif isinstance(node, list):
                for item in node:
                    _walk(item)

        _walk(payload)
        if goalies:
            self.cache["nhl_goalies"] = {"ts": now, "teams": goalies}
            self._dirty = True
            return goalies

        return bucket.get("teams", {})

    def _check_nhl_gamecenter_starter(self, game_id: int, team_abbr: str) -> Optional[Dict[str, str]]:
        """Fallback pre-puck check on official NHL Gamecenter boxscore for confirmed starter."""
        data = self._get_json(f"https://api-web.nhle.com/v1/gamecenter/{game_id}/boxscore")
        if not data:
            return None

        pbg = data.get("playerByGameStats", {})
        for side_key, team_key in (("homeTeam", "homeTeam"), ("awayTeam", "awayTeam")):
            t_abbr = normalize_nhl_team(data.get(team_key, {}).get("abbrev", ""))
            if t_abbr != team_abbr:
                continue
            for g in pbg.get(side_key, {}).get("goalies", []):
                if g.get("starter") is True:
                    raw_name = g.get("name", {})
                    g_name = raw_name.get("default", "") if isinstance(raw_name, dict) else str(raw_name)
                    if g_name:
                        return {"name": g_name, "norm": normalize_name(g_name), "status": "CONFIRMED"}
        return None

    # ------------------------------------------------------------------
    # 4. Main Evaluation Entrypoint
    # ------------------------------------------------------------------
    def evaluate_matchup_rest(
        self,
        sport: str,
        player_name: str,
        team: str,
        opponent: str,
        market: str,
        side: str,                    # "over" or "under"
        ev_pct: float,
        is_home: Optional[bool] = None,
        game_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        sport_l = sport.lower().strip()
        side_l = side.lower().strip()
        mkt_l = market.lower().strip()
        gdate = _parse_date(game_date)

        if sport_l == "nba":
            return self._eval_nba(team, opponent, mkt_l, side_l, ev_pct, is_home, gdate)
        if sport_l == "nhl":
            return self._eval_nhl(player_name, team, opponent, mkt_l, side_l, gdate)

        return {"available": False, "score_delta": 0, "gate": "PASS", "flags": [], "summary": "Matchup/Rest: N/A"}

    def _eval_nba(
        self,
        team: str,
        opponent: str,
        mkt_l: str,
        side_l: str,
        ev_pct: float,
        is_home: Optional[bool],
        gdate: date,
    ) -> Dict[str, Any]:
        team_abbr = normalize_nba_team(team)
        opp_abbr = normalize_nba_team(opponent)
        if not team_abbr or not opp_abbr:
            return {"available": False, "score_delta": 0, "gate": "PASS", "flags": [], "summary": "Matchup/Rest: Missing team"}

        rest = self._get_nba_rest_flags(team_abbr, gdate)
        opp_rest = self._get_nba_rest_flags(opp_abbr, gdate)
        ranks = self._ensure_nba_team_ranks()

        score_delta = 0
        gate = "PASS"
        flags: List[str] = []

        is_road = (is_home is False)
        is_altitude_road = is_road and (opp_abbr in ALTITUDE_TEAMS)

        # --- Rest & Altitude Scoring ---
        if rest["is_b2b"] and is_altitude_road:
            if side_l == "over":
                score_delta -= 14
                if ev_pct < 5.5:
                    gate = "DOWNGRADE_YELLOW"
                flags.append(f"⚠️ Road B2B @ {opp_abbr} altitude")
            else:
                score_delta += 8
                flags.append(f"Road B2B @ {opp_abbr} altitude (Under boost)")
        elif rest["is_b2b"]:
            tag = "Road B2B" if is_road else "B2B"
            if side_l == "over":
                score_delta -= 9 if is_road else 6
                flags.append(f"{tag} fatigue")
            else:
                score_delta += 5 if is_road else 3
                flags.append(f"{tag} (Under edge)")
        elif is_altitude_road:
            if side_l == "over":
                score_delta -= 5
                flags.append(f"Road @ {opp_abbr} altitude")
            else:
                score_delta += 3
                flags.append(f"@ {opp_abbr} altitude")
        elif rest["is_3in4"]:
            if side_l == "over":
                score_delta -= 5
                flags.append("3-in-4 fatigue")
            else:
                score_delta += 3
                flags.append("3-in-4 stretch")

        if opp_rest["is_b2b"]:
            if side_l == "over":
                score_delta += 5
                flags.append(f"Opp {opp_abbr} on B2B")
            else:
                score_delta -= 4
                flags.append(f"Opp {opp_abbr} on B2B (tired D)")

        # --- Opponent Defensive Rank & Scoring Environment ---
        opp_rank = ranks.get(opp_abbr)
        if opp_rank and mkt_l in SCORING_NBA_MARKETS:
            d_rank = opp_rank["def_rank"]
            opp_ppg = opp_rank["opp_ppg"]
            if d_rank <= 5:
                if side_l == "under":
                    score_delta += 6
                    flags.append(f"Matchup: {opp_abbr} #{d_rank} D ({opp_ppg} PPG allowed)")
                else:
                    score_delta -= 7
                    flags.append(f"Tough D: {opp_abbr} #{d_rank} ({opp_ppg} PPG allowed)")
            elif d_rank >= 26:
                if side_l == "over":
                    score_delta += 7
                    flags.append(f"Soft D: {opp_abbr} #{d_rank} ({opp_ppg} PPG allowed)")
                else:
                    score_delta -= 7
                    flags.append(f"⚠️ Leaky D: {opp_abbr} #{d_rank} ({opp_ppg} PPG allowed)")

        rest_label = "B2B" if rest["is_b2b"] else f"{rest['days_rest']}d rest"
        detail = " · ".join(flags) if flags else f"Rest: {rest_label} · Neutral matchup"
        summary = detail if any(k in detail for k in ("B2B", "3-in-4", "Rest:")) else f"Rest: {rest_label} · {detail}"

        return {
            "available": True,
            "days_rest": rest["days_rest"],
            "is_b2b": rest["is_b2b"],
            "is_3in4": rest["is_3in4"],
            "is_altitude_road": is_altitude_road,
            "opp_def_rank": opp_rank["def_rank"] if opp_rank else None,
            "score_delta": score_delta,
            "gate": gate,
            "flags": flags,
            "summary": summary,
        }

    def _eval_nhl(
        self,
        player_name: str,
        team: str,
        opponent: str,
        mkt_l: str,
        side_l: str,
        gdate: date,
    ) -> Dict[str, Any]:
        team_abbr = normalize_nhl_team(team)
        opp_abbr = normalize_nhl_team(opponent)
        if not team_abbr or not opp_abbr:
            return {"available": False, "score_delta": 0, "gate": "PASS", "flags": [], "summary": "NHL Context: Missing team"}

        sched = self._ensure_nhl_schedule(gdate)
        rest = self._get_nhl_rest_flags(team_abbr, gdate, sched)
        opp_rest = self._get_nhl_rest_flags(opp_abbr, gdate, sched)

        score_delta = 0
        gate = "PASS"
        flags: List[str] = []
        goalie_status = "N/A"

        # --- NHL Confirmed Starting Goalie Gate ---
        if mkt_l in GOALIE_MARKETS:
            goalies = self._fetch_dailyfaceoff_goalies()
            starter = goalies.get(team_abbr)

            # Fallback to official NHL Gamecenter boxscore if DailyFaceoff missed it
            if (not starter or starter["status"] != "CONFIRMED") and team_abbr in sched.get("games_today", {}):
                gc_starter = self._check_nhl_gamecenter_starter(sched["games_today"][team_abbr], team_abbr)
                if gc_starter:
                    starter = gc_starter

            target_norm = normalize_name(player_name)
            if not starter:
                goalie_status = "UNCONFIRMED"
                score_delta -= 15
                gate = "DOWNGRADE_YELLOW"
                flags.append("⚠️ Goalie Unconfirmed (TBD — hold until skate lock)")
            else:
                goalie_status = starter["status"]
                same_goalie = (starter["norm"] == target_norm) or (
                    target_norm.split()[-1] in starter["norm"].split()
                )
                if not same_goalie and starter["status"] == "CONFIRMED":
                    return {
                        "available": True,
                        "goalie_status": "NOT_STARTING",
                        "score_delta": -50,
                        "gate": "HARD_VETO",
                        "flags": [f"⚠️ VETO: {starter['name']} confirmed over {player_name}"],
                        "summary": f"⚠️ VETO: Not starting ({starter['name']} confirmed for {team_abbr})",
                    }
                if same_goalie and starter["status"] == "CONFIRMED":
                    score_delta += 6
                    flags.append("Goalie: Confirmed Starter")
                else:
                    score_delta -= 15
                    gate = "DOWNGRADE_YELLOW"
                    flags.append(f"⚠️ Goalie {starter['status'].title()} (Hold until confirmed)")

        # --- NHL Rest / Fatigue Context ---
        if rest["is_b2b"]:
            if side_l == "over" and mkt_l not in GOALIE_MARKETS:
                score_delta -= 5
            flags.append(f"{team_abbr} B2B")
        elif rest["is_3in4"]:
            flags.append(f"{team_abbr} 3-in-4")

        if opp_rest["is_b2b"]:
            if mkt_l in GOALIE_MARKETS and side_l == "over":
                score_delta -= 5  # Tired opponent often generates fewer shots on goal
                flags.append(f"Opp {opp_abbr} B2B (lower shot pace risk)")
            elif mkt_l not in GOALIE_MARKETS and side_l == "over":
                score_delta += 5
                flags.append(f"Opp {opp_abbr} B2B")

        rest_label = "B2B" if rest["is_b2b"] else f"{rest['days_rest']}d rest"
        summary = " · ".join(flags) if flags else f"NHL Rest: {rest_label} · Clean"

        return {
            "available": True,
            "days_rest": rest["days_rest"],
            "is_b2b": rest["is_b2b"],
            "is_3in4": rest["is_3in4"],
            "goalie_status": goalie_status,
            "score_delta": score_delta,
            "gate": gate,
            "flags": flags,
            "summary": summary,
        }
