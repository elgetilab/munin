"""/api/jobs/*: a user's Munin jobs, forwarded to the job broker.

Contract: docs/MUNIN-JOBS-INTERFACES.md section 4 (shapes) and 5 (this
forwarding); public reference in shared/docs/BACKEND-API.md section 4.27.
Each route maps /api/jobs/... to the broker's /jobs/... with the caller's own
user key; the broker answers 404 job_not_found for another user's job.
Who may use jobs is JOBS_ENABLED (jobs_client.require_jobs_user).
"""

from __future__ import annotations

from fastapi import APIRouter, Request, Response

import jobs_client as jc

router = APIRouter(prefix="/api/jobs", tags=["jobs"])


async def _user(request: Request) -> dict[str, str]:
    key = await jc.require_jobs_user(request)
    return jc.user_headers(request, key)


@router.get("/options")
async def job_options(request: Request) -> Response:
    return await jc.forward_json(request, "GET", "/jobs/options", await _user(request), kind="options")


@router.get("/cluster")
async def cluster_load(request: Request) -> Response:
    # The Compute page's cluster load card: aggregates only. Before /{job_id}.
    return await jc.forward_json(request, "GET", "/jobs/cluster", await _user(request), kind="cluster")


@router.get("")
async def list_jobs(request: Request) -> Response:
    return await jc.forward_json(request, "GET", "/jobs", await _user(request), kind="list")


@router.post("")
async def create_job(request: Request) -> Response:
    return await jc.forward_json(request, "POST", "/jobs", await _user(request), kind="create")


@router.get("/{job_id}")
async def get_job(request: Request, job_id: str) -> Response:
    headers = await _user(request)
    return await jc.forward_json(request, "GET", f"/jobs/{jc.job_id(job_id)}", headers, kind="get")


@router.patch("/{job_id}")
async def update_job(request: Request, job_id: str) -> Response:
    headers = await _user(request)
    return await jc.forward_json(request, "PATCH", f"/jobs/{jc.job_id(job_id)}", headers, kind="update")


@router.delete("/{job_id}")
async def delete_job(request: Request, job_id: str) -> Response:
    headers = await _user(request)
    return await jc.forward_json(request, "DELETE", f"/jobs/{jc.job_id(job_id)}", headers, kind="delete")


@router.put("/{job_id}/files/in/{path:path}")
async def upload_file(request: Request, job_id: str, path: str) -> Response:
    headers = await _user(request)
    target = f"/jobs/{jc.job_id(job_id)}/files/{jc.file_path(path, area='in')}"
    return await jc.forward_upload(request, target, headers)


@router.delete("/{job_id}/files/in/{path:path}")
async def delete_file(request: Request, job_id: str, path: str) -> Response:
    headers = await _user(request)
    target = f"/jobs/{jc.job_id(job_id)}/files/{jc.file_path(path, area='in')}"
    return await jc.forward_json(request, "DELETE", target, headers, kind="delete_file")


@router.get("/{job_id}/files")
async def list_files(request: Request, job_id: str) -> Response:
    headers = await _user(request)
    return await jc.forward_json(request, "GET", f"/jobs/{jc.job_id(job_id)}/files", headers, kind="files")


@router.get("/{job_id}/files/{path:path}")
async def download_file(request: Request, job_id: str, path: str) -> Response:
    headers = await _user(request)
    target = f"/jobs/{jc.job_id(job_id)}/files/{jc.file_path(path, read=True)}"
    return await jc.forward_download(request, target, headers)


@router.get("/{job_id}/zip")
async def download_zip(request: Request, job_id: str) -> Response:
    headers = await _user(request)
    return await jc.forward_download(request, f"/jobs/{jc.job_id(job_id)}/zip", headers)


@router.get("/{job_id}/log")
async def job_log(request: Request, job_id: str) -> Response:
    headers = await _user(request)
    return await jc.forward_json(request, "GET", f"/jobs/{jc.job_id(job_id)}/log", headers,
                                 timeout=jc.LOG_TIMEOUT, kind="log")


@router.post("/{job_id}/submit")
async def submit_job(request: Request, job_id: str) -> Response:
    headers = await _user(request)
    return await jc.forward_json(request, "POST", f"/jobs/{jc.job_id(job_id)}/submit", headers, kind="submit")


@router.post("/{job_id}/cancel")
async def cancel_job(request: Request, job_id: str) -> Response:
    headers = await _user(request)
    return await jc.forward_json(request, "POST", f"/jobs/{jc.job_id(job_id)}/cancel", headers, kind="cancel")


@router.post("/{job_id}/rerun")
async def rerun_job(request: Request, job_id: str) -> Response:
    headers = await _user(request)
    return await jc.forward_json(request, "POST", f"/jobs/{jc.job_id(job_id)}/rerun", headers, kind="rerun")
