"""Build a print plan: filament, settings, orientation and slicer files for one part."""
from __future__ import annotations

import math
import re
import tempfile
from pathlib import Path
from typing import Any

from .. import engine
from . import mesh, printers, slicers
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
#: OrcaSlicer's own values for settings a preset leaves out.
_SLICER_DEFAULTS = {
    "layer_height": "0.2", "initial_layer_print_height": "0.2",
    "top_shell_layers": "4", "bottom_shell_layers": "3",
}
WEAK_ALIGNMENT = 0.5  # |cos| between pull and layer normal above which layers carry the load


class PlanError(ValueError):
    """The request cannot be planned; the message says what to change."""


def _num(value: Any) -> float | None:
    match = re.match(r"-?\d+(?:\.\d+)?", str(first(value) if value is not None else ""))
    return float(match.group()) if match else None


def _area(machine: dict) -> list[str]:
    """Bed corners; some presets hold them as one comma-separated string."""
    area = machine.get("printable_area") or []
    return [p for item in ([area] if isinstance(area, str) else area) for p in item.split(",") if p]


def _volume(machine: dict) -> list[float]:
    points = [tuple(float(v) for v in p.split("x")) for p in _area(machine)]
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    height = float(first(machine.get("printable_height")) or 0)
    fixed = _HEIGHT_FIX.get(str(machine.get("printer_model")))
    return [max(xs) - min(xs), max(ys) - min(ys), min(height, fixed) if fixed else height]


def find_printer_preset(printer: str, nozzle_mm: float, data: Presets | None = None) -> dict[str, Any]:
    """Printer lookup plus its build volume."""
    data = data or load_presets()
    found = data.find_printer(printer, nozzle_mm)
    found["build_volume_mm"] = None
    if found["preset"]:
        found["build_volume_mm"] = _volume(data.resolve(found["vendor"], "machine", found["preset"]))
    return found


def load_presets() -> Presets:
    orca = slicers.detect().get("orca", {}).get("path")
    return get_presets(slicers.profiles_folder(orca))


def filament_rows(data: Presets, printer: str | None, nozzle_mm: float) -> tuple[str, list[dict]]:
    """The printer's display name and the filament presets that suit it."""
    chosen = _pick_printer(data, printer, nozzle_mm)
    return chosen["name"], data.filaments(chosen["vendor"], chosen["preset"])


def _pick_printer(data: Presets, printer: str | None, nozzle_mm: float | None) -> dict[str, Any]:
    """The printer to plan for: a saved one, a listed one, or a custom one."""
    mine = printers.get(printer)
    if not printer and not mine:
        raise PlanError("which printer? None is saved yet")
    nozzle = nozzle_mm or (mine or {}).get("nozzle_mm") or 0.4
    if mine and mine.get("custom"):
        base = "MyMarlin" if nozzle == 0.4 else "MyKlipper"
        preset = f"{base} {nozzle:g} nozzle"
        if preset not in data.load("Custom", "machine"):
            raise PlanError(f"no general settings for a {nozzle:g} mm nozzle; use 0.2, 0.4, 0.6 or 0.8")
        return {"vendor": "Custom", "preset": preset, "name": mine["name"], "nozzle_mm": nozzle,
                "custom": mine}
    found = data.find_printer((mine or {}).get("name") or str(printer), nozzle)
    if found["match"] == "several":
        raise PlanError(f"{printer!r} could be any of: {', '.join(found['options'])}. Ask which one.")
    if found["match"] == "none":
        near = f" Similar names: {', '.join(found['options'])}." if found["options"] else ""
        raise PlanError(f"{printer!r} is not a listed printer.{near} For an unlisted printer, ask "
                        "for its build volume and top temperatures and use save_printer.")
    if not found["preset"]:
        raise PlanError(f"{found['name']} has no settings for a {nozzle:g} mm nozzle, only "
                        f"{', '.join(f'{n:g}' for n in found['nozzles_mm'])} mm")
    preset_nozzle = data.resolve(found["vendor"], "machine", found["preset"]).get("nozzle_diameter")
    return {**found, "nozzle_mm": _num(preset_nozzle) or nozzle, "custom": None}


