from collections.abc import Callable
from pathlib import Path
import re
from urllib.parse import urlsplit

try:
    from weasyprint import CSS, HTML
    from weasyprint.urls import URLFetcher, URLFetcherResponse, URLFetchingError
except ImportError:  # pragma: no cover
    CSS = None
    HTML = None
    URLFetcher = object
    URLFetcherResponse = None
    URLFetchingError = OSError

_BASE_HOST = 'report.invalid'
_BASE_URL = f'https://{_BASE_HOST}/'
_CSS_PATH = Path(__file__).resolve().parents[1] / 'entrypoints' / 'static' / 'app.css'
_PREVIEW_PATH_RE = re.compile(r'/api/v1/inspections/([A-Za-z0-9_-]+)/pages/([1-9][0-9]*)/preview')

# Avoid WeasyPrint flex-column + break-inside:avoid clipping long result cards.
_PRINT_OVERRIDE_CSS = """
@media print {
  .result-list { display: block !important; }
  .result-card, .evidence-box {
    break-inside: auto !important;
    page-break-inside: auto !important;
  }
  .result-card { margin-bottom: 12px; }
}
"""


def _image_mime(data: bytes) -> str:
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image/png'
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'image/webp'
    return 'image/jpeg'


class _RestrictedURLFetcher(URLFetcher):
    def __init__(self, preview: Callable[[int], bytes | None]) -> None:
        super().__init__(allowed_protocols=(), allow_redirects=False, fail_on_errors=False)
        self.handlers.clear()
        self.handle_open.clear()
        self.handle_error.clear()
        self.process_request.clear()
        self.process_response.clear()
        self._preview = preview

    def open(self, url, data=None, timeout=None):
        raise ValueError(f'Disallowed URL opener call: {url}')

    def fetch(self, url: str, headers=None):
        parsed = urlsplit(url)
        if (
            parsed.scheme != 'https'
            or parsed.netloc != _BASE_HOST
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query != ''
            or parsed.fragment != ''
        ):
            raise ValueError(f'Disallowed URL: {url}')

        if parsed.path == '/static/app.css':
            return URLFetcherResponse(
                url,
                _CSS_PATH.read_bytes(),
                {'Content-Type': 'text/css; charset=utf-8'},
                200,
            )

        match = _PREVIEW_PATH_RE.fullmatch(parsed.path)
        if match is not None:
            page = int(match.group(2))
            data = self._preview(page)
            if not data:
                raise URLFetchingError(f'Missing preview for page {page}')
            return URLFetcherResponse(
                url,
                data,
                {'Content-Type': _image_mime(data)},
                200,
            )

        raise ValueError(f'Disallowed URL path: {parsed.path}')


def render_pdf(html: str, preview: Callable[[int], bytes | None]) -> bytes:
    if HTML is None or CSS is None:
        raise RuntimeError('weasyprint is required to render PDF reports')
    fetcher = _RestrictedURLFetcher(preview)
    doc = HTML(string=html, base_url=_BASE_URL, url_fetcher=fetcher, media_type='print')
    return doc.write_pdf(stylesheets=[CSS(string=_PRINT_OVERRIDE_CSS)])
