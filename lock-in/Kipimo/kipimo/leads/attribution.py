"""Attribution: tie every lead back to the post that produced it.

Two mechanisms, use both:
1. Tracking links with UTM parameters (link in bio, stories, Facebook posts).
2. Comment keywords ("Comment KARO"): each template has a unique keyword, so a
   buying comment can be matched to the post even when no link was clicked.

Without attribution an agent sees likes, not which posts make money.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse


def tracking_link(base_url: str, agent_id: str, platform: str, content_id: str,
                  campaign: str | None = None) -> str:
    parsed = urlparse(base_url)
    query = parse_qs(parsed.query)
    query.update({
        "utm_source": [platform],
        "utm_medium": ["social"],
        "utm_campaign": [campaign or f"agent_{agent_id}"],
        "utm_content": [content_id],
    })
    return urlunparse(parsed._replace(query=urlencode(query, doseq=True)))


def parse_tracking(url: str) -> dict[str, str]:
    q = parse_qs(urlparse(url).query)
    return {k: v[0] for k, v in q.items() if k.startswith("utm_")}


def match_keyword(text: str, keywords: dict[str, str]) -> str | None:
    """Return the content id whose CTA keyword appears as a whole word in `text`.

    `keywords` maps KEYWORD -> content id (template or post id).
    """
    for kw, content_id in keywords.items():
        if kw and re.search(r"(?<!\w)" + re.escape(kw) + r"(?!\w)", text, flags=re.IGNORECASE):
            return content_id
    return None
