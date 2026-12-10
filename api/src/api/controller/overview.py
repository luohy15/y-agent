"""Read-only global trace overview endpoint (todo 4699)."""

from fastapi import APIRouter, HTTPException, Query, Request

from storage.service import overview as overview_service

router = APIRouter()


@router.get("/overview")
async def get_overview(
    request: Request,
    since: str = Query(overview_service.DEFAULT_SINCE),
    limit: int = Query(overview_service.DEFAULT_LIMIT),
    status: str = Query("active"),
    stale: str = Query(overview_service.DEFAULT_STALE),
):
    since_ms = overview_service.parse_window(since)
    if since_ms is None:
        raise HTTPException(status_code=400, detail="since must be <N>{m,h,d} with N > 0")
    stale_ms = overview_service.parse_window(stale)
    if stale_ms is None:
        raise HTTPException(status_code=400, detail="stale must be <N>{m,h,d} with N > 0")
    if limit < 1 or limit > overview_service.MAX_LIMIT:
        raise HTTPException(
            status_code=400,
            detail=f"limit must be between 1 and {overview_service.MAX_LIMIT}",
        )
    statuses = [value.strip() for value in status.split(",") if value.strip()]
    invalid = [value for value in statuses if value not in overview_service.VALID_STATUSES]
    if not statuses or invalid:
        raise HTTPException(
            status_code=400,
            detail="status must be one of pending, active, awaiting",
        )
    return overview_service.build_overview(
        request.state.user_id, since_ms, limit, statuses, stale_ms,
    )
