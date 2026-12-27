#!/usr/bin/env python3
"""Generate static English SEO pages from data.json.

Creates stocks/<TICKER>/index.html for every stock, a stocks/index.html
listing, sitemap.xml and robots.txt. Pure standard library, no JS rendering:
every value is baked into the HTML so search engines can read it.
Run after update_data.py:  python3 build_pages.py
"""
import html
import json
import os
import shutil
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
BASE_URL = "https://lever-point.github.io/stock-universe"

ZONE = [
    (25, "Extreme Fear", "#2563eb"),
    (45, "Fear", "#60a5fa"),
    (56, "Neutral", "#c0c6d4"),
    (75, "Greed", "#f87171"),
    (101, "Extreme Greed", "#dc2626"),
]

COMPONENT_EN = {
    "momentum": ("Momentum", "Price vs. its 125-day moving average"),
    "rsi": ("RSI", "RSI(14), Wilder smoothing"),
    "pos52": ("52-week position", "Where the price sits in its 52-week range"),
    "rs": ("Relative strength", "63-day return minus SPY's 63-day return"),
    "volatility": ("Volatility", "20-day vs. 120-day return volatility"),
    "volume": ("Volume sentiment", "Share of volume on up days, last 20 days"),
}

CLUSTER_EN = {
    "AI 소프트웨어·SaaS": "AI Software & SaaS", "AI 신약·진단": "AI Drug Discovery & Diagnostics",
    "AI 인프라": "AI Infrastructure", "CPU·모바일": "CPU & Mobile",
    "ESS·전력기기": "ESS & Power Equipment", "GPU·AI칩": "GPU & AI Chips",
    "건강보험": "Health Insurance", "결제 네트워크": "Payment Networks",
    "광통신": "Optical Communications", "구리·광산 채굴": "Copper & Mining",
    "금 채굴": "Gold Mining", "네트워크·연결": "Networking & Connectivity",
    "대형 제약": "Large Pharma", "드론": "Drones", "리츠": "REITs",
    "메모리": "Memory Semiconductors", "방산·항공": "Defense & Aerospace",
    "비만·당뇨": "Obesity & Diabetes", "빅테크": "Big Tech",
    "사이버보안": "Cybersecurity", "산업재·물류": "Industrials & Logistics",
    "석유·가스": "Oil & Gas", "양자컴퓨팅": "Quantum Computing",
    "우주발사": "Space Launch", "위성·우주서비스": "Satellites & Space Services",
    "유전자·mRNA": "Gene Therapy & mRNA", "유통·소비": "Retail & Consumer",
    "은행·투자은행": "Banks & Investment Banks", "음식·음료": "Food & Beverage",
    "의료기기·도구": "Medical Devices & Tools", "자동차·EV": "Autos & EVs",
    "재생에너지": "Renewable Energy", "전력·원자력": "Power & Nuclear",
    "코인 채굴": "Crypto Mining", "코인·비트코인": "Crypto & Bitcoin",
    "클라우드": "Cloud", "파운드리·장비": "Foundry & Equipment",
    "플랫폼·미디어": "Platforms & Media", "플랫폼·커머스": "Platforms & Commerce",
    "핀테크": "Fintech", "희토류·특수소재": "Rare Earths & Specialty Materials",
}

SECTOR_EN = {
    "AI": "AI", "AI·소프트웨어": "AI & Software", "금융": "Financials",
    "리츠·부동산": "REITs & Real Estate", "바이오·의료": "Biotech & Healthcare",
    "반도체": "Semiconductors", "반도체·메모리": "Semiconductors & Memory",
    "산업재": "Industrials", "소비·산업": "Consumer & Industrials",
    "소비재": "Consumer Goods", "소재·자원": "Materials & Resources",
    "양자·미래기술": "Quantum & Future Tech", "우주": "Space",
    "우주·방산": "Space & Defense", "전력·에너지": "Power & Energy",
    "전력·유틸리티": "Power & Utilities", "커뮤니케이션": "Communication",
    "필수소비재": "Consumer Staples",
}

