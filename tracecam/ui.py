"""Desktop viewer; computation/export share the command-line workflow."""

from dataclasses import asdict, replace
from hashlib import sha256
from html import escape
from collections import OrderedDict
from datetime import datetime
import json
import math
import os
from pathlib import Path
import sys
import tempfile
from threading import Event
from time import perf_counter

from PySide6.QtCore import QEvent, QMimeData, QObject, QPointF, QRunnable, QRectF, QSettings, Qt, QThreadPool, QTimer, Signal, Slot
from PySide6.QtGui import QActionGroup, QColor, QDrag, QIcon, QImage, QKeySequence, QLinearGradient, QPainter, QPainterPath, QPalette, QPen, QTransform
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QComboBox, QFileDialog, QFormLayout, QGraphicsScene, QGridLayout,
    QGraphicsItem, QGraphicsItemGroup, QGraphicsPathItem, QGraphicsView, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMainWindow, QMenu, QMenuBar, QPushButton, QDialog, QTableWidget, QTableWidgetItem, QAbstractItemView,
    QScrollArea, QSpinBox, QDialogButtonBox, QSplitter, QSplitterHandle, QToolButton, QVBoxLayout, QWidget,
)
from shapely.affinity import scale
from shapely.geometry import LineString, box
from shapely.ops import unary_union

from .cli import build_isolation, isolation_artifacts, parse_isolation_config, publish_artifacts
from .core import Calibration, Expose, Machine, MotionJob, Travel, generate, validate_moves
from .export import gcode, svg
from .lettering import HEIGHT as LABEL_HEIGHT
from .gerber import load_copper
from .isolation import with_burn_footprint
from .workspace import SourceLayer, MaskSettings, aligned_layers, board_profile, generate_mask
from .core import path_exposures, validate_directional_power
from .cancellation import OperationCancelled, cancellation_scope, checkpoint
from .exposure import ExposurePreview, MODES as EXPOSURE_MODES, gradient_color


DEFAULTS = {
    'machine': dict(controller='grbl-1.1', width=220, height=220, max_power=1000,
                    laser_mode='M4', max_travel_x=220, max_travel_y=220,
                    laser_spot_x=0.05, laser_spot_y=0.03, xy_step=0.0125, material=''),
    'isolation': dict(board_x=4, board_y=4, board_width=26, board_height=36,
                      origin_x=5, origin_y=5, feed=600, feed_x=600, feed_y=600, power=200, power_x=200, power_y=200,
                      contour_count=2, contour_offset=0.005, overlap_percent=None, passes=1,
                      path_tolerance=0.0005, etching_compensation=0),
    'calibration': dict(speeds=[300, 600, 900], powers=[100, 200, 300],
                        speeds_x=[300, 600, 900], speeds_y=[300, 600, 900],
                        powers_x=[100, 200, 300], powers_y=[100, 200, 300],
                        origin_x=10, origin_y=10, square_size=5, gap=3, hatch_spacing=0.1, overlap_percent=None,
                        hatch_angle=0, alternate_hatch=True, horizontal_test_lines=True,
                        vertical_test_lines=True, burn_labels=False, font_size=LABEL_HEIGHT,
                        label_gap_y=None, passes=1),
    'mask': {**asdict(MaskSettings()), 'power_x': 100, 'power_y': 100, 'feed_x': 600, 'feed_y': 600},
}
LABELS = {
    'width': 'Work width (mm)', 'height': 'Work height (mm)', 'max_power': 'Maximum S value',
    'max_travel_x': 'Maximum X travel (mm)', 'max_travel_y': 'Maximum Y travel (mm)',
    'material': 'Material (optional)',
    'xy_step': 'XY microstep (mm; 0 disables)',
    'laser_spot_x': 'Spot X diameter (mm)', 'laser_spot_y': 'Spot Y diameter (mm)',
    'board_x': 'Board X (mm)', 'board_y': 'Board Y (mm)', 'board_width': 'Board width (mm)',
    'board_height': 'Board height (mm)', 'origin_x': 'Artwork origin X (mm)',
    'origin_y': 'Artwork origin Y (mm)', 'feed': 'Feed (mm/min)', 'power': 'Power (S)',
    'contour_count': 'Contour count', 'contour_offset': 'Contour offset (mm)',
    'overlap_percent': 'Line overlap (%)',
    'path_tolerance': 'Path tolerance (mm; 0 disables)',
    'etching_compensation': 'Etching compensation (mm per side)',
    'passes': 'Burn repetitions', 'speeds': 'Feeds (mm/min, comma separated)',
    'power_x': 'Horizontal power (S)', 'power_y': 'Vertical power (S)',
    'feed_x': 'Horizontal feed (mm/min)', 'feed_y': 'Vertical feed (mm/min)',
    'powers': 'Powers (S, comma separated)', 'square_size': 'Square size (mm)',
    'speeds_x': 'Horizontal feeds (mm/min, comma separated)',
    'speeds_y': 'Vertical feeds (mm/min, comma separated)',
    'powers_x': 'Horizontal powers (S, comma separated)',
    'powers_y': 'Vertical powers (S, comma separated)',
    'gap': 'Gap (mm)', 'hatch_spacing': 'Hatch spacing (mm)',
    'hatch_angle': 'Hatch angle (degrees)', 'opening_offset': 'Area adjustment offset (mm)',
    'alternate_hatch': 'Alternate burn direction',
    'horizontal_test_lines': 'Burn horizontal test lines',
    'vertical_test_lines': 'Burn vertical test lines',
    'burn_labels': 'Burn power and speed labels',
    'font_size': 'Label font size (mm)',
    'label_gap_y': 'Label Y gap (mm)',
    'finish_outline': 'Burn outline after filling', 'interpretation': 'Clearing region',
    'travel_feed': 'Speed between burn lines (laser off, mm/min)',
    'optimize_travel': 'Optimize pad travel',
    'heat_adaptation': 'Adapt heat per opening (calibrate first)',
    'heat_target': 'Target peak heating (relative index)',
    'heat_response_time': 'Cooling response time (seconds)',
    'heat_min_power': 'Minimum effective power (S)',
    'heat_min_travel_feed': 'Minimum cooling travel speed (mm/min)',
}
SETTING_DESCRIPTIONS = {
    'material': 'Names the material in the Mainsail G-code header. Leave blank to omit it. '
                'This label does not change speed or power. Use up to 64 printable ASCII characters without !, ? or ~.',
    'etching_compensation': 'Keeps extra copper around the artwork to allow for copper lost sideways during etching. '
                            'TraceCAM enlarges the protected copper area, then places the isolation paths around it.\n\n'
                            'The value is added on each side. For example, 0.02 mm makes a straight 0.30 mm track about 0.34 mm wide before etching. '
                            'Set 0 to keep the original size. Use test etches to choose a value.\n\n'
                            'The same distance is used in every direction, in addition to laser spot clearance. Gaps and holes become smaller, '
                            'and large values can join nearby pads. The generated Copper preview shows the enlarged area. '
                            'Contour spacing and burn repetitions stay unchanged.',
    'speeds_x': 'Lists the speeds for horizontal burns in each calibration row, in millimeters per minute. '
                'Separate values with commas, for example: 300, 600, 900.\n\n'
                'The first horizontal speed pairs with the first vertical speed, the second with the second, and so on. '
                'Both lists must have the same number of entries. Slanted lines blend the two speeds according to their angle.',
    'speeds_y': 'Lists the speeds for vertical burns in each calibration row, in millimeters per minute. '
                'Separate values with commas, for example: 400, 700, 1000.\n\n'
                'Each value pairs with the horizontal speed in the same list position. Both lists must have the same number of entries. '
                'At constant power, slower movement gives a stronger burn. Slanted lines blend the horizontal and vertical speeds.',
    'powers_x': 'Lists the laser S values for horizontal burns in each calibration column. '
                'Separate values with commas, for example: 100, 200, 300.\n\n'
                'The first horizontal power pairs with the first vertical power, the second with the second, and so on. '
                'Both lists must have the same number of entries. Slanted lines blend the two powers according to their angle.',
    'powers_y': 'Lists the laser S values for vertical burns in each calibration column. '
                'Separate values with commas, for example: 150, 250, 350.\n\n'
                'Each value pairs with the horizontal power in the same list position. Both lists must have the same number of entries. '
                'Higher values generally give a stronger burn at the same speed. Values cannot exceed Maximum S value.',
    'burn_labels': 'Burns power and speed text above each calibration sample. When both directions use the same settings, labels look like S200 and F600. '
                   'When they differ, four lines show SX, SY, FX, and FY: X is horizontal and Y is vertical. '
                   'S uses the controller power scale; F is in millimeters per minute.\n\n'
                   'TraceCAM adds space between samples to keep labels separate from the squares and test lines, so the pattern may need more board space.\n\n'
                   'Each label burns once after its square repetitions. Its strokes use that sample\'s horizontal and vertical power and speed. Very weak or strong test settings may make the text hard to read. '
                   'Turn this off to keep only the preview labels; no text will be burned.',
    'label_gap_y': 'Distance from the top of each square to the bottom of the burned text. '
                   'Try 0.2 mm for small letters. Leave blank for automatic spacing above the test lines. '
                   'If a horizontal test line would overlap the text, it moves above the label.',
    'font_size': 'Sets the height of burned power and speed labels in millimeters. The default is 1.5 mm. '
                 'Larger letters also increase the width and line spacing. Applies only when label burning is on.',
    'horizontal_test_lines': 'Adds a separate horizontal test line above each calibration square, using that sample\'s speed and power.\n\n'
                             'Turn it on to compare a single horizontal burn with the filled square. Turn it off to skip this line and its travel moves. '
                             'The fill lines inside the square and the separate vertical test line are controlled independently. Sample positions stay the same.',
    'vertical_test_lines': 'Adds a separate vertical test line to the right of each calibration square, using that sample\'s speed and power.\n\n'
                           'Turn it on to compare a single vertical burn with the filled square. Turn it off to skip this line and its travel moves. '
                           'The fill lines inside the square and the separate horizontal test line are controlled independently. Sample positions stay the same.',
    'alternate_hatch': 'Chooses whether neighboring fill lines burn in opposite directions.\n\n'
                       'On: burn one line forward, then the next backward. This usually shortens laser-off travel. '
                       'Off: burn every line in the direction set by Hatch angle, returning to the next start with the laser off.\n\n'
                       'This affects the filled calibration squares. The separate horizontal and vertical test lines stay unchanged.',
    'xy_step': 'Enter the distance of one microstep on a Cartesian machine with equal X and Y step distances. '
               'For 80 steps per mm, enter 0.0125. Set 0 to disable.\n\n'
               'TraceCAM can merge short segments with up to half a microstep of deviation after clearance checks. '
               'Review warnings for moves that remain shorter than one step on both axes.',
    'controller': 'Selects the type of controller that receives the exported movement commands. Currently, GRBL 1.1 is supported.\n\n'
                  'This tells TraceCAM how to write the output file. It does not connect to the machine or change its firmware.',
    'laser_mode': 'Chooses how the controller handles laser power during a burn.\n\n'
                  'M3 keeps the commanded power constant. M4 asks GRBL to reduce power when motion slows down, helping avoid extra burning during slow movement.\n\n'
                  'The controller must support the selected mode and be configured for laser use.',
    'width': 'Sets the usable machine width along X, in millimeters. Burn paths, including the laser spot, must fit inside this area.\n\n'
             'Use the actual working width of your machine. Increasing this number only changes the software limit; it does not give the machine more travel.',
    'height': 'Sets the usable machine height along Y, in millimeters. Burn paths, including the laser spot, must fit inside this area.\n\n'
              'Use the actual working height of your machine. Increasing this number only changes the software limit; it does not give the machine more travel.',
    'max_power': 'Sets the highest laser power number that TraceCAM allows. This must match the full-power S value configured in your controller.\n\n'
                 'For example, on a 0 to 1000 scale, S500 requests half of the full scale. S values are controller commands, not watts or a measurement of actual laser output.',
    'max_travel_x': 'Sets the largest X position allowed for the center of the laser during generated movements.\n\n'
                    'For example, 220 means movement coordinates cannot go beyond X = 220 mm. Work width also limits where the full burn spot can fit.',
    'max_travel_y': 'Sets the largest Y position allowed for the center of the laser during generated movements.\n\n'
                    'For example, 220 means movement coordinates cannot go beyond Y = 220 mm. Work height also limits where the full burn spot can fit.',
    'laser_spot_x': 'Sets the width of the mark made by the laser along X, in millimeters. Use a value measured from a burn test.\n\n'
                    'TraceCAM uses this to keep burns away from protected copper and to space overlapping lines. A larger value makes the software treat the burn as wider; it does not change the physical laser focus.',
    'laser_spot_y': 'Sets the height of the mark made by the laser along Y, in millimeters. Use a value measured from a burn test.\n\n'
                    'TraceCAM uses this to keep burns away from protected copper and to space overlapping lines. X and Y can differ when the laser spot is oval. This does not change the physical laser focus.',
    'board_x': 'Sets the X position of the rectangular board lower-left corner, in millimeters. Increasing it moves the board rectangle toward larger X coordinates.\n\n'
               'This positions the board limit, not the artwork. If a boundary layer is selected, that layer defines the board instead.',
    'board_y': 'Sets the Y position of the rectangular board lower-left corner, in millimeters. Increasing it moves the board rectangle toward larger Y coordinates.\n\n'
               'This positions the board limit, not the artwork. If a boundary layer is selected, that layer defines the board instead.',
    'board_width': 'Sets the rectangular board size along X, in millimeters. Isolation burns must fit inside this board.\n\n'
                   'Changing this value changes the board limit without resizing the artwork. If a boundary layer is selected, its shape defines the board instead.',
    'board_height': 'Sets the rectangular board size along Y, in millimeters. Isolation burns must fit inside this board.\n\n'
                    'Changing this value changes the board limit without resizing the artwork. If a boundary layer is selected, its shape defines the board instead.',
    'origin_x': 'Sets where the artwork reference point sits along the machine X axis, in millimeters.\n\n'
                'Increasing this by 1 mm moves the artwork 1 mm toward larger X coordinates. All aligned source layers move together, keeping their positions relative to each other.',
    'origin_y': 'Sets where the artwork reference point sits along the machine Y axis, in millimeters.\n\n'
                'Increasing this by 1 mm moves the artwork 1 mm toward larger Y coordinates. All aligned source layers move together, keeping their positions relative to each other.',
    'feed': 'Sets how fast the laser moves while burning, in millimeters per minute. For example, 600 mm/min is 10 mm per second.\n\n'
            'At the same constant power, slower movement puts more energy into each part of the line. Faster movement puts less energy into it. Actual motion also depends on the controller.',
    'power': 'Sets the laser power command used while burning. It uses the controller S scale and cannot exceed Maximum S value.\n\n'
             'At the same speed, a higher value generally produces a stronger burn. Use test burns to find a value that removes the coating cleanly.',
    'feed_x': 'Sets the speed while burning horizontal lines, in millimeters per minute. It applies in both left-to-right and right-to-left movement.\n\n'
              'At constant power, slower movement gives a stronger burn; faster movement gives a lighter burn. Slanted lines use a blend of the horizontal and vertical speeds.',
    'feed_y': 'Sets the speed while burning vertical lines, in millimeters per minute. It applies in both upward and downward movement.\n\n'
              'At constant power, slower movement gives a stronger burn; faster movement gives a lighter burn. Slanted lines use a blend of the horizontal and vertical speeds.',
    'power_x': 'Sets the laser power while burning horizontal lines, in either direction, using the controller S scale.\n\n'
               'Increase it if horizontal test lines need a stronger burn. This lets you tune horizontal and vertical burns separately. Slanted lines use a blend of both power settings.',
    'power_y': 'Sets the laser power while burning vertical lines, in either direction, using the controller S scale.\n\n'
               'Increase it if vertical test lines need a stronger burn. This lets you tune horizontal and vertical burns separately. Slanted lines use a blend of both power settings.',
    'contour_count': 'Sets how many burn loops are drawn around the copper that must remain protected. Each additional loop is farther from the copper.\n\n'
                     'More loops clear a wider surrounding area and take more time. This adds neighboring paths; Burn repetitions runs existing paths again.',
    'contour_offset': 'Sets the distance between neighboring isolation loops, in millimeters. Smaller spacing places the loops closer together.\n\n'
                      'This is an older spacing setting, used only when Line overlap is blank.',
    'path_tolerance': 'Allows TraceCAM to replace several tiny movement segments with a longer one, while keeping close to the original generated path.\n\n'
                      'A larger value allows more simplification and fewer movement commands, but curves may look less smooth. The default is 0.0005 mm. Short moves can use up to half an XY microstep when clearance allows. Set 0 to disable both optimizations for isolation.\n\n'
                      'TraceCAM keeps the original path if it cannot simplify it while preserving closed loops, copper clearance, and board limits. This setting does not change isolation width or physical machine accuracy.',
    'passes': 'Sets how many times the burn paths are repeated. A value of 1 burns each path once; 2 burns it twice.\n\n'
              'More repetitions can help remove coating left after the first burn, but add processing time and heat. They do not add lines or change the spacing between them.',
    'speeds': 'Lists the burn speeds to compare in the calibration pattern, in millimeters per minute. Separate values with commas, for example: 300, 600, 900.\n\n'
              'Each speed gets its own row of samples and is tested with every listed power. More values create a larger pattern and take longer to burn.',
    'powers': 'Lists the laser power commands to compare in the calibration pattern. Separate values with commas, for example: 100, 200, 300.\n\n'
              'Each power gets its own column of samples and is tested with every listed speed. Values use the controller S scale and must not exceed Maximum S value.',
    'square_size': 'Sets the side length of each filled calibration square, in millimeters. For example, 5 makes each square 5 by 5 mm.\n\n'
                   'Larger squares give you more burned area to inspect, but use more board space and take longer to process.',
    'gap': 'Sets the space between a calibration square and its separate horizontal and vertical test lines, in millimeters.\n\n'
           'A larger gap makes the test marks easier to distinguish and spreads the samples farther apart, so the complete pattern needs more board space.',
    'hatch_spacing': 'Sets the distance between neighboring fill lines, in millimeters. Smaller values add more lines and take longer to burn; larger values can leave gaps.\n\n'
                     'This is an older spacing setting, used only when Line overlap is blank.',
    'hatch_angle': 'Sets the direction of the lines that fill each pad. Use 0 degrees for horizontal lines, 90 for vertical lines, or 45 for diagonal lines.\n\n'
                   'Changing direction changes the length and number of lines needed to fill a pad. If no usable lines fit inside an opening, TraceCAM tries a direction turned by 90 degrees.',
    'opening_offset': 'Makes the area to clear larger or smaller before the burn paths are calculated. The value is in millimeters.\n\n'
                      'A positive value moves the boundary outward; a negative value moves it inward. For example, 0.01 expands it by 0.01 mm on each side. Zero keeps the original size. TraceCAM then accounts for the laser spot when placing the paths.',
    'finish_outline': 'Burns around the edge of each opening after filling it with lines. This helps finish the boundary between the cleared area and the coating.\n\n'
                      'Turning it on adds a burn around the edge, increasing processing time and exposure there. Turning it off uses only the fill paths.',
    'travel_feed': 'Controls how fast the laser moves between burn lines inside the same pad, with the laser switched off.\n\n'
                   'The laser burns one line at the burn feed, switches off and moves to the next line at this speed, then switches on to burn again.\n\n'
                   'A lower value gives the pad more time to cool between lines, but increases processing time. A higher value reduces that cooling time.\n\n'
                   'This does not change the burning speed or the travel speed between separate pads.',
}
COLORS = {'Board': '#76889a', 'Copper': '#bb7b42', 'Outlines': '#bb7b42', 'Burn footprint': '#eeb252',
          'Heat: lower estimate': '#60a5fa', 'Heat: middle estimate': '#fbbf24', 'Heat: higher estimate': '#ef4444',
          'Exposure': '#db3e3e', 'Travel': '#548bc4', 'Problems': '#e52fca'}


