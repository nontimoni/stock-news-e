"""Versioned, deterministic search for intraday ETF rules. No live orders."""
from collections import Counter
from hashlib import sha256
import json
from random import Random
from statistics import median

from .news_evolution import BASE, FIELDS, portfolio

OPS = ("tune", "draw", "mutate", "cross")
WIDTH = 24
SEED = 20261219
VERSION = 1


def fingerprint(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                             allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def rank(item):
    score = item["score"]
    return (score is not None, score if score is not None else -1e10, item["count"],
            item["pnl"], -item["serial"])


def parents(archive):
    picks, seen = [], set()
    for item in sorted(archive, key=rank, reverse=True):
        if item["behavior"] not in seen and item["count"] > 0:
            picks.append(item)
            seen.add(item["behavior"])
        if len(picks) == 10:
            break
    if len(picks) < 2:
        raise ValueError("親の売買が不足しています。")
    return picks


def allocation(stats):
    # Keep all methods available. Reward novel proposals beating the prior
    # parent pool's median eligible score; don't use future test results.
    weights = {k: (1 + stats[k][1]) / (2 + stats[k][0]) for k in OPS}
    chosen = dict.fromkeys(OPS, 3)
    for _ in range(WIDTH - sum(chosen.values())):
        chosen[max(OPS, key=lambda k: weights[k] / (chosen[k]+1))] += 1
    return chosen


def different(value, options, rng):
    return rng.choice([x for x in options if x != value])


def propose(op, pool, rng, fields=FIELDS):
    if op == "draw":
        return {k: rng.choice(v) for k, v in fields.items()}, []
    p = rng.choice(pool)
    gene = p["gene"].copy()
    if op == "cross":
        q = rng.choice([z for z in pool if z["id"] != p["id"]])
        diff = [k for k in fields if gene[k] != q["gene"][k]]
        if len(diff) < 2:
            return gene, [p["id"]]
        for k in rng.sample(diff, rng.randrange(1, len(diff))):
            gene[k] = q["gene"][k]
        return gene, [p["id"], q["id"]]
    if op == "tune":
        k = rng.choice(("threshold", "wait", "volume", "hold"))
        opts = fields[k]
        i = opts.index(gene[k])
        gene[k] = rng.choice([opts[j] for j in (i-1, i+1) if 0 <= j < len(opts)])
    elif op == "mutate":
        k = rng.choice(("policy", "direction", "exit") if fields is FIELDS else tuple(
            k for k in fields if k not in ("threshold", "wait", "volume", "hold")))
        gene[k] = different(gene[k], fields[k], rng)
        if rng.random() < .5:
            k = rng.choice(tuple(fields))
            gene[k] = different(gene[k], fields[k], rng)
    return gene, [p["id"]]


def step(state, rows, *, independent=False, fields=FIELDS, evaluate=portfolio, starts=None):
    if state["panel"] != fingerprint(rows):
        raise ValueError("開発データが変わっています。")
    archive = state["trials"]
    previous = state["generations"]
    g = 1 + len(previous)
    rng = Random(f'{state["seed"]}:{g}:{int(independent)}')
    stats = state["stats"]
    budget = ({"draw": WIDTH} if independent else
              previous[-1]["next_budget"] if previous else {"seed": 4, "draw": WIDTH-4})
    pool = parents(archive) if archive and not independent else []
    valid = [t["score"] for t in pool if t["score"] is not None]
    hurdle = median(valid) if valid else None
    visited = {fingerprint(t["gene"]) for t in archive}
    seen = {t["behavior"] for t in archive}
    fixed = iter(starts or [BASE, dict(BASE, direction="down"), dict(BASE, direction="any"),
                  dict(BASE, direction="down", policy="unanimous", hold=5)])
    new = []
    # Explicit order also makes JSON key reordering harmless on resumption.
    for op in ("seed",) + OPS:
        for _ in range(budget.get(op, 0)):
            used = op
            for attempt in range(300):
                if attempt == 150:
                    used = "draw"
                gene, lineage = (next(fixed).copy(), []) if used == "seed" else propose(used, pool, rng, fields)
                marker = fingerprint(gene)
                if marker not in visited:
                    break
            else:
                raise ValueError("新しい候補を生成できません。")
            visited.add(marker)
            result = evaluate(gene, rows)
            actions = [(t["day"], t["entry"], t["end"]) for t in result["trades"]]
            behavior = fingerprint(actions)
            novel = behavior not in seen
            seen.add(behavior)
            if pool and used in OPS:
                stats[used][0] += 1
                stats[used][1] += int(novel and result["score"] is not None and
                                      (hurdle is None or result["score"] > hurdle))
            ident = ("R" if independent else "E") + f"{g:06}-{len(new)+1:02}"
            new.append(dict(id=ident, serial=len(archive)+len(new)+1, gene=gene,
                            parents=lineage, method=used, planned=op, novel=novel,
                            behavior=behavior, **{k: v for k, v in result.items() if k != "trades"}))
    archive.extend(new)
    best = max(archive, key=rank)
    next_budget = {"draw": WIDTH} if independent else allocation(stats)
    previous.append(dict(generation=g, budget=budget, actual=dict(Counter(t["method"] for t in new)),
                         novel=sum(t["novel"] for t in new), eligible=sum(t["score"] is not None for t in new),
                         leader=best["id"], born_best=max(new, key=rank)["id"],
                         next_budget=next_budget, score_threshold=hurdle))


def fresh(rows, seed=SEED):
    return dict(seed=seed, panel=fingerprint(rows), generations=[], trials=[],
                stats={op: [0, 0] for op in OPS})


def evolve(rows, generations, seed=SEED):
    if not 1 <= generations <= 200:
        raise ValueError("世代数が範囲外です。")
    state = fresh(rows, seed)
    for _ in range(generations):
        step(state, rows)
    return state
