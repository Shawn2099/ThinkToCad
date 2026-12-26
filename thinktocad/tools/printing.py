"""Print tools: filament lookup, print plan, and opening the result in a slicer."""
from __future__ import annotations

import subprocess
from pathlib import Path

from ..printing import slicers
from ..printing.plan import PlanError, make_plan
from ..printing.presets import get_presets, match_filament
from .errors import ErrorCode, ToolError
from .registry import safe_tool


def _bad(message: str, fix: str | None = None) -> ToolError:
    return ToolError(ErrorCode.INVALID_ARGUMENT, message, suggested_fix=fix)


@safe_tool(side_effect="read", timeout_s=300, retryable=False)
def find_filament(printer: str, filament: str, nozzle_mm: float = 0.4) -> dict:
    """Look up which filament preset fits what the user has, before planning a print.

    "match" says how good it is: "exact", "brand_other" (same brand, maybe another product:
    ask the user which one from "options"), "generic" (brand unknown: ask for the
    temperatures on the spool label) or "none". The first call may download presets.

    Args:
        printer: printer name, e.g. "Ender 3 V3 KE".
        filament: brand and type as the user said it, e.g. "eSUN PLA+".
        nozzle_mm: nozzle diameter.
    """
    orca = slicers.detect().get("orca", {}).get("path")
    data = get_presets(slicers.profiles_folder(orca))
    printers = data.find_printers(printer, nozzle_mm)
    if not printers:
        raise _bad(f"no preset for printer {printer!r} with a {nozzle_mm} mm nozzle",
                   "check the printer's name and nozzle size")
    vendor, name = printers[0]
    rows = data.filaments(vendor, name)
    return {
        "printer": name, **match_filament(rows, filament),
        "brands": sorted({r["brand"] for r in rows if r["brand"]}),
    }


@safe_tool(side_effect="write", timeout_s=900, retryable=False)
def print_plan(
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
) -> dict:
    """Give everything needed to print a part: temperatures, settings, orientation, files.

    Writes the part turned the right way up, a settings sheet and, when OrcaSlicer is
    installed, a project file with every setting filled in plus the G-code. Tell the user
    the settings, all "warnings", and ask any "questions". It never starts a printer.

    Args:
        model_path: .stl or .step file of one part.
        printer: e.g. "Ender 3 V3 KE".
        filament: brand and type, e.g. "eSUN PLA+".
        use: decorative, general, light_load or load_bearing. Sets walls and infill.
        pull_axis: for loaded parts, the direction in the model that the load pulls or
            bends the material along, e.g. [1, 0, 0]. Keeps layers from being pulled apart.
        nozzle_mm: nozzle diameter.
        layer_height_mm: closest available profile is used.
        nozzle_temp_c: the spool label's temperature, when the user gives it.
        bed_temp_c: the spool label's bed temperature, when the user gives it.
        walls: override the wall count.
        infill_percent: override the infill.
        output_dir: where to write; default is a "print" folder beside the model.
        slice_it: also make G-code, with print time and filament weight.
    """
    try:
        return make_plan(
            model_path, printer, filament, use, pull_axis, nozzle_mm, layer_height_mm,
            nozzle_temp_c, bed_temp_c, walls, infill_percent, output_dir, slice_it,
        )
    except PlanError as exc:
        raise _bad(str(exc)) from None


@safe_tool(side_effect="exec", timeout_s=20, retryable=False)
def open_in_slicer(project_path: str) -> dict:
    """Open a project file from print_plan in OrcaSlicer, on the user's screen.

    Only when the user asks to see it in the slicer. The user starts the print themselves.

    Args:
        project_path: the .3mf project (or .stl) to open.
    """
    path = Path(project_path).expanduser().resolve()
    if path.suffix.lower() not in (".3mf", ".stl") or not path.is_file():
        raise _bad(f"not a .3mf or .stl file: {project_path}")
    orca = slicers.detect().get("orca")
    if not orca:
        raise ToolError(ErrorCode.NOT_FOUND, "OrcaSlicer is not installed",
                        suggested_fix="install OrcaSlicer, or set THINKTOCAD_ORCA to its program file")
    subprocess.Popen([orca["path"], str(path)])
    return {"opened": str(path), "slicer": orca["name"]}
