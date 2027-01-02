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
.search-results{display:none;margin:-6px 0 18px}
.search-results.open{display:block}
.extreme-grid{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin:16px 0}
.extreme-col{background:var(--panel);border:1px solid var(--border);border-radius:16px;padding:14px}
.extreme-col h3{margin:0 0 4px;font-size:16px}
.extreme-col .sub3{color:var(--muted);font-size:12.5px;margin:0 0 10px}
.extreme-col ul.rank{margin:0;background:none;border:none;border-radius:0}
.extreme-col ul.rank a{padding:9px 6px}
.share-btn{width:100%;margin-top:10px;padding:12px;border-radius:12px;border:1px solid rgba(232,196,118,.35);
background:rgba(232,196,118,.09);color:var(--gold);font:inherit;font-weight:800;cursor:pointer;min-height:46px}
.share-btn:active{background:rgba(232,196,118,.2)}
@media (max-width:560px){.extreme-grid{grid-template-columns:1fr}}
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


def share_line_en(s):
    """One English share-card line: ticker, English name, score, quality."""
    zlabel, _ = zone(s["score"])
    q = s.get("quality") or {}
    if q.get("score") is not None:
        quality = f"Quality {q.get('grade', '')} {q['score']:.1f}"
    else:
        quality = "Quality not evaluated"
    name = s.get("nameEn") or s.get("name") or ""
    return (f"{s['ticker']} {name} — Fear & Greed {s['score']:.1f} {zlabel}"
            f" · {quality}")


def extreme_share_text(kind, stocks, updated):
    """Threads share text for an extreme zone (fear <25 / greed >=75),
    mirroring the Korean main page's share card in English."""
    if kind == "fear":
        rows = sorted((s for s in stocks if s["score"] < 25),
                      key=lambda x: x["score"])[:5]
        title = "🔵 Extreme Fear planets"
    else:
        rows = sorted((s for s in stocks if s["score"] >= 75),
                      key=lambda x: -x["score"])[:5]
        title = "🔴 Extreme Greed planets"
    lines = [f"{title} TOP {len(rows)} (as of {updated})", ""]
    for i, s in enumerate(rows, 1):
        lines.append(f"{i}. {share_line_en(s)}")
        lines.append(f"{BASE_URL}/stocks/{s['ticker']}/")
    lines += ["", "When others are afraid, we look at the stars — STOCK UNIVERSE",
              f"{BASE_URL}/en/",
              "Sentiment indicator only — not investment advice."]
    return "\n".join(lines)


def stock_share_text(s):
    """Threads share text for one stock page, mirroring the Korean detail
    sheet's share button in English."""
    sector = s.get("sectorScore")
    sector_line = ""
    if sector is not None:
        sector_line = (f"Sector sentiment {sector} {zone(sector)[0]}"
                       f" · Price {fmt_price(s)}\n")
    return (f"{share_line_en(s)} (as of {date_only(s.get('asOf'))})\n"
            f"{sector_line}"
            f"{BASE_URL}/stocks/{s['ticker']}/\n"
            "When others are afraid, we look at the stars — STOCK UNIVERSE\n"
            "Sentiment indicator only — not investment advice.")


COPY_JS = """
function copyShareText(text,btn){var done=function(){if(btn){var o=btn.textContent;
btn.textContent="Copied \\u2713";setTimeout(function(){btn.textContent=o;},1800);}};
if(navigator.clipboard&&navigator.clipboard.writeText){
navigator.clipboard.writeText(text).then(done,function(){fallback();});}else{fallback();}
function fallback(){var ta=document.createElement("textarea");ta.value=text;
ta.style.position="fixed";ta.style.opacity="0";document.body.appendChild(ta);ta.select();
try{document.execCommand("copy");done();}catch(e){prompt("Copy this text",text);}ta.remove();}}
"""


def js_json(obj):
    """JSON safe to inline in a <script> block."""
    return json.dumps(obj, ensure_ascii=False).replace("</", "<\\/")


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
<p><button class="share-btn" onclick="copyShareText(STOCK_SHARE,this)">Copy share card (for Threads)</button></p>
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
<script>var STOCK_SHARE={js_json(stock_share_text(s))};{COPY_JS}</script>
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


# ---------------------------------------------------------------------------
# English universe interface (en home): the universe IS the interface.
# Planets are baked into static HTML (crawler-readable, work without JS);
# JS only adds the preview sheet, search and share-card copying.
# ---------------------------------------------------------------------------
import math
from datetime import date, timedelta

SIGNAL_EN = {"revenue": "Revenue contract", "termination": "Contract terminated",
             "financing": "Financing", "issuance": "Share issuance",
             "acquisition": "Acquisition", "purchase": "Purchase commitment",
             "other": "Contract filing"}


def planet_size(market_cap):
    """Planet diameter from market cap (log scale), mirroring the Korean map."""
    if not market_cap:
        return 44
    return int(round(min(68, max(40, 40 + (math.log10(market_cap) - 9.5) * 7))))


def planet_brightness(volume_ratio):
    """Brightness from relative volume: quiet planets dim, busy ones glow."""
    if volume_ratio is None:
        return 1.0
    return round(min(1.25, max(0.72, 0.72 + volume_ratio * 0.35)), 2)


