import unittest

from facade_check.domain.models import ObjectCard, Outcome, PageFacts, PageGeometry, PageText
from facade_check.rules.annex import check_annex
from facade_check.rules.sheets import EXPECTED


class AnnexTests(unittest.TestCase):
    def test_parcel_number_is_not_inferred_from_the_building_number(self):
        card = ObjectCard('ул. Садовая, 4', '54:35:100:4', 'III', False)
        for text, outcome in (
            ('Кадастровый номер земельного участка, на котором расположен объект:\n54:35:100:4; '
             'кадастровый номер здания: 54:35:222:4', Outcome.PASSED),
            ('Кадастровый номер участка: 54:35:100:9; кадастровый номер объекта: 54:35:100:4', Outcome.FINDING),
            ('Кадастровый номер участка: —; кадастровый номер объекта: 54:35:100:4', Outcome.NOT_CHECKED),
            ('Кадастровый номер участка — кадастровый номер здания: 54:35:100:4', Outcome.NOT_CHECKED),
            ('Кадастровый номер участка: 54:35:100:4; кадастровый номер участка: 54:35:100:9', Outcome.NOT_CHECKED),
        ):
            with self.subTest(text=text):
                page = PageFacts(PageGeometry(2, 420, 297), PageText(text, (), 1190, 842), 1, EXPECTED[1])
                self.assertEqual(check_annex([page], card)[0].outcome, outcome)

    def test_film_note_is_not_inferred_from_a_mention(self):
        card = ObjectCard('ул. Садовая, 4', '54:35:100:4', 'III', False)
        for text, expected in (
            ('Декоративная плёнка на поверхности остекления — запрещена.', Outcome.PASSED),
            ('ДЕКОРАТИВНАЯ ПЛЕНКА НА ПОВЕРХНОСТИ\nОСТЕКЛЕНИЯ – ЗАПРЕЩЕНА', Outcome.PASSED),
            ('Вывеска с внутренней стороны остекления.', Outcome.NOT_CHECKED),
            ('Декоративная плёнка на поверхности остекления не запрещена.', Outcome.NOT_CHECKED),
            ('Декоративная плёнка на поверхности остекления. Работы запрещены ночью.', Outcome.NOT_CHECKED),
        ):
            page = PageFacts(PageGeometry(12, 420, 297), PageText(text, (), 1190, 842), 11, EXPECTED[11])
            result = next(r for r in check_annex([page], card) if r.rule_id == 'decorative_film')
            self.assertEqual(result.outcome, expected)
