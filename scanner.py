import json
import os
import re
import sys
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from modules.correlation_lock import CorrelationLockEngine
from modules.gamelogs import GameLogEngine
from modules.injury_vacuum import (
    InjuryVacuumEngine,
    normalize_team as normalize_nba_team,
)
from modules.matchup_rest import MatchupRestEngine, normalize_nhl_team
from modules.weather_gate import WeatherGateEngine

# ==============================================================================
# CONFIGURATION (Controlled via GitHub Secrets & Variables)
# ==============================================================================
PROPLINE_API_KEY = os.environ.get("PROPLINE_API_KEY", "").strip()
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "").strip()
ALERTS_ENABLED = os.environ.get("ALERTS_ENABLED", "true").strip().lower() != "false"
ACTIVE_BANKROLL = float(os.environ.get("ACTIVE_BANKROLL") or "14.58")
FORCE_RUN = os.environ.get("FORCE_RUN", "false").strip().lower() == "true"
TEST_PING = os.environ.get("TEST_PING", "false").strip().lower() == "true"

# Compounding guardrails
TARGET_BOOKS = ("fanduel", "draftkings")
SHARP_BOOKS = {
    "pinnacle",
    "novig",
    "prophetx",
    "circa",
    "betonlineag",
    "lowvig",
    "bookmaker",
}
MIN_ODDS = -120               # Hard Compounding vig cap
MAX_ODDS = 140                # Target odds ceiling
MIN_CONSENSUS_BOOKS = 4       # Minimum other two-way books required for fair odds
MIN_EV_DEFAULT = 3.0          # Minimum +EV% for FanDuel (all sports) & DK NFL/NHL
MIN_EV_DK_NBA = 2.0           # Lower DK NBA threshold for free 1st-half Early Exit
MIN_NBA_FTA_PER_GAME = 2.0    # FTr guardrail: block NBA Points Overs below 2.0 FTA/g
LOW_FTR_OVERRIDE_EV = 7.0     # Only pass <2.0 FTA/g Points Over if massively mispriced
MAX_HOURS_AHEAD = 36          # Ignore games starting more than 36 hours out
ACTIVE_START_HOUR_ET = 10     # 10:00 AM ET
ACTIVE_END_HOUR_ET = 23       # 11:00 PM ET (stops before 11:00 PM)
DEDUPE_HOURS = 12             # Suppress repeat alerts for 12h unless EV jumps +1.5% or tier upgrades
MAX_ALERTS_PER_RUN = 5        # Prevent phone spam on big news drops
NBA_STATS_TTL_HOURS = 12      # Refresh ESPN NBA FTA/FTr cache every 12 hours
NHL_ROSTER_TTL_HOURS = 24     # Cache NHL team rosters for player->team matching
MIN_V2_SCORE_NOTIFY = 45      # Suppress heavily penalized structural traps silently

STATE_DIR = Path(os.environ.get("SCANNER_CACHE_DIR", "state"))
STATE_FILE = STATE_DIR / "sent_alerts.json"
NBA_STATS_CACHE = STATE_DIR / "nba_stats_cache.json"
NHL_ROSTER_CACHE = STATE_DIR / "nhl_rosters_cache.json"

BASE_URL = "https://api.prop-line.com/v1"
ESPN_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; CompoundingScannerV2/2.0)"}

ESPN_INJURY_URLS = {
    "basketball_nba": "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/injuries",
    "football_nfl": "https://site.api.espn.com/apis/site/v2/sports/football/nfl/injuries",
    "hockey_nhl": "https://site.api.espn.com/apis/site/v2/sports/hockey/nhl/injuries",
}
ESPN_NBA_STATS_URL = (
    "https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba/statistics/byathlete"
)

SPORTS_CONFIG = {
    "basketball_nba": {
        "label": "NBA",
        "v2_sport": "nba",
        "markets": [
            "spreads",
            "player_points",
            "player_rebounds",
            "player_assists",
            "player_points_rebounds_assists",
            "player_points_rebounds",
            "player_points_assists",
            "player_rebounds_assists",
            "player_threes",
        ],
        "max_spread": 10.0,  # Blowout filter: skip NBA props on 10+ pt spreads
    },
    "football_nfl": {
        "label": "NFL",
        "v2_sport": "nfl",
        "markets": [
            "spreads",
            "player_pass_yds",
            "player_rush_yds",
            "player_reception_yds",
            "player_receptions",
        ],
        "max_spread": None,
    },
    "hockey_nhl": {
        "label": "NHL",
        "v2_sport": "nhl",
        "markets": [
            "player_shots_on_goal",
            "goalie_saves",
        ],
        "max_spread": None,
    },
}

MARKET_LABELS = {
    "player_points": "Pts",
    "player_rebounds": "Reb",
    "player_assists": "Ast",
    "player_points_rebounds_assists": "PRA",
    "player_points_rebounds": "P+R",
    "player_points_assists": "P+A",
    "player_rebounds_assists": "R+A",
    "player_threes": "3PM",
    "player_pass_yds": "Pass Yds",
    "player_rush_yds": "Rush Yds",
    "player_reception_yds": "Rec Yds",
    "player_receptions": "Rec",
    "player_shots_on_goal": "SOG",
    "goalie_saves": "Saves",
}

TIER_RANK = {"ORANGE": 1, "YELLOW": 2, "GREEN": 3}


# ==============================================================================
# NAME & TEAM NORMALIZATION
# ==============================================================================
def normalize_name(name: str) -> str:
    if not name:
        return ""
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    s = s.lower().replace(".", "").replace("'", "").replace("-", " ")
    tokens = [t for t in re.split(r"\s+", s.strip()) if t]
    suffixes = {"jr", "sr", "ii", "iii", "iv", "v"}
    while len(tokens) > 2 and tokens[-1] in suffixes:
        tokens.pop()
    return " ".join(tokens)


