"""Broker errors: raised anywhere, rendered by app.py as the bare
``{"error": {"code", "message", ...extra}}`` body of section 4.1."""
from __future__ import annotations

from typing import Any


class JobError(Exception):
    def __init__(self, status: int, code: str, message: str, **extra: Any):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra

    def body(self) -> dict[str, Any]:
        return {"error": {"code": self.code, "message": self.message, **self.extra}}


def not_found() -> JobError:
    return JobError(404, "job_not_found", "There is no such job.")


def wrong_state(state: str, message: str) -> JobError:
    return JobError(409, "wrong_state", message, state=state)


def files_expired() -> JobError:
    return JobError(409, "files_expired", "This job's files have been deleted.")


def invalid(field: str, message: str) -> JobError:
    return JobError(400, "invalid_request", message, field=field)
