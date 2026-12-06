import asyncio
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
import re
from typing import Annotated

from fastapi import Body, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from facade_check.adapters import report_pdf
from facade_check.adapters.files import LocalArtifacts
from facade_check.adapters.sqlite import SqliteInspections
from facade_check.application.ports import InspectionConflict, InspectionNotFound, UploadTooLarge
from facade_check.application.submission import SubmitInspection
from facade_check.domain.models import Decision, ObjectCard, Status
from facade_check.rules.catalog import CATALOG
from facade_check.rules.coverage import instruction_coverage
from facade_check.settings import Settings

_ROOT = Path(__file__).parent
_PDF_CONCURRENCY = 2
_PDF_WAIT_SECONDS = 30.0
_MAX_PREVIEW_BYTES = 10 * 1024 * 1024
_SAFE_FILENAME_ID_RE = re.compile(r'[^A-Za-z0-9_-]')
_STATUS_LABELS = {'queued': 'В очереди', 'running': 'Выполняется', 'completed': 'Завершена',
                  'partial': 'Частичная проверка', 'failed': 'Техническая ошибка'}
_OUTCOME_LABELS = {'passed': 'Проверено', 'finding': 'Замечание', 'not_checked': 'Не проверено',
                   'not_applicable': 'Неприменимо'}
_VERDICT_LABELS = {'conforms': 'Соответствует проверенным требованиям',
                   'revision': 'Возвращается на доработку', 'expert': 'На экспертное рассмотрение',
                   'refusal': 'Отказ'}
_METHOD_LABELS = {'pdf_geometry': 'Геометрия PDF', 'pdf_text': 'Текст и координаты PDF',
                  'vision': 'Изображение / мультимодальная модель', 'scope': 'Применимость', 'ocr': 'Локальное OCR',
                  'hybrid': 'Текст PDF и локальное OCR', 'pixel_sample': 'Пиксельная проба PDF', 'pdf_metadata': 'Метаданные PDF'}
_COVERAGE_LABELS = {'implemented': 'Реализовано', 'partial': 'Частично', 'missing': 'Не реализовано',
                    'policy': 'Требует согласования'}
_REVIEW_LABELS = {'confirmed': 'Подтверждено', 'rejected': 'Отклонено'}


class FindingReview(BaseModel):
    decision: Decision
    reason: str = Field(min_length=1, max_length=1000)


class AcceptedInspection(BaseModel):
    id: str
    status: str = 'queued'


