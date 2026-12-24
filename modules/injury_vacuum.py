"""
modules/injury_vacuum.py
Module 2 of Scanner V2.7: Asymmetric NBA & NFL Usage-Vacuum, Pending Q/D Freeze, Freshness, & Return Watch
- Unified hyphen-safe normalization + team-scoped last-name fallback
- V2.7 Pending Q/D Under Freeze: holds lock button when key teammates or opp centers are Q/D (>1.5h to tip)
- V2.7 Asymmetric Under Guard: lowered 14.0 MPG threshold + HARD_VETO on severe fresh creator/scoring/glass vacuums
- Exposes target_pos and target_rpg cleanly to scanner.py & matchup_rest.py for five-out long-rebound checks
Zero API keys required. Persists caches inside SCANNER_CACHE_DIR (default: state).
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
PROFILES_CACHE_PATH = CACHE_DIR / "nba_team_profiles_cache.json"
NFL_PROFILES_CACHE_PATH = CACHE_DIR / "nfl_team_profiles_cache.json"
NBA_STATS_CACHE_PATH = CACHE_DIR / "nba_stats_cache.json"
INJURY_HISTORY_PATH = CACHE_DIR / "injury_history.json"

PROFILES_TTL_SECONDS = 12 * 3600
INJURIES_TTL_SECONDS = 10 * 60
BAKED_IN_DAYS = 7
RECENT_RETURN_DAYS = 3
MIN_MISSED_FOR_RETURN_WATCH = 3
QD_FREEZE_HOURS_NBA = 1.5
QD_FREEZE_HOURS_NFL = 1.75
REQUEST_PAUSE_SECONDS = 0.25
ET_TZ = ZoneInfo("America/New_York")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; PropScannerV27/2.7)",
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
    "points": "PTS", "pts": "PTS", "player_points": "PTS",
    "rebounds": "REB", "reb": "REB", "player_rebounds": "REB",
    "assists": "AST", "ast": "AST", "player_assists": "AST",
    "threes": "3PM", "3pm": "3PM", "3pt": "3PM", "player_threes": "3PM",
    "pra": "PRA", "pts+reb+ast": "PRA", "p+r+a": "PRA", "player_points_rebounds_assists": "PRA",
    "p+r": "P+R", "pts+reb": "P+R", "player_points_rebounds": "P+R",
    "p+a": "P+A", "pts+ast": "P+A", "player_points_assists": "P+A",
    "r+a": "R+A", "reb+ast": "R+A", "player_rebounds_assists": "R+A",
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


def _parse_iso_date(raw: Any) -> Optional[date]:
    if not raw:
        return None
    try:
        return date.fromisoformat(str(raw)[:10])
    except ValueError:
        return None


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


def _lookup_roster_player(
    norm: str,
    roster_by_norm: Dict[str, Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Exact normalized match first, then unambiguous last-name match within that team."""
    if norm in roster_by_norm:
        return roster_by_norm[norm]
    last_tok = norm.split()[-1] if norm else ""
    if not last_tok:
        return None
    matches = [p for k, p in roster_by_norm.items() if k and k.split()[-1] == last_tok]
    return matches[0] if len(matches) == 1 else None


