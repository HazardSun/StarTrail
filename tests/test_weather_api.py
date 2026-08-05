"""观星指数（calc_stargazing_index）独立单元测试。

QA 视角：直接调用 ``app.api.weather_api.calc_stargazing_index``，构造 weather dict
传入，不触发任何真实网络请求。aqi_pm25 直接传值；需要覆盖 get_air_pollution 的
网络解析路径时，对 ``app.api.client.cached_get`` 打桩。

断言验证"正确行为"而非镜像实现：
- breakpoints 每项固定为 3 元组 (中文因子名, 值文本, 扣分文本)，UI 依赖该格式。
- 新参数全部 Optional 默认 None，旧调用不报错（向后兼容）。
- 太阳高度封顶：sun_altitude > -6 且 score > 15 -> score == 15。
- 月相归零：moon_altitude 非 None 且 < 0 -> 月相扣分 == 0。
"""

import unittest
from unittest import mock

from app.api import weather_api
from app.api.weather_api import (
    calc_stargazing_index,
    calc_dew_point,
    get_air_pollution,
)


def bp_lookup(breakpoints, name):
    """返回首个名为 name 的 breakpoint 的 (raw, pts_int)，不存在返回 None。

    仅适用于扣分值为数字的因子（云量/能见度/湿度/月相/风速/光污染/太阳高度/
    降水/露点差/大气透明度）。封顶项的第 3 元素为文案（如 "不建议"），请用
    cap_lookup。
    """
    for item in breakpoints:
        assert len(item) == 3, f"breakpoint 必须为 3 元组，实际: {item!r}"
        n, raw, pts = item
        if n == name:
            return raw, int(pts)
    return None


def cap_lookup(breakpoints, name):
    """返回封顶类 breakpoint（第 3 元素为文案而非数字）的 (raw, pts_str)。"""
    for item in breakpoints:
        assert len(item) == 3, f"breakpoint 必须为 3 元组，实际: {item!r}"
        n, raw, pts = item
        if n == name:
            return raw, pts
    return None


def clean_weather(**overrides):
    """构造一份"中性"天气：云量/能见度/湿度/风速均不扣分，仅光污染固定扣分。

    通过 overrides 可覆盖任意子字段，例如 rain={"1h":1.0} 或
    main={"temp":10,"humidity":50}。
    """
    weather = {
        "clouds": {"all": 0},
        "visibility": 10000,
        "main": {"humidity": 50, "temp": 15, "dew_point": 5, "pressure": 1013},
        "wind": {"speed": 0},
    }
    for key, val in overrides.items():
        if key == "main":
            weather["main"].update(val)
        else:
            weather[key] = val
    return weather


class TestSunAltitude(unittest.TestCase):
    """太阳高度 / 天文夜量化 + 硬封顶。"""

    def test_sun_altitude_four_brackets(self):
        # 中性天气，不传月相，逐档检查扣分与封顶
        cases = [
            (-20, 0, "天文夜(全黑)"),
            (-15, 10, "航海暮光"),
            (-9, 25, "暮光"),
            (5, 45, "白昼/民用暮光"),
        ]
        for alt, expect_deduct, expect_label in cases:
            with self.subTest(sun_altitude=alt):
                _, _, _, bp = calc_stargazing_index(
                    clean_weather(), moon_phase=None, sun_altitude=alt
                )
                raw, pts = bp_lookup(bp, "太阳高度")
                self.assertEqual(pts, expect_deduct,
                                 f"太阳高度 {alt}° 扣分应为 {expect_deduct}")
                self.assertEqual(raw, expect_label,
                                 f"太阳高度 {alt}° 标签应为 {expect_label}")

    def test_sun_altitude_cap_when_bright(self):
        # 天空未全黑（> -6°）时无论其它多好都封顶 score==15 并加封顶项
        score, _, _, bp = calc_stargazing_index(
            clean_weather(), moon_phase=None, sun_altitude=5
        )
        self.assertEqual(score, 15, "太阳高度 5° 应触发硬封顶 score==15")
        cap = cap_lookup(bp, "天文夜封顶")
        self.assertIsNotNone(cap, "应存在 '天文夜封顶' 封顶项")
        self.assertEqual(cap, ("天空未全黑", "不建议"))

    def test_sun_altitude_no_cap_when_dark(self):
        # -9° 仍属暮光，扣 25 但不触发 >-6 封顶；分数应高于 15
        score, _, _, bp = calc_stargazing_index(
            clean_weather(), moon_phase=None, sun_altitude=-9
        )
        self.assertGreater(score, 15, "-9° 不应触发天文夜封顶")
        self.assertIsNone(bp_lookup(bp, "天文夜封顶"),
                          "-9° 不应出现天文夜封顶项")


