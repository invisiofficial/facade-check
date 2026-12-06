from __future__ import annotations

import asyncio
import logging
import math
import re
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Callable

from facade_check.adapters.poppler import (
    _INVALID_XML_CHARS_RE,
    _PT_TO_MM,
    PopplerPdf,
    _local_tag,
)
from facade_check.application.ports import PdfReadError
from facade_check.domain.models import FontSpan, ImageOccurrence, PageGeometry, PageMetadata

log = logging.getLogger(__name__)

_SUBSET_PREFIX_RE = re.compile(r"^(?:[A-Z]{6}\+)+")
_WHITESPACE_RE = re.compile(r"\s+")
_PDF2XML_FRAGMENT_RE = re.compile(r"<pdf2xml\b[^>]*>.*</pdf2xml>", re.DOTALL)
_FONT_XML_ZOOM = 3
_UNKNOWN_TOKENS = frozenset({"", "-", "unknown", "n/a", "na", "none", "null"})


def normalize_font_family(family: str | None) -> str:
    if family is None:
        return "unknown"
    cleaned = _WHITESPACE_RE.sub(" ", family.strip())
    if cleaned.startswith("/"):
        cleaned = cleaned[1:].strip()
    cleaned = _SUBSET_PREFIX_RE.sub("", cleaned).strip()
    if cleaned.lower() in _UNKNOWN_TOKENS:
        return "unknown"
    return cleaned


def _parse_finite_float(raw: str | None, *, non_negative: bool = False) -> float | None:
    if raw is None:
        return None
    token = raw.strip()
    if token.lower() in _UNKNOWN_TOKENS:
        return None
    try:
        value = float(token)
    except ValueError:
        return None
    if not math.isfinite(value):
        return None
    if non_negative and value < 0.0:
        return None
    return value


def _parse_int(raw: str | None, *, minimum: int = 0) -> int | None:
    if raw is None:
        return None
    token = raw.strip()
    if token.lower() in _UNKNOWN_TOKENS:
        return None
    try:
        value = int(token)
    except ValueError:
        return None
    if value < minimum:
        return None
    return value


def _parse_pdf2xml_root(xml_bytes: bytes) -> ET.Element:
    text = _INVALID_XML_CHARS_RE.sub("", xml_bytes.decode("utf-8", errors="replace"))
    if not text.strip():
        raise PdfReadError("Empty pdftohtml XML output")
    try:
        return ET.fromstring(text)
    except ET.ParseError as exc:
        match = _PDF2XML_FRAGMENT_RE.search(text)
        if match is None:
            raise PdfReadError(f"Malformed pdftohtml XML output: {exc}") from exc
        try:
            return ET.fromstring(match.group(0))
        except ET.ParseError as inner_exc:
            raise PdfReadError(
                f"Malformed pdftohtml XML output: {inner_exc}"
            ) from inner_exc


def _extract_fonts_by_page(
    xml_bytes: bytes, target_pages: set[int], zoom: float = 1
) -> dict[int, list[FontSpan]]:
    root = _parse_pdf2xml_root(xml_bytes)
    fonts_by_page: dict[int, list[FontSpan]] = {page: [] for page in target_pages}
    font_specs: dict[str, tuple[str, float | None]] = {}

    def register_fontspec(el: ET.Element) -> None:
        spec_id = el.attrib.get("id")
        if spec_id is None:
            return
        family = normalize_font_family(el.attrib.get("family"))
        size_pt = _parse_finite_float(el.attrib.get("size"), non_negative=True)
        font_specs[spec_id] = (family, size_pt)

    # Register any document-level <fontspec> elements before scanning pages.
    for child in root:
        if _local_tag(child.tag) == "fontspec":
            register_fontspec(child)

    for el in root.iter():
        if _local_tag(el.tag) != "page":
            continue
        page_num = _parse_int(el.attrib.get("number"), minimum=1)
        if page_num is None:
            raise PdfReadError(
                f"Invalid page number in pdftohtml output: {el.attrib.get('number')!r}"
            )

        # Register fontspecs across all emitted pages because IDs are document-global.
        for child in el:
            if _local_tag(child.tag) == "fontspec":
                register_fontspec(child)

        if page_num not in target_pages:
            continue

        page_spans = fonts_by_page[page_num]
        for text_el in el.iter():
            if _local_tag(text_el.tag) != "text":
                continue
            span_text = "".join(text_el.itertext()).strip()
            if not span_text:
                continue

            font_id = text_el.attrib.get("font")
            if font_id is not None and font_id in font_specs:
                family, size_pt = font_specs[font_id]
            else:
                family = normalize_font_family(text_el.attrib.get("family"))
                size_pt = _parse_finite_float(
                    text_el.attrib.get("size"), non_negative=True
                )

            left_pt = _parse_finite_float(text_el.attrib.get("left"))
            top_pt = _parse_finite_float(text_el.attrib.get("top"))
            x_mm = None if left_pt is None else left_pt * _PT_TO_MM / zoom
            y_mm = None if top_pt is None else top_pt * _PT_TO_MM / zoom

            page_spans.append(
                FontSpan(
                    text=span_text,
                    family=family,
                    size_pt=None if size_pt is None else size_pt / zoom,
                    x_mm=x_mm,
                    y_mm=y_mm,
                )
            )

    return fonts_by_page


