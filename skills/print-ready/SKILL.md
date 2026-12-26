---
name: print-ready
description: Gives a person everything needed to 3D print a part on their own printer - nozzle and bed temperature for their filament brand, walls, infill, speeds, supports, orientation, and a slicer project with it all filled in. Use when they name a printer or filament, ask what settings or orientation to use, or when a part you designed is ready to print.
license: MIT
---

# Print-ready

Use the `thinktocad` tools. Finish a printed part with this, not with a bare STL or 3MF.

1. **Know three things:** the printer, the filament (brand and type), and what the part will do. Ask for whichever is missing.
2. **`find_filament`.** On `brand_other`, ask which product it is. On `generic`, ask for the temperatures on the spool label and pass them as `nozzle_temp_c` and `bed_temp_c`. The label wins over any preset.
3. **Set `use` honestly:**
   - `decorative`: only looked at
   - `general`: boxes, cases, stands
   - `light_load`: hooks, clips, handles
   - `load_bearing`: shelves, brackets, anything that could hurt someone or break something if it fails. Offer a stress check first.
4. **For the last two, work out `pull_axis`:** the direction, in the model's own axes, along which the material is stretched. For an arm that bends, that is along the arm. Never guess silently; say which way you took it.
5. **`print_plan`,** once per part.
6. **Tell the person,** in this order: how to place it, nozzle and bed temperature, layer height, walls, infill, supports and brim, time and weight, then every warning. Give the settings sheet and project file paths.
7. **Offer `open_in_slicer`** if OrcaSlicer was found. If another slicer was found, say the settings must be typed in; only OrcaSlicer files are tested.

Never say a print has started, never start one, and never call a setting the maker's unless `match` is `exact`. Refuse to certify parts that hold a person, brakes, lifting gear, mains wiring or pressure.
