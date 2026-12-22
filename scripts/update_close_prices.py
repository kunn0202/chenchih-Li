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

def fetch(url, timeout=90, attempts=3):
    import gzip, time
    last = None
    for attempt in range(attempts):
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as r:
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


def taipei_today():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).date()

def fetch_twse_mi_index(today):
    """證交所 MI_INDEX 每日收盤行情（14:05 已有當日，openapi 更新太晚）。"""
    url = ("https://www.twse.com.tw/exchangeReport/MI_INDEX?response=json&date="
           + today.strftime("%Y%m%d") + "&type=ALLBUT0999")
    j = fetch(url)
    if str(j.get("date")) != today.strftime("%Y%m%d"):
        raise ValueError(f"MI_INDEX date={j.get('date')} != {today}")
    for tb in j.get("tables", []):
        if "每日收盤行情" in (tb.get("title") or "") and tb.get("data"):
            idx = {f: i for i, f in enumerate(tb["fields"])}
            out = {}
            for r in tb["data"]:
                code = str(r[idx["證券代號"]]).strip()
                close = num(r[idx["收盤價"]])
                if not code or not close or close <= 0:
                    continue
                out[code] = {"o": num(r[idx["開盤價"]]) or close,
                             "h": num(r[idx["最高價"]]) or close,
                             "l": num(r[idx["最低價"]]) or close,
                             "c": close,
                             "v": int(num(r[idx["成交股數"]]) or 0)}
            if out:
                return out
    raise ValueError("MI_INDEX no 每日收盤行情 table")

def fetch_tpex_daily(today):
    """櫃買網站上櫃股票每日收盤行情（openapi 曾回 525）。"""
    roc = f"{today.year - 1911}/{today.month:02d}/{today.day:02d}"
    url = ("https://www.tpex.org.tw/web/stock/aftertrading/otc_quotes_no1430/"
           f"stk_wn1430_result.php?l=zh-tw&d={roc}&se=EW")
    j = fetch(url)
    tb = (j.get("tables") or [{}])[0]
    if tb.get("date") != roc:
        raise ValueError(f"TPEX date={tb.get('date')} != {roc}")
    idx = {f.strip(): i for i, f in enumerate(tb["fields"])}
    out = {}
    for r in tb.get("data", []):
        code = str(r[idx["代號"]]).strip()
        close = num(r[idx["收盤"]])
        if not code or not close or close <= 0:
            continue
        out[code] = {"o": num(r[idx["開盤"]]) or close,
                     "h": num(r[idx["最高"]]) or close,
                     "l": num(r[idx["最低"]]) or close,
                     "c": close,
                     "v": int(num(r[idx["成交股數"]]) or 0)}
    if not out:
        raise ValueError("TPEX empty")
    return out

def fetch_index(today, data_id):
    """加權/櫃買指數當日 OHLC（FinMind，驗證日期=今天）。"""
    url = ("https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockPrice"
           f"&data_id={data_id}&start_date={today.isoformat()}&end_date={today.isoformat()}")
    rows = fetch(url).get("data") or []
    for r in rows:
        if r.get("date") == today.isoformat() and num(r.get("close")):
            c = num(r["close"])
            return {"o": num(r.get("open")) or c, "h": num(r.get("max")) or c,
                    "l": num(r.get("min")) or c, "c": c,
                    "v": int(num(r.get("Trading_Volume")) or 0)}
    raise ValueError(f"FinMind {data_id} no {today} bar")

