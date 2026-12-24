// One label table for every screen: the sidebar, the filter chips, the
// hover card, quick look, the detail view, book review and stats name things the same way.
// Plain data and functions with no imports, so the tests can run them in Node
// (app/tests/test_web.py), and the server's names (server.SOURCE_NAMES) are checked against them.

/** What an item is (items.kind). */
export const KIND_LABELS: Record<string, string> = {
  image: "Picture",
  video: "Video",
  book: "Book",
  book_page: "Whole book page",
  spread: "Book spread",
  page_region: "Book picture",
  video_frame: "Video frame",
};

/** Where an item came from (items.source_kind), named as the sidebar's Source facet names it.
 * The server's SOURCE_NAMES must say the same. */
export const SOURCE_LABELS: Record<string, string> = {
  films: "Film",
  games: "Game",
  folders: "Folder",
  books: "Book",
};

/** An item's source as the sidebar's Source facet shows it ("Artbook", "Reference book"), from the
 * card's Source tag (`origin`), else from its source kind. */
export function originOf(c: { source: string; origin?: string | null }): string {
  return c.origin ? valueLabel("Source", c.origin) : SOURCE_LABELS[c.source] || c.source;
}

/** A work's kind (works.kind, and the catalogue's folders). */
export const KIND_NAMES: Record<string, string> = { book: "Book", film: "Film", series: "Series", game: "Game", folder: "Folder", collection: "Collection" };

/** A catalogue card's group: a book is an artbook or a reference book. */
export const WORK_LABELS: Record<string, string> = {
  artbook: "Artbook",
  reference: "Reference book",
  film: "Film",
  series: "Series",
  game: "Game",
  folder: "Folder",
  collection: "Collection",
};

/** Tag values shown under another name (the stored value stays the filter). */
const VALUE_LABELS: Record<string, Record<string, string>> = {
  Source: { "Book (reference)": "Reference book" },
  Type: { "Book page": "Whole book page" },
};

/** What a value means, where its name alone does not say it (a tooltip). */
const VALUE_HINTS: Record<string, Record<string, string>> = {
  Type: {
    "Book page": "A book page shown as one picture. Pages cut into pictures appear as Book pictures.",
    "Book picture": "A picture cut from a book page",
    "Book spread": "Two facing book pages shown as one picture",
  },
  Quality: {
    Low: "Less than 800 px on the long side",
  },
};

export function valueLabel(facet: string, value: string): string {
  return VALUE_LABELS[facet]?.[value] ?? value;
}

export function valueHint(facet: string, value: string): string | undefined {
  return VALUE_HINTS[facet]?.[value];
}

/** A filter chip: values whose name says enough stand alone ("Artbook"), others name their facet. */
export function tagChip(facet: string, value: string): string {
  const label = valueLabel(facet, value);
  return ["Source", "Type", "Colour", "Stage"].includes(facet) ? label : `${facet}: ${label}`;
}

const TYPES: Record<string, Record<string, string>> = {
  image: { films: "Film still", games: "Game screen", folders: "Folder picture" },
  video: { films: "Film clip", games: "Game clip" },
};

/** A card's type for the hover card: "Film still", "Game screen", "Book picture", "Video". */
export function typeOf(c: { kind: string; source: string }): string {
  return TYPES[c.kind]?.[c.source] || KIND_LABELS[c.kind] || c.kind;
}

// ---- the Show switch: all items, pictures only, videos only

export const PICTURE_KINDS = ["image", "page_region", "book_page", "spread"];
export type KindMode = "all" | "pictures" | "videos" | "custom";

export function kindMode(kinds: string[]): KindMode {
  if (!kinds.length) return "all";
  const set = new Set(kinds);
  if (set.size === 1 && set.has("video")) return "videos";
  if (set.size === PICTURE_KINDS.length && PICTURE_KINDS.every((k) => set.has(k))) return "pictures";
  return "custom";
}

export function kindsFor(mode: KindMode): string[] {
  return mode === "pictures" ? [...PICTURE_KINDS] : mode === "videos" ? ["video"] : [];
}

// ---- where a picture is from: "Tidewater · p. 12", "Harbour Lights · 1:43:00"

export function clock(s: number): string {
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = Math.floor(s % 60);
  return (h ? `${h}:${String(m).padStart(2, "0")}` : String(m)) + ":" + String(sec).padStart(2, "0");
}

export function whereOf(c: { source: string; origin?: string | null; folder?: string | null; work?: { title: string } | null; page?: number | null; t?: number | null }): string {
  const at = c.page != null ? `p. ${c.page}` : c.t != null ? clock(c.t) : "";
  // a folder picture: its folder ("Hands folder"), not "Folder" above "Folder picture"
  const place = c.work?.title || (c.folder ? `${c.folder} folder` : originOf(c));
  return [place, at].filter(Boolean).join(" · ");
}

