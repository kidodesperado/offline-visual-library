// How the user likes the app to look: theme, picture size, open groups, recent searches... (short
// texts under names that begin with "vl."). The library itself keeps them, so they
// look the same from another PC or another port; a copy in the browser serves the first paint.
// Everything that is remembered goes through this module, never through localStorage directly.
import { getPrefs, putPrefs } from "./api";

const PRE = "vl.";
const QUIET_MS = 1000; // a change goes to the library after this long without another one

/** The browser's storage, or a map for this visit when it refuses (site data blocked). */
const box: Pick<Storage, "getItem" | "setItem" | "removeItem"> & { keys: () => string[] } = (() => {
  try {
    const s = window.localStorage;
    s.getItem(PRE);
    return { getItem: (k) => s.getItem(k), setItem: (k, v) => s.setItem(k, v), removeItem: (k) => s.removeItem(k), keys: () => Array.from({ length: s.length }, (_, i) => s.key(i) || "") };
  } catch {
    const m = new Map<string, string>();
    return { getItem: (k) => m.get(k) ?? null, setItem: (k, v) => void m.set(k, v), removeItem: (k) => void m.delete(k), keys: () => [...m.keys()] };
  }
})();

const listeners = new Set<() => void>();
const early = new Set<string>(); // changed by the user before the library's values came: these stay
let loaded = false; // nothing is sent before: it could be the defaults of a browser that knows nothing yet
let waiting = false; // a change is not at the library yet
let timer = 0;

const names = () => box.keys().filter((k) => k.startsWith(PRE));
const all = () => Object.fromEntries(names().map((k) => [k.slice(PRE.length), box.getItem(k) ?? ""]));

function write(key: string, value: string | null): boolean {
  if (box.getItem(key) === value) return false;
  try {
    if (value === null) box.removeItem(key);
    else box.setItem(key, value);
  } catch {
    return false; // storage full: the setting lasts for this visit
  }
  return true;
}

function change(key: string, value: string | null): void {
  if (!write(key, value)) return;
  if (!loaded) early.add(key);
  waiting = true;
  window.clearTimeout(timer);
  timer = window.setTimeout(() => void send(), QUIET_MS);
}

async function send(): Promise<void> {
  window.clearTimeout(timer);
  if (!waiting || !loaded) return;
  waiting = false;
  await putPrefs(all()).catch(() => {
    waiting = true; // with the next change, or when the library is back
  });
}

// a page that closes sends what has not gone yet
window.addEventListener("pagehide", () => {
  if (!waiting || !loaded) return;
  waiting = false;
  const headers = { "X-Visual-Library": "1", "Content-Type": "application/json" };
  void fetch("/api/prefs", { method: "PUT", keepalive: true, headers, body: JSON.stringify({ prefs: all() }) }).catch(() => undefined);
});

export const prefs = {
  // the three of a Storage, with whole names ("vl.theme")
  getItem: (key: string): string | null => box.getItem(key),
  setItem: (key: string, value: string): void => change(key, value),
  removeItem: (key: string): void => change(key, null),
  /** Is anything remembered in this browser? */
  known: (): boolean => names().length > 0,
  /** `cb` runs when the library's values came and are others than the ones here. */
  subscribe(cb: () => void): () => void {
    listeners.add(cb);
    return () => listeners.delete(cb);
  },
  /** Reads the library's values; they win. A library that has none yet takes the browser's. When it
   * was away and is back, a change it could not take goes first. */
  async load(): Promise<void> {
    if (loaded && waiting) return send();
    let theirs: Record<string, string>;
    try {
      theirs = (await getPrefs()).prefs;
    } catch {
      return; // an older library, or no answer: what the browser knows
    }
    loaded = true;
    if (Object.keys(theirs).length) {
      let news = false;
      for (const k of names()) if (!(k.slice(PRE.length) in theirs) && !early.has(k)) news = write(k, null) || news;
      for (const [k, v] of Object.entries(theirs)) if (!early.has(PRE + k)) news = write(PRE + k, v) || news;
      waiting = early.size > 0;
      if (news) listeners.forEach((l) => l());
    } else waiting = names().length > 0;
    early.clear();
    await send();
  },
  /** Everything changed so far is at the library when this ends (before it closes). */
  flush: send,
};
