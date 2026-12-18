"""Validated configuration and controller-independent calibration movements."""

from .cancellation import checkpoint
from .spacing import validate_overlap, spot_spacing
from .lettering import HEIGHT as LABEL_HEIGHT, LINE_PITCH, label_text, text_width, strokes

from dataclasses import dataclass
import math


def number(name, value, minimum=0, *, positive=False):
    if (type(value) not in (int, float) or not math.isfinite(value)
            or value < minimum or (positive and value == minimum)):
        raise ValueError(f"{name} must be a finite number {'greater than' if positive else '>='} {minimum}")


@dataclass(frozen=True)
class Machine:
    controller: str
    width: float
    height: float
    max_power: float
    laser_mode: str
    max_travel_x: float
    max_travel_y: float
    laser_spot_x: float
    laser_spot_y: float
    material: str = ""
    xy_step: float = 0.0125

    def __post_init__(self):
        # Keep user text on one comment line and exclude GRBL realtime bytes.
        if (not isinstance(self.material, str) or len(self.material) > 64
                or any(not ' ' <= char <= '~' or char in '!?~' for char in self.material)):
            raise ValueError("material must be up to 64 printable ASCII characters without !, ? or ~")
        number("xy_step", self.xy_step)
        if self.controller != "grbl-1.1":
            raise ValueError("controller must be grbl-1.1; other controllers are not supported")
        if self.laser_mode not in ("M3", "M4"):
            raise ValueError("laser_mode must be M3 or M4")
        for name in ("width", "height", "max_power", "max_travel_x", "max_travel_y",
                     "laser_spot_x", "laser_spot_y"):
            number(name, getattr(self, name), positive=True)
        if self.width > self.max_travel_x or self.height > self.max_travel_y:
            raise ValueError("work area width/height must not exceed maximum X/Y travel")
        if min(self.laser_spot_x, self.laser_spot_y) < 0.001:
            raise ValueError("laser spot X/Y diameters must be at least 0.001 mm")


@dataclass(frozen=True)
class Calibration:
    speeds: list[float]
    powers: list[float]
    origin_x: float
    origin_y: float
    square_size: float
    gap: float
    hatch_spacing: float = .1
    passes: int = 1
    overlap_percent: float | None = None
    hatch_angle: float = 0
    alternate_hatch: bool = True
    horizontal_test_lines: bool = True
    vertical_test_lines: bool = True
    burn_labels: bool = False
    speeds_x: list[float] | None = None
    speeds_y: list[float] | None = None
    powers_x: list[float] | None = None
    powers_y: list[float] | None = None
    font_size: float = LABEL_HEIGHT
    label_gap_y: float | None = None

    def __post_init__(self):
        validate_overlap(self.overlap_percent)
        number('font_size', self.font_size, minimum=.001)
        if self.label_gap_y is not None:
            number('label_gap_y', self.label_gap_y)
        if type(self.hatch_angle) not in (int, float) or not math.isfinite(self.hatch_angle):
            raise ValueError('hatch_angle must be a finite number')
        for name in ('alternate_hatch', 'horizontal_test_lines', 'vertical_test_lines', 'burn_labels'):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f'{name} must be a boolean')
        for name in ('speeds', 'powers', 'speeds_x', 'speeds_y', 'powers_x', 'powers_y'):
            values = getattr(self, name)
            if values is None and name.endswith(('_x', '_y')):
                continue
            if not isinstance(values, list) or not values:
                raise ValueError(f"{name} must be a nonempty list")
            for value in values:
                number(name, value, positive=True)
                if round(value, 4) <= 0:
                    raise ValueError(f'{name} is too small for export precision')
        for name in ('speeds', 'powers'):
            if len(self.axis_values(name, 'x')) != len(self.axis_values(name, 'y')):
                raise ValueError(f'Horizontal and vertical {name} must have the same number of entries')
        for name in ("origin_x", "origin_y"):
            number(name, getattr(self, name))
        for name in ("square_size", "gap"):
            number(name, getattr(self, name), positive=True)
        if self.overlap_percent is None:
            number('hatch_spacing', self.hatch_spacing, positive=True)
            if self.hatch_spacing < 0.001 or self.hatch_spacing > self.square_size:
                raise ValueError("hatch_spacing must be between 0.001 mm and square_size")
        if self.gap < 0.001 or self.square_size < 0.001:
            raise ValueError("gap and square_size must be at least 0.001 mm")
        if type(self.passes) is not int or self.passes < 1:
            raise ValueError("passes must be a positive integer")

    def axis_values(self, name, axis):
        values = getattr(self, f'{name}_{axis}')
        return getattr(self, name) if values is None else values


@dataclass(frozen=True)
class Travel:
    x: float
    y: float
    feed: float | None = None


@dataclass(frozen=True)
class Expose:
    x: float
    y: float
    feed: float
    power: float


@dataclass(frozen=True)
class Sample:
    index: int
    x: float
    y: float
    feed: float
    power: float
    feed_x: float | None = None
    feed_y: float | None = None
    power_x: float | None = None
    power_y: float | None = None


