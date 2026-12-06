from __future__ import annotations

from datetime import date
import unittest
from dataclasses import replace

from facade_check.domain.models import (
    Outcome,
    PageFacts,
    PageGeometry,
    PageText,
    Word,
)
from facade_check.rules.formal import check_formal
from facade_check.rules.sheets import EXPECTED

try:
    from facade_check.domain.models import FontSpan, ImageOccurrence, PageMetadata
except ImportError:
    from facade_check.adapters.pdf_metadata import FontSpan, ImageOccurrence, PageMetadata


def _geom(page: int) -> PageGeometry:
    return PageGeometry(page, 420.0, 297.0)


def _by_id(pages: list[PageFacts], metadata: dict[int, PageMetadata], *, as_of: date) -> dict[str, object]:
    results = check_formal(pages, metadata, as_of=as_of, include_raster_quality=True)
    return {r.rule_id: r for r in results}


def _valid_title_page(page_num: int = 1) -> tuple[PageFacts, PageMetadata]:
    geom = _geom(page_num)
    page = PageFacts(geom, PageText('ПАСПОРТ ФАСАДОВ', (), 1190.0, 842.0), 0, EXPECTED[0])
    meta = PageMetadata(
        page_num,
        geom,
        fonts=(FontSpan('ПАСПОРТ ФАСАДОВ', 'ArialMT', 14.0, 180.0, 110.0),),
        images=(
            ImageOccurrence(page_num, 1500, 1500, 600.0, 600.0, 'image'),
            ImageOccurrence(page_num, 1500, 1500, 600.0, 600.0, 'mask'),
        ),
    )
    return page, meta


def _valid_general_page(
    page_num: int = 2,
    situation_text: str = 'Ситуационная план-схема. Масштаб 1:2000',
    stamp_text: str = 'Выполнил М 1:200',
) -> tuple[PageFacts, PageMetadata]:
    geom = _geom(page_num)
    words = (
        Word(situation_text, 700.0, 40.0, 1020.0, 55.0),
        Word('Пояснительная записка', 600.0, 340.0, 820.0, 355.0),
        Word('Год постройки: 1998', 600.0, 380.0, 780.0, 395.0),
        Word(stamp_text, 650.0, 760.0, 900.0, 775.0),
    )
    page = PageFacts(geom, PageText('', words, 1190.0, 842.0), 1, EXPECTED[1])
    meta = PageMetadata(
        page_num,
        geom,
        fonts=(
            FontSpan('Пояснительная записка', 'Arial-BoldMT', 14.0, 220.0, 120.0),
            FontSpan('Год постройки: 1998', 'ArialMT', 11.0, 220.0, 135.0),
            FontSpan('Выполнил', 'ArialNarrow', 9.0, 240.0, 270.0),
        ),
        images=(),
    )
    return page, meta


def _valid_photo_page(
    page_num: int = 19,
    captions: tuple[tuple[str, float, float], ...] = (
        ('Главный фасад, ул. Советская, 12, 15.01.2026', 80.0, 360.0),
        ('Дворовой фасад, ул. Советская, 12, 2026-02-10', 680.0, 360.0),
    ),
    images: tuple[ImageOccurrence, ...] | None = None,
) -> tuple[PageFacts, PageMetadata]:
    geom = _geom(page_num)
    words = [Word('Фотофиксация', 450.0, 30.0, 650.0, 45.0)]
    fonts = [FontSpan('Фотофиксация', 'Arial', 14.0, 160.0, 15.0)]
    for text, x0, y0 in captions:
        words.append(Word(text, x0, y0, x0 + 260.0, y0 + 14.0))
        fonts.append(FontSpan(text, 'ArialMT', 10.5, x0 * 0.35, y0 * 0.35))
    words.append(Word('Выполнил 05.12.2018', 700.0, 760.0, 900.0, 775.0))
    fonts.append(FontSpan('Выполнил 05.12.2018', 'ArialNarrow', 8.5, 250.0, 270.0))

    if images is None:
        images = tuple(
            ImageOccurrence(page_num, 3456, 2304, 350.0, 350.0, 'image')
            for _ in captions
        )
    page = PageFacts(geom, PageText('', tuple(words), 1190.0, 842.0), 18, EXPECTED[18])
    meta = PageMetadata(page_num, geom, fonts=tuple(fonts), images=images)
    return page, meta