def normalize_team_key(team_name: str) -> str:
    if not team_name:
        return ""
    s = unicodedata.normalize("NFKD", team_name).encode("ascii", "ignore").decode("ascii")
    s = re.sub(r"[^a-z0-9\s]", "", s.lower()).strip()
    multi_word = (
        "trail blazers",
        "blue jackets",
        "red wings",
        "golden knights",
        "maple leafs",
        "utah hockey club",
        "utah mammoth",
    )
    for mw in multi_word:
        if mw in s:
            return mw
    parts = s.split()
    return parts[-1] if parts else s


def short_player_name(full_name: str) -> str:
    parts = full_name.strip().split()
    if len(parts) < 2:
        return full_name.strip()
    return f"{parts[0][0]}. {parts[-1]}"


# ==============================================================================
# ODDS & SIZING MATH
# ==============================================================================
def to_american(price):
    if price is None:
        return None
    p = float(price)
    if 1.0 < p < 100.0:
        return int(round((p - 1.0) * 100.0)) if p >= 2.0 else int(round(-100.0 / (p - 1.0)))
    if -100.0 < p < 100.0:
        return None
    return int(round(p))


def american_to_decimal(am: int) -> float:
    return (1.0 + am / 100.0) if am > 0 else (1.0 + 100.0 / abs(am))


def decimal_to_american(dec: float) -> int:
    if dec >= 2.0:
        return int(round((dec - 1.0) * 100.0))
    return int(round(-100.0 / (dec - 1.0)))


def american_to_implied(am: int) -> float:
    return (100.0 / (am + 100.0)) if am > 0 else (abs(am) / (abs(am) + 100.0))


def prob_to_american(p: float) -> int:
    p = min(max(p, 0.001), 0.999)
    return int(round(-100.0 * p / (1.0 - p))) if p >= 0.5 else int(round(100.0 * (1.0 - p) / p))


def fmt_am(am: int) -> str:
    return f"+{am}" if am > 0 else f"{am}"


def weighted_median(pairs: list[tuple[float, float]]) -> float:
    pairs = sorted(pairs, key=lambda x: x[0])
    half = sum(w for _, w in pairs) / 2.0
    acc = 0.0
    for val, w in pairs:
        acc += w
        if acc >= half:
            return val
    return pairs[-1][0]


def suggested_flat_stake(bankroll: float) -> float:
    # Stage 1 Sprint (<$150): ~25% flat bullet (3 bullets = 75% max exposure)
    # Stage 2 Slow Burn ($150+): 2.5% Quarter/Half-Kelly unit
    pct = 0.25 if bankroll < 150.0 else 0.025
    return round(bankroll * pct, 2)


# ==============================================================================
# ESPN LIVE INJURY SANITY CHECK (NBA, NFL, NHL)
# ==============================================================================
def classify_injury_severity(status: str, fantasy_status: str, comment: str) -> str:
    st = (status or "").lower()
    fs = (fantasy_status or "").lower()
    cm = (comment or "").lower()

    out_phrases = (
        "ruled out",
        "will not play",
        "won't play",
        "will sit",
        "out for",
        "sidelined for",
        "season-ending",
    )
    if (
        any(k in st for k in ("out", "doubtful", "injured reserve", "suspension", "suspended"))
        or fs in ("out", "ofs", "ir", "susp", "doubtful")
        or any(p in cm for p in out_phrases)
    ):
        return "OUT"

    if any(k in st for k in ("questionable", "day-to-day", "day to day")) or fs in ("gtd", "q"):
        if "probable" in cm or "expected to play" in cm or "available to play" in cm:
            return "PROBABLE"
        return "QUESTIONABLE"

    if "probable" in st or "probable" in cm:
        return "PROBABLE"

    return "OTHER"


def fetch_espn_injuries(sport_key: str) -> tuple[bool, dict, dict]:
    url = ESPN_INJURY_URLS.get(sport_key)
    if not url:
        return False, {}, {}

    try:
        resp = requests.get(url, headers=ESPN_HEADERS, timeout=20)
        resp.raise_for_status()
        payload = resp.json()
    except Exception as exc:
        print(f"[{sport_key}] ESPN injury fetch failed: {exc}")
        return False, {}, {}

    by_player: dict[str, dict] = {}
    by_team: dict[str, dict[str, list[str]]] = {}

    for team_block in payload.get("injuries", []):
        team_name = team_block.get("displayName") or ""
        t_key = normalize_team_key(team_name)
        t_abbr = ""
        team_entry = by_team.setdefault(t_key, {"abbr": "", "OUT": [], "Q": []})

        for inj in team_block.get("injuries", []):
            athlete = inj.get("athlete") or {}
            full_name = athlete.get("displayName") or athlete.get("fullName") or ""
            if not full_name:
                continue

            if not t_abbr:
                t_abbr = (athlete.get("team") or {}).get("abbreviation") or ""
                if t_abbr:
                    team_entry["abbr"] = t_abbr

            status = inj.get("status") or ""
            details = inj.get("details") or {}
            f_status = (details.get("fantasyStatus") or {}).get("description") or ""
            body_part = details.get("type") or details.get("location") or ""
            comment = inj.get("shortComment") or inj.get("longComment") or ""

            severity = classify_injury_severity(status, f_status, comment)
            p_norm = normalize_name(full_name)
            by_player[p_norm] = {
                "name": full_name,
                "team": team_name,
                "severity": severity,
                "status": status,
                "body_part": body_part,
                "comment": comment,
            }

            short_n = short_player_name(full_name)
            if severity == "OUT" and short_n not in team_entry["OUT"]:
                team_entry["OUT"].append(short_n)
            elif severity == "QUESTIONABLE" and short_n not in team_entry["Q"]:
                team_entry["Q"].append(short_n)

    print(f"[{sport_key}] ESPN injuries loaded: {len(by_player)} players across {len(by_team)} teams.")
    return True, by_player, by_team


