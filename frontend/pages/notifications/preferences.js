import { useState } from "react";
import AccountWorkspace from "@/components/AccountWorkspace";
import { Feedback, useGroupData } from "@/components/GroupWorkspace";

const path = "/me/notification-settings";
const load = request => request(path);
// Quiet hours are stored in UTC (SSDS §16.6.3); people pick them in their own time zone.
const pad = n => String(n).padStart(2, "0");
function shiftTime(value, toUtc) {
  if (!value) return null;
  const [hours, minutes] = value.split(":").map(Number);
  const day = new Date();
  if (toUtc) {
    day.setHours(hours, minutes, 0, 0);
    return `${pad(day.getUTCHours())}:${pad(day.getUTCMinutes())}`;
  }
  day.setUTCHours(hours, minutes, 0, 0);
  return `${pad(day.getHours())}:${pad(day.getMinutes())}`;
}

// The DeliveryWorker releases digests at 13:00 UTC (DIGEST_HOUR_UTC); shown in the reader's local time.
const digestTime = () => new Date(new Date().setUTCHours(13, 0, 0, 0)).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
const kinds = { new_match: "New saved-search matches", price_change: "Price changes", removed: "Listing removals", message: "Group messages" };

function Preferences() {
  const state = useGroupData(load);
  const settings = state.data;
  const [saved, setSaved] = useState(false);
  const [problem, setProblem] = useState("");
  function submit(event) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const body = {
      kinds: data.getAll("kind"), email: data.has("email"), digest: data.has("digest"),
      quiet_start: shiftTime(data.get("start"), true), quiet_end: shiftTime(data.get("end"), true),
    };
    setSaved(false);
    if (!body.quiet_start !== !body.quiet_end) {
      setProblem("Quiet hours need both a start and an end time, or leave both empty.");
      return;
    }
    setProblem("");
    state.run(async request => {
      state.update(await request(path, { method: "PUT", body }));
      setSaved(true);
    });
  }
  return <><Feedback state={state} />
    {settings && <form className="card notification-settings" onSubmit={submit} onChange={() => { setSaved(false); setProblem(""); }}>
      <fieldset disabled={state.pending}><legend>Alert types</legend>
        {Object.entries(kinds).map(([value, label]) => <label key={value}><input type="checkbox" name="kind" value={value} defaultChecked={settings.kinds.includes(value)} /> {label}</label>)}
      </fieldset>
      <fieldset disabled={state.pending}><legend>Delivery preferences</legend>
        <label><input type="checkbox" name="email" defaultChecked={settings.email} /> Email alerts</label>
        <label><input type="checkbox" name="digest" defaultChecked={settings.digest} /> Digest</label>
        <p className="muted field-note">With email on, new alerts are also sent to your address as one summary email. With digest on, alerts are held and arrive together once a day, at {digestTime()}.</p>
      </fieldset>
      <fieldset disabled={state.pending}><legend>Quiet hours</legend>
        <p className="muted field-note">Alerts are held during these hours, in your local time, and arrive together afterwards. Set both, or leave both empty.</p>
        <div className="quiet-hours">
          <label>From <input type="time" name="start" defaultValue={shiftTime(settings.quiet_start, false) || ""} /></label>
          <label>Until <input type="time" name="end" defaultValue={shiftTime(settings.quiet_end, false) || ""} /></label>
        </div>
      </fieldset>
      {problem && <p role="alert" className="error">{problem}</p>}
      <div className="form-actions">
        <button className="button" disabled={state.pending}>{state.pending ? "Saving…" : "Save preferences"}</button>
        <span role="status" className="muted">{saved ? "Preferences saved." : ""}</span>
      </div>
    </form>}
  </>;
}
export default function Settings() {
  return <AccountWorkspace title="Notification preferences" back={{ href: "/notifications", label: "Inbox" }}>{user => <Preferences key={user.id} />}</AccountWorkspace>;
}
