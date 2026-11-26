"""Gerbonara 1.6.3 compatibility adapter for general Gerber artwork."""
import copy
import math
import re
from dataclasses import dataclass

from gerbonara.rs274x import GerberParser, GraphicsState
from gerbonara.utils import MM, UnknownStatementWarning


class _StrokeAperture:
    """Let the parser retain non-circular strokes for our geometric sweep."""
    def __init__(self, aperture):
        self.aperture = aperture

    def __getattr__(self, name):
        return getattr(self.aperture, name)

    def equivalent_width(self, unit=None):
        (x0, y0), (x1, y1) = self.aperture.bounding_box(unit)
        return max(x1-x0, y1-y0)


@dataclass
class BlockAperture:
    objects: tuple
    unit: object = MM

    def equivalent_width(self, unit=None):
        return 1  # Parsing only; the actual block geometry is swept by the adapter.


class _ArtworkState(GraphicsState):
    def update_point_native(self, x, y):
        if self.file_settings.notation == 'incremental':
            old_x, old_y = self.point or (0, 0)
            x = old_x + (x or 0)
            y = old_y + (y or 0)
        return super().update_point_native(x, y)

    def map_coord(self, x, y, relative=False):
        # Apply image transforms to complete shapes after polygonization. This
        # also handles nonuniformly scaled arcs and aperture dimensions.
        return x, y


