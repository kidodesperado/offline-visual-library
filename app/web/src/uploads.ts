// Adding files: what the user chose and what is being copied. One store outside
// React, like the lists': closing the panel or opening another page stops nothing. The files
// themselves are only in this page's memory, so a reload ends the copying; what had arrived by
// then is offered again ("An add was cut off").
import { useSyncExternalStore } from "react";
import type { AddAnswer, AddBatch, AddInfo, NameReason, Progress, SizeLimit } from "./api";
import { ApiError, dropAdd, errorText, getAdds, limitOf, NO_ANSWER, openAdd, putAddFile, startAdd } from "./api";
import type { Phase, PlaceKind, Step, Track } from "./adding";
import { addPercent, andList, count, goesTo, isJunk, mergePicked, pastedName, thingCount, things, track } from "./adding";
import { library } from "./library";
import { prefs } from "./prefs";

export type Picked = { path: string; file: File };
type Send = { n: number; thing: boolean }; // a file to copy; thing: a picture, video or book (not a .json beside one)

/** Files chosen and not confirmed yet. */
export type Choice = {
  step: "reading" | "asking" | "ready" | "failed";
  seen: number; // files found so far, while folders are read
  files: Picked[];
  unread: NameReason[]; // what the browser could not open
  batch: AddBatch | null; // the library's answer: what can be added, and where it goes
  send: Send[];
  folders: Record<string, string>; // names the user changed, by group
  kinds: Record<string, PlaceKind>; // what the user said the pictures are, by group
  place: string | null; // the folder whose page was open: loose files are meant for it
  error: string | null; // why nothing can be added
  skipped: NameReason[]; // with the error: file by file (200 rows at most)
  skippedTotal: number;
  tooMany: boolean;
  again: boolean; // with the error: the files are still here, the question can be asked again
  limit: SizeLimit | null; // with the error: the library's own size limit is in the way
};

/** A confirmed add whose files are still on their way. */
export type Job = {
  id: string;
  batch: AddBatch;
  files: Picked[];
  todo: Set<Send>; // not arrived yet
  folders: Record<string, string>;
  kinds: Record<string, PlaceKind>;
  step: "waiting" | "copying" | "stopped";
  sent: number; // pictures, videos and books that arrived
  bytes: number; // of every file, with the parts of large ones under way
  name: string; // the file on its way
  error: string | null; // why it stopped
  limit: SizeLimit | null; // it stopped at the library's own size limit
  badName: boolean; // it stopped because of a folder's name: the names can be changed
  over: boolean; // it stopped for good: the files have to be chosen again
};

export type AddsState = {
  info: AddInfo | null;
  off: boolean; // the running library is older than this page: it cannot take files yet
  choice: Choice | null;
  jobs: Job[]; // the first one is copied, the others wait
  cut: string[]; // adds nobody copies any more (a closed or reloaded page)
  elsewhere: string[]; // adds another window is copying
  halted: string[]; // adds that stopped in another window: they wait for the user there
  track: Track | null;
  outside: ReadonlyMap<string, File>; // pictures searched for with Find similar: they can still be added
};

export type AddEvent = { type: "done"; batch: AddBatch } | { type: "stopped"; error: string } | { type: "cut"; batch: AddBatch };

const AT_ONCE = 4; // files copied at the same time
const POLL_MS = 1500;
const NAMES_KEY = "vl.addNames";

let now: AddsState = { info: null, off: false, choice: null, jobs: [], cut: [], elsewhere: [], halted: [], track: null, outside: new Map() };
let shown = now; // what the screens see: at most ten changes a second while files are copied
let shownTimer = 0;
const listeners = new Set<() => void>();
let onEvent: (e: AddEvent) => void = () => undefined;

function publish(): void {
  window.clearTimeout(shownTimer);
  shownTimer = 0;
  if (shown === now) return;
  shown = now;
  listeners.forEach((l) => l());
}

function set(next: Partial<AddsState>, soon = false): void {
  now = { ...now, ...next };
  if (!soon) publish();
  else if (!shownTimer) shownTimer = window.setTimeout(publish, 100);
}

