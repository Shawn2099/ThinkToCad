"""Find installed slicers and drive OrcaSlicer's command line."""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

#: id -> (display name, executable names, install folders). Only OrcaSlicer is driven.
_SLICERS: dict[str, tuple[str, tuple[str, ...], tuple[str, ...]]] = {
    "orca": ("OrcaSlicer", ("orca-slicer", "OrcaSlicer"), ("OrcaSlicer",)),
    "creality": ("Creality Print", ("CrealityPrint",), ("Creality/Creality Print*", "Creality Print*")),
    "bambu": ("Bambu Studio", ("bambu-studio", "BambuStudio"), ("Bambu Studio",)),
    "prusa": ("PrusaSlicer", ("prusa-slicer", "PrusaSlicer"), ("Prusa3D/PrusaSlicer", "PrusaSlicer")),
    "cura": ("UltiMaker Cura", ("UltiMaker-Cura", "Cura", "cura"), ("UltiMaker Cura*", "Ultimaker Cura*")),
}


def _candidates(names: tuple[str, ...], folders: tuple[str, ...]) -> list[Path]:
    found = [Path(p) for p in (shutil.which(n) for n in names) if p]
    if os.name == "nt":
        roots = [os.environ.get(k) for k in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")]
        for root in [Path(r) for r in roots if r]:
            for folder in folders:
                for base in (root, root / "Programs"):
                    for match in sorted(base.glob(folder), reverse=True):
                        found += [match / f"{n}.exe" for n in names if (match / f"{n}.exe").is_file()]
    elif sys.platform == "darwin":
        for name in names:
            exe = Path(f"/Applications/{name}.app/Contents/MacOS/{name}")
            if exe.is_file():
                found.append(exe)
    return found


def detect() -> dict[str, dict[str, str]]:
    """Installed slicers. ``THINKTOCAD_ORCA`` names an OrcaSlicer (portable copies too)."""
    result: dict[str, dict[str, str]] = {}
    for key, (title, names, folders) in _SLICERS.items():
        paths = _candidates(names, folders)
        override = os.environ.get("THINKTOCAD_ORCA") if key == "orca" else None
        if override and Path(override).is_file():
            paths.insert(0, Path(override))
        if paths:
            result[key] = {"name": title, "path": str(paths[0])}
    return result


def profiles_folder(orca: str | None) -> Path | None:
    if not orca:
        return None
    exe = Path(orca)
    for folder in (exe.parent / "resources", exe.parent.parent / "Resources"):
        if (folder / "profiles").is_dir():
            return folder / "profiles"
    return None


def run_orca(
    orca: str, model: Path, out: Path, machine: dict, process: dict, filament: dict,
    *, slice_it: bool, timeout: float = 240,
) -> dict[str, Any]:
    """Write a project 3MF holding every setting and, if asked, the G-code.

    Works in a scratch folder with relative names, so the project holds no user path.
    """
    result: dict[str, Any] = {"project": None, "gcode": None, "error": None}
    stem = model.stem
    with tempfile.TemporaryDirectory(prefix="ttc_") as scratch:
        work = Path(scratch)
        shutil.copyfile(model, work / f"{stem}.stl")
        for name, data in (("machine", machine), ("process", process), ("filament", filament)):
            (work / f"{name}.json").write_text(json.dumps({**data, "from": "system"}), encoding="utf-8")
        base = [
            orca, f"{stem}.stl", "--load-settings", "machine.json;process.json",
            "--load-filaments", "filament.json", "--arrange", "1",
        ]

        def call(extra: list[str]) -> str:
            done = subprocess.run(
                base + extra, cwd=work, check=False, capture_output=True, text=True, errors="replace",
                timeout=timeout, stdin=subprocess.DEVNULL,
            )
            return (done.stdout + done.stderr).strip()[-400:]

        log = call(["--export-3mf", "project.3mf", "--outputdir", "."])
        made = work / "project.3mf"
        if not made.is_file():
            result["error"] = f"OrcaSlicer wrote no project file: {log}"
            return result
        result["project"] = shutil.copyfile(made, out / f"{stem}.3mf")
        if slice_it:
            log = call(["--slice", "0", "--outputdir", "."])
            plates = sorted(work.glob("*.gcode"))
            if plates:
                result["gcode"] = shutil.copyfile(plates[0], out / f"{stem}.gcode")
            else:
                result["error"] = f"OrcaSlicer could not slice the part: {log}"
    return result


def read_gcode(path: Path) -> dict[str, str]:
    """The settings, time and weight OrcaSlicer recorded in a G-code file."""
    values: dict[str, str] = {}
    relative, fed = False, 0.0
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if line.startswith("M83"):
                relative = True
            elif line.startswith("M82"):
                relative = False
            elif relative and line.startswith(("G1 ", "G2 ", "G3 ")):
                push = re.search(r" E(-?\d*\.?\d+)", line.split(";")[0])
                fed += float(push.group(1)) if push else 0.0
            elif line.startswith(";"):
                match = re.match(r"^; ([\w \[\]().]+?) = (.*)$", line.rstrip())
                if match:
                    values[match.group(1)] = match.group(2)
                else:  # Bambu's header: "; model printing time: 30m; total estimated time: 36m"
                    for key, value in re.findall(r"; ?(total [\w \[\]]+?) ?: ([^;\n]+)", line):
                        values.setdefault(key, value.strip())
    if "total filament used [g]" not in values and fed > 0:  # Bambu files leave it out
        try:
            width, density = (float(values[k].split(",")[0])
                              for k in ("filament_diameter", "filament_density"))
            grams = math.pi / 4 * width**2 * fed * density / 1000
            values["total filament used [g]"] = f"{grams:.1f}"
        except (KeyError, ValueError):
            pass
    return values
