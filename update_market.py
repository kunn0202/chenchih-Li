"""
update_market.py
大盤資料：加權指數、櫃買指數 的 K 線、成交金額，以及三大法人（外資、投信、自營商）買賣超金額

輸出：
  market/taiex.csv、market/tpex.csv   累積的原始資料（增量更新用）
  market/taiex.json、market/tpex.json 給網頁畫圖用
金額單位：億元

K 線從 K_START 開始、法人補最近 INST_DAYS 天；之後每天只補缺的日期
"""
import os, ssl, json, time
from datetime import datetime, date, timedelta

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.ssl_ import create_urllib3_context

K_START = "2016-01-01"   # K 線從哪一天開始（既有資料不足會自動往前補）
INST_DAYS = 185          # 三大法人只補最近幾天（約 6 個月），避免第一次跑太久
SLEEP = 3                # 每次連線間隔秒數，避免被交易所封鎖

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(BASE_DIR, "market")
STOCK_DIR = os.path.join(BASE_DIR, "stock_data")
UA = {"User-Agent": "Mozilla/5.0"}
COLS = ["date", "open", "high", "low", "close", "amt", "fi", "it", "dl"]


class LaxAdapter(HTTPAdapter):
    def init_poolmanager(self, *a, **kw):
        ctx = create_urllib3_context()
        ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT
        kw["ssl_context"] = ctx
        return super().init_poolmanager(*a, **kw)


SESSION = requests.Session()
SESSION.mount("https://", LaxAdapter())


# ---------- 工具 ----------
def get_json(url, tries=3):
    for att in range(tries):
        try:
            r = SESSION.get(url, headers=UA, timeout=30)
            if r.status_code != 200:
                print(f"    HTTP {r.status_code}：{url}")
                return None
            return r.json()
        except Exception as e:
            if tries > 1:
                print(f"    重試 {att + 1}/{tries}：{type(e).__name__}")
                time.sleep(5)
    return None


def num(v):
    try:
        s = str(v).replace(",", "").replace("+", "").strip()
        if s in ("", "-", "--", "X"):
            return None
        return float(s)
    except Exception:
        return None


def parse_date(s):
    """支援 115/11/02、2026/11/02、2026-11-02、20261102"""
    s = str(s).strip().replace("-", "/")
    if "/" in s:
        y, m, d = [int(x) for x in s.split("/")[:3]]
    elif len(s) == 8 and s.isdigit():
        y, m, d = int(s[:4]), int(s[4:6]), int(s[6:])
    elif len(s) == 7 and s.isdigit():
        y, m, d = int(s[:3]), int(s[3:5]), int(s[5:])
    else:
        return None
    if y < 1911:
        y += 1911
    try:
        return date(y, m, d).isoformat()
    except ValueError:
        return None


def tables_of(j):
    """把證交所 / 櫃買中心各種 JSON 格式統一成 [(fields, rows), ...]"""
    if not j:
        return []
    out = []
    for t in j.get("tables") or []:
        if t.get("fields") and t.get("data"):
            out.append((t["fields"], t["data"]))
    if j.get("fields") and j.get("data"):
        out.append((j["fields"], j["data"]))
    if j.get("aaData"):
        out.append(([], j["aaData"]))
    return out


def find_col(fields, *keys):
    for i, f in enumerate(fields):
        if any(k in str(f) for k in keys):
            return i
    return None


def month_range(start, end):
    """start、end 為 date，回傳兩者之間每個月的 1 號"""
    out, y, m = [], start.year, start.month
    while (y, m) <= (end.year, end.month):
        out.append(date(y, m, 1))
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


def month_starts(n):
    today = date.today().replace(day=1)
    out = []
    y, m = today.year, today.month
    for _ in range(n):
        out.append(date(y, m, 1))
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return sorted(out)


# ---------- 指數 K 線 ----------
def ohlc_from(j, label):
    out = {}
    for fields, rows in tables_of(j):
        iD = find_col(fields, "日期")
        iO = find_col(fields, "開盤", "開市")
        iH = find_col(fields, "最高")
        iL = find_col(fields, "最低")
        iC = find_col(fields, "收盤", "收市")
        if None in (iD, iO, iH, iL, iC):
            continue
        for r in rows:
            d = parse_date(r[iD])
            o, h, l, c = num(r[iO]), num(r[iH]), num(r[iL]), num(r[iC])
            if d and None not in (o, h, l, c):
                out[d] = {"open": o, "high": h, "low": l, "close": c}
    if not out and label:
        print(f"    ⚠ {label} 解析不到 K 線欄位")
    return out


def twse_ohlc(m):
    j = get_json("https://www.twse.com.tw/rwd/zh/TAIEX/MI_5MINS_HIST"
                 f"?date={m.strftime('%Y%m%d')}&response=json")
    return ohlc_from(j, "加權指數")