/** What was chosen and still waits for "Add": "3 pictures", or null. */
export function waiting(c: Choice | null): string | null {
  if (c?.step === "ready" && c.batch) return andList(things(c.batch.counts));
  return c?.step === "failed" && c.again ? count(c.files.length, "file") : null;
}

// ---- choosing: files, folders, or what was dropped on the window

let turn = 0; // moves on when a choice is confirmed or cancelled: what was still being read for it is forgotten
let readers = 0; // several drops can be read at the same time
let asked = 0;
let place: string | null = null; // the folder whose page is open now

const setChoice = (next: Partial<Choice>, soon = false) => now.choice && set({ choice: { ...now.choice, ...next } }, soon);
const maxFiles = () => now.info?.max_files || 20000;
const quietly = (p: Promise<unknown>) => void p.catch(() => undefined);
const toSend = (a: AddAnswer): Send[] => a.files.filter((f) => f.ok).map((f) => ({ n: f.n, thing: f.what !== "data" }));
const listed = (files: Picked[]) => files.map((p) => ({ path: p.path, size: p.file.size, mtime: Math.max(0, Math.round(p.file.lastModified || 0)) }));

type Found = { file: (p: Picked) => void; lost: (path: string) => void; stopped: () => boolean };

const fileOf = (e: FileSystemFileEntry) => new Promise<File>((ok, no) => e.file(ok, no));

async function listOf(d: FileSystemDirectoryEntry): Promise<FileSystemEntry[]> {
  const r = d.createReader();
  const out: FileSystemEntry[] = [];
  for (;;) {
    const some = await new Promise<FileSystemEntry[]>((ok, no) => r.readEntries(ok, no)); // at most 100 a time
    if (!some.length) return out;
    out.push(...some);
  }
}

/** Every file in the dropped folders, in their order. */
async function walk(entries: FileSystemEntry[], found: Found): Promise<void> {
  const nameOf = (e: FileSystemEntry) => e.fullPath.replace(/^\/+/, "");
  for (let i = 0; i < entries.length && !found.stopped(); i += 100) {
    const part = entries.slice(i, i + 100).filter((e) => !isJunk(nameOf(e)));
    const files = part.filter((e) => e.isFile);
    const read = await Promise.all(files.map((e) => fileOf(e as FileSystemFileEntry).catch(() => null)));
    files.forEach((e, k) => (read[k] ? found.file({ path: nameOf(e), file: read[k]! }) : found.lost(nameOf(e))));
    for (const d of part.filter((e) => e.isDirectory)) {
      if (found.stopped()) return;
      const inside = await listOf(d as FileSystemDirectoryEntry).catch(() => null);
      if (inside) await walk(inside, found);
      else found.lost(nameOf(d));
    }
  }
}

async function choose(read: (found: Found) => Promise<void> | void): Promise<void> {
  if (now.off) return; // the panel says why
  const mine = turn;
  asked += 1; // an answer on its way is about fewer files
  const had = now.choice;
  const keep = had?.step === "failed" && !had.again ? null : had; // more files on top of the ones chosen before, also when there was no room for those
  readers += 1;
  set({
    choice: keep
      ? { ...keep, step: "reading", error: null, skipped: [], skippedTotal: 0, again: false, limit: null }
      : { step: "reading", seen: 0, files: [], unread: [], batch: null, send: [], folders: {}, kinds: {}, place, error: null, skipped: [], skippedTotal: 0, tooMany: false, again: false, limit: null },
  });
  const more: Picked[] = [];
  const unread: NameReason[] = [];
  const room = maxFiles() - (keep?.files.length || 0);
  await read({
    file: (p) => {
      if (isJunk(p.path)) return;
      more.push(p);
      if (mine === turn) setChoice({ seen: (now.choice?.seen || 0) + 1 }, true);
    },
    lost: (path) => unread.push({ name: path, reason: "It could not be opened." }),
    stopped: () => mine !== turn || more.length > room,
  });
  if (mine !== turn || !now.choice) return; // cancelled meanwhile
  readers -= 1;
  const before = now.choice.files.length;
  const files = mergePicked(now.choice.files, more);
  setChoice({ files, seen: files.length, unread: [...now.choice.unread, ...unread] }, true);
  if (files.length > maxFiles()) return fail(`That is more than ${maxFiles().toLocaleString("en-US")} files. Watch the folder instead: the library then reads it directly.`, { tooMany: true });
  if (!files.length) return fail(now.choice.unread.length ? "It could not be opened." : "There are no files in it.", { skipped: now.choice.unread });
  if (readers) return;
  if (files.length === before && now.choice.batch) setChoice({ step: "ready" }); // nothing new in it
  else await ask();
}

