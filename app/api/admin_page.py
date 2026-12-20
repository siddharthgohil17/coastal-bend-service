"""Minimal public HTML status page for the demo tenant only (aggregates, no PHI)."""

import html
import json

from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.core.tenants import demo_tenant_id
from app.services.members import tenant_status

router = APIRouter()


def _e(value) -> str:
    return html.escape(str(value))


@router.get("/admin/status", response_class=HTMLResponse, tags=["Admin"])
async def status_page(s: AsyncSession = Depends(get_session)):
    st = await tenant_status(s, demo_tenant_id())
    runs = "".join(
        f"<tr><td>{_e(r['run_id'][:8])}</td><td>{_e(r['status'])}</td><td>{_e(r['started_at'])}</td>"
        f"<td>{_e(r['finished_at'])}</td><td><code>{_e(json.dumps(r['counts']))}</code></td>"
        f"<td>{_e(r['error'] or '')}</td></tr>"
        for r in st["ingest_runs"]
    ) or "<tr><td colspan=6>No ingest runs yet</td></tr>"
    rejects = "".join(
        f"<tr><td>{_e(r['source'])}</td><td>{_e(r['position'])}</td><td>{_e(r['reason'])}</td></tr>"
        for r in st["recent_rejects"]
    ) or "<tr><td colspan=3>No rejected records</td></tr>"
    counts = "".join(
        f"<tr><th>{_e(k.replace('_', ' '))}</th><td>{_e(v)}</td></tr>" for k, v in st["members"].items()
    )
    return f"""<!doctype html><html><head><meta charset="utf-8">
<title>Ingest status · {_e(st['tenant_id'])}</title>
<style>body{{font-family:system-ui,sans-serif;margin:2rem;max-width:1100px}}
table{{border-collapse:collapse;margin-bottom:1.5rem}}td,th{{border:1px solid #ccc;padding:4px 8px;text-align:left;font-size:14px}}
code{{font-size:12px}}</style></head><body>
<h1>Ingest status</h1><p>Tenant <b>{_e(st['tenant_id'])}</b> (synthetic demo data). Aggregates only.</p>
<h2>Members</h2><table>{counts}
<tr><th>claims stored</th><td>{_e(st['claims_stored'])}</td></tr>
<tr><th>contact outcomes logged</th><td>{_e(st['contact_outcomes_logged'])}</td></tr>
<tr><th>possible duplicate pairs pending review</th><td>{_e(st['possible_duplicate_pairs_pending_review'])}</td></tr></table>
<h2>Ingest runs (latest 20)</h2><table><tr><th>run</th><th>status</th><th>started</th><th>finished</th><th>counts</th><th>error</th></tr>{runs}</table>
<h2>Rejected records (dead letter, latest 50)</h2><table><tr><th>source</th><th>position</th><th>reason</th></tr>{rejects}</table>
<p>JSON for any tenant: <code>GET /v1/admin/status</code> with that tenant's <code>X-API-Key</code>.</p>
</body></html>"""
