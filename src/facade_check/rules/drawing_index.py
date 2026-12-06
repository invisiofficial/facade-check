"""Compare explicitly captioned axes in the drawing index and the actual stamp."""
from collections import defaultdict
import re
from statistics import median

from facade_check.domain.models import Evidence, Outcome, PageFacts, RuleResult, Word
from facade_check.rules.sheets import EXPECTED, SHEET_ID, identify_kind, sheet_id

_INDEX = re.compile(r'\bведомость\s+(?:чертежей|листов)\b', re.I)
_AXIS = r'(?:[а-яёa-z]|[0-9]{1,3}[а-яёa-z]?)'
_PAIR = rf'({_AXIS})\s*[-–—−]\s*({_AXIS})'
_AXES = re.compile(rf'\bв\s+осях\s+({_PAIR}(?:\s*[,;]\s*{_PAIR})*)(?!\w|[.\-/]\d)', re.I)
_DRAWING_KINDS = frozenset(EXPECTED[n] for n in range(2, 14))


def _axis_pairs(caption: str) -> frozenset[tuple[str, str]]:
    matches = list(_AXES.finditer(caption.casefold()))
    if len(matches) != 1:
        return frozenset()
    match = matches[0]
    # Do not parse a simple prefix of a complex axis designation or a damaged suffix.
    if re.match(r'\s*(?:[-–—−/]\s*\w|[.,;]\s*\d|[.,;]\s*[a-zа-яё]\s*[-–—−])', caption[match.end():], re.I):
        return frozenset()
    return frozenset(re.findall(_PAIR, match.group(1)))


def _table_rows(page: PageFacts) -> dict[int | str, list[str]]:
    text = page.text
    if not text or text.source not in {'pdf_text', 'hybrid'}:
        return {}
    # For mixed text use only the original pass, not an OCR-reconstructed table.
    words = (page.native_text or text).words
    if text.source == 'hybrid' and page.native_text is None:
        return {}
    # The profile describes the index on the left of the general-data sheet.
    left = [w for w in words if w.x0 < text.width * .50 and w.y0 < text.height * .83]
    if not left:
        return {}
    h = median(w.y1 - w.y0 for w in left)
    if h <= 0:
        return {}
    lines: list[list[Word]] = []
    for w in sorted(left, key=lambda w: (w.y0, w.x0)):
        if not lines or w.y0 - lines[-1][0].y0 > .45 * h:
            lines.append([])
        lines[-1].append(w)
    header: tuple[float, float, float] | None = None
    rows: dict[int | str, list[str]] = defaultdict(list)
    title_y = None
    for line in lines:
        line.sort(key=lambda w: w.x0)
        y = line[0].y0
        phrase = ' '.join(w.text for w in line)
        if _INDEX.search(phrase):
            if title_y is not None:
                return {}  # competing index headings
            title_y = y
        if title_y is None:
            continue
        if header is None and y <= title_y + 10 * h:
            n = [w for w in left if abs(w.y0 - y) <= 2 * h and w.text.casefold().strip(':.') in {'№', 'лист', 'листа'}]
            names = [w for w in left if abs(w.y0 - y) <= 2 * h and w.text.casefold().strip(':.') == 'наименование']
            if n and len(names) == 1:
                number = min(n, key=lambda w: w.x0)
                if number.x1 < names[0].x0:
                    header = ((number.x0 + number.x1) / 2, max(number.y0, names[0].y0), number.x1)
        if header is None or y <= header[1] + h:
            continue
        number = line[0]
        if abs((number.x0 + number.x1) / 2 - header[0]) > 2 * h or not re.fullmatch(SHEET_ID, number.text):
            continue
        caption = ' '.join(w.text for w in line[1:] if w.x0 > header[2])
        rows[sheet_id(number.text)].append(caption)
    return rows


def check_index_axes(pages: list[PageFacts]) -> list[RuleResult]:
    indexes = [p for p in pages if p.sheet == 1]
    if len(indexes) != 1 or indexes[0].kind != EXPECTED[1] or indexes[0].identity_source != 'pdf_text':
        return []
    index = indexes[0]
    rows = _table_rows(index)
    by_sheet: dict[int | str, list[PageFacts]] = defaultdict(list)
    for page in pages:
        if page.sheet is not None:
            by_sheet[page.sheet].append(page)
    results = []
    for sheet, captions in rows.items():
        matches = by_sheet.get(sheet, [])
        if len(captions) != 1 or len(matches) != 1:
            continue
        page = matches[0]
        if (page.kind not in _DRAWING_KINDS or not page.identity_from_stamp or page.identity_source != 'pdf_text'
                or not page.excerpt or identify_kind(captions[0], 'pdf_text') != page.kind):
            continue
        index_axes, stamp_axes = _axis_pairs(captions[0]), _axis_pairs(page.excerpt)
        if not index_axes or len(index_axes) != len(stamp_axes) or index_axes == stamp_axes:
            continue
        n, m = index.geometry.number, page.geometry.number
        results.append(RuleResult('completeness', Outcome.FINDING,
            f'Обозначения осей листа {sheet} не совпадают: ведомость на стр. {n}, штамп на стр. {m}. '
            'Проверены надписи, а не геометрия фасада.',
            Evidence(m, sheet, f'Ведомость, стр. {n}: {captions[0][:250]}\nШтамп, стр. {m}: {page.excerpt[:250]}',
                     source='pdf_text')))
    return results
