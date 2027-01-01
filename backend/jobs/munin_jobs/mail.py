"""Mail when a job ends (section 2.7). SmtpMailer follows
backend/review/munin_review/notify.py: STARTTLS, optional login, never
raises. RecordingMailer keeps what would have been sent (tests, --fake)."""
from __future__ import annotations

import logging
import smtplib
import ssl
from dataclasses import dataclass
from datetime import datetime
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Any, Optional, Protocol

from .config import JobsConfig
from .product import PRODUCT

log = logging.getLogger("munin-jobs")


class Mailer(Protocol):
    def send(self, to: str, subject: str, body: str) -> bool: ...


@dataclass(frozen=True)
class SentMail:
    to: str
    subject: str
    body: str


class RecordingMailer:
    def __init__(self) -> None:
        self.sent: list[SentMail] = []

    def send(self, to: str, subject: str, body: str) -> bool:
        self.sent.append(SentMail(to, subject, body))
        log.info("mail (not sent, recording mailer) to %s: %s", to, subject)
        return True


class SmtpMailer:
    def __init__(self, cfg: JobsConfig):
        self.host, self.port = cfg.smtp_host, cfg.smtp_port
        self.user, self.password = cfg.smtp_username, cfg.smtp_password
        self.sender = cfg.smtp_sender or cfg.smtp_username

    def send(self, to: str, subject: str, body: str) -> bool:
        if not self.host:
            log.info("mail skipped: JOBS_SMTP_HOST/SMTP_HOST unset")
            return False
        if not to:
            log.info("mail skipped: the job has no address")
            return False
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = self.sender, to, subject
        msg["Date"] = formatdate(localtime=True)
        msg["Message-ID"] = make_msgid(domain=(self.sender.rpartition("@")[2] or "munin").strip(">"))
        msg.set_content(body)
        try:
            with smtplib.SMTP(self.host, self.port, timeout=30) as s:
                s.starttls(context=ssl.create_default_context())
                if self.user:
                    s.login(self.user, self.password)
                s.send_message(msg)
            log.info("job mail sent via %s:%d", self.host, self.port)
            return True
        except (smtplib.SMTPException, OSError, ValueError) as e:
            log.warning("job mail failed: %s: %s", type(e).__name__, e)
            return False


# ── content ─────────────────────────────────────────────────────────────────

STATE_WORDS = {
    "done": "finished successfully",
    "failed": "failed",
    "timeout": "was stopped because it reached its time limit",
    "oom": "was stopped because it ran out of memory",
    "cancelled": "was cancelled by an admin",
}

REASON_WORDS = {
    "exit_nonzero": "Your program ended with an error (exit code {exit_code}). The log shows what happened.",
    "submit_error": "The cluster did not accept the job. Try again later or ask an admin.",
    "node_fail": "The cluster node had a problem while the job ran. Running it again usually works.",
    "output_too_large": "It wrote more results than a job may keep (10 GiB), so its results were removed. The log is kept.",
    "lost": "The cluster lost track of the job. Running it again usually works.",
    "cancelled_externally": f"It was stopped outside {PRODUCT.name}, on the cluster itself.",
    "time_limit": "Ask for more time when you run it again, or make it faster.",
    "memory_limit": "Ask for more memory when you run it again, or use less.",
    "admin": "An admin stopped it. Ask them if you do not know why.",
}


def should_mail(job: dict[str, Any], state: str, reason: Optional[str]) -> bool:
    if not job.get("notify") or job.get("notified_at"):
        return False
    if state in ("done", "failed", "timeout", "oom"):
        return True
    return state == "cancelled" and reason == "admin"


def _duration(seconds: Optional[int]) -> str:
    if seconds is None:
        return "unknown"
    h, rem = divmod(int(seconds), 3600)
    m, s = divmod(rem, 60)
    return f"{h} h {m} min" if h else (f"{m} min {s} s" if m else f"{s} s")


def end_mail(cfg: JobsConfig, job: dict[str, Any]) -> tuple[str, str]:
    """(subject, body) for an ended job row. No output, no log lines."""
    name = job["name"]
    state, reason = job["state"], job.get("reason")
    if state == "done":
        subject = f'Your {PRODUCT.name} job "{name}" finished'
    elif state == "cancelled":
        subject = f'Your {PRODUCT.name} job "{name}" was cancelled by an admin'
    else:
        subject = f'Your {PRODUCT.name} job "{name}" failed'
    lines = [f'Your {PRODUCT.name} job "{name}" {STATE_WORDS.get(state, state)}.']
    if reason and reason in REASON_WORDS:
        lines.append(REASON_WORDS[reason].format(exit_code=job.get("exit_code")))
    runtime = None
    if job.get("started_at") and job.get("ended_at"):
        runtime = int((datetime.fromisoformat(job["ended_at"].replace("Z", "+00:00"))
                       - datetime.fromisoformat(job["started_at"].replace("Z", "+00:00"))).total_seconds())
    elif job.get("elapsed_s") is not None:
        runtime = job["elapsed_s"]
    lines += ["", f"Runtime: {_duration(runtime)}", f"Job page: {cfg.job_url(job['id'])}"]
    if job.get("expires_at"):
        lines.append(f"Its files are kept until {job['expires_at'].replace('T', ' ').replace('Z', ' UTC')}; "
                     "download what you need before then.")
    lines += ["", "You get this mail because you asked to be told when the job ends."]
    return subject, "\n".join(lines) + "\n"
