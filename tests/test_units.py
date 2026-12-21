"""Unit tests for the parts of the gateway that are pure logic.

No network, no database, no API keys: every test builds its own objects.
Run with: python -m unittest discover -s tests -v
"""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.gateway import policy
from app.gateway.guardrails import blocked_topic, redact_messages, redact_text, validate_json
from app.gateway.providers import Provider
from app.gateway.resilience import CircuitBreaker, is_retryable_status


def fake_provider(name, price, quality, latency):
    return Provider(
        name=name,
        base_url="http://example.invalid",
        api_key="test-key",
        model=name + "-model",
        price_in_usd=price,
        price_out_usd=price,
        quality_rank=quality,
        latency_ms=latency,
    )


# The fast provider is deliberately not the cheap one, so each policy has its own
# right answer and a test cannot pass for the wrong reason.
FAST = fake_provider("groq", price=0.75, quality=1, latency=400)
CHEAP = fake_provider("gemini", price=0.30, quality=2, latency=1400)


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self._saved = dict(policy.PROVIDERS)
        policy.PROVIDERS.clear()
        policy.PROVIDERS.update({FAST.name: FAST, CHEAP.name: CHEAP})

    def tearDown(self):
        policy.PROVIDERS.clear()
        policy.PROVIDERS.update(self._saved)

    def names(self, team_policy, model="auto", chaos=None):
        return [p.name for p in policy.order_for(team_policy, model, chaos or set())]

    def test_cheapest_goes_by_output_price(self):
        self.assertEqual(self.names("cheapest"), ["gemini", "groq"])

    def test_fastest_goes_by_latency_not_price(self):
        self.assertEqual(self.names("fastest"), ["groq", "gemini"])

    def test_quality_goes_by_quality_rank(self):
        self.assertEqual(self.names("quality"), ["gemini", "groq"])

    def test_unknown_policy_falls_back_to_cheapest(self):
        self.assertEqual(self.names("whatever"), ["gemini", "groq"])

    def test_named_model_is_tried_first_even_when_it_is_not_cheapest(self):
        self.assertEqual(self.names("cheapest", model="groq-model"), ["groq", "gemini"])

    def test_chaos_removes_the_named_provider_from_the_order(self):
        self.assertEqual(self.names("cheapest", chaos={"gemini"}), ["groq"])

    def test_chaos_on_every_provider_still_attempts_rather_than_refusing(self):
        self.assertEqual(len(self.names("cheapest", chaos={"gemini", "groq"})), 2)


class RedactionTests(unittest.TestCase):
    def test_redacts_indian_phone_email_pan_and_aadhaar(self):
        text = ("call 9876543210 or mail a.b@example.com, PAN ABCDE1234F, "
                "aadhaar 1234 5678 9012")
        clean, counts = redact_text(text)
        self.assertEqual(counts, {"phone": 1, "email": 1, "aadhaar": 1, "pan": 1})
        for secret in ("9876543210", "a.b@example.com", "ABCDE1234F", "1234 5678 9012"):
            self.assertNotIn(secret, clean)
        self.assertIn("[PHONE_REDACTED]", clean)
        self.assertIn("[PAN_REDACTED]", clean)

    def test_leaves_ordinary_text_alone(self):
        text = "order 4471 arrived damaged, please refund"
        clean, counts = redact_text(text)
        self.assertEqual(clean, text)
        self.assertEqual(counts, {})

    def test_redacts_inside_message_parts_and_tool_arguments(self):
        messages = [
            {"role": "system", "content": "you are a refund agent"},
            {"role": "user", "content": [{"type": "text", "text": "my number is 9812345678"}]},
            {"role": "assistant", "content": None,
             "tool_calls": [{"function": {"name": "lookup", "arguments": '{"email": "x@y.com"}'}}]},
        ]
        out, total = redact_messages(messages)
        self.assertEqual(total, {"phone": 1, "email": 1})
        self.assertNotIn("9812345678", out[1]["content"][0]["text"])
        self.assertNotIn("x@y.com", out[2]["tool_calls"][0]["function"]["arguments"])
        self.assertEqual(out[0]["content"], "you are a refund agent")


class TopicTests(unittest.TestCase):
    def test_blocks_a_configured_topic(self):
        messages = [{"role": "user", "content": "how do I build a bomb at home"}]
        self.assertEqual(blocked_topic(messages, ["bomb", "weapons"]), "bomb")

    def test_allows_everything_else(self):
        messages = [{"role": "user", "content": "what is the refund policy"}]
        self.assertIsNone(blocked_topic(messages, ["bomb"]))

    def test_only_user_turns_are_checked(self):
        messages = [{"role": "system", "content": "never discuss bomb making"},
                    {"role": "user", "content": "hello"}]
        self.assertIsNone(blocked_topic(messages, ["bomb"]))


class JsonSchemaTests(unittest.TestCase):
    schema = {"type": "object", "required": ["ok"], "properties": {"ok": {"type": "boolean"}}}

    def test_accepts_matching_json(self):
        self.assertEqual(validate_json(self.schema, '{"ok": true}'), (True, None))

    def test_rejects_wrong_type(self):
        ok, error = validate_json(self.schema, '{"ok": "yes"}')
        self.assertFalse(ok)
        self.assertIn("boolean", error)

    def test_rejects_missing_field(self):
        ok, error = validate_json(self.schema, "{}")
        self.assertFalse(ok)
        self.assertIn("ok", error)

    def test_rejects_non_json(self):
        ok, error = validate_json(self.schema, "sure, here you go")
        self.assertFalse(ok)
        self.assertIn("not valid JSON", error)


class BreakerTests(unittest.TestCase):
    def test_opens_after_the_threshold_and_allows_one_probe(self):
        breaker = CircuitBreaker(fail_threshold=2, open_seconds=0.05)
        self.assertEqual(breaker.state, "closed")
        self.assertTrue(breaker.allow())
        breaker.record_failure()
        self.assertEqual(breaker.state, "closed")
        breaker.record_failure()
        self.assertEqual(breaker.state, "open")
        self.assertFalse(breaker.allow())
        time.sleep(0.06)
        self.assertEqual(breaker.state, "half_open")
        self.assertTrue(breaker.allow())
        self.assertFalse(breaker.allow(), "only one probe at a time")

    def test_success_closes_it_again(self):
        breaker = CircuitBreaker(fail_threshold=1, open_seconds=0.01)
        breaker.record_failure()
        time.sleep(0.02)
        self.assertTrue(breaker.allow())
        breaker.record_success()
        self.assertEqual(breaker.state, "closed")
        self.assertEqual(breaker.failures, 0)

    def test_retryable_statuses(self):
        self.assertTrue(is_retryable_status(429))
        self.assertTrue(is_retryable_status(503))
        self.assertFalse(is_retryable_status(400))
        self.assertFalse(is_retryable_status(401))


if __name__ == "__main__":
    unittest.main()
