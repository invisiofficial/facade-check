from __future__ import annotations

import asyncio
import os
from pathlib import Path
import shutil
import struct
import tempfile
import unittest

from facade_check.adapters.poppler import PopplerPdf
from facade_check.application.ports import PdfReadError
from facade_check.domain.models import PageGeometry, PageText, Word

SAMPLE_PDF = Path(os.getenv('PASSPORT_FIXTURE', Path(__file__).resolve().parents[2] / 'Карла Маркса, 10.pdf'))
REGULATION_PDF = Path(os.getenv('REGULATION_FIXTURE', Path(__file__).resolve().parents[2] / 'РЕГЛАМЕНТ-ПАСПОРТОВ-ФАСАДОВ.pdf'))


def _build_pdf(pages: list[tuple[tuple[int, int, int, int], tuple[int, int, int, int] | None, int, bytes]]) -> bytes:
    """Build a valid minimal PDF from (media_box, crop_box, rot, stream_bytes) specs."""
    objects: list[bytes] = []
    # 1: Catalog, 2: Pages, 3: Font
    page_ids = [4 + i * 2 for i in range(len(pages))]
    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects.append(b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")
    objects.append(
        f"2 0 obj\n<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>\nendobj\n".encode()
    )
    objects.append(
        b"3 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n"
    )

    for idx, (media_box, crop_box, rot, stream_data) in enumerate(pages):
        page_id = 4 + idx * 2
        content_id = page_id + 1
        mbox = " ".join(str(v) for v in media_box)
        cbox_part = (
            f" /CropBox [{' '.join(str(v) for v in crop_box)}]"
            if crop_box is not None
            else ""
        )
        rot_part = f" /Rotate {rot}" if rot else ""
        objects.append(
            f"{page_id} 0 obj\n"
            f"<< /Type /Page /Parent 2 0 R /MediaBox [{mbox}]{cbox_part}{rot_part} "
            f"/Contents {content_id} 0 R /Resources << /Font << /F1 3 0 R >> >> >>\n"
            f"endobj\n".encode()
        )
        objects.append(
            f"{content_id} 0 obj\n<< /Length {len(stream_data)} >>\nstream\n".encode()
            + stream_data
            + b"\nendstream\nendobj\n"
        )

    buf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(buf))
        buf.extend(obj)
    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode())
    buf.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode()
    )
    return bytes(buf)


def _jpeg_dimensions(data: bytes) -> tuple[int, int]:
    idx = 2
    while idx < len(data):
        marker = data[idx : idx + 2]
        if marker[0] != 0xFF:
            raise ValueError("Invalid JPEG marker")
        if marker[1] in (0xC0, 0xC2):
            height, width = struct.unpack(">HH", data[idx + 5 : idx + 9])
            return width, height
        seg_len = struct.unpack(">H", data[idx + 2 : idx + 4])[0]
        idx += 2 + seg_len
    raise ValueError("No SOF frame found")


@unittest.skipUnless(all(shutil.which(tool) for tool in ('pdfinfo', 'pdftotext', 'pdftoppm')),
                     'Poppler tools are unavailable')
class PopplerPdfTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_sample_pdf_geometry_text_render(self) -> None:
        if not SAMPLE_PDF.exists():
            self.skipTest("Sample PDF not present")

        adapter = PopplerPdf(timeout=20.0, max_pages=60)
        geom = await adapter.geometry(SAMPLE_PDF)
        self.assertEqual(len(geom), 21)
        self.assertIsInstance(geom[0], PageGeometry)
        self.assertEqual(geom[0].number, 1)
        self.assertAlmostEqual(geom[0].width_mm, 420.0, places=1)
        self.assertAlmostEqual(geom[0].height_mm, 297.0, places=1)

        pages_text = await adapter.text(SAMPLE_PDF)
        self.assertEqual(len(pages_text), 21)
        self.assertIsInstance(pages_text[1], PageText)
        self.assertIn("ПАСПОРТ", pages_text[1].text)
        self.assertIn("ФАСАДОВ", pages_text[1].text)
        self.assertTrue(all(isinstance(w, Word) for w in pages_text[1].words))
        self.assertAlmostEqual(pages_text[1].width, 1190.55, places=2)
        self.assertAlmostEqual(pages_text[1].height, 841.89, places=2)
        self.assertNotIn("ПАСПОРТ ФАСАДОВ", pages_text[2].text)

        with tempfile.TemporaryDirectory() as tmp_dir:
            out_jpg = Path(tmp_dir) / "nested" / "page_1.jpg"
            await adapter.render(SAMPLE_PDF, 1, out_jpg)
            self.assertTrue(out_jpg.exists())
            self.assertFalse(Path(f"{out_jpg}.jpg").exists())
            jpg_bytes = out_jpg.read_bytes()
            self.assertEqual(jpg_bytes[:2], b"\xff\xd8")
            w_px, h_px = _jpeg_dimensions(jpg_bytes)
            self.assertEqual(max(w_px, h_px), 1550)
            self.assertGreater(w_px, h_px)

    async def test_real_pdf_with_control_chars_in_metadata(self) -> None:
        if not REGULATION_PDF.exists():
            self.skipTest("Regulation PDF not present")

        adapter = PopplerPdf()
        pages_text = await adapter.text(REGULATION_PDF)
        self.assertEqual(len(pages_text), 8)
        self.assertTrue(any(p.text for p in pages_text.values()))

    def test_missing_xml_page_node_is_not_treated_as_a_blank_last_page(self):
        adapter = PopplerPdf()
        bbox = b'<html><body><doc><page width="600" height="400"/></doc></body></html>'
        with self.assertRaisesRegex(PdfReadError, 'Expected 2 pages'):
            adapter._build_text_map(bbox, {1: (600, 400), 2: (600, 400)}, 2)

    async def test_cropbox_rotation_and_blank_scan_page(self) -> None:
        pdf_bytes = _build_pdf(
            [
                (
                    (0, 0, 600, 800),
                    (50, 100, 450, 700),
                    90,
                    b"BT /F1 12 Tf 10 20 Td (HiddenOut) Tj 350 650 Td (VisibleRot) Tj ET",
                ),
                (
                    (0, 0, 600, 800),
                    (50, 100, 450, 700),
                    180,
                    b"BT /F1 12 Tf 100 200 Td (UpsideDown) Tj ET",
                ),
                (
                    (0, 0, 500, 700),
                    None,
                    0,
                    b"",
                ),
            ]
        )
        with tempfile.TemporaryDirectory() as tmp_dir:
            pdf_path = Path(tmp_dir) / "synthetic.pdf"
            pdf_path.write_bytes(pdf_bytes)

            adapter = PopplerPdf()
            geom = await adapter.geometry(pdf_path)
            self.assertEqual(len(geom), 3)
            # Page 1: 400x600 CropBox rotated 90 -> 600x400 pts
            self.assertAlmostEqual(geom[0].width_mm, 600.0 * 25.4 / 72.0, places=2)
            self.assertAlmostEqual(geom[0].height_mm, 400.0 * 25.4 / 72.0, places=2)
            # Page 2: 400x600 CropBox rotated 180 -> 400x600 pts
            self.assertAlmostEqual(geom[1].width_mm, 400.0 * 25.4 / 72.0, places=2)
            self.assertAlmostEqual(geom[1].height_mm, 600.0 * 25.4 / 72.0, places=2)

            texts = await adapter.text(pdf_path)
            self.assertEqual(set(texts.keys()), {1, 2, 3})
            self.assertEqual(texts[1].width, 600.0)
            self.assertEqual(texts[1].height, 400.0)
            self.assertIn("VisibleRot", texts[1].text)
            self.assertNotIn("HiddenOut", texts[1].text)
            for word in texts[1].words:
                self.assertGreaterEqual(word.x1, 0.0)
                self.assertLessEqual(word.x0, texts[1].width)
                self.assertGreaterEqual(word.y1, 0.0)
                self.assertLessEqual(word.y0, texts[1].height)

            self.assertIn("UpsideDown", texts[2].text)
            self.assertEqual(texts[3].text, "")
            self.assertEqual(texts[3].words, ())

            out_img = Path(tmp_dir) / "rot90.jpg"
            await adapter.render(pdf_path, 1, out_img)
            w_px, h_px = _jpeg_dimensions(out_img.read_bytes())
            self.assertEqual((w_px, h_px), (1550, 1034))

    async def test_validation_and_malformed_errors(self) -> None:
        adapter = PopplerPdf(max_pages=2)
        with tempfile.TemporaryDirectory() as tmp_dir:
            missing = Path(tmp_dir) / "missing.pdf"
            with self.assertRaises(PdfReadError):
                await adapter.geometry(missing)

            empty = Path(tmp_dir) / "empty.pdf"
            empty.write_bytes(b"")
            with self.assertRaises(PdfReadError):
                await adapter.text(empty)

            garbage = Path(tmp_dir) / "garbage.pdf"
            garbage.write_bytes(b"not a pdf")
            with self.assertRaises(PdfReadError):
                await adapter.geometry(garbage)

            three_pages = _build_pdf(
                [
                    ((0, 0, 200, 200), None, 0, b""),
                    ((0, 0, 200, 200), None, 0, b""),
                    ((0, 0, 200, 200), None, 0, b""),
                ]
            )
            over_limit = Path(tmp_dir) / "three.pdf"
            over_limit.write_bytes(three_pages)
            with self.assertRaises(PdfReadError):
                await adapter.geometry(over_limit)

            one_page = Path(tmp_dir) / "one.pdf"
            one_page.write_bytes(_build_pdf([((0, 0, 200, 200), None, 0, b"")]))
            with self.assertRaises(PdfReadError):
                await adapter.render(one_page, 0, Path(tmp_dir) / "p0.jpg")
            with self.assertRaises(PdfReadError):
                await adapter.render(one_page, 2, Path(tmp_dir) / "p2.jpg")

    async def test_encrypted_pdf_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            dummy_pdf = Path(tmp_dir) / "enc.pdf"
            dummy_pdf.write_bytes(b"%PDF-1.4\n")
            fake_pdfinfo = Path(tmp_dir) / "fake_pdfinfo.py"
            fake_pdfinfo.write_text(
                "#!/usr/bin/env python3\n"
                "print('Pages:           2')\n"
                "print('Encrypted:       yes (print:yes copy:no)')\n"
            )
            os.chmod(fake_pdfinfo, 0o755)

            adapter = PopplerPdf(pdfinfo_bin=str(fake_pdfinfo))
            with self.assertRaises(PdfReadError):
                await adapter.geometry(dummy_pdf)

    async def test_timeout_cancellation_and_output_limit_kill_and_reap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            dummy_pdf = Path(tmp_dir) / "slow.pdf"
            dummy_pdf.write_bytes(b"%PDF-1.4\n")
            pid_file = Path(tmp_dir) / "child.pid"

            slow_bin = Path(tmp_dir) / "slow_pdfinfo.py"
            slow_bin.write_text(
                "#!/usr/bin/env python3\n"
                "import os, pathlib, time\n"
                f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid()))\n"
                "time.sleep(30)\n"
            )
            os.chmod(slow_bin, 0o755)

            # Timeout kills and reaps child
            adapter = PopplerPdf(timeout=0.25, pdfinfo_bin=str(slow_bin))
            with self.assertRaises(PdfReadError):
                await adapter.geometry(dummy_pdf)
            child_pid = int(pid_file.read_text())
            with self.assertRaises(ProcessLookupError):
                os.kill(child_pid, 0)

            # Cancellation kills and reaps child
            pid_file.unlink()
            adapter_cancel = PopplerPdf(timeout=10.0, pdfinfo_bin=str(slow_bin))
            task = asyncio.create_task(adapter_cancel.geometry(dummy_pdf))
            for _ in range(50):
                if pid_file.exists():
                    break
                await asyncio.sleep(0.02)
            self.assertTrue(pid_file.exists())
            cancel_pid = int(pid_file.read_text())
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            with self.assertRaises(ProcessLookupError):
                os.kill(cancel_pid, 0)

            # Output size limit enforced
            flood_bin = Path(tmp_dir) / "flood_pdfinfo.py"
            flood_bin.write_text(
                "#!/usr/bin/env python3\n"
                "import sys\n"
                "sys.stdout.write('A' * 4096)\n"
                "sys.stdout.flush()\n"
            )
            os.chmod(flood_bin, 0o755)
            adapter_small = PopplerPdf(
                timeout=5.0, max_output_bytes=512, pdfinfo_bin=str(flood_bin)
            )
            with self.assertRaises(PdfReadError):
                await adapter_small.geometry(dummy_pdf)


if __name__ == "__main__":
    unittest.main()
