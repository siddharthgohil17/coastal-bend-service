from datetime import UTC, datetime, timedelta

from app.db.session import dispose_engine
from app.services.ingest import bundled_files, ingest_files
from tests.conftest import member


def h(key: str) -> dict:
    return {"X-API-Key": key}


async def test_requests_without_valid_key_are_rejected(client):
    assert (await client.get("/v1/members")).status_code == 401
    assert (await client.get("/v1/members", headers=h("wrong-key"))).status_code == 401


async def test_tenant_cannot_read_or_write_another_tenants_data(client, make_tenant):
    tenant_a, key_a = await make_tenant()
    _, key_b = await make_tenant()
    await ingest_files(tenant_a, *bundled_files())

    lookup = {"member_id": "SYN-M-612556"}
    assert (await client.post("/v1/members/lookup", json=lookup, headers=h(key_a))).status_code == 200
    assert (await client.post("/v1/members/lookup", json=lookup, headers=h(key_b))).status_code == 404

    search_b = (await client.get("/v1/members", headers=h(key_b))).json()
    assert search_b["total"] == 0

    calls_b = (await client.get("/v1/call-list", params={"care_manager": "Ito M."}, headers=h(key_b))).json()
    assert calls_b["items"] == [] and calls_b["excluded"] == []

    outcome = {"member_id": "SYN-M-612556", "outcome": "reached"}
    assert (await client.post("/v1/outcomes", json=outcome, headers=h(key_b))).status_code == 404

    status_b = (await client.get("/v1/admin/status", headers=h(key_b))).json()
    assert status_b["members"]["total"] == 0
    assert status_b["possible_duplicate_pairs_pending_review"] == 0


async def test_call_list_never_contains_opted_out_or_deceased(client, make_tenant):
    tenant_id, key = await make_tenant()
    await ingest_files(tenant_id, *bundled_files())
    managers = {m["care_manager"] for m in (await client.get("/v1/members?limit=200", headers=h(key))).json()["items"]}

    excluded_reasons = set()
    for cm in managers:
        body = (await client.get("/v1/call-list", params={"care_manager": cm, "limit": 200}, headers=h(key))).json()
        for item in body["items"]:
            assert item["contact_prefs"]["do_not_contact"] is False
            assert item["deceased_date"] is None
            assert item["last_contact_outcome"] != "wrong_number"
        for ex in body["excluded"]:
            excluded_reasons.update(ex["reasons"])
    assert {"opted_out", "deceased", "wrong_number_verify_phone"} <= excluded_reasons


async def test_call_list_order_is_risk_then_gaps_then_contact_age(client, make_tenant):
    tenant_id, key = await make_tenant()
    await ingest_files(tenant_id, *bundled_files())
    items = (await client.get("/v1/call-list", params={"care_manager": "Ito M.", "limit": 200}, headers=h(key))).json()["items"]
    rank = {"Very High": 4, "High": 3, "Moderate": 2, "Low": 1}
    keys = [(-rank[i["risk_level"]], -len(i["open_gaps"])) for i in items]
    assert keys == sorted(keys)


async def test_unknown_contact_prefs_fail_closed(client, make_tenant, write_page):
    tenant_id, key = await make_tenant()
    rec = member("SYN-M-200001")
    del rec["contact_prefs"]
    await ingest_files(tenant_id, [write_page("p.json", "2026-12-10", [rec])], [])

    body = (await client.get("/v1/call-list", params={"care_manager": "Tester A."}, headers=h(key))).json()
    assert body["items"] == []
    # Missing prefs: opt-out status AND phone permission are both unknown.
    assert body["excluded"][0]["reasons"] == [
        "contact_preference_unknown",
        "phone_contact_not_permitted",
    ]


