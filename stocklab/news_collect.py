"""Opt-in RSS/Atom snapshots for research. Only configured feeds are fetched.

The append-only SQLite journal separates publication time from actual receipt.
Fixtures are parsed offline and stamped when read, never backdated.
"""
import argparse
from contextlib import closing
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256
import http.client
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import socket
import sqlite3
import stat
import tempfile
import time
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

GDELT = "https://data.gdeltproject.org/gdeltv3/gal/feed.rss"
LIMIT = 16 * 1024 * 1024
UTC = timezone.utc


def _digest(*values):
    return sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()


def _utc(value):
    if not value:
        return None
    try:
        try:
            stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            stamp = parsedate_to_datetime(value)
        if stamp.utcoffset() is not None:
            return stamp.astimezone(UTC).isoformat()
    except (ValueError, TypeError, OverflowError):
        pass
    return None


def _url(value, *, feed=False):
    if not value or len(value) > 8192 or any(c.isspace() or ord(c) < 32 for c in value):
        raise ValueError("URL")
    u = urlsplit(value)
    if (not u.hostname or u.username is not None or u.port == 0
            or u.scheme not in ("https", "http")):
        raise ValueError("URL")
    if feed and (u.scheme != "https" or u.port not in (None, 443) or u.fragment):
        raise ValueError("HTTPS port 443 required")
    return u


def _read(stream):
    data = stream.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("feed too large")
    return data


def fetch(url):
    """Connect only to a resolved public address. No redirects, cookies or article GETs."""
    u = _url(url, feed=True)
    host = u.hostname.encode("idna").decode()
    addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    if not addresses:
        raise ValueError("no address")
    for info in addresses:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global or ip.is_multicast:
            raise ValueError("non-public address")
    def connect(addr, timeout, source):
        # Keep the hostname for TLS verification and try only vetted IPs.
        deadline = time.monotonic() + timeout
        for i, info in enumerate(addresses):
            try:
                return socket.create_connection((info[4][0], 443), timeout)
            except OSError:
                timeout = deadline - time.monotonic()
                if timeout <= 0 or i == len(addresses) - 1:
                    raise

    with closing(http.client.HTTPSConnection(host, timeout=20)) as connection:
        connection._create_connection = connect
        target = (u.path or "/") + ("?" + u.query if u.query else "")
        connection.request("GET", target, headers={"User-Agent": "StockLabResearch/1.0"})
        with connection.getresponse() as response:
            if response.status != 200:
                raise ValueError("HTTP %s" % response.status)
            return _read(response)


def _tag(node):
    return node.tag.rsplit("}", 1)[-1].lower()


def parse_feed(data):
    """Return a list of (URL, title, published_at), and count unusable entries."""
    if len(data) > LIMIT:
        raise ValueError("feed too large")
    text = data.decode("utf-8-sig")
    if "<!DOCTYPE" in text or "<!ENTITY" in text or "\x00" in text:
        raise ValueError("DTD or invalid encoding")
    root = ET.fromstring(text)
    if _tag(root) not in ("rss", "rdf", "feed") or (
            _tag(root) == "rss" and not any(_tag(c) == "channel" for c in root)):
        raise ValueError("expected RSS/Atom")
    items, rejected = [], 0
    for node in root.iter():
        if _tag(node) not in ("entry", "item"):
            continue
        fields = {}
        for c in node:
            key = _tag(c)
            if key == "link" and c.get("rel", "alternate") != "alternate":
                continue
            value = c.get("href") if key == "link" else None
            value = (value or "".join(c.itertext())).strip()
            if value:
                fields.setdefault(key, value)
        link = fields.get("link", fields.get("guid", ""))
        title = " ".join(fields.get("title", "").split())
        try:
            _url(link)
            if not title or len(title) > 4096:
                raise ValueError("title")
        except ValueError:
            rejected += 1
            continue
        published = fields.get("pubdate") or fields.get("published") or fields.get("date")
        items.append((link, title, _utc(published)))
    if rejected and not items:
        raise ValueError("no usable entries")
    return items, rejected


