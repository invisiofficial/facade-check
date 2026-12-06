from __future__ import annotations

import asyncio
import os
import shutil
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path

from facade_check.adapters.pdf_metadata import (
    FontSpan,
    ImageOccurrence,
    PageMetadata,
    PopplerMetadata,
    normalize_font_family,
)
from facade_check.adapters.poppler import _PT_TO_MM, PopplerPdf
from facade_check.application.ports import PdfReadError
from facade_check.domain.models import PageGeometry

SAMPLE_PDF = Path(
    os.getenv(
        "PASSPORT_FIXTURE",
        Path(__file__).resolve().parents[2] / "Карла Маркса, 10.pdf",
    )
)
REGULATION_PDF = Path(
    os.getenv(
        "REGULATION_FIXTURE",
        Path(__file__).resolve().parents[2] / "РЕГЛАМЕНТ-ПАСПОРТОВ-ФАСАДОВ.pdf",
    )
)
REPORT_PDF = Path(
    os.getenv(
        "REPORT_FIXTURE",
        Path(__file__).resolve().parents[2]
        / "Отчет_СКПФ_Красный_проспект_23_2026_10_19_2.pdf",
    )
)


def _write_executable(path: Path, script_body: str) -> Path:
    path.write_text(script_body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def _build_rich_pdf() -> bytes:
    """Build a 3-page synthetic PDF with subsetted fonts, A3 size, rotation, and images."""
    objects: list[bytes] = []

    # 1: Catalog, 2: Pages (kids: 5, 7, 9)
    objects.append(b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")
    objects.append(
        b"2 0 obj\n<< /Type /Pages /Kids [5 0 R 7 0 R 9 0 R] /Count 3 >>\nendobj\n"
    )
    # 3: Subsetted Helvetica, 4: Subsetted Courier
    objects.append(
        b"3 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /ABCDEF+Helvetica >>\nendobj\n"
    )
    objects.append(
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /XYZQWE+Courier >>\nendobj\n"
    )

    # Page 1: A4 portrait with subsetted fonts and an inline image
    s1 = (
        b"BT /F1 12 Tf 40 780 Td (Title Text) Tj ET\n"
        b"q 100 0 0 50 20 650 cm "
        b"BI /W 4 /H 2 /BPC 8 /CS /G ID \x00\xff\x00\xff\x00\xff\x00\xff EI Q\n"
    )
    objects.append(
        b"5 0 obj\n"
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595.28 841.89] "
        b"/Contents 6 0 R /Resources << /Font << /F1 3 0 R >> >> >>\n"
        b"endobj\n"
    )
    objects.append(
        f"6 0 obj\n<< /Length {len(s1)} >>\nstream\n".encode()
        + s1
        + b"\nendstream\nendobj\n"
    )

    # Page 2: A3 portrait with XObject RGB image and stencil mask
    s2 = (
        b"BT /F2 10 Tf 72 1100 Td (A3 Sheet Note) Tj ET\n"
        b"q 200 0 0 100 50 900 cm /Im1 Do Q\n"
        b"q 50 0 0 50 50 500 cm /Im2 Do Q\n"
    )
    objects.append(
        b"7 0 obj\n"
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 841.89 1190.55] "
        b"/Contents 8 0 R "
        b"/Resources << /Font << /F2 4 0 R >> /XObject << /Im1 11 0 R /Im2 12 0 R >> >> >>\n"
        b"endobj\n"
    )
    objects.append(
        f"8 0 obj\n<< /Length {len(s2)} >>\nstream\n".encode()
        + s2
        + b"\nendstream\nendobj\n"
    )

    # Page 3: A4 rotated 90 degrees, blank content
    s3 = b""
    objects.append(
        b"9 0 obj\n"
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595.28 841.89] /Rotate 90 "
        b"/Contents 10 0 R >>\n"
        b"endobj\n"
    )
    objects.append(
        b"10 0 obj\n<< /Length 0 >>\nstream\n\nendstream\nendobj\n"
    )

    # 11: 2x2 RGB XObject image, 12: 4x2 stencil mask
    rgb_data = bytes([255, 0, 0] * 4)
    objects.append(
        f"11 0 obj\n<< /Type /XObject /Subtype /Image /Width 2 /Height 2 "
        f"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Length {len(rgb_data)} >>\nstream\n".encode()
        + rgb_data
        + b"\nendstream\nendobj\n"
    )
    mask_data = b"\xf0\x0f"
    objects.append(
        f"12 0 obj\n<< /Type /XObject /Subtype /Image /Width 4 /Height 2 "
        f"/ImageMask true /BitsPerComponent 1 /Length {len(mask_data)} >>\nstream\n".encode()
        + mask_data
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


class FontNormalizationTests(unittest.TestCase):
    def test_normalize_font_family(self) -> None:
        self.assertEqual(normalize_font_family("ABCDEF+Arial"), "Arial")
        self.assertEqual(
            normalize_font_family("XYZQWE+TimesNewRomanPSMT"), "TimesNewRomanPSMT"
        )
        self.assertEqual(
            normalize_font_family("ABCDEF+XYZQWE+DejaVuSans"), "DejaVuSans"
        )
        self.assertEqual(normalize_font_family("CIDFont+F1"), "CIDFont+F1")
        self.assertEqual(normalize_font_family("/Helvetica"), "Helvetica")
        self.assertEqual(normalize_font_family("  Arial   MT "), "Arial MT")
        self.assertEqual(normalize_font_family(None), "unknown")
        self.assertEqual(normalize_font_family(""), "unknown")
        self.assertEqual(normalize_font_family("-"), "unknown")
        self.assertEqual(normalize_font_family("UNKNOWN"), "unknown")
        self.assertEqual(normalize_font_family("ABCDEF+"), "unknown")


@unittest.skipUnless(
    all(shutil.which(tool) for tool in ("pdfinfo", "pdftotext", "pdftoppm", "pdftohtml", "pdfimages")),
    "Poppler tools are unavailable",
)
class PopplerMetadataRealBinaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_synthetic_pdf_a3_subset_fonts_inline_and_xobject_images(self) -> None:
        pdf_bytes = _build_rich_pdf()
        with tempfile.TemporaryDirectory() as tmp_dir:
            pdf_path = Path(tmp_dir) / "rich.pdf"
            pdf_path.write_bytes(pdf_bytes)

            pdf_reader = PopplerPdf(timeout=20.0)
            pages = await pdf_reader.geometry(pdf_path)
            self.assertEqual(len(pages), 3)
            self.assertAlmostEqual(pages[1].width_mm, 297.0, places=1)
            self.assertAlmostEqual(pages[1].height_mm, 420.0, places=1)
            self.assertGreater(pages[2].width_mm, pages[2].height_mm)

            meta_reader = PopplerMetadata(pdf_runner=pdf_reader)
            result = await meta_reader.read(pdf_path, pages)

            self.assertEqual(set(result.keys()), {1, 2, 3})
            self.assertEqual(result[2].geometry, pages[1])

            # Page 1: subsetted Helvetica + inline image
            self.assertEqual(len(result[1].fonts), 1)
            span1 = result[1].fonts[0]
            self.assertIsInstance(span1, FontSpan)
            self.assertEqual(span1.text, "Title Text")
            self.assertEqual(span1.family, "Helvetica")
            self.assertEqual(span1.size_pt, 12.0)
            self.assertIsNotNone(span1.x_mm)
            self.assertIsNotNone(span1.y_mm)
            self.assertAlmostEqual(span1.x_mm, 40.0 * _PT_TO_MM, places=3)

            self.assertEqual(len(result[1].images), 1)
            img1 = result[1].images[0]
            self.assertIsInstance(img1, ImageOccurrence)
            self.assertEqual(img1.page, 1)
            self.assertEqual(img1.kind, "image")
            self.assertEqual((img1.width_px, img1.height_px), (4, 2))
            self.assertIsNotNone(img1.x_dpi)
            self.assertIsNotNone(img1.y_dpi)

            # Page 2: A3 page with subsetted Courier + float DPI image + stencil mask
            self.assertEqual(len(result[2].fonts), 1)
            span2 = result[2].fonts[0]
            self.assertEqual(span2.text, "A3 Sheet Note")
            self.assertEqual(span2.family, "Courier")
            self.assertEqual(span2.size_pt, 10.0)
            self.assertAlmostEqual(span2.x_mm, 72.0 * _PT_TO_MM, places=3)

            self.assertEqual(len(result[2].images), 2)
            xobj_img, stencil_img = result[2].images
            self.assertEqual(xobj_img.page, 2)
            self.assertEqual(xobj_img.kind, "image")
            self.assertEqual((xobj_img.width_px, xobj_img.height_px), (2, 2))
            self.assertAlmostEqual(xobj_img.x_dpi, 0.72, places=3)
            self.assertAlmostEqual(xobj_img.y_dpi, 1.0, places=3)

            self.assertEqual(stencil_img.page, 2)
            self.assertEqual(stencil_img.kind, "stencil")
            self.assertEqual((stencil_img.width_px, stencil_img.height_px), (4, 2))

            # Page 3: blank rotated page returns empty tuples cleanly
            self.assertEqual(result[3].fonts, ())
            self.assertEqual(result[3].images, ())

            # Partial page subset returns only requested pages
            subset = await meta_reader.read(pdf_path, (pages[1],))
            self.assertEqual(set(subset.keys()), {2})
            self.assertEqual(subset[2], result[2])

            # Empty pages returns empty dict without error
            self.assertEqual(await meta_reader.read(pdf_path, ()), {})

    async def test_real_regulation_pdf(self) -> None:
        if not REGULATION_PDF.exists():
            self.skipTest("Regulation fixture PDF not present")

        pdf_reader = PopplerPdf(timeout=60.0)
        pages = await pdf_reader.geometry(REGULATION_PDF)
        meta_reader = PopplerMetadata(pdf_runner=pdf_reader)
        metadata = await meta_reader.read(REGULATION_PDF, pages)

        self.assertEqual(len(metadata), len(pages))
        self.assertTrue(any(span.family.startswith("CIDFont+") for span in metadata[1].fonts))
        self.assertTrue(all(meta.images == () for meta in metadata.values()))

    async def test_real_report_pdf_images_and_fonts(self) -> None:
        if not REPORT_PDF.exists():
            self.skipTest("Report fixture PDF not present")

        pdf_reader = PopplerPdf(timeout=60.0)
        pages = await pdf_reader.geometry(REPORT_PDF)
        meta_reader = PopplerMetadata(pdf_runner=pdf_reader)
        metadata = await meta_reader.read(REPORT_PDF, pages)

        self.assertEqual(len(metadata), len(pages))
        self.assertGreater(len(metadata[1].fonts), 0)
        self.assertEqual(len(metadata[6].images), 1)
        self.assertEqual((metadata[6].images[0].width_px, metadata[6].images[0].height_px), (1800, 780))
        self.assertAlmostEqual(metadata[6].images[0].x_dpi, 305.0, places=1)
        self.assertEqual(len(metadata[9].images), 3)

    async def test_real_passport_pdf_a3_subset(self) -> None:
        if not SAMPLE_PDF.exists():
            self.skipTest("Sample passport fixture PDF not present")

        pdf_reader = PopplerPdf(timeout=60.0)
        pages = await pdf_reader.geometry(SAMPLE_PDF)
        meta_reader = PopplerMetadata(pdf_runner=pdf_reader)
        subset_pages = (pages[0], pages[1])
        metadata = await meta_reader.read(SAMPLE_PDF, subset_pages)

        self.assertEqual(set(metadata.keys()), {1, 2})
        self.assertAlmostEqual(metadata[1].geometry.width_mm, 420.0, places=1)
        self.assertAlmostEqual(metadata[1].geometry.height_mm, 297.0, places=1)
        joined = " ".join(span.text for span in metadata[1].fonts)
        self.assertIn("ПАСПОРТ", joined)


class PopplerMetadataFakeBinaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_preserves_floats_handles_unknowns_and_cross_page_fontspecs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            pdf_path = root / "sample.pdf"
            pdf_path.write_bytes(b"%PDF-1.4\n%%EOF\n")

            fake_html = _write_executable(
                root / "fake_pdftohtml.py",
                f"""#!{sys.executable}
import sys
assert sys.argv[sys.argv.index("-zoom") + 1] == "3" and "-noroundcoord" in sys.argv
sys.stdout.write(
    '<?xml version="1.0" encoding="UTF-8"?>\\n'
    '<pdf2xml producer="poppler" version="25.03.0">\\n'
    '<page number="1" position="absolute" top="0" left="0" height="841.89" width="595.28">\\n'
    '  <fontspec id="0" size="34.125" family="ABCDEF+Arial" color="#000000"/>\\n'
    '  <fontspec id="1" size="-" family="" color="#000000"/>\\n'
    '  <text top="302.25" left="75.375" width="50" height="12" font="0"><b>Bold</b> <i>Span</i></text>\\n'
    '  <text top="120" left="30" width="5" height="10" font="0">   </text>\\n'
    '  <text top="nan" left="unknown" width="10" height="10" font="99">Orphan</text>\\n'
    '  <text top="150.5" left="10.25" width="10" height="10" font="1">NoSize</text>\\n'
    '</page>\\n'
    '<page number="2" position="absolute" top="0" left="0" height="1190.55" width="841.89">\\n'
    '  <fontspec id="2" size="28.875" family="CIDFont+F2" color="#000000"/>\\n'
    '</page>\\n'
    '<page number="3" position="absolute" top="0" left="0" height="1190.55" width="841.89">\\n'
    '  <text top="127.5" left="56.25" width="30" height="10" font="2">CrossPage\\x07</text>\\n'
    '</page>\\n'
    '</pdf2xml>\\n'
)
""",
            )
            fake_images = _write_executable(
                root / "fake_pdfimages.py",
                f"""#!{sys.executable}
import sys
sys.stdout.write(
    "page   num  type   width height color comp bpc  enc interp  object ID x-ppi y-ppi size ratio\\n"
    "--------------------------------------------------------------------------------------------\\n"
    "   1     0 image    1920  1080  rgb     3   8  jpeg   no        14  0 299.875 150.25  120K 4.1%\\n"
    "   1     1 mask        -     -  -       1   1  ccitt  no   [inline]       -    inf    2K 1.0%\\n"
    "   2     2 smask     400   300  gray    1   8  flate  yes       15  0   144   144   10K 5.0%\\n"
    "   3     3 -         640   480  rgb     3   8  image  no        16  0   72.125 nan   20K 8.0%\\n"
)
""",
            )

            pages = (
                PageGeometry(number=1, width_mm=210.0, height_mm=297.0),
                PageGeometry(number=3, width_mm=297.0, height_mm=420.0),
            )
            adapter = PopplerMetadata(
                timeout=10.0,
                pdftohtml_bin=str(fake_html),
                pdfimages_bin=str(fake_images),
            )
            result = await adapter.read(pdf_path, pages)

            self.assertEqual(set(result.keys()), {1, 3})

            p1_fonts = result[1].fonts
            self.assertEqual(len(p1_fonts), 3)
            self.assertEqual(p1_fonts[0].text, "Bold Span")
            self.assertEqual(p1_fonts[0].family, "Arial")
            self.assertEqual(p1_fonts[0].size_pt, 11.375)
            self.assertAlmostEqual(p1_fonts[0].x_mm, 25.125 * _PT_TO_MM, places=9)
            self.assertAlmostEqual(p1_fonts[0].y_mm, 100.75 * _PT_TO_MM, places=9)

            self.assertEqual(p1_fonts[1].text, "Orphan")
            self.assertEqual(p1_fonts[1].family, "unknown")
            self.assertIsNone(p1_fonts[1].size_pt)
            self.assertIsNone(p1_fonts[1].x_mm)
            self.assertIsNone(p1_fonts[1].y_mm)

            self.assertEqual(p1_fonts[2].text, "NoSize")
            self.assertEqual(p1_fonts[2].family, "unknown")
            self.assertIsNone(p1_fonts[2].size_pt)

            p1_images = result[1].images
            self.assertEqual(len(p1_images), 2)
            self.assertEqual(p1_images[0], ImageOccurrence(1, 1920, 1080, 299.875, 150.25, "image"))
            self.assertEqual(p1_images[1], ImageOccurrence(1, None, None, None, None, "mask"))

            p3_fonts = result[3].fonts
            self.assertEqual(len(p3_fonts), 1)
            self.assertEqual(p3_fonts[0].text, "CrossPage")
            self.assertEqual(p3_fonts[0].family, "CIDFont+F2")
            self.assertEqual(p3_fonts[0].size_pt, 9.625)

            p3_images = result[3].images
            self.assertEqual(len(p3_images), 1)
            self.assertEqual(p3_images[0], ImageOccurrence(3, 640, 480, 72.125, None, "unknown"))

    async def test_xml_fragment_fallback_and_malformed_xml_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            pdf_path = root / "sample.pdf"
            pdf_path.write_bytes(b"%PDF-1.4\n%%EOF\n")
            pages = (PageGeometry(number=1, width_mm=210.0, height_mm=297.0),)

            fake_images = _write_executable(
                root / "fake_pdfimages.py",
                f"""#!{sys.executable}
import sys
sys.stdout.write("page   num  type   width height color comp bpc  enc interp  object ID x-ppi y-ppi size ratio\\n")
""",
            )
            fragment_html = _write_executable(
                root / "fragment_html.py",
                f"""#!{sys.executable}
import sys
sys.stdout.write(
    'corrupted header <broken\\n'
    '<pdf2xml><page number="1"><fontspec id="0" size="10" family="Times"/>'
    '<text top="10" left="20" font="0">Recovered</text></page></pdf2xml>'
)
""",
            )
            adapter = PopplerMetadata(
                pdftohtml_bin=str(fragment_html),
                pdfimages_bin=str(fake_images),
            )
            recovered = await adapter.read(pdf_path, pages)
            self.assertEqual(recovered[1].fonts[0].text, "Recovered")

            broken_html = _write_executable(
                root / "broken_html.py",
                f"""#!{sys.executable}
import sys
sys.stdout.write("not xml at all")
""",
            )
            broken_adapter = PopplerMetadata(
                pdftohtml_bin=str(broken_html),
                pdfimages_bin=str(fake_images),
            )
            with self.assertRaises(PdfReadError):
                await broken_adapter.read(pdf_path, pages)

    async def test_validation_output_limit_and_sibling_kill_on_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            pdf_path = root / "sample.pdf"
            pdf_path.write_bytes(b"%PDF-1.4\n%%EOF\n")
            empty_pdf = root / "empty.pdf"
            empty_pdf.write_bytes(b"")
            pages = (PageGeometry(number=1, width_mm=210.0, height_mm=297.0),)

            # Input validation errors
            adapter = PopplerMetadata()
            with self.assertRaises(PdfReadError):
                await adapter.read(root / "missing.pdf", pages)
            with self.assertRaises(PdfReadError):
                await adapter.read(root, pages)
            with self.assertRaises(PdfReadError):
                await adapter.read(empty_pdf, pages)
            with self.assertRaises(PdfReadError):
                await adapter.read(pdf_path, (PageGeometry(0, 210.0, 297.0),))

            # Output size limit enforcement
            flood_html = _write_executable(
                root / "flood_html.py",
                f"""#!{sys.executable}
import sys
sys.stdout.write("x" * 200000)
""",
            )
            ok_images = _write_executable(
                root / "ok_images.py",
                f"""#!{sys.executable}
import sys
sys.stdout.write("page   num  type   width height color comp bpc  enc interp  object ID x-ppi y-ppi size ratio\\n")
""",
            )
            limited_adapter = PopplerMetadata(
                timeout=10.0,
                max_output_bytes=4096,
                pdftohtml_bin=str(flood_html),
                pdfimages_bin=str(ok_images),
            )
            with self.assertRaises(PdfReadError) as ctx:
                await limited_adapter.read(pdf_path, pages)
            self.assertIn("exceeded", str(ctx.exception))

            # Sibling subprocess must be killed and reaped when the other fails
            pid_file = root / "sibling.pid"
            slow_images = _write_executable(
                root / "slow_images.py",
                f"""#!{sys.executable}
import os, time
from pathlib import Path
Path({str(pid_file)!r}).write_text(str(os.getpid()), encoding="utf-8")
time.sleep(30)
""",
            )
            failing_html = _write_executable(
                root / "failing_html.py",
                f"""#!{sys.executable}
import sys, time
time.sleep(0.15)
sys.stderr.write("boom")
sys.exit(2)
""",
            )
            failing_adapter = PopplerMetadata(
                timeout=10.0,
                pdftohtml_bin=str(failing_html),
                pdfimages_bin=str(slow_images),
            )
            started = time.monotonic()
            with self.assertRaises(PdfReadError) as fail_ctx:
                await failing_adapter.read(pdf_path, pages)
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 3.0)
            self.assertIn("exited with status 2", str(fail_ctx.exception))
            if pid_file.exists():
                sibling_pid = int(pid_file.read_text(encoding="utf-8"))
                await asyncio.sleep(0.05)
                with self.assertRaises(ProcessLookupError):
                    os.kill(sibling_pid, 0)

    async def test_concurrent_execution_runs_in_parallel(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            pdf_path = root / "sample.pdf"
            pdf_path.write_bytes(b"%PDF-1.4\n%%EOF\n")
            pages = (PageGeometry(number=1, width_mm=210.0, height_mm=297.0),)

            sleep_html = _write_executable(
                root / "sleep_html.py",
                f"""#!{sys.executable}
import sys, time
time.sleep(0.8)
sys.stdout.write('<pdf2xml><page number="1"></page></pdf2xml>')
""",
            )
            sleep_images = _write_executable(
                root / "sleep_images.py",
                f"""#!{sys.executable}
import sys, time
time.sleep(0.8)
sys.stdout.write("page   num  type   width height color comp bpc  enc interp  object ID x-ppi y-ppi size ratio\\n")
""",
            )
            adapter = PopplerMetadata(
                timeout=5.0,
                pdftohtml_bin=str(sleep_html),
                pdfimages_bin=str(sleep_images),
            )
            started = time.monotonic()
            result = await adapter.read(pdf_path, pages)
            elapsed = time.monotonic() - started
            self.assertEqual(set(result.keys()), {1})
            self.assertLess(elapsed, 1.45)
