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
cd lock-in/Kipimo
python3 -m kipimo.cli demo              # synthetic data -> out/report_DEMO-*.html
python3 -m kipimo.cli ui --demo         # web dashboard -> http://127.0.0.1:8000
python3 -m pytest -q                    # 98 tests

# real data
python3 -m kipimo.cli import data/sample   # or your own folder of CSVs
python3 -m kipimo.cli analyze AG001
python3 -m kipimo.cli report AG001 --link https://your-quote-form
python3 -m kipimo.cli plan AG001
python3 -m kipimo.cli lint "Guaranteed lowest price on motor cover!"
python3 -m kipimo.cli classify "Niko interested, bei ni ngapi?"
python3 -m kipimo.cli handoff AG001     # queue consenting leads for WhatsApp

# WhatsApp handoff (dry run by default: nothing is sent)
python3 -m kipimo.cli wa-demo           # scripted walk-through of the whole flow
python3 -m kipimo.cli wa-agent AG001 --phone 0712345678 --opt-in --lang sw
python3 -m kipimo.cli wa-run            # cron, every minute
python3 -m kipimo.cli wa-serve          # webhook, local
python3 -m kipimo.cli wa-templates      # template definitions for Meta
```

The demo has three fictional agents, each built with a known weak point
(slow follow-up, no calls to action, low reach). The engine finds all three;
`tests/test_funnel.py` asserts it.

## Dashboard

A local web app over the same database, standard library only.

```bash
python3 -m kipimo.cli ui --demo          # fresh synthetic database, out/ui_demo.db, demo logins printed
python3 -m kipimo.cli ui                 # your kipimo.db
python3 -m kipimo.cli ui --port 8080

python3 -m kipimo.cli user add marion --admin          # sees every agent
python3 -m kipimo.cli user add wanjiku --agent AG001   # sees only AG001
python3 -m kipimo.cli user list | remove NAME | passwd NAME
```

| Page | What it does |
|---|---|
| Sign in | Username and password, once any account exists |
| Agents (`/`) | Every agent's biggest leak, leads, share contacted, median time to first call, wins, premium |
| Dashboard | The agent's report: leak, funnel against benchmark, content, objections |
| Leads | Add a lead (with a consent box), filter by status, mark Called, Quoted, Won (with KES premium) or Lost. Each row shows its WhatsApp handoff state; the phone number is tap-to-call with a WhatsApp chat link |
| Next week's posts | The curated plan, one Copy button per post, tracking links from a quote form URL |
| WhatsApp | Agent alert number, language and opt-in, a button to hand off new leads and send what is due, scheduled steps, message log |
| Post checker | Runs the compliance linter on a draft post and the intent scorer on a comment |

Adding a lead with consent hands it off on WhatsApp straight away (dry run
unless `KIPIMO_WA_DRY_RUN=0`). Marking a lead cancels its pending reminders.
The same app answers the WhatsApp webhook at `/webhook`.

In `--demo` mode the clock is set to the end of the synthetic data, so lead
ages read as they would on the day the data ends.

### Accounts and access

With no accounts the dashboard is open, but only to requests addressed to
localhost: one operator on one machine. Once any account exists, every page
needs a login.

* An `agent` account sees only its own agent. Other agents' pages and posts to
  them return 403. An `admin` sees everything.
* Passwords: at least 10 characters, stored as scrypt hashes. Five wrong tries
  lock the account for 15 minutes.
* Sessions last 7 days. The cookie is HttpOnly and SameSite=Lax; the database
  keeps only a SHA-256 of the token, so a copy of the database cannot be used
  to log in. `user passwd` signs out every session of that user.
* Requests are refused unless the Host is localhost, an IP address, or a name in
  `KIPIMO_ALLOWED_HOSTS` (comma separated). That blocks DNS rebinding. Form posts
  from another origin are refused.

### On a phone

On the same Wi-Fi, for testing:

```bash
python3 -m kipimo.cli ui --host 0.0.0.0   # prints http://<laptop-ip>:8000 for the phone
```

It refuses to listen beyond the laptop until an account exists. This is plain
HTTP: anyone on the network can read passwords and lead details in transit, so
keep it to your own network and test data. For real agents, run it on a server
behind HTTPS (a reverse proxy such as Caddy or nginx), set
`KIPIMO_ALLOWED_HOSTS` to the domain, and start it with `--secure-cookies`.
Where that server sits is a data-protection decision: see the DPA s.48
cross-border note under "Things to settle before launch".

Leads pages switch to one card per lead on narrow screens.

### Phone demo without a server

`tools/build_phone_demo.py` writes `out/phone/`: a page that runs this package
unchanged in the browser through Pyodide (Python compiled to WebAssembly), on
synthetic data, with demo logins shown on the sign-in page. Nothing leaves the
browser, no WhatsApp message is sent, and reloading starts fresh. The first load
downloads up to 14 MB (about half that compressed). It is for showing the
product, never for real leads.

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
| Follow-up | contacted / leads | speed to lead: the WhatsApp handoff |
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

## WhatsApp handoff

The follow-up leak is usually the costliest: leads ask, then wait hours for a
call. The handoff gets the agent onto every consenting lead within minutes,
and the agent's button taps feed the funnel directly.

```
lead captured (consent + Kenyan mobile)
  t+0       lead:  "Hi Jane, thanks for asking about motor cover. Demo Agent, an
                   IRA-licensed agent for Example Insurance, will contact you
                   shortly. Reply STOP to stop these messages."  [Chat with your agent]
  t+0       agent: "New lead: Jane asked about motor cover from your Instagram post.
                   Phone: 07..."  [Chat with lead] [Called] [No answer] [Not interested]
  t+60 min  agent: reminder, only if not yet marked contacted
  t+4 h     agent: second reminder, same condition
