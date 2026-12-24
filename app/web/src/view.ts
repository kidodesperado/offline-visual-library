// Keys and value-view helpers. Plain functions with no imports, so the tests
// can run them in Node without a browser (app/tests/test_web.py).

export type Mods = { ctrl?: boolean; shift?: boolean; alt?: boolean; meta?: boolean; repeat?: boolean }; // repeat: a key held down

/** What a key does on the focused grid tile (arrows and Home/End are handled by the layout). */
export type GridAction = "look" | "select" | "open" | "menu" | "clear" | null;

export function gridKey(key: string, m: Mods = {}): GridAction {
  if (m.alt) return null;
  // a held key repeats: Space or Esc held to close quick look must not reopen it or clear the selection
  if (m.repeat && [" ", "Escape", "Enter"].includes(key)) return null;
  if (key === " ") return m.ctrl || m.meta ? "select" : m.shift ? null : "look"; // Space = quick look, Ctrl+Space = select
  if (m.ctrl || m.meta) return null;
  if (key === "Enter") return "open";
  if (key === "ContextMenu" || (m.shift && key === "F10")) return "menu";
  if (key === "Escape") return "clear";
  return null;
}

/** What a key does while quick look is open: "trap" keeps Tab inside the look, "swallow" stops a key
 * from reaching the page behind ("/" would focus its hidden search box; a held Space or Esc). */
export type LookAction = "close" | "next" | "prev" | "first" | "last" | "open" | "trap" | "swallow" | null;

/** `control`: the focus is on one of the look's own buttons (Enter and Space press it). */
export function lookKey(key: string, m: Mods = {}, control = false): LookAction {
  if (key === "Tab") return "trap";
  if (m.alt || m.ctrl || m.meta) return null;
  if (key === "/") return "swallow";
  if (control && (key === "Enter" || key === " ")) return null; // the button's own action
  if (m.repeat && (key === " " || key === "Escape" || key === "Enter")) return "swallow";
  if (key === " " || key === "Escape") return "close";
  if (key === "ArrowRight" || key === "ArrowDown" || key === "PageDown") return "next";
  if (key === "ArrowLeft" || key === "ArrowUp" || key === "PageUp") return "prev";
  if (key === "Home") return "first";
  if (key === "End") return "last";
  if (key === "Enter") return "open";
  return null;
}

/** The keys of the value view outside a text field: V black and white and Q squint anywhere
 * (Shift+Q: the next squint strength); in a viewer (quick look, detail) also G for the mid-grey
 * surround and N for three values. */
export type ValueAction = "toggle" | "stage" | "notan" | "squint" | "squintLevel" | null;

export function valueKey(key: string, m: Mods = {}, where: { typing?: boolean; viewer?: boolean } = {}): ValueAction {
  if (where.typing || m.alt || m.ctrl || m.meta || m.repeat) return null; // a held V would flip it on and off
  const k = key.toLowerCase();
  if (k === "v") return "toggle";
  if (k === "q") return m.shift ? "squintLevel" : "squint";
  if (!where.viewer) return null;
  if (k === "g") return "stage";
  if (k === "n") return "notan";
  return null;
}

/** The picture a viewer shows full size: a book's page, spread or picture is rendered from the book. */
export function fullUrl(id: number, kind: string): string {
  return `/api/items/${id}/` + (["book_page", "spread", "page_region"].includes(kind) ? "image" : "original");
}

/** Where the next step lands; `more` says the list has more pages to load after the last card. */
export function step(index: number, action: LookAction, length: number, more = false): { index: number; load: boolean } {
  if (!length) return { index: -1, load: false };
  const last = length - 1;
  const i = Math.min(Math.max(index, 0), last);
  if (action === "next") return i < last ? { index: i + 1, load: more && i + 1 > last - 20 } : { index: i, load: more };
  if (action === "prev") return { index: Math.max(0, i - 1), load: false };
  if (action === "first") return { index: 0, load: false };
  if (action === "last") return { index: last, load: more };
  return { index: i, load: false };
}

/** Where a pending "next" (pressed on the last loaded card) lands once the next page is in: the
 * card after the one it was pressed on, if the look is still there; else nothing (null). */
