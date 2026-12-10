"""台股波段掃描（持有 1-10 個交易日）：均線多頭 + 放量突破。"""
import math
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

TW = timezone(timedelta(hours=8))
UA = {"User-Agent": "Mozilla/5.0"}

# 可調整的條件
BUDGET = 200_000             # 每筆最多投入
MAX_LOSS = 2_000             # 每筆最大虧損（含費稅）
FEE, TAX = 0.001425, 0.003   # 手續費(無折扣)、波段證交稅
MIN_STOP, MAX_STOP = 0.03, 0.08   # 停損距離 3%~8%
MAX_5D_GAIN = 15.0           # 5 日漲幅超過就排除
MIN_VALUE = 300_000_000      # 成交值至少 3 億
MIN_VOL_RATIO = 1.3          # 當日量 / 前20日均量


def get(url):
    r = requests.get(url, headers=UA, timeout=60)
    r.raise_for_status()
    return r.json()


def num(x):
    try:
        return float(str(x).replace(",", "").strip())
    except ValueError:
        return None


def quotes():
    sources = [
        ("上市", "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL",
         "Code Name OpeningPrice HighestPrice LowestPrice ClosingPrice Change TradeValue"),
        ("上櫃", "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes",
         "SecuritiesCompanyCode CompanyName Open High Low Close Change TransactionAmount"),
    ]
    out = []
    for market, url, fields in sources:
        keys = fields.split()
        for row in get(url):
            code, name = str(row[keys[0]]), row[keys[1]]
            o, h, l, c, chg, val = (num(row[k]) for k in keys[2:])
            if not re.fullmatch(r"[1-9]\d{3}", code) or None in (o, h, l, c, chg, val):
                continue
            out.append(dict(market=market, code=code, name=name, date=str(row["Date"]),
                            open=o, high=h, low=l, close=c, change=chg, value=val))
    return out


def codes_in(url):
    """抓公告表格裡出現的股票代號。"""
    found, tables = set(), []

    def walk(x):
        if isinstance(x, dict):
            if isinstance(x.get("data"), list):
                tables.append(x["data"])
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    walk(get(url))
    if not tables:
        raise RuntimeError(f"公告格式改變：{url}")
    for rows in tables:
        for row in rows:
            for cell in (row if isinstance(row, list) else row.values()):
                text = re.sub(r"<[^>]*>", "", str(cell)).strip()
                if re.fullmatch(r"[1-9]\d{3}", text):
                    found.add(text)
    return found


def flagged(day):
    result = {}
    for label, days, kind in [("注意股", 4, ("notice", "attention")),
                              ("處置股", 30, ("punish", "disposal"))]:
        start = day - timedelta(days=days)
        twse = (f"https://www.twse.com.tw/rwd/zh/announcement/{kind[0]}?response=json"
                f"&startDate={start:%Y%m%d}&endDate={day:%Y%m%d}")
        tpex = (f"https://www.tpex.org.tw/www/zh-tw/bulletin/{kind[1]}?response=json"
                f"&startDate={start:%Y/%m/%d}&endDate={day:%Y/%m/%d}")
        for code in codes_in(twse) | codes_in(tpex):
            result[code] = label
    return result


def history(code, market, day):
    """到資料日為止的日K (最高, 最低, 收盤, 成交量)。"""
    suffix = "TW" if market == "上市" else "TWO"
    res = get(f"https://query1.finance.yahoo.com/v8/finance/chart/{code}.{suffix}"
              "?range=6mo&interval=1d")["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    bars = {}
    for t, h, l, c, v in zip(res["timestamp"], q["high"], q["low"], q["close"], q["volume"]):
        d = datetime.fromtimestamp(t, TW).date()
        if h and l and c and v and d <= day:
            bars[d] = (h, l, c, v)
    if day not in bars:
        raise ValueError("歷史資料未更新")
    return [bars[d] for d in sorted(bars)]


def tick(p):
    for limit, size in [(10, .01), (50, .05), (100, .1), (500, .5), (1000, 1)]:
        if p < limit:
            return size
    return 5


def up(p):
    t = tick(p)
    return round(math.ceil(p / t - 1e-6) * t, 2)


def down(p):
    t = tick(p - 0.001)
    return round(math.floor(p / t + 1e-6) * t, 2)


def plan(s, bars):
    entry = up(s["high"] + tick(s["high"]) / 2)          # 突破資料日高點
    low5 = min(b[1] for b in bars[-5:])
    stop = down(min(max(low5 - tick(low5), entry * (1 - MAX_STOP)), entry * (1 - MIN_STOP)))
    risk = entry - stop
    per_share = risk + entry * FEE + stop * (FEE + TAX)
    shares = min(int(BUDGET // entry), int((MAX_LOSS - 40) // per_share))  # 預留低消
    if shares >= 1000:
        shares = shares // 1000 * 1000
    return dict(entry=entry, stop=stop, shares=shares, loss=shares * per_share,
                t1=up(entry + 2 * risk), t2=up(entry + 3 * risk), limit=down(entry * 1.02))


def candidates(rows):
    for s in rows:
        prev = s["close"] - s["change"]
        if prev <= 0 or s["high"] <= s["low"]:
            continue
        s["pct"] = s["change"] / prev * 100
        if (10 <= s["close"] <= 200 and s["value"] >= MIN_VALUE and 1 <= s["pct"] <= 7
                and (s["close"] - s["low"]) / (s["high"] - s["low"]) >= 0.6):
  
