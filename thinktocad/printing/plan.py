"""Build a print plan: filament, settings, orientation and slicer files for one part."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from . import mesh, slicers
from .presets import Presets, first, get_presets, match_filament, material_of

#: ThinkToCad defaults by how the part is used. These are our judgement, not test data.
#: Load-bearing is solid because the engine's strength check assumes a solid part.
USES: dict[str, dict[str, int]] = {
    "decorative": {"walls": 2, "infill": 10},
    "general": {"walls": 3, "infill": 15},
    "light_load": {"walls": 4, "infill": 30},
    "load_bearing": {"walls": 6, "infill": 100},
}

#: Published build heights that are lower than OrcaSlicer's preset (creality.com, 2026-12).
_HEIGHT_FIX = {"Creality Ender-3 V3 KE": 240.0}

#: Tensile strength lost when pulled across the layers (Prusament data sheets, 100% infill).
_Z_LOSS = {"PLA": 26, "PETG": 36}

_WARPS = {"ABS", "ASA", "PA", "PC"}
_NOTES = {
    "PLA": "Softens around 55-60 C: keep it out of hot cars, strong sun and off heaters.",
    "PETG": "Strings easily: dry the spool if you see hairs. Use glue stick on smooth PEI "
            "so it does not bond too hard.",
    "TPU": "Print slowly and feed the spool freely. Dry it first.",
    "ABS": "Needs an enclosure and ventilation; it warps and cracks on an open printer.",
    "ASA": "Needs an enclosure and ventilation; it warps and cracks on an open printer.",
}
#: Overhang area, in total, that prints acceptably without supports (our judgement).
SMALL_OVERHANG_MM2 = 35.0
WEAK_ALIGNMENT = 0.5  # |cos| between pull and layer normal above which layers carry the load


class PlanError(ValueError):
    """The request cannot be planned; the message says what to change."""


def _num(value: Any) -> float | None:
    match = re.match(r"-?\d+(?:\.\d+)?", str(first(value) if value is not None else ""))
    return float(match.group()) if match else None


def _volume(machine: dict) -> list[float]:
    points = [tuple(float(v) for v in p.split("x")) for p in machine.get("printable_area", [])]
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    height = float(first(machine.get("printable_height")) or 0)
    fixed = _HEIGHT_FIX.get(str(machine.get("printer_model")))
    return [max(xs) - min(xs), max(ys) - min(ys), min(height, fixed) if fixed else height]


def _cad(args: list[str]) -> dict | None:
    exe = shutil.which("cad")
    if not exe:
        return None
    try:
        done = subprocess.run(
            [exe, *args, "--json"], capture_output=True, check=False, text=True, encoding="utf-8",
            errors="replace", timeout=180, stdin=subprocess.DEVNULL,
        )
        return json.loads(done.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def to_stl(model: Path, work: Path) -> Path:
    if model.suffix.lower() == ".stl":
        return model
    if model.suffix.lower() not in (".step", ".stp"):
        raise PlanError("model must be an .stl or .step file")
    exe = shutil.which("cad")
    if not exe:
        raise PlanError("a STEP file needs text-to-cad's `cad` command; pass an STL instead")
    target = work / f"{model.stem}.stl"
    # Harmless when it already runs; STEP commands are refused without it.
    subprocess.run([exe, "server", "start"], capture_output=True, check=False, timeout=90,
                   stdin=subprocess.DEVNULL)
    subprocess.run(
        [exe, "step", "export", str(model), str(target), "--tolerance", "0.02"],
        capture_output=True, check=False, timeout=180, stdin=subprocess.DEVNULL,
    )
    if not target.is_file():
        raise PlanError("text-to-cad could not read this STEP file; run `cad server status` to see why")
    return target


def choose_orientation(
    candidates: list[dict], use: str, pull_axis: list[float] | None
) -> dict[str, Any]:
    """Pick the way up. Strength across layers outranks print convenience for loaded parts."""
    usable = [c for c in candidates if c.get("fits")]
    if not usable:
        raise PlanError("the part does not fit this printer in any orientation; split or scale it")
    unit = None
    if pull_axis:
        length = sum(v * v for v in pull_axis) ** 0.5
        if len(pull_axis) != 3 or not length:
            raise PlanError("pull_axis must be three numbers, e.g. [0, 0, 1]")
        unit = [v / length for v in pull_axis]
    # Row 3 of the rotation is the build direction, seen from the part's own axes.
    across = {
        id(c): abs(sum(c["rotation"][2][k] * unit[k] for k in range(3))) if unit else None
        for c in usable
    }
    pool = usable
    strong = [c for c in usable if unit and across[id(c)] <= WEAK_ALIGNMENT]
    if unit and use in ("light_load", "load_bearing") and strong:
        pool = strong
    best = min(pool, key=lambda c: c["score"])
    current = next((c for c in pool if c["orientation"] == "current_plus_z"), None)
    if current and current["score"] <= best["score"] + 0.05:
        best = current  # keep the designer's choice unless something is clearly better
    return {**best, "pull_across_layers": across[id(best)]}


def _describe(choice: dict) -> str:
    if choice["orientation"] == "current_plus_z":
        return "Print it exactly as the file is."
    turn = choice.get("rotate", "").replace("bd.Rot", "")
    return f"Turned {turn} degrees about X, Y, Z from the original model (already done in the files)."


def make_plan(
    model_path: str,
    printer: str,
    filament: str,
    use: str = "general",
    pull_axis: list[float] | None = None,
    nozzle_mm: float = 0.4,
    layer_height_mm: float = 0.2,
    nozzle_temp_c: int | None = None,
    bed_temp_c: int | None = None,
    walls: int | None = None,
    infill_percent: int | None = None,
    output_dir: str | None = None,
    slice_it: bool = True,
    presets: Presets | None = None,
) -> dict[str, Any]:
    model = Path(model_path).expanduser().resolve()
    if not model.is_file():
        raise PlanError(f"no such file: {model_path}")
    if use not in USES:
        raise PlanError(f"use must be one of {', '.join(USES)}")

    found = slicers.detect()
    orca = found.get("orca", {}).get("path")
    data = presets or get_presets(slicers.profiles_folder(orca))

    printers = data.find_printers(printer, nozzle_mm)
    if not printers:
        raise PlanError(f"no preset for printer {printer!r} with a {nozzle_mm} mm nozzle")
    vendor, printer_name = printers[0]
    machine = data.resolve(vendor, "machine", printer_name)

    rows = data.filaments(vendor, printer_name)
    match = match_filament(rows, filament)
    if not match["preset"]:
        raise PlanError(
            f"cannot tell the material from {filament!r}; say PLA, PETG, TPU, ABS or ASA"
        )
    spool = data.resolve(vendor, "filament", match["preset"])
    material = str(first(spool.get("filament_type")))

    process_name = _process(data, vendor, printer_name, machine, layer_height_mm)
    process = data.resolve(vendor, "process", process_name)

    warnings: list[str] = []
    questions: list[str] = []
    if match["match"] == "generic" and material_of(filament) and not _is_generic(filament):
        warnings.append(
            f"No preset for {filament!r}. These are generic {material} values, not the maker's: "
            "use the temperatures printed on your spool if they differ."
        )
    elif match["match"] == "brand_other":
        warnings.append(
            f"The closest preset is {match['preset']!r}, which may be a different product from "
            f"{filament!r}. Check it against the spool label."
        )

    volume = _volume(machine)
    low, high = _num(spool.get("nozzle_temperature_range_low")), _num(
        spool.get("nozzle_temperature_range_high"))
    own_range = _range_is_own(data, vendor, match["preset"])
    nozzle = nozzle_temp_c or int(_num(spool["nozzle_temperature"]) or 0)
    nozzle_first = nozzle_temp_c or int(_num(spool["nozzle_temperature_initial_layer"]) or nozzle)
    plate = "textured_plate_temp" if spool.get("textured_plate_temp") else "hot_plate_temp"
    bed = bed_temp_c or int(_num(spool[plate]) or 0)
    bed_first = bed_temp_c or int(_num(spool.get(f"{plate}_initial_layer")) or bed)
    if low and high and not low <= nozzle <= high:
        warnings.append(f"{nozzle} C is outside the preset's {low:.0f}-{high:.0f} C range.")

    with tempfile.TemporaryDirectory(prefix="ttc_") as scratch:
        stl = to_stl(model, Path(scratch))
        triangles = mesh.read_stl(stl)
        orientation, ranked = _orient(stl, material, volume, use, pull_axis)
        turned = mesh.rotate_to_bed(triangles, orientation["rotation"])
        out = Path(output_dir).expanduser().resolve() if output_dir else model.parent / "print"
        out.mkdir(parents=True, exist_ok=True)
        part = out / f"{model.stem}_print.stl"
        mesh.write_stl(part, turned)
    dims = mesh.size(turned)
    if any(d > v for d, v in zip(dims, volume)):
        raise PlanError(f"the part is {dims} mm but the printer holds {volume} mm")

    # The exact STEP judges round holes properly; a mesh reads their crowns as overhangs.
    exact = model.suffix.lower() != ".stl" and orientation["orientation"] == "current_plus_z"
    source = ["step", "dfm", str(model), "--process", "printing"] if exact else ["stl", "dfm", str(part)]
    checked = _cad([
        *source, "--technology", "fdm", "--nozzle", str(nozzle_mm),
        "--build-volume", "x".join(f"{v:g}" for v in volume),
    ]) if ranked else None
    supports, support_note = _supports(checked)
    if not ranked:
        warnings.append("text-to-cad's `cad` is not available, so orientation and overhangs "
                        "were not analysed. The part is left as it was designed.")
    elif checked:
        found_issues = [f["message"] for f in checked.get("findings", [])
                        if f.get("severity") in ("error", "warning")
                        and f.get("code") != "printing.overhang_angle"]  # covered by supports
        warnings += list(dict.fromkeys(found_issues))[:5]

    level = USES[use]
    walls = walls or level["walls"]
    infill = infill_percent if infill_percent is not None else level["infill"]
    foot = max(min(dims[0], dims[1]), 0.1)
    brim = material in _WARPS or dims[2] / foot > 4
    if use == "load_bearing":
        warnings.append("Load-bearing: test it with more than the real load before relying on it. "
                        "Plastic also sags slowly under constant load.")
        if infill < 100:
            warnings.append("A strength check that assumes a solid part does not apply below 100% infill.")
    if use in ("light_load", "load_bearing") and not pull_axis:
        questions.append("Which direction does the load pull or bend the part? Layers must not "
                         "be pulled apart, and orientation was chosen without knowing this.")
    across = orientation.get("pull_across_layers")
    if across is not None and across > WEAK_ALIGNMENT:
        loss = _Z_LOSS.get(material)
        warnings.append(
            "The load pulls the layers apart in this orientation" + (
                f"; {material} is about {loss}% weaker that way in Prusament's tests." if loss else "."))
    if material in _NOTES:
        warnings.append(_NOTES[material])

    nozzle_key = {"nozzle_temperature": [str(nozzle)], "nozzle_temperature_initial_layer": [str(nozzle_first)]}
    spool.update(nozzle_key)
    for kind in ("hot_plate_temp", "textured_plate_temp"):
        spool[kind] = [str(bed)]
        spool[f"{kind}_initial_layer"] = [str(bed_first)]
    spool["compatible_printers"] = [printer_name]
    process.update({
        "compatible_printers": [printer_name], "wall_loops": str(walls),
        "sparse_infill_density": f"{infill}%", "enable_support": "1" if supports else "0",
        "brim_type": "outer_only" if brim else "no_brim", "brim_width": "5" if brim else "0",
        "curr_bed_type": "Textured PEI Plate",
    })
    if supports:
        process["support_type"] = "tree(auto)"
    machine["printable_height"] = f"{volume[2]:g}"

    settings = {
        "nozzle_temp_c": nozzle, "nozzle_temp_first_layer_c": nozzle_first,
        "nozzle_temp_range_c": [low, high] if own_range else None,
        "bed_temp_c": bed, "bed_temp_first_layer_c": bed_first,
        "layer_height_mm": _num(process.get("layer_height")),
        "first_layer_height_mm": _num(process.get("initial_layer_print_height")),
        "walls": walls, "infill_percent": infill,
        "infill_pattern": process.get("sparse_infill_pattern"),
        "top_layers": _num(process.get("top_shell_layers")),
        "bottom_layers": _num(process.get("bottom_shell_layers")),
        "outer_wall_speed_mm_s": _num(process.get("outer_wall_speed")),
        "inner_wall_speed_mm_s": _num(process.get("inner_wall_speed")),
        "infill_speed_mm_s": _num(process.get("sparse_infill_speed")),
        "first_layer_speed_mm_s": _num(process.get("initial_layer_speed")),
        "fan_percent": [_num(spool.get("fan_min_speed")), _num(spool.get("fan_max_speed"))],
        "fan_off_first_layers": _num(spool.get("close_fan_the_first_x_layers")),
        "flow_ratio": _num(spool.get("filament_flow_ratio")),
        "max_flow_mm3_s": _num(spool.get("filament_max_volumetric_speed")),
        "retraction_mm": _num(spool.get("filament_retraction_length")) or _num(machine.get("retraction_length")),
        "supports": "tree" if supports else "none", "brim_mm": 5 if brim else 0,
        "scale_percent": 100,
    }

    files: dict[str, str | None] = {"part": str(part), "project": None, "gcode": None}
    estimate = None
    if orca:
        made = slicers.run_orca(orca, part, out, machine, process, spool, slice_it=slice_it)
        files["project"] = str(made["project"]) if made["project"] else None
        files["gcode"] = str(made["gcode"]) if made["gcode"] else None
        if made["error"]:
            warnings.append(made["error"])
        if made["gcode"]:
            estimate = _verify(Path(made["gcode"]), settings, warnings)
    else:
        warnings.append("OrcaSlicer was not found, so no slicer project was made. Type the "
                        "settings below into your slicer, or install OrcaSlicer (free).")

    plan = {
        "printer": printer_name, "build_volume_mm": volume,
        "filament": {"asked": filament, "preset": match["preset"], "match": match["match"],
                     "material": material, "other_options": match["options"],
                     "source": "OrcaSlicer presets"},
        "use": use, "size_mm": dims,
        "orientation": {"instruction": _describe(orientation), "height_mm": dims[2],
                        "pull_across_layers": across, "supports": support_note},
        "settings": settings, "estimate": estimate, "files": files,
        "slicers_found": {k: v["name"] for k, v in found.items()},
        "questions": questions, "warnings": warnings,
    }
    sheet = out / f"{model.stem}_settings.md"
    sheet.write_text(render(plan), encoding="utf-8")
    files["settings_sheet"] = str(sheet)
    return plan


def _is_generic(query: str) -> bool:
    words = re.findall(r"[a-z]+", query.lower())
    return all(w in ("generic", "filament", "standard", "basic") or material_of(w) for w in words)


def _range_is_own(data: Presets, vendor: str, preset: str) -> bool:
    """False when the range is just the material family's default, so we do not quote it."""
    owner = data.defined_by(vendor, preset, "nozzle_temperature_range_low")
    return bool(owner) and not owner.startswith("fdm_filament_")


