"""
modules/matchup_rest.py
Module 3 of Scanner V2.7: Pure-JSON Stat-Specific NBA/NHL Matchups, Five-Out Long-Reb Guard,
Rest/B2B/Altitude, Spread Asymmetry, & NHL Goalie Gate
- NBA Stat-D (Opp PTS, REB, AST, 3PM, Opp FG%, Own FG%, Own 3PA & 3PA Rate): computed from ESPN
  site.api.espn.com completed scoreboard JSON over the trailing 25 days (zero HTML scraping)
- Five-Out / High-3PA Long-Rebound Guard: penalizes wing/guard REB Unders vs. top-6 3PA/spacing offenses
- NHL Shot-D (Shots For/G & Shots Against/G): computed from api-web.nhle.com /v1/standings/now
  + /v1/club-stats/{TEAM}/now
Zero API keys and zero extra pip dependencies. Persists caches inside SCANNER_CACHE_DIR (default: state).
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

CACHE_DIR = Path(os.getenv("SCANNER_CACHE_DIR", "state"))
MATCHUP_CACHE_PATH = CACHE_DIR / "matchup_rest_cache.json"

STATS_SCHEMA_VERSION = 5
STANDINGS_TTL_SECONDS = 12 * 3600   # Refresh NBA/NHL team stat ranks every 12h
SCHEDULE_TTL_SECONDS = 12 * 3600    # Refresh schedule/rest windows every 12h
GOALIE_TTL_SECONDS = 15 * 60        # Refresh NHL goalie confirmations every 15m
REQUEST_PAUSE_SECONDS = 0.20

ET_TZ = ZoneInfo("America/New_York")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; PropScannerV27/2.7)",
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
    """Unified hyphen-safe normalization identical to scanner.py."""
    if not name:
        return ""
    s = _strip_accents(name).lower().replace(".", "").replace("'", "").replace("-", " ")
    s = re.sub(r"[^a-z0-9\s]", "", s)
    tokens = [t for t in s.split() if t]
    suffixes = {"jr", "sr", "ii", "iii", "iv", "v"}
    while len(tokens) > 2 and tokens[-1] in suffixes:
        tokens.pop()
    return " ".join(tokens)


def normalize_nba_team(team_raw: str) -> str:
    if not team_raw:
        return ""
    key = re.sub(r"[^A-Z0-9\s]", "", _strip_accents(str(team_raw)).upper()).strip()
    key = re.sub(r"\s+", " ", key)
    return NBA_TEAM_ALIASES.get(key, key[:3])


def normalize_nhl_team(team_raw: str) -> str:
    if not team_raw:
        return ""
    key = re.sub(r"[^A-Z0-9\s]", "", _strip_accents(str(team_raw)).upper()).strip()
    key = re.sub(r"\s+", " ", key)
    return NHL_TEAM_ALIASES.get(key, key[:3])


def _parse_date(game_date: Optional[str]) -> date:
    if game_date:
        try:
            return date.fromisoformat(str(game_date)[:10])
        except ValueError:
            pass
    return datetime.now(ET_TZ).date()


def _parse_float(val: Any, take_first_if_dash: bool = False, take_second_if_dash: bool = False) -> float:
    if val is None:
        return 0.0
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).replace(",", "").replace("%", "").strip()
    if not s or s in ("--", "-", "N/A"):
        return 0.0
    if "-" in s and not s.startswith("-"):
        parts = s.split("-", 1)
        if take_second_if_dash:
            s = parts[1].strip()
        elif take_first_if_dash:
            s = parts[0].strip()
    try:
        return float(s)
    except ValueError:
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


def _extract_comp_box_stats(comp: Dict[str, Any]) -> Optional[Dict[str, float]]:
    """Extract team game box stats (including 3PA & 3PA rate) from ESPN scoreboard JSON."""
    stats_list = comp.get("statistics") or []
    if not stats_list:
        return None

    by_key: Dict[str, Any] = {}
    for st in stats_list:
        val = st.get("displayValue")
        if val is None:
            val = st.get("value")
        for kfield in ("name", "abbreviation", "shortDisplayName"):
            k = str(st.get(kfield) or "").strip().lower()
            if k:
                by_key[k] = val

    pts = _parse_float(comp.get("score"))
    reb = _parse_float(by_key.get("rebounds", by_key.get("reb")))
    ast = _parse_float(by_key.get("assists", by_key.get("ast")))
    fg_pct = _parse_float(by_key.get("fieldgoalpct", by_key.get("fg%")))

    raw_3pt = by_key.get(
        "threepointfieldgoalsmade-threepointfieldgoalsattempted",
        by_key.get("3pt"),
    )
    raw_3pm = by_key.get("threepointfieldgoalsmade", by_key.get("3pm", raw_3pt))
    tpm = _parse_float(raw_3pm, take_first_if_dash=True)

    raw_3pa = by_key.get("threepointfieldgoalsattempted", by_key.get("3pa"))
    tpa = _parse_float(raw_3pa) if raw_3pa is not None else _parse_float(raw_3pt, take_second_if_dash=True)

    raw_fg = by_key.get("fieldgoalsmade-fieldgoalsattempted", by_key.get("fg"))
    raw_fga = by_key.get("fieldgoalsattempted", by_key.get("fga"))
    fga = _parse_float(raw_fga) if raw_fga is not None else _parse_float(raw_fg, take_second_if_dash=True)

    tpa_rate = round((100.0 * tpa / fga), 1) if (tpa > 0.0 and fga > 0.0) else 0.0

    # Require at least rebounds + assists to confirm complete box-score data
    if reb <= 0.0 and ast <= 0.0:
        return None

    return {
        "pts": pts,
        "reb": reb,
        "ast": ast,
        "fg_pct": fg_pct,
        "tpm": tpm,
        "tpa": tpa,
        "tpa_rate": tpa_rate,
    }


class MatchupRestEngine:
    """Evaluates stat-specific NBA/NHL matchups, five-out spacing, rest/altitude, & NHL goalie gates."""

    def __init__(self, session: Optional[requests.Session] = None) -> None:
        self.session = session or requests.Session()
        self.session.headers.update(HEADERS)
        self.cache: Dict[str, Any] = _load_json(MATCHUP_CACHE_PATH)
        self._dirty = False

    def save_caches(self) -> None:
        if self._dirty:
            _save_json(MATCHUP_CACHE_PATH, self.cache)
            self._dirty = False

    def _get_json(
        self,
        url: str,
        params: Optional[Dict[str, Any]] = None,
        pause: float = REQUEST_PAUSE_SECONDS,
    ) -> Optional[Dict[str, Any]]:
        try:
            if pause > 0:
                time.sleep(pause)
            resp = self.session.get(url, params=params, timeout=14)
            if resp.status_code != 200:
                print(f"[MatchupRest] HTTP {resp.status_code} (JSON) for {url}")
                return None
            return resp.json()
        except (requests.RequestException, ValueError) as exc:
            print(f"[MatchupRest] JSON error for {url}: {exc}")
            return None

    def _get_text(self, url: str) -> Optional[str]:
        try:
            time.sleep(REQUEST_PAUSE_SECONDS)
            resp = self.session.get(url, timeout=14)
            if resp.status_code != 200:
                print(f"[MatchupRest] HTTP {resp.status_code} (HTML) for {url}")
                return None
            return resp.text
        except requests.RequestException as exc:
            print(f"[MatchupRest] HTML error for {url}: {exc}")
            return None

    # ------------------------------------------------------------------
    # 1. NBA Schedule & Rest (B2B / 3-in-4 via ESPN Scoreboard)
    # ------------------------------------------------------------------
    def _nba_teams_playing_on(self, target_day: date) -> Set[str]:
        day_iso = target_day.isoformat()
        sched_bucket = self.cache.setdefault("nba_dates", {})
        now = time.time()

        cached = sched_bucket.get(day_iso)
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

        if played_yday:
            days_rest = 0
        elif team_abbr in d2:
            days_rest = 1
        elif team_abbr in d3:
            days_rest = 2
        else:
            days_rest = 3

        return {
            "days_rest": days_rest,
            "is_b2b": played_yday,
            "is_3in4": prior_3_count >= 2,
        }

    # ------------------------------------------------------------------
    # 2. NBA Stat-Specific Defense, Shooting, & 3PA/Spacing Ranks (12h)
    # ------------------------------------------------------------------
    def _aggregate_nba_scoreboard_window(
        self,
        days_back: int = 25,
    ) -> tuple[int, Dict[str, Dict[str, float]], Dict[str, Dict[str, float]]]:
        """
        Pull completed NBA games over the last ~25 days via site.api.espn.com scoreboard JSON
        and compute exact rolling own & opponent-allowed averages (PTS, REB, AST, 3PM, 3PA, 3PA%, FG%).
        """
        today_et = datetime.now(ET_TZ).date()
        end_d = today_et - timedelta(days=1)
        start_d = today_et - timedelta(days=days_back)
        sb_url = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard"

        events: List[Dict[str, Any]] = []
        range_data = self._get_json(
            sb_url,
            params={
                "dates": f"{start_d.strftime('%Y%m%d')}-{end_d.strftime('%Y%m%d')}",
                "limit": "300",
            },
        )
        if range_data and isinstance(range_data.get("events"), list):
            events = range_data["events"]

        if len(events) < 40:
            events = []
            seen_ids: Set[str] = set()
            for offset in range(1, 17):
                d = today_et - timedelta(days=offset)
                day_data = self._get_json(sb_url, params={"dates": d.strftime("%Y%m%d")}, pause=0.10)
                if not day_data:
                    continue
                for ev in day_data.get("events", []):
                    eid = str(ev.get("id") or "")
                    if eid and eid not in seen_ids:
                        seen_ids.add(eid)
                        events.append(ev)

        stat_cols = ("pts", "reb", "ast", "fg_pct", "tpm", "tpa", "tpa_rate")
        own_acc: Dict[str, Dict[str, List[float]]] = {}
        opp_acc: Dict[str, Dict[str, List[float]]] = {}
        parsed_games = 0

        for ev in events:
            for comp in ev.get("competitions", []):
                if not (comp.get("status") or {}).get("type", {}).get("completed"):
                    continue
                competitors = comp.get("competitors") or []
                if len(competitors) != 2:
                    continue

                t0 = normalize_nba_team((competitors[0].get("team") or {}).get("abbreviation", ""))
                t1 = normalize_nba_team((competitors[1].get("team") or {}).get("abbreviation", ""))
                s0 = _extract_comp_box_stats(competitors[0])
                s1 = _extract_comp_box_stats(competitors[1])
                if not t0 or not t1 or not s0 or not s1:
                    continue

                parsed_games += 1
                for team_a, own_s, opp_s in ((t0, s0, s1), (t1, s1, s0)):
                    o_bucket = own_acc.setdefault(team_a, {k: [] for k in stat_cols})
                    d_bucket = opp_acc.setdefault(team_a, {k: [] for k in stat_cols})
                    for k in stat_cols:
                        if own_s[k] > 0:
                            o_bucket[k].append(own_s[k])
                        if opp_s[k] > 0:
                            d_bucket[k].append(opp_s[k])

        def _avg_map(acc: Dict[str, Dict[str, List[float]]]) -> Dict[str, Dict[str, float]]:
            out: Dict[str, Dict[str, float]] = {}
            for t, cols in acc.items():
                out[t] = {
                    k: round(sum(vals) / len(vals), 1) if vals else 0.0
                    for k, vals in cols.items()
                }
            return out

        return parsed_games, _avg_map(own_acc), _avg_map(opp_acc)

    def _ensure_nba_team_ranks(self) -> Dict[str, Dict[str, Any]]:
        now = time.time()
        bucket = self.cache.get("nba_ranks", {})
        if (
            bucket.get("teams")
            and bucket.get("schema_v") == STATS_SCHEMA_VERSION
            and (now - bucket.get("ts", 0) < STANDINGS_TTL_SECONDS)
        ):
            return bucket["teams"]

        # 1. Full-season PPG & Opp PPG from ESPN Standings JSON
        raw_teams: Dict[str, Dict[str, float]] = {}
        standings = self._get_json("https://site.api.espn.com/apis/v2/sports/basketball/nba/standings")
        if standings:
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
            _extract_entries(standings)

        # 2. Rolling 25-day completed box stats (REB, AST, 3PM, 3PA, 3PA%, FG%) via Scoreboard JSON
        box_games, own_parsed, opp_parsed = self._aggregate_nba_scoreboard_window(days_back=25)
        print(
            f"[MatchupRest] NBA stats loaded: standings={len(raw_teams)}, "
            f"box_games={box_games}, own={len(own_parsed)}, opp={len(opp_parsed)}"
        )

        all_abbrs = set(raw_teams.keys()) | set(opp_parsed.keys())
        if not all_abbrs:
            return bucket.get("teams", {})

        merged: Dict[str, Dict[str, Any]] = {}
        for t in all_abbrs:
            base = raw_teams.get(t, {})
            op = opp_parsed.get(t, {})
            ow = own_parsed.get(t, {})

            ppg = base.get("ppg") or ow.get("pts", 0.0)
            opp_ppg = base.get("opp_ppg") or op.get("pts", 0.0)
            merged[t] = {
                "ppg": round(ppg, 1),
                "opp_ppg": round(opp_ppg, 1),
                "total_env": round(ppg + opp_ppg, 1),
                "opp_fg_pct": op.get("fg_pct", 0.0),
                "opp_3pm": op.get("tpm", 0.0),
                "opp_3pa": op.get("tpa", 0.0),
                "opp_reb": op.get("reb", 0.0),
                "opp_ast": op.get("ast", 0.0),
                "team_fg_pct": ow.get("fg_pct", 0.0),
                "team_3pm": ow.get("tpm", 0.0),
                "team_3pa": ow.get("tpa", 0.0),
                "team_3pa_rate": ow.get("tpa_rate", 0.0),
            }

        def _assign_ranks(field: str, rank_key: str, reverse: bool = False) -> None:
            valid = [t for t, v in merged.items() if v.get(field, 0.0) > 0]
            if len(valid) < 25:
                return
            ordered = sorted(valid, key=lambda t: merged[t][field], reverse=reverse)
            for idx, t in enumerate(ordered, start=1):
                merged[t][rank_key] = idx

        _assign_ranks("opp_ppg", "def_rank", reverse=False)
        _assign_ranks("opp_fg_pct", "opp_fg_rank", reverse=False)
        _assign_ranks("opp_3pm", "opp_3pm_rank", reverse=False)
        _assign_ranks("opp_reb", "opp_reb_rank", reverse=False)
        _assign_ranks("opp_ast", "opp_ast_rank", reverse=False)
        _assign_ranks("total_env", "env_rank", reverse=True)
        _assign_ranks("team_fg_pct", "team_fg_rank", reverse=True)
        _assign_ranks("team_3pa", "team_3pa_rank", reverse=True)
        _assign_ranks("team_3pa_rate", "team_3pa_rate_rank", reverse=True)

        self.cache["nba_ranks"] = {
            "ts": now,
            "schema_v": STATS_SCHEMA_VERSION,
            "teams": merged,
        }
        self._dirty = True
        return merged

    # ------------------------------------------------------------------
    # 3. NHL Schedule/Rest, Team Shots For/Against, & Starting Goalies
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

    def _ensure_nhl_team_stats(self, gdate: date) -> Dict[str, Dict[str, Any]]:
        now = time.time()
        bucket = self.cache.get("nhl_team_stats", {})
        if (
            bucket.get("teams")
            and len(bucket.get("teams", {})) >= 25
            and bucket.get("schema_v") == STATS_SCHEMA_VERSION
            and (now - bucket.get("ts", 0) < STANDINGS_TTL_SECONDS)
        ):
            return bucket["teams"]

        standings_data = self._get_json("https://api-web.nhle.com/v1/standings/now", pause=0.10)
        standings = standings_data.get("standings", []) if isinstance(standings_data, dict) else []
        if not standings:
            return bucket.get("teams", {})

        teams: Dict[str, Dict[str, Any]] = {}
        for row in standings:
            raw_abbr_obj = row.get("teamAbbrev")
            raw_abbr = (
                raw_abbr_obj.get("default", "")
                if isinstance(raw_abbr_obj, dict)
                else str(raw_abbr_obj or "")
            ).strip().upper()
            gp = int(_parse_float(row.get("gamesPlayed")))
            ga = _parse_float(row.get("goalAgainst"))
            if not raw_abbr or gp <= 0:
                continue

            club = self._get_json(f"https://api-web.nhle.com/v1/club-stats/{raw_abbr}/now", pause=0.08)
            if not isinstance(club, dict):
                continue

            total_sf = sum(_parse_float(sk.get("shots")) for sk in (club.get("skaters") or []))
            total_sa = sum(_parse_float(gl.get("shotsAgainst")) for gl in (club.get("goalies") or []))
            if total_sf > 0 and total_sa > 0:
                canon = normalize_nhl_team(raw_abbr)
                teams[canon] = {
                    "sf_pg": round(total_sf / gp, 1),
                    "sa_pg": round(total_sa / gp, 1),
                    "ga_pg": round(ga / gp, 2),
                }

        print(f"[MatchupRest] NHL club-stats loaded: {len(teams)}/{len(standings)} teams")

        if len(teams) >= 25:
            sf_order = sorted(teams.keys(), key=lambda t: teams[t]["sf_pg"], reverse=True)
            sa_order = sorted(teams.keys(), key=lambda t: teams[t]["sa_pg"], reverse=True)
            for t in teams:
                teams[t]["sf_rank"] = sf_order.index(t) + 1
                teams[t]["sa_rank"] = sa_order.index(t) + 1

            self.cache["nhl_team_stats"] = {
                "ts": now,
                "schema_v": STATS_SCHEMA_VERSION,
                "teams": teams,
            }
            self._dirty = True
            return teams

        return bucket.get("teams", {})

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
        side: str,
        ev_pct: float,
        is_home: Optional[bool] = None,
        game_date: Optional[str] = None,
        player_pos: str = "",
        spread_val: Optional[float] = None,
        fav_abbr: str = "",
        **kwargs: Any,
    ) -> Dict[str, Any]:
        sport_l = (sport or "").lower().strip()
        side_l = (side or "").lower().strip()
        mkt_l = (market or "").lower().strip()
        gdate = _parse_date(game_date)

        if not player_pos:
            player_pos = str(kwargs.get("pos") or kwargs.get("target_pos") or "")
        if spread_val is None and "spread" in kwargs:
            spread_val = kwargs.get("spread")

        if sport_l == "nba":
            return self._eval_nba(
                team, opponent, mkt_l, side_l, ev_pct, is_home, gdate,
                player_pos=player_pos, spread_val=spread_val,
            )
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
        player_pos: str = "",
        spread_val: Optional[float] = None,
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

        # V2.7 Spread / Game-Script Asymmetry
        is_tight_game = False
        if spread_val is not None:
            sp = abs(float(spread_val))
            if sp <= 4.5:
                is_tight_game = True
                if side_l == "under":
                    score_delta -= 3
                    flags.append(f"Tight spread ({sp:g} · full 4Q/OT risk)")
            elif sp >= 10.0 and side_l == "over":
                score_delta -= 10
                if ev_pct < 7.0:
                    gate = "DOWNGRADE_YELLOW"
                flags.append(f"⚠️ Blowout spread (-{sp:g} · Q4 bench risk)")

        opp = ranks.get(opp_abbr) or {}
        stat_key = NBA_MARKET_TO_STAT.get(mkt_l, "")
        five_out_risk = False

        def _score_rank(rank: Optional[int], label: str, val_txt: str, strong_pts: int = 7) -> None:
            nonlocal score_delta
            if not rank:
                return
            if rank <= 6:
                if side_l == "under":
                    score_delta += strong_pts
                    flags.append(f"Matchup: {opp_abbr} #{rank} {label} D ({val_txt})")
                else:
                    score_delta -= (strong_pts + 1)
                    flags.append(f"Tough {label} D: {opp_abbr} #{rank} ({val_txt})")
            elif rank >= 25:
                if side_l == "over":
                    score_delta += strong_pts
                    flags.append(f"Soft {label} D: {opp_abbr} #{rank} ({val_txt})")
                else:
                    score_delta -= strong_pts
                    flags.append(f"⚠️ Leaky {label} D: {opp_abbr} #{rank} ({val_txt})")

        if opp and stat_key:
            if stat_key == "PTS":
                _score_rank(opp.get("def_rank"), "PTS", f"{opp.get('opp_ppg', 0)} PPG", strong_pts=6)
                fg_r = opp.get("opp_fg_rank")
                if fg_r and fg_r <= 5:
                    score_delta += 3 if side_l == "under" else -3
                elif fg_r and fg_r >= 26:
                    score_delta += 3 if side_l == "over" else -3

            elif stat_key == "REB":
                if opp.get("opp_reb_rank"):
                    _score_rank(opp.get("opp_reb_rank"), "REB", f"{opp.get('opp_reb', 0)} allowed", strong_pts=7)
                tfg_r = opp.get("team_fg_rank")
                if tfg_r and tfg_r <= 5:
                    if side_l == "under":
                        score_delta += 3
                        flags.append(f"{opp_abbr} #{tfg_r} FG% ({opp.get('team_fg_pct')}% · fewer misses)")
                    else:
                        score_delta -= 3
                elif tfg_r and tfg_r >= 26:
                    if side_l == "over":
                        score_delta += 3
                        flags.append(f"{opp_abbr} #{tfg_r} FG% ({opp.get('team_fg_pct')}% · extra bricks)")
                    else:
                        score_delta -= 3

            elif stat_key == "AST":
                if opp.get("opp_ast_rank"):
                    _score_rank(opp.get("opp_ast_rank"), "AST", f"{opp.get('opp_ast', 0)} allowed", strong_pts=7)
                else:
                    _score_rank(opp.get("def_rank"), "PTS", f"{opp.get('opp_ppg', 0)} PPG", strong_pts=5)

            elif stat_key == "3PM":
                if opp.get("opp_3pm_rank"):
                    _score_rank(opp.get("opp_3pm_rank"), "3PM", f"{opp.get('opp_3pm', 0)} allowed", strong_pts=7)
                else:
                    _score_rank(opp.get("def_rank"), "PTS", f"{opp.get('opp_ppg', 0)} PPG", strong_pts=5)

            elif stat_key in ("PRA", "P+R", "P+A", "R+A"):
                comp_map = {
                    "PRA": ("def_rank", "opp_reb_rank", "opp_ast_rank"),
                    "P+R": ("def_rank", "opp_reb_rank"),
                    "P+A": ("def_rank", "opp_ast_rank"),
                    "R+A": ("opp_reb_rank", "opp_ast_rank"),
                }
                r_vals = [opp[k] for k in comp_map[stat_key] if opp.get(k)]
                if r_vals:
                    avg_r = int(round(sum(r_vals) / len(r_vals)))
                    _score_rank(avg_r, stat_key, f"avg #{avg_r} D", strong_pts=6)

            # V2.7 Five-Out / High-3PA Long-Rebound Guardrail (Boston-style spacing)
            if stat_key in ("REB", "P+R", "R+A", "PRA"):
                opp_3pa_r = opp.get("team_3pa_rank")
                opp_3pa_rate_r = opp.get("team_3pa_rate_rank")
                is_five_out = bool(
                    (opp_3pa_r and opp_3pa_r <= 6)
                    or (opp_3pa_rate_r and opp_3pa_rate_r <= 6)
                )
                is_pure_center = (player_pos or "").strip().upper() == "C"
                if is_five_out and not is_pure_center:
                    r_lbl = (
                        f"#{opp_3pa_r} 3PA ({opp.get('team_3pa', 0)}/g)"
                        if opp_3pa_r
                        else f"#{opp_3pa_rate_r} 3PA% ({opp.get('team_3pa_rate', 0)}%)"
                    )
                    if side_l == "under":
                        five_out_risk = True
                        if stat_key == "REB":
                            score_delta -= 8
                            if ev_pct < 6.0:
                                gate = "DOWNGRADE_YELLOW"
                            flags.append(f"⚠️ Five-Out Long-Reb Risk ({opp_abbr} {r_lbl})")
                        else:
                            score_delta -= 4
                            flags.append(f"Five-Out Spacing ({opp_abbr} {r_lbl})")
                    elif side_l == "over" and stat_key == "REB":
                        score_delta += 3
                        flags.append(f"Five-Out Long-Reb Boost ({opp_abbr} {r_lbl})")

        rest_label = "B2B" if rest["is_b2b"] else f"{rest['days_rest']}d rest"
        detail = " · ".join(flags) if flags else f"Rest: {rest_label} · Neutral matchup"
        summary = detail if any(k in detail for k in ("B2B", "3-in-4", "Rest:")) else f"Rest: {rest_label} · {detail}"

        return {
            "available": True,
            "days_rest": rest["days_rest"],
            "is_b2b": rest["is_b2b"],
            "is_3in4": rest["is_3in4"],
            "is_altitude_road": is_altitude_road,
            "is_tight_game": is_tight_game,
            "five_out_risk": five_out_risk,
            "opp_def_rank": opp.get("def_rank"),
            "opp_3pa_rank": opp.get("team_3pa_rank"),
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
        nhl_stats = self._ensure_nhl_team_stats(gdate)
        opp_st = nhl_stats.get(opp_abbr, {})

        score_delta = 0
        gate = "PASS"
        flags: List[str] = []
        goalie_status = "N/A"

        if mkt_l in GOALIE_MARKETS:
            goalies = self._fetch_dailyfaceoff_goalies()
            starter = goalies.get(team_abbr)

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
                    bool(target_norm) and target_norm.split()[-1] in starter["norm"].split()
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

            if opp_st.get("sf_rank"):
                sfr = opp_st["sf_rank"]
                sf_pg = opp_st["sf_pg"]
                if sfr <= 6:
                    if side_l == "over":
                        score_delta += 7
                        flags.append(f"High-Vol Opp: {opp_abbr} #{sfr} SF ({sf_pg}/g)")
                    else:
                        score_delta -= 7
                        flags.append(f"⚠️ High-Vol Opp: {opp_abbr} #{sfr} SF ({sf_pg}/g)")
                elif sfr >= 27:
                    if side_l == "under":
                        score_delta += 7
                        flags.append(f"Low-Vol Opp: {opp_abbr} #{sfr} SF ({sf_pg}/g)")
                    else:
                        score_delta -= 8
                        flags.append(f"⚠️ Low-Vol Opp: {opp_abbr} #{sfr} SF ({sf_pg}/g)")

        if mkt_l in SOG_MARKETS and opp_st.get("sa_rank"):
            sar = opp_st["sa_rank"]
            sa_pg = opp_st["sa_pg"]
            if sar <= 6:
                if side_l == "over":
                    score_delta += 7
                    flags.append(f"Leaky Shot D: {opp_abbr} #{sar} SA ({sa_pg}/g)")
                else:
                    score_delta -= 7
                    flags.append(f"⚠️ Leaky Shot D: {opp_abbr} #{sar} SA ({sa_pg}/g)")
            elif sar >= 27:
                if side_l == "under":
                    score_delta += 7
                    flags.append(f"Stingy Shot D: {opp_abbr} #{sar} SA ({sa_pg}/g)")
                else:
                    score_delta -= 8
                    flags.append(f"⚠️ Stingy Shot D: {opp_abbr} #{sar} SA ({sa_pg}/g)")

        if rest["is_b2b"]:
            if side_l == "over" and mkt_l not in GOALIE_MARKETS:
                score_delta -= 5
            flags.append(f"{team_abbr} B2B")
        elif rest["is_3in4"]:
            flags.append(f"{team_abbr} 3-in-4")

        if opp_rest["is_b2b"]:
            if mkt_l in GOALIE_MARKETS and side_l == "over":
                score_delta -= 5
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
