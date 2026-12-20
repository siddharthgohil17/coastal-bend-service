"""Replay-safe ingest of member pages and claims into golden records.

Replay safety: each distinct record is stored once in source_records, keyed by
(tenant, source, sha256 of the record + its snapshot date). A record we have
already stored is skipped, so re-ingesting the same files changes nothing.

Concurrency: one ingest per tenant at a time (Postgres transaction-level
advisory lock). A second concurrent run fails fast with IngestBusy.
"""

import hashlib
import json
import logging
import os
import time as clock
import uuid
from collections import Counter, defaultdict
from datetime import UTC, datetime, time
from pathlib import Path

from pydantic import ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_sessionmaker
from app.models.tables import (
    Claim,
    DuplicateCandidate,
    IngestReject,
    IngestRun,
    MergeDecision,
    Member,
    SourceRecord,
)
from app.schemas.source import ClaimIn, MemberIn, MembersPageIn
from app.services.merge import (
    duplicate_key,
    effective_open_gaps,
    first_names_compatible,
    merge_member,
)

logger = logging.getLogger(__name__)

MEMBER_SOURCE = "northstar_members"
CLAIM_SOURCE = "claims_recent"
MEMBER_COLUMNS = [c.key for c in Member.__table__.columns]


class IngestBusy(Exception):
    """Another ingest for this tenant is running."""


def measure_year() -> int:
    return int(os.getenv("MEASURE_YEAR", "2026"))


def _hash(obj: object) -> str:
    canonical = json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _validation_reason(exc: ValidationError) -> str:
    # Field names and error types only -- never the offending values (may be PHI).
    parts = [f"{'.'.join(str(p) for p in e['loc'])}:{e['type']}" for e in exc.errors()]
    return "invalid: " + ", ".join(parts)[:280]


def _member_to_dict(m: Member) -> dict:
    return {k: getattr(m, k) for k in MEMBER_COLUMNS}


def _incoming_member(rec: MemberIn, event_time: datetime) -> dict:
    prefs = rec.contact_prefs
    return {
        "member_id": rec.member_id,
        "first_name": rec.first_name,
        "last_name": rec.last_name,
        "sex": rec.sex,
        "birth_year": rec.birth_year,
        "preferred_language": rec.preferred_language,
        "phone": rec.phone,
        "care_manager": rec.care_manager,
        "risk_level": rec.risk_level,
        "reported_open_gaps": list(rec.open_gaps),
        "last_contact_at": rec.last_contact_at,
        "last_contact_outcome": rec.last_contact_outcome,
        "phone_ok": prefs.phone if prefs else None,
        "sms_ok": prefs.sms if prefs else None,
        # Missing prefs => None => suppressed (fail closed).
        "do_not_contact": prefs.do_not_contact if prefs else None,
        "deceased_date": rec.deceased_date,
        "event_time": event_time,
    }


