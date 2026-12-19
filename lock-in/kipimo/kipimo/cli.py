"""Command line: kipimo <command> [options]

  demo                         generate synthetic data, import it, write reports
  import  FOLDER               import agents/posts/comments/leads.csv from FOLDER
  analyze AGENT_ID             print the funnel diagnosis
  report  AGENT_ID             write the HTML report
  plan    AGENT_ID             print next week's curated posts
  lint    "post text"          check a post before publishing
  classify "comment text"      score buying intent of a comment or DM
  handoff AGENT_ID             queue new leads for the (future) WhatsApp layer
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
    return 0


if __name__ == "__main__":
    sys.exit(main())
