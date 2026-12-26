"""The plugin's tools: setup, the confirm-first rule, and building with a stand-in engine."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path

import pytest
from fastmcp import Client

from thinktocad import engine
from thinktocad.mcp.server import MAKER_TOOLS, build_server
from thinktocad.tools import maker
from thinktocad.tools.registry import REGISTRY

ROOT = Path(__file__).resolve().parent.parent
CODE = "import build123d as bd\n\ndef box():\n    return bd.Box(10, 20, 30)\n"
GOOD = {"project": "Test Box", "brief": "A box.", "user_confirmed": True, "code": CODE, "parts": ["box"]}


@pytest.fixture(autouse=True)
def own_home(tmp_path, monkeypatch):
    monkeypatch.setenv("THINKTOCAD_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("THINKTOCAD_OUTPUT", str(tmp_path / "work"))


@pytest.fixture
def fake_engine(monkeypatch):
    """Answers like the engine does, so the tool's own logic is tested without 700 MB."""
    size = [10.0, 20.0, 30.0]

    def run(args, cwd=None, timeout=0):
        out, code = "", 0
        if args[0] == "run":
            out = "".join("TTC " + json.dumps({
                "part": p, "id": p, "view": "http://x", "valid": True, "solids": 1,
                "volume_cm3": 6.0, "size_mm": size}) + "\n" for p in run.parts)
        elif args[1] in ("export", "snapshot"):
            Path(args[3]).write_bytes(b"\x89PNG\r\n\x1a\n")
        elif args[1] == "interference":
            code = 1
        return subprocess.CompletedProcess(args, code, out, "")

    run.parts = ["box"]
    monkeypatch.setattr(engine, "ready", lambda: True)
    monkeypatch.setattr(engine, "run", run)
    monkeypatch.setattr(engine, "run_json", lambda args, timeout=0: {"findings": []})
    return run


def test_plugin_shows_only_the_maker_tools():
    async def go():
        async with Client(build_server(mode="maker")) as client:
            return [t.name for t in await client.list_tools()]

    assert sorted(asyncio.run(go())) == sorted(MAKER_TOOLS)


def test_nothing_is_built_before_the_user_says_yes(fake_engine):
    got = REGISTRY.execute("build_design", **{**GOOD, "user_confirmed": False})
    assert got["error"]["code"] == "APPROVAL_REQUIRED"


@pytest.mark.parametrize(
    "change",
    [{"parts": ["lid"]}, {"parts": []}, {"parts": ["box", "box"]}, {"parts": ["../x"]},
     {"code": CODE + "import subprocess\n"}, {"project": "!!"}],
)
def test_bad_requests_are_refused(fake_engine, change):
    assert not REGISTRY.execute("build_design", **{**GOOD, **change})["ok"]


def test_build_reports_files_and_keeps_history(fake_engine, tmp_path):
    first = REGISTRY.execute("build_design", **GOOD)["data"]
    assert first["ok_to_show"] and Path(first["parts"][0]["step"]).is_file()
    assert Path(first["folder"]) == tmp_path / "work" / "thinktocad-parts" / "test-box"
    second = REGISTRY.execute("build_design", **GOOD, expected_size_mm={"box": [10, 20, 31]})["data"]
    assert not second["ok_to_show"] and "expected" in second["problems"][0]
    assert (Path(second["folder"]) / "history" / "model_1.py").is_file()


def test_overlapping_assembly_is_a_problem(fake_engine):
    fake_engine.parts = ["box", "assembly"]
    code = CODE + "\ndef assembly():\n    return {'box': box()}\n"
    got = REGISTRY.execute("build_design", **{**GOOD, "code": code})["data"]
    assert not got["ok_to_show"] and "overlap" in got["problems"][0]


def test_missing_engine_says_what_to_do():
    assert REGISTRY.execute("setup")["data"]["engine"] == "missing"
    got = REGISTRY.execute("build_design", **GOOD)
    assert "setup" in got["error"]["suggested_fix"]


def test_pictures_reach_the_client_as_images(fake_engine):
    async def go():
        async with Client(build_server(mode="maker")) as client:
            return (await client.call_tool("build_design", GOOD)).content

    assert [c.type for c in asyncio.run(go())] == ["text", "image"]


def test_plugin_files_agree():
    plugin = json.loads((ROOT / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
    market = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text(encoding="utf-8"))
    assert market["plugins"][0]["name"] == plugin["name"]
    assert f'version = "{plugin["version"]}"' in (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    for skill in (ROOT / "skills").glob("*/SKILL.md"):
        assert skill.read_text(encoding="utf-8").startswith(f"---\nname: {skill.parent.name}\n")
    assert "build123d" in maker.RULES.read_text(encoding="utf-8")


@pytest.mark.skipif(not os.environ.get("THINKTOCAD_TEST_ENGINE"), reason="needs the CAD engine")
def test_real_engine_builds_a_box_and_lid(monkeypatch):
    monkeypatch.setenv("THINKTOCAD_HOME", os.environ["THINKTOCAD_TEST_ENGINE"])
    monkeypatch.setattr(maker.printers, "get", lambda name: None)
    code = CODE + (
        "\ndef lid():\n    return bd.Box(10, 20, 2)\n"
        "\ndef assembly():\n    return {'box': box(), 'lid': bd.Pos(0, 0, 16) * lid()}\n")
    got = REGISTRY.execute("build_design", **{
        **GOOD, "code": code, "parts": ["box", "lid"], "expected_size_mm": {"box": [10, 20, 30]}})
    assert got["ok"], got["error"]
    assert got["data"]["ok_to_show"], got["data"]["problems"]
    assert len(got["data"]["pictures"]) == 3
    broken = REGISTRY.execute("build_design", **{**GOOD, "code": CODE.replace("bd.Box(10", "bd.Bx(10")})
    assert "Bx" in broken["error"]["message"]
