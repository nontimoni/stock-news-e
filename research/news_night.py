"""One E generation per new private archive, never load later prices to train."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import zipfile

from research.news_trial import freeze, validate_lock
from stocklab.news_search import fingerprint

FILES = {"development.json", "frozen.json", "audit_once.json", "sources.md"}


def load(path):
    with zipfile.ZipFile(path) as z:
        members = z.infolist()
        if (len(members) != len(FILES) or {m.filename for m in members} != FILES or
                any(m.file_size > 15_000_000 or m.flag_bits & 1 for m in members)):
            raise ValueError("E専用の非公開ZIPを指定してください。")
        data = {n: z.read(n) for n in FILES}
    lock = json.loads(data["frozen.json"])
    rows = json.loads(data["development.json"])
    audit_once = json.loads(data["audit_once.json"])
    validate_lock(lock)
    if (fingerprint(rows) != lock["panel"] or not data["sources.md"].strip() or
            lock["dates"] != [r["day"] for r in rows] or
            min(audit_once["dates"]) <= lock["through"]):
        raise ValueError("Eの開発期間・検証期間・入力が不整合です。")
    return rows, lock, data


def brief(lock, data):
    selected = lock["diagnostics"]["E"]
    return dict(round=lock["round"], digest=lock["digest"], through=lock["through"],
                id=lock["id"], gene=lock["gene"], development={k: v for k, v in selected.items() if k != "trades"},
                already_seen=sha256(data["audit_once.json"]).hexdigest(),
                last=lock["state"]["generations"][-1])


def advance(source, out=None, number=None):
    rows, lock, data = load(source)
    if out is None and number is None:
        return brief(lock, data)
    if not out or number != lock["round"] + 1:
        raise ValueError("Eの直後の1世代のみ指定してください。")
    later = freeze(rows, number, lock)
    if lock["state"]["generations"][-1]["next_budget"] != later["state"]["generations"][-1]["budget"]:
        raise ValueError("世代間で配分が一致しません。")
    data["frozen.json"] = json.dumps(later, ensure_ascii=False, allow_nan=False,
                                     separators=(",", ":")).encode()
    with zipfile.ZipFile(out, "x", compression=zipfile.ZIP_DEFLATED) as z:
        for name in sorted(FILES):
            z.writestr(name, data[name])
    after = load(out)
    if after[1] != later or after[2] != data:
        raise ValueError("出力の再検査に失敗しました。")
    return brief(later, data)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("--out", type=Path)
    p.add_argument("--next", type=int)
    args = p.parse_args()
    print(json.dumps(advance(args.source, args.out, args.next), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
