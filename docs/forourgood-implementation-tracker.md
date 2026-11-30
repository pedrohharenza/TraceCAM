# ForOurGood implementation tracker

Last reviewed: 2026-11-30.

This checklist compares TraceCAM with the problems and solutions described in:

- [New Path Part 1 — Problems](https://www.youtube.com/watch?v=3OQeuYTP0ZA)
- [New Path Part 2 — Solutions](https://www.youtube.com/watch?v=AyGLVrAe_sM)

The initial review used the transcripts supplied by the user and the current source code. This tracks software capabilities, not proof of physical burn quality. Check an item only when its stated behavior is implemented and verified; record relevant tests or hardware results when updating it.

## Implemented

- [x] **Spot-relative line overlap in all modes (user request).** Desktop isolation, area clearing, inverted clearing, and calibration use Line overlap (%) instead of millimeter spacing. Hatches use projected elliptical spot width across the path; perpendicular fallback recalculates spacing. Isolation offsets in spot-normalized coordinates. New workspaces start at 50%; old projects retain legacy spacing until an overlap is entered. Negative overlap supports intentional gaps. Verified in `tests/test_overlap.py`.

- [x] **Between-pad travel optimization.** Optional Optimize pad travel setting defaults off. Keep the first pad fixed, use actual rounded exit/entry coordinates for nearest-next routing, then apply bounded directed pair swaps. Preserve complete pad blocks, internal movements, heat adaptation, and stable opening IDs. Deterministic ties, a 200,000-evaluation budget, cancellation checkpoints, and comparison with the original prevent regressions in route length. Messages, diagnostics, projects, and sessions preserve route metrics. Tested in `tests/test_routing.py`; saved EVSE comparison in `docs/travel-optimization-comparison.json` reduces between-pad distance by 79.5% with identical pad movements. Thermal separation remains future work below; this does not optimize internal path starts or predict time/temperature.

- [x] **Automatic hatch orientation per pad.** Prefer the configured angle. When an opening has no usable hatch lines after residual-fill planning and export rounding, retry only that opening at +90 degrees. Report successful retries; retain spot dimensions, finishing outlines, and actual-direction feed/power. This handles missing hatches, not coverage-gap or thermal optimization. Covered by perpendicular-fallback and outline-only pad tests in `tests/test_workspace.py`.

- [x] **Cancel active generation.** Desktop Cancel operation cooperatively stops isolation, clearing, preview, and footprint jobs. Dense path/geometry loops check a per-operation cancellation event; in-flight native geometry calls finish before stopping. Cancelled and late queued results cannot become exportable, partial machining layers and isolation caches are discarded, and a fresh job can start afterward. File writes are not cancellable. Tested in `tests/test_cancellation.py`.

- [x] **Per-opening heating estimates and optional software adaptation.** `opening-heat-index-v1` integrates normalized power per opening area with exponential decay over the complete rounded burn/cooling sequence. Estimates alone preserve movements. Opt-in adaptation requires an explicit target and minimum effective power, scales directional power first, then slows internal cooling travel within a configured bound. Unreachable targets produce review warnings. Burn feed, geometry, grouping, repetitions, and external rapid travel are preserved. Model defaults are illustrative; physical calibration remains below.
- [x] **Heat-adaptation preview and persistence.** Heating estimates dialog shows per-opening area, before/after peak, power scale/range, cooling speed, burn/cooling times, and target status; selecting a row zooms to it. Optional three-band heat layers compare estimated peak with the target or job maximum, explicitly without safety or temperature claims. Projects/sessions retain reports and adapted movements, and diagnostic JSON includes the model and assumptions. Covered by `tests/test_thermal.py`.

- [x] **Outline start-point selection.** After fill or a preceding outline in the same opening, start each closed outline at its farthest existing rounded vertex from the previous burn endpoint. This maximizes straight laser-off travel to the outline using the configured within-opening speed, preserving directed segments, power/feed, and repetition counts. Repetitions retain the selected start. If no preceding burn exists in the opening, retain the original start. Covered by directed-edge, travel-distance, hole, repetition, tie, and project-restoration tests.

- [x] **Outline-first residual hatch planning.** Calculate the outline burn footprint in ellipse-normalized coordinates, subtract it from the compensated region, and assign remaining area to nearest hatch-row strips. Solve endpoint positions directly from residual polygon vertices and the spot end-cap geometry, with allowances for polygon approximation and export rounding. No halving search or special border-line rule. Fully outline-covered pads omit hatches. A final combined-footprint check preserves attainable coverage within 0.001 mm; numerical ambiguity or loss retains the original safe grid. Physical spot limits, holes, direction, and execution order remain unchanged. Tests cover analytic rectangular gaps, symmetry, outline-only pads, curves, holes, both clearing modes, and saved rounded-pad geometry.

- [x] **Cooling between hatch lines.** Clearing hatches burn in the positive direction of the configured hatch angle, including fragments around holes. Within-opening laser-off speed (`travel_feed`, default 600 mm/min) controls returns between fill lines, repetitions, split pieces, and outlines. Initial and between-opening travel remains rapid. Controlled travel exports as `M5` followed by `G1` with explicit feed and `S0`; subsequent exposure restores burn feed/power. Settings and stored movements retain travel speed; older stored rapid moves remain readable. Covered by direction, export, validation, and project tests. Physical cooling time depends on machine motion and needs experimental calibration.

- [x] **Finish one opening before moving on.** Area and inverted clearing group each opening before spot compensation, then execute all its fill paths followed by its optional outlines (including hole boundaries). Compensation-split pieces stay together. Burn repetitions still repeat each individual path. Preview and export share the ordered movements; saved results retain their stored sequence until regenerated. Covered by opening-order, split-region, hole, repetition, and project restoration regressions in `tests/test_workspace.py`.

- [x] **Direction-dependent feed speed.** Horizontal (`feed_x`) and vertical (`feed_y`) feed inputs in mm/min apply to isolation and both clearing modes, including outlines. Segment-angle interpolation matches power (45 degrees uses the average; reverse direction is equivalent). Equal values give constant feed. Legacy settings/projects/sessions inherit their original feed for both axes. Calibration and laser-off rapid travel are unchanged. Covered by directional, session and project regression tests.

- [x] **Direction-dependent laser power.** Isolation, area clearing and inverted clearing show only horizontal (`power_x`) and vertical (`power_y`) power inputs, both required. Equal values give constant power. Older projects/settings with omitted or null axis values populate those inputs from their legacy Power setting. Power interpolates linearly with absolute segment angle (45° uses the average), for hatch and outline segments alike. Feed is configured independently. Calibration retains its sample-power list. Settings, cached paths, and reopened projects preserve this behavior. Regression tests: `tests/test_directional_power.py`. Physical burn calibration remains necessary.
- [x] **Elliptical laser spot compensation.** Separate X/Y spot diameters; isolation and clearing use normalized geometry to compensate for an axis-aligned oval spot. See `tracecam/isolation.py` and `tracecam/workspace.py`.
- [x] **Centered hatch placement.** Hatch lines are distributed symmetrically across each disconnected clearing region's bounds. This does not imply thermal optimization or equal margins around every irregular shape.
- [x] **Tolerance near hatch-count thresholds.** Avoid an extra line when the compensated span exceeds a whole number of hatch intervals by at most 0.0001 mm, capped at 1% of hatch spacing. Lines remain centered and the pad/outline geometry is unchanged. This directly handles the extra-line problem discussed in Part 2; the author's workaround was a tiny negative outline offset. Verified for horizontal/vertical hatching, fine spacing, and values on both sides of the threshold in `tests/test_workspace.py`. This is not heat adaptation or a guarantee of physical coverage.
- [x] **Positive and negative area adjustment.** The Area adjustment offset setting expands or contracts clearing regions before spot compensation.
- [x] **Direct G-code generation.** No external FlatCAM scaling/unscaling or text-editor reformatting is required for supported operations.
- [x] **Reusable projects and settings.** Projects retain imported sources and operation settings, reducing repeated setup.
- [x] **Automatic last-session restoration.** Normal close atomically saves a separate session archive with embedded Gerbers, all mode settings (including unfinished edits), layer state, camera, sidebar widths, and current generated output. Startup restores it; File → New workspace starts fresh. No periodic crash recovery is implemented. Covered by `tests/test_session.py`.
- [x] **Multiple aligned Gerber sources.** Sources share an alignment transform; any source can be selected for machining without its inferred layer type dictating the operation.
- [x] **Area and inverted clearing.** Clear the selected artwork or the region between an explicit boundary and the selected artwork.
- [x] **Optional outline finishing.** Clearing can include the compensated region's boundary. Independent outline repetitions remain missing below.
- [x] **Geometric burn-footprint preview.** Calculate coverage separately from path generation. This is not a heat simulation.
- [x] **Wide hatch spacing allowed.** Spacing greater than the spot width does not block generation; coverage gaps can be reported when calculating the footprint. This is a user-requested capability, not a video-derived requirement.

## Remaining work, in recommended order

| Done | Priority | Capability | Current behavior / completion criteria |
| --- | --- | --- | --- |
| [ ] | 2 | Physical calibration of per-pad heat adaptation | Software estimation, adaptation, and preview are implemented. Validate the empirical response time, heating target, minimum effective power, and cooling-speed bound on real resin-clearing trials. Area alone does not capture connected copper heat sinking; no physical validation is claimed. |
| [ ] | 6 | Thermal ordering for nearby pads | Add a minimum separation between consecutive pads, especially for stencil openings. Define a fallback when no remaining pad satisfies the distance, and visualize the resulting order. |
| [ ] | 9 | Independent outline repetitions | Allow extra outline burns for stencil cutting without repeating every fill line. Current Burn repetitions applies to each generated path; outline finishing is on/off. |

Implementation dependencies: pad grouping, cooling travel, and software heat adaptation are implemented; experimental calibration is the next heat-adaptation step. Between-pad distance optimization is implemented without thermal separation; future thermal ordering must restrict eligible next pads before distance optimization.

## Broader issues mentioned in Part 1

These were identified as future work by the author, rather than solved in these two videos.

- [ ] **Drilling workflow and registration:** drill-data import, drilling toolpaths, and alignment verification are not currently provided.
- [ ] **Laser-to-spindle alignment assistance:** physical registration/offset calibration is not provided. Shared Gerber coordinates alone do not solve physical machine alignment.
- [ ] **Via fabrication support:** determine the physical via-making process before defining software requirements; CAM changes alone cannot implement it.

## Validation notes

- The author reported successful stencil experiments, but said his latest pad-clearing changes had not yet been fully tested on a PCB at the time of Part 2.
- A heating target is an empirical process setting, not a guaranteed temperature limit. Resin thickness, material, beam characteristics, and connected copper affect results.
- Existing elliptical compensation solves geometric accuracy, not direction-dependent energy density.
- Rewriting TraceCAM in another language or replacing geometry libraries is not a requirement derived from these videos. The author's language/library discussion is separate from the functional gaps above.

## Change log

- **2026-11-30:** Added optional complete-pad travel optimization, persisted route metrics, cancellation/determinism/preservation tests, and a reproducible saved-project before/after comparison (79.5% between-pad distance reduction).

- **2026-11-30:** Replaced guide-based hatch trimming and gap halving with outline-first residual-fill planning and direct elliptical end-cap calculations. Added analytic gap and outline-only pad tests.

- **2026-11-30:** Replaced sequential hatch trimming with simultaneous candidate checks and common inset backoff, fixing unequal hatch lengths on symmetric narrow pads. Regression tests verify matching endpoints, reversed input order, and retained coverage.

- **2026-11-30:** Added per-opening perpendicular hatch fallback when the selected direction produces no usable hatch lines. Covered both clearing modes, horizontal/vertical/diagonal selections, directional feed/power, and outline-only tiny pads.

- **2026-11-30:** Refined border hatches: preserve interior spacing, omit only coverage-redundant lines outside the inner guide, and shorten retained border lines according to residual coverage. Verify the final combined footprint and restore paths when needed.

- **2026-11-30:** Fixed irregular hatch spacing caused by deleting coverage-redundant lines. Automatic overlap reduction now preserves every hatch line and only shortens endpoints. Added circular-pad spacing tests for both clearing modes, overlapping/nonoverlapping spacing, and three hatch angles.

- **2026-11-30:** Added desktop cancellation with cooperative worker checkpoints, late-result rejection, and restart tests for isolation and both clearing modes.

- **2026-11-30:** Added an empirical per-opening heat model, optional bounded power/cooling adaptation, selectable heat report and color overlays, and project/session/diagnostic persistence. Automatic adaptation defaults off; physical calibration remains uncompleted.

- **2026-11-30:** Implemented automatic outline start selection for maximum laser-off separation from the previous burn within each opening.

- **2026-11-30:** Reproduced the outermost untrimmed hatch from the saved rounded pad. Applied the existing 0.001 mm geometry tolerance to combined coverage checks; added its pad geometry as a regression fixture and verified endpoint separation with 0.04 × 0.08 mm spot and 0.04 mm hatch spacing.

- **2026-11-30:** Improved corner trimming to consider neighboring hatch coverage, with sequential footprint updates and a final combined-coverage check. Added a rounded-pad regression showing greater endpoint separation without lost modeled coverage.

- **2026-11-30:** Added automatic spot-based hatch endpoint separation with local rounded-coordinate coverage checks. Kept outline start-point selection as separate remaining work.

- **2026-11-30:** Made clearing hatching unidirectional and added configurable within-opening laser-off travel speed, including export and saved-movement support.

- **2026-11-30:** Implemented complete-opening clearing order, retaining split pieces, hole outlines, and per-path repetitions within each opening.

- **2026-11-29:** Implemented direction-dependent feed speed, axis-only UI, cached-path updates and legacy session migration.

- **2026-11-29:** Added automatic save-on-close/session restoration and New workspace, independently of manual project saves.
- **2026-11-29:** Implemented optional direction-dependent laser power, including UI/configuration, generation, cached paths, G-code and project restoration. Split remaining direction-dependent feed work from completed power adaptation.
- **2026-11-28:** Added bounded hatch-count tolerance and regression coverage for centering, thresholds, and footprint containment.
- **2026-11-28:** Created initial tracker from the two supplied transcripts and source-code review. No new machining behavior implemented as part of this documentation change.
