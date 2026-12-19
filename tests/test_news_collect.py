"""Offline feed tests. All network calls are mocked."""
from contextlib import redirect_stdout
from datetime import datetime, timezone, timedelta
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from stocklab import news_collect as news


def feed(headline="初報", pub="Tue, 04 Mar 2025 10:15:00 +0900"):
    return (f"<rss><channel><item><title>{headline}</title>"
            f"<link>https://site.example/story</link><pubDate>{pub}</pubDate>"
            "</item></channel></rss>").encode()


class NewsCollectTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.path = self.folder / "events.sqlite3"
        self.db = news.open_journal(self.path)
        self.addCleanup(self.db.close)
        self.fixture = self.folder / "feed.xml"
        self.dest = self.folder / "headlines.jsonl"

    def ingest(self, xml, minute, name="sample"):
        now = datetime(2025, 3, 4, 15, minute, tzinfo=timezone(timedelta(hours=9)))
        self.fixture.write_bytes(xml)
        return news.poll(self.db, name, self.fixture, fixture=True, clock=lambda: now)

    def items(self):
        news.export(self.db, self.dest)
        return [json.loads(line) for line in self.dest.read_text().splitlines()]

    def test_revision_and_repost_preserve_first_observed_version(self):
        self.assertEqual(self.ingest(feed(), 0)["new_count"], 1)
        self.assertEqual(self.ingest(feed(), 5)["duplicates"], 1)
        self.assertEqual(self.ingest(feed("訂正"), 10)["new_count"], 1)
        self.assertEqual(self.ingest(feed(), 15)["duplicates"], 1)
        self.assertEqual(self.ingest(feed("訂正2"), 20)["new_count"], 1)
        first, second, third = self.items()
        self.assertIsNone(first["supersedes"])
        self.assertEqual(first["published_at"], "2025-03-04T01:15:00+00:00")
        self.assertEqual(first["first_seen"], "2025-03-04T06:00:00.000000+00:00")
        self.assertEqual(second["supersedes"], first["id"])
        self.assertEqual(third["supersedes"], second["id"])
        self.assertLess(second["first_seen"], third["first_seen"])
        self.assertEqual(self.dest.stat().st_mode & 0o077, 0)
        self.assertEqual(self.path.stat().st_mode & 0o077, 0)

    def test_atom_missing_or_unzoned_timestamp_not_guessed(self):
        atom = b'''<feed xmlns="http://www.w3.org/2005/Atom">
          <entry><title>New &amp; revised</title><published>2025-03-04T01:00:00Z</published>
          <link rel="self" href="https://a.example/feed"/>
          <link href="https://a.example/news"/></entry>
          <entry><title>Unknown</title><link href="https://a.example/two"/></entry>
          <entry><title>Bad</title><link href="file:///etc/hosts"/></entry></feed>'''
        self.assertEqual(self.ingest(atom, 0)["rejected"], 1)
        self.assertEqual(self.ingest(atom.replace(b"a.example/two", b"a.example:bad/two"), 1)["rejected"], 2)
        self.ingest(feed(pub="2025-03-03 11:00:00"), 5)
        a, b, c = self.items()
        self.assertEqual(a["url"], "https://a.example/news")
        self.assertEqual(a["title"], "New & revised")
        self.assertEqual(a["published_at"], "2025-03-04T01:00:00+00:00")
        self.assertIsNone(b["published_at"])
        self.assertIsNone(c["published_at"])

    def test_failures_are_not_empty_feeds_or_progress(self):
        self.ingest(feed(), 0)
        self.assertEqual(self.ingest(b"<html/>", 5)["status"], "error")
        self.assertEqual(self.ingest(b"<broken>", 10)["status"], "error")
        empty = self.ingest(b"<rss><channel/></rss>", 15)
        self.assertEqual(empty["status"], "ok")
        self.assertEqual(empty["gap_seconds"], 900)
        self.assertEqual(len(self.items()), 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM news_polls").fetchone()[0], 4)
        with self.assertRaises(ValueError):
            self.ingest(feed("late"), 0)

    def test_untrusted_xml_and_urls(self):
        for bad in (b"<!DOCTYPE x><feed/>", b"<rss/>", b"\x00<feed/>", b"x"*(news.LIMIT+1)):
            with self.assertRaises(ValueError):
                news.parse_feed(bad)
        for url in ("file:///tmp", "http://site.example", "https://user:pass@site.example",
                    "https://site.example:8000"):
            with self.assertRaises(ValueError):
                news.fetch(url)
        with patch.object(news.socket, "getaddrinfo",
                          return_value=[(None, None, None, None, ("127.0.0.1", 443))]):
            with self.assertRaises(ValueError):
                news.fetch("https://local.example/")

    def test_sources_are_isolated_and_http_errors_logged_without_credentials(self):
        self.ingest(feed(), 0)
        self.ingest(feed(), 5, name="other")
        self.assertEqual(len(self.items()), 2)
        with patch.object(news, "fetch", side_effect=TimeoutError("private endpoint")):
            r = news.poll(self.db, "gdelt", news.GDELT)
        self.assertEqual(r["error"], "TimeoutError")
        self.assertNotIn("private endpoint", str(r))
        with self.assertRaises(ValueError):
            self.ingest(feed(), 10, "gdelt")

    def test_no_redirects_or_article_requests(self):
        with patch.object(news.socket, "getaddrinfo",
                          return_value=[(None, None, None, None, ("1.1.1.1", 443))]), \
                patch.object(news.http.client, "HTTPSConnection") as https:
            response = https.return_value.getresponse.return_value.__enter__.return_value
            response.status = 302
            report = news.poll(self.db, "gdelt", news.GDELT)
            self.assertEqual(report["error"], "HTTP 302")
            response.status = 200
            response.read.return_value = feed()
            report = news.poll(self.db, "gdelt", news.GDELT)
            self.assertEqual(report["new_count"], 1)
            self.assertEqual([call.args[1] for call in https.return_value.request.call_args_list],
                             ["/gdeltv3/gal/feed.rss"] * 2)

    def test_offline_cli_single_run_and_export_only(self):
        self.fixture.write_bytes(feed())
        args = ["--db", str(self.path), "--export", str(self.dest)]
        with patch.object(news, "fetch") as get, redirect_stdout(io.StringIO()):
            self.assertEqual(news.main(args + ["--fixture", "rss=" + str(self.fixture)]), 0)
            self.assertEqual(news.main(args + ["--export-only"]), 0)
            get.assert_not_called()
        self.assertEqual(json.loads(self.dest.read_text())["source"], "rss")
        with self.assertRaises(ValueError):
            news.export(self.db, self.path)

    def test_loop_paces_calls_and_skips_missed_intervals(self):
        with patch.object(news, "fetch", return_value=feed()) as get, \
                patch.object(news.time, "monotonic", side_effect=[0, 610, 611]), \
                patch.object(news.time, "sleep", side_effect=KeyboardInterrupt) as sleep, \
                redirect_stdout(io.StringIO()):
            with self.assertRaises(KeyboardInterrupt):
                news.main(["--db", str(self.path), "--loop"])
            get.assert_called_once_with(news.GDELT)
            sleep.assert_called_once_with(289)