def format_compact_outs(away_team: str, home_team: str, by_team: dict) -> str:
    snippets = []
    for team_name in (away_team, home_team):
        t_key = normalize_team_key(team_name)
        info = by_team.get(t_key)
        if not info or not info["OUT"]:
            continue
        label = info.get("abbr") or team_name.split()[-1][:3].upper()
        outs = ", ".join(info["OUT"][:2])
        extra = f"+{len(info['OUT']) - 2}" if len(info["OUT"]) > 2 else ""
        snippets.append(f"{label} OUT: {outs}{extra}")
    return " · ".join(snippets)


# ==============================================================================
# ESPN NBA PLAYER STATS CACHE (FTA/G & FTr FILTER)
# ==============================================================================
def _parse_stat_float(val, take_second_if_dash: bool = False) -> float | None:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip()
    if not s or s == "--":
        return None
    if "-" in s and not s.startswith("-"):
        parts = s.split("-")
        if len(parts) == 2:
            try:
                return float(parts[1] if take_second_if_dash else parts[0])
            except ValueError:
                return None
    try:
        return float(s)
    except ValueError:
        return None


def load_nba_ftr_stats() -> tuple[bool, dict]:
    if NBA_STATS_CACHE.exists():
        try:
            cached = json.loads(NBA_STATS_CACHE.read_text(encoding="utf-8"))
            age_sec = time.time() - cached.get("ts", 0)
            if age_sec < NBA_STATS_TTL_HOURS * 3600 and len(cached.get("players", {})) >= 150:
                print(f"[NBA Stats] Loaded {len(cached['players'])} players from cache.")
                return True, cached["players"]
        except Exception:
            pass

    players: dict[str, dict] = {}
    for page in range(1, 8):
        try:
            resp = requests.get(
                ESPN_NBA_STATS_URL,
                headers=ESPN_HEADERS,
                params={
                    "region": "us",
                    "lang": "en",
                    "contentorigin": "espn",
                    "isqualified": "false",
                    "page": page,
                    "limit": 100,
                    "sort": "offensive.avgPoints:desc",
                },
                timeout=20,
            )
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:
            print(f"[NBA Stats] ESPN page {page} failed: {exc}")
            break

        cat_meta = {}
        for cat in data.get("categories", []):
            cname = (cat.get("name") or "").lower()
            names = [n.lower() for n in cat.get("names", [])]
            labels = [lb.upper() for lb in cat.get("labels", [])]
            cat_meta[cname] = (names, labels)

        athletes = data.get("athletes", [])
        if not athletes:
            break

        for entry in athletes:
            ath = entry.get("athlete") or {}
            full_name = ath.get("displayName") or ""
            if not full_name:
                continue

            fta = fga = None
            for c_entry in entry.get("categories", []):
                cname = (c_entry.get("name") or "").lower()
                vals = c_entry.get("values") or c_entry.get("totals") or []
                names, labels = cat_meta.get(cname, ([], []))

                for idx, val in enumerate(vals):
                    n_key = names[idx] if idx < len(names) else ""
                    l_key = labels[idx] if idx < len(labels) else ""

                    if n_key in ("avgfreethrowsattempted", "freethrowsattempted") or l_key == "FTA":
                        fta = _parse_stat_float(val)
                    elif fta is None and ("freethrows" in n_key and "attempted" in n_key or l_key == "FT"):
                        fta = _parse_stat_float(val, take_second_if_dash=True)
                    elif n_key in ("avgfieldgoalsattempted", "fieldgoalsattempted") or l_key == "FGA":
                        fga = _parse_stat_float(val)
                    elif fga is None and ("fieldgoals" in n_key and "attempted" in n_key or l_key == "FG"):
                        fga = _parse_stat_float(val, take_second_if_dash=True)

            if fta is not None:
                ftr = round(fta / fga, 2) if (fga and fga > 0) else None
                players[normalize_name(full_name)] = {
                    "name": full_name,
                    "fta": round(fta, 1),
                    "ftr": ftr,
                }

        pag = data.get("pagination") or {}
        if page >= int(pag.get("pages") or page):
            break

    if players:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        NBA_STATS_CACHE.write_text(
            json.dumps({"ts": time.time(), "players": players}),
            encoding="utf-8",
        )
        print(f"[NBA Stats] Cached FTA/FTr data for {len(players)} players.")
        return True, players

    return False, {}


