#!/usr/bin/env python3
"""STOCK UNIVERSE 데이터 갱신 엔진 (GitHub Pages 공개판).

GitHub Actions에서 매일 실행돼 universe.json(분류 메타)을 읽고
Yahoo Finance 일봉 + SEC EDGAR 재무로 data.json을 재생성한다.
표준 라이브러리만 사용한다.

사용법:
    python3 update_data.py                  # 실제 갱신 (네트워크 필요)
    python3 update_data.py --offline-test   # 네트워크 없이 순수 함수 검증
    python3 update_data.py --skip-quality   # 가격/점수만 갱신
    python3 update_data.py --quality-limit 500
    python3 update_data.py --signals-only   # 계약·수주 신호만 갱신

설계 원칙:
- 종목 하나가 실패해도 전체가 죽지 않는다. 실패 종목은 이전 data.json 값을
  유지하고 dataMeta.failures에 기록한다 (VST/SPCX 등).
- 점수 산식은 기존 Space판과 동일하다 (아래 METHODOLOGY 참조).
- 기업 품질(quality)과 데이터 신뢰도(reliability)는 별개 축이다.
- 계약·수주·사업 변화 신호(businessSignals)는 심리/품질 점수에 섞지 않는다.
  SEC 공시(8-K/6-K) 기준 위성 배지·타임라인으로만 따로 표시한다.
"""
from __future__ import annotations

import argparse
import html as html_lib
import json
import math
import os
import re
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
# (github.io가 들어간 UA는 SEC가 403으로 막는 것을 2026-12-26 확인)
SEC_USER_AGENT = "Stock Universe Research admin@lever-point.io"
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
        "watch": "최종 점수 < 35, 섹터 점수 40 이상 45 미만, 품질 평가 있음 → 관찰 · 후보가 아니며 후보 수와 성과 기록에 넣지 않음",
        "caution": "최종 점수 < 35 이고 섹터 점수 < 45 → 주의 · 섹터까지 식음",
        "overheat": "최종 점수 >= 75 → 과열 · 탐욕 구간",
    },
    "holding": (
        "진입과 보유는 분리한다. 후보에서 빠지는 것은 매도 신호가 아니며, "
        "보유 판단은 품질 붕괴, 극단적 탐욕 75 이상 7일 연속, 정한 기간 "
        "도래 때 다시 한다."
    ),
    "displayCap": (
        "상위 표시는 같은 클러스터 최대 2개까지 먼저 보여준다. "
        "후보 전체 목록과 후보 판정 자체는 바꾸지 않는다."
    ),
    "quality": (
        "SEC EDGAR companyfacts 최근 4분기(TTM: 누적+직전 연간-전년 동기 누적) 재무로 "
        "7축(수익성/현금흐름/성장성/재무/경쟁력/주주가치/밸류에이션)을 평가한다. "
        "연간 보고만 있는 해외 filer는 최근 연간 기준이며 기간말을 표시한다. "
        "매출 등 핵심 데이터가 없거나 재무 기간이 18개월을 넘으면 점수를 만들지 않고 "
        "평가 불가로 표시한다. 산업 유형(금융/바이오/성장/자본집약/유틸리티/에너지/일반)별로 "
        "잣대를 달리하고, EBIT/EV·FCF/EV·PBR·F-score 등을 highlights로 보여준다. "
        "후보 종목을 우선하고 평가가 7일 이상 지난 종목을 돌아가며 갱신한다."
    ),
    "reliability": "가격 이력 일수, 재무 평가 여부와 재무 기간의 나이, 갱신 성공 여부로 매기는 데이터 신뢰도. 기업 품질과 별개다.",
    "candidateHistory": (
        "역발상 후보 성과 기록은 공개 화면에 표시하지 않는 개인 기록용 데이터로, "
        "2026-12-29 구현 시점부터 시작하며, 그 이전 후보를 "
        "소급해 만들지 않는다. 후보로 처음 관찰된 날의 공포탐욕·섹터 점수, 품질 "
        "점수/등급, 진입 가격을 고정하고 이후 재계산으로 바꾸지 않는다. 후보에서 "
        "빠져도 기록은 남으며, 빠진 뒤 다시 후보가 되면 새 진입으로 별도 기록한다. "
        "같은 진입 구간 안에서는 중복 기록하지 않는다. 수익률은 진입 가격 대비 현재 "
        "가격(기준 시각 표시)이며 배당과 환율은 반영하지 않는다. 가격 조회에 실패한 "
        "날은 진입·이탈을 판정하지 않는다."
    ),
    "businessSignals": (
        "사업 신호는 SEC EDGAR 공시(8-K/6-K)를 돈 방향으로 나눈다: 매출 계약(고객이 "
        "돈을 냄, 초록 좋은 신호) / 매입 약정·인수(회사가 돈을 냄, 중립이라 상세에만 표시) / "
        "자금조달·주식 발행·계약 해지(빨강 주의 신호). 방향을 확인할 수 없는 계약은 "
        "'기타 계약' 중립으로 두고 배지를 붙이지 않는다. ✦ 위성 배지는 최근 90일 매출 "
        "계약에만, 빨강 ! 배지는 최근 90일 계약 해지에만 붙는다. 자금조달·주식 발행은 "
        "후보 목록·상세에서 빨강 주의로 표시하고, 최근 1년 기록은 상세 타임라인에 "
        "종류별로 남는다. 심리·품질 점수와 후보 판정에는 섞지 않는다. "
        "보도자료로만 발표하고 SEC에 내지 않은 계약은 잡히지 않으며, 규모가 공시되지 "
        "않으면 '규모 비공개'로 표시하고 추정하지 않는다."
    ),
    "sources": ["Yahoo Finance chart API (일봉/거래량)",
                "SEC EDGAR (company_tickers, companyfacts, submissions 8-K/6-K)"],
    "disclaimer": "정보 제공용이며 투자 권유·추천이 아니다. 점수는 과거 가격·공시 기반 휴리스틱이다.",
}

QUALITY_SCHEMA_VERSION = 2  # 재무 추출 방식 변경 시 올리면 전 종목 재평가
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


def is_watch(score, sector_score, quality, candidate=False):
    """관찰 구간: 종목은 공포(<35), 품질은 있으나 섹터가 기준 바로 아래.

    섹터 심리 40 이상 45 미만만 관찰이다. 후보가 아니므로 후보 수와
    candidateHistory에 넣지 않는다. 진입 기준(섹터 45 이상)은 불변.
    """
    if candidate or score is None or sector_score is None:
        return False
    if not isinstance(quality, dict) or quality.get("score") is None:
        return False
    return score < 35 and 40 <= sector_score < 45


def blend(stock_score, sector_score):
    if stock_score is None or sector_score is None:
        return None
    return r1(stock_score * 0.8 + sector_score * 0.2)


# ------------------------------------------------- 계약·수주·사업 변화 신호
# 심리/품질 점수에 섞지 않는 별도 축. SEC 공시(8-K/6-K)만 쓴다.
# 2026-12-27 점검: '계약 체결' 하나로 뭉뚱그리면 대출·인수·주식 발행까지
# 좋은 신호처럼 보인다. 돈 방향으로 나눠 매출 계약만 초록 ✦ 배지를 붙이고,
# 해지·자금조달·주식 발행은 빨강 주의 신호, 매입·인수는 상세에만 남긴다.
SIGNAL_RECENT_DAYS = 90     # 위성 배지가 붙는 기간
SIGNAL_HISTORY_DAYS = 365   # 상세 타임라인에 남는 기간
SIGNAL_MAX_PER_STOCK = 8
SIGNAL_MAX_DOC_FETCHES = 6   # 종목당 원문 확인 상한 (SEC 요청량 제한)

# kind -> (라벨, tone). tone: positive=초록 좋은 신호, negative=빨강 주의 신호,
# neutral=배지 없이 상세 타임라인에만 표시.
SIGNAL_CATEGORIES = {
    "revenue": ("매출 계약", "positive"),
    "purchase": ("매입 약정", "neutral"),
    "acquisition": ("인수", "neutral"),
    "financing": ("자금조달", "negative"),
    "issuance": ("주식 발행", "negative"),
    "termination": ("계약 해지", "negative"),
    "other": ("기타 계약", "neutral"),
}
# 원문 없이도 Item만으로 후보가 되는 8-K 항목
SIGNAL_ITEM_KINDS = {"1.01", "1.02", "2.01", "2.03", "3.02"}

