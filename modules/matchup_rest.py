"""
modules/matchup_rest.py
Module 3 of Scanner V2.5: Stat-Specific NBA/NHL Matchups, Rest/B2B/Altitude, & NHL Goalie Gate
- Stat-specific NBA opponent defense ranks (PTS, REB, AST, 3PM, Opp FG%, & Opp Own FG%)
  via ESPN byteam JSON + embedded __espnfitt__ JSON + resilient HTML fallback
- NHL team Shots For / Shots Against per game via pre-encoded api.nhle.com Cayenne URL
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

STATS_SCHEMA_VERSION = 3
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
    """Unified hyphen-safe normalization identical to scanner.py & Patches 1-3."""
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
        return float(str(val).replace(",", "").replace("%", "").strip())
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


# ----------------------------------------------------------------------
# ESPN NBA Team Stat Extractors (byteam JSON + __espnfitt__ + HTML)
# ----------------------------------------------------------------------
def _extract_stat_bundle(stat_map: Dict[str, float]) -> Dict[str, float]:
    """Normalize ESPN stat names/labels into {'pts', 'fg_pct', 'tpm', 'reb', 'ast'}."""
    low = {k.lower().strip(): v for k, v in stat_map.items()}
    pts = low.get("avgpoints") or low.get("pts") or low.get("points") or 0.0
    fg_pct = low.get("fieldgoalpct") or low.get("fg%") or low.get("fgp") or 0.0
    tpm = (
        low.get("avgthreepointfieldgoalsmade")
        or low.get("threepointfieldgoalsmade")
        or low.get("3pm")
        or 0.0
    )
    reb = low.get("avgrebounds") or low.get("reb") or low.get("rebounds") or 0.0
    ast = low.get("avgassists") or low.get("ast") or low.get("assists") or 0.0
    return {
        "pts": round(pts, 1),
        "fg_pct": round(fg_pct, 1),
        "tpm": round(tpm, 1),
        "reb": round(reb, 1),
        "ast": round(ast, 1),
    }


def _parse_espn_byteam_json(data: Any) -> Dict[str, Dict[str, float]]:
    """Parse ESPN site.web.api.espn.com .../nba/statistics/byteam JSON payload."""
    if not isinstance(data, dict):
        return {}

    cat_names: Dict[str, List[str]] = {}
    cat_labels: Dict[str, List[str]] = {}
    for cat in data.get("categories") or []:
        cname = str(cat.get("name") or "").lower()
        cat_names[cname] = [str(n) for n in (cat.get("names") or [])]
        cat_labels[cname] = [str(lb) for lb in (cat.get("labels") or [])]

    entries = data.get("teams") or data.get("entries") or []
    out: Dict[str, Dict[str, float]] = {}

    for entry in entries:
        t_obj = entry.get("team") or entry
        raw_t = (
            t_obj.get("abbreviation")
            or t_obj.get("displayName")
            or t_obj.get("shortDisplayName")
            or ""
        )
        abbr = _lookup_nba_team_exact(raw_t)
        if not abbr:
            continue

        stat_map: Dict[str, float] = {}
        for ecat in entry.get("categories") or []:
            cname = str(ecat.get("name") or "").lower()
            vals = ecat.get("values") or ecat.get("totals") or []
            names = cat_names.get(cname, [])
            labels = cat_labels.get(cname, [])
            for idx, v in enumerate(vals):
                fv = _parse_float(v)
                if idx < len(names) and names[idx]:
                    stat_map[names[idx]] = fv
                if idx < len(labels) and labels[idx]:
                    stat_map[labels[idx]] = fv

        bundle = _extract_stat_bundle(stat_map)
        if bundle["pts"] > 0 or bundle["reb"] > 0 or bundle["ast"] > 0:
            out[abbr] = bundle

    return out


def _extract_espnfitt_json(html: str) -> Optional[Dict[str, Any]]:
    marker = re.search(r"window\[['\"]__espnfitt__['\"]\]\s*=\s*", html)
    if not marker:
        return None
    try:
        obj, _ = json.JSONDecoder().raw_decode(html, marker.end())
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def _parse_espnfitt_nba_stats(payload: Dict[str, Any]) -> Dict[str, Dict[str, float]]:
    """Walk ESPN's embedded __espnfitt__ JSON for the 30-team stats table."""
    best: Dict[str, Dict[str, float]] = {}

    def _walk(node: Any) -> None:
        nonlocal best
        if len(best) >= 28:
            return
        if isinstance(node, dict):
            rows = None
            for rk in ("teams", "teamStats", "rows", "entries"):
                cand = node.get(rk)
                if isinstance(cand, list) and 25 <= len(cand) <= 35:
                    rows = cand
                    break

            if rows is not None:
                col_keys: List[str] = []
                for hk in ("headers", "columns", "labels", "names", "stats"):
                    hcand = node.get(hk)
                    if isinstance(hcand, list) and hcand:
                        for h in hcand:
                            if isinstance(h, dict):
                                col_keys.append(str(h.get("name") or h.get("label") or h.get("displayName") or ""))
                            elif isinstance(h, str):
                                col_keys.append(h)
                        if any(k.upper() in ("PTS", "REB", "AST", "AVGPOINTS") for k in col_keys):
                            break
                        col_keys = []

                parsed: Dict[str, Dict[str, float]] = {}
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    t_obj = row.get("team") if isinstance(row.get("team"), dict) else row
                    abbr = ""
                    for tk in ("abbreviation", "displayName", "shortDisplayName", "name", "team"):
                        v = t_obj.get(tk) if isinstance(t_obj, dict) else None
                        if isinstance(v, str):
                            abbr = _lookup_nba_team_exact(v)
                            if abbr:
                                break
                    if not abbr:
                        continue

                    stat_map: Dict[str, float] = {}
                    raw_stats = row.get("stats") or row.get("values") or []
                    if isinstance(raw_stats, list):
                        if raw_stats and isinstance(raw_stats[0], dict):
                            for s in raw_stats:
                                val = _parse_float(s.get("value", s.get("displayValue")))
                                for sk in ("name", "label", "abbreviation"):
                                    if s.get(sk):
                                        stat_map[str(s[sk])] = val
                        elif col_keys and len(raw_stats) >= len(col_keys):
                            offset = len(raw_stats) - len(col_keys)
                            for i, ck in enumerate(col_keys):
                                if ck:
                                    stat_map[ck] = _parse_float(raw_stats[i + offset])
                    elif isinstance(raw_stats, dict):
                        for k, v in raw_stats.items():
                            stat_map[str(k)] = _parse_float(v)

                    bundle = _extract_stat_bundle(stat_map)
                    if bundle["reb"] > 0 or bundle["ast"] > 0 or bundle["fg_pct"] > 0:
                        parsed[abbr] = bundle

                if len(parsed) > len(best):
                    best = parsed

            for v in node.values():
                _walk(v)
        elif isinstance(node, list):
            for item in node:
                _walk(item)

    _walk(payload)
    return best


