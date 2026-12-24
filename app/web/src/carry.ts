// Words and sums for a copy of the library on a drive: what runs, how long it
// takes, what fits. Plain functions, so the tests can run them in Node (app/tests/test_web.py).
import type { CopyJob, CopyPlan, Drive, DriveCopy, PlanPart } from "./api";
import { count, sizeText } from "./adding";

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const num = (n: number) => n.toLocaleString("en-US");

/** How the user knows a place: "E:". */
export const letterOf = (folder: string) => (/^[A-Za-z]:/.test(folder) ? folder.slice(0, 2).toUpperCase() : folder);

/** Where the button copies to: a drive by its letter, a folder somewhere else as "this folder". */
export const targetOf = (folder: string) => (/^[A-Za-z]:\\[^\\]*$/.test(folder) ? letterOf(folder) : "this folder");

/** "22 Dec 2026", from a stored time. */
export function dayText(iso: string | null | undefined): string {
  const d = new Date(iso || "");
  return Number.isNaN(d.getTime()) ? "" : `${d.getDate()} ${MONTHS[d.getMonth()]} ${d.getFullYear()}`;
}

/** What a drive's card says about the copy on it. */
export function copyText(c: DriveCopy): string {
  if (c.state !== "ready") return "Has a copy that is not finished";
  const day = dayText(c.updated_at || c.made_at);
  return `Has a copy${day ? `, ${c.updated_at && c.updated_at !== c.made_at ? "updated" : "made"} ${day}` : ""}${c.open ? " (open now)" : ""}`;
}

/** Drives one plugs in: a stick, a card, an external disk. */
export const pluggable = (d: Drive) => d.what === "USB drive" || d.what === "Memory card";

export const running = (j: CopyJob | null) => !!j && ["queued", "running", "stopping"].includes(j.state);

const DOING: Record<CopyJob["kind"], (at: string) => string> = {
  copy: (at) => `Copying to ${at}`,
  update: (at) => `Updating the copy on ${at}`,
  move: (at) => `Moving the library to ${at}`,
  bring_back: (at) => `Bringing changes back from ${at}`,
  check: (at) => `Checking the copy on ${at}`,
};
const ENDED: Record<CopyJob["kind"], [stopped: string, failed: string, done: string]> = {
  copy: ["The copy is paused", "The copy stopped", "The copy is ready"],
  update: ["The update of the copy is paused", "The update of the copy stopped", "The copy is up to date"],
  move: ["The move is paused", "The move stopped", "The library was moved"],
  bring_back: ["The changes are not all back yet", "The changes could not be brought back", "The changes are back"],
  check: ["The check was stopped", "The check stopped", "The copy was checked"],
};

/** The heading of the running or the last job. */
export function jobTitle(j: CopyJob): string {
  if (running(j)) return DOING[j.kind](letterOf(j.folder));
  return ENDED[j.kind][j.state === "done" ? 2 : j.state === "failed" ? 1 : 0];
}

const STEPS = ["Copying", "Checking", "Finishing"];
const STEP_TEXT: Record<string, string> = {
  "Getting ready": "Getting ready: working out what has to be copied",
  Copying: "copying",
  Checking: "checking (every file is read back from the drive)",
  Finishing: "finishing (your lists, tags and search data)",
};

/** Files that go from the copy have a number, but nothing is written. */
const leaving = (j: CopyJob) => ["Copying", "Finishing"].includes(j.phase) && j.files > 0 && !j.bytes;

/** What it does at the moment: "Step 1 of 3: copying". */
export function stepText(j: CopyJob): string {
  if (j.state === "stopping") return "Stopping at the next good place…";
  if (j.kind === "bring_back") return j.name || "Getting ready…";
  const n = STEPS.indexOf(j.phase);
  const what = leaving(j) ? "removing files that do not belong to it any more" : STEP_TEXT[j.phase] || j.phase;
  return n < 0 || j.kind === "check" ? `${what}…` : `Step ${n + 1} of ${STEPS.length}: ${what}`;
}

