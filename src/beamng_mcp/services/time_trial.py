"""Compile BeamNG time trials and edit their checked-in workspace files."""

from __future__ import annotations

import hashlib
import json
import math
from typing import Annotated, Any, Literal

from pydantic import Field, StrictInt, model_validator

from ..errors import ConflictError, WorkspaceError
from ..models import OperationResult, Quaternion, StrictModel, Vector3
from .mods import MOD_NAME, ModWorkspace

ContentId = Annotated[str, Field(pattern=MOD_NAME.pattern)]
Revision = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Label = Annotated[str, Field(min_length=1, max_length=120)]
PartSlot = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,100}$")]
PartId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{0,100}$")]
TuningVariable = Annotated[str, Field(pattern=r"^\$[A-Za-z0-9_]{1,80}$")]


class TrialIdentity(StrictModel):
    mod_name: ContentId
    level: ContentId

    @property
    def mission_id(self) -> str:
        return f"{self.level}/timeTrial/{self.mod_name}"

    @property
    def folder(self) -> str:
        return f"gameplay/missions/{self.mission_id}"

    @property
    def race_path(self) -> str:
        return f"{self.folder}/race.race.json"


class Course(StrictModel):
    title: Label
    author: Label
    vehicle_model: ContentId
    start_position: Vector3
    start_rotation: Quaternion
    checkpoints: list[Vector3] = Field(min_length=2, max_length=128)
    radius: float = Field(default=5, ge=1, le=100)
    parts: dict[PartSlot, PartId] = Field(default_factory=dict, max_length=128)
    tuning: dict[TuningVariable, float] = Field(default_factory=dict, max_length=128)

    @model_validator(mode="after")
    def distinct_nodes(self) -> Course:
        if len(set(self.checkpoints)) != len(self.checkpoints):
            raise ValueError("A point-to-point course requires distinct checkpoints")
        if self.start_position in self.checkpoints:
            raise ValueError("The start position must differ from every checkpoint")
        if not self.title.strip() or not self.author.strip():
            raise ValueError("Course title and author must contain text")
        return self


class BuildTrial(TrialIdentity):
    operation: Literal["preview", "create"]
    course: Course


class InspectTrial(TrialIdentity):
    operation: Literal["inspect"]


class MoveCheckpoint(TrialIdentity):
    operation: Literal["preview_move", "move"]
    checkpoint_id: StrictInt = Field(ge=1, le=2_147_483_647)
    position: Vector3
    expected_revision: Revision


class PackTrial(TrialIdentity):
    operation: Literal["pack"]
    expected_revision: Revision


TrialRequest = Annotated[
    BuildTrial | InspectTrial | MoveCheckpoint | PackTrial, Field(discriminator="operation")
]


