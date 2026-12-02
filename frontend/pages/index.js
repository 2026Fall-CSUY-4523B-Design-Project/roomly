import Head from "next/head";
import { useEffect, useRef, useState } from "react";

import FilterPanel from "@/components/FilterPanel";
import FitMatrix from "@/components/FitMatrix";
import Link from "next/link";
import RankingBreakdown from "@/components/RankingBreakdown";
import RankingWeights from "@/components/RankingWeights";
import SavedSearches from "@/components/SavedSearches";
import { useAuth } from "@/lib/auth";
import Header from "@/components/Header";
import ListingCard from "@/components/ListingCard";
import { searchListings, searchQuery } from "@/lib/api";
import { baseWeights } from "@/lib/ranking";

const SORTS = [
  { value: "rank", label: "Best match" },
  { value: "newest", label: "Newest" },
  { value: "rent_asc", label: "Rent: low to high" },
  { value: "rent_desc", label: "Rent: high to low" },
];

// Dashboard: search filters and ranking weights on the left, ranked listings on the right (UC-3,
// R-3.1 to R-3.4). Guests allowed; signed-in searches use the person's stated preferences, and
// choosing a group shows how well each listing fits each member instead of one score.
export default function Dashboard() {
  const { user, loading } = useAuth();
  // Remount on sign-in/out so one user's applied filters and saved search never leak to the next.
  // Wait for the session to resolve first so signed-in users don't fetch twice on load.
  return <Search key={loading ? "pending" : user?.id || "guest"} user={user} />;
}

