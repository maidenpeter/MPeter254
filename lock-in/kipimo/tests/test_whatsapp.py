import hashlib
import hmac
import io
import json
import re
from datetime import datetime, timedelta

import pytest

from kipimo.db import connect, upsert
from kipimo.leads.handoff import dispatch, enqueue
from kipimo.whatsapp import templates as T
from kipimo.whatsapp.client import CloudClient, RecordingTransport, WAError
from kipimo.whatsapp.config import EAT, WAConfig
from kipimo.whatsapp.demo import run as demo_run
from kipimo.whatsapp.phone import normalize_ke
from kipimo.whatsapp.sequence import WhatsAppChannel, human_age, run_due
from kipimo.whatsapp.webhook import make_app, process, verify_signature, verify_subscription

AGENT_WA, LEAD_WA = "254700000001", "254700000002"
T0 = datetime(2026, 12, 15, 10, 0)  # a Tuesday morning, outside quiet hours


@pytest.fixture()
def env(tmp_path):
    conn = connect(tmp_path / "wa.db")
    upsert(conn, "agents", {"agent_id": "A", "name": "Agent A", "insurer": "Example Insurance Co",
                            "whatsapp_phone": "0700000001", "wa_opt_in": 1, "wa_language": "en"})
    upsert(conn, "leads", {"agent_id": "A", "lead_id": "L1", "created_at": T0.isoformat(),
                           "source_platform": "tiktok", "name": "Jane Doe", "phone": "0700 000 002",
                           "product_interest": "medical", "consent_marketing": 1, "status": "new"})
    conn.commit()
    cfg = WAConfig(dry_run=True, app_secret="s3cret", verify_token="vt")
    tr = RecordingTransport()
    return conn, cfg, tr, CloudClient(cfg, tr)


def handoff(conn, cfg, at=T0):
    enqueue(conn, "A")
    return dispatch(conn, WhatsAppChannel(conn, cfg, clock=lambda: at))


def inbound(sender, at, **kind):
    msg = {"from": sender, "id": f"wamid.in.{sender}.{at.isoformat()}",
           "timestamp": str(int(at.replace(tzinfo=EAT).timestamp())), **kind}
    return {"entry": [{"changes": [{"value": {"messages": [msg]}}]}]}


def button(action, at, sender=AGENT_WA, lead="L1"):
    return inbound(sender, at, type="button",
                   button={"payload": T.make_payload(action, "A", lead), "text": action})


def lead_row(conn):
    return conn.execute("SELECT * FROM leads WHERE lead_id='L1'").fetchone()


# ------------------------------------------------------------ phone and templates

@pytest.mark.parametrize("raw,expected", [
    ("0712345678", "254712345678"), ("+254 712 345 678", "254712345678"),
    ("254110123456", "254110123456"), ("712-345-678", "254712345678"),
    ("0201234567", None), ("+447700900123", None), ("SYN-DEMO-A-L1", None), (None, None),
])
def test_normalize_ke(raw, expected):
    assert normalize_ke(raw) == expected


def test_template_definitions_follow_meta_rules():
    for name, t in T.TEMPLATES.items():
        assert re.fullmatch(r"[a-z0-9_]+", name)
        for lang, spec in t["languages"].items():
            body = spec["body"]
            nums = [int(n) for n in re.findall(r"\{\{(\d+)\}\}", body)]
            assert nums == list(range(1, len(nums) + 1)), (name, lang)
            assert len(t["example"]) == len(nums), (name, lang)
            assert not body.startswith("{{") and not body.rstrip(".").endswith("}}"), name
            assert len(body) <= 1024
            for b in spec.get("buttons", []):
                assert len(b["text"]) <= 25, b
        if t["audience"] == "lead":
            for spec in t["languages"].values():
                assert "STOP" in spec["body"] and "IRA" in spec["body"]


def test_clean_param_strips_newlines_and_runs_of_spaces():
    assert T.clean_param("a\nb\t c     d") == "a b c d"
    assert T.clean_param("") == "-"


