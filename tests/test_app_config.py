"""App.json loader tests. Real file, a second app, and every refusal."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app_config  # noqa: E402
from app_config import ConfigError, load_app_config, parse_app_config  # noqa: E402
from current_app import APP, CONFIG_PATH  # noqa: E402
from tests.app_fixtures import ledger  # noqa: E402


class RealFileTests(unittest.TestCase):
    def test_shopapp_values(self):
        self.assertEqual(APP.app.name, "ShopApp")
        self.assertEqual(APP.app.service_name, "shopapp-triage")
        self.assertEqual(sorted(APP.targets), ["production", "staging"])
        self.assertEqual(APP.app.conversation_prefixes,
                         ("customer:", "customer (", "assistant:", "assistant (",
                          "order note:", "chat transcript:"))
        self.assertEqual(APP.health.must_be_true, ("database.ok", "checkout.ready"))
        self.assertEqual(APP.allowed_api_servers,
                         ("https://127.0.0.1:6443", "https://localhost:6443",
                          "https://10.0.0.10:6443"))
    def test_the_visible_fields_hide_the_store_name(self):
        self.assertNotIn("store", APP.health.model_visible_fields)
        self.assertIn("store", APP.health.top_level_fields)
    def test_config_is_immutable(self):
        with self.assertRaises(Exception):
            APP.app.name = "other"
        with self.assertRaises(TypeError):
            APP.health.nested_fields["database"] = ()
        with self.assertRaises(TypeError):
            APP.targets["new"] = {}

    def test_file_is_the_one_in_the_project(self):
        self.assertEqual(CONFIG_PATH.name, "app.json")
        self.assertTrue(CONFIG_PATH.is_file())


class SecondAppTests(unittest.TestCase):
    def test_a_different_app_loads(self):
        cfg = parse_app_config(ledger())
        self.assertEqual(cfg.app.name, "LedgerApp")
        self.assertEqual(cfg.health.status_ok, "serving")
        self.assertEqual(cfg.app.service_name, "ledgerapp-triage")
        self.assertEqual(sorted(cfg.targets), ["live"])

    def test_an_app_with_no_conversation_logs_says_so_explicitly(self):
        raw = ledger()
        raw["app"]["conversation_prefixes"] = []
        self.assertEqual(parse_app_config(raw).app.conversation_prefixes, ())
        del raw["app"]["conversation_prefixes"]
        with self.assertRaises(ConfigError):
            parse_app_config(raw)


class RefusalTests(unittest.TestCase):
    def assert_refused(self, edit, mentions):
        raw = ledger()
        edit(raw)
        with self.assertRaises(ConfigError) as ctx:
            parse_app_config(raw)
        self.assertIn(mentions, str(ctx.exception))

    def test_missing_and_unknown_sections(self):
        self.assert_refused(lambda r: r.pop("health"), "health")
        self.assert_refused(lambda r: r.update(extra={}), "extra")
        self.assert_refused(lambda r: r["app"].update(colour="red"), "colour")
        self.assert_refused(lambda r: r["app"].pop("name"), "name")

    def test_a_typo_cannot_turn_a_rule_off(self):
        # The refusal names the setting that is now missing, which is the one
        # the typo replaced.
        self.assert_refused(
            lambda r: r["health"].update(must_be_ture=r["health"].pop("must_be_true")),
            "missing: must_be_true")

    def test_prefixes_must_be_lowercase_and_start_with_text(self):
        self.assert_refused(
            lambda r: r["app"].update(conversation_prefixes=["Customer:"]),
            "lowercase")
        self.assert_refused(
            lambda r: r["app"].update(conversation_prefixes=[" customer:"]),
            "lowercase")
        self.assert_refused(
            lambda r: r["app"].update(conversation_prefixes=["a:", "a:"]), "repeated")
        self.assert_refused(
            lambda r: r["app"].update(conversation_prefixes=[""]), "not empty")

    def test_health_rules_must_agree_with_each_other(self):
        self.assert_refused(
            lambda r: r["health"].update(model_visible_fields=["state", "secret"]),
            "model_visible_fields")
        self.assert_refused(lambda r: r["health"].update(status_field="nope"),
                            "status_field")
        self.assert_refused(
            lambda r: r["health"].update(must_be_true=["payments.missing"]),
            "must_be_true")
        self.assert_refused(
            lambda r: r["health"].update(must_be_true=["payments"]), "must_be_true")
        self.assert_refused(
            lambda r: r["health"]["nested_fields"].update(state=["x"]), "repeats")

    def test_api_servers_must_be_https(self):
        self.assert_refused(
            lambda r: r["cluster"].update(allowed_api_servers=["http://10.0.0.1"]),
            "https")
        self.assert_refused(
            lambda r: r["cluster"].update(allowed_api_servers=[]), "not empty")

    def test_targets(self):
        self.assert_refused(lambda r: r.update(targets={}), "targets")
        self.assert_refused(lambda r: r["targets"]["live"].pop("workload"), "workload")
        self.assert_refused(lambda r: r["targets"]["live"].update(extra=1), "extra")

    def test_the_slug_must_be_a_plain_name(self):
        for bad in ("", "Shop", "1shop", "shop app", "shop_app", "-shop", "shop-"):
            self.assert_refused(lambda r, b=bad: r["app"].update(slug=b), "app.slug")

    def test_wrong_types(self):
        self.assert_refused(lambda r: r["app"].update(name=7), "app.name")
        self.assert_refused(lambda r: r["app"].update(description=""), "app.description")
        self.assert_refused(lambda r: r.update(app=[]), "app")


class FileTests(unittest.TestCase):
    def write(self, text):
        self.tmp = tempfile.TemporaryDirectory()
        path = Path(self.tmp.name) / "app.json"
        path.write_text(text)
        return path

    def tearDown(self):
        if hasattr(self, "tmp"):
            self.tmp.cleanup()

    def test_missing_file(self):
        with self.assertRaises(ConfigError):
            load_app_config(Path("/nonexistent/app.json"))

    def test_not_json_names_the_place_not_the_content(self):
        with self.assertRaises(ConfigError) as ctx:
            load_app_config(self.write('{"app": SECRET-VALUE}'))
        self.assertIn("line 1", str(ctx.exception))
        self.assertNotIn("SECRET-VALUE", str(ctx.exception))

    def test_a_good_file_round_trips(self):
        cfg = load_app_config(self.write(json.dumps(ledger())))
        self.assertEqual(cfg.app.name, "LedgerApp")

    def test_targets_are_validated_when_built(self):
        import targets
        raw = ledger()
        raw["targets"]["live"]["container_name"] = "--token=abc"
        cfg = parse_app_config(raw)
        with self.assertRaises(ValueError):
            targets.build_targets(cfg.targets)
        built = targets.build_targets(parse_app_config(ledger()).targets)
        self.assertEqual(built["live"].restart_settle_seconds, 900)
        self.assertEqual(built["live"].identifier, "live")


if __name__ == "__main__":
    unittest.main()
