#!/usr/bin/env python3
"""update_data.py 오프라인 단위 테스트 (네트워크 없음).

실행: python3 -m unittest test_update_data -v   (또는 python3 test_update_data.py)
"""
import json
import os
import unittest
from datetime import datetime, timezone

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

    def test_universe_shape(self):
        if not self.universe:
            self.skipTest("universe.json 없음")
        self.assertEqual(len(self.universe["stocks"]), 104)
        self.assertEqual(len(self.universe["galaxies"]), 7)
        self.assertEqual(self.universe["marketProxy"]["ticker"], "SPY")
        tickers = [s["ticker"] for s in self.universe["stocks"]]
        self.assertEqual(len(set(tickers)), 104)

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
        self.assertEqual(by_ticker["APP"]["score"], 76.8)
        self.assertEqual(by_ticker["INOD"]["score"], 30.2)
        self.assertTrue(by_ticker["INOD"]["candidate"])
        vst = by_ticker["VST"]  # 조회 실패 상태 정직하게 유지
        self.assertFalse(vst["ok"])
        self.assertIsNone(vst["price"])
        self.assertIsNone(vst["score"])
        self.assertEqual(self.data["dataMeta"]["totalCount"], 104)
        self.assertEqual(self.data["dataMeta"]["pricedCount"], 103)


if __name__ == "__main__":
    unittest.main()
