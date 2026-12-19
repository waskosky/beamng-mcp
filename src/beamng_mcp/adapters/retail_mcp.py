"""Discover and read the native BeamNG.drive MCP endpoint on the game machine."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Literal

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import McpError
from mcp.types import PaginatedRequestParams, TextContent
from pydantic import Field

from ..errors import SimulatorConnectionError
from ..models import OperationResult, StrictModel, Vector3
from ..services.time_trial import ContentId, TrialIdentity

RETAIL_ENDPOINT = "http://127.0.0.1:29292/mcp"


class MountedTrial(TrialIdentity):
    vehicle_model: ContentId


class GroundQuery(StrictModel):
    position: Vector3 | None = None
    radius: float = Field(default=2, gt=0, le=100)


def _course_query(course: MountedTrial) -> str:
    # Only content IDs from the typed model are interpolated into this fixed read.
    mission = json.dumps(course.mission_id)
    config = json.dumps(f"/vehicles/{course.vehicle_model}/{course.mod_name}.pc")
    selector = json.dumps(f"/vehicles/{course.vehicle_model}/info_{course.mod_name}.json")
    return f"""
local id = {mission}
local dir = "/gameplay/missions/" .. id .. "/"
local info = jsonReadFile(dir .. "info.json")
local race = jsonReadFile(dir .. "race.race.json")
local config = jsonReadFile({config})
local selector = jsonReadFile({selector})
local missions = gameplay_missions_missions
local registered = info and missions and missions.getMissionById(id)
local nodes = {{}}
for _, node in ipairs((race and race.pathnodes) or {{}}) do
  if node.visible ~= false then
    table.insert(nodes, {{id = node.oldId, position = node.pos}})
  end
end
return jsonEncode({{mission_registered = not not registered,
  mission_type = info and info.missionType, model = config and config.model,
  configuration = selector and selector.Configuration, checkpoints = nodes,
  game_version = tostring(beamng_version or ""), loaded_level = getCurrentLevelIdentifier()}})
""".strip()


async def _read_tool(
    session: ClientSession, method: Literal["run_lua", "get_ground_at_point"], args: dict[str, Any]
) -> dict[str, Any]:
    reply = await session.call_tool(method, args)
    if reply.isError or len(reply.content) != 1 or not isinstance(reply.content[0], TextContent):
        raise ValueError(f"Retail server did not return {method} evidence")
    document = json.loads(reply.content[0].text)
    if not isinstance(document, dict):
        raise ValueError(f"Unexpected {method} response")
    return document


async def inspect_retail(
    course: MountedTrial | None = None, *, ground: GroundQuery | None = None
) -> OperationResult:
    if course is not None and ground is not None:
        raise ValueError("Request either a mounted course or a ground sample")
    data: dict[str, Any] = {"connected": False, "endpoint": RETAIL_ENDPOINT}
    try:
        async with (
            asyncio.timeout(8),
            httpx.AsyncClient(trust_env=False, timeout=5) as client,
            streamable_http_client(RETAIL_ENDPOINT, http_client=client) as (reader, writer, _),
            ClientSession(reader, writer) as session,
        ):
            handshake = await session.initialize()
            if handshake.serverInfo.name != "beamng-game":
                raise ValueError("The loopback endpoint is not the BeamNG game MCP server")
            data.update(connected=True, server=handshake.serverInfo.model_dump(exclude_none=True))
            tools: set[str] = set()
            cursor = None
            for _page in range(16):
                page = await session.list_tools(params=PaginatedRequestParams(cursor=cursor))
                tools.update(tool.name for tool in page.tools)
                cursor = page.nextCursor
                if cursor is None:
                    break
            else:
                raise ValueError("Retail server returned too many tool pages")
            data["tools"] = sorted(tools)
            if course is not None:
                if "run_lua" not in tools:
                    raise ValueError("This game build does not advertise course readback")
                evidence = await _read_tool(session, "run_lua", {"code": _course_query(course)})
                if not isinstance(evidence.get("mission_registered"), bool):
                    raise ValueError("Unexpected retail course evidence")
                if evidence.get("checkpoints") == {}:
                    evidence["checkpoints"] = []
                data.update(mission_id=course.mission_id, evidence=evidence)
            elif ground is not None:
                if "get_ground_at_point" not in tools:
                    raise ValueError("This game build does not advertise ground sampling")
                args: dict[str, Any] = {"radius": ground.radius}
                if ground.position is not None:
                    args["pos"] = dict(zip(("x", "y", "z"), ground.position, strict=True))
                data["evidence"] = await _read_tool(session, "get_ground_at_point", args)
    except (OSError, TimeoutError, httpx.HTTPError, McpError, ExceptionGroup, ValueError) as exc:
        if course is not None or ground is not None or data["connected"]:
            raise SimulatorConnectionError(f"Retail MCP inspection failed: {_reason(exc)}") from exc
        data["reason"] = _reason(exc)
    return OperationResult(message="Retail MCP inspection", data=data)


def _reason(error: BaseException) -> str:
    while isinstance(error, BaseExceptionGroup) and error.exceptions:
        error = error.exceptions[0]
    return (str(error) or type(error).__name__)[:300]
