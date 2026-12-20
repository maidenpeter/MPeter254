"""Local web UI. Standard library only (WSGI + wsgiref).

    python3 -m kipimo.cli ui --demo      # synthetic data, http://127.0.0.1:8000

Pages
  /login                    sign in (once any user exists)
  /                         all agents: biggest leak, leads, speed, wins (admin)
  /agent/<id>               the agent's dashboard (same content as the HTML report)
  /agent/<id>/leads         lead inbox: add a lead, mark called / quoted / won / lost
  /agent/<id>/posts         next week's curated posts, copy to clipboard
  /agent/<id>/whatsapp      alert number and opt-in, message log, run due steps
  /check                    post checker and comment intent scorer
  /webhook                  WhatsApp webhook (same app as `wa-serve`)

Access
  Once a user exists (`kipimo user add`), every page needs a login. An agent
  account sees only its own agent; an admin sees all. With no users the app is
  open, but only to requests addressed to localhost (one operator, one machine).

  Requests are refused unless their Host is localhost, an IP address, or a name
  in KIPIMO_ALLOWED_HOSTS (blocks DNS rebinding), and form POSTs from another
  origin are refused (blocks a web page in the same browser posting here).
  Plain HTTP on a shared network exposes passwords: put HTTPS in front of it
  for anything beyond a test on your own Wi-Fi, and pass --secure-cookies.
"""

from __future__ import annotations

import contextvars
import html
import ipaddress
import os
import re
from http.cookies import SimpleCookie
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, quote, urlsplit

from . import auth, report
from .content.compliance import is_publishable, lint
from .content.recommend import weekly_plan
from .content.taxonomy import PRODUCTS
from .db import connect, upsert
from .funnel import STAGE_LABELS, analyze, latest_date
from .leads.handoff import dispatch, enqueue
from .leads.intent import classify
from .whatsapp.client import CloudClient
from .whatsapp.config import WAConfig, now_eat
from .whatsapp.phone import normalize_ke
from .whatsapp.sequence import WhatsAppChannel, cancel_pending, run_due
from .whatsapp.webhook import make_app as make_webhook

E = html.escape

UI_CSS = """
.k .wrap{max-width:1180px}
.top{display:flex;gap:var(--s3);align-items:center;flex-wrap:wrap;padding:var(--s3) 0;border-bottom:1px solid var(--line)}
.top .brand{font-weight:700;font-size:17px;margin-right:var(--s2)}
.top a,.sub a{color:var(--text-2);text-decoration:none;font-size:14px;padding:4px 0}
.top a.on,.sub a.on{color:var(--text);font-weight:600;border-bottom:2px solid var(--accent)}
.sub{display:flex;gap:var(--s3);flex-wrap:wrap;margin:var(--s3) 0 0}
.k a{color:var(--accent-ink)}
.crumb{color:var(--text-2);font-size:13px;margin:var(--s4) 0 0}
.page-title{font-size:24px;font-weight:700;margin:var(--s1) 0 0}
.flash{background:var(--surface-2);border-left:3px solid var(--accent);padding:var(--s2) var(--s3);margin:var(--s3) 0;border-radius:4px}
form.inline{display:inline}
button,.btn{font:inherit;font-size:13px;border:1px solid var(--line);background:var(--surface);color:var(--text);
padding:4px 10px;border-radius:6px;cursor:pointer}
button:hover{border-color:var(--text-2)}
button.primary{background:var(--accent);border-color:var(--accent);color:#fff;font-weight:600;padding:8px 16px;font-size:14px}
input,select,textarea{font:inherit;font-size:14px;padding:6px 8px;border:1px solid var(--line);border-radius:6px;
background:var(--surface);color:var(--text)}
textarea{width:100%;min-height:140px}
.form{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:var(--s3);align-items:end;margin:var(--s3) 0}
.form label{display:flex;flex-direction:column;gap:4px;font-size:12px;color:var(--text-2)}
.form label.check{flex-direction:row;align-items:flex-start;gap:8px;font-size:13px;color:var(--text);grid-column:1/-1}
details{margin:var(--s3) 0;background:var(--surface-2);border-radius:var(--r);padding:var(--s3)}
summary{cursor:pointer;font-weight:600}
.pill{font-size:12px;padding:1px 8px;border-radius:10px;background:var(--surface-2);color:var(--text-2);white-space:nowrap}
.pill.new{color:var(--crit)} .pill.won{color:var(--good)}
.actions{display:flex;gap:4px;flex-wrap:nowrap;align-items:center}
.filters{display:flex;gap:var(--s2);flex-wrap:wrap;margin:var(--s3) 0}
.filters a{font-size:13px;padding:2px 10px;border-radius:12px;border:1px solid var(--line);text-decoration:none;color:var(--text-2)}
.filters a.on{border-color:var(--accent);color:var(--text);font-weight:600}
.leak{font-weight:600}
.top .who{margin-left:auto;font-size:13px;color:var(--text-2);display:flex;gap:var(--s2);align-items:center}
.login{max-width:380px;margin:var(--s6, 48px) auto}
.login .form{grid-template-columns:1fr}
.login input{font-size:16px;padding:10px}
.tel{white-space:nowrap}
.tel a{margin-right:8px}
@media(max-width:640px){
 input,select,textarea{font-size:16px}
 button{padding:8px 12px;font-size:14px}
 .stack table{font-size:14px}
 .stack thead{display:none}
 .stack tr{display:grid;padding:10px 0;border-bottom:1px solid var(--line)}
 .stack td{display:flow-root;border:0;padding:3px 0 3px 7em;text-align:start;white-space:normal}
 .stack td::before{content:attr(data-l);float:left;width:6.5em;margin-left:-7em;color:var(--text-2);font-size:12px}
 .stack td:empty{display:none}
 .stack .actions{flex-wrap:wrap;gap:6px}
 .top .who{margin-left:0;width:100%}
}
"""

