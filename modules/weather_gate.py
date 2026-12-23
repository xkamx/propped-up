"""
modules/weather_gate.py
Module 4 of Scanner V2: Outdoor Weather Gate for NFL & CFB
Uses data/stadiums.json + free keyless Open-Meteo Forecast & Geocoding APIs
(with ESPN CFB scoreboard fallback for campus/bowl locations).
Automatically persists caches inside SCANNER_CACHE_DIR.
"""

from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

CACHE_DIR = Path(os.getenv("SCANNER_CACHE_DIR", "cache"))
WEATHER_CACHE_PATH = CACHE_DIR / "weather_gate_cache.json"
STADIUMS_PATH = Path(os.getenv("STADIUMS_JSON_PATH", "data/stadiums.json"))

FORECAST_TTL_SECONDS = 2 * 3600        # Refresh kickoff forecasts every 2h
GEO_TTL_SECONDS = 30 * 24 * 3600       # Cache resolved city coordinates 30d
CFB_BOARD_TTL_SECONDS = 6 * 3600       # Refresh ESPN CFB venue map every 6h
REQUEST_PAUSE_SECONDS = 0.30

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; PropScannerV2/1.0)",
    "Accept": "application/json",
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

PASSING_MARKETS = {
    "pass_yds", "passing_yards", "player_pass_yds", "pass_tds", "passing_tds", "player_pass_tds",
    "pass_completions", "completions", "player_pass_completions",
    "pass_attempts", "player_pass_attempts", "longest_pass",
    "receptions", "player_receptions", "rec_yds", "receiving_yards", "player_reception_yds",
    "longest_reception", "kicking_points", "player_kicking_points", "field_goals", "player_field_goals",
}

RUSHING_MARKETS = {
    "rush_yds", "rushing_yards", "player_rush_yds",
    "rush_attempts", "carries", "player_rush_attempts",
}

TOTAL_MARKETS = {
    "totals", "total", "game_total", "over_under", "alternate_totals",
    "team_totals", "team_total", "first_half_total",
}

CFB_ALLOWED_MARKETS = {
    "totals", "total", "game_total", "over_under", "alternate_totals",
    "team_totals", "team_total", "first_half_total",
    "spreads", "spread", "h2h", "moneyline", "alternate_spreads",
}


def normalize_nfl_team(team_raw: str) -> str:
    if not team_raw:
        return ""
    key = re.sub(r"[^A-Z0-9\s]", "", str(team_raw).upper()).strip()
    return NFL_TEAM_ALIASES.get(key, key[:3])


def _clean_text(s: str) -> str:
    return re.sub(r"[^a-z0-9\s]", "", (s or "").lower()).strip()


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


def _parse_utc_kickoff(kickoff_iso: Optional[str]) -> datetime:
    if kickoff_iso:
        try:
            raw = str(kickoff_iso).strip().replace("Z", "+00:00")
            dt = datetime.fromisoformat(raw)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except ValueError:
            pass
    return datetime.now(timezone.utc)