# 櫃買中心網址常改版，依序嘗試，記住第一個能用的
TPEX_OHLC_MONTH = [
    "https://www.tpex.org.tw/www/zh-tw/indexInfo/inx?date={Y}/{M}/01&response=json",
    "https://www.tpex.org.tw/www/zh-tw/indexInfo/inxh?date={Y}/{M}/01&response=json",
    "https://www.tpex.org.tw/web/stock/iNdex_info/inxh/Inx_result.php?l=zh-tw&d={R}/{M}&o=json",
]
TPEX_OHLC_DAY = [
    "https://www.tpex.org.tw/www/zh-tw/afterTrading/sectinx?date={Y}/{M}/{D}&response=json",
    "https://www.tpex.org.tw/www/zh-tw/indexInfo/sectinx?date={Y}/{M}/{D}&response=json",
    "https://www.tpex.org.tw/web/stock/aftertrading/all_daily_index/sectinx_result.php?l=zh-tw&d={R}/{M}/{D}&o=json",
]
TPEX_AMT_MONTH = [
    "https://www.tpex.org.tw/www/zh-tw/afterTrading/tradingIndex?date={Y}/{M}/01&response=json",
    "https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyIndex?date={Y}/{M}/01&response=json",
    "https://www.tpex.org.tw/web/stock/aftertrading/daily_trading_index/st41_result.php?l=zh-tw&d={R}/{M}&o=json",
]
_ok = {}


def fill(u, d):
    return u.format(Y=d.year, M=f"{d.month:02d}", D=f"{d.day:02d}", R=d.year - 1911)


def try_sources(kind, urls, d, parse):
    """先用之前成功的來源；都失敗就依序試其他的"""
    order = ([_ok[kind]] if kind in _ok else []) + [u for u in urls if u != _ok.get(kind)]
    for u in order:
        res = parse(get_json(fill(u, d), tries=1 if kind not in _ok else 2))
        if res:
            if _ok.get(kind) != u:
                print(f"    ✔ {kind} 使用來源：{u.split('?')[0]}")
                _ok[kind] = u
            return res
    return {}


def tpex_ohlc(m):
    return try_sources("櫃買月K", TPEX_OHLC_MONTH, m, lambda j: ohlc_from(j, None))


def tpex_ohlc_day(d):
    """日查詢：產業指數表中「櫃買指數」那一列"""
    def parse(j):
        for fields, rows in tables_of(j):
            iO, iH = find_col(fields, "開市", "開盤"), find_col(fields, "最高")
            iL, iC = find_col(fields, "最低"), find_col(fields, "收市", "收盤")
            for r in rows:
                name = str(r[0]).replace(" ", "")
                if name.startswith("櫃買指數") and "報酬" not in name:
                    if None in (iO, iH, iL, iC):          # 沒有欄位名稱時用固定位置
                        iC, iO, iH, iL = 1, 3, 4, 5
                    v = [num(r[i]) for i in (iO, iH, iL, iC)]
                    if None not in v:
                        return {d.isoformat(): dict(zip(["open", "high", "low", "close"], v))}
        return {}
    return try_sources("櫃買日K", TPEX_OHLC_DAY, d, parse)


def tpex_amount(m):
    """日成交量值指數（金額為仟元）"""
    def parse(j):
        out = {}
        for fields, rows in tables_of(j):
            iD, iA = find_col(fields, "日期"), find_col(fields, "金額")
            if iD is None and not fields:
                iD, iA = 0, 2
            if iD is None or iA is None:
                continue
            unit = 1e5 if ("仟" in str(fields[iA]) if fields else True) else 1e8
            for r in rows:
                dd, a = parse_date(r[iD]), num(r[iA])
                if dd and a is not None:
                    out[dd] = round(a / unit, 2)
        return out
    return try_sources("櫃買成交金額", TPEX_AMT_MONTH, m, parse)


# ---------- 成交金額 ----------
def twse_amount(m):
    j = get_json("https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK"
                 f"?date={m.strftime('%Y%m%d')}&response=json")
    out = {}
    for fields, rows in tables_of(j):
        iD, iA = find_col(fields, "日期"), find_col(fields, "成交金額")
        if iD is None or iA is None:
            continue
        for r in rows:
            d, a = parse_date(r[iD]), num(r[iA])
            if d and a is not None:
                out[d] = round(a / 1e8, 2)
    return out