class _SimpleTableParser(HTMLParser):
    """Lightweight stdlib HTML table extractor (captures text + img alt / anchor title)."""

    def __init__(self) -> None:
        super().__init__()
        self.tables: List[List[List[List[str]]]] = []
        self._table: Optional[List[List[List[str]]]] = None
        self._row: Optional[List[List[str]]] = None
        self._cell: Optional[List[str]] = None

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        t = tag.lower()
        if t == "table":
            self._table = []
        elif t == "tr" and self._table is not None:
            self._row = []
        elif t in ("td", "th") and self._row is not None:
            self._cell = []
        elif self._cell is not None and t in ("img", "a"):
            for k, v in attrs:
                if k in ("alt", "title") and v and v.strip():
                    self._cell.append(v.strip())

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append([p for p in self._cell if p])
            self._cell = None
        elif t == "tr" and self._row is not None and self._table is not None:
            if self._row:
                self._table.append(self._row)
            self._row = None
        elif t == "table" and self._table is not None:
            if self._table:
                self.tables.append(self._table)
            self._table = None

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            s = data.strip()
            if s:
                self._cell.append(s)


def _extract_team_from_cells(row: List[List[str]]) -> str:
    for cell_parts in row:
        for part in cell_parts:
            abbr = _lookup_nba_team_exact(part)
            if abbr:
                return abbr
        joined = " ".join(cell_parts)
        abbr = _lookup_nba_team_exact(joined)
        if abbr:
            return abbr
        m = re.sub(r"[A-Z]{2,4}$", "", joined).strip()
        if m and m != joined:
            abbr = _lookup_nba_team_exact(m)
            if abbr:
                return abbr
    return ""


