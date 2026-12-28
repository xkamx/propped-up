"""
modules/gamelogs.py
Module 1 of Scanner V2.9: Deep Opportunity & Floor Engine (NBA, NFL, NHL)
- V2.9 Fixes & Tuning:
  * First-name nickname/alias resolver + unambiguous (last_name, team) fallback (fixes Nicolas/Nic Claxton)
  * Tightened NFL Receptions Over target floor (1.30x line), <=2.5 low-snap/vol gate,
    L2 target-surge warning on short-aDOT Rec Unders, & sharper aDOT asymmetry
  * Tightened NBA Under weights: severe adverse-median penalty (-8), lowered TS% role-player
    volume floor (30 L10 / 12 L3 TSA), +18% Under shot-volume trigger, & <=2.5 thin-hook cushion
Zero API keys and zero extra pip dependencies. Persists caches inside SCANNER_CACHE_DIR (default: state).
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import statistics
import time
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import requests

CACHE_DIR = Path(os.getenv("SCANNER_CACHE_DIR", "state"))
GAMELOGS_CACHE_PATH = CACHE_DIR / "gamelogs_cache.json"
ID_MAP_CACHE_PATH = CACHE_DIR / "player_id_map_cache.json"
NFLVERSE_CACHE_PATH = CACHE_DIR / "nflverse_cache.json"

SCHEMA_VERSION = 5
LOG_TTL_SECONDS = 6 * 3600
ID_MAP_TTL_SECONDS = 24 * 3600
NFLVERSE_TTL_SECONDS = 6 * 3600
REQUEST_PAUSE_SECONDS = 0.25
ET_TZ = ZoneInfo("America/New_York")

NFLVERSE_STATS_URL = (
    "https://github.com/nflverse/nflverse-data/releases/download/"
    "stats_player/stats_player_week_{season}.csv"
)
NFLVERSE_SNAPS_URL = (
    "https://github.com/nflverse/nflverse-data/releases/download/"
    "snap_counts/snap_counts_{season}.csv"
)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; PropScannerV29/2.9)",
    "Accept": "application/json,text/csv;q=0.9,*/*;q=0.8",
}

# Bidirectional first-name nickname/canonical aliases across PropLine, ESPN, nflverse, & NHL
FIRST_NAME_ALIAS_GROUPS: Tuple[Tuple[str, ...], ...] = (
    ("nicolas", "nic", "nicholas", "nick"),
    ("cameron", "cam"),
    ("herbert", "herb"),
    ("alexandre", "alexander", "alex"),
    ("robert", "rob", "bobby"),
    ("mohamed", "mohammed", "mo"),
    ("christopher", "chris"),
    ("kenneth", "kenny", "ken"),
    ("timothy", "tim"),
    ("michael", "mike"),
    ("william", "will", "billy"),
    ("anthony", "tony"),
    ("benjamin", "ben"),
    ("daniel", "dan", "danny"),
    ("joshua", "josh"),
    ("matthew", "matt"),
    ("nathan", "nate"),
    ("patrick", "pat"),
    ("samuel", "sam"),
    ("thomas", "tom", "tommy"),
    ("zachary", "zach", "zack"),
    ("jonathan", "jon", "johnny"),
    ("gabriel", "gabe"),
    ("gregory", "greg"),
    ("joseph", "joe", "joey"),
    ("marquis", "marquise"),
    ("kenyon", "kj"),
    ("pj", "p j"),
    ("cj", "c j"),
    ("rj", "r j"),
    ("tj", "t j"),
    ("aj", "a j"),
    ("jj", "j j"),
    ("dj", "d j"),
    ("og", "o g"),
    ("jt", "j t"),
    ("kj", "k j"),
    ("gg", "g g"),
)

_FIRST_NAME_MAP: Dict[str, List[str]] = {}
for _grp in FIRST_NAME_ALIAS_GROUPS:
    for _tok in _grp:
        _FIRST_NAME_MAP[_tok] = [t for t in _grp if t != _tok]

NBA_MARKETS: Dict[str, str] = {
    "points": "PTS", "pts": "PTS", "player_points": "PTS",
    "rebounds": "REB", "reb": "REB", "player_rebounds": "REB",
    "assists": "AST", "ast": "AST", "player_assists": "AST",
    "threes": "3PM", "3pm": "3PM", "3pt": "3PM", "player_threes": "3PM",
    "pra": "PRA", "pts+reb+ast": "PRA", "p+r+a": "PRA", "player_points_rebounds_assists": "PRA",
    "p+r": "P+R", "pts+reb": "P+R", "player_points_rebounds": "P+R",
    "p+a": "P+A", "pts+ast": "P+A", "player_points_assists": "P+A",
    "r+a": "R+A", "reb+ast": "R+A", "player_rebounds_assists": "R+A",
}

NHL_MARKETS: Dict[str, str] = {
    "sog": "SOG", "shots": "SOG", "shots_on_goal": "SOG", "player_shots_on_goal": "SOG",
    "saves": "SAVES", "goalie_saves": "SAVES", "player_total_saves": "SAVES",
}

NFL_MARKETS: Dict[str, str] = {
    "player_pass_yds": "PASS_YDS", "pass_yds": "PASS_YDS", "passing_yards": "PASS_YDS",
    "player_rush_yds": "RUSH_YDS", "rush_yds": "RUSH_YDS", "rushing_yards": "RUSH_YDS",
    "player_rush_attempts": "RUSH_ATT", "rush_attempts": "RUSH_ATT", "carries": "RUSH_ATT",
    "player_reception_yds": "REC_YDS", "rec_yds": "REC_YDS", "receiving_yards": "REC_YDS",
    "player_receptions": "REC", "receptions": "REC", "rec": "REC",
}

TEAM_ABBR_FIXES: Dict[str, Dict[str, str]] = {
    "nba": {
        "GS": "GSW", "NO": "NOP", "NY": "NYK", "SA": "SAS",
        "WSH": "WAS", "BRK": "BKN", "CHO": "CHA", "UTAH": "UTA",
    },
    "nfl": {
        "GNB": "GB", "KAN": "KC", "LVR": "LV", "NWE": "NE",
        "NOR": "NO", "SFO": "SF", "TAM": "TB", "JAC": "JAX",
        "WSH": "WAS", "LA": "LAR",
    },
    "nhl": {
        "LA": "LAK", "NJ": "NJD", "SJ": "SJS", "TB": "TBL", "WAS": "WSH",
    },
}


def normalize_name(name: str) -> str:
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


def name_variants(name: str) -> List[str]:
    """Return normalized name plus canonical nickname/initial variants."""
    base = normalize_name(name)
    if not base:
        return []
    out: List[str] = [base]
    tokens = base.split()
    if len(tokens) >= 2:
        first, rest = tokens[0], " ".join(tokens[1:])
        for alt in _FIRST_NAME_MAP.get(first, []):
            cand = f"{alt} {rest}"
            if cand not in out:
                out.append(cand)
        # Handle two-letter initial split (e.g., "p j washington" <-> "pj washington")
        if len(tokens) >= 3 and len(tokens[0]) == 1 and len(tokens[1]) == 1:
            joined = f"{tokens[0]}{tokens[1]} {' '.join(tokens[2:])}"
            if joined not in out:
                out.append(joined)
        elif len(first) == 2 and first.isalpha():
            split_init = f"{first[0]} {first[1]} {rest}"
            if split_init not in out:
                out.append(split_init)
    return out


def _normalize_team_abbr(raw: Any, sport: str) -> str:
    if not raw:
        return ""
    s = re.sub(r"[^A-Z0-9]", "", str(raw).upper()).strip()
    if not s:
        return ""
    fixes = TEAM_ABBR_FIXES.get(sport.lower(), {})
    return fixes.get(s, s[:3])


def _current_nfl_season() -> int:
    now = datetime.now(ET_TZ)
    return now.year - 1 if now.month <= 2 else now.year


def _parse_float(
    val: Any,
    take_first_if_dash: bool = False,
    take_second_if_dash: bool = False,
) -> float:
    if val is None:
        return 0.0
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).replace(",", "").strip()
    if not s or s in ("--", "-", "N/A", "NA", "nan"):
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


def _parse_minutes(val: Any) -> float:
    if val is None:
        return 0.0
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip()
    if not s or s in ("--", "-"):
        return 0.0
    if ":" in s:
        parts = s.split(":")
        try:
            return float(parts[0]) + float(parts[1]) / 60.0
        except (ValueError, IndexError):
            return 0.0
    return _parse_float(s)


def _to_pct(val: float) -> float:
    if val <= 0.0:
        return 0.0
    return round(val * 100.0, 1) if val <= 1.0 else round(val, 1)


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


class GameLogEngine:
    """Evaluates deep opportunity, floor, skew, and volume/regression shifts across NBA/NFL/NHL."""

    def __init__(self, session: Optional[requests.Session] = None) -> None:
        self.session = session or requests.Session()
        self.session.headers.update(HEADERS)

        raw_logs = _load_json(GAMELOGS_CACHE_PATH)
        if raw_logs.get("schema_v") != SCHEMA_VERSION:
            self.logs_cache: Dict[str, Any] = {"schema_v": SCHEMA_VERSION, "players": {}}
            self._dirty_logs = True
        else:
            self.logs_cache = raw_logs
            self.logs_cache.setdefault("players", {})
            self._dirty_logs = False

        raw_ids = _load_json(ID_MAP_CACHE_PATH)
        if raw_ids.get("schema_v") != SCHEMA_VERSION:
            self.id_cache: Dict[str, Any] = {
                "schema_v": SCHEMA_VERSION,
                "nba": {},
                "nfl": {},
                "nhl": {},
                "nba_last_team": {},
                "nfl_last_team": {},
                "ts": {},
            }
            self._dirty_ids = True
        else:
            self.id_cache = raw_ids
            for k in ("nba", "nfl", "nhl", "nba_last_team", "nfl_last_team", "ts"):
                self.id_cache.setdefault(k, {})
            self._dirty_ids = False

        raw_nv = _load_json(NFLVERSE_CACHE_PATH)
        if raw_nv.get("schema_v") != SCHEMA_VERSION:
            self.nflverse_cache: Dict[str, Any] = {
                "schema_v": SCHEMA_VERSION, "season": 0, "ts": 0, "players": {},
            }
            self._dirty_nflverse = False
        else:
            self.nflverse_cache = raw_nv
            self.nflverse_cache.setdefault("players", {})
            self._dirty_nflverse = False
        self._nflverse_attempted = False

    def save_caches(self) -> None:
        if self._dirty_logs:
            now = time.time()
            players = self.logs_cache.get("players", {})
            for k in list(players.keys()):
                if now - players[k].get("ts", 0) > 24 * 3600:
                    del players[k]
            _save_json(GAMELOGS_CACHE_PATH, self.logs_cache)
            self._dirty_logs = False

        if self._dirty_ids:
            _save_json(ID_MAP_CACHE_PATH, self.id_cache)
            self._dirty_ids = False

        if self._dirty_nflverse:
            _save_json(NFLVERSE_CACHE_PATH, self.nflverse_cache)
            self._dirty_nflverse = False

    def _get_json(self, url: str, params: Optional[Dict[str, Any]] = None) -> Optional[Any]:
        try:
            time.sleep(REQUEST_PAUSE_SECONDS)
            resp = self.session.get(url, params=params, timeout=14)
            if resp.status_code != 200:
                print(f"[GameLogs] HTTP {resp.status_code} for {url} params={params}")
                return None
            return resp.json()
        except (requests.RequestException, ValueError) as exc:
            print(f"[GameLogs] Error for {url}: {exc}")
            return None

    # ------------------------------------------------------------------
    # NFLVERSE WEEKLY PLAYER STATS + SNAP COUNTS (ZERO API KEYS)
    # ------------------------------------------------------------------
    def _ensure_nflverse_data(self) -> Dict[str, List[Dict[str, Any]]]:
        season = _current_nfl_season()
        now = time.time()
        cached_players = self.nflverse_cache.get("players") or {}
        if (
            cached_players
            and self.nflverse_cache.get("season") == season
            and (now - float(self.nflverse_cache.get("ts", 0)) < NFLVERSE_TTL_SECONDS)
        ):
            return cached_players

        if self._nflverse_attempted:
            return cached_players
        self._nflverse_attempted = True

        stats_url = NFLVERSE_STATS_URL.format(season=season)
        snaps_url = NFLVERSE_SNAPS_URL.format(season=season)

        try:
            resp = self.session.get(stats_url, timeout=25)
            if resp.status_code != 200:
                print(f"[GameLogs] nflverse stats HTTP {resp.status_code} ({stats_url})")
                return cached_players
            stats_text = resp.text
        except requests.RequestException as exc:
            print(f"[GameLogs] nflverse stats fetch failed: {exc}")
            return cached_players

        snaps_map: Dict[Tuple[str, int], float] = {}
        try:
            s_resp = self.session.get(snaps_url, timeout=25)
            if s_resp.status_code == 200:
                for row in csv.DictReader(io.StringIO(s_resp.text)):
                    p_raw = row.get("player") or row.get("player_display_name") or ""
                    p_norm = normalize_name(p_raw)
                    wk = int(_parse_float(row.get("week")))
                    off_pct = _to_pct(_parse_float(row.get("offense_pct")))
                    if p_norm and wk > 0 and off_pct > 0.0:
                        snaps_map[(p_norm, wk)] = off_pct
                print(f"[GameLogs] nflverse snaps loaded: {len(snaps_map)} player-weeks ({season}).")
            else:
                print(f"[GameLogs] nflverse snaps HTTP {s_resp.status_code} (continuing without snaps)")
        except requests.RequestException as exc:
            print(f"[GameLogs] nflverse snaps fetch failed: {exc}")

        players_map: Dict[str, List[Dict[str, Any]]] = {}
        for row in csv.DictReader(io.StringIO(stats_text)):
            stype = str(row.get("season_type") or "REG").strip().upper()
            if stype not in ("REG", "POST", ""):
                continue

            full_name = (
                row.get("player_display_name")
                or row.get("player_name")
                or row.get("player")
                or ""
            ).strip()
            p_norm = normalize_name(full_name)
            wk = int(_parse_float(row.get("week")))
            if not p_norm or wk <= 0:
                continue

            tgt = _parse_float(row.get("targets"))
            rec = _parse_float(row.get("receptions"))
            rec_yds = _parse_float(row.get("receiving_yards"))
            air_yds = _parse_float(row.get("receiving_air_yards"))
            rush_att = _parse_float(row.get("carries") if "carries" in row else row.get("rushing_attempts"))
            rush_yds = _parse_float(row.get("rushing_yards"))
            pass_yds = _parse_float(row.get("passing_yards"))

            if tgt <= 0 and rec <= 0 and rush_att <= 0 and pass_yds <= 0:
                continue

            team_abbr = _normalize_team_abbr(row.get("team") or row.get("recent_team") or "", "nfl")
            tgt_sh = _to_pct(_parse_float(row.get("target_share")))
            ay_sh = _to_pct(_parse_float(row.get("air_yards_share")))
            wopr = round(_parse_float(row.get("wopr")), 2)

            snap_pct = 0.0
            for v_name in name_variants(full_name):
                if (v_name, wk) in snaps_map:
                    snap_pct = snaps_map[(v_name, wk)]
                    break

            entry = {
                "week": wk,
                "date": f"{season}-W{wk:02d}",
                "team": team_abbr,
                "is_home": None,
                "min": snap_pct,
                "snap_pct": snap_pct,
                "REC_TGT": tgt,
                "REC": rec,
                "REC_YDS": rec_yds,
                "air_yds": round(air_yds, 1),
                "tgt_sh": tgt_sh,
                "ay_sh": ay_sh,
                "wopr": wopr,
                "RUSH_ATT": rush_att,
                "RUSH_YDS": rush_yds,
                "PASS_YDS": pass_yds,
                "src": "nflverse",
            }
            players_map.setdefault(p_norm, []).append(entry)

        if players_map:
            for p_norm, glist in players_map.items():
                glist.sort(key=lambda x: x["week"], reverse=True)
                players_map[p_norm] = glist[:16]
            self.nflverse_cache = {
                "schema_v": SCHEMA_VERSION,
                "season": season,
                "ts": now,
                "players": players_map,
            }
            self._dirty_nflverse = True
            print(f"[GameLogs] nflverse cached {len(players_map)} NFL players ({season}).")
            return players_map

        return cached_players

    # ------------------------------------------------------------------
    # PLAYER ID RESOLVERS (ESPN NBA/NFL & NHL) WITH ALIAS + TEAM FALLBACK
    # ------------------------------------------------------------------
    def _extract_athlete_team(self, ath: Dict[str, Any], sport: str) -> str:
        raw = ath.get("teamShortName") or ""
        if not raw and isinstance(ath.get("teams"), list) and ath["teams"]:
            last_t = ath["teams"][-1]
            if isinstance(last_t, dict):
                raw = last_t.get("abbreviation") or last_t.get("shortDisplayName") or ""
        if not raw and isinstance(ath.get("team"), dict):
            raw = ath["team"].get("abbreviation") or ath["team"].get("shortDisplayName") or ""
        return _normalize_team_abbr(raw, sport)

    def _ensure_espn_nba_ids(self) -> Tuple[Dict[str, str], Dict[str, List[str]]]:
        now = time.time()
        ts = float(self.id_cache.get("ts", {}).get("nba", 0))
        existing = self.id_cache.get("nba", {})
        existing_lt = self.id_cache.get("nba_last_team", {})
        if existing and len(existing) >= 200 and existing_lt and (now - ts < ID_MAP_TTL_SECONDS):
            return existing, existing_lt

        url = "https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba/statistics/byathlete"
        found: Dict[str, str] = dict(existing)
        by_lt: Dict[str, List[str]] = {}
        for page in range(1, 7):
            data = self._get_json(
                url,
                params={
                    "region": "us", "lang": "en", "contentorigin": "espn",
                    "isqualified": "false", "seasontype": "2",
                    "limit": "100", "page": str(page), "sort": "general.avgMinutes:desc",
                },
            )
            if not isinstance(data, dict):
                break
            athletes = data.get("athletes", [])
            if not athletes:
                break
            for entry in athletes:
                ath = entry.get("athlete") or {}
                pid = str(ath.get("id") or "").strip()
                name = ath.get("displayName") or ""
                if not pid or not name:
                    continue
                p_norm = normalize_name(name)
                found[p_norm] = pid
                t_abbr = self._extract_athlete_team(ath, "nba")
                toks = p_norm.split()
                if t_abbr and toks:
                    lt_key = f"{toks[-1]}|{t_abbr}"
                    lst = by_lt.setdefault(lt_key, [])
                    if pid not in lst:
                        lst.append(pid)
            pag = data.get("pagination") or {}
            if page >= int(pag.get("pages", page)):
                break

        if found:
            self.id_cache["nba"] = found
            self.id_cache["nba_last_team"] = by_lt
            self.id_cache.setdefault("ts", {})["nba"] = now
            self._dirty_ids = True
        return found, by_lt

    def _ensure_espn_nfl_ids(self) -> Tuple[Dict[str, str], Dict[str, List[str]]]:
        now = time.time()
        ts = float(self.id_cache.get("ts", {}).get("nfl", 0))
        existing = self.id_cache.get("nfl", {})
        existing_lt = self.id_cache.get("nfl_last_team", {})
        if existing and len(existing) >= 150 and existing_lt and (now - ts < ID_MAP_TTL_SECONDS):
            return existing, existing_lt

        url = "https://site.web.api.espn.com/apis/common/v3/sports/football/nfl/statistics/byathlete"
        found: Dict[str, str] = dict(existing)
        by_lt: Dict[str, List[str]] = {}
        for cat_slug, max_pages in (("offense:receiving", 3), ("offense:rushing", 2), ("offense:passing", 1)):
            for page in range(1, max_pages + 1):
                data = self._get_json(
                    url,
                    params={
                        "region": "us", "lang": "en", "contentorigin": "espn",
                        "isqualified": "false", "seasontype": "2",
                        "category": cat_slug, "limit": "100", "page": str(page),
                    },
                )
                if not isinstance(data, dict):
                    break
                athletes = data.get("athletes", [])
                if not athletes:
                    break
                for entry in athletes:
                    ath = entry.get("athlete") or {}
                    pid = str(ath.get("id") or "").strip()
                    name = ath.get("displayName") or ""
                    if not pid or not name:
                        continue
                    p_norm = normalize_name(name)
                    found[p_norm] = pid
                    t_abbr = self._extract_athlete_team(ath, "nfl")
                    toks = p_norm.split()
                    if t_abbr and toks:
                        lt_key = f"{toks[-1]}|{t_abbr}"
                        lst = by_lt.setdefault(lt_key, [])
                        if pid not in lst:
                            lst.append(pid)
                pag = data.get("pagination") or {}
                if page >= int(pag.get("pages", page)):
                    break

        if found:
            self.id_cache["nfl"] = found
            self.id_cache["nfl_last_team"] = by_lt
            self.id_cache.setdefault("ts", {})["nfl"] = now
            self._dirty_ids = True
        return found, by_lt

    def _search_espn_player_id(self, league: str, player_name: str) -> Optional[str]:
        variants = set(name_variants(player_name))
        queries = [player_name]
        for v in name_variants(player_name)[1:3]:
            queries.append(v)

        for q in queries:
            data = self._get_json(
                "https://site.web.api.espn.com/apis/common/v3/search",
                params={"query": q, "limit": "5", "type": "player"},
            )
            if not isinstance(data, dict):
                continue
            best_id = None
            for item in data.get("items") or []:
                item_league = str(item.get("league") or "").lower()
                if league not in item_league:
                    continue
                pid = str(item.get("id") or "").strip()
                disp = item.get("displayName") or ""
                if pid and normalize_name(disp) in variants:
                    return pid
                if pid and best_id is None:
                    best_id = pid
            if best_id:
                return best_id
        return None

    def _resolve_espn_id(self, sport: str, player_name: str, team: Optional[str] = None) -> Optional[str]:
        variants = name_variants(player_name)
        if not variants:
            return None
        p_norm = variants[0]
        directory, by_lt = (
            self._ensure_espn_nba_ids() if sport == "nba" else self._ensure_espn_nfl_ids()
        )

        # 1. Exact & nickname/alias variants
        for v in variants:
            if v in directory:
                if v != p_norm:
                    self.id_cache.setdefault(sport, {})[p_norm] = directory[v]
                    self._dirty_ids = True
                return directory[v]

        # 2. Unambiguous (last_name, team_abbr) fallback (e.g., Nicolas Claxton -> Claxton|CHI)
        t_abbr = _normalize_team_abbr(team, sport) if team else ""
        toks = p_norm.split()
        if t_abbr and toks:
            lt_matches = by_lt.get(f"{toks[-1]}|{t_abbr}", [])
            if len(lt_matches) == 1:
                pid = lt_matches[0]
                self.id_cache.setdefault(sport, {})[p_norm] = pid
                self._dirty_ids = True
                print(f"[GameLogs] Alias/team resolved {player_name} ({t_abbr}) -> ESPN ID {pid}")
                return pid

        # 3. ESPN search fallback (tries original + alias variants)
        pid = self._search_espn_player_id(sport, player_name)
        if pid:
            self.id_cache.setdefault(sport, {})[p_norm] = pid
            self._dirty_ids = True
            return pid
        return None

    def _resolve_nhl_id(self, player_name: str) -> Optional[str]:
        variants = name_variants(player_name)
        if not variants:
            return None
        p_norm = variants[0]
        nhl_map = self.id_cache.setdefault("nhl", {})
        for v in variants:
            if v in nhl_map:
                return nhl_map[v]

        data = self._get_json(
            "https://search.d3.nhle.com/api/v1/search/athlete",
            params={"culture": "en-us", "limit": "10", "q": player_name, "active": "true"},
        )
        if not isinstance(data, list):
            return None

        best_id = None
        var_set = set(variants)
        for item in data:
            pid = str(item.get("playerId") or "").strip()
            disp = item.get("name") or ""
            if not pid:
                continue
            if normalize_name(disp) in var_set:
                best_id = pid
                break
            if best_id is None:
                best_id = pid

        if best_id:
            nhl_map[p_norm] = best_id
            self._dirty_ids = True
        return best_id

    # ------------------------------------------------------------------
    # GAME LOG FETCHERS (NBA, NFL, NHL)
    # ------------------------------------------------------------------
    def _extract_espn_events_list(
        self,
        payload: Dict[str, Any],
        sport: str,
    ) -> List[Tuple[str, Optional[bool], str, List[Any]]]:
        events_meta = payload.get("events") or {}
        rows: List[Tuple[str, str, Optional[bool], str, List[Any]]] = []
        seen_eids: set[str] = set()

        for st in payload.get("seasonTypes") or []:
            if "preseason" in str(st.get("displayName") or "").lower():
                continue
            for cat in st.get("categories") or []:
                for ev in cat.get("events") or []:
                    eid = str(ev.get("eventId") or "")
                    stats = ev.get("stats") or []
                    if not eid or not stats or eid in seen_eids:
                        continue
                    seen_eids.add(eid)
                    meta = events_meta.get(eid) or {}
                    gdate = str(meta.get("gameDate") or "")
                    at_vs = str(meta.get("atVs") or "").strip().lower()
                    is_home: Optional[bool] = True if at_vs == "vs" else (False if at_vs == "@" else None)

                    raw_team = ""
                    t_obj = meta.get("team")
                    if isinstance(t_obj, dict):
                        raw_team = t_obj.get("abbreviation") or t_obj.get("shortDisplayName") or ""
                    elif isinstance(t_obj, str):
                        raw_team = t_obj
                    g_team = _normalize_team_abbr(raw_team, sport)

                    rows.append((gdate, eid, is_home, g_team, stats))

        rows.sort(key=lambda x: x[0], reverse=True)
        return [(gdate, is_home, g_team, stats) for gdate, _, is_home, g_team, stats in rows]

    def _fetch_nba_logs(self, player_name: str, team: Optional[str] = None) -> List[Dict[str, Any]]:
        p_norm = normalize_name(player_name)
        cache_key = f"nba:{p_norm}"
        now = time.time()
        cached = self.logs_cache["players"].get(cache_key)
        if cached and (now - cached.get("ts", 0) < LOG_TTL_SECONDS):
            return cached.get("games", [])

        pid = self._resolve_espn_id("nba", player_name, team=team)
        if not pid:
            return cached.get("games", []) if cached else []

        data = self._get_json(
            f"https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba/athletes/{pid}/gamelog"
        )
        if not isinstance(data, dict):
            return cached.get("games", []) if cached else []

        names = [str(n).lower() for n in (data.get("names") or [])]
        labels = [str(lb).upper() for lb in (data.get("labels") or [])]
        raw_rows = self._extract_espn_events_list(data, "nba")

        games: List[Dict[str, Any]] = []
        for gdate, is_home, g_team, stats in raw_rows[:20]:
            s_by_name = {names[i]: stats[i] for i in range(min(len(names), len(stats)))}
            s_by_lbl = {labels[i]: stats[i] for i in range(min(len(labels), len(stats)))}

            mins = _parse_minutes(s_by_name.get("minutes", s_by_lbl.get("MIN")))
            if mins <= 0.0:
                continue

            pts = _parse_float(s_by_name.get("points", s_by_lbl.get("PTS")))
            reb = _parse_float(s_by_name.get("rebounds", s_by_lbl.get("REB")))
            ast = _parse_float(s_by_name.get("assists", s_by_lbl.get("AST")))

            raw_fg = s_by_name.get(
                "fieldgoalsmade-fieldgoalsattempted",
                s_by_lbl.get("FG"),
            )
            fgm = _parse_float(s_by_name.get("fieldgoalsmade", raw_fg), take_first_if_dash=True)
            fga_raw = s_by_name.get("fieldgoalsattempted", s_by_lbl.get("FGA"))
            fga = _parse_float(fga_raw) if fga_raw is not None else _parse_float(raw_fg, take_second_if_dash=True)

            raw_ft = s_by_name.get(
                "freethrowsmade-freethrowsattempted",
                s_by_lbl.get("FT"),
            )
            fta_raw = s_by_name.get("freethrowsattempted", s_by_lbl.get("FTA"))
            fta = _parse_float(fta_raw) if fta_raw is not None else _parse_float(raw_ft, take_second_if_dash=True)

            raw_3pt = s_by_name.get(
                "threepointfieldgoalsmade-threepointfieldgoalsattempted",
                s_by_lbl.get("3PT", s_by_lbl.get("3PM")),
            )
            tpm = _parse_float(raw_3pt, take_first_if_dash=True)
            tpa_raw = s_by_name.get("threepointfieldgoalsattempted", s_by_lbl.get("3PA"))
            tpa = _parse_float(tpa_raw) if tpa_raw is not None else _parse_float(raw_3pt, take_second_if_dash=True)

            tsa = round(fga + 0.44 * fta, 2)

            games.append({
                "date": gdate[:10], "team": g_team, "is_home": is_home, "min": round(mins, 1),
                "PTS": pts, "REB": reb, "AST": ast, "3PM": tpm,
                "PRA": pts + reb + ast, "P+R": pts + reb, "P+A": pts + ast, "R+A": reb + ast,
                "fgm": fgm, "fga": fga, "fta": fta, "tpa": tpa, "tsa": tsa,
            })

        if games:
            self.logs_cache["players"][cache_key] = {"ts": now, "games": games}
            self._dirty_logs = True
        return games

    def _fetch_espn_nfl_logs(self, player_name: str, team: Optional[str] = None) -> List[Dict[str, Any]]:
        p_norm = normalize_name(player_name)
        cache_key = f"nfl:{p_norm}"
        now = time.time()
        cached = self.logs_cache["players"].get(cache_key)
        if cached and (now - cached.get("ts", 0) < LOG_TTL_SECONDS):
            return cached.get("games", [])

        pid = self._resolve_espn_id("nfl", player_name, team=team)
        if not pid:
            return cached.get("games", []) if cached else []

        data = self._get_json(
            f"https://site.web.api.espn.com/apis/common/v3/sports/football/nfl/athletes/{pid}/gamelog"
        )
        if not isinstance(data, dict):
            return cached.get("games", []) if cached else []

        names = [str(n).lower() for n in (data.get("names") or [])]
        raw_rows = self._extract_espn_events_list(data, "nfl")

        games: List[Dict[str, Any]] = []
        for gdate, is_home, g_team, stats in raw_rows[:16]:
            if not names:
                continue
            s_map = {names[i]: stats[i] for i in range(min(len(names), len(stats)))}
            entry: Dict[str, Any] = {
                "date": gdate[:10], "team": g_team, "is_home": is_home,
                "min": 0.0, "src": "espn",
            }
            has_any = False
            for src_k, dst_k in (
                ("passingyards", "PASS_YDS"),
                ("rushingyards", "RUSH_YDS"),
                ("rushingattempts", "RUSH_ATT"),
                ("receivingyards", "REC_YDS"),
                ("receptions", "REC"),
                ("receivingtargets", "REC_TGT"),
            ):
                if src_k in s_map:
                    entry[dst_k] = _parse_float(s_map[src_k])
                    has_any = True
            if has_any:
                games.append(entry)

        if games:
            self.logs_cache["players"][cache_key] = {"ts": now, "games": games}
            self._dirty_logs = True
        return games

    def _fetch_nfl_logs(self, player_name: str, team: Optional[str] = None) -> List[Dict[str, Any]]:
        nv_map = self._ensure_nflverse_data()
        for v in name_variants(player_name):
            if v in nv_map and nv_map[v]:
                return nv_map[v]

        # Unambiguous (last_name, team_abbr) fallback against nflverse
        t_abbr = _normalize_team_abbr(team, "nfl") if team else ""
        toks = normalize_name(player_name).split()
        if t_abbr and toks:
            last_tok = toks[-1]
            matches = [
                glist for k, glist in nv_map.items()
                if glist and k.split()[-1] == last_tok and glist[0].get("team") == t_abbr
            ]
            if len(matches) == 1:
                return matches[0]

        return self._fetch_espn_nfl_logs(player_name, team=team)

    def _fetch_nhl_logs(self, player_name: str, stat_key: str) -> List[Dict[str, Any]]:
        p_norm = normalize_name(player_name)
        cache_key = f"nhl:{p_norm}:{stat_key}"
        now = time.time()
        cached = self.logs_cache["players"].get(cache_key)
        if cached and (now - cached.get("ts", 0) < LOG_TTL_SECONDS):
            return cached.get("games", [])

        pid = self._resolve_nhl_id(player_name)
        if not pid:
            return cached.get("games", []) if cached else []

        data = self._get_json(f"https://api-web.nhle.com/v1/player/{pid}/game-log/now")
        if not isinstance(data, dict):
            return cached.get("games", []) if cached else []

        games: List[Dict[str, Any]] = []
        for g in (data.get("gameLog") or [])[:20]:
            hr = str(g.get("homeRoadFlag") or "").upper()
            is_home: Optional[bool] = True if hr == "H" else (False if hr == "R" else None)
            toi = _parse_minutes(g.get("toi"))
            pp_toi = _parse_minutes(g.get("powerPlayToi"))
            g_team = _normalize_team_abbr(g.get("teamAbbrev"), "nhl")

            if stat_key == "SAVES":
                sa = _parse_float(g.get("shotsAgainst"))
                ga = _parse_float(g.get("goalsAgainst"))
                if g.get("gamesStarted") == 0 and sa < 10.0:
                    continue
                if sa <= 0.0 and toi <= 0.0:
                    continue
                saves_val = _parse_float(g.get("saves")) if g.get("saves") is not None else max(0.0, sa - ga)
                games.append({
                    "date": str(g.get("gameDate") or "")[:10], "team": g_team,
                    "is_home": is_home, "min": round(toi, 1), "pp_min": 0.0, "SAVES": saves_val,
                })
            else:
                if toi <= 0.0:
                    continue
                games.append({
                    "date": str(g.get("gameDate") or "")[:10], "team": g_team,
                    "is_home": is_home, "min": round(toi, 1), "pp_min": round(pp_toi, 1),
                    "SOG": _parse_float(g.get("shots")),
                })

        if games:
            self.logs_cache["players"][cache_key] = {"ts": now, "games": games}
            self._dirty_logs = True
        return games

    # ------------------------------------------------------------------
    # MAIN FLOOR, OPPORTUNITY, SKEW, & REGRESSION EVALUATOR (V2.9 WEIGHTS)
    # ------------------------------------------------------------------
    def evaluate_floor(
        self,
        sport: str,
        player_name: str,
        market: str,
        side: str,
        line: float,
        ev_pct: float,
        is_home: Optional[bool] = None,
        sharp_count: int = 0,
        team: Optional[str] = None,
        spread_val: Optional[float] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        sport_l = (sport or "").lower().strip()
        mkt_l = (market or "").lower().strip()
        side_l = (side or "").lower().strip()

        if not team:
            team = kwargs.get("current_team") or kwargs.get("player_team") or kwargs.get("p_team")
        if spread_val is None and "spread" in kwargs:
            spread_val = kwargs.get("spread")

        if sport_l == "nba":
            stat_key = NBA_MARKETS.get(mkt_l)
            games = self._fetch_nba_logs(player_name, team=team) if stat_key else []
        elif sport_l == "nhl":
            stat_key = NHL_MARKETS.get(mkt_l)
            games = self._fetch_nhl_logs(player_name, stat_key) if stat_key else []
        elif sport_l == "nfl":
            stat_key = NFL_MARKETS.get(mkt_l)
            games = self._fetch_nfl_logs(player_name, team=team) if stat_key else []
        else:
            return self._empty_result()

        if not stat_key:
            return self._empty_result()

        valid_games = [g for g in games if stat_key in g]

        # Post-Trade / Current-Team Log Hygiene
        post_trade_filtered = False
        tagged_games = [g for g in valid_games if g.get("team")]
        if tagged_games:
            target_team = _normalize_team_abbr(team, sport_l) if team else ""
            if not target_team:
                latest_team = tagged_games[0]["team"]
                if any(g["team"] != latest_team for g in tagged_games[:10]):
                    target_team = latest_team
            if target_team:
                team_only = [g for g in valid_games if g.get("team") == target_team]
                if len(team_only) < len(valid_games):
                    valid_games = team_only
                    post_trade_filtered = True

        min_req = 3 if sport_l == "nfl" else 4
        if len(valid_games) < min_req:
            if post_trade_filtered:
                gate_ss = "DOWNGRADE_YELLOW" if ev_pct < 6.5 else "PASS"
                reason_ss = [f"Post-trade small sample ({len(valid_games)}g with team)"] if gate_ss == "DOWNGRADE_YELLOW" else []
                w_tags = [f"NewTm {len(valid_games)}g"] if gate_ss == "DOWNGRADE_YELLOW" else []
                return {
                    "available": False, "sample_size": len(valid_games), "post_trade_filtered": True,
                    "score_delta": -6, "gate": gate_ss, "reasons": reason_ss,
                    "pos_tags": [], "warn_tags": w_tags,
                    "compact_floor": f"NewTm {len(valid_games)}g sample",
                    "summary": f"Floor: Post-trade sample ({len(valid_games)}g)",
                    "deep_detail": f"Post-trade sample only ({len(valid_games)}g)",
                }
            return self._empty_result(f"Small sample ({len(valid_games)}g)")

        def _hit(val: float) -> bool:
            return (val > line) if side_l == "over" else (val < line)

        l10_games = valid_games[:10]
        l5_games = valid_games[:5]
        l2_games = valid_games[:2]
        l10_vals = [float(g[stat_key]) for g in l10_games]
        l5_vals = [float(g[stat_key]) for g in l5_games]

        n10, n5 = len(l10_vals), len(l5_vals)
        l10_hits = sum(1 for v in l10_vals if _hit(v))
        l5_hits = sum(1 for v in l5_vals if _hit(v))
        l10_pct = int(round(100.0 * l10_hits / n10))
        l5_pct = int(round(100.0 * l5_hits / n5))

        primary_vals = l5_vals if sport_l == "nfl" else l10_vals
        med = round(statistics.median(primary_vals), 1)
        avg = round(sum(primary_vals) / len(primary_vals), 1)

        score_delta = 0
        gate = "PASS"
        reasons: List[str] = []
        pos_tags: List[str] = []
        warn_tags: List[str] = []
        deep_bits: List[str] = []

        def downgrade(long_reason: str, short_warn: str) -> None:
            nonlocal gate
            if gate == "PASS":
                gate = "DOWNGRADE_YELLOW"
            reasons.append(long_reason)
            if short_warn not in warn_tags:
                warn_tags.append(short_warn)

        if post_trade_filtered and n10 < 5:
            score_delta -= 4
            if ev_pct < 5.5:
                downgrade(f"Post-trade small sample ({n10}g with team)", f"NewTm {n10}g")

        # Base Hit-Rate Scoring
        ref_pct = l5_pct if sport_l == "nfl" else l10_pct
        if ref_pct >= 80:
            score_delta += 10
        elif ref_pct >= 70:
            score_delta += 6
        elif ref_pct >= 60:
            score_delta += 2
        elif l10_pct < 30 and l5_pct <= 20:
            score_delta -= 22
            if ev_pct < 8.0:
                downgrade(f"Weak floor ({l10_pct}% / L5 {l5_pct}% · needs 8.0%+ EV)", f"Weak L5 {l5_hits}/{n5}")
        elif ref_pct < 40:
            score_delta -= 14
            if ev_pct < 6.5:
                downgrade(
                    f"Weak floor ({ref_pct}% · needs 6.5%+ EV)",
                    f"Weak {l5_hits}/{n5}" if sport_l == "nfl" else f"Weak {l10_hits}/{n10}",
                )
        elif l10_pct < 50 and l5_pct <= 40:
            score_delta -= 6

        # V2.9 Median Cushion / Adverse-Median Penalty (tiered for severe mismatches)
        margin = round((med - line) if side_l == "over" else (line - med), 2)
        if margin >= 1.5 or (line >= 10.0 and margin >= line * 0.12):
            score_delta += 3
        elif margin <= -2.5 or (line >= 10.0 and margin <= -line * 0.15):
            score_delta -= 8
        elif margin <= -1.5 or (line >= 10.0 and margin <= -line * 0.12):
            score_delta -= 4

        # Home / Road split
        split_str = ""
        if is_home is not None:
            split_games = [g for g in valid_games[:15] if g.get("is_home") is is_home]
            if len(split_games) >= 3:
                sp_hits = sum(1 for g in split_games if _hit(float(g[stat_key])))
                sp_pct = int(round(100.0 * sp_hits / len(split_games)))
                lbl = "Home" if is_home else "Road"
                split_str = f"{lbl} {sp_pct}%"
                if sp_pct >= 75:
                    score_delta += 2
                elif sp_pct <= 25:
                    score_delta -= 3

        compact_floor = ""
        min_str = ""
        l10_mpg = l3_mpg = min_diff = 0.0

        # ==============================================================
        # NFL V2.9: L2 + L5 OPPORTUNITY, SKEW, TARGET SHARE, aDOT, SNAPS
        # ==============================================================
        if sport_l == "nfl":
            l2_str = ""
            snaps_l5 = [float(g["snap_pct"]) for g in l5_games if g.get("snap_pct", 0) > 0]
            snaps_l2 = [float(g["snap_pct"]) for g in l2_games if g.get("snap_pct", 0) > 0]
            s5 = round(sum(snaps_l5) / len(snaps_l5), 1) if snaps_l5 else 0.0
            s2 = round(sum(snaps_l2) / len(snaps_l2), 1) if snaps_l2 else 0.0

            if stat_key in ("REC", "REC_YDS"):
                l5_tgts = [float(g.get("REC_TGT", 0.0)) for g in l5_games]
                l2_tgts = [float(g.get("REC_TGT", 0.0)) for g in l2_games]
                l2_recs = [float(g.get("REC", 0.0)) for g in l2_games]
                l2_yds = [float(g.get("REC_YDS", 0.0)) for g in l2_games]
                l5_recs = [float(g.get("REC", 0.0)) for g in l5_games]

                has_tgts = sum(l5_tgts) > 0
                l5_tgt_med = round(statistics.median(l5_tgts), 1) if has_tgts else 0.0
                l5_tgt_avg = round(sum(l5_tgts) / len(l5_tgts), 1) if has_tgts else 0.0
                l5_tgt_max = int(round(max(l5_tgts))) if has_tgts else 0
                l2_tgt_avg = round(sum(l2_tgts) / len(l2_tgts), 1) if l2_tgts else 0.0
                l2_rec_avg = round(sum(l2_recs) / len(l2_recs), 1) if l2_recs else 0.0
                l2_yd_avg = round(sum(l2_yds) / len(l2_yds), 0) if l2_yds else 0.0

                tot_air = sum(float(g.get("air_yds", 0.0)) for g in l5_games)
                tot_tgt = sum(l5_tgts)
                adot = round(tot_air / tot_tgt, 1) if (tot_tgt >= 10 and tot_air != 0.0) else None

                if has_tgts:
                    catch_pct = int(round(100.0 * sum(l5_recs) / sum(l5_tgts)))
                    if stat_key == "REC":
                        l2_str = f"L2 {l2_tgt_avg:g}T/{l2_rec_avg:g}R"
                    else:
                        l2_str = f"L2 {l2_tgt_avg:g}T/{int(l2_yd_avg)}Y"
                    deep_bits.append(
                        f"Targets L5 {l5_tgts} (Med {l5_tgt_med:g} / Avg {l5_tgt_avg:g}, Catch {catch_pct}%) · L2 {l2_tgt_avg:g}T/{l2_rec_avg:g}R"
                    )

                    # 1. Distribution Skew Trap (e.g., [3, 3, 4, 11, 5] -> 11T Spike)
                    if l5_tgt_med > 0 and l5_tgt_max >= 2.0 * l5_tgt_med and l5_tgt_max >= 7:
                        if side_l == "over":
                            score_delta -= 8
                            if margin <= 0.0 and ev_pct < 6.5:
                                downgrade(
                                    f"Spike-skewed L5 targets (Med {l5_tgt_med:g} vs Avg {l5_tgt_avg:g} · {l5_tgt_max}T outlier)",
                                    f"{l5_tgt_max}T Spike",
                                )
                            else:
                                warn_tags.append(f"{l5_tgt_max}T Spike")
                        else:
                            pos_tags.append(f"Skewed Avg ({l5_tgt_max}T)")

                    # 2. V2.9 Tuned Target-Floor Gate on Rec Overs (1.30x line)
                    if stat_key == "REC" and side_l == "over" and l5_tgt_med < (line * 1.30):
                        score_delta -= 10
                        if ev_pct < 6.5 and l2_tgt_avg < (line * 1.45):
                            downgrade(
                                f"Low target floor (L5 Med {l5_tgt_med:g}T for O{line:g} Rec)",
                                f"Low Tgt ({l5_tgt_med:g}M)",
                            )
                        else:
                            warn_tags.append(f"Low Tgt ({l5_tgt_med:g}M)")

                    # 3. V2.9 Low-Line (<= 2.5) Part-Time Snap / Cold-Target Gate on Rec Overs
                    if stat_key == "REC" and side_l == "over" and line <= 2.5:
                        low_snaps = (s5 > 0.0 and s5 < 55.0)
                        cold_l2 = (l2_tgt_avg <= 2.0)
                        if low_snaps or cold_l2:
                            score_delta -= 8
                            lbl_short = f"Low Snap {int(round(s5))}%" if low_snaps else f"L2 {l2_tgt_avg:g}T"
                            if ev_pct < 7.0:
                                downgrade(
                                    f"Low-volume WR3 trap (L2 {l2_tgt_avg:g}T, Snaps {s5:.0f}% on O{line:g} Rec)",
                                    lbl_short,
                                )
                            else:
                                warn_tags.append(lbl_short)

                    # 4. V2.9 Rec Under L2 Target-Surge Protection (short-aDOT volume landmine)
                    if stat_key == "REC" and side_l == "under" and l2_tgt_avg >= (line * 1.65):
                        short_route = (adot is None or adot <= 10.5)
                        if short_route:
                            score_delta -= 7
                            if ev_pct < 6.0:
                                downgrade(
                                    f"High L2 target volume ({l2_tgt_avg:g}T/g on U{line:g} Rec)",
                                    f"L2 {l2_tgt_avg:g}T Vol",
                                )
                            else:
                                warn_tags.append(f"L2 {l2_tgt_avg:g}T Vol")

                # 5. Target Share (L2 vs L5)
                tsh_l5 = [float(g["tgt_sh"]) for g in l5_games if g.get("tgt_sh", 0) > 0]
                tsh_l2 = [float(g["tgt_sh"]) for g in l2_games if g.get("tgt_sh", 0) > 0]
                if tsh_l5:
                    avg_tsh = round(sum(tsh_l5) / len(tsh_l5), 1)
                    l2_tsh = round(sum(tsh_l2) / len(tsh_l2), 1) if tsh_l2 else avg_tsh
                    tsh_diff = round(l2_tsh - avg_tsh, 1)
                    deep_bits.append(f"TgtSh L5 {avg_tsh:.0f}% (L2 {l2_tsh:.0f}%)")
                    if avg_tsh >= 22.0 or tsh_diff >= 6.0:
                        if side_l == "over":
                            score_delta += 5
                            pos_tags.append(f"{int(round(avg_tsh))}% TgtSh" + (f" ↑{int(round(l2_tsh))}%" if tsh_diff >= 6.0 else ""))
                        else:
                            score_delta -= 6
                            if tsh_diff >= 7.0 and ev_pct < 6.5:
                                downgrade(f"Rising Target Share (L2 {l2_tsh:.0f}% vs L5 {avg_tsh:.0f}%)", f"TgtSh ↑{int(round(l2_tsh))}%")
                    elif tsh_diff <= -6.0 and side_l == "over":
                        score_delta -= 6
                        warn_tags.append(f"TgtSh ↓{int(round(l2_tsh))}%")

                # 6. V2.9 Tuned aDOT Asymmetry
                if adot is not None:
                    deep_bits.append(f"aDOT {adot:.1f}")
                    if stat_key == "REC":
                        if adot >= 13.0:
                            if side_l == "over":
                                score_delta -= 7
                                if ev_pct < 6.5:
                                    downgrade(f"High aDOT ({adot:.1f} yds — low catch-rate floor on Rec Over)", f"High aDOT {adot:.1f}")
                                else:
                                    warn_tags.append(f"High aDOT {adot:.1f}")
                            else:
                                score_delta += 4
                                pos_tags.append(f"aDOT {adot:.1f}")
                        elif adot <= 8.5:
                            if side_l == "over":
                                score_delta += 4
                                pos_tags.append(f"aDOT {adot:.1f}")
                            else:
                                score_delta -= 6
                                warn_tags.append(f"Low aDOT {adot:.1f}")

                # 7. WOPR on Rec Yards
                wopr_l5 = [float(g["wopr"]) for g in l5_games if g.get("wopr", 0) > 0]
                if wopr_l5:
                    avg_wopr = round(sum(wopr_l5) / len(wopr_l5), 2)
                    deep_bits.append(f"WOPR {avg_wopr:.2f}")
                    if stat_key == "REC_YDS" and avg_wopr >= 0.55:
                        if side_l == "over":
                            score_delta += 4
                            pos_tags.append(f"WOPR {avg_wopr:.2f}")
                        else:
                            score_delta -= 5

            elif stat_key in ("RUSH_YDS", "RUSH_ATT"):
                l2_att = [float(g.get("RUSH_ATT", 0.0)) for g in l2_games]
                l2_yds = [float(g.get("RUSH_YDS", 0.0)) for g in l2_games]
                att_avg = round(sum(l2_att) / len(l2_att), 1) if l2_att else 0.0
                yds_avg = int(round(sum(l2_yds) / len(l2_yds))) if l2_yds else 0
                l2_str = f"L2 {att_avg:g}C/{yds_avg}Y" if stat_key == "RUSH_YDS" else f"L2 {att_avg:g}C"
                max_v = max(l5_vals) if l5_vals else 0.0
                if med > 0 and max_v >= 2.0 * med and side_l == "over":
                    score_delta -= 6
                    warn_tags.append(f"{int(round(max_v))} Spike")
                deep_bits.append(f"L5 {l5_vals} · {l2_str}")

            elif stat_key == "PASS_YDS":
                l2_py = int(round(sum(float(g.get("PASS_YDS", 0.0)) for g in l2_games) / len(l2_games)))
                l2_str = f"L2 {l2_py}Y"
                deep_bits.append(f"L5 {l5_vals} · {l2_str}")

            # 8. NFL Snap Count % Shift (L2 vs L5)
            if len(snaps_l5) >= 3 and len(snaps_l2) >= 2:
                s_diff = round(s2 - s5, 1)
                deep_bits.append(f"Snaps L5 {s5:.0f}% (L2 {s2:.0f}%)")
                if s_diff >= 15.0:
                    if side_l == "under":
                        score_delta -= 12
                        if ev_pct < 7.5:
                            downgrade(f"Snap Spike (L2 {s2:.0f}% vs L5 {s5:.0f}%)", f"Snaps ↑{int(round(s2))}%")
                    else:
                        score_delta += 5
                        pos_tags.append(f"Snaps ↑{int(round(s2))}%")
                elif s_diff <= -15.0:
                    if side_l == "over":
                        score_delta -= 12
                        if ev_pct < 7.5:
                            downgrade(f"Snap Drop (L2 {s2:.0f}% vs L5 {s5:.0f}%)", f"Snaps ↓{int(round(s2))}%")
                    else:
                        score_delta += 5
                        pos_tags.append(f"Snaps ↓{int(round(s2))}%")

            prefix = "NewTm" if post_trade_filtered else f"L{n5}"
            compact_floor = f"{prefix} {l5_hits}/{n5} (Med {med:g})"
            if l2_str:
                compact_floor += f" · {l2_str}"

        # ==============================================================
        # NBA V2.9: MINUTES-SHIFT, TUNED SHOT-VOL, TS% REGRESSION, SKEW
        # ==============================================================
        elif sport_l == "nba":
            l10_mins = [float(g.get("min", 0.0)) for g in l10_games if g.get("min", 0.0) > 0]
            l3_mins = [float(g.get("min", 0.0)) for g in valid_games[:3] if g.get("min", 0.0) > 0]
            if l10_mins:
                l10_mpg = round(sum(l10_mins) / len(l10_mins), 1)
                min_str = f"{l10_mpg:.0f}m"
            if len(l3_mins) == 3 and len(l10_mins) >= 6:
                l3_mpg = round(sum(l3_mins) / 3.0, 1)
                min_diff = round(l3_mpg - l10_mpg, 1)
                if min_diff >= 5.0:
                    if side_l == "under":
                        score_delta -= 14
                        if ev_pct < 8.0 or sharp_count < 1:
                            downgrade(
                                f"Min Spike (L3 {l3_mpg:.1f}m vs L10 {l10_mpg:.1f}m · needs 8%+ EV & sharp)",
                                f"Min ↑L3 {l3_mpg:.0f}m",
                            )
                        else:
                            warn_tags.append(f"Min ↑L3 {l3_mpg:.0f}m")
                    else:
                        score_delta += 6
                        pos_tags.append(f"Min ↑L3 {l3_mpg:.0f}m")
                elif min_diff <= -5.0:
                    if side_l == "over":
                        score_delta -= 14
                        if ev_pct < 8.0 or sharp_count < 1:
                            downgrade(
                                f"Min Drop (L3 {l3_mpg:.1f}m vs L10 {l10_mpg:.1f}m · needs 8%+ EV & sharp)",
                                f"Min ↓L3 {l3_mpg:.0f}m",
                            )
                        else:
                            warn_tags.append(f"Min ↓L3 {l3_mpg:.0f}m")
                    else:
                        score_delta += 6
                        pos_tags.append(f"Min ↓L3 {l3_mpg:.0f}m")

            # 1. V2.9 Tuned Shot-Volume Shift (+18% Under trigger / -22% Over trigger)
            if stat_key in ("PTS", "PRA", "P+R", "P+A", "3PM") and len(l10_games) >= 6:
                l10_tsa = [float(g.get("tsa", 0.0)) for g in l10_games if g.get("tsa", 0.0) > 0]
                l3_tsa = [float(g.get("tsa", 0.0)) for g in valid_games[:3] if g.get("tsa", 0.0) > 0]
                if len(l10_tsa) >= 6 and len(l3_tsa) == 3:
                    avg_tsa10 = sum(l10_tsa) / len(l10_tsa)
                    avg_tsa3 = sum(l3_tsa) / 3.0
                    vol_pct = round(100.0 * (avg_tsa3 - avg_tsa10) / avg_tsa10, 1) if avg_tsa10 > 0 else 0.0
                    deep_bits.append(f"ShotVol L3 {avg_tsa3:.1f} vs L10 {avg_tsa10:.1f} ({vol_pct:+.0f}%)")
                    if vol_pct >= 18.0 and (avg_tsa3 - avg_tsa10) >= 2.0:
                        if side_l == "under":
                            score_delta -= 10
                            if ev_pct < 7.0:
                                downgrade(
                                    f"Shot-volume spike (L3 {avg_tsa3:.1f} vs L10 {avg_tsa10:.1f} TSA, +{vol_pct:.0f}%)",
                                    f"Vol ↑{int(round(vol_pct))}%",
                                )
                            else:
                                warn_tags.append(f"Vol ↑{int(round(vol_pct))}%")
                        elif vol_pct >= 22.0:
                            score_delta += 6
                            pos_tags.append(f"Vol ↑{int(round(vol_pct))}%")
                    elif vol_pct <= -22.0 and (avg_tsa10 - avg_tsa3) >= 2.2:
                        if side_l == "over":
                            score_delta -= 10
                            if ev_pct < 7.0:
                                downgrade(
                                    f"Shot-volume drop (L3 {avg_tsa3:.1f} vs L10 {avg_tsa10:.1f} TSA, {vol_pct:.0f}%)",
                                    f"Vol ↓{int(round(abs(vol_pct)))}%",
                                )
                            else:
                                warn_tags.append(f"Vol ↓{int(round(abs(vol_pct)))}%")
                        else:
                            score_delta += 5
                            pos_tags.append(f"Vol ↓{int(round(abs(vol_pct)))}%")

                    # 2. V2.9 Shooting Regression Trap (lowered to 30 L10 / 12 L3 TSA for role wings)
                    sum_pts10 = sum(float(g.get("PTS", 0.0)) for g in l10_games)
                    sum_tsa10 = sum(float(g.get("tsa", 0.0)) for g in l10_games)
                    sum_pts3 = sum(float(g.get("PTS", 0.0)) for g in valid_games[:3])
                    sum_tsa3 = sum(float(g.get("tsa", 0.0)) for g in valid_games[:3])
                    if sum_tsa10 >= 30.0 and sum_tsa3 >= 12.0:
                        ts10 = sum_pts10 / (2.0 * sum_tsa10)
                        ts3 = sum_pts3 / (2.0 * sum_tsa3)
                        ts_diff = ts3 - ts10
                        deep_bits.append(f"TS% L3 {ts3 * 100:.0f}% vs L10 {ts10 * 100:.0f}%")
                        if ts_diff <= -0.08 and avg_tsa3 >= avg_tsa10 * 0.88:
                            if side_l == "under":
                                score_delta -= 8
                                if ev_pct < 6.5:
                                    downgrade(
                                        f"Cold-shooting Under trap (L3 TS {ts3 * 100:.0f}% vs L10 {ts10 * 100:.0f}% on steady vol)",
                                        "Cold TS% trap",
                                    )
                                else:
                                    warn_tags.append("Cold TS% trap")
                            else:
                                score_delta += 4
                                pos_tags.append("Buy-low TS%")
                        elif ts_diff >= 0.10:
                            if side_l == "over":
                                score_delta -= 8
                                if ev_pct < 6.5:
                                    downgrade(
                                        f"Hot-shooting Over trap (L3 TS {ts3 * 100:.0f}% vs L10 {ts10 * 100:.0f}%)",
                                        "Hot TS% trap",
                                    )
                                else:
                                    warn_tags.append("Hot TS% trap")
                            else:
                                score_delta += 4
                                pos_tags.append("Fade hot TS%")

            # 3. NBA Distribution Skew on REB / AST / 3PM
            if stat_key in ("REB", "AST", "3PM") and l10_vals:
                max_v = max(l10_vals)
                if med > 0 and max_v >= 2.0 * med and max_v >= 5:
                    if side_l == "over" and margin <= 0.0:
                        score_delta -= 6
                        warn_tags.append(f"{int(round(max_v))} Spike")

            # 4. V2.9 Low-Integer Under Median Cushion, <=2.5 Hook Buffer, & 32+ MPG Starter Gate
            if side_l == "under" and line <= 4.5:
                if margin <= 0.0 and l10_pct < 60:
                    score_delta -= 10
                    if ev_pct < 6.5:
                        downgrade(
                            f"Thin Under cushion (Med {med:g} vs U{line:g} · needs 6.5%+ EV)",
                            f"Thin U (Med {med:g})",
                        )
                elif margin < 0.5 and l10_pct < 60:
                    score_delta -= 5

                if line <= 2.5 and margin < 0.5 and l10_pct < 65 and ev_pct < 6.0:
                    score_delta -= 6
                    if "Thin U" not in " ".join(warn_tags):
                        warn_tags.append(f"Tight U{line:g}")

                non_blowout = (spread_val is None) or (abs(float(spread_val)) < 8.0)
                if l10_mpg >= 32.0 and non_blowout:
                    score_delta -= 8
                    if margin < 1.0 and ev_pct < 6.5:
                        downgrade(
                            f"High-min low-line Under ({l10_mpg:.1f}m starter, Med {med:g} vs U{line:g})",
                            f"High-Min U ({l10_mpg:.0f}m)",
                        )

            prefix = "NewTm" if post_trade_filtered else f"L{n10}"
            compact_floor = f"{prefix} {l10_hits}/{n10} (Med {med:g})"
            if min_str:
                compact_floor += f" · {min_str}"

        # ==============================================================
        # NHL V2.9: PP1 TOI BOOST & L3-VS-L10 TOI-SHIFT GATE
        # ==============================================================
        elif sport_l == "nhl":
            if stat_key == "SOG":
                l10_toi = [float(g.get("min", 0.0)) for g in l10_games if g.get("min", 0.0) > 0]
                l3_toi = [float(g.get("min", 0.0)) for g in valid_games[:3] if g.get("min", 0.0) > 0]
                l5_pp = [float(g.get("pp_min", 0.0)) for g in l5_games if g.get("pp_min", 0.0) > 0]

                if l10_toi:
                    avg_toi = round(sum(l10_toi) / len(l10_toi), 1)
                    min_str = f"{avg_toi:.0f}m TOI"
                    if len(l3_toi) == 3 and len(l10_toi) >= 6:
                        l3_avg_toi = round(sum(l3_toi) / 3.0, 1)
                        toi_diff = round(l3_avg_toi - avg_toi, 1)
                        deep_bits.append(f"TOI L3 {l3_avg_toi:.1f}m vs L10 {avg_toi:.1f}m")
                        if toi_diff >= 2.5:
                            if side_l == "under":
                                score_delta -= 10
                                if ev_pct < 7.0:
                                    downgrade(f"TOI Spike (L3 {l3_avg_toi:.1f}m vs L10 {avg_toi:.1f}m)", f"TOI ↑{l3_avg_toi:.0f}m")
                            else:
                                score_delta += 5
                                pos_tags.append(f"TOI ↑{l3_avg_toi:.0f}m")
                        elif toi_diff <= -2.5:
                            if side_l == "over":
                                score_delta -= 10
                                if ev_pct < 7.0:
                                    downgrade(f"TOI Drop (L3 {l3_avg_toi:.1f}m vs L10 {avg_toi:.1f}m)", f"TOI ↓{l3_avg_toi:.0f}m")
                            else:
                                score_delta += 5
                                pos_tags.append(f"TOI ↓{l3_avg_toi:.0f}m")

                if l5_pp:
                    avg_pp = round(sum(l5_pp) / len(l5_pp), 1)
                    deep_bits.append(f"PP TOI {avg_pp:.1f}m")
                    if avg_pp >= 3.0:
                        if side_l == "over":
                            score_delta += 4
                            pos_tags.append(f"PP {avg_pp:.1f}m")
                        else:
                            score_delta -= 4

            prefix = "NewTm" if post_trade_filtered else f"L{n10}"
            compact_floor = f"{prefix} {l10_hits}/{n10} (Med {med:g})"
            if min_str:
                compact_floor += f" · {min_str}"
            elif stat_key == "SAVES":
                compact_floor += f" · L5 {l5_pct}%"

        trade_tag = " [New Team]" if post_trade_filtered else ""
        parts = [
            f"Floor{trade_tag}: L{n10} {l10_pct}% ({l10_hits}/{n10})",
            f"L{n5} {l5_pct}%",
            f"Med {med:g} (Avg {avg:g})",
        ]
        if min_str:
            parts.append(min_str)
        if split_str:
            parts.append(split_str)
        if deep_bits:
            parts.extend(deep_bits)

        return {
            "available": True,
            "sample_size": n10,
            "post_trade_filtered": post_trade_filtered,
            "l10_hit_pct": l10_pct,
            "l5_hit_pct": l5_pct,
            "median": med,
            "avg": avg,
            "margin": margin,
            "l10_mpg": l10_mpg,
            "l3_mpg": l3_mpg,
            "min_diff": min_diff,
            "score_delta": score_delta,
            "gate": gate,
            "reasons": reasons,
            "pos_tags": pos_tags,
            "warn_tags": warn_tags,
            "compact_floor": compact_floor,
            "summary": " · ".join(parts[:5]),
            "deep_detail": " · ".join(parts),
        }

    def _empty_result(self, note: str = "") -> Dict[str, Any]:
        return {
            "available": False,
            "sample_size": 0,
            "post_trade_filtered": False,
            "score_delta": 0,
            "gate": "PASS",
            "reasons": [],
            "pos_tags": [],
            "warn_tags": [],
            "compact_floor": note,
            "summary": f"Floor: {note}" if note else "",
            "deep_detail": note,
        }
