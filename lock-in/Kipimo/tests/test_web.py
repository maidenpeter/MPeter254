import io
from urllib.parse import urlencode

import pytest

from kipimo import auth
from kipimo.db import connect
from kipimo.funnel import latest_date
from kipimo.web import UI, _safe_next, seed_demo
from kipimo.whatsapp.config import WAConfig

LOGINS = {"admin": "admin-pass-123", "demo-a": "agent-pass-123"}


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    db, _ = seed_demo(tmp_path_factory.mktemp("ui"), logins=dict(LOGINS))
    end = latest_date(connect(db))
    return UI(db, cfg=WAConfig(dry_run=True), clock=lambda: end, synthetic=True), db


def call(app, path, method="GET", form=None, host="127.0.0.1:8000", origin=None, cookie=None):
    body = urlencode(form or {}).encode()
    path, _, qs = path.partition("?")
    env = {"REQUEST_METHOD": method, "PATH_INFO": path, "QUERY_STRING": qs,
           "HTTP_HOST": host, "CONTENT_LENGTH": str(len(body)), "wsgi.input": io.BytesIO(body),
           "wsgi.url_scheme": "http"}
    if origin:
        env["HTTP_ORIGIN"] = origin
    if cookie:
        env["HTTP_COOKIE"] = f"kipimo_session={cookie}"
    out = {}

    def start(status, headers):
        out["status"], out["headers"] = status, headers

    out["body"] = b"".join(app(env, start)).decode()
    out["location"] = dict(out["headers"]).get("Location", "")
    out["set_cookie"] = [v for k, v in out["headers"] if k == "Set-Cookie"]
    return out


def login(ui, user):
    r = call(ui, "/login", "POST", {"username": user, "password": LOGINS[user], "next": "/"})
    assert r["status"].startswith("303"), r["body"][:300]
    return r["set_cookie"][0].split(";")[0].split("=", 1)[1]


@pytest.fixture(scope="module")
def admin(app):
    return login(app[0], "admin")


@pytest.fixture(scope="module")
def agent(app):
    return login(app[0], "demo-a")


# ------------------------------------------------------------ pages

@pytest.mark.parametrize("path", ["/", "/agent/DEMO-A", "/agent/DEMO-A/leads",
                                  "/agent/DEMO-A/leads?status=all", "/agent/DEMO-A/posts",
                                  "/agent/DEMO-A/whatsapp", "/agent/DEMO-B", "/check"])
def test_admin_pages_render(app, admin, path):
    r = call(app[0], path, cookie=admin)
    assert r["status"].startswith("200"), r["body"][:500]
    assert "Traceback" not in r["body"]


def test_home_shows_each_agent(app, admin):
    body = call(app[0], "/", cookie=admin)["body"]
    for aid in ("DEMO-A", "DEMO-B", "DEMO-C"):
        assert aid in body


def test_unknown_agent_404(app, admin):
    assert call(app[0], "/agent/NOPE", cookie=admin)["status"].startswith("404")


def test_leads_have_tap_to_call(app, admin):
    body = call(app[0], "/agent/DEMO-A/leads", cookie=admin)["body"]
    assert 'href="tel:+254700000010"' in body and "https://wa.me/254700000010" in body
    assert 'data-l="Phone"' in body


# ------------------------------------------------------------ login and access

def test_signed_out_redirects_to_login(app):
    r = call(app[0], "/agent/DEMO-A/leads")
    assert r["status"].startswith("303") and r["location"].startswith("/login?next=/agent/DEMO-A/leads")
    assert call(app[0], "/login")["status"].startswith("200")


def test_signed_out_post_does_nothing(app):
    r = call(app[0], "/agent/DEMO-A/leads", "POST", {"name": "Anon", "phone": "0711000999", "consent": "1"})
    assert r["location"] == "/login"
    assert connect(app[1]).execute("SELECT COUNT(*) FROM leads WHERE name='Anon'").fetchone()[0] == 0


def test_wrong_password(app):
    r = call(app[0], "/login", "POST", {"username": "admin", "password": "nope-nope-nope"})
    assert r["status"].startswith("401") and not r["set_cookie"]


def test_cookie_flags(app):
    r = call(app[0], "/login", "POST", {"username": "admin", "password": LOGINS["admin"]})
    c = r["set_cookie"][0]
    assert "HttpOnly" in c and "SameSite=Lax" in c and "Secure" not in c


def test_open_redirect_blocked():
    assert _safe_next("//evil.example/x") == "/"
    assert _safe_next("https://evil.example") == "/"
    assert _safe_next("/agent/DEMO-A") == "/agent/DEMO-A"


def test_agent_sees_only_own_pages(app, agent):
    ui = app[0]
    r = call(ui, "/", cookie=agent)
    assert r["location"] == "/agent/DEMO-A"
    assert call(ui, "/agent/DEMO-A/leads", cookie=agent)["status"].startswith("200")
    for path in ("/agent/DEMO-B", "/agent/DEMO-B/leads", "/agent/NOPE"):
        assert call(ui, path, cookie=agent)["status"].startswith("403"), path
    r = call(ui, "/agent/DEMO-B/whatsapp", "POST", {"phone": "0711000555", "opt_in": "1"}, cookie=agent)
    assert r["status"].startswith("403")
    assert connect(app[1]).execute("SELECT whatsapp_phone FROM agents WHERE agent_id='DEMO-B'").fetchone()[0] is None


def test_agent_nav_has_no_agents_list(app, agent):
    body = call(app[0], "/agent/DEMO-A", cookie=agent)["body"]
    assert "My dashboard" in body and 'href="/">Agents' not in body


