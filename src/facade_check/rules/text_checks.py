from dataclasses import dataclass
import re
from statistics import median

from facade_check.domain.models import Evidence, Outcome, PageFacts, RuleResult
from facade_check.rules.sheets import EXPECTED


@dataclass(frozen=True, slots=True)
class NoteField:
    name: str
    pattern: re.Pattern[str]


def _field(name: str, pattern: str) -> NoteField:
    return NoteField(name, re.compile(pattern, re.IGNORECASE))


_NOTE_FIELDS = (
    _field('основание', r'\b(?:на\s+основании|основание\s*[:–-])\s*\S[^;\n]{3,}'),
    _field('год постройки', r'\bгод\s+постройки\s*[:–-]?\s*(?:18|19|20)[0-9]{2}\b'),
    _field(
        'этажность',
        r'\bэтажность\s*[:–—−-]?\s*[0-9]+'
        r'(?:[^\S\r\n]*[–—−‐‑‒-][^\S\r\n]*[0-9]+(?![0-9]|[:.,][0-9]))?\b',
    ),
    _field('объём', r'\bобъ[её]м\s*[:–-]?\s*[0-9][0-9 ,.]*\s*(?:м|m)\s*[³3](?![0-9])'),
    _field('площадь', r'\bплощадь(?:\s+здания)?\s*[:–-]?\s*[0-9][0-9 ,.]*\s*(?:м|m)\s*[²2](?![0-9])'),
    _field('вносимые изменения', r'\b(?:вносимые|предлагаемые)\s+изменения\s*[:–-]\s*\S[^;\n]{3,}'),
)

_CAD_LABEL = re.compile(
    r'\bкадастров(?:ый|ого)\s+(?:номер|№)\s*(?:'
    r'(?P<parcel>(?:земельного\s+)?участка)\b|'
    r'(?P<building>здания|сооружения|(?:капитального\s+)?объекта(?:\s+(?:капитального\s+строительства|недвижимости))?)\b)', re.I)
_CAD_NUMBER = re.compile(r'[0-9]{2}(?:\s*:\s*[0-9]{2})\s*:\s*[0-9]{1,10}\s*:\s*[0-9]{1,12}(?!\w|[.,]\d|\s*:)')
_DASH = re.compile(r'[-–—−]{1,3}(?=$|[\s;,.])')
_NOTE_HEADER = re.compile(r'\bпояснительная\s+записка\b', re.I)


def _cadastral_results(page: PageFacts, lines: list[str]) -> list[RuleResult]:
    entries: dict[str, set[tuple[str, str]]] = {'building': set(), 'parcel': set()}
    after_header = False
    for line in lines:
        if not after_header:
            header = _NOTE_HEADER.search(line)
            if not header:
                continue
            line = line[header.end():]
            after_header = True
        labels = list(_CAD_LABEL.finditer(line))
        for i, match in enumerate(labels):
            end = labels[i + 1].start() if i + 1 < len(labels) else len(line)
            tail = line[match.end():end].strip()
            # Descriptive clauses attach only to their own explicitly labelled field.
            if tail.startswith(','):
                tail = tail.partition(':')[2] if ':' in tail else ''
            tail = tail.removeprefix(':').strip()
            value = _CAD_NUMBER.match(tail)
            if not value and re.match(r'^[-–—−]\s*\d', tail):
                value = _CAD_NUMBER.match(tail[1:].lstrip())
            dash = _DASH.match(tail)
            if value:
                entry = ('value', re.sub(r'\s+', '', value[0]))
            elif dash:
                entry = ('dash', dash[0])
            elif not tail or tail.startswith(';'):
                entry = ('empty', '')
            else:
                entry = ('unclear', '')
            entries[match.lastgroup].add(entry)
    results = []
    for key, label in (('building', 'кадастровый номер объекта'), ('parcel', 'кадастровый номер участка')):
        values = entries[key]
        state, value = next(iter(values)) if len(values) == 1 else ('conflict' if values else 'no_label', '')
        if state == 'value':
            message = f'Распознано поле: {label}. Сведения не верифицированы.'
        elif state == 'dash':
            message = f'В поле «{label}» прочитан прочерк; применимость и оригинал нужно сверить.'
        elif state == 'empty':
            message = f'У поля «{label}» на строке метки нет читаемого значения; сверить оригинал.'
        elif state == 'conflict':
            message = f'В поле «{label}» прочитаны неоднозначные значения; сверить оригинал.'
        else:
            message = f'Не удалось подтвердить поле «{label}» по его собственной метке в записке.'
        results.append(RuleResult('note', Outcome.PASSED if state == 'value' else Outcome.NOT_CHECKED, message,
            Evidence(page.geometry.number, 1, f'{label}: {value}' if value else None)))
    return results


