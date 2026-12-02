"""统一的 HTTP 客户端层。

星迹所有对外 API 调用都经过这里，集中解决三类问题：

1. **性能**：全局复用一个 ``requests.Session``（带连接池与重试），避免每次
   请求都重建 TCP/TLS 握手；对可缓存的响应按 TTL 做内存缓存，显著降低重复
   查询的延迟。
2. **健壮性**：统一的超时、指数退避重试、规范化的错误结构
   (``{"error": "timeout" | "connection_error" | ...}``)，以及网络延迟上报，
   任何单点故障都不会让 UI 卡死。
3. **VPN / 本地运行安全**：默认全程 HTTPS；仅对**不含密钥**的公开端点
   （ip-api、Celestrak、OpenSky、airplanes.live）在 SSL 失败时回退到 HTTP，
   而携带密钥的端点（OpenWeatherMap、NASA）绝不降级为明文，避免密钥泄露。

设计原则：本模块不依赖任何 GUI/业务配置，可独立 import；延迟上报通过
惰性导入 ``system_monitor`` 实现，即使 psutil 缺失也不会影响网络调用。
"""

from __future__ import annotations

import atexit
import collections
import os
import sys
import time
import threading
from typing import Any, Dict, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from app import __version__
from app.core.shutdown import is_shutting_down, wait_for_shutdown


# --------------------------------------------------------------------------- #
# 共享 Session（连接池 + 重试）
# --------------------------------------------------------------------------- #

_SESSION: Optional[requests.Session] = None
_SESSION_LOCK = threading.Lock()

# 维基百科等「失败应立即放弃」的查询专用、无重试 Session（见 get_wiki_session）。
_WIKI_SESSION: Optional[requests.Session] = None

_USER_AGENT = f"StarTrail/{__version__} (+https://github.com/HazardSun/StarTrail)"


class _ShutdownRetry(Retry):
    """Wake backoff (including Retry-After) when the window closes."""

    def sleep(self, response=None):
        delay = self.get_retry_after(response) if self.respect_retry_after_header and response else 0
        if wait_for_shutdown(delay or self.get_backoff_time()):
            raise requests.RequestException("Application shutting down")


class _ShutdownAdapter(HTTPAdapter):
    def send(self, request, **kwargs):
        if is_shutting_down():
            raise requests.RequestException("Application shutting down")
        return super().send(request, **kwargs)


def get_session() -> requests.Session:
    """返回进程内复用的 Session；线程安全且仅创建一次。"""
    global _SESSION
    if _SESSION is None:
        with _SESSION_LOCK:
            if _SESSION is None:
                s = requests.Session()
                retry = _ShutdownRetry(
                    total=2,
                    backoff_factor=0.5,
                    status_forcelist=[500, 502, 503, 504],
                    allowed_methods=["GET"],
                    raise_on_status=False,
                )
                adapter = _ShutdownAdapter(
                    max_retries=retry,
                    pool_connections=4,
                    pool_maxsize=10,
                )
                s.mount("https://", adapter)
                s.mount("http://", adapter)
                s.headers.update({"User-Agent": _USER_AGENT, "Accept": "application/json"})
                # 由我们显式接管代理（而非依赖 trust_env 自动读取），
                # 这样可在代理失效时自动回退直连，避免「系统里有个死代理 → 所有请求全挂」。
                s.trust_env = False
                _apply_proxy(s)
                _SESSION = s
    return _SESSION


def close_session() -> None:
    """关闭底层连接池（退出时调用，释放 socket / ssl 资源）。"""
    global _SESSION, _WIKI_SESSION, _DIRECT_SESSION
    with _SESSION_LOCK:
        for session in (_SESSION, _WIKI_SESSION, _DIRECT_SESSION):
            if session is not None:
                try:
                    session.close()
                except Exception:
                    pass
        _SESSION = _WIKI_SESSION = _DIRECT_SESSION = None


atexit.register(close_session)


# --------------------------------------------------------------------------- #
# 代理检测（一次性）+ 直连兜底 Session
# --------------------------------------------------------------------------- #

_PROXY: Optional[Dict[str, str]] = None
_PROXY_LOCK = threading.Lock()

# 代理失效时的「直连」Session（不挂任何代理，trust_env 也关掉，确保纯粹直连）
_DIRECT_SESSION: Optional[requests.Session] = None


class _HttpError(Exception):
    """把非 200 状态码包装成可区分的异常，便于 cached_get 统一兜底。"""

    def __init__(self, kind: str, code: int = 0):
        super().__init__(kind)
        self.kind = kind
        self.code = code


