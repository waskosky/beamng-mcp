from __future__ import annotations

import hashlib
import json
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from beamng_mcp.config import Settings, WorkspaceSettings
from beamng_mcp.errors import ConflictError, WorkspaceError
from beamng_mcp.mcp_adapter import create_mcp_server
from beamng_mcp.models import ModFileWrite
from beamng_mcp.services.mods import ModWorkspace
from beamng_mcp.services.time_trial import (
    BuildTrial,
    Course,
    InspectTrial,
    MoveCheckpoint,
    PackTrial,
    author_time_trial,
)

IDENTITY = {"mod_name": "ridge_run", "level": "utah"}
POINTS = [(0, 30, 10), (0, 60, 10), (0, 110, 10)]


def _course() -> Course:
    return Course(
        title="Ridge Run",
        author="Test",
        vehicle_model="pickup",
        start_position=(0, 0, 10),
        start_rotation=(0, 0, 0, 1),
        checkpoints=POINTS,
        parts={"pickup_bedextra": "pickup_rollbar"},
    )


def _create(workspace: ModWorkspace) -> dict[str, Any]:
    return author_time_trial(
        workspace, BuildTrial(**IDENTITY, operation="create", course=_course())
    ).data


def test_course_create_preview_change_and_deterministic_package(tmp_path: Path) -> None:
    workspace = ModWorkspace(WorkspaceSettings(root=tmp_path))
    preview = author_time_trial(
        workspace, BuildTrial(**IDENTITY, operation="preview", course=_course())
    ).data
    assert not workspace.exists("ridge_run")
    assert not preview["changed"]
    created = _create(workspace)
    assert created["files"] == preview["files"]
    assert created["changed"]
    assert not _create(workspace)["changed"]
    inspect = InspectTrial(**IDENTITY, operation="inspect")
    before = author_time_trial(workspace, inspect).data
    assert [tuple(node["position"]) for node in before["checkpoints"]] == POINTS

    race_file = workspace.root / "mods" / inspect.mod_name / inspect.race_path
    race = json.loads(race_file.read_bytes())
    by_origin = {segment["from"]: segment["to"] for segment in race["segments"]}
    assert by_origin[race["startNode"]] == 1
    assert by_origin[1] == 2
    assert by_origin[2] == race["endNode"] == 3
    assert race["pathnodes"][0]["visible"] is False

    params = {
        **IDENTITY,
        "checkpoint_id": 2,
        "position": (0, 80, 10),
        "expected_revision": before["revision"],
    }
    proposal = author_time_trial(workspace, MoveCheckpoint(operation="preview_move", **params)).data
    assert proposal["previous_position"] == [0, 60, 10]
    assert proposal["position"] == [0, 80, 10]
    assert not proposal["changed"]
    assert author_time_trial(workspace, inspect).data == before

    moved = author_time_trial(workspace, MoveCheckpoint(operation="move", **params)).data
    assert moved["changed"]
    assert moved["revision"] != before["revision"]
    race["pathnodes"][2]["pos"] = [0, 80, 10]
    assert json.loads(race_file.read_bytes()) == race
    with pytest.raises(ConflictError, match="revision changed"):
        author_time_trial(workspace, MoveCheckpoint(operation="move", **params))
    with pytest.raises(ConflictError, match="already differ"):
        _create(workspace)

    pack = PackTrial(**IDENTITY, operation="pack", expected_revision=moved["revision"])
    artifact = author_time_trial(workspace, pack).data["artifact"]
    assert artifact == author_time_trial(workspace, pack).data["artifact"]
    output = Path(artifact["path"])
    assert hashlib.sha256(output.read_bytes()).hexdigest() == artifact["sha256"]
    with zipfile.ZipFile(output) as archive:
        assert archive.testzip() is None
        assert json.loads(archive.read(inspect.race_path)) == race
        mission = json.loads(archive.read(f"{inspect.folder}/info.json"))
        config = mission["setupModules"]["vehicles"]["vehicles"][0]["configPath"]
        assert json.loads(archive.read(config))["parts"] == {"pickup_bedextra": "pickup_rollbar"}
        assert "vehicles/pickup/info_ridge_run.json" in archive.namelist()
        for path, digest in created["files"].items():
            if path != inspect.race_path:
                assert hashlib.sha256(archive.read(path)).hexdigest() == digest


