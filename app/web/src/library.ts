// Which library this page belongs to, and whether it is there. When a request gets no
// answer at all, the library is asked once more; without an answer a layer covers the page
// (LibraryState.tsx) and it is asked every 3 seconds, while the page can be seen. When the same
// library is back the user goes on where they were. Closing the library from the page is
// something else: then nothing is asked any more.
import { useSyncExternalStore } from "react";
import type { Closing, Health } from "./api";
import { getClosing, onLost, shutDown } from "./api";
import { prefs } from "./prefs";

/** ok; away: no answer; other: another library answers here; closed: the user closed it. */
export type Link = "ok" | "away" | "other" | "closed";
export type LibraryState = {
  health: Health | null;
  link: Link;
  back: number; // how often it came back: what the page shows is read again then
  eject: string | null; // after closing: the drive to remove safely ("E:")
};

const EVERY_MS = 3000;
const WAIT_MS = 2000;

let state: LibraryState = { health: null, link: "ok", back: 0, eject: null };
let known: { id?: string; build?: string; copy?: boolean } = {}; // the library and the build this page came with
let asking: Promise<void> | null = null; // is it gone? Being found out now
let suspect = false; // something failed while nobody saw the page: asked when it is shown again
let timer = 0;
let mayReload = () => true;
const listeners = new Set<() => void>();
const channel = typeof BroadcastChannel === "undefined" ? null : new BroadcastChannel("vl-library");

function set(next: Partial<LibraryState>): void {
  state = { ...state, ...next };
  listeners.forEach((l) => l());
}

/** The library's own words about itself, or null: no answer, or something else answers there. */
async function ask(): Promise<Health | null> {
  const c = new AbortController();
  const t = window.setTimeout(() => c.abort(), WAIT_MS);
  try {
    const h = (await (await fetch("/api/health", { signal: c.signal, cache: "no-store", headers: { Accept: "application/json" } })).json()) as Health;
    return h?.app === "Visual Library" ? h : null;
  } catch {
    return null;
  } finally {
    window.clearTimeout(t);
  }
}

/** It answered: is it the same library, and the same build of this page? The main library and a copy of it are two. */
function arrived(h: Health): void {
  if (state.link === "closed") return;
  if (known.id && h.library_id && (h.library_id !== known.id || !!h.copy !== known.copy)) return set({ link: "other", health: h });
  const was = state.link;
  if (was !== "ok" && known.build && h.build && h.build !== known.build && mayReload()) return window.location.reload();
  if (!known.id && h.library_id) known = { id: h.library_id, copy: !!h.copy, build: known.build || h.build };
  set(was === "ok" ? { health: h } : { health: h, link: "ok", back: state.back + 1 });
  if (was !== "ok") void prefs.load();
}

/** A request got no answer: once more, then the layer. */
function check(): void {
  if (state.link !== "ok" || asking) return;
  if (document.hidden) {
    suspect = true;
    return;
  }
  asking = ask().then((h) => {
    asking = null;
    if (state.link !== "ok") return;
    if (h) return arrived(h); // only a hiccup
    set({ link: "away" });
    plan();
  });
}

function plan(): void {
  window.clearTimeout(timer);
  if (state.link === "away" && !document.hidden) timer = window.setTimeout(() => void look(), EVERY_MS);
}

async function look(): Promise<void> {
  const h = await ask();
  if (state.link !== "away") return;
  if (h) arrived(h);
  else plan();
}

onLost(check);
document.addEventListener("visibilitychange", () => {
  if (document.hidden) return window.clearTimeout(timer);
  if (state.link === "away") void look();
  else if (suspect) check();
  suspect = false;
});
// while something covers the page no key reaches it (this is the first listener of all); the layer's own
// button still works: that is the browser's doing
window.addEventListener("keydown", (e) => state.link !== "ok" && e.stopImmediatePropagation(), true);
// closed from another window of the app
if (channel) channel.onmessage = (e: MessageEvent<{ closed?: string; eject?: string | null }>) => e.data?.closed && e.data.closed === known.id && set({ link: "closed", eject: e.data.eject ?? null });

export const library = {
  subscribe(cb: () => void): () => void {
    listeners.add(cb);
    return () => listeners.delete(cb);
  },
  get: (): LibraryState => state,
  /** Reads again what the library says about itself (counts, a question, a notice). */
  async read(): Promise<void> {
    const h = await ask();
    if (h) arrived(h);
    else check();
  },
  /** The user said what this folder is: main library or copy, it is the same page's from now on. */
  async renew(): Promise<void> {
    known = { build: known.build };
    await library.read();
  },
  /** False when the library is gone: a message about it is not worth showing, the layer tells it. */
  async here(): Promise<boolean> {
    await asking;
    return state.link === "ok";
  },
  /** `f` false: a new build does not load the page again now (files are being copied from it). */
  setMayReload(f: () => boolean): void {
    mayReload = f;
  },
  /** What still runs, before it is closed. */
  closing: (): Promise<Closing> => getClosing(),
  /** Closes the library: the page says so at once, whatever the server still has to finish. */
  async close(): Promise<void> {
    await prefs.flush();
    const r = await shutDown();
    const eject = r.eject ?? null;
    set({ link: "closed", eject });
    channel?.postMessage({ closed: known.id, eject });
  },
};

export function useLibrary(): LibraryState {
  return useSyncExternalStore(library.subscribe, library.get);
}
