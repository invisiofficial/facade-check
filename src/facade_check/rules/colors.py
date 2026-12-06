from __future__ import annotations

import re
from dataclasses import dataclass
from bisect import bisect_left

from facade_check.domain.models import (
    Evidence,
    Outcome,
    PageGeometry,
    PageText,
    RuleResult,
    Word,
)

RULE_ID = "colors"
APPLICABLE_SHEETS = (14, 16)

_ROW_ID_RE = re.compile(r"^[1-9]\d*(?:\.\d+){0,2}$")
_RAL_CLASSIC_RE = re.compile(r"\bRAL\s*\d{4}\b", re.IGNORECASE)
_NCS_RE = re.compile(
    r"\bNCS(?:\s+S)?\s+\d{4}-(?:N|[YRGB](?:\d{2}[YRGB])?)\b",
    re.IGNORECASE,
)
_INCOMPLETE_PALETTE_RE = re.compile(r"\b(?:RAL|NCS)\b", re.IGNORECASE)

_PLACEHOLDER_RE = re.compile(
    r"^(?:[-—–]+|н\s*/\s*д|н\.?\s*д\.?|нет\s+данных|не\s+(?:указан[оа]?|задан[оа]?|окраш(?:ен[оа]?|ивается)?)|"
    r"отсутствует|б\s*/\s*ц|без\s+(?:цвета|окраски|колера)|по\s+месту)$",
    re.IGNORECASE,
)

_DESCRIPTIVE_COLOR_RE = re.compile(
    r"\b(?:"
    r"(?:светло|темно|тёмно|ярко|бледно|серо|желто|жёлто|красно|зелено|сине|коричнево)-"
    r")?"
    r"(?:бел|черн|чёрн|сер|красн|син|голуб|зелен|зелён|желт|жёлт|оранжев|коричнев|"
    r"бежев|розов|фиолетов|бордов|бирюзов|кремов|графитов|шоколадн|песочн|терракотов|"
    r"оливков|молочн)"
    r"(?:ый|ая|ое|ые|ого|ой|ому|ым|ых|ий|яя|ее|ие|его|ей|ему|им|их|ой)\b"
    r"|\b(?:хаки|бордо|терракот|охра|слоновой\s+кости)\b",
    re.IGNORECASE,
)

_FOOTER_STOP_TOKENS = {
    "примечания:",
    "подпись",
    "выполнил",
    "проверил",
    "разработчик",
}


@dataclass(frozen=True)
class _PanelLayout:
    panel_left: float
    panel_right: float
    num_x0: float
    num_x1: float
    elem_left: float
    mat_left: float
    color_left: float
    color_right: float
    sample_center: float
    hdr_bottom: float


@dataclass(frozen=True)
class _RowBand:
    row_id: str
    y_top: float
    y_bottom: float
    element_text: str
    material_text: str
    color_text: str
    isolated_color: bool


def _norm(token: str) -> str:
    return token.strip().strip(".,:;()[]«»\"'").lower()


def _xc(w: Word) -> float:
    return (w.x0 + w.x1) * 0.5


def _yc(w: Word) -> float:
    return (w.y0 + w.y1) * 0.5


def _height(w: Word) -> float:
    return max(1.0, w.y1 - w.y0)


def _join_words(words: list[Word]) -> str:
    if not words:
        return ""
    ordered = sorted(words, key=lambda w: (_yc(w), w.x0))
    lines: list[list[Word]] = []
    for w in ordered:
        if not lines:
            lines.append([w])
            continue
        prev = lines[-1]
        prev_y = sum(_yc(p) for p in prev) / len(prev)
        tol = max(3.5, min(_height(w), _height(prev[-1])) * 0.45)
        if abs(_yc(w) - prev_y) <= tol:
            prev.append(w)
        else:
            lines.append([w])
    return " ".join(" ".join(w.text for w in sorted(line, key=lambda item: item.x0)) for line in lines)


