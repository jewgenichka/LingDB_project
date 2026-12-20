import json
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import db
import moderation
from gigachat_client import GigaChatClient, GigaChatError
from ai_search_service import (
    AISearchError,
    AISearchService,
    _json_object,
    validate_ai_search_request,
)


class JsonAndRequestValidationTests(unittest.TestCase):
    def test_json_object_accepts_fenced_json(self):
        self.assertEqual(_json_object('```json\n{"ok": true}\n```'), {"ok": True})

    def test_json_object_rejects_invalid_content(self):
        with self.assertRaises(AISearchError):
            _json_object("not json")

    def test_request_requires_text_and_positive_user_id(self):
        self.assertEqual(
            validate_ai_search_request({"text": "  поиск  ", "user_id": "123"}),
            ("поиск", 123),
        )
        for payload in (
            {"text": "поиск"},
            {"text": "поиск", "user_id": 0},
            {"text": "поиск", "user_id": True},
            {"text": "поиск", "user_id": 123.4},
            {"text": " " , "user_id": 123},
            {"text": "x" * 4001, "user_id": 123},
            ["поиск", 123],
        ):
            with self.subTest(payload=str(payload)[:50]), self.assertRaises(ValueError):
                validate_ai_search_request(payload)

    def test_ranked_results_reject_ids_not_in_shortlist(self):
        candidates = [{"id": 5, "title": "Задача", "score": 2}]
        result = AISearchService._validated_ranked_results(
            {"results": [{"id": 999}, {"id": 5}, {"id": 5}]}, candidates, limit=5
        )
        self.assertEqual([item["id"] for item in result], [5])


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def complete(self, prompt, **kwargs):
        self.calls.append((prompt, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class FakeHTTPResponse:
    def __init__(self, status, payload=None, headers=None):
        self.status = status
        self.payload = payload
        self.headers = headers or {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return False

    async def json(self, content_type=None):
        return self.payload


class FakeHTTPSession:
    def __init__(self, response):
        self.response = response

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return False

    def post(self, *args, **kwargs):
        return self.response


class GigaChatRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_retries_http_429_then_returns_successful_json(self):
        responses = [
            FakeHTTPResponse(429, headers={"Retry-After": "0"}),
            FakeHTTPResponse(200, payload={"ok": True}),
        ]
        client = GigaChatClient("test-key")

        with patch(
            "gigachat_client.aiohttp.ClientSession",
            side_effect=lambda **kwargs: FakeHTTPSession(responses.pop(0)),
        ), patch("gigachat_client.asyncio.sleep", new_callable=AsyncMock) as sleep:
            result = await client._post_json(
                "https://example.invalid/",
                {},
                timeout=None,
                error_context="test endpoint",
            )

        self.assertEqual(result, {"ok": True})
        sleep.assert_awaited_once_with(0.0)

    async def test_non_retryable_http_status_is_preserved(self):
        client = GigaChatClient("test-key")
        with patch(
            "gigachat_client.aiohttp.ClientSession",
            return_value=FakeHTTPSession(FakeHTTPResponse(401)),
        ):
            with self.assertRaises(GigaChatError) as raised:
                await client._post_json(
                    "https://example.invalid/",
                    {},
                    timeout=None,
                    error_context="test endpoint",
                )

        self.assertEqual(raised.exception.status_code, 401)


class AISearchServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_single_search_falls_back_to_shortlist_on_hallucinated_id(self):
        client = FakeClient([
            json.dumps({"suspicious": False, "params": {}, "keywords": ["коза"]}),
            json.dumps({"results": [{"id": 999, "description": "вымышленная задача"}]}),
            json.dumps({"descriptions": [{"id": 17, "description": "Краткое описание задачи про козу."}]}),
        ])
        service = AISearchService(client)
        candidate = {"id": 17, "title": "Задача про козу", "score": 3, "task_text": "..."}
        with patch("ai_search_service.ai_search_candidates", return_value=[candidate]):
            result = await service.search("задача про козу")
        self.assertEqual([item["id"] for item in result["results"]], [17])
        self.assertIn("id: 17", result["text"])
        self.assertIn("Краткое описание задачи про козу.", result["text"])

    async def test_single_search_uses_condition_excerpt_if_description_call_fails(self):
        client = FakeClient([
            json.dumps({"suspicious": False, "params": {}, "keywords": []}),
            json.dumps({"results": [{"id": 17}]}),
            RuntimeError("summary unavailable"),
        ])
        service = AISearchService(client)
        candidate = {
            "id": 17,
            "title": "Задача про закономерность",
            "score": 3,
            "task_text": "Найдите закономерность в приведённых языковых данных.",
        }
        with patch("ai_search_service.ai_search_candidates", return_value=[candidate]):
            result = await service.search("задача про закономерность")
        self.assertTrue(result["results"][0]["description"].startswith("Условие:"))
        self.assertIn("Найдите закономерность", result["text"])

    async def test_task_set_fills_empty_group_without_duplicate_ids(self):
        requirements = ["одушевлённость", "дефектные парадигмы"]
        client = FakeClient([
            json.dumps({"suspicious": False, "requirements": requirements}),
            json.dumps({"assignments": [
                {"requirement": requirements[0], "tasks": [{"id": 1, "description": "первая"}]},
                {"requirement": requirements[1], "tasks": [{"id": 1}, {"id": 999}]},
            ]}),
            json.dumps({"descriptions": [{"id": 2, "description": "Краткое описание второй задачи."}]}),
        ])
        service = AISearchService(client)
        task1 = {"id": 1, "title": "Задача 1", "score": 4}
        task2 = {"id": 2, "title": "Задача 2", "score": 3}

        def candidates_for(requirement, params=None, top_n=30):
            return [task1, task2] if requirement == requirements[0] else [task1, task2]

        with patch("ai_search_service.ai_search_candidates", side_effect=candidates_for):
            result = await service.build_task_set("нужен набор задач")
        self.assertEqual(len(result["assignments"]), 2)
        chosen = [task["id"] for group in result["assignments"] for task in group["tasks"]]
        self.assertEqual(chosen, [1, 2])
        self.assertEqual(len(chosen), len(set(chosen)))
        task2 = next(
            task for group in result["assignments"] for task in group["tasks"]
            if task["id"] == 2
        )
        self.assertEqual(
            task2["description"],
            "Краткое описание второй задачи.",
        )

    async def test_suspicious_single_search_returns_without_database_lookup(self):
        client = FakeClient([
            json.dumps({"suspicious": True, "reason": "spam", "params": {}, "keywords": []})
        ])
        service = AISearchService(client)
        with patch("ai_search_service.ai_search_candidates") as lookup:
            result = await service.search("spam query")
        lookup.assert_not_called()
        self.assertTrue(result["suspicious"])
        self.assertEqual(result["results"], [])


class SqliteShortlistTests(unittest.TestCase):
    def test_only_approved_lexical_matches_are_returned(self):
        with tempfile.TemporaryDirectory() as directory:
            database_path = os.path.join(directory, "tasks.sqlite3")
            with patch.object(db, "DB", database_path):
                db.init_db()
                with sqlite3.connect(database_path) as conn:
                    conn.execute(
                        "INSERT INTO tasks(sender_id,title,task_text,tags,status) VALUES(?,?,?,?,?)",
                        (1, "Козочка", "В задаче есть суахили", "лексика", "approved"),
                    )
                    conn.execute(
                        "INSERT INTO tasks(sender_id,title,task_text,status) VALUES(?,?,?,?)",
                        (2, "Козочка pending", "суахили", "pending"),
                    )
                    conn.execute(
                        "INSERT INTO tasks(sender_id,title,task_text,status) VALUES(?,?,?,?)",
                        (3, "Геометрия", "треугольник", "approved"),
                    )
                results = db.ai_search_candidates("козочка суахили", top_n=10)
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0]["title"], "Козочка")
            self.assertGreater(results[0]["score"], 0)


class ModerationTests(unittest.TestCase):
    def test_bans_and_reports_persist_in_sqlite(self):
        with tempfile.TemporaryDirectory() as directory:
            database_path = os.path.join(directory, "moderation.sqlite3")
            with patch.object(moderation, "DB", database_path):
                moderation.ensure_moderation_tables()
                self.assertFalse(moderation.is_banned(123))
                self.assertTrue(moderation.add_ban(123, "test reason", 456))
                self.assertFalse(moderation.add_ban(123, "duplicate", 456))
                self.assertTrue(moderation.is_banned(123))
                moderation.record_suspicious_query(123, "suspicious question", "spam")
                with sqlite3.connect(database_path) as conn:
                    row = conn.execute(
                        "SELECT user_id, query_excerpt, reason FROM ai_search_reports"
                    ).fetchone()
                self.assertEqual(row, (123, "suspicious question", "spam"))
                self.assertTrue(moderation.remove_ban(123))
                self.assertFalse(moderation.is_banned(123))


if __name__ == "__main__":
    unittest.main()
