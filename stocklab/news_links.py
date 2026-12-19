"""Point-in-time headline matching for simulations only. No trade or sentiment inference.

Replay the complete collector archive in first_seen order. A link's aliases name
the subject of a story, and symbol is the potentially affected security. For
example, relation=supplier means news about a supplier of the target symbol.
An optional topic_id must identify a specific event, not a broad subject.
"""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import unicodedata
from urllib.parse import parse_qsl, urlencode, urlsplit


CATEGORIES = {
    "monetary": ["FOMC", "Federal Reserve", "Fed rate", "金融政策", "政策金利", "日銀"],
    "earnings": ["earnings", "profit warning", "financial results", "決算", "業績予想", "業績修正"],
    "disaster": ["earthquake", "tsunami", "typhoon", "flood", "地震", "津波", "洪水", "台風"],
    "conflict": ["war", "invasion", "ceasefire", "airstrike", "戦争", "侵攻", "停戦", "空爆"],
    "tariffs": ["tariff", "tariffs", "import duty", "関税"],
    "innovation": ["breakthrough", "new technology", "新技術", "技術革新", "新製品"],
}
RELATIONS = ("direct", "supplier", "customer", "competitor", "industry", "sector", "region", "market")
WINDOW = timedelta(hours=24)


def instant(s):
    if not isinstance(s, str):
        raise ValueError("時刻が必要です。")
    d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if d.tzinfo is None:
        raise ValueError("時刻にはUTCオフセットを付けてください。")
    return d.astimezone(timezone.utc)


def normalize(s):
    return " ".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", s).casefold()))


def matcher(words):
    if not isinstance(words, list) or not words:
        raise ValueError("検索語の配列が必要です。")
    pats = []
    for word in words:
        w = normalize(word)
        if not w:
            raise ValueError("空の検索語です。")
        before = r"(?<![a-z0-9])" if w[0].isascii() else ""
        after = r"(?![a-z0-9])" if w[-1].isascii() else ""
        pats.append(before + re.escape(w) + after)
    return re.compile("|".join(pats)).search


def compile_links(links):
    versions = {}
    for i, link in enumerate(links):
        key = link.get("key", i)
        if "key" in link and (not isinstance(key, str) or not key.strip()):
            raise ValueError("リンクの版には文字列のkeyが必要です。")
        start = instant(link["known_at"])
        end = instant(link["until"]) if link.get("until") else None
        if (not link["symbol"].strip() or link["relation"] not in RELATIONS
                or (end and end <= start) or start in versions.get(key, {})):
            raise ValueError("銘柄、関係、適用期間または版が不正です。")
        versions.setdefault(key, {})[start] = (
            end, link["symbol"], link["relation"], matcher(link["aliases"]))
    return [sorted(v.items(), reverse=True) for v in versions.values()]


def targets(versions, title, when):
    matches = {}
    for history in versions:
        for start, (end, symbol, relation, test) in history:
            if start > when:
                continue
            if (end is None or when < end) and test(title):
                if symbol not in matches or RELATIONS.index(relation) < RELATIONS.index(matches[symbol]):
                    matches[symbol] = relation
            break  # an expired replacement never reinstates an older link
    return matches


def topic_index(topics):
    """Only explicitly grouped, dated headline translations can corroborate."""
    result = {}
    for topic in topics:
        for text in topic["titles"]:
            key = normalize(text)
            if not topic["id"] or not key or key in result:
                raise ValueError("個別事象のIDまたは見出し対応表が不正です。")
            result[key] = (instant(topic["known_at"]), topic["id"])
    return result


def address(raw):
    url = urlsplit(raw)
    if url.scheme not in ("http", "https") or not url.hostname or url.username is not None:
        raise ValueError("記事URLが不正です。")
    domain = url.hostname.lower().removeprefix("www.")
    query = sorted((k, v) for k, v in parse_qsl(url.query, keep_blank_values=True)
                   if not k.lower().startswith("utm_") and k.lower() not in ("fbclid", "gclid"))
    return domain, (domain, url.port, url.path, urlencode(query))


def timeline(items, delay_seconds, as_of):
    if type(delay_seconds) is not int or delay_seconds < 0:
        raise ValueError("処理時間が不正です。")
    cutoff = instant(as_of) if as_of else None
    seen, replaces, queue = {}, {}, []
    for n, row in enumerate(items):
        observed = instant(row["first_seen"])
        if cutoff and observed > cutoff:
            continue
        pub = instant(row["published_at"]) if row.get("published_at") else None
        ready = max(observed, pub or observed) + timedelta(seconds=delay_seconds)
        uid, old = row["id"], row.get("supersedes")
        if not uid or uid in seen or (old and (old not in seen or seen[old] > observed or old in replaces)):
            raise ValueError("記事IDの重複または改訂履歴の不整合です。全履歴を入力してください。")
        seen[uid] = observed
        if old:
            replaces[old] = ready
        if not cutoff or ready <= cutoff:
            queue.append((ready, n, observed, pub, row))
    # If an intermediate version was replaced before its publication,
    # link its correction directly to the last observable predecessor.
    skipped = {}
    for ready, _, observed, pub, row in queue:
        parent = row.get("supersedes")
        if row["id"] in replaces and replaces[row["id"]] < ready:
            skipped[row["id"]] = skipped.get(parent, parent)
    for ready, _, observed, pub, row in sorted(queue):
        if row["id"] in skipped:
            continue
        if row.get("supersedes") in skipped:
            row = dict(row, supersedes=skipped[row["supersedes"]], correction=True)
        yield ready, observed, pub, row


