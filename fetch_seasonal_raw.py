# -*- coding: utf-8 -*-
"""一次性抓取季节性分析要用的原始数据(v101.14)。在 GitHub Actions 里手动运行(开发环境连不上新浪/Yahoo/大商所，所以只能用假接口测试)。
用法：python3 fetch_seasonal_raw.py --only main,contracts,cbot,fx [--out data/raw/seasonal]
      python3 fetch_seasonal_raw.py --only dce_rank --rank-list "2023-06:m2309,2023-07:m2309" --rank-out data/raw/dce_rank_hist
项目：
  main       新浪 M0(豆粕主连)10年日K，含持仓量 → <out>/M0_daily.csv
  contracts  各具体合约(M1701…M2709 的 1/3/4/5/6/7/8/9/11/12月)日K → <out>/contracts/M{yymm}.csv；已有的不重抓，有时间预算，可重复运行接着补
  cbot       CBOT 豆粕(ZM)、大豆(ZS)10年日收盘 → <out>/cbot_ZM.csv、cbot_ZS.csv；先 Yahoo，失败换 akshare 备选代码；报告里列出 akshare 的海外品种代码
  fx         美元兑人民币(USD/CNY)10年 → <out>/usdcny.csv；先 Yahoo(CNY=X)，失败换 akshare
  jiangsu    Mysteel《全国豆粕价格日报》(search.mysteel.com 文章搜索接口，按年分窗口翻页) → <out>/jiangsu_daily_raw.jsonl(原文，以后改解析不用重新联网) 和 <out>/jiangsu_spot_daily.csv(解析出的江苏/辽宁/天津/山东/广东 43%豆粕价与Mysteel公布的基差；读不出的留空)
  spot       现货/主力价10年回补(akshare 生意社接口 futures_spot_price，从新到旧，有时间预算，可重复运行接着补) → <out>/spot_auto.csv
  spot_daily 现货/主力价每日累积(最近4个交易日里文件还没有的；文件末日更早时把中间缺的交易日补上，最多再补40天) → <out>/spot_auto.csv
  refresh    每日刷新豆粕主连 M0 和未到期的具体合约日K(新抓行数不少于旧文件才覆盖)
  multi      多品种主连日K(v101.25，用来研究多品种分散)：菜粕RM0、豆油Y0、棕榈油P0、玉米C0、豆一A0 → <out>/multi/<代码>_daily.csv(新抓行数不少于旧文件才覆盖；某个品种失败不影响其它)
  probe      探测生意社分地区(江苏)报价接口 dp.100ppi.com 是否真的存在、返回什么(把状态/表头/前几行写进报告；不写数据文件)
  rank_probe 龙虎榜历史能不能自动回填的探测(v101.21)：东方财富、新浪各在 7 个年份的样本日期(合约取自基线CSV的主力合约)试一次，报告哪个来源、回溯到哪一年有数据；不写数据文件
  rank_auto  龙虎榜历史自动回填(v101.21)：--rank-source em|sina，--rank-start/--rank-end；每个交易日一个文件 M2701_YYYYMMDD.txt → data/raw/dce_rank_auto/；从新到旧，有时间预算，可重复点接着补
  dce_rank   大商所"日成交持仓排名"：按'月份:合约'清单，每个工作日请求一次(akshare 实际调的就是大商所下载页)，
             转成与手动下载同格式的 txt → 单独目录 data/raw/dce_rank_hist/(★不写进 data/raw/dce_rank/，免得干扰 v101.13 的龙虎榜回填)；已有文件跳过
每一项单独 try/except，失败只在 <out>/_fetch_report.json 里写原因，不影响其它项。
★Yahoo 的 ZM=F/ZS=F 是连续合约，换月处同样有缺口(与豆粕主连同理)，用它算涨跌幅时需要像 seasonal_stats 那样处理。"""
import argparse, csv, datetime, json, os, re, sys, time

JOBS = ["main", "contracts", "cbot", "fx", "dce_rank", "probe", "jiangsu", "spot", "spot_daily", "refresh", "rank_probe", "rank_auto", "multi"]
CONTRACT_MONTHS = (1, 3, 4, 5, 6, 7, 8, 9, 11, 12)
YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}?interval=1d&range=10y"
CBOT_YAHOO = {"ZM": "ZM=F", "ZS": "ZS=F"}
CBOT_AK = {"ZM": ["ZMD", "SM"], "ZS": ["ZSD", "S"]}   # 新浪海外期货代码的候选，没法在开发环境验证 → 依次试，并把可用代码列进报告