/** How far this step is in percent, or null: nobody can tell (the bar then only shows that something goes on). */
export function jobPercent(j: CopyJob): number | null {
  if (j.kind === "bring_back" || j.bytes <= 0 || (j.phase !== "Copying" && j.phase !== "Checking")) return null;
  return Math.max(0, Math.min(99, Math.floor((100 * j.bytes_done) / j.bytes)));
}

/** "19.3 GB of 47 GB · 12,340 of 41,000 files · 38 MB a second". */
export function jobNumbers(j: CopyJob): string {
  if (leaving(j)) return `${num(j.files_done)} of ${count(j.files, "file")}`;
  if (jobPercent(j) === null) return "";
  return [`${sizeText(j.bytes_done)} of ${sizeText(j.bytes)}`, `${num(j.files_done)} of ${count(j.files, "file")}`, j.mb_s ? `${num(Math.max(1, Math.round(j.mb_s)))} MB a second` : ""].filter(Boolean).join(" · ");
}

/** "about 25 min left", "about 2 h 10 min left". */
export function leftText(seconds: number | null): string {
  if (seconds === null || seconds === undefined) return "";
  const min = Math.round(seconds / 60);
  if (min < 1) return "less than a minute left";
  if (min < 60) return `about ${min} min left`;
  const rest = min % 60 && min < 600 ? ` ${min % 60} min` : "";
  return `about ${Math.floor((rest ? min : Math.round(min / 60) * 60) / 60)} h${rest} left`;
}

/** The status bar's line: "Copying to E: · 41% · about 25 min left". */
export function jobLine(j: CopyJob): string {
  if (j.state === "stopping") return "Stopping the copy…";
  const p = jobPercent(j);
  const step = j.kind !== "check" && j.phase === "Checking" ? "checking" : "";
  return [jobTitle(j), step, p === null ? "" : `${p}%`, j.kind === "bring_back" ? "" : leftText(j.seconds_left)].filter(Boolean).join(" · ");
}

/** "About 40 to 90 minutes on a USB flash drive." */
export function timeText([lo, hi]: [number, number], about: string): string {
  const where = about ? ` ${about}` : "";
  if (hi <= 3) return `A few minutes${where}.`;
  if (lo >= 90) {
    const [a, b] = [Math.floor(lo / 60), Math.ceil(hi / 60)];
    return `About ${a === b ? a : `${a} to ${b}`} hours${where}.`;
  }
  return `About ${lo === hi ? lo : `${lo} to ${hi}`} minutes${where}.`;
}

/** What the big button does. */
export function startText(p: CopyPlan, move: boolean): string {
  if (move) return p.mode === "go_on" ? "Go on with the move" : `Move the library to ${targetOf(p.folder)}`;
  return p.mode === "go_on" ? "Go on with the copy" : p.mode === "update" ? "Update the copy" : `Copy to ${targetOf(p.folder)}`;
}

/** The parts that a refusal ("Without "Books in full size" it fits.") names. */
export const namedIn = (hint: string | null, parts: PlanPart[]) => (hint ? parts.filter((p) => p.choice === "on" && hint.includes(`"${p.title}"`)) : []);

/** The smallest usual drive that holds so many bytes, with some room: "64 GB". Drives are sold by
 * thousands and hold a little less than they say. */
export function driveFor(bytes: number): string {
  const gb = [32, 64, 128, 256, 512, 1000, 2000, 4000].find((g) => g * 0.92e9 > bytes * 1.06 + 1e9);
  return gb ? (gb >= 1000 ? `${gb / 1000} TB` : `${gb} GB`) : "";
}

/** What to do before a drive is unplugged. */
export const safely = (drive: string) => `Before you unplug ${drive} use “Safely Remove Hardware” in Windows (the small USB symbol next to the clock).`;
