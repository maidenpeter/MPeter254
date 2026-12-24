from kipimo.content.compliance import is_publishable, lint
from kipimo.content.library import load_templates, render

AGENT = {"agent_id": "T1", "name": "Test Agent", "insurer": "Example Insurance Co",
         "ira_licence_no": "TEST-123"}


def rules(text, insurer=None):
    return {f.rule for f in lint(text, insurer)}


def test_blocks_misleading_claims():
    for t in ["Guaranteed payout!", "We pay 100% of claims", "Cheapest motor cover in Nakuru",
              "No exclusions at all", "Instant claim payout", "Earn 12% returns"]:
        assert "misleading_claim" in rules(t), t
        assert not is_publishable(lint(t))


def test_blocks_client_personal_data():
    for t in ["Call my client on 0712345678", "Car KDA 123A was repaired",
              "PIN A012345678Z", "ID no 12345678"]:
        assert "personal_data" in rules(t), t


def test_disclosure_and_insurer_warnings():
    r = rules("Comprehensive cover protects your own car too.", "Example Insurance Co")
    assert {"missing_disclosure", "insurer_not_named"} <= r
    ok = rules("Test Agent, IRA-licensed agent for Example Insurance Co.", "Example Insurance Co")
    assert not ok & {"missing_disclosure", "insurer_not_named"}


def test_every_curated_template_is_publishable():
    for t in load_templates():
        post = render(t, AGENT, base_url="https://example.com/q")
        blocks = [f for f in post.findings if f.severity == "block"]
        assert not blocks, (t["id"], blocks)


def test_template_ids_and_keywords_unique():
    ts = load_templates()
    assert len({t["id"] for t in ts}) == len(ts)
    kws = [t["cta_keyword"] for t in ts if t.get("cta_keyword")]
    # RENEW is shared on purpose (renewal education + expiry story); others must be unique
    dupes = {k for k in kws if kws.count(k) > 1} - {"RENEW"}
    assert not dupes, dupes