class FormalRulesPositiveTests(unittest.TestCase):
    def test_all_four_rules_pass_on_compliant_synthetic_album(self) -> None:
        p1, m1 = _valid_title_page(1)
        p2, m2 = _valid_general_page(2, 'Ситуационный план М 1:2000')
        p15_geom = _geom(15)
        p15 = PageFacts(p15_geom, PageText('Ведомость отделки', (), 1190.0, 842.0), 14, EXPECTED[14])
        m15 = PageMetadata(
            15,
            p15_geom,
            fonts=(
                FontSpan('Ведомость существующей отделки', 'Arial Book', 14.0, 120.0, 25.0),
                FontSpan('Цоколь RAL 7024', 'ArialNarrow', 10.0, 60.0, 90.0),
            ),
            images=(),
        )
        p19, m19 = _valid_photo_page(
            19,
            captions=(
                ('Главный фасад, ул. Ленина, 7, 15.01.2026', 80.0, 360.0),
                ('Дворовой фасад, ул. Ленина, 7, 10 марта 2026 г.', 680.0, 360.0),
            ),
            images=(
                ImageOccurrence(19, 3456, 2304, 350.0, 350.0, 'image'),
                ImageOccurrence(19, 1080, 1920, 300.0, 300.0, 'image'),
                ImageOccurrence(19, 1080, 1920, 300.0, 300.0, 'mask'),
            ),
        )
        p20_geom = _geom(20)
        p20 = PageFacts(p20_geom, None, 19, EXPECTED[19])
        m20 = PageMetadata(
            20,
            p20_geom,
            fonts=(FontSpan('3D-визуализация', 'Arial', 14.0, 150.0, 20.0),),
            images=(ImageOccurrence(20, 1600, 900, 320.0, 320.0, 'image'),),
        )

        res = _by_id([p1, p2, p15, p19, p20], {1: m1, 2: m2, 15: m15, 19: m19, 20: m20}, as_of=date(2026, 4, 15))
        self.assertEqual(set(res.keys()), {'fonts', 'situation_scale', 'photo_age', 'raster_quality'})
        for rule_id, item in res.items():
            self.assertEqual(item.outcome, Outcome.PASSED, msg=f'{rule_id}: {item.message}')


