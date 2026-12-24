"""SYNTHETIC demo data. Not real agents, insurers, clients or results.

Three fictional agents, each built with a different weak point, so the funnel
diagnosis can be checked against a known answer:

  DEMO-A  good reach and calls to action, slow follow-up       -> follow_up
  DEMO-B  good reach and engagement, no calls to action         -> intent
  DEMO-C  strong selling once a lead arrives, barely posts      -> reach
"""

from __future__ import annotations

import csv
import math
import random
from datetime import datetime, timedelta
from pathlib import Path

from .content.library import load_templates

AGENTS = [
    {"agent_id": "DEMO-A", "name": "Demo Agent A", "insurer": "Example General Insurance",
     "ira_licence_no": "", "products": "motor,medical,last_expense,home",
     "county": "Nakuru", "followers": 4200},
    {"agent_id": "DEMO-B", "name": "Demo Agent B", "insurer": "Example Life Assurance",
     "ira_licence_no": "", "products": "medical,life,education",
     "county": "Kisumu", "followers": 6100},
    {"agent_id": "DEMO-C", "name": "Demo Agent C", "insurer": "Example General Insurance",
     "ira_licence_no": "", "products": "motor,business,wiba",
     "county": "Uasin Gishu", "followers": 900},
]

# Per-agent generating parameters.
PROFILE = {
    #           posts/wk, mean reach, eng rate, intent/eng, capture, follow-up, hrs to call, quote, close
    "DEMO-A": dict(ppw=5, reach=1500, eng=0.045, intent=0.08, capture=0.35, follow=0.40,
                   delay_h=30, quote=0.55, close=0.30),
    "DEMO-B": dict(ppw=5, reach=1800, eng=0.050, intent=0.008, capture=0.35, follow=0.92,
                   delay_h=1.5, quote=0.55, close=0.28),
    "DEMO-C": dict(ppw=1, reach=350, eng=0.045, intent=0.08, capture=0.40, follow=0.95,
                   delay_h=0.8, quote=0.65, close=0.35),
}

PILLAR_MULT = {  # relative buying intent by pillar, so the recommender has signal to find
    "education": 1.0, "myth_busting": 1.3, "claims_story": 1.6, "testimonial": 1.1,
    "seasonal": 1.4, "product_spotlight": 1.2, "offer": 1.5, "engagement": 0.6,
    "personal_brand": 0.5,
}

COMMENTS = {
    "hot": ["Bei ni ngapi?", "How much for comprehensive on a Probox?", "Niko interested, nipigie",
            "Inbox me the quote please", "Nataka cover ya hospitali for my family",
            "My cover is expiring next week, can you renew it?", "How do I pay, kuna paybill?"],
    "warm": ["Inafanya aje?", "Does it cover maternity?", "More details please",
             "Tofauti ni gani na hii ingine?", "Niko na swali kuhusu excess"],
    "cold": ["Well explained", "Asante for this", "Great info", "Very true", "Nice one"],
    "objection": ["Insurance hawalipi claims", "Walikataa claim yangu last year, wezi tu",
                  "Waste of money honestly"],
    "spam": ["Earn KSh 5000 daily, DM for promo", "Follow back for follow back"],
}
PREMIUM_RANGE_KES = {  # synthetic, for demo totals only
    "motor": (25000, 90000), "medical": (20000, 120000), "life": (12000, 60000),
    "education": (24000, 120000), "last_expense": (3000, 12000), "home": (8000, 30000),
    "business": (15000, 80000), "wiba": (10000, 60000), None: (10000, 40000),
}


def _poisson(rng: random.Random, lam: float) -> int:
    if lam <= 0:
        return 0
    if lam > 50:
        return max(0, int(rng.gauss(lam, math.sqrt(lam))))
    L, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= L:
            return k
        k += 1


