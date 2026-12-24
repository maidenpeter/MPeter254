from kipimo.funnel import CREDIBILITY_K, STARTER_BENCHMARKS, analyze


def test_synthetic_agents_get_their_known_bottleneck(demo_conn):
    assert analyze(demo_conn, "DEMO-A").bottleneck == "follow_up"
    assert analyze(demo_conn, "DEMO-B").bottleneck == "intent"
    assert analyze(demo_conn, "DEMO-C").bottleneck == "reach"


def test_credibility_weighting(demo_conn):
    res = analyze(demo_conn, "DEMO-B")
    for s in res.stages[1:]:
        k = CREDIBILITY_K[s.key]
        assert abs(s.z - s.denominator / (s.denominator + k)) < 1e-9
        if s.observed is not None:
            lo, hi = sorted([min(s.observed, 1.0) if s.key not in ("intent", "capture")
                             else s.observed, s.benchmark])
            assert lo - 1e-9 <= s.credible <= hi + 1e-9


def test_counts_are_monotone_after_leads(demo_conn):
    c = analyze(demo_conn, "DEMO-A").counts
    assert c["leads"] >= c["contacted"] >= c["quoted"] >= c["won"]


def test_agent_with_no_data_does_not_crash(demo_conn):
    demo_conn.execute("INSERT OR REPLACE INTO agents (agent_id, name) VALUES ('EMPTY', 'Nobody')")
    res = analyze(demo_conn, "EMPTY")
    assert res.bottleneck == "reach"
    assert any("No posts" in n for n in res.notes)
    # all rates fall back to benchmark with zero data
    for s in res.stages[1:]:
        assert s.credible == STARTER_BENCHMARKS[s.key]


def test_stopped_agent_is_judged_on_shared_window(demo_conn):
    # the window ends at the latest data across agents, not this agent's last post
    a, c = analyze(demo_conn, "DEMO-A"), analyze(demo_conn, "DEMO-C")
    assert a.end == c.end
