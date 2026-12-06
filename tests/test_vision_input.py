from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PIL import Image

from facade_check.application.vision_input import model_input
from facade_check.domain.models import PageFacts, PageGeometry, PageText, Word


class VisionInputTests(unittest.TestCase):
    def test_focused_inputs_keep_full_previews_and_fall_back_without_anchors(self):
        with TemporaryDirectory() as directory:
            preview = Path(directory) / 'preview.jpg'
            with Image.new('RGB', (1200, 850), 'white') as image:
                image.paste('orange', (700, 80, 900, 220))
                image.paste('black', (775, 774, 790, 788))
                image.save(preview)
            original = preview.read_bytes()
            words = (Word('Ситуационная', 675, 15, 790, 36),
                     Word('план-схема', 800, 15, 900, 36),
                     Word('План', 675, 343, 710, 362),
                     Word('координационных', 716, 343, 840, 362),
                     Word('Выполнил', 655, 758, 706, 771),
                     Word('Проверил', 655, 772, 706, 785),
                     Word('Подпись', 766, 744, 808, 757),
                     Word('Дата', 811, 744, 836, 757))
            geom = PageGeometry(2, 420, 297)
            page = PageFacts(geom, PageText('', words, 1200, 850), 1)
            with model_input(preview, page, 'situation_outline') as focused:
                self.assertNotEqual(focused, preview)
                with Image.open(focused) as image:
                    self.assertLess(image.width, 1200)
                    self.assertEqual(image.height, 343)
                    self.assertGreater(image.getpixel((200, 120))[0], 225)
                    self.assertLess(image.getpixel((200, 120))[2], 50)
            self.assertFalse(focused.exists())
            with model_input(preview, page, 'stamp_signatures') as focused:
                self.assertNotEqual(focused, preview)
                with Image.open(focused) as image:
                    self.assertLess(image.height, 100)
                    self.assertLess(image.getpixel((140, 48))[0], 40)
            no_plan_boundary = (words[0], words[1])
            partial = PageFacts(geom, PageText('', no_plan_boundary, 1200, 850), 1)
            for rule in ('situation_outline', 'stamp_signatures'):
                with model_input(preview, partial, rule) as unmodified:
                    self.assertEqual(unmodified, preview)
            self.assertEqual(preview.read_bytes(), original)

    def test_photo_input_retains_all_corners(self):
        with TemporaryDirectory() as directory:
            preview = Path(directory) / 'photo.jpg'
            with Image.new('RGB', (1550, 1096), 'white') as image:
                image.paste('orange', (0, 0, 100, 100))
                image.paste('blue', (1450, 996, 1550, 1096))
                image.save(preview, quality=95)
            page = PageFacts(PageGeometry(19, 420, 297), None, 18)
            with model_input(preview, page, 'sheet_picture_fields') as image_path, Image.open(image_path) as image:
                self.assertAlmostEqual(image.width / image.height, 1550 / 1096, places=2)
                self.assertGreater(image.getpixel((10, 10))[0], 225)
                self.assertGreater(image.getpixel((image.width - 10, image.height - 10))[2], 225)
                self.assertLessEqual(image_path.stat().st_size, preview.stat().st_size)
