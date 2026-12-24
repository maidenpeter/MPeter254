"""Funnel analytics: where is this agent losing business?

The social-to-policy funnel, per agent and period:

    reach -> engagement -> intent -> lead captured -> contacted -> quoted -> won

Every step after reach is a rate. Two problems with raw rates for one agent:
small counts make them noisy, and zeros make them useless. So each rate is
credibility-weighted towards a benchmark (Buhlmann-style):

    rate_cred = Z * observed + (1 - Z) * benchmark,   Z = n / (n + k)

where n is the step's denominator and k the credibility constant. An agent
with 3 leads gets a follow-up rate close to the benchmark; one with 300 gets
their own.

The bottleneck is the step with the biggest lever. Because the funnel is a
product of rates, raising step i to benchmark multiplies expected wins by
benchmark_i / rate_cred_i, other steps held fixed. The largest of those
ratios is where effort pays most. It is a ranking device, not a forecast.
"""

from __future__ import annotations

import sqlite3
import statistics
from dataclasses import dataclass, field
from datetime import datetime, timedelta

# Starter benchmarks. THESE ARE PLACEHOLDER ASSUMPTIONS, not published Kenyan
# insurance-agent figures (none were found). They exist so the engine runs on
# day one. Once 5+ agents have enough data, cohort medians replace them
# automatically (see cohort_benchmarks). Tune per market as data comes in.
STARTER_BENCHMARKS: dict[str, float] = {
    "weekly_reach": 5000.0,   # unique accounts reached per week, all platforms
    "engagement": 0.04,       # engagements / reach
    "intent": 0.05,           # intent signals (clicks, DMs, buying comments) / engagements
    "capture": 0.30,          # leads with contact details / intent signals
    "follow_up": 0.90,        # leads contacted / leads
    "quote": 0.50,            # leads quoted / leads contacted
    "close": 0.25,            # policies won / leads quoted
}

# Credibility constant per step: the denominator size at which the agent's own
# rate gets 50% weight.
CREDIBILITY_K: dict[str, float] = {
    "engagement": 2000, "intent": 200, "capture": 30,
    "follow_up": 15, "quote": 15, "close": 15,
}

MIN_N_FOR_COHORT = {"engagement": 2000, "intent": 100, "capture": 20,
                    "follow_up": 10, "quote": 10, "close": 10}

STAGE_ORDER = ["reach", "engagement", "intent", "capture", "follow_up", "quote", "close"]

STAGE_LABELS = {
    "reach": "Reach",
    "engagement": "Engagement",
    "intent": "Buying intent",
    "capture": "Lead capture",
    "follow_up": "Follow-up",
    "quote": "Quoting",
    "close": "Closing",
}

DIAGNOSIS = {
    "reach": (
        "Too few people are seeing your posts.",
        ["Post at least 4 times a week, same days and times, so the algorithm learns you.",
         "Short Reels/TikToks (under 30s) with a hook in the first 2 seconds.",
         "Collaborate with a local business or chama for a joint post.",
         "Put a small boost behind the post that already performs best organically."]),
    "engagement": (
        "People see your posts but scroll past.",
        ["Open with a local, specific hook: a real situation, not a product name.",
         "Show your face. Posts with the agent on camera build trust faster than flyers.",
         "Mix in Swahili or Sheng where your audience speaks it.",
         "Ask one easy question at the end that people can answer in a word."]),
    "intent": (
        "People like your posts but don't ask about cover.",
        ["Every post needs one clear call to action, e.g. 'Comment BEI and I'll DM a quote'.",
         "Put a quote link in bio and pin a post that explains how to get one.",
         "Talk about price ranges and instalment options; silence on price kills intent.",
         "Answer objections publicly (claims, trust). Unanswered doubt blocks buying."]),
    "capture": (
        "People ask, but their details never reach you as leads.",
        ["Reply to every buying comment and DM, publicly and in DMs, within the hour.",
         "Use one short capture form (name, phone, product, consent tick) and send it every time.",
         "Turn on an away/auto-reply that shares the form outside working hours.",
         "Log DM enquiries as leads the same day; memory is not a CRM."]),
    "follow_up": (
        "Leads come in but go cold before you call.",
        ["Call or message every new lead within 1 hour; the odds fall fast after that.",
         "Block two fixed follow-up slots a day.",
         "This is exactly what the WhatsApp handoff layer will automate."]),
    "quote": (
        "You talk to leads but few get a quotation.",
        ["Use a 3-question qualification script (what to cover, value, when it expires).",
         "Keep rate cards and an instalment (IPF) option ready so you can quote on the call.",
         "Ask for the logbook/ID details on the first call, with consent."]),
    "close": (
        "Quotes are not turning into policies.",
        ["Follow up every quote on day 1, 3 and 7.",
         "Compare against the market; if price is the issue, offer instalments or adjust cover.",
         "Ask lost leads why. Log the reason; it feeds your content."]),
}