def painter_path(geometry):
    """Render holes faithfully; invert Y only for screen coordinates."""
    path = QPainterPath()
    path.setFillRule(Qt.FillRule.OddEvenFill)

    def ring(coords, close=False):
        points = list(coords)
        if not points:
            return
        path.moveTo(points[0][0], -points[0][1])
        for index, (x, y) in enumerate(points[1:]):
            if index % 512 == 0:
                checkpoint()
            path.lineTo(x, -y)
        if close:
            path.closeSubpath()

    def add(shape):
        if shape.is_empty:
            return
        if shape.geom_type == 'Polygon':
            ring(shape.exterior.coords, True)
            for hole in shape.interiors:
                ring(hole.coords, True)
        elif shape.geom_type in ('LineString', 'LinearRing'):
            ring(shape.coords)
        elif shape.geom_type == 'Point':
            path.moveTo(shape.x-.001, -shape.y)
            path.lineTo(shape.x+.001, -shape.y)
        elif hasattr(shape, 'geoms'):
            for child in shape.geoms:
                add(child)
    add(geometry)
    return path


def motion_paths(job):
    exposure, travel = QPainterPath(), QPainterPath()
    previous = None
    for index, move in enumerate(job.moves):
        if index % 512 == 0:
            checkpoint()
        if previous is not None:
            path = exposure if isinstance(move, Expose) else travel
            if not isinstance(move, Expose) or not isinstance(previous, Expose):
                path.moveTo(round(previous.x, 4), -round(previous.y, 4))
            path.lineTo(round(move.x, 4), -round(move.y, 4))
        previous = move
    return exposure, travel


def _overview_footprint_tiles(geometry, path):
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



class FootprintTiles(tuple):
    """Tile data with a common padding scale for safe whole-layer fallback."""
    def __new__(cls, tiles, padding_scale, overview_tiles):
        instance = super().__new__(cls, tiles)
        instance.padding_scale = padding_scale
        instance.overview_tiles = overview_tiles
        return instance


def footprint_tiles(geometry, path):
    """Subdivide dense regions, retaining large cells in sparse regions.

    Geometry is display-only. A largest-first quadtree targets 2,048 core
    coordinates per leaf, with hard limits of 256 leaves and 8 subdivisions.
    Common padding makes pixel clipping safe even with unequal neighboring
    tile sizes, without letting one tiny leaf force whole-layer fallback.
    """
    import heapq
    from shapely import get_num_coordinates
    if geometry.is_empty or path.elementCount() <= 2048:
        return ()
    x0, y0, x1, y1 = geometry.bounds
    padding_scale = min(x1-x0, y1-y0) / 32
    padding = padding_scale * .05
    serial = 0
    pending = [(-get_num_coordinates(geometry), serial, 0, geometry.bounds, geometry, geometry)]
    leaves = []
    while pending:
        negative_count, _, depth, bounds, core_geometry, padded_geometry = heapq.heappop(pending)
        left, bottom, right, top = bounds
        if (-negative_count <= 2048 or depth >= 8 or
                min(right-left, top-bottom) <= .001 or len(leaves)+len(pending)+4 > 256):
            clip_left = left-padding if left == x0 else left
            clip_right = right+padding if right == x1 else right
            clip_bottom = bottom-padding if bottom == y0 else bottom
            clip_top = top+padding if top == y1 else top
            leaves.append((QRectF(clip_left, -clip_top, clip_right-clip_left,
                                 clip_top-clip_bottom), painter_path(padded_geometry)))
            continue
        mx, my = (left+right)/2, (bottom+top)/2
        for bounds in ((left, bottom, mx, my), (mx, bottom, right, my),
                       (left, my, mx, top), (mx, my, right, top)):
            child = core_geometry.intersection(box(*bounds))
            # Retain empty-core cells if nearby geometry needs to cross a
            # pixel-rounded boundary. These cheap cells prevent tiny gaps.
            a, b, c, d = bounds
            padded = padded_geometry.intersection(box(a-padding, b-padding, c+padding, d+padding))
            if padded.is_empty:
                continue
            serial += 1
            heapq.heappush(pending, (-get_num_coordinates(child), serial, depth+1,
                                    bounds, child, padded))
    return FootprintTiles(leaves, padding_scale, _overview_footprint_tiles(geometry, path))


class TileImageCache:
    """Per-preview LRU; oversized tiles retain the vector rendering fallback."""
    DEFAULT_BYTES = 64 * 1024 * 1024

    def __init__(self, budget=None):
        self.budget = self.DEFAULT_BYTES if budget is None else budget
        self.entries = OrderedDict()
        self.candidates = OrderedDict()
        self.bytes = 0
        self.hits = self.misses = 0

    def get(self, key):
        image = self.entries.get(key)
        if image is not None:
            self.entries.move_to_end(key)
            self.hits += 1
        else:
            self.misses += 1
        return image

    def put(self, key, image):
        size = image.sizeInBytes()
        if size > self.budget:
            return
        previous = self.entries.pop(key, None)
        if previous is not None:
            self.bytes -= previous.sizeInBytes()
        while self.entries and self.bytes + size > self.budget:
            _, old = self.entries.popitem(last=False)
            self.bytes -= old.sizeInBytes()
        self.entries[key] = image
        self.bytes += size

    def should_store(self, key):
        # One-off zoom resolutions stay vector-only. Admit on the second use
        # so continuous zoom does not allocate images it immediately abandons.
        if key in self.candidates:
            self.candidates.pop(key)
            return True
        self.candidates[key] = None
        if len(self.candidates) > 2048:
            self.candidates.popitem(last=False)
        return False


class FootprintLayer(QGraphicsItem):
    """One toggleable layer containing spatially culled, seam-free vector tiles."""
    def __init__(self, path, tiles):
        super().__init__()
        self.path = path
        self.tiles = tiles
        self.image_cache = TileImageCache()
        self.minimum_tile_size = getattr(tiles, "padding_scale",
                                         min(min(core.width(), core.height()) for core, _ in tiles))
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        overview = getattr(tiles, 'overview_tiles', ())
        self.overview_size = min((min(core.width(), core.height()) for core, _ in overview), default=0)
        for core, tile_path in tiles:
            FootprintTile(self, core, tile_path, 'adaptive')
        for core, tile_path in overview:
            FootprintTile(self, core, tile_path, 'overview')

    def boundingRect(self):
        return self.path.boundingRect()

    def active_mode(self, painter):
        pixels_per_mm = abs(painter.worldTransform().m11()) * painter.device().devicePixelRatioF()
        if self.minimum_tile_size * pixels_per_mm >= 24:
            return 'adaptive'
        if self.overview_size * pixels_per_mm >= 24:
            return 'overview'
        return 'original'

    def paint(self, painter, option, widget=None):
        if self.active_mode(painter) == 'original':
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(COLORS['Burn footprint']))
            painter.drawPath(self.path)


class FootprintTile(QGraphicsItem):
    def __init__(self, layer, core, path, mode):
        super().__init__(layer)
        self.layer, self.core, self.path = layer, core, path
        self.mode = mode
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)

    def boundingRect(self):
        return self.path.boundingRect().united(self.core)

    def draw_cached(self, painter, transform, dpr):
        cache = self.layer.image_cache
        # Only the axis-aligned view transform is cached. Exports and unusual
        # transforms continue to draw the exact vectors.
        if cache.budget <= 0 or transform.m12() or transform.m21() or not transform.isAffine():
            return False
        mapped = transform.mapRect(self.path.boundingRect())
        x, y = math.floor(mapped.left()*dpr)-2, math.floor(mapped.top()*dpr)-2
        width = math.ceil(mapped.right()*dpr)+2-x
        height = math.ceil(mapped.bottom()*dpr)+2-y
        # Bound each allocation, including temporary images on a cache miss.
        if width <= 0 or height <= 0 or width*height*4 > min(cache.budget, 4*1024*1024):
            return False
        raster_transform = QTransform(transform.m11()*dpr, 0, 0, transform.m22()*dpr,
                                      transform.dx()*dpr-x, transform.dy()*dpr-y)
        key = (id(self), width, height, tuple(round(v, 8) for v in
               (raster_transform.m11(), raster_transform.m22(),
                raster_transform.dx(), raster_transform.dy())),
               painter.renderHints(), COLORS['Burn footprint'])
        image = cache.get(key)
        if image is None:
            if not cache.should_store(key):
                return False
            image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
            if image.isNull():
                return False
            image.fill(Qt.GlobalColor.transparent)
            raster = QPainter(image)
            raster.setRenderHints(painter.renderHints())
            raster.setWorldTransform(raster_transform)
            raster.setPen(Qt.PenStyle.NoPen)
            raster.setBrush(QColor(COLORS['Burn footprint']))
            raster.drawPath(self.path)
            raster.end()
            cache.put(key, image)
        painter.setWorldTransform(QTransform())
        painter.drawImage(QRectF(x/dpr, y/dpr, width/dpr, height/dpr), image)
        return True

    def paint(self, painter, option, widget=None):
        if self.layer.active_mode(painter) != self.mode:
            return
        transform = painter.worldTransform()
        rect = transform.mapRect(self.core)
        dpr = painter.device().devicePixelRatioF()
        left, top, right, bottom = (round(v*dpr)/dpr for v in (rect.left(), rect.top(), rect.right(), rect.bottom()))
        painter.save()
        painter.setWorldTransform(QTransform())
        painter.setClipRect(QRectF(left, top, right-left, bottom-top), Qt.ClipOperation.IntersectClip)
        painter.setWorldTransform(transform)
        if not self.draw_cached(painter, transform, dpr):
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(COLORS['Burn footprint']))
            painter.drawPath(self.path)
        painter.restore()


def problem_regions(geometry):
    if geometry.is_empty:
        return []
    if hasattr(geometry, 'geoms'):
        return [bounds for child in geometry.geoms for bounds in problem_regions(child)]
    return [geometry.bounds]


def gpu_display(result, geometries):
    """Prepare immutable GPU data in the worker, retaining CPU fallback paths."""
    try:
        from .gpu import fill_mesh, line_mesh
        result['gpu_meshes'] = {
            # Half a micron of display error; manufacturing geometry and the
            # exact CPU fallback paths are retained. Copper stays unsimplified.
            name: fill_mesh(geometries[name], simplify_tolerance=0.0005
                            if name == 'Burn footprint' else 0) if name in geometries
            else line_mesh(path, lod=True) if name == 'Exposure' else line_mesh(path)
            for name, path in result['layers'].items()}
    except OperationCancelled:
        raise
    except Exception as error:
        result['gpu_error'] = str(error)
    return result


class IsolationCache:
    """One snapshot per window; content hashes detect edits at the same path."""
    def __init__(self):
        self.key = self.value = self.display = None

    def build(self, source, config, on_progress=None, *, include_footprint=True):
        machine, settings = parse_isolation_config(config)
        if settings.power > machine.max_power:
            raise ValueError('isolation power exceeds machine max_power')
        validate_directional_power(settings.power_x, settings.power_y, machine.max_power)
        geometry_settings = {k: v for k, v in asdict(settings).items()
                             if k not in ('feed', 'power', 'passes', 'power_x', 'power_y', 'feed_x', 'feed_y')}
        key = (sha256(Path(source).read_bytes()).digest(), asdict(machine), geometry_settings)
        if key != self.key:
            copper, plan, _ = build_isolation(source, config, on_progress=on_progress,
                                              include_footprint=include_footprint)
            self.key, self.value, self.display = key, (copper, plan), None
            return copper, plan, settings
        copper, base = self.value
        if include_footprint and base.footprint is None:
            base = with_burn_footprint(base)
            self.value = copper, base
        if on_progress:
            on_progress(60, 'Reusing paths and updating motion commands')
        moves = []
        for path in base.paths:
            checkpoint()
            coords = list(path.coords)
            for _ in range(settings.passes):
                moves.append(Travel(*coords[0]))
                moves.extend(path_exposures(coords, settings.feed, settings.power,
                                           settings.power_x, settings.power_y, settings.feed_x, settings.feed_y))
        job = MotionJob(machine, tuple(moves), settings.passes)
        issues = list(base.geometry_issues)
        try:
            validate_moves(job)
        except ValueError as error:
            issues.append(str(error))
        return copper, replace(base, job=job, issues=tuple(dict.fromkeys(issues))), settings


class IsolationSnapshot:
    """Lazy geometry belongs to the generated snapshot, never live UI settings."""
    def __init__(self, source, copper, plan, settings, cache, display_key):
        self.source, self.copper, self.plan, self.settings = source, copper, plan, settings
        self.cache, self.display_key = cache, display_key

    def matches_cache(self):
        return (self.cache is not None and self.cache.value is not None
                and self.cache.value[0] is self.copper
                and self.cache.value[1].paths is self.plan.paths)

    def complete(self):
        self.plan = with_burn_footprint(self.plan)
        if self.matches_cache():
            copper, base = self.cache.value
            self.cache.value = copper, replace(base, footprint=self.plan.footprint)
        return self.plan

    def artifacts(self):
        return isolation_artifacts(self.source, self.copper, self.complete(), self.settings)

    def gcode_artifacts(self):
        if self.plan.issues:
            raise ValueError('Isolation is blocked: ' + '; '.join(self.plan.issues))
        # G-code depends only on validated movements, not the covered-area geometry.
        return {'isolation.gcode': gcode(self.plan.job)}

    def display(self, base, gpu, on_progress=None):
        progress = on_progress or (lambda value, stage: None)
        started = perf_counter()
        progress(0, 'Calculating burn footprint')
        plan = self.complete()
        progress(70, 'Preparing burn-footprint preview')
        path = painter_path(plan.footprint)
        detail = dict(layers={'Burn footprint': path})
        if gpu:
            gpu_display(detail, {'Burn footprint': plan.footprint})
        result = dict(base, layers={**base['layers'], 'Burn footprint': path},
                      footprint_tiles=() if gpu else footprint_tiles(plan.footprint, path),
                      footprint_ready=True, preserve_view=True)
        if gpu:
            result['gpu_meshes'] = {**base.get('gpu_meshes', {}), **detail.get('gpu_meshes', {})}
            if 'gpu_error' in detail:
                result['gpu_error'] = detail['gpu_error']
        result.pop('footprint_factory', None)
        result['footprint_seconds'] = perf_counter()-started
        if self.matches_cache():
            self.cache.display = self.display_key, dict(result)
        progress(100, 'Burn-footprint preview ready')
        return result


