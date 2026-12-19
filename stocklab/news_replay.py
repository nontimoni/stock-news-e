"""Offline as-of replay only. Emit hypothetical intentions, never fills or orders.

The input is the history emitted by news_links. Only explicitly matched FOMC
windows can use the SPY experiment. Other stories can be reviewed as alerts.
Contexts supply one US Eastern 14:00 anchor, a pre-release close and 1-minute
OHLCV arrays indexed from the anchor. The cutoff can fall inside a bar.
"""

import argparse
from datetime import date, timedelta
import json
from math import isfinite
from pathlib import Path
from zoneinfo import ZoneInfo

from .news_evolution import exit_signal, gate, validate
from .news_links import instant

MINUTE = timedelta(minutes=1)
EASTERN = ZoneInfo("America/New_York")


def history(events, cutoff):
    grouped = {}
    for event in events:
        when = instant(event["available_at"])
        if when > cutoff:
            continue
        if instant(event["first_seen"]) > when or (
                event.get("published_at") and instant(event["published_at"]) > when):
            raise ValueError("取得・公表より前の情報は使えません。")
        key = event["event_id"], event["symbol"]
        group = grouped.setdefault(key, [])
        if group and when <= group[-1][0]:
            raise ValueError("同一銘柄・同一イベントの版は時刻順にしてください。")
        group.append((when, event))
    return grouped


def alerts(events, as_of, category=None, relation=None):
    for rows in history(events, instant(as_of)).values():
        row = rows[-1][1]
        if ((not category or row["category"] == category)
                and (not relation or row["relation"] == relation)):
            yield dict(row, action="ALERT", simulation=True)


def number(x, *, positive=False):
    if type(x) not in (int, float) or not isfinite(x) or (positive and x <= 0):
        raise ValueError("数値を確認してください。")
    return x


def decision(g, c, anchor, minute):
    """Use only facts known by decision and bars that have fully closed."""
    bars = c["bars"]
    if len(bars) < minute:
        return None, "missing_bars"
    facts = c.get("facts", {})
    if facts and not anchor <= instant(facts["known_at"]) <= anchor + MINUTE * minute:
        facts = {}
    if "min_surprise" in c:
        if "surprise" not in facts or instant(facts["consensus_at"]) >= anchor:
            return None, "missing_consensus"
        if number(facts["surprise"]) < number(c["min_surprise"]):
            return False, "surprise"
    delta, dissent = facts.get("delta_bp"), facts.get("dissent")
    if (g["policy"] == "unanimous" and dissent is None or
            g["policy"] not in ("any", "unanimous") and delta is None):
        return None, "missing_policy"
    if delta is not None:
        number(delta)
    if dissent is not None and (type(dissent) is not int or dissent < 0):
        raise ValueError("反対票数が不正です。")
    prior = c.get("prior_volume")
    if g["volume"] and not prior:
        return None, "missing_volume"
    volume = sum(number(b[4], positive=True) for b in bars[:minute])
    ratio = volume / minute / number(prior, positive=True) if prior else None
    close = number(bars[minute - 1][3], positive=True)
    move = (close / number(c["baseline"], positive=True) - 1) * 10000
    return gate(g, delta, dissent, move, ratio), "rule"


