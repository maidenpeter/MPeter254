"""SQLite storage. One file per deployment; every table is keyed by agent_id.

Personal data lives in `leads` (name, phone) and `comments` (author_handle, text).
Everything else is aggregate or content. Keep that split: it is what makes
retention, access requests and deletion (Data Protection Act 2019) tractable.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS agents (
    agent_id        TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    insurer         TEXT,            -- principal insurer(s) the agent is licensed to represent
    ira_licence_no  TEXT,
    products        TEXT,            -- comma-separated product keys, see content/taxonomy.py
    county          TEXT,
    followers       INTEGER,         -- latest follower count on main account, optional
    created_at      TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS posts (
    agent_id        TEXT NOT NULL REFERENCES agents(agent_id),
    platform        TEXT NOT NULL,   -- instagram | facebook | tiktok | linkedin | whatsapp_status | x
    post_id         TEXT NOT NULL,
    posted_at       TEXT NOT NULL,   -- ISO 8601
    format          TEXT,            -- image | carousel | reel | video | story | text
    pillar          TEXT,            -- content pillar, auto-tagged if blank
    product         TEXT,            -- product key, auto-tagged if blank
    caption         TEXT,
    reach           INTEGER DEFAULT 0,
    views           INTEGER DEFAULT 0,
    likes           INTEGER DEFAULT 0,
    comments        INTEGER DEFAULT 0,
    shares          INTEGER DEFAULT 0,
    saves           INTEGER DEFAULT 0,
    link_clicks     INTEGER DEFAULT 0,
    profile_visits  INTEGER DEFAULT 0,
    dms             INTEGER DEFAULT 0,  -- conversations started that reference this post
    source          TEXT DEFAULT 'csv', -- csv | meta_graph | manual
    PRIMARY KEY (agent_id, platform, post_id)
);

CREATE TABLE IF NOT EXISTS comments (
    agent_id        TEXT NOT NULL,
    platform        TEXT NOT NULL,
    post_id         TEXT NOT NULL,
    comment_id      TEXT NOT NULL,
    created_at      TEXT,
    author_handle   TEXT,            -- personal data
    text            TEXT,            -- personal data
    intent_label    TEXT,            -- hot | warm | cold | objection | spam
    intent_score    REAL,
    product_guess   TEXT,
    PRIMARY KEY (agent_id, platform, comment_id)
);

CREATE TABLE IF NOT EXISTS leads (
    agent_id          TEXT NOT NULL REFERENCES agents(agent_id),
    lead_id           TEXT NOT NULL,
    created_at        TEXT NOT NULL,
    source_platform   TEXT,
    source_post_id    TEXT,          -- attribution: which post produced this lead
    name              TEXT,          -- personal data
    phone             TEXT,          -- personal data
    product_interest  TEXT,
    consent_marketing INTEGER DEFAULT 0,  -- explicit opt-in to be contacted for marketing
    consent_at        TEXT,
    first_contact_at  TEXT,
    quoted_at         TEXT,
    won_at            TEXT,
    lost_at           TEXT,
    premium_kes       REAL,
    status            TEXT DEFAULT 'new', -- new | contacted | quoted | won | lost | opted_out
    PRIMARY KEY (agent_id, lead_id)
);

-- Outbox for the later WhatsApp layer. Nothing reads it yet: leads are queued
-- here so the handoff can be built without touching analytics.
CREATE TABLE IF NOT EXISTS handoff_outbox (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id    TEXT NOT NULL,
    lead_id     TEXT NOT NULL,
    channel     TEXT NOT NULL,       -- whatsapp (later), sms, email
    payload     TEXT NOT NULL,       -- JSON
    status      TEXT NOT NULL,       -- pending | sent | failed | blocked_no_consent
    reason      TEXT,
    created_at  TEXT DEFAULT (datetime('now')),
    UNIQUE (agent_id, lead_id, channel)
);

CREATE INDEX IF NOT EXISTS ix_posts_agent_time ON posts(agent_id, posted_at);
CREATE INDEX IF NOT EXISTS ix_leads_agent_time ON leads(agent_id, created_at);
CREATE INDEX IF NOT EXISTS ix_comments_post ON comments(agent_id, post_id);
"""


def connect(path: str | Path = "kipimo.db") -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    return conn


def upsert(conn: sqlite3.Connection, table: str, row: dict) -> None:
    cols = list(row)
    placeholders = ", ".join("?" for _ in cols)
    sql = f"INSERT OR REPLACE INTO {table} ({', '.join(cols)}) VALUES ({placeholders})"
    conn.execute(sql, [row[c] for c in cols])