# ---------- 小工具 ----------
def _records(df):
    if df is None:
        return []
    return list(df.to_dict("records"))


def _write_csv(path, header, rows):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def _summ(rows, first_i=0):
    ds = sorted(r[first_i] for r in rows)
    return {"rows": len(rows), "first": ds[0] if ds else None, "last": ds[-1] if ds else None}


def parse_rank_list(s):
    out = []
    for part in re.split(r"[,;，；\s]+", (s or "").strip()):
        if not part:
            continue
        m = re.fullmatch(r"(\d{4})-(\d{2}):([mM]\d{4})", part)
        if not m or not 1 <= int(m.group(2)) <= 12:
            raise ValueError(f"龙虎榜清单格式应为 2023-07:m2309，收到 {part!r}")
        out.append((f"{m.group(1)}-{m.group(2)}", m.group(3).lower()))
    return out


def weekdays_of_month(ym):
    y, m = int(ym[:4]), int(ym[5:7])
    d = datetime.date(y, m, 1)
    out = []
    while d.month == m:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += datetime.timedelta(days=1)
    return out


# ---------- 龙虎榜文本 ----------
def _int_rank(v):
    try:
        return int(str(v).strip())
    except (ValueError, TypeError):
        return None


def rank_to_text(date_str, df):
    recs = [r for r in _records(df) if _int_rank(r.get("rank")) is not None]
    if not recs:
        return None
    recs.sort(key=lambda r: _int_rank(r["rank"]))
    recs = recs[:20]

    def n(v):
        return f"{int(float(v)):,} "

    lines = ["大连商品交易所_日成交持仓排名_" + date_str.replace("-", ""),
             "名次\t会员简称\t成交量\t增减\t名次\t会员简称\t持买单量\t增减\t名次\t会员简称\t持卖单量\t增减"]
    for r in recs:
        k = _int_rank(r["rank"])
        lines.append("\t".join([str(k), str(r.get("vol_party_name", "")), n(r.get("vol", 0)), n(r.get("vol_chg", 0)),
                                str(k), str(r.get("long_party_name", "")), n(r.get("long_open_interest", 0)), n(r.get("long_open_interest_chg", 0)),
                                str(k), str(r.get("short_party_name", "")), n(r.get("short_open_interest", 0)), n(r.get("short_open_interest_chg", 0))]))
    return "\r\n".join(lines) + "\r\n"


# ---------- 各项 ----------
MULTI = {"RM0": "菜粕", "Y0": "豆油", "P0": "棕榈油", "C0": "玉米", "A0": "豆一"}


def job_multi(out, ak, symbols=None):
    """多品种主连日K。每个品种单独 try；新抓的行数比已有文件少就不覆盖(接口偶尔只回最近一段)。"""
    d = os.path.join(out, "multi")
    os.makedirs(d, exist_ok=True)
    rep = {"ok": True, "symbols": {}}
    for sym in (symbols or MULTI):
        try:
            recs = _records(ak.futures_zh_daily_sina(sym))
            rows = [[str(r["date"])[:10], r["open"], r["high"], r["low"], r["close"], r.get("volume"), r.get("hold"), r.get("settle")] for r in recs if r.get("close") not in (None, "")]
            if not rows:
                rep["symbols"][sym] = {"ok": False, "reason": "接口返回空表"}
                continue
            path = os.path.join(d, sym + "_daily.csv")
            old = 0
            if os.path.exists(path):
                with open(path, encoding="utf-8") as f:
                    old = max(0, sum(1 for _ in f) - 1)
            if len(rows) < old:
                rep["symbols"][sym] = {"ok": False, "reason": f"新抓 {len(rows)} 行少于已有 {old} 行，没有覆盖"}
                continue
            _write_csv(path, ["date", "open", "high", "low", "close", "volume", "hold", "settle"], rows)
            rep["symbols"][sym] = {"ok": True, "name": MULTI.get(sym, ""), **_summ(rows)}
        except Exception as e:
            rep["symbols"][sym] = {"ok": False, "reason": f"{type(e).__name__}: {e}"[:300]}
    rep["ok"] = all(v.get("ok") for v in rep["symbols"].values())
    return rep


