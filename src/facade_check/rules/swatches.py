from facade_check.domain.colorimetry import CODE_RE, Palette
from facade_check.domain.models import Evidence, Outcome, PageFacts, RuleResult
from facade_check.rules.colors import _detect_panels, _extract_panel_rows


def check_swatches(page: PageFacts, palette: Palette, size: tuple[int, int], pixel) -> list[RuleResult]:
    text = page.text
    number, sheet = page.geometry.number, page.sheet
    evidence = Evidence(number, sheet, source='pixel_sample')
    if not text or not text.words:
        return [RuleResult('color_difference', Outcome.NOT_CHECKED, 'Не выделены строки ведомости.', evidence)]
    width, height = size
    panels = _detect_panels(text.words, text.width)
    results = []
    for panel in panels:
        for row in _extract_panel_rows(text.words, panel)[0]:
            matches = CODE_RE.findall(row.color_text)
            if len(matches) != 1:
                continue
            code = matches[0]
            x = panel.sample_center * width / text.width
            y = (row.y_top + row.y_bottom) / 2 * height / text.height
            coords = [(round(x + dx), round(y + dy)) for dx in (-3, 0, 3) for dy in (-3, 0, 3)]
            samples = [pixel(point) for point in coords] if all(0 <= a < width and 0 <= b < height for a, b in coords) else []
            delta = palette.difference(code, samples) if samples and samples[0] not in {(255, 255, 255), (0, 0, 0)} else None
            quote = f'№ {row.row_id}: {code}; эталон {palette.reference}'
            if delta is None:
                outcome, message = Outcome.NOT_CHECKED, 'Эталон не найден или не выделена однородная цветовая проба колера.'
            else:
                outcome = Outcome.PASSED if delta < 7.5 else Outcome.FINDING
                message = f'Цифровой образец колера: sRGB {samples[0]}, ΔE₇₆ = {delta:.2f}; порог < 7,5. Цвет материала на объекте не измерялся.'
            results.append(RuleResult('color_difference', outcome, message,
                Evidence(number, sheet, quote, source='pixel_sample')))
    return results or [RuleResult('color_difference', Outcome.NOT_CHECKED, 'Нет однозначно выделенных цветовых проб.', evidence)]
