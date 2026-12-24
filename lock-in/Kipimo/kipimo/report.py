"""Self-contained HTML report for one agent: one file, no server, no CDN.

Opens on a phone, can be sent as a file, works offline. Contains lead names
and phone numbers, so treat each report as personal data: send it only to the
agent it belongs to.
"""

from __future__ import annotations

import html
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from .content.recommend import weekly_plan
from .funnel import DIAGNOSIS, STAGE_LABELS, FunnelResult, analyze

E = html.escape

CSS = """
.k{color-scheme:light;--surface:#ffffff;--surface-2:#f5f5f4;--text:#191919;--text-2:#555555;
--line:#e2e2e0;--accent:#257de0;--accent-ink:#1757ac;--crit:#dc3c3d;--good:#006c10;
--r:10px;--s1:4px;--s2:8px;--s3:16px;--s4:24px;--s5:40px;
font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;background:var(--surface);
color:var(--text);margin:0}
@media (prefers-color-scheme:dark){:root:where(:not([data-theme="light"])) .k{color-scheme:dark;
--surface:#191919;--surface-2:#232323;--text:#efefef;--text-2:#a8a8a8;--line:#333333;
--accent:#338ced;--accent-ink:#84b9f3;--crit:#eb6263;--good:#0aac23}}
.k *{box-sizing:border-box}
.wrap{max-width:880px;margin:0 auto;padding:var(--s4) var(--s3) var(--s5)}
h1{font-size:15px;font-weight:600;color:var(--text-2);margin:0 0 var(--s1)}
h2{font-size:18px;margin:var(--s5) 0 var(--s2);text-wrap:balance}
.meta{color:var(--text-2);font-size:13px;margin:0}
.hero{margin:var(--s4) 0 var(--s3);padding:var(--s4);background:var(--surface-2);border-radius:var(--r)}
.hero .tag{font-size:13px;font-weight:600;color:var(--crit);letter-spacing:.02em}
.hero .big{font-size:30px;line-height:1.2;font-weight:700;margin:var(--s1) 0 var(--s2);text-wrap:balance}
.hero p{margin:0 0 var(--s2);max-width:62ch}
.hero ul{margin:var(--s2) 0 0;padding-left:20px}
.hero li{margin:var(--s1) 0}
.num{font-variant-numeric:tabular-nums}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(110px,1fr));gap:var(--s3);margin:var(--s3) 0}
.tile .v{font-size:22px;font-weight:700;font-variant-numeric:tabular-nums}
.tile .l{font-size:12px;color:var(--text-2)}
table{width:100%;border-collapse:collapse;font-size:14px;font-variant-numeric:tabular-nums}
th{text-align:left;font-weight:600;color:var(--text-2);font-size:12px;padding:var(--s2) var(--s2) var(--s2) 0;border-bottom:1px solid var(--line)}
td{padding:var(--s2) var(--s2) var(--s2) 0;border-bottom:1px solid var(--line);vertical-align:top}
td.r,th.r{text-align:right}
.note{color:var(--text-2);font-size:13px}
.flag{color:var(--crit);font-weight:600}
.ok{color:var(--good);font-weight:600}
.bars{margin:var(--s3) 0}
.brow{display:grid;grid-template-columns:minmax(92px,22%) 1fr 52px;align-items:center;gap:var(--s2);min-height:32px}
.brow:not(.axis):hover{background:var(--surface-2)}
.bl{font-size:14px}
.bv{font-size:14px;text-align:right}
.track{position:relative;height:14px}
.axis .track{height:18px}
.bar{position:absolute;left:0;top:0;bottom:0;background:var(--accent);border-radius:0 4px 4px 0}
.bar.lead{background:var(--accent-ink)}
.bline{position:absolute;top:-9px;bottom:-9px;border-left:1px dashed var(--text-2);z-index:1}
.bmark{position:absolute;transform:translateX(-50%);font-size:12px;color:var(--text-2);white-space:nowrap}
.scroll{overflow-x:auto;-webkit-overflow-scrolling:touch}
.scroll td,.scroll th{white-space:nowrap}
.scroll td.wrapcell{white-space:normal;min-width:200px}
.tile.wide{grid-column:span 2}
.post{background:var(--surface-2);border-radius:var(--r);padding:var(--s3);margin:var(--s3) 0}
.post pre{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit;margin:var(--s2) 0 0}
.post .h{display:flex;gap:var(--s2);flex-wrap:wrap;font-size:12px;color:var(--text-2)}
.post .h b{color:var(--text)}
.post .warn{font-size:13px;margin-top:var(--s2)}
#tip{position:fixed;pointer-events:none;background:var(--text);color:var(--surface);padding:6px 8px;
border-radius:6px;font-size:12px;line-height:1.4;max-width:260px;display:none;z-index:9}
"""