def _ref_date(data):
    try:
        return date.fromisoformat(date_only(data.get("generatedAt")))
    except ValueError:
        return date.today()


def recent_signal(s, data, kinds=("revenue", "termination")):
    """Most recent SEC business signal within 90 days of the data date.
    Only revenue contracts (green) and contract terminations (red) get a
    satellite badge; financing/issuance stay in lists and detail."""
    cutoff = (_ref_date(data) - timedelta(days=90)).isoformat()
    hits = [sig for sig in s.get("businessSignals") or []
            if (sig.get("date") or "") >= cutoff and sig.get("kind") in kinds]
    return max(hits, key=lambda x: x.get("date") or "") if hits else None


def is_watch(s):
    """Watch zone: fear (<35) + quality, sector sentiment 40-45.

    Not a candidate: excluded from the candidate count and from
    candidate history. The entry rule (sector >= 45) is unchanged.
    """
    q = s.get("quality") or {}
    score, sector = s.get("score"), s.get("sectorScore")
    return bool(not s.get("candidate") and score is not None and score < 35
                and sector is not None and 40 <= sector < 45
                and q.get("score") is not None)


def cap_cluster(rows, limit, per=2):
    """Top-display cluster cap: at most `per` rows per cluster.

    Selection only — the full candidate list elsewhere is untouched.
    Rows without a cluster are never capped against each other.
    """
    seen, out = {}, []
    for s in rows:
        if len(out) >= limit:
            break
        key = s.get("cluster") or s.get("ticker")
        if seen.get(key, 0) >= per:
            continue
        seen[key] = seen.get(key, 0) + 1
        out.append(s)
    return out


def planet_html(s, data, link=True):
    t = s["ticker"]
    zlabel, zcolor = zone(s["score"])
    size = planet_size(s.get("marketCap"))
    bright = planet_brightness(s.get("volumeRatio"))
    q = s.get("quality") or {}
    qgrade = q.get("grade") if q.get("score") is not None else None
    sig = recent_signal(s, data)
    satellite = ""
    if sig:
        icon = "!" if sig["kind"] == "termination" else "✦"
        cls = "negative" if sig["kind"] == "termination" else "positive"
        satellite = (f'<span class="satellite {cls}" title="{esc(SIGNAL_EN.get(sig["kind"], sig["kind"]))} '
                     f'{esc(sig.get("date") or "")} (SEC filing)">{icon}</span>')
    img = ""
    if s.get("logoUrl"):
        img = (f'<img src="{esc(s["logoUrl"])}" alt="" width="{size}" height="{size}" '
               f'loading="lazy" decoding="async" onerror="this.remove()">')
    cls = "planet candidate" if s.get("candidate") else (
        "planet overheat" if s["score"] >= 75 else
        "planet watch" if is_watch(s) else "planet")
    quality_txt = (f"Quality {qgrade} {q['score']:.1f}" if qgrade
                   else "Quality not evaluated")
    name_en = s.get("nameEn") or ""
    open_tag = (f'<a class="{cls}" href="../stocks/{t}/" data-ticker="{t}" '
                if link else f'<span class="{cls}" ')
    close_tag = "</a>" if link else "</span>"
    return (
        f'{open_tag}'
        f'style="--sz:{size}px;--glow:{zcolor};--bright:{bright}" '
        f'aria-label="{esc(t)} {esc(name_en)} fear and greed {s["score"]:.1f} {zlabel}, '
        f'{esc(quality_txt)}, as of {esc(date_only(s.get("asOf")))}">'
        f'<span class="orb"><span class="initial" aria-hidden="true">{esc(t[:2])}</span>{img}{satellite}</span>'
        f'<span class="tk">{t}</span>'
        f'<span class="sc" style="color:{zcolor}">{s["score"]:.1f}</span>'
        f'<span class="qg">{esc(qgrade) if qgrade else "—"}</span>'
        f'<span class="sr-only">{esc(name_en)} {zlabel} {esc(quality_txt)}'
        f'{" watch, not a candidate" if is_watch(s) else ""} '
        f'as of {esc(date_only(s.get("asOf")))}</span>{close_tag}')


