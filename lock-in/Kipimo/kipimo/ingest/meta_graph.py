"""Instagram professional-account ingestion via the Meta Graph API.

Status: written against Meta's public docs, NOT yet run against a live account.
Before production:

* Agents need an Instagram Business or Creator account linked to a Facebook
  Page. Personal Facebook profiles have no insights API at all.
* The app needs Meta App Review for insights permissions (instagram_basic,
  instagram_manage_insights, instagram_manage_comments, pages_read_engagement)
  and business verification. Budget weeks, not days.
* Meta deprecated `impressions` and `plays` on Instagram media in v22.0
  (effective for all versions from 21 April 2025) in favour of `views`.
  Metric names keep moving: check the Instagram Platform changelog and set
  MEDIA_METRICS accordingly. The API version is configurable for that reason.
* Timestamps are converted to naive EAT, the convention across Kipimo.
* Comment author usernames are personal data. Store them only to reply, and
  apply the same retention as leads.

Shortcut worth considering: a social-analytics aggregator with an API
(several connect Instagram, Facebook, TikTok and LinkedIn) can stand in until
our own App Review clears.
"""

from __future__ import annotations

import json
import os
import sqlite3
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Callable

from ..content.taxonomy import tag_pillar, tag_product
from ..db import upsert
from ..leads.intent import classify

EAT = timezone(timedelta(hours=3))
GRAPH_VERSION = os.environ.get("KIPIMO_GRAPH_VERSION", "v23.0")
BASE = f"https://graph.facebook.com/{GRAPH_VERSION}"
MEDIA_FIELDS = "id,caption,media_type,media_product_type,timestamp,permalink,like_count,comments_count"
MEDIA_METRICS = os.environ.get("KIPIMO_IG_MEDIA_METRICS",
                               "reach,views,saved,shares,total_interactions")

Fetch = Callable[[str], dict]


def _to_eat(ts: str | None) -> str:
    """Graph timestamps look like 2026-12-01T10:00:00+0000. Kipimo stores naive EAT."""
    if not ts:
        return ""
    dt = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S%z")
    return dt.astimezone(EAT).replace(tzinfo=None).isoformat()


def _http_get(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=30) as resp:  # noqa: S310 (fixed host)
        return json.loads(resp.read().decode("utf-8"))


def _url(path: str, token: str, **params) -> str:
    params["access_token"] = token
    return f"{BASE}/{path}?{urllib.parse.urlencode(params)}"


FORMAT_MAP = {"IMAGE": "image", "CAROUSEL_ALBUM": "carousel", "VIDEO": "video",
              "REELS": "reel", "STORY": "story"}


def sync_instagram(conn: sqlite3.Connection, agent_id: str, ig_user_id: str, token: str,
                   limit: int = 50, fetch: Fetch = _http_get,
                   with_comments: bool = True) -> dict[str, int]:
    media = fetch(_url(f"{ig_user_id}/media", token, fields=MEDIA_FIELDS, limit=limit))
    n_posts = n_comments = 0
    for m in media.get("data", []):
        ins = fetch(_url(f"{m['id']}/insights", token, metric=MEDIA_METRICS))
        metrics = {d["name"]: (d.get("values") or [{}])[0].get("value", 0)
                   for d in ins.get("data", [])}
        caption = m.get("caption") or ""
        product_type = m.get("media_product_type")
        fmt = FORMAT_MAP.get(product_type if product_type in ("REELS", "STORY")
                             else m.get("media_type"), "image")
        upsert(conn, "posts", {
            "agent_id": agent_id, "platform": "instagram", "post_id": m["id"],
            "posted_at": _to_eat(m.get("timestamp")),
            "format": fmt, "pillar": tag_pillar(caption), "product": tag_product(caption),
            "caption": caption, "reach": int(metrics.get("reach", 0)),
            "views": int(metrics.get("views", 0)), "likes": int(m.get("like_count", 0)),
            "comments": int(m.get("comments_count", 0)),
            "shares": int(metrics.get("shares", 0)), "saves": int(metrics.get("saved", 0)),
            "link_clicks": 0, "profile_visits": 0, "dms": 0, "source": "meta_graph"})
        n_posts += 1
        if with_comments and m.get("comments_count"):
            cm = fetch(_url(f"{m['id']}/comments", token, fields="id,text,timestamp,username"))
            for c in cm.get("data", []):
                res = classify(c.get("text", ""))
                upsert(conn, "comments", {
                    "agent_id": agent_id, "platform": "instagram", "post_id": m["id"],
                    "comment_id": c["id"], "created_at": _to_eat(c.get("timestamp")),
                    "author_handle": c.get("username"), "text": c.get("text"),
                    "intent_label": res.label, "intent_score": res.score,
                    "product_guess": res.product})
                n_comments += 1
    conn.commit()
    return {"posts": n_posts, "comments": n_comments}