export function pendingNext(pressedAt: number | null, index: number, length: number, more: boolean): { index: number | null; keep: boolean } {
  if (pressedAt === null) return { index: null, keep: false };
  if (index !== pressedAt) return { index: null, keep: false }; // the user moved on: forget it
  if (index < length - 1) return { index: index + 1, keep: false };
  return { index: null, keep: more }; // still waiting; a failed or finished list ends the wait
}

// ---- the value view's settings, remembered (prefs.ts)

export type Stage = "dark" | "mid"; // the surround of a large picture: dark grey, or a mid grey (L* 50)
export type ValueSettings = { on: boolean; notan: boolean; stage: Stage };
export const VALUE_DEFAULTS: ValueSettings = { on: false, notan: false, stage: "dark" };
const KEYS = { on: "vl.value", notan: "vl.value.notan", stage: "vl.value.stage" } as const;

type Store = { getItem: (k: string) => string | null; setItem: (k: string, v: string) => void };

export function readValues(s: Store | null): ValueSettings {
  if (!s) return { ...VALUE_DEFAULTS };
  try {
    return { on: s.getItem(KEYS.on) === "1", notan: s.getItem(KEYS.notan) === "1", stage: s.getItem(KEYS.stage) === "mid" ? "mid" : "dark" };
  } catch {
    return { ...VALUE_DEFAULTS }; // storage refused (private window): the defaults
  }
}

export function writeValues(s: Store | null, v: ValueSettings): void {
  if (!s) return;
  try {
    s.setItem(KEYS.on, v.on ? "1" : "0");
    s.setItem(KEYS.notan, v.notan ? "1" : "0");
    s.setItem(KEYS.stage, v.stage);
  } catch {
    /* storage full or refused: the setting lasts for this visit */
  }
}

// ---- the squint view: a blur that hides detail so the big shapes and value
// masses show, as when an artist squints. Its radius is a fraction of the picture's shown size
// (picBasis), so a thumbnail and the full picture look alike; remembered like the value view.

export type SquintLevel = 1 | 2 | 3;
export type SquintSettings = { on: boolean; level: SquintLevel };
export const SQUINT_DEFAULTS: SquintSettings = { on: false, level: 2 };
/** Each strength: its name and the blur (Gaussian standard deviation) as a share of picBasis (sqrt of the shown width x height). */
export const SQUINT_LEVELS: Record<SquintLevel, { name: string; k: number }> = {
  1: { name: "Light", k: 0.008 },
  2: { name: "Medium", k: 0.016 },
  3: { name: "Strong", k: 0.03 },
};
const SQUINT_KEYS = { on: "vl.squint", level: "vl.squint.level" } as const;

/** The size the squint blur is measured on: the geometric mean of the shown width and height
 * (the side of a square of the same area), so a long strip or a panorama is squinted as much as a
 * square picture of the same area, and a square one gets exactly its side. CSS px, rounded. */
export function picBasis(w: number, h: number): number {
  return w > 0 && h > 0 ? Math.round(Math.sqrt(w * h)) : 0;
}

/** The basis of a w x h picture fitted (scaled up or down) into a box, as the viewer shows it. */
export function fitBasis(w: number, h: number, boxW: number, boxH: number): number {
  if (!(w > 0 && h > 0 && boxW > 0 && boxH > 0)) return 0;
  const s = Math.min(boxW / w, boxH / h);
  return picBasis(w * s, h * s);
}

/** The inline style that gives an element its squint basis (app.css reads --pic-basis). */
export const basisStyle = (px: number): Record<string, string> => (px > 0 ? { "--pic-basis": `${px}px` } : {});

export const nextSquintLevel = (l: SquintLevel): SquintLevel => (l === 3 ? 1 : ((l + 1) as SquintLevel));

export function readSquint(s: Store | null): SquintSettings {
  if (!s) return { ...SQUINT_DEFAULTS };
  try {
    const n = Number(s.getItem(SQUINT_KEYS.level));
    return { on: s.getItem(SQUINT_KEYS.on) === "1", level: n === 1 || n === 2 || n === 3 ? n : SQUINT_DEFAULTS.level };
  } catch {
    return { ...SQUINT_DEFAULTS };
  }
}

export function writeSquint(s: Store | null, v: SquintSettings): void {
  if (!s) return;
  try {
    s.setItem(SQUINT_KEYS.on, v.on ? "1" : "0");
    s.setItem(SQUINT_KEYS.level, String(v.level));
  } catch {
    /* storage full or refused: the setting lasts for this visit */
  }
}