COPY_JS = """
document.querySelectorAll('[data-copy]').forEach(b=>b.addEventListener('click',()=>{
 const t=document.getElementById(b.dataset.copy).innerText;
 navigator.clipboard.writeText(t).then(()=>{const o=b.textContent;b.textContent='Copied';setTimeout(()=>b.textContent=o,1500)});
}));
"""


def _clip(text: str | None, n: int = 160) -> str:
    text = text or ""
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


_user: contextvars.ContextVar[auth.User | None] = contextvars.ContextVar("kipimo_user", default=None)


def _td(label: str, inner: str, cls: str = "") -> str:
    """Table cell that carries its column name, shown beside the value on a phone."""
    return f'<td data-l="{E(label)}"{f" class={cls}" if cls else ""}>{inner}</td>'


def phone_links(phone: str | None) -> str:
    wa = normalize_ke(phone)
    if not wa:
        return E(phone or "")
    return (f'<span class=tel><a href="tel:+{wa}">{E(phone)}</a>'
            f'<a href="https://wa.me/{wa}" target="_blank" rel="noopener">WhatsApp</a></span>')


def page(title: str, body: str, nav: str = "", flash: str | None = None, bare: bool = False) -> str:
    user = _user.get()
    if bare:
        links = ""
    elif user and not user.is_admin:
        links = (f'<a href="/agent/{quote(user.agent_id or "")}" class="{"on" if nav == "agents" else ""}">'
                 f'My dashboard</a>')
    else:
        links = f'<a href="/" class="{"on" if nav == "agents" else ""}">Agents</a>'
    if not bare:
        links += f'<a href="/check" class="{"on" if nav == "check" else ""}">Post checker</a>'
    who = (f'<span class="who">{E(user.username)}<form class="inline" method="post" action="/logout">'
           f'<button>Sign out</button></form></span>' if user and not bare else "")
    top = f'<nav class="top"><span class="brand">Kipimo</span>{links}{who}</nav>'
    fl = f'<div class="flash" role="status">{E(flash)}</div>' if flash else ""
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{E(title)} · Kipimo</title><style>{report.CSS}{UI_CSS}</style></head>'
            f'<body class="k"><div class="wrap">{top}{fl}{body}</div>'
            f'<div id="tip" role="tooltip"></div><script>{report.TIP_JS}{COPY_JS}</script></body></html>')


def agent_header(agent, tab: str) -> str:
    aid = quote(agent["agent_id"])
    tabs = [("", "Dashboard"), ("/leads", "Leads"), ("/posts", "Next week's posts"),
            ("/whatsapp", "WhatsApp")]
    links = "".join(f'<a href="/agent/{aid}{p}" class="{"on" if p == tab else ""}">{lbl}</a>'
                    for p, lbl in tabs)
    user = _user.get()
    crumb = '<p class="crumb"><a href="/">Agents</a> /</p>' if user is None or user.is_admin else '<p class="crumb"></p>'
    return (crumb +
            f'<div class="page-title">{E(agent["name"])}</div>'
            f'<p class="meta">{E(agent["insurer"] or "")} · {E(agent["county"] or "")}</p>'
            f'<nav class="sub">{links}</nav>')


LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _host_name(netloc: str) -> str:
    return (urlsplit(f"//{netloc}").hostname or "").lower()


def _is_ip(name: str) -> bool:
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return False


def request_refusal(environ, allowed_hosts: frozenset[str] = frozenset()) -> str | None:
    """Reason to refuse the request, or None.

    DNS rebinding needs an attacker's domain name in the Host header, so a Host
    that is localhost, an IP literal or a configured name is safe to serve.
    """
    host = environ.get("HTTP_HOST") or ""
    name = _host_name(host)
    if not (name in LOCAL_HOSTS or _is_ip(name) or name in allowed_hosts):
        return "unknown Host; add it to KIPIMO_ALLOWED_HOSTS"
    if environ.get("REQUEST_METHOD") == "POST":
        origin = environ.get("HTTP_ORIGIN")
        if origin and urlsplit(origin).netloc.lower() != host.lower():
            return "cross-origin form post"
    return None


