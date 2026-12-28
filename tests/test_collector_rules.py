"""The health rules come from the config: a second app's rules, same code."""
import json
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import collector  # noqa: E402
from app_config import parse_app_config  # noqa: E402
from tests.app_fixtures import ledger  # noqa: E402

RULES = parse_app_config(ledger()).health
URL = "https://ledger.example.com/status"
GOOD = {"state": "serving", "region": "ca", "uptime_seconds": 5.0,
        "payments": {"ok": True, "provider": "x", "queue": 0},
        "search": {"ready": True, "index_age": 3}}


def evidence(fields, status=200, error=None):
    return {"url": URL, "collected_at": "2026-12-25T00:00:00Z",
            "latency_ms": 10.0, "http_status": status, "fields": fields,
            "error": error}


class FakeResponse:
    def __init__(self, payload):
        self.status = 200
        self.body = json.dumps(payload).encode()

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class SecondAppAssessTests(unittest.TestCase):
    def grade(self, fields, **kw):
        return collector.assess(evidence(fields, **kw), RULES)

    def test_healthy_reasons_use_this_apps_names(self):
        self.assertEqual(self.grade(GOOD), {"state": "healthy", "reasons": [
            "http_status is 200", "state is 'serving'",
            "payments.ok is True", "search.ready is True"]})

    def test_degraded_lists_each_problem(self):
        bad = {**GOOD, "state": "draining",
               "payments": {"ok": False}, "search": {"ready": True}}
        result = self.grade(bad)
        self.assertEqual(result["state"], "degraded")
        self.assertEqual(result["reasons"], [
            "state is 'draining', expected 'serving'", "payments.ok is False"])

    def test_missing_critical_field_is_unknown(self):
        result = self.grade({"state": "serving", "payments": {"ok": True}})
        self.assertEqual(result, {"state": "unknown", "reasons": [
            "critical field missing: search.ready"]})

    def test_missing_status_field(self):
        result = self.grade({"payments": {"ok": True}, "search": {"ready": True}})
        self.assertIn("critical field missing: state", result["reasons"])

    def test_http_failures_still_work(self):
        down = collector.assess(evidence(None, status=503), RULES)
        self.assertEqual(down["state"], "down")
        err = {"type": "network_error", "message": "refused"}
        self.assertEqual(collector.assess(evidence(None, status=None, error=err),
                                          RULES)["state"], "down")

    def test_the_other_apps_rules_do_not_apply(self):
        # This app's evidence has no database or checkout, so shopapp's rules
        # (the default) cannot judge it.
        result = collector.assess(evidence(GOOD))
        self.assertEqual(result["state"], "unknown")

    def test_no_must_be_true_fields_means_only_the_status_counts(self):
        raw = ledger()
        raw["health"]["must_be_true"] = []
        rules = parse_app_config(raw).health
        result = collector.assess(evidence({"state": "serving"}), rules)
        self.assertEqual(result["state"], "healthy")


class SecondAppAllowlistTests(unittest.TestCase):
    def test_only_this_apps_allowed_fields_are_kept(self):
        payload = {**GOOD, "secret_path": "/data/x", "store": "Acme",
                   "payments": {"ok": True, "provider": "x", "queue": 0,
                                "api_key": "sk-123"}}
        record = collector.collect(URL, opener=lambda r, timeout: FakeResponse(payload),
                                   rules=RULES)
        kept = json.dumps(record["fields"])
        for leaked in ("secret_path", "Acme", "sk-123", "store"):
            self.assertNotIn(leaked, kept)
        self.assertEqual(record["fields"]["payments"],
                         {"ok": True, "provider": "x", "queue": 0})
        self.assertEqual(record["fields"]["state"], "serving")

    def test_shopapp_default_keeps_its_own_fields(self):
        payload = {"status": "ok", "store": "Acme", "database": {"ok": True},
                   "checkout": {"ready": True}, "extra": 1}
        record = collector.collect(URL, opener=lambda r, timeout: FakeResponse(payload))
        self.assertEqual(sorted(record["fields"]),
                         ["checkout", "database", "status", "store"])


if __name__ == "__main__":
    unittest.main()