class TestPrecipitation(unittest.TestCase):
    """降水：实况优先，pop 为概率分支。"""

    def test_rain_1h_deducts_45(self):
        _, _, _, bp = calc_stargazing_index(
            clean_weather(rain={"1h": 1.0}), moon_phase=None
        )
        raw, pts = bp_lookup(bp, "降水")
        self.assertEqual(pts, 45)
        self.assertEqual(raw, "正在降水")

    def test_pop_0_7_deducts_30(self):
        _, _, _, bp = calc_stargazing_index(
            clean_weather(), moon_phase=None, pop=0.7
        )
        raw, pts = bp_lookup(bp, "降水")
        self.assertEqual(pts, 30)
        self.assertEqual(raw, "70%")

    def test_pop_0_4_deducts_15(self):
        _, _, _, bp = calc_stargazing_index(
            clean_weather(), moon_phase=None, pop=0.4
        )
        raw, pts = bp_lookup(bp, "降水")
        self.assertEqual(pts, 15)
        self.assertEqual(raw, "40%")

    def test_pop_none_no_rain_deducts_0(self):
        _, _, _, bp = calc_stargazing_index(
            clean_weather(), moon_phase=None, pop=None
        )
        raw, pts = bp_lookup(bp, "降水")
        self.assertEqual(pts, 0)
        self.assertEqual(raw, "无")


class TestDewPoint(unittest.TestCase):
    """露点差：temp 与 dew_point 都可用才扣分。"""

    def test_spread_1_deducts_10(self):
        _, _, _, bp = calc_stargazing_index(
            clean_weather(main={"temp": 10, "humidity": 50}),
            moon_phase=None, dew_point=9,
        )
        raw, pts = bp_lookup(bp, "露点差")
        self.assertEqual(pts, 10)
        self.assertEqual(raw, "1.0℃")

    def test_spread_3_deducts_5(self):
        _, _, _, bp = calc_stargazing_index(
            clean_weather(main={"temp": 10, "humidity": 50}),
            moon_phase=None, dew_point=7,
        )
        raw, pts = bp_lookup(bp, "露点差")
        self.assertEqual(pts, 5)
        self.assertEqual(raw, "3.0℃")

    def test_spread_10_deducts_0(self):
        _, _, _, bp = calc_stargazing_index(
            clean_weather(main={"temp": 10, "humidity": 50}),
            moon_phase=None, dew_point=0,
        )
        raw, pts = bp_lookup(bp, "露点差")
        self.assertEqual(pts, 0)
        self.assertEqual(raw, "10.0℃")

    def test_missing_temp_records_dash(self):
        # main 中没有 temp -> temp 为 None -> 记 "--"，扣 0
        w = clean_weather(main={"humidity": 50})
        w["main"].pop("temp", None)
        _, _, _, bp = calc_stargazing_index(w, moon_phase=None, dew_point=9)
        raw, pts = bp_lookup(bp, "露点差")
        self.assertEqual(raw, "--")
        self.assertEqual(pts, 0)

    def test_missing_temp_or_humidity_records_dash(self):
        # 修复后：只要 temp + humidity 都存在，calc_dew_point 会反推出真实露点，
        # 不再记 "--"。只有连 humidity（或 temp）也缺失、导致 calc_dew_point 返回
        # None 时，三级 fallback 全部失败，才记 "--" 扣 0。这里构造真实 OWM 返回
        # （刻意同时缺 dew_point 与 humidity/temp）覆盖该兜底路径。
        # 注意：clean_weather 的 main override 是"合并"而非"替换"，故需显式 pop 掉
        # 缺失字段，否则 humidity 默认值 50 仍在，露点会被正常反推。
        cases = [
            ({"temp": 10}, ["humidity"], "缺 humidity"),   # temp 在，humidity 缺
            ({"humidity": 50}, ["temp"], "缺 temp"),        # humidity 在，temp 缺
            ({}, ["temp", "humidity"], "temp 与 humidity 都缺"),  # 两者都缺
        ]
        for main_override, pop_keys, desc in cases:
            with self.subTest(desc=desc):
                w = clean_weather(main=main_override)
                w["main"].pop("dew_point", None)
                for k in pop_keys:
                    w["main"].pop(k, None)
                _, _, _, bp = calc_stargazing_index(w, moon_phase=None)
                raw, pts = bp_lookup(bp, "露点差")
                self.assertEqual(raw, "--",
                                 f"[{desc}] 露点差兜底应记 '--'")
                self.assertEqual(pts, 0,
                                 f"[{desc}] 露点差兜底应扣 0")