```

| Agent taps | Effect |
|---|---|
| Called | `first_contact_at` set, status `contacted`, reminders cancelled |
| No answer | reminder rebooked in 2 hours |
| Not interested | status `lost`, reminders cancelled |

Lead replies are forwarded to the agent, and the lead gets one auto-reply per
24 hours pointing them to the agent's own WhatsApp. STOP, ACHA, SIMAMISHA,
UNSUBSCRIBE or CANCEL from anyone withdraws consent on every lead with that
number, stops all pending steps and sends one confirmation.

**Guards, re-checked at every step:** consent, opt-out, already contacted,
quiet hours (21:00 to 07:00 EAT, waived only for a lead under 30 minutes old,
who is mid-conversation), one template per lead per 24 hours, reminders less
than 30 minutes apart collapsed into one, three attempts with backoff on
errors, button taps accepted only from the agent's registered number,
duplicate webhook deliveries processed once, and every webhook POST checked
against its HMAC signature (no app secret means every POST is rejected).

Inside the 24-hour window that opens when a person messages us, it sends
free-form text and reply buttons instead of templates.

### Going live

1. Meta Business Manager: verify the business, create a WhatsApp Business
   Account, add a dedicated number (not one already on the WhatsApp app),
   create a system user with a permanent token.
2. Submit templates: `KIPIMO_WA_DRY_RUN=0 kipimo wa-templates --submit`, then
   wait for approval in WhatsApp Manager. Meta decides the final category.
3. Host `wa-serve` (or `kipimo.whatsapp.webhook.make_app` under any WSGI
   server) behind HTTPS and register `https://<host>/webhook` with the verify
   token. Subscribe to the `messages` field.
4. Set each agent's number and opt-in: `kipimo wa-agent AG001 --phone ... --opt-in`.
5. Cron `kipimo wa-run` every minute with `KIPIMO_WA_DRY_RUN=0`.

| Variable | Purpose |
|---|---|
| `KIPIMO_WA_TOKEN` | system-user access token |
| `KIPIMO_WA_PHONE_NUMBER_ID` | sending number's id |
| `KIPIMO_WA_WABA_ID` | WhatsApp Business Account id (template submission) |
| `KIPIMO_WA_APP_SECRET` | webhook signature check |
| `KIPIMO_WA_VERIFY_TOKEN` | webhook handshake |
| `KIPIMO_WA_DRY_RUN` | `1` (default) records instead of sending; `0` to go live |
| `KIPIMO_GRAPH_VERSION` | default `v23.0`; check Meta's changelog |
| `KIPIMO_WA_REMINDER_MINUTES` | default `60,240` |
| `KIPIMO_WA_RETRY_MINUTES` | default `120` |
| `KIPIMO_WA_QUIET_START`, `KIPIMO_WA_QUIET_END` | default `21`, `7` |
| `KIPIMO_WA_BRAND` | name in opt-out confirmations, match the display name |

### Things to settle before launch

* **Consent wording.** The capture form's consent line must cover WhatsApp
  messages and name who sends them, e.g. "I agree that Kipimo and my agent
  may contact me about this quote by phone and WhatsApp. Reply STOP anytime."
  Meta requires opt-in naming the business; the DPA requires a lawful basis
  and an easy opt-out. One consent flag (`consent_marketing`) gates everything.
* **Cross-border transfer.** Cloud API messages pass through Meta's servers
  outside Kenya. The DPA (s.48) only allows transfers with appropriate
  safeguards or where necessary, and ODPC issued cross-border transfer
  guidance in 2026. Lead name, product and phone go to Meta; nothing else does.
  Document the transfer basis in the privacy notice and the ODPC registration.
