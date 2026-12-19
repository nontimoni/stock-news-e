"""Synthetic inputs only. A replay never owns broker credentials."""
import unittest

from stocklab.news_evolution import BASE, timing
from stocklab.news_links import map_events
from stocklab.news_replay import alerts, replay


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.e = dict(event_id="abc", symbol="SPY", category="monetary", relation="market",
                      status="official", published_at="2024-03-20T14:00:00-04:00",
                      first_seen=self.at(3), available_at=self.at(3))
        self.c = dict(event_id="abc", symbol="SPY", category="monetary", relation="market",
                      anchor=self.at(0), baseline=100, prior_volume=10,
                      bars=[[101, 102, 100, 101, 30] for _ in range(30)])

    @staticmethod
    def at(t, sec=0):
        return f"2024-03-20T18:{t:02d}:{sec:02d}+00:00"

    def run_case(self, *events, end=30, **changes):
        frozen = dict(gene=dict(BASE, **changes), through="2024-01-31")
        return list(replay(events or [self.e], [self.c], frozen, self.at(end)))

    def test_real_mapping_interface_and_late_seconds(self):
        items = [dict(id="one", title="FOMC statement", url="https://example.com/a",
                      first_seen=self.at(5, 1), source="fed", published_at=self.at(0))]
        config = dict(links=[dict(known_at=self.at(0), symbol="SPY", aliases=["FOMC"],
                                  relation="market")], source_domains={"example.com": "fed"},
                      official_sources=["fed"])
        event, = map_events(items, config)
        self.c["event_id"] = event["event_id"]
        self.assertEqual(self.run_case(event, end=5)[0]["action"], "WAIT")
        buy, sell = self.run_case(event)
        self.assertEqual((buy["decision_at"], buy["earliest_at"]), (self.at(6), self.at(7)))
        self.assertEqual(sell["earliest_at"], self.at(25))

    def test_future_bars_and_later_revision(self):
        self.c["bars"][5] = None
        changed = dict(self.e, status="withdrawn", available_at=self.at(7))
        buy, = self.run_case(self.e, changed, end=5)
        self.assertEqual(buy["action"], "BUY")
        self.assertEqual(self.run_case(self.e, changed)[-1]["action"], "EXIT")
        self.assertEqual(self.run_case(self.e, dict(changed, available_at=self.at(6)))[-1]["action"], "CANCEL")

    def test_earliest_stop_and_consistency_with_training(self):
        self.c["bars"][6] = [101, 102, 99, 100, 20]
        for kind in ("loss", "fade", "time"):
            row = dict(event=self.c, delta_bp=None, dissent=None)
            buy, end, reason = timing(dict(BASE, exit=kind), row)
            x, y = self.run_case(exit=kind)
            self.assertEqual((x["earliest_at"], y["earliest_at"], y["reason"]),
                             (self.at(buy), self.at(end), reason))
            self.assertEqual(end, 25 if kind == "time" else 8)

    def test_preexisting_intents_and_expiry(self):
        self.c["position"] = "held"
        self.assertEqual(self.run_case()[0]["action"], "HOLD")
        self.assertEqual(self.run_case(direction="down")[0]["action"], "EXIT")
        self.c["position"] = "pending"
        self.assertEqual(self.run_case(direction="down")[0]["action"], "CANCEL")
        self.assertEqual(self.run_case(dict(self.e, status="unconfirmed"))[0]["action"], "CANCEL")
        self.assertEqual(self.run_case(dict(self.e, available_at=self.at(26)))[0]["action"], "CANCEL")
        self.c["trust"] = "corroborated"
        self.assertEqual(self.run_case(dict(self.e, status="corroborated"))[0]["action"], "BUY")

    def test_late_verified_facts_and_no_future_consensus(self):
        self.c.update(min_surprise=0, facts=dict(known_at=self.at(7), delta_bp=0,
                      surprise=1, consensus_at="2024-03-20T17:59:00Z"))
        self.assertEqual(self.run_case(end=6, policy="hold")[0]["action"], "WAIT")
        self.assertEqual(self.run_case(policy="hold")[0]["earliest_at"], self.at(8))
        self.c["facts"]["consensus_at"] = self.at(0)
        self.assertEqual(self.run_case(policy="hold")[0]["action"], "SKIP")

    def test_alert_only_and_guards(self):
        older = dict(self.e, category="disaster")
        later = dict(older, status="revised", available_at=self.at(9))
        alert, = alerts([older, later], self.at(8), category="disaster")
        self.assertEqual((alert["action"], alert["status"]), ("ALERT", "official"))
        with self.assertRaises(ValueError):
            self.run_case(dict(self.e, available_at=self.at(2)))
        with self.assertRaises(ValueError):
            list(replay([self.e], [self.c, self.c], dict(gene=BASE, through="2023-12-01"), self.at(12)))
        with self.assertRaises(ValueError):
            list(replay([self.e], [self.c], dict(gene=BASE, through="2024-03-20"), self.at(12)))
        with self.assertRaises(ValueError):
            self.run_case(dict(self.e, first_seen="2024-03-20T18:00:00"))
