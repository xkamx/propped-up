"""
modules/gamelogs.py
Module 1 of Scanner V2.7: L10/L5 Game-Log Floor, Volatility, Post-Trade Hygiene, & Under Margin Engine
- Covers NBA (PTS/REB/AST/3PM/combos), NHL (SOG & Goalie Saves), and NFL (Pass/Rush/Rec)
- Current-team / post-trade log filter (flags <5 current-team games as small-sample)
- Low-integer Under median cushion & 32+ MPG starter guardrail in non-blowout spreads
- Symmetric L3 vs. L10 NBA minutes-shift gate (+/- 5.0 MPG requires 8.0%+ EV AND sharp_count >= 1)
Zero API keys and zero extra pip dependencies. Persists caches inside SCANNER_CACHE_DIR (default: state).
"""

from __future__ import annotations

import json
import os
import re
import statistics
import time
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

CACHE_DIR = Path(os.getenv("SCANNER_CACHE_DIR", "state"))
GAMELOGS_CACHE_PATH = CACHE_DIR / "gamelogs_cache.json"
ID_MAP_CACHE_PATH = CACHE_DIR / "player_id_map_cache.json"

SCHEMA_VERSION = 3
LOG_TTL_SECONDS = 6 * 3600
ID_MAP_TTL_SECONDS = 24 * 3600
REQUEST_PAUSE_SECONDS = 0.25

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; PropScannerV27/2.7)",
    "Accept": "application/json",
}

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
        "WSH": "WAS", "BRK": "BKN", "CHO": "CHA",
    },
    "nfl": {
        "GNB": "GB", "KAN": "KC", "LVR": "LV", "NWE": "NE",
        "NOR": "NO", "SFO": "SF", "TAM": "TB", "JAC": "JAX", "WSH": "WAS",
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


def _normalize_team_abbr(raw: Any, sport: str) -> str:
    if not raw:
        return ""
    s = re.sub(r"[^A-Z0-9]", "", str(raw).upper()).strip()
    if not s:
        return ""
    fixes = TEAM_ABBR_FIXES.get(sport.lower(), {})
    return fixes.get(s, s[:3])


def _parse_float(val: Any, take_first_if_dash: bool = False) -> float:
    if val is None:
        return 0.0
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).replace(",", "").strip()
    if not s or s in ("--", "-", "N/A"):
        return 0.0
    if take_first_if_dash and "-" in s and not s.startswith("-"):
        s = s.split("-", 1)[0].strip()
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
    """Evaluates L10/L5 hit rates, medians, splits, post-trade filters, and Under guardrails."""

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
                "schema_v": SCHEMA_VERSION, "nba": {}, "nfl": {}, "nhl": {}, "ts": {},
            }
            self._dirty_ids = True
        else:
            self.id_cache = raw_ids
            for k in ("nba", "nfl", "nhl", "ts"):
                self.id_cache.setdefault(k, {})
            self._dirty_ids = False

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

    def _ensure_espn_nba_ids(self) -> Dict[str, str]:
        now = time.time()
        ts = float(self.id_cache.get("ts", {}).get("nba", 0))
        existing = self.id_cache.get("nba", {})
        if existing and len(existing) >= 200 and (now - ts < ID_MAP_TTL_SECONDS):
            return existing

        url = "https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba/statistics/byathlete"
        found: Dict[str, str] = dict(existing)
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
                if pid and name:
                    found[normalize_name(name)] = pid
            pag = data.get("pagination") or {}
            if page >= int(pag.get("pages", page)):
                break

        if found:
            self.id_cache["nba"] = found
            self.id_cache.setdefault("ts", {})["nba"] = now
            self._dirty_ids = True
        return found

    def _ensure_espn_nfl_ids(self) -> Dict[str, str]:
        now = time.time()
        ts = float(self.id_cache.get("ts", {}).get("nfl", 0))
        existing = self.id_cache.get("nfl", {})
        if existing and len(existing) >= 150 and (now - ts < ID_MAP_TTL_SECONDS):
            return existing

        url = "https://site.web.api.espn.com/apis/common/v3/sports/football/nfl/statistics/byathlete"
        found: Dict[str, str] = dict(existing)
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
                    if pid and name:
                        found[normalize_name(name)] = pid
                pag = data.get("pagination") or {}
                if page >= int(pag.get("pages", page)):
                    break

        if found:
            self.id_cache["nfl"] = found
            self.id_cache.setdefault("ts", {})["nfl"] = now
            self._dirty_ids = True
        return found

    def _search_espn_player_id(self, league: str, player_name: str) -> Optional[str]:
        data = self._get_json(
            "https://site.web.api.espn.com/apis/common/v3/search",
            params={"query": player_name, "limit": "5", "type": "player"},
        )
        if not isinstance(data, dict):
            return None
        target_norm = normalize_name(player_name)
        best_id = None
        for item in data.get("items") or []:
            item_league = str(item.get("league") or "").lower()
            if league not in item_league:
                continue
            pid = str(item.get("id") or "").strip()
            disp = item.get("displayName") or ""
            if pid and normalize_name(disp) == target_norm:
                return pid
            if pid and best_id is None:
                best_id = pid
        return best_id

    def _resolve_espn_id(self, sport: str, player_name: str) -> Optional[str]:
        p_norm = normalize_name(player_name)
        if not p_norm:
            return None
        directory = self._ensure_espn_nba_ids() if sport == "nba" else self._ensure_espn_nfl_ids()
        if p_norm in directory:
            return directory[p_norm]
        pid = self._search_espn_player_id(sport, player_name)
        if pid:
            self.id_cache.setdefault(sport, {})[p_norm] = pid
            self._dirty_ids = True
            return pid
        return None

    def _resolve_nhl_id(self, player_name: str) -> Optional[str]:
        p_norm = normalize_name(player_name)
        if not p_norm:
            return None
        nhl_map = self.id_cache.setdefault("nhl", {})
        if p_norm in nhl_map:
            return nhl_map[p_norm]

        data = self._get_json(
            "https://search.d3.nhle.com/api/v1/search/athlete",
            params={"culture": "en-us", "limit": "10", "q": player_name, "active": "true"},
        )
        if not isinstance(data, list):
            return None

        best_id = None
        for item in data:
            pid = str(item.get("playerId") or "").strip()
            disp = item.get("name") or ""
            if not pid:
                continue
            if normalize_name(disp) == p_norm:
                best_id = pid
                break
            if best_id is None:
                best_id = pid

        if best_id:
            nhl_map[p_norm] = best_id
            self._dirty_ids = True
        return best_id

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

    def _fetch_nba_logs(self, player_name: str) -> List[Dict[str, Any]]:
        p_norm = normalize_name(player_name)
        cache_key = f"nba:{p_norm}"
        now = time.time()
        cached = self.logs_cache["players"].get(cache_key)
        if cached and (now - cached.get("ts", 0) < LOG_TTL_SECONDS):
            return cached.get("games", [])

        pid = self._resolve_espn_id("nba", player_name)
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
            raw_3pt = s_by_name.get(
                "threepointfieldgoalsmade-threepointfieldgoalsattempted",
                s_by_lbl.get("3PT", s_by_lbl.get("3PM")),
            )
            tpm = _parse_float(raw_3pt, take_first_if_dash=True)

            games.append({
                "date": gdate[:10], "team": g_team, "is_home": is_home, "min": round(mins, 1),
                "PTS": pts, "REB": reb, "AST": ast, "3PM": tpm,
                "PRA": pts + reb + ast, "P+R": pts + reb, "P+A": pts + ast, "R+A": reb + ast,
            })

        if games:
            self.logs_cache["players"][cache_key] = {"ts": now, "games": games}
            self._dirty_logs = True
        return games

    def _fetch_nfl_logs(self, player_name: str) -> List[Dict[str, Any]]:
        p_norm = normalize_name(player_name)
        cache_key = f"nfl:{p_norm}"
        now = time.time()
        cached = self.logs_cache["players"].get(cache_key)
        if cached and (now - cached.get("ts", 0) < LOG_TTL_SECONDS):
            return cached.get("games", [])

        pid = self._resolve_espn_id("nfl", player_name)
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
            entry: Dict[str, Any] = {"date": gdate[:10], "team": g_team, "is_home": is_home, "min": 0.0}
            has_any = False
            for src_k, dst_k in (
                ("passingyards", "PASS_YDS"),
                ("rushingyards", "RUSH_YDS"),
                ("rushingattempts", "RUSH_ATT"),
                ("receivingyards", "REC_YDS"),
                ("receptions", "REC"),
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
                    "is_home": is_home, "min": round(toi, 1), "SAVES": saves_val,
                })
            else:
                if toi <= 0.0:
                    continue
                games.append({
                    "date": str(g.get("gameDate") or "")[:10], "team": g_team,
                    "is_home": is_home, "min": round(toi, 1), "SOG": _parse_float(g.get("shots")),
                })

        if games:
            self.logs_cache["players"][cache_key] = {"ts": now, "games": games}
            self._dirty_logs = True
        return games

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

        # Flexible kwarg acceptance for V2.7 scanner.py interoperability
        if not team:
            team = kwargs.get("current_team") or kwargs.get("player_team") or kwargs.get("p_team")
        if spread_val is None and "spread" in kwargs:
            spread_val = kwargs.get("spread")

        if sport_l == "nba":
            stat_key = NBA_MARKETS.get(mkt_l)
            games = self._fetch_nba_logs(player_name) if stat_key else []
        elif sport_l == "nhl":
            stat_key = NHL_MARKETS.get(mkt_l)
            games = self._fetch_nhl_logs(player_name, stat_key) if stat_key else []
        elif sport_l == "nfl":
            stat_key = NFL_MARKETS.get(mkt_l)
            games = self._fetch_nfl_logs(player_name) if stat_key else []
        else:
            return {"available": False, "score_delta": 0, "gate": "PASS", "reasons": [], "summary": ""}

        if not stat_key:
            return {"available": False, "score_delta": 0, "gate": "PASS", "reasons": [], "summary": ""}

        valid_games = [g for g in games if stat_key in g]

        # V2.7: Post-Trade / Current-Team Log Hygiene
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

        if len(valid_games) < 4:
            if post_trade_filtered:
                gate_ss = "DOWNGRADE_YELLOW" if ev_pct < 6.5 else "PASS"
                reason_ss = [f"Post-trade small sample ({len(valid_games)}g with team)"] if gate_ss == "DOWNGRADE_YELLOW" else []
                return {
                    "available": False,
                    "sample_size": len(valid_games),
                    "post_trade_filtered": True,
                    "score_delta": -6,
                    "gate": gate_ss,
                    "reasons": reason_ss,
                    "summary": f"Floor: Post-trade sample ({len(valid_games)}g)",
                }
            return {
                "available": False,
                "sample_size": len(valid_games),
                "post_trade_filtered": False,
                "score_delta": 0,
                "gate": "PASS",
                "reasons": [],
                "summary": f"Floor: Small sample ({len(valid_games)}g)",
            }

        def _hit(val: float) -> bool:
            return (val > line) if side_l == "over" else (val < line)

        l10_games = valid_games[:10]
        l5_games = valid_games[:5]
        l10_vals = [float(g[stat_key]) for g in l10_games]
        l5_vals = [float(g[stat_key]) for g in l5_games]

        n10, n5 = len(l10_vals), len(l5_vals)
        l10_hits = sum(1 for v in l10_vals if _hit(v))
        l5_hits = sum(1 for v in l5_vals if _hit(v))
        l10_pct = int(round(100.0 * l10_hits / n10))
        l5_pct = int(round(100.0 * l5_hits / n5))

        med = round(statistics.median(l10_vals), 1)
        avg = round(sum(l10_vals) / n10, 1)

        score_delta = 0
        gate = "PASS"
        reasons: List[str] = []

        if post_trade_filtered and n10 < 5:
            score_delta -= 4
            if ev_pct < 5.5:
                gate = "DOWNGRADE_YELLOW"
                reasons.append(f"Post-trade small sample ({n10}g with team)")

        if l10_pct >= 80:
            score_delta += 10
        elif l10_pct >= 70:
            score_delta += 6
        elif l10_pct >= 60:
            score_delta += 2
        elif l10_pct < 30 and l5_pct <= 20:
            score_delta -= 22
            if ev_pct < 8.0:
                gate = "DOWNGRADE_YELLOW"
                reasons.append(f"Weak L{n10}/L{n5} floor ({l10_pct}% / {l5_pct}% · needs 8.0%+ EV)")
        elif l10_pct < 40:
            score_delta -= 14
            if ev_pct < 6.5:
                gate = "DOWNGRADE_YELLOW"
                reasons.append(f"Weak L{n10} floor ({l10_pct}% · needs 6.5%+ EV)")
        elif l10_pct < 50 and l5_pct <= 40:
            score_delta -= 6

        margin = round((med - line) if side_l == "over" else (line - med), 2)
        if margin >= 1.5 or (line >= 10.0 and margin >= line * 0.12):
            score_delta += 3
        elif margin <= -1.5 or (line >= 10.0 and margin <= -line * 0.12):
            score_delta -= 4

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

        # NBA L3 vs. L10 Minutes-Shift Gate + V2.7 Low-Integer / High-Min Under Guardrail
        min_str = ""
        l10_mpg = l3_mpg = min_diff = 0.0
        if sport_l == "nba":
            l10_mins = [float(g.get("min", 0.0)) for g in l10_games if g.get("min", 0.0) > 0]
            l3_mins = [float(g.get("min", 0.0)) for g in valid_games[:3] if g.get("min", 0.0) > 0]
            if l10_mins:
                l10_mpg = round(sum(l10_mins) / len(l10_mins), 1)
                min_str = f"{l10_mpg:.1f}m"
            if len(l3_mins) == 3 and len(l10_mins) >= 6:
                l3_mpg = round(sum(l3_mins) / 3.0, 1)
                min_diff = round(l3_mpg - l10_mpg, 1)
                if min_diff >= 5.0:
                    if side_l == "under":
                        score_delta -= 14
                        if ev_pct < 8.0 or sharp_count < 1:
                            gate = "DOWNGRADE_YELLOW"
                            reasons.append(f"Min Spike (L3 {l3_mpg:.1f}m vs L10 {l10_mpg:.1f}m · needs 8%+ EV & sharp)")
                        min_str = f"{l10_mpg:.1f}m (↑L3 {l3_mpg:.1f}m)"
                    else:
                        score_delta += 6
                        min_str = f"{l10_mpg:.1f}m (↑L3 {l3_mpg:.1f}m)"
                elif min_diff <= -5.0:
                    if side_l == "over":
                        score_delta -= 14
                        if ev_pct < 8.0 or sharp_count < 1:
                            gate = "DOWNGRADE_YELLOW"
                            reasons.append(f"Min Drop (L3 {l3_mpg:.1f}m vs L10 {l10_mpg:.1f}m · needs 8%+ EV & sharp)")
                        min_str = f"{l10_mpg:.1f}m (↓L3 {l3_mpg:.1f}m)"
                    else:
                        score_delta += 6
                        min_str = f"{l10_mpg:.1f}m (↓L3 {l3_mpg:.1f}m)"

            # V2.7 Low-Integer Under Median Cushion & 32+ MPG Starter Guardrail
            if side_l == "under" and line <= 4.5:
                if margin <= 0.0 and l10_pct < 60:
                    score_delta -= 10
                    if ev_pct < 6.5:
                        gate = "DOWNGRADE_YELLOW"
                        reasons.append(f"Thin Under cushion (Med {med:g} vs U{line:g} · needs 6.5%+ EV)")
                elif margin < 0.5 and l10_pct < 60:
                    score_delta -= 5

                non_blowout = (spread_val is None) or (abs(float(spread_val)) < 8.0)
                if l10_mpg >= 32.0 and non_blowout:
                    score_delta -= 8
                    if margin < 1.0 and ev_pct < 6.5:
                        gate = "DOWNGRADE_YELLOW"
                        reasons.append(
                            f"High-min low-line Under ({l10_mpg:.1f}m starter, Med {med:g} vs U{line:g})"
                        )

        elif sport_l == "nhl" and stat_key == "SOG":
            l10_toi = [float(g.get("min", 0.0)) for g in l10_games if g.get("min", 0.0) > 0]
            if l10_toi:
                min_str = f"{sum(l10_toi) / len(l10_toi):.1f}m TOI"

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
            "summary": " · ".join(parts),
        }
