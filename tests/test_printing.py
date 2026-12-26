"""Print planning: preset lookup, orientation, settings and hand-off. No slicer needed."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from thinktocad.printing import mesh, plan, slicers
from thinktocad.printing.presets import Presets, match_filament, material_of

PRINTER = "Creality Ender-3 V3 KE 0.4 nozzle"
IDENTITY = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
UPRIGHT = [[1.0, 0.0, 0.0], [0.0, 0.0, -1.0], [0.0, 1.0, 0.0]]


@pytest.fixture
def presets(tmp_path):
    """A tiny made-up preset tree with OrcaSlicer's structure (their files are AGPL)."""
    root = tmp_path / "profiles"

    def put(path, **data):
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps(data), encoding="utf-8")

    put(f"Creality/machine/{PRINTER}.json", name=PRINTER, printer_model="Creality Ender-3 V3 KE",
        printable_area=["0x0", "220x0", "220x220", "0x220"], printable_height="245",
        default_print_profile="0.20mm Std", retraction_length=["0.5"])
    for height in ("0.12", "0.20"):
        put(f"Creality/process/{height}.json", name=f"{height}mm Std", instantiation="true",
            layer_height=height, initial_layer_print_height="0.2", compatible_printers=[PRINTER],
            top_shell_layers="4", bottom_shell_layers="3", outer_wall_speed="200",
            inner_wall_speed="300", sparse_infill_speed="300", initial_layer_speed="50")
    lib = "OrcaFilamentLibrary/filament"
    put(f"{lib}/base.json", name="fdm_filament_pla", filament_type=["PLA"], instantiation="false",
        nozzle_temperature=["215"], nozzle_temperature_initial_layer=["220"],
        nozzle_temperature_range_low=["190"], nozzle_temperature_range_high=["230"],
        hot_plate_temp=["55"], textured_plate_temp=["55"], fan_min_speed=["100"],
        fan_max_speed=["100"], close_fan_the_first_x_layers=["1"], filament_flow_ratio=["0.98"],
        filament_max_volumetric_speed=["12"])
    for name, brand in (("eSUN PLA+", "eSUN"), ("eSUN PLA-Basic", "eSUN"), ("Generic PLA", "Generic")):
        put(f"{lib}/{name}.json", name=f"{name} @System", inherits="fdm_filament_pla",
            instantiation="true", filament_vendor=[brand])
    put(f"{lib}/other.json", name="Acme PLA @Other", inherits="fdm_filament_pla",
        instantiation="true", filament_vendor=["Acme"], compatible_printers=["Another printer"])
    return Presets(root)


@pytest.fixture
def box(tmp_path):
    """A 10 x 20 x 30 mm box as an STL."""
    x, y, z = 10.0, 20.0, 30.0
    c = [(i & 1 and x or 0.0, i & 2 and y or 0.0, i & 4 and z or 0.0) for i in range(8)]
    quads = [(0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4), (2, 6, 7, 3), (0, 4, 6, 2), (1, 3, 7, 5)]
    tris = [t for a, b, d, e in quads for t in ((c[a], c[b], c[d]), (c[a], c[d], c[e]))]
    path = tmp_path / "box.stl"
    mesh.write_stl(path, tris)
    return path


@pytest.fixture
def no_tools(monkeypatch):
    monkeypatch.setattr(slicers, "detect", dict)
    monkeypatch.setattr(plan, "_cad", lambda args: None)


@pytest.mark.parametrize(
    ("asked", "match", "name"),
    [
        ("eSUN PLA+", "exact", "eSUN PLA+ @System"),
        ("esun pla basic", "exact", "eSUN PLA-Basic @System"),
        ("eSUN PLA", "brand_other", None),
        ("WOL3D PLA", "generic", "Generic PLA @System"),
        ("PLA", "generic", "Generic PLA @System"),
        ("generic PLA", "generic", "Generic PLA @System"),
        ("mystery roll", "none", None),
    ],
)
def test_filament_match_is_honest(presets, asked, match, name):
    got = match_filament(presets.filaments("Creality", PRINTER), asked)
    assert got["match"] == match
    if name:
        assert got["preset"] == name


def test_unknown_brand_gets_no_unrelated_options(presets):
    assert match_filament(presets.filaments("Creality", PRINTER), "WOL3D PLA")["options"] == []


def test_presets_for_other_printers_are_hidden(presets):
    names = [r["name"] for r in presets.filaments("Creality", PRINTER)]
    assert "Acme PLA @Other" not in names


def test_printer_lookup_and_materials(presets):
    assert presets.find_printers("ender 3 v3 ke") == [("Creality", PRINTER)]
    assert presets.find_printers("Ender3 V3 KE", 0.6) == []
    assert material_of("nylon") == "PA" and material_of("CR-PETG") == "PETG"


def _candidate(name, rotation, score):
    return {"orientation": name, "rotation": rotation, "score": score, "fits": True, "rotate": "x"}


