#!/usr/bin/env python3
"""
report_clv.py — Paper CLV & Threshold Calibration Report for Scanner V2.9
Reads state/paper_clv_log.json (and summarizes state/clv_log.json if present).
Breaks down Green vs Yellow, pushed vs muted HOLDs, sport, market, side, book,
score/timing buckets, and normalized warning-tag families.
Zero external dependencies (Python 3.11+ stdlib only).
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

ET_TZ = ZoneInfo("America/New_York")
STATE_DIR = Path(os.environ.get("SCANNER_CACHE_DIR", "state"))
PAPER_CLV_PATH = STATE_DIR / "paper_clv_log.json"
LOCKED_CLV_PATH = STATE_DIR / "clv_log.json"


def _load_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def _fmt_am(val: Any) -> str:
    if val is None:
        return "n/a"
    try:
        n = int(round(float(val)))
    except (ValueError, TypeError):
        return str(val)
    return f"+{n}" if n > 0 else f"{n}"


def normalize_warning_tag(tag: str) -> str:
    """Group parameterized warning chips into clean analytical families."""
    s = (tag or "").strip()
    low = s.lower()
    if not low:
        return "Other"
    if low.startswith("weak"):
        return "Weak Floor (L5/L10)"
    if "wide mkt" in low:
        return "Wide Mkt Dispersion"
    if "spread" in low or "blowout" in low:
        return "Spread / Blowout"
    if "spike" in low:
        return "Outlier Spike / Skew"
    if "low tgt" in low:
        return "Low Target Floor"
    if "low snap" in low or "snaps" in low:
        return "Snap % Shift / Low Snap"
    if "tgtsh" in low or "t vol" in low:
        return "Target Share / L2 Vol"
    if "adot" in low:
        return "aDOT Mismatch"
    if "ts%" in low:
        return "Hot/Cold TS% Trap"
    if "vol " in low or "vol ↑" in low or "vol ↓" in low:
        return "NBA Shot-Vol Shift"
    if "min " in low or "min ↑" in low or "min ↓" in low or "high-min" in low:
        return "Minutes / High-Min U"
    if "thin u" in low or "tight u" in low:
        return "Thin Low-Line Under"
    if "toi" in low:
        return "NHL TOI Shift"
    if "newtm" in low:
        return "Post-Trade Small Sample"
    if "3pm var" in low:
        return "3PM Under Variance"
    if "q-watch" in low or "q/d" in low or "q/gtd" in low:
        return "Q/D Watch"
    if "star back" in low:
        return "Star Returned"
    if "goalie" in low:
        return "NHL Goalie Unconfirmed"
    if any(k in low for k in ("rain", "snow", "wind", "ice", "sleet", "storm")):
        return "Weather (Rain/Wind)"
    if "b2b" in low or "alt" in low:
        return "Rest / B2B / Altitude"
    if "vac" in low:
        return "Opponent/Team Vacuum"
    return s


def score_band(score: Any) -> str:
    try:
        sc = int(score)
    except (ValueError, TypeError):
        return "Unknown"
    if sc >= 80:
        return "80+"
    if sc >= 76:
        return "76-79"
    if sc >= 72:
        return "72-75"
    if sc >= 68:
        return "68-71"
    return "<68"


def timing_band(hours: Any) -> str:
    try:
        h = float(hours)
    except (ValueError, TypeError):
        return "Unknown"
    if h < 1.5:
        return "<1.5h pre-tip"
    if h < 3.5:
        return "1.5h-3.5h"
    if h <= 5.5:
        return "3.5h-5.5h"
    return ">5.5h (Early)"


def calc_stats(records: list[dict[str, Any]]) -> dict[str, Any]:
    closed = [r for r in records if r.get("closed") and r.get("clv_edge_pct") is not None]
    open_n = len(records) - len(closed)
    n = len(closed)
    if n == 0:
        return {
            "total": len(records),
            "closed": 0,
            "open": open_n,
            "beats": 0,
            "beat_pct": None,
            "avg_clv": None,
            "med_clv": None,
            "avg_ev": None,
            "retention": None,
        }

    edges = [float(r["clv_edge_pct"]) for r in closed]
    beats = sum(
        1 for r in closed
        if (bool(r["beat_close"]) if r.get("beat_close") is not None else float(r["clv_edge_pct"]) > 0)
    )
    evs = [float(r["alert_ev_pct"]) for r in closed if r.get("alert_ev_pct") is not None]
    avg_clv = sum(edges) / n
    med_clv = statistics.median(edges)
    avg_ev = (sum(evs) / len(evs)) if evs else None
    retention = (100.0 * avg_clv / avg_ev) if (avg_ev and avg_ev > 0) else None

    return {
        "total": len(records),
        "closed": n,
        "open": open_n,
        "beats": beats,
        "beat_pct": 100.0 * beats / n,
        "avg_clv": avg_clv,
        "med_clv": med_clv,
        "avg_ev": avg_ev,
        "retention": retention,
    }


def fmt_row(label: str, st: dict[str, Any]) -> str:
    if st["closed"] == 0:
        return f"| {label} | 0 ({st['open']}o) | — | — | — | — | — |"
    beat_s = f"{st['beat_pct']:.1f}% ({st['beats']}/{st['closed']})"
    avg_s = f"{st['avg_clv']:+.2f}%"
    med_s = f"{st['med_clv']:+.2f}%"
    ev_s = f"+{st['avg_ev']:.1f}%" if st["avg_ev"] is not None else "—"
    ret_s = f"{st['retention']:.0f}%" if st["retention"] is not None else "—"
    return f"| {label} | {st['closed']} ({st['open']}o) | {beat_s} | {avg_s} | {med_s} | {ev_s} | {ret_s} |"


def render_table(title: str, rows: list[tuple[str, dict[str, Any]]]) -> list[str]:
    lines = [
        f"### {title}",
        "| Bucket | Closed (Open) | Beat Close | Avg CLV | Med CLV | Avg Alert EV | EV Kept |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    if not rows:
        lines.append("| *(no data)* | 0 | — | — | — | — | — |")
    else:
        for lbl, st in rows:
            lines.append(fmt_row(lbl, st))
    lines.append("")
    return lines


def group_rows(
    records: list[dict[str, Any]],
    key_fn: Callable[[dict[str, Any]], str],
    order: list[str] | None = None,
) -> list[tuple[str, dict[str, Any]]]:
    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        buckets[key_fn(r)].append(r)

    if order:
        keys = [k for k in order if k in buckets] + [k for k in sorted(buckets) if k not in order]
    else:
        keys = sorted(
            buckets.keys(),
            key=lambda k: (
                calc_stats(buckets[k])["closed"],
                calc_stats(buckets[k])["total"],
                k,
            ),
            reverse=True,
        )
    return [(k, calc_stats(buckets[k])) for k in keys]


def summarize_locked_clv(locked_log: dict[str, Any]) -> str:
    closed = [
        r for r in locked_log.values()
        if isinstance(r, dict) and r.get("beat_close") is not None
    ]
    if not closed:
        return "Locked Real-Bet CLV: 0 closed tickets"
    beats = sum(1 for r in closed if r.get("beat_close"))
    edges = [float(r["clv_edge_pct"]) for r in closed if r.get("clv_edge_pct") is not None]
    avg_e = sum(edges) / len(edges) if edges else 0.0
    return f"Locked Real-Bet CLV: {100.0 * beats / len(closed):.1f}% ({beats}/{len(closed)}), Avg {avg_e:+.2f}%"


def build_tuning_signals(records: list[dict[str, Any]]) -> list[str]:
    """Emit threshold-calibration diagnostics only when a bucket reaches >= 8 closed samples."""
    min_n = 8
    signals: list[str] = []

    green_st = calc_stats([r for r in records if r.get("tier", "GREEN") == "GREEN"])
    if green_st["closed"] >= min_n:
        if green_st["beat_pct"] < 60.0 or green_st["avg_clv"] < 1.5:
            signals.append(
                f"- **Tighten GREEN bar:** GREEN beat close is {green_st['beat_pct']:.1f}% "
                f"({green_st['avg_clv']:+.2f}% avg CLV across {green_st['closed']} closes) — "
                f"consider raising minimum GREEN EV or score cutoff."
            )
        elif green_st["beat_pct"] >= 68.0 and green_st["avg_clv"] >= 2.0:
            signals.append(
                f"- **GREEN bar validated:** {green_st['beat_pct']:.1f}% beat close "
                f"({green_st['avg_clv']:+.2f}% avg CLV, n={green_st['closed']}) — keep current GREEN gates."
            )

    pushed_hold = calc_stats([
        r for r in records
        if r.get("tier", "GREEN") == "YELLOW" and r.get("downgraded") and not r.get("mute_push")
    ])
    if pushed_hold["closed"] >= min_n:
        if pushed_hold["avg_clv"] <= 0.0:
            signals.append(
                f"- **Raise HOLD mute threshold:** Pushed HOLDs average {pushed_hold['avg_clv']:+.2f}% CLV "
                f"({pushed_hold['beat_pct']:.1f}% beat, n={pushed_hold['closed']}) — raise MIN_HOLD_SCORE_NOTIFY to 72+ or mute all HOLDs."
            )
        elif pushed_hold["beat_pct"] >= 62.0 and pushed_hold["avg_clv"] >= 1.5:
            signals.append(
                f"- **Pushed HOLDs carrying edge:** {pushed_hold['beat_pct']:.1f}% beat / {pushed_hold['avg_clv']:+.2f}% CLV "
                f"(n={pushed_hold['closed']}) — inspect Warning Tags below to see which gate is overly strict."
            )

    muted_hold = calc_stats([
        r for r in records
        if r.get("tier", "GREEN") == "YELLOW" and r.get("mute_push")
    ])
    if muted_hold["closed"] >= min_n and muted_hold["avg_clv"] <= 0.0:
        signals.append(
            f"- **Mute filter working:** Muted HOLDs average {muted_hold['avg_clv']:+.2f}% CLV "
            f"(n={muted_hold['closed']}), confirming noise suppression saved negative-CLV pings."
        )

    for side_k, lbl in (("over", "Overs"), ("under", "Unders")):
        st = calc_stats([r for r in records if r.get("side") == side_k])
        if st["closed"] >= min_n and st["avg_clv"] <= 0.0:
            signals.append(
                f"- **Side leak ({lbl}):** {st['beat_pct']:.1f}% beat / {st['avg_clv']:+.2f}% CLV (n={st['closed']}) — "
                f"check Sport x Side breakdown to isolate which sport is dragging {lbl}."
            )

    for sp in ("nba", "nfl", "nhl"):
        st = calc_stats([r for r in records if str(r.get("sport", "")).lower() == sp])
        if st["closed"] >= min_n and st["avg_clv"] <= 0.0:
            signals.append(
                f"- **Sport leak ({sp.upper()}):** {st['beat_pct']:.1f}% beat / {st['avg_clv']:+.2f}% CLV (n={st['closed']})."
            )

    if not signals:
        closed_n = calc_stats(records)["closed"]
        signals.append(
            f"- **Sample still building ({closed_n} total closes):** Hold off on tightening thresholds until "
            f"individual cohorts reach at least {min_n}-10+ closed snapshots (ideally 25-40 total)."
        )
    return signals


def send_ntfy(topic: str, title: str, body: str) -> None:
    payload = json.dumps({
        "topic": topic,
        "title": title,
        "message": body,
        "priority": 3,
    }).encode("utf-8")
    req = urllib.request.Request(
        "https://ntfy.sh",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        if resp.status >= 300:
            raise RuntimeError(f"ntfy HTTP {resp.status}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Analyze Scanner V2.9 Paper CLV performance.")
    parser.add_argument("--days", type=int, default=0, help="Filter to last N days (0 = all time).")
    parser.add_argument("--sport", type=str, default="all", help="all, nba, nfl, or nhl")
    parser.add_argument("--tier", type=str, default="all", help="all, GREEN, or YELLOW")
    parser.add_argument("--send-ntfy", action="store_true", help="Send compact digest to NTFY_TOPIC.")
    args = parser.parse_args()

    paper_raw = _load_json(PAPER_CLV_PATH)
    locked_raw = _load_json(LOCKED_CLV_PATH)

    records: list[dict[str, Any]] = [
        dict(v) for v in paper_raw.values() if isinstance(v, dict)
    ]

    # Normalize older records missing G+Y fields
    for r in records:
        r.setdefault("tier", "GREEN")
        r.setdefault("downgraded", False)
        r.setdefault("mute_push", False)
        r.setdefault("short_warns", [])
        r.setdefault("lock_mode", "LOCKABLE")

    now_et = datetime.now(ET_TZ)
    cutoff_iso = None
    if args.days and args.days > 0:
        cutoff_iso = (now_et.date() - timedelta(days=args.days - 1)).isoformat()
        records = [r for r in records if str(r.get("date", ""))[:10] >= cutoff_iso]

    sport_f = args.sport.strip().lower()
    if sport_f != "all":
        records = [r for r in records if str(r.get("sport", "")).lower() == sport_f]

    tier_f = args.tier.strip().upper()
    if tier_f != "ALL":
        records = [r for r in records if str(r.get("tier", "GREEN")).upper() == tier_f]

    overall = calc_stats(records)
    scope_bits = [
        f"Window: {'All Time' if not cutoff_iso else f'Last {args.days}d (>= {cutoff_iso})'}",
        f"Sport: {sport_f.upper()}",
        f"Tier: {tier_f}",
    ]

    md: list[str] = [
        f"## 📊 Scanner V2.9 Paper CLV Report · {now_et.strftime('%Y-%m-%d %I:%M %p ET')}",
        f"**Scope:** {' · '.join(scope_bits)}  ",
        f"**{summarize_locked_clv(locked_raw)}**",
        "",
    ]

    if not records:
        md.append("_No paper CLV entries match the selected filters yet._")
        report_text = "\n".join(md) + "\n"
        print(report_text)
        summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary_path:
            with open(summary_path, "a", encoding="utf-8") as f:
                f.write(report_text)
        if args.send_ntfy and os.environ.get("NTFY_TOPIC"):
            send_ntfy(
                os.environ["NTFY_TOPIC"].strip(),
                "📊 Paper CLV Report",
                f"No entries yet ({' · '.join(scope_bits)}).\n{summarize_locked_clv(locked_raw)}",
            )
        return

    # 1. Headline + Tier / HOLD Split
    green_recs = [r for r in records if r["tier"] == "GREEN"]
    yellow_recs = [r for r in records if r["tier"] == "YELLOW"]
    yellow_clean = [r for r in yellow_recs if not r["downgraded"]]
    yellow_pushed_hold = [r for r in yellow_recs if r["downgraded"] and not r["mute_push"]]
    yellow_muted_hold = [r for r in yellow_recs if r["mute_push"]]
    lockable_recs = [r for r in records if r.get("is_lockable")]
    watch_recs = [r for r in records if not r.get("is_lockable")]

    tier_rows = [
        ("**ALL TRACKED**", overall),
        ("🟢 GREEN", calc_stats(green_recs)),
        ("🟡 YELLOW (All)", calc_stats(yellow_recs)),
        ("↳ 🟡 Yellow Clean (Not Downgraded)", calc_stats(yellow_clean)),
        ("↳ 🟡 Pushed HOLD (Score >=68 or EV >=6.5%)", calc_stats(yellow_pushed_hold)),
        ("↳ 🔇 Muted HOLD (Silent on Phone)", calc_stats(yellow_muted_hold)),
        ("🔒 Lockable Window", calc_stats(lockable_recs)),
        ("👀 Watchlist / Q-D Hold", calc_stats(watch_recs)),
    ]
    md.extend(render_table("1. Green vs. Yellow & HOLD Breakdown", tier_rows))

    # 2. Sport
    md.extend(render_table(
        "2. By Sport",
        group_rows(records, lambda r: str(r.get("sport") or "UNK").upper(), order=["NBA", "NFL", "NHL"]),
    ))

    # 3. Over vs Under + Sport x Side
    side_rows = group_rows(
        records,
        lambda r: "Over" if r.get("side") == "over" else ("Under" if r.get("side") == "under" else "Unknown"),
        order=["Over", "Under"],
    )
    sport_side_rows = group_rows(
        records,
        lambda r: f"{str(r.get('sport') or '?').upper()} {'Over' if r.get('side') == 'over' else 'Under'}",
        order=["NBA Over", "NBA Under", "NFL Over", "NFL Under", "NHL Over", "NHL Under"],
    )
    md.extend(render_table("3. Over vs. Under", side_rows + sport_side_rows))

    # 4. Sportsbook
    md.extend(render_table(
        "4. By Sportsbook",
        group_rows(records, lambda r: str(r.get("book") or "Unknown"), order=["DraftKings", "FanDuel"]),
    ))

    # 5. Market
    md.extend(render_table(
        "5. By Market",
        group_rows(records, lambda r: str(r.get("market_label") or r.get("market") or "Unknown")),
    ))

    # 6. Score Band & Timing Window
    md.extend(render_table(
        "6. By V2 Score Band",
        group_rows(records, lambda r: score_band(r.get("v2_score")), order=["80+", "76-79", "72-75", "68-71", "<68"]),
    ))
    md.extend(render_table(
        "7. By Alert Lead Time (Hours Before Tip)",
        group_rows(
            records,
            lambda r: timing_band(r.get("hours_before_tip_alerted")),
            order=["<1.5h pre-tip", "1.5h-3.5h", "3.5h-5.5h", ">5.5h (Early)"],
        ),
    ))

    # 8. Warning Tag Families (note: tickets with multiple warnings count in each applicable tag)
    warn_buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        warns = r.get("short_warns") or []
        if not warns:
            warn_buckets["None (Clean)"].append(r)
        else:
            seen_fam: set[str] = set()
            for w in warns:
                fam = normalize_warning_tag(str(w))
                if fam not in seen_fam:
                    warn_buckets[fam].append(r)
                    seen_fam.add(fam)

    warn_order = ["None (Clean)"] + sorted(
        [k for k in warn_buckets if k != "None (Clean)"],
        key=lambda k: (calc_stats(warn_buckets[k])["closed"], len(warn_buckets[k]), k),
        reverse=True,
    )
    warn_rows = [(k, calc_stats(warn_buckets[k])) for k in warn_order]
    md.extend(render_table("8. By Warning Tag Family", warn_rows))

    # 9. Best & Worst Closed Snapshots
    closed_sorted = sorted(
        [r for r in records if r.get("closed") and r.get("clv_edge_pct") is not None],
        key=lambda r: float(r["clv_edge_pct"]),
        reverse=True,
    )
    if closed_sorted:
        md.append("### 9. Best & Worst Closed Snapshots")
        md.append("| Result | Tier | Date | Prop | Alert -> Close Fair | CLV | Alert EV | Warns |")
        md.append("| :--- | :---: | :---: | :--- | :---: | :---: | :---: | :--- |")
        top_n = closed_sorted[:5]
        bot_n = closed_sorted[-5:] if len(closed_sorted) > 5 else []
        seen_ids: set[int] = set()
        for tag, group in (("Best", top_n), ("Worst", list(reversed(bot_n)))):
            for r in group:
                if id(r) in seen_ids:
                    continue
                seen_ids.add(id(r))
                icon = "🟢" if r["tier"] == "GREEN" else ("🔇" if r["mute_push"] else "🟡")
                side_c = "O" if r.get("side") == "over" else "U"
                prop_s = f"{r.get('player')} {side_c}{r.get('point'):g} {r.get('market_label')} ({r.get('book', '')[:2]})"
                odds_s = f"{_fmt_am(r.get('alert_price'))} -> {r.get('closing_fair_side_am') or 'n/a'}"
                clv_s = f"{float(r['clv_edge_pct']):+.2f}%"
                ev_s = f"+{float(r['alert_ev_pct']):.1f}%" if r.get("alert_ev_pct") is not None else "—"
                w_s = ", ".join(r.get("short_warns") or []) or "Clean"
                md.append(f"| {tag} | {icon} {r.get('v2_score', '')} | {r.get('date', '')} | {prop_s} | {odds_s} | {clv_s} | {ev_s} | {w_s} |")
        md.append("")

    # 10. Threshold Calibration Signals
    md.append("### 10. Threshold Tuning Diagnostics")
    md.extend(build_tuning_signals(records))
    md.append("")

    report_text = "\n".join(md)
    print(report_text)

    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as f:
            f.write(report_text)

    if args.send_ntfy:
        topic = os.environ.get("NTFY_TOPIC", "").strip()
        if not topic:
            print("[ntfy] NTFY_TOPIC not set; skipping notification.")
        else:
            def _short_st(lbl: str, st: dict[str, Any]) -> str:
                if st["closed"] == 0:
                    return f"{lbl}: 0c/{st['open']}o"
                return f"{lbl}: {st['beat_pct']:.0f}% ({st['avg_clv']:+.1f}%, {st['closed']}c)"

            g_st = calc_stats(green_recs)
            y_push_st = calc_stats(yellow_pushed_hold)
            y_mute_st = calc_stats(yellow_muted_hold)
            o_st = calc_stats([r for r in records if r.get("side") == "over"])
            u_st = calc_stats([r for r in records if r.get("side") == "under"])
            body = "\n".join([
                _short_st("All", overall),
                _short_st("🟢 Green", g_st),
                f"{_short_st('🟡 Push HOLD', y_push_st)} | {_short_st('🔇 Mute', y_mute_st)}",
                f"{_short_st('Over', o_st)} | {_short_st('Under', u_st)}",
                summarize_locked_clv(locked_raw),
                "Full breakdown in GitHub Actions Summary.",
            ])
            send_ntfy(topic, f"📊 Paper CLV ({overall['closed']}c/{overall['open']}o)", body)
            print("[ntfy] Digest sent.")


if __name__ == "__main__":
    main()
