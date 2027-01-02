#!/usr/bin/env python3
"""update_data.py 오프라인 단위 테스트 (네트워크 없음).

실행: python3 -m unittest test_update_data -v   (또는 python3 test_update_data.py)
"""
import json
import os
import unittest
from datetime import datetime, timezone

import build_pages as bp
import update_data as u

HERE = os.path.dirname(os.path.abspath(__file__))


def make_bars(closes, volumes=None, start_day=1):
    bars = []
    for i, c in enumerate(closes):
        month = 1 + (start_day + i - 1) // 28
        day = (start_day + i - 1) % 28 + 1
        bars.append({"date": f"2026-{month:02d}-{day:02d}", "close": float(c),
                     "volume": (volumes[i] if volumes else 1000)})
    return bars


class TestLabelsAndFlags(unittest.TestCase):
    def test_score_label_boundaries(self):
        self.assertEqual(u.score_label(0), "극단적 공포")
        self.assertEqual(u.score_label(24.9), "극단적 공포")
        self.assertEqual(u.score_label(25), "공포")
        self.assertEqual(u.score_label(44.9), "공포")
        self.assertEqual(u.score_label(45), "중립")
        self.assertEqual(u.score_label(55), "중립")
        self.assertEqual(u.score_label(55.1), "탐욕")
        self.assertEqual(u.score_label(74.9), "탐욕")
        self.assertEqual(u.score_label(75), "극단적 탐욕")
        self.assertIsNone(u.score_label(None))

    def test_flag_boundaries(self):
        self.assertEqual(u.flag_for(34.9, 45), (u.FLAG_CANDIDATE, True))
        self.assertEqual(u.flag_for(34.9, 44.9), (u.FLAG_CAUTION, False))
        self.assertEqual(u.flag_for(35, 60), (None, False))       # 35는 후보 아님
        self.assertEqual(u.flag_for(74.9, 60), (None, False))
        self.assertEqual(u.flag_for(75, 60), (u.FLAG_OVERHEAT, False))
        self.assertEqual(u.flag_for(None, 50), (None, False))

    def test_watch_boundaries(self):
        q = {"score": 81.2, "grade": "A"}
        # INOD 사례: 점수 25.9, 품질 A, 섹터 41.3 → 관찰 (후보 아님)
        self.assertTrue(u.is_watch(25.9, 41.3, q))
        self.assertTrue(u.is_watch(34.9, 40, q))
        self.assertTrue(u.is_watch(34.9, 44.9, q))
        self.assertFalse(u.is_watch(34.9, 45, q))       # 45부터 후보 구간
        self.assertFalse(u.is_watch(34.9, 39.9, q))     # 섹터까지 식음
        self.assertFalse(u.is_watch(35, 41.3, q))       # 종목 공포 아님
        self.assertFalse(u.is_watch(25.9, 41.3, None))  # 품질 없으면 아님
        self.assertFalse(u.is_watch(25.9, 41.3, q, candidate=True))
        self.assertFalse(u.is_watch(None, 41.3, q))
        self.assertFalse(u.is_watch(25.9, None, q))
        # 진입 기준 불변: 관찰 구간에서도 후보 판정은 그대로 False
        self.assertEqual(u.flag_for(25.9, 41.3), (u.FLAG_CAUTION, False))

    def test_blend_app_inod(self):
        # 초기 data.json 검산값
        self.assertEqual(u.blend(82.4, 54.4), 76.8)   # APP
        self.assertEqual(u.blend(24.2, 54.4), 30.2)   # INOD


class TestRSI(unittest.TestCase):
    def test_all_gains(self):
        self.assertEqual(u.rsi_wilder([float(i) for i in range(1, 60)]), 100.0)

    def test_all_losses(self):
        self.assertEqual(u.rsi_wilder([float(60 - i) for i in range(59)]), 0.0)

    def test_flat(self):
        self.assertEqual(u.rsi_wilder([10.0] * 40), 50.0)

    def test_known_value(self):
        # Wilder 표준 예시 근사: 상승/하락 교대면 50 근처
        closes = [100.0]
        for i in range(40):
            closes.append(closes[-1] + (2.0 if i % 2 == 0 else -2.0))
        self.assertAlmostEqual(u.rsi_wilder(closes), 50.0, delta=6.0)


class TestComponents(unittest.TestCase):
    def test_weights_sum_100(self):
        bars = make_bars([100 + i * 0.5 for i in range(200)])
        spy = {b["date"]: 500.0 for b in bars}
        score, comps = u.compute_components(bars, spy)
        self.assertEqual(sum(c["weight"] for c in comps), 100)
        self.assertEqual([c["key"] for c in comps],
                         ["momentum", "rsi", "pos52", "rs", "volatility", "volume"])
        weighted = round(sum(c["score"] * c["weight"] / 100 for c in comps), 1)
        self.assertAlmostEqual(score, weighted, delta=0.15)

    def test_momentum_formula(self):
        # 125일 내내 100, 마지막만 110 → ma125≈100.08, x≈+9.9% → 50+1.4x
        closes = [100.0] * 130 + [110.0]
        bars = make_bars(closes)
        spy = {b["date"]: 500.0 for b in bars}
        _, comps = u.compute_components(bars, spy)
        mom = next(c for c in comps if c["key"] == "momentum")
        ma = sum(closes[-125:]) / 125
        expected = u.clamp(50 + 1.4 * (110 / ma - 1) * 100)
        self.assertAlmostEqual(mom["score"], round(expected, 1), delta=0.11)
        self.assertIn("125일선 대비", mom["raw"])

    def test_volume_share(self):
        # 최근 20일 전부 상승 + 거래량 균일 → 상승일 비중 100% → clamp(50+1.65*50)=100
        closes = [100.0] * 100 + [100.0 + i for i in range(1, 25)]
        bars = make_bars(closes)
        spy = {b["date"]: 500.0 for b in bars}
        _, comps = u.compute_components(bars, spy)
        vol = next(c for c in comps if c["key"] == "volume")
        self.assertEqual(vol["score"], 100.0)
        self.assertEqual(vol["raw"], "상승일 거래량 100%")

    def test_pos52_at_high(self):
        closes = [50.0 + i for i in range(260)]  # 단조 상승, 고점=현재
        bars = make_bars(closes)
        spy = {b["date"]: 500.0 for b in bars}
        _, comps = u.compute_components(bars, spy)
        pos = next(c for c in comps if c["key"] == "pos52")
        self.assertEqual(pos["score"], 100.0)
        self.assertEqual(pos["raw"], "고점 대비 0.0%")

    def test_too_short(self):
        bars = make_bars([100.0] * 10)
        score, comps = u.compute_components(bars, {})
        self.assertIsNone(score)
        self.assertEqual(comps, [])

    def test_relative_strength(self):
        # 종목 63일 +21%, SPY 보합 → x≈+21%p → clamp(50+1.1*21)=73.1
        closes = [100.0] * 100 + [100.0 * (1.21 ** (i / 63)) for i in range(1, 64)]
        bars = make_bars(closes)
        spy = {b["date"]: 500.0 for b in bars}
        _, comps = u.compute_components(bars, spy)
        rs = next(c for c in comps if c["key"] == "rs")
        self.assertAlmostEqual(rs["score"], 73.1, delta=0.6)


