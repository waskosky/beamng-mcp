"""Process and timeline checks against synthetic local readings only."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from beamng_mcp import retail_history as history
from beamng_mcp import retail_resources as ram
from beamng_mcp import retail_worker as worker

G = ram.GIB
GOOD = ram.classify(88 * G, 55 * G, 20 * G, 64 * G)
LOW = ram.classify(88 * G, 86 * G, 6 * G, 64 * G)


def test_gap_and_clock_regression_require_sustained_recovery(monkeypatch):
    clock = iter((0, 3, 3.1, 4, 5, 2))
    monkeypatch.setattr(ram.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(ram, "sample", lambda: GOOD)
    window = ram.PressureWindow()
    assert [window.observe()["admission"]["mutate"] for _ in range(6)] == [
        True,
        False,
        False,
        False,
        True,
        False,
    ]


async def test_history_survives_abrupt_end_without_assuming_failure(tmp_path: Path):
    db = tmp_path / "health.db"
    prior = history.WorkerHistory(db)
    prior.begin("a" * 64, "edit")
    prior.frame({"simSeconds": 1.5, "videoAvailableBytes": 12, "secret": "omit-here"})
    for _ in range(140):
        prior.observe(LOW)
    await prior.save()
    assert prior.saved
    other = history.WorkerHistory(db)
    other.begin("b" * 64, "read")
    await other.save(closed=True)
    assert other.previous == {"state": "none"}
    after = history.WorkerHistory(db)
    after.begin("a" * 64, "read")
    after.note("read", "unknown")
    await after.save(closed=True)
    prev = after.previous
    assert prev["state"] == "end-unconfirmed"
    assert prev["lastRequest"] == dict(category="edit", outcome="started", ordinal=1)
    assert prev["pressureReadings"] == 140 and prev["overwritten"] == 20
    assert prev["minimumCommitBytes"] == 2 * G and prev["minimumVideoBytes"] == 12
    current = history.WorkerHistory(db)
    current.begin("a" * 64, "read")
    await current.save()
    assert current.previous["state"] == "closed" and current.previous["unknownReplies"] == 1
    assert b"omit-here" not in db.read_bytes() and b"a" * 64 not in db.read_bytes()


async def test_bounded_workers_and_events(tmp_path: Path):
    db = tmp_path / "health.db"
    for _ in range(history.KEEP + 3):
        health = history.WorkerHistory(db)
        for _ in range(45):
            health.begin("c" * 64, "scenario")
            health.note("scenario", "reply")
        health.observe(GOOD)
        await health.save()
        await health.save(closed=True)
    with closing(sqlite3.connect(db)) as conn:
        rows = conn.execute("SELECT doc FROM health").fetchall()
    assert len(rows) == history.KEEP
    assert all(len(json.loads(row[0])["events"]) == 64 for row in rows)


async def test_io_failure_never_holds_release_or_leaks_settings(tmp_path: Path, monkeypatch):
    db = tmp_path / "bad"
    db.write_bytes(b"bad")
    h = history.WorkerHistory(db)
    pressure = ram.PressureWindow()
    link = AsyncMock()
    link.execute.return_value = {"ok": True}
    monkeypatch.setattr(ram, "sample", lambda: LOW)

    def req(operation):
        return dict(
            profileKey="c" * 64,
            channel="world",
            payload=dict(
                action="world.control",
                params=dict(operation=operation),
                engineTarget=dict(engine="beamng.drive", context="runtime"),
            ),
        )

    with pytest.raises(worker.NotSent):
        await worker._recorded(link, pressure, h, req("drive"))
    assert h.events[-1][2] == "not-sent"
    await h.save()
    assert h.summary()["state"] == "unavailable" and db.read_bytes() == b"bad"
    await worker._recorded(link, pressure, h, req("stop"))
    assert link.execute.await_count == 1
    link.execute.side_effect = TimeoutError
    with pytest.raises(TimeoutError):
        await worker._recorded(link, pressure, h, req("stop"))
    assert h.unknown == 1 and link.execute.await_count == 2
    with pytest.raises(ValueError, match="profile"):
        h.begin("d" * 64, "control")


async def test_periodic_sampling_and_clean_shutdown(tmp_path: Path, monkeypatch):
    db = tmp_path / "health.db"
    h = history.WorkerHistory(db)
    window = ram.PressureWindow()
    done = asyncio.Event()
    monkeypatch.setattr(ram, "sample", lambda: GOOD)
    h.begin("a" * 64, "read")
    emitted = asyncio.Event()
    save = h.save

    async def checkpoint(*, closed=False):
        await save(closed=closed)
        emitted.set()

    monkeypatch.setattr(h, "save", checkpoint)
    task = asyncio.create_task(h.monitor(window, done))
    try:
        await asyncio.wait_for(emitted.wait(), timeout=5)
        assert h.saved is not None
        assert len(h.readings) >= 1
    finally:
        done.set()
        h.due.set()
        await task
    assert history._previous(db, h.scope, "")["state"] == "closed"


async def test_adapter_resource_is_independent_of_game_and_survives_restart(monkeypatch, tmp_path):
    window = ram.PressureWindow()
    h = history.WorkerHistory(tmp_path / "gpu.db")
    h.begin("d" * 64, "read")
    done = asyncio.Event()
    monkeypatch.setattr(ram, "sample", lambda: GOOD)
    monkeypatch.setattr(ram, "adapter_sample", lambda: ram._adapters(b"4096,183\n3072,271"))
    sampled = asyncio.Event()
    record = window.record_adapters

    def accept(started, cards):
        record(started, cards)
        sampled.set()

    monkeypatch.setattr(window, "record_adapters", accept)
    task = asyncio.create_task(h.monitor(window, done))
    try:
        await asyncio.wait_for(sampled.wait(), 5)
        assert (
            window.adapters()["observed"]
            and h.summary()["minimumAdapterFreeBytes"] == 183 * ram.MIB
        )
    finally:
        done.set()
        h.due.set()
        await task
    restored = history._previous(h.path, h.scope, "")
    assert restored["minimumVideoBytes"] is None
    assert restored["adapterSamples"] == 1 and restored["minimumAdapterFreeBytes"] == 183 * ram.MIB
