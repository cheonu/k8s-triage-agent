# Setting up the agent for a new app

Each app gets its own copy of this project. Do the steps in order. Do not
skip step 2: it decides what personal data could reach the AI and the logs.

## 1. Use the template

- On GitHub, choose "Use this template", or clone the repository and run
  `rm -rf .git && git init`. Name your copy after the app, for example
  `myapp-triage-agent`.
- Delete `runs/` and `.env` if they exist. Never copy them from another copy.
- Make a new virtual environment and install `requirements.txt`.
- The example app is ShopApp. Its values are shown in brackets below.

## 2. Write `app.json` (privacy first)

Start with `app.conversation_prefixes`. Any log line that starts with one of
these is treated as a conversation line, and its text is never kept. Read
the new app's real logs and list every kind of line that holds personal
words: what a customer said, a name, a phone number, a message.

- Prefixes must be lowercase.
- An empty list is allowed only if the app has no such lines. Say so on
  purpose, do not leave it empty by accident.
- [ShopApp: `customer:`, `assistant:`, `order note:`, `chat transcript:`.]

Then fill in the rest:

| Section | What to put |
|---|---|
| `app` | `name`, `slug` (the MCP service is `<slug>-triage`), `description`, `health_note` |
| `cluster` | `allowed_api_servers`: the only Kubernetes API addresses this copy may talk to |
| `health` | the fields your health endpoint returns, which fields the AI may see (`model_visible_fields`), the status field, its OK value, and fields that must be true |
| `targets` | one entry per environment: `host`, `health_url`, `namespace`, `workload`, `container_name`, `restart_settle_seconds` |

Notes:

- `model_visible_fields` is an allowlist. A field not listed never goes to
  the AI. Do not list business names or anything a customer typed.
- Unknown keys are refused, and nothing important has a default.
- Check it loads: `.venv/bin/python -c "import current_app; print(current_app.APP.app.service_name)"`
  [ShopApp prints `shopapp-triage`.]

## 3. Make credentials for this app only

- Create a `triage-reader` ServiceAccount, with read-only RBAC, in the new
  app's cluster. Use `k8s/triage-reader-rbac.yaml` as the starting point and
  change the namespaces.
- Check it: reading secrets must answer Forbidden.
- Save a kubeconfig for it and set `TRIAGE_KUBECONFIG` to its path.
- Keep `TRIAGE_ENABLE_LOGS` unset. `get_logs` stays off until two reviews
  pass. A review: make test requests with a made-up name, address and phone
  number, collect, and read every kept line yourself. The second review is
  on a busier day with several real customers. Any leak found means fix
  `conversation_prefixes`, then start again from review 1. Lines that
  repeat the customer's words, such as the app's own replies, are
  the easy ones to miss.

## 4. Make the trace bucket and writer

- New GCS bucket for this app: versioning on, public access prevention on,
  lifecycle from `gcs/traces-lifecycle.json`.
- New service account with `roles/storage.objectCreator` on that bucket only.
- Put `TRIAGE_TRACE_BUCKET` and `TRIAGE_TRACE_WRITER` in `.env`, with
  `DEEPSEEK_API_KEY` (or a key made for this app).
- `.env` is git-ignored. Never print its values.

## 5. Capture fixtures

Run `capture_k8s_samples.py` against the new cluster (see `--help`). It
reads servers and workload names from `app.json`. Look at each file it
writes under `tests/fixtures/` and remove anything that looks personal.

## 6. Rewrite the tests and evals

These still describe ShopApp and must be rewritten:

- `evals.py`: the 11 cases use the example container name (`storefront`),
  the example image name and the example pod selectors. Change them to the new app and
  keep the same fault shapes.
- Tests that read the example fixtures. Run the suite and fix each failure
  against the new fixtures, one at a time.
- `tests/app_fixtures.py` (`ledger()`) is a second made-up app used to prove
  nothing is hard-coded. Leave it.

## 7. Prove it works

1. `.venv/bin/python -m unittest discover -s tests` shows OK.
2. `live_collector.py` against the new cluster: exit 0 when all is healthy.
3. Add the MCP server (`mcp_server.py`, stdio) to your MCP client under the
   new service name.
4. `evals.py`: all cases pass, and note the cost.
5. One real triage run, then `show_trace.py` to read what the AI saw.

# Production: the watchdog VM

Values for ShopApp are shown in brackets, as an example.

## 8. Choose the VM

It must not fail with the app. Use a VM in another region from the app's
cluster, in the same Google Cloud project and network so it can reach the
Kubernetes API privately. [VM `watchdog` in `<zone-a>`; the cluster is in
`<zone-b>`.]