// ---- the detail view

/** A credit's role as people say it. */
export const ROLE_LABELS: Record<string, string> = {
  director: "Director",
  dop: "Cinematography",
  production_designer: "Production design",
  studio: "Studio",
  developer: "Developer",
  publisher: "Publisher",
  platform: "Platform",
  artist: "Artist",
  author: "Author",
  creator: "Creator",
};

export function roleLabel(role: string): string {
  const r = ROLE_LABELS[role] || role.replace(/_/g, " ");
  return r.charAt(0).toUpperCase() + r.slice(1);
}

/** The library's steps for new files, as the Add panel and Stats list them. */
export const STEP_LABELS: Record<string, string> = {
  pages: "Book pages",
  thumb: "Thumbnails",
  color: "Colours",
  phash: "Duplicate check",
  segment: "Pictures on pages",
  spreads: "Two-page spreads",
  evolution: "Design stages",
  captions: "Captions",
  credits: "Credits",
  embed: "Search by meaning",
  autotag: "Automatic tags",
  describe: "Descriptions",
  dpi: "Print sharpness", // as in the detail view
};

/** What was done with a picture, in plain words (its Details; never internal stage names). */
export const PROCESS_LABELS: Record<string, string> = {
  pages: "Pages read",
  thumb: "Thumbnail made",
  color: "Colours read",
  phash: "Checked for copies",
  embed: "Ready for search by look",
  segment: "Pictures found on the page",
  spreads: "Two-page spreads found",
  evolution: "Design stages compared",
  captions: "Captions read",
  credits: "Credits read",
  dpi: "Print size checked",
  autotag: "Tagged automatically",
  describe: "Descriptions",
};

/** Text compared loosely: case, accents and spacing do not count. */
export function fold(x: string): string {
  return x.normalize("NFKD").replace(/\p{M}/gu, "").toLowerCase().replace(/\s+/g, " ").trim();
}

/** True when `text` says nothing more than `other` (equal, or contained in it). */
export function repeats(text: string, other: string | null | undefined): boolean {
  const a = fold(text);
  const b = fold(other || "");
  return !!a && !!b && b.includes(a);
}

/** "Page 58", "Pages 28-29". */
export function pagesLabel(pages: [number, number] | null | undefined): string {
  if (!pages) return "";
  return pages[0] === pages[1] ? `Page ${pages[0]}` : `Pages ${pages[0]}-${pages[1]}`;
}

/** A file name shortened in the middle, so the start and the extension stay readable. */
export function middleEllipsis(name: string, max = 42): string {
  if (name.length <= max) return name;
  const keep = max - 1;
  const tail = Math.ceil(keep * 0.4);
  return name.slice(0, keep - tail) + "…" + name.slice(name.length - tail);
}

/** A file's path that fits: its own name, and as many of the folders before it as there is room for. */
export function pathTail(path: string, max: number): string {
  if (path.length <= max) return path;
  const folders = path.split("/");
  let out = folders.pop()!;
  while (folders.length && folders[folders.length - 1].length + out.length + 3 <= max) out = `${folders.pop()}/${out}`;
  return out.length + 2 > max ? middleEllipsis(out, max) : `…/${out}`;
}

type TitleItem = {
  kind: string;
  source: string;
  title: string | null;
  work?: { title: string; full_title?: string } | null;
  caption?: string | null;
  book?: { pages: [number, number] | null; parent?: { pages: [number, number] | null } | null } | null;
};

/** The detail view's title: the item's own name, never only its book's. A caption
 * when there is one ("The old pier"), else "Page 58", "Pages 28-29", "Picture on page 12"; a picture
 * of a film or a game without the title, when it has a name of its own ("Compass"), else as it is
 * named ("Harbour Lights at 1:43:00"); a folder picture's name in sentence case. */
export function detailTitle(d: TitleItem): string {
  const cap = (d.caption || "").trim();
  const sentence = (x: string) => (x === x.toUpperCase() && /[A-Z]/.test(x) ? x.charAt(0) + x.slice(1).toLowerCase() : x);
  if (d.kind === "book_page" || d.kind === "spread" || d.kind === "page_region") {
    if (cap) return sentence(cap);
    if (d.kind === "page_region") {
      const at = pagesLabel(d.book?.parent?.pages);
      return at ? `Picture on ${at.charAt(0).toLowerCase() + at.slice(1)}` : "Book picture";
    }
    return pagesLabel(d.book?.pages) || d.title || "Book page";
  }
  const t = (d.title || "").trim();
  if (!t) return "Untitled";
  if (d.work) {
    for (const w of [d.work.full_title, d.work.title]) {
      if (w && t.toLowerCase().startsWith(w.toLowerCase() + ": ") && t.length > w.length + 2) return t.slice(w.length + 2);
    }
  }
  if (d.source === "folders") return t.charAt(0).toUpperCase() + t.slice(1);
  return t;
}