def test_payload_roundtrip():
    assert T.parse_payload(T.make_payload("CALLED", "A", "L1")) == ("CALLED", "A", "L1")
    assert T.parse_payload("K1|DELETE|A|L1") is None
    assert T.parse_payload("hello") is None


def test_human_age():
    assert human_age(timedelta(minutes=1)) == "1 minute"
    assert human_age(timedelta(minutes=125)) == "2 hours"
    assert human_age(timedelta(days=3)) == "3 days"


# ------------------------------------------------------------ handoff sequence

def test_handoff_sends_ack_and_alert_and_schedules_reminders(env):
    conn, cfg, tr, client = env
    assert handoff(conn, cfg) == {"sent": 1, "failed": 0}
    assert dict(run_due(conn, client, cfg, T0)) == {"done": 2}
    ack, alert = (b for _, b in tr.sent)
    assert ack["to"] == LEAD_WA and ack["template"]["name"] == "kipimo_lead_ack"
    comps = {c.get("sub_type", c["type"]): c for c in ack["template"]["components"]}
    assert [p["text"] for p in comps["body"]["parameters"]] == [
        "Jane", "medical", "Agent A", "Example Insurance Co"]
    assert comps["url"]["parameters"][0]["text"] == AGENT_WA  # lead's button opens agent's chat
    assert alert["to"] == AGENT_WA and alert["template"]["name"] == "kipimo_agent_new_lead"
    qr = [c for c in alert["template"]["components"] if c.get("sub_type") == "quick_reply"]
    assert [T.parse_payload(c["parameters"][0]["payload"])[0] for c in qr] == [
        "CALLED", "NOANSWER", "LOST"]
    pending = conn.execute("SELECT due_at FROM wa_actions WHERE status='pending'").fetchall()
    assert [r[0] for r in pending] == [(T0 + timedelta(minutes=60)).isoformat(),
                                       (T0 + timedelta(minutes=240)).isoformat()]
    assert lead_row(conn)["wa_id"] == LEAD_WA


def test_no_consent_no_messages(env):
    conn, cfg, tr, client = env
    conn.execute("UPDATE leads SET consent_marketing=0")
    handoff(conn, cfg)
    run_due(conn, client, cfg, T0)
    assert tr.sent == []
    assert conn.execute("SELECT status FROM handoff_outbox").fetchone()[0] == "blocked_no_consent"


def test_agent_without_optin_fails_handoff(env):
    conn, cfg, tr, client = env
    conn.execute("UPDATE agents SET wa_opt_in=0")
    assert handoff(conn, cfg) == {"sent": 0, "failed": 1}
    assert conn.execute("SELECT COUNT(*) FROM wa_actions").fetchone()[0] == 0


def test_invalid_lead_phone_fails_handoff(env):
    conn, cfg, tr, client = env
    conn.execute("UPDATE leads SET phone='12345'")
    assert handoff(conn, cfg) == {"sent": 0, "failed": 1}


def test_reminder_fires_only_if_not_contacted(env):
    conn, cfg, tr, client = env
    handoff(conn, cfg)
    run_due(conn, client, cfg, T0)
    assert run_due(conn, client, cfg, T0 + timedelta(minutes=61))["done"] == 1
    assert tr.sent[-1][1]["template"]["name"] == "kipimo_agent_reminder"
    process(conn, client, cfg, button("CALLED", T0 + timedelta(minutes=70)), T0)
    assert run_due(conn, client, cfg, T0 + timedelta(minutes=241)) == {}
    r = conn.execute("SELECT status, reason FROM wa_actions WHERE due_at=?",
                     ((T0 + timedelta(minutes=240)).isoformat(),)).fetchone()
    assert (r["status"], r["reason"]) == ("skipped", "agent marked contacted")


