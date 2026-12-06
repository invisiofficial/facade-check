from dataclasses import asdict
import importlib.util
import io
from pathlib import Path
import socket
import unittest
from unittest.mock import patch

from jinja2 import Environment, FileSystemLoader

from facade_check.adapters import report_pdf
from facade_check.entrypoints.web import (
    _COVERAGE_LABELS,
    _METHOD_LABELS,
    _OUTCOME_LABELS,
    _REVIEW_LABELS,
    _STATUS_LABELS,
    _VERDICT_LABELS,
)
from facade_check.rules.catalog import CATALOG
from facade_check.rules.coverage import instruction_coverage

HAS_WEASYPRINT = importlib.util.find_spec('weasyprint') is not None and report_pdf.HTML is not None
HAS_PYPDF = importlib.util.find_spec('pypdf') is not None
HAS_PIL = importlib.util.find_spec('PIL') is not None

_TEMPLATES_DIR = Path(__file__).resolve().parents[1] / 'src' / 'facade_check' / 'entrypoints' / 'templates'


def _render_report_html() -> str:
    env = Environment(loader=FileSystemLoader(str(_TEMPLATES_DIR)), autoescape=True)
    env.globals.update(
        status_labels=_STATUS_LABELS,
        outcome_labels=_OUTCOME_LABELS,
        verdict_labels=_VERDICT_LABELS,
        review_labels=_REVIEW_LABELS,
        method_labels=_METHOD_LABELS,
        coverage_labels=_COVERAGE_LABELS,
        rule_catalog={key: asdict(entry) for key, entry in CATALOG.items()},
    )
    inspection = {
        'id': '0123456789abcdef0123456789abcdef',
        'status': 'completed',
        'phase': 'Готово',
        'ruleset_version': 'reglament-poc-2',
        'vision_model': None,
        'created_at': '2026-01-01T10:00:00+00:00',
        'duration_seconds': 1.5,
        'finalized_at': '2026-01-01T10:05:00+00:00',
        'verdict': 'revision',
        'error': None,
        'card': {
            'address': 'г. Новосибирск, ул. Ленина, 12',
            'cadastral_number': '54:35:000000:123',
            'territory_category': 'II',
            'is_heritage': False,
        },
        'pages': [
            {
                'number': 1,
                'sheet': 1,
                'kind': 'Титульный лист',
                'width_mm': 420.0,
                'height_mm': 297.0,
            },
        ],
        'results': [
            {
                'id': 'r1',
                'rule_id': 'format',
                'outcome': 'finding',
                'message': 'Неверный формат листа А3.',
                'evidence': {
                    'page': 1,
                    'sheet': 1,
                    'quote': 'Формат 297x420',
                    'preview': True,
                },
            },
            {
                'id': 'r2',
                'rule_id': 'scale',
                'outcome': 'passed',
                'message': 'Масштаб соответствует.',
                'evidence': {
                    'page': 2,
                    'sheet': 2,
                    'quote': 'М 1:200',
                    'preview': True,
                },
            },
        ],
        'reviews': {
            'r1': {
                'decision': 'confirmed',
                'reason': 'Подтверждено экспертом',
            },
        },
        'instruction_coverage': [asdict(row) for row in instruction_coverage('reglament-poc-2')],
    }
    return env.get_template('report.html').render(inspection=inspection)


def _make_jpeg() -> bytes:
    if HAS_PIL:
        from PIL import Image

        buf = io.BytesIO()
        Image.new('RGB', (120, 80), color=(24, 96, 168)).save(buf, format='JPEG')
        return buf.getvalue()
    # Minimal valid 1x1 JPEG when Pillow is absent.
    return bytes.fromhex(
        'ffd8ffe000104a46494600010100000100010000ffdb004300030202020202030202020303030304'
        '060404040404080606050609080a0a090809090a0c0f0c0a0b0e0b09090d110d0e0f101011100a0c'
        '12131210130f101010ffc0000b080001000101011100ffc400140001000000000000000000000000'
        '00000009ffc40014100100000000000000000000000000000000ffda0008010100003f00d2cf20ffd9'
    )


