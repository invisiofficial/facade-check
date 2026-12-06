from __future__ import annotations

from dataclasses import replace
import shutil
import subprocess
import unittest
import xml.etree.ElementTree as ET
import os
from pathlib import Path

from facade_check.domain.models import Outcome, PageGeometry, PageText, Word
from facade_check.rules.colors import _classify_color_cell, check_colors

FIXTURE_PDF = Path(os.getenv('PASSPORT_FIXTURE', Path(__file__).resolve().parents[2] / 'Карла Маркса, 10.pdf'))
FIXTURE_51_PDF = Path(__file__).resolve().parents[2] / 'Карла Маркса, 51.pdf'


def _header_words(x_offset: float = 0.0) -> list[Word]:
    return [
        Word("№", 66.0 + x_offset, 65.0, 77.0 + x_offset, 76.0),
        Word("п/п", 65.0 + x_offset, 76.0, 78.0 + x_offset, 87.0),
        Word("Наименование", 105.0 + x_offset, 71.0, 167.0 + x_offset, 82.0),
        Word("элемента", 168.0 + x_offset, 71.0, 208.0 + x_offset, 82.0),
        Word("Материал", 258.0 + x_offset, 67.0, 300.0 + x_offset, 78.0),
        Word("отделки", 283.0 + x_offset, 78.0, 316.0 + x_offset, 89.0),
        Word("Марка", 371.0 + x_offset, 60.0, 398.0 + x_offset, 70.0),
        Word("цвета", 400.0 + x_offset, 60.0, 424.0 + x_offset, 70.0),
        Word("по", 359.0 + x_offset, 71.0, 369.0 + x_offset, 81.0),
        Word("палитрам:", 371.0 + x_offset, 71.0, 413.0 + x_offset, 81.0),
        Word("RAL,", 416.0 + x_offset, 71.0, 436.0 + x_offset, 81.0),
        Word("NCS", 388.0 + x_offset, 82.0, 407.0 + x_offset, 93.0),
        Word("Образец", 443.0 + x_offset, 65.0, 479.0 + x_offset, 76.0),
        Word("колера", 447.0 + x_offset, 76.0, 476.0 + x_offset, 87.0),
        Word("Примечание", 506.0 + x_offset, 71.0, 558.0 + x_offset, 81.0),
    ]


def _row_words(
    row_id: str,
    y: float,
    element: list[str],
    material: list[str],
    color: list[str],
    note: list[str] | None = None,
    x_offset: float = 0.0,
) -> list[Word]:
    words = [Word(row_id, 65.0 + x_offset, y, 78.0 + x_offset, y + 11.0)]
    x = 91.0 + x_offset
    for tok in element:
        w = max(10.0, len(tok) * 5.0)
        words.append(Word(tok, x, y, x + w, y + 11.0))
        x += w + 2.0
    x = 245.0 + x_offset
    for tok in material:
        w = max(10.0, len(tok) * 5.0)
        words.append(Word(tok, x, y, x + w, y + 11.0))
        x += w + 2.0
    x = 370.0 + x_offset
    for tok in color:
        w = max(8.0, len(tok) * 4.5)
        words.append(Word(tok, x, y, x + w, y + 11.0))
        x += w + 2.0
    if note:
        x = 505.0 + x_offset
        for tok in note:
            w = max(10.0, len(tok) * 5.0)
            words.append(Word(tok, x, y, x + w, y + 11.0))
            x += w + 2.0
    return words


def _load_pdf_page_text(pdf_path: Path, page_number: int) -> PageText:
    layout_txt = subprocess.check_output(
        ["pdftotext", "-layout", "-f", str(page_number), "-l", str(page_number), str(pdf_path), "-"],
        text=True,
    )
    bbox_xml = subprocess.check_output(
        ["pdftotext", "-bbox-layout", "-f", str(page_number), "-l", str(page_number), str(pdf_path), "-"],
        text=True,
    )
    root = ET.fromstring(bbox_xml)
    ns = {"h": "http://www.w3.org/1999/xhtml"}
    page_el = root.find(".//h:page", ns)
    assert page_el is not None
    words = tuple(
        Word(
            el.text or "",
            float(el.attrib["xMin"]),
            float(el.attrib["yMin"]),
            float(el.attrib["xMax"]),
            float(el.attrib["yMax"]),
        )
        for el in root.findall(".//h:word", ns)
        if el.text
    )
    return PageText(
        text=layout_txt,
        words=words,
        width=float(page_el.attrib["width"]),
        height=float(page_el.attrib["height"]),
    )


