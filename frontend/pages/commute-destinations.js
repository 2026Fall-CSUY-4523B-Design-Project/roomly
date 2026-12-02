import { useCallback } from "react";
import AccountWorkspace from "@/components/AccountWorkspace";
import { Feedback, useGroupData } from "@/components/GroupWorkspace";

// CommuteDestination (SSDS §16.6.3): up to three named places with a travel mode (R-3.5).
// Address lookup (geocoding) is not built yet, so travel times need the place's coordinates.
const MODES = [["transit", "Transit"], ["walk", "Walk"], ["bike", "Bike"], ["drive", "Drive"]];
const MAX = 3;
const load = request => request("/me/commute-destinations");
const coordinate = value => value === "" ? null : Number(value);

function Destinations() {
  const state = useGroupData(load);
  const destinations = state.data || [];

  function add(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    state.run(async request => {
      await request("/me/commute-destinations", { method: "POST", body: {
        label: data.get("label").trim(), address: data.get("address").trim() || null, mode: data.get("mode"),
        latitude: coordinate(data.get("latitude")), longitude: coordinate(data.get("longitude")),
      } });
      form.reset();
      state.refresh();
    });
  }
  const remove = destination => state.run(async request => {
    await request(`/me/commute-destinations/${destination.id}`, { method: "DELETE" });
    state.refresh();
  });

  return <>
    <Feedback state={state} />
    {state.data && <section className="card commute-list" aria-labelledby="commute-heading">
      <h2 id="commute-heading">Your destinations</h2>
      {destinations.length ? <ul>{destinations.map(destination => <li key={destination.id}>
        <div>
          <strong>{destination.label}</strong> · {MODES.find(([value]) => value === destination.mode)?.[1] || destination.mode}
          <p className="muted">{destination.address || "No address"}
            {destination.latitude == null ? " · no location, so travel times show as Unknown" : ""}</p>
        </div>
        <button type="button" className="button secondary" disabled={state.pending} onClick={() => remove(destination)}>Remove</button>
      </li>)}</ul> : <p className="muted">No destinations yet. Add the places you travel to, such as work or school.</p>}
    </section>}
    {state.data && destinations.length < MAX && <form className="card commute-form" onSubmit={add} aria-label="Add a commute destination">
      <h2>Add a destination</h2>
      <fieldset disabled={state.pending}>
        <label>Name <input name="label" required maxLength={60} placeholder="Work" /></label>
        <label>Address <input name="address" maxLength={200} placeholder="6 MetroTech Center, Brooklyn" /></label>
        <div className="row">
          <label>Latitude <input name="latitude" type="number" step="any" min="-90" max="90" placeholder="40.6943" /></label>
          <label>Longitude <input name="longitude" type="number" step="any" min="-180" max="180" placeholder="-73.9865" /></label>
        </div>
        <label>Travel mode <select name="mode" defaultValue="transit">
          {MODES.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select></label>
        <p className="muted field-note">Travel times need the latitude and longitude until address lookup is available.</p>
        <button className="button">Add destination</button>
      </fieldset>
    </form>}
    {state.data && destinations.length >= MAX && <p className="muted">You have the maximum of {MAX} destinations.</p>}
  </>;
}

export default function CommuteDestinations() {
  return <AccountWorkspace title="Commute destinations" back={{ href: "/", label: "Search" }}>
    {user => <Destinations key={user.id} />}
  </AccountWorkspace>;
}