class TestQuality(unittest.TestCase):
    def _metrics(self, **kw):
        base = {
            "revenue": 10_000_000_000, "revenue_prior": 8_000_000_000,
            "operating_income": 2_500_000_000, "operating_income_prior": 1_800_000_000,
            "net_income": 2_000_000_000, "net_income_prior": 1_400_000_000,
            "gross_profit": 6_000_000_000, "gross_profit_prior": 4_500_000_000,
            "ocf": 2_600_000_000, "ocf_prior": 1_900_000_000,
            "capex": 400_000_000, "interest": 100_000_000,
            "assets": 12_000_000_000, "assets_prior": 10_000_000_000,
            "assets_current": 6_000_000_000, "assets_current_prior": 5_000_000_000,
            "liabilities_current": 2_000_000_000, "liabilities_current_prior": 2_000_000_000,
            "equity": 8_000_000_000, "cash": 3_000_000_000,
            "debt_noncurrent": 1_000_000_000, "debt_noncurrent_prior": 1_200_000_000,
            "debt_current": 200_000_000, "shares": 1_000_000_000,
            "shares_prior": 1_010_000_000,
            "period_end": "2026-09-30", "method": "ttm4q",
        }
        base.update(kw)
        return base

    def test_healthy_mature(self):
        meta = {"ticker": "TEST", "galaxy": "ai", "cluster": "AI 소프트웨어·SaaS"}
        q = u.evaluate_quality(meta, self._metrics(), price=50.0,
                               market_cap=50_000_000_000)
        self.assertIsNotNone(q)
        self.assertEqual(q["archetype"], "mature")
        self.assertIn(q["grade"], ("A", "B"))
        self.assertEqual(len(q["categories"]), 7)
        self.assertEqual(q["periodLabel"], "2026-09-30까지 최근 4분기 · SEC 공시")
        labels = [h["label"] for h in q["highlights"]]
        self.assertIn("FCF/EV", labels)
        self.assertIn("F-score", labels)
        self.assertEqual(q["flags"], [])

    def test_burning_biotech(self):
        meta = {"ticker": "BIO", "galaxy": "bio", "cluster": "유전자·mRNA"}
        m = self._metrics(revenue=50_000_000, revenue_prior=60_000_000,
                          operating_income=-400_000_000, net_income=-420_000_000,
                          gross_profit=20_000_000, ocf=-380_000_000,
                          capex=20_000_000, cash=300_000_000, equity=500_000_000,
                          shares=200_000_000, shares_prior=170_000_000)
        q = u.evaluate_quality(meta, m, price=10.0, market_cap=2_000_000_000)
        self.assertEqual(q["archetype"], "biotech")
        self.assertIn("현금 소진 주의", q["flags"])   # runway 0.75년
        self.assertIn("주식 희석 큼", q["flags"])
        self.assertIn(q["grade"], ("D", "F"))
        labels = [h["label"] for h in q["highlights"]]
        self.assertIn("현금 runway", labels)
        self.assertIn("PSR", labels)

    def test_financial_archetype(self):
        meta = {"ticker": "FIN", "galaxy": "finance", "cluster": "핀테크"}
        q = u.evaluate_quality(meta, self._metrics(), price=50.0,
                               market_cap=50_000_000_000)
        self.assertEqual(q["archetype"], "financial")
        labels = [h["label"] for h in q["highlights"]]
        self.assertIn("ROE", labels)
        self.assertIn("PBR", labels)

    def test_grade_thresholds(self):
        self.assertEqual(u.grade_for(80), "A")
        self.assertEqual(u.grade_for(79.9), "B")
        self.assertEqual(u.grade_for(70), "B")
        self.assertEqual(u.grade_for(50), "C")
        self.assertEqual(u.grade_for(35), "D")
        self.assertEqual(u.grade_for(34.9), "F")

    def test_ttm_extraction(self):
        def q_entry(start, end, val):
            return {"start": start, "end": end, "val": val,
                    "form": "10-Q", "filed": end}
        entries = [
            q_entry("2025-10-01", "2025-12-31", 100),
            q_entry("2026-01-01", "2026-03-31", 110),
            q_entry("2026-04-01", "2026-06-30", 120),
            q_entry("2026-07-01", "2026-09-30", 130),
            q_entry("2024-10-01", "2024-12-31", 80),
            q_entry("2025-01-01", "2025-03-31", 85),
            q_entry("2025-04-01", "2025-06-30", 90),
            q_entry("2025-07-01", "2025-09-30", 95),
        ]
        val, prior, end, method = u.ttm_value(entries)
        self.assertEqual(val, 460)
        self.assertEqual(prior, 350)
        self.assertEqual(end, "2026-09-30")
        self.assertEqual(method, "ttm4q")