@unittest.skipUnless(HAS_WEASYPRINT, 'weasyprint is not installed')
class ReportPdfTests(unittest.TestCase):
    def test_renders_jinja_report_with_russian_print_style_and_missing_preview(self):
        html = _render_report_html()
        jpeg_bytes = _make_jpeg()
        requested_pages: list[int] = []

        def preview(page: int) -> bytes | None:
            requested_pages.append(page)
            if page == 1:
                return jpeg_bytes
            return None

        with patch.object(socket, 'create_connection', side_effect=AssertionError('network forbidden')):
            pdf_bytes = report_pdf.render_pdf(html, preview)

        self.assertTrue(pdf_bytes.startswith(b'%PDF-'))
        self.assertIn(b'%%EOF', pdf_bytes[-1024:])
        self.assertEqual(requested_pages, [1, 2])

        if HAS_PYPDF:
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(pdf_bytes))
            self.assertGreaterEqual(len(reader.pages), 2)
            extracted = '\n'.join(page.extract_text() or '' for page in reader.pages)

            # Russian content across metadata, catalog details, reviews, and preview appendix.
            self.assertIn('Отчёт о проверке паспорта фасадов', extracted)
            self.assertIn('г. Новосибирск', extracted)
            self.assertIn('указано в карточке', extracted)
            self.assertIn('Неверный формат листа А3.', extracted)
            self.assertIn('Метод проверки', extracted)
            self.assertIn('Подтверждено экспертом', extracted)
            self.assertIn('Приложение: превью страниц документа', extracted)
            self.assertIn('Превью страницы 2', extracted)

            # Removed PoC disclaimer / matrix and hidden print controls.
            self.assertNotIn('Юридически значимым документом не является.', extracted)
            self.assertNotIn('Покрытие этапов Инструкции № 2', extracted)
            self.assertNotIn('Вернуться к проверке', extracted)
            self.assertNotIn('Печать / Сохранить PDF', extracted)
            self.assertNotIn('Новая проверка', extracted)

            embedded_images = [img.data for page in reader.pages for img in page.images]
            self.assertTrue(embedded_images)

    def test_deduplicates_preview_images_when_multiple_results_share_page(self):
        env = Environment(loader=FileSystemLoader(str(_TEMPLATES_DIR)), autoescape=True)
        env.globals.update(
            status_labels=_STATUS_LABELS,
            outcome_labels=_OUTCOME_LABELS,
            verdict_labels=_VERDICT_LABELS,
            review_labels=_REVIEW_LABELS,
            method_labels=_METHOD_LABELS,
            coverage_labels=_COVERAGE_LABELS,
            rule_catalog={key: asdict(entry) for key, entry in CATALOG.items()},
        )
        inspection = {
            'id': '0123456789abcdef0123456789abcdef',
            'status': 'completed',
            'phase': 'Готово',
            'ruleset_version': 'reglament-3',
            'vision_model': None,
            'created_at': '2026-01-01T10:00:00+00:00',
            'duration_seconds': 1.0,
            'finalized_at': '2026-01-01T10:05:00+00:00',
            'verdict': 'revision',
            'error': None,
            'card': {
                'address': 'г. Новосибирск, ул. Ленина, 12',
                'cadastral_number': '54:35:000000:123',
                'territory_category': 'II',
                'is_heritage': True,
            },
            'pages': [
                {'number': 1, 'sheet': 1, 'kind': 'Титульный лист', 'width_mm': 420.0, 'height_mm': 297.0},
            ],
            'results': [
                {
                    'id': 'r1',
                    'rule_id': 'format',
                    'outcome': 'finding',
                    'message': 'Неверный формат.',
                    'evidence': {'page': 1, 'sheet': 1, 'quote': '297x420', 'preview': True},
                },
                {
                    'id': 'r2',
                    'rule_id': 'visual',
                    'outcome': 'not_checked',
                    'message': 'Нужна проверка.',
                    'evidence': {'page': 1, 'sheet': 1, 'quote': 'Стр. 1', 'preview': True},
                },
            ],
            'reviews': {'r1': {'decision': 'confirmed', 'reason': 'Подтверждено'}},
            'instruction_coverage': [],
        }
        html = env.get_template('report.html').render(inspection=inspection)
        self.assertEqual(html.count('/api/v1/inspections/0123456789abcdef0123456789abcdef/pages/1/preview'), 1)
        self.assertEqual(html.count('href="#preview-page-1"'), 2)

        jpeg_bytes = _make_jpeg()
        requested_pages: list[int] = []

        def preview(page: int) -> bytes | None:
            requested_pages.append(page)
            return jpeg_bytes if page == 1 else None

        with patch.object(socket, 'create_connection', side_effect=AssertionError('network forbidden')):
            pdf_bytes = report_pdf.render_pdf(html, preview)

        self.assertEqual(requested_pages, [1])
        if HAS_PYPDF:
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(pdf_bytes))
            unique_images = {img.name for page in reader.pages for img in page.images}
            self.assertEqual(len(unique_images), 1)
            extracted = '\n'.join(page.extract_text() or '' for page in reader.pages)
            self.assertIn('Да (ОКН)', extracted)
            self.assertIn('указано в карточке', extracted)

    def test_fetcher_allows_project_css_and_preview_only(self):
        jpeg_bytes = _make_jpeg()
        fetcher = report_pdf._RestrictedURLFetcher(lambda page: jpeg_bytes if page == 3 else None)

        css_resp = fetcher.fetch('https://report.invalid/static/app.css')
        self.assertEqual(css_resp.content_type, 'text/css')
        self.assertIn(b'@media print', css_resp.read())

        img_resp = fetcher.fetch('https://report.invalid/api/v1/inspections/abc-123/pages/3/preview')
        self.assertEqual(img_resp.content_type, 'image/jpeg')
        self.assertEqual(img_resp.read(), jpeg_bytes)

        with self.assertRaises(report_pdf.URLFetchingError):
            fetcher.fetch('https://report.invalid/api/v1/inspections/abc-123/pages/4/preview')

        disallowed_urls = [
            'https://example.com/static/app.css',
            'http://report.invalid/static/app.css',
            'http://127.0.0.1:8000/api/v1/inspections/abc/pages/1/preview',
            'file:///etc/passwd',
            'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==',
            'https://report.invalid/static/status.js',
            'https://report.invalid/static/../entrypoints/web.py',
            'https://report.invalid/api/v1/inspections/abc/pages/0/preview',
            'https://report.invalid/api/v1/inspections/abc/pages/1/preview?raw=1',
            'https://report.invalid/api/v1/inspections/abc/pages/1/preview#frag',
            'https://user@report.invalid/static/app.css',
        ]
        for url in disallowed_urls:
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    fetcher.fetch(url)

    def test_render_pdf_blocks_remote_file_data_and_base_override(self):
        called: list[int] = []
        html = """<!DOCTYPE html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <base href="https://evil.invalid/">
  <link rel="stylesheet" href="file:///etc/passwd">
  <style>@import url("https://evil.invalid/leak.css");</style>
</head>
<body>
  <p>Безопасный текст на русском</p>
  <img src="https://evil.invalid/pixel.png" alt="remote-blocked">
  <img src="file:///etc/hostname" alt="file-blocked">
  <img src="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==" alt="data-blocked">
  <img src="/static/other.png" alt="static-blocked">
</body>
</html>"""

        with patch.object(socket, 'create_connection', side_effect=AssertionError('network forbidden')):
            pdf_bytes = report_pdf.render_pdf(html, lambda page: called.append(page) or None)

        self.assertTrue(pdf_bytes.startswith(b'%PDF-'))
        self.assertEqual(called, [])

        if HAS_PYPDF:
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(pdf_bytes))
            extracted = '\n'.join(page.extract_text() or '' for page in reader.pages)
            self.assertIn('Безопасный текст на русском', extracted)
            self.assertEqual(sum(len(page.images) for page in reader.pages), 0)