def test_point_to_point_mission_has_retail_041_editor_defaults(tmp_path: Path) -> None:
    workspace = ModWorkspace(WorkspaceSettings(root=tmp_path))
    _create(workspace)
    trial = InspectTrial(**IDENTITY, operation="inspect")
    raw, _ = workspace.read_file(trial.mod_name, f"{trial.folder}/info.json")
    mission = json.loads(raw)
    assert mission["careerSetup"]["starsActive"] == {"justFinish": True}
    data = mission["missionTypeData"]
    assert data["startScreenText"] == ""
    assert data["canChangeLapAmount"] is True
    assert data["dynamicRewardsExponentForLaps"] == 1.0
    for tier, base, per_lap in (("bronze", 10, 40), ("silver", 8, 35), ("gold", 6, 30)):
        assert data[f"{tier}DynamicLapTimeBase"] == base
        assert data[f"{tier}DynamicLapTimePerLap"] == per_lap
    for action in ("flip", "recover"):
        assert data[f"allow{action.title()}"] is True
        assert data[f"{action}Limit"] == -1
        assert data[f"{action}Penalty"] == 5


def test_course_writers_reject_same_revision_after_another_write(tmp_path: Path) -> None:
    settings = WorkspaceSettings(root=tmp_path)
    first, second = ModWorkspace(settings), ModWorkspace(settings)
    created = _create(first)

    def move(ws: ModWorkspace, y: float) -> str:
        request = MoveCheckpoint(
            **IDENTITY,
            operation="move",
            checkpoint_id=2,
            position=(0, y, 10),
            expected_revision=created["revision"],
        )
        try:
            return author_time_trial(ws, request).message
        except ConflictError:
            return "conflict"

    with ThreadPoolExecutor(2) as pool:
        jobs = [pool.submit(move, first, 80), pool.submit(move, second, 90)]
    assert sorted(job.result() for job in jobs) == ["conflict", "move"]


def test_external_fields_and_unrelated_parts_survive_checkpoint_edit(tmp_path: Path) -> None:
    workspace = ModWorkspace(WorkspaceSettings(root=tmp_path))
    created = _create(workspace)
    trial = InspectTrial(**IDENTITY, operation="inspect")
    content, _ = workspace.read_file(trial.mod_name, trial.race_path)
    race = json.loads(content)
    race["extra"] = {"author_note": "retain"}
    race["pathnodes"][1]["mode"] = "navgraph"
    revision = workspace.write_file(
        ModFileWrite(
            mod_name=trial.mod_name,
            path=trial.race_path,
            content=json.dumps(race),
            expected_sha256=created["revision"],
        )
    ).sha256
    params = {
        **IDENTITY,
        "operation": "move",
        "position": [0, 80, 10],
        "expected_revision": revision,
    }
    with pytest.raises(WorkspaceError, match="navgraph"):
        author_time_trial(workspace, MoveCheckpoint(checkpoint_id=1, **params))
    with pytest.raises(WorkspaceError, match="visible"):
        author_time_trial(workspace, MoveCheckpoint(checkpoint_id=race["startNode"], **params))
    author_time_trial(workspace, MoveCheckpoint(checkpoint_id=2, **params))
    race["pathnodes"][2]["pos"] = [0, 80, 10]
    content, _ = workspace.read_file(trial.mod_name, trial.race_path)
    assert json.loads(content) == race


def test_package_rejects_disconnected_checkpoint_links(tmp_path: Path) -> None:
    workspace = ModWorkspace(WorkspaceSettings(root=tmp_path))
    created = _create(workspace)
    trial = InspectTrial(**IDENTITY, operation="inspect")
    content, _ = workspace.read_file(trial.mod_name, trial.race_path)
    race = json.loads(content)
    race["segments"][1]["to"] = 3
    revision = workspace.write_file(
        ModFileWrite(
            mod_name=trial.mod_name,
            path=trial.race_path,
            content=json.dumps(race),
            expected_sha256=created["revision"],
        )
    ).sha256
    with pytest.raises(WorkspaceError, match="connect every node"):
        author_time_trial(
            workspace, PackTrial(**IDENTITY, operation="pack", expected_revision=revision)
        )


@pytest.mark.asyncio
async def test_fork_mcp_tool_returns_structured_course_result(tmp_path: Path) -> None:
    settings = Settings(workspace=WorkspaceSettings(root=tmp_path))
    mcp, _ = create_mcp_server(settings)
    async with create_connected_server_and_client_session(mcp._mcp_server) as session:
        reply = await session.call_tool(
            "mod_time_trial",
            {
                "request": {
                    "operation": "create",
                    **IDENTITY,
                    "course": _course().model_dump(mode="json"),
                }
            },
        )
    assert not reply.isError
    assert reply.structuredContent is not None
    assert reply.structuredContent["data"]["mission_id"] == "utah/timeTrial/ridge_run"