EN_CSS = """
.wrap.wide{max-width:1120px;padding:0 16px 64px}
.sr-only{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
.hero{position:relative;margin:0 -16px;border-radius:0 0 28px 28px;overflow:hidden;background:#08101f}
.hero img.masters{display:block;width:100%;aspect-ratio:16/9;object-fit:cover;object-position:center 38%}
.hero .shade{position:absolute;inset:0;background:linear-gradient(180deg,rgba(5,7,15,.72),transparent 34%,transparent 52%,rgba(5,7,15,.92) 97%)}
.hero .top{position:absolute;top:0;left:0;right:0;padding:22px 20px 0;text-align:center}
.hero .brand{letter-spacing:.42em;font-size:12px;color:var(--gold);font-weight:700}
.hero h1{margin:8px 0 4px;font-size:clamp(27px,6vw,46px);line-height:1.15;font-weight:800;text-shadow:0 2px 24px #000}
.hero .slogan{color:#d7deee;font-size:clamp(14px,3.4vw,18px);text-shadow:0 1px 12px #000}
.masters-row{position:absolute;left:0;right:0;bottom:0;padding:0 12px 14px;display:grid;grid-template-columns:repeat(4,1fr);gap:6px;text-align:center}
.masters-row b{display:block;font-size:clamp(11px,2.8vw,14px)}
.masters-row span{display:block;color:var(--gold);font-size:clamp(10px,2.5vw,12px)}
.cta{display:flex;gap:10px;margin:16px 0 6px}
.cta a{flex:1;text-align:center;text-decoration:none;padding:15px 10px;border-radius:16px;font-weight:800;font-size:15px;min-height:52px;display:flex;align-items:center;justify-content:center}
.cta .gold{background:linear-gradient(135deg,#f0d48a,#d9a94e);color:#241a05;box-shadow:0 6px 24px rgba(217,169,78,.27)}
.cta .ghost{background:rgba(255,255,255,.06);color:var(--text);border:1px solid var(--border)}
.steps{display:flex;gap:8px;color:var(--muted);font-size:12.5px;margin:10px 2px 0;flex-wrap:wrap}
.steps b{color:var(--text)}
section.blk{margin-top:30px}
.sec-head{display:flex;align-items:baseline;gap:10px;margin:0 2px 12px;flex-wrap:wrap}
.sec-head .no{color:var(--gold);font-weight:800;letter-spacing:.15em;font-size:13px}
.sec-head h2{margin:0;font-size:21px}
.sec-head .hint{margin-left:auto;color:#6b7690;font-size:12px;text-align:right}
.panel{background:var(--panel);border:1px solid var(--border);border-radius:20px;padding:18px}
.market{display:flex;gap:18px;align-items:center;flex-wrap:wrap}
.mgauge{position:relative;width:200px;flex:none;margin:0 auto}
.mgauge svg{width:100%;display:block}
.mgauge .val{position:absolute;left:0;right:0;bottom:0;text-align:center}
.mgauge .val b{font-size:46px;line-height:1}
.mgauge .val span{display:block;font-weight:800;margin-top:2px}
.market .say{flex:1;min-width:230px}
.market .say p{margin:0 0 8px;font-size:17px;font-weight:700;line-height:1.45}
.legend{display:flex;gap:14px;font-size:12.5px;color:var(--muted);margin-top:12px;flex-wrap:wrap}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:5px}
.opp-grid{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.opp-card{background:#101830;border:1px solid var(--border);border-radius:16px;padding:16px;text-align:center;color:var(--text);text-decoration:none;min-height:104px;display:block}
.opp-card small{color:var(--muted);display:block}
.opp-card .big{font-size:30px;font-weight:800;margin:4px 0}
.opp-card .sub2{color:var(--muted);font-size:12.5px}
.opp-card .planet{margin:2px auto 0}
.toolbar{display:flex;gap:8px;margin:14px 0 10px;flex-wrap:wrap}
.chip{border:1px solid var(--border);background:rgba(255,255,255,.05);color:var(--muted);border-radius:999px;padding:9px 14px;font:inherit;font-size:13px;cursor:pointer;min-height:42px;text-decoration:none;display:inline-flex;align-items:center}
.chip.on{background:var(--gold);color:#241a05;border-color:transparent;font-weight:800}
.cand{display:flex;flex-direction:column;gap:8px}
.cand-row{display:flex;align-items:center;gap:12px;background:rgba(255,255,255,.03);border:1px solid var(--border);border-radius:14px;padding:8px 12px;color:var(--text);text-decoration:none;min-height:62px}
.cand-row .nm{flex:1;min-width:0}
.cand-row .nm b{display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.cand-row .nm small{color:var(--muted)}
.cand-row .planet{width:62px;min-height:0;padding:4px 0}
.cand-row .planet .orb{width:52px;height:52px}
.cand-row .planet .tk,.cand-row .planet .sc,.cand-row .planet .qg{display:none}
.opp-card .planet .tk,.opp-card .planet .sc,.opp-card .planet .qg{display:none}
.opp-card .planet{min-height:0}
.score-pill{font-weight:800;border-radius:999px;padding:4px 10px;font-size:13px;white-space:nowrap}
.q-pill{font-weight:800;white-space:nowrap;color:#52d273}
.signal-chip{color:#52d273;font-weight:700}
.signal-chip.negative{color:var(--greed)}
.galaxy-nav{display:flex;gap:8px;overflow-x:auto;padding-bottom:6px;scrollbar-width:none}
.galaxy-nav .chip{flex:none;white-space:nowrap}
.galaxy-nav::-webkit-scrollbar{display:none}
.galaxy-sec{margin-top:14px;border:1px solid var(--border);border-radius:20px;padding:16px 14px 10px;
background:radial-gradient(560px 300px at 85% 0%,var(--nebula,transparent),transparent 65%),var(--panel)}
.galaxy-head{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap}
.galaxy-head h3{margin:0;font-size:18px}
.galaxy-head .desc{color:var(--muted);font-size:12.5px}
.galaxy-head .gscore{margin-left:auto;font-weight:800;font-size:18px}
.cluster{margin:14px 0 4px}
.cluster h4{margin:0 0 4px;color:var(--muted);font-size:12.5px;font-weight:700;letter-spacing:.04em}
.planets{display:flex;flex-wrap:wrap;gap:6px 2px}
.planet{position:relative;color:var(--text);text-decoration:none;width:88px;padding:10px 2px 8px;border-radius:16px;display:flex;flex-direction:column;align-items:center;gap:3px;min-height:108px}
.planet:hover,.planet:active{background:rgba(255,255,255,.05)}
.planet .orb{position:relative;width:var(--sz);height:var(--sz);border-radius:50%;display:grid;place-items:center;flex:none;
background:radial-gradient(circle at 32% 28%,rgba(255,255,255,.18),transparent 45%),#141c33;
filter:brightness(var(--bright));box-shadow:0 0 26px color-mix(in srgb,var(--glow) 38%,transparent),inset -8px -10px 18px rgba(0,0,0,.6)}
.planet .orb img{position:absolute;inset:0;width:100%;height:100%;object-fit:contain;border-radius:50%;padding:11%}
.planet .initial{font-weight:800;color:#dfe6f5;font-size:15px}
.planet .orb::after{content:"";position:absolute;inset:-5px;border-radius:50%;border:2px solid transparent;pointer-events:none}
.planet.candidate .orb::after{border-color:var(--gold);box-shadow:0 0 14px rgba(232,196,118,.4)}
.planet.overheat .orb::after{border-color:var(--greed)}
.planet.watch .orb::after{border-color:#c7cede;border-style:dashed}
.watch-head{margin:16px 2px 8px;font-size:14px;color:var(--muted)}
.watch-head b{color:var(--text)}
.planet .tk{font-size:12px;font-weight:700;line-height:1.1}
.planet .sc{font-size:11.5px;font-weight:800;line-height:1.1}
.planet .qg{font-size:10.5px;color:#52d273;font-weight:700;line-height:1}
.satellite{position:absolute;top:-7px;right:-7px;width:19px;height:19px;border-radius:50%;display:grid;place-items:center;font-size:11px;font-weight:900;line-height:1;z-index:2;background:linear-gradient(135deg,#7be495,#2fae5f);color:#06280f;border:2px solid var(--bg);box-shadow:0 0 10px rgba(82,210,115,.53)}
.satellite.negative{background:var(--greed);color:#fff;box-shadow:0 0 10px rgba(255,107,94,.53)}
.howto{color:var(--muted);font-size:12.5px;margin:8px 2px 0;line-height:1.7}
.sheet-back{position:fixed;inset:0;background:rgba(2,4,10,.8);z-index:40;display:none}
.sheet-back.open{display:block}
.sheet{position:fixed;left:0;right:0;bottom:0;z-index:41;background:#0b1122;border-top:1px solid var(--border);border-radius:24px 24px 0 0;max-height:88dvh;overflow-y:auto;padding:14px 18px calc(20px + env(safe-area-inset-bottom));transform:translateY(105%);transition:transform .28s ease;max-width:760px;margin:0 auto}
.sheet.open{transform:none}
.grab{width:44px;height:5px;border-radius:99px;background:rgba(255,255,255,.2);margin:0 auto 14px}
.sheet-head{display:flex;gap:14px;align-items:center}
.sheet-head h3{margin:0;font-size:21px}
.sheet-head .meta{color:var(--muted);font-size:13px}
.sheet .close{margin-left:auto;background:rgba(255,255,255,.07);border:1px solid var(--border);color:var(--text);width:42px;height:42px;border-radius:50%;font-size:17px;cursor:pointer;flex:none}
.duo{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-top:16px}
.duo .box{background:rgba(255,255,255,.03);border:1px solid var(--border);border-radius:16px;padding:14px}
.duo h4{margin:0 0 8px;font-size:13px;color:var(--muted)}
.duo .huge{font-size:36px;font-weight:800;line-height:1.05}
.sheet .actions{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-top:14px}
.sheet .actions a,.sheet .actions button{text-align:center;text-decoration:none;padding:13px 10px;border-radius:12px;font-weight:800;font:inherit;cursor:pointer;min-height:48px}
.sheet .actions .go{background:linear-gradient(135deg,#f0d48a,#d9a94e);color:#241a05;border:0}
.sheet .actions .ghost2{background:rgba(255,255,255,.06);color:var(--gold);border:1px solid rgba(232,196,118,.35)}
@media (max-width:560px){
.hero img.masters{aspect-ratio:4/3.4;object-position:center 30%}
.planet{width:calc(25% - 2px)}
.duo{grid-template-columns:1fr}
.sheet .actions{grid-template-columns:1fr}
}
"""