_SCALE = re.compile(r'(?<!\w)[мm]\s*[:.]?\s*1\s*:\s*([1-9][0-9]{0,5})\b', re.IGNORECASE)
_ELEVATIONS = (2, 3, 4, 8, 9, 10)


def _unique_sheet(pages: list[PageFacts], sheet: int) -> PageFacts | None:
    matches = [item for item in pages if item.sheet == sheet]
    return matches[0] if len(matches) == 1 else None


def check_declared_scales(pages: list[PageFacts]) -> list[RuleResult]:
    results = []
    for sheet in _ELEVATIONS:
        page = _unique_sheet(pages, sheet)
        evidence = Evidence(page.geometry.number if page else None, sheet)
        if page is None or page.kind != EXPECTED[sheet]:
            results.append(RuleResult('scale', Outcome.NOT_CHECKED,
                                     'Не сопоставлен однозначный чертёж фасада для проверки масштаба.', evidence))
            continue
        matches = set(_SCALE.findall(page.excerpt or ''))
        if len(matches) != 1:
            result = RuleResult('scale', Outcome.NOT_CHECKED,
                                'В штампе не найден единственный явно указанный масштаб фасада.', evidence)
        else:
            denominator = int(matches.pop())
            value = f'1:{denominator}'
            evidence = Evidence(page.geometry.number, sheet, value)
            if denominator == 200:
                result = RuleResult('scale', Outcome.PASSED,
                                    f'В штампе указан основной масштаб {value}; геометрический масштаб не измерялся.',
                                    evidence)
            elif not 100 <= denominator <= 250:
                result = RuleResult('scale', Outcome.FINDING,
                                    f'Масштаб фасада в штампе {value} вне диапазона 1:250–1:100.', evidence)
            else:
                result = RuleResult('scale', Outcome.NOT_CHECKED,
                                    f'Масштаб {value} в штампе: допустимость для этого вида требует сверки.', evidence)
        results.append(result)
    return results


def check_note_fields(pages: list[PageFacts]) -> list[RuleResult]:
    page = _unique_sheet(pages, 1)
    evidence = Evidence(page.geometry.number if page else None, 1)
    if page is None or (page.kind and page.kind != EXPECTED[1]) or page.text is None or not page.text.words:
        return [RuleResult('note', Outcome.NOT_CHECKED, 'Лист общих данных не сопоставлен или не читается.', evidence)]

    text = page.text
    words = [word for word in text.words if word.x0 >= text.width * .45
             and text.height * .35 <= word.y0 < text.height * .86]
    region = ' '.join(word.text for word in words)
    header = _NOTE_HEADER.search(region)
    if header is None:
        return [RuleResult('note', Outcome.NOT_CHECKED,
                           'Заголовок пояснительной записки в ожидаемой области не распознан.', evidence)]
    contents = region[header.end():]
    results = []
    for field in _NOTE_FIELDS:
        match = field.pattern.search(contents)
        if match is not None:
            results.append(RuleResult('note', Outcome.PASSED, f'Распознано поле: {field.name}. Сведения не верифицированы.',
                                      Evidence(evidence.page, 1, match.group()[:160])))
        else:
            results.append(RuleResult('note', Outcome.NOT_CHECKED,
                                      f'Не удалось подтвердить поле «{field.name}» в текстовой области записки.', evidence))
    # Reconstruct physical lines: an arbitrary number elsewhere in the note is not a field value.
    lines = []
    tolerance = .45 * median((word.y1 - word.y0 for word in words))
    for word in sorted(words, key=lambda w: (w.y0, w.x0)):
        if not lines or word.y0 - lines[-1][0].y0 > tolerance:
            lines.append([])
        lines[-1].append(word)
    cad_lines = [line for row in lines for line in ' '.join(
        word.text for word in sorted(row, key=lambda w: w.x0)).splitlines()]
    return results + _cadastral_results(page, cad_lines)


def check_stamp_labels(pages: list[PageFacts]) -> list[RuleResult]:
    page = _unique_sheet(pages, 1)
    evidence = Evidence(page.geometry.number if page else None, 1)
    if page is None or page.text is None:
        return [RuleResult('stamp_labels', Outcome.NOT_CHECKED, 'Лист общих данных не сопоставлен или не читается.', evidence)]
    words = {word.text.casefold().strip(':.;') for word in page.text.words
             if word.y0 >= page.text.height * .86 and word.x0 >= page.text.width * .46}
    labels = ('Выполнил', 'Проверил')
    if any(label.casefold() not in words for label in labels):
        return [RuleResult('stamp_labels', Outcome.NOT_CHECKED,
                           'Не удалось подтвердить обе метки штампа по текстовому слою.', evidence)]
    return [RuleResult('stamp_labels', Outcome.PASSED,
                       'Найдены метки строк «Выполнил» и «Проверил». Их наличие не доказывает наличие подписей.',
                       Evidence(evidence.page, 1, 'Выполнил / Проверил'))]