class UI:
    def __init__(self, db_path: str | Path, cfg: WAConfig | None = None,
                 clock: Callable[[], datetime] = now_eat, synthetic: bool = False,
                 allowed_hosts: set[str] | None = None, secure_cookies: bool = False,
                 demo_logins: dict[str, str] | None = None):
        self.db_path = str(db_path)
        env_hosts = {h.strip().lower() for h in os.environ.get("KIPIMO_ALLOWED_HOSTS", "").split(",") if h.strip()}
        self.allowed_hosts = frozenset(env_hosts | {h.lower() for h in (allowed_hosts or ())})
        self.secure_cookies = secure_cookies
        self.demo_logins = demo_logins or {}
        self.cfg = cfg or WAConfig.from_env()
        self.client = CloudClient(self.cfg)
        self.clock = clock
        self.synthetic = synthetic
        self.webhook = make_webhook(lambda: connect(self.db_path), self.client, self.cfg, clock)

    # ------------------------------------------------------------ pages

    def home(self, conn, q) -> str:
        rows = []
        tot = {"leads": 0, "contacted": 0, "won": 0, "premium": 0.0}
        end = latest_date(conn) + timedelta(seconds=1)
        start = end - timedelta(days=30)
        for a in conn.execute("SELECT * FROM agents ORDER BY name"):
            res = analyze(conn, a["agent_id"], 30)
            c = res.counts
            prem = conn.execute(
                "SELECT COALESCE(SUM(premium_kes),0) FROM leads WHERE agent_id=? AND won_at>=? AND won_at<?",
                (a["agent_id"], start.isoformat(), end.isoformat())).fetchone()[0]
            for k in ("leads", "contacted", "won"):
                tot[k] += c[k]
            tot["premium"] += prem
            med = res.speed["median_hours_to_first_contact"]
            leak = STAGE_LABELS[res.bottleneck] if res.bottleneck else "none"
            rows.append(
                '<tr>' + _td("Agent", f'<a href="/agent/{quote(a["agent_id"])}">{E(a["name"])}</a>')
                + _td("County", E(a["county"] or "")) + _td("Biggest leak", E(leak), "leak")
                + _td("Leads", str(c["leads"]), "r")
                + _td("Contacted", report._fmt(c["contacted"] / c["leads"], pct=True) if c["leads"] else "n/a", "r")
                + _td("Time to call", "n/a" if med is None else f"{med:.1f} h", "r")
                + _td("Won", str(c["won"]), "r") + _td("Premium KES", report._fmt(prem), "r") + '</tr>')
        tiles = [(report._fmt(len(rows)), "agents"), (report._fmt(tot["leads"]), "leads, 30 days"),
                 (report._fmt(tot["contacted"] / tot["leads"], pct=True) if tot["leads"] else "n/a",
                  "leads contacted"),
                 (report._fmt(tot["won"]), "policies won"), ("KES " + report._fmt(tot["premium"]), "premium won")]
        tiles_html = "".join(f'<div class="tile{" wide" if l == "premium won" else ""}"><div class="v">{E(v)}</div>'
                             f'<div class="l">{E(l)}</div></div>' for v, l in tiles)
        banner = ('<p class="flag">SYNTHETIC DEMO DATA. Agents, leads and results are invented.</p>'
                  if self.synthetic else "")
        body = (f'{banner}<div class="page-title" style="margin-top:var(--s4)">Agents</div>'
                f'<p class="meta">Last 30 days: {E(start.date().isoformat())} to {E((end - timedelta(days=1)).date().isoformat())}</p>'
                f'<div class="tiles">{tiles_html}</div>'
                '<div class="scroll stack"><table><thead><tr><th>Agent</th><th>County</th><th>Biggest leak</th>'
                '<th class=r>Leads</th><th class=r>Contacted</th><th class=r>Time to call</th>'
                '<th class=r>Won</th><th class=r>Premium KES</th></tr></thead><tbody>'
                + "".join(rows) + '</tbody></table></div>'
                + ('' if rows else '<p class="note">No agents yet. Import CSVs with '
                   '<code>kipimo import FOLDER</code>.</p>'))
        return page("Agents", body, "agents", q.get("msg"))

    def dashboard(self, conn, agent, q) -> str:
        full = report.build(conn, agent["agent_id"], synthetic=self.synthetic)
        inner = full.split('<div class="wrap">', 1)[1].split('</div><div id="tip"', 1)[0]
        inner = re.sub(r"<h1>.*?</h1>", "", inner, count=1, flags=re.S)
        inner = inner.replace('<p class="note">Generated by Kipimo. Contains personal data of leads: do not forward.</p>', "")
        return page(agent["name"], agent_header(agent, "") + inner, "agents", q.get("msg"))

    def leads(self, conn, agent, q) -> str:
        aid = agent["agent_id"]
        status = q.get("status", "open")
        filters = [("open", "Open"), ("new", "New"), ("contacted", "Contacted"), ("quoted", "Quoted"),
                   ("won", "Won"), ("lost", "Lost"), ("opted_out", "Opted out"), ("all", "All")]
        where = {"open": "l.status IN ('new','contacted','quoted')", "all": "1=1"}.get(
            status, "l.status=?")
        args = [aid] + ([] if status in ("open", "all") else [status])
        rows = conn.execute(
            f"""SELECT l.*, o.status AS wa_status, o.reason AS wa_reason FROM leads l
                LEFT JOIN handoff_outbox o ON o.agent_id=l.agent_id AND o.lead_id=l.lead_id
                  AND o.channel='whatsapp'
                WHERE l.agent_id=? AND {where} ORDER BY l.created_at DESC LIMIT 200""",
            args).fetchall()
        fl = "".join(f'<a href="?status={k}" class="{"on" if k == status else ""}">{lbl}</a>'
                     for k, lbl in filters)
        now = self.clock()
        out = []
        for r in rows:
            created = datetime.fromisoformat(r["created_at"])
            if r["first_contact_at"]:
                h = (datetime.fromisoformat(r["first_contact_at"]) - created).total_seconds() / 3600
                timing = f"called in {h:,.1f} h"
            else:
                timing = f"waiting {max(0, (now - created).total_seconds() / 3600):,.0f} h"
            base = f'/agent/{quote(aid)}/lead/{quote(r["lead_id"])}'

            def btn(action, label, extra=""):
                return (f'<form class="inline" method="post" action="{base}">'
                        f'<input type="hidden" name="action" value="{action}">'
                        f'<input type="hidden" name="back" value="{E(status)}">{extra}'
                        f'<button>{label}</button></form>')

            acts = []
            if r["status"] == "new":
                acts.append(btn("called", "Called"))
            if r["status"] in ("new", "contacted"):
                acts.append(btn("quoted", "Quoted"))
            if r["status"] in ("new", "contacted", "quoted"):
                acts.append(btn("won", "Won", '<input name="premium" type="number" min="0" step="100" '
                                'placeholder="KES" style="width:76px;padding:4px 6px" aria-label="Premium in KES">'))
                acts.append(btn("lost", "Lost"))
            wa = r["wa_status"] or ""
            wa_txt = {"sent": "handed off", "pending": "queued", "blocked_no_consent": "no consent",
                      "failed": "not started"}.get(wa, "" if r["consent_marketing"] else "no consent")
            out.append(
                '<tr>' + _td("Created", E(r["created_at"][5:16].replace("T", " ")), "num")
                + _td("Name", E(r["name"] or r["lead_id"]), "wrapcell")
                + _td("Phone", phone_links(r["phone"]), "num")
                + _td("Product", f'{E((r["product_interest"] or "").replace("_", " "))}'
                      f'<div class="note">{E((r["source_platform"] or "").replace("_", " "))}</div>')
                + _td("Status", f'<span class="pill {E(r["status"])}">{E(r["status"].replace("_", " "))}</span>'
                      f'<div class="note" title="{E(r["wa_reason"] or "")}">{E(("WhatsApp: " + wa_txt) if wa_txt else "")}</div>')
                + _td("Speed", E(timing))
                + _td("Update", f'<div class="actions">{"".join(acts)}</div>' if acts else "") + '</tr>')
        products = "".join(f'<option value="{p}">{p.replace("_", " ")}</option>' for p in PRODUCTS)
        add = f"""<details{' open' if not rows else ''}><summary>Add a lead</summary>
<form class="form" method="post" action="/agent/{quote(aid)}/leads">
<label>Name<input name="name" required></label>
<label>Phone<input name="phone" placeholder="07XX XXX XXX" required></label>
<label>Product<select name="product">{products}</select></label>
<label>Came from<select name="source"><option>instagram</option><option>facebook</option>
<option>tiktok</option><option>whatsapp_status</option><option>linkedin</option><option>referral</option>
<option>walk_in</option></select></label>
<label>Post id (optional)<input name="post_id"></label>
<label class="check"><input type="checkbox" name="consent" value="1">
<span>The lead agreed that {E(self.cfg.brand)} and {E(agent["name"])} may contact them about this
quote by phone and WhatsApp, and knows they can reply STOP anytime.</span></label>
<div><button class="primary">Save lead</button></div></form></details>"""
        body = (agent_header(agent, "/leads") + add + f'<div class="filters">{fl}</div>'
                + ('<div class="scroll stack"><table><thead><tr><th>Created</th><th>Name</th><th>Phone</th>'
                   '<th>Product</th><th>Status</th><th>Speed</th><th>Update</th></tr></thead><tbody>' + "".join(out)
                   + '</tbody></table></div>' if out else '<p class="note">No leads in this view.</p>'))
        return page(f"Leads: {agent['name']}", body, "agents", q.get("msg"))

    def posts(self, conn, agent, q) -> str:
        aid = agent["agent_id"]
        end = latest_date(conn) + timedelta(seconds=1)
        plan, why = weekly_plan(conn, aid, end - timedelta(days=30), end,
                                base_url=q.get("link") or None)
        cards = []
        for i, p in enumerate(plan):
            warns = "".join(f'<div class="warn {"flag" if f.severity == "block" else "note"}">'
                            f'{"Fix before posting: " if f.severity == "block" else "Check: "}{E(f.detail)}</div>'
                            for f in p.findings)
            cards.append(
                f'<div class="post"><div class="h"><b>{E(p.pillar.replace("_", " "))}</b>'
                f'<span>{E(p.format)}</span><span>{E((p.product or "any product").replace("_", " "))}</span>'
                f'{f"<span>keyword {E(p.cta_keyword)}</span>" if p.cta_keyword else ""}'
                f'<span style="margin-left:auto"><button data-copy="post{i}">Copy text</button></span></div>'
                f'<pre id="post{i}">{E(p.text)}</pre>{warns}</div>')
        forced = "".join(f"<li>{E(f)}</li>" for f in why["forced"])
        body = (agent_header(agent, "/posts")
                + f'<form class="form" method="get"><label>Quote form link for tracking'
                f'<input name="link" value="{E(q.get("link", ""))}" placeholder="https://..."></label>'
                f'<div><button>Add tracking links</button></div></form>'
                + '<p class="note">Slots go to the content types that brought this agent buyers, '
                'with room to test others.' + (f' Also included:<ul>{forced}</ul>' if forced else '')
                + '</p>' + "".join(cards))
        return page(f"Posts: {agent['name']}", body, "agents", q.get("msg"))

    def whatsapp(self, conn, agent, q) -> str:
        aid = agent["agent_id"]
        msgs = conn.execute(
            """SELECT * FROM wa_messages WHERE agent_id=? ORDER BY created_at DESC, rowid DESC LIMIT 60""",
            (aid,)).fetchall()
        acts = conn.execute(
            """SELECT a.*, l.name FROM wa_actions a LEFT JOIN leads l
               ON l.agent_id=a.agent_id AND l.lead_id=a.lead_id
               WHERE a.agent_id=? AND a.status='pending' ORDER BY a.due_at LIMIT 30""", (aid,)).fetchall()
        lang = agent["wa_language"] or "en"
        settings = f"""<h2>Alert settings</h2>
<form class="form" method="post" action="/agent/{quote(aid)}/whatsapp">
<label>Agent's WhatsApp number<input name="phone" value="{E(agent['whatsapp_phone'] or '')}" placeholder="07XX XXX XXX"></label>
<label>Language for messages to leads<select name="lang">
<option value="en"{' selected' if lang == 'en' else ''}>English</option>
<option value="sw"{' selected' if lang == 'sw' else ''}>Swahili</option></select></label>
<label class="check"><input type="checkbox" name="opt_in" value="1"{' checked' if agent['wa_opt_in'] else ''}>
<span>The agent agreed to receive lead alerts and reminders on WhatsApp.</span></label>
<div><button class="primary">Save settings</button></div></form>"""
        mode = ("Dry run: messages are recorded here, nothing is sent to WhatsApp."
                if self.cfg.dry_run else "Live: messages are sent through the WhatsApp Cloud API.")
        runner = (f'<h2>Send due messages</h2><p class="note">{E(mode)} In production a scheduled job '
                  f'does this every minute.</p><form method="post" action="/agent/{quote(aid)}/whatsapp/run">'
                  f'<button>Hand off new leads and send what is due</button></form>')
        pend = "".join(
            '<tr>' + _td("Step", E(r["action"].replace("_", " "))) + _td("Lead", E(r["name"] or r["lead_id"]), "wrapcell")
            + _td("Due", E(r["due_at"][:16].replace("T", " ")), "num") + _td("Note", E(r["reason"] or "")) + '</tr>'
            for r in acts)
        log = "".join(
            '<tr>' + _td("When", E(r["created_at"][5:16].replace("T", " ")), "num")
            + _td("Direction", f'{"to" if r["direction"] == "out" else "from"} {E(r["role"] or "")}')
            + _td("Message", E(r["template"] or r["kind"] or "")) + _td("Text", E(_clip(r["body"])), "wrapcell")
            + _td("Status", f'{E(r["status"] or "")}{" " + E(r["error"]) if r["error"] else ""}') + '</tr>'
            for r in msgs)
        body = (agent_header(agent, "/whatsapp") + settings + runner
                + '<h2>Scheduled</h2>'
                + ('<div class="scroll stack"><table><thead><tr><th>Step</th><th>Lead</th><th>Due</th><th>Note</th>'
                   '</tr></thead><tbody>' + pend + '</tbody></table></div>' if pend
                   else '<p class="note">Nothing scheduled.</p>')
                + '<h2>Message log</h2>'
                + ('<div class="scroll stack"><table><thead><tr><th>When</th><th>Direction</th><th>Message</th>'
                   '<th>Text</th><th>Status</th></tr></thead><tbody>' + log + '</tbody></table></div>' if log
                   else '<p class="note">No WhatsApp messages yet.</p>'))
        return page(f"WhatsApp: {agent['name']}", body, "agents", q.get("msg"))

    def check(self, conn, q, form=None) -> str:
        form = form or {}
        text, insurer, comment = form.get("text", ""), form.get("insurer", ""), form.get("comment", "")
        result = ""
        if text:
            fs = lint(text, insurer or None)
            items = "".join(f'<li class="{"flag" if f.severity == "block" else ""}">{E(f.detail)}</li>' for f in fs)
            verdict = ('<p class="ok">Ready to post.</p>' if is_publishable(fs) and not fs else
                       '<p class="ok">Publishable, but check the notes.</p>' if is_publishable(fs) else
                       '<p class="flag">Fix before posting.</p>')
            result = verdict + (f"<ul>{items}</ul>" if items else "")
        cres = ""
        if comment:
            r = classify(comment)
            cres = (f'<p><span class="pill {"won" if r.label == "hot" else ""}">{E(r.label)}</span> '
                    f'score {r.score:.2f}{" · product: " + E(r.product.replace("_", " ")) if r.product else ""}'
                    f'{" · cues: " + E(", ".join(r.cues)) if r.cues else ""}</p>')
        body = f"""<div class="page-title" style="margin-top:var(--s4)">Post checker</div>
<p class="meta">Catches misleading claims, client personal data and missing disclosure before a post goes out. A first pass, not legal clearance.</p>
<form method="post" action="/check"><div class="form">
<label style="grid-column:1/-1">Post text<textarea name="text">{E(text)}</textarea></label>
<label>Insurer you represent<input name="insurer" value="{E(insurer)}"></label>
<div><button class="primary">Check post</button></div></div></form>{result}
<h2>Score a comment or DM</h2>
<form method="post" action="/check"><div class="form">
<label style="grid-column:1/-1">Comment<input name="comment" value="{E(comment)}" placeholder="Bei ni ngapi?"></label>
<div><button>Score</button></div></div></form>{cres}"""
        return page("Post checker", body, "check")

    # ------------------------------------------------------------ actions

    def add_lead(self, conn, agent, form) -> str:
        aid = agent["agent_id"]
        now = self.clock()
        n = conn.execute("SELECT COUNT(*) FROM leads WHERE agent_id=?", (aid,)).fetchone()[0]
        lead_id = f"UI-{now:%Y%m%d%H%M%S}-{n + 1}"
        consent = form.get("consent") == "1"
        upsert(conn, "leads", {
            "agent_id": aid, "lead_id": lead_id, "created_at": now.isoformat(timespec="seconds"),
            "source_platform": form.get("source"), "source_post_id": form.get("post_id") or None,
            "name": form.get("name", "").strip(), "phone": form.get("phone", "").strip(),
            "product_interest": form.get("product"), "consent_marketing": int(consent),
            "consent_at": now.isoformat(timespec="seconds") if consent else None, "status": "new"})
        conn.commit()
        if not consent:
            return "Lead saved. No consent, so no WhatsApp messages will go to them."
        if not normalize_ke(form.get("phone")):
            return "Lead saved, but the phone is not a valid Kenyan mobile number, so WhatsApp handoff is off."
        enqueue(conn, aid, lead_id=lead_id)
        handed = dispatch(conn, WhatsAppChannel(conn, self.cfg, clock=self.clock))
        ran = run_due(conn, self.client, self.cfg, self.clock())
        if handed.get("sent"):
            return (f"Lead saved and handed off on WhatsApp ({ran.get('done', 0)} message(s)"
                    f"{', some deferred to after quiet hours' if ran.get('deferred') else ''}).")
        reason = conn.execute("SELECT reason FROM handoff_outbox WHERE agent_id=? AND lead_id=?",
                              (aid, lead_id)).fetchone()
        return f"Lead saved. WhatsApp handoff did not start: {reason[0] if reason else 'unknown'}."

    def update_lead(self, conn, agent, lead_id, form) -> str:
        aid, t = agent["agent_id"], self.clock().isoformat(timespec="seconds")
        act = form.get("action")
        key = (aid, lead_id)
        if act == "called":
            conn.execute("""UPDATE leads SET first_contact_at=COALESCE(first_contact_at, ?),
                            status=CASE WHEN status='new' THEN 'contacted' ELSE status END
                            WHERE agent_id=? AND lead_id=?""", (t, *key))
        elif act == "quoted":
            conn.execute("""UPDATE leads SET first_contact_at=COALESCE(first_contact_at, ?),
                            quoted_at=COALESCE(quoted_at, ?), status='quoted'
                            WHERE agent_id=? AND lead_id=?""", (t, t, *key))
        elif act == "won":
            try:
                prem = float(form.get("premium") or 0) or None
            except ValueError:
                prem = None
            conn.execute("""UPDATE leads SET first_contact_at=COALESCE(first_contact_at, ?),
                            quoted_at=COALESCE(quoted_at, ?), won_at=?, premium_kes=?, status='won'
                            WHERE agent_id=? AND lead_id=?""", (t, t, t, prem, *key))
        elif act == "lost":
            conn.execute("""UPDATE leads SET first_contact_at=COALESCE(first_contact_at, ?),
                            lost_at=?, status='lost' WHERE agent_id=? AND lead_id=?""", (t, t, *key))
        else:
            return "Unknown action."
        cancel_pending(conn, aid, lead_id, f"marked {act} in the dashboard", self.clock())
        conn.commit()
        return f"Lead marked {act}."

    def save_wa(self, conn, agent, form) -> str:
        phone = form.get("phone", "").strip()
        if phone and not normalize_ke(phone):
            return "Not a valid Kenyan mobile number. Nothing saved."
        conn.execute("UPDATE agents SET whatsapp_phone=?, wa_opt_in=?, wa_language=? WHERE agent_id=?",
                     (phone or None, int(form.get("opt_in") == "1"),
                      form.get("lang") if form.get("lang") in ("en", "sw") else "en",
                      agent["agent_id"]))
        conn.commit()
        return "WhatsApp settings saved."

    def run_wa(self, conn, agent) -> str:
        enqueue(conn, agent["agent_id"])
        handed = dispatch(conn, WhatsAppChannel(conn, self.cfg, clock=self.clock))
        ran = run_due(conn, self.client, self.cfg, self.clock())
        return (f"Handed off {handed.get('sent', 0)} lead(s), {handed.get('failed', 0)} could not start. "
                f"Steps: {dict(ran) or 'nothing due'}.")

    def login_page(self, username: str, nxt: str, msg: str | None) -> str:
        demo = ""
        if self.demo_logins:
            rows = "".join(f"<li><code>{E(u)}</code> / <code>{E(pw)}</code></li>" for u, pw in self.demo_logins.items())
            demo = f'<p class="note">Demo accounts (synthetic data):</p><ul class="note">{rows}</ul>'
        body = f"""<div class="login"><div class="page-title">Sign in</div>
<form class="form" method="post" action="/login">
<input type="hidden" name="next" value="{E(nxt)}">
<label>Username<input name="username" value="{E(username)}" autocomplete="username" autocapitalize="none" required></label>
<label>Password<input name="password" type="password" autocomplete="current-password" required></label>
<div><button class="primary">Sign in</button></div></form>{demo}</div>"""
        return page("Sign in", body, flash=msg, bare=True)

    # ------------------------------------------------------------ WSGI

    COOKIE = "kipimo_session"

    def _token(self, environ) -> str | None:
        jar = SimpleCookie()
        try:
            jar.load(environ.get("HTTP_COOKIE", ""))
        except Exception:
            return None
        m = jar.get(self.COOKIE)
        return m.value if m else None

    def _cookie(self, environ, token: str, max_age: int) -> tuple[str, str]:
        secure = self.secure_cookies or environ.get("wsgi.url_scheme") == "https"
        return ("Set-Cookie", f"{self.COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}"
                + ("; Secure" if secure else ""))

    def __call__(self, environ, start_response):
        path = environ.get("PATH_INFO", "/")
        if path.rstrip("/") == "/webhook":
            return self.webhook(environ, start_response)
        refused = request_refusal(environ, self.allowed_hosts)
        if refused:
            start_response("403 Forbidden", [("Content-Type", "text/plain")])
            return [f"refused: {refused}".encode()]
        method = environ.get("REQUEST_METHOD", "GET")
        q = {k: v[0] for k, v in parse_qs(environ.get("QUERY_STRING", "")).items()}
        form = {}
        if method == "POST":
            try:
                n = min(int(environ.get("CONTENT_LENGTH") or 0), 100_000)
            except ValueError:
                n = 0
            form = {k: v[0] for k, v in parse_qs(environ["wsgi.input"].read(n).decode("utf-8")).items()}
        conn = connect(self.db_path)
        token = self._token(environ)
        ctx = _user.set(auth.session_user(conn, token, self.clock()))
        try:
            return self.route(conn, method, path, q, form, start_response, environ, token)
        finally:
            _user.reset(ctx)
            conn.close()

    def route(self, conn, method, path, q, form, start_response, environ=None, token=None):
        environ = environ or {}
        def html_resp(body: str, status="200 OK"):
            data = body.encode("utf-8")
            start_response(status, [("Content-Type", "text/html; charset=utf-8"),
                                    ("Content-Length", str(len(data)))])
            return [data]

        def redirect(to: str, msg: str | None = None, headers=()):
            sep = "&" if "?" in to else "?"
            loc = to if msg is None else f"{to}{sep}msg={quote(msg)}"
            start_response("303 See Other", [("Location", loc), *headers])
            return [b""]

        user = _user.get()
        users_exist = auth.has_users(conn)
        if path == "/login":
            if not users_exist:
                return redirect("/")
            if method == "POST":
                tok, why = auth.login(conn, form.get("username", ""), form.get("password", ""), self.clock())
                if tok:
                    return redirect(_safe_next(form.get("next")), None,
                                    [self._cookie(environ, tok, auth.SESSION_DAYS * 86400)])
                return html_resp(self.login_page(form.get("username", ""), form.get("next", ""), why),
                                 "401 Unauthorized")
            return html_resp(self.login_page("", q.get("next", ""), q.get("msg")))
        if path == "/logout" and method == "POST":
            auth.logout(conn, token)
            return redirect("/login", "Signed out.", [self._cookie(environ, "", 0)])
        if users_exist and user is None:
            return redirect(f"/login?next={quote(path)}" if method == "GET" else "/login")
        if not users_exist and _host_name(environ.get("HTTP_HOST", "127.0.0.1")) not in LOCAL_HOSTS:
            return html_resp(page("Sign in", "<p>No accounts yet. Create one on the server with "
                                  "<code>kipimo user add</code> before opening Kipimo from another device.</p>",
                                  bare=True), "403 Forbidden")
        if user and not user.is_admin and path == "/":
            return redirect(f"/agent/{quote(user.agent_id or '')}")

        if path == "/" and method == "GET":
            return html_resp(self.home(conn, q))
        if path == "/check":
            return html_resp(self.check(conn, q, form if method == "POST" else None))
        m = re.fullmatch(r"/agent/([^/]+)(/leads|/posts|/whatsapp|/whatsapp/run|/lead/([^/]+))?/?", path)
        if not m:
            return html_resp(page("Not found", "<p>Page not found.</p>"), "404 Not Found")
        from urllib.parse import unquote
        aid = unquote(m.group(1))
        agent = conn.execute("SELECT * FROM agents WHERE agent_id=?", (aid,)).fetchone()
        if user and not user.can_see(aid):
            return html_resp(page("Not allowed", "<p>This account can only open its own agent's pages.</p>"),
                             "403 Forbidden")
        if not agent:
            return html_resp(page("Not found", "<p>No such agent.</p>"), "404 Not Found")
        sub = m.group(2) or ""
        base = f"/agent/{quote(aid)}"
        if method == "GET":
            view = {"": self.dashboard, "/leads": self.leads, "/posts": self.posts,
                    "/whatsapp": self.whatsapp}.get(sub)
            if view:
                return html_resp(view(conn, agent, q))
        elif method == "POST":
            if sub == "/leads":
                return redirect(f"{base}/leads", self.add_lead(conn, agent, form))
            if sub.startswith("/lead/"):
                msg = self.update_lead(conn, agent, unquote(m.group(3)), form)
                return redirect(f"{base}/leads?status={quote(form.get('back', 'open'))}", msg)
            if sub == "/whatsapp":
                return redirect(f"{base}/whatsapp", self.save_wa(conn, agent, form))
            if sub == "/whatsapp/run":
                return redirect(f"{base}/whatsapp", self.run_wa(conn, agent))
        start_response("405 Method Not Allowed", [("Content-Type", "text/plain")])
        return [b"method not allowed"]


