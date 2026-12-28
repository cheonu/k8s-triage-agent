"""Watchdog round tests: the pure decide and to_save rules. Plain values only."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from sms import MAX_CHARS  # noqa: E402
import tempfile  # noqa: E402
from watch_round import (decide, overall, read_state, recovered_text,  # noqa: E402
                         run_round, sms_text, to_save)  # noqa: E402


class DecideTests(unittest.TestCase):
    def test_the_example(self):
        self.assertEqual(decide({"production": "healthy", "staging": "healthy"},
                                {"production": "degraded", "staging": "healthy"}),
                         [("diagnose", "production")])

    def test_unchanged_bad_state_is_quiet(self):
        self.assertEqual(decide({"production": "down"}, {"production": "down"}), [])

    def test_worse_is_a_new_diagnosis(self):
        self.assertEqual(decide({"production": "degraded"}, {"production": "down"}),
                         [("diagnose", "production")])

    def test_recovery(self):
        self.assertEqual(decide({"production": "down"}, {"production": "healthy"}),
                         [("recovered", "production")])

    def test_unknown_is_quiet(self):
        self.assertEqual(decide({"production": "healthy"}, {"production": "unknown"}), [])

    def test_first_round_counts_as_healthy(self):
        self.assertEqual(decide({}, {"production": "healthy"}), [])
        self.assertEqual(decide({}, {"staging": "down"}), [("diagnose", "staging")])


class ToSaveTests(unittest.TestCase):
    def test_unknown_keeps_last_known(self):
        self.assertEqual(to_save({"production": "degraded"}, {"production": "unknown"}),
                         {"production": "degraded"})

    def test_the_table(self):
        """03:10 degraded, 03:15 unknown, 03:20 degraded: one text only."""
        saved, texts = {}, []
        for seen in ("degraded", "unknown", "degraded"):
            texts += decide(saved, {"production": seen})
            saved = to_save(saved, {"production": seen})
        self.assertEqual(texts, [("diagnose", "production")])

    def test_does_not_change_last(self):
        last = {"production": "healthy"}
        to_save(last, {"production": "down"})
        self.assertEqual(last, {"production": "healthy"})



class OverallTests(unittest.TestCase):
    def test_the_table(self):
        for health, cluster, expected in (
                ("healthy", "healthy", "healthy"),
                ("healthy", "degraded", "degraded"),
                ("down", "unknown", "down"),
                ("healthy", "unknown", "unknown"),
                ("degraded", "unknown", "degraded")):
            self.assertEqual(overall(health, cluster), expected,
                             (health, cluster))

    def test_either_order(self):
        self.assertEqual(overall("down", "healthy"), "down")
        self.assertEqual(overall("healthy", "down"), "down")



WHEN = "2026-12-27T03:10:00Z"


def report(health="healthy", cluster="degraded",
           reasons=("pod p1 restarted 1 time within 1800s",), claims=None):
    return {"state": {"health": health,
                      "cluster": {"state": cluster, "reasons": list(reasons)}},
            "claims": claims if claims is not None else
            [{"text": "The pod was OOMKilled.", "cites": ["E3"]}]}


class SmsTextTests(unittest.TestCase):
    def test_the_example(self):
        self.assertEqual(sms_text(report(), "production", WHEN, "ShopApp"),
                         "ShopApp production DEGRADED 2026-12-27 03:10Z\n"
                         "Rules: pod p1 restarted 1 time within 1800s\n"
                         "AI: The pod was OOMKilled.")

    def test_healthz_reason_first_and_healthy_cluster_reasons_left_out(self):
        text = sms_text(report(health="down", cluster="healthy",
                               reasons=("all pods ready",)), "staging", WHEN, "X")
        self.assertIn("X staging DOWN", text)
        self.assertIn("Rules: /healthz down\n", text)
        self.assertNotIn("all pods ready", text)

    def test_no_claims(self):
        self.assertTrue(sms_text(report(claims=[]), "staging", WHEN, "X")
                        .endswith("AI: no checked claim"))

    def test_long_ai_claim_is_cut_and_rules_survive(self):
        text = sms_text(report(claims=[{"text": "z" * 900, "cites": ["E1"]}]),
                        "production", WHEN, "ShopApp")
        self.assertEqual(len(text), MAX_CHARS)
        self.assertIn("Rules: pod p1 restarted", text)

    def test_recovered(self):
        self.assertEqual(recovered_text("production", "2026-12-27T04:30:00Z", "ShopApp"),
                         "ShopApp production recovered 2026-12-27 04:30Z")



def grades(health="healthy", cluster="healthy"):
    reasons = [] if cluster == "healthy" else ["pod p1 restarted 1 time within 1800s"]
    return {"health": health, "cluster": {"state": cluster, "reasons": reasons}}


class RoundTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.state = Path(self.dir.name) / "last_state.json"
        self.texts, self.check_ins, self.triages = [], [], []

    def tearDown(self):
        self.dir.cleanup()

    def round(self, seen, triage=None, send=None, check_in=None):
        def default_triage(target, state):
            self.triages.append((target, state))
            return {"claims": [{"text": "The pod was OOMKilled.", "cites": ["E3"]}]}
        return run_round(
            targets=list(seen), grade=lambda t: seen[t],
            run_triage=triage or default_triage,
            send=send or self.texts.append,
            check_in=check_in or (lambda: self.check_ins.append(1)),
            clock=lambda: "2026-12-27T03:10:00Z",
            state_path=self.state, app_name="ShopApp")

    def test_all_healthy_checks_in_and_sends_nothing(self):
        result = self.round({"production": grades(), "staging": grades()})
        self.assertEqual((self.texts, self.check_ins), ([], [1]))
        self.assertTrue(result["checked_in"])

    def test_degraded_texts_once_and_does_not_check_in(self):
        seen = {"production": grades(cluster="degraded"), "staging": grades()}
        self.round(seen)
        self.round(seen)
        self.assertEqual(len(self.texts), 1)
        self.assertIn("DEGRADED", self.texts[0])
        self.assertEqual(self.check_ins, [])
        self.assertEqual(self.triages, [("production", "degraded")])

    def test_unknown_does_not_check_in(self):
        self.round({"production": grades(cluster="unknown")})
        self.assertEqual((self.texts, self.check_ins), ([], []))

    def test_ai_failure_still_texts_the_rules(self):
        def broken(target, state):
            raise TimeoutError("DeepSeek")
        self.round({"production": grades(cluster="degraded")}, triage=broken)
        self.assertIn("Rules: pod p1 restarted", self.texts[0])
        self.assertTrue(self.texts[0].endswith("AI: unavailable"))

    def test_failed_text_is_retried_next_round(self):
        def broken(text):
            raise ConnectionError("Twilio")
        seen = {"production": grades(cluster="down")}
        result = self.round(seen, send=broken)
        self.assertEqual(result["problems"], ["diagnose production: ConnectionError"])
        self.assertEqual(read_state(self.state), {})
        self.round(seen)
        self.assertEqual(len(self.texts), 1)

    def test_recovery(self):
        self.round({"production": grades(cluster="down")})
        self.round({"production": grades()})
        self.assertEqual(self.texts[-1], "ShopApp production recovered 2026-12-27 03:10Z")
        self.assertEqual(self.check_ins, [1])

    def test_check_in_failure_is_noted_not_raised(self):
        def broken():
            raise OSError("UptimeRobot")
        result = self.round({"production": grades()}, check_in=broken)
        self.assertEqual(result["problems"], ["check-in: OSError"])
        self.assertEqual(read_state(self.state), {"production": "healthy"})


if __name__ == "__main__":
    unittest.main()