_SIGNAL_PATTERNS = {
    # 고객이 회사에 돈을 내는 계약만 매출 계약이다.
    "revenue": [
        r"awarded (?:a |an |the )?(?:[\w$.,]+ ){0,5}(?:contract|order|award)",
        r"(?:contract|order) award",
        r"received (?:a |an |the )?(?:[\w$.,]+ ){0,4}(?:purchase order|order|contract)",
        r"new (?:customer )?orders?\b.{0,50}(?:from|totaling|valued|worth)",
        r"order backlog|backlog (?:of|reached|grew|increased|totaled)",
        r"selected by .{0,80} to (?:provide|supply|deliver|support)",
        r"customer agreement",
        r"agreement to purchase .{0,140}(?:customer|from the company)",
        r"purchas\w+ .{0,80} from the company",
        r"first (?:[\w-]+ )?customer|signed (?:its |a |an )?(?:first )?customer",
        r"entered into .{0,90}agreement with .{0,70}customer",
        r"supply agreement (?:to supply|for the supply of .{0,70} to (?:the )?(?:customer|client))",
        r"(?:will|to) (?:supply|provide|deliver) .{0,90} to (?:the )?(?:customer|client|u\.s\.|department of)",
        # 전력·에너지 공급 계약 (예: Vistra가 Amazon에 20년 공급). 공급받는
        # 쪽이 회사인 문장("agreed to supply the Company")은 매입이라 제외한다.
        r"(?:has|have) agreed to supply|agreed to supply (?!the company|us\b)",
        r"power purchase agreement .{0,140}(?:supply|sell|provide)",
        r"(?:supply|sell) .{0,90}(?:mw|megawatts?|energy|power) .{0,60}(?:to|for) (?:the )?(?:customer|client)",
        r"services agreement (?:to provide|with .{0,70}customer)",
        r"granted (?:a |an )?.{0,50}license to|license agreement .{0,120}(?:royalt|upfront payment to the company)",
        r"will receive .{0,70}(?:upfront|milestone) payment",
        r"distribution agreement .{0,90}(?:company's products|distribute .{0,50}products)",
        r"(?:\$|USD\s?)[\d,.]+ (?:billion|million) (?:contract|order)",
        r"contract (?:valued at|worth) (?:\$|USD)",
        r"purchase order (?:valued|worth|totaling|from)",
        r"government contract|contract with (?:the )?(?:u\.s\. )?(?:department|army|navy|air force|government)",
    ],
    # 회사가 돈을 내고 사오는 약정. 사업 진전일 수 있으나 매출이 아니다.
    "purchase": [
        r"committed .{0,70}to purchase|commitment to purchase|purchase commitment|minimum purchase",
        r"take-or-pay .{0,90}(?:purchase|deliveries)",
        r"prepayments? .{0,100}(?:supply agreement|future purchases|credited against)",
        r"supply agreement .{0,180}(?:prepayment|to purchase|purchase specified)",
        r"entered into .{0,110}(?:supply|procurement) agreement .{0,180}(?:purchase|prepay)",
        r"agreed to purchase .{0,90}(?:fuel|uranium|equipment|materials|services|capacity|power|electricity|gpus?|chips?)",
        r"purchase obligation",
        r"will purchase .{0,70}(?:from|fuel|equipment|materials|capacity)",
    ],
    "acquisition": [
        r"will acquire|agreed to acquire|agreement to acquire|acquisition of",
        r"acquire (?:all|the outstanding|the shares|the stock|the assets|the business)",
        r"merger agreement|business combination agreement",
        r"tender offer .{0,120}(?:acquisition|all .{0,50}shares)",
        r"stock purchase agreement|share purchase agreement|asset purchase agreement",
        r"completed .{0,50}acquisition|consummated .{0,50}acquisition|acquisition .{0,30}of all",
        r"definitive agreement .{0,110}(?:acquire|acquisition|merger)",
    ],
    "financing": [
        r"credit agreement|credit facility|bridge facility|loan agreement|loan facility",
        r"term loan|revolving (?:credit )?facility|senior secured (?:term )?loan",
        r"indenture|notes offering|offering of .{0,50}(?:notes|debentures)",
        r"issued .{0,60}(?:senior )?(?:secured |unsecured )?(?:notes|debentures)",
        r"convertible (?:senior )?notes|debt financing|note purchase agreement",
        r"securitization facility|accounts receivable securitization",
        r"borrowed .{0,60}under .{0,40}(?:credit|loan|facility)",
        r"principal amount of .{0,40}(?:loan|facility|notes)",
    ],
    "issuance": [
        r"share issuance|issuance of .{0,70}shares|issued .{0,70}shares of",
        r"shares .{0,50}issued to|may elect to issue .{0,70}shares",
        r"offering of .{0,50}(?:common stock|shares)|public offering .{0,70}shares",
        r"equity distribution agreement|at-the-market (?:offering|program|sales)",
        r"sale of .{0,50}shares of common stock",
        r"offer and sale of .{0,60}shares|underwriting agreement .{0,160}(?:shares of|common stock)",
    ],
    "termination": [
        r"(?:company|parties|registrant) terminated .{0,70}agreement",
        r"notice of termination|termination (?:of the|notice).{0,70}agreement",
        r"agreement .{0,50}(?:was|has been) terminated",
        r"terminated the .{0,60}agreement",
    ],
}
_SIGNAL_RES = {kind: [re.compile(p, re.IGNORECASE) for p in pats]
               for kind, pats in _SIGNAL_PATTERNS.items()}
# 자사주 매입·인사·보상·임대 계약은 사업 신호가 아니다. 본문 앞부분이
# 이런 내용뿐이면 제외한다 (예: Salesforce 자사주 매입 ASR이 자금조달로
# 오분류되는 것 방지). 인수·매출 계약이 앞에 함께 있으면 제외하지 않는다.
_SIGNAL_EXCLUDE_RE = re.compile(
    r"share repurchase|stock repurchase|employment agreement|severance"
    r"|retention agreement|compensation (?:plan|agreement)|lease agreement"
    r"|retirement plan|pension plan", re.IGNORECASE)
# 방향을 알 수 없는 일반 계약 표현 (배지 없음)
_SIGNAL_GENERIC_RE = re.compile(
    r"entered into (?:a |an |the )?(?:definitive |material )?(?:\w+ ){0,3}agreement"
    r"|signed (?:a |an |the )?(?:[\w$.,]+ ){0,4}(?:contract|agreement)"
    r"|(?:supply|collaboration|partnership|license|distribution|services) agreement"
    r"|definitive agreement|joint venture|statement of work",
    re.IGNORECASE)
_SIGNAL_AMOUNT_RE = re.compile(
    r"(?:\$|USD\s?|US\$)\s?([\d,]+(?:\.\d+)?)\s*(billion|million|trillion|bn|mn)\b",
    re.IGNORECASE)
_SIGNAL_CONTEXT_WORDS = ("contract", "order", "agreement", "award", "backlog",
                         "purchase", "customer", "acquisition", "merger",
                         "tender", "loan", "facility", "credit", "notes",
                         "prepayment", "consideration", "principal")
_SIGNAL_SCALE_CUE_RE = re.compile(
    r"valued at|worth|total (?:value|consideration|amount)|aggregate (?:value|consideration|amount|principal)"
    r"|purchase price|consideration of|up to|totaling|contract value"
    r"|order (?:value|worth)|backlog of|principal amount|amount of"
    r"|for (?:\$|USD\s?|US\$)|in the amount of", re.IGNORECASE)


def strip_html(text):
    """공시 원문 HTML → 평문 (태그 제거, 공백 정규화)."""
    if not text:
        return ""
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html_lib.unescape(text)).strip()


def _signal_body(text):
    """8-K 머리말(회사명·주소 등)을 건너뛰고 Item 본문부터 본다."""
    if not text:
        return ""
    idx = text.find("Item ", 400)
    return text[idx:] if idx > 0 else text


def _category_scores(text):
    """종류별 패턴 점수. 본문 앞쪽에서 맞으면 가중치를 더 준다."""
    body = _signal_body(text)
    scores = {}
    for kind, regexes in _SIGNAL_RES.items():
        score = 0
        for rx in regexes:
            m = rx.search(body)
            if m:
                score += 3 if m.start() < 2000 else 2
        if score:
            scores[kind] = score
    return scores


def signal_keyword_hit(text):
    return bool(text) and bool(_category_scores(text)
                               or _SIGNAL_GENERIC_RE.search(_signal_body(text)))


