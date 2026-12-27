"""单元测试：标的池过滤与 ETF 分类。"""
import unittest

import pandas as pd

from quantlab.data import universe


class TestUniverse(unittest.TestCase):
    def test_classify_stock(self):
        cases = [
            ("600519", "贵州茅台", "main", False),
            ("000001", "平安银行", "main", False),
            ("300750", "宁德时代", "chinext", False),
            ("688981", "中芯国际", "star", True),
            ("920000", "安徽凤凰", "bj", True),
            ("600123", "ST宁科", "main", True),
            ("300123", "*ST某股", "chinext", True),
            ("000456", "退市某股", "main", True),
        ]
        for code, name, board, excluded in cases:
            b, ex = universe.classify_stock(code, name)
            self.assertEqual(b, board, code)
            self.assertEqual(ex, excluded, code)

    def test_classify_etf(self):
        broad = [
            "沪深300ETF华夏", "中证A500ETF摩根", "创业板ETF易方达", "上证50ETF",
            "A500ETF华泰柏瑞", "上证指数ETF国泰", "红利ETF华泰柏瑞",
            "深价值ETF交银", "180治理ETF交银",
        ]
        cross = ["恒生科技ETF华夏", "纳指ETF广发", "标普500ETF国泰", "港股通红利ETF", "沪港深500ETF华夏"]
        theme = [
            "芯片ETF国联安", "医药ETF易方达", "证券ETF国泰", "光伏ETF华泰柏瑞",
            "创业板人工智能ETF华宝",
        ]
        excluded = [
            "黄金ETF华安", "豆粕ETF华夏", "国债ETF", "科创50ETF", "双创50ETF",
            "货币ETF", "可转债ETF", "银华日利ETF", "华宝添益ETF", "华泰天天金ETF",
        ]
        for name in broad:
            cat, inc = universe.classify_etf(name)
            self.assertEqual(cat, "broad", name)
            self.assertTrue(inc, name)
        for name in cross:
            cat, inc = universe.classify_etf(name)
            self.assertEqual(cat, "cross_border", name)
            self.assertTrue(inc, name)
        for name in theme:
            cat, inc = universe.classify_etf(name)
            self.assertEqual(cat, "industry_theme", name)
            self.assertTrue(inc, name)
        for name in excluded:
            cat, inc = universe.classify_etf(name)
            self.assertFalse(inc, name)

    def test_build_stock_records_counts(self):
        spot = pd.DataFrame(
            [
                {"symbol": "sh600519", "code": "600519", "name": "贵州茅台", "price": 1500.0, "pct_chg": 1.0, "volume": 100.0, "amount": 1.5e9},
                {"symbol": "sz300750", "code": "300750", "name": "宁德时代", "price": 200.0, "pct_chg": -1.0, "volume": 100.0, "amount": 2.0e9},
                {"symbol": "sh688981", "code": "688981", "name": "中芯国际", "price": 60.0, "pct_chg": 0.5, "volume": 100.0, "amount": 1.0e9},
                {"symbol": "sh600123", "code": "600123", "name": "ST宁科", "price": 3.0, "pct_chg": 0.0, "volume": 100.0, "amount": 1.0e7},
            ]
        )
        records, stats = universe.build_stock_records(spot)
        self.assertEqual(stats["total"], 4)
        self.assertEqual(stats["main"], 1)
        self.assertEqual(stats["chinext"], 1)
        self.assertEqual(stats["star_excluded"], 1)
        self.assertEqual(stats["st_excluded"], 1)
        by_code = {r["code"]: r for r in records}
        self.assertEqual(by_code["600519"]["in_pool"], 1)
        self.assertEqual(by_code["300750"]["board"], "chinext")
        self.assertEqual(by_code["688981"]["in_pool"], 0)
        self.assertEqual(by_code["600123"]["in_pool"], 0)


if __name__ == "__main__":
    unittest.main()
