"""Webhook: what comes back from WhatsApp.

Handles:
* agent button taps (Called / No answer / Not interested), accepted only from
  the agent's own registered number;
* STOP from anyone: consent withdrawn, all pending steps for that number stopped;
* lead replies: forwarded to the agent, one auto-reply per 24 hours to the lead;
* delivery statuses: sent, delivered, read, failed.

Security: every POST must carry a valid X-Hub-Signature-256 (HMAC-SHA256 of the
raw body with the app secret). With no app secret configured, every POST is
rejected. Duplicate deliveries (Meta retries) are processed once.

Serve it behind HTTPS: Meta only delivers webhooks to a public HTTPS URL.
`make_app` returns a plain WSGI app, so any WSGI server works.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
from collections import Counter
from datetime import datetime, timedelta
from typing import Callable
from urllib.parse import parse_qs

from . import templates as T
from .client import CloudClient, WAError
from .config import WAConfig, from_epoch, now_eat
from .phone import normalize_ke
from .sequence import (agent_wa, cancel_pending, local_number, record_out, schedule, send_text,
                       window_open)

STOP_WORDS = {"STOP", "ACHA", "SIMAMISHA", "UNSUBSCRIBE", "CANCEL", "STOP ALL"}
STATUS_RANK = {"accepted": 0, "sent": 1, "delivered": 2, "read": 3}


def verify_signature(raw: bytes, header: str | None, app_secret: str) -> bool:
    if not app_secret or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header[len("sha256="):].strip().lower())


def verify_subscription(params: dict[str, str], verify_token: str) -> str | None:
    """GET handshake when the webhook is registered. Returns the challenge or None."""
    if (params.get("hub.mode") == "subscribe" and verify_token
            and hmac.compare_digest(params.get("hub.verify_token", ""), verify_token)):
        return params.get("hub.challenge", "")
    return None


# ---------------------------------------------------------------- routing

def _find_agent(conn, wa_id: str):
    for a in conn.execute("SELECT * FROM agents WHERE whatsapp_phone IS NOT NULL"):
        if normalize_ke(a["whatsapp_phone"]) == wa_id:
            return a
    return None


def _find_lead(conn, wa_id: str):
    return conn.execute("SELECT * FROM leads WHERE wa_id=? ORDER BY created_at DESC LIMIT 1",
                        (wa_id,)).fetchone()


def _status(conn, st: dict, now: datetime) -> str:
    row = conn.execute("SELECT status FROM wa_messages WHERE wamid=?", (st.get("id"),)).fetchone()
    if not row:
        return "status_unknown_message"
    new = st.get("status")
    if new == "failed":
        e = (st.get("errors") or [{}])[0]
        conn.execute("UPDATE wa_messages SET status='failed', error=?, updated_at=? WHERE wamid=?",
                     (f"{e.get('code', '')} {e.get('title', '')}".strip(), now.isoformat(), st["id"]))
        return "status_failed"
    if row["status"] != "failed" and STATUS_RANK.get(new, -1) > STATUS_RANK.get(row["status"], -1):
        conn.execute("UPDATE wa_messages SET status=?, updated_at=? WHERE wamid=?",
                     (new, now.isoformat(), st["id"]))
        return f"status_{new}"
    return "status_ignored"


def _agent_button(conn, client, cfg, sender: str, payload: str, ts: datetime) -> str:
    parsed = T.parse_payload(payload)
    if not parsed:
        return "button_unparsed"
    action, agent_id, lead_id = parsed
    agent = conn.execute("SELECT * FROM agents WHERE agent_id=?", (agent_id,)).fetchone()
    if not agent or agent_wa(agent) != sender:
        return "button_rejected_sender"
    lead = conn.execute("SELECT * FROM leads WHERE agent_id=? AND lead_id=?",
                        (agent_id, lead_id)).fetchone()
    if not lead:
        return "button_unknown_lead"
    who = lead["name"] or lead_id
    t = ts.isoformat()
    if action == "CALLED":
        conn.execute(
            """UPDATE leads SET first_contact_at=COALESCE(first_contact_at, ?),
               status=CASE WHEN status='new' THEN 'contacted' ELSE status END
               WHERE agent_id=? AND lead_id=?""", (t, agent_id, lead_id))
        cancel_pending(conn, agent_id, lead_id, "agent marked contacted", ts)
        msg = f"Marked {who} as contacted. Next step: send the quote."
    elif action == "NOANSWER":
        cancel_pending(conn, agent_id, lead_id, "replaced by retry", ts, actions={"agent_reminder"})
        schedule(conn, agent_id, lead_id, "agent_reminder",
                 ts + timedelta(minutes=cfg.retry_minutes), ts)
        msg = f"OK. I will remind you about {who} in {cfg.retry_minutes} minutes."
    else:  # LOST
        conn.execute(
            """UPDATE leads SET first_contact_at=COALESCE(first_contact_at, ?), lost_at=?,
               status='lost' WHERE agent_id=? AND lead_id=? AND status IN ('new','contacted','quoted')""",
            (t, t, agent_id, lead_id))
        cancel_pending(conn, agent_id, lead_id, "agent marked not interested", ts)
        msg = f"Marked {who} as not interested. If you know why, note it: it feeds your content."
    send_text(conn, client, sender, msg, "agent", ts, agent_id, lead_id, marker="confirmation")
    return f"button_{action.lower()}"


def _stop(conn, client, cfg, sender: str, ts: datetime) -> str:
    # Leads already linked to this number, plus any not yet linked whose phone matches.
    for r in conn.execute("SELECT agent_id, lead_id, phone FROM leads WHERE wa_id IS NULL "
                          "AND phone IS NOT NULL").fetchall():
        if normalize_ke(r["phone"]) == sender:
            conn.execute("UPDATE leads SET wa_id=? WHERE agent_id=? AND lead_id=?",
                         (sender, r["agent_id"], r["lead_id"]))
    leads = conn.execute("SELECT agent_id, lead_id FROM leads WHERE wa_id=?", (sender,)).fetchall()
    conn.execute("UPDATE leads SET consent_marketing=0 WHERE wa_id=?", (sender,))
    conn.execute("UPDATE leads SET status='opted_out' WHERE wa_id=? "
                 "AND status IN ('new','contacted','quoted')", (sender,))
    for r in leads:
        cancel_pending(conn, r["agent_id"], r["lead_id"], "lead opted out", ts, status="blocked")
    agent = _find_agent(conn, sender)
    if agent:
        conn.execute("UPDATE agents SET wa_opt_in=0 WHERE agent_id=?", (agent["agent_id"],))
    send_text(conn, client, sender,
              f"Done. You will not get more messages from {cfg.brand}. "
              f"Hutapokea ujumbe zaidi kutoka {cfg.brand}.", "agent" if agent else "lead", ts,
              marker="opt_out_confirmation")
    return "stop"


def _lead_text(conn, client, cfg, lead, text: str, ts: datetime) -> str:
    if lead["status"] == "opted_out" or not lead["consent_marketing"]:
        return "lead_text_no_consent"
    agent = conn.execute("SELECT * FROM agents WHERE agent_id=?", (lead["agent_id"],)).fetchone()
    a_wa = agent_wa(agent)
    lead_wa = lead["wa_id"]
    if a_wa and agent["wa_opt_in"]:
        who = T.clean_param(lead["name"] or "A lead")
        snippet = T.clean_param(text, limit=200)
        if window_open(conn, a_wa, ts):
            body = f"{who} replied: \"{snippet}\". Phone: {local_number(lead_wa)}. Chat: https://wa.me/{lead_wa}"
            send_text(conn, client, a_wa, body, "agent", ts, lead["agent_id"], lead["lead_id"],
                      marker="lead_reply_forward")
        else:
            params = [who, snippet, local_number(lead_wa)]
            try:
                wamid = client.send(T.send_payload(a_wa, "kipimo_agent_lead_reply", "en", params,
                                                   url_suffix=lead_wa))
                record_out(conn, wamid, a_wa, "agent", lead["agent_id"], lead["lead_id"],
                           "template", "kipimo_agent_lead_reply",
                           T.render_body("kipimo_agent_lead_reply", "en", params), ts)
            except WAError:
                pass
    # One auto-reply per 24h so the lead knows a person is coming, without a bot loop.
    replied = conn.execute(
        """SELECT 1 FROM wa_messages WHERE wa_id=? AND direction='out' AND template='auto_reply'
           AND created_at>=?""", (lead_wa, (ts - timedelta(hours=24)).isoformat())).fetchone()
    if not replied and a_wa:
        send_text(conn, client, lead_wa,
                  f"Thanks. {agent['name']} has your message and will get back to you. "
                  f"You can also chat with them directly: https://wa.me/{a_wa}",
                  "lead", ts, lead["agent_id"], lead["lead_id"], marker="auto_reply")
    return "lead_text"


def _message(conn, client, cfg, msg: dict, now: datetime) -> str:
    wamid = msg.get("id")
    if not wamid or conn.execute("SELECT 1 FROM wa_messages WHERE wamid=?", (wamid,)).fetchone():
        return "duplicate"
    sender = str(msg.get("from", "")).lstrip("+")
    ts = from_epoch(msg["timestamp"]) if msg.get("timestamp") else now
    mtype = msg.get("type")
    text = payload = None
    if mtype == "text":
        text = (msg.get("text") or {}).get("body")
    elif mtype == "button":
        payload, text = (msg.get("button") or {}).get("payload"), (msg.get("button") or {}).get("text")
    elif mtype == "interactive":
        br = (msg.get("interactive") or {}).get("button_reply") or {}
        payload, text = br.get("id"), br.get("title")

    agent = _find_agent(conn, sender)
    lead = _find_lead(conn, sender)
    role = "agent" if agent else ("lead" if lead else "unknown")
    conn.execute(
        """INSERT INTO wa_messages (wamid, direction, wa_id, role, agent_id, lead_id, kind, body,
           status, created_at) VALUES (?, 'in', ?, ?, ?, ?, ?, ?, 'received', ?)""",
        (wamid, sender, role, (agent or lead)["agent_id"] if (agent or lead) else None,
         lead["lead_id"] if lead and not agent else None, mtype, text, ts.isoformat()))

    if payload:
        return _agent_button(conn, client, cfg, sender, payload, ts)
    if text and text.strip().strip(".!").upper() in STOP_WORDS:
        return _stop(conn, client, cfg, sender, ts)
    if role == "lead" and text:
        return _lead_text(conn, client, cfg, lead, text, ts)
    if role == "agent":
        helped = conn.execute(
            """SELECT 1 FROM wa_messages WHERE wa_id=? AND direction='out' AND template='agent_help'
               AND created_at>=?""", (sender, (ts - timedelta(hours=24)).isoformat())).fetchone()
        if not helped:
            send_text(conn, client, sender,
                      "This number only sends lead alerts. Use the buttons on each alert to "
                      "update a lead. Reply STOP to turn alerts off.", "agent", ts,
                      agent["agent_id"], marker="agent_help")
        return "agent_text"
    return "ignored"


def process(conn: sqlite3.Connection, client: CloudClient, cfg: WAConfig, payload: dict,
            now: datetime | None = None) -> Counter:
    now = now or now_eat()
    out: Counter = Counter()
    for entry in payload.get("entry", []) or []:
        for change in entry.get("changes", []) or []:
            value = change.get("value") or {}
            for st in value.get("statuses", []) or []:
                out[_status(conn, st, now)] += 1
            for msg in value.get("messages", []) or []:
                out[_message(conn, client, cfg, msg, now)] += 1
    conn.commit()
    return out


# ---------------------------------------------------------------- WSGI

def make_app(conn_factory: Callable[[], sqlite3.Connection], client: CloudClient, cfg: WAConfig,
             clock: Callable[[], datetime] = now_eat, max_body: int = 1_000_000):
    def respond(start_response, status: str, body: bytes = b"", ctype: str = "text/plain"):
        start_response(status, [("Content-Type", ctype), ("Content-Length", str(len(body)))])
        return [body]

    def app(environ, start_response):
        if environ.get("PATH_INFO", "").rstrip("/") != "/webhook":
            return respond(start_response, "404 Not Found", b"not found")
        method = environ.get("REQUEST_METHOD")
        if method == "GET":
            params = {k: v[0] for k, v in parse_qs(environ.get("QUERY_STRING", "")).items()}
            challenge = verify_subscription(params, cfg.verify_token)
            if challenge is None:
                return respond(start_response, "403 Forbidden", b"forbidden")
            return respond(start_response, "200 OK", challenge.encode("utf-8"))
        if method != "POST":
            return respond(start_response, "405 Method Not Allowed", b"method not allowed")
        try:
            length = int(environ.get("CONTENT_LENGTH") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > max_body:
            return respond(start_response, "413 Payload Too Large", b"bad length")
        raw = environ["wsgi.input"].read(length)
        if not verify_signature(raw, environ.get("HTTP_X_HUB_SIGNATURE_256"), cfg.app_secret):
            return respond(start_response, "403 Forbidden", b"bad signature")
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return respond(start_response, "400 Bad Request", b"bad json")
        conn = conn_factory()
        try:
            process(conn, client, cfg, payload, clock())
        finally:
            conn.close()
        return respond(start_response, "200 OK", b"ok")

    return app
