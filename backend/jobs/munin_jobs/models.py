"""Wire models of the jobs broker: the public /api/jobs/* and /api/admin/jobs*
bodies (retrieval forwards them unchanged). Kept exactly in step with
docs/MUNIN-JOBS-INTERFACES.md section 4 and frontend/webui/src/lib/jobsTypes.ts.

Timestamps are ISO 8601 UTC strings with a Z suffix (see ``iso``); sizes are
bytes; memory is GiB; time limits are minutes.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

# ── Enumerations ─────────────────────────────────────────────────────────────

JobState = Literal["draft", "queued", "running", "done", "failed", "cancelled", "timeout", "oom", "expired"]
ACTIVE_STATES: frozenset[str] = frozenset({"queued", "running"})
ENDED_STATES: frozenset[str] = frozenset({"done", "failed", "cancelled", "timeout", "oom"})

JobReason = Literal[
    "exit_nonzero", "submit_error", "node_fail", "output_too_large", "lost", "cancelled_externally",
    "user", "admin", "time_limit", "memory_limit", "retention", "deleted",
]
WaitReason = Literal["capacity", "pool", "slurm", "maintenance", "paused"]
JobOrigin = Literal["page", "chat"]
JobListFilter = Literal["all", "active", "ended", "draft"]
ZipArea = Literal["results", "inputs", "all"]
PoolState = Literal["free", "leased", "quarantined"]

ErrorCode = Literal[
    "invalid_request", "invalid_path", "unknown_image", "invalid_entry", "entry_missing",
    "resources_exceed_limit", "image_no_gpu", "unauthorized", "jobs_disabled", "jobs_browser_only",
    "jobs_paused", "job_not_found", "file_not_found", "wrong_state", "limit_active", "limit_gpu",
    "limit_drafts", "offset_mismatch", "files_expired", "input_too_large", "too_many_files",
    "jobs_closed", "jobs_unavailable", "internal_error", "limit_storage", "upload_busy",
]

ENTRY_EXTENSIONS: tuple[str, ...] = (".py", ".sh", ".ipynb")
JOB_ID_RE = r"^j[0-9a-f]{12}$"
PATH_SEGMENT_RE = r"^[A-Za-z0-9_][A-Za-z0-9._ -]{0,127}$"
MAX_PATH_SEGMENTS = 8
MAX_PATH_CHARS = 512


def iso(dt: Optional[datetime]) -> Optional[str]:
    """The wire form of a timestamp: UTC, whole seconds, Z suffix."""
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ── Shared pieces ────────────────────────────────────────────────────────────

class Resources(_Model):
    cpus: int = Field(ge=1)
    mem_gb: int = Field(ge=1)
    gpus: int = Field(ge=0, le=1)
    time_min: int = Field(ge=1)


class ResourcesPatch(_Model):
    cpus: Optional[int] = Field(default=None, ge=1)
    mem_gb: Optional[int] = Field(default=None, ge=1)
    gpus: Optional[int] = Field(default=None, ge=0, le=1)
    time_min: Optional[int] = Field(default=None, ge=1)


class Usage(_Model):
    elapsed_s: int
    cpu_seconds: int
    max_rss_mb: Optional[int] = None


class ImageInfo(_Model):
    id: str
    label: str
    description: str
    packages: list[str]
    gpu: bool


class JobLimits(_Model):
    max_active: int
    max_gpu_jobs: int
    max_cpus: int
    max_mem_gb: int
    max_time_min: int
    max_input_bytes: int
    max_output_bytes: int
    max_files: int
    max_drafts: int
    retention_days: int
    max_retained_bytes: int


class Capacity(_Model):
    cpus_total: int
    cpus_used: int
    mem_gb_total: int
    mem_gb_used: int
    gpus_total: int
    gpus_used: int
    queued: int
    running: int


# ── Jobs ─────────────────────────────────────────────────────────────────────

class Job(_Model):
    id: str
    name: str
    image: str
    entry: Optional[str]
    args: list[str]
    resources: Resources
    notify: bool
    origin: JobOrigin
    conversation_id: Optional[str]
    rerun_of: Optional[str]
    state: JobState
    reason: Optional[JobReason]
    wait_reason: Optional[WaitReason]
    queue_position: Optional[int]
    cancel_requested: bool
    exit_code: Optional[int]
    input_bytes: int
    output_bytes: Optional[int]
    usage: Optional[Usage]
    created_at: str
    submitted_at: Optional[str]
    started_at: Optional[str]
    ended_at: Optional[str]
    expires_at: Optional[str]


class AdminJob(Job):
    user_key: str
    user_email: str
    pool_user: Optional[str]
    slurm_job_id: Optional[str]
    cancelled_by_admin: Optional[str]


class JobList(_Model):
    jobs: list[Job]
    next_before: Optional[str]


class AdminJobList(_Model):
    jobs: list[AdminJob]
    next_before: Optional[str]


class CreateJobRequest(_Model):
    name: str = Field(min_length=1, max_length=80)
    image: Optional[str] = None
    entry: Optional[str] = None
    args: list[str] = Field(default_factory=list, max_length=32)
    resources: Optional[ResourcesPatch] = None
    notify: bool = True


class UpdateJobRequest(_Model):
    name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    image: Optional[str] = None
    entry: Optional[str] = None
    args: Optional[list[str]] = Field(default=None, max_length=32)
    resources: Optional[ResourcesPatch] = None
    notify: Optional[bool] = None


class JobUsageCounts(_Model):
    active: int
    gpu_active: int
    drafts: int


class JobOptions(_Model):
    images: list[ImageInfo]
    limits: JobLimits
    defaults: Resources
    entry_extensions: list[str]
    usage: JobUsageCounts
    capacity: Capacity
    paused: bool
    accepting: bool
    notice: Optional[str]
    next_drain: Optional[str]


# ── Files and log ────────────────────────────────────────────────────────────

class UploadResult(_Model):
    path: str
    size: int
    input_bytes: int


class DeleteFileResult(_Model):
    path: str
    input_bytes: int


class JobFile(_Model):
    path: str
    size: int
    mtime: Optional[str]


class JobFileList(_Model):
    files: list[JobFile]
    input_bytes: int
    output_bytes: Optional[int]
    truncated: bool
    complete: bool


class LogChunk(_Model):
    # "from" is a Python keyword: the attribute is from_, the JSON key "from".
    model_config = ConfigDict(extra="forbid", populate_by_name=True, serialize_by_alias=True)

    from_: int = Field(alias="from")
    next: int
    size: int
    text: str
    eof: bool


# ── Admin ────────────────────────────────────────────────────────────────────

class QuarantinedUid(_Model):
    user: str
    uid: int
    job_id: Optional[str]
    since: str
    note: Optional[str]


class PoolStatus(_Model):
    size: int
    free: int
    leased: int
    quarantined: list[QuarantinedUid]


class NodeStatus(_Model):
    name: str
    state: str
    cpu_load: Optional[float]
    cpus_alloc: int
    cpus_total: int


class ClusterGpu(_Model):
    index: int
    name: str
    mem_used_mb: int
    mem_total_mb: int
    util_pct: Optional[int]


class ClusterNode(_Model):
    name: str
    compute: bool                      # the node Compute jobs run on
    state: str
    cpus_alloc: int
    cpus_total: int
    cpu_load: Optional[float]
    mem_alloc_mb: int                  # allocated by SLURM, not in use
    mem_total_mb: int
    gpus_alloc: int
    gpus_total: int
    gpus: Optional[list[ClusterGpu]]   # None: not known


class ClusterLoad(_Model):
    """GET /jobs/cluster: aggregates only, no job, user or pool names."""
    nodes: list[ClusterNode]
    jobs_running: int
    jobs_pending: int
    updated_at: str


class AdminJobsStatus(_Model):
    backend: Literal["fake", "slurm"]
    accepting: bool
    notice: Optional[str]
    capacity: Capacity
    pool: PoolStatus
    node: Optional[NodeStatus]
    next_drain: Optional[str]


class JobsSettings(_Model):
    accepting: bool
    notice: Optional[str] = Field(default=None, max_length=500)


class JobsSettingsPatch(_Model):
    accepting: Optional[bool] = None
    notice: Optional[str] = Field(default=None, max_length=500)


class LimitOverrides(_Model):
    """None = no override (the default applies)."""
    max_active: Optional[int] = None
    max_gpu_jobs: Optional[int] = None
    max_cpus: Optional[int] = None
    max_mem_gb: Optional[int] = None
    max_time_min: Optional[int] = None


class UserJobSettings(_Model):
    user_key: str
    user_email: Optional[str]
    paused: bool
    overrides: LimitOverrides
    effective: JobLimits
    active: int
    jobs_30d: int
    note: Optional[str]
    updated_by: Optional[str]
    updated_at: Optional[str]


class UpdateUserJobSettings(_Model):
    """Any subset. In ``overrides``, an explicit null clears that override and a
    key left out stays as it is: read ``model_fields_set`` to tell them apart."""
    paused: Optional[bool] = None
    overrides: Optional[LimitOverrides] = None
    note: Optional[str] = Field(default=None, max_length=500)


class JobUserList(_Model):
    defaults: JobLimits
    users: list[UserJobSettings]


class PoolReleaseResult(_Model):
    user: str
    state: PoolState


# ── Errors ───────────────────────────────────────────────────────────────────

class ErrorDetail(BaseModel):
    """{"error": {"code", "message", ...extra}}; extras: field, limit, used, size, state."""
    model_config = ConfigDict(extra="allow")

    code: ErrorCode
    message: str


class ErrorBody(BaseModel):
    error: ErrorDetail
