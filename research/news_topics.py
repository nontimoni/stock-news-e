"""Optional E experiment on archived US stock headlines, independent of the SPY trial.

Events are news_links JSONL. Contexts are a predeclared JSON array of nonoverlapping
event_id/symbol windows. Supply anchor (start of first publication minute, or
first observation minute when unknown), preceding close "baseline", prior_volume,
26 consecutive OHLCV arrays from anchor, fx (JPY/USD) and fx_at. Optional facts
are consensus, consensus_at, actual and known_at. Use offset-aware ISO times.
Only complete, continuously trading regular-session windows; verify unusual
closes, halts and any upstream data gaps before use. No real orders.
"""
import argparse
from collections import Counter, defaultdict
from datetime import time
from decimal import Decimal
import json
from pathlib import Path

from stocklab.news_evolution import BASE, CAPITAL, FIELDS, amount, summarize
from stocklab.news_links import CATEGORIES, RELATIONS, instant
from stocklab.news_replay import EASTERN, MINUTE, history, number, simulate
from stocklab.news_search import fingerprint, fresh, rank, step
from stocklab.us_calendar import sessions

OPTIONS = {k: v for k, v in FIELDS.items() if k != "policy"}
OPTIONS.update(category=("any", *CATEGORIES, "other"), relation=("any", "direct", "indirect"),
               surprise=("any", "above", "below"), trust=("official", "corroborated"))
START = {k: v for k, v in BASE.items() if k != "policy"}
START.update(category="any", relation="any", surprise="any", trust="corroborated")
STARTS = [START, dict(START, direction="down"), dict(START, direction="any"),
          dict(START, direction="any", hold=5, wait=1)]


def panel(events, contexts, as_of, *, after=None, excluded=()):
    cutoff = instant(as_of)
    histories = history(events, cutoff)
    seen, end, result = set(excluded), None, []
    for c in sorted(contexts, key=lambda r: instant(r["anchor"])):
        anchor = instant(c["anchor"])
        if anchor + 26 * MINUTE > cutoff or (after and anchor <= instant(after)):
            continue
        local = anchor.astimezone(EASTERN)
        key = c["event_id"], c["symbol"]
        if (key[0] in seen or (end and anchor < end) or local.second or local.microsecond
                or not time(9, 31) <= local.time() <= time(15, 34)
                or not sessions(local.date(), local.date())):
            raise ValueError("時刻・取引日・重複したイベントや検証窓を確認してください。")
        seen.add(key[0])
        end = anchor + 26 * MINUTE
        if instant(c["fx_at"]) > anchor:
            raise ValueError("公表前の為替を使うことはできません。")
        for field in ("baseline", "prior_volume", "fx"):
            number(c[field], positive=True)
        bars = c["bars"][:26]
        if len(bars) != 26:
            raise ValueError("連続した26本の分足が必要です。")
        for bar in bars:
            o, high, low, close, _ = [number(x, positive=True) for x in bar]
            if not low <= min(o, close) <= max(o, close) <= high:
                raise ValueError("分足の四本値が不正です。")
        updates = [r for t, r in histories.get(key, ()) if t < end]
        if not updates:
            raise ValueError("対象の配信履歴が窓内にありません。")
        initial = updates[0]
        published = instant(initial.get("published_at") or initial["first_seen"])
        if not anchor <= published < anchor + MINUTE or initial["relation"] not in RELATIONS:
            raise ValueError("発表時刻か銘柄との関係が一致しません。")
        row = dict(event_id=key[0], symbol=key[1], anchor=anchor.isoformat(),
                   day=str(local.date()), baseline=c["baseline"], prior_volume=c["prior_volume"],
                   bars=bars, fx=c["fx"], fx_at=c["fx_at"], updates=updates,
                   category=initial["category"], relation=initial["relation"])
        facts = c.get("facts")
        if facts and instant(facts["known_at"]) < end:
            if (instant(facts["consensus_at"]) >= anchor or
                    instant(facts["known_at"]) < published):
                raise ValueError("予想は公表分より前、実績は発表以降の情報に限ります。")
            row["facts"] = dict(known_at=facts["known_at"], consensus_at=facts["consensus_at"],
                                surprise=number(facts["actual"]) - number(facts["consensus"]))
        result.append(row)
    if not result:
        raise ValueError("指定期間に完了した検証窓がありません。")
    return result