def job_main(out, ak):
    try:
        recs = _records(ak.futures_zh_daily_sina("M0"))
        rows = [[str(r["date"])[:10], r["open"], r["high"], r["low"], r["close"], r.get("volume"), r.get("hold"), r.get("settle")] for r in recs]
        if not rows:
            return {"ok": False, "reason": "接口返回空表"}
        _write_csv(os.path.join(out, "M0_daily.csv"), ["date", "open", "high", "low", "close", "volume", "hold", "settle"], rows)
        return {"ok": True, **_summ(rows)}
    except Exception as e:
        return {"ok": False, "reason": f"{type(e).__name__}: {e}"[:300]}


def job_contracts(out, kline, years=(2016, 2027), months=CONTRACT_MONTHS, budget_s=2400, sleep=time.sleep, clock=time.time, pause=0.8):
    d = os.path.join(out, "contracts")
    os.makedirs(d, exist_ok=True)
    rep = {"ok": True, "fetched": [], "missing": [], "skippedExisting": [], "failed": {}, "stoppedByBudget": False, "remaining": []}
    todo = [f"M{y % 100:02d}{m:02d}" for y in range(years[0], years[1] + 1) for m in months]
    t0 = clock()
    for i, sym in enumerate(todo):
        path = os.path.join(d, sym + ".csv")
        if os.path.exists(path):
            rep["skippedExisting"].append(sym)
            continue
        if clock() - t0 > budget_s:
            rep["stoppedByBudget"] = True
            rep["remaining"] = [s for s in todo[i:] if not os.path.exists(os.path.join(d, s + ".csv"))]
            break
        try:
            r = kline(sym, max_rows=5000)
        except Exception as e:
            rep["failed"][sym] = f"{type(e).__name__}: {e}"[:150]
            continue
        if not r or not r.get("available"):
            reason = (r or {}).get("reason", "")
            if "没有合约" in reason or "空数据" in reason:
                rep["missing"].append(sym)
            else:
                rep["failed"][sym] = reason[:150]
        else:
            rows = [[b["date"], b["open"], b["high"], b["low"], b["close"], b.get("volume"), b.get("hold")] for b in r["bars"]]
            _write_csv(path, ["date", "open", "high", "low", "close", "volume", "hold"], rows)
            rep["fetched"].append(sym)
        sleep(pause)
    return rep


def job_refresh_contracts(out, kline, today=None, horizon_months=15, sleep=time.sleep, pause=0.8):
    """每日刷新还没到期的具体合约日K(当月起 horizon_months 个月内、且是真实存在的合约月份)。
    ★只有新抓到的行数 ≥ 旧文件行数才覆盖(接口偶尔只返回一截，不能把完整历史换成残缺的)；没有旧文件就直接写。"""
    today = today or datetime.date.today()
    d = os.path.join(out, "contracts")
    os.makedirs(d, exist_ok=True)
    cur = today.year * 12 + today.month - 1
    rep = {"ok": True, "updated": [], "keptOld": [], "failed": {}, "missing": []}
    for ym in range(cur, cur + horizon_months + 1):
        y, m = divmod(ym, 12)
        m += 1
        if m not in CONTRACT_MONTHS:
            continue
        sym = f"M{y % 100:02d}{m:02d}"
        path = os.path.join(d, sym + ".csv")
        try:
            r = kline(sym, max_rows=5000)
        except Exception as e:
            rep["failed"][sym] = f"{type(e).__name__}: {e}"[:150]
            continue
        if not r or not r.get("available"):
            reason = (r or {}).get("reason", "")
            (rep["missing"].append(sym) if ("没有合约" in reason or "空数据" in reason) else rep["failed"].__setitem__(sym, reason[:150]))
            continue
        rows = [[b["date"], b["open"], b["high"], b["low"], b["close"], b.get("volume"), b.get("hold")] for b in r["bars"]]
        old = 0
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                old = max(0, sum(1 for _ in fh) - 1)
        if len(rows) >= old:
            _write_csv(path, ["date", "open", "high", "low", "close", "volume", "hold"], rows)
            rep["updated"].append(sym)
        else:
            rep["keptOld"].append(sym)
        sleep(pause)
    return rep


def parse_yahoo_chart(obj):
    try:
        res = obj["chart"]["result"][0]
        ts = res["timestamp"]
        cl = res["indicators"]["quote"][0]["close"]
    except (KeyError, IndexError, TypeError):
        return []
    return [(datetime.datetime.fromtimestamp(t, datetime.timezone.utc).date().isoformat(), float(c)) for t, c in zip(ts, cl) if c is not None]