def _safe_next(nxt: str | None) -> str:
    """Only same-site paths, so the login form cannot bounce users to another site."""
    if nxt and nxt.startswith("/") and not nxt.startswith("//") and "\\" not in nxt:
        return nxt
    return "/"


def seed_demo(out_dir: str | Path = "out", logins: dict[str, str] | None = None) -> tuple[Path, dict[str, str]]:
    """Synthetic database with one agent set up for WhatsApp, so every page has content.

    Creates an admin and a DEMO-A agent account; returns (database path, {username: password}).
    """
    import secrets
    from . import synth
    from .ingest.csv_import import import_folder
    out = Path(out_dir)
    db = out / "ui_demo.db"
    if db.exists():
        db.unlink()
    data = synth.generate(out / "synthetic_csv")
    conn = connect(db)
    import_folder(conn, data)
    conn.execute("UPDATE agents SET whatsapp_phone='0700000001', wa_opt_in=1, wa_language='sw' "
                 "WHERE agent_id='DEMO-A'")
    end = latest_date(conn)
    cfg = WAConfig(dry_run=True)
    client = CloudClient(cfg)
    for i, (name, product, mins) in enumerate([("Achieng (synthetic)", "medical", 150),
                                               ("Kiprono (synthetic)", "motor", 20)]):
        created = end - timedelta(minutes=mins)
        upsert(conn, "leads", {"agent_id": "DEMO-A", "lead_id": f"DEMO-A-WA{i}",
                               "created_at": created.isoformat(timespec="seconds"),
                               "source_platform": "instagram", "name": name,
                               "phone": f"070000001{i}", "product_interest": product,
                               "consent_marketing": 1, "consent_at": created.isoformat(),
                               "status": "new"})
        enqueue(conn, "DEMO-A", lead_id=f"DEMO-A-WA{i}")
        dispatch(conn, WhatsAppChannel(conn, cfg, clock=lambda c=created: c))
        run_due(conn, client, cfg, created)
    run_due(conn, client, cfg, end)
    # Synthetic leads carry placeholder phones; record their handoff as not started
    # (invalid number) up front, as a live run would.
    for (aid,) in conn.execute("SELECT agent_id FROM agents").fetchall():
        enqueue(conn, aid)
    while dispatch(conn, WhatsAppChannel(conn, cfg, clock=lambda: end), limit=500).get("failed"):
        pass
    logins = logins or {"admin": secrets.token_urlsafe(9), "demo-a": secrets.token_urlsafe(9)}
    for username, pw in logins.items():
        auth.add_user(conn, username, pw, "admin" if username == "admin" else "agent",
                      None if username == "admin" else "DEMO-A", now=end)
    conn.commit()
    conn.close()
    return db, logins


