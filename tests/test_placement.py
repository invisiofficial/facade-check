from dataclasses import replace
import shutil
import unittest

from test_colors import FIXTURE_PDF, _load_pdf_page_text

from facade_check.domain.models import Evidence, ObjectCard, Outcome, PageFacts, PageGeometry, PageText, Word
from facade_check.rules.municipal import check_municipal, evaluate_measurements
from facade_check.rules.placement import check_equipment_item, check_sign_placement
from facade_check.rules.sheets import EXPECTED


class PlacementTests(unittest.TestCase):
    def setUp(self):
        self.evidence = Evidence(8, 16)

    def test_antenna_and_equipment_not_on_decoration(self):
        text = 'Антенна; Фасад: главный; Основание крепления: элемент декора'
        results = check_equipment_item(text, self.evidence, prospective=True)
        self.assertEqual(sum(r.outcome == Outcome.FINDING for r in results), 2)
        for prospect, value in [(False, text), (True, 'Существующая ' + text),
                                (True, 'Антенна; Фасад: не главный')]:
            self.assertNotIn(Outcome.FINDING, [r.outcome for r in check_equipment_item(value, self.evidence, prospective=prospect)])

    def test_2025_arterial_exception(self):
        spec = 'Наружный кондиционер; Фасад: главный; Улица: магистральная; '
        exception = 'Техническая возможность размещения на дворовом фасаде: нет; '
        self.assertNotIn(Outcome.FINDING, [r.outcome for r in check_equipment_item(
            spec + exception + 'Маскирующее ограждение: предусмотрено', self.evidence, prospective=True)])
        self.assertIn(Outcome.FINDING, [r.outcome for r in check_equipment_item(
            spec + exception + 'Маскирующее ограждение: нет', self.evidence, prospective=True)])
        self.assertNotIn(Outcome.FINDING, [r.outcome for r in check_equipment_item(
            spec, self.evidence, prospective=True)])

    def test_arch_height_boundary_and_conflict(self):
        spec = 'Наружный кондиционер; Размещение: в арочном проёме; Высота от земли: '
        for height, expected in [('299 см', Outcome.FINDING), ('3 м', Outcome.PASSED),
                                 ('3 м; Высота от земли: 2 м', Outcome.NOT_CHECKED)]:
            states = [r.outcome for r in check_equipment_item(spec + height, self.evidence, prospective=True)
                      if 'п. 3.12' in r.message]
            self.assertEqual(states, [expected])

    def test_address_sign_position_thresholds(self):
        sign = ('Адресный указатель; Размещение: на фасаде; Расстояние до карниза: 19 см; '
                'Крепление: открытое; Тип здания: многоквартирный жилой дом')
        results = check_sign_placement(sign, self.evidence, bottom_mm=5000)
        self.assertEqual(sum(r.outcome == Outcome.FINDING for r in results), 2)
        self.assertEqual(sum(r.outcome == Outcome.PASSED for r in results), 1)
        fence = 'Адресный указатель; Размещение: на ограждении индивидуального жилого дома'
        self.assertNotIn(Outcome.FINDING, [r.outcome for r in check_sign_placement(fence, self.evidence, bottom_mm=1500)])
        self.assertIn(Outcome.FINDING, [r.outcome for r in check_sign_placement(fence, self.evidence, bottom_mm=1499)])

    def test_equipment_and_address_flow_from_proposed_sheet(self):
        def page(sheet, text):
            return PageFacts(PageGeometry(sheet + 1, 420, 297), PageText(text, (), 1191, 842), sheet, EXPECTED[sheet])
        result = check_municipal([
            page(16, 'Наружный кондиционер\nМесто расположения: в арочном проёме\nВысота от земли: 2,5 м'),
            page(17, 'Адресный указатель, поле улицы; фон RAL 9003; текст RAL 5002; шрифт Inter; вариант I\n'
                     'Место расположения: на главном фасаде\nВысота от земли: 2,3 м'),
        ], ObjectCard('Лесная, 4', '54:35:123:4', 'IV', False))
        self.assertTrue(any(r.rule_id == 'address_signs' and r.outcome == Outcome.PASSED for r in result))
        self.assertEqual({r.rule_id for r in result if r.outcome == Outcome.FINDING}, {'equipment'})
        self.assertNotIn('address_placement', {r.rule_id for r in result})

    def test_equipment_scheme_labels_do_not_create_distinct_items(self):
        def page(sheet, text):
            return PageFacts(PageGeometry(sheet + 1, 420, 297), PageText(text, (), 1191, 842), sheet, EXPECTED[sheet])
        result = check_municipal([
            page(5, 'Существующее размещение блоков кондиционеров'),
            page(12, 'Перспективное размещение блоков кондиционеров\n(корзины для кондиционеров)'),
        ], ObjectCard('Лесная, 4', '54:35:123:4', 'IV', False))
        equipment = [r for r in result if r.rule_id == 'equipment']
        self.assertEqual(len(equipment), 1)
        self.assertEqual(equipment[0].outcome, Outcome.NOT_CHECKED)
        self.assertEqual(equipment[0].evidence.sheet, 12)
        self.assertIn('корзины', equipment[0].evidence.quote)

    def test_advertising_console_sizes(self):
        args = dict(kind='console', width_mm=501, height_mm=490, bottom_mm=2500)
        for context, result in [(dict(territory_category='II'), Outcome.FINDING),
                                (dict(territory_category='III', build_year=1980), Outcome.PASSED),
                                (dict(territory_category='V', build_year=1980), Outcome.NOT_CHECKED),
                                (dict(territory_category='III', build_year=1959), Outcome.FINDING)]:
            self.assertEqual(evaluate_measurements(**args, **context)[0].outcome, result)

    def test_3979_lighting_scope_requires_explicit_pdf_table_kind(self):
        columns = [(68, '№'), (112, 'Вид'), (138, 'конструкции'), (535, 'Количество'), (599, 'Освещение'),
                   (690, 'Размеры')]
        words = [Word(label, x, 54, x + len(label) * 5, 63) for x, label in columns]
        rows = (
            ('ИК 1', 'Табличка', 'Отсутствует'),
            ('ИК 2', '', 'Отсутствует'),
            ('РК 3', 'Табличка', 'Отсутствует'),
            ('ИК 4', 'Табличка', 'Внутреннее 3500 К'),
            ('ИК 5', 'Информационный стенд', 'Отсутствует'),
            ('ИК 6', 'Иные указатели, содержащие информацию ориентирования в городской среде', 'Внутреннее 3500 К'),
            ('ИК 7', 'Указатель', 'Отсутствует'),
        )
        for i, (pos, kind, light) in enumerate(rows, start=1):
            y = 80 + 25 * i
            words.extend(Word(label, x, y, x + len(label) * 5, y + 9)
                         for x, label in [(68, pos), (99, kind), (540, '1'), (597, light)] if label)
        text = PageText('', tuple(words), 1191, 842)
        page = PageFacts(PageGeometry(18, 420, 297), text, 17, EXPECTED[17])
        card = ObjectCard('Лесная, 4', '54:35:123:4', 'II', False)

        def states(p):
            return {r.message.split(':', 1)[0]: r.outcome for r in check_municipal([p], card)
                    if r.rule_id == 'advertising'}

        self.assertEqual(states(page), {
            'ИК 1': Outcome.NOT_APPLICABLE, 'ИК 2': Outcome.NOT_CHECKED,
            'РК 3': Outcome.NOT_CHECKED, 'ИК 4': Outcome.PASSED, 'ИК 5': Outcome.NOT_CHECKED,
            'ИК 6': Outcome.NOT_APPLICABLE, 'ИК 7': Outcome.NOT_CHECKED,
        })
        self.assertNotIn(Outcome.NOT_APPLICABLE, states(replace(page, text=replace(text, source='ocr'))).values())
        block = PageText('ИК 1 Табличка; Освещение отсутствует', (), 1191, 842)
        self.assertEqual(states(replace(page, text=block)), {'ИК 1': Outcome.NOT_CHECKED})

    @unittest.skipUnless(FIXTURE_PDF.exists() and shutil.which('pdftotext'), 'PDF fixture or pdftotext is not available')
    def test_karla_marxa_10_3979_exceptions_and_consoles(self):
        text = _load_pdf_page_text(FIXTURE_PDF, 18)
        page = PageFacts(PageGeometry(18, 420, 297), text, 17, EXPECTED[17])
        card = ObjectCard('Карла Маркса, 10', '54:35:64245:98', 'II', False)
        results = check_municipal([page], card)
        advertising = [r for r in results if r.rule_id == 'advertising']
        exceptions = [r for r in advertising if r.outcome == Outcome.NOT_APPLICABLE]
        self.assertEqual([r.message.split(':', 1)[0] for r in exceptions], ['ИК 1', 'ИК 2', 'ИК 3', 'ИК 4', 'ИК 7'])
        self.assertTrue(all('3.3.1' in r.message and '2.4' in r.message for r in exceptions[:4]))
        self.assertIn('п. 1.4', exceptions[-1].message)
        self.assertTrue(any(r.message.startswith('ИК 6:') and r.outcome == Outcome.NOT_CHECKED for r in advertising))
        self.assertTrue(any(r.rule_id == 'address_signs' and 'ИК 5' in (r.evidence.quote or '') for r in results))
        findings = [r for r in advertising if r.outcome == Outcome.FINDING]
        self.assertEqual([r.message.split(':', 1)[0] for r in findings], ['РК 9', 'РК 10', 'РК 11'])
        self.assertTrue(all('700×700' in r.message and 'категории II' in r.message for r in findings))

    def test_sign_light_does_not_equate_color_temperature_to_the_whole_clause(self):
        self.assertEqual(evaluate_measurements(kind='sign_light', kelvin=2900, kelvin_max=4000)[0].outcome, Outcome.PASSED)
        result = evaluate_measurements(kind='sign_light', kelvin=4200)[0]
        self.assertEqual(result.outcome, Outcome.NOT_CHECKED)
        self.assertIn('фасаду', result.message)
