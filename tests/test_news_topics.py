"""Small synthetic fixtures strictly for exercising offline code paths."""
import unittest
from research.news_topics import START, panel, run, signal


def sample(d="2024-03-20"):
    t = d + "T14:00:00-04:00"
    event = dict(event_id=d, symbol="TEST", category="earnings", relation="supplier",
                 status="official", published_at=t, first_seen=t, available_at=t)
    context = dict(event_id=d, symbol="TEST", anchor=t, baseline=100, prior_volume=1,
                   bars=[[100, 102, 99, 101, 3] for _ in range(26)], fx=100, fx_at=t)
    return event, context


class TopicExperiment(unittest.TestCase):
    def setUp(self):
        self.event, self.c = sample()
        self.end = "2024-03-20T16:00:00-04:00"

    def trial(self, gene=START, other=()):
        row, = panel([self.event, *other], [self.c], self.end)
        return signal(gene, row)

    def test_confirmed_only_and_late_facts(self):
        self.assertEqual(self.trial()[0], (6,25))
        self.assertIsNone(self.trial(dict(START, relation="direct"))[0])
        self.assertIsNone(self.trial(dict(START, category="disaster"))[0])
        self.c["facts"] = dict(known_at="2024-03-20T14:08:01-04:00", consensus=3, actual=4,
                               consensus_at="2024-03-20T13:00:00-04:00")
        self.assertEqual(self.trial(dict(START, surprise="above"))[0], (10,25))
        self.assertIsNone(self.trial(dict(START, surprise="below"))[0])
        self.event["status"] = "unconfirmed"
        self.assertIsNone(self.trial()[0])

    def test_retraction_cannot_affect_earlier_orders(self):
        revision = dict(self.event, status="withdrawn", available_at="2024-03-20T14:06:00-04:00")
        self.assertEqual(self.trial(other=[revision]), (None,"CANCEL"))
        revision["available_at"] = "2024-03-20T14:08:00-04:00"
        self.assertEqual(self.trial(other=[revision]), ((6,9),"invalidated"))

    def test_window_integrity(self):
        with self.assertRaises(ValueError):
            panel([self.event], [self.c], "2024-03-20T14:25:00-04:00")
        with self.assertRaises(ValueError):
            panel([self.event], [self.c, self.c], self.end)
        self.c["fx_at"] = self.end
        with self.assertRaises(ValueError):
            self.trial()

    def test_isolated_search_and_audit(self):
        dates = ["2021-03-17", "2021-04-28", "2021-06-16", "2021-07-28",
                 "2022-03-16", "2022-05-04", "2022-06-15", "2022-07-27",
                 "2023-03-22", "2023-05-03", "2023-06-14", "2023-07-26", "2024-03-20"]
        events, contexts = zip(*(sample(d) for d in dates))
        f = run(events, contexts, "2023-12-31T00:00:00Z", generations=2)
        self.assertEqual(len(f["state"]["trials"]), 48)
        self.assertEqual(len(f["ids"]), 12)
        self.assertEqual(run(events, contexts, self.end, frozen=f)["count"], 1)
        f["gene"]["direction"] = "invalid"
        with self.assertRaises(ValueError):
            run(events, contexts, self.end, frozen=f)
