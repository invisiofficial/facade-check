from __future__ import annotations

from dataclasses import dataclass
import re

from facade_check.domain.models import (
    Evidence,
    ObjectCard,
    Outcome,
    PageFacts,
    RuleResult,
    Word,
)

from facade_check.rules.placement import check_equipment_item
from facade_check.rules.sheets import EXPECTED

RULE_IDS = ("advertising", "address_signs", "equipment")

_CLAUSE_3979_P343 = (
    "постановление мэрии г. Новосибирска № 3979 "
    "(ред. от 10.12.2025 № 13356), п. 3.4.3"
)
_CLAUSE_3979_P14 = "постановление мэрии г. Новосибирска № 3979, п. 1.4"
_CLAUSE_3979_P24 = (
    "постановление мэрии г. Новосибирска № 3979 "
    "(ред. от 10.12.2025 № 13356), п. 2.4"
)
_CLAUSE_3545_BASE = (
    "постановление мэрии г. Новосибирска № 3545 "
    "(в ред. от 26.05.2025 № 5556)"
)
_RAL_RE = re.compile(r"\bRAL\s*(\d{4})\b", re.IGNORECASE)
_NCS_RE = re.compile(
    r"\bNCS(?:\s+S)?\s+\d{4}-(?:N|[YRGB](?:\d{2}[YRGB])?)\b",
    re.IGNORECASE,
)

_BUILD_YEAR_RE = re.compile(
    r"\bгод\s+постройки\s*[:–-]?\s*(1[89]\d{2}|20\d{2})\b",
    re.IGNORECASE,
)

_POS_PREFIX_RE = re.compile(r"^([А-ЯЁA-Z]{1,4})\s*[-№#]?\s*(\d+(?:\.\d+)?)$", re.IGNORECASE)
_NUM_ROW_ID_RE = re.compile(r"^[1-9]\d*(?:\.\d+){0,2}$")

_CONSOLE_RE = re.compile(
    r"\b(?:кронштейн\w*|панель-кронштейн\w*|консольн\w*|консол[ьи]\w*)\b",
    re.IGNORECASE,
)
_ADDRESS_SIGN_RE = re.compile(
    r"(?:"
    r"указател\w*\s+с\s+наименованием\s+улиц\w*"
    r"|адресн\w*\s+(?:указател\w*|знак\w*|табличк\w*|аншлаг\w*)"
    r"|домов\w*\s+(?:знак\w*|указател\w*)"
    r"|аншлаг\w*"
    r"|наименован\w+\s+улиц\w*\s+и\s+номер\w*\s+дом\w*"
    r")",
    re.IGNORECASE,
)
_TABLE_PLAQUE_RE = re.compile(r"(?:отдельно размещаемая )?табличка", re.IGNORECASE)
_URBAN_WAYFINDING_RE = re.compile(
    r"(?:иной\s+)?указатель,?\s+содержащий\s+информацию\s+ориентирования\s+в\s+городской\s+среде"
    r"|(?:иные\s+)?указатели,?\s+содержащие\s+информацию\s+ориентирования\s+в\s+городской\s+среде",
    re.IGNORECASE,
)
_SIGN_ELEMENT_RE = re.compile(
    r"\b(?:"
    r"РК\s*[-№]?\s*\d+"
    r"|ИК\s*[-№]?\s*\d+"
    r"|кронштейн\w*|панель-кронштейн\w*|консольн\w*|консол[ьи]\w*"
    r"|вывеск\w*|настенн\w+\s+панно|светов\w+\s+короб\w*|лайтбокс\w*"
    r"|объ[её]мн\w+\s+букв\w*|табличк\w*|информационн\w+\s+стенд\w*"
    r"|рекламн\w+\s+конструкц\w*|информационн\w+\s+конструкц\w*"
    r"|медиафасад\w*|видеоэкран\w*"
    r")",
    re.IGNORECASE,
)
_EQUIPMENT_RE = re.compile(
    r"\b(?:"
    r"вентканал\w*|воздуховод\w*|вытяжк\w*"
    r"|вентиляционн\w+\s+(?:реш[её]тк\w*|короб\w*|канал\w*|оборудован\w*|установк\w*|шахт\w*)"
    r"|кондиционер\w*|сплит-систем\w*|наружн\w+\s+блок\w*(?:\s+кондиционирован\w*|\s+сплит)?"
    r"|антенн\w*|спутникова?\w*\s+тарелк\w*"
    r"|камер\w+\s+видеонаблюдени\w*|банкомат\w*|водосточн\w+\s+труб\w*"
    r"|почтов\w+\s+ящик\w*|электрощит\w*|флагшток\w*|кабельн\w+\s+лини\w*"
    r"|инженерн\w+\s+оборудован\w*"
    r"|техническ\w+\s+(?:устройств\w*|оборудован\w*)"
    r")",
    re.IGNORECASE,
)

_TOC_LINE_RE = re.compile(
    r"^\s*\d{1,2}\s+(?:"
    r"общие\s+данные"
    r"|существующ\w+\s+архитектурно"
    r"|перспективн\w+\s+архитектурно"
    r"|схема\s+(?:существующего|перспективного)"
    r"|ведомость\s+(?:существующ|перспективн)"
    r"|фотофиксация"
    r")\b",
    re.IGNORECASE,
)
_TOC_BANNER_RE = re.compile(
    r"ведомость\s+чертежей\s+и\s+документов\s+основного\s+комплекта",
    re.IGNORECASE,
)
_STAMP_OR_META_LINE_RE = re.compile(
    r"^(?:"
    r"GSPublisherVersion"
    r"|(?:выполнил|проверил|разработчик|нормоконтроль|гип|гап)\b"
    r"|(?:подпись|подп\.|примечания)\s*:?$"
    r"|(?:pdf|embedded)\s+font\b"
    r"|шрифт\s+(?:чертежа|документа|основной\s+надписи|штампа|pdf|файла)\b"
    r")",
    re.IGNORECASE,
)
_EMBEDDED_FONT_PHRASE_RE = re.compile(
    r"(?:"
    r"(?:pdf|embedded|drawing|cad)\s*font\s*[:–=-]?\s*[^\n;,.]+"
    r"|шрифт\s+(?:чертежа|документа|основной\s+надписи|штампа|pdf|файла)\s*[:–=-]?\s*[^\n;,.]+"
    r"|GSPublisherVersion\s*[0-9.]+"
    r")",
    re.IGNORECASE,
)

_DIM_2D_RE = re.compile(
    r"(?<!\d)(\d+(?:[.,]\d+)?)\s*(?:(мм|mm|см|cm|м|m)\s*)?[xх×*]\s*(\d+(?:[.,]\d+)?)"
    r"(?:\s*[xх×*]\s*(\d+(?:[.,]\d+)?))?\s*(мм|mm|см|cm|м|m)(?![а-яёa-z0-9])",
    re.IGNORECASE,
)
_BOTTOM_HEIGHT_RE = re.compile(
    r"(?:"
    r"(?:высота\s+(?:размещения\s+|установки\s+)?(?:низа|нижнего\s+края)(?:\s+конструкции)?)"
    r"|(?:нижний\s+край(?:\s+конструкции)?)"
    r"|(?:отметка\s+низа(?:\s+конструкции)?)"
    r"|(?:низ\s+конструкции)"
    r"|(?:высота\s+(?:установки|размещения)\s+от\s+(?:уровня\s+)?(?:земли|тротуара|отмостки))"
    r"|(?:до\s+нижнего\s+края(?:\s+от\s+(?:уровня\s+)?(?:земли|тротуара|отмостки))?)"
    r"|(?:от\s+(?:уровня\s+)?(?:земли|тротуара|поверхности\s+земли|отмостки)(?:\s+до\s+нижнего\s+края)?)"
    r")\s*(?:от\s+(?:уровня\s+)?(?:земли|тротуара|отмостки)\s*)?"
    r"(?:на\s+отм\.?\s*)?[:–=-]?\s*[+]?\s*(\d+(?:[.,]\d+)?)\s*(мм|mm|см|cm|м|m)(?![а-яёa-z0-9])",
    re.IGNORECASE,
)
_SPACING_RE = re.compile(
    r"\b(?:расстояние\s+между\s+(?:консол\w*|кронштейн\w*|вывеск\w*|конструкц\w*)|шаг(?:\s+размещения)?|интервал(?:\s+между\s+консол\w*)?)"
    r"\s*[:–=-]?\s*(\d+(?:[.,]\d+)?)\s*(мм|mm|см|cm|м|m)(?![а-яёa-z0-9])",
    re.IGNORECASE,
)

