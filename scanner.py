import json
import os
import re
import sys
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo

import requests

from modules.correlation_lock import CorrelationLockEngine, parse_matchup_teams
from modules.gamelogs import GameLogEngine, name_variants
from modules.injury_vacuum import (
    InjuryVacuumEngine,
    normalize_nfl_team,
    normalize_team as normalize_nba_team,
)
from modules.matchup_rest import MatchupRestEngine, normalize_nhl_team
from modules.weather_gate import WeatherGateEngine

# ==============================================================================
# CONFIGURATION (Controlled via GitHub Secrets & Variables)
# ==============================================================================
PROPLINE_API_KEY = os.environ.get("PROPLINE_API_KEY", "").strip()
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "").strip()
LOCK_SHORTCUT_URL = os.environ.get("LOCK_SHORTCUT_URL", "").strip().rstrip("/")
ALERTS_ENABLED = os.environ.get("ALERTS_ENABLED", "true").strip().lower() != "false"
ACTIVE_BANKROLL = float(os.environ.get("ACTIVE_BANKROLL") or "10.91")
FORCE_RUN = os.environ.get("FORCE_RUN", "false").strip().lower() == "true"
TEST_PING = os.environ.get("TEST_PING", "false").strip().lower() == "true"
WATCHLIST_ENABLED = os.environ.get("WATCHLIST_ENABLED", "true").strip().lower() != "false"
ALLOW_TOMORROW_ALERTS = os.environ.get("ALLOW_TOMORROW_ALERTS", "false").strip().lower() == "true"

ET_TZ = ZoneInfo("America/New_York")

# Compounding guardrails
TARGET_BOOKS = ("fanduel", "draftkings")
SHARP_BOOKS = {
    "pinnacle",
    "novig",
    "circa",
    "lowvig",
    "betonlineag",
    "bookmaker",
    "polymarket",
    "polymarket_us",
    "kalshi",
}
MIN_EXCHANGE_LIQUIDITY_USD = 50.0   # Ignore thin <$50 exchange top-of-book quotes when reported
MIN_ODDS = -120                     # Hard Compounding vig cap
MAX_ODDS = 140                      # Target odds ceiling
MIN_CONSENSUS_BOOKS = 4             # Minimum other two-way books required for fair odds
MIN_EV_DEFAULT = 3.0                # Minimum +EV% for FanDuel, DK Unders, & DK NFL/NHL
MIN_EV_DK_NBA = 2.0                 # Lower DK NBA Over threshold for free 1st-half Early Exit
MIN_NBA_FTA_PER_GAME = 2.0          # FTr guardrail: block NBA Points Overs below 2.0 FTA/g
LOW_FTR_OVERRIDE_EV = 7.0           # Only pass <2.0 FTA/g Points Over if massively mispriced
MAX_HOURS_AHEAD = 36                # Keep 36h window for Watchdog & Paper CLV; alerts are day-of gated
ACTIVE_START_HOUR_ET = 10           # 10:00 AM ET
ACTIVE_END_HOUR_ET = 23             # 11:00 PM ET (stops before 11:00 PM)
DEDUPE_HOURS = 12                   # Suppress repeat alerts for 12h unless fair_p improves + EV jumps, tier upgrades, or unlocks
MAX_ALERTS_PER_RUN = 5              # Prevent phone spam on big news drops
NBA_STATS_TTL_HOURS = 12            # Refresh ESPN NBA FTA/FTr + star-fallback cache every 12 hours
NBA_STATS_SCHEMA_V = 2
NHL_ROSTER_TTL_HOURS = 24           # Cache NHL team rosters for player->team matching
MIN_V2_SCORE_NOTIFY = 45            # Minimum score kept in deep log
WATCHDOG_STEAM_PROB_DIFF = 0.045    # Alert if locked ticket sharp fair shifts >= 4.5% (~18-22 cents)
CLV_CAPTURE_WINDOW_MIN = 25         # Capture/refresh closing fair line inside 25m of tip-off

# V2.9 Market Sanity, Noise Reduction, & Timing Buffers
CROSS_BOOK_CONTRADICTION_EV = -3.5  # Veto if the other PA book's two-way fair puts bet <= -3.5% EV
DK_EE_IMPLIED_ALLOWANCE = 0.015     # ~5 cents implied tolerance for DK 1H Early Exit on NBA Overs
CONSENSUS_DISPERSION_MAX = 0.09     # Flag Wide Mkt if other books disagree by >= 9% implied prob
MIN_HOLD_SCORE_NOTIFY = 68          # Mute downgraded YELLOW HOLD pushes below 68 unless EV >= 6.5%
MIN_HOLD_EV_NOTIFY = 6.5
MIN_MINUTES_TO_TIP_ALERT = 10.0     # Stop firing fresh alerts < 10m before tip (Watchdog/CLV still run)

# V2.9 Day-Of Lock Timing Windows
NBA_LOCK_WINDOW_HOURS = 5.5
NFL_LOCK_WINDOW_HOURS = 1.35        # 81m pre-kickoff (9m buffer after 90m NFL inactives for ESPN sync)
NHL_LOCK_WINDOW_HOURS = 4.5         # Aligns with post-morning-skate goalie/line locks
NBA_EVENING_DROP_ET = (13, 15)      # 1:15 PM ET (after 11a-1p official game-day injury update)
NBA_MATINEE_DROP_ET = (10, 15)      # 10:15 AM ET (for <= 5:00 PM ET matinee tips)
WATCHLIST_MIN_SCORE = 74            # Only send no-button [WATCH] pings for strong early edges
WATCHLIST_MIN_EV = 4.5

STATE_DIR = Path(os.environ.get("SCANNER_CACHE_DIR", "state"))
STATE_FILE = STATE_DIR / "sent_alerts.json"
WATCHDOG_STATE_FILE = STATE_DIR / "watchdog_state.json"
CLV_LOG_FILE = STATE_DIR / "clv_log.json"
PAPER_CLV_LOG_FILE = STATE_DIR / "paper_clv_log.json"
LAST_SCAN_LOG_FILE = STATE_DIR / "last_scan.txt"
NBA_STATS_CACHE = STATE_DIR / "nba_stats_cache.json"
NHL_ROSTER_CACHE = STATE_DIR / "nhl_rosters_cache.json"

BASE_URL = "https://api.prop-line.com/v1"
ESPN_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; CompoundingScannerV29/2.9)"}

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
        "max_spread": 10.0,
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

NOTE_TO_MARKET_PATTERNS = [
    (r"\bpra\b|\bp\+r\+a\b", "player_points_rebounds_assists"),
    (r"\bp\+r\b|\bpts\+reb\b", "player_points_rebounds"),
    (r"\bp\+a\b|\bpts\+ast\b", "player_points_assists"),
    (r"\br\+a\b|\breb\+ast\b", "player_rebounds_assists"),
    (r"\b3pm\b|\bthrees\b|\b3pt\b", "player_threes"),
    (r"\bast\b|\bassists?\b", "player_assists"),
    (r"\breb\b|\brebounds?\b", "player_rebounds"),
    (r"\bpts\b|\bpoints?\b", "player_points"),
    (r"\brec\s*yds\b|\breceiving\s*yards?\b", "player_reception_yds"),
    (r"\brec\b|\breceptions?\b", "player_receptions"),
    (r"\brush\s*yds\b|\brushing\s*yards?\b", "player_rush_yds"),
    (r"\bpass\s*yds\b|\bpassing\s*yards?\b", "player_pass_yds"),
    (r"\bsaves?\b", "goalie_saves"),
    (r"\bsog\b|\bshots?\b", "player_shots_on_goal"),
]

TIER_RANK = {"ORANGE": 1, "YELLOW": 2, "GREEN": 3}


# ==============================================================================
# NAME & TEAM NORMALIZATION
# ==============================================================================
def normalize_name(name: str) -> str:
    if not name:
        return ""
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    s = s.lower().replace(".", "").replace("'", "").replace("-", " ")
    s = re.sub(r"[^a-z0-9\s]", "", s)
    tokens = [t for t in s.split() if t]
    suffixes = {"jr", "sr", "ii", "iii", "iv", "v"}
    while len(tokens) > 2 and tokens[-1] in suffixes:
        tokens.pop()
    return " ".join(tokens)


def canonical_team(team_raw: str, v2_sport: str) -> str:
    s = (v2_sport or "").lower().strip()
    if s == "nba":
        return normalize_nba_team(team_raw)
    if s == "nfl":
        return normalize_nfl_team(team_raw)
    if s == "nhl":
        return normalize_nhl_team(team_raw)
    return (team_raw or "").strip().upper()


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
    parts = [p for p in full_name.strip().split() if p]
    suffixes = {"jr", "sr", "ii", "iii", "iv", "v"}
    while len(parts) > 2 and parts[-1].rstrip(".").lower() in suffixes:
        parts.pop()
    if len(parts) < 2:
        return full_name.strip()
    return f"{parts[0][0]}. {parts[-1]}"


def _lookup_with_aliases(mapping: dict, player_name: str):
    for v in name_variants(player_name):
        if v in mapping:
            return mapping[v]
    return None


# ==============================================================================
# ODDS, TIMING WINDOW, & OPTION-A COMPACT TAG HELPERS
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
    pct = 0.25 if bankroll < 150.0 else 0.025
    return round(bankroll * pct, 2)