TIP_JS = """
const tip=document.getElementById('tip');
document.querySelectorAll('[data-tip]').forEach(el=>{
 el.addEventListener('mousemove',e=>{tip.textContent=el.dataset.tip;tip.style.display='block';
  tip.style.left=Math.min(e.clientX+12,innerWidth-270)+'px';tip.style.top=(e.clientY+12)+'px';});
 el.addEventListener('mouseleave',()=>{tip.style.display='none';});
});
"""


def _fmt(n: float | None, pct: bool = False, dp: int = 0) -> str:
    if n is None:
        return "n/a"
    if pct:
        return f"{100 * n:.1f}%"
    return f"{n:,.{dp}f}"


def _bars(rows, top: float, bench_at: float | None, aria: str) -> str:
    """Responsive horizontal bars in HTML (readable on a phone, unlike a scaled SVG).

    rows: (label, value, display_value, tooltip, emphasised)
    """
    out = [f'<div class="bars" role="img" aria-label="{E(aria)}">']
    if bench_at is not None:
        out.append(f'<div class="brow axis"><span></span><div class="track">'
                   f'<span class="bmark" style="left:{100 * bench_at / top:.1f}%">100 = benchmark</span>'
                   f'</div><span></span></div>')
    for label, value, shown, tipt, lead in rows:
        w = max(0.6, 100 * min(value, top) / top)
        bl = (f'<i class="bline" style="left:{100 * bench_at / top:.1f}%"></i>'
              if bench_at is not None else "")
        out.append(f'<div class="brow" data-tip="{E(tipt)}"><span class="bl">{E(label)}</span>'
                   f'<div class="track">{bl}<b class="bar{" lead" if lead else ""}" style="width:{w:.1f}%"></b></div>'
                   f'<span class="bv num">{E(shown)}{" ◀" if lead else ""}</span></div>')
    out.append("</div>")
    return "".join(out)


def _index_chart(res: FunnelResult) -> str:
    """Each step as an index vs benchmark (100 = benchmark). One axis, one series."""
    rows = []
    for s in res.stages:
        idx = 100 * (s.credible / s.benchmark) if s.benchmark else 0
        obs = ("n/a" if s.observed is None else
               (_fmt(s.observed, dp=0) + "/wk" if s.key == "reach" else _fmt(s.observed, pct=True)))
        bench = (_fmt(s.benchmark) + "/wk" if s.key == "reach" else _fmt(s.benchmark, pct=True))
        tipt = (f"{s.label}: index {idx:.0f}. Yours {obs}"
                + ("" if s.key == "reach" else f" (credibility-weighted {_fmt(s.credible, pct=True)}, "
                   f"weight {s.z:.0%} on your data)")
                + f". Benchmark {bench}.")
        rows.append((s.label, idx, f"{idx:.0f}", tipt, s.key == res.bottleneck))
    top = max(200, min(300, max(r[1] for r in rows) * 1.1))
    return _bars(rows, top, 100, "Funnel steps indexed to benchmark, 100 equals benchmark")


def _pillar_chart(stats) -> str:
    if not stats:
        return '<p class="note">No posts in this period.</p>'
    top = max(p.credible_per_1k for p in stats) * 1.1 or 1
    rows = [(p.pillar.replace("_", " "), p.credible_per_1k, f"{p.credible_per_1k:.1f}",
             f"{p.pillar.replace('_', ' ')}: {p.posts} posts, {p.reach:,} reached, "
             f"{p.intent} buying signals, {p.leads} leads. Observed {p.intent_per_1k}/1k, "
             f"credibility-weighted {p.credible_per_1k}/1k.", False) for p in stats]
    return _bars(rows, top, None, "Buying signals per 1,000 people reached, by content pillar")


