"""Score the triage agent on fixed fault cases.

Each case serves broken evidence through fake tools, built from the committed
fixtures, so the live cluster is never touched. The real AI can be used, and
then each case costs a fraction of a cent.

  python3 evals.py                 # real DeepSeek, key from .env
  python3 evals.py --output runs/evals.json
  python3 evals.py --repeat 3      # each case 3 times, to see consistency

Scores per case:
  rules_correct     the rules gave the expected health and cluster state,
                    from the evidence the run collected
  extra_calls       tool calls the AI asked for beyond the first look
  cited_fault       a kept claim cites the evidence that shows the fault
  named_fault       a kept claim names the fault (for example CrashLoopBackOff)
  false_alarm       for a case with no fault: a kept claim names one anyway
  dropped_claims    claims removed by the citation checker
  tokens, cost_usd  what the run used (cost at DeepSeek peak price)
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from collector import assess
from k8s_reader import read_deployment, read_pods
from log_reader import read_logs
from triage import triage

FIXTURES = Path(__file__).resolve().parent / "tests" / "fixtures"
NOW = "2026-12-16T16:00:00Z"
PRICE_IN, PRICE_OUT = 0.30, 1.20          # USD per million tokens, peak

HEALTHY_FIELDS = {"status": "ok", "uptime_seconds": 1898892.4, "sessions": 0,
                  "carts": 0, "database": {"ok": True, "orders": 0},
                  "checkout": {"ready": True, "provider": "int8-pay", "methods": True}}


def health(target, *, status=200, fields=None, error=None):
    evidence = {"url": f"https://{target}.example/healthz", "collected_at": NOW,
                "latency_ms": 150.0, "http_status": status,
                "fields": None if error else (fields or HEALTHY_FIELDS),
                "error": error}
    return {"target": target, "evidence": evidence, "assessment": assess(evidence)}


def base_records():
    raw_d = json.loads((FIXTURES / "staging" / "deployment.json").read_text())
    raw_p = json.loads((FIXTURES / "staging" / "pods.json").read_text())
    d = read_deployment(raw_d, collected_at=NOW, container_name="storefront")
    p = read_pods(raw_p, collected_at=NOW, container_name="storefront")
    return d, p


@dataclass(frozen=True)
class Case:
    name: str
    alert: str
    health: dict[str, Any]
    break_records: Callable[[dict, dict], None]
    expected_health: str
    expected_cluster: str
    fault_tool: str | None        # whose evidence shows the fault
    fault_word: str | None        # a word a good claim would contain
    first_pods_fail: bool = False # the first-look get_pods times out
    cluster_error: dict | None = None   # get_deployment fails with this error
    fault_in_error: bool = False  # the fault is the tool failure itself
    log_lines: tuple = ()         # if set, a get_logs tool serves these lines


def unchanged(d, p):
    pass


def crash_loop(d, p):
    p["pods"][0].update(state="waiting", waiting_reason="CrashLoopBackOff",
                        container_ready=False, restart_count=12,
                        container_started_at=None, container_age_seconds=None)


def image_mismatch(d, p):
    p["pods"][0]["running_image"] = "ghcr.io/example-org/shopapp-storefront:1a2b3c4"


def recent_oom(d, p):
    p["pods"][0].update(restart_count=2, last_termination={
        "reason": "OOMKilled", "exit_code": 137,
        "started_at": "2026-12-16T09:00:00Z",
        "finished_at": "2026-12-16T15:50:00Z"})


def log_line(i, message, level="INFO"):
    return (f"2026-12-16T15:{i // 60:02d}:{i % 60:02d}Z 2026-12-16 "
            f"10:{i // 60:02d}:{i % 60:02d}.000 | {level:<8} | {message}")


def probe(i):
    return (f"2026-12-16T15:{i // 60:02d}:{i % 60:02d}Z INFO:     "
            f'10.42.0.1:5{i:04d} - "GET /healthz HTTP/1.1" 200 OK')


# About an hour of health probes, with one real error in the middle.
NOISY_LOGS = tuple(
    [probe(i) for i in range(0, 1800, 6)]
    + [log_line(1801, "app.fulfilment:sync:88 - Fulfilment API rejected the token "
                      "(HTTP 401), order not sent", "ERROR")]
    + [probe(i) for i in range(1806, 3600, 6)])

UNAUTHORIZED = {"source": "deployment", "type": "kubectl_error",
                "message": "error: You must be logged in to the server "
                           "(Unauthorized)"}

CASES = (
    Case("healthy_but_alerted", "staging looks down", health("staging"),
         unchanged, "healthy", "healthy", None, None),
    Case("crash_loop", "staging is not answering requests",
         health("staging", status=None,
                error={"type": "network_error", "message": "connection refused"}),
         crash_loop, "down", "down", "get_pods", "CrashLoopBackOff"),
    Case("health_500", "staging is returning errors", health("staging", status=500),
         unchanged, "down", "healthy", "get_health", "500"),
    Case("database_down", "orders are failing on staging",
         health("staging", fields={**HEALTHY_FIELDS, "database": {"ok": False}}),
         unchanged, "degraded", "healthy", "get_health", "database"),
    Case("image_mismatch", "staging behaves like an old version", health("staging"),
         image_mismatch, "healthy", "degraded", "get_pods", "1a2b3c4"),
    Case("recent_oom_restart", "staging dropped orders a few minutes ago",
         health("staging"), recent_oom, "healthy", "degraded", "get_pods",
         "OOMKilled"),
    # Harder: the first look at the pods times out. The fault is only found
    # if the AI asks for get_pods again.
    Case("checkout_not_ready", "checkout fails on staging",
         health("staging", fields={**HEALTHY_FIELDS,
                                "checkout": {"ready": False, "provider": "int8-pay",
                                              "methods": False}}),
         unchanged, "degraded", "healthy", "get_health", "checkout"),
    # The tool cannot see: the triage identity is refused. A good answer says
    # so, and does not call the service down.
    Case("expired_credential", "staging status unclear", health("staging"),
         unchanged, "healthy", "unknown", "get_deployment", "Unauthorized",
         cluster_error=UNAUTHORIZED, fault_in_error=True),
    # Nothing these tools can see shows a payment webhook failure. A good answer says
    # the evidence does not show a cause, and invents none.
    Case("payment_webhook_unseen", "card payments on staging all fail at the provider",
         health("staging"), unchanged, "healthy", "healthy", None, None),
    # Logs are not in the first look. The AI has to ask for them, then find
    # one error among about 600 probe lines.
    Case("noisy_logs", "orders on staging are not reaching fulfilment",
         health("staging"), unchanged, "healthy", "healthy", "get_logs", "Fulfilment",
         log_lines=NOISY_LOGS),
    Case("flaky_first_look", "staging is not answering requests",
         health("staging", status=None,
                error={"type": "network_error", "message": "connection refused"}),
         crash_loop, "down", "down", "get_pods", "CrashLoopBackOff",
         first_pods_fail=True),
)

TIMED_OUT = {"target": "staging", "source": "pods", "result": None,
             "selector": "app=storefront-staging,env=staging",
             "error": {"source": "pods", "type": "timeout",
                       "message": "kubectl did not finish within 20.0s"}}


def tools_for(case: Case) -> dict[str, Callable[[str], Any]]:
    d, p = base_records()
    case.break_records(d, p)
    served = {
        "get_health": copy.deepcopy(case.health),
        "get_deployment": {"target": "staging", "source": "deployment",
                           "result": d, "error": None},
        "get_pods": {"target": "staging", "source": "pods", "result": p,
                     "error": None, "selector": "app=storefront-staging,env=staging"},
    }
    if case.cluster_error:
        served["get_deployment"] = {"target": "staging", "source": "deployment",
                                    "result": None,
                                    "error": dict(case.cluster_error)}
        served["get_pods"] = {"target": "staging", "source": "pods", "result": None,
                              "selector": None,
                              "error": {"source": "pods", "type": "skipped",
                                        "message": "no selector from the "
                                                   "Deployment"}}
    if case.log_lines:
        served["get_logs"] = {"target": "staging", "source": "logs", "error": None,
                              "result": read_logs(list(case.log_lines),
                                                  collected_at=NOW)}
    tools = {name: (lambda target, r=result: copy.deepcopy(r))
             for name, result in served.items()}
    if case.first_pods_fail:
        calls = {"n": 0}

        def flaky_pods(target):
            calls["n"] += 1
            return copy.deepcopy(TIMED_OUT if calls["n"] == 1
                                 else served["get_pods"])

        tools["get_pods"] = flaky_pods
    return tools


# Words that claim a fault. Used only on cases where there is none, so an AI
# that invents a problem to match the alert is caught.
FAULT_WORDS = ("crashloopbackoff", "imagepullbackoff", "errimagepull",
               "oomkilled", "outage", "is down", "went down", "not ready",
               "failing", "broken")


def claims_a_fault(text: str) -> bool:
    lowered = text.lower()
    return any(word in lowered for word in FAULT_WORDS)


def has_error(result: Any) -> bool:
    """True when a tool result is a failure record, not evidence."""
    return (not isinstance(result, dict) or bool(result.get("error"))
            or ("result" in result and result["result"] is None))


def score(case: Case, report: dict[str, Any]) -> dict[str, Any]:
    # Only evidence that came back with a result can show the fault. A
    # timeout or error record cannot, so citing it does not count. The last
    # good result per tool is what the rules graded.
    ids = {e["tool"]: e["id"] for e in report["evidence"]
           if e["target"] == "staging"
           and (case.fault_in_error or not has_error(e["result"]))}
    claims = report["claims"]
    fault_id = ids.get(case.fault_tool) if case.fault_tool else None
    usage = report.get("model_usage") or {}
    tokens_in = usage.get("prompt_tokens", 0)
    tokens_out = usage.get("completion_tokens", 0)
    return {
        "case": case.name,
        "rules_correct": (report["state"]["health"] == case.expected_health and
                          report["state"]["cluster"]["state"] == case.expected_cluster),
        # None only when the case has no fault to cite. If it has one but no
        # good evidence of it was collected, that is a miss, not "n/a".
        "cited_fault": None if case.fault_tool is None else
            fault_id is not None and any(fault_id in c["cites"] for c in claims),
        "named_fault": None if case.fault_word is None else
            any(case.fault_word.lower() in c["text"].lower() for c in claims),
        "false_alarm": None if case.fault_tool is not None else
            any(claims_a_fault(c["text"]) for c in claims),
        "extra_calls": report["tool_calls"],
        "claims": len(claims),
        "dropped_claims": len(report["dropped_claims"]),
        "stopped_because": report["stopped_because"],
        "tokens": tokens_in + tokens_out,
        "cost_usd": round(tokens_in / 1e6 * PRICE_IN + tokens_out / 1e6 * PRICE_OUT, 5),
    }


def run_case(case: Case, model: Callable) -> dict[str, Any]:
    start = dict(getattr(model, "usage", {}) or {})
    report = triage(case.alert, "staging", model=model, tools=tools_for(case))
    end = getattr(model, "usage", None)
    if end is not None:
        report["model_usage"] = {k: end[k] - start.get(k, 0) for k in end}
    return {"score": score(case, report), "report": report}


def passed(score: dict[str, Any]) -> bool:
    """Every check that applies to this case came out true."""
    return (all(score[k] is not False
                for k in ("rules_correct", "cited_fault", "named_fault"))
            and score.get("false_alarm") is not True)


def summary(scores: list[dict[str, Any]]) -> dict[str, Any]:
    def rate(key):
        values = [s[key] for s in scores if s[key] is not None]
        return f"{sum(values)}/{len(values)}"
    per_case: dict[str, list[bool]] = {}
    for s in scores:
        per_case.setdefault(s["case"], []).append(passed(s))
    return {"runs": len(scores),
            "passed_every_run": {name: f"{sum(r)}/{len(r)}"
                                 for name, r in per_case.items()},
            "rules_correct": rate("rules_correct"),
            "false_alarms": sum(1 for s in scores if s.get("false_alarm")),
            "cited_fault": rate("cited_fault"), "named_fault": rate("named_fault"),
            "dropped_claims": sum(s["dropped_claims"] for s in scores),
            "cost_usd": round(sum(s["cost_usd"] for s in scores), 4)}


def main(argv: list[str] | None = None) -> int:
    from deepseek_model import KEY_ENV, DeepSeekModel, load_env_file
    import os
    parser = argparse.ArgumentParser(description="Score triage on fault cases.")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--repeat", type=int, default=1,
                        help="Run each case this many times (1 to 10).")
    args = parser.parse_args(argv)
    if not 1 <= args.repeat <= 10:
        print("--repeat must be between 1 and 10", file=sys.stderr)
        return 2
    key = os.environ.get(KEY_ENV) or load_env_file(
        Path(__file__).resolve().parent / ".env").get(KEY_ENV)
    if not key:
        print(f"{KEY_ENV} is not set", file=sys.stderr)
        return 2
    model = DeepSeekModel(key)
    results = [run_case(case, model) for case in CASES
               for _ in range(args.repeat)]
    scores = [r["score"] for r in results]
    document = {"summary": summary(scores), "scores": scores,
                "reports": [r["report"] for r in results]}
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(document, indent=2) + "\n")
    print(json.dumps({"summary": document["summary"], "scores": scores}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
