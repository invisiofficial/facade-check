import asyncio
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from zoneinfo import ZoneInfo
import logging
from pathlib import Path

from facade_check.application.ports import (
    Artifacts, InspectionRepository, MetadataReader, OcrReader, PartialMetadataReader,
    PdfAnalyzer, PdfReadError, RangeTextReader, VisionAnalyzer, VisionError,
)
from facade_check.application.text_recovery import recover_text
from facade_check.application.vision_input import model_input
from facade_check.domain.models import Evidence, ObjectCard, Outcome, PageFacts, PageGeometry, PageMetadata, PageText, RuleResult, Status
from facade_check.rules.annex import check_annex, check_film_note
from facade_check.rules.formal import check_formal
from facade_check.rules.municipal import check_municipal
from facade_check.rules.profile import STATIC_CHECKS
from facade_check.rules.sheets import EXPECTED, check_completeness, identify
from facade_check.rules.visual_details import FILM_QUESTION, QUESTIONS, evaluate_details
from facade_check.rules.visual import evaluate_stamp

log = logging.getLogger(__name__)


def _documented_mismatch(page: PageFacts, sheet: int) -> bool:
    source = page.identity_source or (page.text.source if page.text else None)
    return bool(page.kind and page.kind != EXPECTED[sheet] and source == 'pdf_text')


