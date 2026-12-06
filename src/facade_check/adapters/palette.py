import json
from pathlib import Path

from facade_check.domain.colorimetry import CODE_RE, Palette, normalize_code


def read_palette(path: Path) -> Palette:
    with path.open('rb') as source:
        raw = source.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError('Palette file exceeds size limit')
    data = json.loads(raw)
    if data['illuminant'] != 'D65' or data['observer'] != 2:
        raise ValueError('Palette must be CIELAB D65/2°')
    colors = {}
    for code, values in data['colors'].items():
        key = normalize_code(code)
        if not CODE_RE.fullmatch(code) or key in colors:
            raise ValueError(f'Invalid or duplicate palette code: {code}')
        colors[key] = tuple(float(value) for value in values)
    return Palette(data['reference'], colors)