class _Run:
    def __init__(self, session: AsyncSession, tenant_id: str, run_id: str):
        self.s = session
        self.tenant_id = tenant_id
        self.run_id = run_id
        self.counts: Counter = Counter()
        self.steps: list[dict] = []
        self.closed: dict[str, set[str]] = defaultdict(set)

    async def load_closures(self) -> None:
        rows = await self.s.execute(
            select(Claim.member_id, Claim.code).where(
                Claim.tenant_id == self.tenant_id,
                Claim.note == "closes_gap",
                func.extract("year", Claim.service_date) == measure_year(),
            )
        )
        for member_id, code in rows:
            self.closed[member_id].add(code)

    async def reject(self, source: str, position: str, reason: str, payload) -> None:
        self.counts[f"{source}.rejected"] += 1
        self.s.add(
            IngestReject(
                tenant_id=self.tenant_id,
                run_id=self.run_id,
                source=source,
                position=position,
                reason=reason,
                payload=payload if isinstance(payload, dict) else {"raw": payload},
            )
        )

    def audit(self, member_id: str, decision: str, **detail) -> None:
        self.s.add(
            MergeDecision(
                tenant_id=self.tenant_id,
                run_id=self.run_id,
                member_id=member_id,
                decision=decision,
                detail=detail,
            )
        )

    async def step(self, name: str, kind: str, work) -> None:
        """Run one batch (a file or a phase) and record its own counts and timing."""
        before = Counter(self.counts)
        started = clock.perf_counter()
        await work
        delta = {k: v - before.get(k, 0) for k, v in self.counts.items() if v - before.get(k, 0)}
        self.steps.append(
            {
                "step": name,
                "kind": kind,
                "duration_ms": round((clock.perf_counter() - started) * 1000, 1),
                "summary": step_summary(kind, delta),
            }
        )

    async def members_page(self, path: Path) -> None:
        try:
            page = MembersPageIn.model_validate(json.loads(path.read_text(encoding="utf-8")))
        except (ValidationError, ValueError) as exc:
            reason = _validation_reason(exc) if isinstance(exc, ValidationError) else "unparseable file"
            await self.reject(MEMBER_SOURCE, path.name, reason, None)
            return

        snapshot_time = datetime.combine(page.snapshot_date, time.min, tzinfo=UTC)
        for idx, raw in enumerate(page.data):
            self.counts["members.received"] += 1
            position = f"{path.name}#{idx}"
            try:
                rec = MemberIn.model_validate(raw)
            except ValidationError as exc:
                await self.reject(MEMBER_SOURCE, position, _validation_reason(exc), raw)
                continue

            event_time = rec.updated_at or snapshot_time
            source_id = await self.s.scalar(
                insert(SourceRecord)
                .values(
                    tenant_id=self.tenant_id,
                    source=MEMBER_SOURCE,
                    source_member_id=rec.member_id,
                    event_time=event_time,
                    payload=raw,
                    payload_hash=_hash({"event_time": event_time, "record": raw}),
                    first_run_id=self.run_id,
                )
                .on_conflict_do_nothing(constraint="uq_source_record")
                .returning(SourceRecord.id)
            )
            if source_id is None:
                self.counts["members.replayed"] += 1
                continue

            await self._merge(rec, event_time, source_id)

    async def _merge(self, rec: MemberIn, event_time: datetime, source_id: int) -> None:
        existing = await self.s.get(
            Member, (self.tenant_id, rec.member_id), with_for_update=True
        )
        incoming = _incoming_member(rec, event_time)
        result = merge_member(_member_to_dict(existing) if existing else None, incoming)
        values = result.values
        values["open_gaps"] = effective_open_gaps(
            values["reported_open_gaps"], self.closed.get(rec.member_id, set())
        )
        values["source_record_id"] = source_id
        self.counts[f"members.{result.decision}"] += 1

        if existing is None:
            self.s.add(Member(tenant_id=self.tenant_id, **values))
        else:
            for key, value in values.items():
                if key not in ("tenant_id", "member_id"):
                    setattr(existing, key, value)

        self.audit(
            rec.member_id,
            result.decision,
            event_time=event_time.isoformat(),
            changed_fields=sorted(f for f in result.changed_fields if f != "member_id"),
            source_record_id=source_id,
        )

    async def claims(self, path: Path) -> None:
        try:
            rows = json.loads(path.read_text(encoding="utf-8")).get("data", [])
        except ValueError:
            await self.reject(CLAIM_SOURCE, path.name, "unparseable file", None)
            return

        for idx, raw in enumerate(rows):
            self.counts["claims.received"] += 1
            position = f"{path.name}#{idx}"
            try:
                claim = ClaimIn.model_validate(raw)
            except ValidationError as exc:
                await self.reject(CLAIM_SOURCE, position, _validation_reason(exc), raw)
                continue

            claim_id = await self.s.scalar(
                insert(Claim)
                .values(
                    tenant_id=self.tenant_id,
                    member_id=claim.member_id,
                    code=claim.code,
                    service_date=claim.service_date,
                    received_date=claim.received_date,
                    note=claim.note,
                    payload_hash=_hash(raw),
                    first_run_id=self.run_id,
                )
                .on_conflict_do_nothing(constraint="uq_claim")
                .returning(Claim.id)
            )
            if claim_id is None:
                self.counts["claims.replayed"] += 1
                continue
            self.counts["claims.stored"] += 1

            if claim.note != "closes_gap":
                continue
            if claim.service_date.year != measure_year():
                self.counts["claims.outside_measure_year"] += 1
                continue

            self.closed[claim.member_id].add(claim.code)
            member = await self.s.get(
                Member, (self.tenant_id, claim.member_id), with_for_update=True
            )
            if member is None:
                # Stored; applied automatically when the member record arrives.
                self.counts["claims.member_not_yet_known"] += 1
                continue
            if claim.code not in (member.open_gaps or []):
                self.counts["claims.no_matching_open_gap"] += 1
                continue
            member.open_gaps = effective_open_gaps(
                member.reported_open_gaps, self.closed[claim.member_id]
            )
            self.counts["claims.gap_closed"] += 1
            self.audit(claim.member_id, "gap_closed", code=claim.code, claim_id=claim_id)

    async def flag_duplicates(self) -> None:
        rows = (
            await self.s.execute(
                select(
                    Member.member_id,
                    Member.first_name,
                    Member.last_name,
                    Member.birth_year,
                    Member.sex,
                    Member.phone,
                ).where(Member.tenant_id == self.tenant_id)
            )
        ).mappings()
        blocks: dict[tuple, list[dict]] = defaultdict(list)
        for row in rows:
            key = duplicate_key(dict(row))
            if key:
                blocks[key].append(dict(row))

        for members in blocks.values():
            for i, a in enumerate(members):
                for b in members[i + 1 :]:
                    if not first_names_compatible(a["first_name"], b["first_name"]):
                        continue
                    id_a, id_b = sorted((a["member_id"], b["member_id"]))
                    new_id = await self.s.scalar(
                        insert(DuplicateCandidate)
                        .values(
                            tenant_id=self.tenant_id,
                            member_id_a=id_a,
                            member_id_b=id_b,
                            reason="same last name, birth year, sex, phone; first-name variant",
                            status="pending",
                        )
                        .on_conflict_do_nothing(constraint="uq_dup_pair")
                        .returning(DuplicateCandidate.id)
                    )
                    if new_id is not None:
                        self.counts["duplicates.flagged"] += 1
                        self.audit(id_a, "flag_possible_duplicate", other_member_id=id_b)