def test_quiet_hours_defer_but_fresh_leads_go_now(env):
    conn, cfg, tr, client = env
    night = datetime(2026, 12, 15, 23, 0)
    conn.execute("UPDATE leads SET created_at=?", (night.isoformat(),))
    handoff(conn, cfg, night)
    assert run_due(conn, client, cfg, night + timedelta(minutes=5)) == {"done": 2}  # fresh
    # first reminder at midnight is not fresh: deferred to 07:00
    assert run_due(conn, client, cfg, night + timedelta(minutes=61)) == {"deferred": 1}
    due = conn.execute("SELECT due_at FROM wa_actions WHERE reason='quiet hours'").fetchone()[0]
    assert due == "2026-12-16T07:00:00"


def test_stale_lead_ack_deferred_in_quiet_hours(env):
    conn, cfg, tr, client = env
    late = datetime(2026, 12, 15, 22, 0)  # lead is 12 hours old by now
    handoff(conn, cfg, late)
    assert run_due(conn, client, cfg, late) == {"deferred": 2}


def test_reminders_landing_together_are_collapsed(env):
    conn, cfg, tr, client = env
    cfg.reminder_minutes = [60, 61]
    handoff(conn, cfg)
    run_due(conn, client, cfg, T0)
    assert run_due(conn, client, cfg, T0 + timedelta(minutes=62)) == {"done": 1, "skipped": 1}


def test_open_window_uses_free_form_messages(env):
    conn, cfg, tr, client = env
    # both lead and agent messaged us within 24h, so no templates are needed
    process(conn, client, cfg, inbound(LEAD_WA, T0 - timedelta(hours=1), type="text",
                                       text={"body": "hi"}), T0)
    process(conn, client, cfg, inbound(AGENT_WA, T0 - timedelta(hours=1), type="text",
                                       text={"body": "hello"}), T0)
    tr.sent.clear()
    handoff(conn, cfg)
    run_due(conn, client, cfg, T0)
    kinds = [(b["to"], b["type"]) for _, b in tr.sent]
    assert kinds == [(LEAD_WA, "text"), (AGENT_WA, "interactive")]
    assert "https://wa.me/254700000001" in tr.sent[0][1]["text"]["body"]


def test_swahili_ack(env):
    conn, cfg, tr, client = env
    conn.execute("UPDATE agents SET wa_language='sw'")
    handoff(conn, cfg)
    run_due(conn, client, cfg, T0)
    t = tr.sent[0][1]["template"]
    assert t["language"]["code"] == "sw"
    assert t["components"][0]["parameters"][1]["text"] == "afya"


def test_retry_then_fail(env):
    conn, cfg, tr, client = env
    handoff(conn, cfg)
    tr.fail_next = [WAError("boom", 1)]
    assert run_due(conn, client, cfg, T0) == {"retry": 1, "done": 1}  # ack failed, alert sent
    tr.fail_next = [WAError("boom", 1)]
    assert run_due(conn, client, cfg, T0 + timedelta(minutes=3)) == {"retry": 1}
    tr.fail_next = [WAError("boom", 1)]
    assert run_due(conn, client, cfg, T0 + timedelta(minutes=10)) == {"failed": 1}  # give up
    r = conn.execute("SELECT status, attempts FROM wa_actions WHERE action='lead_ack'").fetchone()
    assert (r["status"], r["attempts"]) == ("failed", 3)


def test_non_retryable_error_fails_immediately(env):
    conn, cfg, tr, client = env
    handoff(conn, cfg)
    tr.fail_next = [WAError("template not approved", 132001, retryable=False)]
    run_due(conn, client, cfg, T0)
    assert conn.execute("SELECT status FROM wa_actions WHERE action='lead_ack'").fetchone()[0] == "failed"


# ------------------------------------------------------------ webhook

def test_called_button_writes_funnel_data(env):
    conn, cfg, tr, client = env
    handoff(conn, cfg)
    run_due(conn, client, cfg, T0)
    tap = T0 + timedelta(minutes=12)
    assert process(conn, client, cfg, button("CALLED", tap), tap) == {"button_called": 1}
    lead = lead_row(conn)
    assert (lead["status"], lead["first_contact_at"]) == ("contacted", tap.isoformat())
    assert "Marked Jane Doe as contacted" in tr.sent[-1][1]["text"]["body"]