class FontsRuleTests(unittest.TestCase):
    def test_font_family_and_size_violations_yield_finding(self) -> None:
        cases = [
            ('TimesNewRomanPSMT', 14.0, 0, FontSpan('ПАСПОРТ ФАСАДОВ', 'TimesNewRomanPSMT', 14.0, 180.0, 110.0)),
            ('ArialNarrow heading', 14.0, 0, FontSpan('ПАСПОРТ ФАСАДОВ', 'ArialNarrow', 14.0, 180.0, 110.0)),
            ('Heading wrong pt', 18.0, 0, FontSpan('ПАСПОРТ ФАСАДОВ', 'Arial', 18.0, 180.0, 110.0)),
            ('Table wrong pt', 6.0, 14, FontSpan('Цоколь', 'ArialNarrow', 6.0, 50.0, 100.0)),
            ('Explanatory Narrow', 11.0, 1, FontSpan('Год постройки: 1995', 'ArialNarrow', 11.0, 220.0, 135.0)),
            ('Explanatory 8 pt', 8.0, 1, FontSpan('Год постройки: 1995', 'Arial', 8.0, 220.0, 135.0)),
        ]
        for label, _, sheet, bad_span in cases:
            with self.subTest(label=label):
                geom = _geom(1)
                page = PageFacts(geom, None, sheet, EXPECTED[sheet])
                meta = PageMetadata(1, geom, fonts=(bad_span,))
                res = _by_id([page], {1: meta}, as_of=date(2026, 4, 15))
                self.assertEqual(res['fonts'].outcome, Outcome.FINDING)

    def test_font_evidence_reports_estimated_size_and_requirement(self) -> None:
        page, meta = _valid_title_page()
        changed = replace(meta.fonts[0], size_pt=44 / 3)
        result = _by_id([page], {1: replace(meta, fonts=(changed,))}, as_of=date(2026, 4, 15))['fonts']
        self.assertEqual(result.outcome, Outcome.FINDING)
        self.assertIn('около 14,7 pt', result.evidence.quote)
        self.assertIn('Требуется Arial / Arial Book, 14 pt', result.message)

    def test_cover_roles_are_not_guessed_from_position(self) -> None:
        page, meta = _valid_title_page()
        issuer = FontSpan('Управление архитектуры', 'Arial', 18.0, 180, 60)
        result = _by_id([page], {1: replace(meta, fonts=(issuer, *meta.fonts))}, as_of=date(2026, 4, 15))
        self.assertEqual(result['fonts'].outcome, Outcome.NOT_CHECKED)
        self.assertNotIn('raster_quality', {r.rule_id for r in check_formal([page], {1: meta}, as_of=date.today())})

    def test_unknown_font_unclassified_role_or_scan_cannot_pass(self) -> None:
        geom = _geom(1)
        # Unknown CIDFont
        p1 = PageFacts(geom, None, 0, EXPECTED[0])
        m1 = PageMetadata(1, geom, fonts=(FontSpan('ПАСПОРТ ФАСАДОВ', 'CIDFont+F1', 14.0, 180.0, 110.0),))
        self.assertEqual(_by_id([p1], {1: m1}, as_of=date(2026, 4, 15))['fonts'].outcome, Outcome.NOT_CHECKED)

        # Missing size_pt
        m_no_size = PageMetadata(1, geom, fonts=(FontSpan('ПАСПОРТ ФАСАДОВ', 'Arial', None, 180.0, 110.0),))
        self.assertEqual(_by_id([p1], {1: m_no_size}, as_of=date(2026, 4, 15))['fonts'].outcome, Outcome.NOT_CHECKED)

        # Scanned page (empty fonts)
        m_scan = PageMetadata(1, geom, fonts=())
        self.assertEqual(_by_id([p1], {1: m_scan}, as_of=date(2026, 4, 15))['fonts'].outcome, Outcome.NOT_CHECKED)

        # Unclassified role span on facade sheet
        p3 = PageFacts(_geom(3), None, 2, EXPECTED[2])
        m3 = PageMetadata(3, _geom(3), fonts=(FontSpan('1234', 'Arial', 11.0, 100.0, 100.0),))
        self.assertEqual(_by_id([p3], {3: m3}, as_of=date(2026, 4, 15))['fonts'].outcome, Outcome.NOT_CHECKED)