def _detect_panels(words: tuple[Word, ...], page_width: float) -> list[_PanelLayout]:
    # Locate "Марка цвета" anchors in table headers.
    anchors: list[tuple[Word, Word]] = []
    for i, w1 in enumerate(words):
        n1 = _norm(w1.text)
        if n1 == "марка":
            for j, w2 in enumerate(words):
                if i == j or _norm(w2.text) != "цвета":
                    continue
                if (
                    abs(_yc(w1) - _yc(w2)) <= max(_height(w1), _height(w2)) * 0.8
                    and -2.0 <= w2.x0 - w1.x1 <= 30.0
                ):
                    anchors.append((w1, w2))
                    break

    if not anchors:
        return []

    anchors.sort(key=lambda pair: pair[0].x0)
    raw_panels: list[dict[str, float]] = []

    for w_marka, w_tsveta in anchors:
        hdr_h = max(_height(w_marka), _height(w_tsveta))
        hdr_y_min = min(w_marka.y0, w_tsveta.y0) - hdr_h * 1.2
        hdr_y_max = max(w_marka.y1, w_tsveta.y1) + hdr_h * 2.4

        # Collect color-column header cluster words.
        color_hdr_words = [
            w
            for w in words
            if hdr_y_min <= _yc(w) <= hdr_y_max
            and w_marka.x0 - 35.0 <= w.x0
            and w.x1 <= w_tsveta.x1 + 55.0
            and _norm(w.text) in {"марка", "цвета", "по", "палитрам", "ral", "ncs"}
        ]
        # Exclude data-row RAL/NCS tokens if a row value sits just below the header.
        color_hdr_words = [
            w
            for w in color_hdr_words
            if not (
                _norm(w.text) in {"ral", "ncs"}
                and any(
                    other is not w
                    and abs(_yc(other) - _yc(w)) <= _height(w) * 0.6
                    and 0.0 <= other.x0 - w.x1 <= 20.0
                    and re.match(r"^(?:S|\d{4}\b)", other.text.strip(), re.IGNORECASE)
                    for other in words
                )
            )
        ]
        if not any(_norm(w.text) in {"ral", "ncs"} for w in color_hdr_words):
            continue

        color_hdr_x0 = min(w.x0 for w in color_hdr_words)
        color_hdr_x1 = max(w.x1 for w in color_hdr_words)

        # Require "№" (preferably with "п/п") to the left and "Образец" to the right.
        num_candidates = [
            w
            for w in words
            if hdr_y_min <= _yc(w) <= hdr_y_max
            and w.x1 < color_hdr_x0
            and _norm(w.text) in {"№", "п/п"}
        ]
        if not num_candidates:
            continue
        # Pick the nearest №/п/п cluster to the left of this color header.
        nearest_num_x = max(w.x1 for w in num_candidates)
        num_cluster = [w for w in num_candidates if nearest_num_x - 30.0 <= w.x1 <= nearest_num_x + 5.0]
        num_x0 = min(w.x0 for w in num_cluster)
        num_x1 = max(w.x1 for w in num_cluster)

        sample_candidates = [
            w
            for w in words
            if hdr_y_min <= _yc(w) <= hdr_y_max
            and w.x0 > color_hdr_x1 - 5.0
            and w.x0 <= color_hdr_x1 + 90.0
            and _norm(w.text) in {"образец", "колера"}
        ]
        if not sample_candidates:
            continue
        sample_x0 = min(w.x0 for w in sample_candidates)
        sample_x1 = max(w.x1 for w in sample_candidates)
        note_candidates = [
            w
            for w in words
            if hdr_y_min <= _yc(w) <= hdr_y_max
            and w.x0 > sample_x1 - 5.0
            and w.x0 <= sample_x1 + 140.0
            and _norm(w.text) in {"примечание", "примечания"}
        ]
        note_x1 = max((w.x1 for w in note_candidates), default=sample_x1)
        table_right = (
            note_x1 + max(40.0, (note_x1 - num_x0) * 0.12)
            if note_candidates
            else sample_x1 + max(80.0, (sample_x1 - num_x0) * 0.28)
        )

        mat_candidates = [
            w
            for w in words
            if hdr_y_min <= _yc(w) <= hdr_y_max
            and num_x1 < w.x0
            and w.x1 < color_hdr_x0
            and _norm(w.text) in {"материал", "и/или", "вид", "отделки"}
        ]
        elem_candidates = [
            w
            for w in words
            if hdr_y_min <= _yc(w) <= hdr_y_max
            and num_x1 < w.x0
            and w.x1 < color_hdr_x0
            and _norm(w.text) in {"наименование", "элемента"}
        ]

        mat_hdr_x0 = min((w.x0 for w in mat_candidates), default=color_hdr_x0 - 80.0)
        mat_hdr_x1 = max((w.x1 for w in mat_candidates), default=color_hdr_x0 - 30.0)
        elem_x0 = min((w.x0 for w in elem_candidates), default=num_x1 + 5.0)
        elem_x1 = max((w.x1 for w in elem_candidates), default=mat_hdr_x0 - 20.0)

        color_left = min(color_hdr_x0 - 4.0, (mat_hdr_x1 + color_hdr_x0) * 0.5)
        color_right = (color_hdr_x1 + sample_x0) * 0.5
        if color_right <= color_left:
            continue

        all_hdr = color_hdr_words + num_cluster + sample_candidates + mat_candidates + elem_candidates
        hdr_bottom = max(w.y1 for w in all_hdr)

        raw_panels.append(
            {
                "num_x0": num_x0,
                "num_x1": num_x1,
                "elem_left": max(num_x1 + 2.0, elem_x0 - 25.0),
                "mat_left": (elem_x1 + mat_hdr_x0) * 0.5,
                "color_left": color_left,
                "color_right": color_right,
                "sample_center": (sample_x0 + sample_x1) / 2,
                "table_right": table_right,
                "hdr_bottom": hdr_bottom,
            }
        )

    if not raw_panels:
        return []

    raw_panels.sort(key=lambda p: p["num_x0"])
    layouts: list[_PanelLayout] = []
    for idx, panel in enumerate(raw_panels):
        panel_left = max(0.0, panel["num_x0"] - 18.0)
        panel_right = (
            max(panel_left + 1.0, raw_panels[idx + 1]["num_x0"] - 18.0)
            if idx + 1 < len(raw_panels)
            else max(panel_left + 1.0, min(page_width, panel["table_right"]))
        )
        layouts.append(
            _PanelLayout(
                panel_left=panel_left,
                panel_right=panel_right,
                num_x0=panel["num_x0"],
                num_x1=panel["num_x1"],
                elem_left=panel["elem_left"],
                mat_left=panel["mat_left"],
                color_left=panel["color_left"],
                color_right=panel["color_right"],
                sample_center=panel["sample_center"],
                hdr_bottom=panel["hdr_bottom"],
            )
        )
    return layouts


