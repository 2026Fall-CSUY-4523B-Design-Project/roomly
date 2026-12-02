import { formatNumber, formatScore } from "@/lib/ranking";

// How a result's rank was built (R-3.3): factor values, weights, contributions, missing inputs, total.
export default function RankingBreakdown({ ranking, summary }) {
  return <details className="ranking-breakdown">
    <summary>{summary ? `${summary}: ` : ""}<strong>{formatScore(ranking.score)}</strong>
      <span className="muted"> · {formatNumber(ranking.total)} of {formatNumber(ranking.max_total)}</span></summary>
    <table>
      <thead><tr><th scope="col">Factor</th><th scope="col">Value</th><th scope="col">Weight</th><th scope="col">Points</th></tr></thead>
      <tbody>{ranking.factors.map(f => <tr key={f.factor} className={f.value == null ? "unknown" : undefined}>
        <th scope="row" title={f.detail}>{f.label}<small>{f.detail}</small></th>
        <td>{f.value == null ? "Unknown" : formatNumber(f.value)}</td>
        <td>× {formatNumber(f.weight)}</td>
        <td>{formatNumber(f.contribution)}</td>
      </tr>)}</tbody>
      <tfoot><tr><th scope="row" colSpan={3}>Total</th><td>{formatNumber(ranking.total)} / {formatNumber(ranking.max_total)}</td></tr></tfoot>
    </table>
    {ranking.missing.length > 0 && <p className="muted">Missing inputs: {ranking.factors.filter(f => f.value == null).map(f => f.label).join(", ")}. They add 0 points and keep their weight.</p>}
  </details>;
}
