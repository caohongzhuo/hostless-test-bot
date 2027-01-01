"""Moore market catalyst monitor.
体系(融会贯通):主线选股(老唐+李知行) 量价确认(巴啡+量价关系)
回踩进场 止损保命(单笔<=2%本金) 拿住利润(只吃鱼身)
期权(Orange):低波动突破/极端反转买方,高IV卖方价差
规则:只推实时新闻;消息关联个股+量价确认才推;交易时段推价格;
A股6-9.5%窗口;下跌不推(持仓止损除外);空仓也是仓位。

Polls free public sources (Yahoo Finance chart API + Google News RSS),
logs strong movers and catalyst headlines for A-shares and US stocks.
No API keys. Lightweight: one cycle every 3 minutes.
"""
import os
from concurrent.futures import ThreadPoolExecutor
import time
import json
import urllib.request
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta

CST = timezone(timedelta(hours=8))
UA = {"User-Agent": "Mozilla/5.0 (compatible; MooreMonitor/1.0)"}

# symbol -> (name, alert threshold %)
WATCH = {
    # A-shares (Yahoo suffix .SZ/.SS)
    "000725.SZ": ("京东方A", 4), "601390.SS": ("中国中铁", 4),
    "002912.SZ": ("中新赛克", 6), "003029.SZ": ("吉大正元", 6),
    "000938.SZ": ("紫光股份", 6), "603993.SS": ("洛阳钼业", 5),
    "601168.SS": ("西部矿业", 5), "000737.SZ": ("北方铜业", 6),
    "600048.SS": ("保利发展", 4), "601360.SS": ("三六零", 6),
    # US
    "MP": ("MP Materials", 6), "USAR": ("USA Rare Earth", 8),
    "CRML": ("Critical Metals", 10), "FCX": ("Freeport", 5),
    "NVDA": ("NVIDIA", 4), "MU": ("Micron", 5),
    "EOLS": ("Evolus", 6), "NUVB": ("Nuvation Bio", 8),
    "IBRX": ("ImmunityBio", 8), "DYN": ("Dyne", 8),
    "INSM": ("Insmed", 6), "PRAX": ("Praxis", 8), "SNDK": ("SanDisk", 6),
}

NEWS_QUERIES = [
    ("zh-CN", "A股 重大利好 涨停 政策"),
    ("zh-CN", "上市公司公告 重大合同 中标 业绩预增"),
    ("zh-CN", "稀土 铜关税 芯片禁令 股票"),
    ("zh-CN", "FDA 获批 新药 上市公司"),
    ("en-US", "FDA approval stock surge"),
    ("en-US", "FDA approves drug company shares jump"),
    ("en-US", "rare earth stocks surge tariff"),
    ("en-US", "stock jumps buyback contract award earnings beat"),
]
KEYWORDS = ["涨停", "增持", "回购", "中标", "获批", "利好", "关税", "禁令",
            "重大合同", "业绩预增", "扭亏", "FDA",
            "approval", "approves", "surge", "soar", "tariff", "ban",
            "buyback", "contract", "jumps", "beats"]


def fetch(url, timeout=20):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def quote(symbol):
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/"
           + urllib.parse.quote(symbol) + "?interval=1d&range=5d")
    data = json.loads(fetch(url))
    result = data["chart"]["result"][0]
    price = result["meta"].get("regularMarketPrice")
    q = result["indicators"]["quote"][0]
    closes = [c for c in q["close"] if c]
    vols = [v for v in q["volume"] if v]
    prev = closes[-2] if len(closes) >= 2 else None
    # 资金抢筹 proxy: latest volume vs prior-days average
    vol_ratio = None
    if len(vols) >= 3:
        base = sum(vols[-5:-1]) / len(vols[-5:-1])
        if base:
            vol_ratio = vols[-1] / base
    if price and prev:
        return price, (price - prev) / prev * 100, vol_ratio
    return price, None, vol_ratio


def headlines():
    out = []
    for lang, q in NEWS_QUERIES:
        url = ("https://news.google.com/rss/search?q=" + urllib.parse.quote(q)
               + f"&hl={lang}&gl={'CN' if lang == 'zh-CN' else 'US'}&ceid={'CN:zh-Hans' if lang == 'zh-CN' else 'US:en'}")
        try:
            root = ET.fromstring(fetch(url))
            for item in root.iter("item"):
                title = (item.findtext("title") or "").strip()
                pub = item.findtext("pubDate") or ""
                try:
                    age_h = (datetime.now(CST) - parsedate_to_datetime(pub)).total_seconds() / 3600
                except Exception:
                    age_h = 9999
                if age_h > 48:
                    continue
                if title and any(k.lower() in title.lower() for k in KEYWORDS):
                    out.append(title)
                if len(out) >= 40:
                    break
        except Exception as e:
            print(f"news error {q}: {e}", flush=True)
    # dedupe, keep order
    seen, uniq = set(), []
    for t in out:
        if t not in seen:
            seen.add(t); uniq.append(t)
    return uniq[:15]


PUSHED = set()