def evaluate_lock_window(
    v2_sport: str,
    now_et: datetime,
    tip_et: datetime,
    hours_to_tip: float,
) -> tuple[bool, str]:
    """V2.9 Day-Of Lock Gate: returns (is_lockable, short_reason_if_watchlist)."""
    if tip_et.date() != now_et.date():
        return False, f"Future slate ({tip_et.strftime('%b %d')})"

    now_hm = (now_et.hour, now_et.minute)

    if v2_sport == "nba":
        is_matinee = tip_et.hour <= 17
        drop_hm = NBA_MATINEE_DROP_ET if is_matinee else NBA_EVENING_DROP_ET
        if hours_to_tip <= 3.0:
            return True, ""
        if hours_to_tip <= NBA_LOCK_WINDOW_HOURS and now_hm >= drop_hm:
            return True, ""
        drop_lbl = f"{drop_hm[0] % 12 or 12}:{drop_hm[1]:02d}{'p' if drop_hm[0] >= 12 else 'a'}"
        if now_hm < drop_hm:
            return False, f"Unlocks {drop_lbl} ET"
        return False, f"{hours_to_tip:.1f}h out (<= {NBA_LOCK_WINDOW_HOURS:g}h)"

    if v2_sport == "nfl":
        if hours_to_tip <= NFL_LOCK_WINDOW_HOURS:
            return True, ""
        return False, f"Wait inactives ({hours_to_tip:.1f}h)"

    if v2_sport == "nhl":
        if hours_to_tip <= NHL_LOCK_WINDOW_HOURS:
            return True, ""
        return False, f"Wait skate lock ({hours_to_tip:.1f}h)"

    return True, ""


def build_alt_book_chip(
    target_book: str,
    sport_key: str,
    side: str,
    price: int,
    books_map: dict[str, dict[str, int]],
    early_exit: bool,
) -> tuple[str, str]:
    """Return (short_chip_for_option_a, verbose_tiebreaker_for_log)."""
    other_key = "fanduel" if target_book == "draftkings" else "draftkings"
    other_lbl = "FD" if other_key == "fanduel" else "DK"
    other_price = (books_map.get(other_key) or {}).get(side)

    if target_book == "draftkings" and early_exit:
        chip = "1H EE" if other_price is None else f"1H EE · FD {fmt_am(other_price)}"
        verbose = f"Alt FD {fmt_am(other_price)} · DK 1H EE (+3-5c)" if other_price is not None else "DK 1H Early Exit (+3-5c)"
        return chip, verbose

    if target_book == "fanduel" and sport_key == "basketball_nba" and side == "over":
        if other_price is not None:
            imp_gap = american_to_implied(other_price) - american_to_implied(price)
            if other_price >= MIN_ODDS and imp_gap <= DK_EE_IMPLIED_ALLOWANCE:
                return f"DK {fmt_am(other_price)} (EE)", f"Alt DK {fmt_am(other_price)} (within 5c — DK 1H EE live)"
            return f"DK {fmt_am(other_price)}", f"Alt DK {fmt_am(other_price)} (FD clears EE gap)"
        return "FD best", "FD sole best"

    if other_price is not None:
        return f"{other_lbl} {fmt_am(other_price)}", f"Alt {other_lbl} {fmt_am(other_price)}"
    return f"{'DK' if target_book == 'draftkings' else 'FD'} only", f"{'DK' if target_book == 'draftkings' else 'FD'} sole book"


def _compact_flag(text: str) -> str:
    """Shorten verbose module flags to crisp <=18-char chips for Option A (rain-first priority)."""
    s = re.sub(r"[⚠️🚨]+", "", text or "").strip()
    low = s.lower()
    if "five-out" in low:
        return "5-Out Reb"
    if "playmaker vacuum" in low or "primary creator out" in low:
        return "Ast Vac"
    if "scoring vacuum" in low or "usage vacuum" in low:
        return "Usage Vac"
    if "glass vacuum" in low or "opp #1 glass out" in low:
        return "Glass Vac"
    if "target vacuum" in low or "target funnel" in low:
        return "Tgt Vac"
    if "carry vacuum" in low:
        return "Carry Vac"
    if "qb1 out" in low:
        return "QB1 OUT"
    if "star returned" in low:
        return "Star Back"
    if "q-watch" in low or "questionable" in low:
        return "Q-Watch"
    if "goalie unconfirmed" in low or "goalie likely" in low or "hold until confirmed" in low:
        return "Goalie TBD"
    if "confirmed starter" in low:
        return "Goalie OK"
    if "3pm under variance" in low:
        return "3PM Var"
    if "moderate blowout" in low:
        return "Blowout risk"
    if "tight spread" in low:
        return "Tight 4Q"
    if "road b2b" in low and "altitude" in low:
        return "B2B Alt"
    if "road b2b" in low or "b2b" in low:
        return "Opp B2B" if "opp " in low else "B2B"
    if "altitude" in low:
        return "Altitude"

    # V2.9 Precipitation-first weather formatting (never mask rain/snow as Wind 6m)
    m_wind = re.search(r"(\d+)\s*mph", low)
    wind_suffix = f" · {m_wind.group(1)}m" if m_wind else ""
    if "snow" in low or "blizzard" in low:
        return f"Snow{wind_suffix}"
    if "sleet" in low or "freezing" in low or "ice" in low:
        return f"Ice/Sleet{wind_suffix}"
    if "heavy rain" in low or "storm" in low or "downpour" in low:
        return f"Hvy Rain{wind_suffix}"
    if "rain" in low or "precip" in low or "shower" in low or "wet" in low:
        return f"Rain{wind_suffix}"
    if "wind" in low:
        return f"Wind {m_wind.group(1)}m" if m_wind else "Wind"

    m_rank = re.search(r"([A-Z]{2,3})\s+#(\d+)\s+([A-Z0-9+]+)", s)
    if m_rank:
        return f"{m_rank.group(1)} #{m_rank.group(2)} {m_rank.group(3)}"
    return s[:18].rstrip(" ·(-")


def _join_chips(chips: list[str], prefix: str, max_len: int = 36) -> str:
    """Join deduplicated chips under max_len so lines never scroll right on Android."""
    seen: set[str] = set()
    kept: list[str] = []
    cur = prefix
    for ch in chips:
        c = ch.strip()
        if not c or c.lower() in seen:
            continue
        sep = " · " if kept else ""
        if len(cur) + len(sep) + len(c) <= max_len:
            cur += sep + c
            kept.append(c)
            seen.add(c.lower())
        elif not kept:
            return (prefix + c)[:max_len]
    return cur if kept else ""