def extract_signal_scale(text):
    """신호 문맥 문장 안의 공시 금액만 뽑는다. 없으면 '규모 비공개'.

    금액 없는 계약을 금액 있는 것처럼 만들지 않는다 (추정 금지).
    """
    if not text:
        return "규모 비공개"
    best = None
    for sentence in re.split(r"(?<=[.!?])\s+", _signal_body(text)):
        low = sentence.lower()
        if not any(word in low for word in _SIGNAL_CONTEXT_WORDS):
            continue
        if "repurchase" in low or "buyback" in low:
            continue
        amount_before_noun = re.search(
            r"(?:\$|USD\s?|US\$)\s?[\d,]+(?:\.\d+)?\s*"
            r"(?:billion|million|trillion|bn|mn)\s+"
            r"(?:\w+\s+){0,2}?(?:contract|order|agreement|award|backlog|loan|facility|notes|purchase)",
            sentence, re.IGNORECASE)
        if not amount_before_noun and not _SIGNAL_SCALE_CUE_RE.search(sentence):
            continue
        for num, unit in _SIGNAL_AMOUNT_RE.findall(sentence):
            try:
                value = float(num.replace(",", ""))
            except ValueError:
                continue
            mult = {"billion": 1e9, "bn": 1e9, "million": 1e6, "mn": 1e6,
                    "trillion": 1e12}[unit.lower()]
            amount = value * mult
            if 1e6 <= amount <= 2e12 and (best is None or amount > best):
                best = amount
    if best is None:
        return "규모 비공개"
    if best >= 1e9:
        return f"공시 금액 ${best / 1e9:.1f}B"
    return f"공시 금액 ${best / 1e6:.0f}M"


def classify_signal_filing(form, items, text):
    """공시 1건 → (kind, 라벨, tone) 또는 None(신호 아님).

    돈 방향으로 나눈다: 매출 계약(초록) / 매입 약정·인수(중립, 상세만) /
    자금조달·주식 발행·계약 해지(빨강 주의). 방향을 확인할 수 없는
    1.01 계약은 '기타 계약' 중립으로 두고 배지를 붙이지 않는다.
    """
    form = (form or "").upper()
    item_set = {i.strip() for i in (items or "").split(",") if i.strip()}
    # 8-K12B 같은 변형 서식은 제외하고 8-K/6-K 본서식만 신호로 본다
    if form not in ("8-K", "8-K/A", "6-K", "6-K/A"):
        return None
    scores = _category_scores(text) if text else {}
    if text and "2.01" not in item_set:
        head = _signal_body(text)[:2000]
        business_head = any(
            rx.search(head) for kind in ("revenue", "purchase", "acquisition")
            for rx in _SIGNAL_RES[kind])
        if _SIGNAL_EXCLUDE_RE.search(head) and not business_head:
            return None

    if form.startswith("8-K") and "1.02" in item_set:
        # 신용 약정 해지만이면 계약 해지(빨강)가 아니라 자금조달 종료로 본다.
        business = any(scores.get(k) for k in
                       ("revenue", "purchase", "acquisition", "termination"))
        if scores.get("financing") and not business:
            return "financing", "자금조달 종료", "neutral"
        return "termination", "계약 해지", "negative"
    if form.startswith("8-K") and "2.01" in item_set:
        body = _signal_body(text or "")
        if (re.search(r"completed .{0,50}(?:disposition|sale of)"
                      r"|sold (?:the )?(?:assets|business|subsidiary)",
                      body, re.IGNORECASE)
                and not scores.get("acquisition")):
            return "other", "자산 매각", "neutral"
        return "acquisition", "인수 완료", "neutral"

    # 1.01(주요 계약)이 함께 있으면 그 계약의 방향이 본론이고,
    # 딸려온 자금조달(2.03)·주식 발행(3.02)은 보조로 본다.
    weights = {"revenue": 1.3, "purchase": 1.3, "acquisition": 1.3,
               "financing": 1.0, "issuance": 1.0, "termination": 1.1}
    if "1.01" in item_set:
        weights["financing"] = weights["issuance"] = 0.6
    ranked = sorted(
        ((score * weights.get(kind, 1.0), score, kind)
         for kind, score in scores.items() if kind != "termination"),
        reverse=True)
    # 자금조달·주식 발행 패턴이 하나만 걸린 1.01도, 사업 계약 표현이
    # 전혀 없으면 그 방향으로 확정한다 (가중치 때문에 기타로 새지 않게).
    business = any(scores.get(k) for k in
                   ("revenue", "purchase", "acquisition"))
    if ranked and (ranked[0][0] >= 3.4
                   or (ranked[0][1] >= 3 and not business
                       and ranked[0][2] in ("financing", "issuance"))):
        kind = ranked[0][2]
        label, tone = SIGNAL_CATEGORIES[kind]
        return kind, label, tone
    if scores.get("termination", 0) >= 3 and (item_set & {"7.01", "8.01"}
                                               or form.startswith("6-K")):
        return "termination", "계약 해지", "negative"

    # Item만으로 확정되는 경우 (원문이 없거나 방향 표현이 없을 때)
    if form.startswith("8-K"):
        if "2.03" in item_set and "1.01" not in item_set:
            return "financing", "자금조달", "negative"
        if "3.02" in item_set and "1.01" not in item_set:
            return "issuance", "주식 발행", "negative"
        if "1.01" in item_set:
            return "other", "기타 계약", "neutral"
        if item_set & {"8.01"} and text and _SIGNAL_GENERIC_RE.search(
                _signal_body(text)):
            return "other", "기타 계약", "neutral"
        return None
    # 6-K: 방향 표현이 있을 때만 (위에서 처리), 일반 계약 표현은 중립으로
    if text and _SIGNAL_GENERIC_RE.search(_signal_body(text)):
        return "other", "기타 계약", "neutral"
    return None


def filing_url(cik, accession, primary_document):
    acc = (accession or "").replace("-", "")
    return (f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc}/"
            f"{primary_document}")


def extract_business_signals(payload, cik, now_dt, fetch_text=None):
    """SEC submissions JSON → 사업 신호 목록 (최신순, 최대 8건).

    fetch_text(url) -> 원문 평문. 돈 방향 분류와 규모 추출에 쓴다.
    원문 확인에 실패해도 Item 확정 신호는 방향 미확인(중립)으로 남긴다.
    """
    recent = ((payload.get("filings") or {}).get("recent") or {})
    forms = recent.get("form") or []
    cutoff = (now_dt - timedelta(days=SIGNAL_HISTORY_DAYS)).strftime("%Y-%m-%d")
    signals = []
    seen_accessions = set()
    doc_fetches = 0
    for i, form in enumerate(forms):
        form_u = (form or "").upper()
        if form_u not in ("8-K", "8-K/A", "6-K", "6-K/A"):
            continue
        date = (recent.get("filingDate") or [""] * len(forms))[i] or ""
        if date < cutoff:
            continue
        accession = (recent.get("accessionNumber") or [""] * len(forms))[i] or ""
        if accession in seen_accessions:
            continue
        items = (recent.get("items") or [""] * len(forms))[i] or ""
        primary = (recent.get("primaryDocument") or [""] * len(forms))[i] or ""
        item_set = {x.strip() for x in items.split(",") if x.strip()}
        candidate = bool(form_u.startswith("6-K")
                         or item_set & (SIGNAL_ITEM_KINDS | {"7.01", "8.01"}))
        if not candidate:
            continue
        url = filing_url(cik, accession, primary) if primary else None
        text = None
        if fetch_text and url and doc_fetches < SIGNAL_MAX_DOC_FETCHES:
            doc_fetches += 1
            try:
                text = fetch_text(url)
            except Exception:  # noqa: BLE001 - 원문 실패는 신호별로 격리
                text = None
        classified = classify_signal_filing(form_u, items, text)
        if not classified:
            continue
        kind, label, tone = classified
        seen_accessions.add(accession)
        signals.append({
            "date": date,
            "form": form_u,
            "item": ",".join(sorted(item_set)) or None,
            "kind": kind,
            "label": label,
            "tone": tone,
            "scale": extract_signal_scale(text),
            "url": url,
            "accession": accession,
        })
        if len(signals) >= SIGNAL_MAX_PER_STOCK:
            break
    signals.sort(key=lambda s: s["date"], reverse=True)
    return signals


def has_recent_signal(signals, now_dt, tones=None):
    """최근 90일 신호 여부. tones를 주면 그 tone만 센다 (배지용)."""
    cutoff = (now_dt - timedelta(days=SIGNAL_RECENT_DAYS)).strftime("%Y-%m-%d")
    return any((s.get("date") or "") >= cutoff
               and (tones is None or s.get("tone") in tones)
               for s in signals or [])


