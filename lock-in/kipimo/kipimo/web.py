"""Local web UI. Standard library only (WSGI + wsgiref).

    python3 -m kipimo.cli ui --demo      # synthetic data, http://127.0.0.1:8000

Pages
  /                         all agents: biggest leak, leads, speed, wins
  /agent/<id>               the agent's dashboard (same content as the HTML report)
  /agent/<id>/leads         lead inbox: add a lead, mark called / quoted / won / lost
  /agent/<id>/posts         next week's curated posts, copy to clipboard
  /agent/<id>/whatsapp      alert number and opt-in, message log, run due steps
  /check                    post checker and comment intent scorer
  /webhook                  WhatsApp webhook (same app as `wa-serve`)

No login: it binds to 127.0.0.1 and is for one operator on one machine.
Add authentication before exposing it to agents or the internet: pages show
lead names and phone numbers. Requests must carry a localhost Host header
(blocks DNS rebinding) and POSTs from another origin are refused (blocks a
web page in the same browser from submitting forms here).
"""

from __future__ import annotations

import html
import re
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, quote, urlsplit

from . import report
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


def page(title: str, body: str, nav: str = "", flash: str | None = None) -> str:
    top = (f'<nav class="top"><span class="brand">Kipimo</span>'
           f'<a href="/" class="{"on" if nav == "agents" else ""}">Agents</a>'
           f'<a href="/check" class="{"on" if nav == "check" else ""}">Post checker</a></nav>')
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
    return (f'<p class="crumb"><a href="/">Agents</a> /</p>'
            f'<div class="page-title">{E(agent["name"])}</div>'
            f'<p class="meta">{E(agent["insurer"] or "")} · {E(agent["county"] or "")}</p>'
            f'<nav class="sub">{links}</nav>')


LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _host_name(netloc: str) -> str:
    return (urlsplit(f"//{netloc}").hostname or "").lower()


def same_origin_local(environ) -> str | None:
    """Reason to refuse the request, or None when it comes from this machine's UI."""
    host = environ.get("HTTP_HOST") or ""
    if _host_name(host) not in LOCAL_HOSTS:
        return "Host must be localhost"
    if environ.get("REQUEST_METHOD") == "POST":
        origin = environ.get("HTTP_ORIGIN")
        if origin and urlsplit(origin).netloc.lower() != host.lower():
            return "cross-origin form post"
    return None


class UI:
    def __init__(self, db_path: str | Path, cfg: WAConfig | None = None,
                 clock: Callable[[], datetime] = now_eat, synthetic: bool = False):
        self.db_path = str(db_path)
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
                f'<tr><td><a href="/agent/{quote(a["agent_id"])}">{E(a["name"])}</a></td>'
                f'<td>{E(a["county"] or "")}</td><td class="leak">{E(leak)}</td>'
                f'<td class=r>{c["leads"]}</td><td class=r>{report._fmt(c["contacted"] / c["leads"], pct=True) if c["leads"] else "n/a"}</td>'
                f'<td class=r>{"n/a" if med is None else f"{med:.1f} h"}</td>'
                f'<td class=r>{c["won"]}</td><td class=r>{report._fmt(prem)}</td></tr>')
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
                '<div class="scroll"><table><thead><tr><th>Agent</th><th>County</th><th>Biggest leak</th>'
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
                f'<tr><td class=num>{E(r["created_at"][5:16].replace("T", " "))}</td>'
                f'<td class=wrapcell>{E(r["name"] or r["lead_id"])}</td><td class=num>{E(r["phone"] or "")}</td>'
                f'<td>{E((r["product_interest"] or "").replace("_", " "))}'
                f'<div class="note">{E((r["source_platform"] or "").replace("_", " "))}</div></td>'
                f'<td><span class="pill {E(r["status"])}">{E(r["status"].replace("_", " "))}</span>'
                f'<div class="note" title="{E(r["wa_reason"] or "")}">{E(("WhatsApp: " + wa_txt) if wa_txt else "")}</div></td>'
                f'<td>{E(timing)}</td>'
                f'<td><div class="actions">{"".join(acts)}</div></td></tr>')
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
                + ('<div class="scroll"><table><thead><tr><th>Created</th><th>Name</th><th>Phone</th>'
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
            f'<tr><td>{E(r["action"].replace("_", " "))}</td><td class=wrapcell>{E(r["name"] or r["lead_id"])}</td>'
            f'<td class=num>{E(r["due_at"][:16].replace("T", " "))}</td><td>{E(r["reason"] or "")}</td></tr>'
            for r in acts)
        log = "".join(
            f'<tr><td class=num>{E(r["created_at"][5:16].replace("T", " "))}</td>'
            f'<td>{"to" if r["direction"] == "out" else "from"} {E(r["role"] or "")}</td>'
            f'<td>{E(r["template"] or r["kind"] or "")}</td><td class=wrapcell>{E(_clip(r["body"]))}</td>'
            f'<td>{E(r["status"] or "")}{" " + E(r["error"]) if r["error"] else ""}</td></tr>' for r in msgs)
        body = (agent_header(agent, "/whatsapp") + settings + runner
                + '<h2>Scheduled</h2>'
                + ('<div class="scroll"><table><thead><tr><th>Step</th><th>Lead</th><th>Due</th><th>Note</th>'
                   '</tr></thead><tbody>' + pend + '</tbody></table></div>' if pend
                   else '<p class="note">Nothing scheduled.</p>')
                + '<h2>Message log</h2>'
                + ('<div class="scroll"><table><thead><tr><th>When</th><th>Direction</th><th>Message</th>'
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

    # ------------------------------------------------------------ WSGI

    def __call__(self, environ, start_response):
        path = environ.get("PATH_INFO", "/")
        if path.rstrip("/") == "/webhook":
            return self.webhook(environ, start_response)
        refused = same_origin_local(environ)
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
        try:
            return self.route(conn, method, path, q, form, start_response)
        finally:
            conn.close()

    def route(self, conn, method, path, q, form, start_response):
        def html_resp(body: str, status="200 OK"):
            data = body.encode("utf-8")
            start_response(status, [("Content-Type", "text/html; charset=utf-8"),
                                    ("Content-Length", str(len(data)))])
            return [data]

        def redirect(to: str, msg: str):
            sep = "&" if "?" in to else "?"
            start_response("303 See Other", [("Location", f"{to}{sep}msg={quote(msg)}")])
            return [b""]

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


def seed_demo(out_dir: str | Path = "out") -> Path:
    """Synthetic database with one agent set up for WhatsApp, so every page has content."""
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
    conn.commit()
    conn.close()
    return db


def serve(db_path: str | Path, port: int = 8000, synthetic: bool = False,
          clock: Callable[[], datetime] | None = None) -> None:
    from wsgiref.simple_server import make_server
    app = UI(db_path, synthetic=synthetic, clock=clock or now_eat)
    print(f"Kipimo UI on http://127.0.0.1:{port}  (database: {db_path}, "
          f"WhatsApp {'dry run' if app.cfg.dry_run else 'LIVE'})")
    make_server("127.0.0.1", port, app).serve_forever()