def _parse_espn_nba_stat_page(html: str) -> Dict[str, Dict[str, float]]:
    """Extract 30-team stats from ESPN page via __espnfitt__ JSON first, then HTML tables."""
    fitt = _extract_espnfitt_json(html)
    if fitt:
        fitt_parsed = _parse_espnfitt_nba_stats(fitt)
        if len(fitt_parsed) >= 25:
            return fitt_parsed

    parser = _SimpleTableParser()
    try:
        parser.feed(html)
    except Exception:
        return {}

    team_rows: List[str] = []
    stat_headers: List[str] = []
    stat_rows: List[List[str]] = []
    combined_out: Dict[str, Dict[str, float]] = {}

    for tbl in parser.tables:
        hdr_idx = -1
        headers: List[str] = []
        for idx, row in enumerate(tbl[:5]):
            flat = [c[-1].strip().upper() if c else "" for c in row]
            if ("PTS" in flat and ("REB" in flat or "AST" in flat or "FG%" in flat)) or (
                "REB" in flat and "AST" in flat
            ):
                hdr_idx = idx
                headers = flat
                break

        if hdr_idx != -1:
            data_rows = tbl[hdr_idx + 1:]
            sample_teams = [_extract_team_from_cells(r) for r in data_rows[:5]]
            if sum(1 for t in sample_teams if t) >= 3:
                for r in data_rows:
                    abbr = _extract_team_from_cells(r)
                    if not abbr:
                        continue
                    vals = [c[-1].strip() if c else "" for c in r]
                    offset = len(vals) - len(headers)
                    row_map = {
                        headers[i]: _parse_float(vals[i + offset])
                        for i in range(len(headers))
                        if 0 <= i + offset < len(vals)
                    }
                    combined_out[abbr] = _extract_stat_bundle(row_map)
                if len(combined_out) >= 25:
                    return combined_out
            else:
                stat_headers = headers
                stat_rows = [[c[-1].strip() if c else "" for c in r] for r in data_rows]
        else:
            found_teams = [t for r in tbl if (t := _extract_team_from_cells(r))]
            if len(found_teams) >= 25:
                team_rows = found_teams

    if len(team_rows) >= 25 and stat_headers and len(stat_rows) >= len(team_rows):
        out: Dict[str, Dict[str, float]] = {}
        for abbr, vals in zip(team_rows, stat_rows):
            row_map = {
                stat_headers[i]: _parse_float(vals[i])
                for i in range(min(len(stat_headers), len(vals)))
            }
            out[abbr] = _extract_stat_bundle(row_map)
        return out

    return combined_out


def _stats_are_distinct(a: Dict[str, Dict[str, float]], b: Dict[str, Dict[str, float]]) -> bool:
    """Guard against an opponent endpoint silently returning identical own-team numbers."""
    shared = list(set(a.keys()) & set(b.keys()))[:5]
    if not shared:
        return True
    diffs = sum(
        1
        for t in shared
        if abs(a[t].get("pts", 0) - b[t].get("pts", 0)) > 0.2
        or abs(a[t].get("reb", 0) - b[t].get("reb", 0)) > 0.2
    )
    return diffs >= 2