/** Nothing can be added (now): the panel says why. */
function fail(error: string, more: Partial<Choice> = {}): void {
  const old = now.choice?.batch;
  turn += 1;
  readers = 0;
  if (old) quietly(dropAdd(old.id));
  setChoice({ step: "failed", error, batch: null, send: [], again: false, limit: null, skippedTotal: more.skipped?.length || 0, ...more, files: more.again ? now.choice?.files || [] : [] });
}

/** Asks the library what it can take and where it would go. */
async function ask(): Promise<void> {
  const c = now.choice;
  if (!c) return;
  const mine = turn;
  const me = ++asked;
  const old = c.batch?.id;
  setChoice({ step: "asking" });
  try {
    const r = await openAdd(listed(c.files));
    if (mine !== turn || me !== asked) return quietly(dropAdd(r.batch.id)); // cancelled, or more files came
    if (old) quietly(dropAdd(old));
    if (!thingCount(r.batch.counts)) {
      quietly(dropAdd(r.batch.id));
      setChoice({ batch: null });
      return fail("There are no pictures, videos or books in it.", { skipped: [...c.unread, ...r.batch.skipped], skippedTotal: c.unread.length + r.batch.skipped_total });
    }
    const names = now.choice?.folders || {};
    const loose = c.place && names[""] === undefined && !now.choice?.kinds[""] && r.batch.groups.some((g) => !g.name && g.pictures + g.videos > 0);
    setChoice({ step: "ready", batch: r.batch, send: toSend(r), folders: loose ? { ...names, "": c.place! } : names });
  } catch (e) {
    if (mine !== turn || me !== asked) return;
    const status = e instanceof ApiError ? e.status : 0;
    const more = e instanceof ApiError ? (e.data as { skipped?: NameReason[]; skipped_total?: number } | null) : null;
    const rows = more?.skipped || [];
    if (status === 404) set({ off: true });
    fail(errorText(e), { skipped: [...c.unread, ...rows], skippedTotal: c.unread.length + (more?.skipped_total ?? rows.length), tooMany: status === 413, again: ![400, 404, 413].includes(status), limit: limitOf(e) });
  }
}

// ---- copying: one add after the other, four files at a time

const jobOf = (id: string) => now.jobs.find((j) => j.id === id) || null;
const patchJob = (id: string, next: Partial<Job>, soon = false) => set({ jobs: now.jobs.map((j) => (j.id === id ? { ...j, ...next } : j)) }, soon);
const stops = new Map<string, AbortController>();
const pause = (ms: number) => new Promise((ok) => window.setTimeout(ok, ms));
let copying = false;

const leaving = (e: BeforeUnloadEvent) => {
  e.preventDefault(); // the browser asks: leaving the page would cut the copying off
  e.returnValue = "";
};
function setJobs(jobs: Job[]): void {
  set({ jobs });
  if (jobs.length) window.addEventListener("beforeunload", leaving);
  else window.removeEventListener("beforeunload", leaving);
}

async function copyAll(): Promise<void> {
  if (copying) return;
  copying = true;
  try {
    while (now.jobs[0]?.step === "waiting") await copy(now.jobs[0].id); // a stopped one waits for the user, and the others for it
  } finally {
    copying = false;
  }
}

/** Why the copying cannot go on: a sentence for the user, or "again" (the library forgot this add: announce it anew). */
type Halt = { error: string; limit?: SizeLimit | null } | "again";

