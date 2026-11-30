# ForOurGood implementation tracker

Last reviewed: 2026-11-29.

This checklist compares TraceCAM with the problems and solutions described in:

- [New Path Part 1 — Problems](https://www.youtube.com/watch?v=3OQeuYTP0ZA)
- [New Path Part 2 — Solutions](https://www.youtube.com/watch?v=AyGLVrAe_sM)

The initial review used the transcripts supplied by the user and the current source code. This tracks software capabilities, not proof of physical burn quality. Check an item only when its stated behavior is implemented and verified; record relevant tests or hardware results when updating it.

## Implemented

- [x] **Direction-dependent feed speed.** Horizontal (`feed_x`) and vertical (`feed_y`) feed inputs in mm/min apply to isolation and both clearing modes, including outlines. Segment-angle interpolation matches power (45 degrees uses the average; reverse direction is equivalent). Equal values give constant feed. Legacy settings/projects/sessions inherit their original feed for both axes. Calibration and laser-off rapid travel are unchanged. Covered by directional, session and project regression tests.

- [x] **Direction-dependent laser power.** Isolation, area clearing and inverted clearing show only horizontal (`power_x`) and vertical (`power_y`) power inputs, both required. Equal values give constant power. Older projects/settings with omitted or null axis values populate those inputs from their legacy Power setting. Power interpolates linearly with absolute segment angle (45° uses the average), for hatch and outline segments alike. Feed is configured independently. Calibration retains its sample-power list. Settings, cached paths, and reopened projects preserve this behavior. Regression tests: `tests/test_directional_power.py`. Physical burn calibration remains necessary.
- [x] **Elliptical laser spot compensation.** Separate X/Y spot diameters; isolation and clearing use normalized geometry to compensate for an axis-aligned oval spot. See `tracecam/isolation.py` and `tracecam/workspace.py`.
- [x] **Centered hatch placement.** Hatch lines are distributed symmetrically across each disconnected clearing region's bounds. This does not imply thermal optimization or equal margins around every irregular shape.
- [x] **Tolerance near hatch-count thresholds.** Avoid an extra line when the compensated span exceeds a whole number of hatch intervals by at most 0.0001 mm, capped at 1% of hatch spacing. Lines remain centered and the pad/outline geometry is unchanged. This directly handles the extra-line problem discussed in Part 2; the author's workaround was a tiny negative outline offset. Verified for horizontal/vertical hatching, fine spacing, and values on both sides of the threshold in `tests/test_workspace.py`. This is not heat adaptation or a guarantee of physical coverage.
- [x] **Positive and negative area adjustment.** The Area adjustment setting expands or contracts clearing regions before spot compensation.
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
| [ ] | 2 | Per-pad heat adaptation | Calculate each pad's area and estimate heating using its planned burn and cooling sequence. Adjust power toward a configurable target, respecting a configurable minimum effective power. Validate experimentally; area alone does not capture connected copper heat sinking. |
| [ ] | 3 | Cooling between hatch lines | Add unidirectional hatching and adjustable laser-off travel speed within each pad. Current hatching alternates direction; exported travel uses G0 without a per-move speed. Use a controller-compatible way to enforce cooling travel speed. |
| [ ] | 4 | Finish one pad before moving on | Group each pad's fill, outline, and repetitions into one complete operation. Currently all hatch paths are generated before all finishing outlines. Preserve grouping during later optimization. |
| [ ] | 5 | Controlled hatch-to-outline overlap | Add a configurable overlap or inset so hatch endpoints do not automatically meet the outline centerline. Account for the swept spot to balance coverage and repeated heating. Choose outline start points to provide useful laser-off movement between fill and outline. |
| [ ] | 6 | Thermal ordering for nearby pads | Add a minimum separation between consecutive pads, especially for stencil openings. Define a fallback when no remaining pad satisfies the distance, and visualize the resulting order. |
| [ ] | 7 | Travel optimization | Optimize pad order and path start points while preserving complete-pad processing and thermal separation rules. Current geometry iteration is not a travel optimizer. |
| [ ] | 8 | Automatic hatch orientation per pad | Prefer a configured direction, with an alternative for shapes where that direction performs poorly. Currently one manually selected hatch angle applies to the whole clearing operation. Retain manual control. |
| [ ] | 9 | Independent outline repetitions | Allow extra outline burns for stencil cutting without repeating every fill line. Current Burn repetitions applies to each generated path; outline finishing is on/off. |
| [ ] | 10 | Heat-adaptation preview | Show per-pad area, adjusted power, cooling travel speed, and estimated heating level. Distinguish estimated thermal behavior from geometric footprint coverage. |

Implementation dependencies: establish pad grouping and controllable cooling travel before completing per-pad heat adaptation. Thermal ordering and shortest-travel optimization must share the same constraints.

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

- **2026-11-29:** Implemented direction-dependent feed speed, axis-only UI, cached-path updates and legacy session migration.

- **2026-11-29:** Added automatic save-on-close/session restoration and New workspace, independently of manual project saves.
- **2026-11-29:** Implemented optional direction-dependent laser power, including UI/configuration, generation, cached paths, G-code and project restoration. Split remaining direction-dependent feed work from completed power adaptation.
- **2026-11-28:** Added bounded hatch-count tolerance and regression coverage for centering, thresholds, and footprint containment.
- **2026-11-28:** Created initial tracker from the two supplied transcripts and source-code review. No new machining behavior implemented as part of this documentation change.
