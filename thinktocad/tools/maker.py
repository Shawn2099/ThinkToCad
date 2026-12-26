"""Maker tools: set up, remember a printer, and turn a confirmed idea into checked CAD files."""
from __future__ import annotations

import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .. import engine
from ..printing import printers, slicers
from ..printing.plan import find_printer_preset
from .errors import ErrorCode, ToolError
from .registry import safe_tool
from .security import assert_safe_code

RULES = Path(__file__).resolve().parent.parent / "printing" / "design_rules.md"

_FOOTER = '''

# ---- added by ThinkToCad: builds, measures and exports each part ----
from cad import model as _model  # noqa: E402

{wrappers}

if __name__ == "__main__":
    import json as _json

    for _name, _make in {table}:
        _handle = _make()
        _shape = _handle.shape
        _box = _shape.bounding_box()
        print("TTC " + _json.dumps({{
            "part": _name, "id": _handle.id, "view": _handle.url, "valid": bool(_shape.is_valid),
            "solids": len(_shape.solids()), "volume_cm3": round(_shape.volume / 1000, 2),
            "size_mm": [round(v, 2) for v in (_box.size.X, _box.size.Y, _box.size.Z)],
        }}), flush=True)
'''
_PART = '''
@_model
def {name}_part():
    shape = {name}()
    shape.label = "{name}"
    return shape
'''
_ASSEMBLY = '''
@_model
def assembly_view():
    import build123d as _bd

    placed = assembly()
    for label, shape in placed.items():
        shape.label = label
    return _bd.Compound(children=list(placed.values()))
'''


def _bad(message: str, fix: str | None = None) -> ToolError:
    return ToolError(ErrorCode.INVALID_ARGUMENT, message, suggested_fix=fix)


@safe_tool(side_effect="write", timeout_s=120, retryable=False)
def setup(install: bool = False) -> dict:
    """Check that everything is ready. Call this first in every conversation.

    Reports the CAD engine, the printers the user saved earlier, and installed slicers.
    If "engine" is "missing", tell the user it needs a one-time download (about 700 MB on
    disk, a few minutes) and call again with install=true once they agree. While it says
    "installing", keep calling this until it is "ready".

    Args:
        install: download and prepare the CAD engine.
    """
    state, problem = ("ready", None) if engine.ready() else ("missing", None)
    if state == "missing":
        if install:
            engine.INSTALLER.start()
        if engine.INSTALLER.wait(40 if install else 0):
            state, problem = "installing", engine.INSTALLER.step
        elif engine.ready():
            state = "ready"
        elif engine.INSTALLER.error:
            state, problem = "failed", engine.INSTALLER.error
    return {
        "engine": state, "detail": problem, "saved_printers": printers.saved(),
        "slicers": {k: v["name"] for k, v in slicers.detect().items()},
    }


@safe_tool(side_effect="read", timeout_s=20)
def design_rules() -> dict:
    """How to write the part's code, what to ask the user, and rules that make parts printable.

    Read once before the first build_design of a conversation.
    """
    return {"rules": RULES.read_text(encoding="utf-8")}


@safe_tool(side_effect="read", timeout_s=300, retryable=False)
def find_printer(printer: str, nozzle_mm: float = 0.4) -> dict:
    """Look up any 3D printer by name, among several hundred models.

    "match" is "exact", "close" (one candidate), "several" (ask the user which of "options")
    or "none" (not listed: ask for its build volume and top temperatures, then save_printer
    with those). Even on "exact", check "options" for a longer name the user may have meant.

    Args:
        printer: the name as the user said it.
        nozzle_mm: nozzle diameter; 0.4 is what nearly every printer ships with.
    """
    return find_printer_preset(printer, nozzle_mm)


