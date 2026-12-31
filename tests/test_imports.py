"""v0.17 导入数据模块测试：解析/规范化/PIT/入库/覆盖状态。"""
import json
import tempfile
import unittest
from pathlib import Path

from quantlab.data import store
from quantlab.imports import (
    DATASET_SPECS,
    finance_asof_array,
    import_rows,
    import_status,
    load_finance_asof,
    load_stock_field,
    normalize_code,
    parse_date,
    parse_import_csv,
    parse_num,
    update_dataset_meta,
)


class TestNormalize(unittest.TestCase):
    def test_normalize_code(self):
        self.assertEqual(normalize_code("600000"), "600000")
        self.assertEqual(normalize_code("sh600519"), "600519")
        self.assertEqual(normalize_code("000001.SZ"), "000001")
        self.assertEqual(normalize_code("300750"), "300750")
        self.assertEqual(normalize_code("830799.BJ"), "830799")
        self.assertIsNone(normalize_code("abc"))
        self.assertIsNone(normalize_code(""))

    def test_parse_date(self):
        self.assertEqual(parse_date("2026-12-25"), "2026-12-25")
        self.assertEqual(parse_date("20261225"), "2026-12-25")
        self.assertEqual(parse_date("2026/12/5"), "2026-12-05")
        self.assertIsNone(parse_date("bad"))
        self.assertIsNone(parse_date(""))

    def test_parse_num(self):
        self.assertEqual(parse_num("1,234.5"), 1234.5)
        self.assertEqual(parse_num("12%"), 12.0)
        self.assertIsNone(parse_num("-"))
        self.assertIsNone(parse_num(""))


class TestParseCsv(unittest.TestCase):
    def test_moneyflow_alias_mapping(self):
        spec = DATASET_SPECS["moneyflow"]
        csv = (
            "日期,股票代码,主力净流入-净额,主力净流入-净占比\n"
            "2026-12-25,600000,1000.5,3.2\n"
            "20261225,sh600519,-5,0.01\n"
            ",600000,9,9\n"
        )
        r = parse_import_csv(spec, csv)
        self.assertEqual(r["mapping"]["main_net"], "主力净流入-净额")
        self.assertEqual(r["stats"]["imported"], 2)
        self.assertEqual(r["stats"]["skipped_date"], 1)  # 代码有效但日期为空的行
        self.assertEqual(r["rows"][0]["code"], "600000")
        self.assertEqual(r["rows"][0]["values"]["main_net"], 1000.5)

    def test_finance_requires_ann_date(self):
        spec = DATASET_SPECS["finance"]
        csv = (
            "报告期,证券代码,净资产收益率,净利润-同比增长,最新公告日期\n"
            "2026-09-30,000001,11.2,8.5,2026-10-28\n"
            "2026-09-30,000002,9.0,4.0,\n"
        )
        r = parse_import_csv(spec, csv)
        self.assertEqual(r["stats"]["imported"], 1)
        self.assertEqual(r["stats"]["skipped_required"], 1)
        row = r["rows"][0]
        self.assertEqual(row["trade_date"], "2026-09-30")
        self.assertEqual(row["values"]["ann_date"], "2026-10-28")

    def test_missing_required_column_raises(self):
        spec = DATASET_SPECS["moneyflow"]
        with self.assertRaises(ValueError):
            parse_import_csv(spec, "日期,代码\n2026-12-25,600000\n")

    def test_field_map_override(self):
        spec = DATASET_SPECS["moneyflow"]
        csv = "日期,代码,自定义净额列\n2026-12-25,600000,77\n"
        r = parse_import_csv(spec, csv, {"main_net": "自定义净额列"})
        self.assertEqual(r["rows"][0]["values"]["main_net"], 77.0)

    def test_lhb_dedupe(self):
        spec = DATASET_SPECS["lhb"]
        csv = (
            "上榜日,代码,龙虎榜净买额,上榜原因\n"
            "2026-12-25,600000,100,日涨幅偏离值达7%\n"
            "2026-12-25,600000,100,日换手率达20%\n"
        )
        r = parse_import_csv(spec, csv)
        self.assertEqual(r["stats"]["imported"], 1)


class TestStoreRoundtrip(unittest.TestCase):
    def _conn(self):
        f = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        f.close()
        conn = store.connect(f.name)
        store.init_db(conn)
        self.addCleanup(lambda: (conn.close(), Path(f.name).unlink(missing_ok=True)))
        return conn

    def test_import_rows_and_status(self):
        conn = self._conn()
        rows = [
            {"code": "600000", "trade_date": "2026-12-24", "values": {"main_net": 100.0}},
            {"code": "600000", "trade_date": "2026-12-25", "values": {"main_net": -50.0}},
            {"code": "000001", "trade_date": "2026-12-25", "values": {"main_net": 30.0}},
        ]
        n = import_rows(conn, "moneyflow", rows)
        self.assertEqual(n, 3)
        # UPSERT 覆盖
        import_rows(conn, "moneyflow", rows[:1])
        data = load_stock_field(conn, "moneyflow", "main_net", ["600000", "000001"])
        self.assertEqual(data["600000"]["2026-12-24"], 100.0)
        self.assertEqual(data["600000"]["2026-12-25"], -50.0)
        st = import_status(conn)
        self.assertEqual(st["moneyflow"]["rows"], 3)
        self.assertEqual(st["moneyflow"]["date_min"], "2026-12-24")
        self.assertEqual(st["moneyflow"]["date_max"], "2026-12-25")
        meta = conn.execute("SELECT row_count FROM imported_datasets WHERE name='moneyflow'").fetchone()
        self.assertEqual(meta["row_count"], 3)

    def test_finance_pit_asof(self):
        conn = self._conn()
        rows = [
            {"code": "000001", "trade_date": "2026-06-30", "values": {"ann_date": "2026-08-28", "report_date": "2026-06-30", "roe": 10.0, "profit_yoy": 5.0}},
            {"code": "000001", "trade_date": "2026-09-30", "values": {"ann_date": "2026-10-30", "report_date": "2026-09-30", "roe": 12.0, "profit_yoy": 9.0}},
        ]
        import_rows(conn, "finance", rows)
        asof = load_finance_asof(conn, "roe", ["000001"])
        # 公告日 +1 天起可用
        self.assertEqual(asof["000001"][0][0], "2026-08-29")
        self.assertEqual(asof["000001"][1][0], "2026-10-31")
        arr = finance_asof_array(asof["000001"], ["2026-08-28", "2026-08-29", "2026-10-30", "2026-11-01"])
        self.assertTrue(arr[0] != arr[0])  # NaN：公告日当天不可用
        self.assertEqual(arr[1], 10.0)
        self.assertEqual(arr[2], 10.0)
        self.assertEqual(arr[3], 12.0)

    def test_finance_missing_ann_fallback_lag(self):
        conn = self._conn()
        rows = [
            {"code": "000002", "trade_date": "2026-06-30", "values": {"report_date": "2026-06-30", "roe": 8.0}},
        ]
        import_rows(conn, "finance", rows)
        asof = load_finance_asof(conn, "roe", ["000002"])
        # 无公告日期 → 报告期 + 45 天
        self.assertEqual(asof["000002"][0][0], "2026-08-14")

    def test_update_dataset_meta_all(self):
        conn = self._conn()
        from quantlab.imports import refresh_all_dataset_meta

        refresh_all_dataset_meta(conn)
        names = {r["name"] for r in conn.execute("SELECT name FROM imported_datasets")}
        self.assertEqual(names, set(DATASET_SPECS.keys()))


if __name__ == "__main__":
    unittest.main()
