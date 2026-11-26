# TraceCAM

TraceCAM is a planned Python application for generating G-code from PCB artwork to control a laser engraver. It is inspired by FlatCAM, with a focus on a simpler PCB laser workflow, predictable output, and stability.

The intended manufacturing process uses a copper-clad board coated with solder mask ink, laser processing of that coating, and subsequent etching with ferric chloride. Gerber copper-layer files are the intended artwork input.

This repository currently contains project documentation only. The features below are a proposed implementation roadmap, not implemented capabilities.

## Begin with the manufacturing contract

Before implementing Gerber import or a graphical interface, confirm what the laser does to the actual ink:

- **Ink removal:** the laser removes coating where copper should be etched away. Coating must remain over the desired traces and pads.
- **Ink curing:** the laser cures coating over the copper that should remain. This process also requires a confirmed method of removing uncured ink before etching.

Do not assume that the ink supports both processes or that the laser wavelength can cure it. Record the actual material, laser, and experimentally verified workflow. Until confirmed, keep exposure polarity an unresolved project requirement.

Define a bounded board area and a resolved copper image. For an ink-removal workflow, the target exposed area is `board area minus copper to keep`. For a curing workflow, the target is the copper to keep, clipped to the board area. These are target regions; generating laser centerlines also requires accounting for the measured laser mark width.

Gerber dark/clear operations must first be resolved into the copper image. They are separate from the choice of manufacturing exposure polarity. Use the [official Ucamco Gerber specification](https://www.ucamco.com/en/guest/downloads) as the format reference.

Record these inputs before the first machine export:

- Controller model, firmware version, supported G-code dialect, and laser power range.
- Laser model, wavelength, focus arrangement, and measured effective mark width.
- Ink product and whether the process removes or cures it.
- Work area, board dimensions, work origin, axis orientation, and required mirroring.
- Experimentally established feed rate, power, pass count, and hatch spacing.

## Recommended first deliverable

Build a small command-line calibration generator before building the full CAM application. Generate a numbered pattern of lines and filled squares with explicit feed, power, spacing, and pass settings. Produce both a visual preview and a G-code file for one confirmed controller profile.

Use a small coated board sample to determine which settings produce repeatable features through the complete coating and etching process. Record the resulting line widths and gaps. Do not choose production settings from nominal laser spot size alone.

Success means one reproducible calibration job, a preview matching the exported movements, and a recorded process that preserves intended copper. Machine operation is a manual validation step; software tests alone cannot establish the outcome.

## Small implementation steps

| Step | Deliverable | Completion criterion |
| --- | --- | --- |
| 1. Process and machine profile | Document the manufacturing contract above and a small calibration pattern specification. | Exposure polarity and controller behavior are confirmed; unknown settings are explicit. |
| 2. Minimal Python core | Add project packaging, a command-line entry point, validated settings, and explicit travel/exposure movement types. Use millimeters internally. | A synthetic pattern produces deterministic movements without hardware access. |
| 3. Calibration export | Add a postprocessor for one controller, preview output, and the calibration generator. | Output has explicit units, positioning, feed and power; travel and job completion leave the laser off. Complete a manual calibration trial. |
| 4. Synthetic PCB geometry | Define a rectangular board with two pads and a connecting trace directly in code. Resolve the exposure region and generate clipped hatch paths. | Preview shows the intended copper and exposure areas; gaps, boundaries, and mark width are checked. |
| 5. One Gerber copper layer | Evaluate an existing parser against representative files and its license. Implement a clearly documented supported subset first. | Known fixtures match expected dimensions and geometry; unsupported constructs fail clearly. |
| 6. First real board | Combine Gerber import, explicit board bounds, exposure planning, preview, and export. | One small single-sided board can be reproduced with saved settings and verified orientation. |
| 7. Desktop interface | Add file loading, layered preview, settings, validation feedback, and export around the existing core. | The interface and command line generate equivalent output for the same job. |
| 8. Incremental improvements | Add saved projects, additional controllers, path ordering, isolation strategies, and more complete Gerber coverage as separate tasks. | Every addition has a representative regression case and a measurable benefit. |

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

After confirming the process and machine details, implement **one command that exports a calibration pattern and its preview from explicit settings**. This is a small, reviewable foundation that validates the most important unknowns before investing in Gerber support or a desktop interface.
