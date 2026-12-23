"""
modules/injury_vacuum.py
Module 2 of Scanner V2: NBA Usage-Vacuum & Injury-Impact Engine
Cross-references ESPN live injuries with a 12h cached league player-profile map
to flag playmaker, scoring, and glass vacuums before an alert can ring Green.
Zero API keys required. Automatically persists cache inside SCANNER_CACHE_DIR.
"""

from __future__ import annotations

import json
import os
import re
import time
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

CACHE_DIR = Path(os.getenv("SCANNER_CACHE_DIR", "cache"))
PROFILES_CACHE_PATH = CACHE_DIR / "nba_team_profiles_cache.json"

PROFILES_TTL_SECONDS = 12 * 3600   # Refresh league player averages every 12h
INJURIES_TTL_SECONDS = 10 * 60     # Keep live injury snapshot fresh within a run
REQUEST_PAUSE_SECONDS = 0.35

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; PropScannerV2/1.0)",
    "Accept": "application/json",
}

# Canonical 3-letter NBA abbreviations mapped from ESPN / PropLine / full names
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

MARKET_ALIASES: Dict[str, str] = {
    "points": "PTS", "pts": "PTS", "player_points": "PTS",
    "rebounds": "REB", "reb": "REB", "player_rebounds": "REB",
    "assists": "AST", "ast": "AST", "player_assists": "AST",
    "threes": "3PM", "3pm": "3PM", "3pt": "3PM", "player_threes": "3PM",
    "pra": "PRA", "pts+reb+ast": "PRA", "p+r+a": "PRA", "player_points_rebounds_assists": "PRA",
    "p+r": "P+R", "pts+reb": "P+R", "player_points_rebounds": "P+R",
    "p+a": "P+A", "pts+ast": "P+A", "player_points_assists": "P+A",
    "r+a": "R+A", "reb+ast": "R+A", "player_rebounds_assists": "R+A",
}

AST_MARKETS = {"AST", "P+A", "R+A", "PRA"}
PTS_MARKETS = {"PTS", "P+A", "P+R", "PRA", "3PM"}
REB_MARKETS = {"REB", "P+R", "R+A", "PRA"}


def normalize_name(name: str) -> str:
    nfkd = unicodedata.normalize("NFKD", name or "")
    ascii_str = "".join(c for c in nfkd if not unicodedata.combining(c))
    cleaned = re.sub(r"[^a-z0-9\s]", "", ascii_str.lower()).strip()
    cleaned = re.sub(r"\b(jr|sr|ii|iii|iv)\b", "", cleaned).strip()
    return re.sub(r"\s+", " ", cleaned)


def normalize_team(team_raw: str) -> str:
    if not team_raw:
        return ""
    key = re.sub(r"[^A-Z0-9\s]", "", str(team_raw).upper()).strip()
    return NBA_TEAM_ALIASES.get(key, key[:3])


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


def _classify_injury_status(status_text: str) -> str:
    s = (status_text or "").strip().lower()
    if any(k in s for k in ("out", "suspended", "inactive", "ineligible")):
        return "HARD_OUT"
    if "doubtful" in s:
        return "DOUBTFUL"
    if any(k in s for k in ("questionable", "day-to-day", "gtd", "probable")):
        return "GTD"
    return "ACTIVE"


def _short_name(full_name: str) -> str:
    parts = (full_name or "").strip().split()
    if len(parts) >= 2:
        return f"{parts[0][0]}. {parts[-1]}"
    return full_name