def _detect_proxy() -> Dict[str, str]:
    """检测一次系统代理（结果缓存）；同时写诊断日志。"""
    global _PROXY
    if _PROXY is None:
        with _PROXY_LOCK:
            if _PROXY is None:
                _PROXY = _load_system_proxies()
                _diag_log(f"DETECTED_PROXY protocols={sorted(_PROXY)}")
    return _PROXY or {}


def _apply_proxy(s: requests.Session) -> None:
    """把检测到的系统代理挂到 session（无则不动）。"""
    p = _detect_proxy()
    if p:
        s.proxies.update(p)


def get_direct_session() -> requests.Session:
    """无代理的纯直连 Session；仅当带代理的请求失败、需要回退时使用。"""
    global _DIRECT_SESSION
    if _DIRECT_SESSION is None:
        with _SESSION_LOCK:
            if _DIRECT_SESSION is None:
                s = requests.Session()
                retry = _ShutdownRetry(
                    total=2,
                    backoff_factor=0.5,
                    status_forcelist=[500, 502, 503, 504],
                    allowed_methods=["GET"],
                    raise_on_status=False,
                )
                adapter = _ShutdownAdapter(max_retries=retry, pool_connections=4, pool_maxsize=10)
                s.mount("https://", adapter)
                s.mount("http://", adapter)
                s.headers.update({"User-Agent": _USER_AGENT, "Accept": "application/json"})
                s.trust_env = False
                _DIRECT_SESSION = s
    return _DIRECT_SESSION


# --------------------------------------------------------------------------- #
# 响应缓存（按 URL+params 的 TTL 内存缓存，LRU 防止长跑会话内存增长）
# --------------------------------------------------------------------------- #

_CACHE_MAX = 256
_CACHE = collections.OrderedDict()
_CACHE_LOCK = threading.Lock()


def _cache_key(url, params, headers):
    # 百科查询可包含 & 或 =；按 HTTP 查询编码后再比较。
    query = urlencode(sorted((params or {}).items()), doseq=True)
    request_headers = tuple(sorted((k.lower(), v) for k, v in (headers or {}).items()))
    return url, query, request_headers


def clear_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


# --------------------------------------------------------------------------- #
# 延迟上报（惰性导入，避免强依赖 psutil）
# --------------------------------------------------------------------------- #

def _report_latency(ms: float) -> None:
    try:
        from app.api.system_monitor import record_api_latency
        record_api_latency(ms)
    except Exception:
        pass


# 允许在 TLS 失败时回退到明文 HTTP 的公开端点（白名单，默认拒绝）。
# 采用白名单而非黑名单：新增任何端点时默认**不**降级，避免遗漏黑名单条目
# 导致携带密钥的请求被明文重发。
_PLAIN_HTTP_ALLOWLIST = (
    "ip-api.com",
    "celestrak.org",
    "celestrak.com",
    "opensky-network.org",
    "airplanes.live",
)

# 一旦请求参数/头里出现这些字段，无论 URL 是否在白名单内都禁止明文重发。
_SECRET_PARAM_KEYS = frozenset({
    "api_key", "apikey", "appid", "app_id", "key", "token", "access_token",
    "auth", "authorization", "secret", "client_secret", "password", "passwd",
    "x_api_key", "proxy_authorization", "cookie",
})


def _contains_secret(
    params: Optional[Dict[str, Any]],
    headers: Optional[Dict[str, str]],
) -> bool:
    """判断请求是否携带疑似凭据（键名匹配即视为敏感）。"""
    for mapping in (params, headers):
        if not mapping:
            continue
        try:
            for k in mapping.keys():
                if str(k).strip().lower().replace("-", "_") in _SECRET_PARAM_KEYS:
                    return True
        except Exception:
            # 键不可迭代 / 类型异常时按最保守处理：视为含密钥
            return True
    return False


def _may_fallback_http(
    url: str,
    params: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
) -> bool:
    """仅当 URL 命中公开端点白名单且请求不含凭据时，才允许明文回退。"""
    if not isinstance(url, str) or not url.lower().startswith("https://"):
        return False
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        if parts.username is not None or _contains_secret(dict(parse_qsl(parts.query)), None):
            return False
    except ValueError:
        return False
    if not any(host == d or host.endswith("." + d) for d in _PLAIN_HTTP_ALLOWLIST):
        return False
    return not _contains_secret(params, headers)


# --------------------------------------------------------------------------- #
# 核心 GET
# --------------------------------------------------------------------------- #

