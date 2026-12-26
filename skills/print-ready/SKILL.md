---
name: print-ready
description: Finds the best settings to print a part on the person's own 3D printer, any brand - nozzle and bed temperature for their filament, walls, infill, speed, supports, which way up, and a ready slicer project. Use when they say which printer or filament they have, ask for print or slicer settings, or want to print an STL or STEP file.
license: MIT
---

# Print settings for any printer

Use the `thinktocad` tools. If they are missing, reconnect `thinktocad` in `/mcp`, or install uv and restart. This works for a part made here and for an STL or STEP file from anywhere.

1. **Printer.** `setup` lists saved printers: use the saved one and say so. Otherwise ask for the model and call `find_printer`.
   - `several`: ask which one. On `exact`, still check with them if a longer name in `options` could be theirs (an "Ender 3" is often a V2 or S1).
   - `none`: ask for build volume, top nozzle and bed temperature. Pass them to `save_printer`.
   - Ask about the nozzle only if they changed it. Then `save_printer`.
2. **Filament.** Ask brand and type, then `find_filament`. On `brand_other`, ask which product. On `generic`, ask for the temperatures on the spool label and pass them on. The label wins over any preset.
3. **Use.** `decorative` (only looked at), `general` (boxes, stands), `light_load` (hooks, clips, handles), `load_bearing` (shelves, brackets).
4. **For the last two, give `pull_axis`:** the direction, in the model's own axes, along which the material is stretched. For an arm that bends, that is along the arm. Say which way you took it.
5. **`print_plan`,** once per part.
6. **Tell them,** in this order: how to place it, nozzle and bed temperature, layer height, walls, infill, supports and brim, time and weight, then every warning. Give the paths of the settings sheet and the project file.
7. **Offer `open_in_slicer`** if OrcaSlicer was found. With another slicer they type the settings in; only OrcaSlicer projects are made.
8. **After they print, ask how it went.** If a fit was right, save its gap with `save_printer(clearance_mm=...)`.

Never start a print or say one has started. Never call a value the maker's: presets come from OrcaSlicer's community profiles. Refuse to call a part safe for holding a person, brakes, lifting, mains wiring or pressure.