/** Copies one file: "sent", "lost" (this file cannot be read any more; the result names it), or why everything halts. */
async function sendFile(job: Job, n: number, signal: AbortSignal, sent: (bytes: number) => void): Promise<"sent" | "lost" | Halt> {
  const f = job.files[n].file;
  for (let second = false; ; second = true) {
    try {
      await putAddFile(job.id, n, f, signal, sent);
      return "sent";
    } catch (e) {
      sent(0);
      if (signal.aborted) return "lost";
      const status = e instanceof ApiError ? e.status : 0;
      if (status === 404) return "again";
      if (status === 507 || status === 503) return { error: errorText(e), limit: limitOf(e) };
      if (status !== 409 && !second) {
        await pause(400); // a broken connection, or the library had a hiccup: once more
        continue;
      }
      // the file or the library? The library's own view of this add tells
      const info = await getAdds(signal).catch(() => null);
      if (signal.aborted) return "lost";
      if (!info) return { error: NO_ANSWER };
      const b = info.batches.find((x) => x.id === job.id);
      if (!b) return "again";
      if (b.result?.error) return { error: b.result.error };
      if (b.state !== "open" && b.state !== "interrupted") return { error: "This was finished from another window." }; // interrupted: it was quiet for a while, and still takes files
      if (info.free_bytes !== undefined && info.floor_bytes !== undefined && info.free_bytes - info.floor_bytes < f.size) return { error: "The disk is almost full. Free some space, then try again." };
      return "lost"; // the library answers, so it is this file: moved, changed or damaged since it was chosen
    }
  }
}

async function copy(id: string, renewed = false): Promise<void> {
  const job = jobOf(id);
  if (!job) return;
  const stop = new AbortController();
  stops.set(id, stop);
  patchJob(id, { step: "copying", error: null, limit: null, badName: false, over: false });
  const rest = [...job.todo];
  const parts = new Map<number, number>();
  let whole = job.batch.bytes - rest.reduce((n, s) => n + job.files[s.n].file.size, 0); // arrived before (a second try)
  const bytes = () => whole + [...parts.values()].reduce((a, b) => a + b, 0);
  const end: { halt: Halt | null } = { halt: null };
  const worker = async () => {
    for (let s = rest.shift(); s && !end.halt && !stop.signal.aborted; s = rest.shift()) {
      const { path, file } = job.files[s.n];
      const n = s.n;
      patchJob(id, { name: path }, true);
      const r = await sendFile(job, n, stop.signal, (b) => {
        parts.set(n, b);
        patchJob(id, { bytes: bytes() }, true);
      });
      parts.delete(n);
      if (stop.signal.aborted) return;
      if (r !== "sent" && r !== "lost") {
        end.halt = end.halt || r;
        return;
      }
      whole += file.size; // also a lost one: the bar is about what is left to do
      if (r === "sent") job.todo.delete(s);
      patchJob(id, { bytes: bytes(), sent: (jobOf(id)?.sent || 0) + (r === "sent" && s.thing ? 1 : 0) }, true);
    }
  };
  await Promise.all(Array.from({ length: AT_ONCE }, worker));
  stops.delete(id);
  if (stop.signal.aborted || !jobOf(id)) return; // cancelled
  if (end.halt === "again") {
    const next = renewed ? null : await renew(id);
    if (next) return copy(next, true);
    return renewed ? stopJob(id, "The library lost these files. Try again.") : undefined;
  }
  if (end.halt) return stopJob(id, end.halt.error, { limit: end.halt.limit || null });
  if (!jobOf(id)!.sent) {
    const left = [...job.todo].filter((s) => s.thing).map((s) => job.files[s.n].file);
    if (!(await savedAgain(left))) return stopJob(id, "None of the files could be read. Are they still where they were?");
    return stopJob(id, left.length === 1 ? "It was saved again after you chose it. Choose it again." : "They were saved again after you chose them. Choose them again.", { over: true });
  }
  await begin(id);
}

/** Were all these files changed since they were chosen? The browser then refuses them for good; one that was
 * moved away or lies on an unplugged stick can come back. */
async function savedAgain(files: File[]): Promise<boolean> {
  for (const f of files.slice(0, 50)) {
    const why = await f.slice(0, 1).arrayBuffer().then(
      () => "",
      (e: unknown) => (e as Error).name,
    );
    if (why !== "NotReadableError") return false;
  }
  return files.length > 0;
}