def _extract_images_by_page(
    images_bytes: bytes, target_pages: set[int]
) -> dict[int, list[ImageOccurrence]]:
    text = images_bytes.decode("utf-8", errors="replace").replace("\r\n", "\n")
    images_by_page: dict[int, list[ImageOccurrence]] = {page: [] for page in target_pages}

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("---"):
            continue
        parts = line.split()
        if len(parts) < 5:
            continue
        page_num = _parse_int(parts[0], minimum=1)
        if page_num is None or page_num not in target_pages:
            continue

        raw_kind = parts[2].strip().lower()
        kind = "unknown" if raw_kind in _UNKNOWN_TOKENS else raw_kind
        width_px = _parse_int(parts[3], minimum=0)
        height_px = _parse_int(parts[4], minimum=0)

        x_idx: int | None = None
        y_idx: int | None = None
        if len(parts) >= 12:
            if parts[10].startswith("["):
                x_idx = 11
                y_idx = 12 if len(parts) > 12 else None
            elif len(parts) >= 16:
                x_idx = 12
                y_idx = 13
            elif len(parts) == 15:
                x_idx = 11
                y_idx = 12
            elif len(parts) == 14:
                x_idx = 12
                y_idx = 13
            elif len(parts) == 13:
                x_idx = 11
                y_idx = 12
            else:
                x_idx = 11

        x_dpi = (
            _parse_finite_float(parts[x_idx], non_negative=True)
            if x_idx is not None and x_idx < len(parts)
            else None
        )
        y_dpi = (
            _parse_finite_float(parts[y_idx], non_negative=True)
            if y_idx is not None and y_idx < len(parts)
            else None
        )

        images_by_page[page_num].append(
            ImageOccurrence(
                page=page_num,
                width_px=width_px,
                height_px=height_px,
                x_dpi=x_dpi,
                y_dpi=y_dpi,
                kind=kind,
            )
        )

    return images_by_page


def _build_metadata_map(
    xml_bytes: bytes,
    images_bytes: bytes,
    pages_by_num: dict[int, PageGeometry],
    zoom: float = 1,
) -> dict[int, PageMetadata]:
    target_pages = set(pages_by_num)
    fonts_by_page = _extract_fonts_by_page(xml_bytes, target_pages, zoom)
    images_by_page = _extract_images_by_page(images_bytes, target_pages)
    return {
        page_num: PageMetadata(
            page=page_num,
            geometry=geometry,
            fonts=tuple(fonts_by_page.get(page_num, ())),
            images=tuple(images_by_page.get(page_num, ())),
        )
        for page_num, geometry in pages_by_num.items()
    }


