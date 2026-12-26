#!/usr/bin/env python3
"""STOCK UNIVERSE 데이터 갱신 엔진 (GitHub Pages 공개판).

GitHub Actions에서 매일 실행돼 universe.json(분류 메타)을 읽고
Yahoo Finance 일봉 + SEC EDGAR 재무로 data.json을 재생성한다.
표준 라이브러리만 사용한다.

사용법:
    python3 update_data.py                  # 실제 갱신 (네트워크 필요)
    python3 update_data.py --offline-test   # 네트워크 없이 순수 함수 검증
    python3 update_data.py --skip-quality   # 가격/점수만 갱신
    python3 update_data.py --quality-limit 30

설계 원칙:
- 종목 하나가 실패해도 전체가 죽지 않는다. 실패 종목은 이전 data.json 값을
  유지하고 dataMeta.failures에 기록한다 (VST/SPCX 등).
- 점수 산식은 기존 Space판과 동일하다 (아래 METHODOLOGY 참조).
- 기업 품질(quality)과 데이터 신뢰도(reliability)는 별개 축이다.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOGO_URL_TEMPLATE = "https://images.financialmodelingprep.com/symbol/{ticker}.png"
# SEC fair-access 정책상 연락 가능한 식별자가 필요하다. 실제 연락처로 교체할 것.
SEC_USER_AGENT = "StockUniverse admin@lever-point.github.io"
YAHOO_USER_AGENT = "Mozilla/5.0 (compatible; StockUniverse/1.0; +https://lever-point.github.io)"

METHODOLOGY = {
    "summary": (
        "종목 심리점수(0~100)는 모멘텀·RSI·52주 위치·상대강도·변동성·거래량 심리 "
        "6개 구성요소의 가중합이고, 최종 점수 = 종목 심리 80% + 섹터 ETF 심리 20%다. "
        "낮을수록 공포, 높을수록 탐욕. 기업 품질은 SEC 공시 재무로 따로 평가하며, "
        "데이터 신뢰도는 가격 이력·재무 평가 여부로 별도 표시한다. 투자 권유가 아니다."
    ),
    "components": [
        {"key": "momentum", "label": "모멘텀", "weight": 25,
         "formula": "125일 이동평균 대비 % x → clamp(50 + 1.4x)"},
        {"key": "rsi", "label": "RSI", "weight": 20,
         "formula": "RSI(14) Wilder 값 자체"},
        {"key": "pos52", "label": "52주 위치", "weight": 20,
         "formula": "최근 252일 (종가-저점)/(고점-저점)*100"},
        {"key": "rs", "label": "상대강도", "weight": 15,
         "formula": "63거래일 수익률 - SPY 63일 수익률(%p) x → clamp(50 + 1.1x)"},
        {"key": "volatility", "label": "변동성", "weight": 10,
         "formula": "최근 20일 일수익률 표준편차 / 120일 표준편차 비율 r → clamp(120 - 70r)"},
        {"key": "volume", "label": "거래량 심리", "weight": 10,
         "formula": "최근 20일 상승일 거래량 비중 % s → clamp(50 + 1.65(s-50))"},
    ],
    "blend": "최종 점수 = 종목 심리 * 0.8 + 섹터 ETF 심리 * 0.2 (소수 1자리). 섹터 ETF도 같은 산식, 상대강도는 SPY 대비.",
    "labels": "25 미만 극단적 공포 · 25~44 공포 · 45~55 중립 · 56~74 탐욕 · 75 이상 극단적 탐욕",
    "flags": {
        "candidate": "최종 점수 < 35 이고 섹터 점수 >= 45 → 역발상 후보 · 종목은 공포, 섹터는 살아있음",
        "caution": "최종 점수 < 35 이고 섹터 점수 < 45 → 주의 · 섹터까지 식음",
        "overheat": "최종 점수 >= 75 → 과열 · 탐욕 구간",
    },
    "quality": (
        "SEC EDGAR companyfacts 최근 4분기(TTM) 재무로 7축(수익성/현금흐름/성장성/재무/"
        "경쟁력/주주가치/밸류에이션)을 평가한다. 산업 유형(금융/바이오/성장/자본집약/"
        "유틸리티/에너지/일반)별로 잣대를 달리하고, EBIT/EV·FCF/EV·PBR·F-score 등을 "
        "highlights로 보여준다. 후보 종목을 우선하고 평가가 7일 이상 지난 종목을 돌아가며 갱신한다."
    ),
    "reliability": "가격 이력 일수, 재무 평가 여부/기간, 갱신 성공 여부로 매기는 데이터 신뢰도. 기업 품질과 별개다.",
    "sources": ["Yahoo Finance chart API (일봉/거래량)", "SEC EDGAR (company_tickers, companyfacts)"],
    "disclaimer": "정보 제공용이며 투자 권유·추천이 아니다. 점수는 과거 가격·공시 기반 휴리스틱이다.",
}

FLAG_CANDIDATE = "역발상 후보 · 종목은 공포, 섹터는 살아있음"
FLAG_CAUTION = "주의 · 섹터까지 식음"
FLAG_OVERHEAT = "과열 · 탐욕 구간"

COMPONENT_DEFS = [
    ("momentum", "모멘텀", 25),
    ("rsi", "RSI", 20),
    ("pos52", "52주 위치", 20),
    ("rs", "상대강도", 15),
    ("volatility", "변동성", 10),
    ("volume", "거래량 심리", 10),
]


# ---------------------------------------------------------------- 순수 함수
def clamp(x, lo=0.0, hi=100.0):
    return max(lo, min(hi, x))


def r1(x):
    return None if x is None else round(float(x) + 1e-9, 1)


def r2(x):
    return None if x is None else round(float(x) + 1e-9, 2)


def score_label(score):
    """기존 라벨: <25 극단적 공포, <45 공포, 45~55 중립, >55 탐욕, >=75 극단적 탐욕."""
    if score is None:
        return None
    if score < 25:
        return "극단적 공포"
    if score < 45:
        return "공포"
    if score <= 55:
        return "중립"
    if score < 75:
        return "탐욕"
    return "극단적 탐욕"


def flag_for(score, sector_score):
    """(flag, candidate) 반환. 경계: 후보/주의는 최종<35, 과열은 최종>=75."""
    if score is None or sector_score is None:
        return None, False
    if score >= 75:
        return FLAG_OVERHEAT, False
    if score < 35 and sector_score >= 45:
        return FLAG_CANDIDATE, True
    if score < 35 and sector_score < 45:
        return FLAG_CAUTION, False
    return None, False


def blend(stock_score, sector_score):
    if stock_score is None or sector_score is None:
        return None
    return r1(stock_score * 0.8 + sector_score * 0.2)


def rsi_wilder(closes, period=14):
    """Wilder RSI. 이력이 짧으면 가능한 만큼, 변동이 없으면 50."""
    if len(closes) < 2:
        return 50.0
    changes = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    if len(changes) <= period:
        gains = [max(c, 0.0) for c in changes]
        losses = [max(-c, 0.0) for c in changes]
        avg_gain = sum(gains) / len(gains)
        avg_loss = sum(losses) / len(losses)
    else:
        avg_gain = sum(max(c, 0.0) for c in changes[:period]) / period
        avg_loss = sum(max(-c, 0.0) for c in changes[:period]) / period
        for c in changes[period:]:
            avg_gain = (avg_gain * (period - 1) + max(c, 0.0)) / period
            avg_loss = (avg_loss * (period - 1) + max(-c, 0.0)) / period
    if avg_loss == 0 and avg_gain == 0:
        return 50.0
    if avg_loss == 0:
        return 100.0
    if avg_gain == 0:
        return 0.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


def _pct(new, old):
    if old in (None, 0) or new is None:
        return None
    return (new / old - 1.0) * 100.0


def _stdev(values):
    if len(values) < 2:
        return 0.0
    return statistics.pstdev(values)


def compute_components(bars, spy_by_date):
    """bars: [{date, close, volume}] 오름차순. spy_by_date: {date: close}.

    반환: (stock_score, components) 또는 이력이 너무 짧으면 (None, []).
    최소 30거래일 필요. 각 윈도는 이력이 짧으면 가능한 만큼 줄인다.
    """
    closes = [b["close"] for b in bars if b.get("close") is not None]
    if len(closes) < 30:
        return None, []
    vols = [b.get("volume") or 0 for b in bars]
    last = closes[-1]
    raw_scores = {}

    # 모멘텀: 125일선 대비 %
    ma_window = closes[-125:]
    ma125 = sum(ma_window) / len(ma_window)
    mom_x = _pct(last, ma125)
    raw_scores["momentum"] = (clamp(50 + 1.4 * mom_x), f"125일선 대비 {mom_x:+.1f}%")

    # RSI(14)
    rsi = rsi_wilder(closes, 14)
    raw_scores["rsi"] = (clamp(rsi), f"RSI(14) {rsi:.0f}")

    # 52주 위치
    window = closes[-252:]
    lo, hi = min(window), max(window)
    pos = 50.0 if hi == lo else (last - lo) / (hi - lo) * 100.0
    from_high = _pct(last, hi)
    raw_scores["pos52"] = (clamp(pos), f"고점 대비 {from_high:.1f}%")

    # 상대강도: 63거래일 수익률 - SPY 같은 기간 수익률
    lookback = min(63, len(closes) - 1)
    stock_ret = _pct(last, closes[-1 - lookback])
    start_date = bars[-1 - lookback]["date"]
    end_date = bars[-1]["date"]
    spy_ret = None
    if spy_by_date and start_date in spy_by_date and end_date in spy_by_date:
        spy_ret = _pct(spy_by_date[end_date], spy_by_date[start_date])
    elif spy_by_date:
        spy_closes = [spy_by_date[d] for d in sorted(spy_by_date) if d <= end_date]
        if len(spy_closes) > lookback:
            spy_ret = _pct(spy_closes[-1], spy_closes[-1 - lookback])
    if stock_ret is None or spy_ret is None:
        rs_x = 0.0
    else:
        rs_x = stock_ret - spy_ret
    raw_scores["rs"] = (clamp(50 + 1.1 * rs_x), f"3개월 시장 대비 {rs_x:+.1f}%p")

    # 변동성: 20일 / 120일 일수익률 표준편차 비율
    returns = [(closes[i] / closes[i - 1] - 1.0) for i in range(1, len(closes)) if closes[i - 1]]
    recent = returns[-20:]
    base = returns[-120:]
    sd_recent, sd_base = _stdev(recent), _stdev(base)
    ratio = (sd_recent / sd_base) if sd_base > 0 else 1.0
    raw_scores["volatility"] = (clamp(120 - 70 * ratio), f"평소 대비 {ratio:.2f}배")

    # 거래량 심리: 최근 20일 상승일 거래량 비중
    up_vol = total_vol = 0.0
    for i in range(max(1, len(closes) - 20), len(closes)):
        v = vols[i] if i < len(vols) else 0
        total_vol += v
        if closes[i] > closes[i - 1]:
            up_vol += v
    share = (up_vol / total_vol * 100.0) if total_vol > 0 else 50.0
    raw_scores["volume"] = (clamp(50 + 1.65 * (share - 50)), f"상승일 거래량 {share:.0f}%")

    components = []
    total = 0.0
    for key, label, weight in COMPONENT_DEFS:
        score, raw = raw_scores[key]
        score = r1(score)
        contribution = round(score * weight / 100.0, 2)
        total += score * weight / 100.0
        components.append({
            "key": key, "label": label, "weight": weight,
            "score": score, "raw": raw, "contribution": contribution,
        })
    return r1(total), components


def sentiment_snapshot(bars, spy_by_date):
    """가격 스냅샷 + 심리점수. bars가 비면 None."""
    clean = [b for b in bars if b.get("close") is not None]
    if not clean:
        return None
    closes = [b["close"] for b in clean]
    stock_score, components = compute_components(clean, spy_by_date)
    change = _pct(closes[-1], closes[-2]) if len(closes) >= 2 else None
    volume = clean[-1].get("volume")
    prior_vols = [b["volume"] for b in clean[-21:-1] if b.get("volume")]
    volume_ratio = None
    if volume and prior_vols:
        avg = sum(prior_vols) / len(prior_vols)
        volume_ratio = r2(volume / avg) if avg > 0 else None
    return {
        "price": r2(closes[-1]),
        "changePercent": r2(change) if change is not None else None,
        "volume": int(volume) if volume else None,
        "volumeRatio": volume_ratio,
        "stockScore": stock_score,
        "components": components,
        "spark": [r2(c) for c in closes[-63:]],
        "historyDays": len(clean),
        "asOfDate": clean[-1]["date"],
    }


def price_history(bars, max_points=64):
    """최근 190거래일을 다운샘플해 close/125일선 시계열로. 마지막 점은 항상 포함."""
    clean = [b for b in bars if b.get("close") is not None]
    closes = [b["close"] for b in clean]
    ma125 = []
    running = 0.0
    for i, c in enumerate(closes):
        running += c
        if i >= 125:
            running -= closes[i - 125]
        ma125.append(running / 125.0 if i >= 124 else None)
    tail = list(range(max(0, len(clean) - 190), len(clean)))
    idx = downsample_indices(len(tail), max_points)
    return [
        {"date": clean[tail[i]]["date"], "close": r2(closes[tail[i]]),
         "ma125": r2(ma125[tail[i]]) if ma125[tail[i]] is not None else None}
        for i in idx
    ]


def downsample_indices(n, max_points):
    if n <= max_points:
        return list(range(n))
    step = (n - 1) / (max_points - 1)
    idx = sorted({round(i * step) for i in range(max_points)})
    if idx[-1] != n - 1:
        idx.append(n - 1)
    return idx


def score_history(bars, spy_by_date, sector_bars, max_points=60, window=180):
    """최근 window거래일 최종점수 시계열을 max_points로 다운샘플해 재계산."""
    clean = [b for b in bars if b.get("close") is not None]
    if len(clean) < 40:
        return []
    sector_clean = [b for b in (sector_bars or []) if b.get("close") is not None]
    sector_by_date = {}
    # 섹터 점수는 필요한 날짜만 계산 (종목 날짜 기준 이하 가장 최근 섹터 바)
    start = max(39, len(clean) - window)
    positions = [start + i for i in downsample_indices(len(clean) - start, max_points)]
    out = []
    for pos in positions:
        sub = clean[:pos + 1]
        stock_score, _ = compute_components(sub, spy_by_date)
        if stock_score is None:
            continue
        date = sub[-1]["date"]
        if date not in sector_by_date:
            sec_sub = [b for b in sector_clean if b["date"] <= date]
            sector_by_date[date] = compute_components(sec_sub, spy_by_date)[0] if len(sec_sub) >= 30 else None
        sector_score = sector_by_date[date]
        final = blend(stock_score, sector_score) if sector_score is not None else stock_score
        out.append({"date": date, "score": final})
    return out


def reliability_for(history_days, has_price, has_market_cap, has_volume,
                    quality, financial_fetched_at, financial_period,
                    price_failed=False, sector_failed=False, quality_error=None,
                    now=None):
    """데이터 신뢰도. 기업 품질과 별개 축. 기존 표기/감점 방식을 따른다."""
    reasons = []
    if not has_price:
        reasons.append("가격 데이터 없음")
        if not has_market_cap:
            reasons.append("시가총액 없음")
        if not has_volume:
            reasons.append("거래량 없음")
        if quality is None:
            reasons.append("재무 미평가")
        if price_failed:
            reasons.append("최근 갱신 실패·이전 값")
        return {"score": 10, "label": "낮음", "reasons": reasons,
                "historyDays": history_days or 0,
                "fetchedAt": None,
                "financialFetchedAt": financial_fetched_at,
                "financialPeriod": financial_period}
    score = 100
    days = history_days or 0
    if days < 252:
        reasons.append(f"가격 이력 {days}일")
        if days >= 200:
            score -= 3
        elif days >= 150:
            score -= 5
        elif days >= 100:
            score -= 12
        else:
            score -= 20
    if not has_market_cap:
        reasons.append("시가총액 없음")
        score -= 10
    if not has_volume:
        reasons.append("거래량 없음")
        score -= 10
    if quality is None:
        reasons.append("재무 미평가")
        score -= 20
        if quality_error:
            reasons.append(f"재무 평가 불가: {quality_error}")
    else:
        if quality.get("periodLabel", "").find("누적 연환산") >= 0:
            reasons.append("재무 누적 연환산")
        if financial_fetched_at and now:
            try:
                fetched = datetime.fromisoformat(financial_fetched_at.replace("Z", "+00:00"))
                if (now - fetched).days > 30:
                    reasons.append("재무 평가 오래됨")
                    score -= 5
            except ValueError:
                pass
        if quality_error:
            reasons.append("재무 갱신 실패·이전 값")
            score -= 5
    if price_failed:
        reasons.append("최근 갱신 실패·이전 값")
        score -= 25
    if sector_failed:
        reasons.append("섹터 프록시 갱신 실패")
        score -= 5
    score = max(0, min(100, score))
    label = "높음" if score >= 85 else ("보통" if score >= 50 else "낮음")
    return {"score": score, "label": label, "reasons": reasons,
            "historyDays": days, "fetchedAt": None,  # 호출측에서 채움
            "financialFetchedAt": financial_fetched_at,
            "financialPeriod": financial_period}


# ---------------------------------------------------------------- 기업 품질
ARCHETYPE_LABELS = {
    "mature": "일반 기업 잣대",
    "growth": "성장주 잣대",
    "capital": "자본집약 성장 잣대",
    "financial": "금융 잣대",
    "biotech": "바이오 잣대",
    "utility": "유틸리티·전력 잣대",
    "energy": "에너지 잣대",
}

# us-gaap 우선, 없으면 ifrs-full (외국 ADR/20-F)
CONCEPTS = {
    "revenue": ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues",
                "SalesRevenueNet", "Revenue"],
    "operating_income": ["OperatingIncomeLoss", "ProfitLossFromOperatingActivities"],
    "net_income": ["NetIncomeLoss", "ProfitLoss"],
    "gross_profit": ["GrossProfit"],
    "ocf": ["NetCashProvidedByUsedInOperatingActivities",
            "CashFlowsFromUsedInOperatingActivities"],
    "capex": ["PaymentsToAcquirePropertyPlantAndEquipment",
              "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"],
    "interest": ["InterestExpense", "FinanceCosts"],
    "assets": ["Assets"],
    "assets_current": ["AssetsCurrent", "CurrentAssets"],
    "liabilities": ["Liabilities"],
    "liabilities_current": ["LiabilitiesCurrent", "CurrentLiabilities"],
    "equity": ["StockholdersEquity",
               "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
               "Equity"],
    "cash": ["CashAndCashEquivalentsAtCarryingValue", "CashAndCashEquivalents"],
    "debt_noncurrent": ["LongTermDebtNoncurrent", "NoncurrentPortionOfNoncurrentBorrowings"],
    "debt_current": ["LongTermDebtCurrent", "DebtCurrent", "CurrentPortionOfLongTermDebt"],
    "shares": ["CommonStockSharesOutstanding", "NumberOfSharesOutstanding"],
}


def _entries(facts, concept_names, unit_hint=None):
    """companyfacts에서 개념 후보들의 항목을 모아 반환."""
    out = []
    for taxonomy in ("us-gaap", "ifrs-full", "dei"):
        tax = (facts.get("facts") or {}).get(taxonomy) or {}
        for name in concept_names:
            node = tax.get(name)
            if not node:
                continue
            for unit, items in (node.get("units") or {}).items():
                if unit_hint and unit_hint not in unit:
                    continue
                for it in items:
                    if it.get("val") is None or not it.get("end"):
                        continue
                    out.append({**it, "_concept": name, "_unit": unit})
            if out:
                return out  # 우선순위 개념에서 찾으면 중단
    return out


def _days(start, end):
    try:
        return (datetime.fromisoformat(end) - datetime.fromisoformat(start)).days
    except (ValueError, TypeError):
        return None


def _dedupe_by_end(entries):
    """같은 end면 나중에 제출(filed)된 값 우선."""
    best = {}
    for e in entries:
        key = e["end"]
        if key not in best or (e.get("filed") or "") >= (best[key].get("filed") or ""):
            best[key] = e
    return sorted(best.values(), key=lambda e: e["end"], reverse=True)


def ttm_value(entries):
    """흐름 항목의 TTM. 반환 (값, 전기값, 기간말, 방식) 또는 (None,None,None,None).

    방식: 'ttm4q' 최근 4분기 합 / 'annual' 최근 연간 / 'annualized' 누적 연환산.
    """
    flows = [e for e in entries if e.get("start")]
    quarterly = _dedupe_by_end(
        [e for e in flows if 60 <= (_days(e["start"], e["end"]) or 0) <= 120])
    if len(quarterly) >= 4:
        top = quarterly[:4]
        span = _days(top[-1]["end"], top[0]["end"]) or 999
        gaps_ok = all(50 <= (_days(top[i + 1]["end"], top[i]["end"]) or 0) <= 140
                      for i in range(3))
        if span <= 420 and gaps_ok:
            prior = None
            if len(quarterly) >= 8:
                prior = sum(e["val"] for e in quarterly[4:8])
            return sum(e["val"] for e in top), prior, top[0]["end"], "ttm4q"
    annual = _dedupe_by_end(
        [e for e in flows if 300 <= (_days(e["start"], e["end"]) or 0) <= 400])
    if annual:
        prior = annual[1]["val"] if len(annual) > 1 else None
        return annual[0]["val"], prior, annual[0]["end"], "annual"
    ytd = _dedupe_by_end(
        [e for e in flows if 130 <= (_days(e["start"], e["end"]) or 0) < 300])
    if ytd:
        e = ytd[0]
        dur = _days(e["start"], e["end"]) or 365
        return e["val"] * 365.0 / dur, None, e["end"], "annualized"
    if quarterly:  # 분기 1~3개뿐이면 연환산
        total = sum(e["val"] for e in quarterly[:4])
        return total * 4.0 / min(len(quarterly), 4), None, quarterly[0]["end"], "annualized"
    return None, None, None, None


def instant_value(entries):
    """재무상태표 항목 최신값과 약 1년 전 값. (값, 전기값, 기간말)"""
    instants = _dedupe_by_end([e for e in entries if not e.get("start")])
    if not instants:
        # start가 있어도 기간이 짧으면 시점값으로 취급
        instants = _dedupe_by_end(entries)
    if not instants:
        return None, None, None
    latest = instants[0]
    prior = None
    try:
        target = datetime.fromisoformat(latest["end"]) - timedelta(days=365)
        candidates = [e for e in instants[1:]
                      if abs((datetime.fromisoformat(e["end"]) - target).days) <= 120]
        if candidates:
            prior = min(candidates,
                        key=lambda e: abs((datetime.fromisoformat(e["end"]) - target).days))["val"]
    except ValueError:
        pass
    return latest["val"], prior, latest["end"]


def extract_metrics(facts):
    """companyfacts → 지표 dict. 평가 불가면 None."""
    if not facts or not facts.get("facts"):
        return None
    m = {}
    period_end = None
    method = None
    for key in ("revenue", "operating_income", "net_income", "gross_profit",
                "ocf", "capex", "interest"):
        val, prior, end, how = ttm_value(_entries(facts, CONCEPTS[key], "USD"))
        m[key] = val
        m[key + "_prior"] = prior
        if key == "revenue" and end:
            period_end, method = end, how
        if period_end is None and end:
            period_end, method = end, how
    for key in ("assets", "assets_current", "liabilities", "liabilities_current",
                "equity", "cash", "debt_noncurrent", "debt_current"):
        val, prior, end = instant_value(_entries(facts, CONCEPTS[key], "USD"))
        m[key] = val
        m[key + "_prior"] = prior
        if period_end is None and end:
            period_end = end
    # 주식수: dei 우선
    shares, shares_prior, _ = instant_value(
        _entries(facts, ["EntityCommonStockSharesOutstanding"], "shares"))
    if shares is None:
        shares, shares_prior, _ = instant_value(_entries(facts, CONCEPTS["shares"], "shares"))
    if shares is None:
        val, prior, _, _ = ttm_value(_entries(
            facts, ["WeightedAverageNumberOfSharesOutstandingBasic"], "shares"))
        shares, shares_prior = val, prior
    m["shares"] = shares
    m["shares_prior"] = shares_prior
    m["period_end"] = period_end
    m["method"] = method
    if m.get("revenue") is None and m.get("net_income") is None and m.get("assets") is None:
        return None
    return m


def _scale(x, lo, hi):
    """x를 lo→0, hi→100 선형으로. lo>hi면 역방향."""
    if x is None:
        return None
    return clamp((x - lo) / (hi - lo) * 100.0)


def _avg(parts):
    vals = [p for p in parts if p is not None]
    return sum(vals) / len(vals) if vals else 45.0  # 결측 축은 중립 아래


def determine_archetype(meta, m, market_cap):
    galaxy = meta.get("galaxy")
    cluster = meta.get("cluster") or ""
    revenue = m.get("revenue") or 0
    net = m.get("net_income")
    psr = (market_cap / revenue) if (market_cap and revenue > 0) else None
    if galaxy == "finance" and "채굴" not in cluster:
        return "financial"
    if "채굴" in cluster or cluster == "AI 인프라" or galaxy == "materials":
        return "capital"
    if galaxy == "bio" and (net is None or net < 0 or (psr or 0) > 8):
        return "biotech"
    if revenue <= 10_000_000:  # 매출 미미 = 성장 잣대 (OKLO 등)
        return "growth"
    if galaxy == "power" and "석유" in cluster:
        return "energy"
    if galaxy == "power" and net is not None and net > 0:
        return "utility"
    growth = None
    if m.get("revenue_prior"):
        growth = _pct(revenue, m["revenue_prior"])
    if (growth is not None and growth > 25) or (net is not None and net < 0 and (growth or 0) > 10):
        return "growth"
    return "mature"


def f_score(m):
    """Piotroski F-score 중 계산 가능한 항목만. (점수, 만점) 만점<5면 (None,None)."""
    checks = []

    def ratio(num, den):
        return num / den if (num is not None and den) else None

    roa = ratio(m.get("net_income"), m.get("assets"))
    roa_prior = ratio(m.get("net_income_prior"), m.get("assets_prior"))
    if roa is not None:
        checks.append(roa > 0)
    if m.get("ocf") is not None:
        checks.append(m["ocf"] > 0)
    if roa is not None and roa_prior is not None:
        checks.append(roa > roa_prior)
    if m.get("ocf") is not None and m.get("net_income") is not None:
        checks.append(m["ocf"] > m["net_income"])
    lev = ratio(m.get("debt_noncurrent"), m.get("assets"))
    lev_prior = ratio(m.get("debt_noncurrent_prior"), m.get("assets_prior"))
    if lev is not None and lev_prior is not None:
        checks.append(lev < lev_prior)
    cr = ratio(m.get("assets_current"), m.get("liabilities_current"))
    cr_prior = ratio(m.get("assets_current_prior"), m.get("liabilities_current_prior"))
    if cr is not None and cr_prior is not None:
        checks.append(cr > cr_prior)
    if m.get("shares") and m.get("shares_prior"):
        checks.append(m["shares"] <= m["shares_prior"] * 1.01)
    gm = ratio(m.get("gross_profit"), m.get("revenue"))
    gm_prior = ratio(m.get("gross_profit_prior"), m.get("revenue_prior"))
    if gm is not None and gm_prior is not None:
        checks.append(gm > gm_prior)
    turn = ratio(m.get("revenue"), m.get("assets"))
    turn_prior = ratio(m.get("revenue_prior"), m.get("assets_prior"))
    if turn is not None and turn_prior is not None:
        checks.append(turn > turn_prior)
    if len(checks) < 5:
        return None, None
    return sum(1 for c in checks if c), len(checks)


def grade_for(score):
    if score >= 80:
        return "A"
    if score >= 70:
        return "B"
    if score >= 50:
        return "C"
    if score >= 35:
        return "D"
    return "F"


def verdict_for(quality_ex_valuation, valuation):
    q, v = quality_ex_valuation, valuation
    if q >= 70 and v >= 60:
        return "품질 좋고 가격도 싸요"
    if q >= 70 and v < 45:
        return "좋은 회사지만 싸진 않아요"
    if q >= 65:
        return "품질은 탄탄해요"
    if q >= 50 and v >= 60:
        return "싸지만 약점이 있어요"
    if q >= 50:
        return "무난하지만 확인할 게 있어요"
    if v >= 60:
        return "싸 보이지만 품질이 약해요"
    return "품질·가격 모두 약해요"


def evaluate_quality(meta, m, price, market_cap):
    """지표 → quality dict (기존 구조 동일 필드). 평가 불가면 None."""
    if not m or not m.get("period_end"):
        return None
    revenue = m.get("revenue")
    net = m.get("net_income")
    ebit = m.get("operating_income")
    ocf = m.get("ocf")
    capex = abs(m["capex"]) if m.get("capex") is not None else None
    fcf = (ocf - capex) if (ocf is not None and capex is not None) else ocf
    cash = m.get("cash") or 0
    debt = (m.get("debt_noncurrent") or 0) + (m.get("debt_current") or 0)
    equity = m.get("equity")
    assets = m.get("assets")
    if market_cap is None and price and m.get("shares"):
        market_cap = price * m["shares"]
    ev = (market_cap + debt - cash) if market_cap else None
    if ev is not None and ev <= 0:
        ev = None
    archetype = determine_archetype(meta, m, market_cap)

    def div(a, b):
        return a / b if (a is not None and b) else None

    gross_margin = div(m.get("gross_profit"), revenue)
    op_margin = div(ebit, revenue)
    net_margin = div(net, revenue)
    roe = div(net, equity)
    roa = div(net, assets)
    rev_growth = _pct(revenue, m.get("revenue_prior")) if revenue is not None else None
    fcf_margin = div(fcf, revenue)
    ebit_ev = div(ebit, ev)
    fcf_ev = div(fcf, ev)
    psr = div(market_cap, revenue) if revenue and revenue > 10_000_000 else None
    pbr = div(market_cap, equity) if equity and equity > 0 else None
    current_ratio = div(m.get("assets_current"), m.get("liabilities_current"))
    interest = abs(m["interest"]) if m.get("interest") is not None else None
    coverage = div(ebit, interest) if interest else None
    net_debt = debt - cash
    nd_ebitda = div(net_debt, ebit) if ebit and ebit > 0 else None
    dilution = _pct(m.get("shares"), m.get("shares_prior")) if m.get("shares") else None
    runway = None
    if fcf is not None and fcf < 0 and cash > 0:
        runway = cash / abs(fcf)

    # --- 7축 점수 (산업 유형별 잣대 차등)
    if archetype in ("growth", "biotech", "capital"):
        profit = _avg([_scale(gross_margin, 0, 0.7), _scale(op_margin, -1.0, 0.2),
                       _scale(net_margin, -1.0, 0.2)])
    elif archetype == "financial":
        profit = _avg([_scale(roe, -0.05, 0.20), _scale(net_margin, -0.1, 0.35)])
    else:
        profit = _avg([_scale(op_margin, 0, 0.35), _scale(net_margin, 0, 0.30),
                       _scale(roe, 0, 0.30), _scale(gross_margin, 0.1, 0.65)])
    if fcf is not None and fcf < 0:
        cashflow = _avg([_scale(runway, 0.3, 4.0), _scale(fcf_margin, -1.0, 0)])
    else:
        cashflow = _avg([_scale(fcf_margin, 0, 0.30),
                         _scale(div(ocf, net) if net and net > 0 else None, 0.5, 1.3),
                         _scale(fcf_ev, 0, 0.08)])
    # 성장: 로그 감쇠 (폭발적 성장률 과대평가 방지)
    if rev_growth is None:
        growth_score = 45.0
    else:
        growth_score = clamp(50 + 28 * math.copysign(math.log10(1 + abs(rev_growth) / 10.0), rev_growth)
                             if rev_growth >= 0 else 50 + 1.2 * rev_growth)
    if archetype == "financial":
        finance = _avg([_scale(div(equity, assets), 0.02, 0.18),
                        _scale(div(cash, assets), 0, 0.25), _scale(roe, -0.05, 0.15)])
    elif archetype in ("utility", "energy"):
        finance = _avg([_scale(nd_ebitda, 6.0, 1.0), _scale(coverage, 1.0, 6.0),
                        _scale(current_ratio, 0.5, 1.5)])
    else:
        finance = _avg([_scale(nd_ebitda if nd_ebitda is not None else (-1 if net_debt < 0 else None), 5.0, -1.0),
                        _scale(current_ratio, 0.7, 2.5), _scale(coverage, 1.0, 8.0),
                        _scale(runway, 0.5, 4.0) if runway is not None else None])
    moat = _avg([_scale(gross_margin, 0.05, 0.70), _scale(roe, 0, 0.35),
                 _scale(math.log10(revenue) if revenue and revenue > 0 else None, 7.5, 11.5),
                 _scale(op_margin, -0.2, 0.35)])
    shareholder = _avg([_scale(dilution, 12.0, -2.0), _scale(roe, 0, 0.30),
                        _scale(fcf_ev, 0, 0.08)])
    if archetype == "financial":
        valuation = _avg([_scale(pbr, 4.0, 0.7), _scale(roe, 0, 0.20)])
    elif archetype in ("growth", "biotech", "capital"):
        # PSR을 성장률로 나눈 감각: 성장이 받쳐주면 비싼 PSR도 감점 완화
        adj_psr = None
        if psr is not None:
            adj_psr = psr / max(1.0, 1.0 + max(rev_growth or 0, 0) / 50.0)
        valuation = _avg([_scale(adj_psr, 30.0, 2.0), _scale(fcf_ev, -0.05, 0.06),
                          _scale(runway, 0.5, 4.0) if runway is not None else None])
    else:
        valuation = _avg([_scale(ebit_ev, 0, 0.12), _scale(fcf_ev, 0, 0.10),
                          _scale(pbr, 8.0, 1.0)])

    axes = [("profit", "수익성", profit), ("cashflow", "현금흐름", cashflow),
            ("growth", "성장성", growth_score), ("finance", "재무", finance),
            ("moat", "경쟁력", moat), ("shareholder", "주주가치", shareholder),
            ("valuation", "밸류에이션", valuation)]
    weights = {"profit": 18, "cashflow": 18, "growth": 14, "finance": 16,
               "moat": 14, "shareholder": 8, "valuation": 12}
    total = sum(clamp(s) * weights[k] for k, _, s in axes) / 100.0
    ex_val = sum(clamp(s) * weights[k] for k, _, s in axes if k != "valuation") / 88.0
    fscore, fmax = f_score(m)

    flags = []
    if runway is not None and runway < 2.0:
        flags.append("현금 소진 주의")
    if nd_ebitda is not None and nd_ebitda > 4 and archetype != "financial":
        flags.append("부채 과다")
    if coverage is not None and coverage < 2 and debt > 0:
        flags.append("이자 부담 큼")
    if dilution is not None and dilution > 5:
        flags.append("주식 희석 큼")
    if fscore is not None and fscore <= 3:
        flags.append("F-score 낮음")
    if valuation >= 65 and ex_val < 45:
        flags.append("가치함정 주의")

    def pct_str(x, digits=1):
        return "—" if x is None else f"{x * 100:.{digits}f}%"

    def growth_str(x):
        if x is None:
            return "—"
        return f"{x:+.1f}%" if abs(x) < 200 else f"{x:+.0f}%"

    highlights = []
    if archetype == "financial":
        highlights = [{"label": "ROE", "value": pct_str(roe)},
                      {"label": "PBR", "value": f"{pbr:.2f}배" if pbr else "—"}]
    elif archetype in ("growth", "biotech", "capital"):
        if runway is not None:
            runway_str = f"{runway:.1f}년"
        elif fcf is not None and fcf >= 0:
            runway_str = "현금 창출"
        else:
            runway_str = "—"
        highlights = [{"label": "매출 성장", "value": growth_str(rev_growth)},
                      {"label": "현금 runway", "value": runway_str},
                      {"label": "PSR", "value": f"{psr:.1f}배" if psr else "매출 미미"}]
    else:
        highlights = [{"label": "FCF/EV", "value": pct_str(fcf_ev)},
                      {"label": "EBIT/EV", "value": pct_str(ebit_ev)},
                      {"label": "매출 성장", "value": growth_str(rev_growth)}]
    if fscore is not None:
        highlights.append({"label": "F-score", "value": f"{fscore}/{fmax}"})

    if m.get("method") == "annualized":
        period_label = f"{m['period_end']}까지 누적 연환산 · SEC 공시"
    else:
        period_label = f"{m['period_end']}까지 최근 4분기 · SEC 공시"
    return {
        "score": r1(total),
        "grade": grade_for(total),
        "verdict": verdict_for(ex_val, valuation),
        "archetype": archetype,
        "archetypeLabel": ARCHETYPE_LABELS[archetype],
        "periodLabel": period_label,
        "categories": [{"key": k, "label": label, "score": round(clamp(s))}
                       for k, label, s in axes],
        "highlights": highlights,
        "flags": flags,
        "fScore": fscore,
        "fScoreMax": fmax,
    }


# ---------------------------------------------------------------- 네트워크
def http_get_json(url, user_agent, timeout=25, retries=3):
    last_error = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": user_agent, "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001 - 실패를 호출측에 기록
            last_error = exc
            if attempt < retries - 1:
                time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(str(last_error) or "fetch failed")


def fetch_yahoo_bars(ticker):
    """Yahoo chart API 2년 일봉. [{date, close, volume}], currency 반환."""
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"
           f"?range=2y&interval=1d")
    payload = http_get_json(url, YAHOO_USER_AGENT)
    result = ((payload.get("chart") or {}).get("result") or [None])[0]
    if not result:
        err = (payload.get("chart") or {}).get("error") or {}
        raise RuntimeError(err.get("description") or "no chart result")
    meta = result.get("meta") or {}
    timestamps = result.get("timestamp") or []
    quote = ((result.get("indicators") or {}).get("quote") or [{}])[0]
    closes = quote.get("close") or []
    volumes = quote.get("volume") or []
    tz = None
    if ZoneInfo and meta.get("exchangeTimezoneName"):
        try:
            tz = ZoneInfo(meta["exchangeTimezoneName"])
        except Exception:  # noqa: BLE001
            tz = None
    bars = []
    for i, ts in enumerate(timestamps):
        close = closes[i] if i < len(closes) else None
        if close is None:
            continue
        dt = datetime.fromtimestamp(ts, tz=tz or timezone.utc)
        bars.append({"date": dt.strftime("%Y-%m-%d"), "close": float(close),
                     "volume": volumes[i] if i < len(volumes) else None})
    # 같은 날짜 중복 제거 (마지막 값)
    by_date = {b["date"]: b for b in bars}
    bars = [by_date[d] for d in sorted(by_date)]
    if len(bars) < 30:
        raise RuntimeError(f"가격 이력 부족 ({len(bars)}일)")
    return bars, meta.get("currency") or "USD"


def fetch_all_prices(tickers, max_workers=6):
    """동시성 제한 수집. (성공 dict, 실패 dict)"""
    ok, failures = {}, {}
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(fetch_yahoo_bars, t): t for t in tickers}
        for fut in as_completed(futures):
            ticker = futures[fut]
            try:
                ok[ticker] = fut.result()
            except Exception as exc:  # noqa: BLE001
                failures[ticker] = str(exc)[:200]
    return ok, failures


def fetch_sec_cik_map():
    payload = http_get_json("https://www.sec.gov/files/company_tickers.json",
                            SEC_USER_AGENT)
    mapping = {}
    for row in payload.values():
        if row.get("ticker") and row.get("cik_str") is not None:
            mapping[row["ticker"].upper()] = int(row["cik_str"])
    return mapping


def fetch_company_facts(cik):
    url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
    return http_get_json(url, SEC_USER_AGENT, timeout=40)


# ---------------------------------------------------------------- 갱신 본체
def iso_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def quality_due(stock, now, max_age_days=7):
    """후보 우선 + 평가 없음/7일 이상 지난 종목이 품질 갱신 대상."""
    rel = stock.get("reliability") or {}
    fetched = rel.get("financialFetchedAt")
    if stock.get("quality") is None or not fetched:
        return True
    try:
        when = datetime.fromisoformat(fetched.replace("Z", "+00:00"))
        return (now - when).days >= max_age_days
    except ValueError:
        return True


def build_data(universe, previous, prices, price_failures, quality_results,
               quality_errors, now_iso, now_dt):
    """순수 조립 함수: 수집 결과를 data.json 구조로. 테스트 가능.

    prices: {ticker: (bars, currency)} / quality_results: {ticker: (quality, metrics)}
    """
    prev_stocks = {s["ticker"]: s for s in previous.get("stocks", [])}
    market_ticker = (universe.get("marketProxy") or {}).get("ticker", "SPY")
    spy_bars = prices.get(market_ticker, (None, None))[0]
    spy_by_date = {b["date"]: b["close"] for b in spy_bars} if spy_bars else {}
    failures = []

    # 섹터/은하 프록시 점수 먼저
    proxy_tickers = sorted({s["sectorTicker"] for s in universe["stocks"]}
                           | {g["proxyTicker"] for g in universe["galaxies"]})
    proxy_snap = {}
    for ticker in proxy_tickers:
        if ticker in prices:
            proxy_snap[ticker] = sentiment_snapshot(prices[ticker][0], spy_by_date)
        else:
            proxy_snap[ticker] = None
            failures.append({"ticker": ticker,
                             "error": price_failures.get(ticker, "fetch failed"),
                             "lastSuccessAt": None, "priceAsOf": None})

    def sector_score_for(meta):
        snap = proxy_snap.get(meta["sectorTicker"])
        if snap and snap["stockScore"] is not None:
            return snap["stockScore"], False
        prev = prev_stocks.get(meta["ticker"]) or {}
        return prev.get("sectorScore"), True

    stocks = []
    for meta in universe["stocks"]:
        ticker = meta["ticker"]
        prev = prev_stocks.get(ticker, {})
        sector_score, sector_failed = sector_score_for(meta)
        quality = prev.get("quality")
        rel_prev = prev.get("reliability") or {}
        financial_fetched = rel_prev.get("financialFetchedAt")
        financial_period = rel_prev.get("financialPeriod")
        quality_error = quality_errors.get(ticker)
        shares = None
        if ticker in quality_results:
            quality, metrics = quality_results[ticker]
            financial_fetched = now_iso
            financial_period = metrics.get("period_end")
            shares = metrics.get("shares")
            quality_error = None

        if ticker not in prices:
            # 가격 실패: 이전 값 유지, 정직하게 표시
            failures.append({"ticker": ticker,
                             "error": price_failures.get(ticker, "fetch failed"),
                             "lastSuccessAt": prev.get("asOf"),
                             "priceAsOf": prev.get("asOf")})
            entry = dict(prev) if prev else {
                "ticker": ticker, "name": meta["name"], "galaxy": meta["galaxy"],
                "cluster": meta["cluster"], "sectorTicker": meta["sectorTicker"],
                "sectorLabel": meta["sectorLabel"], "price": None,
                "changePercent": None, "currency": "USD", "volume": None,
                "volumeRatio": None, "marketCap": meta.get("marketCap"),
                "score": None, "stockScore": None, "sectorScore": sector_score,
                "label": None, "flag": None, "candidate": False,
                "components": [], "spark": [], "scoreHistory": [],
                "priceHistory": [], "asOf": None,
            }
            entry.update({
                "name": meta["name"], "galaxy": meta["galaxy"],
                "cluster": meta["cluster"], "sectorTicker": meta["sectorTicker"],
                "sectorLabel": meta["sectorLabel"],
                "logoUrl": LOGO_URL_TEMPLATE.format(ticker=ticker),
                "quality": quality, "ok": False,
                "error": price_failures.get(ticker, "fetch failed"),
            })
            if entry.get("sectorScore") is None:
                entry["sectorScore"] = sector_score
            rel = reliability_for(
                (rel_prev.get("historyDays") or 0), entry.get("price") is not None,
                entry.get("marketCap") is not None, entry.get("volume") is not None,
                quality, financial_fetched, financial_period,
                price_failed=True, sector_failed=sector_failed,
                quality_error=quality_error, now=now_dt)
            rel["fetchedAt"] = rel_prev.get("fetchedAt")
            entry["reliability"] = rel
            stocks.append(entry)
            continue

        bars, currency = prices[ticker]
        snap = sentiment_snapshot(bars, spy_by_date)
        stock_score = snap["stockScore"]
        final = blend(stock_score, sector_score)
        flag, candidate = flag_for(final, sector_score)
        # 시가총액: SEC 주식수×가격 우선, 아니면 이전 값 가격비율 조정
        market_cap = None
        if shares and snap["price"]:
            market_cap = int(shares * snap["price"])
        elif prev.get("marketCap") and prev.get("price") and snap["price"]:
            market_cap = int(prev["marketCap"] * snap["price"] / prev["price"])
        elif meta.get("marketCap"):
            market_cap = meta["marketCap"]  # 신규 종목 초기 시총(행성 크기용 근사)
        sector_bars = prices.get(meta["sectorTicker"], (None, None))[0]
        rel = reliability_for(
            snap["historyDays"], True, market_cap is not None,
            snap["volume"] is not None, quality, financial_fetched,
            financial_period, sector_failed=sector_failed,
            quality_error=quality_error, now=now_dt)
        rel["fetchedAt"] = now_iso
        stocks.append({
            "ticker": ticker, "name": meta["name"], "galaxy": meta["galaxy"],
            "cluster": meta["cluster"], "sectorTicker": meta["sectorTicker"],
            "sectorLabel": meta["sectorLabel"],
            "logoUrl": LOGO_URL_TEMPLATE.format(ticker=ticker),
            "price": snap["price"], "changePercent": snap["changePercent"],
            "currency": currency, "volume": snap["volume"],
            "volumeRatio": snap["volumeRatio"], "marketCap": market_cap,
            "score": final, "stockScore": stock_score,
            "sectorScore": sector_score, "label": score_label(final),
            "flag": flag, "candidate": candidate,
            "components": snap["components"], "quality": quality,
            "reliability": rel, "spark": snap["spark"],
            "scoreHistory": score_history(bars, spy_by_date, sector_bars),
            "priceHistory": price_history(bars),
            "asOf": f"{snap['asOfDate']}T00:00:00.000Z",
            "ok": True, "error": None,
        })

    # 시장 (SPY)
    prev_market = previous.get("market") or {}
    if spy_bars:
        msnap = sentiment_snapshot(spy_bars, spy_by_date)
        market = {"ticker": market_ticker, "price": msnap["price"],
                  "changePercent": msnap["changePercent"],
                  "score": msnap["stockScore"],
                  "label": score_label(msnap["stockScore"]),
                  "spark": msnap["spark"],
                  "asOf": f"{msnap['asOfDate']}T00:00:00.000Z"}
    else:
        market = prev_market
        failures.append({"ticker": market_ticker,
                         "error": price_failures.get(market_ticker, "fetch failed"),
                         "lastSuccessAt": prev_market.get("asOf"),
                         "priceAsOf": prev_market.get("asOf")})

    # 은하 집계: 점수 = 프록시 ETF 점수
    prev_galaxies = {g["key"]: g for g in previous.get("galaxies", [])}
    galaxies = []
    for g in universe["galaxies"]:
        members = [s for s in stocks if s["galaxy"] == g["key"]]
        snap = proxy_snap.get(g["proxyTicker"])
        prev_g = prev_galaxies.get(g["key"], {})
        score = snap["stockScore"] if snap else prev_g.get("score")
        galaxies.append({
            "key": g["key"], "label": g["label"], "desc": g["desc"],
            "proxyTicker": g["proxyTicker"], "score": score,
            "scoreLabel": score_label(score),
            "changePercent": snap["changePercent"] if snap else prev_g.get("changePercent"),
            "stockCount": len(members),
            "totalMarketCap": sum(s["marketCap"] for s in members if s.get("marketCap")) or None,
            "asOf": f"{snap['asOfDate']}T00:00:00.000Z" if snap else prev_g.get("asOf"),
        })

    priced = sum(1 for s in stocks if s.get("price") is not None and s.get("ok"))
    quality_count = sum(1 for s in stocks if s.get("quality"))
    # 종목 실패만 failures에 (프록시 실패는 별도 표기 유지하되 중복 제거)
    seen = set()
    unique_failures = []
    for f in failures:
        if f["ticker"] not in seen:
            seen.add(f["ticker"])
            unique_failures.append(f)
    return {
        "generatedAt": now_iso,
        "methodology": METHODOLOGY,
        "market": market,
        "galaxies": galaxies,
        "stocks": stocks,
        "dataMeta": {
            "lastAttemptAt": now_iso,
            "lastSuccessAt": now_iso if priced else (previous.get("dataMeta") or {}).get("lastSuccessAt"),
            "pricedCount": priced,
            "qualityCount": quality_count,
            "totalCount": len(stocks),
            "failures": unique_failures,
        },
    }


def select_quality_targets(universe, previous, now_dt, limit):
    """후보(이전 data 기준) 우선, 그다음 평가 오래된 순."""
    prev_stocks = {s["ticker"]: s for s in previous.get("stocks", [])}
    due = []
    for meta in universe["stocks"]:
        prev = prev_stocks.get(meta["ticker"], {})
        if quality_due(prev, now_dt):
            fetched = (prev.get("reliability") or {}).get("financialFetchedAt") or ""
            due.append((0 if prev.get("candidate") else 1, fetched, meta))
    due.sort(key=lambda x: (x[0], x[1]))
    return [meta for _, _, meta in due[:limit]]


def run_update(universe_path, data_path, skip_quality=False, quality_limit=30):
    universe = load_json(universe_path, None)
    if not universe:
        print(f"universe.json을 읽을 수 없음: {universe_path}", file=sys.stderr)
        return 1
    previous = load_json(data_path, {"stocks": [], "galaxies": [], "market": {}})
    now_dt = datetime.now(timezone.utc)
    now_iso = iso_now()

    tickers = sorted({s["ticker"] for s in universe["stocks"]}
                     | {s["sectorTicker"] for s in universe["stocks"]}
                     | {g["proxyTicker"] for g in universe["galaxies"]}
                     | {(universe.get("marketProxy") or {}).get("ticker", "SPY")})
    print(f"가격 수집: {len(tickers)}개 티커")
    prices, price_failures = fetch_all_prices(tickers)
    print(f"  성공 {len(prices)} / 실패 {len(price_failures)} {sorted(price_failures)}")

    quality_results, quality_errors = {}, {}
    if not skip_quality:
        targets = select_quality_targets(universe, previous, now_dt, quality_limit)
        print(f"기업 품질 평가 대상: {len(targets)}종목 (후보 우선, 7일+ 경과)")
        try:
            cik_map = fetch_sec_cik_map()
        except Exception as exc:  # noqa: BLE001
            cik_map = {}
            print(f"  SEC ticker map 실패: {exc}", file=sys.stderr)
        prev_stocks = {s["ticker"]: s for s in previous.get("stocks", [])}
        for meta in targets:
            ticker = meta["ticker"]
            cik = cik_map.get(ticker.upper())
            if cik is None:
                quality_errors[ticker] = "SEC 등록 없음 (외국 ADR 등)"
                continue
            try:
                time.sleep(0.15)  # SEC 요청 간격 준수 (초당 10회 제한 이하)
                facts = fetch_company_facts(cik)
                metrics = extract_metrics(facts)
                prev = prev_stocks.get(ticker, {})
                price = None
                if ticker in prices:
                    price = prices[ticker][0][-1]["close"]
                elif prev.get("price"):
                    price = prev["price"]
                market_cap = prev.get("marketCap")
                if price and metrics and metrics.get("shares"):
                    market_cap = int(price * metrics["shares"])
                quality = evaluate_quality(meta, metrics, price, market_cap) if metrics else None
                if quality is None:
                    quality_errors[ticker] = "재무 데이터 부족"
                else:
                    quality_results[ticker] = (quality, metrics)
            except Exception as exc:  # noqa: BLE001
                quality_errors[ticker] = str(exc)[:120]
        print(f"  품질 성공 {len(quality_results)} / 불가 {len(quality_errors)}")

    data = build_data(universe, previous, prices, price_failures,
                      quality_results, quality_errors, now_iso, now_dt)
    tmp_path = data_path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
        fh.write("\n")
    os.replace(tmp_path, data_path)
    meta = data["dataMeta"]
    print(f"data.json 갱신: 가격 {meta['pricedCount']}/{meta['totalCount']}, "
          f"품질 {meta['qualityCount']}, 실패 {[f['ticker'] for f in meta['failures']]}")
    return 0


def offline_test():
    """네트워크 없이 점수 로직 검증."""
    assert clamp(150) == 100 and clamp(-5) == 0
    assert score_label(24.9) == "극단적 공포" and score_label(44.9) == "공포"
    assert score_label(45) == "중립" and score_label(55) == "중립"
    assert score_label(55.1) == "탐욕" and score_label(75) == "극단적 탐욕"
    assert flag_for(34.9, 45) == (FLAG_CANDIDATE, True)
    assert flag_for(34.9, 44.9) == (FLAG_CAUTION, False)
    assert flag_for(75, 50) == (FLAG_OVERHEAT, False)
    assert flag_for(35, 50) == (None, False)
    assert blend(82.4, 54.4) == 76.8  # APP 검산
    assert blend(24.2, 54.4) == 30.2  # INOD 검산
    assert rsi_wilder([float(i) for i in range(1, 40)]) == 100.0
    assert rsi_wilder([float(40 - i) for i in range(39)]) == 0.0
    assert rsi_wilder([10.0] * 30) == 50.0
    bars = [{"date": f"2026-01-{i + 1:02d}", "close": 100.0 + i, "volume": 1000}
            for i in range(28)] + [
           {"date": f"2026-02-{i + 1:02d}", "close": 128.0 + i, "volume": 1000}
           for i in range(28)]
    spy = {b["date"]: 500.0 for b in bars}
    score, components = compute_components(bars, spy)
    assert score is not None and len(components) == 6
    assert abs(sum(c["weight"] for c in components) - 100) == 0
    print("offline-test OK: 점수 산식/라벨/후보 판정/RSI/APP·INOD 검산 통과")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="STOCK UNIVERSE data.json 갱신")
    parser.add_argument("--offline-test", action="store_true",
                        help="네트워크 없이 순수 함수 검증만 실행")
    parser.add_argument("--skip-quality", action="store_true",
                        help="SEC 기업 품질 평가 건너뛰기")
    parser.add_argument("--quality-limit", type=int, default=30,
                        help="한 번에 평가할 최대 종목 수 (기본 30)")
    parser.add_argument("--universe", default=os.path.join(BASE_DIR, "universe.json"))
    parser.add_argument("--data", default=os.path.join(BASE_DIR, "data.json"))
    args = parser.parse_args(argv)
    if args.offline_test:
        return offline_test()
    return run_update(args.universe, args.data,
                      skip_quality=args.skip_quality,
                      quality_limit=args.quality_limit)


if __name__ == "__main__":
    sys.exit(main())
