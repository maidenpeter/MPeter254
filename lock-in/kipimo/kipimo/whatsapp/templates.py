"""Message templates.

Outside the 24-hour window that opens each time a person messages us, WhatsApp
only delivers pre-approved templates. These four cover the handoff. Submit them
once per WhatsApp Business Account (`kipimo wa-templates --submit`); Meta reviews
each and assigns the final category, which sets the price.

Design rules followed here (Meta rejects templates that break them):
* variables are {{1}}, {{2}}... in order, never at the very start or end of the body;
* every variable has an example value;
* button labels are 25 characters or fewer;
* nothing promotional in UTILITY templates, or Meta re-categorises them as marketing.

The lead-facing template names the agent, says they are IRA-licensed and
which insurer they represent, and ends with a STOP opt-out (Data Protection
(General) Regulations 2021, regs 15 and 16).
"""

from __future__ import annotations

import re

PRODUCT_LABELS = {
    "en": {"motor": "motor", "medical": "medical", "life": "life", "education": "education",
           "last_expense": "last expense", "travel": "travel", "wiba": "WIBA", "home": "home",
           "business": "business", "pension": "pension", None: "insurance"},
    "sw": {"motor": "gari", "medical": "afya", "life": "maisha", "education": "elimu",
           "last_expense": "mazishi (last expense)", "travel": "safari", "wiba": "WIBA",
           "home": "nyumba", "business": "biashara", "pension": "pensheni", None: "bima"},
}

AGENT_BUTTONS = [
    {"type": "URL", "text": "Chat with lead", "url": "https://wa.me/{{1}}",
     "example": ["https://wa.me/254700000000"]},
    {"type": "QUICK_REPLY", "text": "Called"},
    {"type": "QUICK_REPLY", "text": "No answer"},
    {"type": "QUICK_REPLY", "text": "Not interested"},
]
# Quick-reply index -> action code carried in the button payload.
AGENT_QUICK_REPLIES = [(1, "CALLED"), (2, "NOANSWER"), (3, "LOST")]

TEMPLATES: dict[str, dict] = {
    "kipimo_lead_ack": {
        "category": "UTILITY",
        "audience": "lead",
        "languages": {
            "en": {
                "body": ("Hi {{1}}, thanks for asking about {{2}} cover. {{3}}, an IRA-licensed "
                         "agent for {{4}}, will contact you on this number shortly. "
                         "Reply STOP to stop these messages."),
                "buttons": [{"type": "URL", "text": "Chat with your agent",
                             "url": "https://wa.me/{{1}}",
                             "example": ["https://wa.me/254700000000"]}],
            },
            "sw": {
                "body": ("Habari {{1}}, asante kwa kuuliza kuhusu bima ya {{2}}. {{3}}, wakala "
                         "mwenye leseni ya IRA wa {{4}}, atakupigia simu kwa nambari hii hivi "
                         "karibuni. Tuma STOP kusitisha ujumbe huu."),
                "buttons": [{"type": "URL", "text": "Ongea na wakala",
                             "url": "https://wa.me/{{1}}",
                             "example": ["https://wa.me/254700000000"]}],
            },
        },
        "example": ["Jane", "motor", "Demo Agent", "Example Insurance Co"],
    },
    "kipimo_agent_new_lead": {
        "category": "UTILITY",
        "audience": "agent",
        "languages": {"en": {
            "body": ("New lead: {{1}} asked about {{2}} cover from your {{3}} post and agreed "
                     "to be contacted. Phone: {{4}}. Call or chat now, then tap a button so "
                     "your report stays accurate."),
            "buttons": AGENT_BUTTONS,
        }},
        "example": ["Jane", "motor", "Instagram", "0712345678"],
    },
    "kipimo_agent_reminder": {
        "category": "UTILITY",
        "audience": "agent",
        "languages": {"en": {
            "body": ("Reminder: {{1}} asked about {{2}} cover {{3}} ago and is not yet marked "
                     "as contacted. Phone: {{4}}. Tap a button once you have tried."),
            "buttons": AGENT_BUTTONS,
        }},
        "example": ["Jane", "motor", "1 hour", "0712345678"],
    },
    "kipimo_agent_lead_reply": {
        "category": "UTILITY",
        "audience": "agent",
        "languages": {"en": {
            "body": "Your lead {{1}} replied on WhatsApp: \"{{2}}\". Phone: {{3}}. Reply to them directly.",
            "buttons": [AGENT_BUTTONS[0]],
        }},
        "example": ["Jane", "Please call after 5pm", "0712345678"],
    },
}