def _ensure_proxy_scheme(value: str, default_scheme: str) -> str:
    """给代理地址补齐 scheme；无 scheme 时按 default_scheme 补齐。"""
    value = (value or "").strip().rstrip("/")
    if not value:
        return ""
    if value.startswith("socks://"):
        return "socks5h://" + value[len("socks://"):]
    if value.startswith(("http://", "https://", "socks5://", "socks5h://", "socks4://", "socks4a://")):
        return value
    return f"{default_scheme}://{value}"


def _merge_proxy_string(proxies: Dict[str, str], server: str) -> None:
    """解析 Windows ``ProxyServer`` 字符串（支持 ``http=..;https=..;socks=..`` 与裸地址）。"""
    server = (server or "").strip()
    if not server:
        return
    if "=" in server:
        socks_url = ""
        for part in server.split(";"):
            if "=" not in part:
                continue
            scheme, addr = part.split("=", 1)
            scheme = scheme.strip().lower()
            if scheme in ("http", "https"):
                url = _ensure_proxy_scheme(addr, "http")
                if url:
                    proxies[scheme] = url
            elif scheme.startswith("socks"):
                url = _ensure_proxy_scheme(addr, "socks5h")
                if url:
                    socks_url = url
        if socks_url:
            proxies.setdefault("http", socks_url)
            proxies.setdefault("https", socks_url)
    else:
        url = _ensure_proxy_scheme(server, "http")
        if url:
            proxies["http"] = url
            proxies["https"] = url


def _load_system_proxies() -> Dict[str, str]:
    """返回系统代理（http/https），供维基等被墙站点走代理访问。

    浏览器能访问维基百科，是因为浏览器会读 **Windows 系统代理**；而 Python 的
    ``requests`` 默认只认环境变量 ``HTTP(S)_PROXY``，**不**读系统代理注册表。
    因此当用户靠系统代理（Clash 全局 / 局域网代理）能访问维基时，原生面板用
    requests 直连会被墙、拿不到资料。这里补齐系统代理：

    1. 优先用标准库 ``urllib.request.getproxies()``——它权威地同时解析 Windows 注册表
       与环境变量，正确处理 ``http=..;https=..``、裸地址、SOCKS 等各种格式；
    2. 若仍为空，再补读 HKLM 注册表（部分工具写在这里）；
    3. 若仍为空，探测本机常见代理端口（Clash/mihomo/v2rayN 等监听但未写入系统代理时）。
    """
    proxies: Dict[str, str] = {}

    # 1) 标准库权威解析（Windows 注册表 + 环境变量）
    try:
        import urllib.request
        socks_url = ""
        for k, v in urllib.request.getproxies().items():
            if not v:
                continue
            if k in ("http", "https"):
                url = _ensure_proxy_scheme(v, "http")
                if url:
                    proxies[k] = url
            elif k.startswith("socks"):
                url = _ensure_proxy_scheme(v, "socks5h")
                if url:
                    socks_url = url
        if socks_url:
            proxies.setdefault("http", socks_url)
            proxies.setdefault("https", socks_url)
    except Exception:
        pass

    # 2) 补读 HKLM（部分工具把系统代理写在这里）
    if not proxies and sys.platform.startswith("win"):
        try:
            import winreg
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
            ) as key:
                enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
                if enabled:
                    server, _ = winreg.QueryValueEx(key, "ProxyServer")
                    _merge_proxy_string(proxies, server)
        except Exception:
            pass

    # 3) 规范化：http/https 对称
    if "http" in proxies and "https" not in proxies:
        proxies["https"] = proxies["http"]
    if "https" in proxies and "http" not in proxies:
        proxies["http"] = proxies["https"]

    if proxies:
        return proxies

    # 4) 兜底：探测本机常见代理端口（仅当无任何系统代理配置时）
    if sys.platform.startswith("win"):
        try:
            import socket
            for port, scheme in (
                (7890, "http"), (7892, "http"), (7893, "http"),
                (10809, "http"), (1087, "http"),
                (7891, "socks5h"), (10808, "socks5h"), (1080, "socks5h"),
            ):
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                        url = f"{scheme}://127.0.0.1:{port}"
                        return {"http": url, "https": url}
                except Exception:
                    continue
        except Exception:
            pass
    return proxies


