"""Printer, process and filament presets, read from OrcaSlicer's own data.

The preset files are AGPL-3.0, so ThinkToCad never ships them. They are read from the
user's OrcaSlicer when it has them as JSON (2.4 and older). Newer versions keep them in
binary caches, so the matching open files are downloaded once from OrcaSlicer's repository
into the user's cache folder.
"""
from __future__ import annotations

import difflib
import functools
import json
import os
import re
import tarfile
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

from ..engine import home

LIBRARY = "OrcaFilamentLibrary"
ORCA_TAG = "v2.5.4"
_URL = f"https://codeload.github.com/OrcaSlicer/OrcaSlicer/tar.gz/refs/tags/{ORCA_TAG}"
_PREFIX = "resources/profiles/"


def download_presets(target: Path) -> Path:
    """Stream OrcaSlicer's source archive and keep only the preset JSON (about 100 MB read)."""
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(f".{os.getpid()}.part")
    count = 0
    try:
        with (
            urllib.request.urlopen(_URL, timeout=60) as response,
            tarfile.open(fileobj=response, mode="r|gz") as archive,
            zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED) as out,
        ):
            for member in archive:
                name = member.name.split("/", 1)[-1]
                if name.startswith(_PREFIX):
                    if member.isfile() and name.endswith(".json"):
                        out.writestr(name[len(_PREFIX):], archive.extractfile(member).read())
                        count += 1
                elif count:
                    break  # the profiles folder is contiguous; skip the rest of the source
        if not count:
            raise OSError("no presets found in the OrcaSlicer archive")
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)
    return target


class Presets:
    """Presets from a ``resources/profiles`` folder or a zip of one."""

    def __init__(self, source: Path) -> None:
        self.source = Path(source)
        self._zip = zipfile.ZipFile(self.source) if self.source.is_file() else None
        self._names = self._zip.namelist() if self._zip else [
            p.relative_to(self.source).as_posix() for p in self.source.rglob("*.json")
        ]
        self._cache: dict[tuple[str, str], dict[str, dict]] = {}
        self._printers: list[tuple[str, str, str, float]] | None = None

    def _read(self, name: str) -> dict[str, Any]:
        raw = self._zip.read(name) if self._zip else (self.source / name).read_bytes()
        return json.loads(raw.decode("utf-8-sig"))

    def load(self, vendor: str, kind: str) -> dict[str, dict]:
        key = (vendor, kind)
        if key not in self._cache:
            found: dict[str, dict] = {}
            for name in self._names:
                if name.startswith(f"{vendor}/{kind}/"):
                    data = self._read(name)
                    found[data.get("name", Path(name).stem)] = data
            self._cache[key] = found
        return self._cache[key]

    def _pool(self, vendor: str, kind: str) -> dict[str, dict]:
        own = self.load(vendor, kind)
        return {**self.load(LIBRARY, kind), **own} if kind == "filament" else own

    def _home_of(self, vendor: str, kind: str, name: str) -> str:
        """A maker's own preset first, else the shared library's (which inherits only itself)."""
        if name in self.load(vendor, kind):
            return vendor
        if kind == "filament" and name in self.load(LIBRARY, kind):
            return LIBRARY
        raise KeyError(f"missing preset {name!r}")

    def resolve(self, vendor: str, kind: str, name: str) -> dict[str, Any]:
        """The complete preset: parents first, then includes, then its own keys."""
        vendor = self._home_of(vendor, kind, name)
        own = self.load(vendor, kind)[name]
        merged: dict[str, Any] = {}
        if own.get("inherits"):
            merged = self.resolve(vendor, kind, own["inherits"])
        includes = own.get("include") or []
        for item in [includes] if isinstance(includes, str) else includes:
            merged.update(self.resolve(vendor, kind, item))
        merged.update(own)
        merged.pop("inherits", None)
        merged.pop("include", None)
        return merged

    def suits(self, preset: dict[str, Any], machine: dict[str, Any]) -> bool | None:
        """Whether a process or filament is made for a printer; None when it does not say."""
        listed = preset.get("compatible_printers") or []
        rule = preset.get("compatible_printers_condition")
        rule = first(rule) if isinstance(rule, list) else rule
        if not listed and not rule:
            return None
        return machine.get("name") in listed or bool(rule and not listed and condition(rule, machine))

    def defined_by(self, vendor: str, name: str, key: str) -> str | None:
        """Which preset in the inheritance chain sets ``key``."""
        current: str | None = name
        while current:
            vendor = self._home_of(vendor, "filament", current)
            own = self.load(vendor, "filament")[current]
            if key in own:
                return current
            current = own.get("inherits")
        return None

    def _machines(self) -> list[tuple[str, str, str, float]]:
        """``(vendor, preset name, printer name, nozzle)`` for every printer preset file."""
        if self._printers is None:
            self._printers = []
            for name in self._names:
                parts = name.split("/")
                stem = Path(name).stem
                match = _NOZZLE.search(stem)
                if len(parts) > 2 and parts[1] == "machine" and match and parts[0] != "Custom":
                    base = _NOZZLE.sub("", stem).strip(" -(")
                    self._printers.append((parts[0], stem, base, float(match.group(1))))
        return self._printers

    def find_printer(self, query: str, nozzle: float = 0.4) -> dict[str, Any]:
        """Match a printer by name. Several candidates are returned, never silently picked."""
        exact_name = [m for m in self._machines() if m[1].lower() == query.lower().strip()]
        want = _printer_words(query, "")
        hits: dict[tuple[str, str], list[tuple[float, str]]] = {}
        for vendor, stem, base, size in exact_name or self._machines():
            have = _words(base) + _words(vendor)
            if exact_name or (want and all(w in have for w in want)):
                hits.setdefault((vendor, base), []).append((size, stem))
        hits = {k: v for k, v in hits.items() if any(self._selectable(k[0], n) for _, n in v)}
        names = sorted((base for _, base in hits), key=lambda n: (len(n), n))
        answer: dict[str, Any] = {"match": "none", "vendor": None, "preset": None, "name": None,
                                  "nozzles_mm": [], "options": names[:15]}
        if not hits:
            everything = sorted({m[2] for m in self._machines()})
            lower = {n.lower(): n for n in everything}
            near = difflib.get_close_matches(query.lower(), lower, 6, 0.55)
            return {**answer, "options": [lower[n] for n in near]}
        same = [k for k in hits if exact_name or sorted(_printer_words(k[1], k[0])) == sorted(
            w for w in want if w not in _printer_brand(k[0]))]
        if len(same) == 1:
            key, kind = same[0], "exact"
        elif len(hits) == 1:
            key, kind = next(iter(hits)), "close"
        else:
            return {**answer, "match": "several"}
        vendor, base = key
        if exact_name:
            nozzle = exact_name[0][3]
            sizes = [(m[3], m[1]) for m in self._machines() if (m[0], m[2]) == key]
        else:
            sizes = hits[key]
        fits = [stem for size, stem in sizes if size == nozzle and self._selectable(vendor, stem)]
        return {"match": kind, "vendor": vendor, "name": base,
                "preset": min(fits, key=len) if fits else None,
                "nozzles_mm": sorted({size for size, _ in sizes}),
                "options": [n for n in names if n != base][:15]}

    def _selectable(self, vendor: str, name: str) -> bool:
        return self.load(vendor, "machine").get(name, {}).get("instantiation") == "true"

    def filaments(self, vendor: str, printer: str) -> list[dict[str, Any]]:
        """Selectable filament presets that work with a printer preset."""
        rows = []
        specific = self.load(vendor, "filament")
        machine = self.resolve(vendor, "machine", printer)
        for name, own in self._pool(vendor, "filament").items():
            if own.get("instantiation") != "true":
                continue
            try:
                full = self.resolve(vendor, "filament", name)
            except KeyError:
                continue
            compatible = self.suits(full, machine)
            if compatible is False or (compatible is None and name in specific):
                continue
            rows.append(
                {
                    "name": name,
                    "brand": first(full.get("filament_vendor")) or "",
                    "type": first(full.get("filament_type")) or "",
                    "for_this_printer": bool(compatible),
                }
            )
        return rows