async def ingest_files(
    tenant_id: str, member_files: list[Path], claim_files: list[Path]
) -> dict:
    run_id = str(uuid.uuid4())
    sessionmaker = get_sessionmaker()
    files = [p.name for p in [*member_files, *claim_files]]

    async with sessionmaker() as s, s.begin():
        s.add(
            IngestRun(
                id=run_id,
                tenant_id=tenant_id,
                status="running",
                started_at=datetime.now(UTC),
                files=files,
                counts={},
            )
        )
    logger.info("ingest started", extra={"run_id": run_id, "tenant_id": tenant_id})

    try:
        async with sessionmaker() as s, s.begin():
            locked = await s.scalar(
                select(func.pg_try_advisory_xact_lock(func.hashtext(f"ingest:{tenant_id}")))
            )
            if not locked:
                raise IngestBusy()

            run = _Run(s, tenant_id, run_id)
            await run.load_closures()
            # Order inside a run does not matter for the result: event time decides.
            for path in member_files:
                await run.step(path.name, "members", run.members_page(path))
            for path in claim_files:
                await run.step(path.name, "claims", run.claims(path))
            await run.step("possible-duplicate check", "duplicates", run.flag_duplicates())

            counts = dict(sorted(run.counts.items()))
            await s.execute(
                update(IngestRun)
                .where(IngestRun.id == run_id)
                .values(
                    status="succeeded",
                    finished_at=datetime.now(UTC),
                    counts=counts,
                    steps=run.steps,
                )
            )
    except Exception as exc:
        reason = "another ingest is running" if isinstance(exc, IngestBusy) else type(exc).__name__
        async with sessionmaker() as s, s.begin():
            await s.execute(
                update(IngestRun)
                .where(IngestRun.id == run_id)
                .values(status="failed", finished_at=datetime.now(UTC), error=reason)
            )
        logger.error("ingest failed", extra={"run_id": run_id, "tenant_id": tenant_id, "error": reason})
        raise

    logger.info("ingest finished", extra={"run_id": run_id, "tenant_id": tenant_id, "counts": counts})
    return {
        "run_id": run_id,
        "status": "succeeded",
        "summary": summarize(counts),
        "steps": run.steps,
        "counts": counts,
    }