/** The library does not know this add any more (it was restarted, or the page was asleep): the same files as a new one. */
async function renew(id: string): Promise<string | null> {
  const job = jobOf(id);
  if (!job) return null;
  try {
    const r = await openAdd(listed(job.files));
    if (!jobOf(id)) {
      quietly(dropAdd(r.batch.id));
      return null;
    }
    patchJob(id, { id: r.batch.id, batch: r.batch, todo: new Set(toSend(r)), sent: 0, bytes: 0 });
    keepNames(r.batch.id, job);
    return r.batch.id;
  } catch (e) {
    if (jobOf(id)) stopJob(id, errorText(e), { limit: limitOf(e) });
    return null;
  }
}

function stopJob(id: string, error: string, why: { badName?: boolean; limit?: SizeLimit | null; over?: boolean } = {}): void {
  patchJob(id, { step: "stopped", error, badName: !!why.badName, limit: why.limit || null, over: !!why.over });
  onEvent({ type: "stopped", error });
}

/** Begins an add: where each group's pictures go is what the user said, else the library's proposal. */
function start(b: AddBatch, said: Said): Promise<AddBatch> {
  const to = b.groups.filter((g) => g.pictures + g.videos > 0).map((g) => ({ g, ...goesTo(g, said.folders, said.kinds) }));
  return startAdd(
    b.id,
    Object.fromEntries(to.flatMap(({ g, name }) => (name === null ? [] : [[g.name, name.trim()]]))),
    Object.fromEntries(to.map(({ g, kind }) => [g.name, kind])),
  );
}

/** Everything has arrived: the library checks and sorts it in. */
async function begin(id: string): Promise<void> {
  const job = jobOf(id);
  if (!job) return;
  try {
    started(await start(job.batch, job));
  } catch (e) {
    if (!jobOf(id)) return;
    const status = e instanceof ApiError ? e.status : 0;
    if (status === 409) {
      // it goes on already (begun from another window)?
      const b = (await getAdds().catch(() => null))?.batches.find((x) => x.id === id);
      if (b && b.state !== "open" && b.state !== "interrupted") return started(b);
    }
    stopJob(id, errorText(e), { badName: status === 400, limit: limitOf(e) });
  }
}

/** The library has an add now: this page only watches it. */
function started(b: AddBatch): void {
  live.add(b.id);
  const jobs = now.jobs.filter((j) => j.id !== b.id);
  if (now.info) now = { ...now, info: { ...now.info, batches: [b, ...now.info.batches.filter((x) => x.id !== b.id)] } };
  now = { ...now, cut: now.cut.filter((x) => x !== b.id) };
  setJobs(jobs);
  void refresh();
}

// ---- names of an add that a reload cut off (the files are gone then, the names need not be)

type Said = { folders: Record<string, string>; kinds: Record<string, PlaceKind> };

function readNames(): Record<string, Said> {
  try {
    const v = JSON.parse(prefs.getItem(NAMES_KEY) || "{}");
    return v && typeof v === "object" ? v : {};
  } catch {
    return {};
  }
}

function keepNames(id: string, { folders, kinds }: Said): void {
  if (!Object.keys(folders).length && !Object.keys(kinds).length) return;
  const last = Object.entries({ ...readNames(), [id]: { folders, kinds } }).slice(-5);
  prefs.setItem(NAMES_KEY, JSON.stringify(Object.fromEntries(last)));
}

// ---- the library's side: what it is sorting in, reports, adds that were cut off

const live = new Set<string>(); // adds seen on their way: their end is news
const first = new Map<string, { at: number; bytes: number }>(); // open adds of other pages, when first seen
const held = new Map<string, { at: number; stopped: boolean }>(); // when another window last said that an add is its own, and whether it stopped there
let toldCut = false;
let panelOpen = false;
let pollTimer = 0;
let asking: Promise<void> | null = null;

