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

# ==============================================================================
# CONFIGURATION (Controlled via GitHub Secrets & Variables)
# ==============================================================================
PROPLINE_API_KEY = os.environ.get("PROPLINE_API_KEY", "").strip()
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "").strip()
ALERTS_ENABLED = os.environ.get("ALERTS_ENABLED", "true").strip().lower() != "false"
ACTIVE_BANKROLL = float(os.environ.get("ACTIVE_BANKROLL") or "13.99")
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
DEDUPE_HOURS = 12             # Suppress repeat alerts for 12h unless EV jumps +1.5%
MAX_ALERTS_PER_RUN = 5        # Prevent phone spam on big news drops
NBA_STATS_TTL_HOURS = 12      # Refresh ESPN NBA FTA/FTr cache every 12 hours

STATE_DIR = Path("state")
STATE_FILE = STATE_DIR / "sent_alerts.json"
NBA_STATS_CACHE = STATE_DIR / "nba_stats_cache.json"

BASE_URL = "https://api.prop-line.com/v1"
ESPN_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; CompoundingScanner/1.0)"}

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
# ODDS, BUBBLE GRADIENT & SIZING MATH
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


def ev_bubble(ev_pct: float) -> tuple[str, int]:
    """Orange -> Yellow -> Green gradient by edge size + ntfy priority."""
    if ev_pct >= 5.0:
        return "🟢", 4  # High priority A+ edge
    if ev_pct >= 3.5:
        return "🟡", 3  # Strong edge
    return "🟠", 3      # Playable edge (2.0% - 3.4%)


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
    """Short OUT-only summary (max 2 players per team) for the compact Why line."""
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
# PROPLINE FETCH & EDGE SCANNER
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


def scan_sport(sport_key: str, cfg: dict, nba_stats_ok: bool, nba_stats: dict) -> list[dict]:
    events = fetch_sport_odds(sport_key, cfg["markets"])
    if not events:
        return []

    inj_ok, inj_by_player, inj_by_team = fetch_espn_injuries(sport_key)
    now_utc = datetime.now(timezone.utc)
    max_utc = now_utc + timedelta(hours=MAX_HOURS_AHEAD)
    alerts = []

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

                    # --- BUILD COMPACT 1-LINE "WHY" SUMMARY ---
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
                    alerts.append(
                        {
                            "dedupe_key": f"{event_id}|{mkey}|{player}|{point}|{side}|{target_book}",
                            "sport": cfg["label"],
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
                            "why": " · ".join(why_parts),
                        }
                    )

    return alerts


def main() -> None:
    if not NTFY_TOPIC:
        print("Missing NTFY_TOPIC secret.")
        sys.exit(1)

    stake = suggested_flat_stake(ACTIVE_BANKROLL)

    if TEST_PING:
        nba_inj_ok, nba_inj, _ = fetch_espn_injuries("basketball_nba")
        nfl_inj_ok, nfl_inj, _ = fetch_espn_injuries("football_nfl")
        stats_ok, nba_stats = load_nba_ftr_stats()
        send_ntfy(
            title="🟢 Compounding Test OK",
            body=(
                f"Roll ${ACTIVE_BANKROLL:.2f} · Stake ${stake:.2f} · Alerts {ALERTS_ENABLED}\n"
                f"Inj: NBA {'OK' if nba_inj_ok else 'FAIL'} ({len(nba_inj)}) · "
                f"NFL {'OK' if nfl_inj_ok else 'FAIL'} ({len(nfl_inj)})\n"
                f"NBA FTr: {'OK' if stats_ok else 'FAIL'} ({len(nba_stats)} players)"
            ),
            priority=3,
        )
        print("Test notification sent successfully.")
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
            candidates.extend(scan_sport(sport_key, cfg, nba_stats_ok, nba_stats))
        except Exception as exc:
            print(f"[{sport_key}] Error: {exc}")

    now_ts = time.time()
    fresh = []
    for item in candidates:
        prev = state.get(item["dedupe_key"])
        if prev and (now_ts - prev["ts"] < DEDUPE_HOURS * 3600):
            if item["ev_pct"] < prev["ev"] + 1.5:
                continue
        fresh.append(item)

    fresh.sort(key=lambda x: x["ev_pct"], reverse=True)
    to_send = fresh[:MAX_ALERTS_PER_RUN]

    print(f"Found {len(candidates)} clean edges | {len(to_send)} new alerts to send.")

    for item in to_send:
        bubble, prio = ev_bubble(item["ev_pct"])
        title = f"{bubble} {item['book']} · {item['sport']} · {item['tip_short']}"
        body = (
            f"{item['player']} {item['side_short']}{item['point']:g} {item['market']} @ {fmt_am(item['price'])}\n"
            f"Fair {fmt_am(item['fair_am'])} (+{item['ev_pct']}% EV) · Floor {fmt_am(item['pass_floor'])} · ${stake:.2f}\n"
            f"Why: {item['why']}"
        )
        send_ntfy(title=title, body=body, priority=prio)
        state[item["dedupe_key"]] = {"ts": now_ts, "ev": item["ev_pct"]}

    save_state(state)


if __name__ == "__main__":
    main()