_KELVIN_RANGE_RE = re.compile(
    r"(?<!\d)(\d{4,5})\s*[-–—]\s*(\d{4,5})\s*(?:[KК](?![а-яёa-z0-9])|кельвин\w*)",
    re.IGNORECASE,
)
_KELVIN_SINGLE_RE = re.compile(
    r"(?<!\d)(\d{4,5})\s*(?:[KК](?![а-яёa-z0-9])|кельвин\w*)",
    re.IGNORECASE,
)
_LIGHT_EXCEPTION_RE = re.compile(
    r"\b(?:"
    r"медиафасад\w*|видеоэкран\w*|светодиодн\w+\s+экран\w*|электронн\w+\s+(?:экран\w*|табло)"
    r"|бегущ\w+\s+строк\w*|неон\w*|rgb|динамическ\w+|светодинамик\w*|многоцветн\w+"
    r"|цветн\w+\s+(?:подсветк\w*|свечени\w*)|исключени\w*\s+(?:по\s+)?п\.?\s*2\.4"
    r")\b",
    re.IGNORECASE,
)
_LIGHT_ABSENT_RE = re.compile(r"\b(?:отсутствует|без\s+(?:освещения|подсветки)|не\s+освеща\w*)\b", re.IGNORECASE)
_LIGHT_PRESENT_RE = re.compile(
    r"\b(?:внутренн\w+|внешн\w+|контражур\w*|светодиод\w*|led|люминесцент\w*|подсветк\w*|освещен\w+)\b",
    re.IGNORECASE,
)

_SIGN_FONT_SPEC_RE = re.compile(
    r"\b(?:шрифт(?:\s+(?:надписи|текста|букв|цифр|указателя|знака|таблички|аншлага))?|гарнитура)\b"
    r"\s*[:–=-]?\s*[\"«']?([A-Za-zА-ЯЁа-яё0-9][A-Za-zА-ЯЁа-яё0-9\s-]{1,40})[\"»']?",
    re.IGNORECASE,
)
_INTER_WORD_RE = re.compile(r"\bInter\b", re.IGNORECASE)
_VARIANT_CLAUSE_RE = re.compile(r"(?:п\.?|пункт\w*)\s*([2-5])\.2\.[1-9]\b", re.IGNORECASE)
_VARIANT_NUM_RE = re.compile(
    r"\b(?:вариант|тип|раздел)\s*(?:№\s*)?([1-5]|I{1,3}|IV|V)\b",
    re.IGNORECASE,
)

_BG_ROLE_BEFORE_RE = re.compile(
    r"(?:фон\w*|основ\w*|подложк\w*|панел\w*)\s*(?:указателя|знака|таблички|аншлага)?\s*[:–=-]?\s*"
    r"(?:синего\s+цвета\s*|белого\s+цвета\s*)?\(?\s*(RAL\s*\d{4}|NCS(?:\s+S)?\s+\d{4}-(?:N|[YRGB](?:\d{2}[YRGB])?))\s*\)?",
    re.IGNORECASE,
)
_BG_ROLE_AFTER_RE = re.compile(
    r"(RAL\s*\d{4}|NCS(?:\s+S)?\s+\d{4}-(?:N|[YRGB](?:\d{2}[YRGB])?))\s*\(\s*(?:фон\w*|основ\w*|подложк\w*)\s*\)",
    re.IGNORECASE,
)
_FG_ROLE_BEFORE_RE = re.compile(
    r"(?:надпис\w*|текст\w*|букв\w*|цифр\w*|символ\w*|знак\w*|рамк\w*|кант\w*)\s*"
    r"(?:указателя|знака)?\s*[:–=-]?\s*"
    r"(?:белого\s+цвета\s*|синего\s+цвета\s*)?\(?\s*(RAL\s*\d{4}|NCS(?:\s+S)?\s+\d{4}-(?:N|[YRGB](?:\d{2}[YRGB])?))\s*\)?",
    re.IGNORECASE,
)
_FG_ROLE_AFTER_RE = re.compile(
    r"(RAL\s*\d{4}|NCS(?:\s+S)?\s+\d{4}-(?:N|[YRGB](?:\d{2}[YRGB])?))\s*\(\s*(?:надпис\w*|текст\w*|букв\w*|цифр\w*|символ\w*|рамк\w*)\s*\)",
    re.IGNORECASE,
)

_ATTR_LINE_RE = re.compile(
    r"^\s*(?:габарит\w*|размер\w*|высот\w*|нижн\w*\s+кра\w*|отметк\w*|расстояни\w*|шаг\b|интервал\b"
    r"|освещени\w*|подсветк\w*|цветов\w*\s+температур\w*|фон\b|надпис\w*|текст\b|букв\w*|цифр\w*"
    r"|шрифт\b|гарнитур\w*|вариант\b|тип\b|цвет\w*|место\s+расположени\w*|количеств\w*"
    r"|фасад|улица|основание\s+крепления|крепление|ограждение|техническая\s+возможность)\b",
    re.IGNORECASE,
)

_FOOTER_STOP_TOKENS = {
    "примечания:",
    "примечание:",
    "подпись",
    "подп",
    "выполнил",
    "проверил",
    "разработчик",
}


@dataclass(frozen=True, slots=True)
class MeasurementCheck:
    outcome: Outcome
    clause: str
    message: str


@dataclass(frozen=True, slots=True)
class _SignItem:
    page: int | None
    sheet: int | None
    pos: str
    kind_text: str
    qty: int
    lighting_text: str
    dims_text: str
    elevation_text: str
    extra_text: str
    is_existing: bool
    quote: str
    pdf_table_kind: bool = False
    kind_continuation: bool = False
    information_section: bool = False


@dataclass(frozen=True, slots=True)
class _EquipmentItem:
    page: int | None
    sheet: int | None
    label: str
    quote: str


@dataclass(frozen=True, slots=True)
class _AddressSignItem:
    page: int | None
    sheet: int | None
    text: str
    quote: str


def _to_mm(value_str: str, unit: str) -> float:
    val = float(value_str.replace(",", "."))
    u = unit.casefold()
    if u in ("мм", "mm"):
        return val
    if u in ("см", "cm"):
        return val * 10.0
    if u in ("м", "m"):
        return val * 1000.0
    raise ValueError(f"Unsupported length unit: {unit}")


def _to_m(value_str: str, unit: str) -> float:
    return _to_mm(value_str, unit) / 1000.0


