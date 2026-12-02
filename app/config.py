import json
import os
import tempfile
import threading
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path

CONFIG_DIR = Path.home() / ".startrail"
CONFIG_FILE = CONFIG_DIR / "config.json"

@contextmanager
def _save_lock():
    # os.replace swaps the config inode. Lock a stable sibling across processes.
    with CONFIG_FILE.with_suffix(".lock").open("a+b") as lock:
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


class Config:
    def __init__(self):
        self.mode: str = "beginner"
        self.latitude: float = 39.9042
        self.longitude: float = 116.4074
        self.city_name: str = "北京"
        # 观测点固定 UTC 偏移（分钟）；默认城市北京为 UTC+8。
        self.utc_offset_minutes = 480
        self.device_index: int = 0
        self.api_keys: dict = {"nasa": "", "openweather": ""}
        self.light_pollution: str = "城市"
        self.pro_settings: dict = {
            "show_ra_dec_grid": True,
            "show_dso": True,
            "show_iss_track": True,
            "auto_refresh": False,
            "night_vision": False,
            "units": "metric",
            "gl_renderer": True,
            "sky_projection": "dome",
            "sky_projection_version": 2,
            "dso_max_mag": 99,
            "dso_min_alt": 30,
        }
        # 读写都加锁：HUD/侧栏拖拽/set_view 切换会并发触发 save()，无锁时
        # write_text 截断+写入两步之间被另一线程插入，文件会被截成半 JSON 损坏。
        self._lock = threading.RLock()
        self._loaded = self._load()
        self._last_saved = self._snapshot()

    def _ensure_dirs(self):
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _as_float(value, default: float, lo: float, hi: float) -> float:
        """把任意 JSON 值安全转成受限浮点数。

        损坏 / 被手改的配置里 ``latitude`` 可能是 ``"39.9"``、``None`` 甚至
        ``{}``；不强转就会一路传到 skyfield / 三角函数里抛 TypeError，
        表现为「打开就白屏」这种难以定位的故障。
        """
        try:
            if isinstance(value, bool):
                return default
            f = float(value)
        except (TypeError, ValueError, OverflowError):
            return default
        if f != f or f in (float("inf"), float("-inf")):  # NaN / Inf
            return default
        return min(hi, max(lo, f))

    @staticmethod
    def _as_str(value, default: str, allowed=None) -> str:
        if not isinstance(value, str):
            return default
        v = value.strip()
        if not v:
            return default
        if allowed is not None and v not in allowed:
            return default
        return v[:120]

    def _sanitize_pro_settings(self):
        ps = self.pro_settings
        boolean_defaults = {"show_ra_dec_grid": True, "show_dso": True, "show_iss_track": True,
                            "auto_refresh": False, "gl_renderer": True, "pointing_enabled": False,
                            "night_vision": False}
        for key, default in boolean_defaults.items():
            if key in ps:
                raw = ps[key]
                if isinstance(raw, bool):
                    continue
                token = str(raw).strip().lower()
                ps[key] = {"false": False, "true": True, "0": False, "1": True}.get(token, default)
        ps["units"] = self._as_str(ps.get("units"), "metric", {"metric", "imperial"})
        ps["sky_projection"] = self._as_str(
            ps.get("sky_projection"), "dome",
            {"dome", "zenith", "stereo", "equidistant", "ortho", "pano"})
        ps["dso_max_mag"] = self._as_float(ps.get("dso_max_mag"), 99, 1, 99)
        for key in ("sat_max_mag", "minor_max_mag"):
            if key in ps:
                ps[key] = self._as_float(ps[key], 99, -30, 99)
        ps["dso_min_alt"] = self._as_float(ps.get("dso_min_alt"), 30, 0, 90)
        if "sidebar_width" in ps:
            ps["sidebar_width"] = int(self._as_float(ps.get("sidebar_width"), 240, 180, 450))

    def _load(self):
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError, ValueError):
            return
        if not isinstance(data, dict):
            return
        for k, v in data.items():
            if k.startswith("_") or k not in vars(self):
                continue
            # dict 字段（api_keys / pro_settings）做类型校验 + 合并默认值，
            # 防止损坏的配置把 dict 写成字符串/数字，导致后续 .get() 抛 AttributeError 崩溃
            if k in ("api_keys", "pro_settings"):
                if not isinstance(v, dict):
                    continue
                getattr(self, k).update(v)
                if k == "pro_settings" and v.get("sky_projection_version") != 2:
                    if v.get("sky_projection") in ("pano", "zenith"):
                        self.pro_settings["sky_projection"] = "dome"
                    self.pro_settings["sky_projection_version"] = 2
                continue
            if k == "mode":
                # 归一化模式枚举（兼容旧配置 "standard" 等非法值）
                v = "professional" if v == "professional" else "beginner"
            elif k == "latitude":
                v = self._as_float(v, 39.9042, -90.0, 90.0)
            elif k == "longitude":
                v = self._as_float(v, 116.4074, -180.0, 180.0)
            elif k == "city_name":
                v = self._as_str(v, "北京")
            elif k == "light_pollution":
                v = self._as_str(v, "城市")
            elif k == "utc_offset_minutes":
                if v is None or v == "" or isinstance(v, bool):
                    v = None
                else:
                    try:
                        v = int(round(float(v)))
                    except (TypeError, ValueError, OverflowError):
                        v = None
                    if v is not None and not (-840 <= v <= 840):
                        v = None
            elif k == "device_index":
                try:
                    v = max(0, min(4, int(v)))
                except (TypeError, ValueError, OverflowError):
                    v = 0
            setattr(self, k, v)

        # api_keys 的值必须都是字符串，否则拼进 URL 会抛异常
        self.api_keys = {
            str(k): (v.strip() if isinstance(v, str) else "")
            for k, v in self.api_keys.items()
        }
        self._sanitize_pro_settings()
        return True

    def _snapshot(self):
        keys = ("mode", "latitude", "longitude", "city_name", "utc_offset_minutes",
                "device_index", "api_keys", "light_pollution", "pro_settings")
        return {key: deepcopy(getattr(self, key)) for key in keys}

    def _merged_settings(self, current):
        latest = Config()
        if not latest._loaded:
            return current
        output = latest._last_saved
        for key, value in current.items():
            before = self._last_saved[key]
            if isinstance(value, dict):
                for name in before.keys() - value.keys():
                    output[key].pop(name, None)
                output[key].update({name: val for name, val in value.items()
                                    if name not in before or val != before[name]})
            elif value != before:
                output[key] = value
        site_fields = ("city_name", "latitude", "longitude")
        if any(current[key] != self._last_saved[key] for key in site_fields):
            for key in (*site_fields, "utc_offset_minutes"):
                output[key] = current[key]
            metadata = current["pro_settings"].get("observation_location")
            if metadata is None:
                output["pro_settings"].pop("observation_location", None)
            else:
                output["pro_settings"]["observation_location"] = metadata
        return output

    def save(self):
        # 原子写：先写到同目录临时文件再 os.replace，避免写一半崩溃留下损坏配置
        # （PyInstaller onedir 在写入中突然退出时曾导致 config.json 变 0 字节）。
        with self._lock:
            self._ensure_dirs()
            current = self._snapshot()
            with _save_lock():
                self._write(self._merged_settings(current))
            self._last_saved = current

    @staticmethod
    def _write(data):
        text = json.dumps(data, ensure_ascii=False, indent=2)
        fd, tmp_path = tempfile.mkstemp(prefix="config.", suffix=".tmp", dir=str(CONFIG_DIR))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
                f.flush()
                try:
                    os.fsync(f.fileno())
                except OSError:
                    pass
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
            os.replace(tmp_path, CONFIG_FILE)
        finally:
            Path(tmp_path).unlink(missing_ok=True)

    @property
    def is_pro(self) -> bool:
        return self.mode == "professional"

config = Config()
