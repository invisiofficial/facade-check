import asyncio
from dataclasses import dataclass, field
import json
import re

import httpx

_USERS = '/user-micro-services/v2/session'
_LOGIN_PATH = f'{_USERS}/new'
_DATASETS = '/data-micro-services/v2/datasets'
_ENTITY_ID = re.compile(r'[a-zA-Z0-9_-]{1,128}')


@dataclass(frozen=True, slots=True)
class KappaIdentity:
    user_id: int
    token: str = field(repr=False)
    expires: str | None = None


class KappaError(Exception):
    def __init__(self, status: int | None = None):
        super().__init__('Kappa API error')
        self.status = status


class KappaInvalidCredentials(KappaError):
    pass


class DatasetNotPrivate(Exception):
    pass


class KappaClient:
    def __init__(self, base_url: str, transport: httpx.AsyncBaseTransport | None = None):
        self.base_url = base_url
        self.transport = transport

    async def _request(self, method: str, path: str, *, token: str | None = None,
                       expect_json: bool = True, **kwargs) -> dict:
        auth = {'Authorization': f'Bearer {token}'} if token else {}
        try:
            async with asyncio.timeout(10), httpx.AsyncClient(
                base_url=self.base_url, transport=self.transport, timeout=8, follow_redirects=False,
                trust_env=False, headers={'Accept': 'application/json', 'User-Agent': 'facade-check/1'},
            ) as http:
                response = await http.request(method, path, headers=auth, **kwargs)
        except (httpx.RequestError, TimeoutError):
            raise KappaError() from None
        if not response.is_success:
            if method == 'POST' and path == _LOGIN_PATH:
                if response.status_code == 401:
                    raise KappaInvalidCredentials(response.status_code)
                if response.status_code == 404:
                    try:
                        error = response.json()
                    except ValueError:
                        error = None
                    if isinstance(error, dict) and error.get('detail') == 'Wrong credential':
                        raise KappaInvalidCredentials(response.status_code)
            raise KappaError(response.status_code)
        if expect_json:
            try:
                body = response.json()
            except ValueError:
                raise KappaError() from None
            if isinstance(body, dict):
                return body
            raise KappaError()
        return {}

    async def login(self, login_id: str, password: str) -> KappaIdentity:
        data = await self._request('POST', _LOGIN_PATH, json={'loginId': login_id, 'passwd': password})
        uid, token, expires = data.get('userId'), data.get('token'), data.get('tokenExpiryDate')
        if (type(uid) is not int or uid <= 0 or not isinstance(token, str) or not token.isascii()
                or not token.isprintable() or not token or any(c.isspace() for c in token)
                or (expires is not None and not isinstance(expires, str))):
            raise KappaError()
        return KappaIdentity(uid, token, expires)

    async def logout(self, token: str) -> None:
        await self._request('DELETE', _USERS, token=token, expect_json=False)

    async def ensure_private(self, dataset_id: int, token: str) -> None:
        data = await self._request('GET', f'{_DATASETS}/filter', token=token,
                                   params={'page': 1, 'size': 1, 'datasetId': dataset_id, 'queryAll': 'false'})
        rows = data.get('items')
        if isinstance(rows, list) and len(rows) == 1 and isinstance(row := rows[0], dict):
            visibility = row.get('publishType')
            if (row.get('datasetId') == dataset_id and row.get('datasetType') == 5
                    and type(visibility) is int and visibility in (0, 1)):
                return
        raise DatasetNotPrivate()

    @staticmethod
    def _entity_id(row: dict) -> str | None:
        value = row.get('dsEntityId') or row.get('ds_entity_id')
        return value if isinstance(value, str) and _ENTITY_ID.fullmatch(value) else None

    async def add_entity(self, dataset_id: int, token: str, entity: dict) -> str:
        body = await self._request('POST', f'{_DATASETS}/datasetEntities/new/{dataset_id}', token=token,
                                   files={'new_dataset_entity': (None, json.dumps(entity, ensure_ascii=False))})
        nested = body.get('payload')
        entity_id = self._entity_id(body) or (self._entity_id(nested) if isinstance(nested, dict) else None)
        if entity_id is None:
            raise KappaError()
        return entity_id

    async def find_entity(self, dataset_id: int, token: str, entity: dict) -> str | None:
        name = entity['dsEntityName']
        body = await self._request('GET', f'{_DATASETS}/datasetEntities/filter/{dataset_id}', token=token,
                                   params={'page': 1, 'size': 20, 'dsEntityName': name})
        items = body.get('items')
        if not isinstance(items, list) or body.get('pages', 1) not in (0, 1):
            return None
        matches = [row for row in items if isinstance(row, dict) and row.get('dsEntityName') == name]
        if len(matches) != 1:
            return None
        info = matches[0].get('dsEntityInfo')
        if not isinstance(info, dict) or info.get('report_json') != entity['dsEntityInfo']['report_json']:
            return None
        return self._entity_id(matches[0])
