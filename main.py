"""Moore market catalyst monitor.

Polls free public sources (Yahoo Finance chart API + Google News RSS),
logs strong movers and catalyst headlines for A-shares and US stocks.
No API keys. Lightweight: one cycle every 15 minutes.
"""
import os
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
    "INSM": ("Insmed", 6), "PRAX": ("Praxis", 8),
}

NEWS_QUERIES = [
    ("zh-CN", "A股 重大利好 涨停 政策"),
    ("zh-CN", "稀土 铜关税 芯片禁令 股票"),
    ("en-US", "FDA approval stock surge"),
    ("en-US", "rare earth stocks surge tariff"),
]
KEYWORDS = ["涨停", "增持", "回购", "中标", "获批", "利好", "关税", "禁令",
            "approval", "surge", "soar", "tariff", "ban", "buyback", "contract"]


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
    closes = [c for c in result["indicators"]["quote"][0]["close"] if c]
    prev = closes[-2] if len(closes) >= 2 else None
    if price and prev:
        return price, (price - prev) / prev * 100
    return price, None


def headlines():
    out = []
    for lang, q in NEWS_QUERIES:
        url = ("https://news.google.com/rss/search?q=" + urllib.parse.quote(q)
               + f"&hl={lang}&gl={'CN' if lang == 'zh-CN' else 'US'}&ceid={'CN:zh-Hans' if lang == 'zh-CN' else 'US:en'}")
        try:
            root = ET.fromstring(fetch(url))
            for item in root.iter("item"):
                title = (item.findtext("title") or "").strip()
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


def cycle(n):
    now = datetime.now(CST).strftime("%Y-%m-%d %H:%M CST")
    print(f"=== cycle {n} {now} ===", flush=True)
    movers = []
    for sym, (name, thr) in WATCH.items():
        try:
            price, pct = quote(sym)
            if pct is not None and abs(pct) >= thr:
                movers.append((abs(pct), sym, name, price, pct))
        except Exception as e:
            print(f"quote error {sym}: {e}", flush=True)
        time.sleep(0.5)
    if movers:
        for _, sym, name, price, pct in sorted(movers, reverse=True):
            print(f"ALERT {name}({sym}) {price} {pct:+.2f}%", flush=True)
    else:
        print("no strong movers", flush=True)
    for t in headlines():
        print(f"NEWS {t}", flush=True)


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
        time.sleep(900)  # 15 minutes


if __name__ == "__main__":
    main()
