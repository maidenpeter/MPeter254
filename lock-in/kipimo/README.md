# Kipimo

Social media analytics, curated posts and lead tracking for insurance agents.
The point is diagnosis: each agent sees which step of their funnel is losing
business, from people seeing a post to a signed policy, and what to do about it.

Kipimo (Swahili: a measure, a gauge) is a working name.

## What an agent gets

One report per agent, a single HTML file that opens offline on a phone:

1. **Biggest leak.** The weakest funnel step, in plain words, with how many
   more policies a month fixing it is worth, plus 3 or 4 concrete actions.
2. **Funnel against benchmark.** Every step as an index (100 = benchmark),
   with the raw counts and rates underneath.
3. **Leads waiting for a call.** Uncontacted leads, how long they have waited,
   and whether the agent has marketing consent.
4. **Recent buying comments.** "Bei ni ngapi?" and similar, so none get missed.
5. **Which content brings buyers.** Content pillars ranked by buying signals
   per 1,000 people reached. Likes don't count.
6. **Objections.** "Insurance hawalipi" and friends, counted, each one a
   myth-busting post to make.
7. **Next week's posts.** Curated, filled in with the agent's details and
   tracking link, and checked by the compliance linter.

## Quick start

Python 3.10+, no third-party dependencies (pytest for tests).

```bash
cd lock-in/kipimo
python3 -m kipimo.cli demo              # synthetic data -> out/report_DEMO-*.html
python3 -m pytest -q                    # 30 tests

# real data
python3 -m kipimo.cli import data/sample   # or your own folder of CSVs
python3 -m kipimo.cli analyze AG001
python3 -m kipimo.cli report AG001 --link https://your-quote-form
python3 -m kipimo.cli plan AG001
python3 -m kipimo.cli lint "Guaranteed lowest price on motor cover!"
python3 -m kipimo.cli classify "Niko interested, bei ni ngapi?"
python3 -m kipimo.cli handoff AG001     # queue leads for the future WhatsApp layer
```

The demo has three fictional agents, each built with a known weak point
(slow follow-up, no calls to action, low reach). The engine finds all three;
`tests/test_funnel.py` asserts it.

## How the diagnosis works

The funnel, per agent and period:

```
reach -> engagement -> buying intent -> lead captured -> contacted -> quoted -> won
```