async def test_possible_duplicate_of_opted_out_member_is_excluded_not_merged(client, make_tenant, write_page):
    tenant_id, key = await make_tenant()
    page = write_page(
        "p.json",
        "2026-12-10",
        [
            member("SYN-M-300001", first_name="Katherine", last_name="Underhill"),
            member(
                "SYN-M-300002",
                first_name="Kate",
                last_name="Underhill",
                contact_prefs={"phone": True, "sms": False, "do_not_contact": True},
            ),
        ],
    )
    await ingest_files(tenant_id, [page], [])

    body = (await client.get("/v1/call-list", params={"care_manager": "Tester A."}, headers=h(key))).json()
    assert body["items"] == []
    katherine = next(e for e in body["excluded"] if e["member_id"] == "SYN-M-300001")
    assert katherine["reasons"] == ["possible_duplicate_of_suppressed_member"]
    assert katherine["suppressed_possible_duplicates"] == ["SYN-M-300002"]

    # Not merged and status not copied: Katherine's own record is unchanged.
    detail = (await client.post("/v1/members/lookup", json={"member_id": "SYN-M-300001"}, headers=h(key))).json()
    assert detail["contact_prefs"]["do_not_contact"] is False
    assert detail["possible_duplicates"] == ["SYN-M-300002"]


async def test_outcome_persists_across_restart_and_is_idempotent(client, make_tenant, write_page):
    tenant_id, key = await make_tenant()
    await ingest_files(tenant_id, [write_page("p.json", "2026-12-10", [member("SYN-M-400001")])], [])
    attempt = datetime.now(UTC) - timedelta(days=2)
    payload = {
        "member_id": "SYN-M-400001",
        "outcome": "no_answer",
        "contacted_at": attempt.isoformat(),
        "idempotency_key": "call-400001-1",
    }

    first = await client.post("/v1/outcomes", json=payload, headers=h(key))
    second = await client.post("/v1/outcomes", json=payload, headers=h(key))
    assert first.status_code == 201 and first.json()["created"] is True
    assert second.json()["created"] is False and second.json()["id"] == first.json()["id"]

    await dispose_engine()  # drop every pooled connection, like a process restart

    detail = (await client.post("/v1/members/lookup", json={"member_id": "SYN-M-400001"}, headers=h(key))).json()
    assert detail["last_contact_outcome"] == "no_answer"
    status = (await client.get("/v1/admin/status", headers=h(key))).json()
    assert status["contact_outcomes_logged"] == 1

    # 7-day cooldown from the persisted attempt time.
    now_list = (await client.get("/v1/call-list", params={"care_manager": "Tester A."}, headers=h(key))).json()
    assert now_list["excluded"][0]["reasons"] == ["contacted_within_7_days"]
    later = (attempt + timedelta(days=8)).isoformat()
    later_list = (
        await client.get("/v1/call-list", params={"care_manager": "Tester A.", "as_of": later}, headers=h(key))
    ).json()
    assert [i["member_id"] for i in later_list["items"]] == ["SYN-M-400001"]


async def test_wrong_number_outcome_requires_phone_verification(client, make_tenant, write_page):
    tenant_id, key = await make_tenant()
    await ingest_files(tenant_id, [write_page("p.json", "2026-12-10", [member("SYN-M-500001")])], [])
    attempt = (datetime.now(UTC) - timedelta(days=30)).isoformat()
    await client.post(
        "/v1/outcomes",
        json={"member_id": "SYN-M-500001", "outcome": "wrong_number", "contacted_at": attempt},
        headers=h(key),
    )
    body = (await client.get("/v1/call-list", params={"care_manager": "Tester A."}, headers=h(key))).json()
    assert body["excluded"][0]["verify_phone"] is True
    assert "wrong_number_verify_phone" in body["excluded"][0]["reasons"]


async def test_invalid_outcome_value_is_rejected(client, make_tenant):
    _, key = await make_tenant()
    bad = {"member_id": "SYN-M-000001", "outcome": "made_up"}
    assert (await client.post("/v1/outcomes", json=bad, headers=h(key))).status_code == 422


async def test_demo_tenant_is_rate_limited(client, make_tenant, monkeypatch):
    monkeypatch.setenv("DEMO_RATE_LIMIT_PER_MINUTE", "3")
    _, key = await make_tenant(is_demo=True)
    codes = [(await client.get("/v1/members", headers=h(key))).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]


