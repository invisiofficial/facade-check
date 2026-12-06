import asyncio
from collections import Counter
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import httpx
from PIL import Image

from facade_check.adapters.files import LocalArtifacts
from facade_check.adapters.sqlite import SqliteInspections
from facade_check.adapters.vision import OpenAIVision
from facade_check.application.inspection import RunInspection
from facade_check.application.ports import VisionError
from facade_check.application.submission import SubmitInspection
from facade_check.domain.models import ObjectCard, PageGeometry, PageText, Word


class SyntheticPdf:
    def __init__(self):
        self.renders = Counter()
        self.labels = ('Лист 1. Общие данные', 'Лист 18. Фотофиксация', 'Лист 19. 3D-визуализация')

    async def geometry(self, path):
        return tuple(PageGeometry(i, 420, 297) for i in range(1, 4))

    async def text(self, path):
        return {i: PageText(label, (Word(label, 50, 50, 200, 62),), 1191, 842)
                for i, label in enumerate(self.labels, 1)}

    async def render(self, path, page, output):
        self.renders[page] += 1
        output.parent.mkdir(parents=True, exist_ok=True)
        with Image.new('RGB', (16, 12), 'white') as image:
            image.save(output, 'JPEG')


def reply(content):
    return httpx.Response(200, json={'choices': [{'message': {'content': content}}]})


class VisionPipelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_typed_observations_and_preview_reuse(self):
        counts = Counter()

        def handle(request):
            payload = json.loads(request.content)['messages'][0]['content']
            prompt = payload[0]['text']
            self.assertTrue(payload[1]['image_url']['url'].startswith('data:image/jpeg;base64,'))
            if 'building_red_outline' in prompt:
                observed = {'site_map': 'present', 'building_red_outline': 'unknown'}
            elif 'front_photo' in prompt:
                observed = dict.fromkeys(('front_photo', 'courtyard_photo', 'side_photo', 'roof_photo', 'street_captions'), 'present')
                observed['roof_photo'] = 'absent'
            elif 'four_render_views' in prompt:
                observed = {'four_render_views': 'absent'}
            elif 'signature cells' in prompt:
                observed = {'performed': 'visible', 'checked': 'empty', 'detail': 'Отметка видна в одной строке.'}
            else:
                observed = {'kind': 'photo', 'detail': 'Фотография, а не рисунок.'}
            counts[tuple(observed)] += 1
            return reply(json.dumps(observed))

        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = SqliteInspections(base / 'db'); repo.initialize()
            artifacts = LocalArtifacts(base / 'files')
            iid = SubmitInspection(repo, artifacts, 50_000_000).execute(
                ObjectCard('ул. Садовая, 9', '54:35:101:9', 'II', False), BytesIO(b'%PDF-1.4\n'))
            repo.claim('synthetic-vision')
            pdf = SyntheticPdf()
            async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
                await RunInspection(repo, artifacts, pdf, OpenAIVision(client, 'https://llm.invalid/v1', 'test')).execute(iid)
            result = repo.get(iid)
        self.assertIsNone(result['error'])
        self.assertEqual(pdf.renders, {1: 1, 2: 1, 3: 1})
        self.assertEqual(sum(counts.values()), 4)
        for rule, sheet, outcome in [('situation_outline', 1, 'not_checked'), ('stamp_signatures', 1, 'finding'),
                                      ('sheet_picture_fields', 18, 'finding'), ('sheet_picture_fields', 19, 'finding')]:
            self.assertTrue(any(r['rule_id'] == rule and r['evidence']['sheet'] == sheet and
                                r['outcome'] == outcome and r['evidence']['preview'] for r in result['results']))

    async def _run(self, pdf, handle, *, deadline=115):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = SqliteInspections(base / 'db'); repo.initialize()
            artifacts = LocalArtifacts(base / 'files')
            iid = SubmitInspection(repo, artifacts, 50_000_000).execute(
                ObjectCard('ул. Садовая, 9', '54:35:101:9', 'II', False), BytesIO(b'%PDF-1.4\n'))
            repo.claim('synthetic-vision')
            async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
                await RunInspection(repo, artifacts, pdf, OpenAIVision(client, 'https://llm.invalid/v1', 'test'),
                                    deadline=deadline).execute(iid)
            return repo.get(iid)

    async def test_mismatched_sheet_does_not_duplicate_findings_or_call_model(self):
        pdf = SyntheticPdf()
        pdf.labels = ('Лист 18. Фотофиксация', 'Лист 19. Фотофиксация', 'Лист 20. Фотофиксация')

        def handle(request):
            prompt = json.loads(request.content)['messages'][0]['content'][0]['text']
            self.assertIn('front_photo', prompt)
            fields = ('front_photo', 'courtyard_photo', 'side_photo', 'roof_photo', 'street_captions')
            return reply(json.dumps(dict.fromkeys(fields, 'present')))

        result = await self._run(pdf, handle)
        self.assertIsNone(result['error'])
        self.assertEqual(result['ruleset_version'], 'reglament-7')
        self.assertFalse({'raster_quality', 'color_difference', 'address_placement', 'local_change'} &
                         {r['rule_id'] for r in result['results']})
        findings = [r for r in result['results'] if r['outcome'] == 'finding' and
                    (r['evidence'] or {}).get('sheet') == 19]
        self.assertEqual([r['rule_id'] for r in findings], ['completeness'])
        self.assertTrue(findings[0]['evidence']['preview'])
        self.assertEqual(pdf.renders, {1: 1, 2: 1})

    async def test_right_hand_symbols_can_be_present_absent_or_unclear(self):
        for observation, outcome in [('present', 'passed'), ('absent', 'finding'), ('unknown', 'not_checked')]:
            with self.subTest(observation=observation):
                pdf = SyntheticPdf()
                pdf.labels = ('Лист 17. Ведомость перспективных информационных конструкций',
                              'Лист 19. Фотофиксация', 'Лист 20. Фотофиксация')

                def handle(request):
                    prompt = json.loads(request.content)['messages'][0]['content'][0]['text']
                    self.assertIn('to the right of the construction tables', prompt)
                    self.assertIn('no separate legend heading is required', prompt)
                    return reply(json.dumps({'construction_symbol_legend': observation}))

                data = await self._run(pdf, handle)
                self.assertEqual([(r['outcome'], r['evidence']['page'], r['evidence']['preview'])
                                  for r in data['results'] if r['rule_id'] == 'drawing_fields'], [(outcome, 1, True)])

    async def test_film_fallback_reports_once_and_only_on_the_relevant_sheet(self):
        pdf = SyntheticPdf()
        pdf.labels = ('Лист 11. Схема перспективного размещения',
                      'Лист 12. Схема перспективного размещения\n'
                      'Декоративная плёнка на поверхности остекления — запрещена.',
                      'Лист 13. Схема перспективного размещения')
        for observed, expected in (('absent', 'finding'), ('present', 'passed'),
                                   ('unknown', 'not_checked'), ('unavailable', 'not_checked')):
            with self.subTest(observed=observed):
                pdf.renders.clear()

                def handle(request):
                    prompt = json.loads(request.content)['messages'][0]['content'][0]['text']
                    self.assertIn('film_prohibition_note', prompt)
                    self.assertIn('Use absent only if', prompt)
                    if observed == 'unavailable':
                        return httpx.Response(403)
                    return reply(json.dumps({'film_prohibition_note': observed}))

                item = await self._run(pdf, handle)
                self.assertIsNone(item['error'])
                rows = sorted((r['evidence']['sheet'], r['outcome'], r['evidence']['preview'])
                              for r in item['results'] if r['rule_id'] == 'decorative_film')
                self.assertEqual(rows, [(11, expected, True), (12, 'passed', False), (13, expected, True)])
                self.assertEqual(pdf.renders, {1: 1, 3: 1})

    async def test_film_does_not_consume_regular_visual_budget(self):
        pdf = SyntheticPdf()
        pdf.labels = ('Лист 11. Схема перспективного размещения',
                      'Лист 17. Ведомость перспективных информационных конструкций',
                      'Лист 18. Фотофиксация')
        completed = set()

        async def handle(request):
            prompt = json.loads(request.content)['messages'][0]['content'][0]['text']
            if 'film_prohibition_note' in prompt:
                self.assertEqual(completed, {'17', '18'})
                return reply('{"film_prohibition_note": "unknown"}')
            if 'construction_symbol_legend' in prompt:
                await asyncio.sleep(.05)
                completed.add('17')
                return reply('{"construction_symbol_legend": "present"}')
            self.assertIn('front_photo', prompt)
            await asyncio.sleep(.1)
            completed.add('18')
            return reply(json.dumps(dict.fromkeys(('front_photo', 'courtyard_photo', 'side_photo',
                                                    'roof_photo', 'street_captions'), 'present')))

        result = await self._run(pdf, handle)
        self.assertIsNone(result['error'])
        rows = [row for row in result['results'] if row['rule_id'] == 'decorative_film']
        self.assertEqual([row['outcome'] for row in rows], ['not_checked'])
        self.assertEqual(rows[0]['evidence']['quote'], 'film_prohibition_note: unknown')

    async def test_visual_deadline_keeps_per_request_diagnostics_and_static_results(self):
        async def handle(_):
            await asyncio.sleep(5)
            raise AssertionError('request must have timed out')

        result = await self._run(SyntheticPdf(), handle, deadline=3.0)
        self.assertIsNone(result['error'])
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(sum('общий срок прогона' in r['message'] for r in result['results']), 4)
        self.assertEqual(sum(r['rule_id'] == 'format' for r in result['results']), 3)

    async def test_invalid_encoding_or_unicode_does_not_break_other_results(self):
        for mode in ('encoding', 'surrogate'):
            with self.subTest(mode=mode):
                def handle(request):
                    prompt = json.loads(request.content)['messages'][0]['content'][0]['text']
                    if 'signature cells' in prompt:
                        if mode == 'encoding':
                            return httpx.Response(200, content=b'not gzip', headers={'Content-Encoding': 'gzip'})
                        return reply(json.dumps({'performed': 'empty', 'checked': 'empty', 'detail': '\ud800'}))
                    if 'site_map' in prompt:
                        fields = ('site_map', 'building_red_outline')
                    elif 'front_photo' in prompt:
                        fields = ('front_photo', 'courtyard_photo', 'side_photo', 'roof_photo', 'street_captions')
                    else:
                        fields = ('four_render_views',)
                    return reply(json.dumps(dict.fromkeys(fields, 'present')))

                data = await self._run(SyntheticPdf(), handle)
                self.assertIsNone(data['error'])
                rows = [row for row in data['results'] if row['rule_id'] == 'stamp_signatures']
                self.assertEqual([row['outcome'] for row in rows], ['not_checked'])
                self.assertEqual(sum(r['outcome'] == 'passed' and r['rule_id'] == 'sheet_picture_fields'
                                     for r in data['results']), 6)

    async def test_preview_io_error_is_local_to_one_page(self):
        class PdfWithIoError(SyntheticPdf):
            async def render(self, path, page, output):
                if page == 2:
                    raise OSError('Preview storage unavailable')
                await super().render(path, page, output)

        def handle(request):
            prompt = json.loads(request.content)['messages'][0]['content'][0]['text']
            if 'signature cells' in prompt:
                return reply('{"performed":"visible","checked":"visible","detail":"Видны отметки."}')
            if 'site_map' in prompt:
                return reply('{"site_map":"present","building_red_outline":"present"}')
            self.assertIn('four_render_views', prompt)
            return reply('{"four_render_views":"present"}')

        data = await self._run(PdfWithIoError(), handle)
        self.assertIsNone(data['error'])
        pictures = [r['outcome'] for r in data['results'] if r['rule_id'] == 'sheet_picture_fields']
        self.assertEqual(pictures, ['not_checked', 'passed'])

    async def test_native_wrong_kind_does_not_trigger_unrelated_drawing_rules(self):
        pdf = SyntheticPdf()
        pdf.labels = ('Лист 2. Ведомость перспективной отделки', 'Лист 19. Фотофиксация', 'Лист 20. Фотофиксация')
        data = await self._run(pdf, lambda request: self.fail('No visual call is expected'))
        self.assertIsNone(data['error'])
        self.assertFalse(any(r['rule_id'] == 'drawing_fields' for r in data['results']))
        self.assertTrue(any(r['rule_id'] == 'completeness' and r['evidence']['sheet'] == 2
                            and r['outcome'] == 'finding' for r in data['results']))

    async def test_reject_duplicate_and_non_observation_values(self):
        for body in ('{"element":"present","element":"absent"}', '{"element":"compliant"}', '{"extra":"absent"}'):
            with self.subTest(body=body), TemporaryDirectory() as tmp:
                image = Path(tmp) / 'preview.jpg'
                image.write_bytes(b'jpeg')
                async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: reply(body))) as client:
                    adapter = OpenAIVision(client, 'https://llm.invalid/v1', 'test')
                    with self.assertRaises(VisionError):
                        await adapter.observe(image, 'Inspect the figure.', ('element',))
