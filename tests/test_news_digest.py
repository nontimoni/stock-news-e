import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from research.news_digest import digest


class TestDriveImport(unittest.TestCase):
    def test_health_and_no_lookahead(self):
        with TemporaryDirectory() as t:
            p = Path(t)
            at = "2026-12-19T18:00:00Z"
            later = "2026-12-19T18:05:00Z"
            item = dict(source="fed", first_seen=at, published_at=at, id="a",
                        title="Federal Reserve issues FOMC statement",
                        url="https://www.federalreserve.gov/press")
            other = dict(item, id="b", supersedes="a", first_seen=later, title="撤回 old")
            (p/"stock_e_fed.jsonl").write_text(json.dumps(item)+"\n"+json.dumps(other))
            (p/"stock_e_health_2026-12-19.jsonl").write_text(
                json.dumps(dict(source="fed", at=at, status="ok")))
            stats, events = digest(p, at)
            self.assertEqual(stats["received_24h"], 1)
            self.assertEqual(events[0]["status"], "official")
            self.assertNotIn(item["title"], json.dumps(stats))
            self.assertTrue(stats["health"]["gdelt"]["stale"])
            self.assertFalse(stats["health"]["fed"]["stale"])
            self.assertEqual(digest(p, later)[1][-1]["status"], "withdrawn")
            (p/"stock_e_fed.jsonl").write_text(json.dumps(other))
            with self.assertRaises(ValueError):
                digest(p, later)

    def test_lag_excludes_backlog_and_unknown_times(self):
        from research.news_digest import feed_lags, instant
        first, second = "2026-12-19T12:00:00Z", "2026-12-19T12:05:00Z"
        row = dict(first_seen=second, published_at="2026-12-19T11:55:00Z")
        items = [row, dict(row, first_seen=first), dict(row, supersedes="x"),
                 dict(row, published_at=None), dict(row, published_at="2026-12-19T11:54:59Z"),
                 dict(row, published_at="2026-12-19T12:06:00Z")]
        stats = feed_lags(items, {instant(first), instant(second)})
        self.assertEqual((stats["count"], stats["over_600s"], stats["median_seconds"]), (2, 1, 600.5))
        self.assertEqual(stats["excluded"], dict(first_batch=1, revision=1, missing_time=1, future_time=1))
        self.assertIsNone(feed_lags(items, set())["median_seconds"])
        self.assertEqual(feed_lags(items, set())["excluded"], {"no_log": 6})
