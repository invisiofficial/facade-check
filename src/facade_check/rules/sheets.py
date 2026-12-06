from collections import defaultdict
from functools import lru_cache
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
    5: r'схема\s+существующего\s+размещения',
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
SHEET_ID = r'[0-9]{1,3}(?:\.[0-9]{1,3}){0,2}'
_EXPLICIT_SHEET = re.compile(rf'^\s*лист\s*[№#]?\s*({SHEET_ID})(?!\d|\.\d)\s*(?:[.\-–—:]|$)', re.I)
_NUMBER = re.compile(SHEET_ID)
_ELEVATION = re.compile(r'\b(существующее|перспективное)\s+([а-яё]{11,13})'
                        r'\s*[-‐‑–—]?\s*(колористическое\b)?', re.I)


def sheet_id(value: str) -> int | str:
    # A dotted identifier is not a floating-point number (e.g. 7.10 != 7.1).
    return value if '.' in value else int(value)


@lru_cache(maxsize=128)
def _near_word(word: str, expected: str = 'архитектурно') -> bool:
    if abs(len(word) - len(expected)) > 1:
        return False
    if len(word) == len(expected):
        mismatches = [i for i, (a, b) in enumerate(zip(word, expected)) if a != b]
        return len(mismatches) <= 1 or (len(mismatches) == 2 and mismatches[1] == mismatches[0] + 1
            and word[mismatches[0]] == expected[mismatches[1]] and word[mismatches[1]] == expected[mismatches[0]])
    longer, shorter = sorted((word, expected), key=len, reverse=True)
    return any(longer[:i] + longer[i + 1:] == shorter for i in range(len(longer)))


def _kinds(title: str, source: str) -> set[str]:
    if source in {'ocr', 'hybrid'}:
        title = re.sub(r'(?<!\w)3\)(?=\s*[-–]?\s*визуализац)', '3D', title, flags=re.I)
    kinds = {EXPECTED[key] for key, pattern in _KIND_PATTERNS.items() if re.search(pattern, title, re.I)}
    for match in _ELEVATION.finditer(title.casefold()):
        state, word, coloristic = match.groups()
        if word == 'архитектурно' or (coloristic and _near_word(word)):
            kinds.add(EXPECTED[2 if state == 'существующее' else 8])
    return kinds


def identify_kind(title: str, source: str) -> str | None:
    kinds = _kinds(title, source)
    return next(iter(kinds)) if len(kinds) == 1 else None


