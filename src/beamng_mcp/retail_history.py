"""Local, bounded diagnostic checkpoints of the private retail worker.

One row per worker and no per-frame disk writes. Never read a game profile.
A missing close row can also mean the worker is still running. This history
cannot grant control, prove execution or authorize a retry.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import secrets
import sqlite3
import time
from collections import deque
from contextlib import closing
from pathlib import Path
from typing import Any

from . import retail_resources
from .retail_resources import PressureWindow

KEEP = 16
PATH = Path.home() / ".rai" / "history" / "worker-health.sqlite3"
KINDS = {"read", "control", "edit", "scenario", "inspect"}
RESULTS = {"started", "reply", "not-sent", "rejected", "unknown"}


def _number(x: Any) -> int | None:
    return x if type(x) is int and 0 <= x <= 2**62 else None


def _check_path(path: Path) -> None:
    if any(p.is_symlink() for p in (path, path.parent, path.parent.parent)):
        raise ValueError("Linked diagnostics directory")


def _previous(path: Path, scope: str, own: str) -> dict[str, Any]:
    _check_path(path)
    if not path.exists():
        return {"state": "none"}
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.15)) as db:
        result = db.execute(
            "SELECT substr(doc,1,32769) FROM health "
            "WHERE scope=? AND worker<>? ORDER BY id DESC LIMIT 1",
            (scope, own),
        ).fetchone()
    if not result:
        return {"state": "none"}
    record = json.loads(result[0])
    if record["closed"] is not True and record["closed"] is not False:
        raise ValueError("Invalid checkpoint")
    # Rebuild the short readback from primitives. Never echo an arbitrary record.
    out: dict[str, Any] = {
        "state": "closed" if record["closed"] else "end-unconfirmed",
        "savedUnixMs": _number(record["savedUnixMs"]),
        "minimumCommitBytes": _number(record["minimumCommitBytes"]),
        "minimumPhysicalBytes": _number(record["minimumPhysicalBytes"]),
        "minimumVideoBytes": _number(record["minimumVideoBytes"]),
        "minimumAdapterFreeBytes": _number(record.get("minimumAdapterFreeBytes")),
        "adapterSamples": _number(record.get("adapterSamples")),
        "unobserved": _number(record["unobserved"]),
        "overwritten": _number(record["overwritten"]),
        "unknownReplies": _number(record["unknownReplies"]),
        "pressureReadings": _number(record["pressureReadings"]),
    }
    if record["events"]:
        last = record["events"][-1]
        if last[1] not in KINDS or last[2] not in RESULTS:
            raise ValueError("Invalid event")
        out["lastRequest"] = {"category": last[1], "outcome": last[2], "ordinal": _number(last[0])}
    return out


def _persist(path: Path, scope: str, worker: str, doc: str) -> None:
    _check_path(path)
    if len(doc) > 32768:
        raise ValueError("Oversized history")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=0.15)) as db, db:
        db.execute("PRAGMA synchronous=FULL")
        db.execute(
            "CREATE TABLE IF NOT EXISTS health(id INTEGER PRIMARY KEY,"
            "scope TEXT NOT NULL,worker TEXT UNIQUE NOT NULL,doc TEXT NOT NULL)"
        )
        db.execute(
            "INSERT OR REPLACE INTO health(scope,worker,doc) VALUES(?,?,?)", (scope, worker, doc)
        )
        db.execute(
            "DELETE FROM health WHERE id NOT IN (SELECT id FROM health ORDER BY id DESC LIMIT ?)",
            (KEEP,),
        )


class WorkerHistory:
    """Only the event loop touches the rings. The writer receives immutable snapshots."""

    def __init__(self, path: Path = PATH) -> None:
        self.path = path
        self.worker = secrets.token_hex(12)
        self.scope = ""
        self.previous: dict[str, Any] = {"state": "pending"}
        self.saved: int | None = None
        self.failed = False
        self.readings: deque[tuple[int, int | None, int | None, int | None, int | None]] = deque(
            maxlen=120
        )
        self.events: deque[tuple[int, str, str, int]] = deque(maxlen=64)
        self.requests = 0
        self.unknown = 0
        self.pressure = 0
        self.dropped = 0
        self.unobserved = 0
        self.video: int | None = None
        self.adapter_min: int | None = None
        self.adapter_samples = 0
        self.sim_ms: int | None = None
        self.last_frame: float | None = None
        self.due = asyncio.Event()

    def begin(self, profile: str, category: str) -> None:
        scope = hashlib.sha256(profile.encode("ascii")).hexdigest()
        if self.scope and self.scope != scope:
            raise ValueError("Worker profile changed")
        if not self.scope:
            self.scope = scope
            self.due.set()
        self.requests += 1
        self.note(category, "started")

    def note(self, category: str, outcome: str) -> None:
        if category not in KINDS or outcome not in RESULTS:
            raise ValueError("Unexpected worker event")
        self.events.append((self.requests, category, outcome, time.time_ns() // 1_000_000))
        if outcome == "unknown":
            self.unknown += 1
        if outcome not in {"started", "reply"}:
            self.due.set()

    def frame(self, data: dict[str, Any]) -> None:
        sim = data.get("simSeconds")
        if (
            isinstance(sim, (int, float))
            and not isinstance(sim, bool)
            and 0 <= sim <= 1e9
            and math.isfinite(sim)
        ):
            self.sim_ms = int(sim * 1000)
            self.last_frame = time.monotonic()
            self.video = _number(data.get("videoAvailableBytes"))

    def observe(self, row: dict[str, Any]) -> None:
        recent = self.last_frame is not None and 0 <= time.monotonic() - self.last_frame <= 2
        self.dropped += int(len(self.readings) == self.readings.maxlen)
        self.unobserved += int(not row["observed"])
        self.pressure += int(not row["admission"]["mutate"])
        self.readings.append(
            (
                time.time_ns() // 1_000_000,
                _number(row.get("commitRemainingBytes")),
                _number(row.get("physicalAvailableBytes")),
                self.video if recent else None,
                self.sim_ms if recent else None,
            )
        )

    def summary(self) -> dict[str, Any]:
        return {
            "state": "unavailable" if self.failed else "saved" if self.saved else "pending",
            "savedUnixMs": self.saved,
            "previousWorker": self.previous,
            "unknownReplies": self.unknown,
            "pressureReadings": self.pressure,
            "samples": len(self.readings),
            "overwritten": self.dropped,
            "minimumAdapterFreeBytes": self.adapter_min,
            "adapterSamples": self.adapter_samples,
        }

    async def save(self, *, closed: bool = False) -> None:
        if not self.scope:
            return
        try:
            if self.previous["state"] == "pending":
                self.previous = await asyncio.to_thread(
                    _previous, self.path, self.scope, self.worker
                )
            stamp = time.time_ns() // 1_000_000
            doc: dict[str, Any] = dict(
                savedUnixMs=stamp,
                closed=closed,
                events=list(self.events),
                readings=list(self.readings),
                overwritten=self.dropped,
                unobserved=self.unobserved,
                pressureReadings=self.pressure,
                minimumAdapterFreeBytes=self.adapter_min,
                adapterSamples=self.adapter_samples,
                unknownReplies=self.unknown,
            )
            for i, field in enumerate(
                ("minimumCommitBytes", "minimumPhysicalBytes", "minimumVideoBytes"), 1
            ):
                doc[field] = min(
                    (v for r in self.readings if (v := r[i]) is not None), default=None
                )
            await asyncio.to_thread(
                _persist,
                self.path,
                self.scope,
                self.worker,
                json.dumps(doc, separators=(",", ":"), allow_nan=False),
            )
            self.saved = stamp
            self.failed = False
        except (
            OSError,
            sqlite3.Error,
            ValueError,
            KeyError,
            TypeError,
            IndexError,
            RecursionError,
        ):
            self.failed = True
            if self.previous["state"] == "pending":
                self.previous = {"state": "unavailable"}

    async def monitor(self, window: PressureWindow, done: asyncio.Event) -> None:
        async def graphics() -> None:
            # Never hold a request, the host sampler or release on the graphics driver.
            while not done.is_set():
                started = time.monotonic()
                cards = await asyncio.to_thread(retail_resources.adapter_sample)
                window.record_adapters(started, cards)
                if window.adapters()["observed"]:
                    free = min(card["freeBytes"] for card in cards)
                    self.adapter_min = (
                        free if self.adapter_min is None else min(self.adapter_min, free)
                    )
                    self.adapter_samples += 1
                try:
                    await asyncio.wait_for(done.wait(), timeout=5)
                except TimeoutError:
                    pass

        # Sample independently of the low-rate storage task.
        async def writer() -> None:
            while not done.is_set():
                try:
                    await asyncio.wait_for(self.due.wait(), timeout=2)
                except TimeoutError:
                    pass
                self.due.clear()
                if not done.is_set():
                    await self.save()
                    # Rate-limit repeated failures without slowing stop or release.
                    try:
                        await asyncio.wait_for(done.wait(), timeout=0.5)
                    except TimeoutError:
                        pass
            await self.save(closed=True)

        async with asyncio.TaskGroup() as group:
            group.create_task(writer())
            group.create_task(graphics())
            while not done.is_set():
                self.observe(window.observe())
                try:
                    await asyncio.wait_for(done.wait(), timeout=1)
                except TimeoutError:
                    pass