def test_strength_beats_convenience_only_for_loaded_parts():
    options = [_candidate("current_plus_z", IDENTITY, 0.1), _candidate("up", UPRIGHT, 0.6)]
    pull = [0, 0, 1]  # along the build direction of the easy orientation
    assert plan.choose_orientation(options, "general", pull)["orientation"] == "current_plus_z"
    strong = plan.choose_orientation(options, "load_bearing", pull)
    assert strong["orientation"] == "up" and strong["pull_across_layers"] == 0


def test_does_not_fit_is_an_error():
    options = [{**_candidate("current_plus_z", IDENTITY, 0.1), "fits": False}]
    with pytest.raises(plan.PlanError, match="does not fit"):
        plan.choose_orientation(options, "general", None)


def test_plan_without_slicer_still_gives_settings(presets, box, no_tools):
    got = plan.make_plan(str(box), "Ender 3 V3 KE", "eSUN PLA+", presets=presets)
    s = got["settings"]
    assert (s["nozzle_temp_c"], s["nozzle_temp_first_layer_c"], s["bed_temp_c"]) == (215, 220, 55)
    assert s["walls"] == 3 and s["infill_percent"] == 15 and s["layer_height_mm"] == 0.2
    assert got["build_volume_mm"] == [220, 220, 240]  # creality.com, not the preset's 245
    assert s["nozzle_temp_range_c"] is None  # a family default is not quoted as the brand's
    assert got["files"]["project"] is None
    assert any("OrcaSlicer was not found" in w for w in got["warnings"])
    sheet = Path(got["files"]["settings_sheet"]).read_text(encoding="utf-8")
    assert "215 C (first layer 220 C)" in sheet and "Orientation" in sheet


def test_spool_label_wins_and_unknown_brand_is_flagged(presets, box, no_tools):
    got = plan.make_plan(str(box), "Ender 3 V3 KE", "WOL3D PLA", nozzle_temp_c=205, bed_temp_c=50,
                         presets=presets)
    assert got["settings"]["nozzle_temp_c"] == got["settings"]["nozzle_temp_first_layer_c"] == 205
    assert got["settings"]["bed_temp_c"] == 50
    assert any("generic PLA values" in w for w in got["warnings"])


def test_load_bearing_is_solid_and_asks_for_the_load_direction(presets, box, no_tools):
    got = plan.make_plan(str(box), "Ender 3 V3 KE", "PLA", use="load_bearing", presets=presets)
    assert got["settings"]["infill_percent"] == 100 and got["questions"]
    crossed = plan.make_plan(str(box), "Ender 3 V3 KE", "PLA", use="load_bearing",
                             pull_axis=[0, 0, 1], presets=presets)
    assert any("26% weaker" in w for w in crossed["warnings"])


def test_too_big_and_bad_input(presets, box, no_tools, tmp_path):
    big = tmp_path / "big.stl"
    mesh.write_stl(big, [tuple(tuple(v * 20 for v in p) for p in t) for t in mesh.read_stl(box)])
    with pytest.raises(plan.PlanError, match="printer holds"):
        plan.make_plan(str(big), "Ender 3 V3 KE", "PLA", presets=presets)
    with pytest.raises(plan.PlanError, match="use must be"):
        plan.make_plan(str(box), "Ender 3 V3 KE", "PLA", use="strong", presets=presets)


def test_gcode_mismatch_is_reported(tmp_path):
    gcode = tmp_path / "p.gcode"
    gcode.write_text("; nozzle_temperature = 215\n; wall_loops = 2\n; textured_plate_temp = 55\n"
                     "; sparse_infill_density = 15%\n; layer_height = 0.2\n"
                     "; estimated printing time (normal mode) = 5m\n; total filament used [g] = 1.5\n")
    warnings: list[str] = []
    settings = {"nozzle_temp_c": 215, "walls": 6, "bed_temp_c": 55, "infill_percent": 15,
                "layer_height_mm": 0.2}
    got = plan._verify(gcode, settings, warnings)
    assert not got["settings_confirmed_in_gcode"] and "wall_loops" in warnings[0]
    assert got["time"] == "5m" and got["filament_g"] == 1.5


def test_rotation_puts_the_part_on_the_bed(box):
    turned = mesh.rotate_to_bed(mesh.read_stl(box), UPRIGHT)
    assert mesh.size(turned) == [10, 30, 20]
    assert min(p[2] for t in turned for p in t) == 0


@pytest.mark.skipif(not os.environ.get("THINKTOCAD_ORCA"), reason="needs OrcaSlicer")
def test_real_slicer_project_holds_settings_and_no_user_path(box, tmp_path, monkeypatch):
    import zipfile

    monkeypatch.setattr(plan, "_cad", lambda args: None)
    got = plan.make_plan(str(box), "Ender 3 V3 KE", "eSUN PLA+", use="load_bearing",
                         output_dir=str(tmp_path / "out"))
    assert got["estimate"]["settings_confirmed_in_gcode"], got["warnings"]
    with zipfile.ZipFile(got["files"]["project"]) as project:
        config = json.loads(project.read("Metadata/project_settings.config"))
        everything = " ".join(project.namelist()) + "".join(
            project.read(n).decode("utf-8", "replace") for n in project.namelist())
    assert config["wall_loops"] == "6" and config["sparse_infill_density"] == "100%"
    assert Path.home().name not in everything
