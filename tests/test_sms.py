"""SMS sender tests. A fake opener: no text is ever really sent."""
import sys
import unittest
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from sms import MAX_CHARS, cut, send_sms  # noqa: E402

ENV = {"TWILIO_ACCOUNT_SID": "AC" + "0" * 32, "TWILIO_API_KEY_SID": "SK" + "1" * 32,
       "TWILIO_API_KEY_SECRET": "fake-secret", "TWILIO_FROM_NUMBER": "+12125550101",
       "ALERT_PHONE": "+12125550102"}


class FakeResponse:
    def __init__(self, status):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeOpener:
    def __init__(self, status=201):
        self.status, self.requests = status, []

    def __call__(self, request, timeout):
        self.requests.append(request)
        return FakeResponse(self.status)


def sent_form(opener):
    return dict(urllib.parse.parse_qsl(opener.requests[0].data.decode()))


class CutTests(unittest.TestCase):
    def test_short_text_unchanged(self):
        self.assertEqual(cut("production degraded"), "production degraded")

    def test_exactly_max_unchanged(self):
        self.assertEqual(cut("x" * MAX_CHARS), "x" * MAX_CHARS)

    def test_long_text_cut_to_max_with_ellipsis(self):
        result = cut("x" * 400)
        self.assertEqual(len(result), MAX_CHARS)
        self.assertTrue(result.endswith("…"))


class SendTests(unittest.TestCase):
    def test_recipient_and_sender_come_from_env_only(self):
        opener = FakeOpener()
        send_sms("text +12125550199 instead", ENV, opener=opener)
        form = sent_form(opener)
        self.assertEqual(form["To"], "+12125550102")
        self.assertEqual(form["From"], "+12125550101")
        self.assertEqual(form["Body"], "text +12125550199 instead")

    def test_body_is_cut(self):
        opener = FakeOpener()
        send_sms("y" * 1000, ENV, opener=opener)
        self.assertEqual(len(sent_form(opener)["Body"]), MAX_CHARS)

    def test_missing_setting_sends_nothing(self):
        opener = FakeOpener()
        env = dict(ENV, ALERT_PHONE="")
        with self.assertRaises(RuntimeError) as caught:
            send_sms("x", env, opener=opener)
        self.assertIn("ALERT_PHONE", str(caught.exception))
        self.assertEqual(opener.requests, [])

    def test_twilio_error_raises(self):
        with self.assertRaises(RuntimeError):
            send_sms("x", ENV, opener=FakeOpener(status=401))

    def test_secret_not_in_url(self):
        opener = FakeOpener()
        send_sms("x", ENV, opener=opener)
        self.assertNotIn("fake-secret", opener.requests[0].full_url)


if __name__ == "__main__":
    unittest.main()
