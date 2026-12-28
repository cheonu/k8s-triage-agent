#!/usr/bin/env bash
# Install or update the triage agent on a watchdog VM. Run on the VM, as a
# user with sudo, from the unpacked project folder:
#   sudo bash deploy/watchdog/install.sh
#
# Safe to run again: it updates the code and units, and never touches
# .env, the kubeconfig or runs/ once they exist.
# It does not start the timers. Do that after the checks in NEW_APP.md:
#   sudo systemctl enable --now triage-round.timer triage-upload.timer
set -euo pipefail
SRC=$(cd "$(dirname "$0")/../.." && pwd)
DEST=/opt/triage-agent

id triage >/dev/null 2>&1 || useradd --system --home-dir "$DEST" \
  --shell /usr/sbin/nologin triage

install -d -o triage -g triage -m 0750 "$DEST"
install -d -o triage -g triage -m 0700 "$DEST/runs"

# Code: copy everything except local state and secrets.
tar -C "$SRC" --exclude=./.venv --exclude=./runs --exclude=./.env \
  --exclude=./.git --exclude='*/__pycache__' -cf - . \
  | tar -C "$DEST" --no-same-owner -xf -
chown -R root:triage "$DEST"
chmod -R g-w,o-rwx "$DEST"
chown -R triage:triage "$DEST/runs"

# Python packages, in the agent's own folder.
if [ ! -x "$DEST/.venv/bin/python" ]; then
  python3 -m venv "$DEST/.venv"
fi
"$DEST/.venv/bin/pip" install --quiet --upgrade pip
"$DEST/.venv/bin/pip" install --quiet -r "$DEST/requirements.txt"
chown -R root:triage "$DEST/.venv"

# Secrets are created by hand, never by this script. Check their modes.
for secret in "$DEST/.env" "$DEST/kubeconfig"; do
  if [ -e "$secret" ]; then
    chown triage:triage "$secret"
    chmod 0600 "$secret"
  else
    echo "note: $secret does not exist yet (see NEW_APP.md)" >&2
  fi
done

install -m 0644 "$SRC"/deploy/watchdog/triage-*.service \
  "$SRC"/deploy/watchdog/triage-*.timer /etc/systemd/system/
systemctl daemon-reload
echo "installed in $DEST. Timers not started."