def en_page(stocks, data):
    """English home (/en/): the universe is the interface.

    Flow: market temperature -> contrarian candidates -> galaxy exploration
    (industry galaxies, company planets) -> planet tap preview sheet.
    Every planet, score, as-of date and stock link is baked into static
    HTML so crawlers read it and the page works without JS; JS only adds
    the preview sheet, search, candidate sorting and share-card copying.
    """
    market = data.get("market") or {}
    galaxies = [g for g in data.get("galaxies") or [] if g.get("score") is not None]
    evaluated = [s for s in stocks if (s.get("quality") or {}).get("score") is not None]
    not_evaluated = [s["ticker"] for s in stocks
                     if (s.get("quality") or {}).get("score") is None]
    updated = date_only(data.get("generatedAt"))
    candidates = [s for s in stocks if s.get("candidate")]
    cand_by_quality = sorted(
        candidates,
        key=lambda s: -((s.get("quality") or {}).get("score") or -1))
    top = cand_by_quality[0] if cand_by_quality else None
    b_plus = sum(1 for s in candidates
                 if (s.get("quality") or {}).get("grade") in ("A", "B"))

    # ---- 01 market temperature ----
    market_html = ""
    if market.get("score") is not None:
        mzlabel, mzcolor = zone(market["score"])
        say = ("Afraid market. Hunt neglected planets."
               if market["score"] < 45 else
               "Neutral market. Explore the galaxies."
               if market["score"] <= 55 else
               "Greedy market. Avoid overheated planets.")
        ang = math.pi * (1 - max(0, min(100, market["score"])) / 100)
        dx, dy = 95 + 78 * math.cos(ang), 102 - 78 * math.sin(ang)
        market_html = f"""
<section class="blk" id="market">
<div class="sec-head"><span class="no">01</span><h2>Market temperature</h2>
<span class="hint">as of {esc(date_only(market.get("asOf")))}</span></div>
<div class="panel market">
<div class="mgauge" role="img" aria-label="S&amp;P 500 fear and greed {market["score"]:.1f} {mzlabel}">
<svg viewBox="0 0 190 112"><defs><linearGradient id="gg" x1="0" x2="1">
<stop offset="0" stop-color="#5b9dff"/><stop offset=".5" stop-color="#c7cede"/><stop offset="1" stop-color="#ff6b5e"/>
</linearGradient></defs>
<path d="M17 102 A78 78 0 0 1 173 102" fill="none" stroke="url(#gg)" stroke-width="15" stroke-linecap="round" opacity=".9"/>
<circle cx="{dx:.1f}" cy="{dy:.1f}" r="10" fill="#fff" stroke="#0b1020" stroke-width="3"/></svg>
<div class="val"><b style="color:{mzcolor}">{market["score"]:.0f}</b>
<span style="color:{mzcolor}">{mzlabel}</span></div></div>
<div class="say"><p>{say}</p>
<small class="muted">SPY {market["score"]:.1f} · {len(stocks)} planets · {esc(updated)}</small>
</div></div></section>
"""

    # ---- 02 contrarian candidates ----
    def cand_row(s):
        zlabel, zcolor = zone(s["score"])
        q = s.get("quality") or {}
        cluster = en_label(CLUSTER_EN, s.get("cluster"), galaxy_en(s.get("galaxy")))
        sig = recent_signal(s, data, kinds=("revenue", "termination",
                                            "financing", "issuance"))
        chip = ""
        if sig:
            tone = "negative" if sig.get("tone") == "negative" else ""
            icon = "!" if tone else "✦"
            chip = (f' · <span class="signal-chip {tone}">{icon} '
                    f'{esc(SIGNAL_EN.get(sig["kind"], sig["kind"]))} '
                    f'{esc((sig.get("date") or "")[5:].replace("-", "."))}</span>')
        qtxt = (f'<span class="q-pill">{esc(q.get("grade", ""))} {q["score"]:.1f}</span>'
                if q.get("score") is not None else
                '<span class="q-pill" style="color:var(--muted)">not evaluated</span>')
        return (f'<a class="cand-row" href="../stocks/{s["ticker"]}/" data-ticker="{s["ticker"]}" '
                f'data-quality="{q.get("score") if q.get("score") is not None else -1}" '
                f'data-fear="{s["score"]}">'
                f'{planet_html(s, data, link=False)}'
                f'<span class="nm"><b>{s["ticker"]} · {esc(s.get("nameEn") or "")}</b>'
                f'<small>{chip}</small></span>'
                f'{qtxt}<span class="score-pill" style="color:{zcolor};background:{zcolor}22">'
                f'{s["score"]:.1f} {zlabel}</span></a>')

    cand_top = cap_cluster(cand_by_quality, 12)
    cand_rows = "\n".join(cand_row(s) for s in cand_top)
    watch = sorted((s for s in stocks if is_watch(s)),
                   key=lambda s: -((s.get("quality") or {}).get("score") or -1))
    watch_html = ""
    if watch:
        watch_top = cap_cluster(watch, 5)
        shown = (f' · top {len(watch_top)} by quality'
                 if len(watch) > len(watch_top) else "")
        watch_html = (f'<p class="watch-head"><b>Watch {len(watch)}</b>{shown} · '
                      f'fear, sector just below the line · not candidates</p>'
                      f'<div class="cand">'
                      + "\n".join(cand_row(s) for s in watch_top) + "</div>")
    top_card = ""
    if top:
        tq = top.get("quality") or {}
        top_card = (f'<a class="opp-card" href="../stocks/{top["ticker"]}/" data-ticker="{top["ticker"]}">'
                    f'<small>Top quality</small>{planet_html(top, data, link=False)}'
                    f'<div class="big">{top["ticker"]} <span style="color:#52d273">{esc(tq.get("grade", ""))}</span></div>'
                    f'<span class="sub2">{esc(top.get("nameEn") or "")}</span></a>')
    candidates_html = f"""
<section class="blk" id="candidates">
<div class="sec-head"><span class="no">02</span><h2>Contrarian candidates</h2>
<span class="hint">fear + alive sector</span></div>
<div class="opp-grid">
<a class="opp-card" href="#candList"><small>Candidates</small>
<div class="big" style="color:#4fe3c1">{len(candidates)}</div>
<span class="sub2">Quality B+: {b_plus}</span></a>
{top_card}</div>
<div class="toolbar" role="group" aria-label="Candidate sorting">
<button class="chip on" data-sort="quality" onclick="sortCand('quality',this)">By quality</button>
<button class="chip" data-sort="fear" onclick="sortCand('fear',this)">By fear</button>
</div>
<div class="cand" id="candList">
{cand_rows}</div>
{watch_html}
<details class="fold"><summary>Candidate rule</summary>
<p class="muted">Score &lt;35 + sector ≥45. Low quality can be a value trap — check fundamentals.
Top {len(cand_top)} of {len(candidates)} shown, at most 2 per cluster; gold rings below mark every candidate.
Watch = score &lt;35 with quality but sector 40–45: not a candidate, not counted above.
Entry and holding are separate: leaving the candidate list is not a sell signal.
Revisit a holding on quality breakdown, extreme greed (75+ for 7 straight days), or your set period.</p></details>
</section>
"""

    # ---- 03 galaxy exploration: the universe itself ----
    nav = "".join(
        f'<a class="chip" href="#gal-{esc(g["key"])}">{esc(galaxy_en(g["key"]))} '
        f'{g["score"]:.1f}</a>' for g in galaxies)
    galaxy_secs = ""
    for g in galaxies:
        gzlabel, gzcolor = zone(g["score"])
        members = [s for s in stocks if s.get("galaxy") == g["key"]]
        clusters = []
        for s in members:
            if s.get("cluster") not in clusters:
                clusters.append(s.get("cluster"))
        cluster_html = ""
        for cl in clusters:
            planets = sorted((s for s in members if s.get("cluster") == cl),
                             key=lambda s: -(s.get("marketCap") or 0))
            cluster_html += (f'<div class="cluster"><h4>{esc(en_label(CLUSTER_EN, cl, galaxy_en(g["key"])))}'
                             f'</h4><div class="planets">'
                             + "".join(planet_html(s, data) for s in planets)
                             + "</div></div>")
        galaxy_secs += f"""
<div class="galaxy-sec" id="gal-{esc(g["key"])}" style="--nebula:{gzcolor}26">
<div class="galaxy-head"><h3>{esc(galaxy_en(g["key"]))} Galaxy</h3>
<span class="desc">{len(members)} planets</span>
<span class="gscore" style="color:{gzcolor}">{g["score"]:.1f} {gzlabel}</span></div>
{cluster_html}</div>
"""

    explore_html = f"""
<section class="blk" id="explore">
<div class="sec-head"><span class="no">03</span><h2>Explore the galaxies</h2>
<span class="hint">tap a planet</span></div>
<div class="galaxy-nav">{nav}</div>
<details class="fold"><summary>How to read a planet</summary>
<p class="howto"><b>Size</b> market cap · <b>color</b> fear &amp; greed · <b>brightness</b> volume ·
<b style="color:var(--gold)">gold ring</b> candidate · <b style="color:#52d273">✦</b> revenue contract (90d) ·
<b style="color:var(--greed)">!</b> contract terminated · letter = quality grade.</p></details>
{galaxy_secs}</section>
"""

    # ---- search + preview sheet data (baked in) ----
    search_data = [
        {"t": s["ticker"], "en": s.get("nameEn") or "", "ko": s.get("name") or "",
         "score": round(s["score"], 1), "zone": zone(s["score"])[0],
         "q": (s.get("quality") or {}).get("grade") or ""}
        for s in sorted(stocks, key=lambda x: x["ticker"])
    ]

    def sheet_entry(s):
        q = s.get("quality") or {}
        sig = recent_signal(s, data, kinds=("revenue", "termination",
                                            "financing", "issuance"))
        return {
            "t": s["ticker"], "en": s.get("nameEn") or "", "ko": s.get("name") or "",
            "galaxy": galaxy_en(s.get("galaxy")),
            "cluster": en_label(CLUSTER_EN, s.get("cluster"), galaxy_en(s.get("galaxy"))),
            "score": round(s["score"], 1), "zone": zone(s["score"])[0],
            "color": zone(s["score"])[1],
            "quality": (round(q["score"], 1) if q.get("score") is not None else None),
            "grade": q.get("grade") or "",
            "price": fmt_price(s), "sector": s.get("sectorScore"),
            "candidate": bool(s.get("candidate")),
            "watch": is_watch(s),
            "asOf": date_only(s.get("asOf")),
            "signal": (f"{SIGNAL_EN.get(sig['kind'], sig['kind'])} · {sig.get('date')}"
                       if sig else ""),
            "share": stock_share_text(s),
        }
    sheet_data = {s["ticker"]: sheet_entry(s) for s in stocks}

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

    def extreme_col(kind, title, desc, color):
        if kind == "fear":
            rows = sorted((s for s in stocks if s["score"] < 25),
                          key=lambda x: x["score"])
        else:
            rows = sorted((s for s in stocks if s["score"] >= 75),
                          key=lambda x: -x["score"])
        body = rank_list(rows[:5], fear_right) if rows else \
            '<p class="muted">No stocks in this zone right now.</p>'
        button = (f'<button class="share-btn" '
                  f'onclick="copyShareText(EXTREME_SHARE.{kind},this)">'
                  f'Copy card</button>') if rows else ""
        return (f'<div class="extreme-col"><h3 style="color:{color}">'
                f'{title} · {len(rows)} stocks</h3>'
                f'<p class="sub3">{desc}</p>{body}{button}</div>')

    extreme_html = f"""
<section class="blk" id="extreme">
<div class="sec-head"><span class="no">04</span><h2>Extreme-zone share cards</h2>
<span class="hint">&lt;25 · 75+</span></div>
<div class="extreme-grid">
{extreme_col("fear", "🔵 Extreme Fear", "&lt;25", "#5b9dff")}
{extreme_col("greed", "🔴 Extreme Greed", "75+", "#ff6b5e")}
</div></section>
"""
    extreme_share = {"fear": extreme_share_text("fear", stocks, updated),
                     "greed": extreme_share_text("greed", stocks, updated)}

    missing_note = (f" — not evaluated: {esc(chr(44).join(not_evaluated))} "
                    "(SEC financials missing or too old; no score is invented)"
                    if not_evaluated else "")
    title = "STOCK UNIVERSE — Explore Stock Fear and Greed as a Universe"
    desc = (f"When others are afraid, we look at the stars. Explore {len(stocks)} US stocks "
            f"as planets across {len(galaxies)} industry galaxies — size is market cap, "
            "color is fear and greed sentiment, gold rings mark contrarian candidates. "
            "Daily sentiment plus a separate fundamental quality score.")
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
<meta name="theme-color" content="#05070f">
<meta property="og:title" content="{esc(title)}">
<meta property="og:description" content="{esc(desc)}">
<meta property="og:type" content="website">
<meta property="og:url" content="{BASE_URL}/en/">
<style>{CSS}{EN_CSS}</style>
</head>
<body>
<div class="wrap wide">
<header class="hero">
<img class="masters" id="mastersImg" alt="Constellation portrait of Benjamin Graham, Warren Buffett, Charlie Munger and Howard Marks">
<div class="shade"></div>
<div class="top"><div class="brand">STOCK UNIVERSE</div>
<h1>Contrarian Long-Term Investing</h1>
<div class="slogan">When others are afraid, we look at the stars</div></div>
</header>
<details class="fold"><summary>Graham · Buffett · Munger · Marks</summary>
<p class="muted">Margin of safety · Moat &amp; compounding · Contrarian psychology · Cycles &amp; second-level thinking</p></details>
<div class="cta">
<a class="gold" href="#candidates">See {len(candidates)} contrarian candidates</a>
<a class="ghost" href="#explore">Explore the galaxies</a></div>
<p class="muted" style="margin:10px 2px 0">{len(stocks)} planets · {len(galaxies)} galaxies · {esc(updated)}
<span style="float:right"><a href="../stocks/">All stocks</a> · <a href="../" hreflang="ko">한국어</a></span></p>
<div class="searchbox" style="margin-top:14px"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/><line x1="16.5" y1="16.5" x2="21" y2="21"/></svg><input id="q" type="search" inputmode="search" autocomplete="off"
placeholder="Search ticker or company — e.g. NVDA, Nvidia" aria-label="Search by ticker or company name"></div>
<ul class="rank search-results" id="searchResults"></ul>
<p class="noresult" id="noresult">No matching stock. Check the ticker or company name.</p>
{market_html}
{candidates_html}
{explore_html}
{extreme_html}
<details class="fold"><summary>How the score works</summary>
<p class="muted">Six components — momentum vs. 125-day average, RSI, 52-week position, relative
strength vs. SPY, volatility, volume sentiment — blended with sector ETF sentiment:
<strong>final = stock × 0.8 + sector × 0.2</strong>.
Zones: &lt;25 Extreme Fear, 25–44 Fear, 45–55 Neutral, 56–74 Greed, 75+ Extreme Greed.
Contrarian candidate = final score below 35 with sector sentiment at least 45.
Watch = below 35 with quality but sector 40–45 (not a candidate). Top lists show at most
2 per cluster. Leaving the candidate list is not a sell signal; entry and holding are separate.
Quality is scored separately from SEC filings (profitability, cash flow, growth, balance
sheet, competitive edge, shareholder value, valuation); {len(evaluated)} of {len(stocks)}
stocks evaluated{missing_note}.
Business-signal satellites come from SEC filings only, so press-release-only contracts may be missed.
Embeddable daily badges live on each stock page.</p>
</details>
<p><a href="../stocks/">Browse all {len(stocks)} stocks</a> ·
<a href="../" hreflang="ko">Korean universe</a></p>
<footer><p>{esc(updated)} · SEC EDGAR · Not investment advice.</p></footer>
</div>
<div class="sheet-back" id="sheetBack" onclick="closeSheet()"></div>
<div class="sheet" id="sheet" role="dialog" aria-modal="true" aria-label="Planet preview">
<div class="grab"></div><div id="sheetBody"></div></div>
<script src="../assets/masters.js"></script>
<script>
document.getElementById("mastersImg").src = window.MASTERS_IMG || "";
var SEARCH_DATA={js_json(search_data)};
var EXTREME_SHARE={js_json(extreme_share)};
var SHEET_DATA={js_json(sheet_data)};
{COPY_JS}
function escHtml(x){{return String(x).replace(/[&<>"']/g,function(c){{
return {{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c];}});}}
function openSheet(t){{var s=SHEET_DATA[t];if(!s)return;window.currentTicker=t;
var q=s.quality===null?'<div class="huge" style="color:var(--muted)">—</div><div>Not evaluated<br><small class="muted">SEC financials missing or too old</small></div>'
:'<div class="huge" style="color:#52d273">'+s.quality.toFixed(1)+'</div><div>Grade '+escHtml(s.grade)+'</div>';
document.getElementById('sheetBody').innerHTML=
'<div class="sheet-head"><div><h3>'+escHtml(s.t)+' · '+escHtml(s.en)+'</h3>'+
'<div class="meta">'+escHtml(s.galaxy)+' Galaxy · '+escHtml(s.cluster)+
(s.candidate?' · <b style="color:var(--gold)">✦ Contrarian candidate</b>'
:s.watch?' · <b>Watch — sector just below the line, not a candidate</b>':'')+
'<br>Score and price as of '+escHtml(s.asOf)+'</div></div>'+
'<button class="close" onclick="closeSheet()" aria-label="Close">✕</button></div>'+
'<div class="duo"><div class="box"><h4>Fear &amp; Greed</h4>'+
'<div class="huge" style="color:'+s.color+'">'+s.score.toFixed(1)+'</div><div style="color:'+s.color+';font-weight:800">'+escHtml(s.zone)+'</div>'+
'<small class="muted">Sector sentiment '+s.sector+' · Price '+escHtml(s.price)+'</small></div>'+
'<div class="box"><h4>Company quality</h4>'+q+'</div></div>'+
(s.signal?'<p class="muted">Business signal (SEC filing): '+escHtml(s.signal)+'</p>':'')+
'<div class="actions"><a class="go" href="../stocks/'+s.t+'/">Open planet page</a>'+
'<button class="ghost2" onclick="copyShareText(SHEET_DATA[window.currentTicker].share,this)">Copy share card</button></div>'+
'<p class="muted" style="margin-top:10px">Not investment advice · <a href="../stocks/'+s.t+'/">badge</a></p>';
document.getElementById('sheetBack').className='sheet-back open';
document.getElementById('sheet').className='sheet open';}}
function closeSheet(){{document.getElementById('sheetBack').className='sheet-back';
document.getElementById('sheet').className='sheet';}}
document.addEventListener('keydown',function(e){{if(e.key==='Escape')closeSheet();}});
document.querySelectorAll('[data-ticker]').forEach(function(el){{
el.addEventListener('click',function(e){{e.preventDefault();openSheet(el.getAttribute('data-ticker'));}});}});
function sortCand(mode,btn){{document.querySelectorAll('[data-sort]').forEach(function(b){{
b.className='chip'+(b===btn?' on':'');}});
var list=document.getElementById('candList');
var rows=Array.prototype.slice.call(list.children);
rows.sort(function(a,b){{return mode==='quality'
?parseFloat(b.getAttribute('data-quality'))-parseFloat(a.getAttribute('data-quality'))
:parseFloat(a.getAttribute('data-fear'))-parseFloat(b.getAttribute('data-fear'));}});
rows.forEach(function(r){{list.appendChild(r);}});}}
(function(){{var q=document.getElementById('q'),box=document.getElementById('searchResults'),
none=document.getElementById('noresult');
q.addEventListener('input',function(){{var v=q.value.trim().toLowerCase();
if(!v){{box.className='rank search-results';box.innerHTML='';none.style.display='none';return;}}
var hits=SEARCH_DATA.map(function(s){{var t=s.t.toLowerCase(),en=s.en.toLowerCase(),ko=s.ko;
var rank=t===v?0:t.indexOf(v)===0?1:en.indexOf(v)===0?2:
(t.indexOf(v)>-1||en.indexOf(v)>-1||ko.indexOf(v)>-1)?3:-1;
return {{s:s,rank:rank}};}}).filter(function(h){{return h.rank>-1;}})
.sort(function(a,b){{return a.rank-b.rank||a.s.t.localeCompare(b.s.t);}}).slice(0,8);
box.innerHTML=hits.map(function(h){{var s=h.s;
return '<li><a href="../stocks/'+s.t+'/"><span class="rt">'+escHtml(s.t)+
' <span class="muted">'+escHtml(s.en)+'</span></span>'+
(s.q?'<span class="rq">Quality '+escHtml(s.q)+'</span>':'')+
'<span class="rs">'+s.score.toFixed(1)+' · '+escHtml(s.zone)+'</span></a></li>';}}).join('');
box.className='rank search-results'+(hits.length?' open':'');
none.style.display=hits.length?'none':'block';}});}})();
</script>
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
