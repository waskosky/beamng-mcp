"""Small Windows host-memory sample independent of the renderer and WSL.

Checks are admission decisions, never a promise that an allocation will succeed.
No polling thread, GPU capture, process inventory or edits to machine settings.
"""

from __future__ import annotations

import ctypes
import json
import sys
import time
from collections import deque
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


def load_spare(row: dict[str, Any]) -> int | None:
    """Additional, uncommitted package allowance beyond the cold level floor."""
    keys = ("commitLimitBytes", "commitRemainingBytes", "physicalAvailableBytes")
    if not row.get("observed") or not row.get("admission", {}).get("load"):
        return None
    if any(type(row.get(k)) is not int or row[k] < 0 for k in keys):
        return None
    spare, ram, share = RESERVES["load"]
    return max(
        0,
        min(
            int(row["commitRemainingBytes"])
            - max(spare * GIB, int(row["commitLimitBytes"] * share)),
            int(row["physicalAvailableBytes"]) - ram * GIB,
        ),
    )


def sample() -> dict[str, Any]:
    if sys.platform == "win32":
        try:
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
            pass
    return {"observed": False, "admission": {stage: False for stage in RESERVES}}


class PressureWindow:
    """Watch one private worker. Record phase minima without collecting process identities.

    A brief recovery between samples must not reopen admission. Observations made
    at request time still apply immediately. There is no in-flight replay or
    background simulator call.
    """

    def __init__(self) -> None:
        self._recent: deque[tuple[float, int | None, int | None]] = deque(maxlen=120)
        self._recovery: dict[str, tuple[float, float, int]] = {}
        self._dropped = 0

    def observe(self) -> dict[str, Any]:
        row = sample()
        now = time.monotonic()
        # A stalled sampler cannot certify uninterrupted healthy capacity.
        if self._recent and not 0 <= now - self._recent[-1][0] <= 2:
            self._recovery = {stage: (now, now, 0) for stage in RESERVES}
        if len(self._recent) == self._recent.maxlen:
            self._dropped += 1
        self._recent.append(
            (now, row.get("commitRemainingBytes"), row.get("physicalAvailableBytes"))
        )
        admission = dict(row["admission"])
        for phase, ok in admission.items():
            if not row["observed"] or not ok:
                self._recovery[phase] = (now, now, 0)
            elif phase in self._recovery:
                first, last, count = self._recovery[phase]
                if now - last > 2 or now < last or not count:
                    first, last, count = now, now, 1
                elif now - last >= 0.9:
                    last, count = now, count + 1
                if count >= 3 and now - first >= 2:
                    del self._recovery[phase]
                else:
                    self._recovery[phase] = (first, last, count)
            if phase in self._recovery:
                admission[phase] = False
        return dict(row, admission=admission)

    def summary(self) -> dict[str, Any]:
        rows = list(self._recent)
        return {
            "samples": len(rows),
            "dropped": self._dropped,
            "spanSeconds": round(rows[-1][0] - rows[0][0], 3) if rows else 0,
            "unobserved": sum(c is None or p is None for _, c, p in rows),
            "minimumCommitBytes": min((c for _, c, _ in rows if c is not None), default=None),
            "minimumPhysicalBytes": min((p for _, _, p in rows if p is not None), default=None),
            "recovering": sorted(self._recovery),
            "vramAvailableBytes": None,
        }


def phase(action: str, op: str) -> str | None:
    if action == "world.session" and op == "package_check":
        return "mutate"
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