@dataclass
class StageResult:
    key: str
    label: str
    numerator: float
    denominator: float
    observed: float | None
    benchmark: float
    credible: float
    z: float
    lever: float
    low_data: bool


@dataclass
class FunnelResult:
    agent_id: str
    start: str
    end: str
    weeks: float
    counts: dict[str, float]
    stages: list[StageResult]
    bottleneck: str | None
    ranked_levers: list[tuple[str, float]]
    modeled_monthly_wins: float
    uplift_if_fixed: float                    # extra wins/month if bottleneck hits benchmark
    speed: dict[str, float | int | None]
    benchmark_source: str
    notes: list[str] = field(default_factory=list)


def _parse(ts: str | None) -> datetime | None:
    if not ts:
        return None
    ts = ts.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(ts)
    except ValueError:
        return None
    return dt.replace(tzinfo=None)


def latest_date(conn: sqlite3.Connection, agent_id: str | None = None) -> datetime:
    where, args = ("WHERE agent_id = ?", [agent_id]) if agent_id else ("", [])
    row = conn.execute(
        f"SELECT MAX(d) FROM (SELECT MAX(posted_at) d FROM posts {where} "
        f"UNION ALL SELECT MAX(created_at) d FROM leads {where})", args * 2).fetchone()
    return _parse(row[0]) or datetime.now()


def window(conn, agent_id: str | None, days: int, end: datetime | None = None):
    # End at the latest data point across ALL agents (in production: now), never
    # at this agent's own last post. Otherwise an agent who stopped posting is
    # judged on their last active month and looks healthy.
    end = end or (latest_date(conn) + timedelta(seconds=1))
    start = end - timedelta(days=days)
    return start, end


def stage_counts(conn: sqlite3.Connection, agent_id: str, start: datetime,
                 end: datetime) -> tuple[dict[str, float], dict]:
    s, e = start.isoformat(), end.isoformat()
    p = conn.execute(
        """SELECT COUNT(*) n, COALESCE(SUM(reach),0) reach,
                  COALESCE(SUM(likes+comments+shares+saves),0) eng,
                  COALESCE(SUM(link_clicks),0) clicks, COALESCE(SUM(dms),0) dms
           FROM posts WHERE agent_id=? AND posted_at>=? AND posted_at<?""",
        (agent_id, s, e)).fetchone()
    buying_comments = conn.execute(
        """SELECT COUNT(*) FROM comments c JOIN posts p
             ON p.agent_id=c.agent_id AND p.platform=c.platform AND p.post_id=c.post_id
           WHERE c.agent_id=? AND p.posted_at>=? AND p.posted_at<?
             AND c.intent_label IN ('hot','warm')""", (agent_id, s, e)).fetchone()[0]
    leads = conn.execute(
        """SELECT created_at, first_contact_at, quoted_at, won_at, status
           FROM leads WHERE agent_id=? AND created_at>=? AND created_at<?""",
        (agent_id, s, e)).fetchall()

    counts = {
        "posts": p["n"],
        "reach": p["reach"],
        "engagements": p["eng"],
        "intent_signals": p["clicks"] + p["dms"] + buying_comments,
        "leads": len(leads),
        "contacted": sum(1 for r in leads if r["first_contact_at"]),
        "quoted": sum(1 for r in leads if r["quoted_at"]),
        "won": sum(1 for r in leads if r["won_at"]),
    }

    hours = []
    unanswered_24h = 0
    for r in leads:
        c, f = _parse(r["created_at"]), _parse(r["first_contact_at"])
        if c and f:
            hours.append(max(0.0, (f - c).total_seconds() / 3600))
        elif c and (end - c) > timedelta(hours=24):
            unanswered_24h += 1
    speed = {
        "median_hours_to_first_contact": round(statistics.median(hours), 1) if hours else None,
        "share_within_1h": round(sum(h <= 1 for h in hours) / len(hours), 2) if hours else None,
        "unanswered_over_24h": unanswered_24h,
    }
    return counts, speed


RATE_DEF = {  # stage: (numerator key, denominator key)
    "engagement": ("engagements", "reach"),
    "intent": ("intent_signals", "engagements"),
    "capture": ("leads", "intent_signals"),
    "follow_up": ("contacted", "leads"),
    "quote": ("quoted", "contacted"),
    "close": ("won", "quoted"),
}