class SituationScaleRuleTests(unittest.TestCase):
    def test_situation_scale_intersection_and_disagreement(self) -> None:
        cases = [
            ('Ситуационный план М 1:2000', Outcome.PASSED, ()),
            ('Ситуационный план М 1:500', Outcome.FINDING, ()),
            ('Ситуационный план М 1:10000', Outcome.FINDING, ()),
            ('Ситуационный план М 1:1000', Outcome.NOT_CHECKED, ('1:1000–1:2000', '1:2000–1:5000')),
            ('Ситуационный план М 1:1500', Outcome.NOT_CHECKED, ('1:1000–1:2000', '1:2000–1:5000')),
            ('Ситуационный план М 1:3000', Outcome.NOT_CHECKED, ('1:1000–1:2000', '1:2000–1:5000')),
            ('Ситуационный план М 1:5000', Outcome.NOT_CHECKED, ('1:1000–1:2000', '1:2000–1:5000')),
        ]
        for text, expected_outcome, expected_phrases in cases:
            with self.subTest(text=text):
                p2, m2 = _valid_general_page(2, situation_text=text)
                res = _by_id([p2], {2: m2}, as_of=date(2026, 4, 15))['situation_scale']
                self.assertEqual(res.outcome, expected_outcome)
                for phrase in expected_phrases:
                    self.assertIn(phrase, res.message)

    def test_stamp_scale_is_not_treated_as_situation_scale(self) -> None:
        p2, m2 = _valid_general_page(2, situation_text='Ситуационный план', stamp_text='Масштаб 1:200')
        res = _by_id([p2], {2: m2}, as_of=date(2026, 4, 15))['situation_scale']
        self.assertEqual(res.outcome, Outcome.NOT_CHECKED)

    def test_scale_is_bound_to_map_caption_not_drawing_list(self) -> None:
        page, meta = _valid_general_page(2, 'Ситуационная план-схема. Масштаб (1:2000)')
        unrelated = (Word('Перечень чертежей М 1:200', 480, 40, 673, 55),
                     Word('Фасад М 1:250', 550, 120, 700, 135))
        page = replace(page, text=replace(page.text, words=unrelated + page.text.words))
        res = _by_id([page], {2: meta}, as_of=date(2026, 4, 15))['situation_scale']
        self.assertEqual(res.outcome, Outcome.PASSED)
        self.assertEqual(res.evidence.quote, '1:2000')

    def test_conflicting_situation_scales_yield_not_checked(self) -> None:
        p2, m2 = _valid_general_page(2, situation_text='Ситуационный план 1:1000 / 1:2000')
        res = _by_id([p2], {2: m2}, as_of=date(2026, 4, 15))['situation_scale']
        self.assertEqual(res.outcome, Outcome.NOT_CHECKED)

    def test_split_situation_caption_pairs_explicit_scale_below_in_same_column(self) -> None:
        geom = _geom(2)
        words = (
            Word('Ситуационная', 678.0, 14.1, 795.0, 35.8),
            Word('план-схема', 802.0, 14.1, 900.0, 35.8),
            Word('с', 907.0, 14.1, 918.0, 35.8),
            Word('размещением', 925.0, 14.1, 1030.0, 35.8),
            Word('объекта.', 1037.0, 14.1, 1105.4, 35.8),
            Word('Ведомость чертежей и документов основного комплекта.', 82.7, 26.6, 553.6, 48.3),
            Word('Масштаб', 652.2, 30.8, 725.0, 52.5),
            Word('(1:2000)', 731.0, 30.8, 799.0, 52.5),
            Word('Фасад М 1:200', 82.7, 120.0, 260.0, 138.0),
            Word('План координационных осей.', 678.0, 342.9, 922.1, 364.6),
            Word('Масштаб 1:200', 678.0, 370.0, 790.0, 390.0),
            Word('Выполнил М 1:200', 650.0, 760.0, 900.0, 775.0),
        )
        page = PageFacts(geom, PageText('', words, 1190.55, 841.89), 1, EXPECTED[1])
        meta = PageMetadata(2, geom, fonts=(), images=())
        res = _by_id([page], {2: meta}, as_of=date(2026, 4, 15))['situation_scale']
        self.assertEqual(res.outcome, Outcome.PASSED)
        self.assertEqual(res.evidence.quote, '1:2000')

    def test_split_situation_caption_preserves_finding_and_competing_scales(self) -> None:
        geom = _geom(2)
        for scale_line, expected_outcome in (
            ('Масштаб 1:500', Outcome.FINDING),
            ('М 1:1000 / 1:2000', Outcome.NOT_CHECKED),
            ('Масштаб: 1:1000', Outcome.NOT_CHECKED),
        ):
            with self.subTest(scale_line=scale_line):
                words = (
                    Word('Ситуационная план-схема', 680.0, 15.0, 960.0, 35.0),
                    Word(scale_line, 660.0, 36.0, 820.0, 56.0),
                )
                page = PageFacts(geom, PageText('', words, 1190.0, 842.0), 1, EXPECTED[1])
                meta = PageMetadata(2, geom, fonts=(), images=())
                res = _by_id([page], {2: meta}, as_of=date(2026, 4, 15))['situation_scale']
                self.assertEqual(res.outcome, expected_outcome)

    def test_split_situation_caption_without_positions_is_not_assumed_same_column(self) -> None:
        geom = _geom(2)
        text = PageText('Ситуационная план-схема с размещением объекта.\nМасштаб (1:2000)', (), 1190.0, 842.0)
        page = PageFacts(geom, text, 1, EXPECTED[1])
        res = _by_id([page], {}, as_of=date(2026, 4, 15))['situation_scale']
        self.assertEqual(res.outcome, Outcome.NOT_CHECKED)

    def test_nearby_competing_explicit_lines_are_not_silently_resolved(self) -> None:
        geom = _geom(2)
        words = (Word('Ситуационная план-схема', 680, 15, 960, 35),
                 Word('Масштаб 1:2000', 680, 35, 820, 55),
                 Word('Масштаб 1:2500', 680, 55, 820, 75))
        page = PageFacts(geom, PageText('', words, 1190, 842), 1, EXPECTED[1])
        res = _by_id([page], {}, as_of=date(2026, 4, 15))['situation_scale']
        self.assertEqual(res.outcome, Outcome.NOT_CHECKED)

    def test_split_situation_caption_rejects_false_pairings(self) -> None:
        geom = _geom(2)
        cases = (
            (
                'other_column',
                (
                    Word('Ситуационная план-схема', 680.0, 15.0, 960.0, 35.0),
                    Word('Масштаб (1:2000)', 120.0, 38.0, 260.0, 58.0),
                ),
            ),
            (
                'distant_below',
                (
                    Word('Ситуационная план-схема', 680.0, 15.0, 960.0, 35.0),
                    Word('Масштаб (1:2000)', 680.0, 150.0, 820.0, 170.0),
                ),
            ),
            (
                'intervening_same_column',
                (
                    Word('Ситуационная план-схема', 680.0, 15.0, 960.0, 35.0),
                    Word('Примечание к схеме', 680.0, 42.0, 880.0, 62.0),
                    Word('Масштаб (1:2000)', 680.0, 68.0, 820.0, 88.0),
                ),
            ),
            (
                'stamp_scale',
                (
                    Word('Ситуационная план-схема', 680.0, 720.0, 960.0, 740.0),
                    Word('Масштаб (1:2000)', 680.0, 745.0, 820.0, 765.0),
                ),
            ),
            (
                'bare_ratio_without_label',
                (
                    Word('Ситуационная план-схема', 680.0, 15.0, 960.0, 35.0),
                    Word('1:2000', 680.0, 38.0, 750.0, 58.0),
                ),
            ),
            (
                'non_scale_line_text',
                (
                    Word('Ситуационная план-схема', 680.0, 15.0, 960.0, 35.0),
                    Word('Фасад М 1:2000', 680.0, 38.0, 840.0, 58.0),
                ),
            ),
            (
                'scale_above_caption',
                (
                    Word('Масштаб (1:2000)', 680.0, 15.0, 820.0, 35.0),
                    Word('Ситуационная план-схема', 680.0, 38.0, 960.0, 58.0),
                ),
            ),
        )
        for label, words in cases:
            with self.subTest(label=label):
                page = PageFacts(geom, PageText('', words, 1190.0, 842.0), 1, EXPECTED[1])
                meta = PageMetadata(2, geom, fonts=(), images=())
                res = _by_id([page], {2: meta}, as_of=date(2026, 4, 15))['situation_scale']
                self.assertEqual(res.outcome, Outcome.NOT_CHECKED)

        separate_blocks = PageFacts(
            geom,
            PageText('Ситуационная план-схема\n\nМасштаб (1:2000)', (), 1190.0, 842.0),
            1,
            EXPECTED[1],
        )
        res_blocks = _by_id([separate_blocks], {2: PageMetadata(2, geom)}, as_of=date(2026, 4, 15))['situation_scale']
        self.assertEqual(res_blocks.outcome, Outcome.NOT_CHECKED)