| Step | Rate | Typical fix |
|---|---|---|
| Reach | people reached per week vs target | post consistently, short video, collaborations |
| Engagement | engagements / reach | better hooks, local stories, agent on camera |
| Buying intent | clicks + DMs + buying comments / engagements | one clear call to action per post |
| Lead capture | leads / buying signals | reply within the hour, one short capture form |
| Follow-up | contacted / leads | speed to lead (the WhatsApp layer's job) |
| Quoting | quoted / contacted | qualification script, rate cards ready |
| Closing | won / quoted | follow-up cadence, instalment options |

**Credibility weighting.** One agent's rates are small samples. Each rate is
blended with the benchmark, Bühlmann style: `rate = Z * observed + (1 - Z) * benchmark`,
with `Z = n / (n + k)`. Three leads and the follow-up rate sits near the
benchmark; three hundred and it is the agent's own. The `k` values are in
`funnel.py`.

**Bottleneck.** The funnel is a product of rates, so raising step *i* to
benchmark multiplies expected wins by `benchmark_i / rate_i`. The step with
the largest multiplier is the biggest leak. This ranks where effort pays; it
is not a sales forecast.

**Benchmarks.** The starter values in `funnel.py` are placeholder assumptions.
I found no published funnel benchmarks for Kenyan insurance agents. Once 5 or
more agents have enough data at a step, the cohort median replaces the
placeholder for that step automatically, and the report says which source it
used.

## Content curation

* `content/templates.json`: 25 post templates across 9 pillars (education,
  myth busting, claims stories, testimonials, seasonal, product spotlight,
  offers, engagement, personal brand) and 10 product lines, in English,
  Swahili and Sheng mixes. Each has a unique comment keyword for attribution.
* Seasonal hooks follow the Kenyan calendar: January school fees, the long
  (March to May) and short (October to November) rains, Easter, August and
  December travel.
* `content/recommend.py`: next week's slots go to pillars that have produced
  buying signals for this agent (Beta posterior per pillar, Thompson
  sampling), with untested pillars still getting tried. Repeated objections in
  comments force a myth-busting slot; an in-season template forces a seasonal one.
* `content/compliance.py`: blocks absolute claims (guaranteed, 100%, cheapest,
  no exclusions, instant payout, quoted returns) and client personal data
  (phone numbers, plates, KRA PINs, ID numbers); warns on missing agent and
  insurer disclosure and on SHA/SHIF/NHIF statements. Every template passes
  it (tested).

## Leads

* `leads/intent.py`: scores comments and DMs as hot, warm, cold, objection or
  spam, with English, Swahili and Sheng cues. Rule-based so it is auditable;
  the interface stays the same if a model replaces it.
* `leads/attribution.py`: UTM tracking links per post and comment-keyword
  matching, so leads trace back to the post that produced them.
* Consent is stored per lead and shown on the report.

## WhatsApp layer (later)

`leads/handoff.py` is the seam. New leads are queued in `handoff_outbox`
today; only leads with explicit marketing consent and a phone number become
`pending`, the rest are `blocked_no_consent`. Consent is re-checked at send
time. Building the layer means writing one `Channel` class against the
WhatsApp Business Platform. Nothing in analytics changes.

## Getting data in

| Source | Status | Notes |
|---|---|---|
| CSV (`data/sample/`) | works | Covers Meta Business Suite and TikTok exports after column mapping, or a weekly manual sheet. |
| Instagram Graph API (`ingest/meta_graph.py`) | written, not run live | Needs a Business/Creator account linked to a Facebook Page, plus Meta App Review and business verification. |
| Personal Facebook profiles, WhatsApp Status | no API | Manual entry only. Many agents sell here, so plan for it. |
| TikTok, LinkedIn | not started | Each has its own API approval process. |

A social analytics aggregator with an API is a possible shortcut while App
Review is pending.

## Regulatory notes (check before launch)

These are pointers from research on 19 Dec 2026, not legal advice.

* **Misleading adverts.** The Insurance Act lists s.164, "Misleading
  advertisements, etc. prohibited". IRA has also required insurers running
  adverts on any media platform to have them independently reviewed for
  factuality and clarity. IRA proposed new intermediary and market-conduct
  rules in 2025; I could not confirm whether they were enacted.
* **Direct marketing.** The Data Protection (General) Regulations 2021,
  Part III (regs 14 to 16), limit commercial use of personal data: data
  collected from the person, told it is for marketing, with consent or a
  simple opt-out, and not opted out. Opt-outs must be free and easy.
* **ODPC registration.** The Registration Regulations' Third Schedule
  reportedly lists financial services (insurance included) and direct
  marketing, which removes the small-business exemption. Kipimo processes
  lead data for agents, so NuruOps would likely register as a data processor
  and agents as controllers. Confirm against the gazetted text.
* **Platform terms.** Scraping comments from accounts the agent does not
  own, or from groups, breaks platform terms and the DPA. Kipimo only reads
  the agent's own accounts.

## Limitations

* Starter benchmarks are assumptions until cohort data exists.
* Keyword taxonomies will mis-tag some captions and comments. Fine for
  pillar-level trends, not for judging single posts.
* Store all timestamps in one timezone (EAT or UTC). The Graph adapter
  writes UTC.
* Leads with no `source_post_id` count in the funnel but not in pillar
  attribution.
* Reports contain lead names and phone numbers. Send each one only to its agent.

## Layout

```
kipimo/
  cli.py              commands
  db.py               SQLite schema (personal data only in leads and comments)
  funnel.py           funnel, credibility weighting, bottleneck
  report.py           HTML report
  synth.py            synthetic demo data
  ingest/             csv_import.py, meta_graph.py
  content/            taxonomy, templates.json, library, compliance, recommend
  leads/              intent, attribution, handoff (WhatsApp seam)
data/sample/          CSV headers with example rows
tests/                pytest suite
```

## Sources

* [Insurance Act, IRA consolidated regulations (2023)](https://www.ira.go.ke/assets/file/insurance-regulations-updated-2023.pdf)
* [IRA directive on independent review of insurer adverts](https://www.mfw4a.org/news/kenyan-insurance-authorities-issue-new-rules-improve-confidence-sector)
* [EY on IRA draft regulations](https://taxnews.ey.com/news/2026-0409-kenyas-insurance-regulatory-authority-issues-draft-regulations-key-changes-and-implications), [Bowmans on proposed changes](https://bowmanslaw.com/insights/kenya-proposed-regulatory-changes-to-insurance-sector/)
* [Data Protection (General) Regulations 2021, Kenya Law](https://new.kenyalaw.org/akn/ke/act/ln/2021/263), [ODPC copy](https://www.odpc.go.ke/wp-content/uploads/2024/03/THE-DATA-PROTECTION-GENERAL-REGULATIONS-2021-1.pdf)
* [Registration Regulations 2021, Kenya Law](https://new.kenyalaw.org/akn/ke/act/ln/2021/265/eng@2022-12-31), [ODPC registration guidance](https://www.odpc.go.ke/wp-content/uploads/2024/02/ODPC-Guidance-Note-on-Registration-of-Data-Controllers-and-Data-Processors.pdf), [Clyde & Co on intermediaries as processors](https://www.clydeco.com/en/insights/2026/03/health-data-protection-in-kenya-strategic-complian)
* [Instagram media insights reference](https://developers.facebook.com/docs/instagram-platform/reference/instagram-media/insights/), [Graph API v22.0 changelog](https://developers.facebook.com/docs/graph-api/changelog/version22.0)