def test_button_from_wrong_number_is_rejected(env):
    conn, cfg, tr, client = env
    handoff(conn, cfg)
    out = process(conn, client, cfg, button("CALLED", T0, sender="254799999999"), T0)
    assert out == {"button_rejected_sender": 1}
    assert lead_row(conn)["first_contact_at"] is None


def test_no_answer_books_retry_and_lost_closes(env):
    conn, cfg, tr, client = env
    handoff(conn, cfg)
    run_due(conn, client, cfg, T0)
    process(conn, client, cfg, button("NOANSWER", T0 + timedelta(minutes=5)), T0)
    pending = [r[0] for r in conn.execute(
        "SELECT due_at FROM wa_actions WHERE status='pending' AND action='agent_reminder'")]
    assert pending == [(T0 + timedelta(minutes=125)).isoformat()]
    later = T0 + timedelta(minutes=30)
    process(conn, client, cfg, button("LOST", later), later)
    lead = lead_row(conn)
    assert (lead["status"], lead["lost_at"]) == ("lost", later.isoformat())
    assert conn.execute("SELECT COUNT(*) FROM wa_actions WHERE status='pending'").fetchone()[0] == 0


def test_stop_withdraws_consent_everywhere(env):
    conn, cfg, tr, client = env
    upsert(conn, "leads", {"agent_id": "A", "lead_id": "L2", "created_at": T0.isoformat(),
                           "phone": "+254700000002", "consent_marketing": 1, "status": "new"})
    handoff(conn, cfg)  # hands off L1 and L2 (same person, two enquiries)
    stop = T0 + timedelta(minutes=1)
    assert process(conn, client, cfg, inbound(LEAD_WA, stop, type="text", text={"body": "Stop."}),
                   stop) == {"stop": 1}
    rows = conn.execute("SELECT consent_marketing, status FROM leads").fetchall()
    assert all(r["consent_marketing"] == 0 and r["status"] == "opted_out" for r in rows)
    assert run_due(conn, client, cfg, T0 + timedelta(hours=5)) == {}
    assert "will not get more messages" in tr.sent[-1][1]["text"]["body"]
    blocked = conn.execute("SELECT COUNT(*) FROM wa_actions WHERE status='blocked'").fetchone()[0]
    assert blocked == 8  # 4 steps x 2 leads


def test_swahili_stop_word(env):
    conn, cfg, tr, client = env
    handoff(conn, cfg)
    process(conn, client, cfg, inbound(LEAD_WA, T0, type="text", text={"body": "acha"}), T0)
    assert lead_row(conn)["status"] == "opted_out"


def test_lead_reply_forwarded_and_auto_reply_once(env):
    conn, cfg, tr, client = env
    handoff(conn, cfg)
    run_due(conn, client, cfg, T0)
    tr.sent.clear()
    t1 = T0 + timedelta(minutes=20)
    process(conn, client, cfg, inbound(LEAD_WA, t1, type="text", text={"body": "Call me\nafter 5"}), t1)
    to_agent, to_lead = tr.sent[0][1], tr.sent[1][1]
    assert to_agent["template"]["name"] == "kipimo_agent_lead_reply"  # agent window closed
    assert to_agent["template"]["components"][0]["parameters"][1]["text"] == "Call me after 5"
    assert to_lead["to"] == LEAD_WA and to_lead["type"] == "text"
    t2 = T0 + timedelta(minutes=25)
    process(conn, client, cfg, inbound(LEAD_WA, t2, type="text", text={"body": "Thanks"}), t2)
    assert [b["to"] for _, b in tr.sent[2:]] == [AGENT_WA]  # forwarded, no second auto-reply


def test_duplicate_delivery_processed_once(env):
    conn, cfg, tr, client = env
    handoff(conn, cfg)
    payload = button("NOANSWER", T0)
    process(conn, client, cfg, payload, T0)
    assert process(conn, client, cfg, payload, T0) == {"duplicate": 1}
    assert conn.execute("SELECT COUNT(*) FROM wa_actions WHERE status='pending' "
                        "AND action='agent_reminder'").fetchone()[0] == 1


