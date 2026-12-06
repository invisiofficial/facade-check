from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import math
import re


CODE_RE = re.compile(r'\b(?:RAL\s*[0-9]{4}|NCS\s+(?:S\s*)?[0-9]{4}-(?:N|[YRGB](?:[0-9]{2}[YRGB])?))\b', re.I)


def normalize_code(code: str) -> str:
    return ''.join(code.upper().split())


def srgb_to_lab(rgb: tuple[int, int, int]) -> tuple[float, float, float]:
    if len(rgb) != 3 or any(type(value) is not int or not 0 <= value <= 255 for value in rgb):
        raise ValueError('Invalid sRGB sample')
    linear = (value / 255 for value in rgb)
    r, g, b = (value / 12.92 if value <= .04045 else ((value + .055) / 1.055) ** 2.4 for value in linear)
    x = (.4124564 * r + .3575761 * g + .1804375 * b) / .95047
    y = .2126729 * r + .7151522 * g + .0721750 * b
    z = (.0193339 * r + .1191920 * g + .9503041 * b) / 1.08883
    delta = 6 / 29
    fx, fy, fz = (v ** (1 / 3) if v > delta ** 3 else v / (3 * delta * delta) + 4 / 29 for v in (x, y, z))
    return 116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)


@dataclass(frozen=True, slots=True)
class Palette:
    reference: str
    colors: Mapping[str, tuple[float, float, float]]

    def __post_init__(self) -> None:
        if not self.reference.strip() or not self.colors:
            raise ValueError('Palette requires a named reference and values')
        if any(len(values) != 3 or not all(math.isfinite(v) for v in values) or not 0 <= values[0] <= 100
               for values in self.colors.values()):
            raise ValueError('Invalid CIELAB values')

    def difference(self, code: str, samples: Iterable[tuple[int, int, int]]) -> float | None:
        reference = self.colors.get(normalize_code(code))
        values = list(samples)
        if reference is None or not values or any(sample != values[0] for sample in values):
            return None
        return math.dist(reference, srgb_to_lab(values[0]))
