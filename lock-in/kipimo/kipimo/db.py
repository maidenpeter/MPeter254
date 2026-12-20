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

-- WhatsApp layer. Every message in or out, keyed by WhatsApp message id
-- (wamid). `body` is personal data. Timestamps are naive EAT like the rest.
CREATE TABLE IF NOT EXISTS wa_messages (
    wamid       TEXT PRIMARY KEY,
    direction   TEXT NOT NULL,       -- out | in
    wa_id       TEXT NOT NULL,       -- the other party, digits only, e.g. 2547XXXXXXXX
    role        TEXT,                -- lead | agent | unknown
    agent_id    TEXT,
    lead_id     TEXT,
    kind        TEXT,                -- template | text | interactive | button
    template    TEXT,
    body        TEXT,
    action_id   INTEGER,
    status      TEXT,                -- accepted | sent | delivered | read | failed | received
    error       TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT
);

-- Scheduled steps of each lead's handoff sequence. Conditions are re-checked
-- when a step runs, so a reminder for a lead who was called in the meantime
-- is skipped, not sent.
CREATE TABLE IF NOT EXISTS wa_actions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id    TEXT NOT NULL,
    lead_id     TEXT NOT NULL,
    action      TEXT NOT NULL,       -- lead_ack | agent_alert | agent_reminder
    due_at      TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'pending',  -- pending | done | skipped | blocked | failed
    attempts    INTEGER DEFAULT 0,
    reason      TEXT,
    wamid       TEXT,
    created_at  TEXT,
    done_at     TEXT
);

-- Dashboard logins. An agent account sees only its own agent_id; admin sees all.
-- Passwords are scrypt hashes; sessions store a hash of the cookie token, never the token.
CREATE TABLE IF NOT EXISTS users (
    username     TEXT PRIMARY KEY,
    pw_hash      TEXT NOT NULL,
    role         TEXT NOT NULL CHECK (role IN ('admin', 'agent')),
    agent_id     TEXT,
    created_at   TEXT,
    failed       INTEGER DEFAULT 0,  -- consecutive failed logins
    locked_until TEXT
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash  TEXT PRIMARY KEY,
    username    TEXT NOT NULL,
    created_at  TEXT,
    expires_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_wa_msgs_party ON wa_messages(wa_id, direction, created_at);
CREATE INDEX IF NOT EXISTS ix_wa_actions_due ON wa_actions(status, due_at);
CREATE INDEX IF NOT EXISTS ix_posts_agent_time ON posts(agent_id, posted_at);
CREATE INDEX IF NOT EXISTS ix_leads_agent_time ON leads(agent_id, created_at);
CREATE INDEX IF NOT EXISTS ix_comments_post ON comments(agent_id, post_id);
"""


# Columns added after v0.1. connect() adds any that an older database lacks.
MIGRATIONS = [
    ("agents", "whatsapp_phone", "TEXT"),            # agent's own WhatsApp number
    ("agents", "wa_opt_in", "INTEGER DEFAULT 0"),    # agent agreed to lead alerts on WhatsApp
    ("agents", "wa_language", "TEXT DEFAULT 'en'"),  # language for lead-facing templates: en | sw
    ("leads", "wa_id", "TEXT"),                      # normalised WhatsApp id, set at handoff
]


def _migrate(conn: sqlite3.Connection) -> None:
    for table, col, ddl in MIGRATIONS:
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if col not in have:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_leads_wa ON leads(wa_id)")
    conn.commit()


def connect(path: str | Path = "kipimo.db") -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def upsert(conn: sqlite3.Connection, table: str, row: dict) -> None:
    cols = list(row)
    placeholders = ", ".join("?" for _ in cols)
    sql = f"INSERT OR REPLACE INTO {table} ({', '.join(cols)}) VALUES ({placeholders})"
    conn.execute(sql, [row[c] for c in cols])
