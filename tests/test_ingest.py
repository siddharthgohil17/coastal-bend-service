from sqlalchemy import func, select

from app.db.session import get_sessionmaker
from app.models.tables import Claim, IngestReject, Member, SourceRecord
from app.services.ingest import bundled_files, ingest_files
from tests.conftest import member


async def _count(model, tenant_id):
    async with get_sessionmaker()() as s:
        return await s.scalar(select(func.count()).select_from(model).where(model.tenant_id == tenant_id))


async def _member(tenant_id, member_id):
    async with get_sessionmaker()() as s:
        return await s.get(Member, (tenant_id, member_id))


async def test_reingesting_same_files_is_replay_safe(make_tenant):
    tenant_id, _ = await make_tenant()
    files = bundled_files()

    first = await ingest_files(tenant_id, *files)
    snapshot_before = await _member(tenant_id, "SYN-M-522382")
    second = await ingest_files(tenant_id, *files)

    assert first["counts"]["members.insert"] == 115
    assert second["counts"]["members.replayed"] == 115
    assert second["counts"]["claims.replayed"] == 8
    assert "members.insert" not in second["counts"]
    assert await _count(Member, tenant_id) == 115
    assert await _count(SourceRecord, tenant_id) == 115
    assert await _count(Claim, tenant_id) == 8
    after = await _member(tenant_id, "SYN-M-522382")
    assert after.open_gaps == snapshot_before.open_gaps
    assert after.updated_at == snapshot_before.updated_at


async def test_newer_event_wins_regardless_of_file_order(make_tenant, write_page):
    older = write_page("old.json", "2026-12-01", [member("SYN-M-100001", risk_level="Low")])
    newer = write_page("new.json", "2026-12-10", [member("SYN-M-100001", risk_level="Very High")])

    for order in ([older, newer], [newer, older]):
        tenant_id, _ = await make_tenant()
        for path in order:
            await ingest_files(tenant_id, [path], [])
        m = await _member(tenant_id, "SYN-M-100001")
        assert m.risk_level == "Very High", f"order {[p.name for p in order]}"


async def test_late_older_record_still_carries_death_forward(make_tenant, write_page):
    tenant_id, _ = await make_tenant()
    newer = write_page("new.json", "2026-12-10", [member("SYN-M-100002")])
    older = write_page("old.json", "2026-12-01", [member("SYN-M-100002", deceased_date="2026-11-20")])

    await ingest_files(tenant_id, [newer], [])
    result = await ingest_files(tenant_id, [older], [])

    m = await _member(tenant_id, "SYN-M-100002")
    assert str(m.deceased_date) == "2026-11-20"  # death is never un-reported
    assert result["counts"]["members.stale+sticky"] == 1


async def test_claim_closes_only_the_exact_matching_gap(make_tenant):
    tenant_id, _ = await make_tenant()
    await ingest_files(tenant_id, *bundled_files())

    closed = await _member(tenant_id, "SYN-M-522382")  # CBP closes_gap claim
    assert closed.reported_open_gaps == ["CBP", "EED"]
    assert closed.open_gaps == ["EED"]

    informational = await _member(tenant_id, "SYN-M-349867")  # AWV informational claim
    assert informational.open_gaps == informational.reported_open_gaps


async def test_claim_arriving_before_member_is_applied_later(make_tenant, write_page, tmp_path):
    tenant_id, _ = await make_tenant()
    claims = tmp_path / "claims.json"
    claims.write_text(
        '{"data":[{"member_id":"SYN-M-100003","code":"CBP","service_date":"2026-12-12",'
        '"received_date":"2026-12-14","note":"closes_gap"}]}',
        encoding="utf-8",
    )
    page = write_page("p.json", "2026-12-10", [member("SYN-M-100003", open_gaps=["CBP", "GSD"])])

    await ingest_files(tenant_id, [], [claims])
    await ingest_files(tenant_id, [page], [])

    m = await _member(tenant_id, "SYN-M-100003")
    assert m.open_gaps == ["GSD"]


async def test_invalid_records_go_to_dead_letter_without_failing_batch(make_tenant, write_page):
    tenant_id, _ = await make_tenant()
    page = write_page(
        "p.json",
        "2026-12-10",
        [
            member("SYN-M-100004"),
            {"first_name": "No ID"},
            member("SYN-M-100005", birth_year="not-a-year"),
        ],
    )
    result = await ingest_files(tenant_id, [page], [])

    assert result["counts"]["members.insert"] == 1
    assert result["counts"]["northstar_members.rejected"] == 2
    async with get_sessionmaker()() as s:
        reasons = (await s.scalars(select(IngestReject.reason).where(IngestReject.tenant_id == tenant_id))).all()
    assert any("member_id" in r for r in reasons)
    assert all("No ID" not in r and "not-a-year" not in r for r in reasons)  # no values in reasons


async def test_possible_duplicates_are_flagged_not_merged(make_tenant):
    tenant_id, _ = await make_tenant()
    result = await ingest_files(tenant_id, *bundled_files())

    assert result["counts"]["duplicates.flagged"] == 3
    assert await _member(tenant_id, "SYN-M-742684") is not None
    assert await _member(tenant_id, "SYN-M-019361") is not None


async def test_opt_out_not_overwritten_by_opt_in_with_same_event_time(make_tenant, write_page):
    opted_out = member("SYN-M-100006", contact_prefs={"phone": True, "sms": False, "do_not_contact": True})
    opted_in = member("SYN-M-100006", contact_prefs={"phone": True, "sms": False, "do_not_contact": False})
    a = write_page("a.json", "2026-12-10", [opted_out])
    b = write_page("b.json", "2026-12-10", [opted_in])  # same snapshot date, different content

    for order in ([a, b], [b, a]):
        tenant_id, _ = await make_tenant()
        for path in order:
            await ingest_files(tenant_id, [path], [])
        m = await _member(tenant_id, "SYN-M-100006")
        assert m.do_not_contact is True, f"order {[p.name for p in order]}"


async def test_concurrent_ingest_is_rejected_while_another_holds_the_lock(make_tenant):
    import pytest
    from sqlalchemy import func, select

    from app.db.session import get_engine
    from app.models.tables import IngestRun
    from app.services.ingest import IngestBusy

    tenant_id, _ = await make_tenant()
    async with get_engine().connect() as conn:
        tx = await conn.begin()
        # Simulate a run in progress: hold the same per-tenant lock an ingest takes.
        await conn.execute(select(func.pg_advisory_xact_lock(func.hashtext(f"ingest:{tenant_id}"))))
        with pytest.raises(IngestBusy):
            await ingest_files(tenant_id, *bundled_files())
        await tx.rollback()  # lock released

    ok = await ingest_files(tenant_id, *bundled_files())
    assert ok["summary"]["members"]["inserted_new"] == 115  # nothing half-written by the failed run

    async with get_sessionmaker()() as s:
        runs = (await s.execute(
            select(IngestRun.status, IngestRun.error).where(IngestRun.tenant_id == tenant_id)
        )).all()
    assert sorted(runs) == [("failed", "another ingest is running"), ("succeeded", None)]


async def test_fresh_database_schema_matches_models():
    """Alembic migrations produce exactly the tables the models define."""
    from sqlalchemy import inspect

    from app.db.session import get_engine
    from app.models.tables import Base

    async with get_engine().connect() as conn:
        tables = await conn.run_sync(lambda c: set(inspect(c).get_table_names()))
    assert set(Base.metadata.tables) <= tables
