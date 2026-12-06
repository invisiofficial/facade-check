import re

from facade_check.domain.models import Evidence, ObjectCard, Outcome, PageFacts, RuleResult
from facade_check.rules.sheets import EXPECTED, SHEET_ID, sheet_id


_ASSIGNMENTS = {**dict.fromkeys(range(2, 5), 14), **dict.fromkeys(range(5, 8), 15),
                **dict.fromkeys(range(8, 11), 16), **dict.fromkeys(range(11, 14), 17)}
_REF = re.compile(rf'(?:смотреть\s+совместно\s+с\s+листом|см\.?\s+лист)\s*(?:№|N)?\s*({SHEET_ID})(?!\w|\.\d)', re.I)
_FILM = re.compile(r'\bдекоративная\s+пл[её]нка\s+на\s+поверхности\s+остекления'
                   r'(?:\s+|\s*[-–—:]\s*)запрещена\b', re.I)
_CADASTRAL = re.compile(
    r'\bкадастров\w*\s*(?:номер|№)\s*(?:земельного\s+)?участка'
    r'(?:\s*[,–—-]\s*(?:(?!\b(?:кадастров\w*|номер)\b)[^:;.!?]){1,100}:|\s*[:№–—-]?)'
    r'\s*([0-9]{2}:[0-9]{2}:[0-9]{1,10}:[0-9]{1,12})\b', re.I,
)



def _single(pages: list[PageFacts], sheet: int) -> PageFacts | None:
    candidates = [page for page in pages if page.sheet == sheet]
    return candidates[0] if len(candidates) == 1 else None


def check_film_note(page: PageFacts) -> RuleResult:
    body = ' '.join(page.text.text.split()) if page.text else ''
    match = _FILM.search(body)
    return RuleResult('decorative_film', Outcome.PASSED if match else Outcome.NOT_CHECKED,
                      'Найдена обязательная надпись.' if match else
                      'Надпись не найдена в извлечённом тексте; сверить её наличие на оригинале листа.',
                      Evidence(page.geometry.number, page.sheet, match[0] if match else None))


def check_annex(pages: list[PageFacts], card: ObjectCard, *,
                visual_film_pages: frozenset[int] = frozenset()) -> list[RuleResult]:
    results = []
    for sheet, target in _ASSIGNMENTS.items():
        page = _single(pages, sheet)
        if page is None or (page.kind is not None and page.kind != EXPECTED[sheet]):
            continue
        body = ' '.join(page.text.text.split()) if page.text else ''
        references = {sheet_id(match) for match in _REF.findall(body)}
        evidence = Evidence(page.geometry.number, sheet, ', '.join(sorted(map(str, references))) or None)
        if target in references and len(references) == 1:
            result = RuleResult('sheet_references', Outcome.PASSED, f'Найдена текстовая ссылка на лист {target}; позиции и наличие целевого листа этим не подтверждены.', evidence)
        else:
            result = RuleResult('sheet_references', Outcome.NOT_CHECKED,
                                f'Не подтверждена однозначная ссылка на лист {target}.', evidence)
        results.append(result)
        if sheet in {11, 12, 13} and page.geometry.number not in visual_film_pages:
            results.append(check_film_note(page))
    page = _single(pages, 1)
    if page and page.text and page.kind == EXPECTED[1]:
        matches = set(_CADASTRAL.findall(' '.join(page.text.text.split())))
        if len(matches) == 1:
            value = next(iter(matches))
            outcome = Outcome.PASSED if value == card.cadastral_number else Outcome.FINDING
            results.append(RuleResult('parcel_consistency', outcome,
                f'Номер участка в документе: {value}; в карточке: {card.cadastral_number}. Проверка ЕГРН не выполнялась.',
                Evidence(page.geometry.number, 1, value)))
        else:
            results.append(RuleResult('parcel_consistency', Outcome.NOT_CHECKED,
                'Не найден единственный номер, явно обозначенный как кадастровый номер участка.',
                Evidence(page.geometry.number, 1)))
    return results
