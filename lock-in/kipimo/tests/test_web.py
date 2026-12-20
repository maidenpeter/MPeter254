import io
from urllib.parse import urlencode

import pytest

from kipimo.db import connect
from kipimo.funnel import latest_date
from kipimo.web import UI, seed_demo
from kipimo.whatsapp.config import WAConfig


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    db = seed_demo(tmp_path_factory.mktemp("ui"))
    end = latest_date(connect(db))
    return UI(db, cfg=WAConfig(dry_run=True), clock=lambda: end, synthetic=True), db


def call(app, path, method="GET", form=None, host="127.0.0.1:8000", origin=None):
    body = urlencode(form or {}).encode()
    path, _, qs = path.partition("?")
    env = {"REQUEST_METHOD": method, "PATH_INFO": path, "QUERY_STRING": qs,
           "HTTP_HOST": host, "CONTENT_LENGTH": str(len(body)), "wsgi.input": io.BytesIO(body)}
    if origin:
        env["HTTP_ORIGIN"] = origin
    out = {}

    def start(status, headers):
        out["status"], out["headers"] = status, dict(headers)

    out["body"] = b"".join(app(env, start)).decode()
    return out


@pytest.mark.parametrize("path", ["/", "/agent/DEMO-A", "/agent/DEMO-A/leads",
                                  "/agent/DEMO-A/leads?status=all", "/agent/DEMO-A/posts",
                                  "/agent/DEMO-A/whatsapp", "/check"])
def test_pages_render(app, path):
    r = call(app[0], path)
    assert r["status"].startswith("200"), r["body"][:500]
    assert "Traceback" not in r["body"]


def test_unknown_agent_404(app):
    assert call(app[0], "/agent/NOPE")["status"].startswith("404")


def test_home_shows_each_agent_leak(app):
    body = call(app[0], "/")["body"]
    for aid in ("DEMO-A", "DEMO-B", "DEMO-C"):
        assert aid in body


def test_add_lead_with_consent_hands_off(app):
    ui, db = app
    r = call(ui, "/agent/DEMO-A/leads", "POST",
             {"name": "Test Lead", "phone": "0711000222", "product": "motor",
              "source": "tiktok", "consent": "1"})
    assert r["status"].startswith("303")
    assert "handed+off" in r["headers"]["Location"] or "handed%20off" in r["headers"]["Location"]
    conn = connect(db)
    row = conn.execute("SELECT * FROM leads WHERE name='Test Lead'").fetchone()
    assert row["consent_marketing"] == 1
    sent = conn.execute("SELECT status FROM handoff_outbox WHERE lead_id=?", (row["lead_id"],)).fetchone()
    assert sent["status"] == "sent"


def test_add_lead_without_consent_sends_nothing(app):
    ui, db = app
    r = call(ui, "/agent/DEMO-A/leads", "POST",
             {"name": "No Consent", "phone": "0711000333", "product": "medical", "source": "instagram"})
    assert "No+consent" in r["headers"]["Location"] or "No%20consent" in r["headers"]["Location"]
    conn = connect(db)
    lid = conn.execute("SELECT lead_id FROM leads WHERE name='No Consent'").fetchone()[0]
    assert conn.execute("SELECT COUNT(*) FROM wa_messages WHERE lead_id=?", (lid,)).fetchone()[0] == 0


def test_mark_won_records_premium(app):
    ui, db = app
    conn = connect(db)
    lid = conn.execute("SELECT lead_id FROM leads WHERE name='Test Lead'").fetchone()[0]
    r = call(ui, f"/agent/DEMO-A/lead/{lid}", "POST", {"action": "won", "premium": "45000"})
    assert r["status"].startswith("303")
    row = connect(db).execute("SELECT * FROM leads WHERE lead_id=?", (lid,)).fetchone()
    assert row["status"] == "won" and row["premium_kes"] == 45000
    pending = connect(db).execute("SELECT COUNT(*) FROM wa_actions WHERE lead_id=? AND status='pending'",
                                  (lid,)).fetchone()[0]
    assert pending == 0


def test_whatsapp_settings_reject_bad_phone(app):
    ui, db = app
    r = call(ui, "/agent/DEMO-B/whatsapp", "POST", {"phone": "12345", "opt_in": "1", "lang": "en"})
    assert "Nothing+saved" in r["headers"]["Location"] or "Nothing%20saved" in r["headers"]["Location"]
    assert connect(db).execute("SELECT whatsapp_phone FROM agents WHERE agent_id='DEMO-B'").fetchone()[0] is None


def test_check_flags_absolute_claim(app):
    r = call(app[0], "/check", "POST", {"text": "Guaranteed payout in 24 hours, cheapest cover in Kenya!"})
    assert "Fix before posting" in r["body"]


def test_cross_origin_post_refused(app):
    r = call(app[0], "/agent/DEMO-A/leads", "POST", {"name": "Evil", "phone": "0711000444", "consent": "1"},
             origin="https://evil.example")
    assert r["status"].startswith("403")
    assert connect(app[1]).execute("SELECT COUNT(*) FROM leads WHERE name='Evil'").fetchone()[0] == 0


def test_same_origin_post_allowed(app):
    r = call(app[0], "/agent/DEMO-A/whatsapp/run", "POST", origin="http://127.0.0.1:8000")
    assert r["status"].startswith("303")


def test_non_local_host_refused(app):
    assert call(app[0], "/", host="attacker.example:8000")["status"].startswith("403")
