from __future__ import annotations

import asyncio
import logging
import math
import os
import re
import signal
import tempfile
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

from facade_check.application.ports import PdfReadError
from facade_check.domain.models import PageGeometry, PageText, Word

log = logging.getLogger(__name__)

_PT_TO_MM = 25.4 / 72.0
_READ_CHUNK_BYTES = 65536
_MAX_STDERR_BYTES = 1024 * 1024
_TEXT_BATCH_PAGES = 6

_PAGES_RE = re.compile(r"^Pages:\s+(\d+)\s*$", re.MULTILINE)
_ENCRYPTED_RE = re.compile(r"^Encrypted:\s+(.+?)\s*$", re.MULTILINE)
_PAGE_SIZE_RE = re.compile(
    r"^Page\s+(\d+)\s+size:\s+([0-9.eE+-]+)\s+x\s+([0-9.eE+-]+)\s+pts\b",
    re.MULTILINE,
)
_PAGE_ROT_RE = re.compile(r"^Page\s+(\d+)\s+rot:\s+(-?\d+)\s*$", re.MULTILINE)
_PAGE_MEDIABOX_RE = re.compile(
    r"^Page\s+(\d+)\s+MediaBox:\s+([0-9.eE+-]+)\s+([0-9.eE+-]+)\s+([0-9.eE+-]+)\s+([0-9.eE+-]+)\s*$",
    re.MULTILINE,
)
_PAGE_CROPBOX_RE = re.compile(
    r"^Page\s+(\d+)\s+CropBox:\s+([0-9.eE+-]+)\s+([0-9.eE+-]+)\s+([0-9.eE+-]+)\s+([0-9.eE+-]+)\s*$",
    re.MULTILINE,
)
_INVALID_XML_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_DOC_FRAGMENT_RE = re.compile(r"<doc\b[^>]*>.*</doc>", re.DOTALL)


class _OutputLimitError(Exception):
    pass


@dataclass(slots=True)
class _PageBoxInfo:
    size: tuple[float, float] | None = None
    rot: int = 0
    media_box: tuple[float, float, float, float] | None = None
    crop_box: tuple[float, float, float, float] | None = None


def _local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def _norm_box(
    x0: float, y0: float, x1: float, y1: float
) -> tuple[float, float, float, float]:
    return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))


async def _read_limited(
    stream: asyncio.StreamReader | None, limit: int
) -> bytes:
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


async def _kill_and_reap(
    proc: asyncio.subprocess.Process,
    *reader_tasks: asyncio.Task[bytes],
) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    for task in reader_tasks:
        task.cancel()
    await asyncio.gather(*reader_tasks, return_exceptions=True)
    transport = proc._transport
    for fd in (1, 2):
        if pipe := transport.get_pipe_transport(fd):
            pipe.close()
    await proc.wait()
    transport.close()