class TestFinancialExtraction(unittest.TestCase):
    """2026-12-28 재무 오류 감사 회귀 테스트.

    근본 원인: (1) 4분기 단독 기간이 없어 분기합 TTM이 실패하고 옛 연간으로
    떨어짐, (2) 첫 태그 우선이라 옛 태그의 옛 값에 묶임, (3) IFRS/외화
    태그 누락, (4) 결측 시 밸류에이션 만점, (5) 고령 기간 reliability 미반영.
    """

    def _entry(self, start, end, val, form="10-Q"):
        return {"start": start, "end": end, "val": val, "form": form,
                "filed": end}

    def test_ttm_from_ytd_plus_annual_minus_prior_ytd(self):
        # 미국 filer 표준형: Q4 단독 없음, 누적(YTD)+연간만 있음
        entries = [
            self._entry("2025-01-01", "2025-12-31", 400, "10-K"),
            self._entry("2025-01-01", "2025-09-30", 280),
            self._entry("2026-01-01", "2026-09-30", 360),
            self._entry("2024-01-01", "2024-12-31", 320, "10-K"),
            self._entry("2024-01-01", "2024-09-30", 220),
        ]
        val, prior, end, method = u.ttm_value(entries)
        self.assertEqual((val, end, method), (480, "2026-09-30", "ttm"))
        self.assertEqual(prior, 380)  # 전년 동기 TTM (280+320-220)

    def test_entries_prefers_recent_tag_over_ancient_tag(self):
        facts = {"facts": {
            "us-gaap": {"Revenues": {"units": {"USD": [
                self._entry("2009-01-01", "2009-12-31", 10, "20-F")]}}},
            "ifrs-full": {"Revenue": {"units": {"USD": [
                self._entry("2025-01-01", "2025-12-31", 999, "40-F")]}}},
        }}
        entries = u._entries(facts, u.CONCEPTS["revenue"], "USD")
        self.assertEqual(entries[0]["_concept"], "Revenue")
        self.assertEqual(u.ttm_value(entries)[0], 999)

    def test_entries_total_revenue_over_partial_contract(self):
        facts = {"facts": {"ifrs-full": {
            "RevenueFromContractsWithCustomers": {"units": {"EUR": [
                self._entry("2025-01-01", "2025-12-31", 10, "20-F")]}},
            "Revenue": {"units": {"EUR": [
                self._entry("2025-01-01", "2025-12-31", 1000, "20-F")]}},
        }}}
        entries = u._entries(facts, u.CONCEPTS["revenue"], "USD")
        self.assertEqual(entries[0]["_concept"], "Revenue")
        self.assertEqual(entries[0]["_unit"], "EUR")

    def test_entries_keeps_foreign_currency(self):
        facts = {"facts": {"ifrs-full": {"Revenue": {"units": {"DKK": [
            self._entry("2025-01-01", "2025-12-31", 500, "20-F")]}}}}}
        entries = u._entries(facts, u.CONCEPTS["revenue"], "USD")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["_unit"], "DKK")

    def test_extract_missing_revenue_is_unavailable(self):
        facts = {"facts": {"ifrs-full": {
            "ProfitLoss": {"units": {"USD": [
                self._entry("2025-01-01", "2025-12-31", 50, "40-F")]}},
            "Assets": {"units": {"USD": [
                {"end": "2025-12-31", "val": 1000, "form": "40-F",
                 "filed": "2026-03-01"}]}},
        }}}
        m = u.extract_metrics(facts, now=datetime(2026, 12, 28,
                                                  tzinfo=timezone.utc))
        self.assertIsNone(m["revenue"])
        self.assertIn("매출 데이터 없음", m["quality_error"])
        meta = {"ticker": "X", "galaxy": "materials", "cluster": "금광"}
        self.assertIsNone(u.evaluate_quality(meta, m, 10.0, 1_000_000_000))

    def test_extract_stale_period_is_unavailable(self):
        facts = {"facts": {"us-gaap": {"Revenues": {"units": {"USD": [
            self._entry("2012-01-01", "2012-12-31", 100, "20-F")]}}}}}
        m = u.extract_metrics(facts, now=datetime(2026, 12, 28,
                                                  tzinfo=timezone.utc))
        self.assertIn("재무 기간 오래됨", m["quality_error"])

    def test_valuation_no_price_component_not_full_score(self):
        m = TestQuality()._metrics(
            revenue=5_000_000, revenue_prior=4_000_000,
            operating_income=None, net_income=-1_000_000,
            gross_profit=2_000_000, ocf=-2_000_000, capex=0,
            cash=100_000_000, equity=None, debt_noncurrent=0,
            debt_current=0, shares=10_000_000,
            shares_prior=10_000_000)
        meta = {"ticker": "X", "galaxy": "ai", "cluster": "AI 소프트웨어·SaaS"}
        q = u.evaluate_quality(meta, m, price=10.0, market_cap=None)
        val = [c["score"] for c in q["categories"]
               if c["key"] == "valuation"][0]
        self.assertLessEqual(val, 45)
        self.assertIn("밸류에이션 평가 제한", q["flags"])

    def test_reliability_deducts_old_financial_period(self):
        rel = u.reliability_for(
            260, True, True, True,
            {"periodLabel": "2012-09-30까지 최근 4분기 · SEC 공시"},
            "2026-12-27T00:00:00.000Z", "2012-09-30",
            now=datetime(2026, 12, 28, tzinfo=timezone.utc))
        self.assertEqual(rel["label"], "낮음")
        self.assertTrue(any("재무 기간 오래됨" in r for r in rel["reasons"]))

    def test_unavailable_quality_clears_previous(self):
        universe = {
            "marketProxy": {"ticker": "SPY"},
            "galaxies": [{"key": "ai", "label": "AI", "desc": "d",
                          "proxyTicker": "AIQ"}],
            "stocks": [{"ticker": "AAA", "name": "에이", "galaxy": "ai",
                        "cluster": "c", "sectorTicker": "AIQ",
                        "sectorLabel": "AI", "marketCap": 1000}],
        }
        prices = {"SPY": (make_bars([500.0] * 200), "USD"),
                  "AIQ": (make_bars([50.0] * 200), "USD"),
                  "AAA": (make_bars([100.0 + i for i in range(200)]), "USD")}
        previous = {"stocks": [{"ticker": "AAA", "price": 100.0,
                                "marketCap": 1000,
                                "quality": {"score": 99, "grade": "A"},
                                "reliability": {}}],
                    "galaxies": [], "market": {}}
        now = datetime(2026, 12, 28, tzinfo=timezone.utc)
        data = u.build_data(
            universe, previous, prices, {},
            {"AAA": (None, {"period_end": "2012-12-31", "shares": None,
                            "quality_error": "재무 기간 오래됨 (2012-12-31)"})},
            {}, "2026-12-28T00:00:00.000Z", now)
        stock = data["stocks"][0]
        self.assertIsNone(stock["quality"])
        self.assertTrue(any("재무 기간 오래됨" in r
                            for r in stock["reliability"]["reasons"]))
        self.assertEqual(data["dataMeta"]["qualitySchemaVersion"],
                         u.QUALITY_SCHEMA_VERSION)

    def test_schema_change_forces_full_reevaluation(self):
        universe = {"stocks": [{"ticker": "AAA"}, {"ticker": "BBB"}]}
        previous = {"stocks": [
            {"ticker": "AAA", "quality": {"score": 1},
             "reliability": {"financialFetchedAt": "2026-12-27T00:00:00.000Z"}},
            {"ticker": "BBB", "quality": {"score": 1},
             "reliability": {"financialFetchedAt": "2026-12-27T00:00:00.000Z"}}],
            "dataMeta": {"qualitySchemaVersion": u.QUALITY_SCHEMA_VERSION - 1}}
        targets = u.select_quality_targets(
            universe, previous, datetime(2026, 12, 28, tzinfo=timezone.utc), 500)
        self.assertEqual(len(targets), 2)

    def test_ttm_stale_candidate_falls_back_to_annualized(self):
        # 태그 전환: 옛 연간 후보만 있고 최근 누적(YTD)이 따로 있는 경우
        entries = [
            self._entry("2021-10-01", "2022-09-30", 100, "10-K"),
            self._entry("2025-01-01", "2025-09-30", 150),
            self._entry("2026-01-01", "2026-09-30", 180),
        ]
        val, prior, end, method = u.ttm_value(entries)
        self.assertEqual(end, "2026-09-30")
        self.assertEqual(method, "annualized")
        self.assertAlmostEqual(val, 180 * 365 / 272, places=1)
        self.assertAlmostEqual(prior, 150 * 365 / 272, places=1)

    def test_regulated_utility_revenue_tag(self):
        facts = {"facts": {"us-gaap": {
            "Revenues": {"units": {"USD": [
                self._entry("2019-01-01", "2019-09-30", 10)]}},
            "RegulatedAndUnregulatedOperatingRevenue": {"units": {"USD": [
                self._entry("2026-01-01", "2026-09-30", 110)]}},
        }}}
        entries = u._entries(facts, u.CONCEPTS["revenue"], "USD")
        self.assertEqual(entries[0]["_concept"],
                         "RegulatedAndUnregulatedOperatingRevenue")


