"""Tenant-scoped reads and writes. Every function takes tenant_id and filters on it."""

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.ingest import summarize
from app.models.tables import (
    Claim,
    ContactOutcome,
    DuplicateCandidate,
    IngestReject,
    IngestRun,
    Member,
)

RISK_RANK = {"Very High": 4, "High": 3, "Moderate": 2, "Low": 1}
COOLDOWN = timedelta(days=7)


# ---------------------------------------------------------------- suppression


def safety_reasons(m: Member) -> list[str]:
    """Reasons a member must never be called (compliance / fail closed)."""
    reasons = []
    if m.deceased_date is not None:
        reasons.append("deceased")
    if m.do_not_contact is True:
        reasons.append("opted_out")
    elif m.do_not_contact is None:
        reasons.append("contact_preference_unknown")
    return reasons


@dataclass
class Eligibility:
    reasons: list[str]
    verify_phone: bool
    last_attempt_at: datetime | None


def eligibility(
    m: Member,
    last_attempt_at: datetime | None,
    suppressed_duplicates: list[str],
    as_of: datetime,
) -> Eligibility:
    reasons = safety_reasons(m)
    if suppressed_duplicates:
        reasons.append("possible_duplicate_of_suppressed_member")
    if m.phone_ok is not True:
        reasons.append("phone_contact_not_permitted")
    if not m.phone:
        reasons.append("no_phone_number")
    verify_phone = m.last_contact_outcome == "wrong_number"
    if verify_phone:
        reasons.append("wrong_number_verify_phone")
    if not m.open_gaps:
        reasons.append("no_open_gaps")
    if last_attempt_at is not None and as_of - last_attempt_at < COOLDOWN:
        reasons.append("contacted_within_7_days")
    return Eligibility(reasons, verify_phone, last_attempt_at)


# ---------------------------------------------------------------- lookups


async def get_member(s: AsyncSession, tenant_id: str, member_id: str) -> Member | None:
    return await s.scalar(
        select(Member).where(Member.tenant_id == tenant_id, Member.member_id == member_id)
    )


async def last_attempts(
    s: AsyncSession, tenant_id: str, members: list[Member]
) -> dict[str, datetime | None]:
    """Latest contact attempt: export's last_contact_at or a persisted outcome, whichever is newer."""
    ids = [m.member_id for m in members]
    logged = dict(
        (
            await s.execute(
                select(ContactOutcome.member_id, func.max(ContactOutcome.contacted_at))
                .where(ContactOutcome.tenant_id == tenant_id, ContactOutcome.member_id.in_(ids))
                .group_by(ContactOutcome.member_id)
            )
        ).all()
    )
    result = {}
    for m in members:
        candidates = [t for t in (m.last_contact_at, logged.get(m.member_id)) if t]
        result[m.member_id] = max(candidates) if candidates else None
    return result


async def possible_duplicates(
    s: AsyncSession, tenant_id: str, member_ids: list[str]
) -> dict[str, list[str]]:
    rows = (
        await s.execute(
            select(DuplicateCandidate.member_id_a, DuplicateCandidate.member_id_b).where(
                DuplicateCandidate.tenant_id == tenant_id,
                DuplicateCandidate.status == "pending",
                or_(
                    DuplicateCandidate.member_id_a.in_(member_ids),
                    DuplicateCandidate.member_id_b.in_(member_ids),
                ),
            )
        )
    ).all()
    pairs: dict[str, list[str]] = {}
    for a, b in rows:
        pairs.setdefault(a, []).append(b)
        pairs.setdefault(b, []).append(a)
    return pairs


async def suppressed_duplicates(
    s: AsyncSession, tenant_id: str, dup_map: dict[str, list[str]]
) -> dict[str, list[str]]:
    """For each member, the possible duplicates that are opted out/deceased/unknown.

    No merge and no copying of status: used only to keep the member off call lists.
    """
    others = {o for lst in dup_map.values() for o in lst}
    if not others:
        return {}
    rows = (
        await s.scalars(
            select(Member).where(Member.tenant_id == tenant_id, Member.member_id.in_(others))
        )
    ).all()
    suppressed = {m.member_id for m in rows if safety_reasons(m)}
    return {mid: [o for o in lst if o in suppressed] for mid, lst in dup_map.items()}


