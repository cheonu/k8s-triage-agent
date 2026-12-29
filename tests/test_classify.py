"""Classify_line. Fake records only."""
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from current_app import APP  # noqa: E402
from log_reader import classify_line, parse_line  # noqa: E402

TS = "2026-12-11T15:33:29.123456789Z"
PREFIX = TS + " 2026-12-11 10:33:29.123 | "


def record(message, level="INFO"):
    return {"parsed": True, "timestamp": TS, "level": level,
            "source": "a:b:1", "message": message, "status": None}


def access(status):
    return {"parsed": True, "timestamp": TS, "level": "INFO",
            "source": "uvicorn.access",
            "message": f"GET /healthz {status}", "status": status}


def dropped(reason, timestamp=TS):
    return {"keep": False, "reason": reason, "timestamp": timestamp}


class ClassifyLineTests(unittest.TestCase):
    def test_customer_line_dropped(self):
        msg = "customer: my name is John and my number is 212-555-0148"
        self.assertEqual(classify_line(record(msg)), dropped("conversation"))

    def test_assistant_line_dropped(self):
        self.assertEqual(classify_line(record("assistant: XXX")),
                         dropped("conversation"))

    def test_interim_customer_line_dropped(self):
        msg = "customer (interim, unconfirmed): XXX"
        self.assertEqual(classify_line(record(msg)), dropped("conversation"))

    def test_order_note_and_transcript_lines_dropped(self):
        for msg in ("order note: Thanks, Jane Doe",
                    "order note: call me back at 2 1 2, 5 5 5, 0 1 4 8",
                    "chat transcript: Is it 12 Elm Street"):
            self.assertEqual(classify_line(record(msg)),
                             dropped("conversation"), msg)
    def test_debug_and_trace_dropped(self):
        for level in ("DEBUG", "TRACE"):
            self.assertEqual(classify_line(record("Linking A -> B", level)),
                             dropped("debug_or_trace"), level)

    def test_info_and_above_kept(self):
        for level in ("INFO", "WARNING", "ERROR", "CRITICAL"):
            self.assertTrue(classify_line(record("pipeline started", level))["keep"], level)

    def test_debug_conversation_counts_as_conversation(self):
        prefix = APP.app.conversation_prefixes[0] if APP.app.conversation_prefixes else "caller:"
        self.assertEqual(classify_line(record(prefix + " XXX", "DEBUG")),
                         dropped("conversation"))

    def test_case_and_leading_space(self):
        self.assertEqual(classify_line(record("  Customer: XXX")),
                         dropped("conversation"))

    def test_lookalikes_are_kept(self):
        for msg in ("customerid lookup failed", "assistant_ready: true"):
            result = classify_line(record(msg, "ERROR"))
            self.assertEqual(result, {"keep": True, "reason": None,
                                      "timestamp": TS})

    def test_normal_error_kept(self):
        result = classify_line(record("database connection refused", "ERROR"))
        self.assertTrue(result["keep"])

    def test_unparsed_dropped_with_timestamp(self):
        unparsed = parse_line(TS + " Traceback (most recent call last):")
        self.assertEqual(classify_line(unparsed), dropped("unparseable"))

    def test_unparsed_without_timestamp(self):
        self.assertEqual(classify_line(parse_line("junk")),
                         dropped("unparseable", None))

    def test_decision_carries_no_message_text(self):
        result = classify_line(record("customer: John 212-555-0148"))
        self.assertNotIn("John", str(result))
        self.assertNotIn("212", str(result))

    def test_shape_never_changes(self):
        for rec in (record("customer: x"), record("ok"), parse_line("")):
            self.assertEqual(set(classify_line(rec)),
                             {"keep", "reason", "timestamp"})


class AccessClassifyTests(unittest.TestCase):
    def test_2xx_dropped_as_access_ok(self):
        for status in (200, 204, 299):
            self.assertEqual(classify_line(access(status)),
                             dropped("access_ok"))

    def test_non_2xx_kept(self):
        for status in (199, 301, 403, 404, 500, 503):
            self.assertTrue(classify_line(access(status))["keep"], status)

    def test_loguru_line_without_status_unaffected(self):
        self.assertTrue(classify_line(record("GET /healthz 200"))["keep"])


if __name__ == "__main__":
    unittest.main()
