"""
modules/injury_vacuum.py
Module 2 of Scanner V2.5: NBA & NFL Usage-Vacuum, Next-Man-Up Playmaker, & Star Q-Watch Engine
- Unified hyphen-safe name normalization (fixes KAT, SGA, NAW, KCP matching)
- Role-aware Next-Man-Up Playmaker logic (e.g., Steph Curry OUT -> Brandin Podziemski)
- Separates Probable from Questionable and adds Star Q-Watch downgrades
- Fixed ESPN NFL byathlete categories (offense:receiving / offense:rushing / offense:passing)
Zero API keys required. Automatically persists caches inside SCANNER_CACHE_DIR.
"""

from __future__ import annotations

import json
import os
import re
import time
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

CACHE_DIR = Path(os.getenv("SCANNER_CACHE_DIR", "cache"))
PROFILES_CACHE_PATH = CACHE_DIR / "nba_team_profiles_cache.json"
NFL_PROFILES_CACHE_PATH = CACHE_DIR / "nfl_team_profiles_cache.json"

PROFILES_TTL_SECONDS = 12 * 3600   # Refresh league player averages every 12h
INJURIES_TTL_SECONDS = 10 * 60     # Keep live injury snapshot fresh within a run
REQUEST_PAUSE_SECONDS = 0.30

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; PropScannerV25/2.5)",
    "Accept": "application/json",
}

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

NFL_TEAM_ALIASES: Dict[str, str] = {
    "ARI": "ARI", "ARIZONA": "ARI", "ARIZONA CARDINALS": "ARI", "CARDINALS": "ARI",
    "ATL": "ATL", "ATLANTA": "ATL", "ATLANTA FALCONS": "ATL", "FALCONS": "ATL",
    "BAL": "BAL", "BALTIMORE": "BAL", "BALTIMORE RAVENS": "BAL", "RAVENS": "BAL",
    "BUF": "BUF", "BUFFALO": "BUF", "BUFFALO BILLS": "BUF", "BILLS": "BUF",
    "CAR": "CAR", "CAROLINA": "CAR", "CAROLINA PANTHERS": "CAR", "PANTHERS": "CAR",
    "CHI": "CHI", "CHICAGO": "CHI", "CHICAGO BEARS": "CHI", "BEARS": "CHI",
    "CIN": "CIN", "CINCINNATI": "CIN", "CINCINNATI BENGALS": "CIN", "BENGALS": "CIN",
    "CLE": "CLE", "CLEVELAND": "CLE", "CLEVELAND BROWNS": "CLE", "BROWNS": "CLE",
    "DAL": "DAL", "DALLAS": "DAL", "DALLAS COWBOYS": "DAL", "COWBOYS": "DAL",
    "DEN": "DEN", "DENVER": "DEN", "DENVER BRONCOS": "DEN", "BRONCOS": "DEN",
    "DET": "DET", "DETROIT": "DET", "DETROIT LIONS": "DET", "LIONS": "DET",
    "GB": "GB", "GNB": "GB", "GREEN BAY": "GB", "GREEN BAY PACKERS": "GB", "PACKERS": "GB",
    "HOU": "HOU", "HOUSTON": "HOU", "HOUSTON TEXANS": "HOU", "TEXANS": "HOU",
    "IND": "IND", "INDIANAPOLIS": "IND", "INDIANAPOLIS COLTS": "IND", "COLTS": "IND",
    "JAX": "JAX", "JAC": "JAX", "JACKSONVILLE": "JAX", "JACKSONVILLE JAGUARS": "JAX", "JAGUARS": "JAX",
    "KC": "KC", "KAN": "KC", "KANSAS CITY": "KC", "KANSAS CITY CHIEFS": "KC", "CHIEFS": "KC",
    "LV": "LV", "LVR": "LV", "LAS VEGAS": "LV", "LAS VEGAS RAIDERS": "LV", "RAIDERS": "LV",
    "LAC": "LAC", "LA CHARGERS": "LAC", "LOS ANGELES CHARGERS": "LAC", "CHARGERS": "LAC",
    "LAR": "LAR", "LA RAMS": "LAR", "LOS ANGELES RAMS": "LAR", "RAMS": "LAR",
    "MIA": "MIA", "MIAMI": "MIA", "MIAMI DOLPHINS": "MIA", "DOLPHINS": "MIA",
    "MIN": "MIN", "MINNESOTA": "MIN", "MINNESOTA VIKINGS": "MIN", "VIKINGS": "MIN",
    "NE": "NE", "NWE": "NE", "NEW ENGLAND": "NE", "NEW ENGLAND PATRIOTS": "NE", "PATRIOTS": "NE",
    "NO": "NO", "NOR": "NO", "NEW ORLEANS": "NO", "NEW ORLEANS SAINTS": "NO", "SAINTS": "NO",
    "NYG": "NYG", "NEW YORK GIANTS": "NYG", "GIANTS": "NYG",
    "NYJ": "NYJ", "NEW YORK JETS": "NYJ", "JETS": "NYJ",
    "PHI": "PHI", "PHILADELPHIA": "PHI", "PHILADELPHIA EAGLES": "PHI", "EAGLES": "PHI",
    "PIT": "PIT", "PITTSBURGH": "PIT", "PITTSBURGH STEELERS": "PIT", "STEELERS": "PIT",
    "SF": "SF", "SFO": "SF", "SAN FRANCISCO": "SF", "SAN FRANCISCO 49ERS": "SF", "49ERS": "SF",
    "SEA": "SEA", "SEATTLE": "SEA", "SEATTLE SEAHAWKS": "SEA", "SEAHAWKS": "SEA",
    "TB": "TB", "TAM": "TB", "TAMPA BAY": "TB", "TAMPA BAY BUCCANEERS": "TB", "BUCCANEERS": "TB",
    "TEN": "TEN", "TENNESSEE": "TEN", "TENNESSEE TITANS": "TEN", "TITANS": "TEN",
    "WAS": "WAS", "WSH": "WAS", "WASHINGTON": "WAS", "WASHINGTON COMMANDERS": "WAS", "COMMANDERS": "WAS",
}

