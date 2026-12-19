"""The handoff sequence: get the agent on the lead fast, and keep the funnel data honest.

When a consenting lead is handed off, three kinds of step are scheduled:

  t+0        lead_ack        lead gets a WhatsApp message naming the agent, with a
                             "Chat with your agent" button (wa.me link to the agent)
  t+0        agent_alert     agent gets the lead's name, product, source and phone,
                             a "Chat with lead" button and Called / No answer /
                             Not interested buttons
  t+60, 240  agent_reminder  only if the lead is still not marked contacted

The agent's button tap comes back through the webhook and writes
`first_contact_at` (or `lost_at`) on the lead. That closes the loop: the
follow-up step of the funnel is measured by the agent's own taps instead of
whatever they remember to log.

Every step re-checks its conditions when it runs (consent, opt-out, already
contacted, quiet hours, frequency cap), so the schedule can be built eagerly.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from datetime import datetime, timedelta

from ..funnel import _parse
from . import templates as T
from .client import CloudClient, WAError
from .config import WAConfig, now_eat
from .phone import normalize_ke

LEAD_FACING = {"lead_ack"}
AGENT_FACING = {"agent_alert", "agent_reminder"}
CLOSED_STATUSES = {"contacted", "quoted", "won", "lost"}


# ---------------------------------------------------------------- helpers

def first_name(name: str | None, lang: str = "en") -> str:
    if name and name.strip():
        return name.strip().split()[0]
    return "rafiki" if lang == "sw" else "there"


def local_number(wa_id: str | None) -> str:
    return ("0" + wa_id[3:]) if wa_id and wa_id.startswith("254") else (wa_id or "")


def human_age(delta: timedelta) -> str:
    m = int(delta.total_seconds() // 60)
    if m < 60:
        return f"{m} minute{'s' if m != 1 else ''}"
    h = m // 60
    if h < 48:
        return f"{h} hour{'s' if h != 1 else ''}"
    d = h // 24
    return f"{d} days"


def window_open(conn: sqlite3.Connection, wa_id: str, now: datetime) -> bool:
    """True if this person messaged us in the last 24 hours (free-form allowed)."""
    return conn.execute(
        "SELECT 1 FROM wa_messages WHERE wa_id=? AND direction='in' AND created_at>=? LIMIT 1",
        (wa_id, (now - timedelta(hours=24)).isoformat())).fetchone() is not None


def record_out(conn, wamid: str, wa_id: str, role: str, agent_id: str | None,
               lead_id: str | None, kind: str, template: str | None, body: str | None,
               now: datetime, action_id: int | None = None) -> None:
    conn.execute(
        """INSERT OR REPLACE INTO wa_messages (wamid, direction, wa_id, role, agent_id, lead_id,
           kind, template, body, action_id, status, created_at, updated_at)
           VALUES (?, 'out', ?, ?, ?, ?, ?, ?, ?, ?, 'accepted', ?, ?)""",
        (wamid, wa_id, role, agent_id, lead_id, kind, template, body, action_id,
         now.isoformat(), now.isoformat()))


def schedule(conn, agent_id: str, lead_id: str, action: str, due: datetime,
             now: datetime) -> None:
    conn.execute(
        "INSERT INTO wa_actions (agent_id, lead_id, action, due_at, created_at) VALUES (?,?,?,?,?)",
        (agent_id, lead_id, action, due.isoformat(), now.isoformat()))


def cancel_pending(conn, agent_id: str, lead_id: str, reason: str, now: datetime,
                   status: str = "skipped", actions: set[str] | None = None) -> int:
    rows = conn.execute(
        "SELECT id, action FROM wa_actions WHERE agent_id=? AND lead_id=? AND status='pending'",
        (agent_id, lead_id)).fetchall()
    n = 0
    for r in rows:
        if actions is None or r["action"] in actions:
            conn.execute("UPDATE wa_actions SET status=?, reason=?, done_at=? WHERE id=?",
                         (status, reason, now.isoformat(), r["id"]))
            n += 1
    return n


def agent_wa(agent) -> str | None:
    return normalize_ke(agent["whatsapp_phone"]) if agent and agent["whatsapp_phone"] else None


# ---------------------------------------------------------------- channel

class WhatsAppChannel:
    """Plugs into leads.handoff.dispatch: turns a queued lead into a scheduled sequence."""

    name = "whatsapp"

    def __init__(self, conn: sqlite3.Connection, cfg: WAConfig, clock=now_eat):
        self.conn, self.cfg, self.clock = conn, cfg, clock

    def send(self, lead: dict, payload: dict) -> tuple[bool, str]:
        wa = normalize_ke(lead.get("phone"))
        if not wa:
            return False, "phone is not a valid Kenyan mobile number"
        agent = self.conn.execute("SELECT * FROM agents WHERE agent_id=?",
                                  (lead["agent_id"],)).fetchone()
        if not agent_wa(agent) or not agent["wa_opt_in"]:
            return False, "agent has no WhatsApp number or has not opted in to alerts"
        now = self.clock()
        self.conn.execute("UPDATE leads SET wa_id=? WHERE agent_id=? AND lead_id=?",
                          (wa, lead["agent_id"], lead["lead_id"]))
        steps = [("lead_ack", now), ("agent_alert", now)]
        steps += [("agent_reminder", now + timedelta(minutes=m)) for m in self.cfg.reminder_minutes]
        for action, due in steps:
            schedule(self.conn, lead["agent_id"], lead["lead_id"], action, due, now)
        return True, f"scheduled {len(steps)} WhatsApp steps"


# ---------------------------------------------------------------- message builders

def _agent_quick_replies(agent_id: str, lead_id: str) -> list[tuple[int, str]]:
    return [(i, T.make_payload(code, agent_id, lead_id)) for i, code in T.AGENT_QUICK_REPLIES]


def _agent_buttons(agent_id: str, lead_id: str) -> list[tuple[str, str]]:
    titles = {"CALLED": "Called", "NOANSWER": "No answer", "LOST": "Not interested"}
    return [(T.make_payload(code, agent_id, lead_id), titles[code])
            for _, code in T.AGENT_QUICK_REPLIES]


def build_lead_ack(lead, agent, lead_wa: str, a_wa: str, in_window: bool):
    lang = agent["wa_language"] if agent["wa_language"] in ("en", "sw") else "en"
    params = [first_name(lead["name"], lang), T.product_label(lead["product_interest"], lang),
              agent["name"], agent["insurer"] or "their insurer"]
    params = [T.clean_param(p) for p in params]
    name = "kipimo_lead_ack"
    body = T.render_body(name, lang, params)
    if in_window:
        link = ("Ongea na wakala" if lang == "sw" else "Chat with your agent")
        body = f"{body}\n\n{link}: https://wa.me/{a_wa}"
        return T.text_payload(lead_wa, body), "text", name, body
    return T.send_payload(lead_wa, name, lang, params, url_suffix=a_wa), "template", name, body


def build_agent_msg(action: str, lead, agent, lead_wa: str | None, a_wa: str, in_window: bool,
                    now: datetime):
    who = T.clean_param(lead["name"] or "A lead")
    product = T.product_label(lead["product_interest"], "en")
    phone = local_number(lead_wa) or T.clean_param(lead["phone"])
    if action == "agent_alert":
        name = "kipimo_agent_new_lead"
        src = (lead["source_platform"] or "social").replace("_", " ").title()
        params = [who, product, src, phone]
    else:
        name = "kipimo_agent_reminder"
        created = _parse(lead["created_at"]) or now
        params = [who, product, human_age(now - created), phone]
    body = T.render_body(name, "en", params)
    if in_window:
        text = f"{body}\nChat: https://wa.me/{lead_wa}" if lead_wa else body
        return (T.buttons_payload(a_wa, text, _agent_buttons(agent["agent_id"], lead["lead_id"])),
                "interactive", name, text)
    return (T.send_payload(a_wa, name, "en", params, url_suffix=lead_wa or "",
                           quick_reply_payloads=_agent_quick_replies(agent["agent_id"], lead["lead_id"])),
            "template", name, body)


# ---------------------------------------------------------------- runner

def _finish(conn, action_id: int, status: str, reason: str | None, now: datetime,
            wamid: str | None = None) -> str:
    conn.execute("UPDATE wa_actions SET status=?, reason=?, wamid=?, done_at=? WHERE id=?",
                 (status, reason, wamid, now.isoformat(), action_id))
    return status


def _templates_sent_to(conn, wa_id: str, now: datetime) -> int:
    return conn.execute(
        """SELECT COUNT(*) FROM wa_messages WHERE wa_id=? AND direction='out'
           AND kind='template' AND created_at>=?""",
        (wa_id, (now - timedelta(hours=24)).isoformat())).fetchone()[0]


def _run_one(conn, client: CloudClient, cfg: WAConfig, a: dict, now: datetime) -> str:
    lead = conn.execute("SELECT * FROM leads WHERE agent_id=? AND lead_id=?",
                        (a["agent_id"], a["lead_id"])).fetchone()
    agent = conn.execute("SELECT * FROM agents WHERE agent_id=?", (a["agent_id"],)).fetchone()
    if not lead or not agent:
        return _finish(conn, a["id"], "skipped", "lead or agent missing", now)
    if lead["status"] == "opted_out" or not lead["consent_marketing"]:
        return _finish(conn, a["id"], "blocked", "lead opted out or has no consent", now)
    if lead["first_contact_at"] or lead["status"] in CLOSED_STATUSES:
        return _finish(conn, a["id"], "skipped", "lead already contacted", now)

    lead_wa = lead["wa_id"] or normalize_ke(lead["phone"])
    a_wa = agent_wa(agent)
    if not a_wa or not agent["wa_opt_in"]:
        return _finish(conn, a["id"], "blocked", "agent not set up for WhatsApp alerts", now)
    if a["action"] in LEAD_FACING and not lead_wa:
        return _finish(conn, a["id"], "blocked", "lead has no valid WhatsApp number", now)

    created = _parse(lead["created_at"])
    fresh = bool(created) and (now - created) <= timedelta(minutes=cfg.fresh_minutes)
    if cfg.in_quiet_hours(now) and not (fresh and a["action"] in ("lead_ack", "agent_alert")):
        conn.execute("UPDATE wa_actions SET due_at=?, reason='quiet hours' WHERE id=?",
                     (cfg.quiet_ends_at(now).isoformat(), a["id"]))
        return "deferred"

    if a["action"] == "lead_ack":
        in_window = window_open(conn, lead_wa, now)
        if not in_window and _templates_sent_to(conn, lead_wa, now) >= 1:
            return _finish(conn, a["id"], "skipped", "frequency cap: lead had a template today", now)
        payload, kind, tname, body = build_lead_ack(lead, agent, lead_wa, a_wa, in_window)
        to, role = lead_wa, "lead"
    elif a["action"] in AGENT_FACING:
        if a["action"] == "agent_reminder" and conn.execute(
                """SELECT 1 FROM wa_actions WHERE agent_id=? AND lead_id=? AND id<>?
                   AND action IN ('agent_alert','agent_reminder') AND status='done'
                   AND done_at>=?""",
                (a["agent_id"], a["lead_id"], a["id"],
                 (now - timedelta(minutes=30)).isoformat())).fetchone():
            # e.g. two reminders deferred past quiet hours land on the same minute
            return _finish(conn, a["id"], "skipped", "agent alerted in the last 30 minutes", now)
        in_window = window_open(conn, a_wa, now)
        payload, kind, tname, body = build_agent_msg(a["action"], lead, agent, lead_wa, a_wa,
                                                     in_window, now)
        to, role = a_wa, "agent"
    else:
        return _finish(conn, a["id"], "skipped", f"unknown action {a['action']}", now)

    try:
        wamid = client.send(payload)
    except WAError as e:
        attempts = (a["attempts"] or 0) + 1
        if not e.retryable or attempts >= cfg.max_attempts:
            conn.execute("UPDATE wa_actions SET attempts=? WHERE id=?", (attempts, a["id"]))
            return _finish(conn, a["id"], "failed", f"{e.code or ''} {e}".strip(), now)
        conn.execute("UPDATE wa_actions SET attempts=?, due_at=?, reason=? WHERE id=?",
                     (attempts, (now + timedelta(minutes=2 ** attempts)).isoformat(),
                      f"retry after error: {e}", a["id"]))
        return "retry"

    record_out(conn, wamid, to, role, a["agent_id"], a["lead_id"], kind, tname, body, now, a["id"])
    return _finish(conn, a["id"], "done", None, now, wamid)


def run_due(conn: sqlite3.Connection, client: CloudClient, cfg: WAConfig,
            now: datetime | None = None) -> Counter:
    """Run every pending step that is due. Call from cron every minute (`kipimo wa-run`)."""
    now = now or now_eat()
    rows = conn.execute(
        "SELECT * FROM wa_actions WHERE status='pending' AND due_at<=? ORDER BY due_at, id",
        (now.isoformat(),)).fetchall()
    out: Counter = Counter()
    for a in rows:
        out[_run_one(conn, client, cfg, dict(a), now)] += 1
    conn.commit()
    return out


def send_text(conn, client: CloudClient, to: str, body: str, role: str, now: datetime,
              agent_id: str | None = None, lead_id: str | None = None,
              marker: str | None = None) -> str | None:
    """Free-form text, only valid inside the 24h window. Failures are recorded, not raised."""
    try:
        wamid = client.send(T.text_payload(to, body))
    except WAError as e:
        conn.execute(
            """INSERT INTO wa_messages (wamid, direction, wa_id, role, agent_id, lead_id, kind,
               template, body, status, error, created_at) VALUES (?, 'out', ?, ?, ?, ?, 'text',
               ?, ?, 'failed', ?, ?)""",
            (f"failed.{now.timestamp()}.{to}", to, role, agent_id, lead_id, marker, body,
             str(e), now.isoformat()))
        return None
    record_out(conn, wamid, to, role, agent_id, lead_id, "text", marker, body, now)
    return wamid
