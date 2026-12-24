// The page Getting started: its steps, which of them are ticked, the words and sums of a download, and
// the store that brings the user back after "Show me". The page itself is components/GuidePage.tsx.
import { useSyncExternalStore } from "react";
import { sizeText } from "./adding";
import type { Card, Guide, GuidePart } from "./api";
import { leftText } from "./carry";

export type StepId = "add" | "search" | "browse" | "words" | "filters" | "similar" | "values" | "order" | "books" | "descriptions" | "drive" | "help";

/** One card of the tour. `tryIt`: what the line under the top bar says after "Show me". The keys are the
 * ones of the list of shortcuts, letter for letter (a test compares them). */
export type Stop = { id: StepId; title: string; text: string; keys: string[]; tryIt: string };

export const TOUR: Stop[] = [
  {
    id: "browse",
    title: "Look around",
    text: "All pictures shows everything in one grid. Books, Films, Games and Folders show it title by title. Space gives a quick look at a picture, Enter opens it with all its details, and the arrow keys go on to the next one.",
    keys: ["Space", "Enter", "- / ="],
    tryIt: "Go to a picture with the arrow keys and press Space for a quick look, or Enter to open it. Esc brings you back.",
  },
  {
    id: "words",
    title: "Search",
    text: "Type a title, a name, a tag or a word from a caption into the search box. With the search model from step 2 you can also type what a picture shows, such as “lighthouse in the fog”, and find it where no text says so.",
    keys: ["/"],
    tryIt: "These are the results for the words in the search box. Press / and type your own.",
  },
  {
    id: "filters",
    title: "Filter",
    text: "The list on the left sorts the pictures by source, title, colour, mood and more. Tick as many as you like. Every filter stands above the pictures too: click it there to take it away. The Colour button at the top looks for up to three colours at once.",
    keys: ["\\"],
    tryIt: "One filter is on. Tick another one on the left, or click a filter above the pictures to take it away.",
  },
  {
    id: "similar",
    title: "Find similar",
    text: "Right-click any picture and choose Find similar. It works with a picture from outside too: drop it on this window, or copy it and press Ctrl+V. This needs the search model from step 2.",
    keys: ["S"],
    tryIt: "These pictures look most like the one named above them. Right-click another one and choose Find similar.",
  },
  {
    id: "values",
    title: "Study values",
    text: "Black and white shows only what is light and what is dark. Squint blurs the pictures until only the big shapes are left. In an open picture, N leaves three values: dark, middle and light.",
    keys: ["V", "Q", "N"],
    tryIt: "Press V for black and white, and V again for the colours. Q squints. Open a picture and press N for three values.",
  },
  {
    id: "order",
    title: "Keep what you like",
    text: "F makes a picture a favourite, L puts it into a list of yours, and T in an open picture gives it a tag. Select several pictures with Ctrl+click and Shift+click to do it to all of them at once.",
    keys: ["F", "L", "T"],
    tryIt: "Go to a picture with the arrow keys and press F or L. What you keep is waiting under Lists.",
  },
  {
    id: "books",
    title: "Art books",
    text: "The pages of a book are cut into single pictures. A picture over two pages is put together, and the credits are read from the captions. If a cut went wrong, put it right in Review books (Tools menu).",
    keys: [],
    tryIt: "This is a book of the library. Pages shows it page by page, and Check cuts shows how it was cut.",
  },
  {
    id: "descriptions",
    title: "Written descriptions",
    text: "With the second download from step 2 the library writes one or two sentences about every picture, and the search finds the words in them. It works in the background, and you can pause it under + Add.",
    keys: ["A"],
    tryIt: "",
  },
  {
    id: "drive",
    title: "Take it with you",
    text: "Copy the whole library to a drive and open it there on another Windows PC, without installing anything. Favourites, lists and tags that you change on the copy can be brought back.",
    keys: [],
    tryIt: "Plug in a drive and it appears here. Nothing is copied before you press the button.",
  },
  {
    id: "help",
    title: "If something goes wrong",
    text: "Close the library in the Tools menu, then double-click Repair Library.bat in its folder. The file docs\\troubleshooting.md there has more answers. Stats, in the Tools menu too, shows which files need attention.",
    keys: ["?"],
    tryIt: "Needs attention, further down on the right, counts damaged and missing files.",
  },
];

// ---- steps and ticks

export const partOf = (g: Guide, id: GuidePart["id"]): GuidePart | null => g.parts.find((p) => p.id === id) ?? null;

/** The steps of this library. Descriptions are left out where this PC cannot write them. */
export function stepsOf(g: Guide): StepId[] {
  const d = partOf(g, "descriptions");
  return ["add", "search", ...TOUR.map((s) => s.id).filter((id) => id !== "descriptions" || (!!d && (d.state === "ready" || !d.problem)))];
}

/** Done by itself: something is in the library, the search model is here. Its tick cannot be taken away. */
export function doneItself(g: Guide, id: StepId): boolean {
  return id === "add" ? !g.empty : id === "search" ? partOf(g, "search")?.state === "ready" : false;
}

export function doneCount(g: Guide, ticks: readonly string[]): { done: number; all: number } {
  const steps = stepsOf(g);
  return { done: steps.filter((id) => doneItself(g, id) || ticks.includes(id)).length, all: steps.length };
}

const TICKS_KEY = "vl.guide";
type Store = { getItem: (k: string) => string | null; setItem: (k: string, v: string) => void };

/** The steps the user ticked, or followed with "Show me" (kept with the library's settings, prefs.ts). */
export function readTicks(s: Store): string[] {
  try {
    const v = JSON.parse(s.getItem(TICKS_KEY) || "[]");
    return Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : [];
  } catch {
    return []; // a broken value: nothing is ticked
  }
}

