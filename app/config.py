import json
import os
import tempfile
import threading
from pathlib import Path

CONFIG_DIR = Path.home() / ".startrail"
CONFIG_FILE = CONFIG_DIR / "config.json"

class Config:
    def __init__(self):
        self.mode: str = "beginner"
        self.latitude: float = 39.9042
        self.longitude: float = 116.4074
        self.city_name: str = "北京"
        self.api_keys: dict = {"nasa": "", "openweather": ""}
        self.light_pollution: str = "城市"
        self.pro_settings: dict = {
            "show_ra_dec_grid": True,
            "show_dso": True,
            "show_iss_track": True,
            "auto_refresh": False,
            "units": "metric",
            "gl_renderer": True,
            "dso_max_mag": 99,
            "dso_min_alt": 30,
        }
        # 读写都加锁：HUD/侧栏拖拽/set_view 切换会并发触发 save()，无锁时
        # write_text 截断+写入两步之间被另一线程插入，文件会被截成半 JSON 损坏。
        self._lock = threading.RLock()
        self._load()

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
        except (TypeError, ValueError):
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
        """把 pro_settings 里的数值项夹到合法区间，布尔项强转 bool。"""
        ps = self.pro_settings
        for key in ("show_ra_dec_grid", "show_dso", "show_iss_track",
                    "auto_refresh", "gl_renderer"):
            if key in ps:
                ps[key] = bool(ps[key])
        ps["units"] = self._as_str(ps.get("units"), "metric", {"metric", "imperial"})
        ps["dso_max_mag"] = self._as_float(ps.get("dso_max_mag"), 99, -30, 99)
        ps["dso_min_alt"] = self._as_float(ps.get("dso_min_alt"), 30, 0, 90)
        if "sidebar_width" in ps:
            ps["sidebar_width"] = int(self._as_float(ps.get("sidebar_width"), 240, 160, 480))

    def _load(self):
        self._ensure_dirs()
        if not CONFIG_FILE.exists():
            return
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError, ValueError):
            return
        if not isinstance(data, dict):
            return
        try:
            for k, v in data.items():
                if not hasattr(self, k) or k.startswith("_"):
                    continue
                # dict 字段（api_keys / pro_settings）做类型校验 + 合并默认值，
                # 防止损坏的配置把 dict 写成字符串/数字，导致后续 .get() 抛 AttributeError 崩溃
                if k in ("api_keys", "pro_settings"):
                    if not isinstance(v, dict):
                        continue
                    getattr(self, k).update(v)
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
                setattr(self, k, v)
        except (KeyError, TypeError, ValueError):
            pass

        # api_keys 的值必须都是字符串，否则拼进 URL 会抛异常
        self.api_keys = {
            str(k): (v.strip() if isinstance(v, str) else "")
            for k, v in self.api_keys.items()
        }
        self._sanitize_pro_settings()

    def save(self):
        # 原子写：先写到同目录临时文件再 os.replace，避免写一半崩溃留下损坏配置
        # （PyInstaller onedir 在写入中突然退出时曾导致 config.json 变 0 字节）。
        with self._lock:
            self._ensure_dirs()
            data = {
                "mode": self.mode,
                "latitude": self.latitude,
                "longitude": self.longitude,
                "city_name": self.city_name,
                "api_keys": self.api_keys,
                "light_pollution": self.light_pollution,
                "pro_settings": self.pro_settings,
            }
            text = json.dumps(data, ensure_ascii=False, indent=2)
            fd, tmp_path = tempfile.mkstemp(
                prefix="config.", suffix=".tmp", dir=str(CONFIG_DIR)
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(text)
                    f.flush()
                    try:
                        os.fsync(f.fileno())
                    except OSError:
                        pass
                # 配置里含明文 API 密钥，尽量收紧为仅属主可读写
                try:
                    os.chmod(tmp_path, 0o600)
                except OSError:
                    pass
                os.replace(tmp_path, CONFIG_FILE)
            except Exception:
                # 失败时清理临时文件，不留垃圾
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
                raise

    @property
    def is_pro(self) -> bool:
        return self.mode == "professional"

config = Config()