def generate(out_dir: str | Path, end: datetime = datetime(2026, 12, 15, 20, 0),
             days: int = 90, seed: int = 42) -> Path:
    rng = random.Random(seed)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    templates = load_templates()
    posts, comments, leads = [], [], []
    start = end - timedelta(days=days)

    for agent in AGENTS:
        aid, prof = agent["agent_id"], PROFILE[agent["agent_id"]]
        products = set(agent["products"].split(","))
        pool = [t for t in templates if not t.get("product") or t["product"] in products]
        n_posts = _poisson(rng, prof["ppw"] * days / 7)
        for i in range(n_posts):
            t = rng.choice(pool)
            ts = start + timedelta(seconds=rng.uniform(0, days * 86400))
            platform = rng.choice(["instagram", "instagram", "facebook", "tiktok"])
            reach = max(20, int(rng.lognormvariate(math.log(prof["reach"]), 0.6)))
            eng_n = _poisson(rng, reach * prof["eng"])
            likes = int(eng_n * 0.75)
            n_comments = int(eng_n * 0.12)
            shares = int(eng_n * 0.06)
            saves = eng_n - likes - n_comments - shares
            mult = PILLAR_MULT.get(t["pillar"], 1.0)
            intent_n = _poisson(rng, eng_n * prof["intent"] * mult)
            clicks = int(intent_n * 0.5)
            dms = int(intent_n * 0.3)
            buying_comments = intent_n - clicks - dms
            n_comments = max(n_comments, buying_comments)
            saves = max(0, eng_n - likes - n_comments - shares)
            post_id = f"{aid}-P{i:03d}"
            posts.append({
                "agent_id": aid, "platform": platform, "post_id": post_id,
                "posted_at": ts.isoformat(timespec="seconds"), "format": t["format"],
                "pillar": t["pillar"], "product": t.get("product") or "",
                "caption": f"{t['hook']} {t['body']}", "reach": reach, "views": int(reach * 1.4),
                "likes": likes, "comments": n_comments, "shares": shares, "saves": saves,
                "link_clicks": clicks, "profile_visits": int(reach * 0.02), "dms": dms,
                "source": "synthetic"})

            labels = (["hot"] * buying_comments
                      + rng.choices(["cold", "warm", "objection", "spam"],
                                    weights=[70, 15, 10, 5],
                                    k=max(0, n_comments - buying_comments)))
            for j, lab in enumerate(labels):
                cts = ts + timedelta(hours=rng.uniform(0.2, 48))
                comments.append({
                    "agent_id": aid, "platform": platform, "post_id": post_id,
                    "comment_id": f"{post_id}-C{j:03d}",
                    "created_at": cts.isoformat(timespec="seconds"),
                    "author_handle": f"synthetic_user_{rng.randint(1000, 9999)}",
                    "text": rng.choice(COMMENTS[lab])})

            for _ in range(_poisson(rng, intent_n * prof["capture"])):
                created = ts + timedelta(hours=rng.uniform(0.5, 72))
                if created > end:
                    continue
                lid = f"{aid}-L{len([l for l in leads if l['agent_id'] == aid]):04d}"
                consent = rng.random() < 0.7
                row = {"agent_id": aid, "lead_id": lid,
                       "created_at": created.isoformat(timespec="seconds"),
                       "source_platform": platform, "source_post_id": post_id,
                       "name": f"Synthetic Lead {lid}", "phone": f"SYN-{lid}",
                       "product_interest": t.get("product") or rng.choice(sorted(products)),
                       "consent_marketing": int(consent),
                       "consent_at": created.isoformat(timespec="seconds") if consent else "",
                       "first_contact_at": "", "quoted_at": "", "won_at": "", "lost_at": "",
                       "premium_kes": "", "status": "new"}
                if rng.random() < prof["follow"]:
                    fc = created + timedelta(hours=rng.expovariate(1 / prof["delay_h"]))
                    if fc <= end:
                        row["first_contact_at"] = fc.isoformat(timespec="seconds")
                        row["status"] = "contacted"
                        if rng.random() < prof["quote"]:
                            q = fc + timedelta(hours=rng.uniform(1, 72))
                            if q <= end:
                                row["quoted_at"] = q.isoformat(timespec="seconds")
                                row["status"] = "quoted"
                                if rng.random() < prof["close"]:
                                    w = q + timedelta(days=rng.uniform(1, 10))
                                    if w <= end:
                                        lo, hi = PREMIUM_RANGE_KES.get(
                                            row["product_interest"], PREMIUM_RANGE_KES[None])
                                        row["won_at"] = w.isoformat(timespec="seconds")
                                        row["premium_kes"] = round(rng.uniform(lo, hi), -2)
                                        row["status"] = "won"
                leads.append(row)

    for name, rows in (("agents", AGENTS), ("posts", posts), ("comments", comments),
                       ("leads", leads)):
        with open(out / f"{name}.csv", "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
    return out