def map_events(items, config, *, delay_seconds=0, as_of=None):
    """Emit chronological state changes keyed by (event_id, symbol).

    The latest state at or before the decision time wins. 'withdrawn' cancels
    an old association. Neither a revision nor a reprint authenticates news.
    """
    versions = compile_links(config["links"])
    topics = topic_index(config.get("topics", []))
    categories = {k: matcher(v) for k, v in (CATEGORIES | config.get("categories", {})).items()}
    domains = {k.lower().removeprefix("www."): v for k, v in config.get("source_domains", {}).items()}
    official = set(config.get("official_sources", []))
    groups, index, lineage, pending = {}, {}, {}, {}
    last = None
    for ready, observed, pub, row in timeline(items, delay_seconds, as_of):
        if ready != last:
            yield from pending.values()
            pending.clear()
            last = ready
        domain, location = address(row["url"])
        publisher = domains.get(domain)
        trusted = publisher in official and publisher == row["source"]
        title = normalize(row["title"])
        uid, old = row["id"], row.get("supersedes")
        keys = [("url", location)]
        topic = row.get("topic_id")
        if not topic and title in topics and topics[title][0] <= observed:
            topic = topics[title][1]
        if topic:
            keys.append(("topic", topic))
        elif title:
            keys.append(("headline", title))
        eid = lineage.get(old)
        if not eid:
            eid = next((index[k] for k in keys if k in index and
                        ready - groups[index[k]]["start"] < WINDOW), None)
        if eid is None:
            eid = hashlib.sha256(uid.encode()).hexdigest()[:24]
            groups[eid] = dict(start=ready, active={}, titles={},
                               official=False, revised=False)
        group = groups[eid]
        lineage[uid] = eid
        for k in keys:
            index[k] = eid

        withdrawn = row.get("retracted") is True or title.startswith(("withdrawn ", "retracted ", "撤回 ", "取り消し "))
        changed = bool(old) or row.get("correction") is True or withdrawn or title.startswith(("correction ", "訂正 "))
        if not changed and group["revised"]:
            continue  # late syndication must not silently restore withdrawn news
        if changed:
            group.update(titles={}, official=False, revised=True)
        if title in group["titles"] and not trusted:
            continue
        group["titles"][title] = publisher
        group["official"] |= trusted
        sources = sorted({p for p in group["titles"].values() if p})
        status = ("revised" if group["revised"] else "official" if group["official"] else
                  "corroborated" if len(sources) >= 2 else "unconfirmed")
        category = next((name for name, test in categories.items() if test(title)), "other")
        matches = {} if withdrawn else targets(versions, title, min(observed, pub or observed))
        previous = group["active"]
        active = {} if changed else previous.copy()
        if changed:
            for symbol in previous.keys() - matches.keys():
                active[symbol] = (*previous[symbol][:2], "withdrawn")
        for symbol, relation in matches.items():
            active[symbol] = (category, relation, status)
        for symbol in sorted(active):
            cat, rel, state = active[symbol]
            if not changed and previous.get(symbol) == active[symbol]:
                continue
            pending[eid, symbol] = dict(
                event_id=eid, symbol=symbol, category=cat, relation=rel, status=state,
                sources=sources, item_id=uid, source=row["source"], url=row["url"],
                published_at=pub.isoformat() if pub else None, first_seen=observed.isoformat(),
                available_at=ready.isoformat())
        group["active"] = {k: v for k, v in active.items() if v[2] != "withdrawn"}
    yield from pending.values()


def main():
    parser = argparse.ArgumentParser(description="見出しと当時判明していた銘柄の関係を照合")
    parser.add_argument("items", type=Path)
    parser.add_argument("config", type=Path)
    parser.add_argument("--delay-seconds", type=int, default=0)
    parser.add_argument("--as-of", help="既知の情報だけを出力する期限（オフセット付き日時）")
    args = parser.parse_args()
    config = json.loads(args.config.read_text(encoding="utf-8"))
    with args.items.open(encoding="utf-8") as stream:
        rows = (json.loads(line) for line in stream if line.strip())
        for event in map_events(rows, config, delay_seconds=args.delay_seconds, as_of=args.as_of):
            print(json.dumps(event, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
