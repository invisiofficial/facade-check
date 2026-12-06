from __future__ import annotations

import asyncio
import importlib.util
import io
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx

from facade_check.adapters import report_pdf
from facade_check.adapters.files import LocalArtifacts
from facade_check.adapters.sqlite import SqliteInspections
from facade_check.domain.models import (
    Decision,
    Evidence,
    ObjectCard,
    Outcome,
    PageFacts,
    PageGeometry,
    RuleResult,
    Status,
)
from facade_check.entrypoints import web
from facade_check.entrypoints.web import create_app
from facade_check.settings import Settings

HAS_WEASYPRINT = importlib.util.find_spec('weasyprint') is not None and report_pdf.HTML is not None
HAS_PYPDF = importlib.util.find_spec('pypdf') is not None
HAS_PIL = importlib.util.find_spec('PIL') is not None


def _make_jpeg(color: tuple[int, int, int] = (24, 96, 168)) -> bytes:
    if HAS_PIL:
        from PIL import Image

        buf = io.BytesIO()
        Image.new('RGB', (120, 80), color=color).save(buf, format='JPEG')
        return buf.getvalue()
    # Minimal valid 1x1 JPEG when Pillow is absent.
    return bytes.fromhex(
        'ffd8ffe000104a46494600010100000100010000ffdb004300030202020202030202020303030304'
        '060404040404080606050609080a0a090809090a0c0f0c0a0b0e0b09090d110d0e0f101011100a0c'
        '12131210130f101010ffc0000b080001000101011100ffc400140001000000000000000000000000'
        '00000009ffc40014100100000000000000000000000000000000ffda0008010100003f00d2cf20ffd9'
    )


def _sample_card() -> ObjectCard:
    return ObjectCard(
        address='г. Новосибирск, ул. Ленина, 12',
        cadastral_number='54:35:000000:123',
        territory_category='II',
        is_heritage=False,
    )


def _seed_completed_inspection(
    repo: SqliteInspections,
    artifacts: LocalArtifacts,
    inspection_id: str,
    *,
    with_preview_file: bool = True,
    with_ungated_preview_file: bool = True,
) -> None:
    repo.create(inspection_id, _sample_card())
    repo.claim(None)
    repo.save_pages(
        inspection_id,
        [
            PageFacts(PageGeometry(1, 420.0, 297.0), None, sheet=1, kind='Титульный лист'),
            PageFacts(PageGeometry(2, 420.0, 297.0), None, sheet=2, kind='Фасад'),
        ],
    )
    finding = RuleResult(
        id='f1',
        rule_id='format',
        outcome=Outcome.FINDING,
        message='Неверный формат листа А3.',
        evidence=Evidence(page=1, sheet=1, quote='Формат 297x420', preview=True),
    )
    ungated = RuleResult(
        id='r2',
        rule_id='scale',
        outcome=Outcome.PASSED,
        message='Масштаб соответствует.',
        evidence=Evidence(page=2, sheet=2, quote='М 1:200', preview=False),
    )
    missing_preview = RuleResult(
        id='r3',
        rule_id='composition',
        outcome=Outcome.NOT_CHECKED,
        message='Отсутствует превью на диске.',
        evidence=Evidence(page=3, sheet=3, preview=True),
    )
    repo.append_results(inspection_id, [finding, ungated, missing_preview])
    repo.finish(inspection_id, Status.PARTIAL)
    repo.review(inspection_id, 'f1', Decision.CONFIRMED, 'Подтверждено экспертом')
    repo.finalize(inspection_id)

    if with_preview_file:
        p1 = artifacts.preview_path(inspection_id, 1)
        p1.parent.mkdir(parents=True, exist_ok=True)
        p1.write_bytes(_make_jpeg((24, 96, 168)))
    if with_ungated_preview_file:
        p2 = artifacts.preview_path(inspection_id, 2)
        p2.parent.mkdir(parents=True, exist_ok=True)
        p2.write_bytes(_make_jpeg((180, 40, 40)))