def attach_isolation_snapshot(result, source, copper, plan, settings, cache, display_key, gpu):
    result['exposure_preview'] = ExposurePreview.from_job(plan.job)
    snapshot = IsolationSnapshot(source, copper, plan, settings, cache, display_key)
    result['isolation_snapshot'] = snapshot
    result['artifact_factory'] = snapshot.artifacts
    result['gcode_factory'] = snapshot.gcode_artifacts
    result['footprint_ready'] = 'Burn footprint' in result['layers']
    result.pop('footprint_factory', None)
    if not result['footprint_ready']:
        base = dict(result)
        result['footprint_factory'] = lambda on_progress=None: snapshot.display(base, gpu, on_progress)


def prepare(source, config, operation, *args, **kwargs):
    source_bytes = Path(source).read_bytes() if operation != 'calibration' else b''
    result = _prepare(source, config, operation, *args, **kwargs)
    metadata = dict(project_source=source_bytes, project_config=config, project_operation=operation)
    result.update(metadata)
    if result.get('footprint_factory'):
        factory = result['footprint_factory']
        def footprint(on_progress=None):
            restored = factory(on_progress)
            restored.update(metadata)
            return restored
        result['footprint_factory'] = footprint
    return result


class ClearingSnapshot:
    def __init__(self, job, openings, config, source_name, warnings, footprint=None):
        self.job, self.openings = job, openings
        self.config, self.source_name = config, source_name
        self.warnings = list(warnings)
        self.footprint = footprint

    def complete(self):
        if self.footprint is None:
            from .workspace import clearing_footprint
            self.footprint, warnings = clearing_footprint(self.job, self.openings)
            self.warnings = list(dict.fromkeys(self.warnings + warnings))
        return self.footprint

    def artifacts(self):
        footprint = self.complete()
        x0, y0, x1, y1 = self.openings.bounds
        diagnostic = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{x0-1} {-y1-1} {x1-x0+2} {y1-y0+2}">'
                      '<g transform="scale(1,-1)">' + self.openings.svg(fill_color='#199b83') +
                      footprint.svg(fill_color='#eeb252') + '</g></svg>')
        return {self.job.title+'.gcode': gcode(self.job), self.job.title+'.svg': diagnostic,
                'settings.json': json.dumps(self.config, indent=2),
                'report.json': json.dumps(dict(source=self.source_name, warnings=self.warnings,
                                               gcode_exported=True, heating=heating_report(self.job),
                                               travel_optimization=(asdict(self.job.travel_report)
                                                                    if self.job.travel_report else None)), indent=2)}

    def display(self, base, gpu, on_progress=None):
        progress = on_progress or (lambda value, stage: None)
        started = perf_counter()
        progress(0, 'Calculating burn footprint and checking coverage')
        footprint = self.complete()
        progress(70, 'Preparing burn-footprint preview')
        result = dict(base, layers={**base['layers'], 'Burn footprint': painter_path(footprint)},
                      footprint_ready=True, preserve_view=True, warnings=list(self.warnings),
                      issues=['Warning: '+w for w in self.warnings])
        if gpu:
            detail = gpu_display({'layers': {'Burn footprint': result['layers']['Burn footprint']}},
                                 {'Burn footprint': footprint})
            result['gpu_meshes'] = {**base.get('gpu_meshes', {}), **detail.get('gpu_meshes', {})}
            if 'gpu_error' in detail:
                result['gpu_error'] = detail['gpu_error']
        else:
            result['footprint_tiles'] = footprint_tiles(footprint, result['layers']['Burn footprint'])
        result.pop('footprint_factory', None)
        result['footprint_seconds'] = perf_counter()-started
        progress(100, 'Burn footprint ready')
        return result


def exposure_mesh(result):
    """Reuse a prepared exposure mesh, including for legacy/default-color views."""
    meshes = result.setdefault('gpu_meshes', {})
    if 'Exposure' not in meshes:
        from .gpu import line_mesh
        meshes['Exposure'] = line_mesh(result['layers']['Exposure'], lod=True)
    return meshes['Exposure']


def attach_clearing_snapshot(result, snapshot, gpu=False):
    result['exposure_preview'] = ExposurePreview.from_job(snapshot.job)
    if gpu and 'Exposure' in result['layers']:
        exposure_mesh(result)
    if snapshot.job.travel_report is not None:
        report = snapshot.job.travel_report
        result['travel_summary'] = (f'Between-pad travel: {report.before_mm:.2f} mm → {report.after_mm:.2f} mm '
                                    f'({report.reduction_percent:.1f}% reduction)')
    if snapshot.job.heat_reports:
        parts = list(getattr(snapshot.openings, 'geoms', (snapshot.openings,)))
        reference = snapshot.job.heat_reports[0].target or max(r.peak_after for r in snapshot.job.heat_reports) or 1
        buckets = {name: [] for name in COLORS if name.startswith('Heat:')}
        names = list(buckets)
        for report in snapshot.job.heat_reports:
            if report.opening_index >= len(parts):
                raise ValueError('Invalid heating opening reference')
            ratio = report.peak_after/reference
            name = names[0 if ratio < .5 else 1 if ratio < .8 else 2]
            buckets[name].append(parts[report.opening_index])
        shapes = {name: unary_union(parts) for name, parts in buckets.items() if parts}
        layers = {name: painter_path(shape) for name, shape in shapes.items()}
        result['layers'].update(layers)
        if gpu:
            detail = gpu_display({'layers': layers}, shapes)
            result['gpu_meshes'] = {**result.get('gpu_meshes', {}), **detail.get('gpu_meshes', {})}
            if 'gpu_error' in detail:
                result['gpu_error'] = detail['gpu_error']
    result['clearing_snapshot'] = snapshot
    result['artifact_factory'] = snapshot.artifacts
    result['gcode_factory'] = lambda: {snapshot.job.title+'.gcode': gcode(snapshot.job)}
    if not result.get('footprint_ready'):
        base = dict(result)
        result['footprint_factory'] = lambda on_progress=None: snapshot.display(base, gpu, on_progress)


def heating_report(job):
    from .thermal import MODEL, ASSUMPTIONS
    return dict(model=MODEL, assumptions=ASSUMPTIONS,
                openings=[asdict(report) for report in job.heat_reports])


def prepare_workspace(sources, anchor, selected, config, operation, gpu=False, on_progress=None, boundary_index=-1):
    section = 'mask' if 'mask' in config else 'isolation'
    settings = config[section]
    artworks = aligned_layers(sources, anchor, (settings['origin_x'], settings['origin_y']))
    profile = board_profile(sources, artworks, boundary_index) if boundary_index >= 0 else None
    if operation == 'preview':
        result = dict(layers={}, artifacts={}, issues=[], regions=[], ready=False,
                      summary=f'{len(sources)} aligned Gerber layers. Select a machining source and generate.')
    elif operation in ('mask', 'clearing', 'inverted'):
        inverted = operation == 'inverted' if operation != 'mask' else None
        job, openings, footprint, warnings = generate_mask(
            artworks[selected], Machine(**config['machine']), MaskSettings(**settings), profile, on_progress,
            inverted=inverted, include_footprint=False)
        exposure, travel = motion_paths(job)
        result = dict(layers={'Exposure': exposure, 'Travel': travel},
                      artifacts={job.title+'.gcode': gcode(job)},
                      issues=['Warning: '+w for w in warnings], warnings=warnings, blocking_issues=[],
                      regions=[], ready=True, footprint_ready=False,
                      summary=f'{job.title.replace("-", " ").title()} • {sources[selected].name} • {len(job.moves):,} movements')
    else:
        result = _prepare(sources[selected].name, config, 'isolation', gpu=gpu, artwork=artworks[selected],
                          defer_exports=True, defer_footprint=True, on_progress=on_progress, board=profile)
    overlays = {f'Source {index+1}: {source.name}': painter_path(artwork.preview_geometry)
                for index, (source, artwork) in enumerate(zip(sources, artworks))}
    colors = {f'Source {index+1}: {source.name}': source.color for index, source in enumerate(sources)}
    def decorate(value):
        value['layers'] = {**overlays, **{k: v for k, v in value['layers'].items() if k not in ('Copper', 'Outlines')}}
        if profile is not None:
            value['layers']['Board'] = painter_path(profile)
        value.update(layer_colors=colors,
                     layer_fills={f'Source {index+1}: {source.name}': not source.artwork.geometry.is_empty
                                  for index, source in enumerate(sources)},
                     project_source=sources[selected].data,
                     project_config=config, project_operation=operation)
        return value
    decorate(result)
    if operation in ('mask', 'clearing', 'inverted'):
        attach_clearing_snapshot(result, ClearingSnapshot(job, openings, config, sources[selected].name, warnings), gpu)
    if result.get('footprint_factory'):
        factory = result['footprint_factory']
        result['footprint_factory'] = lambda on_progress=None: decorate(factory(on_progress))
    if operation in ('mask', 'clearing', 'inverted') and on_progress:
        on_progress(100, 'Clearing paths ready; burn footprint not calculated')
    return result


def _prepare(source, config, operation, gpu=False, on_paths=None, cache=None, defer_exports=False,
            on_progress=None, defer_footprint=False, artwork=None, board=None):
    """Worker-only pipeline. Returned artifacts are a snapshot of this job."""
    if operation == 'preview':
        machine, settings = parse_isolation_config(config)
        copper = artwork or load_copper(source, origin=(settings.origin_x, settings.origin_y))
        board = box(settings.board_x, settings.board_y, settings.board_x + settings.board_width,
                    settings.board_y + settings.board_height)
        result = dict(layers={'Board': painter_path(board), 'Copper': painter_path(copper.geometry)},
                    artifacts={}, issues=[], regions=[], ready=False,
                    import_warnings=list(copper.warnings),
                    summary=f'{copper.object_count} Gerber objects • {", ".join(copper.file_function) or "Unspecified layer"} • {copper.file_polarity} • Review artwork before generating isolation.')
        if copper.outlines is not None and not copper.outlines.is_empty:
            result['layers']['Outlines'] = painter_path(copper.outlines)
        return gpu_display(result, {'Copper': copper.geometry}) if gpu else result
    if operation == 'isolation':
        started = perf_counter()
        progress = on_progress or (lambda value, stage: None)
        progress(0, 'Starting isolation')
        if artwork is not None:
            from .isolation import generate_isolation
            machine, settings = parse_isolation_config(config)
            copper = artwork
            plan = generate_isolation(copper, machine, settings, on_progress=on_progress,
                                      include_footprint=not defer_footprint, board=board)
        else:
            copper, plan, settings = (cache.build(source, config, on_progress=on_progress,
                                             include_footprint=not defer_footprint) if cache is not None
                                  else build_isolation(source, config, on_progress=on_progress,
                                                       include_footprint=not defer_footprint))
        generation_seconds = perf_counter() - started
        progress(80, 'Preparing isolation path preview')
        display_key = (gpu, settings.passes, defer_footprint)
        if cache is not None and cache.display is not None and cache.display[0] == display_key:
            result = dict(cache.display[1], issues=list(plan.issues)+['Warning: '+w for w in plan.warnings],
                          blocking_issues=list(plan.issues), warnings=list(plan.warnings), ready=not plan.issues)
            result['artifacts'] = {}
            attach_isolation_snapshot(result, source, copper, plan, settings, cache, display_key, gpu)
            if not defer_exports:
                result['artifacts'] = result['artifact_factory']()
            result.update(generation_seconds=generation_seconds, preview_seconds=perf_counter()-started)
            progress(100, 'Isolation preview ready')
            return result
        layers = {'Board': painter_path(plan.board), 'Copper': painter_path(plan.copper),
                  'Problems': painter_path(plan.inaccessible)}
        layers['Exposure'], layers['Travel'] = motion_paths(plan.job)
        result = dict(layers=layers, artifacts={}, exposure_preview=ExposurePreview.from_job(plan.job),
                    issues=list(plan.issues)+['Warning: '+w for w in plan.warnings],
                    blocking_issues=list(plan.issues), warnings=list(plan.warnings),
                    regions=problem_regions(plan.inaccessible), ready=not plan.issues,
                    import_warnings=list(copper.warnings),
                    summary=f'{plan.contour_count} contour levels • {len(plan.paths)} loops • {len(plan.job.moves):,} movements')
        if gpu:
            gpu_display(result, {'Copper': plan.copper})
        result['generation_seconds'] = generation_seconds
        if defer_footprint:
            attach_isolation_snapshot(result, source, copper, plan, settings, cache, display_key, gpu)
            if not defer_exports:
                result['artifacts'] = result['artifact_factory']()
            result['preview_seconds'] = perf_counter()-started
            if cache is not None:
                cache.display = display_key, dict(result)
            progress(100, 'Isolation paths ready; burn footprint not calculated')
            return result
        if on_paths is not None:
            # Publish a separate snapshot: queued signals must never observe
            # dictionaries that the worker subsequently mutates.
            on_paths(dict(result, ready=False))
        progress(90, 'Preparing orange burn area')
        footprint = painter_path(plan.footprint)
        detail = dict(layers={'Burn footprint': footprint})
        if gpu:
            gpu_display(detail, {'Burn footprint': plan.footprint})
        result = dict(result, layers={**layers, 'Burn footprint': footprint},
                      footprint_tiles=() if gpu else footprint_tiles(plan.footprint, footprint))
        if gpu:
            result['gpu_meshes'] = {**result.get('gpu_meshes', {}), **detail.get('gpu_meshes', {})}
            if 'gpu_error' in detail:
                result['gpu_error'] = detail['gpu_error']
        attach_isolation_snapshot(result, source, copper, plan, settings, cache, display_key, gpu)
        if cache is not None:
            cache.display = (display_key, dict(result))
        if not defer_exports:
            result['artifacts'] = result['artifact_factory']()
        result['preview_seconds'] = perf_counter() - started
        progress(100, 'Isolation preview ready')
        return result
    if not isinstance(config, dict) or set(config) != {'machine', 'calibration'}:
        raise ValueError('config must contain exactly machine and calibration objects')
    try:
        machine, settings = Machine(**config['machine']), Calibration(**config['calibration'])
    except TypeError as error:
        raise ValueError(f'invalid configuration fields: {error}') from error
    job = generate(machine, settings)
    segments = []
    for a, b in zip(job.moves, job.moves[1:]):
        if isinstance(b, Expose):
            segments.append(LineString([(round(a.x, 4), round(a.y, 4)), (round(b.x, 4), round(b.y, 4))]))
    rx, ry = machine.laser_spot_x / 2, machine.laser_spot_y / 2
    footprint = scale(scale(unary_union(segments), xfact=1/rx, yfact=1/ry, origin=(0, 0)).buffer(1),
                      xfact=rx, yfact=ry, origin=(0, 0))
    exposure, travel = motion_paths(job)
    footprint_path = painter_path(footprint)
    result = dict(layers={'Exposure': exposure, 'Travel': travel, 'Burn footprint': footprint_path},
                exposure_preview=ExposurePreview.from_job(job),
                footprint_tiles=() if gpu else footprint_tiles(footprint, footprint_path),
                artifacts={'calibration.gcode': gcode(job), 'calibration.svg': svg(job),
                           'settings.json': json.dumps({'machine': asdict(machine), 'calibration': asdict(settings)}, indent=2) + '\n'},
                issues=[], regions=[], ready=True, samples=[(s.index, s.x, s.y) for s in job.samples],
                summary=f'Calibration • {len(job.samples)} samples • {len(job.moves):,} movements')
    return gpu_display(result, {'Burn footprint': footprint}) if gpu else result


class WorkerSignals(QObject):
    finished = Signal(int, object, str)
    paths_ready = Signal(int, object)
    progress = Signal(int, int, str)


