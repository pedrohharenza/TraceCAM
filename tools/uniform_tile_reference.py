# Frozen uniform-grid implementation for A/B benchmarks only.
import math
from PySide6.QtCore import QRectF
from shapely.geometry import box
from tracecam.ui import painter_path

def uniform_footprint_tiles(geometry, path):
    """Worker-side display geometry only; original geometry remains untouched.

    Aim for ~2,048 vertices per spatial cell, capped at 256 cells. Padded
    geometry allows pixel-aligned core clipping without antialiased seams.
    """
    if geometry.is_empty or path.elementCount() <= 2048:
        return ()
    count = min(16, math.ceil(math.sqrt(path.elementCount() / 2048)))
    x0, y0, x1, y1 = geometry.bounds
    dx, dy = (x1-x0)/count, (y1-y0)/count
    padding = min(dx, dy) * .05
    tiles = []
    for row in range(count):
        for col in range(count):
            left, bottom = x0 + col*dx, y0 + row*dy
            right, top = x0 + (col+1)*dx, y0 + (row+1)*dy
            # Extra geometry is drawn only inside the pixel-aligned core.
            geometry_part = geometry.intersection(box(left-padding, bottom-padding,
                                                       right+padding, top+padding))
            if not geometry_part.is_empty:
                # Outer artwork edges also need room for their antialias fringe;
                # only internal tile boundaries should be hard clipped.
                clip_left = left-padding if col == 0 else left
                clip_right = right+padding if col == count-1 else right
                clip_bottom = bottom-padding if row == 0 else bottom
                clip_top = top+padding if row == count-1 else top
                tiles.append((QRectF(clip_left, -clip_top, clip_right-clip_left,
                                     clip_top-clip_bottom), painter_path(geometry_part)))
    return tuple(tiles)

