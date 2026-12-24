import random
from datetime import datetime, timedelta

from kipimo.content.recommend import PillarStat, allocate, weekly_plan


def test_allocation_sums_and_favours_winner():
    stats = [PillarStat("claims_story", 6, 12000, 500, 60, 6, 6.5, 6.0),
             PillarStat("personal_brand", 6, 12000, 600, 5, 0, 0.4, 0.6)]
    alloc = allocate(stats, 5, random.Random(1))
    assert sum(alloc.values()) == 5
    assert alloc["claims_story"] > alloc.get("personal_brand", 0)


def test_weekly_plan_december(demo_conn):
    end = datetime(2026, 12, 16)
    plan, why = weekly_plan(demo_conn, "DEMO-A", end - timedelta(days=30), end, n_posts=5)
    assert len(plan) == 5
    assert all(p.publishable for p in plan)
    assert any(p.pillar == "seasonal" for p in plan)
    # only products the agent sells, or product-neutral templates
    sells = {"motor", "medical", "last_expense", "home"}
    assert all(p.product in sells or p.product is None for p in plan)
    assert len({p.template_id for p in plan}) == 5