class TestReliability(unittest.TestCase):
    def test_full(self):
        rel = u.reliability_for(260, True, True, True, {"periodLabel": "x"},
                                "2026-12-20T00:00:00.000Z", "2026-09-30",
                                now=datetime(2026, 12, 26, tzinfo=timezone.utc))
        self.assertEqual(rel["score"], 100)
        self.assertEqual(rel["label"], "높음")
        self.assertEqual(rel["reasons"], [])

    def test_unevaluated(self):
        rel = u.reliability_for(260, True, True, True, None, None, None)
        self.assertEqual(rel["score"], 80)
        self.assertEqual(rel["label"], "보통")
        self.assertIn("재무 미평가", rel["reasons"])

    def test_no_price(self):
        rel = u.reliability_for(0, False, False, False, None, None, None,
                                price_failed=True)
        self.assertEqual(rel["score"], 10)
        self.assertEqual(rel["label"], "낮음")
        self.assertIn("가격 데이터 없음", rel["reasons"])
        self.assertIn("최근 갱신 실패·이전 값", rel["reasons"])


class TestBuildDataFailureIsolation(unittest.TestCase):
    def test_failed_ticker_keeps_previous(self):
        universe = {
            "marketProxy": {"ticker": "SPY"},
            "galaxies": [{"key": "ai", "label": "AI", "desc": "d", "proxyTicker": "AIQ"}],
            "stocks": [
                {"ticker": "AAA", "name": "에이", "galaxy": "ai", "cluster": "c",
                 "sectorTicker": "AIQ", "sectorLabel": "AI", "marketCap": 1000},
                {"ticker": "VST", "name": "비스트라", "galaxy": "ai", "cluster": "c",
                 "sectorTicker": "AIQ", "sectorLabel": "AI", "marketCap": None},
            ],
        }
        bars = make_bars([100 + i for i in range(200)])
        prices = {"SPY": (make_bars([500.0] * 200), "USD"),
                  "AIQ": (make_bars([50.0 + i * 0.1 for i in range(200)]), "USD"),
                  "AAA": (bars, "USD")}
        previous = {"stocks": [], "galaxies": [], "market": {}}
        now = datetime(2026, 12, 26, tzinfo=timezone.utc)
        data = u.build_data(universe, previous, prices, {"VST": "boom"},
                            {}, {}, "2026-12-26T00:00:00.000Z", now)
        by_ticker = {s["ticker"]: s for s in data["stocks"]}
        self.assertTrue(by_ticker["AAA"]["ok"])
        self.assertIsNotNone(by_ticker["AAA"]["score"])
        vst = by_ticker["VST"]
        self.assertFalse(vst["ok"])
        self.assertIsNone(vst["price"])
        self.assertEqual(vst["reliability"]["score"], 10)
        self.assertIn("VST", [f["ticker"] for f in data["dataMeta"]["failures"]])
        self.assertEqual(data["dataMeta"]["pricedCount"], 1)
        self.assertEqual(data["galaxies"][0]["stockCount"], 2)