def push_bark(text, url=None, copy=None):
    key = os.environ.get("BARK_KEY")
    if not key:
        print("bark not configured, skip push", flush=True)
        return
    import json as _json
    payload = {"device_key": key, "title": "股票监控",
               "body": text, "group": "股票监控",
               "level": "critical", "volume": 10, "sound": "alarm"}
    if url:
        payload["url"] = url
    if copy:
        payload["copy"] = copy
        payload["autoCopy"] = "1"
    data = _json.dumps(payload).encode()
    req = urllib.request.Request("https://api.day.app/push", data=data,
                                 headers={**UA, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            print(f"bark sent {r.status}", flush=True)
    except Exception as e:
        print(f"bark error: {e}", flush=True)

def check_positions():
    """持仓止盈/止损推送:成本价放环境变量 POSITION_<代码>_COST,不进仓库。"""
    for sym, (name, _) in WATCH.items():
        raw = os.environ.get(f"POSITION_{sym}_COST")
        if not raw:
            continue
        try:
            cost = float(raw)
            price, _, vr = quote(sym)
            if not price:
                continue
            pnl = (price - cost) / cost * 100
            vr_txt = f"量比{vr:.1f}" if vr else ""
            if pnl >= 10:
                tag, msg = "止盈提醒", f"[止盈提醒] {name}({sym}) 现价{price} 成本{cost} 浮盈{pnl:+.1f}% {vr_txt} 已超10个点,考虑卖出"
            elif pnl <= -5:
                tag, msg = "止损提醒", f"[止损提醒] {name}({sym}) 现价{price} 成本{cost} 浮亏{pnl:+.1f}% {vr_txt}"
            else:
                continue
            key = (datetime.now(CST).date().isoformat(), sym, tag)
            if key in PUSHED:
                continue
            PUSHED.add(key)
            print(f"PUSH{msg}", flush=True)
            push_bark("🚨 " + msg)
        except Exception as e:
            print(f"position error {sym}: {e}", flush=True)


def scan_a_market():
    """A股全市场涨幅榜:涨6%~9.5%窗口+换手活跃+成交额够,推资金抢筹。"""
    headers = {**UA, "Referer": "https://finance.sina.com.cn"}
    sent = 0
    for page in (1, 2, 3):
        url = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
               f"Market_Center.getHQNodeData?page={page}&num=100&sort=changepercent"
               "&asc=0&node=hs_a&symbol=&_s_r_a=page")
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=20) as r:
                rows = json.loads(r.read().decode("gbk", "ignore"))
        except Exception as e:
            print(f"a-market error p{page}: {e}", flush=True)
            return
        for x in rows:
            try:
                pct = float(x["changepercent"]); name = x["name"]
                amount = float(x["amount"]); turnover = float(x["turnoverratio"] or 0)
                nmc = float(x["nmc"] or 0) / 10000  # 流通市值(亿)
            except Exception:
                continue
            if pct < 6:
                return  # 已按涨幅排序,后面都不用看
            if pct >= 9.5 or "ST" in name or name.startswith("N"):
                continue
            if amount < 1e8 or turnover < 3:
                continue
            if nmc > 500:
                continue  # 李知行:盘子不大才有弹性,大盘股不推
            if turnover > 25:
                continue  # 量价:天量看位置,换手过热多为出货,不追
            key = (datetime.now(CST).date().isoformat(), x["code"], "全市场")
            if key in PUSHED:
                continue
            PUSHED.add(key)
            msg = (f"[全市场·资金抢筹] {name}({x['code']}) {x['trade']} +{pct:.2f}% "
                   f"换手{turnover:.1f}% 成交{amount/1e8:.1f}亿 流通市值{nmc:.0f}亿")
            print(f"PUSH{msg}", flush=True)
            mkt = "sh" if x["code"].startswith(("6", "9")) else "sz"
            push_bark("🚨 " + msg, copy=x["code"])
            sent += 1
            if sent >= 5:
                return

def scan_us_market():
    """美股全市场涨幅榜:涨>=6%+量够+价>=2美元。"""
    url = ("https://query1.finance.yahoo.com/v1/finance/screener/predefined/saved"
           "?scrIds=day_gainers&count=50")
    try:
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=20) as r:
            quotes = json.loads(r.read())["finance"]["result"][0]["quotes"]
    except Exception as e:
        print(f"us-market error: {e}", flush=True)
        return
    sent = 0
    for q in quotes:
        try:
            pct = float(q["regularMarketChangePercent"])
            vol = float(q.get("regularMarketVolume") or 0)
            price = float(q["regularMarketPrice"])
            sym = q["symbol"]
        except Exception:
            continue
        if pct < 6 or vol < 500000 or price < 2:
            continue
        key = (datetime.now(CST).date().isoformat(), sym, "全市场")
        if key in PUSHED:
            continue
        PUSHED.add(key)
        msg = f"[全市场·强势拉升] {sym} {price} +{pct:.2f}% 成交量{vol/1e6:.1f}M"
        print(f"PUSH{msg}", flush=True)
        push_bark("🚨 " + msg, copy=sym)
        sent += 1
        if sent >= 3:
            return


SEEN_NEWS = set()

