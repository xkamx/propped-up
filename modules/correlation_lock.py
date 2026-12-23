"""
modules/correlation_lock.py
Module 5 of Scanner V2: Active-Card Correlation Lock & Daily Bullet Cap
Prevents correlated same-game pings and enforces max bullets per slate date.
Also provides a zero-dependency CLI used by .github/workflows/lock_bet.yml.
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

ACTIVE_CARD_PATH = Path(os.getenv("ACTIVE_CARD_PATH", "active_card.json"))

try:
    ET_TZ = ZoneInfo("America/New_York")
except Exception:
    ET_TZ = timezone(timedelta(hours=-5))

NBA_ALIASES: Dict[str, str] = {
    "ATL": "ATL", "ATLANTA": "ATL", "HAWKS": "ATL",
    "BOS": "BOS", "BOSTON": "BOS", "CELTICS": "BOS",
    "BKN": "BKN", "BRK": "BKN", "BROOKLYN": "BKN", "NETS": "BKN",
    "CHA": "CHA", "CHO": "CHA", "CHARLOTTE": "CHA", "HORNETS": "CHA",
    "CHI": "CHI", "CHICAGO": "CHI", "BULLS": "CHI",
    "CLE": "CLE", "CLEVELAND": "CLE", "CAVALIERS": "CLE", "CAVS": "CLE",
    "DAL": "DAL", "DALLAS": "DAL", "MAVERICKS": "DAL", "MAVS": "DAL",
    "DEN": "DEN", "DENVER": "DEN", "NUGGETS": "DEN",
    "DET": "DET", "DETROIT": "DET", "PISTONS": "DET",
    "GS": "GSW", "GSW": "GSW", "GOLDEN STATE": "GSW", "WARRIORS": "GSW",
    "HOU": "HOU", "HOUSTON": "HOU", "ROCKETS": "HOU",
    "IND": "IND", "INDIANA": "IND", "PACERS": "IND",
    "LAC": "LAC", "CLIPPERS": "LAC", "LA CLIPPERS": "LAC",
    "LAL": "LAL", "LAKERS": "LAL", "LA LAKERS": "LAL",
    "MEM": "MEM", "MEMPHIS": "MEM", "GRIZZLIES": "MEM",
    "MIA": "MIA", "MIAMI": "MIA", "HEAT": "MIA",
    "MIL": "MIL", "MILWAUKEE": "MIL", "BUCKS": "MIL",
    "MIN": "MIN", "MINNESOTA": "MIN", "TIMBERWOLVES": "MIN", "WOLVES": "MIN",
    "NO": "NOP", "NOP": "NOP", "NEW ORLEANS": "NOP", "PELICANS": "NOP",
    "NY": "NYK", "NYK": "NYK", "NEW YORK": "NYK", "KNICKS": "NYK",
    "OKC": "OKC", "OKLAHOMA CITY": "OKC", "THUNDER": "OKC",
    "ORL": "ORL", "ORLANDO": "ORL", "MAGIC": "ORL",
    "PHI": "PHI", "PHILADELPHIA": "PHI", "76ERS": "PHI", "SIXERS": "PHI",
    "PHX": "PHX", "PHO": "PHX", "PHOENIX": "PHX", "SUNS": "PHX",
    "POR": "POR", "PORTLAND": "POR", "TRAIL BLAZERS": "POR", "BLAZERS": "POR",
    "SAC": "SAC", "SACRAMENTO": "SAC", "KINGS": "SAC",
    "SA": "SAS", "SAS": "SAS", "SAN ANTONIO": "SAS", "SPURS": "SAS",
    "TOR": "TOR", "TORONTO": "TOR", "RAPTORS": "TOR",
    "UTA": "UTA", "UTAH": "UTA", "JAZZ": "UTA",
    "WAS": "WAS", "WSH": "WAS", "WASHINGTON": "WAS", "WIZARDS": "WAS",
}

NHL_ALIASES: Dict[str, str] = {
    "ANA": "ANA", "DUCKS": "ANA", "BOS": "BOS", "BRUINS": "BOS",
    "BUF": "BUF", "SABRES": "BUF", "CGY": "CGY", "FLAMES": "CGY",
    "CAR": "CAR", "HURRICANES": "CAR", "CHI": "CHI", "BLACKHAWKS": "CHI",
    "COL": "COL", "AVALANCHE": "COL", "CBJ": "CBJ", "BLUE JACKETS": "CBJ",
    "DAL": "DAL", "STARS": "DAL", "DET": "DET", "RED WINGS": "DET",
    "EDM": "EDM", "OILERS": "EDM", "FLA": "FLA", "PANTHERS": "FLA",
    "LA": "LAK", "LAK": "LAK", "KINGS": "LAK", "MIN": "MIN", "WILD": "MIN",
    "MTL": "MTL", "CANADIENS": "MTL", "NSH": "NSH", "PREDATORS": "NSH",
    "NJ": "NJD", "NJD": "NJD", "DEVILS": "NJD", "NYI": "NYI", "ISLANDERS": "NYI",
    "NYR": "NYR", "RANGERS": "NYR", "OTT": "OTT", "SENATORS": "OTT",
    "PHI": "PHI", "FLYERS": "PHI", "PIT": "PIT", "PENGUINS": "PIT",
    "SJ": "SJS", "SJS": "SJS", "SHARKS": "SJS", "SEA": "SEA", "KRAKEN": "SEA",
    "STL": "STL", "BLUES": "STL", "TB": "TBL", "TBL": "TBL", "LIGHTNING": "TBL",
    "TOR": "TOR", "MAPLE LEAFS": "TOR", "UTA": "UTA", "MAMMOTH": "UTA",
    "VAN": "VAN", "CANUCKS": "VAN", "VGK": "VGK", "GOLDEN KNIGHTS": "VGK",
    "WSH": "WSH", "WAS": "WSH", "CAPITALS": "WSH", "WPG": "WPG", "JETS": "WPG",
}

NFL_ALIASES: Dict[str, str] = {
    "ARI": "ARI", "CARDINALS": "ARI", "ATL": "ATL", "FALCONS": "ATL",
    "BAL": "BAL", "RAVENS": "BAL", "BUF": "BUF", "BILLS": "BUF",
    "CAR": "CAR", "PANTHERS": "CAR", "CHI": "CHI", "BEARS": "CHI",
    "CIN": "CIN", "BENGALS": "CIN", "CLE": "CLE", "BROWNS": "CLE",
    "DAL": "DAL", "COWBOYS": "DAL", "DEN": "DEN", "BRONCOS": "DEN",
    "DET": "DET", "LIONS": "DET", "GB": "GB", "GNB": "GB", "PACKERS": "GB",
    "HOU": "HOU", "TEXANS": "HOU", "IND": "IND", "COLTS": "IND",
    "JAX": "JAX", "JAC": "JAX", "JAGUARS": "JAX", "KC": "KC", "KAN": "KC", "CHIEFS": "KC",
    "LV": "LV", "LVR": "LV", "RAIDERS": "LV", "LAC": "LAC", "CHARGERS": "LAC",
    "LAR": "LAR", "RAMS": "LAR", "MIA": "MIA", "DOLPHINS": "MIA",
    "MIN": "MIN", "VIKINGS": "MIN", "NE": "NE", "NWE": "NE", "PATRIOTS": "NE",
    "NO": "NO", "NOR": "NO", "SAINTS": "NO", "NYG": "NYG", "GIANTS": "NYG",
    "NYJ": "NYJ", "JETS": "NYJ", "PHI": "PHI", "EAGLES": "PHI",
    "PIT": "PIT", "STEELERS": "PIT", "SF": "SF", "SFO": "SF", "49ERS": "SF",
    "SEA": "SEA", "SEAHAWKS": "SEA", "TB": "TB", "TAM": "TB", "BUCCANEERS": "TB",
    "TEN": "TEN", "TITANS": "TEN", "WAS": "WAS", "WSH": "WAS", "COMMANDERS": "WAS",
}


def normalize_name(name: str) -> str:
    nfkd = unicodedata.normalize("NFKD", name or "")
    ascii_str = "".join(c for c in nfkd if not unicodedata.combining(c))
    cleaned = re.sub(r"[^a-z0-9\s]", "", ascii_str.lower()).strip()
    cleaned = re.sub(r"\b(jr|sr|ii|iii|iv)\b", "", cleaned).strip()
    return re.sub(r"\s+", " ", cleaned)


def normalize_team_for_sport(team_raw: str, sport: str) -> str:
    if not team_raw:
        return ""
    key = re.sub(r"[^A-Z0-9\s]", "", str(team_raw).upper()).strip()
    s = (sport or "").lower().strip()
    if s == "nba":
        return NBA_ALIASES.get(key, key)
    if s == "nhl":
        return NHL_ALIASES.get(key, key)
    if s == "nfl":
        return NFL_ALIASES.get(key, key)
    return key


def parse_matchup_teams(matchup: str, sport: str) -> List[str]:
    """Parse 'CHA@ORL', 'CHA vs ORL', 'Magic', etc. into normalized team codes."""
    if not matchup:
        return []
    parts = re.split(r"\s*(?:@|vs\.?|v\.?|/|,|-)\s*", matchup.strip(), flags=re.IGNORECASE)
    teams: List[str] = []
    for p in parts:
        norm = normalize_team_for_sport(p, sport)
        if norm and norm not in teams:
            teams.append(norm)
    return teams


def resolve_slate_date(raw_date: Optional[str] = None) -> str:
    """Resolve '', 'today', 'tomorrow', or ISO date into 'YYYY-MM-DD' (ET)."""
    today_et = datetime.now(ET_TZ).date()
    if not raw_date:
        return today_et.isoformat()
    s = str(raw_date).strip().lower()
    if s in ("", "today"):
        return today_et.isoformat()
    if s == "tomorrow":
        return (today_et + timedelta(days=1)).isoformat()
    try:
        return date.fromisoformat(s[:10]).isoformat()
    except ValueError:
        return today_et.isoformat()


def load_active_card(path: Path = ACTIVE_CARD_PATH) -> Dict[str, Any]:
    default = {"max_bullets_per_day": 3, "enforce_daily_cap": True, "entries": []}
    if not path.exists():
        return default
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return default
        data.setdefault("max_bullets_per_day", 3)
        data.setdefault("enforce_daily_cap", True)
        data.setdefault("entries", [])
        return data
    except (json.JSONDecodeError, OSError):
        return default


def save_active_card(data: Dict[str, Any], path: Path = ACTIVE_CARD_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


class CorrelationLockEngine:
    """Checks active_card.json to block same-game correlation and daily cap breaches."""

    def __init__(self, card_path: Path = ACTIVE_CARD_PATH) -> None:
        self.card_path = card_path
        self.card = load_active_card(card_path)

    def reload(self) -> None:
        self.card = load_active_card(self.card_path)

    def evaluate_correlation(
        self,
        sport: str,
        team: str,
        opponent: str,
        player_name: str = "",
        game_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        sport_l = (sport or "").lower().strip()
        target_date = resolve_slate_date(game_date)
        max_bullets = int(self.card.get("max_bullets_per_day", 3))
        enforce_cap = bool(self.card.get("enforce_daily_cap", True))

        entries = [
            e for e in self.card.get("entries", [])
            if str(e.get("date", ""))[:10] == target_date
        ]
        bullets_used = len(entries)
        bullets_left = max(0, max_bullets - bullets_used)

        cand_teams = {
            t for t in (
                normalize_team_for_sport(team, sport_l),
                normalize_team_for_sport(opponent, sport_l),
            ) if t
        }
        cand_player = normalize_name(player_name)

        # 1. Check same-game / same-team or same-player correlation first
        for entry in entries:
            e_sport = str(entry.get("sport", "")).lower().strip()
            e_player = normalize_name(entry.get("player", ""))
            e_teams = {
                normalize_team_for_sport(t, e_sport)
                for t in entry.get("teams", [])
                if t
            }
            if not e_teams and entry.get("matchup"):
                e_teams = set(parse_matchup_teams(entry["matchup"], e_sport))

            if cand_player and e_player and cand_player == e_player:
                return {
                    "available": True,
                    "score_delta": -100,
                    "gate": "HARD_VETO",
                    "bullets_used": bullets_used,
                    "bullets_left": bullets_left,
                    "flags": [f"Already bet {entry.get('player')} on {target_date}"],
                    "summary": f"🔒 LOCKED: Duplicate player ({entry.get('player')})",
                }

            if e_sport == sport_l and cand_teams and (cand_teams & e_teams):
                matchup_lbl = entry.get("matchup") or "/".join(sorted(e_teams))
                who = f" ({entry['player']})" if entry.get("player") else ""
                return {
                    "available": True,
                    "score_delta": -100,
                    "gate": "HARD_VETO",
                    "bullets_used": bullets_used,
                    "bullets_left": bullets_left,
                    "flags": [f"Correlated game locked: {matchup_lbl}{who}"],
                    "summary": f"🔒 CORRELATION VETO: Already active on {matchup_lbl}{who}",
                }

        # 2. Check daily 3-bullet cap for this slate date
        if enforce_cap and bullets_used >= max_bullets:
            return {
                "available": True,
                "score_delta": -100,
                "gate": "HARD_VETO",
                "bullets_used": bullets_used,
                "bullets_left": 0,
                "flags": [f"Daily cap full ({bullets_used}/{max_bullets} for {target_date})"],
                "summary": f"🔒 CAP FULL: {bullets_used}/{max_bullets} bullets locked for {target_date}",
            }

        return {
            "available": True,
            "score_delta": 0,
            "gate": "PASS",
            "bullets_used": bullets_used,
            "bullets_left": bullets_left,
            "flags": [],
            "summary": f"Card: Uncorrelated ({bullets_used}/{max_bullets} locked for {target_date})",
        }


# ----------------------------------------------------------------------
# CLI for .github/workflows/lock_bet.yml (1-Tap Phone Shortcut Backend)
# ----------------------------------------------------------------------
def _send_ntfy(topic: str, title: str, message: str, tags: str = "lock") -> None:
    if not topic:
        return
    url = f"https://ntfy.sh/{topic.strip()}"
    req = urllib.request.Request(
        url,
        data=message.encode("utf-8"),
        headers={
            "Title": title.encode("ascii", "ignore").decode("ascii"),
            "Tags": tags,
            "Priority": "default",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10):
            pass
    except urllib.error.URLError:
        pass


def _run_cli() -> None:
    action = os.getenv("ACTION", "add").strip().lower()
    sport = os.getenv("SPORT", "nba").strip().lower()
    matchup_raw = os.getenv("MATCHUP", "").strip()
    player = os.getenv("PLAYER", "").strip()
    note = os.getenv("NOTE", "").strip()
    target_date = resolve_slate_date(os.getenv("GAME_DATE", ""))
    ntfy_topic = os.getenv("NTFY_TOPIC", "").strip()

    card = load_active_card()
    max_bullets = int(card.get("max_bullets_per_day", 3))

    # Auto-prune settled entries older than 3 days
    cutoff = (datetime.now(ET_TZ).date() - timedelta(days=3)).isoformat()
    card["entries"] = [e for e in card.get("entries", []) if str(e.get("date", "")) >= cutoff]

    if action == "add":
        teams = parse_matchup_teams(matchup_raw, sport)
        if not teams:
            raise SystemExit("ERROR: MATCHUP is required (e.g., CHA@ORL or OKC).")
        matchup_lbl = "@".join(teams) if len(teams) == 2 else teams[0]

        # Avoid duplicate identical lock for same sport/date/game
        exists = any(
            e.get("date") == target_date
            and e.get("sport") == sport
            and set(e.get("teams", [])) & set(teams)
            for e in card["entries"]
        )
        if not exists:
            card["entries"].append({
                "date": target_date,
                "sport": sport,
                "matchup": matchup_lbl,
                "teams": teams,
                "player": player,
                "note": note,
                "added_at": datetime.now(ET_TZ).isoformat(timespec="seconds"),
            })
            save_active_card(card)

        day_entries = [e for e in card["entries"] if e.get("date") == target_date]
        status_msg = (
            f"Locked {sport.upper()} {matchup_lbl}"
            + (f" ({player})" if player else "")
            + f"\nDate: {target_date} · Bullets: {len(day_entries)}/{max_bullets}"
            + ("\nAll further pings from this game are now silenced." if not exists else "\n(Already locked on card.)")
        )
        print(status_msg)
        _send_ntfy(ntfy_topic, f"Bet Locked ({len(day_entries)}/{max_bullets})", status_msg, tags="lock")

    elif action == "clear_today":
        before = len(card["entries"])
        card["entries"] = [e for e in card["entries"] if e.get("date") != target_date]
        save_active_card(card)
        removed = before - len(card["entries"])
        msg = f"Cleared {removed} locked bet(s) for {target_date}. Card is open (0/{max_bullets})."
        print(msg)
        _send_ntfy(ntfy_topic, "Active Card Cleared", msg, tags="unlock")

    elif action == "clear_all":
        card["entries"] = []
        save_active_card(card)
        msg = f"Cleared all active locks. Card is open (0/{max_bullets})."
        print(msg)
        _send_ntfy(ntfy_topic, "All Locks Cleared", msg, tags="unlock")

    elif action == "list":
        day_entries = [e for e in card["entries"] if e.get("date") == target_date]
        if not day_entries:
            msg = f"No bets locked for {target_date} (0/{max_bullets})."
        else:
            lines = [f"- {e['sport'].upper()} {e['matchup']}" + (f" ({e['player']})" if e.get("player") else "") for e in day_entries]
            msg = f"Active Card for {target_date} ({len(day_entries)}/{max_bullets}):\n" + "\n".join(lines)
        print(msg)
        _send_ntfy(ntfy_topic, f"Active Card ({len(day_entries)}/{max_bullets})", msg, tags="clipboard")


if __name__ == "__main__":
    _run_cli()