class TestAirQuality(unittest.TestCase):
    """大气透明度 / AQI 量化。"""

    def test_pm25_200_deducts_20(self):
        _, _, _, bp = calc_stargazing_index(
            clean_weather(), moon_phase=None, aqi_pm25=200
        )
        raw, pts = bp_lookup(bp, "大气透明度")
        self.assertEqual(pts, 20)
        self.assertEqual(raw, "重度污染")

    def test_pm25_100_deducts_12(self):
        _, _, _, bp = calc_stargazing_index(
            clean_weather(), moon_phase=None, aqi_pm25=100
        )
        raw, pts = bp_lookup(bp, "大气透明度")
        self.assertEqual(pts, 12)
        self.assertEqual(raw, "中度污染")

    def test_pm25_50_deducts_5(self):
        _, _, _, bp = calc_stargazing_index(
            clean_weather(), moon_phase=None, aqi_pm25=50
        )
        raw, pts = bp_lookup(bp, "大气透明度")
        self.assertEqual(pts, 5)
        self.assertEqual(raw, "轻度污染")

    def test_pm25_10_deducts_0(self):
        _, _, _, bp = calc_stargazing_index(
            clean_weather(), moon_phase=None, aqi_pm25=10
        )
        raw, pts = bp_lookup(bp, "大气透明度")
        self.assertEqual(pts, 0)
        self.assertEqual(raw, "优")

    def test_pm25_none_records_unfetched(self):
        _, _, _, bp = calc_stargazing_index(
            clean_weather(), moon_phase=None, aqi_pm25=None
        )
        raw, pts = bp_lookup(bp, "大气透明度")
        self.assertEqual(raw, "未获取")
        self.assertEqual(pts, 0)


class TestMoonCorrection(unittest.TestCase):
    """月相修正：月亮在地平线下（moon_altitude < 0）时月光不扣分。

    注：任务描述用例 a 给出 moon_phase={'phase':0.0,'name':'满月'}，
    但 phase=0.0 实为新月、按实现公式月光扣分恒为 0，无法体现 ">0" 的圆缺差异。
    为真正验证"地平线上按原圆缺扣分"的逻辑，此处改用满月 phase=0.5，
    使月亮在天上时扣 15、在地下时归零——这才是该逻辑的正确行为。
    """

    FULL_MOON = {"phase": 0.5, "name": "满月"}

    def test_moon_below_horizon_zeroed(self):
        _, _, _, bp = calc_stargazing_index(
            clean_weather(), moon_phase=self.FULL_MOON, moon_altitude=-10
        )
        raw, pts = bp_lookup(bp, "月相")
        self.assertEqual(pts, 0, "月亮在地平线下时月相扣分应归零")
        self.assertEqual(raw, "满月")

    def test_moon_above_horizon_full_penalty(self):
        _, _, _, bp = calc_stargazing_index(
            clean_weather(), moon_phase=self.FULL_MOON, moon_altitude=30
        )
        raw, pts = bp_lookup(bp, "月相")
        self.assertEqual(pts, 15, "月亮在地平线上(满月)应按圆缺扣 15")
        self.assertGreater(pts, 0)

    def test_moon_altitude_none_keeps_penalty(self):
        # 不传 moon_altitude -> 不触发归零，满月照常扣 15
        _, _, _, bp = calc_stargazing_index(
            clean_weather(), moon_phase=self.FULL_MOON, moon_altitude=None
        )
        _, pts = bp_lookup(bp, "月相")
        self.assertEqual(pts, 15)


class TestBackwardCompat(unittest.TestCase):
    """向后兼容：只传 (weather, moon_phase) 不传新参数。"""

    def test_old_call_no_new_params(self):
        score, desc, color, bp = calc_stargazing_index(
            clean_weather(), moon_phase={"phase": 0.0, "name": "新月"}
        )
        names = [b[0] for b in bp]
        # 不应出现太阳高度项（未传 sun_altitude）
        self.assertNotIn("太阳高度", names)
        # 大气透明度应标记为未获取
        raw, pts = bp_lookup(bp, "大气透明度")
        self.assertEqual(raw, "未获取")
        self.assertEqual(pts, 0)
        # 不抛异常，分数合理
        self.assertIsInstance(score, int)
        self.assertTrue(0 <= score <= 100, f"score 应在 0-100，实际 {score}")
        self.assertTrue(isinstance(desc, str) and color.startswith("#"))


