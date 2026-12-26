"""Small STL reader/writer: enough to turn a part the way it should be printed."""
from __future__ import annotations

import re
import struct
from pathlib import Path

Matrix = list[list[float]]
Triangle = tuple[tuple[float, float, float], ...]


def read_stl(path: Path) -> list[Triangle]:
    raw = path.read_bytes()
    if len(raw) >= 84:
        count = struct.unpack_from("<I", raw, 80)[0]
        if len(raw) == 84 + 50 * count:
            out = []
            for i in range(count):
                v = struct.unpack_from("<9f", raw, 84 + 50 * i + 12)
                out.append((v[0:3], v[3:6], v[6:9]))
            return out
    points = [
        tuple(float(x) for x in m)
        for m in re.findall(r"vertex\s+(\S+)\s+(\S+)\s+(\S+)", raw.decode("utf-8", "replace"))
    ]
    if not points or len(points) % 3:
        raise ValueError(f"not a readable STL: {path.name}")
    return [tuple(points[i : i + 3]) for i in range(0, len(points), 3)]  # type: ignore[misc]


def rotate_to_bed(triangles: list[Triangle], matrix: Matrix) -> list[Triangle]:
    """Apply a rotation, then stand the part on z = 0 centred on the origin."""
    turned = [
        tuple(tuple(sum(r[k] * p[k] for k in range(3)) for r in matrix) for p in tri)
        for tri in triangles
    ]
    low = [min(p[a] for t in turned for p in t) for a in range(3)]
    high = [max(p[a] for t in turned for p in t) for a in range(3)]
    shift = [(low[0] + high[0]) / 2, (low[1] + high[1]) / 2, low[2]]
    return [tuple(tuple(p[a] - shift[a] for a in range(3)) for p in t) for t in turned]  # type: ignore[misc]


def size(triangles: list[Triangle]) -> list[float]:
    return [
        round(max(p[a] for t in triangles for p in t) - min(p[a] for t in triangles for p in t), 2)
        for a in range(3)
    ]


def write_stl(path: Path, triangles: list[Triangle]) -> None:
    out = bytearray(b"ThinkToCad".ljust(80) + struct.pack("<I", len(triangles)))
    for a, b, c in triangles:
        u = [b[i] - a[i] for i in range(3)]
        v = [c[i] - a[i] for i in range(3)]
        n = (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
        length = (n[0] ** 2 + n[1] ** 2 + n[2] ** 2) ** 0.5 or 1.0
        out += struct.pack("<12fH", *(x / length for x in n), *a, *b, *c, 0)
    path.write_bytes(bytes(out))