class Worker(QRunnable):
    def __init__(self, revision, function, progressive=False):
        super().__init__()
        self.revision, self.function = revision, function
        self.signals = WorkerSignals()
        self.progressive = progressive
        self.cancel_event = Event()

    def cancel(self):
        self.cancel_event.set()

    @Slot()
    def run(self):
        try:
            with cancellation_scope(self.cancel_event):
                def paths(result):
                    checkpoint()
                    self.signals.paths_ready.emit(self.revision, result)
                def progress(value, stage):
                    checkpoint()
                    self.signals.progress.emit(self.revision, value, stage)
                result = self.function(paths, progress) if self.progressive else self.function()
            self.signals.finished.emit(self.revision, result, '')
        except OperationCancelled:
            self.signals.finished.emit(self.revision, {'cancelled': True}, '')
        except Exception as error:
            self.signals.finished.emit(self.revision, None, str(error))


class LayerDragHandle(QLabel):
    def __init__(self, stack, name):
        super().__init__()
        self.stack, self.name = stack, name
        self.press_position = None
        self.setFixedWidth(16)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setAccessibleName('Reorder ' + name)
        self.setStyleSheet('color: #64748b; background: transparent;')

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor('#64748b'))
        for x in (-2, 2):
            for y in (-5, 0, 5):
                painter.drawEllipse(QPointF(self.width()/2+x, self.height()/2+y), 1, 1)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.press_position = event.position().toPoint()
            event.accept()

    def mouseMoveEvent(self, event):
        if (self.press_position is not None and event.buttons() & Qt.MouseButton.LeftButton
                and (event.position().toPoint()-self.press_position).manhattanLength() >= QApplication.startDragDistance()):
            self.press_position = None
            drag = QDrag(self)
            mime = QMimeData()
            mime.setData(self.stack.mime_type, self.name.encode())
            drag.setMimeData(mime)
            drag.setPixmap(self.parentWidget().grab())
            drag.exec(Qt.DropAction.MoveAction)


class LayerStack(QWidget):
    order_changed = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName('settingsPanel')
        self.setAcceptDrops(True)
        self.mime_type = f'application/x-tracecam-layer-{id(self)}'
        self.rows = {}
        self.drop_y = None
        self.list_layout = QVBoxLayout(self)
        self.list_layout.setContentsMargins(4, 4, 4, 4)
        self.list_layout.setSpacing(2)
        self.list_layout.addStretch()

    def add_row(self, name, row):
        self.rows[name] = row
        row.setProperty('layerName', name)
        row.layout().insertWidget(0, LayerDragHandle(self, name))
        self.list_layout.insertWidget(self.list_layout.count()-1, row)

    def remove_row(self, name):
        row = self.rows.pop(name)
        self.list_layout.removeWidget(row)
        row.deleteLater()

    def order(self):
        return [self.list_layout.itemAt(index).widget().property('layerName')
                for index in range(self.list_layout.count()-1)]

    def set_order(self, names):
        ordered = list(dict.fromkeys([name for name in names if name in self.rows] + self.order()))
        for index, name in enumerate(ordered):
            self.list_layout.removeWidget(self.rows[name])
            self.list_layout.insertWidget(index, self.rows[name])
        self.order_changed.emit()

    def drop_target(self, y):
        return next((name for name in self.order()
                     if not self.rows[name].isHidden() and y < self.rows[name].geometry().center().y()), None)

    def dragEnterEvent(self, event):
        if event.mimeData().hasFormat(self.mime_type):
            event.acceptProposedAction()

    def dragMoveEvent(self, event):
        if not event.mimeData().hasFormat(self.mime_type):
            return
        target = self.drop_target(event.position().y())
        visible = [row for row in self.rows.values() if not row.isHidden()]
        self.drop_y = (self.rows[target].y()-1 if target else
                       max((row.geometry().bottom()+1 for row in visible), default=4))
        self.update()
        parent = self.parentWidget()
        while parent is not None and not isinstance(parent, QScrollArea):
            parent = parent.parentWidget()
        if parent is not None:
            y = self.mapTo(parent.viewport(), event.position().toPoint()).y()
            bar = parent.verticalScrollBar()
            if y < 24:
                bar.setValue(bar.value()-12)
            elif y > parent.viewport().height()-24:
                bar.setValue(bar.value()+12)
        event.acceptProposedAction()

    def dragLeaveEvent(self, event):
        self.drop_y = None
        self.update()

    def dropEvent(self, event):
        if not event.mimeData().hasFormat(self.mime_type):
            return
        name = bytes(event.mimeData().data(self.mime_type)).decode()
        if name not in self.rows:
            return
        target = self.drop_target(event.position().y())
        if target != name:
            names = [key for key in self.order() if key != name]
            names.insert(names.index(target) if target in names else len(names), name)
            self.set_order(names)
        self.drop_y = None
        self.update()
        event.acceptProposedAction()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.drop_y is not None:
            painter = QPainter(self)
            painter.setPen(QPen(QColor('#18a66c'), 2))
            painter.drawLine(4, self.drop_y, self.width()-4, self.drop_y)


class WorkspaceMenuBar(QMenuBar):
    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.actionAt(event.position().toPoint()) is None:
            handle = self.window().windowHandle()
            if handle is not None:
                handle.startSystemMove()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.actionAt(event.position().toPoint()) is None:
            self.window().toggle_maximized()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class SettingsSplitterHandle(QSplitterHandle):
    def __init__(self, orientation, parent):
        super().__init__(orientation, parent)
        self.setCursor(Qt.CursorShape.SplitHCursor)
        self.setAccessibleName('Resize side panel')

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor('#64748b'))
        for offset in (-5, 0, 5):
            painter.drawEllipse(QPointF(self.width() / 2, self.height() / 2 + offset), 1.25, 1.25)


class SettingsSplitter(QSplitter):
    def __init__(self):
        super().__init__(Qt.Orientation.Horizontal)
        self.setHandleWidth(6)
        self.setChildrenCollapsible(False)

    def createHandle(self):
        return SettingsSplitterHandle(self.orientation(), self)


class OperationSelector(QWidget):
    currentIndexChanged = Signal(int)

    def __init__(self):
        super().__init__()
        self.setObjectName('operationSelector')
        self.setAccessibleName('Operation')
        layout = QGridLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.group = QButtonGroup(self)
        for index, name in enumerate(('Isolation', 'Area clearing', 'Inverted clearing', 'Calibration')):
            button = QPushButton(name)
            button.setObjectName('operation' + name)
            button.setCheckable(True)
            self.group.addButton(button, index)
            layout.addWidget(button, index // 2, index % 2)
        self.group.button(0).setChecked(True)
        self.group.idToggled.connect(self._selection_changed)

    def _selection_changed(self, index, checked):
        if checked:
            self.currentIndexChanged.emit(index)

    def currentText(self):
        return self.group.checkedButton().text()

    def setCurrentText(self, text):
        if text == 'Mask removal':
            text = 'Area clearing'
        for button in self.group.buttons():
            if button.text() == text:
                button.setChecked(True)
                return


class BoardView(QGraphicsView):
    position = Signal(str)
    backend_changed = Signal(str)

    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setBackgroundBrush(QColor('#f7f9fc'))
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        # All geometry is display-only. Avoid expensive item shape hit-testing
        # on mouse press; view-level pan/zoom and list navigation still work.
        self.setInteractive(False)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setMouseTracking(True)
        self.layers = {}
        self.layer_order = []
        self.gpu_enabled = False
        self.last_display = None
        self.exposure_color_mode = 'default'
        self.exposure_line_width = 2
        self.backend_message = 'CPU preview'
        self.coordinate_text = 'X —   Y — mm'
        if os.environ.get('TRACECAM_RENDERER', 'auto') != 'cpu' and QApplication.platformName() not in ('offscreen', 'minimal'):
            try:
                from .gpu import GPUViewport
                viewport = GPUViewport()
                viewport.failed.connect(self.gpu_failed, Qt.ConnectionType.QueuedConnection)
                self.setViewport(viewport)
                self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.FullViewportUpdate)
                self.gpu_enabled = True
                self.backend_message = 'GPU preview'
            except (ImportError, RuntimeError):
                self.backend_message = 'CPU preview (GPU unavailable)'
        self.viewport().setMouseTracking(True)
        self.viewport().setCursor(Qt.CursorShape.CrossCursor)

    def paintEvent(self, event):
        viewport = self.viewport() if self.gpu_enabled else None
        if viewport is not None:
            viewport.begin_preview_frame()
        try:
            super().paintEvent(event)
        finally:
            if self.gpu_enabled and self.viewport() is viewport:
                viewport.end_preview_frame()

    def gpu_failed(self, reason):
        if not self.gpu_enabled:
            return
        self.gpu_enabled = False
        old = self.viewport()
        if old.isValid():
            old.cleanup()
        self.setViewport(QWidget())
        self.viewport().setMouseTracking(True)
        self.viewport().setCursor(Qt.CursorShape.CrossCursor)
        self.backend_message = 'CPU preview (GPU unavailable)'
        self.backend_changed.emit(f'GPU unavailable: {reason}')
        if self.last_display:
            result, visible = self.last_display
            visible = {name: item.isVisible() for name, item in self.layers.items()}
            self.display(result, visible)

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self.check_gpu)

    def check_gpu(self):
        if self.gpu_enabled and not self.viewport().isValid():
            self.gpu_failed('OpenGL context unavailable')

    def expand_pan_area(self):
        # Keep scrollable space around the viewport, even when artwork fits.
        # Grow as the user drags instead of constraining navigation to artwork.
        visible = self.mapToScene(self.viewport().rect()).boundingRect()
        margin_x, margin_y = max(visible.width(), 1), max(visible.height(), 1)
        self.setSceneRect(self.sceneRect().united(
            visible.adjusted(-margin_x, -margin_y, margin_x, margin_y)))

    def grid_spacing(self):
        target = 35 / max(abs(self.transform().m11()), 0.000001)
        base = 10 ** math.floor(math.log10(target))
        return next(factor * base for factor in (1, 2, 5, 10) if factor * base >= target)

    def drawBackground(self, painter, rect):
        painter.fillRect(rect, QColor('#f7f9fc'))
        spacing = self.grid_spacing()
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        for vertical, low, high in ((True, rect.left(), rect.right()),
                                    (False, rect.top(), rect.bottom())):
            for index in range(math.ceil(low / spacing), math.floor(high / spacing) + 1):
                value = index * spacing
                color = '#8c9caf' if index == 0 else '#c5d0dd' if index % 5 == 0 else '#e1e7ef'
                pen = QPen(QColor(color))
                pen.setCosmetic(True)
                painter.setPen(pen)
                if vertical:
                    painter.drawLine(QPointF(value, rect.top()), QPointF(value, rect.bottom()))
                else:
                    painter.drawLine(QPointF(rect.left(), value), QPointF(rect.right(), value))
        painter.restore()

    def drawForeground(self, painter, rect):
        painter.save()
        painter.resetTransform()
        painter.setPen(QColor('#506176'))
        painter.drawText(12, self.viewport().height() - 12 - painter.fontMetrics().height() - 4,
                         self.coordinate_text)
        painter.drawText(12, self.viewport().height() - 12,
                         f'Grid: {self.grid_spacing():g} mm • {self.backend_message}')
        preview = self.last_display[0].get('exposure_preview') if self.last_display else None
        exposure = self.layers.get('Exposure')
        if self.exposure_color_mode != 'default' and preview is not None and exposure is not None and exposure.isVisible():
            text = preview.legend(self.exposure_color_mode)
            if text:
                width = max(220, painter.fontMetrics().horizontalAdvance(text)+20)
                painter.fillRect(QRectF(8, 8, width, 53), QColor(255, 255, 255, 235))
                painter.drawText(16, 26, text)
                gradient = QLinearGradient(16, 0, width, 0)
                low, high = preview.value_range(self.exposure_color_mode)
                for value in (0, .5, 1):
                    gradient.setColorAt(value, gradient_color(value if high != low else 32/63))
                painter.fillRect(QRectF(16, 35, width-16, 12), gradient)
        painter.restore()

    def exposure_menu(self, parent=None):
        menu = QMenu(parent or self)
        group = QActionGroup(menu)
        group.setExclusive(True)
        result = self.last_display[0] if self.last_display else {}
        preview = result.get('exposure_preview')
        available = preview is not None and len(preview.segments) > 0 and 'Exposure' in result.get('layers', {})
        for mode, label in EXPOSURE_MODES.items():
            action = menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(mode == self.exposure_color_mode)
            action.setEnabled(mode == 'default' or available)
            if not available and mode != 'default':
                action.setToolTip('Generate exposure paths to show speed and power values.')
            group.addAction(action)
            action.triggered.connect(lambda checked=False, selected=mode: self.set_exposure_color_mode(selected))
        return menu

    def contextMenuEvent(self, event):
        item = self.layers.get('Exposure')
        if item is not None and item.isVisible() and self.last_display:
            path = self.last_display[0]['layers'].get('Exposure')
            position = self.mapToScene(event.pos())
            radius = 5/max(abs(self.transform().m11()), .000001)
            if path is not None and path.intersects(QRectF(position.x()-radius, position.y()-radius, 2*radius, 2*radius)):
                menu = self.exposure_menu()
                menu.exec(event.globalPos())
                menu.deleteLater()
                event.accept()
                return
        super().contextMenuEvent(event)

    def exposure_item(self, result):
        preview = result.get('exposure_preview')
        if self.exposure_color_mode == 'default' or preview is None or not len(preview.segments):
            if self.gpu_enabled:
                from .gpu import GPUItem
                return GPUItem(self.viewport(), exposure_mesh(result), COLORS['Exposure'], self.exposure_line_width)
            item = QGraphicsPathItem(result['layers']['Exposure'])
            pen = QPen(QColor(COLORS['Exposure']))
            pen.setCosmetic(True)
            pen.setWidthF(self.exposure_line_width)
            item.setPen(pen)
            return item
        group = QGraphicsItemGroup()
        for color, path, mesh in preview.groups(self.exposure_color_mode, self.gpu_enabled):
            if mesh is not None:
                from .gpu import GPUItem
                item = GPUItem(self.viewport(), mesh, color, self.exposure_line_width)
            else:
                item = QGraphicsPathItem(path)
                pen = QPen(QColor(color))
                pen.setCosmetic(True)
                pen.setWidthF(self.exposure_line_width)
                item.setPen(pen)
            group.addToGroup(item)
        return group

    def set_exposure_color_mode(self, mode):
        if mode not in EXPOSURE_MODES:
            raise ValueError('Invalid exposure color mode')
        if mode == self.exposure_color_mode:
            return
        self.exposure_color_mode = mode
        self.refresh_exposure_item()

    def set_exposure_line_width(self, width):
        if type(width) is not int or not 1 <= width <= 50:
            raise ValueError('Exposure line width must be between 1 and 50 px')
        if width != self.exposure_line_width:
            self.exposure_line_width = width
            self.refresh_exposure_item()

    def refresh_exposure_item(self):
        if self.last_display and 'Exposure' in self.layers:
            # Replace only this layer; keep camera, visibility, order and paths.
            old = self.layers['Exposure']
            if self.gpu_enabled and self.viewport().isValid():
                self.viewport().makeCurrent()
                self.viewport().clear_buffers()
                self.viewport().doneCurrent()
            item = self.exposure_item(self.last_display[0])
            item.setVisible(old.isVisible())
            item.setZValue(old.zValue())
            self.scene().removeItem(old)
            self.scene().addItem(item)
            self.layers['Exposure'] = item
        self.viewport().update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.expand_pan_area()

    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        if not delta:
            event.accept()
            return
        # Use this wheel event's position, rather than Qt's cached mouse
        # position (which is unreliable with scene interaction disabled).
        cursor = event.position().toPoint()
        target = self.mapToScene(cursor)
        self.expand_pan_area()
        factor = 1.25 if delta > 0 else 0.8
        if 0.01 < self.transform().m11() * factor < 100000:
            self.scale(factor, factor)
        self.expand_pan_area()
        offset = self.mapToScene(cursor) - target
        self.translate(offset.x(), offset.y())
        self.update_coordinates(cursor)
        event.accept()

    def update_coordinates(self, cursor):
        p = self.mapToScene(cursor)
        self.coordinate_text = f'X {p.x():.4f}   Y {-p.y():.4f} mm'
        self.position.emit(self.coordinate_text)
        self.viewport().update()

    def mouseMoveEvent(self, event):
        self.expand_pan_area()
        super().mouseMoveEvent(event)
        # Panning changes the scene transform; report the point after the drag.
        self.update_coordinates(event.position().toPoint())

    def mousePressEvent(self, event):
        super().mousePressEvent(event)
        self.viewport().setCursor(Qt.CursorShape.CrossCursor)
        self.update_coordinates(event.position().toPoint())

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        self.viewport().setCursor(Qt.CursorShape.CrossCursor)
        self.update_coordinates(event.position().toPoint())

    def fit(self):
        rect = self.scene().itemsBoundingRect()
        if not rect.isEmpty():
            self.fitInView(rect.adjusted(-1, -1, 1, 1), Qt.AspectRatioMode.KeepAspectRatio)
            self.expand_pan_area()

    def focus_bounds(self, bounds):
        x0, y0, x1, y1 = bounds
        self.fitInView(QRectF(x0-.25, -y1-.25, max(x1-x0, .01)+.5, max(y1-y0, .01)+.5),
                       Qt.AspectRatioMode.KeepAspectRatio)
        self.expand_pan_area()

    def set_layer_order(self, names):
        self.layer_order = list(names)
        order = list(dict.fromkeys(['Order numbers'] + self.layer_order + list(reversed(self.layers))))
        for index, name in enumerate(order):
            if name in self.layers:
                self.layers[name].setZValue(len(order)-index)
        self.viewport().update()

    def display(self, result, visible, *, fit=True):
        center = self.mapToScene(self.viewport().rect().center())
        self.last_display = (result, dict(visible))
        if self.gpu_enabled and result.get('gpu_error'):
            self.gpu_failed(result['gpu_error'])
            return
        if self.gpu_enabled and self.viewport().isValid():
            self.viewport().makeCurrent()
            self.viewport().clear_buffers()
            self.viewport().doneCurrent()
        self.scene().clear()
        self.layers = {}
        colors = {**COLORS, **result.get('layer_colors', {})}
        for name in (*result.get('layer_colors', {}), *COLORS):
            if name not in result['layers']:
                continue
            pen = QPen(QColor(colors[name]))
            pen.setCosmetic(True)
            # Logical screen pixels, independent of zoom or machine geometry.
            # A single-pixel antialiased stroke can fade between pixel centers.
            line_width = 2 if name in ('Board', 'Exposure', 'Problems') else 1
            pen.setWidthF(line_width)
            if name == 'Travel':
                pen.setStyle(Qt.PenStyle.DashLine)
            source_layer = name in result.get('layer_colors', {})
            filled = name in ('Copper', 'Burn footprint') or name.startswith('Heat:') or (
                source_layer and result.get('layer_fills', {}).get(name, True))
            if name == 'Exposure':
                item = self.exposure_item(result)
                self.scene().addItem(item)
            elif self.gpu_enabled and name in result.get('gpu_meshes', {}):
                from .gpu import GPUItem
                item = GPUItem(self.viewport(), result['gpu_meshes'][name], colors[name],
                               line_width, name == 'Travel')
                self.scene().addItem(item)
            elif name == 'Burn footprint' and result.get('footprint_tiles'):
                item = FootprintLayer(result['layers'][name], result['footprint_tiles'])
                self.scene().addItem(item)
            else:
                item = self.scene().addPath(result['layers'][name], QPen(Qt.PenStyle.NoPen) if filled else pen)
                if filled:
                    item.setBrush(QColor(colors[name]))
            if source_layer and filled:
                item.setOpacity(.8)
            item.setVisible(visible.get(name, True))
            self.layers[name] = item
        if result.get('samples'):
            numbers = QGraphicsItemGroup()
            self.scene().addItem(numbers)
            for index, x, y in result['samples']:
                label = self.scene().addSimpleText(f'#{index}')
                label.setPos(x, -y)
                label.setScale(.12)
                numbers.addToGroup(label)
            numbers.setVisible(visible.get('Order numbers', True))
            self.layers['Order numbers'] = numbers
        self.set_layer_order(self.layer_order)
        bounds = self.scene().itemsBoundingRect().adjusted(-5, -5, 5, 5)
        self.scene().setSceneRect(bounds)
        self.setSceneRect(bounds)
        if fit:
            self.fit()
        else:
            self.expand_pan_area()
            self.centerOn(center)


