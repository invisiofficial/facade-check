from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO, Protocol, runtime_checkable

from facade_check.domain.models import (
    Decision, ObjectCard, PageFacts, PageGeometry, PageMetadata, PageText, RuleResult, Status,
    StampObservation, VisualObservation,
)


class PdfReadError(Exception):
    pass


class VisionError(Exception):
    pass


class InspectionNotFound(Exception):
    pass


class InspectionConflict(Exception):
    pass


class BadUpload(ValueError):
    pass


class UploadTooLarge(BadUpload):
    pass


class PdfAnalyzer(Protocol):
    async def geometry(self, path: Path) -> tuple[PageGeometry, ...]: ...
    async def text(self, path: Path) -> dict[int, PageText]: ...
    async def render(self, path: Path, page: int, output: Path) -> None: ...


@runtime_checkable
class RangeTextReader(Protocol):
    async def text_for_pages(self, path: Path, pages: tuple[PageGeometry, ...]
                             ) -> tuple[dict[int, PageText], dict[int, str]]: ...


class OcrReader(Protocol):
    async def read(self, path: Path, page: PageGeometry) -> PageText: ...


class MetadataReader(Protocol):
    async def read(self, path: Path, pages: tuple[PageGeometry, ...]) -> dict[int, PageMetadata]: ...


@runtime_checkable
class PartialMetadataReader(Protocol):
    async def read_available(self, path: Path, pages: tuple[PageGeometry, ...]) -> dict[int, PageMetadata]: ...


class PixelReader(Protocol):
    async def sample[T](self, path: Path, page: int,
                        evaluate: Callable[[tuple[int, int], Callable[[tuple[int, int]], tuple[int, int, int]]], T]) -> T: ...


class VisionAnalyzer(Protocol):
    async def classify(self, image: Path) -> VisualObservation: ...
    async def read_stamp(self, image: Path) -> StampObservation: ...
    async def observe(self, image: Path, context: str, fields: tuple[str, ...]) -> dict[str, str]: ...


class Artifacts(Protocol):
    def store_pdf(self, inspection_id: str, source: BinaryIO, limit: int) -> None: ...
    def remove(self, inspection_id: str) -> None: ...
    def pdf_path(self, inspection_id: str) -> Path: ...
    def preview_path(self, inspection_id: str, page: int) -> Path: ...


class InspectionRepository(Protocol):
    def create(self, inspection_id: str, card: ObjectCard, *, owner: str | None = None) -> None: ...
    def get(self, inspection_id: str) -> dict: ...
    def claim(self, vision_model: str | None) -> str | None: ...
    def phase(self, inspection_id: str, message: str) -> None: ...
    def save_pages(self, inspection_id: str, pages: list[PageFacts]) -> None: ...
    def append_results(self, inspection_id: str, results: list[RuleResult]) -> None: ...
    def finish(self, inspection_id: str, status: Status, error: str | None = None) -> None: ...
    def review(self, inspection_id: str, result_id: str, decision: Decision, reason: str) -> None: ...
    def finalize(self, inspection_id: str) -> None: ...
