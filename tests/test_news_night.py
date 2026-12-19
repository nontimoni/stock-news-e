import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from research.news_trial import freeze
from research.news_night import advance, load
from tests.test_news_evolution import panels


class Night(unittest.TestCase):
    def test_no_reuse_and_identical_resume(self):
        with TemporaryDirectory() as tmp:
            src, dst = (Path(tmp)/f"{n}.zip" for n in (1, 2))
            rows = panels()
            with ZipFile(src, "x") as z:
                z.writestr("frozen.json", json.dumps(freeze(rows, 1)))
                z.writestr("development.json", json.dumps(rows))
                z.writestr("audit_once.json", json.dumps({"dates":["2025-01-29"]}))
                z.writestr("sources.md", "synthetic")
            initial = advance(src)
            with self.assertRaises(ValueError):
                advance(src, dst, 3)
            result = advance(src, dst, 2)
            self.assertEqual(result, advance(dst))
            self.assertEqual(result["already_seen"], initial["already_seen"])
            self.assertEqual(load(dst)[1], freeze(rows, 2))
            with self.assertRaises(FileExistsError):
                advance(src, dst, 2)
            self.assertEqual(advance(src), initial)

    def test_arbitrary_archive_rejected(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp)/"wrong.zip"
            with ZipFile(p,"x") as z:
                z.writestr("../data", "unrelated")
            with self.assertRaises(ValueError):
                advance(p)