def validate_directional_power(power_x, power_y, maximum=None):
    for name, value in (('power_x', power_x), ('power_y', power_y)):
        if value is not None:
            number(name, value, positive=True)
            if round(value, 4) <= 0:
                raise ValueError(f'{name} is too small for export precision')
            if maximum is not None and (value > maximum or round(value, 4) > maximum):
                raise ValueError(f'{name} exceeds machine max_power')


def validate_directional_feed(feed_x, feed_y):
    for name, value in (('feed_x', feed_x), ('feed_y', feed_y)):
        if value is not None:
            number(name, value, positive=True)
            if round(value, 4) <= 0:
                raise ValueError(f'{name} is too small for export precision')


def path_exposures(points, feed, power, power_x=None, power_y=None, feed_x=None, feed_y=None):
    """Blend axis power/feed linearly by absolute segment angle, independent of sign.

    Points are the actual rounded output coordinates. Missing axis values use
    the ordinary power/feed settings. Geometry is unchanged.
    """
    if power_x is None and power_y is None and feed_x is None and feed_y is None:
        for index, (x, y) in enumerate(points[1:]):
            if index % 512 == 0:
                checkpoint()
            yield Expose(x, y, feed, power)
        return
    px = power if power_x is None else power_x
    py = power if power_y is None else power_y
    fx = feed if feed_x is None else feed_x
    fy = feed if feed_y is None else feed_y
    for index, ((x0, y0), (x, y)) in enumerate(zip(points, points[1:])):
        if index % 512 == 0:
            checkpoint()
        fraction = math.atan2(abs(y-y0), abs(x-x0)) / (math.pi/2)
        yield Expose(x, y, fx * (1-fraction) + fy * fraction, px * (1-fraction) + py * fraction)


@dataclass(frozen=True)
class Job:
    machine: Machine
    calibration: Calibration
    moves: tuple[Travel | Expose, ...]
    samples: tuple[Sample, ...]

    @property
    def passes(self):
        return self.calibration.passes

    title = 'calibration'


@dataclass(frozen=True)
class MotionJob:
    machine: Machine
    moves: tuple[Travel | Expose, ...]
    passes: int
    title: str = 'isolation'
    heat_reports: tuple = ()
    travel_report: object | None = None


def _calibration_hatch(size, spacing, angle, alternating):
    """Clip parallel lines to a square, without requiring optional geometry packages."""
    radians = math.radians(angle % 360)
    ux, uy = math.cos(radians), math.sin(radians)
    ux = 0.0 if abs(ux) < 1e-12 else ux
    uy = 0.0 if abs(uy) < 1e-12 else uy
    nx, ny = -uy, ux
    projections = [nx*x + ny*y for x, y in ((0, 0), (size, 0), (0, size), (size, size))]
    low, high = min(projections), max(projections)
    ratio = (high-low) / spacing
    if not math.isfinite(ratio):
        raise ValueError('square_size / hatch_spacing must be finite')
    intervals = max(1, math.ceil(ratio))
    # Axis-aligned fills retain the original edge rows. For angled fills,
    # center rows in equal-width strips to avoid zero-length corner strokes.
    cardinal = ux == 0 or uy == 0
    for index in range(intervals + 1 if cardinal else intervals):
        if index % 512 == 0:
            checkpoint()
        offset = low + (high-low) * (index if cardinal else index+.5) / intervals
        px, py = nx*offset, ny*offset
        start, end = -math.inf, math.inf
        for position, direction in ((px, ux), (py, uy)):
            if direction:
                a, b = -position/direction, (size-position)/direction
                start, end = max(start, min(a, b)), min(end, max(a, b))
        points = [(min(size, max(0.0, px+t*ux)), min(size, max(0.0, py+t*uy)))
                  for t in (start, end)]
        if alternating and index % 2:
            points.reverse()
        yield points


