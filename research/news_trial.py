"""Advance E only on the development panel. Freeze before opening a later panel."""
import argparse
from copy import deepcopy
from datetime import date, timedelta
import json
from pathlib import Path

from stocklab.news_evolution import comparison, portfolio, validate
from stocklab.news_search import SEED, VERSION, WIDTH, fingerprint, fresh, rank, step


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def publish(path, obj):
    encoded = json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    with path.open("x", encoding="utf-8") as f:
        f.write(encoded + "\n")


def verify_dates(rows):
    dates = [date.fromisoformat(r["day"]) for r in rows]
    if not dates or dates != sorted(set(dates)):
        raise ValueError("声明の時系列を確認してください。")
    for day, r in zip(dates, rows):
        if (r["event"]["day"] != str(day) or
                r["control"]["day"] != str(day - timedelta(days=7))):
            raise ValueError("対応日が不正です。")
    return dates


def freeze(rows, until=10, previous=None):
    days = verify_dates(rows)
    if not 1 <= until <= 200:
        raise ValueError("世代数は1〜200です。")
    state, random_run = fresh(rows), fresh(rows)
    if previous is not None:
        validate_lock(previous)
        old = previous["round"]
        if (previous["panel"] != fingerprint(rows) or until != old + 1):
            raise ValueError("前回の次の1世代と同じ開発パネルが必要です。")
        # Fully reproduce the prior research ledger, including every parent ID.
        if freeze(rows, old) != previous:
            raise ValueError("前回の結果を再現できません。")
        state, random_run = deepcopy(previous["state"]), deepcopy(previous["random"])
    for _ in range(len(state["generations"]), until):
        step(state, rows)
        step(random_run, rows, independent=True)
    best = max(state["trials"], key=rank)
    random_best = max(random_run["trials"], key=rank)
    if best["score"] is None or random_best["score"] is None:
        raise ValueError("最低取引条件を満たす案が不足しています。")
    payload = dict(version=VERSION, seed=SEED, round=until, width=WIDTH, panel=state["panel"],
                   through=str(days[-1]), dates=list(map(str, days)), state=state, random=random_run,
                   id=best["id"], gene=best["gene"], random_gene=random_best["gene"],
                   random_id=random_best["id"], diagnostics=compare_all(state, random_run, rows))
    return dict(payload, digest=fingerprint(payload))


def validate_lock(lock):
    if (lock["version"] != VERSION or lock["digest"] != fingerprint(
            {k: v for k, v in lock.items() if k != "digest"})):
        raise ValueError("固定記録の版または内容を確認してください。")
    if lock["through"] != max(lock["dates"]):
        raise ValueError("固定期間が一致しません。")
    for key, id_key, rule_key in (("state", "id", "gene"), ("random", "random_id", "random_gene")):
        state = lock[key]
        best = max(state["trials"], key=rank)
        validate(best["gene"])
        if (len(state["trials"]) != lock["round"] * WIDTH or state["panel"] != lock["panel"]
                or lock[id_key] != best["id"] or lock[rule_key] != best["gene"]):
            raise ValueError("世代数、試行数または代表が一致しません。")


def compare_all(state, random_run, rows):
    champion = max(state["trials"], key=rank)["gene"]
    first = max(state["trials"][:WIDTH], key=rank)["gene"]
    random_gene = max(random_run["trials"], key=rank)["gene"]
    return dict(comparison(champion, rows), first_generation=portfolio(first, rows),
                random=portfolio(random_gene, rows))


def audit(lock, rows):
    validate_lock(lock)
    days = verify_dates(rows)
    if days[0] - timedelta(days=7) <= date.fromisoformat(lock["through"]):
        raise ValueError("対照日も含め開発期間より後が必要です。")
    return dict(fixed=lock["digest"], panel=fingerprint(rows), dates=list(map(str, days)),
                results=compare_all(lock["state"], lock["random"], rows))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    p = parser.add_subparsers(dest="command", required=True)
    fit = p.add_parser("fit")
    fit.add_argument("--generations", type=int, default=10)
    fit.add_argument("--previous", type=Path)
    test = p.add_parser("audit")
    test.add_argument("--frozen", type=Path, required=True)
    for op in (fit, test):
        op.add_argument("panel", type=Path)
        op.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    rows = read(args.panel)
    if args.command == "fit":
        result = freeze(rows, args.generations, read(args.previous) if args.previous else None)
        print(json.dumps({k: result[k] for k in ("round", "through", "id", "gene", "digest")}))
    else:
        result = audit(read(args.frozen), rows)
        print(json.dumps(result["results"]["E"], ensure_ascii=False))
    publish(args.out, result)


if __name__ == "__main__":
    main()
