from collections import defaultdict
from dataclasses import replace
import re

from facade_check.domain.models import Evidence, Outcome, PageFacts, RuleResult


EXPECTED = {
    0: 'Титульный лист', 1: 'Общие данные',
    **dict.fromkeys(range(2, 5), 'Чертёж существующего фасада'),
    **dict.fromkeys(range(5, 8), 'Схема существующего размещения'),
    **dict.fromkeys(range(8, 11), 'Чертёж перспективного фасада'),
    **dict.fromkeys(range(11, 14), 'Схема перспективного размещения'),
    14: 'Ведомость существующей отделки', 15: 'Ведомость существующих конструкций',
    16: 'Ведомость перспективной отделки', 17: 'Ведомость перспективных конструкций',
    18: 'Фотофиксация', 19: '3D-визуализация', 20: 'Архитектурное освещение',
}

_KIND_PATTERNS = {
    1: r'общие\s+данные',
    2: r'существующее\s+архитектурно',
    5: r'схема\s+существующего\s+размещения',
    8: r'перспективное\s+архитектурно',
    11: r'схема\s+перспективного\s+размещения',
    14: r'ведомость\s+существующей\s+отделки',
    15: r'ведомость\s+существующих\s+(?:информационных|рекламных)',
    16: r'ведомость\s+перспективной\s+отделки',
    17: r'ведомость\s+перспективных\s+(?:информационных|рекламных)',
    18: r'фотофиксац',
    19: r'(?:[3з]\s*[дd]\s*[-–]?\s*визуализац|тр[её]хмерн\w*\s+визуализац)',
    20: r'архитектурное\s+освещение',
}


_TITLE = re.compile(r'\bпаспорт\s+фасад(?:а|ов)\b', re.I)
_EXPLICIT_SHEET = re.compile(r'^\s*лист\s*[№#]?\s*([0-9]{1,2})\s*(?:[.\-–—:]|$)', re.I)


def _kind(title: str, source: str) -> str | None:
    if source in {'ocr', 'hybrid'}:
        title = re.sub(r'(?<!\w)3\)(?=\s*[-–]?\s*визуализац)', '3D', title, flags=re.I)
    kinds = {EXPECTED[key] for key, pattern in _KIND_PATTERNS.items() if re.search(pattern, title, re.I)}
    return next(iter(kinds)) if len(kinds) == 1 else None


def identify(page: PageFacts) -> PageFacts:
    text = page.text
    if text is None or not text.words:
        return page
    stamp = [word for word in text.words if word.x0 >= text.width * .46 and word.y0 >= text.height * .83]
    labels = [word for word in stamp if word.text.casefold().strip(':') == 'лист' and word.x0 >= text.width * .8]
    numbers = [word for word in stamp if re.fullmatch(r'[0-9]{1,2}', word.text)]
    pairs = {(label, number) for label in labels for number in numbers
             if abs((number.x0 + number.x1) - (label.x0 + label.x1)) < min(text.width * .045, text.height * .08)
             and label.y0 < number.y0 < label.y0 + text.height * .042}
    if len(pairs) == 1:
        label, number = next(iter(pairs))
        title = ' '.join(word.text for word in stamp if label.y0 - text.height * .018 < word.y0
                         < label.y0 + text.height * .042 and word.x1 < label.x0)
        kind = _kind(title, text.source)
        if kind is None:
            top = ' '.join(word.text for word in text.words if word.y0 < text.height * .15)
            kind = _kind(top, text.source)
        return replace(page, sheet=int(number.text), kind=kind, excerpt=title[:320], identity_source=text.source)
    if pairs:
        return page
    headings = [line for line in text.text.splitlines() if line.strip()][:8]
    explicit = [(int(match.group(1)), line) for line in headings if (match := _EXPLICIT_SHEET.match(line))]
    if len(explicit) == 1:
        sheet, heading = explicit[0]
        return replace(page, sheet=sheet, kind=_kind(heading, text.source) or _kind(' '.join(headings[:3]), text.source),
                       excerpt=heading[:320], identity_source=text.source)
    top = ' '.join(word.text for word in text.words if word.y0 < text.height * .65)
    if not labels and (_TITLE.search(top) or any(_TITLE.fullmatch(line.strip()) for line in text.text.splitlines())) \
            and _kind(' '.join(headings[:6]), text.source) is None:
        return replace(page, sheet=0, kind=EXPECTED[0], excerpt='Паспорт фасада', identity_source=text.source)
    return page


