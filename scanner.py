"""台股收盤掃描：排除注意股/處置股/短線暴漲，算出隔日突破條件單。"""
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
COST_RATE = 0.001425 * 2 + 0.0015   # 手續費(無折扣) + 當沖稅
MIN_STOP = 0.007             # 停損距離至少 0.7%，太窄容易被洗掉
MAX_5D_GAIN = 15.0           # 5 日漲幅超過就排除
MIN_VALUE = 300_000_000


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
    """資料日之前的日K (收盤, 最高)。"""
    suffix = "TW" if market == "上市" else "TWO"
    res = get(f"https://query1.finance.yahoo.com/v8/finance/chart/{code}.{suffix}"
              "?range=3mo&interval=1d")["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    return [(c, h) for t, c, h in zip(res["timestamp"], q["close"], q["high"])
            if c and h and datetime.fromtimestamp(t, TW).date() < day]


def tick(p):
    for limit, size in [(10, .01), (50, .05), (100, .1), (500, .5), (1000, 1)]:
        if p < limit:
            return size
    return 5


def up(p):
    """無條件進位到合法價位。"""
    t = tick(p)
    return round(math.ceil(p / t - 1e-6) * t, 2)


def plan(s):
    entry = up(s["high"] + tick(s["high"]) / 2)      # 突破昨高一檔
    t = tick(entry - 0.001)
    stop = round(entry - math.ceil(entry * MIN_STOP / t - 1e-6) * t, 2)
    risk = entry - stop
    per_lot = risk * 1000 + entry * 1000 * COST_RATE
    lots = min(int(BUDGET // (entry * 1000)), int(MAX_LOSS // per_lot))
    return dict(entry=entry, stop=stop, lots=lots, loss=lots * per_lot,
                t1=up(entry + 2 * risk), t2=up(entry + 4 * risk), limit=up(entry * 1.01))


def candidates(rows):
    for s in rows:
        prev = s["close"] - s["change"]
        if prev <= 0 or s["high"] <= s["low"]:
            continue
        s["pct"] = s["change"] / prev * 100
        if (10 <= s["close"] <= 200 and s["value"] >= MIN_VALUE and 2 <= s["pct"] <= 7
                and (s["high"] - s["low"]) / prev >= 0.03
                and (s["close"] - s["low"]) / (s["high"] - s["low"]) >= 0.7
                and s["close"] > s["open"]):
            yield s


def main():
    rows = quotes()
    roc = max(r["date"] for r in rows)
    day = date(int(roc[:-4]) + 1911, int(roc[-4:-2]), int(roc[-2:]))
    stale = {r["market"] for r in rows if r["date"] != roc}
    bad = flagged(day)
    ok, skip = [], []
    for s in sorted(candidates(rows), key=lambda x: -x["value"]):
        label = f"{s['code']} {s['name']}"
        if s["market"] in stale:
            skip.append(f"{label}：資料不是最新")
            continue
        if s["code"] in bad:
            skip.append(f"{label}：{bad[s['code']]}")
            continue
        try:
            past = history(s["code"], s["market"], day)
            gain5 = (s["close"] / past[-5][0] - 1) * 100
            s["high20"] = max([h for _, h in past[-19:]] + [s["high"]])
        except Exception as e:
            skip.append(f"{label}：抓不到歷史資料 ({type(e).__name__})")
            continue
        s["gain5"], s["plan"] = gain5, plan(s)
        if gain5 > MAX_5D_GAIN:
            skip.append(f"{label}：5日已漲 {gain5:.0f}%")
        elif s["plan"]["lots"] < 1:
            skip.append(f"{label}：一張的風險超過 {MAX_LOSS} 元")
        else:
            ok.append(s)

    today = datetime.now(TW).strftime("%Y-%m-%d")
    lines = [f"# 台股掃描 {today}", "", f"資料日期：{day}（用於下一個交易日）", ""]
    if not ok:
        lines += ["## 沒有符合的股票，空手", ""]
    for s in ok[:3]:
        p = s["plan"]
        gap = s["high20"] - p["entry"]
        pressure = (f"20日高 {s['high20']:g}" + ("（空間不足，保守看）" if gap < p["t1"] - p["entry"] else "")
                    if gap > 0 else "已過20日高")
        lines += [f"## {s['code']} {s['name']}（{s['market']}）",
                  f"- 昨收 {s['close']:g}（{s['pct']:+.1f}%），昨高 {s['high']:g}，昨低 {s['low']:g}",
                  f"- 買入：放量突破並站穩，{p['entry']:g}；高於 {p['limit']:g} 不追",
                  f"- 張數：{p['lots']}",
                  f"- 停損：{p['stop']:g}（約虧 {p['loss']:.0f} 元，含費稅）",
                  f"- 目標：{p['t1']:g} ／ {p['t2']:g}",
                  f"- 壓力：{pressure}", ""]
    if skip:
        lines += ["## 排除", ""] + [f"- {x}" for x in skip] + [""]
    lines += ["9:15 前不買、11:00 後不開新倉、13:00 前平倉、停損一次就收手。",
              "僅為條件單參考，非買賣建議。下單前在券商 App 確認可現股當沖。"]

    out = Path("reports")
    out.mkdir(exist_ok=True)
    (out / f"{today}.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