def signal_meta_counts(stocks, now_dt):
    """최근 90일 집계. 행성 배지는 매출 계약(초록)과 계약 해지(빨강)만 붙인다.

    자금조달·주식 발행은 흔한 공시라 배지까지 붙이면 지도가 시끄러워진다.
    후보 목록·상세에서 빨강 주의로만 표시하고 caution으로 따로 센다.
    """
    cutoff = (now_dt - timedelta(days=SIGNAL_RECENT_DAYS)).strftime("%Y-%m-%d")

    def count(pred):
        return sum(1 for s in stocks
                   if any(pred(sig) and (sig.get("date") or "") >= cutoff
                          for sig in s.get("businessSignals") or []))
    good = count(lambda sig: sig.get("kind") == "revenue")
    bad = count(lambda sig: sig.get("kind") == "termination")
    caution = count(lambda sig: sig.get("tone") == "negative")
    badge = count(lambda sig: sig.get("kind") in ("revenue", "termination"))
    return {"signalRecentCount": badge, "signalGoodCount": good,
            "signalBadCount": bad, "signalCautionCount": caution,
            "signalStockCount": sum(1 for s in stocks
                                    if s.get("businessSignals"))}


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
        if quality.get("periodLabel", "").find("최근 연간") >= 0:
            reasons.append("재무 연간 보고 기준")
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
    # 재무 기간 자체의 나이 (연간 보고 해외 filer는 기간말이 최대 ~1년 전일 수
    # 있어 완만하게, 1년 초과부터 본격 감점한다)
    if financial_period and now:
        try:
            period_dt = datetime.fromisoformat(str(financial_period)[:10])
            age_days = (now.replace(tzinfo=None) - period_dt).days
            if age_days > 1500:
                reasons.append(f"재무 기간 오래됨 ({financial_period})")
                score -= 60
            elif age_days > 730:
                reasons.append(f"재무 기간 오래됨 ({financial_period})")
                score -= 35
            elif age_days > 365:
                reasons.append(f"재무 기간 1년 초과 ({financial_period})")
                score -= 20
            elif age_days > 180:
                reasons.append(f"재무 기간 {age_days // 30}개월 전 ({financial_period})")
                score -= 5
        except ValueError:
            pass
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

# 개념 후보: us-gaap / ifrs-full(해외 filer 20-F·40-F) 태그 변형을 모두 나열한다.
# 실제 선택은 _entries가 "가장 최근 기간말" 기준으로 한다. 옛 태그에 옛 값만
# 남아 있어도(예: AEM us-gaap Revenues 2009년) 최근 태그(ifrs Revenue)가 이긴다.
CONCEPTS = {
    # 총매출 태그(Revenues/Revenue)를 계약 매출 부분 태그보다 우선한다.
    # (SPOT·MELI·SE처럼 계약 태그가 부분 매출인 경우 방지. 최신 기간말이
    #  다르면 _entries가 최신 쪽을 고르므로 옛 총매출 태그에 묶이지 않는다)
    "revenue": ["Revenues", "Revenue", "RevenuesNetOfInterestExpense",
                "RegulatedAndUnregulatedOperatingRevenue",
                "RevenueFromContractWithCustomerExcludingAssessedTax",
                "RevenueFromContractWithCustomerIncludingAssessedTax",
                "RevenueFromContractsWithCustomers",
                "SalesRevenueNet", "RevenueFromSaleOfGoods"],
    "operating_income": ["OperatingIncomeLoss",
                         "ProfitLossFromOperatingActivities"],
    "net_income": ["NetIncomeLoss", "ProfitLoss"],
    "gross_profit": ["GrossProfit"],
    "ocf": ["NetCashProvidedByUsedInOperatingActivities",
            "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
            "CashFlowsFromUsedInOperatingActivities"],
    "capex": ["PaymentsToAcquirePropertyPlantAndEquipment",
              "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
              "PaymentsToAcquireProductiveAssets"],
    "interest": ["InterestExpense", "InterestExpenseDebt", "FinanceCosts"],
    "assets": ["Assets"],
    "assets_current": ["AssetsCurrent", "CurrentAssets"],
    "liabilities": ["Liabilities"],
    "liabilities_current": ["LiabilitiesCurrent", "CurrentLiabilities"],
    "equity": ["StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
               "StockholdersEquity", "Equity",
               "EquityAttributableToOwnersOfParent"],
    "cash": ["CashAndCashEquivalentsAtCarryingValue", "CashAndCashEquivalents",
             "Cash"],
    "debt_noncurrent": ["LongTermDebtNoncurrent",
                        "NoncurrentPortionOfNoncurrentBorrowings",
                        "LongtermBorrowings", "BorrowingsNoncurrent"],
    "debt_current": ["LongTermDebtCurrent", "DebtCurrent",
                     "CurrentPortionOfLongTermDebt", "ShorttermBorrowings",
                     "BorrowingsCurrent"],
    "shares": ["CommonStockSharesOutstanding", "NumberOfSharesOutstanding"],
}

_PERIODIC_FORMS = ("10-K", "10-Q", "20-F", "40-F", "6-K")


def _form_rank(form):
    """정기보고서 값을 우선한다 (DEF 14A의 반올림 값 등이 섞이는 것 방지)."""
    form = (form or "").upper()
    for i, prefix in enumerate(_PERIODIC_FORMS):
        if form.startswith(prefix):
            return len(_PERIODIC_FORMS) - i
    return 0


def _entries(facts, concept_names, unit_hint=None, preferred_unit=None):
    """companyfacts에서 개념 후보 중 가장 최근 기간말을 가진 시리즈를 고른다.

    - unit_hint="USD": 통화 단위(3글자) 시리즈 대상. USD가 아니어도
      (EUR/DKK/CAD 등 해외 filer) 버리지 않고, 통화는 _unit으로 남긴다.
      호출측이 환율을 적용한다.
    - unit_hint="shares": 주식수 단위만.
    - 선택 기준: 최신 기간말 > 선호 통화 > USD > 개념 우선순위 > 항목 수.
      옛 태그에 옛 값만 있으면 최근 태그가 이기고, 같은 기간말이면
      우선순위 개념(총매출)이 부분 매출 태그보다 이긴다.
    """
    series = []
    taxonomies = ("us-gaap", "ifrs-full", "dei")
    for tax_idx, taxonomy in enumerate(taxonomies):
        tax = (facts.get("facts") or {}).get(taxonomy) or {}
        for concept_idx, name in enumerate(concept_names):
            node = tax.get(name)
            if not node:
                continue
            for unit, items in (node.get("units") or {}).items():
                if unit_hint == "shares":
                    if unit != "shares":
                        continue
                elif unit_hint == "USD":
                    if not (len(unit) == 3 and unit.isalpha() and unit.isupper()):
                        continue
                entries = [{**it, "_concept": name, "_unit": unit,
                            "_taxonomy": taxonomy}
                           for it in items
                           if it.get("val") is not None and it.get("end")]
                if not entries:
                    continue
                latest_end = max(e["end"] for e in entries)
                score = (latest_end,
                         1 if preferred_unit and unit == preferred_unit else 0,
                         1 if unit == "USD" else 0,
                         -concept_idx, -tax_idx, len(entries))
                series.append((score, entries))
    if not series:
        return []
    series.sort(key=lambda x: x[0], reverse=True)
    return series[0][1]


def _days(start, end):
    try:
        return (datetime.fromisoformat(end) - datetime.fromisoformat(start)).days
    except (ValueError, TypeError):
        return None


def _dedupe_periods(entries):
    """같은 (start,end)면 정기보고서·나중 제출(filed) 값 우선."""
    best = {}
    for e in entries:
        key = (e.get("start"), e["end"])
        rank = (_form_rank(e.get("form")), e.get("filed") or "")
        if key not in best or rank >= best[key][0]:
            best[key] = (rank, e)
    return [v[1] for v in best.values()]


def _dedupe_by_end(entries):
    """같은 end면 정기보고서·나중 제출(filed) 값 우선."""
    best = {}
    for e in entries:
        key = e["end"]
        rank = (_form_rank(e.get("form")), e.get("filed") or "")
        if key not in best or rank >= best[key][0]:
            best[key] = (rank, e)
    return sorted((v[1] for v in best.values()),
                  key=lambda e: e["end"], reverse=True)


