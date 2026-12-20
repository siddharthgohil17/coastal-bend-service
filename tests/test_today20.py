from datetime import UTC, datetime

import pytest

from app.services.ingest import bundled_files, ingest_files
from app.services.today20 import deadline_multiplier
from tests.conftest import member

AS_OF = "2026-12-20T12:00:00Z"  # 11 days before 2026-12-31


def h(key: str) -> dict:
    return {"X-API-Key": key}


@pytest.mark.parametrize(
    ("days_left", "expected"),
    [(0, 1.5), (1, 1.5), (29, 1.5), (30, 1.0), (31, 1.0), (45, 1.0), (-1, 1.0)],
)
def test_deadline_multiplier_boundary(days_left, expected):
    # Strictly less than 30 days -> 1.5x; 30 or more (or already passed) -> 1.0x.
    assert deadline_multiplier(days_left) == expected


async def _loaded(make_tenant):
    tenant_id, key = await make_tenant()
    await ingest_files(tenant_id, *bundled_files())
    return tenant_id, key


async def test_weight_applied_inside_30_days(client, make_tenant, monkeypatch):
    monkeypatch.setenv("MEASURE_YEAR_END_DATE", "2026-12-31")
    _, key = await _loaded(make_tenant)
    body = (await client.get("/v1/today-20", params={"as_of": AS_OF}, headers=h(key))).json()

    assert body["days_to_measure_year_end"] == 11
    assert body["deadline_multiplier"] == 1.5
    for item in body["items"]:
        assert item["multiplier"] == 1.5
        assert item["final_score"] == pytest.approx(item["base_score"] * 1.5)


async def test_no_weight_outside_30_days(client, make_tenant, monkeypatch):
    monkeypatch.setenv("MEASURE_YEAR_END_DATE", "2027-02-03")  # 45 days after AS_OF
    _, key = await _loaded(make_tenant)
    body = (await client.get("/v1/today-20", params={"as_of": AS_OF}, headers=h(key))).json()

    assert body["days_to_measure_year_end"] == 45
    assert all(i["multiplier"] == 1.0 and i["final_score"] == i["base_score"] for i in body["items"])


@pytest.mark.parametrize(
    ("year_end", "days", "mult"),
    [("2027-01-18", 29, 1.5), ("2027-01-19", 30, 1.0), ("2027-01-20", 31, 1.0)],
)
async def test_endpoint_29_30_31_day_boundaries(client, make_tenant, monkeypatch, year_end, days, mult):
    monkeypatch.setenv("MEASURE_YEAR_END_DATE", year_end)
    _, key = await _loaded(make_tenant)
    body = (await client.get("/v1/today-20", params={"as_of": AS_OF}, headers=h(key))).json()
    assert body["days_to_measure_year_end"] == days and body["deadline_multiplier"] == mult
    for i in body["items"]:
        assert i["multiplier"] == mult
        assert i["base_score"] == pytest.approx(sum(i["score_breakdown"].values()))
        assert i["final_score"] == pytest.approx(i["base_score"] * mult)


async def test_weighting_preserves_existing_relative_order(client, make_tenant, monkeypatch):
    _, key = await _loaded(make_tenant)
    monkeypatch.setenv("MEASURE_YEAR_END_DATE", "2026-12-31")  # weighted (11 days)
    weighted = (await client.get("/v1/today-20", params={"as_of": AS_OF}, headers=h(key))).json()
    monkeypatch.setenv("MEASURE_YEAR_END_DATE", "2027-06-30")  # not weighted
    plain = (await client.get("/v1/today-20", params={"as_of": AS_OF}, headers=h(key))).json()
    assert weighted["deadline_multiplier"] == 1.5 and plain["deadline_multiplier"] == 1.0
    assert [i["member_id"] for i in weighted["items"]] == [i["member_id"] for i in plain["items"]]


async def test_returns_at_most_20_ordered_by_final_score(client, make_tenant):
    _, key = await _loaded(make_tenant)
    body = (await client.get("/v1/today-20", params={"as_of": AS_OF}, headers=h(key))).json()

    assert body["eligible_total"] > 20
    assert len(body["items"]) == 20
    scores = [i["final_score"] for i in body["items"]]
    assert scores == sorted(scores, reverse=True)
    assert [i["rank"] for i in body["items"]] == list(range(1, 21))


