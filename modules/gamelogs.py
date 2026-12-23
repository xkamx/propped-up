"""
modules/gamelogs.py
Module 1 of Scanner V2: Lazy-cached L10 Game-Log Floor & Volatility Engine
Supports NBA (ESPN public JSON API) and NHL (api-web.nhle.com). Zero API keys.
"""

from __future__ import annotations

import json
import os
import re
import statistics
import time
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

CACHE_DIR = Path(os.getenv("SCANNER_CACHE_DIR", "cache"))
ID_MAP_PATH = CACHE_DIR / "id_map.json"
GAMELOG_CACHE_PATH = CACHE_DIR / "gamelogs_cache.json"

ID_TTL_SECONDS = 30 * 24 * 3600       # 30 days for player IDs
GAMELOG_TTL_SECONDS = 12 * 3600       # 12 hours for L10 logs
REQUEST_PAUSE_SECONDS = 0.45          # Respectful pacing against free APIs

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; PropScannerV2/1.0)",
    "Accept": "application/json",
}

# Normalize incoming PropLine market strings into canonical stat keys
NBA_STAT_ALIASES = {
    "points": "PTS", "pts": "PTS", "player_points": "PTS",
    "rebounds": "REB", "reb": "REB", "player_rebounds": "REB",
    "assists": "AST", "ast": "AST", "player_assists": "AST",
    "threes": "3PM", "3pm": "3PM", "3pt": "3PM", "player_threes": "3PM",
    "pra": "PRA", "pts+reb+ast": "PRA", "p+r+a": "PRA", "player_points_rebounds_assists": "PRA",
    "p+r": "P+R", "pts+reb": "P+R", "player_points_rebounds": "P+R",
    "p+a": "P+A", "pts+ast": "P+A", "player_points_assists": "P+A",
    "r+a": "R+A", "reb+ast": "R+A", "player_rebounds_assists": "R+A",
    "blocks": "BLK", "blk": "BLK", "player_blocks": "BLK",
    "steals": "STL", "stl": "STL", "player_steals": "STL",
    "stocks": "BLK+STL", "blk+stl": "BLK+STL", "player_blocks_steals": "BLK+STL",
}

NHL_STAT_ALIASES = {
    "saves": "SAVES", "goalie_saves": "SAVES", "player_total_saves": "SAVES",
    "shots": "SOG", "sog": "SOG", "shots_on_goal": "SOG", "player_shots_on_goal": "SOG",
    "points": "PTS", "pts": "PTS", "player_points": "PTS",
    "goals": "GOALS", "player_goals": "GOALS",
    "assists": "ASSISTS", "ast": "ASSISTS", "player_assists": "ASSISTS",
}


def normalize_name(name: str) -> str:
    """Strip accents, punctuation, and suffixes (Jr./III) for reliable matching."""
    nfkd = unicodedata.normalize("NFKD", name or "")
    ascii_str = "".join(c for c in nfkd if not unicodedata.combining(c))
    cleaned = re.sub(r"[^a-z0-9\s]", "", ascii_str.lower()).strip()
    cleaned = re.sub(r"\b(jr|sr|ii|iii|iv)\b", "", cleaned).strip()
    return re.sub(r"\s+", " ", cleaned)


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


def _parse_made_from_split(val: Any) -> float:
    """Parse '3-7' -> 3.0 (used by ESPN for 3PT/FG/FT)."""
    if val is None:
        return 0.0
    s = str(val).strip()
    if "-" in s:
        s = s.split("-", 1)[0]
    try:
        return float(s)
    except ValueError:
        return 0.0


def _parse_float(val: Any) -> float:
    try:
        return float(str(val).strip())
    except (ValueError, TypeError):
        return 0.0


def _parse_toi_minutes(toi: str) -> float:
    """Convert '58:42' -> 58.7 minutes."""
    if not toi or ":" not in str(toi):
        return 0.0
    try:
        mins, secs = str(toi).split(":", 1)
        return int(mins) + int(secs) / 60.0
    except ValueError:
        return 0.0


