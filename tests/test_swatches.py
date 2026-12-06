import unittest

from facade_check.domain.colorimetry import Palette, srgb_to_lab
from facade_check.domain.models import PageFacts, PageGeometry, PageText
from facade_check.rules.swatches import check_swatches
from test_colors import _header_words, _row_words


class SwatchTests(unittest.TestCase):
    def test_cielab_known_endpoints(self):
        self.assertEqual(srgb_to_lab((0, 0, 0)), (0, 0, 0))
        lightness, a, b = srgb_to_lab((255, 255, 255))
        self.assertAlmostEqual(lightness, 100, places=3)
        self.assertAlmostEqual(a, 0, places=3)
        self.assertAlmostEqual(b, 0, places=3)

    def test_uniform_pixel_patch_is_compared_and_noise_is_unknown(self):
        correct = (37, 67, 129)
        palette = Palette('Synthetic calibration', {'RAL5002': srgb_to_lab(correct)})
        geom = PageGeometry(13, 420, 297)
        words = _header_words() + _row_words('1', 112, ['Стены'], ['Краска'], ['RAL', '5002'])
        page = PageFacts(geom, PageText('', tuple(words), 1190, 842), 14)
        for pixel, expected in ((lambda _: correct, 'passed'), (lambda _: (170, 40, 66), 'finding'),
                                (lambda p: (p[0] % 255, 67, 129), 'not_checked'),
                                (lambda _: (255, 255, 255), 'not_checked')):
            with self.subTest(expected=expected):
                result = check_swatches(page, palette, (1190, 842), pixel)
                self.assertEqual(result[0].outcome, expected)
                self.assertEqual(result[0].evidence.source, 'pixel_sample')