_TOKEN = re.compile(r"""\s*(?:(\(|\)|!(?![=~])|\band\b|\bor\b|&&|\|\|)
    |(\w+)(?:\[(\d+)\])?\s*(=~|!~|==|!=|>=|<=|>|<)\s*(?:/((?:\\.|[^/])*)/|"([^"]*)"|(-?[\d.]+)))""", re.VERBOSE)


def condition(rule: str, machine: dict[str, Any]) -> bool:
    """Evaluate a preset's compatibility rule, e.g. ``printer_notes=~/.*MK4S.*/ and x[0]==0.4``.

    Rules come from downloaded files, so they are parsed here and never run as code. A rule
    that cannot be read counts as "not compatible".
    """
    parts: list[Any] = []
    at = 0
    while at < len(rule.rstrip()):
        match = _TOKEN.match(rule, at)
        if not match:
            return False
        at = match.end()
        word, name, index, op, pattern, text, number = match.groups()
        if word:
            parts.append({"&&": "and", "||": "or"}.get(word, word))
            continue
        value = machine.get(name, "")
        if isinstance(value, list):
            picked = int(index or 0)
            value = "\n".join(value) if index is None and pattern is not None else (
                value[picked] if picked < len(value) else "")
        parts.append(_compare(str(value), op, pattern, text, number))

    def either() -> bool:
        result = both()
        while parts and parts[0] == "or":
            parts.pop(0)
            result = both() or result
        return result

    def both() -> bool:
        result = single()
        while parts and parts[0] == "and":
            parts.pop(0)
            result = single() and result
        return result

    def single() -> bool:
        item = parts.pop(0)
        if item == "!":
            return not single()
        if item == "(":
            result = either()
            parts.pop(0)
            return result
        if isinstance(item, bool):
            return item
        raise ValueError(item)

    try:
        return either() and not parts
    except (IndexError, ValueError):
        return False


