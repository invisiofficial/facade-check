from __future__ import annotations

import asyncio
import math
import os
import re
import shutil
import signal
import struct
import tempfile
import time
from pathlib import Path

from facade_check.application.ports import PdfReadError
from facade_check.domain.models import PageGeometry, PageText, Word

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None

EXPECTED_TSV_COLUMNS: tuple[str, ...] = (
    "level",
    "page_num",
    "block_num",
    "par_num",
    "line_num",
    "word_num",
    "left",
    "top",
    "width",
    "height",
    "conf",
    "text",
)

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_READ_CHUNK_BYTES = 65536
_MAX_STDERR_BYTES = 1024 * 1024
_OSD_ROTATE_RE = re.compile(r"^Rotate:\s*(\d+)\s*$", re.MULTILINE)
_OSD_CONF_RE = re.compile(
    r"^Orientation confidence:\s*([0-9]+(?:\.[0-9]+)?)\s*$", re.MULTILINE
)


class _OutputLimitError(Exception):
    pass


def _is_finite_number(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _parse_int_field(raw: str, name: str, line_no: int) -> int:
    try:
        return int(raw)
    except ValueError as exc:
        raise PdfReadError(
            f"Invalid integer {name!r}={raw!r} at TSV line {line_no}"
        ) from exc


def _parse_float_field(raw: str, name: str, line_no: int) -> float:
    try:
        value = float(raw)
    except ValueError as exc:
        raise PdfReadError(
            f"Invalid float {name!r}={raw!r} at TSV line {line_no}"
        ) from exc
    if not math.isfinite(value):
        raise PdfReadError(
            f"Non-finite float {name!r}={raw!r} at TSV line {line_no}"
        )
    return value


def _parse_tsv_impl(
    tsv_data: str | bytes,
    width: float,
    height: float,
    *,
    min_confidence: float = 0.0,
) -> tuple[PageText, float]:
    if not _is_finite_number(width) or float(width) <= 0.0:
        raise PdfReadError(f"Invalid OCR image width: {width!r}")
    if not _is_finite_number(height) or float(height) <= 0.0:
        raise PdfReadError(f"Invalid OCR image height: {height!r}")
    if (
        not _is_finite_number(min_confidence)
        or float(min_confidence) < 0.0
        or float(min_confidence) > 100.0
    ):
        raise ValueError("min_confidence must be finite and within [0, 100]")

    width_f = float(width)
    height_f = float(height)
    min_conf_f = float(min_confidence)

    if isinstance(tsv_data, bytes):
        try:
            text_data = tsv_data.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise PdfReadError(f"Invalid UTF-8 in Tesseract TSV output: {exc}") from exc
    elif isinstance(tsv_data, str):
        text_data = tsv_data
    else:
        raise PdfReadError(f"Expected str or bytes for TSV data, got {type(tsv_data).__name__}")

    normalized = text_data.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    while lines and lines[-1] == "":
        lines.pop()

    if not lines:
        raise PdfReadError("Empty Tesseract TSV output: missing header")

    header = tuple(lines[0].lstrip("\ufeff").split("\t"))
    if header != EXPECTED_TSV_COLUMNS:
        raise PdfReadError(f"Unexpected Tesseract TSV header: {header!r}")

    words: list[Word] = []
    confidences: list[float] = []
    paragraphs: dict[tuple[int, int], dict[int, list[str]]] = {}

    for line_no, raw_line in enumerate(lines[1:], start=2):
        if raw_line == "":
            continue
        cols = raw_line.split("\t")
        if len(cols) != len(EXPECTED_TSV_COLUMNS):
            raise PdfReadError(
                f"Malformed TSV row at line {line_no}: expected {len(EXPECTED_TSV_COLUMNS)} columns, got {len(cols)}"
            )

        level = _parse_int_field(cols[0], "level", line_no)
        page_num = _parse_int_field(cols[1], "page_num", line_no)
        block_num = _parse_int_field(cols[2], "block_num", line_no)
        par_num = _parse_int_field(cols[3], "par_num", line_no)
        line_num = _parse_int_field(cols[4], "line_num", line_no)
        word_num = _parse_int_field(cols[5], "word_num", line_no)

        if level not in (1, 2, 3, 4, 5):
            raise PdfReadError(f"Invalid TSV level {level} at line {line_no}")
        if (
            page_num < 1
            or block_num < 0
            or par_num < 0
            or line_num < 0
            or word_num < 0
        ):
            raise PdfReadError(f"Negative structural index at TSV line {line_no}")

        left = _parse_float_field(cols[6], "left", line_no)
        top = _parse_float_field(cols[7], "top", line_no)
        box_w = _parse_float_field(cols[8], "width", line_no)
        box_h = _parse_float_field(cols[9], "height", line_no)
        conf = _parse_float_field(cols[10], "conf", line_no)

        if left < 0.0 or top < 0.0 or box_w < 0.0 or box_h < 0.0:
            raise PdfReadError(f"Negative bounding box geometry at TSV line {line_no}")
        if (
            left > width_f
            or top > height_f
            or left + box_w > width_f + 1.0
            or top + box_h > height_f + 1.0
        ):
            raise PdfReadError(
                f"Out-of-bounds bounding box at TSV line {line_no} for image {width_f}x{height_f}"
            )
        if conf < -1.0 or conf > 100.0:
            raise PdfReadError(f"Out-of-range confidence {conf} at TSV line {line_no}")

        if level != 5:
            continue

        token = cols[11].strip()
        if not token:
            continue
        if conf < 0.0 or conf < min_conf_f:
            continue

        x0 = max(0.0, min(left, width_f))
        y0 = max(0.0, min(top, height_f))
        x1 = max(0.0, min(left + box_w, width_f))
        y1 = max(0.0, min(top + box_h, height_f))
        if x1 <= x0 or y1 <= y0:
            continue

        words.append(Word(text=token, x0=x0, y0=y0, x1=x1, y1=y1))
        confidences.append(conf)
        par_lines = paragraphs.setdefault((block_num, par_num), {})
        par_lines.setdefault(line_num, []).append(token)

    blocks_text: list[str] = []
    for par_lines in paragraphs.values():
        line_strings = [" ".join(tokens) for tokens in par_lines.values() if tokens]
        if line_strings:
            blocks_text.append("\n".join(line_strings))

    mean_conf = sum(confidences) / len(confidences) if confidences else 0.0
    page_text = PageText(
        text="\n\n".join(blocks_text),
        words=tuple(words),
        width=width_f,
        height=height_f,
    )
    return page_text, mean_conf


def parse_tsv(
    tsv_data: str | bytes,
    width: float,
    height: float,
    *,
    min_confidence: float = 0.0,
) -> PageText:
    """Parse Tesseract TSV output into a PageText using image-pixel coordinates."""
    page_text, _ = _parse_tsv_impl(
        tsv_data, width, height, min_confidence=min_confidence
    )
    return page_text


def _read_png_dimensions(
    png_path: Path, max_bytes: int, max_pixels: int
) -> tuple[int, int]:
    try:
        st = png_path.stat()
    except OSError as exc:
        raise PdfReadError(f"Missing rendered PNG image {png_path}: {exc}") from exc
    if st.st_size < 24:
        raise PdfReadError(f"Rendered PNG image is truncated: {png_path}")
    if st.st_size > max_bytes:
        raise PdfReadError(
            f"Rendered PNG image exceeds {max_bytes} bytes: {png_path}"
        )

    with png_path.open("rb") as fh:
        header = fh.read(24)
    if len(header) != 24 or header[:8] != _PNG_SIGNATURE or header[12:16] != b"IHDR":
        raise PdfReadError(f"pdftoppm output is not a valid PNG file: {png_path}")

    width_px, height_px = struct.unpack(">II", header[16:24])
    if width_px < 1 or height_px < 1 or width_px * height_px > max_pixels:
        raise PdfReadError(
            f"Rendered PNG dimensions out of bounds: {width_px}x{height_px}"
        )
    return width_px, height_px


def _map_rotated_page_text(
    rotated: PageText, orig_width: float, orig_height: float, cw_degrees: int
) -> PageText:
    mapped_words: list[Word] = []
    for word in rotated.words:
        if cw_degrees == 90:
            x0, x1 = word.y0, word.y1
            y0, y1 = orig_height - word.x1, orig_height - word.x0
        elif cw_degrees == 180:
            x0, x1 = orig_width - word.x1, orig_width - word.x0
            y0, y1 = orig_height - word.y1, orig_height - word.y0
        elif cw_degrees == 270:
            x0, x1 = orig_width - word.y1, orig_width - word.y0
            y0, y1 = word.x0, word.x1
        else:
            raise ValueError(f"Unsupported rotation angle: {cw_degrees}")

        cx0 = max(0.0, min(x0, orig_width))
        cy0 = max(0.0, min(y0, orig_height))
        cx1 = max(0.0, min(x1, orig_width))
        cy1 = max(0.0, min(y1, orig_height))
        if cx1 <= cx0 or cy1 <= cy0:
            continue
        mapped_words.append(Word(text=word.text, x0=cx0, y0=cy0, x1=cx1, y1=cy1))

    return PageText(
        text=rotated.text,
        words=tuple(mapped_words),
        width=orig_width,
        height=orig_height,
    )


async def _read_limited(stream: asyncio.StreamReader | None, limit: int) -> bytes:
    if stream is None:
        return b""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await stream.read(_READ_CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise _OutputLimitError()
        chunks.append(chunk)
    return b"".join(chunks)


def _kill_process_tree(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    if os.name == "posix" and proc.pid:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
            return
        except (ProcessLookupError, PermissionError, OSError):
            pass
    try:
        proc.kill()
    except ProcessLookupError:
        pass


async def _kill_and_reap(
    proc: asyncio.subprocess.Process,
    *reader_tasks: asyncio.Task[bytes],
) -> None:
    _kill_process_tree(proc)
    for task in reader_tasks:
        if not task.done():
            task.cancel()
    if reader_tasks:
        await asyncio.gather(*reader_tasks, return_exceptions=True)
    while proc.returncode is None:
        try:
            await asyncio.wait_for(proc.wait(), timeout=2.0)
            break
        except TimeoutError:
            _kill_process_tree(proc)
    transport = getattr(proc, "_transport", None)
    if transport is not None:
        transport.close()
        await asyncio.sleep(0)


class TesseractOcr:
    """Async OCR page reader using Poppler pdftoppm and Tesseract CLI."""

    def __init__(
        self,
        timeout: float = 30.0,
        *,
        lang: str = "rus+eng",
        min_confidence: float = 30.0,
        psm: int = 3,
        render_scale_to: int = 2400,
        max_output_bytes: int = 32 * 1024 * 1024,
        max_image_pixels: int = 40_000_000,
        pdftoppm_bin: str = "pdftoppm",
        tesseract_bin: str = "tesseract",
        auto_rotate: bool = True,
        min_auto_rotate_words: int = 3,
        min_auto_rotate_conf: float = 45.0,
    ) -> None:
        if not _is_finite_number(timeout) or float(timeout) <= 0.0:
            raise ValueError("timeout must be positive")
        if (
            not _is_finite_number(min_confidence)
            or float(min_confidence) < 0.0
            or float(min_confidence) > 100.0
        ):
            raise ValueError("min_confidence must be within [0, 100]")
        if psm < 1 or psm > 13:
            raise ValueError("psm must be between 1 and 13")
        if render_scale_to < 1:
            raise ValueError("render_scale_to must be positive")
        if max_output_bytes < 1:
            raise ValueError("max_output_bytes must be positive")
        if max_image_pixels < 1:
            raise ValueError("max_image_pixels must be positive")
        if min_auto_rotate_words < 0:
            raise ValueError("min_auto_rotate_words must be non-negative")
        if (
            not _is_finite_number(min_auto_rotate_conf)
            or float(min_auto_rotate_conf) < 0.0
            or float(min_auto_rotate_conf) > 100.0
        ):
            raise ValueError("min_auto_rotate_conf must be within [0, 100]")

        self._timeout = float(timeout)
        self._lang = lang
        self._min_confidence = float(min_confidence)
        self._psm = int(psm)
        self._render_scale_to = int(render_scale_to)
        self._max_output_bytes = int(max_output_bytes)
        self._max_image_pixels = int(max_image_pixels)
        self._pdftoppm_bin = pdftoppm_bin
        self._tesseract_bin = tesseract_bin
        self._auto_rotate = bool(auto_rotate)
        self._min_auto_rotate_words = int(min_auto_rotate_words)
        self._min_auto_rotate_conf = float(min_auto_rotate_conf)

    def _resolve_tool(self, configured: str, label: str) -> str:
        if not isinstance(configured, str) or not configured.strip() or "\x00" in configured:
            raise PdfReadError(f"OCR tool {label!r} is not configured")
        candidate = configured.strip()
        if os.sep in candidate or "/" in candidate or "\\" in candidate:
            tool_path = Path(candidate)
            if not tool_path.is_file() or not os.access(tool_path, os.X_OK):
                raise PdfReadError(
                    f"Configured {label} binary is not an executable file: {candidate}"
                )
            return str(tool_path)

        resolved = shutil.which(candidate)
        if resolved is None:
            raise PdfReadError(
                f"Required {label} binary {candidate!r} was not found on PATH"
            )
        resolved_path = Path(resolved)
        if not resolved_path.is_file() or not os.access(resolved_path, os.X_OK):
            raise PdfReadError(
                f"Resolved {label} binary is not executable: {resolved}"
            )
        return resolved

    def _validate_lang(self) -> str:
        if (
            not isinstance(self._lang, str)
            or not self._lang.strip()
            or self._lang.strip().startswith("-")
            or "\x00" in self._lang
            or any(ch.isspace() for ch in self._lang.strip())
        ):
            raise PdfReadError(f"Invalid Tesseract language configuration: {self._lang!r}")
        return self._lang.strip()

    def _validate_inputs(self, path: Path, page: PageGeometry) -> Path:
        if not isinstance(page, PageGeometry):
            raise PdfReadError(f"Invalid page geometry object: {page!r}")
        if page.number < 1:
            raise PdfReadError(f"Invalid page number: {page.number}")
        if (
            not _is_finite_number(page.width_mm)
            or not _is_finite_number(page.height_mm)
            or page.width_mm <= 0.0
            or page.height_mm <= 0.0
        ):
            raise PdfReadError(f"Invalid page geometry dimensions for page {page.number}")

        pdf_path = Path(path)
        try:
            st = pdf_path.stat()
        except OSError as exc:
            raise PdfReadError(f"Cannot access PDF file {pdf_path}: {exc}") from exc
        if not pdf_path.is_file():
            raise PdfReadError(f"PDF path is not a regular file: {pdf_path}")
        if st.st_size == 0:
            raise PdfReadError(f"PDF file is empty: {pdf_path}")
        return pdf_path

    async def _run_command(
        self,
        args: list[str],
        deadline: float,
        *,
        max_stdout_bytes: int | None = None,
        allow_nonzero: bool = False,
    ) -> tuple[int, bytes, bytes]:
        remaining = deadline - time.monotonic()
        if remaining <= 0.0:
            raise PdfReadError(f"{args[0]} timed out after {self._timeout:.1f}s")

        env = os.environ.copy()
        env["LC_ALL"] = "C"
        env["OMP_THREAD_LIMIT"] = "1"

        try:
            proc = await asyncio.create_subprocess_exec(
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                start_new_session=(os.name == "posix"),
            )
        except OSError as exc:
            raise PdfReadError(f"Failed to start {args[0]}: {exc}") from exc

        stdout_limit = (
            self._max_output_bytes if max_stdout_bytes is None else max_stdout_bytes
        )
        stdout_task = asyncio.create_task(_read_limited(proc.stdout, stdout_limit))
        stderr_task = asyncio.create_task(_read_limited(proc.stderr, _MAX_STDERR_BYTES))

        try:
            async with asyncio.timeout(remaining):
                stdout_bytes, stderr_bytes, returncode = await asyncio.gather(
                    stdout_task, stderr_task, proc.wait()
                )
        except TimeoutError as exc:
            await _kill_and_reap(proc, stdout_task, stderr_task)
            raise PdfReadError(
                f"{args[0]} timed out after {self._timeout:.1f}s"
            ) from exc
        except _OutputLimitError as exc:
            await _kill_and_reap(proc, stdout_task, stderr_task)
            raise PdfReadError(
                f"{args[0]} output exceeded {stdout_limit} bytes"
            ) from exc
        except BaseException:
            await _kill_and_reap(proc, stdout_task, stderr_task)
            raise

        if returncode != 0 and not allow_nonzero:
            err_msg = stderr_bytes.decode("utf-8", errors="replace").strip()
            if len(err_msg) > 500:
                err_msg = err_msg[:500] + "..."
            detail = f": {err_msg}" if err_msg else ""
            raise PdfReadError(f"{args[0]} exited with status {returncode}{detail}")

        return returncode, stdout_bytes, stderr_bytes

    async def _detect_rotation(
        self, tesseract_exe: str, png_path: Path, deadline: float
    ) -> int | None:
        if deadline - time.monotonic() <= 0.5:
            return None
        returncode, stdout_bytes, _ = await self._run_command(
            [tesseract_exe, str(png_path), "stdout", "--psm", "0"],
            deadline,
            max_stdout_bytes=65536,
            allow_nonzero=True,
        )
        if returncode != 0:
            return None
        osd = stdout_bytes.decode("utf-8", errors="replace")
        rot_match = _OSD_ROTATE_RE.search(osd)
        if rot_match is None:
            return None
        cw_degrees = int(rot_match.group(1))
        if cw_degrees not in (90, 180, 270):
            return None
        conf_match = _OSD_CONF_RE.search(osd)
        if conf_match is not None and float(conf_match.group(1)) < 1.0:
            return None
        return cw_degrees

    async def _run_tesseract_tsv(
        self,
        tesseract_exe: str,
        image_path: Path,
        lang: str,
        width_px: int,
        height_px: int,
        deadline: float,
    ) -> tuple[PageText, float]:
        _, stdout_bytes, _ = await self._run_command(
            [
                tesseract_exe,
                str(image_path),
                "stdout",
                "-l",
                lang,
                "--psm",
                str(self._psm),
                "tsv",
            ],
            deadline,
        )
        return _parse_tsv_impl(
            stdout_bytes,
            float(width_px),
            float(height_px),
            min_confidence=self._min_confidence,
        )

    async def read(self, path: Path, page: PageGeometry) -> PageText:
        """Render a single PDF page to PNG via pdftoppm and extract OCR text/words via Tesseract TSV."""
        pdftoppm_exe = self._resolve_tool(self._pdftoppm_bin, "pdftoppm")
        tesseract_exe = self._resolve_tool(self._tesseract_bin, "tesseract")
        lang = self._validate_lang()
        pdf_path = self._validate_inputs(path, page)
        deadline = time.monotonic() + self._timeout

        with tempfile.TemporaryDirectory(prefix="facade-ocr-") as tmp_dir:
            tmp_path = Path(tmp_dir)
            prefix = tmp_path / "page"
            await self._run_command(
                [
                    pdftoppm_exe,
                    "-cropbox",
                    "-scale-to",
                    str(self._render_scale_to),
                    "-png",
                    "-singlefile",
                    "-f",
                    str(page.number),
                    "-l",
                    str(page.number),
                    str(pdf_path),
                    str(prefix),
                ],
                deadline,
            )

            png_path = tmp_path / "page.png"
            width_px, height_px = _read_png_dimensions(
                png_path, self._max_output_bytes, self._max_image_pixels
            )

            primary_text, primary_conf = await self._run_tesseract_tsv(
                tesseract_exe, png_path, lang, width_px, height_px, deadline
            )

            should_try_rotate = (
                self._auto_rotate
                and Image is not None
                and (
                    len(primary_text.words) < self._min_auto_rotate_words
                    or primary_conf < self._min_auto_rotate_conf
                )
            )
            if not should_try_rotate:
                return primary_text

            try:
                cw_degrees = await self._detect_rotation(tesseract_exe, png_path, deadline)
                if cw_degrees is None or deadline - time.monotonic() <= 0.5:
                    return primary_text

                rotated_path = tmp_path / f"page-rot-{cw_degrees}.png"
                rot_w, rot_h = await asyncio.to_thread(
                    _write_rotated_png, png_path, rotated_path, cw_degrees
                )
                rotated_text, rotated_conf = await self._run_tesseract_tsv(
                    tesseract_exe, rotated_path, lang, rot_w, rot_h, deadline
                )
            except (PdfReadError, OSError):
                # Optional orientation recovery must not discard successful first-pass words.
                if primary_text.words:
                    return primary_text
                raise
            if _is_better_ocr_result(
                rotated_text, rotated_conf, primary_text, primary_conf
            ):
                return _map_rotated_page_text(
                    rotated_text, float(width_px), float(height_px), cw_degrees
                )
            return primary_text


def _write_rotated_png(src: Path, dst: Path, cw_degrees: int) -> tuple[int, int]:
    assert Image is not None
    transpose_map = {
        90: Image.Transpose.ROTATE_270,
        180: Image.Transpose.ROTATE_180,
        270: Image.Transpose.ROTATE_90,
    }
    with Image.open(src) as img:
        rotated = img.transpose(transpose_map[cw_degrees])
        rotated.save(dst, format="PNG")
        return rotated.size


def _is_better_ocr_result(
    candidate: PageText,
    candidate_conf: float,
    baseline: PageText,
    baseline_conf: float,
) -> bool:
    cand_chars = sum(len(w.text) for w in candidate.words)
    base_chars = sum(len(w.text) for w in baseline.words)
    if len(candidate.words) > len(baseline.words) and cand_chars > base_chars:
        return True
    if (
        len(candidate.words) == len(baseline.words)
        and len(candidate.words) > 0
        and candidate_conf > baseline_conf + 5.0
    ):
        return True
    return False
