"""Minimal public HTML status page for the demo tenant only.

Aggregate counts and operational information only: no member data.
"""

import html

from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.core.tenants import demo_tenant_id
from app.services.members import tenant_status

router = APIRouter()

RUN_COLUMNS = [
    ("members", "inserted_new", "New inserted"),
    ("members", "updated_existing", "Existing updated"),
    ("members", "replays_skipped", "Replays skipped"),
    ("members", "older_events_ignored", "Older events ignored"),
    ("members", "rejected_invalid", "Invalid rejected"),
    ("possible_duplicates", "new_pairs_flagged_for_review", "Dup pairs flagged"),
    ("claims", "processed_new", "Claims processed"),
    ("claims", "replays_skipped", "Claim replays skipped"),
    ("claims", "gaps_closed", "Gaps closed"),
    ("claims", "rejected_invalid", "Claims rejected"),
]


def _e(value) -> str:
    return html.escape(str(value))


def _run_row(r: dict) -> str:
    s = r["summary"]
    cells = "".join(f"<td class=n>{_e(s[group][key])}</td>" for group, key, _ in RUN_COLUMNS)
    notes = "<br>".join(_e(m) for m in s["messages"]) or ("" if r["status"] != "failed" else _e(r["error"]))
    started = str(r["started_at"])[:19]
    return (
        f"<tr><td><code>{_e(r['run_id'][:8])}</code></td><td>{_e(r['status'])}</td>"
        f"<td>{_e(started)}</td>{cells}<td class=notes>{notes}</td></tr>"
    )


@router.get("/admin/status", response_class=HTMLResponse, tags=["Admin"])
async def status_page(s: AsyncSession = Depends(get_session)):
    st = await tenant_status(s, demo_tenant_id())
    heads = "".join(f"<th>{_e(label)}</th>" for _, _, label in RUN_COLUMNS)
    runs = "".join(_run_row(r) for r in st["ingest_runs"]) or (
        f"<tr><td colspan={len(RUN_COLUMNS) + 4}>No ingest runs yet. "
        "Run <code>POST /v1/admin/ingest</code>.</td></tr>"
    )
    rejects = "".join(
        f"<tr><td>{_e(r['source'])}</td><td>{_e(r['position'])}</td><td>{_e(r['reason'])}</td></tr>"
        for r in st["recent_rejects"]
    ) or "<tr><td colspan=3>No rejected records</td></tr>"
    counts = "".join(
        f"<tr><th>{_e(k.replace('_', ' '))}</th><td class=n>{_e(v)}</td></tr>"
        for k, v in st["members"].items()
    )
    return f"""<!doctype html><html><head><meta charset="utf-8">
<title>Ingest status · {_e(st['tenant_id'])}</title>
<style>body{{font-family:system-ui,sans-serif;margin:2rem;max-width:1300px;color:#222}}
table{{border-collapse:collapse;margin-bottom:1.5rem}}td,th{{border:1px solid #ccc;padding:4px 8px;text-align:left;font-size:13px;vertical-align:top}}
th{{background:#f4f4f4}}td.n{{text-align:right}}td.notes{{max-width:340px;color:#444}}.note{{background:#fff8e1;padding:8px 12px;border-left:3px solid #f0b400}}</style>
</head><body>
<h1>Ingest status</h1>
<p>Tenant <b>{_e(st['tenant_id'])}</b> (synthetic demo data). Aggregate counts and operational information only.</p>
<p class=note>Possible duplicates are <b>flagged for manual review and never merged automatically</b>.
Exact replays are records already processed in an earlier run; they are skipped and change nothing.
Everything here is scoped to this tenant only; records are never compared or merged across tenants.</p>
<h2>Current golden records</h2><table>{counts}
<tr><th>claims stored</th><td class=n>{_e(st['claims_stored'])}</td></tr>
<tr><th>contact outcomes logged</th><td class=n>{_e(st['contact_outcomes_logged'])}</td></tr>
<tr><th>possible duplicate pairs pending manual review</th><td class=n>{_e(st['possible_duplicate_pairs_pending_review'])}</td></tr></table>
<h2>Ingest runs (latest 20)</h2>
<table><tr><th>Run</th><th>Status</th><th>Started (UTC)</th>{heads}<th>Notes</th></tr>{runs}</table>
<h2>Rejected records (dead letter, latest 50)</h2>
<table><tr><th>Source</th><th>Position</th><th>Reason</th></tr>{rejects}</table>
<p>JSON for any tenant: <code>GET /v1/admin/status</code> with that tenant's <code>X-API-Key</code>.</p>
</body></html>"""