class TestBusinessSignals(unittest.TestCase):
    def test_classify_money_direction(self):
        # 방향 미확인 1.01은 매출 계약으로 단정하지 않는다 (배지 없음)
        self.assertEqual(u.classify_signal_filing("8-K", "1.01,9.01", None),
                         ("other", "기타 계약", "neutral"))
        self.assertEqual(u.classify_signal_filing("8-K", "1.01,1.02", None),
                         ("termination", "계약 해지", "negative"))
        self.assertEqual(u.classify_signal_filing("8-K", "2.01", None),
                         ("acquisition", "인수 완료", "neutral"))
        self.assertEqual(u.classify_signal_filing("8-K", "2.03", None),
                         ("financing", "자금조달", "negative"))
        self.assertEqual(u.classify_signal_filing("8-K", "3.02", None),
                         ("issuance", "주식 발행", "negative"))
        self.assertIsNone(u.classify_signal_filing(
            "8-K", "2.02,7.01", "quarterly financial results"))
        self.assertIsNone(u.classify_signal_filing("6-K", "", "monthly report"))
        self.assertIsNone(u.classify_signal_filing("10-Q", "1.01", "contract"))

    def test_audit_examples(self):
        # 2026-12-27 점검 6종목: 진짜 매출 계약은 QBTS 하나뿐이었다.
        self.assertEqual(u.classify_signal_filing(
            "8-K", "7.01,9.01",
            "QuantumCT has entered into an agreement to purchase a D-Wave "
            "17-qubit gate-model quantum computer for $15 million, becoming "
            "the company's first gate-model system customer"),
            ("revenue", "매출 계약", "positive"))
        self.assertEqual(u.classify_signal_filing(
            "8-K", "1.01,9.01",
            "entered into a HALEU Supply Agreement with Centrus. Oklo has "
            "committed to purchase specified quantities of enrichment "
            "services on a take-or-pay basis. The agreement requires Oklo "
            "to make two prepayments in an aggregate amount of $35 million, "
            "credited against future purchases")[0], "purchase")
        self.assertEqual(u.classify_signal_filing(
            "6-K", "",
            "CREDIT FACILITY. The Borrowers entered into a Bridge Facility "
            "Agreement with Citibank. The Facility Agreement provides for a "
            "senior secured term loan facility in an aggregate principal "
            "amount of $3.5 billion")[0], "financing")
        self.assertEqual(u.classify_signal_filing(
            "8-K", "7.01,9.01",
            "joint press release announcing a definitive agreement pursuant "
            "to which the Company will acquire Braze")[0], "acquisition")
        self.assertEqual(u.classify_signal_filing(
            "8-K", "1.01,8.01,9.01",
            "entered into a Business Combination Agreement. The Bidder has "
            "launched a voluntary public cash tender offer to the "
            "shareholders of Steyr Motors for the acquisition of all "
            "shares")[0], "acquisition")
        self.assertEqual(u.classify_signal_filing(
            "8-K", "8.01,9.01",
            "Firefly Share Issuance. 10,000,000 shares of the Company's "
            "Class A common stock that the Company issued to Firefly "
            "pursuant to the Intellectual Property License Agreement")[0],
            "issuance")
        # 신용 약정 해지만이면 빨강 계약 해지가 아니다
        self.assertEqual(u.classify_signal_filing(
            "8-K", "1.02",
            "the revolving credit agreement and term loan facility were "
            "terminated")[1], "자금조달 종료")
        # 전력 공급 계약은 매출 계약 (Vistra-Amazon 20년 공급)
        self.assertEqual(u.classify_signal_filing(
            "8-K", "7.01,9.01",
            "the Company has entered into a 20-year agreement with Amazon, "
            "pursuant to which the Company has agreed to supply Amazon with "
            "a total of 1,872 MW of carbon-free energy")[0], "revenue")
        # 주식 공모(인수 계약서)는 주식 발행 (Red Cat 공모)
        self.assertEqual(u.classify_signal_filing(
            "8-K", "8.01,9.01",
            "entered into an underwriting agreement related to the offer "
            "and sale of shares of the Company's common stock")[0],
            "issuance")
        # 자사주 매입(ASR)은 사업 신호가 아니다
        self.assertIsNone(u.classify_signal_filing(
            "8-K", "1.01,2.03,9.01",
            "entered into accelerated share repurchase agreements. The "
            "Company will repurchase an aggregate of $25 billion of the "
            "Company's common stock as part of a share repurchase program"))

    def test_scale_extraction(self):
        self.assertEqual(u.extract_signal_scale("a $1.2 billion contract award"),
                         "공시 금액 $1.2B")
        self.assertEqual(
            u.extract_signal_scale("purchase order valued at $250 million"),
            "공시 금액 $250M")
        self.assertEqual(u.extract_signal_scale(
            "agreement to purchase a quantum computer for $15 million, "
            "becoming the first customer"), "공시 금액 $15M")
        self.assertEqual(u.extract_signal_scale(
            "term loan facility in an aggregate principal amount of "
            "$3.5 billion"), "공시 금액 $3.5B")
        # 신호 문맥 없는 금액은 규모로 쓰지 않는다
        self.assertEqual(u.extract_signal_scale("revenue was $9 billion"),
                         "규모 비공개")
        self.assertEqual(u.extract_signal_scale(None), "규모 비공개")
        self.assertEqual(u.extract_signal_scale(""), "규모 비공개")

    def test_extract_from_submissions(self):
        payload = {"filings": {"recent": {
            "form": ["8-K", "8-K", "8-K", "10-Q", "6-K"],
            "filingDate": ["2026-12-20", "2026-11-01", "2025-01-01",
                           "2026-12-01", "2026-12-10"],
            "accessionNumber": ["0001-26-000001", "0001-26-000002",
                                "0001-25-000003", "0001-26-000004",
                                "0001-26-000005"],
            "items": ["1.01,9.01", "7.01", "1.01", "", ""],
            "primaryDocument": ["a.htm", "b.htm", "c.htm", "d.htm", "e.htm"],
        }}}
        texts = {"a.htm": "entered into a customer agreement to supply "
                          "products to the customer",
                 "b.htm": "quarterly results only",
                 "e.htm": "signed a distribution agreement worth $80 million "
                          "to distribute the company's products"}
        now = datetime(2026, 12, 26, tzinfo=timezone.utc)
        signals = u.extract_business_signals(
            payload, 1234, now,
            fetch_text=lambda url: texts.get(url.rsplit("/", 1)[-1], ""))
        # 7.01 키워드 없음 제외, 1년 지난 공시 제외, 10-Q 제외
        self.assertEqual([s["label"] for s in signals],
                         ["매출 계약", "매출 계약"])
        self.assertEqual([s["tone"] for s in signals],
                         ["positive", "positive"])
        self.assertEqual(signals[0]["scale"], "규모 비공개")
        self.assertEqual(signals[1]["scale"], "공시 금액 $80M")
        self.assertTrue(signals[0]["url"].startswith(
            "https://www.sec.gov/Archives/edgar/data/1234/"))
        self.assertTrue(u.has_recent_signal(signals, now))
        self.assertTrue(u.has_recent_signal(signals, now,
                                            tones={"positive"}))
        self.assertFalse(u.has_recent_signal(signals, now,
                                             tones={"negative"}))
        old = datetime(2027, 6, 1, tzinfo=timezone.utc)
        self.assertFalse(u.has_recent_signal(signals, old))

    def test_signal_failure_keeps_previous_and_scores_unchanged(self):
        universe = {
            "marketProxy": {"ticker": "SPY"},
            "galaxies": [{"key": "ai", "label": "AI", "desc": "d",
                          "proxyTicker": "AIQ"}],
            "stocks": [{"ticker": "AAA", "name": "에이", "galaxy": "ai",
                        "cluster": "c", "sectorTicker": "AIQ",
                        "sectorLabel": "AI", "marketCap": 1000}],
        }
        prices = {"SPY": (make_bars([500.0] * 200), "USD"),
                  "AIQ": (make_bars([50.0 + i * 0.1 for i in range(200)]), "USD"),
                  "AAA": (make_bars([100 + i for i in range(200)]), "USD")}
        prev_signal = [{"date": "2026-12-20", "form": "8-K", "item": "7.01",
                        "kind": "revenue", "label": "매출 계약",
                        "tone": "positive", "scale": "규모 비공개",
                        "url": "https://example.com", "accession": "x"}]
        previous = {"stocks": [{"ticker": "AAA",
                                "businessSignals": prev_signal}],
                    "galaxies": [], "market": {}}
        now = datetime(2026, 12, 26, tzinfo=timezone.utc)
        base = u.build_data(universe, previous, prices, {}, {}, {},
                            "2026-12-26T00:00:00.000Z", now)
        failed = u.build_data(universe, previous, prices, {}, {}, {},
                              "2026-12-26T00:00:00.000Z", now,
                              signal_results={},
                              signal_errors={"AAA": "boom"})
        # 수집 실패 시 이전 신호 유지, 점수·후보 판정은 신호와 무관하게 동일
        self.assertEqual(failed["stocks"][0]["businessSignals"], prev_signal)
        self.assertEqual(failed["stocks"][0]["score"],
                         base["stocks"][0]["score"])
        self.assertEqual(failed["stocks"][0]["candidate"],
                         base["stocks"][0]["candidate"])
        self.assertEqual(failed["dataMeta"]["signalRecentCount"], 1)
        self.assertEqual(failed["dataMeta"]["signalGoodCount"], 1)
        self.assertEqual(failed["dataMeta"]["signalBadCount"], 0)
        self.assertEqual(failed["dataMeta"]["signalFailures"][0]["ticker"],
                         "AAA")


