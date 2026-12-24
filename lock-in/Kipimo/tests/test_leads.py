import json

from kipimo.db import upsert
from kipimo.leads.attribution import match_keyword, parse_tracking, tracking_link
from kipimo.leads.handoff import NullChannel, dispatch, enqueue


def test_tracking_link_roundtrip():
    url = tracking_link("https://example.com/quote?ref=x", "AG1", "tiktok", "edu-motor-excess")
    q = parse_tracking(url)
    assert q == {"utm_source": "tiktok", "utm_medium": "social",
                 "utm_campaign": "agent_AG1", "utm_content": "edu-motor-excess"}
    assert "ref=x" in url


def test_keyword_match_whole_word():
    kw = {"KARO": "seasonal-karo-education", "HOME": "seasonal-december-home"}
    assert match_keyword("karo please!", kw) == "seasonal-karo-education"
    assert match_keyword("homework", kw) is None


def test_handoff_consent_gate(empty_conn):
    c = empty_conn
    upsert(c, "agents", {"agent_id": "A", "name": "A"})
    upsert(c, "leads", {"agent_id": "A", "lead_id": "1", "created_at": "2026-12-01T10:00:00",
                        "phone": "x", "consent_marketing": 1, "status": "new"})
    upsert(c, "leads", {"agent_id": "A", "lead_id": "2", "created_at": "2026-12-01T10:00:00",
                        "phone": "y", "consent_marketing": 0, "status": "new"})
    upsert(c, "leads", {"agent_id": "A", "lead_id": "3", "created_at": "2026-12-01T10:00:00",
                        "phone": None, "consent_marketing": 1, "status": "new"})
    assert enqueue(c, "A") == {"pending": 1, "blocked_no_consent": 2}
    assert enqueue(c, "A") == {"pending": 0, "blocked_no_consent": 0}  # idempotent
    # lead opts out after queueing: dispatch must not send
    c.execute("UPDATE leads SET consent_marketing=0, status='opted_out' WHERE lead_id='1'")
    assert dispatch(c, NullChannel()) == {"sent": 0, "failed": 0}
    row = c.execute("SELECT status, payload FROM handoff_outbox WHERE lead_id='1'").fetchone()
    assert row["status"] == "blocked_no_consent"
    assert json.loads(row["payload"])["lead_id"] == "1"
