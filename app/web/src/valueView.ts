// The black-and-white value view and the squint view: one setting
// each for the whole app, remembered (prefs.ts). Both are display filters only: attributes
// on <html> blur the pictures or turn them grey in CSS (app.css, --value-filter, --squint-k);
// nothing is asked from the server and no file is made.
import { useSyncExternalStore } from "react";
import { prefs } from "./prefs";
import { nextSquintLevel, readSquint, readValues, SQUINT_LEVELS, SquintSettings, ValueSettings, writeSquint, writeValues } from "./view";

let current: ValueSettings = readValues(prefs);
let squint: SquintSettings = readSquint(prefs);
const listeners = new Set<() => void>();
const squintListeners = new Set<() => void>();

function apply(): void {
  const d = document.documentElement.dataset;
  d.value = current.on ? (current.notan ? "notan" : "grey") : "off";
  d.stage = current.stage;
}
apply();

function applySquint(): void {
  const html = document.documentElement;
  html.dataset.squint = squint.on ? "on" : "off";
  // the blur as a share of each picture's shown size (app.css multiplies it by --pic-basis)
  html.style.setProperty("--squint-k", String(SQUINT_LEVELS[squint.level].k));
}
applySquint();

// the library's own settings came: they win over this browser's
prefs.subscribe(() => {
  current = readValues(prefs);
  squint = readSquint(prefs);
  apply();
  applySquint();
  [...listeners, ...squintListeners].forEach((l) => l());
});

function set(next: ValueSettings): void {
  current = next;
  writeValues(prefs, next);
  apply();
  listeners.forEach((l) => l());
}

function setSquint(next: SquintSettings): void {
  squint = next;
  writeSquint(prefs, next);
  applySquint();
  squintListeners.forEach((l) => l());
}

export const valueView = {
  subscribe(cb: () => void): () => void {
    listeners.add(cb);
    return () => listeners.delete(cb);
  },
  get: (): ValueSettings => current,
  toggle: () => set({ ...current, on: !current.on }),
  setOn: (on: boolean) => set({ ...current, on }),
  /** Three values (notan) on the large picture; turns the view on when it was off. */
  toggleNotan: () => set(current.on ? { ...current, notan: !current.notan } : { ...current, on: true, notan: true }),
  toggleStage: () => set({ ...current, stage: current.stage === "mid" ? "dark" : "mid" }),
};

export const squintView = {
  subscribe(cb: () => void): () => void {
    squintListeners.add(cb);
    return () => squintListeners.delete(cb);
  },
  get: (): SquintSettings => squint,
  toggle: () => setSquint({ ...squint, on: !squint.on }),
  setOn: (on: boolean) => setSquint({ ...squint, on }),
  setLevel: (level: SquintSettings["level"]) => setSquint({ on: true, level }),
  /** Shift+Q: the next strength (Light, Medium, Strong, then Light again); turns the view on when it was off. */
  stronger: () => setSquint(squint.on ? { on: true, level: nextSquintLevel(squint.level) } : { ...squint, on: true }),
};

export function useValueView(): ValueSettings {
  return useSyncExternalStore(valueView.subscribe, valueView.get);
}

export function useSquint(): SquintSettings {
  return useSyncExternalStore(squintView.subscribe, squintView.get);
}

/** The value-view and squint keys (see valueKey in view.ts); true when the key was one of them. */
export function runValueAction(a: string | null): boolean {
  if (a === "toggle") valueView.toggle();
  else if (a === "stage") valueView.toggleStage();
  else if (a === "notan") valueView.toggleNotan();
  else if (a === "squint") squintView.toggle();
  else if (a === "squintLevel") squintView.stronger();
  else return false;
  return true;
}