# ==============================================================================
# V2 HELPER: PLAYER -> (TEAM, OPPONENT, IS_HOME) RESOLVER
# ==============================================================================
class PlayerTeamResolver:
    """Resolves which side of away@home a candidate player plays for (NBA & NHL)."""

    def __init__(self, vacuum_eng: InjuryVacuumEngine) -> None:
        self.vacuum_eng = vacuum_eng
        self.nhl_rosters: dict = {}
        self._nhl_dirty = False
        if NHL_ROSTER_CACHE.exists():
            try:
                self.nhl_rosters = json.loads(NHL_ROSTER_CACHE.read_text(encoding="utf-8"))
            except Exception:
                self.nhl_rosters = {}

    def save_caches(self) -> None:
        if self._nhl_dirty:
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            NHL_ROSTER_CACHE.write_text(json.dumps(self.nhl_rosters, indent=2), encoding="utf-8")
            self._nhl_dirty = False

    def _get_nhl_roster_norms(self, team_abbr: str) -> set[str]:
        if not team_abbr:
            return set()
        now = time.time()
        entry = self.nhl_rosters.get(team_abbr)
        if entry and (now - entry.get("ts", 0) < NHL_ROSTER_TTL_HOURS * 3600):
            return set(entry.get("players", []))

        try:
            time.sleep(0.25)
            resp = requests.get(
                f"https://api-web.nhle.com/v1/roster/{team_abbr}/current",
                headers=ESPN_HEADERS,
                timeout=12,
            )
            if resp.status_code != 200:
                return set(entry.get("players", [])) if entry else set()
            data = resp.json()
        except Exception:
            return set(entry.get("players", [])) if entry else set()

        norms: set[str] = set()
        for group_key in ("forwards", "defensemen", "goalies"):
            for p in data.get(group_key, []):
                first = (p.get("firstName") or {}).get("default", "")
                last = (p.get("lastName") or {}).get("default", "")
                full = f"{first} {last}".strip()
                if full:
                    norms.add(normalize_name(full))

        if norms:
            self.nhl_rosters[team_abbr] = {"ts": now, "players": sorted(norms)}
            self._nhl_dirty = True
        return norms

    def resolve(
        self,
        v2_sport: str,
        player_name: str,
        away_team: str,
        home_team: str,
        inj_by_player: dict,
    ) -> tuple[str, str, bool | None]:
        """Return (player_team, opponent_team, is_home)."""
        p_norm = normalize_name(player_name)

        if v2_sport == "nba":
            away_abbr = normalize_nba_team(away_team)
            home_abbr = normalize_nba_team(home_team)
            profiles = self.vacuum_eng._ensure_team_profiles()

            away_norms = {p["norm"] for p in profiles.get(away_abbr, [])}
            home_norms = {p["norm"] for p in profiles.get(home_abbr, [])}

            if p_norm in away_norms and p_norm not in home_norms:
                return away_abbr, home_abbr, False
            if p_norm in home_norms and p_norm not in away_norms:
                return home_abbr, away_abbr, True

            # Fallback to injury feed team string if player was low-MPG/new
            p_inj = inj_by_player.get(p_norm)
            if p_inj and p_inj.get("team"):
                t_abbr = normalize_nba_team(p_inj["team"])
                if t_abbr == away_abbr:
                    return away_abbr, home_abbr, False
                if t_abbr == home_abbr:
                    return home_abbr, away_abbr, True

            return "", "", None

        if v2_sport == "nhl":
            away_abbr = normalize_nhl_team(away_team)
            home_abbr = normalize_nhl_team(home_team)
            away_norms = self._get_nhl_roster_norms(away_abbr)
            home_norms = self._get_nhl_roster_norms(home_abbr)

            if p_norm in away_norms and p_norm not in home_norms:
                return away_abbr, home_abbr, False
            if p_norm in home_norms and p_norm not in away_norms:
                return home_abbr, away_abbr, True

            # Last-name tiebreaker within the two active rosters
            last_tok = p_norm.split()[-1] if p_norm else ""
            if last_tok:
                in_away = any(n.split()[-1] == last_tok for n in away_norms if n)
                in_home = any(n.split()[-1] == last_tok for n in home_norms if n)
                if in_away and not in_home:
                    return away_abbr, home_abbr, False
                if in_home and not in_away:
                    return home_abbr, away_abbr, True

            return "", "", None

        return away_team, home_team, None