def evaluate_measurements(
    *,
    kind: str,
    is_heritage: bool = False,
    territory_category: str | None = None,
    build_year: int | None = None,
    width_mm: float | None = None,
    height_mm: float | None = None,
    bottom_mm: float | None = None,
    spacing_m: float | None = None,
    check_spacing: bool = False,
    kelvin: float | None = None,
    kelvin_max: float | None = None,
    light_exception: bool = False,
) -> list[MeasurementCheck]:
    """Pure evaluator for explicit municipal measurements with units."""
    if kind == "console":
        results: list[MeasurementCheck] = []
        if is_heritage:
            results.append(
                MeasurementCheck(
                    Outcome.FINDING,
                    _CLAUSE_3979_P343,
                    f"Размещение консольных рекламных/информационных конструкций на объектах культурного наследия запрещено ({_CLAUSE_3979_P343}).",
                )
            )
            return results

        if width_mm is None or height_mm is None:
            results.append(
                MeasurementCheck(
                    Outcome.NOT_CHECKED,
                    _CLAUSE_3979_P343,
                    f"Габаритные размеры консольной конструкции с единицами измерения не подтверждены ({_CLAUSE_3979_P343}).",
                )
            )
        else:
            max_dim = max(width_mm, height_mm)
            strict_500 = (territory_category in {"I", "II"}) or (
                build_year is not None and build_year <= 1959
            )
            if strict_500:
                limit = 500.0
                reason_ctx = (
                    (f"по категории {territory_category}, указанной в карточке и не сверенной с реестром"
                     if territory_category in {"I", "II"} else
                     f"по году постройки {build_year}, указанному в паспорте")
                )
                if max_dim > limit:
                    results.append(
                        MeasurementCheck(
                            Outcome.FINDING,
                            _CLAUSE_3979_P343,
                            f"Габариты консольной конструкции ({width_mm:g}×{height_mm:g} мм) превышают допустимые 500×500 мм {reason_ctx} ({_CLAUSE_3979_P343}).",
                        )
                    )
                else:
                    results.append(
                        MeasurementCheck(
                            Outcome.PASSED,
                            _CLAUSE_3979_P343,
                            f"Габариты консольной конструкции ({width_mm:g}×{height_mm:g} мм) не превышают 500×500 мм ({_CLAUSE_3979_P343}).",
                        )
                    )
            else:
                if max_dim > 750.0:
                    results.append(
                        MeasurementCheck(
                            Outcome.FINDING,
                            _CLAUSE_3979_P343,
                            f"Габариты консольной конструкции ({width_mm:g}×{height_mm:g} мм) превышают предельные 750×750 мм ({_CLAUSE_3979_P343}).",
                        )
                    )
                elif max_dim <= 500.0:
                    results.append(
                        MeasurementCheck(
                            Outcome.PASSED,
                            _CLAUSE_3979_P343,
                            f"Габариты консольной конструкции ({width_mm:g}×{height_mm:g} мм) укладываются даже в строгий предел 500×500 мм ({_CLAUSE_3979_P343}).",
                        )
                    )
                elif build_year is None or territory_category not in {"III", "IV"}:
                    results.append(
                        MeasurementCheck(
                            Outcome.NOT_CHECKED,
                            _CLAUSE_3979_P343,
                            f"Габариты консольной конструкции ({width_mm:g}×{height_mm:g} мм) находятся в интервале 500–750 мм, но год постройки или категория территории не подтверждены для выбора предела 500×500 или 750×750 мм ({_CLAUSE_3979_P343}).",
                        )
                    )
                else:
                    results.append(
                        MeasurementCheck(
                            Outcome.PASSED,
                            _CLAUSE_3979_P343,
                            f"Габариты консольной конструкции ({width_mm:g}×{height_mm:g} мм) не превышают 750×750 мм для здания {build_year} г. постройки и категории территории {territory_category} ({_CLAUSE_3979_P343}).",
                        )
                    )

        if bottom_mm is None:
            results.append(
                MeasurementCheck(
                    Outcome.NOT_CHECKED,
                    _CLAUSE_3979_P343,
                    f"Высота нижнего края консольной конструкции от уровня земли с единицами измерения не подтверждена (требуется не менее 2500 мм, {_CLAUSE_3979_P343}).",
                )
            )
        elif bottom_mm < 2500.0:
            results.append(
                MeasurementCheck(
                    Outcome.FINDING,
                    _CLAUSE_3979_P343,
                    f"Высота нижнего края консольной конструкции ({bottom_mm:g} мм) менее минимально допустимых 2500 мм ({_CLAUSE_3979_P343}).",
                )
            )
        else:
            results.append(
                MeasurementCheck(
                    Outcome.PASSED,
                    _CLAUSE_3979_P343,
                    f"Высота нижнего края консольной конструкции ({bottom_mm:g} мм) соответствует требованию не менее 2500 мм ({_CLAUSE_3979_P343}).",
                )
            )

        if spacing_m is not None:
            if spacing_m < 8.0:
                results.append(
                    MeasurementCheck(
                        Outcome.FINDING,
                        _CLAUSE_3979_P343,
                        f"Расстояние между консольными конструкциями ({spacing_m:g} м) менее минимально допустимых 8 м ({_CLAUSE_3979_P343}).",
                    )
                )
            else:
                results.append(
                    MeasurementCheck(
                        Outcome.PASSED,
                        _CLAUSE_3979_P343,
                        f"Расстояние между консольными конструкциями ({spacing_m:g} м) соответствует требованию не менее 8 м ({_CLAUSE_3979_P343}).",
                    )
                )
        elif check_spacing:
            results.append(
                MeasurementCheck(
                    Outcome.NOT_CHECKED,
                    _CLAUSE_3979_P343,
                    f"Расстояние между консольными конструкциями не указано с единицами измерения в текстовом слое (требуется не менее 8 м по схеме, {_CLAUSE_3979_P343}).",
                )
            )
        return results

    if kind == "sign_light":
        if light_exception:
            return [
                MeasurementCheck(
                    Outcome.NOT_CHECKED,
                    _CLAUSE_3979_P24,
                    f"Для подсветки вывески указан тип или режим, требующий сверки цвета света и способа его организации ({_CLAUSE_3979_P24}).",
                )
            ]
        if kelvin is None:
            return [
                MeasurementCheck(
                    Outcome.NOT_CHECKED,
                    _CLAUSE_3979_P24,
                    f"Цветовая температура освещения вывески в кельвинах (К) не указана; цветовое соответствие фасаду не подтверждено (2900–4000 К — один из допустимых вариантов) ({_CLAUSE_3979_P24}).",
                )
            ]
        lo, hi = sorted((kelvin, kelvin if kelvin_max is None else kelvin_max))
        if 2900.0 <= lo and hi <= 4000.0:
            val_label = f"{kelvin:g} К" if kelvin_max is None else f"{lo:g}–{hi:g} К"
            return [
                MeasurementCheck(
                    Outcome.PASSED,
                    _CLAUSE_3979_P24,
                    f"Цветовая температура освещения вывески ({val_label}) находится в допустимом диапазоне 2900–4000 К ({_CLAUSE_3979_P24}).",
                )
            ]
        val_label = f"{kelvin:g} К" if kelvin_max is None else f"{lo:g}–{hi:g} К"
        return [
            MeasurementCheck(
                Outcome.NOT_CHECKED,
                _CLAUSE_3979_P24,
                f"Цветовая температура {val_label} вне диапазона допустимого тёплого/белого света; соответствие цвета света фасаду не подтверждено ({_CLAUSE_3979_P24}).",
            )
        ]

    raise ValueError(f"Unsupported measurement kind: {kind}")


def _norm_token(token: str) -> str:
    return token.strip().strip(".,:;()[]«»\"'").casefold()


def _xc(w: Word) -> float:
    return (w.x0 + w.x1) * 0.5


def _yc(w: Word) -> float:
    return (w.y0 + w.y1) * 0.5


