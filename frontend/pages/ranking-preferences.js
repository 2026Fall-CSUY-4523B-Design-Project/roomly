import { useState } from "react";
import AccountWorkspace from "@/components/AccountWorkspace";
import { Feedback, useGroupData } from "@/components/GroupWorkspace";
import { BOROUGHS } from "@/lib/format";
import { MAX_WEIGHT } from "@/lib/ranking";

// Stated ranking preferences (User.preferences, R-3.4). Each attribute holds one value: a weight
// (how much it matters) or, where the attribute takes one, a target. Searches use these when
// signed in, and a group's fit matrix scores every member by their own.
const path = "/me/ranking-preferences";
const load = request => request(path);

function Preferences() {
  const state = useGroupData(load);
  const [saved, setSaved] = useState(false);
  function submit(event) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const preferences = {};
    for (const attribute of state.data.attributes) {
      const target = (data.get(`target:${attribute.name}`) || "").trim();
      const weight = data.get(`weight:${attribute.name}`);
      if (target) preferences[attribute.name] = target;
      else if (weight !== "" && weight !== null) preferences[attribute.name] = Number(weight);
    }
    setSaved(false);
    state.run(async request => {
      state.update(await request(path, { method: "PUT", body: { preferences } }));
      setSaved(true);
    });
  }
  const stated = state.data?.preferences || {};
  return <><Feedback state={state} />
    {state.data && <form className="card ranking-preferences" onSubmit={submit} onChange={() => setSaved(false)}>
      <p className="muted field-note">Leave a weight empty to use the default. A target replaces the weight for that
        attribute: it scores how well a listing meets the target, and the search’s weights set how much it counts.</p>
      <fieldset disabled={state.pending}>
        <table>
          <thead><tr><th scope="col">Attribute</th><th scope="col">Weight (0–{MAX_WEIGHT})</th><th scope="col">Target</th></tr></thead>
          <tbody>{state.data.attributes.map(a => <tr key={a.name}>
            <th scope="row">{a.label}</th>
            <td><input type="number" name={`weight:${a.name}`} min="0" max={MAX_WEIGHT} step="0.5" aria-label={`${a.label} weight`}
              placeholder={String(a.default_weight)} defaultValue={typeof stated[a.name] === "number" ? stated[a.name] : ""} /></td>
            <td>{a.name === "borough" ? <select name="target:borough" aria-label="Preferred borough" defaultValue={typeof stated.borough === "string" ? stated.borough : ""}>
                <option value="">No preference</option>{BOROUGHS.map(b => <option key={b.value} value={b.value}>{b.label}</option>)}</select>
              : a.name === "move_in" ? <input type="date" name="target:move_in" aria-label="Latest move-in date"
                defaultValue={typeof stated.move_in === "string" ? stated.move_in : ""} />
              : a.target ? <input name={`target:${a.name}`} aria-label={`${a.label} target`} placeholder={a.target}
                defaultValue={typeof stated[a.name] === "string" ? stated[a.name] : ""} />
              : <span className="muted">—</span>}</td>
          </tr>)}</tbody>
        </table>
      </fieldset>
      <div className="form-actions">
        <button className="button" disabled={state.pending}>{state.pending ? "Saving…" : "Save preferences"}</button>
        <span role="status" className="muted">{saved ? "Preferences saved." : ""}</span>
      </div>
    </form>}
  </>;
}

export default function RankingPreferences() {
  return <AccountWorkspace title="Ranking preferences" back={{ href: "/", label: "Search" }}>{user => <Preferences key={user.id} />}</AccountWorkspace>;
}
