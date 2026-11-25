"""Squarified treemap layout (Bruls, Huizing and van Wijk)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class Rect:
    x: float
    y: float
    w: float
    h: float

    @property
    def area(self) -> float:
        return self.w * self.h

    def contains(self, x: float, y: float) -> bool:
        return self.x <= x < self.x + self.w and self.y <= y < self.y + self.h


def _worst(row: Sequence[float], side: float) -> float:
    """The worst aspect ratio if ``row`` is laid along ``side``."""
    total = sum(row)
    return max(
        max(side * side * value / (total * total), total * total / (side * side * value))
        for value in row
    )


def squarify(values: Sequence[float], bounds: Rect) -> list[Rect]:
    """One rectangle per value, in order.  ``values`` should be descending."""
    result = [Rect(bounds.x, bounds.y, 0.0, 0.0) for _ in values]
    total = sum(value for value in values if value > 0)
    if total <= 0 or bounds.w <= 0 or bounds.h <= 0:
        return result
    scale = bounds.area / total
    pending = [(index, value * scale) for index, value in enumerate(values) if value > 0]
    x, y, w, h = bounds.x, bounds.y, bounds.w, bounds.h
    start = 0
    while start < len(pending) and w > 1e-6 and h > 1e-6:
        side = min(w, h)
        end = start + 1
        row = [pending[start][1]]
        while end < len(pending):
            candidate = [*row, pending[end][1]]
            if _worst(candidate, side) > _worst(row, side):
                break
            row = candidate
            end += 1
        thickness = sum(row) / side
        offset = 0.0
        for (index, area), _ in zip(pending[start:end], row, strict=True):
            length = area / thickness
            if w >= h:
                result[index] = Rect(x, y + offset, thickness, length)
            else:
                result[index] = Rect(x + offset, y, length, thickness)
            offset += length
        if w >= h:
            x, w = x + thickness, w - thickness
        else:
            y, h = y + thickness, h - thickness
        start = end
    return result