export function setTick(s: Store, id: StepId, on: boolean): string[] {
  const rest = readTicks(s).filter((x) => x !== id);
  const next = on ? [...rest, id] : rest;
  s.setItem(TICKS_KEY, JSON.stringify(next));
  return next;
}

/** Does the page open by itself? Only when the app was opened at its start page and nothing is in the library. */
export const opensItself = (address: string, items: number | null | undefined): boolean => address === "/" && items === 0;

// ---- a download

/** "1.1 of 2.3 GB": both numbers in the unit of the whole. */
export function doneOf(done: number, whole: number): string {
  const [all, unit] = sizeText(whole).split(" ");
  const n = Math.max(0, Math.min(done, whole)) / 1024 ** ({ KB: 1, MB: 2, GB: 3 }[unit] ?? 1);
  return `${unit === "GB" ? n.toFixed(1) : Math.floor(n).toLocaleString("en-US")} of ${all} ${unit}`;
}

/** What was seen of a download, newest last: when (ms) and how many bytes were here. */
export type Seen = { at: number; done: number }[];
const LOOK_BACK_MS = 30000;
const SURE_MS = 5000;

/** One more look at it. Only the last half minute counts; a download that began anew is timed anew. */
export function look(seen: Seen, at: number, done: number): Seen {
  const last = seen.at(-1);
  const kept = last && done < last.done ? [] : seen.filter((s) => at - s.at <= LOOK_BACK_MS);
  return [...kept, { at, done }];
}

/** Seconds until all of it is here; null while that is not known (it has just begun, or nothing arrives). */
export function secondsLeft(seen: Seen, whole: number): number | null {
  const [a, b] = [seen[0], seen.at(-1)];
  if (!a || !b || b.at - a.at < SURE_MS || b.done <= a.done) return null;
  return Math.round((((whole - b.done) / (b.done - a.done)) * (b.at - a.at)) / 1000);
}

/** What stands under a download: a line about it (`bad`: something is in the way), and its button.
 * `off`: the button is there but does nothing, and the line says why. */
export type PartView = { line: string; bad: boolean; button: string | null; off: boolean; stop: string | null };

export function partView(p: GuidePart, seconds: number | null): PartView {
  const none = { bad: false, button: null, off: false, stop: null };
  if (p.state === "ready") return { ...none, line: "" };
  if (p.state === "downloading") return { ...none, line: [doneOf(p.done, p.bytes), leftText(seconds)].filter(Boolean).join(" · "), stop: "Stop" };
  if (p.state === "waiting") return { ...none, line: "It begins when the other download is done.", stop: "Cancel" };
  const go = p.done > 0 ? `Go on (${sizeText(p.bytes - p.done)} left)` : `Download (${sizeText(p.bytes)})`;
  if (p.problem) return { ...none, line: p.problem, bad: true, button: go, off: true };
  if (p.error) return { ...none, line: p.error, bad: true, button: "Try again" };
  return { ...none, line: p.done > 0 ? `${doneOf(p.done, p.bytes)} are here already.` : "", button: go };
}

/** Is something on its way? Then the page asks every second. */
export const busyGuide = (g: Guide | null): boolean => !!g && (g.samples.state === "adding" || g.parts.some((p) => p.state === "downloading" || p.state === "waiting"));

// ---- "Show me": an example out of this library

/** Words that find something here: with the sample pictures the ones the page speaks of, else the title or
 * the folder of a picture. `cards`: some pictures of the library. */
export function exampleWords(samples: boolean, meaning: boolean, cards: Pick<Card, "title" | "work" | "folder">[]): string {
  if (samples) return meaning ? "lighthouse in the fog" : "lighthouse";
  const plain = (x: string | null | undefined) => (x || "").replace(/[^\p{L}\p{N}' ]+/gu, " ").replace(/\s+/g, " ").trim();
  for (const name of [...cards.map((c) => c.work?.title), ...cards.map((c) => c.folder), ...cards.map((c) => c.title)]) {
    const words = plain(name).split(" ").slice(0, 4).join(" ");
    if (words.length >= 3) return words;
  }
  return "";
}

/** A filter that shows something: a colour, a mood ... that a few pictures have, else what most of them have.
 * `facets`: the lists of the sidebar, each with its most used values first. */
const TELLING = ["Colour", "Mood", "Time of day", "Lighting", "Environment"];
const DULL = ["Source", "Type", "Quality", "Format"];
export function exampleFilter(facets: { facet: string; values: { value: string; count: number }[] }[]): string[] {
  const tops = facets.filter((f) => f.values.length).map((f) => ({ facet: f.facet, ...f.values[0] }));
  const telling = TELLING.map((name) => tops.find((t) => t.facet === name)).find((t) => t && t.count >= 4);
  const most = [...tops].sort((a, b) => b.count - a.count);
  const f = telling || most.find((t) => !DULL.includes(t.facet)) || most[0];
  return f ? [`${f.facet}:${f.value}`] : [];
}

/** The place that "Show me" opened: the line under the top bar speaks of it, and leads back. */
let at: StepId | null = null;
const listeners = new Set<() => void>();
export const tour = {
  get: (): StepId | null => at,
  set(id: StepId | null): void {
    at = id;
    listeners.forEach((l) => l());
  },
  subscribe(cb: () => void): () => void {
    listeners.add(cb);
    return () => listeners.delete(cb);
  },
};

export function useTour(): StepId | null {
  return useSyncExternalStore(tour.subscribe, tour.get);
}