@safe_tool(side_effect="write", timeout_s=300, retryable=False)
def save_printer(
    printer: str,
    nozzle_mm: float = 0.4,
    filaments: list[str] | None = None,
    clearance_mm: float | None = None,
    build_volume_mm: list[float] | None = None,
    max_nozzle_c: int | None = None,
    max_bed_c: int | None = None,
) -> dict:
    """Remember the user's printer so they are never asked again. It becomes the default.

    Args:
        printer: name as listed by find_printer, or any name for an unlisted printer.
        nozzle_mm: nozzle diameter.
        filaments: what they have, brand and type, e.g. ["eSUN PLA+"].
        clearance_mm: gap per side that fitted well in a real print on this printer.
        build_volume_mm: [x, y, z], only for a printer that is not listed.
        max_nozzle_c: only for a printer that is not listed.
        max_bed_c: only for a printer that is not listed.
    """
    entry: dict[str, Any] = {
        "asked": printer, "nozzle_mm": nozzle_mm, "filaments": filaments,
        "clearance_mm": clearance_mm, "custom": None,
    }
    if build_volume_mm:
        if len(build_volume_mm) != 3 or min(build_volume_mm) <= 0:
            raise _bad("build_volume_mm must be three positive numbers: [x, y, z]")
        entry.update(name=printer, custom=True, build_volume_mm=build_volume_mm,
                     max_nozzle_c=max_nozzle_c, max_bed_c=max_bed_c)
    else:
        known = printers.get(printer)
        if known:
            entry.update(name=known["name"], asked=known.get("asked", printer))
        else:
            found = find_printer_preset(printer, nozzle_mm)
            if not found["preset"]:
                raise _bad(f"{printer!r} is not one listed printer. Options: {found['options']}",
                           "ask which one it is, or give build_volume_mm for an unlisted printer")
            entry["name"] = found["name"]
    return {"saved": printers.save(entry)}


def _project(name: str, folder: str | None) -> Path:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    if not slug:
        raise _bad("project needs a short name, e.g. 'headphone hook'")
    if folder:
        base = Path(folder).expanduser().resolve()
    else:
        given = os.environ.get("THINKTOCAD_OUTPUT", "")
        # An unexpanded ${VAR} means the client does not provide a project folder.
        base = Path(given) if given and "${" not in given else Path.home() / "ThinkToCad"
        base = base / "thinktocad-parts" if given and "${" not in given else base
    path = base / slug
    path.mkdir(parents=True, exist_ok=True)
    return path


def _findings(part: dict[str, Any], volume: list[float] | None) -> dict[str, Any]:
    args = ["model", "dfm", part["id"], "--process", "printing", "--technology", "fdm"]
    if volume:
        args += ["--build-volume", "x".join(f"{v:g}" for v in volume)]
    result = engine.run_json(args)
    if result is None:
        return {"part": part["part"], "checked": False, "problems": []}
    problems = [f"{f['severity']}: {f['message']}" for f in result.get("findings", [])
                if f.get("severity") in ("error", "warning")]
    return {"part": part["part"], "checked": True, "problems": list(dict.fromkeys(problems))[:6]}


@safe_tool(side_effect="exec", timeout_s=900, retryable=False)
def build_design(
    project: str,
    brief: str,
    user_confirmed: bool,
    code: str,
    parts: list[str],
    expected_size_mm: dict | None = None,
    folder: str | None = None,
) -> dict:
    """Build the parts from code, check them, and return pictures, sizes and files.

    Look at the picture and compare it with the brief before showing the user. Fix any
    problem and build again under the same project name; earlier code is kept in "history".

    Args:
        project: short name, e.g. "headphone hook".
        brief: what the user agreed to: purpose, every dimension in mm and where it came
            from (user, standard part, or assumed), load, material.
        user_confirmed: true only after the user has seen the brief and said yes.
        code: build123d Python as design_rules describes: one function without arguments
            per part, plus an optional assembly().
        parts: the names of those part functions, e.g. ["box", "lid"].
        expected_size_mm: outer size worked out from the brief, per part, e.g.
            {"box": [84, 54, 20]}. A mismatch is reported.
        folder: where to put the project; default is the user's current project.
    """
    if not user_confirmed:
        raise ToolError(ErrorCode.APPROVAL_REQUIRED, "the user has not confirmed the brief",
                        suggested_fix="show the brief with every dimension, ask, then call again")
    if not parts or len(set(parts)) != len(parts) or not all(
            re.fullmatch(r"[a-z][a-z0-9_]*", p) for p in parts):
        raise _bad("parts must be different lowercase function names, e.g. ['box', 'lid']")
    assert_safe_code(code)
    missing = [p for p in parts if not re.search(rf"^def {p}\(\s*\)", code, re.MULTILINE)]
    if missing:
        raise _bad(f"code has no function without arguments named: {', '.join(missing)}")
    if not engine.ready():
        raise ToolError(ErrorCode.BACKEND_UNAVAILABLE, "the CAD engine is not installed",
                        suggested_fix="call setup, and with install=true once the user agrees")

    path = _project(project, folder)
    together = bool(re.search(r"^def assembly\(\s*\)", code, re.MULTILINE))
    wrappers = "\n".join(_PART.format(name=p) for p in parts) + (_ASSEMBLY if together else "")
    table = ", ".join(f'("{p}", {p}_part)' for p in parts)
    table += ', ("assembly", assembly_view)' if together else ""
    script = path / "model.py"
    if script.exists():
        history = path / "history"
        history.mkdir(exist_ok=True)
        script.replace(history / f"model_{len(list(history.glob('model_*.py'))) + 1}.py")
    script.write_text(code.rstrip() + _FOOTER.format(wrappers=wrappers, table=f"[{table}]"),
                      encoding="utf-8")
    (path / "brief.md").write_text(f"# {project}\n\n{brief.strip()}\n", encoding="utf-8")

    try:
        done = engine.run(["run", "model.py"], cwd=path, timeout=600)
        built = [json.loads(line[4:]) for line in done.stdout.splitlines() if line.startswith("TTC ")]
        if done.returncode or len(built) != len(parts) + together:
            log = (done.stdout + "\n" + done.stderr).strip()[-1800:]
            raise _bad(f"the code did not build:\n{log}", "fix the code and build again")
        whole = next((b for b in built if b["part"] == "assembly"), None)
        made = [b for b in built if b is not whole]
        return _finish(path, made, whole, expected_size_mm or {})
    except engine.EngineError as exc:
        raise ToolError(ErrorCode.BACKEND_UNAVAILABLE, str(exc)) from None


