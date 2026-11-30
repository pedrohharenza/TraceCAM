"""Validated configuration and controller-independent calibration movements."""

from .cancellation import checkpoint
from .spacing import validate_overlap, spot_spacing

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

    def __post_init__(self):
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

    def __post_init__(self):
        validate_overlap(self.overlap_percent)
        for name in ("speeds", "powers"):
            values = getattr(self, name)
            if not isinstance(values, list) or not values:
                raise ValueError(f"{name} must be a nonempty list")
            for value in values:
                number(name, value, positive=True)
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


def generate(machine: Machine, settings: Calibration) -> Job:
    if max(settings.powers) > machine.max_power:
        raise ValueError("sample power exceeds machine max_power")
    size, gap = settings.square_size, settings.gap
    right = settings.origin_x + len(settings.powers) * (size + 2 * gap) - gap
    top = settings.origin_y + len(settings.speeds) * (size + 2 * gap) - gap
    if right > machine.width or top > machine.height:
        raise ValueError(f"pattern exceeds work area: requires X={right:g}, Y={top:g} mm")
    spacing = (settings.hatch_spacing if settings.overlap_percent is None else
               spot_spacing(machine.laser_spot_x, machine.laser_spot_y, 0, settings.overlap_percent))
    ratio = size / spacing
    if not math.isfinite(ratio):
        raise ValueError("square_size / hatch_spacing must be finite")
    intervals = math.ceil(ratio)
    moves, samples = [], []
    for row, feed in enumerate(settings.speeds):
        for column, power in enumerate(settings.powers):
            x = settings.origin_x + column * (size + 2 * gap)
            y = settings.origin_y + row * (size + 2 * gap)
            samples.append(Sample(len(samples) + 1, x, y, feed, power))
            for _ in range(settings.passes):
                checkpoint()
                # Distribute lines evenly, including both edges, without exceeding requested spacing.
                for line in range(intervals + 1):
                    if line % 512 == 0:
                        checkpoint()
                    yy = y + size * line / intervals
                    start, end = (x, x + size) if line % 2 == 0 else (x + size, x)
                    moves.extend((Travel(start, yy), Expose(end, yy, feed, power)))
                moves.extend((Travel(x, y + size + gap), Expose(x + size, y + size + gap, feed, power)))
                moves.extend((Travel(x + size + gap, y), Expose(x + size + gap, y + size, feed, power)))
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
