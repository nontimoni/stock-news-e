"""Read a private Apps Script export locally. Do not print headline or URL text."""
from collections import Counter
from datetime import timedelta
import argparse
import json
from pathlib import Path
import re

from stocklab.news_links import CATEGORIES, instant, map_events, matcher, normalize

DEFAULT = dict(links=[dict(symbol="SPY", relation="market",
                           aliases=["FOMC", "Federal Reserve"], known_at="2021-01-01T00:00:00Z")],
               source_domains={"federalreserve.gov": "fed"}, official_sources=["fed"])
SOURCE = re.compile(r"stock_e_(fed|(?:health|gdelt)_\d{4}-\d\d-\d\d)\.jsonl")


def digest(directory, cutoff, config=None):
    now = instant(cutoff)
    items, seen, polls = [], set(), []
    for path in sorted(directory.glob("stock_e_*.jsonl")):
        if not SOURCE.fullmatch(path.name) or path.is_symlink() or not path.is_file():
            continue
        health = path.name.startswith("stock_e_health_")
        with path.open(encoding="utf-8-sig") as stream:
            for line in stream:
                r = json.loads(line)
                if r["source"] not in ("gdelt", "fed"):
                    raise ValueError("未登録の配信元です。")
                if health:
                    if now-timedelta(days=1) <= instant(r["at"]) <= now:
                        polls.append(r)
                    continue
                if instant(r["first_seen"]) <= now:
                    if r["id"] in seen:
                        raise ValueError("記事IDが重複しています。")
                    items.append(r)
                    seen.add(r["id"])
    items.sort(key=lambda r: instant(r["first_seen"]))
    if any(r.get("supersedes") and r["supersedes"] not in seen for r in items):
        raise ValueError("訂正の元記事がありません。先行ファイルも取得してください。")
    events = list(map_events(items, config or DEFAULT, as_of=cutoff))
    recent = [r for r in items if now-timedelta(days=1) <= instant(r["first_seen"])]
    patterns = {k: matcher(v) for k, v in CATEGORIES.items()}
    counts = Counter(next((k for k, f in patterns.items() if f(normalize(r["title"]))), "other")
                     for r in recent)
    state = {}
    for k in ("fed", "gdelt"):
        logs = [r for r in polls if r["source"] == k]
        last = max((instant(r["at"]) for r in logs if r["status"] == "ok"), default=None)
        state[k] = dict(polls=len(logs), errors=sum(r["status"] != "ok" for r in logs),
                        gaps=sum(bool(r.get("gap_seconds")) for r in logs),
                        last_ok=last.isoformat() if last else None,
                        stale=not last or now-last > timedelta(minutes=10))
    return dict(as_of=cutoff, health=state, received_24h=len(recent), categories=counts,
                mapped_updates_24h=sum(instant(r["available_at"]) >= now-timedelta(days=1)
                                       for r in events)), events


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("--as-of", required=True)
    p.add_argument("--links", type=Path)
    p.add_argument("--events", type=Path)
    a = p.parse_args()
    if not a.folder.is_dir():
        p.error("収集記録のディレクトリがありません。")
    stats, events = digest(a.folder, a.as_of,
                           json.loads(a.links.read_text(encoding="utf-8")) if a.links else None)
    if a.events:
        with a.events.open("x", encoding="utf-8") as f:
            for event in events:
                print(json.dumps(event, ensure_ascii=False), file=f)
    print(json.dumps(stats, ensure_ascii=False))


if __name__ == "__main__":
    main()