class TestCandidateHistory(unittest.TestCase):
    def stock(self, ticker="AAA", candidate=True, price=100.0, ok=True,
              score=30.0, sector=50.0, quality=80.0):
        return {"ticker": ticker, "name": ticker, "candidate": candidate,
                "price": price, "ok": ok, "score": score,
                "sectorScore": sector, "currency": "USD",
                "asOf": "2026-12-28T00:00:00.000Z",
                "quality": {"score": quality, "grade": "A"} if quality else None}

    def test_first_run_records_current_candidates_only(self):
        now = datetime(2026, 12, 29, 10, 26, tzinfo=timezone.utc)
        hist = u.update_candidate_history(
            {}, [self.stock(), self.stock("BBB", candidate=False)],
            "2026-12-29T10:26:00.000Z", now)
        self.assertEqual(len(hist["entries"]), 1)
        entry = hist["entries"][0]
        self.assertEqual(entry["ticker"], "AAA")
        self.assertEqual(entry["entryDate"], "2026-12-29")  # KST 날짜
        self.assertEqual(entry["entryPrice"], 100.0)
        self.assertEqual(entry["returnPercent"], 0.0)
        self.assertEqual(hist["startedAt"], "2026-12-29T10:26:00.000Z")

    def test_watch_stock_never_recorded(self):
        now = datetime(2027, 1, 2, tzinfo=timezone.utc)
        watch = self.stock("INOD", candidate=False, score=25.9, sector=41.3)
        watch["watch"] = True
        hist = u.update_candidate_history(
            {}, [watch], "2027-01-02T00:00:00.000Z", now)
        self.assertEqual(hist["entries"], [])

    def test_entry_values_frozen_and_return_updates(self):
        now = datetime(2026, 12, 29, tzinfo=timezone.utc)
        hist = u.update_candidate_history({}, [self.stock()],
                                         "2026-12-29T00:00:00.000Z", now)
        later = datetime(2027, 1, 5, tzinfo=timezone.utc)
        hist2 = u.update_candidate_history(
            {"candidateHistory": hist},
            [self.stock(price=110.0, score=20.0, quality=10.0)],
            "2027-01-05T00:00:00.000Z", later)
        self.assertEqual(len(hist2["entries"]), 1)  # 같은 구간 중복 없음
        entry = hist2["entries"][0]
        self.assertEqual(entry["entryPrice"], 100.0)   # 진입 값 고정
        self.assertEqual(entry["score"], 30.0)
        self.assertEqual(entry["qualityScore"], 80.0)
        self.assertEqual(entry["currentPrice"], 110.0)
        self.assertEqual(entry["returnPercent"], 10.0)
        self.assertEqual(hist2["startedAt"], hist["startedAt"])

    def test_exit_keeps_record_and_reentry_is_new_entry(self):
        now = datetime(2026, 12, 29, tzinfo=timezone.utc)
        hist = u.update_candidate_history({}, [self.stock()],
                                         "2026-12-29T00:00:00.000Z", now)
        exited = u.update_candidate_history(
            {"candidateHistory": hist},
            [self.stock(candidate=False, price=90.0)],
            "2027-01-05T00:00:00.000Z",
            datetime(2027, 1, 5, tzinfo=timezone.utc))
        self.assertEqual(len(exited["entries"]), 1)
        self.assertEqual(exited["entries"][0]["status"], "exited")
        self.assertEqual(exited["entries"][0]["returnPercent"], -10.0)
        reentered = u.update_candidate_history(
            {"candidateHistory": exited},
            [self.stock(price=95.0)],
            "2027-02-01T00:00:00.000Z",
            datetime(2027, 2, 1, tzinfo=timezone.utc))
        self.assertEqual(len(reentered["entries"]), 2)
        statuses = sorted(e["status"] for e in reentered["entries"])
        self.assertEqual(statuses, ["active", "exited"])
        ids = [e["id"] for e in reentered["entries"]]
        self.assertEqual(len(set(ids)), 2)

    def test_failed_price_day_makes_no_entry_or_exit(self):
        now = datetime(2026, 12, 29, tzinfo=timezone.utc)
        hist = u.update_candidate_history(
            {}, [self.stock(ok=False)], "2026-12-29T00:00:00.000Z", now)
        self.assertEqual(hist["entries"], [])
        hist = u.update_candidate_history({}, [self.stock()],
                                         "2026-12-29T00:00:00.000Z", now)
        after_fail = u.update_candidate_history(
            {"candidateHistory": hist},
            [self.stock(candidate=False, price=50.0, ok=False)],
            "2026-12-30T00:00:00.000Z",
            datetime(2026, 12, 30, tzinfo=timezone.utc))
        entry = after_fail["entries"][0]
        self.assertEqual(entry["status"], "active")      # 이탈 판정 없음
        self.assertEqual(entry["currentPrice"], 100.0)   # stale 가격 미반영


class TestInitialDataFiles(unittest.TestCase):
    """초기 universe.json/data.json 정합성 (파일이 있을 때만)."""

    @classmethod
    def setUpClass(cls):
        cls.universe = cls.data = None
        upath = os.path.join(HERE, "universe.json")
        dpath = os.path.join(HERE, "data.json")
        if os.path.exists(upath):
            with open(upath, encoding="utf-8") as fh:
                cls.universe = json.load(fh)
        if os.path.exists(dpath):
            with open(dpath, encoding="utf-8") as fh:
                cls.data = json.load(fh)

    def test_universe_english_names(self):
        if not self.universe:
            self.skipTest("universe.json 없음")
        for s in self.universe["stocks"]:
            self.assertTrue(s.get("nameEn"), s["ticker"])
        by_ticker = {s["ticker"]: s for s in self.universe["stocks"]}
        self.assertIn("NVIDIA", by_ticker["NVDA"]["nameEn"])

    def test_universe_shape(self):
        if not self.universe:
            self.skipTest("universe.json 없음")
        self.assertEqual(len(self.universe["stocks"]), 329)
        self.assertEqual(len(self.universe["galaxies"]), 8)
        self.assertEqual(self.universe["marketProxy"]["ticker"], "SPY")
        tickers = [s["ticker"] for s in self.universe["stocks"]]
        self.assertEqual(len(set(tickers)), 329)

    def test_data_blend_all_stocks(self):
        if not self.data:
            self.skipTest("data.json 없음")
        for s in self.data["stocks"]:
            if s["score"] is not None:
                self.assertEqual(
                    round(s["stockScore"] * 0.8 + s["sectorScore"] * 0.2 + 1e-9, 1),
                    s["score"], s["ticker"])
            self.assertTrue(s["logoUrl"].startswith(
                "https://images.financialmodelingprep.com/symbol/"))
        by_ticker = {s["ticker"]: s for s in self.data["stocks"]}
        # APP/INOD 검산은 blend 식으로 위에서 전 종목 검증한다 (고정값은 갱신마다 변함)
        self.assertIn("APP", by_ticker)
        self.assertIn("INOD", by_ticker)
        inod = by_ticker["INOD"]
        self.assertEqual(bool(inod["candidate"]),
                         inod["score"] < 35 and inod["sectorScore"] >= 45)
        # 실패 종목은 ok=False로 정직하게 표시되는지만 확인 (특정 종목 고정 금지)
        for s_ in self.data["stocks"]:
            if not s_["ok"]:
                self.assertTrue(s_["error"])
        self.assertEqual(self.data["dataMeta"]["totalCount"], 329)
        for s in self.data["stocks"]:
            self.assertIsInstance(s.get("businessSignals"), list, s["ticker"])
            for sig in s["businessSignals"]:
                self.assertIn(sig["form"], ("8-K", "8-K/A", "6-K", "6-K/A"))
                self.assertTrue(sig["url"].startswith(
                    "https://www.sec.gov/Archives/edgar/data/"))



