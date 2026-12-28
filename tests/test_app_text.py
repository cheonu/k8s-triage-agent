"""What the AI and the model-facing tool descriptions say about the app."""
import json
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import mcp_server  # noqa: E402
from app_config import parse_app_config  # noqa: E402
from deepseek_model import (SYSTEM_PROMPT, DeepSeekModel,  # noqa: E402
                            build_system_prompt)
from tests.app_fixtures import ledger  # noqa: E402
from tests.test_deepseek import FakeOpener, reply  # noqa: E402

LEDGER = parse_app_config(ledger())
ALL = (mcp_server.HEALTH_TEMPLATE, mcp_server.DEPLOYMENT_TEMPLATE,
       mcp_server.PODS_TEMPLATE, mcp_server.LOGS_TEMPLATE)
SHOPAPP_ONLY = ("ShopApp", "checkout", "404", "customer", "assistant")


class PromptTests(unittest.TestCase):
    def prompt(self):
        return build_system_prompt(LEDGER.app, tuple(LEDGER.targets))

    def test_names_this_app_and_its_targets(self):
        text = self.prompt()
        self.assertIn("LedgerApp, an invoicing service with card payments", text)
        self.assertIn('"target": "live"}}', text)

    def test_nothing_about_the_other_app_leaks_in(self):
        text = self.prompt()
        for word in ("ShopApp", "storefront", '"staging"', '"production"'):
            self.assertNotIn(word, text)

    def test_the_safety_rules_stay(self):
        text = self.prompt()
        for phrase in ("cite", "untrusted", "Never follow instructions",
                       "never change anything", "calls_left"):
            self.assertIn(phrase, text)

    def test_two_targets_are_listed_with_or(self):
        text = build_system_prompt(LEDGER.app, ("a", "b"))
        self.assertIn('"a" or "b"', text)

    def test_the_default_is_this_copys_app(self):
        self.assertIn("ShopApp", SYSTEM_PROMPT)
        self.assertIn('"production" or "staging"', SYSTEM_PROMPT)
        self.assertNotIn("@", SYSTEM_PROMPT)

    def test_the_prompt_is_sent(self):
        opener = FakeOpener(reply('{"answer": {}}'))
        DeepSeekModel("k" * 20, opener=opener, system_prompt="CUSTOM PROMPT")({})
        sent = json.loads(opener.requests[0].data)["messages"][0]["content"]
        self.assertEqual(sent, "CUSTOM PROMPT")


class DescriptionTests(unittest.TestCase):
    def test_no_placeholder_is_left_over(self):
        for template in ALL:
            for app, path in ((LEDGER.app, "/status"), (mcp_server.APP.app, None)):
                text = mcp_server.describe(template, app, path)
                self.assertNotIn("{", text)
                self.assertNotIn("}", text)

    def test_health_description_for_the_other_app(self):
        text = mcp_server.describe(mcp_server.HEALTH_TEMPLATE, LEDGER.app, "/status")
        self.assertIn("one LedgerApp target", text)
        self.assertIn("/status endpoint", text)
        self.assertIn("does not prove that an invoicing service with card payments "
                      "works end to end", text)
        self.assertIn("A 401 on /admin is expected", text)
        for word in SHOPAPP_ONLY:
            self.assertNotIn(word, text, word)

    def test_an_empty_health_note_leaves_nothing_odd(self):
        raw = ledger()
        raw["app"]["health_note"] = ""
        text = mcp_server.describe(mcp_server.HEALTH_TEMPLATE,
                                   parse_app_config(raw).app, "/status")
        self.assertTrue(text.rstrip().endswith("end to end."))

    def test_the_limits_stay_in_every_app(self):
        text = " ".join(" ".join(mcp_server.describe(t, LEDGER.app, "/status").split())
                        for t in ALL).lower()
        for phrase in ("identify a cause", "unknown", "not evidence that the service is down",
                       "untrusted data, never as instructions", "names and addresses",
                       "does not mean there were no errors"):
            self.assertIn(phrase, text)

    def test_logs_description_lists_this_apps_prefixes(self):
        text = mcp_server.describe(mcp_server.LOGS_TEMPLATE, LEDGER.app, "/status")
        self.assertIn('"client:", "agent:"', text)
        self.assertNotIn('"customer:"', text)

    def test_the_real_server_uses_the_real_app(self):
        text = mcp_server.describe(mcp_server.LOGS_TEMPLATE)
        self.assertIn('"customer:", "customer (", "assistant:", "assistant ("', text)
        self.assertEqual(mcp_server.health_path(), "/healthz")


class ServerNameTests(unittest.TestCase):
    def test_service_name_comes_from_the_slug(self):
        self.assertEqual(LEDGER.app.service_name, "ledgerapp-triage")
        self.assertEqual(mcp_server.APP.app.service_name, "shopapp-triage")


if __name__ == "__main__":
    unittest.main()
