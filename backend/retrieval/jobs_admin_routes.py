"""/api/admin/jobs*: every user's Munin jobs, limits and pause, for admins.

Forwarded to the job broker's /admin/jobs... (docs/MUNIN-JOBS-INTERFACES.md
sections 4.8 and 5; shared/docs/BACKEND-API.md section 4.27a). The admin check
is attached where main.py mounts this router
(include_router(..., dependencies=[Depends(_require_admin_email)])), as for
review_routes; JOBS_ENABLED does not apply here. The broker trusts the socket
and records X-Munin-Admin-Email as who changed or cancelled something.
"""

from __future__ import annotations

from fastapi import APIRouter, Request, Response

import jobs_client as jc

router = APIRouter(prefix="/api/admin/jobs", tags=["jobs-admin"])


@router.get("")
async def admin_list_jobs(request: Request) -> Response:
    return await jc.forward_json(request, "GET", "/admin/jobs", jc.admin_headers(request), kind="admin_list")


@router.get("/status")
async def admin_jobs_status(request: Request) -> Response:
    return await jc.forward_json(request, "GET", "/admin/jobs/status", jc.admin_headers(request),
                                 kind="admin_status")


@router.get("/settings")
async def admin_get_settings(request: Request) -> Response:
    return await jc.forward_json(request, "GET", "/admin/jobs/settings", jc.admin_headers(request),
                                 kind="admin_settings")


@router.put("/settings")
async def admin_put_settings(request: Request) -> Response:
    return await jc.forward_json(request, "PUT", "/admin/jobs/settings", jc.admin_headers(request),
                                 kind="admin_settings")


@router.get("/users")
async def admin_list_users(request: Request) -> Response:
    return await jc.forward_json(request, "GET", "/admin/jobs/users", jc.admin_headers(request),
                                 kind="admin_users")


@router.get("/users/{user_key}")
async def admin_get_user(request: Request, user_key: str) -> Response:
    target = f"/admin/jobs/users/{jc.user_key_param(user_key)}"
    return await jc.forward_json(request, "GET", target, jc.admin_headers(request), kind="admin_user")


@router.put("/users/{user_key}")
async def admin_put_user(request: Request, user_key: str) -> Response:
    target = f"/admin/jobs/users/{jc.user_key_param(user_key)}"
    return await jc.forward_json(request, "PUT", target, jc.admin_headers(request), kind="admin_user")


@router.post("/pool/{pool_user}/release")
async def admin_release_pool_user(request: Request, pool_user: str) -> Response:
    target = f"/admin/jobs/pool/{jc.pool_user(pool_user)}/release"
    return await jc.forward_json(request, "POST", target, jc.admin_headers(request), kind="admin_pool")


@router.post("/{job_id}/cancel")
async def admin_cancel_job(request: Request, job_id: str) -> Response:
    target = f"/admin/jobs/{jc.job_id(job_id)}/cancel"
    return await jc.forward_json(request, "POST", target, jc.admin_headers(request), kind="admin_cancel")
