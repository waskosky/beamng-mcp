"""Small Windows host-memory sample independent of the renderer and WSL.

Checks are admission decisions, never a promise that an allocation will succeed.
No polling thread, GPU capture, process inventory or edits to machine settings.
"""

from __future__ import annotations

import ctypes
import json
import sys
from typing import Any

GIB = 1024**3
# Conservative test-session reserves in GiB, plus a share of the host's commit limit.
# A cold level can allocate heavily even when the process is still at a menu.
RESERVES = {
    "launch": (28, 14, 0.25),
    "load": (22, 10, 0.20),
    "mutate": (10, 4, 0.10),
    "continue": (8, 3, 0.08),
}


class _PerformanceInfo(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_uint32),
        ("commit_total", ctypes.c_size_t),
        ("commit_limit", ctypes.c_size_t),
        ("commit_peak", ctypes.c_size_t),
        ("physical_total", ctypes.c_size_t),
        ("physical_available", ctypes.c_size_t),
        ("system_cache", ctypes.c_size_t),
        ("kernel_total", ctypes.c_size_t),
        ("kernel_paged", ctypes.c_size_t),
        ("kernel_nonpaged", ctypes.c_size_t),
        ("page_size", ctypes.c_size_t),
        ("handles", ctypes.c_uint32),
        ("processes", ctypes.c_uint32),
        ("threads", ctypes.c_uint32),
    ]


def classify(limit: int, committed: int, available: int, physical: int) -> dict[str, Any]:
    if not (limit > 0 and 0 <= committed <= limit and 0 <= available <= physical and physical):
        raise ValueError("Invalid Windows memory counters")
    remaining = limit - committed
    allowed = {
        stage: remaining >= max(spare * GIB, limit * share) and available >= ram * GIB
        for stage, (spare, ram, share) in RESERVES.items()
    }
    return {
        "observed": True,
        "commitLimitBytes": limit,
        "commitRemainingBytes": remaining,
        "physicalAvailableBytes": available,
        "physicalTotalBytes": physical,
        "admission": allowed,
    }


def sample() -> dict[str, Any]:
    try:
        if sys.platform != "win32":
            raise ValueError("Use native Windows counters")
        data = _PerformanceInfo()
        data.cb = ctypes.sizeof(data)
        get_info = ctypes.WinDLL("psapi.dll", use_last_error=True).GetPerformanceInfo
        get_info.argtypes = [ctypes.POINTER(_PerformanceInfo), ctypes.c_uint32]
        get_info.restype = ctypes.c_int
        if not get_info(ctypes.byref(data), data.cb) or not data.page_size:
            raise OSError("Windows performance counters unavailable")
        return classify(
            data.commit_limit * data.page_size,
            data.commit_total * data.page_size,
            data.physical_available * data.page_size,
            data.physical_total * data.page_size,
        )
    except (AttributeError, ValueError, OSError):
        return {"observed": False, "admission": {stage: False for stage in RESERVES}}


def phase(action: str, op: str) -> str | None:
    if action == "world.session" or (action == "world.edit" and op in {"inspect", "check"}):
        return None
    if action == "scenario.run":
        return {"start": "mutate", "watch": "continue"}.get(op)
    if action == "world.control":
        if op in {"stop", "release", "probe", "clear_hints", "trial_exit", "pause", "remove"}:
            return None
        if op in {"trial_open", "trial_retry", "load_level"}:
            return "load"
        if op in {"drive", "drive_to", "ai"}:
            return "continue"
    return "mutate"


if __name__ == "__main__":
    print(json.dumps(sample()))