def _height(w: Word) -> float:
    return max(1.0, w.y1 - w.y0)


def _join_words(words: list[Word]) -> str:
    if not words:
        return ""
    ordered = sorted(words, key=lambda w: (_yc(w), w.x0))
    lines: list[list[Word]] = []
    for w in ordered:
        if not lines:
            lines.append([w])
            continue
        prev = lines[-1]
        prev_y = sum(_yc(p) for p in prev) / len(prev)
        tol = max(3.5, min(_height(w), _height(prev[-1])) * 0.45)
        if abs(_yc(w) - prev_y) <= tol:
            prev.append(w)
        else:
            lines.append([w])
    return " ".join(
        " ".join(w.text for w in sorted(line, key=lambda item: item.x0))
        for line in lines
    )


def _words_to_lines(words: tuple[Word, ...]) -> list[str]:
    if not words:
        return []
    ordered = sorted(words, key=lambda w: (_yc(w), w.x0))
    lines: list[list[Word]] = []
    for w in ordered:
        if not lines:
            lines.append([w])
            continue
        prev = lines[-1]
        prev_y = sum(_yc(p) for p in prev) / len(prev)
        tol = max(3.5, min(_height(w), _height(prev[-1])) * 0.45)
        if abs(_yc(w) - prev_y) <= tol:
            prev.append(w)
        else:
            lines.append([w])
    return [" ".join(w.text for w in sorted(line, key=lambda item: item.x0)) for line in lines]


def _page_lines(page: PageFacts) -> list[str]:
    if page.text is None:
        return []
    if page.text.text:
        return [line.strip() for line in page.text.text.splitlines() if line.strip()]
    if page.text.words:
        word_lines = _words_to_lines(page.text.words)
        return [line.strip() for line in word_lines if line.strip()]
    return []


def _is_scheme_drawing_page(page: PageFacts) -> bool:
    if page.text is None:
        return False
    blob = page.text.text or ""
    if not blob and page.text.words:
        blob = " ".join(w.text for w in page.text.words)
    return bool(
        re.search(
            r"(?:схема\s+(?:существующего|перспективного)\s+размещения|"
            r"примечания:\s*данный\s+лист\s+смотреть\s+совместно)",
            blob,
            re.IGNORECASE,
        )
    )


def _extract_build_year(pages: list[PageFacts]) -> int | None:
    years: set[int] = set()
    for page in pages:
        if page.text is None:
            continue
        candidates: list[str] = []
        if page.text.text:
            candidates.append(page.text.text)
        if page.text.words:
            candidates.append("\n".join(_words_to_lines(page.text.words)))
        for blob in candidates:
            for m in _BUILD_YEAR_RE.finditer(blob):
                years.add(int(m.group(1)))
    return next(iter(years)) if len(years) == 1 else None


def _is_sign_table_page(words: tuple[Word, ...]) -> bool:
    norms = [_norm_token(w.text) for w in words]
    has_kind = "вид" in norms and "конструкции" in norms
    has_pos = "поз" in norms or "п/п" in norms
    has_dims = "габаритные" in norms or "размеры" in norms
    return has_kind and (has_pos or has_dims)


