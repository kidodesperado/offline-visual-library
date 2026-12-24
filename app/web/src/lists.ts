// The user's own lists and Favourites: one store for the whole app (the
// sidebar's My lists, the Lists tab, the picker, the list page's header, the hover card), like
// the selection. It holds the lists with their counts, the last list used (Shift+L) and a
// version that moves on every change, so a picture view can read its lists again.
import { createContext, useContext, useSyncExternalStore } from "react";
import { getLists, ListAction, ListInfo, ListKey, ListResult, ListsData } from "./api";
import { prefs } from "./prefs";

/** The lists' colours: muted, so they never compete with the pictures (only the dots carry colour). */
export const LIST_COLORS: Record<string, { hex: string; name: string }> = {
  c1: { hex: "#7f93b2", name: "Slate" },
  c2: { hex: "#8fae8b", name: "Sage" },
  c3: { hex: "#c2a878", name: "Sand" },
  c4: { hex: "#c08470", name: "Clay" },
  c5: { hex: "#a88bb0", name: "Mauve" },
  c6: { hex: "#6fa8a3", name: "Teal" },
  c7: { hex: "#c48a9a", name: "Rose" },
  c8: { hex: "#a3a36b", name: "Olive" },
};
export const colorOf = (key: string) => (LIST_COLORS[key] || LIST_COLORS.c1).hex;
export const FAV_NAME = "Favourites";
export const MAX_NAME = 60;

/** Name folding for "is there a list called that": case, accents and the i without a dot (as db.fold). */
export const foldName = (s: string) => s.normalize("NFKD").replace(/\p{M}/gu, "").replace(/\u0131/g, "i").toLowerCase().replace(/\s+/g, " ").trim();
export const isReserved = (s: string) => ["favourites", "favorites"].includes(foldName(s));

export type ListsState = {
  data: ListsData | null;
  error: string | null;
  version: number;
  last: number | null;
  favNow: Readonly<Record<number, boolean>>; // a heart as it is now (shown at once, before the server answers)
};

const LAST_KEY = "vl.lastList";

function readLast(): number | null {
  const v = Number(prefs.getItem(LAST_KEY));
  return Number.isInteger(v) && v > 0 ? v : null;
}

let state: ListsState = { data: null, error: null, version: 0, last: readLast(), favNow: {} };
const listeners = new Set<() => void>();
let inflight: AbortController | null = null;

function emit(next: Partial<ListsState>): void {
  state = { ...state, ...next };
  listeners.forEach((l) => l());
}
prefs.subscribe(() => emit({ last: readLast() }));

export const listsStore = {
  subscribe(cb: () => void): () => void {
    listeners.add(cb);
    return () => listeners.delete(cb);
  },
  get: (): ListsState => state,
  /** Read the lists again (counts, covers, names). */
  refresh(): Promise<void> {
    inflight?.abort();
    const c = new AbortController();
    inflight = c;
    return getLists(c.signal).then(
      (d) => {
        if (inflight === c) emit({ data: d, error: null });
      },
      (e: unknown) => {
        if ((e as Error).name !== "AbortError") emit({ error: e instanceof Error ? e.message : String(e) });
      },
    );
  },
  /** Something changed in a list: pictures in or out, a list made, renamed or deleted. */
  changed(): void {
    emit({ version: state.version + 1 });
    void listsStore.refresh();
  },
  /** Hearts as they are now (`null`: forget them, the picture view has read them again). */
  setFav(ids: number[], on: boolean | null): void {
    if (!ids.length) return;
    const next: Record<number, boolean> = Object.keys(state.favNow).length > 2000 ? {} : { ...state.favNow };
    for (const id of ids) {
      if (on === null) delete next[id];
      else next[id] = on;
    }
    emit({ favNow: next });
  },
  setLast(id: number | null): void {
    if (id) prefs.setItem(LAST_KEY, String(id));
    else prefs.removeItem(LAST_KEY);
    emit({ last: id });
  },
};

export function useLists(): ListsState {
  return useSyncExternalStore(listsStore.subscribe, listsStore.get);
}

export function findList(s: ListsState, id: number | null): ListInfo | null {
  return id === null ? null : s.data?.lists.find((l) => l.id === id) || null;
}

/** The last list used, if it still exists. */
export function lastList(s: ListsState): ListInfo | null {
  return findList(s, s.last);
}

export function listName(s: ListsState, key: ListKey): string {
  return key === "fav" ? FAV_NAME : findList(s, key)?.name || "this list";
}

/** "In: To draw, Liked" for the hover card (Favourites first). */
export function inLine(s: ListsState, fav: boolean | undefined, ids: number[] | undefined): string {
  const names = [...(fav ? [FAV_NAME] : []), ...(s.data?.lists || []).filter((l) => ids?.includes(l.id)).map((l) => l.name)];
  return names.length ? `In: ${names.join(", ")}` : "";
}

/** What the app does for the list controls everywhere (App provides it): every change shows a
 * toast with Undo and updates the tiles, the counts and the picture view. */
export type ListsActions = {
  act: (key: ListKey, action: ListAction, ids: number[]) => Promise<ListResult | null>;
  pick: (ids: number[], anchor: DOMRect | null) => void; // the list picker
  create: (name: string, ids?: number[]) => Promise<ListResult | null>;
  rename: (id: number, name: string) => Promise<boolean>;
  recolor: (id: number, color: string) => Promise<boolean>;
  remove: (id: number) => Promise<boolean>; // delete the list (its pictures stay)
  reorder: (ids: number[], moved: number) => Promise<boolean>;
  open: (key: ListKey) => void; // the list's page
};

const noop = async () => null;
export const ListsCtx = createContext<ListsActions>({
  act: noop,
  pick: () => undefined,
  create: noop,
  rename: async () => false,
  recolor: async () => false,
  remove: async () => false,
  reorder: async () => false,
  open: () => undefined,
});
export const useListActions = () => useContext(ListsCtx);
