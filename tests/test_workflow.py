from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import io
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
import threading
import unittest

from fastapi.testclient import TestClient
from pypdf import PdfWriter

from facade_check.adapters.files import LocalArtifacts
from facade_check.adapters.poppler import PopplerPdf
from facade_check.adapters.sqlite import SqliteInspections
from facade_check.application.inspection import RunInspection
from facade_check.application.ports import PdfReadError
from facade_check.domain.models import ObjectCard, PageFacts, PageGeometry, PageText, Status
from facade_check.entrypoints.web import create_app
from facade_check.settings import Settings


def _poppler_available() -> bool:
    return all(shutil.which(tool) is not None for tool in ("pdfinfo", "pdftotext", "pdftoppm"))


def _make_pdf_bytes(pages: list[tuple[float, float]]) -> bytes:
    writer = PdfWriter()
    for width_pt, height_pt in pages:
        writer.add_blank_page(width=width_pt, height=height_pt)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _make_encrypted_pdf_bytes() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=1190.55, height=841.89)
    writer.encrypt("secret-password")
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _valid_card_form(*, is_heritage: str = "false") -> dict[str, str]:
    return {
        "address": "г. Новосибирск, ул. Ленина, 12",
        "cadastral_number": "54:35:000000:123",
        "territory_category": "II",
        "is_heritage": is_heritage,
    }


def _valid_object_card(*, is_heritage: bool = False) -> ObjectCard:
    return ObjectCard(
        address="г. Новосибирск, ул. Ленина, 12",
        cadastral_number="54:35:000000:123",
        territory_category="II",
        is_heritage=is_heritage,
    )


class _TimeoutGeometryStub:
    async def geometry(self, path: Path) -> tuple[PageGeometry, ...]:
        await asyncio.sleep(0.5)
        return (PageGeometry(1, 420.0, 297.0),)

    async def text(self, path: Path) -> dict[int, PageText]:
        return {}

    async def render(self, path: Path, page: int, output: Path) -> None:
        raise PdfReadError("render unavailable")


class _TimeoutTextAfterPagesStub:
    async def geometry(self, path: Path) -> tuple[PageGeometry, ...]:
        return (PageGeometry(1, 420.0, 297.0),)

    async def text(self, path: Path) -> dict[int, PageText]:
        await asyncio.sleep(0.5)
        return {}

    async def render(self, path: Path, page: int, output: Path) -> None:
        raise PdfReadError("render unavailable")


class _UnavailableTextStub:
    async def geometry(self, path: Path) -> tuple[PageGeometry, ...]:
        return (PageGeometry(1, 420.0, 297.0),)

    async def text(self, path: Path) -> dict[int, PageText]:
        raise PdfReadError("text layer unavailable")

    async def render(self, path: Path, page: int, output: Path) -> None:
        raise PdfReadError("render unavailable")