class PopplerPdf:
    """Async PDF reader backed by Poppler CLI utilities."""

    def __init__(
        self,
        timeout: float = 20.0,
        max_pages: int = 60,
        *,
        max_output_bytes: int = 32 * 1024 * 1024,
        render_scale_to: int = 1550,
        pdfinfo_bin: str = "pdfinfo",
        pdftotext_bin: str = "pdftotext",
        pdftoppm_bin: str = "pdftoppm",
    ) -> None:
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        if max_pages < 1:
            raise ValueError("max_pages must be at least 1")
        if max_output_bytes < 1:
            raise ValueError("max_output_bytes must be positive")
        if render_scale_to < 1:
            raise ValueError("render_scale_to must be positive")
        self._timeout = float(timeout)
        self._max_pages = int(max_pages)
        self._max_output_bytes = int(max_output_bytes)
        self._render_scale_to = int(render_scale_to)
        self._pdfinfo_bin = pdfinfo_bin
        self._pdftotext_bin = pdftotext_bin
        self._pdftoppm_bin = pdftoppm_bin

    def _validate_input_path(self, path: Path) -> Path:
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
    ) -> bytes:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise PdfReadError(f"{args[0]} timed out after {self._timeout:.1f}s")

        env = os.environ.copy()
        env["LC_ALL"] = "C"

        try:
            proc = await asyncio.create_subprocess_exec(
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                start_new_session=True,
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

        if returncode != 0:
            err_msg = stderr_bytes.decode("utf-8", errors="replace").strip()
            if len(err_msg) > 500:
                err_msg = err_msg[:500] + "..."
            detail = f": {err_msg}" if err_msg else ""
            raise PdfReadError(f"{args[0]} exited with status {returncode}{detail}")

        return stdout_bytes

    async def _probe_pdf(self, pdf_path: Path, deadline: float) -> int:
        raw = await self._run_command([self._pdfinfo_bin, str(pdf_path)], deadline)
        info = raw.decode("utf-8", errors="replace").replace("\r\n", "\n")

        enc_matches = _ENCRYPTED_RE.findall(info)
        if not enc_matches:
            raise PdfReadError(f"Missing encryption status in pdfinfo output: {pdf_path}")
        if enc_matches[-1].strip().lower() != "no":
            raise PdfReadError(f"PDF is encrypted: {pdf_path}")

        page_matches = _PAGES_RE.findall(info)
        if not page_matches:
            raise PdfReadError(f"Missing page count in pdfinfo output: {pdf_path}")
        page_count = int(page_matches[-1])
        if page_count < 1:
            raise PdfReadError(f"PDF has invalid page count ({page_count}): {pdf_path}")
        if page_count > self._max_pages:
            raise PdfReadError(
                f"PDF page count {page_count} exceeds limit {self._max_pages}: {pdf_path}"
            )
        return page_count

    async def _visible_page_sizes_pt(
        self, pdf_path: Path, page_count: int, deadline: float
    ) -> dict[int, tuple[float, float]]:
        raw = await self._run_command(
            [
                self._pdfinfo_bin,
                "-f",
                "1",
                "-l",
                str(page_count),
                "-box",
                str(pdf_path),
            ],
            deadline,
        )
        text = raw.decode("utf-8", errors="replace").replace("\r\n", "\n")

        pages: dict[int, _PageBoxInfo] = {
            n: _PageBoxInfo() for n in range(1, page_count + 1)
        }

        for m in _PAGE_SIZE_RE.finditer(text):
            num = int(m.group(1))
            if num in pages:
                pages[num].size = (float(m.group(2)), float(m.group(3)))

        for m in _PAGE_ROT_RE.finditer(text):
            num = int(m.group(1))
            if num in pages:
                pages[num].rot = int(m.group(2))

        for m in _PAGE_MEDIABOX_RE.finditer(text):
            num = int(m.group(1))
            if num in pages:
                pages[num].media_box = _norm_box(
                    float(m.group(2)),
                    float(m.group(3)),
                    float(m.group(4)),
                    float(m.group(5)),
                )

        for m in _PAGE_CROPBOX_RE.finditer(text):
            num = int(m.group(1))
            if num in pages:
                pages[num].crop_box = _norm_box(
                    float(m.group(2)),
                    float(m.group(3)),
                    float(m.group(4)),
                    float(m.group(5)),
                )

        sizes_pt: dict[int, tuple[float, float]] = {}
        for num in range(1, page_count + 1):
            box = pages[num]
            width_pt: float | None = None
            height_pt: float | None = None

            if box.crop_box is not None:
                cx0, cy0, cx1, cy1 = box.crop_box
                if box.media_box is not None:
                    mx0, my0, mx1, my1 = box.media_box
                    cx0 = max(cx0, mx0)
                    cy0 = max(cy0, my0)
                    cx1 = min(cx1, mx1)
                    cy1 = min(cy1, my1)
                if cx1 > cx0 and cy1 > cy0:
                    width_pt, height_pt = cx1 - cx0, cy1 - cy0

            if (width_pt is None or height_pt is None) and box.media_box is not None:
                mx0, my0, mx1, my1 = box.media_box
                if mx1 > mx0 and my1 > my0:
                    width_pt, height_pt = mx1 - mx0, my1 - my0

            if (width_pt is None or height_pt is None) and box.size is not None:
                width_pt, height_pt = box.size

            if (
                width_pt is None
                or height_pt is None
                or not math.isfinite(width_pt)
                or not math.isfinite(height_pt)
                or width_pt <= 0
                or height_pt <= 0
            ):
                raise PdfReadError(f"Invalid geometry on page {num} of {pdf_path}")

            if (box.rot // 90) % 2 == 1:
                width_pt, height_pt = height_pt, width_pt

            sizes_pt[num] = (width_pt, height_pt)

        return sizes_pt

    def _parse_bbox_xml(self, xml_bytes: bytes) -> list[ET.Element]:
        text = _INVALID_XML_CHARS_RE.sub(
            "", xml_bytes.decode("utf-8", errors="replace")
        )
        try:
            root = ET.fromstring(text)
        except ET.ParseError as exc:
            # Fallback to <doc>...</doc> if malformed PDF metadata corrupted <head>.
            match = _DOC_FRAGMENT_RE.search(text)
            if match is None:
                raise PdfReadError(f"Malformed pdftotext XML output: {exc}") from exc
            try:
                root = ET.fromstring(match.group(0))
            except ET.ParseError as inner_exc:
                raise PdfReadError(
                    f"Malformed pdftotext XML output: {inner_exc}"
                ) from inner_exc

        return [el for el in root.iter() if _local_tag(el.tag) == "page"]

    def _extract_page_text(
        self, page_el: ET.Element, width_pt: float, height_pt: float
    ) -> PageText:
        words: list[Word] = []
        blocks: list[str] = []

        block_els = [el for el in page_el.iter() if _local_tag(el.tag) == "block"]
        containers = block_els if block_els else [page_el]

        for container in containers:
            lines: list[str] = []
            for line_el in container.iter():
                if _local_tag(line_el.tag) != "line":
                    continue
                line_tokens: list[str] = []
                for word_el in line_el:
                    if _local_tag(word_el.tag) != "word":
                        continue
                    token = (word_el.text or "").strip()
                    if not token:
                        continue
                    try:
                        x0 = float(word_el.attrib["xMin"])
                        y0 = float(word_el.attrib["yMin"])
                        x1 = float(word_el.attrib["xMax"])
                        y1 = float(word_el.attrib["yMax"])
                    except (KeyError, ValueError) as exc:
                        raise PdfReadError(
                            f"Invalid word bounding box in pdftotext output: {exc}"
                        ) from exc
                    if not (
                        math.isfinite(x0)
                        and math.isfinite(y0)
                        and math.isfinite(x1)
                        and math.isfinite(y1)
                    ):
                        raise PdfReadError("Non-finite word bounding box coordinates")

                    nx0, ny0, nx1, ny1 = _norm_box(x0, y0, x1, y1)
                    if nx1 <= 0.0 or nx0 >= width_pt or ny1 <= 0.0 or ny0 >= height_pt:
                        continue

                    words.append(Word(text=token, x0=nx0, y0=ny0, x1=nx1, y1=ny1))
                    line_tokens.append(token)
                if line_tokens:
                    lines.append(" ".join(line_tokens))
            if lines:
                blocks.append("\n".join(lines))

        return PageText(
            text="\n\n".join(blocks),
            words=tuple(words),
            width=width_pt,
            height=height_pt,
        )

    async def geometry(self, path: Path) -> tuple[PageGeometry, ...]:
        pdf_path = self._validate_input_path(path)
        deadline = time.monotonic() + self._timeout
        page_count = await self._probe_pdf(pdf_path, deadline)
        sizes_pt = await self._visible_page_sizes_pt(pdf_path, page_count, deadline)
        return tuple(
            PageGeometry(
                number=num,
                width_mm=sizes_pt[num][0] * _PT_TO_MM,
                height_mm=sizes_pt[num][1] * _PT_TO_MM,
            )
            for num in range(1, page_count + 1)
        )

    def _build_text_map(
        self,
        raw: bytes,
        sizes_pt: dict[int, tuple[float, float]],
        page_count: int,
    ) -> dict[int, PageText]:
        page_els = self._parse_bbox_xml(raw)
        if len(page_els) != page_count:
            raise PdfReadError(
                f"Expected {page_count} pages in pdftotext output, got {len(page_els)}"
            )

        result: dict[int, PageText] = {}
        for num in range(1, page_count + 1):
            width_pt, height_pt = sizes_pt[num]
            result[num] = self._extract_page_text(page_els[num - 1], width_pt, height_pt)
        return result

    async def text(self, path: Path) -> dict[int, PageText]:
        pdf_path = self._validate_input_path(path)
        deadline = time.monotonic() + self._timeout
        page_count = await self._probe_pdf(pdf_path, deadline)
        sizes_pt = await self._visible_page_sizes_pt(pdf_path, page_count, deadline)

        raw = await self._run_command(
            [
                self._pdftotext_bin,
                "-bbox-layout",
                "-cropbox",
                "-f",
                "1",
                "-l",
                str(page_count),
                str(pdf_path),
                "-",
            ],
            deadline,
        )
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise PdfReadError(
                f"{self._pdftotext_bin} timed out after {self._timeout:.1f}s"
            )
        try:
            async with asyncio.timeout(remaining):
                return await asyncio.to_thread(
                    self._build_text_map, raw, sizes_pt, page_count
                )
        except TimeoutError as exc:
            raise PdfReadError(
                f"{self._pdftotext_bin} timed out after {self._timeout:.1f}s"
            ) from exc

    async def text_for_pages(
        self, path: Path, geometry: tuple[PageGeometry, ...],
    ) -> tuple[dict[int, PageText], dict[int, str]]:
        """Read bounded ranges after geometry validation; never shift page numbering."""
        pdf_path = self._validate_input_path(path)
        deadline = time.monotonic() + self._timeout
        pages = [page.number for page in geometry]
        if pages != list(range(1, len(pages) + 1)) or len(pages) > self._max_pages:
            raise PdfReadError("Invalid page range for text extraction")
        sizes = {p.number: (p.width_mm / _PT_TO_MM, p.height_mm / _PT_TO_MM) for p in geometry}
        result: dict[int, PageText] = {}
        issues: dict[int, str] = {}

        def parse(raw: bytes, group: list[int]) -> tuple[dict[int, PageText], dict[int, str]]:
            elements = self._parse_bbox_xml(raw)
            if len(elements) != len(group):
                raise PdfReadError("Unexpected page count in pdftotext range")
            extracted, unreadable = {}, {}
            for number, element in zip(group, elements, strict=True):
                try:
                    extracted[number] = self._extract_page_text(element, *sizes[number])
                except PdfReadError:
                    unreadable[number] = 'Не удалось прочитать координаты текста на странице.'
            return extracted, unreadable

        groups = [pages[i:i + _TEXT_BATCH_PAGES] for i in range(0, len(pages), _TEXT_BATCH_PAGES)]
        remaining_bytes = self._max_output_bytes
        while groups:
            group = groups.pop(0)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                issues.update((n, 'Исчерпан бюджет чтения текстового слоя PDF.')
                              for n in group if n not in issues)
                continue
            if remaining_bytes <= 0:
                issues.update((n, 'Исчерпан лимит объёма извлечённого текста PDF.') for n in group)
                continue
            # Leave time for other ranges. Retry smaller pieces only after the initial ranges.
            allotment = min(remaining, max(.1, remaining * 1.5 / (len(groups) + 1)))
            try:
                async with asyncio.timeout(allotment):
                    raw = await self._run_command([
                        self._pdftotext_bin, '-bbox-layout', '-cropbox', '-f', str(group[0]),
                        '-l', str(group[-1]), str(pdf_path.absolute()), '-',
                    ], min(deadline, time.monotonic() + allotment), max_stdout_bytes=remaining_bytes)
                    extracted, unreadable = await asyncio.to_thread(parse, raw, group)
            except (TimeoutError, PdfReadError) as error:
                log.warning('PDF text pages %s–%s unavailable: %s', group[0], group[-1], str(error) or 'timeout')
                message = ('Истекло время чтения диапазона текстового слоя PDF.'
                           if isinstance(error, TimeoutError) or isinstance(error.__cause__, TimeoutError)
                           else 'Не удалось прочитать текстовый слой диапазона PDF.')
                issues.update((n, message) for n in group)
                if len(group) > 1:
                    middle = len(group) // 2
                    groups.extend((group[:middle], group[middle:]))
                continue
            remaining_bytes -= len(raw)
            result.update(extracted)
            issues.update(unreadable)
            for n in extracted:
                issues.pop(n, None)
        return result, issues

    async def render(self, path: Path, page: int, output: Path) -> None:
        if page < 1:
            raise PdfReadError(f"Invalid page number: {page}")

        pdf_path = self._validate_input_path(path)
        out_path = Path(output)
        deadline = time.monotonic() + self._timeout
        page_count = await self._probe_pdf(pdf_path, deadline)
        if page > page_count:
            raise PdfReadError(
                f"Requested page {page} exceeds PDF page count {page_count}"
            )

        out_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            dir=out_path.parent, prefix=".poppler-"
        ) as tmp_dir:
            prefix = Path(tmp_dir) / "page"
            await self._run_command(
                [
                    self._pdftoppm_bin,
                    "-cropbox",
                    "-scale-to",
                    str(self._render_scale_to),
                    "-jpeg",
                    "-singlefile",
                    "-f",
                    str(page),
                    "-l",
                    str(page),
                    str(pdf_path),
                    str(prefix),
                ],
                deadline,
            )
            rendered = Path(tmp_dir) / "page.jpg"
            try:
                st = rendered.stat()
            except OSError as exc:
                raise PdfReadError(
                    f"pdftoppm did not produce output image for page {page}: {exc}"
                ) from exc
            if st.st_size == 0:
                raise PdfReadError(f"pdftoppm produced empty image for page {page}")
            if st.st_size > self._max_output_bytes:
                raise PdfReadError(
                    f"Rendered image exceeds {self._max_output_bytes} bytes"
                )
            with rendered.open("rb") as fh:
                if fh.read(2) != b"\xff\xd8":
                    raise PdfReadError("pdftoppm output is not a valid JPEG file")
            os.replace(rendered, out_path)