# ==============================================================================
# V2 COMPOSITE SCORING & TIER ENGINE
# ==============================================================================
def compute_v2_verdict(
    item: dict,
    engines: dict,
    resolver: PlayerTeamResolver,
    inj_by_player: dict,
) -> dict | None:
    """
    Runs Stage 2 structural verification across all 5 V2 modules.
    Returns enriched alert dict, or None if suppressed by a HARD_VETO / low score.
    """
    v2_sport = item["v2_sport"]
    player = item["player"]
    mkey = item["mkey"]
    side = item["side"]
    point = item["point"]
    ev_pct = item["ev_pct"]
    away_team = item["away_team"]
    home_team = item["home_team"]
    game_date = item["game_date"]
    commence_raw = item["commence_raw"]

    # --- MODULE 5: CORRELATION LOCK & DAILY BULLET CAP (Zero network calls) ---
    corr_res = engines["correlation"].evaluate_correlation(
        sport=v2_sport,
        team=away_team,
        opponent=home_team,
        player_name=player,
        game_date=game_date,
    )
    if corr_res.get("gate") == "HARD_VETO":
        print(f"V2 SUPPRESSED [{corr_res['summary']}]: {player} {item['side_short']}{point:g} {item['market']}")
        return None

    # Resolve player's exact team / opponent / home-road flag
    p_team, p_opp, is_home = resolver.resolve(v2_sport, player, away_team, home_team, inj_by_player)

    # --- MODULE 1: L10 GAME-LOG FLOOR & VOLATILITY ---
    try:
        floor_res = engines["gamelogs"].evaluate_floor(
            sport=v2_sport,
            player_name=player,
            market=mkey,
            side=side,
            line=point,
            ev_pct=ev_pct,
            is_home=is_home,
        )
    except Exception as exc:
        print(f"[V2 gamelogs] Error for {player}: {exc}")
        floor_res = {"available": False, "score_delta": 0, "gate": "PASS", "summary": ""}

    # --- MODULE 2: NBA USAGE-VACUUM & INJURY-IMPACT ENGINE ---
    if v2_sport == "nba" and p_team and p_opp:
        try:
            vac_res = engines["vacuum"].evaluate_vacuum(
                sport=v2_sport,
                player_name=player,
                team=p_team,
                opponent=p_opp,
                market=mkey,
                side=side,
                ev_pct=ev_pct,
            )
        except Exception as exc:
            print(f"[V2 injury_vacuum] Error for {player}: {exc}")
            vac_res = {"available": False, "score_delta": 0, "gate": "PASS", "flags": [], "summary": ""}
    else:
        vac_res = {"available": False, "score_delta": 0, "gate": "PASS", "flags": [], "summary": ""}

    # --- MODULE 3: NBA REST/ALTITUDE/DEFENSE & NHL GOALIE GATE ---
    if v2_sport in ("nba", "nhl") and p_team and p_opp:
        try:
            matchup_res = engines["matchup"].evaluate_matchup_rest(
                sport=v2_sport,
                player_name=player,
                team=p_team,
                opponent=p_opp,
                market=mkey,
                side=side,
                ev_pct=ev_pct,
                is_home=is_home,
                game_date=game_date,
            )
        except Exception as exc:
            print(f"[V2 matchup_rest] Error for {player}: {exc}")
            matchup_res = {"available": False, "score_delta": 0, "gate": "PASS", "flags": [], "summary": ""}
    else:
        matchup_res = {"available": False, "score_delta": 0, "gate": "PASS", "flags": [], "summary": ""}

    # --- MODULE 4: NFL / CFB OUTDOOR WEATHER GATE ---
    if v2_sport in ("nfl", "cfb"):
        try:
            wx_res = engines["weather"].evaluate_weather(
                sport=v2_sport,
                home_team=home_team,
                away_team=away_team,
                market=mkey,
                side=side,
                ev_pct=ev_pct,
                kickoff_iso=commence_raw,
            )
        except Exception as exc:
            print(f"[V2 weather_gate] Error for {player}: {exc}")
            wx_res = {"available": False, "score_delta": 0, "gate": "PASS", "flags": [], "summary": ""}
    else:
        wx_res = {"available": False, "score_delta": 0, "gate": "PASS", "flags": [], "summary": ""}

    # --- CHECK HARD VETOS ACROSS ALL MODULES ---
    for mod_name, res in (
        ("vacuum", vac_res),
        ("matchup", matchup_res),
        ("weather", wx_res),
        ("gamelogs", floor_res),
    ):
        if res.get("gate") == "HARD_VETO":
            print(f"V2 HARD_VETO [{mod_name}]: {player} {item['side_short']}{point:g} {item['market']} -> {res.get('summary')}")
            return None

    # --- COMPUTE COMPOSITE 0-100 V2 SCORE ---
    if ev_pct >= 10.0:
        base_score = 82
    elif ev_pct >= 7.0:
        base_score = 77
    elif ev_pct >= 5.0:
        base_score = 72
    elif ev_pct >= 3.5:
        base_score = 66
    else:
        base_score = 60

    market_bonus = 0
    if item["sharp_count"] >= 1:
        market_bonus += 4
    if item["other_books"] >= 7:
        market_bonus += 2
    if item["early_exit"]:
        market_bonus += 2

    raw_score = (
        base_score
        + market_bonus
        + int(floor_res.get("score_delta", 0))
        + int(vac_res.get("score_delta", 0))
        + int(matchup_res.get("score_delta", 0))
        + int(wx_res.get("score_delta", 0))
    )
    v2_score = max(0, min(100, raw_score))

    downgraded = any(
        r.get("gate") == "DOWNGRADE_YELLOW"
        for r in (floor_res, vac_res, matchup_res, wx_res)
    )

    # Suppress structurally crushed thin edges silently (prevents Forsberg-style spam)
    if v2_score < MIN_V2_SCORE_NOTIFY:
        print(
            f"V2 LOW SCORE [{v2_score}/100]: Suppressed {player} {item['side_short']}{point:g} {item['market']} "
            f"(+{ev_pct}% EV | {floor_res.get('summary', '')} | {vac_res.get('summary', '')})"
        )
        return None

    # Determine Final Tier & ntfy Priority
    if downgraded:
        tier = "YELLOW"
        bubble = "🟡"
        priority = 3
    elif (v2_score >= 76 and ev_pct >= 3.5) or (v2_score >= 72 and ev_pct >= 5.0):
        tier = "GREEN"
        bubble = "🟢"
        priority = 4
    elif v2_score >= 60:
        tier = "YELLOW"
        bubble = "🟡"
        priority = 3
    else:
        tier = "ORANGE"
        bubble = "🟠"
        priority = 3

    # Build concise, mobile-first structural lines for ntfy
    veto_warnings: list[str] = []
    if floor_res.get("gate") == "DOWNGRADE_YELLOW":
        veto_warnings.extend(floor_res.get("reasons", []))
    if vac_res.get("gate") == "DOWNGRADE_YELLOW":
        veto_warnings.extend(vac_res.get("flags", []))
    if matchup_res.get("gate") == "DOWNGRADE_YELLOW":
        veto_warnings.extend(matchup_res.get("flags", []))
    if wx_res.get("gate") == "DOWNGRADE_YELLOW":
        veto_warnings.extend(wx_res.get("flags", []))

    context_bits: list[str] = []
    if vac_res.get("available") and vac_res.get("summary") and vac_res.get("gate") != "DOWNGRADE_YELLOW":
        context_bits.append(vac_res["summary"])
    if matchup_res.get("available") and matchup_res.get("summary") and matchup_res.get("gate") != "DOWNGRADE_YELLOW":
        context_bits.append(matchup_res["summary"])
    if wx_res.get("available") and wx_res.get("summary") and wx_res.get("gate") != "DOWNGRADE_YELLOW":
        context_bits.append(wx_res["summary"])

    # Clean matchup tag (e.g., CHA@ORL) for instant 1-tap Lock Bet input
    if v2_sport == "nba":
        matchup_tag = f"{normalize_nba_team(away_team)}@{normalize_nba_team(home_team)}"
    elif v2_sport == "nhl":
        matchup_tag = f"{normalize_nhl_team(away_team)}@{normalize_nhl_team(home_team)}"
    else:
        matchup_tag = f"{away_team.split()[-1]}@{home_team.split()[-1]}"

    item.update(
        {
            "v2_score": v2_score,
            "tier": tier,
            "bubble": bubble,
            "priority": priority,
            "downgraded": downgraded,
            "matchup_tag": matchup_tag,
            "floor_line": floor_res.get("summary", "") if floor_res.get("available") else "",
            "warning_line": " · ".join(veto_warnings),
            "context_line": " · ".join(context_bits),
            "bullets_used": corr_res.get("bullets_used", 0),
        }
    )
    return item


