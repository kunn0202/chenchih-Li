#!/usr/bin/env python3
"""抓證交所+櫃買全市場收盤 OHLCV，產出 close_prices.json（14:05 自動更新用）。
另以倉庫 chart/{code}.json 歷史 + 今天棒，依原站 screener.py 相同定義重算
價格類選股條件（RS/近高/均線/扣抵/金叉/量能），放入 screen 欄位。
RS 原定義需 253 根收盤，chart 僅 250 根，最遠一段以現有最舊根近似。"""
import json, urllib.request, datetime, os, sys

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; close-prices-bot/1.0)", "Accept-Encoding": "gzip"}
SOURCES = [
    ("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL",
     "Code", "ClosingPrice", "OpeningPrice", "HighestPrice", "LowestPrice", "TradeVolume"),
    ("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes",
     "SecuritiesCompanyCode", "Close", "Open", "High", "Low", "TradingShares"),
]

def num(v):
    try:
        s = str(v).replace(",", "").strip()
        if s in ("", "--", "-", "除權息", "除息", "除權"):
            return None
        return float(s)
    except Exception:
        return None

def roc_to_iso(d):
    d = str(d).strip()
    if len(d) == 7 and d.isdigit():  # 1151221 -> 2026-12-21
        return f"{int(d[:3]) + 1911:04d}-{d[3:5]}-{d[5:7]}"
    return None

def fetch(url):
    import gzip, time
    last = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=90) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return json.loads(raw.decode("utf-8"))
        except Exception as e:
            last = e
            time.sleep(5 * (attempt + 1))
    raise last


PRICE_FLAGS = ["c1", "c2", "c3", "c4", "d5", "d10", "d24", "d72",
               "over_month", "over_week", "cross"]

def _ma(c, n):
    return sum(c[-n:]) / n if len(c) >= n else None

def compute_price_screen(base, prices, date_iso):
    """依 screener.py 定義重算價格類條件；回傳 {code:{rs,vol20,flags...}}。"""
    import datetime as _dt
    try:
        with open(os.path.join(base, "screener_data.json"), encoding="utf-8") as f:
            codes = [x["stock_id"] for x in json.load(f)["stocks"]]
    except Exception as e:
        print(f"WARN screen: {e}", file=sys.stderr)
        return {}
    close_date = _dt.date.fromisoformat(date_iso)
    out, rs_raw = {}, {}
    for code in codes:
        pr = prices.get(code)
        if not pr:
            continue
        try:
            with open(os.path.join(base, "chart", code + ".json"), encoding="utf-8") as f:
                ch = json.load(f)
        except Exception:
            continue
        d, c, h, v = ch.get("d", []), ch.get("c", []), ch.get("h", []), ch.get("v", [])
        if len(c) < 210:
            continue
        # chart 日期只有 MM-DD，以收盤日往回推年份
        dates, y, prev = [None] * len(d), close_date.year, None
        for i in range(len(d) - 1, -1, -1):
            m, dd = map(int, d[i].split("-"))
            if prev and (m, dd) > prev:
                y -= 1
            dates[i] = _dt.date(y, m, dd); prev = (m, dd)
        c, h, v = list(c), list(h), list(v)
        if dates and dates[-1] < close_date:  # 補今天棒
            dates.append(close_date); c.append(pr["c"]); h.append(pr["h"])
            v.append(round((pr.get("v") or 0) / 1000))
        elif dates and dates[-1] == close_date:  # 同日以交易所收盤為準
            c[-1], h[-1] = pr["c"], pr["h"]
        last = c[-1]
        pm_end = close_date.replace(day=1) - _dt.timedelta(days=1)
        pm = [h[i] for i in range(len(dates)) if dates[i].year == pm_end.year and dates[i].month == pm_end.month]
        mon = close_date - _dt.timedelta(days=close_date.weekday())
        pw = [h[i] for i in range(len(dates)) if mon - _dt.timedelta(days=7) <= dates[i] <= mon - _dt.timedelta(days=3)]
        def ret(n1, n2):
            n2 = min(n2, len(c) - 1)
            a, b = c[-n2 - 1], c[-n1 - 1]
            return (b - a) / a if a > 0 else 0.0
        rs_raw[code] = 0.4 * ret(0, 63) + 0.2 * ret(63, 126) + 0.2 * ret(126, 189) + 0.2 * ret(189, 252)
        out[code] = {
            "c2": bool(pm and last >= max(pm) * 0.95),
            "over_month": bool(pm and last > max(pm)),
            "over_week": bool(pw and last > max(pw)),
            "c3": bool(_ma(c, 5) > _ma(c, 10) > _ma(c, 24)),
            "c4": bool(_ma(c, 24) > _ma(c, 72) > _ma(c, 200)),
            "d5": bool(last > c[-5]), "d10": bool(last > c[-10]),
            "d24": bool(last > c[-24]), "d72": bool(last > c[-72]),
            "cross": bool(sum(c[-6:-1]) / 5 <= sum(c[-25:-1]) / 24 and _ma(c, 5) > _ma(c, 24)),
            "vol20": round(sum(v[-20:]) / 20, 1) if len(v) >= 20 else 0,
        }
    ranked = sorted(rs_raw, key=lambda k: rs_raw[k])
    for i, code in enumerate(ranked):  # 百分位排名，同原站 rank(pct=True)*100
        rs = round((i + 1) / len(ranked) * 100, 1)
        out[code]["rs"] = rs
        out[code]["c1"] = rs > 90
    return out

def main():
    prices, date = {}, None
    for url, code_k, close_k, open_k, high_k, low_k, vol_k in SOURCES:
        try:
            rows = fetch(url)
        except Exception as e:
            print(f"WARN {url}: {e}", file=sys.stderr)
            continue
        for row in rows:
            code = str(row.get(code_k, "")).strip()
            close = num(row.get(close_k))
            if not code or close is None or close <= 0:
                continue
            d = roc_to_iso(row.get("Date"))
            if d and (date is None or d > date):
                date = d
            prices[code] = {
                "o": num(row.get(open_k)) or close,
                "h": num(row.get(high_k)) or close,
                "l": num(row.get(low_k)) or close,
                "c": close,
                "v": int(num(row.get(vol_k)) or 0),
            }
    if not prices or not date:
        print("ERROR: no prices fetched", file=sys.stderr)
        sys.exit(1)
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    screen = compute_price_screen(base, prices, date)
    out = {
        "date": date,
        "screen": screen,
        "updated": datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M"),
        "count": len(prices),
        "prices": prices,
    }
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "close_prices.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    print(f"close_prices.json date={date} count={len(prices)}")

if __name__ == "__main__":
    main()
