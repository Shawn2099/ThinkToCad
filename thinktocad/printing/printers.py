"""The user's own printers, remembered between sessions."""
from __future__ import annotations

import json
from typing import Any

from ..engine import home


def _file():
    return home() / "printers.json"


def saved() -> list[dict[str, Any]]:
    """Saved printers, the most recently saved (the default) first."""
    try:
        return json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def save(entry: dict[str, Any]) -> dict[str, Any]:
    """Add or update a printer. Values that are None keep what was saved before."""
    everything = saved()
    old = next((p for p in everything if p["name"].lower() == entry["name"].lower()), {})
    merged = {**old, **{k: v for k, v in entry.items() if v is not None}}
    rest = [p for p in everything if p is not old]
    _file().parent.mkdir(parents=True, exist_ok=True)
    _file().write_text(json.dumps([merged, *rest], indent=2), encoding="utf-8")
    return merged


def get(name: str | None) -> dict[str, Any] | None:
    """A saved printer by name, or the default one when no name is given."""
    everything = saved()
    if not name:
        return everything[0] if everything else None
    wanted = name.lower().strip()
    return next((p for p in everything if wanted in (p["name"].lower(), p.get("asked", "").lower())), None)
