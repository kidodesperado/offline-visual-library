// The copies of the library on drives: the drives that are plugged in, the
// copy or bring-back that runs, and copies with changes that are not here yet. One store for the
// page "Copy to a drive", the status bar and the line under the top bar. What runs is the
// library's own work: a reload or a closed window stops nothing, this only watches.
import { useSyncExternalStore } from "react";
import type { CopyJob, CopyWaiting, Drive } from "./api";
import { ApiError, bringBack, dismissCopy, errorText, getCopies, getDrives, startCopy, stopCopy } from "./api";
import { running } from "./carry";
import { library } from "./library";

export type CopiesState = {
  drives: Drive[] | null; // null: not asked yet
  job: CopyJob | null; // what runs, or how the last one ended (until it is put away)
  isCopy: boolean; // this library is a copy itself
  error: string | null; // the drives cannot be read
  waiting: CopyWaiting[]; // plugged in, with changes that are not here yet
  notNow: Readonly<Record<string, number>>; // "Not now": that copy with that many changes is not offered again
  fromLine: boolean; // the bring-back was begun from the line under the top bar: it ends there too
};

/** What the user wants of a copy: where it goes, and the parts that were ticked or unticked. */
export type CopyWish = { folder: string; with: string[]; without: string[]; move: boolean; discard_changes: boolean };

const EVERY_MS = 3000;
const MINUTE = 60000;

let state: CopiesState = { drives: null, job: null, isCopy: false, error: null, waiting: [], notNow: {}, fromLine: false };
const listeners = new Set<() => void>();
let onEnd: (j: CopyJob) => void = () => undefined;
let shown = false; // the page is open
let timer = 0;
let asking: Promise<void> | null = null;
let wish: CopyWish | null = null; // what was started from this page last
let acts = 0; // answers to what the user did: a look at the drives that was asked for before one of them is old
let lookedAt = 0; // when copies were last asked for their changes
let again = 0;

function set(next: Partial<CopiesState>): void {
  const was = state.job;
  state = { ...state, ...next };
  listeners.forEach((l) => l());
  if (running(was) && state.job && !running(state.job)) {
    onEnd(state.job);
    copies.lookForChanges(true);
  }
}

/** The library's answer to what the user did. */
function acted(next: Partial<CopiesState>): void {
  acts += 1;
  set(next);
  plan();
}

async function askChanges(more: number): Promise<void> {
  lookedAt = Date.now();
  const r = await getCopies().catch(() => null);
  if (!r) return;
  set({ waiting: r.copies });
  if (r.looking && more > 0) again = window.setTimeout(() => void askChanges(more - 1), EVERY_MS); // a stick takes seconds to read
}

function plan(): void {
  window.clearTimeout(timer);
  timer = 0;
  if ((shown || running(state.job)) && !document.hidden && library.get().link !== "closed") timer = window.setTimeout(() => void copies.refresh(), EVERY_MS);
}
document.addEventListener("visibilitychange", () => {
  if (document.hidden) return window.clearTimeout(timer);
  if (shown || running(state.job)) void copies.refresh();
});
let seenBack = 0;
library.subscribe(() => {
  const { link, back } = library.get();
  if (link === "closed") window.clearTimeout(timer);
  else if (back !== seenBack) {
    seenBack = back;
    void copies.refresh(); // a copy that ran while the library went away is paused now
    copies.lookForChanges(true);
  }
});
// a drive is plugged in while the user is elsewhere: seen when the window comes to the front
window.addEventListener("focus", () => copies.lookForChanges());

export const copies = {
  subscribe(cb: () => void): () => void {
    listeners.add(cb);
    return () => listeners.delete(cb);
  },
  get: (): CopiesState => state,
  /** `f` is told how a job ended that was seen running. */
  listen(f: (j: CopyJob) => void): () => void {
    onEnd = f;
    return () => {
      onEnd = () => undefined;
    };
  },
  /** The page "Copy to a drive" is open: its drives stay current. */
  setShown(on: boolean): void {
    shown = on;
    if (on) void copies.refresh();
  },
  /** The drives and the job as they are now. */
  refresh(): Promise<void> {
    const n = acts;
    asking ||= getDrives()
      .then(
        (d) => set({ drives: d.drives, isCopy: d.is_copy, error: null, ...(n === acts && { job: d.job }) }),
        (e: unknown) => {
          if (!(e instanceof ApiError && e.status === 0)) set({ error: errorText(e) }); // no answer: the page has a layer for that
        },
      )
      .finally(() => {
        asking = null;
        plan();
      });
    return asking;
  },
  /** Copies with changes that are not here yet: at the start and when the window comes to the front, once a minute at most. */
  lookForChanges(now = false): void {
    if (!now && Date.now() - lookedAt < MINUTE) return;
    window.clearTimeout(again);
    void askChanges(10);
  },
  notNow(c: CopyWaiting): void {
    set({ notNow: { ...state.notNow, [c.folder]: c.changes } });
  },

  // ---- what the user starts and stops; each throws the library's own sentence
  async start(w: CopyWish): Promise<void> {
    acted({ job: await startCopy(w), fromLine: false });
    wish = w;
  },
  /** Goes on with a job that was paused or stopped. A copy knows itself what it is to hold, but only
   * once something was written there. Before that this page knows it, or nobody does (it was opened
   * anew): then the job is put away, and the user sees the ticks again before anything is copied. */
  async goOn(j: CopyJob): Promise<void> {
    if (j.kind === "bring_back") return copies.bringBack(j.folder);
    const move = j.kind === "move";
    const mine = wish && wish.folder === j.folder && wish.move === move ? wish : null;
    const begun = j.phase !== "Getting ready" || !!state.drives?.some((d) => d.copies.some((c) => c.folder === j.folder && c.state !== "ready"));
    if (!begun && (!mine || mine.discard_changes)) return copies.dismiss(); // giving up changes is asked again, too
    await copies.start({ folder: j.folder, with: mine?.with ?? [], without: mine?.without ?? [], move, discard_changes: false });
  },
  async bringBack(folder: string, fromLine = false): Promise<void> {
    acted({ job: await bringBack(folder), fromLine });
  },
  async stop(): Promise<void> {
    acted({ job: (await stopCopy()).job });
  },
  /** The user has read how the last job ended. */
  async dismiss(): Promise<void> {
    acted({ job: (await dismissCopy()).job, fromLine: false });
    void copies.refresh();
  },
};

export function useCopies(): CopiesState {
  return useSyncExternalStore(copies.subscribe, copies.get);
}
