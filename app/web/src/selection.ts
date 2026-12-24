// One selection for the whole app: whatever is visible anywhere can be selected,
// and later features (boards, collections, compare, export) act on this same set.
import { useSyncExternalStore } from "react";

let ids: ReadonlySet<number> = new Set();
let anchor: number | null = null; // last item clicked without Shift: start of a Shift range
const listeners = new Set<() => void>();

function emit(next: Set<number>): void {
  ids = next;
  listeners.forEach((l) => l());
}

export const selection = {
  subscribe(cb: () => void): () => void {
    listeners.add(cb);
    return () => listeners.delete(cb);
  },
  get: (): ReadonlySet<number> => ids,
  toggle(id: number): void {
    const next = new Set(ids);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    anchor = id;
    emit(next);
  },
  /** Shift+click: everything between the anchor and this item, in the order shown. */
  range(id: number, order: number[]): void {
    const a = anchor === null ? -1 : order.indexOf(anchor);
    const b = order.indexOf(id);
    if (a < 0 || b < 0) return selection.toggle(id);
    const next = new Set(ids);
    for (let i = Math.min(a, b); i <= Math.max(a, b); i++) next.add(order[i]);
    emit(next);
  },
  clear(): void {
    anchor = null;
    if (ids.size) emit(new Set());
  },
  /** Pictures that left the list shown leave the selection too; returns those that were selected. */
  drop(gone: number[]): number[] {
    const was = gone.filter((id) => ids.has(id));
    if (!was.length) return was;
    const next = new Set(ids);
    was.forEach((id) => next.delete(id));
    if (anchor !== null && !next.has(anchor)) anchor = null;
    emit(next);
    return was;
  },
  /** ...and come back with an Undo. */
  add(back: number[]): void {
    if (!back.length || back.every((id) => ids.has(id))) return;
    emit(new Set([...ids, ...back]));
  },
};

export function useSelection(): ReadonlySet<number> {
  return useSyncExternalStore(selection.subscribe, selection.get);
}
