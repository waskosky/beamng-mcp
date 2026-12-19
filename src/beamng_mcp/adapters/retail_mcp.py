"""Discover and read the native BeamNG.drive MCP endpoint on the game machine."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

import httpx
from mcp import ClientSession
from mcp.shared.exceptions import McpError
from mcp.types import TextContent
from pydantic import Field

from ..errors import SimulatorConnectionError
from ..models import OperationResult, StrictModel, Vector3
from ..services.time_trial import ContentId, TrialIdentity
from .retail_session import RETAIL_ENDPOINT, GamePeer, RetailSession

ObjectName = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,95}$")]


@dataclass(frozen=True)
class ProfilePin:
    """Internal local-worker identity. Never exposed as an MCP input."""

    digest: str
    build: str

    def guard(self) -> str:
        if not re.fullmatch("[a-f0-9]{64}", self.digest) or not re.fullmatch(
            r"[0-9.]{1,40}", self.build
        ):
            raise ValueError("Invalid retail binding")
        # Evaluate the identity and the fixed read template together on the
        # engine thread, even if the operator has switched sessions meanwhile.
        request = json.dumps(
            dict(
                action="world.session",
                params={"operation": "status"},
                engineTarget={"engine": "beamng.drive", "context": "runtime"},
                protocol=1,
                profile=self.digest,
                build=self.build,
                generation=secrets.token_hex(16),
            )
        )
        return (
            "local ext=extensions and extensions.raiSession\n"
            "local state=ext and ext.dispatch(jsonDecode([=[" + request + "]=]))\n"
            "if not state or state.error or not state.sessionId or state.transitioning then "
            'return jsonEncode({error="Unverified game session"}) end\n'
        )


class SnapshotQuery(StrictModel):
    """Allowlisted observations only. An empty batch discovers active project identities."""

    level: ContentId | None = None
    project_id: ContentId | None = None
    previous_ids: list[Annotated[int, Field(strict=True, ge=1, le=2147483647)]] = Field(
        default_factory=list, max_length=256
    )
    objects: list[ObjectName] = Field(default_factory=list, max_length=256)
    points: list[Vector3] = Field(default_factory=list, max_length=128)


def _snapshot_query(batch: SnapshotQuery) -> str:
    args = batch.model_dump_json(exclude_none=True)
    if "]=]" in args or (
        (batch.objects or batch.points or batch.project_id or batch.previous_ids)
        and not batch.level
    ):
        raise ValueError("A scoped batch requires a level")
    return (
        "local q = jsonDecode([=["
        + args
        + "]=])\n"
        + """
local level = getCurrentLevelIdentifier() or ""
local out = {level=level,build=tostring(beamng_version or ""),objects={},samples={},projects={}}
if q.level and level~=q.level then return jsonEncode(out) end
local session=extensions and extensions.raiSession
local current=session and session.projectObservation and
  session.projectObservation(q.objects,q.previous_ids,level)
if current and current.error then return jsonEncode({error=current.error}) end
if current then
  out.sessionId,out.objects,out.previousIds=current.sessionId,current.objects,current.previousIds
else
for i,name in ipairs(q.objects) do
  local v=scenetree.findObject(name)
  if v then
    local kind=v:getClassName()
    local record={class=kind,id=v:getID(),name=v:getName()}
    if v.getRotation then record.rotation=v:getRotation():toTable() end
    if v.getScale then record.scale=v:getScale():toTable() end
    if v.getWorldBox then
      local b=v:getWorldBox()
      record.bounds={center=b:getCenter():toTable(),size=b:getExtents():toTable()}
    end
    if kind=="TSStatic" then record.resource=v:getField("shapeName","0") end
    if v.getPosition then record.position=v:getPosition():toTable() end
    if kind=="BeamNGVehicle" then
      record.model=v:getJBeamFilename()
      record.speedMps=v:getVelocity():length()
    end
    out.objects[name]=record
  end
end
end
for i,xyz in ipairs(q.points) do
  local p=vec3(xyz[1],xyz[2],xyz[3])
  local d=castRayStatic(p,vec3(0,0,-1),500)
  out.samples[i]={probe=xyz,terrainZ=core_terrain.getTerrainHeight(p),hit=d>=0 and d<500,
      surfaceZ=d>=0 and d<500 and p.z-d or nil}
