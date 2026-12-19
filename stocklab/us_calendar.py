"""NYSE・Nasdaq 米国株の立会日（米国東部時間の日付、2026年12月時点）。

2000〜2022年は日足の日付を照合。臨時休場等は取引所の公表資料で確認。
https://fred.stlouisfed.org/series/NASDAQCOM
https://www.sec.gov/Archives/edgar/data/1120193/000091205702012206/a2074352z10-k.htm
https://www.nasdaqtrader.com/content/newsalerts/2004/upcnotices/069-04.pdf
https://www.nasdaqtrader.com/content/newsalerts/2006/upcnotices/068-06.pdf
https://www.nasdaqtrader.com/TraderNews.aspx?id=ETA2012-44
https://www.nasdaqtrader.com/TraderNews.aspx?id=ETA2012-45
https://www.nasdaqtrader.com/TraderNews.aspx?id=ETA2018-99
https://ir.theice.com/press/news-details/2018/NYSE-Group-Announces-2019-2020-and-2021-Holiday-and-Early-Closings-Calendar/default.aspx
https://www.nasdaqtrader.com/TraderNews.aspx?id=ETA2022-55
https://www.nasdaqtrader.com/content/technicalsupport/2023tradingcalendar.pdf
https://www.nasdaqtrader.com/content/technicalsupport/2024tradingcalendar.pdf
https://www.nasdaqtrader.com/content/technicalsupport/2025tradingcalendar.pdf
https://www.nasdaqtrader.com/TraderNews.aspx?id=ETA2024-87
https://www.nasdaq.com/market-activity/stock-market-holiday-schedule
https://ir.theice.com/press/news-details/2022/NYSE-Group-Announces-2023-2024-and-2025-Holiday-and-Early-Closings-Calendar/default.aspx
"""

from datetime import date, timedelta

# 振替休場を含む終日休場日だけを MMDD で列挙。短縮取引日は日足1本に数える。
_HOLIDAYS = {
    2000: "0117 0221 0421 0529 0704 0904 1123 1225",
    2001: "0101 0115 0219 0413 0528 0704 0903 1122 1225",
    2002: "0101 0121 0218 0329 0527 0704 0902 1128 1225",
    2003: "0101 0120 0217 0418 0526 0704 0901 1127 1225",
    2004: "0101 0119 0216 0409 0531 0705 0906 1125 1224",
    2005: "0117 0221 0325 0530 0704 0905 1124 1226",
    2006: "0102 0116 0220 0414 0529 0704 0904 1123 1225",
    2007: "0101 0115 0219 0406 0528 0704 0903 1122 1225",
    2008: "0101 0121 0218 0321 0526 0704 0901 1127 1225",
    2009: "0101 0119 0216 0410 0525 0703 0907 1126 1225",
    2010: "0101 0118 0215 0402 0531 0705 0906 1125 1224",
    2011: "0117 0221 0422 0530 0704 0905 1124 1226",
    2012: "0102 0116 0220 0406 0528 0704 0903 1122 1225",
    2013: "0101 0121 0218 0329 0527 0704 0902 1128 1225",
    2014: "0101 0120 0217 0418 0526 0704 0901 1127 1225",
    2015: "0101 0119 0216 0403 0525 0703 0907 1126 1225",
    2016: "0101 0118 0215 0325 0530 0704 0905 1124 1226",
    2017: "0102 0116 0220 0414 0529 0704 0904 1123 1225",
    2018: "0101 0115 0219 0330 0528 0704 0903 1122 1225",
    2019: "0101 0121 0218 0419 0527 0704 0902 1128 1225",
    2020: "0101 0120 0217 0410 0525 0703 0907 1126 1225",
    2021: "0101 0118 0215 0402 0531 0705 0906 1125 1224",
    2022: "0117 0221 0415 0530 0620 0704 0905 1124 1226",
    2023: "0102 0116 0220 0407 0529 0619 0704 0904 1123 1225",
    2024: "0101 0115 0219 0329 0527 0619 0704 0902 1128 1225",
    2025: "0101 0120 0217 0418 0526 0619 0704 0901 1127 1225",
    2026: "0101 0119 0216 0403 0525 0619 0703 0907 1126 1225",
}
MIN_YEAR, MAX_YEAR = min(_HOLIDAYS), max(_HOLIDAYS)
_CLOSED = {
    date(year, int(md[:2]), int(md[2:]))
    for year, holidays in _HOLIDAYS.items()
    for md in holidays.split()
}
# 株式の臨時休場。受渡日は必ずしも休業ではない。
_CLOSED.update({
    *(date(2001, 9, day) for day in range(11, 15)),  # 米同時多発テロ
    date(2004, 6, 11),  # レーガン元大統領追悼
    date(2007, 1, 2),   # フォード元大統領追悼
    date(2012, 10, 29), date(2012, 10, 30),  # ハリケーン・サンディ
    date(2018, 12, 5),  # ブッシュ元大統領追悼
    date(2025, 1, 9),   # カーター元大統領追悼
})


def sessions(start: date, end: date) -> list[date]:
    """両端を含む現地日付の立会日を昇順で返す。個別銘柄の売買停止は考慮しない。"""
    if start > end:
        raise ValueError("開始日は終了日以前にしてください")
    if start.year < MIN_YEAR or end.year > MAX_YEAR:
        raise ValueError(f"Nasdaqカレンダーの対応範囲は{MIN_YEAR}〜{MAX_YEAR}年です")
    days = (start + timedelta(days=i) for i in range((end - start).days + 1))
    return [day for day in days if day.weekday() < 5 and day not in _CLOSED]