def _extract_sign_rows_from_words(page: PageFacts) -> list[_SignItem]:
    if page.text is None or not page.text.words:
        return []
    words = page.text.words
    if not _is_sign_table_page(words):
        return []

    # Locate header "Вид" + "конструкции" anchor.
    kind_anchor: tuple[Word, Word] | None = None
    for i, w1 in enumerate(words):
        if _norm_token(w1.text) != "вид":
            continue
        for j, w2 in enumerate(words):
            if i == j or _norm_token(w2.text) != "конструкции":
                continue
            if abs(_yc(w1) - _yc(w2)) <= 12.0 and 0 < w2.x0 - w1.x1 <= 30.0:
                kind_anchor = (w1, w2)
                break
        if kind_anchor is not None:
            break

    if kind_anchor is None:
        return []

    hdr_y = (_yc(kind_anchor[0]) + _yc(kind_anchor[1])) * 0.5
    header_words = [w for w in words if abs(_yc(w) - hdr_y) <= 20.0]
    hdr_bottom = max(w.y1 for w in header_words)

    def _col_span(tokens: set[str]) -> tuple[float, float, float] | None:
        matched = [w for w in header_words if _norm_token(w.text) in tokens]
        if not matched:
            return None
        x0 = min(w.x0 for w in matched)
        x1 = max(w.x1 for w in matched)
        cx = sum(_xc(w) for w in matched) / len(matched)
        return (x0, x1, cx)

    pos_span = _col_span({"поз", "№"}) or (
        kind_anchor[0].x0 - 90.0,
        kind_anchor[0].x0 - 70.0,
        kind_anchor[0].x0 - 80.0,
    )
    kind_span = (
        kind_anchor[0].x0,
        kind_anchor[1].x1,
        (_xc(kind_anchor[0]) + _xc(kind_anchor[1])) * 0.5,
    )
    qty_span = _col_span({"количество", "(шт.)"})
    light_span = _col_span({"освещение"})
    loc_span = _col_span({"место", "расположения"})
    dims_span = _col_span({"габаритные", "размеры"})
    elev_span = _col_span({"отметка"})

    # Keep only active columns ordered left-to-right.
    cols: list[tuple[str, float, float, float]] = [
        ("pos", pos_span[0], pos_span[1], pos_span[2]),
        ("kind", kind_span[0], kind_span[1], kind_span[2]),
    ]
    for name, span in (
        ("qty", qty_span),
        ("lighting", light_span),
        ("loc", loc_span),
        ("dims", dims_span),
        ("elev", elev_span),
    ):
        if span is not None and span[2] > kind_span[2]:
            cols.append((name, span[0], span[1], span[2]))
    cols.sort(key=lambda item: item[3])

    right_bound = cols[-1][2] + 60.0
    left_bound = max(0.0, cols[0][1] - 30.0)

    # Compute column x-intervals using header edge gaps.
    bounds: dict[str, tuple[float, float]] = {}
    for idx, (name, x0, x1, _cx) in enumerate(cols):
        if idx == 0:
            lo = left_bound
        else:
            prev_name, _px0, px1, _pcx = cols[idx - 1]
            if prev_name == "pos":
                lo = min(x0 - 4.0, px1 + 8.0) if x0 > px1 + 12.0 else (px1 + x0) * 0.5
            elif prev_name == "kind" and x0 > px1 + 10.0:
                lo = x0 - 4.0
            else:
                lo = (px1 + x0) * 0.5

        if idx == len(cols) - 1:
            hi = right_bound
        else:
            _next_name, nx0, _nx1, _ncx = cols[idx + 1]
            if name == "pos":
                hi = min(nx0 - 4.0, x1 + 8.0) if nx0 > x1 + 12.0 else (x1 + nx0) * 0.5
            elif name == "kind" and nx0 > x1 + 10.0:
                hi = nx0 - 4.0
            else:
                hi = (x1 + nx0) * 0.5
        bounds[name] = (lo, hi)

    # Identify page-level existing/prospective default from title above main header.
    top_title = _join_words([w for w in words if w.y1 < hdr_y - 10.0 and left_bound <= _xc(w) <= right_bound])
    default_existing = bool(re.search(r"существующ", top_title, re.IGNORECASE))

    # Filter table body words below header and above footer/stamp.
    body_words = [
        w
        for w in words
        if w.y0 > hdr_bottom + 2.0 and left_bound <= _xc(w) <= right_bound
    ]
    footer_ys = [w.y0 for w in body_words if _norm_token(w.text) in _FOOTER_STOP_TOKENS]
    if footer_ys:
        stop_y = min(footer_ys) - 2.0
        body_words = [w for w in body_words if w.y1 <= stop_y]

    if not body_words:
        return []

    # Detect sub-table title lines and group non-cell title lines by y-proximity across the full panel width.
    subtable_banners: list[tuple[float, str, bool]] = []
    line_groups: list[list[Word]] = []
    for w in sorted(body_words, key=lambda item: (_yc(item), item.x0)):
        if not line_groups:
            line_groups.append([w])
            continue
        prev = line_groups[-1]
        prev_y = sum(_yc(p) for p in prev) / len(prev)
        if abs(_yc(w) - prev_y) <= 5.0:
            prev.append(w)
        else:
            line_groups.append([w])

    banner_ys: list[float] = []
    for grp in line_groups:
        txt = " ".join(w.text for w in sorted(grp, key=lambda item: item.x0))
        if re.search(r"^\s*ведомость\b", txt, re.IGNORECASE):
            ym = sum(_yc(w) for w in grp) / len(grp)
            banner_ys.append(ym)
            is_ex = bool(re.search(r"существующ", txt, re.IGNORECASE))
            is_pr = bool(re.search(r"перспективн", txt, re.IGNORECASE))
            subtable_banners.append((ym, txt, is_ex if (is_ex or is_pr) else default_existing))

    # Exclude banner words from data cells.
    data_words = [
        w for w in body_words if not any(abs(_yc(w) - by) <= 7.0 for by in banner_ys)
    ]

    # Collect row anchors from "pos" column.
    pos_lo, pos_hi = bounds["pos"]
    pos_words = [w for w in data_words if pos_lo <= _xc(w) <= pos_hi]
    pos_groups: list[list[Word]] = []
    for w in sorted(pos_words, key=lambda item: (_yc(item), item.x0)):
        if not pos_groups:
            pos_groups.append([w])
            continue
        prev = pos_groups[-1]
        prev_y = sum(_yc(p) for p in prev) / len(prev)
        if abs(_yc(w) - prev_y) <= 6.0:
            prev.append(w)
        else:
            pos_groups.append([w])

    row_anchors: list[tuple[float, str]] = []
    for grp in pos_groups:
        pos_str = " ".join(w.text for w in sorted(grp, key=lambda item: item.x0)).strip()
        if _POS_PREFIX_RE.match(pos_str) or _NUM_ROW_ID_RE.match(pos_str):
            row_anchors.append((sum(_yc(w) for w in grp) / len(grp), pos_str))

    if not row_anchors:
        return []

    # Determine section index and existing flag for each row anchor.
    sorted_banners = sorted(subtable_banners, key=lambda b: b[0])

    def _section_info(y: float) -> tuple[int, bool]:
        sec_idx = 0
        sec_existing = default_existing
        for idx, (by, _btxt, is_ex) in enumerate(sorted_banners, start=1):
            if y > by:
                sec_idx = idx
                sec_existing = is_ex
        return sec_idx, sec_existing

    # Assign each data word to nearest row anchor within the same sub-table section.
    row_cells: dict[int, dict[str, list[Word]]] = {
        i: {col[0]: [] for col in cols} for i in range(len(row_anchors))
    }
    anchor_sections = [_section_info(ry) for ry, _ in row_anchors]
    for w in data_words:
        wy = _yc(w)
        w_sec, _ = _section_info(wy)
        candidates = [
            (abs(wy - ry), idx)
            for idx, (ry, _) in enumerate(row_anchors)
            if anchor_sections[idx][0] == w_sec and abs(wy - ry) <= 18.0
        ]
        if not candidates:
            continue
        _, best_idx = min(candidates, key=lambda item: item[0])
        wx = _xc(w)
        for col, (lo, hi) in bounds.items():
            if lo <= wx < hi:
                row_cells[best_idx][col].append(w)
                break

    items: list[_SignItem] = []
    last_kind_by_sec_prefix: dict[tuple[int, str], str] = {}
    for idx, (_ry, pos_str) in enumerate(row_anchors):
        sec_idx, is_existing = anchor_sections[idx]
        pm = _POS_PREFIX_RE.match(pos_str)
        prefix = pm.group(1).upper() if pm else ""

        cells = row_cells[idx]
        kind_text = _join_words(cells.get("kind", [])).strip()
        kind_continuation = not kind_text and (sec_idx, prefix) in last_kind_by_sec_prefix
        if kind_continuation:
            kind_text = last_kind_by_sec_prefix[(sec_idx, prefix)]
        elif kind_text:
            last_kind_by_sec_prefix[(sec_idx, prefix)] = kind_text

        qty_str = _join_words(cells.get("qty", [])).strip()
        qty = int(qty_str) if qty_str.isdigit() else 1
        lighting_text = _join_words(cells.get("lighting", [])).strip()
        loc_text = _join_words(cells.get("loc", [])).strip()
        dims_text = _join_words(cells.get("dims", [])).strip()
        elev_text = _join_words(cells.get("elev", [])).strip()

        quote_parts = [p for p in (pos_str, kind_text, lighting_text, dims_text, elev_text) if p]
        quote = " | ".join(quote_parts)[:200]
        items.append(
            _SignItem(
                page=page.geometry.number,
                sheet=page.sheet,
                pos=pos_str,
                kind_text=kind_text,
                qty=qty,
                lighting_text=lighting_text,
                dims_text=dims_text,
                elevation_text=elev_text,
                extra_text=loc_text,
                is_existing=is_existing,
                quote=quote,
                pdf_table_kind=page.text.source == 'pdf_text',
                kind_continuation=kind_continuation,
                information_section=bool(sec_idx and re.fullmatch(
                    r'ведомость\s+перспективных\s+информационных\s+конструкций',
                    sorted_banners[sec_idx - 1][1], re.I,
                )),
            )
        )
    return items


def _extract_equipment_from_finish_words(page: PageFacts) -> list[_EquipmentItem]:
    if page.text is None or not page.text.words:
        return []
    words = page.text.words
    norms = {_norm_token(w.text) for w in words}
    if not ({"наименование", "элемента"} <= norms and ("материал" in norms or "цвета" in norms)):
        return []

    items: list[_EquipmentItem] = []
    # Cluster into horizontal lines and inspect each row for explicit equipment names.
    for line in _words_to_lines(words):
        if _TOC_LINE_RE.match(line) or _TOC_BANNER_RE.search(line):
            continue
        if re.match(r"^\s*иные\s+элементы,\s*устройства,\s*оборудование\s*$", line, re.IGNORECASE):
            continue
        if _EQUIPMENT_RE.search(line):
            items.append(
                _EquipmentItem(
                    page=page.geometry.number,
                    sheet=page.sheet,
                    label=line.strip(),
                    quote=line.strip()[:200],
                )
            )
    return items


def _clean_font_metadata(text: str) -> str:
    return _EMBEDDED_FONT_PHRASE_RE.sub(" ", text)


