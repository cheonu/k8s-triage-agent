"""Token budget tests. A scripted AI that reports token use. No network."""
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import triage as triage_module  # noqa: E402
from triage import MAX_TOKENS, triage  # noqa: E402
from tests.test_triage import answer, fake_tools  # noqa: E402

CALL = {"call": {"tool": "get_pods", "target": "staging"}}


class CountingAI:
    """Replies in order, then repeats one reply. Reports tokens like DeepSeek."""

    def __init__(self, per_turn, *replies, repeat=CALL):
        self.per_turn = per_turn
        self.replies = list(replies)
        self.repeat = repeat
        self.turns = 0
        self.usage = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0}

    def __call__(self, request):
        self.turns += 1
        self.usage["calls"] += 1
        self.usage["prompt_tokens"] += self.per_turn * 2 // 3
        self.usage["completion_tokens"] += self.per_turn - self.per_turn * 2 // 3
        return self.replies.pop(0) if self.replies else self.repeat


def run(ai, **kw):
    calls = []
    return triage("staging looks down", "staging", model=ai,
                  tools=fake_tools(calls), **kw), calls


class BudgetTests(unittest.TestCase):
    def test_default_is_fifty_thousand(self):
        self.assertEqual(MAX_TOKENS, 50_000)
        report, _ = run(CountingAI(1000, answer()))
        self.assertEqual(report["token_budget"], 50_000)

    def test_a_runaway_loop_stops_at_the_budget(self):
        ai = CountingAI(30_000)                  # always asks for another call
        report, calls = run(ai, max_tokens=50_000)
        self.assertEqual(report["stopped_because"], "token_budget")
        self.assertEqual(ai.turns, 2)            # 30k, then 60k
        self.assertEqual(report["tool_calls"], 1)  # the 2nd call is never run
        self.assertEqual(len(calls), 3 + 1)
        self.assertEqual(report["tokens_used"], 60_000)

    def test_reaching_the_limit_exactly_stops(self):
        report, _ = run(CountingAI(50_000), max_tokens=50_000)
        self.assertEqual(report["stopped_because"], "token_budget")
        self.assertEqual(report["tool_calls"], 0)

    def test_just_under_the_limit_carries_on(self):
        report, _ = run(CountingAI(49_999, CALL, answer()), max_tokens=100_000)
        self.assertEqual(report["stopped_because"], "answered")

    def test_a_finished_answer_is_kept_even_over_budget(self):
        report, _ = run(CountingAI(80_000, answer(
            {"text": "pods fine", "cites": ["E3"]})), max_tokens=50_000)
        self.assertEqual(report["stopped_because"], "answered")
        self.assertEqual([c["text"] for c in report["claims"]], ["pods fine"])
        self.assertGreater(report["tokens_used"], report["token_budget"])

    def test_garbage_replies_burn_the_budget_too(self):
        ai = CountingAI(30_000, repeat="nonsense")
        report, _ = run(ai, max_tokens=50_000)
        self.assertEqual(report["stopped_because"], "token_budget")
        self.assertEqual(ai.turns, 2)

    def test_budget_is_per_run_not_per_model(self):
        ai = CountingAI(30_000, answer(), answer())
        for _ in range(2):
            report, _ = run(ai, max_tokens=50_000)
            self.assertEqual(report["stopped_because"], "answered")
            self.assertEqual(report["tokens_used"], 30_000)
        self.assertEqual(ai.usage["prompt_tokens"] + ai.usage["completion_tokens"],
                         60_000)

    def test_an_earlier_run_does_not_eat_into_the_next_runs_budget(self):
        # Run 1 uses 30k and answers. Run 2 asks for a tool at 30k, which is
        # under its own 50k, so it must go ahead. Counted as a running total
        # (60k) it would be stopped, wrongly, before running the tool.
        ai = CountingAI(30_000, answer(), CALL, answer())
        run(ai, max_tokens=50_000)
        report, _ = run(ai, max_tokens=50_000)
        self.assertEqual(report["stopped_because"], "answered")
        self.assertEqual(report["tool_calls"], 1)

    def test_a_model_that_does_not_count_tokens_is_not_stopped_early(self):
        class NoUsage:
            def __call__(self, request):
                return answer()
        report, _ = run(NoUsage(), max_tokens=1)
        self.assertEqual(report["stopped_because"], "answered")
        self.assertEqual(report["tokens_used"], 0)

    def test_the_step_limit_still_applies_under_budget(self):
        report, _ = run(CountingAI(10), max_tokens=50_000, max_steps=3)
        self.assertEqual(report["stopped_because"], "step_limit")
        self.assertEqual(report["tool_calls"], 3)

    def test_invalid_budgets_are_refused(self):
        for bad in (0, -1, 1.5, "50000", None, True):
            with self.assertRaises(ValueError, msg=repr(bad)):
                run(CountingAI(1, answer()), max_tokens=bad)

    def test_the_budget_is_in_the_trace(self):
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
            InMemorySpanExporter)
        exporter = InMemorySpanExporter()
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        run(CountingAI(30_000), max_tokens=50_000,
            tracer=provider.get_tracer("t"))
        root = next(s for s in exporter.get_finished_spans() if s.name == "triage")
        self.assertEqual(root.attributes["triage.tokens_used"], 60_000)
        self.assertEqual(root.attributes["triage.token_budget"], 50_000)
        self.assertEqual(root.attributes["triage.stopped_because"], "token_budget")


if __name__ == "__main__":
    unittest.main()