def _ttm_candidates(entries):
    """가능한 모든 TTM 구성 후보 [(기간말, 값, 방식)].

    미국 filer는 4분기 단독 기간을 보고하지 않는다(10-K 연간만). 그래서
    분기 4개 합만으로는 TTM을 만들 수 없고, 표준 방식인
    "최근 누적(YTD) + 직전 연간(FY) - 전년 동기 누적"이 필요하다.
    """
    flows = _dedupe_periods([e for e in entries if e.get("start")])
    for e in flows:
        e["_dur"] = _days(e["start"], e["end"]) or 0
    candidates = []
    annuals = [e for e in flows if 300 <= e["_dur"] <= 400]
    for e in annuals:
        candidates.append((e["end"], e["val"], "annual"))
    # 누적(YTD) + 직전 연간 - 전년 동기 누적
    for cur in flows:
        if not (60 <= cur["_dur"] < 300):
            continue
        for prior_ytd in flows:
            if abs(prior_ytd["_dur"] - cur["_dur"]) > 15:
                continue
            end_gap = _days(prior_ytd["end"], cur["end"]) or 0
            start_gap = _days(prior_ytd["start"], cur["start"]) or 0
            if not (330 <= end_gap <= 400 and 330 <= start_gap <= 400):
                continue
            for annual in annuals:
                start_diff = _days(prior_ytd["start"], annual["start"])
                if start_diff is not None and abs(start_diff) <= 15:
                    candidates.append(
                        (cur["end"], cur["val"] + annual["val"] - prior_ytd["val"],
                         "ttm"))
                    break
    # 단독 분기 4개 합 (해외 filer 6-K 등 분기가 다 있는 경우)
    quarterly = _dedupe_by_end([e for e in flows if 60 <= e["_dur"] <= 120])
    for i in range(len(quarterly) - 3):
        top = quarterly[i:i + 4]
        span = _days(top[-1]["end"], top[0]["end"]) or 999
        gaps_ok = all(50 <= (_days(top[j + 1]["end"], top[j]["end"]) or 0) <= 140
                      for j in range(3))
        if span <= 420 and gaps_ok:
            candidates.append((top[0]["end"], sum(e["val"] for e in top), "ttm4q"))
    return candidates


def ttm_value(entries):
    """흐름 항목의 TTM. 반환 (값, 전기값, 기간말, 방식) 또는 (None,None,None,None).

    방식: 'ttm' 누적+연간-전년누적 / 'ttm4q' 최근 4분기 합 /
          'annual' 최근 연간 / 'annualized' 누적 연환산(후보가 없을 때만).
    가장 최근 기간말의 구성을 고른다. 같은 기간말이면 연간(실측)을 우선한다.
    """
    candidates = _ttm_candidates(entries)
    flows = _dedupe_periods([e for e in entries if e.get("start")])
    latest_flow_end = max((e["end"] for e in flows), default=None)
    if candidates:
        method_rank = {"annual": 3, "ttm": 2, "ttm4q": 1}
        candidates.sort(key=lambda c: (c[0], method_rank.get(c[2], 0)),
                        reverse=True)
        end, val, method = candidates[0]
        # 태그 전환 등으로 최근 누적은 있는데 TTM 구성 후보가 옛날뿐이면
        # 옛 후보를 쓰지 않고 최근 누적을 연환산한다 (FISV형 오류 방지).
        stale_candidate = (latest_flow_end
                           and (_days(end, latest_flow_end) or 0) > 100)
        if not stale_candidate:
            prior = None
            prior_candidates = []
            for c_end, c_val, _ in candidates:
                gap = _days(c_end, end) or 0
                if 300 <= gap <= 430:
                    prior_candidates.append((abs(gap - 365), c_val))
            if prior_candidates:
                prior = min(prior_candidates)[1]
            return val, prior, end, method
    ytd = _dedupe_by_end(
        [e for e in flows if 60 <= (_days(e["start"], e["end"]) or 0) < 300])
    if ytd:
        e = ytd[0]
        dur = _days(e["start"], e["end"]) or 365
        if dur >= 130:
            prior = None
            for other in ytd[1:]:
                other_dur = _days(other["start"], other["end"]) or 0
                gap = _days(other["end"], e["end"]) or 0
                if abs(other_dur - dur) <= 15 and 330 <= gap <= 400:
                    prior = other["val"] * 365.0 / other_dur
                    break
            return e["val"] * 365.0 / dur, prior, e["end"], "annualized"
        total = sum(x["val"] for x in ytd[:4])
        return total * 4.0 / min(len(ytd), 4), None, ytd[0]["end"], "annualized"
    if candidates:
        end, val, method = candidates[0]
        return val, None, end, method
    return None, None, None, None


def instant_value(entries):
    """재무상태표 항목 최신값과 약 1년 전 값. (값, 전기값, 기간말)"""
    instants = _dedupe_by_end([e for e in entries if not e.get("start")])
    if not instants:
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


# 핵심 재무가 이보다 오래되면 품질 평가를 하지 않는다. 연간 보고 해외 filer도
# 기간말 기준 최대 ~15개월이면 새 연간이 나와야 하므로 18개월을 상한으로 둔다.
MAX_FINANCIAL_AGE_DAYS = 550


