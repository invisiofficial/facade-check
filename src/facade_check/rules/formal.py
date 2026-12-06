from __future__ import annotations

import calendar
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
import math
import re

from facade_check.domain.models import Evidence, FontSpan, ImageOccurrence, Outcome, PageFacts, PageMetadata, RuleResult, Word
from facade_check.rules.sheets import EXPECTED

_SUBSET_PREFIX_RE = re.compile(r'^(?:[A-Z]{6}\+)+')
_WHITESPACE_RE = re.compile(r'\s+')
_UNKNOWN_FONT_TOKENS = frozenset({'', '-', 'unknown', 'n/a', 'na', 'none', 'null', 'type3'})
_ARIAL_BASE_RE = re.compile(r'^arial(?:book|cyr)?(?:bold|italic|bolditalic|regular)?(?:mt)?$')

_HEADING_RE = re.compile(
    r'^(?:паспорт\s+фасадов|титульный\s+лист|пояснительная\s+записка|общие\s+данные|'
    r'ведомость\b|экспликация\b|содержание\b|фотофиксация\b|'
    r'3[дd]\s*[-–]?\s*визуализац\w*|тр[её]хмерн\w*\s+визуализац\w*|'
    r'архитектурное\s+освещение\b|ситуационн\w*\s+(?:план(?:\s*[-–—]\s*схема)?|схема)\b|'
    r'схема\s+(?:существующего|перспективного)\s+размещения\b|'
    r'(?:существующее|перспективное)\s+архитектурно)',
    re.IGNORECASE,
)
_EXPLANATORY_RE = re.compile(
    r'^(?:примечани[ея]|условные\s+обозначения)\b|'
    r'\b(?:главн\w+\s+фасад|дворов\w+\s+фасад|боков\w+\s+фасад|торцев\w+\s+фасад|'
    r'фасад\s+[а-яёa-z0-9]|кровля|год\s+постройки|этажност|кадастров\w+\s+номер|'
    r'вносимые\s+изменения|предлагаемые\s+изменения|основание\s*[:–-])',
    re.IGNORECASE,
)
_TABLE_HINT_RE = re.compile(
    r'^(?:лист|наименование|примечание|поз\.|№\s*п/?п|элемент\s+фасада|цвет|ral|ncs)\b',
    re.IGNORECASE,
)

_SITUATION_HEADER_RE = re.compile(
    r'^\s*ситуационн\w*\s+(?:план(?:\s*[-–—]\s*схема)?|схема)\b',
    re.IGNORECASE,
)
_SITUATION_CAPTION_RE = re.compile(
    r'ситуационн\w*\s+(?:план(?:\s*[-–—]\s*схема)?|схема)[^;\n]{0,100}?'
    r'(?:масштаб\s*[:.]?\s*|(?<!\w)[мm]\s*[:.]?\s*|\(\s*)?'
    r'1\s*:\s*([1-9][0-9]{1,5})\b', re.IGNORECASE,
)
_SCALE_VALUE_RE = re.compile(r'(?<![\d:])1\s*:\s*([1-9][0-9]{1,5})\b')
_EXPLICIT_SCALE_LINE_RE = re.compile(
    r'^\s*\(?\s*(?:масштаб|[мm](?![а-яёa-z]))\s*[:.\-–—]?\s*\(?\s*'
    r'1\s*:\s*[1-9][0-9]{1,5}'
    r'(?:\s*[/,;]\s*(?:(?:масштаб|[мm](?![а-яёa-z]))\s*[:.\-–—]?\s*)?1\s*:\s*[1-9][0-9]{1,5})*'
    r'\s*\)?\s*\.?\s*$',
    re.IGNORECASE,
)

_PHOTO_HEADING_ONLY_RE = re.compile(
    r'^(?:фотофиксац\w*(?:\s+существующих\s+фасадов)?|лист\s+\d+)\.?$',
    re.IGNORECASE,
)
_PHOTO_CAPTION_CUE_RE = re.compile(
    r'\b(?:фасад\w*|кровл\w*|ул\.|улиц\w*|пр\.|пр-кт|просп\w*|пер\.|переул\w*|пл\.|площад\w*|'
    r'фото\w*|ракурс\w*|вид\b|съемк\w*|съёмк\w*|снят\w*|главн\w*|дворов\w*|боков\w*|торцев\w*)\b',
    re.IGNORECASE,
)
_STAMP_LINE_RE = re.compile(
    r'\b(?:выполнил|проверил|нормоконтр|гип|гап|изм\.|кол\.уч|подп\.|лист\s+\d+)\b',
    re.IGNORECASE,
)

