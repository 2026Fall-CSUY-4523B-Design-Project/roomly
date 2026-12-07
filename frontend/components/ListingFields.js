import { BOROUGHS, formatAmenity } from "@/lib/format";

// The fields of a listing as a person types them, shared by manual entry (/listings/new) and the
// administrator's listing editor. Inputs are uncontrolled: `values` (a listing card) fills them
// in for editing, and listingBody() reads them back. An empty field is Unknown (null).
const AMENITIES = ["dishwasher", "laundry_in_building", "elevator"];
const text = value => (value ?? "").trim() || null;
const whole = value => value === "" ? null : Number.parseInt(value, 10);
const decimal = value => value === "" ? null : Number(value);
const cents = value => value === "" ? null : Math.round(Number(value) * 100);
const dollars = value => value == null ? "" : String(value / 100);
const shown = value => value == null ? "" : String(value);

// The request body for the listing's own values (ListingValues in the API).
export function listingBody(data) {
  return {
    address_line: data.get("address_line").trim(),
    unit: text(data.get("unit")),
    borough: data.get("borough") || null,
    postal_code: text(data.get("postal_code")),
    title: text(data.get("title")),
    advertised_rent_cents: cents(data.get("rent")),
    broker_fee_cents: cents(data.get("broker_fee")),
    monthly_fees_cents: cents(data.get("monthly_fees")),
    bedrooms: whole(data.get("bedrooms")),
    bathrooms: decimal(data.get("bathrooms")),
    area_sqft: whole(data.get("area_sqft")),
    move_in_date: data.get("move_in_date") || null,
    min_lease_days: whole(data.get("min_lease_days")),
    amenities: data.getAll("amenities"),
    availability: data.get("availability"),
    latitude: decimal(data.get("latitude")),
    longitude: decimal(data.get("longitude")),
  };
}

// A problem the browser cannot catch on its own, or "" when there is none.
export function listingProblem(data) {
  return (data.get("latitude") === "") !== (data.get("longitude") === "")
    ? "Give both latitude and longitude, or neither." : "";
}

export default function ListingFields({ values = {} }) {
  const amenities = [...new Set([...AMENITIES, ...(values.amenities || [])])];
  const coordinates = values.coordinates || {};
  return <>
    <h3>Where</h3>
    <div className="row">
      <label className="grow">Street address <input name="address_line" required maxLength={200}
        defaultValue={values.address_line || ""} placeholder="214 Knickerbocker Ave" /></label>
      <label>Unit <input name="unit" maxLength={20} defaultValue={values.unit || ""} placeholder="3F" /></label>
    </div>
    <div className="row">
      <label>Borough <select name="borough" defaultValue={values.borough || ""}>
        <option value="">Unknown</option>
        {BOROUGHS.map(({ value, label }) => <option key={value} value={value}>{label}</option>)}
      </select></label>
      <label>ZIP code <input name="postal_code" inputMode="numeric" pattern="[0-9]{5}" maxLength={5}
        defaultValue={values.postal_code || ""} placeholder="11237" /></label>
    </div>

    <h3>The apartment</h3>
    <label>Title <input name="title" maxLength={200} defaultValue={values.title || ""} placeholder="Sunny 2BR near the L" /></label>
    <div className="row">
      <label>Rent ($/month) <input name="rent" type="number" min="0.01" step="0.01" max="100000"
        defaultValue={dollars(values.advertised_rent_cents)} placeholder="3200" /></label>
      <label>Broker fee ($) <input name="broker_fee" type="number" min="0" step="0.01" max="100000"
        defaultValue={dollars(values.broker_fee_cents)} /></label>
      <label>Monthly fees ($) <input name="monthly_fees" type="number" min="0" step="0.01" max="10000"
        defaultValue={dollars(values.monthly_fees_cents)} /></label>
    </div>
    <div className="row">
      <label>Bedrooms <input name="bedrooms" type="number" min="0" max="20" step="1"
        defaultValue={shown(values.bedrooms)} placeholder="0 for a studio" /></label>
      <label>Bathrooms <input name="bathrooms" type="number" min="0" max="20" step="0.5" defaultValue={shown(values.bathrooms)} /></label>
      <label>Area (sq ft) <input name="area_sqft" type="number" min="1" max="100000" step="1" defaultValue={shown(values.area_sqft)} /></label>
    </div>
    <div className="row">
      <label>Move-in date <input name="move_in_date" type="date" defaultValue={values.move_in_date || ""} /></label>
      <label>Minimum lease (days) <input name="min_lease_days" type="number" min="1" max="3650" step="1"
        defaultValue={shown(values.min_lease_days)} placeholder="365" /></label>
      <label>Availability <select name="availability" defaultValue={values.availability || "available"}>
        <option value="available">Available</option>
        <option value="unavailable">Unavailable</option>
        <option value="unknown">Unknown</option>
      </select></label>
    </div>
    <fieldset className="amenities"><legend>Amenities</legend>
      {amenities.map(value => <label className="check" key={value}>
        <input type="checkbox" name="amenities" value={value} defaultChecked={(values.amenities || []).includes(value)} />
        {formatAmenity(value)}</label>)}
    </fieldset>

    <details open={coordinates.latitude != null}>
      <summary>Location on the map (optional)</summary>
      <p className="muted field-note">Commute times need the apartment’s coordinates until address lookup is available.</p>
      <div className="row">
        <label>Latitude <input name="latitude" type="number" step="any" min="-90" max="90"
          defaultValue={shown(coordinates.latitude)} placeholder="40.7046" /></label>
        <label>Longitude <input name="longitude" type="number" step="any" min="-180" max="180"
          defaultValue={shown(coordinates.longitude)} placeholder="-73.9213" /></label>
      </div>
    </details>
  </>;
}
