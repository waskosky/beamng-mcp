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
