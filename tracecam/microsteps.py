"""Reduce short moves on one rounded path before assigning feed and power."""

import math

from .cancellation import checkpoint


def short_count(points, step):
    if not step:
        return 0
    return sum(max(abs(x-u), abs(y-v)) < step
               for (x, y), (u, v) in zip(points, points[1:]))


def short_warning(count, step):
    return (f'{count} powered move(s) per pass shorter than one XY microstep '
            f'({step:g} mm) on both axes. Check machine resolution before running.')


def _deviation(points, start, end, tolerance):
    # Require ordered projections onto the finite chord. The distance bound
    # at each original vertex then holds along the intervening edges too.
    x, y = points[start]
    dx, dy = points[end][0]-x, points[end][1]-y
    length2 = dx*dx + dy*dy
    if not length2:
        return math.inf
    length = math.sqrt(length2)
    limit = tolerance * length
    worst = 0.
    previous = 0.
    for i in range(start+1, end):
        u, v = points[i][0]-x, points[i][1]-y
        projection = u*dx + v*dy
        worst = max(worst, abs(u*dy-v*dx))
        if not previous <= projection <= length2 or worst > limit:
            return math.inf
        previous = projection
    return worst / length


def merge_short(points, step, tolerance):
    """Keep both endpoints and minimize short edges, then worst deviation.

    A greedy merge can strand a short tail. Track the best prefix at each
    vertex, always allowing the original edge. Limit the search to nearby
    vertices so a dense curve cannot make generation unboundedly expensive.
    """
    if len(points) < 3 or not short_count(points, step):
        return points
    costs = [(0, 0., 0)] + [(math.inf, math.inf, math.inf)] * (len(points)-1)
    parent = [None] * len(points)
    for i, (x, y) in enumerate(points[:-1]):
        if i % 512 == 0:
            checkpoint()
        short, error, removed = costs[i]
        for j in range(i+1, min(len(points), i+257)):
            span = max(abs(points[j][0]-x), abs(points[j][1]-y))
            count = short + (span < step)
            if count <= costs[j][0] and (j == i+1 or span >= step or costs[j][0] > count):
                deviation = 0. if j == i+1 else _deviation(points, i, j, tolerance)
                cost = count, max(error, deviation), removed + j-i-1
                if deviation <= tolerance and cost < costs[j]:
                    costs[j], parent[j] = cost, i
            if j > i+1 and span >= 2*step:
                break
    result = []
    index = len(points)-1
    while index is not None:
        result.append(points[index])
        index = parent[index]
    return result[::-1]