_DATE_DMY_DOT_RE = re.compile(r'(?<!\d)(?<!\d\.)(\d{1,2})\.(\d{2})\.((?:19|20)\d{2})(?!\.\d)(?!\d)')
_DATE_ISO_RE = re.compile(r'(?<!\d)((?:19|20)\d{2})-(\d{2})-(\d{2})(?!-\d)(?!\d)')
_DATE_SLASH_RE = re.compile(r'(?<!\d)(?<!\d/)(\d{1,2})/(\d{1,2})/((?:19|20)\d{2})(?!/\d)(?!\d)')
_RUSSIAN_MONTHS = {
    'января': 1, 'февраля': 2, 'марта': 3, 'апреля': 4, 'мая': 5, 'июня': 6,
    'июля': 7, 'августа': 8, 'сентября': 9, 'октября': 10, 'ноября': 11, 'декабря': 12,
}
_DATE_TEXT_RE = re.compile(
    r'(?<!\d)(\d{1,2})\s+('
    + '|'.join(_RUSSIAN_MONTHS)
    + r')\s+((?:19|20)\d{2})(?:\s*г\.?)?(?!\d)',
    re.IGNORECASE,
)
_AMBIGUOUS_DATE_RE = re.compile(
    r'(?:'
    r'(?<!\d)(?<!\d\.)\d{2}\.(?:19|20)\d{2}(?!\.\d)(?!\d)|'
    r'(?<!\d)(?<!\d\.)\d{1,2}\.\d{2}\.\d{2}(?!\.\d)(?!\d)|'
    r'(?<!\d)(?<!\d\.)\d{2}\.\d{2}(?!\.\d)(?!\d)|'
    r'\b(?:январ[ьяе]|феврал[ьяе]|март[ае]?|апрел[ьяе]|ма[йяе]|июн[ьяе]|'
    r'июл[ьяе]|август[ае]?|сентябр[ьяе]|октябр[ьяе]|ноябр[ьяе]|декабр[ьяе])\s+(?:19|20)\d{2}\b|'
    r'(?<!\d)(?:199\d|20\d{2})\s*г(?:ода|\.)?'
    r')',
    re.IGNORECASE,
)

_AUXILIARY_IMAGE_KINDS = frozenset({'mask', 'smask', 'stencil'})
_TABLE_SHEETS = frozenset({14, 15, 16, 17})
_ROLE_LABELS = {
    'heading': 'заголовок',
    'table': 'текст таблицы',
    'explanatory': 'пояснительная надпись',
}


@dataclass(frozen=True, slots=True)
class _DateMatch:
    dates: tuple[date, ...]
    ambiguous: bool


def _unique_sheet(pages: list[PageFacts], sheet: int) -> tuple[PageFacts | None, bool]:
    matches = [page for page in pages if page.sheet == sheet]
    if len(matches) == 1:
        return matches[0], False
    return None, len(matches) > 1


def _intersect_outcomes(reg_outcome: Outcome, inst_outcome: Outcome) -> Outcome:
    return reg_outcome if reg_outcome == inst_outcome else Outcome.NOT_CHECKED


def _in_stamp_mm(x_mm: float | None, y_mm: float | None, w_mm: float, h_mm: float) -> bool:
    return (
        x_mm is not None
        and y_mm is not None
        and w_mm > 0
        and h_mm > 0
        and x_mm >= w_mm * 0.46
        and y_mm >= h_mm * 0.86
    )


def _in_stamp_px(x0: float, y0: float, width: float, height: float) -> bool:
    return width > 0 and height > 0 and x0 >= width * 0.46 and y0 >= height * 0.86


def _normalize_font(family: str | None) -> str:
    if family is None:
        return 'unknown'
    cleaned = _WHITESPACE_RE.sub(' ', family.strip())
    if cleaned.startswith('/'):
        cleaned = cleaned[1:].strip()
    cleaned = _SUBSET_PREFIX_RE.sub('', cleaned).strip()
    if cleaned.lower() in _UNKNOWN_FONT_TOKENS or cleaned.lower().startswith('cidfont+'):
        return 'unknown'
    return cleaned


def _classify_font_family(family: str | None) -> tuple[str, str]:
    normalized = _normalize_font(family)
    if normalized == 'unknown':
        return 'unknown', normalized
    compact = re.sub(r'[\s\-_]+', '', normalized.lower())
    if compact.startswith('arialnarrow'):
        return 'arial_narrow', normalized
    if _ARIAL_BASE_RE.fullmatch(compact):
        return 'arial', normalized
    return 'other', normalized