class ReportRouteTests(unittest.IsolatedAsyncioTestCase):
    def _setup_app(self, tmp_dir: str):
        settings = Settings(data_dir=Path(tmp_dir))
        repo = SqliteInspections(settings.data_dir / 'inspections.sqlite3')
        repo.initialize()
        artifacts = LocalArtifacts(settings.data_dir / 'files')
        app = create_app(settings)
        return app, repo, artifacts

    def test_access_paths_visibility_by_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            app, repo, artifacts = self._setup_app(tmp_dir)
            queued_id = uuid4().hex
            running_id = uuid4().hex
            done_id = uuid4().hex

            repo.create(queued_id, _sample_card())
            repo.create(running_id, _sample_card())
            repo.claim(None)
            _seed_completed_inspection(repo, artifacts, done_id, with_preview_file=False, with_ungated_preview_file=False)

            # Ensure running_id is running and queued_id is queued by checking DB directly.
            with TestClient(app) as client:
                for active_id in (queued_id, running_id):
                    page = client.get(f'/inspections/{active_id}')
                    self.assertEqual(page.status_code, 200)
                    self.assertNotIn(f'/inspections/{active_id}/report.pdf', page.text)
                    self.assertNotIn(f'/inspections/{active_id}/report"', page.text)

                    rep = client.get(f'/inspections/{active_id}/report')
                    self.assertEqual(rep.status_code, 200)
                    self.assertNotIn(f'/inspections/{active_id}/report.pdf', rep.text)

                done_page = client.get(f'/inspections/{done_id}')
                self.assertEqual(done_page.status_code, 200)
                self.assertIn(f'/inspections/{done_id}/report', done_page.text)
                self.assertEqual(done_page.text.count('Отчёт для печати'), 1)
                self.assertNotIn(f'/inspections/{done_id}/report.pdf', done_page.text)
                self.assertNotIn('Печатная форма', done_page.text)
                self.assertNotIn('Скачать PDF', done_page.text)
                self.assertNotIn('poc-notice', done_page.text)
                self.assertNotIn('<footer', done_page.text)

                done_report = client.get(f'/inspections/{done_id}/report')
                self.assertEqual(done_report.status_code, 200)
                self.assertEqual(done_report.text.count('Печать / Сохранить PDF'), 1)
                self.assertNotIn(f'/inspections/{done_id}/report.pdf', done_report.text)
                self.assertNotIn('Скачать PDF', done_report.text)
                self.assertNotIn('Покрытие этапов Инструкции № 2', done_report.text)
                self.assertNotIn('poc-notice', done_report.text)
                self.assertNotIn('<footer', done_report.text)

    def test_missing_queued_and_running_reject_pdf_render(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            app, repo, _ = self._setup_app(tmp_dir)
            queued_id = uuid4().hex
            running_id = uuid4().hex
            repo.create(running_id, _sample_card())
            claimed = repo.claim(None)
            self.assertEqual(claimed, running_id)
            repo.create(queued_id, _sample_card())

            with (
                patch.object(report_pdf, 'render_pdf', side_effect=AssertionError('render must not run')),
                TestClient(app) as client,
            ):
                missing_hex = client.get(f'/inspections/{"0" * 32}/report.pdf')
                self.assertEqual(missing_hex.status_code, 404)

                missing_other = client.get('/inspections/not-found/report.pdf')
                self.assertEqual(missing_other.status_code, 404)

                queued_resp = client.get(f'/inspections/{queued_id}/report.pdf')
                self.assertEqual(queued_resp.status_code, 409)

                running_resp = client.get(f'/inspections/{running_id}/report.pdf')
                self.assertEqual(running_resp.status_code, 409)

    @unittest.skipUnless(HAS_WEASYPRINT, 'weasyprint is not installed')
    def test_real_pdf_download_with_synthetic_and_minimal_records(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            app, repo, artifacts = self._setup_app(tmp_dir)
            full_id = uuid4().hex
            minimal_id = uuid4().hex

            _seed_completed_inspection(repo, artifacts, full_id)
            repo.create(minimal_id, _sample_card())
            repo.claim(None)
            repo.finish(minimal_id, Status.FAILED, 'PDF не читается.')

            with (
                patch.object(socket, 'create_connection', side_effect=AssertionError('network forbidden')),
                TestClient(app) as client,
            ):
                resp = client.get(f'/inspections/{full_id}/report.pdf')
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(resp.headers.get('content-type'), 'application/pdf')
                self.assertEqual(
                    resp.headers.get('content-disposition'),
                    f'attachment; filename="report-{full_id}.pdf"',
                )
                self.assertEqual(resp.headers.get('cache-control'), 'no-store')
                self.assertEqual(resp.headers.get('x-content-type-options'), 'nosniff')
                self.assertEqual(resp.headers.get('x-frame-options'), 'DENY')
                self.assertEqual(resp.headers.get('referrer-policy'), 'no-referrer')
                self.assertTrue(resp.content.startswith(b'%PDF-'))
                self.assertIn(b'%%EOF', resp.content[-1024:])

                if HAS_PYPDF:
                    from pypdf import PdfReader

                    reader = PdfReader(io.BytesIO(resp.content))
                    extracted = '\n'.join(page.extract_text() or '' for page in reader.pages)
                    normalized = ' '.join(extracted.split())
                    self.assertIn('Отчёт о проверке паспорта фасадов', normalized)
                    self.assertIn('г. Новосибирск, ул. Ленина, 12', normalized)
                    self.assertIn('54:35:000000:123', normalized)
                    self.assertIn('указано в карточке', normalized)
                    self.assertIn('Неверный формат листа А3.', normalized)
                    self.assertIn('Подтверждено экспертом', normalized)
                    self.assertIn('Метод проверки', normalized)
                    self.assertIn('Приложение: превью страниц документа', normalized)
                    self.assertNotIn('Покрытие этапов Инструкции № 2', normalized)
                    self.assertNotIn('Юридически значимым документом не является', normalized)
                    self.assertNotIn('Скачать PDF', normalized)
                    self.assertNotIn('Вернуться к проверке', normalized)
                    self.assertNotIn('Печать / Сохранить PDF', normalized)

                    unique_images = {img.name for page in reader.pages for img in page.images}
                    self.assertEqual(len(unique_images), 1)

                minimal_resp = client.get(f'/inspections/{minimal_id}/report.pdf')
                self.assertEqual(minimal_resp.status_code, 200)
                self.assertEqual(minimal_resp.headers.get('content-type'), 'application/pdf')
                self.assertTrue(minimal_resp.content.startswith(b'%PDF-'))
                self.assertIn(b'%%EOF', minimal_resp.content[-1024:])

    def test_preview_loader_gates_evidence_and_caps_size(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            app, repo, artifacts = self._setup_app(tmp_dir)
            inspection_id = uuid4().hex
            _seed_completed_inspection(repo, artifacts, inspection_id)
            p1 = artifacts.preview_path(inspection_id, 1)
            p1.write_bytes(b'\xff\xd8' + b'0' * 128)

            observed: dict[int, bytes | None] = {}

            def fake_render(html: str, preview):
                self.assertIn(f'/api/v1/inspections/{inspection_id}/pages/1/preview', html)
                observed[1] = preview(1)
                observed[2] = preview(2)
                observed[3] = preview(3)
                observed[99] = preview(99)
                return b'%PDF-1.4\n%%EOF\n'

            with (
                patch.object(web, '_MAX_PREVIEW_BYTES', 64),
                patch.object(report_pdf, 'render_pdf', side_effect=fake_render),
                TestClient(app) as client,
            ):
                resp = client.get(f'/inspections/{inspection_id}/report.pdf')
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(observed, {1: None, 2: None, 3: None, 99: None})

    async def test_bounded_concurrency_and_wait_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            app, repo, artifacts = self._setup_app(tmp_dir)
            inspection_id = uuid4().hex
            _seed_completed_inspection(repo, artifacts, inspection_id, with_preview_file=False, with_ungated_preview_file=False)

            lock = threading.Lock()
            active = 0
            max_active = 0

            def slow_render(html: str, preview) -> bytes:
                nonlocal active, max_active
                with lock:
                    active += 1
                    max_active = max(max_active, active)
                try:
                    time.sleep(0.08)
                    return b'%PDF-1.4\n%%EOF\n'
                finally:
                    with lock:
                        active -= 1

            with patch.object(report_pdf, 'render_pdf', side_effect=slow_render):
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url='http://testserver') as client:
                    responses = await asyncio.gather(
                        *(client.get(f'/inspections/{inspection_id}/report.pdf') for _ in range(6))
                    )
                    self.assertTrue(all(r.status_code == 200 for r in responses))
                    self.assertLessEqual(max_active, web._PDF_CONCURRENCY)
                    self.assertEqual(max_active, web._PDF_CONCURRENCY)

            def very_slow_render(html: str, preview) -> bytes:
                time.sleep(0.25)
                return b'%PDF-1.4\n%%EOF\n'

            with (
                patch.object(web, '_PDF_WAIT_SECONDS', 0.05),
                patch.object(report_pdf, 'render_pdf', side_effect=very_slow_render),
            ):
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url='http://testserver') as client:
                    responses = await asyncio.gather(
                        *(client.get(f'/inspections/{inspection_id}/report.pdf') for _ in range(4))
                    )
                    statuses = sorted(r.status_code for r in responses)
                    self.assertEqual(statuses, [200, 200, 503, 503])
