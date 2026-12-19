from __future__ import annotations

import json

import httpx
import pytest

from beamng_mcp.adapters.retail_mcp import GroundQuery, MountedTrial, inspect_retail


@pytest.mark.asyncio
async def test_retail_tools_and_typed_readback_with_mock_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = []
    native_calls = []
    live_result = {"surfaceHeight": 10, "drivability": 0.5}
    client = httpx.AsyncClient

    def reply(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "127.0.0.1"
        assert request.url.path == "/mcp"
        assert request.method == "POST"
        envelope = json.loads(request.content)
        method = envelope["method"]
        calls.append(method)
        if method == "notifications/initialized":
            return httpx.Response(202)
        if method == "initialize":
            result = {
                "protocolVersion": "2025-11-25",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "beamng-game", "version": "1.0.0"},
            }
        elif method == "tools/list":
            result = {
                "tools": [
                    {"name": name, "inputSchema": {"type": "object"}}
                    for name in ("get_ground_at_point", "run_lua")
                ]
            }
        else:
            native_calls.append(envelope["params"])
            result = {"content": [{"type": "text", "text": json.dumps(live_result)}]}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": envelope["id"], "result": result})

    def mock_client(**kwargs: object) -> httpx.AsyncClient:
        assert kwargs["trust_env"] is False
        return client(transport=httpx.MockTransport(reply))

    monkeypatch.setattr(httpx, "AsyncClient", mock_client)
    discovery = (await inspect_retail()).data
    assert discovery["connected"]
    assert calls == ["initialize", "notifications/initialized", "tools/list"]
    assert not native_calls

    ground = (await inspect_retail(ground=GroundQuery(position=(1, 2, 3)))).data
    assert ground["evidence"] == live_result
    assert native_calls[-1] == {
        "name": "get_ground_at_point",
        "arguments": {"pos": {"x": 1, "y": 2, "z": 3}, "radius": 2},
    }

    live_result = {"mission_registered": True, "checkpoints": [{"id": 2, "position": [0, 80, 10]}]}
    mounted = (
        await inspect_retail(
            MountedTrial(mod_name="ridge_run", level="utah", vehicle_model="pickup")
        )
    ).data
    assert mounted["evidence"] == live_result
    assert native_calls[-1]["name"] == "run_lua"
    assert "utah/timeTrial/ridge_run" in native_calls[-1]["arguments"]["code"]

    from beamng_mcp.adapters.retail_mcp import SnapshotQuery

    live_result = {"level": "utah", "build": "test", "objects": {}, "samples": [{"hit": False}]}
    query = SnapshotQuery(level="utah", objects=["Rail_5"], points=[(1, 2, 3)])
    result = await inspect_retail(batch=query)
    observed = result.data["evidence"]
    assert observed["missing"] == ["Rail_5"]
    assert observed["snapshotId"].startswith("sha256:") and len(observed["snapshotId"]) == 71
    assert observed["observedAt"].endswith("+00:00")
    assert all(observed[k] == v for k, v in live_result.items())
    assert native_calls[-1]["name"] == "run_lua"
    assert "Rail_5" in native_calls[-1]["arguments"]["code"]
    with pytest.raises(ValueError):
        SnapshotQuery(level="utah", objects=["bad]=]"])
    with pytest.raises(ValueError):
        SnapshotQuery(level="utah", points=[(0, 0, 0)] * 129)
    with pytest.raises(ValueError):
        await inspect_retail(batch=query, ground=GroundQuery())

    import asyncio

    from beamng_mcp.adapters.retail_session import RetailSession
    from beamng_mcp.errors import SimulatorConnectionError

    calls.clear()
    link = RetailSession()
    first, second = await asyncio.gather(
        *[inspect_retail(batch=query, connection=link) for _ in range(2)]
    )
    assert calls == [
        "initialize",
        "notifications/initialized",
        "tools/list",
        "tools/call",
        "tools/call",
    ]
    assert not first.data["nativeTransport"]["reused"]
    assert second.data["nativeTransport"]["reused"]
    live_result = {**live_result, "build": "changed"}
    with pytest.raises(SimulatorConnectionError, match="build changed"):
        await inspect_retail(batch=query, connection=link)
    assert calls.count("tools/call") == 3
    restored = await inspect_retail(batch=query, connection=link)
    assert not restored.data["nativeTransport"]["reused"]
    assert calls.count("initialize") == 2
    await link.close()


@pytest.mark.asyncio
async def test_retail_cancel_releases_the_session_without_replaying(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    from typing import Any
    from unittest.mock import AsyncMock

    from beamng_mcp.adapters.retail_session import GamePeer, RetailSession

    count = 0
    started = asyncio.Event()
    link = RetailSession()

    async def slow(peer: GamePeer) -> dict[str, Any]:
        nonlocal count
        count += 1
        started.set()
        await asyncio.Event().wait()
        return {}

    async def serve() -> None:
        item = await link._queue.get()
        if item is not None:
            work, future = item
            future.set_result(await work(AsyncMock(spec=GamePeer)))

    monkeypatch.setattr(link, "_serve", serve)
    request = asyncio.create_task(link.execute(slow))
    await asyncio.wait_for(started.wait(), 2)
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request
    assert link._task is None and count == 1
    await link.close()
