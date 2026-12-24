"""Product and content-pillar taxonomy, with English, Swahili and Sheng cues.

Keyword tagging is deliberately simple and auditable. It is good enough to tag
an agent's back catalogue so pillar-level analytics work from day one; swap in
a trained classifier once there are a few thousand hand-labelled posts.
"""

from __future__ import annotations

import re

PRODUCTS: dict[str, list[str]] = {
    "motor": ["motor", "car", "vehicle", "gari", "matatu", "boda", "comprehensive",
              "third party", "tpo", "accident", "ajali", "windscreen", "nduthi"],
    "medical": ["medical", "health", "hospital", "afya", "inpatient", "outpatient",
                "maternity", "sha", "hospitali", "dental", "optical", "cover ya hospitali"],
    "life": ["life cover", "life insurance", "maisha", "term life", "whole life",
             "family protection"],
    "education": ["education", "school fees", "karo", "elimu", "university", "college"],
    "last_expense": ["last expense", "funeral", "burial", "mazishi", "matanga"],
    "travel": ["travel", "visa", "safari", "trip", "flight"],
    "wiba": ["wiba", "work injury", "employees", "workmen", "staff injury"],
    "home": ["home", "domestic package", "house", "nyumba", "fire", "moto", "burglary",
             "wizi wa nyumba", "contents"],
    "business": ["business", "sme", "shop", "duka", "stock", "biashara", "public liability"],
    "pension": ["pension", "retirement", "uzeeni", "kustaafu"],
}

PILLARS: dict[str, list[str]] = {
    "education": ["what is", "how does", "explained", "did you know", "unajua", "tip",
                  "jinsi ya", "maana ya", "excess", "deductible", "premium means"],
    "myth_busting": ["myth", "fact", "uongo", "ukweli", "they say", "wanasema",
                     "hawalipi", "don't pay"],
    "claims_story": ["claim", "claimed", "paid out", "walilipwa", "compensation",
                     "story", "client of mine"],
    "testimonial": ["testimonial", "review", "thank you", "asante", "happy client"],
    "seasonal": ["rainy season", "mvua", "december", "easter", "back to school",
                 "january", "festive", "holiday", "sikukuu"],
    "offer": ["quote", "bei", "price", "discount", "offer", "instalment", "pay monthly",
              "lipa pole pole", "ipf"],
    "engagement": ["which would you", "comment", "tag a", "poll", "vote", "unaonaje",
                   "share with"],
    "personal_brand": ["my journey", "behind the scenes", "about me", "my why",
                       "day in the life", "meet me"],
}


def _score(text: str, vocab: dict[str, list[str]]) -> tuple[str | None, int]:
    t = text.lower()
    best, best_hits = None, 0
    for key, cues in vocab.items():
        hits = sum(1 for c in cues if re.search(r"(?<!\w)" + re.escape(c) + r"(?!\w)", t))
        if hits > best_hits:
            best, best_hits = key, hits
    return best, best_hits


def tag_product(text: str | None) -> str | None:
    if not text:
        return None
    return _score(text, PRODUCTS)[0]


def tag_pillar(text: str | None) -> str:
    if not text:
        return "untagged"
    key, _ = _score(text, PILLARS)
    return key or "product_spotlight"