async def test_logs_contain_no_member_data_or_bodies(client, make_tenant, write_page, caplog):
    tenant_id, key = await make_tenant()
    rec = member(
        "SYN-M-600001", first_name="Zebulon", last_name="Quixwright", phone="(303) 555-0199",
        care_manager="Logcheck Z.",
    )
    caplog.set_level("DEBUG")
    await ingest_files(tenant_id, [write_page("p.json", "2026-12-10", [rec])], [])
    await client.post("/v1/members/lookup", json={"member_id": "SYN-M-600001"}, headers=h(key))
    await client.get("/v1/members", params={"care_manager": "Logcheck Z."}, headers=h(key))
    await client.get("/v1/call-list", params={"care_manager": "Logcheck Z."}, headers=h(key))
    await client.post(
        "/v1/outcomes", json={"member_id": "SYN-M-600001", "outcome": "reached"}, headers=h(key)
    )
    await client.post("/v1/members/lookup", json={"member_id": "SYN-M-999999"}, headers=h(key))  # 404 path

    app_records = [r for r in caplog.records if r.name.startswith("app")]
    assert app_records, "expected structured app logs"
    forbidden = ["SYN-M-600001", "SYN-M-999999", "Zebulon", "Quixwright", "555-0199", '"outcome"', "reached"]
    for record in app_records:
        text = record.getMessage() + " " + str(record.__dict__)
        for value in forbidden:
            assert value not in text, f"{value!r} leaked into log {record.name}"
    routes = {getattr(r, "route", None) for r in app_records}
    assert "/v1/members/lookup" in routes  # route template logged, not the values


async def test_ingest_cannot_be_triggered_without_a_valid_key(client):
    assert (await client.post("/v1/admin/ingest")).status_code == 401
    assert (await client.post("/v1/admin/ingest", headers=h("not-a-key"))).status_code == 401


async def test_public_status_page_has_no_member_data(client, make_tenant):
    html_page = (await client.get("/admin/status")).text
    assert "SYN-M-" not in html_page and "555-" not in html_page


async def test_ingest_endpoint_reports_clear_feedback(client, make_tenant):
    _, key = await make_tenant()

    first = (await client.post("/v1/admin/ingest", headers=h(key))).json()["summary"]
    second = (await client.post("/v1/admin/ingest", headers=h(key))).json()["summary"]

    assert first["members"]["inserted_new"] == 115
    assert first["claims"]["processed_new"] == 8 and first["claims"]["gaps_closed"] == 4
    assert first["possible_duplicates"] == {
        "new_pairs_flagged_for_review": 3,
        "auto_merged": 0,
        "note": "Flagged for manual review only; records are never merged automatically.",
    }
    assert second["members"]["replays_skipped"] == 115
    assert second["members"]["inserted_new"] == 0 and second["members"]["updated_existing"] == 0
    assert second["claims"]["replays_skipped"] == 8
    assert any("already processed" in m for m in second["messages"])

    status = (await client.get("/v1/admin/status", headers=h(key))).json()
    assert [r["summary"]["members"]["replays_skipped"] for r in status["ingest_runs"]] == [115, 0]


async def test_ingest_reports_each_batch_step(client, make_tenant):
    _, key = await make_tenant()
    body = (await client.post("/v1/admin/ingest", headers=h(key))).json()
    assert [s["step"] for s in body["steps"]] == [
        "members_page_1.json",
        "members_page_2.json",
        "members_page_3.json",
        "recent_claims.json",
        "possible-duplicate check",
    ]
    assert [s["summary"].get("inserted_new") for s in body["steps"][:3]] == [50, 50, 15]
    assert body["steps"][3]["summary"]["gaps_closed"] == 4
    assert body["steps"][4]["summary"] == {"pairs_flagged_for_review": 3, "auto_merged": 0}


async def test_public_status_json_has_no_member_data(client):
    body = (await client.get("/admin/status.json")).text
    assert "SYN-M-" not in body
    assert "555-" not in body