MARKET_ALIASES: Dict[str, str] = {
    # NBA
    "points": "PTS", "pts": "PTS", "player_points": "PTS",
    "rebounds": "REB", "reb": "REB", "player_rebounds": "REB",
    "assists": "AST", "ast": "AST", "player_assists": "AST",
    "threes": "3PM", "3pm": "3PM", "3pt": "3PM", "player_threes": "3PM",
    "pra": "PRA", "pts+reb+ast": "PRA", "p+r+a": "PRA", "player_points_rebounds_assists": "PRA",
    "p+r": "P+R", "pts+reb": "P+R", "player_points_rebounds": "P+R",
    "p+a": "P+A", "pts+ast": "P+A", "player_points_assists": "P+A",
    "r+a": "R+A", "reb+ast": "R+A", "player_rebounds_assists": "R+A",
    # NFL
    "player_pass_yds": "PASS_YDS", "pass_yds": "PASS_YDS", "passing_yards": "PASS_YDS",
    "player_rush_yds": "RUSH_YDS", "rush_yds": "RUSH_YDS", "rushing_yards": "RUSH_YDS",
    "player_rush_attempts": "RUSH_ATT", "rush_attempts": "RUSH_ATT", "carries": "RUSH_ATT",
    "player_reception_yds": "REC_YDS", "rec_yds": "REC_YDS", "receiving_yards": "REC_YDS",
    "player_receptions": "REC", "receptions": "REC", "rec": "REC",
}

AST_MARKETS = {"AST", "P+A", "R+A", "PRA"}
PTS_MARKETS = {"PTS", "P+A", "P+R", "PRA", "3PM"}
REB_MARKETS = {"REB", "P+R", "R+A", "PRA"}

NFL_REC_MARKETS = {"REC", "REC_YDS"}
NFL_RUSH_MARKETS = {"RUSH_YDS", "RUSH_ATT"}
NFL_PASS_MARKETS = {"PASS_YDS"}


def normalize_name(name: str) -> str:
    """Hyphen-safe normalization identical to scanner.py (fixes KAT/SGA/NAW/KCP)."""
    if not name:
        return ""
    nfkd = unicodedata.normalize("NFKD", name)
    s = "".join(c for c in nfkd if not unicodedata.combining(c))
    s = s.lower().replace(".", "").replace("'", "").replace("-", " ")
    s = re.sub(r"[^a-z0-9\s]", "", s)
    tokens = [t for t in s.split() if t]
    suffixes = {"jr", "sr", "ii", "iii", "iv", "v"}
    while len(tokens) > 2 and tokens[-1] in suffixes:
        tokens.pop()
    return " ".join(tokens)


def normalize_team(team_raw: str) -> str:
    if not team_raw:
        return ""
    key = re.sub(r"[^A-Z0-9\s]", "", str(team_raw).upper()).strip()
    return NBA_TEAM_ALIASES.get(key, key[:3])


def normalize_nfl_team(team_raw: str) -> str:
    if not team_raw:
        return ""
    key = re.sub(r"[^A-Z0-9\s]", "", str(team_raw).upper()).strip()
    return NFL_TEAM_ALIASES.get(key, key[:3])


def _parse_float(val: Any) -> float:
    try:
        return float(str(val).replace(",", "").strip())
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


def _classify_injury_status(status_text: str, comment_text: str = "") -> str:
    s = (status_text or "").strip().lower()
    c = (comment_text or "").strip().lower()
    out_phrases = ("ruled out", "will not play", "won't play", "will sit", "season-ending")

    if (
        any(k in s for k in ("out", "suspended", "inactive", "ineligible", "injured reserve"))
        or s in ("ir", "ofs", "susp")
        or any(p in c for p in out_phrases)
    ):
        return "HARD_OUT"
    if "doubtful" in s:
        return "DOUBTFUL"
    if "probable" in s or "probable" in c or "expected to play" in c or "available to play" in c:
        return "PROBABLE"
    if any(k in s for k in ("questionable", "day-to-day", "day to day", "gtd")) or s == "q":
        return "QUESTIONABLE"
    return "ACTIVE"


def _short_name(full_name: str) -> str:
    parts = (full_name or "").strip().split()
    if len(parts) >= 2:
        return f"{parts[0][0]}. {parts[-1]}"
    return full_name


