"""Administrator task metadata workspace routes (no content access)."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app import database, maintenance, rate_limit
from app.auth import Principal, current_user
from app.content_auth import session
from app.tasks import USER_CREDIT_LIMIT

router = APIRouter()


def admin_search_limit(user: Principal, request: Request) -> None:
    """Persistent fixed 60-second search buckets, separate from login limits."""
    source = request.client.host if request.client else "unknown"
    keys = [
        ("admin_search_actor", rate_limit.subject_digest(str(user.id)), 60),
        ("admin_search_source", rate_limit.subject_digest(source), 300),
    ]
    with database.connect() as connection:
        connection.execute("SET LOCAL statement_timeout='2000ms'")
        session(connection, user, "ADMIN")
        wait = rate_limit.enforce_fixed_window_rate(connection, keys, window_seconds=60)
        maintenance.ensure_open()
    if wait:
        raise HTTPException(429, "Please try again later", headers={"Retry-After": str(max(1, wait))})


@router.get("/admin/tasks")
def admin_tasks(
    request: Request,
    task_id: str = Query(""),
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0, le=10000),
    user: Principal = Depends(current_user),
):
    maintenance.ensure_open()
    with database.connect() as connection:
        session(connection, user, "ADMIN")
    if "user_id" in request.query_params:
        raise HTTPException(422, "User filtering retired")
    value = task_id.strip().lower()
    exact = None
    if len(value) == 36:
        try:
            candidate = UUID(value)
            if str(candidate) == value:
                exact = candidate
        except ValueError:
            pass
    if value:
        admin_search_limit(user, request)
    with database.connect() as connection:
        connection.execute("SET LOCAL statement_timeout='2000ms'")
        session(connection, user, "ADMIN")
        rows = connection.execute(
            """SELECT t.id,t.user_id,t.status,t.created_at,t.submitted_at,t.started_at,t.finished_at,
            t.failure_category,t.failure_code,t.retry_count,u.credits_available,u.role,
            EXTRACT(EPOCH FROM(COALESCE(t.started_at,t.finished_at,now())-GREATEST(t.submitted_at,COALESCE((SELECT max(r.accepted_at) FROM retry_events r WHERE r.task_id=t.id),t.submitted_at)))) AS queue_seconds,
            CASE WHEN t.started_at IS NOT NULL THEN EXTRACT(EPOCH FROM(COALESCE(t.finished_at,now())-t.started_at)) END AS processing_seconds
            FROM tasks t JOIN users u ON u.id=t.user_id WHERE t.deletion_requested_at IS NULL AND t.deleted_at IS NULL
            AND ((%s::uuid IS NOT NULL AND t.id=%s::uuid) OR (%s::uuid IS NULL AND (%s='' OR strpos(t.id::text,%s)>0))) ORDER BY t.submitted_at,t.user_id,t.id LIMIT %s OFFSET %s""",
            (exact, exact, exact, value, value, limit, offset),
        ).fetchall()
        if rows:
            task_ids = [row["id"] for row in rows]

            def group_by_task(query: str):
                grouped = {tid: [] for tid in task_ids}
                for item in connection.execute(query, (task_ids,)).fetchall():
                    tid = item.pop("task_id")
                    grouped[tid].append(item)
                return grouped

            retries = group_by_task(
                "SELECT task_id,source,accepted_at,cooldown_triggered FROM retry_events WHERE task_id=ANY(%s) ORDER BY accepted_at,id"
            )
            quotas = group_by_task(
                "SELECT task_id,event_type,delta,created_at FROM quota_events WHERE task_id=ANY(%s) ORDER BY created_at,id"
            )
            calls = group_by_task(
                "SELECT task_id,status,model_version,adapter_version,prompt_version,input_tokens,output_tokens,cached_tokens,estimated_cost,currency,error_category,diagnostic_reason,created_at,finished_at FROM model_calls WHERE task_id=ANY(%s) ORDER BY created_at,id"
            )
        else:
            retries = quotas = calls = {}
        for row in rows:
            row["queue_seconds"] = max(0, float(row["queue_seconds"]))
            if row["processing_seconds"] is not None:
                row["processing_seconds"] = max(0, float(row["processing_seconds"]))
            row["quota_unlimited"] = row.pop("role") == "ADMIN"
            row["credits_available"] = None if row["quota_unlimited"] else min(row["credits_available"], USER_CREDIT_LIMIT)
            row["retry_records"] = retries[row["id"]]
            row["quota_events"] = quotas[row["id"]]
            row["model_calls"] = calls[row["id"]]
        session(connection, user, "ADMIN")
        maintenance.ensure_open()
        return rows