def _diag_log(msg: str) -> None:
    """仅在 STARTRAIL_DIAG 环境下记录诊断信息，便于排查面板网络问题。"""
    if not os.environ.get("STARTRAIL_DIAG"):
        return
    try:
        import os as _os
        d = _os.path.join(_os.environ.get("LOCALAPPDATA", "/tmp"), "StarTrail")
        _os.makedirs(d, exist_ok=True)
        with open(_os.path.join(d, "panel_diag.log"), "a", encoding="utf-8") as f:
            f.write(msg + "\n")
    except Exception:
        pass


def get_wiki_session() -> requests.Session:
    """无重试 Session，专供维基百科等「失败应立即放弃」的对外查询。

    维基在中国大陆等网络环境下经常被屏蔽：连接会被静默丢弃（非 RST），
    ``requests`` 的默认重试会把一次 12s 超时放大成 3 次（Retry(total=2)），
    单个天体的多条候选词 + 兜底搜索叠加后，面板会卡在「正在获取资料…」
    好几分钟毫无响应。维基查询本身无状态、可安全不重试，故单独建一个
    ``Retry(total=0)`` 的 Session，让网络不可达时一次超时即返回错误，
    调用方据此快速回退到本地观测数据。
    """
    global _WIKI_SESSION
    if _WIKI_SESSION is None:
        with _SESSION_LOCK:
            if _WIKI_SESSION is None:
                s = requests.Session()
                adapter = _ShutdownAdapter(
                    max_retries=Retry(total=0),
                    pool_connections=2,
                    pool_maxsize=4,
                )
                s.mount("https://", adapter)
                s.mount("http://", adapter)
                s.headers.update({"User-Agent": _USER_AGENT, "Accept": "application/json"})
                # 由我们显式接管代理（不依赖 trust_env），便于代理失效时回退直连
                s.trust_env = False
                _apply_proxy(s)
                _diag_log(f"WIKI_SESSION protocols={sorted(s.proxies)}")
                _WIKI_SESSION = s
    return _WIKI_SESSION


def _do_get(sess: requests.Session, url: str, params, timeout: int, headers) -> Any:
    """真正发一次 GET 并解析；非 200 / 解析失败都返回带 ``error`` 的 dict。"""
    resp = sess.get(url, params=params, timeout=timeout, headers=headers)
    if resp.status_code == 200:
        try:
            return resp.json()
        except ValueError:
            return {"error": "invalid_json"}
    if resp.status_code == 401:
        return {"error": "invalid_key", "code": 401}
    return {"error": "http_error", "code": resp.status_code}


def _timed_get(sess: requests.Session, url: str, params, timeout: int, headers) -> Any:
    """``_do_get`` + 成功请求的延迟统计。

    旧实现只在异常分支调用 ``_report_latency(-1)``，成功 GET 从不记录，
    HUD 的 LATENCY 因此要么是 ---、要么只剩失败样本（显示 timeout）。
    """
    t0 = time.perf_counter()
    data = _do_get(sess, url, params, timeout, headers)
    _report_latency((time.perf_counter() - t0) * 1000.0)
    return data


def _has_proxies(sess) -> bool:
    sess_proxies = getattr(sess, "proxies", None)
    return isinstance(sess_proxies, dict) and bool(sess_proxies)


def get_with_fallback(url: str, *, session: Optional[requests.Session] = None, **kwargs):
    """Issue GET with automatic direct fallback if a configured proxy fails."""
    sess = session or get_session()
    try:
        return sess.get(url, **kwargs)
    except (requests.exceptions.RequestException, ValueError):
        if not _has_proxies(sess):
            raise
        return get_direct_session().get(url, **kwargs)


def _fallback_direct(url: str, params, timeout: int, headers, had_proxy: bool) -> Dict:
    """代理失效时回退一次纯直连。本来就没代理则直接报原错误。"""
    if not had_proxy:
        _report_latency(-1)
        return {"error": "connection_error"}
    _diag_log("PROXY_FAIL fallback_direct")
    try:
        return _timed_get(get_direct_session(), url, params, timeout, headers)
    except requests.exceptions.SSLError:
        if _may_fallback_http(url, params, headers):
            try:
                return _timed_get(get_direct_session(), url.replace("https://", "http://"),
                                  params, timeout, headers)
            except Exception:
                _report_latency(-1)
                return {"error": "ssl_error"}
        _report_latency(-1)
        return {"error": "ssl_error"}
    except requests.exceptions.Timeout:
        _report_latency(-1)
        return {"error": "timeout"}
    except requests.exceptions.ConnectionError:
        _report_latency(-1)
        return {"error": "connection_error"}
    except Exception:
        _report_latency(-1)
        return {"error": "unknown"}


