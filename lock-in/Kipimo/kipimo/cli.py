"""Command line: kipimo <command> [options]

  demo                         generate synthetic data, import it, write reports
  import  FOLDER               import agents/posts/comments/leads.csv from FOLDER
  analyze AGENT_ID             print the funnel diagnosis
  report  AGENT_ID             write the HTML report
  plan    AGENT_ID             print next week's curated posts
  lint    "post text"          check a post before publishing
  classify "comment text"      score buying intent of a comment or DM
  handoff AGENT_ID             queue new consenting leads for WhatsApp handoff

WhatsApp layer (dry run unless KIPIMO_WA_DRY_RUN=0; see README for env vars):
  wa-agent AGENT_ID --phone 07.. --opt-in [--lang sw]   set an agent's alert number
  wa-run                       queue, hand off and send everything due (cron: every minute)
  wa-serve [--port 8080]       run the webhook locally (put HTTPS in front for Meta)
  wa-templates [--submit]      print, or submit to Meta, the message templates
  wa-demo                      scripted walk-through of the whole flow, nothing sent

Web UI:
  ui [--demo] [--port 8000] [--host 0.0.0.0] [--secure-cookies]
                               dashboard at http://127.0.0.1:8000 (--host to reach it from a phone)
  user add NAME (--admin | --agent AGENT_ID)   create a login (password asked twice)
  user list | user remove NAME | user passwd NAME
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta
from pathlib import Path

from . import report, synth
from .content.compliance import is_publishable, lint
from .content.recommend import weekly_plan
from .db import connect
from .funnel import DIAGNOSIS, STAGE_LABELS, analyze
from .ingest.csv_import import import_folder
from .leads.handoff import enqueue
from .leads.intent import classify


def _print_funnel(res) -> None:
    print(f"Agent {res.agent_id}  {res.start} to {res.end}  (benchmarks: {res.benchmark_source})")
    print(f"{'step':<14}{'count':>9}{'of':>9}{'yours':>9}{'weighted':>10}{'bench':>9}{'index':>7}")
    for s in res.stages:
        if s.key == "reach":
            print(f"{s.label:<14}{s.numerator:>9,.0f}{'':>9}{'':>9}{s.credible:>10,.0f}"
                  f"{s.benchmark:>9,.0f}{100 * s.credible / s.benchmark:>7.0f}")
            continue
        obs = "n/a" if s.observed is None else f"{100 * s.observed:.1f}%"
        print(f"{s.label:<14}{s.numerator:>9,.0f}{s.denominator:>9,.0f}{obs:>9}"
              f"{100 * s.credible:>9.1f}%{100 * s.benchmark:>8.1f}%"
              f"{100 * s.credible / s.benchmark:>7.0f}")
    sp = res.speed
    print(f"\nSpeed to lead: median {sp['median_hours_to_first_contact']} h, "
          f"{sp['share_within_1h']} within 1 h, {sp['unanswered_over_24h']} unanswered > 24 h")
    if res.bottleneck:
        head, actions = DIAGNOSIS[res.bottleneck]
        print(f"\nBIGGEST LEAK: {STAGE_LABELS[res.bottleneck]}. {head}")
        print(f"Fixing it to benchmark: about {dict(res.ranked_levers)[res.bottleneck]:.1f}x "
              f"expected policies (+{res.uplift_if_fixed:.1f}/month)")
        for a in actions:
            print(f"  - {a}")
        others = [f"{STAGE_LABELS[k]} {v:.1f}x" for k, v in res.ranked_levers[1:]]
        if others:
            print("Next levers: " + ", ".join(others))
    for n in res.notes:
        print(f"note: {n}")


def _read_password(from_stdin: bool) -> str:
    if from_stdin:
        return sys.stdin.readline().rstrip("\n")
    import getpass
    pw = getpass.getpass("Password (10+ characters): ")
    if getpass.getpass("Again: ") != pw:
        raise SystemExit("Passwords do not match.")
    return pw


def _user_cmd(a) -> int:
    from . import auth
    conn = connect(a.db)
    if a.action == "list":
        for r in auth.list_users(conn):
            lock = f"  locked until {r['locked_until']}" if r["locked_until"] else ""
            print(f"{r['username']:<20} {r['role']:<6} {r['agent_id'] or '':<12} {r['created_at'] or ''}{lock}")
        return 0
    if not a.username:
        raise SystemExit("username required")
    try:
        if a.action == "add":
            if not (a.admin or a.agent):
                raise SystemExit("give --admin or --agent AGENT_ID")
            u = auth.add_user(conn, a.username, _read_password(a.password_stdin),
                              "admin" if a.admin else "agent", a.agent)
            print(f"created {u.role} {u.username}" + (f" for {u.agent_id}" if u.agent_id else ""))
        elif a.action == "passwd":
            auth.set_password(conn, a.username, _read_password(a.password_stdin))
            print("password changed; existing sessions signed out")
        elif a.action == "remove":
            print("removed" if auth.remove_user(conn, a.username) else "no such user")
    except ValueError as e:
        raise SystemExit(str(e))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="kipimo", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default="kipimo.db")
    sub = ap.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("demo")
    d.add_argument("--out", default="out")
    i = sub.add_parser("import")
    i.add_argument("folder")
    for name in ("analyze", "report", "plan", "handoff"):
        p = sub.add_parser(name)
        p.add_argument("agent_id")
        p.add_argument("--days", type=int, default=30)
        p.add_argument("--out", default="out")
        p.add_argument("--link", default=None, help="base quote-form URL for tracking links")
    lt = sub.add_parser("lint")
    lt.add_argument("text")
    lt.add_argument("--insurer", default=None)
    cl = sub.add_parser("classify")
    cl.add_argument("text")
    wa = sub.add_parser("wa-agent")
    wa.add_argument("agent_id")
    wa.add_argument("--phone", required=True)
    wa.add_argument("--opt-in", action="store_true",
                    help="the agent agreed to receive lead alerts on WhatsApp")
    wa.add_argument("--lang", choices=["en", "sw"], default=None)
    sub.add_parser("wa-run")
    ws = sub.add_parser("wa-serve")
    ws.add_argument("--port", type=int, default=8080)
    wt = sub.add_parser("wa-templates")
    wt.add_argument("--submit", action="store_true")
    sub.add_parser("wa-demo")
    ui = sub.add_parser("ui")
    ui.add_argument("--port", type=int, default=8000)
    ui.add_argument("--demo", action="store_true", help="fresh synthetic database in out/")
    ui.add_argument("--host", default="127.0.0.1",
                    help="0.0.0.0 to reach it from other devices (needs at least one user)")
    ui.add_argument("--secure-cookies", action="store_true", help="set when served behind HTTPS")
    us = sub.add_parser("user")
    us.add_argument("action", choices=["add", "list", "remove", "passwd"])
    us.add_argument("username", nargs="?")
    role = us.add_mutually_exclusive_group()
    role.add_argument("--admin", action="store_true")
    role.add_argument("--agent", metavar="AGENT_ID")
    us.add_argument("--password-stdin", action="store_true", help="read the password from stdin")

    a = ap.parse_args(argv)

    if a.cmd == "lint":
        fs = lint(a.text, a.insurer)
        for f in fs:
            print(f"[{f.severity}] {f.rule}: {f.detail}")
        print("publishable" if is_publishable(fs) else "NOT publishable")
        return 0 if is_publishable(fs) else 1
    if a.cmd == "classify":
        r = classify(a.text)
        print(f"{r.label} score={r.score} product={r.product} cues={', '.join(r.cues)}")
        return 0

    if a.cmd == "ui":
        from .web import seed_demo, serve
        opts = dict(host=a.host, secure_cookies=a.secure_cookies)
        if a.demo:
            from .funnel import latest_date
            from .whatsapp.config import now_eat
            db_path, logins = seed_demo("out")
            # Synthetic data ends on a fixed date; run the demo clock from there.
            offset = latest_date(connect(db_path)) - now_eat()
            serve(db_path, a.port, synthetic=True, clock=lambda: now_eat() + offset,
                  demo_logins=logins, **opts)
        else:
            serve(a.db, a.port, **opts)
        return 0
    if a.cmd == "user":
        return _user_cmd(a)
    if a.cmd == "wa-demo":
        from .whatsapp.demo import run
        print("\n".join(run()))
        return 0
    if a.cmd == "wa-templates":
        import json

        from .whatsapp.client import CloudClient
        from .whatsapp.config import WAConfig
        from .whatsapp.templates import all_submissions
        defs = all_submissions()
        if not a.submit:
            print(json.dumps(defs, indent=2, ensure_ascii=False))
            return 0
        client = CloudClient(WAConfig.from_env())
        for d in defs:
            print(d["name"], d["language"], client.submit_template(d))
        return 0

    if a.cmd == "demo":
        out = Path(a.out)
        db_path = out / "demo.db"
        if db_path.exists():
            db_path.unlink()
        data = synth.generate(out / "synthetic_csv")
        conn = connect(db_path)
        print("imported", import_folder(conn, data))
        for agent_id in [ag["agent_id"] for ag in synth.AGENTS]:
            print()
            _print_funnel(analyze(conn, agent_id))
            path = report.write(conn, agent_id, out, synthetic=True,
                                base_url="https://example.com/quote")
            print(f"report: {path}")
        return 0

    conn = connect(a.db)
    if a.cmd == "import":
        print(import_folder(conn, a.folder))
    elif a.cmd == "analyze":
        _print_funnel(analyze(conn, a.agent_id, a.days))
    elif a.cmd == "report":
        print(report.write(conn, a.agent_id, a.out, days=a.days, base_url=a.link))
    elif a.cmd == "plan":
        res = analyze(conn, a.agent_id, a.days)
        start = datetime.fromisoformat(res.start)
        end = datetime.fromisoformat(res.end) + timedelta(days=1)
        plan, why = weekly_plan(conn, a.agent_id, start, end, base_url=a.link)
        print("allocation:", why["allocation"], "| forced:", why["forced"] or "none")
        for p in plan:
            print("\n" + "=" * 60)
            print(f"{p.pillar} | {p.format} | {p.product or 'any'} | "
                  f"{'OK' if p.publishable else 'FIX FIRST'}")
            print(p.text)
            for f in p.findings:
                print(f"  [{f.severity}] {f.detail}")
    elif a.cmd == "handoff":
        print(enqueue(conn, a.agent_id))
    elif a.cmd == "wa-agent":
        from .whatsapp.phone import normalize_ke
        if not normalize_ke(a.phone):
            print("not a valid Kenyan mobile number")
            return 1
        sets, args = ["whatsapp_phone=?"], [a.phone]
        if a.opt_in:
            sets.append("wa_opt_in=1")
        if a.lang:
            sets.append("wa_language=?")
            args.append(a.lang)
        cur = conn.execute(f"UPDATE agents SET {', '.join(sets)} WHERE agent_id=?",
                           [*args, a.agent_id])
        conn.commit()
        print("updated" if cur.rowcount else "no such agent")
    elif a.cmd == "wa-run":
        from .leads.handoff import dispatch
        from .whatsapp.client import CloudClient, RecordingTransport
        from .whatsapp.config import WAConfig
        from .whatsapp.sequence import WhatsAppChannel, run_due
        cfg = WAConfig.from_env()
        client = CloudClient(cfg)
        queued = {r[0]: enqueue(conn, r[0]) for r in conn.execute("SELECT agent_id FROM agents")}
        handed = dispatch(conn, WhatsAppChannel(conn, cfg))
        ran = run_due(conn, client, cfg)
        print("queued:", queued, "| handed off:", handed, "| steps:", dict(ran))
        if isinstance(client.transport, RecordingTransport):
            print(f"DRY RUN: {len(client.transport.sent)} message(s) recorded, none sent.")
    elif a.cmd == "wa-serve":
        from wsgiref.simple_server import make_server

        from .whatsapp.client import CloudClient
        from .whatsapp.config import WAConfig
        from .whatsapp.webhook import make_app
        cfg = WAConfig.from_env()
        if not cfg.app_secret:
            print("warning: KIPIMO_WA_APP_SECRET not set, every POST will be rejected")
        app = make_app(lambda: connect(a.db), CloudClient(cfg), cfg)
        print(f"webhook on http://127.0.0.1:{a.port}/webhook (dry run: {cfg.dry_run})")
        make_server("127.0.0.1", a.port, app).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