class InjuryVacuumEngine:
    """Evaluates NBA & NFL teammate/opponent injury vacuums and Star Q-Watch gates."""

    def __init__(self, session: Optional[requests.Session] = None) -> None:
        self.session = session or requests.Session()
        self.session.headers.update(HEADERS)

        self.profiles_cache: Dict[str, Any] = _load_json(PROFILES_CACHE_PATH)
        self._dirty_profiles = False
        self._injuries_mem: Dict[str, List[Dict[str, Any]]] = {}
        self._injuries_ts: float = 0.0

        self.nfl_profiles_cache: Dict[str, Any] = _load_json(NFL_PROFILES_CACHE_PATH)
        self._dirty_nfl_profiles = False
        self._nfl_injuries_mem: Dict[str, List[Dict[str, Any]]] = {}
        self._nfl_injuries_ts: float = 0.0

    def save_caches(self) -> None:
        if self._dirty_profiles:
            _save_json(PROFILES_CACHE_PATH, self.profiles_cache)
            self._dirty_profiles = False
        if self._dirty_nfl_profiles:
            _save_json(NFL_PROFILES_CACHE_PATH, self.nfl_profiles_cache)
            self._dirty_nfl_profiles = False

    def _get(self, url: str, params: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        try:
            time.sleep(REQUEST_PAUSE_SECONDS)
            resp = self.session.get(url, params=params, timeout=15)
            if resp.status_code != 200:
                print(f"[InjuryVacuum] HTTP {resp.status_code} for {url} params={params}")
                return None
            return resp.json()
        except (requests.RequestException, ValueError) as exc:
            print(f"[InjuryVacuum] Error for {url}: {exc}")
            return None

    # ------------------------------------------------------------------
    # 1. NBA League Player Profiles (Cached 12h in SCANNER_CACHE_DIR)
    # ------------------------------------------------------------------
    def _ensure_team_profiles(self) -> Dict[str, List[Dict[str, Any]]]:
        now = time.time()
        cached_teams = self.profiles_cache.get("teams")
        if (
            cached_teams
            and len(cached_teams) >= 25
            and self.profiles_cache.get("norm_v") == 2
            and (now - self.profiles_cache.get("ts", 0) < PROFILES_TTL_SECONDS)
        ):
            return cached_teams

        url = "https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba/statistics/byathlete"
        teams: Dict[str, Dict[str, Dict[str, Any]]] = {}

        for page in range(1, 7):
            data = self._get(
                url,
                params={
                    "region": "us",
                    "lang": "en",
                    "contentorigin": "espn",
                    "isqualified": "false",
                    "seasontype": "2",
                    "limit": "100",
                    "page": str(page),
                    "sort": "general.avgMinutes:desc",
                },
            )
            if not data:
                break

            cat_keys_map: Dict[str, List[str]] = {}
            for cat in data.get("categories", []):
                cname = cat.get("name", "")
                names = cat.get("names") or cat.get("labels") or []
                cat_keys_map[cname] = [str(n) for n in names]

            athletes = data.get("athletes", [])
            if not athletes:
                break

            for entry in athletes:
                ath = entry.get("athlete", {})
                full_name = ath.get("displayName", "")
                if not full_name:
                    continue

                raw_team = ath.get("teamShortName") or ""
                if not raw_team and isinstance(ath.get("teams"), list) and ath["teams"]:
                    last_t = ath["teams"][-1]
                    raw_team = last_t.get("abbreviation") or last_t.get("shortDisplayName") or ""
                team_abbr = normalize_team(raw_team)
                if not team_abbr:
                    continue

                pos = ""
                if isinstance(ath.get("position"), dict):
                    pos = str(ath["position"].get("abbreviation", "")).upper()

                stat_map: Dict[str, float] = {}
                for ecat in entry.get("categories", []):
                    cname = ecat.get("name", "")
                    keys = cat_keys_map.get(cname, [])
                    vals = ecat.get("values") or ecat.get("totals") or []
                    for k, v in zip(keys, vals):
                        stat_map[k] = _parse_float(v)

                mpg = stat_map.get("avgMinutes", stat_map.get("MIN", 0.0))
                gp = stat_map.get("gamesPlayed", stat_map.get("GP", 0.0))
                pts = stat_map.get("avgPoints", stat_map.get("PTS", 0.0))
                reb = stat_map.get("avgRebounds", stat_map.get("REB", 0.0))
                ast = stat_map.get("avgAssists", stat_map.get("AST", 0.0))

                if mpg < 8.0 or gp < 2:
                    continue

                norm = normalize_name(full_name)
                teams.setdefault(team_abbr, {})[norm] = {
                    "name": full_name,
                    "norm": norm,
                    "pos": pos,
                    "gp": int(gp),
                    "mpg": round(mpg, 1),
                    "pts": round(pts, 1),
                    "reb": round(reb, 1),
                    "ast": round(ast, 1),
                }

            pag = data.get("pagination", {})
            if page >= int(pag.get("pages", page)):
                break

        if teams:
            formatted = {t: list(players.values()) for t, players in teams.items()}
            self.profiles_cache = {"ts": now, "norm_v": 2, "teams": formatted}
            self._dirty_profiles = True
            return formatted

        if cached_teams:
            for plist in cached_teams.values():
                for p in plist:
                    p["norm"] = normalize_name(p.get("name", ""))
        return cached_teams or {}

    # ------------------------------------------------------------------
    # 2. NFL League Skill-Player Profiles (Cached 12h in SCANNER_CACHE_DIR)
    # ------------------------------------------------------------------
    def _ensure_nfl_team_profiles(self) -> Dict[str, List[Dict[str, Any]]]:
        now = time.time()
        cached_teams = self.nfl_profiles_cache.get("teams")
        if (
            cached_teams
            and len(cached_teams) >= 25
            and self.nfl_profiles_cache.get("norm_v") == 2
            and (now - self.nfl_profiles_cache.get("ts", 0) < PROFILES_TTL_SECONDS)
        ):
            return cached_teams

        url = "https://site.web.api.espn.com/apis/common/v3/sports/football/nfl/statistics/byathlete"
        teams: Dict[str, Dict[str, Dict[str, Any]]] = {}

        # ESPN NFL v3 requires prefixed 'offense:*' categories (bare names return HTTP 400)
        queries = [
            ("offense:receiving", 3),
            ("offense:rushing", 2),
            ("offense:passing", 1),
        ]

        for cat_slug, max_pages in queries:
            for page in range(1, max_pages + 1):
                data = self._get(
                    url,
                    params={
                        "region": "us",
                        "lang": "en",
                        "contentorigin": "espn",
                        "isqualified": "false",
                        "seasontype": "2",
                        "category": cat_slug,
                        "limit": "100",
                        "page": str(page),
                    },
                )
                if not data:
                    break

                cat_keys_map: Dict[str, List[str]] = {}
                for cat in data.get("categories", []):
                    cname = cat.get("name", "")
                    names = cat.get("names") or cat.get("labels") or []
                    cat_keys_map[cname] = [str(n) for n in names]

                athletes = data.get("athletes", [])
                if not athletes:
                    break

                for entry in athletes:
                    ath = entry.get("athlete", {})
                    full_name = ath.get("displayName", "")
                    if not full_name:
                        continue

                    raw_team = ath.get("teamShortName") or ""
                    if not raw_team and isinstance(ath.get("teams"), list) and ath["teams"]:
                        last_t = ath["teams"][-1]
                        raw_team = last_t.get("abbreviation") or last_t.get("shortDisplayName") or ""
                    team_abbr = normalize_nfl_team(raw_team)
                    if not team_abbr:
                        continue

                    pos = ""
                    if isinstance(ath.get("position"), dict):
                        pos = str(ath["position"].get("abbreviation", "")).upper()

                    stat_map: Dict[str, float] = {}
                    for ecat in entry.get("categories", []):
                        cname = ecat.get("name", "")
                        keys = cat_keys_map.get(cname, [])
                        vals = ecat.get("values") or ecat.get("totals") or []
                        for k, v in zip(keys, vals):
                            stat_map[k] = _parse_float(v)

                    gp = max(1.0, stat_map.get("gamesPlayed", stat_map.get("GP", 0.0)))
                    rec_pg = stat_map.get("receptionsPerGame", stat_map.get("receptions", 0.0) / gp)
                    rec_ypg = stat_map.get("receivingYardsPerGame", stat_map.get("receivingYards", 0.0) / gp)
                    rush_att_pg = stat_map.get("rushingAttemptsPerGame", stat_map.get("rushingAttempts", 0.0) / gp)
                    rush_ypg = stat_map.get("rushingYardsPerGame", stat_map.get("rushingYards", 0.0) / gp)
                    pass_ypg = stat_map.get("passingYardsPerGame", stat_map.get("passingYards", 0.0) / gp)

                    norm = normalize_name(full_name)
                    existing = teams.setdefault(team_abbr, {}).get(norm, {
                        "name": full_name,
                        "norm": norm,
                        "pos": pos,
                        "gp": int(gp),
                        "rec_pg": 0.0,
                        "rec_ypg": 0.0,
                        "rush_att_pg": 0.0,
                        "rush_ypg": 0.0,
                        "pass_ypg": 0.0,
                    })
                    existing["pos"] = existing["pos"] or pos
                    existing["gp"] = max(existing["gp"], int(gp))
                    existing["rec_pg"] = round(max(existing["rec_pg"], rec_pg), 1)
                    existing["rec_ypg"] = round(max(existing["rec_ypg"], rec_ypg), 1)
                    existing["rush_att_pg"] = round(max(existing["rush_att_pg"], rush_att_pg), 1)
                    existing["rush_ypg"] = round(max(existing["rush_ypg"], rush_ypg), 1)
                    existing["pass_ypg"] = round(max(existing["pass_ypg"], pass_ypg), 1)
                    teams[team_abbr][norm] = existing

                pag = data.get("pagination", {})
                if page >= int(pag.get("pages", page)):
                    break

        if teams:
            formatted = {t: list(players.values()) for t, players in teams.items()}
            self.nfl_profiles_cache = {"ts": now, "norm_v": 2, "teams": formatted}
            self._dirty_nfl_profiles = True
            return formatted

        return cached_teams or {}

    # ------------------------------------------------------------------
    # 3. Live Injuries Fetchers (NBA & NFL, cached in-memory per run)
    # ------------------------------------------------------------------
    def _fetch_espn_league_injuries(self, url: str, norm_team_fn) -> Dict[str, List[Dict[str, Any]]]:
        data = self._get(url)
        if not data:
            return {}

        by_team: Dict[str, List[Dict[str, Any]]] = {}
        for team_block in data.get("injuries", []):
            block_team = norm_team_fn(team_block.get("displayName", ""))
            for item in team_block.get("injuries", []):
                ath = item.get("athlete", {})
                name = ath.get("displayName", "")
                if not name:
                    continue

                ath_team_raw = ""
                if isinstance(ath.get("team"), dict):
                    ath_team_raw = ath["team"].get("abbreviation") or ath["team"].get("displayName") or ""
                team_abbr = norm_team_fn(ath_team_raw) or block_team
                if not team_abbr:
                    continue

                status_str = item.get("status", "")
                details = item.get("details", {}) or {}
                fantasy_abbr = ""
                if isinstance(details.get("fantasyStatus"), dict):
                    fantasy_abbr = details["fantasyStatus"].get("abbreviation", "")
                comment = item.get("shortComment") or item.get("longComment") or ""

                severity = _classify_injury_status(status_str or fantasy_abbr, comment)
                if severity == "ACTIVE":
                    continue

                by_team.setdefault(team_abbr, []).append({
                    "name": name,
                    "norm": normalize_name(name),
                    "status": status_str or fantasy_abbr,
                    "severity": severity,
                })
        return by_team

    def fetch_live_injuries(self, force: bool = False) -> Dict[str, List[Dict[str, Any]]]:
        now = time.time()
        if not force and self._injuries_mem and (now - self._injuries_ts < INJURIES_TTL_SECONDS):
            return self._injuries_mem
        fetched = self._fetch_espn_league_injuries(
            "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/injuries",
            normalize_team,
        )
        if fetched:
            self._injuries_mem = fetched
            self._injuries_ts = now
        return self._injuries_mem

    def fetch_live_nfl_injuries(self, force: bool = False) -> Dict[str, List[Dict[str, Any]]]:
        now = time.time()
        if not force and self._nfl_injuries_mem and (now - self._nfl_injuries_ts < INJURIES_TTL_SECONDS):
            return self._nfl_injuries_mem
        fetched = self._fetch_espn_league_injuries(
            "https://site.api.espn.com/apis/site/v2/sports/football/nfl/injuries",
            normalize_nfl_team,
        )
        if fetched:
            self._nfl_injuries_mem = fetched
            self._nfl_injuries_ts = now
        return self._nfl_injuries_mem

    # ------------------------------------------------------------------
    # 4. NBA Team Vacuum + Next-Man-Up + Star Q-Watch Summary
    # ------------------------------------------------------------------
    def _team_out_summary(
        self,
        team_abbr: str,
        roster: List[Dict[str, Any]],
        injuries: List[Dict[str, Any]],
        exclude_norm: str = "",
    ) -> Dict[str, Any]:
        rotation = [p for p in roster if p["mpg"] >= 15.0] or roster

        ast_sorted = sorted(rotation, key=lambda x: x["ast"], reverse=True)
        pts_sorted = sorted(rotation, key=lambda x: x["pts"], reverse=True)
        reb_sorted = sorted(rotation, key=lambda x: x["reb"], reverse=True)

        top3_ast = {p["norm"] for p in ast_sorted[:3]}
        top1_ast = ast_sorted[0]["norm"] if ast_sorted else ""
        top2_pts = {p["norm"] for p in pts_sorted[:2]}
        top3_reb = {p["norm"] for p in reb_sorted[:3]}
        top1_reb_player = reb_sorted[0] if reb_sorted else None

        roster_by_norm = {p["norm"]: p for p in roster}
        out_players: List[Dict[str, Any]] = []
        out_norms: set[str] = set()
        q_stars_pts: List[Dict[str, Any]] = []
        q_stars_ast: List[Dict[str, Any]] = []
        q_stars_reb: List[Dict[str, Any]] = []

        missing_ast = missing_pts = missing_reb = 0.0
        top3_ast_out = top2_pts_out = top3_reb_out = 0
        top1_ast_out = top1_reb_out = False

        for inj in injuries:
            if inj["norm"] == exclude_norm:
                continue
            prof = roster_by_norm.get(inj["norm"])
            if not prof:
                continue

            if inj["severity"] in ("HARD_OUT", "DOUBTFUL"):
                weight = 1.0 if inj["severity"] == "HARD_OUT" else 0.75
                out_players.append(prof)
                out_norms.add(inj["norm"])
                missing_ast += prof["ast"] * weight
                missing_pts += prof["pts"] * weight
                missing_reb += prof["reb"] * weight

                if inj["norm"] in top3_ast:
                    top3_ast_out += 1
                if inj["norm"] == top1_ast:
                    top1_ast_out = True
                if inj["norm"] in top2_pts:
                    top2_pts_out += 1
                if inj["norm"] in top3_reb:
                    top3_reb_out += 1
                if top1_reb_player and inj["norm"] == top1_reb_player["norm"] and top1_reb_player["reb"] >= 7.5:
                    top1_reb_out = True

            elif inj["severity"] == "QUESTIONABLE":
                if inj["norm"] in top2_pts and prof["pts"] >= 20.0:
                    q_stars_pts.append(prof)
                if inj["norm"] in top3_ast and prof["ast"] >= 5.5:
                    q_stars_ast.append(prof)
                if top1_reb_player and inj["norm"] == top1_reb_player["norm"] and prof["reb"] >= 8.5:
                    q_stars_reb.append(prof)

        # Identify top 2 remaining active playmaking guards (Next-Man-Up beneficiaries)
        active_guards = [
            p for p in rotation
            if p["norm"] not in out_norms and p.get("pos", "").upper() in ("PG", "SG", "G")
        ]
        active_guards.sort(key=lambda x: (x["ast"], x["mpg"]), reverse=True)
        next_playmakers = {p["norm"] for p in active_guards[:2]}

        return {
            "team": team_abbr,
            "out_players": out_players,
            "missing_ast": round(missing_ast, 1),
            "missing_pts": round(missing_pts, 1),
            "missing_reb": round(missing_reb, 1),
            "top3_ast_out": top3_ast_out,
            "top1_ast_out": top1_ast_out,
            "top2_pts_out": top2_pts_out,
            "top3_reb_out": top3_reb_out,
            "top1_reb_out": top1_reb_out,
            "top1_reb_name": top1_reb_player["name"] if top1_reb_player else "",
            "q_stars_pts": q_stars_pts,
            "q_stars_ast": q_stars_ast,
            "q_stars_reb": q_stars_reb,
            "next_playmakers": next_playmakers,
        }

    # ------------------------------------------------------------------
    # 5. Main Router (NBA & NFL)
    # ------------------------------------------------------------------
    def evaluate_vacuum(
        self,
        sport: str,
        player_name: str,
        team: str,
        opponent: str,
        market: str,
        side: str,
        ev_pct: float,
        injuries_by_team: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ) -> Dict[str, Any]:
        sport_l = (sport or "").lower().strip()
        if sport_l == "nba":
            return self._evaluate_nba_vacuum(
                player_name, team, opponent, market, side, ev_pct, injuries_by_team
            )
        if sport_l == "nfl":
            return self._evaluate_nfl_vacuum(
                player_name, team, opponent, market, side, ev_pct, injuries_by_team
            )
        return {"available": False, "score_delta": 0, "gate": "PASS", "flags": [], "summary": "Vacuum: N/A"}

    def _evaluate_nba_vacuum(
        self,
        player_name: str,
        team: str,
        opponent: str,
        market: str,
        side: str,
        ev_pct: float,
        injuries_by_team: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ) -> Dict[str, Any]:
        stat_key = MARKET_ALIASES.get(market.lower().strip())
        if not stat_key:
            return {"available": False, "score_delta": 0, "gate": "PASS", "flags": [], "summary": "Vacuum: Unmapped stat"}

        team_abbr = normalize_team(team)
        opp_abbr = normalize_team(opponent)
        side_l = side.lower().strip()
        target_norm = normalize_name(player_name)

        profiles = self._ensure_team_profiles()
        injuries = injuries_by_team if injuries_by_team is not None else self.fetch_live_injuries()
        team_roster = profiles.get(team_abbr, [])
        opp_roster = profiles.get(opp_abbr, [])

        if not team_roster:
            return {"available": False, "score_delta": 0, "gate": "PASS", "flags": [], "summary": "Vacuum: No roster cache"}

        team_inj = injuries.get(team_abbr, [])
        opp_inj = injuries.get(opp_abbr, [])

        # Target player safety net
        for inj in team_inj:
            if inj["norm"] == target_norm:
                if inj["severity"] in ("HARD_OUT", "DOUBTFUL"):
                    return {
                        "available": True,
                        "score_delta": -50,
                        "gate": "HARD_VETO",
                        "flags": [f"Target {inj['status']}"],
                        "summary": f"⚠️ VETO: {player_name} is {inj['status']}",
                    }
                if inj["severity"] == "QUESTIONABLE" and side_l == "over":
                    return {
                        "available": True,
                        "score_delta": -15,
                        "gate": "DOWNGRADE_YELLOW",
                        "flags": [f"Target {inj['status']} on Over"],
                        "summary": f"⚠️ CAUTION: {player_name} is {inj['status']} (minutes risk on Over)",
                    }

        target_prof = next((p for p in team_roster if p["norm"] == target_norm), None)
        target_pos = (target_prof.get("pos", "") if target_prof else "").upper()
        target_mpg = target_prof.get("mpg", 22.0) if target_prof else 22.0
        target_rpg = target_prof.get("reb", 4.0) if target_prof else 4.0

        is_frontcourt = target_pos in ("C", "PF", "F") or target_rpg >= 4.5
        is_perimeter_guard = target_pos in ("PG", "SG", "G") and target_rpg < 4.0

        team_vac = self._team_out_summary(team_abbr, team_roster, team_inj, exclude_norm=target_norm)
        opp_vac = self._team_out_summary(opp_abbr, opp_roster, opp_inj) if opp_roster else None
        is_next_playmaker = target_norm in team_vac["next_playmakers"]

        score_delta = 0
        gate = "PASS"
        flags: List[str] = []

        def downgrade() -> None:
            nonlocal gate
            if gate == "PASS":
                gate = "DOWNGRADE_YELLOW"

        # 1. PLAYMAKER / ASSIST VACUUM + NEXT-MAN-UP + STAR Q-WATCH
        if stat_key in AST_MARKETS:
            ast_out_names = [_short_name(p["name"]) for p in sorted(team_vac["out_players"], key=lambda x: x["ast"], reverse=True) if p["ast"] >= 2.5][:3]
            who = " + ".join(ast_out_names) if ast_out_names else "key playmakers"
            role_tag = " [Next-Man-Up Guard]" if is_next_playmaker else ""

            if team_vac["top3_ast_out"] >= 2 or team_vac["missing_ast"] >= 9.0:
                if side_l == "under" and target_mpg >= 18.0 and target_pos != "C":
                    score_delta -= (30 if is_next_playmaker else 25)
                    if ev_pct < (8.5 if is_next_playmaker else 7.5):
                        downgrade()
                        flags.append(f"VETO: Playmaker Vacuum{role_tag} ({who} OUT, -{team_vac['missing_ast']} APG)")
                    else:
                        flags.append(f"Playmaker Vacuum{role_tag} ({who} OUT) — high EV override")
                elif side_l == "over" and target_pos != "C":
                    score_delta += (16 if is_next_playmaker else 10)
                    flags.append(f"Playmaker Vacuum Boost{role_tag} ({who} OUT, -{team_vac['missing_ast']} APG)")

            elif team_vac["top1_ast_out"] or team_vac["missing_ast"] >= 5.5:
                if side_l == "under" and target_mpg >= 18.0 and target_pos != "C":
                    score_delta -= (16 if is_next_playmaker else 12)
                    if ev_pct < (6.5 if is_next_playmaker else 5.5):
                        downgrade()
                        flags.append(f"Primary Creator OUT{role_tag} ({who})")
                elif side_l == "over" and target_pos != "C":
                    score_delta += (10 if is_next_playmaker else 5)
                    flags.append(f"Primary Creator OUT Boost{role_tag} ({who})")

            if team_vac["q_stars_ast"] and side_l == "under" and target_mpg >= 18.0 and target_pos != "C":
                q_lbl = ", ".join(f"{_short_name(p['name'])} ({p['ast']} APG)" for p in team_vac["q_stars_ast"][:2])
                score_delta -= (13 if is_next_playmaker else 10)
                if ev_pct < 6.5:
                    downgrade()
                flags.append(f"Q-Watch{role_tag}: {q_lbl} Questionable")

        # 2. SCORING / USAGE VACUUM + STAR Q-WATCH
        if stat_key in PTS_MARKETS:
            pts_out_names = [_short_name(p["name"]) for p in sorted(team_vac["out_players"], key=lambda x: x["pts"], reverse=True) if p["pts"] >= 12.0][:3]
            who = " + ".join(pts_out_names) if pts_out_names else "top scorers"

            if team_vac["top2_pts_out"] >= 2 or team_vac["missing_pts"] >= 38.0:
                if side_l == "under" and target_mpg >= 20.0:
                    score_delta -= 20
                    if ev_pct < 7.5:
                        downgrade()
                        flags.append(f"VETO: Scoring Vacuum ({who} OUT, -{team_vac['missing_pts']} PPG · needs 7.5%+ EV)")
                    else:
                        flags.append(f"Scoring Vacuum ({who} OUT) — high EV override")
                elif side_l == "over":
                    score_delta += 10
                    flags.append(f"Scoring Vacuum Boost ({who} OUT, -{team_vac['missing_pts']} PPG)")

            elif team_vac["top2_pts_out"] >= 1 and team_vac["missing_pts"] >= 22.0:
                if side_l == "under" and target_mpg >= 20.0:
                    score_delta -= 10
                    if ev_pct < 5.0:
                        downgrade()
                        flags.append(f"Usage Vacuum ({who} OUT · needs 5.0%+ EV)")
                elif side_l == "over":
                    score_delta += 5
                    flags.append(f"Usage Vacuum Boost ({who} OUT)")

            if team_vac["q_stars_pts"] and side_l == "under" and target_mpg >= 20.0:
                q_lbl = ", ".join(f"{_short_name(p['name'])} ({p['pts']} PPG)" for p in team_vac["q_stars_pts"][:2])
                score_delta -= 10
                if ev_pct < 6.5:
                    downgrade()
                flags.append(f"Q-Watch: {q_lbl} Questionable")

        # 3. TEAMMATE GLASS / REBOUND VACUUM + STAR Q-WATCH
        if stat_key in REB_MARKETS:
            reb_out_names = [_short_name(p["name"]) for p in sorted(team_vac["out_players"], key=lambda x: x["reb"], reverse=True) if p["reb"] >= 5.0][:2]
            who = " + ".join(reb_out_names) if reb_out_names else "frontcourt"

            if team_vac["top3_reb_out"] >= 2 or team_vac["missing_reb"] >= 14.0 or team_vac["top1_reb_out"]:
                if is_frontcourt:
                    if side_l == "under":
                        score_delta -= 22
                        if ev_pct < 7.5:
                            downgrade()
                            flags.append(f"VETO: Glass Vacuum ({who} OUT, -{team_vac['missing_reb']} RPG · needs 7.5%+ EV)")
                        else:
                            flags.append(f"Glass Vacuum ({who} OUT) — high EV override")
                    elif side_l == "over":
                        score_delta += 12
                        flags.append(f"Glass Vacuum Boost ({who} OUT, -{team_vac['missing_reb']} RPG)")
                elif is_perimeter_guard and side_l == "under":
                    flags.append(f"Frontcourt OUT ({who}) — low perimeter reb impact")

            if team_vac["q_stars_reb"] and is_frontcourt and side_l == "under":
                q_lbl = ", ".join(f"{_short_name(p['name'])} ({p['reb']} RPG)" for p in team_vac["q_stars_reb"][:1])
                score_delta -= 10
                if ev_pct < 6.5:
                    downgrade()
                flags.append(f"Q-Watch: {q_lbl} Questionable")

        # 4. OPPONENT STARTING BIG OUT
        if stat_key in REB_MARKETS and opp_vac and opp_vac["top1_reb_out"] and is_frontcourt:
            opp_big = _short_name(opp_vac["top1_reb_name"])
            if side_l == "over":
                score_delta += 10
                flags.append(f"Opp #1 Glass OUT ({opp_abbr}: {opp_big})")
            elif side_l == "under":
                score_delta -= 14
                if ev_pct < 6.0:
                    downgrade()
                    flags.append(f"Opp #1 Glass OUT ({opp_abbr}: {opp_big} · risky big Under)")

        summary = " · ".join(flags) if flags else "Vacuum: Clean (No role conflict)"

        return {
            "available": True,
            "score_delta": score_delta,
            "gate": gate,
            "flags": flags,
            "missing_team_ast": team_vac["missing_ast"],
            "missing_team_pts": team_vac["missing_pts"],
            "missing_team_reb": team_vac["missing_reb"],
            "summary": summary,
        }

    # ------------------------------------------------------------------
    # 6. NFL Target, Carry, & QB Vacuum Engine
    # ------------------------------------------------------------------
    def _evaluate_nfl_vacuum(
        self,
        player_name: str,
        team: str,
        opponent: str,
        market: str,
        side: str,
        ev_pct: float,
        injuries_by_team: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ) -> Dict[str, Any]:
        stat_key = MARKET_ALIASES.get(market.lower().strip())
        if not stat_key:
            return {"available": False, "score_delta": 0, "gate": "PASS", "flags": [], "summary": "NFL Vacuum: Unmapped stat"}

        team_abbr = normalize_nfl_team(team)
        side_l = side.lower().strip()
        target_norm = normalize_name(player_name)

        profiles = self._ensure_nfl_team_profiles()
        injuries = injuries_by_team if injuries_by_team is not None else self.fetch_live_nfl_injuries()
        roster = profiles.get(team_abbr, [])
        if not roster:
            return {"available": False, "score_delta": 0, "gate": "PASS", "flags": [], "summary": "NFL Vacuum: No roster cache"}

        team_inj = injuries.get(team_abbr, [])

        for inj in team_inj:
            if inj["norm"] == target_norm:
                if inj["severity"] in ("HARD_OUT", "DOUBTFUL"):
                    return {
                        "available": True,
                        "score_delta": -50,
                        "gate": "HARD_VETO",
                        "flags": [f"Target {inj['status']}"],
                        "summary": f"⚠️ VETO: {player_name} is {inj['status']}",
                    }
                if inj["severity"] == "QUESTIONABLE" and side_l == "over":
                    return {
                        "available": True,
                        "score_delta": -15,
                        "gate": "DOWNGRADE_YELLOW",
                        "flags": [f"Target {inj['status']} on Over"],
                        "summary": f"⚠️ CAUTION: {player_name} is {inj['status']} (snap risk on Over)",
                    }

        roster_by_norm = {p["norm"]: p for p in roster}
        top2_rec = {p["norm"] for p in sorted(roster, key=lambda x: x["rec_ypg"], reverse=True)[:2]}
        top1_rush = next((p["norm"] for p in sorted(roster, key=lambda x: x["rush_att_pg"], reverse=True)[:1]), "")
        qb1 = next((p["norm"] for p in sorted(roster, key=lambda x: x["pass_ypg"], reverse=True)[:1] if p["pass_ypg"] >= 160.0), "")

        out_rec: List[Dict[str, Any]] = []
        q_rec: List[Dict[str, Any]] = []
        out_rb1: Optional[Dict[str, Any]] = None
        q_rb1: Optional[Dict[str, Any]] = None
        qb1_out: Optional[Dict[str, Any]] = None

        for inj in team_inj:
            if inj["norm"] == target_norm:
                continue
            prof = roster_by_norm.get(inj["norm"])
            if not prof:
                continue

            if inj["severity"] in ("HARD_OUT", "DOUBTFUL"):
                if inj["norm"] in top2_rec and (prof["rec_pg"] >= 4.0 or prof["rec_ypg"] >= 55.0):
                    out_rec.append(prof)
                if inj["norm"] == top1_rush and (prof["rush_att_pg"] >= 10.0 or prof["rush_ypg"] >= 45.0):
                    out_rb1 = prof
                if inj["norm"] == qb1:
                    qb1_out = prof
            elif inj["severity"] == "QUESTIONABLE":
                if inj["norm"] in top2_rec and (prof["rec_pg"] >= 5.0 or prof["rec_ypg"] >= 65.0):
                    q_rec.append(prof)
                if inj["norm"] == top1_rush and (prof["rush_att_pg"] >= 12.0 or prof["rush_ypg"] >= 55.0):
                    q_rb1 = prof

        score_delta = 0
        gate = "PASS"
        flags: List[str] = []

        def downgrade() -> None:
            nonlocal gate
            if gate == "PASS":
                gate = "DOWNGRADE_YELLOW"

        if qb1_out and stat_key in NFL_REC_MARKETS:
            qb_lbl = _short_name(qb1_out["name"])
            if side_l == "over":
                score_delta -= 15
                if ev_pct < 7.0:
                    downgrade()
                flags.append(f"QB1 OUT ({qb_lbl} — backup QB drag)")
            elif side_l == "under":
                score_delta += 8
                flags.append(f"QB1 OUT ({qb_lbl} — Under boost)")

        if stat_key in NFL_REC_MARKETS:
            if out_rec:
                who = " + ".join(_short_name(p["name"]) for p in out_rec[:2])
                if side_l == "under":
                    score_delta -= 18
                    if ev_pct < 7.0:
                        downgrade()
                        flags.append(f"VETO: Target Vacuum ({who} OUT · needs 7.0%+ EV)")
                    else:
                        flags.append(f"Target Vacuum ({who} OUT) — high EV override")
                elif side_l == "over":
                    score_delta += 10
                    flags.append(f"Target Funnel Boost ({who} OUT)")
            if q_rec and side_l == "under":
                q_lbl = ", ".join(f"{_short_name(p['name'])} ({p['rec_pg']} rec/g)" for p in q_rec[:2])
                score_delta -= 10
                if ev_pct < 6.5:
                    downgrade()
                flags.append(f"Q-Watch: {q_lbl} Questionable")

        if stat_key in NFL_RUSH_MARKETS:
            if out_rb1:
                rb_lbl = _short_name(out_rb1["name"])
                if side_l == "under":
                    score_delta -= 20
                    if ev_pct < 7.5:
                        downgrade()
                        flags.append(f"VETO: Carry Vacuum (RB1 {rb_lbl} OUT · needs 7.5%+ EV)")
                elif side_l == "over":
                    score_delta += 12
                    flags.append(f"Carry Vacuum Boost (RB1 {rb_lbl} OUT)")
            elif q_rb1 and side_l == "under":
                rb_lbl = _short_name(q_rb1["name"])
                score_delta -= 10
                if ev_pct < 6.5:
                    downgrade()
                flags.append(f"Q-Watch: RB1 {rb_lbl} Questionable")

        if stat_key in NFL_PASS_MARKETS and out_rec:
            who = " + ".join(_short_name(p["name"]) for p in out_rec[:2])
            if side_l == "over":
                score_delta -= 12
                if ev_pct < 6.5:
                    downgrade()
                flags.append(f"Top Pass-Catcher OUT ({who})")
            elif side_l == "under":
                score_delta += 8
                flags.append(f"Pass-Catcher OUT Boost ({who})")

        summary = " · ".join(flags) if flags else "NFL Vacuum: Clean"
        return {
            "available": True,
            "score_delta": score_delta,
            "gate": gate,
            "flags": flags,
            "summary": summary,
        }