def _request_get(url, params, timeout, headers, session) -> Any:
    """发 GET，统一处理：SSL→HTTP 回退（白名单）、连接/超时→直连回退（带代理时）。

    返回解析后的数据 dict，或带 ``error`` 的错误 dict。
    """
    sess = session or get_session()
    sess_proxies = getattr(sess, "proxies", None)
    had_proxy = isinstance(sess_proxies, dict) and bool(sess_proxies)
    try:
        return _timed_get(sess, url, params, timeout, headers)
    except requests.exceptions.SSLError:
        if not _may_fallback_http(url, params, headers):
            _report_latency(-1)
            return {"error": "ssl_error"}
        try:
            return _timed_get(sess, url.replace("https://", "http://"),
                              params, timeout, headers)
        except requests.exceptions.SSLError:
            _report_latency(-1)
            return {"error": "ssl_error"}
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError):
            return _fallback_direct(url, params, timeout, headers, had_proxy)
        except ValueError:
            if had_proxy:
                return _fallback_direct(url, params, timeout, headers, had_proxy)
            _report_latency(-1)
            return {"error": "unknown"}
        except Exception:
            _report_latency(-1)
            return {"error": "unknown"}
    except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as e:
        if "wikipedia.org" in url and isinstance(sess_proxies, dict):
            _diag_log(f"WIKI_CONN_FAIL protocols={sorted(sess_proxies)}")
        if isinstance(e, requests.exceptions.Timeout):
            if had_proxy:
                return _fallback_direct(url, params, timeout, headers, had_proxy)
            _report_latency(-1)
            return {"error": "timeout"}
        return _fallback_direct(url, params, timeout, headers, had_proxy)
    except ValueError:
        if had_proxy:
            return _fallback_direct(url, params, timeout, headers, had_proxy)
        _report_latency(-1)
        return {"error": "unknown"}
    except Exception:
        _report_latency(-1)
        return {"error": "unknown"}


def cached_get(
    url: str,
    params: Optional[Dict[str, Any]] = None,
    timeout: int = 15,
    ttl: int = 300,
    headers: Optional[Dict[str, str]] = None,
    use_cache: bool = True,
    session: Optional[requests.Session] = None,
) -> Any:
    """发起 GET 请求，返回解析后的 JSON，或在失败时返回错误字典。

    成功结构示例::

        {"coord": ..., "weather": [...]}

    错误结构示例::

        {"error": "timeout"} / {"error": "http_error", "code": 503}
        {"error": "connection_error"} / {"error": "ssl_error"} / {"error": "unknown"}

    ``ttl`` 为缓存有效期（秒）；``use_cache=False`` 强制实时请求。

    内部已具备容错：**检测到系统代理但代理失效（如 VPN 关闭后残留的死代理）
    时，会自动回退一次纯直连**，避免「系统里有个死代理 → 所有请求全挂」。
    """
    if use_cache and ttl > 0:
        key = _cache_key(url, params, headers)
        with _CACHE_LOCK:
            hit = _CACHE.get(key)
            if hit is not None and (time.monotonic() - hit[1]) < ttl:
                _CACHE.move_to_end(key)
                return hit[0]

    data = _request_get(url, params, timeout, headers, session)
    # 错误字典直接返回，不缓存
    if isinstance(data, dict) and "error" in data:
        return data
    if use_cache and ttl > 0:
        with _CACHE_LOCK:
            _CACHE[key] = (data, time.monotonic())
            _CACHE.move_to_end(key)
            while len(_CACHE) > _CACHE_MAX:
                _CACHE.popitem(last=False)
    return data


def _parse_json_response(resp):
    if resp.status_code == 200:
        try:
            return resp.json()
        except ValueError:
            return {"error": "invalid_json"}
    if resp.status_code == 401:
        return {"error": "invalid_key", "code": 401}
    return {"error": "http_error", "code": resp.status_code}