def _foreign_symbols(ak):
    try:
        out = []
        for r in _records(ak.futures_foreign_commodity_subscribe_exchange_symbol()):
            v = r.get("symbol") if "symbol" in r else next(iter(r.values()), None)
            if v is not None:
                out.append(str(v))
        return out
    except Exception:
        return []


def _fetch_one_series(sym_yahoo, ak_candidates, get_json, ak):
    why = []
    try:
        rows = parse_yahoo_chart(get_json(YAHOO.format(sym=sym_yahoo)))
        if rows:
            return rows, "yahoo", why
        why.append("Yahoo 返回空")
    except Exception as e:
        why.append(f"Yahoo: {type(e).__name__}: {e}"[:200])
    for c in ak_candidates:
        try:
            rows = [(str(r["date"])[:10], float(r["close"])) for r in _records(ak.futures_foreign_hist(symbol=c)) if r.get("close") is not None]
            if rows:
                return rows, f"akshare:{c}", why
            why.append(f"akshare {c} 空")
        except Exception as e:
            why.append(f"akshare {c}: {type(e).__name__}: {e}"[:200])
    return [], None, why


def job_cbot(out, get_json, ak):
    rep = {}
    for k in ("ZM", "ZS"):
        rows, src, why = _fetch_one_series(CBOT_YAHOO[k], CBOT_AK[k], get_json, ak)
        if rows:
            _write_csv(os.path.join(out, f"cbot_{k}.csv"), ["date", "close"], rows)
            rep[k] = {"ok": True, "source": src, **_summ(rows)}
        else:
            rep[k] = {"ok": False, "reason": " | ".join(why)}
    rep["availableForeignSymbols"] = _foreign_symbols(ak)
    return rep


def job_fx(out, get_json, ak):
    rows, src, why = _fetch_one_series("CNY=X", [], get_json, ak)
    if not rows:
        try:
            recs = _records(ak.forex_hist_em(symbol="USDCNH"))
            rows = [(str(r.get("日期") or r.get("date"))[:10], float(r.get("最新价") or r.get("收盘") or r.get("close"))) for r in recs]
            src = "akshare:forex_hist_em(USDCNH，离岸价，与在岸略有差异)"
        except Exception as e:
            why.append(f"akshare forex_hist_em: {type(e).__name__}: {e}"[:200])
            rows = []
    if not rows:
        return {"ok": False, "reason": " | ".join(why)}
    _write_csv(os.path.join(out, "usdcny.csv"), ["date", "close"], rows)
    return {"ok": True, "source": src, **_summ(rows)}


def job_rank(out, ak, spec, days=None, sleep=time.sleep, clock=time.time, budget_s=2400, pause=0.8):
    os.makedirs(out, exist_ok=True)
    rep = {"ok": True, "written": 0, "skippedExisting": 0, "noData": [], "errors": 0, "stoppedByBudget": False, "stoppedByFailures": False}
    want = {}
    for ym, c in spec:
        for day in (days if days is not None else weekdays_of_month(ym)):
            if days is None or day.startswith(ym):
                want.setdefault(day, []).append(c)
    t0, fails = clock(), 0
    for day in sorted(want):
        ds = day.replace("-", "")
        need = []
        for c in want[day]:
            if os.path.exists(os.path.join(out, f"{c.upper()}_{ds}.txt")):
                rep["skippedExisting"] += 1
            else:
                need.append(c)
        if not need:
            continue
        if clock() - t0 > budget_s:
            rep["stoppedByBudget"] = True
            break
        try:
            got = ak.futures_dce_position_rank(date=ds)
            fails = 0
        except Exception as e:
            rep["errors"] += 1
            rep.setdefault("firstError", f"{type(e).__name__}: {e}"[:300])   # 上次全部失败却看不到原因，这次记下第一个
            fails += 1
            rep["noData"] += [f"{c.upper()}:{day}" for c in need]
            if fails >= 25:
                rep["stoppedByFailures"] = True
                break
            sleep(pause)
            continue
        for c in need:
            txt = rank_to_text(day, (got or {}).get(c))
            if txt is None:
                rep["noData"].append(f"{c.upper()}:{day}")
            else:
                with open(os.path.join(out, f"{c.upper()}_{ds}.txt"), "w", encoding="utf-8", newline="") as f:
                    f.write(txt)
                rep["written"] += 1
        sleep(pause)
    return rep