def signal(g, row):
    relation = "direct" if row["relation"] == "direct" else "indirect"
    if g["category"] not in ("any", row["category"]) or g["relation"] not in ("any", relation):
        return None, "context"
    c = dict(row, trust=g["trust"])
    if g["surprise"] != "any":
        if not row.get("facts"):
            return None, "missing_consensus"
        diff = row["facts"]["surprise"]
        # simulate waits for known_at, even when the sign does not pass.
        match = diff > 0 if g["surprise"] == "above" else diff < 0
        c.update(facts=dict(row["facts"], surprise=int(match)), min_surprise=1)
    rule = {k: g[k] for k in FIELDS if k != "policy"}
    rule["policy"] = "any"
    anchor = instant(row["anchor"])
    timeline = [(instant(r["available_at"]), r) for r in row["updates"]]
    acts = list(simulate(timeline, c, rule, anchor, anchor + 25 * MINUTE))
    if len(acts) != 2 or acts[-1]["action"] != "EXIT" or acts[0]["action"] != "BUY":
        return None, acts[-1]["action"] if acts else "unavailable"
    entry, exit_at = ((instant(a["earliest_at"]) - anchor) // MINUTE for a in acts)
    if not 0 < entry < exit_at <= 25:
        raise ValueError("仮想取引時刻の順序が不正です。")
    return (entry, exit_at), acts[-1]["reason"]


def evaluate(g, rows):
    cash = peak = Decimal(CAPITAL)
    draw = Decimal(0)
    spent, years = defaultdict(Decimal), defaultdict(list)
    trades, skip = [], Counter()
    for r in rows:
        plan, reason = signal(g, r)
        if plan is None:
            skip[reason] += 1
            continue
        i, j = plan
        day = r["day"]
        buy = amount(r["bars"][i][0], r["fx"], "standard", True)
        if buy > cash or spent[day[:7]] + buy > CAPITAL:
            skip["budget"] += 1
            continue
        spent[day[:7]] += buy
        pnl = amount(r["bars"][j][0], r["fx"], "standard", False) - buy
        cash += pnl
        peak = max(peak, cash)
        draw = max(draw, 1-cash/peak)
        bp = float(10000 * pnl / buy)
        years[day[:4]].append(bp)
        trades.append(dict(day=r["anchor"], symbol=r["symbol"], entry=i, end=j,
                           pnl=float(pnl), net_bp=bp, reason=reason))
    return summarize(cash, draw, trades, skip, years)


def run(events, contexts, as_of, generations=10, frozen=None):
    if frozen is not None:
        if (frozen.get("mode") != "topic_fit" or
                frozen["digest"] != fingerprint({k: v for k, v in frozen.items() if k != "digest"})):
            raise ValueError("対象外の固定記録です。")
        rows = panel(events, contexts, as_of, after=frozen["as_of"], excluded=frozen["ids"])
        return dict(mode="topic_test", fixed=frozen["digest"], as_of=as_of,
                    count=len(rows), panel=fingerprint(rows), results=evaluate(frozen["gene"], rows))
    if not 1 <= generations <= 200:
        raise ValueError("世代数は1〜200です。")
    rows = panel(events, contexts, as_of)
    state = fresh(rows)
    for _ in range(generations):
        step(state, rows, fields=OPTIONS, evaluate=evaluate, starts=STARTS)
    best = max(state["trials"], key=rank)
    if best["score"] is None:
        raise ValueError("12取引かつ3年分以上の候補がありません。")
    obj = dict(mode="topic_fit", as_of=as_of, ids=[r["event_id"] for r in rows],
               state=state, gene=best["gene"], results=evaluate(best["gene"], rows))
    return dict(obj, digest=fingerprint(obj))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("events", type=Path)
    parser.add_argument("contexts", type=Path)
    parser.add_argument("--as-of", required=True)
    parser.add_argument("--out", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--frozen", type=Path)
    mode.add_argument("--generations", type=int, default=10)
    args = parser.parse_args()
    with args.events.open(encoding="utf-8") as source:
        result = run((json.loads(s) for s in source if s.strip()),
                     json.loads(args.contexts.read_text(encoding="utf-8")), args.as_of,
                     args.generations, json.loads(args.frozen.read_text(encoding="utf-8"))
                     if args.frozen else None)
    with args.out.open("x", encoding="utf-8") as dst:
        json.dump(result, dst, ensure_ascii=False, allow_nan=False)


if __name__ == "__main__":
    main()
