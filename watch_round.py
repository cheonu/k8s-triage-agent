"""One round of the watchdog: check, compare with last time, act, save.

This file starts with the pure part: deciding what to do from two dicts of
states. No network, no files, so every rule can be tested with plain values.

States: "healthy", "degraded", "down", "unknown".
  unknown  we could not see the target. No text, and the last known state
           is kept, so seeing it again later is not mistaken for a change.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request
from pathlib import Path
from typing import Any, Callable

from sms import cut


def decide(last: dict[str, str], now: dict[str, str]) -> list[tuple[str, str]]:
    """What to do this round, one (action, target) pair per target that needs it.

    last  states saved after the previous round; a target missing from it
          counts as healthy (the first round ever)
    now   states seen this round

    Actions:
      ("diagnose", target)   state changed to degraded or down, or between them
      ("recovered", target)  state changed back to healthy
    A target that is unknown, or unchanged, gets no action.
    """
    actions = []
    for target, state in now.items():
        before = last.get(target, "healthy")
        if state == "unknown":
            continue
        if state == before:
            continue
        if state == "healthy":
            actions.append(("recovered", target))
        else:
            actions.append(("diagnose", target))
    return actions


RANK = {"healthy": 0, "unknown": 1, "degraded": 2, "down": 3}


def overall(health: str, cluster: str) -> str:
    """One state from the /healthz grade and the cluster grade: the worse one.

    A confirmed problem (degraded, down) outranks unknown, so a failed tool
    can never hide a real finding.
    """
    if RANK[health] > RANK[cluster]:
        return health
    else:
        return cluster


BAD = ("degraded", "down")


def sms_text(report: dict, target: str, when: str, app_name: str) -> str:
    """The alert text: header, then the rules' reasons, then one AI claim.

    report    what triage() returned
    when      UTC time of the round, for example "2026-12-27T03:10:00Z";
              the trace file is named by its date
    app_name  the app, never a business name
    Trusted parts come first, because cut() trims the end.
    """
    health = report["state"]["health"]
    cluster = report["state"]["cluster"]
    reasons = list(cluster["reasons"]) if cluster["state"] in BAD else []
    if health in BAD:
        reasons.insert(0, f"/healthz {health}")
    claims = report.get("claims") or []
    header = (f"{app_name} {target} {overall(health, cluster['state']).upper()} "
              f"{when[:10]} {when[11:16]}Z")
    rules = "Rules: " + ("; ".join(reasons[:2]) or "none")
    ai = "AI: " + (claims[0]["text"] if claims else "no checked claim")
    if report.get("ai_error"):
        ai = "AI: unavailable"
    result = "\n".join([header, rules, ai])
    return cut(result)


def recovered_text(target: str, when: str, app_name: str) -> str:
    return f"{app_name} {target} recovered {when[:10]} {when[11:16]}Z"


def to_save(last: dict[str, str], now: dict[str, str]) -> dict[str, str]:
    """The states to write for next round: now's, except unknown keeps last's."""
    saved = dict(last)
    for target, state in now.items():
        if state != "unknown":
            saved[target] = state
    return saved


# ---------------------------------------------------------------- the shell
# Everything below touches the outside world: files, the cluster, /healthz,
# the AI, Twilio, the heartbeat. It makes no decisions of its own; those are
# all in the pure functions above.

STATE_FILE = Path(__file__).resolve().parent / "runs" / "last_state.json"


def read_state(path: Path) -> dict[str, str]:
    """Last round's states, or {} if there is no file or it is not readable."""
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def write_state(path: Path, states: dict[str, str]) -> None:
    """Write to a temporary file, then rename: a crash mid-write cannot
    leave a half-written state file behind."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(states, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def diagnose(target: str, grades: dict[str, Any], *,
             run_triage: Callable[[str, str], dict]) -> dict[str, Any]:
    """The round's own grades, plus the AI's claims if the AI worked."""
    report: dict[str, Any] = {"state": grades, "claims": []}
    try:
        found = run_triage(target, overall(grades["health"],
                                           grades["cluster"]["state"]))
        report["claims"] = found.get("claims") or []
    except Exception as exc:  # any AI failure falls back to the rules alone
        report["ai_error"] = type(exc).__name__
    return report


def run_round(*, targets: list[str],
              grade: Callable[[str], dict[str, Any]],
              run_triage: Callable[[str, str], dict],
              send: Callable[[str], None],
              check_in: Callable[[], None],
              clock: Callable[[], str],
              state_path: Path,
              app_name: str) -> dict[str, Any]:
    """One round. Never raises for a failing triage, text or check-in."""
    last = read_state(state_path)
    grades = {target: grade(target) for target in targets}
    now = {target: overall(g["health"], g["cluster"]["state"])
           for target, g in grades.items()}
    when = clock()
    sent, problems, unsent = [], [], []
    for action, target in decide(last, now):
        try:
            if action == "diagnose":
                report = diagnose(target, grades[target], run_triage=run_triage)
                text = sms_text(report, target, when, app_name)
            else:
                text = recovered_text(target, when, app_name)
            send(text)
            sent.append([action, target])
        except Exception as exc:
            problems.append(f"{action} {target}: {type(exc).__name__}")
            unsent.append(target)

    checked_in = False
    # Check in only when every target is healthy: a missed check-in is how
    # UptimeRobot learns that something is wrong, or that we are dead.
    if all(state == "healthy" for state in now.values()):
        try:
            check_in()
            checked_in = True
        except Exception as exc:
            problems.append(f"check-in: {type(exc).__name__}")

    saved = to_save(last, now)
    for target in unsent:            # a text that failed is retried next round
        if target in last:
            saved[target] = last[target]
        else:
            saved.pop(target, None)
    write_state(state_path, saved)
    return {"at": when, "now": now, "sent": sent, "problems": problems,
            "checked_in": checked_in}


# ---------------------------------------------------------------- main
# The plug board: builds the real grade, run_triage, send, check_in and
# clock, and hands them to run_round. Run by a systemd timer every 5 min.

HEARTBEAT_ENV = "TRIAGE_HEARTBEAT_URL"
ENV_FILE = Path(__file__).resolve().parent / ".env"
TRACE_DIR = Path(__file__).resolve().parent / "runs" / "traces"


def check_in(url: str, *,
             opener: Callable[..., Any] = urllib.request.urlopen) -> None:
    """Visit the heartbeat URL. The URL is a secret: it never goes into an
    error message, a log line or the round summary."""
    with opener(urllib.request.Request(url, method="GET"), timeout=15) as response:
        if response.status != 200:
            raise RuntimeError(f"heartbeat answered HTTP {response.status}")


def settings(environ: dict[str, str], test_sms: bool) -> list[str]:
    """Names of required settings that are missing. Empty means ready."""
    from sms import NEEDED as SMS_NEEDED
    needed = list(SMS_NEEDED)
    if not test_sms:
        needed += ["DEEPSEEK_API_KEY", "TRIAGE_KUBECONFIG", HEARTBEAT_ENV]
    return [name for name in needed if not environ.get(name)]


def main(argv: list[str] | None = None, *,
         environ: dict[str, str] | None = None,
         env_file: Path = ENV_FILE,
         opener: Callable[..., Any] = urllib.request.urlopen) -> int:
    import argparse
    from collector import assess, collect
    from current_app import APP
    from deepseek_model import DeepSeekModel, load_env_file
    from live_collector import collect_target, utc_now
    from server_settings import StartupError, settings_from_env
    from sms import send_sms
    from targets import TARGETS
    from triage import triage
    from triage_cli import build_tools
    from tracing import file_tracer_provider, open_private

    parser = argparse.ArgumentParser(description="One watchdog round.")
    parser.add_argument("--test-sms", action="store_true",
                        help="Send one test text and exit. No grading, no AI.")
    parser.add_argument("--state-file", type=Path, default=STATE_FILE)
    args = parser.parse_args(argv)

    # .env first, the real environment wins over it.
    env = {**load_env_file(env_file), **(os.environ if environ is None else environ)}
    missing = settings(env, args.test_sms)
    if missing:
        print(f"watch_round: not configured, missing {missing}", file=sys.stderr)
        return 2

    def send(text: str) -> None:
        send_sms(text, env, opener=opener)

    if args.test_sms:
        send(f"{APP.app.name} watchdog test {utc_now()[:16]}Z")
        print("watch_round: test text sent", file=sys.stderr)
        return 0

    try:
        kubectl = settings_from_env(env).kubectl
    except StartupError as exc:
        print(f"watch_round: {exc}", file=sys.stderr)
        return 2

    def grade(target: str) -> dict[str, Any]:
        config = TARGETS[target]
        health = assess(collect(config.health_url))["state"]
        cluster = collect_target(config, kubectl=kubectl,
                                 clock=utc_now)["cluster_state"]
        return {"health": health, "cluster": cluster}

    tracing: dict[str, Any] = {}      # opened only if a triage runs

    def run_triage(target: str, state: str) -> dict:
        if not tracing:
            tracing["stream"] = open_private(TRACE_DIR / f"{utc_now()[:10]}.jsonl")
            tracing["provider"] = file_tracer_provider(tracing["stream"])
        tracer = tracing["provider"].get_tracer(APP.app.service_name)
        return triage(f"watchdog round: {target} graded {state}", target,
                      model=DeepSeekModel(env["DEEPSEEK_API_KEY"]),
                      tools=build_tools(kubectl), tracer=tracer)

    try:
        summary = run_round(
            targets=list(TARGETS), grade=grade, run_triage=run_triage,
            send=send, check_in=lambda: check_in(env[HEARTBEAT_ENV], opener=opener),
            clock=utc_now, state_path=args.state_file, app_name=APP.app.name)
    finally:
        if tracing:
            tracing["provider"].shutdown()
            tracing["stream"].close()
    print(json.dumps(summary))
    return 1 if summary["problems"] else 0


if __name__ == "__main__":
    sys.exit(main())
