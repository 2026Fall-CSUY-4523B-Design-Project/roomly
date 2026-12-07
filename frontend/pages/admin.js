import Link from "next/link";
import { useCallback, useState } from "react";
import AccountWorkspace from "@/components/AccountWorkspace";
import { Feedback, useGroupData } from "@/components/GroupWorkspace";
import ListingFields, { listingBody, listingProblem } from "@/components/ListingFields";
import { useAuth } from "@/lib/auth";
import { boroughLabel, formatAmenity, formatArea, formatBathrooms, formatBedrooms, formatListingValue, formatRent } from "@/lib/format";

// AdminConsole (SSDS §16.6.2, UC-2): listings, listing sources, the duplicate review queue and
// data reports. A listing a user adds waits for an administrator to approve it before it appears
// in search. The actions offered follow the state diagrams (Figures 11-29 and 11-33): a queued pair
// can be merged or kept separate, a merged pair can be split, and an open report can be resolved
// or dismissed, after its listing is corrected here if the report was right.

const TABS = [["listings", "Listings"], ["sources", "Sources"], ["duplicates", "Duplicate review"], ["reports", "Data reports"]];
const when = value => value ? new Date(value).toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" }) : "Never";

// Feed adapters the backend knows (service/sources.py).
const ADAPTERS = {
  samplefeed: { label: "SampleFeed simulator", synthetic: true, config: { adapter: "samplefeed", market: true, period_hours: 24, interval_minutes: 60 } },
};
const RUN_COUNTS = [["created", "new"], ["updated", "updated"], ["held", "held for review"], ["merged", "merged"],
  ["excluded", "out of scope"], ["removed", "removed"], ["restored", "restored"], ["failed", "failed"]];

function runSummary(run) {
  if (run.error) return `${run.source_name}: ${run.error}`;
  const parts = RUN_COUNTS.filter(([key]) => run[key]).map(([key, label]) => `${run[key]} ${label}`);
  const capped = run.complete === false ? " The fetch was cut short, so nothing missing from it was removed." : "";
  return `${run.source_name}: ${run.fetched} fetched${parts.length ? `, ${parts.join(", ")}` : ", nothing changed"}.${capped}`;
}

const LISTING_FILTERS = [["pending", "Awaiting approval"], ["searchable", "In search"], ["excluded", "Out of scope"],
  ["removed", "Removed"], ["all", "All"]];
const STATUS_LABELS = { under_review: "Awaiting approval", searchable: "In search", excluded: "Out of scope",
  removed: "Removed", merged: "Merged" };

// The editor sends the listing's whole value set: fields the form does not show are passed through.
function editBody(data, card) {
  return { ...listingBody(data), net_effective_rent_cents: card.net_effective_rent_cents,
    lease_term_months: card.lease_term_months };
}

function ListingEditor({ card, onSaved, onCancel }) {
  const { authenticatedRequest } = useAuth();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  async function save(event) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const problem = listingProblem(data);
    if (problem) { setError(problem); return; }
    setPending(true);
    setError("");
    try {
      onSaved(await authenticatedRequest(`/admin/listings/${card.id}`, { method: "PUT", body: editBody(data, card) }));
    } catch (err) {
      setError(err.message);
    } finally {
      setPending(false);
    }
  }
  return <form className="listing-form admin-listing-editor" onSubmit={save} aria-label={`Edit ${card.address_line || "listing"}`}>
    {error && <p role="alert" className="error">{error}</p>}
    <fieldset disabled={pending}>
      <ListingFields values={card} />
      <p className="muted field-note">A field left empty is Unknown. A new rent is recorded in the price history and
        sent as a price change to people watching a listing in search.</p>
      <div className="form-actions">
        <button className="button">{pending ? "Saving…" : "Save changes"}</button>
        <button type="button" className="button secondary" onClick={onCancel}>Cancel</button>
      </div>
    </fieldset>
  </form>;
}

