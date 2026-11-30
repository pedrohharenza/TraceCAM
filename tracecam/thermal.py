"""Empirical opening heat index; not a temperature or copper thermal simulation."""

from .cancellation import checkpoint
from dataclasses import dataclass, replace
import math

from .core import Expose, number


MODEL = 'opening-heat-index-v1'
ASSUMPTIONS = (
    'Relative heat index, not temperature or a safety limit. Each opening starts cool. '
    'Power is treated as proportional to S/max_power; heating is averaged over opening area. '
    'Cooling is exponential, with the configured response time. Programmed speeds exclude '
    'acceleration, controller pauses and M4 power changes during acceleration. Connected '
    'copper, adjacent openings and material properties are not simulated. Calibrate against '
    'real resin-clearing trials. Defaults are illustrative, not calibrated process settings.'
)


@dataclass(frozen=True)
class HeatReport:
    opening_index: int
    bounds: tuple
    area: float
    peak_before: float
    peak_after: float
    target: float | None
    response_time: float
    power_scale: float
    power_min: float
    power_max: float
    travel_feed: float
    burn_seconds: float
    cooling_seconds: float
    adapted: bool
    target_met: bool | None

    def __post_init__(self):
        if type(self.opening_index) is not int or self.opening_index < 0:
            raise ValueError('Invalid heating opening index')
        if len(self.bounds) != 4:
            raise ValueError('Invalid heating bounds')
        object.__setattr__(self, 'bounds', tuple(self.bounds))
        for value in self.bounds:
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError('Heating report opening coordinates must be finite numbers')
        x0, y0, x1, y1 = self.bounds
        if x0 < 0 or y0 < 0:
            raise ValueError(
                f'The Gerber has a negative position (minimum X={x0:.6g}, Y={y0:.6g} mm). '
                'The Gerber position must use positive X/Y coordinates (zero is allowed). '
                'Increase Artwork origin X and/or Artwork origin Y until the entire machining area is at or above zero.')
        if x0 >= x1 or y0 >= y1:
            raise ValueError('Heating report opening bounds must have positive width and height')
        for key in ('area', 'response_time', 'power_scale', 'power_min', 'power_max', 'travel_feed'):
            number(key, getattr(self, key), positive=True)
        for key in ('peak_before', 'peak_after', 'burn_seconds', 'cooling_seconds'):
            number(key, getattr(self, key))
        if self.target is not None:
            number('heat target', self.target, positive=True)
        if type(self.adapted) is not bool or (self.target_met is not None and type(self.target_met) is not bool):
            raise ValueError('Invalid heating status')


def estimate(moves, area, max_power, response_time):
    """Integrate dH/dt = (S/max_power)/area - H/tau during burns.

    During travel the input term is zero. H has relative units of s/mm².
    The first (external) rapid is excluded; subsequent travel must be timed.
    Constant-input segments are monotone, so their endpoints bound the peak.
    """
    number('opening area', area, positive=True)
    number('maximum power', max_power, positive=True)
    number('heat response time', response_time, positive=True)
    heat = peak = burn_seconds = cooling_seconds = 0.0
    previous = None
    for index, move in enumerate(moves):
        if index % 512 == 0:
            checkpoint()
        if previous is not None:
            if move.feed is None:
                raise ValueError('Heating estimate requires controlled internal travel')
            seconds = math.hypot(move.x-previous.x, move.y-previous.y) * 60 / round(move.feed, 4)
            decay = math.exp(-seconds / response_time)
            heat *= decay
            if isinstance(move, Expose):
                heat += (round(move.power, 4) / max_power / area) * (
                    response_time * -math.expm1(-seconds / response_time))
                burn_seconds += seconds
                peak = max(peak, heat)
            else:
                cooling_seconds += seconds
        previous = move
    number('estimated peak heat', peak)
    return peak, burn_seconds, cooling_seconds


def adapt_opening(moves, opening_index, opening, machine, settings):
    """Choose highest feasible power, then fastest feasible cooling travel."""
    original = tuple(moves)
    before = estimate(original, opening.area, machine.max_power, settings.heat_response_time)
    target = settings.heat_target
    scale, feed = 1.0, round(settings.travel_feed, 4)
    minimum_power = None if settings.heat_min_power is None else math.ceil(settings.heat_min_power*10000)/10000

    def adjusted(factor, travel_feed):
        return tuple(replace(m, power=max(minimum_power, round(m.power*factor, 4)))
                     if isinstance(m, Expose) else
                     replace(m, feed=round(travel_feed, 4)) if m.feed is not None else m
                     for m in original)

    def peak(factor, travel_feed):
        return estimate(adjusted(factor, travel_feed), opening.area,
                        machine.max_power, settings.heat_response_time)[0]

    if settings.heat_adaptation and before[0] > target:
        px = settings.power if settings.power_x is None else settings.power_x
        py = settings.power if settings.power_y is None else settings.power_y
        scale = minimum_power / min(px, py)
        if peak(scale, feed) <= target:
            low, high = scale, 1.0
            for _ in range(28):
                checkpoint()
                middle = (low+high)/2
                if peak(middle, feed) <= target:
                    low = middle
                else:
                    high = middle
            scale = low
        else:
            low, high = math.ceil(settings.heat_min_travel_feed*10000)/10000, feed
            if peak(scale, low) <= target:
                for _ in range(28):
                    checkpoint()
                    middle = (low+high)/2
                    if peak(scale, middle) <= target:
                        low = middle
                    else:
                        high = middle
            feed = round(low, 4)
        moves = adjusted(scale, feed)
    else:
        moves = original
    after = estimate(moves, opening.area, machine.max_power, settings.heat_response_time)
    powers = [round(m.power, 4) for m in moves if isinstance(m, Expose)]
    report = HeatReport(opening_index, opening.bounds, opening.area, before[0], after[0], target,
                        settings.heat_response_time, scale, min(powers), max(powers), feed,
                        after[1], after[2], moves != original,
                        None if target is None else after[0] <= target)
    return moves, report
