"""Display-only colors from the rounded, generated exposure movements."""
import numpy as np
from PySide6.QtGui import QColor, QPainterPath

from .cancellation import checkpoint
from .core import Expose

MODES = {'default': 'Default color', 'speed': 'Speed gradient color', 'power': 'Power gradient color'}


def gradient_color(fraction):
    stops = ((37, 99, 235), (245, 158, 11), (220, 38, 38))
    fraction = min(1, max(0, fraction)) * 2
    index = min(1, int(fraction))
    ratio = fraction-index
    return QColor(*(round(a+(b-a)*ratio) for a, b in zip(stops[index], stops[index+1])))


class ExposurePreview:
    def __init__(self, segments):
        data = np.asarray(segments, dtype='<f8').reshape(-1, 6)
        if (not np.isfinite(data).all() or (data[:, :4] < 0).any() or
                (data[:, 4:] < 0).any()):
            raise ValueError('Invalid exposure preview values')
        data.setflags(write=False)
        self.segments = data
        self.cache = {}
        self.ranges = {mode: (float(data[:, column].min()), float(data[:, column].max())) if len(data) else None
                       for mode, column in (('speed', 4), ('power', 5))}

    @classmethod
    def from_job(cls, job):
        data = np.empty((sum(isinstance(m, Expose) for m in job.moves), 6), dtype='<f8')
        previous, count = None, 0
        for index, move in enumerate(job.moves):
            if index % 512 == 0:
                checkpoint()
            if previous is not None and isinstance(move, Expose):
                a, b = (round(previous.x, 4), round(previous.y, 4)), (round(move.x, 4), round(move.y, 4))
                if a != b:
                    data[count] = (*a, *b, round(move.feed, 4), round(move.power, 4))
                    count += 1
            previous = move
        return cls(data[:count])

    def value_range(self, mode):
        return self.ranges[mode]

    def legend(self, mode):
        limits = self.value_range(mode)
        if limits is None:
            return ''
        low, high = limits
        label, unit = ('Speed', 'mm/min') if mode == 'speed' else ('Power', 'S')
        return (f'{label}: {low:g} {unit} (constant)' if low == high else
                f'{label}: {low:g} → {high:g} {unit}  (low → high)')

    def groups(self, mode, gpu=False):
        key = mode, gpu
        if key in self.cache:
            return self.cache[key]
        limits = self.value_range(mode)
        if limits is None:
            return ()
        low, high = limits
        values = self.segments[:, 4 if mode == 'speed' else 5]
        fractions = (values-low)/(high-low) if high > low else np.full(len(values), .5)
        bins = np.rint(fractions*63).astype(int)
        paths = {}
        for index, (segment, bucket) in enumerate(zip(self.segments, bins)):
            if index % 512 == 0:
                checkpoint()
            path = paths.setdefault(int(bucket), QPainterPath())
            x0, y0, x1, y1 = segment[:4]
            # Always start a segment explicitly: never join across laser-off moves.
            path.moveTo(float(x0), -float(y0))
            path.lineTo(float(x1), -float(y1))
        groups = []
        for bucket, path in sorted(paths.items()):
            checkpoint()
            mesh = None
            if gpu:
                from .gpu import line_mesh
                mesh = line_mesh(path, lod=True)
            groups.append((gradient_color(bucket/63).name(), path, mesh))
        self.cache[key] = tuple(groups)
        return self.cache[key]
