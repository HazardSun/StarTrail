"""Sample WDDM engines through PDH without launching a monitoring process."""
import ctypes
import math
import re
import time
from collections import defaultdict
from functools import lru_cache


_ENGINE = re.compile(r"luid_0x([0-9a-f]+)_0x([0-9a-f]+)_phys_(\d+)_eng_(\d+)_engtype_", re.I)


def busiest_engine(samples):
    totals = defaultdict(float)
    for instance, value in samples:
        match = _ENGINE.search(instance)
        if match and math.isfinite(value) and value >= 0:
            high, low, physical, engine = match.groups()
            luid = int(high, 16) << 32 | int(low, 16)
            totals[luid, physical, engine] += value
    if not totals:
        return None
    device = max(totals, key=totals.get)
    return device[0], min(100, round(totals[device]))


@lru_cache(maxsize=16)
def _adapter(luid):
    import winreg
    # Mirrored driver metadata is optional. Never attach a different adapter's
    # name or memory capacity to the sampled engine.
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\DirectX") as root:
            for index in range(winreg.QueryInfoKey(root)[0]):
                try:
                    with winreg.OpenKey(root, winreg.EnumKey(root, index)) as card:
                        if winreg.QueryValueEx(card, "AdapterLuid")[0] == luid:
                            name = winreg.QueryValueEx(card, "Description")[0]
                            return name
                except OSError:
                    continue
    except OSError:
        pass
    return "系统最忙引擎"


class _CounterValue(ctypes.Structure):
    _fields_ = [("status", ctypes.c_uint32), ("value", ctypes.c_double)]


class _CounterItem(ctypes.Structure):
    _fields_ = [("name", ctypes.c_wchar_p), ("data", _CounterValue)]


def sample_gpu():
    pdh = ctypes.WinDLL("pdh")
    handle, word = ctypes.c_void_p, ctypes.c_uint32
    pdh.PdhOpenQueryW.argtypes = [ctypes.c_wchar_p, ctypes.c_size_t, ctypes.POINTER(handle)]
    pdh.PdhAddEnglishCounterW.argtypes = [handle, ctypes.c_wchar_p, ctypes.c_size_t, ctypes.POINTER(handle)]
    pdh.PdhCollectQueryData.argtypes = [handle]
    pdh.PdhCloseQuery.argtypes = [handle]
    get_values = pdh.PdhGetFormattedCounterArrayW
    get_values.argtypes = [handle, word, ctypes.POINTER(word), ctypes.POINTER(word), handle]
    get_values.restype = word
    query, counter = handle(), handle()
    if pdh.PdhOpenQueryW(None, 0, ctypes.byref(query)):
        return None
    try:
        path = r"\GPU Engine(*)\Utilization Percentage"
        if pdh.PdhAddEnglishCounterW(query, path, 0, ctypes.byref(counter)):
            return None
        if pdh.PdhCollectQueryData(query):
            return None
        # Rate counters require two samples. This function runs in the HUD worker.
        time.sleep(.2)
        if pdh.PdhCollectQueryData(query):
            return None
        size, count = word(), word()
        for _ in range(3):
            size.value = 0
            if get_values(counter, 0x200, ctypes.byref(size), ctypes.byref(count), None) != 0x800007D2:
                return None
            data = ctypes.create_string_buffer(size.value)
            status = get_values(counter, 0x200, ctypes.byref(size), ctypes.byref(count), data)
            if status == 0x800007D2:
                continue
            if status:
                return None
            items = (_CounterItem * count.value).from_buffer(data)
            busiest = busiest_engine((i.name, i.data.value) for i in items if i.name and i.data.status in (0, 1))
            if busiest is None:
                return None
            luid, utilization = busiest
            return {"name": _adapter(luid), "util": utilization, "source": "Windows GPU Engine"}
    finally:
        pdh.PdhCloseQuery(query)
