# k8s-triage-agent

A read-only incident triage agent for an app that runs on Kubernetes. It
grades the app's `/healthz` endpoint and its cluster state with fixed rules,
asks an AI (DeepSeek) for a diagnosis that cites the evidence it was shown,
records what happened as traces, and offers the same read-only tools over MCP.
In production it runs every 5 minutes on a small watchdog VM, texts you
through Twilio only when a state changes, and checks in to Healthchecks.io
when everything is healthy.

Everything specific to one app lives in `app.json`. This repository ships
with an example app, **ShopApp**, an online shop with two targets,
`production` and `staging`. Copy the template, replace the ShopApp values
with yours, and the code does not change.

## What it does and does not do

It does:
- Collect health, deployment, pod and (optionally) log evidence, read-only.
- Grade each target `healthy`, `degraded`, `down` or `unknown` with rules,
  never with the AI.
- Ask the AI for a short diagnosis in which every claim cites a piece of
  collected evidence. Claims that cite nothing are dropped.
- Text you on a state change, and text again when it recovers.

It does not:
- Restart, deploy, delete, edit or write anything in your cluster.
- Let the AI choose the state. The rules decide; the AI explains.
- Watch trends or uptime. One run is one sample.

## Safety model

These rules are the point of the design. Keep them when you adapt it.

- **Read-only.** The agent observes. It does not restart, deploy, delete,
  edit configuration, or message your customers. The cluster identity can
  only get and list pods, pod logs, events and deployments. No secrets, no
  exec, no port-forward, no writes.
- **Evidence only.** Every claim in an assessment or diagnosis cites a field
  or a log line that was actually collected. No evidence, no claim. When the
  evidence cannot support a conclusion, the answer is `unknown`.
- **Approval before writes.** If a write action is ever added, a person
  approves that specific action first, and the approval is logged. There is
  no standing permission.
- **`model_visible_fields` is an allowlist.** In `app.json`, only the health
  fields listed there are shown to the AI. A field you do not list never
  reaches it, including a field the server adds later. Do not list the store
  name or anything a customer typed.
- **`get_logs` is off until two log reviews pass.** The tool is disabled
  unless `TRIAGE_ENABLE_LOGS` is set. Set it only after you have read every
  kept line from two collections (see `NEW_APP.md`, step 3). Logs are
  filtered by `conversation_prefixes`, and masking covers phone-shaped digit
  runs and Twilio SIDs, not names or addresses, so masking is partial.
- **Per-copy credentials.** Each copy of the agent gets its own
  `triage-reader` identity, trace bucket, API keys and heartbeat check. A
  leak in one copy cannot reach another.
- **Secrets stay out of git.** They live in `.env` and in a kubeconfig, both
  git-ignored. The heartbeat URL is a secret: it is never printed and never
  put in an error message.
- **Approved outputs only.** The AI fills only the body of a text message.
  The recipient and sender come from `.env`, and the body is cut to 320
  characters.

## Quick start with ShopApp

Python 3.11 or newer.

```bash
cd k8s-triage-agent
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# Run the tests: all fake responses, no network
.venv/bin/python -m unittest discover -s tests

# Check the configuration loads
.venv/bin/python -c "import current_app; print(current_app.APP.app.service_name)"
# prints: shopapp-triage

# Collect health evidence for one URL, with a short timeout
.venv/bin/python collector.py --url https://shop.example.com/healthz --timeout 3
```

`shop.example.com` is a placeholder. Without a real server the collector
prints an evidence record with an `error` and the state `down`; it does not
crash.

To read a real cluster you need the read-only identity first:

```bash
# Once, by a person with admin access. Edit the namespaces in the file first.
kubectl apply -f k8s/triage-reader-rbac.yaml

# Build a kubeconfig from the triage-reader token, then:
export TRIAGE_KUBECONFIG=~/.kube/config-triage-reader
.venv/bin/python live_collector.py --target staging
```

Without `TRIAGE_KUBECONFIG` the collector refuses to run. It never falls
back to another credential.

Then add your keys and run a triage or the evals:

```bash
cp .env.example .env        # fill in the values you need; never commit it
.venv/bin/python triage_cli.py --target staging --alert "staging looks down"
.venv/bin/python evals.py   # 11 fault cases, real AI, a fraction of a cent per case
```

## How to adapt it

1. Follow `NEW_APP.md`. It is an ordered checklist from "use the template"
   to "timers running".
2. Edit `app.json`: app name and slug, health fields, which fields the AI
   may see, the conversation prefixes that keep personal text out of logs,
   and one entry per target.
3. Replace `tests/fixtures/` with captures from your own cluster
   (`capture_k8s_samples.py`), then update `evals.py` and the tests that pin
   ShopApp values. Keep `tests/app_fixtures.py` (`ledger()`): it is a second,
   made-up app that proves nothing is hard-coded.