def job_rank_auto(job, a, ak, fetch=None, is_trading=None, today=None):
    """rank_probe / rank_auto 的入口。基线 CSV 在 <out>/meal_spot_futures_10y.csv(与季节性共用，合约取自它的 dominant_contract)。"""
    import rank_backfill as rb, spot_history as sh
    base = sh.load_rows(os.path.join(a.out, "meal_spot_futures_10y.csv"))
    for d, r in sh.load_rows(os.path.join(a.out, sh.AUTO_NAME)).items():      # 基线之后每天累积的 spot_auto 也带主力合约
        base.setdefault(d, r)
    if not base:
        return {"ok": False, "reason": "找不到基线CSV(data/raw/seasonal/meal_spot_futures_10y.csv)，无法确定每天的主力合约"}
    if fetch is None:
        import fetch_data
        fetch = lambda url: fetch_data.fetch_jsonp_debug(url, retries=2)
    if is_trading is None:
        import cn_calendar
        is_trading = cn_calendar.dce_is_trading_day_ex
    fns = {"em": lambda c, d: rb.em_day(fetch, c, d), "sina": lambda c, d: rb.sina_day(ak, c, d)}
    if job == "rank_probe":
        return {"ok": True, **rb.probe(fns, rb.pick_samples(base))}
    end = a.rank_end or (today or datetime.date.today()).isoformat()
    todo = rb.plan(base, a.rank_start, end, is_trading)
    rep = rb.backfill(a.rank_auto_out, todo, fns[a.rank_source], budget_s=a.budget)
    rep["source"], rep["planned"] = a.rank_source, len(todo)
    return rep


# ---------- 江苏(华东)现货：Mysteel 全国豆粕价格日报 ----------
def _default_search(query, start, end):
    import backfill_history
    return backfill_history._search_articles(query, start, end)


def job_jiangsu(out, search=None, today=None, start_year=2020):
    import mysteel_meal_daily as mm
    search = search or _default_search
    today = today or datetime.date.today()
    raw_path = os.path.join(out, "jiangsu_daily_raw.jsonl")
    by_url = {}
    if os.path.exists(raw_path):                       # 先读已有的原文(接口这次挂了也不丢)
        for l in open(raw_path, encoding="utf-8"):
            try:
                it = json.loads(l)
                by_url[it.get("url") or it.get("title")] = it
            except ValueError:
                pass
    wins = []
    for y in range(start_year, today.year + 1):
        a = datetime.datetime(y, 1, 1)
        b = datetime.datetime(y, 12, 31) if y < today.year else datetime.datetime(today.year, today.month, today.day)
        try:
            items, total, note = search("全国豆粕价格日报", a, b)
        except Exception as e:
            items, total, note = [], 0, f"{type(e).__name__}: {e}"[:200]
        got = 0
        for it in items:
            if mm.is_daily_report(it):
                got += 1
                by_url[it.get("url") or it.get("title")] = {k: it.get(k) for k in ("title", "publishTime", "url", "content")}
        wins.append({"year": y, "total": total, "fetched": len(items), "dailyReports": got, "note": note})
    rows, rep = mm.build_rows(list(by_url.values()))
    if rows:
        os.makedirs(out, exist_ok=True)
        with open(raw_path, "w", encoding="utf-8") as f:
            for it in sorted(by_url.values(), key=lambda x: str(x.get("publishTime"))):
                f.write(json.dumps(it, ensure_ascii=False) + "\n")
        cols = ["date"] + [f"{p}_{k}" for p in ("js", "ln", "tj", "sd", "gd") for k in ("price", "basis")] + ["publishTime", "url"]
        _write_csv(os.path.join(out, "jiangsu_spot_daily.csv"), cols, [[("" if r[c] is None else r[c]) for c in cols] for r in rows])
    return {"ok": bool(rows), "windows": wins, **rep}


# ---------- 探测：生意社分地区(江苏)报价接口是否真的存在 ----------
def probe_urls(today=None):
    t = today or datetime.date.today()
    ds = (t - datetime.timedelta(days=14)).isoformat()
    return [f"https://dp.100ppi.com/get_ptable.php?pid=83&ds={ds}&de={t.isoformat()}", "https://dp.100ppi.com/"]


