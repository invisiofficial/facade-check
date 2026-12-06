from __future__ import annotations

import asyncio
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

from facade_check.adapters.ocr import EXPECTED_TSV_COLUMNS, TesseractOcr, parse_tsv
from facade_check.application.ports import PdfReadError
from facade_check.domain.models import PageGeometry, PageText, Word

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:  # pragma: no cover
    Image = None
    ImageDraw = None
    ImageFont = None

_TSV_HEADER = "\t".join(EXPECTED_TSV_COLUMNS)


def _tsv_row(
    level: int,
    page_num: int,
    block_num: int,
    par_num: int,
    line_num: int,
    word_num: int,
    left: int | float,
    top: int | float,
    width: int | float,
    height: int | float,
    conf: int | float,
    text: str = "",
) -> str:
    return "\t".join(
        str(v)
        for v in (
            level,
            page_num,
            block_num,
            par_num,
            line_num,
            word_num,
            left,
            top,
            width,
            height,
            conf,
            text,
        )
    )


def _build_pdf_with_pages(pages: list[tuple[int, int, bytes, tuple[int, int, bytes] | None]]) -> bytes:
    """Build a minimal PDF with optional embedded RGB raster images and content streams.

    Each page entry is (width_pt, height_pt, content_stream, optional (img_w, img_h, rgb_bytes)).
    """
    objects: list[bytes] = []

    def add_obj(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    pages_obj_id = add_obj(b"")  # placeholder
    font_obj_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    page_ids: list[int] = []
    for width_pt, height_pt, content_bytes, image_spec in pages:
        resources = f"<< /Font << /F1 {font_obj_id} 0 R >>".encode("ascii")
        if image_spec is not None:
            img_w, img_h, rgb_bytes = image_spec
            compressed_img = zlib.compress(rgb_bytes)
            img_obj_id = add_obj(
                (
                    f"<< /Type /XObject /Subtype /Image /Width {img_w} /Height {img_h} "
                    f"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode "
                    f"/Length {len(compressed_img)} >>\nstream\n"
                ).encode("ascii")
                + compressed_img
                + b"\nendstream"
            )
            resources += f" /XObject << /Im1 {img_obj_id} 0 R >>".encode("ascii")
        resources += b" >>"

        content_id = add_obj(
            f"<< /Length {len(content_bytes)} >>\nstream\n".encode("ascii")
            + content_bytes
            + b"\nendstream"
        )
        page_id = add_obj(
            f"<< /Type /Page /Parent {pages_obj_id} 0 R "
            f"/MediaBox [0 0 {width_pt} {height_pt}] "
            f"/Resources ".encode("ascii")
            + resources
            + f" /Contents {content_id} 0 R >>".encode("ascii")
        )
        page_ids.append(page_id)

    kids = " ".join(f"{pid} 0 R" for pid in page_ids).encode("ascii")
    objects[pages_obj_id - 1] = (
        f"<< /Type /Pages /Count {len(page_ids)} /Kids [ ".encode("ascii")
        + kids
        + b" ] >>"
    )
    catalog_id = add_obj(f"<< /Type /Catalog /Pages {pages_obj_id} 0 R >>".encode("ascii"))

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for obj_num, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out.extend(f"{obj_num} 0 obj\n".encode("ascii"))
        out.extend(body)
        out.extend(b"\nendobj\n")

    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        out.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    out.extend(
        (
            f"trailer\n<< /Size {len(objects) + 1} /Root {catalog_id} 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(out)


def _write_fake_executable(path: Path, body: str) -> Path:
    script = f"#!{sys.executable}\n{body}"
    path.write_text(script, encoding="utf-8")
    path.chmod(0o755)
    return path


def _is_pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _tesseract_has_langs(tesseract_bin: str, required: tuple[str, ...]) -> bool:
    proc = subprocess.run(
        [tesseract_bin, "--list-langs"],
        capture_output=True,
        text=True,
        timeout=5,
    )
    if proc.returncode != 0:
        return False
    available = {line.strip() for line in (proc.stdout + "\n" + proc.stderr).splitlines()}
    return all(lang in available for lang in required)


class ParseTsvTests(unittest.TestCase):
    def test_valid_rus_eng_tsv_preserves_blocks_lines_and_pixel_coords(self) -> None:
        tsv = "\r\n".join(
            [
                "\ufeff" + _TSV_HEADER,
                _tsv_row(1, 1, 0, 0, 0, 0, 0, 0, 1200, 800, -1),
                _tsv_row(2, 1, 1, 0, 0, 0, 50, 40, 400, 60, -1),
                _tsv_row(4, 1, 1, 1, 1, 0, 50, 40, 300, 20, -1),
                _tsv_row(5, 1, 1, 1, 1, 1, 50, 40, 110, 20, 95.5, "Фасад"),
                _tsv_row(5, 1, 1, 1, 1, 2, 170, 40, 80, 20, 91.0, "RAL"),
                _tsv_row(5, 1, 1, 1, 1, 3, 260, 40, 60, 20, 88.2, "9010"),
                _tsv_row(5, 1, 1, 1, 2, 1, 50, 70, 140, 22, 84.0, "Масштаб"),
                _tsv_row(5, 1, 1, 1, 2, 2, 200, 70, 55, 22, 80.0, "1:200"),
                _tsv_row(5, 1, 2, 1, 1, 1, 600, 500, 180, 30, 92.0, "Проверил"),
            ]
        ).encode("utf-8")

        page = parse_tsv(tsv, 1200, 800, min_confidence=50.0)
        self.assertEqual(
            page,
            PageText(
                text="Фасад RAL 9010\nМасштаб 1:200\n\nПроверил",
                words=(
                    Word("Фасад", 50.0, 40.0, 160.0, 60.0),
                    Word("RAL", 170.0, 40.0, 250.0, 60.0),
                    Word("9010", 260.0, 40.0, 320.0, 60.0),
                    Word("Масштаб", 50.0, 70.0, 190.0, 92.0),
                    Word("1:200", 200.0, 70.0, 255.0, 92.0),
                    Word("Проверил", 600.0, 500.0, 780.0, 530.0),
                ),
                width=1200.0,
                height=800.0,
            ),
        )

    def test_header_only_tsv_returns_empty_page_text(self) -> None:
        page = parse_tsv(_TSV_HEADER + "\n", 1000, 700, min_confidence=30.0)
        self.assertEqual(page, PageText(text="", words=(), width=1000.0, height=700.0))

    def test_confidence_filtering_and_boundary_cases(self) -> None:
        tsv = "\n".join(
            [
                _TSV_HEADER,
                _tsv_row(5, 1, 1, 1, 1, 1, 10, 10, 40, 20, -1, "Placeholder"),
                _tsv_row(5, 1, 1, 1, 1, 2, 60, 10, 40, 20, 49.99, "Low"),
                _tsv_row(5, 1, 1, 1, 1, 3, 110, 10, 40, 20, 50.0, "Edge"),
                _tsv_row(5, 1, 1, 1, 1, 4, 160, 10, 40, 20, 100.0, "Exact"),
                _tsv_row(5, 1, 1, 1, 1, 5, 210, 10, 40, 20, 99.0, "   "),
                _tsv_row(5, 1, 1, 1, 1, 6, 999.5, 10, 1.0, 20, 95.0, "Clamped"),
            ]
        )
        page = parse_tsv(tsv, 1000, 500, min_confidence=50.0)
        self.assertEqual(page.text, "Edge Exact Clamped")
        self.assertEqual(
            page.words,
            (
                Word("Edge", 110.0, 10.0, 150.0, 30.0),
                Word("Exact", 160.0, 10.0, 200.0, 30.0),
                Word("Clamped", 999.5, 10.0, 1000.0, 30.0),
            ),
        )

    def test_malformed_tsv_raises_pdf_read_error(self) -> None:
        bad_cases = [
            ("empty_str", ""),
            ("invalid_utf8", b"\xff\xfe\x00"),
            ("wrong_header", "level\tpage_num\ttext\n"),
            (
                "wrong_column_count",
                _TSV_HEADER + "\n5\t1\t1\t1\t1\t1\t10\t10\t20\t20\t90",
            ),
            (
                "bad_level",
                _TSV_HEADER + "\n" + _tsv_row(6, 1, 1, 1, 1, 1, 10, 10, 20, 20, 90, "A"),
            ),
            (
                "zero_page_num",
                _TSV_HEADER + "\n" + _tsv_row(5, 0, 1, 1, 1, 1, 10, 10, 20, 20, 90, "A"),
            ),
            (
                "non_int_block",
                _TSV_HEADER + "\n5\t1\t1.5\t1\t1\t1\t10\t10\t20\t20\t90\tA",
            ),
            (
                "nan_coord",
                _TSV_HEADER + "\n5\t1\t1\t1\t1\t1\tnan\t10\t20\t20\t90\tA",
            ),
            (
                "inf_conf",
                _TSV_HEADER + "\n5\t1\t1\t1\t1\t1\t10\t10\t20\t20\tinf\tA",
            ),
            (
                "negative_left",
                _TSV_HEADER + "\n" + _tsv_row(5, 1, 1, 1, 1, 1, -1, 10, 20, 20, 90, "A"),
            ),
            (
                "negative_box_width",
                _TSV_HEADER + "\n" + _tsv_row(5, 1, 1, 1, 1, 1, 10, 10, -5, 20, 90, "A"),
            ),
            (
                "out_of_bounds_left",
                _TSV_HEADER + "\n" + _tsv_row(5, 1, 1, 1, 1, 1, 1005, 10, 20, 20, 90, "A"),
            ),
            (
                "out_of_bounds_bottom",
                _TSV_HEADER + "\n" + _tsv_row(5, 1, 1, 1, 1, 1, 10, 790, 20, 20, 90, "A"),
            ),
            (
                "conf_below_minus_one",
                _TSV_HEADER + "\n" + _tsv_row(5, 1, 1, 1, 1, 1, 10, 10, 20, 20, -2, "A"),
            ),
            (
                "conf_above_100",
                _TSV_HEADER + "\n" + _tsv_row(5, 1, 1, 1, 1, 1, 10, 10, 20, 20, 100.5, "A"),
            ),
        ]
        for label, payload in bad_cases:
            with self.subTest(label=label):
                with self.assertRaises(PdfReadError):
                    parse_tsv(payload, 1000, 800)

        for bad_dim in (0, -100, float("nan"), float("inf"), True):
            with self.subTest(bad_dim=bad_dim):
                with self.assertRaises(PdfReadError):
                    parse_tsv(_TSV_HEADER, bad_dim, 800)

    def test_invalid_min_confidence_raises_value_error(self) -> None:
        for bad_conf in (-0.1, 100.1, float("nan")):
            with self.subTest(bad_conf=bad_conf):
                with self.assertRaises(ValueError):
                    parse_tsv(_TSV_HEADER, 100, 100, min_confidence=bad_conf)


class TesseractOcrUnitTests(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_or_unconfigured_tools_raise_pdf_read_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            pdf_path = tmp_dir / "sample.pdf"
            pdf_path.write_bytes(_build_pdf_with_pages([(200, 200, b"", None)]))
            non_exec = tmp_dir / "not-executable"
            non_exec.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            non_exec.chmod(stat.S_IRUSR | stat.S_IWUSR)
            fake_ok = _write_fake_executable(tmp_dir / "ok-bin", "exit(0)")
            page = PageGeometry(1, 70.5, 70.5)

            configs = [
                TesseractOcr(tesseract_bin=""),
                TesseractOcr(tesseract_bin="nonexistent-tesseract-binary-xyz"),
                TesseractOcr(tesseract_bin=str(tmp_dir / "missing-tesseract")),
                TesseractOcr(tesseract_bin=str(non_exec)),
                TesseractOcr(pdftoppm_bin=""),
                TesseractOcr(pdftoppm_bin="nonexistent-pdftoppm-binary-xyz"),
                TesseractOcr(pdftoppm_bin=str(non_exec), tesseract_bin=str(fake_ok)),
                TesseractOcr(
                    pdftoppm_bin=str(fake_ok),
                    tesseract_bin=str(fake_ok),
                    lang="",
                ),
                TesseractOcr(
                    pdftoppm_bin=str(fake_ok),
                    tesseract_bin=str(fake_ok),
                    lang="-badflag",
                ),
            ]
            for ocr in configs:
                with self.assertRaises(PdfReadError):
                    await ocr.read(pdf_path, page)

    async def test_invalid_inputs_and_absent_pages_raise_pdf_read_error(self) -> None:
        if shutil.which("pdftoppm") is None:
            self.skipTest("pdftoppm is not installed")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            fake_tess = _write_fake_executable(
                tmp_dir / "fake-tesseract",
                "import sys\nsys.stdout.write('level\\tpage_num\\tblock_num\\tpar_num\\tline_num\\tword_num\\tleft\\ttop\\twidth\\theight\\tconf\\ttext\\n')\n",
            )
            ocr = TesseractOcr(tesseract_bin=str(fake_tess), auto_rotate=False)

            one_page_pdf = tmp_dir / "one.pdf"
            one_page_pdf.write_bytes(_build_pdf_with_pages([(200, 200, b"", None)]))
            empty_pdf = tmp_dir / "empty.pdf"
            empty_pdf.write_bytes(b"")

            for bad_path in (tmp_dir / "missing.pdf", tmp_dir, empty_pdf):
                with self.assertRaises(PdfReadError):
                    await ocr.read(bad_path, PageGeometry(1, 70.5, 70.5))

            for bad_page in (
                PageGeometry(0, 70.5, 70.5),
                PageGeometry(-1, 70.5, 70.5),
                PageGeometry(1, 0.0, 70.5),
                PageGeometry(1, 70.5, float("nan")),
            ):
                with self.assertRaises(PdfReadError):
                    await ocr.read(one_page_pdf, bad_page)

            # Absent page number exceeds PDF page count -> pdftoppm exits non-zero -> PdfReadError.
            with self.assertRaises(PdfReadError):
                await ocr.read(one_page_pdf, PageGeometry(2, 70.5, 70.5))

    async def test_reads_image_only_and_mixed_pdf_with_substituted_tesseract(self) -> None:
        if shutil.which("pdftoppm") is None:
            self.skipTest("pdftoppm is not installed")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            rgb_10x10 = b"\xff\xff\xff" * 100
            pdf_path = tmp_dir / "mixed.pdf"
            pdf_path.write_bytes(
                _build_pdf_with_pages(
                    [
                        (200, 100, b"q 200 0 0 100 0 0 cm /Im1 Do Q", (10, 10, rgb_10x10)),
                        (
                            200,
                            100,
                            b"BT /F1 12 Tf 10 80 Td (Vector) Tj ET q 200 0 0 50 0 0 cm /Im1 Do Q",
                            (10, 10, rgb_10x10),
                        ),
                    ]
                )
            )

            args_log = tmp_dir / "args.txt"
            fake_tess = _write_fake_executable(
                tmp_dir / "fake-tesseract",
                f"""
import pathlib, struct, sys
args = sys.argv[1:]
pathlib.Path({str(args_log)!r}).write_text("\\n".join(args), encoding="utf-8")
img_path = pathlib.Path(args[0])
data = img_path.read_bytes()
assert data[:8] == b"\\x89PNG\\r\\n\\x1a\\n"
assert data[12:16] == b"IHDR"
w, h = struct.unpack(">II", data[16:24])
assert "-l" in args and args[args.index("-l") + 1] == "rus+eng"
assert "tsv" in args
sys.stderr.write("Estimating resolution as 150\\n")
sys.stdout.write(
    "level\\tpage_num\\tblock_num\\tpar_num\\tline_num\\tword_num\\tleft\\ttop\\twidth\\theight\\tconf\\ttext\\n"
    f"1\\t1\\t0\\t0\\t0\\t0\\t0\\t0\\t{{w}}\\t{{h}}\\t-1\\t\\n"
    f"5\\t1\\t1\\t1\\t1\\t1\\t20\\t30\\t120\\t40\\t94.2\\tСкан\\n"
    f"5\\t1\\t1\\t1\\t1\\t2\\t150\\t30\\t90\\t40\\t89.5\\tPage\\n"
    f"5\\t1\\t1\\t1\\t1\\t3\\t250\\t30\\t50\\t40\\t12.0\\tNoise\\n"
)
""",
            )

            ocr = TesseractOcr(
                tesseract_bin=str(fake_tess),
                render_scale_to=400,
                min_confidence=40.0,
                auto_rotate=False,
            )

            for page_num in (1, 2):
                res = await ocr.read(pdf_path, PageGeometry(page_num, 70.56, 35.28))
                self.assertEqual(res.width, 400.0)
                self.assertEqual(res.height, 200.0)
                self.assertEqual(res.text, "Скан Page")
                self.assertEqual(
                    res.words,
                    (
                        Word("Скан", 20.0, 30.0, 140.0, 70.0),
                        Word("Page", 150.0, 30.0, 240.0, 70.0),
                    ),
                )

    async def test_tesseract_failure_and_malformed_output_raise_pdf_read_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            pdf_path = tmp_dir / "one.pdf"
            pdf_path.write_bytes(_build_pdf_with_pages([(200, 100, b"", None)]))

            fake_pdftoppm = _write_fake_executable(
                tmp_dir / "fake-pdftoppm",
                """
import pathlib, struct, sys, zlib
prefix = pathlib.Path(sys.argv[-1])
out = prefix.with_name(prefix.name + ".png")
raw = b"\\x00\\xff\\xff\\xff"
ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
def chunk(tag, data):
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff)
out.write_bytes(b"\\x89PNG\\r\\n\\x1a\\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
""",
            )

            failing_tess = _write_fake_executable(
                tmp_dir / "fail-tess",
                "import sys\nsys.stderr.write(\"Failed loading language 'rus'\\n\")\nsys.exit(1)\n",
            )
            malformed_tess = _write_fake_executable(
                tmp_dir / "bad-tsv-tess",
                "import sys\nsys.stdout.write('not\\ta\\tvalid\\theader\\n')\n",
            )

            for bin_path in (failing_tess, malformed_tess):
                ocr = TesseractOcr(
                    pdftoppm_bin=str(fake_pdftoppm),
                    tesseract_bin=str(bin_path),
                    auto_rotate=False,
                )
                with self.assertRaises(PdfReadError):
                    await ocr.read(pdf_path, PageGeometry(1, 70.5, 35.2))

    async def test_timeout_cancellation_and_output_limit_kill_and_reap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            pdf_path = tmp_dir / "one.pdf"
            pdf_path.write_bytes(_build_pdf_with_pages([(200, 100, b"", None)]))

            fake_pdftoppm = _write_fake_executable(
                tmp_dir / "fake-pdftoppm",
                """
import pathlib, struct, sys, zlib
prefix = pathlib.Path(sys.argv[-1])
out = prefix.with_name(prefix.name + ".png")
ihdr = struct.pack(">IIBBBBB", 10, 10, 8, 2, 0, 0, 0)
def chunk(tag, data):
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff)
raw = b"".join(b"\\x00" + b"\\xff" * 30 for _ in range(10))
out.write_bytes(b"\\x89PNG\\r\\n\\x1a\\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
""",
            )

            pid_file = tmp_dir / "tess.pid"
            hang_tess = _write_fake_executable(
                tmp_dir / "hang-tess",
                f"""
import os, pathlib, signal, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid()), encoding="utf-8")
time.sleep(30)
""",
            )

            before_temps = {
                p.name for p in Path(tempfile.gettempdir()).glob("facade-ocr-*")
            }

            # 1. Timeout must kill & reap child process and clean up temp dir.
            ocr_timeout = TesseractOcr(
                timeout=1.2,
                pdftoppm_bin=str(fake_pdftoppm),
                tesseract_bin=str(hang_tess),
                auto_rotate=False,
            )
            with self.assertRaises(PdfReadError) as ctx:
                await ocr_timeout.read(pdf_path, PageGeometry(1, 70.5, 35.2))
            self.assertIn("timed out", str(ctx.exception))
            pid_timeout = int(pid_file.read_text(encoding="utf-8"))
            self.assertFalse(_is_pid_alive(pid_timeout))
            pid_file.unlink()

            # 2. Task cancellation must kill & reap child process and clean up temp dir.
            ocr_cancel = TesseractOcr(
                timeout=15.0,
                pdftoppm_bin=str(fake_pdftoppm),
                tesseract_bin=str(hang_tess),
                auto_rotate=False,
            )
            task = asyncio.create_task(
                ocr_cancel.read(pdf_path, PageGeometry(1, 70.5, 35.2))
            )
            for _ in range(100):
                if pid_file.exists() and pid_file.read_text(encoding="utf-8").strip():
                    break
                await asyncio.sleep(0.05)
            self.assertTrue(pid_file.exists(), "fake tesseract did not start in time")
            pid_cancel = int(pid_file.read_text(encoding="utf-8"))
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertFalse(_is_pid_alive(pid_cancel))

            # 3. Output byte limit must kill & reap child process.
            flood_tess = _write_fake_executable(
                tmp_dir / "flood-tess",
                """
import sys
sys.stdout.write("level\\tpage_num\\tblock_num\\tpar_num\\tline_num\\tword_num\\tleft\\ttop\\twidth\\theight\\tconf\\ttext\\n")
chunk = "5\\t1\\t1\\t1\\t1\\t1\\t1\\t1\\t2\\t2\\t90\\tWORD\\n" * 200
while True:
    sys.stdout.write(chunk)
    sys.stdout.flush()
""",
            )
            ocr_limit = TesseractOcr(
                timeout=10.0,
                max_output_bytes=4096,
                pdftoppm_bin=str(fake_pdftoppm),
                tesseract_bin=str(flood_tess),
                auto_rotate=False,
            )
            with self.assertRaises(PdfReadError) as limit_ctx:
                await ocr_limit.read(pdf_path, PageGeometry(1, 70.5, 35.2))
            self.assertIn("exceeded", str(limit_ctx.exception))

            after_temps = {
                p.name for p in Path(tempfile.gettempdir()).glob("facade-ocr-*")
            }
            self.assertEqual(after_temps - before_temps, set())

    async def test_orientation_failure_keeps_first_pass_words(self) -> None:
        from unittest.mock import AsyncMock, patch
        from facade_check.domain.models import PageText, Word

        primary = PageText('Текст', (Word('Текст', 10, 10, 70, 22),), 300, 200, 'ocr')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'doc.pdf'
            path.write_bytes(b'%PDF-1.4\n')
            ocr = TesseractOcr()
            with (patch.object(ocr, '_resolve_tool', return_value='test'),
                  patch.object(ocr, '_run_command', new=AsyncMock()),
                  patch('facade_check.adapters.ocr._read_png_dimensions', return_value=(300, 200)),
                  patch.object(ocr, '_run_tesseract_tsv', new=AsyncMock(return_value=(primary, 80))),
                  patch.object(ocr, '_detect_rotation', new=AsyncMock(side_effect=PdfReadError('orientation timeout'))) as detect):
                self.assertIs(await ocr.read(path, PageGeometry(1, 420, 297)), primary)
                detect.assert_awaited_once()

    async def test_rotated_scan_auto_fallback_maps_coords_back(self) -> None:
        if Image is None:
            self.skipTest("Pillow is required for rotated scan fallback")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            pdf_path = tmp_dir / "rotated.pdf"
            pdf_path.write_bytes(_build_pdf_with_pages([(100, 200, b"", None)]))

            # Fake pdftoppm outputs a 200x400 portrait PNG.
            fake_pdftoppm = _write_fake_executable(
                tmp_dir / "fake-pdftoppm",
                """
import pathlib, sys
from PIL import Image
prefix = pathlib.Path(sys.argv[-1])
Image.new("RGB", (200, 400), "white").save(prefix.with_name(prefix.name + ".png"), format="PNG")
""",
            )

            # Fake tesseract:
            # - For 200x400 upright image: returns 1 low-confidence token.
            # - For --psm 0 OSD: reports Rotate: 90 (rotate 90 deg CW -> 400x200).
            # - For 400x200 rotated image: returns confident rus+eng words.
            fake_tess = _write_fake_executable(
                tmp_dir / "rot-tess",
                """
import pathlib, struct, sys
args = sys.argv[1:]
data = pathlib.Path(args[0]).read_bytes()
w, h = struct.unpack(">II", data[16:24])
if "--psm" in args and args[args.index("--psm") + 1] == "0":
    sys.stdout.write("Orientation in degrees: 270\\nRotate: 90\\nOrientation confidence: 7.5\\n")
    sys.exit(0)
sys.stdout.write("level\\tpage_num\\tblock_num\\tpar_num\\tline_num\\tword_num\\tleft\\ttop\\twidth\\theight\\tconf\\ttext\\n")
if (w, h) == (200, 400):
    sys.stdout.write("5\\t1\\t1\\t1\\t1\\t1\\t10\\t10\\t20\\t20\\t31.0\\t|\\n")
elif (w, h) == (400, 200):
    sys.stdout.write(
        "5\\t1\\t1\\t1\\t1\\t1\\t40\\t20\\t100\\t30\\t93.0\\tФасад\\n"
        "5\\t1\\t1\\t1\\t1\\t2\\t160\\t20\\t80\\t30\\t91.0\\tA-1\\n"
    )
""",
            )

            ocr = TesseractOcr(
                pdftoppm_bin=str(fake_pdftoppm),
                tesseract_bin=str(fake_tess),
                min_confidence=30.0,
                auto_rotate=True,
                min_auto_rotate_words=3,
            )
            res = await ocr.read(pdf_path, PageGeometry(1, 35.28, 70.56))
            self.assertEqual(res.width, 200.0)
            self.assertEqual(res.height, 400.0)
            self.assertEqual(res.text, "Фасад A-1")
            self.assertEqual(
                res.words,
                (
                    Word("Фасад", 20.0, 260.0, 50.0, 360.0),
                    Word("A-1", 20.0, 160.0, 50.0, 240.0),
                ),
            )


class TesseractOcrIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_synthetic_raster_pdf_end_to_end(self) -> None:
        pdftoppm_bin = shutil.which("pdftoppm")
        tesseract_bin = shutil.which("tesseract")
        if pdftoppm_bin is None or tesseract_bin is None:
            self.skipTest("pdftoppm or tesseract CLI is not installed")
        if not _tesseract_has_langs(tesseract_bin, ("rus", "eng")):
            self.skipTest("tesseract rus+eng traineddata is not installed")
        if Image is None or ImageDraw is None or ImageFont is None:
            self.skipTest("Pillow is required to render synthetic raster PDF")

        font_path = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
        if not font_path.is_file():
            self.skipTest("DejaVuSans.ttf is not available")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            img = Image.new("RGB", (1000, 400), "white")
            draw = ImageDraw.Draw(img)
            font = ImageFont.truetype(str(font_path), 44)
            draw.text((60, 100), "Фасад RAL 9010", fill="black", font=font)
            draw.text((60, 200), "Масштаб 1:200", fill="black", font=font)

            pdf_path = tmp_dir / "synthetic_raster.pdf"
            img.save(pdf_path, format="PDF", resolution=150.0)

            ocr = TesseractOcr(
                timeout=20.0,
                pdftoppm_bin=pdftoppm_bin,
                tesseract_bin=tesseract_bin,
                min_confidence=40.0,
            )
            page = PageGeometry(1, 169.33, 67.73)
            result = await ocr.read(pdf_path, page)
            self.assertGreater(result.width, 0.0)
            self.assertGreater(result.height, 0.0)
            self.assertTrue(result.words)
            self.assertIn("RAL", result.text)
            self.assertIn("9010", result.text)
            self.assertIn("Фасад", result.text)