async def member_detail(s: AsyncSession, tenant_id: str, member_id: str, as_of: datetime) -> dict | None:
    m = await get_member(s, tenant_id, member_id)
    if m is None:
        return None
    attempts = await last_attempts(s, tenant_id, [m])
    dups = await possible_duplicates(s, tenant_id, [m.member_id])
    sup = await suppressed_duplicates(s, tenant_id, dups)
    elig = eligibility(m, attempts[m.member_id], sup.get(m.member_id, []), as_of)
    return {
        **serialize_member(m),
        "closed_gaps": sorted(set(m.reported_open_gaps or []) - set(m.open_gaps or [])),
        "possible_duplicates": dups.get(m.member_id, []),
        "last_attempt_at": attempts[m.member_id],
        "callable": not elig.reasons,
        "not_callable_reasons": elig.reasons,
        "verify_phone": elig.verify_phone,
        "record_event_time": m.event_time,
    }


def serialize_member(m: Member) -> dict:
    return {
        "member_id": m.member_id,
        "first_name": m.first_name,
        "last_name": m.last_name,
        "sex": m.sex,
        "birth_year": m.birth_year,
        "preferred_language": m.preferred_language,
        "phone": m.phone,
        "care_manager": m.care_manager,
        "risk_level": m.risk_level,
        "open_gaps": m.open_gaps or [],
        "last_contact_at": m.last_contact_at,
        "last_contact_outcome": m.last_contact_outcome,
        "contact_prefs": {"phone": m.phone_ok, "sms": m.sms_ok, "do_not_contact": m.do_not_contact},
        "deceased_date": m.deceased_date,
    }


async def search_members(
    s: AsyncSession,
    tenant_id: str,
    care_manager: str | None,
    risk_level: str | None,
    gap: str | None,
    limit: int,
    offset: int,
) -> tuple[int, list[Member]]:
    q = select(Member).where(Member.tenant_id == tenant_id)
    if care_manager:
        q = q.where(Member.care_manager == care_manager)
    if risk_level:
        q = q.where(Member.risk_level == risk_level)
    if gap:
        q = q.where(Member.open_gaps.any(gap))
    total = await s.scalar(select(func.count()).select_from(q.subquery()))
    rows = (await s.scalars(q.order_by(Member.member_id).limit(limit).offset(offset))).all()
    return total or 0, list(rows)


# ---------------------------------------------------------------- call list


def _priority_key(m: Member, last_attempt: datetime | None) -> tuple:
    never = last_attempt is None
    epoch = datetime.min.replace(tzinfo=UTC)
    return (
        -RISK_RANK.get(m.risk_level or "", 0),
        -len(m.open_gaps or []),
        0 if never else 1,
        last_attempt or epoch,
        m.member_id,
    )


async def call_list(
    s: AsyncSession, tenant_id: str, care_manager: str, as_of: datetime, limit: int
) -> dict:
    members = (
        await s.scalars(
            select(Member).where(Member.tenant_id == tenant_id, Member.care_manager == care_manager)
        )
    ).all()
    attempts = await last_attempts(s, tenant_id, list(members))
    dups = await possible_duplicates(s, tenant_id, [m.member_id for m in members])
    sup = await suppressed_duplicates(s, tenant_id, dups)

    callable_, excluded = [], []
    for m in members:
        elig = eligibility(m, attempts[m.member_id], sup.get(m.member_id, []), as_of)
        if elig.reasons:
            excluded.append(
                {
                    "member_id": m.member_id,
                    "reasons": elig.reasons,
                    "verify_phone": elig.verify_phone,
                    "suppressed_possible_duplicates": sup.get(m.member_id, []),
                }
            )
        else:
            callable_.append(m)

    callable_.sort(key=lambda m: _priority_key(m, attempts[m.member_id]))
    items = []
    for rank, m in enumerate(callable_[:limit], start=1):
        last = attempts[m.member_id]
        items.append(
            {
                "rank": rank,
                **serialize_member(m),
                "last_attempt_at": last,
                "possible_duplicates": dups.get(m.member_id, []),
                "priority_reason": (
                    f"risk={m.risk_level}; open_gaps={len(m.open_gaps or [])}; "
                    + ("never contacted" if last is None else f"last attempt {last.date().isoformat()}")
                ),
            }
        )
    counts: dict[str, int] = {}
    for e in excluded:
        for r in e["reasons"]:
            counts[r] = counts.get(r, 0) + 1
    excluded.sort(key=lambda e: e["member_id"])
    return {
        "care_manager": care_manager,
        "as_of": as_of,
        "ordering": "risk desc, open gaps desc, never contacted first, then oldest last attempt",
        "callable_total": len(callable_),
        "items": items,
        "excluded_total": len(excluded),
        "excluded_reason_counts": dict(sorted(counts.items())),
        "excluded": excluded,
    }