def _classify_span_role(page: PageFacts, span: FontSpan, w_mm: float, h_mm: float) -> str:
    text = span.text.strip()
    if page.sheet == 0:
        return 'heading' if re.fullmatch(r'паспорт\s+фасад(?:а|ов)[.!]?', text, re.I) else 'unclassified'

    has_coords = span.x_mm is not None and span.y_mm is not None and w_mm > 0 and h_mm > 0
    if _in_stamp_mm(span.x_mm, span.y_mm, w_mm, h_mm):
        return 'table' if page.sheet is not None and not page.identity_conflicted else 'unclassified'

    if _HEADING_RE.match(text) and (not has_coords or span.y_mm < h_mm * .20 or
                                     re.fullmatch(r'пояснительная\s+записка', text, re.I)):
        return 'heading'

    if page.sheet == 1 and has_coords:
        in_note_box = span.x_mm >= w_mm * 0.45 and h_mm * 0.35 <= span.y_mm < h_mm * 0.86
        if in_note_box:
            return 'explanatory'
        if span.x_mm < w_mm * 0.45 and span.y_mm >= h_mm * 0.08:
            return 'table'

    if page.sheet in _TABLE_SHEETS and has_coords and (page.kind is None or page.kind == EXPECTED[page.sheet]):
        if re.match(r'^примечани[ея]\b', text, re.IGNORECASE):
            return 'explanatory'
        return 'table'

    if _TABLE_HINT_RE.match(text) and page.sheet in _TABLE_SHEETS:
        return 'table'

    if page.sheet == 18 and (page.kind is None or page.kind == EXPECTED[18]):
        if _PHOTO_CAPTION_CUE_RE.search(text) or _DATE_DMY_DOT_RE.search(text) or _DATE_ISO_RE.search(text):
            return 'explanatory'

    if _EXPLANATORY_RE.match(text):
        return 'explanatory'

    return 'unclassified'


def _check_fonts(pages: list[PageFacts], metadata: Mapping[int, PageMetadata]) -> RuleResult:
    if not pages:
        return RuleResult('fonts', Outcome.NOT_CHECKED, 'Нет страниц для проверки шрифтов.')

    violations: list[tuple[int, int | str | None, str, str, float, str]] = []
    unknown_reasons: list[str] = []
    checked_count = 0

    for page in pages:
        pnum = page.geometry.number
        meta = metadata.get(pnum)
        if meta is None:
            unknown_reasons.append(f'нет метаданных шрифтов для стр. {pnum}')
            continue

        spans = [span for span in meta.fonts if span.text.strip()]
        if not spans:
            unknown_reasons.append(f'отсутствует текстовый слой шрифтов на стр. {pnum}')
            continue

        w_mm = meta.geometry.width_mm or page.geometry.width_mm
        h_mm = meta.geometry.height_mm or page.geometry.height_mm

        for span in spans:
            role = _classify_span_role(page, span, w_mm, h_mm)
            if role == 'unclassified':
                unknown_reasons.append(f'не удалось надёжно классифицировать роль текста на стр. {pnum}')
                continue

            family_kind, family_name = _classify_font_family(span.family)
            size_pt = span.size_pt
            if family_kind == 'unknown' or size_pt is None or not math.isfinite(size_pt) or size_pt <= 0:
                unknown_reasons.append(f'неизвестный шрифт или кегль на стр. {pnum}')
                continue

            checked_count += 1
            if role == 'heading':
                valid = family_kind == 'arial' and abs(size_pt - 14.0) <= 0.25
            elif role == 'table':
                valid = family_kind in {'arial', 'arial_narrow'} and 7.9 <= size_pt <= 12.1
            else:
                valid = family_kind == 'arial' and 9.9 <= size_pt <= 12.1

            if not valid:
                violations.append((pnum, page.sheet, role, family_name, size_pt, span.text.strip()))

    if violations:
        pnum, sheet, role, family_name, size_pt, snippet = violations[0]
        size_display = f'{size_pt:.1f}'.replace('.', ',')
        quote = f'{_ROLE_LABELS[role]}: {family_name}, около {size_display} pt («{snippet[:60]}»)'
        expected = {
            'heading': 'Arial / Arial Book, 14 pt',
            'table': 'Arial / Arial Narrow, 8–12 pt',
            'explanatory': 'Arial, 10–12 pt',
        }[role]
        return RuleResult(
            'fonts',
            Outcome.FINDING,
            f'Пример несоответствия шрифта или кегля по метаданным PDF: {quote}. '
            f'Требуется {expected}. Непривязанные к роли фрагменты не оценивались.',
            Evidence(pnum, sheet, quote),
        )

    if unknown_reasons or checked_count == 0:
        detail = '; '.join(dict.fromkeys(unknown_reasons[:3])) or 'не обнаружены проверяемые фрагменты текста'
        return RuleResult(
            'fonts',
            Outcome.NOT_CHECKED,
            f'Шрифты не могут быть подтверждены полностью: {detail}.',
        )

    return RuleResult(
        'fonts',
        Outcome.PASSED,
        f'Проверено текстовых фрагментов: {checked_count}; шрифты и кегли соответствуют ролям по п. 2.1 Регламента.',
    )


@dataclass(frozen=True, slots=True)
class _PositionedLine:
    text: str
    x0: float
    y0: float
    x1: float
    y1: float


def _is_situation_caption_header(line: str) -> bool:
    return bool(_SITUATION_HEADER_RE.match(line)) and ';' not in line


def _explicit_scale_denominators(line: str) -> set[int]:
    if not _EXPLICIT_SCALE_LINE_RE.match(line):
        return set()
    return {int(d) for d in _SCALE_VALUE_RE.findall(line)}