def _process(data: Presets, vendor: str, printer: str, machine: dict, height: float) -> str:
    options = []
    for name, own in data.load(vendor, "process").items():
        if own.get("instantiation") != "true":
            continue
        full = data.resolve(vendor, "process", name)
        if printer in (full.get("compatible_printers") or []):
            gap = abs((_num(full.get("layer_height")) or 0) - height)
            options.append((round(gap, 4), name != machine.get("default_print_profile"), name))
    if not options:
        raise PlanError(f"no print profile for {printer}")
    return min(options)[2]


def _orient(
    stl: Path, material: str, volume: list[float], use: str, pull: list[float] | None
) -> tuple[dict, bool]:
    result = _cad([
        "stl", "dfm", str(stl), "--technology", "fdm", "--candidates",
        "--build-volume", "x".join(f"{v:g}" for v in volume),
    ])
    options = ((result or {}).get("measurements") or {}).get("orientations", {}).get("candidates")
    if options:
        return choose_orientation(options, use, pull), True
    identity = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
    fake = {"orientation": "current_plus_z", "rotation": identity, "fits": True, "score": 0.0}
    return choose_orientation([fake], use, pull), False


def _supports(checked: dict | None) -> tuple[bool, str]:
    if not checked:
        return False, "not analysed"
    hanging = checked.get("measurements", {}).get("overhangs", {})
    area = hanging.get("down_facing_area_below_limit_mm2")
    if area is None:
        return False, "not analysed"
    if area > SMALL_OVERHANG_MM2:
        return True, f"on, for about {area:.0f} mm2 of overhang (look at the preview; remove any inside holes)"
    if area > 1:
        return False, f"not needed ({area:.0f} mm2 of small overhangs may look slightly rough)"
    return False, "not needed"