const channel = typeof BroadcastChannel === "undefined" ? null : new BroadcastChannel("vl-adding");
const isMine = (id: string) => now.choice?.batch?.id === id || now.jobs.some((j) => j.id === id);
if (channel)
  channel.onmessage = (e: MessageEvent<{ whose?: string; mine?: string; stopped?: boolean }>) => {
    const { whose, mine, stopped } = e.data || {};
    if (whose && isMine(whose)) channel.postMessage({ mine: whose, stopped: jobOf(whose)?.step === "stopped" });
    if (mine) held.set(mine, { at: Date.now(), stopped: !!stopped });
  };

const atWork = (b: AddBatch) => b.state === "queued" || b.state === "importing" || b.state === "processing";

/** An add that waits for files: does another window copy it, or was it cut off? null: not known yet. */
function whoseIs(b: AddBatch): "elsewhere" | "halted" | "cut" | null {
  const t = Date.now();
  channel?.postMessage({ whose: b.id }); // the answer counts at the next look
  const h = held.get(b.id);
  if (h && t - h.at < 4 * POLL_MS) return h.stopped ? "halted" : "elsewhere";
  const was = first.get(b.id);
  if (!was || was.bytes !== b.received_bytes) {
    first.set(b.id, { at: t, bytes: b.received_bytes });
    return was ? "elsewhere" : null; // it grows: another browser is copying it
  }
  return t - was.at >= POLL_MS * 0.8 ? "cut" : null;
}

function apply(info: AddInfo): void {
  const events: AddEvent[] = [];
  const cut: string[] = [];
  const elsewhere: string[] = [];
  const halted: string[] = [];
  let unsure = false;
  for (const b of info.batches) {
    if (b.state === "done") {
      if (live.delete(b.id)) events.push({ type: "done", batch: b });
    } else if (atWork(b)) live.add(b.id);
    else if (!isMine(b.id)) {
      if (b.result?.error) {
        cut.push(b.id);
        if (live.delete(b.id)) events.push({ type: "stopped", error: b.result.error });
      } else if (b.received) {
        const w = whoseIs(b);
        if (w === "cut") cut.push(b.id);
        else if (w === "elsewhere") elsewhere.push(b.id);
        else if (w === "halted") halted.push(b.id);
        else unsure = true;
      }
    }
  }
  set({ info, off: false, cut, elsewhere, halted });
  events.reverse(); // the list begins with the newest add: its message comes last, and stays
  if (!toldCut && cut.length) events.push({ type: "cut", batch: info.batches.find((b) => b.id === cut[0])! });
  const others = elsewhere.length + halted.length > 0;
  if (!unsure && !others) toldCut = true; // only what a page finds when it opens is news
  events.forEach((e) => onEvent(e));
  plan(unsure || others);
}

/** Looks again in a moment while there is something to see. */
function plan(more = false): void {
  window.clearTimeout(pollTimer);
  pollTimer = 0;
  if (library.get().link === "closed") return;
  if (panelOpen || more || now.info?.batches.some(atWork)) pollTimer = window.setTimeout(() => void refresh(), POLL_MS);
}

function refresh(): Promise<void> {
  if (!asking)
    asking = getAdds()
      .then(apply, (e: unknown) => {
        if (e instanceof ApiError && e.status === 404) set({ off: true });
        else plan();
      })
      .finally(() => {
        asking = null;
      });
  return asking;
}

// a page that closes takes its unconfirmed choice along: nothing of it has been copied
window.addEventListener("pagehide", () => {
  const b = now.choice?.batch;
  if (b) quietly(fetch(`/api/add/${b.id}`, { method: "DELETE", keepalive: true, headers: { "X-Visual-Library": "1" } }));
});

// The library was away and is back: what it interrupted goes on by itself. It was closed: nothing is sent any more.
let seenBack = 0;
library.subscribe(() => {
  const { link, back } = library.get();
  if (link === "closed") {
    window.clearTimeout(pollTimer);
    stops.forEach((s) => s.abort());
    setJobs([]);
  } else if (back !== seenBack) {
    seenBack = back;
    void refresh();
    now.jobs.filter((j) => j.step === "stopped" && j.error === NO_ANSWER).forEach((j) => adds.retry(j.id));
  }
});

