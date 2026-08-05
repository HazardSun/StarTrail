"""回归测试：儒略日计算不能偏差半天（详见 astronomy_api._julian_day）。

历史上 (h-12)/24 多减 0.5 天，导致本地恒星时偏 ~180°、
所有依赖 LST 的天体位置/DSO 可见性/星图定位全错乱。
"""
import os
import sys

# 让脚本在进行式直接运行时也能找到项目根目录的 app 包
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from datetime import datetime, timezone

from app.api.astronomy_api import SkyCalculator


def test_julian_day_no_half_day_offset():
    # 已知标准值（UTC）
    assert abs(
        SkyCalculator._julian_day(datetime(2000, 1, 1, 0, 0, 0, tzinfo=timezone.utc))
        - 2451544.5
    ) < 1e-6
    assert abs(
        SkyCalculator._julian_day(datetime(2000, 1, 1, 12, 0, 0, tzinfo=timezone.utc))
        - 2451545.0
    ) < 1e-6
    # 同一天 0 点与 12 点应正好相差 0.5 天
    a = SkyCalculator._julian_day(datetime(2026, 8, 3, 0, 0, 0, tzinfo=timezone.utc))
    b = SkyCalculator._julian_day(datetime(2026, 8, 3, 12, 0, 0, tzinfo=timezone.utc))
    assert abs((b - a) - 0.5) < 1e-9


if __name__ == "__main__":
    test_julian_day_no_half_day_offset()
    print("JD test PASSED")