class TestExistingFactorsIntact(unittest.TestCase):
    """现有 6 项因子不受新维度影响，breakpoints 名称集合仍包含它们。"""

    def test_six_core_factors_present(self):
        _, _, _, bp = calc_stargazing_index(
            clean_weather(), moon_phase={"phase": 0.5, "name": "满月"}
        )
        names = [b[0] for b in bp]
        for factor in ["云量", "能见度", "湿度", "月相", "风速", "光污染"]:
            self.assertIn(factor, names, f"现有因子 '{factor}' 不应缺失")

    def test_core_deductions_unchanged(self):
        # 中性天气下，除光污染外的核心项扣分应为 0，验证量化未被破坏
        _, _, _, bp = calc_stargazing_index(
            clean_weather(), moon_phase={"phase": 0.0, "name": "新月"}
        )
        for factor in ["云量", "能见度", "湿度", "风速"]:
            _, pts = bp_lookup(bp, factor)
            self.assertEqual(pts, 0, f"{factor} 在中性天气下应扣 0")


class TestGetAirPollutionNetwork(unittest.TestCase):
    """get_air_pollution 的网络解析路径：对 cached_get 打桩，不触网。"""

    def test_parse_success(self):
        fake = {
            "list": [{"components": {"pm2_5": 23.7, "pm10": 41.2}}],
        }
        with mock.patch("app.api.weather_api.cached_get",
                        return_value=fake), \
                mock.patch.dict(weather_api.config.api_keys,
                                {"openweather": "dummy"}):
            result = get_air_pollution()
        self.assertNotIn("error", result)
        self.assertAlmostEqual(result["pm2_5"], 23.7, places=4)
        self.assertAlmostEqual(result["pm10"], 41.2, places=4)

    def test_network_error_passthrough(self):
        with mock.patch("app.api.weather_api.cached_get",
                        return_value={"error": "timeout"}), \
                mock.patch.dict(weather_api.config.api_keys,
                                {"openweather": "dummy"}):
            result = get_air_pollution()
        self.assertEqual(result, {"error": "timeout"})

    def test_parse_error_on_bad_shape(self):
        # 缺少 list[0].components 结构 -> 解析失败返回 parse_error
        with mock.patch("app.api.weather_api.cached_get",
                        return_value={"list": []}), \
                mock.patch.dict(weather_api.config.api_keys,
                                {"openweather": "dummy"}):
            result = get_air_pollution()
        self.assertEqual(result.get("error"), "parse_error")


class TestCalcDewPoint(unittest.TestCase):
    """calc_dew_point 独立测试：Magnus-Tetens 反推露点。

    断言验证物理正确性（交叉对照独立气象学参考值 / 单调性 / 物理约束），
    而非镜像实现输出。
    """

    # --- 公式精度（交叉验证，不镜像实现） ---
    def test_formula_precision_known_samples(self):
        # 24.1℃ 参考：26.64℃/86%RH 的露点经验值约 24.1℃
        self.assertAlmostEqual(calc_dew_point(26.64, 86), 24.1, delta=0.2)
        # 23.9℃ 参考：30℃/70%RH（独立气象计算约 23.9℃）
        self.assertAlmostEqual(calc_dew_point(30, 70), 23.9, delta=0.2)
        # ~1.5℃ 参考：15℃/40%RH（独立气象计算约 1.4-1.5℃）
        self.assertAlmostEqual(calc_dew_point(15, 40), 1.5, delta=0.2)

    def test_saturation_boundary_dew_equals_temp(self):
        # 饱和边界：湿度 100% 时露点必须等于气温，这是公式正确性的关键判据
        self.assertAlmostEqual(calc_dew_point(20, 100), 20.0, delta=1e-9)

    def test_ten_c_fifty_percent_near_zero(self):
        # 主理人手算复核：10℃/50%RH -> alpha≈0.00297 -> Td≈0.04℃ -> 取整 0.0
        dp = calc_dew_point(10, 50)
        self.assertAlmostEqual(dp, 0.0, delta=0.05)

    # --- 单调性（属性测试，比逐点断言更能证明公式正确） ---
    def test_monotonic_in_humidity(self):
        # 固定温度，湿度递增 -> 露点必须单调递增
        prev = -1e9
        for rh in (20, 40, 60, 80, 100):
            dp = calc_dew_point(15, rh)
            self.assertIsNotNone(dp)
            self.assertGreater(dp, prev, f"湿度 {rh}% 时露点应大于前一档")
            prev = dp

    def test_monotonic_in_temperature(self):
        # 固定湿度，温度递增 -> 露点必须单调递增
        prev = -1e9
        for t in (0, 10, 20, 30):
            dp = calc_dew_point(t, 60)
            self.assertIsNotNone(dp)
            self.assertGreater(dp, prev, f"温度 {t}℃ 时露点应大于前一档")
            prev = dp

    def test_dew_point_never_exceeds_temp(self):
        # 物理约束：任意有效输入下露点必须 ≤ 气温
        for t in range(-10, 41, 5):
            for rh in (10, 30, 50, 70, 90, 100):
                dp = calc_dew_point(t, rh)
                self.assertIsNotNone(dp)
                self.assertLessEqual(dp, t + 1e-9,
                                     f"{t}℃/{rh}% 露点 {dp} 不应高于气温")

    # --- 健壮性：非法输入返回 None 且不抛异常 ---
    def test_robustness_invalid_inputs(self):
        cases = [
            (None, 80),
            (20, None),
            ("x", 50),
            (20, "y"),
        ]
        for t, rh in cases:
            with self.subTest(temp=t, humidity=rh):
                self.assertIsNone(calc_dew_point(t, rh))

    # --- 边界：湿度夹紧、负温 ---
    def test_humidity_zero_clamped(self):
        # 湿度 0 -> 夹紧到 1.0，不抛异常（本来会 math.log(0) 崩）
        dp = calc_dew_point(20, 0)
        self.assertIsNotNone(dp)
        self.assertEqual(dp, calc_dew_point(20, 1))

    def test_humidity_over_100_clamped(self):
        # 湿度 >100 -> 夹紧到 100，结果应等于 (20,100)
        self.assertEqual(calc_dew_point(20, 150), calc_dew_point(20, 100))
        self.assertAlmostEqual(calc_dew_point(20, 100), 20.0, delta=1e-9)

    def test_negative_temp_reasonable(self):
        # 负温返回合理负值且 ≤ -10（物理约束）
        dp = calc_dew_point(-10, 60)
        self.assertIsNotNone(dp)
        self.assertLessEqual(dp, -10)
        self.assertGreater(dp, -30)


