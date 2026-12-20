from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import TenantContext, get_session, get_tenant
from app.schemas.source import Outcome, RiskLevel
from app.services import members as svc
from app.services import today20
from app.services.ingest import IngestBusy, bundled_files, ingest_files

router = APIRouter(prefix="/v1")

MEMBER_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9\-]{2,63}$"


class LookupIn(BaseModel):
    member_id: str = Field(pattern=MEMBER_ID_PATTERN)


class OutcomeIn(BaseModel):
    member_id: str = Field(pattern=MEMBER_ID_PATTERN)
    outcome: Outcome
    contacted_at: datetime | None = Field(
        default=None, description="When the call attempt happened (defaults to now, UTC)"
    )
    care_manager: str | None = Field(default=None, max_length=100)
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=100)


def _as_of(as_of: datetime | None) -> datetime:
    if as_of is None:
        return datetime.now(UTC)
    return as_of if as_of.tzinfo else as_of.replace(tzinfo=UTC)


@router.post("/members/lookup", tags=["Members"])
async def lookup_member(
    body: LookupIn,
    tenant: TenantContext = Depends(get_tenant),
    s: AsyncSession = Depends(get_session),
):
    """Member ID goes in the body, not the URL, so it never lands in URL logs."""
    detail = await svc.member_detail(s, tenant.id, body.member_id, _as_of(None))
    if detail is None:
        raise HTTPException(status_code=404, detail="member not found")
    return detail


@router.get("/members", tags=["Members"])
async def search_members(
    care_manager: str | None = Query(default=None, max_length=100),
    risk_level: RiskLevel | None = None,
    gap: str | None = Query(default=None, max_length=30),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    tenant: TenantContext = Depends(get_tenant),
    s: AsyncSession = Depends(get_session),
):
    total, rows = await svc.search_members(s, tenant.id, care_manager, risk_level, gap, limit, offset)
    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "items": [svc.serialize_member(m) for m in rows],
    }


@router.get(
    "/call-list",
    tags=["Call list"],
    summary="Prioritised call list for one care manager (unchanged ranking, no deadline weight)",
)
async def get_call_list(
    care_manager: str = Query(min_length=1, max_length=100),
    limit: int = Query(default=25, ge=1, le=200),
    as_of: datetime | None = Query(default=None, description="Evaluate the 7-day cooldown at this time"),
    tenant: TenantContext = Depends(get_tenant),
    s: AsyncSession = Depends(get_session),
):
    """Order: risk desc, open gaps desc, never contacted first, then oldest last attempt.

    Lists excluded members with reasons. Not affected by the Today's 20 deadline weight
    or the TODAY_20_ENABLED flag (which only controls the Today's 20 deadline weight).
    """
    return await svc.call_list(s, tenant.id, care_manager, _as_of(as_of), limit)


@router.get(
    "/today-20",
    tags=["Call list"],
    summary="Today's 20: top 20 callable members with measure-year deadline weight",
)
async def get_todays_20(
    care_manager: str | None = Query(
        default=None, max_length=100, description="Limit to one care manager; omit for the whole tenant"
    ),
    as_of: datetime | None = Query(default=None, description="Evaluate deadline and cooldown at this time"),
    tenant: TenantContext = Depends(get_tenant),
    s: AsyncSession = Depends(get_session),
):
    """Separate from `/v1/call-list` (unchanged). Same eligibility and safety exclusions.

    Ranks by `final_score = base_score x multiplier`, where the multiplier is a flat 1.5
    when `MEASURE_YEAR_END_DATE` is fewer than 30 days after `as_of`, otherwise 1.0.
    Returns at most 20 members. `TODAY_20_ENABLED=false` turns the deadline weight off:
    the endpoint keeps working and ranks by the unweighted score (multiplier 1.0).
    """
    return await today20.todays_20(s, tenant.id, care_manager, _as_of(as_of))


@router.post("/outcomes", status_code=201, tags=["Outcomes"])
async def log_outcome(
    body: OutcomeIn,
    tenant: TenantContext = Depends(get_tenant),
    s: AsyncSession = Depends(get_session),
):
    contacted_at = _as_of(body.contacted_at)
    if contacted_at > datetime.now(UTC) + timedelta(minutes=5):
        raise HTTPException(status_code=422, detail="contacted_at is in the future")
    if await svc.get_member(s, tenant.id, body.member_id) is None:
        raise HTTPException(status_code=404, detail="member not found")
    row, created = await svc.record_outcome(
        s, tenant.id, body.member_id, body.outcome, contacted_at, body.care_manager, body.idempotency_key
    )
    return {
        "id": row.id,
        "member_id": row.member_id,
        "outcome": row.outcome,
        "contacted_at": row.contacted_at,
        "idempotency_key": row.idempotency_key,
        "created": created,
    }


@router.post("/admin/ingest", tags=["Admin"])
async def trigger_ingest(tenant: TenantContext = Depends(get_tenant)):
    """Ingest the bundled export files into the caller's own tenant. Replay-safe."""
    member_files, claim_files = bundled_files()
    try:
        return await ingest_files(tenant.id, member_files, claim_files)
    except IngestBusy:
        raise HTTPException(status_code=409, detail="an ingest is already running for this tenant")


@router.get("/admin/status", tags=["Admin"])
async def admin_status(
    tenant: TenantContext = Depends(get_tenant),
    s: AsyncSession = Depends(get_session),
):
    return await svc.tenant_status(s, tenant.id)
