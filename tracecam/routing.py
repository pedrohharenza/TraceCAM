"""Deterministic, bounded routing of complete opening movement blocks."""
from dataclasses import dataclass
import math

from .cancellation import checkpoint
from .core import number


@dataclass(frozen=True)
class TravelReport:
    before_mm: float
    after_mm: float
    opening_order: tuple

    def __post_init__(self):
        number('Travel before', self.before_mm)
        number('Travel after', self.after_mm)
        object.__setattr__(self, 'opening_order', tuple(self.opening_order))
        if (self.after_mm > self.before_mm + 1e-8 or
                any(type(i) is not int or i < 0 for i in self.opening_order) or
                len(set(self.opening_order)) != len(self.opening_order)):
            raise ValueError('Invalid pad travel report')

    @property
    def reduction_percent(self):
        return 100*(self.before_mm-self.after_mm)/self.before_mm if self.before_mm else 0


def optimize_pad_order(blocks, opening_ids, max_evaluations=200_000):
    """Fix the first pad; nearest-next routing followed by bounded pair swaps.

    Costs use actual exit-to-entry distances. Swaps change whole blocks, never
    reverse their contents. Counted work, stable ties and fixed traversal make
    output reproducible. The first machine move and any final parking move are
    excluded. Never return a route longer than the original.
    """
    checkpoint()
    original = list(range(len(blocks)))
    entries = [(block[0].x, block[0].y) for block in blocks]
    exits = [(block[-1].x, block[-1].y) for block in blocks]

    def distance(a, b):
        return math.dist(exits[a], entries[b])

    def length(route):
        return sum(distance(a, b) for a, b in zip(route, route[1:]))

    before = length(original)
    if len(blocks) < 3:
        return original, TravelReport(before, before, tuple(opening_ids))
    route, remaining, used = [0], set(original[1:]), 0
    while remaining and used < max_evaluations:
        checkpoint()
        best, best_distance = None, math.inf
        for index in sorted(remaining):
            if used % 256 == 0:
                checkpoint()
            if used >= max_evaluations:
                break
            used += 1
            candidate = distance(route[-1], index)
            if candidate < best_distance:
                best, best_distance = index, candidate
        if best is None:
            break
        route.append(best)
        remaining.remove(best)
    route.extend(sorted(remaining))
    if length(route) >= before:
        route = original.copy()

    # Directed edges matter: each pad may finish far from its own entry.
    # Only four edges can change in a pair swap, so evaluate those directly.
    for _ in range(4):
        improved = False
        for i in range(1, len(route)-1):
            checkpoint()
            for j in range(i+1, len(route)):
                if used >= max_evaluations:
                    break
                if used % 256 == 0:
                    checkpoint()
                used += 1
                edges = {k for k in (i-1, i, j-1, j) if k < len(route)-1}
                old_cost = sum(distance(route[k], route[k+1]) for k in edges)
                route[i], route[j] = route[j], route[i]
                new_cost = sum(distance(route[k], route[k+1]) for k in edges)
                if new_cost < old_cost - 1e-9:
                    improved = True
                else:
                    route[i], route[j] = route[j], route[i]
            if used >= max_evaluations:
                break
        if not improved or used >= max_evaluations:
            break
    after = length(route)
    if after >= before:
        route, after = original, before
    return route, TravelReport(before, after, tuple(opening_ids[i] for i in route))
