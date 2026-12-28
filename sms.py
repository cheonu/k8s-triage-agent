"""Send one text message to the fixed alert phone, through Twilio.

The recipient and sender come only from the environment, never from the
AI. The AI's diagnosis may only fill the message body, and is cut to
MAX_CHARS so a runaway answer cannot become many billed messages.
"""
from __future__ import annotations

import base64
import urllib.parse
import urllib.request
from typing import Any, Callable, Mapping

MAX_CHARS = 320        # two SMS pieces of 160
API = "https://api.twilio.com/2010-04-01/Accounts/{account}/Messages.json"
NEEDED = ("TWILIO_ACCOUNT_SID", "TWILIO_API_KEY_SID", "TWILIO_API_KEY_SECRET",
          "TWILIO_FROM_NUMBER", "ALERT_PHONE")


def cut(text: str) -> str:
    """At most MAX_CHARS characters; a cut text ends in an ellipsis."""
    if len(text) <= MAX_CHARS:
        return text
    return text[:MAX_CHARS-1] + "…"


def send_sms(text: str, environ: Mapping[str, str], *,
             opener: Callable[..., Any] = urllib.request.urlopen) -> None:
    missing = [name for name in NEEDED if not environ.get(name)]
    if missing:
        raise RuntimeError(f"SMS not configured, missing {missing}")
    form = urllib.parse.urlencode({"To": environ["ALERT_PHONE"],
                                   "From": environ["TWILIO_FROM_NUMBER"],
                                   "Body": cut(text)}).encode()
    pair = f"{environ['TWILIO_API_KEY_SID']}:{environ['TWILIO_API_KEY_SECRET']}"
    request = urllib.request.Request(
        API.format(account=environ["TWILIO_ACCOUNT_SID"]), data=form,
        method="POST",
        headers={"Authorization": "Basic " + base64.b64encode(pair.encode()).decode()})
    with opener(request, timeout=20) as response:
        if response.status not in (200, 201):
            raise RuntimeError(f"Twilio answered HTTP {response.status}")
