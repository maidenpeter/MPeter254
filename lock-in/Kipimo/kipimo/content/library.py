"""Curated post library: load templates, fill in the agent's details, lint."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from ..leads.attribution import tracking_link
from .compliance import Finding, is_publishable, lint

TEMPLATES_PATH = Path(__file__).with_name("templates.json")
HASHTAGS = "#BimaKenya #InsuranceKenya"


@dataclass
class RenderedPost:
    template_id: str
    pillar: str
    product: str | None
    format: str
    cta_keyword: str | None
    text: str
    link: str | None
    findings: list[Finding]

    @property
    def publishable(self) -> bool:
        return is_publishable(self.findings)


def load_templates(path: str | Path | None = None) -> list[dict]:
    with open(path or TEMPLATES_PATH, encoding="utf-8") as fh:
        return json.load(fh)


def disclosure(agent: dict) -> str:
    name = agent.get("name") or "Your agent"
    insurer = agent.get("insurer") or "[insurer]"
    lic = f" (IRA licence {agent['ira_licence_no']})" if agent.get("ira_licence_no") else ""
    return (f"{name}, IRA-licensed agent for {insurer}{lic}. "
            f"Cover is subject to policy terms, conditions and exclusions.")


def render(template: dict, agent: dict, platform: str = "instagram",
           base_url: str | None = None) -> RenderedPost:
    link = (tracking_link(base_url, agent["agent_id"], platform, template["id"])
            if base_url else None)
    parts = [template["hook"], template["body"], template["cta"]]
    if link:
        parts.append(f"Get a quote: {link}")
    parts += [disclosure(agent), HASHTAGS]
    text = "\n\n".join(parts)
    return RenderedPost(
        template_id=template["id"], pillar=template["pillar"],
        product=template.get("product"), format=template["format"],
        cta_keyword=template.get("cta_keyword"), text=text, link=link,
        findings=lint(text, agent.get("insurer")))


def eligible(templates: list[dict], agent_products: set[str], month: int | None = None,
             pillar: str | None = None) -> list[dict]:
    """Templates for products the agent sells (or product-neutral), in season."""
    out = []
    for t in templates:
        if pillar and t["pillar"] != pillar:
            continue
        if t.get("product") and agent_products and t["product"] not in agent_products:
            continue
        if t.get("months") and month and month not in t["months"]:
            continue
        out.append(t)
    return out