def _encode(value: object) -> bytes:
    return (json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()


def _pathnode(
    node_id: int, name: str, pos: Vector3, radius: float, *, visible: bool
) -> dict[str, Any]:
    return {
        "oldId": node_id,
        "name": name,
        "pos": pos,
        "radius": radius,
        "mode": "manual",
        "navRadiusScale": 1,
        "visible": visible,
        "recovery": -1,
        "reverseRecovery": -1,
    }


def _compile(request: BuildTrial) -> dict[str, bytes]:
    course = request.course
    name = request.mod_name
    model = course.vehicle_model
    vehicle = f"vehicles/{model}/{name}.pc"
    end_node = len(course.checkpoints)
    start_node, start_pose = end_node + 1, end_node + 2
    rotation_length = math.hypot(*course.start_rotation)
    rotation = [value / rotation_length for value in course.start_rotation]
    pathnodes = [
        _pathnode(start_node, "Start", course.start_position, course.radius, visible=False),
        *[
            _pathnode(i, f"Checkpoint {i}", pos, course.radius, visible=True)
            for i, pos in enumerate(course.checkpoints, 1)
        ],
    ]
    # Race starts on the first segment and checks that segment's destination.
    segments = [
        {
            "oldId": start_pose + i,
            "from": origin,
            "to": i,
            "mode": "waypoint",
            "name": f"Leg {i}",
            "capsules": [],
        }
        for i, origin in enumerate((start_node, *range(1, end_node)), 1)
    ]
    race = {
        "name": course.title,
        "authors": course.author,
        "defaultLaps": 1,
        "startNode": start_node,
        "endNode": end_node,
        "defaultStartPosition": start_pose,
        "reverseStartPosition": -1,
        "rollingStartPosition": -1,
        "rollingReverseStartPosition": -1,
        "startPositions": [
            {"oldId": start_pose, "name": "Start", "pos": course.start_position, "rot": rotation}
        ],
        "classification": {
            "closed": False,
            "branching": False,
            "reversible": False,
            "allowRollingStart": False,
        },
        "pathnodes": pathnodes,
        "segments": segments,
        "pacenotes": [],
        "prefabs": [],
        "forwardPrefabs": [],
        "reversePrefabs": [],
    }
    # The native result handler reads every medal time, even for inactive medals.
    inactive_medal_times = {
        f"{tier}Time{suffix}": 0
        for tier in ("bronze", "silver", "gold")
        for suffix in ("", "2", "3", "Total", "Penalty")
    }
    mission = {
        "name": course.title,
        "description": f"Drive through all {end_node} checkpoints in order.",
        "author": course.author,
        "missionType": "timeTrial",
        "retryBehaviour": "infiniteRetries",
        "startCondition": {"type": "always"},
        "visibleCondition": {"type": "always"},
        "startTrigger": {
            "type": "coordinates",
            "level": request.level,
            "pos": course.start_position,
            "rot": rotation,
            "radius": course.radius,
        },
        "careerSetup": {
            "showInFreeroam": True,
            "defaultStarKeys": ["justFinish"],
            "starsActive": {"justFinish": True},
        },
        "missionTypeData": {
            # BeamNG.drive 0.41 validates the editor defaults even for inactive stars.
            "startScreenText": "",
            "closed": False,
            "defaultLaps": 1,
            "canChangeLapAmount": True,
            "reversible": False,
            "allowRollingStart": False,
            "mapPreviewMode": "waypoints",
            "allowFlip": True,
            "flipLimit": -1,
            "flipPenalty": 5,
            "allowRecover": True,
            "recoverLimit": -1,
            "recoverPenalty": 5,
            "bronzeDynamicLapTimeBase": 10,
            "bronzeDynamicLapTimePerLap": 40,
            "silverDynamicLapTimeBase": 8,
            "silverDynamicLapTimePerLap": 35,
            "goldDynamicLapTimeBase": 6,
            "goldDynamicLapTimePerLap": 30,
            "dynamicRewardsExponentForLaps": 1.0,
            "justFinishPenalty": 0,
            **inactive_medal_times,
        },
        "setupModules": {
            "vehicles": {
                "enabled": True,
                "includePlayerVehicle": False,
                "vehicles": [{"model": model, "config": name, "configPath": vehicle}],
            },
            "traffic": {"enabled": False},
            "environment": {"enabled": False},
        },
    }
    return {
        f"{request.folder}/info.json": _encode(mission),
        request.race_path: _encode(race),
        vehicle: _encode(
            {"format": 2, "model": model, "parts": course.parts, "vars": course.tuning}
        ),
        f"vehicles/{model}/info_{name}.json": _encode(
            {
                "Configuration": course.title,
                "Description": f"Course setup for {course.title}.",
                "Config Type": "Custom",
            }
        ),
    }


def _build(workspace: ModWorkspace, request: BuildTrial) -> dict[str, Any]:
    bundle = _compile(request)
    desired = {path: hashlib.sha256(data).hexdigest() for path, data in bundle.items()}
    exists = workspace.exists(request.mod_name)
    current = (
        {file.path: file.sha256 for file in workspace.list_files(request.mod_name)}
        if exists
        else {}
    )
    conflicts = sorted(
        path for path, digest in desired.items() if path in current and current[path] != digest
    )
    missing = sorted(set(desired) - current.keys())
    if request.operation == "create":
        if conflicts:
            raise ConflictError(f"Course files already differ: {', '.join(conflicts)}")
        if not exists:
            workspace.scaffold(
                request.mod_name,
                title=request.course.title,
                author=request.course.author,
                kind="mixed",
            )
        if missing:
            workspace.write_bundle(request.mod_name, {path: bundle[path] for path in missing})
        current = {file.path: file.sha256 for file in workspace.list_files(request.mod_name)}
        if any(current.get(path) != digest for path, digest in desired.items()):
            raise WorkspaceError("Course readback differs from the compiled files")
    return {
        "mission_id": request.mission_id,
        "files": desired,
        "checkpoints": [
            {"id": i, "position": pos} for i, pos in enumerate(request.course.checkpoints, 1)
        ],
        "conflicts": conflicts,
        "new_files": missing,
        "revision": desired[request.race_path],
        "changed": request.operation == "create" and bool(missing),
    }


def _read_object(workspace: ModWorkspace, mod_name: str, path: str) -> tuple[dict[str, Any], str]:
    content, info = workspace.read_file(mod_name, path)
    value = json.loads(content)
    if not isinstance(value, dict):
        raise WorkspaceError(f"{path} must contain a JSON object")
    return value, info.sha256


def _read_nodes(race: dict[str, Any]) -> list[dict[str, Any]]:
    nodes = race.get("pathnodes")
    if not isinstance(nodes, list) or not nodes:
        raise WorkspaceError("Race file does not contain pathnodes")
    seen: set[int] = set()
    for node in nodes:
        if not isinstance(node, dict):
            raise WorkspaceError("Race file contains a malformed pathnode")
        identity, pos = node.get("oldId"), node.get("pos")
        if (
            type(identity) is not int
            or identity < 1
            or identity in seen
            or not isinstance(pos, list)
            or len(pos) != 3
            or any(
                type(v) not in (float, int) or abs(v) > 1_000_000 or not math.isfinite(v)
                for v in pos
            )
        ):
            raise WorkspaceError("Race pathnodes require unique IDs and finite XYZ positions")
        seen.add(identity)
    return nodes


def _move(
    workspace: ModWorkspace,
    request: MoveCheckpoint,
    race: dict[str, Any],
    nodes: list[dict[str, Any]],
    revision: str,
) -> dict[str, Any]:
    node = next((entry for entry in nodes if entry["oldId"] == request.checkpoint_id), None)
    if node is None or node.get("visible") is False:
        raise WorkspaceError("The checkpoint ID must identify a visible pathnode")
    if node.get("mode") != "manual":
        raise WorkspaceError("A navgraph checkpoint is positioned by its map binding")
    old = node["pos"]
    new = list(request.position)
    if any(entry is not node and entry["pos"] == new for entry in nodes):
        raise WorkspaceError("The requested position overlaps another race node")
    changed = request.operation == "move" and old != new
    previous_revision = revision
    if changed:
        node["pos"] = new
        (file,) = workspace.write_bundle(
            request.mod_name,
            {request.race_path: _encode(race)},
            overwrite=True,
            expected_sha256={request.race_path: revision},
        )
        revision = file.sha256
    return {
        "mission_id": request.mission_id,
        "path": request.race_path,
        "checkpoint_id": request.checkpoint_id,
        "previous_position": old,
        "position": new,
        "revision": revision,
        "previous_revision": previous_revision,
        "changed": changed,
    }


def _validate_course_links(race: dict[str, Any], nodes: list[dict[str, Any]]) -> None:
    node_ids = {node["oldId"] for node in nodes}
    start, end = race.get("startNode"), race.get("endNode")
    if type(start) is not int or type(end) is not int or start == end:
        raise WorkspaceError("The race needs distinct start and end nodes")
    segments = race.get("segments")
    if not isinstance(segments, list) or len(segments) != len(nodes) - 1:
        raise WorkspaceError("The race must have one unbranched route through its nodes")
    ids = set(node_ids)
    successors: dict[int, int] = {}
    for segment in segments:
        if not isinstance(segment, dict):
            raise WorkspaceError("The race contains a malformed segment")
        origin, destination, identity = segment.get("from"), segment.get("to"), segment.get("oldId")
        if type(identity) is not int or identity < 1 or identity in ids:
            raise WorkspaceError("Race segments need unique IDs")
        ids.add(identity)
        if (
            type(origin) is not int
            or type(destination) is not int
            or origin not in node_ids
            or destination not in node_ids
            or origin in successors
        ):
            raise WorkspaceError("Race segments must link existing nodes without branching")
        successors[origin] = destination
    visited = {start}
    current = start
    while current in successors:
        current = successors[current]
        if current in visited:
            raise WorkspaceError("The race route contains a loop")
        visited.add(current)
    if current != end or visited != node_ids:
        raise WorkspaceError("The race route must connect every node to its finish")
    poses = race.get("startPositions")
    default_pose = race.get("defaultStartPosition")
    if type(default_pose) is not int or not isinstance(poses, list):
        raise WorkspaceError("The standing start needs a vehicle pose")
    pose_ids = set()
    for pose in poses:
        identity = pose.get("oldId") if isinstance(pose, dict) else None
        if type(identity) is not int or identity < 1 or identity in ids or identity in pose_ids:
            raise WorkspaceError("Vehicle poses need unique IDs")
        pose_ids.add(identity)
    if default_pose not in pose_ids:
        raise WorkspaceError("The standing start needs a matching vehicle pose")


def _pack(
    workspace: ModWorkspace,
    request: PackTrial,
    race: dict[str, Any],
    nodes: list[dict[str, Any]],
    revision: str,
) -> dict[str, Any]:
    _validate_course_links(race, nodes)
    mission_path = f"{request.folder}/info.json"
    mission, mission_hash = _read_object(workspace, request.mod_name, mission_path)
    try:
        (vehicle,) = mission["setupModules"]["vehicles"]["vehicles"]
        model = vehicle["model"]
        configuration_path = vehicle["configPath"]
        ownership_matches = (
            mission["missionType"] == "timeTrial"
            and mission["startTrigger"]["level"] == request.level
            and isinstance(model, str)
            and MOD_NAME.fullmatch(model) is not None
            and vehicle["config"] == request.mod_name
            and configuration_path == f"vehicles/{model}/{request.mod_name}.pc"
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise WorkspaceError("Course mission lacks its bundled vehicle configuration") from exc
    if not ownership_matches:
        raise WorkspaceError("Course mission references a different level, type, or configuration")
    pc, pc_hash = _read_object(workspace, request.mod_name, configuration_path)
    selector_path = f"vehicles/{model}/info_{request.mod_name}.json"
    selector, selector_hash = _read_object(workspace, request.mod_name, selector_path)
    if (
        pc.get("format") != 2
        or pc.get("model") != model
        or not isinstance(pc.get("parts"), dict)
        or not isinstance(selector.get("Configuration"), str)
        or not selector["Configuration"].strip()
    ):
        raise WorkspaceError("Bundled vehicle configuration and selector metadata do not match")
    artifact = workspace.pack(
        request.mod_name,
        expected_sha256={
            request.race_path: revision,
            mission_path: mission_hash,
            configuration_path: pc_hash,
            selector_path: selector_hash,
        },
    )
    return {
        "mission_id": request.mission_id,
        "revision": revision,
        "artifact": artifact.model_dump(),
        "validation": "offline_package",
    }


def author_time_trial(workspace: ModWorkspace, request: TrialRequest) -> OperationResult:
    """Restrict edits to the requested workspace and verify the persisted revision."""
    with workspace.project_transaction(request.mod_name):
        if isinstance(request, BuildTrial):
            return OperationResult(message=request.operation, data=_build(workspace, request))

        race, revision = _read_object(workspace, request.mod_name, request.race_path)
        nodes = _read_nodes(race)
        if isinstance(request, InspectTrial):
            return OperationResult(
                message="inspect",
                data={
                    "mission_id": request.mission_id,
                    "revision": revision,
                    "path": request.race_path,
                    "checkpoints": [
                        {"id": node["oldId"], "position": node["pos"], "mode": node.get("mode")}
                        for node in nodes
                        if node.get("visible") is not False
                    ],
                },
            )
        if request.expected_revision != revision:
            raise ConflictError("Race revision changed; inspect before editing or packaging")
        if isinstance(request, MoveCheckpoint):
            return OperationResult(
                message=request.operation, data=_move(workspace, request, race, nodes, revision)
            )
        return OperationResult(
            message="pack", data=_pack(workspace, request, race, nodes, revision)
        )
