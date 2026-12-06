import asyncio
from dataclasses import replace
from pathlib import Path
import tempfile
import time
import unittest

from facade_check.adapters.pdf_metadata import PopplerMetadata
from facade_check.adapters.poppler import PopplerPdf
from facade_check.application.ports import PdfReadError
from facade_check.domain.models import ObjectCard, Outcome, PageFacts, PageGeometry, PageText, Word
from facade_check.rules.annex import check_annex
from facade_check.rules.drawing_index import check_index_axes
from facade_check.rules.sheets import EXPECTED, check_completeness, identify
from facade_check.rules.text_checks import check_note_fields


def word(text, x, y, width=None):
    return Word(text, x, y, x + (width or len(text) * 4), y + 10)


def page(number, words, source='pdf_text'):
    return PageFacts(PageGeometry(number, 420, 297),
                     PageText('\n'.join(w.text for w in words), tuple(words), 1190, 842, source))


def stamped(sheet, title, top=()):
    return identify(page(30, (*top, word(title, 600, 774), word('Лист', 1130, 770),
                              word(str(sheet), 1134, 794))))


class SeparationTests(unittest.TestCase):
    def cadastral(self, *lines):
        note = page(4, [word('Пояснительная записка', 660, 340),
                        *(word(line, 655, 365 + i * 17) for i, line in enumerate(lines))])
        return check_note_fields([replace(note, sheet=1, kind=EXPECTED[1])])[-2:]

    def test_dashes_and_unlabelled_numbers_do_not_replace_building_number(self):
        for dash in ('-', '–', '—'):
            with self.subTest(dash=dash):
                building, parcel = self.cadastral('Кадастровый номер земельного участка: 73:02:66211:91',
                                                  f'Кадастровый номер сооружения: {dash};',
                                                  'Другое сведение: 73:02:26611:99')
                self.assertEqual(building.outcome, Outcome.NOT_CHECKED)
                self.assertIn('прочерк', building.message)
                self.assertEqual(parcel.outcome, Outcome.PASSED)
                self.assertNotIn('73:02', building.evidence.quote)

    def test_layout_has_separate_and_conflicting_fields(self):
        building, parcel = self.cadastral('Кадастровый № здания: 76 : 11 : 2005 : 8;',
                                          'Кадастровый номер участка:')
        self.assertEqual(building.outcome, Outcome.PASSED)
        self.assertIn('76:11:2005:8', building.evidence.quote)
        self.assertEqual(parcel.outcome, Outcome.NOT_CHECKED)
        self.assertIn('на строке метки нет', parcel.message)
        building, _ = self.cadastral('Кадастровый номер здания: 76:11:2005:8;',
                                     'Кадастровый номер объекта: 76:11:2005:10')
        self.assertEqual(building.outcome, Outcome.NOT_CHECKED)
        self.assertIn('неоднозначные', building.message)
        building, _ = self.cadastral('Кадастровый номер здания: 76:11:2005:8:9')
        self.assertEqual(building.outcome, Outcome.NOT_CHECKED)

    def test_typo_tolerance_requires_title_context(self):
        for spelling in ('архитекутрно', 'архитектурн', 'архиитектурно', 'архитектурна'):
            for prefix, sheet in (('Перспективное', 8), ('Существующее', 2)):
                with self.subTest(spelling=spelling, prefix=prefix):
                    row = stamped(sheet, f'{prefix} {spelling}-колористическое решение')
                    self.assertEqual(row.kind, EXPECTED[sheet])
        self.assertIsNone(stamped(8, 'Перспективное архитектурна бюро').kind)
        self.assertIsNone(stamped(8, 'Перспективное электрохимично-колористическое').kind)

    def test_dotted_number_is_an_identifier_and_not_a_base_sheet(self):
        first = stamped('7.1', 'Схема существующего размещения')
        other = replace(stamped('7.10', 'Схема существующего размещения'), geometry=PageGeometry(31, 420, 297))
        self.assertEqual((first.sheet, other.sheet), ('7.1', '7.10'))
        explicit = identify(page(12, [word('Лист 27.12. Фотофиксация', 30, 30)]))
        self.assertEqual((explicit.sheet, explicit.kind), ('27.12', EXPECTED[18]))
        self.assertIsNone(identify(page(12, [word('6.12', 1090, 787)])).sheet)
        checks = check_completeness([first, other])
        self.assertTrue(any(c.rule_id == 'package_count' for c in checks))
        self.assertFalse(any(c.rule_id == 'completeness' and c.outcome == Outcome.FINDING for c in checks))
        self.assertTrue(any(c.rule_id == 'completeness' and c.outcome == Outcome.FINDING and c.evidence.sheet == '7.1'
                            for c in check_completeness([first, replace(first, geometry=other.geometry)])))

    def test_conflicting_title_does_not_override_stamp_or_confirm_type(self):
        row = stamped(19, '3D-визуализация', [word('Фотофиксация', 60, 38)])
        self.assertEqual(row.sheet, 19)
        self.assertIsNone(row.kind)

    def test_dotted_reference_does_not_pass_for_whole_number(self):
        candidate = page(3, [word('Смотреть совместно с листом № 14.1.', 20, 400)])
        target = ObjectCard('Садовая', '76:11:2005:8', 'II', False)
        results = check_annex([replace(candidate, sheet=2, kind=EXPECTED[2])], target)
        self.assertEqual(results[0].outcome, Outcome.NOT_CHECKED)
        self.assertEqual(results[0].evidence.quote, '14.1')

    def test_printed_axes_compare_only_explicit_unambiguous_rows(self):
        caption = 'Схема существующего размещения в осях '
        table = page(3, [word('Ведомость чертежей', 150, 30), word('№', 34, 58),
                         word('Наименование', 250, 58), word('7.10', 33, 110),
                         word(caption + 'А–Б', 80, 110), word('18', 35, 145),
                         word('Фотофиксация', 80, 145)])
        index = replace(table, sheet=1, kind=EXPECTED[1], identity_source='pdf_text')
        drawing = stamped('7.10', caption + 'Б–А')
        findings = check_index_axes([index, drawing])
        self.assertEqual([(r.outcome, r.evidence.sheet) for r in findings], [(Outcome.FINDING, '7.10')])
        self.assertIn('стр. 3', findings[0].evidence.quote)
        self.assertIn('стр. 30', findings[0].evidence.quote)
        self.assertFalse(check_index_axes([index, stamped('7.10', caption + 'А - Б')]))
        self.assertFalse(check_index_axes([index, stamped('7.10', caption + 'Б–А/2')]))
        self.assertFalse(check_index_axes([index, replace(drawing, identity_source='ocr')]))
        self.assertFalse(check_index_axes([index, drawing, replace(drawing, geometry=PageGeometry(31, 420, 297))]))
        self.assertFalse(check_index_axes([index, stamped('7.1', caption + 'Б–А')]))


    def test_title_footer_is_not_a_stamp_table(self):
        from facade_check.domain.models import FontSpan, PageMetadata
        from facade_check.rules.formal import _check_fonts

        title = PageFacts(PageGeometry(1, 420, 297), None, 0, EXPECTED[0])
        header = FontSpan('Паспорт фасадов', 'Arial', 14, 140, 150)
        footer = FontSpan('2030 г.', 'Arial', 14, 240, 276)
        meta = PageMetadata(1, title.geometry, (header, footer))
        self.assertEqual(_check_fonts([title], {1: meta}).outcome, Outcome.NOT_CHECKED)
        invalid = replace(meta, fonts=(replace(header, size_pt=18), footer))
        self.assertEqual(_check_fonts([title], {1: invalid}).outcome, Outcome.FINDING)


