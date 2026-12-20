# Coastal Bend Member Service

Replay-safe ingest-and-merge service that turns Northstar member exports and a claims
feed into tenant-scoped golden member records, and serves lookups, care-manager search,
prioritised call lists and contact outcomes.

- **Live:** https://coastal-bend-service.onrender.com (free tier: first request after idle can take ~50 s)
- **Status page:** https://coastal-bend-service.onrender.com/admin/status
- **API docs:** https://coastal-bend-service.onrender.com/docs
- **Demo API key:** `coastal-demo-key` (synthetic demo tenant only, rate limited)

Stack: Python 3.13, FastAPI, SQLAlchemy 2 (async) + asyncpg, PostgreSQL 17, Alembic, pytest.

## Try it

```bash
BASE=https://coastal-bend-service.onrender.com
KEY="X-API-Key: coastal-demo-key"

curl -X POST -H "$KEY" $BASE/v1/admin/ingest                     # replay-safe: run it twice
curl -H "$KEY" "$BASE/v1/members?care_manager=Ito%20M.&limit=5"
curl -H "$KEY" -H 'content-type: application/json' \
     -d '{"member_id":"SYN-M-019361"}' $BASE/v1/members/lookup
curl -H "$KEY" "$BASE/v1/call-list?care_manager=Ito%20M.&limit=10"
curl -H "$KEY" "$BASE/v1/today-20?care_manager=Ito%20M."
curl -H "$KEY" -H 'content-type: application/json' \
     -d '{"member_id":"SYN-M-612556","outcome":"no_answer","idempotency_key":"demo-call-1"}' \
     $BASE/v1/outcomes
```

| Endpoint | Purpose |
|---|---|
| `GET /health`, `GET /ready` | Liveness; readiness checks the database (`503` with reason if not) |
| `POST /v1/admin/ingest` | Ingest the bundled export files into the caller's tenant; returns a run summary |
| `GET /v1/admin/status` | Tenant-scoped JSON: ingest runs, counts, rejects |
| `GET /admin/status` | Demo-tenant dashboard: health, totals, every ingest run broken into batches (page 1-3, claims, duplicate check) and a "Run ingest" panel. Aggregates only |
| `POST /v1/members/lookup` | Member by ID. ID goes in the body so it never appears in URLs or access logs |
| `GET /v1/members` | Search: `care_manager`, `risk_level`, `gap`, `limit`, `offset` |
| `GET /v1/call-list` | Prioritised call list for one care manager, with exclusions and reasons (unchanged) |
| `GET /v1/today-20` | Today's 20: top 20 callable members with the measure-year deadline weight and a score breakdown (`care_manager` optional) |
| `POST /v1/outcomes` | Log a contact outcome (`reached`, `voicemail`, `no_answer`, `wrong_number`) |
| `GET /metrics` | Prometheus-style request counters |

## Run locally

```bash
cp .env.example .env                    # local-only values
docker compose up -d db                 # Postgres 17 on localhost:5434
python -m venv .venv && . .venv/bin/activate    # Windows: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
alembic upgrade head
python -m app.cli ingest                # seed the demo tenant (replay-safe)
uvicorn app.main:app --port 8001        # http://127.0.0.1:8001/docs
python -m pytest -v                     # 58 tests, needs the database
```

Docker image: `docker build -t coastal-bend-service .`; the container runs `alembic upgrade head`
then serves on `$PORT` (default 8000). A Kubernetes example is in `k8s/deployment.yaml`.

Configuration: `DATABASE_URL` (plain `postgresql://` is accepted), `DEMO_API_KEY`,
`TENANT_API_KEYS="id:Name:key;..."` for real tenants, `RATE_LIMIT_PER_MINUTE`,
`DEMO_RATE_LIMIT_PER_MINUTE`, `MEASURE_YEAR` (2026), `AUTO_INGEST_ON_STARTUP` (default `false`),
`TODAY_20_ENABLED` (default `true`), `MEASURE_YEAR_END_DATE` (default `2026-12-31`).

## How it works

**Tenant isolation.** The tenant is resolved on the server from the API key (stored as a
SHA-256 hash); clients never send a tenant id. Every table has `tenant_id`, the golden
record key is `(tenant_id, member_id)`, and every read and write in `app/services` takes
`tenant_id` and filters on it, including duplicate checks, outcomes and status. Unknown
or other-tenant member IDs return `404`.