def _compare(value: str, op: str, pattern: str | None, text: str | None, number: str | None) -> bool:
    if op in ("=~", "!~"):
        try:
            return bool(re.search(pattern or "", value, re.DOTALL)) == (op == "=~")
        except re.error:
            return False
    if number is None:
        return (value == text) == (op == "==") if op in ("==", "!=") else False
    try:
        a, b = float(value), float(number)
    except ValueError:
        return False
    return {"==": a == b, "!=": a != b, ">": a > b, "<": a < b, ">=": a >= b, "<=": a <= b}[op]


def first(value: Any) -> Any:
    return value[0] if isinstance(value, list) and value else (None if value == [] else value)


def _words(text: str) -> list[str]:
    text = text.lower().replace("+", " plus ")
    text = re.sub(r"ender[ -]?(\d)", r"ender \1", text)
    return re.findall(r"[a-z]+|\d+(?:\.\d+)?", text)


#: "0.4 nozzle", "(0.4 nozzle)", "0.4mm Nozzle", "0.4 HF nozzle"
_NOZZLE = re.compile(r"\(?(\d+(?:\.\d+)?) ?(?:mm )?(?:HF )?nozzle\)?", re.IGNORECASE)
_NOISE = {"original", "lab", "printer", "my", "the", "mm", "d"}


def _printer_brand(vendor: str) -> set[str]:
    return set(_words(vendor)) | ({"bambu"} if vendor == "BBL" else set())


def _printer_words(name: str, vendor: str) -> list[str]:
    name = re.sub(r"\bx1c\b", "x1 carbon", name.lower().replace("3d", ""))
    brand = _printer_brand(vendor) if vendor else set()
    return [w for w in _words(name) if w not in _NOISE and w not in brand]


_MATERIALS = ("PLA", "PETG", "PCTG", "ABS", "ASA", "TPU", "PA", "PC", "PVA", "HIPS", "PET")


def material_of(query: str) -> str | None:
    words = {w.upper() for w in _words(query)}
    if "NYLON" in words:
        return "PA"
    return next((m for m in _MATERIALS if m in words), None)


_FILLER = {"system", "all", "for", "filament", "the", "my", "brand", "standard", "generic"}


def match_filament(rows: list[dict], query: str) -> dict[str, Any]:
    """Pick the preset for what the user typed.

    Returns ``{"match": exact|brand_other|generic|none, "preset", "options"}``. A product
    that is not in the data is never passed off as an exact match.
    """
    material = material_of(query)
    want = [w for w in _words(query) if w not in _FILLER]
    scored = []
    for row in rows:
        label = row["name"].split("@")[0]
        have = set(_words(label)) | set(_words(row["brand"]))
        hits = sum(w in have for w in want)
        # "PLA+" or "PLA Basic" is a likelier meaning of "PLA" than "PLA Marble".
        extra = sum({"basic": 0.25, "plus": 0.5}.get(w, 1) for w in
                    set(_words(label)) - set(want) - set(_words(row["brand"])) - _FILLER)
        scored.append((hits == len(want), hits, row["for_this_printer"], -extra, row))
    scored.sort(key=lambda s: s[:4], reverse=True)

    exact = [s for s in scored if s[0] and (material is None or s[4]["type"].startswith(material))]
    named = [w for w in want if w.upper() not in _MATERIALS and w != "plus"]
    if exact and named:
        best = exact[0]
        close = [s[4]["name"] for s in exact[1:6]]
        kind = "exact" if best[3] == 0 else "brand_other"
        return {"match": kind, "preset": best[4]["name"], "options": close}

    same = [r for r in rows if material and r["type"] == material]
    brand = [r for r in same if set(_words(r["brand"])) & {w for w in named if len(w) > 2}]
    options = [r["name"] for r in brand[:6]]
    generic = [r for r in same if r["brand"].lower() == "generic"]
    generic.sort(key=lambda r: (not r["for_this_printer"], len(r["name"])))
    if generic:
        return {"match": "generic", "preset": generic[0]["name"], "options": options}
    return {"match": "none", "preset": None, "options": options}


@functools.lru_cache(maxsize=2)
def _open(source: str) -> Presets:
    return Presets(Path(source))


def get_presets(slicer_profiles: Path | None = None) -> Presets:
    """The user's own readable presets, else the cached download (fetched on first use)."""
    library = slicer_profiles / LIBRARY / "filament" if slicer_profiles else None
    if library and next(library.rglob("*.json"), None):
        return _open(str(slicer_profiles))
    cached = home() / f"orca-presets-{ORCA_TAG}.zip"
    if not cached.exists():
        download_presets(cached)
    return _open(str(cached))
