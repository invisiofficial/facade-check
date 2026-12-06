from __future__ import annotations

import asyncio
import base64
import json
import tempfile
import unittest
from pathlib import Path

import httpx

from facade_check.adapters.vision import OpenAIVision
from facade_check.application.ports import VisionError
from facade_check.domain.models import Outcome, PageFacts, PageGeometry, StampObservation, VisualObservation
from facade_check.rules.visual import evaluate_stamp, evaluate_visual

# Minimal valid JPEG SOI + APP0 + EOI bytes
TMP_JPEG_BYTES = (
    b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
)


def _openai_payload(content: object) -> dict:
    return {
        "id": "chatcmpl-test",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
    }


class OpenAIVisionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.image_path = Path(self._tmp.name) / "page_18.jpg"
        self.image_path.write_bytes(TMP_JPEG_BYTES)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    async def test_stamp_prompt_and_signature_result(self):
        def handler(request):
            content = json.loads(request.content)['messages'][0]['content']
            self.assertIn('A printed name', content[0]['text'])
            self.assertIn('show only the relevant rows', content[0]['text'])
            self.assertTrue(content[1]['image_url']['url'].startswith('data:image/jpeg;base64,'))
            return httpx.Response(200, json=_openai_payload(json.dumps({
                'performed': 'empty', 'checked': 'unknown', 'detail': 'Одно поле пустое, второе не читается.',
            })))

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            adapter = OpenAIVision(client, 'https://llm.invalid/v1', 'vision-model')
            observation = await adapter.read_stamp(self.image_path)
        self.assertIsInstance(observation, StampObservation)
        results = evaluate_stamp(PageFacts(PageGeometry(2, 420, 297), None, 1), observation)
        self.assertEqual([r.outcome for r in results], [Outcome.FINDING, Outcome.NOT_CHECKED])
        self.assertTrue(all(r.evidence.preview and r.evidence.source == 'vision' for r in results))

    async def test_request_endpoint_auth_model_and_data_uri(self) -> None:
        captured: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return httpx.Response(
                200,
                json=_openai_payload(
                    json.dumps(
                        {
                            "kind": "photo",
                            "detail": "Фотография существующего фасада здания.",
                        }
                    )
                ),
            )

        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            adapter = OpenAIVision(
                client=client,
                base_url="https://llm.invalid/v1/",
                model="vision-model-test",
                api_key="secret-token-123",
                deadline=5.0,
            )
            obs = await adapter.classify(self.image_path)

        self.assertEqual(
            obs,
            VisualObservation("photo", "Фотография существующего фасада здания."),
        )
        self.assertEqual(len(captured), 1)
        req = captured[0]
        self.assertEqual(req.method, "POST")
        self.assertEqual(str(req.url), "https://llm.invalid/v1/chat/completions")
        self.assertEqual(req.headers.get("authorization"), "Bearer secret-token-123")

        body = json.loads(req.content)
        self.assertEqual(body["model"], "vision-model-test")
        self.assertEqual(body["temperature"], 0)
        self.assertEqual(body["max_tokens"], 256)
        self.assertEqual(len(body["messages"]), 1)
        msg = body["messages"][0]
        self.assertEqual(msg["role"], "user")
        content_parts = msg["content"]
        self.assertEqual(content_parts[0]["type"], "text")
        self.assertEqual(content_parts[1]["type"], "image_url")
        expected_b64 = base64.b64encode(TMP_JPEG_BYTES).decode("ascii")
        self.assertEqual(
            content_parts[1]["image_url"]["url"],
            f"data:image/jpeg;base64,{expected_b64}",
        )

    async def test_omits_auth_header_when_api_key_empty_and_strips_fences(self) -> None:
        captured: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            fenced = '```json\n{"kind": "render", "detail": "Трёхмерная визуализация фасада."}\n```'
            return httpx.Response(200, json=_openai_payload(fenced))

        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            adapter = OpenAIVision(
                client=client,
                base_url="https://llm.invalid/v1",
                model="vision-model-test",
                api_key="",
                deadline=5.0,
            )
            obs = await adapter.classify(self.image_path)

        self.assertEqual(
            obs,
            VisualObservation("render", "Трёхмерная визуализация фасада."),
        )
        self.assertNotIn("authorization", captured[0].headers)

    async def test_json_mode_typed_content_and_one_unambiguous_fence(self):
        def handle(request):
            self.assertEqual(json.loads(request.content)['response_format'], {'type': 'json_object'})
            value = 'Результат:\r\n```JSON \r\n{"kind":"photo","detail":"Фото."}\r\n```'
            return httpx.Response(200, json=_openai_payload([{'type': 'text', 'text': value}]))

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            adapter = OpenAIVision(client, 'https://llm.invalid/v1', 'vision-model', json_mode=True)
            self.assertEqual(await adapter.classify(self.image_path), VisualObservation('photo', 'Фото.'))

    async def test_explicit_truncation_retries_once_without_using_partial_observation(self):
        for recovers in (False, True):
            max_tokens = []

            def handle(request):
                max_tokens.append(json.loads(request.content)['max_tokens'])
                payload = _openai_payload('{"kind":"photo","detail":"Фото."}')
                if len(max_tokens) == 1 or not recovers:
                    payload['choices'][0]['finish_reason'] = 'length'
                return httpx.Response(200, json=payload)

            async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
                adapter = OpenAIVision(client, 'https://llm.invalid/v1', 'vision-model')
                if recovers:
                    self.assertEqual((await adapter.classify(self.image_path)).kind, 'photo')
                else:
                    with self.assertRaisesRegex(VisionError, 'лимиту токенов'):
                        await adapter.classify(self.image_path)
            self.assertEqual(max_tokens, [256, 1024])

    async def test_retries_on_429_and_503_then_succeeds(self) -> None:
        for transient_status in (429, 503):
            with self.subTest(status=transient_status):
                attempts = 0

                def handler(request: httpx.Request, status: int = transient_status) -> httpx.Response:
                    nonlocal attempts
                    attempts += 1
                    if attempts == 1:
                        return httpx.Response(status, json={"error": "try again"})
                    return httpx.Response(
                        200,
                        json=_openai_payload(
                            json.dumps(
                                {
                                    "kind": "drawing",
                                    "detail": "Чертёж главного фасада с отметками.",
                                }
                            )
                        ),
                    )

                transport = httpx.MockTransport(handler)
                async with httpx.AsyncClient(transport=transport) as client:
                    adapter = OpenAIVision(
                        client=client,
                        base_url="https://llm.invalid/v1",
                        model="vision-model-test",
                        api_key="k",
                        deadline=5.0,
                    )
                    obs = await adapter.classify(self.image_path)

                self.assertEqual(attempts, 2)
                self.assertEqual(obs.kind, "drawing")

    async def test_503_exhausts_retry_and_raises(self) -> None:
        attempts = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            return httpx.Response(503, json={"error": "unavailable"})

        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            adapter = OpenAIVision(
                client=client,
                base_url="https://llm.invalid/v1",
                model="vision-model-test",
                api_key="k",
                deadline=5.0,
            )
            with self.assertRaises(VisionError) as ctx:
                await adapter.classify(self.image_path)

        self.assertEqual(attempts, 2)
        self.assertIn("503", str(ctx.exception))

    async def test_401_does_not_retry(self) -> None:
        attempts = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            return httpx.Response(401, json={"error": "invalid api key"})

        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            adapter = OpenAIVision(
                client=client,
                base_url="https://llm.invalid/v1",
                model="vision-model-test",
                api_key="bad-key",
                deadline=5.0,
            )
            with self.assertRaises(VisionError) as ctx:
                await adapter.classify(self.image_path)

        self.assertEqual(attempts, 1)
        self.assertIn("401", str(ctx.exception))

    async def test_rejected_schemas_raise_without_retry(self) -> None:
        bad_bodies: list[tuple[str, dict]] = [
            ("missing_detail", _openai_payload(json.dumps({"kind": "photo"}))),
            (
                "extra_key",
                _openai_payload(
                    json.dumps({"kind": "photo", "detail": "Ок.", "confidence": 0.9})
                ),
            ),
            (
                "unknown_kind",
                _openai_payload(json.dumps({"kind": "blueprint", "detail": "Схема."})),
            ),
            (
                "empty_detail",
                _openai_payload(json.dumps({"kind": "photo", "detail": "   "})),
            ),
            (
                "too_long_detail",
                _openai_payload(json.dumps({"kind": "photo", "detail": "а" * 501})),
            ),
            ("not_json", _openai_payload("not a json response")),
            ("two_json_blocks", _openai_payload('```json\n{"kind":"photo","detail":"Фото."}\n```\n'
                                              '```json\n{"kind":"render","detail":"Вид."}\n```')),
            ("non_string_content", _openai_payload(["unexpected", "list"])),
            ("missing_choices", {"choices": []}),
        ]

        for label, payload in bad_bodies:
            with self.subTest(case=label):
                attempts = 0

                def handler(request: httpx.Request, body: dict = payload) -> httpx.Response:
                    nonlocal attempts
                    attempts += 1
                    return httpx.Response(200, json=body)

                transport = httpx.MockTransport(handler)
                async with httpx.AsyncClient(transport=transport) as client:
                    adapter = OpenAIVision(
                        client=client,
                        base_url="https://llm.invalid/v1",
                        model="vision-model-test",
                        api_key="k",
                        deadline=5.0,
                    )
                    with self.assertRaises(VisionError):
                        await adapter.classify(self.image_path)

                self.assertEqual(attempts, 1)

    async def test_transport_error_retries_then_fails_and_deadline_enforced(self) -> None:
        # TransportError triggers one retry, then raises VisionError
        attempts = 0

        def error_handler(request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            raise httpx.ConnectError("connection refused", request=request)

        transport = httpx.MockTransport(error_handler)
        async with httpx.AsyncClient(transport=transport) as client:
            adapter = OpenAIVision(
                client=client,
                base_url="https://llm.invalid/v1",
                model="vision-model-test",
                api_key="k",
                deadline=5.0,
            )
            with self.assertRaises(VisionError):
                await adapter.classify(self.image_path)

        self.assertEqual(attempts, 2)

        # Overall deadline cancels slow transport request
        async def slow_handler(request: httpx.Request) -> httpx.Response:
            await asyncio.sleep(0.5)
            return httpx.Response(200, json=_openai_payload('{"kind":"photo","detail":"Ок"}'))

        slow_transport = httpx.MockTransport(slow_handler)
        async with httpx.AsyncClient(transport=slow_transport) as client:
            adapter = OpenAIVision(
                client=client,
                base_url="https://llm.invalid/v1",
                model="vision-model-test",
                api_key="k",
                deadline=0.05,
            )
            with self.assertRaises(VisionError) as ctx:
                await adapter.classify(self.image_path)

        self.assertIn("вовремя", str(ctx.exception))


class VisualRuleTests(unittest.TestCase):
    def test_evaluate_visual_known_and_uncertain_kinds(self) -> None:
        page18 = PageFacts(PageGeometry(number=18, width_mm=420.0, height_mm=297.0), None, sheet=18)
        page19 = PageFacts(PageGeometry(number=19, width_mm=420.0, height_mm=297.0), None, sheet=19)

        res_photo = evaluate_visual(page18, 18, VisualObservation("photo", "Фото фасада."))
        self.assertEqual(res_photo.rule_id, "visual")
        self.assertEqual(res_photo.outcome, Outcome.PASSED)
        self.assertIsNotNone(res_photo.evidence)
        self.assertEqual(res_photo.evidence.page, 18)
        self.assertEqual(res_photo.evidence.sheet, 18)
        self.assertEqual(res_photo.evidence.quote, "Фото фасада.")
        self.assertTrue(res_photo.evidence.preview)

        res_mismatch = evaluate_visual(page18, 18, VisualObservation("render", "3D модель."))
        self.assertEqual(res_mismatch.outcome, Outcome.FINDING)

        res_render = evaluate_visual(page19, 19, VisualObservation("render", "3D-визуализация."))
        self.assertEqual(res_render.outcome, Outcome.PASSED)

        res_drawing_on_19 = evaluate_visual(page19, 19, VisualObservation("drawing", "Чертёж."))
        self.assertEqual(res_drawing_on_19.outcome, Outcome.FINDING)

        for uncertain in ("unknown", "mixed", "other"):
            with self.subTest(kind=uncertain):
                res = evaluate_visual(page18, 18, VisualObservation(uncertain, "Неясное изображение."))
                self.assertEqual(res.outcome, Outcome.NOT_CHECKED)


if __name__ == "__main__":
    unittest.main()
