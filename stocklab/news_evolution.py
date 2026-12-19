"""E. Intraday event research only. Times are minute offsets from the release."""
from collections import Counter, defaultdict
from decimal import Decimal, ROUND_CEILING
from statistics import mean, pstdev

CAPITAL = 100_000
FIELDS = {
    "wait": (1, 5, 8, 10, 15),
    "direction": ("any", "up", "down"),
    "threshold": (0, 3, 5, 10, 20, 30),
    "policy": ("any", "hold", "change", "no_hike", "no_cut", "unanimous"),
    "volume": (0, 1, 2, 3),
    "hold": (2, 5, 10, 15, 20),
    "exit": ("time", "loss", "fade"),
}
BASE = dict(wait=5, direction="up", threshold=0, policy="any", volume=0,
            hold=20, exit="time")
COST = {"standard": ("0.001", "0.25"), "double": ("0.002", "0.5"),
        "low": ("0.0001", "0"), "gross": ("0", "0")}


def validate(gene):
    if not isinstance(gene, dict) or set(gene) != set(FIELDS):
        raise ValueError("Eの遺伝子の項目が不正です。")
    for k, opts in FIELDS.items():
        if type(gene[k]) is not type(opts[0]) or gene[k] not in opts:
            raise ValueError(f"Eの遺伝子が不正です。{k}")


def gate(gene, delta_bp, dissent, pct_bp, volume_ratio):
    """Compare only facts available by the decision time. pct_bp is in bp."""
    validate(gene)
    policy = gene["policy"]
    if policy == "unanimous" and dissent != 0:
        return False
    if policy in ("hold", "change", "no_hike", "no_cut"):
        if delta_bp is None or not {
            "hold": delta_bp == 0, "change": delta_bp != 0,
            "no_hike": delta_bp <= 0, "no_cut": delta_bp >= 0
        }[policy]:
            return False
    if gene["volume"] and (volume_ratio is None or volume_ratio < gene["volume"]):
        return False
    direction = gene["direction"]
    return (abs(pct_bp) >= gene["threshold"] and
            (direction == "any" or (direction == "up" and pct_bp > 0)
             or (direction == "down" and pct_bp < 0)))


def exit_signal(kind, price, close, previous):
    return ((kind == "loss" and close <= price * .9985) or
            (kind == "fade" and close < previous))


def timing(gene, row, *, delay=5, control=False):
    """A response to a completed bar cannot fill at that very bar's close."""
    if type(delay) is not int or delay < 0:
        raise ValueError("受信遅延の指定が不正です。")
    panel = row["control" if control else "event"]
    w = max(gene["wait"], delay)
    entry = w + 1
    if entry >= 25:
        return None
    bars = panel["bars"]
    pct_bp = 10000 * (bars[w-1][3] / panel["baseline"] - 1)
    ratio = sum(b[4] for b in bars[:w]) / w / panel["prior_volume"]
    # A sham date must never be given the announcement from the following week.
    delta, dissent = (None, None) if control else (row["delta_bp"], row["dissent"])
    if not gate(gene, delta, dissent, pct_bp, ratio):
        return None
    planned = min(25, entry + gene["hold"])
    for j in range(entry, planned - 2):
        if exit_signal(gene["exit"], bars[entry][0], bars[j][3], bars[j-1][3]):
            return entry, j + 2, gene["exit"]
    return entry, planned, "time"


def amount(price, rate, cost, buy):
    """One share, yen commission rounded up, separate FX spread on USD principal."""
    fee, fx = map(Decimal, COST[cost])
    usd = Decimal(str(price))
    notional = usd * Decimal(str(rate))
    charges = (notional * fee).to_integral_value(rounding=ROUND_CEILING) + fx * usd
    return notional + charges if buy else notional - charges


def portfolio(gene, rows, *, cost="standard", delay=5, control=False):
    validate(gene)
    if control and gene["policy"] != "any":
        raise ValueError("対照日には未来の政策情報を渡せません。")
    cash = peak = Decimal(CAPITAL)
    draw = Decimal(0)
    spent = defaultdict(Decimal)
    trades, skipped = [], Counter()
    years = defaultdict(list)
    last = ""
    for row in rows:
        p = row["control" if control else "event"]
        d, bars, fx = p["day"], p["bars"], p["fx"]
        if d <= last:
            raise ValueError("日付の逆転または重複です。")
        last = d
        plan = timing(gene, row, delay=delay, control=control)
        if plan is None:
            skipped["signal"] += 1
            continue
        entry, end, reason = plan
        buy = amount(bars[entry][0], fx, cost, True)
        if buy > cash or spent[d[:7]] + buy > CAPITAL:
            skipped["budget"] += 1
            continue
        sell = amount(bars[end][0], fx, cost, False)
        spent[d[:7]] += buy
        cash += sell - buy
        peak = max(peak, cash)
        draw = max(draw, 1 - cash / peak)  # settled equity, not intrabar
        bp = float(10000 * (sell - buy) / buy)
        years[d[:4]].append(bp)
        trades.append(dict(day=d, entry=entry, end=end, reason=reason,
                           pnl=float(sell-buy), net_bp=bp, equity=float(cash)))
    return summarize(cash, draw, trades, skipped, years)


def summarize(cash, draw, trades, skipped, years):
    pnl = [t["pnl"] for t in trades]
    bp = [t["net_bp"] for t in trades]
    annual = [mean(v) for v in years.values()]
    avg = mean(bp) if bp else None
    score = avg - .25 * pstdev(annual) if len(bp) >= 12 and len(annual) >= 3 else None
    return dict(equity=float(cash), pnl=float(cash-CAPITAL), count=len(pnl),
                wins=sum(v > 0 for v in pnl), drawdown_pct=float(draw*100),
                without_best=float(cash-CAPITAL)-max([0]+pnl),
                skipped=dict(skipped), avg_bp=avg, score=score, trades=trades)


def comparison(gene, rows):
    """Prespecified scenarios. No learning or re-selection here."""
    bare = dict(gene, policy="any")
    return {
        "E": portfolio(gene, rows),
        "double": portfolio(gene, rows, cost="double"),
        "low": portfolio(gene, rows, cost="low"),
        "gross": portfolio(gene, rows, cost="gross"),
        "fast": portfolio(gene, rows, delay=1),
        "late": portfolio(gene, rows, delay=15),
        "no_policy": portfolio(bare, rows),
        "previous_week_no_policy": portfolio(bare, rows, control=True),
        "first_up": portfolio(BASE, rows),
        "always": portfolio(dict(BASE, direction="any"), rows),
    }