class TestColorsRule(unittest.TestCase):
    def test_nonstandard_ncs_notation_is_unknown_without_claiming_number_is_missing(self):
        status, message = _classify_color_cell('NCS N 4000-N', isolated_pdf_cell=True)
        self.assertEqual(status, 'uncertain')
        self.assertIn('4000-N', message)
        self.assertNotIn('без номера', message)
        self.assertEqual(_classify_color_cell('NCS S 4000-N', isolated_pdf_cell=True), ('valid', ''))
        self.assertEqual(_classify_color_cell('NCS', isolated_pdf_cell=True)[0], 'finding')

    def test_non_applicable_sheet(self) -> None:
        page = PageGeometry(number=5, width_mm=420.0, height_mm=297.0)
        results = check_colors(page, None, sheet=5)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].rule_id, "colors")
        self.assertEqual(results[0].outcome, Outcome.NOT_APPLICABLE)

    def test_missing_text_or_structure_returns_not_checked(self) -> None:
        page = PageGeometry(number=15, width_mm=420.0, height_mm=297.0)
        res_none = check_colors(page, None, sheet=14)
        self.assertEqual([r.outcome for r in res_none], [Outcome.NOT_CHECKED])

        no_table = PageText(
            text="Фасад А",
            words=(Word("Фасад", 50.0, 50.0, 90.0, 62.0), Word("А", 95.0, 50.0, 105.0, 62.0)),
            width=1190.55,
            height=841.89,
        )
        res_no_hdr = check_colors(page, no_table, sheet=16)
        self.assertEqual([r.outcome for r in res_no_hdr], [Outcome.NOT_CHECKED])

    def test_adjacent_columns_and_adjacent_rows_isolated(self) -> None:
        words = _header_words()
        # Descriptive color in adjacent columns must not trigger finding when color cell has RAL/NCS.
        words.extend(
            _row_words(
                "1",
                103.0,
                element=["Красный", "цоколь"],
                material=["Серый", "кирпич"],
                color=["RAL", "7024"],
                note=["Бежевый"],
            )
        )
        # Adjacent next row has an actual descriptive color in color cell.
        words.extend(
            _row_words(
                "2",
                123.0,
                element=["Стены"],
                material=["Кирпич"],
                color=["Красный"],
            )
        )
        # Third adjacent row has NCS code.
        words.extend(
            _row_words(
                "3",
                143.0,
                element=["Карнизы"],
                material=["Штукатурка"],
                color=["NCS", "S", "0500-N"],
            )
        )
        pt = PageText(text="", words=tuple(words), width=1190.55, height=841.89)
        page = PageGeometry(number=15, width_mm=420.0, height_mm=297.0)
        results = check_colors(page, pt, sheet=14)

        findings = [r for r in results if r.outcome == Outcome.FINDING]
        passed = [r for r in results if r.outcome == Outcome.PASSED]
        not_checked = [r for r in results if r.outcome == Outcome.NOT_CHECKED]

        self.assertEqual(len(findings), 1)
        self.assertIn("2", findings[0].evidence.quote or "")
        self.assertIn("Красный", findings[0].evidence.quote or "")
        self.assertEqual(len(passed), 1)
        self.assertEqual(len(not_checked), 0)

    def test_only_isolated_pdf_palette_is_a_finding(self) -> None:
        words = _header_words()
        words.extend(_row_words("1", 103.0, ["Кровля"], ["Металл"], ["RAL", "7024"]))
        words.extend(_row_words("2", 123.0, ["Стены"], ["Кирпич"], ["Н/Д"]))
        words.extend(_row_words("3", 143.0, ["Трубы"], ["Сталь"], ["—"]))
        words.extend(_row_words("4", 163.0, ["Двери"], ["Металл"], ["RAL"]))
        words.extend(_row_words("5", 183.0, ["Двери"], ["Металл"], ["NCS"]))
        words.extend(_row_words("6", 203.0, ["Двери"], ["Металл"], ["RAL", "70"]))
        words.extend(_row_words("7", 223.0, ["Двери"], ["Металл"], ["RAL", "7024", "NCS"]))
        words.extend(_row_words("8", 243.0, ["Двери"], ["Металл"], []))
        words.append(Word('RAL', 420, 243, 441, 254))  # Crosses detected color column boundary.

        pt = PageText(text="", words=tuple(words), width=1190.55, height=841.89)
        page = PageGeometry(number=17, width_mm=420.0, height_mm=297.0)
        results = check_colors(page, pt, sheet=16)

        findings = [r for r in results if r.outcome == Outcome.FINDING]
        passed = [r for r in results if r.outcome == Outcome.PASSED]
        not_checked = [r for r in results if r.outcome == Outcome.NOT_CHECKED]

        self.assertEqual([r.evidence.quote for r in findings], ['№ 4 (Двери): «RAL»', '№ 5 (Двери): «NCS»'])
        self.assertEqual(len(passed), 1)
        self.assertEqual(len(not_checked), 5)
        for number in (2, 3, 6, 7, 8):
            self.assertTrue(any(r.evidence.quote.startswith(f'№ {number} ') for r in not_checked))
        for source in ('ocr', 'hybrid'):
            with self.subTest(source=source):
                uncertain = check_colors(page, replace(pt, source=source), sheet=16)
                self.assertEqual(sum(r.outcome == Outcome.NOT_CHECKED for r in uncertain), 7)
                self.assertNotIn(Outcome.FINDING, [r.outcome for r in uncertain])

    def test_two_side_by_side_panels(self) -> None:
        words = _header_words(x_offset=0.0) + _header_words(x_offset=595.0)
        words.extend(_row_words("1", 103.0, ["Кровля"], ["Металл"], ["RAL", "7024"], x_offset=0.0))
        words.extend(_row_words("13.1", 103.0, ["Двери"], ["Металл"], ["Серый"], x_offset=595.0))

        pt = PageText(text="", words=tuple(words), width=1190.55, height=841.89)
        page = PageGeometry(number=15, width_mm=420.0, height_mm=297.0)
        results = check_colors(page, pt, sheet=14)

        findings = [r for r in results if r.outcome == Outcome.FINDING]
        passed = [r for r in results if r.outcome == Outcome.PASSED]
        self.assertEqual(len(findings), 1)
        self.assertIn("13.1", findings[0].evidence.quote or "")
        self.assertEqual(len(passed), 1)

    def test_footer_alongside_last_row_does_not_truncate_table(self) -> None:
        base_words = _header_words()
        base_words.extend(_row_words("22.1", 707.6, ["Фризы"], ["Композит"], ["RAL", "9010"]))
        base_words.extend(_row_words("22.2", 727.2, ["Фризы"], ["Композит"], ["RAL", "5005"]))
        base_words.extend(_row_words("22.3", 746.4, ["Фризы"], ["Композит"], ["RAL", "2010"]))

        page = PageGeometry(number=15, width_mm=420.0, height_mm=297.0)

        with self.subTest("title_block_alongside_last_row"):
            words = list(base_words) + [
                Word("Подпись", 766.1, 743.8, 808.3, 756.9),
                Word("Выполнил", 654.9, 757.9, 706.2, 770.9),
                Word("Проверил", 654.9, 772.2, 704.6, 785.2),
                Word("Разработчик", 1060.6, 786.4, 1123.1, 799.4),
            ]
            pt = PageText(text="", words=tuple(words), width=1190.55, height=841.89)
            results = check_colors(page, pt, sheet=14)
            self.assertEqual([r.outcome for r in results], [Outcome.PASSED])
            self.assertIn("распознано строк — 3, с кодами RAL/NCS — 3", results[0].evidence.quote or "")

        with self.subTest("close_alongside_footer_and_below_table_footer_preserve_strict_isolated_ral"):
            words = list(base_words)
            words.extend(_row_words("22.4", 766.0, ["Отлив"], ["Металл"], ["RAL"]))
            words.extend(
                [
                    # Footer token alongside row 22.3 even inside note column area.
                    Word("Подпись", 560.0, 743.8, 602.0, 756.9),
                    # Actual below-table footer followed by stray RAL token in color x-range.
                    Word("Примечания:", 65.0, 790.0, 118.0, 801.0),
                    Word("RAL", 380.0, 808.0, 398.0, 819.0),
                ]
            )
            pt = PageText(text="", words=tuple(words), width=1190.55, height=841.89)
            results = check_colors(page, pt, sheet=14)
            passed = [r for r in results if r.outcome == Outcome.PASSED]
            findings = [r for r in results if r.outcome == Outcome.FINDING]
            not_checked = [r for r in results if r.outcome == Outcome.NOT_CHECKED]
            self.assertEqual(len(passed), 1)
            self.assertIn("3 из 4", passed[0].message)
            self.assertEqual([r.evidence.quote for r in findings], ["№ 22.4 (Отлив): «RAL»"])
            self.assertEqual(len(not_checked), 0)

    @unittest.skipUnless(
        FIXTURE_PDF.exists() and shutil.which("pdftotext") is not None,
        "PDF fixture or pdftotext is not available",
    )
    def test_karla_marxa_10_sheets_14_and_16(self) -> None:
        pt14 = _load_pdf_page_text(FIXTURE_PDF, 15)
        pg14 = PageGeometry(number=15, width_mm=pt14.width * 25.4 / 72.0, height_mm=pt14.height * 25.4 / 72.0)
        res14 = check_colors(pg14, pt14, sheet=14)

        findings14 = [r for r in res14 if r.outcome == Outcome.FINDING]
        not_checked14 = [r for r in res14 if r.outcome == Outcome.NOT_CHECKED]
        passed14 = [r for r in res14 if r.outcome == Outcome.PASSED]

        self.assertEqual(len(passed14), 1)
        self.assertEqual(len(findings14), 5)
        self.assertIn('45 из 51', passed14[0].message)
        finding_quotes = "\n".join(r.evidence.quote or "" for r in findings14)
        for expected_row in ("№ 6.2", "№ 16", "№ 17.1", "№ 18"):
            self.assertIn(expected_row, finding_quotes)
        isolated = [r for r in findings14 if '№ 13.1 ' in r.evidence.quote]
        self.assertEqual([r.evidence.quote for r in isolated], ['№ 13.1 (Металл, окраска): «RAL»'])
        self.assertEqual(len(not_checked14), 1)
        nc_quotes = "\n".join(r.evidence.quote or "" for r in not_checked14)
        self.assertIn("№ 5", nc_quotes)

        pt16 = _load_pdf_page_text(FIXTURE_PDF, 17)
        pg16 = PageGeometry(number=17, width_mm=pt16.width * 25.4 / 72.0, height_mm=pt16.height * 25.4 / 72.0)
        res16 = check_colors(pg16, pt16, sheet=16)

        findings16 = [r for r in res16 if r.outcome == Outcome.FINDING]
        not_checked16 = [r for r in res16 if r.outcome == Outcome.NOT_CHECKED]
        passed16 = [r for r in res16 if r.outcome == Outcome.PASSED]

        self.assertEqual(len(findings16), 0)
        self.assertEqual(len(passed16), 1)
        self.assertIn('28 из 29', passed16[0].message)
        self.assertEqual(len(not_checked16), 1)
        self.assertIn("№ 7", not_checked16[0].evidence.quote or "")

    @unittest.skipUnless(
        FIXTURE_51_PDF.exists() and shutil.which("pdftotext") is not None,
        "Karla Marxa 51 PDF fixture or pdftotext is not available",
    )
    def test_karla_marxa_51_sheets_14_and_16(self) -> None:
        pt14 = _load_pdf_page_text(FIXTURE_51_PDF, 15)
        pg14 = PageGeometry(number=15, width_mm=pt14.width * 25.4 / 72.0, height_mm=pt14.height * 25.4 / 72.0)
        res14 = check_colors(pg14, pt14, sheet=14)

        self.assertEqual([r.outcome for r in res14], [Outcome.PASSED])
        self.assertIn("распознано строк — 33, с кодами RAL/NCS — 33", res14[0].evidence.quote or "")

        pt16 = _load_pdf_page_text(FIXTURE_51_PDF, 17)
        pg16 = PageGeometry(number=17, width_mm=pt16.width * 25.4 / 72.0, height_mm=pt16.height * 25.4 / 72.0)
        res16 = check_colors(pg16, pt16, sheet=16)

        self.assertEqual([r.outcome for r in res16], [Outcome.PASSED])
        self.assertIn("распознано строк — 25, с кодами RAL/NCS — 25", res16[0].evidence.quote or "")