class TestDewPointIntegration(unittest.TestCase):
    """端到端：真实 OWM current weather 结构（不含 dew_point）经三级 fallback 反推。

    不触网（不调 get_weather()），所有数据用构造的 dict。
    """

    @staticmethod
    def _real_weather(temp, humidity):
        # 模拟 OWM /data/2.5/weather 的 main 真实返回：含 temp/humidity，
        # 故意不含 dew_point（Current Weather API 本就不返回 dew_point）。
        return {
            "clouds": {"all": 10},
            "visibility": 10000,
            "main": {
                "temp": temp,
                "humidity": humidity,
                "pressure": 1015,
                "feels_like": temp - 1.0,
                "temp_min": temp - 1.0,
                "temp_max": temp + 1.0,
            },
            "wind": {"speed": 2},
        }

    def _expected_deduct(self, spread):
        if spread < 2:
            return 10
        if spread < 4:
            return 5
        return 0

    def test_real_weather_deduces_dew_spread(self):
        # (temp, humidity, 期望扣分档)
        cases = [
            (10.0, 90, 10),   # spread≈1.6℃ -> 扣 10
            (8.0, 80, 5),     # spread≈3.2℃ -> 扣 5
            (12.0, 60, 0),    # spread≈7.5℃ -> 扣 0
        ]
        for temp, humidity, expect_deduct in cases:
            with self.subTest(temp=temp, humidity=humidity):
                w = self._real_weather(temp, humidity)
                _, _, _, bp = calc_stargazing_index(w, moon_phase=None)
                raw, pts = bp_lookup(bp, "露点差")
                # 1) 不再是兜底 "--"
                self.assertNotEqual(raw, "--",
                                    "真实 OWM 返回应反推出真实露点差，而非 '--'")
                # 2) 值文本匹配 -?.d℃ 格式
                self.assertRegex(raw, r"^-?\d+\.\d℃$",
                                 f"露点差值文本格式异常: {raw!r}")
                # 3) 分数与 spread 落档一致（用已校验的 calc_dew_point 反推）
                dp = calc_dew_point(temp, humidity)
                self.assertIsNotNone(dp)
                expected_spread = round(temp - dp, 1)
                self.assertEqual(raw, f"{expected_spread:.1f}℃",
                                 "值文本应与 temp-dp 一致")
                self.assertEqual(pts, self._expected_deduct(expected_spread),
                                 "扣分数应与 spread 落档一致")


if __name__ == "__main__":
    unittest.main(verbosity=2)
