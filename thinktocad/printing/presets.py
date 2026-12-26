"""Printer, process and filament presets, read from OrcaSlicer's own data.

The preset files are AGPL-3.0, so ThinkToCad never ships them. They are read from the
user's OrcaSlicer when it has them as JSON (2.4 and older). Newer versions keep them in
binary caches, so the matching open files are downloaded once from OrcaSlicer's repository
into the user's cache folder.
"""
from __future__ import annotations

import functools
import json
import os
import re
import tarfile
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

LIBRARY = "OrcaFilamentLibrary"
ORCA_TAG = "v2.5.4"
_URL = f"https://codeload.github.com/OrcaSlicer/OrcaSlicer/tar.gz/refs/tags/{ORCA_TAG}"
_PREFIX = "resources/profiles/"


def cache_dir() -> Path:
    base = os.environ.get("THINKTOCAD_CACHE")
    if base:
        return Path(base)
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "thinktocad"
    return Path(os.environ.get("XDG_CACHE_HOME", str(Path.home() / ".cache"))) / "thinktocad"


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

    def resolve(self, vendor: str, kind: str, name: str) -> dict[str, Any]:
        """The complete preset: parents first, then includes, then its own keys."""
        pool = self._pool(vendor, kind)
        own = pool[name]
        merged: dict[str, Any] = {}
        parent = own.get("inherits")
        if parent:
            if parent not in pool:
                raise KeyError(f"preset {name!r} inherits missing preset {parent!r}")
            merged = self.resolve(vendor, kind, parent)
        includes = own.get("include") or []
        for item in [includes] if isinstance(includes, str) else includes:
            merged.update(self.resolve(vendor, kind, item))
        merged.update(own)
        merged.pop("inherits", None)
        merged.pop("include", None)
        return merged

    def defined_by(self, vendor: str, name: str, key: str) -> str | None:
        """Which preset in the inheritance chain sets ``key``."""
        pool = self._pool(vendor, "filament")
        current: str | None = name
        while current in pool:
            if key in pool[current]:
                return current
            current = pool[current].get("inherits")
        return None

    def find_printers(self, query: str, nozzle: float = 0.4) -> list[tuple[str, str]]:
        """``(vendor, preset name)`` for printers whose name holds every word of ``query``."""
        want = _words(query)
        hits: list[tuple[int, str, str]] = []
        for name in self._names:
            parts = name.split("/")
            if len(parts) < 3 or parts[1] != "machine":
                continue
            stem = Path(name).stem
            match = re.search(r"([\d.]+) ?(?:mm )?nozzle", stem)
            if not match or float(match.group(1)) != nozzle:
                continue
            have = _words(stem) + _words(parts[0])
            if all(word in have for word in want):
                hits.append((len(have), parts[0], stem))
        return [(vendor, stem) for _, vendor, stem in sorted(hits)]

    def filaments(self, vendor: str, printer: str) -> list[dict[str, Any]]:
        """Selectable filament presets that work with a printer preset."""
        rows = []
        specific = self.load(vendor, "filament")
        for name, own in self._pool(vendor, "filament").items():
            if own.get("instantiation") != "true":
                continue
            try:
                full = self.resolve(vendor, "filament", name)
            except KeyError:
                continue
            compatible = full.get("compatible_printers") or []
            if compatible and printer not in compatible:
                continue
            if not compatible and name in specific:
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


def first(value: Any) -> Any:
    return value[0] if isinstance(value, list) and value else (None if value == [] else value)


def _words(text: str) -> list[str]:
    text = text.lower().replace("+", " plus ")
    text = re.sub(r"ender[ -]?(\d)", r"ender \1", text)
    return re.findall(r"[a-z]+|\d+(?:\.\d+)?", text)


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
        extra = len([w for w in set(_words(label)) - set(want) - set(_words(row["brand"]))
                     if w not in _FILLER])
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
    cached = cache_dir() / f"orca-presets-{ORCA_TAG}.zip"
    if not cached.exists():
        download_presets(cached)
    return _open(str(cached))
