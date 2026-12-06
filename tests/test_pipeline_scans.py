import asyncio
from contextlib import ExitStack
from io import BytesIO
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from PIL import Image, ImageDraw, ImageFont

from facade_check.adapters.files import LocalArtifacts
from facade_check.adapters.ocr import TesseractOcr
from facade_check.adapters.pdf_metadata import PopplerMetadata
from facade_check.adapters.poppler import PopplerPdf
from facade_check.adapters.sqlite import SqliteInspections
from facade_check.application.inspection import RunInspection
from facade_check.application.submission import SubmitInspection
from facade_check.application.text_recovery import recover_text
from facade_check.domain.models import ObjectCard, PageFacts, PageGeometry, PageText, Word
from facade_check.rules.sheets import EXPECTED, check_completeness, identify
from test_ocr import _build_pdf_with_pages, _tesseract_has_langs


_FONT = Path('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf')


def scan(title: str, number: int | None = None) -> Image.Image:
    image = Image.new('RGB', (1680, 1188), 'white')
    painter = ImageDraw.Draw(image)
    font = ImageFont.truetype(str(_FONT), 40)
    painter.text((110, 80), f'Лист {number}. {title}' if number is not None else title, font=font, fill='black')
    painter.text((110, 160), 'Проектная документация объекта', font=font, fill='black')
    painter.text((110, 230), 'Адрес: улица Лесная, дом 73', font=font, fill='black')
    return image


@unittest.skipUnless(_FONT.is_file() and shutil.which('pdfinfo') and shutil.which('pdftoppm')
                     and shutil.which('tesseract') and _tesseract_has_langs('tesseract', ('rus', 'eng')),
                     'Poppler, DejaVu Sans and Russian Tesseract are required')
class ScanPipelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_scanned_mixed_unreadable_and_reordered_pages(self):
        width, height = 1191, 842
        with ExitStack() as stack:
            cover = stack.enter_context(scan('Паспорт фасада'))
            photos = stack.enter_context(scan('Фотофиксация', 18))
            info = stack.enter_context(scan('Общие данные', 1))
            blank = stack.enter_context(Image.new('RGB', (1680, 1188), 'white'))
            image_operator = f'q {width} 0 0 {height} 0 0 cm /Im1 Do Q'.encode()
            native_header = b' BT /F1 11 Tf 60 18 Td (Architectural office project edition footer) Tj ET'
            content = _build_pdf_with_pages([
                (width, height, image_operator, (*photos.size, photos.tobytes())),
                (width, height, image_operator, (*cover.size, cover.tobytes())),
                (width, height, image_operator + native_header, (*info.size, info.tobytes())),
                (width, height, image_operator, (*blank.size, blank.tobytes())),
            ])
        with TemporaryDirectory() as directory:
            base = Path(directory)
            repo = SqliteInspections(base / 'db'); repo.initialize()
            artifacts = LocalArtifacts(base / 'files')
            iid = SubmitInspection(repo, artifacts, 50_000_000).execute(
                ObjectCard('ул. Лесная, 73', '54:35:001010:25', 'IV', False), BytesIO(content))
            repo.claim(None)
            pdf = PopplerPdf()
            await RunInspection(repo, artifacts, pdf, None, ocr=TesseractOcr(timeout=12, render_scale_to=1700),
                                metadata=PopplerMetadata(pdf_runner=pdf)).execute(iid)
            item = repo.get(iid)
        self.assertIsNone(item['error'])
        self.assertEqual([page['sheet'] for page in item['pages']], [18, 0, 1, None])
        self.assertEqual([page['text_source'] for page in item['pages']], ['ocr', 'ocr', 'hybrid', None])
        self.assertEqual(item['status'], 'partial')
        findings = [r for r in item['results'] if r['outcome'] == 'finding']
        self.assertIn('package_count', {r['rule_id'] for r in findings})
        self.assertFalse(any(r['rule_id'] == 'completeness' for r in findings))
        self.assertTrue(any(r['rule_id'] == 'text_readability' and r['evidence']['page'] == 4 for r in item['results']))
        self.assertLess(item['duration_seconds'], 120)


class CompletenessTests(unittest.IsolatedAsyncioTestCase):
    def test_one_known_ocr_variant_of_3d_does_not_change_native_text(self):
        text = 'Лист 19. 3)-визуализация'
        for source, kind in [('ocr', EXPECTED[19]), ('pdf_text', None)]:
            page = PageFacts(PageGeometry(1, 420, 297), PageText(text, (Word(text, 1, 1, 400, 10),), 1190, 842, source))
            result = identify(page)
            self.assertEqual((result.sheet, result.kind, result.excerpt), (19, kind, text))

    async def test_two_readable_duplicates_do_not_hide_definite_missing_page(self):
        text = PageText('known', (Word('known', 1, 1, 2, 2),), 10, 10)
        pages = [PageFacts(PageGeometry(i, 420, 297), text, i - 1, EXPECTED[i - 1]) for i in range(1, 21) if i != 8]
        pages.append(PageFacts(PageGeometry(21, 420, 297), text, 4, EXPECTED[4]))
        results = {r.evidence.sheet: r.outcome for r in check_completeness(pages)}
        self.assertEqual(results[7], 'finding')
        self.assertEqual(results[4], 'finding')
        self.assertEqual(results[20], 'not_checked')

    async def test_mixed_text_cannot_reclassify_an_already_readable_native_heading(self):
        native = PageText('Лист 19. Фотофиксация', (Word('Лист 19. Фотофиксация', 30, 30, 200, 42),), 1191, 842)
        page = identify(PageFacts(PageGeometry(3, 420, 297), native))

        class Reader:
            async def read(self, path, geometry):
                return PageText('3D-визуализация', (Word('3D-визуализация', 220, 48, 390, 62),), 1191, 842, 'ocr')

        recovered, diagnostics = await recover_text(Path('unused.pdf'), [page], {}, Reader(), seconds=1, concurrency=1)
        self.assertFalse(diagnostics)
        result = recovered[0]
        self.assertEqual((result.sheet, result.kind, result.identity_source), (19, EXPECTED[18], 'pdf_text'))
        self.assertEqual(result.text.source, 'hybrid')
        self.assertEqual(check_completeness(recovered)[19].evidence.source, 'pdf_text')

    async def test_ocr_timeout_preserves_input_and_reports_unknown(self):
        class Slow:
            async def read(self, path, page):
                await asyncio.sleep(1)
                raise AssertionError('Not cancelled')
        pages = [PageFacts(PageGeometry(1, 420, 297), None)]
        recovered, results = await recover_text(Path('unused.pdf'), pages, {}, Slow(), seconds=.01, concurrency=1)
        self.assertEqual(recovered, pages)
        self.assertEqual(results[0].outcome, 'not_checked')
