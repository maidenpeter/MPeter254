"""Lead handoff outbox: the seam between analytics and outbound channels.

`enqueue` queues new leads in `handoff_outbox`; `dispatch` hands pending ones
to a Channel. The WhatsApp channel lives in kipimo/whatsapp (WhatsAppChannel):
it schedules the acknowledgement, agent alert and reminders. "sent" in the
outbox means handed to the channel; per-message status is in wa_messages.

Consent gate: a lead is queued for outbound messaging only if it has an
explicit marketing opt-in (consent_marketing = 1) and a phone number. Leads
without consent are recorded as `blocked_no_consent` so the agent sees them
and can ask for consent in their own reply. Under the Data Protection
(General) Regulations 2021, commercial use needs a lawful basis such as
consent, plus a simple, free opt-out on every message (Part III, regs 14 to 16).
WhatsApp separately requires user opt-in and approved templates for messages
sent outside the 24-hour customer-service window; check Meta's current rules
and pricing when building.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Protocol


class Channel(Protocol):
    name: str

    def send(self, lead: dict, payload: dict) -> tuple[bool, str]: ...


class NullChannel:
    """Sends nothing and reports failure. Useful in tests."""

    name = "whatsapp"

    def send(self, lead: dict, payload: dict) -> tuple[bool, str]:
        return False, "channel not implemented yet"


def enqueue(conn: sqlite3.Connection, agent_id: str, channel: str = "whatsapp",
            lead_id: str | None = None) -> dict[str, int]:
    """Queue new leads (or just `lead_id`) not already in the outbox for `channel`."""
    rows = conn.execute(
        """SELECT * FROM leads WHERE agent_id=? AND status='new'
           AND lead_id NOT IN (SELECT lead_id FROM handoff_outbox
                               WHERE agent_id=? AND channel=?)
           AND (? IS NULL OR lead_id=?)""",
        (agent_id, agent_id, channel, lead_id, lead_id)).fetchall()
    counts = {"pending": 0, "blocked_no_consent": 0}
    for r in rows:
        ok = bool(r["consent_marketing"]) and bool(r["phone"])
        status = "pending" if ok else "blocked_no_consent"
        payload = {
            "lead_id": r["lead_id"], "product_interest": r["product_interest"],
            "source_platform": r["source_platform"], "source_post_id": r["source_post_id"],
        }
        conn.execute(
            """INSERT OR IGNORE INTO handoff_outbox (agent_id, lead_id, channel, payload,
               status, reason) VALUES (?,?,?,?,?,?)""",
            (agent_id, r["lead_id"], channel, json.dumps(payload), status,
             None if ok else "no marketing consent or no phone"))
        counts[status] += 1
    conn.commit()
    return counts


def dispatch(conn: sqlite3.Connection, ch: Channel, limit: int = 50) -> dict[str, int]:
    rows = conn.execute(
        """SELECT o.id AS outbox_id, o.payload, l.* FROM handoff_outbox o
           JOIN leads l ON l.agent_id=o.agent_id AND l.lead_id=o.lead_id
           WHERE o.status='pending' AND o.channel=? LIMIT ?""", (ch.name, limit)).fetchall()
    counts = {"sent": 0, "failed": 0}
    for r in rows:
        # Re-check consent at send time: the lead may have opted out since queueing.
        if not r["consent_marketing"] or r["status"] == "opted_out":
            conn.execute("UPDATE handoff_outbox SET status='blocked_no_consent' WHERE id=?",
                         (r["outbox_id"],))
            continue
        ok, reason = ch.send(dict(r), json.loads(r["payload"]))
        conn.execute("UPDATE handoff_outbox SET status=?, reason=? WHERE id=?",
                     ("sent" if ok else "failed", reason, r["outbox_id"]))
        counts["sent" if ok else "failed"] += 1
    conn.commit()
    return counts
