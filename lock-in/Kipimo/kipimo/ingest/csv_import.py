"""Import agents, posts, comments and leads from canonical CSV files.

CSV is the first ingestion path on purpose. Most Kenyan agents sell from
personal Facebook profiles, WhatsApp Status and TikTok, none of which expose
per-post insights through an API to third parties. Exports from Meta Business
Suite or TikTok analytics, or a weekly manual sheet, map onto these columns.
See data/sample/ for the exact headers.
"""

from __future__ import annotations

import csv
import sqlite3
from pathlib import Path

from ..content.taxonomy import tag_pillar, tag_product
from ..db import upsert
from ..leads.intent import classify

INT_COLS = {"reach", "views", "likes", "comments", "shares", "saves", "link_clicks",
            "profile_visits", "dms", "followers", "consent_marketing", "wa_opt_in"}
FLOAT_COLS = {"premium_kes"}


def _clean(row: dict) -> dict:
    out = {}
    for k, v in row.items():
        k = k.strip()
        v = v.strip() if isinstance(v, str) else v
        if v == "":
            v = None
        elif k in INT_COLS:
            v = int(float(v))
        elif k in FLOAT_COLS:
            v = float(v)
        out[k] = v
    return out


def _read(path: Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8-sig") as fh:
        return [_clean(r) for r in csv.DictReader(fh)]


def import_agents(conn: sqlite3.Connection, path: Path) -> int:
    rows = _read(path)
    for r in rows:
        upsert(conn, "agents", r)
    conn.commit()
    return len(rows)


def import_posts(conn: sqlite3.Connection, path: Path) -> int:
    rows = _read(path)
    for r in rows:
        if not r.get("pillar"):
            r["pillar"] = tag_pillar(r.get("caption"))
        if not r.get("product"):
            r["product"] = tag_product(r.get("caption"))
        for c in ("reach", "views", "likes", "comments", "shares", "saves",
                  "link_clicks", "profile_visits", "dms"):
            r[c] = r.get(c) or 0
        upsert(conn, "posts", r)
    conn.commit()
    return len(rows)


def import_comments(conn: sqlite3.Connection, path: Path) -> int:
    rows = _read(path)
    for r in rows:
        res = classify(r.get("text") or "")
        r["intent_label"] = res.label
        r["intent_score"] = res.score
        r["product_guess"] = res.product
        upsert(conn, "comments", r)
    conn.commit()
    return len(rows)


def import_leads(conn: sqlite3.Connection, path: Path) -> int:
    rows = _read(path)
    for r in rows:
        r["consent_marketing"] = r.get("consent_marketing") or 0
        upsert(conn, "leads", r)
    conn.commit()
    return len(rows)


def import_folder(conn: sqlite3.Connection, folder: str | Path) -> dict[str, int]:
    """Import whichever of agents/posts/comments/leads.csv exist in `folder`."""
    folder = Path(folder)
    counts = {}
    for name, fn in (("agents", import_agents), ("posts", import_posts),
                     ("comments", import_comments), ("leads", import_leads)):
        p = folder / f"{name}.csv"
        if p.exists():
            counts[name] = fn(conn, p)
    return counts
