from collections.abc import Callable

from facade_check.domain.models import Evidence, Outcome, PageFacts, RuleResult
from facade_check.rules.colors import check_colors
from facade_check.rules.drawing_index import check_index_axes
from facade_check.rules.sheets import EXPECTED, check_completeness, check_format
from facade_check.rules.text_checks import check_declared_scales, check_note_fields, check_stamp_labels


def check_palette(pages: list[PageFacts]) -> list[RuleResult]:
    results = []
    for number in (14, 16):
        candidates = [page for page in pages if page.sheet == number]
        if len(candidates) != 1 or candidates[0].kind != EXPECTED[number]:
            results.append(RuleResult('colors', Outcome.NOT_CHECKED,
                                      'Не удалось однозначно сопоставить ведомость отделки.',
                                      Evidence(sheet=number)))
            continue
        page = candidates[0]
        results.extend(check_colors(page.geometry, page.text, number, check_markers=True))
    return results


STATIC_CHECKS: dict[str, Callable[[list[PageFacts]], list[RuleResult]]] = {
    'format': check_format, 'completeness': check_completeness, 'colors': check_palette,
    'index_axes': check_index_axes, 'scale': check_declared_scales, 'note': check_note_fields, 'stamp_labels': check_stamp_labels,
}
