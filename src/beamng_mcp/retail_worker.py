"""Private stdio entry point for an operator-pinned retail session.

No service socket or general tool forwarding. The public API validates the request
against the RAI contract. This process independently restricts Lua entry points,
requires the marked profile and checks the game build in the same engine call.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import secrets
import sys
from datetime import UTC, datetime
from typing import Any

from . import retail_resources
from .adapters.retail_mcp import (
    GroundQuery,
    MountedTrial,
    ProfilePin,
    SnapshotQuery,
    _read_tool,
    inspect_retail,
)
from .adapters.retail_session import GamePeer, RetailSession
from .retail_history import WorkerHistory

BUILD = "0.41.0.0.332972"
LIMIT = 1024 * 1024
ALLOWED = {
    "scenario.run": {"start", "cancel", "watch", "report"},
    "world.edit": {"inspect", "check", "apply"},
    "world.control": {
        "trial_open",
        "trial_start",
        "trial_retry",
        "trial_exit",
        "load_level",
        "pause",
        "resume",
        "step",
        "speed",
        "weather",
        "view",
        "free",
        "clear_selection",
        "select",
        "fit_selection",
        "hint",
        "highlight",
        "clear_hints",
        "spawn",
        "remove",
        "reset",
        "reposition",
        "recover",
        "acquire",
        "release",
        "drive",
        "ai",
        "drive_to",
        "stop",
        "probe",
    },
    "world.session": {
        "package_check",
        "recordings",
        "recording",
        "trial",
        "levels",
        "telemetry",
        "telemetry_read",
        "configurations",
        "status",
        "camera",
        "player",
        "performance",
        "bookmark",
        "capabilities",
        "context",
        "occupancy",
        "roads",
        "survey",
        "incidents",
        "history",
        "events",
        "vehicles",
        "snapshot",
        "inspect",
    },
}


class FieldError(ValueError):
    """A bounded rejection that can be returned to the operator."""


class NotSent(FieldError):
    """An admission refusal before the mutating dispatch boundary."""


def _binding_request(params: dict[str, Any], target: dict[str, Any]) -> None:
    binding = params["binding"]
    if (
        params.get("operation") not in ("status", "context")
        or not target.get("world")
        or not target.get("sessionId")
        or not isinstance(target.get("project"), str)
        or not re.fullmatch("[a-z][a-z0-9_-]{0,63}", target["project"])
        or not isinstance(binding, dict)
        or set(binding) != {"revision", "build", "names", "previousIds", "points"}
        or binding.get("build") != BUILD
        or not isinstance(binding.get("revision"), str)
        or not re.fullmatch("[a-f0-9]{64}", binding["revision"])
    ):
        raise FieldError("Expected a pinned project contract")
    names, ids, points = binding["names"], binding["previousIds"], binding["points"]
    if (
        not isinstance(names, list)
        or len(names) > 256
        or any(
            not isinstance(x, str) or not re.fullmatch("[A-Za-z][A-Za-z0-9_]{0,95}", x)
            for x in names
        )
        or len(set(names)) != len(names)
        or not isinstance(ids, list)
        or len(ids) > len(names)
        or any(type(x) is not int or not 0 < x <= 2147483647 for x in ids)
        or len(set(ids)) != len(ids)
        or not isinstance(points, list)
        or len(points) > 128
        or any(
            not isinstance(p, list)
            or len(p) != 3
            or any(type(x) not in (int, float) or abs(x) > 1e7 or not math.isfinite(x) for x in p)
            for p in points
        )
    ):
        raise FieldError("Invalid project observation fields")


def _command(profile: str, payload: dict[str, Any], *, load_spare: int | None = None) -> str:
    method = payload.get("action")
    params = payload.get("params")
    target = payload.get("engineTarget")
    if (
        method not in ALLOWED
        or not isinstance(params, dict)
        or params.get("operation") not in ALLOWED[method]
        or not isinstance(target, dict)
        or target.get("engine") != "beamng.drive"
        or target.get("context") not in ("runtime", "editor")
        or set(payload) != {"action", "params", "engineTarget"}
        or not re.fullmatch("[0-9a-f]{64}", profile)
    ):
        raise FieldError("Unsupported session request")
    if params.get("operation") in ("recordings", "recording"):
        listing = params["operation"] == "recordings"
        if (
            not target.get("world")
            or not target.get("sessionId")
            or not isinstance(target.get("project"), str)
            or not re.fullmatch("[a-z][a-z0-9_-]{0,63}", target["project"])
            or set(params)
            != (
                {"operation", "expectedRevision"}
                if listing
                else {"operation", "expectedRevision", "captureId", "offset"}
            )
            or not isinstance(params.get("expectedRevision"), str)
            or not re.fullmatch("[a-f0-9]{64}", params["expectedRevision"])
            or (
                not listing
                and (
                    type(params["captureId"]) is not int
                    or not 1 <= params["captureId"] <= 2147483647
                    or type(params["offset"]) is not int
                    or not 0 <= params["offset"] < 2048
                )
            )
        ):
            raise FieldError("Expected a pinned project recording")
    if "binding" in params:
        if method != "world.session":
            raise FieldError("Expected a session read")
        _binding_request(params, target)
    if params.get("operation") == "package_check" and (
        set(params) != {"operation", "worldDigest", "page"}
        or not isinstance(params["worldDigest"], str)
        or not re.fullmatch("[a-f0-9]{64}", params["worldDigest"])
        or type(params["page"]) is not int
        or not 1 <= params["page"] <= 4096
        or not target.get("world")
        or not target.get("sessionId")
    ):
        raise FieldError("Expected a pinned session, world digest and package page")
    args = json.dumps(
        dict(
            **payload,
            generation=secrets.token_hex(16),
            profile=hashlib.sha256(profile.encode()).hexdigest(),
            build=BUILD,
            protocol=1,
            loadSpareBytes=load_spare,
        ),
        ensure_ascii=True,
        allow_nan=False,
        separators=(",", ":"),
    )
    if "]=]" in args or len(args) > 180000:
        raise FieldError("Invalid or oversized session request")
    return (
        'if not FS:fileExists("/.beamng-mcp-test-user") or not extensions.raiSession '
        'then return jsonEncode({error="No marked RAI session extension"}) end\n'
        "return jsonEncode(extensions.raiSession.dispatch(jsonDecode([=[" + args + "]=])))"
    )


async def _world(peer: GamePeer, code: str) -> dict[str, Any]:
    if "run_lua" not in peer.names:
        raise FieldError("The game lacks the typed session transport")
    result = await _read_tool(peer.session, "run_lua", {"code": code})
    result["observedAt"] = datetime.now(UTC).isoformat()
    if "error" not in result:
        if result.get("build") != BUILD or not result.get("sessionId"):
            raise FieldError("Unverified game session")
        peer.check_build(BUILD)
        if "capabilities" in result:
            result["advertisedToolCount"] = len(peer.names)
            result["advertisedToolNamesSha256"] = hashlib.sha256(
                "\n".join(sorted(peer.names)).encode()
            ).hexdigest()
    return result


async def _execute(
    link: RetailSession,
    profile: str,
    channel: str,
    payload: dict[str, Any],
    pressure: retail_resources.PressureWindow | None = None,
) -> dict[str, Any]:
    if channel == "inspect" and set(payload) <= {"batch", "course", "ground"}:
        # Compatibility path. These three immutable read templates never mutate the game.
        if len(payload) > 1 or not re.fullmatch("[0-9a-f]{64}", profile):
            raise FieldError("Expected one profile-bound inspection")
        if "ground" in payload:
            preflight = _command(
                profile,
                {
                    "action": "world.session",
                    "params": {"operation": "status"},
                    "engineTarget": {"engine": "beamng.drive", "context": "runtime"},
                },
            )
            checked = await link.execute(lambda peer: _world(peer, preflight))
            if "error" in checked:
                raise FieldError(checked["error"])
        result = await inspect_retail(
            course=MountedTrial.model_validate(payload["course"]) if "course" in payload else None,
            ground=GroundQuery.model_validate(payload["ground"]) if "ground" in payload else None,
            batch=SnapshotQuery.model_validate(payload.get("batch", {}))
            if not ("ground" in payload or "course" in payload)
            else None,
            connection=link,
            pin=ProfilePin(hashlib.sha256(profile.encode()).hexdigest(), BUILD),
        )
        data = dict(result.data)
        data.setdefault("nativeTransport", {})["nativeRequests"] = 2 if "ground" in payload else 1
        if payload.get("batch", {}).get("project_id"):
            data.pop("tools", None)
        return data
    if channel != "world":
        raise FieldError("Unknown native channel")
    code = _command(profile, payload)
    stage = retail_resources.phase(payload["action"], payload["params"]["operation"])
    counters = pressure.observe() if pressure else retail_resources.sample()
    if stage and not counters["admission"][stage]:
        # Never substitute a new mutation for a rejected write. In particular a
        # rejected heartbeat cannot extend control. Both game clocks expire it.
        reason = (
            "Insufficient Windows memory reserve"
            if counters["observed"]
            else ("Windows memory counters unavailable")
        )
        raise NotSent(f"{reason}. Request not sent. Stop or release, then check session status.")

    declined = False
    binding = "binding" in payload["params"]

    async def admitted(peer: GamePeer) -> dict[str, Any]:
        nonlocal declined
        # Discovery can take seconds. Sample again at the last local boundary.
        fresh = pressure.observe() if (stage or binding) and pressure else counters
        if binding and not fresh["admission"]["mutate"]:
            # Preserve a light status read even if an optional contract scan is too expensive.
            small = dict(payload, params={"operation": "status"})
            result = await _world(peer, _command(profile, small))
            result["bindingDeferred"] = True
            return result
        if stage and not fresh["admission"][stage]:
            declined = True
            return {}
        if stage == "load":
            return await _world(
                peer,
                _command(profile, payload, load_spare=retail_resources.load_spare(fresh)),
            )
        return await _world(peer, code)

    response = await link.execute(admitted)
    if declined:
        raise NotSent("Memory reserve fell during discovery. Request not sent.")
    response.setdefault("nativeTransport", {})["nativeRequests"] = 1
    if "error" in response:
        raise FieldError(response["error"])
    if payload["params"]["operation"] in {
        "status",
        "performance",
        "capabilities",
        "context",
        "survey",
    }:
        response["hostMemory"] = pressure.observe() if pressure else counters
        if pressure:
            response["memoryWindow"] = pressure.summary()
    return response


async def _recorded(
    link: RetailSession,
    pressure: retail_resources.PressureWindow,
    history: WorkerHistory,
    req: dict[str, Any],
) -> dict[str, Any]:
    profile = req["profileKey"]
    if not isinstance(profile, str) or not re.fullmatch("[0-9a-f]{64}", profile):
        raise FieldError("Invalid profile")
    payload = req["payload"]
    category = (
        {"world.edit": "edit", "world.control": "control", "scenario.run": "scenario"}.get(
            payload.get("action"), "read"
        )
        if req["channel"] == "world"
        else "inspect"
    )
    history.begin(profile, category)
    try:
        data = await _execute(link, profile, req["channel"], payload, pressure)
    except NotSent:
        history.note(category, "not-sent")
        raise
    except FieldError:
        history.note(category, "rejected")
        raise
    except Exception:
        history.note(category, "unknown")
        raise
    history.note(category, "reply")
    history.frame(data)
    if "memoryWindow" in data:
        data["memoryWindow"]["history"] = history.summary()
        data["memoryWindow"]["vramAvailableBytes"] = data.get("videoAvailableBytes")
    return data


async def serve() -> None:
    link = RetailSession()
    pressure = retail_resources.PressureWindow()
    history = WorkerHistory()
    done = asyncio.Event()
    monitor = asyncio.create_task(history.monitor(pressure, done))
    try:
        while True:
            line = await asyncio.to_thread(sys.stdin.buffer.readline, LIMIT + 1)
            if not line or len(line) > LIMIT or not line.endswith(b"\n"):
                return
            rid = None
            reply: dict[str, Any]
            try:
                req = json.loads(line)
                rid = req["id"]
                if not re.fullmatch("[0-9a-f]{24}", rid):
                    return
                data = await _recorded(link, pressure, history, req)
                reply = {"id": rid, "data": data}
            except NotSent as exc:
                reply = {"id": rid, "error": str(exc)[:240], "notSent": True}
            except FieldError as exc:
                reply = {"id": rid, "error": str(exc)[:240]}
            except Exception:
                reply = {
                    "id": rid,
                    "uncertain": True,
                    "error": "Game session unavailable or invalid reply. Inspect before retrying.",
                }
            encoded = json.dumps(reply, allow_nan=False, separators=(",", ":")).encode() + b"\n"
            if len(encoded) > LIMIT:
                return
            sys.stdout.buffer.write(encoded)
            sys.stdout.buffer.flush()
    finally:
        done.set()
        history.due.set()
        await link.close()
        await monitor


if __name__ == "__main__":
    asyncio.run(serve())
