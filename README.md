# ThinkToCad

**You can picture it. You just can't draw it in CAD. Describe it instead, and print it.**

## Why I built this

I'm a computer science engineer, and I don't know CAD. I could see the part I wanted clearly in my head, but I couldn't draw it, so the idea stopped there.

ThinkToCad is my solution to that. I explain what I'm imagining, in words or with a rough sketch. It asks me what a CAD engineer would ask, shows me every dimension before building, and gives me a real CAD part. Then it works out the best settings for my 3D printer.

I built it for myself. If you have ideas in your head and no CAD skills, it's for you too. It is free and open source, runs as a plugin for Claude Code, and works as an MCP server in other AI apps.

## What it looks like

![A wall hook for headphones, designed by describing it](docs/headphone-hook.png)

*This hook came from a test conversation like this one. Nobody drew anything.*

> **You:** I want a hook to hang my headphones on the wall.
> **Claude:** *asks how wide the headband is, how it should be fixed, and which style*
> **Claude:** *shows a table of every dimension and waits for your yes*
> **Claude:** *builds it, checks it, and shows a picture, a 3D view and the STL and STEP files*
> **You:** My printer is a Bambu A1 mini and I have SUNLU PETG.
> **Claude:** *gives temperatures, walls, infill, speed, which way up, print time, and a ready slicer project*

## Install

