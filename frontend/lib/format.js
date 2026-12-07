export const UNKNOWN = "Unknown";

export function formatMoney(cents) {
  if (cents === null || cents === undefined) return UNKNOWN;
  return (cents / 100).toLocaleString("en-US", { style: "currency", currency: "USD" });
}

export function formatTimestamp(iso) {
  if (!iso) return UNKNOWN;
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? UNKNOWN : date.toLocaleString("en-US", { timeZoneName: "short" });
}

// R-3.5: a commute always names the travel mode and destination; UC-3 alt. 1-2 label the fallbacks.
export function formatCommute({ label, mode, minutes, status }) {
  const how = `by ${mode} to ${label}`;
  if (status === "unavailable") return `Commute ${how}: unavailable`;
  if (minutes == null) return `Commute ${how}: Unknown (no location)`;
  return `${minutes} min ${how}${status === "approx" ? " (approx.)" : ""}`;
}

export function formatListingValue(field, value) {
  if (value === null || value === undefined) return UNKNOWN;
  if (field.startsWith("commute:")) return `${value} min`;
  if (field.endsWith("_cents")) return formatMoney(value);
  if (field === "borough") return boroughLabel(value);
  if (field === "availability" || field === "status") return formatAmenity(value);
  if (field === "move_in_date") return formatDate(value);
  if (Array.isArray(value)) return value.map(formatAmenity).join(", ") || "None listed";
  return String(value);
}

export const BOROUGHS = [
  { value: "manhattan", label: "Manhattan" },
  { value: "brooklyn", label: "Brooklyn" },
  { value: "queens", label: "Queens" },
  { value: "bronx", label: "Bronx" },
  { value: "staten_island", label: "Staten Island" },
];

export function boroughLabel(value) {
  return BOROUGHS.find((b) => b.value === value)?.label ?? UNKNOWN;
}

export function formatRent(cents) {
  if (cents === null || cents === undefined) return UNKNOWN;
  return `$${Math.round(cents / 100).toLocaleString("en-US")}/mo`;
}

export function formatBedrooms(n) {
  if (n === null || n === undefined) return `${UNKNOWN} bd`;
  return n === 0 ? "Studio" : `${n} bd`;
}

export function formatBathrooms(n) {
  if (n === null || n === undefined) return `${UNKNOWN} ba`;
  return `${n} ba`;
}

export function formatArea(sqft) {
  if (sqft === null || sqft === undefined) return `${UNKNOWN} sq ft`;
  return `${sqft.toLocaleString("en-US")} sq ft`;
}

export function formatDate(iso) {
  if (!iso) return UNKNOWN;
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(y, m - 1, d).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
}

export function formatAmenity(key) {
  const s = key.replace(/_/g, " ");
  return s.charAt(0).toUpperCase() + s.slice(1);
}