def check_format(pages: list[PageFacts]) -> list[RuleResult]:
    results = []
    for item in pages:
        page = item.geometry
        correct = abs(page.width_mm - 420) <= 1 and abs(page.height_mm - 297) <= 1
        size = f'{page.width_mm:.1f} × {page.height_mm:.1f} мм'
        message = f'Видимый размер: {size}.' + ('' if correct else ' Ожидается А3, альбомная ориентация.')
        results.append(RuleResult('format', Outcome.PASSED if correct else Outcome.FINDING,
                                  message, Evidence(page.number, item.sheet, size)))
    return results


def check_completeness(pages: list[PageFacts], *, local_change: bool = False) -> list[RuleResult]:
    by_sheet: dict[int, list[PageFacts]] = defaultdict(list)
    for page in pages:
        if page.sheet is not None:
            by_sheet[page.sheet].append(page)
    unresolved = any(page.sheet is None for page in pages)
    required = set(range(20)) if not local_change else {1}
    absent = required - set(by_sheet)
    guaranteed_missing = max(0, len(absent) - sum(page.sheet is None for page in pages))
    if local_change:
        results = [RuleResult('local_change', Outcome.NOT_CHECKED,
            'Основание локального изменения и действующий паспорт не подтверждены внешним источником.')]
        if len(pages) < 2:
            results.append(RuleResult('local_change', Outcome.FINDING,
                'Для локального изменения нужны лист общих данных и изменяемый лист; представлен один лист.'))
    elif unresolved and guaranteed_missing:
        results = [RuleResult('package_count', Outcome.FINDING,
            f'Не хватает как минимум {guaranteed_missing} обязательных листов; '
            'точные номера части отсутствующих листов не установлены.')]
    else:
        results = []
    for number, expected in EXPECTED.items():
        matches = by_sheet[number]
        if local_change and number != 1 and not matches:
            continue
        if len(matches) == 1:
            item = matches[0]
            evidence = Evidence(item.geometry.number, number, item.excerpt, source=item.identity_source)
            if item.kind == expected:
                outcome, message = Outcome.PASSED, expected
            elif number == 20:
                outcome = Outcome.NOT_CHECKED
                message = ('Лист освещения не подтверждён по обозначению; сначала уточнить его применимость.'
                           if item.kind is None else
                           f'На листе указано «{item.kind}», а не «{expected}»; применимость листа освещения не подтверждена.')
            elif item.kind is None:
                outcome, message = Outcome.NOT_CHECKED, f'Не определён тип листа. Ожидается: {expected}.'
            else:
                outcome, message = Outcome.FINDING, f'По надписи на листе: «{item.kind}». Ожидается: «{expected}».'
        else:
            evidence = Evidence(sheet=number)
            if len(matches) > 1:
                outcome = Outcome.FINDING if all((p.identity_source or (p.text.source if p.text else None)) == 'pdf_text' for p in matches) else Outcome.NOT_CHECKED
                message = 'Один номер листа на нескольких PDF-страницах: ' + ', '.join(str(p.geometry.number) for p in matches) + '.'
            elif number == 20:
                outcome, message = Outcome.NOT_CHECKED, 'Лист 20 условный по регламенту; наличие освещения и приоритет требования о 21 листе не подтверждены.'
            elif unresolved:
                outcome, message = Outcome.NOT_CHECKED, f'Лист не сопоставлен: {expected}.'
            else:
                outcome, message = Outcome.FINDING, f'В сопоставленном комплекте нет листа «{expected}».'
        results.append(RuleResult('completeness', outcome, message, evidence))
    for page in pages:
        if page.sheet is None or page.sheet not in EXPECTED:
            results.append(RuleResult('completeness', Outcome.NOT_CHECKED,
                                      'PDF-страница не сопоставлена с ожидаемым листом.',
                                      Evidence(page.geometry.number, page.sheet)))
    return results
