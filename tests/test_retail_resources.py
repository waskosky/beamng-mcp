"""Offline checks for the opt-in retail worker. No sockets, processes or game calls."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock

import pytest

from beamng_mcp import retail_resources as ram
from beamng_mcp import retail_worker as worker

G = ram.GIB
PROFILE = "f" * 64


def call(action: str, operation: str) -> dict[str, Any]:
    return {
        "action": action,
        "engineTarget": {"engine": "beamng.drive", "context": "runtime"},
        "params": {"operation": operation},
    }


def test_commit_exhaustion_even_with_available_physical_memory() -> None:
    counters = ram.classify(100097585152, 99829796864, 68640305152 - 59053936640, 68640305152)
    assert counters["commitRemainingBytes"] == 267788288
    assert counters["physicalAvailableBytes"] > 8 * G
    assert not any(counters["admission"].values())
    assert not ram.classify(200 * G, 160 * G, 64 * G, 128 * G)["admission"]["launch"]
    assert not ram.classify(90 * G, 10 * G, 2 * G, 64 * G)["admission"]["continue"]
    assert all(ram.classify(90 * G, 50 * G, 28 * G, 64 * G)["admission"].values())


@pytest.mark.parametrize(
    ("spare", "physical", "expected"),
    [
        (28, 14, ["launch", "load", "mutate", "continue"]),
        (22, 10, ["load", "mutate", "continue"]),
        (10, 4, ["mutate", "continue"]),
        (8, 3, ["continue"]),
        (7, 20, []),
        (40, 2, []),
    ],
)
def test_reserves(spare: int, physical: int, expected: list[str]) -> None:
    counters = ram.classify(88 * G, (88 - spare) * G, physical * G, 64 * G)
    assert [k for k, v in counters["admission"].items() if v] == expected


def test_invalid_windows_sample_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    for row in ((0, 0, 10, 20), (100, 110, 10, 20), (100, 50, -1, 2), (100, 50, 1, 0)):
        with pytest.raises(ValueError):
            ram.classify(*row)
    monkeypatch.setattr(ram.sys, "platform", "linux")
    sample = ram.sample()
    assert not sample["observed"] and not any(sample["admission"].values())


@pytest.mark.parametrize(
    ("action", "op"),
    [
        ("world.control", "load_level"),
        ("world.control", "trial_open"),
        ("world.control", "trial_retry"),
        ("world.control", "spawn"),
        ("world.control", "drive"),
        ("world.control", "drive_to"),
        ("world.control", "acquire"),
        ("world.edit", "apply"),
        ("scenario.run", "start"),
        ("scenario.run", "watch"),
    ],
)
async def test_no_mutation_at_low_reserve(
    monkeypatch: pytest.MonkeyPatch, action: str, op: str
) -> None:
    response = ram.classify(64 * G, 63 * G, 12 * G, 55 * G)
    monkeypatch.setattr(ram, "sample", lambda: response)
    link = AsyncMock()
    with pytest.raises(worker.NotSent, match="Request not sent"):
        await worker._execute(link, PROFILE, "world", call(action, op))
    link.execute.assert_not_awaited()


@pytest.mark.parametrize(
    ("action", "op"),
    [
        ("world.control", "stop"),
        ("world.control", "pause"),
        ("world.control", "release"),
        ("world.control", "remove"),
        ("world.control", "trial_exit"),
        ("world.control", "probe"),
        ("scenario.run", "cancel"),
        ("scenario.run", "report"),
        ("world.edit", "inspect"),
        ("world.session", "status"),
        ("world.session", "performance"),
    ],
)
async def test_handback_stays_available(
    monkeypatch: pytest.MonkeyPatch, action: str, op: str
) -> None:
    sample = {"observed": False, "admission": {key: False for key in ram.RESERVES}}
    monkeypatch.setattr(ram, "sample", lambda: sample)
    link = AsyncMock()
    link.execute.return_value = {"ok": True}
    result = await worker._execute(link, PROFILE, "world", call(action, op))
    link.execute.assert_awaited_once()
    if op in ("status", "performance"):
        assert result["hostMemory"] == sample


def test_typed_worker_binds_profile_build_and_operation() -> None:
    req = call("world.session", "camera")
    code = worker._command(PROFILE, req)
    assert PROFILE not in code
    assert "raiSession.dispatch" in code and ".beamng-mcp-test-user" in code
    row = json.loads(code.split("[=[", 1)[1].split("]=]", 1)[0])
    assert row["build"] == worker.BUILD and row["params"] == req["params"]
    for bad in (
        call("world.control", "run_lua"),
        call("studio.apply", "apply"),
        dict(req, code="run"),
        dict(req, params={"operation": "camera", "value": "]=]"}),
    ):
        with pytest.raises(worker.FieldError):
            worker._command(PROFILE, bad)
    with pytest.raises(worker.FieldError):
        worker._command("unknown", req)


async def test_unknown_channel_cannot_be_forwarded() -> None:
    link = AsyncMock()
    with pytest.raises(worker.FieldError):
        await worker._execute(link, PROFILE, "tools/call", call("world.session", "camera"))
    link.execute.assert_not_awaited()


@pytest.mark.parametrize("mode", ["matched", "wrong-build", "missing-session"])
async def test_one_bound_batch_call(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    from beamng_mcp.adapters import retail_mcp
    from beamng_mcp.adapters.retail_session import GamePeer
    from beamng_mcp.errors import SimulatorConnectionError

    peer = GamePeer(AsyncMock(), {}, frozenset(["run_lua"]))
    calls = []

    async def read(_: Any, name: str, fields: dict[str, str]) -> dict[str, Any]:
        code = fields["code"]
        assert name == "run_lua" and PROFILE not in code
        assert code.index("ext.dispatch(") < code.index("session.projectObservation(")
        calls.append(name)
        return {
            "build": worker.BUILD if mode != "wrong-build" else "0.44",
            "sessionId": None if mode == "missing-session" else "a" * 32,
            "level": "utah",
            "objects": {},
            "samples": [],
        }

    async def execute(fn: Any) -> dict[str, Any]:
        return await fn(peer)

    link = AsyncMock()
    link.execute.side_effect = execute
    monkeypatch.setattr(retail_mcp, "_read_tool", read)
    request = {"batch": {"level": "utah", "project_id": "loop", "objects": ["Road1"]}}
    if mode == "matched":
        row = await worker._execute(link, PROFILE, "inspect", request)
        assert "tools" not in row and row["evidence"]["missing"] == ["Road1"]
        assert row["nativeTransport"]["nativeRequests"] == 1
    else:
        with pytest.raises(SimulatorConnectionError):
            await worker._execute(link, PROFILE, "inspect", request)
    assert calls == ["run_lua"]


def test_invalid_identity_never_becomes_code() -> None:
    with pytest.raises(ValueError):
        worker.ProfilePin("a" * 64, "]=]").guard()
    with pytest.raises(ValueError):
        worker.ProfilePin("a" * 60 + "]=]", worker.BUILD).guard()


def test_window_latches_each_phase_across_busy_recovery_and_sampling_gaps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [0.0]
    high = ram.classify(88 * G, 55 * G, 20 * G, 64 * G)
    low = ram.classify(88 * G, 79 * G, 6 * G, 64 * G)
    unknown = {"observed": False, "admission": dict.fromkeys(ram.RESERVES, False)}
    counter = [high]
    monkeypatch.setattr(ram, "sample", lambda: counter[0])
    monkeypatch.setattr(ram.time, "monotonic", lambda: clock[0])
    window = ram.PressureWindow()
    assert all(window.observe()["admission"].values())
    counter[0] = low
    assert window.observe()["admission"]["continue"]
    counter[0] = high
    for _ in range(100):
        assert not window.observe()["admission"]["mutate"]
    for instant in (1, 7, 8):
        clock[0] = instant
        assert not window.observe()["admission"]["mutate"]
    clock[0] = 9
    assert all(window.observe()["admission"].values())
    counter[0] = unknown
    for _ in range(130):
        window.observe()
    summary = window.summary()
    assert summary["dropped"] == 116 and summary["unobserved"] == 120
    assert summary["minimumCommitBytes"] is None
    assert summary["minimumPhysicalBytes"] is None
    assert summary["vramAvailableBytes"] is None


async def test_drop_during_request_blocks_the_next_write_but_allows_release(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    high = ram.classify(88 * G, 55 * G, 20 * G, 64 * G)
    low = ram.classify(88 * G, 85 * G, 2 * G, 64 * G)
    counter = [high]
    monkeypatch.setattr(ram, "sample", lambda: counter[0])
    pressure = ram.PressureWindow()
    link = AsyncMock()

    async def drop(*args: Any) -> dict[str, Any]:
        counter[0] = low
        pressure.observe()
        counter[0] = high
        return {"ok": True}

    link.execute.side_effect = drop
    await worker._execute(link, PROFILE, "world", call("world.edit", "apply"), pressure)
    with pytest.raises(worker.NotSent, match="Request not sent"):
        await worker._execute(link, PROFILE, "world", call("world.control", "drive"), pressure)
    link.execute.side_effect = None
    link.execute.return_value = {"ok": True}
    await worker._execute(link, PROFILE, "world", call("world.control", "release"), pressure)
    row = await worker._execute(link, PROFILE, "world", call("world.session", "status"), pressure)
    assert row["memoryWindow"]["minimumCommitBytes"] == 3 * G
    assert "mutate" in row["memoryWindow"]["recovering"]
    assert link.execute.await_count == 3


async def test_pressure_rechecked_after_native_discovery(monkeypatch: pytest.MonkeyPatch) -> None:
    pressure = ram.PressureWindow()
    values = iter(
        [ram.classify(88 * G, 40 * G, 32 * G, 64 * G), ram.classify(88 * G, 85 * G, 2 * G, 64 * G)]
    )
    monkeypatch.setattr(ram, "sample", lambda: next(values))
    send = AsyncMock()
    monkeypatch.setattr(worker, "_world", send)

    async def execute(fn: Any) -> Any:
        return await fn(AsyncMock())

    link = AsyncMock()
    link.execute.side_effect = execute
    with pytest.raises(worker.NotSent, match="during discovery"):
        await worker._execute(link, PROFILE, "world", call("world.edit", "apply"), pressure)
    send.assert_not_called()


def test_world_package_read_is_index_only_and_requires_headroom() -> None:
    request = call("world.session", "package_check")
    request["params"].update(worldDigest="a" * 64, page=1)
    with pytest.raises(worker.FieldError):
        worker._command(PROFILE, request)
    request["engineTarget"].update(sessionId="pinned", world="demo")
    assert "package_check" in worker._command(PROFILE, request)
    assert ram.phase("world.session", "package_check") == "mutate"
    for extra in ({"page": 0}, {"page": True}, {"path": "foo"}, {"worldDigest": "x"}):
        with pytest.raises(worker.FieldError):
            worker._command(PROFILE, {**request, "params": {**request["params"], **extra}})


async def test_discovery_binds_sorted_tool_names(monkeypatch: pytest.MonkeyPatch) -> None:
    import hashlib

    from beamng_mcp.adapters.retail_session import GamePeer

    names = frozenset(["run_lua", "z", "a"])
    peer = GamePeer(AsyncMock(), {}, names)
    monkeypatch.setattr(
        worker,
        "_read_tool",
        AsyncMock(return_value={"sessionId": "x", "build": worker.BUILD, "capabilities": []}),
    )
    result = await worker._world(peer, "placeholder")
    assert result["advertisedToolCount"] == 3
    assert result["advertisedToolNamesSha256"] == hashlib.sha256(b"a\nrun_lua\nz").hexdigest()


def test_level_load_reserves_allowance_for_selected_package() -> None:
    assert ram.load_spare({}) is None
    assert ram.load_spare(ram.classify(80 * G, 61 * G, 15 * G, 64 * G)) is None
    assert ram.load_spare(ram.classify(80 * G, 56 * G, 18 * G, 64 * G)) == 2 * G
    assert ram.load_spare(ram.classify(160 * G, 113 * G, 12 * G, 64 * G)) == 2 * G
    request = call("world.control", "load_level")
    code = worker._command(PROFILE, request, load_spare=3 * G)
    assert json.loads(code.split("[=[", 1)[1].split("]=]", 1)[0])["loadSpareBytes"] == 3 * G
    with pytest.raises(worker.FieldError):
        worker._command(PROFILE, dict(request, loadSpareBytes=10 * G))


def test_contract_selection_cannot_extend_private_read_scope() -> None:
    req = call("world.session", "status")
    req["engineTarget"].update(project="yard", sessionId="a" * 32, world="grid")
    contract = dict(
        revision="c" * 64, build=worker.BUILD, names=["Sign1"], previousIds=[3], points=[[1, 2, 3]]
    )
    req["params"]["binding"] = contract
    assert worker._command(PROFILE, req)
    for changes in [
        dict(names=["a", "a"]),
        dict(previousIds=[2, 3]),
        dict(previousIds=[False]),
        dict(points=[[1, 2, True]]),
        dict(extra={}),
        dict(build="other"),
        dict(names=["a/b"]),
    ]:
        req["params"]["binding"] = dict(contract, **changes)
        with pytest.raises(worker.FieldError):
            worker._command(PROFILE, req)
    req["params"] = dict(operation="recordings", expectedRevision="b" * 64)
    assert worker._command(PROFILE, req)
    req["params"].update(operation="recording", captureId=1, offset=16)
    assert worker._command(PROFILE, req)
    for changes in [
        dict(offset=-1),
        dict(captureId=False),
        dict(offset=2048),
        dict(samples=[]),
        dict(operation="projectRecording"),
        dict(expectedRevision="bad"),
    ]:
        with pytest.raises(worker.FieldError):
            worker._command(PROFILE, dict(req, params=dict(req["params"], **changes)))
    req["engineTarget"].pop("project")
    with pytest.raises(worker.FieldError):
        worker._command(PROFILE, req)


async def test_pressure_falls_during_optional_project_check(monkeypatch) -> None:
    req = call("world.session", "status")
    req["engineTarget"].update(project="yard", sessionId="a" * 32, world="grid")
    req["params"]["binding"] = dict(
        revision="c" * 64, build=worker.BUILD, names=["Sign1"], previousIds=[], points=[]
    )
    high = ram.classify(88 * G, 55 * G, 20 * G, 64 * G)
    low = ram.classify(88 * G, 84 * G, 2 * G, 64 * G)
    readings = iter([high, low, low])
    monkeypatch.setattr(ram, "sample", lambda: next(readings))

    async def invoke(peer, code):
        assert "binding" not in code and "Sign1" not in code
        return {"level": "grid"}

    async def execute(fn):
        return await fn(None)

    monkeypatch.setattr(worker, "_world", invoke)
    link = AsyncMock()
    link.execute.side_effect = execute
    result = await worker._execute(link, PROFILE, "world", req, ram.PressureWindow())
    assert result["bindingDeferred"] and not result["hostMemory"]["admission"]["mutate"]
    assert link.execute.await_count == 1


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"N/A, 14",
        b"208,3\nunknown",
        b"0,0",
        b"90,91",
        b"45,-1",
        b"2,1,1",
        b"3,1\n" * 17,
        b" " * 2048 + b"8,7",
        b"01234567890,1",
    ],
)
def test_gpu_rejects_incomplete_inventory(payload):
    assert ram._adapters(payload) == []


def test_gpu_expiry_and_separate_renderer_budget(monkeypatch):
    sample = ram._adapters(b"6144,  0\r\n12288, 9511\r\n")
    assert sample == [
        dict(totalBytes=6 * G, freeBytes=0),
        dict(totalBytes=12 * G, freeBytes=9511 * ram.MIB),
    ]
    window = ram.PressureWindow()
    window.record_adapters(30, sample)
    monkeypatch.setattr(ram.time, "monotonic", lambda: 35)
    result = window.summary()
    assert result["vramAvailableBytes"] is None
    assert result["hostAdapters"]["ageMs"] == 5000
    result["hostAdapters"]["devices"].clear()
    assert len(window.adapters()["devices"]) == 2
    for stamp in (29, 38.01):
        monkeypatch.setattr(ram.time, "monotonic", lambda t=stamp: t)
        assert window.adapters() == {"observed": False}