class RunInspection:
    def __init__(self, repository: InspectionRepository, artifacts: Artifacts, pdf: PdfAnalyzer,
                 vision: VisionAnalyzer | None, *, deadline: float = 115, concurrency: int = 2,
                 ocr: OcrReader | None = None, metadata: MetadataReader | None = None):
        self.repository = repository
        self.artifacts = artifacts
        self.pdf = pdf
        if concurrency < 1 or deadline <= 0:
            raise ValueError('Invalid inspection limits')
        self.vision = vision
        self.ocr = ocr
        self.metadata = metadata
        self.ocr_concurrency = concurrency
        self.deadline = deadline
        self.render_limit = asyncio.Semaphore(concurrency)
        self.vision_limit = asyncio.Semaphore(concurrency)

    async def execute(self, inspection_id: str) -> None:
        try:
            expires = asyncio.get_running_loop().time() + self.deadline
            async with asyncio.timeout_at(expires):
                partial = await self._inspect(inspection_id, expires - min(3, self.deadline * .25))
        except TimeoutError:
            self._finish_error(inspection_id, 'Истекло время прогона. Сохранены доступные результаты.')
        except PdfReadError as error:
            log.warning('Unable to process PDF for inspection %s: %s', inspection_id, error)
            self._finish_error(inspection_id, 'PDF не читается, зашифрован или превышает лимиты обработки.')
        except Exception:
            log.exception('Inspection %s failed', inspection_id)
            self._finish_error(inspection_id, 'Внутренняя ошибка прогона. Сохранены доступные результаты.')
        else:
            self.repository.finish(inspection_id, Status.PARTIAL if partial else Status.COMPLETED)

    def _finish_error(self, inspection_id: str, message: str) -> None:
        status = Status.PARTIAL if self.repository.get(inspection_id)['pages'] else Status.FAILED
        self.repository.finish(inspection_id, status, message)

    async def _read_text(self, path: Path, geometry: tuple[PageGeometry, ...]
                         ) -> tuple[dict[int, PageText], dict[int, str]]:
        try:
            if isinstance(self.pdf, RangeTextReader):
                return await self.pdf.text_for_pages(path, geometry)
            return await self.pdf.text(path), {}
        except PdfReadError as error:
            log.warning('Text layer unavailable: %s', error)
            return {}, {p.number: 'Не удалось прочитать текстовый слой PDF.' for p in geometry}

    async def _read_metadata(self, path: Path, geometry: tuple[PageGeometry, ...]) -> dict[int, PageMetadata]:
        if self.metadata is None:
            return {}
        try:
            if isinstance(self.metadata, PartialMetadataReader):
                return await self.metadata.read_available(path, geometry)
            return await self.metadata.read(path, geometry)
        except PdfReadError as error:
            log.warning('PDF metadata unavailable: %s', error)
            return {}

    async def _inspect(self, inspection_id: str, visual_deadline: float) -> bool:
        path = self.artifacts.pdf_path(inspection_id)
        item = self.repository.get(inspection_id)
        card = ObjectCard(**item['card'])
        if card.package_type != 'full':
            self.repository.append_results(inspection_id, [RuleResult('local_change', Outcome.NOT_CHECKED,
                'Нужен полный комплект по Инструкции № 2. Загрузите полный паспорт для новой проверки.')])
            return True
        as_of = datetime.fromisoformat(item['created_at']).astimezone(ZoneInfo('Asia/Novosibirsk')).date()
        geometry = await self.pdf.geometry(path)
        initial_pages = [PageFacts(page, None) for page in geometry]
        self.repository.save_pages(inspection_id, initial_pages)
        self.repository.append_results(inspection_id, STATIC_CHECKS['format'](initial_pages))
        async with asyncio.TaskGroup() as readers:
            text_task = readers.create_task(self._read_text(path, geometry))
            metadata_task = readers.create_task(self._read_metadata(path, geometry))
            extracted, text_issues = await text_task
            pages = [identify(PageFacts(page, extracted.get(page.number))) for page in geometry]
            self.repository.save_pages(inspection_id, pages)
        metadata = metadata_task.result()
        diagnostics = []
        if self.ocr is not None:
            self.repository.phase(inspection_id, 'Локальное распознавание сканов и смешанных листов')
            pages, diagnostics = await recover_text(path, pages, metadata, self.ocr,
                seconds=max(0, min(56, self.deadline * .49, visual_deadline - asyncio.get_running_loop().time())),
                concurrency=self.ocr_concurrency)
        ocr_issues = {r.evidence.page for r in diagnostics if r.evidence}
        for page in pages:
            number = page.geometry.number
            if number in text_issues and (number in ocr_issues or self.ocr is None):
                diagnostics.append(RuleResult('text_readability', Outcome.NOT_CHECKED, text_issues[number],
                    Evidence(number, page.sheet, source='pdf_text')))
            elif self.ocr is None and (not page.text or not page.text.words):
                diagnostics.append(RuleResult('text_readability', Outcome.NOT_CHECKED,
                    'Нет читаемого текстового слоя; локальное распознавание не подключено.',
                    Evidence(number, page.sheet, source='pdf_text')))
        self.repository.save_pages(inspection_id, pages)
        if card.is_heritage:
            diagnostics.append(RuleResult('scope', Outcome.NOT_CHECKED,
                'Проверены общие требования. Дополнительные требования органа охраны ОКН не подтверждены.'))
        self.repository.append_results(inspection_id, diagnostics)
        self.repository.phase(inspection_id, 'Проверка состава и содержания листов')

        by_sheet: dict[int | str, list[PageFacts]] = {}
        for page in pages:
            if page.sheet is not None:
                by_sheet.setdefault(page.sheet, []).append(page)
        preview_locks = {page.geometry.number: asyncio.Lock() for page in pages}
        film_pages = []
        if self.vision is not None:
            for sheet in (11, 12, 13):
                candidates = by_sheet.get(sheet, [])
                if len(candidates) == 1 and candidates[0].kind == EXPECTED[sheet]:
                    page = candidates[0]
                    if check_film_note(page).outcome == Outcome.NOT_CHECKED:
                        film_pages.append(page)
        visual_film_pages = frozenset(page.geometry.number for page in film_pages)
        async with asyncio.TaskGroup() as branches:
            static_tasks = [branches.create_task(self._save_static(inspection_id, rule, pages))
                            for key, rule in STATIC_CHECKS.items() if key not in {'format', 'completeness'}]
            static_tasks.extend((
                branches.create_task(self._save_completeness(inspection_id, path, pages, preview_locks, visual_deadline)),
                branches.create_task(self._save_static(inspection_id,
                    lambda p: check_formal(p, metadata, as_of=as_of), pages)),
                branches.create_task(self._save_static(inspection_id, lambda p: check_municipal(p, card), pages)),
                branches.create_task(self._save_static(inspection_id,
                    lambda p: check_annex(p, card, visual_film_pages=visual_film_pages), pages)),
            ))
            visual_tasks = []
            checks = [(18, QUESTIONS[18].rule_id), (1, QUESTIONS[1].rule_id), (1, 'stamp_signatures'),
                      (19, QUESTIONS[19].rule_id), (0, QUESTIONS[0].rule_id),
                      *((n, QUESTIONS[n].rule_id) for n in (2, 3, 4, 17, 20))]
            for sheet, rule_id in checks:
                candidates = by_sheet.get(sheet, [])
                if len(candidates) != 1:
                    continue
                page = candidates[0]
                if sheet == 20 and page.kind != EXPECTED[20]:
                    continue
                # A positively contradictory native title already has a completeness result.
                if page.identity_conflicted or _documented_mismatch(page, sheet):
                    continue
                visual_tasks.append(branches.create_task(self._save_visual(
                    inspection_id, path, page, sheet, rule_id, preview_locks[page.geometry.number], visual_deadline)))
            # The three optional note checks use only the time left after the regular visual checks.
            if film_pages:
                await asyncio.gather(*visual_tasks)
            for page in film_pages:
                visual_tasks.append(branches.create_task(self._save_visual(
                    inspection_id, path, page, page.sheet, 'decorative_film',
                    preview_locks[page.geometry.number], visual_deadline)))
        return bool(diagnostics) or any(task.result() for task in [*static_tasks, *visual_tasks])

    async def _save_completeness(self, inspection_id: str, path: Path, pages: list[PageFacts],
                                 locks: dict[int, asyncio.Lock], expires: float) -> bool:
        results = check_completeness(pages)
        by_number = {page.geometry.number: page for page in pages}
        for i, result in enumerate(results):
            evidence = result.evidence
            if (result.rule_id != 'completeness' or result.outcome != Outcome.FINDING or not evidence
                    or evidence.page is None or evidence.sheet not in {18, 19}
                    or not _documented_mismatch(by_number[evidence.page], evidence.sheet)):
                continue
            try:
                async with asyncio.timeout_at(expires):
                    await self._preview(inspection_id, path, evidence.page, locks[evidence.page])
            except (TimeoutError, PdfReadError, OSError):
                continue
            results[i] = replace(result, evidence=replace(evidence, preview=True))
        return self._save_results(inspection_id, results, pages)

    async def _save_static(self, inspection_id: str, rule: Callable[[list[PageFacts]], list[RuleResult]],
                           pages: list[PageFacts]) -> bool:
        return self._save_results(inspection_id, await asyncio.to_thread(rule, pages), pages)

    def _save_results(self, inspection_id: str, results: list[RuleResult], pages: list[PageFacts]) -> bool:
        sources = {page.geometry.number: page.text.source for page in pages if page.text and page.text.words}
        results = [replace(result, evidence=replace(result.evidence, source=sources.get(result.evidence.page)))
                   if result.evidence and not result.evidence.source else result for result in results]
        self.repository.append_results(inspection_id, results)
        return any(result.outcome == Outcome.NOT_CHECKED for result in results)

    async def _preview(self, inspection_id: str, path: Path, number: int, lock: asyncio.Lock) -> Path:
        preview = self.artifacts.preview_path(inspection_id, number)
        async with lock:
            if not preview.is_file():
                async with self.render_limit:
                    await self.pdf.render(path, number, preview)
        return preview

    async def _save_visual(self, inspection_id: str, path: Path, page: PageFacts, sheet: int,
                           rule_id: str, lock: asyncio.Lock, expires: float) -> bool:
        number = page.geometry.number
        preview = None
        try:
            async with asyncio.timeout_at(expires):
                preview = await self._preview(inspection_id, path, number, lock)
                if self.vision is None:
                    raise VisionError('Внешняя модель отключена; доступно превью.')
                async with self.vision_limit:
                    try:
                        async with asyncio.timeout(25):
                            with model_input(preview, page, rule_id) as image:
                                if rule_id == 'stamp_signatures':
                                    results = evaluate_stamp(page, await self.vision.read_stamp(image))
                                else:
                                    question = FILM_QUESTION if rule_id == 'decorative_film' else QUESTIONS[sheet]
                                    fields = tuple(key for key, _ in question.fields)
                                    observations = await self.vision.observe(image, question.prompt, fields)
                                    results = evaluate_details(page, question, observations)
                    except TimeoutError as error:
                        raise VisionError('Модель не ответила за отведённое время запроса.') from error
        except TimeoutError:
            message = 'Визуальная проверка не завершена в общий срок прогона.'
        except (PdfReadError, OSError):
            message = 'Не удалось сформировать изображение страницы.'
        except VisionError as error:
            message = str(error)
        else:
            return self._save_results(inspection_id, results, [page])
        if rule_id == 'decorative_film':
            message = f'Надпись не найдена в извлечённом тексте. {message}'
        results = [RuleResult(rule_id, Outcome.NOT_CHECKED, message,
                             Evidence(number, sheet, preview=preview is not None, source='vision'))]
        return self._save_results(inspection_id, results, [page])