class InjuryVacuumEngine:
    """Evaluates NBA teammate & opponent injury vacuums against prop direction."""

    def __init__(self, session: Optional[requests.Session] = None) -> None:
        self.session = session or requests.Session()
        self.session.headers.update(HEADERS)
        self.profiles_cache: Dict[str, Any] = _load_json(PROFILES_CACHE_PATH)
        self._dirty_profiles = False
        self._injuries_mem: Dict[str, List[Dict[str, Any]]] = {}
        self._injuries_ts: float = 0.0

    def save_caches(self) -> None:
        if self._dirty_profiles:
            _save_json(PROFILES_CACHE_PATH, self.profiles_cache)
            self._dirty_profiles = False

    def _get(self, url: str, params: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        try:
            time.sleep(REQUEST_PAUSE_SECONDS)
            resp = self.session.get(url, params=params, timeout=15)
            if resp.status_code != 200:
                return None
            return resp.json()
        except (requests.RequestException, ValueError):
            return None

    # ------------------------------------------------------------------
    # 1. League Player Profiles (Cached 12h in SCANNER_CACHE_DIR)
    # ------------------------------------------------------------------
    def _ensure_team_profiles(self) -> Dict[str, List[Dict[str, Any]]]:
        now = time.time()
        cached_teams = self.profiles_cache.get("teams")
        if cached_teams and (now - self.profiles_cache.get("ts", 0) < PROFILES_TTL_SECONDS):
            return cached_teams

        url = "https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba/statistics/byathlete"
        teams: Dict[str, Dict[str, Dict[str, Any]]] = {}

        # Pull up to 6 pages x 100 players (covers every active NBA rotation player)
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

            top_cats = data.get("categories", [])
            cat_keys_map: Dict[str, List[str]] = {}
            for cat in top_cats:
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

                # Determine team abbreviation (ESPN uses teamShortName or teams list)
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
            self.profiles_cache = {"ts": now, "teams": formatted}
            self._dirty_profiles = True
            return formatted

        return cached_teams or {}

    # ------------------------------------------------------------------
    # 2. Live NBA Injuries Fetcher (In-memory cache per run)
    # ------------------------------------------------------------------
    def fetch_live_injuries(self, force: bool = False) -> Dict[str, List[Dict[str, Any]]]:
        now = time.time()
        if not force and self._injuries_mem and (now - self._injuries_ts < INJURIES_TTL_SECONDS):
            return self._injuries_mem

        data = self._get("https://site.api.espn.com/apis/site/v2/sports/basketball/nba/injuries")
        if not data:
            return self._injuries_mem

        by_team: Dict[str, List[Dict[str, Any]]] = {}
        for team_block in data.get("injuries", []):
            block_team = normalize_team(team_block.get("displayName", ""))
            for item in team_block.get("injuries", []):
                ath = item.get("athlete", {})
                name = ath.get("displayName", "")
                if not name:
                    continue

                ath_team_raw = ""
                if isinstance(ath.get("team"), dict):
                    ath_team_raw = ath["team"].get("abbreviation") or ath["team"].get("displayName") or ""
                team_abbr = normalize_team(ath_team_raw) or block_team
                if not team_abbr:
                    continue

                status_str = item.get("status", "")
                details = item.get("details", {}) or {}
                fantasy_abbr = ""
                if isinstance(details.get("fantasyStatus"), dict):
                    fantasy_abbr = details["fantasyStatus"].get("abbreviation", "")

                severity = _classify_injury_status(status_str or fantasy_abbr)
                if severity == "ACTIVE":
                    continue

                by_team.setdefault(team_abbr, []).append({
                    "name": name,
                    "norm": normalize_name(name),
                    "status": status_str or fantasy_abbr,
                    "severity": severity,  # HARD_OUT, DOUBTFUL, or GTD
                })

        self._injuries_mem = by_team
        self._injuries_ts = now
        return by_team

    # ------------------------------------------------------------------
    # 3. Core Vacuum Evaluation Gate
    # ------------------------------------------------------------------
    def _team_out_summary(
        self,
        team_abbr: str,
        roster: List[Dict[str, Any]],
        injuries: List[Dict[str, Any]],
        exclude_norm: str = "",
    ) -> Dict[str, Any]:
        """Compute missing APG/PPG/RPG and top-leader counts for a single team."""
        # Filter to meaningful rotation players (>= 15 MPG) for leader rankings
        rotation = [p for p in roster if p["mpg"] >= 15.0] or roster

        top3_ast = {p["norm"] for p in sorted(rotation, key=lambda x: x["ast"], reverse=True)[:3]}
        top1_ast = next((p["norm"] for p in sorted(rotation, key=lambda x: x["ast"], reverse=True)[:1]), "")
        top2_pts = {p["norm"] for p in sorted(rotation, key=lambda x: x["pts"], reverse=True)[:2]}
        top3_reb = {p["norm"] for p in sorted(rotation, key=lambda x: x["reb"], reverse=True)[:3]}
        top1_reb_player = next(iter(sorted(rotation, key=lambda x: x["reb"], reverse=True)), None)

        roster_by_norm = {p["norm"]: p for p in roster}
        out_players: List[Dict[str, Any]] = []

        missing_ast = 0.0
        missing_pts = 0.0
        missing_reb = 0.0
        top3_ast_out = 0
        top1_ast_out = False
        top2_pts_out = 0
        top3_reb_out = 0
        top1_reb_out = False

        for inj in injuries:
            if inj["norm"] == exclude_norm:
                continue
            if inj["severity"] not in ("HARD_OUT", "DOUBTFUL"):
                continue

            weight = 1.0 if inj["severity"] == "HARD_OUT" else 0.75
            prof = roster_by_norm.get(inj["norm"])
            if not prof:
                continue

            out_players.append(prof)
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
        }

    def evaluate_vacuum(
        self,
        sport: str,
        player_name: str,
        team: str,
        opponent: str,
        market: str,
        side: str,          # "over" or "under"
        ev_pct: float,
        injuries_by_team: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ) -> Dict[str, Any]:
        """
        Evaluate whether teammate/opponent injuries create a usage or glass vacuum
        that conflicts with (or boosts) the alerted prop.
        """
        if sport.lower() != "nba":
            return {"available": False, "score_delta": 0, "gate": "PASS", "flags": [], "summary": "Vacuum: N/A"}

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

        # --- Safety Net: Check target player's own injury status ---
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
                if inj["severity"] == "GTD" and side_l == "over":
                    return {
                        "available": True,
                        "score_delta": -15,
                        "gate": "DOWNGRADE_YELLOW",
                        "flags": [f"Target {inj['status']} on Over"],
                        "summary": f"⚠️ CAUTION: {player_name} is {inj['status']} (minutes risk on Over)",
                    }

        # Look up target player's profile (position + averages) for role-aware gating
        target_prof = next((p for p in team_roster if p["norm"] == target_norm), None)
        target_pos = (target_prof.get("pos", "") if target_prof else "").upper()
        target_mpg = target_prof.get("mpg", 22.0) if target_prof else 22.0
        target_rpg = target_prof.get("reb", 4.0) if target_prof else 4.0

        is_frontcourt = target_pos in ("C", "PF", "F") or target_rpg >= 4.5
        is_perimeter_guard = target_pos in ("PG", "SG", "G") and target_rpg < 4.0

        team_vac = self._team_out_summary(team_abbr, team_roster, team_inj, exclude_norm=target_norm)
        opp_vac = self._team_out_summary(opp_abbr, opp_roster, opp_inj) if opp_roster else None

        score_delta = 0
        gate = "PASS"
        flags: List[str] = []

        def downgrade() -> None:
            nonlocal gate
            if gate == "PASS":
                gate = "DOWNGRADE_YELLOW"

        # --- 1. PLAYMAKER / ASSIST VACUUM (The Podziemski Fix) ---
        if stat_key in AST_MARKETS:
            ast_out_names = [_short_name(p["name"]) for p in sorted(team_vac["out_players"], key=lambda x: x["ast"], reverse=True) if p["ast"] >= 2.5][:3]
            who = " + ".join(ast_out_names) if ast_out_names else "key playmakers"

            if team_vac["top3_ast_out"] >= 2 or team_vac["missing_ast"] >= 9.0:
                if side_l == "under" and target_mpg >= 18.0 and target_pos != "C":
                    score_delta -= 25
                    if ev_pct < 7.5:
                        downgrade()
                        flags.append(f"VETO: Playmaker Vacuum ({who} OUT, -{team_vac['missing_ast']} APG · needs 7.5%+ EV)")
                    else:
                        flags.append(f"Playmaker Vacuum ({who} OUT) — high EV override")
                elif side_l == "over" and target_pos != "C":
                    score_delta += 12
                    flags.append(f"Playmaker Vacuum Boost ({who} OUT, -{team_vac['missing_ast']} APG)")

            elif team_vac["top1_ast_out"] or team_vac["missing_ast"] >= 5.5:
                if side_l == "under" and target_mpg >= 18.0 and target_pos != "C":
                    score_delta -= 12
                    if ev_pct < 5.5:
                        downgrade()
                        flags.append(f"Primary Creator OUT ({who} · needs 5.5%+ EV)")
                elif side_l == "over" and target_pos != "C":
                    score_delta += 6
                    flags.append(f"Primary Creator OUT Boost ({who})")

        # --- 2. SCORING / USAGE VACUUM ---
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

        # --- 3. TEAMMATE GLASS / REBOUND VACUUM (Position-Aware) ---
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

        # --- 4. OPPONENT STARTING BIG OUT (Interior Mismatch) ---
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
            "gate": gate,  # "PASS", "DOWNGRADE_YELLOW", or "HARD_VETO"
            "flags": flags,
            "missing_team_ast": team_vac["missing_ast"],
            "missing_team_pts": team_vac["missing_pts"],
            "missing_team_reb": team_vac["missing_reb"],
            "summary": summary,
        }
