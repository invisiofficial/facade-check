import asyncio
from dataclasses import replace
from pathlib import Path

from facade_check.application.ports import OcrReader, PdfReadError
from facade_check.domain.models import Evidence, Outcome, PageFacts, PageMetadata, PageText, RuleResult, Word
from facade_check.rules.sheets import identify


def _needs_ocr(page: PageFacts, metadata: PageMetadata | None) -> bool:
    text = page.text
    if text is None or len(text.words) < 5 or '\ufffd' in text.text:
        return True
    if page.sheet is None or page.kind is None:
        return True
    if not metadata or page.geometry.width_mm <= 0 or page.geometry.height_mm <= 0:
        return False
    for image in metadata.images:
        if image.kind != 'image' or not all((image.width_px, image.height_px, image.x_dpi, image.y_dpi)):
            continue
        width = image.width_px * 25.4 / image.x_dpi / page.geometry.width_mm
        height = image.height_px * 25.4 / image.y_dpi / page.geometry.height_mm
        if min(width, height) >= .72 or min(width, height) >= .35 and page.sheet in {1, 14, 15, 16, 17, 18}:
            return True
    return False


def _merge(native: PageText, ocr: PageText) -> PageText:
    xscale, yscale = native.width / ocr.width, native.height / ocr.height
    grid: dict[tuple[int, int], list[Word]] = {}
    cell_w, cell_h = native.width / 30, native.height / 30

    def cells(word: Word):
        for x in range(max(0, int(word.x0 / cell_w)), min(30, int(word.x1 / cell_w)) + 1):
            for y in range(max(0, int(word.y0 / cell_h)), min(30, int(word.y1 / cell_h)) + 1):
                yield x, y

    for word in native.words:
        for key in cells(word):
            grid.setdefault(key, []).append(word)

    def overlaps(word: Word) -> bool:
        area = (word.x1 - word.x0) * (word.y1 - word.y0)
        return any(
            max(0, min(word.x1, other.x1) - max(word.x0, other.x0))
            * max(0, min(word.y1, other.y1) - max(word.y0, other.y0)) >= .25 * area
            for key in cells(word) for other in grid.get(key, ())
        )

    additions = []
    lines: list[list[str]] = []
    baseline: float | None = None
    for item in ocr.words:
        word = Word(item.text, item.x0 * xscale, item.y0 * yscale, item.x1 * xscale, item.y1 * yscale)
        if word.x1 <= word.x0 or word.y1 <= word.y0 or overlaps(word):
            continue
        additions.append(word)
        if baseline is None or abs(baseline - word.y0) > max(2, (word.y1 - word.y0) * .45):
            lines.append([])
            baseline = word.y0
        lines[-1].append(word.text)
    if not additions:
        return native
    return replace(native, words=native.words + tuple(additions), source='hybrid',
                   text=native.text + '\n\n' + '\n'.join(' '.join(line) for line in lines))


async def recover_text(path: Path, pages: list[PageFacts], metadata: dict[int, PageMetadata],
                       reader: OcrReader, *, seconds: float, concurrency: int) -> tuple[list[PageFacts], list[RuleResult]]:
    candidates = [page for page in pages if _needs_ocr(page, metadata.get(page.geometry.number))]
    slots = asyncio.Semaphore(concurrency)
    recovered = {page.geometry.number: page for page in pages}
    diagnostics: dict[int, RuleResult] = {}

    async def read(page: PageFacts) -> None:
        number = page.geometry.number
        try:
            async with slots:
                extracted = await reader.read(path, page.geometry)
        except (PdfReadError, OSError):
            message = 'Локальное распознавание не завершилось; сохранён доступный текст PDF.'
        else:
            message = 'Локальное распознавание не дало уверенно читаемых слов.'
            if extracted.words and extracted.width > 0 and extracted.height > 0:
                width = page.geometry.width_mm * 72 / 25.4
                height = page.geometry.height_mm * 72 / 25.4
                sx, sy = width / extracted.width, height / extracted.height
                text = PageText(extracted.text, tuple(Word(word.text, word.x0 * sx, word.y0 * sy,
                    word.x1 * sx, word.y1 * sy) for word in extracted.words), width, height, 'ocr')
                native = page.text
                if native and native.words and native.width > 0 and native.height > 0 and '\ufffd' not in native.text:
                    text = _merge(native, text)
                candidate = identify(PageFacts(page.geometry, text))
                if page.sheet is not None and (candidate.sheet != page.sheet or page.kind is not None
                                               or page.identity_conflicted):
                    candidate = replace(page, text=text)
                if native and native.source == 'pdf_text' and text.source == 'hybrid':
                    candidate = replace(candidate, native_text=native)
                recovered[number] = candidate
                if candidate.sheet is not None and candidate.kind is not None:
                    return
                message = 'Текст распознан, но номер или назначение листа не подтверждены.'
        if page.text and page.text.words and message == 'Локальное распознавание не дало уверенно читаемых слов.':
            message += ' Текстовый слой PDF сохранён.'
        diagnostics[number] = RuleResult('text_readability', Outcome.NOT_CHECKED, message,
                                         Evidence(number, recovered[number].sheet, source='ocr'))

    finished: set[int] = set()

    async def tracked(page: PageFacts) -> None:
        await read(page)
        finished.add(page.geometry.number)

    try:
        async with asyncio.timeout(seconds):
            async with asyncio.TaskGroup() as tasks:
                for page in sorted(candidates, key=lambda p: (
                        p.sheet != 1,
                        0 if p.sheet is None and p.geometry.number <= 2 else
                        1 if not p.text or not p.text.words or p.sheet is None else
                        2 if p.kind is None else 3,
                        p.geometry.number)):
                    tasks.create_task(tracked(page))
    except TimeoutError:
        for page in candidates:
            number = page.geometry.number
            if number not in finished:
                diagnostics[number] = RuleResult('text_readability', Outcome.NOT_CHECKED,
                    'Исчерпан бюджет локального распознавания.', Evidence(number, page.sheet, source='ocr'))
    return [recovered[page.geometry.number] for page in pages], [diagnostics[number] for number in sorted(diagnostics)]
