from pathlib import Path

from kipimo.ingest.csv_import import import_folder
from kipimo.ingest.meta_graph import sync_instagram

SAMPLE = Path(__file__).resolve().parents[1] / "data" / "sample"


def test_sample_csvs_import_and_autotag(empty_conn):
    counts = import_folder(empty_conn, SAMPLE)
    assert counts == {"agents": 1, "posts": 2, "comments": 3, "leads": 2}
    p = empty_conn.execute("SELECT pillar, product FROM posts WHERE post_id='ig-001'").fetchone()
    assert p["product"] == "motor"
    labels = dict(empty_conn.execute("SELECT comment_id, intent_label FROM comments").fetchall())
    assert labels == {"c-001": "hot", "c-002": "objection", "c-003": "cold"}


def test_meta_graph_parsing_with_fake_transport(empty_conn):
    empty_conn.execute("INSERT INTO agents (agent_id, name) VALUES ('IG', 'IG agent')")

    def fake(url):
        if "/media?" in url:
            return {"data": [{"id": "m1", "caption": "Mvua imeanza. Is your car covered?",
                              "media_type": "VIDEO", "media_product_type": "REELS",
                              "timestamp": "2026-12-01T10:00:00+0000", "like_count": 40,
                              "comments_count": 1}]}
        if "/insights?" in url:
            return {"data": [{"name": "reach", "values": [{"value": 1200}]},
                             {"name": "views", "values": [{"value": 2000}]},
                             {"name": "saved", "values": [{"value": 9}]},
                             {"name": "shares", "values": [{"value": 4}]}]}
        if "/comments?" in url:
            return {"data": [{"id": "c1", "text": "Bei ni ngapi?", "username": "u",
                              "timestamp": "2026-12-01T11:00:00+0000"}]}
        raise AssertionError(url)

    assert sync_instagram(empty_conn, "IG", "123", "TOKEN", fetch=fake) == {"posts": 1, "comments": 1}
    row = empty_conn.execute("SELECT * FROM posts WHERE post_id='m1'").fetchone()
    assert (row["format"], row["reach"], row["saves"], row["product"]) == ("reel", 1200, 9, "motor")
    assert empty_conn.execute("SELECT intent_label FROM comments").fetchone()[0] == "hot"
