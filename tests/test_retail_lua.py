"""Optional engine-free Lua execution for the packaged control lease."""

import shutil
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent / "src/beamng_mcp/assets/rai_session"


def test_packaged_lua() -> None:
    compiler = shutil.which("luac")
    if not compiler:
        pytest.skip("Lua compiler unavailable")
    files = sorted(ROOT.rglob("*.lua"))
    assert len(files) >= 8
    for path in files:
        subprocess.run([compiler, "-p", str(path)], check=True, timeout=5)  # noqa: S603


def test_vehicle_and_engine_handoffs() -> None:
    lua = shutil.which("lua")
    if not lua:
        pytest.skip("Lua interpreter unavailable")
    subprocess.run(  # noqa: S603
        [lua, str(HERE / "retail_session.lua"), str(ROOT)], check=True, timeout=8
    )