def push_news(n):
    """全球新闻/公告/FDA:每轮扫,新出现的强催化标题立即Bark推送。"""
    titles = headlines()
    fresh = [t for t in titles if t not in SEEN_NEWS]
    SEEN_NEWS.update(titles)
    for t in titles:
        print(f"NEWS {t}", flush=True)
    if n == 1:
        return  # 首轮只建基线,不推旧闻
    sent = 0
    for t in fresh:
        if sent >= 3:
            break
        codes = re.findall(r"\b(\d{6})\b", t)
        tickers = [x for x in re.findall(r"\b([A-Z]{2,5})\b", t) if x not in ("FDA", "AI")]
        related = codes[0] if codes else (tickers[0] if tickers else None)
        if not related:
            print(f"NEWS-SKIP no ticker: {t}", flush=True)
            continue
        sym = related + (".SS" if related[0] in "69" else ".SZ") if codes else related
        try:
            price, pct, vr = quote(sym)
        except Exception:
            price, pct, vr = None, None, None
        # 数据支撑:量价齐升才推(涨>=2%且量比>=1.2,或涨>=6%)
        if pct is None or not ((pct >= 2 and (vr or 0) >= 1.2) or pct >= 6):
            print(f"NEWS-SKIP no volume-price support {related} pct={pct} vr={vr}: {t}", flush=True)
            continue
        msg = f"[消息催化·量价确认] {related} {price} {pct:+.2f}% 量比{vr:.1f} | {t}" if vr else f"[消息催化·量价确认] {related} {price} {pct:+.2f}% | {t}"
        print(f"PUSH{msg}", flush=True)
        push_bark("🚨 " + msg, copy=related)
        sent += 1


HOLIDAYS = {"2027-01-01","2027-02-15","2027-02-16","2027-02-17","2027-02-18","2027-02-19","2027-04-05","2027-05-01","2027-05-03","2027-06-09","2027-09-15","2027-10-01","2027-10-04","2027-10-05","2027-10-06","2027-10-07"}
def a_market_open():
    now = datetime.now(CST)
    if now.weekday() >= 5 or now.date().isoformat() in HOLIDAYS:
        return False
    mins = now.hour * 60 + now.minute
    return (9 * 60 + 25 <= mins <= 11 * 60 + 35) or (12 * 60 + 55 <= mins <= 15 * 60 + 5)

def us_market_open():
    now = datetime.now(CST)
    if now.date().isoformat() in HOLIDAYS:
        return False
    mins = now.hour * 60 + now.minute
    # 美股常规时段约21:30-04:00(冬令时22:30-05:00),放宽覆盖
    return mins >= 21 * 60 + 25 or mins <= 5 * 60 + 5


def cycle(n):
    now = datetime.now(CST).strftime("%Y-%m-%d %H:%M CST")
    print(f"=== cycle {n} {now} ===", flush=True)
    if a_market_open() or us_market_open():
        check_positions()
    if a_market_open():
        scan_a_market()
    if us_market_open():
        scan_us_market()
    movers = []
    if not (a_market_open() or us_market_open()):
        push_news(n)
        print("markets closed, price pushes paused", flush=True)
        return
    def check(item):
        sym, (name, thr) = item
        try:
            price, pct, vr = quote(sym)
            if pct is None:
                return None
            is_a = sym.endswith((".SZ", ".SS"))
            # A股主板:6-9.5% 是还能买进的窗口,封板后推送无用;美股无涨停,>=6% 推
            hit = (6 <= pct < 9.5) if is_a else (pct >= 6)
            if hit:
                return (abs(pct), sym, name, price, pct, vr)
        except Exception as e:
            print(f"quote error {sym}: {e}", flush=True)
        return None
    with ThreadPoolExecutor(max_workers=11) as ex:
        for r in ex.map(check, WATCH.items()):
            if r:
                movers.append(r)
    if movers:
        for _, sym, name, price, pct, vr in sorted(movers, reverse=True):
            vr_txt = f"量比{vr:.1f}" if vr else "量比?"
            if pct > 0 and vr and vr >= 1.3:
                tag = "强势拉升·资金抢筹"
            elif pct >= 9.5:
                tag = "缩量涨停·筹码锁定"
            elif pct < 0 and vr and vr >= 1.3:
                tag = "放量下杀"
            else:
                tag = "无量异动"
            key = (datetime.now(CST).date().isoformat(), sym, tag)
            if key in PUSHED:
                continue
            PUSHED.add(key)
            msg = f"[{tag}] {name}({sym}) {price} {pct:+.2f}% {vr_txt}"
            print(f"PUSH{msg}", flush=True)
            push_bark("🚨 " + msg, copy=sym.split(".")[0])
    else:
        print("no strong movers", flush=True)
    push_news(n)


def main():
    print("Moore market catalyst monitor started", flush=True)
    if os.environ.get("RUN_ONCE") == "1":
        cycle(1)
        return
    n = 0
    while True:
        n += 1
        try:
            cycle(n)
        except Exception as e:
            print(f"cycle error: {e}", flush=True)
        time.sleep(180)  # 3 minutes: catch the 6-9% window before limit-up lock


if __name__ == "__main__":
    main()