async def test_safety_exclusions_still_apply(client, make_tenant, write_page):
    tenant_id, key = await make_tenant()
    page = write_page("p.json", "2026-12-10", [
        member("SYN-M-800001", last_name="Alpha", phone="(303) 555-0101", risk_level="Very High", open_gaps=["GSD", "CBP", "EED"],
               contact_prefs={"phone": True, "sms": False, "do_not_contact": True}),
        member("SYN-M-800002", last_name="Bravo", phone="(303) 555-0102", risk_level="Very High", open_gaps=["GSD", "CBP", "EED"],
               deceased_date="2026-11-01"),
        member("SYN-M-800003", last_name="Charlie", phone="(303) 555-0103", risk_level="Very High", open_gaps=["GSD", "CBP", "EED"],
               last_contact_at="2026-10-01T10:00:00Z", last_contact_outcome="wrong_number"),
        member("SYN-M-800004", last_name="Delta", phone="(303) 555-0104", risk_level="Low", open_gaps=["GSD"]),
    ])
    await ingest_files(tenant_id, [page], [])
    body = (await client.get("/v1/today-20", params={"as_of": AS_OF}, headers=h(key))).json()

    assert [i["member_id"] for i in body["items"]] == ["SYN-M-800004"]
    assert body["excluded_reason_counts"] == {
        "deceased": 1, "opted_out": 1, "wrong_number_verify_phone": 1,
    }


async def test_full_bundled_data_never_returns_suppressed_members(client, make_tenant):
    _, key = await _loaded(make_tenant)
    body = (await client.get("/v1/today-20", params={"as_of": AS_OF}, headers=h(key))).json()
    for i in body["items"]:
        assert i["contact_prefs"]["do_not_contact"] is False
        assert i["deceased_date"] is None
        assert i["last_contact_outcome"] != "wrong_number"


async def test_flag_off_keeps_endpoint_but_removes_deadline_weight(client, make_tenant, monkeypatch):
    monkeypatch.setenv("MEASURE_YEAR_END_DATE", "2026-12-31")  # 11 days: would be weighted
    _, key = await _loaded(make_tenant)
    on = (await client.get("/v1/today-20", params={"as_of": AS_OF}, headers=h(key))).json()

    monkeypatch.setenv("TODAY_20_ENABLED", "false")
    resp = await client.get("/v1/today-20", params={"as_of": AS_OF}, headers=h(key))
    assert resp.status_code == 200
    off = resp.json()
    assert off["deadline_weight_enabled"] is False and off["deadline_multiplier"] == 1.0
    assert len(off["items"]) == 20
    assert all(i["multiplier"] == 1.0 and i["final_score"] == i["base_score"] for i in off["items"])
    # Same members, same order, same base scores; only the weight is removed.
    assert [(i["member_id"], i["base_score"]) for i in off["items"]] == \
        [(i["member_id"], i["base_score"]) for i in on["items"]]


async def test_call_list_identical_with_flag_on_and_off(client, make_tenant, monkeypatch):
    _, key = await _loaded(make_tenant)
    params = {"care_manager": "Ito M.", "as_of": AS_OF, "limit": 200}
    monkeypatch.setenv("TODAY_20_ENABLED", "true")
    on = (await client.get("/v1/call-list", params=params, headers=h(key))).json()
    monkeypatch.setenv("TODAY_20_ENABLED", "false")
    off = (await client.get("/v1/call-list", params=params, headers=h(key))).json()
    assert on == off


async def test_tenant_isolation(client, make_tenant):
    await _loaded(make_tenant)
    _, other_key = await make_tenant()
    body = (await client.get("/v1/today-20", headers=h(other_key))).json()
    assert body["items"] == [] and body["eligible_total"] == 0
    assert (await client.get("/v1/today-20")).status_code == 401


async def test_base_score_reproduces_existing_call_list_order(client, make_tenant):
    """Base ranking is the call-list ranking; only the multiplier is new."""
    _, key = await _loaded(make_tenant)
    for cm in ["Chandra P.", "Engström K.", "Gomez L.", "Huang J.", "Ito M.", "Jackson D."]:
        params = {"care_manager": cm, "as_of": AS_OF}
        call_list = (await client.get("/v1/call-list", params={**params, "limit": 20}, headers=h(key))).json()
        today = (await client.get("/v1/today-20", params=params, headers=h(key))).json()
        assert [i["member_id"] for i in today["items"]] == [i["member_id"] for i in call_list["items"]][:20], cm


async def test_call_list_response_shape_unchanged(client, make_tenant):
    _, key = await _loaded(make_tenant)
    body = (await client.get("/v1/call-list", params={"care_manager": "Ito M.", "as_of": AS_OF}, headers=h(key))).json()
    assert set(body) == {
        "care_manager", "as_of", "ordering", "callable_total", "items",
        "excluded_total", "excluded_reason_counts", "excluded",
    }
    assert "multiplier" not in body["items"][0] and "final_score" not in body["items"][0]
    assert set(body["items"][0]) == {
        "rank", "member_id", "first_name", "last_name", "sex", "birth_year", "preferred_language",
        "phone", "care_manager", "risk_level", "open_gaps", "last_contact_at", "last_contact_outcome",
        "contact_prefs", "deceased_date", "last_attempt_at", "possible_duplicates", "priority_reason",
    }