/** Stage labels that never repeat: "Value study 1 · p. 13", "Value study 2 · p. 13". */
export function stageLabels(ms: { stage: string; page_no: number | null }[]): string[] {
  const base = ms.map((m) => m.stage + (m.page_no ? ` · p. ${m.page_no}` : ""));
  const total = new Map<string, number>();
  base.forEach((b) => total.set(b, (total.get(b) || 0) + 1));
  const seen = new Map<string, number>();
  return ms.map((m, i) => {
    if ((total.get(base[i]) || 0) < 2) return base[i];
    const n = (seen.get(base[i]) || 0) + 1;
    seen.set(base[i], n);
    return `${m.stage} ${n}` + (m.page_no ? ` · p. ${m.page_no}` : "");
  });
}

// ---- colours by name: the colour chip says "Dark blue", not "#22336B"

function hsl(hex: string): [number, number, number] | null {
  const m = /^#?([0-9a-f]{6})$/i.exec(hex.trim());
  if (!m) return null;
  const n = parseInt(m[1], 16);
  const r = ((n >> 16) & 255) / 255;
  const g = ((n >> 8) & 255) / 255;
  const b = (n & 255) / 255;
  const max = Math.max(r, g, b);
  const min = Math.min(r, g, b);
  const l = (max + min) / 2;
  const d = max - min;
  if (!d) return [0, 0, l];
  const s = d / (1 - Math.abs(2 * l - 1));
  let h = max === r ? ((g - b) / d) % 6 : max === g ? (b - r) / d + 2 : (r - g) / d + 4;
  h *= 60;
  if (h < 0) h += 360;
  return [h, s, l];
}

/** CIE L* (0-100) of an sRGB colour: how light it looks. */
function lightness(hex: string): number {
  const n = parseInt(hex.replace("#", ""), 16);
  const lin = (c: number) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
  const y = 0.2126 * lin(((n >> 16) & 255) / 255) + 0.7152 * lin(((n >> 8) & 255) / 255) + 0.0722 * lin((n & 255) / 255);
  return y > 216 / 24389 ? 116 * Math.cbrt(y) - 16 : (24389 / 27) * y;
}

/** A plain English name for a colour: "Red", "Dark blue", "Light grey", "Brown". */
export function colorName(hex: string): string {
  const v = hsl(hex);
  if (!v) return hex;
  const [h, s, l] = v;
  const L = lightness(hex);
  if (L < 8) return "Black";
  if (L > 96) return "White";
  if (s < 0.12 || (s < 0.2 && (L < 20 || L > 85))) return L < 22 ? "Very dark grey" : L < 40 ? "Dark grey" : L < 75 ? "Grey" : "Light grey";
  let name: string;
  if (h < 15 || h >= 345) name = "red";
  else if (h < 45) name = L < 45 ? "brown" : "orange";
  else if (h < 70) name = L < 50 && l < 0.35 ? "olive" : "yellow";
  else if (h < 165) name = "green";
  else if (h < 195) name = "turquoise";
  else if (h < 255) name = "blue";
  else if (h < 290) name = "purple";
  else name = "pink";
  const muted = s < 0.3 && name !== "brown" ? "greyish " : "";
  const tone = name === "brown" || name === "olive" ? "" : L < 38 ? "dark " : L > 70 && l > 0.65 ? "light " : "";
  const out = tone + muted + name;
  return out[0].toUpperCase() + out.slice(1);
}

/** The colour popover's swatches: eight hues in a light, a middle and a dark tone, then greys. */
export const SWATCHES: string[] = [
  "#F2A0A0", "#F5C08A", "#F2E08C", "#A8DCA0", "#99DDD8", "#9EC2EE", "#C2A8EA", "#F0A8D6",
  "#D63A30", "#E8862A", "#E8C832", "#4CAF50", "#26A6A0", "#3A78D0", "#8A55C8", "#D24D9A",
  "#7A1E18", "#7A4520", "#7A6A18", "#1F5E2A", "#145A58", "#1C3A78", "#43266E", "#6E1F4C",
  "#FFFFFF", "#C8C8C8", "#8C8C8C", "#505050", "#202020", "#000000",
];

export const CLOSENESS: { value: string; label: string }[] = [
  { value: "loose", label: "Loose" },
  { value: "close", label: "Close" },
  { value: "exact", label: "Exact" },
];
