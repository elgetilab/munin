"""E-mail summary and webhook alarm for the weekly review. Both are optional:
unset settings skip quietly, and a failed send never fails the run (the
report on disk is the record)."""
from __future__ import annotations

import json
import logging
import os
import smtplib
import ssl
import urllib.request
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

log = logging.getLogger("munin-review")


def _env(name: str, fallback: str = "", default: str = "") -> str:
    return os.environ.get(name) or (os.environ.get(fallback) if fallback else "") or default


def send_mail(subject: str, body: str) -> bool:
    """REVIEW_SMTP_* (falling back to the auth service's SMTP_* names, so
    the same account can be reused) and REVIEW_MAIL_TO."""
    host = _env("REVIEW_SMTP_HOST", "SMTP_HOST")
    to = _env("REVIEW_MAIL_TO")
    if not host or not to:
        log.info("mail skipped: REVIEW_SMTP_HOST/SMTP_HOST or REVIEW_MAIL_TO unset")
        return False
    port = int(_env("REVIEW_SMTP_PORT", "SMTP_PORT", "587"))
    user = _env("REVIEW_SMTP_USERNAME", "SMTP_USERNAME")
    password = _env("REVIEW_SMTP_PASSWORD", "SMTP_PASSWORD")
    sender = _env("REVIEW_SMTP_SENDER", "SMTP_SENDER", user)
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = sender, to, subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=(sender.rpartition("@")[2] or "munin").strip(">"))
    msg.set_content(body)
    try:
        with smtplib.SMTP(host, port, timeout=30) as s:
            s.starttls(context=ssl.create_default_context())
            if user:
                s.login(user, password)
            s.send_message(msg)
        log.info("mail sent to %s via %s:%d", to, host, port)
        return True
    except (smtplib.SMTPException, OSError) as e:
        log.warning("mail failed: %s: %s", type(e).__name__, e)
        return False


def post_alarm(text: str) -> bool:
    """MUNIN_ALERT_WEBHOOK, in the payload shapes check-vllm-health.sh uses."""
    url = os.environ.get("MUNIN_ALERT_WEBHOOK", "").strip()
    if not url:
        return False
    fmt = os.environ.get("MUNIN_ALERT_FORMAT", "").strip()
    if not fmt:
        fmt = ("slack" if "hooks.slack.com" in url else
               "discord" if "discord.com/api/webhooks" in url or "discordapp.com/api/webhooks" in url else
               "ntfy" if "ntfy" in url else
               "gotify" if "gotify" in url or "/message?token=" in url else "json")
    text = f"[munin/review] {text}"
    if fmt == "ntfy":
        data, ctype = text.encode(), "text/plain"
    else:
        key = {"slack": "text", "discord": "content", "gotify": "message"}.get(fmt, "text")
        data, ctype = json.dumps({key: text}).encode(), "application/json"
    try:
        req = urllib.request.Request(url, data=data, headers={"Content-Type": ctype}, method="POST")
        urllib.request.urlopen(req, timeout=15).close()
        return True
    except OSError as e:
        log.warning("webhook failed: %s", type(e).__name__)
        return False
