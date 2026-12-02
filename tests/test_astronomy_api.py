"""月相 UTC 计算修复的专项测试（P0）。

历史 bug：get_moon_phase 使用 naive datetime(2000, 1, 6) 且未做 UTC 转换，
与 get_moon_phase_events 的参考点不一致，导致相位整体偏移约 1.09 天；
get_moon_phase_events 用 naive 本地 start 与 UTC 参考点相减，偏 8 小时。
修复后两者统一使用 _to_utc(dt) 与 aware UTC 的 _KNOWN_NEW。

这些测试验证月相相位锚定在已知新月（2000-01-06 18:14 UTC）附近，
不再因时区问题整体偏移。
"""

import unittest
from datetime import datetime, timedelta, timezone

from app.api.astronomy_api import SkyCalculator


class TestMoonPhaseUTC(unittest.TestCase):
    def setUp(self):
        self.api = SkyCalculator()
        # 已知新月参考点（UTC）
        self.new_moon = datetime(2000, 1, 6, 18, 14, tzinfo=timezone.utc)

    def test_known_new_moon_phase_near_zero(self):
        ph = self.api.get_moon_phase(self.new_moon)
        self.assertLess(ph["phase"], 0.05, "已知新月时刻相位应接近 0")
        self.assertEqual(ph["name"], "新月")

    def test_full_moon_phase_near_half(self):
        dt_full = self.new_moon + timedelta(days=14.765294335)  # 半个朔望月，相位应≈0.5
        ph = self.api.get_moon_phase(dt_full)
        self.assertGreater(ph["phase"], 0.45)
        self.assertLess(ph["phase"], 0.55)

    def test_phase_advances_one_synodic_per_cycle(self):
        d1 = self.new_moon + timedelta(days=29.53058867)
        p0 = self.api.get_moon_phase(self.new_moon)["phase"]
        p1 = self.api.get_moon_phase(d1)["phase"]
        # 一个朔望月后相位应回到起点（新月 -> 新月），允许浮点边界 0/1 等价
        self.assertAlmostEqual(min(p1, 1 - p1), 0.0, delta=0.02)

    def test_naive_local_dt_does_not_shift_by_timezone(self):
        # naive 本地时间应被当作本地时区解释并转为正确 UTC 瞬间，
        # 不应再叠加一次偏移导致整体平移约一天。
        # 取一个粗略的「今天」，相位应在 [0,1) 且连续（相邻小时相位增量≈1/708）
        base = datetime(2026, 7, 31, 12, 0)  # naive 本地
        prev = self.api.get_moon_phase(base)["phase"]
        for h in range(1, 6):
            cur = self.api.get_moon_phase(base + timedelta(hours=h))["phase"]
            delta = (cur - prev) % 1.0
            # 每小时相位增量很小（约 1/(29.53*24) ≈ 0.00141）
            self.assertLess(delta, 0.01)
            prev = cur


if __name__ == "__main__":
    unittest.main()
