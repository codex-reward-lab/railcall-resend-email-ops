import datetime as dt
import importlib.util
import json
import pathlib
import unittest
import urllib.error

ROOT = pathlib.Path(__file__).resolve().parents[1]
HANDLER_PATH = ROOT / "handlers" / "handler.py"


class FakeResponse:
    def __init__(self, payload, status=200, headers=None):
        self.payload = payload
        self.status = status
        self.headers = headers or {}

    def read(self, amount=-1):
        raw = self.payload if isinstance(self.payload, bytes) else json.dumps(self.payload).encode()
        return raw if amount < 0 else raw[:amount]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def close(self):
        return None


class SequenceOpener:
    def __init__(self, *events):
        self.events = list(events)
        self.requests = []

    def __call__(self, request, timeout=0):
        self.requests.append((request, timeout))
        if not self.events:
            raise AssertionError("unexpected HTTP request")
        event = self.events.pop(0)
        if isinstance(event, BaseException):
            raise event
        return event


def http_error(code, payload, headers=None):
    return urllib.error.HTTPError(
        "https://api.resend.com/test",
        code,
        "test error",
        headers or {},
        FakeResponse(payload),
    )


def load_handler(vault_value=None):
    name = "railcall_resend_test_" + str(id(vault_value))
    spec = importlib.util.spec_from_file_location(name, HANDLER_PATH)
    module = importlib.util.module_from_spec(spec)
    module.__dict__["__rc_helpers__"] = {
        "vault_get": lambda provider: vault_value if vault_value is not None else {"api_key": "unit-test-token"}
    }
    spec.loader.exec_module(module)
    module._SLEEP = lambda seconds: None
    return module


def future_iso(minutes=10):
    return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


class ManifestContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest = json.loads((ROOT / "module.json").read_text(encoding="utf-8"))

    def test_manifest_has_nine_commands(self):
        self.assertEqual(9, len(self.manifest["commands"]))

    def test_every_command_has_matching_handler(self):
        module = load_handler()
        for command in self.manifest["commands"]:
            function_name = command["id"].replace(".", "_").replace("-", "_")
            self.assertTrue(callable(getattr(module, function_name, None)), command["id"])

    def test_every_write_requires_preview_and_receipt(self):
        writes = [c for c in self.manifest["commands"] if c["mode"] != "read"]
        self.assertEqual(5, len(writes))
        for command in writes:
            self.assertEqual("write_requires_approval", command["mode"])
            self.assertTrue(command["preview"])
            self.assertTrue(command["receipt_required"])

    def test_sandbox_is_default_deny_except_resend(self):
        self.assertEqual(["api.resend.com"], self.manifest["requires"]["network"])
        self.assertFalse(self.manifest["requires"]["subprocess"])
        self.assertEqual([], self.manifest["requires"]["filesystem_writes"])

    def test_credential_is_declared_once(self):
        spec = self.manifest["credential_spec"]
        self.assertEqual("resend", spec["provider"])
        self.assertEqual(["api_key"], spec["required"])
        for command in self.manifest["commands"]:
            self.assertEqual(["resend"], command["requires"])

    def test_public_links_are_declared(self):
        self.assertTrue(self.manifest["homepage"].startswith("https://github.com/codex-reward-lab/"))
        self.assertTrue(self.manifest["tests_url"].endswith("/actions"))


class ValidationAndPrivacyTests(unittest.TestCase):
    def setUp(self):
        self.module = load_handler()

    def test_missing_vault_credential_is_honest(self):
        module = load_handler({})
        module._URL_OPEN = SequenceOpener()
        with self.assertRaisesRegex(RuntimeError, "not configured"):
            module.resend_list_domains({}, None)

    def test_email_list_rejects_empty(self):
        with self.assertRaisesRegex(RuntimeError, "at least one"):
            self.module._email_list([])

    def test_email_list_caps_blast_radius(self):
        with self.assertRaisesRegex(RuntimeError, "capped at 10"):
            self.module._email_list(["person@domain.test"] * 11)

    def test_idempotency_rejects_control_characters(self):
        with self.assertRaisesRegex(RuntimeError, "control"):
            self.module._idempotency_key({"idempotency_key": "bad\nkey"})

    def test_schedule_requires_timezone(self):
        with self.assertRaisesRegex(RuntimeError, "timezone"):
            self.module._parse_future_schedule("2030-01-01T12:00:00")

    def test_schedule_rejects_more_than_thirty_days(self):
        with self.assertRaisesRegex(RuntimeError, "30 days"):
            self.module._parse_future_schedule(future_iso(31 * 24 * 60))

    def test_error_text_redacts_keys_and_local_parts(self):
        cleaned = self.module._safe_error_text("token re_not-a-real-token recipient person@domain.test")
        self.assertNotIn("re_not-a-real-token", cleaned)
        self.assertNotIn("person@", cleaned)
        self.assertIn("***@domain.test", cleaned)

    def test_metadata_omits_bodies_and_local_parts(self):
        item = {
            "id": "mail-1",
            "from": "Sender <hello@sender.test>",
            "to": ["alice@private.test", "bob@private.test"],
            "subject": "Status",
            "html": "sensitive body",
            "text": "sensitive text",
            "last_event": "delivered",
        }
        result = self.module._email_metadata(item)
        self.assertNotIn("html", result)
        self.assertNotIn("text", result)
        self.assertNotIn("alice", json.dumps(result))
        self.assertEqual(["private.test"], result["recipient_domains"])
        self.assertTrue(result["content_omitted"])