def to_stl(model: Path, work: Path) -> Path:
    if model.suffix.lower() == ".stl":
        return model
    if model.suffix.lower() not in (".step", ".stp"):
        raise PlanError("model must be an .stl or .step file")
    target = work / f"{model.stem}.stl"
    try:
        engine.run(["step", "export", str(model), str(target), "--tolerance", "0.02"])
    except engine.EngineError as exc:
        raise PlanError(f"a STEP file cannot be read without the CAD engine: {exc}. An STL works.") from None
    if not target.is_file():
        raise PlanError("the CAD engine could not read this STEP file")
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
    printer: str | None,
    filament: str,
    use: str = "general",
    pull_axis: list[float] | None = None,
    nozzle_mm: float | None = None,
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
    chosen = _pick_printer(data, printer, nozzle_mm)
    vendor, printer_name, nozzle_mm = chosen["vendor"], chosen["preset"], chosen["nozzle_mm"]
    custom = chosen["custom"]
    machine = data.resolve(vendor, "machine", printer_name)

    rows = data.filaments(vendor, printer_name)
    match = match_filament(rows, filament)
    if not match["preset"]:
        raise PlanError(
            f"cannot tell the material from {filament!r}; say PLA, PETG, TPU, ABS or ASA"
        )
    spool = data.resolve(vendor, "filament", match["preset"])
    material = str(first(spool.get("filament_type")))

    warnings: list[str] = []
    process = _process(data, vendor, machine, layer_height_mm)
    no_profile = bool(custom) or process is None
    if process is None:
        process = data.resolve("Custom", "process", "0.20mm Standard @MyMarlin")
    process = {**_SLICER_DEFAULTS, **process}
    if abs((_num(process["layer_height"]) or 0) - layer_height_mm) > 0.021:
        warnings.append(f"This printer has no {layer_height_mm:g} mm profile; the closest is used.")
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

    volume = [float(v) for v in custom["build_volume_mm"]] if custom else _volume(machine)
    low, high = _num(spool.get("nozzle_temperature_range_low")), _num(
        spool.get("nozzle_temperature_range_high"))
    own_range = _range_is_own(data, vendor, match["preset"])
    nozzle = nozzle_temp_c or int(_num(spool["nozzle_temperature"]) or 0)
    nozzle_first = nozzle_temp_c or int(_num(spool["nozzle_temperature_initial_layer"]) or nozzle)
    plate = "textured_plate_temp" if spool.get("textured_plate_temp") else "hot_plate_temp"
    bed = bed_temp_c or int(_num(spool.get(plate)) or 0)
    bed_first = bed_temp_c or int(_num(spool.get(f"{plate}_initial_layer")) or bed)
    if low and high and not low <= nozzle <= high:
        warnings.append(f"{nozzle} C is outside the preset's {low:.0f}-{high:.0f} C range.")

    if custom:
        for label, value, top in (("nozzle", nozzle, custom.get("max_nozzle_c")),
                                  ("bed", bed, custom.get("max_bed_c"))):
            if top and value > top:
                raise PlanError(f"{filament} needs a {value} C {label}, but this printer stops at "
                                f"{top} C. Choose another filament.")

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
    round_bed = not custom and len(_area(machine)) > 8
    if any(d > v for d, v in zip(dims, volume)) or (
            round_bed and math.hypot(dims[0], dims[1]) > volume[0]):
        raise PlanError(f"the part is {dims} mm but the printer holds {volume} mm")

    # The exact STEP judges round holes properly; a mesh reads their crowns as overhangs.
    exact = model.suffix.lower() != ".stl" and orientation["orientation"] == "current_plus_z"
    source = ["step", "dfm", str(model), "--process", "printing"] if exact else ["stl", "dfm", str(part)]
    checked = engine.run_json([
        *source, "--technology", "fdm", "--nozzle", str(nozzle_mm),
        "--build-volume", "x".join(f"{v:g}" for v in volume),
    ]) if ranked else None
    supports, support_note = _supports(checked)
    if not ranked:
        warnings.append("The CAD engine is not installed, so orientation and overhangs "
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
    if no_profile:
        warnings.append(f"{chosen['name']} has no ready-made profile, so speeds are general ones and "
                        "no slicer project was made. Choose your printer in your slicer, open the "
                        "part file and enter these settings.")
    elif orca:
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
        "printer": f"{chosen['name']} ({nozzle_mm:g} mm nozzle)", "build_volume_mm": volume,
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


def _process(data: Presets, vendor: str, machine: dict, height: float) -> dict | None:
    """The printer's own print profile closest to the layer height, or None if it has none."""
    options = []
    for name, own in data.load(vendor, "process").items():
        if own.get("instantiation") != "true":
            continue
        full = {**_SLICER_DEFAULTS, **data.resolve(vendor, "process", name)}
        default = name == machine.get("default_print_profile")
        if default or data.suits(full, machine):
            gap = abs((_num(full["layer_height"]) or 0) - height)
            options.append((round(gap, 4), not default, name, full))
    return min(options, key=lambda o: o[:3])[3] if options else None


def _orient(
    stl: Path, material: str, volume: list[float], use: str, pull: list[float] | None
) -> tuple[dict, bool]:
    result = engine.run_json([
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
        "time": got.get("estimated printing time (normal mode)") or got.get("total estimated time"),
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
    speeds = [("outer wall", "outer_wall"), ("inner wall", "inner_wall"), ("infill", "infill"),
              ("first layer", "first_layer")]
    speed = ", ".join(f"{label} {s[f'{key}_speed_mm_s']:g}" for label, key in speeds
                      if s[f"{key}_speed_mm_s"]) + " mm/s"
    low_fan, high_fan = (v or 0 for v in s["fan_percent"])
    fan = f"{high_fan:g}%" if low_fan == high_fan else f"{low_fan:g}-{high_fan:g}%"
    fan += f", off for the first {s['fan_off_first_layers'] or 0:g} layer(s)"
    bed = f"{s['bed_temp_c']} C (first layer {s['bed_temp_first_layer_c']} C)"
    if not s["bed_temp_c"]:
        bed = "not in this printer's profile: use the one on the spool, if the bed heats"
    rows = [
        ("Nozzle temperature", nozzle),
        ("Bed temperature", bed),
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
        lines += [f"**Estimate:** {e['time'] or 'time unknown'}, {e['filament_g'] or '?'} g of filament.", ""]
    if plan["questions"]:
        lines += ["## Please answer first", "", *(f"- {q}" for q in plan["questions"]), ""]
    lines += ["## Before you print", "", *(f"- {w}" for w in plan["warnings"]),
              "- Watch the first layer. Stop if it does not stick.", ""]
    return "\n".join(lines)