const PAGE_SIZE = 20;
function Search({ user }) {
  const { authenticatedRequest, loading } = useAuth();
  const [filters, setFilters] = useState({});
  const [weights, setWeights] = useState({});   // this search's weights; {} = stated preferences / defaults
  const [preferences, setPreferences] = useState({});
  const [groups, setGroups] = useState([]);
  const [groupId, setGroupId] = useState("");
  const [saved, setSaved] = useState(null);
  const [offset, setOffset] = useState(0);
  const [revision, setRevision] = useState(0);
  const [retry, setRetry] = useState(0);
  const resultsTop = useRef(null);
  function apply(criteria, item = null) {
    setFilters(criteria);
    setSaved(item);
    setWeights(item?.weights || {});
    setOffset(0);
    setRevision(value => value + 1);
    setNotice("");
  }
  function applyWeights(next) {
    // A saved search re-runs with its own weights, so new weights turn it into a regular search.
    setSaved(null);
    setWeights(next);
    setOffset(0);
    setRevision(value => value + 1);
  }
  const [sort, setSort] = useState("rank");

  useEffect(() => {
    if (!user || user.role === "admin") return undefined;
    let active = true;
    authenticatedRequest("/me/ranking-preferences").then(data => { if (active) setPreferences(data.preferences); }).catch(() => {});
    authenticatedRequest("/groups").then(list => { if (active) setGroups(list); }).catch(() => {});
    return () => { active = false; };
  }, [user, authenticatedRequest]);
  const [page, setPage] = useState(null);
  const [status, setStatus] = useState("loading"); // loading | ready | error
  const [notice, setNotice] = useState("");

  function goToPage(next) {
    setOffset(next);
    resultsTop.current?.scrollIntoView({ block: "start", behavior: "smooth" });
  }

  useEffect(() => {
    if (loading) return undefined;
    let cancelled = false;
    setStatus("loading");
    const { boroughs, amenities, ...other } = filters;
    const query = [{ ...other, borough: boroughs, amenity: amenities }, { sort, limit: PAGE_SIZE, offset, weights, groupId }];
    const resultPage = saved && !groupId
      ? authenticatedRequest(`/saved-searches/${saved.id}/results?sort=${sort}&limit=${PAGE_SIZE}&offset=${offset}`)
      : user ? authenticatedRequest(`/search?${searchQuery(...query)}`)   // ranked by the caller's preferences
      : searchListings(...query);
    resultPage
      .then((result) => {
        if (cancelled) return;
        if (offset && offset >= result.total) {
          setOffset(Math.max(0, Math.floor((result.total - 1) / PAGE_SIZE) * PAGE_SIZE));
          return;
        }
        setPage(result);
        setStatus("ready");
      })
      .catch((error) => {
        if (cancelled) return;
        // The saved search was deleted elsewhere: fall back to its criteria as an ordinary search.
        if (saved && error.status === 404) {
          setNotice(`“${saved.name}” no longer exists, so its filters are shown as a regular search.`);
          setSaved(null);
          return;
        }
        setStatus("error");
      });
    return () => {
      cancelled = true;
    };
  }, [filters, weights, groupId, sort, offset, saved, user, authenticatedRequest, revision, retry, loading]);
  const base = baseWeights(preferences);

  return (
    <>
      <Head>
        <title>Roomly · Find a place together</title>
      </Head>
      <Header />

      <main className="dashboard">
        <aside>
          <h2>Filters</h2>
          <FilterPanel key={revision} initial={filters} onApply={apply} onReset={() => apply({})} signedIn={!!user} />
          {user && <p className="muted"><Link href="/commute-destinations"><a>Commute destinations</a></Link> set the travel times shown on each listing.</p>}
          <h2>Ranking</h2>
          {groupId ? <p className="muted field-note">With a group selected, each member is ranked by their own stated preferences.</p>
            : <RankingWeights key={`weights-${revision}-${JSON.stringify(preferences)}`} base={base} weights={weights}
              signedIn={Boolean(user)} onApply={applyWeights} onReset={() => applyWeights({})} />}
          {user && user.role !== "admin" && <p className="muted field-note">
            <Link href="/ranking-preferences"><a>Edit my ranking preferences</a></Link></p>}
          {user ? <SavedSearches criteria={filters} weights={weights} activeId={saved?.id} onOpen={item => apply(item.criteria, item)}
            onDelete={id => { if (saved?.id === id) setSaved(null); }} /> :
            !loading && <p className="save-prompt"><Link href="/sign-in"><a>Sign in</a></Link> to save searches and get alerts for new matches.</p>}
        </aside>

        <section aria-labelledby="results-heading" ref={resultsTop} className="results">
          {notice && <p role="status" className="muted">{notice}</p>}
          {status === "ready" && page.notes?.map(note => <p key={note} role="status" className="muted">{note}</p>)}
          {saved && <p>Saved search · <strong>{saved.name}</strong></p>}
          <div className="results-bar">
            <h2 id="results-heading">
              {status === "ready" ? `${page.total} listing${page.total === 1 ? "" : "s"}` : "Listings"}
            </h2>
            {groups.length > 0 && <label>
              Rank for{" "}
              <select value={groupId} onChange={(e) => { setGroupId(e.target.value); setOffset(0); }}>
                <option value="">Just me</option>
                {groups.map(g => <option key={g.id} value={g.id}>{g.name} (each member)</option>)}
              </select>
            </label>}
            <label>
              Sort{" "}
              <select value={sort} onChange={(e) => { setSort(e.target.value); setOffset(0); }}>
                {SORTS.map((s) => (
                  <option key={s.value} value={s.value}>
                    {s.label}
                  </option>
                ))}
              </select>
            </label>
          </div>

          {status === "loading" && <p role="status" className="muted">Loading listings…</p>}
          {status === "error" && <p role="alert" className="error">Could not load listings. <button className="link-button" onClick={() => setRetry(value => value + 1)}>Try again</button></p>}
          {status === "ready" && page.items.length === 0 && <p className="muted">No listings match these filters.</p>}
          {status === "ready" && groupId && page.items.length > 0 && <FitMatrix items={page.items} />}
          {status === "ready" && (
            <div className="grid">
              {page.items.map((listing) => (
                <ListingCard key={listing.id} listing={listing}>
                  {listing.ranking && <RankingBreakdown ranking={listing.ranking} />}
                  {listing.fit && listing.fit.map(f => <RankingBreakdown key={f.user_id} ranking={f.ranking} summary={f.display_name || "Member"} />)}
                </ListingCard>
              ))}
            </div>
          )}
          {status === "ready" && page.offset === offset && page.total > PAGE_SIZE && <nav className="search-pager" aria-label="Search pages">
            <button className="button secondary" disabled={!offset} onClick={() => goToPage(offset - PAGE_SIZE)}>Previous</button>
            <span>Page {Math.floor(offset / PAGE_SIZE) + 1} of {Math.ceil(page.total / PAGE_SIZE)}</span>
            <button className="button secondary" disabled={offset + PAGE_SIZE >= page.total} onClick={() => goToPage(offset + PAGE_SIZE)}>Next</button>
          </nav>}
        </section>
      </main>
    </>
  );
}
