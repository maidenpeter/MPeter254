"""Score buying intent in comments and DMs (English, Swahili, Sheng).

Labels:
  hot        asking for price/quote, or saying "I want"/"call me": reply within the hour
  warm       asking how it works or for details
  cold       ordinary engagement (praise, tags, emojis)
  objection  distrust or complaint ("hawalipi claims"): not a lead, but gold for
             myth-busting content and for the agent to answer publicly
  spam       links, follow-for-follow, crypto, loan touts

Rule-based on purpose: transparent, fast, needs no training data. The
`classify` contract (text in, IntentResult out) stays the same if a model
replaces it later.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..content.taxonomy import tag_product

HOT = [
    "how much", "price", "pricing", "quote", "quotation", "cost", "premium",
    "bei", "bei gani", "bei ni ngapi", "ngapi", "pesa ngapi", "ni how much",
    "i want", "i need", "nataka", "nahitaji", "interested", "niko interested",
    "call me", "nipigie", "nicall", "inbox me", "dm me", "nitumie", "check inbox",
    "renew", "renewal", "expire", "expiring", "inaisha", "sign me up", "register me",
    "how do i pay", "nilipe aje", "mpesa", "paybill", "instalment", "pole pole",
]
WARM = [
    "details", "more info", "maelezo", "explain", "how does", "inafanya aje",
    "how do i", "nifanye aje", "what about", "does it cover", "inacover",
    "inakaa aje", "requirements", "nisaidie", "help me", "niko na swali",
    "which is better", "difference between", "tofauti",
]
OBJECTION = [
    "scam", "conman", "con men", "wezi", "wizi", "fraud", "hawalipi", "don't pay",
    "dont pay", "never pay", "refused my claim", "rejected", "walikataa", "waste of money",
    "hasara", "insurance ni", "matapeli", "tapeli",
]
SPAM = [
    "http://", "https://", "www.", "follow back", "f4f", "crypto", "forex", "bitcoin",
    "loan in minutes", "mkopo", "dm for promo", "earn ksh", "investment opportunity",
]


@dataclass(frozen=True)
class IntentResult:
    label: str
    score: float          # 0..1, higher means more ready to buy
    product: str | None
    cues: tuple[str, ...]


def _hits(text: str, cues: list[str]) -> list[str]:
    return [c for c in cues if re.search(r"(?<!\w)" + re.escape(c) + r"(?!\w)", text)
            or (c.endswith("://") and c in text) or (c == "www." and c in text)]


def classify(text: str) -> IntentResult:
    t = (text or "").lower().strip()
    if not t:
        return IntentResult("cold", 0.0, None, ())
    spam, obj = _hits(t, SPAM), _hits(t, OBJECTION)
    hot, warm = _hits(t, HOT), _hits(t, WARM)
    product = tag_product(t)

    if spam and not hot:
        return IntentResult("spam", 0.0, None, tuple(spam))
    # Objection wins over warm, but a price question inside a complaint is still a lead.
    if obj and not hot:
        return IntentResult("objection", 0.1, product, tuple(obj))

    score = min(1.0, 0.45 * len(hot) + 0.2 * len(warm)
                + (0.1 if product else 0.0) + (0.05 if "?" in t else 0.0))
    if hot:
        score = max(score, 0.7)
        label = "hot"
    elif warm:
        score = max(min(score, 0.69), 0.4)
        label = "warm"
    else:
        score = min(score, 0.2)
        label = "cold"
    return IntentResult(label, round(score, 2), product, tuple(hot + warm))
