import pytest

from kipimo.leads.intent import classify


@pytest.mark.parametrize("text", [
    "Bei ni ngapi?", "How much for comprehensive on a Probox?", "Niko interested, nipigie",
    "my cover is expiring, renew it", "Nataka cover ya hospitali",
])
def test_hot(text):
    assert classify(text).label == "hot"
    assert classify(text).score >= 0.7


@pytest.mark.parametrize("text", ["Inafanya aje?", "Does it cover maternity?", "More details please"])
def test_warm(text):
    r = classify(text)
    assert r.label == "warm" and 0.4 <= r.score < 0.7


def test_objection_is_not_a_lead():
    assert classify("Insurance hawalipi claims, wezi tu").label == "objection"


def test_price_question_inside_complaint_still_hot():
    assert classify("Walikataa claim yangu but bei ni ngapi kwa yenu?").label == "hot"


def test_spam_and_cold():
    assert classify("Earn KSh 5000 daily, DM for promo https://x.y").label == "spam"
    assert classify("Well explained").label == "cold"
    assert classify("").label == "cold"


def test_product_guess():
    assert classify("Bei ya comprehensive ya gari?").product == "motor"
    assert classify("Nataka cover ya hospitali").product == "medical"