# ==============================================================================
# STATE & NOTIFICATIONS (UTF-8 JSON API FOR NATIVE EMOJI BUBBLES)
# ==============================================================================
def load_state() -> dict:
    if not STATE_FILE.exists():
        return {}
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        cutoff = time.time() - (24 * 3600)
        return {k: v for k, v in data.items() if v.get("ts", 0) > cutoff}
    except Exception:
        return {}


def save_state(state: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")


def send_ntfy(title: str, body: str, priority: int = 3) -> None:
    resp = requests.post(
        "https://ntfy.sh",
        json={
            "topic": NTFY_TOPIC,
            "title": title,
            "message": body,
            "priority": priority,
        },
        timeout=15,
    )
    resp.raise_for_status()


# ==============================================================================
# PROPLINE FETCH & STAGE 1 EDGE SCANNER
# ==============================================================================
def fetch_sport_odds(sport_key: str, markets: list[str]) -> list[dict]:
    url = f"{BASE_URL}/sports/{sport_key}/odds"
    resp = requests.get(
        url,
        headers={"X-API-Key": PROPLINE_API_KEY},
        params={"markets": ",".join(markets)},
        timeout=30,
    )
    remaining = resp.headers.get("X-Daily-Remaining")
    if remaining is not None:
        print(f"[{sport_key}] HTTP {resp.status_code} | PropLine Daily Remaining: {remaining}")

    if resp.status_code == 404:
        return []
    resp.raise_for_status()
    data = resp.json()
    if isinstance(data, list):
        return data
    return data.get("data") or data.get("events") or []


def get_consensus_spread(bookmakers: list[dict]) -> float | None:
    spreads = []
    for bm in bookmakers:
        for mkt in bm.get("markets", []):
            if mkt.get("key") != "spreads":
                continue
            for out in mkt.get("outcomes", []):
                pt = out.get("point")
                if pt is not None:
                    spreads.append(abs(float(pt)))
                    break
    if not spreads:
        return None
    spreads.sort()
    return spreads[len(spreads) // 2]


def scan_sport(
    sport_key: str,
    cfg: dict,
    nba_stats_ok: bool,
    nba_stats: dict,
    engines: dict,
    resolver: PlayerTeamResolver,
) -> list[dict]:
    events = fetch_sport_odds(sport_key, cfg["markets"])
    if not events:
        return []

    inj_ok, inj_by_player, inj_by_team = fetch_espn_injuries(sport_key)
    now_utc = datetime.now(timezone.utc)
    max_utc = now_utc + timedelta(hours=MAX_HOURS_AHEAD)
    stage1_candidates = []

    for event in events:
        if event.get("live") is True:
            continue

        commence_raw = event.get("commence_time")
        if not commence_raw:
            continue
        commence_dt = datetime.fromisoformat(commence_raw.replace("Z", "+00:00"))
        if commence_dt <= now_utc or commence_dt > max_utc:
            continue

        bookmakers = event.get("bookmakers", [])
        if not bookmakers:
            continue

        # Blowout filter (NBA)
        spread_val = get_consensus_spread(bookmakers)
        if cfg["max_spread"] is not None and spread_val is not None and spread_val >= cfg["max_spread"]:
            continue

        grouped: dict[tuple, dict[str, dict[str, int]]] = {}
        for bm in bookmakers:
            bkey = (bm.get("key") or "").lower()
            if not bkey:
                continue
            for mkt in bm.get("markets", []):
                mkey = mkt.get("key")
                if not mkey or mkey == "spreads":
                    continue
                for out in mkt.get("outcomes", []):
                    side = (out.get("name") or "").strip().lower()
                    if side not in ("over", "under"):
                        continue
                    player = (out.get("description") or out.get("player") or "").strip()
                    point = out.get("point")
                    price = to_american(out.get("price"))
                    if not player or point is None or price is None:
                        continue
                    key = (mkey, player, float(point))
                    grouped.setdefault(key, {}).setdefault(bkey, {})[side] = price

        event_id = str(event.get("id", ""))
        away_team = event.get("away_team", "")
        home_team = event.get("home_team", "")
        et_dt = commence_dt.astimezone(ZoneInfo("America/New_York"))
        game_date = et_dt.date().isoformat()
        tip_short = (
            et_dt.strftime("%I:%M%p").lstrip("0").lower().replace("pm", "p").replace("am", "a")
            + " ET"
        )
        compact_outs = format_compact_outs(away_team, home_team, inj_by_team) if inj_ok else ""

        for (mkey, player, point), books_map in grouped.items():
            novig_by_book: dict[str, float] = {}
            for bkey, sides in books_map.items():
                if "over" not in sides or "under" not in sides:
                    continue
                imp_o = american_to_implied(sides["over"])
                imp_u = american_to_implied(sides["under"])
                hold_sum = imp_o + imp_u
                if hold_sum < 0.95 or hold_sum > 1.25:
                    continue
                novig_by_book[bkey] = imp_o / hold_sum

            p_norm = normalize_name(player)
            p_inj = inj_by_player.get(p_norm) if inj_ok else None

            for target_book in TARGET_BOOKS:
                if target_book not in books_map:
                    continue

                other_pairs = [
                    (prob, 2.0 if bkey in SHARP_BOOKS else 1.0)
                    for bkey, prob in novig_by_book.items()
                    if bkey != target_book
                ]
                if len(other_pairs) < MIN_CONSENSUS_BOOKS:
                    continue

                sharp_count = sum(
                    1 for bkey in novig_by_book if bkey != target_book and bkey in SHARP_BOOKS
                )
                fair_over = weighted_median(other_pairs)
                fair_probs = {"over": fair_over, "under": 1.0 - fair_over}

                for side in ("over", "under"):
                    price = books_map[target_book].get(side)
                    if price is None or not (MIN_ODDS <= price <= MAX_ODDS):
                        continue

                    fair_p = fair_probs[side]
                    dec = american_to_decimal(price)
                    ev_pct = (fair_p * dec - 1.0) * 100.0
                    min_ev = (
                        MIN_EV_DK_NBA
                        if (target_book == "draftkings" and sport_key == "basketball_nba")
                        else MIN_EV_DEFAULT
                    )
                    if ev_pct < min_ev:
                        continue

                    # --- GATE 1: AUTOMATED INJURY SANITY CHECK ---
                    inj_tag = ""
                    if not inj_ok:
                        inj_tag = "⚠️ Inj?"
                    elif p_inj:
                        sev = p_inj["severity"]
                        if sev == "OUT":
                            print(f"BLOCKED [OUT]: {player} {side} {point} {mkey}")
                            continue
                        if sev == "QUESTIONABLE" and side == "over":
                            print(f"BLOCKED [Q/GTD Over]: {player} {side} {point} {mkey}")
                            continue
                        if sev == "QUESTIONABLE":
                            inj_tag = "⚠️ Q/GTD"
                        elif sev == "PROBABLE":
                            inj_tag = "Prob"

                    # --- GATE 2: AUTOMATED NBA FTr / FTA FILTER ---
                    ftr_tag = ""
                    if sport_key == "basketball_nba" and mkey == "player_points" and side == "over":
                        p_stats = nba_stats.get(p_norm) if nba_stats_ok else None
                        if p_stats is None:
                            ftr_tag = "⚠️ FTr?"
                        else:
                            fta = p_stats["fta"]
                            if fta < MIN_NBA_FTA_PER_GAME:
                                if ev_pct < LOW_FTR_OVERRIDE_EV:
                                    print(
                                        f"BLOCKED [FTr Filter]: {player} O{point} Pts "
                                        f"({fta:.1f} FTA/g < {MIN_NBA_FTA_PER_GAME:.1f}, EV +{ev_pct:.1f}%)"
                                    )
                                    continue
                                ftr_tag = f"⚠️ {fta:.1f} FTA/g (try PRA)"
                            else:
                                ftr_tag = f"{fta:.1f} FTA/g"

                    early_exit = target_book == "draftkings" and sport_key == "basketball_nba"
                    why_parts = ["Sharp lag" if sharp_count >= 1 else f"Lags {len(other_pairs)} books"]
                    if ftr_tag:
                        why_parts.append(ftr_tag)
                    if early_exit:
                        why_parts.append("1H EE")
                    if inj_tag:
                        why_parts.append(inj_tag)
                    if compact_outs:
                        why_parts.append(compact_outs)

                    min_dec = max(american_to_decimal(MIN_ODDS), 1.01 / fair_p)
                    pass_floor = decimal_to_american(min_dec)

                    stage1_candidates.append(
                        {
                            "dedupe_key": f"{event_id}|{mkey}|{player}|{point}|{side}|{target_book}",
                            "sport": cfg["label"],
                            "v2_sport": cfg["v2_sport"],
                            "mkey": mkey,
                            "side": side,
                            "away_team": away_team,
                            "home_team": home_team,
                            "game_date": game_date,
                            "commence_raw": commence_raw,
                            "tip_short": tip_short,
                            "book": "DraftKings" if target_book == "draftkings" else "FanDuel",
                            "player": player,
                            "market": MARKET_LABELS.get(mkey, mkey),
                            "side_short": "O" if side == "over" else "U",
                            "point": point,
                            "price": price,
                            "fair_am": prob_to_american(fair_p),
                            "pass_floor": pass_floor,
                            "ev_pct": round(ev_pct, 1),
                            "sharp_count": sharp_count,
                            "other_books": len(other_pairs),
                            "early_exit": early_exit,
                            "why": " · ".join(why_parts),
                        }
                    )

    # --- STAGE 2: LAZY V2 STRUCTURAL VERIFICATION ON STAGE 1 SURVIVORS ---
    verified_alerts = []
    for cand in stage1_candidates:
        enriched = compute_v2_verdict(cand, engines, resolver, inj_by_player)
        if enriched is not None:
            verified_alerts.append(enriched)

    return verified_alerts


def format_v2_notification(item: dict, stake: float) -> tuple[str, str]:
    hold_tag = " HOLD" if item["downgraded"] else ""
    title = (
        f"{item['bubble']} [{item['v2_score']}/100{hold_tag}] "
        f"{item['book']} · {item['sport']} · {item['tip_short']}"
    )
    lines = [
        f"{item['player']} {item['side_short']}{item['point']:g} {item['market']} @ {fmt_am(item['price'])} ({item['matchup_tag']})",
        f"Fair {fmt_am(item['fair_am'])} (+{item['ev_pct']}% EV) · Floor {fmt_am(item['pass_floor'])} · ${stake:.2f}",
    ]
    if item.get("warning_line"):
        lines.append(f"⚠️ {item['warning_line']}")
    if item.get("floor_line"):
        lines.append(item["floor_line"])
    if item.get("context_line"):
        lines.append(item["context_line"])
    lines.append(f"Why: {item['why']}")
    return title, "\n".join(lines)


def main() -> None:
    if not NTFY_TOPIC:
        print("Missing NTFY_TOPIC secret.")
        sys.exit(1)

    stake = suggested_flat_stake(ACTIVE_BANKROLL)

    # Initialize all 5 V2 modules (all persist inside SCANNER_CACHE_DIR = state)
    engines = {
        "gamelogs": GameLogEngine(),
        "vacuum": InjuryVacuumEngine(),
        "matchup": MatchupRestEngine(),
        "weather": WeatherGateEngine(),
        "correlation": CorrelationLockEngine(),
    }
    resolver = PlayerTeamResolver(engines["vacuum"])

    try:
        if TEST_PING:
            nba_inj_ok, nba_inj, _ = fetch_espn_injuries("basketball_nba")
            nfl_inj_ok, nfl_inj, _ = fetch_espn_injuries("football_nfl")
            stats_ok, nba_stats = load_nba_ftr_stats()
            today_iso = datetime.now(ZoneInfo("America/New_York")).date().isoformat()
            card_entries = [
                e for e in engines["correlation"].card.get("entries", [])
                if str(e.get("date", ""))[:10] == today_iso
            ]
            max_b = int(engines["correlation"].card.get("max_bullets_per_day", 3))
            profiles = engines["vacuum"]._ensure_team_profiles()

            send_ntfy(
                title="🟢 Scanner V2 Test OK",
                body=(
                    f"Roll ${ACTIVE_BANKROLL:.2f} · Stake ${stake:.2f} · Alerts {ALERTS_ENABLED}\n"
                    f"Card ({today_iso}): {len(card_entries)}/{max_b} locked · Cache: {STATE_DIR}\n"
                    f"Inj: NBA {'OK' if nba_inj_ok else 'FAIL'} ({len(nba_inj)}) · NFL {'OK' if nfl_inj_ok else 'FAIL'} ({len(nfl_inj)})\n"
                    f"NBA FTr: {'OK' if stats_ok else 'FAIL'} ({len(nba_stats)}) · Profiles: {len(profiles)} teams\n"
                    f"V2 Modules: GameLogs · Vacuum · Matchup/Goalies · Weather · Lock"
                ),
                priority=3,
            )
            print("V2 test notification sent successfully.")
            return

        if not ALERTS_ENABLED and not FORCE_RUN:
            print("ALERTS_ENABLED is false. Skipping scan.")
            return

        now_et = datetime.now(ZoneInfo("America/New_York"))
        if not FORCE_RUN and not (ACTIVE_START_HOUR_ET <= now_et.hour < ACTIVE_END_HOUR_ET):
            print(f"Quiet hours ({now_et.strftime('%I:%M %p ET')}). Skipping scan.")
            return

        if not PROPLINE_API_KEY:
            print("Missing PROPLINE_API_KEY secret.")
            sys.exit(1)

        state = load_state()
        nba_stats_ok, nba_stats = load_nba_ftr_stats()
        candidates = []

        for sport_key, cfg in SPORTS_CONFIG.items():
            try:
                candidates.extend(
                    scan_sport(sport_key, cfg, nba_stats_ok, nba_stats, engines, resolver)
                )
            except Exception as exc:
                print(f"[{sport_key}] Error: {exc}")

        now_ts = time.time()
        fresh = []
        for item in candidates:
            prev = state.get(item["dedupe_key"])
            if prev and (now_ts - prev["ts"] < DEDUPE_HOURS * 3600):
                prev_rank = TIER_RANK.get(prev.get("tier", "ORANGE"), 1)
                curr_rank = TIER_RANK.get(item["tier"], 1)
                ev_jumped = item["ev_pct"] >= prev["ev"] + 1.5
                tier_upgraded = curr_rank > prev_rank
                if not (ev_jumped or tier_upgraded):
                    continue
            fresh.append(item)

        # Rank by Tier (GREEN > YELLOW > ORANGE), then V2 Score, then EV%
        fresh.sort(
            key=lambda x: (TIER_RANK.get(x["tier"], 0), x["v2_score"], x["ev_pct"]),
            reverse=True,
        )
        to_send = fresh[:MAX_ALERTS_PER_RUN]

        print(f"V2 verified {len(candidates)} edges | {len(to_send)} new alerts to send.")

        for item in to_send:
            title, body = format_v2_notification(item, stake)
            send_ntfy(title=title, body=body, priority=item["priority"])
            state[item["dedupe_key"]] = {
                "ts": now_ts,
                "ev": item["ev_pct"],
                "tier": item["tier"],
                "score": item["v2_score"],
            }

        save_state(state)

    finally:
        # Always persist V2 caches into state/ before Actions cache-save step runs
        engines["gamelogs"].save_caches()
        engines["vacuum"].save_caches()
        engines["matchup"].save_caches()
        engines["weather"].save_caches()
        resolver.save_caches()


if __name__ == "__main__":
    main()