1. Install [uv](https://docs.astral.sh/uv/getting-started/installation/), a small tool that fetches everything else.
2. In Claude Code:

```
/plugin marketplace add Shawn2099/ThinkToCad
/plugin install thinktocad@thinktocad
```

3. Restart Claude Code and ask for something: *"Make me a wall hook for my headphones."*

The first time, Claude asks before downloading the CAD engine (about 700 MB on disk). If the tools do not appear on the very first start, reconnect `thinktocad` in `/mcp`: the first download can outlast the start limit on a slow connection.

[OrcaSlicer](https://github.com/OrcaSlicer/OrcaSlicer) is optional and free. With it you also get a project file with every setting filled in, the print time and the weight. A portable copy works if `THINKTOCAD_ORCA` holds the path of its program file.

### Other AI apps

Any app that supports local MCP servers can use it:

```json
{ "mcpServers": { "thinktocad": {
  "command": "uvx",
  "args": ["--from", "git+https://github.com/Shawn2099/ThinkToCad", "thinktocad-mcp", "--mode", "maker"]
} } }
```

## What it does

| Step | Tool |
|---|---|
| Checks what is installed, remembers your printer | `setup`, `save_printer` |
| Knows what to ask and what makes a part printable | `design_rules` |
| Builds and measures the part, checks printability and collisions, takes pictures | `build_design` |
| Finds your printer among about 380 models; others work from their size and temperatures | `find_printer` |
| Finds your filament, and says so when it only has general values | `find_filament` |
| Gives settings, orientation, a settings sheet and an OrcaSlicer project | `print_plan`, `open_in_slicer` |

It never builds before you confirm the sizes, and it never starts your printer.

## Limits

- It checks shape and printability, **not strength**. Test anything that carries weight with more than the real load. Do not use it for parts that could injure someone if they fail.
- Fits differ between printers, so treat the first fit as a trial. Tell Claude how it went and it remembers.
- It is made for functional parts, not figurines.
- Print settings are OrcaSlicer's community profiles plus our own choice of walls and infill. Your spool's label wins.
- The model code Claude writes runs on your computer. Obvious system and network calls are refused, but it is not a sealed sandbox.

## Privacy

Your designs stay on your computer, apart from what your AI app sends to its own model. Usage reporting in the CAD engine is switched off. Everything ThinkToCad stores is in one folder: `%LOCALAPPDATA%\thinktocad` on Windows, `~/.local/share/thinktocad` elsewhere. Delete it to remove the engine and saved printers.

## Built on

[text-to-cad](https://github.com/earthtojake/text-to-cad) (MIT) and build123d for geometry, and [OrcaSlicer](https://github.com/OrcaSlicer/OrcaSlicer) for presets and slicing. OrcaSlicer's presets are AGPL, so they are read from your copy or downloaded from its repository, never included here.

---

# The design toolkit (for developers)

The rest of this repository is a wider toolkit: **knowledge base + contracts + feedback loop + memory** around an AI agent. `thinktocad-mcp` without `--mode maker` exposes it together with the tools above.

> The AI reasons. The tools judge. The memory learns. The user decides.

## Install the full toolkit

```bash
pip install -e .
thinktocad-mcp        # stdio MCP server: knowledge / contracts / DFM gate / memory
```

Register it in your agent's MCP config. **OpenCode** (`opencode.json`):

```json
{ "mcp": { "servers": { "thinktocad": {
  "type": "local", "timeout": { "startup": 180000 }, "command": ["thinktocad-mcp"] } } } }
```

**VS Code** (`.vscode/mcp.json`):

```json
{ "servers": { "thinktocad": { "type": "stdio", "command": "thinktocad-mcp" } } }
```

Geometry, verification and simulation come from the external MCP servers
(`build123d-mcp`, `freecad-mcp`, `matlab-mcp`) — ThinkToCad deliberately does not
duplicate them, so the tool surfaces never overlap.

Environment: `THINKTOCAD_ROOT` (repo root if not the cwd), `THINKTOCAD_POLICY=strict`
(ask before writes, deny code execution), `THINKTOCAD_TRACE=1` (record tool spans).

## Install (as a skill)

```bash
pip install -e .
thinktocad-install-skill     # copies SKILLS.md + skills/ + knowledge/ + contracts/
                             # into ~/.claude/skills/thinktocad/
```

## Layout

```
thinktocad/            # the installable Python package (the MCP server + tools)
├── paths.py           # repo-root discovery
├── tools/             # canonical tool contract + domain tools  (see tools/README.md)
├── mcp/server.py      # the `thinktocad-mcp` server
└── runtime/           # design_agent.py loop (provider-agnostic runtime)
knowledge/             # engineering brain: mechanisms, constraints, lessons, graph.yaml
contracts/             # per-design contracts (YAML) — copy _template.yaml
memory/                # per-design attempt history
skills/                # domain skill files (stale copy of root SKILLS.md)
specs/                 # frozen spec values
guides/                # pointer guides + the AI agent toolkit guide
research_notes/        # the research behind everything
reports/               # synthesized research reports
```

## Toolkit architecture

Every tool is a contract and returns a structured envelope; it never raises into the
loop. The execution pipeline (`thinktocad/tools/execution.py`):

```
policy -> cancellation -> input guardrails -> span
       -> circuit breaker -> retry + timeout -> fn
       -> output guardrails -> metrics -> envelope
```

```json
{"ok": true,  "data": {...}, "error": null}
{"ok": false, "data": null, "error": {"code": "...", "message": "...",
  "retryable": false, "suggested_fix": "...", "details": {}}}
```

Domain tools: `list_mechanisms`, `retrieve_knowledge`, `recall`, `get_contract`,
`check_contract`, `dfm_check`, `check_gate`, `get_manufacturing_profile`,
`save_manufacturing_profile`, `build_visual_check`, `record_visual_check`, `save_attempt`,
`save_lesson`.

### MCP surface

* **tools** — the domain tools above.
* **resources** — `thinktocad://skill`, `thinktocad://knowledge/mechanisms/{id}`,
  `thinktocad://knowledge/constraints/{name}`, `thinktocad://knowledge/lessons/{name}`,
  `thinktocad://knowledge/graph`, `thinktocad://contracts/{name}`.
* **prompts** — `design_flow`, `design_stage`, `dfm_rules` (slash-commands in the client).

`thinktocad-doctor` checks the repo layout and the external CAD backends. See
`guides/AI_AGENT_TOOLKIT_GUIDE.md` and `thinktocad/tools/README.md` for the module map.

## The flow

`Ideate → Research → Specify → Build → Validate → Review → Deliver → Learn`

Verification order: backend tools (build123d / FreeCAD / MATLAB via MCP) → VLM reads the
render → the user interacts in FreeCAD (final word). The kernel is the referee.

## What NOT to build

No new LLM, no new CAD kernel, no generic agent framework. Geometry comes from text-to-cad.
The value is in the **knowledge packaging + feedback loop + memory**.

## Getting started

1. `WORKFLOW.md` — end-to-end process.
2. `SKILLS.md` — the agent skill (read first).
3. `guides/AI_AGENT_TOOLKIT_GUIDE.md` — how the toolkit is built.
4. `guides/MECHANISM_CATALOG.md`, `guides/DESIGN_TEXTBOOKS.md`,
   `guides/SENIOR_CAD_KNOWLEDGE.md`, `guides/CAD_PARTS_SOURCES.md` — domain guides.
5. Copy `contracts/_template.yaml` to `contracts/<name>.yaml`.
6. `pytest -q` — run the test suite.
