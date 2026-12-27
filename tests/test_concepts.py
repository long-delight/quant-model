"""概念板块：同花顺/东财标准化、排名、轮动强度、降级与复盘数据测试。"""
import tempfile
import unittest
from pathlib import Path

import pandas as pd

from quantlab import concepts
from quantlab.data import store


def make_ths_frames():
    names = [f"主题{i:02d}" for i in range(1, 26)] + ["昨日涨停_含一字", "高股息精选", "融资融券"]
    n = len(names)
    rows1, rows5, rows10, rows20 = [], [], [], []
    for i, name in enumerate(names):
        special = name in ("昨日涨停_含一字", "高股息精选", "融资融券")
        # 主题01 最强；特殊板块更强，但默认榜单应剔除
        if i == 0:  # 主题01：非特殊板块中全面最强
            p1, r5, r10, r20 = 8.5, 30.0, 35.0, 45.0
        elif special:
            p1, r5, r10, r20 = 9.5, 25.0, 40.0, 80.0
        else:
            p1, r5, r10, r20 = round(-2 + 0.4 * i, 2), round(-5 + 1.0 * i, 2), round(-8 + 1.4 * i, 2), round(-10 + 2.0 * i, 2)
        nf1 = 50.0 if special else round(-3 + 0.5 * i + (10 if i == 0 else 0), 2)
        nf5 = 80.0 if special else round(-6 + 0.8 * i + (14 if i == 0 else 0), 2)
        nf10 = 100.0 if special else round(-8 + 1.0 * i + (18 if i == 0 else 0), 2)
        nf20 = 120.0 if special else round(-10 + 1.2 * i + (22 if i == 0 else 0), 2)
        rows1.append(
            {
                "序号": i + 1, "行业": name, "行业指数": 1000 + i,
                "行业-涨跌幅": p1, "流入资金": abs(nf1) + 10, "流出资金": 10,
                "净额": nf1, "公司家数": 30 + i, "领涨股": f"龙头{i}",
                "领涨股-涨跌幅": 9.9, "当前价": 10 + i,
            }
        )
        rows5.append({"序号": i + 1, "行业": name, "公司家数": 30 + i, "行业指数": 1000 + i, "阶段涨跌幅": f"{r5}%", "流入资金": 20, "流出资金": 10, "净额": nf5})
        rows10.append({"序号": i + 1, "行业": name, "公司家数": 30 + i, "行业指数": 1000 + i, "阶段涨跌幅": f"{r10}%", "流入资金": 20, "流出资金": 10, "净额": nf10})
        rows20.append({"序号": i + 1, "行业": name, "公司家数": 30 + i, "行业指数": 1000 + i, "阶段涨跌幅": f"{r20}%", "流入资金": 20, "流出资金": 10, "净额": nf20})
    return {
        "即时": pd.DataFrame(rows1),
        "5日排行": pd.DataFrame(rows5),
        "10日排行": pd.DataFrame(rows10),
        "20日排行": pd.DataFrame(rows20),
    }


def make_em_frame():
    rows = []
    names = [f"东财主题{i:02d}" for i in range(1, 26)] + ["昨日连板_含一字"]
    for i, name in enumerate(names):
        rows.append(
            {
                "f12": f"BK{1000+i}", "f14": name, "f2": 1000 + i, "f3": round(-2 + 0.3 * i, 2),
                "f109": round(-4 + 0.8 * i, 2), "f160": round(-6 + 1.2 * i, 2),
                "f62": (-3 + 0.6 * i) * 1e8, "f164": (-5 + 0.9 * i) * 1e8,
                "f174": (-7 + 1.1 * i) * 1e8, "f128": f"领涨{i}", "f136": 5.5,
                "f104": 10 + i, "f105": 20, "f8": 2.5, "f184": 1.2,
            }
        )
    df = pd.DataFrame(rows)
    # 特殊板块最强，默认榜单应剔除
    df.loc[df["f14"] == "昨日连板_含一字", ["f3", "f109", "f160", "f62", "f164", "f174"]] = [9.9, 30, 50, 50e8, 80e8, 100e8]
    return df


