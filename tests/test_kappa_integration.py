from datetime import UTC, datetime, timedelta
from email import policy
from email.parser import BytesParser
import json
from pathlib import Path
from unittest.mock import patch
import re
import sqlite3
import tempfile
import unittest

from fastapi.testclient import TestClient
import httpx

from facade_check.adapters.sqlite import SqliteInspections
from facade_check.domain.models import Evidence, ObjectCard, Outcome, RuleResult, Status
from facade_check.entrypoints.web import create_app
from facade_check.settings import Settings


class Gateway:
    def __init__(self):
        self.requests = []
        self.attempted = []
        self.entities = []
        self.visibility = 1
        self.dataset_type = 5
        self.write_status = 201
        self.login_status = 200
        self.login_error = {'message': 'PRIVATE password/error'}
        self.logout_status = 204
        self.expiry = None
        self.timeout_after_write = False

    async def handle(self, request):
        path = request.url.path
        assert request.url.host == 'kappa.example.test'
        self.requests.append((request.method, path))
        if path == '/user-micro-services/v2/session/new':
            login = json.loads(request.content)
            assert set(login) == {'loginId', 'passwd'}
            assert 'Authorization' not in request.headers
            if self.login_status != 200:
                return httpx.Response(self.login_status, json=self.login_error,
                                      headers={'Location': 'https://wrong.example.test/login'})
            user = {'ivans': 25, 'nadia': 27}[login['loginId']]
            return httpx.Response(200, json={'userId': user, 'token': f'opaque-gateway-token-{user}',
                                            'tokenExpiryDate': self.expiry, 'userName': 'Не отправлять'})
        if path == '/user-micro-services/v2/session' and request.method == 'DELETE':
            assert request.headers['Authorization'].startswith('Bearer opaque-gateway-token-')
            return httpx.Response(self.logout_status)
        assert request.headers['Authorization'] == 'Bearer opaque-gateway-token-25'
        if path == '/data-micro-services/v2/datasets/filter':
            assert request.url.params['datasetId'] == '23'
            assert request.url.params['queryAll'] == 'false'
            return httpx.Response(200, json={'items': [{'datasetId': 23, 'datasetType': self.dataset_type, 'publishType': self.visibility}]})
        if path == '/data-micro-services/v2/datasets/datasetEntities/new/23' and request.method == 'POST':
            body = b'Content-Type: ' + request.headers['Content-Type'].encode() + b'\r\n\r\n' + request.content
            form = BytesParser(policy=policy.default).parsebytes(body)
            parts = list(form.iter_parts())
            assert len(parts) == 1 and form.is_multipart()
            part = parts[0]
            assert part.get_param('name', header='content-disposition') == 'new_dataset_entity'
            assert part.get_filename() is None
            entity = json.loads(part.get_payload(decode=True))
            assert entity['entitySource'] == 'facade-check'
            self.attempted.append(entity)
            if self.write_status != 201:
                return httpx.Response(self.write_status, json={'message': 'PRIVATE exported field'})
            response = {'dsEntityId': f'entity-{len(self.entities)+1}', 'dsEntityName': entity['dsEntityName'],
                        'dsEntityInfo': entity['dsEntityInfo']}
            self.entities.append(response)
            if self.timeout_after_write:
                raise httpx.ReadTimeout('ambiguous outcome', request=request)
            return httpx.Response(201, json={'payload': response})
        if path == '/data-micro-services/v2/datasets/datasetEntities/filter/23':
            name = request.url.params['dsEntityName']
            return httpx.Response(200, json={'items': [i for i in self.entities if i['dsEntityName'] == name], 'pages': 1})
        raise AssertionError(path)


class KappaWebTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.gateway = Gateway()
        self.transport = httpx.MockTransport(self.gateway.handle)
        self.settings = Settings(self.root, kappa_enabled=True, kappa_base_url='https://kappa.example.test/', kappa_dataset_id=23)
        self.app = create_app(self.settings, kappa_transport=self.transport)
        self.client = self.enterContext(TestClient(self.app, base_url='https://facades.example.test', follow_redirects=False))
        self.repo = SqliteInspections(self.root / 'inspections.sqlite3')

    def login(self, client=None, as_user='ivans'):
        client = client or self.client
        page = client.get('/login')
        csrf = self.csrf(page.text)
        response = client.post('/login', data={'csrf': csrf, 'login_id': as_user, 'password': 'PRIVATE-password'})
        return response

    @staticmethod
    def csrf(text):
        return re.search(r'name="csrf" value="([A-Za-z0-9_-]+)"', text)[1]

    def upload(self):
        card = {'address': 'Не отправлять 250', 'cadastral_number': '58:41:234567:935',
                'territory_category': 'II', 'is_heritage': 'false'}
        token = self.csrf(self.client.get('/').text)
        response = self.client.post('/inspections', data={**card, 'csrf': token},
                                    files={'file': ('private-filename.pdf', b'%PDF-1.4\nsynthetic data', 'application/pdf')})
        self.assertEqual(response.status_code, 303, response.text[:300])
        inspection = response.headers['location'].rsplit('/', 1)[-1]
        return inspection, token

    def complete_local(self, *, finalize=True):
        self.assertEqual(self.login().status_code, 303)
        iid, csrf = self.upload()
        self.repo.append_results(iid, [
            RuleResult('format', Outcome.FINDING, 'Секретная строка о формате', Evidence(2, '3.1', 'цитата', True), 'f1'),
            RuleResult('completeness', Outcome.FINDING, 'Секретное замечание', Evidence(3, 4), 'f2'),
            RuleResult('format', Outcome.NOT_CHECKED, 'Секретная строка', None, 'n1'),
            RuleResult('photo_age', Outcome.PASSED, 'текст не передаётся', Evidence(1, 0), 'p1'),
        ])
        self.repo.finish(iid, Status.PARTIAL)
        self.assertIn('name="csrf"', self.client.get(f'/inspections/{iid}').text)
        confirm = self.client.post(f'/inspections/{iid}/findings/f1',
                                   data={'csrf': csrf, 'decision': 'confirmed', 'reason': 'Закрытый комментарий'})
        reject = self.client.patch(f'/api/v1/inspections/{iid}/findings/f2', headers={'X-CSRF-Token': csrf},
                                    json={'decision': 'rejected', 'reason': 'Не отправлять на сервер Каппы'})
        self.assertEqual((confirm.status_code, reject.status_code), (303, 200))
        if finalize:
            r = self.client.post(f'/inspections/{iid}/finalize', data={'csrf': csrf})
            self.assertEqual(r.status_code, 303, r.text[:300])
        return iid, csrf

    def export(self, iid, csrf):
        return self.client.post(f'/inspections/{iid}/kappa-export', data={'csrf': csrf})

    def test_guest_login_cookie_and_protected_endpoints(self):
        for path in ('/', '/inspections/i', '/inspections/i/report', '/inspections/i/report.pdf', '/docs'):
            denied = self.client.get(path)
            self.assertEqual((denied.status_code, denied.headers['location']), (303, '/login'))
        self.assertEqual(self.client.get('/api/v1/inspections/i/pages/1/preview').status_code, 401)
        self.assertEqual(self.client.post('/api/v1/inspections').status_code, 401)
        self.assertEqual(self.client.get('/healthz').status_code, 200)
        self.assertEqual(self.client.get('/static/app.css').status_code, 200)
        login = self.login()
        self.assertEqual(login.status_code, 303)
        cookie = next(x for x in login.headers.get_list('set-cookie') if x.startswith('facade_session='))
        self.assertIn('HttpOnly', cookie)
        self.assertIn('Secure', cookie)
        self.assertIn('SameSite=lax', cookie)
        self.assertNotIn('opaque-gateway-token', str(login.headers))
        index = self.client.get('/')
        self.assertEqual(index.status_code, 200)
        self.assertNotIn('opaque-gateway-token', index.text)
        self.assertIn('no-store', index.headers['cache-control'])
        self.assertEqual(self.client.post('/logout').status_code, 403)
        self.gateway.logout_status = 503
        self.assertEqual(self.client.post('/logout', data={'csrf': self.csrf(index.text)}).status_code, 303)
        self.assertEqual(self.client.get('/api/v1/inspections/i').status_code, 401)
        self.assertIn(('DELETE', '/user-micro-services/v2/session'), self.gateway.requests)

    def test_favicon_request_does_not_invalidate_open_login_form(self):
        browser = self.enterContext(TestClient(self.app, base_url='http://127.0.0.1:18082', follow_redirects=False))
        page = browser.get('/login')
        self.assertEqual(page.status_code, 200)
        token = self.csrf(page.text)
        self.assertEqual(browser.cookies.get('facade_login_nonce'), token)
        icon = browser.get('/favicon.ico', follow_redirects=True)
        result = browser.post('/login', data={'csrf': token, 'login_id': 'ivans', 'password': 'test-password'})
        self.assertEqual(result.status_code, 303, f'Unexpected login status after favicon response {icon.status_code}')
        self.assertEqual(icon.status_code, 204)
        self.assertFalse(icon.history)
        self.assertNotIn('set-cookie', icon.headers)
        self.assertEqual(self.gateway.requests, [('POST', '/user-micro-services/v2/session/new')])

    def test_invalid_csrf_wrong_login_throttling_and_no_redirect_to_other_host(self):
        r = self.client.post('/login', data={'login_id': 'ivans', 'password': 'not-secret'})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.gateway.requests, [])
        for upstream, expected in ((401, 401), (429, 429), (307, 503), (503, 503)):
            self.gateway.login_status = upstream
            r = self.login()
            self.assertEqual(r.status_code, expected)
            self.assertNotIn('PRIVATE', r.text)
            self.assertIsNone(self.client.cookies.get('facade_session'))
        self.assertEqual(len(self.gateway.requests), 4)

    def test_login_distinguishes_live_bad_credentials_from_missing_endpoint(self):
        for upstream, body, expected in (
            (401, {'detail': 'Invalid credentials'}, 401),
            (404, {'detail': 'Wrong credential'}, 401),
            (404, {'detail': 'Not Found'}, 503),
            (404, {'detail': ['Wrong credential']}, 503),
            (503, {'detail': 'Wrong credential'}, 503),
        ):
            with self.subTest(upstream=upstream, body=body):
                self.gateway.login_status = upstream
                self.gateway.login_error = body
                r = self.login()
                self.assertEqual(r.status_code, expected)
                message = ('Неверный логин или пароль Каппы.' if expected == 401
                           else 'Не удалось подключиться к Каппе.')
                self.assertIn(message, r.text)
                self.assertIsNone(self.client.cookies.get('facade_session'))
                self.assertNotIn('PRIVATE-password', r.text)
        self.assertEqual(len(self.gateway.requests), 5)

    def test_expired_gateway_token_does_not_start_local_session(self):
        self.gateway.expiry = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        self.assertEqual(self.login().status_code, 503)
        self.assertEqual(self.client.get('/api/v1/inspections/unknown').status_code, 401)

    def test_upload_requires_csrf_and_reports_are_owner_scoped(self):
        self.login()
        self.assertEqual(self.client.post('/api/v1/inspections').status_code, 403)
        iid, csrf = self.upload()
        self.assertEqual(self.client.get(f'/api/v1/inspections/{iid}').status_code, 200)
        self.assertEqual(self.client.post(f'/api/v1/inspections/{iid}/finalize').status_code, 403)
        self.assertEqual(self.client.post(f'/inspections/{iid}/finalize', data={'csrf': csrf}).status_code, 409)
        second = self.enterContext(TestClient(self.app, base_url='https://facades.example.test', follow_redirects=False))
        self.login(second, 'nadia')
        for path in (f'/inspections/{iid}', f'/inspections/{iid}/report', f'/inspections/{iid}/report.pdf',
                     f'/api/v1/inspections/{iid}', f'/api/v1/inspections/{iid}/pages/1/preview'):
            self.assertEqual(second.get(path).status_code, 404, path)
        second_csrf = self.csrf(second.get('/').text)
        self.assertEqual(second.post(f'/inspections/{iid}/kappa-export', data={'csrf': second_csrf}).status_code, 404)
        self.assertEqual(second.post(f'/api/v1/inspections/{iid}/finalize', headers={'X-CSRF-Token': second_csrf}).status_code, 404)
        self.assertEqual(second.patch(f'/api/v1/inspections/{iid}/findings/f1', headers={'X-CSRF-Token': second_csrf},
                                      json={'decision': 'confirmed', 'reason': 'test'}).status_code, 404)
        self.assertEqual(self.repo.claim(None), iid)  # worker sees the same queue
        self.assertNotIn('owner', self.client.get(f'/api/v1/inspections/{iid}').json())

    def test_export_only_after_finalize_and_no_unapproved_fields(self):
        iid, csrf = self.complete_local(finalize=False)
        self.assertEqual(self.export(iid, csrf).status_code, 409)
        self.assertEqual(len(self.gateway.requests), 1)
        ready = self.client.post(f'/api/v1/inspections/{iid}/finalize', headers={'X-CSRF-Token': csrf})
        self.assertEqual(ready.status_code, 200)
        self.assertEqual(len(self.gateway.requests), 1)  # no automatic send
        self.assertIn('Отправить в Каппу', self.client.get(f'/inspections/{iid}/report').text)
        self.assertEqual(self.export(iid, 'invalid').status_code, 403)
        self.assertEqual(self.export(iid, csrf).status_code, 303)
        self.assertEqual(self.export(iid, csrf).status_code, 303)
        self.assertEqual(len(self.gateway.attempted), 1)
        payload, = self.gateway.attempted
        self.assertEqual(set(payload), {'dsEntityName', 'entitySource', 'collectedOn', 'labelingAlgo', 'dsEntityInfo'})
        self.assertEqual(set(payload['dsEntityInfo']), {'report_json'})
        snapshot = json.loads(payload['dsEntityInfo']['report_json'])
        self.assertEqual(set(snapshot), {'schema_version', 'inspection_id', 'ruleset_version', 'status', 'verdict', 'results'})
        self.assertEqual(snapshot['inspection_id'], iid)
        self.assertEqual(snapshot['verdict'], 'revision')
        outcomes = {(result['outcome'], result['decision']) for result in snapshot['results']}
        self.assertEqual(outcomes, {('finding', 'confirmed'), ('finding', 'rejected'), ('passed', None), ('not_checked', None)})
        self.assertIn('3.1', {entry['sheet'] for entry in snapshot['results']})
        for result in snapshot['results']:
            self.assertEqual(set(result), {'rule_id', 'page', 'sheet', 'outcome', 'decision'})
        self.assertIn('entity-1', self.client.get(f'/inspections/{iid}').text)

    def test_public_dataset_and_explicit_rejection_dont_damage_local_finalization(self):
        iid, csrf = self.complete_local()
        self.gateway.visibility = 2
        self.assertEqual(self.export(iid, csrf).status_code, 403)
        self.assertFalse(self.gateway.attempted)
        self.gateway.visibility = 1
        self.gateway.dataset_type = 1
        self.assertEqual(self.export(iid, csrf).status_code, 403)
        self.assertFalse(self.gateway.attempted)
        self.gateway.dataset_type = 5
        self.gateway.write_status = 422
        response = self.export(iid, csrf)
        self.assertEqual(response.status_code, 422)
        self.assertNotIn('PRIVATE', response.text)
        self.assertIsNotNone(self.repo.get(iid)['finalized_at'])
        self.gateway.write_status = 201
        self.assertEqual(self.export(iid, csrf).status_code, 303)
        self.assertEqual(len(self.gateway.entities), 1)

    def test_timeout_after_remote_commit_checks_status_without_reposting(self):
        iid, csrf = self.complete_local()
        self.gateway.timeout_after_write = True
        response = self.export(iid, csrf)
        self.assertEqual(response.status_code, 503)
        self.assertIn('Проверить отправку', response.text)
        self.assertEqual(self.repo.get(iid)['verdict'], 'revision')
        remote_info = self.gateway.entities[0]['dsEntityInfo']
        self.gateway.entities[0]['dsEntityInfo'] = {'report_json': 'wrong snapshot'}
        self.assertEqual(self.export(iid, csrf).status_code, 409)
        self.gateway.entities[0]['dsEntityInfo'] = remote_info
        self.assertEqual(self.export(iid, csrf).status_code, 303)
        self.assertEqual(len(self.gateway.attempted), 1)
        self.assertIn('entity-1', self.client.get(f'/inspections/{iid}').text)

    def test_legacy_rows_are_not_assigned_silently_after_login(self):
        card = ObjectCard('Старый паспорт', '50:20:12345:9', 'II', False)
        self.repo.create('legacy', card)
        self.login()
        self.assertEqual(self.client.get('/api/v1/inspections/legacy').status_code, 404)
        iid, _ = self.upload()
        disabled = self.enterContext(TestClient(create_app(Settings(self.root))))
        self.assertEqual(disabled.get('/api/v1/inspections/legacy').status_code, 200)
        self.assertEqual(disabled.get(f'/api/v1/inspections/{iid}').status_code, 404)
        with sqlite3.connect(self.repo.path) as db:
            dump = '\n'.join(db.iterdump())
        self.assertNotIn('opaque-gateway-token', dump)
        self.assertNotIn('PRIVATE-password', dump)

    def test_optional_dataset_and_https_gateway_config(self):
        for base in ('http://localhost:8060', 'https://kappa.test/console', 'https://user:pass@kappa.test', 'https://kappa.test?a=a'):
            with self.subTest(base=base), self.assertRaises(ValueError):
                Settings(self.root, kappa_enabled=True, kappa_base_url=base)
        app = create_app(Settings(self.root, kappa_enabled=True, kappa_base_url='https://kappa.example.test'),
                         kappa_transport=self.transport)
        login_only = self.enterContext(TestClient(app, base_url='https://facades.example.test', follow_redirects=False))
        self.assertEqual(self.login(login_only).status_code, 303)
        self.assertEqual(login_only.get('/').status_code, 200)
        self.assertEqual(login_only.post('/inspections/i/kappa-export').status_code, 404)

    def test_owner_can_download_pdf_without_export_controls(self):
        iid, _ = self.complete_local()
        with patch('facade_check.entrypoints.web.report_pdf.render_pdf') as render:
            render.return_value = b'%PDF-1.7\nsynthetic report'
            response = self.client.get(f'/inspections/{iid}/report.pdf')
        self.assertEqual(response.headers['content-type'], 'application/pdf')
        self.assertEqual(response.status_code, 200)
        html = render.call_args.args[0]
        self.assertNotIn('Отправить в Каппу', html)
        self.assertNotIn('name="csrf"', html)

    def test_session_revoked_by_upstream_and_login_works_again(self):
        iid, csrf = self.complete_local()
        self.gateway.write_status = 401
        response = self.export(iid, csrf)
        self.assertEqual((response.status_code, response.headers['location']), (303, '/login'))
        self.assertEqual(self.client.get(f'/api/v1/inspections/{iid}').status_code, 401)
        self.gateway.write_status = 201
        self.assertEqual(self.login().status_code, 303)
        new_csrf = self.csrf(self.client.get('/').text)
        self.assertNotEqual(new_csrf, csrf)
        self.assertEqual(self.export(iid, new_csrf).status_code, 303)

    def test_mixed_sheet_identifiers_in_results_do_not_break_review_or_export(self):
        self.login()
        iid, csrf = self.upload()
        self.repo.append_results(iid, [
            RuleResult('format', Outcome.PASSED, 'A', Evidence(1, 7)),
            RuleResult('format', Outcome.PASSED, 'B', Evidence(1, '7.10')),
        ])
        self.repo.finish(iid, Status.PARTIAL)
        self.assertEqual(self.client.post(f'/inspections/{iid}/finalize', data={'csrf': csrf}).status_code, 303)
        self.assertEqual(self.export(iid, csrf).status_code, 303)
        data = json.loads(self.gateway.attempted[0]['dsEntityInfo']['report_json'])
        self.assertEqual([r['sheet'] for r in data['results']], [7, '7.10'])

    def test_plain_http_login_allowed_only_on_loopback(self):
        public = self.enterContext(TestClient(self.app, base_url='http://facades.example.test', follow_redirects=False))
        self.assertEqual(public.get('/login').status_code, 400)
        loopback = self.enterContext(TestClient(self.app, base_url='http://127.0.0.1:8000', follow_redirects=False))
        self.assertEqual(self.login(loopback).status_code, 303)
        self.assertEqual(loopback.get('/').status_code, 200)
