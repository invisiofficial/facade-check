from pathlib import Path
import shutil
import unittest

from facade_check.adapters.poppler import PopplerPdf
from facade_check.domain.models import ObjectCard, PageFacts, PageGeometry, PageText, Word
from facade_check.rules.annex import check_annex
from facade_check.rules.sheets import EXPECTED, check_format, identify
from facade_check.rules.text_checks import check_declared_scales


class StampTests(unittest.TestCase):
    def _page(self, *words):
        return PageFacts(PageGeometry(3, 1260, 297),
                         PageText(' '.join(w.text for w in words), words, 3572, 842))

    def test_reference_near_wide_stamp_does_not_preempt_unique_pair(self):
        result = identify(self._page(
            Word('лист', 3124, 721, 3142, 731),
            Word('7', 3170, 739, 3178, 749),
            Word('Существующее архитектурно-колористическое решение', 3035, 787, 3320, 798),
            Word('Лист', 3532, 786, 3556, 797),
            Word('2', 3541, 807, 3547, 818),
        ))
        self.assertEqual((result.sheet, result.kind), (2, EXPECTED[2]))

    def test_two_genuine_pairs_remain_ambiguous_even_with_same_number(self):
        for second in ('2', '4'):
            with self.subTest(second=second):
                result = identify(self._page(
                    Word('Лист', 3112, 786, 3136, 797), Word('2', 3121, 807, 3127, 818),
                    Word('Лист', 3532, 786, 3556, 797), Word(second, 3541, 807, 3547, 818),
                ))
                self.assertIsNone(result.sheet)

    def test_two_numbers_under_one_label_remain_ambiguous(self):
        result = identify(self._page(Word('Лист', 3532, 786, 3556, 797),
                                    Word('2', 3540, 804, 3546, 814),
                                    Word('4', 3549, 814, 3555, 824)))
        self.assertIsNone(result.sheet)


class RealWidePassportTest(unittest.IsolatedAsyncioTestCase):
    async def test_wide_pages_are_identified_from_native_text_and_still_fail_a3(self):
        path = Path(__file__).resolve().parents[2] / 'Карла Маркса, 20, корпус 2.pdf'
        if not path.is_file():
            self.skipTest('Original reference passport not supplied')
        if not all(shutil.which(tool) for tool in ('pdfinfo', 'pdftotext')):
            self.skipTest('Poppler not installed')
        pdf = PopplerPdf(timeout=38)
        geometry = await pdf.geometry(path)
        texts = await pdf.text(path)
        pages = [identify(PageFacts(g, texts[g.number])) for g in geometry]
        self.assertEqual([p.sheet for p in pages], list(range(21)))
        self.assertEqual([p.kind for p in pages[:19]], [EXPECTED[i] for i in range(19)])
        self.assertEqual([r.evidence.page for r in check_format(pages) if r.outcome == 'finding'],
                         list(range(3, 15)))
        self.assertEqual([r.outcome for r in check_declared_scales(pages)], ['passed'] * 6)
        card = ObjectCard('Карла Маркса, 20, корпус 2', '54:35:064305:3', 'II', False)
        refs = [r.outcome for r in check_annex(pages, card) if r.rule_id == 'sheet_references']
        self.assertEqual(refs, ['passed'] * 12)
