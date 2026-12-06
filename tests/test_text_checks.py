import unittest

from facade_check.domain.models import Outcome, PageFacts, PageGeometry, PageText, Word
from facade_check.rules.coverage import complete_instruction_coverage, instruction_coverage
from facade_check.rules.sheets import EXPECTED
from facade_check.rules.text_checks import check_declared_scales, check_note_fields, check_stamp_labels


class TextChecksTests(unittest.TestCase):
    def test_scale_is_from_matching_stamp_only(self):
        book = [PageFacts(PageGeometry(3, 420, 297), None, 2, EXPECTED[2], 'Фасад М 1:200'),
                PageFacts(PageGeometry(4, 420, 297), None, 3, EXPECTED[3], 'Фасад М 1:500'),
                PageFacts(PageGeometry(5, 420, 297), None, 4, EXPECTED[4], 'М 1:100'),
                PageFacts(PageGeometry(9, 420, 297), None, 8, EXPECTED[2], 'М 1:200'),
                PageFacts(PageGeometry(10, 420, 297), None, 9, EXPECTED[9], 'М 1:200 / М 1:100')]
        result = {r.evidence.sheet: r for r in check_declared_scales(book)}
        self.assertEqual(result[2].outcome, Outcome.PASSED)
        self.assertEqual(result[3].outcome, Outcome.FINDING)
        self.assertTrue(all(result[s].outcome == Outcome.NOT_CHECKED for s in (4, 8, 9, 10)))

    def test_note_is_scoped_and_stamp_labels_are_not_signatures(self):
        words = (Word('Площадь здания: 12 м2', 100, 420, 200, 430),
                 Word('Пояснительная', 600, 430, 675, 440), Word('записка', 680, 430, 730, 440),
                 Word('Год постройки: 1960; Этажность: 5; Объем: 15 151 м 3;', 600, 450, 900, 460),
                 Word('Выполнил', 600, 780, 670, 790), Word('Проверил', 600, 790, 670, 800))
        page = PageFacts(PageGeometry(2, 420, 297), PageText('', words, 1190, 842), 1, EXPECTED[1])
        results = check_note_fields([page])
        self.assertEqual(sum(r.outcome == Outcome.PASSED for r in results), 3)
        self.assertFalse(any(r.outcome == Outcome.FINDING for r in results))
        floors = next(r for r in results if 'этажность' in r.message)
        self.assertEqual(floors.evidence.quote, 'Этажность: 5')
        stamp, = check_stamp_labels([page])
        self.assertEqual(stamp.outcome, Outcome.PASSED)
        self.assertIn('не доказывает', stamp.message)

    def test_note_floors_preserves_single_and_range_values_without_overmatching(self):
        def note_floors_result(note_text: str):
            words = (
                Word('Пояснительная', 600, 430, 675, 440),
                Word('записка', 680, 430, 730, 440),
                Word(note_text, 600, 450, 950, 460),
            )
            page = PageFacts(PageGeometry(2, 420, 297), PageText('', words, 1190, 842), 1, EXPECTED[1])
            return next(r for r in check_note_fields([page]) if 'этажность' in r.message)

        range_cases = (
            (
                'конструктивное решение: стены - кирпичные; - этажность: 3-5; '
                '- строительный объем: 12 902 м 3 ; - площадь здания: 784,46 м 2 ;',
                'этажность: 3-5',
            ),
            ('Этажность: 3 - 5; Объем: 12 902 м 3;', 'Этажность: 3 - 5'),
            ('Этажность: 3–5; Объем: 12 902 м 3;', 'Этажность: 3–5'),
            ('Этажность: 3 – 5; Объем: 12 902 м 3;', 'Этажность: 3 – 5'),
            ('Этажность: 3—5; Объем: 12 902 м 3;', 'Этажность: 3—5'),
            ('Этажность: 3 — 5; Объем: 12 902 м 3;', 'Этажность: 3 — 5'),
            ('Этажность: 3−5; Объем: 12 902 м 3;', 'Этажность: 3−5'),
            ('Этажность: 3 − 5; Объем: 12 902 м 3;', 'Этажность: 3 − 5'),
            ('Этажность: 10-12. Площадь здания: 784,46 м 2;', 'Этажность: 10-12'),
        )
        for text, expected_quote in range_cases:
            with self.subTest(text=text):
                res = note_floors_result(text)
                self.assertEqual(res.outcome, Outcome.PASSED)
                self.assertEqual(res.evidence.quote, expected_quote)

        single_cases = (
            ('Этажность: 5; строительный объем: 15 151 м 3;', 'Этажность: 5'),
            ('Этажность — 5', 'Этажность — 5'),
            ('Этажность: 5 - строительный объем: 15 151 м 3;', 'Этажность: 5'),
            ('Этажность: 5 - 54:35:064315:1;', 'Этажность: 5'),
            ('Этажность: 5 - 784,46 м 2;', 'Этажность: 5'),
            ('Этажность: 5\n- 1960', 'Этажность: 5'),
        )
        for text, expected_quote in single_cases:
            with self.subTest(text=text):
                res = note_floors_result(text)
                self.assertEqual(res.outcome, Outcome.PASSED)
                self.assertEqual(res.evidence.quote, expected_quote)

        missing = note_floors_result('Этажность: — ; строительный объем: 12 902 м 3;')
        self.assertEqual(missing.outcome, Outcome.NOT_CHECKED)
        self.assertIsNone(missing.evidence.quote)

    def test_coverage_is_versioned_and_never_claims_full(self):
        old, new = map(instruction_coverage, ('reglament-poc-1', 'reglament-poc-2'))
        self.assertEqual([stage.step for stage in new], list(range(1, 15)))
        self.assertEqual(old[8].status, 'missing')
        self.assertEqual(new[8].status, 'partial')
        self.assertFalse(complete_instruction_coverage('reglament-poc-2'))
        v4, v5 = map(instruction_coverage, ('reglament-4', 'reglament-5'))
        self.assertEqual([stage.status for stage in v5], [stage.status for stage in v4])
        self.assertEqual([a.step for a, b in zip(v5, v4) if a != b], [7, 11])
        self.assertFalse(complete_instruction_coverage('reglament-5'))
        v6 = instruction_coverage('reglament-6')
        self.assertEqual([stage.status for stage in v6], [stage.status for stage in v5])
        self.assertEqual([a.step for a, b in zip(v6, v5) if a != b], [2, 5, 7, 10])
        self.assertFalse(complete_instruction_coverage('reglament-6'))
        v7 = instruction_coverage('reglament-7')
        self.assertEqual([stage.status for stage in v7], [stage.status for stage in v6])
        self.assertEqual([a.step for a, b in zip(v7, v6) if a != b], [2, 7])
        self.assertFalse(complete_instruction_coverage('reglament-7'))
