// Ranking attributes of UC-3 (R-3.3, R-3.4). Mirrors ATTRIBUTES in backend dto/search.py; the
// API also returns them from GET /me/ranking-preferences.
export const RANKING_ATTRIBUTES = [
  { name: "rent", label: "Rent", defaultWeight: 2, target: "Monthly budget in dollars, e.g. 3200" },
  { name: "price_per_sqft", label: "Price per sq ft", defaultWeight: 0, target: null },
  { name: "size", label: "Size", defaultWeight: 1, target: null },
  { name: "bedrooms", label: "Bedrooms", defaultWeight: 0, target: null },
  { name: "move_in", label: "Move-in date", defaultWeight: 1, target: "Latest move-in date" },
  { name: "no_broker_fee", label: "No broker fee", defaultWeight: 1, target: null },
  { name: "amenities", label: "Amenities", defaultWeight: 1, target: "Wanted amenities, comma-separated" },
  { name: "borough", label: "Borough", defaultWeight: 0, target: "Preferred borough" },
  { name: "commute", label: "Commute", defaultWeight: 0, target: null },
];
export const MAX_WEIGHT = 10;

// The weights a search uses before the person moves a slider: defaults, then stated weights.
// (A stated target with no weight counts with weight 1, as on the server.)
export function baseWeights(preferences = {}) {
  const weights = {};
  for (const { name, defaultWeight } of RANKING_ATTRIBUTES) {
    const stated = preferences[name];
    weights[name] = typeof stated === "number" ? stated
      : typeof stated === "string" && !defaultWeight ? 1 : defaultWeight;
  }
  return weights;
}

export const formatScore = score => score == null ? "No weights set" : `${Math.round(score * 100)}% match`;
export const formatNumber = n => Number.isInteger(n) ? String(n) : n.toFixed(2).replace(/0$/, "");
export const attributeLabel = name => RANKING_ATTRIBUTES.find(a => a.name === name)?.label || name;