class ArtworkParser(GerberParser):
    STATEMENT_REGEXES = dict(GerberParser.STATEMENT_REGEXES,
                            aperture_mirror=r'LM(?P<axes>N|XY|X|Y)$',
                            aperture_rotate=r'LR(?P<angle>[+-]?(?:\d+(?:\.\d*)?|\.\d+))$',
                            aperture_scale=r'LS(?P<factor>[+]?(?:\d+(?:\.\d*)?|\.\d+))$',
                            aperture_block=r'AB(?:D(?P<number>\d+))?$')

    def __init__(self, target):
        super().__init__(target)
        self.graphics_state = _ArtworkState(self.warn, self.file_settings)
        self.messages = []
        self.repeat = None
        self.negative_image = False
        self.block = None

    def warn(self, message, kls=SyntaxWarning):
        if issubclass(kls, (UnknownStatementWarning, ResourceWarning)):
            raise ValueError(message)
        self.messages.append(message)

    def _split_commands(self, data):
        # Reject unparsed/truncated fragments, but accept all extended command
        # families, attributes, legacy syntax and aperture macros.
        position = 0
        token = re.compile(r'G0?4[^*]*\*|%[^%]*%|[^*%]+\*', re.DOTALL)
        for match in token.finditer(data):
            if data[position:match.start()].strip():
                raise ValueError('Unterminated or malformed Gerber command')
            position = match.end()
        if data[position:].strip():
            raise ValueError('Unterminated or malformed Gerber command')
        for command in super()._split_commands(data):
            if command.startswith(('AM', 'G04', 'G4')):
                yield command
            else:
                for part in command.split('*'):
                    part = part.strip()
                    if not part:
                        continue
                    if self.eof_found:
                        raise ValueError('Drawing commands found after Gerber end-of-file')
                    # The upstream regex accepts abbreviated G codes but its
                    # dispatch handles only their two-digit spelling.
                    yield re.sub(r'^G([123])(?=[XYIJD]|$)', r'G0\1', part)

    def parse(self, data, filename=None):
        super().parse(data, filename)
        if not self.eof_found:
            raise ValueError('Gerber has no end-of-file marker; it may be truncated')
        if self.current_region is not None:
            raise ValueError('Unterminated Gerber region')
        if self.repeat is not None:
            raise ValueError('Unterminated step-and-repeat block')
        if self.block is not None:
            raise ValueError('Unterminated aperture block')

    def _parse_aperture_block(self, match):
        if match['number']:
            if self.block is not None:
                raise ValueError('Nested aperture block definitions are unsupported')
            self.block = (int(match['number']), len(self.target.objects), self.graphics_state)
            self.graphics_state = copy.copy(self.graphics_state)
            self.graphics_state.point = (0, 0)
        else:
            if self.block is None:
                raise ValueError('Aperture block end without start')
            number, start, state = self.block
            self.aperture_map[number] = BlockAperture(tuple(self.target.objects[start:]))
            del self.target.objects[start:]
            self.graphics_state = state
            self.block = None

    def _parse_region_start(self, match):
        if self.current_region is not None:
            raise ValueError('Nested regions are invalid')
        super()._parse_region_start(match)

    def _image_transform(self):
        state = self.graphics_state
        sx, sy = state.image_scale
        mx, my = state.image_mirror
        sx, sy = (-sx if mx else sx), (-sy if my else sy)
        angle = math.radians(state.image_rotation)
        c, s = math.cos(angle), math.sin(angle)
        a, b, d, e = c*sx, -s*sy, s*sx, c*sy
        if getattr(state, 'output_axes', 'AXBY') == 'AYBX':
            a, b, d, e = b, a, e, d
        x, y = state.image_offset
        return a, b, d, e, MM(x, state.unit), MM(y, state.unit)

    def _parse_region_end(self, match):
        super()._parse_region_end(match)
        if self.target.objects:
            self.target.objects[-1].tracecam_image_transform = self._image_transform()

    def _parse_mirror_image(self, match):
        self.graphics_state.image_mirror = (match['ma'] == '1', match['mb'] == '1')

    def _parse_coord(self, match):
        start = len(self.target.objects)
        aperture = self.graphics_state.aperture
        if aperture is not None:
            try:
                aperture.equivalent_width()
            except ValueError:
                self.graphics_state.aperture = _StrokeAperture(aperture)
        try:
            super()._parse_coord(match)
        finally:
            self.graphics_state.aperture = aperture
        for obj in self.target.objects[start:]:
            obj.tracecam_transform = (self.graphics_state.aperture_mirroring,
                                     self.graphics_state.aperture_rotation,
                                     self.graphics_state.aperture_scale)
            obj.tracecam_image_transform = self._image_transform()
            if isinstance(getattr(obj, 'aperture', None), _StrokeAperture):
                obj.aperture = obj.aperture.aperture

    def _parse_aperture_mirror(self, match):
        axes = match['axes']
        self.graphics_state.aperture_mirroring = ('X' in axes, 'Y' in axes)

    def _parse_aperture_rotate(self, match):
        self.graphics_state.aperture_rotation = float(match['angle'])

    def _parse_aperture_scale(self, match):
        factor = float(match['factor'])
        if not math.isfinite(factor) or factor <= 0:
            raise ValueError('Aperture scale must be finite and positive')
        self.graphics_state.aperture_scale = factor

    def _parse_step_repeat(self, match):
        # Upstream 1.6.3 tests an empty collection's truthiness when capturing
        # repeated objects, losing the repeats. Capture the complete block here
        # and repeat instance-first, preserving dark/clear object order.
        if match['coords']:
            if self.repeat is not None:
                raise ValueError('Nested step-and-repeat blocks are invalid')
            x, y = int(match['X']), int(match['Y'])
            if x < 1 or y < 1:
                raise ValueError('Step-and-repeat counts must be positive')
            self.repeat = (len(self.target.objects), x, y,
                           MM(float(match['I']), self.file_settings.unit),
                           MM(float(match['J']), self.file_settings.unit))
        elif self.repeat is not None:
            start, x, y, dx, dy = self.repeat
            objects = self.target.objects[start:]
            del self.target.objects[start:]
            for nx in range(x):
                for ny in range(y):
                    for obj in objects:
                        instance = copy.copy(obj)
                        instance.offset(nx*dx, ny*dy, unit=MM)
                        self.target.objects.append(instance)
            self.repeat = None

    def _parse_image_polarity(self, match):
        # X2 FilePolarity is metadata; deprecated IPNEG really inverts the image.
        self.negative_image = match['polarity'] == 'NEG'
        if self.negative_image:
            self.messages.append('Negative image displayed within its artwork bounding rectangle.')