QUALITY_EN = {
    "profit": "Profitability", "cashflow": "Cash Flow", "growth": "Growth",
    "finance": "Balance Sheet", "moat": "Competitive Edge",
    "shareholder": "Shareholder Value", "valuation": "Valuation",
}
HIGHLIGHT_EN = {"매출 성장": "Revenue growth", "현금 runway": "Cash runway"}


def highlight_value(v):
    return (str(v).replace("매출 미미", "minimal revenue")
            .replace("현금 창출", "cash-generating")
            .replace("년", " yrs").replace("배", "x"))

CSS = """
:root{color-scheme:dark}
*{box-sizing:border-box}
body{margin:0;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;background:#070b16;color:#e8ecf6;line-height:1.6}
.wrap{max-width:760px;margin:0 auto;padding:24px 20px 64px}
a{color:#93c5fd}
header.site{font-size:14px;color:#9aa7c2;margin-bottom:28px}
header.site a{color:#e8ecf6;text-decoration:none;font-weight:700;letter-spacing:.04em}
h1{font-size:30px;line-height:1.25;margin:0 0 8px}
h2{font-size:20px;margin:36px 0 12px}
.sub{color:#9aa7c2;margin:0 0 24px}
.scorebox{background:#0d1426;border:1px solid #1e2a47;border-radius:16px;padding:24px;text-align:center}
.bignum{font-size:64px;font-weight:800;line-height:1}
.zone{font-size:20px;font-weight:700;margin-top:6px}
.gauge{position:relative;height:14px;border-radius:7px;margin:20px 0 8px;background:linear-gradient(90deg,#2563eb 0%,#60a5fa 35%,#c0c6d4 50%,#f87171 68%,#dc2626 100%)}
.marker{position:absolute;top:-4px;width:4px;height:22px;background:#fff;border-radius:2px;transform:translateX(-50%)}
.scale{display:flex;justify-content:space-between;font-size:12px;color:#9aa7c2}
table{width:100%;border-collapse:collapse;margin:12px 0}
th,td{text-align:left;padding:8px 10px;border-bottom:1px solid #1e2a47;font-size:15px}
th{color:#9aa7c2;font-weight:600}
td.num,th.num{text-align:right}
.bar{height:8px;background:#1e2a47;border-radius:4px;min-width:90px}
.bar i{display:block;height:8px;border-radius:4px;background:#93c5fd}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin:16px 0}
.card{background:#0d1426;border:1px solid #1e2a47;border-radius:12px;padding:14px}
.card .k{font-size:12px;color:#9aa7c2;text-transform:uppercase;letter-spacing:.05em}
.card .v{font-size:20px;font-weight:700;margin-top:2px}
ul.related{list-style:none;padding:0;display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:10px}
ul.related li{background:#0d1426;border:1px solid #1e2a47;border-radius:10px;padding:10px 12px}
ul.related a{text-decoration:none;font-weight:700}
.muted{color:#9aa7c2;font-size:14px}
footer{margin-top:48px;border-top:1px solid #1e2a47;padding-top:16px;color:#9aa7c2;font-size:13px}
.pos{color:#4ade80}.neg{color:#f87171}
"""


def zone(score):
    for limit, label, color in ZONE:
        if score < limit:
            return label, color
    return ZONE[-1][1], ZONE[-1][2]


def esc(x):
    return html.escape(str(x), quote=True)


def fmt_price(s):
    if s.get("price") is None:
        return "—"
    return f"${s['price']:,.2f}"


def fmt_change(s):
    c = s.get("changePercent")
    if c is None:
        return "—"
    cls = "pos" if c >= 0 else "neg"
    sign = "+" if c >= 0 else ""
    return f'<span class="{cls}">{sign}{c:.2f}%</span>'