def post_json(
    url: str,
    json_body: Optional[Dict[str, Any]] = None,
    timeout: int = 15,
    headers: Optional[Dict[str, str]] = None,
) -> Any:
    """发起 JSON POST（少数 API 需要），同样返回 JSON 或错误字典。

    带代理失效→直连回退。
    """
    sess = get_session()
    had_proxy = _has_proxies(sess)
    t0 = time.perf_counter()
    try:
        resp = sess.post(url, json=json_body, timeout=timeout, headers=headers)
        _report_latency((time.perf_counter() - t0) * 1000.0)
        return _parse_json_response(resp)
    except (requests.exceptions.Timeout, requests.exceptions.ConnectionError, ValueError) as exc:
        if isinstance(exc, ValueError) and not had_proxy:
            _report_latency(-1)
            return {"error": "unknown"}
        if had_proxy:
            t1 = time.perf_counter()
            try:
                resp = get_direct_session().post(url, json=json_body, timeout=timeout, headers=headers)
                _report_latency((time.perf_counter() - t1) * 1000.0)
                return _parse_json_response(resp)
            except requests.exceptions.Timeout:
                _report_latency(-1)
                return {"error": "timeout"}
            except requests.exceptions.ConnectionError:
                _report_latency(-1)
                return {"error": "connection_error"}
            except Exception:
                _report_latency(-1)
                return {"error": "unknown"}
        _report_latency(-1)
        if isinstance(exc, requests.exceptions.Timeout):
            return {"error": "timeout"}
        return {"error": "connection_error"}
    except Exception:
        _report_latency(-1)
        return {"error": "unknown"}


# --------------------------------------------------------------------------- #
# 网络自诊（用户排障用）
# --------------------------------------------------------------------------- #

def _diag_marker_exists() -> bool:
    """标记文件判断：exe / 脚本所在目录下存在 ``_diag_.txt`` 即开启自诊。"""
    try:
        if os.environ.get("STARTRAIL_DIAG"):
            return True
        here = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else os.getcwd()
        for name in ("_diag_.txt", "_DIAG_.txt", "diag.txt"):
            if os.path.exists(os.path.join(here, name)):
                return True
    except Exception:
        pass
    return False


def run_net_diag() -> None:
    """把代理检测结果 + 关键站点「走代理 / 直连」的连通情况写入 net_diag.log。

    触发方式（二选一）：
      - 设置环境变量 ``STARTRAIL_DIAG=1`` 后启动；
      - 在 StarTrail.exe 同目录放一个空文件 ``_diag_.txt`` 再启动。
    日志位于 ``%LOCALAPPDATA%\\StarTrail\\net_diag.log``，便于定位「浏览器能上、
    但 app 拿不到数据」这类代理 / 直连问题。
    """
    try:
        import requests as _req
        d = os.path.join(os.environ.get("LOCALAPPDATA", "/tmp"), "StarTrail")
        os.makedirs(d, exist_ok=True)
        logp = os.path.join(d, "net_diag.log")
        lines = ["=== StarTrail 网络自诊 ===", f"frozen={getattr(sys, 'frozen', False)}"]
        proxy = _detect_proxy()
        lines.append(f"DETECTED_PROXY protocols={sorted(proxy)}")
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            lines.append(f"ENV {k}={'set' if os.environ.get(k) else 'unset'}")
        # 纯本地检查：SSL 模块是否可用（不依赖联网，沙箱/离线也能验证根因）
        try:
            import ssl as _ssl_mod
            _ctx = _ssl_mod.create_default_context()
            lines.append(f"SSL_MODULE ok={_ssl_mod.OPENSSL_VERSION}")
        except Exception as _e:  # noqa: BLE001
            lines.append(f"SSL_MODULE fail={type(_e).__name__}: {str(_e)[:200]}")
        cases = [
            ("wikipedia 走代理", "https://en.wikipedia.org/api/rest_v1/page/summary/Sirius", dict(proxy)),
            ("wikipedia 直连", "https://en.wikipedia.org/api/rest_v1/page/summary/Sirius", {}),
            ("openweather 走代理",
             "https://api.openweathermap.org/data/2.5/weather?lat=39.9&lon=116.4&appid=demo", dict(proxy)),
            ("openweather 直连",
             "https://api.openweathermap.org/data/2.5/weather?lat=39.9&lon=116.4&appid=demo", {}),
        ]
        for name, url, px in cases:
            try:
                with _req.Session() as session:
                    session.trust_env = False
                    r = session.get(url, proxies=px, timeout=8, headers={"User-Agent": _USER_AGENT})
                lines.append(f"{name}: HTTP {r.status_code} (len={len(r.content)})")
            except Exception as e:  # noqa: BLE001
                lines.append(f"{name}: EXC {type(e).__name__}")
        with open(logp, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except Exception as e:  # noqa: BLE001
        try:
            d = os.path.join(os.environ.get("LOCALAPPDATA", "/tmp"), "StarTrail")
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, "net_diag.log"), "w", encoding="utf-8") as f:
                f.write("DIAG_CRASH: " + repr(e) + "\n")
        except Exception:
            pass