def _caption_denominators(lines: list[str]) -> set[int]:
    denoms = set()
    for line in lines:
        match = _SITUATION_CAPTION_RE.search(line)
        if match:
            denoms.add(int(match[1]))
            # Keep other scales explicitly listed in the same caption, not elsewhere on the sheet.
            suffix = re.match(r'(?:\s*[/,;]\s*1\s*:\s*[1-9][0-9]{1,5}\b)+', line[match.end():])
            if suffix:
                denoms.update(map(int, _SCALE_VALUE_RE.findall(suffix[0])))
    return denoms


def _line_box(run: list[Word]) -> _PositionedLine:
    return _PositionedLine(' '.join(w.text for w in run),
                           min(w.x0 for w in run), min(w.y0 for w in run),
                           max(w.x1 for w in run), max(w.y1 for w in run))


def _positioned_line_boxes(words: list[Word], width: float) -> list[_PositionedLine]:
    rows: list[list[Word]] = []
    for word in sorted(words, key=lambda w: (w.y0, w.x0)):
        if not rows or abs(word.y0 - rows[-1][0].y0) > max(2, (word.y1 - word.y0) * .4):
            rows.append([])
        rows[-1].append(word)
    lines: list[_PositionedLine] = []
    for row in rows:
        run: list[Word] = []
        right = None
        for word in sorted(row, key=lambda w: w.x0):
            if right is not None and word.x0 - right > width * .035:
                lines.append(_line_box(run))
                run = []
            run.append(word)
            right = word.x1
        lines.append(_line_box(run))
    return lines


def _horiz_overlap(a_x0: float, a_x1: float, b_x0: float, b_x1: float) -> float:
    return min(a_x1, b_x1) - max(a_x0, b_x0)


def _same_column_boxes(a: _PositionedLine, b: _PositionedLine) -> bool:
    a_w = a.x1 - a.x0
    b_w = b.x1 - b.x0
    if a_w <= 0 or b_w <= 0:
        return False
    return _horiz_overlap(a.x0, a.x1, b.x0, b.x1) >= min(a_w, b_w) * 0.25


def _paired_line_box_denominators(lines: list[_PositionedLine], height: float) -> set[int]:
    denoms: set[int] = set()
    ordered = sorted(lines, key=lambda item: (item.y0, item.x0))
    for i, cap in enumerate(ordered):
        if not _is_situation_caption_header(cap.text) or _STAMP_LINE_RE.search(cap.text):
            continue
        cap_h = max(1.0, cap.y1 - cap.y0)
        for j in range(i + 1, len(ordered)):
            cand = ordered[j]
            cand_h = max(1.0, cand.y1 - cand.y0)
            line_h = max(cap_h, cand_h)
            if height > 0 and cand.y0 - cap.y0 > height * .10:
                break
            if cand.y0 - cap.y1 > max(line_h * 1.5, 6.0):
                continue
            if cand.y0 <= cap.y0 or cand.y1 <= cap.y1 or cand.y0 - cap.y0 < min(cap_h, cand_h) * 0.4:
                continue
            scale_denoms = _explicit_scale_denominators(cand.text)
            if not scale_denoms or _STAMP_LINE_RE.search(cand.text):
                continue
            if not _same_column_boxes(cap, cand):
                continue
            col_x0 = min(cap.x0, cand.x0)
            col_x1 = max(cap.x1, cand.x1)
            col_w = max(1.0, col_x1 - col_x0)
            blocked = any(
                cap.y0 < mid.y0 < cand.y0
                and not _EXPLICIT_SCALE_LINE_RE.match(mid.text)
                and abs(mid.y0 - cap.y0) > min(cap_h, max(1.0, mid.y1 - mid.y0)) * 0.4
                and abs(cand.y0 - mid.y0) > min(cand_h, max(1.0, mid.y1 - mid.y0)) * 0.4
                and _horiz_overlap(col_x0, col_x1, mid.x0, mid.x1) >= min(col_w, max(1.0, mid.x1 - mid.x0)) * 0.15
                for mid in ordered[i + 1:j]
            )
            if not blocked:
                denoms.update(scale_denoms)
    return denoms


def _extract_situation_scales(page: PageFacts, meta: PageMetadata | None) -> tuple[set[int], bool]:
    text = page.text
    lines: list[str] = []
    denoms: set[int] = set()
    if text and text.words:
        words = [w for w in text.words if not _in_stamp_px(w.x0, w.y0, text.width, text.height)]
        boxes = _positioned_line_boxes(words, text.width)
        lines.extend(box.text for box in boxes)
        denoms.update(_paired_line_box_denominators(boxes, text.height))
    elif text:
        lines.extend(line for line in text.text.splitlines() if not _STAMP_LINE_RE.search(line))
    if meta:
        w_mm = meta.geometry.width_mm or page.geometry.width_mm
        h_mm = meta.geometry.height_mm or page.geometry.height_mm
        lines.extend(s.text for s in meta.fonts if not _in_stamp_mm(s.x_mm, s.y_mm, w_mm, h_mm))
    denoms.update(_caption_denominators(lines))
    return denoms, bool(lines)


