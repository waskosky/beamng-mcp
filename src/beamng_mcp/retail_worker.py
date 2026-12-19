"""Private stdio entry point for an operator-pinned retail session.

No service socket or general tool forwarding. The public API validates the request
against the RAI contract. This process independently restricts Lua entry points,
requires the marked profile and checks the game build in the same engine call.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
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


def _command(profile: str, payload: dict[str, Any]) -> str:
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
    args = json.dumps(
        dict(
            **payload,
            generation=secrets.token_hex(16),
            profile=hashlib.sha256(profile.encode()).hexdigest(),
            build=BUILD,
            protocol=1,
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
    return result


async def _execute(
    link: RetailSession, profile: str, channel: str, payload: dict[str, Any]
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
    counters = retail_resources.sample()
    if stage and not counters["admission"][stage]:
        # Never substitute a new mutation for a rejected write. In particular a
        # rejected heartbeat cannot extend control. Both game clocks expire it.
        reason = (
            "Insufficient Windows memory reserve"
            if counters["observed"]
            else ("Windows memory counters unavailable")
        )
        raise FieldError(f"{reason}. Request not sent. Stop or release, then check session status.")
    response = await link.execute(lambda peer: _world(peer, code))
    response.setdefault("nativeTransport", {})["nativeRequests"] = 1
    if "error" in response:
        raise FieldError(response["error"])
    if payload["params"]["operation"] in {"status", "performance", "capabilities"}:
        response["hostMemory"] = counters
    return response


async def serve() -> None:
    link = RetailSession()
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
                data = await _execute(link, req["profileKey"], req["channel"], req["payload"])
                reply = {"id": rid, "data": data}
            except FieldError as exc:
                reply = {"id": rid, "error": str(exc)[:240]}
            except Exception:
                reply = {
                    "id": rid,
                    "error": "Game session unavailable or invalid reply. Inspect before retrying.",
                }
            encoded = json.dumps(reply, allow_nan=False, separators=(",", ":")).encode() + b"\n"
            if len(encoded) > LIMIT:
                return
            sys.stdout.buffer.write(encoded)
            sys.stdout.buffer.flush()
    finally:
        await link.close()


if __name__ == "__main__":
    asyncio.run(serve())