* **One number for many agents.** Messages come from one Kipimo number on
  behalf of many agents, with each agent named in the message. Meta's policy
  expects the sender's identity to be clear; if review pushes back, the
  alternative is each agent on their own number via Meta's Tech Provider
  embedded signup. That is a bigger build.
* **Pricing.** Meta charges per message (since July 2025). Utility templates
  inside the 24-hour window were free, but Meta announced pricing changes for
  utility and service messages from August and October 2026. Check the
  current rate card for Kenya. The sequence keeps volume low: at most 2
  templates at handoff plus up to 2 reminders per lead.
* **Agent consent.** Agents opt in to alerts (`wa_opt_in`) at onboarding, and
  can send STOP to turn alerts off.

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
* All timestamps are naive EAT (UTC+3). The Graph and WhatsApp code
  convert on the way in; keep CSV imports in EAT too.
* Leads with no `source_post_id` count in the funnel but not in pillar
  attribution.
* Reports contain lead names and phone numbers. Send each one only to its agent.
* The WhatsApp layer is tested end to end against recorded payloads and a
  local signed webhook, not yet against Meta's live API.
* A handoff that fails (agent not set up, bad number) stays failed in
  `handoff_outbox`; it is not retried when the agent's number is added later.
* Lead-facing templates exist in English and Swahili; agent-facing in English.

## Layout

```
kipimo/
  cli.py              commands
  db.py               SQLite schema (personal data only in leads and comments)
  funnel.py           funnel, credibility weighting, bottleneck
  report.py           HTML report
  web.py              web dashboard (WSGI)
  auth.py             accounts, password hashing, sessions
  synth.py            synthetic demo data
  ingest/             csv_import.py, meta_graph.py
  content/            taxonomy, templates.json, library, compliance, recommend
  leads/              intent, attribution, handoff outbox
  whatsapp/           config, phone, client, templates, sequence, webhook, demo
data/sample/          CSV headers with example rows
tests/                pytest suite
tools/                build_phone_demo.py, phone_demo.html (in-browser demo)
```

## Sources

* [Insurance Act, IRA consolidated regulations (2023)](https://www.ira.go.ke/assets/file/insurance-regulations-updated-2023.pdf)
* [IRA directive on independent review of insurer adverts](https://www.mfw4a.org/news/kenyan-insurance-authorities-issue-new-rules-improve-confidence-sector)
* [EY on IRA draft regulations](https://taxnews.ey.com/news/2026-0409-kenyas-insurance-regulatory-authority-issues-draft-regulations-key-changes-and-implications), [Bowmans on proposed changes](https://bowmanslaw.com/insights/kenya-proposed-regulatory-changes-to-insurance-sector/)
* [Data Protection (General) Regulations 2021, Kenya Law](https://new.kenyalaw.org/akn/ke/act/ln/2021/263), [ODPC copy](https://www.odpc.go.ke/wp-content/uploads/2024/03/THE-DATA-PROTECTION-GENERAL-REGULATIONS-2021-1.pdf)
* [Registration Regulations 2021, Kenya Law](https://new.kenyalaw.org/akn/ke/act/ln/2021/265/eng@2022-12-31), [ODPC registration guidance](https://www.odpc.go.ke/wp-content/uploads/2024/02/ODPC-Guidance-Note-on-Registration-of-Data-Controllers-and-Data-Processors.pdf), [Clyde & Co on intermediaries as processors](https://www.clydeco.com/en/insights/2026/03/health-data-protection-in-kenya-strategic-complian)
* [WhatsApp pricing](https://developers.facebook.com/docs/whatsapp/pricing), [announced 2026 pricing updates](https://developers.facebook.com/documentation/business-messaging/whatsapp/pricing/deprecated/)
* [WhatsApp opt-in requirements](https://developers.facebook.com/docs/whatsapp/overview/getting-opt-in), [WhatsApp Business Messaging Policy](https://whatsappbusiness.com/policy/)
* [Webhook endpoint and signatures](https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/create-webhook-endpoint), [signature verification notes](https://hookdeck.com/webhooks/whatsapp/verify)
* [Data Protection Act 2019 (ODPC copy)](https://www.odpc.go.ke/wp-content/uploads/2024/02/TheDataProtectionAct__No24of2019.pdf), [ODPC cross-border transfer guidance](https://www.odpc.go.ke/wp-content/uploads/2026/04/Guidance-Note-on-Cross-border-Data-Transfers.pdf), [Covington on the guidance](https://www.insideprivacy.com/cross-border-transfers/kenya-issues-new-cross-border-data-transfer-guidance-familiar-concepts-but-important-local-differences/)
* [Instagram media insights reference](https://developers.facebook.com/docs/instagram-platform/reference/instagram-media/insights/), [Graph API v22.0 changelog](https://developers.facebook.com/docs/graph-api/changelog/version22.0)