class TestSeoPagesEnglishNames(unittest.TestCase):
    """제안 1: 종목 페이지 정적 점수·기준일·영어명 메타."""

    def _stock(self):
        return {"ticker": "NVDA", "name": "엔비디아", "nameEn": "NVIDIA Corp.",
                "galaxy": "semiconductor", "cluster": "GPU·AI칩",
                "sectorTicker": "SMH", "sectorLabel": "반도체",
                "logoUrl": "https://images.financialmodelingprep.com/symbol/NVDA.png",
                "price": 141.85, "changePercent": 1.0, "marketCap": 3_000_000_000_000,
                "score": 30.3, "stockScore": 29.0, "sectorScore": 35.9,
                "components": [], "quality": None, "reliability": {},
                "spark": [1, 2], "scoreHistory": [], "asOf": "2026-12-28T00:00:00.000Z"}

    def test_stock_page_static_score_date_names(self):
        page = bp.stock_page(self._stock(),
                             {"generatedAt": "2026-12-29T00:00:00.000Z",
                              "market": {"score": 50.0}},
                             [], 329)
        self.assertIn("NVIDIA Corp. (NVDA) Fear and Greed", page)
        self.assertIn("엔비디아", page)
        self.assertIn("30.3", page)
        self.assertIn("score as of 2026-12-28", page)
        self.assertIn('property="og:image"', page)
        self.assertIn('property="og:title"', page)

    def test_stocks_index_search_includes_english_name(self):
        page = bp.index_page([self._stock()],
                             {"generatedAt": "2026-12-29T00:00:00.000Z"})
        self.assertIn("nvidia corp.", page.lower())
        self.assertIn("Nvidia", page)



class TestExtremeShareCard(unittest.TestCase):
    """제안 2: 극단 구간 공유 카드 (유료화·성과기록 공개 없음)."""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(HERE, "index.html"), encoding="utf-8") as fh:
            cls.html = fh.read()

    def test_extreme_thresholds_match_labels(self):
        self.assertIn('kind==="fear"?s.score<25:s.score>=75', self.html)
        self.assertIn("극단 구간 공유 카드", self.html)
        self.assertIn("copyExtremeShare", self.html)
        self.assertIn("copyStockShare", self.html)

    def test_share_text_has_link_date_disclaimer(self):
        self.assertIn("/stocks/${s.ticker}/", self.html)
        self.assertIn("심리 지표이며 투자 권유가 아닙니다", self.html)
        self.assertIn("남들이 두려워할 때, 우리는 별을 본다", self.html)

    def test_no_paywall_or_public_candidate_history(self):
        self.assertNotIn("candidateHistory", self.html)
        for word in ("결제", "구독료", "유료 전환"):
            self.assertNotIn(word, self.html)

    def test_watch_cluster_cap_and_holding_rule(self):
        # 관찰 구간(섹터 40~45) + 후보 수 제외, 클러스터 상한, 보유 분리
        self.assertIn("s.sectorScore>=40&&s.sectorScore<45", self.html)
        self.assertIn("function capClusterOrder", self.html)
        self.assertIn("rows=capClusterOrder(rows)", self.html)
        self.assertIn("같은 클러스터 최대 2개", self.html)
        self.assertIn("후보 아님", self.html)
        self.assertIn("후보에서 빠지는 것은 매도 신호가 아닙니다", self.html)
        self.assertIn("75 이상 7일 연속", self.html)
        # 후보 수는 candidate 플래그만 센다 (관찰 미포함)
        self.assertIn("DATA.stocks.filter(s=>s.candidate)", self.html)



class TestEmbedBadge(unittest.TestCase):
    """제안 3: 종목별 임베드 배지 (백링크)."""

    def test_badge_svg_contents(self):
        s = TestSeoPagesEnglishNames()._stock()
        svg = bp.badge_svg(s)
        self.assertTrue(svg.startswith("<svg"))
        self.assertIn("NVDA", svg)
        self.assertIn("30.3", svg)
        self.assertIn("Fear", svg)
        self.assertIn("2026-12-28", svg)
        self.assertIn("not investment advice", svg)

    def test_stock_page_has_embed_snippet(self):
        s = TestSeoPagesEnglishNames()._stock()
        page = bp.stock_page(s, {"generatedAt": "2026-12-29T00:00:00.000Z",
                                 "market": {"score": 50.0}}, [], 329)
        self.assertIn("Embed this badge", page)
        self.assertIn("stocks/NVDA/badge.svg", page)
        self.assertIn("&lt;a href=", page)


class TestEnglishHomeProposals(unittest.TestCase):
    """영어판 제안 3개: 영어명 검색·극단 공유 카드·종목 공유 버튼."""

    def _stocks(self):
        base = TestSeoPagesEnglishNames()._stock()
        fear = dict(base, ticker="FEAR", nameEn="Fearful Co.", score=12.3,
                    quality={"score": 81.2, "grade": "A"})
        greed = dict(base, ticker="GREED", nameEn="Greedy Co.", score=88.8,
                     quality=None)
        return [base, fear, greed]

    def _en(self):
        return bp.en_page(self._stocks(),
                          {"generatedAt": "2026-12-29T00:00:00.000Z",
                           "market": {"score": 50.0, "asOf": "2026-12-28"},
                           "galaxies": []})

    def test_en_home_english_name_search(self):
        page = self._en()
        self.assertIn('id="q"', page)
        self.assertIn("Nvidia", page)
        self.assertIn("NVIDIA Corp.", page)  # SEARCH_DATA baked in
        self.assertIn("SEARCH_DATA", page)
        self.assertIn("No matching stock", page)

    def test_en_home_extreme_share_cards(self):
        page = self._en()
        self.assertIn("Extreme-zone share cards", page)
        self.assertIn("Extreme Fear", page)
        self.assertIn("Extreme Greed", page)
        self.assertIn("Copy card", page)
        self.assertIn("EXTREME_SHARE", page)
        # share text: thresholds, links, slogan, disclaimer, quality honesty
        self.assertIn("stocks/FEAR/", page)
        self.assertIn("stocks/GREED/", page)
        self.assertIn("When others are afraid, we look at the stars", page)
        self.assertIn("not investment advice", page)
        self.assertIn("Quality not evaluated", page)

    def test_en_no_paywall_or_public_candidate_history(self):
        page = self._en()
        self.assertNotIn("candidateHistory", page)
        for word in ("paywall", "subscribe to unlock", "premium plan"):
            self.assertNotIn(word, page.lower())

    def test_stock_page_share_button_english(self):
        page = bp.stock_page(self._stocks()[0],
                             {"generatedAt": "2026-12-29T00:00:00.000Z",
                              "market": {"score": 50.0}}, [], 329)
        self.assertIn("Copy share card (for Threads)", page)
        self.assertIn("STOCK_SHARE", page)
        self.assertIn("When others are afraid", page)
        self.assertNotIn("candidateHistory", page)


