#!/usr/bin/env python3
"""Generate static English SEO pages from data.json.

Creates en/index.html (English home), stocks/<TICKER>/index.html for every
stock, a stocks/index.html listing, sitemap.xml and robots.txt. Pure standard
library, no JS rendering: every value is baked into the HTML so search
engines can read it. (The only inline JS is an onerror handler that swaps a
broken logo image for a ticker-initial fallback.)
Run after update_data.py:  python3 build_pages.py
"""
import html
import json
import os
import re
import shutil
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
BASE_URL = "https://lever-point.github.io/stock-universe"

ZONE = [
    (25, "Extreme Fear", "#5b9dff"),
    (45, "Fear", "#8fbcff"),
    (56, "Neutral", "#c0c6d4"),
    (75, "Greed", "#ff8a7a"),
    (101, "Extreme Greed", "#ff6b5e"),
]

# English galaxy names keyed by the stable galaxy "key" in data.json, so a
# renamed Korean label never leaks into the English pages.
GALAXY_EN = {
    "semiconductor": "Semiconductors",
    "ai": "AI & Software",
    "space": "Space & Defense",
    "power": "Power & Energy",
    "bio": "Biotech & Healthcare",
    "finance": "Financials",
    "consumer": "Consumer & Industrials",
    "materials": "Materials & Resources",
}

COMPONENT_EN = {
    "momentum": ("Momentum", "Price vs. its 125-day moving average"),
    "rsi": ("RSI", "RSI(14), Wilder smoothing"),
    "pos52": ("52-week position", "Where the price sits in its 52-week range"),
    "rs": ("Relative strength", "63-day return minus SPY's 63-day return"),
    "volatility": ("Volatility", "20-day vs. 120-day return volatility"),
    "volume": ("Volume sentiment", "Share of volume on up days, last 20 days"),
}

