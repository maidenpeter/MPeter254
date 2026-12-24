"""Pre-publication checks for insurance posts.

This is a linter, not legal clearance. It catches the common ways agent posts
get into trouble:

* Misleading claims. The Insurance Act (Cap 487) has a section prohibiting
  misleading advertisements (s.164 in the Act's table of contents), and IRA
  expects insurer adverts to be independently reviewed for factuality.
  Absolute promises ("guaranteed", "100% claims paid", "cheapest") are the
  usual offenders.
* Missing disclosure. An agent should say who they are and which insurer they
  represent, so the public can verify the licence.
* Client personal data in content. Claim stories that show a phone number,
  plate, ID or KRA PIN expose the client (Data Protection Act 2019) unless the
  client gave written consent; safer to never show them.

Confirm the current text of the Act, IRA guidelines and any 2025 market-conduct
rules before relying on this for anything beyond a first pass.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Finding:
    severity: str   # block | warn
    rule: str
    detail: str


ABSOLUTE_CLAIMS = [
    (r"\bguarantee[sd]?\b", "Absolute promise ('guaranteed'). Say what the policy covers instead."),
    (r"\b100\s*%", "'100%' claim. Avoid unless it is a verifiable, sourced statistic."),
    (r"\bcheapest\b|\blowest price\b|\bbest price\b|\bbei rahisi kabisa\b",
     "Superlative price claim you cannot prove across the market."),
    (r"\bno exclusions?\b|\bcovers everything\b|\binacover kila kitu\b",
     "Every policy has exclusions. This is misleading."),
    (r"\b(instant|same[- ]day|immediate) (claims? )?(payout|payment|settlement)\b",
     "Promising claim settlement speed the insurer controls, not you."),
    (r"\brisk[- ]free\b", "Insurance is not 'risk-free'. Misleading."),
    (r"\bfree (insurance|cover)\b", "'Free insurance' is misleading unless it truly costs nothing."),
    (r"\b\d+(\.\d+)?\s*%\s*(returns?|interest|profit|faida)\b",
     "Quoting returns on an investment-linked or savings product. Past or projected "
     "returns need insurer-approved wording and disclaimers."),
    (r"\bclaims? (are )?always paid\b|\bwanalipa kila claim\b",
     "Claims are paid subject to terms. Do not promise every claim pays."),
]

PERSONAL_DATA = [
    (r"(?<!\d)(?:\+?254|0)(?:7|1)\d{8}(?!\d)", "Kenyan phone number"),
    (r"\bK[A-Z]{2}\s?\d{3}[A-Z]\b", "vehicle registration plate"),
    (r"\b[AP]\d{9}[A-Z]\b", "KRA PIN"),
    (r"\b(?:id|ID|Id)\s*(?:no\.?|number|#)?\s*:?\s*\d{7,8}\b", "national ID number"),
]

DISCLOSURE_CUES = [r"\bagent\b", r"\blicen[cs]ed\b", r"\bIRA\b", r"\bwakala\b"]


def lint(text: str, insurer: str | None = None) -> list[Finding]:
    findings: list[Finding] = []
    for pattern, msg in ABSOLUTE_CLAIMS:
        if re.search(pattern, text, flags=re.IGNORECASE):
            findings.append(Finding("block", "misleading_claim", msg))
    for pattern, what in PERSONAL_DATA:
        if re.search(pattern, text):
            findings.append(Finding(
                "block", "personal_data",
                f"Contains what looks like a {what}. Remove it, or hold the client's "
                f"written consent before posting."))
    if not any(re.search(c, text, flags=re.IGNORECASE) for c in DISCLOSURE_CUES):
        findings.append(Finding("warn", "missing_disclosure",
                                "No agent disclosure. Add your name, that you are an "
                                "IRA-licensed agent, and the insurer you represent."))
    if insurer and insurer.lower() not in text.lower():
        findings.append(Finding("warn", "insurer_not_named",
                                f"Insurer '{insurer}' is not named in the post."))
    if re.search(r"\b(sha|shif|nhif)\b", text, flags=re.IGNORECASE):
        findings.append(Finding("warn", "public_scheme_reference",
                                "Mentions SHA/SHIF/NHIF. Public-scheme rules change often; "
                                "check the current position and avoid stating benefits as fact."))
    return findings


def is_publishable(findings: list[Finding]) -> bool:
    return not any(f.severity == "block" for f in findings)