class InjuryVacuumEngine:
    """Evaluates NBA & NFL teammate/opponent injury vacuums, Q/D freezes, freshness, & returns."""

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

        raw_hist = _load_json(INJURY_HISTORY_PATH)
        if isinstance(raw_hist, dict) and "active_out" in raw_hist:
            self.injury_history: Dict[str, Any] = raw_hist
        else:
            self.injury_history = {"active_out": {}, "recently_returned": {}}
        self.injury_history.setdefault("active_out", {})
        self.injury_history.setdefault("recently_returned", {})
        self._dirty_history = False

    def save_caches(self) -> None:
        if self._dirty_profiles:
            _save_json(PROFILES_CACHE_PATH, self.profiles_cache)
            self._dirty_profiles = False
        if self._dirty_nfl_profiles:
            _save_json(NFL_PROFILES_CACHE_PATH, self.nfl_profiles_cache)
            self._dirty_nfl_profiles = False
        if self._dirty_history:
            today = datetime.now(ET_TZ).date()
            ret_cutoff = (today - timedelta(days=RECENT_RETURN_DAYS + 1)).isoformat()
            ret_map = self.injury_history.get("recently_returned", {})
            for k in list(ret_map.keys()):
                if str(ret_map[k].get("returned", "")) < ret_cutoff:
                    del ret_map[k]
            _save_json(INJURY_HISTORY_PATH, self.injury_history)
            self._dirty_history = False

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
    # 1. Injury Freshness & Return-From-Injury Reconciliation
    # ------------------------------------------------------------------
    def _record_out_freshness(
        self,
        sport_key: str,
        team_abbr: str,
        norm: str,
        espn_date_raw: Any,
    ) -> int:
        today = datetime.now(ET_TZ).date()
        today_iso = today.isoformat()
        key = f"{sport_key}:{team_abbr}:{norm}"
        active_out = self.injury_history["active_out"]

        espn_dt = _parse_iso_date(espn_date_raw)
        if espn_dt and espn_dt > today:
            espn_dt = today

        rec = active_out.get(key)
        if not rec:
            first_dt = espn_dt if (espn_dt and (today - espn_dt).days <= 180) else today
            active_out[key] = {
                "first_seen": first_dt.isoformat(),
                "last_seen": today_iso,
            }
            self._dirty_history = True
            return max(0, (today - first_dt).days)

        first_dt = _parse_iso_date(rec.get("first_seen")) or today
        if espn_dt and espn_dt < first_dt and (today - espn_dt).days <= 180:
            first_dt = espn_dt
            rec["first_seen"] = first_dt.isoformat()
            self._dirty_history = True

        if rec.get("last_seen") != today_iso:
            rec["last_seen"] = today_iso
            self._dirty_history = True

        return max(0, (today - first_dt).days)

    def _reconcile_recovered_players(self, sport_key: str, seen_out_keys: Set[str]) -> None:
        today = datetime.now(ET_TZ).date()
        today_iso = today.isoformat()
        prefix = f"{sport_key}:"
        active_out = self.injury_history["active_out"]
        recently_returned = self.injury_history["recently_returned"]

        for key in list(active_out.keys()):
            if not key.startswith(prefix) or key in seen_out_keys:
                continue
            rec = active_out.pop(key)
            self._dirty_history = True
            first_dt = _parse_iso_date(rec.get("first_seen")) or today
            days_missed = max(0, (today - first_dt).days)
            if days_missed >= MIN_MISSED_FOR_RETURN_WATCH:
                recently_returned[key] = {
                    "returned": today_iso,
                    "days_missed": days_missed,
                }

    def _get_recent_return_norms(self, sport_key: str, team_abbr: str) -> Set[str]:
        today = datetime.now(ET_TZ).date()
        prefix = f"{sport_key}:{team_abbr}:"
        out: Set[str] = set()
        for key, rec in self.injury_history.get("recently_returned", {}).items():
            if not key.startswith(prefix):
                continue
            ret_dt = _parse_iso_date(rec.get("returned"))
            if ret_dt and (today - ret_dt).days <= RECENT_RETURN_DAYS:
                out.add(key[len(prefix):])
        return out

    # ------------------------------------------------------------------
    # 2. NBA League Player Profiles (avgMinutes + avgPoints + stats cache)
    # ------------------------------------------------------------------
    def _ensure_team_profiles(self) -> Dict[str, List[Dict[str, Any]]]:
        now = time.time()
        cached_teams = self.profiles_cache.get("teams")
        if (
            cached_teams
            and len(cached_teams) >= 25
            and self.profiles_cache.get("norm_v") == 4
            and (now - self.profiles_cache.get("ts", 0) < PROFILES_TTL_SECONDS)
        ):
            return cached_teams

        url = "https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba/statistics/byathlete"
        teams: Dict[str, Dict[str, Dict[str, Any]]] = {}

        sort_passes = (
            ("general.avgMinutes:desc", 6),
            ("offensive.avgPoints:desc", 4),
        )

        for sort_expr, max_pages in sort_passes:
            for page in range(1, max_pages + 1):
                data = self._get(
                    url,
                    params={
                        "region": "us", "lang": "en", "contentorigin": "espn",
                        "isqualified": "false", "seasontype": "2",
                        "limit": "100", "page": str(page), "sort": sort_expr,
                    },
                )
                if not data:
                    break

                cat_keys_map = {
                    cat.get("name", ""): [str(n) for n in (cat.get("names") or cat.get("labels") or [])]
                    for cat in data.get("categories", [])
                }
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

                    pos = (
                        str(ath["position"].get("abbreviation", "")).upper()
                        if isinstance(ath.get("position"), dict)
                        else ""
                    )
                    stat_map: Dict[str, float] = {}
                    for ecat in entry.get("categories", []):
                        keys = cat_keys_map.get(ecat.get("name", ""), [])
                        vals = ecat.get("values") or ecat.get("totals") or []
                        for k, v in zip(keys, vals):
                            stat_map[k] = _parse_float(v)

                    mpg = stat_map.get("avgMinutes", stat_map.get("MIN", 0.0))
                    gp = stat_map.get("gamesPlayed", stat_map.get("GP", 0.0))
                    pts = stat_map.get("avgPoints", stat_map.get("PTS", 0.0))
                    reb = stat_map.get("avgRebounds", stat_map.get("REB", 0.0))
                    ast = stat_map.get("avgAssists", stat_map.get("AST", 0.0))

                    if gp < 1 or (mpg < 4.0 and pts < 6.0):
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

        stats_cache = _load_json(NBA_STATS_CACHE_PATH)
        for p_norm, st in (stats_cache.get("players") or {}).items():
            t_abbr = normalize_team(st.get("team", ""))
            if not t_abbr:
                continue
            pts_v = _parse_float(st.get("pts"))
            mpg_v = _parse_float(st.get("mpg"))
            if p_norm not in teams.setdefault(t_abbr, {}) and (pts_v >= 8.0 or mpg_v >= 12.0):
                teams[t_abbr][p_norm] = {
                    "name": st.get("name", p_norm),
                    "norm": p_norm,
                    "pos": str(st.get("pos") or "").upper(),
                    "gp": max(1, int(_parse_float(st.get("gp")))),
                    "mpg": round(mpg_v or 24.0, 1),
                    "pts": round(pts_v, 1),
                    "reb": round(_parse_float(st.get("reb")), 1),
                    "ast": round(_parse_float(st.get("ast")), 1),
                }

        if teams:
            formatted = {t: list(players.values()) for t, players in teams.items()}
            self.profiles_cache = {"ts": now, "norm_v": 4, "teams": formatted}
            self._dirty_profiles = True
            return formatted

        return cached_teams or {}

    # ------------------------------------------------------------------
    # 3. NFL League Skill-Player Profiles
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

        for cat_slug, max_pages in (("offense:receiving", 3), ("offense:rushing", 2), ("offense:passing", 1)):
            for page in range(1, max_pages + 1):
                data = self._get(
                    url,
                    params={
                        "region": "us", "lang": "en", "contentorigin": "espn",
                        "isqualified": "false", "seasontype": "2",
                        "category": cat_slug, "limit": "100", "page": str(page),
                    },
                )
                if not data:
                    break
                cat_keys_map = {
                    cat.get("name", ""): [str(n) for n in (cat.get("names") or cat.get("labels") or [])]
                    for cat in data.get("categories", [])
                }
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
                    pos = (
                        str(ath["position"].get("abbreviation", "")).upper()
                        if isinstance(ath.get("position"), dict)
                        else ""
                    )
                    stat_map: Dict[str, float] = {}
                    for ecat in entry.get("categories", []):
                        keys = cat_keys_map.get(ecat.get("name", ""), [])
                        vals = ecat.get("values") or ecat.get("totals") or []
                        for k, v in zip(keys, vals):
                            stat_map[k] = _parse_float(v)
                    gp = max(1.0, stat_map.get("gamesPlayed", stat_map.get("GP", 0.0)))
                    norm = normalize_name(full_name)
                    existing = teams.setdefault(team_abbr, {}).get(norm, {
                        "name": full_name, "norm": norm, "pos": pos, "gp": int(gp),
                        "rec_pg": 0.0, "rec_ypg": 0.0, "rush_att_pg": 0.0, "rush_ypg": 0.0, "pass_ypg": 0.0,
                    })
                    existing["pos"] = existing["pos"] or pos
                    existing["gp"] = max(existing["gp"], int(gp))
                    existing["rec_pg"] = round(max(existing["rec_pg"], stat_map.get("receptionsPerGame", stat_map.get("receptions", 0.0) / gp)), 1)
                    existing["rec_ypg"] = round(max(existing["rec_ypg"], stat_map.get("receivingYardsPerGame", stat_map.get("receivingYards", 0.0) / gp)), 1)
                    existing["rush_att_pg"] = round(max(existing["rush_att_pg"], stat_map.get("rushingAttemptsPerGame", stat_map.get("rushingAttempts", 0.0) / gp)), 1)
                    existing["rush_ypg"] = round(max(existing["rush_ypg"], stat_map.get("rushingYardsPerGame", stat_map.get("rushingYards", 0.0) / gp)), 1)
                    existing["pass_ypg"] = round(max(existing["pass_ypg"], stat_map.get("passingYardsPerGame", stat_map.get("passingYards", 0.0) / gp)), 1)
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
    # 4. Live Injuries Fetchers (With Freshness + Recovery Reconciliation)
    # ------------------------------------------------------------------
    def _fetch_espn_league_injuries(self, sport_key: str, url: str, norm_team_fn) -> Dict[str, List[Dict[str, Any]]]:
        data = self._get(url)
        if not data:
            return {}

        by_team: Dict[str, List[Dict[str, Any]]] = {}
        seen_out_keys: Set[str] = set()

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
                fantasy_abbr = (
                    details["fantasyStatus"].get("abbreviation", "")
                    if isinstance(details.get("fantasyStatus"), dict)
                    else ""
                )
                comment = item.get("shortComment") or item.get("longComment") or ""
                severity = _classify_injury_status(status_str or fantasy_abbr, comment)
                if severity == "ACTIVE":
                    continue

                norm = normalize_name(name)
                days_out = 0
                baked_in = False
                if severity in ("HARD_OUT", "DOUBTFUL"):
                    seen_out_keys.add(f"{sport_key}:{team_abbr}:{norm}")
                    days_out = self._record_out_freshness(sport_key, team_abbr, norm, item.get("date"))
                    baked_in = days_out >= BAKED_IN_DAYS

                by_team.setdefault(team_abbr, []).append({
                    "name": name,
                    "norm": norm,
                    "status": status_str or fantasy_abbr,
                    "severity": severity,
                    "days_out": days_out,
                    "baked_in": baked_in,
                })

        if by_team:
            self._reconcile_recovered_players(sport_key, seen_out_keys)

        return by_team

    def fetch_live_injuries(self, force: bool = False) -> Dict[str, List[Dict[str, Any]]]:
        now = time.time()
        if not force and self._injuries_mem and (now - self._injuries_ts < INJURIES_TTL_SECONDS):
            return self._injuries_mem
        fetched = self._fetch_espn_league_injuries(
            "nba",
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
            "nfl",
            "https://site.api.espn.com/apis/site/v2/sports/football/nfl/injuries",
            normalize_nfl_team,
        )
        if fetched:
            self._nfl_injuries_mem = fetched
            self._nfl_injuries_ts = now
        return self._nfl_injuries_mem

    # ------------------------------------------------------------------
    # 5. NBA Team Vacuum + Pending Q/D Watch + Star Return Summary
    # ------------------------------------------------------------------
    def _team_out_summary(
        self,
        team_abbr: str,
        roster: List[Dict[str, Any]],
        injuries: List[Dict[str, Any]],
        exclude_norm: str = "",
    ) -> Dict[str, Any]:
        rotation = [p for p in roster if p["mpg"] >= 15.0 or p["pts"] >= 12.0] or roster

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
        baked_in_names: List[str] = []
        unprofiled_fresh_out: List[str] = []
        out_norms: Set[str] = set()

        # V2.7 Broadened Q/D tracking (includes Doubtful as unsettled + rotation contributors)
        q_stars_pts: List[Dict[str, Any]] = []
        q_stars_ast: List[Dict[str, Any]] = []
        q_stars_reb: List[Dict[str, Any]] = []
        q_rotation_starters: List[Dict[str, Any]] = []
        opp_q_bigs: List[Dict[str, Any]] = []

        missing_ast = missing_pts = missing_reb = 0.0
        top3_ast_out = top2_pts_out = top3_reb_out = 0
        top1_ast_out = top1_reb_out = False

        for inj in injuries:
            if inj["norm"] == exclude_norm:
                continue
            prof = _lookup_roster_player(inj["norm"], roster_by_norm)
            if not prof:
                if (
                    inj["severity"] in ("HARD_OUT", "DOUBTFUL")
                    and not inj.get("baked_in")
                    and len(roster) < 8
                ):
                    unprofiled_fresh_out.append(_short_name(inj["name"]))
                continue

            sev = inj["severity"]

            # Track unsettled Q & DOUBTFUL tags for Under freeze logic
            if sev in ("QUESTIONABLE", "DOUBTFUL"):
                if prof["norm"] in top2_pts or prof["pts"] >= 14.0:
                    q_stars_pts.append(prof)
                if prof["norm"] in top3_ast or prof["ast"] >= 3.5:
                    q_stars_ast.append(prof)
                if prof["norm"] in top3_reb or prof["reb"] >= 5.5 or (prof.get("pos") in ("C", "PF") and prof["mpg"] >= 18.0):
                    q_stars_reb.append(prof)
                if prof["mpg"] >= 26.0:
                    q_rotation_starters.append(prof)
                if (top1_reb_player and prof["norm"] == top1_reb_player["norm"]) or (
                    prof.get("pos") == "C" and prof["mpg"] >= 20.0
                ) or prof["reb"] >= 7.0:
                    opp_q_bigs.append(prof)

            if sev in ("HARD_OUT", "DOUBTFUL"):
                out_norms.add(prof["norm"])
                if inj.get("baked_in"):
                    if prof["norm"] in top2_pts or prof["norm"] in top3_ast or prof["norm"] in top3_reb:
                        baked_in_names.append(_short_name(prof["name"]))
                    continue

                weight = 1.0 if sev == "HARD_OUT" else 0.75
                out_players.append(prof)
                missing_ast += prof["ast"] * weight
                missing_pts += prof["pts"] * weight
                missing_reb += prof["reb"] * weight

                if prof["norm"] in top3_ast:
                    top3_ast_out += 1
                if prof["norm"] == top1_ast:
                    top1_ast_out = True
                if prof["norm"] in top2_pts:
                    top2_pts_out += 1
                if prof["norm"] in top3_reb:
                    top3_reb_out += 1
                if top1_reb_player and prof["norm"] == top1_reb_player["norm"] and top1_reb_player["reb"] >= 7.5:
                    top1_reb_out = True

        ret_norms = self._get_recent_return_norms("nba", team_abbr)
        returned_stars = [
            p for p in rotation
            if p["norm"] in ret_norms
            and p["norm"] != exclude_norm
            and p["norm"] not in out_norms
            and (p["norm"] in top2_pts or p["norm"] == top1_ast)
        ]

        active_guards = [
            p for p in rotation
            if p["norm"] not in out_norms and p.get("pos", "").upper() in ("PG", "SG", "G")
        ]
        active_guards.sort(key=lambda x: (x["ast"], x["mpg"]), reverse=True)

        return {
            "team": team_abbr,
            "out_players": out_players,
            "baked_in_names": baked_in_names,
            "unprofiled_out": unprofiled_fresh_out,
            "returned_stars": returned_stars,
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
            "q_rotation_starters": q_rotation_starters,
            "opp_q_bigs": opp_q_bigs,
            "next_playmakers": {p["norm"] for p in active_guards[:2]},
        }

    # ------------------------------------------------------------------
    # 6. Main Router (NBA & NFL)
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
        hours_to_tip: Optional[float] = None,
    ) -> Dict[str, Any]:
        sport_l = (sport or "").lower().strip()
        if sport_l == "nba":
            return self._evaluate_nba_vacuum(
                player_name, team, opponent, market, side, ev_pct, injuries_by_team, hours_to_tip
            )
        if sport_l == "nfl":
            return self._evaluate_nfl_vacuum(
                player_name, team, opponent, market, side, ev_pct, injuries_by_team, hours_to_tip
            )
        return {
            "available": False, "score_delta": 0, "gate": "PASS",
            "flags": [], "has_fresh_pts_vacuum": False, "freeze_lock": False,
            "summary": "Vacuum: N/A",
        }

    def _evaluate_nba_vacuum(
        self,
        player_name: str,
        team: str,
        opponent: str,
        market: str,
        side: str,
        ev_pct: float,
        injuries_by_team: Optional[Dict[str, List[Dict[str, Any]]]] = None,
        hours_to_tip: Optional[float] = None,
    ) -> Dict[str, Any]:
        stat_key = MARKET_ALIASES.get(market.lower().strip())
        if not stat_key:
            return {
                "available": False, "score_delta": 0, "gate": "PASS",
                "flags": [], "has_fresh_pts_vacuum": False, "freeze_lock": False,
                "summary": "Vacuum: Unmapped stat",
            }

        team_abbr = normalize_team(team)
        opp_abbr = normalize_team(opponent)
        side_l = side.lower().strip()
        target_norm = normalize_name(player_name)

        profiles = self._ensure_team_profiles()
        injuries = injuries_by_team if injuries_by_team is not None else self.fetch_live_injuries()
        team_roster = profiles.get(team_abbr, [])
        opp_roster = profiles.get(opp_abbr, [])

        if not team_roster:
            return {
                "available": False, "score_delta": 0, "gate": "PASS",
                "flags": [], "has_fresh_pts_vacuum": False, "freeze_lock": False,
                "summary": "Vacuum: No roster cache",
            }

        team_inj = injuries.get(team_abbr, [])
        opp_inj = injuries.get(opp_abbr, [])

        for inj in team_inj:
            if inj["norm"] == target_norm:
                if inj["severity"] in ("HARD_OUT", "DOUBTFUL"):
                    return {
                        "available": True, "score_delta": -50, "gate": "HARD_VETO",
                        "flags": [f"Target {inj['status']}"],
                        "has_fresh_pts_vacuum": False, "freeze_lock": True,
                        "summary": f"⚠️ VETO: {player_name} is {inj['status']}",
                    }
                if inj["severity"] == "QUESTIONABLE" and side_l == "over":
                    return {
                        "available": True, "score_delta": -15, "gate": "DOWNGRADE_YELLOW",
                        "flags": [f"Target {inj['status']} on Over"],
                        "has_fresh_pts_vacuum": False, "freeze_lock": True,
                        "summary": f"⚠️ CAUTION: {player_name} is {inj['status']} (minutes risk on Over)",
                    }

        roster_by_norm = {p["norm"]: p for p in team_roster}
        target_prof = _lookup_roster_player(target_norm, roster_by_norm)
        target_pos = (target_prof.get("pos", "") if target_prof else "").upper()
        target_mpg = target_prof.get("mpg", 22.0) if target_prof else 22.0
        target_rpg = target_prof.get("reb", 4.0) if target_prof else 4.0

        is_frontcourt = target_pos in ("C", "PF", "F") or target_rpg >= 4.5
        is_perimeter_guard = target_pos in ("PG", "SG", "G") and target_rpg < 4.0
        is_early_for_qd = (hours_to_tip is None) or (hours_to_tip > QD_FREEZE_HOURS_NBA)

        team_vac = self._team_out_summary(team_abbr, team_roster, team_inj, exclude_norm=target_norm)
        opp_vac = self._team_out_summary(opp_abbr, opp_roster, opp_inj) if opp_roster else None
        is_next_playmaker = target_norm in team_vac["next_playmakers"]

        score_delta = 0
        gate = "PASS"
        freeze_lock = False
        flags: List[str] = []

        def downgrade() -> None:
            nonlocal gate
            if gate == "PASS":
                gate = "DOWNGRADE_YELLOW"

        def hard_veto() -> None:
            nonlocal gate
            gate = "HARD_VETO"

        if team_vac["unprofiled_out"] and side_l == "under":
            score_delta -= 8
            if ev_pct < 5.5:
                downgrade()
            flags.append(f"⚠️ Unprofiled OUT ({', '.join(team_vac['unprofiled_out'][:2])})")

        if team_vac["returned_stars"] and side_l == "over" and stat_key in (PTS_MARKETS | AST_MARKETS):
            ret_lbl = ", ".join(_short_name(p["name"]) for p in team_vac["returned_stars"][:2])
            score_delta -= 8
            if ev_pct < 5.0:
                downgrade()
            flags.append(f"Star Returned ({ret_lbl} — usage compression risk)")

        # 1. PLAYMAKER / ASSIST VACUUM + NEXT-MAN-UP + Q/D FREEZE (V2.7: lowered to >=14.0 MPG)
        if stat_key in AST_MARKETS:
            ast_out_names = [
                _short_name(p["name"])
                for p in sorted(team_vac["out_players"], key=lambda x: x["ast"], reverse=True)
                if p["ast"] >= 2.5
            ][:3]
            who = " + ".join(ast_out_names) if ast_out_names else "key playmakers"
            role_tag = " [Next-Man-Up Guard]" if is_next_playmaker else ""

            if team_vac["top3_ast_out"] >= 2 or team_vac["missing_ast"] >= 9.0:
                if side_l == "under" and target_mpg >= 14.0 and target_pos != "C":
                    score_delta -= (32 if is_next_playmaker else 26)
                    if ev_pct < 9.0:
                        hard_veto()
                        flags.append(f"HARD VETO: Playmaker Vacuum{role_tag} ({who} OUT, -{team_vac['missing_ast']} APG)")
                    else:
                        downgrade()
                        flags.append(f"Playmaker Vacuum{role_tag} ({who} OUT) — high EV override")
                elif side_l == "over" and target_pos != "C":
                    score_delta += (16 if is_next_playmaker else 10)
                    flags.append(f"Playmaker Vacuum Boost{role_tag} ({who} OUT, -{team_vac['missing_ast']} APG)")

            elif team_vac["top1_ast_out"] or team_vac["missing_ast"] >= 5.5:
                if side_l == "under" and target_mpg >= 14.0 and target_pos != "C":
                    score_delta -= (18 if is_next_playmaker else 14)
                    if ev_pct < (7.0 if is_next_playmaker else 6.0):
                        downgrade()
                        flags.append(f"Primary Creator OUT{role_tag} ({who})")
                elif side_l == "over" and target_pos != "C":
                    score_delta += (10 if is_next_playmaker else 5)
                    flags.append(f"Primary Creator OUT Boost{role_tag} ({who})")

            if team_vac["q_stars_ast"] and side_l == "under" and target_mpg >= 14.0 and target_pos != "C":
                q_lbl = ", ".join(f"{_short_name(p['name'])} ({p['ast']} APG)" for p in team_vac["q_stars_ast"][:2])
                score_delta -= (14 if is_next_playmaker else 11)
                if ev_pct < 7.0:
                    downgrade()
                if is_early_for_qd:
                    freeze_lock = True
                flags.append(f"Q/D Watch{role_tag}: {q_lbl}")

        # 2. SCORING / USAGE VACUUM + Q/D FREEZE (V2.7: lowered to >=14.0 MPG)
        has_fresh_pts_vacuum = bool(
            team_vac["top2_pts_out"] >= 1 or team_vac["missing_pts"] >= 20.0 or team_vac["q_stars_pts"]
        )
        if stat_key in PTS_MARKETS:
            pts_out_names = [
                _short_name(p["name"])
                for p in sorted(team_vac["out_players"], key=lambda x: x["pts"], reverse=True)
                if p["pts"] >= 12.0
            ][:3]
            who = " + ".join(pts_out_names) if pts_out_names else "top scorers"

            if team_vac["top2_pts_out"] >= 2 or team_vac["missing_pts"] >= 38.0:
                if side_l == "under" and target_mpg >= 14.0:
                    score_delta -= 24
                    if ev_pct < 9.0:
                        hard_veto()
                        flags.append(f"HARD VETO: Scoring Vacuum ({who} OUT, -{team_vac['missing_pts']} PPG)")
                    else:
                        downgrade()
                        flags.append(f"Scoring Vacuum ({who} OUT) — high EV override")
                elif side_l == "over":
                    score_delta += 10
                    flags.append(f"Scoring Vacuum Boost ({who} OUT, -{team_vac['missing_pts']} PPG)")

            elif team_vac["top2_pts_out"] >= 1 and team_vac["missing_pts"] >= 22.0:
                if side_l == "under" and target_mpg >= 14.0:
                    score_delta -= 12
                    if ev_pct < 5.5:
                        downgrade()
                        flags.append(f"Usage Vacuum ({who} OUT · needs 5.5%+ EV)")
                elif side_l == "over":
                    score_delta += 5
                    flags.append(f"Usage Vacuum Boost ({who} OUT)")

            if team_vac["q_stars_pts"] and side_l == "under" and target_mpg >= 14.0:
                q_lbl = ", ".join(f"{_short_name(p['name'])} ({p['pts']} PPG)" for p in team_vac["q_stars_pts"][:2])
                score_delta -= 11
                if ev_pct < 7.0:
                    downgrade()
                if is_early_for_qd:
                    freeze_lock = True
                flags.append(f"Q/D Watch: {q_lbl}")

        # 3. TEAMMATE GLASS / REBOUND VACUUM + Q/D FREEZE (covers wings & frontcourt >=3.5 RPG)
        if stat_key in REB_MARKETS:
            reb_out_names = [
                _short_name(p["name"])
                for p in sorted(team_vac["out_players"], key=lambda x: x["reb"], reverse=True)
                if p["reb"] >= 5.0
            ][:2]
            who = " + ".join(reb_out_names) if reb_out_names else "frontcourt"

            if team_vac["top3_reb_out"] >= 2 or team_vac["missing_reb"] >= 14.0 or team_vac["top1_reb_out"]:
                if is_frontcourt:
                    if side_l == "under":
                        score_delta -= 24
                        if ev_pct < 9.0:
                            hard_veto()
                            flags.append(f"HARD VETO: Glass Vacuum ({who} OUT, -{team_vac['missing_reb']} RPG)")
                        else:
                            downgrade()
                            flags.append(f"Glass Vacuum ({who} OUT) — high EV override")
                    elif side_l == "over":
                        score_delta += 12
                        flags.append(f"Glass Vacuum Boost ({who} OUT, -{team_vac['missing_reb']} RPG)")
                elif is_perimeter_guard and side_l == "under":
                    flags.append(f"Frontcourt OUT ({who}) — low perimeter reb impact")

            if team_vac["q_stars_reb"] and (is_frontcourt or target_rpg >= 3.5) and side_l == "under":
                q_lbl = ", ".join(f"{_short_name(p['name'])} ({p['reb']} RPG)" for p in team_vac["q_stars_reb"][:2])
                score_delta -= 12
                if ev_pct < 7.0:
                    downgrade()
                if is_early_for_qd:
                    freeze_lock = True
                flags.append(f"Q/D Glass Watch: {q_lbl}")

        # 4. OPPONENT STARTING BIG OUT OR Q/D
        if stat_key in REB_MARKETS and opp_vac:
            if opp_vac["top1_reb_out"] and is_frontcourt:
                opp_big = _short_name(opp_vac["top1_reb_name"])
                if side_l == "over":
                    score_delta += 10
                    flags.append(f"Opp #1 Glass OUT ({opp_abbr}: {opp_big})")
                elif side_l == "under":
                    score_delta -= 14
                    if ev_pct < 6.5:
                        downgrade()
                        flags.append(f"Opp #1 Glass OUT ({opp_abbr}: {opp_big} · risky big Under)")
            elif opp_vac["opp_q_bigs"] and (is_frontcourt or target_rpg >= 3.5) and side_l == "under":
                opp_q_lbl = ", ".join(_short_name(p["name"]) for p in opp_vac["opp_q_bigs"][:1])
                score_delta -= 8
                if is_early_for_qd:
                    freeze_lock = True
                    downgrade()
                flags.append(f"Opp Big Q/D ({opp_abbr}: {opp_q_lbl})")

        # 5. GENERAL HIGH-MINUTE STARTER Q/D FREEZE ON UNDERS (>1.5h to tip)
        if side_l == "under" and is_early_for_qd and team_vac["q_rotation_starters"] and not freeze_lock:
            st_lbl = ", ".join(_short_name(p["name"]) for p in team_vac["q_rotation_starters"][:2])
            freeze_lock = True
            score_delta -= 6
            downgrade()
            flags.append(f"Starter Q/D Pending ({st_lbl} — wait <=1.5h)")

        if team_vac["baked_in_names"] and not flags:
            summary = f"Vacuum: Baked-In ({', '.join(team_vac['baked_in_names'][:2])} 7d+)"
        else:
            summary = " · ".join(flags) if flags else "Vacuum: Clean (No role conflict)"

        return {
            "available": True,
            "score_delta": score_delta,
            "gate": gate,
            "freeze_lock": freeze_lock,
            "flags": flags,
            "target_pos": target_pos,
            "target_mpg": target_mpg,
            "target_rpg": target_rpg,
            "has_fresh_pts_vacuum": has_fresh_pts_vacuum,
            "missing_team_ast": team_vac["missing_ast"],
            "missing_team_pts": team_vac["missing_pts"],
            "missing_team_reb": team_vac["missing_reb"],
            "baked_in_names": team_vac["baked_in_names"],
            "summary": summary,
        }

    # ------------------------------------------------------------------
    # 7. NFL Target, Carry, & QB Vacuum Engine (With Q/D Freeze & Freshness)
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
        hours_to_tip: Optional[float] = None,
    ) -> Dict[str, Any]:
        stat_key = MARKET_ALIASES.get(market.lower().strip())
        if not stat_key:
            return {
                "available": False, "score_delta": 0, "gate": "PASS",
                "flags": [], "has_fresh_pts_vacuum": False, "freeze_lock": False,
                "summary": "NFL Vacuum: Unmapped stat",
            }

        team_abbr = normalize_nfl_team(team)
        side_l = side.lower().strip()
        target_norm = normalize_name(player_name)

        profiles = self._ensure_nfl_team_profiles()
        injuries = injuries_by_team if injuries_by_team is not None else self.fetch_live_nfl_injuries()
        roster = profiles.get(team_abbr, [])
        if not roster:
            return {
                "available": False, "score_delta": 0, "gate": "PASS",
                "flags": [], "has_fresh_pts_vacuum": False, "freeze_lock": False,
                "summary": "NFL Vacuum: No roster cache",
            }

        team_inj = injuries.get(team_abbr, [])
        for inj in team_inj:
            if inj["norm"] == target_norm:
                if inj["severity"] in ("HARD_OUT", "DOUBTFUL"):
                    return {
                        "available": True, "score_delta": -50, "gate": "HARD_VETO",
                        "flags": [f"Target {inj['status']}"],
                        "has_fresh_pts_vacuum": False, "freeze_lock": True,
                        "summary": f"⚠️ VETO: {player_name} is {inj['status']}",
                    }
                if inj["severity"] == "QUESTIONABLE" and side_l == "over":
                    return {
                        "available": True, "score_delta": -15, "gate": "DOWNGRADE_YELLOW",
                        "flags": [f"Target {inj['status']} on Over"],
                        "has_fresh_pts_vacuum": False, "freeze_lock": True,
                        "summary": f"⚠️ CAUTION: {player_name} is {inj['status']} (snap risk on Over)",
                    }

        roster_by_norm = {p["norm"]: p for p in roster}
        top2_rec = {p["norm"] for p in sorted(roster, key=lambda x: x["rec_ypg"], reverse=True)[:2]}
        top1_rush = next((p["norm"] for p in sorted(roster, key=lambda x: x["rush_att_pg"], reverse=True)[:1]), "")
        qb1 = next(
            (p["norm"] for p in sorted(roster, key=lambda x: x["pass_ypg"], reverse=True)[:1] if p["pass_ypg"] >= 160.0),
            "",
        )

        out_rec: List[Dict[str, Any]] = []
        q_rec: List[Dict[str, Any]] = []
        out_rb1: Optional[Dict[str, Any]] = None
        q_rb1: Optional[Dict[str, Any]] = None
        qb1_out: Optional[Dict[str, Any]] = None
        baked_in_names: List[str] = []

        for inj in team_inj:
            if inj["norm"] == target_norm:
                continue
            prof = _lookup_roster_player(inj["norm"], roster_by_norm)
            if not prof:
                continue

            sev = inj["severity"]
            if sev in ("QUESTIONABLE", "DOUBTFUL"):
                if prof["norm"] in top2_rec and (prof["rec_pg"] >= 4.0 or prof["rec_ypg"] >= 55.0):
                    q_rec.append(prof)
                if prof["norm"] == top1_rush and (prof["rush_att_pg"] >= 10.0 or prof["rush_ypg"] >= 45.0):
                    q_rb1 = prof

            if sev in ("HARD_OUT", "DOUBTFUL"):
                if inj.get("baked_in"):
                    if prof["norm"] in top2_rec or prof["norm"] in (top1_rush, qb1):
                        baked_in_names.append(_short_name(prof["name"]))
                    continue
                if prof["norm"] in top2_rec and (prof["rec_pg"] >= 4.0 or prof["rec_ypg"] >= 55.0):
                    out_rec.append(prof)
                if prof["norm"] == top1_rush and (prof["rush_att_pg"] >= 10.0 or prof["rush_ypg"] >= 45.0):
                    out_rb1 = prof
                if prof["norm"] == qb1:
                    qb1_out = prof

        is_early_for_qd = (hours_to_tip is None) or (hours_to_tip > QD_FREEZE_HOURS_NFL)
        score_delta = 0
        gate = "PASS"
        freeze_lock = False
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
                    score_delta -= 20
                    if ev_pct < 8.0:
                        gate = "HARD_VETO"
                        flags.append(f"HARD VETO: Target Vacuum ({who} OUT)")
                    else:
                        downgrade()
                        flags.append(f"Target Vacuum ({who} OUT) — high EV override")
                elif side_l == "over":
                    score_delta += 10
                    flags.append(f"Target Funnel Boost ({who} OUT)")
            if q_rec and side_l == "under":
                q_lbl = ", ".join(f"{_short_name(p['name'])} ({p['rec_pg']} rec/g)" for p in q_rec[:2])
                score_delta -= 10
                if ev_pct < 7.0:
                    downgrade()
                if is_early_for_qd:
                    freeze_lock = True
                flags.append(f"Q/D Watch: {q_lbl}")

        if stat_key in NFL_RUSH_MARKETS:
            if out_rb1:
                rb_lbl = _short_name(out_rb1["name"])
                if side_l == "under":
                    score_delta -= 22
                    if ev_pct < 8.5:
                        gate = "HARD_VETO"
                        flags.append(f"HARD VETO: Carry Vacuum (RB1 {rb_lbl} OUT)")
                elif side_l == "over":
                    score_delta += 12
                    flags.append(f"Carry Vacuum Boost (RB1 {rb_lbl} OUT)")
            elif q_rb1 and side_l == "under":
                rb_lbl = _short_name(q_rb1["name"])
                score_delta -= 10
                if ev_pct < 7.0:
                    downgrade()
                if is_early_for_qd:
                    freeze_lock = True
                flags.append(f"Q/D Watch: RB1 {rb_lbl}")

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

        if baked_in_names and not flags:
            summary = f"NFL Vacuum: Baked-In ({', '.join(baked_in_names[:2])} 7d+)"
        else:
            summary = " · ".join(flags) if flags else "NFL Vacuum: Clean"

        return {
            "available": True,
            "score_delta": score_delta,
            "gate": gate,
            "freeze_lock": freeze_lock,
            "flags": flags,
            "has_fresh_pts_vacuum": False,
            "summary": summary,
        }
