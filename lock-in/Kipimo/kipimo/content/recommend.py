"""Decide what an agent should post next week, from their own results.

Agents post 3 to 6 times a week, so per-pillar results are tiny samples and
"my last claims story got 2 DMs" is mostly noise. Each pillar's buying-intent
rate per person reached gets a Beta posterior, shrunk towards the agent's own
pooled rate, and next week's slots are allocated by Thompson sampling: pillars
that have earned intent get more slots, untested pillars still get tried.

Reward is buying intent (link clicks, DMs, buying comments) plus attributed
leads, never likes. A pillar that entertains but never sells loses slots.
"""

from __future__ import annotations

import random
import sqlite3
from collections import Counter
from dataclasses import dataclass
from datetime import datetime

from .library import RenderedPost, eligible, load_templates, render

LEAD_WEIGHT = 3  # one captured lead counts as this many intent signals
PRIOR_STRENGTH = 2000  # prior worth this many people reached


@dataclass
class PillarStat:
    pillar: str
    posts: int
    reach: int
    engagements: int
    intent: int
    leads: int
    intent_per_1k: float        # observed
    credible_per_1k: float      # shrunk towards the agent's pooled rate


def pillar_stats(conn: sqlite3.Connection, agent_id: str, start: datetime,
                 end: datetime) -> list[PillarStat]:
    s, e = start.isoformat(), end.isoformat()
    rows = conn.execute(
        """SELECT p.pillar, COUNT(*) posts, SUM(p.reach) reach,
                  SUM(p.likes+p.comments+p.shares+p.saves) eng,
                  SUM(p.link_clicks + p.dms) clicks_dms,
                  SUM((SELECT COUNT(*) FROM comments c WHERE c.agent_id=p.agent_id
                       AND c.platform=p.platform AND c.post_id=p.post_id
                       AND c.intent_label IN ('hot','warm'))) buying,
                  SUM((SELECT COUNT(*) FROM leads l WHERE l.agent_id=p.agent_id
                       AND l.source_post_id=p.post_id)) leads
           FROM posts p WHERE p.agent_id=? AND p.posted_at>=? AND p.posted_at<?
           GROUP BY p.pillar""", (agent_id, s, e)).fetchall()
    tot_reach = sum(r["reach"] or 0 for r in rows)
    tot_int = sum((r["clicks_dms"] or 0) + (r["buying"] or 0) + LEAD_WEIGHT * (r["leads"] or 0)
                  for r in rows)
    pooled = (tot_int / tot_reach) if tot_reach else 0.002
    out = []
    for r in rows:
        reach = r["reach"] or 0
        intent = (r["clicks_dms"] or 0) + (r["buying"] or 0)
        reward = intent + LEAD_WEIGHT * (r["leads"] or 0)
        cred = (reward + pooled * PRIOR_STRENGTH) / (reach + PRIOR_STRENGTH)
        out.append(PillarStat(r["pillar"] or "untagged", r["posts"], reach, r["eng"] or 0,
                              intent, r["leads"] or 0,
                              round(1000 * reward / reach, 2) if reach else 0.0,
                              round(1000 * cred, 2)))
    return sorted(out, key=lambda p: p.credible_per_1k, reverse=True)


def objection_count(conn: sqlite3.Connection, agent_id: str, start: datetime,
                    end: datetime) -> int:
    return conn.execute(
        """SELECT COUNT(*) FROM comments WHERE agent_id=? AND intent_label='objection'
           AND created_at>=? AND created_at<?""",
        (agent_id, start.isoformat(), end.isoformat())).fetchone()[0]


ALL_PILLARS = ["education", "myth_busting", "claims_story", "testimonial", "seasonal",
               "product_spotlight", "offer", "engagement", "personal_brand"]


def allocate(stats: list[PillarStat], n_posts: int, rng: random.Random,
             draws: int = 4000) -> Counter:
    """Thompson-sampling allocation of n_posts across pillars."""
    pooled_reach = sum(p.reach for p in stats)
    pooled_reward = sum(p.intent + LEAD_WEIGHT * p.leads for p in stats)
    pooled_rate = max(pooled_reward / pooled_reach, 1e-4) if pooled_reach else 0.002
    by = {p.pillar: p for p in stats}
    params = {}
    for pillar in ALL_PILLARS:
        p = by.get(pillar)
        succ = (p.intent + LEAD_WEIGHT * p.leads) if p else 0
        trials = p.reach if p else 0
        a = pooled_rate * PRIOR_STRENGTH + succ
        b = (1 - pooled_rate) * PRIOR_STRENGTH + max(trials - succ, 0)
        params[pillar] = (a, b)
    wins = Counter()
    for _ in range(draws):
        best = max(params, key=lambda k: rng.betavariate(*params[k]))
        wins[best] += 1
    # Largest-remainder rounding of win shares into slots.
    shares = {k: n_posts * wins[k] / draws for k in params}
    alloc = Counter({k: int(v) for k, v in shares.items()})
    rem = n_posts - sum(alloc.values())
    for k, _ in sorted(shares.items(), key=lambda kv: kv[1] - int(kv[1]), reverse=True)[:rem]:
        alloc[k] += 1
    return +alloc


def weekly_plan(conn: sqlite3.Connection, agent_id: str, start: datetime, end: datetime,
                n_posts: int = 5, month: int | None = None, platform: str = "instagram",
                base_url: str | None = None, seed: int = 7) -> tuple[list[RenderedPost], dict]:
    rng = random.Random(seed)
    agent = dict(conn.execute("SELECT * FROM agents WHERE agent_id=?", (agent_id,)).fetchone())
    products = {p.strip() for p in (agent.get("products") or "").split(",") if p.strip()}
    month = month or end.month
    stats = pillar_stats(conn, agent_id, start, end)
    alloc = allocate(stats, n_posts, rng)
    reasons: dict = {"allocation": dict(alloc), "forced": []}

    templates = load_templates()

    def force(pillar: str, why: str):
        if alloc.get(pillar) or not alloc or sum(alloc.values()) < 2:
            return
        if not eligible(templates, products, month, pillar):
            return
        forced = {f.split(":")[0] for f in reasons["forced"]}
        candidates = [k for k in alloc if alloc[k] > 0 and k not in forced]
        if not candidates:
            return
        drop = max(candidates, key=lambda k: alloc[k])
        alloc[drop] -= 1
        alloc[pillar] = alloc.get(pillar, 0) + 1
        reasons["forced"].append(f"{pillar}: {why}")

    if objection_count(conn, agent_id, start, end) >= 3:
        force("myth_busting", "your comments show repeated objections; answer them publicly")
    force("seasonal", f"there is a seasonal hook for month {month}")
    alloc = +alloc
    reasons["allocation"] = dict(alloc)

    used_recently = {r[0] for r in conn.execute(
        "SELECT caption FROM posts WHERE agent_id=? AND posted_at>=?",
        (agent_id, start.isoformat())) if r[0]}

    plan: list[RenderedPost] = []
    picked: set[str] = set()
    for pillar, k in alloc.most_common():
        pool = [t for t in eligible(templates, products, month, pillar)
                if t["id"] not in picked and t["hook"] not in used_recently]
        rng.shuffle(pool)
        # Prefer templates for products the agent actually sells over generic ones.
        pool.sort(key=lambda t: 0 if t.get("product") in products else 1)
        for t in pool[:k]:
            picked.add(t["id"])
            plan.append(render(t, agent, platform, base_url))
    reasons["pillar_stats"] = stats
    return plan, reasons
