# Offshape

Lightweight local **AI-CAD collaborative workbench** powered by OpenCASCADE (`build123d` B-Rep kernel) and a pure-static Web 3D/2D review & annotation UI (`three-cad-viewer` + OCCT `HLRBRep_Algo` vector views + `Konva.js`).

## Key Principles

- **100% Pure-Source Nix Build**: Every single dependency—OpenCASCADE 8.0.1, `OCP` (`novtk`), `py-lib3mf` (backed by `nixpkgs.lib3mf`), `build123d 0.14.0`, `ocp-tessellate`, and the static TypeScript Web bundle (`buildNpmPackage` + `nixpkgs.esbuild`)—is built strictly from source or standard `nixpkgs`. Zero third-party `.whl` or prebuilt `.so` downloads.
- **Exact B-Rep Geometry & Projections**: All solid modeling, `BRepCheck_Analyzer` validation, AABB + exact B-Rep boolean collision checks, analytic cylinder/plane extraction, and hidden-line-removal (HLR) 4-view orthographic drawings are computed by OpenCASCADE C++.
- **Zero AI SDK Coupling**: Communicates with any AI Agent Harness (`pi`, `Claude Code`, `Codex`, custom scripts) via the atomic `.offshape/` filesystem queue and kernel-level file watching (`watchfiles`). Agents work smoothly even inside completely offline sandboxes.
- **Dual Static Frontend Entrypoints**: Served locally by `offshape serve` (`http://127.0.0.1:8765/#token=...`) or via GitHub Pages (`https://<org>.github.io/offshape/#ws=ws://127.0.0.1:8765/ws/ui&token=...`), plus zero-dependency single-file offline `viewer.html` exports.

## Quick Start

### Build & Run with Nix

```bash
# Build the complete pure-source offshape package (includes embedded static web UI & typst)
nix build

# Enter development shell
nix develop

# Run automated test suite (M1-M4)
nix develop -c pytest -v
```

### Build & Export the Example Assembly

```bash
# Validate B-Rep & collisions, tessellate, and generate 4-view HLR SVG
offshape build examples/bracket.py

# Export STEP, STL, 3MF, DXF, Typst vector PDF engineering drawing, and single-file offline HTML
offshape export examples/bracket.py -o exports/bracket --formats step,stl,3mf,dxf,pdf,html
```

### Interactive AI-CAD Review Loop

1. In your terminal, start the lightweight local bridge server (~35MB resident, no OCCT in-process):
   ```bash
   offshape serve examples/bracket.py
   ```
2. Open the printed Local UI or GitHub Pages URL in your browser.
3. In your AI Coding Agent, prompt:
   > Run `offshape onboard`
4. Annotate in the browser using **📌 Pin** (B-Rep Face/Edge callouts), **📏 Dim** (exact analytic B-Rep measurements), **✏️ Sketch** (locked-camera `Konva.js` 2D markup), and **Global Prompt**, then click **Commit** to atomically wake the waiting Agent.

## CLI Reference

| Command | Description |
| --- | --- |
| `offshape serve [MODEL]` | Start HTTP static UI + authenticated `/ws/ui` bridge (`--port`, `--watch-model`, `--watch-parent`, `--idle-timeout`) |
| `offshape onboard` | Print current session info & Agent loop SOP (100% offline) |
| `offshape wait --after N` | Zero-polling `watchfiles` blocking wait for next user commit `seq > N` |
| `offshape progress "msg"` | Atomically update `.offshape/status.json` for live Web UI status banner |
| `offshape build [MODEL]` | Run model in isolated subprocess, validate B-Rep & pairwise collisions, publish `.offshape/scene/rev_NNNN` |
| `offshape export [MODEL]` | Export `step`, `stl`, `3mf`, `dxf`, `pdf` (Typst A4/A3 drawing + BOM), and standalone `html` |

## Profiling and coverage

Run these commands from the repository root inside `nix develop`. The queue benchmark measures the median time to fetch the next published commit from a populated workspace. It excludes CLI startup and fixture creation. Change `--commits` to measure how lookup scales with history. The bracket benchmark times fresh CLI processes and profiles a DXF/HTML export with the model already loaded.

```bash
python benchmarks/review_queue.py --commits 1000 --profile /tmp/queue.prof
python benchmarks/bracket.py --profile /tmp/bracket.prof
python -m pstats /tmp/bracket.prof   # enter: sort cumulative, then: stats 20
```

The Python coverage run includes the CLI and bridge subprocesses started by pytest. The browser test starts an isolated bridge, loads the example bracket in Chromium, submits a marked-up drawing, and reports source-mapped line coverage for the web application.

```bash
coverage erase
coverage run -m pytest
coverage report -m
cd web
npm ci --ignore-scripts
npm test
npm run test:browser  # requires chromium on PATH or CHROMIUM_BIN=/path/to/chromium
```