def open_journal(path):
    path = Path(path)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("use a private regular file")
    finally:
        os.close(fd)
    db = sqlite3.connect(path, timeout=20)
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE IF NOT EXISTS news_sources(source TEXT PRIMARY KEY, binding TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS news_polls(
            source TEXT, at TEXT, status TEXT, error TEXT, new_count INTEGER,
            duplicates INTEGER, rejected INTEGER, gap_seconds REAL);
        CREATE INDEX IF NOT EXISTS news_coverage ON news_polls(source,status,at);
        CREATE TABLE IF NOT EXISTS news_items(
            id TEXT PRIMARY KEY, supersedes TEXT, source TEXT, url TEXT, title TEXT,
            published_at TEXT, first_seen TEXT);
        CREATE INDEX IF NOT EXISTS news_versions ON news_items(source,url,first_seen);
        CREATE INDEX IF NOT EXISTS news_times ON news_items(first_seen);
    """)
    return db


def poll(db, name, endpoint, *, fixture=False, minutes=5, clock=None):
    """Store one source in one transaction. Report failures separately from zero news."""
    clock = clock or (lambda: datetime.now(UTC))
    error, items, rejected = None, [], 0
    binding = "fixture" if fixture else _digest(endpoint)
    try:
        if fixture:
            with open(endpoint, "rb") as stream:
                data = _read(stream)
        else:
            data = fetch(endpoint)
        items, rejected = parse_feed(data)
    except (ValueError, OSError, ET.ParseError, http.client.HTTPException) as exc:
        error = type(exc).__name__
        if isinstance(exc, ValueError) and re.fullmatch(r"HTTP [0-9]{3}", str(exc)):
            error = str(exc)
    now = clock()
    if now.utcoffset() is None:
        raise ValueError("aware clock required")
    at = now.astimezone(UTC).isoformat(timespec="microseconds")
    new = duplicates = 0
    with db:
        db.execute("INSERT OR IGNORE INTO news_sources VALUES(?,?)", (name, binding))
        if db.execute("SELECT binding FROM news_sources WHERE source=?", (name,)).fetchone()[0] != binding:
            raise ValueError("source ID already bound to a different feed or fixture")
        prev = db.execute("SELECT MAX(at) FROM news_polls WHERE source=? AND status='ok'",
                          (name,)).fetchone()[0]
        elapsed = (now - datetime.fromisoformat(prev)).total_seconds() if prev else 0
        if elapsed < 0:
            raise ValueError("clock moved backward")
        gap = elapsed if elapsed > minutes * 90 else None
        for url, title, published in items:
            # Headline changes on the same URL are revisions. A repost of an old
            # version does not reactivate it. Retain the first publication stamp.
            ident = _digest(name, url, title)
            if db.execute("SELECT 1 FROM news_items WHERE id=?", (ident,)).fetchone():
                duplicates += 1
                continue
            prior = db.execute("SELECT id FROM news_items WHERE source=? AND url=? "
                               "ORDER BY first_seen DESC,rowid DESC LIMIT 1", (name, url)).fetchone()
            db.execute("INSERT INTO news_items VALUES(?,?,?,?,?,?,?)",
                       (ident, prior[0] if prior else None, name, url, title, published, at))
            new += 1
        report = dict(source=name, at=at, status="error" if error else "ok", error=error,
                      new_count=new, duplicates=duplicates, rejected=rejected, gap_seconds=gap)
        db.execute("INSERT INTO news_polls VALUES(?,?,?,?,?,?,?,?)", tuple(report.values()))
    return report


def export(db, path):
    path = Path(path).absolute()
    dbfile = Path(db.execute("PRAGMA database_list").fetchone()[2]).resolve()
    if path.resolve() in {Path(str(dbfile) + suffix) for suffix in ("", "-journal", "-wal", "-shm")}:
        raise ValueError("export cannot replace journal")
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            for item in db.execute("SELECT * FROM news_items ORDER BY first_seen,rowid"):
                print(json.dumps(dict(item), ensure_ascii=False), file=stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def main(argv=None):
    p = argparse.ArgumentParser(description="見出しを記録。売買処理なし。")
    p.add_argument("--db", required=True, type=Path)
    choice = p.add_mutually_exclusive_group()
    choice.add_argument("--source", action="append", metavar="ID=HTTPS_URL")
    choice.add_argument("--fixture", action="append", metavar="ID=XML_FILE")
    choice.add_argument("--export-only", action="store_true")
    p.add_argument("--export", type=Path, help="全履歴のJSONL。指定ファイルを置換")
    p.add_argument("--loop", action="store_true")
    p.add_argument("--interval-minutes", type=int, choices=(1, 5, 15), default=5)
    a = p.parse_args(argv)
    if a.export_only and (a.loop or not a.export or not a.db.is_file()):
        p.error("--export-only requires existing --db and --export without --loop")
    if a.loop and a.fixture:
        p.error("fixture import is single-shot")
    sources = {}
    for spec in a.source or a.fixture or ([] if a.export_only else ["gdelt=" + GDELT]):
        name, _, value = spec.partition("=")
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", name) or name in sources or not value:
            p.error("unique ID=value required")
        if a.fixture:
            if a.export and a.export.resolve() == Path(value).resolve():
                p.error("export would replace a fixture")
        else:
            try:
                _url(value, feed=True)
            except ValueError:
                p.error("a public HTTPS feed is required")
        sources[name] = value
    with closing(open_journal(a.db)) as db:
        interval = a.interval_minutes * 60
        due = time.monotonic()
        while True:
            failed = False
            for name, endpoint in sources.items():
                result = poll(db, name, endpoint, fixture=bool(a.fixture), minutes=a.interval_minutes)
                print(json.dumps(result), flush=True)
                failed |= result["status"] != "ok"
            if a.export:
                export(db, a.export)
            if not a.loop:
                return int(failed)
            due += interval * max(1, math.floor((time.monotonic() - due) / interval) + 1)
            time.sleep(max(0, due - time.monotonic()))


if __name__ == "__main__":
    raise SystemExit(main())
