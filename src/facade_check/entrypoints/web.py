import asyncio
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
import re
from typing import Annotated

import httpx
from fastapi import Body, Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from facade_check.adapters import report_pdf
from facade_check.adapters.files import LocalArtifacts
from facade_check.adapters.kappa import DatasetNotPrivate, KappaClient, KappaError
from facade_check.adapters.sqlite import SqliteInspections
from facade_check.application.kappa_export import dataset_entity
from facade_check.application.ports import InspectionConflict, InspectionNotFound, UploadTooLarge
from facade_check.application.submission import SubmitInspection
from facade_check.domain.models import Decision, ObjectCard, Status
from facade_check.entrypoints.kappa_session import Sessions, install_session_routes, require_csrf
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


def create_app(settings: Settings, *, kappa_transport: httpx.AsyncBaseTransport | None = None) -> FastAPI:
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
    kappa = KappaClient(settings.kappa_base_url, kappa_transport) if settings.kappa_enabled else None
    sessions = Sessions(settings.kappa_base_url) if kappa else None
    if kappa and sessions:
        install_session_routes(app, templates, kappa, sessions)
    app.mount('/static', StaticFiles(directory=_ROOT / 'static'), name='static')

    @app.middleware('http')
    async def response_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Referrer-Policy'] = 'no-referrer'
        if request.url.path.startswith(('/inspections', '/api/', '/login', '/logout')) or (kappa and request.url.path == '/'):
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

    def owner(request: Request) -> str | None:
        session = getattr(request.state, 'kappa_session', None)
        return session.owner if session else None

    def owned_inspection(request: Request, inspection_id: str) -> dict:
        return repository.get_for_owner(inspection_id, owner(request))

    def public_inspection(request: Request, inspection_id: str) -> dict:
        item = owned_inspection(request, inspection_id)
        for result in item['results']:
            definition = CATALOG.get(result['rule_id'])
            if definition is not None:
                result['rule'] = asdict(definition)
                source = (result.get('evidence') or {}).get('source')
                if source and result['rule']['method'] == 'pdf_text':
                    result['rule']['method'] = source
        item['instruction_coverage'] = [asdict(row) for row in instruction_coverage(item['ruleset_version'])]
        return item

    def inspection_context(request: Request, inspection_id: str, *, error=None,
                           report: bool = False) -> tuple[str, dict]:
        template = 'report.html' if report else 'inspection.html'
        item = public_inspection(request, inspection_id)
        export = None
        if kappa and (dataset_id := settings.kappa_dataset_id) and item['finalized_at'] and item['verdict'] != 'refusal':
            pending_or_sent, entity_id = repository.kappa_export(inspection_id, settings.kappa_base_url, dataset_id)
            export = {'pending': pending_or_sent and entity_id is None, 'entity_id': entity_id}
        return template, {'inspection': item, 'error': error, 'kappa_export': export}

    def inspection_page(request: Request, inspection_id: str, *, error=None,
                        status_code=200, report=False):
        template, context = inspection_context(request, inspection_id, error=error, report=report)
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

    @app.post('/api/v1/inspections', status_code=202, response_model=AcceptedInspection, dependencies=[Depends(require_csrf)])
    @app.post('/inspections', include_in_schema=False, dependencies=[Depends(require_csrf)])
    def upload(request: Request, file: Annotated[UploadFile, File()], address: Annotated[str, Form()],
               cadastral_number: Annotated[str, Form()], territory_category: Annotated[str, Form()],
               is_heritage: Annotated[bool, Form()], package_type: Annotated[str, Form()] = 'full'):
        values = dict(address=address, cadastral_number=cadastral_number,
                      territory_category=territory_category, is_heritage=is_heritage, package_type=package_type)
        is_api = request.url.path.startswith('/api/')
        try:
            if file.size is not None and file.size > settings.max_bytes:
                raise UploadTooLarge('Превышен допустимый размер PDF.')
            inspection_id = submit.execute(ObjectCard(**values), file.file, owner=owner(request))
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
    def inspection_api(request: Request, inspection_id: str):
        return public_inspection(request, inspection_id)

    @app.get('/inspections/{inspection_id}', response_class=HTMLResponse, include_in_schema=False)
    def inspection_html(request: Request, inspection_id: str):
        return inspection_page(request, inspection_id)

    @app.get('/inspections/{inspection_id}/report', response_class=HTMLResponse)
    def report_html(request: Request, inspection_id: str):
        return inspection_page(request, inspection_id, report=True)

    @app.get('/inspections/{inspection_id}/report.pdf')
    async def report_pdf_download(request: Request, inspection_id: str):
        template, context = await run_in_threadpool(lambda: inspection_context(request, inspection_id, report=True))
        item = context['inspection']
        if item['status'] in (Status.QUEUED, Status.RUNNING):
            raise InspectionConflict('Отчёт ещё не готов для скачивания.')
        html = templates.get_template(template).render({**context, 'kappa_export': None})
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
    def preview(request: Request, inspection_id: str, page: Annotated[int, Field(ge=1, le=60)]):
        item = owned_inspection(request, inspection_id)
        if page not in evidence_preview_pages(item):
            raise HTTPException(404, 'Превью не найдено.')
        path = artifacts.preview_path(inspection_id, page)
        if not path.is_file():
            raise HTTPException(404, 'Превью не найдено.')
        return FileResponse(path, media_type='image/jpeg')

    @app.patch('/api/v1/inspections/{inspection_id}/findings/{finding_id}', dependencies=[Depends(require_csrf)])
    def review_api(request: Request, inspection_id: str, finding_id: str, review: FindingReview):
        owned_inspection(request, inspection_id)
        try:
            repository.review(inspection_id, finding_id, review.decision, review.reason)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        return public_inspection(request, inspection_id)

    @app.post('/inspections/{inspection_id}/findings/{finding_id}', include_in_schema=False, dependencies=[Depends(require_csrf)])
    def review_html(request: Request, inspection_id: str, finding_id: str,
                    decision: Annotated[Decision, Form()], reason: Annotated[str, Form()]):
        owned_inspection(request, inspection_id)
        try:
            repository.review(inspection_id, finding_id, decision, reason)
        except ValueError as error:
            return inspection_page(request, inspection_id, error=str(error), status_code=422)
        except InspectionConflict as error:
            return inspection_page(request, inspection_id, error=str(error), status_code=409)
        return RedirectResponse(f'/inspections/{inspection_id}#result-{finding_id}', status_code=303)

    @app.post('/api/v1/inspections/{inspection_id}/finalize', dependencies=[Depends(require_csrf)])
    def finalize_api(request: Request, inspection_id: str, body: Annotated[None, Body()] = None):
        owned_inspection(request, inspection_id)
        # Do not turn a legacy request with decision data into an ordinary finalization.
        repository.finalize(inspection_id)
        return public_inspection(request, inspection_id)

    @app.post('/inspections/{inspection_id}/finalize', include_in_schema=False, dependencies=[Depends(require_csrf)])
    def finalize_html(request: Request, inspection_id: str):
        owned_inspection(request, inspection_id)
        try:
            repository.finalize(inspection_id)
        except InspectionConflict as error:
            return inspection_page(request, inspection_id, error=str(error), status_code=409)
        return RedirectResponse(f'/inspections/{inspection_id}', status_code=303)

    if kappa and sessions and (dataset_id := settings.kappa_dataset_id):
        @app.post('/inspections/{inspection_id}/kappa-export', include_in_schema=False,
                  dependencies=[Depends(require_csrf)])
        async def export_to_kappa(request: Request, inspection_id: str):
            item = await run_in_threadpool(owned_inspection, request, inspection_id)
            args = (inspection_id, settings.kappa_base_url, dataset_id)
            session = request.state.kappa_session

            async def export_error(message, code):
                return await run_in_threadpool(inspection_page, request, inspection_id, error=message,
                                               status_code=code)

            if not item['finalized_at'] or item['verdict'] == 'refusal':
                return await export_error('Можно отправить только зафиксированный результат новой проверки.', 409)
            reserved, previous = await run_in_threadpool(repository.kappa_export, *args)
            if previous:
                return RedirectResponse(f'/inspections/{inspection_id}#kappa-export', status_code=303)
            entity = dataset_entity(item)
            sending = False
            try:
                await kappa.ensure_private(dataset_id, session.token)
                sending = not reserved and await run_in_threadpool(repository.reserve_kappa_export, *args)
                if sending:
                    remote_id = await kappa.add_entity(dataset_id, session.token, entity)
                else:
                    # No retry POST after an ambiguous timeout or while another request is sending.
                    remote_id = await kappa.find_entity(dataset_id, session.token, entity)
                    if remote_id is None:
                        return await export_error('Отправка ещё выполняется или её результат неизвестен. '
                                                  'Повторная проверка не создаёт новую запись.', 409)
                await run_in_threadpool(repository.complete_kappa_export, *args, remote_id)
            except DatasetNotPrivate:
                return await export_error('Не найден доступный закрытый датасет типа Tabular. Ничего не отправлено.', 403)
            except KappaError as err:
                if sending and err.status in (400, 401, 403, 404, 413, 415, 422, 429):
                    await run_in_threadpool(repository.release_kappa_export, *args)
                if err.status == 401:
                    sessions.revoke(session)
                    return RedirectResponse('/login', status_code=303)
                if err.status in (403, 404):
                    return await export_error('Каппа не разрешила доступ. Проверьте ID датасета и право записи.', 403)
                if err.status in (400, 413, 415, 422):
                    return await export_error('Каппа отклонила запись. Проверьте схему датасета (поле report_json).', 422)
                if err.status == 429:
                    return await export_error('Каппа временно ограничила запросы. Попробуйте позже.', 429)
                return await export_error('Каппа не подтвердила отправку. Локальное заключение сохранено.', 503)
            return RedirectResponse(f'/inspections/{inspection_id}#kappa-export', status_code=303)

    return app


def app_factory() -> FastAPI:
    return create_app(Settings.from_env())