def _finish(path: Path, made: list[dict], whole: dict | None, expected: dict) -> dict:
    """Export, picture and check every part at once."""
    mine = printers.get(None)
    volume = None
    if mine:
        volume = mine.get("build_volume_mm") or (
            find_printer_preset(mine["name"], mine["nozzle_mm"]) or {}).get("build_volume_mm")

    def export(part: dict) -> str | None:
        step, stl = path / f"{part['part']}.step", path / f"{part['part']}.stl"
        for old in (step, stl):
            old.unlink(missing_ok=True)  # never leave an earlier version looking current
        engine.run(["model", "export", part["id"], str(step)])
        engine.run(["model", "export", part["id"], str(stl), "--tolerance", "0.02"])
        return None if step.is_file() and stl.is_file() else part["part"]

    def picture(part: dict) -> str | None:
        target = path / f"{part['part']}.png"
        target.unlink(missing_ok=True)
        engine.run(["model", "snapshot", part["id"], str(target), "--width", "900", "--height", "700"])
        return str(target) if target.is_file() else None

    def collide() -> dict[str, Any] | None:
        if not whole:
            return None
        done = engine.run(["model", "interference", whole["id"]])
        text = (done.stdout + done.stderr).strip()
        return {"parts_overlap": {0: False, 1: True}.get(done.returncode), "detail": text[-600:]}

    shown = ([whole] if whole else []) + made
    with ThreadPoolExecutor(4) as pool:
        exports = [pool.submit(export, p) for p in made]
        pictures = [pool.submit(picture, p) for p in shown[:4]]
        checks = [pool.submit(_findings, p, volume) for p in made]
        overlap = pool.submit(collide)
        not_exported = [name for name in (e.result() for e in exports) if name]
        images = [p for p in (f.result() for f in pictures) if p]
        printing = [c.result() for c in checks]
        fit = overlap.result()

    problems = []
    for part in made:
        if not part["valid"] or part["solids"] != 1:
            problems.append(f"{part['part']}: must be one valid solid, but has {part['solids']} "
                            f"solid(s), valid={part['valid']}")
        want = expected.get(part["part"])
        if want and any(abs(a - b) > 0.1 for a, b in zip(part["size_mm"], want)):
            problems.append(f"{part['part']}: is {part['size_mm']} mm, expected {want} mm")
    problems += [f"{name}: the files could not be exported" for name in not_exported]
    if fit and fit["parts_overlap"] is not False:
        problems.append(f"assembly: parts overlap or could not be checked. {fit['detail'][-300:]}")
    problems += [f"{c['part']}: printability was not checked" for c in printing if not c["checked"]]
    return {
        "folder": str(path), "ok_to_show": not problems, "problems": problems,
        "parts": [
            {k: p[k] for k in ("part", "size_mm", "volume_cm3", "solids", "valid", "view")}
            | {"step": str(path / f"{p['part']}.step"), "stl": str(path / f"{p['part']}.stl")}
            for p in made
        ],
        "assembly_view": whole["view"] if whole else None,
        "printability": printing, "pictures": images,
    }