- Its private IP must be allowed to reach the API port by a firewall rule.
  [the `default-allow-internal` rule already allows your network's private
  range; check yours.]
- The API certificate must list the private address. Check from a machine
  that can reach the API:
  `echo | openssl s_client -connect <api>:6443 2>/dev/null | openssl x509 -noout -ext subjectAltName`
- Add `https://<private ip>:6443` to `allowed_api_servers` in `app.json`.
  [`https://10.0.0.10:6443`.]
- The VM needs Debian packages `python3-venv` and `kubectl`, and `gcloud`.

## 9. Give the VM its own Google identity

The VM must not run as the default compute account: it usually holds
Editor on the whole project.

1. Create a service account with no project roles. [`triage-watchdog`.]
2. Grant it `roles/iam.serviceAccountTokenCreator` on the trace writer
   account only, so it can borrow the writer and nothing else.
3. Stop the VM, attach the account with the `cloud-platform` scope, start it.
   Check first what else runs on the VM and whether it uses Google APIs.

## 10. Give the VM its own cluster identity

Add a second ServiceAccount to the RBAC file, bound to the same read-only
Roles, with its own token Secret. [`triage-watchdog` in
`k8s/triage-reader-rbac.yaml`.] Apply it, then check:

```bash
kubectl auth can-i list pods   -n <ns> --as=system:serviceaccount:default:triage-watchdog  # yes
kubectl auth can-i get secrets -n <ns> --as=system:serviceaccount:default:triage-watchdog  # no
```

## 11. Make the outside accounts

- **Twilio:** a new API key just for this agent, Restricted to
  Messaging, Messages create. If Twilio answers 401 code 8001, the key has
  no permission yet. Test the key without sending: a request with no body
  must answer 400 code 21602.
- **Healthchecks.io:** a check named `<slug>-triage-round`, period 5
  minutes, grace 10 minutes, with your alert channel on. Its ping URL is a
  secret.

## 12. Install

From the project folder on your own machine:

```bash
git archive --format=tar.gz -o /tmp/triage-agent.tgz HEAD
gcloud compute scp /tmp/triage-agent.tgz <vm>:/tmp/ --zone <zone> --project <project>
gcloud compute ssh <vm> --zone <zone> --project <project> \
  --command 'rm -rf /tmp/ta && mkdir /tmp/ta && tar -xzf /tmp/triage-agent.tgz -C /tmp/ta && sudo bash /tmp/ta/deploy/watchdog/install.sh'
```

`install.sh` creates the `triage` user and `/opt/triage-agent`, builds the
virtual environment and installs the systemd units. It never creates
secrets and never starts the timers. Run the same commands to update.

## 13. Put the secrets on the VM

Both files are written straight to the VM with owner-only mode, never
shown on screen. In zsh, name shell functions so they cannot clash with an
alias (for example `kadmin`, not `k`).

- `/opt/triage-agent/kubeconfig`: the `triage-watchdog` token and the
  cluster CA, pointing at the private API address. Refuse to send if the
  token is empty.
- `/opt/triage-agent/.env`, nine settings (`.env.example` lists every name; the other two,
  `TRIAGE_KUBECONFIG` and `TRIAGE_ENABLE_LOGS`, are not set here):

| Setting | Where it comes from |
|---|---|
| `DEEPSEEK_API_KEY` | DeepSeek; a key for this copy is better |
| `TRIAGE_TRACE_BUCKET`, `TRIAGE_TRACE_WRITER` | step 4 |
| `TWILIO_API_KEY_SID`, `TWILIO_API_KEY_SECRET` | step 11 |
| `TRIAGE_HEARTBEAT_URL` | step 11 |
| `TWILIO_ACCOUNT_SID`, `TWILIO_FROM_NUMBER`, `ALERT_PHONE` | your Twilio account and phone |

Check by name only:
`sudo awk -F= '{print $1, (length($0)>length($1)+1 ? "set" : "EMPTY")}' /opt/triage-agent/.env`

## 14. Prove it, then start the timers

1. Test text: `sudo -u triage sh -c "cd /opt/triage-agent && .venv/bin/python watch_round.py --test-sms"`.
   The text must arrive.
2. One round under systemd: `sudo systemctl start triage-round.service`,
   then `journalctl -u triage-round -n 5 -o cat`. Expect every target
   healthy, `checked_in: true`, no problems.
3. Start the timers within 15 minutes of that first check-in:
   `sudo systemctl enable --now triage-round.timer triage-upload.timer`.
4. Healthchecks.io shows the check up, with a ping every 5 minutes.

