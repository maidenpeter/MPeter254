from kipimo.report import build


def test_report_builds_and_flags_synthetic(demo_conn):
    html = build(demo_conn, "DEMO-A", synthetic=True, base_url="https://example.com/q")
    assert "SYNTHETIC DEMO DATA" in html
    assert "Biggest leak: Follow-up" in html
    assert "utm_content=" in html
    assert html.count('class="post"') == 5