function ListingItem({ item, busy, editing, onEdit, onAct, onSaved }) {
  const card = item.listing;
  const awaiting = card.status === "under_review";
  const blocked = item.queued_duplicates > 0;
  const problems = card.status === "removed" ? [] : item.scope_problems;
  const name = card.title || card.address_line || "Untitled listing";
  const confirmAct = (action, question) => { if (window.confirm(question)) onAct(item, action); };
  const origin = item.submitted_by.length ? `Added by ${item.submitted_by.join(", ")}`
    : `From ${[...new Set(card.sources.map(source => source.source_name))].join(", ") || "no source"}`;
  const link = card.sources.find(source => source.original_url)?.original_url;
  return <li className="admin-pair admin-listing">
    <h3><Link href={`/listings/${card.id}`}><a>{name}</a></Link>
      <span className={"badge status-" + card.status}>{STATUS_LABELS[card.status] || formatAmenity(card.status)}</span>
      {card.is_synthetic && <span className="badge">Synthetic</span>}</h3>
    <p className="muted">{[card.address_line, card.unit && `Unit ${card.unit}`,
      card.borough ? boroughLabel(card.borough) : "Borough unknown", card.postal_code].filter(Boolean).join(", ")}</p>
    <p>{formatRent(card.advertised_rent_cents)} · {formatBedrooms(card.bedrooms)} · {formatBathrooms(card.bathrooms)}
      {" · "}{formatArea(card.area_sqft)} · Minimum lease {card.min_lease_days ? `${card.min_lease_days} days` : "Unknown"}</p>
    <p className="muted">{origin} · {when(card.created_at)}
      {link && <> · <a href={link} target="_blank" rel="noreferrer">Original link</a></>}</p>
    {blocked && <p className="listing-notice">It may be a listing Roomly already has: merge it or keep it separate in Duplicate review first.</p>}
    {problems.length > 0 && <ul className="listing-notice admin-problems">
      {problems.map(problem => <li key={problem}>{problem}</li>)}</ul>}
    {editing
      ? <ListingEditor card={card} onSaved={onSaved} onCancel={() => onEdit(null)} />
      : <div className="form-actions">
        {awaiting && <button type="button" className="button" disabled={busy || blocked || problems.length > 0}
          title={problems.length ? "Edit the listing to fix the problems above first." : undefined}
          onClick={() => onAct(item, "approve")}>Approve</button>}
        <button type="button" className="button secondary" disabled={busy} onClick={() => onEdit(card.id)}>Edit</button>
        {awaiting && <button type="button" className="button secondary danger" disabled={busy || blocked}
          onClick={() => confirmAct("remove", `Reject “${name}”? It will not appear in search.`)}>Reject</button>}
        {["searchable", "excluded"].includes(card.status) && <button type="button" className="button secondary danger" disabled={busy}
          onClick={() => confirmAct("remove", `Remove “${name}” from search? People watching it are told it is no longer listed.`)}>Remove</button>}
        {card.status === "removed" && <button type="button" className="button secondary" disabled={busy}
          onClick={() => onAct(item, "restore")}>Restore</button>}
      </div>}
  </li>;
}

const DONE = { approve: "is approved and in search now.", remove: "is out of search.", restore: "is restored." };

