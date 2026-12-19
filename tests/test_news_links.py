import contextlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from stocklab.news_links import main, map_events


def link(symbol="SPY", aliases=None, relation="market", **kwargs):
    return dict(symbol=symbol, aliases=aliases or ["FOMC", "Federal Reserve"],
                relation=relation, known_at="2020-01-01T00:00:00Z") | kwargs


def item(uid, minute=1, title="Synthetic test A1 Federal Reserve FOMC", **kwargs):
    return dict(id=uid, first_seen=f"2025-09-17T14:{minute:02}:00-04:00",
                published_at=None, title=title, source="gdelt",
                url=f"https://example.org/{uid}", supersedes=None) | kwargs


CONFIG = dict(links=[link()], source_domains={"federalreserve.gov": "fed",
                                             "example.org": "example", "wire.test": "wire"},
              official_sources=["fed"])


class NewsLinkTests(TestCase):
    def test_cli_example(self):
        with TemporaryDirectory() as temp:
            items = Path(temp, "items.jsonl")
            config = Path(temp, "links.json")
            items.write_text(json.dumps(item("1", source="fed",
                                              url="https://www.federalreserve.gov/newsevents/one")))
            config.write_text(json.dumps(CONFIG))
            stream = io.StringIO()
            with patch("sys.argv", ["news_links", str(items), str(config), "--delay-seconds", "30"]):
                with contextlib.redirect_stdout(stream):
                    main()
            row = json.loads(stream.getvalue())
            self.assertEqual(row["status"], "official")
            self.assertEqual(row["category"], "monetary")
            self.assertEqual(row["relation"], "market")
            self.assertEqual(row["symbol"], "SPY")
            self.assertEqual(row["first_seen"], "2025-09-17T18:01:00+00:00")
            self.assertIsNone(row["published_at"])
            self.assertEqual(row["available_at"], "2025-09-17T18:01:30+00:00")

    def test_appearance_not_retroactive(self):
        rows = [item("1", published_at="2025-09-17T18:00:00Z"),
                item("2", 2, title="FOMC update", published_at="2025-09-17T18:04:00Z")]
        all_rows = list(map_events(rows, CONFIG, delay_seconds=2))
        self.assertEqual([x["available_at"] for x in all_rows],
                         ["2025-09-17T18:01:02+00:00", "2025-09-17T18:04:02+00:00"])
        self.assertEqual(list(map_events(rows, CONFIG, delay_seconds=2,
                                         as_of="2025-09-17T18:04:01Z")), all_rows[:1])

    def test_company_supply_chain_and_overlapping_aliases(self):
        links = [link("AAA", ["ACME"], "direct"), link("AAA", ["台湾"], "region"),
                 link("BBB", ["ＡＣＭＥ"], "supplier"), link("CCC", ["ACME"], "competitor"),
                 link("DDD", ["台湾"], "region"), link("EEE", ["半導体"], "industry"),
                 link("FFF", ["ACME"], "customer"), link("GGG", ["ACM"], "sector")]
        rows = list(map_events([item("a", title="台湾で地震　半導体のＡＣＭＥに影響")], {"links": links}))
        self.assertEqual({x["symbol"]: x["relation"] for x in rows},
                         {v["symbol"]: v["relation"] for v in links[:1] + links[2:-1]})
        self.assertTrue(all(x["category"] == "disaster" for x in rows))
        self.assertEqual(len({x["event_id"] for x in rows}), 1)

    def test_as_of_relationship_and_expiration(self):
        links = [link(key="v1"), link(key="v1", symbol="ABC", known_at="2025-09-17T18:03:00Z",
                                      until="2025-09-17T18:05:00Z")]
        rows = [item(str(i), i, title=f"FOMC {i}") for i in (2, 3, 5)]
        result = list(map_events(rows, {"links": links}))
        self.assertEqual([e["symbol"] for e in result], ["SPY", "ABC"])

    def test_identical_headlines_and_tracking_urls_do_not_confirm(self):
        rows = [item("a"), item("b", 2, url="https://wire.test/b"),
                item("c", 3, url="https://www.example.org/a?utm_source=rss#fragment")]
        a, = map_events(rows, CONFIG)
        self.assertEqual(a["sources"], ["example"])
        self.assertEqual(a["status"], "unconfirmed")

    def test_aggregate_feed_is_never_an_extra_source(self):
        rows = [item("x", topic_id="sept"), item("y", 2, "September FOMC decision",
                                               topic_id="sept", source="other_feed")]
        self.assertEqual(len(list(map_events(rows, CONFIG))), 1)
        rows.append(item("z", 3, "FOMC vote in September", topic_id="sept",
                         url="https://wire.test/report"))
        a, b = map_events(rows, CONFIG)
        self.assertEqual(a["event_id"], b["event_id"])
        self.assertEqual(a["status"], "unconfirmed")
        self.assertEqual(b["sources"], ["example", "wire"])
        self.assertEqual(b["status"], "corroborated")
        self.assertEqual(b["available_at"], "2025-09-17T18:03:00+00:00")

    def test_spoofed_or_aggregated_authority_is_not_official(self):
        for row in (item("1", url="https://www.federalreserve.gov/"),
                    item("2", source="fed", url="https://federalreserve.gov.example.net/")):
            e, = map_events([row], CONFIG)
            self.assertEqual(e["status"], "unconfirmed")

    def test_revision_removes_old_target_and_does_not_resurrect(self):
        rows = [item("a"), item("b", 2, "FOMC correction", supersedes="a"),
                item("c", 3, "Other story", supersedes="b"), item("d", 4)]
        a, b, c = map_events(rows, CONFIG)
        self.assertEqual(len({a["event_id"], b["event_id"], c["event_id"]}), 1)
        self.assertEqual([e["status"] for e in (a, b, c)], ["unconfirmed", "revised", "withdrawn"])
        self.assertEqual(list(map_events(rows, CONFIG, as_of="2025-09-17T18:02:00Z")), [a, b])

    def test_same_scan_retraction_latest_wins(self):
        row, = map_events([item("a"), item("b", supersedes="a", retracted=True)], CONFIG)
        self.assertEqual(row["status"], "withdrawn")

    def test_future_version_skipped_and_retraction_tied_to_original(self):
        rows = [item("a"), item("b", 2, "FOMC correction", supersedes="a",
                                published_at="2025-09-17T21:00:00Z"),
                item("c", 3, "Other", supersedes="b")]
        first, last = map_events(rows, CONFIG)
        self.assertEqual(first["event_id"], last["event_id"])
        self.assertEqual(last["status"], "withdrawn")
        self.assertEqual(last["item_id"], "c")

    def test_predeclared_same_topic_in_different_languages(self):
        rows = [item("a"), item("b", 2, title="FOMCが政策金利を発表", url="https://wire.test/a")]
        topic = dict(id="sept-2025", titles=[r["title"] for r in rows],
                     known_at="2025-09-17T18:01:00Z")
        first, last = map_events(rows, CONFIG | {"topics": [topic]})
        self.assertEqual(first["event_id"], last["event_id"])
        self.assertEqual(last["status"], "corroborated")
        topic["known_at"] = "2025-09-18T00:00:00Z"
        first, last = map_events(rows, CONFIG | {"topics": [topic]})
        self.assertNotEqual(first["event_id"], last["event_id"])

    def test_same_headline_after_window_is_new_news(self):
        first, second = map_events([item("a"), item("b", first_seen="2025-09-18T18:01:00Z")], CONFIG)
        self.assertNotEqual(first["event_id"], second["event_id"])

    def test_ambiguous_clock_bad_version_bad_delay(self):
        for items in ([item("x", first_seen="2025-01-01T00:00:00")],
                      [item("x", supersedes="unseen")], [item("x"), item("x")]):
            with self.assertRaises(ValueError):
                list(map_events(items, CONFIG))
        with self.assertRaises(ValueError):
            list(map_events([item("a")], CONFIG, delay_seconds=-1))
