from dataclasses import dataclass, field
from enum import StrEnum
import re
from uuid import uuid4


class Status(StrEnum):
    QUEUED = 'queued'
    RUNNING = 'running'
    COMPLETED = 'completed'
    PARTIAL = 'partial'
    FAILED = 'failed'


class Outcome(StrEnum):
    PASSED = 'passed'
    FINDING = 'finding'
    NOT_CHECKED = 'not_checked'
    NOT_APPLICABLE = 'not_applicable'


class Decision(StrEnum):
    CONFIRMED = 'confirmed'
    REJECTED = 'rejected'


class Verdict(StrEnum):
    CONFORMS = 'conforms'
    REVISION = 'revision'
    EXPERT = 'expert'


@dataclass(frozen=True, slots=True)
class ObjectCard:
    address: str
    cadastral_number: str
    territory_category: str
    is_heritage: bool
    package_type: str = 'full'

    def __post_init__(self) -> None:
        if self.package_type not in {'full', 'local_change'}:
            raise ValueError('Выберите полный комплект или локальное изменение.')
        address = self.address.strip()
        cadastral = self.cadastral_number.strip()
        if not 1 <= len(address) <= 250:
            raise ValueError('Укажите адрес (до 250 символов).')
        if not re.fullmatch(r'[0-9]{2}:[0-9]{2}:[0-9]{1,10}:[0-9]{1,12}', cadastral):
            raise ValueError('Укажите кадастровый номер участка, например 54:35:000000:123.')
        if self.territory_category not in {'I', 'II', 'III', 'IV', 'V'}:
            raise ValueError('Выберите категорию территории от I до V.')
        object.__setattr__(self, 'address', address)
        object.__setattr__(self, 'cadastral_number', cadastral)


@dataclass(frozen=True, slots=True)
class PageGeometry:
    number: int
    width_mm: float
    height_mm: float


@dataclass(frozen=True, slots=True)
class FontSpan:
    text: str
    family: str
    size_pt: float | None
    x_mm: float | None
    y_mm: float | None


@dataclass(frozen=True, slots=True)
class ImageOccurrence:
    page: int
    width_px: int | None
    height_px: int | None
    x_dpi: float | None
    y_dpi: float | None
    kind: str = "image"


@dataclass(frozen=True, slots=True)
class PageMetadata:
    page: int
    geometry: PageGeometry
    fonts: tuple[FontSpan, ...] = ()
    images: tuple[ImageOccurrence, ...] = ()


@dataclass(frozen=True, slots=True)
class Word:
    text: str
    x0: float
    y0: float
    x1: float
    y1: float


@dataclass(frozen=True, slots=True)
class PageText:
    text: str
    words: tuple[Word, ...]
    width: float
    height: float
    source: str = 'pdf_text'


@dataclass(frozen=True, slots=True)
class PageFacts:
    geometry: PageGeometry
    text: PageText | None
    sheet: int | str | None = None
    kind: str | None = None
    excerpt: str | None = None
    identity_source: str | None = None
    identity_from_stamp: bool = False
    native_text: PageText | None = None
    identity_conflicted: bool = False


@dataclass(frozen=True, slots=True)
class Evidence:
    page: int | None = None
    sheet: int | str | None = None
    quote: str | None = None
    preview: bool = False
    source: str | None = None


@dataclass(frozen=True, slots=True)
class RuleResult:
    rule_id: str
    outcome: Outcome
    message: str
    evidence: Evidence | None = None
    id: str = field(default_factory=lambda: uuid4().hex)


@dataclass(frozen=True, slots=True)
class VisualObservation:
    kind: str
    detail: str


@dataclass(frozen=True, slots=True)
class StampObservation:
    performed: str
    checked: str
    detail: str