def _check_situation_scale(pages: list[PageFacts], metadata: Mapping[int, PageMetadata]) -> RuleResult:
    page, duplicated = _unique_sheet(pages, 1)
    if duplicated:
        return RuleResult(
            'situation_scale',
            Outcome.NOT_CHECKED,
            'Найдено несколько листов общих данных; масштаб ситуационного плана не проверен.',
            Evidence(None, 1),
        )
    if page is None:
        return RuleResult(
            'situation_scale',
            Outcome.NOT_CHECKED,
            'Лист общих данных не сопоставлен; масштаб ситуационного плана не проверен.',
            Evidence(None, 1),
        )
    evidence = Evidence(page.geometry.number, 1)
    if page.kind is not None and page.kind != EXPECTED[1]:
        return RuleResult(
            'situation_scale',
            Outcome.NOT_CHECKED,
            'Назначение листа 1 не совпадает с «Общие данные»; масштаб ситуационного плана не проверен.',
            evidence,
        )

    denoms, readable = _extract_situation_scales(page, metadata.get(page.geometry.number))
    if not readable:
        return RuleResult(
            'situation_scale',
            Outcome.NOT_CHECKED,
            'Текстовый слой листа общих данных не читается; масштаб ситуационного плана не проверен.',
            evidence,
        )
    if not denoms:
        return RuleResult(
            'situation_scale',
            Outcome.NOT_CHECKED,
            'Масштаб в подписи ситуационного плана не обнаружен (штамп чертежа не используется).',
            evidence,
        )
    if len(denoms) > 1:
        listed = ', '.join(f'1:{d}' for d in sorted(denoms))
        return RuleResult(
            'situation_scale',
            Outcome.NOT_CHECKED,
            f'Найдено несколько различных масштабов ситуационного плана ({listed}); требуется проверка.',
            Evidence(page.geometry.number, 1, listed),
        )

    denom = next(iter(denoms))
    value = f'1:{denom}'
    evidence = Evidence(page.geometry.number, 1, value)

    reg_outcome = Outcome.PASSED if 2000 <= denom <= 5000 else Outcome.FINDING
    inst_outcome = Outcome.PASSED if 1000 <= denom <= 2000 else Outcome.FINDING
    outcome = _intersect_outcomes(reg_outcome, inst_outcome)

    if outcome == Outcome.PASSED:
        return RuleResult(
            'situation_scale',
            Outcome.PASSED,
            f'Масштаб ситуационного плана {value} соответствует и Регламенту (1:2000–1:5000), и Инструкции № 2 (1:1000–1:2000).',
            evidence,
        )
    if outcome == Outcome.FINDING:
        return RuleResult(
            'situation_scale',
            Outcome.FINDING,
            f'Масштаб ситуационного плана {value} нарушает и Регламент (1:2000–1:5000), и Инструкцию № 2 (1:1000–1:2000).',
            evidence,
        )

    reg_desc = 'соответствует' if reg_outcome == Outcome.PASSED else 'не соответствует'
    inst_desc = 'соответствует' if inst_outcome == Outcome.PASSED else 'не соответствует'
    return RuleResult(
        'situation_scale',
        Outcome.NOT_CHECKED,
        f'Масштаб ситуационного плана {value}: расхождение правил — по Регламенту (1:2000–1:5000) {reg_desc}, '
        f'по Инструкции № 2 (1:1000–1:2000) {inst_desc}; приоритет не задан.',
        evidence,
    )