def create_app(settings: Settings) -> FastAPI:
    repository = SqliteInspections(settings.data_dir / 'inspections.sqlite3')
    artifacts = LocalArtifacts(settings.data_dir / 'files')
    submit = SubmitInspection(repository, artifacts, settings.max_bytes)
    templates = Jinja2Templates(directory=str(_ROOT / 'templates'))
    templates.env.globals.update(status_labels=_STATUS_LABELS, outcome_labels=_OUTCOME_LABELS,
                                 verdict_labels=_VERDICT_LABELS, review_labels=_REVIEW_LABELS,
                                 method_labels=_METHOD_LABELS, coverage_labels=_COVERAGE_LABELS,
                                 rule_catalog={key: asdict(value) for key, value in CATALOG.items()})
    pdf_limit = asyncio.Semaphore(_PDF_CONCURRENCY)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        await run_in_threadpool(repository.initialize)
        yield

    app = FastAPI(title='Проверка паспортов фасадов', lifespan=lifespan)
    app.mount('/static', StaticFiles(directory=_ROOT / 'static'), name='static')

    @app.middleware('http')
    async def response_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Referrer-Policy'] = 'no-referrer'
        if request.url.path.startswith(('/inspections', '/api/v1/inspections')):
            response.headers['Cache-Control'] = 'no-store'
        return response

    @app.exception_handler(InspectionNotFound)
    async def not_found(_: Request, error: InspectionNotFound):
        return JSONResponse({'detail': str(error)}, status_code=404)

    @app.exception_handler(InspectionConflict)
    async def conflict(_: Request, error: InspectionConflict):
        return JSONResponse({'detail': str(error)}, status_code=409)

    @app.get('/healthz', include_in_schema=False)
    def health():
        return {'status': 'ok'}

    def index_page(request: Request, *, error=None, values=None, status_code=200):
        return templates.TemplateResponse(request, 'index.html', context={
            'max_mb': settings.upload_mb, 'error': error, 'values': values,
        }, status_code=status_code)

    def public_inspection(inspection_id: str) -> dict:
        item = repository.get(inspection_id)
        for result in item['results']:
            definition = CATALOG.get(result['rule_id'])
            if definition is not None:
                result['rule'] = asdict(definition)
                source = (result.get('evidence') or {}).get('source')
                if source and result['rule']['method'] == 'pdf_text':
                    result['rule']['method'] = source
        item['instruction_coverage'] = [asdict(row) for row in instruction_coverage(item['ruleset_version'])]
        return item

    def inspection_context(inspection_id: str, *, error=None, report: bool = False) -> tuple[str, dict]:
        template = 'report.html' if report else 'inspection.html'
        return template, {'inspection': public_inspection(inspection_id), 'error': error}

    def inspection_page(request: Request, inspection_id: str, *, error=None,
                        status_code=200, report=False):
        template, context = inspection_context(inspection_id, error=error, report=report)
        return templates.TemplateResponse(request, template, context=context, status_code=status_code)

    def evidence_preview_pages(item: dict) -> set[int]:
        pages: set[int] = set()
        for result in item['results']:
            evidence = result.get('evidence') or {}
            page = evidence.get('page')
            if evidence.get('preview') and isinstance(page, int) and not isinstance(page, bool) and 1 <= page <= 60:
                pages.add(page)
        return pages

    def preview_loader(inspection_id: str, item: dict):
        allowed_pages = evidence_preview_pages(item)
        cache: dict[int, bytes | None] = {}

        def load(page: int) -> bytes | None:
            if page in cache:
                return cache[page]
            if page not in allowed_pages:
                cache[page] = None
                return None
            try:
                path = artifacts.preview_path(inspection_id, page)
                if not path.is_file() or path.stat().st_size > _MAX_PREVIEW_BYTES:
                    cache[page] = None
                    return None
                data = path.read_bytes()
            except (OSError, ValueError):
                data = None
            cache[page] = data
            return data

        return load

    @app.get('/', response_class=HTMLResponse, include_in_schema=False)
    def index(request: Request):
        return index_page(request)

    @app.post('/api/v1/inspections', status_code=202, response_model=AcceptedInspection)
    @app.post('/inspections', include_in_schema=False)
    def upload(request: Request, file: Annotated[UploadFile, File()], address: Annotated[str, Form()],
               cadastral_number: Annotated[str, Form()], territory_category: Annotated[str, Form()],
               is_heritage: Annotated[bool, Form()], package_type: Annotated[str, Form()] = 'full'):
        values = dict(address=address, cadastral_number=cadastral_number,
                      territory_category=territory_category, is_heritage=is_heritage, package_type=package_type)
        is_api = request.url.path.startswith('/api/')
        try:
            if file.size is not None and file.size > settings.max_bytes:
                raise UploadTooLarge('Превышен допустимый размер PDF.')
            inspection_id = submit.execute(ObjectCard(**values), file.file)
        except ValueError as error:
            code = 413 if isinstance(error, UploadTooLarge) else 422
            if is_api:
                raise HTTPException(code, str(error)) from error
            return index_page(request, error=str(error), values=values, status_code=code)
        if is_api:
            return JSONResponse({'id': inspection_id, 'status': 'queued'}, status_code=202,
                                headers={'Location': f'/api/v1/inspections/{inspection_id}'})
        return RedirectResponse(f'/inspections/{inspection_id}', status_code=303)

    @app.get('/api/v1/inspections/{inspection_id}')
    def inspection_api(inspection_id: str):
        return public_inspection(inspection_id)

    @app.get('/inspections/{inspection_id}', response_class=HTMLResponse, include_in_schema=False)
    def inspection_html(request: Request, inspection_id: str):
        return inspection_page(request, inspection_id)

    @app.get('/inspections/{inspection_id}/report', response_class=HTMLResponse)
    def report_html(request: Request, inspection_id: str):
        return inspection_page(request, inspection_id, report=True)

    @app.get('/inspections/{inspection_id}/report.pdf')
    async def report_pdf_download(inspection_id: str):
        template, context = await run_in_threadpool(lambda: inspection_context(inspection_id, report=True))
        item = context['inspection']
        if item['status'] in (Status.QUEUED, Status.RUNNING):
            raise InspectionConflict('Отчёт ещё не готов для скачивания.')
        html = templates.get_template(template).render(context)
        load_preview = preview_loader(inspection_id, item)
        try:
            await asyncio.wait_for(pdf_limit.acquire(), timeout=_PDF_WAIT_SECONDS)
        except TimeoutError as error:
            raise HTTPException(503, 'Сервер занят формированием отчётов. Повторите попытку позже.') from error
        try:
            pdf_bytes = await run_in_threadpool(report_pdf.render_pdf, html, load_preview)
        finally:
            pdf_limit.release()
        safe_id = _SAFE_FILENAME_ID_RE.sub('', item['id']) or 'report'
        return Response(
            content=pdf_bytes,
            media_type='application/pdf',
            headers={'Content-Disposition': f'attachment; filename="report-{safe_id}.pdf"'},
        )

    @app.get('/api/v1/inspections/{inspection_id}/pages/{page}/preview', response_class=FileResponse)
    def preview(inspection_id: str, page: Annotated[int, Field(ge=1, le=60)]):
        item = repository.get(inspection_id)
        if page not in evidence_preview_pages(item):
            raise HTTPException(404, 'Превью не найдено.')
        path = artifacts.preview_path(inspection_id, page)
        if not path.is_file():
            raise HTTPException(404, 'Превью не найдено.')
        return FileResponse(path, media_type='image/jpeg')

    @app.patch('/api/v1/inspections/{inspection_id}/findings/{finding_id}')
    def review_api(inspection_id: str, finding_id: str, review: FindingReview):
        try:
            repository.review(inspection_id, finding_id, review.decision, review.reason)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        return public_inspection(inspection_id)

    @app.post('/inspections/{inspection_id}/findings/{finding_id}', include_in_schema=False)
    def review_html(request: Request, inspection_id: str, finding_id: str,
                    decision: Annotated[Decision, Form()], reason: Annotated[str, Form()]):
        try:
            repository.review(inspection_id, finding_id, decision, reason)
        except ValueError as error:
            return inspection_page(request, inspection_id, error=str(error), status_code=422)
        except InspectionConflict as error:
            return inspection_page(request, inspection_id, error=str(error), status_code=409)
        return RedirectResponse(f'/inspections/{inspection_id}#result-{finding_id}', status_code=303)

    @app.post('/api/v1/inspections/{inspection_id}/finalize')
    def finalize_api(inspection_id: str, body: Annotated[None, Body()] = None):
        # Do not turn a legacy request with decision data into an ordinary finalization.
        repository.finalize(inspection_id)
        return public_inspection(inspection_id)

    @app.post('/inspections/{inspection_id}/finalize', include_in_schema=False)
    def finalize_html(request: Request, inspection_id: str):
        try:
            repository.finalize(inspection_id)
        except InspectionConflict as error:
            return inspection_page(request, inspection_id, error=str(error), status_code=409)
        return RedirectResponse(f'/inspections/{inspection_id}', status_code=303)

    return app


def app_factory() -> FastAPI:
    return create_app(Settings.from_env())