def _extract_plain_blocks(page: PageFacts) -> list[str]:
    """Group non-TOC, non-metadata lines into same-element blocks."""
    raw_lines = _page_lines(page)
    if not raw_lines:
        return []

    blocks: list[str] = []
    current: list[str] = []
    in_toc = False

    for line in raw_lines:
        if _TOC_BANNER_RE.search(line):
            in_toc = True
            if current:
                blocks.append("\n".join(current))
                current = []
            continue
        if in_toc:
            if _TOC_LINE_RE.match(line) or re.match(r"^\s*№\s*листа\b", line, re.IGNORECASE):
                continue
            if re.search(r"пояснительная\s+записка", line, re.IGNORECASE):
                in_toc = False
            else:
                # Stay in TOC only for numbered sheet titles; non-numbered real content ends TOC.
                if re.match(r"^\s*\d{1,2}\s+\S+", line):
                    continue
                in_toc = False

        if _TOC_LINE_RE.match(line) or _STAMP_OR_META_LINE_RE.match(line):
            if current:
                blocks.append("\n".join(current))
                current = []
            continue

        if re.search(
            r"(?:конструкций\s+и\s+инженерного\s+оборудования|"
            r"схема\s+(?:существующего|перспективного)\s+размещения|"
            r"примечания:\s*данный\s+лист\s+смотреть)",
            line,
            re.IGNORECASE,
        ):
            if current:
                blocks.append("\n".join(current))
                current = []
            continue

        # Skip pure architectural finish lines unless they describe equipment.
        if re.match(
            r"^\s*(?:\d+(?:\.\d+)?\s+)?(?:кровля|ограждение\s+кровли|карнизы|слуховые\s+окна|стены|"
            r"трубы\s+водостоков|подоконные\s+сливы|пилястры|оконные\s+проемы|дверные\s+проемы|цоколь|пандус|фризы)\b",
            line,
            re.IGNORECASE,
        ):
            if current:
                blocks.append("\n".join(current))
                current = []
            continue

        starts_element = bool(
            _POS_PREFIX_RE.match(line.split(":")[0].split()[0]) if line.split() else False
        )
        if not starts_element:
            starts_element = bool(
                re.match(
                    r"^\s*(?:РК\s*[-№]?\s*\d+|ИК\s*[-№]?\s*\d+|адресн\w+\s+\w+|указатель\b|аншлаг\b|"
                    r"кронштейн\b|вывеск\w*\b|настенн\w+\s+панно\b|табличк\w*\b|информационн\w+\s+стенд\b|"
                    r"вентканал\w*\b|кондиционер\w*\b|сплит-систем\w*\b|оборудован\w*\b|банкомат\w*\b|антенн\w*\b"
                    r"|наружн\w+\s+(?:блок\w*|кондиционер\w*)|вентиляционн\w+\s+(?:блок\w*|оборудован\w*))",
                    line,
                    re.IGNORECASE,
                )
            )
        if starts_element:
            if current:
                blocks.append("\n".join(current))
            current = [line]
        elif current and _ATTR_LINE_RE.match(line):
            current.append(line)
        else:
            if current:
                blocks.append("\n".join(current))
                current = []
            blocks.append(line)

    if current:
        blocks.append("\n".join(current))
    return blocks


def _extract_sign_measurements(text: str) -> tuple[
    float | None, float | None, float | None, float | None, float | None, float | None, bool
]:
    """Parse explicit measurements with units from a single sign element's text."""
    width_mm: float | None = None
    height_mm: float | None = None
    dims_match = _DIM_2D_RE.search(text)
    if dims_match:
        unit1 = dims_match.group(2) or dims_match.group(5)
        unit2 = dims_match.group(5)
        w = _to_mm(dims_match.group(1), unit1)
        h = _to_mm(dims_match.group(3), unit2)
        if dims_match.group(4):
            d = _to_mm(dims_match.group(4), unit2)
            # Keep the two largest dimensions for 3D box (W x H x depth).
            top2 = sorted((w, h, d), reverse=True)[:2]
            width_mm, height_mm = top2[0], top2[1]
        else:
            width_mm, height_mm = w, h

    bottom_mm: float | None = None
    bot_match = _BOTTOM_HEIGHT_RE.search(text)
    if bot_match:
        bottom_mm = _to_mm(bot_match.group(1), bot_match.group(2))

    spacing_m: float | None = None
    sp_match = _SPACING_RE.search(text)
    if sp_match:
        spacing_m = _to_m(sp_match.group(1), sp_match.group(2))

    light_exception = bool(_LIGHT_EXCEPTION_RE.search(text))
    kelvin: float | None = None
    kelvin_max: float | None = None
    kr = _KELVIN_RANGE_RE.search(text)
    if kr:
        kelvin = float(kr.group(1))
        kelvin_max = float(kr.group(2))
    else:
        ks = _KELVIN_SINGLE_RE.search(text)
        if ks:
            kelvin = float(ks.group(1))

    return width_mm, height_mm, bottom_mm, spacing_m, kelvin, kelvin_max, light_exception