class WorkflowTests(unittest.IsolatedAsyncioTestCase):
    def _build_env(
        self, tmp_dir: str, *, upload_mb: int = 50
    ) -> tuple[Settings, SqliteInspections, LocalArtifacts]:
        settings = Settings(data_dir=Path(tmp_dir), upload_mb=upload_mb)
        repo = SqliteInspections(settings.data_dir / "inspections.sqlite3")
        artifacts = LocalArtifacts(settings.data_dir / "files")
        return settings, repo, artifacts

    async def test_finalize_rejects_a_decision_body_without_changing_the_record(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            settings, repo, _ = self._build_env(tmp_dir)
            with TestClient(create_app(settings)) as client:
                repo.create('finalize-me', _valid_object_card())
                repo.finish('finalize-me', Status.COMPLETED)
                url = '/api/v1/inspections/finalize-me/finalize'
                response = client.post(url, json={'basis': 'documents_missing', 'reason': 'Нет выписки.'})
                self.assertEqual(response.status_code, 422)
                self.assertIsNone(repo.get('finalize-me')['finalized_at'])
                response = client.post(url)
                self.assertEqual(response.status_code, 200)
                self.assertIsNotNone(response.json()['finalized_at'])
                self.assertTrue({'expert_signature', 'approval', 'cms_enabled'}.isdisjoint(response.json()))
                retired_url = '/api/v1/inspections/finalize-me/signatures/reviewer'
                self.assertEqual(client.get(f'{retired_url}/payload').status_code, 404)
                self.assertEqual(client.post(retired_url).status_code, 404)

    async def test_existing_database_preserves_the_historical_verdict_without_retired_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            settings, repo, _ = self._build_env(tmp_dir)
            repo.initialize()
            repo.create('historical', _valid_object_card())
            repo.finish('historical', Status.COMPLETED)
            finalized_at = '2026-01-15T12:00:00+00:00'
            reason = 'Не представлена выписка.'
            with closing(sqlite3.connect(repo.path)) as db, db:
                db.executescript('''
                    ALTER TABLE inspections ADD COLUMN refusal TEXT;
                    ALTER TABLE inspections ADD COLUMN expert_signature TEXT;
                    ALTER TABLE inspections ADD COLUMN approval TEXT;
                ''')
                db.execute('''UPDATE inspections SET verdict='refusal', finalized_at=?, refusal=?,
                              expert_signature='archived', approval='archived' WHERE id=?''',
                           (finalized_at, json.dumps({'basis': 'documents_missing', 'reason': reason}), 'historical'))

            with TestClient(create_app(settings)) as client:
                url = '/api/v1/inspections/historical'
                response = client.get(url)
                self.assertEqual(response.status_code, 200)
                item = response.json()
                self.assertEqual(item['verdict'], 'refusal')
                self.assertEqual(item['finalized_at'], finalized_at)
                self.assertEqual(item['refusal']['reason'], reason)
                self.assertTrue({'expert_signature', 'approval', 'cms_enabled'}.isdisjoint(item))
                self.assertIn(reason, client.get('/inspections/historical/report').text)
                self.assertEqual(client.post(f'{url}/finalize').json(), item)

    async def test_api_and_form_upload_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            settings, _, _ = self._build_env(tmp_dir)
            app = create_app(settings)
            with TestClient(app) as client:
                health = client.get("/healthz")
                self.assertEqual(health.status_code, 200)
                self.assertEqual(health.json(), {"status": "ok"})
                self.assertEqual(health.headers.get("X-Content-Type-Options"), "nosniff")
                self.assertEqual(health.headers.get("X-Frame-Options"), "DENY")
                self.assertEqual(health.headers.get("Referrer-Policy"), "no-referrer")

                home = client.get("/")
                self.assertEqual(home.status_code, 200)
                self.assertIn('action="/inspections"', home.text)

                bad_pdf = client.post(
                    "/api/v1/inspections",
                    files={"file": ("bad.pdf", b"not a pdf", "application/pdf")},
                    data=_valid_card_form(),
                )
                self.assertEqual(bad_pdf.status_code, 422)
                self.assertEqual(bad_pdf.headers.get("Cache-Control"), "no-store")

                valid_pdf = _make_pdf_bytes([(1190.55, 841.89)])
                bad_card_api = client.post(
                    "/api/v1/inspections",
                    files={"file": ("ok.pdf", valid_pdf, "application/pdf")},
                    data={**_valid_card_form(), "cadastral_number": "invalid-number"},
                )
                self.assertEqual(bad_card_api.status_code, 422)

                bad_card_form = client.post(
                    "/inspections",
                    files={"file": ("ok.pdf", valid_pdf, "application/pdf")},
                    data={**_valid_card_form(), "cadastral_number": "invalid-number"},
                )
                self.assertEqual(bad_card_form.status_code, 422)
                self.assertIn("alert-error", bad_card_form.text)
                self.assertIn("invalid-number", bad_card_form.text)

                self.assertNotIn('name="package_type"', home.text)
                local_change = client.post(
                    "/api/v1/inspections", files={"file": ("ok.pdf", valid_pdf, "application/pdf")},
                    data={**_valid_card_form(), "package_type": "local_change"},
                )
                self.assertEqual(local_change.status_code, 422)
                self.assertIn('полный комплект', local_change.json()['detail'])

                missing = client.get("/api/v1/inspections/00000000000000000000000000000000")
                self.assertEqual(missing.status_code, 404)

        with tempfile.TemporaryDirectory() as tmp_dir:
            small_settings, _, _ = self._build_env(tmp_dir, upload_mb=0)
            small_app = create_app(small_settings)
            with TestClient(small_app) as client:
                too_large = client.post(
                    "/api/v1/inspections",
                    files={"file": ("ok.pdf", _make_pdf_bytes([(1190.55, 841.89)]), "application/pdf")},
                    data=_valid_card_form(),
                )
                self.assertEqual(too_large.status_code, 413)

    @unittest.skipUnless(
        _poppler_available(),
        "Poppler CLI utilities (pdfinfo/pdftotext/pdftoppm) not available",
    )
    async def test_wrong_a3_api_upload_status_review_validation_and_finalization(self) -> None:
        # Page 1 is A3 landscape (420x297mm); page 2 is A4 portrait (210x297mm) -> format finding.
        pdf_bytes = _make_pdf_bytes([(1190.55, 841.89), (595.28, 841.89)])

        with tempfile.TemporaryDirectory() as tmp_dir:
            settings, repo, artifacts = self._build_env(tmp_dir)
            app = create_app(settings)
            with TestClient(app) as client:
                upload_resp = client.post(
                    "/api/v1/inspections",
                    files={"file": ("wrong_a3.pdf", pdf_bytes, "application/pdf")},
                    data=_valid_card_form(is_heritage="false"),
                )
                self.assertEqual(upload_resp.status_code, 202)
                payload = upload_resp.json()
                inspection_id = payload["id"]
                self.assertEqual(payload["status"], "queued")
                self.assertEqual(
                    upload_resp.headers.get("Location"),
                    f"/api/v1/inspections/{inspection_id}",
                )
                self.assertEqual(upload_resp.headers.get("Cache-Control"), "no-store")

                queued_status = client.get(f"/api/v1/inspections/{inspection_id}")
                self.assertEqual(queued_status.status_code, 200)
                self.assertEqual(queued_status.json()["status"], "queued")

                queued_html = client.get(f"/inspections/{inspection_id}")
                self.assertEqual(queued_html.status_code, 200)
                self.assertIn("inspection-poller", queued_html.text)

                # Cannot finalize or review while queued.
                self.assertEqual(
                    client.post(f"/api/v1/inspections/{inspection_id}/finalize").status_code,
                    409,
                )
                self.assertEqual(
                    client.patch(
                        f"/api/v1/inspections/{inspection_id}/findings/nonexistent",
                        json={"decision": "confirmed", "reason": "test"},
                    ).status_code,
                    409,
                )

                claimed_id = repo.claim(None)
                self.assertEqual(claimed_id, inspection_id)
                self.assertIsNone(repo.claim(None))

                runner = RunInspection(repo, artifacts, PopplerPdf(), vision=None)
                await runner.execute(inspection_id)

                done_resp = client.get(f"/api/v1/inspections/{inspection_id}")
                self.assertEqual(done_resp.status_code, 200)
                data = done_resp.json()
                self.assertEqual(data["status"], "partial")
                self.assertIsNotNone(data["duration_seconds"])
                self.assertEqual(len(data["pages"]), 2)
                self.assertAlmostEqual(data["pages"][0]["width_mm"], 420.0, places=1)
                self.assertAlmostEqual(data["pages"][0]["height_mm"], 297.0, places=1)
                self.assertAlmostEqual(data["pages"][1]["width_mm"], 210.0, places=1)
                self.assertAlmostEqual(data["pages"][1]["height_mm"], 297.0, places=1)

                format_results = [r for r in data["results"] if r["rule_id"] == "format"]
                self.assertEqual(len(format_results), 2)
                passed_format = [r for r in format_results if r["outcome"] == "passed"]
                finding_format = [r for r in format_results if r["outcome"] == "finding"]
                self.assertEqual(len(passed_format), 1)
                self.assertEqual(len(finding_format), 1)
                self.assertEqual(finding_format[0]["evidence"]["page"], 2)
                self.assertIn("Ожидается А3", finding_format[0]["message"])

                finding_id = finding_format[0]["id"]
                passed_id = passed_format[0]["id"]

                # Finalize blocked until every finding has a review.
                unreviewed_finalize = client.post(f"/api/v1/inspections/{inspection_id}/finalize")
                self.assertEqual(unreviewed_finalize.status_code, 409)

                # Review validation checks.
                self.assertEqual(
                    client.patch(
                        f"/api/v1/inspections/{inspection_id}/findings/{passed_id}",
                        json={"decision": "confirmed", "reason": "not a finding"},
                    ).status_code,
                    404,
                )
                self.assertEqual(
                    client.patch(
                        f"/api/v1/inspections/{inspection_id}/findings/{finding_id}",
                        json={"decision": "confirmed", "reason": ""},
                    ).status_code,
                    422,
                )
                self.assertEqual(
                    client.patch(
                        f"/api/v1/inspections/{inspection_id}/findings/{finding_id}",
                        json={"decision": "confirmed", "reason": "   "},
                    ).status_code,
                    422,
                )
                self.assertEqual(
                    client.patch(
                        f"/api/v1/inspections/{inspection_id}/findings/{finding_id}",
                        json={"decision": "confirmed", "reason": "x" * 1001},
                    ).status_code,
                    422,
                )
                self.assertEqual(
                    client.patch(
                        f"/api/v1/inspections/{inspection_id}/findings/{finding_id}",
                        json={"decision": "invalid", "reason": "valid reason"},
                    ).status_code,
                    422,
                )

                # Confirm the format finding and finalize.
                review_resp = client.patch(
                    f"/api/v1/inspections/{inspection_id}/findings/{finding_id}",
                    json={"decision": "confirmed", "reason": "  Лист 2 оформлен в А4 вместо А3  "},
                )
                self.assertEqual(review_resp.status_code, 200)
                self.assertEqual(
                    review_resp.json()["reviews"][finding_id],
                    {"decision": "confirmed", "reason": "Лист 2 оформлен в А4 вместо А3"},
                )

                for result in data['results']:
                    if result['rule_id'] == 'package_count':
                        self.assertEqual(client.patch(f'/api/v1/inspections/{inspection_id}/findings/{result["id"]}',
                            json={'decision': 'confirmed', 'reason': 'Проверено число листов'}).status_code, 200)
                finalize_resp = client.post(f"/api/v1/inspections/{inspection_id}/finalize")
                self.assertEqual(finalize_resp.status_code, 200)
                finalized = finalize_resp.json()
                self.assertIsNotNone(finalized["finalized_at"])
                self.assertEqual(finalized["verdict"], "revision")

                # Finalize is idempotent; editing review afterwards is rejected with 409.
                finalize_again = client.post(f"/api/v1/inspections/{inspection_id}/finalize")
                self.assertEqual(finalize_again.status_code, 200)
                self.assertEqual(finalize_again.json()["finalized_at"], finalized["finalized_at"])
                self.assertEqual(
                    client.patch(
                        f"/api/v1/inspections/{inspection_id}/findings/{finding_id}",
                        json={"decision": "rejected", "reason": "too late"},
                    ).status_code,
                    409,
                )

                inspection_html = client.get(f"/inspections/{inspection_id}")
                self.assertEqual(inspection_html.status_code, 200)
                self.assertIn("Возвращается на доработку", inspection_html.text)
                self.assertIn("Лист 2 оформлен в А4 вместо А3", inspection_html.text)
                self.assertNotIn(f"/inspections/{inspection_id}/finalize", inspection_html.text)

                report_html = client.get(f"/inspections/{inspection_id}/report")
                self.assertEqual(report_html.status_code, 200)
                self.assertIn("Возвращается на доработку", report_html.text)
                self.assertIn("54:35:000000:123", report_html.text)
                self.assertNotIn(f"/inspections/{inspection_id}/findings/", report_html.text)

    @unittest.skipUnless(
        _poppler_available(),
        "Poppler CLI utilities (pdfinfo/pdftotext/pdftoppm) not available",
    )
    async def test_wrong_a3_form_upload_reject_finding_and_report(self) -> None:
        # Portrait A3 (297x420mm) instead of landscape A3 (420x297mm).
        pdf_bytes = _make_pdf_bytes([(841.89, 1190.55)])

        with tempfile.TemporaryDirectory() as tmp_dir:
            settings, repo, artifacts = self._build_env(tmp_dir)
            app = create_app(settings)
            with TestClient(app) as client:
                form_resp = client.post(
                    "/inspections",
                    files={"file": ("portrait_a3.pdf", pdf_bytes, "application/pdf")},
                    data=_valid_card_form(is_heritage="true"),
                    follow_redirects=False,
                )
                self.assertEqual(form_resp.status_code, 303)
                location = form_resp.headers["Location"]
                inspection_id = location.rsplit("/", 1)[-1]
                self.assertEqual(location, f"/inspections/{inspection_id}")

                self.assertEqual(repo.claim(None), inspection_id)
                await RunInspection(repo, artifacts, PopplerPdf(), vision=None).execute(inspection_id)

                data = client.get(f"/api/v1/inspections/{inspection_id}").json()
                self.assertEqual(data["status"], "partial")
                findings = [r for r in data["results"] if r["outcome"] == "finding"]
                self.assertCountEqual([row['rule_id'] for row in findings], ['format', 'package_count'])
                findings = [row for row in findings if row['rule_id'] == 'format']
                count = next(row for row in data['results'] if row['rule_id'] == 'package_count')
                self.assertEqual(client.patch(f'/api/v1/inspections/{inspection_id}/findings/{count["id"]}',
                    json={'decision': 'rejected', 'reason': 'Локальное изменение по подтверждённому делу'}).status_code, 200)
                self.assertTrue(
                    any(r["rule_id"] == "scope" and r["outcome"] == "not_checked" for r in data["results"])
                )
                finding_id = findings[0]["id"]

                # HTML form validation for whitespace reason -> 422; finalize before review -> 409.
                bad_review_html = client.post(
                    f"/inspections/{inspection_id}/findings/{finding_id}",
                    data={"decision": "rejected", "reason": "   "},
                )
                self.assertEqual(bad_review_html.status_code, 422)
                self.assertIn("alert-error", bad_review_html.text)

                early_finalize_html = client.post(f"/inspections/{inspection_id}/finalize")
                self.assertEqual(early_finalize_html.status_code, 409)
                self.assertIn("alert-error", early_finalize_html.text)

                # Reject the finding via HTML form, then finalize.
                ok_review_html = client.post(
                    f"/inspections/{inspection_id}/findings/{finding_id}",
                    data={"decision": "rejected", "reason": "Отклонено при проверке формы"},
                    follow_redirects=False,
                )
                self.assertEqual(ok_review_html.status_code, 303)
                self.assertEqual(
                    ok_review_html.headers["Location"],
                    f"/inspections/{inspection_id}#result-{finding_id}",
                )

                finalize_html = client.post(
                    f"/inspections/{inspection_id}/finalize",
                    follow_redirects=False,
                )
                self.assertEqual(finalize_html.status_code, 303)
                self.assertEqual(finalize_html.headers["Location"], f"/inspections/{inspection_id}")

                final_data = client.get(f"/api/v1/inspections/{inspection_id}").json()
                self.assertIsNotNone(final_data["finalized_at"])
                # Incomplete coverage is explicitly escalated without assuming a breach.
                self.assertEqual(final_data["verdict"], "expert")

                report = client.get(f"/inspections/{inspection_id}/report")
                self.assertEqual(report.status_code, 200)
                self.assertIn("Недостаточно покрытия", report.text)
                self.assertIn("Да (ОКН)", report.text)
                self.assertIn("Отклонено при проверке формы", report.text)

    @unittest.skipUnless(
        _poppler_available(),
        "Poppler CLI utilities (pdfinfo/pdftotext/pdftoppm) not available",
    )
    async def test_blank_a3_pdf_workflow_and_finalization(self) -> None:
        # Blank A3 landscape page with no text layer.
        blank_pdf = _make_pdf_bytes([(1190.55, 841.89)])

        with tempfile.TemporaryDirectory() as tmp_dir:
            settings, repo, artifacts = self._build_env(tmp_dir)
            app = create_app(settings)
            with TestClient(app) as client:
                resp = client.post(
                    "/api/v1/inspections",
                    files={"file": ("blank.pdf", blank_pdf, "application/pdf")},
                    data=_valid_card_form(),
                )
                self.assertEqual(resp.status_code, 202)
                inspection_id = resp.json()["id"]

                self.assertEqual(repo.claim(None), inspection_id)
                await RunInspection(repo, artifacts, PopplerPdf(), vision=None).execute(inspection_id)

                data = client.get(f"/api/v1/inspections/{inspection_id}").json()
                self.assertEqual(data["status"], "partial")
                self.assertEqual(len(data["pages"]), 1)
                self.assertIsNone(data["pages"][0]["sheet"])
                self.assertEqual(
                    [r["outcome"] for r in data["results"] if r["rule_id"] == "format"],
                    ["passed"],
                )
                findings = [r for r in data['results'] if r['outcome'] == 'finding']
                self.assertEqual([r['rule_id'] for r in findings], ['package_count'])
                self.assertEqual(client.patch(f'/api/v1/inspections/{inspection_id}/findings/{findings[0]["id"]}',
                    json={'decision': 'rejected', 'reason': 'Требуется повторная подача скана'}).status_code, 200)
                self.assertTrue(any(r["outcome"] == "not_checked" for r in data["results"]))

                # Reviewed findings with incomplete coverage require expert consideration.
                fin = client.post(f"/api/v1/inspections/{inspection_id}/finalize")
                self.assertEqual(fin.status_code, 200)
                self.assertIsNotNone(fin.json()["finalized_at"])
                self.assertEqual(fin.json()["verdict"], "expert")

                report = client.get(f"/inspections/{inspection_id}/report")
                self.assertEqual(report.status_code, 200)
                self.assertIn("Недостаточно покрытия", report.text)

    @unittest.skipUnless(
        _poppler_available(),
        "Poppler CLI utilities (pdfinfo/pdftotext/pdftoppm) not available",
    )
    async def test_unavailable_encrypted_corrupt_and_missing_pdf_fail_cleanly(self) -> None:
        cases = [
            ("encrypted.pdf", _make_encrypted_pdf_bytes(), False),
            ("corrupt.pdf", b"%PDF-1.4\n%corrupted-body-without-xref\n", False),
            ("missing_on_disk.pdf", _make_pdf_bytes([(1190.55, 841.89)]), True),
        ]
        for filename, content, unlink_before_run in cases:
            with self.subTest(filename=filename), tempfile.TemporaryDirectory() as tmp_dir:
                settings, repo, artifacts = self._build_env(tmp_dir)
                app = create_app(settings)
                with TestClient(app) as client:
                    resp = client.post(
                        "/api/v1/inspections",
                        files={"file": (filename, content, "application/pdf")},
                        data=_valid_card_form(),
                    )
                    self.assertEqual(resp.status_code, 202)
                    inspection_id = resp.json()["id"]

                    if unlink_before_run:
                        artifacts.pdf_path(inspection_id).unlink()

                    self.assertEqual(repo.claim(None), inspection_id)
                    await RunInspection(repo, artifacts, PopplerPdf(), vision=None).execute(inspection_id)

                    data = client.get(f"/api/v1/inspections/{inspection_id}").json()
                    self.assertEqual(data["status"], "failed")
                    self.assertEqual(data["pages"], [])
                    self.assertEqual(data["results"], [])
                    self.assertIn("PDF не читается", data["error"])

                    self.assertEqual(
                        client.post(f"/api/v1/inspections/{inspection_id}/finalize").status_code,
                        409,
                    )
                    self.assertEqual(
                        client.patch(
                            f"/api/v1/inspections/{inspection_id}/findings/any",
                            json={"decision": "confirmed", "reason": "x"},
                        ).status_code,
                        409,
                    )

                    page = client.get(f"/inspections/{inspection_id}")
                    self.assertEqual(page.status_code, 200)
                    self.assertIn("PDF не читается", page.text)

                    report = client.get(f"/inspections/{inspection_id}/report")
                    self.assertEqual(report.status_code, 200)
                    self.assertIn("PDF не читается", report.text)

    async def test_sql_single_claim_and_worker_restart_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repo = SqliteInspections(Path(tmp_dir) / "inspections.sqlite3")
            repo.initialize()
            card = _valid_object_card()

            only_id = "0" * 31 + "1"
            repo.create(only_id, card)

            barrier = threading.Barrier(2)

            def try_claim() -> str | None:
                barrier.wait(timeout=5)
                return repo.claim("vision-model-test")

            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda _: try_claim(), range(2)))

            self.assertEqual(sorted(r for r in results if r is not None), [only_id])
            self.assertEqual(results.count(None), 1)
            claimed_item = repo.get(only_id)
            self.assertEqual(claimed_item["status"], Status.RUNNING)
            self.assertEqual(claimed_item["vision_model"], "vision-model-test")

            # FIFO claim order for multiple queued inspections.
            id_a = "a" * 32
            id_b = "b" * 32
            repo.create(id_a, card)
            repo.create(id_b, card)
            self.assertEqual(repo.claim(None), id_a)
            self.assertEqual(repo.claim(None), id_b)
            self.assertIsNone(repo.claim(None))

            # Simulate worker restart with:
            # - only_id: RUNNING with no saved pages -> FAILED
            # - id_a: RUNNING with saved pages -> PARTIAL
            # - id_b: RUNNING then COMPLETED -> remains COMPLETED
            # - id_q: QUEUED -> remains QUEUED
            repo.save_pages(id_a, [PageFacts(PageGeometry(1, 420.0, 297.0), None)])
            repo.finish(id_b, Status.COMPLETED)
            id_q = "c" * 32
            repo.create(id_q, card)

            repo.recover_interrupted()

            recovered_no_pages = repo.get(only_id)
            self.assertEqual(recovered_no_pages["status"], Status.FAILED)
            self.assertEqual(recovered_no_pages["phase"], "Обработка прервана")
            self.assertIn("перезапущен", recovered_no_pages["error"])

            recovered_with_pages = repo.get(id_a)
            self.assertEqual(recovered_with_pages["status"], Status.PARTIAL)
            self.assertEqual(recovered_with_pages["phase"], "Обработка прервана")
            self.assertIn("перезапущен", recovered_with_pages["error"])

            self.assertEqual(repo.get(id_b)["status"], Status.COMPLETED)
            self.assertEqual(repo.get(id_q)["status"], Status.QUEUED)
            self.assertEqual(repo.claim(None), id_q)

    async def test_run_inspection_timeout_and_unavailable_text_stubs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            _, repo, artifacts = self._build_env(tmp_dir)
            repo.initialize()
            card = _valid_object_card()

            # 1. Timeout before pages are saved -> FAILED.
            id_fail = "1" * 32
            repo.create(id_fail, card)
            artifacts.store_pdf(id_fail, io.BytesIO(b"%PDF-1.4\n"), limit=1024)
            repo.claim(None)
            await RunInspection(
                repo, artifacts, _TimeoutGeometryStub(), vision=None, deadline=0.05
            ).execute(id_fail)
            item_fail = repo.get(id_fail)
            self.assertEqual(item_fail["status"], Status.FAILED)
            self.assertIn("Истекло время прогона", item_fail["error"])

            # 2. Timeout after geometry saved pages (while reading text) -> PARTIAL.
            id_partial = "2" * 32
            repo.create(id_partial, card)
            artifacts.store_pdf(id_partial, io.BytesIO(b"%PDF-1.4\n"), limit=1024)
            repo.claim(None)
            await RunInspection(
                repo, artifacts, _TimeoutTextAfterPagesStub(), vision=None, deadline=0.05
            ).execute(id_partial)
            item_partial = repo.get(id_partial)
            self.assertEqual(item_partial["status"], Status.PARTIAL)
            self.assertEqual(len(item_partial["pages"]), 1)
            self.assertIn("Истекло время прогона", item_partial["error"])

            # 3. Unavailable text layer degrades gracefully to PARTIAL with format check passed.
            id_no_text = "3" * 32
            repo.create(id_no_text, card)
            artifacts.store_pdf(id_no_text, io.BytesIO(b"%PDF-1.4\n"), limit=1024)
            repo.claim(None)
            await RunInspection(
                repo, artifacts, _UnavailableTextStub(), vision=None, deadline=5.0
            ).execute(id_no_text)
            item_no_text = repo.get(id_no_text)
            self.assertEqual(item_no_text["status"], Status.PARTIAL)
            self.assertEqual(
                [r["outcome"] for r in item_no_text["results"] if r["rule_id"] == "format"],
                ["passed"],
            )
            self.assertTrue(
                any(r["outcome"] == "not_checked" for r in item_no_text["results"])
            )


if __name__ == "__main__":
    unittest.main()