class PhotoAgeRuleTests(unittest.TestCase):
    def test_calendar_month_boundaries_and_disagreement(self) -> None:
        as_of = date(2026, 4, 15)
        # Exactly 3 calendar months (15.01.2026) -> PASSED under both
        p_ok, m_ok = _valid_photo_page(19, (('Главный фасад, 15.01.2026', 80.0, 360.0),))
        self.assertEqual(_by_id([p_ok], {19: m_ok}, as_of=as_of)['photo_age'].outcome, Outcome.PASSED)

        # Older than 3 calendar months (14.01.2026) but <= 6 months -> NOT_CHECKED explaining both
        p_mid, m_mid = _valid_photo_page(19, (('Главный фасад, 14.01.2026', 80.0, 360.0),))
        res_mid = _by_id([p_mid], {19: m_mid}, as_of=as_of)['photo_age']
        self.assertEqual(res_mid.outcome, Outcome.NOT_CHECKED)
        self.assertIn('3 мес.', res_mid.message)
        self.assertIn('6 мес.', res_mid.message)

        # Exactly 6 calendar months (15.10.2025) -> still <= 6 mo, > 3 mo -> NOT_CHECKED
        p_6m, m_6m = _valid_photo_page(19, (('Главный фасад, 15.10.2025', 80.0, 360.0),))
        self.assertEqual(_by_id([p_6m], {19: m_6m}, as_of=as_of)['photo_age'].outcome, Outcome.NOT_CHECKED)

        # Older than 6 calendar months (14.10.2025) -> FINDING under both
        p_old, m_old = _valid_photo_page(19, (('Главный фасад, 14.10.2025', 80.0, 360.0),))
        self.assertEqual(_by_id([p_old], {19: m_old}, as_of=as_of)['photo_age'].outcome, Outcome.FINDING)

        # Month-end clamping: as_of=2026-05-31 minus 3 months -> 2026-02-28
        p_feb, m_feb = _valid_photo_page(19, (('Главный фасад, 28.02.2026', 80.0, 360.0),))
        self.assertEqual(_by_id([p_feb], {19: m_feb}, as_of=date(2026, 5, 31))['photo_age'].outcome, Outcome.PASSED)

    def test_stamp_and_other_sheet_dates_never_yield_finding_or_pass(self) -> None:
        # Stamp has 05.12.2018, captions have no dates -> NOT_CHECKED (never FINDING)
        p19, m19 = _valid_photo_page(
            19,
            captions=(('Главный фасад, ул. Кирова, 10', 80.0, 360.0),),
        )
        p1, m1 = _valid_title_page(1)
        res = _by_id([p1, p19], {1: m1, 19: m19}, as_of=date(2026, 4, 15))['photo_age']
        self.assertEqual(res.outcome, Outcome.NOT_CHECKED)

    def test_ambiguous_unattached_future_and_incomplete_coverage_cannot_pass_or_false_fail(self) -> None:
        as_of = date(2026, 4, 15)
        # Ambiguous MM.YYYY date -> NOT_CHECKED
        p_amb, m_amb = _valid_photo_page(19, (('Главный фасад, 02.2020', 80.0, 360.0),))
        self.assertEqual(_by_id([p_amb], {19: m_amb}, as_of=as_of)['photo_age'].outcome, Outcome.NOT_CHECKED)

        # Ambiguous slash DD/MM vs MM/DD -> NOT_CHECKED
        p_slash, m_slash = _valid_photo_page(19, (('Главный фасад, 05/06/2020', 80.0, 360.0),))
        self.assertEqual(_by_id([p_slash], {19: m_slash}, as_of=as_of)['photo_age'].outcome, Outcome.NOT_CHECKED)

        # Unattached date without caption context -> NOT_CHECKED
        p_unatt, m_unatt = _valid_photo_page(
            19,
            captions=(('01.01.2019', 80.0, 360.0),),
            images=(ImageOccurrence(19, 3456, 2304, 350.0, 350.0, 'image'),),
        )
        self.assertEqual(_by_id([p_unatt], {19: m_unatt}, as_of=as_of)['photo_age'].outcome, Outcome.NOT_CHECKED)

        # Incomplete coverage: 2 photos, 1 recent caption + 1 undated caption -> NOT_CHECKED
        p_inc, m_inc = _valid_photo_page(
            19,
            captions=(
                ('Главный фасад, 01.03.2026', 80.0, 360.0),
                ('Дворовой фасад, ул. Мира', 680.0, 360.0),
            ),
        )
        self.assertEqual(_by_id([p_inc], {19: m_inc}, as_of=as_of)['photo_age'].outcome, Outcome.NOT_CHECKED)

        # Incomplete coverage WITH one explicitly expired >6m caption -> FINDING
        p_inc_old, m_inc_old = _valid_photo_page(
            19,
            captions=(
                ('Главный фасад, 01.03.2024', 80.0, 360.0),
                ('Дворовой фасад, ул. Мира', 680.0, 360.0),
            ),
        )
        self.assertEqual(_by_id([p_inc_old], {19: m_inc_old}, as_of=as_of)['photo_age'].outcome, Outcome.FINDING)

        # Future date -> NOT_CHECKED
        p_fut, m_fut = _valid_photo_page(19, (('Главный фасад, 01.05.2026', 80.0, 360.0),))
        self.assertEqual(_by_id([p_fut], {19: m_fut}, as_of=as_of)['photo_age'].outcome, Outcome.NOT_CHECKED)