def _check_advertising(
    pages: list[PageFacts], card: ObjectCard, build_year: int | None
) -> list[RuleResult]:
    sign_items: list[_SignItem] = []
    address_items_as_blocks: list[_AddressSignItem] = []

    for page in pages:
        table_rows = _extract_sign_rows_from_words(page)
        if table_rows:
            sign_items.extend(table_rows)
            continue
        if _is_scheme_drawing_page(page):
            continue
        # Fallback for constructed PageFacts or non-tabular explicit text.
        page_text_full = page.text.text if page.text else ""
        page_is_existing = bool(
            re.search(r"ведомость\s+существующ", page_text_full, re.IGNORECASE)
        )
        for blk in _extract_plain_blocks(page):
            if _ADDRESS_SIGN_RE.search(blk):
                address_items_as_blocks.append(
                    _AddressSignItem(page.geometry.number, page.sheet, blk, blk[:200])
                )
                continue
            if _SIGN_ELEMENT_RE.search(blk):
                pos_m = re.match(r"^\s*((?:РК|ИК)\s*[-№]?\s*\d+)", blk, re.IGNORECASE)
                pos = pos_m.group(1).strip() if pos_m else "Вывеска"
                sign_items.append(
                    _SignItem(
                        page=page.geometry.number,
                        sheet=page.sheet,
                        pos=pos,
                        kind_text=blk,
                        qty=1,
                        lighting_text=blk,
                        dims_text=blk,
                        elevation_text=blk,
                        extra_text=blk,
                        is_existing=page_is_existing,
                        quote=blk.replace("\n", " ")[:200],
                    )
                )

    # Filter out address signs from advertising sign checks unless they are consoles.
    adv_items = [
        item
        for item in sign_items
        if not _ADDRESS_SIGN_RE.search(item.kind_text)
    ]

    if not adv_items:
        ref_page = next((p for p in pages if p.sheet == 17), None)
        ev = Evidence(
            page=ref_page.geometry.number if ref_page else None,
            sheet=17 if ref_page else None,
        )
        if address_items_as_blocks:
            return [
                RuleResult(
                    "advertising",
                    Outcome.NOT_CHECKED,
                    f"В текстовом слое не выявлены рекламные/информационные конструкции для проверки по {_CLAUSE_3979_P343} и п. 2.4.",
                    ev,
                )
            ]
        return [
            RuleResult(
                "advertising",
                Outcome.NOT_CHECKED,
                f"Ведомость или явные характеристики рекламных и информационных конструкций с единицами измерения не обнаружены; проверка по {_CLAUSE_3979_P343} и п. 2.4 не выполнена.",
                ev,
            )
        ]

    prospective_items = [item for item in adv_items if not item.is_existing and item.sheet == 17]
    if not prospective_items:
        first = adv_items[0]
        return [
            RuleResult(
                "advertising",
                Outcome.NOT_CHECKED,
                f"Обнаружена только ведомость существующих конструкций; ведомость перспективных конструкций отсутствует, проверка проектных решений по {_CLAUSE_3979_P343} и п. 2.4 не выполнена.",
                Evidence(first.page, first.sheet, first.quote),
            )
        ]

    consoles = [item for item in prospective_items if _CONSOLE_RE.search(item.kind_text)]
    total_console_qty = sum(item.qty for item in consoles)

    results: list[RuleResult] = []
    for item in prospective_items:
        ev = Evidence(item.page, item.sheet, item.quote)
        if (item.pdf_table_kind and not item.kind_continuation
                and _URBAN_WAYFINDING_RE.fullmatch(item.kind_text)):
            results.append(RuleResult('advertising', Outcome.NOT_APPLICABLE,
                f'{item.pos}: указатель городской ориентации не относится к сфере № 3979 ({_CLAUSE_3979_P14}).', ev))
            continue
        combined = " ".join(
            p for p in (item.kind_text, item.lighting_text, item.dims_text, item.elevation_text, item.extra_text) if p
        )
        width_mm, height_mm, bottom_mm, spacing_m, kelvin, kelvin_max, light_exc = (
            _extract_sign_measurements(combined)
        )

        # 1. Check p. 3.4.3 for console constructions.
        if _CONSOLE_RE.search(item.kind_text):
            checks = evaluate_measurements(
                kind="console",
                is_heritage=card.is_heritage,
                territory_category=card.territory_category,
                build_year=build_year,
                width_mm=width_mm,
                height_mm=height_mm,
                bottom_mm=bottom_mm,
                spacing_m=spacing_m,
                check_spacing=(total_console_qty >= 2),
            )
            for chk in checks:
                results.append(
                    RuleResult(
                        "advertising",
                        chk.outcome,
                        f"{item.pos}: {chk.message}",
                        ev,
                    )
                )

        # 2. Check for sign lighting.
        light_txt = item.lighting_text or item.kind_text
        has_absent = bool(_LIGHT_ABSENT_RE.search(light_txt)) and kelvin is None and not light_exc
        has_lighting = bool(_LIGHT_PRESENT_RE.search(light_txt)) or kelvin is not None or light_exc
        if not has_absent and re.search(r'\b(?:светодинамическ\w*|мерцающ\w*)\s+подсветк\w*\b', light_txt, re.I) \
                and not re.search(r'\b(?:не|без)\b', light_txt, re.I):
            results.append(RuleResult('advertising', Outcome.FINDING,
                f'{item.pos}: указана светодинамическая или мерцающая подсветка ({_CLAUSE_3979_P24}).', ev))

        if has_lighting and not has_absent:
            lchecks = evaluate_measurements(
                kind="sign_light",
                kelvin=kelvin,
                kelvin_max=kelvin_max,
                light_exception=light_exc,
            )
            for chk in lchecks:
                results.append(
                    RuleResult(
                        "advertising",
                        chk.outcome,
                        f"{item.pos}: {chk.message}",
                        ev,
                    )
                )
        elif has_absent:
            if (item.pdf_table_kind and (not item.kind_continuation or item.information_section)
                    and re.fullmatch(r'ИК\s*[-№#]?\s*\d+', item.pos, re.I)
                    and _TABLE_PLAQUE_RE.fullmatch(item.kind_text)
                    and _LIGHT_ABSENT_RE.fullmatch(item.lighting_text)):
                results.append(RuleResult('advertising', Outcome.NOT_APPLICABLE,
                    f'{item.pos}: для таблички по пп. 3.3.1 подсветка не обязательна ({_CLAUSE_3979_P24}). '
                    'Вывод касается только обязательности подсветки.', ev))
            else:
                results.append(RuleResult('advertising', Outcome.NOT_CHECKED,
                    f'{item.pos}: указано отсутствие освещения; требуется уточнить применимость требования о подсветке ({_CLAUSE_3979_P24}).', ev))

    if not results:
        first = prospective_items[0]
        results.append(
            RuleResult(
                "advertising",
                Outcome.NOT_CHECKED,
                f"Консольные конструкции и явные параметры освещения (в К) среди рекламных конструкций не подтверждены ({_CLAUSE_3979_P343}, п. 2.4).",
                Evidence(first.page, first.sheet, first.quote),
            )
        )
    return results


def _normalize_ral(raw: str) -> str:
    m = _RAL_RE.search(raw)
    if m:
        return f"RAL {m.group(1)}"
    return re.sub(r"\s+", " ", raw.strip().upper())


def _extract_variant_section(text: str) -> tuple[str | None, bool]:
    """Return (section_num '2'..'5' or None, is_ambiguous)."""
    sections: set[str] = set()
    for m in _VARIANT_CLAUSE_RE.finditer(text):
        sections.add(m.group(1))
    roman_map = {"I": "2", "1": "2", "II": "3", "2": "3", "III": "4", "3": "4", "IV": "5", "4": "5"}
    for m in _VARIANT_NUM_RE.finditer(text):
        key = m.group(1).upper()
        if key in roman_map:
            sections.add(roman_map[key])
    if len(sections) == 1:
        return next(iter(sections)), False
    if len(sections) > 1:
        return None, True
    return None, False


