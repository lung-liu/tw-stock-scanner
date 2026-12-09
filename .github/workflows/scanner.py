#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import json
from datetime import datetime, timezone, timedelta
from pathlib import Path

import pandas as pd
import requests

TWSE_URL = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
TPEX_URL = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes"
OUT = Path("reports")
OUT.mkdir(exist_ok=True)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; TWStockScanner/1.0)"
}


def get_json(url):
    response = requests.get(url, headers=HEADERS, timeout=30)
    response.raise_for_status()
    return response.json()


def clean_number(value):
    if value in (None, "", "-", "－", "N/A"):
        return None

    text = str(value).replace(",", "").strip()

    try:
        return float(text)
    except ValueError:
        return None


def parse_twse(rows):
    result = {}

    for row in rows:
        code = str(row.get("Code", "")).strip()
        close = clean_number(row.get("ClosingPrice"))

        if not code or close is None or close <= 0:
            continue

        result[code] = {
            "code": code,
            "name": str(row.get("Name", code)),
            "market": "上市",
            "date": str(row.get("Date", "")),
            "open": clean_number(row.get("OpeningPrice")),
            "high": clean_number(row.get("HighestPrice")),
            "low": clean_number(row.get("LowestPrice")),
            "close": close,
            "volume": clean_number(row.get("TradeVolume")),
            "trade_value": clean_number(row.get("TradeValue")),
        }

    return result


def parse_tpex(rows):
    result = {}

    for row in rows:
        code = str(row.get("SecuritiesCompanyCode", "")).strip()
        close = clean_number(row.get("Close"))

        if not code or close is None or close <= 0:
            continue

        result[code] = {
            "code": code,
            "name": str(row.get("CompanyName", code)),
            "market": "上櫃",
            "date": str(row.get("Date", "")),
            "open": clean_number(row.get("Open")),
            "high": clean_number(row.get("High")),
            "low": clean_number(row.get("Low")),
            "close": close,
            "volume": clean_number(row.get("TradingShares")),
            "trade_value": clean_number(row.get("TransactionAmount")),
        }

    return result


def main():
    errors = []

    try:
        twse_rows = get_json(TWSE_URL)
    except Exception as error:
        twse_rows = []
        errors.append(f"TWSE: {error}")

    try:
        tpex_rows = get_json(TPEX_URL)
    except Exception as error:
        tpex_rows = []
        errors.append(f"TPEx: {error}")

    stocks = parse_twse(twse_rows)
    stocks.update(parse_tpex(tpex_rows))

    if not stocks:
        raise RuntimeError("沒有取得任何股票資料，請檢查 TWSE 或 TPEx API。")

    df = pd.DataFrame(list(stocks.values()))

    df["price_ok"] = df["close"].between(10, 200)
    df["liquidity_ok"] = df["trade_value"].fillna(0) >= 300000000

    candidates = df[
        df["price_ok"] & df["liquidity_ok"]
    ].copy()

    candidates = candidates.sort_values(
        by=["trade_value", "close"],
        ascending=[False, False],
    )

    candidates_file = OUT / "candidates.csv"
    candidates.to_csv(candidates_file, index=False, encoding="utf-8-sig")

    taipei_time = datetime.now(timezone(timedelta(hours=8)))
    run_time = taipei_time.isoformat()

    lines = [
        "# 台股每日掃描報告",
        "",
        f"- 執行時間：{run_time}",
        f"- 上市資料筆數：{len(twse_rows)}",
        f"- 上櫃資料筆數：{len(tpex_rows)}",
        f"- 成功取得收盤資料：{len(df)}",
        f"- 基本條件候選：{len(candidates)}",
        "",
        "## 篩選條件",
        "",
        "- 收盤價介於 10 至 200 元",
        "- 當日成交金額至少 3 億元",
        "",
        "## 前 20 檔候選",
        "",
    ]

    for row in candidates.head(20).to_dict("records"):
        lines.append(
            f"- **{row['code']} {row['name']}**（{row['market']}）："
            f"收盤 {row['close']} 元，成交金額 {row['trade_value']} 元"
        )

    if errors:
        lines.extend(["", "## API 錯誤", ""])
        lines.extend([f"- {error}" for error in errors])

    lines.extend(
        [
            "",
            "## 重要說明",
            "",
            "- 本報告只是初步資料篩選，不是投資建議。",
            "- 正式交易前應確認公司基本面、流動性、停牌、處置與交易成本。",
        ]
    )

    report_file = OUT / "latest_report.md"
    report_file.write_text("\n".join(lines), encoding="utf-8")

    print(f"完成：取得 {len(df)} 檔，候選 {len(candidates)} 檔。")


if __name__ == "__main__":
    main()