def _cells(row_html):
    return [re.sub(r"\s+", "", re.sub(r"<[^>]+>", "", c)) for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", row_html, flags=re.S | re.I)]


def probe_parse(html):
    tables = re.findall(r"<table.*?</table>", html or "", flags=re.S | re.I)
    if not tables:
        return {"tables": 0, "headers": [], "rows": [], "hasJiangsu": False}
    trs = re.findall(r"<tr.*?</tr>", tables[0], flags=re.S | re.I)
    parsed = [_cells(t) for t in trs]
    parsed = [r for r in parsed if r]
    headers = parsed[0] if parsed else []
    return {"tables": len(tables), "headers": headers, "rows": parsed[1:6], "hasJiangsu": any("江苏" in h for h in headers)}


def job_probe(get_raw, urls=None):
    rep = {}
    for u in (urls or probe_urls()):
        try:
            status, ctype, body = get_raw(u)
            text = None
            for enc in ("utf-8", "gb18030"):
                try:
                    text = body.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
            text = text if text is not None else body.decode("utf-8", "replace")
            rep[u] = {"status": status, "contentType": ctype, "bytes": len(body), "head": re.sub(r"\s+", " ", text)[:1500], **probe_parse(text)}
        except Exception as e:
            rep[u] = {"error": f"{type(e).__name__}: {e}"[:300]}
    return rep


def _http_get_raw(url):
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.status, r.headers.get("Content-Type"), r.read()


# ---------- 入口 ----------
def _http_get_json(url):
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def main(argv=None, ak=None, get_json=None, kline=None):
    p = argparse.ArgumentParser()
    p.add_argument("--only", default="main,contracts,cbot,fx")
    p.add_argument("--out", default="data/raw/seasonal")
    p.add_argument("--rank-list", default="")
    p.add_argument("--rank-out", default="data/raw/dce_rank_hist")
    p.add_argument("--rank-source", default="sina", choices=["em", "sina"])
    p.add_argument("--rank-start", default="2022-01-01")
    p.add_argument("--rank-end", default="")
    p.add_argument("--rank-auto-out", default="data/raw/dce_rank_auto")
    p.add_argument("--budget", type=int, default=2400, help="合约日K/龙虎榜各自的时间预算(秒)")
    a = p.parse_args(argv)
    jobs = [j.strip() for j in a.only.split(",") if j.strip()]
    bad = [j for j in jobs if j not in JOBS]
    if bad or not jobs:
        sys.exit(f"不认识的项目 {bad}；可选：{','.join(JOBS)}")
    spec = parse_rank_list(a.rank_list) if "dce_rank" in jobs else []
    if "dce_rank" in jobs and not spec:
        sys.exit("dce_rank 需要 --rank-list，例如 2023-06:m2309,2023-07:m2309")
    if ak is None:
        import akshare as ak
    if get_json is None:
        get_json = _http_get_json
    if kline is None:
        import fetch_data
        kline = fetch_data.fetch_dce_daily_kline
    os.makedirs(a.out, exist_ok=True)
    rep_path = os.path.join(a.out, "_fetch_report.json")
    try:
        rep = json.load(open(rep_path, encoding="utf-8"))
    except Exception:
        rep = {}
    rep["runAt"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    for j in jobs:
        print("▶", j, flush=True)
        try:
            if j == "main":
                rep[j] = job_main(a.out, ak)
            elif j == "contracts":
                rep[j] = job_contracts(a.out, kline, budget_s=a.budget)
            elif j == "cbot":
                rep[j] = job_cbot(a.out, get_json, ak)
            elif j == "fx":
                rep[j] = job_fx(a.out, get_json, ak)
            elif j == "jiangsu":
                rep[j] = job_jiangsu(a.out)
            elif j == "spot":
                import spot_history
                rep[j] = spot_history.job_spot(a.out, budget_s=a.budget)
            elif j == "spot_daily":
                import spot_history
                rep[j] = spot_history.job_spot_daily(a.out)
            elif j == "multi":
                rep[j] = job_multi(a.out, ak)
            elif j == "refresh":
                rep[j] = {"main": job_main(a.out, ak), "contracts": job_refresh_contracts(a.out, kline)}
            elif j in ("rank_probe", "rank_auto"):
                rep[j] = job_rank_auto(j, a, ak)
            elif j == "probe":
                rep[j] = job_probe(_http_get_raw)
            else:
                rep[j] = job_rank(a.rank_out, ak, spec, budget_s=a.budget)
        except Exception as e:
            rep[j] = {"ok": False, "reason": f"{type(e).__name__}: {e}"[:300]}
        print("  ", json.dumps(rep[j], ensure_ascii=False)[:400], flush=True)
    with open(rep_path, "w", encoding="utf-8") as f:
        json.dump(rep, f, ensure_ascii=False, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
