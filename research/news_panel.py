"""Build a private FOMC panel paired with the previous week's same weekday.

Times on input bars are US Eastern minute starts. Each YYYY-MM.csv is
headerless and has local timestamp, open, high, low, close, volume. Only the
13:59 close and volume and the 30 bars starting at 14:00 are used. The date bounds
apply to statement days, so a paired control can precede the lower bound.
"""

import argparse
import csv
import json
import math
from datetime import date, timedelta
from pathlib import Path


_MINUTES = ("13:59:00",) + tuple(f"14:{i:02}:00" for i in range(30))
_WEEK = timedelta(days=7)


def _date(raw):
    day = date.fromisoformat(raw)
    if day.isoformat() != raw:
        raise ValueError(f"日付は YYYY-MM-DD で指定します。{raw}")
    return day


def _rows(path, fields):
    columns = fields.split(",")
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = csv.reader(f, strict=True)
        if next(rows, None) != columns:
            raise ValueError(f"{path.name} の列名が不正です。")
        for row in rows:
            if len(row) != len(columns) or not row[-1].strip():
                raise ValueError(f"{path.name} の {rows.line_num} 行目が不正です。")
            yield row


def _rates(path, wanted):
    rates = {}
    for raw, obs, fx, _ in _rows(path, "date,obs_date,jpy_per_usd,source"):
        day = _date(raw)
        if day not in wanted:
            continue
        # These Wed/Thu meetings use the Friday from the preceding business
        # week, released by H.10 on Monday (Tuesday for a Monday holiday).
        friday = day - timedelta(days=day.weekday() + 3)
        rate = float(fx)
        if day in rates or _date(obs) != friday or not 0 < rate < 10000:
            raise ValueError(f"{day} の前週金曜のドル円が不正または重複しています。")
        rates[day] = dict(fx_day=obs, fx=rate)
    if rates.keys() != wanted:
        raise ValueError(f"{min(wanted - rates.keys())} のドル円がありません。")
    return rates


def _bars(directory, wanted):
    values = {str(day): {} for day in wanted}
    for month in sorted({day[:7] for day in values}):
        with (directory / f"{month}.csv").open(encoding="utf-8-sig", newline="") as f:
            for row in csv.reader(f, strict=True):
                if not row or row[0][:10] not in values:
                    continue
                stamp = row[0]
                day, tm = stamp[:10], stamp[11:]
                if day[:7] != month or stamp != f"{day} {tm}":
                    raise ValueError(f"分足の年月または時刻が不正です。{stamp}")
                if tm not in _MINUTES:
                    continue
                if tm in values[day] or len(row) != 6:
                    raise ValueError(f"分足が重複または列数が不正です。{stamp}")
                o, h, low, c, volume = map(float, row[1:])
                if not (all(map(math.isfinite, (o, h, low, c, volume)))
                        and 0 < low <= o <= h and low <= c <= h
                        and volume > 0 and volume.is_integer()):
                    raise ValueError(f"分足の価格または出来高が不正です。{stamp}")
                values[day][tm] = [o, h, low, c, int(volume)]
    result = {}
    for day, data in values.items():
        for tm in _MINUTES:
            if tm not in data:
                raise ValueError(f"分足がありません。{day} {tm}")
        result[_date(day)] = dict(day=day, baseline=data[_MINUTES[0]][3],
                                  prior_volume=data[_MINUTES[0]][4],
                                  bars=[data[tm] for tm in _MINUTES[1:]])
    return result


def build(prices, labels, fx, through, since=None):
    """Return time-ordered meeting rows without opening later monthly files."""
    start = _date(since) if since is not None else date.min
    stop = _date(through)
    meetings = {}
    for raw, upper, delta, dissent, source in _rows(labels, "date,upper_bp,delta_bp,dissent,source"):
        day = _date(raw)
        if not start <= day <= stop:
            continue
        upper, delta, dissent = int(upper), int(delta), int(dissent)
        if (day in meetings or day.weekday() not in (2, 3)
                or not 0 <= dissent <= 12 or min(upper, upper - delta) < 0):
            raise ValueError(f"声明の日付または内容が不正です。{day}")
        meetings[day] = dict(day=raw, upper_bp=upper, delta_bp=delta,
                             dissent=dissent, source=source)
    if not meetings:
        raise ValueError("指定期間に声明がありません。")
    controls = {day - _WEEK for day in meetings}
    if controls.intersection(meetings):
        raise ValueError("対照日と声明日が重複しています。")
    wanted = controls.union(meetings)
    rates = _rates(fx, wanted)
    prices_by_day = _bars(prices, wanted)
    paired = {d: {**prices_by_day[d], **rates[d]} for d in wanted}
    return [dict(meetings[d], event=paired[d], control=paired[d - _WEEK])
            for d in sorted(meetings)]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("prices", "labels", "fx", "out"):
        parser.add_argument("--" + flag, type=Path, required=True)
    parser.add_argument("--through", required=True)
    parser.add_argument("--since")
    args = parser.parse_args(argv)
    panel = build(args.prices, args.labels, args.fx, args.through, args.since)
    with args.out.open("x", encoding="utf-8") as f:
        json.dump(panel, f, ensure_ascii=False, allow_nan=False)
        f.write("\n")


if __name__ == "__main__":
    main()