def identify(page: PageFacts) -> PageFacts:
    text = page.text
    if text is None or not text.words:
        return page
    stamp = [word for word in text.words if word.x0 >= text.width * .46 and word.y0 >= text.height * .83]
    labels = [word for word in stamp if word.text.casefold().strip(':') == 'лист' and word.x0 >= text.width * .8]
    numbers = [word for word in stamp if _NUMBER.fullmatch(word.text)]
    pairs = {(label, number) for label in labels for number in numbers
             if abs((number.x0 + number.x1) - (label.x0 + label.x1)) < min(text.width * .045, text.height * .08)
             and label.y0 < number.y0 < label.y0 + text.height * .042}
    if len(pairs) == 1:
        label, number = next(iter(pairs))
        title = ' '.join(word.text for word in stamp if label.y0 - text.height * .018 < word.y0
                         < label.y0 + text.height * .042 and word.x1 < label.x0)
        kinds = _kinds(title, text.source)
        kind = next(iter(kinds)) if len(kinds) == 1 else None
        top = ' '.join(word.text for word in text.words if word.y0 < text.height * .15)
        # A general-data sheet often contains a list of headings; do not treat that list as its title.
        top_kind = None if kind == EXPECTED[1] else identify_kind(top, text.source)
        if len(kinds) > 1 or (kind and top_kind and kind != top_kind):
            return replace(page, sheet=sheet_id(number.text), excerpt=title[:320], identity_source=text.source,
                           identity_conflicted=True)
        return replace(page, sheet=sheet_id(number.text), kind=kind or top_kind, excerpt=title[:320],
                       identity_source=text.source, identity_from_stamp=bool(kind))
    if pairs:
        return page
    headings = [line for line in text.text.splitlines() if line.strip()][:8]
    explicit = [(sheet_id(match.group(1)), line) for line in headings if (match := _EXPLICIT_SHEET.match(line))]
    if len(explicit) == 1:
        sheet, heading = explicit[0]
        return replace(page, sheet=sheet, kind=identify_kind(heading, text.source) or identify_kind(' '.join(headings[:3]), text.source),
                       excerpt=heading[:320], identity_source=text.source)
    top = ' '.join(word.text for word in text.words if word.y0 < text.height * .65)
    if not labels and (_TITLE.search(top) or any(_TITLE.fullmatch(line.strip()) for line in text.text.splitlines())) \
            and identify_kind(' '.join(headings[:6]), text.source) is None:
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
    by_sheet: dict[int | str, list[PageFacts]] = defaultdict(list)
    for page in pages:
        if page.sheet is not None:
            by_sheet[page.sheet].append(page)
    unresolved = any(page.sheet is None for page in pages)
    # A different sequence is not proof that a particular type of sheet is missing.
    alternate_sequence = any(isinstance(p.sheet, str) or (
        isinstance(p.sheet, int) and p.sheet > max(EXPECTED) and p.kind is not None) for p in pages)
    weak_numbering = unresolved or alternate_sequence or any(
        (p.identity_source or (p.text.source if p.text else None)) in {'ocr', 'hybrid'} for p in pages)
    required = set(range(20)) if not local_change else {1}
    guaranteed_missing = max(0, len(required) - len(pages))
    if local_change:
        results = [RuleResult('local_change', Outcome.NOT_CHECKED,
            'Основание локального изменения и действующий паспорт не подтверждены внешним источником.')]
        if len(pages) < 2:
            results.append(RuleResult('local_change', Outcome.FINDING,
                'Для локального изменения нужны лист общих данных и изменяемый лист; представлен один лист.'))
    elif weak_numbering and guaranteed_missing:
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
            elif item.identity_conflicted:
                outcome, message = Outcome.NOT_CHECKED, 'В заголовках листа есть противоречие; требуется сверка оригинала.'
            elif item.kind is None:
                outcome, message = Outcome.NOT_CHECKED, f'Не определён тип листа. Ожидается: {expected}.'
            elif alternate_sequence or (item.identity_source or (item.text.source if item.text else None)) in {'ocr', 'hybrid'}:
                outcome, message = Outcome.NOT_CHECKED, (
                    f'По надписи «{item.kind}». Для номера {number} ожидается «{expected}»; '
                    'уточните сопоставление по ведомости и оригиналу штампа.')
            else:
                outcome, message = Outcome.FINDING, f'По надписи на листе: «{item.kind}». Ожидается: «{expected}».'
        else:
            evidence = Evidence(sheet=number)
            if len(matches) > 1:
                outcome = Outcome.FINDING if all((p.identity_source or (p.text.source if p.text else None)) == 'pdf_text' for p in matches) else Outcome.NOT_CHECKED
                message = 'Один номер листа на нескольких PDF-страницах: ' + ', '.join(str(p.geometry.number) for p in matches) + '.'
            elif number == 20:
                outcome, message = Outcome.NOT_CHECKED, 'Лист 20 условный по регламенту; наличие освещения и приоритет требования о 21 листе не подтверждены.'
            elif weak_numbering:
                outcome, message = Outcome.NOT_CHECKED, f'Лист не сопоставлен: {expected}.'
            else:
                outcome, message = Outcome.FINDING, f'В сопоставленном комплекте нет листа «{expected}».'
        results.append(RuleResult('completeness', outcome, message, evidence))
    for number, matches in by_sheet.items():
        if number not in EXPECTED and len(matches) > 1:
            reliable = all((p.identity_source or (p.text.source if p.text else None)) == 'pdf_text' for p in matches)
            results.append(RuleResult('completeness', Outcome.FINDING if reliable else Outcome.NOT_CHECKED,
                'Один номер листа на нескольких PDF-страницах: ' + ', '.join(str(p.geometry.number) for p in matches) + '.',
                Evidence(sheet=number)))
    for page in pages:
        if page.sheet is None or page.sheet not in EXPECTED:
            message = ('Номер листа не подтверждён.' if page.sheet is None else
                       'Обозначение прочитано, но соответствие листу из регламента требует сверки.')
            results.append(RuleResult('completeness', Outcome.NOT_CHECKED, message,
                                      Evidence(page.geometry.number, page.sheet, page.excerpt)))
    return results
