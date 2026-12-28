"""Watch_round main and check_in tests. Fake opener: nothing leaves the machine."""
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from watch_round import check_in, main  # noqa: E402

SMS_ENV = {"TWILIO_ACCOUNT_SID": "AC" + "0" * 32, "TWILIO_API_KEY_SID": "SK" + "1" * 32,
           "TWILIO_API_KEY_SECRET": "fake-secret", "TWILIO_FROM_NUMBER": "+12125550101",
           "ALERT_PHONE": "+12125550102"}
SECRET_URL = "https://heartbeat.example/secret-token-123"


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


class MainTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.no_env_file = Path(self.dir.name) / "absent.env"

    def tearDown(self):
        self.dir.cleanup()

    def test_missing_settings_refuse_to_run(self):
        opener = FakeOpener()
        code = main([], environ={}, env_file=self.no_env_file, opener=opener)
        self.assertEqual(code, 2)
        self.assertEqual(opener.requests, [])

    def test_test_sms_sends_one_text_to_alert_phone(self):
        opener = FakeOpener()
        code = main(["--test-sms"], environ=dict(SMS_ENV),
                    env_file=self.no_env_file, opener=opener)
        self.assertEqual(code, 0)
        self.assertEqual(len(opener.requests), 1)
        form = dict(urllib.parse.parse_qsl(opener.requests[0].data.decode()))
        self.assertEqual(form["To"], "+12125550102")
        self.assertIn("watchdog test", form["Body"])

    def test_round_needs_heartbeat_and_kubeconfig(self):
        code = main([], environ=dict(SMS_ENV, DEEPSEEK_API_KEY="x"),
                    env_file=self.no_env_file, opener=FakeOpener())
        self.assertEqual(code, 2)


class CheckInTests(unittest.TestCase):
    def test_ok(self):
        opener = FakeOpener(status=200)
        check_in(SECRET_URL, opener=opener)
        self.assertEqual(opener.requests[0].full_url, SECRET_URL)

    def test_error_never_shows_the_url(self):
        with self.assertRaises(RuntimeError) as caught:
            check_in(SECRET_URL, opener=FakeOpener(status=500))
        self.assertNotIn("secret-token", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