def test_logout_ends_session(app):
    tok = login(app[0], "demo-a")
    r = call(app[0], "/logout", "POST", cookie=tok)
    assert r["location"].startswith("/login") and "Max-Age=0" in r["set_cookie"][0]
    assert call(app[0], "/agent/DEMO-A", cookie=tok)["status"].startswith("303")


def test_lockout_after_five_failures(tmp_path):
    conn = connect(tmp_path / "a.db")
    conn.execute("INSERT INTO agents (agent_id, name) VALUES ('A', 'A')")
    auth.add_user(conn, "ag", "correct-horse-1", "agent", "A")
    from datetime import datetime, timedelta
    t = datetime(2026, 12, 15, 10, 0)
    for _ in range(5):
        assert auth.login(conn, "ag", "wrong-password", t)[0] is None
    tok, why = auth.login(conn, "ag", "correct-horse-1", t)
    assert tok is None and "Too many" in why
    assert auth.login(conn, "ag", "correct-horse-1", t + timedelta(minutes=16))[0]


def test_session_token_not_stored_in_clear(app, admin):
    rows = [r[0] for r in connect(app[1]).execute("SELECT token_hash FROM sessions")]
    assert admin not in rows and len(rows[0]) == 64


def test_user_validation(tmp_path):
    conn = connect(tmp_path / "v.db")
    with pytest.raises(ValueError):
        auth.add_user(conn, "x", "short", "admin")
    with pytest.raises(ValueError):
        auth.add_user(conn, "agent1", "long-enough-pw", "agent", "NO-SUCH-AGENT")


def test_no_users_open_only_on_localhost(tmp_path):
    conn = connect(tmp_path / "o.db")
    conn.close()
    ui = UI(tmp_path / "o.db", cfg=WAConfig(dry_run=True))
    assert call(ui, "/")["status"].startswith("200")
    assert call(ui, "/", host="192.168.1.20:8000")["status"].startswith("403")


# ------------------------------------------------------------ actions

def test_add_lead_with_consent_hands_off(app, admin):
    ui, db = app
    r = call(ui, "/agent/DEMO-A/leads", "POST",
             {"name": "Test Lead", "phone": "0711000222", "product": "motor",
              "source": "tiktok", "consent": "1"}, cookie=admin)
    assert r["status"].startswith("303") and "handed%20off" in r["location"]
    conn = connect(db)
    row = conn.execute("SELECT * FROM leads WHERE name='Test Lead'").fetchone()
    assert row["consent_marketing"] == 1
    sent = conn.execute("SELECT status FROM handoff_outbox WHERE lead_id=?", (row["lead_id"],)).fetchone()
    assert sent["status"] == "sent"


def test_add_lead_without_consent_sends_nothing(app, agent):
    ui, db = app
    r = call(ui, "/agent/DEMO-A/leads", "POST",
             {"name": "No Consent", "phone": "0711000333", "product": "medical", "source": "instagram"},
             cookie=agent)
    assert "No%20consent" in r["location"]
    conn = connect(db)
    lid = conn.execute("SELECT lead_id FROM leads WHERE name='No Consent'").fetchone()[0]
    assert conn.execute("SELECT COUNT(*) FROM wa_messages WHERE lead_id=?", (lid,)).fetchone()[0] == 0


def test_mark_won_records_premium(app, agent):
    ui, db = app
    lid = connect(db).execute("SELECT lead_id FROM leads WHERE name='Test Lead'").fetchone()[0]
    r = call(ui, f"/agent/DEMO-A/lead/{lid}", "POST", {"action": "won", "premium": "45000"}, cookie=agent)
    assert r["status"].startswith("303")
    conn = connect(db)
    row = conn.execute("SELECT * FROM leads WHERE lead_id=?", (lid,)).fetchone()
    assert row["status"] == "won" and row["premium_kes"] == 45000
    assert conn.execute("SELECT COUNT(*) FROM wa_actions WHERE lead_id=? AND status='pending'",
                        (lid,)).fetchone()[0] == 0


def test_whatsapp_settings_reject_bad_phone(app, admin):
    ui, db = app
    r = call(ui, "/agent/DEMO-B/whatsapp", "POST", {"phone": "12345", "opt_in": "1", "lang": "en"}, cookie=admin)
    assert "Nothing%20saved" in r["location"]
    assert connect(db).execute("SELECT whatsapp_phone FROM agents WHERE agent_id='DEMO-B'").fetchone()[0] is None


def test_check_flags_absolute_claim(app, agent):
    r = call(app[0], "/check", "POST", {"text": "Guaranteed payout in 24 hours, cheapest cover in Kenya!"},
             cookie=agent)
    assert "Fix before posting" in r["body"]


# ------------------------------------------------------------ request guards

def test_cross_origin_post_refused(app, admin):
    r = call(app[0], "/agent/DEMO-A/leads", "POST", {"name": "Evil", "phone": "0711000444", "consent": "1"},
             origin="https://evil.example", cookie=admin)
    assert r["status"].startswith("403")
    assert connect(app[1]).execute("SELECT COUNT(*) FROM leads WHERE name='Evil'").fetchone()[0] == 0


def test_same_origin_post_allowed(app, admin):
    r = call(app[0], "/agent/DEMO-A/whatsapp/run", "POST", origin="http://127.0.0.1:8000", cookie=admin)
    assert r["status"].startswith("303")


def test_host_names(app, admin):
    ui = app[0]
    assert call(ui, "/", host="attacker.example:8000", cookie=admin)["status"].startswith("403")
    assert call(ui, "/", host="192.168.1.20:8000", cookie=admin)["status"].startswith("200")
    named = UI(app[1], cfg=WAConfig(dry_run=True), clock=ui.clock, allowed_hosts={"kipimo.example.co.ke"})
    assert call(named, "/", host="kipimo.example.co.ke", cookie=admin)["status"].startswith("200")