def _check_address_signs(pages: list[PageFacts]) -> list[RuleResult]:
    addr_items: list[_AddressSignItem] = []

    for page in pages:
        table_rows = _extract_sign_rows_from_words(page)
        if table_rows:
            for row in table_rows:
                if row.is_existing or page.sheet != 17:
                    continue
                if _ADDRESS_SIGN_RE.search(row.kind_text):
                    joined = " ".join(
                        p
                        for p in (row.pos, row.kind_text, row.lighting_text, row.dims_text, row.elevation_text)
                        if p
                    )
                    addr_items.append(
                        _AddressSignItem(page.geometry.number, page.sheet, joined, row.quote)
                    )
            continue

        if page.sheet != 17 or _is_scheme_drawing_page(page):
            continue
        page_text_full = page.text.text if page.text else ""
        if re.search(r"ведомость\s+существующ", page_text_full, re.IGNORECASE):
            continue
        for blk in _extract_plain_blocks(page):
            if _ADDRESS_SIGN_RE.search(blk):
                addr_items.append(
                    _AddressSignItem(
                        page.geometry.number,
                        page.sheet,
                        blk,
                        blk.replace("\n", " ")[:200],
                    )
                )

    if not addr_items:
        ref_page = next((p for p in pages if p.sheet == 17), None)
        ev = Evidence(
            page=ref_page.geometry.number if ref_page else None,
            sheet=17 if ref_page else None,
        )
        return [
            RuleResult(
                "address_signs",
                Outcome.NOT_CHECKED,
                f"Перспективные адресные указатели (наименования улиц и номера домов) в текстовом слое не выявлены; проверка по {_CLAUSE_3545_BASE} (пп. 2.2.3/3.2.3/4.2.3/5.2.3, пп. 2.2.4/3.2.4/4.2.4/5.2.4) не выполнена.",
                ev,
            )
        ]

    results: list[RuleResult] = []
    for item in addr_items:
        ev = Evidence(item.page, item.sheet, item.quote)
        if re.search(r"\b(?:существующ\w*|демонтаж|демонтиру\w*)\b", item.text, re.I):
            results.append(RuleResult("address_signs", Outcome.NOT_CHECKED,
                                      "Сохранение либо демонтаж указателя требует подтверждения.", ev))
            continue
        cleaned = _clean_font_metadata(item.text)
        section, variant_ambiguous = _extract_variant_section(cleaned)
        color_clause = (
            f"п. {section}.2.3" if section else "пп. 2.2.3/3.2.3/4.2.3/5.2.3"
        )
        font_clause = (
            f"п. {section}.2.4" if section else "пп. 2.2.4/3.2.4/4.2.4/5.2.4"
        )

        # Role-bound colors on this same address sign element.
        bg_colors: list[str] = []
        fg_colors: list[str] = []
        for pat in (_BG_ROLE_BEFORE_RE, _BG_ROLE_AFTER_RE):
            for m in pat.finditer(cleaned):
                bg_colors.append(_normalize_ral(m.group(1)))
        for pat in (_FG_ROLE_BEFORE_RE, _FG_ROLE_AFTER_RE):
            for m in pat.finditer(cleaned):
                fg_colors.append(_normalize_ral(m.group(1)))

        all_ral = [f"RAL {m.group(1)}" for m in _RAL_RE.finditer(cleaned)]
        all_ncs = [m.group(0).strip() for m in _NCS_RE.finditer(cleaned)]

        # Sign-specific font check (after stripping PDF/drawing font metadata).
        font_specs = [m.group(1).strip() for m in _SIGN_FONT_SPEC_RE.finditer(cleaned)]
        has_inter = any(_INTER_WORD_RE.search(fs) for fs in font_specs)
        wrong_fonts = [
            fs
            for fs in font_specs
            if not _INTER_WORD_RE.search(fs)
            and not re.match(r"^(?:RAL|NCS)\b", fs, re.IGNORECASE)
        ]

        findings: list[RuleResult] = []
        not_checked: list[RuleResult] = []

        # Evaluate colors per role.
        street = bool(re.search(r'поле\s+улицы|поле\s+наименования\s+улицы', cleaned, re.I))
        house = bool(re.search(r'поле\s+номера\s+дома|домовой\s+знак', cleaned, re.I))
        expected_bg, expected_fg = ('RAL 9003', 'RAL 5002') if street else ('RAL 5002', 'RAL 9003')
        role_confirmed = street != house
        wrong_bg = [c for c in bg_colors if c != expected_bg] if role_confirmed else []
        wrong_fg = [c for c in fg_colors if c != expected_fg] if role_confirmed else []
        unmapped_bad = [c for c in all_ral if c not in {"RAL 5002", "RAL 9003"}] + all_ncs

        if wrong_bg or wrong_fg or unmapped_bad:
            details: list[str] = []
            if wrong_bg:
                details.append(f"для фона указано {', '.join(wrong_bg)} вместо {expected_bg}")
            if wrong_fg:
                details.append(f"для надписи/элементов указано {', '.join(wrong_fg)} вместо {expected_fg}")
            if unmapped_bad and not (wrong_bg or wrong_fg):
                details.append(f"указан несоответствующий код цвета {', '.join(unmapped_bad)}")
            findings.append(
                RuleResult(
                    "address_signs",
                    Outcome.FINDING,
                    f"Нарушение цветового решения адресного указателя ({'; '.join(details)}; требуется RAL 5002 и RAL 9003 с учётом поля по {color_clause} {_CLAUSE_3545_BASE}).",
                    ev,
                )
            )
            colors_ok = False
        elif role_confirmed and bg_colors and fg_colors:
            colors_ok = True
        else:
            colors_ok = False
            if all_ral:
                not_checked.append(
                    RuleResult(
                        "address_signs",
                        Outcome.NOT_CHECKED,
                        f"Указаны цвета {', '.join(all_ral)}, но не подтверждено распределение ролей поля улицы и поля номера дома по {color_clause} {_CLAUSE_3545_BASE}.",
                        ev,
                    )
                )
            else:
                not_checked.append(
                    RuleResult(
                        "address_signs",
                        Outcome.NOT_CHECKED,
                        f"Цветовое решение адресного указателя (фон и надпись соответствующего поля) в спецификации элемента не указано ({color_clause} {_CLAUSE_3545_BASE}).",
                        ev,
                    )
                )

        # Evaluate sign font.
        if wrong_fonts:
            findings.append(
                RuleResult(
                    "address_signs",
                    Outcome.FINDING,
                    f"Нарушение гарнитуры шрифта адресного указателя: указано «{wrong_fonts[0]}» вместо обязательного шрифта Inter ({font_clause} {_CLAUSE_3545_BASE}).",
                    ev,
                )
            )
            font_ok = False
        elif has_inter:
            font_ok = True
        else:
            font_ok = False
            not_checked.append(
                RuleResult(
                    "address_signs",
                    Outcome.NOT_CHECKED,
                    f"Шрифт адресного указателя (Inter) в спецификации элемента не подтверждён; шрифты PDF/чертежа не засчитываются ({font_clause} {_CLAUSE_3545_BASE}).",
                    ev,
                )
            )

        if findings:
            results.extend(findings)
            results.extend(not_checked)
            continue

        if colors_ok and font_ok:
            if variant_ambiguous or section is None:
                reason = (
                    "указано несколько конфликтующих вариантов исполнения"
                    if variant_ambiguous
                    else "не указан контекст варианта исполнения (разделы 2–5)"
                )
                results.append(
                    RuleResult(
                        "address_signs",
                        Outcome.NOT_CHECKED,
                        f"Цвет (фон и надпись соответствующего поля) и шрифт Inter указаны верно, однако {reason}, поэтому применимая редакционная норма ({color_clause}, {font_clause} {_CLAUSE_3545_BASE}) и габариты варианта не подтверждены.",
                        ev,
                    )
                )
            else:
                results.append(
                    RuleResult(
                        "address_signs",
                        Outcome.PASSED,
                        f"Адресный указатель соответствует требованиям по цвету (фон и надпись соответствующего поля, {color_clause}) и шрифту (Inter, {font_clause}) {_CLAUSE_3545_BASE}.",
                        ev,
                    )
                )
        else:
            results.extend(not_checked)

    return results


_EQUIPMENT_SCHEME_LABEL = re.compile(
    r'^\s*(?:(?:перспективн\w*|предлагаем\w*)\s+размещени\w*\b|'
    r'\(?\s*(?:корзин\w*|экран\w*|ограждени\w*)\s+для\b)', re.I,
)


def _check_equipment(pages: list[PageFacts]) -> list[RuleResult]:
    prospective = [p for p in pages if p.sheet in {11, 12, 13, 16, 17} and p.kind == EXPECTED[p.sheet]]
    results = []
    for page in prospective:
        if sum(p.sheet == page.sheet for p in pages) != 1:
            continue
        items = _extract_equipment_from_finish_words(page) if page.sheet == 16 else []
        scheme_labels = []
        if not items:
            for block in dict.fromkeys(_extract_plain_blocks(page)):
                if not _EQUIPMENT_RE.search(block):
                    continue
                quote = block.replace("\n", " ")[:200]
                if page.sheet in {11, 12, 13} and _EQUIPMENT_SCHEME_LABEL.match(block):
                    scheme_labels.append(quote)
                else:
                    items.append(_EquipmentItem(page.geometry.number, page.sheet, block, quote))
        if scheme_labels:
            results.append(RuleResult('equipment', Outcome.NOT_CHECKED,
                'На схеме есть подписи об оборудовании, но они не привязаны к отдельным установкам. '
                'Сверить позиции, место и способ крепления по чертежу (решение № 469, пп. 3.9–3.15).',
                Evidence(page.geometry.number, page.sheet, ' / '.join(scheme_labels)[:400])))
        for item in items:
            results.extend(check_equipment_item(item.label, Evidence(item.page, item.sheet, item.quote), prospective=True))
    if results:
        return results
    ref_page = next(iter(prospective), None)
    return [RuleResult(
        'equipment', Outcome.NOT_CHECKED,
        'Оборудование не выделено в читаемом тексте перспективных листов; это не подтверждает его отсутствие.',
        Evidence(ref_page.geometry.number if ref_page else None, ref_page.sheet if ref_page else None),
    )]


def check_municipal(pages: list[PageFacts], card: ObjectCard) -> list[RuleResult]:
    """Conservative pure municipal checks for advertising, address signs, and equipment."""
    build_year = _extract_build_year(pages)
    results: list[RuleResult] = []
    results.extend(_check_advertising(pages, card, build_year))
    results.extend(_check_address_signs(pages))
    results.extend(_check_equipment(pages))
    return results