def _verify(gcode: Path, settings: dict, warnings: list[str]) -> dict[str, Any]:
    """Read the sliced file back: what the slicer used, not what we asked for."""
    got = slicers.read_gcode(gcode)
    wanted = {
        "nozzle_temperature": settings["nozzle_temp_c"], "wall_loops": settings["walls"],
        "textured_plate_temp": settings["bed_temp_c"],
        "sparse_infill_density": settings["infill_percent"],
        "layer_height": settings["layer_height_mm"],
    }
    wrong = [k for k, v in wanted.items() if _num(got.get(k)) != float(v)]
    if wrong:
        warnings.append(f"The sliced file does not match the plan for: {', '.join(wrong)}. "
                        "Do not print it.")
    return {
        "time": got.get("estimated printing time (normal mode)"),
        "filament_g": _num(got.get("total filament used [g]")),
        "settings_confirmed_in_gcode": not wrong,
    }


def render(plan: dict[str, Any]) -> str:
    """The sheet a person follows at the printer."""
    s, f = plan["settings"], plan["filament"]
    quality = {"exact": "preset for this filament", "brand_other": "closest preset, check the spool",
               "generic": f"generic {f['material']} values, check the spool"}[f["match"]]
    span = s["nozzle_temp_range_c"]
    nozzle = f"{s['nozzle_temp_c']} C (first layer {s['nozzle_temp_first_layer_c']} C)"
    if span:
        nozzle += f", range {span[0]:.0f}-{span[1]:.0f} C"
    speed = (f"outer wall {s['outer_wall_speed_mm_s']}, inner wall {s['inner_wall_speed_mm_s']}, "
             f"infill {s['infill_speed_mm_s']}, first layer {s['first_layer_speed_mm_s']} mm/s")
    low_fan, high_fan = s["fan_percent"]
    fan = f"{high_fan:g}%" if low_fan == high_fan else f"{low_fan:g}-{high_fan:g}%"
    fan += f", off for the first {s['fan_off_first_layers']:g} layer(s)"
    rows = [
        ("Nozzle temperature", nozzle),
        ("Bed temperature", f"{s['bed_temp_c']} C (first layer {s['bed_temp_first_layer_c']} C)"),
        ("Layer height", f"{s['layer_height_mm']} mm (first {s['first_layer_height_mm']} mm)"),
        ("Walls", s["walls"]), ("Infill", f"{s['infill_percent']}% {s['infill_pattern']}"),
        ("Top / bottom layers", f"{s['top_layers']:g} / {s['bottom_layers']:g}"),
        ("Speed", speed), ("Cooling fan", fan),
        ("Flow ratio", s["flow_ratio"]), ("Max flow", f"{s['max_flow_mm3_s']} mm3/s"),
        ("Retraction", f"{s['retraction_mm']} mm"),
        ("Supports", s["supports"]), ("Brim", f"{s['brim_mm']} mm" if s["brim_mm"] else "none"),
        ("Scale", "100% (never scale to fix a fit)"),
    ]
    x, y, z = plan["size_mm"]
    lines = [
        "# Print settings", "", f"**Printer:** {plan['printer']}  ",
        f"**Filament:** {f['asked']} ({f['preset']}: {quality})  ",
        f"**Size on the bed:** {x:g} x {y:g} x {z:g} mm tall", "", "## Orientation", "",
        f"{plan['orientation']['instruction']} It stands {z:g} mm tall. Supports: {plan['orientation']['supports']}.",
        "", "## Settings", "",
        "| Setting | Value |", "|---|---|", *(f"| {k} | {v} |" for k, v in rows), "",
    ]
    if plan["estimate"]:
        e = plan["estimate"]
        lines += [f"**Estimate:** {e['time']}, {e['filament_g']:g} g of filament.", ""]
    if plan["questions"]:
        lines += ["## Please answer first", "", *(f"- {q}" for q in plan["questions"]), ""]
    lines += ["## Before you print", "", *(f"- {w}" for w in plan["warnings"]),
              "- Watch the first layer. Stop if it does not stick.", ""]
    return "\n".join(lines)