4. Do not change the Python code to change the app.

## Layout

| Path | What it is |
|---|---|
| `app.json`, `app_config.py`, `current_app.py` | the one app description, its checker, and the loaded result |
| `collector.py` | fetches `/healthz` and grades it |
| `k8s_reader.py`, `log_reader.py`, `live_collector.py` | deployment, pod and log evidence through kubectl |
| `cluster_assess.py` | grades deployment and pods |
| `triage.py`, `deepseek_model.py`, `citations.py`, `evidence.py` | the AI loop, the model client, claim checking, the evidence log |
| `mcp_server.py`, `server_settings.py` | read-only MCP tools over stdio |
| `tracing.py`, `show_trace.py`, `send_to_jaeger.py`, `upload_traces.py` | traces to JSONL, reading them, Jaeger, GCS upload |
| `watch_round.py`, `sms.py` | one watchdog round, and the Twilio text |
| `evals.py` | 11 fault cases scored against the AI |
| `capture_k8s_samples.py` | makes test fixtures from a cluster |
| `k8s/triage-reader-rbac.yaml` | the read-only identities |
| `deploy/watchdog/` | systemd units and `install.sh` for the watchdog VM |
| `gcs/traces-lifecycle.json` | trace bucket lifecycle rule |
| `tests/` | the suite, fixtures under `tests/fixtures/{production,staging}` |

`ARCHITECTURE.md` describes the production round, the trust boundaries and
how to operate it.

## What comes out

`collector.py` prints one JSON document. Each result pairs the evidence with
the assessment drawn from it.

```json
{
  "evidence": {
    "url": "https://shop.example.com/healthz",
    "collected_at": "2026-12-11T15:33:29Z",
    "latency_ms": 182.4,
    "http_status": 200,
    "fields": {"status": "ok", "database": {"ok": true, "orders": 12}},
    "error": null
  },
  "assessment": {
    "state": "healthy",
    "reasons": ["http_status is 200", "status is 'ok'"]
  }
}
```

States: `healthy`; `degraded` (answering, but a named subsystem reports a
problem); `down` (unreachable or a 5xx); `unknown` (answered in a way that
cannot honestly be interpreted, such as malformed JSON or a missing field).

`live_collector.py` adds a `cluster_state` per target, graded from its
deployment and pods (logs are not part of the grade). Its exit code is:

- 1: a target is down or degraded.
- 2: otherwise, a state is unknown or a source could not be collected. Look
  at the tool (for example a tunnel), not the service.
- 0: every target healthy and every source collected.

A real finding wins, so a logs failure on one target never hides an outage
on another. `collector.py` exits 0 only when every target is healthy.

## Ideas behind the code

- **Evidence is a record.** Every record has the same keys. A timeout and a
  perfect 200 differ only in values, with `null` where nothing was seen, so
  code that reads evidence never asks which shape it got. Fields are copied
  through an allowlist, which fails closed when a server adds a field.
- **Collect and assess are separate.** `collect` touches the network.
  `assess` is a pure function of the evidence. That makes the rules
  testable offline, lets you re-grade old evidence, and lets you check every
  AI claim against a record the AI did not write.
- **Injectable opener.** `collect` takes an `opener` that defaults to
  `urllib.request.urlopen`. Tests pass a small fake. No mocking library.
- **Readers are pure functions.** `read_deployment`, `read_pods` and
  `read_logs` take data and a `collected_at` string. They never call kubectl
  or read the clock; `live_collector` injects both.
- **Wrong shape raises, missing fields are evidence.** Passing `read_pods` a
  Deployment is a bug and raises `ValueError`. A pod with no start time is a
  real state and gives `None`.
- **Probe noise is counted, not stored.** Healthy `/healthz` probe lines get
  a summary (count, first, last, largest gap). Failed probes are kept in
  full.
- **Accounting.** Every log line read ends up in exactly one place, and
  `lines_read` equals the sum of those places.
- **Desired and running image.** The Deployment says what should run, the
  pod says what does. Comparing the two, and generation with observed
  generation, happens where evidence is assembled.

## Limits

- Health says what state, never what cause. A healthy `/healthz` does not
  prove a checkout works end to end. One run is one sample, not uptime.
- Cumulative counters such as `sms.failed` are recorded but not graded,
  because they count since boot.
- Conversation filtering matches message prefixes. Read a sample of kept log
  lines before trusting it unattended.
- `kubectl logs deployment/...` reads one pod.
- `capture_k8s_samples.py` copies only allowlisted fields. Fake the
  namespace, pod names, digests and condition messages before you commit its
  output.

## License

MIT. See `LICENSE`.