class MatchupRestEngine:
    """Evaluates stat-specific NBA/NHL matchups, rest/altitude, and NHL goalie gates."""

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
    # 2. NBA Stat-Specific Team Defense & Shooting Ranks (12h cache)
    # ------------------------------------------------------------------
    def _ensure_nba_team_ranks(self) -> Dict[str, Dict[str, Any]]:
        now = time.time()
        bucket = self.cache.get("nba_ranks", {})
        if (
            bucket.get("teams")
            and bucket.get("schema_v") == STATS_SCHEMA_VERSION
            and (now - bucket.get("ts", 0) < STANDINGS_TTL_SECONDS)
        ):
            return bucket["teams"]

        today_et = datetime.now(ET_TZ).date()
        nba_season = str(today_et.year + 1 if today_et.month >= 9 else today_et.year)

        # 1. Baseline from ESPN Standings JSON (guaranteed PPG & Opp PPG)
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

        # 2. Pure JSON: ESPN byteam endpoint for own-team shooting/stats
        byteam_url = "https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba/statistics/byteam"
        own_json = self._get_json(
            byteam_url,
            params={
                "region": "us", "lang": "en", "contentorigin": "espn",
                "season": nba_season, "seasontype": "2", "limit": "50",
            },
        )
        own_parsed = _parse_espn_byteam_json(own_json)

        # 3. Try pure JSON opponent view first (only accept if genuinely distinct from own stats)
        opp_parsed: Dict[str, Dict[str, float]] = {}
        opp_json = self._get_json(
            byteam_url,
            params={
                "region": "us", "lang": "en", "contentorigin": "espn",
                "season": nba_season, "seasontype": "2", "view": "opponent", "limit": "50",
            },
        )
        cand_opp = _parse_espn_byteam_json(opp_json)
        if len(cand_opp) >= 25 and _stats_are_distinct(cand_opp, own_parsed):
            opp_parsed = cand_opp

        # 4. Fallback to ESPN opponent stats page (__espnfitt__ JSON -> HTML tables)
        if len(opp_parsed) < 25:
            opp_html = self._get_text("https://www.espn.com/nba/stats/team/_/view/opponent")
            if opp_html:
                opp_parsed = _parse_espn_nba_stat_page(opp_html)

        if len(own_parsed) < 25:
            own_html = self._get_text("https://www.espn.com/nba/stats/team")
            if own_html:
                own_parsed = _parse_espn_nba_stat_page(own_html)

        print(f"[MatchupRest] NBA stats loaded: standings={len(raw_teams)}, own={len(own_parsed)}, opp={len(opp_parsed)}")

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
                "opp_reb": op.get("reb", 0.0),
                "opp_ast": op.get("ast", 0.0),
                "team_fg_pct": ow.get("fg_pct", 0.0),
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
        """Pull NHL Shots For/G and Shots Against/G using pre-encoded Cayenne URL."""
        now = time.time()
        bucket = self.cache.get("nhl_team_stats", {})
        if (
            bucket.get("teams")
            and bucket.get("schema_v") == STATS_SCHEMA_VERSION
            and (now - bucket.get("ts", 0) < STANDINGS_TTL_SECONDS)
        ):
            return bucket["teams"]

        season_id = f"{gdate.year}{gdate.year + 1}" if gdate.month >= 9 else f"{gdate.year - 1}{gdate.year}"
        url = (
            "https://api.nhle.com/stats/rest/en/team/summary"
            f"?cayenneExp=seasonId={season_id}%20and%20gameTypeId=2&limit=50"
        )
        data = self._get_json(url)
        rows = data.get("data", []) if isinstance(data, dict) else []
        print(f"[MatchupRest] NHL team summary rows={len(rows)} for season={season_id}")
        if not rows:
            return bucket.get("teams", {})

        teams: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            t_name = row.get("teamFullName") or ""
            abbr = normalize_nhl_team(t_name)
            if not abbr:
                continue
            sf = _parse_float(row.get("shotsForPerGame"))
            sa = _parse_float(row.get("shotsAgainstPerGame"))
            ga = _parse_float(row.get("goalsAgainstPerGame"))
            if sf > 0 and sa > 0:
                teams[abbr] = {
                    "sf_pg": round(sf, 1),
                    "sa_pg": round(sa, 1),
                    "ga_pg": round(ga, 2),
                }

        if len(teams) >= 25:
            sf_order = sorted(teams.keys(), key=lambda t: teams[t]["sf_pg"], reverse=True)
            sa_order = sorted(teams.keys(), key=lambda t: teams[t]["sa_pg"], reverse=True)
            for t in teams:
                teams[t]["sf_rank"] = sf_order.index(t) + 1
                teams[t]["sa_rank"] = sa_order.index(t) + 1

            self.cache["nhl_team_stats"] = {
                "ts": now,
                "schema_v": STATS_SCHEMA_VERSION,
                "season_id": season_id,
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
    ) -> Dict[str, Any]:
        sport_l = (sport or "").lower().strip()
        side_l = (side or "").lower().strip()
        mkt_l = (market or "").lower().strip()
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

        opp = ranks.get(opp_abbr) or {}
        stat_key = NBA_MARKET_TO_STAT.get(mkt_l, "")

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

        rest_label = "B2B" if rest["is_b2b"] else f"{rest['days_rest']}d rest"
        detail = " · ".join(flags) if flags else f"Rest: {rest_label} · Neutral matchup"
        summary = detail if any(k in detail for k in ("B2B", "3-in-4", "Rest:")) else f"Rest: {rest_label} · {detail}"

        return {
            "available": True,
            "days_rest": rest["days_rest"],
            "is_b2b": rest["is_b2b"],
            "is_3in4": rest["is_3in4"],
            "is_altitude_road": is_altitude_road,
            "opp_def_rank": opp.get("def_rank"),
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