def simulate(rows, c, g, anchor, cutoff):
    position = c.get("position", "flat")
    trust = c.get("trust", "official")
    if position not in ("flat", "held", "pending") or trust not in ("official", "corroborated"):
        raise ValueError("保有状態または確認条件が不正です。")
    accepted = {"official", trust}

    def action(name, reason, t):
        dt = anchor + MINUTE * t
        next_bar = (dt + MINUTE).isoformat() if name in ("BUY", "EXIT") else None
        return dict(event_id=c["event_id"], symbol=c["symbol"], simulation=True,
                    action=name, reason=reason, decision_at=dt.isoformat(), earliest_at=next_bar)

    last = min(24, (cutoff - anchor) // MINUTE)
    buy = None
    retaining = False
    row, index = None, 0
    for t in range(last + 1):
        while index < len(rows) and rows[index][0] <= anchor + MINUTE * t:
            row = rows[index][1]
            index += 1
        if row is None:
            continue
        if (row["status"] in ("withdrawn", "revised") or row["category"] != c["category"]
                or row["relation"] != c["relation"]):
            held = position == "held" or (buy is not None and t > buy)
            yield action("EXIT" if held else "CANCEL", "invalidated", t)
            return
        if retaining:
            continue  # later corrections can still invalidate the holding
        if buy is None:
            if t < g["wait"] or row["status"] not in accepted:
                continue
            ok, reason = decision(g, c, anchor, t)
            if ok is None:
                continue
            if position == "held" and ok:
                yield action("HOLD", reason, t)
                retaining = True
                continue
            if not ok:
                result = {"held": "EXIT", "pending": "CANCEL", "flat": "SKIP"}[position]
                yield action(result, reason, t)
                return
            if t >= 24:
                break
            yield action("BUY", reason, t)
            buy = t + 1
        elif t >= buy:
            if t + 1 >= min(25, buy + g["hold"]):
                yield action("EXIT", "time", t)
                return
            if t == buy or g["exit"] == "time":
                continue
            bars = c["bars"]
            if len(bars) < t:
                yield action("WAIT", "missing_bars", t)
                return
            close = number(bars[t - 1][3], positive=True)
            if exit_signal(g["exit"], number(bars[buy][0], positive=True), close,
                           number(bars[t - 2][3], positive=True)):
                yield action("EXIT", g["exit"], t)
                return
    if buy is None and not retaining:
        result = {"held": "HOLD", "pending": "CANCEL", "flat": "SKIP"}
        yield action(result[position] if last >= 24 else "WAIT", "expired" if last >= 24 else "not_ready", last)


def replay(events, contexts, frozen, as_of):
    cutoff = instant(as_of)
    grouped = history(events, cutoff)
    g = frozen["gene"]
    validate(g)
    used, end = set(), None
    for c in sorted(contexts, key=lambda x: instant(x["anchor"])):
        anchor = instant(c["anchor"])
        if anchor > cutoff:
            continue
        local = anchor.astimezone(EASTERN)
        key = c["event_id"], c["symbol"]
        if (c["symbol"], c["category"], c["relation"]) != ("SPY", "monetary", "market"):
            raise ValueError("対象外のニュースは --alerts-only で確認してください。")
        if (local.date() <= date.fromisoformat(frozen["through"]) or local.hour != 14
                or local.minute or local.second or local.microsecond or key in used
                or (end is not None and anchor < end)):
            raise ValueError("開発期間内、対象外の時刻、重複した窓は指定できません。")
        used.add(key)
        end = anchor + MINUTE * 25
        rows = grouped.get(key, [])
        if rows:
            initial = rows[0][1]
            if instant(initial.get("published_at") or initial["first_seen"]) < anchor:
                raise ValueError("発表前の別記事を今回の声明に使うことはできません。")
        yield from simulate(rows, c, g, anchor, cutoff)


def main():
    p = argparse.ArgumentParser(description="取引を行わず、指定時点の情報だけで仮想判定")
    p.add_argument("events", type=Path)
    p.add_argument("contexts", type=Path, nargs="?")
    p.add_argument("frozen", type=Path, nargs="?")
    p.add_argument("--as-of", required=True)
    p.add_argument("--alerts-only", action="store_true")
    p.add_argument("--category")
    p.add_argument("--relation")
    args = p.parse_args()
    with args.events.open(encoding="utf-8") as stream:
        events = (json.loads(line) for line in stream if line.strip())
        if args.alerts_only:
            results = alerts(events, args.as_of, args.category, args.relation)
        elif args.contexts and args.frozen and not (args.category or args.relation):
            results = replay(events, json.loads(args.contexts.read_text(encoding="utf-8")),
                             json.loads(args.frozen.read_text(encoding="utf-8")), args.as_of)
        else:
            p.error("contexts frozen を指定するか、--alerts-only を使ってください。")
        for row in list(results):
            print(json.dumps(row, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
