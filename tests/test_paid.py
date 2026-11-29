from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from threading import Event
from unittest.mock import Mock, patch

from server.paid import MODEL, Budget, PaidError, RouterAIClient, http_json


METADATA = {"data": {"id": MODEL, "endpoints": [{
    "provider_name": "Decart", "tag": "decart", "status": 0, "context_length": 1048576,
    "max_completion_tokens": 1048576, "supported_parameters": ["max_tokens", "reasoning", "response_format"],
    "pricing": {"prompt": 0.0001326, "completion": 0.0006631, "input_cache_read": 0.00001326},
    "pricing_units": {"prompt": "token", "completion": "token", "input_cache_read": "token"},
}]}}
MESSAGES = [{"role": "user", "content": "Клиент просит оставить заявку."}]


def completion(cost=0.001, completion_tokens=20):
    return {"id": "generation-test", "choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
            "usage": {"cost": cost, "prompt_tokens": 25, "completion_tokens": completion_tokens,
                      "completion_tokens_details": {"reasoning_tokens": 9}}}


class BudgetTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "ledger.sqlite"
        self.posted = []
        self.budget = Budget(self.path, max_calls=3)
        self.response = completion()
        self.client = RouterAIClient(self.budget, "unit-test-key", datetime.now(timezone.utc) + timedelta(minutes=1),
                                     500, self.transport)

    def transport(self, path, body, key, timeout):
        if body is None:
            self.assertEqual(path, f"/models/{MODEL}/endpoints")
            self.assertIsNone(key)
            return METADATA
        self.assertEqual(path, "/chat/completions")
        self.assertEqual(body["provider"], {"only": ["decart"], "order": ["decart"], "allow_fallbacks": False})
        self.assertEqual(body["max_tokens"], 60)
        self.assertFalse(body["stream"])
        self.posted.append(body)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response

    def call(self, task, stage="baseline", messages=MESSAGES, run_id="unit"):
        return self.client.complete(messages=messages, run_id=run_id, stage=stage, task_id=task, max_tokens=60)

    def test_gate_before_creating_ledger(self):
        with patch.dict("os.environ", {"RUN_APPROVED": "0"}, clear=True):
            with self.assertRaisesRegex(PaidError, "disabled"):
                RouterAIClient.from_env(self.path.parent / "disabled.sqlite")
        self.assertFalse((self.path.parent / "disabled.sqlite").exists())

    def test_paid_body_cached_and_persistent_cost(self):
        self.assertEqual(self.call("task")["usage"]["completion_tokens_details"]["reasoning_tokens"], 9)
        self.assertEqual(self.call("task")["id"], "generation-test")
        with self.assertRaisesRegex(PaidError, "different inputs"):
            self.call("task", messages=[{"role": "user", "content": "other"}])
        self.assertEqual(len(self.posted), 1)
        self.assertEqual(Budget(self.path, max_calls=3).summary()["attempts"][0]["known_cost_microrub"], 1000)

    def test_unknown_remains_reserved_after_reopen(self):
        self.response = TimeoutError()
        with self.assertRaisesRegex(PaidError, "unknown result"):
            self.call("timed-out")
        with self.assertRaisesRegex(PaidError, "Previous paid task status is unknown"):
            self.call("timed-out")
        summary = Budget(self.path, max_calls=3).summary()
        self.assertEqual(len(self.posted), 1)
        self.assertEqual(summary["free_calls"], 2)
        self.assertGreater(summary["attempts"][0]["held_microrub"], 0)
        self.assertEqual(summary["unresolved"][0]["task_id"], "timed-out")

    def test_overrun_pauses_future_calls(self):
        self.response = completion(cost=0.001, completion_tokens=61)
        with self.assertRaisesRegex(PaidError, "exceeded"):
            self.call("overrun")
        with self.assertRaisesRegex(PaidError, "paused"):
            self.call("next")
        self.assertEqual(len(self.posted), 1)

    def test_protected_attempts_are_atomic_and_reserved_for_test(self):
        tariff = self.client.verified_tariff()
        self.budget.protect("unit", {"test": (2, tariff.upper_cost(1200, 60))})
        def attempt(task):
            try:
                self.call(task)
            except PaidError:
                return False
            return True
        with ThreadPoolExecutor(max_workers=4) as workers:
            self.assertEqual(sum(workers.map(attempt, ["one", "two", "three", "four"])), 1)
        self.call("a", stage="test")
        self.call("b", stage="test")
        with self.assertRaisesRegex(PaidError, "protected reserve"):
            self.call("c", stage="test")
        self.assertEqual(len(self.posted), 3)

    def test_protected_plan_cannot_partially_commit_or_be_consumed_by_another_run(self):
        cap = self.client.verified_tariff().upper_cost(1200, 60)
        with self.assertRaisesRegex(PaidError, "budget exhausted"):
            self.budget.protect("unit", {"test": (2, cap), "demo": (2, cap)})
        self.assertEqual(self.budget.summary()["reserves"], [])
        self.budget.protect("unit", {"test": (2, cap), "demo": (1, cap)})
        with self.assertRaisesRegex(PaidError, "does not cover this run"):
            self.budget.protect("different", {"test": (2, cap)})
        with self.assertRaisesRegex(PaidError, "protected reserve"):
            self.call("steal", stage="test", run_id="different")
        self.assertEqual(len(self.posted), 0)

    def test_provider_context_reserves_full_prompt_and_output_for_smoke(self):
        values = {"RUN_APPROVED": "1", "ROUTERAI_API_KEY": "local-test",
                  "ROUTERAI_INPUT_BOUND": "provider_context",
                  "RUN_APPROVED_UNTIL": (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()}
        with patch.dict("os.environ", values, clear=True):
            client = RouterAIClient.from_env(self.path)
        client.transport = self.transport
        self.response = TimeoutError()
        with self.assertRaisesRegex(PaidError, "unknown result"):
            client.complete(messages=MESSAGES, run_id="run", stage="smoke", task_id="one", max_tokens=60)
        held = self.budget.summary()["attempts"][0]["held_microrub"]
        self.assertEqual(held, client.verified_tariff().upper_cost(1048576, 60))
        with self.assertRaisesRegex(PaidError, "verified narrow"):
            client.complete(messages=MESSAGES, run_id="run", stage="optimize", task_id="two", max_tokens=60)
        self.assertEqual(len(self.posted), 1)

    def test_response_options_are_sent_and_part_of_cache_identity(self):
        self.client.reasoning_effort = "low"
        self.client.complete(messages=MESSAGES, run_id="unit", stage="smoke", task_id="json",
                             max_tokens=60, json_response=True)
        self.assertEqual(self.posted[0]["reasoning"], {"effort": "low"})
        self.assertEqual(self.posted[0]["response_format"], {"type": "json_object"})
        with self.assertRaisesRegex(PaidError, "different inputs"):
            self.client.complete(messages=MESSAGES, run_id="unit", stage="smoke", task_id="json", max_tokens=60)
        self.assertEqual(len(self.posted), 1)

    def test_transport_deadline_closes_a_connection_waiting_for_headers(self):
        connection = Mock()
        closed = Event()
        connection.sock.shutdown.side_effect = lambda mode: closed.set()

        def waiting_for_headers():
            self.assertTrue(closed.wait(1))
            raise TimeoutError()

        connection.getresponse.side_effect = waiting_for_headers
        with patch('server.paid.HTTPSConnection', return_value=connection):
            with self.assertRaises(TimeoutError):
                http_json('/path', {}, 'unit-test-key', 0.05)
        connection.close.assert_called_once()