def fmt_mcap(s):
    m = s.get("marketCap")
    if not m:
        return "—"
    if m >= 1e12:
        return f"${m/1e12:.2f}T"
    if m >= 1e9:
        return f"${m/1e9:.1f}B"
    return f"${m/1e6:.0f}M"


def date_only(iso):
    return (iso or "")[:10]


def spark_svg(spark):
    if not spark or len(spark) < 2:
        return ""
    lo, hi = min(spark), max(spark)
    span = (hi - lo) or 1
    w, h = 720, 120
    pts = " ".join(
        f"{i*(w/(len(spark)-1)):.1f},{h-6-((v-lo)/span)*(h-12):.1f}"
        for i, v in enumerate(spark)
    )
    return (f'<svg viewBox="0 0 {w} {h}" width="100%" height="120" role="img" '
            f'aria-label="Recent price trend"><polyline points="{pts}" fill="none" '
            f'stroke="#93c5fd" stroke-width="2"/></svg>')


def stock_page(s, data, related):
    t = s["ticker"]
    score = s["score"]
    zlabel, zcolor = zone(score)
    cluster = CLUSTER_EN.get(s.get("cluster"), s.get("cluster") or "")
    sector = SECTOR_EN.get(s.get("sectorLabel"), s.get("sectorLabel") or "")
    as_of = date_only(s.get("asOf"))
    generated = data.get("generatedAt", "")
    market = data.get("market") or {}
    mzone, _ = zone(market["score"]) if market.get("score") is not None else ("", "")
    canonical = f"{BASE_URL}/stocks/{t}/"
    title = f"{t} Fear and Greed Index Today: {score:.1f} ({zlabel}) | STOCK UNIVERSE"
    desc = (f"{t} fear and greed index today is {score:.1f} ({zlabel}). "
            f"Price {fmt_price(s)}, sector sentiment {s.get('sectorScore')} ({sector}). "
            f"Daily-updated sentiment score with momentum, RSI, 52-week position and more.")

    comp_rows = ""
    for c in s.get("components") or []:
        name, what = COMPONENT_EN.get(c["key"], (c["key"], ""))
        comp_rows += (
            f"<tr><td><strong>{esc(name)}</strong><br><span class=\"muted\">{esc(what)}</span></td>"
            f"<td class=\"num\">{c['weight']}%</td>"
            f"<td><div class=\"bar\"><i style=\"width:{max(0,min(100,c['score'])):.0f}%\"></i></div></td>"
            f"<td class=\"num\">{c['score']:.1f}</td></tr>\n"
        )

    quality_html = ""
    q = s.get("quality")
    if q:
        rows = "".join(
            f"<tr><td>{esc(QUALITY_EN.get(c['key'], c['key']))}</td>"
            f"<td><div class=\"bar\"><i style=\"width:{max(0,min(100,c['score'] or 0)):.0f}%\"></i></div></td>"
            f"<td class=\"num\">{c['score']:.0f}</td></tr>\n"
            for c in q.get("categories") or [] if c.get('score') is not None
        )
        highlights = " · ".join(
            f"{esc(HIGHLIGHT_EN.get(h['label'], h['label']))} {esc(highlight_value(h['value']))}"
            for h in q.get("highlights") or []
        )
        quality_html = f"""
<h2>{t} company quality score: {q['score']:.1f} (grade {esc(q.get('grade',''))})</h2>
<p class="muted">Fundamental quality from SEC filings (trailing four quarters), scored separately from sentiment.
{f'Highlights: {highlights}.' if highlights else ''}</p>
<table><tr><th>Category</th><th></th><th class="num">Score</th></tr>{rows}</table>
"""

    hist = (s.get("scoreHistory") or [])[-6:]
    hist_html = ""
    if hist:
        items = "".join(
            f"<tr><td>{esc(h['date'])}</td><td class=\"num\">{h['score']:.1f}</td>"
            f"<td>{zone(h['score'])[0]}</td></tr>\n" for h in hist
        )
        hist_html = f"""
<h2>Recent {t} sentiment history</h2>
<table><tr><th>Date</th><th class="num">Score</th><th>Zone</th></tr>{items}</table>
"""

    rel_items = "".join(
        f'<li><a href="../{r["ticker"]}/">{r["ticker"]}</a> '
        f'<span class="muted">{r["score"]:.1f} · {zone(r["score"])[0]}</span></li>\n'
        for r in related
    )

    rel = s.get("reliability") or {}
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}</title>
<meta name="description" content="{esc(desc)}">
<link rel="canonical" href="{canonical}">
<meta property="og:title" content="{esc(title)}">
<meta property="og:description" content="{esc(desc)}">
<meta property="og:type" content="website">
<meta property="og:url" content="{canonical}">
<style>{CSS}</style>
</head>
<body>
<div class="wrap">
<header class="site"><a href="../../">STOCK UNIVERSE</a> · <a href="../">All stocks</a></header>
<h1>{t} Fear and Greed Index Today</h1>
<p class="sub">{esc(cluster)} · {esc(sector)} sector · Price as of {esc(as_of)}</p>