function Listings({ focus, onFocusDone }) {
  const [status, setStatus] = useState(focus ? "all" : "pending");
  const [query, setQuery] = useState("");
  const [applied, setApplied] = useState("");
  const [editing, setEditing] = useState(null);
  const [notice, setNotice] = useState("");
  const load = useCallback(request => request(`/admin/listings?status=${status}&limit=50`
    + (applied ? `&q=${encodeURIComponent(applied)}` : "")), [status, applied]);
  const state = useGroupData(load);
  const loadFocus = useCallback(request => focus ? request(`/listings/${focus}`) : Promise.resolve(null), [focus]);
  const focused = useGroupData(loadFocus);
  const act = (item, action) => state.run(async request => {
    setNotice("");
    await request(`/admin/listings/${item.listing.id}/${action}`, { method: "POST" });
    setNotice(`“${item.listing.title || item.listing.address_line}” ${DONE[action]}`);
    state.refresh();
  });
  const saved = item => {
    setEditing(null);
    setNotice(`Saved “${item.listing.title || item.listing.address_line}”.`);
    if (focus) onFocusDone();
    state.refresh();
  };
  const items = state.data?.items || [];
  return <section className="card admin-panel" aria-labelledby="listings-heading">
    <div className="admin-panel-head">
      <h2 id="listings-heading">Listings</h2>
      <form className="admin-listing-filters" onSubmit={event => { event.preventDefault(); setApplied(query.trim()); }}>
        <label>Show <select value={status} onChange={event => setStatus(event.target.value)}>
          {LISTING_FILTERS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select></label>
        <label>Find <input type="search" value={query} onChange={event => setQuery(event.target.value)} placeholder="Address or title" /></label>
        <button className="button secondary">Search</button>
      </form>
    </div>
    <p className="muted field-note">Listings that users add wait here until you approve them. Check that each one is a real
      apartment and fix anything wrong, then approve it to put it in search, or reject it.</p>
    <Feedback state={state} />
    {notice && <p role="status">{notice}</p>}
    {focus && focused.data && <div className="admin-pair admin-focus">
      <h3>Correct “{focused.data.title || focused.data.address_line}”</h3>
      <ListingEditor card={focused.data} onSaved={saved} onCancel={onFocusDone} />
    </div>}
    {state.data && (items.length ? <ul className="admin-pairs">{items.map(item => <ListingItem key={item.listing.id} item={item}
      busy={state.pending} editing={editing === item.listing.id} onEdit={setEditing} onAct={act} onSaved={saved} />)}</ul>
      : <p className="muted">{status === "pending" && !applied ? "No listings are waiting for approval." : "No listings here."}</p>)}
    {state.data && state.data.total > items.length && <p className="muted">Showing {items.length} of {state.data.total}.</p>}
  </section>;
}

function Sources() {
  const load = useCallback(request => request("/admin/sources"), []);
  const state = useGroupData(load);
  const [adding, setAdding] = useState(false);
  const [kind, setKind] = useState("feed");
  const [adapter, setAdapter] = useState("samplefeed");
  const [results, setResults] = useState([]);

  function add(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const feed = data.get("kind") === "feed";
    state.run(async request => {
      await request("/admin/sources", { method: "POST", body: {
        name: data.get("name").trim(), kind: data.get("kind"),
        enabled: data.has("enabled"), is_synthetic: data.has("synthetic"),
        config: feed ? ADAPTERS[data.get("adapter")].config : {},
      } });
      form.reset();
      setKind("feed");
      setAdapter("samplefeed");
      setAdding(false);
      state.refresh();
    });
  }
  const ingest = source => state.run(async request => {
    setResults([]);
    const query = source ? `?source_id=${encodeURIComponent(source.id)}` : "";
    setResults(await request(`/admin/ingest${query}`, { method: "POST" }));
    state.refresh();
  });
  const feeds = (state.data || []).filter(source => source.kind === "feed" && source.enabled);
  const toggle = source => state.run(async request => {
    await request(`/admin/sources/${source.id}`, { method: "PATCH", body: { enabled: !source.enabled } });
    state.refresh();
  });

  return <section className="card admin-panel" aria-labelledby="sources-heading">
    <div className="admin-panel-head">
      <h2 id="sources-heading">Listing sources</h2>
      <div className="admin-actions">
        <button type="button" className="button secondary" disabled={state.pending || !feeds.length} onClick={() => ingest(null)}>
          {state.pending ? "Working…" : "Run all feeds"}</button>
        <button type="button" className="button secondary" onClick={() => setAdding(v => !v)}>{adding ? "Cancel" : "Add source"}</button>
      </div>
    </div>
    <Feedback state={state} />
    {results.length > 0 && <ul role="status" className="admin-run-results">
      {results.map(run => <li key={run.source_id} className={run.error ? "group-alert" : undefined}>{runSummary(run)}</li>)}
    </ul>}
    {adding && <form className="admin-form" onSubmit={add}>
      <fieldset disabled={state.pending}>
        <label>Name <input name="name" required maxLength={80} /></label>
        <label>Kind <select name="kind" value={kind} onChange={event => setKind(event.target.value)}>
          <option value="feed">Feed</option><option value="url">URL</option><option value="manual">Manual</option>
        </select></label>
        {kind === "feed" && <label>Adapter <select name="adapter" value={adapter} onChange={event => setAdapter(event.target.value)}>
          {Object.entries(ADAPTERS).map(([key, { label }]) => <option key={key} value={key}>{label}</option>)}
        </select></label>}
        <label><input type="checkbox" name="enabled" defaultChecked /> Enabled</label>
        <label><input key={adapter} type="checkbox" name="synthetic" defaultChecked={kind !== "feed" || ADAPTERS[adapter].synthetic} /> Synthetic data</label>
        <button className="button">Save source</button>
      </fieldset>
    </form>}
    {state.data && (state.data.length ? <table className="admin-table">
      <thead><tr><th>Name</th><th>Kind</th><th>Status</th><th>Last run</th><th>Last error</th><th /></tr></thead>
      <tbody>{state.data.map(source => <tr key={source.id}>
        <td>{source.name}{source.is_synthetic && <span className="badge">Synthetic</span>}</td>
        <td>{formatAmenity(source.kind)}</td>
        <td>{source.enabled ? "Enabled" : "Disabled"}</td>
        <td>{when(source.last_run_at)}</td>
        <td>{source.last_error || "—"}</td>
        <td className="admin-row-actions">
          {source.kind === "feed" && source.enabled && <button type="button" className="button secondary" disabled={state.pending} onClick={() => ingest(source)}>Run now</button>}
          <button type="button" className="button secondary" disabled={state.pending} onClick={() => toggle(source)}>
            {source.enabled ? "Disable" : "Enable"}</button></td>
      </tr>)}</tbody>
    </table> : <p className="muted">No sources yet.</p>)}
  </section>;
}

function Side({ label, side }) {
  const listing = side.listing;
  return <div className="admin-side">
    <h4>{label}</h4>
    {listing ? <>
      <p><Link href={`/listings/${listing.id}`}><a>{listing.title || listing.address_line || "Untitled listing"}</a></Link></p>
      <p className="muted">{[listing.address_line, listing.unit && `Unit ${listing.unit}`].filter(Boolean).join(", ") || "Address unknown"}</p>
      <dl>
        <dt>Rent</dt><dd>{formatListingValue("advertised_rent_cents", listing.advertised_rent_cents)}</dd>
        <dt>Bedrooms</dt><dd>{formatListingValue("bedrooms", listing.bedrooms)}</dd>
        <dt>Bathrooms</dt><dd>{formatListingValue("bathrooms", listing.bathrooms)}</dd>
        <dt>Area</dt><dd>{listing.area_sqft != null ? `${listing.area_sqft} sq ft` : "Unknown"}</dd>
        <dt>Listing status</dt><dd>{formatAmenity(side.listing_status || "unknown")}</dd>
      </dl>
    </> : <p className="muted">This record has no listing yet.</p>}
    <p className="muted">Collected {when(side.collected_at)}{side.original_url && <> · <a href={side.original_url} target="_blank" rel="noreferrer">Original link</a></>}</p>
  </div>;
}

function Duplicates() {
  const [status, setStatus] = useState("queued");
  const load = useCallback(request => request(`/admin/duplicates?status=${status}&limit=50`), [status]);
  const state = useGroupData(load);
  const act = (pair, action) => state.run(async request => {
    await request(`/admin/duplicates/${pair.id}/${action}`, { method: "POST" });
    state.refresh();
  });
  return <section className="card admin-panel" aria-labelledby="duplicates-heading">
    <div className="admin-panel-head">
      <h2 id="duplicates-heading">Duplicate review</h2>
      <label>Show <select value={status} onChange={event => setStatus(event.target.value)}>
        <option value="queued">Waiting for review</option><option value="merged">Merged</option><option value="separate">Kept separate</option>
      </select></label>
    </div>
    <Feedback state={state} />
    {state.data && (state.data.items.length ? <ul className="admin-pairs">{state.data.items.map(pair => <li key={pair.id} className="admin-pair">
      <p className="muted">Confidence {Math.round(pair.confidence * 100)}% · found {when(pair.created_at)}
        {pair.reviewed_at && <> · reviewed {when(pair.reviewed_at)}</>}</p>
      <div className="admin-sides"><Side label="Record already listed" side={pair.a} /><Side label="New record" side={pair.b} /></div>
      <div className="form-actions">
        {pair.status === "queued" && <>
          <button type="button" className="button" disabled={state.pending} onClick={() => act(pair, "merge")}>Merge into one listing</button>
          <button type="button" className="button secondary" disabled={state.pending} onClick={() => act(pair, "keep-separate")}>Keep separate</button>
        </>}
        {pair.status === "merged" && <button type="button" className="button secondary" disabled={state.pending} onClick={() => act(pair, "split")}>Split merged listing</button>}
      </div>
    </li>)}</ul> : <p className="muted">{status === "queued" ? "No pairs are waiting for review." : "Nothing here yet."}</p>)}
    {state.data && state.data.total > state.data.items.length && <p className="muted">Showing {state.data.items.length} of {state.data.total}.</p>}
  </section>;
}

function Reports({ onFix }) {
  const [status, setStatus] = useState("open");
  const load = useCallback(request => request(`/admin/reports?status=${status}&limit=50`), [status]);
  const state = useGroupData(load);
  const resolve = (report, outcome) => state.run(async request => {
    await request(`/admin/reports/${report.id}/resolve`, { method: "POST", body: { status: outcome } });
    state.refresh();
  });
  return <section className="card admin-panel" aria-labelledby="reports-heading">
    <div className="admin-panel-head">
      <h2 id="reports-heading">Data reports</h2>
      <label>Show <select value={status} onChange={event => setStatus(event.target.value)}>
        <option value="open">Open</option><option value="resolved">Resolved</option><option value="dismissed">Dismissed</option>
      </select></label>
    </div>
    <Feedback state={state} />
    {state.data && (state.data.items.length ? <table className="admin-table">
      <thead><tr><th>Listing</th><th>Reason</th><th>Details</th><th>Reported</th><th /></tr></thead>
      <tbody>{state.data.items.map(report => <tr key={report.id}>
        <td><Link href={`/listings/${report.listing_id}`}><a>Open listing</a></Link></td>
        <td>{formatAmenity(report.reason)}</td>
        <td>{report.details || "—"}</td>
        <td>{when(report.created_at)}{report.resolved_at && <><br /><span className="muted">Closed {when(report.resolved_at)}</span></>}</td>
        <td>{report.status === "open" && <div className="form-actions">
          <button type="button" className="button secondary" disabled={state.pending} onClick={() => onFix(report.listing_id)}>Correct listing</button>
          <button type="button" className="button" disabled={state.pending} onClick={() => resolve(report, "resolved")}>Resolve</button>
          <button type="button" className="button secondary" disabled={state.pending} onClick={() => resolve(report, "dismissed")}>Dismiss</button>
        </div>}</td>
      </tr>)}</tbody>
    </table> : <p className="muted">{status === "open" ? "No open reports." : "Nothing here yet."}</p>)}
  </section>;
}

function Console() {
  const [tab, setTab] = useState("listings");
  const [focus, setFocus] = useState(null);   // a listing a report sent the administrator to correct
  return <>
    <div className="admin-tabs" role="tablist" aria-label="Administration">
      {TABS.map(([value, label]) => <button key={value} type="button" role="tab" aria-selected={tab === value}
        className={"button" + (tab === value ? "" : " secondary")} onClick={() => { setFocus(null); setTab(value); }}>{label}</button>)}
    </div>
    {tab === "listings" && <Listings key={focus || "list"} focus={focus} onFocusDone={() => setFocus(null)} />}
    {tab === "sources" && <Sources />}
    {tab === "duplicates" && <Duplicates />}
    {tab === "reports" && <Reports onFix={id => { setFocus(id); setTab("listings"); }} />}
  </>;
}

export default function Admin() {
  return <AccountWorkspace title="Administration" wide>{user => user.role === "admin"
    ? <Console key={user.id} />
    : <section className="card account-signed-out"><p>Administrators only.</p></section>}</AccountWorkspace>;
}