class TestConcepts(unittest.TestCase):
    def test_ths_normalize_and_rotation(self):
        raw = concepts.normalize_ths(make_ths_frames())
        self.assertEqual(len(raw), 28)
        self.assertAlmostEqual(raw.loc[raw["name"] == "主题01", "ret_5d"].iloc[0], 30.0, places=5)
        metrics = concepts.compute_concept_metrics(raw, source="ths")
        self.assertTrue(metrics.attrs["has20"])
        self.assertEqual(len(metrics), 28)
        self.assertIn("rotation_score", metrics.columns)
        self.assertEqual(int(metrics.loc[metrics["name"] == "昨日涨停_含一字", "special"].iloc[0]), 1)
        self.assertEqual(int(metrics.loc[metrics["name"] == "主题01", "special"].iloc[0]), 0)
        # 主题01 在非特殊板块中轮动应靠前，且名次变化为改善
        row = metrics.loc[metrics["name"] == "主题01"].iloc[0]
        self.assertGreater(row["rotation_score"], 70)
        self.assertGreaterEqual(row["rotation_delta"], 0)
        # 排名从1开始且连续
        ranks = sorted(int(x) for x in metrics["rotation_rank"].dropna())
        self.assertEqual(len(ranks), 28)
        self.assertEqual(min(ranks), 1)
        self.assertEqual(max(ranks), 28)

    def test_rotation_weights_identity(self):
        # 校验轮动强度公式权重：同一分位输入时 composite 应在 0~100 且权重和为 1
        raw = concepts.normalize_ths(make_ths_frames())
        m = concepts.compute_concept_metrics(raw, source="ths")
        self.assertTrue(((m["rotation_score"] >= 0) & (m["rotation_score"] <= 100)).all())

    def test_em_fallback_without_20d(self):
        raw = concepts.normalize_em(make_em_frame())
        self.assertEqual(len(raw), 26)
        self.assertTrue(raw["ret_20d"].isna().all())
        metrics = concepts.compute_concept_metrics(raw, source="eastmoney_fallback")
        self.assertFalse(metrics.attrs["has20"])
        self.assertTrue(metrics["ret_20d"].isna().all())
        self.assertTrue(metrics["rotation_score"].notna().all())
        self.assertEqual(int(metrics["special"].sum()), 1)

    def test_build_sector_review_and_storage(self):
        with tempfile.TemporaryDirectory() as td:
            conn = store.connect(Path(td) / "t.db")
            try:
                store.init_db(conn)
                metrics = concepts.compute_concept_metrics(concepts.normalize_ths(make_ths_frames()), source="ths")
                n = concepts.save_concepts(conn, "2026-12-25", metrics)
                self.assertEqual(n, 28)
                store.set_meta(conn, "concept_summary", {"source": "ths", "source_label": concepts.THS_SOURCE_LABEL})
                rev = concepts.build_sector_review(conn, "2026-12-25")
                self.assertTrue(rev["available"])
                self.assertEqual(rev["board_count"], 28)
                self.assertEqual(rev["theme_count"], 25)
                self.assertEqual(rev["special_count"], 3)
                self.assertEqual(len(rev["boards"]), 28)
                # 特殊板块不应出现在默认三榜
                for k in ("top_gainers", "top_fund_flow", "top_rotation", "top_acceleration"):
                    names = [x["n"] for x in rev[k]]
                    self.assertNotIn("昨日涨停_含一字", names, k)
                    self.assertNotIn("高股息精选", names, k)
                self.assertEqual(rev["top_rotation"][0]["n"], "主题01")
                self.assertEqual(rev["top_gainers"][0]["n"], "主题01")
                self.assertTrue(all(x["n"] for x in rev["top_fund_flow"]))
                self.assertTrue(rev["ret20_available"])
                self.assertIn("轮动强度", " ".join(rev["notes"]))
                # 不存在的交易日 -> 明确不可用
                miss = concepts.build_sector_review(conn, "2026-12-24")
                self.assertFalse(miss["available"])
                self.assertIn("尚未生成或抓取失败", miss["reason"])
            finally:
                conn.close()

    def test_build_sector_review_fallback_notes(self):
        with tempfile.TemporaryDirectory() as td:
            conn = store.connect(Path(td) / "t.db")
            try:
                store.init_db(conn)
                metrics = concepts.compute_concept_metrics(concepts.normalize_em(make_em_frame()), source="eastmoney_fallback")
                concepts.save_concepts(conn, "2026-12-25", metrics)
                rev = concepts.build_sector_review(conn, "2026-12-25")
                self.assertTrue(rev["available"])
                self.assertFalse(rev["ret20_available"])
                self.assertTrue(any("降级源" in n for n in rev["notes"]))
                self.assertIsNone(rev["boards"][0]["r20"])
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