class RasterQualityRuleTests(unittest.TestCase):
    def test_low_res_photo_and_low_dpi_insert_yield_finding(self) -> None:
        # Photo < 1920x1080 even at high DPI -> FINDING
        p_px, m_px = _valid_photo_page(
            19,
            captions=(('Главный фасад, 01.03.2026', 80.0, 360.0),),
            images=(ImageOccurrence(19, 1280, 720, 400.0, 400.0, 'image'),),
        )
        self.assertEqual(_by_id([p_px], {19: m_px}, as_of=date(2026, 4, 15))['raster_quality'].outcome, Outcome.FINDING)

        # Photo >= 1920x1080 but < 300 dpi -> FINDING
        p_dpi, m_dpi = _valid_photo_page(
            19,
            captions=(('Главный фасад, 01.03.2026', 80.0, 360.0),),
            images=(ImageOccurrence(19, 3456, 2304, 250.0, 250.0, 'image'),),
        )
        self.assertEqual(_by_id([p_dpi], {19: m_dpi}, as_of=date(2026, 4, 15))['raster_quality'].outcome, Outcome.FINDING)

        # 3D render insert < 300 dpi -> FINDING
        geom20 = _geom(20)
        p20 = PageFacts(geom20, None, 19, EXPECTED[19])
        m20 = PageMetadata(20, geom20, images=(ImageOccurrence(20, 3456, 2304, 250.0, 250.0, 'image'),))
        self.assertEqual(_by_id([p20], {20: m20}, as_of=date(2026, 4, 15))['raster_quality'].outcome, Outcome.FINDING)

    def test_full_scan_under_native_stamp_is_not_an_individual_photo(self) -> None:
        page, meta = _valid_photo_page(
            19, (('Главный фасад, 01.03.2026', 80.0, 360.0),),
            images=(ImageOccurrence(19, 1654, 1169, 100.0, 100.0, 'image'),),
        )
        out = _by_id([page], {19: meta}, as_of=date(2026, 4, 15))
        self.assertEqual(out['raster_quality'].outcome, Outcome.NOT_CHECKED)
        self.assertEqual(out['photo_age'].outcome, Outcome.NOT_CHECKED)

    def test_non_photo_and_unidentified_rasters_are_not_assumed_photos(self) -> None:
        # Sheet 18 has 2 valid photos + 1 small 150x150 logo -> logo is NOT flagged as <1920x1080 photo; yields NOT_CHECKED
        p19, m19 = _valid_photo_page(
            19,
            captions=(
                ('Главный фасад, 01.03.2026', 80.0, 360.0),
                ('Дворовой фасад, 01.03.2026', 680.0, 360.0),
            ),
            images=(
                ImageOccurrence(19, 3456, 2304, 350.0, 350.0, 'image'),
                ImageOccurrence(19, 3456, 2304, 350.0, 350.0, 'image'),
                ImageOccurrence(19, 150, 150, 600.0, 600.0, 'image'),
            ),
        )
        res_logo = _by_id([p19], {19: m19}, as_of=date(2026, 4, 15))['raster_quality']
        self.assertEqual(res_logo.outcome, Outcome.NOT_CHECKED)

        # Unidentified sheet purpose (kind=None) -> numeric check NOT applied -> NOT_CHECKED
        geom = _geom(5)
        p_unknown_purpose = PageFacts(geom, None, 18, None)
        m_unknown_purpose = PageMetadata(5, geom, images=(ImageOccurrence(5, 640, 480, 96.0, 96.0, 'image'),))
        self.assertEqual(
            _by_id([p_unknown_purpose], {5: m_unknown_purpose}, as_of=date(2026, 4, 15))['raster_quality'].outcome,
            Outcome.NOT_CHECKED,
        )

        # Missing DPI -> NOT_CHECKED
        p_no_dpi, m_no_dpi = _valid_photo_page(
            19,
            captions=(('Главный фасад, 01.03.2026', 80.0, 360.0),),
            images=(ImageOccurrence(19, 3456, 2304, None, None, 'image'),),
        )
        self.assertEqual(
            _by_id([p_no_dpi], {19: m_no_dpi}, as_of=date(2026, 4, 15))['raster_quality'].outcome,
            Outcome.NOT_CHECKED,
        )


if __name__ == '__main__':
    unittest.main()
