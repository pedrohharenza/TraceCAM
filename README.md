# TraceCAM

TraceCAM is a planned Python application for generating G-code from PCB artwork to control a laser engraver. It is inspired by FlatCAM and the ForOurGood YouTube channel, with a focus on a simpler PCB laser workflow, predictable output, and stability.

The intended manufacturing process uses a copper-clad board coated with solder mask ink, laser processing of that coating, and subsequent etching with ferric chloride. Gerber copper-layer files are the intended artwork input.

The command-line calibration generator exports GRBL 1.1 G-code, an SVG preview, and reproducible settings. A Gerber importer resolves artwork geometry from the selected layer, and outline isolation generates spot-compensated laser paths with preview and GRBL export. The desktop interface provides interactive inspection, settings, diagnostics, calibration, and export around the same core. Physical calibration on the target machine is still required.

## Desktop application

TraceCAM opens maximized and automatically restores the last session. On normal close it saves an atomic archive at `%LOCALAPPDATA%/TraceCAM/last-session.tracecam` on Windows (Qt's generic application-data directory on other platforms). This is separate from manually saved projects. It embeds open Gerbers and preserves all mode settings, source/boundary selection, layer order/visibility, preview camera, sidebar widths, and current generated paths/footprint. Unfinished setting edits are preserved as text; stale paths are not restored as valid output. Closing during a job waits for completion before saving. A damaged session produces a status message and leaves the application usable. **File → New workspace** starts fresh; that workspace becomes the next saved session when closed. This is save-on-close, not periodic crash recovery.

On Windows, double-click `TraceCAM.pyw` in the project folder to launch without a console. Windows must associate `.pyw` files with Python. The launcher uses the `.venv` next to it, so each new checkout needs its own environment.

For initial setup, create the environment if needed and install the desktop extra from the project directory:

```powershell
.\.venv\Scripts\python -m pip install -e ".[ui]"
```

You can also launch from PowerShell with `.\.venv\Scripts\python -m tracecam ui`.

If needed, create the environment first with `python -m venv .venv`. Installation also provides the `tracecam-ui` desktop entry point. The UI uses Qt for Python (PySide6, including its OpenGL modules); command-line operation does not require Qt. If upgrading an existing installation, rerun the install command above.

1. Select **File → Add Gerbers…** to load one or several artwork layers. Copper, solder mask, paste, legend and outline files are accepted. Each file appears in the right-hand Layers panel with its detected type, color, and visibility checkbox. The list is ordered front to back: the top row is drawn on top. Drag a row by its dotted grip to change the stacking order; the order is saved with the project. Select the **Machining source** separately; visibility and stacking never select a file for laser output.
2. Choose **Isolation**, expand **Machine settings** when needed, and edit spot diameters, board dimensions, origin, contour count, offset, repetitions, feed, and power. **Load settings** accepts isolation, mask-removal, or calibration configs; **Save settings** writes the current validated settings. Repository launches load `examples/isolation.json` initially; installed copies use illustrative defaults.
3. Select **Generate isolation**. The background worker generates and validates the paths, including copper clearance and inaccessible-boundary checks. It displays the paths without calculating the orange burn footprint. Scroll to zoom, drag to pan, and use **Fit** to see the full board. The cursor readout uses millimeters with +Y upward.
4. Review the diagnostics below the viewer. Select a **Location** entry to zoom to an inaccessible boundary. Some topology or bounds errors have no localized geometry; the UI says so. Generation errors appear here too.
5. Optionally select **Calculate burn footprint** to calculate the laser-covered area and prepare its orange preview from the existing paths. Until then, the layer is marked **not calculated**. This action preserves zoom, position, and layer visibility. Its result is reused while the geometry remains unchanged; changed paths or laser settings require regeneration.
6. **Export G-code** writes only `isolation.gcode` (or `calibration.gcode` in Calibration mode) from the validated snapshot. It does not calculate the burn footprint or create an SVG, report, or settings file. **Save diagnostic preview** is a separate optional action that writes preview/settings/report without G-code and calculates a missing footprint for its SVG. Select a parent folder, then enter a new folder name; existing exports are never overwritten. Command-line bundle exports retain their existing output formats.

Right-click the **Exposure** layer row (or an exposure path in the canvas) to choose **Default color**, **Speed gradient color**, or **Power gradient color**. The gradients run from blue through amber to red for the generated job's lower-to-higher values. A legend shows the actual feed range in mm/min or programmed laser power in S units; constant values use one color. These are generated, rounded segment values, including directional settings and heat adaptation—not the current edited controls or measured physical output. Default and gradient exposure colors use the same GPU line renderer when GPU preview is enabled, with CPU fallback otherwise. Use **Edit → Preferences → Customization** to set the exposure line width (1–50 px, default 2 px). **Apply** updates the preview immediately and saves the preference between sessions; **Restore Defaults** selects 2 px. The width applies to all exposure color modes and both renderers. Prepared default-color meshes are reused when switching modes. Color changes preserve the camera, visibility, layer order, and G-code. The mode is saved in projects and sessions. Saved isolation/clearing movements provide their own values; older calibration files without segment data need regeneration before gradients are available.

Switch the operation selector to **Calibration** to edit feeds/powers and generate calibration samples without a Gerber. Its interactive preview numbers the samples; the exported SVG includes the per-sample settings legend.

Calibration has separate **Horizontal feeds**, **Vertical feeds**, **Horizontal powers**, and **Vertical powers** lists. Matching positions in the two feed lists form a row; matching positions in the two power lists form a column. For example, horizontal feeds `300, 600` and vertical feeds `400, 700` create two rows with paired speeds (300/400 and 600/700). Each horizontal/vertical pair of lists must have the same length. Horizontal strokes use X settings, vertical strokes use Y settings, and diagonal strokes blend them by angle, just as in isolation and clearing. This applies to fill lines, separate test lines, and burned text strokes. JSON stores these lists as `speeds_x`, `speeds_y`, `powers_x`, and `powers_y`; missing axis lists inherit the older `speeds`/`powers` values.

Calibration **Hatch angle (degrees)** selects the fill direction: 0 burns toward the right, 90 upward, and other angles create diagonal lines clipped to each square. **Alternate burn direction** reverses every second fill line when enabled; disable it to burn all fill lines in the selected direction, returning with the laser off. These settings do not change the separate horizontal and vertical test lines. Settings files save these as `hatch_angle` and `alternate_hatch`; older files default to 0 degrees and alternating directions. Line overlap accounts for the selected angle and X/Y spot sizes.

**Burn horizontal test lines** and **Burn vertical test lines** independently enable the separate line above and to the right of each calibration square. Disabling either removes that line and its travel moves on every repetition, without changing the square fill or sample positions. Both default to enabled, including in older settings files. Saved settings record `horizontal_test_lines` and `vertical_test_lines`.

**Burn power and speed labels** (`burn_labels`, off by default) adds actual laser text above each sample: `S200` for power and `F600` for speed in mm/min, for example. When axis settings differ, four lines identify both directions: `SX`, `SY`, `FX`, and `FY` followed by their values. **Label font size (mm)** (`font_size`) sets the letter height and defaults to 1.5 mm. **Label Y gap (mm)** (`label_gap_y`) measures from the top of the square to the bottom of the text. Try 0.2 mm for small letters, or leave it blank for automatic spacing. If the horizontal test line would overlap the text, TraceCAM moves the line above the label. The letters burn once after that sample's repetitions, using its directional power and speed. The layout expands as needed to separate labels from neighboring samples and test lines; the full burn footprint must still fit within the machine work area. Labels appear as exposure paths in preview, SVG, and G-code. Weak or strong sample settings can affect text readability. Sample numbers and the SVG legend remain preview-only.

Gerber layer types are informational labels only. Select any imported file as the **Machining source**, then choose the operation explicitly:

- **Isolation** protects the filled artwork and generates paths around it.
- **Area clearing** removes ink inside the filled artwork. For pad openings, select the solder-mask artwork and use this operation.
- **Inverted clearing** removes ink outside the filled artwork but inside a separately selected **Boundary layer**. A closed boundary is required; no file is automatically chosen from its type or extension.

Area clearing and inverted clearing share fill settings: feed, power, passes, line overlap/angle, area adjustment offset in mm (positive expands, negative shrinks), and optional finishing outlines. Both compensate for the laser spot. Negative overlap allows intentional gaps between passes; footprint calculation reports incomplete coverage without blocking export. Clearing generates validated paths first, without calculating the burn footprint. Use **Calculate burn footprint** separately to show the swept area and check for incomplete coverage; this preserves the paths, layer visibility, and camera. G-code export does not calculate a footprint. Diagnostic export calculates it on demand and reuses the result. Projects retain both pending and completed footprint states. Exports are named `area-clearing.gcode` and `inverted-clearing.gcode`, with corresponding diagnostic SVGs. Imported Gerber file polarity does not decide whether the current operation clears inside or outside; the operation selector does.

**Line overlap (%)** controls spacing in isolation, area clearing, inverted clearing, and calibration. New workspaces start at 50%. For hatches, spacing equals the elliptical spot's projected width across the line multiplied by `(1 - overlap_percent / 100)`. Thus a 0.08 × 0.04 mm spot at 50% overlap gives 0.04 mm spacing for vertical lines and 0.02 mm for horizontal lines. Diagonal lines use the projected elliptical width; automatic per-pad perpendicular fallback recalculates spacing for its new direction. Centered clearing grids and calibration grids may reduce that spacing slightly to fit the available span. Overlap describes burn width, not overlapping area or measured heat. Values must be finite and below 100%; negative values intentionally leave gaps. Derived spacing must be at least 0.001 mm for hatches and 0.0001 mm for isolation contours.

Saved settings without `overlap_percent` (or with null) retain their original millimeter spacing. The desktop shows an empty overlap input with **Legacy spacing: … mm**; enter a percentage to adopt spot-relative spacing on the next generation. Existing generated results remain unchanged. New settings save `overlap_percent`; legacy spacing fields are ignored while a percentage is present. The old examples remain usable as legacy configurations.

Clearing completes each disconnected opening before moving to the next: all fill paths, then optional finishing outlines, including hole boundaries. Pieces separated by laser-spot compensation remain grouped with their original opening. Burn repetitions still repeat each individual path. This also applies to inverted clearing, where a connected clearing region counts as one opening. Existing saved results retain their stored movement order; regenerate to use the new order.

Clearing hatch lines all burn in the positive direction of the selected hatch angle (0 degrees: left to right; 90 degrees: bottom to top). **Within-opening laser-off speed (mm/min)** controls returns between lines, repetitions, compensated pieces, and outlines. It defaults to 600 mm/min, including when older settings omit `travel_feed`. Lower speeds provide more time between burns. Initial travel and travel between openings remain rapid. Controlled laser-off moves use `G1` with explicit feed and `S0`. Each exposure restores its own feed and power. Actual cooling depends on the machine and material. Regenerate saved toolpaths to adopt the new direction and speed; previously saved movements remain unchanged.

**Optimize pad travel** is an optional clearing setting (off by default). After each pad's complete movements are generated and heat-adapted, TraceCAM keeps the first pad fixed, orders the rest by actual exit-to-entry distance, and refines the route with bounded pair swaps. It preserves every within-pad movement, repetition, feed, power, and outline start; routes are deterministic, cancellable, and never longer than the original. Generation messages show between-pad travel before/after and the percentage reduction. Reports and projects retain the measured distances and the exact visit order. Distances exclude the initial machine approach and final parking; shorter travel is not a prediction of machining time or improved thermal behavior. Minimum thermal separation between pads is not implemented. Old projects default to optimization off and retain their saved movements until regenerated.

Run `python tools/compare_pad_travel.py path/to/project.tracecam --output comparison.json` to compare regeneration with optimization off/on and verify identical complete-pad movements and heat reports. The checked-in `docs/travel-optimization-comparison.json` records the saved EVSE_controle.GTS workspace comparison: 351 pads, 5299.24 mm → 1085.01 mm between pads (79.5% reduction), with all 19,441 movements preserved inside their pad groups.

Each opening first uses the selected hatch angle. If no usable hatch lines remain after residual-fill planning and export-coordinate rounding, TraceCAM retries that opening at the selected angle plus 90 degrees. Other openings keep their selected direction. Successful retries appear in the generation messages; directional power and feed follow the actual path direction. The laser spot dimensions are unchanged, so pads too small for the spot remain subject to the existing checks. If neither direction produces hatches, any finishing outline is retained.

With **Burn outline after filling** enabled, clearing calculates the outline's elliptical burn footprint first. It subtracts that coverage from the compensated region and assigns the remaining area to a regular, centered grid of safe hatch rows. Each row's endpoints are calculated directly from the residual geometry and the laser spot's rounded ends, including hatch spacing. There is no repeated gap-halving search or separate border-line trimming rule. Symmetric rectangular fills have aligned endpoints; pads fully covered by the outline need no hatch burns. Polygon approximation and export rounding have a small allowance. The exported combined footprint is checked against the original grid's attainable coverage within the existing 0.001 mm geometry tolerance; if that check fails, the original safe grid is retained conservatively. This does not fill intentional wide-spacing gaps or unreachable pad corners. The outline is still burned after filling. With outline finishing disabled, the full safe grid is used. Regenerate existing saved toolpaths to apply this behavior; use **Calculate burn footprint** to inspect coverage against the original openings.

After filling, each closed outline starts at the existing vertex farthest from the previous burn endpoint in the same opening. Travel to that point uses **Within-opening laser-off speed**. This increases the cooling opportunity while preserving every outline segment and its direction. Each outline keeps that start for its repetitions. If an opening has no fill, its first outline retains its original start. Regenerate saved paths to apply this selection.

Clearing also calculates **per-opening heating estimates**. Select **Heating estimates…** after generation to see area, peak index before/after adaptation, power, internal travel speed, burn/cooling times, and target status. Selecting a row zooms to that opening. The dialog enables three optional heat-color layers: blue below 50%, amber 50–80%, and red at least 80% of the heating target (or the job's highest estimate when no target is entered). These colors indicate relative heating, not safe/unsafe temperatures. Burn-footprint coverage remains a separate geometric preview.

**Adapt heat per opening (calibrate first)** defaults to off, including for older settings. Estimates alone do not alter any movements. For automatic adaptation, enter a **Target peak heating (relative index)** and **Minimum effective power (S)**. TraceCAM reduces both directional powers by a common factor first, bounded by the minimum effective power, then slows internal laser-off travel if still needed, bounded by **Minimum cooling travel speed** (illustrative default: 60 mm/min). It preserves burn feeds, geometry, repetitions, and external rapid travel. It never increases burn power. Openings whose target cannot be achieved within those bounds produce a review warning; the report shows the unmet target and actual selected parameters.

The empirical model starts each disconnected opening at zero heat, adds `(S / max_power) / opening_area` per second during burns, and continuously decays heat exponentially. **Cooling response time** is the decay time constant: after that much laser-off time, about 37% of the previous index remains. Its 1-second default is provisional. The index has relative units of seconds/mm², not degrees. It uses programmed feed/power after export rounding, includes fill, outlines, repetitions, and internal laser-off moves, and excludes the initial/external rapid. It does not simulate connected copper heat sinking, heat from adjacent pads, resin absorption, acceleration, controller pauses, or M4 power reduction during acceleration. It is a calibration aid, not a verified temperature prediction or physical damage limit.

To calibrate, first leave adaptation off and compare estimates with small real resin-clearing trials containing different pad sizes and copper connections. Establish the lowest power that still clears resin, choose a provisional target from a pad that clears well, and compare adaptation trials while holding the response-time assumption consistent. Adjust the empirical response time and target together against observations; changing either invalidates earlier comparisons. Confirm complete resin removal and inspect for overheating before using the settings for a board. Physical calibration remains manual and has not been performed by the software implementation.

Projects and last-session archives preserve estimates and the exact adapted movement sequence. Diagnostic `report.json` includes the model version, assumptions, and per-opening values; `settings.json` retains the calibration inputs. Older saved movements open unchanged without invented historical heat estimates; regenerate to calculate them. Heat-color layers start hidden in a new workspace.

All imported files retain their original relative coordinates. One shared translation places the lower-left of the combined initial artwork bounds at the configured artwork origin. Adding files later does not re-anchor existing layers. Isolation and clearing share that origin. Select any appropriate file as the optional boundary: it clips area clearing and supplies isolation bounds, including cutouts. Without a boundary, area clearing uses the source geometry and isolation uses its explicit board rectangle. Finite-width boundary outline strokes use their inner edge conservatively. Import files from the same PCB export and coordinate system; automatic registration and bottom-side mirroring are not performed. Older mask-removal projects are migrated to explicit clearing choices when reopened.

**Cancel operation** interrupts generation for isolation, area clearing, inverted clearing, and other previews, as well as burn-footprint calculation. While it stops, the button reads **Cancelling…**; a geometry-library call already running may need to finish first. Cancellation removes partial machining previews, discards the result and isolation cache, and disables exports until you generate again. Source artwork and the camera are retained. File saves and exports cannot be cancelled midway through writing. Closing while cancellation is pending waits for the worker to finish before saving the session.

Editing settings during generation or burn-footprint calculation keeps the running job and its result on the original settings. Messages identify this, and export and Save Project use the generated snapshot. Your edited controls apply on the next generation; last-session restore retains both the original result and those edits. Settings edited after completion still invalidate the result, and changing the source artwork or operation during a job still discards its outdated result. Export uses the generated snapshot; if a source file changes externally, reopen or regenerate to import the changes. Closing while a worker is active waits for that operation to finish. The UI preserves the same geometry checks and controller requirements as the CLI; it does not connect to or operate the laser.

Desktop tests run headlessly as part of `python run_tests.py` when the UI extra is installed; otherwise they are skipped. Tests cover background completion, stale results, validation errors, holes/orientation, diagnostic navigation, calibration, and byte-equivalent UI/CLI isolation artifacts.

Use **Save Project…** to create a self-contained `.tracecam` file, and **Open Project…** to resume it later. Version 2 projects embed every imported Gerber, the shared alignment anchor, source selections, all operation settings, and the current operation's calculated result, diagnostics, footprint, preview meshes, visibility, and camera. Older single-file projects remain readable. Reopening parses embedded source layers for future operations but restores the saved result without regenerating paths. Switching operations invalidates the current result; regenerate that operation before export. Saving does not calculate a missing burn footprint or generate G-code. Settings-only and calibration projects are also supported. Saves run in the background and replace an existing file only after the new archive is complete.

The desktop preview uses OpenGL on supported systems, including integrated GPUs. Copper and burn footprints become triangle meshes; exposure, travel, board and problem outlines use GPU line meshes. Meshes are prepared in the background worker. Large line layers are partitioned into spatial chunks, and detailed views draw only chunks intersecting the viewport, including a margin for line thickness. Whole segments remain intact across chunk boundaries. Holes, layer controls, cursor-centered zoom and original manufacturing exports are preserved. The bottom of the preview identifies the renderer. Missing modules, unavailable contexts or rendering failures trigger CPU fallback.

At whole-board and intermediate scales, large solid-line layers use cached transparent 256-pixel image tiles anchored to the board. Panning and resizing reuse existing tiles and build only newly exposed cells; close inspection returns to vector lines. Tile construction runs incrementally, with multiple tiles sharing an adaptive time budget targeting 60 FPS. It starts at 8 ms, increases gradually on fast frames, and decreases on frames exceeding 16.7 ms (bounded to 1–12 ms). The renderer also reserves 2 ms of frame headroom and checks time after every geometry chunk instead of imposing a segment-count cap. Measurements include GPU completion during tile-building frames, but not compositor/presentation latency; an individual draw or image readback can still exceed the time target. Newly exposed areas fill in progressively. While zooming, missing sharp tiles temporarily reuse scaled cached tiles from nearby zoom levels; each temporary region is replaced when its sharp tile is ready. A separate protected overview covers the whole board at roughly 1024 pixels across its longest dimension. Once built, this image remains available even when detailed zoom tiles are evicted. It is built incrementally on first display, uses at most 16.6 MiB per solid line layer at normal display densities, and is cleared when replacing the project. Temporary images fill only missing regions, without drawing underneath sharp tiles. Two-pixel gutters keep filtered tile edges continuous. Overviews are keyed by layer, zoom scale, color, line width, and display pixel density, with a 256 MiB image-cache budget. Line meshes store each segment's two endpoints once (16 bytes rather than 144). Supported OpenGL contexts use instanced drawing with shared corners; older contexts expand only the requested chunks. Uploaded vertex buffers use a 128 MiB LRU cache, and both caches are cleared when replacing the displayed job. Cache budgets cover application-owned cached resources, not total process or driver memory. These optimizations do not alter isolation paths, burn-footprint geometry, or G-code.

Burn-footprint GPU meshes use topology-preserving simplification with a fixed 0.0005 mm (half-micron) tolerance on each spatial piece before triangulation. This reduces display detail at every zoom level; it does not change isolation paths, validation, exports, copper geometry, or the exact CPU fallback drawing.

To force CPU rendering for troubleshooting or comparison, set `$env:TRACECAM_RENDERER = "cpu"` before launching. Remove that override with `Remove-Item Env:TRACECAM_RENDERER` to restore automatic GPU selection on the next launch. Headless tests use the CPU renderer. Run `tools/profile_gpu.py` for the native Windows CPU/GPU comparison and `tools/validate_gpu.py` for native visual and resource-lifecycle checks. See `docs/gpu-preview.txt` for results and implementation limits.

The CPU renderer partitions complex burn-footprint previews into adaptive vector tiles in the background worker: dense regions get smaller tiles, while sparse regions retain larger tiles. Coarser overview tiles and the original vector drawing provide fallbacks at smaller screen scales. Pixel-aligned clipping preserves antialiased edges without tile seams. Artwork does not receive mouse hit-testing, so dragging pans immediately. These display optimizations preserve the original manufacturing geometry and exports, but add preparation time and memory use. Measurements and reproduction instructions are in `docs/render-performance.txt`; run `tools/profile_rendering.py --production` to measure the CPU renderer, or `tools/profile_tiling.py --platform windows` to compare adaptive and previous uniform tiling.

Repeatedly viewed footprint tiles use a 64 MiB image cache per preview, with least-recently-used eviction. Images preserve the current zoom and display pixel alignment; one-off zoom resolutions and oversized tiles use vectors. Run `tools/profile_tiling.py --cache --platform windows` for a cache-on/cache-off comparison including panning and changing zoom.

## Mainsail laser metadata

TraceCAM adds a comment header to calibration, isolation and clearing G-code.
The Mainsail laser dashboard reads the first 1,024 bytes. An example header
for the calibration example with an optional material label follows.

```gcode
; MACHINE_MODE: LASER
; GENERATOR: TraceCAM
; MATERIAL: Coated PCB
; WIDTH: 30
; HEIGHT: 30
; ESTIMATED_TIME: 326.8324
; PASSES: 1
; MAX_POWER: 30
; SPEED: 900
```

Enter **Material (optional)** in the machine settings or set `machine.material`
in the JSON configuration. Leave it blank to omit `MATERIAL`. This is a label
only. It accepts up to 64 printable ASCII characters excluding `!`, `?` and `~`.

`WIDTH` and `HEIGHT` measure the powered path centerlines in mm, excluding
laser-off travel and spot diameter. `PASSES` is the configured repetition count.
For varying settings, `SPEED` reports the highest engraving feed in mm/min and
`MAX_POWER` reports the highest programmed S value as a percentage of
`machine.max_power`. Actual output can vary during dynamic power operation.

`ESTIMATED_TIME` sums the travel and engraving times in seconds across the
exported moves, which already include every repetition. It assumes a start at
G54 X0 Y0 and the custom Klipper laser parser's initial feed of 1,500 mm/min.
Rapid moves use the last programmed feed in this estimate. Actual GRBL rapid
speeds, starting position, acceleration, cornering and controller delays can
change runtime. The header only describes the job. It does not change the
GRBL command dialect or select a machine mode.

## Generate outline isolation

After installing the `[gerber]` extra as described below:

```powershell
.\.venv\Scripts\python -m tracecam isolate --input "examples/gerber/PCB_Project-Top Layer.gbr" --config examples/isolation.json --output output/isolation-001
```

This follows the boundaries of combined pads, tracks, and copper pours, including internal openings. It removes narrow bands of ink for subsequent etching; unused copper elsewhere stays protected and remains on the board. It does not hatch-fill large empty areas.

Copy and edit `examples/isolation.json` before use. Its board dimensions, spot size, feed, and power are illustrative, not measured production settings. Board bounds are explicit and are never inferred from copper extents. The `machine` section has the same meaning as for calibration.

| Isolation setting | Meaning |
| --- | --- |
| `board_x`, `board_y`, `board_width`, `board_height` | Rectangular board bounds in G54 millimeters, within the machine work area. |
| `origin_x`, `origin_y` | Placement of the lower-left copper extent, in the same work coordinates. No mirroring is applied. |
| `feed`, `power` | Legacy fallback exposure speed in mm/min and raw S value. Desktop saves mirror the corresponding vertical values for compatibility. |
| `feed_x`, `feed_y` | Horizontal/vertical exposure feed in mm/min for isolation and clearing. The desktop shows these two required fields instead of a single Feed field. Equal values give constant speed. Older files inherit `feed` for missing/null axes. Speeds blend linearly by segment angle (45 degrees uses the average), independent of power. Calibration sample speeds and laser-off G0 travel are unchanged. |
| `power_x`, `power_y` | Horizontal/vertical raw S values, also available for clearing. The desktop shows only these two required power fields; equal values give constant power. Older JSON files with omitted/null axis values inherit `power` when loaded. Power blends linearly by segment angle: 45° uses the average, and reverse moves use the same power. Applies to hatch lines and outlines; feed is configured independently. Calibration patterns retain their specified sample powers. The saved legacy `power` field mirrors vertical power for format compatibility. |
| `contour_count` | Number of offset contour levels, including the first spot-compensated outline. Integer from 1 to 999. |
| `overlap_percent` | Overlap across the spot width between contour levels; finite and below 100. Spacing follows the elliptical spot around the contour. |
| `contour_offset` | Legacy physical-mm spacing, used only when `overlap_percent` is absent or null. Minimum 0.0001 mm. |
| `passes` | Repeat each outline this many times at the same location, from 1 to 100. This does not widen the band. |

The first outline compensates for the axis-aligned elliptical laser spot. With `overlap_percent`, additional contours are offset in coordinates where the elliptical spot becomes a circle, then transformed back. Their separation therefore follows both spot dimensions on straight edges and curves. Legacy `contour_offset` instead offsets in physical millimeters equally in every direction. There is no automatic contour-count calculation from a target band width. Each level can contain many separate loops around pads, tracks, pours, and internal openings; loops can merge or disappear in tight spaces. Sharp inside corners retain a small rounded ink remnant because a finite spot cannot reach their tips.

For example, `contour_count: 3`, `contour_offset: 0.005`, and `passes: 1` generates the first compensated outline plus outlines 0.005 mm and 0.010 mm farther into the non-copper area, burning each once. `passes: 2` repeats every outline in place. To make a continuous cleared band, choose an offset smaller than the measured spot's narrower diameter; larger offsets intentionally leave ink between bands. The example config uses five contours at 0.01 mm spacing and preserves the configured 0.02 Ã— 0.01 mm spot.

Independent contour offsets use up to four worker threads, limited by available CPU count and the number of offsets. Results retain their original order and geometric tolerances; single-offset jobs run without a thread pool. Pending results are bounded to avoid queuing every contour in memory. Run `tools/profile_parallel_contours.py examples/gerber/EVSE_potencia.GTL --output output/parallel-contours.json` to compare one, two, and four workers and check exact output hashes.

The complete-generation API and CLI still calculate the burn footprint in one worker while checking inaccessible copper boundaries on the calling thread. Both calculations finish before returning the complete plan. The desktop instead requests a path-only plan and calculates the footprint separately on demand; all path validation and inaccessible-boundary checks still run during generation. Progress callbacks stay on the calling thread. Run `tools/profile_parallel_geometry.py examples/gerber/EVSE_potencia.GTL --output output/parallel-geometry.json` to compare sequential and concurrent complete-generation calculations with exact output hashes.

Complex burn footprints (at least 20,000 path coordinates) use up to four spatial groups, balanced by coordinate count. Paths stay whole; each group is buffered at the original resolution, and the covered areas are merged before applying the laser spot's X/Y scale. Small jobs use the original single-buffer calculation. Merging can change polygon ordering and floating-point coordinates without changing the laser paths or diagnostics. Run `tools/profile_footprint_groups.py examples/gerber/EVSE_potencia.GTL --output output/footprint-groups.json` to measure grouping, buffering and merging together; add `--generation-only` to compare complete isolation generation and its outputs.

Fresh isolation generation extracts coordinates in bulk and removes consecutive duplicate points with array operations, while retaining Python's four-decimal rounding. Jobs without directional overrides share feed/power settings and expose every path vertex, allowing bounds, burn margins and collapsed segments to be checked in batches without rechecking every repeated pass. Failed batch checks use the general movement validator to preserve diagnostic ordering. Directional jobs, cached edits, arbitrary jobs and exports use the general validator. Run `tools/profile_path_processing.py --output output/path-processing.json` to time path construction and validation and record complete output hashes.

Older isolation configs must replace `isolation_width` and `overlap` with `contour_count` and `contour_offset`. The loader reports a migration error for the old fields. Existing exported files are unchanged.

Paths include a small conservative clearance for imported polygon approximation and export rounding (based on the 0.001 mm importer tolerance). All motion coordinates are rounded to the same four decimals used by G-code; copper clearance and the full elliptical burn bounds are checked after rounding. The SVG uses these same movements. It shows copper in brown, estimated burn bands in orange, exposure centerlines in red, laser-off travel in dashed blue, and detected inaccessible boundaries in magenta. The initial move from the machine's unknown position is not drawn.

Successful exports publish `isolation.svg`, `isolation.gcode`, `settings.json`, and `report.json` together in a new directory. The report records the Gerber hash, translation, movement count, and diagnostics. Reuse `settings.json` with the same source to reproduce the job. GRBL configuration and work-origin requirements are the same as for calibration below. There is no Z motion or machine connection.

If a first offset merges separate copper islands, eliminates internal openings, or leaves inaccessible recesses beyond ordinary inside-corner rounding, the command reports a non-blocking isolation warning. G-code export remains available; warning messages and location markers remain visible for review. These warnings do not distinguish small corners from electrically significant gaps. Magenta marks detected inaccessible boundary sections; a topology-change warning may also occur without a magenta section. Copper-clearance, board/work-area, and movement violations still block export: the command writes diagnostic files, **omits G-code**, and returns exit status 2. Invalid input/configuration fails before publishing any output.

The real reference board still triggers inaccessible-boundary diagnostics with the example 0.02 Ã— 0.01 mm spot. Inspect the preview and use actual measured machine settings; do not reduce the configured spot size just to bypass the check. For a simple software-only successful export, use `tests/fixtures/copper-simple.gbr` with the same example config. These geometry checks are not a netlist connectivity check or a physical etching guarantee. Jobs are limited to 999 offset contours; there is no fixed movement-count cap.

Contours that collapse when rounded to G-code precision (0.0001 mm) are skipped with a non-blocking warning. Their original locations remain marked in the Problems layer and diagnostic preview. The remaining valid paths can be exported; generation still fails if no usable paths remain.

Isolation movement simplification uses `path_tolerance` (default **0.0005 mm**, also available in the UI). It removes unnecessary points before creating movements. This tolerance bounds the initial simplification of the rounded contour. The separate XY microstep setting below can allow additional deviation on short moves. Endpoint rounding is included in the error budget. Each simplified loop must remain closed and simple and pass copper-clearance, board-bounds, and deviation checks; failed attempts retry at smaller tolerances, then retain the original loop. All outputs, including the burn footprint, use the accepted paths. Set `path_tolerance` to **0** to disable both isolation simplification and microstep merging. Existing settings files that omit the field use the new default; saved settings record it explicitly.

**Etching compensation (mm per side)** (`etching_compensation`, default **0**) expands protected copper before calculating isolation paths and laser-spot clearance. For example, 0.02 mm makes a straight 0.30 mm track approximately 0.34 mm wide before etching to allow for lateral copper loss. The offset is equal in all directions even with an elliptical laser spot; contour spacing and repetitions stay unchanged. Holes and gaps shrink, and TraceCAM warns if compensation joins separate copper areas or closes cutouts. Board and burn-footprint limits still apply. The generated Copper preview shows the compensated area; imported artwork stays unchanged. Use test etches to choose the amount. Older settings keep zero compensation, and saved settings/reports include the value.

## Preview a Gerber artwork file

Install the optional import dependencies into a virtual environment (Python 3.10+):

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[gerber]"
.\.venv\Scripts\python -m tracecam preview-gerber --input "examples/gerber/PCB_Project-Top Layer.gbr" --output output/top-copper-001 --origin 5 5 --work-area 100 100
```

Open `output/top-copper-001/copper.svg` in a browser. Brown is the selected artwork and white is empty space. The preview shows artwork dimensions and coordinate ranges, with +X right and +Y up. Source transforms are honored; no additional bottom-layer mirroring is applied. Isolation treats the filled artwork as the area to preserve, regardless of the file's layer label. Decide whether that interpretation is appropriate by reviewing the preview. The `copper.svg` filename is retained for compatibility.

The example imports 100 pads, 143 straight track segments, and one filled region, with an artwork extent of approximately 24 by 34 mm. One selected file is read at a time. `--origin X Y` translates the lower-left artwork extent to those millimeter coordinates; omitting it preserves source coordinates, including negative values. Optional `--work-area WIDTH HEIGHT` rejects artwork outside X=0..WIDTH, Y=0..HEIGHT. It does not clip artwork or define a manufacturing board boundary.

The output directory must be new. `copper.svg` and `import.json` are published together; the report records the source SHA-256, original and placed bounds, translation, object count, copper area, and curve tolerance. The source file is unchanged. This command produces artwork geometry only; use `isolate` for outline laser paths and PCB G-code.

Supported Gerber features:

- Embedded-aperture Gerber with or without X2 attributes, any file-function/layer label, mm or inch units, absolute/incremental coordinates, and leading/trailing zero suppression.
- Circular, rectangular, obround and polygon pads; aperture holes, macros and aperture blocks; straight and circular-arc tracks; straight/curved filled regions and cut-ins.
- Dark/clear operations composed in order. Aperture holes are transparent within the aperture, preserving artwork underneath. Step-and-repeat includes complete objects and regions in each instance.
- Aperture mirroring, rotation and scaling (`LM`, `LR`, `LS`), and legacy image transforms. Recoverable parser notes are shown in the UI and recorded in JSON reports.
- X2 `FilePolarity` is reported as metadata, without changing the drawn image based on the physical layer's meaning. Legacy `IPNEG` images are complemented within the artwork's bounding rectangle, with an explicit import note.
- Zero-width outlines are displayed in the **Outlines** preview layer. They have no material area; isolation requests containing them report that filled shapes or strokes with a width are required.

The file extension and top/bottom designation do not restrict import. This does not guarantee every historical Gerber dialect: malformed/truncated files, unknown commands, external include files, missing aperture definitions and nested aperture-block definitions still produce explicit errors. Legacy RS-274-D files requiring an external aperture table and Excellon drill files are not supported. No unsupported drawing command is deliberately ignored. No layer is automatically judged suitable for PCB isolation from its metadata.

Curves are approximated with a 0.001 mm target tolerance, accounting for image and aperture scaling. Region cut-ins are resolved with even/odd filling. This preview tolerance is not a manufacturing accuracy guarantee.

Parser implementation: [Gerbonara](https://gerbolyze.gitlab.io/gerbonara/) provides unit-aware objects. Version 1.6.3 is pinned and Apache-2.0 licensed. `tracecam/gerber_parser.py` extends it for aperture transforms/blocks, incremental coordinates and correct repeat-block capture; `tracecam/gerber.py` converts and composes the geometry. [Shapely](https://shapely.readthedocs.io/en/stable/) (BSD-3-Clause) provides geometry composition and polygon validation. Calibration remains usable without these optional dependencies.

Run all tests after installing the extra:

```powershell
.\.venv\Scripts\python run_tests.py
```

Small fixtures check known copper areas, clear regions, cut-ins, units, and placement. The real top-layer file is also a regression fixture. Compare the SVG with your PCB editor before relying on the imported artwork for manufacturing.

## Run the calibration generator

Requires Python 3.10 or later; no runtime dependencies are needed. From the repository directory:

```powershell
python -m tracecam calibrate --config examples/calibration.json --output output/calibration-001
```

Copy and edit `examples/calibration.json` for your machine before running its generated G-code. The example values illustrate the format; they are not established processing settings. The controller must explicitly be `grbl-1.1`; other firmware is not yet supported. Select `M3` constant power or `M4` dynamic power explicitly through `laser_mode`.

The GRBL profile requires laser mode `$32=1`, minimum spindle value `$31=0`, and maximum spindle value `$30` matching `max_power`. The generator does not change firmware settings or send commands to a machine. It emits millimeters, absolute positions, feed per minute, and G54 coordinates, and clears temporary G92 offsets. Set G54 zero at the lower-left of the configured usable area. `width` and `height` describe positive usable work coordinates, not machine-coordinate limits. Existing tool-length offsets must be cleared before use. No homing, Z movement, or return-to-origin move is generated.

### Continuous engraving and XY microsteps

Dynamic exports start with `M4 S0` and issue `M5` once at the end. Rapid (`G0`) and feed-controlled (`G1`) travel both specify `S0` to keep the beam off while dynamic mode stays active. Every powered `G1` carries its own feed and power. Re-export existing jobs to use this sequence. Constant-power `M3` retains its per-move command sequence. For the Klipper fork, continuous motion also depends on the controller configuration.

Set **XY microstep** (`machine.xy_step`) to the distance of one microstep on a Cartesian machine with equal X and Y resolution. The default is **0.0125 mm** (80 steps/mm), including for settings that omit this value. Set it to **0** to disable merging. Regenerate saved paths to apply these changes. Existing exported files are unchanged.

TraceCAM checks the rounded coordinates on each axis. If both components are shorter than one step, it tries to join adjacent segments within the same burn. It keeps endpoints and travel boundaries, then calculates directional feed, power, heat estimates and previews from the resulting moves. Single calibration strokes and separate hatch lines cannot be joined across travel.

For isolation, when ordinary simplification leaves short moves, the planner can allow up to half a microstep of total deviation from the original rounded contour (0.00625 mm at the default step). It rechecks loop closure, copper clearance and board limits. Clearing outlines use the same half-step limit and check the elliptical footprint against the opening, including holes. Inward shortcuts also respect the 0.001 mm hatch coverage tolerance. If a safe merge cannot be found, TraceCAM keeps the remaining short moves and warns during isolation or clearing generation. Review warnings before running a file. Controllers with a minimum step requirement may reject those moves.

Configuration fields:

| Field | Meaning |
| --- | --- |
| `machine.material` | Optional material label for the Mainsail dashboard. |
| `machine.width`, `machine.height` | Usable work area in mm, starting at G54 X0 Y0. |
| `machine.max_travel_x`, `machine.max_travel_y` | Maximum positive X/Y travel in mm from the same G54 origin. The usable width/height cannot exceed these limits. |
| `machine.laser_spot_x`, `machine.laser_spot_y` | Full X/Y diameters of the elliptical burn spot in mm (not radii), aligned with the machine axes. |
| `machine.xy_step` | XY microstep distance in mm for isolation and clearing. Default 0.0125, or 0 to disable. |
| `machine.max_power` | Maximum raw S value, matching GRBL `$30`. |
| `calibration.speeds` | Row feed rates in mm/min. |
| `calibration.powers` | Column powers in raw S units, not percentages. |
| `origin_x`, `origin_y` | Lower-left placement of the pattern within the usable area, in mm. |
| `square_size`, `gap` | Filled square size and separation in mm. Each sample has a horizontal line one gap above its square and a vertical line one gap to its right. |
| `overlap_percent` | Overlap across horizontal calibration burns, calculated from `laser_spot_y`. Spacing is adjusted downward to include both square edges. |
| `hatch_spacing` | Legacy maximum centerline spacing in mm, used only when `overlap_percent` is absent or null. |
| `passes` | Positive integer repetition count for each square and both test lines. |

Each speed/power pair produces a filled square plus isolated horizontal and vertical lines, all using the same feed and power. Rows increase along +Y, columns along +X, with a pitch of `square_size + 2 * gap` in both directions to accommodate the test lines. Labels appear only in the preview. The example produces nine samples and 954 movements. The output directory must be new; successful export publishes these files together:

- `calibration.gcode`: laser-off travel, explicit exposure feed/power, and laser-off completion.
- `calibration.svg`: red exposure centerlines, orange estimated burn footprints, and dashed blue travel paths, with numbered sample settings. Open it in a browser. The unknown move from the machine's current position to the first point is not drawn.
- `settings.json`: the complete settings needed to reproduce the job.

The preview and G-code share movement data and four-decimal coordinate precision. The preview sweeps the configured ellipse along each exposure segment. Export validation checks that the entire estimated burn footprint stays inside the usable work area, including the start and end of each exposed line. These checks assume the configured G54 origin is correct; they do not configure firmware travel limits or verify the machine's current position.

Set `laser_spot_x` and `laser_spot_y` from measured burn marks. The default diameters are 0.05 mm along X and 0.03 mm along Y. Horizontal lines help measure the Y diameter; vertical lines help measure the X diameter. The footprint is a geometric estimate: actual marks can vary with material, focus, speed, and power. Rotated ellipses are not yet supported.

Calibration hatch spacing follows `laser_spot_y` and `overlap_percent`; its horizontal lines automatically adapt when the spot size changes. Calibration sample boundaries are not spot-compensated. Legacy millimeter spacing remains supported. Passes overlap in the preview. There is no fixed movement-count or hatch-line-count cap.

Older configuration files need the four new required machine fields: `max_travel_x`, `max_travel_y`, `laser_spot_x`, and `laser_spot_y`. Add actual values for your setup before regenerating; existing exported files are not modified.

Run automated checks with:

```powershell
python run_tests.py
```

The test runner colors passing results green, failures/errors red, and skipped/expected failures yellow using ANSI escape sequences. Set `NO_COLOR` to disable coloring. Standard unittest arguments are supported, for example `python run_tests.py discover -s tests -v -f`. The original `python -m unittest discover -s tests -v` command remains available without this color wrapper.

The core lives in `tracecam/core.py`, renderers in `tracecam/export.py`, and the command-line/export workflow in `tracecam/cli.py`. Optional installation with `python -m pip install -e .` also provides the `tracecam` command.

## Begin with the manufacturing contract

The manufacturing process is established, with two distinct uses for laser processing:

- **Ink removal for circuit fabrication (confirmed):** the laser removes coating where copper should be etched away. Coating remains over the desired traces and pads to protect them during ferric chloride etching. This is the initial implementation focus.
- **Ink curing for PCB overlay text:** laser curing is also possible and used to create PCB overlay text. Treat this as a separate artwork operation, with its own process settings, for a later implementation step.

Record the actual ink, laser, and calibrated settings for each operation. Circuit fabrication uses the confirmed ink-removal process; its exposure polarity is established.

Define a bounded board area and a resolved copper image. For circuit fabrication, the target exposed area is `board area minus copper to keep`. For overlay text curing, the target is the text artwork, clipped to the board area. These are target regions; generating laser centerlines also requires accounting for the measured laser mark width.

Gerber dark/clear operations must first be resolved into the copper image. They are separate from the choice of manufacturing exposure polarity. Use the [official Ucamco Gerber specification](https://www.ucamco.com/en/guest/downloads) as the format reference.

Record these inputs before the first machine export:

- Controller model, firmware version, supported G-code dialect, and laser power range.
- Laser model, wavelength, focus arrangement, and measured effective mark width.
- Ink product and operation: circuit ink removal or overlay text curing.
- Work area, board dimensions, work origin, axis orientation, and required mirroring.
- Experimentally established feed rate, power, pass count, and hatch spacing.

## Recommended first deliverable

Build a small command-line calibration generator before building the full CAM application. Generate a numbered pattern of lines and filled squares with explicit feed, power, spacing, and pass settings. Produce both a visual preview and a G-code file for one confirmed controller profile.

Use a small coated board sample to determine which settings produce repeatable features through the complete coating and etching process. Record the resulting line widths and gaps. Do not choose production settings from nominal laser spot size alone.

Success means one reproducible calibration job, a preview matching the exported movements, and a recorded process that preserves intended copper. Machine operation is a manual validation step; software tests alone cannot establish the outcome.

## Small implementation steps

| Step | Deliverable | Completion criterion |
| --- | --- | --- |
| 1. Process and machine profile | Document the confirmed ink-removal workflow, machine details, and a small calibration pattern specification. | The profile uses ink-removal polarity; controller behavior is confirmed and unknown settings are explicit. |
| 2. Minimal Python core | Add project packaging, a command-line entry point, validated settings, and explicit travel/exposure movement types. Use millimeters internally. | A synthetic pattern produces deterministic movements without hardware access. |
| 3. Calibration export | Add a postprocessor for one controller, preview output, and the calibration generator. | Output has explicit units, positioning, feed and power; travel and job completion leave the laser off. Complete a manual calibration trial. |
| 4. Synthetic PCB geometry | Define a rectangular board with two pads and a connecting trace directly in code. Resolve the exposure region and generate clipped hatch paths. | Preview shows the intended copper and exposure areas; gaps, boundaries, and mark width are checked. |
| 5. One Gerber copper layer | Evaluate an existing parser against representative files and its license. Implement a clearly documented supported subset first. | Known fixtures match expected dimensions and geometry; unsupported constructs fail clearly. |
| 6. First real board | Combine Gerber import, explicit board bounds, exposure planning, preview, and export. | One small single-sided board can be reproduced with saved settings and verified orientation. |
| 7. Desktop interface | Add file loading, layered preview, settings, validation feedback, and export around the existing core. | The interface and command line generate equivalent output for the same job. |
| 8. Incremental improvements | Add saved projects, overlay text curing, additional controllers, path ordering, isolation strategies, and more complete Gerber coverage as separate tasks. | Every addition has a representative regression case and a measurable benefit. |

Keep direct USB/serial control, double-sided registration, drilling, panelization, and broad FlatCAM feature parity outside the first version. Initially, export files for use with the machine's existing sender.

## Proposed architecture

Keep the processing stages separate:

`Gerber input -> resolved copper geometry -> exposure regions -> laser movements -> controller-specific G-code`

The preview should show copper to keep, target exposure, actual laser paths, and laser-off travel as distinct layers. Render movements from the same intermediate representation used by the exporter, so the preview reflects the planned job.

Suggested module boundaries:

- `io`: Gerber adapters and project settings.
- `geometry`: copper image composition, board bounds, transforms, and geometric validation.
- `toolpaths`: hatching, mark-width compensation, passes, and ordering.
- `gcode`: controller profiles and postprocessors.
- `preview`: geometry and movement visualization.
- `cli`: the first user interface.
- `ui`: a later desktop interface.

Choose parser, geometry, and GUI libraries through small evaluations once requirements and sample files are available. Avoid implementing a complete Gerber parser as the first task.

## Stability requirements

- Validate finite coordinates, positive feed rates and spacing, valid pass counts, profile power limits, and job bounds before exporting.
- Require explicit units and origin; make mirroring visible in the preview.
- Reject unsupported input with actionable errors rather than silently dropping artwork.
- Keep original artwork intact; apply transformations as explicit job settings.
- Use deterministic path generation and store the settings needed to reproduce a job.
- Write completed exports atomically to avoid leaving a partial file that looks ready to run.
- Test geometric results as well as text output: holes, clear regions, narrow gaps, board clipping, and unit conversion are important cases.
- Verify laser-off travel, laser-off completion, and invalid-setting rejection for each supported controller profile.

Controller commands must follow the confirmed firmware. For example, GRBL documents different behavior for constant-power `M3` and dynamic-power `M4`; do not assume those semantics apply to every machine. Consult the [official GRBL laser-mode documentation](https://github.com/gnea/grbl/blob/master/doc/markdown/laser_mode.md) when implementing a GRBL profile.

## First implementation task

Using the confirmed ink-removal process and after documenting the machine details, implement **one command that exports a calibration pattern and its preview from explicit settings**. This is a small, reviewable foundation that validates machine output and process settings before investing in Gerber support or a desktop interface.
