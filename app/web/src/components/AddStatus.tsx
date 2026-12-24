// What the rest of the window shows of work in progress: the + Add button, the
// status bar's lines for an add, an update or a copy to a drive, and the words read out by a screen
// reader. Each is drawn again on its own, so copying a thousand files does not redraw the whole
// grid a thousand times.
import { Progress } from "../api";
import { addLine, count, resultLine, updateLine } from "../adding";
import { jobLine, running as copyRuns } from "../carry";
import { useCopies } from "../copies";
import { navigate } from "../route";
import { AddsState, goings, useAddsPart, waiting } from "../uploads";

const stopped = (s: AddsState) => s.jobs.some((j) => j.step === "stopped");

/** The top bar's main button. While something runs it says so: "Adding… 62%", "Updating…". Files that
 * were chosen and still wait for the second button come first: nothing happens with them by itself. */
export function AddButton({ running, open, onClick }: { running: boolean; open: boolean; onClick: () => void }) {
  const percent = useAddsPart((s) => (s.off ? undefined : goings(s)[0]?.percent)); // undefined: nothing is added
  const halt = useAddsPart(stopped);
  const wait = useAddsPart((s) => (open || waiting(s.choice) === null ? "" : s.choice!.step === "ready" ? "Ready to add" : "Not added yet"));
  const still = useAddsPart((s) => goings(s)[0]?.phase === "sorting"); // its number stands still while every file is checked
  const busy = !halt && !wait && (percent === undefined ? running : still); // a number that counts needs no pulse
  return (
    <button
      className={"btn primary add-btn" + (halt ? " halt" : busy ? " busy" : "")}
      onClick={(e) => e.detail < 2 && onClick()} // the second click of a double click would close it again
      aria-expanded={open}
      aria-haspopup="dialog"
      title="Add files or folders, and look for new downloads (A)"
    >
      {halt ? "Adding stopped" : wait ? wait : percent !== undefined ? `Adding… ${percent}%` : running ? "Updating…" : "+ Add"}
    </button>
  );
}

/** The status bar's line: "Adding 26 files: copying 18", or how the Update goes. */
export function AddLine({ progress, running }: { progress: Progress | null; running: boolean }) {
  const line = useAddsPart((s) => {
    const g = goings(s)[0];
    return stopped(s) ? "Adding stopped: open Add" : g ? addLine(g, progress?.eta_min) : "";
  });
  const text = line || (running ? updateLine(progress?.update, progress?.eta_min) : "");
  return text ? <> · {text}</> : null;
}

/** A copy to a drive or a bring-back that runs: "Copying to E: · 41% · about 25 min left". A click opens its page. */
export function CopyLine() {
  const { job } = useCopies();
  if (!job || !copyRuns(job)) return null;
  return (
    <>
      {" · "}
      <button className="link small" onClick={() => navigate("/drive")} title="Open Copy to a drive">
        {jobLine(job)}
      </button>
    </>
  );
}

/** For a screen reader: what begins and what ends, never every percent. `open`: the panel shows the
 * result, so it is read out here; else the message at the bottom tells it. */
export function AddNews({ open }: { open: boolean }) {
  const text = useAddsPart((s) => {
    if (s.choice) return s.choice.step === "ready" ? "Ready to add" : s.choice.step === "failed" ? "" : "Looking at the files"; // a failure is an alert in the panel
    const g = goings(s).at(0);
    const b = !g && open && s.info?.batches.find((x) => x.state === "done" && x.result);
    if (b) return Date.now() - new Date(b.finished_at || 0).getTime() < 60000 ? resultLine(b.result!) : "";
    if (!g || g.job?.step === "stopped") return "";
    const files = count(g.files, "file");
    return { copying: `Copying ${files}`, waiting: `${files} copied, waiting`, sorting: `Checking and sorting ${files}`, processing: "Making thumbnails and search data" }[g.phase];
  });
  return (
    <p className="sr-only" aria-live="polite">
      {text}
    </p>
  );
}