# ==============================================================================
# ESPN LIVE INJURY SANITY CHECK (NBA, NFL, NHL)
# ==============================================================================
def classify_injury_severity(status: str, fantasy_status: str, comment: str) -> str:
    st = (status or "").lower()
    fs = (fantasy_status or "").lower()
    cm = (comment or "").lower()

    out_phrases = (
        "ruled out", "will not play", "won't play", "will sit",
        "out for", "sidelined for", "season-ending",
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
                "team": t_abbr or team_name,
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
# ESPN NBA PLAYER STATS CACHE (FTA/G, FTr, & STAR PROFILE FALLBACK)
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
            if (
                cached.get("schema_v") == NBA_STATS_SCHEMA_V
                and age_sec < NBA_STATS_TTL_HOURS * 3600
                and len(cached.get("players", {})) >= 150
            ):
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
                    "region": "us", "lang": "en", "contentorigin": "espn",
                    "isqualified": "false", "seasontype": "2",
                    "page": page, "limit": 100, "sort": "offensive.avgPoints:desc",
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

            raw_team = ath.get("teamShortName") or ""
            if not raw_team and isinstance(ath.get("teams"), list) and ath["teams"]:
                last_t = ath["teams"][-1]
                raw_team = last_t.get("abbreviation") or last_t.get("shortDisplayName") or ""
            team_abbr = normalize_nba_team(raw_team)
            pos = (
                str(ath["position"].get("abbreviation", "")).upper()
                if isinstance(ath.get("position"), dict)
                else ""
            )

            fta = fga = pts = reb = ast = mpg = gp = None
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
                    elif n_key == "avgpoints" or l_key == "PTS":
                        pts = _parse_stat_float(val)
                    elif n_key == "avgrebounds" or l_key == "REB":
                        reb = _parse_stat_float(val)
                    elif n_key == "avgassists" or l_key == "AST":
                        ast = _parse_stat_float(val)
                    elif n_key == "avgminutes" or l_key == "MIN":
                        mpg = _parse_stat_float(val)
                    elif n_key == "gamesplayed" or l_key == "GP":
                        gp = _parse_stat_float(val)

            if fta is not None:
                ftr = round(fta / fga, 2) if (fga and fga > 0) else None
                players[normalize_name(full_name)] = {
                    "name": full_name,
                    "team": team_abbr,
                    "pos": pos,
                    "gp": int(gp or 0),
                    "mpg": round(mpg or 0.0, 1),
                    "pts": round(pts or 0.0, 1),
                    "reb": round(reb or 0.0, 1),
                    "ast": round(ast or 0.0, 1),
                    "fta": round(fta, 1),
                    "ftr": ftr,
                }

        pag = data.get("pagination") or {}
        if page >= int(pag.get("pages") or page):
            break

    if players:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        NBA_STATS_CACHE.write_text(
            json.dumps({"ts": time.time(), "schema_v": NBA_STATS_SCHEMA_V, "players": players}),
            encoding="utf-8",
        )
        print(f"[NBA Stats] Cached FTA/FTr + star profile data for {len(players)} players.")
        return True, players

    return False, {}


# ==============================================================================
# PLAYER -> (TEAM, OPPONENT, IS_HOME) RESOLVER (NBA, NFL, NHL)
# ==============================================================================
class PlayerTeamResolver:
    """Resolves which side of away@home a candidate player plays for across NBA, NFL, and NHL."""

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

    def _match_from_sets(
        self,
        player_name: str,
        away_abbr: str,
        home_abbr: str,
        away_norms: set[str],
        home_norms: set[str],
    ) -> tuple[str, str, bool | None]:
        variants = set(name_variants(player_name))
        in_away = bool(variants & away_norms)
        in_home = bool(variants & home_norms)
        if in_away and not in_home:
            return away_abbr, home_abbr, False
        if in_home and not in_away:
            return home_abbr, away_abbr, True

        p_norm = normalize_name(player_name)
        last_tok = p_norm.split()[-1] if p_norm else ""
        if last_tok:
            in_away_l = any(n.split()[-1] == last_tok for n in away_norms if n)
            in_home_l = any(n.split()[-1] == last_tok for n in home_norms if n)
            if in_away_l and not in_home_l:
                return away_abbr, home_abbr, False
            if in_home_l and not in_away_l:
                return home_abbr, away_abbr, True
        return "", "", None

    def resolve(
        self,
        v2_sport: str,
        player_name: str,
        away_team: str,
        home_team: str,
        inj_by_player: dict,
    ) -> tuple[str, str, bool | None]:
        if v2_sport == "nba":
            away_abbr = normalize_nba_team(away_team)
            home_abbr = normalize_nba_team(home_team)
            profiles = self.vacuum_eng._ensure_team_profiles()
            away_norms = {p["norm"] for p in profiles.get(away_abbr, [])}
            home_norms = {p["norm"] for p in profiles.get(home_abbr, [])}

            res = self._match_from_sets(player_name, away_abbr, home_abbr, away_norms, home_norms)
            if res[0]:
                return res

            p_inj = _lookup_with_aliases(inj_by_player, player_name)
            if p_inj and p_inj.get("team"):
                t_abbr = normalize_nba_team(p_inj["team"])
                if t_abbr == away_abbr:
                    return away_abbr, home_abbr, False
                if t_abbr == home_abbr:
                    return home_abbr, away_abbr, True
            return "", "", None

        if v2_sport == "nfl":
            away_abbr = normalize_nfl_team(away_team)
            home_abbr = normalize_nfl_team(home_team)
            profiles = self.vacuum_eng._ensure_nfl_team_profiles()
            away_norms = {p["norm"] for p in profiles.get(away_abbr, [])}
            home_norms = {p["norm"] for p in profiles.get(home_abbr, [])}

            res = self._match_from_sets(player_name, away_abbr, home_abbr, away_norms, home_norms)
            if res[0]:
                return res

            p_inj = _lookup_with_aliases(inj_by_player, player_name)
            if p_inj and p_inj.get("team"):
                t_abbr = normalize_nfl_team(p_inj["team"])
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
            return self._match_from_sets(player_name, away_abbr, home_abbr, away_norms, home_norms)

        return away_team, home_team, None


# ==============================================================================
# ACTIVE-TICKET WATCHDOG, LOCKED CLV LOGGER, & AUTOMATIC PAPER CLV LAB (G + Y)
# ==============================================================================
def load_watchdog_state() -> dict:
    if not WATCHDOG_STATE_FILE.exists():
        return {}
    try:
        data = json.loads(WATCHDOG_STATE_FILE.read_text(encoding="utf-8"))
        cutoff = time.time() - (72 * 3600)
        return {k: v for k, v in data.items() if v.get("ts", 0) > cutoff}
    except Exception:
        return {}


def save_watchdog_state(wd_state: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    WATCHDOG_STATE_FILE.write_text(json.dumps(wd_state, indent=2), encoding="utf-8")


def load_clv_log() -> dict:
    if not CLV_LOG_FILE.exists():
        return {}
    try:
        return json.loads(CLV_LOG_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_clv_log(clv_log: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    CLV_LOG_FILE.write_text(json.dumps(clv_log, indent=2), encoding="utf-8")


def load_paper_clv_log() -> dict:
    if not PAPER_CLV_LOG_FILE.exists():
        return {}
    try:
        return json.loads(PAPER_CLV_LOG_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_paper_clv_log(paper_log: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    PAPER_CLV_LOG_FILE.write_text(json.dumps(paper_log, indent=2), encoding="utf-8")


def record_paper_green_alerts(items: list[dict], paper_log: dict) -> bool:
    """Automatically log every GREEN and YELLOW alert (incl. muted HOLDs) for hands-free CLV A/B testing."""
    dirty = False
    now_et_str = datetime.now(ET_TZ).strftime("%Y-%m-%d %H:%M:%S ET")
    for it in items:
        tier = it.get("tier")
        if tier not in ("GREEN", "YELLOW"):
            continue
        key = it["dedupe_key"]
        if key in paper_log:
            rec = paper_log[key]
            if rec.get("closed"):
                continue
            prev_tier = rec.get("tier", "GREEN")
            promoted_tier = (prev_tier != "GREEN" and tier == "GREEN")
            newly_lockable = (not rec.get("is_lockable") and bool(it.get("is_lockable")))
            if promoted_tier or newly_lockable:
                rec["tier"] = tier
                rec["downgraded"] = bool(it.get("downgraded"))
                rec["mute_push"] = bool(it.get("mute_push"))
                rec["short_warns"] = list(it.get("short_warns", []))
                rec["v2_score"] = it["v2_score"]
                rec["dispersion"] = it.get("dispersion", 0.0)
                rec["is_lockable"] = bool(it.get("is_lockable"))
                rec["lock_mode"] = it["lock_mode"]
                rec["alert_price"] = it["price"]
                rec["alert_ev_pct"] = it["ev_pct"]
                rec["alert_fair_p"] = it["fair_p"]
                rec["alert_fair_am"] = fmt_am(it["fair_am"])
                rec["hours_before_tip_alerted"] = it["hours_to_tip"]
                rec["alert_at_et"] = now_et_str
                dirty = True
            continue

        paper_log[key] = {
            "event_id": it["event_id"],
            "date": it["game_date"],
            "sport": it["v2_sport"],
            "matchup": it["matchup_tag"],
            "player": it["player"],
            "player_norm": normalize_name(it["player"]),
            "market": it["mkey"],
            "market_label": it["market"],
            "side": it["side"],
            "point": it["point"],
            "book": it["book"],
            "tier": tier,
            "downgraded": bool(it.get("downgraded")),
            "mute_push": bool(it.get("mute_push")),
            "short_warns": list(it.get("short_warns", [])),
            "v2_score": it["v2_score"],
            "dispersion": it.get("dispersion", 0.0),
            "is_lockable": bool(it.get("is_lockable")),
            "lock_mode": it.get("lock_mode", "LOCKABLE"),
            "alert_at_et": now_et_str,
            "hours_before_tip_alerted": it["hours_to_tip"],
            "alert_price": it["price"],
            "alert_ev_pct": it["ev_pct"],
            "alert_fair_p": it["fair_p"],
            "alert_fair_am": fmt_am(it["fair_am"]),
            "closed": False,
            "closing_captured_at_et": None,
            "minutes_to_tip_close": None,
            "closing_fair_side_prob": None,
            "closing_fair_side_am": None,
            "closing_book_price": None,
            "clv_edge_pct": None,
            "beat_close": None,
        }
        dirty = True
        icon = "🟢" if tier == "GREEN" else "🟡"
        mute_lbl = " MUTED" if it.get("mute_push") else ""
        print(
            f"[Paper CLV] Tracked {icon}{mute_lbl} {it['player']} {it['side_short']}{it['point']:g} "
            f"{it['market']} @ {fmt_am(it['price'])} ({it['book']}, +{it['ev_pct']}% EV, {it['lock_mode']})"
        )
    return dirty


def update_paper_clv_for_event(
    event_id: str,
    v2_sport: str,
    matchup_tag: str,
    game_date: str,
    commence_dt: datetime,
    now_utc: datetime,
    grouped: dict,
    paper_log: dict,
) -> bool:
    """Capture/refresh closing sharp-weighted no-vig fair line inside 25m of tip-off for all paper alerts."""
    minutes_to_tip = (commence_dt - now_utc).total_seconds() / 60.0
    if not (0.0 < minutes_to_tip <= CLV_CAPTURE_WINDOW_MIN):
        return False

    dirty = False
    now_et_str = datetime.now(ET_TZ).strftime("%Y-%m-%d %H:%M:%S ET")

    for rec in paper_log.values():
        if not isinstance(rec, dict):
            continue
        same_event = (event_id and rec.get("event_id") == event_id) or (
            rec.get("sport") == v2_sport
            and rec.get("date") == game_date
            and rec.get("matchup") == matchup_tag
        )
        if not same_event:
            continue

        target_mkey = rec.get("market")
        target_pnorm = rec.get("player_norm") or normalize_name(rec.get("player", ""))
        target_pt = rec.get("point")
        side = rec.get("side")
        alert_price = rec.get("alert_price")
        if not (target_mkey and target_pnorm and target_pt is not None and side and alert_price is not None):
            continue

        matched_books = None
        for (mkey, cand_player, point), books_map in grouped.items():
            if mkey == target_mkey and point == float(target_pt) and normalize_name(cand_player) == target_pnorm:
                matched_books = books_map
                break

        if not matched_books:
            continue

        pairs = []
        for bkey, sides in matched_books.items():
            if "over" not in sides or "under" not in sides:
                continue
            imp_o = american_to_implied(sides["over"])
            imp_u = american_to_implied(sides["under"])
            hold = imp_o + imp_u
            if 0.95 <= hold <= 1.25:
                pairs.append((imp_o / hold, 2.0 if bkey in SHARP_BOOKS else 1.0))

        if len(pairs) < 3:
            continue

        close_over_p = weighted_median(pairs)
        fair_side_p = close_over_p if side == "over" else (1.0 - close_over_p)
        clv_edge_pct = round((fair_side_p - american_to_implied(int(alert_price))) * 100.0, 2)
        beat_close = clv_edge_pct > 0

        book_key = "draftkings" if rec.get("book") == "DraftKings" else "fanduel"
        close_book_price = (matched_books.get(book_key) or {}).get(side)

        rec["closed"] = True
        rec["closing_captured_at_et"] = now_et_str
        rec["minutes_to_tip_close"] = round(minutes_to_tip, 1)
        rec["closing_fair_side_prob"] = round(fair_side_p, 4)
        rec["closing_fair_side_am"] = fmt_am(prob_to_american(fair_side_p))
        rec["closing_book_price"] = close_book_price
        rec["clv_edge_pct"] = clv_edge_pct
        rec["beat_close"] = beat_close
        dirty = True
        icon = "🟢" if rec.get("tier", "GREEN") == "GREEN" else "🟡"
        print(
            f"[Paper CLV Close] {icon} {rec['player']} {side[0].upper()}{target_pt:g} "
            f"{rec.get('market_label', target_mkey)} @ {fmt_am(int(alert_price))} -> "
            f"Close Fair {rec['closing_fair_side_am']} ({clv_edge_pct:+.2f}% CLV, {minutes_to_tip:.1f}m pre-tip)"
        )

    return dirty


def summarize_paper_clv(paper_log: dict) -> str:
    def _bucket_stats(target_tier: str) -> str:
        open_n = closed_n = beats = 0
        over_n = over_b = under_n = under_b = 0
        edges: list[float] = []
        for rec in paper_log.values():
            if not isinstance(rec, dict):
                continue
            rec_tier = rec.get("tier", "GREEN")
            if rec_tier != target_tier:
                continue
            if not rec.get("closed") or rec.get("beat_close") is None:
                open_n += 1
                continue
            closed_n += 1
            b = bool(rec["beat_close"])
            if b:
                beats += 1
            if rec.get("clv_edge_pct") is not None:
                edges.append(float(rec["clv_edge_pct"]))
            if rec.get("side") == "over":
                over_n += 1
                if b:
                    over_b += 1
            elif rec.get("side") == "under":
                under_n += 1
                if b:
                    under_b += 1

        icon = "🟢" if target_tier == "GREEN" else "🟡"
        if closed_n == 0:
            return f"{icon} 0c/{open_n}o"
        beat_pct = int(round(100.0 * beats / closed_n))
        avg_edge = sum(edges) / len(edges) if edges else 0.0
        o_txt = f"O{int(round(100.0 * over_b / over_n))}" if over_n else "O-"
        u_txt = f"U{int(round(100.0 * under_b / under_n))}" if under_n else "U-"
        return f"{icon} {beat_pct}% ({avg_edge:+.1f}%, {closed_n}c/{open_n}o {o_txt}/{u_txt})"

    return f"Paper CLV: {_bucket_stats('GREEN')} | {_bucket_stats('YELLOW')}"


def _infer_market_from_note(note: str) -> str | None:
    if not note:
        return None
    s = note.lower()
    for pat, mkey in NOTE_TO_MARKET_PATTERNS:
        if re.search(pat, s):
            return mkey
    return None


def _parse_ticket_note(note: str) -> dict:
    out: dict = {"side": None, "point": None, "market": _infer_market_from_note(note), "locked_price": None}
    if not note:
        return out
    m_side = re.search(r"\b([ou])\s*(\d+(?:\.\d+)?)", note, flags=re.IGNORECASE)
    if m_side:
        out["side"] = "over" if m_side.group(1).lower() == "o" else "under"
        try:
            out["point"] = float(m_side.group(2))
        except ValueError:
            pass
    else:
        if re.search(r"\bover\b", note, flags=re.IGNORECASE):
            out["side"] = "over"
        elif re.search(r"\bunder\b", note, flags=re.IGNORECASE):
            out["side"] = "under"

    m_price = re.search(r"@\s*([+-]\d{3,4})\b", note)
    if not m_price:
        m_price = re.search(r"(?:^|\s)([+-]\d{3,4})(?:\s|\(|$)", note)
    if m_price:
        try:
            out["locked_price"] = int(m_price.group(1))
        except ValueError:
            pass
    return out


def summarize_clv_telemetry(clv_log: dict) -> str:
    total = beats = 0
    over_n = over_beats = 0
    under_n = under_beats = 0
    edges: list[float] = []
    lock_hours: list[float] = []

    for rec in clv_log.values():
        if not isinstance(rec, dict):
            continue
        side = rec.get("side")
        edge_pct = rec.get("clv_edge_pct")
        beat = rec.get("beat_close")

        if beat is None and rec.get("note") and rec.get("closing_fair_over_prob"):
            parsed = _parse_ticket_note(rec["note"])
            side = parsed["side"]
            mkey = parsed["market"]
            pt = parsed["point"]
            lprice = parsed["locked_price"]
            c_map = rec["closing_fair_over_prob"]
            if side and lprice is not None and isinstance(c_map, dict):
                close_over_p = None
                if mkey and pt is not None:
                    close_over_p = c_map.get(f"{mkey}|{pt:g}")
                if close_over_p is None and len(c_map) == 1:
                    close_over_p = next(iter(c_map.values()))
                if close_over_p is not None:
                    fair_side_p = close_over_p if side == "over" else (1.0 - close_over_p)
                    edge_pct = round((fair_side_p - american_to_implied(lprice)) * 100.0, 2)
                    beat = edge_pct > 0

        if rec.get("hours_before_tip_locked") is not None:
            try:
                lock_hours.append(float(rec["hours_before_tip_locked"]))
            except (ValueError, TypeError):
                pass

        if beat is None:
            continue

        total += 1
        if beat:
            beats += 1
        if edge_pct is not None:
            edges.append(float(edge_pct))
        if side == "over":
            over_n += 1
            if beat:
                over_beats += 1
        elif side == "under":
            under_n += 1
            if beat:
                under_beats += 1

    if total == 0:
        return "CLV: 0 closed tickets tracked yet"

    beat_pct = int(round(100.0 * beats / total))
    avg_edge = sum(edges) / len(edges) if edges else 0.0
    o_txt = f"O {int(round(100.0 * over_beats / over_n))}% ({over_beats}/{over_n})" if over_n else "O n/a"
    u_txt = f"U {int(round(100.0 * under_beats / under_n))}% ({under_beats}/{under_n})" if under_n else "U n/a"
    lh_txt = f" · Avg Lock {sum(lock_hours) / len(lock_hours):.1f}h" if lock_hours else ""
    return f"CLV ({total}): {beat_pct}% beat ({avg_edge:+.1f}%) · {o_txt} · {u_txt}{lh_txt}"


def check_watchdog_for_event(
    v2_sport: str,
    sport_label: str,
    away_abbr: str,
    home_abbr: str,
    game_date: str,
    tip_short: str,
    commence_dt: datetime,
    now_utc: datetime,
    grouped: dict,
    inj_ok: bool,
    inj_by_player: dict,
    card_entries: list[dict],
    wd_state: dict,
    clv_log: dict,
) -> bool:
    event_teams = {t for t in (away_abbr, home_abbr) if t}
    if not event_teams or not card_entries:
        return False

    matchup_tag = f"{away_abbr}@{home_abbr}"
    now_ts = time.time()
    clv_updated = False

    curr_inj: dict[str, str] = {}
    if inj_ok:
        for info in inj_by_player.values():
            sev = info.get("severity")
            if sev not in ("OUT", "QUESTIONABLE"):
                continue
            t_code = canonical_team(info.get("team", ""), v2_sport)
            if t_code in event_teams:
                label = f"{t_code} {short_player_name(info['name'])}"
                curr_inj[label] = sev

    minutes_to_tip = (commence_dt - now_utc).total_seconds() / 60.0

    for entry in card_entries:
        if str(entry.get("sport", "")).lower().strip() != v2_sport:
            continue
        if str(entry.get("date", ""))[:10] != game_date:
            continue

        e_teams = {canonical_team(t, v2_sport) for t in entry.get("teams", []) if t}
        if not e_teams and entry.get("matchup"):
            e_teams = {
                canonical_team(t, v2_sport)
                for t in parse_matchup_teams(entry["matchup"], v2_sport)
            }
        if not (e_teams & event_teams):
            continue

        player = (entry.get("player") or "").strip()
        p_norm = normalize_name(player)
        note = (entry.get("note") or "").strip()
        entry_id = f"{game_date}|{v2_sport}|{matchup_tag}|{p_norm}"

        self_sev = "ACTIVE"
        p_inj_info = _lookup_with_aliases(inj_by_player, player) if (inj_ok and player) else None
        if p_inj_info:
            sev = p_inj_info.get("severity", "ACTIVE")
            if sev in ("OUT", "QUESTIONABLE"):
                self_sev = sev

        parsed_note = _parse_ticket_note(note)
        target_mkey = parsed_note["market"]
        curr_lines: dict[str, float] = {}
        if p_norm:
            for (mkey, cand_player, point), books_map in grouped.items():
                if normalize_name(cand_player) != p_norm:
                    continue
                if target_mkey and mkey != target_mkey:
                    continue
                pairs = []
                for bkey, sides in books_map.items():
                    if "over" not in sides or "under" not in sides:
                        continue
                    imp_o = american_to_implied(sides["over"])
                    imp_u = american_to_implied(sides["under"])
                    hold = imp_o + imp_u
                    if 0.95 <= hold <= 1.25:
                        pairs.append((imp_o / hold, 2.0 if bkey in SHARP_BOOKS else 1.0))
                if len(pairs) >= 3:
                    curr_lines[f"{mkey}|{point:g}"] = round(weighted_median(pairs), 4)

        if 0.0 < minutes_to_tip <= CLV_CAPTURE_WINDOW_MIN and curr_lines:
            hours_before_tip_locked = None
            added_raw = entry.get("added_at")
            if added_raw:
                try:
                    added_dt = datetime.fromisoformat(str(added_raw).replace("Z", "+00:00"))
                    if added_dt.tzinfo is None:
                        added_dt = added_dt.replace(tzinfo=ET_TZ)
                    hours_before_tip_locked = round(
                        (commence_dt - added_dt.astimezone(timezone.utc)).total_seconds() / 3600.0,
                        2,
                    )
                except ValueError:
                    pass

            clv_edge_pct = None
            beat_close = None
            side = parsed_note["side"]
            pt = parsed_note["point"]
            lprice = parsed_note["locked_price"]
            if side and lprice is not None:
                close_over_p = None
                if target_mkey and pt is not None:
                    close_over_p = curr_lines.get(f"{target_mkey}|{pt:g}")
                if close_over_p is None and len(curr_lines) == 1:
                    close_over_p = next(iter(curr_lines.values()))
                if close_over_p is not None:
                    fair_side_p = close_over_p if side == "over" else (1.0 - close_over_p)
                    clv_edge_pct = round((fair_side_p - american_to_implied(lprice)) * 100.0, 2)
                    beat_close = clv_edge_pct > 0

            clv_log[entry_id] = {
                "captured_at_et": datetime.now(ET_TZ).strftime("%Y-%m-%d %H:%M:%S ET"),
                "minutes_to_tip": round(minutes_to_tip, 1),
                "hours_before_tip_locked": hours_before_tip_locked,
                "sport": v2_sport,
                "matchup": matchup_tag,
                "player": player,
                "note": note,
                "side": side,
                "market": target_mkey,
                "locked_price": lprice,
                "clv_edge_pct": clv_edge_pct,
                "beat_close": beat_close,
                "closing_fair_over_prob": curr_lines,
                "closing_fair_over_am": {k: fmt_am(prob_to_american(v)) for k, v in curr_lines.items()},
                "closing_fair_under_am": {k: fmt_am(prob_to_american(1.0 - v)) for k, v in curr_lines.items()},
            }
            clv_updated = True
            print(
                f"[CLV] Logged close ({minutes_to_tip:.1f}m pre-tip) for {player} ({matchup_tag}) "
                f"| edge={clv_edge_pct}% | locked {hours_before_tip_locked}h pre-tip."
            )

        prev = wd_state.get(entry_id)

        if prev is None:
            wd_state[entry_id] = {
                "ts": now_ts,
                "date": game_date,
                "inj": curr_inj if inj_ok else {},
                "lines": curr_lines,
                "self_status": self_sev,
            }
            if self_sev in ("OUT", "QUESTIONABLE"):
                send_ntfy(
                    title=f"🚨 WATCHDOG · {matchup_tag}",
                    body=(
                        f"{player}" + (f" ({note})" if note else "") + "\n"
                        f"⚠️ LISTED {self_sev} — check status/cash-out"
                    ),
                    priority=4,
                )
            print(f"[Watchdog] Baseline set for {matchup_tag} ({player or 'game'}).")
            continue

        alerts: list[str] = []

        prev_self = prev.get("self_status", "ACTIVE")
        if inj_ok and self_sev != prev_self:
            if self_sev in ("OUT", "QUESTIONABLE"):
                alerts.append(f"⚠️ {player} NOW {self_sev} (was {prev_self})")
            else:
                alerts.append(f"✅ {player} CLEARED (was {prev_self})")
            prev["self_status"] = self_sev

        if inj_ok:
            prev_inj = prev.get("inj", {})
            new_out = [p for p, s in curr_inj.items() if s == "OUT" and prev_inj.get(p) != "OUT"]
            new_q = [p for p, s in curr_inj.items() if s == "QUESTIONABLE" and p not in prev_inj]
            cleared = [p for p in prev_inj if p not in curr_inj]
            if new_out:
                alerts.append(f"OUT: {', '.join(new_out[:3])}")
            if new_q:
                alerts.append(f"Q: {', '.join(new_q[:3])}")
            if cleared:
                alerts.append(f"IN: {', '.join(cleared[:3])}")
            prev["inj"] = curr_inj

        prev_lines = prev.setdefault("lines", {})
        steam_thresh = WATCHDOG_STEAM_PROB_DIFF if target_mkey else 0.055
        for lk, curr_p in curr_lines.items():
            if lk not in prev_lines:
                prev_lines[lk] = curr_p
                continue
            old_p = float(prev_lines[lk])
            diff = curr_p - old_p
            if abs(diff) >= steam_thresh:
                mkey_str, pt_str = lk.split("|", 1)
                mlbl = MARKET_LABELS.get(mkey_str, mkey_str)
                alerts.append(
                    f"MOVE {mlbl} {pt_str}: {fmt_am(prob_to_american(old_p))}→"
                    f"{fmt_am(prob_to_american(curr_p))} ({diff * 100:+.1f}%)"
                )
                prev_lines[lk] = curr_p

        prev["ts"] = now_ts

        if alerts:
            ticket_lbl = f"{player} ({note})" if (player and note) else (player or matchup_tag)
            body = f"{ticket_lbl}\n" + "\n".join(alerts)
            send_ntfy(
                title=f"🚨 WATCHDOG · {matchup_tag}",
                body=body,
                priority=4,
            )
            print(f"[Watchdog] Alert fired for {matchup_tag}: {' | '.join(alerts)}")

    return clv_updated


# ==============================================================================
# V2.9 COMPOSITE SCORING, DISPERSION GATE, TIMING GATE, & OPTION-A PACKING
# ==============================================================================
def compute_v2_verdict(
    item: dict,
    engines: dict,
    resolver: PlayerTeamResolver,
    inj_by_player: dict,
    nba_stats: dict,
) -> dict | None:
    v2_sport = item["v2_sport"]
    player = item["player"]
    mkey = item["mkey"]
    side = item["side"]
    point = item["point"]
    ev_pct = item["ev_pct"]
    away_team = item["away_team"]
    home_team = item["home_team"]
    away_abbr = item["away_abbr"]
    home_abbr = item["home_abbr"]
    game_date = item["game_date"]
    commence_raw = item["commence_raw"]
    spread_val = item.get("spread_val")
    fav_abbr = item.get("fav_abbr", "")
    is_blowout_spread = bool(item.get("is_blowout_spread", False))
    hours_to_tip = float(item.get("hours_to_tip", 99.0))
    dispersion = float(item.get("dispersion", 0.0))

    # --- MODULE 5: CORRELATION LOCK & DAILY BULLET CAP ---
    corr_res = engines["correlation"].evaluate_correlation(
        sport=v2_sport,
        team=away_abbr,
        opponent=home_abbr,
        player_name=player,
        game_date=game_date,
    )
    if corr_res.get("gate") == "HARD_VETO":
        print(f"V2 SUPPRESSED [{corr_res['summary']}]: {player} {item['side_short']}{point:g} {item['market']}")
        return None

    p_team, p_opp, is_home = resolver.resolve(v2_sport, player, away_team, home_team, inj_by_player)

    # --- MODULE 1: V2.9 DEEP FLOOR, ALIAS RESOLVER, NFLVERSE, SHOT-VOL, TS% REGRESSION ---
    try:
        floor_res = engines["gamelogs"].evaluate_floor(
            sport=v2_sport,
            player_name=player,
            market=mkey,
            side=side,
            line=point,
            ev_pct=ev_pct,
            is_home=is_home,
            sharp_count=item["sharp_count"],
            team=p_team,
            spread_val=spread_val,
        )
    except Exception as exc:
        print(f"[V2 gamelogs] Error for {player}: {exc}")
        floor_res = {
            "available": False, "score_delta": 0, "gate": "PASS",
            "reasons": [], "pos_tags": [], "warn_tags": [],
            "compact_floor": "", "summary": "", "deep_detail": "",
        }

    # --- MODULE 2: ASYMMETRIC USAGE-VACUUM, Q/D FREEZE, & RETURNS ---
    if v2_sport in ("nba", "nfl") and p_team and p_opp:
        try:
            vac_res = engines["vacuum"].evaluate_vacuum(
                sport=v2_sport,
                player_name=player,
                team=p_team,
                opponent=p_opp,
                market=mkey,
                side=side,
                ev_pct=ev_pct,
                hours_to_tip=hours_to_tip,
            )
        except Exception as exc:
            print(f"[V2 injury_vacuum] Error for {player}: {exc}")
            vac_res = {
                "available": False, "score_delta": 0, "gate": "PASS", "flags": [],
                "has_fresh_pts_vacuum": False, "freeze_lock": False, "summary": "",
            }
    else:
        vac_res = {
            "available": False, "score_delta": 0, "gate": "PASS", "flags": [],
            "has_fresh_pts_vacuum": False, "freeze_lock": False, "summary": "",
        }

    p_stats = _lookup_with_aliases(nba_stats, player) if v2_sport == "nba" else None
    player_pos = vac_res.get("target_pos") or (p_stats.get("pos", "") if p_stats else "")
    player_rpg = vac_res.get("target_rpg")
    if player_rpg is None and p_stats:
        player_rpg = p_stats.get("reb")

    # --- MODULE 3: STAT-SPECIFIC MATCHUP, FIVE-OUT 3PA, REST/ALTITUDE, & NHL GOALIE ---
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
                player_pos=player_pos,
                player_rpg=player_rpg,
                spread_val=spread_val,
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

    # --- CROSS-MODULE & V2.9 DISPERSION RULES ---
    extra_delta = 0
    extra_downgrade = False
    extra_warnings: list[str] = []
    extra_short_warns: list[str] = []
    extra_pos_chips: list[str] = []

    if dispersion >= CONSENSUS_DISPERSION_MAX:
        extra_delta -= 8
        extra_warnings.append(f"Wide consensus dispersion ({dispersion * 100:.1f}% implied spread)")
        extra_short_warns.append(f"Wide Mkt {int(round(dispersion * 100))}%")
        if ev_pct < 8.0:
            extra_downgrade = True

    player_mpg = float(floor_res.get("l10_mpg") or vac_res.get("target_mpg") or 0.0)
    is_fav_player = bool(fav_abbr and p_team and p_team == fav_abbr)
    blowout_under_valid = is_blowout_spread and side == "under" and (is_fav_player or player_mpg >= 30.0)
    if blowout_under_valid:
        extra_delta += 6
        if spread_val is not None:
            extra_pos_chips.append(f"Blowout -{spread_val:g}")
    elif (
        v2_sport == "nba"
        and spread_val is not None
        and 7.5 <= spread_val < 10.0
        and is_fav_player
    ):
        if side == "over":
            extra_delta -= 4
            extra_warnings.append(f"Moderate blowout risk ({fav_abbr} -{spread_val:g} on Over)")
            extra_short_warns.append(f"Spread -{spread_val:g}")
        else:
            extra_delta += 3

    if v2_sport == "nba" and mkey == "player_threes" and side == "under":
        l10_pct = int(floor_res.get("l10_hit_pct", 0)) if floor_res.get("available") else 0
        has_pts_vac = bool(vac_res.get("has_fresh_pts_vacuum", False))
        clean_high_floor = (l10_pct >= 70) and (not has_pts_vac)
        if not (clean_high_floor or ev_pct >= 5.0):
            extra_delta -= 10
            extra_downgrade = True
            vac_note = " + teammate scoring vacuum" if has_pts_vac else ""
            extra_warnings.append(f"3PM Under variance (L10 {l10_pct}%{vac_note} · needs 5.0%+ EV)")
            extra_short_warns.append("3PM Var")

    # --- COMPOSITE 0-100 SCORE ---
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
        + extra_delta
        + int(floor_res.get("score_delta", 0))
        + int(vac_res.get("score_delta", 0))
        + int(matchup_res.get("score_delta", 0))
        + int(wx_res.get("score_delta", 0))
    )
    v2_score = max(0, min(100, raw_score))

    downgraded = extra_downgrade or any(
        r.get("gate") == "DOWNGRADE_YELLOW"
        for r in (floor_res, vac_res, matchup_res, wx_res)
    )

    if v2_score < MIN_V2_SCORE_NOTIFY:
        print(
            f"V2 LOW SCORE [{v2_score}/100]: Suppressed {player} {item['side_short']}{point:g} {item['market']} "
            f"(+{ev_pct}% EV | {floor_res.get('summary', '')} | {vac_res.get('summary', '')})"
        )
        return None

    # --- LOCKABILITY DETERMINATION (Timing Window + Pending Q/D Freeze) ---
    window_ok = bool(item.get("window_lockable", False))
    window_reason = item.get("window_reason", "")
    qd_frozen = bool(vac_res.get("freeze_lock", False))

    is_lockable = window_ok and (not qd_frozen)
    lock_mode = "LOCKABLE"
    lock_hold_reason = ""

    if not window_ok:
        lock_mode = "WATCHLIST"
        lock_hold_reason = window_reason
        if not WATCHLIST_ENABLED:
            print(f"V2 WATCHLIST OFF: Suppressed {player} ({window_reason})")
            return None
        if v2_score < WATCHLIST_MIN_SCORE or ev_pct < WATCHLIST_MIN_EV or downgraded:
            print(
                f"V2 EARLY SUPPRESSED [{window_reason}]: {player} {item['side_short']}{point:g} "
                f"(score {v2_score}, +{ev_pct}% EV)"
            )
            return None
    elif qd_frozen:
        lock_mode = "HOLD_QD"
        lock_hold_reason = "Pending Q/D (>1.5h out)"
        downgraded = True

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

    if not is_lockable:
        priority = min(priority, 3)

    # V2.9 Mute weak downgraded HOLDs on phone (still tracked in Paper CLV & state/last_scan.txt)
    mute_push = bool(
        downgraded
        and v2_score < MIN_HOLD_SCORE_NOTIFY
        and ev_pct < MIN_HOLD_EV_NOTIFY
    )

    veto_warnings: list[str] = list(extra_warnings)
    short_warns: list[str] = list(floor_res.get("warn_tags", [])) + list(extra_short_warns)
    pos_chips: list[str] = list(floor_res.get("pos_tags", [])) + list(extra_pos_chips)

    if floor_res.get("gate") == "DOWNGRADE_YELLOW":
        veto_warnings.extend(floor_res.get("reasons", []))

    for res in (vac_res, matchup_res, wx_res):
        r_flags = res.get("flags", [])
        if res.get("gate") == "DOWNGRADE_YELLOW":
            veto_warnings.extend(r_flags)
            short_warns.extend(_compact_flag(f) for f in r_flags)
        elif int(res.get("score_delta", 0)) < 0 and r_flags:
            short_warns.extend(_compact_flag(f) for f in r_flags[:1])
        elif int(res.get("score_delta", 0)) > 0 and r_flags:
            pos_chips.extend(_compact_flag(f) for f in r_flags[:2])

    if item.get("alt_book_chip"):
        pos_chips.append(item["alt_book_chip"])
    elif item["sharp_count"] >= 1:
        pos_chips.append("Sharp lag")

    context_bits: list[str] = []
    if blowout_under_valid and spread_val is not None:
        role_lbl = f"{fav_abbr} fav" if is_fav_player else "30m+ starter"
        context_bits.append(f"Blowout Script (-{spread_val:g} {role_lbl} · Under boost)")
    if vac_res.get("available") and vac_res.get("summary"):
        context_bits.append(vac_res["summary"])
    if matchup_res.get("available") and matchup_res.get("summary"):
        context_bits.append(matchup_res["summary"])
    if wx_res.get("available") and wx_res.get("summary"):
        context_bits.append(wx_res["summary"])

    matchup_tag = f"{away_abbr}@{home_abbr}" if (away_abbr and home_abbr) else f"{away_team}@{home_team}"

    compact_floor = floor_res.get("compact_floor", "") if floor_res.get("available") else ""
    if compact_floor and item.get("fta_val") is not None and len(compact_floor) <= 24:
        compact_floor += f" · {item['fta_val']:.1f} FTA"
    elif not compact_floor:
        compact_floor = f"Fair {fmt_am(item['fair_am'])} · {item['other_books']} books"

    item.update(
        {
            "v2_score": v2_score,
            "tier": tier,
            "bubble": bubble,
            "priority": priority,
            "downgraded": downgraded,
            "mute_push": mute_push,
            "is_lockable": is_lockable,
            "lock_mode": lock_mode,
            "lock_hold_reason": lock_hold_reason,
            "matchup_tag": matchup_tag,
            "compact_floor": compact_floor,
            "short_warns": short_warns,
            "pos_chips": pos_chips,
            "floor_line": floor_res.get("deep_detail", floor_res.get("summary", "")),
            "warning_line": " · ".join(veto_warnings),
            "context_line": " · ".join(context_bits),
            "bullets_used": corr_res.get("bullets_used", 0),
        }
    )
    return item


# ==============================================================================
# STATE, DEEP LOG, & OPTION-A NOTIFICATIONS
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


def write_last_scan_log(
    items: list[dict],
    stake: float,
    clv_summary: str,
    paper_clv_summary: str,
) -> None:
    """Persist full deep-stat breakdown (including muted HOLDs) to state/last_scan.txt."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    now_str = datetime.now(ET_TZ).strftime("%Y-%m-%d %H:%M:%S ET")
    out = [
        f"Scanner V2.9 Deep Log · {now_str}",
        f"Roll ${ACTIVE_BANKROLL:.2f} · Stake ${stake:.2f}",
        f"{clv_summary}",
        f"{paper_clv_summary}",
        "=" * 64,
    ]
    if not items:
        out.append("No verified edges cleared gates on this scan.")
    for it in items:
        mute_lbl = " [MUTED PUSH]" if it.get("mute_push") else ""
        out.append(
            f"{it['bubble']} [{it['v2_score']}/100 {it['lock_mode']}{mute_lbl}] {it['book']} · "
            f"{it['sport']} · {it['matchup_tag']} · {it['tip_short']}"
        )
        out.append(
            f"  Bet: {it['player']} {it['side_short']}{it['point']:g} {it['market']} @ {fmt_am(it['price'])} "
            f"| Fair {fmt_am(it['fair_am'])} (+{it['ev_pct']}% EV) | Pass < {fmt_am(it['pass_floor'])} "
            f"| Disp {it.get('dispersion', 0.0) * 100:.1f}%"
        )
        out.append(f"  Books: {it['tiebreaker']} | Why: {it['why']}")
        if it.get("floor_line"):
            out.append(f"  Deep Floor: {it['floor_line']}")
        if it.get("warning_line"):
            out.append(f"  Warnings: {it['warning_line']}")
        if it.get("context_line"):
            out.append(f"  Context: {it['context_line']}")
        out.append("-" * 64)
    LAST_SCAN_LOG_FILE.write_text("\n".join(out) + "\n", encoding="utf-8")


def build_lock_actions(item: dict) -> list[dict] | None:
    if not LOCK_SHORTCUT_URL or not item.get("is_lockable"):
        return None
    note = f"{item['side_short']}{item['point']:g} {item['market']} @ {fmt_am(item['price'])}"
    params = urlencode(
        {
            "sport": item["v2_sport"],
            "matchup": item["matchup_tag"],
            "player": item["player"],
            "note": note,
        },
        quote_via=quote,
    )
    return [
        {
            "action": "view",
            "label": "🔒 Lock Bet",
            "url": f"{LOCK_SHORTCUT_URL}?{params}",
        }
    ]


def send_ntfy(
    title: str,
    body: str,
    priority: int = 3,
    actions: list[dict] | None = None,
) -> None:
    payload: dict = {
        "topic": NTFY_TOPIC,
        "title": title,
        "message": body,
        "priority": priority,
    }
    if actions:
        payload["actions"] = actions
    resp = requests.post(
        "https://ntfy.sh",
        json=payload,
        timeout=15,
    )
    resp.raise_for_status()


def format_v2_notification(item: dict, stake: float) -> tuple[str, str]:
    """Option A: 4-Line Execution Ticket (<=36 chars per line, exception-only bottom line)."""
    short_book = "DK" if item["book"] == "DraftKings" else "FD"
    tip_compact = item["tip_short"].replace(" ET", "")
    lock_mode = item.get("lock_mode", "LOCKABLE")

    if lock_mode == "WATCHLIST":
        lead = f"👀 {item['v2_score']} WATCH"
    elif lock_mode == "HOLD_QD":
        lead = f"⏳ {item['v2_score']} Q/D"
    else:
        hold_tag = " HOLD" if item["downgraded"] else ""
        lead = f"{item['bubble']} {item['v2_score']}{hold_tag}"

    title = f"{lead} · {short_book} · {item['matchup_tag']} · {tip_compact}"

    lines = [
        f"{item['player']} {item['side_short']}{item['point']:g} {item['market']} @ {fmt_am(item['price'])}",
        f"+{item['ev_pct']}% EV · Pass {fmt_am(item['pass_floor'])} · ${stake:.2f}",
        item["compact_floor"],
    ]

    if item.get("lock_hold_reason"):
        lines.append(f"⏱️ {item['lock_hold_reason']}")

    if item.get("short_warns"):
        warn_line = _join_chips(item["short_warns"], "⚠️ ", max_len=36)
        if warn_line:
            lines.append(warn_line)
    elif item.get("pos_chips"):
        pos_line = _join_chips(item["pos_chips"], "+ ", max_len=36)
        if pos_line:
            lines.append(pos_line)

    return title, "\n".join(lines)


# ==============================================================================
# PROPLINE FETCH & STAGE 1 EDGE SCANNER (WITH V2.9 CROSS-BOOK SANITY GATE)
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


def get_consensus_spread(bookmakers: list[dict], v2_sport: str) -> tuple[float | None, str]:
    spreads: list[float] = []
    fav_votes: dict[str, int] = {}

    for bm in bookmakers:
        for mkt in bm.get("markets", []):
            if mkt.get("key") != "spreads":
                continue
            found_book_spread = False
            for out in mkt.get("outcomes", []):
                pt = out.get("point")
                if pt is None:
                    continue
                pt_f = float(pt)
                if not found_book_spread:
                    spreads.append(abs(pt_f))
                    found_book_spread = True
                if pt_f < 0:
                    fav_code = canonical_team(out.get("name", ""), v2_sport)
                    if fav_code:
                        fav_votes[fav_code] = fav_votes.get(fav_code, 0) + 1

    if not spreads:
        return None, ""
    spreads.sort()
    fav_abbr = max(fav_votes, key=fav_votes.get) if fav_votes else ""
    return spreads[len(spreads) // 2], fav_abbr


def scan_sport(
    sport_key: str,
    cfg: dict,
    nba_stats_ok: bool,
    nba_stats: dict,
    engines: dict,
    resolver: PlayerTeamResolver,
    wd_state: dict,
    clv_log: dict,
    paper_clv_log: dict,
) -> tuple[list[dict], bool, bool]:
    events = fetch_sport_odds(sport_key, cfg["markets"])
    if not events:
        return [], False, False

    v2_sport = cfg["v2_sport"]
    inj_ok, inj_by_player, inj_by_team = fetch_espn_injuries(sport_key)
    card_entries = engines["correlation"].card.get("entries", [])
    now_utc = datetime.now(timezone.utc)
    now_et = now_utc.astimezone(ET_TZ)
    today_et_iso = now_et.date().isoformat()
    max_utc = now_utc + timedelta(hours=MAX_HOURS_AHEAD)
    stage1_candidates = []
    clv_dirty = False
    paper_dirty = False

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

        spread_val, fav_abbr = get_consensus_spread(bookmakers, v2_sport)
        is_blowout_spread = (
            cfg["max_spread"] is not None
            and spread_val is not None
            and spread_val >= cfg["max_spread"]
        )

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
                    liq = out.get("liquidity")
                    if liq is not None:
                        try:
                            if float(liq) < MIN_EXCHANGE_LIQUIDITY_USD:
                                continue
                        except (ValueError, TypeError):
                            pass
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
        away_abbr = canonical_team(away_team, v2_sport)
        home_abbr = canonical_team(home_team, v2_sport)
        matchup_tag = f"{away_abbr}@{home_abbr}" if (away_abbr and home_abbr) else f"{away_team}@{home_team}"
        et_dt = commence_dt.astimezone(ET_TZ)
        game_date = et_dt.date().isoformat()
        minutes_to_tip = (commence_dt - now_utc).total_seconds() / 60.0
        hours_to_tip = round(minutes_to_tip / 60.0, 2)
        tip_short = (
            et_dt.strftime("%I:%M%p").lstrip("0").lower().replace("pm", "p").replace("am", "a")
            + " ET"
        )
        compact_outs = format_compact_outs(away_team, home_team, inj_by_team) if inj_ok else ""

        # --- ACTIVE-TICKET WATCHDOG, LOCKED CLV, & PAPER CLV CLOSING CAPTURE ---
        try:
            updated = check_watchdog_for_event(
                v2_sport=v2_sport,
                sport_label=cfg["label"],
                away_abbr=away_abbr,
                home_abbr=home_abbr,
                game_date=game_date,
                tip_short=tip_short,
                commence_dt=commence_dt,
                now_utc=now_utc,
                grouped=grouped,
                inj_ok=inj_ok,
                inj_by_player=inj_by_player,
                card_entries=card_entries,
                wd_state=wd_state,
                clv_log=clv_log,
            )
            clv_dirty = clv_dirty or updated
        except Exception as exc:
            print(f"[Watchdog] Error on {matchup_tag}: {exc}")

        try:
            p_upd = update_paper_clv_for_event(
                event_id=event_id,
                v2_sport=v2_sport,
                matchup_tag=matchup_tag,
                game_date=game_date,
                commence_dt=commence_dt,
                now_utc=now_utc,
                grouped=grouped,
                paper_log=paper_clv_log,
            )
            paper_dirty = paper_dirty or p_upd
        except Exception as exc:
            print(f"[Paper CLV] Close capture error on {matchup_tag}: {exc}")

        # V2.9 Pre-Tip Cutoff: never fire fresh alerts inside 10m of tip/kickoff
        if minutes_to_tip < MIN_MINUTES_TO_TIP_ALERT:
            continue

        if game_date != today_et_iso and not ALLOW_TOMORROW_ALERTS:
            continue

        window_lockable, window_reason = evaluate_lock_window(v2_sport, now_et, et_dt, hours_to_tip)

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

            p_inj = _lookup_with_aliases(inj_by_player, player) if inj_ok else None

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

                other_probs = [p for p, _ in other_pairs]
                dispersion = round(max(other_probs) - min(other_probs), 4)

                sharp_count = sum(
                    1 for bkey in novig_by_book if bkey != target_book and bkey in SHARP_BOOKS
                )
                fair_over = weighted_median(other_pairs)
                fair_probs = {"over": fair_over, "under": 1.0 - fair_over}
                other_pa_book = "fanduel" if target_book == "draftkings" else "draftkings"

                for side in ("over", "under"):
                    if is_blowout_spread and side == "over":
                        continue

                    price = books_map[target_book].get(side)
                    if price is None or not (MIN_ODDS <= price <= MAX_ODDS):
                        continue

                    early_exit = (
                        target_book == "draftkings"
                        and sport_key == "basketball_nba"
                        and side == "over"
                    )
                    fair_p = fair_probs[side]
                    dec = american_to_decimal(price)
                    ev_pct = (fair_p * dec - 1.0) * 100.0
                    min_ev = MIN_EV_DK_NBA if early_exit else MIN_EV_DEFAULT
                    if ev_pct < min_ev:
                        continue

                    # --- V2.9 GATE 0: CROSS-BOOK SANITY CHECK (FIXES BOUTTE & CLAXTON) ---
                    other_side_price = (books_map.get(other_pa_book) or {}).get(side)
                    if other_side_price is not None:
                        other_dec = american_to_decimal(other_side_price)
                        if other_dec > dec:
                            imp_gap = american_to_implied(price) - american_to_implied(other_side_price)
                            if not (early_exit and imp_gap <= DK_EE_IMPLIED_ALLOWANCE):
                                print(
                                    f"BLOCKED [Inferior PA Price]: {player} {side} {point:g} {mkey} "
                                    f"({target_book} {fmt_am(price)} worse than {other_pa_book} {fmt_am(other_side_price)})"
                                )
                                continue

                    if other_pa_book in novig_by_book:
                        other_over_p = novig_by_book[other_pa_book]
                        other_fair_side = other_over_p if side == "over" else (1.0 - other_over_p)
                        other_ev = (other_fair_side * dec - 1.0) * 100.0
                        if other_ev <= CROSS_BOOK_CONTRADICTION_EV:
                            print(
                                f"BLOCKED [Cross-Book Contradiction]: {player} {side} {point:g} {mkey} "
                                f"({target_book} {fmt_am(price)} is {other_ev:+.1f}% EV vs {other_pa_book} fair "
                                f"{fmt_am(prob_to_american(other_fair_side))})"
                            )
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
                    fta_val = None
                    if sport_key == "basketball_nba" and mkey == "player_points" and side == "over":
                        p_stats = _lookup_with_aliases(nba_stats, player) if nba_stats_ok else None
                        if p_stats is None:
                            ftr_tag = "⚠️ FTr?"
                        else:
                            fta = p_stats["fta"]
                            fta_val = fta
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
                    alt_chip, tiebreaker = build_alt_book_chip(
                        target_book, sport_key, side, price, books_map, early_exit
                    )

                    stage1_candidates.append(
                        {
                            "dedupe_key": f"{event_id}|{mkey}|{player}|{point}|{side}|{target_book}",
                            "event_id": event_id,
                            "sport": cfg["label"],
                            "v2_sport": v2_sport,
                            "mkey": mkey,
                            "side": side,
                            "away_team": away_team,
                            "home_team": home_team,
                            "away_abbr": away_abbr,
                            "home_abbr": home_abbr,
                            "spread_val": spread_val,
                            "fav_abbr": fav_abbr,
                            "is_blowout_spread": is_blowout_spread,
                            "game_date": game_date,
                            "commence_raw": commence_raw,
                            "hours_to_tip": hours_to_tip,
                            "window_lockable": window_lockable,
                            "window_reason": window_reason,
                            "tip_short": tip_short,
                            "book": "DraftKings" if target_book == "draftkings" else "FanDuel",
                            "player": player,
                            "market": MARKET_LABELS.get(mkey, mkey),
                            "side_short": "O" if side == "over" else "U",
                            "point": point,
                            "price": price,
                            "fair_p": round(fair_p, 4),
                            "fair_am": prob_to_american(fair_p),
                            "dispersion": dispersion,
                            "pass_floor": pass_floor,
                            "alt_book_chip": alt_chip,
                            "tiebreaker": tiebreaker,
                            "fta_val": fta_val,
                            "ev_pct": round(ev_pct, 1),
                            "sharp_count": sharp_count,
                            "other_books": len(other_pairs),
                            "early_exit": early_exit,
                            "why": " · ".join(why_parts),
                        }
                    )

    verified_alerts = []
    for cand in stage1_candidates:
        enriched = compute_v2_verdict(cand, engines, resolver, inj_by_player, nba_stats)
        if enriched is not None:
            verified_alerts.append(enriched)

    return verified_alerts, clv_dirty, paper_dirty


def main() -> None:
    if not NTFY_TOPIC:
        print("Missing NTFY_TOPIC secret.")
        sys.exit(1)

    stake = suggested_flat_stake(ACTIVE_BANKROLL)

    engines = {
        "gamelogs": GameLogEngine(),
        "vacuum": InjuryVacuumEngine(),
        "matchup": MatchupRestEngine(),
        "weather": WeatherGateEngine(),
        "correlation": CorrelationLockEngine(),
    }
    resolver = PlayerTeamResolver(engines["vacuum"])
    wd_state = load_watchdog_state()
    clv_log = load_clv_log()
    paper_clv_log = load_paper_clv_log()

    try:
        if TEST_PING:
            nba_inj_ok, nba_inj, _ = fetch_espn_injuries("basketball_nba")
            nfl_inj_ok, nfl_inj, _ = fetch_espn_injuries("football_nfl")
            stats_ok, nba_stats = load_nba_ftr_stats()
            today_et = datetime.now(ET_TZ).date()
            today_iso = today_et.isoformat()
            card_entries = [
                e for e in engines["correlation"].card.get("entries", [])
                if str(e.get("date", ""))[:10] == today_iso
            ]
            max_b = int(engines["correlation"].card.get("max_bullets_per_day", 3))
            card_players = ", ".join(
                short_player_name(e.get("player") or e.get("matchup") or "?")
                for e in card_entries
            )
            card_list_str = f" [{card_players}]" if card_players else ""
            engines["vacuum"]._ensure_team_profiles()
            engines["vacuum"]._ensure_nfl_team_profiles()
            engines["vacuum"].fetch_live_injuries(force=True)
            nba_ranks = engines["matchup"]._ensure_nba_team_ranks()
            nhl_stats = engines["matchup"]._ensure_nhl_team_stats(today_et)
            nv_players = engines["gamelogs"]._ensure_nflverse_data()
            stat_def_ready = sum(1 for t in nba_ranks.values() if t.get("opp_reb_rank"))
            three_pa_ready = sum(1 for t in nba_ranks.values() if t.get("team_3pa_rank"))
            lock_btn_status = "ON" if LOCK_SHORTCUT_URL else "OFF"
            clv_summary = summarize_clv_telemetry(clv_log)
            paper_summary = summarize_paper_clv(paper_clv_log)

            send_ntfy(
                title="🟢 Scanner V2.9 Test OK",
                body=(
                    f"Roll ${ACTIVE_BANKROLL:.2f} · Stake ${stake:.2f} · UI Opt-A\n"
                    f"Card ({today_iso}): {len(card_entries)}/{max_b}{card_list_str}\n"
                    f"V2.9: XBook · AntiDrift · Hold>=68 · G+Y CLV · Lock {lock_btn_status}\n"
                    f"{clv_summary}\n"
                    f"{paper_summary}\n"
                    f"Feeds: nflverse {len(nv_players)}p · NBA FTr {len(nba_stats)}\n"
                    f"Inj: NBA {'OK' if nba_inj_ok else 'FAIL'} ({len(nba_inj)}) · NFL {'OK' if nfl_inj_ok else 'FAIL'} ({len(nfl_inj)})\n"
                    f"Matchups: NBA {stat_def_ready}/30 · 3PA {three_pa_ready}/30 · NHL {len(nhl_stats)}t"
                ),
                priority=4,
            )
            print("V2.9 test notification sent successfully.")
            return

        if not ALERTS_ENABLED and not FORCE_RUN:
            print("ALERTS_ENABLED is false. Skipping scan.")
            return

        now_et = datetime.now(ET_TZ)
        if not FORCE_RUN and not (ACTIVE_START_HOUR_ET <= now_et.hour < ACTIVE_END_HOUR_ET):
            print(f"Quiet hours ({now_et.strftime('%I:%M %p ET')}). Skipping scan.")
            return

        if not PROPLINE_API_KEY:
            print("Missing PROPLINE_API_KEY secret.")
            sys.exit(1)

        state = load_state()
        nba_stats_ok, nba_stats = load_nba_ftr_stats()
        candidates = []
        clv_dirty = False
        paper_dirty = False

        for sport_key, cfg in SPORTS_CONFIG.items():
            try:
                sport_cands, sport_clv, sport_paper = scan_sport(
                    sport_key,
                    cfg,
                    nba_stats_ok,
                    nba_stats,
                    engines,
                    resolver,
                    wd_state,
                    clv_log,
                    paper_clv_log,
                )
                candidates.extend(sport_cands)
                clv_dirty = clv_dirty or sport_clv
                paper_dirty = paper_dirty or sport_paper
            except Exception as exc:
                print(f"[{sport_key}] Error: {exc}")

        # Auto-log all verified GREEN and YELLOW alerts (incl. muted HOLDs) for Paper CLV A/B tracking
        if record_paper_green_alerts(candidates, paper_clv_log):
            paper_dirty = True

        clv_summary = summarize_clv_telemetry(clv_log)
        paper_summary = summarize_paper_clv(paper_clv_log)

        now_ts = time.time()
        fresh = []
        for item in candidates:
            if item.get("mute_push"):
                print(
                    f"MUTED [HOLD Noise]: {item['player']} {item['side_short']}{item['point']:g} "
                    f"{item['market']} (score {item['v2_score']}, +{item['ev_pct']}% EV)"
                )
                continue

            prev = state.get(item["dedupe_key"])
            if prev and (now_ts - prev["ts"] < DEDUPE_HOURS * 3600):
                prev_rank = TIER_RANK.get(prev.get("tier", "ORANGE"), 1)
                curr_rank = TIER_RANK.get(item["tier"], 1)
                prev_fair_p = prev.get("fair_p")
                fair_improved = (prev_fair_p is None) or (item["fair_p"] >= float(prev_fair_p) + 0.005)
                ev_jumped = (item["ev_pct"] >= prev["ev"] + 1.5) and fair_improved
                tier_upgraded = curr_rank > prev_rank
                unlocked_now = (not prev.get("lockable", True)) and bool(item.get("is_lockable"))
                if not (ev_jumped or tier_upgraded or unlocked_now):
                    if item["ev_pct"] >= prev["ev"] + 1.5 and not fair_improved:
                        print(
                            f"SUPPRESSED [Reverse-Drift Re-Alert]: {item['player']} {item['side_short']}{item['point']:g} "
                            f"(price {fmt_am(prev.get('price', item['price']))}->{fmt_am(item['price'])}, "
                            f"fair_p {prev_fair_p}->{item['fair_p']})"
                        )
                    continue
            fresh.append(item)

        fresh.sort(
            key=lambda x: (
                1 if x.get("is_lockable") else 0,
                TIER_RANK.get(x["tier"], 0),
                x["v2_score"],
                x["ev_pct"],
            ),
            reverse=True,
        )
        to_send = fresh[:MAX_ALERTS_PER_RUN]

        log_items = to_send if to_send else sorted(
            candidates, key=lambda x: (x["v2_score"], x["ev_pct"]), reverse=True
        )[:12]
        write_last_scan_log(log_items, stake, clv_summary, paper_summary)
        print(f"V2.9 verified {len(candidates)} edges | {len(to_send)} new alerts to send.")
        print(f"[Telemetry] {clv_summary} | {paper_summary}")

        for item in to_send:
            title, body = format_v2_notification(item, stake)
            send_ntfy(
                title=title,
                body=body,
                priority=item["priority"],
                actions=build_lock_actions(item),
            )
            state[item["dedupe_key"]] = {
                "ts": now_ts,
                "ev": item["ev_pct"],
                "fair_p": item["fair_p"],
                "price": item["price"],
                "tier": item["tier"],
                "score": item["v2_score"],
                "lockable": bool(item.get("is_lockable")),
            }

        save_state(state)
        save_watchdog_state(wd_state)
        if clv_dirty:
            save_clv_log(clv_log)
        if paper_dirty:
            save_paper_clv_log(paper_clv_log)

    finally:
        engines["gamelogs"].save_caches()
        engines["vacuum"].save_caches()
        engines["matchup"].save_caches()
        engines["weather"].save_caches()
        resolver.save_caches()


if __name__ == "__main__":
    main()