# ---------------------------------------------------------------- outcomes


async def record_outcome(
    s: AsyncSession,
    tenant_id: str,
    member_id: str,
    outcome: str,
    contacted_at: datetime,
    care_manager: str | None,
    idempotency_key: str | None,
) -> tuple[ContactOutcome, bool]:
    """Persist an outcome. Same idempotency key -> same row, no second write."""
    key = idempotency_key or hashlib.sha256(
        f"{member_id}|{outcome}|{contacted_at.isoformat()}".encode()
    ).hexdigest()
    new_id = await s.scalar(
        insert(ContactOutcome)
        .values(
            tenant_id=tenant_id,
            member_id=member_id,
            outcome=outcome,
            contacted_at=contacted_at,
            care_manager=care_manager,
            idempotency_key=key,
        )
        .on_conflict_do_nothing(constraint="uq_outcome_idem")
        .returning(ContactOutcome.id)
    )
    row = await s.scalar(
        select(ContactOutcome).where(
            ContactOutcome.tenant_id == tenant_id, ContactOutcome.idempotency_key == key
        )
    )
    if new_id is not None:
        member = await s.scalar(
            select(Member)
            .where(Member.tenant_id == tenant_id, Member.member_id == member_id)
            .with_for_update()
        )
        if member and (member.last_contact_at is None or contacted_at > member.last_contact_at):
            member.last_contact_at = contacted_at
            member.last_contact_outcome = outcome
    await s.commit()
    return row, new_id is not None


# ---------------------------------------------------------------- admin status


async def tenant_status(s: AsyncSession, tenant_id: str) -> dict:
    t = tenant_id
    members = (await s.scalars(select(Member).where(Member.tenant_id == t))).all()
    runs = (
        await s.scalars(
            select(IngestRun).where(IngestRun.tenant_id == t).order_by(IngestRun.started_at.desc()).limit(20)
        )
    ).all()
    rejects = (
        await s.scalars(
            select(IngestReject).where(IngestReject.tenant_id == t).order_by(IngestReject.id.desc()).limit(50)
        )
    ).all()
    dup_pending = await s.scalar(
        select(func.count()).where(
            DuplicateCandidate.tenant_id == t, DuplicateCandidate.status == "pending"
        )
    )
    outcomes = await s.scalar(select(func.count()).where(ContactOutcome.tenant_id == t))
    claims = await s.scalar(select(func.count()).where(Claim.tenant_id == t))
    return {
        "tenant_id": t,
        "members": {
            "total": len(members),
            "deceased": sum(1 for m in members if m.deceased_date),
            "opted_out": sum(1 for m in members if m.do_not_contact is True),
            "contact_preference_unknown": sum(1 for m in members if m.do_not_contact is None),
            "wrong_number_verify_phone": sum(1 for m in members if m.last_contact_outcome == "wrong_number"),
        },
        "claims_stored": claims,
        "contact_outcomes_logged": outcomes,
        "possible_duplicate_pairs_pending_review": dup_pending,
        "possible_duplicates_note": "Flagged for manual review; never merged automatically.",
        "scope": "This tenant only. Nothing is compared or merged across tenants.",
        "ingest_runs": [
            {
                "run_id": r.id,
                "status": r.status,
                "started_at": r.started_at,
                "finished_at": r.finished_at,
                "files": r.files,
                "summary": summarize(r.counts or {}),
                "steps": r.steps or [],
                "duration_ms": (
                    round((r.finished_at - r.started_at).total_seconds() * 1000, 1)
                    if r.finished_at
                    else None
                ),
                "counts": r.counts,
                "error": r.error,
            }
            for r in runs
        ],
        # Position + reason only; rejected payloads stay in the database.
        "recent_rejects": [
            {"run_id": r.run_id, "source": r.source, "position": r.position, "reason": r.reason}
            for r in rejects
        ],
    }