def tpex_amount_local(dates):
    """櫃買成交金額：用系統內上櫃個股的成交金額加總（不含 ETF、債券）"""
    twse_codes = set()
    j = get_json("https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY_ALL?response=json")
    for fields, rows in tables_of(j):
        iC = find_col(fields, "證券代號")
        if iC is not None:
            twse_codes |= {str(r[iC]).strip() for r in rows}
    if not twse_codes:
        print("    ⚠ 取不到上市代號清單，櫃買成交金額略過")
        return {}
    want = set(dates)
    total = {}
    for fn in os.listdir(STOCK_DIR):
        sid = fn[:-4]
        if not fn.endswith(".csv") or sid in twse_codes:
            continue
        try:
            df = pd.read_csv(os.path.join(STOCK_DIR, fn), usecols=["date", "Trading_money"])
        except Exception:
            continue
        df = df[df["date"].isin(want)]
        for d, v in zip(df["date"], df["Trading_money"]):
            if pd.notna(v):
                total[d] = total.get(d, 0) + float(v)
    return {d: round(v / 1e8, 2) for d, v in total.items()}


# ---------- 三大法人買賣超（金額） ----------
_shown_names = False


def inst_from_rows(rows):
    """rows: [[名稱, ..., 買賣超], ...]，回傳 (外資, 投信, 自營商) 億元"""
    global _shown_names
    fi = it = None
    fi_all = fi_dealer = fi_plain = None
    dl_parts, dl_total = [], None
    names = []
    for r in rows:
        name = str(r[0]).replace(" ", "").replace("　", "").strip()
        names.append(name)
        vals = [num(x) for x in r[1:]]
        vals = [v for v in vals if v is not None]
        if not vals:
            continue
        net = vals[-1]
        if "外資" in name and "不含" in name:                     # 外資及陸資(不含外資自營商)
            fi = net
        elif "外資" in name and "自營商" in name:                 # 外資自營商
            fi_dealer = net
        elif "外資" in name and "合計" in name:                   # 外資及陸資合計
            fi_all = net
        elif name in ("外資及陸資", "外資", "外資及陸資買賣超"):
            fi_plain = net
        elif name.startswith("投信"):
            it = net
        elif name.startswith("自營商(") or name.startswith("自營商（"):
            dl_parts.append(net)
        elif name in ("自營商", "自營商合計", "自營商計"):
            dl_total = net
    if fi is None:
        if fi_plain is not None:
            fi = fi_plain
        elif fi_all is not None:
            fi = fi_all - (fi_dealer or 0)
    dl = sum(dl_parts) if dl_parts else dl_total
    if fi is None and (it is not None or dl is not None) and not _shown_names:
        print(f"    ⚠ 找不到外資列，表格列名：{names}")
        _shown_names = True
    conv = lambda v: None if v is None else round(v / 1e8, 2)
    return conv(fi), conv(it), conv(dl)


def twse_inst(d):
    j = get_json("https://www.twse.com.tw/rwd/zh/fund/BFI82U"
                 f"?type=day&dayDate={d.replace('-', '')}&response=json")
    for _, rows in tables_of(j):
        res = inst_from_rows(rows)
        if any(v is not None for v in res):
            return res
    return None


TPEX_INST_DAY = [
    "https://www.tpex.org.tw/www/zh-tw/insti/summary?type=Daily&date={Y}/{M}/{D}&response=json",
    "https://www.tpex.org.tw/www/zh-tw/insti/dailyTotal?type=Daily&date={Y}/{M}/{D}&response=json",
    "https://www.tpex.org.tw/web/stock/3insti/3insti_summary/3itrdsum_result.php?l=zh-tw&t=D&p=0&d={R}/{M}/{D}&o=json",
]


def tpex_inst(d):
    def parse(j):
        for _, rows in tables_of(j):
            res = inst_from_rows(rows)
            if any(v is not None for v in res):
                return {"v": res}
        return {}
    res = try_sources("櫃買三大法人", TPEX_INST_DAY, date.fromisoformat(d), parse)
    return res.get("v")


# ---------- 主流程 ----------
def load(name):
    path = os.path.join(OUT_DIR, f"{name}.csv")
    if os.path.exists(path):
        df = pd.read_csv(path)
        for c in COLS:
            if c not in df.columns:
                df[c] = None
        return df[COLS]
    return pd.DataFrame(columns=COLS)