class GameLogEngine:
    """Lazy-cached L10 game-log fetcher and floor evaluator for NBA & NHL."""

    def __init__(self, session: Optional[requests.Session] = None) -> None:
        self.session = session or requests.Session()
        self.session.headers.update(HEADERS)
        self.id_map: Dict[str, Any] = _load_json(ID_MAP_PATH)
        self.log_cache: Dict[str, Any] = _load_json(GAMELOG_CACHE_PATH)
        self._dirty_ids = False
        self._dirty_logs = False

    def save_caches(self) -> None:
        """Persist updated caches to disk at the end of a scanner run."""
        if self._dirty_ids:
            _save_json(ID_MAP_PATH, self.id_map)
            self._dirty_ids = False
        if self._dirty_logs:
            _save_json(GAMELOG_CACHE_PATH, self.log_cache)
            self._dirty_logs = False

    def _get(self, url: str, params: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        try:
            time.sleep(REQUEST_PAUSE_SECONDS)
            resp = self.session.get(url, params=params, timeout=12)
            if resp.status_code != 200:
                return None
            return resp.json()
        except (requests.RequestException, ValueError):
            return None

    # ------------------------------------------------------------------
    # Player ID Resolution (Cached 30 days)
    # ------------------------------------------------------------------
    def _resolve_nba_id(self, player_name: str) -> Optional[str]:
        key = f"nba:{normalize_name(player_name)}"
        now = time.time()
        cached = self.id_map.get(key)
        if cached and (now - cached.get("ts", 0) < ID_TTL_SECONDS):
            return cached.get("id")

        data = self._get(
            "https://site.web.api.espn.com/apis/common/v3/search",
            params={"query": player_name, "limit": 5, "type": "player"},
        )
        if not data:
            return None

        target = normalize_name(player_name)
        best_id: Optional[str] = None
        for item in data.get("items", []):
            league = (item.get("league") or "").lower()
            sport = (item.get("sport") or "").lower()
            if league != "nba" and sport != "basketball":
                continue
            cand_name = normalize_name(item.get("displayName", ""))
            if cand_name == target:
                best_id = str(item.get("id"))
                break
            if best_id is None:
                best_id = str(item.get("id"))

        if best_id:
            self.id_map[key] = {"id": best_id, "name": player_name, "ts": now}
            self._dirty_ids = True
        return best_id

    def _resolve_nhl_id(self, player_name: str) -> Optional[str]:
        key = f"nhl:{normalize_name(player_name)}"
        now = time.time()
        cached = self.id_map.get(key)
        if cached and (now - cached.get("ts", 0) < ID_TTL_SECONDS):
            return cached.get("id")

        data = self._get(
            "https://search.d3.nhle.com/api/v1/search/player",
            params={"culture": "en-us", "limit": 5, "active": "true", "q": player_name},
        )
        if not isinstance(data, list) or not data:
            return None

        target = normalize_name(player_name)
        best_id: Optional[str] = None
        for item in data:
            if normalize_name(item.get("name", "")) == target:
                best_id = str(item.get("playerId"))
                break
            if best_id is None:
                best_id = str(item.get("playerId"))

        if best_id:
            self.id_map[key] = {"id": best_id, "name": player_name, "ts": now}
            self._dirty_ids = True
        return best_id

    # ------------------------------------------------------------------
    # Game-Log Fetchers (Cached 12 hours)
    # ------------------------------------------------------------------
    def fetch_nba_gamelog(self, player_name: str, limit: int = 10) -> List[Dict[str, Any]]:
        cache_key = f"nba:{normalize_name(player_name)}"
        now = time.time()
        cached = self.log_cache.get(cache_key)
        if cached and (now - cached.get("ts", 0) < GAMELOG_TTL_SECONDS):
            return cached.get("games", [])[:limit]

        athlete_id = self._resolve_nba_id(player_name)
        if not athlete_id:
            return []

        url = f"https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba/athletes/{athlete_id}/gamelog"
        data = self._get(url)
        if not data:
            return []

        labels = [str(lbl).upper() for lbl in data.get("labels", [])]
        events_meta = data.get("events", {})
        if not labels:
            return []

        # Locate regular season events (most recent first in ESPN payload)
        raw_rows: List[Dict[str, Any]] = []
        for st in data.get("seasonTypes", []):
            st_name = (st.get("displayName") or "").lower()
            if "preseason" in st_name:
                continue
            for cat in st.get("categories", []):
                for ev in cat.get("events", []):
                    ev_id = str(ev.get("eventId", ""))
                    stats_arr = ev.get("stats", [])
                    if len(stats_arr) != len(labels):
                        continue
                    row_map = dict(zip(labels, stats_arr))
                    meta = events_meta.get(ev_id, {})

                    pts = _parse_float(row_map.get("PTS"))
                    reb = _parse_float(row_map.get("REB"))
                    ast = _parse_float(row_map.get("AST"))
                    blk = _parse_float(row_map.get("BLK"))
                    stl = _parse_float(row_map.get("STL"))
                    threes = _parse_made_from_split(row_map.get("3PT"))
                    mins = _parse_float(row_map.get("MIN"))

                    if mins <= 0:
                        continue

                    raw_rows.append({
                        "date": (meta.get("gameDate") or "")[:10],
                        "home_away": "A" if meta.get("atVs") == "@" else "H",
                        "min": mins,
                        "PTS": pts,
                        "REB": reb,
                        "AST": ast,
                        "3PM": threes,
                        "BLK": blk,
                        "STL": stl,
                        "BLK+STL": blk + stl,
                        "PRA": pts + reb + ast,
                        "P+R": pts + reb,
                        "P+A": pts + ast,
                        "R+A": reb + ast,
                    })

        # Sort strictly newest -> oldest by ISO date
        raw_rows.sort(key=lambda g: g["date"], reverse=True)
        games = raw_rows[:15]

        self.log_cache[cache_key] = {"ts": now, "games": games}
        self._dirty_logs = True
        return games[:limit]

    def fetch_nhl_gamelog(self, player_name: str, limit: int = 10) -> List[Dict[str, Any]]:
        cache_key = f"nhl:{normalize_name(player_name)}"
        now = time.time()
        cached = self.log_cache.get(cache_key)
        if cached and (now - cached.get("ts", 0) < GAMELOG_TTL_SECONDS):
            return cached.get("games", [])[:limit]

        player_id = self._resolve_nhl_id(player_name)
        if not player_id:
            return []

        url = f"https://api-web.nhle.com/v1/player/{player_id}/game-log/now"
        data = self._get(url)
        if not data or not data.get("gameLog"):
            return []

        games: List[Dict[str, Any]] = []
        for g in data["gameLog"]:
            toi = _parse_toi_minutes(g.get("toi", "0:00"))
            is_goalie = "shotsAgainst" in g or "savePctg" in g

            # Skip short relief appearances for goalies so save floor stays clean
            if is_goalie and (g.get("gamesStarted", 1) == 0 or toi < 20.0):
                continue

            shots_against = _parse_float(g.get("shotsAgainst"))
            goals_against = _parse_float(g.get("goalsAgainst"))
            saves = _parse_float(g.get("saves")) if "saves" in g else max(0.0, shots_against - goals_against)

            games.append({
                "date": g.get("gameDate", ""),
                "home_away": "H" if g.get("homeRoadFlag") == "H" else "A",
                "min": round(toi, 1),
                "SAVES": saves,
                "SOG": _parse_float(g.get("shots")),
                "PTS": _parse_float(g.get("points")),
                "GOALS": _parse_float(g.get("goals")),
                "ASSISTS": _parse_float(g.get("assists")),
            })
            if len(games) >= 15:
                break

        self.log_cache[cache_key] = {"ts": now, "games": games}
        self._dirty_logs = True
        return games[:limit]

    # ------------------------------------------------------------------
    # Floor & Volatility Evaluation Gate
    # ------------------------------------------------------------------
    def evaluate_floor(
        self,
        sport: str,
        player_name: str,
        market: str,
        side: str,          # "over" or "under"
        line: float,
        ev_pct: float,
        is_home: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """
        Compute L10/L5 hit rates, median vs. line, and floor verdict.
        Returns a structured dict for the V2 composite scorer and ntfy formatter.
        """
        sport_l = sport.lower()
        side_l = side.lower()
        mkt_key = market.lower().strip()

        if sport_l == "nba":
            stat_key = NBA_STAT_ALIASES.get(mkt_key)
            games = self.fetch_nba_gamelog(player_name, limit=10) if stat_key else []
        elif sport_l == "nhl":
            stat_key = NHL_STAT_ALIASES.get(mkt_key)
            games = self.fetch_nhl_gamelog(player_name, limit=10) if stat_key else []
        else:
            return {"available": False, "score_delta": 0, "gate": "PASS", "summary": "Floor: N/A"}

        if not stat_key or len(games) < 4:
            return {
                "available": False,
                "score_delta": -4,  # Mild caution for tiny sample
                "gate": "PASS",
                "summary": f"Floor: Small sample ({len(games)}g)",
            }

        vals = [g[stat_key] for g in games if stat_key in g]
        mins = [g["min"] for g in games if g.get("min", 0) > 0]
        if len(vals) < 4:
            return {"available": False, "score_delta": -4, "gate": "PASS", "summary": "Floor: No stat data"}

        def is_hit(v: float) -> bool:
            return v > line if side_l == "over" else v < line

        l10_hits = sum(1 for v in vals if is_hit(v))
        l10_rate = l10_hits / len(vals)

        l5_vals = vals[:5]
        l5_rate = sum(1 for v in l5_vals if is_hit(v)) / len(l5_vals)

        med = round(statistics.median(vals), 1)
        avg = round(statistics.mean(vals), 1)
        avg_min = round(statistics.mean(mins), 1) if mins else 0.0

        # Home/Away split hit rate (especially helpful for NHL goalies & NBA role players)
        split_rate: Optional[float] = None
        split_label = ""
        if is_home is not None:
            flag = "H" if is_home else "A"
            split_vals = [g[stat_key] for g in games if g.get("home_away") == flag and stat_key in g]
            if len(split_vals) >= 3:
                split_rate = sum(1 for v in split_vals if is_hit(v)) / len(split_vals)
                split_label = f" · {'Home' if is_home else 'Road'} {int(split_rate * 100)}%"

        # Scoring & Gate Logic (Protects against weak-floor traps like Forsberg 31%)
        score_delta = 0
        gate = "PASS"
        reasons: List[str] = []

        if l10_rate >= 0.70:
            score_delta += 15
            reasons.append("Strong L10 floor")
        elif l10_rate >= 0.60:
            score_delta += 8
        elif l10_rate < 0.40:
            score_delta -= 18
            if ev_pct < 6.0:
                gate = "DOWNGRADE_YELLOW"
                reasons.append(f"Weak L10 ({int(l10_rate * 100)}%) on thin EV")
            else:
                reasons.append(f"Weak L10 ({int(l10_rate * 100)}%) — high EV override")

        # Median directional check
        med_supports = (med > line) if side_l == "over" else (med < line)
        if med_supports:
            score_delta += 5
        elif abs(med - line) >= 1.5:
            score_delta -= 6
            reasons.append(f"Median ({med}) opposes {side_l[0].upper()}{line}")

        # Split penalty (e.g., road goalie with <35% road hit rate)
        if split_rate is not None and split_rate < 0.35:
            score_delta -= 6
            reasons.append("Poor home/road split")

        # Recent momentum bonus/drag
        if l5_rate >= 0.80:
            score_delta += 4
        elif l5_rate <= 0.20:
            score_delta -= 6
            reasons.append("Cold L5 trend")

        summary = (
            f"Floor: L10 {int(l10_rate * 100)}% ({l10_hits}/{len(vals)}) · "
            f"L5 {int(l5_rate * 100)}% · Med {med} (Avg {avg}) · {avg_min}m{split_label}"
        )

        return {
            "available": True,
            "stat_key": stat_key,
            "sample_size": len(vals),
            "l10_rate": round(l10_rate, 3),
            "l5_rate": round(l5_rate, 3),
            "median": med,
            "avg": avg,
            "avg_min": avg_min,
            "split_rate": round(split_rate, 3) if split_rate is not None else None,
            "score_delta": score_delta,
            "gate": gate,           # "PASS" or "DOWNGRADE_YELLOW"
            "reasons": reasons,
            "summary": summary,
        }