def fetch_after_hours(today):
    """盤後定價（電子盤）：上市證交所網站 BFT41U（回傳含日期，驗證=今天；
    openapi 版更新太晚、無日期不用。BFIAUU 是鉅額交易，不是盤後定價）。
    上櫃櫃買 openapi tpex_off_market，只收 Date=今天的列（更新較晚，
    還沒更新就略過上櫃，不拿昨天資料充數）。只收有成交（量>0）的檔，
    volume 單位為張。不覆蓋一般收盤價/K棒。"""
    out = {}
    url = ("https://www.twse.com.tw/exchangeReport/BFT41U?response=json&date="
           + today.strftime("%Y%m%d") + "&selectType=ALL")
    j = fetch(url)
    if str(j.get("date")) != today.strftime("%Y%m%d"):
        raise ValueError(f"BFT41U date={j.get('date')} != {today}")
    idx = {f: i for i, f in enumerate(j.get("fields", []))}
    for r in j.get("data", []):
        code = str(r[idx["證券代號"]]).strip()
        price, vol = num(r[idx["成交價"]]), num(r[idx["成交數量"]])
        if code and price and price > 0 and vol and vol > 0:
            out[code] = {"price": price, "volume": int(vol)}
    print(f"after-hours TWSE ok {len(out)}", file=sys.stderr)
    try:
        roc = f"{today.year - 1911}{today.month:02d}{today.day:02d}"
        rows = fetch("https://www.tpex.org.tw/openapi/v1/tpex_off_market", timeout=30, attempts=2)
        n = 0
        for r in rows:
            if str(r.get("Date")) != roc:
                continue
            code = str(r.get("SecuritiesCompanyCode", "")).strip()
            price, vol = num(r.get("Close")), num(r.get("TradeVolume"))
            if code and price and price > 0 and vol and vol > 0 and code not in out:
                out[code] = {"price": price, "volume": int(vol)}; n += 1
        print(f"after-hours TPEX ok {n} (date={roc})", file=sys.stderr)
    except Exception as e:
        print(f"WARN after-hours TPEX: {e}", file=sys.stderr)
    return out

def fetch_openapi_fallback():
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
            prices[code] = {"o": num(row.get(open_k)) or close,
                            "h": num(row.get(high_k)) or close,
                            "l": num(row.get(low_k)) or close,
                            "c": close,
                            "v": int(num(row.get(vol_k)) or 0)}
    return prices, date

def main():
    today = taipei_today()
    prices, date = {}, None
    try:
        prices.update(fetch_twse_mi_index(today))
        date = today.isoformat()
        print(f"TWSE MI_INDEX ok {date}", file=sys.stderr)
    except Exception as e:
        print(f"WARN MI_INDEX: {e}", file=sys.stderr)
    try:
        prices.update(fetch_tpex_daily(today))
        date = today.isoformat()
        print(f"TPEX daily ok {date}", file=sys.stderr)
    except Exception as e:
        print(f"WARN TPEX daily: {e}", file=sys.stderr)
    if date != today.isoformat() or len(prices) < 1500:
        fb, fb_date = fetch_openapi_fallback()
        if fb and (date is None or (fb_date and fb_date >= date)):
            for k, v in fb.items():
                prices.setdefault(k, v)
            date = max([d for d in (date, fb_date) if d], default=None)
    # 指數 K 棒同步：TWII=加權、TWOII=櫃買（app 市場頁代號）
    base0 = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    prev = {}
    try:
        with open(os.path.join(base0, "close_prices.json"), encoding="utf-8") as f:
            pj = json.load(f)
        if pj.get("date") == date:
            prev = pj.get("prices", {})
    except Exception:
        pass
    for code, did in (("TWII", "TAIEX"), ("TWOII", "TPEx")):
        try:
            prices[code] = fetch_index(today, did)
            print(f"index {code} ok c={prices[code]['c']}", file=sys.stderr)
        except Exception as e:
            print(f"WARN index {code}: {e}", file=sys.stderr)
            if code in prev:  # 同日舊檔有指數棒就保留，不因來源暫時被擋而遺失
                prices[code] = prev[code]
                print(f"index {code} kept previous c={prev[code]['c']}", file=sys.stderr)
    if not prices or not date:
        print("ERROR: no prices fetched", file=sys.stderr)
        sys.exit(1)
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    screen = compute_price_screen(base, prices, date)
    after_hours = {}
    if date == today.isoformat():  # 電子盤只在收盤日=今天時抓，避免日期錯位
        try:
            after_hours = fetch_after_hours(today)
        except Exception as e:
            print(f"WARN after-hours: {e}", file=sys.stderr)
    out = {
        "date": date,
        "screen": screen,
        "after_hours": after_hours,
        "after_hours_date": date if after_hours else None,
        "updated": datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M"),
        "count": len(prices),
        "prices": prices,
    }
    path = os.path.join(base, "close_prices.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    print(f"close_prices.json date={date} count={len(prices)} after_hours={len(after_hours)}")

if __name__ == "__main__":
    main()
