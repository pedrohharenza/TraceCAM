"""Spot-relative spacing, expressed as overlap across the swept burn width."""
import math


def validate_overlap(value):
    if value is not None and (type(value) not in (int, float) or not math.isfinite(value) or value >= 100):
        raise ValueError('Line overlap (%) must be a finite number below 100; negative values leave gaps')


def spot_spacing(spot_x, spot_y, angle, overlap, minimum=.001):
    """Width of an elliptical spot projected on the normal to a hatch line."""
    validate_overlap(overlap)
    radians = math.radians(angle)
    width = math.hypot(spot_x * math.sin(radians), spot_y * math.cos(radians))
    spacing = width * (1 - overlap / 100)
    if not math.isfinite(spacing) or spacing < minimum:
        raise ValueError(f'Line overlap produces spacing below {minimum:g} mm or outside the supported range; reduce overlap')
    return spacing
