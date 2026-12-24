"""Scripted walk-through of the handoff, in dry-run mode. Nothing is sent to Meta.

Scenario (all fictional, numbers are placeholders):
  21:05  lead asks for a motor quote on Instagram and ticks consent
  21:06  lead gets the acknowledgement, agent gets the alert (fresh lead: quiet hours waived)
  22:06  first reminder due, but it is quiet hours: deferred to 07:00
  07:00  reminder goes out
  07:20  agent taps "No answer": retry reminder booked for 09:20
  08:10  lead replies "Please call after 5pm": forwarded to agent, lead gets one auto-reply
  09:20  retry reminder goes out
  09:31  agent taps "Called": lead marked contacted, pending reminders cancelled
  12:00  the lead's phone owner sends STOP: consent withdrawn, confirmation sent
"""

from __future__ import annotations

from datetime import datetime

from ..db import connect, upsert
from ..leads.handoff import dispatch, enqueue
from .client import CloudClient, RecordingTransport
from .config import EAT, WAConfig
from .sequence import WhatsAppChannel, run_due
from .templates import make_payload
from .webhook import process

AGENT_WA = "254700000001"
LEAD_WA = "254700000002"


def _inbound(wamid: str, sender: str, at: datetime, **kind) -> dict:
    # Meta sends Unix epoch seconds; `at` is naive EAT.
    msg = {"from": sender, "id": wamid, "timestamp": str(int(at.replace(tzinfo=EAT).timestamp())),
           **kind}
    return {"object": "whatsapp_business_account",
            "entry": [{"id": "WABA", "changes": [{"field": "messages", "value": {
                "messaging_product": "whatsapp", "messages": [msg]}}]}]}


def run(db_path: str = ":memory:") -> list[str]:
    cfg = WAConfig(dry_run=True, app_secret="demo", verify_token="demo")
    transport = RecordingTransport()
    client = CloudClient(cfg, transport)
    conn = connect(db_path)
    log: list[str] = []

    def show(since: int, label: str, outcome=None):
        log.append(f"\n[{label}]" + (f"  {dict(outcome)}" if outcome else ""))
        for _, body in transport.sent[since:]:
            to = body["to"]
            who = "agent" if to == AGENT_WA else "lead"
            if body["type"] == "template":
                t = body["template"]
                params = [p["text"] for c in t["components"] if c["type"] == "body"
                          for p in c["parameters"]]
                log.append(f"  -> {who}: template {t['name']} ({t['language']['code']}) {params}")
            elif body["type"] == "interactive":
                log.append(f"  -> {who}: buttons \"{body['interactive']['body']['text'][:90]}...\"")
            else:
                log.append(f"  -> {who}: text \"{body['text']['body'][:110]}\"")
        return len(transport.sent)

    upsert(conn, "agents", {"agent_id": "DEMO-W", "name": "Demo Agent", "insurer":
                            "Example Insurance Co", "products": "motor",
                            "whatsapp_phone": "0700 000 001", "wa_opt_in": 1, "wa_language": "sw"})
    upsert(conn, "leads", {"agent_id": "DEMO-W", "lead_id": "L1",
                           "created_at": "2026-12-18T21:05:00", "source_platform": "instagram",
                           "name": "Wanjiku (fictional)", "phone": "0700000002",
                           "product_interest": "motor", "consent_marketing": 1,
                           "consent_at": "2026-12-18T21:05:00", "status": "new"})
    conn.commit()

    def at(s: str) -> datetime:
        return datetime.fromisoformat(s)

    n = 0
    t = at("2026-12-18T21:06:00")
    enqueue(conn, "DEMO-W")
    dispatch(conn, WhatsAppChannel(conn, cfg, clock=lambda: t))
    n = show(n, "21:06 lead handed off", run_due(conn, client, cfg, t))
    n = show(n, "22:06 first reminder due (quiet hours)", run_due(conn, client, cfg, at("2026-12-18T22:06:00")))
    n = show(n, "07:00 deferred reminder", run_due(conn, client, cfg, at("2026-12-19T07:00:00")))

    tap = at("2026-12-19T07:20:00")
    process(conn, client, cfg, _inbound("wamid.in.1", AGENT_WA, tap, type="button", button={
        "payload": make_payload("NOANSWER", "DEMO-W", "L1"), "text": "No answer"}), tap)
    n = show(n, "07:20 agent taps No answer")

    reply = at("2026-12-19T08:10:00")
    process(conn, client, cfg, _inbound("wamid.in.2", LEAD_WA, reply, type="text",
                                        text={"body": "Please call after 5pm"}), reply)
    n = show(n, "08:10 lead replies")

    n = show(n, "09:20 retry reminder", run_due(conn, client, cfg, at("2026-12-19T09:20:00")))

    called = at("2026-12-19T09:31:00")
    process(conn, client, cfg, _inbound("wamid.in.3", AGENT_WA, called, type="interactive",
                                        interactive={"type": "button_reply", "button_reply": {
                                            "id": make_payload("CALLED", "DEMO-W", "L1"),
                                            "title": "Called"}}), called)
    n = show(n, "09:31 agent taps Called")

    stop = at("2026-12-19T12:00:00")
    process(conn, client, cfg, _inbound("wamid.in.4", LEAD_WA, stop, type="text",
                                        text={"body": "STOP"}), stop)
    n = show(n, "12:00 lead sends STOP")

    lead = conn.execute("SELECT * FROM leads WHERE lead_id='L1'").fetchone()
    log.append(f"\nLead now: status={lead['status']} first_contact_at={lead['first_contact_at']} "
               f"consent_marketing={lead['consent_marketing']}")
    for r in conn.execute("SELECT action, due_at, status, reason FROM wa_actions ORDER BY id"):
        log.append(f"  step {r['action']:<15} due {r['due_at'][5:16]}  {r['status']:<8} {r['reason'] or ''}")
    return log