**Replay safety.** Each distinct record is stored once in `source_records`, unique on
`(tenant, source, sha256(record + event time))`. A record already stored is skipped, so
re-ingesting the same files changes nothing. Claims and outcomes use the same pattern
(content hash, idempotency key). One ingest per tenant at a time (Postgres advisory lock;
a concurrent run gets `409`).

**Merge by event time** (`app/services/merge.py`, pure functions):
- newer event time wins for snapshot fields; an older record never overwrites newer data;
- `deceased_date` is sticky (a late, older record can still report a death);
- last contact keeps the newest attempt, whether from the export or a logged outcome;
- same event time with different content: keep the current values but take the safer
  `do_not_contact` (fail closed);
- missing `contact_prefs` means do not contact.

**Claims.** Only `closes_gap` claims in the measure year close a gap, and only the exact
matching open gap code. A claim that arrives before its member is stored and applied
when the member record arrives.

**Identity.** Exact `member_id` match only. Possible duplicates (same last name, birth
year, sex and phone, plus a nickname-compatible first name) are flagged in
`duplicate_candidates` for manual review and never merged. Phone alone never matches.

**Call list** (per care manager). Order: risk (Very High → Low), number of open gaps,
never contacted first, then longest since last attempt. Excluded, each with a visible
reason: deceased; opted out; contact preference unknown; phone contact not permitted;
no phone; last outcome `wrong_number` (`verify_phone: true`); no open gaps; contact
attempt in the last 7 days (export timestamp or persisted outcome); possible duplicate of
an opted-out, deceased or unknown-preference member (safety exclusion only; nothing is
merged or copied).

**Logs.** JSON lines with request id, method, route template (e.g. `/v1/call-list`),
status, duration and tenant id. Uvicorn's access log is disabled because it prints raw
URLs. Reject reasons contain field names and error types, never values. A test asserts a
looked-up member ID never reaches the logs.

**Dead letter and audit (stretch).** Invalid records go to `ingest_rejects` with file
position and reason; the batch continues. Every merge decision is written to
`merge_decisions` (decision + changed field names, no values).

## Today's 20 (Stage 3)

`GET /v1/today-20` is a **separate, additive** endpoint. `GET /v1/call-list` is untouched:
same ranking, same response, not affected by the flag or the deadline. Existing clients
need no change.

| | `/v1/call-list` | `/v1/today-20` |
|---|---|---|
| Scope | one care manager (required) | one care manager, or the whole tenant |
| Size | `limit` (default 50) | at most 20 |
| Eligibility and safety exclusions | yes | same rules (shared code) |
| Deadline weight | no | flat 1.5x when the measure year ends in < 30 days |
| Scores in response | no | `score_breakdown`, `base_score`, `multiplier`, `final_score` |
| `TODAY_20_ENABLED` | ignored | `true`: deadline weight applies; `false`: endpoint still works, unweighted (1.0x) |

**Score.** The call list sorts by risk, then open-gap count, then contact age (never
contacted first, then oldest attempt). Today's 20 turns that order into a number without
changing it: `base_score = 10000 x risk_rank + 100 x open_gaps + contact_age_points (0-99)`.
A test checks that ranking by `base_score` gives exactly the call-list order.

**Deadline weight (decided by Kwame).** The end date comes from `MEASURE_YEAR_END_DATE`,
not the member export. When it is strictly fewer than 30 days after `as_of` (29 days:
1.5x, 30 or 31 days: 1.0x), `final_score = base_score x 1.5`; otherwise x 1.0. The
multiplier is flat and the same for every eligible member, so it raises the scores but
does not reorder members; Today's 20 is therefore the top 20 in call-list order. If the
business later wants the weight to reorder (for example only for some gaps), it changes
in one function (`member_multiplier`).

**Feature flag.** `TODAY_20_ENABLED` controls the deadline weight only. `false` keeps
`/v1/today-20` available and returns the top 20 by the original unweighted score
(`multiplier` 1.0, `deadline_weight_enabled: false`). `/v1/call-list` is identical with
the flag on or off (tested).

## Assumptions

- The export has no per-record timestamp, so a member record's event time is the page's
  `snapshot_date` (a record `updated_at` is used if a source provides one).