def _subtract_calendar_months(anchor: date, months: int) -> date:
    total = anchor.year * 12 + (anchor.month - 1) - months
    year, month_zero = divmod(total, 12)
    month = month_zero + 1
    day = min(anchor.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def _safe_date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _parse_segment_dates(segment: str) -> _DateMatch:
    found: list[date] = []
    consumed_spans: list[tuple[int, int]] = []
    ambiguous = False

    def overlaps_consumed(start: int, end: int) -> bool:
        return any(not (end <= cs or start >= ce) for cs, ce in consumed_spans)

    for m in _DATE_DMY_DOT_RE.finditer(segment):
        d = _safe_date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        if d is None:
            ambiguous = True
        else:
            found.append(d)
        consumed_spans.append(m.span())

    for m in _DATE_ISO_RE.finditer(segment):
        d = _safe_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if d is None:
            ambiguous = True
        else:
            found.append(d)
        consumed_spans.append(m.span())

    for m in _DATE_TEXT_RE.finditer(segment):
        month = _RUSSIAN_MONTHS[m.group(2).lower()]
        d = _safe_date(int(m.group(3)), month, int(m.group(1)))
        if d is None:
            ambiguous = True
        else:
            found.append(d)
        consumed_spans.append(m.span())

    for m in _DATE_SLASH_RE.finditer(segment):
        p1, p2, yr = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if p1 <= 12 and p2 <= 12 and p1 != p2:
            ambiguous = True
        else:
            d = _safe_date(yr, p2, p1)
            if d is None:
                ambiguous = True
            else:
                found.append(d)
        consumed_spans.append(m.span())

    for m in _AMBIGUOUS_DATE_RE.finditer(segment):
        if not overlaps_consumed(m.start(), m.end()):
            ambiguous = True

    return _DateMatch(tuple(found), ambiguous)


def _split_caption_segments(page: PageFacts, meta: PageMetadata | None) -> tuple[list[str], bool]:
    # Returns (non_stamp_segments, has_text_source)
    if page.text is not None and page.text.words:
        text = page.text
        words = [
            w for w in text.words
            if w.text.strip() and not _in_stamp_px(w.x0, w.y0, text.width, text.height)
        ]
        if not words:
            return [], False
        words.sort(key=lambda w: (round(w.y0, 1), w.x0))
        avg_h = sum(max(4.0, w.y1 - w.y0) for w in words) / len(words)
        gap_x = max(35.0, text.width * 0.06) if text.width > 0 else 45.0
        gap_y = max(6.0, avg_h * 0.8)

        groups: list[list[str]] = []
        current: list[str] = []
        prev = None
        for w in words:
            if prev is None:
                current = [w.text]
            elif abs(w.y0 - prev.y0) <= gap_y and (w.x0 - prev.x1) <= gap_x:
                current.append(w.text)
            else:
                groups.append(current)
                current = [w.text]
            prev = w
        if current:
            groups.append(current)
        return [' '.join(g) for g in groups], True

    if page.text is not None and page.text.text.strip():
        lines = [
            line.strip() for line in page.text.text.splitlines()
            if line.strip() and not _STAMP_LINE_RE.search(line)
        ]
        return lines, bool(lines)

    if meta is not None and meta.fonts:
        w_mm = meta.geometry.width_mm or page.geometry.width_mm
        h_mm = meta.geometry.height_mm or page.geometry.height_mm
        spans = [
            s for s in meta.fonts
            if s.text.strip()
            and not _in_stamp_mm(s.x_mm, s.y_mm, w_mm, h_mm)
            and not (s.x_mm is None and s.y_mm is None and _STAMP_LINE_RE.search(s.text))
        ]
        if not spans:
            return [], False
        return [s.text.strip() for s in spans], True

    return [], False


def _looks_like_sheet_scan(img: ImageOccurrence, page: PageFacts) -> bool:
    if not all((img.width_px, img.height_px, img.x_dpi, img.y_dpi,
                page.geometry.width_mm, page.geometry.height_mm)):
        return False
    ratios = (img.width_px * 25.4 / img.x_dpi / page.geometry.width_mm,
              img.height_px * 25.4 / img.y_dpi / page.geometry.height_mm)
    return min(ratios) >= .88


def _count_reliable_photos_on_sheet(page: PageFacts, meta: PageMetadata | None) -> int | None:
    if meta is None:
        return None
    candidates = [
        img for img in meta.images
        if img.kind not in _AUXILIARY_IMAGE_KINDS
        and img.kind == 'image'
        and not _looks_like_sheet_scan(img, page)
        and img.width_px is not None
        and img.height_px is not None
        and img.width_px > 0
        and img.height_px > 0
        and max(img.width_px, img.height_px) / min(img.width_px, img.height_px) <= 3.0
        and min(img.width_px, img.height_px) >= 250
        and max(img.width_px, img.height_px) >= 350
    ]
    return len(candidates)


def _check_photo_age(pages: list[PageFacts], metadata: Mapping[int, PageMetadata], as_of: date) -> RuleResult:
    page, duplicated = _unique_sheet(pages, 18)
    if duplicated:
        return RuleResult(
            'photo_age',
            Outcome.NOT_CHECKED,
            'Найдено несколько листов фотофиксации; актуальность фото не проверена.',
            Evidence(None, 18),
        )
    if page is None:
        return RuleResult(
            'photo_age',
            Outcome.NOT_CHECKED,
            'Лист фотофиксации (лист 18) не сопоставлен; актуальность фото не проверена.',
            Evidence(None, 18),
        )
    evidence = Evidence(page.geometry.number, 18)
    if page.kind is not None and page.kind != EXPECTED[18]:
        return RuleResult(
            'photo_age',
            Outcome.NOT_CHECKED,
            'Назначение листа 18 не совпадает с «Фотофиксация»; актуальность фото не проверена.',
            evidence,
        )

    meta = metadata.get(page.geometry.number)
    segments, readable = _split_caption_segments(page, meta)
    if not readable:
        return RuleResult(
            'photo_age',
            Outcome.NOT_CHECKED,
            'На листе фотофиксации отсутствует читаемый текстовый слой подписей.',
            evidence,
        )

    dated_captions: list[tuple[date, str]] = []
    undated_or_ambiguous_captions: list[str] = []
    unattached_or_ambiguous_dates = False

    for seg in segments:
        if _PHOTO_HEADING_ONLY_RE.match(seg.strip()):
            continue
        is_caption = bool(_PHOTO_CAPTION_CUE_RE.search(seg))
        parsed = _parse_segment_dates(seg)

        if is_caption:
            if parsed.ambiguous or len(parsed.dates) != 1:
                undated_or_ambiguous_captions.append(seg)
            else:
                dt = parsed.dates[0]
                if dt > as_of:
                    undated_or_ambiguous_captions.append(seg)
                else:
                    dated_captions.append((dt, seg))
        else:
            if parsed.dates or parsed.ambiguous:
                unattached_or_ambiguous_dates = True

    cutoff_6m = _subtract_calendar_months(as_of, 6)
    cutoff_3m = _subtract_calendar_months(as_of, 3)

    expired_6m = [(dt, seg) for dt, seg in dated_captions if dt < cutoff_6m]
    expired_3m = [(dt, seg) for dt, seg in dated_captions if dt < cutoff_3m]

    photo_count = _count_reliable_photos_on_sheet(page, meta)
    complete_coverage = (
        bool(dated_captions)
        and photo_count is not None
        and photo_count > 0
        and len(dated_captions) >= photo_count
        and not undated_or_ambiguous_captions
        and not unattached_or_ambiguous_dates
    )

    if expired_6m:
        reg_outcome = Outcome.FINDING
    elif complete_coverage:
        reg_outcome = Outcome.PASSED
    else:
        reg_outcome = Outcome.NOT_CHECKED

    if expired_3m:
        inst_outcome = Outcome.FINDING
    elif complete_coverage:
        inst_outcome = Outcome.PASSED
    else:
        inst_outcome = Outcome.NOT_CHECKED

    outcome = _intersect_outcomes(reg_outcome, inst_outcome)

    if outcome == Outcome.FINDING:
        oldest_dt, oldest_seg = min(expired_6m, key=lambda item: item[0])
        quote = f'{oldest_dt.strftime("%d.%m.%Y")} («{oldest_seg[:80]}»)'
        return RuleResult(
            'photo_age',
            Outcome.FINDING,
            f'Фотофиксация устарела на дату проверки {as_of.strftime("%d.%m.%Y")}: '
            f'дата в подписи к фото {oldest_dt.strftime("%d.%m.%Y")} старше порогов '
            f'Регламента (6 мес.) и Инструкции № 2 (3 мес.).',
            Evidence(page.geometry.number, 18, quote),
        )

    if outcome == Outcome.PASSED:
        oldest_dt = min(dt for dt, _ in dated_captions)
        return RuleResult(
            'photo_age',
            Outcome.PASSED,
            f'Проверено подписей с датой: {len(dated_captions)} (самая ранняя {oldest_dt.strftime("%d.%m.%Y")}); '
            f'актуальность соответствует и Регламенту (≤ 6 мес.), и Инструкции № 2 (≤ 3 мес.) от {as_of.strftime("%d.%m.%Y")}.',
            Evidence(page.geometry.number, 18, oldest_dt.strftime('%d.%m.%Y')),
        )

    if expired_3m and not expired_6m:
        oldest_dt, oldest_seg = min(expired_3m, key=lambda item: item[0])
        reg_state = 'соответствует (≤ 6 мес.)' if reg_outcome == Outcome.PASSED else 'не подтверждена полнота покрытия'
        return RuleResult(
            'photo_age',
            Outcome.NOT_CHECKED,
            f'Расхождение по актуальности фото ({oldest_dt.strftime("%d.%m.%Y")} от {as_of.strftime("%d.%m.%Y")}): '
            f'по Инструкции № 2 (≤ 3 мес.) фото старше порога, по Регламенту (≤ 6 мес.) — {reg_state}; '
            f'приоритет не задан.',
            Evidence(page.geometry.number, 18, f'{oldest_dt.strftime("%d.%m.%Y")} («{oldest_seg[:70]}»)'),
        )

    return RuleResult(
        'photo_age',
        Outcome.NOT_CHECKED,
        'Актуальность фотофиксации не подтверждена полностью: отсутствуют однозначные даты у всех фото и подписей.',
        evidence,
    )


def _classify_page_rasters(
    page: PageFacts, meta: PageMetadata, caption_count: int
) -> list[tuple[ImageOccurrence, str]]:
    images = meta.images
    if not images:
        return []

    sheet_valid = page.sheet in EXPECTED and page.kind == EXPECTED[page.sheet]

    photo_candidate_indices: set[int] = set()
    if page.sheet == 18 and sheet_valid and page.text and page.text.source != 'ocr':
        for idx, img in enumerate(images):
            if (
                img.kind == 'image'
                and not _looks_like_sheet_scan(img, page)
                and img.width_px is not None
                and img.height_px is not None
                and img.width_px > 0
                and img.height_px > 0
                and max(img.width_px, img.height_px) / min(img.width_px, img.height_px) <= 3.0
                and min(img.width_px, img.height_px) >= 250
                and max(img.width_px, img.height_px) >= 350
            ):
                photo_candidate_indices.add(idx)

    selected_photos: set[int] = set()
    if photo_candidate_indices:
        if caption_count > 0 and len(photo_candidate_indices) > caption_count:
            ranked = sorted(
                photo_candidate_indices,
                key=lambda idx: (images[idx].width_px or 0) * (images[idx].height_px or 0),
                reverse=True,
            )
            selected_photos = set(ranked[:caption_count])
        else:
            max_area = max(
                (images[idx].width_px or 0) * (images[idx].height_px or 0)
                for idx in photo_candidate_indices
            )
            for idx in photo_candidate_indices:
                area = (images[idx].width_px or 0) * (images[idx].height_px or 0)
                if max_area < 1000 * 1000 or area >= max_area * 0.15:
                    selected_photos.add(idx)

    classified: list[tuple[ImageOccurrence, str]] = []
    for idx, img in enumerate(images):
        if img.kind in _AUXILIARY_IMAGE_KINDS:
            classified.append((img, 'auxiliary'))
            continue
        if img.kind != 'image' or not sheet_valid:
            classified.append((img, 'unidentified'))
            continue
        if img.width_px is None or img.height_px is None or img.width_px <= 0 or img.height_px <= 0:
            classified.append((img, 'unidentified'))
            continue
        if page.sheet == 18:
            if idx in selected_photos:
                classified.append((img, 'photo'))
            else:
                classified.append((img, 'unidentified'))
            continue
        classified.append((img, 'raster_insert'))

    return classified


def _check_raster_quality(pages: list[PageFacts], metadata: Mapping[int, PageMetadata]) -> RuleResult:
    if not pages:
        return RuleResult('raster_quality', Outcome.NOT_CHECKED, 'Нет страниц для проверки качества растровых изображений.')

    findings: list[tuple[int, int | None, str]] = []
    uncertain: list[str] = []
    checked_count = 0

    for page in pages:
        pnum = page.geometry.number
        meta = metadata.get(pnum)
        if meta is None:
            uncertain.append(f'нет метаданных изображений для стр. {pnum}')
            continue

        caption_count = 0
        if page.sheet == 18:
            segments, readable = _split_caption_segments(page, meta)
            if readable:
                caption_count = sum(
                    1 for seg in segments
                    if not _PHOTO_HEADING_ONLY_RE.match(seg.strip()) and _PHOTO_CAPTION_CUE_RE.search(seg)
                )

        for img, purpose in _classify_page_rasters(page, meta, caption_count):
            if purpose == 'auxiliary':
                continue
            if purpose == 'unidentified':
                uncertain.append(f'не определено назначение или размеры растра на стр. {pnum}')
                continue

            if img.x_dpi is None or img.y_dpi is None or not math.isfinite(img.x_dpi) or not math.isfinite(img.y_dpi) or img.x_dpi <= 0 or img.y_dpi <= 0:
                uncertain.append(f'неизвестно разрешение DPI на стр. {pnum}')
                continue

            checked_count += 1
            min_dpi = min(img.x_dpi, img.y_dpi)
            w_px, h_px = img.width_px or 0, img.height_px or 0

            if purpose == 'photo':
                low_px = max(w_px, h_px) < 1920 or min(w_px, h_px) < 1080
                low_dpi = min_dpi < 300.0
                if low_px or low_dpi:
                    reasons = []
                    if low_px:
                        reasons.append(f'{w_px}×{h_px} px < 1920×1080')
                    if low_dpi:
                        reasons.append(f'{min_dpi:.0f} dpi < 300 dpi')
                    findings.append((pnum, page.sheet, f'Фото: {", ".join(reasons)}'))
            else:
                if min_dpi < 300.0:
                    findings.append((pnum, page.sheet, f'Растровая вставка ({w_px}×{h_px} px): {min_dpi:.0f} dpi < 300 dpi'))

    if findings:
        pnum, sheet, quote = findings[0]
        return RuleResult(
            'raster_quality',
            Outcome.FINDING,
            f'Недостаточное разрешение растровых изображений (выявлено: {len(findings)}): {quote}.',
            Evidence(pnum, sheet, quote),
        )

    if uncertain or checked_count == 0:
        detail = '; '.join(dict.fromkeys(uncertain[:3])) or 'не найдены растры с подтверждённым назначением'
        return RuleResult(
            'raster_quality',
            Outcome.NOT_CHECKED,
            f'Качество растровых изображений не подтверждено полностью: {detail}.',
        )

    return RuleResult(
        'raster_quality',
        Outcome.PASSED,
        f'Проверено растровых изображений: {checked_count}; разрешение и размер фотографий соответствуют требованиям.',
    )


def check_formal(
    pages: list[PageFacts],
    metadata: Mapping[int, PageMetadata],
    *,
    as_of: date,
    include_raster_quality: bool = False,
) -> list[RuleResult]:
    results = [
        _check_fonts(pages, metadata),
        _check_situation_scale(pages, metadata),
        _check_photo_age(pages, metadata, as_of),
    ]
    if include_raster_quality:
        results.append(_check_raster_quality(pages, metadata))
    return results