<div class="scorebox">
<div class="bignum" style="color:{zcolor}">{score:.1f}</div>
<div class="zone" style="color:{zcolor}">{zlabel}</div>
<div class="gauge"><div class="marker" style="left:{max(0,min(100,score)):.1f}%"></div></div>
<div class="scale"><span>0 Extreme Fear</span><span>50 Neutral</span><span>100 Extreme Greed</span></div>
</div>

<div class="grid">
<div class="card"><div class="k">Price</div><div class="v">{fmt_price(s)}</div></div>
<div class="card"><div class="k">Daily change</div><div class="v">{fmt_change(s)}</div></div>
<div class="card"><div class="k">Market cap</div><div class="v">{fmt_mcap(s)}</div></div>
<div class="card"><div class="k">Stock sentiment</div><div class="v">{s.get('stockScore')}</div></div>
<div class="card"><div class="k">Sector sentiment ({esc(s.get('sectorTicker') or '')})</div><div class="v">{s.get('sectorScore')}</div></div>
{f'<div class="card"><div class="k">S&amp;P 500 (SPY) sentiment</div><div class="v">{market["score"]:.1f} · {mzone}</div></div>' if market.get('score') is not None else ''}
</div>

{spark_svg(s.get('spark'))}

<h2>How the {t} fear and greed score is calculated</h2>
<p>The score runs from 0 (extreme fear) to 100 (extreme greed). Six components are
weighted into a stock sentiment score, then blended with sector ETF sentiment:
<strong>final score = stock sentiment × 0.8 + sector sentiment × 0.2</strong>.
Zones: below 25 Extreme Fear, 25–44 Fear, 45–55 Neutral, 56–74 Greed, 75 and above Extreme Greed.</p>
<table><tr><th>Component</th><th class="num">Weight</th><th></th><th class="num">Score</th></tr>
{comp_rows}</table>
{quality_html}
{hist_html}
<h2>Related stocks</h2>
<ul class="related">
{rel_items}</ul>
<p><a href="../../">Explore the full STOCK UNIVERSE map</a> — 132 US stocks as planets,
colored by fear and greed sentiment.</p>