# --- newer exports vs suppression (source authority + event time) ---------------

OPTED_OUT = {"phone": True, "sms": False, "do_not_contact": True}
OPTED_IN = {"phone": True, "sms": False, "do_not_contact": False}


async def _reasons(client, key, member_id):
    d = (await client.post("/v1/members/lookup", json={"member_id": member_id}, headers=h(key))).json()
    return d["not_callable_reasons"], d


async def test_newer_export_never_clears_death(client, make_tenant, write_page):
    tenant_id, key = await make_tenant()
    await ingest_files(tenant_id, [write_page("a.json", "2026-12-01", [member("SYN-M-700001", deceased_date="2026-11-20")])], [])
    await ingest_files(tenant_id, [write_page("b.json", "2026-12-10", [member("SYN-M-700001", deceased_date=None)])], [])
    reasons, d = await _reasons(client, key, "SYN-M-700001")
    assert d["deceased_date"] == "2026-11-20" and "deceased" in reasons


async def test_opt_out_only_lifted_by_newer_authoritative_export(client, make_tenant, write_page):
    tenant_id, key = await make_tenant()
    await ingest_files(tenant_id, [write_page("out.json", "2026-12-10", [member("SYN-M-700002", contact_prefs=OPTED_OUT)])], [])

    # Older Northstar export saying "opted in" is stale: opt-out stays.
    await ingest_files(tenant_id, [write_page("older.json", "2026-12-01", [member("SYN-M-700002", contact_prefs=OPTED_IN)])], [])
    assert "opted_out" in (await _reasons(client, key, "SYN-M-700002"))[0]

    # Claims and contact outcomes never change opt-out.
    await client.post("/v1/outcomes", json={"member_id": "SYN-M-700002", "outcome": "reached",
                      "contacted_at": "2026-11-01T10:00:00Z"}, headers=h(key))
    assert "opted_out" in (await _reasons(client, key, "SYN-M-700002"))[0]

    # A newer Northstar export (the opt-out authority) may record re-consent.
    await ingest_files(tenant_id, [write_page("newer.json", "2026-12-15", [member("SYN-M-700002", contact_prefs=OPTED_IN)])], [])
    assert "opted_out" not in (await _reasons(client, key, "SYN-M-700002"))[0]


async def test_wrong_number_not_cleared_by_export_with_older_contact(client, make_tenant, write_page):
    tenant_id, key = await make_tenant()
    await ingest_files(tenant_id, [write_page("a.json", "2026-12-10", [member("SYN-M-700003")])], [])
    await client.post("/v1/outcomes", json={"member_id": "SYN-M-700003", "outcome": "wrong_number",
                      "contacted_at": "2026-12-12T10:00:00Z"}, headers=h(key))
    # Newer export, but its last contact is older than our logged wrong_number.
    await ingest_files(tenant_id, [write_page("b.json", "2026-12-14", [member(
        "SYN-M-700003", last_contact_at="2026-12-05T10:00:00Z", last_contact_outcome="voicemail")])], [])
    reasons, d = await _reasons(client, key, "SYN-M-700003")
    assert d["last_contact_outcome"] == "wrong_number" and "wrong_number_verify_phone" in reasons


async def test_duplicate_safety_exclusion_survives_newer_export(client, make_tenant, write_page):
    tenant_id, key = await make_tenant()
    pair = lambda snap: write_page(f"p{snap}.json", snap, [  # noqa: E731
        member("SYN-M-700004", first_name="Clifford", last_name="Lomeli"),
        member("SYN-M-700005", first_name="Cliff", last_name="Lomeli", contact_prefs=OPTED_OUT),
    ])
    await ingest_files(tenant_id, [pair("2026-12-10")], [])
    await ingest_files(tenant_id, [pair("2026-12-15")], [])  # newer export, same people
    reasons, d = await _reasons(client, key, "SYN-M-700004")
    assert reasons == ["possible_duplicate_of_suppressed_member"]
    assert d["contact_prefs"]["do_not_contact"] is False  # status never copied