def _lan_ip() -> str | None:
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # no packet is sent; picks the outbound interface
            return s.getsockname()[0]
    except OSError:
        return None


def serve(db_path: str | Path, port: int = 8000, synthetic: bool = False,
          clock: Callable[[], datetime] | None = None, host: str = "127.0.0.1",
          secure_cookies: bool = False, demo_logins: dict[str, str] | None = None) -> None:
    from wsgiref.simple_server import make_server
    local = host in LOCAL_HOSTS
    if not local:
        conn = connect(db_path)
        try:
            if not auth.has_users(conn):
                raise SystemExit("Refusing to listen beyond this machine with no accounts. "
                                 "Create one first: kipimo user add NAME --admin")
        finally:
            conn.close()
    app = UI(db_path, synthetic=synthetic, clock=clock or now_eat, secure_cookies=secure_cookies,
             demo_logins=demo_logins)
    print(f"Kipimo UI on http://127.0.0.1:{port}  (database: {db_path}, "
          f"WhatsApp {'dry run' if app.cfg.dry_run else 'LIVE'})")
    if not local:
        ip = _lan_ip()
        if ip:
            print(f"On a phone on the same Wi-Fi: http://{ip}:{port}")
        print("Plain HTTP: anyone on this network can read passwords and pages in transit. "
              "Test only; use HTTPS for real agents.")
    for u, pw in (demo_logins or {}).items():
        print(f"  demo login  {u} / {pw}")
    make_server(host, port, app).serve_forever()
