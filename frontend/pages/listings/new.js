import Link from "next/link";
import { useState } from "react";
import AccountWorkspace from "@/components/AccountWorkspace";
import ListingFields, { listingBody, listingProblem } from "@/components/ListingFields";
import { useAuth } from "@/lib/auth";

// Manual entry (UC-2): a signed-in renter types in a listing they found elsewhere, such as on
// Zillow. Roomly stores the link as the listing's source but never opens it. Only the address is
// required; a field left empty is Unknown. An administrator checks every submission before it
// appears in search, and the backend runs the same duplicate check as for a feed.
const text = value => (value ?? "").trim() || null;

// What the saved listing's status means for the person who added it.
const OUTCOMES = {
  under_review: "An administrator checks every new listing before it appears in search. Once they approve it, it shows up in search results.",
  searchable: "It is in search now.",
  excluded: "It is saved but stays out of search: a listing needs a borough and a minimum lease of at least 30 days.",
};

function AddListing() {
  const { authenticatedRequest } = useAuth();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [added, setAdded] = useState(null);

  async function submit(event) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const problem = listingProblem(data);
    if (problem) {
      setError(problem);
      return;
    }
    setPending(true);
    setError("");
    try {
      setAdded(await authenticatedRequest("/listings", { method: "POST", body: { ...listingBody(data), original_url: text(data.get("original_url")) } }));
    } catch (err) {
      setError(err.message);
    } finally {
      setPending(false);
    }
  }

  if (added) {
    const id = added.merged_into_id || added.id;
    return <section className="card listing-added" role="status">
      <h2>{added.status === "under_review" ? "Listing submitted for review" : "Listing added"}</h2>
      <p>{OUTCOMES[added.status] || "It is saved."}</p>
      <div className="row">
        <Link href={`/listings/${id}`}><a className="button">View listing</a></Link>
        <button type="button" className="button secondary" onClick={() => setAdded(null)}>Add another</button>
      </div>
    </section>;
  }

  return <form className="card listing-form" onSubmit={submit} aria-label="Add a listing">
    <p className="muted">Found an apartment somewhere else? Add its details here. Only the address is required;
      anything you leave empty shows as Unknown.</p>
    {error && <p role="alert" className="error">{error}</p>}
    <fieldset disabled={pending}>
      <label>Link to the listing <input name="original_url" type="url" maxLength={2000}
        placeholder="https://www.zillow.com/homedetails/…" /></label>
      <p className="muted field-note">Roomly keeps the link as the listing’s source but does not read the page, so copy the details below.</p>

      <ListingFields />

      <p className="muted field-note">An administrator checks each listing before it appears in search. To be approved, it needs a borough and a minimum lease of at least 30 days.</p>
      <button className="button">{pending ? "Adding…" : "Add listing"}</button>
    </fieldset>
  </form>;
}

export default function NewListing() {
  return <AccountWorkspace title="Add a listing" back={{ href: "/", label: "Search" }}>
    {user => <AddListing key={user.id} />}
  </AccountWorkspace>;
}