class MainWindow(QMainWindow):
    def __init__(self, preferences=None):
        super().__init__()
        self.preferences = preferences if preferences is not None else QSettings('TraceCAM', 'TraceCAM')
        self.setWindowTitle('TraceCAM — PCB laser workspace')
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        self.setContentsMargins(0, 0, 0, 0)
        self.setMouseTracking(True)
        QApplication.instance().installEventFilter(self)
        self.resize(1280, 850)
        self.revision = 0
        self.result = None
        self.busy = False
        self.closing = False
        self.worker = None
        self.paths_revision = None
        self.isolation_cache = IsolationCache()
        self.project_directory = None
        self.session_file = None  # Enabled by the application entry point.
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)
        self.fields = {}
        self.sources = []
        self.source_anchor = None
        self.selected_sources = {'isolation': 0, 'clearing': 0, 'inverted': 0}
        self.boundary_index = -1
        palette = QPalette()
        for role, color in (
            (QPalette.ColorRole.Window, '#eef2f6'),
            (QPalette.ColorRole.Base, '#ffffff'),
            (QPalette.ColorRole.AlternateBase, '#f8fafc'),
            (QPalette.ColorRole.Button, '#ffffff'),
            (QPalette.ColorRole.WindowText, '#243247'),
            (QPalette.ColorRole.Text, '#243247'),
            (QPalette.ColorRole.ButtonText, '#243247'),
            (QPalette.ColorRole.Highlight, '#d5eeea'),
            (QPalette.ColorRole.HighlightedText, '#134e4a'),
            (QPalette.ColorRole.PlaceholderText, '#64748b'),
        ):
            palette.setColor(role, QColor(color))
        for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
            palette.setColor(QPalette.ColorGroup.Disabled, role, QColor('#94a3b8'))
        self.setPalette(palette)
        self.setStyleSheet('''
            QWidget { font-size: 12px; color: #243247; background-color: #eef2f6; }
            QMenuBar { background: #292c2f; color: #f1f3f5; border: none; }
            QMenuBar::item { background: transparent; color: #f1f3f5; padding: 8px 16px; }
            QMenuBar::item:selected { background: #414549; }
            QMenu { background: #ffffff; border: 1px solid #cbd5e1; padding: 4px; }
            QMenu::item { padding: 7px 24px; }
            QMenu::item:selected { background: #e1f3eb; color: #177c56; }
            QWidget#windowControls { background: transparent; }
            QLabel { color: #243247; background: transparent; }
            QWidget#settingsPanel, QWidget#settingsViewport { background: #f8fafc; }
            QPushButton { background: #ffffff; color: #334155; border: 1px solid #cbd5e1;
                border-radius: 0; padding: 7px 12px; }
            QToolButton { border-radius: 0; }
            QPushButton:hover { background: #e8f2f1; border-color: #6a9c96; }
            QPushButton:pressed { background: #d5eeea; }
            QPushButton:focus { border: 1px solid #0f766e; }
            QPushButton:disabled { background: #e8edf2; color: #94a3b8; border-color: #d8e0e8; }
            QWidget#operationSelector QPushButton { padding: 7px 12px; border: none;
                border-bottom: 3px solid transparent; border-radius: 0; background: #e6e9ec; }
            QPushButton#operationIsolation { border-top-right-radius: 0; border-bottom-right-radius: 0; }
            QPushButton#operationCalibration { border-top-left-radius: 0; border-bottom-left-radius: 0; }
            QWidget#operationSelector QPushButton:checked { background: #ffffff; color: #16845b;
                border-bottom: 3px solid #18a66c; font-weight: bold; }
            QWidget#operationSelector QPushButton:hover { background: #f2f5f4; }
            QWidget#operationSelector QPushButton:focus { border-top: 1px solid #18a66c; }
            QPushButton#generate { background: #0f766e; color: #ffffff;
                border-color: #0f766e; font-weight: bold; padding: 11px; }
            QPushButton#generate:hover { background: #115e59; }
            QPushButton#generate:pressed { background: #134e4a; }
            QPushButton#generate:disabled { background: #a7c6c2; border-color: #a7c6c2; color: #f8fafc; }
            QLineEdit, QComboBox { background: #ffffff; color: #243247;
                border: 1px solid #cbd5e1; border-radius: 4px; padding: 5px; }
            QLineEdit:focus, QComboBox:focus { border: 1px solid #0f766e; }
            QLineEdit:disabled, QComboBox:disabled { background: #e8edf2; color: #94a3b8; }
            QToolButton#machineToggle { background: #e2e8f0; border: none;
                border-radius: 0; padding: 8px; font-weight: bold; }
            QToolButton#machineToggle:hover { background: #d5eeea; }
            QToolButton#machineToggle:focus { border: 1px solid #0f766e; }
            QLabel#operationHeading { color: #115e59; font-weight: bold; padding: 8px; }
            QScrollArea { border: none; background: #f8fafc; }
            QGraphicsView, QListWidget { background: #ffffff; color: #243247;
                border: 1px solid #cbd5e1; border-radius: 4px; }
            QListWidget::item { padding: 4px; }
            QListWidget::item:selected { background: #d5eeea; color: #134e4a; }
            QSplitter::handle { background: #eef2f6; }
            QStatusBar { background: #e2e8f0; color: #475569; }
            QToolTip { background: #243247; color: #ffffff;
                border: 1px solid #475569; padding: 10px; }
        ''')
        self.setMenuBar(WorkspaceMenuBar(self))
        self.menuBar().setNativeMenuBar(False)
        self.window_controls = QWidget(self.menuBar())
        self.window_controls.setObjectName('windowControls')
        controls_layout = QHBoxLayout(self.window_controls)
        controls_layout.setContentsMargins(0, 0, 0, 0)
        controls_layout.setSpacing(0)
        for name, icon, action in (
            ('Minimize', 'window-minimize.svg', self.showMinimized),
            ('Maximize or restore', 'window-maximize.svg', self.toggle_maximized),
            ('Close', 'window-close.svg', self.close),
        ):
            button = QToolButton()
            button.setAccessibleName(name)
            button.setIcon(QIcon(str(Path(__file__).parent / 'assets' / icon)))
            button.setFixedSize(36, 32)
            hover_color = '#c42b35' if name == 'Close' else '#414549'
            button.setStyleSheet('QToolButton { background: transparent; border: none; } '
                                f'QToolButton:hover {{ background: {hover_color}; }}')
            button.clicked.connect(action)
            controls_layout.addWidget(button)
        self.menuBar().setCornerWidget(self.window_controls, Qt.Corner.TopRightCorner)
        file_menu = self.menuBar().addMenu('&File')
        file_menu.addAction('&New workspace', self.new_workspace)
        file_menu.addSeparator()
        open_project_action = file_menu.addAction('&Open Project…', self.open_project)
        open_project_action.setShortcut(QKeySequence.StandardKey.Open)
        save_project_action = file_menu.addAction('&Save Project…', self.save_project)
        save_project_action.setShortcut(QKeySequence.StandardKey.Save)
        file_menu.addSeparator()
        file_menu.addAction('Add &Gerbers…', self.open_gerber)
        file_menu.addSeparator()
        file_menu.addAction('&Load settings…', self.load_settings)
        file_menu.addAction('Save se&ttings…', self.save_settings)
        edit_menu = self.menuBar().addMenu('&Edit')
        edit_menu.addAction('&Preferences…', self.show_preferences)
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(0, 4, 9, 9)
        self.mode = OperationSelector()
        self.mode.currentIndexChanged.connect(self.mode_changed)
        self.source = QLineEdit(root)
        self.source.hide()
        self.source.textChanged.connect(self.invalidate)
        split = SettingsSplitter()
        self.workspace_splitter = split
        layout.addWidget(split, 1)
        left = QWidget()
        left.setMinimumWidth(300)
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 2, 9)
        left_layout.addWidget(self.mode)
        layer_layout = QVBoxLayout()
        layer_layout.setContentsMargins(8, 0, 0, 0)
        left_layout.addLayout(layer_layout)
        self.source_selector = QComboBox()
        self.source_selector.setAccessibleName('Machining source layer')
        self.source_selector.currentIndexChanged.connect(self.select_source)
        self.source_label = QLabel('Machining source')
        layer_layout.addWidget(self.source_label)
        layer_layout.addWidget(self.source_selector)
        self.boundary_label = QLabel('Boundary layer (optional; required for inverted clearing)')
        self.boundary_label.setWordWrap(True)
        layer_layout.addWidget(self.boundary_label)
        self.boundary_selector = QComboBox()
        self.boundary_selector.currentIndexChanged.connect(self.select_boundary)
        layer_layout.addWidget(self.boundary_selector)
        self.profile_note = QLabel('Board bounds use the selected boundary.')
        self.profile_note.setWordWrap(True)
        left_layout.addWidget(self.profile_note)
        settings_scroll = QScrollArea()
        settings_scroll.viewport().setObjectName('settingsViewport')
        settings_scroll.setWidgetResizable(True)
        settings_content = QWidget()
        settings_content.setObjectName('settingsPanel')
        settings_layout = QVBoxLayout(settings_content)
        settings_layout.setContentsMargins(0, 0, 0, 0)
        self.machine_toggle = QToolButton()
        self.machine_toggle.setObjectName('machineToggle')
        self.machine_toggle.setText('Machine settings')
        self.machine_toggle.setCheckable(True)
        self.machine_toggle.setArrowType(Qt.ArrowType.RightArrow)
        self.machine_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        settings_layout.addWidget(self.machine_toggle)
        self.settings_panels = {}
        for section, defaults in DEFAULTS.items():
            if section == 'isolation':
                self.operation_heading = QLabel('Isolation settings')
                self.operation_heading.setObjectName('operationHeading')
                settings_layout.addWidget(self.operation_heading)
            content = QWidget()
            content.setObjectName('settingsPanel')
            form = QFormLayout(content)
            keys = [key for key in defaults if key not in ('power_x', 'power_y', 'feed_x', 'feed_y')]
            if section in ('isolation', 'mask'):
                position = keys.index('power')
                keys[position:position+1] = ['power_x', 'power_y']
                position = keys.index('feed')
                keys[position:position+1] = ['feed_x', 'feed_y']
            for key in keys:
                value = defaults[key]
                if key == 'overlap_percent':
                    value = 50
                if key == 'interpretation':
                    continue
                if isinstance(value, bool):
                    field = QCheckBox()
                    field.setChecked(value)
                    field.toggled.connect(self.settings_edited)
                elif key in ('controller', 'laser_mode'):
                    field = QComboBox()
                    field.addItems(['grbl-1.1'] if key == 'controller' else ['M3', 'M4'])
                    field.setCurrentText(value)
                    field.currentTextChanged.connect(self.settings_edited)
                else:
                    field = QLineEdit('' if value is None else ', '.join(map(str, value)) if isinstance(value, list) else str(value))
                    field.textChanged.connect(self.settings_edited)
                self.fields[section, key] = field
                if key == 'label_gap_y':
                    field.setPlaceholderText('Auto')
                if key in ('hatch_spacing', 'contour_offset') or (section == 'calibration' and key in ('speeds', 'powers')):
                    # Retain original spacing for old projects and sessions;
                    # only overlap is presented for new edits.
                    field.setParent(content)
                    field.hide()
                    continue
                if key == 'overlap_percent':
                    field.setToolTip('Sets how much neighboring burn lines overlap, as a percentage of the laser burn width. '
                                     'At 50%, each line overlaps half of the neighboring line width. At 0%, their edges just touch.\n\n'
                                     'Higher values place lines closer together, adding more burning and processing time. '
                                     'Negative values leave gaps. The value must stay below 100%.\n\n'
                                     'TraceCAM uses the X/Y spot sizes and line direction to calculate the spacing. '
                                     'Leave blank to use the older spacing value saved in the project.')
                    legacy_key = 'contour_offset' if section == 'isolation' else 'hatch_spacing'
                    legacy = self.fields[section, legacy_key]
                    def update_spacing_hint(*_, target=field, source=legacy):
                        target.setPlaceholderText(f'Legacy spacing: {source.text()} mm')
                    legacy.textChanged.connect(update_spacing_hint)
                    update_spacing_hint()
                if key == 'optimize_travel':
                    field.setToolTip('Changes the order in which pads are processed to shorten laser-off movement between them. '
                                     'The first pad stays the same, and the burn lines inside each pad stay unchanged.\n\n'
                                     'Turning this on can reduce travel time. It chooses shorter travel routes, '
                                     'but does not deliberately alternate distant pads to give nearby areas more cooling time.')
                if section == 'mask' and key.startswith('heat_'):
                    tips = {
                        'heat_adaptation': 'Lets TraceCAM adjust each opening to try to keep its estimated heating below your target. '
                                           'It first lowers laser power. If needed, it then slows the laser-off moves between burn lines to allow more cooling.\n\n'
                                           'When off, heating is estimated without changing the burn settings. Before turning it on, '
                                           'use real burn tests to choose a target and the lowest power that still clears the coating.',
                        'heat_target': 'Sets the highest estimated heating you want an opening to reach. This is a comparison number, not degrees Celsius.\n\n'
                                       'Start with the peak index from a test pad that cleared successfully. With heat adaptation on, '
                                       'a lower target asks for less heating, which may require lower power or longer cooling moves. '
                                       'The target may not be reachable within your limits. Leave blank to compare estimates without a target.',
                        'heat_response_time': 'Tells the heat estimate how quickly a pad cools while the laser is off. Larger values mean slower cooling; smaller values mean faster cooling.\n\n'
                                              'For example, with 1 second, the model keeps about 37% of the previous heat after 1 second without burning. '
                                              'This does not insert a pause. The default is an example value, so compare it with real burn tests.',
                        'heat_min_power': 'Sets the lowest laser S value that heat adaptation is allowed to use. Choose the lowest power that still reliably clears your coating in a test burn.\n\n'
                                          'A lower limit lets adaptation reduce power further, but may leave coating behind if set too low. '
                                          'This value is required when adaptation is on and cannot exceed either the horizontal or vertical power.',
                        'heat_min_travel_feed': 'Sets how slowly heat adaptation may move between burn lines with the laser off, in millimeters per minute.\n\n'
                                               'A lower limit allows longer cooling moves and can increase processing time. For example, 60 mm/min is 1 mm per second. '
                                               'This is a lower speed limit, not a fixed speed. It does not change burning speed or travel between separate pads.',
                    }
                    field.setToolTip(tips[key] + '\n\nThese are rough heat estimates, not measured temperatures. '
                                     'The model treats each opening as starting cool and does not model heat from nearby pads or connected copper. '
                                     'Actual machine motion and material behavior can differ. Use real burn tests to tune the settings.')
                if not field.toolTip():
                    description = SETTING_DESCRIPTIONS[key]
                    if section == 'calibration' and key in ('origin_x', 'origin_y'):
                        axis = key[-1].upper()
                        description = (f'Sets the {axis} position of the calibration pattern lower-left corner, in millimeters.\n\n'
                                       f'Increasing this by 1 mm moves the whole test pattern 1 mm toward larger {axis} coordinates. '
                                       'It changes the placement without changing the size or spacing of the samples.')
                    if section == 'calibration' and key == 'hatch_angle':
                        description = ('Sets the direction of the lines filling each calibration square. '
                                       'Use 0 degrees to burn toward the right, 90 upward, 180 toward the left, or 270 downward. '
                                       'Other angles, such as 45 degrees, make diagonal lines.\n\n'
                                       'With Alternate burn direction on, every second line burns in the opposite direction. '
                                       'Line overlap uses the laser spot width for the selected angle. '
                                       'The separate horizontal and vertical test lines stay unchanged.')
                    field.setToolTip(description)
                title = LABELS.get(key, key.replace('_', ' ').title())
                # Qt rich-text tables constrain the text width and wrap long
                # descriptions; plain-text tooltips grow almost screen-wide.
                paragraphs = ''.join(f'<p>{escape(part)}</p>'
                                     for part in field.toolTip().split('\n\n'))
                field.setToolTip(f'<qt><table width="320" cellspacing="0" cellpadding="0">'
                                 f'<tr><td><b>{escape(title)}</b>{paragraphs}</td></tr></table></qt>')
                label = QLabel(title)
                label.setToolTip(field.toolTip())
                # Qt's -1 duration is an automatic timeout, not unlimited.
                # Use its maximum timer duration so normal hover never expires;
                # Qt still dismisses the tooltip when the pointer leaves.
                field.setToolTipDuration(2_147_483_647)
                label.setToolTipDuration(2_147_483_647)
                label.setBuddy(field)
                form.addRow(label, field)
            self.settings_panels[section] = content
            settings_layout.addWidget(content)
        self.settings_panels['machine'].hide()
        self.machine_toggle.toggled.connect(self.settings_panels['machine'].setVisible)
        self.machine_toggle.toggled.connect(lambda expanded: self.machine_toggle.setArrowType(
            Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow))
        settings_layout.addStretch()
        settings_scroll.setWidget(settings_content)
        left_layout.addWidget(settings_scroll, 1)
        actions_layout = QVBoxLayout()
        actions_layout.setContentsMargins(9, 0, 0, 0)
        left_layout.addLayout(actions_layout)
        self.preview_button = QPushButton('Preview copper')
        self.preview_button.clicked.connect(lambda: self.start_generation('preview'))
        self.generate_button = QPushButton('Generate isolation')
        self.generate_button.clicked.connect(lambda: self.start_generation(self.operation()))
        self.generate_button.setObjectName('generate')
        actions_layout.addWidget(self.preview_button)
        actions_layout.addWidget(self.generate_button)
        self.cancel_button = QPushButton('Cancel operation')
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self.cancel_operation)
        actions_layout.addWidget(self.cancel_button)
        self.footprint_button = QPushButton('Calculate burn footprint')
        self.footprint_button.setEnabled(False)
        self.footprint_button.clicked.connect(self.calculate_footprint)
        actions_layout.addWidget(self.footprint_button)
        self.heat_button = QPushButton('Heating estimates…')
        self.heat_button.setEnabled(False)
        self.heat_button.clicked.connect(self.show_heating_estimates)
        actions_layout.addWidget(self.heat_button)
        self.export_button = QPushButton('Export G-code…')
        self.export_button.setEnabled(False)
        self.export_button.clicked.connect(lambda: self.export_result(False))
        self.diagnostics_button = QPushButton('Save diagnostic preview…')
        self.diagnostics_button.setEnabled(False)
        self.diagnostics_button.clicked.connect(lambda: self.export_result(True))
        actions_layout.addWidget(self.export_button)
        actions_layout.addWidget(self.diagnostics_button)
        split.addWidget(left)
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(2, 0, 2, 9)
        view_toolbar = QHBoxLayout()
        fit = QPushButton('Fit')
        fit.setFixedSize(44, 26)
        fit.setStyleSheet('QPushButton { padding: 3px 8px; }')
        fit.clicked.connect(lambda: self.view.fit())
        view_toolbar.addWidget(fit)
        view_toolbar.addStretch()
        right_layout.addLayout(view_toolbar)
        layers_panel = QWidget()
        layers_panel.setMinimumWidth(220)
        layers_layout = QVBoxLayout(layers_panel)
        layers_layout.setContentsMargins(2, 0, 9, 9)
        layers_heading = QLabel('Layers')
        layers_heading.setStyleSheet('font-weight: bold; color: #115e59; padding: 6px 8px;')
        layers_layout.addWidget(layers_heading)
        layers_scroll = QScrollArea()
        layers_scroll.setWidgetResizable(True)
        layers_content = LayerStack()
        self.layer_stack = layers_content
        layer_list = layers_content.list_layout
        self.layer_list = layer_list
        layer_list.setContentsMargins(4, 4, 4, 4)
        layer_list.setSpacing(2)
        order_numbers = QCheckBox('Show order numbers')
        order_numbers.setToolTip('Show sample numbers in the calibration preview. This does not change the laser paths.')
        order_numbers.setChecked(True)
        order_numbers.toggled.connect(lambda checked: self.toggle_layer('Order numbers', checked))
        self.settings_panels['calibration'].layout().addRow(order_numbers)
        self.checks = {'Order numbers': order_numbers}
        self.source_checks = {}
        self.source_rows = []
        self.layer_rows = {}
        for name, color in reversed(COLORS.items()):
            check = QCheckBox('Artwork' if name == 'Copper' else name)
            checked_icon = (Path(__file__).parent / 'assets/checkbox-checked.svg').as_posix()
            check.setStyleSheet(f'''
                QCheckBox {{ color: #334155; spacing: 6px; }}
                QCheckBox::indicator {{ width: 16px; height: 16px;
                    background: white; border: 1px solid #64748b; border-radius: 2px; }}
                QCheckBox::indicator:checked {{ image: url("{checked_icon}"); }}
                QCheckBox::indicator:hover {{ border-color: #1f2937; }}
            ''')
            check.setChecked(name != 'Travel' and not name.startswith('Heat:'))
            check.toggled.connect(lambda checked, layer=name: self.toggle_layer(layer, checked))
            self.checks[name] = check
            layer_control = QWidget()
            self.layer_rows[name] = layer_control
            layer_layout = QHBoxLayout(layer_control)
            layer_layout.setContentsMargins(6, 7, 6, 7)
            layer_layout.setSpacing(8)
            layer_control.setStyleSheet('background: #ffffff; border-radius: 3px;')
            swatch = QLabel()
            swatch.setFixedSize(12, 12)
            swatch.setStyleSheet(f'background: {color}; border-radius: 2px;')
            swatch.setToolTip(f'{name} preview color')
            layer_layout.addWidget(swatch)
            layer_layout.addWidget(check)
            self.layer_stack.add_row(name, layer_control)
            if name == 'Exposure':
                for widget in (layer_control, check, swatch):
                    widget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
                    widget.customContextMenuRequested.connect(
                        lambda point, target=widget: self.show_exposure_menu(target, point))
        layers_scroll.setWidget(layers_content)
        layers_layout.addWidget(layers_scroll, 1)
        self.view = BoardView()
        try:
            width = int(self.preferences.value('appearance/exposure_line_width', 2))
            self.view.set_exposure_line_width(width)
        except (ValueError, TypeError, OverflowError):
            pass  # Invalid stored preferences retain the 2 px default.
        self.layer_stack.order_changed.connect(self.sync_layer_order)
        self.sync_layer_order()
        right_layout.addWidget(self.view, 1)
        messages_header = QHBoxLayout()
        messages_header.addWidget(QLabel('Messages'))
        messages_header.addStretch()
        self.clear_messages_button = QPushButton('Clear')
        self.clear_messages_button.setToolTip('Clear current messages')
        self.clear_messages_button.clicked.connect(self.clear_messages)
        messages_header.addWidget(self.clear_messages_button)
        right_layout.addLayout(messages_header)
        self.progress_item = None
        self.issues = QListWidget()
        self.issues.setAccessibleName('Messages')
        self.issues.setWordWrap(True)
        self.issues.setMaximumHeight(150)
        self.issues.currentItemChanged.connect(self.focus_issue)
        right_layout.addWidget(self.issues)
        split.addWidget(right)
        split.addWidget(layers_panel)
        # Keep both sidebar widths stable; the preview absorbs window resizing.
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setStretchFactor(2, 0)
        split.setSizes([360, 640, 280])
        self.progress_timer = QTimer(self)
        self.progress_timer.setInterval(100)
        self.progress_timer.timeout.connect(self.refresh_progress)
        self.add_message('Ready. Initial machine position is unknown; no machine connection.')
        # Repository defaults are convenient; installed apps also have defaults.
        example = Path(__file__).resolve().parents[1] / 'examples/isolation.json'
        if example.exists():
            try:
                self.apply_config(json.loads(example.read_text(encoding='utf-8')))
            except (ValueError, TypeError):
                pass
        self.fields['isolation', 'overlap_percent'].setText('50')
        self.mode_changed()
        for axis in ('origin_x', 'origin_y'):
            for section, other in (('isolation', 'mask'), ('mask', 'isolation')):
                self.fields[section, axis].textChanged.connect(self.fields[other, axis].setText)
        self.add_message('Open a Gerber to begin. Calibration does not require a Gerber.')

    def show_preferences(self):
        dialog = QDialog(self)
        dialog.setWindowTitle('Preferences')
        dialog.setMinimumWidth(360)
        layout = QVBoxLayout(dialog)
        heading = QLabel('Customization')
        layout.addWidget(heading)
        form = QFormLayout()
        width = QSpinBox(dialog)
        width.setObjectName('exposureLineWidth')
        width.setRange(1, 50)
        width.setSuffix(' px')
        width.setValue(self.view.exposure_line_width)
        form.addRow('Exposure line width:', width)
        layout.addLayout(form)
        note = QLabel('Changes apply to all exposure colors. Default: 2 px.')
        note.setWordWrap(True)
        layout.addWidget(note)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                  QDialogButtonBox.StandardButton.Cancel |
                                  QDialogButtonBox.StandardButton.Apply |
                                  QDialogButtonBox.StandardButton.RestoreDefaults)
        layout.addWidget(buttons)

        def apply():
            self.view.set_exposure_line_width(width.value())
            self.preferences.setValue('appearance/exposure_line_width', width.value())
            self.preferences.sync()

        def accept():
            apply()
            dialog.accept()

        buttons.accepted.connect(accept)
        buttons.rejected.connect(dialog.reject)
        buttons.button(QDialogButtonBox.StandardButton.Apply).clicked.connect(apply)
        buttons.button(QDialogButtonBox.StandardButton.RestoreDefaults).clicked.connect(lambda: width.setValue(2))
        dialog.exec()
        dialog.deleteLater()

    def settings_edited(self, *_):
        if self.busy and getattr(self, 'keep_running_settings', False):
            if not self.edited_during_calculation:
                self.add_message('Settings edited during calculation. This result will use the original settings; '
                                 'generate again to apply your edits.', 'warning')
            self.edited_during_calculation = True
            return
        self.invalidate()

    def invalidate(self, *_, settings_changed=True):
        had_result = self.result is not None
        self.revision += 1
        self.result = None
        if getattr(self, 'heat_dialog', None) is not None:
            self.heat_dialog.close()
        if hasattr(self, 'export_button'):
            self.export_button.setEnabled(False)
            self.diagnostics_button.setEnabled(False)
            if had_result and settings_changed:
                self.add_message('Settings changed — displayed geometry is stale. Regenerate before export.', 'warning')
            self.refresh_footprint_controls()

    def refresh_footprint_controls(self):
        if not hasattr(self, 'footprint_button'):
            return
        isolation = self.operation() != 'calibration'
        snapshot = self.result.get('clearing_snapshot') if self.result else None
        if hasattr(self, 'heat_button'):
            self.heat_button.setVisible(self.operation() in ('clearing', 'inverted', 'mask'))
            self.heat_button.setEnabled(bool(not self.busy and snapshot and snapshot.job.heat_reports))
        self.footprint_button.setVisible(isolation)
        self.footprint_button.setEnabled(bool(isolation and not self.busy and self.result
                                              and self.result.get('footprint_factory')))
        if hasattr(self, 'checks') and 'Burn footprint' in self.checks:
            label = 'Burn footprint'
            if isolation and not (self.result and self.result.get('footprint_ready')):
                label += ' (stale)' if self.result is None and 'Burn footprint' in self.view.layers else ' (not calculated)'
            self.checks['Burn footprint'].setText(label)

    def show_heating_estimates(self):
        snapshot = self.result.get('clearing_snapshot') if self.result else None
        if self.busy or not snapshot or not snapshot.job.heat_reports:
            return
        from .thermal import ASSUMPTIONS
        if getattr(self, 'heat_dialog', None) is not None:
            self.heat_dialog.close()
        dialog = QDialog(self)
        self.heat_dialog = dialog
        dialog.setWindowTitle('Opening heating estimates — generated snapshot')
        layout = QVBoxLayout(dialog)
        note = QLabel(ASSUMPTIONS)
        note.setWordWrap(True)
        layout.addWidget(note)
        reports = snapshot.job.heat_reports
        target = reports[0].target
        legend = QLabel('Colors compare peak heating with ' +
                        ('the target' if target is not None else 'the highest estimate in this job') +
                        ': blue <50%, amber 50–80%, red ≥80%. Colors do not mean safe/unsafe. '
                        'Select a row to zoom to its opening. Times exclude external rapid travel.')
        legend.setWordWrap(True)
        layout.addWidget(legend)
        headers = ['Opening', 'Area (mm²)', 'Peak before', 'Peak after', 'Target', 'Power scale',
                   'Power S (min–max)', 'Laser-off mm/min', 'Burn seconds', 'Cooling seconds', 'Status']
        table = QTableWidget(len(reports), len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        for row, report in enumerate(reports):
            status = 'No target' if report.target_met is None else 'Within target' if report.target_met else 'Above target'
            if report.adapted:
                status += ' (adapted)'
            values = [str(report.opening_index+1), f'{report.area:.4f}', f'{report.peak_before:.6g}',
                      f'{report.peak_after:.6g}', '—' if report.target is None else f'{report.target:.6g}',
                      f'{report.power_scale:.1%}', f'{report.power_min:.4f}–{report.power_max:.4f}',
                      f'{report.travel_feed:.4f}', f'{report.burn_seconds:.3f}',
                      f'{report.cooling_seconds:.3f}', status]
            for column, value in enumerate(values):
                table.setItem(row, column, QTableWidgetItem(value))
        table.currentCellChanged.connect(lambda row, *_: self.view.focus_bounds(reports[row].bounds) if row >= 0 else None)
        table.resizeColumnsToContents()
        layout.addWidget(table)
        for name, check in self.checks.items():
            if name.startswith('Heat:'):
                check.setChecked(True)
        dialog.resize(1100, 480)
        dialog.show()

    def calculate_footprint(self):
        if self.busy or not self.result or not self.result.get('footprint_factory'):
            return
        snapshot = self.result
        self.submit(lambda on_paths, on_progress: snapshot['footprint_factory'](on_progress),
                    'Calculating burn footprint…', progressive=True, determinate=True, cancellable=True,
                    keep_running_settings=True)

    def mode_changed(self, *_):
        calibration = self.mode.currentText() == 'Calibration'
        for section in ('isolation', 'mask', 'calibration'):
            self.settings_panels[section].setVisible(section == self.settings_section())
        self.operation_heading.setText(self.mode.currentText() + ' settings')
        self.refresh_source_selector()
        self.source_selector.setVisible(not calibration)
        self.source_label.setVisible(not calibration)
        self.boundary_selector.setVisible(not calibration)
        self.boundary_label.setVisible(not calibration)
        has_profile = self.boundary_index >= 0
        self.profile_note.setVisible(not calibration and has_profile)
        for key in ('board_x', 'board_y', 'board_width', 'board_height'):
            self.fields['isolation', key].setEnabled(not has_profile)
        self.source.setEnabled(not calibration)
        self.preview_button.setVisible(not calibration)
        self.preview_button.setEnabled(not calibration and not self.busy)
        self.preview_button.setText('Preview layers' if self.sources else 'Preview copper')
        self.generate_button.setText('Generate ' + self.mode.currentText().lower())
        self.invalidate(settings_changed=False)

    def operation(self):
        return {'Area clearing': 'clearing', 'Inverted clearing': 'inverted'}.get(
            self.mode.currentText(), self.mode.currentText().lower())

    def settings_section(self):
        return 'mask' if self.operation() in ('clearing', 'inverted') else self.operation()

    def select_boundary(self, index):
        if self.boundary_index != index-1:
            self.invalidate()
        self.boundary_index = index-1
        self.mode_changed()

    def select_source(self, index):
        if index >= 0 and self.sources:
            # One shared machining source, including switches through Calibration.
            self.selected_sources = dict.fromkeys(('isolation', 'clearing', 'inverted', 'calibration'), index)
            self.invalidate()

    def refresh_source_selector(self):
        self.source_selector.blockSignals(True)
        self.source_selector.clear()
        for source in self.sources:
            self.source_selector.addItem(f'{source.name} ({source.role})')
        self.source_selector.setCurrentIndex(self.selected_sources.get(self.operation(), 0))
        self.source_selector.blockSignals(False)
        self.boundary_selector.blockSignals(True)
        self.boundary_selector.clear()
        self.boundary_selector.addItem('None')
        self.boundary_selector.addItems([source.name for source in self.sources])
        self.boundary_selector.setCurrentIndex(self.boundary_index + 1)
        self.boundary_selector.blockSignals(False)

    def install_sources(self, sources, anchor=None):
        previous_order = self.layer_stack.order()
        visibility = {(source.name, source.artwork.source_hash):
                      self.source_checks[f'Source {index+1}: {source.name}'].isChecked()
                      for index, source in enumerate(self.sources)}
        for key, check in self.source_checks.items():
            self.checks.pop(key, None)
            self.layer_stack.remove_row(key)
        self.source_checks = {}
        self.source_rows = []
        self.sources = sources
        self.source_anchor = anchor
        if sources and anchor is None:
            self.source_anchor = (min(s.artwork.source_bounds[0] for s in sources),
                                  min(s.artwork.source_bounds[1] for s in sources))
        for index, source in enumerate(sources):
            key = f'Source {index+1}: {source.name}'
            check = QCheckBox(f'{source.name} ({source.role})')
            check.setChecked(visibility.get((source.name, source.artwork.source_hash), True))
            checked_icon = (Path(__file__).parent / 'assets/checkbox-checked.svg').as_posix()
            check.setStyleSheet(f'''QCheckBox {{ color: #334155; spacing: 6px; background: white; }}
                QCheckBox::indicator {{ width: 16px; height: 16px; background: white;
                    border: 1px solid #64748b; }}
                QCheckBox::indicator:checked {{ image: url("{checked_icon}"); }}''')
            check.toggled.connect(lambda visible, name=key: self.toggle_layer(name, visible))
            self.source_checks[key] = self.checks[key] = check
            row = QWidget()
            row.setStyleSheet('background: white;')
            row.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            row.customContextMenuRequested.connect(
                lambda point, widget=row, source_index=index: self.show_source_menu(widget, point, source_index))
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(6, 7, 6, 7)
            row_layout.setSpacing(8)
            swatch = QLabel()
            swatch.setFixedSize(12, 12)
            swatch.setStyleSheet(f'background: {source.color};')
            row_layout.addWidget(swatch)
            row_layout.addWidget(check)
            self.source_rows.append(row)
            self.layer_stack.add_row(key, row)
        for key in ('Copper', 'Outlines'):
            self.layer_rows[key].setVisible(not sources)
        new_sources = [key for key in reversed(self.source_checks) if key not in previous_order]
        self.layer_stack.set_order(previous_order + new_sources)
        self.refresh_source_selector()
        self.mode_changed()

    def show_source_menu(self, row, point, index):
        menu = QMenu(self)
        delete = menu.addAction('Delete')
        delete.setEnabled(not self.busy)
        delete.triggered.connect(lambda: self.delete_source(index))
        menu.exec(row.mapToGlobal(point))
        menu.deleteLater()

    def delete_source(self, index):
        if self.busy or not 0 <= index < len(self.sources):
            return
        removed = self.sources[index]
        remaining = [source for i, source in enumerate(self.sources) if i != index]
        keys = {f'Source {old+1}: {source.name}': f'Source {new+1}: {source.name}'
                for new, (old, source) in enumerate((i, s) for i, s in enumerate(self.sources) if i != index)}
        order = [keys.get(key, key) for key in self.layer_stack.order()
                 if key != f'Source {index+1}: {removed.name}']
        displayed = self.view.last_display[0] if self.view.last_display else {}
        preview = {'layers': {new: displayed.get('layers', {})[old] for old, new in keys.items()
                              if old in displayed.get('layers', {})},
                   'layer_colors': {keys[old]: color for old, color in displayed.get('layer_colors', {}).items()
                                    if old in keys},
                   'layer_fills': {keys[old]: fill for old, fill in displayed.get('layer_fills', {}).items()
                                   if old in keys}}
        for operation, selected in self.selected_sources.items():
            if selected == index:
                self.selected_sources[operation] = 0
            elif selected > index:
                self.selected_sources[operation] = selected-1
        if self.boundary_index == index:
            self.boundary_index = -1
        elif self.boundary_index > index:
            self.boundary_index -= 1
        self.install_sources(remaining, self.source_anchor if remaining else None)
        self.layer_stack.set_order(order)
        if not remaining:
            self.source.clear()
        self.view.display(preview, {name: check.isChecked() for name, check in self.checks.items()}, fit=False)
        self.add_message(f'{removed.name} removed. ' +
                             ('Generate again before export.' if remaining else 'Add Gerbers to begin.'))
        self.add_message('Layer removed from the project; source file unchanged.')

    def config(self, operation=None):
        operation = operation or self.operation()
        inverted = operation == 'inverted'
        if operation in ('clearing', 'inverted'):
            operation = 'mask'
        config = {}
        for section in ('machine', operation):
            values = {}
            for key, default in DEFAULTS[section].items():
                if key in ('power', 'feed') and section in ('isolation', 'mask'):
                    continue
                if key == 'interpretation':
                    values[key] = 'Mask material' if inverted else 'Openings'
                    continue
                field = self.fields[section, key]
                if isinstance(field, QCheckBox):
                    values[key] = field.isChecked()
                    continue
                text = field.currentText() if isinstance(field, QComboBox) else field.text().strip()
                try:
                    if default is None and not text:
                        value = None
                    elif isinstance(default, str):
                        value = text
                    elif isinstance(default, list):
                        value = [float(v.strip()) for v in text.split(',')]
                    elif key in ('contour_count', 'passes'):
                        value = int(text)
                    else:
                        value = float(text)
                except ValueError:
                    raise ValueError(f'{LABELS.get(key, key)}: enter a valid number' +
                                     (' (whole number required)' if key in ('contour_count', 'passes') else '')) from None
                values[key] = value
            if section in ('isolation', 'mask'):
                # Retain the legacy schema field for older readers. Both axis
                # values are explicit, so generation never needs this fallback.
                values['power'] = values['power_y']
                values['feed'] = values['feed_y']
            if section == 'calibration':
                values['speeds'] = values['speeds_y']
                values['powers'] = values['powers_y']
            config[section] = values
        self.validate_config(config)
        return config

    @staticmethod
    def validate_config(config):
        if isinstance(config, dict) and set(config) == {'machine', 'mask'}:
            try:
                Machine(**config['machine'])
                MaskSettings(**config['mask'])
            except TypeError as error:
                raise ValueError(f'invalid configuration fields: {error}') from error
        elif 'isolation' in config:
            parse_isolation_config(config)
        elif isinstance(config, dict) and set(config) == {'machine', 'calibration'}:
            try:
                Machine(**config['machine'])
                Calibration(**config['calibration'])
            except TypeError as error:
                raise ValueError(f'invalid configuration fields: {error}') from error
        else:
            raise ValueError('Expected machine and isolation, mask, or calibration settings')

    def apply_config(self, config):
        self.validate_config(config)  # Do not partially apply invalid files.
        mode = ('Isolation' if 'isolation' in config else
                'Inverted clearing' if 'mask' in config and config['mask'].get('interpretation') == 'Mask material' else
                'Area clearing' if 'mask' in config else 'Calibration')
        self.mode.setCurrentText(mode)
        for section, values in config.items():
            # Include dataclass defaults for optional fields omitted in JSON.
            merged = {**DEFAULTS[section], **values}
            if section == 'calibration':
                for name in ('speeds', 'powers'):
                    for axis in ('x', 'y'):
                        key = f'{name}_{axis}'
                        merged[key] = values[key] if values.get(key) is not None else merged[name]
            if section in ('isolation', 'mask'):
                for axis in ('power_x', 'power_y', 'feed_x', 'feed_y'):
                    merged[axis] = values.get(axis) if values.get(axis) is not None else merged[axis.rsplit('_', 1)[0]]
            for key, value in merged.items():
                if key == 'interpretation' or (key in ('power', 'feed') and section in ('isolation', 'mask')):
                    continue
                field = self.fields[section, key]
                if isinstance(field, QCheckBox):
                    field.setChecked(value)
                elif isinstance(field, QComboBox):
                    field.setCurrentText(value)
                else:
                    field.setText('' if value is None else ', '.join(map(str, value)) if isinstance(value, list) else str(value))

    def open_gerber(self):
        if self.busy:
            return
        names, _ = QFileDialog.getOpenFileNames(self, 'Add Gerber layers', '',
                'Gerber (*.gbr *.ger *.gerber *.gtl *.gbl *.gts *.gbs *.gto *.gbo *.gtp *.gbp *.gko *.gm* *.g[0-9]*);;All files (*)')
        if names:
            self.submit(lambda: {'imported_sources': [SourceLayer.read(name) for name in names]}, 'Reading Gerber layers…')

    def load_settings(self):
        name, _ = QFileDialog.getOpenFileName(self, 'Load settings', '', 'JSON (*.json)')
        if name:
            try:
                self.apply_config(json.loads(Path(name).read_text(encoding='utf-8')))
            except (ValueError, OSError) as error:
                self.show_error(str(error))

    def save_settings(self):
        try:
            config = self.config()
            name, _ = QFileDialog.getSaveFileName(self, 'Save settings', 'settings.json', 'JSON (*.json)')
            if name:
                Path(name).write_text(json.dumps(config, indent=2) + '\n', encoding='utf-8')
        except (ValueError, OSError) as error:
            self.show_error(str(error))

    def save_project(self):
        if self.busy:
            return
        try:
            from .project import save_project
            result = self.result
            config = result['project_config'] if result and 'project_config' in result else self.config()
            source_name = self.source.text().strip()
            source_bytes = (result['project_source'] if result and 'project_source' in result else
                            Path(source_name).read_bytes() if source_name and self.mode.currentText() == 'Isolation'
                            else b'')
            workspace = None
            if self.sources:
                selected = self.selected_sources.get(self.operation(), 0)
                source_name = self.sources[selected].name
                source_bytes = self.sources[selected].data
                saved_settings = {}
                for op in ('isolation', 'mask', 'calibration'):
                    try:
                        saved_settings[op] = config[op] if op in config else self.config(op)[op]
                    except ValueError:
                        saved_settings[op] = dict(DEFAULTS[op])
                workspace = dict(sources=tuple(self.sources), anchor=self.source_anchor, boundary_index=self.boundary_index,
                                 selected=dict(self.selected_sources),
                                 settings=saved_settings)
            transform = self.view.transform()
            center = self.view.mapToScene(self.view.viewport().rect().center())
            view = dict(transform=[transform.m11(), transform.m12(), transform.m21(), transform.m22(),
                                   transform.dx(), transform.dy()], center=[center.x(), center.y()],
                        visible={name: check.isChecked() for name, check in self.checks.items()},
                        layer_order=self.layer_stack.order(), exposure_color_mode=self.view.exposure_color_mode)
            name, _ = QFileDialog.getSaveFileName(self, 'Save Project',
                                                 (Path(source_name).stem or 'project')+'.tracecam',
                                                 'TraceCAM project (*.tracecam)')
            if name:
                self.submit(lambda: save_project(name, config, source_name, source_bytes, result, view, workspace),
                            'Saving project…')
        except (ValueError, OSError) as error:
            self.show_error(str(error))

    def open_project(self):
        if self.busy:
            return
        from .project import load_project
        name, _ = QFileDialog.getOpenFileName(self, 'Open Project', '', 'TraceCAM project (*.tracecam)')
        if name:
            gpu = self.view.gpu_enabled
            self.submit(lambda: load_project(name, gpu=gpu), 'Opening saved project…')

    def new_workspace(self):
        if self.busy:
            return
        for operation in ('isolation', 'mask', 'calibration'):
            self.apply_config({'machine': dict(DEFAULTS['machine']), operation: {**DEFAULTS[operation], 'overlap_percent': 50}})
        self.selected_sources = dict.fromkeys(('isolation', 'clearing', 'inverted', 'calibration'), 0)
        self.restore_project(dict(config={'machine': dict(DEFAULTS['machine']), 'isolation': {**DEFAULTS['isolation'], 'overlap_percent': 50}},
            source_name='', source_bytes=b'', workspace=None, result=None,
            view=dict(transform=[1, 0, 0, 1, 0, 0], center=[0, 0],
                      visible={name: name != 'Travel' and not name.startswith('Heat:') for name in COLORS})))
        self.add_message('New workspace.')

    def restore_last_session(self):
        if self.session_file is None:
            return
        from .session import restore_session
        try:
            restore_session(self, self.session_file)
        except Exception as error:
            self.add_message(f'Could not restore previous session: {error}', 'warning')

    def restore_project(self, project):
        # All parsing and validation finished successfully before changing the UI.
        directory = tempfile.TemporaryDirectory(prefix='tracecam-project-')
        source = Path(directory.name) / (Path(project['source_name']).name or 'artwork.gbr')
        try:
            source.write_bytes(project['source_bytes'])
        except Exception:
            directory.cleanup()
            raise
        workspace = project.get('workspace')
        if workspace:
            for operation, values in workspace['settings'].items():
                self.apply_config({'machine': project['config']['machine'], operation: values})
            self.selected_sources = dict(workspace['selected'])
            if 'mask' in self.selected_sources:
                legacy = self.selected_sources.pop('mask')
                self.selected_sources.setdefault('clearing', legacy)
                self.selected_sources.setdefault('inverted', legacy)
            config = project['config']
            active = ('isolation' if 'isolation' in config else 'calibration' if 'calibration' in config else
                      'inverted' if config['mask'].get('interpretation') == 'Mask material' else 'clearing')
            selected = self.selected_sources.get(active, self.selected_sources.get('isolation', 0))
            self.selected_sources = dict.fromkeys(('isolation', 'clearing', 'inverted', 'calibration'), selected)
            self.boundary_index = workspace.get('boundary_index', -1)
            self.install_sources(workspace['sources'], workspace['anchor'])
        else:
            self.boundary_index = -1
            self.install_sources([])
        self.apply_config(project['config'])
        self.source.setText(str(source) if project['source_bytes'] else '')
        previous_directory = self.project_directory
        self.project_directory = directory
        if previous_directory is not None:
            previous_directory.cleanup()
        self.isolation_cache = IsolationCache()
        result = project['result']
        if result and (snapshot := result.get('isolation_snapshot')):
            settings = snapshot.settings
            self.isolation_cache.key = (sha256(project['source_bytes']).digest(),
                asdict(snapshot.plan.job.machine),
                {k: v for k, v in asdict(settings).items() if k not in ('feed', 'power', 'passes', 'power_x', 'power_y', 'feed_x', 'feed_y')})
            self.isolation_cache.value = snapshot.copper, snapshot.plan
            snapshot.cache = self.isolation_cache
        for name, visible in project['view']['visible'].items():
            if name in self.checks:
                self.checks[name].setChecked(visible)
        self.layer_stack.set_order(project['view'].get('layer_order',
            list(reversed(COLORS)) + list(reversed(self.source_checks))))
        self.paths_revision = None
        empty = dict(layers={}, artifacts={}, issues=[], regions=[], ready=False,
                     summary='Project settings restored. Generate a job to calculate paths.')
        self.view.exposure_color_mode = project['view'].get('exposure_color_mode', 'default')
        self.completed(self.revision, result if result is not None else empty, '')
        if result is None:
            self.result = None
        self.view.setTransform(QTransform(*project['view']['transform']))
        self.view.expand_pan_area()
        self.view.centerOn(QPointF(*project['view']['center']))
        self.add_message('Project opened; saved paths restored.' if result else 'Project opened.')

    def start_generation(self, operation):
        if self.busy:
            return
        self.invalidate()
        try:
            config = self.config()
            source = self.source.text().strip()
            if operation != 'calibration' and not self.sources and not Path(source).is_file():
                raise ValueError('Select an existing Gerber file first.')
            if operation in ('clearing', 'inverted') and not self.sources:
                raise ValueError('Add a Gerber artwork layer first.')
        except ValueError as error:
            self.show_error(str(error))
            return
        use_gpu = self.view.gpu_enabled
        self.paths_revision = None
        if self.sources and operation != 'calibration':
            sources, anchor = tuple(self.sources), self.source_anchor
            selected = self.selected_sources.get(self.operation(), 0)
            boundary_index = self.boundary_index
            self.submit(lambda on_paths, on_progress: prepare_workspace(
                sources, anchor, selected, config, operation, gpu=use_gpu, on_progress=on_progress,
                boundary_index=boundary_index),
                'Generating…', progressive=True, determinate=operation in ('isolation', 'clearing', 'inverted'), cancellable=True,
                keep_running_settings=True)
            return
        self.submit(lambda on_paths, on_progress: prepare(source, config, operation, gpu=use_gpu, on_paths=on_paths,
                                            cache=self.isolation_cache, defer_exports=True, on_progress=on_progress,
                                            defer_footprint=True),
                    'Generating…', progressive=True, determinate=operation == 'isolation', cancellable=True,
                    keep_running_settings=True)

    def submit(self, function, message, progressive=False, determinate=False, cancellable=False,
               keep_running_settings=False):
        self.busy = True
        self.keep_running_settings = keep_running_settings
        self.edited_during_calculation = False
        self.cancel_pending = False
        self.cancel_button.setText('Cancel operation')
        self.cancel_button.setEnabled(cancellable)
        self.refresh_footprint_controls()
        self.generate_button.setEnabled(False)
        self.preview_button.setEnabled(False)
        self.export_button.setEnabled(False)
        self.diagnostics_button.setEnabled(False)
        self.operation_started = perf_counter()
        self.progress_item = None
        self.progress_stage = message
        self.progress_determinate = determinate
        self.progress_value = 0
        self.refresh_progress()
        self.progress_timer.start()
        self.worker = Worker(self.revision, function, progressive=progressive)
        self.worker.signals.paths_ready.connect(self.paths_ready)
        self.worker.signals.progress.connect(self.update_progress)
        self.worker.signals.finished.connect(self.completed)
        self.pool.start(self.worker)

    def cancel_operation(self):
        if not self.busy or not self.cancel_button.isEnabled():
            return
        self.cancel_pending = True
        self.worker.cancel()
        self.cancel_button.setEnabled(False)
        self.cancel_button.setText('Cancelling…')
        self.progress_stage = 'Cancelling — waiting for the current geometry step to stop'
        self.refresh_progress()

    def refresh_progress(self):
        if not self.busy:
            return
        elapsed = perf_counter() - self.operation_started
        progress = f'{self.progress_value}% • ' if self.progress_determinate else ''
        message = f'{progress}{self.progress_stage} • {elapsed:.1f} s'
        if self.progress_item is None:
            self.progress_item = self.add_message(message)
        else:
            self.progress_item.setText(f'Info: {message}')

    @Slot(int, int, str)
    def update_progress(self, revision, value, stage):
        if self.closing or revision != self.revision or not self.busy or getattr(self, 'cancel_pending', False):
            return
        self.progress_value = max(0, min(100, value))
        self.progress_stage = stage
        self.refresh_progress()

    @staticmethod
    def result_summary(result):
        text = result['summary']
        if result.get('travel_summary'):
            text += ' • ' + result['travel_summary']
        if 'generation_seconds' in result:
            text += f" • Paths calculated in {result['generation_seconds']:.1f} s"
        if 'preview_seconds' in result:
            label = ('Path preview ready' if result.get('footprint_ready') is False or 'footprint_seconds' in result
                     else 'Full preview ready')
            text += f" • {label} in {result['preview_seconds']:.1f} s"
        if result.get('footprint_ready') is False:
            text += ' • Burn footprint not calculated'
        if 'footprint_seconds' in result:
            text += f" • Burn footprint prepared in {result['footprint_seconds']:.1f} s"
        return text

    @Slot(int, object)
    def paths_ready(self, revision, result):
        if self.closing or revision != self.revision or getattr(self, 'cancel_pending', False):
            return
        self.paths_revision = revision
        self.view.display(result, {name: check.isChecked() for name, check in self.checks.items()})
        blocked = bool(result.get('blocking_issues', result['issues']))
        self.add_message(self.result_summary(result) + ' • Preparing orange burn area…' +
                         (' • G-code blocked' if blocked else ''), 'error' if blocked else 'info')
        for message in result.get('import_warnings', []):
            self.add_message(f'Import note: {message}', 'warning')
        for message in result['issues']:
            self.add_message(message, 'error' if message in result.get('blocking_issues', result['issues']) else 'warning')
        self.progress_stage = 'Isolation paths ready. Preparing orange burn area…'
        self.refresh_progress()

    @Slot(int, object, str)
    def completed(self, revision, result, error):
        edited = getattr(self, 'edited_during_calculation', False)
        self.keep_running_settings = False
        self.edited_during_calculation = False
        cancelled = getattr(self, 'cancel_pending', False) or (isinstance(result, dict) and result.get('cancelled'))
        self.cancel_pending = False
        self.cancel_button.setEnabled(False)
        self.cancel_button.setText('Cancel operation')
        self.busy = False
        self.progress_timer.stop()
        self.progress_item = None
        self.generate_button.setEnabled(True)
        self.preview_button.setEnabled(self.operation() != 'calibration')
        if self.closing:
            self.closing = False
            QTimer.singleShot(0, self.close)
        if cancelled:
            self.revision += 1  # Reject any queued preview/progress from this job.
            self.result = None
            if getattr(self, 'heat_dialog', None) is not None:
                self.heat_dialog.close()
            self.paths_revision = None
            self.isolation_cache = IsolationCache()
            self.export_button.setEnabled(False)
            self.diagnostics_button.setEnabled(False)
            # Keep source artwork/camera but remove any partial machining preview.
            if self.view.last_display:
                previous, visible = self.view.last_display
                clean = dict(previous, layers={k: v for k, v in previous['layers'].items()
                                              if k.startswith('Source ') or k in ('Board', 'Copper', 'Outlines')})
                self.view.display(clean, visible, fit=False)
            self.refresh_footprint_controls()
            self.add_message('Operation cancelled. Generate again before exporting.')
            return
        if revision != self.revision:
            self.add_message('Settings changed during processing. Generate again to use the new settings.')
            return
        if error:
            self.show_error(error)
            self.refresh_footprint_controls()
            self.export_button.setEnabled(bool(self.result and self.result['ready']))
            self.diagnostics_button.setEnabled(bool(self.result and
                                                    (self.result['artifacts'] or self.result.get('artifact_factory'))))
            return
        if isinstance(result, dict) and 'project_loaded' in result:
            try:
                self.restore_project(result)
            except (ValueError, OSError) as load_error:
                self.show_error(str(load_error))
            return
        if isinstance(result, dict) and 'imported_sources' in result:
            sources = list(self.sources)
            for source in result['imported_sources']:
                if not any(s.data == source.data and s.name == source.name for s in sources):
                    sources.append(source)
            self.install_sources(sources, self.source_anchor)
            if self.operation() == 'calibration':
                self.mode.setCurrentText('Isolation')
            self.start_generation('preview')
            return
        if isinstance(result, dict) and 'project_saved' in result:
            self.add_message(f"Project saved to {result['project_saved']}", 'success')
        elif isinstance(result, str):
            self.add_message(f'Exported to {result}', 'success')
        else:
            self.result = result
            if edited:
                self.add_message('Result retained with the original settings. Export and Save Project use those settings; '
                                 'generate again to apply the edited settings.', 'warning')
            self.view.display(result, {name: check.isChecked() for name, check in self.checks.items()},
                              fit=not result.get('preserve_view', False) and self.paths_revision != revision)
            blocked = bool(result.get('blocking_issues', result['issues']))
            self.add_message(self.result_summary(result) + (' • G-code blocked' if blocked else
                             ' • Review generation warnings' if result.get('warnings') else ''),
                             'error' if blocked else 'warning' if result.get('warnings') else 'success')
            for message in result.get('import_warnings', []):
                self.add_message(f'Import note: {message}', 'warning')
            for message in result['issues']:
                self.add_message(message, 'error' if message in result.get('blocking_issues', result['issues']) else 'warning')
            for index, bounds in enumerate(result['regions'], 1):
                x0, y0, x1, y1 = bounds
                item = self.add_message(f'Location {index}: X {(x0+x1)/2:.4f}, Y {(y0+y1)/2:.4f} mm', 'warning')
                item.setData(Qt.ItemDataRole.UserRole, bounds)
            if not result['issues']:
                self.add_message('Geometry checks passed. Use calibrated process settings.' if result['ready'] else 'Generate the selected operation to check paths and accessibility.', 'success' if result['ready'] else 'info')
            elif not result['regions']:
                self.add_message('No localized boundary available for this diagnostic; inspect the full board.')
            self.add_message('G-code blocked; diagnostic preview can be saved.' if blocked else
                                        'Ready; review isolation warnings.' if result.get('warnings') else 'Ready',
                                        'error' if blocked else 'warning' if result.get('warnings') else 'success')
        self.export_button.setEnabled(bool(self.result and self.result['ready']))
        self.diagnostics_button.setEnabled(bool(self.result and
                                               (self.result['artifacts'] or self.result.get('artifact_factory'))))
        self.refresh_footprint_controls()

    def export_result(self, diagnostics):
        if self.busy or not self.result or (not diagnostics and not self.result['ready']):
            return
        parent = QFileDialog.getExistingDirectory(self, 'Choose parent folder for a NEW export directory')
        if not parent:
            return
        name, ok = QInputDialog.getText(self, 'New export directory', 'Folder name:',
                                       text='tracecam-' + datetime.now().strftime('%Y%m%d-%H%M%S'))
        if not ok:
            return
        if not name or name in ('.', '..') or any(c in name for c in '/\\:'):
            self.show_error('Enter a folder name, not a path.')
            return
        output = Path(parent) / name
        snapshot = self.result
        def save():
            if diagnostics:
                artifacts = (snapshot['artifact_factory']() if snapshot.get('artifact_factory')
                             else dict(snapshot['artifacts']))
                artifacts = {key: value for key, value in artifacts.items() if not key.endswith('.gcode')}
                if 'report.json' in artifacts:
                    report = json.loads(artifacts['report.json'])
                    report['gcode_exported'] = False
                    artifacts['report.json'] = json.dumps(report, indent=2) + '\n'
            else:
                artifacts = (snapshot['gcode_factory']() if snapshot.get('gcode_factory') else
                             {key: value for key, value in snapshot['artifacts'].items() if key.endswith('.gcode')})
                if not artifacts:
                    raise ValueError('No validated G-code is available; generate the job first.')
            publish_artifacts(artifacts, output)
            return str(output)
        self.submit(save, 'Exporting generated snapshot…')

    def toggle_layer(self, name, visible):
        if name in self.view.layers:
            self.view.layers[name].setVisible(visible)
            self.view.viewport().update()

    def show_exposure_menu(self, widget, point):
        menu = self.view.exposure_menu(widget)
        menu.exec(widget.mapToGlobal(point))
        menu.deleteLater()

    def sync_layer_order(self):
        self.view.set_layer_order(self.layer_stack.order())

    def clear_messages(self):
        self.progress_item = None
        self.issues.clear()

    def add_message(self, message, level='info'):
        colors = {'info': '#334155', 'success': '#15803d',
                  'warning': '#92400e', 'error': '#b91c1c'}
        item = QListWidgetItem(f'{level.title()}: {message}')
        item.setForeground(QColor(colors[level]))
        self.issues.addItem(item)
        self.issues.scrollToBottom()
        return item

    def focus_issue(self, item, previous=None):
        if item and (bounds := item.data(Qt.ItemDataRole.UserRole)):
            self.checks['Problems'].setChecked(True)
            self.view.focus_bounds(bounds)

    def show_error(self, message):
        self.add_message(f'Operation failed: {message}', 'error')

    def toggle_maximized(self):
        self.showNormal() if self.isMaximized() else self.showMaximized()

    def eventFilter(self, watched, event):
        # With flush content, child widgets cover the frameless resize edges.
        if (event.type() == QEvent.Type.MouseButtonPress
                and isinstance(watched, QWidget) and watched.window() is self
                and event.button() == Qt.MouseButton.LeftButton):
            edges = self.resize_edges(self.mapFromGlobal(event.globalPosition().toPoint()))
            if edges and self.windowHandle() and self.windowHandle().startSystemResize(edges):
                return True
        return super().eventFilter(watched, event)

    def resize_edges(self, position):
        edges = Qt.Edge(0)
        if not self.isMaximized():
            if position.x() < 5:
                edges |= Qt.Edge.LeftEdge
            elif position.x() >= self.width() - 5:
                edges |= Qt.Edge.RightEdge
            if position.y() < 5:
                edges |= Qt.Edge.TopEdge
            elif position.y() >= self.height() - 5:
                edges |= Qt.Edge.BottomEdge
        return edges

    def mousePressEvent(self, event):
        edges = self.resize_edges(event.position())
        if event.button() == Qt.MouseButton.LeftButton and edges and self.windowHandle():
            self.windowHandle().startSystemResize(edges)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        edges = self.resize_edges(event.position())
        cursors = {
            Qt.Edge.LeftEdge: Qt.CursorShape.SizeHorCursor,
            Qt.Edge.RightEdge: Qt.CursorShape.SizeHorCursor,
            Qt.Edge.TopEdge: Qt.CursorShape.SizeVerCursor,
            Qt.Edge.BottomEdge: Qt.CursorShape.SizeVerCursor,
            Qt.Edge.TopEdge | Qt.Edge.LeftEdge: Qt.CursorShape.SizeFDiagCursor,
            Qt.Edge.BottomEdge | Qt.Edge.RightEdge: Qt.CursorShape.SizeFDiagCursor,
            Qt.Edge.TopEdge | Qt.Edge.RightEdge: Qt.CursorShape.SizeBDiagCursor,
            Qt.Edge.BottomEdge | Qt.Edge.LeftEdge: Qt.CursorShape.SizeBDiagCursor,
        }
        self.setCursor(cursors.get(edges, Qt.CursorShape.ArrowCursor))
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        self.unsetCursor()
        super().leaveEvent(event)

    def closeEvent(self, event):
        if self.busy:
            self.closing = True
            self.add_message('Finishing current operation before closing…')
            event.ignore()
        else:
            if self.session_file is not None:
                from .session import save_session
                try:
                    save_session(self, self.session_file)
                except Exception as error:
                    self.show_error(f'Could not save the last session: {error}')
                    event.ignore()
                    return
            if self.project_directory is not None:
                self.project_directory.cleanup()
                self.project_directory = None
            event.accept()


def main():
    app = QApplication.instance() or QApplication([sys.argv[0]])
    app.setStyle('Fusion')
    window = MainWindow()
    from .session import session_path
    window.session_file = session_path()
    window.showMaximized()
    QTimer.singleShot(0, window.restore_last_session)
    return app.exec()


if __name__ == '__main__':
    raise SystemExit(main())
