# Designing a part that prints and fits

## Ask first
Ask only what changes the part, two to four questions at a time, in everyday words. Offer a sensible default with each. You need:
1. What is it for, and where will it live (hot car, outdoors, water)?
2. What must it hold, fit or attach to? Get the real measured size, or the exact product. Never estimate a mating size from a photo.
3. How much weight or force, and in which direction?
4. Any limit on size, look or colour?
5. How is it fixed: screws (which size), glue, hook, magnets?

**From a sketch or photo:** say back what you see, list each dimension you can read, and ask for the ones that are missing or unclear. A sketch gives shape, not scale, so you need at least one real measurement. If numbers in it disagree, ask.

**The brief** you show for a yes: one line of purpose, a table of dimensions (value, and whether the user gave it, a standard sets it, or you assumed it), how it is fixed, the load, and how many parts. Do not build before the yes.

**Do not design** parts whose failure could injure someone (holding a person, brakes, lifting, climbing, mains electricity, pressure) or weapons. Organic shapes such as figurines are not what this tool does well: say so.

## The code
```python
import build123d as bd

WALL = 2.4          # every dimension is a named number at the top, in mm
W, D, H = 80, 50, 20

def box():          # one function per part, no arguments, returns ONE solid
    body = bd.Box(W, D, H) - bd.Pos(0, 0, WALL) * bd.Box(W - 2 * WALL, D - 2 * WALL, H)
    return bd.fillet(body.edges().filter_by(bd.Axis.Z), 1.0)

def lid():
    return bd.Box(W, D, WALL)

def assembly():     # optional: parts in use position, to check that they do not collide
    return {"box": box(), "lid": bd.Pos(0, 0, H / 2 + WALL / 2) * lid()}
```
- Always `import build123d as bd` and write `bd.` names. No file, network or system calls.
- `bd.Box`, `bd.Cylinder(radius, height)` and `bd.Cone` are centred on the origin. `bd.Cylinder` takes a **radius**.
- Move with `bd.Pos(x, y, z) * shape`, turn with `bd.Rot(x, y, z) * shape`, in degrees.
- Outlines: `bd.extrude(bd.make_face(bd.Polyline(*points, close=True)), height)`. Rounded plates: `bd.extrude(bd.RectangleRounded(w, d, r), h)`.
- Pick edges with `.edges().filter_by(bd.Axis.Z)` or `.edges().group_by(bd.Axis.Z)[-1]` (the top ones). Do fillets last and keep them smaller than the wall.
- Cutters should poke out 1 mm past the surface they cut. Joined pieces must overlap, not just touch.
- Model each part standing the way it prints: Z up, on its largest flat face. In `assembly()` turn it into its place.

## Make it printable (FDM)
- Walls at least 1.2 mm, 2 mm or more for anything handled, in multiples of the nozzle width.
- Down-facing slopes 45 degrees or steeper need no support. Use a chamfer, not a fillet, on bottom edges.
- Flat ceilings bridge about 5 mm cleanly. Sideways round holes above 10 mm need a teardrop top.
- Text: at least 1 mm strokes, raised or sunk 0.6 mm or more.
- Printed parts are weakest between layers. Lay hooks and arms on their side, so layers run along the arm.
- Round inside corners where a loaded arm meets a plate: 4 mm or more. Sharp ones crack.

## Fits
Starting gaps **per side** for a 0.4 mm nozzle. They are common practice, and printers differ: use the saved printer's `clearance_mm` when there is one, otherwise tell the user the fit is a first try.

| Fit | Gap per side |
|---|---|
| Lid or part that slides on easily | 0.2 to 0.3 mm |
| Loose, always goes in | 0.4 mm |
| Press fit | 0.05 to 0.1 mm, test first |
| Printed together, must move | 0.4 to 0.5 mm |

- Small vertical holes print slightly too small: add 0.2 mm to the diameter.
- Screw clearance holes: M3 3.4, M4 4.5, M5 5.5 mm. M3 heat-set insert: 4.0 mm hole, at least 1 mm deeper than the insert; check the insert maker's figure.
- For a fit that matters, suggest printing a thin slice of it first.
- After the print, ask how it fitted. Then save the gap that worked with `save_printer(clearance_mm=...)`.

## After building
Look at every picture. Check each brief dimension, that nothing floats or is missing, and that holes go through. A part can build without errors and still be wrong. Fix all `problems` before showing it. Say plainly what was checked, and that nobody has strength-tested it.
