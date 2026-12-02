import Link from "next/link";
import { formatScore } from "@/lib/ranking";

// UC-3 alternative flow 5: with a group selected, how well each listing fits each member's stated
// preferences, one column per member, instead of one combined score.
export default function FitMatrix({ items }) {
  const members = items[0]?.fit || [];
  if (!members.length) return null;
  return <div className="fit-matrix card">
    <table>
      <caption>How well each listing fits each member</caption>
      <thead><tr><th scope="col">Listing</th>{members.map(m => <th scope="col" key={m.user_id}>
        {m.display_name || "Member"}{!m.stated && <small className="muted"> (no stated preferences)</small>}</th>)}</tr></thead>
      <tbody>{items.map(item => <tr key={item.id}>
        <th scope="row"><Link href={`/listings/${item.id}`}><a>{item.title || item.address_line || "Untitled listing"}</a></Link></th>
        {item.fit.map(f => <td key={f.user_id} title={f.ranking.missing.length ? `Missing: ${f.ranking.missing.join(", ")}` : undefined}>
          {formatScore(f.ranking.score)}{f.ranking.missing.length > 0 && <small className="muted"> · {f.ranking.missing.length} Unknown</small>}
        </td>)}
      </tr>)}</tbody>
    </table>
  </div>;
}
