"""Offline invariants. All prices below are made up."""
from copy import deepcopy
from datetime import date, timedelta
import json
import unittest

from stocklab.news_evolution import BASE, gate, portfolio, timing
from stocklab.news_search import WIDTH, fresh, step
from research.news_trial import audit, freeze, validate_lock


def meeting(day="2023-02-01", fx=120, delta=0, pos=True):
    dt = date.fromisoformat(day)
    bars = [[100, 102, 98, 101 if pos else 99, 200] for _ in range(30)]
    def panel(d):
        return dict(day=str(d), bars=deepcopy(bars), baseline=100, fx=fx, prior_volume=100)
    return dict(day=day, event=panel(dt), control=panel(dt-timedelta(days=7)), delta_bp=delta, dissent=0)


def panels():
    return [meeting(f"{y}-{m:02d}-15", pos=m%2 == 1, delta=0 if m%3 else 25)
            for y in range(2021, 2025) for m in range(1, 9)]


class Evolution(unittest.TestCase):
    def test_entry_lag_and_exit(self):
        r = meeting()
        self.assertEqual(timing(BASE, r), (6, 25, "time"))
        self.assertEqual(timing(BASE, r, delay=15), (16, 25, "time"))
        self.assertIsNone(timing(BASE, r, delay=24))
        r["event"]["bars"][6][3] = 98
        self.assertEqual(timing(dict(BASE, exit="loss"), r), (6, 8, "loss"))
        self.assertEqual(timing(dict(BASE, exit="fade"), r), (6, 8, "fade"))
        r["event"]["bars"][4][3] = 99
        self.assertIsNone(timing(BASE, r))
        self.assertEqual(timing(dict(BASE, direction="down"), r)[0], 6)

    def test_facts_and_no_borrowed_labels(self):
        self.assertFalse(gate(dict(BASE, policy="hold"), None, 0, 1, 2))
        self.assertFalse(gate(dict(BASE, policy="no_cut"), -25, 0, 1, 2))
        self.assertFalse(gate(dict(BASE, policy="unanimous"), 0, 1, 1, 2))
        self.assertFalse(gate(dict(BASE, volume=2), 0, 0, 1, 1))
        with self.assertRaises(ValueError):
            portfolio(dict(BASE, policy="hold"), [meeting()], control=True)

    def test_fees_no_credit_monthly_cap_and_drawdown(self):
        r = meeting()
        self.assertAlmostEqual(portfolio(BASE, [r])["pnl"], -74)
        self.assertAlmostEqual(portfolio(BASE, [r], cost="gross")["pnl"], 0)
        self.assertAlmostEqual(portfolio(BASE, [r], cost="double")["pnl"], -148)
        a = portfolio(BASE, [meeting(fx=600), meeting("2023-02-22", fx=600)])
        self.assertEqual(a["count"], 1)
        self.assertEqual(a["skipped"]["budget"], 1)
        self.assertGreater(a["drawdown_pct"], 0)
        with self.assertRaises(ValueError):
            portfolio(BASE, [r,r])

    def test_resumption_replay_dedup_and_prior_parentage(self):
        samples = panels()
        f = freeze(samples, 2)
        resumed = freeze(samples, 3, json.loads(json.dumps(f, sort_keys=True)))
        self.assertEqual(resumed, freeze(samples, 3))
        seen = set()
        for g in range(3):
            part = resumed["state"]["trials"][g*WIDTH:(g+1)*WIDTH]
            for t in part:
                self.assertTrue(set(t["parents"]) <= seen)
                if t["method"] == "cross":
                    self.assertEqual(len(set(t["parents"])), 2)
            seen.update(t["id"] for t in part)
        self.assertEqual(len({str(sorted(t["gene"].items())) for t in resumed["state"]["trials"]}), 3*WIDTH)

    def test_audit_separation_and_integrity(self):
        rows = panels()
        f = freeze(rows, 2)
        with self.assertRaises(ValueError):
            audit(f, rows)
        before = deepcopy(f)
        audit(f, [meeting("2025-01-29")])
        self.assertEqual(f, before)
        f["through"] = "2010-01-01"
        with self.assertRaises(ValueError):
            validate_lock(f)
        s = fresh(rows)
        rows[-1]["delta_bp"] = 999
        with self.assertRaises(ValueError):
            step(s, rows)
