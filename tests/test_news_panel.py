import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from research.news_panel import build, main


class NewsPanelTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.labels = self.base / "labels.csv"
        self.labels.write_text("date,upper_bp,delta_bp,dissent,source\n"
                               "2024-01-31,50,25,1,older\n"
                               "2024-05-01,25,-25,0,meeting\n"
                               "2025-01-29,25,0,0,later\n")
        self.fx = self.base / "forex.csv"
        self.fx.write_text("date,obs_date,jpy_per_usd,source\n"
                           "2024-04-24,2024-04-19,141.5,ref1\n"
                           "2024-05-01,2024-04-26,142.5,ref2\n")
        for day in ("2024-05-01", "2024-04-24"):
            path = self.base / (day[:7] + ".csv")
            rows = [f"{day} 13:59:00,1,3,1,2,10\n"]
            rows += [f"{day} 14:{m:02}:00,1,40,1,{m+1},5\n" for m in range(30)]
            path.write_text("".join(reversed(rows)))
        self.prices = self.base / "2024-05.csv"

    def build(self):
        return build(self.base, self.labels, self.fx, "2024-05-01", since="2024-05-01")

    def test_exact_dates_across_months_and_unread_holdout(self):
        item, = self.build()  # Monthly price files for earlier/later statements do not exist.
        self.assertEqual((item["day"], item["source"], item["delta_bp"]),
                         ("2024-05-01", "meeting", -25))
        event, control = item["event"], item["control"]
        self.assertEqual((control["day"], control["fx_day"], control["fx"]),
                         ("2024-04-24", "2024-04-19", 141.5))
        self.assertEqual((event["baseline"], event["fx"]), (2, 142.5))
        self.assertEqual((event["prior_volume"], control["prior_volume"]), (10, 10))
        self.assertEqual([r[3] for r in event["bars"]], list(range(1, 31)))

    def test_reject_bad_minutes(self):
        text = self.prices.read_text()
        for bad in ("1,40,1,NaN,1", "inf,40,1,2,1", "1,40,1,0,5", "1,40,2,3,1",
                    "1,40,1,3,0", "1,40,1,2,-1"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.prices.write_text(text.replace("1,40,1,2,5", bad))
                self.build()
        for content in (text + text, text.replace("13:59", "13:58"),
                        text.replace("1,3,1,2,10", "1,3,1,2,0"),
                        text.replace("14:02:00", "14:02:01")):
            self.prices.write_text(content)
            with self.assertRaises(ValueError):
                self.build()

    def test_fx_must_be_previous_friday(self):
        original = self.fx.read_text()
        for bad in ("2024-05-01", "2024-05-03", "2024-04-19", "2024-04-25"):
            self.fx.write_text(original.replace("2024-04-26", bad))
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.build()
        for bad in ("0", "NaN", "inf", "-142"):
            self.fx.write_text(original.replace("142.5", bad))
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.build()

    def test_dates_missing_or_duplicated(self):
        for path in (self.fx, self.labels):
            original = path.read_text()
            row = next(r for r in original.splitlines(True) if r.startswith("2024-05-01"))
            for content in (original + row, original.replace(row, "")):
                path.write_text(content)
                with self.assertRaises(ValueError):
                    self.build()
            path.write_text(original)

    def test_exclusive_output(self):
        target = self.base / "panel.json"
        args = ["--labels", str(self.labels), "--prices", str(self.base),
                "--fx", str(self.fx), "--since", "2024-05-01",
                "--through", "2024-05-01", "--out", str(target)]
        main(args)
        with self.assertRaises(FileExistsError):
            main(args)
        self.assertEqual(json.loads(target.read_text()), self.build())