<footer>
<p>Data updated {esc(generated)} (UTC). Prices from public market data; fundamentals from SEC EDGAR filings.
Data reliability score for {t}: {esc(rel.get('score','—'))}/100.</p>
<p>This page is for information only and is not investment advice or a recommendation to buy or sell any security.
Sentiment scores describe recent price behavior, not future returns.</p>
</footer>
</div>
</body>
</html>
"""


def index_page(stocks, data):
    rows = ""
    for s in sorted(stocks, key=lambda x: x["ticker"]):
        zlabel, zcolor = zone(s["score"])
        rows += (f'<tr><td><a href="{s["ticker"]}/"><strong>{s["ticker"]}</strong></a></td>'
                 f'<td>{esc(CLUSTER_EN.get(s.get("cluster"), s.get("cluster") or ""))}</td>'
                 f'<td class="num">{fmt_price(s)}</td>'
                 f'<td class="num" style="color:{zcolor}"><strong>{s["score"]:.1f}</strong></td>'
                 f'<td>{zlabel}</td></tr>\n')
    title = "Stock Fear and Greed Index by Ticker | STOCK UNIVERSE"
    desc = (f"Fear and greed index for {len(stocks)} US stocks, updated daily. "
            "Sentiment scores from momentum, RSI, 52-week position, relative strength, volatility and volume.")
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}</title>
<meta name="description" content="{esc(desc)}">
<link rel="canonical" href="{BASE_URL}/stocks/">
<style>{CSS}</style>
</head>
<body>
<div class="wrap">
<header class="site"><a href="../">STOCK UNIVERSE</a></header>
<h1>Stock Fear and Greed Index by Ticker</h1>
<p class="sub">{len(stocks)} US stocks · updated {esc(date_only(data.get('generatedAt')))} · 0 = extreme fear, 100 = extreme greed</p>
<table><tr><th>Ticker</th><th>Industry</th><th class="num">Price</th><th class="num">Score</th><th>Zone</th></tr>
{rows}</table>
<footer><p>For information only, not investment advice. <a href="../">Back to the STOCK UNIVERSE map</a>.</p></footer>
</div>
</body>
</html>
"""


def main():
    with open(os.path.join(ROOT, "data.json"), encoding="utf-8") as f:
        data = json.load(f)
    stocks = [s for s in data["stocks"] if s.get("ticker") and s.get("score") is not None]
    stocks_dir = os.path.join(ROOT, "stocks")
    os.makedirs(stocks_dir, exist_ok=True)

    # Remove pages for tickers no longer tracked.
    keep = {s["ticker"] for s in stocks}
    for name in os.listdir(stocks_dir):
        path = os.path.join(stocks_dir, name)
        if os.path.isdir(path) and name not in keep:
            shutil.rmtree(path)

    for s in stocks:
        related = [r for r in stocks if r["ticker"] != s["ticker"]
                   and r.get("cluster") == s.get("cluster")]
        if len(related) < 8:
            related += [r for r in stocks if r["ticker"] != s["ticker"]
                        and r.get("galaxy") == s.get("galaxy") and r not in related]
        related = related[:8]
        page_dir = os.path.join(stocks_dir, s["ticker"])
        os.makedirs(page_dir, exist_ok=True)
        with open(os.path.join(page_dir, "index.html"), "w", encoding="utf-8") as f:
            f.write(stock_page(s, data, related))

    with open(os.path.join(stocks_dir, "index.html"), "w", encoding="utf-8") as f:
        f.write(index_page(stocks, data))

    lastmod = date_only(data.get("generatedAt")) or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    urls = [f"{BASE_URL}/", f"{BASE_URL}/stocks/"] + \
           [f"{BASE_URL}/stocks/{s['ticker']}/" for s in sorted(stocks, key=lambda x: x["ticker"])]
    sitemap = ['<?xml version="1.0" encoding="UTF-8"?>',
               '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for u in urls:
        sitemap.append(f"  <url><loc>{u}</loc><lastmod>{lastmod}</lastmod>"
                       f"<changefreq>daily</changefreq></url>")
    sitemap.append("</urlset>")
    with open(os.path.join(ROOT, "sitemap.xml"), "w", encoding="utf-8") as f:
        f.write("\n".join(sitemap) + "\n")

    with open(os.path.join(ROOT, "robots.txt"), "w", encoding="utf-8") as f:
        f.write(f"User-agent: *\nAllow: /\n\nSitemap: {BASE_URL}/sitemap.xml\n")

    print(f"Generated {len(stocks)} stock pages + index, sitemap ({len(urls)} URLs), robots.txt")


if __name__ == "__main__":
    main()
