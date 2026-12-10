"""台股每日掃描：收盤後挑出隔日現股當沖（做多）觀察名單。"""
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests

TWSE = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
TPEX = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes"

# 篩選條件（可自行調整）
PRICE_MIN, PRICE_MAX = 10, 200
MIN_VALUE = 300_000_000        # 成交金額至少 3 億
CHG_MIN, CHG_MAX = 2.0, 7.0    # 漲幅 %，太高不追
MIN_AMPLITUDE = 3.0            # 當日振幅 %
MIN_CLOSE_POS = 0.7            # 收盤位置（1 = 收在最高）

# 來源欄位 -> 統一欄位
TWSE_COLS = {"Date": "date", "Code": "code", "Name": "name", "OpeningPrice": "open",
             "HighestPrice": "high", "LowestPrice": "low", "ClosingPrice": "close",
             "Change": "change", "TradeValue": "value"}
TPEX_COLS = {"Date": "date", "SecuritiesCompanyCode": "code", "CompanyName": "name",
             "Open": "open", "High": "high", "Low": "low", "Close": "close",
             "Change": "change", "TransactionAmount": "value"}


def fetch(url, cols, market):
    r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=60)
    r.raise_for_status()
    df = pd.DataFrame(r.json())
    missing = set(cols) - set(df.columns)
    if missing:
        raise RuntimeError(f"{market} 欄位改變，缺少 {missing}，實際欄位：{list(df.columns)}")
    df = df[list(cols)].rename(columns=cols)
    df["market"] = market
    return df


def screen(df):
    # 只留 4 碼普通股（排除 ETF、權證）
    df = df[df["code"].astype(str).map(lambda c: bool(re.fullmatch(r"[1-9]\d{3}", c)))].copy()
    for col in ["open", "high", "low", "close", "change", "value"]:
        text = df[col].astype(str).str.replace(",", "").str.strip()
        df[col] = pd.to_numeric(text, errors="coerce")
    df = df.dropna(subset=["open", "high", "low", "close", "change", "value"])
    df = df[df["high"] > df["low"]].copy()

    prev = df["close"] - df["change"]
    df["chg_pct"] = df["change"] / prev * 100
    df["amp_pct"] = (df["high"] - df["low"]) / prev * 100
    df["pos"] = (df["close"] - df["low"]) / (df["high"] - df["low"])

    hit = df[df["close"].between(PRICE_MIN, PRICE_MAX)
             & (df["value"] >= MIN_VALUE)
             & df["chg_pct"].between(CHG_MIN, CHG_MAX)
             & (df["amp_pct"] >= MIN_AMPLITUDE)
             & (df["pos"] >= MIN_CLOSE_POS)
             & (df["close"] > df["open"])]
    return hit.sort_values("value", ascending=False).head(10)


def main():
    data = pd.concat([fetch(TWSE, TWSE_COLS, "上市"), fetch(TPEX, TPEX_COLS, "上櫃")])
    picks = screen(data)

    today = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    dates = data.groupby("market")["date"].max().to_dict()
    lines = [f"# 台股掃描 {today}", "", f"資料日期（民國）：{dates}", ""]
    if picks.empty:
        lines.append("今天沒有符合條件的股票，空手。")
    else:
        lines += ["| 代號 | 名稱 | 市場 | 收盤 | 漲幅% | 成交值(億) | 昨高(突破參考) |",
                  "|---|---|---|---|---|---|---|"]
        for s in picks.itertuples():
            lines.append(f"| {s.code} | {s.name} | {s.market} | {s.close:g} | "
                         f"{s.chg_pct:.1f} | {s.value / 1e8:.1f} | {s.high:g} |")
    lines += ["", "僅為觀察名單，非買賣建議。下單前確認可否現股當沖、是否為處置股；不追高、不攤平。"]

    out = Path("reports")
    out.mkdir(exist_ok=True)
    (out / f"{today}.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
