"""NASA APOD（每日一天文图）访问层，统一走 :mod:`app.api.client`。"""

from app.api.client import cached_get

DEMO_KEY = "DEMO_KEY"
APOD_URL = "https://api.nasa.gov/planetary/apod"
APOD_TTL = 3600  # 一天文图每小时最多刷新一次


_ERR_MESSAGES = {
    "timeout": "连接超时，请检查网络",
    "connection_error": "无法连接 NASA 服务，请检查网络",
    "ssl_error": "SSL 连接失败（请检查网络/VPN）",
    "invalid_key": "API 密钥无效 (401)，请在设置中检查并重新填写",
    "invalid_json": "服务返回了无法解析的内容",
    "unknown": "请求失败，请稍后重试",
}


def test_key(api_key: str):
    """验证 NASA 密钥是否可用。

    只有**确实拿到合法 APOD 响应**时才判定成功；任何错误码（含未来新增的
    未知错误码）与空响应都判定失败，避免网络故障时误报「密钥有效」。
    """
    key = api_key or DEMO_KEY
    result = cached_get(
        APOD_URL,
        {"api_key": key, "count": 1},
        timeout=15, ttl=0,
    )
    if result is None:
        return False, "无法连接 NASA 服务，请检查网络"
    if isinstance(result, dict):
        err = result.get("error")
        if err:
            if err == "http_error":
                return False, f"服务返回错误 ({result.get('code', '?')})"
            return False, _ERR_MESSAGES.get(err, f"请求失败（{err}）")
        # 单条 APOD 对象
        if result.get("url") or result.get("title"):
            return True, None
        return False, "服务响应异常，请稍后重试"
    if isinstance(result, list):
        # count=1 时返回列表
        if result and isinstance(result[0], dict):
            return True, None
        return False, "服务响应为空，请稍后重试"
    return False, "服务响应异常，请稍后重试"


def get_apod(api_key=None, date=None):
    key = api_key or DEMO_KEY
    params = {"api_key": key}
    if date:
        params["date"] = date
    return cached_get(APOD_URL, params, timeout=15, ttl=APOD_TTL)
