"""The privacy rules come from the config: a second app, same code."""
import json
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import log_reader  # noqa: E402
import triage  # noqa: E402
from app_config import parse_app_config  # noqa: E402
from tests.app_fixtures import ledger  # noqa: E402

LEDGER = parse_app_config(ledger())
PREFIXES = LEDGER.app.conversation_prefixes
STAMP = "2026-12-16T15:59:01Z 2026-12-16 10:59:01.123 | INFO     | a:b:1 - "


def line(message):
    return STAMP + message


class ConversationPrefixTests(unittest.TestCase):
    def read(self, messages, prefixes):
        return log_reader.read_logs([line(m) for m in messages],
                                    collected_at="2026-12-16T16:00:00Z",
                                    conversation_prefixes=prefixes)

    def test_this_apps_conversation_is_dropped_and_never_stored(self):
        record = self.read(["client: my card is 4111 1111 1111 1111",
                            "agent: sure, Jane Doe", "payment failed"], PREFIXES)
        self.assertEqual([k["message"] for k in record["kept"]], ["payment failed"])
        self.assertEqual(record["dropped_by_reason"], {"conversation": 2})
        dumped = json.dumps(record)
        for secret in ("4111", "Jane", "my card"):
            self.assertNotIn(secret, dumped)

    def test_the_default_still_protects_shopapp(self):
        record = log_reader.read_logs(
            [line("customer: John 212-555-0148")],
            collected_at="2026-12-16T16:00:00Z")
        self.assertEqual(record["kept"], [])
        self.assertNotIn("John", json.dumps(record))

    def test_each_apps_prefixes_are_its_own(self):
        # Under the ledger app's rules a "customer:" line is not conversation. That is
        # why every app must list its own prefixes in app.json.
        record = self.read(["customer: hello"], PREFIXES)
        self.assertEqual(len(record["kept"]), 1)

    def test_an_app_with_no_prefixes_drops_none(self):
        record = self.read(["client: hi"], ())
        self.assertEqual(len(record["kept"]), 1)

    def test_prefix_match_is_case_and_space_insensitive(self):
        for message in ("Client: x", "  CLIENT: x", "Agent: x"):
            record = self.read([message], PREFIXES)
            self.assertEqual(record["kept"], [], message)

    def test_a_lookalike_word_is_kept(self):
        record = self.read(["clientid lookup failed", "agentless mode on"], PREFIXES)
        self.assertEqual(len(record["kept"]), 2)


class ModelVisibleFieldTests(unittest.TestCase):
    def items(self):
        return [{"id": "E1", "tool": "get_health", "target": "live", "result": {
            "evidence": {"fields": {
                "state": "serving", "region": "ca", "uptime_seconds": 1.0,
                "orders_open": 41, "payments": {"ok": True, "queue": 0},
                "search": {"ready": True}, "new_server_field": "x"}}}}]

    def test_only_the_apps_visible_fields_reach_the_ai(self):
        shown = triage.for_model(self.items(), LEDGER.health.model_visible_fields)
        fields = shown[0]["result"]["evidence"]["fields"]
        self.assertEqual(sorted(fields),
                         ["payments", "search", "state", "uptime_seconds"])
        for hidden in ("region", "orders_open", "new_server_field"):
            self.assertNotIn(hidden, json.dumps(shown))

    def test_the_full_copy_is_not_changed(self):
        items = self.items()
        triage.for_model(items, LEDGER.health.model_visible_fields)
        self.assertIn("region", items[0]["result"]["evidence"]["fields"])

    def test_shopapps_default_hides_the_store_name(self):
        items = [{"id": "E1", "tool": "get_health", "target": "staging", "result": {
            "evidence": {"fields": {"status": "ok", "store": "Acme Plumbing"}}}}]
        self.assertNotIn("Acme", json.dumps(triage.for_model(items)))


if __name__ == "__main__":
    unittest.main()