class ExtractionTests(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_in_first_range_does_not_discard_later_pages(self):
        class Reader(PopplerPdf):
            async def _run_command(self, args, deadline, **kw):
                lo, hi = int(args[args.index('-f') + 1]), int(args[args.index('-l') + 1])
                if lo <= 3 <= hi:
                    await asyncio.sleep(10)
                return ('<doc>' + ''.join(f'<page><line><word xMin="2" yMin="2" xMax="15" yMax="20">'
                         f'P{n}</word></line></page>' for n in range(lo, hi + 1)) + '</doc>').encode()

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'synthetic.pdf'
            path.write_bytes(b'%PDF-1.4')
            geometry = tuple(PageGeometry(n, 420, 297) for n in range(1, 13))
            started = time.monotonic()
            with self.assertLogs('facade_check.adapters.poppler', level='WARNING'):
                result, issues = await Reader(timeout=.3).text_for_pages(path, geometry)
            self.assertLess(time.monotonic() - started, 1.5)
            self.assertTrue(set(range(7, 13)) <= result.keys())
            self.assertIn(3, issues)
            self.assertNotIn(3, result)
            self.assertEqual(result[7].text, 'P7')

    async def test_cancelling_range_read_preserves_cancellation(self):
        entered = asyncio.Event()
        cleaned = asyncio.Event()

        class Reader(PopplerPdf):
            async def _run_command(self, args, deadline, **kw):
                entered.set()
                try:
                    await asyncio.sleep(10)
                finally:
                    cleaned.set()

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'synthetic.pdf'
            path.write_bytes(b'%PDF-1.4')
            task = asyncio.create_task(Reader().text_for_pages(path, (PageGeometry(1, 420, 297),)))
            await asyncio.wait_for(entered.wait(), 1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertTrue(cleaned.is_set())

    async def test_image_failure_preserves_font_metadata(self):
        class Reader(PopplerPdf):
            async def _run_command(self, args, deadline, **kw):
                if args[0] == 'pdfimages':
                    raise PdfReadError('synthetic image reader failure')
                return b'<pdf2xml><page number="1"><text family="Arial" size="30">Font</text></page></pdf2xml>'

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'synthetic.pdf'
            path.write_bytes(b'%PDF-1.4')
            with self.assertLogs('facade_check.adapters.pdf_metadata', level='WARNING'):
                result = await PopplerMetadata(pdf_runner=Reader()).read_available(path, (PageGeometry(1, 420, 297),))
            self.assertEqual(result[1].fonts[0].text, 'Font')
            self.assertFalse(result[1].images)

    async def test_invalid_bbox_in_one_page_does_not_reassign_other_pages(self):
        class Reader(PopplerPdf):
            async def _run_command(self, args, deadline, **kw):
                return b'''<doc><page><line><word xMin="invalid" yMin="1" xMax="9" yMax="9">Wrong</word></line></page>
                <page><line><word xMin="1" yMin="1" xMax="9" yMax="9">Second</word></line></page></doc>'''

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'synthetic.pdf'
            path.write_bytes(b'%PDF-1.4')
            result, issues = await Reader().text_for_pages(path, (PageGeometry(1, 420, 297), PageGeometry(2, 420, 297)))
            self.assertEqual(result[2].text, 'Second')
            self.assertEqual(set(result), {2})
            self.assertEqual(set(issues), {1})

    async def test_ocr_does_not_erase_a_native_heading_conflict(self):
        from facade_check.application.text_recovery import recover_text

        candidate = stamped(19, '3D-визуализация', [word('Фотофиксация', 60, 30)])

        class Reader:
            async def read(self, path, geometry):
                return stamped(19, '3D-визуализация').text

        recovered, diagnostics = await recover_text(Path('synthetic.pdf'), [candidate], {}, Reader(),
                                                     seconds=1, concurrency=1)
        self.assertEqual(recovered[0].sheet, 19)
        self.assertIsNone(recovered[0].kind)
        self.assertTrue(recovered[0].identity_conflicted)
        self.assertEqual(diagnostics[0].outcome, Outcome.NOT_CHECKED)