def _wa_section(conn: sqlite3.Connection, agent_id: str, start: datetime, end: datetime) -> str:
    s, e = start.isoformat(), end.isoformat()
    acts = conn.execute(
        """SELECT action, status, COUNT(*) n FROM wa_actions WHERE agent_id=? AND created_at>=?
           AND created_at<? GROUP BY action, status""", (agent_id, s, e)).fetchall()
    if not acts:
        return ""
    count = {(r["action"], r["status"]): r["n"] for r in acts}
    mins = [
        (datetime.fromisoformat(r["first_contact_at"]) - datetime.fromisoformat(r["done_at"]))
        .total_seconds() / 60
        for r in conn.execute(
            """SELECT a.done_at, l.first_contact_at FROM wa_actions a JOIN leads l
               ON l.agent_id=a.agent_id AND l.lead_id=a.lead_id
               WHERE a.agent_id=? AND a.action='agent_alert' AND a.status='done'
               AND a.created_at>=? AND a.created_at<? AND l.first_contact_at IS NOT NULL""",
            (agent_id, s, e))]
    mins = sorted(m for m in mins if m >= 0)
    med = mins[len(mins) // 2] if mins else None
    failed = conn.execute(
        """SELECT COUNT(*) FROM wa_messages WHERE agent_id=? AND direction='out'
           AND status='failed' AND created_at>=? AND created_at<?""", (agent_id, s, e)).fetchone()[0]
    opted = conn.execute(
        "SELECT COUNT(*) FROM leads WHERE agent_id=? AND status='opted_out'", (agent_id,)).fetchone()[0]
    tiles = [
        (_fmt(count.get(("agent_alert", "done"), 0)), "lead alerts sent"),
        (_fmt(count.get(("agent_reminder", "done"), 0)), "reminders sent"),
        ("n/a" if med is None else f"{med:,.0f} min", "median alert to call"),
        (_fmt(opted), "leads opted out"),
        (_fmt(failed), "messages failed"),
    ]
    tiles_html = "".join(f'<div class="tile"><div class="v">{E(v)}</div><div class="l">{E(l)}</div></div>'
                         for v, l in tiles)
    return ("<h2>WhatsApp handoff</h2><p class=\"note\">Every consenting lead gets a WhatsApp "
            "message naming you, and you get an alert with their number. Your button taps "
            "(Called, No answer, Not interested) update this report automatically.</p>"
            f'<div class="tiles">{tiles_html}</div>')


def build(conn: sqlite3.Connection, agent_id: str, days: int = 30,
          base_url: str | None = None, synthetic: bool = False) -> str:
    agent = dict(conn.execute("SELECT * FROM agents WHERE agent_id=?", (agent_id,)).fetchone())
    res = analyze(conn, agent_id, days)
    start = datetime.fromisoformat(res.start)
    end = datetime.fromisoformat(res.end) + timedelta(days=1)
    plan, why = weekly_plan(conn, agent_id, start, end, base_url=base_url)
    c = res.counts

    won_kes = conn.execute(
        "SELECT COALESCE(SUM(premium_kes),0) FROM leads WHERE agent_id=? AND won_at>=? AND won_at<?",
        (agent_id, start.isoformat(), end.isoformat())).fetchone()[0]

    if res.bottleneck:
        headline, actions = DIAGNOSIS[res.bottleneck]
        lever = dict(res.ranked_levers)[res.bottleneck]
        uplift = (f"Bringing {STAGE_LABELS[res.bottleneck].lower()} up to benchmark would "
                  f"multiply expected policies by about {lever:.1f}x, roughly "
                  f"{res.uplift_if_fixed:.1f} more a month at your current activity.")
        hero = (f'<div class="hero"><div class="tag">Biggest leak: {E(STAGE_LABELS[res.bottleneck])}</div>'
                f'<div class="big">{E(headline)}</div><p>{E(uplift)}</p>'
                f'<ul>{"".join(f"<li>{E(a)}</li>" for a in actions)}</ul></div>')
    else:
        hero = ('<div class="hero"><div class="tag ok">No step below benchmark</div>'
                '<div class="big">Every step is at or above benchmark.</div>'
                '<p>Grow by posting more often and testing new pillars.</p></div>')

    sp = res.speed
    tiles = [
        (_fmt(c["reach"] / res.weeks), "reached / week"),
        (_fmt(c["engagements"]), "engagements"),
        (_fmt(c["intent_signals"]), "buying signals"),
        (_fmt(c["leads"]), "leads"),
        (_fmt(c["contacted"]), "contacted"),
        (_fmt(c["quoted"]), "quoted"),
        (_fmt(c["won"]), "policies won"),
        ("KES " + _fmt(won_kes), "premium won"),
    ]
    tiles_html = "".join(
        f'<div class="tile{" wide" if l == "premium won" else ""}"><div class="v">{E(v)}</div>'
        f'<div class="l">{E(l)}</div></div>' for v, l in tiles)

    stage_rows = "".join(
        f"<tr><td>{E(s.label)}{' <span class=flag>biggest leak</span>' if s.key == res.bottleneck else ''}</td>"
        f"<td class=r>{_fmt(s.numerator, dp=0)}</td><td class=r>{_fmt(s.denominator, dp=0) if s.key != 'reach' else ''}</td>"
        f"<td class=r>{('n/a' if s.observed is None else _fmt(s.observed, pct=True)) if s.key != 'reach' else ''}</td>"
        f"<td class=r>{_fmt(s.credible, pct=True) if s.key != 'reach' else _fmt(s.credible) + '/wk'}</td>"
        f"<td class=r>{_fmt(s.benchmark, pct=True) if s.key != 'reach' else _fmt(s.benchmark) + '/wk'}</td>"
        f"<td class=r>{s.z:.0%}</td></tr>" for s in res.stages)

    speed_line = (f"Median time to first contact: <b class=num>{_fmt(sp['median_hours_to_first_contact'], dp=1)} h</b>. "
                  f"Contacted within 1 hour: <b class=num>{_fmt(sp['share_within_1h'], pct=True)}</b>. "
                  f"Unanswered after 24 h: <b class='num {'flag' if sp['unanswered_over_24h'] else ''}'>"
                  f"{sp['unanswered_over_24h']}</b>.")

    open_leads = conn.execute(
        """SELECT lead_id, name, phone, product_interest, source_platform, created_at,
                  consent_marketing FROM leads
           WHERE agent_id=? AND first_contact_at IS NULL AND status='new'
           ORDER BY created_at DESC LIMIT 15""", (agent_id,)).fetchall()
    lead_rows = "".join(
        f"<tr><td>{E(r['name'] or r['lead_id'])}</td><td class=num>{E(r['phone'] or '')}</td>"
        f"<td>{E((r['product_interest'] or '').replace('_', ' '))}</td><td>{E(r['source_platform'] or '')}</td>"
        f"<td class=r>{(end - datetime.fromisoformat(r['created_at'])).total_seconds() / 3600:,.0f} h</td>"
        f"<td>{'yes' if r['consent_marketing'] else '<span class=flag>ask first</span>'}</td></tr>"
        for r in open_leads)

    hot_unreplied = conn.execute(
        """SELECT c.text, c.platform, c.created_at FROM comments c
           WHERE c.agent_id=? AND c.intent_label='hot' AND c.created_at>=?
           ORDER BY c.created_at DESC LIMIT 8""", (agent_id, start.isoformat())).fetchall()
    objections = conn.execute(
        """SELECT text, COUNT(*) n FROM comments WHERE agent_id=? AND intent_label='objection'
           AND created_at>=? GROUP BY text ORDER BY n DESC LIMIT 5""",
        (agent_id, start.isoformat())).fetchall()

    posts_html = []
    for p in plan:
        warns = "".join(f'<div class="warn {"flag" if f.severity == "block" else "note"}">'
                        f'{"Fix before posting: " if f.severity == "block" else "Check: "}{E(f.detail)}</div>'
                        for f in p.findings)
        posts_html.append(
            f'<div class="post"><div class="h"><b>{E(p.pillar.replace("_", " "))}</b>'
            f'<span>{E(p.format)}</span><span>{E((p.product or "any product").replace("_", " "))}</span>'
            f'{f"<span>keyword {E(p.cta_keyword)}</span>" if p.cta_keyword else ""}</div>'
            f'<pre>{E(p.text)}</pre>{warns}</div>')
    forced = "".join(f"<li>{E(f)}</li>" for f in why["forced"])

    banner = ('<p class="flag">SYNTHETIC DEMO DATA. Agents, insurers, leads and results are '
              'invented to show how the report works.</p>' if synthetic else "")
    notes = "".join(f"<li>{E(n)}</li>" for n in res.notes)

    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Kipimo report: {E(agent['name'])}</title><style>{CSS}</style></head>
<body class="k"><div class="wrap">
{banner}
<h1>{E(agent['name'])} · {E(agent.get('insurer') or '')}</h1>
<p class="meta num">{E(res.start)} to {E(res.end)} · benchmarks: {E(res.benchmark_source)}</p>
{hero}
<div class="tiles">{tiles_html}</div>

<h2>Where each step stands against benchmark</h2>
<p class="note">100 means at benchmark. Shorter bars are leaks. Rates are credibility-weighted:
with little data they lean on the benchmark, so one lucky week does not mislead.</p>
{_index_chart(res)}
<div class="scroll"><table><thead><tr><th>Step</th><th class=r>Count</th><th class=r>Out of</th><th class=r>Your rate</th>
<th class=r>Weighted</th><th class=r>Benchmark</th><th class=r>Weight on you</th></tr></thead>
<tbody>{stage_rows}</tbody></table></div>
{f'<ul class="note">{notes}</ul>' if notes else ''}

<h2>Leads waiting for a call</h2>
<p>{speed_line}</p>
{'<div class="scroll"><table><thead><tr><th>Lead</th><th>Phone</th><th>Product</th><th>From</th><th class=r>Waiting</th><th>Consent to market</th></tr></thead><tbody>' + lead_rows + '</tbody></table></div>' if lead_rows else '<p class="ok">Every lead has been contacted.</p>'}

{_wa_section(conn, agent_id, start, end)}

<h2>Recent buying comments: reply, then move to DM</h2>
{'<div class="scroll"><table><thead><tr><th>Comment</th><th>Platform</th><th>When</th></tr></thead><tbody>' + ''.join(f"<tr><td class=wrapcell>{E(r['text'])}</td><td>{E(r['platform'])}</td><td class=num>{E(r['created_at'][:16].replace('T', ' '))}</td></tr>" for r in hot_unreplied) + '</tbody></table></div>' if hot_unreplied else '<p class="note">No buying comments logged in this period.</p>'}

<h2>Which content brings buyers</h2>
<p class="note">Buying signals (clicks, DMs, buying comments, plus 3 per captured lead) per 1,000 people reached,
credibility-weighted. Likes are not counted.</p>
{_pillar_chart(why['pillar_stats'])}

<h2>Objections people are raising</h2>
{'<div class="scroll"><table><thead><tr><th>Comment</th><th class=r>Times</th></tr></thead><tbody>' + ''.join(f"<tr><td class=wrapcell>{E(r['text'])}</td><td class=r>{r['n']}</td></tr>" for r in objections) + '</tbody></table></div><p class="note">Answer these publicly. Each one is a myth-busting post waiting to be made.</p>' if objections else '<p class="note">No objections logged.</p>'}

<h2>Next week: {len(plan)} posts</h2>
<p class="note">Slots go to the pillars that have brought you buyers, with room to test others.
{f'Also included: <ul>{forced}</ul>' if forced else ''}</p>
{''.join(posts_html)}
<p class="note">Generated by Kipimo. Contains personal data of leads: do not forward.</p>
</div><div id="tip" role="tooltip"></div><script>{TIP_JS}</script></body></html>"""


def write(conn: sqlite3.Connection, agent_id: str, out_dir: str | Path, **kw) -> Path:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"report_{agent_id}.html"
    path.write_text(build(conn, agent_id, **kw), encoding="utf-8")
    return path