def extract_metrics(facts, now=None):
    """companyfacts → 지표 dict. 평가 불가 사유는 quality_error에 남긴다."""
    if not facts or not facts.get("facts"):
        return None
    now = now or datetime.now(timezone.utc)
    m = {}
    # 보고 통화 먼저 확정 (매출 → 순이익 → 자산 순), 나머지는 같은 통화 선호
    currency = None
    for key in ("revenue", "net_income", "assets"):
        probe = _entries(facts, CONCEPTS[key], "USD")
        if probe:
            currency = probe[0]["_unit"]
            break
    m["currency"] = currency
    period_end = None
    method = None
    for key in ("revenue", "operating_income", "net_income", "gross_profit",
                "ocf", "capex", "interest"):
        entries = _entries(facts, CONCEPTS[key], "USD", preferred_unit=currency)
        val, prior, end, how = ttm_value(entries)
        m[key] = val
        m[key + "_prior"] = prior
        m[key + "_end"] = end
        m[key + "_unit"] = entries[0]["_unit"] if entries else None
        if key == "revenue" and end:
            period_end, method = end, how
        if period_end is None and end:
            period_end, method = end, how
    for key in ("assets", "assets_current", "liabilities", "liabilities_current",
                "equity", "cash", "debt_noncurrent", "debt_current"):
        entries = _entries(facts, CONCEPTS[key], "USD", preferred_unit=currency)
        val, prior, end = instant_value(entries)
        m[key] = val
        m[key + "_prior"] = prior
        m[key + "_end"] = end
        m[key + "_unit"] = entries[0]["_unit"] if entries else None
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
    # 평가 불가 사유를 명시한다. 핵심 데이터 결측·고령 기간은 점수를 만들지 않는다.
    quality_error = None
    period_age_days = None
    if period_end:
        try:
            period_age_days = (now.replace(tzinfo=None)
                               - datetime.fromisoformat(period_end)).days
        except ValueError:
            pass
    m["period_age_days"] = period_age_days
    if m.get("revenue") is None:
        quality_error = "매출 데이터 없음 (SEC 공시 태그에서 확인 불가)"
    elif period_age_days is not None and period_age_days > MAX_FINANCIAL_AGE_DAYS:
        quality_error = f"재무 기간 오래됨 ({period_end})"
    elif m.get("net_income") is None and m.get("ocf") is None:
        quality_error = "순이익·영업현금흐름 데이터 없음"
    m["quality_error"] = quality_error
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
    # 핵심 데이터 결측·고령 재무 기간은 점수를 만들지 않는다 (결측 만점 방지)
    if m.get("quality_error") or m.get("revenue") is None:
        return None
    if (m.get("period_age_days") or 0) > MAX_FINANCIAL_AGE_DAYS:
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

    # 가격 기반 지표가 하나도 없으면 밸류에이션은 중립 아래로 고정하고 표시한다.
    # (현금 runway만으로 밸류에이션 만점이 나오는 것을 막는다)
    valuation_limited = all(x is None for x in (psr, ebit_ev, fcf_ev, pbr))
    if valuation_limited:
        valuation = 45.0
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
    if valuation_limited:
        flags.append("밸류에이션 평가 제한")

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
    elif m.get("method") == "annual":
        period_label = f"{m['period_end']}까지 최근 연간 · SEC 공시"
    else:
        period_label = f"{m['period_end']}까지 최근 4분기 · SEC 공시"
    return {
        "score": r1(total),
        "grade": grade_for(total),
        "verdict": verdict_for(ex_val, valuation),
        "archetype": archetype,
        "archetypeLabel": ARCHETYPE_LABELS[archetype],
        "periodLabel": period_label,
        "periodEnd": m["period_end"],
        "method": m.get("method"),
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


def http_get_text(url, user_agent, timeout=25, max_bytes=2_000_000):
    req = urllib.request.Request(url, headers={
        "User-Agent": user_agent, "Accept": "text/html,application/xhtml+xml"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(max_bytes)
    return raw.decode("utf-8", errors="ignore")


def fetch_submissions(cik):
    url = f"https://data.sec.gov/submissions/CIK{cik:010d}.json"
    return http_get_json(url, SEC_USER_AGENT, timeout=40)


def collect_business_signals(universe, cik_map, now_dt):
    """전 종목 사업 신호 수집. (성공 dict, 실패 dict) 반환.

    SEC 요청 간격을 지켜 수집한다 (fair-access 초당 10회 제한 이하).
    종목 하나가 실패해도 전체가 죽지 않는다.
    """
    results, errors = {}, {}

    def fetch_text(url):
        time.sleep(0.2)
        return strip_html(http_get_text(url, SEC_USER_AGENT))

    def collect_one(meta):
        ticker = meta["ticker"]
        cik = cik_map.get(ticker.upper())
        if cik is None:
            return ticker, None, "SEC 등록 없음 (외국 ADR 등)"
        try:
            time.sleep(0.2)
            payload = fetch_submissions(cik)
            return ticker, extract_business_signals(
                payload, cik, now_dt, fetch_text=fetch_text), None
        except Exception as exc:  # noqa: BLE001
            return ticker, None, str(exc)[:120]

    # 워커 3개 × 요청 간격 0.2초 = SEC fair-access(초당 10회) 이하 유지
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(collect_one, meta)
                   for meta in universe["stocks"]]
        for fut in as_completed(futures):
            ticker, signals, error = fut.result()
            if error:
                errors[ticker] = error
            else:
                results[ticker] = signals
    return results, errors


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


def sane_market_cap(derived, meta_market_cap):
    """주식수×가격 시총이 universe 근사 시총과 2배 이상 괴리하면 근사값 우선.

    ADR 비율(TSM/PDD/BHP)이나 주식 종류 일부만 잡히는 경우(BRK-B/MA/V/TEM)
    SEC 주식수 기반 시총이 수 배 왜곡된다. universe marketCap은 근사
    초기값이므로, 괴리가 크면 왜곡으로 보고 근사값을 쓴다.
    """
    if derived and meta_market_cap:
        if derived > 2 * meta_market_cap or derived < meta_market_cap / 2:
            return meta_market_cap
    return derived


CANDIDATE_HISTORY_RULE = (
    "2026-12-29 구현 시점부터 기록하며 이전 후보는 소급하지 않는다. "
    "진입 시점 값은 고정되고, 후보에서 빠져도 기록은 남는다. "
    "빠진 뒤 다시 후보가 되면 새 진입으로 별도 기록하고, 같은 진입 구간에서는 "
    "중복 기록하지 않는다. 수익률은 진입 가격 대비 현재 가격이며 "
    "배당·환율은 반영하지 않는다."
)


def _kst_date(now_dt):
    if ZoneInfo is not None:
        return now_dt.astimezone(ZoneInfo("Asia/Seoul")).date().isoformat()
    return (now_dt + timedelta(hours=9)).date().isoformat()


def update_candidate_history(previous, stocks, now_iso, now_dt):
    """역발상 후보 진입 기록을 누적한다. data.json 안에 저장돼 매일 커밋된다.

    규칙:
    - 기록은 구현 시점부터 시작한다(과거 백필 없음). 첫 실행에서는 그날
      관찰된 현재 후보가 첫 진입 기록이 된다.
    - 진입 값(날짜·점수·품질·가격)은 고정되며 이후 재계산으로 바뀌지 않는다.
    - 후보에서 빠지면 status만 exited로 바뀌고 기록은 남는다.
    - 빠진 뒤 다시 후보가 되면 새 진입으로 별도 기록한다. 같은 진입 구간
      (status=active)에서는 중복 기록하지 않는다.
    - 가격 조회 실패(ok=False)인 날은 진입·이탈을 판정하지 않는다.
    - 수익률은 진입 가격 대비 현재 가격. 배당·환율 미반영.
    """
    prev_hist = previous.get("candidateHistory") or {}
    entries = [dict(e) for e in prev_hist.get("entries", [])]
    started_at = prev_hist.get("startedAt") or now_iso
    entry_date = _kst_date(now_dt)
    by_ticker = {s["ticker"]: s for s in stocks}
    open_entry = {e["ticker"]: e for e in entries if e.get("status") == "active"}
    existing_ids = {e.get("id") for e in entries}

    for stock in stocks:
        if not stock.get("ok"):
            continue  # 조회 실패일에는 진입·이탈 판정 없음
        ticker = stock["ticker"]
        current = open_entry.get(ticker)
        if stock.get("candidate"):
            if current is None and stock.get("price"):
                quality = stock.get("quality") or {}
                entry_id = f"{ticker}-{entry_date}"
                suffix = 2
                while entry_id in existing_ids:
                    entry_id = f"{ticker}-{entry_date}-{suffix}"
                    suffix += 1
                existing_ids.add(entry_id)
                current = {
                    "id": entry_id,
                    "ticker": ticker,
                    "name": stock.get("name"),
                    "entryDate": entry_date,
                    "recordedAt": now_iso,
                    "entryPriceAsOf": stock.get("asOf"),
                    "score": stock.get("score"),
                    "sectorScore": stock.get("sectorScore"),
                    "qualityScore": quality.get("score"),
                    "qualityGrade": quality.get("grade"),
                    "entryPrice": stock.get("price"),
                    "currency": stock.get("currency") or "USD",
                    "status": "active",
                    "lastCandidateDate": entry_date,
                    "exitedDate": None,
                    "currentPrice": stock.get("price"),
                    "currentAsOf": stock.get("asOf"),
                    "returnPercent": 0.0,
                }
                entries.append(current)
                open_entry[ticker] = current
            elif current is not None:
                current["lastCandidateDate"] = entry_date
        elif current is not None:
            current["status"] = "exited"
            current["exitedDate"] = entry_date
            del open_entry[ticker]

    # 현재 가격·수익률만 갱신한다. 진입 값은 건드리지 않는다.
    for entry in entries:
        stock = by_ticker.get(entry["ticker"])
        if not stock or not stock.get("ok") or not stock.get("price"):
            continue
        entry["currentPrice"] = stock["price"]
        entry["currentAsOf"] = stock.get("asOf")
        if entry.get("entryPrice"):
            entry["returnPercent"] = round(
                (stock["price"] / entry["entryPrice"] - 1) * 100, 2)

    entries.sort(key=lambda e: (e.get("entryDate") or "",
                                e.get("qualityScore") or -1), reverse=True)
    return {
        "startedAt": started_at,
        "updatedAt": now_iso,
        "rule": CANDIDATE_HISTORY_RULE,
        "entries": entries,
    }


def build_data(universe, previous, prices, price_failures, quality_results,
               quality_errors, now_iso, now_dt,
               signal_results=None, signal_errors=None):
    """순수 조립 함수: 수집 결과를 data.json 구조로. 테스트 가능.

    prices: {ticker: (bars, currency)} / quality_results: {ticker: (quality, metrics)}
    signal_results: {ticker: [사업 신호]} — 없거나 실패한 종목은 이전 신호 유지.
    점수·후보 판정에는 신호를 섞지 않는다.
    """
    signal_results = signal_results or {}
    signal_errors = signal_errors or {}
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
        # 사업 신호: 수집 성공 시 교체, 실패/미수집 시 이전 값 유지
        signals = signal_results.get(ticker, prev.get("businessSignals") or [])
        shares = None
        if ticker in quality_results:
            # quality가 None이면 "평가 불가 확정"이다. 옛 점수를 남기지 않는다.
            # (일시적 수집 실패는 quality_errors로만 와서 이전 값을 유지한다)
            quality, metrics = quality_results[ticker]
            financial_fetched = now_iso
            financial_period = metrics.get("period_end")
            shares = metrics.get("shares")
            quality_error = (metrics.get("quality_error")
                             if quality is None else None)

        if ticker not in prices:
            # 가격 실패: 이전 값 유지, 정직하게 표시
            failures.append({"ticker": ticker,
                             "error": price_failures.get(ticker, "fetch failed"),
                             "lastSuccessAt": prev.get("asOf"),
                             "priceAsOf": prev.get("asOf")})
            entry = dict(prev) if prev else {
                "ticker": ticker, "name": meta["name"],
                "nameEn": meta.get("nameEn") or prev.get("nameEn"),
                "galaxy": meta["galaxy"],
                "cluster": meta["cluster"], "sectorTicker": meta["sectorTicker"],
                "sectorLabel": meta["sectorLabel"], "price": None,
                "changePercent": None, "currency": "USD", "volume": None,
                "volumeRatio": None, "marketCap": meta.get("marketCap"),
                "score": None, "stockScore": None, "sectorScore": sector_score,
                "label": None, "flag": None, "candidate": False,
                "components": [], "spark": [], "scoreHistory": [],
                "priceHistory": [], "asOf": None, "businessSignals": signals,
            }
            entry.update({
                "name": meta["name"],
                "nameEn": meta.get("nameEn") or prev.get("nameEn"),
                "galaxy": meta["galaxy"],
                "cluster": meta["cluster"], "sectorTicker": meta["sectorTicker"],
                "sectorLabel": meta["sectorLabel"],
                "logoUrl": LOGO_URL_TEMPLATE.format(ticker=ticker),
                "quality": quality, "businessSignals": signals, "ok": False,
                "error": price_failures.get(ticker, "fetch failed"),
            })
            if entry.get("sectorScore") is None:
                entry["sectorScore"] = sector_score
            entry["watch"] = is_watch(entry.get("score"),
                                      entry.get("sectorScore"), quality,
                                      bool(entry.get("candidate")))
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
        # 시가총액: SEC 주식수×가격 우선, 아니면 이전 값 가격비율 조정.
        # ADR/주식종류 왜곡 시 universe 근사 시총으로 대체 (sane_market_cap).
        market_cap = None
        if shares and snap["price"]:
            market_cap = int(shares * snap["price"])
        elif prev.get("marketCap") and prev.get("price") and snap["price"]:
            market_cap = int(prev["marketCap"] * snap["price"] / prev["price"])
        market_cap = sane_market_cap(market_cap, meta.get("marketCap"))
        if market_cap is None and meta.get("marketCap"):
            market_cap = meta["marketCap"]  # 신규 종목 초기 시총(행성 크기용 근사)
        sector_bars = prices.get(meta["sectorTicker"], (None, None))[0]
        rel = reliability_for(
            snap["historyDays"], True, market_cap is not None,
            snap["volume"] is not None, quality, financial_fetched,
            financial_period, sector_failed=sector_failed,
            quality_error=quality_error, now=now_dt)
        rel["fetchedAt"] = now_iso
        stocks.append({
            "ticker": ticker, "name": meta["name"],
                "nameEn": meta.get("nameEn") or prev.get("nameEn"),
                "galaxy": meta["galaxy"],
            "cluster": meta["cluster"], "sectorTicker": meta["sectorTicker"],
            "sectorLabel": meta["sectorLabel"],
            "logoUrl": LOGO_URL_TEMPLATE.format(ticker=ticker),
            "price": snap["price"], "changePercent": snap["changePercent"],
            "currency": currency, "volume": snap["volume"],
            "volumeRatio": snap["volumeRatio"], "marketCap": market_cap,
            "score": final, "stockScore": stock_score,
            "sectorScore": sector_score, "label": score_label(final),
            "flag": flag, "candidate": candidate,
            "watch": is_watch(final, sector_score, quality, candidate),
            "components": snap["components"], "quality": quality,
            "businessSignals": signals,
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
    signal_counts = signal_meta_counts(stocks, now_dt)
    # 종목 실패만 failures에 (프록시 실패는 별도 표기 유지하되 중복 제거)
    seen = set()
    unique_failures = []
    for f in failures:
        if f["ticker"] not in seen:
            seen.add(f["ticker"])
            unique_failures.append(f)
    candidate_history = update_candidate_history(previous, stocks,
                                                 now_iso, now_dt)
    return {
        "generatedAt": now_iso,
        "methodology": METHODOLOGY,
        "market": market,
        "galaxies": galaxies,
        "stocks": stocks,
        "candidateHistory": candidate_history,
        "dataMeta": {
            "lastAttemptAt": now_iso,
            "lastSuccessAt": now_iso if priced else (previous.get("dataMeta") or {}).get("lastSuccessAt"),
            "pricedCount": priced,
            "qualityCount": quality_count,
            "candidateHistoryCount": len(candidate_history["entries"]),
            "qualitySchemaVersion": QUALITY_SCHEMA_VERSION,
            "totalCount": len(stocks),
            **signal_counts,
            "signalCheckedCount": len(signal_results),
            "signalFailures": [{"ticker": t, "error": e}
                               for t, e in sorted(signal_errors.items())],
            "failures": unique_failures,
        },
    }


def select_quality_targets(universe, previous, now_dt, limit, force_all=False):
    """후보(이전 data 기준) 우선, 그다음 평가 오래된 순.

    재무 추출 방식(QUALITY_SCHEMA_VERSION)이 바뀌면 전 종목을 다시 평가한다.
    옛 방식으로 만든 점수가 순위에 남지 않게 하기 위해서다.
    """
    schema_changed = ((previous.get("dataMeta") or {}).get("qualitySchemaVersion")
                      != QUALITY_SCHEMA_VERSION)
    prev_stocks = {s["ticker"]: s for s in previous.get("stocks", [])}
    due = []
    for meta in universe["stocks"]:
        prev = prev_stocks.get(meta["ticker"], {})
        if force_all or schema_changed or quality_due(prev, now_dt):
            fetched = (prev.get("reliability") or {}).get("financialFetchedAt") or ""
            due.append((0 if prev.get("candidate") else 1, fetched, meta))
    due.sort(key=lambda x: (x[0], x[1]))
    return [meta for _, _, meta in due[:limit]]


def _write_data(data, data_path):
    tmp_path = data_path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
        fh.write("\n")
    os.replace(tmp_path, data_path)


def _fetch_cik_map():
    try:
        return fetch_sec_cik_map()
    except Exception as exc:  # noqa: BLE001
        print(f"  SEC ticker map 실패: {exc}", file=sys.stderr)
        return {}


def run_signals_only(universe_path, data_path):
    """가격/품질은 그대로 두고 사업 신호만 수집해 data.json에 반영."""
    universe = load_json(universe_path, None)
    data = load_json(data_path, None)
    if not universe or not data:
        print("universe.json/data.json을 읽을 수 없음", file=sys.stderr)
        return 1
    now_dt = datetime.now(timezone.utc)
    cik_map = _fetch_cik_map()
    print(f"사업 신호 수집: {len(universe['stocks'])}종목 (SEC 8-K/6-K 공시 기준)")
    signal_results, signal_errors = collect_business_signals(
        universe, cik_map, now_dt)
    for stock in data.get("stocks", []):
        if stock["ticker"] in signal_results:
            stock["businessSignals"] = signal_results[stock["ticker"]]
        elif "businessSignals" not in stock:
            stock["businessSignals"] = []
    data["methodology"] = METHODOLOGY
    meta = data.setdefault("dataMeta", {})
    meta.update(signal_meta_counts(data["stocks"], now_dt))
    meta["signalCheckedCount"] = len(signal_results)
    meta["signalFailures"] = [{"ticker": t, "error": e}
                              for t, e in sorted(signal_errors.items())]
    meta["signalUpdatedAt"] = iso_now()
    _write_data(data, data_path)
    print(f"사업 신호 갱신: 확인 {len(signal_results)}종목, "
          f"최근 90일 배지 신호 {meta['signalRecentCount']}종목(매출 계약 {meta['signalGoodCount']}·계약 해지 {meta['signalBadCount']}·주의 전체 {meta['signalCautionCount']}), "
          f"실패 {sorted(signal_errors)}")
    return 0


MONETARY_KEYS = ("revenue", "operating_income", "net_income", "gross_profit",
                 "ocf", "capex", "interest", "assets", "assets_current",
                 "liabilities", "liabilities_current", "equity", "cash",
                 "debt_noncurrent", "debt_current")


def convert_metrics_to_usd(metrics, fx_cache):
    """해외 filer 재무(EUR/DKK/CAD 등)를 Yahoo 환율로 USD 환산한다.

    시가총액이 USD라서 환산 없이 섞으면 PSR·EV 비율이 통화만큼 왜곡된다.
    환율 확인 실패 시 False (호출측이 이전 값 유지로 처리).
    """
    currency = (metrics or {}).get("currency")
    if not currency or currency == "USD":
        return True
    if currency not in fx_cache:
        try:
            bars, _ = fetch_yahoo_bars(f"{currency}USD=X")
            fx_cache[currency] = bars[-1]["close"]
        except Exception:  # noqa: BLE001
            fx_cache[currency] = None
    rate = fx_cache[currency]
    if not rate:
        return False
    for key in MONETARY_KEYS:
        for suffix in ("", "_prior"):
            val = metrics.get(key + suffix)
            if val is not None:
                metrics[key + suffix] = val * rate
    metrics["fx_rate"] = rate
    metrics["currency"] = "USD"
    return True


def run_update(universe_path, data_path, skip_quality=False, quality_limit=500,
               skip_signals=False, quality_all=False):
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

    cik_map = {}
    if not skip_quality or not skip_signals:
        cik_map = _fetch_cik_map()

    quality_results, quality_errors = {}, {}
    if not skip_quality:
        targets = select_quality_targets(universe, previous, now_dt, quality_limit,
                                         force_all=quality_all)
        print(f"기업 품질 평가 대상: {len(targets)}종목 (후보 우선, 7일+ 경과/방식 변경 시 전체)")
        prev_stocks = {s["ticker"]: s for s in previous.get("stocks", [])}
        fx_cache = {}
        for idx, meta in enumerate(targets, 1):
            if idx % 50 == 0:
                print(f"  품질 진행 {idx}/{len(targets)} "
                      f"(성공 {len(quality_results)}, 불가 {len(quality_errors)})",
                      flush=True)
            ticker = meta["ticker"]
            cik = cik_map.get(ticker.upper())
            if cik is None:
                if cik_map:
                    # SEC 등록 자체가 없음이 확정되면 옛 점수를 남기지 않는다.
                    # (ticker map 수집 실패로 cik_map이 비면 일시 실패로 본다)
                    quality_results[ticker] = (None, {
                        "period_end": None, "shares": None,
                        "quality_error": "SEC 등록 없음 (외국 ADR 등)"})
                else:
                    quality_errors[ticker] = "SEC ticker map 수집 실패"
                continue
            try:
                time.sleep(0.15)  # SEC 요청 간격 준수 (초당 10회 제한 이하)
                facts = fetch_company_facts(cik)
                metrics = extract_metrics(facts, now=now_dt)
                if metrics and not convert_metrics_to_usd(metrics, fx_cache):
                    quality_errors[ticker] = (
                        f"환율 확인 불가 ({metrics.get('currency')})")
                    continue
                prev = prev_stocks.get(ticker, {})
                price = None
                if ticker in prices:
                    price = prices[ticker][0][-1]["close"]
                elif prev.get("price"):
                    price = prev["price"]
                market_cap = prev.get("marketCap")
                if price and metrics and metrics.get("shares"):
                    market_cap = int(price * metrics["shares"])
                market_cap = sane_market_cap(market_cap, meta.get("marketCap"))
                if market_cap is None:
                    market_cap = meta.get("marketCap")
                quality = evaluate_quality(meta, metrics, price, market_cap) if metrics else None
                if quality is None:
                    # 평가 불가 확정: 옛 점수를 지우고 사유를 남긴다
                    if not metrics:
                        metrics = {"period_end": None, "shares": None,
                                   "quality_error": "재무 데이터 없음"}
                    elif not metrics.get("quality_error"):
                        metrics["quality_error"] = "재무 데이터 부족"
                    quality_results[ticker] = (None, metrics)
                else:
                    quality_results[ticker] = (quality, metrics)
            except Exception as exc:  # noqa: BLE001
                quality_errors[ticker] = str(exc)[:120]
        evaluated = sum(1 for q, _ in quality_results.values() if q)
        print(f"  품질 평가 {evaluated} / 평가 불가 확정 "
              f"{len(quality_results) - evaluated} / 수집 실패 {len(quality_errors)}")

    signal_results, signal_errors = {}, {}
    if not skip_signals:
        print(f"사업 신호 수집: {len(universe['stocks'])}종목 (SEC 8-K/6-K 공시 기준)")
        signal_results, signal_errors = collect_business_signals(
            universe, cik_map, now_dt)
        print(f"  신호 확인 {len(signal_results)}종목 / 실패 {sorted(signal_errors)}")

    data = build_data(universe, previous, prices, price_failures,
                      quality_results, quality_errors, now_iso, now_dt,
                      signal_results=signal_results,
                      signal_errors=signal_errors)
    data["dataMeta"]["signalUpdatedAt"] = now_iso if not skip_signals else \
        (previous.get("dataMeta") or {}).get("signalUpdatedAt")
    _write_data(data, data_path)
    meta = data["dataMeta"]
    print(f"data.json 갱신: 가격 {meta['pricedCount']}/{meta['totalCount']}, "
          f"품질 {meta['qualityCount']}, 최근 신호 {meta['signalRecentCount']}종목, "
          f"실패 {[f['ticker'] for f in meta['failures']]}")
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
    # 사업 신호: 돈 방향 분류 (매출만 초록, 대출·인수·발행은 매출 아님)
    assert classify_signal_filing("8-K", "1.01,9.01", None) == \
        ("other", "기타 계약", "neutral")
    assert classify_signal_filing("8-K", "1.01,1.02", None)[0] == "termination"
    assert classify_signal_filing("8-K", "2.01", None) == \
        ("acquisition", "인수 완료", "neutral")
    assert classify_signal_filing("8-K", "7.01", "quarterly results") is None
    assert classify_signal_filing(
        "8-K", "7.01", "awarded a $500 million contract")[0] == "revenue"
    assert classify_signal_filing(
        "6-K", "", "entered into a Bridge Facility Agreement for a "
        "senior secured term loan facility")[0] == "financing"
    assert classify_signal_filing(
        "8-K", "7.01", "definitive agreement pursuant to which the "
        "Company will acquire Braze")[0] == "acquisition"
    assert classify_signal_filing(
        "8-K", "8.01", "shares of Class A common stock that the Company "
        "issued to Firefly")[0] == "issuance"
    assert classify_signal_filing(
        "8-K", "1.01", "entered into a HALEU Supply Agreement. The Company "
        "has committed to purchase specified quantities on a take-or-pay "
        "basis and will make prepayments credited against future purchases"
    )[0] == "purchase"
    assert classify_signal_filing(
        "8-K", "7.01", "QuantumCT has entered into an agreement to purchase "
        "a quantum computer for $15 million, becoming the company's first "
        "gate-model system customer")[0] == "revenue"
    assert extract_signal_scale("a $1.2 billion contract award") == "공시 금액 $1.2B"
    assert extract_signal_scale("revenue was $9 billion") == "규모 비공개"
    assert extract_signal_scale(None) == "규모 비공개"
    print("offline-test OK: 점수 산식/라벨/후보 판정/RSI/APP·INOD 검산/사업 신호 통과")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="STOCK UNIVERSE data.json 갱신")
    parser.add_argument("--offline-test", action="store_true",
                        help="네트워크 없이 순수 함수 검증만 실행")
    parser.add_argument("--skip-quality", action="store_true",
                        help="SEC 기업 품질 평가 건너뛰기")
    parser.add_argument("--skip-signals", action="store_true",
                        help="계약·수주 사업 신호 수집 건너뛰기")
    parser.add_argument("--signals-only", action="store_true",
                        help="사업 신호만 수집해 기존 data.json에 반영")
    parser.add_argument("--quality-all", action="store_true",
                        help="전 종목 기업 품질 강제 재평가")
    parser.add_argument("--quality-limit", type=int, default=500,
                        help="한 번에 평가할 최대 종목 수 (기본 500, "
                             "실제로는 평가 없거나 7일+ 지난 due 종목만 평가)")
    parser.add_argument("--universe", default=os.path.join(BASE_DIR, "universe.json"))
    parser.add_argument("--data", default=os.path.join(BASE_DIR, "data.json"))
    args = parser.parse_args(argv)
    if args.offline_test:
        return offline_test()
    if args.signals_only:
        return run_signals_only(args.universe, args.data)
    return run_update(args.universe, args.data,
                      skip_quality=args.skip_quality,
                      quality_limit=args.quality_limit,
                      quality_all=args.quality_all,
                      skip_signals=args.skip_signals)


if __name__ == "__main__":
    sys.exit(main())