def generate(machine: Machine, settings: Calibration) -> Job:
    feeds = list(zip(settings.axis_values('speeds', 'x'), settings.axis_values('speeds', 'y')))
    powers = list(zip(settings.axis_values('powers', 'x'), settings.axis_values('powers', 'y')))
    if max(value for pair in powers for value in pair) > machine.max_power:
        raise ValueError("sample power exceeds machine max_power")
    size, gap = settings.square_size, settings.gap
    pitch_x = pitch_y = size + 2 * gap
    extent_x = size + (gap if settings.vertical_test_lines else 0)
    test_line_y = size + gap
    extent_y = test_line_y if settings.horizontal_test_lines else size
    if settings.burn_labels:
        labels = [label_text(px, fx, py, fy) for px, py in powers for fx, fy in feeds]
        line_pitch = settings.font_size * (LINE_PITCH / LABEL_HEIGHT)
        label_width = max(text_width(text, settings.font_size) for lines in labels for text in lines)
        label_lines = max(map(len, labels))
        clearance = max(gap, machine.laser_spot_y + .25)
        label_bottom = (extent_y + clearance if settings.label_gap_y is None
                        else size + settings.label_gap_y)
        label_top = label_bottom + (label_lines-1)*line_pitch + settings.font_size
        if (settings.horizontal_test_lines and
                label_bottom - machine.laser_spot_y < test_line_y < label_top + machine.laser_spot_y):
            test_line_y = label_top + clearance
            extent_y = test_line_y
        extent_x = max(extent_x, label_width)
        extent_y = max(extent_y, label_top)
        pitch_x = max(pitch_x, extent_x + max(gap, machine.laser_spot_x + .25))
        pitch_y = max(pitch_y, extent_y + clearance)
    right = settings.origin_x + (len(powers)-1)*pitch_x + extent_x
    top = settings.origin_y + (len(feeds)-1)*pitch_y + extent_y
    if right > machine.width or top > machine.height:
        raise ValueError(f"pattern exceeds work area: requires X={right:g}, Y={top:g} mm")
    spacing = (settings.hatch_spacing if settings.overlap_percent is None else
               spot_spacing(machine.laser_spot_x, machine.laser_spot_y, settings.hatch_angle, settings.overlap_percent))
    moves, samples = [], []
    for row, (fx, fy) in enumerate(feeds):
        for column, (px, py) in enumerate(powers):
            x = settings.origin_x + column * pitch_x
            y = settings.origin_y + row * pitch_y
            feed, power = fy, py
            samples.append(Sample(len(samples) + 1, x, y, feed, power, fx, fy, px, py))

            def burn(start, end):
                # Use the same angle blending as isolation and clearing. When
                # axes differ, blend against the coordinates sent to the machine.
                points = [start, end]
                if fx != fy or px != py:
                    points = [(round(a, 4), round(b, 4)) for a, b in points]
                moves.append(Travel(*points[0]))
                moves.extend(path_exposures(points, feed, power, px, py, fx, fy))
            for _ in range(settings.passes):
                checkpoint()
                for (x0, y0), (x1, y1) in _calibration_hatch(
                        size, spacing, settings.hatch_angle, settings.alternate_hatch):
                    burn((x+x0, y+y0), (x+x1, y+y1))
                if settings.horizontal_test_lines:
                    burn((x, y + test_line_y), (x + size, y + test_line_y))
                if settings.vertical_test_lines:
                    burn((x + size + gap, y), (x + size + gap, y + size))
            if settings.burn_labels:
                # Label once after all sample repetitions, with its own laser-off
                # move before each stroke, using the sample's axis settings.
                texts = label_text(px, fx, py, fy)
                for line, text in enumerate(texts):
                    baseline = y + label_bottom + (len(texts)-1-line)*line_pitch
                    for start, end in strokes(text, x, baseline, settings.font_size):
                        burn(start, end)
    job = Job(machine, settings, tuple(moves), tuple(samples))
    validate_moves(job)
    return job


def validate_moves(job: Job):
    if not job.moves or not isinstance(job.moves[0], Travel):
        raise ValueError("job must start with a laser-off travel")
    previous = None
    for index, move in enumerate(job.moves):
        if index % 512 == 0:
            checkpoint()
        if not isinstance(move, (Travel, Expose)):
            raise ValueError("unsupported movement")
        for name, limit in (("x", job.machine.width), ("y", job.machine.height)):
            value = getattr(move, name)
            number(name, value)
            if value > limit or round(value, 4) > limit:
                raise ValueError(f"{name} movement exceeds work area")
            if value > getattr(job.machine, f"max_travel_{name}"):
                raise ValueError(f"{name} movement exceeds maximum travel")
        point = (round(move.x, 4), round(move.y, 4))
        if isinstance(move, Travel) and move.feed is not None:
            number("travel feed", move.feed, positive=True)
            if round(move.feed, 4) <= 0:
                raise ValueError("travel feed is too small for export precision")
        if isinstance(move, Expose):
            number("feed", move.feed, positive=True)
            number("power", move.power, positive=True)
            if round(move.feed, 4) <= 0 or round(move.power, 4) <= 0:
                raise ValueError("feed or power is too small for export precision")
            if move.power > job.machine.max_power or round(move.power, 4) > job.machine.max_power:
                raise ValueError("movement power exceeds machine max_power")
            if point == previous:
                raise ValueError("exposure collapses to zero length at export precision")
            # An axis-aligned ellipse swept along a segment is bounded by the
            # segment endpoints expanded by the two radii. Use exported coordinates.
            for endpoint in (previous, point):
                for axis, limit, diameter in (
                    (0, job.machine.width, job.machine.laser_spot_x),
                    (1, job.machine.height, job.machine.laser_spot_y),
                ):
                    radius = diameter / 2
                    if endpoint[axis] - radius < 0 or endpoint[axis] + radius > limit:
                        raise ValueError("laser burn footprint exceeds work area; increase margins or reduce pattern")
        previous = point