def save(name, df, title):
    df = df.drop_duplicates(subset=["date"], keep="last").sort_values("date").reset_index(drop=True)
    df.to_csv(os.path.join(OUT_DIR, f"{name}.csv"), index=False, encoding="utf-8-sig")
    clean = lambda s: [None if pd.isna(v) else float(v) for v in s]
    out = {"name": title, "updated": df["date"].iloc[-1] if len(df) else "",
           "d": df["date"].tolist(),
           "o": clean(df["open"]), "h": clean(df["high"]), "l": clean(df["low"]), "c": clean(df["close"]),
           "amt": clean(df["amt"]), "fi": clean(df["fi"]), "it": clean(df["it"]), "dl": clean(df["dl"])}
    with open(os.path.join(OUT_DIR, f"{name}.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    print(f"✅ {title}：{len(df)} 天，最新 {out['updated']}")


def trading_days(months):
    """以加權指數的交易日當作交易日曆"""
    path = os.path.join(OUT_DIR, "taiex.csv")
    if not os.path.exists(path):
        return []
    first = months[0].isoformat()
    return [d for d in pd.read_csv(path)["date"] if d >= first]


def update(name, title, ohlc_fn, amt_fn, inst_fn, day_fn=None):
    print(f"\n===== {title} =====")
    df = load(name)
    first = df.empty
    start = date.fromisoformat(K_START)
    if first:
        months = month_range(start, date.today())
    else:
        months = month_starts(2)
        oldest = date.fromisoformat(str(df["date"].min()))
        if oldest > start + timedelta(days=10):          # 舊資料不夠早 → 往前補
            back = month_range(start, oldest)
            print(f"  往前補 K 線：{back[0]:%Y-%m} ~ {back[-1]:%Y-%m}")
            months = sorted(set(back + months))

    k = {}
    amt = {}
    for m in months:
        a = ohlc_fn(m)
        print(f"  {m:%Y-%m} K線 {len(a)} 天")
        k.update(a)
        time.sleep(SLEEP)
        if not k and day_fn:          # 月查詢不能用 → 改逐日查詢
            break
        b = amt_fn(m)
        amt.update(b)
        time.sleep(SLEEP)

    if not k and day_fn:
        days = trading_days(months)
        have = set(df["date"]) if not first else set()
        days = [d for d in days if d not in have or d >= months[-1].isoformat()]
        print(f"  改用逐日查詢，共 {len(days)} 天")
        for i, d in enumerate(days, 1):
            k.update(day_fn(date.fromisoformat(d)))
            if i == 1 and not k:
                print("  ❌ 逐日查詢也失敗")
                break
            if i % 20 == 0 or i == len(days):
                print(f"    {i}/{len(days)}（成功 {len(k)}）")
            time.sleep(SLEEP)
        for m in months:
            amt.update(amt_fn(m))
            time.sleep(SLEEP)

    if not k:
        print(f"  ❌ {title} 抓不到 K 線，請把這段訊息截圖回報")
        return
    if not amt and name == "tpex":
        print("  成交金額改用上櫃個股加總")
        amt = tpex_amount_local(list(k.keys()))
    print(f"  成交金額 {len(amt)} 天")

    new = pd.DataFrame([{"date": d, **v, "amt": amt.get(d)} for d, v in k.items()])
    old = df.set_index("date") if not df.empty else pd.DataFrame(columns=COLS[1:])
    merged = new.set_index("date")
    for c in ["fi", "it", "dl"]:
        merged[c] = old[c].reindex(merged.index) if c in old else None
    merged["amt"] = merged["amt"].fillna(old["amt"].reindex(merged.index)) if "amt" in old else merged["amt"]
    df = pd.concat([old[~old.index.isin(merged.index)], merged]).reset_index().rename(columns={"index": "date"})
    df = df[COLS].sort_values("date").reset_index(drop=True)

    # 三大法人：只補還沒有資料的日期
    since = (date.today() - timedelta(days=INST_DAYS)).isoformat()
    need = df[df["fi"].isna() & (df["date"] >= since)]["date"].tolist()
    print(f"  三大法人需補 {len(need)} 天")
    ok = 0
    for i, d in enumerate(need, 1):
        res = inst_fn(d)
        if res:
            df.loc[df["date"] == d, ["fi", "it", "dl"]] = res
            ok += 1
        if i % 20 == 0 or i == len(need):
            print(f"    {i}/{len(need)}（成功 {ok}）")
        if i == 5 and ok == 0:
            print("    前 5 天都失敗，停止補三大法人")
            break
        time.sleep(SLEEP)
    if need and ok == 0:
        print(f"  ⚠ {title} 三大法人全部抓取失敗，請把這段訊息截圖回報")

    save(name, df, title)


os.makedirs(OUT_DIR, exist_ok=True)
t0 = time.time()
import sys
only = sys.argv[1] if len(sys.argv) > 1 else ""
if only in ("", "taiex"):
    update("taiex", "加權指數", twse_ohlc, twse_amount, twse_inst)
if only in ("", "tpex"):
    update("tpex", "櫃買指數", tpex_ohlc, tpex_amount, tpex_inst, day_fn=tpex_ohlc_day)
print(f"\n全部完成，耗時 {(time.time() - t0) / 60:.1f} 分")