class PopplerMetadata:
    """Async PDF font and image metadata extractor backed by Poppler CLI utilities."""

    def __init__(
        self,
        timeout: float | None = None,
        *,
        max_output_bytes: int | None = None,
        pdftohtml_bin: str = "pdftohtml",
        pdfimages_bin: str = "pdfimages",
        pdf_runner: PopplerPdf | None = None,
    ) -> None:
        if pdf_runner is None:
            effective_timeout = 20.0 if timeout is None else float(timeout)
            effective_max_bytes = (
                32 * 1024 * 1024 if max_output_bytes is None else int(max_output_bytes)
            )
            runner = PopplerPdf(
                timeout=effective_timeout,
                max_output_bytes=effective_max_bytes,
            )
        else:
            runner = pdf_runner
            effective_timeout = (
                runner._timeout if timeout is None else float(timeout)
            )
            effective_max_bytes = (
                runner._max_output_bytes
                if max_output_bytes is None
                else int(max_output_bytes)
            )

        if effective_timeout <= 0:
            raise ValueError("timeout must be positive")
        if effective_max_bytes < 1:
            raise ValueError("max_output_bytes must be positive")

        self._runner = runner
        self._timeout = effective_timeout
        self._max_output_bytes = effective_max_bytes
        self._pdftohtml_bin = pdftohtml_bin
        self._pdfimages_bin = pdfimages_bin

    async def read(
        self, path: Path, pages: tuple[PageGeometry, ...]
    ) -> dict[int, PageMetadata]:
        return await self._read(path, pages, partial=False)

    async def read_available(
        self, path: Path, pages: tuple[PageGeometry, ...],
    ) -> dict[int, PageMetadata]:
        return await self._read(path, pages, partial=True)

    async def _read(self, path: Path, pages: tuple[PageGeometry, ...], *, partial: bool
                    ) -> dict[int, PageMetadata]:
        pdf_path = self._runner._validate_input_path(path)
        if not pages:
            return {}

        pages_by_num: dict[int, PageGeometry] = {}
        for page in pages:
            if page.number < 1:
                raise PdfReadError(f"Invalid page number: {page.number}")
            pages_by_num[page.number] = page

        first_page = min(pages_by_num)
        last_page = max(pages_by_num)
        deadline = time.monotonic() + self._timeout

        html_cmd = [
            self._pdftohtml_bin,
            "-xml",
            "-zoom",
            str(_FONT_XML_ZOOM),
            "-noroundcoord",
            "-i",
            "-f",
            str(first_page),
            "-l",
            str(last_page),
            "-stdout",
            str(pdf_path),
        ]
        images_cmd = [
            self._pdfimages_bin,
            "-list",
            "-f",
            str(first_page),
            "-l",
            str(last_page),
            str(pdf_path),
        ]

        if partial:
            async def extract[T](command: list[str], parser: Callable[[bytes], T]) -> T | None:
                try:
                    raw = await self._runner._run_command(command, deadline,
                        max_stdout_bytes=self._max_output_bytes)
                    async with asyncio.timeout(max(0, deadline - time.monotonic())):
                        return await asyncio.to_thread(parser, raw)
                except (TimeoutError, PdfReadError) as error:
                    log.warning('PDF metadata (%s) unavailable: %s', command[0], str(error) or 'timeout')
                    return None

            targets = set(pages_by_num)
            async with asyncio.TaskGroup() as tg:
                font_task = tg.create_task(extract(html_cmd, lambda raw: _extract_fonts_by_page(raw, targets, _FONT_XML_ZOOM)))
                image_task = tg.create_task(extract(images_cmd, lambda raw: _extract_images_by_page(raw, targets)))
            fonts, images = font_task.result(), image_task.result()
            if fonts is None and images is None:
                return {}
            return {
                number: PageMetadata(number, page, tuple((fonts or {}).get(number, ())),
                                     tuple((images or {}).get(number, ())))
                for number, page in pages_by_num.items()
            }

        try:
            async with asyncio.TaskGroup() as tg:
                xml_task = tg.create_task(
                    self._runner._run_command(
                        html_cmd,
                        deadline,
                        max_stdout_bytes=self._max_output_bytes,
                    )
                )
                images_task = tg.create_task(
                    self._runner._run_command(
                        images_cmd,
                        deadline,
                        max_stdout_bytes=self._max_output_bytes,
                    )
                )
        except* PdfReadError as exc_group:
            raise exc_group.exceptions[0] from exc_group.exceptions[0].__cause__

        xml_bytes = xml_task.result()
        images_bytes = images_task.result()

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise PdfReadError(
                f"Metadata parsing timed out after {self._timeout:.1f}s"
            )
        try:
            async with asyncio.timeout(remaining):
                return await asyncio.to_thread(
                    _build_metadata_map,
                    xml_bytes,
                    images_bytes,
                    pages_by_num,
                    _FONT_XML_ZOOM,
                )
        except TimeoutError as exc:
            raise PdfReadError(
                f"Metadata parsing timed out after {self._timeout:.1f}s"
            ) from exc