class ReadActionTests(unittest.TestCase):
    def setUp(self):
        self.module = load_handler()

    def test_list_domains_is_bounded_and_normalized(self):
        opener = SequenceOpener(FakeResponse({
            "object": "list",
            "has_more": True,
            "data": [{"id": "dom-1", "name": "mail.product.test", "status": "verified", "region": "us-east-1", "capabilities": {"sending": "enabled"}}],
        }))
        self.module._URL_OPEN = opener
        output, artifact = self.module.resend_list_domains({"limit": 7, "after": "cursor-1"}, None)
        self.assertEqual(1, output["count"])
        self.assertTrue(output["has_more"])
        self.assertIn("limit=7", opener.requests[0][0].full_url)
        self.assertIn("after=cursor-1", opener.requests[0][0].full_url)
        self.assertEqual("resend.domains.list", artifact["artifact_kind"])

    def test_get_domain_preserves_dns_setup_values(self):
        opener = SequenceOpener(FakeResponse({
            "id": "dom/unsafe", "name": "mail.product.test", "status": "pending", "region": "us-east-1",
            "records": [{"record": "DKIM", "name": "key", "type": "TXT", "value": "long-public-record", "status": "pending"}],
        }))
        self.module._URL_OPEN = opener
        output, _ = self.module.resend_get_domain({"domain_id": "dom/unsafe"}, None)
        self.assertEqual("long-public-record", output["records"][0]["value"])
        self.assertIn("dom%2Funsafe", opener.requests[0][0].full_url)

    def test_list_email_metadata_preserves_cursor_and_privacy(self):
        opener = SequenceOpener(FakeResponse({
            "has_more": False,
            "data": [{"id": "mail-1", "to": ["person@private.test"], "from": "ops@sender.test", "subject": "Receipt", "last_event": "sent"}],
        }))
        self.module._URL_OPEN = opener
        output, _ = self.module.resend_list_sent_email_metadata({"limit": 1}, None)
        self.assertEqual(1, output["count"])
        self.assertNotIn("person@", json.dumps(output))
        self.assertIn("local-parts omitted", output["privacy"])

    def test_get_email_quotes_identifier(self):
        opener = SequenceOpener(FakeResponse({"id": "mail/one", "to": [], "from": "ops@sender.test"}))
        self.module._URL_OPEN = opener
        self.module.resend_get_sent_email_metadata({"email_id": "mail/one"}, None)
        self.assertTrue(opener.requests[0][0].full_url.endswith("/emails/mail%2Fone"))


