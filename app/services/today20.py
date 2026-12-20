"""Today's 20: the top 20 callable members, with a measure-year deadline weight.

Separate from /v1/call-list, which is unchanged. Same eligibility rules, safety
exclusions and tenant scoping (it reuses the call-list helpers).

Score (numeric form of the call-list order, so the base ranking is the same):
    base_score = 10000 * risk_rank            (Very High 4 ... Low 1)
               +   100 * open_gaps            (0..99)
               +  contact_age_points          (0..99; never contacted = 99)
    final_score = base_score * multiplier
Deadline weight (Kwame): flat 1.5x when the configured measure-year end date is
strictly less than 30 days away (and not yet passed); otherwise 1.0x.
Configuration:
    TODAY_20_ENABLED       true/false (default true) - controls the deadline weight;
                           false -> endpoint still works, unweighted (multiplier 1.0)
    MEASURE_YEAR_END_DATE  YYYY-MM-DD (default 2026-12-31)
"""

import math
import os
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.tables import Member
from app.services.members import (
    RISK_RANK,
    eligibility,
    last_attempts,
    possible_duplicates,
    serialize_member,
    suppressed_duplicates,
)

LIMIT = 20
DEADLINE_WINDOW_DAYS = 30
DEADLINE_MULTIPLIER = 1.5


def deadline_weight_enabled() -> bool:
    return os.getenv("TODAY_20_ENABLED", "true").strip().lower() in ("1", "true", "yes", "on")


def measure_year_end() -> date:
    return date.fromisoformat(os.getenv("MEASURE_YEAR_END_DATE", "2026-12-31"))


def days_to_deadline(as_of: datetime, year_end: date) -> int:
    return (year_end - as_of.date()).days


def deadline_multiplier(days_left: int) -> float:
    """Flat 1.5x strictly inside the 30-day window before the measure-year end."""
    return DEADLINE_MULTIPLIER if 0 <= days_left < DEADLINE_WINDOW_DAYS else 1.0


def member_multiplier(m: Member, window_multiplier: float) -> float:
    """Deadline weight for one eligible member (confirmed by Kwame).

    A flat multiplier on the complete existing priority score while inside the
    window, the same for every eligible member. Because it is uniform it changes
    the scores but not the relative order.
    """
    return window_multiplier


def contact_age_points(last_attempt: datetime | None, as_of: datetime) -> float:
    """0..99, strictly increasing with time since last attempt; never contacted = 99."""
    if last_attempt is None:
        return 99.0
    days = max((as_of - last_attempt).total_seconds() / 86400, 0.0)
    return round(98.0 * (1 - math.exp(-days / 365)), 4)


def score_components(m: Member, last_attempt: datetime | None, as_of: datetime) -> dict:
    return {
        "risk_points": 10000 * RISK_RANK.get(m.risk_level or "", 0),
        "open_gap_points": 100 * min(len(m.open_gaps or []), 99),
        "contact_age_points": contact_age_points(last_attempt, as_of),
    }


def base_score(m: Member, last_attempt: datetime | None, as_of: datetime) -> float:
    return round(sum(score_components(m, last_attempt, as_of).values()), 4)


async def todays_20(
    s: AsyncSession, tenant_id: str, care_manager: str | None, as_of: datetime
) -> dict:
    q = select(Member).where(Member.tenant_id == tenant_id)
    if care_manager:
        q = q.where(Member.care_manager == care_manager)
    members = list((await s.scalars(q)).all())

    attempts = await last_attempts(s, tenant_id, members)
    dups = await possible_duplicates(s, tenant_id, [m.member_id for m in members])
    sup = await suppressed_duplicates(s, tenant_id, dups)

    year_end = measure_year_end()
    days_left = days_to_deadline(as_of, year_end)
    weight_on = deadline_weight_enabled()
    window_multiplier = deadline_multiplier(days_left) if weight_on else 1.0

    scored, reason_counts = [], {}
    for m in members:
        elig = eligibility(m, attempts[m.member_id], sup.get(m.member_id, []), as_of)
        if elig.reasons:
            for r in elig.reasons:
                reason_counts[r] = reason_counts.get(r, 0) + 1
            continue
        base = base_score(m, attempts[m.member_id], as_of)
        mult = member_multiplier(m, window_multiplier)
        scored.append((round(base * mult, 4), base, mult, m))

    scored.sort(key=lambda t: (-t[0], t[3].member_id))
    items = []
    for rank, (final, base, mult, m) in enumerate(scored[:LIMIT], start=1):
        last = attempts[m.member_id]
        items.append(
            {
                "rank": rank,
                **serialize_member(m),
                "last_attempt_at": last,
                "possible_duplicates": dups.get(m.member_id, []),
                "score_breakdown": score_components(m, last, as_of),
                "base_score": base,
                "multiplier": mult,
                "final_score": final,
                "priority_reason": (
                    f"risk={m.risk_level}; open_gaps={len(m.open_gaps or [])}; "
                    + ("never contacted" if last is None else f"last attempt {last.date().isoformat()}")
                    + (f"; deadline weight x{mult}" if mult != 1.0 else "")
                ),
            }
        )

    return {
        "as_of": as_of,
        "care_manager": care_manager,
        "limit": LIMIT,
        "measure_year_end": year_end,
        "days_to_measure_year_end": days_left,
        "deadline_window_days": DEADLINE_WINDOW_DAYS,
        "deadline_weight_enabled": weight_on,
        "deadline_multiplier": window_multiplier,
        "scoring": "final_score = base_score x multiplier; base_score = 10000*risk + 100*open_gaps "
        "+ contact-age points (never contacted = 99). Multiplier 1.5 when the measure year "
        "ends in fewer than 30 days and TODAY_20_ENABLED is true, else 1.0.",
        "eligible_total": len(scored),
        "items": items,
        "excluded_total": sum(1 for m in members) - len(scored),
        "excluded_reason_counts": dict(sorted(reason_counts.items())),
    }