def _extract_panel_rows(
    words: tuple[Word, ...],
    panel: _PanelLayout,
) -> tuple[list[_RowBand], list[Word]]:
    panel_words = [
        w
        for w in words
        if panel.panel_left <= _xc(w) < panel.panel_right and w.y0 > panel.hdr_bottom - 1.0
    ]
    if not panel_words:
        return [], []

    num_left = max(panel.panel_left, panel.num_x0 - 10.0)
    num_right = min(panel.elem_left, panel.num_x1 + 10.0)
    all_anchors = [
        w
        for w in panel_words
        if num_left <= _xc(w) <= num_right and _ROW_ID_RE.match(w.text.strip())
    ]

    # Stop before notes / title-block footer below the table.
    stop_y = min(
        (
            w.y0
            for w in panel_words
            if w.text.strip().lower() in _FOOTER_STOP_TOKENS
            and not (
                w.x0 > panel.color_right
                and any(
                    abs(_yc(a) - _yc(w)) <= max(_height(a), _height(w)) * 1.5
                    for a in all_anchors
                )
            )
        ),
        default=float("inf"),
    )
    table_words = [w for w in panel_words if w.y1 <= stop_y + 2.0]

    # Locate row anchors in the "№ п/п" column.
    row_anchors = [w for w in all_anchors if w.y1 <= stop_y + 2.0]
    row_anchors.sort(key=lambda w: _yc(w))

    if not row_anchors:
        color_words = [w for w in table_words if panel.color_left <= _xc(w) <= panel.color_right]
        return [], color_words

    steps = [_yc(row_anchors[i + 1]) - _yc(row_anchors[i]) for i in range(len(row_anchors) - 1)]
    positive_steps = sorted(s for s in steps if s > 4.0)
    median_step = positive_steps[len(positive_steps) // 2] if positive_steps else 20.0
    half_band = median_step * 0.65

    bands: list[tuple[str, float, float]] = []
    for i, anchor in enumerate(row_anchors):
        cy = _yc(anchor)
        if i == 0:
            y_top = max(panel.hdr_bottom + 1.0, cy - half_band)
        else:
            prev_cy = _yc(row_anchors[i - 1])
            gap = cy - prev_cy
            y_top = cy - half_band if gap > median_step * 1.6 else (prev_cy + cy) * 0.5

        if i == len(row_anchors) - 1:
            y_bottom = min(stop_y, cy + half_band)
        else:
            next_cy = _yc(row_anchors[i + 1])
            gap = next_cy - cy
            y_bottom = cy + half_band if gap > median_step * 1.6 else (cy + next_cy) * 0.5

        bands.append((anchor.text.strip(), y_top, y_bottom))

    rows: list[_RowBand] = []
    assigned_color_ids: set[int] = set()

    table_words.sort(key=_yc)
    y_marks = [_yc(word) for word in table_words]
    for row_id, y_top, y_bottom in bands:
        row_words = table_words[bisect_left(y_marks, y_top):bisect_left(y_marks, y_bottom)]
        elem_words = [w for w in row_words if panel.elem_left <= _xc(w) < panel.mat_left]
        mat_words = [w for w in row_words if panel.mat_left <= _xc(w) < panel.color_left]
        color_words = [w for w in row_words if panel.color_left <= _xc(w) <= panel.color_right]
        for w in color_words:
            assigned_color_ids.add(id(w))

        rows.append(
            _RowBand(
                row_id=row_id,
                y_top=y_top,
                y_bottom=y_bottom,
                element_text=_join_words(elem_words),
                material_text=_join_words(mat_words),
                color_text=_join_words(color_words),
                isolated_color=len(color_words) == 1 and all(
                    panel.color_left < w.x0 <= w.x1 < panel.color_right
                    and y_top < w.y0 <= w.y1 < y_bottom for w in color_words
                ),
            )
        )

    orphan_color_words = [
        w
        for w in table_words
        if panel.color_left <= _xc(w) <= panel.color_right and id(w) not in assigned_color_ids
    ]
    return rows, orphan_color_words


def _format_quote(row: _RowBand) -> str:
    context = row.element_text or row.material_text
    color_display = row.color_text if row.color_text else "<пусто>"
    if context:
        return f"№ {row.row_id} ({context}): «{color_display}»"
    return f"№ {row.row_id}: «{color_display}»"


def _classify_color_cell(color_text: str, *, isolated_pdf_cell: bool) -> tuple[str, str]:
    text = " ".join(color_text.split())
    if not text:
        return "uncertain", "Ячейка марки цвета пуста; требуется ручная проверка."

    if _PLACEHOLDER_RE.match(text):
        return (
            "uncertain",
            f"Указан условный заполнитель «{text}» без марки цвета; проверка полноты не завершена.",
        )

    # Remove valid RAL Classic / NCS codes to check for leftover incomplete tokens.
    remainder = _RAL_CLASSIC_RE.sub(" ", text)
    remainder = _NCS_RE.sub(" ", remainder)
    has_valid_code = remainder != text

    if has_valid_code:
        leftover = re.sub(r"[\s,;:/\\()\-]+", " ", remainder).strip()
        if not leftover:
            return "valid", ""
        if _INCOMPLETE_PALETTE_RE.search(leftover):
            return (
                "uncertain",
                f"Содержит неполное обозначение палитры в ячейке цвета «{text}»; требуется ручная проверка.",
            )
        return "valid", ""

    if isolated_pdf_cell and _INCOMPLETE_PALETTE_RE.fullmatch(text):
        return (
            "finding",
            f"В ячейке марки цвета указана только палитра «{text}»; номер цвета отсутствует.",
        )

    if _INCOMPLETE_PALETTE_RE.search(text):
        return (
            "uncertain",
            f"Запись «{text}» содержит название палитры, но код указан в нераспознанном "
            "или неполном формате; требуется ручная проверка.",
        )

    if _DESCRIPTIVE_COLOR_RE.search(text):
        return (
            "finding",
            f"В ячейке марки цвета указано словесное описание «{text}» без кода палитры RAL Classic или NCS.",
        )

    return (
        "uncertain",
        f"Значение ячейки марки цвета «{text}» не распознано как код RAL Classic/NCS или явный пропуск.",
    )


def check_colors(page: PageGeometry, text: PageText | None, sheet: int, *, check_markers: bool = False) -> list[RuleResult]:
    if sheet not in APPLICABLE_SHEETS:
        return [
            RuleResult(
                rule_id=RULE_ID,
                outcome=Outcome.NOT_APPLICABLE,
                message=f"Лист {sheet} не относится к ведомостям отделки (проверяются листы 14 и 16).",
                evidence=Evidence(page=page.number, sheet=sheet),
            )
        ]

    if text is None or not text.words:
        return [
            RuleResult(
                rule_id=RULE_ID,
                outcome=Outcome.NOT_CHECKED,
                message="Отсутствует извлеченный текстовый слой страницы для проверки ведомости отделки.",
                evidence=Evidence(page=page.number, sheet=sheet),
            )
        ]

    panels = _detect_panels(text.words, text.width)
    if not panels:
        return [
            RuleResult(
                rule_id=RULE_ID,
                outcome=Outcome.NOT_CHECKED,
                message="Не распознана табличная структура ведомости отделки (заголовки «№ п/п», «Марка цвета», «Образец колера»).",
                evidence=Evidence(page=page.number, sheet=sheet),
            )
        ]

    all_rows: list[_RowBand] = []
    orphan_words: list[Word] = []
    for panel in panels:
        panel_rows, panel_orphans = _extract_panel_rows(text.words, panel)
        all_rows.extend(panel_rows)
        orphan_words.extend(panel_orphans)

    if not all_rows:
        return [
            RuleResult(
                rule_id=RULE_ID,
                outcome=Outcome.NOT_CHECKED,
                message="Распознаны заголовки таблицы отделки, но не найдены строки с номерами позиций «№ п/п».",
                evidence=Evidence(page=page.number, sheet=sheet),
            )
        ]

    results: list[RuleResult] = []
    valid_count = 0
    uncertain_count = 0

    for row in all_rows:
        status, reason = _classify_color_cell(
            row.color_text,
            isolated_pdf_cell=(text.source == "pdf_text" and row.isolated_color and not orphan_words),
        )
        ev = Evidence(page=page.number, sheet=sheet, quote=_format_quote(row))
        if check_markers and re.fullmatch(r'[-—–]+|н\s*/\s*д', row.color_text.strip(), re.I):
            results.append(RuleResult('absent_marker', Outcome.NOT_CHECKED,
                'Обнаружен условный маркер. Инструкция и регламент расходятся; факт отсутствия элемента нужно подтвердить отдельно.', ev))
        if status == "valid":
            valid_count += 1
        elif status == "finding":
            results.append(
                RuleResult(
                    rule_id=RULE_ID,
                    outcome=Outcome.FINDING,
                    message=f"Позиция № {row.row_id}: {reason}",
                    evidence=ev,
                )
            )
        else:
            uncertain_count += 1
            results.append(
                RuleResult(
                    rule_id=RULE_ID,
                    outcome=Outcome.NOT_CHECKED,
                    message=f"Позиция № {row.row_id}: {reason}",
                    evidence=ev,
                )
            )

    if orphan_words:
        orphan_quote = _join_words(orphan_words)
        uncertain_count += 1
        results.append(
            RuleResult(
                rule_id=RULE_ID,
                outcome=Outcome.NOT_CHECKED,
                message="В колонке марки цвета обнаружен текст вне распознанных строк таблицы; покрытие проверки неполное.",
                evidence=Evidence(page=page.number, sheet=sheet, quote=orphan_quote),
            )
        )

    if valid_count > 0:
        total_rows = len(all_rows)
        if uncertain_count > 0 or len(results) > 0:
            summary_msg = (
                f"В распознанных строках ведомости отделки подтверждены коды RAL/NCS для "
                f"{valid_count} из {total_rows} позиций (остальные позиции отражены отдельными результатами)."
            )
        else:
            summary_msg = (
                f"Во всех {valid_count} распознанных строках ведомости отделки "
                f"указаны коды цветов RAL Classic или NCS."
            )
        results.insert(
            0,
            RuleResult(
                rule_id=RULE_ID,
                outcome=Outcome.PASSED,
                message=summary_msg,
                evidence=Evidence(
                    page=page.number,
                    sheet=sheet,
                    quote=f"Лист {sheet}: распознано строк — {total_rows}, с кодами RAL/NCS — {valid_count}.",
                ),
            ),
        )

    return results
