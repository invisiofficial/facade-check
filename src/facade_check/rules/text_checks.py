from dataclasses import dataclass
import re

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
    _field('кадастровый номер', r'\b[0-9]{2}:[0-9]{2}:[0-9]{1,10}:[0-9]{1,12}\b'),
    _field(
        'этажность',
        r'\bэтажность\s*[:–—−-]?\s*[0-9]+'
        r'(?:[^\S\r\n]*[–—−‐‑‒-][^\S\r\n]*[0-9]+(?![0-9]|[:.,][0-9]))?\b',
    ),
    _field('объём', r'\bобъ[её]м\s*[:–-]?\s*[0-9][0-9 ,.]*\s*(?:м|m)\s*[³3](?![0-9])'),
    _field('площадь', r'\bплощадь(?:\s+здания)?\s*[:–-]?\s*[0-9][0-9 ,.]*\s*(?:м|m)\s*[²2](?![0-9])'),
    _field('вносимые изменения', r'\b(?:вносимые|предлагаемые)\s+изменения\s*[:–-]\s*\S[^;\n]{3,}'),
)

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
    if page is None or page.text is None or not page.text.words:
        return [RuleResult('note', Outcome.NOT_CHECKED, 'Лист общих данных не сопоставлен или не читается.', evidence)]

    text = page.text
    words = [word for word in text.words if word.x0 >= text.width * .45
             and text.height * .35 <= word.y0 < text.height * .86]
    region = ' '.join(word.text for word in words)
    header = re.search(r'\bпояснительная\s+записка\b', region, re.IGNORECASE)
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
    return results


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