def cohort_benchmarks(conn: sqlite3.Connection, days: int = 90,
                      min_agents: int = 5) -> tuple[dict[str, float], str]:
    """Median rate across agents with enough data; falls back per stage to starter values."""
    bench = dict(STARTER_BENCHMARKS)
    agents = [r[0] for r in conn.execute("SELECT agent_id FROM agents")]
    per_stage: dict[str, list[float]] = {k: [] for k in RATE_DEF}
    weekly_reach: list[float] = []
    for a in agents:
        start, end = window(conn, a, days)
        counts, _ = stage_counts(conn, a, start, end)
        if counts["posts"]:
            weekly_reach.append(counts["reach"] / (days / 7))
        for k, (num, den) in RATE_DEF.items():
            if counts[den] >= MIN_N_FOR_COHORT[k]:
                per_stage[k].append(counts[num] / counts[den])
    used = []
    for k, vals in per_stage.items():
        if len(vals) >= min_agents:
            bench[k] = statistics.median(vals)
            used.append(k)
    if len(weekly_reach) >= min_agents:
        bench["weekly_reach"] = statistics.median(weekly_reach)
        used.append("weekly_reach")
    source = ("cohort median for: " + ", ".join(used)) if used else "starter assumptions"
    return bench, source


def analyze(conn: sqlite3.Connection, agent_id: str, days: int = 30,
            end: datetime | None = None, benchmarks: dict[str, float] | None = None,
            benchmark_source: str | None = None) -> FunnelResult:
    if benchmarks is None:
        benchmarks, benchmark_source = cohort_benchmarks(conn)
    start, end = window(conn, agent_id, days, end)
    counts, speed = stage_counts(conn, agent_id, start, end)
    weeks = days / 7
    notes: list[str] = []

    stages: list[StageResult] = []
    weekly_reach = counts["reach"] / weeks
    reach_lever = min(10.0, benchmarks["weekly_reach"] / max(weekly_reach, 1.0))
    stages.append(StageResult(
        "reach", STAGE_LABELS["reach"], weekly_reach, 1, weekly_reach,
        benchmarks["weekly_reach"], weekly_reach, 1.0, reach_lever,
        counts["posts"] == 0))

    modeled = weekly_reach
    for k, (num, den) in RATE_DEF.items():
        n, x, b = counts[den], counts[num], benchmarks[k]
        z = n / (n + CREDIBILITY_K[k]) if n > 0 else 0.0
        obs = (x / n) if n > 0 else None
        if obs is None:
            cred = b
        else:
            # intent and capture are ratios that can legitimately exceed 1
            # (DMs from people who never liked the post, referral leads);
            # the rest are true proportions.
            o = obs if k in ("intent", "capture") else min(obs, 1.0)
            cred = z * o + (1 - z) * b
        cred = max(cred, 1e-6)
        lever = min(10.0, b / cred)
        low = n < MIN_N_FOR_COHORT[k]
        stages.append(StageResult(k, STAGE_LABELS[k], x, n, obs, b, cred, z, lever, low))
        modeled *= cred

    modeled_monthly = modeled * (30 / 7)
    ranked = sorted(((s.key, s.lever) for s in stages if s.lever > 1.1),
                    key=lambda kv: kv[1], reverse=True)
    bottleneck = ranked[0][0] if ranked else None
    uplift = modeled_monthly * (ranked[0][1] - 1) if ranked else 0.0

    if counts["posts"] == 0:
        notes.append("No posts in this period: import post data before trusting the funnel.")
    if counts["leads"] == 0:
        notes.append("No leads logged in this period. If enquiries came in by DM or "
                     "phone, log them, or capture is being understated.")
    if speed["unanswered_over_24h"]:
        notes.append(f"{speed['unanswered_over_24h']} lead(s) unanswered after 24 hours.")
    low = [s.label for s in stages if s.low_data and s.key != "reach"]
    if low:
        notes.append("Thin data at: " + ", ".join(low) +
                     ". Those rates lean on the benchmark until more data arrives.")

    return FunnelResult(
        agent_id=agent_id, start=start.date().isoformat(),
        end=(end - timedelta(seconds=1)).date().isoformat(), weeks=weeks,
        counts=counts, stages=stages, bottleneck=bottleneck, ranked_levers=ranked,
        modeled_monthly_wins=round(modeled_monthly, 2),
        uplift_if_fixed=round(uplift, 2), speed=speed,
        benchmark_source=benchmark_source or "custom", notes=notes)
