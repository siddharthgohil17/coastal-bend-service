"""Admin/status view for the synthetic demo tenant.

Aggregate counts and operational information only: no member data.
- GET /admin/status       HTML dashboard (renders the JSON below in the browser)
- GET /admin/status.json  demo-tenant aggregates, public
The "Run ingest" panel calls POST /v1/admin/ingest with a key typed into the page;
the key is held in page memory and sent only as the X-API-Key header.
"""

import json

from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.core.tenants import demo_tenant_id
from app.services.members import tenant_status

router = APIRouter()


@router.get("/admin/status.json", tags=["Admin"])
async def status_json(s: AsyncSession = Depends(get_session)):
    return await tenant_status(s, demo_tenant_id())


@router.get("/admin/status", response_class=HTMLResponse, tags=["Admin"])
async def status_page():
    return PAGE.replace("__TENANT__", json.dumps(demo_tenant_id()))


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Coastal Bend · Ingest status</title>
<style>
:root{--bg:#f7f7f5;--card:#fff;--ink:#1d1d1b;--ink2:#5b5b57;--line:#e3e2dd;--accent:#2f5d8a;
--good:#1f7a3a;--warn:#9a6200;--bad:#b3261e;--chip:#f0efe9;--wait:#a3a29c}
@media (prefers-color-scheme:dark){:root{--bg:#161615;--card:#1f1f1d;--ink:#ecebe6;--ink2:#a9a8a2;
--line:#33322f;--accent:#8fb6dd;--good:#6cc58a;--warn:#e0b25a;--bad:#f08b84;--chip:#2a2a27;--wait:#6d6c67}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.45 system-ui,-apple-system,Segoe UI,sans-serif}
main{max-width:1180px;margin:0 auto;padding:28px 20px 60px}
h1{font-size:22px;margin:0}h2{font-size:15px;margin:28px 0 10px;letter-spacing:.2px}
.sub{color:var(--ink2);margin:4px 0 0}.row{display:flex;gap:12px;flex-wrap:wrap;align-items:center}
header{display:flex;justify-content:space-between;align-items:flex-start;gap:16px;flex-wrap:wrap}
.pill{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--line);background:var(--card);border-radius:999px;padding:3px 10px;font-size:12.5px}
.ok{color:var(--good)}.warn{color:var(--warn)}.bad{color:var(--bad)}.muted{color:var(--ink2)}
.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:10px}
.tile{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.tile .v{font-size:24px;font-weight:650;font-variant-numeric:tabular-nums}.tile .k{color:var(--ink2);font-size:12.5px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px;margin-bottom:12px}
.note{border-left:3px solid var(--accent);padding:10px 14px;background:var(--card);border-radius:0 10px 10px 0;color:var(--ink2)}
.note b{color:var(--ink)}
.pipe{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px;margin-top:12px}
.step{border:1px solid var(--line);border-radius:10px;padding:10px 12px;background:var(--bg);position:relative;transition:opacity .25s}
.step.waiting{opacity:.45}.step .t{font-weight:600;font-size:13px;display:flex;justify-content:space-between;gap:6px}
.step .kind{font-size:11px;text-transform:uppercase;letter-spacing:.6px;color:var(--ink2)}
.step dl{display:grid;grid-template-columns:1fr auto;gap:2px 10px;margin:8px 0 0;font-size:12.5px}
.step dt{color:var(--ink2)}.step dd{margin:0;text-align:right;font-variant-numeric:tabular-nums}
.step .hl{font-weight:650}
.msgs{margin:10px 0 0;padding-left:18px;color:var(--ink2)}
table{border-collapse:collapse;width:100%;background:var(--card);border:1px solid var(--line);border-radius:10px;overflow:hidden}
th,td{padding:7px 10px;border-bottom:1px solid var(--line);text-align:left;font-size:13px}th{color:var(--ink2);font-weight:600}
input{font:inherit;padding:7px 10px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);min-width:240px}
button{font:inherit;padding:7px 14px;border-radius:8px;border:1px solid var(--accent);background:var(--accent);color:var(--card);cursor:pointer;font-weight:600}
button:disabled{opacity:.5;cursor:default}
code{font-size:12px;background:var(--chip);padding:1px 5px;border-radius:5px}
.runhead{display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap}
</style></head>
<body><main>
<header>
  <div><h1>Coastal Bend member service · ingest status</h1>
  <p class="sub">Tenant <b id="tenant"></b> · synthetic demo data · aggregate counts and operational information only</p></div>
  <div class="row"><span class="pill" id="health">● checking health…</span><span class="pill" id="ready">● checking database…</span></div>
</header>

<h2>Golden records now</h2>
<div class="tiles" id="tiles"></div>

<p class="note" style="margin-top:14px">
<b>Possible duplicates are flagged for manual review and never merged automatically.</b>
<b>Exact replays</b> are records already processed in an earlier run: they are skipped and change nothing.
Everything here is scoped to this tenant only; records are never compared or merged across tenants.</p>

<h2>Run an ingest</h2>
<div class="card">
  <div class="row">
    <input id="key" type="password" autocomplete="off" placeholder="Demo API key (e.g. coastal-demo-key)" aria-label="API key">
    <button id="go">Run ingest</button>
    <span class="muted" id="runstate">Ingests the bundled export files: 3 member pages, then claims, then the duplicate check. Safe to repeat.</span>
  </div>
  <div class="pipe" id="live"></div>
  <ul class="msgs" id="livemsgs"></ul>
</div>

<h2>Ingest runs (latest 20)</h2>
<div id="runs"></div>

<h2>Rejected records (dead letter, latest 50)</h2>
<div id="rejects"></div>

<p class="muted" style="margin-top:24px">JSON for any tenant: <code>GET /v1/admin/status</code> with that tenant's <code>X-API-Key</code>. API docs at <a href="/docs">/docs</a>.</p>
</main>
<script>
const TENANT = __TENANT__;
document.getElementById("tenant").textContent = TENANT;
const $ = (id) => document.getElementById(id);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const nice = (k) => k.replaceAll("_", " ");
const PLAN = [
  {step: "members_page_1.json", kind: "members"},
  {step: "members_page_2.json", kind: "members"},
  {step: "members_page_3.json", kind: "members"},
  {step: "recent_claims.json", kind: "claims"},
  {step: "possible-duplicate check", kind: "duplicates"},
];
const KIND_LABEL = {members: "member batch", claims: "claims batch", duplicates: "review flagging"};
const HIGHLIGHT = new Set(["inserted_new", "updated_existing", "replays_skipped", "processed_new", "gaps_closed", "pairs_flagged_for_review", "rejected_invalid"]);

// Fixed row order (stored JSONB does not keep key order).
const ORDER = {
  members: ["received", "inserted_new", "updated_existing", "replays_skipped", "older_events_ignored", "rejected_invalid"],
  claims: ["received", "processed_new", "replays_skipped", "gaps_closed", "rejected_invalid"],
  duplicates: ["pairs_flagged_for_review", "auto_merged"],
};

function stepCard(s, waiting) {
  const summary = s.summary || {};
  const keys = ORDER[s.kind] || Object.keys(summary);
  const rows = waiting ? '<dt>waiting…</dt><dd></dd>' : keys.filter((k) => k in summary).map((k) =>
    `<dt>${esc(nice(k))}</dt><dd class="${HIGHLIGHT.has(k) && summary[k] ? "hl" : ""}">${esc(summary[k])}</dd>`).join("");
  const time = waiting ? "" : `<span class="muted">${esc(s.duration_ms)} ms</span>`;
  return `<div class="step ${waiting ? "waiting" : ""}"><div class="kind">${esc(KIND_LABEL[s.kind] || s.kind)}</div>
    <div class="t"><span>${esc(s.step)}</span>${time}</div><dl>${rows}</dl></div>`;
}

function statusPill(status) {
  if (status === "succeeded") return '<span class="pill ok">✓ succeeded</span>';
  if (status === "failed") return '<span class="pill bad">✕ failed</span>';
  return `<span class="pill warn">… ${esc(status)}</span>`;
}

function render(st) {
  const m = st.members;
  const tiles = [
    ["golden member records", m.total], ["opted out", m.opted_out], ["deceased", m.deceased],
    ["contact preference unknown", m.contact_preference_unknown], ["wrong number · verify phone", m.wrong_number_verify_phone],
    ["duplicate pairs pending review", st.possible_duplicate_pairs_pending_review],
    ["claims stored", st.claims_stored], ["contact outcomes logged", st.contact_outcomes_logged],
  ];
  $("tiles").innerHTML = tiles.map(([k, v]) => `<div class="tile"><div class="v">${esc(v)}</div><div class="k">${esc(k)}</div></div>`).join("");

  $("runs").innerHTML = st.ingest_runs.length ? st.ingest_runs.map((r) => {
    const steps = (r.steps || []).length ? `<div class="pipe">${r.steps.map((s) => stepCard(s, false)).join("")}</div>` : "";
    const msgs = (r.summary.messages || []).map((x) => `<li>${esc(x)}</li>`).join("");
    const err = r.error ? `<li class="bad">${esc(r.error)}</li>` : "";
    return `<div class="card"><div class="runhead"><div><b>Run <code>${esc(r.run_id.slice(0, 8))}</code></b>
      <span class="muted"> · started ${esc(String(r.started_at).slice(0, 19).replace("T", " "))} UTC
      ${r.duration_ms != null ? " · " + esc(r.duration_ms) + " ms" : ""}</span></div>${statusPill(r.status)}</div>
      ${steps}<ul class="msgs">${msgs}${err}</ul></div>`;
  }).join("") : '<div class="card muted">No ingest runs yet. Use “Run ingest” above.</div>';

  $("rejects").innerHTML = st.recent_rejects.length
    ? `<table><tr><th>Source</th><th>Position</th><th>Reason</th></tr>${st.recent_rejects.map((r) =>
        `<tr><td>${esc(r.source)}</td><td><code>${esc(r.position)}</code></td><td>${esc(r.reason)}</td></tr>`).join("")}</table>`
    : '<div class="card muted">No rejected records.</div>';
}

async function load() {
  const res = await fetch("/admin/status.json");
  if (res.ok) render(await res.json());
}

async function checks() {
  const h = await fetch("/health").then((r) => r.ok).catch(() => false);
  $("health").innerHTML = h ? '<span class="ok">✓</span> service healthy' : '<span class="bad">✕</span> service down';
  const r = await fetch("/ready").then((r) => r.ok).catch(() => false);
  $("ready").innerHTML = r ? '<span class="ok">✓</span> database connected' : '<span class="bad">✕</span> database not ready';
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

$("go").addEventListener("click", async () => {
  const key = $("key").value.trim();
  if (!key) { $("runstate").textContent = "Enter the API key first."; return; }
  $("go").disabled = true;
  $("livemsgs").innerHTML = "";
  $("live").innerHTML = PLAN.map((s) => stepCard(s, true)).join("");
  $("runstate").textContent = "Running on the server…";
  try {
    const res = await fetch("/v1/admin/ingest", {method: "POST", headers: {"X-API-Key": key}});
    const body = await res.json();
    if (!res.ok) {
      $("runstate").innerHTML = `<span class="bad">✕ ${esc(res.status)}: ${esc(body.detail || "failed")}</span>`;
      $("live").innerHTML = "";
      return;
    }
    // The server processes batches in this order; reveal each batch's own counts in turn.
    const cards = $("live").children;
    for (let i = 0; i < body.steps.length; i++) {
      await sleep(350);
      cards[i].outerHTML = stepCard(body.steps[i], false);
    }
    $("livemsgs").innerHTML = (body.summary.messages || []).map((x) => `<li>${esc(x)}</li>`).join("")
      || "<li>No changes.</li>";
    $("runstate").innerHTML = `<span class="ok">✓ Run ${esc(body.run_id.slice(0, 8))} succeeded</span>`;
    await load();
  } catch (e) {
    $("runstate").innerHTML = '<span class="bad">✕ request failed</span>';
  } finally {
    $("go").disabled = false;
  }
});

load(); checks(); setInterval(load, 30000);
</script>
</body></html>
"""