class TestEnglishUniverseInterface(unittest.TestCase):
    """영어판 우주 인터페이스: 행성·은하·후보·신호·SEO 정적 HTML."""

    def _data(self):
        base = TestSeoPagesEnglishNames()._stock()
        cand = dict(base, ticker="CAND", nameEn="Candidate Co.", score=20.0,
                    candidate=True, volumeRatio=2.0,
                    quality={"score": 81.2, "grade": "A"},
                    businessSignals=[{"date": "2026-12-20", "kind": "revenue",
                                      "tone": "positive"}])
        term = dict(base, ticker="TERM", nameEn="Terminated Co.", score=80.0,
                    candidate=False, volumeRatio=0.2, quality=None,
                    businessSignals=[{"date": "2026-12-10", "kind": "termination",
                                      "tone": "negative"}])
        old = dict(base, ticker="OLD", nameEn="Old Signal Co.", score=50.0,
                   candidate=False,
                   businessSignals=[{"date": "2026-01-01", "kind": "revenue",
                                     "tone": "positive"}])
        data = {"generatedAt": "2026-12-29T00:00:00.000Z",
                "market": {"score": 56.0, "price": 700.0, "changePercent": 0.1,
                           "asOf": "2026-12-28"},
                "galaxies": [{"key": "semiconductor", "score": 36.9,
                              "proxyTicker": "SMH", "changePercent": 0.7}]}
        return [base, cand, term, old], data

    def test_planet_rules(self):
        stocks, data = self._data()
        page = bp.en_page(stocks, data)
        # flow + brand
        for text in ("When others are afraid, we look at the stars",
                     "Market temperature", "Contrarian candidates",
                     "Explore the galaxies", "Semiconductors Galaxy",
                     "How to read a planet", "gold ring"):
            self.assertIn(text, page)
        # candidate gold ring, overheated ring, satellites recent-only
        self.assertIn('class="planet candidate" href="../stocks/CAND/"', page)
        self.assertIn('class="planet overheat" href="../stocks/TERM/"', page)
        self.assertIn('class="satellite positive"', page)
        self.assertIn('class="satellite negative"', page)
        self.assertEqual(page.count('class="satellite positive"'), 3)  # CAND x3, OLD excluded
        self.assertEqual(page.count('class="satellite negative"'), 1)
        # size from market cap, brightness from volume
        self.assertGreater(bp.planet_size(3_000_000_000_000), bp.planet_size(1_000_000_000))
        self.assertGreater(bp.planet_brightness(2.0), bp.planet_brightness(0.2))
        self.assertIn("--sz:", page)
        self.assertIn("--bright:", page)

    def test_static_seo_and_sheet(self):
        stocks, data = self._data()
        page = bp.en_page(stocks, data)
        # every planet is a real link with score/date text for crawlers
        for t in ("NVDA", "CAND", "TERM", "OLD"):
            self.assertIn(f'href="../stocks/{t}/"', page)
        self.assertIn("as of 2026-12-28", page)
        self.assertIn("Quality not evaluated", page)
        self.assertIn("SHEET_DATA", page)
        self.assertIn("Open planet page", page)
        self.assertIn("Copy share card", page)
        self.assertIn("SHEET_DATA[window.currentTicker].share", page)
        self.assertIn("Extreme-zone share cards", page)
        self.assertNotIn("candidateHistory", page)

    def test_cluster_cap_watch_and_holding_rule(self):
        base = TestSeoPagesEnglishNames()._stock()

        def cand(ticker, cluster, qscore):
            return dict(base, ticker=ticker, nameEn=f"{ticker} Co.",
                        cluster=cluster, score=30.0, sectorScore=45.2,
                        candidate=True,
                        quality={"score": qscore, "grade": "A"})

        stocks = [cand("KGC", "금 채굴", 89.9), cand("AU", "금 채굴", 89.8),
                  cand("PAAS", "금 채굴", 81.3), cand("HOOD", "핀테크", 73.6),
                  dict(base, ticker="INOD", nameEn="Innodata Inc.",
                       cluster="데이터", score=25.9, sectorScore=41.3,
                       candidate=False,
                       quality={"score": 81.2, "grade": "A"})]
        data = {"generatedAt": "2027-01-02T00:00:00.000Z",
                "market": {"score": 49.8, "asOf": "2027-01-01"},
                "galaxies": []}
        page = bp.en_page(stocks, data)
        cand_section = page.split('id="candList"')[1].split(
            '<p class="watch-head">')[0]
        # 같은 클러스터(금 채굴) 최대 2개: PAAS는 상위 목록에서 빠진다
        self.assertIn("KGC", cand_section)
        self.assertIn("AU", cand_section)
        self.assertNotIn("PAAS", cand_section)
        self.assertIn("HOOD", cand_section)
        # 관찰: 후보 수(4)에 안 들어가고 따로 표시된다
        self.assertIn("<b>Watch 1</b>", page)
        self.assertIn("INOD", page.split('<p class="watch-head">')[1])
        self.assertIn("not candidates", page)
        self.assertIn("at most 2 per cluster", page)
        # 보유 분리 원칙은 접기 안에
        self.assertIn("leaving the candidate list is not a sell signal", page)
        self.assertIn("75+ for 7 straight days", page)
        self.assertNotIn("candidateHistory", page)
        # cap_cluster 단위 동작
        rows = [{"ticker": t, "cluster": c} for t, c in
                (("A", "x"), ("B", "x"), ("C", "x"), ("D", "y"))]
        self.assertEqual([r["ticker"] for r in bp.cap_cluster(rows, 3)],
                         ["A", "B", "D"])
        self.assertTrue(bp.is_watch(stocks[-1]))
        self.assertFalse(bp.is_watch(stocks[0]))

    def test_visible_text_is_folded(self):
        stocks, data = self._data()
        page = bp.en_page(stocks, data)
        # long explanations live inside <details>, not as loose paragraphs
        self.assertIn("<summary>How to read a planet</summary>", page)
        self.assertIn("<summary>Candidate rule</summary>", page)
        self.assertIn("<summary>Graham · Buffett · Munger · Marks</summary>", page)
        self.assertIn("<summary>How the score works</summary>", page)
        self.assertNotIn('class="masters-row"', page)
        self.assertNotIn('class="steps"', page)
        self.assertNotIn("· sector sentiment", page)


if __name__ == "__main__":
    unittest.main()