export const adds = {
  subscribe(cb: () => void): () => void {
    listeners.add(cb);
    return () => listeners.delete(cb);
  },
  get: (): AddsState => shown,
  listen(f: (e: AddEvent) => void): () => void {
    onEvent = f;
    return () => {
      onEvent = () => undefined;
    };
  },
  refresh,
  /** The panel is open: its numbers stay current. */
  setOpen(open: boolean): void {
    panelOpen = open;
    if (open) void refresh();
  },

  // ---- choosing
  /** The page of a folder is open: loose files dropped or chosen there go into it, unless the user names another. */
  setPlace(folder: string | null): void {
    place = folder;
  },
  /** What was dropped or pasted. To be called in the event itself: the browser empties the list right after. */
  drop(dt: DataTransfer, pasted = false): void {
    const folders: FileSystemEntry[] = [];
    const loose: File[] = [];
    for (const i of Array.from(dt.items)) {
      if (i.kind !== "file") continue;
      const e = i.webkitGetAsEntry?.();
      const f = e?.isDirectory ? null : i.getAsFile();
      if (f) loose.push(f);
      else if (e) folders.push(e);
    }
    void choose(async (found) => {
      for (const f of loose) found.file({ path: pasted ? pastedName(f.name, new Date()) : f.name, file: f });
      await walk(folders, found);
    });
  },
  /** Files from a file chooser (with their folder, when a folder was chosen), or a single picture. */
  files(files: Iterable<File>): void {
    const list = Array.from(files);
    void choose((found) => list.forEach((f) => !found.stopped() && found.file({ path: f.webkitRelativePath || f.name, file: f })));
  },
  setFolder(group: string, name: string): void {
    if (now.choice) setChoice({ folders: { ...now.choice.folders, [group]: name } });
  },
  /** What a group's pictures are. A name that was given before was for another place. */
  setKind(group: string, kind: PlaceKind): void {
    const c = now.choice;
    if (!c) return;
    const { [group]: _was, ...folders } = c.folders;
    if (kind === "folders" && !group && c.place) folders[""] = c.place;
    setChoice({ folders, kinds: { ...c.kinds, [group]: kind } });
  },
  cancelChoice(): void {
    const b = now.choice?.batch;
    turn += 1;
    readers = 0;
    if (b) quietly(dropAdd(b.id));
    set({ choice: null });
  },
  /** The library did not answer, or had no room: asks once more with the same files. */
  askAgain(): void {
    if (now.choice?.step === "failed" && now.choice.files.length) void ask();
  },
  /** "Add 26 files": the copying begins. */
  confirm(): void {
    const c = now.choice;
    if (!c?.batch || c.step !== "ready") return;
    turn += 1;
    const job: Job = { id: c.batch.id, batch: c.batch, files: c.files, todo: new Set(c.send), folders: c.folders, kinds: c.kinds, step: "waiting", sent: 0, bytes: 0, name: "", error: null, limit: null, badName: false, over: false };
    keepNames(job.id, job);
    const added = new Set(c.files.map((p) => p.file));
    const outside = new Map([...now.outside].filter(([, f]) => !added.has(f)));
    now = { ...now, choice: null, outside };
    setJobs([...now.jobs, job]);
    void copyAll();
  },

  // ---- copying
  setJobFolder(id: string, group: string, name: string): void {
    const j = jobOf(id);
    if (j) patchJob(id, { folders: { ...j.folders, [group]: name } });
  },
  setJobKind(id: string, group: string, kind: PlaceKind): void {
    const j = jobOf(id);
    if (!j) return;
    const { [group]: _was, ...folders } = j.folders;
    patchJob(id, { folders, kinds: { ...j.kinds, [group]: kind } });
  },
  retry(id: string): void {
    const j = jobOf(id);
    if (!j) return;
    keepNames(id, j);
    patchJob(id, { step: "waiting", error: null, limit: null, badName: false, over: false });
    void copyAll();
  },
  /** Adds what has arrived of a stopped add, and leaves the rest. */
  async takeArrived(id: string): Promise<void> {
    if (!jobOf(id)) return;
    patchJob(id, { step: "copying", error: null });
    await begin(id);
    void copyAll();
  },
  /** Cancels an add that is being copied, or one that waits for its turn in the library. */
  async cancel(id: string): Promise<void> {
    const j = jobOf(id);
    if (j) {
      stops.get(id)?.abort();
      setJobs(now.jobs.filter((x) => x.id !== id));
      quietly(dropAdd(id));
      void copyAll();
      return;
    }
    live.delete(id);
    await dropAdd(id).finally(refresh);
  },

  // ---- the library's side
  /** Adds what had arrived of a cut-off add (or tries one again that broke off). */
  async startCut(id: string): Promise<void> {
    const b = now.info?.batches.find((x) => x.id === id);
    if (!b) return;
    try {
      const said = readNames()[id];
      started(await start(b, { folders: said?.folders || {}, kinds: said?.kinds || {} }));
    } catch (e) {
      void refresh();
      throw e;
    }
  },
  /** Drops a cut-off add, or puts a report away. */
  async forget(id: string): Promise<void> {
    if (now.info) set({ info: { ...now.info, batches: now.info.batches.filter((b) => b.id !== id) }, cut: now.cut.filter((x) => x !== id) });
    await dropAdd(id).finally(refresh);
  },
  /** /api/progress was read: how far the library is with the add it sorts in. */
  progress(p: Progress | null): void {
    const u = p?.update;
    if (!p || !u?.running || u.what !== "add" || !u.batch) return;
    set({ track: track(now.track, u.batch, u.phase, p.queue) });
    if (!now.info?.batches.some((b) => b.id === u.batch && atWork(b))) void refresh(); // begun from another window
  },

  // ---- pictures from outside that were only searched for
  keepOutside(token: string, file: File): void {
    set({ outside: new Map([...now.outside, [token, file] as const].slice(-5)) });
  },
};