def test_delivery_statuses_only_move_forward(env):
    conn, cfg, tr, client = env
    handoff(conn, cfg)
    run_due(conn, client, cfg, T0)
    wamid = conn.execute("SELECT wamid FROM wa_messages WHERE role='lead'").fetchone()[0]

    def status(s, **extra):
        return {"entry": [{"changes": [{"value": {"statuses": [{"id": wamid, "status": s, **extra}]}}]}]}

    process(conn, client, cfg, status("read"), T0)
    process(conn, client, cfg, status("delivered"), T0)  # late, out of order
    assert conn.execute("SELECT status FROM wa_messages WHERE wamid=?", (wamid,)).fetchone()[0] == "read"
    process(conn, client, cfg, status("failed", errors=[{"code": 131026, "title": "Undeliverable"}]), T0)
    r = conn.execute("SELECT status, error FROM wa_messages WHERE wamid=?", (wamid,)).fetchone()
    assert (r["status"], r["error"]) == ("failed", "131026 Undeliverable")


# ------------------------------------------------------------ signature and WSGI

def sign(raw: bytes, secret="s3cret") -> str:
    return "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()


def test_signature():
    raw = b'{"entry": []}'
    assert verify_signature(raw, sign(raw), "s3cret")
    assert not verify_signature(raw, sign(raw, "other"), "s3cret")
    assert not verify_signature(raw, None, "s3cret")
    assert not verify_signature(raw, sign(raw), "")  # fail closed without a secret


def test_subscription_handshake():
    ok = {"hub.mode": "subscribe", "hub.verify_token": "vt", "hub.challenge": "123"}
    assert verify_subscription(ok, "vt") == "123"
    assert verify_subscription({**ok, "hub.verify_token": "nope"}, "vt") is None
    assert verify_subscription(ok, "") is None


def call(app, method, path="/webhook", body=b"", headers=None, query=""):
    status = {}

    def start_response(s, h):
        status["s"] = s

    environ = {"REQUEST_METHOD": method, "PATH_INFO": path, "QUERY_STRING": query,
               "CONTENT_LENGTH": str(len(body)), "wsgi.input": io.BytesIO(body), **(headers or {})}
    out = b"".join(app(environ, start_response))
    return status["s"], out


def test_wsgi_app(env, tmp_path):
    conn, cfg, tr, client = env
    handoff(conn, cfg)
    conn.commit()
    db = conn.execute("PRAGMA database_list").fetchone()[2]
    app = make_app(lambda: connect(db), client, cfg, clock=lambda: T0)
    assert call(app, "GET", query="hub.mode=subscribe&hub.verify_token=vt&hub.challenge=42") == ("200 OK", b"42")
    assert call(app, "GET", query="hub.mode=subscribe&hub.verify_token=x&hub.challenge=42")[0].startswith("403")
    raw = json.dumps(button("CALLED", T0)).encode()
    assert call(app, "POST", body=raw, headers={"HTTP_X_HUB_SIGNATURE_256": "sha256=00"})[0].startswith("403")
    assert call(app, "POST", body=raw, headers={"HTTP_X_HUB_SIGNATURE_256": sign(raw)}) == ("200 OK", b"ok")
    assert connect(db).execute("SELECT status FROM leads WHERE lead_id='L1'").fetchone()[0] == "contacted"
    assert call(app, "GET", path="/other")[0].startswith("404")
    assert call(app, "PUT")[0].startswith("405")


def test_demo_runs_end_to_end():
    log = "\n".join(demo_run())
    assert "status=opted_out first_contact_at=2026-12-19T09:31:00" in log
    assert "deferred" in log


def test_report_shows_whatsapp_section(env):
    from kipimo.report import build
    conn, cfg, tr, client = env
    handoff(conn, cfg)
    run_due(conn, client, cfg, T0)
    process(conn, client, cfg, button("CALLED", T0 + timedelta(minutes=9)), T0)
    html = build(conn, "A")
    assert "WhatsApp handoff" in html
    assert "9 min" in html  # median alert-to-call