end
local registry=rawget(_G,"raiProjectBindings")
local n=0
if type(registry)=="table" then
  for id,t in pairs(registry) do
    n=n+1
    if n>64 then break end
    if type(id)=="string" and #id<=64 and type(t)=="table" and t.level==level
        and type(t.revision)=="string" and #t.revision==64 then
      out.projects[id]=t.revision
      if id==q.project_id then
        out.revision=t.revision
        out.telemetry={}
        for _,k in ipairs({"simSeconds","samples","cycles","misses",
                           "speedMps","ready","stops","releases","errors","roadStop",
                           "obstructions","lateEntries","signalLosses","brakeRequests",
                           "protectionSamples"}) do
          if type(t[k])=="number" or type(t[k])=="boolean" then out.telemetry[k]=t[k] end
        end
      end
    end
  end
end
return jsonEncode(out)
""".strip()
    )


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
    course: MountedTrial | None = None,
    *,
    ground: GroundQuery | None = None,
    batch: SnapshotQuery | None = None,
    connection: RetailSession | None = None,
    pin: ProfilePin | None = None,
) -> OperationResult:
    if sum(q is not None for q in (course, ground, batch)) > 1:
        raise ValueError("Request a single course, ground sample or snapshot")
    data: dict[str, Any] = {"connected": False, "endpoint": RETAIL_ENDPOINT}
    link = connection or RetailSession()
    guard = pin.guard() if pin else ""

    async def read(peer: GamePeer) -> dict[str, Any]:
        session = peer.session
        tools = peer.names
        data.update(connected=True, server=peer.server, tools=sorted(tools))
        if batch is not None:
            if "run_lua" not in tools:
                raise ValueError("Game has no typed snapshot transport")
            evidence = await _read_tool(
                session, "run_lua", {"code": guard + _snapshot_query(batch)}
            )
            if pin and (not evidence.get("sessionId") or evidence.get("build") != pin.build):
                raise ValueError("Unconfirmed project observation")
            if (batch.level and batch.level != evidence.get("level")) or not isinstance(
                evidence.get("build"), str
            ):
                raise ValueError("Snapshot level or build mismatch")
            peer.check_build(evidence["build"])
            if evidence.get("samples") == {}:
                evidence["samples"] = []
            if (
                not isinstance(evidence.get("samples"), list)
                or len(evidence["samples"]) != len(batch.points)
                or not isinstance(evidence.get("objects"), dict)
            ):
                raise ValueError("Incomplete game snapshot")
            if (
                not set(evidence["objects"]).issubset(batch.objects)
                or not all(isinstance(item, dict) for item in evidence["objects"].values())
                or not all(
                    isinstance(item, dict) and type(item.get("hit")) is bool
                    for item in evidence["samples"]
                )
            ):
                raise ValueError("Invalid game observations")
            evidence["missing"] = sorted(set(batch.objects).difference(evidence["objects"]))
            evidence["observedAt"] = datetime.now(UTC).isoformat()
            canonical = json.dumps(
                {"request": batch.model_dump(mode="json"), "result": evidence},
                sort_keys=True,
                allow_nan=False,
                separators=(",", ":"),
            )
            evidence["snapshotId"] = "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()
            data["evidence"] = evidence
        elif course is not None:
            if "run_lua" not in tools:
                raise ValueError("This game build does not advertise course readback")
            evidence = await _read_tool(session, "run_lua", {"code": guard + _course_query(course)})
            if pin and evidence.get("game_version") != pin.build:
                raise ValueError("Unconfirmed course observation")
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
        return data

    try:
        await link.execute(read)
    except (OSError, TimeoutError, httpx.HTTPError, McpError, ExceptionGroup, ValueError) as exc:
        if course is not None or ground is not None or batch is not None or data["connected"]:
            raise SimulatorConnectionError(f"Retail MCP inspection failed: {_reason(exc)}") from exc
        data["reason"] = _reason(exc)
    finally:
        if connection is None:
            await link.close()
    return OperationResult(message="Retail MCP inspection", data=data)


def _reason(error: BaseException) -> str:
    while isinstance(error, BaseExceptionGroup) and error.exceptions:
        error = error.exceptions[0]
    return (str(error) or type(error).__name__)[:300]