class WeatherGateEngine:
    """Evaluates kickoff-window wind, gusts, precipitation, snow, and temp for NFL & CFB."""

    def __init__(self, session: Optional[requests.Session] = None) -> None:
        self.session = session or requests.Session()
        self.session.headers.update(HEADERS)
        self.stadiums: Dict[str, Any] = _load_json(STADIUMS_PATH)
        self.cache: Dict[str, Any] = _load_json(WEATHER_CACHE_PATH)
        self._dirty = False

    def save_caches(self) -> None:
        if self._dirty:
            _save_json(WEATHER_CACHE_PATH, self.cache)
            self._dirty = False

    def _get_json(self, url: str, params: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        try:
            time.sleep(REQUEST_PAUSE_SECONDS)
            resp = self.session.get(url, params=params, timeout=12)
            if resp.status_code != 200:
                return None
            return resp.json()
        except (requests.RequestException, ValueError):
            return None

    # ------------------------------------------------------------------
    # 1. Venue & Coordinate Resolution
    # ------------------------------------------------------------------
    def _geocode_city(self, city: str, state: str = "") -> Optional[Tuple[float, float]]:
        if not city:
            return None
        geo_key = _clean_text(f"{city} {state}")
        now = time.time()
        geo_bucket = self.cache.setdefault("geocode", {})
        cached = geo_bucket.get(geo_key)
        if cached and (now - cached.get("ts", 0) < GEO_TTL_SECONDS):
            return float(cached["lat"]), float(cached["lon"])

        data = self._get_json(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": city, "count": 5, "language": "en", "format": "json"},
        )
        if not data or not data.get("results"):
            return None

        state_l = (state or "").strip().lower()
        chosen = None
        for item in data["results"]:
            if item.get("country_code") != "US":
                continue
            admin1 = (item.get("admin1") or "").lower()
            if state_l and (state_l in admin1 or admin1.startswith(state_l)):
                chosen = item
                break
            if chosen is None:
                chosen = item

        if not chosen:
            chosen = data["results"][0]

        lat, lon = float(chosen["latitude"]), float(chosen["longitude"])
        geo_bucket[geo_key] = {"lat": lat, "lon": lon, "ts": now}
        self._dirty = True
        return lat, lon

    def _lookup_cfb_espn_venue(self, home_team: str, away_team: str, kickoff_utc: datetime) -> Optional[Dict[str, Any]]:
        date_str = kickoff_utc.strftime("%Y%m%d")
        now = time.time()
        cfb_bucket = self.cache.setdefault("cfb_venues", {})
        board = cfb_bucket.get(date_str)

        if not board or (now - board.get("ts", 0) >= CFB_BOARD_TTL_SECONDS):
            data = self._get_json(
                "https://site.api.espn.com/apis/site/v2/sports/football/college-football/scoreboard",
                params={"dates": date_str, "groups": "80", "limit": "100"},
            )
            games_list: List[Dict[str, Any]] = []
            if data:
                for ev in data.get("events", []):
                    for comp in ev.get("competitions", []):
                        venue = comp.get("venue") or {}
                        addr = venue.get("address") or {}
                        team_names: List[str] = []
                        for c in comp.get("competitors", []):
                            t = c.get("team") or {}
                            for fld in ("displayName", "shortDisplayName", "location", "abbreviation"):
                                if t.get(fld):
                                    team_names.append(_clean_text(t[fld]))
                        games_list.append({
                            "teams": team_names,
                            "stadium": venue.get("fullName", ""),
                            "city": addr.get("city", ""),
                            "state": addr.get("state", ""),
                            "indoor": bool(venue.get("indoor", False)),
                        })
                board = {"ts": now, "games": games_list}
                cfb_bucket[date_str] = board
                self._dirty = True

        if not board:
            return None

        home_c = _clean_text(home_team)
        away_c = _clean_text(away_team)
        for g in board.get("games", []):
            names = g.get("teams", [])
            if any(home_c and (home_c in n or n in home_c) for n in names) or (
                away_c and any(away_c in n or n in away_c for n in names)
            ):
                # Check if known static venue first
                v_key = (g.get("stadium") or "").strip().lower()
                static_venues = self.stadiums.get("venues", {})
                if v_key in static_venues:
                    return static_venues[v_key]

                if g.get("indoor"):
                    return {"stadium": g.get("stadium") or "Indoor Venue", "roof": "dome"}

                coords = self._geocode_city(g.get("city", ""), g.get("state", ""))
                if coords:
                    return {
                        "stadium": g.get("stadium") or f"{g.get('city', '')} Stadium",
                        "lat": coords[0],
                        "lon": coords[1],
                        "roof": "outdoor",
                    }
        return None

    def _resolve_venue(
        self,
        sport: str,
        home_team: str,
        away_team: str,
        kickoff_utc: datetime,
        venue_name: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        # 1. Explicit venue override (e.g., neutral-site bowl or London/international game)
        if venue_name:
            v_key = venue_name.strip().lower()
            static_venues = self.stadiums.get("venues", {})
            if v_key in static_venues:
                return static_venues[v_key]

        sport_l = sport.lower().strip()
        # 2. NFL home team lookup
        if sport_l == "nfl":
            abbr = normalize_nfl_team(home_team)
            nfl_map = self.stadiums.get("nfl", {})
            if abbr in nfl_map:
                return nfl_map[abbr]

        # 3. CFB venue lookup via ESPN scoreboard + Open-Meteo geocoding
        if sport_l in ("cfb", "ncaaf", "college_football"):
            return self._lookup_cfb_espn_venue(home_team, away_team, kickoff_utc)

        return None

    # ------------------------------------------------------------------
    # 2. Open-Meteo Kickoff-Window Forecast (Cached 2h)
    # ------------------------------------------------------------------
    def _fetch_kickoff_weather(self, lat: float, lon: float, kickoff_utc: datetime) -> Optional[Dict[str, float]]:
        day_iso = kickoff_utc.strftime("%Y-%m-%d")
        hour_key = kickoff_utc.strftime("%Y-%m-%dT%H:00")
        cache_key = f"{round(lat, 3)},{round(lon, 3)}:{hour_key}"
        now = time.time()

        fc_bucket = self.cache.setdefault("forecasts", {})
        cached = fc_bucket.get(cache_key)
        if cached and (now - cached.get("ts", 0) < FORECAST_TTL_SECONDS):
            return cached.get("metrics")

        data = self._get_json(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": round(lat, 4),
                "longitude": round(lon, 4),
                "hourly": "temperature_2m,precipitation,rain,snowfall,wind_speed_10m,wind_gusts_10m",
                "wind_speed_unit": "mph",
                "temperature_unit": "fahrenheit",
                "precipitation_unit": "inch",
                "timezone": "UTC",
                "forecast_days": 7,
            },
        )
        if not data or "hourly" not in data:
            return cached.get("metrics") if cached else None

        hourly = data["hourly"]
        times: List[str] = hourly.get("time", [])
        if hour_key not in times:
            # Fallback to closest hour on that UTC date
            matching = [i for i, t in enumerate(times) if t.startswith(day_iso)]
            if not matching:
                return None
            start_idx = matching[min(len(matching) - 1, kickoff_utc.hour)]
        else:
            start_idx = times.index(hour_key)

        # Sample a 3-hour game window (kickoff, +1h, +2h)
        end_idx = min(len(times), start_idx + 3)

        def _slice_vals(key: str) -> List[float]:
            arr = hourly.get(key, [])
            return [float(v) for v in arr[start_idx:end_idx] if v is not None]

        winds = _slice_vals("wind_speed_10m")
        gusts = _slice_vals("wind_gusts_10m")
        precips = _slice_vals("precipitation")
        snows = _slice_vals("snowfall")
        temps = _slice_vals("temperature_2m")

        if not winds and not temps:
            return None

        metrics = {
            "wind_mph": round(max(winds), 1) if winds else 0.0,
            "gust_mph": round(max(gusts), 1) if gusts else 0.0,
            "precip_in": round(max(precips), 2) if precips else 0.0,
            "snow_in": round(max(snows), 2) if snows else 0.0,
            "temp_f": round(min(temps), 1) if temps else 60.0,
        }

        fc_bucket[cache_key] = {"ts": now, "metrics": metrics}
        # Prune stale forecasts (>24h old)
        for k in list(fc_bucket.keys()):
            if now - fc_bucket[k].get("ts", 0) > 24 * 3600:
                del fc_bucket[k]
        self._dirty = True
        return metrics

    # ------------------------------------------------------------------
    # 3. Main Weather Evaluation Gate
    # ------------------------------------------------------------------
    def evaluate_weather(
        self,
        sport: str,
        home_team: str,
        away_team: str,
        market: str,
        side: str,                        # "over" or "under" (or team name for spread/ML)
        ev_pct: float,
        kickoff_iso: Optional[str] = None,
        venue_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        sport_l = sport.lower().strip()
        mkt_l = market.lower().strip()
        side_l = side.lower().strip()

        if sport_l not in ("nfl", "cfb", "ncaaf", "college_football"):
            return {"available": False, "score_delta": 0, "gate": "PASS", "flags": [], "summary": "Weather: N/A"}

        # Hard PA Gaming Control Board guardrail: zero college player props
        if sport_l in ("cfb", "ncaaf", "college_football") and mkt_l not in CFB_ALLOWED_MARKETS:
            return {
                "available": True,
                "score_delta": -100,
                "gate": "HARD_VETO",
                "flags": ["PA Legal Veto: College player props prohibited"],
                "summary": "⚠️ PA LEGAL VETO: No individual CFB player props",
            }

        kickoff_utc = _parse_utc_kickoff(kickoff_iso)
        venue = self._resolve_venue(sport_l, home_team, away_team, kickoff_utc, venue_name=venue_name)
        if not venue:
            return {"available": False, "score_delta": 0, "gate": "PASS", "flags": [], "summary": "Weather: Venue unmapped"}

        roof = (venue.get("roof") or "outdoor").lower()
        stadium = venue.get("stadium") or "Stadium"
        if roof in ("dome", "retractable"):
            label = "Dome" if roof == "dome" else "Retractable Roof"
            return {
                "available": True,
                "roof": roof,
                "score_delta": 0,
                "gate": "PASS",
                "flags": [],
                "summary": f"Weather: {label} ({stadium} — Controlled)",
            }

        wx = self._fetch_kickoff_weather(float(venue["lat"]), float(venue["lon"]), kickoff_utc)
        if not wx:
            return {"available": False, "score_delta": 0, "gate": "PASS", "flags": [], "summary": "Weather: Forecast unavailable"}

        wind = wx["wind_mph"]
        gust = wx["gust_mph"]
        precip = wx["precip_in"]
        snow = wx["snow_in"]
        temp = wx["temp_f"]

        severe_wind = wind >= 15.0 or gust >= 25.0
        severe_precip = precip >= 0.15 or snow >= 0.30
        is_severe = severe_wind or severe_precip

        mod_wind = (12.0 <= wind < 15.0) or (20.0 <= gust < 25.0)
        mod_precip = (0.05 <= precip < 0.15) or (0.10 <= snow < 0.30)
        is_moderate = (not is_severe) and (mod_wind or mod_precip)
        is_freezing = temp <= 20.0

        is_air_or_total = (mkt_l in PASSING_MARKETS) or (mkt_l in TOTAL_MARKETS)
        is_rush = mkt_l in RUSHING_MARKETS

        score_delta = 0
        gate = "PASS"
        flags: List[str] = []

        wx_bits = [f"{int(round(temp))}°F", f"{wind}mph wind"]
        if gust >= 18.0:
            wx_bits.append(f"{gust}mph gusts")
        if snow >= 0.10:
            wx_bits.append(f"{snow}in/hr snow")
        elif precip >= 0.05:
            wx_bits.append(f"{precip}in/hr rain")
        wx_str = ", ".join(wx_bits)

        if is_severe:
            if is_air_or_total and side_l == "over":
                score_delta -= 30
                gate = "HARD_VETO"
                flags.append(f"⚠️ WEATHER VETO: Severe outdoor conditions ({wx_str})")
            elif is_air_or_total and side_l == "under":
                score_delta += 12
                flags.append(f"Weather Boost (Under): {wx_str}")
            elif is_rush and side_l == "over":
                score_delta += 10
                flags.append(f"Weather Boost (Run Script): {wx_str}")
            elif is_rush and side_l == "under":
                score_delta -= 12
                if ev_pct < 6.0:
                    gate = "DOWNGRADE_YELLOW"
                flags.append(f"⚠️ Run-heavy weather risk on Rush Under ({wx_str})")
            else:
                flags.append(f"Severe Outdoor Weather: {wx_str}")

        elif is_moderate:
            if is_air_or_total and side_l == "over":
                score_delta -= 10
                if ev_pct < 5.5:
                    gate = "DOWNGRADE_YELLOW"
                flags.append(f"⚠️ Moderate wind/rain drag on Over ({wx_str})")
            elif (is_air_or_total and side_l == "under") or (is_rush and side_l == "over"):
                score_delta += 5
                flags.append(f"Mild Weather Edge: {wx_str}")

        if is_freezing and gate != "HARD_VETO":
            if is_air_or_total and side_l == "over":
                score_delta -= 6
                flags.append(f"Extreme Cold ({int(round(temp))}°F)")
            elif (is_air_or_total and side_l == "under") or (is_rush and side_l == "over"):
                score_delta += 4
                flags.append(f"Cold-Weather Ground Boost ({int(round(temp))}°F)")

        summary = " · ".join(flags) if flags else f"Weather: Clean ({wx_str} @ {stadium})"

        return {
            "available": True,
            "stadium": stadium,
            "roof": "outdoor",
            "weather": wx,
            "score_delta": score_delta,
            "gate": gate,   # "PASS", "DOWNGRADE_YELLOW", or "HARD_VETO"
            "flags": flags,
            "summary": summary,
        }

