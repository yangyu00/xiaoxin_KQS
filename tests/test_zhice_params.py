"""智策入参归一化单测（由 xiaoxin_KAS 迁入，import 改为 app.domain.zhice_params）。"""
import unittest
from datetime import datetime

from app.domain.zhice_params import (
    build_balance_chart,
    build_zhice_payload,
    chart_of,
    normalize_time_params,
)


class TestNormalizeTimeParams(unittest.TestCase):
    def test_balance_30_days_window(self):
        out = normalize_time_params("YESY_ZJYEBD", {"endtime": "2026-03-31 12:00:00"})
        self.assertEqual(out["endtime"], "2026-03-31 12:00:00")
        self.assertEqual(out["starttime"], "2026-03-01 00:00:00")

    def test_balance_defaults_to_now(self):
        now = datetime(2026, 12, 9, 10, 0, 0)
        out = normalize_time_params("YESY_ZJYEBD", {}, now=now)
        self.assertEqual(out["endtime"], "2026-12-09 10:00:00")
        self.assertEqual(out["starttime"], "2026-11-09 00:00:00")

    def test_qfbtjcx_valid_stop_time(self):
        out = normalize_time_params("YYSY_QFBTJCX", {"time_tj": "20260315"})
        self.assertEqual(out["starttime"], "2026-03-15 00:00:00")
        self.assertEqual(out["endtime"], "2026-03-15 23:59:59")

    def test_qfbtjcx_missing_or_invalid_stop_time_clears_window(self):
        for value in ("", "2026-03-15", "20261315"):
            out = normalize_time_params(
                "YYSY_QFBTJCX", {"time_tj": value, "starttime": "x", "endtime": "y"}
            )
            self.assertEqual((out["starttime"], out["endtime"]), ("", ""))

    def test_jfbkjcx_valid_and_invalid_payment_time(self):
        valid = normalize_time_params("YESY_JFBKJCX", {"time_jf": "20260315", "starttime": "keep"})
        self.assertEqual(valid["time_jf"], "20260315")
        self.assertEqual(valid["starttime"], "keep")
        invalid = normalize_time_params(
            "YESY_JFBKJCX", {"time_jf": "20261315", "starttime": "keep"}
        )
        self.assertEqual(invalid["time_jf"], "")
        self.assertEqual(invalid["starttime"], "")

    def test_does_not_mutate_input(self):
        params = {"endtime": "2026-03-31 12:00:00"}
        normalize_time_params("YESY_ZJYEBD", params)
        self.assertEqual(params, {"endtime": "2026-03-31 12:00:00"})


class TestBuildPayload(unittest.TestCase):
    def test_structure_and_prodid_priority(self):
        payload = build_zhice_payload(
            "GENERIC",
            {"servnumber": "15000000000", "region": "531", "prodid": "from-llm"},
            staff_no="00000001",
        )
        self.assertEqual(payload["staffNo"], "00000001")
        self.assertEqual(payload["apiCode"], "GENERIC")
        info = payload["businessInfo"]
        self.assertEqual(info["servnumber"], "15000000000")
        self.assertEqual(info["region"], "531")
        self.assertEqual(info["prodid"], "from-llm")
        # time_tj 只用于推导时间窗，按上游契约不进 businessInfo
        self.assertNotIn("time_tj", info)

    def test_missing_prodid_is_empty_string(self):
        payload = build_zhice_payload("GENERIC", {})
        self.assertEqual(payload["businessInfo"]["prodid"], "")

    def test_prodname_is_forwarded(self):
        payload = build_zhice_payload(
            "GENERIC", {"prodid": "from-llm", "prodname": "5元包电提醒+手机报"}
        )
        info = payload["businessInfo"]
        self.assertEqual(info["prodname"], "5元包电提醒+手机报")
        self.assertEqual(info["prodid"], "from-llm")
        # time_tj 只用于推导时间窗，按上游契约不进 businessInfo
        self.assertNotIn("time_tj", info)

    def test_missing_prodname_is_empty_string(self):
        payload = build_zhice_payload("GENERIC", {"prodname": None})
        self.assertEqual(payload["businessInfo"]["prodname"], "")

    def test_prodname_changes_payload_so_cache_key_changes(self):
        a = build_zhice_payload("GENERIC", {"api_code": "X", "prodname": "套餐A"})
        b = build_zhice_payload("GENERIC", {"api_code": "X", "prodname": "套餐B"})
        self.assertNotEqual(a, b)

    def test_empty_values_are_normalized(self):
        payload = build_zhice_payload("GENERIC", {"region": None, "starttime": None})
        self.assertEqual(payload["businessInfo"]["region"], "999")
        self.assertEqual(payload["businessInfo"]["starttime"], "")


class TestChartStrategy(unittest.TestCase):
    def test_only_balance_api_produces_chart(self):
        self.assertIsNone(chart_of("GENERIC", {}))
        self.assertIsNotNone(chart_of("YESY_ZJYEBD", {}))

    def test_balance_chart_shape(self):
        result = {"CHANGE_BALANCE": [{"日期": "2026-03-01", "期初余额": 10}]}
        chart = build_balance_chart(result)
        self.assertEqual(chart["charts"]["name"], "余额趋势变化图")
        self.assertEqual(chart["charts"]["x"], ["2026-03-01"])
        self.assertEqual(chart["charts"]["y"][0]["data"], [10])
        self.assertEqual(chart["api_data"]["CHANGE_BALANCE"], result["CHANGE_BALANCE"])

    def test_non_dict_result_is_safe(self):
        self.assertEqual(build_balance_chart(None)["charts"]["x"], [])


if __name__ == "__main__":
    unittest.main()