class RetryAndWriteTests(unittest.TestCase):
    def setUp(self):
        self.module = load_handler()
        self.base_send = {
            "from": "Product <ops@sender.test>",
            "to": ["owner@destination.test"],
            "subject": "Operational notice",
            "text": "The operation completed.",
            "idempotency_key": "notice-2026-08-15-001",
        }

    def test_idempotent_send_retries_rate_limit_with_same_key(self):
        opener = SequenceOpener(
            http_error(429, {"message": "slow down"}, {"Retry-After": "0"}),
            FakeResponse({"id": "mail-1"}),
        )
        self.module._URL_OPEN = opener
        output, _ = self.module.resend_send_email_once(self.base_send, None)
        self.assertEqual("mail-1", output["id"])
        self.assertEqual(2, len(opener.requests))
        keys = [request.headers.get("Idempotency-key") for request, _ in opener.requests]
        self.assertEqual(["notice-2026-08-15-001"] * 2, keys)

    def test_send_uses_auth_user_agent_and_json(self):
        opener = SequenceOpener(FakeResponse({"id": "mail-2"}))
        self.module._URL_OPEN = opener
        output, artifact = self.module.resend_send_email_once(self.base_send, None)
        request = opener.requests[0][0]
        self.assertEqual("POST", request.method)
        self.assertEqual("Bearer unit-test-token", request.headers["Authorization"])
        self.assertEqual("railcall-resend-email-ops/1.0.0", request.headers["User-agent"])
        self.assertEqual("mail-2", output["id"])
        self.assertNotIn("unit-test-token", json.dumps(artifact))
        self.assertNotIn("notice-2026", json.dumps(artifact))

    def test_transport_error_on_non_idempotent_write_is_not_retried(self):
        opener = SequenceOpener(urllib.error.URLError("connection reset"), FakeResponse({"id": "should-not-run"}))
        self.module._URL_OPEN = opener
        with self.assertRaisesRegex(RuntimeError, "outcome is unknown"):
            self.module._request("POST", "/emails/mail-1/cancel", {}, retry_safe=False)
        self.assertEqual(1, len(opener.requests))

    def test_http_error_redacts_returned_secret(self):
        opener = SequenceOpener(http_error(400, {"message": "bad re_not-a-real-token for person@private.test"}))
        self.module._URL_OPEN = opener
        with self.assertRaises(RuntimeError) as caught:
            self.module._request("GET", "/domains", retry_safe=False)
        self.assertNotIn("re_not-a-real-token", str(caught.exception))
        self.assertNotIn("person@", str(caught.exception))

    def test_batch_requires_exact_confirmation(self):
        batch = dict(self.base_send)
        batch.pop("idempotency_key")
        with self.assertRaisesRegex(RuntimeError, "exactly equal"):
            self.module.resend_send_batch_once({
                "emails": [batch], "confirmed_message_count": 2, "idempotency_key": "batch-1"
            }, None)

    def test_batch_rejects_scheduling(self):
        batch = dict(self.base_send)
        batch.pop("idempotency_key")
        batch["scheduled_at"] = future_iso()
        with self.assertRaisesRegex(RuntimeError, "cannot contain"):
            self.module.resend_send_batch_once({
                "emails": [batch], "confirmed_message_count": 1, "idempotency_key": "batch-1"
            }, None)

    def test_batch_returns_only_ids_and_aggregates(self):
        opener = SequenceOpener(FakeResponse({"data": [{"id": "mail-a"}, {"id": "mail-b"}]}))
        self.module._URL_OPEN = opener
        first = dict(self.base_send)
        first.pop("idempotency_key")
        second = dict(first)
        second["to"] = ["other@second.test"]
        output, _ = self.module.resend_send_batch_once({
            "emails": [first, second], "confirmed_message_count": 2, "idempotency_key": "batch-2"
        }, None)
        self.assertEqual(["mail-a", "mail-b"], output["ids"])
        self.assertEqual(2, output["recipient_count"])
        self.assertEqual(["destination.test", "second.test"], output["recipient_domains"])

    def test_schedule_sends_scheduled_at(self):
        opener = SequenceOpener(FakeResponse({"id": "scheduled-1"}))
        self.module._URL_OPEN = opener
        values = dict(self.base_send)
        values["scheduled_at"] = future_iso()
        output, _ = self.module.resend_schedule_email_once(values, None)
        payload = json.loads(opener.requests[0][0].data)
        self.assertEqual(values["scheduled_at"], payload["scheduled_at"])
        self.assertEqual("scheduled-1", output["id"])


class StaleStateTests(unittest.TestCase):
    def setUp(self):
        self.module = load_handler()
        self.current = future_iso(15)
        self.new = future_iso(30)

    def test_reschedule_refuses_stale_expected_value(self):
        opener = SequenceOpener(FakeResponse({"id": "mail-1", "scheduled_at": self.current}))
        self.module._URL_OPEN = opener
        with self.assertRaisesRegex(RuntimeError, "stale schedule"):
            self.module.resend_reschedule_email_if_unchanged({
                "email_id": "mail-1", "expected_scheduled_at": future_iso(20), "new_scheduled_at": self.new
            }, None)
        self.assertEqual(1, len(opener.requests))

    def test_reschedule_reads_writes_then_verifies(self):
        opener = SequenceOpener(
            FakeResponse({"id": "mail-1", "scheduled_at": self.current}),
            FakeResponse({"object": "email", "id": "mail-1"}),
            FakeResponse({"id": "mail-1", "scheduled_at": self.new}),
        )
        self.module._URL_OPEN = opener
        output, _ = self.module.resend_reschedule_email_if_unchanged({
            "email_id": "mail-1", "expected_scheduled_at": self.current, "new_scheduled_at": self.new
        }, None)
        self.assertEqual(["GET", "PATCH", "GET"], [r.method for r, _ in opener.requests])
        self.assertEqual("verified", output["verification"])

    def test_reschedule_does_not_retry_ambiguous_patch(self):
        opener = SequenceOpener(
            FakeResponse({"id": "mail-1", "scheduled_at": self.current}),
            urllib.error.URLError("connection lost"),
            FakeResponse({"id": "must-not-run"}),
        )
        self.module._URL_OPEN = opener
        with self.assertRaisesRegex(RuntimeError, "outcome is unknown"):
            self.module.resend_reschedule_email_if_unchanged({
                "email_id": "mail-1", "expected_scheduled_at": self.current, "new_scheduled_at": self.new
            }, None)
        self.assertEqual(2, len(opener.requests))

    def test_cancel_reads_writes_then_observes_state(self):
        opener = SequenceOpener(
            FakeResponse({"id": "mail-1", "scheduled_at": self.current, "last_event": "scheduled"}),
            FakeResponse({"object": "email", "id": "mail-1"}),
            FakeResponse({"id": "mail-1", "scheduled_at": None, "last_event": "canceled"}),
        )
        self.module._URL_OPEN = opener
        output, _ = self.module.resend_cancel_scheduled_email_if_unchanged({
            "email_id": "mail-1", "expected_scheduled_at": self.current
        }, None)
        self.assertEqual(["GET", "POST", "GET"], [r.method for r, _ in opener.requests])
        self.assertEqual("canceled", output["verified_last_event"])
        self.assertEqual("provider_state_observed", output["verification"])


if __name__ == "__main__":
    unittest.main()