_VAR = re.compile(r"\{\{(\d+)\}\}")


def clean_param(text: object, limit: int = 300) -> str:
    """Template parameters may not contain newlines, tabs or 4+ consecutive spaces."""
    s = re.sub(r"[\r\n\t]+", " ", str(text if text is not None else ""))
    s = re.sub(r" {2,}", " ", s).strip()
    return (s[: limit - 1] + "…") if len(s) > limit else (s or "-")


def product_label(product: str | None, lang: str = "en") -> str:
    labels = PRODUCT_LABELS.get(lang, PRODUCT_LABELS["en"])
    return labels.get(product, labels[None])


def render_body(name: str, lang: str, params: list[str]) -> str:
    """Fill a template body locally: used for logs and for in-window text messages."""
    body = TEMPLATES[name]["languages"][lang]["body"]
    return _VAR.sub(lambda m: params[int(m.group(1)) - 1], body)


def submission(name: str, lang: str) -> dict:
    """Body for POST /{waba_id}/message_templates."""
    t = TEMPLATES[name]
    spec = t["languages"][lang]
    components: list[dict] = [{"type": "BODY", "text": spec["body"],
                               "example": {"body_text": [t["example"]]}}]
    if spec.get("buttons"):
        components.append({"type": "BUTTONS", "buttons": spec["buttons"]})
    return {"name": name, "language": lang, "category": t["category"], "components": components}


def all_submissions() -> list[dict]:
    return [submission(n, lang) for n, t in TEMPLATES.items() for lang in t["languages"]]


def send_payload(to: str, name: str, lang: str, params: list[str],
                 url_suffix: str | None = None,
                 quick_reply_payloads: list[tuple[int, str]] | None = None) -> dict:
    """Body for POST /{phone_number_id}/messages with a template."""
    components: list[dict] = [{"type": "body", "parameters": [
        {"type": "text", "text": clean_param(p)} for p in params]}]
    if url_suffix is not None:
        components.append({"type": "button", "sub_type": "url", "index": "0",
                           "parameters": [{"type": "text", "text": url_suffix}]})
    for index, payload in quick_reply_payloads or []:
        components.append({"type": "button", "sub_type": "quick_reply", "index": str(index),
                           "parameters": [{"type": "payload", "payload": payload}]})
    return {"messaging_product": "whatsapp", "recipient_type": "individual", "to": to,
            "type": "template",
            "template": {"name": name, "language": {"code": lang}, "components": components}}


def text_payload(to: str, body: str) -> dict:
    return {"messaging_product": "whatsapp", "recipient_type": "individual", "to": to,
            "type": "text", "text": {"preview_url": False, "body": body}}


def buttons_payload(to: str, body: str, buttons: list[tuple[str, str]]) -> dict:
    """Interactive reply buttons (max 3, titles max 20 chars). Only inside the 24h window."""
    return {"messaging_product": "whatsapp", "recipient_type": "individual", "to": to,
            "type": "interactive", "interactive": {
                "type": "button", "body": {"text": body},
                "action": {"buttons": [{"type": "reply", "reply": {"id": bid, "title": title}}
                                       for bid, title in buttons[:3]]}}}


# Button payloads carry the action and the lead. Versioned so the format can change.
def make_payload(action: str, agent_id: str, lead_id: str) -> str:
    return f"K1|{action}|{agent_id}|{lead_id}"


def parse_payload(payload: str | None) -> tuple[str, str, str] | None:
    parts = (payload or "").split("|")
    if len(parts) == 4 and parts[0] == "K1" and parts[1] in {"CALLED", "NOANSWER", "LOST"}:
        return parts[1], parts[2], parts[3]
    return None