- This export is Northstar, authoritative for opt-out. Only a **newer** Northstar record can
  change `do_not_contact` (e.g. a member re-consents). Older records, same-time records,
  claims and contact outcomes never clear an opt-out. A death is never cleared.
  No state eligibility file was supplied, so eligibility is not modelled.
- Claims have no claim ID; the content hash is the idempotency key.
- A closed gap stays closed for the measure year even if a later snapshot still lists it.
- `contact_prefs.phone` must be `true` to appear on a call list.

## Data issues found

- 3 likely same-person pairs under different IDs (Guadalupe/Lupe Kowalczyk, Katherine/
  Kate Underhill, Clifford/Cliff Lomeli: same last name, birth year, sex, phone). Two pairs
  have different care managers, a double-call risk. Flagged, not merged.
- 6 more groups share last name and birth year but are clearly different people.
- 34 phone numbers are shared by 82 records (households), so phone is not an identity key.
- 21 members' last outcome is `wrong_number`; 17 opted out; 3 deceased; 22 never contacted.
- No per-record event time, source system or eligibility field in the export.
- `last_contact_outcome` values are not in the metadata; taken from the data.
- Files are UTF-8 (e.g. "Engström"); Windows defaults would garble them.
- Some first names look inconsistent with the recorded sex; treated as data, not used to match.

## Cuts

- Postgres row-level security as a second isolation layer (isolation is enforced in the
  service layer and tested).
- Endpoints to resolve duplicate reviews and to mark a phone as verified. Until then a
  flagged pair stays excluded across newer exports, and a `wrong_number` stays until a
  newer contact attempt is recorded (an export with an older contact does not clear it).
- Per-field provenance table (record-level event time + source record link + audit instead).
- Fetching from the live API with paging and `Retry-After` (files are the exact API export).
- Rate limit is in process: each instance counts separately and resets on restart, so two
  instances would allow 2× the limit. Production would use a shared limiter (e.g. Redis).
- API keys rather than user auth with roles.

## Tests

`python -m pytest -v` (58 tests, run in CI against Postgres on every push): replay safety,
event time beating file order, sticky death, exact-gap claim closing, claim before member,
dead letter, duplicates flagged not merged, tenant isolation for lookup, search, call list,
outcomes and status, opt-out/deceased/unknown suppression, duplicate-of-suppressed
exclusion, outcome idempotency and persistence across a restart, 7-day cooldown,
wrong-number verification, newer exports never clearing death/opt-out/duplicate or
wrong-number suppression contrary to the rules, same-time opt-out, concurrent ingest
rejected by the lock, invalid outcome, demo rate limit, no member data in logs, ingest
feedback, health/readiness with and without a database.

## Architecture note: scaling to 5M records per tenant

Today one request ingests a tenant in one transaction under an advisory lock. At 5M
records that becomes a pipeline:

1. A **fetcher** pages the Northstar API (5 req/s, honours `429 Retry-After`) and puts each
   page on a queue (SQS or Kafka, partitioned by tenant). Page number plus snapshot date is
   the checkpoint.
2. **Workers** validate and upsert ~1,000 rows per transaction with the same rules: raw
   record `ON CONFLICT DO NOTHING`, then update only where the incoming event time is newer.
3. **Backpressure:** bounded queue depth and per-tenant worker limits. When queue lag or
   database latency rises the fetcher pauses, so one large tenant cannot starve others.
4. Duplicate flagging and call lists become set-based jobs after each snapshot completes.

**Retries.** Delivery is at-least-once, so a page can be processed twice. That is safe:
raw records are keyed by content hash and the merge only moves forward in event time, so a
replay is a no-op. Records that keep failing go to the dead-letter table after N attempts
instead of blocking the partition.

**Lock expiry.** A worker can stall past its lease while another takes over, and the stale
worker may still write. Each lease increments an epoch on the run, and every write checks
`WHERE epoch = :mine`, so a stale worker's writes change zero rows. A crash resumes from the
last committed page.

**What the store gives up.** Postgres gives transactions and unique constraints but not
horizontal write scaling: one primary per shard. We would partition tables by `tenant_id`,
move large tenants to their own clusters, serve call lists from replicas (seconds stale),
and add row-level security.
