from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import re
from secrets import compare_digest, token_urlsafe
from urllib.parse import parse_qs

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from facade_check.adapters.kappa import KappaClient, KappaError, KappaIdentity, KappaInvalidCredentials

_SESSION_COOKIE = 'facade_session'
_LOGIN_COOKIE = 'facade_login_nonce'
_NONCE = re.compile(r'[A-Za-z0-9_-]{43}')
_PUBLIC = frozenset(('/healthz', '/login', '/favicon.ico'))
_MAX_SESSIONS = 256


@dataclass(frozen=True, slots=True)
class Session:
    key: str = field(repr=False)
    owner: str
    token: str = field(repr=False)
    csrf: str = field(repr=False)
    expiry: datetime


class Sessions:
    def __init__(self, gateway: str):
        self.gateway = gateway
        self.entries: dict[str, Session] = {}

    def issue(self, identity: KappaIdentity) -> Session:
        now = datetime.now(UTC)
        expiry = now + timedelta(hours=8)
        if identity.expires:
            remote = datetime.fromisoformat(identity.expires)
            if remote.tzinfo is None:
                remote = remote.replace(tzinfo=UTC)
            expiry = min(expiry, remote)
        if expiry <= now:
            raise ValueError('Expired session')
        owner = f'{self.gateway}|{identity.user_id}'
        for key, session in tuple(self.entries.items()):
            if session.expiry <= now or session.owner == owner:
                del self.entries[key]
        if len(self.entries) >= _MAX_SESSIONS:
            self.entries.pop(next(iter(self.entries)))
        session = Session(token_urlsafe(32), owner, identity.token, token_urlsafe(32), expiry)
        self.entries[session.key] = session
        return session

    def read(self, key: str) -> Session | None:
        session = self.entries.get(key)
        if session and session.expiry <= datetime.now(UTC):
            self.revoke(session)
            return None
        return session

    def revoke(self, session: Session) -> None:
        self.entries.pop(session.key, None)


def _matches(supplied: str, expected: str) -> bool:
    return bool(_NONCE.fullmatch(supplied) and compare_digest(supplied, expected))


def _safe_browser(request: Request) -> bool:
    return request.url.scheme == 'https' or request.url.hostname in {'localhost', '127.0.0.1', '::1'}


async def require_csrf(request: Request) -> None:
    session = getattr(request.state, 'kappa_session', None)
    if session is None:
        return
    if request.url.path.startswith('/api/'):
        supplied = request.headers.get('X-CSRF-Token', '')
    else:
        supplied = (await request.form()).get('csrf', '')
    if not isinstance(supplied, str) or not _matches(supplied, session.csrf):
        raise HTTPException(403, 'Не удалось подтвердить запрос. Обновите страницу.')


async def _login_values(request: Request) -> dict[str, list[str]]:
    if request.headers.get('content-type', '').split(';')[0] != 'application/x-www-form-urlencoded':
        raise HTTPException(415, 'Используйте форму входа.')
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > 8192:
            raise HTTPException(413, 'Слишком большой запрос входа.')
        data.extend(chunk)
    try:
        return parse_qs(data.decode('utf-8'), keep_blank_values=True, max_num_fields=4, errors='strict')
    except (UnicodeError, ValueError):
        raise HTTPException(400, 'Некорректные поля формы.') from None


def install_session_routes(app: FastAPI, templates: Jinja2Templates, kappa: KappaClient, sessions: Sessions) -> None:
    from fastapi.responses import JSONResponse

    @app.middleware('http')
    async def require_session(request: Request, call_next):
        path = request.url.path
        if path not in _PUBLIC and not path.startswith('/static/'):
            session = sessions.read(request.cookies.get(_SESSION_COOKIE, '')) if _safe_browser(request) else None
            if session is None:
                if path.startswith('/api/'):
                    return JSONResponse({'detail': 'Войдите через Каппу.'}, status_code=401)
                return RedirectResponse('/login', status_code=303)
            request.state.kappa_session = session
        return await call_next(request)

    @app.api_route('/favicon.ico', methods=['GET', 'HEAD'], include_in_schema=False, response_class=Response)
    async def favicon():
        return Response(status_code=204)

    def login_page(request: Request, *, error=None, status=200):
        nonce = token_urlsafe(32)
        response = templates.TemplateResponse(request, 'login.html', {'nonce': nonce, 'error': error}, status_code=status)
        response.set_cookie(_LOGIN_COOKIE, nonce, max_age=600, httponly=True, samesite='strict',
                            secure=request.url.scheme == 'https', path='/login')
        return response

    @app.get('/login', include_in_schema=False)
    async def show_login(request: Request):
        if not _safe_browser(request):
            raise HTTPException(400, 'Для входа используйте HTTPS или локальный адрес приложения.')
        if sessions.read(request.cookies.get(_SESSION_COOKIE, '')):
            return RedirectResponse('/', status_code=303)
        return login_page(request)

    @app.post('/login', include_in_schema=False)
    async def login(request: Request):
        if not _safe_browser(request):
            raise HTTPException(400, 'Для входа используйте HTTPS или локальный адрес приложения.')
        values = await _login_values(request)
        nonce, login_id, passwd = (values.get(field, ['']) for field in ('csrf', 'login_id', 'password'))
        cookie = request.cookies.get(_LOGIN_COOKIE, '')
        if len(nonce) != 1 or not _NONCE.fullmatch(cookie) or not _matches(nonce[0], cookie):
            return login_page(request, error='Откройте форму входа заново.', status=403)
        if len(login_id) != 1 or len(passwd) != 1 or not 1 <= len(login_id[0].strip()) <= 254 or not 1 <= len(passwd[0]) <= 1024:
            return login_page(request, error='Введите логин и пароль Каппы.', status=422)
        try:
            session = sessions.issue(await kappa.login(login_id[0].strip(), passwd[0]))
        except KappaInvalidCredentials:
            return login_page(request, error='Неверный логин или пароль Каппы.', status=401)
        except KappaError as err:
            if err.status in (400, 403, 422):
                return login_page(request, error='Каппа не разрешила вход. Проверьте учётные данные и активные сессии.', status=401)
            if err.status == 429:
                return login_page(request, error='Каппа временно ограничила попытки входа. Попробуйте позже.', status=429)
            return login_page(request, error='Не удалось подключиться к Каппе. Попробуйте позже.', status=503)
        except ValueError:
            return login_page(request, error='Каппа вернула недействительный срок сессии.', status=503)
        response = RedirectResponse('/', status_code=303)
        response.delete_cookie(_LOGIN_COOKIE, path='/login', secure=request.url.scheme == 'https', httponly=True, samesite='strict')
        response.set_cookie(_SESSION_COOKIE, session.key, max_age=max(1, int((session.expiry - datetime.now(UTC)).total_seconds())),
                            httponly=True, samesite='lax', secure=request.url.scheme == 'https')
        return response

    @app.post('/logout', include_in_schema=False)
    async def logout(request: Request):
        await require_csrf(request)
        session = request.state.kappa_session
        sessions.revoke(session)
        try:
            await kappa.logout(session.token)
        except KappaError:
            pass
        response = RedirectResponse('/login', status_code=303)
        response.delete_cookie(_SESSION_COOKIE, secure=request.url.scheme == 'https', httponly=True, samesite='lax')
        return response
