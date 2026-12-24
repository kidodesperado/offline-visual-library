// The descriptions' block of the Add panel: they run apart from Update, in the background, with
// their own line, Pause and Resume.
import { useState } from "react";
import { Descriptions, DescriptionState, errorText, post } from "../api";

const STATE_TEXT: Record<DescriptionState, string> = {
  running: "Running",
  pausing: "Pausing…",
  paused: "Paused by you",
  waiting_update: "Waiting for the update to finish",
  waiting_gpu: "Waiting for the graphics card (another program is using it)",
  waiting_disk: "Waiting for more room on the disk",
  starting: "Starting…",
  waiting_app: "Waiting",
  done: "All pictures are described",
  off: "Off",
  model_problem: "Stopped: the description model has a problem",
  error: "Stopped by an error",
};

// a run that the Pause button can stop (or keep from starting)
const PAUSABLE: DescriptionState[] = ["running", "starting", "waiting_update", "waiting_gpu", "waiting_disk", "waiting_app", "model_problem", "error"];

function duration(min: number): string {
  const total = Math.round(min); // whole minutes first: 119.6 is "2 h", never "1 h 60 min"
  if (total < 1) return "less than a minute";
  if (total < 60) return `about ${total} min`;
  const h = Math.floor(total / 60);
  const m = total - 60 * h;
  return m && h < 10 ? `about ${h} h ${m} min` : `about ${Math.round(total / 60)} h`;
}

// one short line under the descriptions' progress, for each state
function note(st: DescriptionState, d: Descriptions): string {
  const reason = d.reason ? `${d.reason} ` : "";
  const retry = d.retry_in_s ? ` Trying again in ${duration(d.retry_in_s / 60)}.` : "";
  switch (st) {
    case "running":
      return "New pictures are described first. Search by meaning is slower meanwhile; pause to free the graphics card (for a game).";
    case "pausing":
      return "Stopping after the pictures in progress; the graphics card is freed then.";
    case "paused":
      return "Nothing is described until you resume. The graphics card is free.";
    case "waiting_update":
      return "They step aside while an update processes new files, then go on by themselves.";
    case "waiting_gpu":
      return `${reason}They try again every 2 minutes by themselves.`;
    case "waiting_disk":
      return `${reason}They go on by themselves when there is room.`;
    case "starting":
      return "Loading the description model; this takes a few seconds.";
    case "waiting_app":
      return "They go on while the library app is open.";
    case "model_problem":
      return `${reason}Close the library and double-click Repair Library.bat.${retry}`;
    case "error":
      return `${reason}${retry}`.trim() || "The last description run failed; see data/logs/vl.log.";
    case "done":
      return d.failed ? `${d.failed.toLocaleString("en-US")} pictures could not be described.` : "New pictures are described after each update.";
    case "off":
      return d.reason || "The app does not describe pictures by itself.";
  }
}

// "12,345 of 75,186 pictures (16.4%)": the description run's progress
function done(d: Descriptions): string {
  if (!d.pictures) return "";
  return `${(d.described ?? 0).toLocaleString("en-US")} of ${d.pictures.toLocaleString("en-US")} pictures (${d.percent ?? 0}%)`;
}

/** `onAsked`: Pause or Resume was taken by the library (the progress is worth reading again). `onGuide`: the
 * page Getting started, where their model can be downloaded. */
export function DescriptionsBlock({ desc, onAsked, onGuide }: { desc: Descriptions; onAsked: () => void; onGuide: () => void }) {
  const [asked, setAsked] = useState<"" | "pause" | "resume">("");
  const [error, setError] = useState<string | null>(null);
  if (!(desc.running || desc.paused || desc.auto || desc.described)) return null;
  const state: DescriptionState = desc.state || (desc.paused ? "paused" : desc.running ? "running" : "waiting_app");
  const pausing = state === "pausing" || asked === "pause";
  const ask = (what: "pause" | "resume") => {
    if (asked || (what === "pause" && pausing)) return;
    setError(null);
    setAsked(what);
    post(`/api/descriptions/${what}`)
      .then(onAsked, (e: unknown) => setError(errorText(e)))
      .finally(() => window.setTimeout(() => setAsked(""), 2000)); // until the next progress shows the change
  };
  return (
    <section className="block" aria-label="Descriptions">
      <div className="desc-head">
        <h3>
          Descriptions <span className="h4-note muted">· {STATE_TEXT[state]}</span>
        </h3>
        {state === "paused" ? (
          <button className="btn small" onClick={() => ask("resume")} aria-disabled={asked === "resume" || undefined} aria-label="Resume descriptions">
            {asked === "resume" ? "Resuming…" : "Resume"}
          </button>
        ) : PAUSABLE.includes(state) || state === "pausing" ? (
          <button className="btn small" onClick={() => ask("pause")} aria-disabled={pausing || undefined} aria-label="Pause descriptions">
            {pausing ? "Pausing…" : "Pause"}
          </button>
        ) : null}
      </div>
      <div className="bar" aria-hidden="true">
        <span style={{ width: `${Math.min(100, desc.percent ?? 0)}%` }} />
      </div>
      <p className="small">
        {done(desc)}
        {state === "running" && desc.eta_min ? ` · ${duration(desc.eta_min)} left` : ""}
      </p>
      <p className="muted small">
        {note(state, desc)}
        {state === "off" && desc.reason?.includes("page Getting started") && (
          <>
            {" "}
            <button className="link" onClick={onGuide}>
              Open it
            </button>
          </>
        )}
      </p>
      {error && (
        <p className="error small" role="alert">
          {error}
        </p>
      )}
    </section>
  );
}
