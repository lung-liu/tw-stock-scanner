"""台股波段掃描（持有 1-10 個交易日）：均線多頭 + 放量突破。"""
import math
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

TW = timezone(timedelta(hours=8))
UA = {"User-Agent": "Mozilla/5.0"}

BUDGET = 200_000
MAX_LOSS = 2_000
FEE, TAX = 0.001425, 0.003
MIN_STOP, MAX_STOP = 0.03, 0.08
MAX_5D_GAIN = 15.0
MIN_VALUE = 300_000_000
MIN_VOL_RATIO = 1.3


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
        try:
            codes = codes_in(twse) | codes_in(tpex)
        except Exception:
            codes = set()
        for code in codes:
            result[code] = label
    return result


def history(code, market, day):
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
    entry = up(s["high"] + tick(s["high"]) / 2)
    low5 = min(b[1] for b in bars[-5:])
    stop = down(min(max(low5 - tick(low5), entry * (1 - MAX_STOP)), entry * (1 - MIN_STOP)))
    risk = entry - stop
    per_share = risk + entry * FEE + stop * (FEE + TAX)
    shares = min(int(BUDGET // entry), int((MAX_LOSS - 40) // per_share))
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
            yield s


def check(s, bars):
    if len(bars) < 65:
        return "資料不足"
    closes = [b[2] for b in bars]

    def ma(n, end=None):
        return sum(closes[:end][-n:]) / n

    s["ma10"], s["ma20"], s["ma60"] = ma(10), ma(20), ma(60)
    if not (s["close"] > s["ma20"] > s["ma60"] and s["ma20"] > ma(20, -5)):
        return "均線非多頭"
    s["vol_ratio"] = bars[-1][3] / (sum(b[3] for b in bars[-21:-1]) / 20)
    if s["vol_ratio"] < MIN_VOL_RATIO:
        return "量能不足"
    if s["close"] < max(b[0] for b in bars[-21:-1]) * 0.98:
        return "未接近20日突破"
    s["gain5"] = (s["close"] / closes[-6] - 1) * 100
    if s["gain5"] > MAX_5D_GAIN:
        return "5日漲幅過大"
    s["plan"] = p = plan(s, bars)
    if p["shares"] < 1:
        return "風險超過上限"
    s["high60"] = max(b[0] for b in bars[-60:])
    if p["entry"] < s["high60"] < p["t1"]:
        return "上方壓力太近"
    return None


def main():
    rows = list({r["code"]: r for r in quotes()}.values())
    roc = max(r["date"] for r in rows)
    day = date(int(roc[:-4]) + 1911, int(roc[-4:-2]), int(roc[-2:]))
    bad = flagged(day)
    ok, skip = [], {}
    for s in candidates([r for r in rows if r["date"] == roc]):
        try:
            if s["code"] in bad:
                reason = bad[s["code"]]
            else:
                reason = check(s, history(s["code"], s["market"], day))
        except Exception as e:
            reason = f"抓不到歷史資料 ({type(e).__name__})"
        if reason:
            skip.setdefault(reason, []).append(f"{s['code']} {s['name']}")
        else:
            ok.append(s)
    ok.sort(key=lambda x: -x["vol_ratio"])

    today = datetime.now(TW).strftime("%Y-%m-%d")
    lines = [f"# 台股波段掃描 {today}", "", f"資料日期：{day}（持有 1-10 個交易日）", ""]
    if not ok:
        lines += ["## 沒有符合的股票，空手", ""]
    for s in ok[:5]:
        p = s["plan"]
        shares = p["shares"]
        size = f"{shares // 1000} 張" if shares >= 1000 else f"{shares} 股（零股）"
        pressure = f"60日高 {s['high60']:g}" if s["high60"] > p["entry"] else "已過60日高"
        lines += [f"## {s['code']} {s['name']}（{s['market']}）",
                  f"- 收盤 {s['close']:g}（{s['pct']:+.1f}%），量比 {s['vol_ratio']:.1f} 倍，5日 {s['gain5']:+.0f}%",
                  f"- 均線：10日 {s['ma10']:.2f}／20日 {s['ma20']:.2f}／60日 {s['ma60']:.2f}",
                  f"- 買入：{p['entry']:g} 以上且尾盤守住；高於 {p['limit']:g} 不追",
                  f"- 數量：{size}，約 {shares * p['entry']:,.0f} 元",
                  f"- 停損：收盤跌破 {p['stop']:g}（約虧 {p['loss']:.0f} 元，含費稅）",
                  f"- 目標：{p['t1']:g} 賣一半／{p['t2']:g} 全出",
                  f"- 壓力：{pressure}", ""]
    if skip:
        lines += ["## 排除統計", ""]
        for reason, names in skip.items():
            shown = "、".join(names[:5]) + ("…" if len(names) > 5 else "")
            lines.append(f"- {reason}（{len(names)}）：{shown}")
        lines.append("")
    lines += ["持股規則：到第一目標後停損上移到成本；5 個交易日沒有進展就出場；最長 10 天。",
              "僅為條件單參考，非買賣建議。隔夜跳空時實際虧損可能超過估計。"]

    out = Path("reports")
    out.mkdir(exist_ok=True)
    (out / f"{today}.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