// ---- lightness (CIE L*) of sRGB colours: the palette in value view, and the filter check

const lin = (c: number) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
const enc = (c: number) => (c <= 0.0031308 ? 12.92 * c : 1.055 * c ** (1 / 2.4) - 0.055);

export function hexRgb(hex: string): [number, number, number] | null {
  const m = /^#?([0-9a-f]{6})$/i.exec(hex.trim());
  if (!m) return null;
  const n = parseInt(m[1], 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

/** Relative luminance Y (0-1) of an sRGB colour, Rec. 709 weights on linear light. */
export function luminance([r, g, b]: [number, number, number]): number {
  return 0.2126 * lin(r / 255) + 0.7152 * lin(g / 255) + 0.0722 * lin(b / 255);
}

/** CIE L* (0-100) of a luminance. */
export function lstarOfY(y: number): number {
  return y > 216 / 24389 ? 116 * Math.cbrt(y) - 16 : (24389 / 27) * y;
}

/** L* of a colour, or null for a bad hex. */
export function lstar(hex: string): number | null {
  const rgb = hexRgb(hex);
  return rgb ? lstarOfY(luminance(rgb)) : null;
}

/** The grey (sRGB hex) with the same lightness as the colour: what the value view shows. */
export function greyOf(hex: string): string | null {
  const rgb = hexRgb(hex);
  if (!rgb) return null;
  const v = Math.round(enc(luminance(rgb)) * 255);
  const h = v.toString(16).padStart(2, "0");
  return `#${h}${h}${h}`.toUpperCase();
}

/** CSS grayscale(1) works on the encoded values (no linear light): the grey it gives, for comparison. */
export function cssGreyOf(hex: string): string | null {
  const rgb = hexRgb(hex);
  if (!rgb) return null;
  const v = Math.round(0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]);
  const h = v.toString(16).padStart(2, "0");
  return `#${h}${h}${h}`.toUpperCase();
}

// ---- grid size: columns never wider than the thumbnails can fill

export const GRID_GAP = 8;
export const SIZE_MIN = 120;
export const SIZE_STEP = 20;

/** The largest column (CSS px) a thumbnail `thumb` px wide fills on a screen with this pixel ratio. */
export function sizeMax(thumb: number, dpr: number): number {
  const fit = Math.floor(thumb / Math.max(1, dpr || 1) / SIZE_STEP) * SIZE_STEP;
  return Math.max(SIZE_MIN + 2 * SIZE_STEP, fit);
}

/** Columns for a grid `width` px wide with columns of about `target` px, none wider than `cap`. */
export function columns(width: number, target: number, cap = Infinity, gap = GRID_GAP): { n: number; colW: number } {
  let n = Math.max(1, Math.floor((width + gap) / (target + gap)));
  let colW = n === 1 ? width : (width - gap * (n - 1)) / n;
  if (colW > cap) {
    n = Math.max(1, Math.ceil((width + gap) / (cap + gap)));
    colW = n === 1 ? width : (width - gap * (n - 1)) / n;
  }
  return { n, colW };
}

// ---- recent searches, remembered (prefs.ts)

export const RECENT_MAX = 8;

/** The list with `q` first (once, whatever its case), at most RECENT_MAX long. */
export function remember(list: string[], q: string, max = RECENT_MAX): string[] {
  const t = q.trim().replace(/\s+/g, " ");
  if (!t) return list.slice(0, max);
  const k = t.toLowerCase();
  return [t, ...list.filter((x) => x.toLowerCase() !== k)].slice(0, max);
}

export function readRecent(s: Store | null): string[] {
  try {
    const v = JSON.parse(s?.getItem("vl.recent") || "[]");
    return Array.isArray(v) ? v.filter((x): x is string => typeof x === "string").slice(0, RECENT_MAX) : [];
  } catch {
    return []; // storage refused or a broken value: none
  }
}

export function writeRecent(s: Store | null, list: string[]): void {
  try {
    s?.setItem("vl.recent", JSON.stringify(list.slice(0, RECENT_MAX)));
  } catch {
    /* storage full or refused: the list lasts for this visit */
  }
}

// ---- keys of the whole app outside a text field: \ filters, - and = grid size, ? the key list,
// A the Add panel (not on a shelf: letters go to its find box)

export type AppAction = "sidebar" | "smaller" | "larger" | "keys" | "add" | null;

export function appKey(key: string, m: Mods = {}, where: { typing?: boolean; grid?: boolean; shelf?: boolean } = {}): AppAction {
  if (where.typing || m.alt || m.ctrl || m.meta) return null;
  if (key === "?") return "keys";
  if (key === "a" || key === "A") return where.shelf || m.repeat ? null : "add";
  if (!where.grid) return null; // the grid's keys: not over the viewer or quick look (its - and + zoom)
  if (key === "\\") return m.repeat ? null : "sidebar";
  if (key === "-" || key === "_") return "smaller";
  if (key === "=" || key === "+") return "larger";
  return null;
}

/** Input types that take no text: a key pressed while one has the focus (after ticking a filter, say)
 * is still an app key (\ ? - = V). */
const NOT_TEXT = new Set(["checkbox", "radio", "button", "submit", "reset", "range", "color", "file", "image"]);

type Focusable = { closest?: (selector: string) => unknown };

/** Whether a key event's target is somewhere text is typed: a text box, a text area, a select (its
 * type-ahead) or editable content. */
export function isTextEntry(el: Focusable | null | undefined): boolean {
  const at = el?.closest?.("input, textarea, select, [contenteditable]") as { tagName?: string; type?: string; isContentEditable?: boolean; getAttribute?: (n: string) => string | null } | null | undefined;
  if (!at) return false;
  if (at.tagName === "INPUT") return !NOT_TEXT.has((at.type || "text").toLowerCase());
  if (at.getAttribute && at.getAttribute("contenteditable") === "false") return false;
  return true;
}

const SLIDER_KEYS = new Set(["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End", "PageUp", "PageDown"]);

/** Whether the focused control keeps this key for itself, so a viewer must leave it alone: any key
 * in a text field, and the moving keys on a slider (the squint strength). Every other key (Esc,
 * Space, letters) still reaches the viewer while a slider or a button has the focus. */
export function ownsKey(el: Focusable | null | undefined, key: string): boolean {
  if (isTextEntry(el)) return true;
  const at = el?.closest?.("input") as { type?: string } | null | undefined;
  return !!at && (at.type || "").toLowerCase() === "range" && SLIDER_KEYS.has(key);
}

// ---- picture scales in screen pixels: Windows display scaling (125-200 %) makes one CSS pixel
// more than one screen pixel, so 1:1, the zoom percentage and "shown larger" count device pixels

/** The device pixel ratio, 1 when the browser gives none. */
export function devicePx(dpr: number | undefined | null): number {
  return dpr && dpr > 0 && Number.isFinite(dpr) ? dpr : 1;
}

/** A scale in CSS pixels per picture pixel, as screen pixels per picture pixel. */
export function screenScale(cssScale: number, dpr: number | undefined | null): number {
  return cssScale * devicePx(dpr);
}

// ---- book review: what is left to check in a book

/** The spreads and design stages the reader was unsure about and the user has not decided yet. The
 * user's own pair decisions (b.pairs) are not counted: deciding lowers the count, never raises it. */
export function toCheckCount(b: { possible: { left: number; right: number }[]; pairs: Record<string, boolean>; evolution: unknown[] }): number {
  return b.possible.filter((p) => !(`${p.left}-${p.right}` in b.pairs)).length + b.evolution.length;
}

// ---- own lists and Favourites

/** What a key does to pictures for the user's lists: F Favourite on or off, L the list picker,
 * Shift+L the last list used, Delete out of the list shown (`onList`: a list's page). Never while
 * typing, never on a shelf (letters go to its find box), never with Ctrl, Alt or the Windows key,
 * and never held down (a held F would flip it on and off). */
export type ListKeyAction = "fav" | "pick" | "last" | "remove" | null;

export function listKey(key: string, m: Mods = {}, where: { typing?: boolean; shelf?: boolean; onList?: boolean } = {}): ListKeyAction {
  if (where.typing || where.shelf || m.alt || m.ctrl || m.meta || m.repeat) return null;
  if (key === "f" || key === "F") return m.shift ? null : "fav";
  if (key === "l" || key === "L") return m.shift ? "last" : "pick";
  if (key === "Delete" && where.onList) return "remove";
  return null;
}
