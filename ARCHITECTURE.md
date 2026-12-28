# Architecture: the triage agent in production

A small program on a separate VM checks your app (for example ShopApp) every 5
minutes. When something changes for the worse, it texts you a short diagnosis. When all is
well, it checks in to Healthchecks.io, so if the program itself dies, the
missing check-ins raise the alarm.

Think of a night-shift guard on rounds: look, compare with the last round,
phone the boss only when something changed, and sign the logbook every
round. If the guard collapses, the logbook goes blank and someone notices.

## The round

```
 every 5 min: systemd timer on the watchdog VM (<zone>)
        │
        ▼
 1. GRADE      for each target: /healthz grade + cluster grade, the worse wins
        │      (collector.assess, assess_cluster; read-only; no AI)
        ▼
 2. COMPARE    decide(last, now) against runs/last_state.json
        │
        ├── changed to degraded/down ──► 3a. DIAGNOSE  triage() with DeepSeek
        │                                     │         (falls back to the rules alone)
        │                                     ▼
        │                                3b. TEXT      send_sms ──► ALERT_PHONE
        │
        ├── changed back to healthy ────► 3c. TEXT      "recovered" (no AI)
        │
        └── unchanged or unknown ───────► nothing
        ▼
 4. CHECK IN   only if every target is healthy ──► Healthchecks.io ping URL
        ▼
 5. SAVE       new states (unknown keeps the last known state)

 daily 00:30 UTC: upload finished trace days to the GCS bucket
```

Example with ShopApp: at 03:10 `production` was healthy and `staging` was
healthy. At 03:15 the checkout on `production` reports `checkout.ready` false.
The rules grade it `degraded`, the AI adds one cited claim, and one text goes
out: `ShopApp production DEGRADED ...`. The next rounds say nothing while it
stays degraded. When it recovers, one "recovered" text goes out and the
check-in resumes.
## Who tells you what

| What happened | You hear from | What you get |
|---|---|---|
| A target got worse | the agent, by SMS | state, the rules' reasons, one AI claim |
| A target recovered | the agent, by SMS | "recovered" |
| Something is not healthy, for any reason | Healthchecks.io | missed check-in alert |
| The VM, the network or the agent died | Healthchecks.io | missed check-in alert |
| The site stops answering | your uptime monitor, if you have one | its own down alert |

The agent cannot report its own death; the outsider does.

## The code, as a functional core and an imperative shell

All decisions are pure functions in `watch_round.py`, tested with plain
values. Only the shell touches the world.

| Piece | Kind | Job |
|---|---|---|
| `overall(health, cluster)` | core | the worse of two grades, by `RANK` |
| `decide(last, now)` | core | edge-triggered: act only on a change |
| `to_save(last, now)` | core | unknown keeps the last known state |
| `sms_text(...)`, `recovered_text(...)` | core | trusted rules line first, AI line last |
| `cut(text)` in `sms.py` | core | at most 320 characters |
| `run_round(...)` | shell | runs one round with whatever it is handed |
| `main()` | shell | builds the real pieces and hands them to `run_round` |
| `send_sms`, `check_in` | shell | Twilio and the heartbeat, through an injectable opener |

## Trust boundaries

| Boundary | Rule |
|---|---|
| AI output to SMS | The AI fills only the message body. Recipient and sender come from `.env`. Body is cut to 320 characters. |
| AI output to report | Claims must cite collected evidence, and every number in a claim must appear in that evidence. |
| Cluster | Its own read-only identity, `triage-watchdog`: get/list pods, logs, deployments, events in the app's namespaces (for ShopApp: `shop-production` and `shop-staging`). No secrets, no exec, no writes. |
| Google Cloud | The VM runs as `triage-watchdog@...`, with no project roles. It may only borrow `triage-trace-writer`, which may only add objects to one bucket. |
| Logs | `get_logs` stays off until two log reviews pass. |
| Heartbeat URL | A secret: never printed, never in an error message. |

## Failure handling

| Failure | Effect |
|---|---|
| DeepSeek down, timeout, token budget | text still sent, with `AI: unavailable` |
| Twilio down | no text; that target's state is not saved, so the next round retries |
| Cluster API unreachable | target is `unknown`: no text, no check-in, Healthchecks.io alerts |
| Missing setting at start | the round refuses to run (exit 2); no check-in, so Healthchecks.io alerts |
| A round hangs | systemd stops it after 4 minutes; rounds never overlap |

## On the VM

| Path | What | Owner, mode |
|---|---|---|
| `/opt/triage-agent/` | code | root:triage, 750 |
| `/opt/triage-agent/.venv/` | Python packages | root:triage |
| `/opt/triage-agent/.env` | secrets | triage, 600 |
| `/opt/triage-agent/kubeconfig` | `triage-watchdog` token | triage, 600 |
| `/opt/triage-agent/runs/` | state file, traces, caches | triage, 700 |
| `/etc/systemd/system/triage-*.{service,timer}` | the two jobs | from `deploy/watchdog/` |

The services run as the `triage` user, which has no login shell and no
sudo, and they may write only to `runs/`.

## Operating it

```bash
VM="gcloud compute ssh <vm> --zone <zone> --project <project> --command"
eval "$VM 'systemctl list-timers \"triage-*\" --no-pager'"          # next runs
eval "$VM 'journalctl -u triage-round --since -1h --no-pager -o cat'"  # last hour of rounds
eval "$VM 'sudo systemctl start triage-round.service'"               # one round now
eval "$VM 'sudo -u triage sh -c \"cd /opt/triage-agent && .venv/bin/python watch_round.py --test-sms\"'"
eval "$VM 'sudo systemctl disable --now triage-round.timer'"         # pause (Healthchecks.io will alert)
```

Update the code: commit, then repeat the copy and `install.sh` step in
`NEW_APP.md`. It never touches `.env`, the kubeconfig or `runs/`.

Revoke access, each on its own:

- Cluster: `kubectl -n default delete secret triage-watchdog-token`
- Twilio: delete the `triage-agent` API key in the Twilio Console
- Google Cloud: remove `triage-watchdog`'s token-creator role on the writer
- Heartbeat: delete or regenerate the check in Healthchecks.io

## Not built

- Repeat reminders while a problem lasts (one text per change only).
- Quoted-word citation checks (numbers only).
- `get_logs` (off until the second log review).