CLUSTER_EN = {
    "아날로그·전력반도체": "Analog & Power Semiconductors",
    "보험·자산운용": "Insurance & Asset Management",
    "거래소·금융데이터": "Exchanges & Financial Data",
    "여행·레저": "Travel & Leisure",
    "주택·건설": "Housing & Construction",
    "화학·철강": "Chemicals & Steel",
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
:root{color-scheme:dark;--bg:#05070f;--panel:#0b1020cc;--panel-solid:#0b1020;
--fear:#5b9dff;--greed:#ff6b5e;--gold:#e8c476;--text:#e8ecf6;--muted:#9aa7c2;
--border:rgba(130,150,205,.20)}
*{box-sizing:border-box}
body{margin:0;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;
color:var(--text);line-height:1.6;background-color:var(--bg);
/* Starfield: layered radial-gradient dot tiles, CSS only, kept dim for eye comfort */
background-image:
radial-gradient(600px 380px at 88% -6%,rgba(91,157,255,.10),transparent 62%),
radial-gradient(520px 360px at -8% 34%,rgba(232,196,118,.05),transparent 62%),
radial-gradient(1.2px 1.2px at 24px 36px,rgba(255,255,255,.62) 50%,transparent 52%),
radial-gradient(1px 1px at 148px 108px,rgba(190,214,255,.5) 50%,transparent 52%),
radial-gradient(1px 1px at 86px 196px,rgba(255,255,255,.42) 50%,transparent 52%),
radial-gradient(1.5px 1.5px at 262px 64px,rgba(255,240,205,.5) 50%,transparent 52%),
radial-gradient(1px 1px at 330px 238px,rgba(255,255,255,.36) 50%,transparent 52%),
radial-gradient(1px 1px at 52px 318px,rgba(190,214,255,.4) 50%,transparent 52%),
radial-gradient(1.8px 1.8px at 448px 156px,rgba(255,255,255,.5) 50%,transparent 52%),
radial-gradient(1px 1px at 196px 452px,rgba(255,255,255,.3) 50%,transparent 52%);
background-size:auto,auto,220px 220px,220px 220px,220px 220px,340px 340px,340px 340px,340px 340px,540px 540px,540px 540px;
background-attachment:fixed}
.wrap{max-width:780px;margin:0 auto;padding:24px 20px 64px}
a{color:#a8c8ff}
header.site{display:flex;flex-wrap:wrap;gap:6px 14px;align-items:baseline;font-size:14px;color:var(--muted);margin-bottom:28px}
header.site a{color:var(--text);text-decoration:none}
header.site .brand{font-weight:800;letter-spacing:.08em}
header.site .brand i{font-style:normal;color:var(--gold)}
header.site nav{display:flex;gap:14px;margin-left:auto}
header.site nav a{color:var(--muted)}
header.site nav a:hover{color:var(--text)}
h1{font-size:30px;line-height:1.25;margin:0 0 8px}
h2{font-size:20px;margin:36px 0 12px}
.title-row{display:flex;align-items:center;gap:16px;margin-bottom:4px}
.title-row h1{margin:0}
.sub{color:var(--muted);margin:0 0 24px}
/* Logos: circular mask on a dark ring, never a white square. The initial
   letter sits behind the image and is revealed if the image fails to load. */
.logo{position:relative;display:inline-flex;flex:none;align-items:center;justify-content:center;
width:28px;height:28px;border-radius:50%;background:#141c33;color:var(--gold);
font-weight:700;font-size:12px;line-height:1;vertical-align:middle;
box-shadow:0 0 0 2px var(--panel-solid),0 0 0 3px rgba(232,196,118,.32)}
.logo img{position:absolute;inset:0;width:100%;height:100%;border-radius:50%;
object-fit:cover;background:#dfe6f5}
.logo.lg{width:56px;height:56px;font-size:24px;box-shadow:0 0 0 3px var(--panel-solid),0 0 0 4px rgba(232,196,118,.4),0 0 22px rgba(91,157,255,.18)}
.logo.sm{width:24px;height:24px;font-size:11px}
.scorebox{background:var(--panel);border:1px solid var(--border);border-radius:16px;padding:24px;text-align:center;box-shadow:0 0 44px rgba(91,157,255,.07)}
.bignum{font-size:64px;font-weight:800;line-height:1}
.zone{font-size:20px;font-weight:700;margin-top:6px}
.gauge{position:relative;height:14px;border-radius:7px;margin:20px 0 8px;background:linear-gradient(90deg,#5b9dff 0%,#8fbcff 35%,#c0c6d4 50%,#ff8a7a 68%,#ff6b5e 100%)}
.marker{position:absolute;top:-4px;width:4px;height:22px;background:#fff;border-radius:2px;transform:translateX(-50%);box-shadow:0 0 8px rgba(255,255,255,.65)}
.scale{display:flex;justify-content:space-between;font-size:12px;color:var(--muted)}
.tablewrap{overflow-x:auto}
table{width:100%;border-collapse:collapse;margin:12px 0}
th,td{text-align:left;padding:8px 10px;border-bottom:1px solid var(--border);font-size:15px}
th{color:var(--muted);font-weight:600}
td.num,th.num{text-align:right;white-space:nowrap}
.tickcell{display:inline-flex;align-items:center;gap:10px;text-decoration:none}
.bar{height:8px;background:rgba(130,150,205,.22);border-radius:4px;min-width:90px}
.bar i{display:block;height:8px;border-radius:4px;background:var(--fear)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin:16px 0}
.card{background:var(--panel);border:1px solid var(--border);border-radius:12px;padding:14px}
.card .k{font-size:12px;color:var(--muted);text-transform:uppercase;letter-spacing:.05em}
.card .v{font-size:20px;font-weight:700;margin-top:2px}
.galaxies{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px;margin:16px 0}
.galaxy{background:var(--panel);border:1px solid var(--border);border-radius:12px;padding:14px}
.galaxy .name{font-weight:700}
.galaxy .gscore{font-size:28px;font-weight:800;line-height:1.2}
.galaxy .meta{font-size:13px;color:var(--muted)}
ul.related{list-style:none;padding:0;display:grid;grid-template-columns:repeat(auto-fill,minmax(168px,1fr));gap:10px}
ul.related li{background:var(--panel);border:1px solid var(--border);border-radius:10px;padding:10px 12px}
ul.related a{display:flex;align-items:center;gap:9px;text-decoration:none;font-weight:700;color:var(--text)}
ul.rank{list-style:none;padding:0;margin:12px 0;background:var(--panel);border:1px solid var(--border);border-radius:14px;overflow:hidden}
ul.rank li+li{border-top:1px solid var(--border)}
ul.rank a{display:flex;align-items:center;gap:12px;padding:11px 14px;text-decoration:none;color:var(--text)}
ul.rank a:hover{background:rgba(91,157,255,.06)}
.rank .rt{flex:1;min-width:0;font-weight:700;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.rank .rt .muted{font-weight:400}
.rank .rs{font-weight:800;white-space:nowrap}
.rank .rq{color:var(--muted);font-size:13px;white-space:nowrap}
.muted{color:var(--muted);font-size:14px}
details.fold{margin:18px 0;border:1px solid var(--border);border-radius:12px;background:var(--panel);padding:4px 16px}
details.fold summary{cursor:pointer;padding:12px 0;font-weight:700;color:var(--muted);font-size:15px}
details.fold summary:hover{color:var(--text)}
.searchbox{margin:0 0 18px;position:relative}
.searchbox svg{position:absolute;left:18px;top:50%;transform:translateY(-50%);width:22px;height:22px;color:var(--muted);pointer-events:none}
.searchbox input{width:100%;font-size:18px;padding:16px 18px 16px 52px;border-radius:14px;border:1px solid var(--border);background:var(--panel);color:var(--text);outline:none}
.searchbox input:focus{border-color:var(--fear)}
.searchbox input::placeholder{color:var(--muted)}
.noresult{display:none;color:var(--muted);padding:20px 4px}
footer{margin-top:48px;border-top:1px solid var(--border);padding-top:16px;color:var(--muted);font-size:13px}
.pos{color:#4ade80}.neg{color:#ff8a7a}
@media (max-width:560px){
h1{font-size:25px}.bignum{font-size:52px}.logo.lg{width:46px;height:46px;font-size:20px}
th,td{padding:8px 6px;font-size:14px}.col-industry{display:none}
.rank .rt .muted{display:none}.wrap{padding:18px 14px 48px}}
"""


def zone(score):
    for limit, label, color in ZONE:
        if score < limit:
            return label, color
    return ZONE[-1][1], ZONE[-1][2]


def esc(x):
    return html.escape(str(x), quote=True)


HANGUL = re.compile(r"[가-힣]")


def en_label(mapping, value, fallback=""):
    """English label for a Korean data value; never leak unmapped Korean
    (e.g. a newly added cluster) into the English pages."""
    if value in mapping:
        return mapping[value]
    if value and not HANGUL.search(str(value)):
        return str(value)
    return fallback


def galaxy_en(key):
    if key in GALAXY_EN:
        return GALAXY_EN[key]
    return str(key or "").replace("-", " ").replace("_", " ").title() or "Galaxy"


def logo_html(s, size=""):
    """Circular logo with a ticker-initial fallback behind it. If the image
    fails to load, onerror removes it and the initial shows instead."""
    t = s["ticker"]
    px = {"lg": 56, "sm": 24}.get(size, 28)
    cls = f"logo {size}".strip()
    img = ""
    if s.get("logoUrl"):
        img = (f'<img src="{esc(s["logoUrl"])}" alt="{esc(t)} logo" width="{px}" height="{px}" '
               f'loading="lazy" decoding="async" onerror="this.remove()">')
    return (f'<span class="{cls}"><span aria-hidden="true">{esc(t[:1])}</span>{img}</span>')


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
            f'stroke="#5b9dff" stroke-width="2"/></svg>')


def badge_svg(s):
    """Embeddable static badge (backlink device): ticker, score, zone, date.
    Regenerated daily by build_pages.py alongside the stock page."""
    t = s["ticker"]
    score = s["score"]
    zlabel, zcolor = zone(score)
    as_of = date_only(s.get("asOf"))
    name_en = (s.get("nameEn") or "")[:34]
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="340" height="104" viewBox="0 0 340 104" role="img" aria-label="{esc(t)} fear and greed {score:.1f} {esc(zlabel)}">
<rect width="340" height="104" rx="16" fill="#0b1020"/>
<rect x="1" y="1" width="338" height="102" rx="15" fill="none" stroke="{zcolor}" stroke-opacity=".55"/>
<circle cx="34" cy="38" r="17" fill="{zcolor}" fill-opacity=".18" stroke="{zcolor}" stroke-width="2"/>
<text x="34" y="44" text-anchor="middle" font-family="Arial,sans-serif" font-size="13" font-weight="700" fill="{zcolor}">{esc(t[:2])}</text>
<text x="62" y="34" font-family="Arial,sans-serif" font-size="17" font-weight="700" fill="#e8ecf6">{esc(t)} · {esc(name_en)}</text>
<text x="62" y="58" font-family="Arial,sans-serif" font-size="15" fill="#9aa7c2">Fear &amp; Greed <tspan font-size="21" font-weight="800" fill="{zcolor}">{score:.1f}</tspan> {esc(zlabel)}</text>
<text x="62" y="82" font-family="Arial,sans-serif" font-size="11" fill="#6b7690">STOCK UNIVERSE · as of {esc(as_of)} · not investment advice</text>
</svg>
"""


def stock_page(s, data, related, total):
    t = s["ticker"]
    score = s["score"]
    zlabel, zcolor = zone(score)
    cluster = en_label(CLUSTER_EN, s.get("cluster"), galaxy_en(s.get("galaxy")))
    sector = en_label(SECTOR_EN, s.get("sectorLabel"))
    as_of = date_only(s.get("asOf"))
    generated = data.get("generatedAt", "")
    market = data.get("market") or {}
    mzone, _ = zone(market["score"]) if market.get("score") is not None else ("", "")
    canonical = f"{BASE_URL}/stocks/{t}/"
    name_en = s.get("nameEn") or ""
    name_ko = s.get("name") or ""
    title = (f"{name_en} ({t}) Fear and Greed Index Today: {score:.1f} ({zlabel})"
             f" | STOCK UNIVERSE" if name_en else
             f"{t} Fear and Greed Index Today: {score:.1f} ({zlabel}) | STOCK UNIVERSE")
    desc = (f"{name_en or t} ({t}{f', {name_ko}' if name_ko else ''}) fear and greed "
            f"index today is {score:.1f} ({zlabel}), score as of {as_of}. "
            f"Price {fmt_price(s)}, sector sentiment {s.get('sectorScore')}"
            f"{f' ({sector})' if sector else ''}. "
            f"Daily-updated sentiment score with momentum, RSI, 52-week position and more.")
    sub_parts = ([name_en] if name_en else []) + ([name_ko] if name_ko else []) + \
        [cluster] + ([f"{sector} sector"] if sector else []) + \
        [f"Score and price as of {as_of}"]

    comp_rows = ""
    for c in s.get("components") or []:
        name, what = COMPONENT_EN.get(c["key"], (c["key"], ""))
        comp_rows += (
            f"<tr><td><strong>{esc(name)}</strong><br><span class=\"muted\">{esc(what)}</span></td>"
            f"<td class=\"num\">{c['weight']}%</td>"
            f"<td><div class=\"bar\"><i style=\"width:{max(0,min(100,c['score'])):.0f}%\"></i></div></td>"
            f"<td class=\"num\">{c['score']:.1f}</td></tr>\n"
        )

    # Quality-missing stocks consistently show a "not yet evaluated" section
    # rather than silently omitting it.
    q = s.get("quality")
    if not q or q.get("score") is None:
        period = (s.get("reliability") or {}).get("financialPeriod")
        quality_html = f"""
<p class="muted">Company quality: not evaluated — core SEC financial data is
missing or too old{f' (latest financial period {esc(period)})' if period else ''}.
No score is shown rather than estimating from stale data.</p>
"""
    else:
        rows = "".join(
            f"<tr><td>{esc(QUALITY_EN.get(c['key'], c['key']))}</td>"
            f"<td><div class=\"bar\"><i style=\"width:{max(0,min(100,c['score'] or 0)):.0f}%\"></i></div></td>"
            f"<td class=\"num\">{c['score']:.0f}</td></tr>\n"
            for c in q.get("categories") or [] if c.get('score') is not None
        )
        highlights = " · ".join(
            f"{esc(label)} {esc(value)}"
            for h in q.get("highlights") or []
            for label, value in [(en_label(HIGHLIGHT_EN, h["label"]),
                                  highlight_value(h["value"]))]
            if label and not HANGUL.search(value)
        )
        quality_html = f"""
<h2>Company quality: {q['score']:.1f} <span class="muted">(grade {esc(q.get('grade',''))})</span></h2>
<details class="fold"><summary>Quality breakdown</summary>
<p class="muted">From SEC filings ({'latest annual report' if q.get('method') == 'annual' else 'trailing four quarters'}{f", period ending {esc(q.get('periodEnd'))}" if q.get('periodEnd') else ''}), scored separately from sentiment.
{f'Highlights: {highlights}.' if highlights else ''}</p>
<div class="tablewrap"><table><tr><th>Category</th><th></th><th class="num">Score</th></tr>{rows}</table></div>
</details>
"""

    hist = (s.get("scoreHistory") or [])[-6:]
    hist_html = ""
    if hist:
        items = "".join(
            f"<tr><td>{esc(h['date'])}</td><td class=\"num\">{h['score']:.1f}</td>"
            f"<td>{zone(h['score'])[0]}</td></tr>\n" for h in hist
        )
        hist_html = f"""
<details class="fold"><summary>Recent sentiment history</summary>
<div class="tablewrap"><table><tr><th>Date</th><th class="num">Score</th><th>Zone</th></tr>{items}</table></div>
</details>
"""

    rel_items = "".join(
        f'<li><a href="../{r["ticker"]}/">{logo_html(r, "sm")}'
        f'<span>{r["ticker"]} <span class="muted">{r["score"]:.1f} · {zone(r["score"])[0]}</span></span></a></li>\n'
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
{f'<meta property="og:image" content="{esc(s["logoUrl"])}">' if s.get("logoUrl") else ""}
<style>{CSS}</style>
</head>
<body>
<div class="wrap">
<header class="site"><a class="brand" href="../../en/">STOCK <i>UNIVERSE</i></a><nav><a href="../">All stocks</a><a href="../../" hreflang="ko">Korean</a></nav></header>
<div class="title-row">{logo_html(s, "lg")}<h1>{esc(name_en + " (" + t + ")" if name_en else t)} Fear and Greed Index Today</h1></div>
<p class="sub">{esc(" · ".join(sub_parts))}</p>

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

<details class="fold"><summary>How this score is calculated</summary>
<p class="muted">0 = extreme fear, 100 = extreme greed. Six components form the stock sentiment
score, blended with sector ETF sentiment:
<strong>final = stock × 0.8 + sector × 0.2</strong>.
Zones: &lt;25 Extreme Fear, 25–44 Fear, 45–55 Neutral, 56–74 Greed, 75+ Extreme Greed.</p>
<div class="tablewrap"><table><tr><th>Component</th><th class="num">Weight</th><th></th><th class="num">Score</th></tr>
{comp_rows}</table></div>
</details>
{quality_html}
{hist_html}
<h2>Embed this badge</h2>
<p class="muted">Paste this HTML into a blog or site. The badge updates daily and links back to this page.</p>
<p><a href="{canonical}"><img src="badge.svg" alt="{esc(t)} fear and greed index badge" width="340" height="104" loading="lazy"></a></p>
<textarea readonly rows="3" style="width:100%;background:#0b1020;color:#c9d4ea;border:1px solid var(--border);border-radius:10px;padding:10px;font-size:12.5px" onclick="this.select()">&lt;a href="{canonical}"&gt;&lt;img src="{canonical}badge.svg" alt="{esc(t)} fear and greed index" width="340" height="104"&gt;&lt;/a&gt;</textarea>
<h2>Related stocks</h2>
<ul class="related">
{rel_items}</ul>
<footer>
<p>Updated {esc(generated)} (UTC) · Prices: public market data · Fundamentals: SEC EDGAR ·
Reliability {esc(rel.get('score','—'))}/100 · <a href="../../en/">All {total} stocks</a></p>
<p>For information only — not investment advice.</p>
</footer>
</div>
</body>
</html>
"""


def index_page(stocks, data):
    rows = ""
    for s in sorted(stocks, key=lambda x: x["ticker"]):
        zlabel, zcolor = zone(s["score"])
        industry = en_label(CLUSTER_EN, s.get("cluster"), galaxy_en(s.get("galaxy")))
        search_key = esc(f'{s["ticker"]} {s.get("name","")} {s.get("nameEn","")} {industry}'.lower())
        rows += (f'<tr data-search="{search_key}"><td><a class="tickcell" href="{s["ticker"]}/">{logo_html(s)}'
                 f'<strong>{s["ticker"]}</strong> <span class="muted">{esc(s.get("nameEn") or "")}</span></a></td>'
                 f'<td class="col-industry">{esc(industry)}</td>'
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
<meta property="og:title" content="{esc(title)}">
<meta property="og:description" content="{esc(desc)}">
<meta property="og:type" content="website">
<meta property="og:url" content="{BASE_URL}/stocks/">
<style>{CSS}</style>
</head>
<body>
<div class="wrap">
<header class="site"><a class="brand" href="../en/">STOCK <i>UNIVERSE</i></a><nav><a href="../en/">Home</a><a href="../" hreflang="ko">Korean</a></nav></header>
<h1>Stock Fear and Greed Index by Ticker</h1>
<p class="sub">{len(stocks)} US stocks · updated {esc(date_only(data.get('generatedAt')))} · 0 = extreme fear, 100 = extreme greed</p>
<div class="searchbox"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/><line x1="16.5" y1="16.5" x2="21" y2="21"/></svg><input id="q" type="search" inputmode="search" autocomplete="off"
placeholder="Search ticker or company — e.g. NVDA, Nvidia" aria-label="Search by ticker or company name"></div>
<p class="noresult" id="noresult">No matching stock.</p>
<div class="tablewrap"><table id="stocks"><tr><th>Ticker</th><th class="col-industry">Industry</th><th class="num">Price</th><th class="num">Score</th><th>Zone</th></tr>
{rows}</table></div>
<footer><p>For information only — not investment advice.</p></footer>
</div>
<script>
(function(){{var q=document.getElementById('q'),rows=document.querySelectorAll('#stocks tr[data-search]'),none=document.getElementById('noresult');
q.addEventListener('input',function(){{var v=q.value.trim().toLowerCase(),shown=0;
rows.forEach(function(r){{var hit=!v||r.getAttribute('data-search').indexOf(v)>-1;r.style.display=hit?'':'none';if(hit)shown++;}});
none.style.display=shown?'none':'block';}});}})();
</script>
</body>
</html>
"""


def en_page(stocks, data):
    """Static English home page (/en/): intro, market score, galaxy summary,
    deepest-fear and highest-quality lists. All values baked in, no JS."""
    market = data.get("market") or {}
    galaxies = [g for g in data.get("galaxies") or [] if g.get("score") is not None]
    evaluated = [s for s in stocks if (s.get("quality") or {}).get("score") is not None]
    updated = date_only(data.get("generatedAt"))

    market_html = ""
    if market.get("score") is not None:
        mzlabel, mzcolor = zone(market["score"])
        market_html = f"""
<h2>S&amp;P 500 (SPY) fear and greed index today</h2>
<div class="scorebox">
<div class="bignum" style="color:{mzcolor}">{market["score"]:.1f}</div>
<div class="zone" style="color:{mzcolor}">{mzlabel}</div>
<div class="gauge"><div class="marker" style="left:{max(0, min(100, market["score"])):.1f}%"></div></div>
<div class="scale"><span>0 Extreme Fear</span><span>50 Neutral</span><span>100 Extreme Greed</span></div>
<p class="muted">SPY {fmt_price(market)} ({fmt_change(market)}) · price as of {esc(date_only(market.get("asOf")))}</p>
</div>
"""

    galaxy_cards = ""
    for g in sorted(galaxies, key=lambda x: x["score"]):
        gzlabel, gzcolor = zone(g["score"])
        count = sum(1 for s in stocks if s.get("galaxy") == g.get("key"))
        galaxy_cards += f"""<div class="galaxy">
<div class="name">{esc(galaxy_en(g.get("key")))}</div>
<div class="gscore" style="color:{gzcolor}">{g["score"]:.1f}</div>
<div class="meta">{gzlabel} · {count} stocks<br>Proxy {esc(g.get("proxyTicker") or "—")} ({fmt_change(g)})</div>
</div>
"""

    def rank_list(rows, right):
        items = ""
        for s in rows:
            cluster = en_label(CLUSTER_EN, s.get("cluster"), galaxy_en(s.get("galaxy")))
            items += (f'<li><a href="../stocks/{s["ticker"]}/">{logo_html(s)}'
                      f'<span class="rt">{s["ticker"]} <span class="muted">{esc(s.get("nameEn") or cluster)}</span></span>'
                      f'{right(s)}</a></li>\n')
        return f'<ul class="rank">\n{items}</ul>'

    def fear_right(s):
        zlabel, zcolor = zone(s["score"])
        q = (s.get("quality") or {}).get("score")
        quality = f'<span class="rq">Quality {q:.1f}</span>' if q is not None else ""
        return f'{quality}<span class="rs" style="color:{zcolor}">{s["score"]:.1f} · {zlabel}</span>'

    def quality_right(s):
        zlabel, zcolor = zone(s["score"])
        return (f'<span class="rq" style="color:{zcolor}">Sentiment {s["score"]:.1f} · {zlabel}</span>'
                f'<span class="rs" style="color:#e8c476">Quality {s["quality"]["score"]:.1f}</span>')

    fearful = sorted(stocks, key=lambda x: x["score"])[:10]
    best_quality = sorted(evaluated, key=lambda x: -x["quality"]["score"])[:10]

    title = "STOCK UNIVERSE — Stock Fear and Greed Index by Ticker"
    desc = (f"Explore {len(stocks)} US stocks as planets colored by fear and greed sentiment, "
            f"across {len(galaxies)} industry galaxies. Daily sentiment scores plus a separate "
            "fundamental quality score, built for contrarian long-term investors.")
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}</title>
<meta name="description" content="{esc(desc)}">
<link rel="canonical" href="{BASE_URL}/en/">
<link rel="alternate" hreflang="en" href="{BASE_URL}/en/">
<link rel="alternate" hreflang="ko" href="{BASE_URL}/">
<meta property="og:title" content="{esc(title)}">
<meta property="og:description" content="{esc(desc)}">
<meta property="og:type" content="website">
<meta property="og:url" content="{BASE_URL}/en/">
<style>{CSS}</style>
</head>
<body>
<div class="wrap">
<header class="site"><a class="brand" href="./">STOCK <i>UNIVERSE</i></a><nav><a href="../stocks/">All stocks</a><a href="../" hreflang="ko">Korean</a></nav></header>
<h1>Stock Fear and Greed Index, Mapped as a Universe</h1>
<p class="sub">{len(stocks)} US stocks · {len(galaxies)} galaxies · updated {esc(updated)}</p>
<p class="muted">Every stock is a planet: blue = fear, red = greed. Sentiment and company quality, scored separately.</p>
{market_html}
<h2>Galaxies by sentiment</h2>
<div class="galaxies">
{galaxy_cards}</div>

<h2>Deepest in the fear zone</h2>
{rank_list(fearful, fear_right)}

<h2>Highest company quality</h2>
{rank_list(best_quality, quality_right)}

<details class="fold"><summary>How the score works</summary>
<p class="muted">Six components — momentum vs. 125-day average, RSI, 52-week position, relative
strength vs. SPY, volatility, volume sentiment — blended with sector ETF sentiment:
<strong>final = stock × 0.8 + sector × 0.2</strong>.
Zones: &lt;25 Extreme Fear, 25–44 Fear, 45–55 Neutral, 56–74 Greed, 75+ Extreme Greed.
Quality is scored separately from SEC filings; {len(evaluated)} of {len(stocks)} stocks evaluated.</p>
</details>
<p><a href="../stocks/">Browse all {len(stocks)} stocks</a> ·
<a href="../" hreflang="ko">Interactive map (Korean)</a></p>

<footer>
<p>Updated {esc(data.get("generatedAt", ""))} (UTC) · Prices: public market data · Fundamentals: SEC EDGAR</p>
<p>For information only — not investment advice.</p>
</footer>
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
            f.write(stock_page(s, data, related, len(stocks)))
        with open(os.path.join(page_dir, "badge.svg"), "w", encoding="utf-8") as f:
            f.write(badge_svg(s))

    with open(os.path.join(stocks_dir, "index.html"), "w", encoding="utf-8") as f:
        f.write(index_page(stocks, data))

    en_dir = os.path.join(ROOT, "en")
    os.makedirs(en_dir, exist_ok=True)
    with open(os.path.join(en_dir, "index.html"), "w", encoding="utf-8") as f:
        f.write(en_page(stocks, data))

    lastmod = date_only(data.get("generatedAt")) or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    urls = [f"{BASE_URL}/", f"{BASE_URL}/en/", f"{BASE_URL}/stocks/"] + \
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

    print(f"Generated {len(stocks)} stock pages + stocks index + en home, "
          f"sitemap ({len(urls)} URLs), robots.txt")


if __name__ == "__main__":
    main()
