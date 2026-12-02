import { useState } from "react";
import { MAX_WEIGHT, RANKING_ATTRIBUTES } from "@/lib/ranking";

// "Set how much each factor matters" (UC-3 basic flow 1). `base` is what the search uses with no
// weights of its own (defaults, then the user's stated preferences); `weights` are this search's.
export default function RankingWeights({ base, weights, onApply, onReset, signedIn }) {
  const [draft, setDraft] = useState(() => ({ ...base, ...weights }));
  const custom = Object.keys(weights).length > 0;
  function submit(event) {
    event.preventDefault();
    onApply(Object.fromEntries(RANKING_ATTRIBUTES.map(({ name }) => [name, Number(draft[name] || 0)])));
  }
  return <form className="filters ranking-weights" onSubmit={submit} aria-label="Ranking weights">
    <fieldset><legend>How much each factor matters</legend>
      {RANKING_ATTRIBUTES.map(({ name, label }) => <label key={name} className="weight-row">
        <span>{label}</span>
        <input type="range" min="0" max={MAX_WEIGHT} step="1" value={draft[name] ?? 0}
          onChange={event => setDraft({ ...draft, [name]: Number(event.target.value) })} />
        <output>{draft[name] ?? 0}</output>
      </label>)}
      <p className="muted field-note">0 leaves a factor out. A factor whose value is Unknown adds nothing but still counts in the maximum.</p>
    </fieldset>
    <button className="button">Apply weights</button>
    {custom && <button type="button" className="link-button" onClick={onReset}>
      {signedIn ? "Back to my preferences" : "Back to default weights"}</button>}
  </form>;
}