export function useAdds(): AddsState {
  return useSyncExternalStore(adds.subscribe, adds.get);
}

/** One part of the store: the component is drawn again only when that part changes. */
export function useAddsPart<T extends string | number | boolean | null | undefined | object>(part: (s: AddsState) => T): T {
  return useSyncExternalStore(adds.subscribe, () => part(shown));
}

/** An add that is not finished, as the screens show it. */
export type Going = Step & { id: string; batch: AddBatch; job: Job | null; percent: number; elsewhere: boolean };

/** Every add on its way: what the library is sorting in, then what is being copied, then what waits. */
export function goings(s: AddsState): Going[] {
  const order = { importing: 0, processing: 0, queued: 1, open: 2, interrupted: 2, done: 3 };
  const list = (s.info?.batches || []).filter((b) => !s.jobs.some((j) => j.id === b.id));
  const inside = list.filter(atWork).sort((a, b) => order[a.state] - order[b.state] || (a.id < b.id ? -1 : 1));
  const filesOf = (b: AddBatch) => thingCount(b.counts) || b.files;
  return [
    ...inside.map((b): Going => {
      const phase: Phase = b.state === "queued" ? "waiting" : b.state === "importing" ? "sorting" : "processing";
      const t = s.track?.id === b.id ? s.track : null;
      const share = t?.share || 0;
      return { id: b.id, batch: b, job: null, phase, files: filesOf(b), sent: filesOf(b), share, whole: !!t?.whole, percent: addPercent(phase, share), elsewhere: false };
    }),
    ...s.jobs.map((j): Going => {
      const share = j.batch.bytes ? j.bytes / j.batch.bytes : 0;
      return { id: j.id, batch: j.batch, job: j, phase: "copying", files: filesOf(j.batch), sent: j.sent, share, whole: true, percent: addPercent("copying", share), elsewhere: false };
    }),
    ...list
      .filter((b) => s.elsewhere.includes(b.id))
      .map((b): Going => {
        const share = b.bytes ? b.received_bytes / b.bytes : 0;
        return { id: b.id, batch: b, job: null, phase: "copying", files: filesOf(b), sent: Math.min(b.received, filesOf(b)), share, whole: true, percent: addPercent("copying", share), elsewhere: true };
      }),
  ];
}