def step_summary(kind: str, d: dict) -> dict:
    """Per-batch counts (aggregate only)."""
    g = lambda key: int(d.get(key, 0))  # noqa: E731
    if kind == "members":
        return {
            "received": g("members.received"),
            "inserted_new": g("members.insert"),
            "updated_existing": g("members.update") + g("members.conflict")
            + g("members.stale+sticky") + g("members.unchanged+sticky"),
            "replays_skipped": g("members.replayed"),
            "older_events_ignored": g("members.stale"),
            "rejected_invalid": g("northstar_members.rejected"),
        }
    if kind == "claims":
        return {
            "received": g("claims.received"),
            "processed_new": g("claims.stored"),
            "replays_skipped": g("claims.replayed"),
            "gaps_closed": g("claims.gap_closed"),
            "rejected_invalid": g("claims_recent.rejected"),
        }
    return {"pairs_flagged_for_review": g("duplicates.flagged"), "auto_merged": 0}


def summarize(counts: dict) -> dict:
    """Readable, aggregate-only feedback for one run (no member data)."""
    c = lambda key: int(counts.get(key, 0))  # noqa: E731
    members = {
        "received": c("members.received"),
        "inserted_new": c("members.insert"),
        "updated_existing": c("members.update") + c("members.conflict")
        + c("members.stale+sticky") + c("members.unchanged+sticky"),
        "replays_skipped": c("members.replayed"),
        "older_events_ignored": c("members.stale"),
        "same_time_conflicts_kept_safer_value": c("members.conflict"),
        "rejected_invalid": c("northstar_members.rejected"),
    }
    claims = {
        "received": c("claims.received"),
        "processed_new": c("claims.stored"),
        "replays_skipped": c("claims.replayed"),
        "gaps_closed": c("claims.gap_closed"),
        "no_matching_open_gap": c("claims.no_matching_open_gap"),
        "waiting_for_member_record": c("claims.member_not_yet_known"),
        "outside_measure_year": c("claims.outside_measure_year"),
        "rejected_invalid": c("claims_recent.rejected"),
    }
    pairs = c("duplicates.flagged")
    messages = []
    if members["replays_skipped"] or claims["replays_skipped"]:
        messages.append(
            f"{members['replays_skipped']} member and {claims['replays_skipped']} claim records "
            "were already processed in an earlier run and were skipped (no changes)."
        )
    if pairs:
        messages.append(
            f"{pairs} possible duplicate pair(s) flagged for manual review. "
            "Records were NOT automatically merged."
        )
    rejected = members["rejected_invalid"] + claims["rejected_invalid"]
    if rejected:
        messages.append(f"{rejected} invalid record(s) rejected to the dead-letter table.")
    return {
        "members": members,
        "claims": claims,
        "possible_duplicates": {
            "new_pairs_flagged_for_review": pairs,
            "auto_merged": 0,
            "note": "Flagged for manual review only; records are never merged automatically.",
        },
        "scope": "This tenant only. Records are never compared or merged across tenants.",
        "messages": messages,
    }


DATA_DIR = Path(os.getenv("DATA_DIR", Path(__file__).resolve().parents[2] / "data"))


def bundled_files() -> tuple[list[Path], list[Path]]:
    members = sorted(DATA_DIR.glob("members_page_*.json"))
    claims = sorted(DATA_DIR.glob("*claims*.json"))
    return members, claims


